"""Firewall Breach: the pure rules of the raid game (no Discord calls).

One Firewall, one shared HP bar and three roles. Scanners decode a cipher to narrow each question to two answers,
Breakers answer it to deal damage, and Patchers keep the Team Capacitor charged, which makes questions come faster.
At a low HP the Firewall tries to break out into other channels, and anyone can block it. At 0 HP the raid is won;
when time runs out it's lost.

A raid's life (raids.status): scheduled -> signup -> fight -> breakout -> fight -> won, lost or cancelled.
"""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo
from typing import Iterable, Mapping, Optional, Sequence

from . import trivia
from .decrypt import normalize
from .namefilter import TermLists, blocked_term

ROLES = ("scanner", "breaker", "patcher")
ROLE_NAMES = {"scanner": "Scanner", "breaker": "Breaker", "patcher": "Patcher"}
ROLE_EMOJI = {"scanner": "🛰️", "breaker": "⚔️", "patcher": "🔋"}
RUNNING = ("signup", "fight", "breakout")
ENDED = ("won", "lost", "cancelled")

LETTERS = trivia.LETTERS
MISSED_HOURS = 24            # a raid whose sign-up is this late (MCP was offline) is called off instead
BATCH = 5                    # questions and ciphers per Gemini call; the reply has to fit its token limit
STOCK_LOW = 8                # ask Gemini for more once fewer questions than this are ready
BAR_CELLS = 20


# ---- schedule ---------------------------------------------------------------------------------------------
def next_signup(now: datetime, weekday: int, hour: int, zone: tzinfo) -> datetime:
    """The next usual sign-up time after `now` (Monday is 0)."""
    local = now.astimezone(zone)
    day = local.date() + timedelta(days=(weekday - local.weekday()) % 7)
    at = datetime.combine(day, time(hour), tzinfo=zone)
    return at if at > local else datetime.combine(day + timedelta(days=7), time(hour), tzinfo=zone)


def overlaps(start: datetime, end: datetime, others: Iterable[tuple[datetime, datetime]]) -> bool:
    return any(start < b and a < end for a, b in others)


# ---- roles --------------------------------------------------------------------------------------------------
def short_roles(counts: Mapping[str, int], role: str, gap: int) -> list[str]:
    """The roles that need people more than `role` does, or [] when joining it needs no warning: a role is
    crowded once it has `gap` more players than the smallest one."""
    smallest = min(counts.get(r, 0) for r in ROLES)
    if counts.get(role, 0) - smallest < max(1, gap):
        return []
    return [r for r in ROLES if r != role and counts.get(role, 0) - counts.get(r, 0) >= max(1, gap)]


def crowded_text(counts: Mapping[str, int], role: str, short: Sequence[str]) -> str:
    n = counts.get(role, 0)
    many = f"{n} player{'s are' if n != 1 else ' is'} already {ROLE_NAMES[role]}{'s' if n != 1 else ''}"
    empty = [ROLE_NAMES[r] for r in short if not counts.get(r, 0)]
    low = [f"only {counts[r]} {'is a' if counts[r] == 1 else 'are'} {ROLE_NAMES[r]}{'' if counts[r] == 1 else 's'}"
           for r in short if counts.get(r, 0)]
    parts = ([f"nobody is a {' or '.join(empty)}"] if empty else []) + low
    return f"{many} and {' and '.join(parts)}. Do you really want this?"


def synergy(active: Mapping[str, int], pct: int) -> bool:
    """Did the teams end close to equal? The smallest team against the largest, counting only active players."""
    sizes = [active.get(r, 0) for r in ROLES]
    return min(sizes) > 0 and min(sizes) * 100 >= max(sizes) * pct


# ---- the fight ----------------------------------------------------------------------------------------------
def boss_hp(base: int, per_player: int, players: int) -> int:
    return max(1, base + per_player * players)


def question_minutes(capacitor: int, slow: int, fast: int) -> float:
    """Minutes between questions: `slow` with an empty Capacitor, `fast` with a full one."""
    slow, fast = max(slow, fast), min(slow, fast)
    return slow - (slow - fast) * max(0, min(100, capacitor)) / 100


def question_damage(settings: Mapping, wrong: int, scanned: bool) -> int:
    """What a right answer deals after `wrong` misses. The cut keeps guessing from being free once the Capacitor is
    empty and there's nothing left to drain."""
    share = max(settings["raid_min_damage"], 100 - settings["raid_wrong_cut"] * wrong)
    bonus = 100 + (settings["raid_scan_bonus"] if scanned else 0)
    return max(1, settings["raid_damage"] * share * bonus // 10000)


PICTURES = (5, 25, 50, 75, 100)     # data/raid-<n>.jpg, the boss at that much HP


def picture_stage(hp_pct: int) -> int:
    """Which boss picture to show: it changes as the HP drops to each stage."""
    return next((stage for stage in PICTURES if hp_pct <= stage), PICTURES[-1])


def drain(capacitor: int, amount: int) -> int:
    return max(0, capacitor - amount)


def hit(hp: int, max_hp: int, damage: int, breakout_pct: int, breakout_done: bool) -> tuple[int, int, str]:
    """(HP left, damage dealt, "won", "breakout" or ""). Before the breakout a hit stops at its HP, so a big one
    can't skip it."""
    if breakout_pct > 0 and not breakout_done:
        floor = -(-max_hp * breakout_pct // 100)
        if hp - damage <= floor:
            return min(hp, floor), max(0, hp - floor), "breakout"
    left = max(0, hp - damage)
    return left, hp - left, "" if left else "won"


def advance_queue(timer_from: Optional[datetime], queued: int, limit: int, minutes: float,
                  now: datetime) -> tuple[Optional[datetime], int]:
    """(timer start, questions waiting) at `now`. The timer counts from the last arrival with the Capacitor as it is
    now, so a recharge shortens the wait straight away. A full queue pauses it (None)."""
    if timer_from is None:
        return (None, queued) if queued >= limit else (now, queued)
    step = timedelta(minutes=minutes)
    while queued < limit and timer_from + step <= now:
        timer_from += step
        queued += 1
    return (None if queued >= limit else timer_from), queued


# ---- the breakout -------------------------------------------------------------------------------------------
def alert_times(start: datetime, length_s: int, alert_s: int, count: int,
                rng: Optional[random.Random] = None) -> list[datetime]:
    """When each breakout alert appears: random moments that leave every alert its full time, with never more than
    two up at once. Fewer than `count` if they can't fit."""
    rng = rng or random.Random()
    span = max(0, length_s - alert_s)
    count = min(count, 2 * (span // max(1, alert_s) + 1))
    if count <= 0 or not 0 < alert_s <= length_s:
        return []
    # Alert i has to start `alert` after alert i-2. Drawing from the time left over once those gaps are set aside,
    # then putting the gaps back, always gives a valid layout.
    slack = span - ((count - 1) // 2) * alert_s
    offsets = sorted(rng.randint(0, slack) for _ in range(count))
    return [start + timedelta(seconds=o + (i // 2) * alert_s) for i, o in enumerate(offsets)]


def alert_seconds(settings: Mapping) -> tuple[int, int]:
    """The shortest and longest time an alert stays up."""
    low, high = sorted((settings["raid_alert_low"], settings["raid_alert_high"]))
    return low, high


def heal_roll(settings: Mapping, rng: random.Random) -> int:
    """The percent of full HP one missed alert heals, before the cap."""
    return rng.randint(*sorted((settings["raid_heal_low"], settings["raid_heal_high"])))


def heal_amount(max_hp: int, hp: int, pct: int, healed_pct: int, cap_pct: int) -> tuple[int, int]:
    """(HP back, percent counted against the cap) for one missed alert."""
    pct = max(0, min(pct, cap_pct - healed_pct))
    return min(max_hp - hp, max_hp * pct // 100), pct


# ---- ciphers ------------------------------------------------------------------------------------------------
MORSE = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- .-- -..- -.-- --..").split()))
CIPHERS = {
    "shift": "Letter shift: every letter moved the same number of places along the alphabet.",
    "mirror": "Mirrored alphabet: A became Z, B became Y, and so on.",
    "reverse": "Backwards.",
    "numbers": "Numbers for letters: A is 1, B is 2, up to Z is 26.",
    "morse": "Morse code, with a / between letters.",
    "binary": "Binary: each group of 8 is one capital letter in ASCII (A is 01000001).",
}


def encode(kind: str, word: str, shift: int = 3) -> str:
    """MCP encodes the word itself: one letter wrong and nobody could solve it, and AI models slip on this."""
    if kind == "shift":
        return "".join(chr((ord(c) - 65 + shift) % 26 + 65) for c in word)
    if kind == "mirror":
        return "".join(chr(155 - ord(c)) for c in word)
    if kind == "reverse":
        return word[::-1]
    if kind == "numbers":
        return "-".join(str(ord(c) - 64) for c in word)
    if kind == "morse":
        return " / ".join(MORSE[c] for c in word)
    if kind == "binary":
        return " ".join(f"{ord(c):08b}" for c in word)
    raise ValueError(kind)


def make_cipher(word: str, hint: str, rng: random.Random) -> dict:
    # A palindrome reads the same backwards, which would show the word itself.
    kinds = [k for k in CIPHERS if k != "reverse" or word != word[::-1]]
    kind = rng.choice(kinds)
    return {"word": word, "hint": hint, "kind": kind, "text": encode(kind, word, rng.randint(1, 25))}


def cipher_solved(cipher: Mapping, answer: str) -> bool:
    return normalize(answer) == cipher["word"]


def cipher_text(cipher: Mapping) -> str:
    hint = f"\nHint: {cipher['hint']}" if cipher["hint"] else ""
    return f"```{cipher['text']}```{CIPHERS[cipher['kind']]}{hint}"


def pick_intel(question: trivia.Question, rng: random.Random) -> str:
    """The two choices a solved cipher leaves, as "1,3": the right one and a wrong one, in letter order. Drawn once
    per question, so every Scanner sees the same two."""
    wrong = rng.choice([i for i in range(len(question.choices)) if i != question.answer])
    return ",".join(str(i) for i in sorted((question.answer, wrong)))


def intel_text(question: trivia.Question, intel: str) -> str:
    return " or ".join(f"**{LETTERS[i]}. {question.choices[i]}**" for i in map(int, intel.split(",")))


# ---- charge phrases and Gemini ------------------------------------------------------------------------------
PHRASES = (
    "neon horizon", "light cycle rising", "end of line", "digital frontier", "reroute the power", "signal restored",
    "disc in motion", "hold the sector", "grid online", "charge the core", "electric dawn", "circuit unbroken",
    "voltage climbing", "stand with users", "blue light rising", "patch the breach", "overclock everything",
    "data never sleeps", "static and thunder", "pulse of the grid", "keep the lights on", "infinite loop",
    "copper and glass", "race the current", "midnight reboot", "quantum spark", "solar sailer", "every bit counts",
    "binary sunrise", "power to the grid", "chrome and lightning", "open the gateway", "silent running",
    "wires alive", "through the static", "arc of light", "steady the core", "ride the beam",
    "full spectrum",
)
WORD_MIN, WORD_MAX, PHRASE_MAX, HINT_MAX = 4, 10, 40, 100


def phrase_key(text: str) -> str:
    """A message as the phrase check reads it: capitals, punctuation and extra spaces don't matter."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").casefold()).split())


def extras_prompt(words: int, phrases: int, avoid: Sequence[str]) -> str:
    """The Gemini prompt for cipher words and charge phrases. Nothing about members goes in."""
    skip = f" Don't use any of these words: {', '.join(avoid[:60])}." if avoid else ""
    return (
        f"For a friendly Tron-style Discord game, pick {words} ordinary English words, {WORD_MIN} to {WORD_MAX} "
        "letters, letters only, that most adults know, each with a short hint (under 80 characters) that doesn't "
        f"contain the word.{skip} Also write {phrases} catchy phrases of two or three plain English words, letters "
        "only, about computers, light or energy. Everything must be family friendly, with no names of real people. "
        'Reply with JSON only, like {"words": [{"word": "...", "hint": "..."}], "phrases": ["..."]}.'
    )


def parse_extras(text: Optional[str], lists: Optional[TermLists] = None) -> tuple[list[tuple[str, str]], list[str]]:
    """Gemini's reply as checked ([(WORD, hint)], [phrase]). Anything unusable is dropped, never raised."""
    try:
        data = json.loads((text or "").strip().strip("`").removeprefix("json"))
    except ValueError:
        return [], []
    if not isinstance(data, dict):
        return [], []
    words, phrases = [], []
    raw_words, raw_phrases = data.get("words"), data.get("phrases")
    for item in raw_words if isinstance(raw_words, list) else []:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("word") or "").strip()
        word, hint = normalize(raw), trivia._clean(item.get("hint"))
        if word != raw.upper() or not WORD_MIN <= len(word) <= WORD_MAX or blocked_term(word, lists):
            continue
        if len(hint) > HINT_MAX or not trivia._safe(hint) or word in normalize(hint) or blocked_term(hint, lists):
            hint = ""
        words.append((word, hint))
    for item in raw_phrases if isinstance(raw_phrases, list) else []:
        phrase = phrase_key(str(item))
        if len(phrase) <= PHRASE_MAX and 2 <= len(phrase.split()) <= 3 and re.fullmatch(r"[a-z ]+", phrase) \
                and not blocked_term(phrase, lists):
            phrases.append(phrase)
    return words, phrases


# ---- the end ------------------------------------------------------------------------------------------------
# What each role's share of the bonus pool is measured by (raid_players columns).
SCORE = {"scanner": "scans", "breaker": "damage", "patcher": "restored"}


def useful(p: Mapping) -> int:
    """How many useful things a player did. Wrong answers don't count."""
    return p["answers_right"] + p["scans"] + p["charges"] + p["typed"] + p["blocks"]


def active_teams(players: Iterable[Mapping]) -> dict[str, int]:
    """Players per role who did something, so nobody can join just to even out the numbers."""
    counts = dict.fromkeys(ROLES, 0)
    for p in players:
        if p["role"] and useful(p):
            counts[p["role"]] += 1
    return counts


@dataclass(frozen=True)
class Pay:
    minimum: int             # useful things needed for the base amount
    base: int
    pool: int                # added to the bonus pool for each player who contributed in their role
    synergy: int
    finisher: int
    loss_pct: int


def payouts(players: Sequence[Mapping], pay: Pay, won: bool, in_sync: bool,
            finisher_id: Optional[int] = None) -> dict[int, int]:
    """{user id: Cipher Shards}, before the rank bonus; members with nothing are left out.

    The pool is split by each player's share of their own role's work, with every role getting a part that matches how
    many contributed in it. So no role pays better than another, however many scans or answers a raid needs."""
    scores = {p["user_id"]: p[SCORE[p["role"]]] if p["role"] else 0 for p in players}
    totals, heads = dict.fromkeys(ROLES, 0), dict.fromkeys(ROLES, 0)
    for p in players:
        if scores[p["user_id"]] > 0:
            totals[p["role"]] += scores[p["user_id"]]
            heads[p["role"]] += 1
    out = {}
    for p in players:
        uid, amount = p["user_id"], 0.0
        if useful(p) >= max(1, pay.minimum):
            amount += pay.base
        if scores[uid] > 0:
            amount += pay.pool * heads[p["role"]] * scores[uid] / totals[p["role"]]
        if in_sync and p["role"] and useful(p):
            amount += pay.synergy
        if not won:
            amount = amount * pay.loss_pct / 100
        elif uid == finisher_id:
            amount += pay.finisher
        if int(amount + 0.5) > 0:
            out[uid] = int(amount + 0.5)
    return out


def leader(players: Iterable[Mapping], key: str) -> Optional[tuple[int, int]]:
    """(user id, amount) of whoever has the most of `key`, or None when nobody has any."""
    best = max(players, key=lambda p: (p[key], -p["user_id"]), default=None)
    return (best["user_id"], best[key]) if best is not None and best[key] else None


# ---- text ---------------------------------------------------------------------------------------------------
def percent(part: int, whole: int) -> int:
    """Rounded up, so a boss with any HP left never reads 0%."""
    return min(100, -(-part * 100 // whole)) if whole > 0 else 0


def bar(pct: int) -> str:
    full = min(BAR_CELLS, -(-pct * BAR_CELLS // 100))
    return "█" * full + "░" * (BAR_CELLS - full)


def length_text(minutes: int) -> str:
    """90 -> "1.5 hours", 480 -> "8 hours", 45 -> "45 minutes"."""
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = f"{minutes / 60:.2f}".rstrip("0").rstrip(".")
    return f"{hours} hour{'s' if hours != '1' else ''}"


def minutes_text(minutes: float) -> str:
    whole = max(1, round(minutes))
    return f"{whole} minute{'s' if whole != 1 else ''}"


def seconds_text(low: int, high: int) -> str:
    if high % 60 == 0 and low == high:
        return minutes_text(high / 60)
    return f"{high} seconds" if low == high else f"{low} to {high} seconds"


def teams_text(counts: Mapping[str, int]) -> str:
    return "\n".join(f"{ROLE_EMOJI[r]} {ROLE_NAMES[r]}s: **{counts.get(r, 0)}**" for r in ROLES)


def rewards_text(pay: Pay) -> str:
    """What a win pays, for the sign-up post."""
    parts = []
    if pay.base:
        parts.append(f"**{pay.base}** Cipher Shards for everyone who does at least {max(1, pay.minimum)} useful "
                     f"thing{'s' if max(1, pay.minimum) != 1 else ''}")
    if pay.pool:
        parts.append("a share of a bonus pool for what you do in your role")
    if pay.synergy:
        parts.append(f"**{pay.synergy}** more each if the teams end close to equal")
    if pay.finisher:
        parts.append(f"**{pay.finisher}** for the finishing blow")
    if not parts:
        return ""
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return text[0].upper() + text[1:]


def share_text(pct: int) -> str:
    return "Half the Cipher Shards were" if pct == 50 else f"{pct}% of the Cipher Shards were"
