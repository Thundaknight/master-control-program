"""The daily Telemetry Report: gathers the numbers since the last report (9 AM to 9 AM) and posts them at 09:00 Pacific.

Ported from Frostgate's Weather Station (bot/cogs/weather.py). Messages are read from Discord when the report is
made; nothing about them is stored for the report. Every text channel, thread, forum post and voice chat the bot
can read counts toward the Grid status, except channels excluded from the report and the audit channel. Busiest
channel, most reacted message and voice lines only name channels @everyone (or the report's member role) can see,
so staff channels never appear. Sector watches count wherever they are.

On Mondays the weekly demotion check runs first, so the report can count it.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import grid, raid, surge, trivia
from ..common import NO_PINGS, rank_role_name
from ..telemetry import (
    DecryptRound, DiscRound, HeistResult, RaidResult, RecognizerRound, Stats, SurgeResult, TriviaRound, WatchCount, build_embed,
    build_lines, builtin_quips, gemini_quips, merge_quips, report_window, REPORT_HOUR, thresholds_of, utc_iso,
)
from .surge import days_of, goals_of

__all__ = ["Telemetry", "gather", "make_report", "peak_people"]

log = logging.getLogger("mcp")

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".bmp")
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v")
LINK = re.compile(r"https?://\S+", re.I)
OBFUSCATED = 1 << 17     # Discord's CHANNEL_OBFUSCATED flag
HIDDEN_NAME = "___hidden___"
THREAD_TYPES = (discord.ChannelType.public_thread, discord.ChannelType.private_thread, discord.ChannelType.news_thread)
REPORT_TIME = REPORT_HOUR.replace(tzinfo=grid.ZONE)


def images_in(message) -> int:
    return sum(1 for a in message.attachments
               if (a.content_type or "").startswith("image/") or a.filename.lower().endswith(IMAGE_EXT))


def videos_in(message) -> int:
    files = sum(1 for a in message.attachments
                if (a.content_type or "").startswith("video/") or a.filename.lower().endswith(VIDEO_EXT))
    return len(LINK.findall(message.content or "")) + files


def is_hidden(channel) -> bool:
    """A channel the bot can't see. Discord lists those to bots as "___hidden___" with the CHANNEL_OBFUSCATED
    flag; the bot's own permission check catches the rest."""
    if getattr(getattr(channel, "flags", None), "value", 0) & OBFUSCATED:
        return True
    if getattr(channel, "name", None) == HIDDEN_NAME:
        return True
    me = getattr(getattr(channel, "guild", None), "me", None)
    if me is None or not hasattr(channel, "permissions_for"):
        return False
    try:
        return not channel.permissions_for(me).view_channel
    except Exception:
        return False


def is_category(channel) -> bool:
    return getattr(channel, "type", None) == discord.ChannelType.category


def is_voice(channel) -> bool:
    return getattr(channel, "type", None) == discord.ChannelType.voice


def is_forum(channel) -> bool:
    return getattr(channel, "type", None) == discord.ChannelType.forum


def lookup(guild, target_id: int):
    get = getattr(guild, "get_channel_or_thread", None) or guild.get_channel
    return get(target_id)


def room_ids(room, parent) -> set[int]:
    top = parent or room
    return {room.id, top.id, getattr(top, "category_id", None)} - {None}


def readable(channel, me) -> bool:
    perms = channel.permissions_for(me)
    return bool(perms.view_channel and perms.read_message_history)


def is_public(channel, roles) -> bool:
    for role in roles:
        try:
            if channel.permissions_for(role).view_channel:
                return True
        except Exception:
            continue
    return False


async def list_rooms(guild: discord.Guild, start: datetime) -> list[tuple]:
    """(channel or thread, parent or None) for every place people talk that the bot can see, including threads
    archived since `start` and voice channels' text chat."""
    parents = [c for c in list(guild.text_channels) + list(getattr(guild, "forums", [])) if not is_hidden(c)]
    open_threads = list(getattr(guild, "threads", []))
    rooms: list[tuple] = []
    for parent in parents:
        if not is_forum(parent):
            rooms.append((parent, None))
        threads = {t.id: t for t in open_threads if t.parent_id == parent.id and not is_hidden(t)}
        if readable(parent, guild.me):
            kinds = [{}] if is_forum(parent) else [{"private": False}] + (
                [{"private": True}] if getattr(parent.permissions_for(guild.me), "manage_threads", False) else [])
            for kind in kinds:
                try:
                    async for thread in parent.archived_threads(limit=None, **kind):
                        stamp = getattr(thread, "archive_timestamp", None)
                        if stamp is not None and stamp < start:
                            break
                        threads.setdefault(thread.id, thread)
                except discord.HTTPException as exc:
                    log.warning("Telemetry: couldn't list archived threads in #%s: %s", parent.name, exc)
        rooms += [(thread, parent) for thread in threads.values()]
    rooms += [(vc, None) for vc in getattr(guild, "voice_channels", []) if not is_hidden(vc)]
    return rooms


async def public_roles(bot, guild: discord.Guild, settings) -> list:
    roles = [guild.default_role]
    role = guild.get_role(settings["report_member_role_id"]) if settings["report_member_role_id"] else None
    if role is not None:
        roles.append(role)
    return roles


async def excluded_ids(bot, guild: discord.Guild, settings) -> set[int]:
    out = await bot.db.channels_flagged(guild.id, "excluded_from_report")
    if settings["audit_channel_id"]:
        out.add(settings["audit_channel_id"])
    return out


def peak_people(stays: list[tuple[datetime, datetime]]) -> int:
    """Most people in public voice at the same moment."""
    events = sorted([(s, 1) for s, _ in stays] + [(e, -1) for _, e in stays], key=lambda x: (x[0], x[1]))
    best = now = 0
    for _, delta in events:
        now += delta
        best = max(best, now)
    return best


async def gather(bot, guild: discord.Guild, settings, start: datetime, end: datetime) -> Stats:
    stats = Stats()
    db = bot.db
    stats.new_members = sum(1 for m in guild.members
                            if not m.bot and getattr(m, "joined_at", None) and start <= m.joined_at < end)
    rooms = await list_rooms(guild, start)
    by_id = {room.id: room for room, _ in rooms}
    for w in await db.list_watches(guild.id):
        target = lookup(guild, w["target_id"]) or by_id.get(w["target_id"])
        if target is None or is_hidden(target):
            log.warning("Telemetry: watched channel %s is gone or hidden", w["target_id"])
            continue
        stats.watches.append(WatchCount(w["kind"], w["target_id"], target.name, is_category(target)))

    excluded = await excluded_ids(bot, guild, settings)
    roles = await public_roles(bot, guild, settings)
    me = guild.me
    per_channel: dict[int, int] = {}
    for room, parent in rooms:
        ids = room_ids(room, parent)
        counted = not (ids & excluded)
        top = parent or room
        public = (counted and is_public(top, roles)
                  and getattr(room, "type", None) != discord.ChannelType.private_thread)
        if is_voice(room):
            counted = public
        watches = [w for w in stats.watches if w.target_id in ids]
        if not (counted or watches) or not readable(room, me):
            continue
        if public:
            stats.channel_names[room.id] = room.name
        try:
            async for message in room.history(limit=None, after=start, before=end):
                if message.author.bot or message.is_system():
                    continue
                if counted:
                    stats.messages += 1
                if public:
                    per_channel[room.id] = per_channel.get(room.id, 0) + 1
                    reactions = sum(r.count for r in message.reactions)
                    if reactions and (stats.top_message is None or reactions > stats.top_message[1]):
                        stats.top_message = (message.jump_url, reactions, room.id)
                for watch in watches:
                    if watch.kind == "voice":
                        continue
                    if watch.kind == "all":
                        for kind, n in (("images", images_in(message)), ("videos", videos_in(message)), ("messages", 1)):
                            watch.parts[kind] = watch.parts.get(kind, 0) + n
                        watch.per_channel[room.id] = watch.per_channel.get(room.id, 0) + 1
                        continue
                    n = {"images": images_in, "videos": videos_in}.get(watch.kind, lambda m: 1)(message)
                    if n:
                        watch.count += n
                        watch.per_channel[room.id] = watch.per_channel.get(room.id, 0) + n
        except discord.HTTPException as exc:
            log.warning("Telemetry: couldn't read #%s: %s", room.name, exc)
    if per_channel:
        stats.busiest = max(per_channel.items(), key=lambda item: item[1])
    await add_voice_time(bot, guild, stats, start, end, excluded, roles)
    s_iso, e_iso = utc_iso(start), utc_iso(end)
    if settings["report_streams"]:
        # People, not starts: restarting a share or moving channel mid-stream logs another start.
        stats.streamers = len({r["user_id"] for r in await db.stream_starts_between(guild.id, s_iso, e_iso)})
    await add_rank_changes(bot, guild, stats, s_iso, e_iso)
    await add_games(bot, guild, stats, start, end)
    catches: dict[int, int] = {}
    for row in await db.glitches_caught_between(guild.id, s_iso, e_iso):
        catches[row["winner_id"]] = catches.get(row["winner_id"], 0) + 1
    stats.glitch_catchers = list(catches.items())          # dicts keep order: first catch of the day first
    return stats


async def add_games(bot, guild, stats: Stats, start: datetime, end: datetime) -> None:
    """The results of every game round that finished in [start, end). A round goes in one report only: a solved
    Decrypt round in the report covering its solve, anything else in the one covering its end. Rounds nobody played
    are left out, apart from Decrypt's, which show as uncracked."""
    db = bot.db
    s_iso, e_iso = utc_iso(start), utc_iso(end)
    for r in await db.word_results_between(guild.id, s_iso, e_iso):
        started = datetime.fromisoformat(r["started_at"])
        minutes = None
        if r["winner_id"]:
            minutes = int((datetime.fromisoformat(r["solved_at"]) - started).total_seconds() // 60)
        # A solved round stays open until the next one (later solvers still get paid), so its word only shows
        # once it's closed.
        stats.decrypts.append(DecryptRound(started, r["word"] if r["closed"] else None, r["winner_id"], minutes,
                                           await db.late_solves(r["id"])))
    for r in await db.closed_rounds_between("diskcheck_rounds", guild.id, s_iso, e_iso):
        players = await db.disk_guesses(r["id"])
        if players:
            film = f"{r['title']} ({r['year']})" if r["year"] else r["title"]
            stats.discs.append(DiscRound(film, len(players), sum(1 for p in players if p["solved_at"]),
                                         next((p["user_id"] for p in players if p["place"] == 1), None)))
    for r in await db.closed_rounds_between("trivia_rounds", guild.id, s_iso, e_iso):
        scores = [(p["user_id"], p["correct"]) for p in await db.trivia_results(r["id"])]
        if scores:
            stats.trivia.append(TriviaRound(len(trivia.load(r["questions"])), scores))
    for r in await db.closed_rounds_between("recognizer_rounds", guild.id, s_iso, e_iso):
        guesses = [g for g in await db.quiz_guesses(r["id"]) if g["user_id"] != r["author_id"]]
        if guesses:
            stats.recognizers.append(RecognizerRound(len(guesses), sum(1 for g in guesses if g["correct"]),
                                                     r["first_id"]))
    for r in reversed(await db.recent_surges(guild.id)):
        ended = surge.ends_at(date.fromisoformat(r["week"]), grid.ZONE, days_of(r))
        goal = surge.goals_text(goals_of(r))
        if r["closed"] and start <= ended < end:
            stats.surges.append(SurgeResult(goal, bool(r["hit_at"] or r["paid_count"]), paid=r["paid_count"] or 0,
                                            level=r["overcharge_level"]))
        elif r["hit_at"] and s_iso <= r["hit_at"] < e_iso:
            stats.surges.append(SurgeResult(goal, True, closed=False))
    for r in await db.heists_resolved_between(guild.id, s_iso, e_iso):
        stats.heists.append(HeistResult(r["status"] == "cracked", len(await db.heist_stakes(r["id"])),
                                        r["payout_total"] or 0))
    raids = await db.raids_ended_between(guild.id, s_iso, e_iso)
    boss = (await db.get_settings(guild.id))["raid_boss_name"] if raids else ""
    for r in raids:
        stats.raids.append(RaidResult(r["status"] == "won", boss, sum((await db.raid_teams(r["id"])).values()),
                                      r["finisher_id"], raid.percent(r["hp"], r["max_hp"])))
    streak = await db.streak_paid_between(guild.id, s_iso, e_iso)
    stats.streak_paid = streak["paid_count"] if streak else None


async def add_rank_changes(bot, guild, stats: Stats, start: str, end: str) -> None:
    ranks = await bot.db.list_ranks(guild.id)
    roles = {r["rank_number"]: r["role_id"] for r in ranks}
    latest: dict[int, int] = {}
    for c in await bot.db.rank_changes_between(guild.id, start, end):
        if c["reason"] == "promotion":
            latest[c["user_id"]] = c["to_rank"]
    stats.rank_ups = [(uid, rank_role_name(guild, roles.get(rank), rank)) for uid, rank in latest.items()]
    today_start = utc_iso(datetime.combine(grid.local_day(), time(0), tzinfo=grid.ZONE))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    stats.demotions = sum(1 for c in await bot.db.rank_changes_between(guild.id, today_start, now)
                          if c["reason"] == "demotion")


async def add_voice_time(bot, guild, stats: Stats, start: datetime, end: datetime, excluded: set[int], roles) -> None:
    """Voice totals from the logged stays. A temporary channel (VoiceMaster's join-to-create) is usually
    deleted by report time; its stays still count through the category saved with them, but a deleted
    channel is never named as the busiest."""
    now = datetime.now(timezone.utc)
    per_voice: dict[int, float] = {}
    total = 0.0
    people: set[int] = set()
    spans: list[tuple[datetime, datetime]] = []
    watch_people: dict[int, set[int]] = {}
    for stay in await bot.db.voice_sessions_between(guild.id, utc_iso(start), utc_iso(end)):
        channel = guild.get_channel(stay["channel_id"])
        if channel is not None:
            if not is_voice(channel) or is_hidden(channel):
                continue
            ids = room_ids(channel, None)
            visibility = channel
        else:
            category = guild.get_channel(stay["category_id"]) if stay["category_id"] else None
            if category is None or is_hidden(category):
                continue            # gone, and no category to place it in
            ids = {stay["channel_id"], category.id}
            visibility = category
        began = max(datetime.fromisoformat(stay["started_at"]), start)
        ended = min(datetime.fromisoformat(stay["ended_at"]) if stay["ended_at"] else now, end)
        seconds = (ended - began).total_seconds()
        if seconds <= 0:
            continue
        for watch in stats.watches:
            if watch.target_id in ids:
                watch.voice_seconds += int(seconds)
                watch_people.setdefault(id(watch), set()).add(stay["user_id"])
                if watch.kind == "voice" and channel is not None:
                    watch.per_channel[channel.id] = watch.per_channel.get(channel.id, 0) + int(seconds)
        if ids & excluded or not is_public(visibility, roles):
            continue
        total += seconds
        people.add(stay["user_id"])
        spans.append((began, ended))
        if channel is not None:
            per_voice[channel.id] = per_voice.get(channel.id, 0) + seconds
            stats.channel_names[channel.id] = channel.name
    for watch in stats.watches:
        watch.voice_people = len(watch_people.get(id(watch), ()))
    stats.voice_seconds = int(total)
    stats.voice_people = len(people)
    stats.voice_peak = peak_people(spans)
    if per_voice:
        channel_id, seconds = max(per_voice.items(), key=lambda item: item[1])
        stats.voice_busiest = (channel_id, int(seconds))


async def make_report(bot, guild: discord.Guild, settings, now: Optional[datetime] = None, test: bool = False
                      ) -> Optional[discord.Embed]:
    yesterday, start, end = report_window(now)
    thresholds = thresholds_of(settings["report_thresholds"])
    stats = await gather(bot, guild, settings, start, end)
    lines = build_lines(stats, thresholds, monday=end.date().weekday() == 0)
    if not lines:
        return None
    today = end.date()
    quips = builtin_quips(lines, today, guild.name)
    if settings["report_ai"]:
        quips = merge_quips(await gemini_quips(lines, stats, today, thresholds, server=guild.name,
                                               server_id=guild.id), quips)
    return build_embed(lines, quips, start, yesterday, test=test)


def can_post(channel) -> bool:
    perms = channel.permissions_for(channel.guild.me)
    return perms.view_channel and perms.send_messages and perms.embed_links


class Telemetry(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.daily.start()

    async def cog_unload(self) -> None:
        self.daily.cancel()

    @tasks.loop(time=REPORT_TIME)
    async def daily(self) -> None:
        today = grid.local_day()
        for guild in list(self.bot.guilds):
            try:
                if today.weekday() == 0:
                    await self.bot.engine.weekly_demotions(guild, today)   # idempotent; first so it's counted
                await self.post(guild)
            except Exception:
                log.exception("Telemetry failed in %s", guild.id)

    @daily.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def post(self, guild: discord.Guild, test: bool = False, now: Optional[datetime] = None) -> str:
        """Post yesterday's report to the report channel, or with `test` to the audit channel. Returns what
        happened, for the admin page and commands."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        today = grid.local_day(now).isoformat()
        if test:
            channel_id = settings["audit_channel_id"]
            if channel_id is None:
                return "Set an audit channel first: the test report is posted there."
        else:
            if not settings["report_enabled"]:
                return "The Telemetry report is off."
            if settings["report_last_posted"] == today:
                return "Today's report was already posted."
            channel_id = settings["report_channel_id"]
            if channel_id is None:
                return "The Telemetry report has no channel."
        channel = guild.get_channel(channel_id)
        if channel is None or not can_post(channel):
            return "I can't post in that channel. I need View Channel, Send Messages and Embed Links there."
        if not test:
            cutoff = utc_iso((now or datetime.now(timezone.utc)) - timedelta(days=30))
            await db.prune_voice(cutoff)
            await db.prune_streams(cutoff)
        embed = await make_report(self.bot, guild, settings, now=now, test=test)
        if embed is None:
            if test:
                await channel.send("Telemetry test: nothing happened yesterday, so there would be no post today.",
                                   allowed_mentions=NO_PINGS)
                return f"Nothing to report for yesterday. A note was posted in #{channel.name}."
            await db.set_setting(guild.id, "report_last_posted", today)
            return "Nothing to report for yesterday."
        await channel.send(embed=embed, allowed_mentions=NO_PINGS)
        if not test:
            await db.set_setting(guild.id, "report_last_posted", today)
        return f"Posted the report in #{channel.name}."


async def setup(bot):
    await bot.add_cog(Telemetry(bot))
