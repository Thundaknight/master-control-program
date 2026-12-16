"""Energy Surge: a weekly goal the whole server works toward together.

On the admin's chosen day and hour (Monday at 9 AM Pacific by default) the week's surge posts (in its own channel,
or the game channel) with the goal and a progress bar. It ends at midnight after its seventh day: if it hit its goal,
everyone who earned enough Energy that week is paid right then. The
post updates every 10 minutes while progress changes, and the channel hears about it the moment the goal is hit.
Rules live in ../surge.py.
"""
from __future__ import annotations

import logging
import random
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import grid
from .. import surge as rules
from ..common import NO_PINGS, post_embed

log = logging.getLogger("mcp")

OPEN_HOUR = 9           # Monday, local time: the Data Heist vault opens then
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


def goals_of(row) -> dict[str, int]:
    return rules.goals_for(row["kind"], row["target"], row["voice_target"])


def surge_embed(row, progress: dict[str, int], hour: int = OPEN_HOUR, template: Optional[str] = None) -> discord.Embed:
    """The surge post. `progress` is by unit (messages, voice minutes). `hour` is kept for callers; the surge ends
    at midnight after its seventh day. `template` is the admin's text for a running surge (posttext), None for the
    built-in; once the goal is hit the title says so whatever the text."""
    start = date.fromisoformat(row["week"])       # the week's first day (a Monday unless the admin changed it)
    goals = goals_of(row)
    hit = rules.all_hit(progress, goals)
    lines = []
    for unit, target in goals.items():
        done = progress.get(unit, 0)
        lines.append(f"`{rules.bar(done, target)}` **{rules.percent(done, target)}%**\n"
                     f"{rules.amount_text(unit, done)} of {rules.goal_text(unit, target)}")
    if not row["closed"]:
        ends = rules.ends_at(start, grid.ZONE)
        embed = post_embed("surge", template, {
            "goals": rules.goals_text(goals), "dates": rules.week_label(start), "progress": "\n".join(lines),
            "reward": row["payout"], "min_energy": row["min_energy"], "ends": f"<t:{int(ends.timestamp())}:R>",
            "last_day": rules.DAY_NAMES[rules.last_day(start).weekday()], "counts": rules.counts_text(row["kind"]),
            "goal_word": "both goals" if row["kind"] == "both" else "the goal"}, HIT_COLOUR if hit else COLOUR)
        if hit:
            embed.title = "⚡ Energy Surge: goal reached!"
        return embed
    title = "⚡ Energy Surge: complete" if hit else "🔌 Energy Surge: fell short"
    embed = discord.Embed(
        title=title,
        description=f"Energy is surging through the Grid, we need to collect it. Reach "
                    f"**{rules.goals_text(goals)}** between {rules.week_label(start)}.",
        colour=HIT_COLOUR if hit else MISSED_COLOUR)
    embed.add_field(name="Progress", value="\n".join(lines), inline=False)
    embed.add_field(name="Result", value=rules.result_line(hit, row["paid_count"] or 0, row["payout"]), inline=False)
    return embed


class EnergySurge(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.shown: dict[int, dict] = {}     # surge id -> progress on its post, to skip edits that change nothing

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

    async def progress(self, guild_id: int, row) -> dict[str, int]:
        """Messages and voice minutes that earned Energy during the surge's seven days."""
        start = date.fromisoformat(row["week"])
        totals = await self.bot.db.activity_totals(guild_id, start.isoformat(), rules.last_day(start).isoformat())
        return {"messages": totals["messages"], "voice": totals["voice_minutes"]}

    def current_start(self, settings, now: Optional[datetime] = None) -> date:
        return rules.current_start(now or utcnow(), settings["surge_start_day"], settings["surge_hour"], grid.ZONE)

    def ends_at(self, row, hour: int = OPEN_HOUR) -> datetime:
        """When a surge closes and pays: midnight at the end of its seventh day."""
        return rules.ends_at(date.fromisoformat(row["week"]), grid.ZONE)

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None,
                   rng: Optional[random.Random] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if settings["surge_start_day"] == rules.RANDOM_DAY:
            await self.tick_random(guild, settings, now, rng)
            return
        start = self.current_start(settings, now)
        for row in await db.open_surges(guild.id):
            if now >= self.ends_at(row):                      # pays the moment its seven days are over
                await self.close(guild, row, settings["surge_hour"])
        if settings["surge_enabled"] and grid.local_day(now) <= rules.last_day(start) \
                and await db.surge_for_week(guild.id, start.isoformat()) is None and not await self.overlaps(guild.id, start):
            await self.start(guild, settings, start)
        for row in await db.open_surges(guild.id):          # this week's, or one still running after a schedule change
            await self.update(guild, row, settings["surge_hour"])

    async def tick_random(self, guild: discord.Guild, settings, now: datetime,
                          rng: Optional[random.Random] = None) -> None:
        """A Random start day: each surge runs seven days, and the next starts on a random day in the week after
        it ends (drawn once and saved, so members can't tell when the next one comes)."""
        db = self.bot.db
        hour = settings["surge_hour"]
        for row in await db.open_surges(guild.id):
            if now >= self.ends_at(row, hour):
                await self.close(guild, row, hour)
        running = await db.open_surges(guild.id)
        if settings["surge_enabled"] and not running:
            planned = settings["surge_next_start"]
            nxt = date.fromisoformat(planned) if planned else None
            if nxt is None or rules.last_day(nxt) < grid.local_day(now):     # none drawn yet, or missed while down
                last = (await db.recent_surges(guild.id, 1) or [None])[0]
                nxt = rules.random_next_start(now, hour, grid.ZONE,
                                              date.fromisoformat(last["week"]) if last else None, rng)
                await db.set_setting(guild.id, "surge_next_start", nxt.isoformat())
            if now >= rules.posts_at(nxt, hour, grid.ZONE):
                await db.set_setting(guild.id, "surge_next_start", None)
                await self.start(guild, settings, nxt)
        for row in await db.open_surges(guild.id):
            await self.update(guild, row, hour)

    async def overlaps(self, guild_id: int, start: date) -> bool:
        """True when an earlier surge's seven days reach into this week (the start day was just moved). The new
        schedule then begins once that surge's week is over."""
        for row in await self.bot.db.recent_surges(guild_id, 2):
            if row["week"] < start.isoformat() and rules.last_day(date.fromisoformat(row["week"])) >= start:
                return True
        return False

    async def run_now(self, guild: discord.Guild) -> str:
        """For the admin page: post this week's surge now, if it hasn't posted."""
        settings = await self.bot.db.get_settings(guild.id)
        if settings["surge_start_day"] == rules.RANDOM_DAY:
            if await self.bot.db.open_surges(guild.id):
                return "A surge is already running."
            await self.bot.db.set_setting(guild.id, "surge_next_start", None)
            return await self.start(guild, settings, grid.local_day())
        start = self.current_start(settings)
        if await self.overlaps(guild.id, start):
            return "Last week's surge is still running. The new schedule starts when it ends."
        return await self.start(guild, settings, start)

    async def start(self, guild: discord.Guild, settings, monday: date) -> str:
        db = self.bot.db
        channel = game_channel(guild, settings, "surge_channel_id")
        if channel is None:
            return "Energy Surge has no channel. Pick one on the admin page, or set the game channel."
        last = next(iter(r for r in await db.recent_surges(guild.id, 2) if r["week"] < monday.isoformat()), None)
        kind = rules.next_kind(settings["surge_kind"], monday, last["kind"] if last else None)
        if kind == "both":
            target = rules.target_for("messages", settings["surge_messages"], settings["surge_voice_hours"])
            voice_target = rules.target_for("voice", settings["surge_messages"], settings["surge_voice_hours"])
        else:
            target = rules.target_for(kind, settings["surge_messages"], settings["surge_voice_hours"])
            voice_target = None
        surge_id = await db.create_surge(guild.id, monday.isoformat(), kind, target, settings["surge_payout"],
                                         settings["surge_min_energy"], voice_target)
        if surge_id is None:
            return "This week's surge has already started."
        row = await db.get_surge(surge_id)
        progress = await self.progress(guild.id, row)
        message = await channel.send(embed=surge_embed(row, progress, settings["surge_hour"], settings["post_surge"]),
                                     allowed_mentions=NO_PINGS)
        await db.update_surge(surge_id, channel_id=channel.id, message_id=message.id)
        self.shown[surge_id] = progress
        return f"Energy Surge started in #{channel.name}: {rules.goals_text(goals_of(row))}."

    async def update(self, guild: discord.Guild, row, hour: int = OPEN_HOUR) -> None:
        db = self.bot.db
        progress = await self.progress(guild.id, row)
        if rules.all_hit(progress, goals_of(row)) and not row["hit_at"]:
            await db.update_surge(row["id"], hit_at=utcnow().isoformat(timespec="seconds"))
            channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
            if channel is not None:
                try:
                    await channel.send(embed=discord.Embed(
                        title="⚡ Surge goal reached!",
                        description=(f"The Grid hit **{rules.goals_text(goals_of(row))}** this week. "
                                     f"Everyone with at least {row['min_energy']} Energy this week gets "
                                     f"**{row['payout']}** Cipher Shards when the surge subsides. "
                                     "Keep the Energy flowing!"),
                        colour=HIT_COLOUR), allowed_mentions=NO_PINGS)
                except discord.HTTPException as exc:
                    log.warning("Energy Surge: couldn't announce the goal: %s", exc)
        if self.shown.get(row["id"]) != progress:
            await self.refresh(guild, row["id"], progress, hour)

    async def refresh(self, guild: discord.Guild, surge_id: int, progress: Optional[dict] = None,
                      hour: int = OPEN_HOUR) -> None:
        row = await self.bot.db.get_surge(surge_id)
        if row is None or not row["message_id"]:
            return
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None:
            return
        if progress is None:
            progress = await self.progress(guild.id, row)
        try:
            template = (await self.bot.db.get_settings(guild.id))["post_surge"]
            await channel.get_partial_message(row["message_id"]).edit(embed=surge_embed(row, progress, hour, template))
            self.shown[surge_id] = progress
        except discord.HTTPException as exc:
            log.warning("Energy Surge: couldn't edit surge %s: %s", surge_id, exc)

    async def close(self, guild: discord.Guild, row, hour: int = OPEN_HOUR) -> int:
        """Close a finished week's surge and pay out if it hit. Returns how many members were paid."""
        db = self.bot.db
        if not await db.close_surge(row["id"]):
            return 0
        progress = await self.progress(guild.id, row)
        paid = 0
        if rules.all_hit(progress, goals_of(row)):
            monday = date.fromisoformat(row["week"])
            energy = await db.energy_by_member(guild.id, monday.isoformat(), (monday + timedelta(days=6)).isoformat())
            for uid in rules.eligible(energy, row["min_energy"]):
                member = guild.get_member(uid)
                if member is None or getattr(member, "bot", False):
                    continue
                await db.change_shards(guild.id, uid, row["payout"], f"Energy Surge week of {row['week']}")
                paid += 1
        await db.update_surge(row["id"], paid_count=paid)
        await self.refresh(guild, row["id"], progress, hour)
        return paid


async def setup(bot):
    await bot.add_cog(EnergySurge(bot))
