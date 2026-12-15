"""Energy Surge: the pure rules of the weekly server goal (no Discord calls).

Every Monday at 9 AM Pacific a surge posts with one goal for the Monday-to-Sunday week: a number of messages, or a
number of hours in voice. The goal type alternates each week by default. Progress counts the same messages and voice
minutes that earn Energy, so cooldowns and channels that earn no Energy apply here too.

If the server reaches the goal, everyone who earned at least the "active" amount of Energy that week gets the payout
in Cipher Shards, paid when the week closes (at the next Monday post), so people active late in the week count too.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

KINDS = ("messages", "voice")
SETTING_KINDS = ("alternate", "messages", "voice")
BAR_CELLS = 20


def kind_for_week(setting: str, monday: date) -> str:
    """The goal type for the week starting `monday`. "alternate" switches every week (by ISO week number)."""
    if setting in KINDS:
        return setting
    return KINDS[monday.isocalendar()[1] % 2]


def target_for(kind: str, messages_goal: int, voice_hours_goal: int) -> int:
    """The target in the goal's own unit: messages, or voice minutes (hours x 60)."""
    return max(1, messages_goal) if kind == "messages" else max(1, voice_hours_goal) * 60


def progress_of(kind: str, messages: int, voice_minutes: int) -> int:
    return messages if kind == "messages" else voice_minutes


def amount_text(kind: str, amount: int) -> str:
    """"412 messages" or "31.5 voice hours"."""
    if kind == "messages":
        return f"{amount:,} message{'s' if amount != 1 else ''}"
    hours = amount / 60
    shown = f"{hours:,.1f}".rstrip("0").rstrip(".")
    return f"{shown} voice hour{'s' if shown != '1' else ''}"


def goal_text(kind: str, target: int) -> str:
    return amount_text(kind, target)


def percent(progress: int, target: int) -> int:
    return int(100 * progress / target) if target > 0 else 0


def bar(progress: int, target: int, cells: int = BAR_CELLS) -> str:
    """A text progress bar, full at 100% (extra progress doesn't overflow it)."""
    filled = min(cells, int(cells * progress / target)) if target > 0 else 0
    return "▰" * filled + "▱" * (cells - filled)


def is_hit(progress: int, target: int) -> bool:
    return progress >= target


def eligible(energy_by_member: dict[int, int], min_energy: int) -> list[int]:
    """The members who earned at least `min_energy` Energy during the week, in id order."""
    return sorted(uid for uid, e in energy_by_member.items() if e >= max(1, min_energy))


def how_it_works(kind: str, payout: int, min_energy: int) -> str:
    what = "messages that earn Energy" if kind == "messages" else "minutes in voice that earn Energy"
    return (
        f"1. The whole server works together. Every one of your {what} this week counts.\n"
        f"2. If the server hits the goal by Sunday night, everyone who earned at least **{min_energy}** Energy this "
        f"week gets **{payout}** Cipher Shards.\n"
        "3. Payouts land when next week's surge posts on Monday morning."
    )


def week_label(monday: date) -> str:
    sunday = date.fromordinal(monday.toordinal() + 6)
    if monday.month == sunday.month:
        return f"{monday:%b} {monday.day} to {sunday.day}"
    return f"{monday:%b} {monday.day} to {sunday:%b} {sunday.day}"


def result_line(hit: bool, paid: int, payout: int) -> Optional[str]:
    if not hit:
        return "The surge fell short this week. No payout."
    if paid == 0:
        return "Goal reached, but nobody earned enough Energy for the payout."
    return f"Goal reached! **{paid}** program{'s' if paid != 1 else ''} got **{payout}** Cipher Shards each."
