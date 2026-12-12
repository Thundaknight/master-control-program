"""The rename filter: is a nickname safe for work? Pure rules, no Discord calls.

A name is checked in three steps:
1. Shape: 2 to 32 characters, no mentions, links, invite codes, invisible characters or "zalgo" stacks.
2. Words: the name is folded to plain letters (accents dropped, lookalike letters from other alphabets mapped
   to Latin, leetspeak such as 4 → a and 0 → o undone, stretched letters allowed for) and checked against the
   LDNOOBW English list (data/blocklist_en.txt), MCP's extra list and terms admins add. Terms of 5 or more
   letters match anywhere, even with the spaces or dots squeezed out ("f.u.c.k" or "bigfuck"); shorter terms
   only match as whole words (or the whole name squeezed), so "Scunthorpe" or "classic" are fine. Admins can allow a word that trips it.
3. Impersonation: the name may not match MCP, the server owner, an administrator or another member.

The person renaming only ever hears "that name can't be used", never which rule or word it hit.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from typing import Iterable, Optional

MIN_LEN, MAX_LEN = 2, 32
LONG_TERM = 5          # terms at least this long (squashed) match inside words

# Lookalike letters from Cyrillic and Greek, and some symbols, folded to Latin.
CONFUSABLES = str.maketrans({
    "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c", "т": "t",
    "у": "y", "х": "x", "ѕ": "s", "і": "i", "ї": "i", "ј": "j", "ԁ": "d", "ɡ": "g", "һ": "h", "ӏ": "l", "ո": "n",
    "α": "a", "β": "b", "ε": "e", "η": "n", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "u",
    "χ": "x", "ω": "w", "ℓ": "l", "ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "đ": "d", "ł": "l", "ı": "i",
})
# Leetspeak. "1" and "|" are ambiguous (i or l), so names are also checked with the other reading.
LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "9": "g", "6": "g",
                      "@": "a", "$": "s", "!": "i", "|": "i", "+": "t", "€": "e", "£": "l", "¢": "c"})
LEET_ALT = str.maketrans({"1": "l", "|": "l", "!": "l"})

MENTION = re.compile(r"<[@#&!:a-z]|@(everyone|here)\b|@", re.I)
LINK = re.compile(r"https?://|www\.|discord\.(gg|com/invite)|\.(com|net|org|gg|io|xyz|ru)\b", re.I)
INVISIBLE_CATEGORIES = {"Cc", "Cf", "Co", "Cn", "Zl", "Zp"}
MAX_MARKS = 2          # combining marks in a row before it counts as zalgo


@dataclass
class Verdict:
    ok: bool
    reason: str = ""                  # for the audit log only, never shown to the renamer
    term: Optional[str] = None


@dataclass
class TermLists:
    block: set[str] = field(default_factory=set)
    allow: set[str] = field(default_factory=set)


def _read(name: str) -> list[str]:
    text = resources.files("mcpbot").joinpath(f"data/{name}").read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]


@lru_cache(maxsize=1)
def builtin_terms() -> frozenset[str]:
    return frozenset(_read("blocklist_en.txt") + _read("blocklist_extra.txt"))


@lru_cache(maxsize=1)
def builtin_allow() -> frozenset[str]:
    return frozenset(_read("allowlist_en.txt"))


def collapse(text: str) -> str:
    """Runs of the same letter become one: "Biiill" → "Bil". Used to compare names for impersonation."""
    return re.sub(r"(.)\1+", r"\1", text)


def fold(text: str, alt: bool = False) -> str:
    """Lower-case Latin letters and spaces only, after undoing accents, lookalikes and leetspeak."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold().translate(CONFUSABLES)
    if alt:
        text = text.translate(LEET_ALT)
    text = text.translate(LEET)
    text = "".join(ch if "a" <= ch <= "z" else " " for ch in text)
    return " ".join(text.split())


@lru_cache(maxsize=4096)
def term_pattern(term: str) -> Optional[tuple[re.Pattern, bool]]:
    """(regex, long) for a term. Each letter may repeat ("fuuuck"), but a double letter in the term must be at
    least double in the name, so "boob" never matches "Bob". Long terms match anywhere in the squashed name;
    short ones only as whole words."""
    words = fold(term)
    squashed = words.replace(" ", "")
    if not squashed:
        return None
    if len(squashed) >= LONG_TERM:
        return re.compile("".join(f"{c}+" for c in squashed)), True
    body = " ".join("".join(f"{c}+" for c in w) for w in words.split())
    return re.compile(f"(?<![a-z]){body}(?![a-z])"), False


def shape_problem(name: str) -> Optional[str]:
    stripped = name.strip()
    if not MIN_LEN <= len(stripped) <= MAX_LEN:
        return f"length must be {MIN_LEN} to {MAX_LEN}"
    if MENTION.search(stripped):
        return "mention"
    if LINK.search(stripped):
        return "link"
    marks = 0
    for ch in stripped:
        cat = unicodedata.category(ch)
        if cat in INVISIBLE_CATEGORIES:
            return "invisible character"
        if cat.startswith("M"):
            marks += 1
            if marks > MAX_MARKS:
                return "zalgo"
        else:
            marks = 0
    if not any(ch.isalnum() for ch in stripped):
        return "no letters"
    return None


def _forms(name: str, allow: Iterable[str]) -> list[tuple[str, str]]:
    """(words, squashed) for each reading of the name, with allowed words taken out."""
    allowed = {fold(a) for a in allow if fold(a)}
    out = []
    for alt in (False, True):
        words = " ".join(w for w in fold(name, alt).split() if w not in allowed)   # whole words only
        out.append((words, words.replace(" ", "")))
    return out


def blocked_term(name: str, lists: Optional[TermLists] = None) -> Optional[str]:
    """The block term a name contains, or None."""
    lists = lists or TermLists()
    terms = set(builtin_terms()) | lists.block
    forms = _forms(name, set(builtin_allow()) | lists.allow)
    raw = name.casefold()
    for term in sorted(terms):
        if not any(ch.isalpha() for ch in term):          # emoji and symbols: plain substring
            if term in raw:
                return term
            continue
        compiled = term_pattern(term)
        if compiled is None:
            continue
        pattern, long = compiled
        for words, squashed in forms:
            if long and pattern.search(squashed):
                return term
            if not long and (pattern.search(words) or pattern.fullmatch(squashed)):
                return term
    return None


def identity(text: str) -> str:
    return collapse(fold(text)).replace(" ", "")


def impersonates(name: str, protected: Iterable[str]) -> Optional[str]:
    """The protected name this nickname copies, or None. `protected` holds names of MCP, the owner, admins and
    members (display names and usernames)."""
    mine = identity(name)
    if not mine:
        return None
    for other in protected:
        if other and identity(other) == mine:
            return other
    return None


MCP_NAMES = ("Master Control Program", "MCP", "Master Control", "MasterControlProgram")


def check(name: str, lists: Optional[TermLists] = None, protected: Iterable[str] = ()) -> Verdict:
    problem = shape_problem(name)
    if problem:
        return Verdict(False, problem)
    term = blocked_term(name, lists)
    if term:
        return Verdict(False, "blocked term", term)
    copied = impersonates(name, (*MCP_NAMES, *protected))
    if copied:
        return Verdict(False, "impersonation", copied)
    return Verdict(True)


def ai_prompt(name: str) -> str:
    return (
        "You moderate nicknames on a friendly gaming Discord server. Reply with JSON {\"ok\": true} if the "
        "nickname below is safe for work and not hateful, sexual, harassing or a slur in any language "
        "(including disguised spellings), otherwise {\"ok\": false}. Nickname: " + name.replace("\n", " ")[:40]
    )
