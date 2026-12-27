"""The rank engine: applies the pure rules in grid.py to real members and Discord roles.

Every rank change goes through `set_rank`, which updates the database, swaps the Discord role,
records the change in `rank_changes` and the audit log, and announces it if configured.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Optional

import discord

from . import grid, rankup
from .common import NO_PINGS, apply_rank_role, audit, rank_role_name
from .telemetry import gemini_text

if TYPE_CHECKING:
    from .main import MasterControlProgram

log = logging.getLogger("mcp")


class RankEngine:
    def __init__(self, bot: "MasterControlProgram"):
        self.bot = bot
        self._weekly_lock = asyncio.Lock()   # the rank and Telemetry loops both start it at 9:00 on Mondays
        self.recent_lines = rankup.Recent()  # rank-up lines posted lately, so they don't repeat
        self._posts: set[asyncio.Task] = set()

    @property
    def db(self):
        return self.bot.db

    async def ranks(self, guild_id: int):
        return await self.db.list_ranks(guild_id)

    async def standing(self, guild_id: int, row, week: tuple[date, date]) -> grid.Standing:
        week_energy = await self.db.energy_between(guild_id, row["user_id"], week[0].isoformat(), week[1].isoformat())
        return grid.Standing(
            rank=row["current_rank"], messages=row["messages_total"], xp=row["xp"], energy=row["energy"],
            wins=row["game_wins"], week_energy=week_energy,
        )

    async def check_promotion(self, member: discord.Member) -> Optional[int]:
        """Promote the member as far as they qualify. Returns the new rank, or None if unchanged."""
        if member.bot:
            return None
        row = await self.db.ensure_member(member.guild.id, member.id)
        ranks = await self.ranks(member.guild.id)
        s = await self.standing(member.guild.id, row, grid.rolling_week(grid.local_day()))
        target = grid.promotion_target(ranks, s)
        if target <= row["current_rank"]:
            return None
        await self.set_rank(member, target, "promotion", ranks=ranks, from_rank=row["current_rank"])
        return target

    async def set_rank(
        self,
        member: discord.Member,
        new_rank: int,
        reason: str,
        *,
        actor: Optional[discord.abc.User] = None,
        ranks=None,
        from_rank: Optional[int] = None,
        announce: bool = True,
    ) -> list[str]:
        """Move a member to `new_rank`. reason: promotion, demotion, manual, sync or backfill."""
        guild = member.guild
        ranks = ranks if ranks is not None else await self.ranks(guild.id)
        if from_rank is None:
            from_rank = (await self.db.ensure_member(guild.id, member.id))["current_rank"]
        await self.db.set_member_rank(guild.id, member.id, new_rank)
        warnings = await apply_rank_role(member, ranks, new_rank, reason=f"MCP {reason}")
        if from_rank != new_rank:
            await self.db.add_rank_change(guild.id, member.id, from_rank, new_rank, reason, actor.id if actor else None)
            old_name = rank_role_name(guild, _role_of(ranks, from_rank), from_rank)
            new_name = rank_role_name(guild, _role_of(ranks, new_rank), new_rank)
            await audit(self.bot, guild, actor, f"Rank {reason}", member.mention,
                        f"{old_name} (Rank {from_rank}) to {new_name} (Rank {new_rank})")
            if announce:
                await self.announce(member, from_rank, new_rank, new_name)
        for w in warnings:
            log.warning("Rank change for %s in %s: %s", member.id, guild.id, w)
        return warnings

    async def announce(self, member: discord.Member, from_rank: int, new_rank: int, new_name: str) -> None:
        """Post the rank change. An upgrade's line can come from Gemini, which can take a few seconds, so it's
        posted in the background: a promotion found while answering a button press never holds up the answer."""
        settings = await self.db.get_settings(member.guild.id)
        channel_id = settings["promo_channel_id"]
        channel = member.guild.get_channel(channel_id) if channel_id else None
        if channel is None:
            return
        if new_rank > from_rank:
            task = asyncio.create_task(self._announce_upgrade(channel, member, from_rank, new_rank, new_name,
                                                              bool(settings["rankup_ai"])))
            self._posts.add(task)
            task.add_done_callback(self._posts.discard)
        elif settings["announce_demotions"]:
            await self._post(channel, f"⬇️ Signal lost: {member.mention} has dropped to **{new_name}**.")

    async def _announce_upgrade(self, channel, member: discord.Member, from_rank: int, new_rank: int,
                                new_name: str, use_ai: bool) -> None:
        try:
            guild = member.guild
            recent = self.recent_lines.get(guild.id)
            line = None
            if use_ai:
                ranks = await self.ranks(guild.id)
                top = max((r["rank_number"] for r in ranks), default=new_rank)
                old_name = rank_role_name(guild, _role_of(ranks, from_rank), from_rank)
                prompt = rankup.prompt_for(new_rank, new_name, old_name, top, recent, guild.name)
                line = rankup.parse_reply(await gemini_text(prompt, server_id=guild.id, temperature=1.1, label="Rank up"))
            line = line or rankup.pick_fallback(recent)
            self.recent_lines.add(guild.id, line)
            await self._post(channel, rankup.render(line, member.mention, new_name))
        except Exception:
            log.exception("Could not announce a rank upgrade for %s", member.id)

    async def wait_for_posts(self) -> None:
        """Wait for rank-up posts still being written (tests, and shutdown)."""
        while self._posts:
            await asyncio.gather(*list(self._posts), return_exceptions=True)

    @staticmethod
    async def _post(channel, text: str) -> None:
        try:
            await channel.send(text, allowed_mentions=NO_PINGS)
        except discord.HTTPException as exc:
            log.warning("Could not announce a rank change: %s", exc)

    # ---- scheduled checks ------------------------------------------------------------
    async def recheck_all(self, guild: discord.Guild) -> int:
        """Nightly: promote anyone who qualifies but was missed (e.g. while the bot was down)."""
        promoted = 0
        for row in await self.db.list_members(guild.id):
            member = guild.get_member(row["user_id"])
            if member is not None and await self.check_promotion(member):
                promoted += 1
        return promoted

    async def weekly_demotions(self, guild: discord.Guild, today: date) -> list[tuple[int, int, int]]:
        """Monday: anyone under their rank's upkeep for last Monday-Sunday drops one rank, never below
        the floor. Members on hold are skipped. Returns (user_id, from, to) for each demotion."""
        async with self._weekly_lock:
            return await self._weekly_demotions(guild, today)

    async def _weekly_demotions(self, guild: discord.Guild, today: date) -> list[tuple[int, int, int]]:
        settings = await self.db.get_settings(guild.id)
        if settings["last_weekly_check"] == today.isoformat():
            return []    # already done today (restart near 9:00)
        ranks = await self.ranks(guild.id)
        week = grid.last_full_week(today)
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out = []
        for row in await self.db.list_members(guild.id):
            if row["hold_until"] and row["hold_until"] > now_iso:
                continue
            member = guild.get_member(row["user_id"])
            if member is None:
                continue
            s = await self.standing(guild.id, row, week)
            target = grid.demotion_target(ranks, s, settings["demotion_floor"])
            if target < row["current_rank"]:
                await self.set_rank(member, target, "demotion", ranks=ranks, from_rank=row["current_rank"])
                out.append((member.id, row["current_rank"], target))
        await self.db.set_setting(guild.id, "last_weekly_check", today.isoformat())
        return out

    async def upkeep_warnings(self, guild: discord.Guild, today: date) -> int:
        """Midweek: DM members who are behind the pace for their rank's upkeep (if turned on)."""
        settings = await self.db.get_settings(guild.id)
        if settings["upkeep_warning"] != "dm" or settings["last_upkeep_warning"] == today.isoformat():
            return 0
        ranks = {r["rank_number"]: r for r in await self.ranks(guild.id)}
        monday = grid.week_start(today)
        days_elapsed = (today - monday).days      # full days before today
        sent = 0
        for row in await self.db.list_members(guild.id):
            rank = ranks.get(row["current_rank"])
            if rank is None or row["current_rank"] <= settings["demotion_floor"]:
                continue
            energy = await self.db.energy_between(guild.id, row["user_id"], monday.isoformat(), today.isoformat())
            if not grid.upkeep_behind(rank["weekly_upkeep"], energy, max(days_elapsed, 1)):
                continue
            member = guild.get_member(row["user_id"])
            if member is None:
                continue
            try:
                await member.send(
                    f"⚠️ Signal degrading: {energy} of {rank['weekly_upkeep']} Energy this week on "
                    f"**{guild.name}**. Chat or join voice before Sunday night to hold your rank."
                )
                sent += 1
            except discord.HTTPException:
                pass   # DMs closed
        await self.db.set_setting(guild.id, "last_upkeep_warning", today.isoformat())
        return sent


def _role_of(ranks, rank_number: int) -> Optional[int]:
    return next((r["role_id"] for r in ranks if r["rank_number"] == rank_number), None)
