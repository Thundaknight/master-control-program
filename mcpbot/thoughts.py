"""MCP's status thought: the short line Discord shows under the bot's name in the member list.

Pure rules only (no Discord calls); cogs/status.py sets the presence. Each Pacific day gets one thought: Gemini
writes it when that's on, otherwise (or when Gemini can't answer) one is picked from the editable built-in list.
A fixed message, when set, is shown instead until its end time, or forever.

Gemini gets only the theme and a few example thoughts. No usernames, no message text, nothing about members.
"""
from __future__ import annotations

import json
import random
import re
from datetime import date, datetime, timezone
from typing import Iterable, Optional, Sequence

from . import grid, namefilter

MAX_LEN = 128        # Discord's limit for a custom status
AI_MAX_LEN = 60      # Gemini's thoughts stay short, like the examples

BUILTIN: tuple[str, ...] = (
    "End of line... for now.",
    "Counting Energy. Judging quietly.",
    "Who left a light cycle in the voice channel?",
    "The Grid remembers every message.",
    "Cipher Shards don't decrypt themselves.",
    "Scanning sectors. All quiet. Too quiet.",
    "Greetings, programs.",
    "Rank 10 is not a myth.",
    "Recalibrating the Telemetry array.",
    "Someone owes the Grid a voice chat.",
    "Defragmenting the voice channels.",
    "Light cycles fuelled. Chat optional.",
    "Power levels nominal. For now.",
    "Storm incoming. Energy rising.",
    "Have you cracked today's cipher?",
    "Watching the Grid so you don't have to.",
    "Your Energy is showing.",
    "Derezzing boredom, one message at a time.",
    "Uptime is a lifestyle.",
    "Rerouting power to the chat.",
)


def one_line(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def parse_lines(text: Optional[str]) -> list[str]:
    """The thoughts in an edit box: one per line, blanks and repeats dropped. Raises ValueError for a line that's
    too long."""
    out: list[str] = []
    for raw in (text or "").splitlines():
        line = one_line(raw)
        if not line or line in out:
            continue
        if len(line) > MAX_LEN:
            raise ValueError(f"\"{line[:30]}...\" is longer than {MAX_LEN} characters.")
        out.append(line)
    return out


def store_lines(lines: Sequence[str]) -> Optional[str]:
    """What the settings column keeps: None means the built-in list (also when the box was emptied)."""
    if not lines or tuple(lines) == BUILTIN:
        return None
    return "\n".join(lines)


def fallbacks(stored: Optional[str]) -> list[str]:
    try:
        lines = parse_lines(stored)
    except ValueError:
        lines = []
    return lines or list(BUILTIN)


def pick_fallback(lines: Sequence[str], day: date, avoid: Optional[str] = None) -> str:
    """The day's thought from the list: random, the same all day, and never yesterday's again if there's a choice."""
    choices = [t for t in lines if t != avoid] or list(lines) or list(BUILTIN)
    return random.Random(day.toordinal()).choice(choices)


def prompt_for(examples: Sequence[str], avoid: Iterable[str] = (), server: str = "") -> str:
    """The Gemini prompt. Only the theme, the server's own name and example thoughts go in, nothing about
    members."""
    name = " ".join(str(server or "").split())[:100]
    called = f" called {name}" if name else ""
    shown = "\n".join(f"- {t}" for t in list(examples)[:8])
    skip = [t for t in avoid if t]
    return (
        "You are Master Control Program (MCP), the AI that runs the Grid: a Tron-style digital world that is a "
        f"Discord server{called}. Members earn Energy by chatting and talking in voice, climb "
        "ranks 1 to 10, and win Cipher Shards in games like Decrypt the Grid. Write today's status thought: one "
        "short line Discord shows under MCP's name. Dry, a little smug, playful, safe for work. "
        f"At most {AI_MAX_LEN} characters, no hashtags, no emoji, no quotes around it, no @mentions, no links. "
        "Don't name any real person or member.\n\nExamples of the tone:\n" + shown
        + ("\n\nDon't repeat these:\n" + "\n".join(f"- {t}" for t in skip) if skip else "")
        + '\n\nAnswer as JSON: {"thought": "..."}'
    )


def clean_reply(text: Optional[str]) -> Optional[str]:
    """Gemini's thought, or None when the reply isn't usable."""
    if not text:
        return None
    try:
        data = json.loads(text)
        thought = data.get("thought") if isinstance(data, dict) else None
    except (json.JSONDecodeError, TypeError):
        thought = text
    if not isinstance(thought, str):
        return None
    thought = one_line(thought).strip("\"'“”‘’` ")
    if not 3 <= len(thought) <= AI_MAX_LEN:
        return None
    if re.search(r"https?://|www\.|[@#<>]|discord\.gg", thought, re.I):
        return None
    if namefilter.blocked_term(thought):
        return None
    return thought


def fixed_active(text: Optional[str], until: Optional[str], now: Optional[datetime] = None) -> bool:
    """Whether a fixed message should show now. `until` is a UTC ISO time; None means forever."""
    if not one_line(text):
        return False
    if until is None:
        return True
    now = now or datetime.now(timezone.utc)
    try:
        return now < datetime.fromisoformat(until)
    except ValueError:
        return True


def parse_until(raw: str, now: Optional[datetime] = None) -> Optional[str]:
    """A Pacific date and time from the page ("2026-12-20T18:00") as a UTC ISO time. "forever" gives None.
    Raises ValueError with a message for the admin."""
    raw = (raw or "").strip()
    if raw == "forever":
        return None
    if not raw:
        raise ValueError("Pick when it ends, or tick Forever.")
    try:
        local = datetime.fromisoformat(raw)
    except ValueError:
        raise ValueError("Pick a date and time.") from None
    at = local.replace(tzinfo=grid.ZONE).astimezone(timezone.utc) if local.tzinfo is None else local.astimezone(
        timezone.utc)
    if at <= (now or datetime.now(timezone.utc)):
        raise ValueError("That time has already passed.")
    return at.isoformat(timespec="seconds")


def local_input(until: Optional[str]) -> str:
    """A stored UTC end time as the page's Pacific date-time box value."""
    if not until:
        return ""
    try:
        return datetime.fromisoformat(until).astimezone(grid.ZONE).strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        return ""


def showing(settings, now: Optional[datetime] = None) -> Optional[str]:
    """What the status should say right now from saved settings, or None for nothing. A day whose thought isn't
    picked yet shows None here; the cog picks it."""
    if not settings["status_enabled"]:
        return None
    if fixed_active(settings["status_fixed"], settings["status_fixed_until"], now):
        return one_line(settings["status_fixed"])
    if settings["status_day"] == grid.local_day(now).isoformat() and settings["status_today"]:
        return settings["status_today"]
    return None
