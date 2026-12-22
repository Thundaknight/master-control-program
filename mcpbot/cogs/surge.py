"""Energy Surge: a weekly goal the whole server works toward together.

On the admin's chosen day and hour (Monday at 9 AM Pacific by default) the week's surge posts (in its own channel,
or the game channel) with the goal and a progress bar. It ends at midnight after its last day (the seventh, or with
Random length on, the 1st to 7th): if it hit its goal,
everyone who earned enough Energy that week is paid right then. The
post updates every 10 minutes while progress changes, and the channel hears about it the moment the goal is hit.
With a temporary channel category set, each surge gets its own #energy-surge channel while it
runs: the goal posts go there, and when the surge ends the final tally posts in the announcement channel and the
channel is deleted. Rules live in ../surge.py.
"""
from __future__ import annotations

import logging
import random
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import grid, rankbonus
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


def days_of(row) -> int:
    """How many days the surge runs: seven unless Random length drew fewer."""
    days = row["days"] if "days" in row.keys() else None
    return days or rules.FULL_DAYS


def weekly_of(row, unit: str) -> int:
    """The full-week goal this surge's `unit` goal was scaled from. Surges from before Random length ran seven days,
    so their goal is it."""
    key = "voice_weekly" if row["kind"] == "both" and unit == "voice" else "weekly"
    stored = row[key] if key in row.keys() else None
    if stored:
        return stored
    goal = goals_of(row)[unit]
    days = days_of(row)
    return goal if days == rules.FULL_DAYS else max(1, round(goal * rules.FULL_DAYS / days))


def steps_of(row) -> dict[str, int]:
    """The overcharge step for each goal: the step auto-adjust gave the surge, else the goal itself."""
    goals = goals_of(row)
    keys = row.keys()
    step = row["step"] if "step" in keys else None
    voice_step = row["voice_step"] if "voice_step" in keys else None
    if row["kind"] == "both":
        return {"messages": step or goals["messages"], "voice": voice_step or goals["voice"]}
    return {k: step or t for k, t in goals.items()}


def bonus_of(row) -> int:
    """The overcharge bonus this surge started with; 0 means overcharge is off for it."""
    return row["overcharge_bonus"] or 0


def reward_of(row, progress: dict[str, int]) -> int:
    """What each active member gets for this progress: the payout, grown by any overcharge."""
    return rules.overcharge_reward(row["payout"], bonus_of(row),
                                   rules.overcharge_level(progress, goals_of(row), steps_of(row)))


def surge_embed(row, progress: dict[str, int], hour: int = OPEN_HOUR, template: Optional[str] = None,
                rank_bonus: Optional[tuple[int, int]] = None) -> discord.Embed:
    """The surge post. `progress` is by unit (messages, voice minutes). `hour` is kept for callers; the surge ends
    at midnight after its last day. `template` is the admin's text for a running surge (posttext), None for the
    built-in; once the goal is hit the title says so whatever the text."""
    start = date.fromisoformat(row["week"])       # the week's first day (a Monday unless the admin changed it)
    days = days_of(row)
    goals = goals_of(row)
    hit = rules.all_hit(progress, goals)
    lines = []
    for unit, target in goals.items():
        done = progress.get(unit, 0)
        lines.append(f"`{rules.bar(done, target)}` **{rules.percent(done, target)}%**\n"
                     f"{rules.amount_text(unit, done)} of {rules.goal_text(unit, target)}")
    steps = steps_of(row)
    overcharge = rules.overcharge_text(row["payout"], bonus_of(row), progress, goals, bool(row["closed"]), steps)
    if not row["closed"]:
        ends = rules.ends_at(start, grid.ZONE, days)
        embed = post_embed("surge", template, {
            "goals": rules.goals_text(goals), "dates": rules.week_label(start, days), "progress": "\n".join(lines),
            "reward": row["payout"], "rank_bonus": rankbonus.phrase("surge", rank_bonus), "min_energy": row["min_energy"], "ends": f"<t:{int(ends.timestamp())}:R>",
            "last_day": rules.DAY_NAMES[rules.last_day(start, days).weekday()],
            "counts": rules.counts_text(row["kind"]),
            "goal_word": "both goals" if row["kind"] == "both" else "the goal", "overcharge": overcharge},
            HIT_COLOUR if hit else COLOUR)
        if overcharge and template and "{overcharge}" not in template and len(embed.fields) < 25:
            embed.add_field(name="Overcharge", value=overcharge[:1024], inline=False)   # older edited text
        level = rules.overcharge_level(progress, goals, steps)
        if hit and level >= 2 and bonus_of(row):
            embed.title = f"⚡ Energy Surge: overcharged x{level}!"
        elif hit:
            embed.title = "⚡ Energy Surge: goal reached!"
        return embed
    title = "⚡ Energy Surge: complete" if hit else "🔌 Energy Surge: fell short"
    embed = discord.Embed(
        title=title,
        description=f"Energy is surging through the Grid, we need to collect it. Reach "
                    f"**{rules.goals_text(goals)}** between {rules.week_label(start, days)}.",
        colour=HIT_COLOUR if hit else MISSED_COLOUR)
    embed.add_field(name="Progress", value="\n".join(lines), inline=False)
    if overcharge:
        embed.add_field(name="Overcharge", value=overcharge, inline=False)
    level = rules.overcharge_level(progress, goals, steps) if bonus_of(row) else 1
    paid_each = row["paid_reward"] if row["paid_reward"] is not None else row["payout"]
    embed.add_field(name="Result", value=rules.result_line(hit, row["paid_count"] or 0, paid_each, level,
                                                            row["paid_total"] if "paid_total" in row.keys() else None),
                    inline=False)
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
        """Messages and voice minutes that earned Energy during the surge's days."""
        start = date.fromisoformat(row["week"])
        totals = await self.bot.db.activity_totals(guild_id, start.isoformat(),
                                                   rules.last_day(start, days_of(row)).isoformat())
        return {"messages": totals["messages"], "voice": totals["voice_minutes"]}

    def current_start(self, settings, now: Optional[datetime] = None) -> date:
        return rules.current_start(now or utcnow(), settings["surge_start_day"], settings["surge_hour"], grid.ZONE)

    def ends_at(self, row, hour: int = OPEN_HOUR) -> datetime:
        """When a surge closes and pays: midnight at the end of its last day."""
        return rules.ends_at(date.fromisoformat(row["week"]), grid.ZONE, days_of(row))

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None,
                   rng: Optional[random.Random] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        from . import gamechannel
        await gamechannel.sweep(guild, db, "surges", "Energy Surge")    # a channel a closed surge left behind
        if settings["surge_start_day"] == rules.RANDOM_DAY:
            await self.tick_random(guild, settings, now, rng)
            return
        start = self.current_start(settings, now)
        for row in await db.open_surges(guild.id):
            if now >= self.ends_at(row):                      # pays the moment its days are over
                await self.close(guild, row, settings["surge_hour"])
        if settings["surge_enabled"] and await db.surge_for_week(guild.id, start.isoformat()) is None \
                and not await self.overlaps(guild.id, start):
            # A surge the bot missed posting (it was down) still starts late, while its days last.
            if grid.local_day(now) <= rules.last_day(start, await self.next_days(guild.id, settings, rng)):
                await self.start(guild, settings, start, rng)
        for row in await db.open_surges(guild.id):          # this week's, or one still running after a schedule change
            await self.update(guild, row, settings["surge_hour"])

    async def tick_random(self, guild: discord.Guild, settings, now: datetime,
                          rng: Optional[random.Random] = None) -> None:
        """A Random start day: each surge runs its days (seven, or a random 1 to 7 with Random length), and the
        next starts on a random day in the week after it ends (drawn once and saved, so members can't tell when the
        next one comes)."""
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
                                              date.fromisoformat(last["week"]) if last else None, rng,
                                              days_of(last) if last else rules.FULL_DAYS)
                await db.set_setting(guild.id, "surge_next_start", nxt.isoformat())
            await self.next_days(guild.id, settings, rng)
            if now >= rules.posts_at(nxt, hour, grid.ZONE):
                await db.set_setting(guild.id, "surge_next_start", None)
                await self.start(guild, settings, nxt, rng)
        for row in await db.open_surges(guild.id):
            await self.update(guild, row, hour)

    async def overlaps(self, guild_id: int, start: date) -> bool:
        """True when an earlier surge's days reach into this week (the start day was just moved). The new
        schedule then begins once that surge is over."""
        for row in await self.bot.db.recent_surges(guild_id, 2):
            if row["week"] < start.isoformat() and rules.last_day(date.fromisoformat(row["week"]),
                                                                  days_of(row)) >= start:
                return True
        return False

    async def next_days(self, guild_id: int, settings, rng: Optional[random.Random] = None) -> int:
        """How many days the next surge runs: seven, or with Random length the 1 to 7 drawn for it. The draw is
        saved (surge_next_days) so the admin page and the surge that posts agree, and a restart doesn't redraw."""
        if not settings["surge_random_days"]:
            return rules.FULL_DAYS
        saved = (await self.bot.db.get_settings(guild_id))["surge_next_days"]
        if saved and 1 <= saved <= rules.FULL_DAYS:
            return saved
        days = rules.random_days(rng)
        await self.bot.db.set_setting(guild_id, "surge_next_days", days)
        return days

    async def plan(self, guild_id: int, settings, start: date, kind: str,
                   days: int = rules.FULL_DAYS) -> dict[str, tuple]:
        """The goals for a `days` long surge of `kind` starting on `start`, by unit: (goal, overcharge step or None,
        goal if the surge it follows still hits or None, weekly goal). Auto-adjust works on weekly (full-week) goals;
        with Random length on, the goal, step and pending goal are then scaled to the surge's days. With auto-adjust
        off, the weekly goal is the goal setting and there's no step of its own. The third value is only set while
        the surge it follows is still running short of its goal, for the admin page."""
        units = ("messages", "voice") if kind == "both" else (kind,)
        base = {u: rules.target_for(u, settings["surge_messages"], settings["surge_voice_hours"]) for u in units}

        def fit(unit: str, weekly: Optional[int]) -> Optional[int]:
            if weekly is None or not settings["surge_random_days"]:
                return weekly
            return rules.scale(unit, weekly, days)

        if not settings["surge_auto_adjust"]:
            return {u: (fit(u, base[u]), None, None, base[u]) for u in units}
        history = [r for r in await self.bot.db.recent_surges(guild_id, 12) if r["week"] < start.isoformat()]
        plan = {}
        for unit in units:
            last = next((r for r in history if unit in goals_of(r)), None)
            if last is None:
                weekly, step = rules.auto_goal(base[unit], None, False, False)
                plan[unit] = (fit(unit, weekly), fit(unit, step), None, weekly)
                continue
            last_goal = goals_of(last)[unit]
            last_weekly = weekly_of(last, unit)
            last_auto = (last["voice_step"] if last["kind"] == "both" and unit == "voice" else last["step"]) is not None
            met = bool(last["hit_at"]) or (await self.progress(guild_id, last)).get(unit, 0) >= last_goal
            weekly, step = rules.auto_goal(base[unit], last_weekly, last_auto, met)
            pending = None
            if not met and not last["closed"]:
                pending = fit(unit, rules.auto_goal(base[unit], last_weekly, last_auto, True)[0])
            goal = fit(unit, weekly)
            plan[unit] = (goal, fit(unit, step), pending if pending != goal else None, weekly)
        return plan

    async def next_surge(self, guild_id: int, settings, now: Optional[datetime] = None) -> tuple[date, str, int]:
        """The start day, goal type and length in days of the next surge to post, for the admin page."""
        now = now or utcnow()
        db = self.bot.db
        if settings["surge_start_day"] == rules.RANDOM_DAY:
            planned = settings["surge_next_start"]
            running = await db.open_surges(guild_id)
            start = date.fromisoformat(planned) if planned and not running else (
                rules.last_day(date.fromisoformat(running[-1]["week"]), days_of(running[-1])) + timedelta(days=1)
                if running else grid.local_day(now))
        else:
            start = self.current_start(settings, now)
            if await db.surge_for_week(guild_id, start.isoformat()) is not None or await self.overlaps(guild_id, start):
                start += timedelta(days=7)
        last = next(iter(r for r in await db.recent_surges(guild_id, 2) if r["week"] < start.isoformat()), None)
        return (start, rules.next_kind(settings["surge_kind"], start, last["kind"] if last else None),
                await self.next_days(guild_id, settings))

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

    async def start(self, guild: discord.Guild, settings, monday: date, rng: Optional[random.Random] = None) -> str:
        from . import gamechannel              # gamechannel imports game_channel from here
        db = self.bot.db
        if gamechannel.category_of(guild, settings, "surge") is None \
                and game_channel(guild, settings, "surge_channel_id") is None:
            return "Energy Surge has no channel. Pick one on the admin page, or set the game channel."
        if await db.surge_for_week(guild.id, monday.isoformat()) is not None:
            return "This week's surge has already started."
        last = next(iter(r for r in await db.recent_surges(guild.id, 2) if r["week"] < monday.isoformat()), None)
        kind = rules.next_kind(settings["surge_kind"], monday, last["kind"] if last else None)
        days = await self.next_days(guild.id, settings, rng)
        plan = await self.plan(guild.id, settings, monday, kind, days)
        first = "messages" if kind == "both" else kind
        target, step, _, weekly = plan[first]
        voice_target, voice_step, _, voice_weekly = plan["voice"] if kind == "both" else (None, None, None, None)
        bonus = settings["surge_overcharge_bonus"] if settings["surge_overcharge"] else 0
        channel, temp = await gamechannel.open_channel(guild, settings, "surge", "energy-surge")
        if channel is None:
            return "Energy Surge couldn't make its channel and has no other channel to post in."
        surge_id = await db.create_surge(guild.id, monday.isoformat(), kind, target, settings["surge_payout"],
                                         settings["surge_min_energy"], voice_target, bonus, step, voice_step,
                                         days, weekly, voice_weekly)
        if surge_id is None:
            if temp:
                await gamechannel.remove(guild, channel.id, "Energy Surge")
            return "This week's surge has already started."
        await db.update_surge(surge_id, channel_id=channel.id, temp_channel=int(temp))
        if settings["surge_random_days"]:
            await db.set_setting(guild.id, "surge_next_days", None)     # the surge after this one draws afresh
        row = await db.get_surge(surge_id)
        progress = await self.progress(guild.id, row)
        message = await channel.send(embed=surge_embed(row, progress, settings["surge_hour"], settings["post_surge"],
                                                       rankbonus.span(settings, "surge")),
                                     allowed_mentions=NO_PINGS)
        await db.update_surge(surge_id, message_id=message.id)
        self.shown[surge_id] = progress
        where = f"its own channel #{channel.name}" if temp else f"#{channel.name}"
        length = f" for {rules.length_text(days)}" if settings["surge_random_days"] else ""
        return f"Energy Surge started in {where}{length}: {rules.goals_text(goals_of(row))}."

    async def update(self, guild: discord.Guild, row, hour: int = OPEN_HOUR) -> None:
        db = self.bot.db
        progress = await self.progress(guild.id, row)
        goals = goals_of(row)
        steps = steps_of(row)
        bonus = bonus_of(row)
        level = rules.overcharge_level(progress, goals, steps)
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if rules.all_hit(progress, goals) and not row["hit_at"]:
            await db.update_surge(row["id"], hit_at=utcnow().isoformat(timespec="seconds"), overcharge_level=1)
            ranked = rankbonus.span(await db.get_settings(guild.id), "surge")
            text = (f"The Grid hit **{rules.goals_text(goals)}** this week. "
                    f"Everyone with at least {row['min_energy']} Energy this week gets "
                    f"**{row['payout']}** Cipher Shards{', times their rank multiplier,' if ranked else ''} when the "
                    f"surge subsides. ")
            if bonus:
                text += (f"Overcharge is on: reach **{rules.goals_text(rules.level_goals(goals, steps, 2))}** "
                         f"and it grows to **{rules.overcharge_reward(row['payout'], bonus, 2)}**!")
            else:
                text += "Keep the Energy flowing!"
            await self.announce(channel, "⚡ Surge goal reached!", text)
        if bonus and level >= 2 and level > (row["overcharge_level"] or 0):
            await db.update_surge(row["id"], overcharge_level=level)
            nxt = rules.level_goals(goals, steps, level + 1)
            await self.announce(channel, f"⚡ Grid overcharged: x{level}!", (
                f"The Grid reached **{rules.goals_text(rules.level_goals(goals, steps, level))}**, overcharge "
                f"level {level}. The payout is now **{rules.overcharge_reward(row['payout'], bonus, level)}** Cipher "
                f"Shards each. Next: **{rules.goals_text(nxt)}** for "
                f"**{rules.overcharge_reward(row['payout'], bonus, level + 1)}**."))
        if self.shown.get(row["id"]) != progress:
            await self.refresh(guild, row["id"], progress, hour)

    async def announce(self, channel, title: str, text: str) -> None:
        if channel is None:
            return
        try:
            await channel.send(embed=discord.Embed(title=title, description=text, colour=HIT_COLOUR),
                               allowed_mentions=NO_PINGS)
        except discord.HTTPException as exc:
            log.warning("Energy Surge: couldn't announce %r: %s", title, exc)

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
            settings = await self.bot.db.get_settings(guild.id)
            await channel.get_partial_message(row["message_id"]).edit(embed=surge_embed(
                row, progress, hour, settings["post_surge"], rankbonus.span(settings, "surge")))
            self.shown[surge_id] = progress
        except discord.HTTPException as exc:
            log.warning("Energy Surge: couldn't edit surge %s: %s", surge_id, exc)

    async def close(self, guild: discord.Guild, row, hour: int = OPEN_HOUR) -> int:
        """Close a finished week's surge and pay out if it hit. Returns how many members were paid."""
        db = self.bot.db
        if not await db.close_surge(row["id"]):
            return 0
        progress = await self.progress(guild.id, row)
        paid = total = 0
        reward = reward_of(row, progress)
        settings = await db.get_settings(guild.id)
        if rules.all_hit(progress, goals_of(row)):
            monday = date.fromisoformat(row["week"])
            energy = await db.energy_by_member(guild.id, monday.isoformat(),
                                               rules.last_day(monday, days_of(row)).isoformat())
            for uid in rules.eligible(energy, row["min_energy"]):
                member = guild.get_member(uid)
                if member is None or getattr(member, "bot", False):
                    continue
                amount = reward * await rankbonus.for_member(db, settings, "surge", guild.id, uid)
                await db.change_shards(guild.id, uid, amount, f"Energy Surge week of {row['week']}")
                paid += 1
                total += amount
        await db.update_surge(row["id"], paid_count=paid, paid_reward=reward, paid_total=total,
                              overcharge_level=rules.overcharge_level(progress, goals_of(row), steps_of(row)))
        if row["temp_channel"]:
            # The surge's channel goes now, so the final tally goes to the announcement channel.
            from . import gamechannel
            channel = gamechannel.announce_channel(guild, settings, "surge")
            if channel is not None:
                try:
                    await channel.send(embed=surge_embed(await db.get_surge(row["id"]), progress, hour,
                                                         settings["post_surge"]), allowed_mentions=NO_PINGS)
                except discord.HTTPException as exc:
                    log.warning("Energy Surge: couldn't post the result of surge %s: %s", row["id"], exc)
            await gamechannel.remove(guild, row["channel_id"], "Energy Surge")
            self.shown.pop(row["id"], None)
            return paid
        await self.refresh(guild, row["id"], progress, hour)
        return paid


async def setup(bot):
    await bot.add_cog(EnergySurge(bot))
