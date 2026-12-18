"""Slash commands that admins can turn off (Settings > Commands). No Discord calls.

Thunder (2026-12-18): every slash command is listed with what it does and an on/off switch. A command that is off
is taken out of Discord's / menu for the server, not just refused. MCP registers its commands per server (guild
commands) so each server can have its own list: `filter_payload` drops the commands that are off from the payload
the bot sends to Discord, and `invoked_name` lets the bot refuse one that an out-of-date Discord app still shows.

Commands are named by their full path without the slash, e.g. "status" or "mcp rank set". Admin commands are the
ones Discord shows only to Administrators (the /mcp group); everything else is an Everyone command.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

ADMIN, EVERYONE = "admin", "everyone"
VIEWS = ((EVERYONE, "Everyone"), (ADMIN, "Admin"))

# Discord's option types for a subcommand and a subcommand group.
_SUB, _SUBGROUP = 1, 2


@dataclass(frozen=True)
class SlashCommand:
    name: str           # "mcp rank set"
    description: str
    audience: str       # ADMIN or EVERYONE
    section: str        # the group it sits in for the page: "" for top-level commands, else e.g. "mcp rank"
    section_description: str = ""

    @property
    def slash(self) -> str:
        return "/" + self.name


def _is_admin(command) -> bool:
    perms = getattr(command, "default_permissions", None)
    return bool(perms is not None and getattr(perms, "administrator", False))


def catalog(commands: Iterable[Any]) -> list[SlashCommand]:
    """Every runnable slash command (groups are walked down to their commands), sorted by section then name.
    `commands` are the tree's top-level discord.py app commands; anything with `commands` is a group. Context
    menus (right-click commands) are skipped."""
    out: list[SlashCommand] = []

    def walk(command, audience: str, section: str, section_description: str) -> None:
        children = getattr(command, "commands", None)
        if children is not None:        # a group: its commands sit in a section named after it
            for child in children:
                walk(child, audience, command.qualified_name, command.description or "")
            return
        out.append(SlashCommand(command.qualified_name, command.description or "", audience, section,
                                section_description))

    for top in commands:
        if _context_menu(top):
            continue
        walk(top, ADMIN if _is_admin(top) else EVERYONE, "", "")
    return sorted(out, key=lambda c: (c.section, c.name))


def _context_menu(command) -> bool:
    kind = getattr(command, "type", None)
    return getattr(kind, "value", kind) in (2, 3)


def sections(commands: Iterable[SlashCommand]) -> list[tuple[str, str, list[SlashCommand]]]:
    """(section, its description, commands) in order, for a page that shows one table per group."""
    grouped: dict[str, tuple[str, list[SlashCommand]]] = {}
    for c in commands:
        grouped.setdefault(c.section, (c.section_description, []))[1].append(c)
    return [(name, desc, cmds) for name, (desc, cmds) in grouped.items()]


def filter_payload(payload: list[dict], disabled: Iterable[str]) -> list[dict]:
    """The command payload Discord gets, without the commands that are off. A group left with no subcommands is
    dropped too, since Discord won't take an empty group. Non slash commands (context menus) pass through."""
    off = set(disabled)

    def prune(options: list[dict], parent: str) -> list[dict]:
        kept = []
        for opt in options:
            kind = opt.get("type")
            if kind not in (_SUB, _SUBGROUP):
                kept.append(opt)
                continue
            name = f"{parent} {opt['name']}"
            if kind == _SUB:
                if name not in off:
                    kept.append(opt)
                continue
            children = prune(opt.get("options", []), name)
            if any(c.get("type") == _SUB for c in children):
                kept.append({**opt, "options": children})
        return kept

    out = []
    for cmd in payload:
        if cmd.get("type", 1) != 1:
            out.append(cmd)
            continue
        name = cmd["name"]
        options = cmd.get("options", [])
        if not any(o.get("type") in (_SUB, _SUBGROUP) for o in options):     # a plain command
            if name not in off:
                out.append(cmd)
            continue
        children = prune(options, name)
        if any(c.get("type") in (_SUB, _SUBGROUP) for c in children):
            out.append({**cmd, "options": children})
    return out


def invoked_name(data: Optional[dict]) -> str:
    """The full name ("mcp rank set") of the slash command in an interaction's data, or "" if it isn't one."""
    if not data or data.get("type", 1) != 1 or not data.get("name"):
        return ""
    parts = [data["name"]]
    options = data.get("options") or []
    while True:
        sub = next((o for o in options if o.get("type") in (_SUB, _SUBGROUP)), None)
        if sub is None:
            return " ".join(parts)
        parts.append(sub["name"])
        options = sub.get("options") or []


def changes(names: Iterable[str], turned_on: Iterable[str], disabled_before: Iterable[str]) -> tuple[list[str], list[str]]:
    """(turned off, turned on) for a save of the commands in `names`, where `turned_on` are the switches that
    were on in the form."""
    on, before = set(turned_on), set(disabled_before)
    names = sorted(set(names))
    off_now = [n for n in names if n not in on and n not in before]
    on_now = [n for n in names if n in on and n in before]
    return off_now, on_now
