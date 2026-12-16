"""Data Heist: the pure rules of the weekly cooperative vault (no Discord calls).

The vault opens each week (Monday at 9 AM Pacific by default) with a seed of Cipher Shards from MCP, plus anything carried over from a failed
heist. Members press "Add Ciphers" to stake their own Cipher Shards, up to a cap per member each week. On the crack day
(Friday at 6 PM by default) MCP rolls to crack it. The odds start at a base and go up for every crew member, to a maximum, so a bigger crew is
safer. A crack pays out a share of the whole vault (150% by default), split by how much each member staked. A failed
crack loses the stakes and, by default, the whole vault (a setting can carry half or all of it over).
"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Mapping, Optional

FAIL_MODES = ("lose", "half", "keep")
FAIL_TEXT = {
    "half": "half the vault carries over to next week",
    "lose": "the whole vault is lost",
    "keep": "the whole vault carries over to next week",
}
CRACK_WEEKDAY = 4          # Friday (Monday is 0)


def chance(crew: int, base: int, per_member: int, maximum: int) -> int:
    """The percent chance to crack the vault with `crew` members staked."""
    if crew <= 0:
        return 0
    return max(0, min(maximum, 100, base + per_member * crew))


def roll(rng: Optional[random.Random] = None) -> int:
    """A roll from 1 to 100. The crack works when the roll is at most the chance."""
    return (rng or random.Random()).randint(1, 100)


def cracked(roll_value: int, chance_pct: int) -> bool:
    return roll_value <= chance_pct


def vault_total(seed: int, carry: int, stakes: Mapping[int, int]) -> int:
    return seed + carry + sum(stakes.values())


def payouts(stakes: Mapping[int, int], vault: int, multiplier_pct: int) -> dict[int, int]:
    """Each crew member's share of vault x multiplier, by stake. Whole shards: the leftovers from rounding go one each
    to the biggest stakes (ties by member id), so the shares add up to the total exactly."""
    staked = sum(stakes.values())
    if staked <= 0:
        return {}
    total = vault * multiplier_pct // 100
    shares = {uid: total * amount // staked for uid, amount in stakes.items()}
    left = total - sum(shares.values())
    order = sorted(stakes, key=lambda uid: (-(total * stakes[uid] % staked), -stakes[uid], uid))
    for uid in order[:left]:
        shares[uid] += 1
    return shares


def carry_after_fail(vault: int, mode: str) -> int:
    if mode == "half":
        return vault // 2
    if mode == "keep":
        return vault
    return 0


def crack_at(start: date, hour: int, zone: tzinfo, open_day: int = 0, crack_day: int = CRACK_WEEKDAY,
             open_hour: int = 9) -> datetime:
    """When the vault that opened on `start` (an `open_day`) is cracked: the next `crack_day` at `hour`, within a
    week. The same day as the opening means a week later, unless the crack hour comes after the opening hour."""
    offset = (crack_day - open_day) % 7
    if offset == 0 and hour <= open_hour:
        offset = 7
    return datetime.combine(start + timedelta(days=offset), time(hour), tzinfo=zone)


def stake_problem(amount: int, already: int, cap: int, balance: int) -> Optional[str]:
    """Why a stake can't be added, or None when it can."""
    if amount <= 0:
        return "Enter a whole number of Cipher Shards, 1 or more."
    room = cap - already
    if room <= 0:
        return f"You've already staked the most allowed this week ({cap})."
    if amount > room:
        return f"You can add at most **{room}** more this week (the cap is {cap})."
    if amount > balance:
        return f"You only have **{balance}** Cipher Shard{'s' if balance != 1 else ''}."
    return None


def parse_amount(text: str) -> Optional[int]:
    clean = (text or "").strip().replace(",", "")
    return int(clean) if clean.isdigit() else None


def fail_text(fail_mode: str) -> str:
    """What a failed crack does, as the end of "If it fails, ..."."""
    if fail_mode == "keep" or fail_mode == "half":
        return f"the charging process consumes the staked Ciphers, and {FAIL_TEXT[fail_mode]}"
    return "the charging process consumes all the Ciphers and the whole vault is lost"


def how_it_works(cap: int, base: int, per_member: int, maximum: int, multiplier_pct: int, fail_mode: str,
                 crack: datetime) -> str:
    if fail_mode == "keep" or fail_mode == "half":
        fail = f"the charging process consumes the staked Ciphers, and {FAIL_TEXT[fail_mode]}"
    else:
        fail = "the charging process consumes all the Ciphers and the whole vault is lost"
    when = f"<t:{int(crack.timestamp())}:F>"
    return (
        f"1. Press **Add Ciphers** to add your own Cipher Shards to charge the overload, up to {cap} each this week.\n"
        f"2. The overload will go off at {when} and it has a {base}% chance, plus {per_member}% for every crew "
        f"member, up to {maximum}%. Bring friends.\n"
        f"3. If the overload works, the vault pays out {multiplier_pct}%, split by how much each member staked.\n"
        f"4. If it fails, {fail}."
    )
