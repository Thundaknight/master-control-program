"""Decrypt the Grid: the pure rules of the daily word game (no Discord calls).

A round posts at each of the day's round times (noon Pacific by default; or several a day),
showing only how many letters the hidden word has. Members press
"Transmit guess" and type the word in a pop-up. The first correct guess wins a base of 4 Cipher Shards (3, 2 or 1 once hints show) times
the winner's rank multiplier (rankbonus) while Decrypt has the rank bonus.

Hints come on a clock from the start of the round: the first letter after 2 hours, a clue after 4 hours, the
last letter after 6 hours and the middle letters, scrambled, after 10 hours. With several rounds a day the hints are
spread over each round at the same share (a 6 hour round: 30 minutes, 1, 1.5 and 2.5 hours), or kept at those hours
with the ones after the round's end skipped (setting decrypt_hint_mode). Wins from the day's second round on pay
decrypt_extra_pct percent of the usual Cipher Shards and Energy. Each hint is its own post in the game channel, removed when the round ends.

A round stays open until the next round starts, even once it's solved. Only the first solver wins
the full reward, Energy and the win. Everyone who solves it after that gets the late reward, all settings: 1 Cipher
Shard whatever their rank, half a win's Energy and a game win by default. The word stays hidden until the round closes.

Gemini picks each day's word and clue when that's on: any word of 5 letters or more, no theme.
It gets only the length rules and the words to avoid, never anything about members. Its pick has to pass the same checks as an
admin's word, the word filter and a 90-day repeat check; otherwise the built-in list is used.

Every word is in UK spelling: Gemini is asked for it, and an American spelling from Gemini or the list is swapped for
the UK one (data/uk_spelling.txt) before the round starts.

With the real word check on, a guess of the right length has to be a real word: the reply says how many letters are
in the right place, so "AAAAA" would find every A. A guess that isn't a word gets no such reply and isn't counted.
"""
from __future__ import annotations

import json
import random
import unicodedata
from datetime import date, datetime, time, timedelta, tzinfo
from functools import lru_cache
from importlib import resources
from typing import Iterable, Optional

HINT_HOURS = (2, 4, 6, 10)             # hint n (1-based) is due this many hours after the start
BASE_BY_HINTS = (4, 3, 2, 1, 1)        # base shards with 0 to 4 hints showing, times the rank multiplier
BASE_SHARDS = BASE_BY_HINTS[0]
LATE_SHARDS = 1                        # default late reward (setting decrypt_late_shards), no rank multiplier
LATE_ENERGY_PCT = 50                   # default share of a win's Energy for a late solve (decrypt_late_energy_pct)
STREAK_WINS = 3                        # wins in one Monday-Sunday week that earn the streak bonus, once
STREAK_BONUS = 5
REUSE_DAYS = 90
MIN_LEN, MAX_LEN = 4, 10
GUESS_COOLDOWN = 30                    # seconds between one member's guesses
ROUND_HOUR = 12                        # the round starts at noon, local time, unless decrypt_times says otherwise
DAY_MINUTES = 24 * 60
SLOT_GRACE = timedelta(minutes=30)     # a round time missed by more than this (bot down) waits for the next one
HINT_MODES = ("spread", "fixed")
STREAK_NEEDS = ("any", "all")
HINT_NAMES = ("first letter", "clue", "last letter", "scrambled middle letters")


# Right in the UK with one meaning but American with another (a gas meter, but 100 metres), so a clue could make them
# wrong. They're never the hidden word. RECOGNIZER is here because Tron's own name for it can't be respelled.
NOT_UK = frozenset("METER METERS TIRE TIRES CURB CURBS DRAFT DRAFTS LICENSE LICENSES RECOGNIZER".split())


@lru_cache(maxsize=1)
def uk_spellings() -> dict[str, str]:
    """American spelling -> UK spelling, from data/uk_spelling.txt."""
    text = resources.files("mcpbot").joinpath("data/uk_spelling.txt").read_text(encoding="utf-8")
    return dict(line.split() for line in text.splitlines() if line.strip() and not line.startswith("#"))


def uk_spelling(word: str) -> str:
    """A normalized word in UK spelling: CALDRON -> CAULDRON. Words that aren't American come back as they are."""
    return uk_spellings().get(word, word)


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
    if clean in NOT_UK:
        return f"{clean} can be an American spelling, and Decrypt only uses UK spelling."
    return None


def pick_word(rows: Iterable, today: date, rng: Optional[random.Random] = None) -> Optional[tuple[str, Optional[str]]]:
    """A random word not used in the last 90 days (or, if every word was, the one used longest ago).
    `rows` have word, clue and last_used (a local day or None). The word comes back as listed; rows that can't be
    used in UK spelling are skipped."""
    rows = [r for r in rows if valid_word(uk_spelling(r["word"])) is None]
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


def hint_offsets(text: Optional[str]) -> list[int]:
    """A round's hint times in minutes after its start (word_rounds.hint_minutes); None is the classic 2/4/6/10 h."""
    if not text:
        return [h * 60 for h in HINT_HOURS]
    return [int(x) for x in text.split()]


def hint_minutes(length_minutes: int, mode: str = "spread") -> list[int]:
    """The hint times for a round open `length_minutes`: "spread" keeps each hint at the same share of the round as in
    a 24 hour round; "fixed" keeps 2, 4, 6 and 10 hours and drops the ones at or after the round's end."""
    if mode == "fixed":
        return [h * 60 for h in HINT_HOURS if h * 60 < length_minutes]
    return [max(1, int(h * 60 * length_minutes / DAY_MINUTES + 0.5)) for h in HINT_HOURS]


def hints_due(started_at: datetime, now: datetime, offsets: Optional[list[int]] = None) -> int:
    minutes = (now - started_at).total_seconds() / 60
    return sum(1 for m in (offsets if offsets is not None else hint_offsets(None)) if minutes >= m)


def next_hint_at(started_at: datetime, revealed: int, offsets: Optional[list[int]] = None) -> Optional[datetime]:
    offsets = offsets if offsets is not None else hint_offsets(None)
    if revealed >= len(offsets):
        return None
    return started_at + timedelta(minutes=offsets[revealed])


def duration_text(minutes: int) -> str:
    """30 -> "30 minutes", 60 -> "1 hour", 90 -> "1½ hours", 100 -> "1 hour 40 minutes"."""
    h, m = divmod(int(minutes), 60)
    if not h:
        return f"{m} minute{'s' if m != 1 else ''}"
    if not m:
        return f"{h} hour{'s' if h != 1 else ''}"
    if m == 30:
        return f"{h}½ hours"
    return f"{h} hour{'s' if h != 1 else ''} {m} minute{'s' if m != 1 else ''}"


def and_join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def hints_phrase(offsets: list[int]) -> str:
    """When the hints post, for the round's rules: "2, 4, 6 and 10 hours" or "30 minutes, 1 hour, ..."."""
    if not offsets:
        return ""
    if all(m % 60 == 0 for m in offsets):
        return and_join([str(m // 60) for m in offsets]) + " hours"
    return and_join([duration_text(m) for m in offsets])


def hint_hours_value(offsets: list[int]) -> str:
    """The {hint_hours} value of the post text: the hint times in hours, "2, 4, 6 and 10" (or "0.5, 1, 1.5 and 2.5")."""
    return and_join([f"{m / 60:g}" for m in offsets]) if offsets else "no"


def scaled(amount: int, pct: int) -> int:
    """`pct` percent of a reward, rounded half up, never below 1 unless the reward or the percent is 0."""
    pct = max(0, min(100, pct))
    if amount <= 0 or pct == 0:
        return 0
    return max(1, (amount * pct + 50) // 100)


# ---- round times ----------------------------------------------------------------------------------------
def parse_times(text: Optional[str]) -> list[tuple[str, bool]]:
    """The decrypt_times setting as (HH:MM, on) in the order saved. A "-" in front marks a time switched off.
    Bad entries and repeats are dropped."""
    out, seen = [], set()
    for token in (text or "").split():
        on = not token.startswith("-")
        hm = token.lstrip("-")
        try:
            hour, minute = (int(x) for x in hm.split(":"))
        except ValueError:
            continue
        if not (0 <= hour < 24 and 0 <= minute < 60):
            continue
        hm = f"{hour:02d}:{minute:02d}"
        if hm in seen:
            continue
        seen.add(hm)
        out.append((hm, on))
    return out


def format_times(rows: Iterable[tuple[str, bool]]) -> str:
    return " ".join(("" if on else "-") + hm for hm, on in rows)


def to_minutes(hm: str) -> int:
    hour, minute = (int(x) for x in hm.split(":"))
    return hour * 60 + minute


def active_slots(text: Optional[str]) -> list[str]:
    """The round times that are on, earliest first."""
    return sorted({hm for hm, on in parse_times(text) if on}, key=to_minutes)


def slot_start(day: date, hm: str, zone: tzinfo) -> datetime:
    return datetime.combine(day, time(*(int(x) for x in hm.split(":"))), tzinfo=zone)


def slot_due(text: Optional[str], now: datetime) -> Optional[tuple[date, str, datetime]]:
    """The latest round time at or before `now` (a Pacific datetime): (its day, its HH:MM, its start). None when no
    time is on."""
    slots = active_slots(text)
    if not slots:
        return None
    for day in (now.date(), now.date() - timedelta(days=1)):
        for hm in reversed(slots):
            start = slot_start(day, hm, now.tzinfo)
            if start <= now:
                return day, hm, start
    return None


def next_slot_after(text: Optional[str], at: datetime) -> datetime:
    """The first round time after `at` (a Pacific datetime); 24 hours on when no time is on."""
    slots = active_slots(text)
    for day in (at.date(), at.date() + timedelta(days=1)):
        for hm in slots:
            start = slot_start(day, hm, at.tzinfo)
            if start > at:
                return start
    return at + timedelta(days=1)


def plan_round(times: Optional[str], mode: str, start: datetime) -> tuple[datetime, list[int]]:
    """For a round starting at `start` (Pacific): when the next round is due and its hint times in minutes."""
    ends = next_slot_after(times, start)
    length = max(1, int((ends - start).total_seconds() // 60))
    return ends, hint_minutes(length, mode)


def later_slot_on_day(text: Optional[str], hm: str) -> bool:
    """True when a round time that's on comes after `hm` on the same day."""
    return any(to_minutes(s) > to_minutes(hm) for s in active_slots(text))


def slot_label(hm: str) -> str:
    """ "18:00" -> "6:00 PM", for the admin page (Pacific)."""
    hour, minute = (int(x) for x in hm.split(":"))
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def pattern(word: str, revealed: int) -> str:
    """The word with hinted letters shown: first letter after hint 1, last letter too after hint 3."""
    shown = set()
    if revealed >= 1:
        shown.add(0)
    if revealed >= 3:
        shown.add(len(word) - 1)
    return " ".join(ch if i in shown else "_" for i, ch in enumerate(word))


def hint_title(n: int, total: int = len(HINT_HOURS)) -> str:
    """The heading of hint n (1-based): "Hint 2 of 4: clue"."""
    return f"Hint {n} of {total}: {HINT_NAMES[n - 1]}"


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


def how_to_play(next_round: datetime, late_shards: int = LATE_SHARDS, offsets: Optional[list[int]] = None) -> str:
    """The rules on the round's post. `next_round` is shown as a Discord timestamp."""
    offsets = offsets if offsets is not None else hint_offsets(None)
    hints = (f"5. Hints post in this channel after {hints_phrase(offsets)}. Each one lowers the reward.\n" if offsets
             else "5. This round is too short for hints.\n")
    return (
        "1. Work out the hidden key word. You only know how many letters it has until the hints drop.\n"
        "2. Press **Transmit guess** below and type your answer in the window that opens.\n"
        f"3. You can guess once every {GUESS_COOLDOWN} seconds. Only you see the reply, with how many letters "
        "are in the right place.\n"
        "4. The first program to decrypt it wins Cipher Shards and Energy. Everyone who decrypts it after that "
        f"gets {late_shards} Cipher Shard{'s' if late_shards != 1 else ''}.\n"
        + hints +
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


# ---- the round's results post ------------------------------------------------------------
RESULTS_TOP = 5
RESULT_MARKS = ("🥇", "🥈", "🥉", "4.", "5.")


def hints_out(started_at: datetime, solved_at: datetime, offsets: list[int],
              bought: Iterable[tuple[int, datetime]] = ()) -> int:
    """How many hints a solver had out when they decrypted it: the public hints due by then, or the highest hint
    they'd bought by then, whichever is more."""
    public = hints_due(started_at, solved_at, offsets)
    own = max((hint for hint, at in bought if at <= solved_at), default=0)
    return min(max(public, own), len(offsets)) if offsets else own


def rank_solvers(solvers: Iterable[dict]) -> list[dict]:
    """Solvers by fewest guesses, ties to whoever solved it first. A solve with no guess count (older rounds) goes last."""
    return sorted(solvers, key=lambda s: (s["guesses"] is None, s["guesses"] or 0, s["solved_at"]))


def guess_count_text(guesses) -> str:
    if not guesses:
        return "guesses not counted"
    return f"{guesses} guess{'es' if guesses != 1 else ''}"


def hint_count_text(hints: int) -> str:
    if not hints:
        return "no hints"
    return f"{hints} hint{'s' if hints != 1 else ''}"


def result_line(solver: dict, mark: str = "") -> str:
    """One member's line: mention, guesses and hints out. Mentions in an embed never ping."""
    start = f"{mark} " if mark else ""
    return f"{start}<@{solver['user_id']}>: {guess_count_text(solver['guesses'])}, {hint_count_text(solver['hints'])}"


def results_values(solvers: list[dict], word: str, started_at: datetime, players: int) -> dict[str, str]:
    """The {values} for the results post. `solvers` are dicts with user_id, guesses, solved_at, first and hints.
    {top} is the five fewest-guess solvers; {first} is the first solver's line, empty (so its section is dropped)
    when they're already in the five."""
    ranked = rank_solvers(solvers)
    top = ranked[:RESULTS_TOP]
    first = next((s for s in solvers if s.get("first")), None)
    return {
        "top": ("\n".join(result_line(s, RESULT_MARKS[i]) for i, s in enumerate(top)) if top
                else "Nobody decrypted it this round."),
        "first": result_line(first) if first is not None and all(s is not first for s in top) else "",
        "word": word,
        "started": f"<t:{int(started_at.timestamp())}:f>",
        "solvers": str(len(solvers)),
        "players": str(players),
    }


def base_for(revealed: int) -> int:
    return BASE_BY_HINTS[min(revealed, len(BASE_BY_HINTS) - 1)]


def streak_bonus(wins_this_week: int) -> int:
    """`wins_this_week` includes the win just made. The bonus is paid once, on the third win."""
    return STREAK_BONUS if wins_this_week == STREAK_WINS else 0


def letter_feedback(guess: str, word: str) -> str:
    """How many letters are in the right place, for the private "Decryption failed" reply."""
    if len(guess) != len(word):
        return f"The key is {len(word)} letters long."
    right = sum(1 for a, b in zip(guess, word) if a == b)
    return f"{right} of {len(word)} letters are in the right place."


def repeated_letter(guess: str) -> bool:
    """One letter over and over ("AAAAA"): never a word, so it's refused without asking Gemini."""
    return len(guess) >= MIN_LEN and len(set(guess)) == 1


def guess_prompt(guess: str) -> str:
    """Ask Gemini whether a guess is a real word. `guess` is normalized (A to Z only), so it can't carry instructions
    in sentences, and nothing about the member or the key goes in."""
    return (
        f'Is "{guess}" a real English word that a standard dictionary lists? Count plurals, verb forms, British and '
        "American spellings, and common informal words. Don't count random letters, repeated letters, misspellings, "
        "abbreviations, two words run together, or names of people, places and brands. "
        'Reply with JSON only: {"real": true} or {"real": false}.'
    )


def parse_guess_reply(text: Optional[str]) -> Optional[bool]:
    """Gemini's answer to guess_prompt, or None when there's no clear one. Never raises."""
    try:
        data = json.loads(text or "")
    except ValueError:
        return None
    real = data.get("real") if isinstance(data, dict) else None
    return real if isinstance(real, bool) else None


def clue_prompt(word: str) -> str:
    return (
        "Write one short clue (under 12 words) for a word guessing game with a Tron and computer network theme. "
        f"The answer is {word}. Use UK spelling. Never write the answer, any part of it, or any word sharing its first four letters. "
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


AI_MIN_LEN = 5          # Gemini's words: any word, 5 letters or more, up to MAX_LEN
AI_AVOID = 120          # at most this many recent words go in the prompt


def word_prompt(avoid: list[str]) -> str:
    """The Gemini prompt for the day's word. Only the length rules and the words to skip go in. No theme: any
    word is allowed."""
    avoid_text = (" Do not pick any of these, they were used recently: " + ", ".join(avoid[:AI_AVOID]) + ".") if avoid else ""
    return (
        "Pick today's secret word for a daily word guessing game on a Discord server. Players see only how many "
        "letters it has, then hints over the day: the first letter, a clue, the last letter and the scrambled middle "
        f"letters. Any topic is fine. Pick one real English word, {AI_MIN_LEN} to {MAX_LEN} letters, letters A to Z "
        "only, no spaces or hyphens, no names or brands, family friendly, and fair to guess (most adults know it). "
        "Surprise us: don't default to the most common choices. The word must be in UK (British) spelling, such as "
        "CAULDRON, COLOUR, FIBRE or REALISE, never the American spelling, and a word people in the UK use." + avoid_text +
        " Also write one short clue for it in UK spelling, under 12 words, that never uses the word, any part of it, or any word "
        'sharing its first four letters. Reply with JSON only: {"word": "...", "clue": "..."}.'
    )


def parse_word_reply(text: Optional[str], avoid: Iterable[str]) -> Optional[tuple[str, str]]:
    """Gemini's (WORD, clue), the word in UK spelling, or None when the reply is malformed, the word breaks a rule, is blocked by the word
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
    given = data["word"].strip().upper()
    word = uk_spelling(given)
    if valid_word(word) is not None or len(word) < AI_MIN_LEN or word in {uk_spelling(normalize(w)) for w in avoid}:
        return None
    clue = safe_clue(data["clue"], word)
    if clue is None or safe_clue(clue, given) is None:       # the American spelling gives it away too
        return None
    from .namefilter import blocked_term          # lazy: keeps this module light for the tests that don't need it
    if blocked_term(word) or blocked_term(clue):
        return None
    return word, clue


def iso_to_dt(text: str) -> datetime:
    return datetime.fromisoformat(text)


# ---- Cipher Streak: the whole server's reward for solving every round of a week ----------------------
STREAK_DAYS = 7          # Monday to Sunday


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


def streak_line(solved_days: Iterable[str], monday: date, today: date, reward: int, rank_bonus: str = "") -> str:
    """For the round's post: how the week's Cipher Streak stands."""
    if streak_broken(solved_days, monday, today):
        return "This week's streak is broken. A new one starts on Monday."
    n = streak_count(solved_days, monday)
    if n == STREAK_DAYS:
        return f"**{STREAK_DAYS} of {STREAK_DAYS}** days solved. The streak is complete!"
    return (f"**{n} of {STREAK_DAYS}** days solved. Solve every round from Monday to Sunday and everyone Rank 2 "
            f"and up gets **{reward}** Cipher Shards{rank_bonus}.")
