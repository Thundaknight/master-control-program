"""The admin web page at mcp.stormburst.net: every MCP setting, with Discord login.

It runs inside the bot (aiohttp comes with discord.py), so it shares the database, Discord's member cache and the
same rules as the /mcp commands. Login is Discord OAuth2 with only the `identify` scope: Discord says who the
person is, and every request checks them again in the server. Members with the Administrator permission get in,
and so does anyone holding the MCP admin role picked on the Settings tab. Only Administrators can change that role.

Sessions are signed cookies (HMAC-SHA256 with WEB_SESSION_SECRET), HttpOnly, SameSite=Lax, Secure on https.
Every form carries a CSRF token tied to the session. Secrets (bot token, OAuth secret, Gemini key) live only in
the environment and are never shown here.

Needs WEB_BASE_URL, DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET and WEB_SESSION_SECRET (32+ characters); WEB_PORT
defaults to 8095. Without them the page doesn't start. Modelled on Frostgate's officer page.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote, urlencode

import aiohttp
import discord
from aiohttp import web

from . import decrypt as rules
from . import grid, namefilter
from .common import DEFAULT_WELCOME, SERVER_PAGE_HELP, WELCOME_PLACEHOLDERS, audit, hierarchy_warnings, is_admin, rank_role_name
from .telemetry import WATCH_KINDS, parse_thresholds

log = logging.getLogger("mcp")

SESSION_COOKIE = "mcp_session"
STATE_COOKIE = "mcp_state"
SESSION_SECONDS = 7 * 24 * 3600
STATE_SECONDS = 600
DEFAULT_PORT = 8095
DISCORD_API = "https://discord.com/api/v10"
AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
ENV_NAMES = ("WEB_BASE_URL", "DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "WEB_SESSION_SECRET")
VIA = " (via the web page)"
AUDIT_PAGE_SIZE = 50
TABS = (("dashboard", "Dashboard"), ("ranks", "Ranks"), ("members", "Members"), ("activity", "XP and Energy"),
        ("telemetry", "Telemetry"), ("game", "Decrypt the Grid"), ("welcome", "Welcome"), ("renames", "Renames"),
        ("settings", "Settings"), ("audit", "Audit log"))


@dataclass
class WebConfig:
    base_url: str
    client_id: str
    client_secret: str
    secret: str
    port: int = DEFAULT_PORT

    @property
    def redirect_uri(self) -> str:
        return self.base_url + "/callback"

    @property
    def secure(self) -> bool:
        return self.base_url.startswith("https://")

    @classmethod
    def from_env(cls) -> Optional["WebConfig"]:
        values = {n: os.environ.get(n, "").strip() for n in ENV_NAMES}
        if not any(values.values()):
            return None
        missing = [n for n, v in values.items() if not v]
        if missing:
            log.warning("Web page not started: %s not set", ", ".join(missing))
            return None
        if len(values["WEB_SESSION_SECRET"]) < 32:
            log.warning("Web page not started: WEB_SESSION_SECRET must be at least 32 characters")
            return None
        try:
            port = int(os.environ.get("WEB_PORT") or DEFAULT_PORT)
        except ValueError:
            log.warning("Web page not started: WEB_PORT isn't a number")
            return None
        return cls(values["WEB_BASE_URL"].rstrip("/"), values["DISCORD_CLIENT_ID"], values["DISCORD_CLIENT_SECRET"],
                   values["WEB_SESSION_SECRET"], port)


# ---- signed values ------------------------------------------------------------------------
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(secret: str, payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    mac = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{mac}"


def unsign(secret: str, token: Optional[str]) -> Optional[dict]:
    """The payload of a signed value, or None if it is missing, forged or expired (`exp`)."""
    if not token or token.count(".") != 1:
        return None
    body, mac = token.split(".")
    want = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(mac, want):
        return None
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get("exp", 0) < time.time():
        return None
    return payload


def csrf_token(secret: str, session: dict) -> str:
    return hmac.new(secret.encode(), f"csrf:{session['uid']}:{session['exp']}".encode(), hashlib.sha256).hexdigest()


# ---- access -------------------------------------------------------------------------------
async def allowed_servers(bot, user_id: int) -> list[tuple[discord.Guild, Any]]:
    """(server, member) for every server the bot is in where this user may use the page."""
    out = []
    for guild in list(getattr(bot, "guilds", [])):
        member = guild.get_member(user_id)
        if member is not None and await is_admin(bot, member):
            out.append((guild, member))
    return out


# ---- HTML helpers -----------------------------------------------------------------------------
e = html.escape

CSS = """
:root{color-scheme:dark;--cyan:#00f0ff;--ink:#e6fbff;--muted:#8aa3b8;--panel:#0b1420;--line:#16314a;--bg:#04070c;--orange:#ff9a3c}
*{box-sizing:border-box}
body{margin:0;font-family:'Rajdhani','Hanken Grotesk',system-ui,sans-serif;font-size:17px;background:var(--bg);color:var(--ink);line-height:1.5;min-height:100vh;
background-image:linear-gradient(rgba(0,240,255,.05) 1px,transparent 1px),linear-gradient(90deg,rgba(0,240,255,.05) 1px,transparent 1px);background-size:48px 48px}
header,main{max-width:1180px;margin:0 auto}
header{display:flex;flex-wrap:wrap;gap:16px;align-items:center;justify-content:space-between;padding:22px 32px;border-bottom:1px solid var(--line)}
header>a{font:700 22px 'Orbitron',system-ui,sans-serif;letter-spacing:.12em;color:var(--cyan);text-decoration:none;text-shadow:0 0 12px rgba(0,240,255,.6)}
main{padding:12px 32px 72px}
a{color:var(--cyan)} a:hover{color:#fff}
h1{font:600 36px/1.15 'Orbitron',system-ui,sans-serif;letter-spacing:.04em;margin:18px 0 6px}
h2{font:600 19px 'Orbitron',system-ui,sans-serif;letter-spacing:.06em;margin:36px 0 12px;color:var(--cyan)}
.muted{color:var(--muted)} .sub{color:#b5cbdc;max-width:720px;margin:6px 0 20px}
nav.tabs{display:flex;flex-wrap:wrap;gap:6px;margin:18px 0 8px}
nav.tabs a{min-height:40px;padding:0 14px;display:flex;align-items:center;border-radius:4px;color:var(--muted);text-decoration:none;font-weight:600;border:1px solid transparent;letter-spacing:.03em}
nav.tabs a:hover{color:#fff} nav.tabs a.active{border-color:var(--cyan);color:#fff;box-shadow:0 0 10px rgba(0,240,255,.35) inset}
table{border-collapse:collapse;width:100%;margin:8px 0 24px;background:var(--panel);border:1px solid var(--line);font-size:16px}
th,td{padding:10px 14px;text-align:left;vertical-align:middle;border-bottom:1px solid var(--line)}
th{font-weight:600;font-size:14px;color:var(--muted);white-space:nowrap;letter-spacing:.04em}
th[data-type]{cursor:pointer;user-select:none} th[data-type]:hover{color:#fff}
.box{background:#06222a;border:1px solid #0d5c66;color:#bff8ff;padding:12px 16px;margin:14px 0}
.box.bad{background:#2a0d10;border-color:#7a2630;color:#ffc2c8}
button,a.btn{font:700 15px 'Rajdhani',sans-serif;letter-spacing:.05em;min-height:38px;padding:0 16px;border-radius:3px;border:1px solid var(--cyan);background:rgba(0,240,255,.12);color:#fff;cursor:pointer;display:inline-flex;align-items:center;text-decoration:none}
button:hover,a.btn:hover{background:rgba(0,240,255,.28)}
button.warn{border-color:var(--orange);background:rgba(255,154,60,.12)} button.warn:hover{background:rgba(255,154,60,.3)}
button.plain{border-color:#2a4a66;background:transparent;color:var(--muted)}
form.inline{display:inline-flex;gap:8px;align-items:center;margin:0}
:focus-visible{outline:2px solid #fff;outline-offset:2px}
select,input.text,input[type=number],textarea{min-height:38px;padding:0 10px;border-radius:3px;border:1px solid #2a4a66;background:#02050a;color:var(--ink);font:16px 'Rajdhani',sans-serif;max-width:100%}
input[type=number]{width:110px} select,input.text{min-width:240px} textarea{width:100%;min-height:220px;padding:10px;font-family:ui-monospace,monospace;font-size:14px}
input.search{width:100%;max-width:320px;min-height:38px;padding:0 12px;margin:4px 0 8px;border-radius:3px;border:1px solid #2a4a66;background:#02050a;color:var(--ink)}
form.settings{background:var(--panel);border:1px solid var(--line);padding:4px 24px 20px;margin-bottom:24px}
.field{display:grid;grid-template-columns:minmax(200px,1fr) 2fr;gap:12px;align-items:center;padding:14px 0;border-top:1px solid var(--line)}
.field:first-child{border-top:0}
form.settings button{margin-top:16px}
input[type=checkbox]{width:18px;height:18px;accent-color:var(--cyan)}
code{background:#0d2233;padding:1px 6px}
.tag{display:inline-block;padding:1px 8px;font-size:14px;font-weight:600;border:1px solid var(--line);color:var(--cyan)}
.tag.off{color:var(--muted)} .tag.warn{color:var(--orange);border-color:#5a3a1a}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:14px;margin:10px 0 24px}
.card{background:var(--panel);border:1px solid var(--line);padding:16px 18px}
.card strong{display:block;font:600 28px 'Orbitron',sans-serif;color:var(--cyan);margin:4px 0}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:8px 0}
.pager{display:flex;gap:12px;align-items:center;margin:0 0 28px}
@media (max-width:700px){main,header{padding-left:14px;padding-right:14px} .field{grid-template-columns:1fr} h1{font-size:28px}}
"""

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
         '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Orbitron:wght@600;700&family=Rajdhani:wght@500;600;700&display=swap">')

JS = """
document.querySelectorAll('input.search').forEach(function(box){
  box.addEventListener('input', function(){
    var q = box.value.trim().toLowerCase();
    document.querySelectorAll('#' + box.dataset.table + ' tbody tr').forEach(function(tr){
      tr.style.display = !q || (tr.dataset.search || '').indexOf(q) !== -1 ? '' : 'none';
    });
  });
});
document.querySelectorAll('table.sortable th[data-type]').forEach(function(th){
  th.addEventListener('click', function(){
    var tbody = th.closest('table').querySelector('tbody'), i = th.cellIndex, num = th.dataset.type === 'num';
    var asc = !th.classList.contains('asc');
    th.parentNode.querySelectorAll('th').forEach(function(h){ h.classList.remove('asc', 'desc'); });
    th.classList.add(asc ? 'asc' : 'desc');
    var rows = Array.prototype.slice.call(tbody.rows);
    rows.sort(function(a, b){
      var x = a.cells[i].dataset.sort, y = b.cells[i].dataset.sort;
      var c = num ? (parseFloat(x) - parseFloat(y)) : x.localeCompare(y, undefined, {sensitivity: 'base'});
      return asc ? c : -c;
    });
    rows.forEach(function(r){ tbody.appendChild(r); });
  });
});
"""


def table(table_id: str, headers: list[tuple[str, Optional[str]]], rows: list[list[tuple[str, Any]]],
          empty: str, search: bool = True) -> str:
    """A table whose columns sort on click. `headers` are (title, "text" | "num" | None); each row is a list of
    (cell html, sort value). Cell html must already be escaped."""
    head = "".join(f'<th data-type="{kind}">{e(title)}</th>' if kind else f"<th>{e(title)}</th>" for title, kind in headers)
    body = []
    for cells in rows:
        text = " ".join(str(v) for (_, v), (_, kind) in zip(cells, headers) if kind == "text").lower()
        tds = "".join(f'<td data-sort="{e(str(v))}">{h}</td>' for h, v in cells)
        body.append(f'<tr data-search="{e(text)}">{tds}</tr>')
    if not body:
        body.append(f'<tr><td colspan="{len(headers)}" class="muted">{e(empty)}</td></tr>')
    box = (f'<input class="search" data-table="{table_id}" type="search" placeholder="Search…" aria-label="Search">'
           if search and len(rows) > 8 else "")
    return f'{box}<table class="sortable" id="{table_id}"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def page(title: str, body: str, session: Optional[dict] = None, secret: str = "") -> web.Response:
    top = '<a href="/">MASTER CONTROL</a>'
    if session:
        top += (f'<span>{e(session.get("name", ""))} <form class="inline" method="post" action="/logout">'
                f'<input type="hidden" name="csrf" value="{csrf_token(secret, session)}">'
                '<button class="plain">Log out</button></form></span>')
    text = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>{e(title)} · Master Control Program</title>{FONTS}'
            f'<style>{CSS}</style></head><body><header>{top}</header><main>{body}</main><script>{JS}</script></body></html>')
    return web.Response(text=text, content_type="text/html", headers={
        "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
        "Cache-Control": "no-store",
    })


def pacific(text: Optional[str]) -> str:
    """A stored UTC time shown in Pacific time (the web page can't use Discord timestamps)."""
    if not text:
        return "—"
    try:
        at = datetime.fromisoformat(text).astimezone(grid.ZONE)
    except ValueError:
        return e(text)
    return e(at.strftime("%b %-d, %Y %-I:%M %p"))


def select(name: str, options: list[tuple[Any, str]], current: Any, blank: Optional[str] = None) -> str:
    """A dropdown. A current value no longer in the server stays selectable so saving doesn't change it."""
    items = []
    if blank is not None:
        items.append(f'<option value=""{" selected" if current is None else ""}>— {e(blank)} —</option>')
    known = {str(ident) for ident, _ in options}
    if current is not None and str(current) not in known:
        items.append(f'<option value="{e(str(current))}" selected>missing ({e(str(current))})</option>')
    for ident, label in options:
        items.append(f'<option value="{e(str(ident))}"{" selected" if str(ident) == str(current) else ""}>{e(label)}</option>')
    return f'<select name="{e(name)}">{"".join(items)}</select>'


def checkbox(name: str, value, label: str) -> str:
    return f'<label><input type="checkbox" name="{e(name)}" value="1"{" checked" if value else ""}> {e(label)}</label>'


def number(name: str, value, low: int = 0, high: int = 100000) -> str:
    return f'<input type="number" name="{e(name)}" value="{e(str(value if value is not None else 0))}" min="{low}" max="{high}">'


def field(label: str, help_text: str, control: str) -> str:
    help_part = f'<div class="muted">{e(help_text)}</div>' if help_text else ""
    return f'<div class="field"><div><strong>{e(label)}</strong>{help_part}</div><div>{control}</div></div>'


def text_channels(guild) -> list[tuple[int, str]]:
    return [(c.id, f"#{c.name}") for c in sorted(guild.text_channels, key=lambda c: (c.position, c.name))]


def any_channels(guild) -> list[tuple[int, str]]:
    out = []
    for c in sorted(guild.channels, key=lambda c: (getattr(c, "position", 0), c.name)):
        kind = c.type
        label = f"📁 {c.name}" if kind == discord.ChannelType.category else (
            f"🔊 {c.name}" if kind == discord.ChannelType.voice else f"#{c.name}")
        out.append((c.id, label))
    return out


def roles(guild) -> list[tuple[int, str]]:
    return [(r.id, r.name) for r in sorted(guild.roles, key=lambda r: -r.position)
            if not r.is_default() and not r.managed]


def channel_name(guild, cid: Optional[int]) -> str:
    if not cid:
        return '<span class="muted">not set</span>'
    c = guild.get_channel(cid)
    return e(f"#{c.name}") if c else f'<span class="muted">missing ({cid})</span>'


def member_name(guild, uid: Optional[int]) -> str:
    if not uid:
        return "—"
    m = guild.get_member(uid)
    return e(m.display_name) + f' <span class="muted">({e(str(m))})</span>' if m else f'<span class="muted">left ({uid})</span>'


# ---- settings sections: (key, label, help, kind) ------------------------------------------------
# kinds: post (text channel MCP posts in), channel (any channel), role, bool, int:low:high, choice:a|b, text, thresholds
SECTIONS: dict[str, list[tuple[str, str, str, str]]] = {
    "settings": [
        ("admin_role_id", "MCP admin role", "Members with this role can use /mcp and this page. Only "
         "Administrators can change it.", "role"),
        ("audit_channel_id", "Audit log channel", "Every MCP change is posted here. Telemetry tests go here too.", "post"),
        ("promo_channel_id", "Rank announcements", "Where rank upgrades are announced. Empty means none.", "post"),
        ("announce_demotions", "Announce demotions", "Also announce weekly demotions there.", "bool"),
        ("demotion_floor", "Demotion floor", "The weekly check never drops anyone below this rank.", "int:1:100"),
        ("upkeep_warning", "Midweek warnings", "DM members on Thursday when they are behind on upkeep.", "choice:off|dm"),
    ],
    "welcome": [
        ("welcome_enabled", "Welcome messages", "Post a welcome for every new member.", "bool"),
        ("welcome_channel_id", "Welcome channel", "", "post"),
        ("welcome_template", "Message", "Placeholders: {user}, {server}, {channel:Channel Name}. Built-in pages: "
         "{channel:Channels & Roles}, {channel:Browse Channels}, {channel:Server Guide}, {channel:Linked Roles}.",
         "text"),
    ],
    "telemetry": [
        ("report_enabled", "Daily report", "Post StormBurst Grid Telemetry every day at 9:00 AM Pacific.", "bool"),
        ("report_channel_id", "Report channel", "", "post"),
        ("report_ai", "Gemini quips", "Use Gemini for the opener, summary and sign-off. Built-in quips otherwise.", "bool"),
        ("report_thresholds", "Grid status thresholds", "Activity units where IDLE, STABLE, ENERGIZED and POWER SURGE "
         "start. One unit is a message or five minutes in voice.", "thresholds"),
        ("report_member_role_id", "Member role", "Channels this role can see count as public (named in the report).", "role"),
    ],
    "game": [
        ("game_enabled", "Decrypt the Grid", "Post a round every day at noon Pacific.", "bool"),
        ("game_channel_id", "Game channel", "", "post"),
    ],
    "renames": [
        ("rename_enabled", "Renames", "Let members spend Cipher Shards on /rename.", "bool"),
        ("rename_channel_id", "Announcement channel", "Where renames and undos are announced. Empty means none.", "post"),
        ("rename_cost", "Rename cost", "Cipher Shards a rename costs.", "int:0:10000"),
        ("rename_undo_cost", "Undo cost", "Cipher Shards the renamed member pays to undo it.", "int:0:10000"),
        ("rename_days", "Days a rename lasts", "", "int:1:60"),
        ("rename_immune_role_id", "Immune role", "Members with this role can't be renamed.", "role"),
        ("rename_ai_check", "Gemini name check", "Also ask Gemini about each name after the word filter.", "bool"),
    ],
}


def control(guild, key: str, kind: str, value) -> str:
    if kind == "post":
        return select(key, text_channels(guild), value, "none")
    if kind == "channel":
        return select(key, any_channels(guild), value, "none")
    if kind == "role":
        return select(key, roles(guild), value, "none")
    if kind == "bool":
        return checkbox(key, value, "On")
    if kind.startswith("int:"):
        _, low, high = kind.split(":")
        return number(key, value, int(low), int(high))
    if kind.startswith("choice:"):
        options = kind.split(":", 1)[1].split("|")
        return select(key, [(o, o) for o in options], value)
    if kind == "text":
        return f'<textarea name="{key}" maxlength="1800">{e(value or DEFAULT_WELCOME)}</textarea>'
    if kind == "thresholds":
        return f'<input class="text" name="{key}" value="{e(str(value or ""))}" maxlength="40">'
    raise ValueError(kind)


def parse_value(guild, kind: str, raw: Optional[str]) -> Any:
    """The value to store for one form field. Raises ValueError with a message for the admin."""
    raw = (raw or "").strip()
    if kind == "bool":
        return 1 if raw else 0
    if kind in ("post", "channel", "role"):
        if not raw:
            return None
        if not raw.isdigit():
            raise ValueError("Pick from the list.")
        ident = int(raw)
        if kind == "role":
            role = guild.get_role(ident)
            if role is None or role.is_default():
                raise ValueError("That role isn't in the server.")
            return ident
        channel = guild.get_channel(ident)
        if channel is None:
            raise ValueError("That channel isn't in the server.")
        if kind == "post":
            perms = channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages and perms.embed_links):
                raise ValueError(f"MCP can't post in #{channel.name}. It needs View Channel, Send Messages and "
                                 "Embed Links there.")
        return ident
    if kind.startswith("int:"):
        _, low, high = kind.split(":")
        try:
            value = int(raw)
        except ValueError:
            raise ValueError("Enter a whole number.") from None
        if not int(low) <= value <= int(high):
            raise ValueError(f"Enter a number from {low} to {high}.")
        return value
    if kind.startswith("choice:"):
        if raw not in kind.split(":", 1)[1].split("|"):
            raise ValueError("Pick from the list.")
        return raw
    if kind == "text":
        if len(raw) > 1800:
            raise ValueError("The message is too long (1,800 characters at most).")
        return None if not raw or raw == DEFAULT_WELCOME else raw
    if kind == "thresholds":
        return ",".join(str(n) for n in parse_thresholds(raw))
    raise ValueError(kind)


# ---- the app --------------------------------------------------------------------------------
class WebApp:
    def __init__(self, bot, config: WebConfig):
        self.bot, self.config = bot, config
        self.app = web.Application(client_max_size=256_000)
        self.app.add_routes([
            web.get("/", self.home),
            web.get("/login", self.login),
            web.get("/callback", self.callback),
            web.post("/logout", self.logout),
            web.get("/healthz", self.health),
            web.get("/s/{sid}", self.tab),
            web.get("/s/{sid}/{tab}", self.tab),
            web.post("/s/{sid}/save/{section}", self.save_section),
            web.post("/s/{sid}/ranks", self.save_ranks),
            web.post("/s/{sid}/ranks/add", self.add_rank),
            web.post("/s/{sid}/ranks/remove", self.remove_rank),
            web.post("/s/{sid}/member", self.member_action),
            web.post("/s/{sid}/weights", self.save_weights),
            web.post("/s/{sid}/flag", self.channel_flag),
            web.post("/s/{sid}/watch", self.watch_action),
            web.post("/s/{sid}/word", self.word_action),
            web.post("/s/{sid}/term", self.term_action),
            web.post("/s/{sid}/rename/end", self.end_rename),
            web.post("/s/{sid}/run", self.run_action),
        ])
        self.runner: Optional[web.AppRunner] = None

    async def start(self) -> None:
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "0.0.0.0", self.config.port).start()
        log.info("Admin web page listening on port %d (%s)", self.config.port, self.config.base_url)

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    # ---- sessions ----
    def session(self, request: web.Request) -> Optional[dict]:
        return unsign(self.config.secret, request.cookies.get(SESSION_COOKIE))

    def _cookie(self, response: web.StreamResponse, name: str, value: str, max_age: int) -> None:
        response.set_cookie(name, value, max_age=max_age, httponly=True, secure=self.config.secure,
                            samesite="Lax", path="/")

    async def _form(self, request: web.Request, session: dict):
        form = await request.post()
        if not hmac.compare_digest(str(form.get("csrf", "")), csrf_token(self.config.secret, session)):
            raise web.HTTPForbidden(text="This form has expired. Go back, reload the page and try again.")
        return form

    def _page(self, title, body, session):
        return page(title, body, session, self.config.secret)

    def _login_page(self):
        return page("Log in", '<h1 style="font-size:46px;max-width:760px;margin-top:64px">Master Control Program</h1>'
                              '<p class="sub">Ranks, Energy, Telemetry, Decrypt the Grid and renames for the Stormburst '
                              'Network. Log in with Discord to continue.</p>'
                              '<p><a class="btn" href="/login">Log in with Discord</a></p>')

    async def require_server(self, request: web.Request, session: dict):
        """(server, member) for /s/{sid}, if this person may manage it. Checked on every request."""
        try:
            sid = int(request.match_info["sid"])
        except ValueError:
            raise web.HTTPNotFound()
        for server, member in await allowed_servers(self.bot, session["uid"]):
            if server.id == sid:
                return server, member
        raise web.HTTPForbidden(text="You don't have access to this server.")

    async def _post(self, request: web.Request):
        """(server, member, form) for a POST, with login, access and CSRF checked."""
        session = self.session(request)
        if session is None:
            raise web.HTTPFound("/")
        server, member = await self.require_server(request, session)
        form = await self._form(request, session)
        return server, member, form

    def _back(self, server, tab: str, msg: str, bad: bool = False) -> web.HTTPFound:
        return web.HTTPFound(f"/s/{server.id}/{tab}?{'err' if bad else 'msg'}={quote(msg)}")

    # ---- login ----
    async def login(self, request: web.Request) -> web.StreamResponse:
        state = secrets.token_urlsafe(24)
        query = urlencode({
            "client_id": self.config.client_id, "redirect_uri": self.config.redirect_uri, "response_type": "code",
            "scope": "identify", "state": state,
        })
        response = web.HTTPFound(f"{AUTHORIZE_URL}?{query}")
        self._cookie(response, STATE_COOKIE, sign(self.config.secret, {"state": state, "exp": time.time() + STATE_SECONDS}),
                     STATE_SECONDS)
        raise response

    async def exchange_code(self, code: str) -> Optional[dict]:
        """Discord's user object for an OAuth2 code, or None if Discord refuses."""
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.post(f"{DISCORD_API}/oauth2/token", data={
                "client_id": self.config.client_id, "client_secret": self.config.client_secret,
                "grant_type": "authorization_code", "code": code, "redirect_uri": self.config.redirect_uri,
            }) as resp:
                if resp.status != 200:
                    log.warning("Discord login: token exchange answered HTTP %s", resp.status)
                    return None
                token = (await resp.json()).get("access_token")
            if not token:
                return None
            async with http.get(f"{DISCORD_API}/users/@me", headers={"Authorization": f"Bearer {token}"}) as resp:
                if resp.status != 200:
                    log.warning("Discord login: /users/@me answered HTTP %s", resp.status)
                    return None
                return await resp.json()

    async def callback(self, request: web.Request) -> web.StreamResponse:
        saved = unsign(self.config.secret, request.cookies.get(STATE_COOKIE))
        state, code = request.query.get("state", ""), request.query.get("code", "")
        if saved is None or not code or not hmac.compare_digest(str(saved.get("state", "")), state):
            return page("Login failed", '<h1>Login failed</h1><p>The login link expired or didn\'t match. '
                                        '<a href="/login">Try again</a>.</p>')
        try:
            user = await self.exchange_code(code)
        except (aiohttp.ClientError, TimeoutError):
            user = None
        if not user or not str(user.get("id", "")).isdigit():
            return page("Login failed", '<h1>Login failed</h1><p>Discord didn\'t confirm the login. '
                                        '<a href="/login">Try again</a>.</p>')
        name = user.get("global_name") or user.get("username") or "?"
        session = {"uid": int(user["id"]), "name": str(name)[:64], "exp": int(time.time()) + SESSION_SECONDS}
        response = web.HTTPFound("/")
        self._cookie(response, SESSION_COOKIE, sign(self.config.secret, session), SESSION_SECONDS)
        response.del_cookie(STATE_COOKIE, path="/")
        log.info("Web login: %s (%s)", name, user["id"])
        raise response

    async def logout(self, request: web.Request) -> web.StreamResponse:
        session = self.session(request)
        if session:
            await self._form(request, session)
        response = web.HTTPFound("/")
        response.del_cookie(SESSION_COOKIE, path="/")
        raise response

    async def health(self, request: web.Request) -> web.StreamResponse:
        return web.Response(text="ok")

    # ---- pages ----
    async def home(self, request: web.Request) -> web.StreamResponse:
        session = self.session(request)
        if session is None:
            return self._login_page()
        servers = await allowed_servers(self.bot, session["uid"])
        if not servers:
            return self._page("No access", "<h1>Access denied</h1><p>This page is for Grid administrators: members "
                                           "with the Administrator permission or the MCP admin role.</p>", session)
        if len(servers) == 1:
            raise web.HTTPFound(f"/s/{servers[0][0].id}")
        links = "".join(f'<p><a class="btn" href="/s/{s.id}">{e(s.name)}</a></p>' for s, _ in servers)
        return self._page("Servers", f"<h1>Pick a server</h1>{links}", session)

    async def tab(self, request: web.Request) -> web.StreamResponse:
        session = self.session(request)
        if session is None:
            return self._login_page()
        server, member = await self.require_server(request, session)
        name = request.match_info.get("tab", "dashboard")
        render = getattr(self, f"tab_{name}", None)
        if name not in dict(TABS) or render is None:
            raise web.HTTPNotFound()
        csrf = csrf_token(self.config.secret, session)
        nav = "".join(f'<a href="/s/{server.id}/{key}"{" class=active" if key == name else ""}>{e(label)}</a>'
                      for key, label in TABS)
        parts = [f'<h1>{e(server.name)}</h1><nav class="tabs">{nav}</nav>']
        if request.query.get("msg"):
            parts.append(f'<div class="box">{e(request.query["msg"])}</div>')
        if request.query.get("err"):
            parts.append(f'<div class="box bad">{e(request.query["err"])}</div>')
        parts.append(await render(server, member, csrf, request))
        return self._page(dict(TABS)[name], "".join(parts), session)

    def settings_form(self, server, section: str, settings, csrf: str, member=None, button: str = "Save") -> str:
        rows = []
        for key, label, help_text, kind in SECTIONS[section]:
            if key == "admin_role_id" and member is not None and not member.guild_permissions.administrator:
                rows.append(field(label, help_text, f'<span class="muted">{e(self.role_label(server, settings[key]))}'
                                                    ' (only Administrators can change it)</span>'))
                continue
            rows.append(field(label, help_text, control(server, key, kind, settings[key])))
        return (f'<form class="settings" method="post" action="/s/{server.id}/save/{section}">'
                f'<input type="hidden" name="csrf" value="{csrf}">{"".join(rows)}<button>{e(button)}</button></form>')

    @staticmethod
    def role_label(server, role_id) -> str:
        role = server.get_role(role_id) if role_id else None
        return role.name if role else "none"

    def hidden(self, csrf: str, **values) -> str:
        return f'<input type="hidden" name="csrf" value="{csrf}">' + "".join(
            f'<input type="hidden" name="{e(k)}" value="{e(str(v))}">' for k, v in values.items())

    async def tab_dashboard(self, server, member, csrf, request) -> str:
        db = self.bot.db
        today = grid.local_day()
        week = await db.activity_totals(server.id, (today - timedelta(days=6)).isoformat(), today.isoformat())
        counts = await db.rank_counts(server.id)
        ranks = await db.list_ranks(server.id)
        settings = await db.get_settings(server.id)
        rnd = await db.round_for_day(server.id, today.isoformat())
        active = await db.list_renames(server.id, active_only=True, limit=100)
        cards = [
            ("Messages, last 7 days", week["messages"]), ("Voice hours, last 7 days", round(week["voice_minutes"] / 60, 1)),
            ("Active programs, last 7 days", week["people"]), ("Active renames", len(active)),
        ]
        parts = ['<div class="cards">' + "".join(f'<div class="card"><span class="muted">{e(label)}</span>'
                                                  f'<strong>{e(str(value))}</strong></div>' for label, value in cards) + "</div>"]
        rows = [[(f"Rank {r['rank_number']}", r["rank_number"]),
                 (e(rank_role_name(server, r["role_id"], r["rank_number"])), r["rank_number"]),
                 (str(counts.get(r["rank_number"], 0)), counts.get(r["rank_number"], 0))] for r in ranks]
        parts.append("<h2>Programs by rank</h2>" + table("byrank", [("Rank", None), ("Role", None), ("Members", None)],
                                                          rows, "No ranks yet.", search=False))
        status = []
        for label, on, cid in (("Telemetry report", settings["report_enabled"], settings["report_channel_id"]),
                               ("Decrypt the Grid", settings["game_enabled"], settings["game_channel_id"]),
                               ("Renames", settings["rename_enabled"], settings["rename_channel_id"]),
                               ("Welcome messages", settings["welcome_enabled"], settings["welcome_channel_id"])):
            tag = '<span class="tag">on</span>' if on else '<span class="tag off">off</span>'
            status.append(f"<p>{tag} {e(label)} · {channel_name(server, cid)}</p>")
        if rnd is not None:
            state = ("solved by " + member_name(server, rnd["winner_id"])) if rnd["winner_id"] else (
                "closed" if rnd["closed"] else f"in progress, {rnd['guesses']} guesses")
            status.append(f"<p>Today's word: <code>{e(rnd['word'])}</code>, {state}</p>")
        parts.append("<h2>Modules</h2>" + "".join(status))
        return "".join(parts)

    async def tab_ranks(self, server, member, csrf, request) -> str:
        db = self.bot.db
        ranks = await db.list_ranks(server.id)
        settings = await db.get_settings(server.id)
        head = "".join(f"<th>{h}</th>" for h in ("Rank", "Discord role", "Messages", "XP", "Energy", "Wins",
                                                  "Weekly upkeep (Energy)"))
        body = []
        for r in ranks:
            n = r["rank_number"]
            body.append(f"<tr><td>{n}</td><td>{select(f'role_{n}', roles(server), r['role_id'], 'no role')}</td>"
                        + "".join(f"<td>{number(f'{k}_{n}', r[k])}</td>"
                                  for k in ("min_messages", "min_xp", "min_energy", "min_wins", "weekly_upkeep"))
                        + "</tr>")
        return (
            '<p class="sub">Role names always come from Discord. Ranks 1 to 5 are permanent once reached; ranks with '
            f'weekly upkeep drop one rank on Monday if it was missed, never below Rank {settings["demotion_floor"]}. '
            'Energy counts messages and voice only.</p>'
            f'<form method="post" action="/s/{server.id}/ranks">{self.hidden(csrf)}<table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table><button>Save ranks</button></form>'
            '<div class="row" style="margin-top:20px">'
            f'<form class="inline" method="post" action="/s/{server.id}/ranks/add">{self.hidden(csrf)}'
            '<button class="plain">Add a rank</button></form>'
            f'<form class="inline" method="post" action="/s/{server.id}/ranks/remove">{self.hidden(csrf)}'
            '<button class="warn">Remove the highest rank</button></form></div>'
        )

    async def tab_members(self, server, member, csrf, request) -> str:
        db = self.bot.db
        ranks = await db.list_ranks(server.id)
        names = {r["rank_number"]: rank_role_name(server, r["role_id"], r["rank_number"]) for r in ranks}
        week = grid.rolling_week(grid.local_day())
        rows = []
        for m in await db.list_members(server.id):
            who = server.get_member(m["user_id"])
            if who is None:
                continue
            energy_week = await db.energy_between(server.id, m["user_id"], week[0].isoformat(), week[1].isoformat())
            hold = m["hold_until"] if m["hold_until"] and m["hold_until"] > datetime.now(timezone.utc).isoformat() else None
            rank_form = (f'<form class="inline" method="post" action="/s/{server.id}/member">'
                         f'{self.hidden(csrf, user_id=m["user_id"], action="rank")}'
                         f'{select("value", [(n, f"{n} · {names[n]}") for n in names], m["current_rank"])}'
                         '<button class="plain">Set</button></form>')
            rows.append([
                (member_name(server, m["user_id"]), who.display_name),
                (rank_form, m["current_rank"]),
                (str(m["xp"]), m["xp"]), (str(m["energy"]), m["energy"]), (str(energy_week), energy_week),
                (str(m["messages_total"]), m["messages_total"]),
                (f'{m["voice_minutes_total"] / 60:.1f}', m["voice_minutes_total"]),
                (str(m["game_wins"]), m["game_wins"]), (str(m["cipher_shards"]), m["cipher_shards"]),
                (pacific(hold) if hold else "—", hold or ""),
            ])
        tools = (f'<h2>Adjust a member</h2><form class="settings" method="post" action="/s/{server.id}/member">'
                 f'{self.hidden(csrf)}'
                 + field("Member", "", select("user_id", sorted(((x.id, x.display_name) for x in server.members if not x.bot),
                                                                 key=lambda p: p[1].lower()), None, "pick a member"))
                 + field("What", "Hold skips the weekly upkeep check for that many days (0 clears it). Shards adds, "
                                 "or with a negative number takes, Cipher Shards.",
                         select("action", [("hold", "Upkeep hold (days)"), ("shards", "Cipher Shards (+/-)")], "hold"))
                 + field("Amount", "", '<input type="number" name="value" value="0" min="-10000" max="10000">')
                 + "<button>Apply</button></form>")
        return (table("members", [("Member", "text"), ("Rank", "num"), ("XP", "num"), ("Energy", "num"),
                                  ("Energy, 7 days", "num"), ("Messages", "num"), ("Voice hours", "num"),
                                  ("Wins", "num"), ("Shards", "num"), ("Hold until", "text")], rows,
                      "Nobody yet. Run /mcp sync in Discord first.") + tools)

    async def tab_activity(self, server, member, csrf, request) -> str:
        db = self.bot.db
        weights = grid.weights(await db.get_xp_weights(server.id))
        labels = {
            "message": "XP and Energy per message", "media_bonus": "Extra XP for an image, GIF or file",
            "message_cooldown": "Seconds between counted messages", "voice_minutes_per_xp": "Eligible voice minutes per point",
            "stream_minutes_per_xp": "Go Live minutes per extra XP", "game_win": "XP for a Decrypt the Grid win",
        }
        rows = "".join(field(labels.get(k, k), "", number(k, v, 0, 10000)) for k, v in weights.items())
        excluded = await db.channels_flagged(server.id, "excluded_from_xp")
        return (f'<p class="sub">Voice counts while unmuted, undeafened, outside the AFK channel and with someone else '
                'in the channel. Energy is earned from messages and voice only.</p>'
                f'<form class="settings" method="post" action="/s/{server.id}/weights">{self.hidden(csrf)}{rows}'
                '<button>Save weights</button></form>'
                + self.flag_section(server, csrf, "excluded_from_xp", excluded, "Channels that earn no XP",
                                    "activity"))

    def flag_section(self, server, csrf: str, flag: str, ids: set[int], title: str, tab: str) -> str:
        rows = [[(channel_name(server, cid), cid),
                 (f'<form class="inline" method="post" action="/s/{server.id}/flag">'
                  f'{self.hidden(csrf, flag=flag, channel_id=cid, value=0, tab=tab)}<button class="plain">Include again</button></form>', 0)]
                for cid in sorted(ids)]
        add = (f'<form class="inline" method="post" action="/s/{server.id}/flag">{self.hidden(csrf, flag=flag, value=1, tab=tab)}'
               f'{select("channel_id", any_channels(server), None, "pick a channel or category")}<button>Exclude</button></form>')
        return f"<h2>{e(title)}</h2>" + table(f"flag_{flag}", [("Channel", None), ("", None)], rows, "None.",
                                              search=False) + add

    async def tab_telemetry(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        excluded = await db.channels_flagged(server.id, "excluded_from_report")
        watches = await db.list_watches(server.id)
        rows = [[(channel_name(server, w["target_id"]), w["target_id"]), (e(w["kind"]), w["kind"]),
                 (f'<form class="inline" method="post" action="/s/{server.id}/watch">'
                  f'{self.hidden(csrf, action="remove", watch_id=w["id"])}<button class="plain">Remove</button></form>', 0)]
                for w in watches]
        add = (f'<form class="inline" method="post" action="/s/{server.id}/watch">{self.hidden(csrf, action="add")}'
               f'{select("target_id", any_channels(server), None, "pick a channel or category")}'
               f'{select("kind", [(k, k) for k in WATCH_KINDS], "messages")}<button>Add watch</button></form>')
        return (self.settings_form(server, "telemetry", settings, csrf)
                + f'<form class="inline" method="post" action="/s/{server.id}/run">{self.hidden(csrf, action="report_test")}'
                  '<button class="plain">Post a test report in the audit channel</button></form>'
                + "<h2>Sector watches</h2><p class='muted'>Count images, videos, messages or voice in one channel or "
                  "category. They count even in channels left out of the report.</p>"
                + table("watches", [("Where", None), ("Counts", None), ("", None)], rows, "No watches.", search=False)
                + add
                + self.flag_section(server, csrf, "excluded_from_report", excluded, "Left out of the report", "telemetry"))

    async def tab_game(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        words = await db.list_words(server.id)
        recent = await db.recent_rounds(server.id, 14)
        rounds = []
        for r in recent:
            state = member_name(server, r["winner_id"]) if r["winner_id"] else ("unsolved" if r["closed"] else "in progress")
            rounds.append([(e(r["day"]), r["day"]), (f"<code>{e(r['word'])}</code>", r["word"]), (state, ""),
                           (str(r["guesses"]), r["guesses"]), (str(r["shards_awarded"] or "—"), r["shards_awarded"] or 0)])
        word_rows = [[(f"<code>{e(w['word'])}</code>", w["word"]), (e(w["clue"] or "Gemini writes one"), w["clue"] or ""),
                      (e(w["last_used"] or "never"), w["last_used"] or ""),
                      (f'<form class="inline" method="post" action="/s/{server.id}/word">'
                       f'{self.hidden(csrf, action="remove", word=w["word"])}<button class="plain">Remove</button></form>', 0)]
                     for w in words]
        add = (f'<form class="inline" method="post" action="/s/{server.id}/word">{self.hidden(csrf, action="add")}'
               '<input class="text" name="word" placeholder="Word (4 to 10 letters)" maxlength="10" required>'
               '<input class="text" name="clue" placeholder="Clue (optional)" maxlength="100"><button>Add word</button></form>')
        return (self.settings_form(server, "game", settings, csrf)
                + f'<form class="inline" method="post" action="/s/{server.id}/run">{self.hidden(csrf, action="game_start")}'
                  '<button class="plain">Start today\'s round now</button></form>'
                + '<p class="muted">Rewards: 10 Cipher Shards with no hints, 8 after the first letter (2 hours), 6 after '
                  'the clue (4 hours), 4 after the last letter (6 hours). A third win in one week adds 5. Every win '
                  'also gives Decrypt XP.</p>'
                + "<h2>Recent rounds</h2>" + table("rounds", [("Day", "text"), ("Word", "text"), ("Winner", None),
                                                             ("Guesses", "num"), ("Shards", "num")], rounds,
                                                  "No rounds yet.", search=False)
                + f"<h2>Word list ({len(words)})</h2><p class='muted'>Words aren't reused for 90 days.</p>" + add
                + table("words", [("Word", "text"), ("Clue", "text"), ("Last used", "text"), ("", None)], word_rows,
                        "The list is empty; the built-in words load with the first round."))

    async def tab_welcome(self, server, member, csrf, request) -> str:
        settings = await self.bot.db.get_settings(server.id)
        rows = "".join(f"<tr><td><code>{e(p)}</code></td><td>{e(what)}</td></tr>"
                       for p, what in (*WELCOME_PLACEHOLDERS[:3], *SERVER_PAGE_HELP))
        return ('<p class="sub">New members get Rank 1 and this message, which pings only them.</p>'
                '<details open><summary><strong>Placeholders</strong> (Server Hub, Events and Members have no link '
                f'Discord lets bots post)</summary><table>{rows}</table></details>'
                + self.settings_form(server, "welcome", settings, csrf)
                + f'<form class="inline" method="post" action="/s/{server.id}/run">{self.hidden(csrf, action="welcome_test")}'
                  '<button class="plain">Post a test welcome in the audit channel</button></form>')

    async def tab_renames(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        active = await db.list_renames(server.id, active_only=True, limit=100)
        rows = [[(member_name(server, r["target_id"]), r["target_id"]), (e(r["new_name"]), r["new_name"]),
                 (member_name(server, r["renamer_id"]), r["renamer_id"]), (pacific(r["expires_at"]), r["expires_at"]),
                 (f'<form class="inline" method="post" action="/s/{server.id}/rename/end">'
                  f'{self.hidden(csrf, rename_id=r["id"])}<button class="plain">End now</button></form>', 0)]
                for r in active]
        terms = await db.filter_terms(server.id)
        term_rows = [[(f"<code>{e(t['term'])}</code>", t["term"]), (e(t["list"]), t["list"]),
                      (f'<form class="inline" method="post" action="/s/{server.id}/term">'
                       f'{self.hidden(csrf, action="remove", term=t["term"], list=t["list"])}'
                       '<button class="plain">Remove</button></form>', 0)] for t in terms]
        blocks = await db.recent_rename_blocks(server.id, 20)
        block_rows = [[(member_name(server, b["user_id"]), b["user_id"]), (e(b["attempted"]), b["attempted"]),
                       (pacific(b["created_at"]), b["created_at"])] for b in blocks]
        add_term = (f'<form class="inline" method="post" action="/s/{server.id}/term">{self.hidden(csrf, action="add")}'
                    '<input class="text" name="term" placeholder="Word or phrase" maxlength="60" required>'
                    f'{select("list", [("block", "Block it"), ("allow", "Allow it")], "block")}<button>Add</button></form>')
        tester = (f'<form class="inline" method="get" action="/s/{server.id}/renames">'
                  f'<input class="text" name="try" placeholder="Try a name" maxlength="40" value="{e(request.query.get("try", ""))}">'
                  '<button class="plain">Check</button></form>')
        tried = request.query.get("try", "").strip()
        verdict = ""
        if tried:
            lists = namefilter.TermLists({t["term"] for t in terms if t["list"] == "block"},
                                         {t["term"] for t in terms if t["list"] == "allow"})
            v = namefilter.check(tried, lists, [m.display_name for m in server.members])
            verdict = ('<div class="box">Allowed.</div>' if v.ok else
                       f'<div class="box bad">Blocked: {e(v.reason)}{f" ({e(v.term)})" if v.term else ""}</div>')
        return (self.settings_form(server, "renames", settings, csrf)
                + "<h2>Active renames</h2>" + table("renames", [("Member", None), ("Name", None), ("By", None),
                                                               ("Ends (Pacific)", None), ("", None)], rows,
                                                    "No active renames.", search=False)
                + "<h2>Name filter</h2><p class='muted'>Built in: the LDNOOBW English list plus MCP's own, with "
                  "leetspeak and lookalike letters undone. Add words to block, or allow ordinary words it blocks by "
                  "mistake.</p>" + tester + verdict + add_term
                + table("terms", [("Term", "text"), ("List", "text"), ("", None)], term_rows, "No extra terms.")
                + "<h2>Recent blocked names</h2>" + table("blocks", [("Member", None), ("Tried", None), ("When (Pacific)", None)],
                                                          block_rows, "None.", search=False))

    async def tab_settings(self, server, member, csrf, request) -> str:
        settings = await self.bot.db.get_settings(server.id)
        return (self.settings_form(server, "settings", settings, csrf, member)
                + '<p class="muted">The bot token, Discord login secret and Gemini key are set in the container\'s '
                  'environment, never here.</p>')

    async def tab_audit(self, server, member, csrf, request) -> str:
        try:
            pg = max(0, int(request.query.get("page", "0")))
        except ValueError:
            pg = 0
        rows = await self.bot.db.audit_page(server.id, AUDIT_PAGE_SIZE + 1, pg * AUDIT_PAGE_SIZE)
        more = len(rows) > AUDIT_PAGE_SIZE
        cells = [[(pacific(r["created_at"]), r["created_at"]), (member_name(server, r["actor_id"]), ""),
                  (e(r["action"]), r["action"]), (e(r["target"] or ""), ""), (e(r["details"] or ""), "")]
                 for r in rows[:AUDIT_PAGE_SIZE]]
        pager = '<div class="pager">'
        if pg:
            pager += f'<a class="btn plain" href="/s/{server.id}/audit?page={pg - 1}">Newer</a>'
        if more:
            pager += f'<a class="btn plain" href="/s/{server.id}/audit?page={pg + 1}">Older</a>'
        pager += "</div>"
        return table("audit", [("When (Pacific)", None), ("Who", None), ("Action", None), ("Target", None),
                               ("Details", None)], cells, "Nothing logged yet.", search=False) + pager

    # ---- actions ----
    async def log(self, server, member, action: str, target: str = "", details: str = "") -> None:
        await audit(self.bot, server, member, action, target, (details + VIA).strip())

    async def save_section(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        section = request.match_info["section"]
        if section not in SECTIONS:
            raise web.HTTPNotFound()
        db = self.bot.db
        current = await db.get_settings(server.id)
        changed, problems = [], []
        for key, label, _, kind in SECTIONS[section]:
            if key == "admin_role_id" and not member.guild_permissions.administrator:
                continue
            try:
                value = parse_value(server, kind, form.get(key))
            except ValueError as exc:
                problems.append(f"{label}: {exc}")
                continue
            if value != current[key]:
                await db.set_setting(server.id, key, value)
                changed.append(label)
        after = await db.get_settings(server.id)
        for on, where, what in (("welcome_enabled", "welcome_channel_id", "welcomes"),
                                ("report_enabled", "report_channel_id", "the report"),
                                ("game_enabled", "game_channel_id", "the game")):
            if on in after and after[on] and not after[where] and any(k == on for k, *_ in SECTIONS[section]):
                problems.append(f"Pick a channel, or {what} have nowhere to go.")
        if changed:
            await self.log(server, member, f"Settings changed: {section}", details=", ".join(changed))
        msg = ("Saved: " + ", ".join(changed) + ".") if changed else "Nothing changed."
        if problems:
            raise self._back(server, section, msg + " Not saved: " + " ".join(problems), bad=True)
        raise self._back(server, section, msg)

    async def save_ranks(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        db = self.bot.db
        ranks = await db.list_ranks(server.id)
        seen: dict[int, int] = {}
        problems, changed, new_roles = [], [], []
        for r in ranks:
            n = r["rank_number"]
            fields: dict[str, Any] = {}
            raw_role = str(form.get(f"role_{n}", "")).strip()
            try:
                role_id = parse_value(server, "role", raw_role)
            except ValueError as exc:
                problems.append(f"Rank {n}: {exc}")
                continue
            if role_id is not None and role_id in seen:
                problems.append(f"Rank {n} uses the same role as Rank {seen[role_id]}.")
                continue
            if role_id is not None:
                seen[role_id] = n
            fields["role_id"] = role_id
            for k in ("min_messages", "min_xp", "min_energy", "min_wins", "weekly_upkeep"):
                try:
                    fields[k] = parse_value(server, "int:0:1000000", form.get(f"{k}_{n}"))
                except ValueError as exc:
                    problems.append(f"Rank {n}: {exc}")
            if any(r[k] != v for k, v in fields.items()):
                if role_id and role_id != r["role_id"]:
                    new_roles.append(server.get_role(role_id))
                await db.upsert_rank(server.id, n, **fields)
                changed.append(f"Rank {n}")
        if changed:
            await self.log(server, member, "Ranks updated", details=", ".join(changed))
        warnings = hierarchy_warnings(server, new_roles) if new_roles else []
        msg = ("Saved " + ", ".join(changed) + ".") if changed else "Nothing changed."
        if problems or warnings:
            raise self._back(server, "ranks", " ".join([msg, *problems, *warnings]), bad=bool(problems))
        raise self._back(server, "ranks", msg)

    async def add_rank(self, request: web.Request) -> web.StreamResponse:
        server, member, _ = await self._post(request)
        ranks = await self.bot.db.list_ranks(server.id)
        n = (ranks[-1]["rank_number"] + 1) if ranks else 1
        last = ranks[-1] if ranks else None
        await self.bot.db.upsert_rank(server.id, n, min_energy=(last["min_energy"] * 2 if last else 0),
                                      weekly_upkeep=(last["weekly_upkeep"] if last else 0))
        await self.log(server, member, "Rank added", f"Rank {n}")
        raise self._back(server, "ranks", f"Added Rank {n}. Pick its Discord role and requirements, then save.")

    async def remove_rank(self, request: web.Request) -> web.StreamResponse:
        server, member, _ = await self._post(request)
        db = self.bot.db
        ranks = await db.list_ranks(server.id)
        if len(ranks) <= 1:
            raise self._back(server, "ranks", "There must be at least one rank.", bad=True)
        n = ranks[-1]["rank_number"]
        holders = [m for m in await db.list_members(server.id) if m["current_rank"] == n]
        if holders:
            raise self._back(server, "ranks", f"{len(holders)} member(s) hold Rank {n}. Move them first.", bad=True)
        await db.remove_rank(server.id, n)
        await self.log(server, member, "Rank removed", f"Rank {n}")
        raise self._back(server, "ranks", f"Removed Rank {n}.")

    async def member_action(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        db = self.bot.db
        try:
            uid = int(str(form.get("user_id", "")))
            value = int(str(form.get("value", "")))
        except ValueError:
            raise self._back(server, "members", "Pick a member and enter a number.", bad=True)
        target = server.get_member(uid)
        if target is None or target.bot:
            raise self._back(server, "members", "That member isn't in the server.", bad=True)
        action = form.get("action")
        if action == "rank":
            if await db.get_rank(server.id, value) is None:
                raise self._back(server, "members", f"There is no Rank {value}.", bad=True)
            await db.ensure_member(server.id, uid)
            warnings = await self.bot.engine.set_rank(target, value, "manual", actor=member)
            msg = f"{target.display_name} is now Rank {value}." + (" " + " ".join(warnings) if warnings else "")
            raise self._back(server, "members", msg, bad=bool(warnings))
        if action == "hold":
            if not 0 <= value <= 365:
                raise self._back(server, "members", "A hold is 0 to 365 days.", bad=True)
            await db.ensure_member(server.id, uid)
            until = (datetime.now(timezone.utc) + timedelta(days=value)).isoformat(timespec="seconds") if value else None
            await db.set_hold(server.id, uid, until)
            await self.log(server, member, "Upkeep hold", target.mention, f"{value} days" if value else "cleared")
            raise self._back(server, "members", f"Hold for {target.display_name}: " + (f"{value} days." if value else "cleared."))
        if action == "shards":
            if value == 0 or abs(value) > 10000:
                raise self._back(server, "members", "Enter an amount from -10000 to 10000, not 0.", bad=True)
            balance = await db.change_shards(server.id, uid, value, "admin: web page")
            if balance < 0:
                raise self._back(server, "members", f"{target.display_name} doesn't have that many shards.", bad=True)
            await self.log(server, member, "Cipher Shards adjusted", target.mention, f"{value:+}, balance {balance}")
            raise self._back(server, "members", f"{target.display_name} now has {balance} Cipher Shards.")
        raise web.HTTPBadRequest()

    async def save_weights(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        stored = await self.bot.db.get_xp_weights(server.id)
        problems = []
        for key in grid.DEFAULT_WEIGHTS:
            try:
                stored[key] = parse_value(server, "int:0:10000", form.get(key))
            except ValueError as exc:
                problems.append(f"{key}: {exc}")
        if problems:
            raise self._back(server, "activity", " ".join(problems), bad=True)
        for key in ("voice_minutes_per_xp", "stream_minutes_per_xp"):
            if stored[key] == 0:
                raise self._back(server, "activity", "Minutes per point can't be 0.", bad=True)
        await self.bot.db.set_setting(server.id, "xp_weights", json.dumps(stored))
        await self.log(server, member, "XP weights changed", details=json.dumps(stored))
        raise self._back(server, "activity", "Weights saved.")

    async def channel_flag(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        flag, tab = form.get("flag"), form.get("tab")
        if flag not in ("excluded_from_xp", "excluded_from_report") or tab not in ("activity", "telemetry"):
            raise web.HTTPBadRequest()
        raw = str(form.get("channel_id", ""))
        if not raw.isdigit():
            raise self._back(server, tab, "Pick a channel.", bad=True)
        cid, on = int(raw), form.get("value") == "1"
        if on and server.get_channel(cid) is None:
            raise self._back(server, tab, "That channel isn't in the server.", bad=True)
        await self.bot.db.set_channel_flag(server.id, cid, flag, on)
        what = "XP" if flag == "excluded_from_xp" else "the report"
        await self.log(server, member, f"{'Excluded from' if on else 'Included in'} {what}", f"<#{cid}>")
        raise self._back(server, tab, "Saved.")

    async def watch_action(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        db = self.bot.db
        if form.get("action") == "remove":
            raw = str(form.get("watch_id", ""))
            if raw.isdigit() and await db.remove_watch(server.id, int(raw)):
                await self.log(server, member, "Sector watch removed", f"#{raw}")
            raise self._back(server, "telemetry", "Watch removed.")
        raw, kind = str(form.get("target_id", "")), form.get("kind")
        if not raw.isdigit() or server.get_channel(int(raw)) is None or kind not in WATCH_KINDS:
            raise self._back(server, "telemetry", "Pick a channel or category and what to count.", bad=True)
        try:
            await db.add_watch(server.id, int(raw), kind)
        except Exception:
            raise self._back(server, "telemetry", "That watch already exists.", bad=True)
        await self.log(server, member, "Sector watch added", f"<#{raw}>", kind)
        raise self._back(server, "telemetry", "Watch added.")

    async def word_action(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        db = self.bot.db
        word = rules.normalize(str(form.get("word", "")))
        if form.get("action") == "remove":
            if await db.remove_word(server.id, word):
                await self.log(server, member, "Decrypt word removed", word)
            raise self._back(server, "game", f"Removed {word}.")
        problem = rules.valid_word(str(form.get("word", "")))
        clue = " ".join(str(form.get("clue", "")).split())[:100] or None
        if problem:
            raise self._back(server, "game", problem, bad=True)
        if clue and word in rules.normalize(clue):
            raise self._back(server, "game", "The clue gives the word away.", bad=True)
        if not await db.seed_words(server.id, [(word, clue)]):
            raise self._back(server, "game", f"{word} is already on the list.", bad=True)
        await self.log(server, member, "Decrypt word added", word)
        raise self._back(server, "game", f"Added {word}.")

    async def term_action(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        term = " ".join(str(form.get("term", "")).split()).casefold()[:60]
        list_name = form.get("list")
        if list_name not in ("block", "allow") or len(term) < 2:
            raise self._back(server, "renames", "Enter a word or phrase of 2 or more characters.", bad=True)
        if form.get("action") == "remove":
            await self.bot.db.remove_filter_term(server.id, term, list_name)
            await self.log(server, member, f"Name filter: removed from {list_name} list")
            raise self._back(server, "renames", "Removed.")
        await self.bot.db.add_filter_term(server.id, term, list_name)
        await self.log(server, member, f"Name filter: added to {list_name} list",
                       details=term if list_name == "allow" else f"{len(term)} characters")
        raise self._back(server, "renames", "Added.")

    async def end_rename(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        raw = str(form.get("rename_id", ""))
        rename = await self.bot.db.get_rename(int(raw)) if raw.isdigit() else None
        cog = self.bot.get_cog("Rename")
        if rename is None or rename["server_id"] != server.id or rename["ended_at"] or cog is None:
            raise self._back(server, "renames", "That rename has already ended.", bad=True)
        await cog.end(server, rename, "ended by an admin")
        await self.log(server, member, "Rename ended", f"<@{rename['target_id']}>")
        raise self._back(server, "renames", "Rename ended and the old name restored.")

    async def run_action(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        action = form.get("action")
        if action == "report_test":
            cog = self.bot.get_cog("Telemetry")
            result = await cog.post(server, test=True) if cog else "The Telemetry module isn't loaded."
            raise self._back(server, "telemetry", result)
        if action == "welcome_test":
            cog = self.bot.get_cog("Welcome")
            settings = await self.bot.db.get_settings(server.id)
            channel = server.get_channel(settings["audit_channel_id"]) if settings["audit_channel_id"] else None
            if cog is None or channel is None:
                raise self._back(server, "welcome", "Set an audit channel first: the test is posted there.", bad=True)
            await cog.send_welcome(member, channel=channel, test=True)
            raise self._back(server, "welcome", f"Posted a test welcome in #{channel.name}, with you as the new member.")
        if action == "game_start":
            cog = self.bot.get_cog("Decrypt")
            result = await cog.start_round(server, force=True) if cog else "The game module isn't loaded."
            await self.log(server, member, "Decrypt the Grid started by hand", details=result)
            raise self._back(server, "game", result)
        raise web.HTTPBadRequest()
