"""The operator's own servers (HOME_SERVER_IDS). No Discord calls.

Gemini runs on one key and the AI Usage and Barcodes pages show the whole bot, so only these servers get them. With
nothing listed no server does: forgetting the setting must not hand the key to every server the bot joins.
"""
from __future__ import annotations

import logging
import os
import re

log = logging.getLogger("mcp")

ENV_NAME = "HOME_SERVER_IDS"
PAGES = frozenset({"audit_ai", "audit_barcodes"})        # admin pages about the whole bot
# Settings that do nothing without Gemini. "Real words only" isn't one: it still refuses AAAAA without it.
AI_SETTINGS = frozenset({"rankup_ai", "report_ai", "decrypt_ai", "status_ai", "rename_ai_check"})
NO_AI = "Gemini isn't available on this server, so MCP uses its built-in lists and checks."


def server_ids() -> frozenset[int]:
    parts = re.split(r"[\s,]+", os.environ.get(ENV_NAME, "").strip())
    return frozenset(int(p) for p in parts if p.isascii() and p.isdigit())


def is_home(server_id: int) -> bool:
    return server_id in server_ids()


def warn_if_unset() -> None:
    """Say so at startup, or an update would turn Gemini off with no hint why."""
    if not server_ids() and os.environ.get("GEMINI_API_KEY", "").strip():
        log.warning("%s has no server ids, so no server can use Gemini or see AI Usage and Barcodes", ENV_NAME)
