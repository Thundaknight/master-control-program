"""Audit log tags and how long each kind of entry is kept. No Discord calls.

Every entry gets one tag from its action text when it's written (`tag_for`). The tag decides how long the entry
is kept (90 days for general changes, 180 for admin ones). Entries are pruned once a day.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

# tag: (label, days kept, what it covers). Order is the order of the filter chips on the Logs page.
TAGS: dict[str, tuple[str, int, str]] = {
    "security": ("Security", 180, "Web log ins (and refused ones), the MCP admin role, the audit channel, the "
                                  "General settings and deleted member data"),
    "ranks": ("Ranks", 180, "Rank changes, rank setup, upkeep holds and settings, syncs and promotion posts"),
    "energy": ("Energy", 180, "Energy and Cipher Shard adjustments, Energy weights and Energy exclusions"),
    "settings": ("Settings", 90, "Game, Telemetry, Welcome, Bot status and Rewards settings, post texts, word "
                                 "lists, the name filter and slash commands turned on or off"),
    "games": ("Games", 90, "Rounds and spawns started or reopened by hand, raids scheduled, started or ended, and Disc Check barcode library scans"),
    "rewards": ("Rewards", 90, "Renames (and name change requests), mutes, shields, gifts, bought hints, custom reward "
                               "requests and the shop post"),
    "events": ("Events", 90, "Events created, changed or deleted, event dates and event settings"),
    "other": ("Other", 90, "Anything not covered above"),
}
# Gemini token counts (Audit > AI Usage) are tiny rows; a year keeps "All time" meaningful.
AI_USAGE_DAYS = 365

# First match wins, so the specific rules come before the broad ones.
_RULES: tuple[tuple[str, str], ...] = (
    (r"^web log ?in|^member data deleted", "security"),
    (r"^(mcp )?admin role|^audit channel|^settings changed: settings$", "security"),
    (r"^settings changed: (ranks|upkeep)$", "ranks"),
    (r"^settings changed: activity$", "energy"),
    (r"energy|cipher shards", "energy"),
    (r"^rank|^upkeep|^sync|^promotion|demotion", "ranks"),
    (r"^event", "events"),
    (r"started by hand|reopened by hand|spawned by hand|opened by hand|^raid |^barcode library", "games"),
    (r"^custom reward", "rewards"),
    (r"reward$|^rename (prices|immune role|ai check)$|^settings changed: reward", "settings"),
    (r"^rename|^name change|^(un)?mute|^shield$|^gift$|hint bought|shop posted|bought", "rewards"),
    (r"^slash commands", "settings"),
    (r"^settings changed|^post text|^telemetry|^welcome|^sector watch|^status|^name filter|channel|word (added|removed)"
     r"|gemini|thresholds|^(excluded from|included in)", "settings"),
)


def tag_for(action: str) -> str:
    text = (action or "").strip().lower()
    for pattern, tag in _RULES:
        if re.search(pattern, text):
            return tag
    return "other"


def label(tag: str) -> str:
    return TAGS.get(tag, TAGS["other"])[0]


def keep_days(tag: str) -> int:
    return TAGS.get(tag, TAGS["other"])[1]


def cutoffs(now: Optional[datetime] = None) -> dict[int, str]:
    """{days kept: UTC ISO time before which entries with that retention are deleted}."""
    now = now or datetime.now(timezone.utc)
    return {days: (now - timedelta(days=days)).isoformat(timespec="seconds")
            for days in sorted({d for _, d, _ in TAGS.values()})}


def tags_with(days: int) -> list[str]:
    return [t for t, (_, d, _) in TAGS.items() if d == days]
