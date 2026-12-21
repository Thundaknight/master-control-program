"""Recognizer Patrol: the pure rules of the daily "who said it?" quiz (no Discord calls).

Every day at 6 PM Pacific MCP picks a random old message from a public channel and quotes it. Members pick its author
from a short menu, one guess each, while the quiz is open. Everyone right wins Cipher Shards, and the first right
answer earns a bonus. The author may guess on their own message, but earns no Cipher Shards for it.

Only messages that are safe to quote are used: old enough, from a channel the member role can see, no mentions,
links or files, not too short or long, not from a bot or a member who opted out. MCP reads the text from Discord when
it posts the quiz; the database keeps only the message's ids and the author, never the text.
"""
from __future__ import annotations

import random
import re
from datetime import datetime, timedelta
from typing import Iterable, Optional, Sequence

from .grid import ZONE

MIN_CHARS, MAX_CHARS = 20, 300
MIN_AGE_DAYS = 30
CHOICES = 4
LINK = re.compile(r"https?://|discord\.gg/|www\.", re.I)
MENTION = re.compile(r"<@[!&]?\d+>|<#\d+>|@everyone|@here")
CUSTOM_EMOJI = re.compile(r"<a?:\w+:\d+>")


def quotable(content: str, *, author_bot: bool, has_files: bool, created: datetime, now: datetime,
             min_age_days: int = MIN_AGE_DAYS, opted_out: bool = False) -> bool:
    """Whether a message may be quoted in the quiz."""
    if author_bot or has_files or opted_out:
        return False
    if now - created < timedelta(days=min_age_days):
        return False
    text = (content or "").strip()
    if not MIN_CHARS <= len(text) <= MAX_CHARS:
        return False
    if LINK.search(text) or MENTION.search(text):
        return False
    if text.startswith(("/", "!", "?", ".")):      # bot commands
        return False
    words = re.sub(CUSTOM_EMOJI, "", text).split()
    return len(words) >= 3


def quote_block(text: str) -> str:
    """The message as a Discord block quote, every line prefixed."""
    clean = text.replace("`", "'").strip()
    return "\n".join("> " + line for line in clean.splitlines())


def pick_choices(author_id: int, pool: Iterable[int], rng: Optional[random.Random] = None,
                 count: int = CHOICES) -> list[int]:
    """The author plus up to count-1 other members from `pool`, shuffled."""
    rng = rng or random.Random()
    others = sorted({uid for uid in pool if uid != author_id})
    picked = rng.sample(others, min(count - 1, len(others))) + [author_id]
    rng.shuffle(picked)
    return picked


def random_moment(oldest: datetime, newest: datetime, rng: Optional[random.Random] = None) -> datetime:
    """A random time between two times, to look up messages around."""
    rng = rng or random.Random()
    if newest <= oldest:
        return oldest
    span = (newest - oldest).total_seconds()
    return oldest + timedelta(seconds=rng.uniform(0, span))


def payout(correct: bool, first: bool, reward: int, first_bonus: int) -> int:
    if not correct:
        return 0
    return reward + (first_bonus if first else 0)


def sent_month(sent_at: datetime, zone=None) -> str:
    """The month and year a quoted message was sent, like "October 2026". No day: the exact date makes the
    message too easy to find by searching. Shown in Pacific time (the server's schedule zone)."""
    return sent_at.astimezone(zone or ZONE).strftime("%B %Y")


def how_to_play(reward: int, first_bonus: int, closes: datetime) -> str:
    return (
        "1. Pick who you think sent the message from the menu below. You get **one** guess.\n"
        f"2. Everyone who's right wins **{reward}** Cipher Shards, and the first right answer gets **{first_bonus}** more.\n"
        f"3. The answer is revealed <t:{int(closes.timestamp())}:R>.\n"
        "*The original author is welcome to guess but they are ineligible for Cipher Shards this time.*"
    )


def result_line(right: Sequence[int], first: Optional[int]) -> str:
    if not right:
        return "Nobody identified the program this time."
    n = len(right)
    line = f"**{n}** program{'s' if n != 1 else ''} identified it."
    if first is not None:
        line += f" First was <@{first}>."
    return line
