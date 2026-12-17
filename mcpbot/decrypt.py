"""Decrypt the Grid: the pure rules of the daily word game (no Discord calls).

Every day at noon Pacific a round posts showing only how many letters the hidden word has. Members press
"Transmit guess" and type the word in a pop-up. The first correct guess wins a base of 4 Cipher Shards (3, 2 or 1 once hints show) times
the winner's rank multiplier (x1 for Ranks 1-2, x2 for 3-4, x3 for 5-6, x4 for 7-8, x5 from Rank 9).

Hints come on a clock from the start of the round: the first letter after 2 hours, a clue after 4 hours, the
last letter after 6 hours and the middle letters, scrambled, after 10 hours. Each hint is its own post in the game channel, removed when the round ends.

A round stays open until the next round starts, even once it's solved (Thunder, 2026-12-17). Only the first solver wins
the full reward, Energy and the win. Everyone who solves it after that gets the late reward, all settings: 1 Cipher
Shard whatever their rank, half a win's Energy and a game win by default. The word stays hidden until the round closes.

Gemini picks each day's word and clue when that's on (Thunder, 2026-12-16): any word of 5 letters or more, no theme.
It gets only the length rules and the words to avoid, never anything about members. Its pick has to pass the same checks as an
admin's word, the word filter and a 90-day repeat check; otherwise the built-in list is used.
"""
from __future__ import annotations

import json
import random
import unicodedata
from datetime import date, datetime, time, timedelta, tzinfo
from importlib import resources
from typing import Iterable, Optional

HINT_HOURS = (2, 4, 6, 10)             # hint n (1-based) is due this many hours after the start
BASE_BY_HINTS = (4, 3, 2, 1, 1)        # base shards with 0 to 4 hints showing, times the rank multiplier
BASE_SHARDS = BASE_BY_HINTS[0]
MAX_MULTIPLIER = 5                     # Ranks 1-2 x1, 3-4 x2, 5-6 x3, 7-8 x4, 9 and up x5
LATE_SHARDS = 1                        # default late reward (setting decrypt_late_shards), no rank multiplier
LATE_ENERGY_PCT = 50                   # default share of a win's Energy for a late solve (decrypt_late_energy_pct)
STREAK_WINS = 3                        # wins in one Monday-Sunday week that earn the streak bonus, once
STREAK_BONUS = 5
REUSE_DAYS = 90
MIN_LEN, MAX_LEN = 4, 10
GUESS_COOLDOWN = 30                    # seconds between one member's guesses
ROUND_HOUR = 12                        # the round starts at noon, local time
HINT_NAMES = ("first letter", "clue", "last letter", "scrambled middle letters")


def load_words() -> list[tuple[str, Optional[str]]]:
    """The built-in list: (WORD, clue) pairs from data/words.txt."""
    text = resources.files("mcpbot").joinpath("data/words.txt").read_text(encoding="utf-8")
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        word, _, clue = line.partition("|")
        out.append((word.strip().upper(), clue.strip() or None))
    return out


def normalize(text: str) -> str:
    """A guess or word as letters only, upper case, accents dropped: " Cipher! " -> "CIPHER"."""
    plain = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in plain if ch.isascii() and ch.isalpha()).upper()


def valid_word(word: str) -> Optional[str]:
    """Why an admin's new word can't be used, or None when it can."""
    clean = normalize(word)
    if clean != word.strip().upper():
        return "Use letters only (A to Z)."
    if not MIN_LEN <= len(clean) <= MAX_LEN:
        return f"Words must be {MIN_LEN} to {MAX_LEN} letters."
    return None


def pick_word(rows: Iterable, today: date, rng: Optional[random.Random] = None) -> Optional[tuple[str, Optional[str]]]:
    """A random word not used in the last 90 days (or, if every word was, the one used longest ago).
    `rows` have word, clue and last_used (a local day or None)."""
    rows = list(rows)
    if not rows:
        return None
    rng = rng or random.Random()
    cutoff = (today - timedelta(days=REUSE_DAYS)).isoformat()
    fresh = [r for r in rows if not r["last_used"] or r["last_used"] < cutoff]
    if not fresh:
        oldest = min(r["last_used"] for r in rows)
        fresh = [r for r in rows if r["last_used"] == oldest]
    row = rng.choice(fresh)
    return row["word"], row["clue"]


def scramble(word: str, seed: int) -> str:
    """The word's letters shuffled, never left in the original order (unless every letter is the same)."""
    rng = random.Random(seed)
    letters = list(word)
    if len(set(letters)) < 2:
        return word
    while True:
        rng.shuffle(letters)
        out = "".join(letters)
        if out != word:
            return out


def hints_due(started_at: datetime, now: datetime) -> int:
    hours = (now - started_at).total_seconds() / 3600
    return sum(1 for h in HINT_HOURS if hours >= h)


def next_hint_at(started_at: datetime, revealed: int) -> Optional[datetime]:
    if revealed >= len(HINT_HOURS):
        return None
    return started_at + timedelta(hours=HINT_HOURS[revealed])


def pattern(word: str, revealed: int) -> str:
    """The word with hinted letters shown: first letter after hint 1, last letter too after hint 3."""
    shown = set()
    if revealed >= 1:
        shown.add(0)
    if revealed >= 3:
        shown.add(len(word) - 1)
    return " ".join(ch if i in shown else "_" for i, ch in enumerate(word))


def hint_title(n: int) -> str:
    """The heading of hint n (1-based): "Hint 2 of 3: clue"."""
    return f"Hint {n} of {len(HINT_HOURS)}: {HINT_NAMES[n - 1]}"


def middle_scrambled(word: str, seed: int) -> str:
    """The letters between the first and last, shuffled: CIPHER -> "HEPI" (never in their real order when it can)."""
    return scramble(word[1:-1], seed)


def hint_body(n: int, word: str, clue: Optional[str], seed: int = 0) -> str:
    """What hint n shows: the word's pattern for letter hints, the clue for hint 2, and for hint 4 the middle
    letters scrambled, between the first and last letter."""
    if n == 2:
        return f"*{clue}*" if clue else "No clue today."
    if n == 4:
        middle = " ".join(middle_scrambled(word, seed))
        return f"`{word[0]}` `{middle}` `{word[-1]}`\nThe middle letters are scrambled."
    return f"`{pattern(word, n)}`"


def shards_text(n: int) -> str:
    return f"**{n}** Cipher Shard{'s' if n != 1 else ''}"


def late_energy(win_energy: int, pct: int) -> int:
    """A late solver's Energy: `pct` percent of a win's, rounded half up (half of 20 is 10)."""
    return (max(0, win_energy) * max(0, min(100, pct)) + 50) // 100


def how_to_play(next_round: datetime, late_shards: int = LATE_SHARDS) -> str:
    """The rules on the round's post. `next_round` is shown as a Discord timestamp."""
    hours = ", ".join(str(h) for h in HINT_HOURS[:-1]) + f" and {HINT_HOURS[-1]}"
    return (
        "1. Work out the hidden key word. You only know how many letters it has until the hints drop.\n"
        "2. Press **Transmit guess** below and type your answer in the window that opens.\n"
        f"3. You can guess once every {GUESS_COOLDOWN} seconds. Only you see the reply, with how many letters "
        "are in the right place.\n"
        "4. The first program to decrypt it wins Cipher Shards and Energy. Everyone who decrypts it after that "
        f"gets {late_shards} Cipher Shard{'s' if late_shards != 1 else ''}.\n"
        f"5. Hints post in this channel after {hours} hours. Each one lowers the reward.\n"
        f"6. The round stays open until the next transmission <t:{int(next_round.timestamp())}:R>."
    )


def next_round_at(day: date, zone: tzinfo) -> datetime:
    """When the round after the one for `day` starts: noon the next local day."""
    return datetime.combine(day + timedelta(days=1), time(ROUND_HOUR), tzinfo=zone)


def wins_line(total_wins: int) -> str:
    """For the public winner post: how many times the winner has won, this win included."""
    if total_wins <= 1:
        return "This is their first win!"
    return f"They have now won **{total_wins}** times."


def later_line(count: int) -> str:
    """How many decrypted it after the winner, for the round's post."""
    return f"{count} more program{'s' if count != 1 else ''} decrypted it after."


def guesses_phrase(guesses) -> str:
    """The " in 3 guesses" or " on the first guess" part of the solve posts; empty when the count isn't known (older rounds)."""
    if not guesses:
        return ""
    if guesses == 1:
        return " on the first guess"
    return f" in **{guesses}** guesses"


def rank_multiplier(rank: int) -> int:
    """x1 for Ranks 1-2, one more for every two ranks after, up to x5."""
    return max(1, min(MAX_MULTIPLIER, (rank + 1) // 2))


def base_for(revealed: int) -> int:
    return BASE_BY_HINTS[min(revealed, len(BASE_BY_HINTS) - 1)]


def shards_for(rank: int, revealed: int = 0) -> int:
    return base_for(revealed) * rank_multiplier(rank)


def streak_bonus(wins_this_week: int) -> int:
    """`wins_this_week` includes the win just made. The bonus is paid once, on the third win."""
    return STREAK_BONUS if wins_this_week == STREAK_WINS else 0


def letter_feedback(guess: str, word: str) -> str:
    """How many letters are in the right place, for the private "Decryption failed" reply."""
    if len(guess) != len(word):
        return f"The key is {len(word)} letters long."
    right = sum(1 for a, b in zip(guess, word) if a == b)
    return f"{right} of {len(word)} letters are in the right place."


def clue_prompt(word: str) -> str:
    return (
        "Write one short clue (under 12 words) for a word guessing game with a Tron and computer network theme. "
        f"The answer is {word}. Never write the answer, any part of it, or any word sharing its first four letters. "
        "No quotation marks. Reply with the clue only."
    )


def safe_clue(clue: Optional[str], word: str) -> Optional[str]:
    """A Gemini clue, or None when it gives the word away or looks wrong."""
    if not clue:
        return None
    clue = " ".join(clue.replace("\"", "").replace("*", "").split())[:120]
    flat = normalize(clue)
    if not clue or word in flat or (len(word) >= 5 and word[:4] in flat) or "<" in clue or "@" in clue:
        return None
    return clue


AI_MIN_LEN = 5          # Gemini's words: any word, 5 letters or more (Thunder, 2026-12-16), up to MAX_LEN
AI_AVOID = 120          # at most this many recent words go in the prompt


def word_prompt(avoid: list[str]) -> str:
    """The Gemini prompt for the day's word. Only the length rules and the words to skip go in. No theme: any
    word is allowed (Thunder, 2026-12-16)."""
    avoid_text = (" Do not pick any of these, they were used recently: " + ", ".join(avoid[:AI_AVOID]) + ".") if avoid else ""
    return (
        "Pick today's secret word for a daily word guessing game on a Discord server. Players see only how many "
        "letters it has, then hints over the day: the first letter, a clue, the last letter and the scrambled middle "
        f"letters. Any topic is fine. Pick one real English word, {AI_MIN_LEN} to {MAX_LEN} letters, letters A to Z "
        "only, no spaces or hyphens, no names or brands, family friendly, and fair to guess (most adults know it). "
        "Surprise us: don't default to the most common choices." + avoid_text +
        " Also write one short clue for it, under 12 words, that never uses the word, any part of it, or any word "
        'sharing its first four letters. Reply with JSON only: {"word": "...", "clue": "..."}.'
    )


def parse_word_reply(text: Optional[str], avoid: Iterable[str]) -> Optional[tuple[str, str]]:
    """Gemini's (WORD, clue), or None when the reply is malformed, the word breaks a rule, is blocked by the word
    filter or was used recently, or the clue gives it away. Never raises."""
    if not text:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):] if "{" in text else text
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, list) and data:
        data = data[0]
    if not isinstance(data, dict) or not isinstance(data.get("word"), str) or not isinstance(data.get("clue"), str):
        return None
    word = data["word"].strip().upper()
    if valid_word(word) is not None or len(word) < AI_MIN_LEN or word in {normalize(w) for w in avoid}:
        return None
    clue = safe_clue(data["clue"], word)
    if clue is None:
        return None
    from .namefilter import blocked_term          # lazy: keeps this module light for the tests that don't need it
    if blocked_term(word) or blocked_term(clue):
        return None
    return word, clue


def iso_to_dt(text: str) -> datetime:
    return datetime.fromisoformat(text)


# ---- Cipher Streak: the whole server's reward for solving every round of a week ----------------------
STREAK_DAYS = 7          # Monday to Sunday (Thunder, 2026-12-15)


def streak_days(monday: date) -> list[date]:
    """The days whose rounds must all be solved for the Cipher Streak: Monday to Sunday."""
    return [monday + timedelta(days=i) for i in range(STREAK_DAYS)]


def streak_count(solved_days: Iterable[str], monday: date) -> int:
    """How many days of the week, counting from Monday without a gap, have a solved round."""
    solved = set(solved_days)
    run = 0
    for day in streak_days(monday):
        if day.isoformat() not in solved:
            break
        run += 1
    return run


def streak_complete(solved_days: Iterable[str], monday: date) -> bool:
    return streak_count(solved_days, monday) == STREAK_DAYS


def streak_broken(solved_days: Iterable[str], monday: date, today: date) -> bool:
    """True once a day before today went unsolved (today's round may still be solved)."""
    solved = set(solved_days)
    return any(d < today and d.isoformat() not in solved for d in streak_days(monday))


def streak_line(solved_days: Iterable[str], monday: date, today: date, reward: int) -> str:
    """For the round's post: how the week's Cipher Streak stands."""
    if streak_broken(solved_days, monday, today):
        return "This week's streak is broken. A new one starts on Monday."
    n = streak_count(solved_days, monday)
    if n == STREAK_DAYS:
        return f"**{STREAK_DAYS} of {STREAK_DAYS}** days solved. The streak is complete!"
    return (f"**{n} of {STREAK_DAYS}** days solved. Solve every round from Monday to Sunday and everyone Rank 2 "
            f"and up gets **{reward}** Cipher Shards.")
