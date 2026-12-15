"""Pure rules for Energy, ranks and time. No Discord calls, so everything here is unit-tested
with plain data.

Energy is the one activity total: messages, images, voice, Go Live and game wins all add to it.
Ranks 3 and up are reached on lifetime Energy; ranks 6 and up also need a weekly Energy upkeep.
(The database still has an `xp` column alongside `energy`; since schema v3 they always match.)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("America/Vancouver")   # BC: fixed UTC-7 all year from tzdata 2026.2

DEFAULT_WEIGHTS: dict[str, int] = {
    "message": 3,              # Energy per counted message
    "media": 5,                # Energy per counted message with an image, GIF or file (instead of "message")
    "message_cooldown": 30,    # seconds between counted plain messages per member
    "media_cooldown": 30,      # seconds between counted image, GIF or file messages per member (its own timer)
    "voice_points": 1,         # Energy for every `voice_minutes` eligible voice minutes
    "voice_minutes": 10,
    "stream_points": 1,        # extra Energy for every `stream_minutes` streaming with Go Live (on top of voice)
    "stream_minutes": 10,
    "game_win": 20,            # Energy for winning Decrypt the Grid
}
MINUTE_KEYS = ("voice_minutes", "stream_minutes")
# Keys stored before 2026-12-15, read once into the new ones.
OLD_KEYS = {"voice_minutes_per_xp": "voice_minutes", "stream_minutes_per_xp": "stream_minutes"}

# Rank 1 on join, Rank 2 at 5 messages, Ranks 3-5 on lifetime Energy (permanent),
# Ranks 6-10 on lifetime Energy with a weekly Energy upkeep.
DEFAULT_RANKS: list[dict[str, int]] = [
    {"rank_number": 1},
    {"rank_number": 2, "min_messages": 5},
    {"rank_number": 3, "min_energy": 40},
    {"rank_number": 4, "min_energy": 100},
    {"rank_number": 5, "min_energy": 250},
    {"rank_number": 6, "min_energy": 600, "weekly_upkeep": 60},
    {"rank_number": 7, "min_energy": 1200, "weekly_upkeep": 90},
    {"rank_number": 8, "min_energy": 2000, "min_wins": 3, "weekly_upkeep": 120},
    {"rank_number": 9, "min_energy": 3200, "weekly_upkeep": 160},
    {"rank_number": 10, "min_energy": 5000, "weekly_upkeep": 200},
]

GIF_HOSTS = ("tenor.com/", "giphy.com/")


def weights(stored: Mapping[str, Any]) -> dict[str, int]:
    """Defaults overlaid with whatever an admin stored; junk values fall back to the default."""
    def ok(value):
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    out = dict(DEFAULT_WEIGHTS)
    for old, new in OLD_KEYS.items():
        if ok(stored.get(old)) and new not in stored:
            out[new] = stored[old]
    if ok(stored.get("media_bonus")) and "media" not in stored:     # was a bonus on top of the message
        out["media"] = (stored["message"] if ok(stored.get("message")) else out["message"]) + stored["media_bonus"]
    if ok(stored.get("message_cooldown")) and "media_cooldown" not in stored:   # was one shared cooldown
        out["media_cooldown"] = stored["message_cooldown"]
    for key, value in stored.items():
        if key in out and ok(value):
            out[key] = value
    for key in MINUTE_KEYS:
        if out[key] < 1:
            out[key] = DEFAULT_WEIGHTS[key]
    return out


# ---- time ------------------------------------------------------------------------
def local_day(at: Optional[datetime] = None) -> date:
    at = at or datetime.now(timezone.utc)
    return at.astimezone(ZONE).date()


def week_start(day: date) -> date:
    """Monday of the week holding `day`."""
    return day - timedelta(days=day.weekday())


def last_full_week(today: date) -> tuple[date, date]:
    """The Monday-to-Sunday week before the week holding `today`."""
    monday = week_start(today) - timedelta(days=7)
    return monday, monday + timedelta(days=6)


def rolling_week(today: date) -> tuple[date, date]:
    """The last 7 local days, today included."""
    return today - timedelta(days=6), today


def local_midnight_utc(day: date) -> str:
    return datetime.combine(day, time(0), tzinfo=ZONE).astimezone(timezone.utc).isoformat(timespec="seconds")


def discord_ts(at: datetime, style: str = "f") -> str:
    """A Discord timestamp: each reader sees it in their own time zone."""
    return f"<t:{int(at.timestamp())}:{style}>"


# ---- media -----------------------------------------------------------------------
def is_media(attachments: Sequence[Any], content: str = "") -> bool:
    """An image, GIF, video or other file attachment, or a GIF link (Tenor, Giphy)."""
    if attachments:
        return True
    text = (content or "").lower()
    return any(host in text for host in GIF_HOSTS)


# ---- ranks -----------------------------------------------------------------------
@dataclass(frozen=True)
class Standing:
    """What the rank rules need to know about one member."""
    rank: int
    messages: int
    xp: int
    energy: int
    wins: int
    week_energy: int   # Energy over the last 7 days (for promotion) or last full week (for demotion)


def meets(rank_row: Mapping[str, Any], s: Standing) -> bool:
    """Does this member meet a rank's lifetime requirements and its weekly upkeep?"""
    return (
        s.messages >= rank_row["min_messages"]
        and s.xp >= rank_row["min_xp"]
        and s.energy >= rank_row["min_energy"]
        and s.wins >= rank_row["min_wins"]
        and s.week_energy >= rank_row["weekly_upkeep"]
    )


def promotion_target(ranks: Sequence[Mapping[str, Any]], s: Standing) -> int:
    """The highest rank this member can climb to from where they are, one rank at a time.
    Climbing stops at the first rank they don't meet, or whose Discord role isn't mapped yet."""
    by_number = {r["rank_number"]: r for r in ranks}
    target = s.rank
    while (nxt := by_number.get(target + 1)) is not None:
        if nxt["role_id"] is None or not meets(nxt, s):
            break
        target += 1
    return target


def demotion_target(ranks: Sequence[Mapping[str, Any]], s: Standing, floor: int) -> int:
    """The weekly check: below the current rank's upkeep means one rank down, never below the floor."""
    if s.rank <= floor:
        return s.rank
    current = next((r for r in ranks if r["rank_number"] == s.rank), None)
    if current is None or current["weekly_upkeep"] <= 0:
        return s.rank
    if s.week_energy >= current["weekly_upkeep"]:
        return s.rank
    below = max((r["rank_number"] for r in ranks if r["rank_number"] < s.rank and r["role_id"] is not None),
                default=None)
    if below is None:
        return s.rank
    return max(below, floor)


def upkeep_behind(upkeep: int, energy_so_far: int, days_elapsed: int) -> bool:
    """Midweek warning: is this member behind the pace that meets upkeep by Sunday?"""
    if upkeep <= 0:
        return False
    return energy_so_far * 7 < upkeep * days_elapsed


def describe_requirement(rank_row: Mapping[str, Any]) -> str:
    parts = []
    if rank_row["min_messages"]:
        parts.append(f"{rank_row['min_messages']:,} messages")
    energy = max(rank_row["min_xp"] or 0, rank_row["min_energy"] or 0)
    if energy:
        parts.append(f"{energy:,} Energy")
    if rank_row["min_wins"]:
        parts.append(f"{rank_row['min_wins']} game wins")
    text = ", ".join(parts) or "joins the server"
    if rank_row["weekly_upkeep"]:
        text += f"; upkeep {rank_row['weekly_upkeep']} Energy a week"
    return text
