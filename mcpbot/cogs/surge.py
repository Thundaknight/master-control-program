"""Energy Surge: a weekly goal the whole server works toward together.

Monday at 9 AM Pacific the week's surge posts (in its own channel, or the game channel) with the goal and a progress
bar, and last week's surge is closed: if it hit its goal, everyone who earned enough Energy that week is paid. The
post updates every 10 minutes while progress changes, and the channel hears about it the moment the goal is hit.
Rules live in ../surge.py.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import grid
from .. import surge as rules
from ..common import NO_PINGS

log = logging.getLogger("mcp")

OPEN_HOUR = 9           # Monday, local time
COLOUR = 0x00F0FF
HIT_COLOUR = 0x00FF88
MISSED_COLOUR = 0x3A3F55


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def opens_at(monday: date) -> datetime:
    return datetime.combine(monday, time(OPEN_HOUR), tzinfo=grid.ZONE)


def game_channel(guild, settings, key: str):
    cid = settings[key] or settings["game_channel_id"]
    return guild.get_channel(cid) if cid else None


def surge_embed(row, progress: int, now: Optional[datetime] = None) -> discord.Embed:
    monday = date.fromisoformat(row["week"])
    kind, target = row["kind"], row["target"]
    pct = rules.percent(progress, target)
    hit = rules.is_hit(progress, target)
    if row["closed"]:
        title = "⚡ Energy Surge: complete" if hit else "🔌 Energy Surge: fell short"
        colour = HIT_COLOUR if hit else MISSED_COLOUR
    else:
        title = "⚡ Energy Surge: goal reached!" if hit else "⚡ Energy Surge"
        colour = HIT_COLOUR if hit else COLOUR
    embed = discord.Embed(
        title=title,
        description=f"This week the whole Grid works together: reach **{rules.goal_text(kind, target)}** "
                    f"between {rules.week_label(monday)}.",
        colour=colour)
    embed.add_field(name="Progress",
                    value=f"`{rules.bar(progress, target)}` **{pct}%**\n"
                          f"{rules.amount_text(kind, progress)} of {rules.goal_text(kind, target)}",
                    inline=False)
    if row["closed"]:
        embed.add_field(name="Result", value=rules.result_line(hit, row["paid_count"] or 0, row["payout"]),
                        inline=False)
    else:
        ends = opens_at(monday + timedelta(days=7))
        embed.add_field(name="Reward", value=f"**{row['payout']}** Cipher Shards each")
        embed.add_field(name="Ends", value=f"<t:{int(ends.timestamp())}:R>")
        embed.add_field(name="How it works", value=rules.how_it_works(kind, row["payout"], row["min_energy"]),
                        inline=False)
    return embed


class EnergySurge(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.shown: dict[int, int] = {}      # surge id -> progress on its post, to skip edits that change nothing

    async def cog_load(self) -> None:
        self.loop.start()

    async def cog_unload(self) -> None:
        self.loop.cancel()

    @tasks.loop(minutes=10)
    async def loop(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.tick(guild)
            except Exception:
                log.exception("Energy Surge: tick failed in %s", guild.id)

    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def progress(self, guild_id: int, row) -> int:
        monday = date.fromisoformat(row["week"])
        totals = await self.bot.db.activity_totals(guild_id, monday.isoformat(), (monday + timedelta(days=6)).isoformat())
        return rules.progress_of(row["kind"], totals["messages"], totals["voice_minutes"])

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        monday = grid.week_start(grid.local_day(now))
        if now >= opens_at(monday):
            for row in await db.open_surges(guild.id):
                if row["week"] < monday.isoformat():
                    await self.close(guild, row)
        if settings["surge_enabled"] and now >= opens_at(monday) and \
                await db.surge_for_week(guild.id, monday.isoformat()) is None:
            await self.start(guild, settings, monday)
        current = await db.surge_for_week(guild.id, monday.isoformat())
        if current is not None and not current["closed"]:
            await self.update(guild, current)

    async def run_now(self, guild: discord.Guild) -> str:
        """For the admin page: post this week's surge now, if it hasn't posted."""
        settings = await self.bot.db.get_settings(guild.id)
        return await self.start(guild, settings, grid.week_start(grid.local_day()))

    async def start(self, guild: discord.Guild, settings, monday: date) -> str:
        db = self.bot.db
        channel = game_channel(guild, settings, "surge_channel_id")
        if channel is None:
            return "Energy Surge has no channel. Pick one on the admin page, or set the game channel."
        kind = rules.kind_for_week(settings["surge_kind"], monday)
        target = rules.target_for(kind, settings["surge_messages"], settings["surge_voice_hours"])
        surge_id = await db.create_surge(guild.id, monday.isoformat(), kind, target, settings["surge_payout"],
                                         settings["surge_min_energy"])
        if surge_id is None:
            return "This week's surge has already started."
        row = await db.get_surge(surge_id)
        progress = await self.progress(guild.id, row)
        message = await channel.send(embed=surge_embed(row, progress), allowed_mentions=NO_PINGS)
        await db.update_surge(surge_id, channel_id=channel.id, message_id=message.id)
        self.shown[surge_id] = progress
        return f"Energy Surge started in #{channel.name}: {rules.goal_text(kind, target)}."

    async def update(self, guild: discord.Guild, row) -> None:
        db = self.bot.db
        progress = await self.progress(guild.id, row)
        if rules.is_hit(progress, row["target"]) and not row["hit_at"]:
            await db.update_surge(row["id"], hit_at=utcnow().isoformat(timespec="seconds"))
            channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
            if channel is not None:
                try:
                    await channel.send(embed=discord.Embed(
                        title="⚡ Surge goal reached!",
                        description=(f"The Grid hit **{rules.goal_text(row['kind'], row['target'])}** this week. "
                                     f"Everyone with at least {row['min_energy']} Energy this week gets "
                                     f"**{row['payout']}** Cipher Shards on Monday. Keep the Energy flowing!"),
                        colour=HIT_COLOUR), allowed_mentions=NO_PINGS)
                except discord.HTTPException as exc:
                    log.warning("Energy Surge: couldn't announce the goal: %s", exc)
        if self.shown.get(row["id"]) != progress:
            await self.refresh(guild, row["id"], progress)

    async def refresh(self, guild: discord.Guild, surge_id: int, progress: Optional[int] = None) -> None:
        row = await self.bot.db.get_surge(surge_id)
        if row is None or not row["message_id"]:
            return
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None:
            return
        if progress is None:
            progress = await self.progress(guild.id, row)
        try:
            await channel.get_partial_message(row["message_id"]).edit(embed=surge_embed(row, progress))
            self.shown[surge_id] = progress
        except discord.HTTPException as exc:
            log.warning("Energy Surge: couldn't edit surge %s: %s", surge_id, exc)

    async def close(self, guild: discord.Guild, row) -> int:
        """Close a finished week's surge and pay out if it hit. Returns how many members were paid."""
        db = self.bot.db
        if not await db.close_surge(row["id"]):
            return 0
        progress = await self.progress(guild.id, row)
        paid = 0
        if rules.is_hit(progress, row["target"]):
            monday = date.fromisoformat(row["week"])
            energy = await db.energy_by_member(guild.id, monday.isoformat(), (monday + timedelta(days=6)).isoformat())
            for uid in rules.eligible(energy, row["min_energy"]):
                member = guild.get_member(uid)
                if member is None or getattr(member, "bot", False):
                    continue
                await db.change_shards(guild.id, uid, row["payout"], f"Energy Surge week of {row['week']}")
                paid += 1
        await db.update_surge(row["id"], paid_count=paid)
        await self.refresh(guild, row["id"], progress)
        return paid


async def setup(bot):
    await bot.add_cog(EnergySurge(bot))
