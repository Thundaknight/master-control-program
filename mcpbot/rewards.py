"""Rules for the Rewards shop: which rewards are on sale, what the shop post says, and when a mute is allowed.

No Discord calls here; cogs/rewards.py does the Discord work. Every price and time is an admin setting.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

SHOP_COLOUR = 0x00F0FF

# Custom rewards (Thunder, 2026-12-18): admins make their own on Settings > Rewards > Custom. MCP can't carry them
# out, so buying one sends a request to the admins. Discord allows 25 buttons and 25 embed fields on a post; the
# built in rewards use up to 7 buttons, so up to 15 custom ones can be on sale at once.
CUSTOM_KEY = "custom:"        # + the reward's id; the button's custom_id is mcp:shop:custom:<id>
CUSTOM_EMOJI = "🎟️"
MAX_CUSTOM_ON_SALE = 15
LABEL_MAX = 40                # button text
DESCRIPTION_MAX = 300         # the reward's line in the shop post
NOTE_MAX = 200                # what the buyer can tell the admins
COST_MAX = 10000

# Fields a custom reward asks for when it's redeemed (Thunder, 2026-12-18). A Discord pop-up holds 5 questions.
FIELD_KINDS = {"text": "Text", "image": "Image upload", "file": "Media upload (image, sound or video)"}
MAX_FIELDS = 5
FIELD_NAME_MAX = 45           # Discord's limit for a question's name
FIELD_REQUEST_MAX = 100       # and for the line under it
ANSWER_MAX = 1000             # a text answer


@dataclass(frozen=True)
class Reward:
    key: str          # also the end of the button's custom_id
    emoji: str
    label: str        # button text
    title: str        # line in the shop post
    blurb: str
    cost: Optional[int] = None


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def ciphers(n: int) -> str:
    return f"{n} Cipher{'' if n == 1 else 's'}"


def hours_text(hours: int) -> str:
    return f"{hours} hour{'' if hours == 1 else 's'}"


# Rank limits (Thunder, 2026-12-18): a reward can be limited to some ranks. Stored as "2,3,5"; empty = every rank.
RANK_LIMITED = {"rename": "rename_ranks", "mute": "mute_ranks", "shield": "shield_ranks", "hint": "hint_ranks",
                "gift": "gift_ranks"}


def parse_ranks(text) -> set[int]:
    return {int(p) for p in str(text or "").replace(" ", "").split(",") if p.isdigit() and int(p) > 0}


def store_ranks(ranks) -> str:
    return ",".join(str(n) for n in sorted(set(ranks)))


def rank_list(ranks, rank_roles: Optional[dict] = None) -> str:
    """Ranks as people read them: role mentions where the rank has a role (an embed shows the live role name
    and doesn't ping), else "Rank 3". Joined with commas and "or"."""
    rank_roles = rank_roles or {}
    names = [f"<@&{rank_roles[n]}>" if rank_roles.get(n) else f"Rank {n}" for n in sorted(ranks)]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def rank_problem(allowed_text, member_rank: int, rank_roles: Optional[dict] = None) -> Optional[str]:
    """Why a member of this rank can't buy a reward limited to `allowed_text`, or None."""
    allowed = parse_ranks(allowed_text)
    if not allowed or member_rank in allowed:
        return None
    return f"That reward is only for {rank_list(allowed, rank_roles)}."


def limit_line(allowed_text, rank_roles: Optional[dict] = None) -> str:
    allowed = parse_ranks(allowed_text)
    return f" Only for {rank_list(allowed, rank_roles)}." if allowed else ""


def custom_problem(label: str, description: str, cost) -> Optional[str]:
    """Why a custom reward can't be saved, or None. `label` and `description` are already trimmed."""
    if not label:
        return "Give the button some text."
    if len(label) > LABEL_MAX:
        return f"Button text can be up to {LABEL_MAX} characters."
    if len(description) > DESCRIPTION_MAX:
        return f"The description can be up to {DESCRIPTION_MAX} characters."
    if not isinstance(cost, int) or not 0 <= cost <= COST_MAX:
        return f"The cost must be a whole number from 0 to {COST_MAX}."
    return None


def field_problem(name: str, request: str, kind: str) -> Optional[str]:
    """Why a field can't be saved, or None. `name` and `request` are already trimmed."""
    if not name:
        return "Give the field a name."
    if len(name) > FIELD_NAME_MAX:
        return f"A field name can be up to {FIELD_NAME_MAX} characters."
    if len(request) > FIELD_REQUEST_MAX:
        return f"What's requested can be up to {FIELD_REQUEST_MAX} characters."
    if kind not in FIELD_KINDS:
        return "Pick text, image or file."
    return None


def load_fields(raw) -> list[dict]:
    """A reward's fields from its JSON column, cleaned up: at most MAX_FIELDS, each with name, request, kind and
    required. Bad entries are dropped."""
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name", "")).split())[:FIELD_NAME_MAX]
        kind = item.get("kind") if item.get("kind") in FIELD_KINDS else "text"
        if name:
            out.append({"name": name, "request": " ".join(str(item.get("request", "")).split())[:FIELD_REQUEST_MAX],
                        "kind": kind, "required": bool(item.get("required", True))})
    return out[:MAX_FIELDS]


def load_answers(raw) -> list[dict]:
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [a for a in items if isinstance(a, dict)] if isinstance(items, list) else []


# Uploads (Thunder, 2026-12-18): only images, sounds and video, so no programs, disk images or documents get
# passed to the admins. Each file must pass three checks: its name ends in an allowed extension, Discord's
# content type is the same kind, and its first bytes are really that kind of file (a renamed .exe fails).
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
AUDIO_EXTENSIONS = {"mp3", "wav", "ogg", "oga", "opus", "flac", "m4a", "aac"}
VIDEO_EXTENSIONS = {"mp4", "m4v", "mov", "webm", "mkv", "avi"}
UPLOAD_EXTENSIONS = {"image": IMAGE_EXTENSIONS, "file": IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | VIDEO_EXTENSIONS}
UPLOAD_TYPES = {"image": ("image/",), "file": ("image/", "audio/", "video/")}
SNIFF_BYTES = 16


def media_kind(head: bytes) -> Optional[str]:
    """"image", "audio" or "video" from a file's first bytes, or None if it isn't a format MCP accepts."""
    if head.startswith(b"\x89PNG\r\n\x1a\n") or head.startswith(b"\xff\xd8\xff") or head[:6] in (b"GIF87a", b"GIF89a"):
        return "image"
    if head[:4] == b"RIFF":
        return {b"WEBP": "image", b"WAVE": "audio", b"AVI ": "video"}.get(head[8:12])
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xF6 in (0xF0, 0xF2, 0xF4, 0xF6)):
        return "audio"                                             # MP3 (with or without a tag), AAC
    if head.startswith(b"OggS") or head.startswith(b"fLaC"):
        return "audio"
    if head[4:8] == b"ftyp":                                       # MP4, M4A, MOV
        return "audio" if head[8:11] == b"M4A" else "video"
    if head.startswith(b"\x1a\x45\xdf\xa3"):                       # WebM, MKV
        return "video"
    return None


def upload_problem(field: dict, uploads: list[tuple[str, Optional[str], int]], size_limit: int) -> Optional[str]:
    """Why the files given for an upload field won't do, or None. `uploads` is (filename, content type, size)
    for each file; the file contents are checked after download with content_problem."""
    name = field["name"]
    if field["required"] and not uploads:
        return f"Add a file for **{name}**."
    allowed = "an image (PNG, JPG, GIF or WebP)" if field["kind"] == "image" else "an image, sound or video"
    for filename, content_type, size in uploads:
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext not in UPLOAD_EXTENSIONS[field["kind"]] \
                or not (content_type or "").lower().startswith(UPLOAD_TYPES[field["kind"]]):
            return f"**{name}** needs {allowed}. `{filename[:60]}` isn't one."
        if size > size_limit:
            return f"`{filename[:60]}` is too big. Files can be up to {size_limit // (1024 * 1024)} MB."
    return None


def content_problem(field: dict, filename: str, head: bytes) -> Optional[str]:
    """Why a downloaded file isn't really what its name says, or None."""
    found = media_kind(head)
    ok = found == "image" if field["kind"] == "image" else found is not None
    if not ok:
        return f"`{filename[:60]}` isn't a real image, sound or video file, so it wasn't sent."
    return None


def custom_items(rows, rank_roles: Optional[dict] = None) -> list[Reward]:
    """Custom rewards that are switched on, oldest first, at most MAX_CUSTOM_ON_SALE."""
    items = [Reward(f"{CUSTOM_KEY}{r['id']}", CUSTOM_EMOJI, r["label"], r["label"],
                    (r["description"] or "Ask the admins for this.") + limit_line(_get(r, "ranks"), rank_roles),
                    r["cost"]) for r in rows if r["enabled"]]
    return items[:MAX_CUSTOM_ON_SALE]


def _get(row, key: str, default=""):
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def custom_id(key: str) -> Optional[int]:
    """The custom reward id in a shop key, or None for a built in reward."""
    if key.startswith(CUSTOM_KEY) and key[len(CUSTOM_KEY):].isdigit():
        return int(key[len(CUSTOM_KEY):])
    return None


def on_sale(settings, custom=(), rank_roles: Optional[dict] = None) -> list[Reward]:
    """Rewards switched on, in shop order: built in ones, then custom ones (`custom` is the server's custom reward
    rows). My Ciphers is always there while anything is on sale."""
    items: list[Reward] = []
    if settings["rename_enabled"]:
        days = settings["rename_days"]
        items.append(Reward("rename", "✏️", "Rename", "Rename",
                            f"Give another member a nickname for {days} day{'' if days == 1 else 's'}, or until "
                            "someone renames them again.", settings["rename_cost"]))
        items.append(Reward("unrename", "↩️", "Undo rename", "Undo rename",
                            "Someone renamed you? Get your own name back early.", settings["rename_undo_cost"]))
    if settings["mute_enabled"]:
        rule = []
        if settings["mute_buyer_hours"]:
            rule.append(f"one per member every {hours_text(settings['mute_buyer_hours'])}")
        if settings["mute_protect_hours"]:
            rule.append(f"nobody can be muted twice within {hours_text(settings['mute_protect_hours'])}")
        items.append(Reward("mute", "🔇", "Mute", "Mute",
                            f"Server mute another member in voice for {plural(settings['mute_minutes'], 'minute')}. "
                            "They must be in a voice channel; text chat isn't affected." + (f" {'; '.join(rule).capitalize()}." if rule else ""), settings["mute_cost"]))
    if settings["shield_enabled"]:
        guards = "renames" + (" and mutes" if settings["mute_enabled"] else "")
        items.append(Reward("shield", "🛡️", "Shield", "Shield",
                            f"Nobody can give you new {guards} for {plural(settings['shield_days'], 'day')}.",
                            settings["shield_cost"]))
    if settings["hint_enabled"]:
        items.append(Reward("hint", "📡", "Decrypt hint", "Decrypt hint",
                            "See today's next Decrypt the Grid hint now, before it posts. Only you see it, and your "
                            "reward if you win stays the same.", settings["hint_cost"]))
    if settings["gift_enabled"]:
        items.append(Reward("gift", "🎁", "Gift Ciphers", "Gift Ciphers",
                            f"Send some of your Ciphers to another member, up to {settings['gift_daily_max']} a day.",
                            0))
    items = [Reward(r.key, r.emoji, r.label, r.title,
                    r.blurb + limit_line(settings.get(RANK_LIMITED[r.key], ""), rank_roles), r.cost)
             if r.key in RANK_LIMITED else r for r in items]
    items += custom_items(custom, rank_roles)
    if items:
        items.append(Reward("balance", "💠", "My Ciphers", "", ""))
    return items


def shop_text(settings, custom=(), rank_roles: Optional[dict] = None) -> tuple[str, str, list[tuple[str, str]], str]:
    """(title, description, fields, footer) for the shop post."""
    items = [r for r in on_sale(settings, custom, rank_roles) if r.cost is not None]
    if not items:
        return ("⚡ Grid Rewards", "The shop is closed right now. Check back soon.", [], "")
    fields = [(f"{r.emoji} {r.title} · {ciphers(r.cost) if r.cost else 'free'}", r.blurb) for r in items]
    footer = (f"{CUSTOM_EMOJI} rewards are handed out by an admin. Your Ciphers are only taken once they're done."
              if any(custom_id(r.key) is not None for r in items) else "")
    return ("⚡ Grid Rewards", "Spend the Cipher Shards you win in Grid games.", fields, footer)


def mute_wait(now: datetime, last_bought: Optional[datetime], last_on_target: Optional[datetime],
              buyer_hours: int, protect_hours: int) -> tuple[Optional[str], Optional[datetime]]:
    """Why a mute can't happen yet: ("buyer", when) or ("target", when), or (None, None) if it can."""
    if last_bought is not None and last_bought + timedelta(hours=buyer_hours) > now:
        return "buyer", last_bought + timedelta(hours=buyer_hours)
    if last_on_target is not None and last_on_target + timedelta(hours=protect_hours) > now:
        return "target", last_on_target + timedelta(hours=protect_hours)
    return None, None


def gift_problem(amount: int, have: int, given_today: int, daily_max: int) -> Optional[str]:
    """Why a gift can't go through, or None."""
    if amount < 1:
        return "Gift at least 1 Cipher."
    room = max(0, daily_max - given_today)
    if amount > room:
        return (f"You can gift {ciphers(daily_max)} a day and have {ciphers(room)} left today."
                if room else f"You've gifted your {ciphers(daily_max)} for today. Try again tomorrow.")
    if amount > have:
        return f"You only have {ciphers(have)}."
    return None
