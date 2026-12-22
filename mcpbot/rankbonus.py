"""The rank bonus: a member's Cipher Shard winnings times a multiplier for their rank, in the games an admin picks
(Settings > Ranks). No Discord calls.

Data Heist isn't in the list on purpose: its payout is the crew's own stakes, split by who put in how much, so a
multiplier would let a high rank turn a big stake into many times that every week.
"""
from __future__ import annotations

from typing import Iterable, Optional

MAX_MULTIPLIER = 5                     # Ranks 1-2 x1, 3-4 x2, 5-6 x3, 7-8 x4, 9 and up x5
SETTING = "rank_bonus_games"

# (key, name, what the bonus multiplies), in the order the Ranks page lists them.
GAMES: tuple[tuple[str, str, str], ...] = (
    ("decrypt", "Decrypt the Grid", "The first solver's Cipher Shards. Not the smaller reward for solving it later, "
                                    "or the 5 for a third win in a week."),
    ("diskcheck", "Disc Check", "The Cipher Shards for each place."),
    ("trivia", "Grid Trivia", "The whole score's Cipher Shards, with the perfect score bonus."),
    ("recognizer", "Recognizer Patrol", "A right guess, with the first right bonus."),
    ("glitch", "Glitch Hunt", "The captured glitch's Cipher Shards."),
    ("surge", "Energy Surge", "Each active member's payout, with any overcharge."),
    ("streak", "Cipher Streak", "The payout for a full week of solved Decrypt rounds."),
)
NAMES = {key: name for key, name, _ in GAMES}
WORDS = f"times your rank multiplier (x1 to x{MAX_MULTIPLIER})"


def multiplier(rank: int) -> int:
    """x1 for Ranks 1-2, one more for every two ranks after, up to x5."""
    return max(1, min(MAX_MULTIPLIER, (rank + 1) // 2))


def parse(stored: Optional[str]) -> set[str]:
    return {key for key in (stored or "").split(",") if key in NAMES}


def store(games: Iterable[str]) -> str:
    picked = set(games)
    return ",".join(key for key in NAMES if key in picked)


def applies(settings, game: str) -> bool:
    return game in parse(settings[SETTING])


def phrase(game: str, on: bool) -> str:
    """The {rank_bonus} value in a game's post: empty when the bonus is off."""
    if not on:
        return ""
    return f" × your rank multiplier (x1 to x{MAX_MULTIPLIER})" if game == "decrypt" else f", {WORDS}"


async def for_member(db, settings, game: str, server_id: int, user_id: int) -> int:
    """What to multiply this member's winnings in `game` by: 1 when the game doesn't have the bonus."""
    if not applies(settings, game):
        return 1
    row = await db.get_member(server_id, user_id)
    return multiplier(row["current_rank"] if row else 1)


def text_warning(game: str, on: bool, text: Optional[str]) -> Optional[str]:
    """Why a game's edited post text is now wrong about the bonus, if it is. The built-in text keeps up by itself."""
    if not text or not text.strip() or "{rank_bonus}" in text:
        return None
    # "{multipliers}" is Disc Check's guess scoring, not the rank bonus.
    mentions = "rank multiplier" in text.lower() or "{max_multiplier}" in text
    if on and not mentions:
        return f"{NAMES[game]}'s edited post text doesn't mention the bonus. Add {{rank_bonus}} after its reward."
    if not on and mentions:
        return f"{NAMES[game]}'s edited post text still mentions a rank multiplier. Take it out, or use {{rank_bonus}}."
    return None
