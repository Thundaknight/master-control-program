"""The rank bonus: a member's Cipher Shard winnings times a multiplier for their rank, in the games an admin picks
(Settings > Ranks). No Discord calls.

Data Heist isn't in the list on purpose: its payout is the crew's own stakes, split by who put in how much, so a
multiplier would let a high rank turn a big stake into many times that every week.
"""
from __future__ import annotations

from typing import Iterable, Optional

MOST = 20                              # the biggest bonus the Ranks page takes
SETTING = "rank_bonus_games"
VALUES = "rank_bonus_values"           # each rank's multiplier, Rank 1 first, as a comma list
DEFAULT_VALUES = "1,1,2,2,3,3,4,4,5,5"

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
    ("raid", "Firewall Breach", "Everything a player earns from a raid, after a loss is cut."),
)
NAMES = {key: name for key, name, _ in GAMES}


def values(settings) -> list[int]:
    try:
        out = [int(x) for x in (settings[VALUES] or "").split(",")]
    except ValueError:
        out = []
    return out if out and all(1 <= v <= MOST for v in out) else [int(x) for x in DEFAULT_VALUES.split(",")]


def multiplier(settings, rank: int) -> int:
    """A rank past the end of the list (just added, not saved yet) gets the highest rank's bonus."""
    stored = values(settings)
    return stored[min(max(rank, 1), len(stored)) - 1]


def describe(settings) -> str:
    """The bonuses in words: "x1 for Ranks 1-2, x2 for Ranks 3-4 and x5 from Rank 9"."""
    stored = values(settings)
    runs: list[list[int]] = []                 # [first rank, last rank, bonus]
    for rank, value in enumerate(stored, 1):
        if runs and runs[-1][2] == value:
            runs[-1][1] = rank
        else:
            runs.append([rank, rank, value])
    if len(runs) == 1:
        return f"x{stored[0]} for every rank"
    parts = [f"x{v} for " + (f"Rank {a}" if a == b else f"Ranks {a}-{b}") for a, b, v in runs[:-1]]
    return ", ".join(parts) + f" and x{runs[-1][2]} from Rank {runs[-1][0]}"


def parse(stored: Optional[str]) -> set[str]:
    return {key for key in (stored or "").split(",") if key in NAMES}


def store(games: Iterable[str]) -> str:
    picked = set(games)
    return ",".join(key for key in NAMES if key in picked)


def applies(settings, game: str) -> bool:
    return game in parse(settings[SETTING])


def span(settings, game: str) -> Optional[tuple[int, int]]:
    """The smallest and biggest bonus, for the game's posts. None when the bonus is off or every rank has x1."""
    stored = values(settings)
    return (min(stored), max(stored)) if applies(settings, game) and max(stored) > 1 else None


def phrase(game: str, bonus: Optional[tuple[int, int]]) -> str:
    """The {rank_bonus} value in a game's post, from span(): empty when there's no bonus."""
    if not bonus:
        return ""
    low, high = bonus
    how_much = f"x{low} to x{high}" if low != high else f"x{low}"
    return (" × " if game == "decrypt" else ", times ") + f"your rank multiplier ({how_much})"


async def for_member(db, settings, game: str, server_id: int, user_id: int) -> int:
    """What to multiply this member's winnings in `game` by: 1 when the game doesn't have the bonus."""
    if not applies(settings, game):
        return 1
    row = await db.get_member(server_id, user_id)
    return multiplier(settings, row["current_rank"] if row else 1)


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
