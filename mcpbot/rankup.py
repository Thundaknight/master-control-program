"""The rank upgrade post: the line MCP posts when a member climbs a rank. Pure rules only (no Discord calls).

Thunder (2026-12-18) found "Program upgrade complete: @x is now a **Rank**." too repetitive. Gemini now writes a
fresh, excited line for each upgrade when **Gemini rank-up lines** is on; when it's off, not set up or its answer
isn't usable, a line is picked from the built-in list below.

Gemini never sees who ranked up. It gets the rank's name and number, the old rank's name, how many ranks there are
and the lines it wrote lately (to avoid them), and writes a template with {member} and {rank} placeholders. MCP
fills those in, so the mention and the rank name are always right and Gemini can't ping anyone.
"""
from __future__ import annotations

import json
import random
import re
from collections import deque
from typing import Iterable, Optional, Sequence

MAX_LEN = 220            # a template, before {member} and {rank} are filled in
RECENT = 8               # lines remembered per server, so Gemini (and the fallback) doesn't repeat itself

# Built-in lines: used when Gemini is off or can't answer. Each has {member} and {rank} exactly once.
BUILTIN: tuple[str, ...] = (
    "⬆️ Program upgrade complete: {member} is now a {rank}.",
    "⚡ Power surge detected! {member} just overclocked into {rank}!",
    "🏍️ Light cycle engaged: {member} rides into {rank}. Clear the Grid!",
    "🔓 Access granted. {member} has unlocked {rank}. The Grid salutes you!",
    "💠 New code compiled: {member} is running as {rank} now. No bugs detected!",
    "🌩️ The Storm grows stronger. {member} has risen to {rank}!",
    "📡 Signal boosted! {member} now broadcasts at {rank} power.",
    "🎮 Level cleared! {member} has been promoted to {rank}. Keep that Energy flowing!",
    "🛰️ Grid update installed: {member} is now officially {rank}. Greetings, program!",
    "🔥 Circuits are glowing! {member} has climbed to {rank}.",
)

_PLACEHOLDER = re.compile(r"\{(\w*)\}")
_URL = re.compile(r"https?://|www\.|discord\.gg", re.I)


def prompt_for(rank_number: int, rank_name: str, from_name: str, top_rank: int,
               avoid: Sequence[str] = (), server: str = "") -> str:
    """The Gemini prompt for one upgrade. No member names: only {member}, which MCP fills in."""
    where = f" called {server}" if server else ""
    height = rank_number / max(top_rank, 1)
    hype = ("a fresh start, warm and welcoming" if height <= 0.3 else
            "a solid climb, excited" if height <= 0.7 else
            "an elite rank, epic and over the top")
    lines = [
        f"You are the Master Control Program, the playful AI that runs the Grid on a Discord gaming server{where} "
        "with a Tron theme (programs, light cycles, Energy, circuits, derezzing, the Grid).",
        f"A member just ranked up from {from_name} to {rank_name}, rank {rank_number} of {top_rank} ({hype}).",
        "Write ONE short, fun and exciting announcement for the chat, at most 160 characters, starting with one "
        "fitting emoji. Write {member} where the member goes and {rank} where the new rank's name goes, each "
        "exactly once. Don't write the rank's name yourself. No other names, no @, no links, no hashtags, "
        "nothing rude. Plain text, one line.",
    ]
    if avoid:
        lines.append("Don't reuse these recent lines or their jokes: " + " | ".join(avoid))
    lines.append('Reply with JSON: {"line": "..."}')
    return "\n".join(lines)


def clean(template: Optional[str]) -> Optional[str]:
    """A template that's safe to post, or None: one line, {member} and {rank} exactly once each, no other
    placeholders, no mentions or links, not too long."""
    if not isinstance(template, str):
        return None
    line = re.sub(r"\s+", " ", template).strip().strip('"').strip()
    line = line.replace("**{rank}**", "{rank}")
    if not line or len(line) > MAX_LEN:
        return None
    names = _PLACEHOLDER.findall(line)
    if sorted(names) != ["member", "rank"]:
        return None
    if "@" in line or "<" in line or _URL.search(line) or "{" in _PLACEHOLDER.sub("", line) \
            or "}" in _PLACEHOLDER.sub("", line):
        return None
    return line


def parse_reply(text: Optional[str]) -> Optional[str]:
    """The template from Gemini's JSON reply, or None if it's unusable."""
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return clean(data.get("line")) if isinstance(data, dict) else None


def render(template: str, mention: str, rank_name: str) -> str:
    """Fill in a template. The rank name is bold, like before."""
    rank = "**" + rank_name.replace("*", "") + "**"
    return template.replace("{member}", mention, 1).replace("{rank}", rank, 1)


def pick_fallback(avoid: Iterable[str] = (), rng: Optional[random.Random] = None) -> str:
    """A built-in line, not one used lately if there's a choice."""
    seen = set(avoid)
    choices = [line for line in BUILTIN if line not in seen] or list(BUILTIN)
    return (rng or random).choice(choices)


class Recent:
    """The last few lines posted, per server (in memory; a restart just forgets them)."""

    def __init__(self, size: int = RECENT):
        self.size = size
        self._by_server: dict[int, deque[str]] = {}

    def get(self, server_id: int) -> list[str]:
        return list(self._by_server.get(server_id, ()))

    def add(self, server_id: int, line: str) -> None:
        self._by_server.setdefault(server_id, deque(maxlen=self.size)).append(line)
