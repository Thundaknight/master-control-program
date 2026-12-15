"""Server stats: the pure rules behind the Stats tab of the admin page. No Discord calls here.

Stats count everything (every message, every minute in voice), unlike Energy, which has cooldowns and only counts
voice with company. They are kept per hour (Pacific), per member and per channel in `stats_hourly`, and emoji in
`stats_emoji`. Only counts are stored, never message text.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import date, timedelta
from typing import Any, Iterable, Optional, Sequence

GIF_HOSTS = ("tenor.com", "giphy.com", "media.discordapp.net/attachments")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".heic", ".avif")
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v")
MEDIA_KINDS = ("images", "gifs", "videos", "files")
RANGES = ((7, "7 days"), (14, "14 days"), (30, "30 days"), (90, "90 days"), (0, "All time"))
DEFAULT_RANGE = 14

# Custom server emoji as Discord writes them in a message: <:name:id> or <a:name:id> (animated).
CUSTOM = re.compile(r"<(a?):([A-Za-z0-9_~]{2,32}):(\d{15,21})>")
# Standard emoji: pictographs with optional skin tone and variation selector, joined by zero-width joiners,
# plus flags (pairs of regional indicators) and keycaps.
_PICTO = "[\U0001F300-\U0001FAFF☀-➿⬀-⯿⌀-⏿←-⇿〰〽㊗㊙©®‼⁉™ℹ]"
_ONE = _PICTO + "[\U0001F3FB-\U0001F3FF]?️?"
UNICODE = re.compile(
    "[\U0001F1E6-\U0001F1FF]{2}"                 # flags
    "|[0-9#*]️?⃣"                       # keycaps
    f"|{_ONE}(?:‍{_ONE})*"
)
# Arrows, ©, ® and ™ only count as emoji with the emoji variation selector.
_TEXT_ONLY = re.compile("^[←-⇿©®™ℹ‼⁉]$")


def media_kind(attachments: Sequence[Any], content: str = "") -> Optional[str]:
    """What a message posts, by its first attachment: images, gifs, videos or files. A Tenor or Giphy link
    is a GIF. None for a message with no media."""
    for a in attachments[:1]:
        name = (getattr(a, "filename", "") or "").lower()
        ctype = (getattr(a, "content_type", "") or "").lower()
        if ctype == "image/gif" or name.endswith(".gif"):
            return "gifs"
        if ctype.startswith("image/") or name.endswith(IMAGE_EXT):
            return "images"
        if ctype.startswith("video/") or name.endswith(VIDEO_EXT):
            return "videos"
        return "files"
    text = (content or "").lower()
    if any(host in text for host in GIF_HOSTS[:2]):
        return "gifs"
    return None


def emoji_in(content: str) -> Counter:
    """Every emoji in a message: custom ones as <:name:id> (or <a:name:id>), standard ones as themselves."""
    found: Counter = Counter()
    text = content or ""
    for m in CUSTOM.finditer(text):
        found[m.group(0)] += 1
    text = CUSTOM.sub(" ", text)
    for m in UNICODE.finditer(text):
        e = m.group(0)
        if _TEXT_ONLY.match(e):
            continue
        found[e.replace("️", "")] += 1
    return found


def reaction_key(emoji: Any) -> str:
    """The stored key of a reaction's emoji (a discord.PartialEmoji or a plain string)."""
    if isinstance(emoji, str):
        return emoji.replace("️", "")
    if getattr(emoji, "id", None):
        return f"<{'a' if getattr(emoji, 'animated', False) else ''}:{emoji.name}:{emoji.id}>"
    return (getattr(emoji, "name", "") or "").replace("️", "")


def parse_custom(key: str) -> Optional[tuple[str, int, bool]]:
    """(name, id, animated) for a custom emoji key, None for a standard emoji."""
    m = CUSTOM.fullmatch(key)
    return (m.group(2), int(m.group(3)), m.group(1) == "a") if m else None


def emoji_name(key: str) -> str:
    """A readable name for a standard emoji ("face with tears of joy"), from Unicode; a flag reads "flag"."""
    import unicodedata
    if len(key) == 2 and all(0x1F1E6 <= ord(c) <= 0x1F1FF for c in key):
        return "flag " + "".join(chr(ord(c) - 0x1F1E6 + 65) for c in key)
    try:
        return unicodedata.name(key[0]).lower()
    except (ValueError, IndexError):
        return key


def emoji_url(emoji_id: int, animated: bool = False) -> str:
    return f"https://cdn.discordapp.com/emojis/{emoji_id}.{'gif' if animated else 'png'}?size=48"


# ---- ranges and shaping -------------------------------------------------------------------------
def parse_range(raw: Optional[str]) -> int:
    try:
        days = int(raw or DEFAULT_RANGE)
    except ValueError:
        return DEFAULT_RANGE
    return days if days in dict(RANGES) else DEFAULT_RANGE


def window(today: date, days: int, first: Optional[date]) -> tuple[date, date]:
    """The first and last day of a range. All time starts at the first day with stats (or today)."""
    if days:
        return today - timedelta(days=days - 1), today
    return min(first or today, today), today


def previous_window(start: date, end: date) -> tuple[date, date]:
    n = (end - start).days + 1
    return start - timedelta(days=n), start - timedelta(days=1)


def days_between(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def series(rows: Iterable[Any], start: date, end: date, key: str, scale: float = 1.0) -> list[float]:
    """One value per day from rows with a `day` column, with 0 for days that have none."""
    by_day = {r["day"]: r[key] for r in rows}
    return [round((by_day.get(d.isoformat()) or 0) * scale, 2) for d in days_between(start, end)]


def moving_average(values: Sequence[float], days: int, before: Sequence[float] = ()) -> list[Optional[float]]:
    """A trailing average over `days` days. `before` holds the days ahead of `values`, so the line can start
    with real numbers; where there isn't enough history the value is None."""
    full = list(before) + list(values)
    out: list[Optional[float]] = []
    for i in range(len(before), len(full)):
        if days <= 0 or i - days + 1 < 0:
            out.append(None)
        else:
            out.append(round(sum(full[i - days + 1:i + 1]) / days, 2))
    return out


def change(now: float, before: float) -> Optional[int]:
    """Percent change from the previous period, None when there was nothing before."""
    if not before:
        return None
    return round((now - before) / before * 100)


def heatmap(rows: Iterable[Any], key: str = "value") -> list[list[float]]:
    """7 x 24 grid (Sunday first, hour 0 to 23) from rows with `day`, `hour` and a value."""
    grid = [[0.0] * 24 for _ in range(7)]
    for r in rows:
        weekday = (date.fromisoformat(r["day"]).weekday() + 1) % 7    # Monday=0 -> Sunday=0
        grid[weekday][r["hour"]] += r[key] or 0
    return [[round(v, 1) for v in row] for row in grid]


def top_share(values: dict[Any, float], k: int = 6) -> list[tuple[Any, float]]:
    """The top `k` entries and the rest summed as (None, total), for a share donut."""
    ranked = sorted(((key, v) for key, v in values.items() if v > 0), key=lambda kv: -kv[1])
    out = ranked[:k]
    rest = sum(v for _, v in ranked[k:])
    if rest > 0:
        out.append((None, rest))
    return out


def favourite(counts: dict[str, int]) -> Optional[str]:
    best = max(counts.items(), key=lambda kv: (kv[1], kv[0]), default=None)
    return best[0] if best and best[1] > 0 else None


def hour_label(hour: int) -> str:
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"
