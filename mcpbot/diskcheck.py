"""Disc Check: the pure rules of the movie barcode game (no Discord calls).

A round posts one film's barcode (every moment of the film squeezed into one stripe, made by the n8n workflow from
the server owner's own films) in a temporary channel, on the weekdays and times the admin page lists. Members press
**Scan disc** and type a title as often as they like; every guess counts and every reply is private. Nothing public
says who is right until the round closes. Then the results post reveals the film and ranks everyone who got it by
lowest score (a tie goes to whoever locked in first): 1st, 2nd and 3rd get the most Cipher Shards and Energy,
everyone else who got it the last amount. Shards are times the rank multiplier while Disc Check has the rank bonus (rankbonus).

A member's score is their guesses, but each guess made once hints are out counts as more than one: by default 2 after
hint 1, 3 after hint 2, 4 after hint 3 and 8 after hint 4, so waiting for the hints doesn't win.

The library is a folder of `Title (Year) [tmdb-ID].png` files, each with a `.json` beside it (title, year, alternate
titles, genres, studio, rating, runtime, series).
"""
from __future__ import annotations

import json
import os
import random
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional, Sequence

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_FULL = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DEFAULT_SLOTS = "4@19:00"               # Fridays at 7 PM Pacific
DEFAULT_HOURS = 12
HINT_SHARES = (2, 4, 6, 10)            # hours into a 12-hour round, like Decrypt; scaled to the round's length
HINT_NAMES = ("the studio", "a supporting actor", "the main actor", "the title with letters blanked")
HINT_MODES = ("spread", "fixed")       # spread over the round, or the admin's own times
DEFAULT_HINT_TIMES = "120,240,360,600"  # minutes after the start, for the "fixed" mode
DEFAULT_WEIGHTS = "2,3,4,8"            # what one guess counts as once hint 1, 2, 3, 4 is out
MAX_WEIGHT = 20
GUESS_COOLDOWN = 15                    # seconds between one member's guesses
SLOT_GRACE = timedelta(minutes=30)     # a start time missed by more than this (bot down) waits for the next one
MAX_SLOTS = 14
DEFAULT_SHARDS = "5,4,3,1"             # 1st, 2nd, 3rd, everyone else (before the rank multiplier)
DEFAULT_ENERGY = "20,15,15,10"
PLACES = 4
MEDALS = ("🥇", "🥈", "🥉")
LEADING = ("the ", "a ", "an ")
NUMBER_WORDS = {w: str(n) for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split())}
SEQUEL = re.compile(r"(?: (?:part|chapter|volume|vol|episode))? \d+$")
ROMAN = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9"}
ROMAN_LAST = {"v": "5", "x": "10"}      # only as the last word: "Rocky V", but not "V for Vendetta"
SLOT = re.compile(r"^(-?)([0-6])@([0-2]\d):([0-5]\d)$")


# ---- the library ----------------------------------------------------------------------------------------------------
@dataclass
class Film:
    tmdb_id: int
    title: str
    year: Optional[int]
    image: Path
    original_title: Optional[str] = None
    alternate_titles: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    studio: Optional[str] = None
    certification: Optional[str] = None
    collection: Optional[str] = None
    runtime: Optional[int] = None
    cast: list[str] = field(default_factory=list)       # top-billed first (n8n adds it from Radarr's credits)

    @property
    def label(self) -> str:
        return f"{self.title} ({self.year})" if self.year else self.title

    def names(self) -> list[str]:
        """Every title a guess may match. An alternate title that is just the title without its sequel number
        ("Red" for "RED 2") is left out: it names the first film."""
        first_film = SEQUEL.sub("", normalize(self.title))
        out = [self.title]
        for name in [self.original_title, *self.alternate_titles]:
            if name and name not in out and (first_film == normalize(self.title)
                                             or normalize(name) != first_film):
                out.append(name)
        return out


def library_dir(db_path: Optional[str] = None) -> Path:
    """Where the barcodes are: BARCODE_DIR, else a "barcodes" folder beside the database (/data/barcodes)."""
    folder = os.environ.get("BARCODE_DIR", "").strip()
    return Path(folder) if folder else Path(db_path or "/data/mcp.db").parent / "barcodes"


def film_from(meta: dict, image: Path) -> Optional[Film]:
    """A Film from one .json, or None when it's unusable."""
    try:
        tmdb = int(meta["tmdbId"])
        title = str(meta["title"]).strip()
    except (KeyError, TypeError, ValueError):
        return None
    if not title:
        return None
    year = meta.get("year")
    runtime = meta.get("runtimeMinutes")

    def text(key: str) -> Optional[str]:
        value = meta.get(key)
        return str(value).strip() or None if value else None

    return Film(tmdb_id=tmdb, title=title, year=int(year) if isinstance(year, int) and year > 0 else None, image=image,
                original_title=text("originalTitle"),
                alternate_titles=[str(t) for t in (meta.get("alternateTitles") or []) if t][:15],
                genres=[str(g) for g in (meta.get("genres") or []) if g],
                studio=text("studio"), certification=text("certification"), collection=text("collection"),
                runtime=int(runtime) if isinstance(runtime, int) and runtime > 0 else None,
                cast=[str(c).strip() for c in (meta.get("cast") or []) if c and str(c).strip()][:10])


def load_library(folder: str | os.PathLike) -> list[Film]:
    """Every film in the folder that has both its .json and its .png, sorted by title."""
    root = Path(folder)
    if not root.is_dir():
        return []
    films: dict[int, Film] = {}
    for meta_path in root.glob("*.json"):
        image = meta_path.with_suffix(".png")
        if not image.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        film = film_from(meta, image) if isinstance(meta, dict) else None
        if film is not None:
            films[film.tmdb_id] = film
    return sorted(films.values(), key=lambda f: (normalize(f.title), f.year or 0))


def skip_list(text: Optional[str]) -> list[str]:
    """The admin's "skip these films" box: one title per line."""
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def skipped(film: Film, skips: Iterable[str]) -> bool:
    """Whether a line of the skip box names this film: its title, "Title (Year)" or its TMDB id."""
    for line in skips:
        n = normalize(line)
        if not n:
            continue
        if n in (normalize(film.title), normalize(film.label)) or line.strip() == str(film.tmdb_id):
            return True
    return False


def pick_film(library: Sequence[Film], used: Iterable[int], skips: Iterable[str] = (),
              rng: Optional[random.Random] = None) -> Optional[Film]:
    """A random film that hasn't had a round yet. Once every film has had one, the cycle starts again."""
    rng = rng or random.Random()
    skips = list(skips)
    pool = [f for f in library if not skipped(f, skips)]
    if not pool:
        return None
    seen = set(used)
    fresh = [f for f in pool if f.tmdb_id not in seen]
    return rng.choice(fresh or pool)


# ---- matching a guess -----------------------------------------------------------------------------------------------
@lru_cache(maxsize=32768)       # a guess is compared with every title in the library
def normalize(text: str) -> str:
    """Lower case, no accents or punctuation, "&" as "and", number words and Roman numerals as digits ("Ten" is
    "10", "II" is "2"), no leading "the", "a" or "an". Letters of every script are kept: dropping them would leave a
    foreign title such as "RED リターンズ" (RED 2) as plain "red"."""
    text = unicodedata.normalize("NFKD", text or "")
    text = unicodedata.normalize("NFC", "".join(c for c in text if not unicodedata.combining(c))).lower()
    text = text.replace("&", " and ").replace("'", "").replace("’", "")
    text = re.sub(r"[\W_]+", " ", text).strip()
    words = [NUMBER_WORDS.get(word) or ROMAN.get(word, word) for word in text.split()]
    if len(words) > 1:
        words[-1] = ROMAN_LAST.get(words[-1], words[-1])
    text = " ".join(words)
    for lead in LEADING:
        if text.startswith(lead) and len(text) > len(lead):
            text = text[len(lead):]
            break
    return text


def distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, or limit + 1 once it's clearly over `limit`."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def allowance(name: str) -> int:
    """Typos allowed for a normalized title: none under 5 letters, then one per 6 letters."""
    letters = len(name.replace(" ", ""))
    return 0 if letters < 5 else letters // 6


def numbers(text: str) -> list[str]:
    return re.findall(r"\d+", text)


def closeness(guess: str, film: Film) -> Optional[int]:
    """How far a normalized guess is from the film's nearest title, or None when it's too far to count."""
    best = None
    for name in film.names():
        n = normalize(name)
        if not n or numbers(n) != numbers(guess):       # "Toy Story 2" is never "Toy Story 3"
            continue
        limit = allowance(n)
        d = distance(guess, n, limit)
        if d <= limit and (best is None or d < best):
            best = d
    return best


def is_match(text: str, answer: Film, library: Sequence[Film] = ()) -> bool:
    """Whether a guess names the answer: close enough to one of its titles, and no other film in the library is
    closer (so "Alien" never wins an "Aliens" round when both are there)."""
    guess = normalize(text)
    if not guess:
        return False
    mine = closeness(guess, answer)
    if mine is None:
        return False
    for other in library:
        if other.tmdb_id == answer.tmdb_id:
            continue
        theirs = closeness(guess, other)
        if theirs is not None and theirs < mine:
            return False
    return True


# ---- hints ----------------------------------------------------------------------------------------------------------
def hint_minutes(hours: int) -> list[int]:
    """The spread: the four hints at 2, 4, 6 and 10 hours of a 12-hour round, scaled to the round's length."""
    return [max(1, round(h * 60 * hours / 12)) for h in HINT_SHARES]


def parse_hint_times(text: Optional[str]) -> list[int]:
    """ "120,240,360,600" -> [120, 240, 360, 600]: minutes after the start, sorted. Bad text gives the default."""
    try:
        mins = sorted(int(x) for x in (text or "").replace(" ", "").split(",") if x != "")
    except ValueError:
        mins = []
    if len(mins) != len(HINT_SHARES) or any(m < 1 for m in mins):
        mins = [int(x) for x in DEFAULT_HINT_TIMES.split(",")]
    return mins


def hint_plan(hours: int, mode: str = "spread", times: Optional[str] = None) -> list[int]:
    """When each hint posts, in minutes after the start. Set times at or after the close are dropped."""
    if mode == "fixed":
        return [m for m in parse_hint_times(times) if m < hours * 60]
    return hint_minutes(hours)


def store_plan(minutes: Sequence[int]) -> str:
    return ",".join(str(m) for m in minutes)


def load_plan(text: Optional[str], hours: int) -> list[int]:
    """A round's saved plan (empty text: a round from before plans were saved, so the spread)."""
    if text is None:
        return hint_minutes(hours)
    return [int(x) for x in text.split(",") if x.strip().isdigit()]


def hints_due(started: datetime, now: datetime, plan: Sequence[int]) -> int:
    minutes = (now - started).total_seconds() / 60
    return sum(1 for m in plan if minutes >= m)


def duration_text(minutes: int) -> str:
    """90 -> "1 h 30 min", 120 -> "2 h", 45 -> "45 min"."""
    h, m = divmod(int(minutes), 60)
    if h and m:
        return f"{h} h {m} min"
    return f"{h} h" if h else f"{m} min"


def clock_text(minutes: int) -> str:
    """Minutes as the admin page's H:MM box: 150 -> "2:30"."""
    return f"{minutes // 60}:{minutes % 60:02d}"


def parse_clock(text: str) -> int:
    """ "2:30" or "2" (hours) -> minutes. Raises ValueError."""
    text = text.strip()
    m = re.fullmatch(r"(\d{1,2})(?::([0-5]\d))?", text)
    if not m:
        raise ValueError(text)
    return int(m.group(1)) * 60 + int(m.group(2) or 0)


def title_pattern(title: str) -> str:
    """Each word's first letter or digit, the rest blanked: "10 Things I Hate About You" -> "1_ T_____ I H___ ..."."""
    out = []
    for word in title.split():
        shown, chars = False, []
        for c in word:
            if c.isalnum():
                chars.append(c if not shown else "_")
                shown = True
            else:
                chars.append(c)
        out.append("".join(chars))
    return " ".join(out)


def hint_text(film: Film, n: int) -> str:
    """Hint n (1 to 4). The year and genres are on the round post itself."""
    if n == 1:
        # Never the series: its name usually gives the title away, and this is the first hint.
        return f"Studio: {film.studio}" if film.studio else "No studio on file"
    if n == 2:
        # Third-billed when there is one: the second name is often a co-lead.
        return f"Supporting actor: {film.cast[1:3][-1]}" if len(film.cast) > 1 else "No supporting actor on file"
    if n == 3:
        return f"Starring {film.cast[0]}" if film.cast else "No cast on file"
    return f"`{title_pattern(film.title)}`"


def hint_rows(hours: int, mode: str, times: Optional[str], weights: Sequence[int]) -> list[tuple[str, str, str, int]]:
    """The admin page's hint list: (hint, when, what it shows, what a guess counts as from then on)."""
    details = ("The film's studio", "A supporting actor (third-billed, or second if that's all there is)",
               "The main actor (top-billed)", "The title with all but first letters blanked")
    rows = [("On the post", "At the start", "Release year and genre", 1)]
    planned = parse_hint_times(times) if mode == "fixed" else hint_minutes(hours)
    posts = len(hint_plan(hours, mode, times))
    for i, (minutes, what) in enumerate(zip(planned, details), 1):
        if i <= posts:
            rows.append((f"Hint {i}", f"{duration_text(minutes)} in", what, guess_weight(weights, i)))
        else:
            rows.append((f"Hint {i}", f"Won't post ({duration_text(minutes)} is after the close)", what, 0))
    return rows


def year_text(film: Optional[Film]) -> str:
    return str(film.year) if film is not None and film.year else "Unknown"


def genres_text(film: Optional[Film]) -> str:
    return ", ".join(film.genres[:3]) if film is not None and film.genres else "Unknown"


def hours_phrase(plan: Sequence[int]) -> str:
    """When the hints post, for the round's rules: "2, 4, 6 and 10 hours", "30, 60, 90 and 150 minutes" or, for
    mixed set times, "1 h 30 min, 3 h and 5 h"."""
    mins = list(plan)
    if not mins:
        return "never (no hints this round)"
    if all(m % 60 == 0 for m in mins):
        nums, unit = [str(m // 60) for m in mins], " hours" if mins[-1] != 60 or len(mins) > 1 else " hour"
    elif all(m < 60 for m in mins):
        nums, unit = [str(m) for m in mins], " minutes"
    else:
        nums, unit = [duration_text(m) for m in mins], ""
    if len(nums) == 1:
        return nums[0] + unit
    return ", ".join(nums[:-1]) + f" and {nums[-1]}{unit}"


# ---- guess multipliers ----------------------------------------------------------------------------------------------
def parse_weights(text: Optional[str]) -> list[int]:
    """ "2,3,4,8" -> [2, 3, 4, 8]: what one guess counts as after hint 1, 2, 3 and 4. Bad text gives the default;
    None (a round from before multipliers) gives 1s."""
    if text is None:
        return [1] * len(HINT_SHARES)
    try:
        nums = [int(x) for x in text.replace(" ", "").split(",") if x != ""]
    except ValueError:
        nums = []
    if len(nums) != len(HINT_SHARES) or any(not 1 <= n <= MAX_WEIGHT for n in nums):
        nums = [int(x) for x in DEFAULT_WEIGHTS.split(",")]
    return nums


def guess_weight(weights: Sequence[int], hints_out: int) -> int:
    """What one guess counts as with `hints_out` hints posted: 1 before any hint."""
    return weights[min(hints_out, len(weights)) - 1] if hints_out > 0 and weights else 1


def weights_phrase(weights: Sequence[int], hints: Optional[int] = None) -> str:
    """For the round's rules: "2 after hint 1, 3 after hint 2, 4 after hint 3 and 8 after hint 4". `hints` is how many
    hints the round posts (the rest are left out). All 1s: "still 1 (no multipliers)"."""
    shown = list(weights)[:len(weights) if hints is None else hints]
    if not shown or all(w == 1 for w in shown):
        return "still 1 (no multipliers)"
    parts = [f"{w} after hint {i}" for i, w in enumerate(shown, 1)]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" and {parts[-1]}"


def score_text(score: int, guesses: int) -> str:
    """ "3 guesses, a score of 7", or just "1 guess" when no guess was multiplied."""
    if score == guesses:
        return guesses_text(guesses)
    return f"{guesses_text(guesses)}, a score of {score}"


# ---- the schedule ---------------------------------------------------------------------------------------------------
def parse_slots(text: Optional[str]) -> list[tuple[int, str, bool]]:
    """ "4@19:00 -6@15:00" -> [(4, "19:00", True), (6, "15:00", False)]: weekday (Monday 0), time, on."""
    out, seen = [], set()
    for part in (text or "").split():
        m = SLOT.match(part)
        if not m or int(m.group(3)) > 23:
            continue
        key = (int(m.group(2)), f"{m.group(3)}:{m.group(4)}")
        if key in seen:
            continue
        seen.add(key)
        out.append((key[0], key[1], m.group(1) != "-"))
    return sorted(out, key=lambda s: (s[0], s[1]))


def format_slots(rows: Iterable[tuple[int, str, bool]]) -> str:
    return " ".join(("" if on else "-") + f"{d}@{hm}" for d, hm, on in rows)


def active_slots(text: Optional[str]) -> list[tuple[int, str]]:
    return [(d, hm) for d, hm, on in parse_slots(text) if on]


def slot_key(day: int, hm: str) -> str:
    return f"{day}@{hm}"


def slot_label(day: int, hm: str) -> str:
    h, m = (int(x) for x in hm.split(":"))
    return f"{DAY_FULL[day]} {h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def slot_start(day: date, hm: str, zone: tzinfo) -> datetime:
    h, m = (int(x) for x in hm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=zone)


def slot_due(text: Optional[str], now: datetime, zone: tzinfo) -> Optional[tuple[date, str, datetime]]:
    """The round that should be starting now: (local day, slot key, start), or None. A start missed by more than
    SLOT_GRACE is skipped."""
    local = now.astimezone(zone)
    today = local.date()
    for d, hm in active_slots(text):
        if d != today.weekday():
            continue
        start = slot_start(today, hm, zone)
        if start <= local < start + SLOT_GRACE:
            return today, slot_key(d, hm), start
    return None


def next_start(text: Optional[str], after: datetime, zone: tzinfo) -> Optional[datetime]:
    """The next round start after `after`, within a week, or None when no times are on."""
    local = after.astimezone(zone)
    best = None
    for offset in range(8):
        day = local.date() + timedelta(days=offset)
        for d, hm in active_slots(text):
            if d == day.weekday():
                start = slot_start(day, hm, zone)
                if start > local and (best is None or start < best):
                    best = start
        if best is not None:
            return best
    return best


# ---- results --------------------------------------------------------------------------------------------------------
def parse_amounts(text: Optional[str], default: str) -> list[int]:
    """ "5,4,3,1" -> [5, 4, 3, 1]: 1st, 2nd, 3rd, everyone else."""
    try:
        nums = [max(0, int(x)) for x in (text or "").replace(" ", "").split(",") if x != ""]
    except ValueError:
        nums = []
    if len(nums) != PLACES:
        nums = [int(x) for x in default.split(",")]
    return nums


def ranking(solvers: Iterable[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """(user, score, solved at) sorted: lowest score first, then whoever locked in earlier."""
    return sorted(solvers, key=lambda s: (s[1], s[2], s[0]))


def place_amount(amounts: Sequence[int], place: int) -> int:
    """What place `place` (0 = 1st) gets from a 1st/2nd/3rd/rest list."""
    return amounts[min(place, PLACES - 1)]


def guesses_text(n: int) -> str:
    return f"{n} guess{'es' if n != 1 else ''}"


def results_lines(placed: Sequence[tuple[int, int, int, int, int]], rest_shards: int, rest_energy: int,
                  rank_bonus: bool = True) -> list[str]:
    """The results post's lines. `placed` is (user, score, guesses, shards paid, energy) in ranking order."""
    if not placed:
        return ["Nobody identified the film this time."]
    lines = []
    for i, (uid, score, guesses, shards, energy) in enumerate(placed[:3]):
        how = f"scored {score} in {guesses_text(guesses)}" if score != guesses else f"in {guesses_text(guesses)}"
        lines.append(f"{MEDALS[i]} <@{uid}> {how}: **{shards}** Cipher Shards and {energy} Energy")
    others = len(placed) - 3
    if others > 0:
        lines.append(f"…and **{others}** more program{'s' if others != 1 else ''} identified it "
                     f"({rest_shards} Cipher Shard{'s' if rest_shards != 1 else ''}{' × rank multiplier' if rank_bonus else ''} and "
                     f"{rest_energy} Energy each).")
    return lines
