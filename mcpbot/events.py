"""Event planner rules: repeat dates, reminder times, the auto start window and the game poll.

An event is a plan: a name, a planning channel, a voice channel, a first date and a start time in Pacific time, a
repeat, and options. Each date it runs on gets its own Discord scheduled event and posts. MCP works on one date at a
time and sets up the next date when the current one finishes (done, cancelled or skipped).

Pure logic: no Discord calls. The cog (cogs/events.py) does the Discord work.
"""
from __future__ import annotations

import calendar
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Mapping, Optional, Sequence

from .grid import ZONE

REPEATS = {
    "once": "One time",
    "daily": "Daily",
    "weekly": "Weekly",
    "biweekly": "Every 2 weeks",
    "monthly_weekday": "Monthly (same weekday)",
    "monthly_date": "Monthly (same date)",
}
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
ORDINALS = ("first", "second", "third", "fourth", "last")
UNITS = ("hours", "minutes")
STATUSES = {"scheduled": "Scheduled", "live": "Live", "done": "Done", "cancelled": "Cancelled", "skipped": "Skipped"}
POLL_MAX = 10              # Discord allows at most 10 answers
POLL_ANSWER_MAX = 55       # and 55 characters an answer
POLL_MAX_HOURS = 768       # and 32 days
NAME_MAX = 100             # a Discord scheduled event name
DESCRIPTION_MAX = 1000     # and its description
SUGGESTIONS_PER_MEMBER = 3
TAG_MAX = 30
TAGS_MAX = 10             # on one event or game
REMINDER_MAX_MINUTES = 14 * 24 * 60
LOOKAHEAD_DAYS = 400       # how far the next date is looked for


def parse_hhmm(text: str) -> time:
    """'19:00' or '7:00' as a time. Raises ValueError for anything else."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", text or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("Use a time like 19:00.")
    return time(int(m.group(1)), int(m.group(2)))


def clock_text(hhmm: str) -> str:
    """'19:00' as '7:00 PM'."""
    t = parse_hhmm(hhmm)
    return f"{(t.hour % 12) or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def start_on(day: date, hhmm: str) -> datetime:
    """The UTC start of an event on a Pacific `day` at `hhmm`."""
    return datetime.combine(day, parse_hhmm(hhmm), ZONE).astimezone(timezone.utc)


def _add_months(day: date, months: int) -> tuple[int, int]:
    total = day.year * 12 + day.month - 1 + months
    return total // 12, total % 12 + 1


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The nth (1-4) weekday of a month, or the last one for n = 5."""
    days = [d for d in range(1, calendar.monthrange(year, month)[1] + 1) if date(year, month, d).weekday() == weekday]
    return date(year, month, days[-1] if n >= 5 else days[n - 1])


def week_of_month(day: date) -> int:
    """1-4 for the first to fourth weekday of its kind in the month, 5 when it's also the last (a fifth one)."""
    n = (day.day - 1) // 7 + 1
    return 5 if n >= 5 else n


def occurrence(first: date, repeat: str, index: int) -> Optional[date]:
    """The `index`th date (0 = the first) an event runs on."""
    if index < 0:
        return None
    if repeat == "once":
        return first if index == 0 else None
    if repeat == "daily":
        return first + timedelta(days=index)
    if repeat == "weekly":
        return first + timedelta(weeks=index)
    if repeat == "biweekly":
        return first + timedelta(weeks=2 * index)
    year, month = _add_months(first, index)
    if repeat == "monthly_date":
        return date(year, month, min(first.day, calendar.monthrange(year, month)[1]))
    if repeat == "monthly_weekday":
        return _nth_weekday(year, month, first.weekday(), week_of_month(first))
    raise ValueError(f"unknown repeat {repeat}")


def dates_between(first: date, repeat: str, start: date, end: date) -> list[date]:
    """Every date the event runs on from `start` to `end` (inclusive), for the calendar."""
    out, i = [], 0
    if repeat in ("daily", "weekly", "biweekly") and start > first:
        step = {"daily": 1, "weekly": 7, "biweekly": 14}[repeat]
        i = max(0, (start - first).days // step)
    elif repeat.startswith("monthly") and start > first:
        i = max(0, (start.year - first.year) * 12 + start.month - first.month - 1)
    while True:
        day = occurrence(first, repeat, i)
        if day is None or day > end:
            return out
        if day >= start:
            out.append(day)
        i += 1
        if i > 5000:
            return out


def next_start(first: date, repeat: str, hhmm: str, after: datetime) -> Optional[datetime]:
    """The first start (UTC) strictly after `after`, or None when a one-time event is past."""
    local = after.astimezone(ZONE).date()
    for day in dates_between(first, repeat, min(first, local) if repeat == "once" else max(first, local - timedelta(days=1)),
                             local + timedelta(days=LOOKAHEAD_DAYS)):
        at = start_on(day, hhmm)
        if at > after:
            return at
    return None


def repeat_text(first: date, repeat: str, hhmm: str) -> str:
    """'Every Friday at 7:00 PM' and the like, Pacific time."""
    at = clock_text(hhmm)
    day = DAY_NAMES[first.weekday()]
    if repeat == "once":
        return f"{day}, {first:%B} {first.day}, {first.year} at {at}"
    if repeat == "daily":
        return f"Every day at {at}"
    if repeat == "weekly":
        return f"Every {day} at {at}"
    if repeat == "biweekly":
        return f"Every other {day} at {at}"
    if repeat == "monthly_date":
        return f"Monthly on day {first.day} at {at}"
    return f"The {ORDINALS[week_of_month(first) - 1]} {day} of each month at {at}"


# ---- reminders -----------------------------------------------------------------------------------------------------
def offset(amount: int, unit: str) -> timedelta:
    return timedelta(hours=amount) if unit == "hours" else timedelta(minutes=amount)


SIGNUP_UNITS = ("days", "hours")
SIGNUP_MAX_DAYS = 60


def signup_opens(starts_at: datetime, amount: int, unit: str) -> Optional[datetime]:
    """When a date's signup post (and its Discord event) go up: `amount` days or hours before the start. 0 means as
    soon as the date is set up (None)."""
    if not amount:
        return None
    return starts_at - (timedelta(days=amount) if unit == "days" else timedelta(hours=amount))


def signup_open(starts_at: datetime, amount: int, unit: str, now: datetime) -> bool:
    opens = signup_opens(starts_at, amount, unit)
    return opens is None or now >= opens


def signup_text(amount: int, unit: str) -> str:
    if not amount:
        return "as soon as the date is set up"
    word = ("day" if unit == "days" else "hour") + ("" if amount == 1 else "s")
    return f"{amount} {word} before the start"


def offset_text(amount: int, unit: str) -> str:
    word = ("hour" if unit == "hours" else "minute") + ("" if amount == 1 else "s")
    return f"{amount} {word} before"


def reminder_due(starts_at: datetime, amount: int, unit: str, now: datetime, created_at: datetime) -> bool:
    """A reminder is due once its time comes, until the start. One whose time had already passed when the date was
    set up is skipped, so a date set up two hours ahead doesn't fire its 24 hour reminder at once."""
    due = starts_at - offset(amount, unit)
    return due <= now < starts_at and due >= created_at - timedelta(minutes=2)


# ---- auto start -----------------------------------------------------------------------------------------------------
def window(starts_at: datetime, minutes: int) -> tuple[datetime, datetime]:
    return starts_at - timedelta(minutes=minutes), starts_at + timedelta(minutes=minutes)


def in_window(starts_at: datetime, minutes: int, now: datetime) -> bool:
    lo, hi = window(starts_at, minutes)
    return lo <= now <= hi


def should_start(starts_at: datetime, minutes: int, now: datetime, signed_up: Iterable[int],
                 in_voice: Iterable[int]) -> bool:
    """Start the Discord event: someone who signed up is in the voice channel inside the window."""
    return in_window(starts_at, minutes, now) and bool(set(signed_up) & set(in_voice))


def window_missed(starts_at: datetime, minutes: int, now: datetime) -> bool:
    return now > window(starts_at, minutes)[1]


# ---- games and the poll ---------------------------------------------------------------------------------------------
def clean_game(name: str) -> str:
    """A suggestion as it shows: trimmed, single spaces, at most Discord's 55 characters for a poll answer."""
    text = re.sub(r"\s+", " ", (name or "").strip())
    return text[:POLL_ANSWER_MAX].strip()


def game_key(name: str) -> str:
    """What makes two suggestions the same game: 'Lethal  company!' and 'lethal company' match."""
    return re.sub(r"[^0-9a-z]+", "", clean_game(name).casefold())


@dataclass
class Option:
    key: str
    name: str
    votes_hint: int = 0       # how many suggested it
    remembered: bool = False


def parse_tags(text: Optional[str]) -> list[str]:
    """'Guest night, co-op' as a list of tags: trimmed, no repeats (case doesn't matter), at most TAGS_MAX."""
    out: list[str] = []
    seen: set[str] = set()
    for part in (text or "").split(","):
        tag = re.sub(r"\s+", " ", part.strip().lstrip("#")).strip()[:TAG_MAX].strip()
        if tag and tag.casefold() not in seen:
            seen.add(tag.casefold())
            out.append(tag)
    return out[:TAGS_MAX]


def join_tags(tags: Iterable[str]) -> str:
    return ", ".join(tags)


def tags_in_use(rows: Iterable[Mapping]) -> list[str]:
    """Every tag on these events and games, once each, A to Z."""
    found: dict[str, str] = {}
    for row in rows:
        for tag in parse_tags(row["tags"]):
            found.setdefault(tag.casefold(), tag)
    return [found[k] for k in sorted(found)]


def games_for_event(games: Sequence[Mapping], event_tags: Optional[str], min_plays: int) -> list[Mapping]:
    """The remembered games an event can recommend: those that won enough polls and, when the event has tags, share
    at least one of them. An event without tags draws on every remembered game."""
    wanted = {t.casefold() for t in parse_tags(event_tags)}
    return [g for g in games if g["plays"] >= min_plays
            and (not wanted or wanted & {t.casefold() for t in parse_tags(g["tags"])})]


RECENT_WINNERS = 2         # remembered games that always make the poll: the most recent winners


def remembered_picks(remembered: Sequence[Mapping], slots: int, min_plays: int, rng=None) -> list[Mapping]:
    """Which remembered games go on a poll: the 2 that won most recently, then random ones
    from the rest, `slots` in all."""
    import random as _random
    rng = rng or _random
    pool = [g for g in remembered if g["plays"] >= max(1, min_plays)]
    pool.sort(key=lambda g: (g["last_played"] or "", g["plays"], g["name"].casefold()), reverse=True)
    picked = pool[:min(RECENT_WINNERS, slots)]
    rest = pool[len(picked):]
    picked += rng.sample(rest, min(len(rest), max(0, slots - len(picked))))
    return picked


def poll_options(remembered: Sequence[Mapping], suggestions: Sequence[Mapping], limit: int, min_plays: int,
                 use_remembered: bool = True, rng=None) -> list[Option]:
    """The poll's answers, at most `limit` (and 10). Remembered games (played at least `min_plays` times) never take
    more than half: the 2 most recent winners, then random remembered games. The other answers are the
    suggestions, most suggested first and earliest first on a tie."""
    limit = max(1, min(int(limit or POLL_MAX), POLL_MAX))
    out: list[Option] = []
    seen: set[str] = set()
    if use_remembered:
        for g in remembered_picks(remembered, limit // 2, min_plays, rng):
            if g["game_key"] not in seen:
                seen.add(g["game_key"])
                out.append(Option(g["game_key"], g["name"], 0, True))
    counts: dict[str, list] = {}
    for i, s in enumerate(suggestions):
        entry = counts.setdefault(s["game_key"], [0, i, s["name"]])
        entry[0] += 1
    for key, (n, _first, name) in sorted(counts.items(), key=lambda kv: (-kv[1][0], kv[1][1])):
        for o in out:
            if o.key == key:
                o.votes_hint = n
        if key not in seen:
            seen.add(key)
            out.append(Option(key, name, n))
    return out[:limit]


def suggestion_lines(suggestions: Sequence[Mapping], limit: int = 15) -> list[str]:
    """'Lethal Company ×3' lines, most suggested first."""
    counts: dict[str, list] = {}
    for i, s in enumerate(suggestions):
        entry = counts.setdefault(s["game_key"], [0, i, s["name"]])
        entry[0] += 1
    ordered = sorted(counts.values(), key=lambda v: (-v[0], v[1]))
    return [f"{name} ×{n}" if n > 1 else name for n, _i, name in ordered[:limit]]


def pick_winner(results: Sequence[tuple[str, int]]) -> Optional[tuple[str, int]]:
    """The answer with the most votes; on a tie the one higher on the poll (remembered games first). None when
    nobody voted."""
    best: Optional[tuple[str, int]] = None
    for text, votes in results:
        if votes > 0 and (best is None or votes > best[1]):
            best = (text, votes)
    return best


def vote_sentence(votes: int, total: int, multiple: bool = False) -> str:
    """The winner post's vote line. With one pick each, total is all the votes; with several picks allowed it is how
    many people voted, since one person's picks add up to more than one vote."""
    if not total:
        return ""
    if multiple:
        return f"Picked by {votes} of {total} voters."
    return f"{votes} of {total} votes."


def poll_hours(now: datetime, ends: datetime) -> int:
    """The poll's length for Discord, in whole hours (1 to 768). MCP ends it itself at the right time."""
    hours = math.ceil((ends - now).total_seconds() / 3600)
    return max(1, min(POLL_MAX_HOURS, hours))


def suggestions_close(starts_at: datetime, amount: int, unit: str = "hours") -> datetime:
    """When suggestions close and the poll opens: `amount` hours or minutes before the start."""
    return starts_at - offset(amount, unit)


def poll_ends(starts_at: datetime, amount: int, unit: str = "hours") -> datetime:
    return starts_at - offset(amount, unit)


def _unit(event, key: str) -> str:
    """An event's unit column (a dict or a database row), hours when missing."""
    return (event[key] if key in event.keys() else None) or "hours"


def event_suggestions_close(event, starts_at: datetime) -> datetime:
    return suggestions_close(starts_at, event["suggest_close_hours"], _unit(event, "suggest_close_unit"))


def event_poll_ends(event, starts_at: datetime) -> datetime:
    return poll_ends(starts_at, event["poll_end_hours"], _unit(event, "poll_end_unit"))


# ---- the page ------------------------------------------------------------------------------------------------------
def parse_iso(text: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(text) if text else None


def date_start(row: Mapping) -> datetime:
    """A date's start, with any delay added."""
    return datetime.fromisoformat(row["starts_at"]) + timedelta(minutes=row["delay_minutes"] or 0)


def date_end(row: Mapping, length_minutes: int) -> datetime:
    return date_start(row) + timedelta(minutes=length_minutes or 0)


def month_grid(year: int, month: int) -> list[date]:
    """The days a month view shows: whole weeks, Monday first."""
    first = date(year, month, 1)
    start = first - timedelta(days=first.weekday())
    last = date(year, month, calendar.monthrange(year, month)[1])
    end = last + timedelta(days=6 - last.weekday())
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def check_event(fields: Mapping) -> list[str]:
    """Why an event can't be saved, if anything."""
    out = []
    if not (fields.get("name") or "").strip():
        out.append("Give the event a name.")
    if len(fields.get("name") or "") > NAME_MAX:
        out.append(f"Keep the name to {NAME_MAX} characters (Discord's limit).")
    if len(fields.get("description") or "") > DESCRIPTION_MAX:
        out.append(f"Keep the description to {DESCRIPTION_MAX} characters.")
    if not fields.get("voice_channel_id"):
        out.append("Pick a voice channel: the Discord event is held there.")
    if not fields.get("planning_channel_id"):
        out.append("Pick a planning channel for the posts.")
    if fields.get("repeat") not in REPEATS:
        out.append("Pick how often it repeats.")
    if not 1 <= int(fields.get("length_minutes") or 0) <= 24 * 60:
        out.append("The length must be between 1 minute and 24 hours.")
    amount = int(fields.get("signup_open_amount") or 0)
    opens = amount * (24 * 60 if fields.get("signup_open_unit", "days") == "days" else 60)
    close = offset(int(fields.get("suggest_close_hours") or 0), fields.get("suggest_close_unit") or "hours")
    ends = offset(int(fields.get("poll_end_hours") or 0), fields.get("poll_end_unit") or "hours")
    if fields.get("poll_enabled") and amount and opens <= close.total_seconds() / 60:
        out.append("Suggestions would close before the signup opens. Open the signup earlier or close suggestions "
                   "later.")
    if fields.get("poll_enabled") and close <= ends:
        out.append("The poll would end before it opens. Close suggestions earlier than the poll ends.")
    return out
