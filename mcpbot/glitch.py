"""Glitch Hunt: the pure rules (no Discord calls).

A few times a day, at random times inside a window (10 AM to 10 PM Pacific by default), a glitch appears in a random
channel from the admin's list (or the game channel when the list is empty). The first member to press "Capture" wins
a random number of Cipher Shards. A glitch nobody catches fades after a few minutes.

A day's spawn times are drawn once, when the day starts (or when the bot first runs that day), and stored, so a
restart doesn't reroll them.
"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Optional, Sequence

MIN_GAP_MINUTES = 60          # two glitches on one day are at least this far apart
MAX_PER_DAY = 10

FLAVOUR = (
    "A corrupted program is flickering in this sector.",
    "Something is tearing through the Grid's code here.",
    "An unstable fragment of data just materialised.",
    "A rogue process slipped past the firewall.",
    "Static is crawling across this channel.",
)


def spawn_times(day: date, zone: tzinfo, count: int, start_hour: int, end_hour: int,
                rng: Optional[random.Random] = None, after: Optional[datetime] = None) -> list[datetime]:
    """`count` random times on `day` between start_hour and end_hour (local), at least MIN_GAP_MINUTES apart,
    sorted, in UTC. With `after`, only times after it (for a bot that starts mid-day); fewer if the window is too
    short."""
    rng = rng or random.Random()
    count = max(0, min(MAX_PER_DAY, count))
    if end_hour <= start_hour or count == 0:
        return []
    begin = datetime.combine(day, time(start_hour), tzinfo=zone)
    end = datetime.combine(day, time(0), tzinfo=zone) + timedelta(hours=end_hour)
    if after is not None and after > begin:
        begin = after.astimezone(zone) + timedelta(minutes=1)
    span = int((end - begin).total_seconds() // 60)
    if span <= 0:
        return []
    # Fit as many as the window allows with the gap, then place them: pick sorted offsets in the span left
    # after reserving the gaps, and add the gaps back. This is uniform over all valid layouts.
    fit = min(count, span // MIN_GAP_MINUTES + 1)
    free = span - (fit - 1) * MIN_GAP_MINUTES
    offsets = sorted(rng.randrange(free) for _ in range(fit))
    return [(begin + timedelta(minutes=o + i * MIN_GAP_MINUTES)).astimezone(timezone.utc)
            for i, o in enumerate(offsets)]


def daily_count(low: int, high: int, rng: Optional[random.Random] = None) -> int:
    """How many glitches today: a random number from `low` to `high`. A `high` of 0, or any `high` below `low`,
    means always `low` (min 2, max 0 is always 2; min 0, max 3 is 0 to 3)."""
    rng = rng or random.Random()
    low = max(0, min(MAX_PER_DAY, low))
    high = max(0, min(MAX_PER_DAY, high))
    if high <= low:
        return low
    return rng.randint(low, high)


def pick_channel(channel_ids: Sequence[int], fallback: Optional[int], rng: Optional[random.Random] = None) -> Optional[int]:
    """A random channel from the admin's list, or the fallback (the game channel) when the list is empty."""
    rng = rng or random.Random()
    if channel_ids:
        return rng.choice(list(channel_ids))
    return fallback


def reward(low: int, high: int, rng: Optional[random.Random] = None) -> int:
    rng = rng or random.Random()
    low, high = max(0, low), max(0, high)
    if high < low:
        low, high = high, low
    return rng.randint(low, high)


def flavour(seed: int) -> str:
    return FLAVOUR[seed % len(FLAVOUR)]
