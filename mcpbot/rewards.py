"""Rules for the Rewards shop: which rewards are on sale, what the shop post says, and when a mute is allowed.

No Discord calls here; cogs/rewards.py does the Discord work. Every price and time is an admin setting.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

SHOP_COLOUR = 0x00F0FF


@dataclass(frozen=True)
class Reward:
    key: str          # also the end of the button's custom_id
    emoji: str
    label: str        # button text
    title: str        # line in the shop post
    blurb: str
    cost: Optional[int] = None


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def ciphers(n: int) -> str:
    return f"{n} Cipher{'' if n == 1 else 's'}"


def hours_text(hours: int) -> str:
    return f"{hours} hour{'' if hours == 1 else 's'}"


def on_sale(settings) -> list[Reward]:
    """Rewards switched on, in shop order. My Ciphers is always there while anything is on sale."""
    items: list[Reward] = []
    if settings["rename_enabled"]:
        days = settings["rename_days"]
        items.append(Reward("rename", "✏️", "Rename", "Rename",
                            f"Give another member a nickname for {days} day{'' if days == 1 else 's'}, or until "
                            "someone renames them again.", settings["rename_cost"]))
        items.append(Reward("unrename", "↩️", "Undo rename", "Undo rename",
                            "Someone renamed you? Get your own name back early.", settings["rename_undo_cost"]))
    if settings["mute_enabled"]:
        rule = []
        if settings["mute_buyer_hours"]:
            rule.append(f"one per member every {hours_text(settings['mute_buyer_hours'])}")
        if settings["mute_protect_hours"]:
            rule.append(f"nobody can be muted twice within {hours_text(settings['mute_protect_hours'])}")
        items.append(Reward("mute", "🔇", "Mute", "Mute",
                            f"Server mute another member in voice for {plural(settings['mute_minutes'], 'minute')}. "
                            "They must be in a voice channel; text chat isn't affected." + (f" {'; '.join(rule).capitalize()}." if rule else ""), settings["mute_cost"]))
    if settings["shield_enabled"]:
        guards = "renames" + (" and mutes" if settings["mute_enabled"] else "")
        items.append(Reward("shield", "🛡️", "Shield", "Shield",
                            f"Nobody can give you new {guards} for {plural(settings['shield_days'], 'day')}.",
                            settings["shield_cost"]))
    if settings["hint_enabled"]:
        items.append(Reward("hint", "📡", "Decrypt hint", "Decrypt hint",
                            "See today's next Decrypt the Grid hint now, before it posts. Only you see it, and your "
                            "reward if you win stays the same.", settings["hint_cost"]))
    if settings["gift_enabled"]:
        items.append(Reward("gift", "🎁", "Gift Ciphers", "Gift Ciphers",
                            f"Send some of your Ciphers to another member, up to {settings['gift_daily_max']} a day.",
                            0))
    if items:
        items.append(Reward("balance", "💠", "My Ciphers", "", ""))
    return items


def shop_text(settings) -> tuple[str, str, list[tuple[str, str]], str]:
    """(title, description, fields, footer) for the shop post."""
    items = [r for r in on_sale(settings) if r.cost is not None]
    if not items:
        return ("⚡ Grid Rewards", "The shop is closed right now. Check back soon.", [], "")
    fields = [(f"{r.emoji} {r.title} · {ciphers(r.cost) if r.cost else 'free'}", r.blurb) for r in items]
    return ("⚡ Grid Rewards",
            "Spend the Cipher Shards you win in Grid games. Press a button below; only you see your choices.",
            fields, "Win Decrypt the Grid to earn more Ciphers.")


def mute_wait(now: datetime, last_bought: Optional[datetime], last_on_target: Optional[datetime],
              buyer_hours: int, protect_hours: int) -> tuple[Optional[str], Optional[datetime]]:
    """Why a mute can't happen yet: ("buyer", when) or ("target", when), or (None, None) if it can."""
    if last_bought is not None and last_bought + timedelta(hours=buyer_hours) > now:
        return "buyer", last_bought + timedelta(hours=buyer_hours)
    if last_on_target is not None and last_on_target + timedelta(hours=protect_hours) > now:
        return "target", last_on_target + timedelta(hours=protect_hours)
    return None, None


def gift_problem(amount: int, have: int, given_today: int, daily_max: int) -> Optional[str]:
    """Why a gift can't go through, or None."""
    if amount < 1:
        return "Gift at least 1 Cipher."
    room = max(0, daily_max - given_today)
    if amount > room:
        return (f"You can gift {ciphers(daily_max)} a day and have {ciphers(room)} left today."
                if room else f"You've gifted your {ciphers(daily_max)} for today. Try again tomorrow.")
    if amount > have:
        return f"You only have {ciphers(have)}."
    return None
