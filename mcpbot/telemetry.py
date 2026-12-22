"""The daily Telemetry Report: yesterday's activity, written up as a Grid diagnostic.

Ported from Frostgate's Arctic Academy Weather Station (bot/weather.py) and re-themed: the temperature becomes a
Grid status, guild joins become rank upgrades, and the Decrypt the Grid result is added.

Pure parts only (no Discord calls apart from building the embed): the day's window, the Grid status, the report
lines, built-in flavour text, and the optional Gemini call. Gathering the numbers and posting live in
`mcpbot/cogs/telemetry.py`.

Gemini only ever sees counts, channel names and the date. It writes the flavour text; every number, name and link
in the post comes from the bot. Its reply is cleaned (no mentions, links or numbers, short lines), and any failure
falls back to the built-in text.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional

import aiohttp
import discord

from . import aiusage
from .grid import ZONE

log = logging.getLogger("mcp")

TITLE = "⚡ Telemetry Report"
COLOUR = discord.Colour(0x00F0FF)
DEFAULT_THRESHOLDS = (40, 100, 200, 350)
CONDITIONS = ("DORMANT", "IDLE", "STABLE", "ENERGIZED", "POWER SURGE")
CONDITION_EMOJI = ("⬛", "🟦", "🔷", "⚡", "🌩️")
BAND_LOAD = ((0, 20), (20, 45), (45, 70), (70, 95), (95, 150))   # Grid load % at the start and end of each band
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
QUIP_MAX = 160
VOICE_SECONDS_PER_UNIT = 300   # every five minutes in voice counts as one message
WATCH_KINDS = ("images", "videos", "messages", "voice", "all")
WATCH_PARTS = ("images", "videos", "messages", "voice")   # what "all" stands for
REPORT_HOUR = time(9, 0)       # Pacific: the report posts then, and each report covers 9 AM to 9 AM
WATCH_PART_LABELS = {"images": "Images", "videos": "Videos and links", "messages": "Messages", "voice": "Voice time"}
INDENT = " └ "            # an em space: Discord drops ordinary leading spaces


# ---- sector watch kinds -------------------------------------------------------------------------
def watch_parts(kinds) -> set[str]:
    """The single counts behind stored watch kinds: "all" stands for every one."""
    out: set[str] = set()
    for kind in kinds:
        out |= set(WATCH_PARTS) if kind == "all" else ({kind} & set(WATCH_PARTS))
    return out


def watch_rows(picked) -> list[str]:
    """The kinds to store for the counts picked: just "all" when every one is picked, else one per count."""
    parts = watch_parts(picked)
    return ["all"] if parts == set(WATCH_PARTS) else [k for k in WATCH_PARTS if k in parts]


def watch_label(picked) -> str:
    """"All (images, videos, messages, voice)" when every count is picked, else the picked ones."""
    parts = watch_parts(picked)
    if parts == set(WATCH_PARTS):
        return "All (images, videos, messages, voice)"
    return ", ".join(WATCH_PART_LABELS[k] for k in WATCH_PARTS if k in parts) or "Nothing"


# ---- the day ---------------------------------------------------------------------------------
def report_window(now: Optional[datetime] = None) -> tuple[date, datetime, datetime]:
    """(yesterday's date, the window's start, its end) in Pacific time, for a report made `now`. The window runs
    from one report to the next: 9 AM yesterday up to (not including) 9 AM today, so nothing falls between two
    reports. The post is still dated yesterday."""
    today = (now or datetime.now(timezone.utc)).astimezone(ZONE).date()
    yesterday = today - timedelta(days=1)
    return (yesterday, datetime.combine(yesterday, REPORT_HOUR, tzinfo=ZONE),
            datetime.combine(today, REPORT_HOUR, tzinfo=ZONE))


def utc_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


# ---- the Grid status ---------------------------------------------------------------------------
def parse_thresholds(text: Any) -> tuple[int, ...]:
    """Four rising whole numbers ("40,100,200,350"). Raises ValueError with a message for the admin."""
    try:
        values = tuple(int(part) for part in str(text).replace(" ", "").split(","))
    except ValueError:
        raise ValueError("The Grid status thresholds must be whole numbers.")
    if len(values) != len(CONDITIONS) - 1:
        raise ValueError(f"Give exactly {len(CONDITIONS) - 1} thresholds.")
    if values[0] < 1 or any(b <= a for a, b in zip(values, values[1:])):
        raise ValueError("The thresholds must start at 1 or more and each be bigger than the one before.")
    return values


def thresholds_of(text: Any) -> tuple[int, ...]:
    try:
        return parse_thresholds(text)
    except (ValueError, TypeError):
        return DEFAULT_THRESHOLDS


def activity_units(messages: int, voice_seconds: int) -> int:
    return messages + voice_seconds // VOICE_SECONDS_PER_UNIT


def band_of(units: int, thresholds: tuple[int, ...] = DEFAULT_THRESHOLDS) -> int:
    return sum(units >= t for t in thresholds)


def reading(units: int, thresholds: tuple[int, ...] = DEFAULT_THRESHOLDS) -> tuple[int, str, str]:
    """(Grid load %, status, emoji). Within a band the load slides with activity; the top band (Power Surge)
    climbs from 95% at the last threshold to 150% at twice it, and stops there."""
    band = band_of(units, thresholds)
    low = 0 if band == 0 else thresholds[band - 1]
    high = thresholds[band] if band < len(thresholds) else 2 * thresholds[-1]
    share = min(1.0, (units - low) / (high - low))
    start, end = BAND_LOAD[band]
    load = math.floor(start + share * (end - start) + 0.5)   # round half up
    return load, CONDITIONS[band], CONDITION_EMOJI[band]


def duration(seconds: int) -> str:
    """"9h 40m", "35m", "2h", "under a minute"."""
    minutes = int(seconds) // 60
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    return " ".join(x for x in (f"{hours}h" if hours else "", f"{minutes}m" if minutes else "") if x)


def plural(n: int, word: str, many: Optional[str] = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def programs(n: int) -> str:
    return plural(n, "program")


# ---- yesterday's numbers ----------------------------------------------------------------------
@dataclass
class WatchCount:
    """One watched channel or category ("sector") and what it counted yesterday."""
    kind: str                         # images, videos, messages, voice or all
    target_id: int
    name: str
    is_category: bool = False
    count: int = 0
    per_channel: dict[int, int] = field(default_factory=dict)
    parts: dict[str, int] = field(default_factory=dict)          # "all": images, videos, messages
    voice_seconds: int = 0
    voice_people: int = 0

    @property
    def shows_voice(self) -> bool:
        return self.kind in ("voice", "all") and self.voice_seconds >= 60

    @property
    def has_news(self) -> bool:
        return bool(self.count or any(self.parts.values()) or self.shows_voice)

    @property
    def busiest(self) -> Optional[int]:
        if not self.per_channel:
            return None
        top = max(self.per_channel.values())
        leaders = [cid for cid, n in self.per_channel.items() if n == top]
        if not top or len(leaders) != 1 or (not self.is_category and leaders[0] == self.target_id):
            return None
        return leaders[0]


@dataclass
class Stats:
    messages: int = 0
    busiest: Optional[tuple[int, int]] = None           # (channel id, messages)
    top_message: Optional[tuple[str, int, int]] = None  # (jump url, reactions, channel id)
    new_members: int = 0
    rank_ups: list[tuple[int, str]] = field(default_factory=list)   # (user id, new rank's role name)
    demotions: int = 0
    streams: int = 0
    streamers: int = 0
    decrypt: Optional[tuple[Optional[str], Optional[int], Optional[int]]] = None   # (word or None while open, winner id, minutes to solve)
    glitch_catchers: list[tuple[int, int]] = field(default_factory=list)  # (user id, glitches caught), first catch first
    watches: list[WatchCount] = field(default_factory=list)
    voice_seconds: int = 0
    voice_people: int = 0
    voice_peak: int = 0
    voice_busiest: Optional[tuple[int, int]] = None     # (voice channel id, seconds)
    channel_names: dict[int, str] = field(default_factory=dict)      # for Gemini; never mentions


@dataclass
class Line:
    key: str
    text: str
    count: int    # the number behind it; for "activity", the status band


KIND_TEXT = {
    "images": ("📸", "image", "images"),
    "videos": ("🎬", "video or link", "videos and links"),
    "messages": ("💬", "message", "messages"),
}

_DECORATION = re.compile(r"[─-╿▀-▟▬▭]+")


def tidy_name(name: str) -> str:
    return " ".join(_DECORATION.sub(" ", name).split()) or name


def heading(name: str) -> str:
    name = tidy_name(name)
    return f"**{name}**" if not name[:1].isalnum() else f"📡 **{name.upper()}**"


def sector_block(n: int, watches: list[WatchCount]) -> Line:
    """A watched channel or category as a small block: its name, one indented row per count, its busiest channel.
    Several watches on the same target share one block."""
    first = watches[0]
    counts: dict[str, int] = {}
    for w in watches:
        found = w.parts if w.kind == "all" else ({w.kind: w.count} if w.kind != "voice" else {})
        for kind, value in found.items():
            counts.setdefault(kind, value)
    rows = [heading(first.name) if first.is_category else f"📡 <#{first.target_id}>"]
    rows += [f"{INDENT}{emoji} **{counts[k]}** {one if counts[k] == 1 else many}"
             for k, (emoji, one, many) in KIND_TEXT.items() if counts.get(k)]
    voiced = next((w for w in watches if w.shows_voice), None)
    if voiced is not None:
        rows.append(f"{INDENT}🎙️ **{duration(voiced.voice_seconds)}** in voice ({plural(voiced.voice_people, 'program')})")
    ranked = sorted(watches, key=lambda w: w.kind not in ("messages", "all"))
    busiest = next((w.busiest for w in ranked if w.busiest is not None), None)
    if busiest is not None:
        rows.append(f"{INDENT}most active: <#{busiest}>")
    return Line(f"watch{n}", "\n".join(rows), sum(counts.values()))


def build_lines(stats: Stats, thresholds: tuple[int, ...] = DEFAULT_THRESHOLDS, monday: bool = False) -> list[Line]:
    """The report's lines, in order. Anything with nothing to report is left out."""
    lines: list[Line] = []
    units = activity_units(stats.messages, stats.voice_seconds)
    if stats.messages or stats.voice_seconds >= 60:
        load, condition, emoji = reading(units, thresholds)
        what = " and ".join(x for x in (
            plural(stats.messages, "message") if stats.messages else "",
            f"{duration(stats.voice_seconds)} in voice" if stats.voice_seconds >= 60 else "") if x)
        lines.append(Line("activity", f"{emoji} **Grid status: {condition} ({load}% load)**: {what} across the Grid",
                          band_of(units, thresholds)))
    if stats.new_members:
        lines.append(Line("new_members", f"👋 **{stats.new_members}** new {'program' if stats.new_members == 1 else 'programs'} "
                                         "joined the Grid", stats.new_members))
    if stats.voice_people and stats.voice_seconds >= 60:
        rows = [f"🎙️ **{programs(stats.voice_people)}** spent **{duration(stats.voice_seconds)}** in voice"]
        if stats.voice_busiest:
            channel_id, seconds = stats.voice_busiest
            rows.append(f"{INDENT}busiest: <#{channel_id}> ({duration(seconds)})")
        if stats.voice_peak > 1:
            rows.append(f"{INDENT}peak: {stats.voice_peak} programs at once")
        lines.append(Line("voice", "\n".join(rows), stats.voice_people))
    if stats.rank_ups:
        shown = ", ".join(f"<@{uid}> to {name}" for uid, name in stats.rank_ups[:8])
        more = f" and {len(stats.rank_ups) - 8} more" if len(stats.rank_ups) > 8 else ""
        lines.append(Line("rank_ups", f"⬆️ **{plural(len(stats.rank_ups), 'rank upgrade')}**: {shown}{more}",
                          len(stats.rank_ups)))
    if monday and stats.demotions:
        lines.append(Line("demotions", f"⬇️ **{stats.demotions}** {'program' if stats.demotions == 1 else 'programs'} "
                                       "lost signal in the weekly check", stats.demotions))
    if stats.streams:
        who = f" by {programs(stats.streamers)}" if stats.streamers > 1 else ""
        lines.append(Line("streams", f"🔴 **{plural(stats.streams, 'live stream')}**{who}", stats.streams))
    groups: dict[int, list[WatchCount]] = {}
    for w in stats.watches:
        groups.setdefault(w.target_id, []).append(w)
    for n, target_id in enumerate(groups, 1):
        group = [w for w in groups[target_id] if w.has_news]
        if group:
            lines.append(sector_block(n, group))
    if stats.busiest:
        channel_id, count = stats.busiest
        lines.append(Line("busiest", f"🔥 <#{channel_id}> was the busiest channel ({plural(count, 'message')})", count))
    if stats.top_message:
        url, reactions, channel_id = stats.top_message
        lines.append(Line("top_message", f"🏆 Most reacted message ({plural(reactions, 'reaction')}) in <#{channel_id}>: "
                                         f"[jump to it]({url})", reactions))
    if stats.decrypt:
        word, winner, minutes = stats.decrypt
        if winner:
            took = f" in {duration(minutes * 60)}" if minutes is not None else ""
            key = f"**{word}**, " if word else ""            # no word while the round is still open
            text = f"🔐 Decrypt the Grid: {key}cracked by <@{winner}>{took}"
        else:
            text = f"🔐 Decrypt the Grid: **{word}** went uncracked"
        lines.append(Line("decrypt", text, 1 if winner else 0))
    if stats.glitch_catchers:
        lines.append(glitch_line(stats.glitch_catchers))
    return lines


def glitch_line(catchers: list[tuple[int, int]]) -> Line:
    """"👾 **2 programs** found glitches. Congrats to <@1> and <@2> (x2)!" (mentions in an embed don't ping)."""
    n = len(catchers)
    names = [f"<@{uid}>" + (f" (x{count})" if count > 1 else "") for uid, count in catchers[:10]]
    if n > 10:
        names.append(f"{n - 10} more")
    shown = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    found = "found a glitch" if n == 1 and catchers[0][1] == 1 else "found glitches"
    return Line("glitches", f"👾 **{programs(n)}** {found}. Congrats to {shown}!", n)


# ---- built-in flavour text ---------------------------------------------------------------------
DAY_QUIPS: tuple[tuple[str, ...], ...] = (
    ("The Grid went dark. Somebody reboot the light cycles.", "Not a single packet moved. The Recognizers got bored."),
    ("Low hum on the Grid. Plenty of bandwidth for you.", "A quiet cycle. The data streams barely flickered."),
    ("Steady current across every sector. Nice and stable.", "Programs online, signals clean. A solid cycle."),
    ("The Grid lit up. Light trails everywhere.", "Energy levels climbing. The Recognizers are taking notes."),
    ("Power surge! The Grid is running hot.", "Overclocked and glowing. Someone check the cooling."),
)
# {server} is the server's live Discord name ("programs" when there's none).
OPENERS = (
    "Good morning, {server}. Grid diagnostics complete.",
    "Greetings, programs. Here is your daily Grid diagnostic.",
    "Systems online. Good morning, {server}.",
    "Rise and compile, programs. Telemetry is in.",
)
WEEKDAY_OPENERS = {
    0: "Monday. The Grid reboots, whether you like it or not. Good morning, programs.",
    4: "It's Friday. Light cycles are fueled and ready. Good morning, {server}.",
}
SIGNOFFS = ("End of line.", "See you on the Grid.", "Keep your disc close. End of line.", "Stay in the light. End of line.")


def server_label(name: Any) -> str:
    """A server's name made safe for a one-line post or prompt: one line, no markdown, mention or link
    characters, at most 100 characters. Empty when there's nothing usable."""
    return clean(name, 100)


def builtin_quips(lines: list[Line], today: date, server: str = "") -> dict[str, str]:
    """{"opener", "summary", "signoff"}: the same day always gives the same picks. `server` is the
    server's Discord name, used in the greetings."""
    rng = random.Random(today.toordinal())
    band = next((line.count for line in lines if line.key == "activity"), 0)
    opener = (WEEKDAY_OPENERS.get(today.weekday()) or rng.choice(OPENERS)).replace(
        "{server}", server_label(server) or "programs")
    summary = rng.choice(DAY_QUIPS[min(band, len(DAY_QUIPS) - 1)])
    return {"opener": opener, "summary": summary, "signoff": rng.choice(SIGNOFFS)}


# ---- Gemini ------------------------------------------------------------------------------------
_MENTION = re.compile(r"<[@#][!&]?\d+>|<a?:\w+:\d+>")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)


def clean(text: Any, limit: int = QUIP_MAX) -> str:
    """Make AI text safe to post: one line, no mentions or links, no markdown tricks, capped length."""
    if not isinstance(text, str):
        return ""
    text = _URL.sub("", _MENTION.sub("", text))
    for ch in "@`*_|[]#":
        text = text.replace(ch, "")
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    return text


def facts_for_ai(lines: list[Line], stats: Stats, today: date,
                 thresholds: tuple[int, ...] = DEFAULT_THRESHOLDS) -> dict[str, Any]:
    """What Gemini is told: counts and channel names only. No usernames, no message text."""
    facts: dict[str, Any] = {}
    for line in lines:
        if line.key == "activity":
            load, condition, _ = reading(activity_units(stats.messages, stats.voice_seconds), thresholds)
            facts["activity"] = {"messages": stats.messages, "voice_minutes": stats.voice_seconds // 60,
                                 "grid_load_percent": load, "status": condition,
                                 "scale": "dormant is a dead quiet day, power surge is a rare, very busy day"}
        elif line.key == "busiest" and stats.busiest:
            facts["busiest"] = {"channel": stats.channel_names.get(stats.busiest[0], "a channel"),
                                "messages": stats.busiest[1]}
        elif line.key == "voice":
            facts["voice"] = {"people": stats.voice_people, "minutes": stats.voice_seconds // 60}
        elif line.key == "decrypt" and stats.decrypt:
            facts["word_game"] = {"solved": bool(stats.decrypt[1])}
        elif line.key.startswith("watch"):
            facts[line.key] = {"sector": tidy_name(line.text.split("\n")[0].replace("*", "").replace("📡", "")),
                               "count": line.count}
        else:
            facts[line.key] = line.count
    return {"today": f"{today:%A %B} {today.day}", "facts": facts}


def prompt_for(lines: list[Line], stats: Stats, today: date, thresholds: tuple[int, ...] = DEFAULT_THRESHOLDS,
               server: str = "") -> str:
    """The Gemini prompt. Besides the counts, only the server's own name goes in."""
    name = server_label(server)
    called = f" called {name}" if name else ""
    greet = name or "the server's members"
    return (
        "You write the flavour text for 'Telemetry Report', a daily morning post in a friendly gaming "
        f"community's Discord{called}. The server's theme is computer networks and the movie Tron: "
        "members are programs on the Grid, the bot is the Master Control Program. The post reports yesterday's "
        "activity as a Grid diagnostic. The bot lists every number itself.\n"
        "Reply with JSON only, shaped {\"opener\": str, \"summary\": str, \"signoff\": str}.\n"
        f"- opener: one sentence greeting {greet} for the morning, in the Grid's voice.\n"
        "- summary: one playful sentence under 140 characters about how the day felt, as Grid telemetry. It must fit "
        "the status: a dormant day is dark and still, a power surge is bright and wild.\n"
        "- signoff: a short closing line; 'End of line.' style endings are welcome.\n"
        "- Use no digits or numbers at all, never invent facts, no names of people, no links, no @mentions, "
        "no hashtags.\n"
        "Yesterday's numbers:\n" + json.dumps(facts_for_ai(lines, stats, today, thresholds))
    )


def parse_ai(text: str) -> Optional[dict[str, str]]:
    """Gemini's cleaned opener, summary and sign-off, or None if the reply isn't usable. A part that is missing,
    empty or contains a digit is left blank, so the built-in text is used for it."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    out = {}
    for key, limit in (("opener", 200), ("summary", QUIP_MAX), ("signoff", 120)):
        value = clean(data.get(key), limit)
        out[key] = "" if re.search(r"\d", value) else value
    return out if any(out.values()) else None


# Gemini answers these when it's busy or briefly down ("model is overloaded"); they usually pass in seconds.
GEMINI_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
GEMINI_RETRY_DELAYS = (3.0, 10.0)           # seconds to wait before the 2nd and 3rd tries


async def gemini_text(prompt: str, *, temperature: float = 1.0, json_reply: bool = True,
                      session: Optional[aiohttp.ClientSession] = None, label: str = "Gemini",
                      retry_delays: tuple[float, ...] = GEMINI_RETRY_DELAYS, timeout: float = 30) -> Optional[str]:
    """One Gemini call over plain REST, tried again after `retry_delays` when Gemini is busy or down (HTTP 429/5xx,
    a dropped connection or a timeout). None on no key, any other error, or every try failing. Each try has `timeout`
    seconds (a `session` passed in keeps its own).
    Never logs the key. AI Usage gets one row per try."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    config: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": 1024}
    if json_reply:
        config["responseMimeType"] = "application/json"
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": config}
    own = session is None
    http = session or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout))
    try:
        for attempt in range(len(retry_delays) + 1):
            if attempt:
                await asyncio.sleep(retry_delays[attempt - 1])
            text, again = await _gemini_try(http, model, key, body, label, attempt + 1)
            if text is not None or not again:
                return text
        log.warning("%s: Gemini still failing after %d tries, giving up", label, len(retry_delays) + 1)
        return None
    finally:
        if own:
            await http.close()


async def _gemini_try(http, model: str, key: str, body: dict, label: str, attempt: int) -> tuple[Optional[str], bool]:
    """(text, worth another try). One try of gemini_text."""
    data: Any = None
    try:
        async with http.post(GEMINI_URL.format(model=model), json=body,
                             headers={"x-goog-api-key": key, "Content-Type": "application/json"}) as resp:
            if resp.status != 200:
                log.warning("%s: Gemini answered HTTP %s (try %d)", label, resp.status, attempt)
                await aiusage.record(label, model, ok=False)
                return None, resp.status in GEMINI_RETRY_STATUSES
            data = await resp.json()
        await aiusage.record(label, model, data)          # token counts only, for Audit > AI Usage
        return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]), False
    except (aiohttp.ClientError, TimeoutError) as exc:
        log.warning("%s: Gemini failed (%s, try %d)", label, type(exc).__name__, attempt)
        if data is None:
            await aiusage.record(label, model, ok=False)
        return None, data is None                          # the connection broke: worth another try
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        log.warning("%s: Gemini's reply had no text (%s)", label, type(exc).__name__)
        if data is None:
            await aiusage.record(label, model, ok=False)
        return None, False


async def gemini_quips(lines: list[Line], stats: Stats, today: date, thresholds: tuple[int, ...] = DEFAULT_THRESHOLDS,
                       session: Optional[aiohttp.ClientSession] = None, server: str = "") -> Optional[dict[str, str]]:
    if not lines:
        return None
    text = await gemini_text(prompt_for(lines, stats, today, thresholds, server), session=session, label="Telemetry")
    if text is None:
        return None
    result = parse_ai(text)
    if result is None:
        log.warning("Telemetry: Gemini's answer wasn't usable, using the built-in quips")
    return result


def merge_quips(ai: Optional[dict[str, str]], fallback: dict[str, str]) -> dict[str, str]:
    return {key: (ai or {}).get(key) or fallback[key] for key in ("opener", "summary", "signoff")}


# ---- the post ----------------------------------------------------------------------------------
def build_embed(lines: list[Line], quips: dict[str, Any], start: datetime, yesterday: date, test: bool = False
                ) -> discord.Embed:
    """`start` is 9 AM yesterday (Pacific). The post names `yesterday` as a Discord timestamp at noon UTC that
    day, which shows that same date in every time zone from UTC-11 to UTC+11 (9 AM Pacific would already be
    the next day in Asia and Australia)."""
    noon = datetime.combine(yesterday, time(12), tzinfo=timezone.utc)
    parts = [quips["opener"], f"Telemetry for <t:{int(noon.timestamp())}:D> is in. Here's what crossed the Grid.", ""]
    parts += [line.text for line in lines]
    parts += ["", f"*{quips['summary']}*", "", quips["signoff"]]
    embed = discord.Embed(title=TITLE, description="\n".join(parts)[:4000], colour=COLOUR)
    if test:                                 # no footer on the real post: the sign-off ends it
        embed.set_footer(text="Test, posted on request")
    return embed
