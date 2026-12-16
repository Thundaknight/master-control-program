"""Grid Trivia: the pure rules of the daily trivia set (no Discord calls).

On the weekdays picked on the admin page, a set of multiple-choice questions (5 by default) posts at the trivia hour
(3 PM Pacific by default). Gemini writes a fresh set for each round; if it can't, the built-in list in
data/trivia.txt fills in. Gemini gets only the categories and the questions to avoid, never anything about members.

Members press "Start trivia" and answer privately, one question at a time, each against a timer (20 seconds by
default; 0 turns the timer off). Nobody learns what they got right until the round closes at midnight Pacific. Then
the results post: every player's score, the answers, and the Cipher Shards paid (2 per right answer by default,
plus a 5-Cipher bonus for a perfect score).
"""
from __future__ import annotations

import json
import random
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from importlib import resources
from typing import Iterable, Optional

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_FULL = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LETTERS = "ABCD"
CHOICES = 4
MAX_QUESTIONS = 10
GRACE_SECONDS = 2            # Discord's round trip: an answer this late after the timer still counts
QUESTION_MAX = 240
CHOICE_MAX = 70              # a button label is at most 80 characters, with "A · " in front
REPEAT_ROUNDS = 60           # questions from the last 60 rounds are never asked again
CATEGORIES = ("science", "space", "history", "geography", "animals and nature", "video games", "movies", "music",
              "computers and the internet", "food", "sport", "language and words", "inventions", "the human body",
              "mythology", "art", "board games and puzzles", "oceans", "weather", "famous landmarks")


@dataclass
class Question:
    text: str
    choices: list[str]
    answer: int                  # index into choices

    def to_dict(self) -> dict:
        return {"q": self.text, "choices": self.choices, "answer": self.answer}

    @classmethod
    def from_dict(cls, d: dict) -> "Question":
        return cls(d["q"], list(d["choices"]), int(d["answer"]))


# ---- days -----------------------------------------------------------------------------------------------
def parse_days(text: Optional[str]) -> set[int]:
    """The stored "0,2,4" (Monday is 0) as a set of weekday numbers. Junk is ignored."""
    out = set()
    for part in (text or "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) < 7:
            out.add(int(part))
    return out


def days_text(days: Iterable[int]) -> str:
    """{0, 2, 4} -> "Mon, Wed, Fri". Every day -> "Every day"; none -> "No days"."""
    days = sorted(set(days))
    if len(days) == 7:
        return "Every day"
    if days == [0, 1, 2, 3, 4]:
        return "Weekdays"
    if days == [5, 6]:
        return "Weekends"
    if not days:
        return "No days"
    return ", ".join(DAY_NAMES[d] for d in days)


def store_days(days: Iterable[int]) -> str:
    return ",".join(str(d) for d in sorted(set(days)))


def is_trivia_day(day: date, days: set[int]) -> bool:
    return day.weekday() in days


def start_at(day: date, hour: int, zone: tzinfo) -> datetime:
    return datetime.combine(day, time(hour), tzinfo=zone)


def close_at(day: date, zone: tzinfo) -> datetime:
    """Rounds close at the end of their local day: midnight."""
    return datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone)


def next_trivia_day(after: date, days: set[int]) -> Optional[date]:
    """The first trivia day after `after`, or None with no days picked."""
    for i in range(1, 8):
        d = after + timedelta(days=i)
        if d.weekday() in days:
            return d
    return None


# ---- questions ----------------------------------------------------------------------------------------
def _clean(text) -> str:
    text = unicodedata.normalize("NFKC", str(text or ""))
    return " ".join(text.replace("*", "").replace("`", "").replace("|", "/").split())


def key(text: str) -> str:
    """A question reduced to letters and digits, for spotting repeats."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _safe(text: str) -> bool:
    low = text.lower()
    return not ("<" in text or "@" in text or "http" in low or "www." in low or "discord.gg" in low)


def make_question(text, correct, wrong: list, rng: random.Random) -> Optional[Question]:
    """A checked question with its choices shuffled, or None if anything about it looks wrong."""
    text, correct = _clean(text), _clean(correct)
    wrong = [_clean(w) for w in (wrong or [])][:CHOICES - 1]
    choices = [correct] + wrong
    if not (8 <= len(text) <= QUESTION_MAX) or len(wrong) != CHOICES - 1:
        return None
    if any(not c or len(c) > CHOICE_MAX for c in choices) or len({c.lower() for c in choices}) != CHOICES:
        return None
    if not all(_safe(t) for t in [text, *choices]):
        return None
    order = list(range(CHOICES))
    rng.shuffle(order)
    return Question(text, [choices[i] for i in order], order.index(0))


def prompt(count: int, categories: list[str], avoid: list[str]) -> str:
    """The Gemini prompt for one round. Nothing about members goes in."""
    avoid_text = ""
    if avoid:
        avoid_text = " Do not ask any of these again: " + " | ".join(avoid[:40]) + "."
    return (
        f"Write {count} multiple-choice trivia questions for a friendly Discord game night. One question from each of "
        f"these categories, in this order: {', '.join(categories)}. Medium difficulty: most adults could get about "
        "half right. Every question must be family friendly, have exactly one correct answer that is a well "
        "established fact that won't change (no opinions, no current events or records, no trick questions), and three wrong answers that are "
        "plausible but clearly wrong. Keep each question under 200 characters and each answer under 60 characters. "
        "Never mention or use real people's private information." + avoid_text +
        ' Reply with JSON only: a list of objects like {"question": "...", "correct": "...", '
        '"wrong": ["...", "...", "..."]}.'
    )


def parse_ai(text: Optional[str], rng: random.Random) -> list[Question]:
    """Gemini's JSON reply as checked questions. Anything malformed is dropped, never raised."""
    if not text:
        return []
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("["):] if "[" in text else text
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [])
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("wrong"), list):
            continue
        q = make_question(item.get("question"), item.get("correct"), item["wrong"], rng)
        if q is not None:
            out.append(q)
    return out


def load_builtin(rng: Optional[random.Random] = None) -> list[Question]:
    """The fallback list: question|correct|wrong|wrong|wrong lines in data/trivia.txt."""
    rng = rng or random.Random()
    text = resources.files("mcpbot").joinpath("data/trivia.txt").read_text(encoding="utf-8")
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 5:
            q = make_question(parts[0], parts[1], parts[2:], rng)
            if q is not None:
                out.append(q)
    return out


def pick_categories(count: int, rng: random.Random) -> list[str]:
    return rng.sample(CATEGORIES, min(count, len(CATEGORIES)))


def choose(ai: list[Question], builtin: list[Question], recent: set[str], count: int,
           rng: random.Random) -> tuple[list[Question], str]:
    """`count` questions: Gemini's first, topped up from the built-in list, skipping repeats.
    Returns them and the source ("gemini", "builtin" or "mixed")."""
    picked, seen = [], set(recent)
    for q in ai:
        if len(picked) < count and key(q.text) not in seen:
            picked.append(q)
            seen.add(key(q.text))
    from_ai = len(picked)
    pool = [q for q in builtin if key(q.text) not in seen]
    if len(pool) < count - len(picked):                  # every built-in question was used lately: allow repeats
        pool = [q for q in builtin if key(q.text) not in {key(p.text) for p in picked}]
    rng.shuffle(pool)
    picked += pool[:count - len(picked)]
    source = "gemini" if from_ai == len(picked) else ("builtin" if from_ai == 0 else "mixed")
    return picked, source


def dump(questions: list[Question]) -> str:
    return json.dumps([q.to_dict() for q in questions], ensure_ascii=False)


def load(text: str) -> list[Question]:
    return [Question.from_dict(d) for d in json.loads(text)]


# ---- answering and scoring ------------------------------------------------------------------------------
def timed_out(shown_at: datetime, answered_at: datetime, seconds: int) -> bool:
    return seconds > 0 and (answered_at - shown_at).total_seconds() > seconds + GRACE_SECONDS


def payout(correct: int, total: int, reward: int, perfect_bonus: int) -> int:
    """Cipher Shards for a score: `reward` per right answer, plus the bonus when every answer is right."""
    return correct * reward + (perfect_bonus if total > 0 and correct == total else 0)


def score_line(correct: int, total: int) -> str:
    return f"{correct}/{total}"


def timer_text(seconds: int) -> str:
    return (f"You have **{seconds} seconds** for each question, so no searching!" if seconds else
            "There's no timer, but no searching!")


def how_to_play(count: int, seconds: int, reward: int, perfect_bonus: int, closes: datetime) -> str:
    timer = timer_text(seconds)
    return (
        "1. Press **Start trivia** below.\n"
        f"2. Answer {count} multiple-choice questions, one at a time. {timer}\n"
        "3. Once you answer, you can't change it, and you only get one try per run.\n"
        f"4. Results post when trivia closes <t:{int(closes.timestamp())}:R>\n\n"
        f"**Rewards:** {reward} Cipher Shards for each right answer, and {perfect_bonus} more for a perfect score."
    )


def question_text(q: Question, n: int, total: int, deadline: Optional[datetime]) -> str:
    lines = [f"**{q.text}**", ""]
    lines += [f"**{LETTERS[i]}.** {c}" for i, c in enumerate(q.choices)]
    if deadline is not None:
        lines += ["", f"⏱️ Time's up <t:{int(deadline.timestamp())}:R>."]
    return "\n".join(lines)


def answer_key(questions: list[Question]) -> str:
    return "\n".join(f"**{i + 1}.** {q.text}\n→ {LETTERS[q.answer]}. {q.choices[q.answer]}"
                     for i, q in enumerate(questions))


def results_lines(results: list[tuple[int, int, int]], total: int, limit: int = 30) -> list[str]:
    """(user_id, correct, shards) rows, best first, as "🥇 <@id> 5/5 · 15 Ciphers" lines."""
    rows = sorted(results, key=lambda r: (-r[1], r[0]))
    out = []
    for user_id, correct, shards in rows[:limit]:
        badge = "🌟" if correct == total else ("✅" if correct else "▫️")
        out.append(f"{badge} <@{user_id}> **{score_line(correct, total)}** · {shards} Cipher Shards")
    if len(rows) > limit:
        out.append(f"…and {len(rows) - limit} more.")
    return out
