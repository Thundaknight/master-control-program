"""Energy Surge: the pure rules of the weekly server goal (no Discord calls).

Every week a surge posts with one goal for the next seven days: a number of messages, or a
number of hours in voice. The goal type alternates each week by default. Progress counts the same messages and voice
minutes that earn Energy, so cooldowns and channels that earn no Energy apply here too.

If the server reaches the goal, everyone who earned at least the "active" amount of Energy that week gets the payout
in Cipher Shards, paid the moment the surge ends (midnight Pacific after its seventh day), so people active late in the
week count too.

The admin picks the day the surge week starts and the hour it posts (Monday at 9 AM Pacific by default). The week
counts that day and the six after it, and closes (and pays) at the end of the seventh day.
"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Optional

DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
RANDOM_DAY = 7               # the start day setting for "a random day each time"
KINDS = ("messages", "voice")
SETTING_KINDS = ("alternate", "messages", "voice", "both")   # both: the week needs both goals
BAR_CELLS = 20


def posts_at(start: date, hour: int, zone: tzinfo) -> datetime:
    """When the surge for the week starting on `start` posts."""
    return datetime.combine(start, time(hour), tzinfo=zone)


def ends_at(start: date, zone: tzinfo) -> datetime:
    """When the surge that started on `start` ends and pays: midnight at the end of its seventh day."""
    return datetime.combine(last_day(start) + timedelta(days=1), time(0), tzinfo=zone)


def current_start(now: datetime, start_day: int, hour: int, zone: tzinfo) -> date:
    """The first day of the surge week running at `now`: the latest `start_day` (0 = Monday) whose post time has
    passed."""
    today = now.astimezone(zone).date()
    start = today - timedelta(days=(today.weekday() - start_day) % 7)
    if now < posts_at(start, hour, zone):
        start -= timedelta(days=7)
    return start


def random_next_start(now: datetime, hour: int, zone: tzinfo, previous: Optional[date] = None,
                      rng: Optional[random.Random] = None) -> date:
    """With a Random start day: the day the next surge starts. It's a random one of the seven days from the
    earliest it can start: the day the last surge closes (so two can run back to back), or with no recent surge
    the first day whose post hour is still to come."""
    rng = rng or random.Random()
    today = now.astimezone(zone).date()
    earliest = today if now < posts_at(today, hour, zone) else today + timedelta(days=1)
    if previous is not None and last_day(previous) + timedelta(days=1) >= today:
        earliest = last_day(previous) + timedelta(days=1)
    return earliest + timedelta(days=rng.randint(0, 6))


def next_kind(setting: str, start: date, previous_kind: Optional[str] = None) -> str:
    """The goal type for a new surge. "alternate" switches from the last surge's type (by the week number when
    there's no last surge, or it was a "both" week)."""
    if setting == "alternate" and previous_kind in KINDS:
        return KINDS[1 - KINDS.index(previous_kind)]
    return kind_for_week(setting, start)


def last_day(start: date) -> date:
    return start + timedelta(days=6)


def hour_text(hour: int) -> str:
    """9 -> "9 AM", 0 -> "midnight", 12 -> "noon", 18 -> "6 PM"."""
    if hour == 0:
        return "midnight"
    if hour == 12:
        return "noon"
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def schedule_text(start_day: int, hour: int) -> str:
    """"Monday at 9 AM Pacific", or "a random day at 9 AM Pacific"."""
    day = "a random day" if start_day == RANDOM_DAY else DAY_NAMES[start_day % 7]
    return f"{day} at {hour_text(hour)} Pacific"


def kind_for_week(setting: str, monday: date) -> str:
    """The goal type for the week starting `monday`. "alternate" switches every week (by ISO week number)."""
    if setting in KINDS or setting == "both":
        return setting
    return KINDS[monday.isocalendar()[1] % 2]


def target_for(kind: str, messages_goal: int, voice_hours_goal: int) -> int:
    """The target in the goal's own unit: messages, or voice minutes (hours x 60)."""
    return max(1, messages_goal) if kind == "messages" else max(1, voice_hours_goal) * 60


def progress_of(kind: str, messages: int, voice_minutes: int) -> int:
    return messages if kind == "messages" else voice_minutes


def goals_for(kind: str, target: int, voice_target: Optional[int] = None) -> dict[str, int]:
    """A surge's goals by unit: {"messages": 500}, {"voice": 2400} (minutes), or both for a "both" week, where
    `target` is the messages goal and `voice_target` the voice minutes."""
    if kind == "both":
        return {"messages": target, "voice": voice_target or 1}
    return {kind: target}


def goals_text(goals: dict[str, int]) -> str:
    """"500 messages and 40 voice hours"."""
    return " and ".join(amount_text(k, t) for k, t in goals.items())


def all_hit(progress: dict[str, int], goals: dict[str, int]) -> bool:
    return all(progress.get(k, 0) >= t for k, t in goals.items())


def overall_percent(progress: dict[str, int], goals: dict[str, int]) -> int:
    """For a "both" week, the slower of the two goals."""
    return min(percent(progress.get(k, 0), t) for k, t in goals.items())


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


def counts_text(kind: str) -> str:
    """What counts towards a surge of this kind."""
    return {"messages": "messages that earn Energy", "voice": "minutes in voice that earn Energy"}.get(
        kind, "messages and minutes in voice that earn Energy")


def how_it_works(kind: str, payout: int, min_energy: int, start: Optional[date] = None) -> str:
    what = counts_text(kind)
    goal = "both goals" if kind == "both" else "the goal"
    end = f"by the end of {DAY_NAMES[last_day(start).weekday()]}" if start else "by the end of the week"
    return (
        f"1. Working together, we need to generate Energy to collect. Every one of your {what} this week counts.\n"
        f"2. If the Grid hits {goal} {end}, everyone who earned at least **{min_energy}** Energy this "
        f"week gets **{payout}** Cipher Shards.\n"
        "3. Payouts land when the surge subsides."
    )


def week_label(monday: date) -> str:
    sunday = date.fromordinal(monday.toordinal() + 6)
    if monday.month == sunday.month:
        return f"{monday:%b} {monday.day} to {sunday.day}"
    return f"{monday:%b} {monday.day} to {sunday:%b} {sunday.day}"


def result_line(hit: bool, paid: int, payout: int, level: int = 1) -> Optional[str]:
    if not hit:
        return "The surge fell short this week. No payout."
    if paid == 0:
        return "Goal reached, but nobody earned enough Energy for the payout."
    reached = f"Overcharged to x{level}!" if level >= 2 else "Goal reached!"
    return f"{reached} **{paid}** program{'s' if paid != 1 else ''} got **{payout}** Cipher Shards each."


# ---- Overcharge (Thunder, 2026-12-18) ---------------------------------------------------------------------------
# With overcharge on, the Grid can keep going past the goal. Each further full goal is one more overcharge level:
# x1 is the goal itself, x2 is twice the goal, x3 three times, and so on. Each level adds the bonus times its number
# to everyone's payout, so with a 10 shard payout and a 10 shard bonus: x1 = 10, x2 = 10 + 20 = 30,
# x3 = 10 + 20 + 30 = 60, x4 = 100.

def overcharge_level(progress: dict[str, int], goals: dict[str, int]) -> int:
    """How many full goals the Grid has reached: 0 short of the goal, 1 at the goal, 2 at twice it... For a "both"
    week, the slower of the two goals decides."""
    return min(progress.get(k, 0) // max(1, t) for k, t in goals.items())


def overcharge_reward(payout: int, bonus: int, level: int) -> int:
    """Each member's payout at an overcharge level: the payout, plus bonus x 2 at x2, plus bonus x 3 at x3..."""
    if level < 2 or bonus <= 0:
        return payout
    return payout + bonus * (level * (level + 1) // 2 - 1)


def overcharge_text(payout: int, bonus: int, progress: dict[str, int], goals: dict[str, int],
                    closed: bool = False) -> str:
    """The Overcharge section of the post: the ladder, where the Grid is now, and what the next level needs. Empty
    when overcharge is off (bonus 0)."""
    if bonus <= 0:
        return ""
    level = overcharge_level(progress, goals)
    ladder = ", ".join(f"x{n} **{overcharge_reward(payout, bonus, n)}**" for n in range(1, 5))
    lines = [f"Keep going past the goal! Every time the Grid reaches another full goal, the payout grows: "
             f"{ladder} and on up."]
    if level >= 1:
        lines.append(f"Overcharged to **x{level}**: **{overcharge_reward(payout, bonus, level)}** Cipher Shards each.")
    if not closed:
        nxt = max(level + 1, 2)
        need = goals_text({k: t * nxt for k, t in goals.items()})
        lines.append(f"Next: **x{nxt}** at {need} for **{overcharge_reward(payout, bonus, nxt)}** each.")
    return "\n".join(lines)
