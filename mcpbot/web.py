"""The admin web page: every MCP setting, with Discord login.

It runs inside the bot (aiohttp comes with discord.py), so it shares the database, Discord's member cache and the
same rules as the /mcp commands. Login is Discord OAuth2 with only the `identify` scope: Discord says who the
person is, and every request checks them again in the server. Members with the Administrator permission get in,
and so does anyone holding the MCP admin role picked under Settings, General. Only Administrators can change that role.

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
import random
import re
import secrets
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock_time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode

import aiohttp
import discord
from aiohttp import web

from . import decrypt as rules
from . import glitch as glitch_rules
from . import heist as heist_rules
from . import surge as surge_rules
from . import trivia as trivia_rules
from . import diskcheck as disk_rules
from . import auditlog, forget, grid, home, legal, namefilter, posttext, rankbonus, slash, thoughts, webai, webbarcodes, webbell, webevents, webraid, webstats
from .common import (DEFAULT_WELCOME, SERVER_PAGE_HELP, WELCOME_PLACEHOLDERS, BotError, audit, hierarchy_warnings, is_admin,
                     rank_role_name, rank_roles, render_welcome, request_channel)
from .cogs.decrypt import results_embed, round_embed
from .cogs.diskcheck import round_post as disk_post
from .cogs.glitch import glitch_embed
from .cogs.heist import crack_time as heist_crack_time
from .cogs.heist import current_open as heist_current_open
from .cogs.heist import planned_crack as heist_planned_crack
from .cogs.heist import vault_embed
from .cogs.recognizer import quiz_embed
from .cogs.surge import days_of as surge_days_of, steps_of as surge_steps_of, surge_embed
from .cogs.trivia import round_embed as trivia_embed
from .cogs.rewards import shop_embed
from . import rewards as reward_rules
from .rewards import on_sale
from .telemetry import REPORT_HOUR, WATCH_PART_LABELS, WATCH_PARTS, parse_thresholds, watch_label, watch_parts, watch_rows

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
LOGS_CSS = """
.ltools{display:flex;flex-direction:column;gap:12px;margin:0 0 18px}
.lsearch{display:flex;flex-wrap:wrap;gap:8px;align-items:center} .lsearch input.text{flex:1;min-width:0;max-width:520px}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{display:inline-flex;align-items:center;gap:8px;min-height:36px;padding:0 12px;border:1px solid var(--edge);border-radius:18px;color:var(--sub);font:600 13px var(--bfont);text-decoration:none}
.chip.on{border-color:var(--accent);color:#fff;background:var(--on)} .chip:hover{color:#fff} .chip .muted{font-weight:500}
.tg{width:9px;height:9px;border-radius:50%;display:inline-block;flex:none}
.tagpill{display:inline-flex;align-items:center;gap:7px;white-space:nowrap;font-size:14px}
.tg-security{background:#e24d8b}.tg-ranks{background:#338ced}.tg-energy{background:#d28e05}.tg-settings{background:#9887ef}
.tg-games{background:#00a888}.tg-rewards{background:#e76624}.tg-events{background:#4fb9d9}.tg-other{background:#5A616C}
"""
# Rank band colours on the dashboard (background, text), Rank 1 first; higher ranks reuse the last.
RANK_RAMP = (
    ("#1A1D22", "#FFFFFF"), ("#24282F", "#FFFFFF"), ("#30353D", "#FFFFFF"), ("#3E444E", "#FFFFFF"),
    ("#555C67", "#FFFFFF"), ("#727A86", "#FFFFFF"), ("#959DA8", "#0B0C0E"), ("#B8BFC8", "#0B0C0E"),
    ("#D7DCE2", "#0B0C0E"), ("#F3F5F8", "#0B0C0E"),
)
TABS = (("dashboard", "Dashboard"), ("stats", "Overview"), ("stats_messages", "Messages"), ("stats_voice", "Voice"),
        ("stats_media", "Media"), ("stats_emoji", "Emoji"), ("stats_channels", "Channels"), ("stats_members", "Members"),
        ("stats_games", "Games"), ("ranks", "Ranks"), ("members", "Members"), ("activity", "Energy"),
        ("telemetry", "Telemetry"), ("game", "Decrypt the Grid"), ("glitch", "Glitch Hunt"), ("surge", "Energy Surge"),
        ("heist", "Data Heist"), ("recognizer", "Recognizer Patrol"), ("trivia", "Grid Trivia"), ("diskcheck", "Disc Check"), ("raid", "Firewall Breach"), ("welcome", "Welcome"), ("status", "Bot status"), ("rewards", "Rewards"),
        ("commands", "Commands"), ("settings", "General"), ("audit", "Logs"), ("audit_ai", "AI Usage"), ("audit_barcodes", "Barcodes"),
        ("events_calendar", "Calendar"), ("events", "Events"), ("events_games", "Games"),
        ("events_settings", "Settings"))
# The top bar: (key, label, pages under it). A group's link opens its first page, which shows a sub tab bar.
NAV = (("dashboard", "Dashboard", ()),
       ("stats", "Stats", ("stats", "stats_messages", "stats_voice", "stats_media", "stats_emoji", "stats_channels",
                           "stats_members", "stats_games")),
       ("members", "Members", ()), ("games", "Games", ("game", "glitch", "surge", "heist", "recognizer", "trivia",
                                                                     "diskcheck", "raid")),
       ("events", "Events", ("events_calendar", "events", "events_games", "events_settings")),
       ("config", "Settings", ("ranks", "activity", "telemetry", "welcome", "status", "rewards", "commands", "settings")),
       ("audit", "Audit", ("audit", "audit_ai", "audit_barcodes")))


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
:root{color-scheme:dark;--bg:#08090B;--sheen:rgba(190,205,225,.07);--panel:#101215;--panel2:#16191D;--line:#262A31;--rule:#1D2026;
--edge:#3A404A;--ink:#F2F4F7;--sub:#C4CAD3;--muted:#8C939E;--accent:#D6DEE8;--glow:rgba(214,222,232,.28);--link:#DCE6F2;
--field:#060708;--on:rgba(214,222,232,.07);--warn:#B8735A;--warnink:#F0C4B2;--btnink:#0B0C0E;
--metal:linear-gradient(180deg,#FFFFFF 0%,#D9DEE5 38%,#8F98A4 52%,#C9D0D9 70%,#F4F6F9 100%);
--hfont:'Sora',system-ui,sans-serif;--bfont:'Manrope',system-ui,sans-serif}
*{box-sizing:border-box}
body{margin:0;font:16px/1.55 var(--bfont);background:var(--bg) radial-gradient(1200px 600px at 70% -10%,var(--sheen),transparent 60%) no-repeat;color:var(--ink);min-height:100vh}
a{color:var(--link)} a:hover{color:#fff}
:focus-visible{outline:2px solid #fff;outline-offset:2px}
header.top{background:linear-gradient(180deg,var(--panel2),var(--panel));border-bottom:1px solid var(--line);box-shadow:inset 0 -1px 0 rgba(255,255,255,.03),0 10px 30px rgba(0,0,0,.35)}
.wrap{max-width:1840px;margin:0 auto;padding-left:clamp(16px,3.5vw,64px);padding-right:clamp(16px,3.5vw,64px)}
.bar{display:flex;flex-wrap:wrap;gap:16px;align-items:center;justify-content:space-between;padding-top:18px;padding-bottom:14px}
.brand .logo{flex:none;border-radius:50%;filter:drop-shadow(0 0 8px rgba(255,190,70,.25))}
.brand{display:flex;align-items:center;gap:12px;text-decoration:none;color:var(--ink)}
.brand b{display:block;font:600 19px var(--hfont);letter-spacing:-.01em;color:#fff}
.brand>span>span{font-size:14px;color:var(--muted)}
.who{display:flex;align-items:center;gap:14px;color:var(--sub)}
nav.tabs{display:flex;gap:4px;overflow-x:auto;margin:0 -4px}
nav.tabs a{flex:none;white-space:nowrap;display:flex;align-items:center;gap:8px;min-height:48px;padding:0 10px;color:var(--muted);text-decoration:none;font-weight:500;border-radius:8px 8px 0 0}
nav.tabs a::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--edge)}
nav.tabs a:hover{color:var(--ink)} nav.tabs a.active{background:linear-gradient(180deg,transparent,var(--on));color:var(--ink);box-shadow:inset 0 -2px 0 var(--accent)}
nav.tabs a.active::before{background:var(--accent);box-shadow:0 0 8px var(--glow)}
.brand .short,.menubtn,nav.mnav{display:none}
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.burger,.burger::before,.burger::after{display:block;width:18px;height:2px;border-radius:1px;background:currentColor;transition:transform .2s,opacity .2s}
.burger{position:relative} .burger::before,.burger::after{content:"";position:absolute;left:0} .burger::before{top:-6px} .burger::after{top:6px}
.menubtn[aria-expanded=true] .burger{background:transparent}
.menubtn[aria-expanded=true] .burger::before{transform:translateY(6px) rotate(45deg)} .menubtn[aria-expanded=true] .burger::after{transform:translateY(-6px) rotate(-45deg)}
nav.mnav .mhead{padding:4px 4px 14px;border-bottom:1px solid var(--rule);margin-bottom:8px} nav.mnav .mhead b{display:block;font:600 17px var(--hfont);color:#fff}
nav.mnav .mhead span{font-size:14px;color:var(--muted)}
nav.mnav a{display:flex;align-items:center;min-height:44px;padding:0 12px;border-radius:8px;color:var(--sub);text-decoration:none;font-weight:500}
nav.mnav a:hover{color:var(--ink);background:rgba(255,255,255,.04)}
nav.mnav a.active{background:var(--metal);color:var(--btnink);font-weight:600;box-shadow:inset 0 1px 0 rgba(255,255,255,.5),0 2px 8px rgba(0,0,0,.4)}
nav.mnav a.mtop{color:var(--ink);font-weight:600} nav.mnav a.mtop.active{color:var(--btnink)}
nav.mnav summary{display:flex;align-items:center;justify-content:space-between;min-height:44px;padding:0 12px;border-radius:8px;color:var(--ink);font-weight:600;cursor:pointer;list-style:none}
nav.mnav summary::-webkit-details-marker{display:none}
nav.mnav summary::after{content:"";width:8px;height:8px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:translateY(-2px) rotate(45deg);transition:transform .2s}
nav.mnav details[open]>summary::after{transform:translateY(2px) rotate(-135deg)}
nav.mnav summary:hover{background:rgba(255,255,255,.04)}
nav.mnav details.mgrp{margin:2px 0} nav.mnav details[open]{padding-bottom:6px}
nav.mnav .mgrp a{margin-left:12px;padding-left:16px;min-height:42px;border-left:1px solid var(--rule);border-radius:0 8px 8px 0}
main{padding-top:36px;padding-bottom:72px}
nav.subtabs{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;margin:0 0 22px;padding:4px;width:max-content;max-width:100%;
background:var(--field);border:1px solid var(--line);border-radius:12px;box-shadow:inset 0 2px 4px rgba(0,0,0,.4)}
nav.subtabs::-webkit-scrollbar{display:none}
nav.subtabs.views{margin:-6px 0 20px;padding:3px;border-radius:10px} nav.subtabs.views a{min-height:36px;font-size:14px;padding:0 16px}
nav.subtabs a{flex:none;white-space:nowrap;display:flex;align-items:center;min-height:40px;padding:0 14px;border-radius:9px;color:var(--muted);text-decoration:none;font-weight:600;font-size:15px}
nav.subtabs a:hover{color:var(--ink)}
nav.subtabs a.active{background:var(--metal);color:var(--btnink);box-shadow:inset 0 1px 0 rgba(255,255,255,.5),0 2px 8px rgba(0,0,0,.4)}
td form.inline{flex-wrap:nowrap} td select{min-width:0}
h1,h2{font-family:var(--hfont);font-weight:600;letter-spacing:-.01em;background:var(--metal);-webkit-background-clip:text;background-clip:text;color:transparent}
h1{font-size:clamp(28px,3.6vw,40px);line-height:1.15;margin:0 0 10px}
h2{font-size:21px;line-height:1.2;margin:40px 0 14px}
.muted{color:var(--muted)} .sub{color:var(--sub);max-width:680px;margin:0 0 24px}
table,form.settings,.panel{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:10px;box-shadow:inset 0 1px 0 rgba(255,255,255,.06),0 12px 32px rgba(0,0,0,.35)}
table{border-collapse:collapse;width:100%;margin:8px 0 24px;overflow:hidden}
th,td{padding:11px 14px;text-align:left;vertical-align:middle;border-bottom:1px solid var(--rule)}
tr:last-child td{border-bottom:0}
th{font-weight:600;font-size:12px;letter-spacing:.04em;text-transform:uppercase;color:var(--muted);white-space:nowrap;background:rgba(255,255,255,.03)}
th[data-type]{cursor:pointer;user-select:none} th[data-type]:hover{color:#fff}
.box{background:var(--panel2);border:1px solid var(--accent);border-radius:8px;color:var(--ink);padding:12px 16px;margin:0 0 20px}
.box.bad{background:#2A1410;border-color:var(--warn);color:var(--warnink)}
button,a.btn{font:600 15px var(--bfont);min-height:44px;padding:0 18px;border-radius:8px;border:0;background:var(--metal);color:var(--btnink);cursor:pointer;display:inline-flex;align-items:center;text-decoration:none;
box-shadow:inset 0 1px 0 rgba(255,255,255,.5),inset 0 -1px 0 rgba(0,0,0,.25),0 2px 10px rgba(0,0,0,.4)}
button:hover,a.btn:hover{filter:brightness(1.12);color:var(--btnink)}
button.warn{background:transparent;border:1px solid var(--warn);color:var(--warnink);box-shadow:none} button.warn:hover{background:rgba(184,115,90,.18);filter:none}
button.plain,a.btn.plain{background:rgba(255,255,255,.02);border:1px solid var(--edge);color:var(--sub);box-shadow:none}
button.plain:hover,a.btn.plain:hover{border-color:var(--accent);color:var(--ink);background:rgba(255,255,255,.05);filter:none}
form.inline{display:inline-flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0}
select,input.text,input[type=number],textarea,input.search{min-height:44px;padding:0 12px;border-radius:8px;border:1px solid var(--edge);background:var(--field);color:var(--ink);font:16px var(--bfont);max-width:100%;box-shadow:inset 0 2px 4px rgba(0,0,0,.4)}
select:focus,input:focus,textarea:focus{border-color:var(--accent);outline:none;box-shadow:0 0 0 3px var(--glow)}
input[type=number]{width:110px} select,input.text{min-width:240px} .field select,.field input.text{min-width:0;width:100%;max-width:420px} input.search{width:100%;max-width:320px;margin:4px 0 8px}
textarea{width:100%;min-height:220px;padding:12px;line-height:1.5;resize:vertical}
input[type=checkbox]{width:22px;height:22px;accent-color:var(--accent)}
.switch{display:inline-flex;align-items:center;gap:8px;font-weight:600;margin-right:12px;cursor:pointer;color:var(--sub)} .switch:has(input:checked){color:var(--ink)}
.switch input[type=checkbox]{appearance:none;-webkit-appearance:none;position:relative;flex:none;width:42px;height:24px;margin:0;border-radius:12px;background:var(--field);border:1px solid var(--edge);box-shadow:inset 0 2px 4px rgba(0,0,0,.5);cursor:pointer;transition:background .15s,border-color .15s}
.switch input[type=checkbox]::after{content:"";position:absolute;top:3px;left:3px;width:16px;height:16px;border-radius:50%;background:#5A616C;box-shadow:0 1px 3px rgba(0,0,0,.5);transition:transform .15s,background .15s}
.switch input[type=checkbox]:checked{background:var(--metal);border-color:#C9D0D9;box-shadow:inset 0 1px 0 rgba(255,255,255,.5),0 0 8px var(--glow)}
.switch input[type=checkbox]:checked::after{transform:translateX(18px);background:#0B0C0E}
.switch input[type=checkbox]:focus-visible{outline:none;box-shadow:0 0 0 3px var(--glow)}
@media (prefers-reduced-motion:reduce){.switch input[type=checkbox],.switch input[type=checkbox]::after{transition:none}}
details.kinds{position:relative;display:inline-block;margin:0;min-width:240px;max-width:100%;text-align:left}
details.kinds summary{list-style:none;display:flex;align-items:center;justify-content:space-between;gap:10px;min-height:44px;padding:0 12px;border-radius:8px;border:1px solid var(--edge);background:var(--field);color:var(--ink);box-shadow:inset 0 2px 4px rgba(0,0,0,.4)}
details.kinds summary::-webkit-details-marker{display:none} details.kinds summary::after{content:"▾";color:var(--muted)}
details.kinds[open] summary,details.kinds summary:focus-visible{border-color:var(--accent);outline:none;box-shadow:0 0 0 3px var(--glow)}
.kmenu{position:absolute;z-index:20;left:0;right:0;top:calc(100% + 4px);padding:6px;border:1px solid var(--edge);border-radius:8px;background:var(--panel2);box-shadow:0 12px 32px rgba(0,0,0,.5)}
.kmenu label{display:flex;align-items:center;gap:10px;min-height:40px;padding:0 8px;border-radius:6px;cursor:pointer} .kmenu label:hover{background:rgba(255,255,255,.05)}
table#watches{overflow:visible}
table.commands th:first-child{width:32%} table.commands th:last-child{width:72px}
.days{display:flex;flex-wrap:wrap;gap:6px 16px}.days label{display:inline-flex;align-items:center;gap:6px}
form.settings{padding:4px 24px 22px;margin-bottom:24px}
.field{display:grid;grid-template-columns:minmax(200px,380px) minmax(0,1fr);gap:12px;align-items:center;padding:14px 0;border-top:1px solid var(--rule)}
.field:first-child,form.settings>input[type=hidden]+.field{border-top:0}
form.settings button{margin-top:16px}
code{background:rgba(255,255,255,.06);color:var(--link);padding:1px 6px;border-radius:4px}
details{margin:0 0 20px} summary{cursor:pointer;min-height:44px;padding:10px 0}
.tag{display:inline-block;padding:1px 8px;font-size:14px;font-weight:600;border:1px solid var(--edge);border-radius:4px;color:var(--accent)}
.tag.off{color:var(--muted)} .tag.warn{color:var(--warnink);border-color:var(--warn)}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:8px 0}
.pager{display:flex;gap:12px;align-items:center;margin:0 0 28px}
.spectrum{display:flex;gap:3px;height:92px;margin:18px 0 8px}
.spectrum div{min-width:0;overflow:hidden;border-radius:8px;display:flex;flex-direction:column;justify-content:space-between;padding:10px 8px;font-weight:600;font-size:13px;
box-shadow:inset 0 1px 0 rgba(255,255,255,.25),inset 0 -12px 18px rgba(0,0,0,.18)}
.spectrum strong{font:600 26px/1 var(--hfont)}
.spectrum div{container-type:inline-size} .spectrum span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.spectrum .short{display:none}
@container (max-width:84px){.spectrum .full{display:none} .spectrum .short{display:block}}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));border-top:1px solid var(--line);border-bottom:1px solid var(--line);margin:28px 0 0}
.stats div{padding:20px 20px 20px 0}
.stats strong{display:block;font:600 36px/1.1 var(--hfont);background:var(--metal);-webkit-background-clip:text;background-clip:text;color:transparent}
.stats span{color:var(--sub);font-size:15px}
.stats p.when{grid-column:1/-1;margin:16px 0 0;font-size:13px;font-weight:600;color:var(--muted)}
.stats+.stats{margin-top:0;border-top:0}
.split{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));gap:clamp(24px,3vw,56px);align-items:start}

.module{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;padding:9px 0;border-bottom:1px solid var(--rule)}
.module b{flex:1;font-weight:500} .module b a{color:#fff;text-decoration:none} .module b a:hover{text-decoration:underline}
.module.is-off b a{color:var(--sub)} .module .muted{font-size:14px}
.mgroup{margin:18px 0 2px;font-size:12px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.mgroup:first-of-type{margin-top:0}
.light{width:12px;height:12px;border-radius:50%;background:#0D0E10;border:2px solid #4A505A;flex:none}
.light.on{background:#fff;border-color:#fff;box-shadow:0 0 8px rgba(255,255,255,.35)}
.gcard{padding:14px 18px;margin:0 0 12px;background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:10px;box-shadow:inset 0 1px 0 rgba(255,255,255,.06)}
.gcard h3{margin:0 0 6px;font:600 16px/1.3 var(--hfont)} .gcard h3 a{color:#fff;text-decoration:none} .gcard h3 a:hover{text-decoration:underline}
.gcard p{margin:4px 0;color:var(--sub);font-size:15px} .gcard code{font-size:14px}
.gcard details{margin-top:6px} .gcard summary{cursor:pointer;color:var(--link)} .gcard ol{margin:8px 0 0;padding-left:22px} .gcard li{margin:0 0 8px}
.qtip{position:relative;display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;margin-left:8px;vertical-align:middle;border:1px solid var(--edge);border-radius:50%;font:600 12px/1 var(--bfont);letter-spacing:0;text-transform:none;color:var(--sub);-webkit-text-fill-color:var(--sub);background:rgba(255,255,255,.04);cursor:help}
.qtip:hover,.qtip:focus{color:#fff;-webkit-text-fill-color:#fff;border-color:var(--sub)}
.qtip::after{content:attr(data-tip);position:absolute;left:-10px;bottom:calc(100% + 8px);width:max-content;max-width:min(320px,80vw);padding:7px 10px;border-radius:6px;background:#1E2126;border:1px solid var(--line);box-shadow:0 8px 20px rgba(0,0,0,.45);font:500 13px/1.35 var(--bfont);color:var(--ink);-webkit-text-fill-color:var(--ink);white-space:normal;text-align:left;opacity:0;visibility:hidden;pointer-events:none;transition:opacity .12s,visibility .12s;z-index:5}
.qtip:hover::after,.qtip:focus::after{opacity:1;visibility:visible}
.qtip.down::after{bottom:auto;top:calc(100% + 8px)}
h1 .qtip{width:22px;height:22px;margin-left:12px;font-size:14px}
.subrow{display:flex;align-items:center;gap:12px;margin:0 0 22px} .subrow nav.subtabs{margin:0;min-width:0} .subrow .qtip{margin:0;flex:none}
.spoiler{display:inline-block;padding:0 6px;border-radius:4px;background:#2B2D31;color:transparent;cursor:pointer;user-select:none;transition:background .12s}
.spoiler:hover{background:#3A3C42} .spoiler:not(.shown) *{visibility:hidden}
.spoiler.shown{background:rgba(255,255,255,.08);color:inherit;user-select:text}
.rotator{position:relative} .rot-pane h2{padding-right:150px}
.rot-nav{display:none}
.rotator.live .rot-nav{position:absolute;top:34px;right:0;display:flex;flex-wrap:wrap;justify-content:flex-end;gap:6px}
.rotator.live .rot-pane{display:none} .rotator.live .rot-pane.on{display:block}
.rot-nav button{min-height:30px;padding:0 10px;font-size:13px;border-radius:6px}
.rot-nav button[aria-pressed=true]{background:#fff;color:var(--btnink);border-color:#fff}
.rot-bar{flex-basis:100%;height:2px;background:var(--rule);border-radius:2px;overflow:hidden}
.rot-bar i{display:block;height:100%;width:0;background:#fff}
.rotator:not(.live) .rot-pane h2{padding-right:0}
.panel{padding:24px}
.postedit{margin:16px 0 0} .postedit summary{display:flex;align-items:center;gap:10px;font-weight:600;color:var(--link)}
.cfield{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 10px} .cfield input.text{flex:1 1 180px} .postedit form{margin-top:8px} .postedit textarea{font:14px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;min-height:320px}
.postedit h3{margin:14px 0 8px;font-size:15px} .perr{color:var(--warnink);min-height:1.2em;margin:6px 0 0}
ul.chips{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:1fr 1fr;gap:6px 14px}
ul.chips li{display:flex;align-items:baseline;gap:8px;font-size:14px;color:var(--sub)}
button.chip{min-height:32px;padding:0 10px;font:600 13px ui-monospace,SFMono-Regular,Consolas,monospace;background:rgba(255,255,255,.04);border:1px solid var(--edge);color:var(--ink);box-shadow:none;flex:none}
button.chip:hover{border-color:var(--accent);filter:none;color:var(--ink)}
.pbtns{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
@media (max-width:700px){ul.chips{grid-template-columns:1fr}}
.discord{display:flex;gap:14px;padding:20px;background:#313338;border-radius:10px;color:#DBDEE1}
.discord .av{width:42px;height:42px;border-radius:50%;background:var(--metal);flex:none}
.dmsg{min-width:0;flex:1}
.embed{margin-top:6px;background:#2B2D31;border-left:4px solid;border-radius:4px;padding:12px 16px 14px;font:15px/1.4 system-ui,sans-serif;color:#DBDEE1;max-width:520px}
.embed .etitle{font-weight:700;color:#F2F3F5;margin-bottom:6px}
.embed .ef{margin-top:10px;min-width:0} .embed .ef>b{display:block;color:#F2F3F5;font-weight:700;margin-bottom:2px;font-size:14px}
.field:has(.places){grid-template-columns:1fr;gap:4px}
.places{display:grid;grid-template-columns:repeat(2,auto);gap:8px 16px;justify-content:start}
.places label{display:flex;align-items:center;gap:8px;white-space:nowrap} .places input{width:84px}
.embed .eimg{display:block;margin-top:12px;max-width:100%;border-radius:4px}
.embed .erow{display:flex;flex-wrap:wrap;gap:0 24px} .embed .erow .ef{flex:1 1 140px}
.embed pre{margin:4px 0 0;padding:8px 10px;background:#1E1F22;border:1px solid #1A1B1E;border-radius:4px;font:14px/1.3 ui-monospace,Consolas,monospace;white-space:pre-wrap;color:#DBDEE1}
.embed code{background:#1E1F22;color:#DBDEE1;font:13px ui-monospace,Consolas,monospace}
.embed .efoot{margin-top:12px;font-size:12px;color:#B5BAC1}
.dbtns{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px} .dbtn{display:inline-flex;align-items:center;min-height:32px;padding:0 16px;border-radius:4px;background:#5865F2;color:#fff;font:500 14px system-ui,sans-serif;white-space:nowrap}
.dbtn.danger{background:#DA373C}
.dselect{display:flex;justify-content:space-between;align-items:center;max-width:400px;min-height:40px;margin-top:8px;padding:0 12px;background:#1E1F22;border:1px solid #1A1B1E;border-radius:4px;color:#949BA4;font:15px system-ui,sans-serif}
.embed blockquote{margin:4px 0;padding-left:12px;border-left:4px solid #4E5058}
.mlist{display:flex;align-items:center;gap:12px;max-width:340px;padding:10px 14px;background:#2B2D31;border-radius:8px;font-family:system-ui,sans-serif}
.mlist .av{width:36px;height:36px;border-radius:50%;background:var(--metal);flex:none}
.mwho{min-width:0} .mwho b{color:#4FC3F7;font-weight:600} .mlist .app{margin-left:6px;padding:0 5px;border-radius:3px;background:#5865F2;color:#fff;font-size:11px;font-weight:700;vertical-align:1px}
.mlist .thought{color:#B5BAC1;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
textarea.thoughts{min-height:500px;white-space:pre;overflow-x:auto} .field:has(textarea.thoughts){grid-template-columns:1fr}
input[type=datetime-local]{width:100%;max-width:260px;min-height:44px;padding:0 12px;border-radius:8px;border:1px solid var(--edge);background:var(--field);color:var(--ink);font:16px var(--bfont);box-shadow:inset 0 2px 4px rgba(0,0,0,.4)}
.discord b{color:var(--accent)} .discord p{margin:4px 0 0;white-space:pre-line;font-family:system-ui,sans-serif}
@media (min-width:900px){nav.tabs{flex-wrap:wrap;overflow:visible}}
@media (min-width:1400px){
main>form.settings{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:56px;align-items:start}
main>form.settings .field{border-top:0;border-bottom:1px solid var(--rule);grid-template-columns:minmax(160px,280px) minmax(0,1fr)}
main>form.settings>button{grid-column:1/-1;justify-self:start}
}
@media (max-width:700px){
main{padding-top:24px;padding-bottom:48px} h2{margin-top:32px}
.bar{padding-top:12px;padding-bottom:8px;flex-wrap:nowrap;gap:10px} .who{gap:10px;font-size:0} .who button{font-size:14px;padding:0 12px}
.brand{gap:10px} .brand .logo{width:36px;height:36px} .brand b{font-size:18px} .brand>span>span{display:none}
.brand .long{display:none} .brand .short{display:inline}
nav.tabs{display:none} .who .menubtn{display:inline-flex;justify-content:center;width:44px;padding:0} .who:has(.menubtn)>form{display:none}
nav.mnav .mfoot{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:8px;padding:14px 4px 0 12px;border-top:1px solid var(--rule);color:var(--sub)}
nav.mnav:not([hidden]){display:block;max-height:calc(100vh - 72px);overflow-y:auto;overscroll-behavior:contain;padding:4px 0 14px}
nav.subtabs{width:auto;-webkit-mask-image:linear-gradient(90deg,#000 88%,transparent);mask-image:linear-gradient(90deg,#000 88%,transparent)}
.spectrum{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));height:auto}
.spectrum div{min-height:64px;padding:8px 6px;font-size:12px} .spectrum strong{font-size:20px}
.stats{grid-template-columns:repeat(2,minmax(0,1fr))} .stats div{padding:14px 12px 14px 0} .stats strong{font-size:28px}
.field{grid-template-columns:1fr;gap:8px} select,input.text,input.search{min-width:0;width:100%;max-width:none}
form.settings,.panel{padding-left:16px;padding-right:16px}
.discord{padding:14px;gap:10px} .discord .av{width:32px;height:32px} .embed{padding:10px 12px 12px}
form.inline{display:flex;width:100%} form.inline>*{flex:1 1 auto}
.rotator.live .rot-nav{position:static;justify-content:flex-start;margin-top:32px} .rotator.live .rot-pane h2{margin-top:12px;padding-right:0}
table.stack{background:none;border:0;box-shadow:none}
table.stack thead{display:none} table.stack,table.stack tbody{display:block}
table.stack tr{display:block;margin:0 0 12px;padding:8px 14px;background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:10px}
table.stack td{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:center;justify-content:space-between;padding:8px 0;text-align:right;border-bottom:1px solid var(--rule)}
table.stack td:last-child{border-bottom:0}
table.stack td::before{content:attr(data-l);color:var(--muted);font-size:13px;font-weight:600;text-align:left}
table.stack td[data-l=""]::before{display:none}
table.stack td:first-child{font-weight:600;color:#fff}
table.stack td form.inline,table.stack td select{width:auto} table.stack input[type=number]{width:120px}
}
"""

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
         '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Sora:wght@500;600;700&family=Manrope:wght@400;500;600;700&display=swap">')

JS = """
document.querySelectorAll('details.kinds').forEach(function(box){
  var face = box.querySelector('summary'), names = ['Images', 'Videos and links', 'Messages', 'Voice time'];
  box.addEventListener('change', function(){
    var on = Array.prototype.filter.call(box.querySelectorAll('input'), function(i){ return i.checked; });
    face.textContent = on.length === names.length ? 'All (images, videos, messages, voice)'
      : (on.map(function(i){ return names[Array.prototype.indexOf.call(box.querySelectorAll('input'), i)]; }).join(', ') || 'Nothing');
  });
});
document.addEventListener('click', function(ev){
  document.querySelectorAll('details.kinds[open]').forEach(function(box){ if (!box.contains(ev.target)) box.open = false; });
});
document.querySelectorAll('details.postedit form').forEach(function(form){
  var box = form.querySelector('textarea'), err = form.querySelector('.perr');
  var drawn = form.closest('details').parentNode.querySelector('.drawn'), timer = null, asked = 0;
  function refresh(){
    var mine = ++asked, data = new FormData(form);
    data.delete('action');
    fetch(form.dataset.preview, {method: 'POST', body: data, credentials: 'same-origin'})
      .then(function(r){ return r.ok ? r.json() : null; })
      .then(function(j){
        if (!j || mine !== asked) return;
        if (drawn) drawn.innerHTML = j.html;
        err.textContent = j.problems.length ? j.problems.join(' ') : '';
      }).catch(function(){});
  }
  box.addEventListener('input', function(){ clearTimeout(timer); timer = setTimeout(refresh, 350); });
  form.querySelectorAll('button.chip').forEach(function(chip){
    chip.addEventListener('click', function(){
      var text = chip.dataset.insert, a = box.selectionStart, b = box.selectionEnd;
      box.value = box.value.slice(0, a) + text + box.value.slice(b);
      box.focus(); box.selectionStart = box.selectionEnd = a + text.length;
      box.dispatchEvent(new Event('input'));
    });
  });
});
document.querySelectorAll('.spoiler').forEach(function(sp){
  function flip(){ var on = sp.classList.toggle('shown'); sp.setAttribute('aria-expanded', on ? 'true' : 'false'); }
  sp.addEventListener('click', flip);
  sp.addEventListener('keydown', function(ev){ if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); flip(); } });
});
document.querySelectorAll('.rotator').forEach(function(rot){
  var panes = rot.querySelectorAll('.rot-pane'), buttons = rot.querySelectorAll('.rot-nav button');
  var bar = rot.querySelector('.rot-bar i'), every = (parseInt(rot.dataset.every, 10) || 30) * 1000;
  var still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var at = 0, timer = null;
  function show(i){
    at = (i + panes.length) % panes.length;
    panes.forEach(function(p, n){ p.classList.toggle('on', n === at); });
    buttons.forEach(function(b, n){ b.setAttribute('aria-pressed', n === at ? 'true' : 'false'); });
    if (bar && !still) {
      bar.style.transition = 'none'; bar.style.width = '0';
      void bar.offsetWidth;
      bar.style.transition = 'width ' + every + 'ms linear'; bar.style.width = '100%';
    }
    clearTimeout(timer); timer = setTimeout(function(){ show(at + 1); }, every);
  }
  buttons.forEach(function(b){ b.addEventListener('click', function(){ show(parseInt(b.dataset.i, 10)); }); });
  rot.classList.add('live');
  show(0);
});
document.querySelectorAll('table').forEach(function(t){
  var heads = t.tHead ? Array.prototype.map.call(t.tHead.rows[0].cells, function(c){ return c.textContent.trim(); }) : [];
  if (heads.length < 4 || t.classList.contains('keep')) return;
  t.classList.add('stack');
  Array.prototype.forEach.call(t.tBodies[0] ? t.tBodies[0].rows : [], function(tr){
    var i = 0;
    Array.prototype.forEach.call(tr.cells, function(td){ td.dataset.l = td.colSpan > 1 ? '' : (heads[i] || ''); i += td.colSpan; });
  });
});
document.querySelectorAll('nav.tabs a.active, nav.subtabs a.active').forEach(function(on){
  var bar = on.parentNode;
  var x = on.offsetLeft - bar.offsetLeft;
  if (x + on.offsetWidth > bar.clientWidth - 24) bar.scrollLeft = x - 16;
});
(function(){
  var btn = document.querySelector('.menubtn'), menu = document.getElementById('mnav');
  if (!btn || !menu) return;
  function set(open){ menu.hidden = !open; btn.setAttribute('aria-expanded', open ? 'true' : 'false'); }
  btn.addEventListener('click', function(){ set(menu.hidden); });
  document.addEventListener('keydown', function(ev){ if (ev.key === 'Escape' && !menu.hidden){ set(false); btn.focus(); } });
  document.addEventListener('click', function(ev){ if (!menu.hidden && !menu.contains(ev.target) && !btn.contains(ev.target)) set(false); });
  window.matchMedia('(min-width:701px)').addEventListener('change', function(m){ if (m.matches) set(false); });
})();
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
CSS += webevents.CSS    # the Events tab (Calendar, Events, Settings)
JS += webevents.JS
CSS += webbell.CSS      # the header bell for requests waiting on an admin
JS += webbell.JS

CSS += """
.tipname{display:flex;align-items:center;gap:10px} .tipname .qtip{margin:0}
.roundtimes{margin:18px 0 6px} .roundtimes .ohead h3{display:flex;align-items:center;gap:10px}
.roundtimes .rem:first-child{border-top:0} .roundtimes .rem{gap:6px 12px} .roundtimes input[type=time]{width:140px}
.roundtimes .rlen{font-size:14px} .sched{margin-top:14px} .sched td,.sched th{padding:8px 10px}
.sched td:nth-child(-n+2){white-space:nowrap}
"""
JS += r"""
(function(){
var card=document.querySelector('.roundtimes'); if(!card)return;
function fmt(m){m=((m%1440)+1440)%1440;var h=Math.floor(m/60),mm=m%60,ap=h<12?'AM':'PM';h=h%12||12;return h+':'+(mm<10?'0':'')+mm+' '+ap;}
function dur(m){var h=Math.floor(m/60),r=m%60;if(!h)return r+' minute'+(r!==1?'s':'');if(!r)return h+' hour'+(h!==1?'s':'');
 if(r===30)return h+'\u00bd hours';return h+' hour'+(h!==1?'s':'')+' '+r+' minute'+(r!==1?'s':'');}
function esc(t){var d=document.createElement('div');d.textContent=t;return d.innerHTML;}
function draw(){var on=[];card.querySelectorAll('.rems .rem').forEach(function(r){var t=r.querySelector('input[type=time]').value,
 c=r.querySelector('input[type=checkbox]').checked,l=r.querySelector('.rlen');l.textContent='';
 if(c&&/^\d\d:\d\d$/.test(t)){var p=t.split(':'),m=+p[0]*60+ +p[1];if(!on.some(function(x){return x.m===m;}))on.push({m:m,l:l});}});
 on.sort(function(a,b){return a.m-b.m;});var sel=document.querySelector('select[name=decrypt_hint_mode]'),mode=sel?sel.value:'spread',body='';
 on.forEach(function(x,i){var nxt=on.length>1?on[(i+1)%on.length].m:x.m;var len=((nxt-x.m)+1440)%1440||1440;
  x.l.textContent='open '+dur(len);
  var hs=[2,4,6,10].map(function(h){return mode==='fixed'?h*60:Math.max(1,Math.round(h*60*len/1440));}).filter(function(m){return mode!=='fixed'||m<len;});
  body+='<tr><td>'+fmt(x.m)+'</td><td>'+fmt(nxt)+(nxt<=x.m?' next day':'')+'</td><td>'+esc(hs.length?hs.map(dur).join(', '):'no hints')+'</td></tr>';});
 card.querySelector('.sched tbody').innerHTML=body||'<tr><td colspan="3" class="muted">No round times are on, so the game won\'t post.</td></tr>';}
document.addEventListener('input',draw);document.addEventListener('change',draw);
document.addEventListener('click',function(ev){if(ev.target.closest('.roundtimes'))setTimeout(draw,0);});
draw();
})();
"""


def table(table_id: str, headers: list[tuple], rows: list[list[tuple[str, Any]]],
          empty: str, search: bool = True, cls: str = "", placeholder: str = "Search…") -> str:
    """A table whose columns sort on click. `headers` are (title, "text" | "num" | None) with an optional third
    item, a class for that column's cells ("n" right-aligns numbers, "opt" hides the column on a phone); each row
    is a list of (cell html, sort value). Cell html must already be escaped."""
    heads = [(h[0], h[1], h[2] if len(h) > 2 else "") for h in headers]
    head = "".join(f'<th{f" class={chr(34)}{c}{chr(34)}" if c else ""}'
                   f'{f" data-type={chr(34)}{kind}{chr(34)}" if kind else ""}>{e(title)}</th>' for title, kind, c in heads)
    body = []
    for cells in rows:
        text = " ".join(str(v) for (_, v), (_, kind, _c) in zip(cells, heads) if kind == "text").lower()
        tds = "".join(f'<td{f" class={chr(34)}{c}{chr(34)}" if c else ""} data-sort="{e(str(v))}">{h}</td>'
                      for (h, v), (_t, _k, c) in zip(cells, heads))
        body.append(f'<tr data-search="{e(text)}">{tds}</tr>')
    if not body:
        body.append(f'<tr><td colspan="{len(headers)}" class="muted">{e(empty)}</td></tr>')
    box = (f'<input class="search" data-table="{table_id}" type="search" placeholder="{e(placeholder)}" aria-label="{e(placeholder)}">'
           if search and len(rows) > 8 else "")
    return (f'{box}<table class="sortable {cls}" id="{table_id}"><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


LOGO = '<img class="logo" src="/logo.png" width="44" height="44" alt="">'
ASSETS = os.path.join(os.path.dirname(__file__), "data")


def page(title: str, body: str, session: Optional[dict] = None, secret: str = "", server_name: str = "",
         nav: str = "", menu: str = "", bell: str = "") -> web.Response:
    """A whole page. `nav` is the tab bar's links, shown under the header when a server is open. `menu` is
    the phone menu's links (every section with its sub tabs), shown instead of the tab bar on narrow screens.
    `bell` is the requests bell (webbell), shown beside the name."""
    sub = f'<span>{e(server_name)}</span>' if server_name else ""
    brand = (f'<a class="brand" href="/">{LOGO}<span><b><span class="long">Master Control Program</span>'
             f'<span class="short" aria-hidden="true">MCP</span></b>{sub}</span></a>')
    who = ""
    if session:
        logout = (f'<form class="inline" method="post" action="/logout">'
                  f'<input type="hidden" name="csrf" value="{csrf_token(secret, session)}">'
                  '<button class="plain">Log out</button></form>')
        who = (f'<div class="who">{bell}{e(session.get("name", ""))}{logout}'
               + ('<button type="button" class="plain menubtn" aria-expanded="false" aria-controls="mnav">'
                  '<span class="burger" aria-hidden="true"></span><span class="vh">Menu</span></button>' if menu else "")
               + '</div>')
    tabs = f'<nav class="tabs" aria-label="Sections">{nav}</nav>' if nav else ""
    if menu and session:
        tabs += (f'<nav class="mnav" id="mnav" aria-label="Menu" hidden><div class="mhead"><b>Master Control Program</b>'
                 f'{sub}</div>{menu}<div class="mfoot"><span>{e(session.get("name", ""))}</span>'
                 f'{logout.replace(' class="inline"', "", 1)}</div></nav>')
    text = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>{e(title)} · Master Control Program</title><link rel="icon" type="image/png" href="/favicon.png">{FONTS}'
            f'<style>{CSS}</style></head><body><header class="top"><div class="wrap"><div class="bar">{brand}{who}</div>'
            f'{tabs}</div></header><main class="wrap">{body}</main><script>{JS}</script></body></html>')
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


def toggle(name: str, value, label: str = "On") -> str:
    """An on/off switch: a checkbox drawn as the chrome toggle the Events pages use. Posts 1 when on."""
    return (f'<label class="switch"><input type="checkbox" name="{e(name)}" value="1"{" checked" if value else ""}> '
            f'{e(label)}</label>')


def number(name: str, value, low: int = 0, high: int = 100000) -> str:
    return f'<input type="number" name="{e(name)}" value="{e(str(value if value is not None else 0))}" min="{low}" max="{high}">'


def field(label: str, help_text: str, control: str) -> str:
    help_part = f'<div class="muted">{e(help_text)}</div>' if help_text else ""
    return f'<div class="field"><div><strong>{e(label)}</strong>{help_part}</div><div>{control}</div></div>'


def kind_picker(picked, form_id: str = "") -> str:
    """A dropdown of checkboxes for what a sector watch counts. Its face reads "All (…)" when every box is
    ticked, otherwise the ticked ones; the page script keeps it current as boxes change."""
    parts = watch_parts(picked)
    attr = f' form="{e(form_id)}"' if form_id else ""
    boxes = "".join(f'<label><input type="checkbox" name="kind" value="{k}"{attr}{" checked" if k in parts else ""}> '
                    f'{e(WATCH_PART_LABELS[k])}</label>' for k in WATCH_PARTS)
    return (f'<details class="kinds"><summary>{e(watch_label(parts))}</summary>'
            f'<div class="kmenu">{boxes}</div></details>')

CHANNEL_ICONS = {
    discord.ChannelType.category: "📁", discord.ChannelType.voice: "🔊", discord.ChannelType.stage_voice: "🎙️",
    discord.ChannelType.forum: "💬", discord.ChannelType.news: "📢", discord.ChannelType.media: "🖼️",
}


def sidebar(guild) -> list:
    """Channels in Discord's sidebar order: uncategorised first, then each category followed by its channels."""
    def key(c):
        return (getattr(c, "position", 0), c.id)

    cats = sorted((c for c in guild.channels if c.type == discord.ChannelType.category), key=key)
    loose = sorted((c for c in guild.channels if c.type != discord.ChannelType.category
                    and getattr(c, "category_id", None) is None), key=key)
    out = list(loose)
    for cat in cats:
        out.append(cat)
        out += sorted((c for c in guild.channels if getattr(c, "category_id", None) == cat.id
                       and c.type != discord.ChannelType.category), key=key)
    return out


def channel_label(c) -> str:
    """"#general (1234…)" with an icon for the kind, the ID, and a note when MCP can't see it."""
    from .cogs.telemetry import is_hidden
    icon = CHANNEL_ICONS.get(c.type, "#")
    indent = "\u2003" if getattr(c, "category_id", None) else ""
    hidden = " · MCP can't see this" if is_hidden(c) else ""
    return f"{indent}{icon} {c.name} ({c.id}){hidden}"


def text_channels(guild) -> list[tuple[int, str]]:
    """Channels MCP can post an embed in (text, announcement and voice text chat)."""
    kinds = (discord.ChannelType.text, discord.ChannelType.news, discord.ChannelType.voice)
    return [(c.id, channel_label(c)) for c in sidebar(guild) if c.type in kinds]


def any_channels(guild) -> list[tuple[int, str]]:
    """Every channel, forum and category, for exclusions and sector watches."""
    return [(c.id, channel_label(c)) for c in sidebar(guild)]


def categories(guild) -> list[tuple[int, str]]:
    return [(c.id, channel_label(c)) for c in sidebar(guild) if c.type == discord.ChannelType.category]


def roles(guild) -> list[tuple[int, str]]:
    return [(r.id, r.name) for r in sorted(guild.roles, key=lambda r: -r.position)
            if not r.is_default() and not r.managed]


def channel_name(guild, cid: Optional[int]) -> str:
    if not cid:
        return '<span class="muted">not set</span>'
    c = guild.get_channel(cid)
    if c is None:
        return f'<span class="muted">missing ({cid})</span>'
    return e(f"{CHANNEL_ICONS.get(c.type, '#')} {c.name}") + f' <span class="muted">({cid})</span>'


def member_name(guild, uid: Optional[int]) -> str:
    if not uid:
        return "—"
    m = guild.get_member(uid)
    return e(m.display_name) + f' <span class="muted">({e(str(m))})</span>' if m else f'<span class="muted">left ({uid})</span>'


def short_name(guild, uid: Optional[int]) -> str:
    """Just the display name (the username shows on hover), for the compact dashboard lists."""
    m = guild.get_member(uid) if uid else None
    if m is None:
        return f'<span class="muted">left ({uid})</span>' if uid else "—"
    return f'<span title="{e(str(m))}">{e(m.display_name)}</span>'


def qtip(text: str, down: bool = False) -> str:
    """A small ? that shows `text` on hover, tap or keyboard focus (above it, or below with `down`)."""
    return f'<span class="qtip{" down" if down else ""}" tabindex="0" role="note" aria-label="{e(text)}" data-tip="{e(text)}">?</span>'


def spoiler(inner_html: str) -> str:
    """Hidden behind a dark bar until clicked, like a Discord spoiler. `inner_html` must already be escaped."""
    return (f'<span class="spoiler" tabindex="0" role="button" aria-expanded="false" '
            f'title="Click to show">{inner_html}</span>')


def clock(text: Optional[str]) -> str:
    """A stored UTC time as a Pacific time of day, like 3:10 PM."""
    if not text:
        return "—"
    try:
        at = datetime.fromisoformat(text).astimezone(grid.ZONE)
    except ValueError:
        return e(text)
    return e(at.strftime("%-I:%M %p"))


SERVER_PAGE_NAMES = {"<id:customize>": "Channels & Roles", "<id:browse>": "Browse Channels",
                     "<id:guide>": "Server Guide", "<id:linked-roles>": "Linked Roles"}


def welcome_preview(guild, template: Optional[str]) -> str:
    """The welcome as a reader sees it in Discord: channel links become #names. Plain text, not yet escaped."""
    channels = {c.name: c.id for c in getattr(guild, "channels", []) if getattr(c, "name", None)}
    text = render_welcome(template, user="@NewMember", server=guild.name, channels=channels)
    text = re.sub(r"<#(\d+)>", lambda m: "#" + next((n for n, i in channels.items() if str(i) == m.group(1)), "unknown"), text)
    return re.sub(r"<id:[a-z-]+>", lambda m: SERVER_PAGE_NAMES.get(m.group(0), m.group(0)), text)


def discord_markdown(text: str, guild=None, now: Optional[datetime] = None) -> str:
    """A little of Discord's markdown as HTML, for previews: code blocks, inline code, bold, italic, numbered
    lines, member mentions and timestamps (shown in Pacific time, as the reader sees them)."""
    now = now or datetime.now(timezone.utc)

    def stamp(m):
        at = datetime.fromtimestamp(int(m.group(1)), timezone.utc)
        if m.group(2) == "R":
            mins = round((at - now).total_seconds() / 60)
            span = (f"{round(abs(mins) / 1440)} days" if abs(mins) >= 36 * 60 else
                    f"{abs(mins) // 60} hours" if abs(mins) >= 90 else f"{abs(mins)} minutes")
            return f"in {span}" if mins >= 0 else f"{span} ago"
        local = at.astimezone(grid.ZONE)
        if m.group(2) == "D":
            return local.strftime("%B %-d, %Y")
        if m.group(2) == "F":
            return local.strftime("%A, %B %-d, %Y %-I:%M %p")
        return local.strftime("%b %-d, %-I:%M %p")

    def mention(m):
        who = guild.get_member(int(m.group(1))) if guild is not None else None
        return "@" + (who.display_name if who is not None else "member")

    text = re.sub(r"<t:(\d+)(?::([a-zA-Z]))?>", stamp, text)
    def role(m):
        found = guild.get_role(int(m.group(1))) if guild is not None and hasattr(guild, "get_role") else None
        return "@" + (found.name if found is not None else "role")

    text = re.sub(r"<@!?(\d+)>", mention, text)
    text = re.sub(r"<@&(\d+)>", role, text)
    parts = re.split(r"```(.*?)```", text, flags=re.S)
    out = []
    for i, part in enumerate(parts):
        if i % 2:
            out.append(f"<pre>{e(part.strip())}</pre>")
            continue
        part = e(part)
        part = re.sub(r"(?m)(?:^&gt; .*(?:\n|$))+", lambda m: "<blockquote>" + "<br>".join(
            line[5:] for line in m.group(0).rstrip("\n").split("\n")) + "</blockquote>", part)
        part = re.sub(r"`([^`]+)`", r"<code>\1</code>", part)
        part = re.sub(r"~~(.+?)~~", r"<s>\1</s>", part)
        part = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", part)
        part = re.sub(r"\*(.+?)\*", r"<em>\1</em>", part)
        out.append(part.replace("\n", "<br>"))
    return "".join(out)


def embed_html(embed: discord.Embed, guild=None, buttons: tuple = (), now: Optional[datetime] = None,
               menu: Optional[str] = None) -> str:
    """A Discord embed drawn the way Discord shows it: colour bar, title, text, fields, footer, and buttons or a
    select menu (`menu` is its placeholder)."""
    colour = f"#{embed.colour.value:06X}" if embed.colour else "#1E1F22"
    fields, row = [], []
    for f in embed.fields:
        cell = (f'<div class="ef"><b>{discord_markdown(f.name, guild, now)}</b>'
                f'<div>{discord_markdown(f.value, guild, now)}</div></div>')
        if f.inline:
            row.append(cell)
            continue
        if row:
            fields.append(f'<div class="erow">{"".join(row)}</div>')
            row = []
        fields.append(cell)
    if row:
        fields.append(f'<div class="erow">{"".join(row)}</div>')
    foot = [embed.footer.text] if embed.footer and embed.footer.text else []
    if embed.timestamp:
        foot.append(embed.timestamp.astimezone(grid.ZONE).strftime("%b %-d, %-I:%M %p"))
    footer = f'<div class="efoot">{e(" • ".join(foot))}</div>' if foot else ""
    image = (f'<img class="eimg" src="{e(embed.image.url)}" alt="">'
             if embed.image and embed.image.url and embed.image.url.startswith(("data:", "https:")) else "")
    title = f'<div class="etitle">{discord_markdown(embed.title, guild, now)}</div>' if embed.title else ""
    desc = f'<div>{discord_markdown(embed.description, guild, now)}</div>' if embed.description else ""
    # A button is its label, or (label, "danger") for a red one.
    btns = "".join(f'<span class="dbtn danger">{e(b[0])}</span>' if isinstance(b, tuple) else
                   f'<span class="dbtn">{e(b)}</span>' for b in buttons)
    select = f'<div class="dselect"><span>{e(menu)}</span><span aria-hidden="true">⌄</span></div>' if menu else ""
    return (f'<div class="embed" style="border-left-color:{colour}">{title}{desc}{"".join(fields)}{image}{footer}</div>'
            + (f'<div class="dbtns">{btns}</div>' if btns else "") + select)


def sample_round(now: datetime, settings=None) -> dict:
    """A made-up round, as it looks the moment it posts, for the Decrypt the Grid preview: the next round time's
    round (noon with the default times), with its hint times and next round from the page's settings."""
    local = now.astimezone(grid.ZONE)
    times = settings["decrypt_times"] if settings else None
    mode = settings["decrypt_hint_mode"] if settings else "spread"
    slots = rules.active_slots(times)
    if slots:
        start = rules.next_slot_after(times, local - timedelta(minutes=1))
    else:
        start = datetime.combine(local.date(), clock_time(rules.ROUND_HOUR), tzinfo=grid.ZONE)
    ends, minutes = rules.plan_round(times, mode, start)
    return {"id": 7, "word": "CIRCUIT", "day": start.date().isoformat(), "slot": start.strftime("%H:%M"),
            "started_at": start.astimezone(timezone.utc).isoformat(), "ends_at": ends.astimezone(timezone.utc).isoformat(),
            "hint_minutes": " ".join(map(str, minutes)), "reward_pct": 100,
            "hints_revealed": 0, "winner_id": None, "solved_at": None, "closed": 0, "guesses": 0}


# Made-up posts for the other games' previews, built from the page's settings. Each returns the embed, the buttons
# or menu under it, and the time it posts (so "in 10 minutes" reads right).
SAMPLE_QUOTE = "Anyone up for a light cycle race tonight? Loser buys the energy drinks."


def sample_glitch(settings, now: datetime):
    low, high = sorted((settings["glitch_min_reward"], settings["glitch_max_reward"]))
    expires = now + timedelta(minutes=settings["glitch_minutes"])
    row = {"id": 1, "winner_id": None, "ended": 0, "reward": (low + high) // 2, "expires_at": expires.isoformat()}
    embed = glitch_embed(row, now, settings["post_glitch"], settings["glitch_minutes"],
                         rankbonus.span(settings, "glitch"))
    return embed, {"buttons": (("⚡ Capture", "danger"),)}, now


def sample_surge(settings, now: datetime):
    """With auto-adjust or Random length on, the page puts the next surge's start, type, length and goals in
    settings["_surge_plan"] (the EnergySurge cog's next_surge and plan), so the preview shows the surge that will
    really post."""
    planned = settings.get("_surge_plan")
    days = surge_rules.FULL_DAYS
    if planned:
        start, kind, days, plan = planned
    else:
        day = settings["surge_start_day"]
        start = surge_rules.current_start(now, 0 if day == surge_rules.RANDOM_DAY else day, settings["surge_hour"],
                                          grid.ZONE)
        kind = surge_rules.next_kind(settings["surge_kind"], start)
        plan = {u: (surge_rules.target_for(u, settings["surge_messages"], settings["surge_voice_hours"]), None, None,
                    None) for u in (("messages", "voice") if kind == "both" else (kind,))}
    first = "messages" if kind == "both" else kind
    row = {"week": start.isoformat(), "days": days, "kind": kind, "closed": 0, "paid_count": 0,
           "payout": settings["surge_payout"],
           "min_energy": settings["surge_min_energy"],
           "target": plan[first][0], "step": plan[first][1],
           "voice_target": plan["voice"][0] if kind == "both" else None,
           "voice_step": plan["voice"][1] if kind == "both" else None,
           "overcharge_bonus": settings["surge_overcharge_bonus"] if settings["surge_overcharge"] else 0,
           "overcharge_level": 0, "paid_reward": None}
    posted = surge_rules.posts_at(start, settings["surge_hour"], grid.ZONE)
    return surge_embed(row, {}, settings["surge_hour"], settings["post_surge"],
                       rankbonus.span(settings, "surge")), {}, posted


def sample_heist(settings, now: datetime):
    start = heist_current_open(settings, now)
    crack = heist_planned_crack(start, settings)
    row = {"week": start.isoformat(), "seed": settings["heist_seed"], "carry_in": 0, "status": "open",
           "crack_at": crack.astimezone(timezone.utc).isoformat(timespec="seconds")}
    posted = surge_rules.posts_at(start, settings["heist_open_hour"], grid.ZONE)
    return vault_embed(row, {}, settings), {"buttons": ("💠 Add Ciphers",)}, posted


def sample_quiz(settings, now: datetime):
    day = now.astimezone(grid.ZONE).date()
    posted = datetime.combine(day, clock_time(settings["recognizer_hour"]), tzinfo=grid.ZONE)
    closes = posted + timedelta(hours=settings["recognizer_open_hours"])
    sent = posted - timedelta(days=max(settings["recognizer_min_age_days"], 30) + 47)
    embed = quiz_embed(SAMPLE_QUOTE, sent, settings["recognizer_reward"], settings["recognizer_first_bonus"], closes,
                       settings["post_recognizer"], settings["recognizer_open_hours"],
                       rankbonus.span(settings, "recognizer"))
    return embed, {"menu": "Who sent it?"}, posted


def sample_trivia(settings, now: datetime):
    day = now.astimezone(grid.ZONE).date()
    posted = trivia_rules.start_at(day, settings["trivia_hour"], grid.ZONE)
    questions = trivia_rules.load_builtin(random.Random(7))[:settings["trivia_questions"]]
    row = {"questions": trivia_rules.dump(questions), "closed": 0, "seconds": settings["trivia_seconds"],
           "reward": settings["trivia_reward"], "perfect_bonus": settings["trivia_perfect_bonus"],
           "started_at": posted.isoformat(), "closes_at": trivia_rules.close_at(day, grid.ZONE).isoformat()}
    return trivia_embed(row, 0, settings["post_trivia"], rankbonus.span(settings, "trivia")), {"buttons": ("🧠 Start trivia",)}, posted


def sample_decrypt(settings, now: datetime):
    rnd = sample_round(now, settings)
    return (round_embed(rnd, now, template=settings["post_decrypt"], late_shards=settings["decrypt_late_shards"],
                        rank_bonus=rankbonus.span(settings, "decrypt")),
            {"buttons": ("🔐 Transmit guess",)},
            rules.iso_to_dt(rnd["started_at"]))


def sample_decrypt_results(settings, now: datetime):
    """A made-up round's results post: six solvers, the first of them slow enough to miss the top five, so the
    preview shows the First to decrypt line."""
    rnd = sample_round(now, settings)
    started = rules.iso_to_dt(rnd["started_at"])
    ends = rules.iso_to_dt(rnd["ends_at"])
    picks = ((9, 40, True, 0), (3, 95, False, 1), (4, 130, False, 1), (2, 250, False, 2), (6, 300, False, 3),
             (5, 410, False, 3))
    solvers = [{"user_id": 900 + i, "guesses": g, "solved_at": started + timedelta(minutes=m), "first": first,
                "hints": hints} for i, (g, m, first, hints) in enumerate(picks)]
    values = rules.results_values(solvers, rnd["word"], started, 11)
    return results_embed(values, settings["post_decrypt_results"]), {}, ends


def sample_barcode() -> str:
    """Made-up stripes for the Disc Check preview, as an inline SVG (a real round shows a film's barcode)."""
    rng = random.Random(1982)
    stripes, x = [], 0
    while x < 400:
        w = rng.randint(2, 14)
        hue, light = rng.choice((190, 200, 210, 25, 35, 280)), rng.randint(8, 55)
        stripes.append(f"<rect x='{x}' width='{w}' height='150' fill='hsl({hue},70%,{light}%)'/>")
        x += w
    svg = f"<svg xmlns='http://www.w3.org/2000/svg' width='400' height='150'>{''.join(stripes)}</svg>"
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


def sample_diskcheck(settings, now: datetime, library: int = 0):
    nxt = disk_rules.next_start(settings["diskcheck_slots"], now, grid.ZONE)
    posted = nxt or now.astimezone(grid.ZONE)
    hours = settings["diskcheck_hours"]
    results = "the announcement channel" if settings["diskcheck_announce_channel_id"] or \
        settings["diskcheck_category_id"] else "this channel"
    plan = disk_rules.hint_plan(hours, settings["diskcheck_hint_mode"], settings["diskcheck_hint_times"])
    sample = disk_rules.Film(tmdb_id=0, title="Sample", year=1982, image=Path(), genres=["Science Fiction", "Action"])
    embed = disk_post(settings, hours, posted, posted + timedelta(hours=hours), library, sample, 0, results,
                      plan=plan)
    embed.set_image(url=sample_barcode())
    return embed, {"buttons": ("💿 Scan disc",)}, posted


# Each game's preview, by posttext game name, and the admin page tab it lives on.
SAMPLES = {"decrypt": sample_decrypt, "decrypt_results": sample_decrypt_results, "glitch": sample_glitch, "surge": sample_surge, "heist": sample_heist,
           "recognizer": sample_quiz, "trivia": sample_trivia, "diskcheck": sample_diskcheck,
           "raid": webraid.sample_signup, "raid_fight": webraid.sample_fight}
GAME_TABS = {"decrypt": "game", "decrypt_results": "game", "glitch": "glitch", "surge": "surge", "heist": "heist", "recognizer": "recognizer",
             "trivia": "trivia", "diskcheck": "diskcheck", "raid": "raid?view=posts", "raid_fight": "raid?view=posts"}


# ---- settings sections: (key, label, help, kind) ------------------------------------------------
# The Rewards tab's views, and the page each Rewards section saves back to.
REWARD_VIEWS = (("shop", "Shop"), ("rename", "Rename"), ("mute", "Mute"), ("shield", "Shield"), ("hint", "Decrypt hint"),
                ("gift", "Gift"), ("custom", "Custom"))
SECTION_PAGES = {f"reward_{key}": f"rewards?view={key}" for key, _ in REWARD_VIEWS}
SECTION_PAGES["status_fixed"] = "status"
SECTION_PAGES.update({key: f"raid?view={view}" for key, view in webraid.SECTION_VIEWS.items()})
SECTION_PAGES["rank_bonus"] = "ranks"
# kinds: post (text channel MCP posts in), channel (any channel), category (a category MCP makes channels in), role, bool, int:low:high, choice:a|b, text, thresholds
SECTIONS: dict[str, list[tuple[str, str, str, str]]] = {
    "settings": [
        ("admin_role_id", "MCP admin role", "Members with this role can use /mcp and this page. Only "
         "Administrators can change it.", "role"),
        ("audit_channel_id", "Audit log channel", "Every MCP change is posted here. Telemetry tests go here too.", "post"),
        ("promo_channel_id", "Rank announcements", "Where rank upgrades are announced. Empty means none.", "post"),
        ("rankup_ai", "Gemini rank-up lines", "Gemini writes a fresh, fun line for each rank upgrade. It only gets "
         "the rank names, never who ranked up. Off, or when Gemini can't answer, a built-in line is picked.", "bool"),
        ("announce_demotions", "Announce demotions", "Also announce weekly demotions there.", "bool"),
        ("demotion_floor", "Demotion floor", "The weekly check never drops anyone below this rank.", "int:1:100"),
        ("upkeep_warning", "Midweek warnings", "DM members on Thursday when they are behind on upkeep.", "choice:off|dm"),
    ],
    # Drawn by rank_bonus_form on the Ranks page, not settings_form.
    "rank_bonus": [(rankbonus.SETTING, "Games with the rank bonus", "", "bonusgames")],
    "welcome": [
        ("welcome_enabled", "Welcome messages", "Post a welcome for every new member.", "bool"),
        ("welcome_channel_id", "Welcome channel", "", "post"),
        ("welcome_template", "Message", "Placeholders: {user}, {server}, {channel:Channel Name}. Built-in pages: "
         "{channel:Channels & Roles}, {channel:Browse Channels}, {channel:Server Guide}, {channel:Linked Roles}.",
         "text"),
    ],
    "telemetry": [
        ("report_enabled", "Daily report", "Post the Telemetry Report every day at 9:00 AM Pacific.", "bool"),
        ("report_channel_id", "Report channel", "", "post"),
        ("report_ai", "Gemini quips", "Use Gemini for the opener, summary and sign-off. Built-in quips otherwise.", "bool"),
        ("report_streams", "Live streams", "Count how many members shared their screen or a game with Go Live in voice, "
         "and show it in the report. Counts from when it's turned on. Off: nothing about streams is recorded for the "
         "report.", "bool"),
        ("report_thresholds", "Grid status thresholds", "Activity units where IDLE, STABLE, ENERGIZED and POWER SURGE "
         "start. One unit is a message or five minutes in voice.", "thresholds"),
        ("report_member_role_id", "Member role", "Channels this role can see count as public (named in the report).", "role"),
    ],
    # Firewall Breach (webraid.py draws the page): one section per box.
    "raid": [
        ("raid_enabled", "Firewall Breach", "Run the raids on the Schedule page. Off, a scheduled raid is called off when "
         "it comes up.", "bool"),
        ("raid_signup_day", "Usual sign-up day", "Fills in the Schedule a raid box. It doesn't schedule anything by "
         "itself.", "weekday"),
        ("raid_signup_hour", "Usual sign-up hour", "Pacific, 0 to 23. 20 means 8 PM.", "int:0:23"),
        ("raid_signup_hours", "Usual sign-up length (hours)", "The fight starts when sign-up ends.", "int:1:72"),
        ("raid_hours", "Usual fight length (hours)", "", "int:1:336"),
        ("raid_min_players", "Fewest players", "With fewer, sign-up is extended once by the same length, then the raid is "
         "called off.", "int:1:100"),
        ("raid_late_join", "Late joining", "Let members join after sign-up, until the breakout starts.", "bool"),
        ("raid_category_id", "Temporary channel category", "Pick a category and MCP makes a firewall-breach channel there "
         "for each raid, with the category's permissions, and deletes it when the raid ends. MCP needs Manage Channels in "
         "the category.", "category"),
        ("raid_channel_id", "Raid channel", "Used when no category is picked. Empty means the game channel.", "post"),
        ("raid_announce_channel_id", "Announcement channel", "Where announcements and the After-Action Report post. Empty "
         "means the game channel for announcements and temporary-channel raids, and the raid's own channel otherwise.",
         "post"),
        ("raid_announce", "Announcements", "Post before a scheduled raid, and again when sign-up opens.", "bool"),
        ("raid_announce_hours", "Announce ahead (hours)", "How long before sign-up opens.", "int:1:168"),
        ("raid_ping_role_id", "Announcement ping", "The role announcements ping. Empty means no ping.", "role"),
    ],
    "raid_roles": [
        ("raid_scanner_role_id", "Scanner role", "Optional Discord role for Scanners during a raid.", "raidrole"),
        ("raid_breaker_role_id", "Breaker role", "Optional Discord role for Breakers during a raid.", "raidrole"),
        ("raid_patcher_role_id", "Patcher role", "Optional Discord role for Patchers during a raid. The breakout pings "
         "these roles, or every player by name when none are set.", "raidrole"),
        ("raid_role_warning", "Uneven team warning", "Ask a member to confirm before joining a crowded team, with buttons "
         "for the teams that need people. They can still join it.", "bool"),
        ("raid_role_gap", "Uneven gap", "A team is crowded once it has this many more players than the smallest one.",
         "int:1:50"),
    ],
    "raid_boss": [
        ("raid_boss_name", "Name", "Up to 40 characters.", "name"),
        ("raid_picture", "Boss picture", "Show the boss on the raid post, more damaged at 75%, 50%, 25% and 5% HP. MCP "
         "needs Attach Files in the raid's channel.", "bool"),
        ("raid_base_hp", "Base HP", "", "int:1:1000000"),
        ("raid_player_hp", "HP per player", "Added for each player who joined during sign-up.", "int:0:100000"),
        ("raid_late_chance", "Late joiner HP chance (%)", "The chance that a member who joins after sign-up adds HP. "
         "Members aren't told about this: the HP on the raid post just changes.", "int:0:100"),
        ("raid_late_hp", "Late joiner HP", "How much a late joiner adds when they do, to both the current and the full "
         "HP.", "int:0:100000"),
        ("raid_damage", "Damage per right answer", "", "int:1:100000"),
        ("raid_wrong_cut", "Damage lost per wrong answer (%)", "Each wrong answer takes this off the question's damage.", "int:0:100"),
        ("raid_min_damage", "Lowest damage (%)", "Wrong answers never take a question below this share of its damage.",
         "int:1:100"),
        ("raid_scan_bonus", "Scan bonus (%)", "Extra damage for a right answer once a Scanner has solved the question's "
         "cipher. 0 means no bonus.", "int:0:500"),
    ],
    "raid_questions": [
        ("raid_slow_minutes", "Slowest questions (minutes)", "Time between questions with an empty Capacitor.",
         "int:1:1440"),
        ("raid_fast_minutes", "Fastest questions (minutes)", "Time between questions with a full Capacitor.", "int:1:1440"),
        ("raid_queue", "Queue size", "How many questions can wait behind the open one. A full queue pauses the timer.",
         "int:1:20"),
        ("raid_breaker_wait", "Breaker wait (seconds)", "How long a Breaker waits after a wrong answer.", "int:0:86400"),
        ("raid_scanner_wait", "Scanner wait (seconds)", "How long a Scanner waits after a wrong cipher answer.",
         "int:0:3600"),
    ],
    "raid_capacitor": [
        ("raid_cap_start", "Starting charge (%)", "", "int:0:100"),
        ("raid_drain_right", "Drain, right answer (%)", "", "int:0:100"),
        ("raid_drain_scanned", "Drain, wrong after a scan (%)", "", "int:0:100"),
        ("raid_drain_blind", "Drain, wrong without a scan (%)", "", "int:0:100"),
        ("raid_charge_pct", "Charge per person (%)", "Added for each person who types the phrase.", "int:1:100"),
        ("raid_charge_minutes", "Phrase lasts (minutes)", "", "int:1:1440"),
        ("raid_charge_wait", "Wait between charges (minutes)", "From one charge starting to the next, shared by all "
         "Patchers.", "int:0:1440"),
    ],
    "raid_breakout": [
        ("raid_breakout_pct", "Starts at (% HP)", "The breakout happens once per raid, the moment the Firewall drops to "
         "this. 0 turns it off.", "int:0:90"),
        ("raid_breakout_minutes", "Length (minutes)", "", "int:1:720"),
        ("raid_alert_low", "Shortest alert (seconds)", "Each alert is up for a random time between these two. Then MCP "
         "deletes it from the channel, blocked or not.", "int:10:3600"),
        ("raid_alert_high", "Longest alert (seconds)", "", "int:10:3600"),
        ("raid_alerts", "Alerts", "Spread at random over the breakout, never more than two at once.", "int:1:50"),
        ("raid_heal_low", "Smallest heal (%)", "Each missed alert heals a random share of full HP between these two. "
         "With fewer alerts, try 1 to 10.", "int:0:100"),
        ("raid_heal_high", "Biggest heal (%)", "", "int:0:100"),
        ("raid_heal_cap", "Most healing (%)", "All missed alerts together never heal more than this.", "int:0:100"),
        ("raid_block_wait", "Wait between blocks (seconds)", "For the member who just blocked one.", "int:0:3600"),
        ("raid_extra_minutes", "Time to finish (minutes)", "The raid is extended if less than this is left when the "
         "breakout ends.", "int:0:2880"),
    ],
    "raid_rewards": [
        ("raid_payouts", "Pay Cipher Shards", "Off, a raid pays nothing and its posts don't mention rewards.", "bool"),
        ("raid_pay_min", "Useful things needed", "How many useful things a member has to do for the base amount.",
         "int:1:1000"),
        ("raid_pay_base", "Base amount", "For everyone who did enough.", "int:0:10000"),
        ("raid_pay_pool", "Bonus pool per player", "Added to the pool for each contributing player, then split by how much "
         "each did in their role.", "int:0:10000"),
        ("raid_pay_synergy", "Synergy bonus", "For every player who took part, when the teams end close to equal.",
         "int:0:10000"),
        ("raid_synergy_pct", "Synergy team size (%)", "How big the smallest team must be next to the largest. 30 means "
         "teams of 6, 2 and 2 count. Only players who did something count.", "int:1:100"),
        ("raid_pay_finisher", "Finishing blow", "For the last right answer. Never paid on a loss.", "int:0:10000"),
        ("raid_loss_pct", "Paid on a loss (%)", "The share of the base amount, pool and Synergy bonus a lost raid pays.",
         "int:0:100"),
    ],
    "game": [
        ("game_enabled", "Decrypt the Grid", "Post a round at each time under Round times.", "bool"),
        ("decrypt_times", "Round times", "Pacific time. Each round stays open until the next one starts, then its posts "
         "are deleted. One time means one round a day.", "times"),
        ("decrypt_hint_mode", "Hint timing", "Spread: the four hints keep the same share of each round as 2, 4, 6 and "
         "10 hours of a 24 hour round, so a short round still gets all four. Fixed: hints at 2, 4, 6 and 10 hours, and "
         "a round that ends first skips the rest.", "opts:spread=Spread|fixed=Fixed"),
        ("decrypt_extra_pct", "Reward in later rounds", "Percent of the usual Cipher Shards and Energy a win pays from "
         "the day's second round on, so more rounds don't flood the server with Ciphers. 100 means every round pays "
         "the same.", "pct"),
        ("decrypt_ai", "Gemini words", "Gemini picks each round's word (any word in UK spelling, 5 to 10 letters) and "
         "its clue. It only gets the words used in the last 90 days, to skip them. The word list is used when this is off or "
         "Gemini can't answer.", "bool"),
        ("decrypt_word_check", "Real words only", "A guess has to be a real word, so nobody can send AAAAA to find "
         "letters. Gemini checks guesses of the right length and gets only the guessed letters. A guess that isn't a "
         "word doesn't count, but the 30 second wait still applies. If Gemini can't answer, the guess is allowed. "
         "Words on the word list always pass.", "bool"),
        ("game_channel_id", "Game channel", "Also where the other games post unless they have their own channel.",
         "post"),
        ("decrypt_category_id", "Temporary channel category", "Pick a category and MCP makes a decrypt-the-grid "
         "channel there for each round, with the category's permissions, and deletes it when the next round starts. "
         "Empty means the game channel. MCP needs Manage Channels in the category.", "category"),
        ("decrypt_announce_channel_id", "Announcement channel", "Where the \"Grid decrypted\" post goes when someone "
         "wins: who won and how many guesses it took, never the word. With a temporary channel, also the results and "
         "Cipher Streak posts. Empty means the game channel.", "post"),
        ("decrypt_results", "Round results post", "When a round ends, post the five members who decrypted it in the "
         "fewest guesses, with the hints each had out, plus the first solver if they aren't among them. Goes to the "
         "announcement channel. Nobody is pinged.", "bool"),
        ("decrypt_late_shards", "Reward after the first solve", "Cipher Shards for each member who decrypts it after "
         "someone else won. No rank multiplier.", "int:0:1000"),
        ("decrypt_late_energy_pct", "Energy after the first solve", "Percent of a win's Energy those members get. "
         "50 means half.", "int:0:100"),
        ("decrypt_late_win", "Count it as a win", "A solve after the first counts as a game win (total wins, "
         "Rank 8's three wins). Never the weekly bonus.", "bool"),
        ("streak_enabled", "Cipher Streak", "Pay everyone at Rank 2 and up when every day from Monday to Sunday "
         "is solved.", "bool"),
        ("streak_needs", "A day counts as solved when", "For the Cipher Streak, when there's more than one round a day. "
         "Any round: one solved round is enough. Every round: all of that day's rounds must be solved.",
         "opts:any=Any round|all=Every round"),
        ("streak_reward", "Cipher Streak reward", "Cipher Shards each of them gets.", "int:0:10000"),
    ],
    "glitch": [
        ("glitch_enabled", "Glitch Hunt", "Post Capture buttons at random times on the days below.", "bool"),
        ("glitch_days", "Days", "Pacific days glitches can appear on.", "days"),
        ("glitch_per_day", "Fewest glitches a day", f"At least {glitch_rules.MIN_GAP_MINUTES} minutes apart. "
         "0 allows a day with none.", f"int:0:{glitch_rules.MAX_PER_DAY}"),
        ("glitch_max_per_day", "Most glitches a day", "Each day gets a random number from the fewest to this. 0 (or "
         "anything below the fewest) means always the fewest.", f"int:0:{glitch_rules.MAX_PER_DAY}"),
        ("glitch_start_hour", "Earliest hour", "Pacific, 0 to 23. 10 means 10 AM.", "int:0:23"),
        ("glitch_end_hour", "Latest hour", "Pacific, 1 to 24. 22 means none after 10 PM.", "int:1:24"),
        ("glitch_min_reward", "Smallest reward", "Cipher Shards.", "int:0:1000"),
        ("glitch_max_reward", "Biggest reward", "Each glitch is worth a random amount between the two.", "int:0:1000"),
        ("glitch_category_id", "Temporary channel category", "Pick a category and MCP makes a glitch-hunt channel "
         "there for each glitch, with the category's permissions, instead of using the channels below. It's deleted "
         "a minute after the glitch is captured or fades. Empty means the channels below. MCP needs Manage Channels "
         "in the category.", "category"),
        ("glitch_announce_channel_id", "Announcement channel", "With a temporary channel: where a capture is "
         "announced. A glitch that fades isn't. Empty means the game channel.", "post"),
        ("glitch_minutes", "Minutes before it fades", "", "int:1:120"),
        ("glitch_delete_minutes", "Remove the post after (minutes)", "Counted from when it's captured or fades. "
         "0 keeps it.", "int:0:1440"),
    ],
    "surge": [
        ("surge_enabled", "Energy Surge", "Post a server goal every week, on the day and hour below.", "bool"),
        ("surge_channel_id", "Channel", "Empty means the game channel.", "post"),
        ("surge_category_id", "Temporary channel category", "Pick a category and MCP makes an energy-surge channel "
         "there for each surge, with the category's permissions. It lasts the surge's seven days and is deleted when "
         "the surge ends. Empty means the channel above. MCP needs Manage Channels in the category.", "category"),
        ("surge_announce_channel_id", "Announcement channel", "Where the final tally posts when the temporary channel "
         "is deleted. Empty means the game channel.", "post"),
        ("surge_start_day", "Start day", "The surge week runs from this day to the day before it next week. Random: "
         "each surge still runs seven days, and the next one starts on a random day in the week after.",
         "weekday_random"),
        ("surge_hour", "Post hour", "Pacific, 0 to 23. 9 means 9 AM. The surge posts then. It ends, and pays out "
         "if the goal was hit, at midnight after its last day.", "int:0:23"),
        ("surge_kind", "Goal", "alternate switches between messages and voice hours each week; both needs both goals "
         "in the same week.",
         "choice:" + "|".join(surge_rules.SETTING_KINDS)),
        ("surge_messages", "Messages goal", "For a messages week. Counts messages that earn Energy.", "int:1:100000"),
        ("surge_voice_hours", "Voice hours goal", "For a voice week. Counts voice minutes that earn Energy.",
         "int:1:10000"),
        ("surge_payout", "Payout", "Cipher Shards each active member gets if the goal is hit.", "int:0:10000"),
        ("surge_min_energy", "Energy to count as active", "Energy a member must earn that week to be paid.",
         "int:1:100000"),
        ("surge_overcharge", "Overcharge", "Let the Grid go past the goal. Every further full goal (2x, 3x, 4x...) "
         "adds the bonus below times that number to the payout: with 10 and 10, x1 = 10, x2 = 10 + 20 = 30, "
         "x3 = 10 + 20 + 30 = 60. Applies from the next surge.", "bool"),
        ("surge_overcharge_bonus", "Overcharge bonus", "Cipher Shards per overcharge step (see above).",
         "int:1:10000"),
        ("surge_auto_adjust", "Auto-adjust goal", "Each goal type follows its own last surge instead of the goals "
         "above, so messages and voice weeks don't mix. The first auto-adjusted surge is 20% above the last one "
         "(100 messages -> 120). After that the goal goes up 20% when the last surge of that type met its goal, and "
         "stays the same when it fell short. Overcharge then steps by the previous goal: with a 120 goal after 100, "
         "x2 is at 220 and x3 at 320. With no earlier surge of a type, the goal above is used. Applies from the next "
         "surge.", "bool"),
        ("surge_random_days", "Random length", "Each surge runs a random number of full days, 1 to 7, and its goal "
         "is that share of a full week's goal, rounded to whole messages or voice hours: 2 days of a 120 message goal "
         "is 34. Works with auto-adjust, which raises or drops the full-week goal (after a met 100: 120, so a 2 day "
         "surge needs 34; a missed goal drops back to the one before it) and overcharge, which steps by the previous "
         "full-week goal cut to the same days. With a fixed start day the surge still starts on that day each week "
         "and the rest of the week has no surge. With a Random start day the next surge starts 0 to 6 days after "
         "the last one ends. Members don't see the next length until it posts. Applies from the next surge.", "bool"),
    ],
    "heist": [
        ("heist_enabled", "Data Heist", "Open a vault every week and crack it on the day and hour below.", "bool"),
        ("heist_open_day", "Opening day", "The vault opens on this day each week.", "weekday"),
        ("heist_open_hour", "Opening hour", "Pacific, 0 to 23. 9 means 9 AM.", "int:0:23"),
        ("heist_crack_day", "Crack day", "The crack roll happens on the next one of these days.", "weekday"),
        ("heist_channel_id", "Channel", "Empty means the game channel.", "post"),
        ("heist_category_id", "Temporary channel category", "Pick a category and MCP makes a data-heist channel there "
         "when the vault opens, with the category's permissions, and deletes it after the crack roll. Empty means the "
         "channel above. MCP needs Manage Channels in the category.", "category"),
        ("heist_announce_channel_id", "Announcement channel", "Where the crack result posts when the temporary "
         "channel is deleted. Empty means the game channel.", "post"),
        ("heist_seed", "Starting vault", "Cipher Shards MCP puts in each week.", "int:0:10000"),
        ("heist_max_stake", "Most a member can stake", "Per week.", "int:1:100000"),
        ("heist_base_chance", "Base chance (%)", "", "int:0:100"),
        ("heist_chance_per_member", "Extra chance per crew member (%)", "", "int:0:100"),
        ("heist_max_chance", "Highest chance (%)", "", "int:0:100"),
        ("heist_multiplier", "Payout (%)", "A crack pays this share of the whole vault, split by stake. 150 = 1.5x.",
         "int:100:1000"),
        ("heist_on_fail", "When the crack fails", "lose: the vault is gone. half or keep: that much carries over to "
         "next week.", "choice:" + "|".join(heist_rules.FAIL_MODES)),
        ("heist_crack_hour", "Crack hour", "Pacific, 0 to 23. 18 means 6 PM. Changes apply from the next vault.",
         "int:0:23"),
        ("heist_story", "Heist story", "The result post tells the story of the heist, with something each crew member "
         "did and the ending the roll gave. Gemini writes it, or MCP uses built-in lines when Gemini can't.", "bool"),
    ],
    "recognizer": [
        ("recognizer_enabled", "Recognizer Patrol", "Post a who-said-it quiz on the days below.", "bool"),
        ("recognizer_days", "Days", "Pacific days the quiz posts on.", "days"),
        ("recognizer_channel_id", "Channel", "Empty means the game channel.", "post"),
        ("recognizer_category_id", "Temporary channel category", "Pick a category and MCP makes a recognizer-patrol "
         "channel there for each quiz, with the category's permissions, and deletes it when the quiz is revealed. "
         "Empty means the channel above. MCP needs Manage Channels in the category.", "category"),
        ("recognizer_announce_channel_id", "Announcement channel", "Where the answer and winners post when the "
         "temporary channel is deleted. Empty means the game channel.", "post"),
        ("recognizer_hour", "Quiz hour", "Pacific, 0 to 23. 18 means 6 PM.", "int:0:23"),
        ("recognizer_open_hours", "Hours open", "The author is revealed after this.", "int:1:23"),
        ("recognizer_reward", "Reward", "Cipher Shards for each right guess.", "int:0:1000"),
        ("recognizer_first_bonus", "First right bonus", "Extra Cipher Shards for the first right guess.", "int:0:1000"),
        ("recognizer_min_age_days", "Oldest-message age (days)", "Only messages at least this old are quoted.",
         "int:1:3650"),
    ],
    "diskcheck": [
        ("diskcheck_enabled", "Disc Check", "Post a movie barcode round at each time on the list below.", "bool"),
        ("diskcheck_slots", "Round times", "Pacific. Add a row for each round: a day can have several, and days "
         "with no row have none.", "slots"),
        ("diskcheck_hours", "Hours open", "How long each round runs. The film and winners are revealed after this.",
         "int:1:72"),
        ("diskcheck_hint_mode", "Hint timing", "Spread: the four hints post at 2, 4, 6 and 10 hours of a 12-hour "
         "round, scaled to its length. Set times: they post at the times below.",
         "opts:spread=Spread over the round|fixed=Set times"),
        ("diskcheck_hint_times", "Hint times", "For Set times: hours:minutes after the round starts (2:30 is two and "
         "a half hours in). A time at or after the close is skipped. Changes apply from the next round.", "hinttimes"),
        ("diskcheck_hint_weights", "Guess multipliers", "What one guess counts as once each hint is out, so waiting "
         "for the hints doesn't win. The lowest total wins. 1 means no multiplier. Changes apply from the next "
         "round.", "weights"),
        ("diskcheck_channel_id", "Channel", "Empty means the game channel.", "post"),
        ("diskcheck_category_id", "Temporary channel category", "Pick a category and MCP makes a disc-check channel "
         "there for each round, with the category's permissions, and deletes it when the round closes. Empty means "
         "the channel above. MCP needs Manage Channels in the category.", "category"),
        ("diskcheck_announce_channel_id", "Announcement channel", "Where the film and winners are revealed when a "
         "round closes. Empty means the game channel.", "post"),
        ("diskcheck_shards", "Cipher Shards", "For 1st, 2nd, 3rd and everyone else who identifies the film, lowest "
         "score first. Times each member's rank multiplier while Disc Check is on under Rank bonus (Settings, "
         "Ranks).", "places"),
        ("diskcheck_energy", "Energy", "For 1st, 2nd, 3rd and everyone else who identifies the film. 1st also "
         "counts as a game win.", "places"),
        ("diskcheck_skip", "Skip these films", "One per line: a title, Title (Year) or TMDB id. These never come up.",
         "skiplist"),
    ],
    "trivia": [
        ("trivia_enabled", "Grid Trivia", "Post a set of trivia questions on the days below.", "bool"),
        ("trivia_channel_id", "Channel", "Empty means the game channel.", "post"),
        ("trivia_category_id", "Temporary channel category", "Pick a category and MCP makes a grid-trivia channel "
         "there for each round, with the category's permissions, and deletes it when the round closes. Empty means "
         "the channel above. MCP needs Manage Channels in the category.", "category"),
        ("trivia_announce_channel_id", "Announcement channel", "Where the results and answers post when the "
         "temporary channel is deleted. Empty means the game channel.", "post"),
        ("trivia_days", "Days", "Pacific days the trivia posts on.", "days"),
        ("trivia_hour", "Post hour", "Pacific, 0 to 23. 15 means 3 PM. Trivia closes and pays at midnight.",
         "int:0:23"),
        ("trivia_questions", "Questions", "How many questions each round has.", f"int:1:{trivia_rules.MAX_QUESTIONS}"),
        ("trivia_seconds", "Seconds per question", "0 turns the timer off.", "int:0:300"),
        ("trivia_reward", "Reward per right answer", "Cipher Shards.", "int:0:1000"),
        ("trivia_perfect_bonus", "Perfect score bonus", "Extra Cipher Shards for getting every question right.",
         "int:0:1000"),
    ],
    "status": [
        ("status_enabled", "Daily thought", "Show a thought under MCP's name in the member list. A new one every day "
         "just after midnight Pacific.", "bool"),
        ("status_ai", "Gemini thoughts", "Gemini writes each day's thought. Gemini only gets the server's theme and a "
         "few of the thoughts below, never names or messages.", "bool"),
        ("status_fallbacks", "Built-in thoughts", "One per line, up to 128 characters each. MCP picks one at random "
         "when Gemini is off or can't answer. Empty the box to bring back the 20 built-in ones.", "thoughts"),
    ],
    "status_fixed": [
        ("status_fixed", "Fixed message", "Shown instead of the daily thought. Empty it to go back to the daily "
         "thought.", "status_line"),
        ("status_fixed_until", "Ends", "Pacific time. When it ends, the daily thought comes back.", "until"),
    ],
    "reward_shop": [
        ("shop_channel_id", "Shop channel", "Where the shop post goes. Press Post shop after picking one.", "post"),
        ("rename_channel_id", "Announcement channel", "Where renames, mutes, shields, gifts and custom rewards are announced. Empty "
         "means none.", "post"),
        ("reward_request_channel_id", "Approval channel", "Where rewards that need an admin are posted, pinging "
         "the admins, with Complete and Cancel: custom rewards, and renames and mutes MCP can't make itself. Empty means the "
         "audit log channel.", "post"),
        ("rename_immune_role_id", "Immune role", "Members with this role can't be renamed or muted.", "role"),
    ],
    "reward_rename": [
        ("rename_enabled", "Renames", "Sell renames in the shop and allow /rename.", "bool"),
        ("rename_ranks", "Who can buy", "Ranks that can buy renames (the shop and /rename). None ticked means every "
         "rank. Anyone renamed can always undo it.", "ranks"),
        ("rename_cost", "Rename cost", "Cipher Shards a rename costs.", "int:0:10000"),
        ("rename_undo_cost", "Undo cost", "Cipher Shards the renamed member pays to undo it.", "int:0:10000"),
        ("rename_days", "Days a rename lasts", "", "int:1:60"),
        ("rename_ai_check", "Gemini name check", "Also ask Gemini about each name after the word filter.", "bool"),
    ],
    "reward_mute": [
        ("mute_enabled", "Mutes", "Sell voice mutes in the shop: a server mute for a member who is in a voice "
         "channel. Text chat isn't affected. MCP needs the Mute Members permission. Mutes on the owner, "
         "Administrators and members above MCP's role go to the approval channel for an admin to do by hand.", "bool"),
        ("mute_ranks", "Who can buy", "Ranks that can buy mutes. None ticked means every rank.", "ranks"),
        ("mute_cost", "Mute cost", "Cipher Shards a mute costs.", "int:0:10000"),
        ("mute_minutes", "Mute length", "Minutes a mute lasts. MCP unmutes them when it's over.", "int:1:1440"),
        ("mute_buyer_hours", "Hours between buys", "How long a member waits before buying another mute. 0 means "
         "no wait.", "int:0:168"),
        ("mute_protect_hours", "Hours of protection", "How long before the same member can be muted again. 0 "
         "means no protection.", "int:0:168"),
    ],
    "reward_shield": [
        ("shield_enabled", "Shields", "Sell shields in the shop. A shield blocks new renames and mutes on its owner.",
         "bool"),
        ("shield_ranks", "Who can buy", "Ranks that can buy shields. None ticked means every rank.", "ranks"),
        ("shield_cost", "Shield cost", "Cipher Shards a shield costs.", "int:0:10000"),
        ("shield_days", "Days a shield lasts", "", "int:1:30"),
    ],
    "reward_hint": [
        ("hint_enabled", "Decrypt hints", "Sell today's next Decrypt the Grid hint early, privately. Bought hints "
         "don't lower the buyer's reward.", "bool"),
        ("hint_ranks", "Who can buy", "Ranks that can buy hints. None ticked means every rank.", "ranks"),
        ("hint_cost", "Hint cost", "Cipher Shards each hint costs.", "int:0:10000"),
    ],
    "reward_gift": [
        ("gift_enabled", "Gifts", "Let members send their Cipher Shards to each other from the shop.", "bool"),
        ("gift_ranks", "Who can gift", "Ranks that can gift Ciphers. None ticked means every rank. Anyone can "
         "receive a gift.", "ranks"),
        ("gift_daily_max", "Daily gift limit", "Most Cipher Shards one member can gift in 24 hours.",
         "int:1:10000"),
    ],
}


# Settings whose help is too long to sit under the name, so it goes in a ? tooltip beside it.
QTIP_FIELDS = {"surge_auto_adjust", "surge_random_days"}

WEEKDAY_OPTIONS = list(enumerate(surge_rules.DAY_NAMES))


MAX_ROUND_TIMES = 12
SKIP_MAX = 5000


def opt_pairs(kind: str) -> list[tuple[str, str]]:
    """ "opts:spread=Spread|fixed=Fixed" -> [("spread", "Spread"), ("fixed", "Fixed")]."""
    return [tuple(part.split("=", 1)) for part in kind.split(":", 1)[1].split("|")]


def switch(name: str, value, label: str = "On") -> str:
    return (f'<label class="switch"><input type="checkbox" name="{e(name)}" value="1"{" checked" if value else ""}> '
            f'{e(label)}</label>')


def round_time_row(uid: str, hm: str, on: bool) -> str:
    return (f'<div class="rem"><input type="hidden" name="round" value="{e(uid)}">{switch(f"round_on_{uid}", on)}'
            f'<input type="time" name="round_time_{e(uid)}" value="{e(hm)}" required aria-label="Round time">'
            '<span class="muted rlen"></span>'
            '<button type="button" class="plain sm rm" aria-label="Remove round time">Remove</button></div>')


def round_schedule_rows(times: Optional[str], mode: str) -> str:
    """The Round times card's table: each round that's on, when it closes and when its hints post. The page script
    redraws it as the times change."""
    slots = rules.active_slots(times)
    if not slots:
        return '<tr><td colspan="3" class="muted">No round times are on, so the game won\'t post.</td></tr>'
    out = []
    day = date(2026, 1, 5)
    for hm in slots:
        start = rules.slot_start(day, hm, grid.ZONE)
        ends, minutes = rules.plan_round(times, mode, start)
        until = rules.slot_label(ends.strftime("%H:%M")) + (" next day" if ends.date() > day else "")
        hints = ", ".join(rules.duration_text(m) for m in minutes) or "no hints"
        out.append(f"<tr><td>{rules.slot_label(hm)}</td><td>{e(until)}</td><td>{e(hints)}</td></tr>")
    return "".join(out)


def round_times_card(key: str, value, mode: str = "spread", tip: str = "") -> str:
    rows = rules.parse_times(value) or [("12:00", True)]
    return ('<div class="ocard roundtimes"><div class="ohead"><h3>Round times' + (qtip(tip) if tip else "") + '</h3>'
            '<button type="button" class="plain sm addrem">+ Add round</button></div>'
            f'<input type="hidden" name="{e(key)}" value="1">'
            '<div class="rems">' + "".join(round_time_row(str(i), hm, on) for i, (hm, on) in enumerate(rows)) + '</div>'
            '<template class="remtpl">' + round_time_row("__N__", "15:00", True) + '</template>'
            '<table class="sched"><thead><tr><th>Round</th><th>Open until</th><th>Hints after</th></tr></thead>'
            f'<tbody>{round_schedule_rows(value, mode)}</tbody></table></div>')


def disk_slot_row(uid: str, day: int, hm: str, on: bool) -> str:
    return (f'<div class="rem"><input type="hidden" name="dslot" value="{e(uid)}">{switch(f"dslot_on_{uid}", on)}'
            + select(f"dslot_day_{uid}", WEEKDAY_OPTIONS, day).replace("<select ", '<select aria-label="Day" ', 1)
            + f'<input type="time" name="dslot_time_{e(uid)}" value="{e(hm)}" required aria-label="Start time">'
            '<button type="button" class="plain sm rm" aria-label="Remove round">Remove</button></div>')


def disk_slots_card(key: str, value, tip: str = "") -> str:
    """Disc Check's Round times: a row per round (day + start time + its own switch), "+ Add round" for more."""
    rows = disk_rules.parse_slots(value)
    return ('<div class="ocard roundtimes diskslots"><div class="ohead"><h3>Round times' + (qtip(tip) if tip else "")
            + '</h3><button type="button" class="plain sm addrem">+ Add round</button></div>'
            f'<input type="hidden" name="{e(key)}" value="1">'
            '<div class="rems">' + "".join(disk_slot_row(str(i), d, hm, on) for i, (d, hm, on) in enumerate(rows))
            + '</div><template class="remtpl">' + disk_slot_row("__N__", 4, "19:00", True) + '</template>'
            + ('' if rows else '<p class="muted">No rounds yet. Press + Add round.</p>') + '</div>')


def form_disk_slots(form) -> str:
    """The Round times rows as the diskcheck_slots setting ("-" on the ones switched off)."""
    rows = []
    for uid in form.getall("dslot", []):
        day, hm = (form.get(f"dslot_day_{uid}") or "").strip(), (form.get(f"dslot_time_{uid}") or "").strip()
        if day.isdigit() and hm:
            rows.append(("" if form.get(f"dslot_on_{uid}") else "-") + f"{day}@{hm}")
    return " ".join(rows)


def form_round_times(form) -> str:
    """The Round times card's rows as the decrypt_times setting (switched-off rows get a "-")."""
    rows = []
    for uid in form.getall("round", []):
        hm = (form.get(f"round_time_{uid}") or "").strip()
        if hm:
            rows.append(("" if form.get(f"round_on_{uid}") else "-") + hm)
    return " ".join(rows)


def rank_boxes(key: str, value, ranks) -> str:
    """A checkbox per rank (`ranks` is (number, label) pairs), for limiting a reward to some ranks. A ticked
    rank that no longer exists stays ticked so saving doesn't drop it."""
    picked = reward_rules.parse_ranks(value)
    known = [n for n, _ in ranks]
    pairs = list(ranks) + [(n, f"Rank {n} (removed)") for n in sorted(picked) if n not in known]
    if not pairs:
        return '<span class="muted">No ranks are set up yet.</span>'
    return ('<span class="days">' + " ".join(checkbox(f"{key}_{n}", n in picked, label) for n, label in pairs)
            + "</span>")


def rank_form(form, key: str) -> str:
    """The ticked rank boxes from rank_boxes, as a stored rank list."""
    prefix = f"{key}_"
    return reward_rules.store_ranks(int(k[len(prefix):]) for k in form.keys()
                                    if k.startswith(prefix) and k[len(prefix):].isdigit() and form.get(k))


def control(guild, key: str, kind: str, value) -> str:
    if kind == "weekday":
        return select(key, WEEKDAY_OPTIONS, value)
    if kind == "weekday_random":
        return select(key, WEEKDAY_OPTIONS + [(surge_rules.RANDOM_DAY, "Random")], value)
    if kind == "post":
        return select(key, text_channels(guild), value, "none")
    if kind == "channel":
        return select(key, any_channels(guild), value, "none")
    if kind == "category":
        return select(key, categories(guild), value, "none")
    if kind in ("role", "raidrole"):
        return select(key, roles(guild), value, "none")
    if kind == "bool":
        return toggle(key, value)
    if kind == "days":
        picked = trivia_rules.parse_days(value)
        return ('<span class="days">' + " ".join(checkbox(f"{key}_{i}", i in picked, name)
                                                  for i, name in enumerate(trivia_rules.DAY_NAMES)) + "</span>")
    if kind.startswith("int:"):
        _, low, high = kind.split(":")
        return number(key, value, int(low), int(high))
    if kind.startswith("choice:"):
        options = kind.split(":", 1)[1].split("|")
        return select(key, [(o, o) for o in options], value)
    if kind.startswith("opts:"):
        return select(key, opt_pairs(kind), value)
    if kind == "pct":
        return ('<span class="numu" style="flex-wrap:nowrap">'
                + number(key, value, 0, 100).replace("<input ", '<input style="width:90px" ', 1) + " %</span>")
    if kind == "times":
        return round_times_card(key, value)
    if kind == "slots":
        return disk_slots_card(key, value)
    if kind == "places":
        amounts = disk_rules.parse_amounts(value, "0,0,0,0")
        return ('<span class="row places">' + " ".join(
            f'<label>{name} {number(f"{key}_{i}", amounts[i], 0, 1000)}</label>'
            for i, name in enumerate(("1st", "2nd", "3rd", "Others"))) + "</span>")
    if kind == "hinttimes":
        mins = disk_rules.parse_hint_times(value)
        return ('<span class="row places">' + " ".join(
            f'<label>Hint {i + 1} <input class="text" name="{key}_{i}" value="{disk_rules.clock_text(m)}" '
            f'size="5" maxlength="5" pattern="\\d{{1,2}}(:[0-5]\\d)?" aria-label="Hint {i + 1} time"></label>'
            for i, m in enumerate(mins)) + "</span>")
    if kind == "weights":
        weights = disk_rules.parse_weights(value)
        return ('<span class="row places">' + " ".join(
            f'<label>After hint {i + 1} ×{number(f"{key}_{i}", w, 1, disk_rules.MAX_WEIGHT)}</label>'
            for i, w in enumerate(weights)) + "</span>")
    if kind == "skiplist":
        return (f'<textarea name="{key}" rows="4" maxlength="{SKIP_MAX}" placeholder="One film per line">'
                f'{e(value or "")}</textarea>')
    if kind == "text":
        return f'<textarea name="{key}" maxlength="1800">{e(value or DEFAULT_WELCOME)}</textarea>'
    if kind == "name":
        return f'<input class="text" name="{key}" value="{e(str(value or ""))}" maxlength="40" required>'
    if kind == "thresholds":
        return f'<input class="text" name="{key}" value="{e(str(value or ""))}" maxlength="40">'
    if kind == "thoughts":
        return (f'<textarea name="{key}" rows="20" class="thoughts">'
                f'{e(chr(10).join(thoughts.fallbacks(value)))}</textarea>')
    if kind == "status_line":
        return (f'<input class="text" name="{key}" value="{e(value or "")}" maxlength="{thoughts.MAX_LEN}" '
                'placeholder="none">')
    if kind == "until":
        return (f'<span class="row"><input type="datetime-local" name="{key}" value="{thoughts.local_input(value)}">'
                + checkbox(f"{key}_forever", value is None, "Forever") + "</span>")
    raise ValueError(kind)


RISKY_PERMISSIONS = ("administrator", "manage_guild", "manage_roles", "manage_channels", "manage_messages",
                     "manage_webhooks", "manage_nicknames", "manage_threads", "manage_events", "manage_expressions",
                     "kick_members", "ban_members", "moderate_members", "mute_members", "deafen_members", "move_members",
                     "mention_everyone", "view_audit_log")


def risky_role(role) -> bool:
    perms = getattr(role, "permissions", None)
    return any(getattr(perms, name, False) for name in RISKY_PERMISSIONS)


def parse_value(guild, kind: str, raw: Optional[str]) -> Any:
    """The value to store for one form field. Raises ValueError with a message for the admin."""
    raw = (raw or "").strip()
    if kind == "bool":
        return 1 if raw else 0
    if kind in ("weekday", "weekday_random"):
        if not raw.isdigit() or not 0 <= int(raw) <= (6 if kind == "weekday" else surge_rules.RANDOM_DAY):
            raise ValueError("Pick from the list.")
        return int(raw)
    if kind == "days":
        return trivia_rules.store_days(trivia_rules.parse_days(raw))
    if kind == "bonusgames":
        return rankbonus.store(rankbonus.parse(raw))
    if kind == "ranks":
        return reward_rules.store_ranks(reward_rules.parse_ranks(raw))
    if kind == "name":
        name = " ".join(raw.split())
        if not 1 <= len(name) <= 40:
            raise ValueError("Enter 1 to 40 characters.")
        return name
    if kind in ("post", "channel", "category", "role", "raidrole"):
        if not raw:
            return None
        if not raw.isdigit():
            raise ValueError("Pick from the list.")
        ident = int(raw)
        if kind in ("role", "raidrole"):
            role = guild.get_role(ident)
            if role is None or role.is_default():
                raise ValueError("That role isn't in the server.")
            # Anyone can take a raid role by pressing Join, so it can't be one that runs the server.
            if kind == "raidrole" and risky_role(role):
                raise ValueError(f"{role.name} has moderator or admin permissions, and any member can get a raid role by "
                                 "joining. Pick a role without them.")
            return ident
        channel = guild.get_channel(ident)
        if channel is None:
            raise ValueError("That channel isn't in the server.")
        if kind == "category":
            if channel.type != discord.ChannelType.category:
                raise ValueError("Pick a category.")
            perms = channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.manage_channels):
                raise ValueError(f"MCP can't make channels in {channel.name}. It needs View Channel and Manage "
                                 "Channels there.")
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
    if kind.startswith("opts:"):
        if raw not in dict(opt_pairs(kind)):
            raise ValueError("Pick from the list.")
        return raw
    if kind == "pct":
        return parse_value(guild, "int:0:100", raw)
    if kind == "times":
        rows = rules.parse_times(raw)
        if len(rows) > MAX_ROUND_TIMES:
            raise ValueError(f"Keep it to {MAX_ROUND_TIMES} round times.")
        return rules.format_times(rows)
    if kind == "slots":
        rows = disk_rules.parse_slots(raw)
        if len(rows) > disk_rules.MAX_SLOTS:
            raise ValueError(f"Keep it to {disk_rules.MAX_SLOTS} rounds a week.")
        return disk_rules.format_slots(rows)
    if kind == "places":
        parts = raw.split(",")
        if len(parts) != disk_rules.PLACES or not all(p.strip().isdigit() and int(p) <= 1000 for p in parts):
            raise ValueError("Enter a whole number from 0 to 1000 for each place.")
        return ",".join(str(int(p)) for p in parts)
    if kind == "weights":
        parts = raw.split(",")
        if len(parts) != len(disk_rules.HINT_SHARES) or \
                not all(p.strip().isdigit() and 1 <= int(p) <= disk_rules.MAX_WEIGHT for p in parts):
            raise ValueError(f"Enter a whole number from 1 to {disk_rules.MAX_WEIGHT} for each hint.")
        return ",".join(str(int(p)) for p in parts)
    if kind == "hinttimes":
        mins = []
        for n, part in enumerate(raw.split(","), 1):
            try:
                m = disk_rules.parse_clock(part)
            except ValueError:
                raise ValueError(f"Hint {n}: enter hours:minutes, like 2:30.") from None
            if not 1 <= m <= 72 * 60:
                raise ValueError(f"Hint {n}: pick a time from 0:01 to 72:00.")
            mins.append(m)
        if len(mins) != len(disk_rules.HINT_SHARES):
            raise ValueError("Enter a time for each hint.")
        return disk_rules.store_plan(sorted(mins))
    if kind == "skiplist":
        if len(raw) > SKIP_MAX:
            raise ValueError(f"The list is too long ({SKIP_MAX:,} characters at most).")
        return "\n".join(disk_rules.skip_list(raw))
    if kind == "text":
        if len(raw) > 1800:
            raise ValueError("The message is too long (1,800 characters at most).")
        return None if not raw or raw == DEFAULT_WELCOME else raw
    if kind == "thresholds":
        return ",".join(str(n) for n in parse_thresholds(raw))
    if kind == "thoughts":
        return thoughts.store_lines(thoughts.parse_lines(raw))
    if kind == "status_line":
        line = thoughts.one_line(raw)
        if len(line) > thoughts.MAX_LEN:
            raise ValueError(f"Keep it to {thoughts.MAX_LEN} characters (Discord's limit).")
        return line or None
    if kind == "until":
        return thoughts.parse_until(raw)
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
            web.get("/terms", self.terms), web.get("/privacy", self.privacy),
            web.get("/logo.png", self.asset), web.get("/favicon.png", self.asset), web.get("/favicon.ico", self.asset),
            web.get("/s/{sid}/pending.json", self.pending),      # before /s/{sid}/{tab}, which would catch it
            web.get("/s/{sid}", self.tab),
            web.get("/s/{sid}/{tab}", self.tab),
            web.post("/s/{sid}/save/{section}", self.save_section),
            web.post("/s/{sid}/ranks", self.save_ranks),
            web.post("/s/{sid}/ranks/add", self.add_rank),
            web.post("/s/{sid}/ranks/remove", self.remove_rank),
            web.post("/s/{sid}/member", self.member_action),
            web.post("/s/{sid}/member/forget", self.forget_member),
            web.post("/s/{sid}/weights", self.save_weights),
            web.post("/s/{sid}/flag", self.channel_flag),
            web.post("/s/{sid}/watch", self.watch_action),
            web.post("/s/{sid}/word", self.word_action),
            web.post("/s/{sid}/term", self.term_action),
            web.post("/s/{sid}/rename/end", self.end_rename),
            web.post("/s/{sid}/customreward", self.custom_reward_action),
            web.post("/s/{sid}/run", self.run_action),
            web.post("/s/{sid}/commands", self.save_commands),
            web.post("/s/{sid}/posttext", self.save_posttext),
            web.post("/s/{sid}/posttext/preview", self.preview_posttext),
            web.post("/s/{sid}/events/save", self.events_save),
            web.post("/s/{sid}/events/action", self.events_action),
            web.post("/s/{sid}/events/delete", self.events_delete),
            web.post("/s/{sid}/events/settings", self.events_settings_save),
            web.post("/s/{sid}/events/game", self.events_game),
            web.post("/s/{sid}/events/posttext", self.events_posttext),
            web.post("/s/{sid}/events/posttext/preview", self.events_posttext_preview),
            web.post("/s/{sid}/raid/action", self.raid_action),
            web.post("/s/{sid}/barcodes/scan", self.barcode_scan),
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

    def _home_name(self) -> str:
        """The server's name from Discord when the bot is in exactly one server, for pages that aren't
        about a particular server (login, server picker). Empty otherwise."""
        guilds = list(getattr(self.bot, "guilds", []))
        return guilds[0].name if len(guilds) == 1 else ""

    def _page(self, title, body, session, server=None, nav: str = "", menu: str = "", bell: str = ""):
        name = server.name if server is not None else self._home_name()
        return page(title, body, session, self.config.secret, name, nav, menu, bell)

    def _login_page(self):
        name = self._home_name()
        where = f"for {e(name)}" if name else "for your Discord server"
        return page("Log in", '<h1 style="margin-top:48px">Master Control Program</h1>'
                              f'<p class="sub">Ranks, Energy, Telemetry, games and rewards {where}. '
                              'Log in with Discord to continue.</p>'
                              '<p><a class="btn" href="/login">Log in with Discord</a></p>' + legal.footer(), server_name=name)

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
        join = "&" if "?" in tab else "?"
        return web.HTTPFound(f"/s/{server.id}/{tab}{join}{'err' if bad else 'msg'}={quote(msg)}")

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
        await self.log_login(int(user["id"]), str(name)[:64])
        raise response

    async def log_login(self, uid: int, name: str) -> None:
        """A Security entry in each server's audit log: a log in where they're an admin, a refused one where
        they're only a member. Not posted to the audit channel (it would be noise)."""
        for guild in list(getattr(self.bot, "guilds", [])):
            member = guild.get_member(uid)
            if member is None:
                continue
            try:
                ok = await is_admin(self.bot, member)
                await self.bot.db.add_audit(guild.id, uid, "Web log in" if ok else "Web log in refused (not an admin)",
                                            name, "")
            except Exception:                           # noqa: BLE001 - a failed log mustn't block the login
                log.exception("Couldn't log a web log in")

    async def logout(self, request: web.Request) -> web.StreamResponse:
        session = self.session(request)
        if session:
            await self._form(request, session)
        response = web.HTTPFound("/")
        response.del_cookie(SESSION_COOKIE, path="/")
        raise response

    async def health(self, request: web.Request) -> web.StreamResponse:
        return web.Response(text="ok")

    # Public, and without the server's name: both pages are the same for every server the bot is in.
    async def terms(self, request: web.Request) -> web.StreamResponse:
        return page("Terms of Service", legal.terms())

    async def privacy(self, request: web.Request) -> web.StreamResponse:
        return page("Privacy Policy", legal.privacy())

    async def asset(self, request: web.Request) -> web.StreamResponse:
        """The logo and the browser tab icon. No login needed: the login page shows them too."""
        name = "logo.png" if request.path == "/logo.png" else "favicon.png"
        return web.FileResponse(os.path.join(ASSETS, name), headers={"Cache-Control": "public, max-age=86400"})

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
        if name == "renames":       # the old Renames tab is now Rewards > Rename
            raise web.HTTPFound(f"/s/{server.id}/rewards?view=rename")
        render = getattr(self, f"tab_{name}", None)
        if name not in dict(TABS) or render is None or (name in home.PAGES and not home.is_home(server.id)):
            raise web.HTTPNotFound()
        csrf = csrf_token(self.config.secret, session)
        labels = dict(TABS)
        nav, menu, sub, group = [], [], "", ""
        for key, label, pages in NAV:
            if not home.is_home(server.id):
                pages = tuple(p for p in pages if p not in home.PAGES)
            here = name == key or name in pages
            nav.append(f'<a href="/s/{server.id}/{pages[0] if pages else key}"'
                       f'{' class="active" aria-current="page"' if here else ""}>{e(label)}</a>')
            if pages:       # the phone menu: a section heading, then its sub tabs
                menu.append(f'<details class="mgrp"{" open" if here else ""}><summary>{e(label)}</summary>' + "".join(
                    f'<a href="/s/{server.id}/{p}"{' class="active" aria-current="page"' if p == name else ""}>'
                    f'{e(labels[p])}</a>' for p in pages) + "</details>")
            else:
                menu.append(f'<a class="mtop{" active" if here else ""}" href="/s/{server.id}/{key}"'
                            f'{' aria-current="page"' if here else ""}>{e(label)}</a>')
            if here and pages:
                group = label
                sub = '<nav class="subtabs" aria-label="' + e(label) + '">' + "".join(
                    f'<a href="/s/{server.id}/{p}"{' class="active" aria-current="page"' if p == name else ""}>'
                    f'{e(labels[p])}</a>' for p in pages) + "</nav>"
        nav = "".join(nav)
        if name.startswith("stats"):
            first = await self.bot.db.stats_first_day(server.id)
            if first:
                since = date.fromisoformat(first[:10])
                sub = (f'<div class="subrow">{sub}'
                       + qtip(f"Stats counted since {since:%b} {since.day}, {since.year}.", down=True) + "</div>")
        bare = name.startswith(("stats", "events")) or name in ("audit_ai", "audit_barcodes")    # these pages carry their own headings
        parts = [] if name == "dashboard" else [sub] if bare else [sub + "<h1>{title}</h1>"]
        if request.query.get("msg"):
            parts.append(f'<div class="box">{e(request.query["msg"])}</div>')
        if request.query.get("err"):
            parts.append(f'<div class="box bad">{e(request.query["err"])}</div>')
        out = await render(server, member, csrf, request)
        tip, out = out if isinstance(out, tuple) else ("", out)      # a tab may return (title tooltip, body)
        if parts and parts[0].endswith("<h1>{title}</h1>"):
            parts[0] = parts[0].replace("<h1>{title}</h1>", f"<h1>{e(labels[name])}{qtip(tip) if tip else ''}</h1>")
        parts.append(out)
        title = f"{labels[name]} · {group}" if group and group != labels[name] else labels[name]
        bell = webbell.bell_html(server, await self.bot.db.open_requests(server.id))
        return self._page(title, "".join(parts), session, server, nav, "".join(menu), bell)

    def settings_form(self, server, section: str, settings, csrf: str, member=None, button: str = "Save",
                      tips: bool = False) -> str:
        """The section's settings. With `tips`, each help text is a ? tooltip beside the name and each On box a
        toggle switch (the Decrypt the Grid page)."""
        if tips:
            rows = []
            for key, label, help_text, kind in SECTIONS[section]:
                if kind == "times":
                    rows.append(round_times_card(key, settings[key], settings["decrypt_hint_mode"], help_text))
                    continue
                if kind == "slots":
                    rows.append(disk_slots_card(key, settings[key], help_text))
                    continue
                ctl = (f'<span class="muted">{e(home.NO_AI)}</span>' if self.no_ai(server, key) else
                       switch(key, settings[key]) if kind == "bool" else
                       rank_boxes(key, settings[key], settings.get("_ranks", ())) if kind == "ranks" else
                       control(server, key, kind, settings[key]))
                rows.append(f'<div class="field"><div class="tipname"><strong>{e(label)}</strong>'
                            f'{qtip(help_text) if help_text else ""}</div><div>{ctl}</div></div>')
            return (f'<form class="settings" method="post" action="/s/{server.id}/save/{section}">'
                    f'<input type="hidden" name="csrf" value="{csrf}">{"".join(rows)}<button>{e(button)}</button></form>')
        rows = []
        for key, label, help_text, kind in SECTIONS[section]:
            if key == "admin_role_id" and member is not None and not member.guild_permissions.administrator:
                rows.append(field(label, help_text, f'<span class="muted">{e(self.role_label(server, settings[key]))}'
                                                    ' (only Administrators can change it)</span>'))
                continue
            ctl = (f'<span class="muted">{e(home.NO_AI)}</span>' if self.no_ai(server, key)
                   else rank_boxes(key, settings[key], settings.get("_ranks", ())) if kind == "ranks"
                   else control(server, key, kind, settings[key]))
            if key in QTIP_FIELDS:
                rows.append(f'<div class="field"><div class="tipname"><strong>{e(label)}</strong>{qtip(help_text)}'
                            f'</div><div>{ctl}</div></div>')
                continue
            rows.append(field(label, help_text, ctl))
        return (f'<form class="settings" method="post" action="/s/{server.id}/save/{section}">'
                f'<input type="hidden" name="csrf" value="{csrf}">{"".join(rows)}<button>{e(button)}</button></form>')

    @staticmethod
    def no_ai(server, key: str) -> bool:
        """Whether this is a Gemini switch in a server that can't use Gemini."""
        return key in home.AI_SETTINGS and not home.is_home(server.id)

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
        members = sum(counts.values())
        # What the next Telemetry report covers so far: everything since the last 9 AM report (yesterday 9 AM
        # before 9 AM, today 9 AM after). Counted from the hourly Stats, which skip the report's excluded channels.
        now = datetime.now(grid.ZONE)
        before_report = now.time() < REPORT_HOUR
        report_day = today - timedelta(days=1) if before_report else today
        day = await db.stats_since(server.id, report_day.isoformat(), REPORT_HOUR.hour)
        day_label, day_tip = (("Since yesterday 9 AM", "Included in today's 9 AM Telemetry report") if before_report
                              else ("Since 9 AM today", "To be included in tomorrow's 9 AM Telemetry report"))

        def stat_row(label: str, totals: dict, tip: str = "") -> str:
            cells = [("Messages", totals["messages"]), ("In voice", f'{round(totals["voice_minutes"] / 60, 1)} h'),
                     ("Active programs", totals["people"]), ("Active renames", len(active))]
            return (f'<div class="stats"><p class="when">{e(label)}{qtip(tip) if tip else ""}</p>'
                    + "".join(f"<div><strong>{e(str(v))}</strong><span>{e(t)}</span></div>" for t, v in cells) + "</div>")
        segments = []
        for r in ranks:
            n = r["rank_number"]
            count = counts.get(n, 0)
            back, ink = RANK_RAMP[min(n, len(RANK_RAMP)) - 1]
            name = rank_role_name(server, r["role_id"], n)
            segments.append(f'<div style="flex:{max(count, 0.7)} 1 0;background:{back};color:{ink}" '
                            f'title="{e(name)}: {count}"><strong>{count}</strong>'
                            f'<span class="full">{e(name)}</span><span class="short">R{n}</span></div>')
        parts = [f'<p class="muted" style="margin:0 0 6px">Grid status for the last 7 days, Pacific time.</p>'
                 f'<h1>{members} programs on the Grid, {week["people"]} active this week</h1>'
                 f'<div class="spectrum" role="img" aria-label="Members per rank, from Rank 1 up">{"".join(segments)}</div>'
                 + stat_row("Last 7 days", week) + stat_row(day_label, day, day_tip)]
        parts.append('<div class="split dash"><div><h2>Modules</h2>' + self.dash_modules(server, settings) + "</div>"
                     "<div><h2>Games" + qtip("Click a dark bar to show what it hides.") + "</h2>" + await self.dash_games(server, settings, today, rnd) + "</div>"
                     + await self.dash_rotator(server, ranks, counts, today) + "</div>")
        return "".join(parts)

    def dash_modules(self, server, settings) -> str:
        """Every module, grouped, with a steady light: solid white when on, dark grey when off."""
        sid = server.id
        groups = (
            ("Server", (("Telemetry report", "report_enabled", "report_channel_id", "telemetry"),
                        ("Welcome messages", "welcome_enabled", "welcome_channel_id", "welcome"),
                        ("Daily thought", "status_enabled", "", "status"))),
            ("Games", (("Decrypt the Grid", "game_enabled", "game_channel_id", "game"),
                       ("Cipher Streak", "streak_enabled", "game_channel_id", "game"),
                       ("Glitch Hunt", "glitch_enabled", "game_channel_id", "glitch"),
                       ("Energy Surge", "surge_enabled", "surge_channel_id", "surge"),
                       ("Data Heist", "heist_enabled", "heist_channel_id", "heist"),
                       ("Recognizer Patrol", "recognizer_enabled", "recognizer_channel_id", "recognizer"),
                       ("Grid Trivia", "trivia_enabled", "trivia_channel_id", "trivia"),
                       ("Disc Check", "diskcheck_enabled", "diskcheck_channel_id", "diskcheck"),
                       ("Firewall Breach", "raid_enabled", "raid_channel_id", "raid"))),
            ("Rewards", (("Renames", "rename_enabled", "rename_channel_id", "rewards?view=rename"),
                         ("Mute", "mute_enabled", None, "rewards?view=mute"),
                         ("Shield", "shield_enabled", None, "rewards?view=shield"),
                         ("Gift Ciphers", "gift_enabled", None, "rewards?view=gift"),
                         ("Decrypt hints", "hint_enabled", None, "rewards?view=hint"))),
        )
        out = []
        for title, items in groups:
            out.append(f'<p class="mgroup">{e(title)}</p>')
            for label, flag, channel_key, link in items:
                if link in home.PAGES and not home.is_home(sid):
                    continue
                on = bool(settings[flag])
                where = (channel_name(server, settings[channel_key]) if channel_key
                         else '<span class="muted">member list</span>' if channel_key == ""
                         else '<span class="muted">shop post</span>')
                if channel_key in ("surge_channel_id", "heist_channel_id", "recognizer_channel_id", "trivia_channel_id",
                                   "diskcheck_channel_id", "raid_channel_id") \
                        and not settings[channel_key]:
                    where = '<span class="muted">game channel</span>'
                out.append(f'<div class="module{"" if on else " is-off"}"><span class="light{" on" if on else ""}" '
                           f'role="img" aria-label="{"On" if on else "Off"}"></span>'
                           f'<b><a href="/s/{sid}/{link}">{e(label)}</a></b><span class="muted">{where}</span></div>')
        return "".join(out)

    async def dash_games(self, server, settings, today, rnd) -> str:
        """A card for each game that's on, with today's state. Answers sit behind click-to-show spoilers."""
        db = self.bot.db
        sid = server.id
        day = today.isoformat()
        cards = []

        def card(name: str, link: str, lines: list[str]) -> str:
            return (f'<div class="gcard"><h3><a href="/s/{sid}/{link}">{e(name)}</a></h3>'
                    + "".join(f"<p>{line}</p>" for line in lines) + "</div>")

        if settings["game_enabled"]:
            if rnd is None:
                slots = rules.active_slots(settings["decrypt_times"])
                lines = ["No round yet today." + (f" The first posts at {rules.slot_label(slots[0])} Pacific."
                                                  if slots else " No round times are on.")]
            else:
                state = (f"Solved by {short_name(server, rnd['winner_id'])}" if rnd["winner_id"]
                         else ("Closed, unsolved" if rnd["closed"] else "In progress"))
                if len(rules.active_slots(settings["decrypt_times"])) > 1:
                    state = f"{rules.slot_label(rnd['slot'])} round: {state[0].lower()}{state[1:]}"
                lines = [f"Word: {spoiler('<code>' + e(rnd['word']) + '</code>')}",
                         f"{state}, {rnd['guesses']} guess{'es' if rnd['guesses'] != 1 else ''}, "
                         f"{rnd['hints_revealed']} hint{'s' if rnd['hints_revealed'] != 1 else ''} out."]
                if rnd["clue"]:
                    lines.append(f"Clue: {spoiler(e(rnd['clue']))}")
            if settings["streak_enabled"]:
                monday = grid.week_start(today)
                solved = await db.solved_days(sid, monday.isoformat(), (monday + timedelta(days=6)).isoformat(),
                                              settings["streak_needs"])
                lines.append(f"Cipher Streak: {len(solved)} of 7 days solved this week.")
            cards.append(card("Decrypt the Grid", "game", lines))

        if settings["glitch_enabled"]:
            posted = [g for g in await db.recent_glitches(sid, 20) if g["day"] == day]
            waiting = [g for g in await db.upcoming_glitches(sid) if g["day"] == day]
            lines = []
            for g in reversed(posted):
                who = (f"caught by {short_name(server, g['winner_id'])}" if g["winner_id"]
                       else ("faded" if g["ended"] else "up now"))
                lines.append(f"{clock(g['posted_at'])}: {who}, {g['reward']} Ciphers.")
            if waiting:
                lines.append("Still to come: " + spoiler(e(", ".join(clock(g["spawn_at"]) for g in waiting))))
            cards.append(card("Glitch Hunt", "glitch", lines or ["No glitches left today."]))

        if settings["surge_enabled"]:
            running = await db.open_surges(sid)
            if running:
                cur = running[-1]
                start = datetime.fromisoformat(cur["week"]).date()
                totals = await db.activity_totals(sid, start.isoformat(),
                                                  surge_rules.last_day(start, surge_days_of(cur)).isoformat())
                progress = {"messages": totals["messages"], "voice": totals["voice_minutes"]}
                goals = surge_rules.goals_for(cur["kind"], cur["target"], cur["voice_target"])
                lines = [f"{e(surge_rules.amount_text(u, progress.get(u, 0)))} of {e(surge_rules.goal_text(u, t))} "
                         f"({surge_rules.percent(progress.get(u, 0), t)}%)" for u, t in goals.items()]
                if cur["hit_at"]:
                    level = (surge_rules.overcharge_level(progress, goals, surge_steps_of(cur))
                             if cur["overcharge_bonus"] else 1)
                    pays = surge_rules.overcharge_reward(cur["payout"], cur["overcharge_bonus"], level)
                    lines.append((f"Overcharged x{level}, " if level >= 2 else "Goal hit, ")
                                 + f"pays {pays} Ciphers when the surge ends.")
                else:
                    lines.append(f"Pays {cur['payout']} Ciphers if hit.")
            else:
                lines = ["No surge running right now."]
            cards.append(card("Energy Surge", "surge", lines))

        if settings["heist_enabled"]:
            open_now = await db.open_heists(sid)
            if open_now:
                cur = open_now[-1]
                stakes = await db.heist_stakes(cur["id"])
                vault = heist_rules.vault_total(cur["seed"], cur["carry_in"], stakes)
                pct = heist_rules.chance(len(stakes), settings["heist_base_chance"], settings["heist_chance_per_member"],
                                         settings["heist_max_chance"])
                cracks = pacific(heist_crack_time(cur, settings).astimezone(timezone.utc).isoformat())
                lines = [f"Vault: {vault} Ciphers, {len(stakes)} crew, {pct}% chance.", f"Cracks {cracks} Pacific."]
            else:
                lines = ["No vault open right now."]
            cards.append(card("Data Heist", "heist", lines))

        if settings["recognizer_enabled"]:
            quiz = await db.quiz_for_day(sid, day)
            if quiz is None:
                lines = [f"No quiz yet today. It posts at {settings['recognizer_hour'] % 12 or 12} "
                         f"{'AM' if settings['recognizer_hour'] < 12 else 'PM'} Pacific."]
            else:
                guesses = await db.quiz_guesses(quiz["id"])
                right = sum(1 for g in guesses if g["correct"])
                lines = [f"Author: {spoiler(short_name(server, quiz['author_id']))}",
                         f"{right} of {len(guesses)} guessed right, " + ("revealed." if quiz["closed"]
                                                                          else f"open until {clock(quiz['closes_at'])}.")]
            cards.append(card("Recognizer Patrol", "recognizer", lines))

        if settings["trivia_enabled"]:
            tr = await db.trivia_for_day(sid, day)
            if tr is None:
                lines = ["No round today yet." if trivia_rules.is_trivia_day(today, trivia_rules.parse_days(settings["trivia_days"]))
                         else "No round today (not a trivia day)."]
            else:
                questions = trivia_rules.load(tr["questions"])
                players = await db.trivia_players(tr["id"]) if not tr["closed"] else len(await db.trivia_results(tr["id"]))
                lines = [f"{len(questions)} questions, {players} player{'s' if players != 1 else ''}, "
                         + ("results posted." if tr["closed"] else f"results at {clock(tr['closes_at'])}.")]
                qa = "".join(f"<li>{e(q.text)}<br>{spoiler(e(q.choices[q.answer]))}</li>" for q in questions)
                lines.append(f"<details><summary>Questions and answers</summary><ol>{qa}</ol></details>")
            cards.append(card("Grid Trivia", "trivia", lines))

        if settings["diskcheck_enabled"]:
            open_rounds = await db.open_disk_rounds(sid)
            if open_rounds:
                lines = []
                for r in open_rounds:
                    players = await db.disk_guesses(r["id"])
                    solved = sum(1 for p in players if p["solved_at"])
                    label = f"{r['title']} ({r['year']})" if r["year"] else r["title"]
                    lines += [f"Film: {spoiler(e(label))}",
                              f"{solved} of {len(players)} identified it, open until {clock(r['closes_at'])}."]
            else:
                nxt = disk_rules.next_start(settings["diskcheck_slots"], datetime.now(timezone.utc), grid.ZONE)
                lines = [f"Next round {e(disk_rules.slot_label(nxt.weekday(), nxt.strftime('%H:%M')))} Pacific."
                         if nxt else "No round times are on."]
            cards.append(card("Disc Check", "diskcheck", lines))

        if settings["raid_enabled"]:
            cards.append(card("Firewall Breach", "raid", await webraid.dash_lines(db, sid)))

        if not cards:
            cards.append('<p class="muted">No games are on.</p>')
        return "".join(cards)

    async def dash_rotator(self, server, ranks, counts, today) -> str:
        """Programs by rank, top Energy today and top Cipher Shard holders, turning every 30 seconds."""
        db = self.bot.db
        rank_rows = [[(f"Rank {r['rank_number']}", r["rank_number"]),
                      (e(rank_role_name(server, r["role_id"], r["rank_number"])), r["rank_number"]),
                      (str(counts.get(r["rank_number"], 0)), counts.get(r["rank_number"], 0))] for r in ranks]
        energy = await db.energy_by_member(server.id, today.isoformat(), today.isoformat())
        top_energy = sorted(((v, uid) for uid, v in energy.items() if v > 0), key=lambda x: (-x[0], x[1]))[:10]
        energy_rows = [[(str(i), i), (short_name(server, uid), uid), (f"{v:,}", v)]
                       for i, (v, uid) in enumerate(top_energy, 1)]
        shard_rows = [[(str(i), i), (short_name(server, r["user_id"]), r["user_id"]), (f"{r['cipher_shards']:,}", r["cipher_shards"])]
                      for i, r in enumerate(await db.top_shards(server.id, 10), 1)]
        panes = (
            ("Programs by rank", "Ranks", table("byrank", [("Rank", None), ("Role", None), ("Members", None, "n")],
                                                rank_rows, "No ranks yet.", search=False)),
            ("Top Energy today", "Energy", table("topenergy", [("#", None), ("Program", None), ("Energy", None, "n")],
                                                 energy_rows, "No Energy earned yet today.", search=False)
),
            ("Top Cipher Shard holders", "Ciphers", table("topshards", [("#", None), ("Program", None), ("Ciphers", None, "n")],
                                                          shard_rows, "Nobody holds any Cipher Shards yet.", search=False)),
        )
        nav = "".join(f'<button type="button" class="plain" data-i="{i}"{' aria-pressed="true"' if i == 0 else ""}>{e(short)}</button>'
                      for i, (_, short, _) in enumerate(panes))
        body = "".join(f'<section class="rot-pane" data-i="{i}"><h2>{e(title)}</h2>{html}</section>'
                       for i, (title, _, html) in enumerate(panes))
        return (f'<div class="rotator" data-every="30"><div class="rot-nav" aria-label="Show panel">{nav}'
                f'<span class="rot-bar"><i></i></span></div>{body}</div>')

    async def tab_stats(self, server, member, csrf, request) -> str:
        return await webstats.render(self.bot, server, "overview", request)

    async def tab_stats_messages(self, server, member, csrf, request) -> str:
        return await webstats.render(self.bot, server, "messages", request)

    async def tab_stats_voice(self, server, member, csrf, request) -> str:
        return await webstats.render(self.bot, server, "voice", request)

    async def tab_stats_media(self, server, member, csrf, request) -> str:
        return await webstats.render(self.bot, server, "media", request)

    async def tab_stats_emoji(self, server, member, csrf, request) -> str:
        return await webstats.render(self.bot, server, "emoji", request)

    async def tab_stats_channels(self, server, member, csrf, request) -> str:
        return await webstats.render(self.bot, server, "channels", request)

    async def tab_stats_members(self, server, member, csrf, request) -> str:
        return await webstats.render(self.bot, server, "members", request)

    async def tab_stats_games(self, server, member, csrf, request) -> str:
        return await webstats.render(self.bot, server, "games", request)

    async def tab_ranks(self, server, member, csrf, request) -> tuple[str, str]:
        db = self.bot.db
        ranks = await db.list_ranks(server.id)
        settings = await db.get_settings(server.id)
        head = "".join(f"<th>{h}</th>" for h in ("Rank", "Discord role", "Messages", "Energy", "Wins",
                                                  "Weekly upkeep (Energy)", "Rank bonus"))
        body = []
        for r in ranks:
            n = r["rank_number"]
            values = {**dict(r), "min_energy": max(r["min_energy"], r["min_xp"])}
            body.append(f"<tr><td>{n}</td><td>{select(f'role_{n}', roles(server), r['role_id'], 'no role')}</td>"
                        + "".join(f"<td>{number(f'{k}_{n}', values[k])}</td>"
                                  for k in ("min_messages", "min_energy", "min_wins", "weekly_upkeep"))
                        + f'<td><label style="white-space:nowrap">x {number(f"bonus_{n}", rankbonus.multiplier(settings, n), 1, rankbonus.MOST)}</label></td></tr>')
        return (
            "Role names always come from Discord. Ranks 1 to 5 are permanent once reached; ranks with "
            f'weekly upkeep drop one rank on Monday if it was missed, never below Rank {settings["demotion_floor"]}. '
            "Energy counts everything: messages, images, voice, Go Live and game wins.", (
            f'<form method="post" action="/s/{server.id}/ranks">{self.hidden(csrf)}<table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table><button>Save ranks</button></form>'
            '<div class="row" style="margin-top:20px">'
            f'<form class="inline" method="post" action="/s/{server.id}/ranks/add">{self.hidden(csrf)}'
            '<button class="plain">Add a rank</button></form>'
            f'<form class="inline" method="post" action="/s/{server.id}/ranks/remove">{self.hidden(csrf)}'
            '<button class="warn">Remove the highest rank</button></form></div>'
            + self.rank_bonus_form(server, settings, csrf)
        ))

    def rank_bonus_form(self, server, settings, csrf: str) -> str:
        """Which games multiply winnings by rank, one switch each, with what the bonus covers there."""
        on = rankbonus.parse(settings[rankbonus.SETTING])
        rows = "".join(
            f'<div class="field"><div class="tipname"><strong>{e(name)}</strong>{qtip(covers)}</div>'
            f'<div>{toggle(f"rank_bonus_{game}", game in on)}</div></div>' for game, name, covers in rankbonus.GAMES)
        return ('<h2 id="rank-bonus">Rank bonus</h2><p class="muted">In these games, the Cipher Shards a member wins '
                'are multiplied by the Rank bonus in the table above. '
                'Energy is never multiplied. A change counts for every payout from then on, rounds already running '
                'included. Data Heist can\'t have it, because its payout is the crew\'s own stakes.</p>'
                f'<form class="settings" method="post" action="/s/{server.id}/save/rank_bonus">{self.hidden(csrf)}'
                f'{rows}<button>Save rank bonus</button></form>')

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
                (str(m["energy"]), m["energy"]), (str(energy_week), energy_week),
                (str(m["messages_total"]), m["messages_total"]),
                (f'{m["voice_minutes_total"] / 60:.1f}', m["voice_minutes_total"]),
                (str(m["game_wins"]), m["game_wins"]), (str(m["cipher_shards"]), m["cipher_shards"]),
                (pacific(hold) if hold else "—", hold or ""),
            ])
        tools = (f'<h2>Adjust a member</h2><form class="settings" method="post" action="/s/{server.id}/member">'
                 f'{self.hidden(csrf)}'
                 + field("Member", "", select("user_id", sorted(((x.id, x.display_name) for x in server.members if not x.bot),
                                                                 key=lambda p: p[1].lower()), None, "pick a member"))
                 + field("What", "Hold skips the weekly upkeep check for that many days (0 clears it). Cipher Shards adds, "
                                 "or with a negative number takes, Cipher Shards.",
                         select("action", [("hold", "Upkeep hold (days)"), ("shards", "Cipher Shards (+/-)")], "hold"))
                 + field("Amount", "", '<input type="number" name="value" value="0" min="-10000" max="10000">')
                 + "<button>Apply</button></form>")
        people = sorted(((x.id, x.display_name) for x in server.members if not x.bot), key=lambda p: p[1].lower())
        tools += (f'<h2>Delete a member\'s data</h2><p class="sub">For a deletion request. This removes everything MCP '
                  "stores about them in this server: Energy, rank, Cipher Shards, activity and voice counts, game "
                  "history, rewards, renames and event signups. If they're still here, they go back to Rank 1. Audit "
                  "log entries stay until they expire, and a Recognizer Patrol opt-out stays so their messages aren't "
                  "quoted. It can't be undone.</p>"
                  f'<form class="settings" method="post" action="/s/{server.id}/member/forget">{self.hidden(csrf)}'
                  + field("Member", "", select("user_id", people, None, "pick a member"))
                  + field("Or a user ID", "For someone who has left the server.",
                          '<input class="text" type="text" name="user_id_text" inputmode="numeric" maxlength="20">')
                  + field("Confirm", "", checkbox("confirm", False, "Delete their data for good"))
                  + '<button>Delete data</button></form>')
        return (table("members", [("Member", "text"), ("Rank", "num"), ("Energy", "num"),
                                  ("Energy, 7 days", "num"), ("Messages", "num"), ("Voice hours", "num"),
                                  ("Wins", "num"), ("Ciphers", "num"), ("Hold until", "text")], rows,
                      "Nobody yet. Run /mcp sync in Discord first.") + tools)

    async def tab_activity(self, server, member, csrf, request) -> tuple[str, str]:
        db = self.bot.db
        w = grid.weights(await db.get_xp_weights(server.id))

        def every(points_key: str, minutes_key: str) -> str:
            return (f'<span class="row" style="margin:0">{number(points_key, w[points_key], 0, 10000)} Energy every '
                    f'{number(minutes_key, w[minutes_key], 1, 10000)} minutes</span>')

        def once_every(points_key: str, seconds_key: str) -> str:
            return (f'<span class="row" style="margin:0">{number(points_key, w[points_key], 0, 10000)} Energy, once every '
                    f'{number(seconds_key, w[seconds_key], 0, 10000)} seconds</span>')

        rows = "".join([
            field("Message", "A message with no image, GIF or file. One per member counts in each window.",
                  once_every("message", "message_cooldown")),
            field("Image, GIF or file", "A message with an image, GIF or file earns this instead of the message Energy. "
                  "It has its own window.", once_every("media", "media_cooldown")),
            field("Voice", "Eligible minutes: unmuted, undeafened, not AFK, with someone else there.",
                  every("voice_points", "voice_minutes")),
            field("Go Live", "Extra Energy while streaming, on top of voice.", every("stream_points", "stream_minutes")),
            field("Energy for a Decrypt the Grid win", "", number("game_win", w["game_win"], 0, 10000)),
        ])
        excluded = await db.channels_flagged(server.id, "excluded_from_xp")
        return ("Voice counts while unmuted, undeafened, outside the AFK channel and with someone else "
                "in the channel.", f'<form class="settings" method="post" action="/s/{server.id}/weights">{self.hidden(csrf)}{rows}'
                '<button>Save weights</button></form>'
                + self.flag_section(server, csrf, "excluded_from_xp", excluded, "Channels that earn no Energy",
                                    "activity"))

    def flag_section(self, server, csrf: str, flag: str, ids: set[int], title: str, tab: str,
                     add_label: str = "Exclude", remove_label: str = "Include again", channels=None) -> str:
        rows = [[(channel_name(server, cid), cid),
                 (f'<form class="inline" method="post" action="/s/{server.id}/flag">'
                  f'{self.hidden(csrf, flag=flag, channel_id=cid, value=0, tab=tab)}<button class="plain">{e(remove_label)}</button></form>', 0)]
                for cid in sorted(ids)]
        add = (f'<form class="inline" method="post" action="/s/{server.id}/flag">{self.hidden(csrf, flag=flag, value=1, tab=tab)}'
               f'{select("channel_id", channels if channels is not None else any_channels(server), None, "pick a channel or category" if channels is None else "pick a channel")}'
               f'<button>{e(add_label)}</button></form>')
        return f"<h2>{e(title)}</h2>" + table(f"flag_{flag}", [("Channel", None), ("", None)], rows, "None.",
                                              search=False) + add

    async def tab_telemetry(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        excluded = await db.channels_flagged(server.id, "excluded_from_report")
        watches = await db.list_watches(server.id)
        options = any_channels(server)
        by_target: dict[int, list[str]] = {}
        for w in watches:
            by_target.setdefault(w["target_id"], []).append(w["kind"])
        rows = []
        for target_id, kinds in by_target.items():
            fid = f"watch{target_id}"
            rows.append([
                (select("target_id", options, target_id).replace("<select ", f'<select form="{fid}" '), target_id),
                (kind_picker(kinds, fid), watch_label(kinds)),
                (f'<form id="{fid}" class="inline" method="post" action="/s/{server.id}/watch">'
                 f'{self.hidden(csrf, action="change", target=target_id)}<button class="plain">Save</button></form> '
                 f'<form class="inline" method="post" action="/s/{server.id}/watch">'
                 f'{self.hidden(csrf, action="remove", target=target_id)}<button class="warn">Remove</button></form>', 0)])
        add = (f'<form class="inline" method="post" action="/s/{server.id}/watch">{self.hidden(csrf, action="add")}'
               f'{select("target_id", any_channels(server), None, "pick a channel or category")}'
               f'{kind_picker(["messages"])}<button>Add watch</button></form>')
        return (self.settings_form(server, "telemetry", settings, csrf)
                + f'<form class="inline" method="post" action="/s/{server.id}/run">{self.hidden(csrf, action="report_test")}'
                  '<button class="plain">Post a test report in the audit channel</button></form>'
                + "<h2>Sector watches" + qtip("Count images, videos, messages or voice in one channel or "
                                                "category. They count even in channels left out of the report.") + "</h2>"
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
            later = await db.late_solves(r["id"]) if r["winner_id"] else 0
            if later:
                state += f" (+{later} after)"
            source = {"gemini": "Gemini", "list": "Word list"}.get(r["word_source"] or "", "—")
            rounds.append([(e(r["day"]), r["day"]), (e(rules.slot_label(r["slot"])), r["slot"]),
                           (f"<code>{e(r['word'])}</code>", r["word"]), (source, source), (state, ""),
                           (str(r["guesses"]), r["guesses"]), (str(r["shards_awarded"] or "—"), r["shards_awarded"] or 0)])
        word_rows = [[(f"<code>{e(w['word'])}</code>", w["word"]), (e(w["clue"] or "Gemini writes one"), w["clue"] or ""),
                      (e(w["last_used"] or "never"), w["last_used"] or ""),
                      (f'<form class="inline" method="post" action="/s/{server.id}/word">'
                       f'{self.hidden(csrf, action="remove", word=w["word"])}<button class="plain">Remove</button></form>', 0)]
                     for w in words]
        add = (f'<form class="inline" method="post" action="/s/{server.id}/word">{self.hidden(csrf, action="add")}'
               '<input class="text" name="word" placeholder="Word (4 to 10 letters)" maxlength="10" required>'
               '<input class="text" name="clue" placeholder="Clue (optional)" maxlength="100"><button>Add word</button></form>')
        now = datetime.now(timezone.utc)
        sample = sample_decrypt(settings, now)
        plays = request.query.get("view") == "plays"
        views = ('<nav class="subtabs views" aria-label="Decrypt the Grid">'
                 + "".join(f'<a href="/s/{server.id}/game{q}"{' class="active" aria-current="page"' if on else ""}>{label}</a>'
                           for label, q, on in (("Settings", "", not plays), ("Plays", "?view=plays", plays)))
                 + "</nav>")
        if plays:
            return (views + "<h2 style=\"margin-top:8px\">Recent rounds</h2>"
                    + table("rounds", [("Day", "text"), ("Round", "text"), ("Word", "text"), ("From", "text"), ("Winner", None), ("Guesses", "num"),
                                       ("Ciphers", "num")], rounds, "No rounds yet.", search=False)
                    + f"<h2>Word list ({len(words)})</h2><p class='muted'>Words aren't reused for 90 days. "
                    + ("Gemini picks each round's word; this list is the fallback.</p>" if settings["decrypt_ai"] and home.is_home(server.id)
                       else "Gemini words are off, so every word comes from this list.</p>") + add
                    + table("words", [("Word", "text"), ("Clue", "text"), ("Last used", "text"), ("", None)], word_rows,
                            "The list is empty; the built-in words load with the first round."))
        return (views + self.with_preview(
                    self.settings_form(server, "game", settings, csrf, tips=True)
                    + self.run_button(server, csrf, "game_start", "Start a round now"),
                    '<div>' + self.preview(server, sample, f"How the {rules.slot_label(sample_round(now, settings)['slot'])} round "
                                 "looks when it posts. Hint and next-round times follow each round's length. The word "
                                 "is a sample.",
                                 where="#decrypt-the-grid (temporary)" if settings["decrypt_category_id"] else None,
                                 settings=settings, game="decrypt", csrf=csrf)
                    + self.preview(server, sample_decrypt_results(settings, now),
                                   "The results post when a round ends"
                                   + ("" if settings["decrypt_results"] else " (off: turn on Round results post)")
                                   + ". The members are samples.",
                                   channel_key="decrypt_announce_channel_id", settings=settings,
                                   game="decrypt_results", csrf=csrf) + '</div>')
                + '<p class="muted">Rewards: a base of 4 Cipher Shards (3 after the first letter, 2 after the clue, '
                  '1 after the last letter and still 1 after the scrambled middle letters)'
                + (f' times the winner\'s rank multiplier: {rankbonus.describe(settings)}' if rankbonus.span(settings, "decrypt") else ', with no rank bonus')
                + f' (<a href="/s/{server.id}/ranks#rank-bonus">change</a>). A third win in '
                  'one week adds 5. Every win also gives Energy. Wins from the day\'s second round on pay the Reward '
                  'in later rounds percent. When every day from Monday to Sunday is solved, the Cipher Streak pays '
                  'everyone at Rank 2 and up.</p>')

    def preview(self, server, sample, note: str, where: Optional[str] = None, channel_key: Optional[str] = None,
                settings=None, game: Optional[str] = None, csrf: str = "", below: str = "") -> str:
        """The "Preview in #channel" column: a game's post drawn as Discord shows it. `sample` is what a
        sample_* function returns; the channel is `channel_key`'s, else the game channel. With `game`, an Edit text
        box under it rewrites the post (posttext), and the preview follows as you type. `below` is html to
        put between the note and that box."""
        embed, extra, posted = sample
        if where is None:
            cid = (settings[channel_key] if channel_key else None) or settings["game_channel_id"]
            channel = server.get_channel(cid) if cid else None
            where = f"#{channel.name}" if channel is not None else "the game channel"
        drawn = embed_html(embed, server, extra.get("buttons", ()), now=posted, menu=extra.get("menu"))
        editor = self.post_editor(server, game, settings, csrf) if game else ""
        return (f'<div><h2 style="margin-top:0">Preview in {e(where)}</h2><div class="discord"><div class="av"></div>'
                '<div class="dmsg"><b>Master Control Program</b><div class="drawn">' + drawn + '</div></div></div>'
                f'<p class="muted">{e(note)}</p>{below}{editor}</div>')

    def post_editor(self, server, game: str, settings, csrf: str) -> str:
        """The Edit text box under a game's preview."""
        saved = settings[posttext.setting_key(game)]
        text = posttext.template_for(game, saved)
        chips = "".join(f'<li><button type="button" class="chip" data-insert="{{{e(name)}}}">{{{e(name)}}}</button>'
                        f'<span>{e(what)}</span></li>' for name, what in posttext.VARIABLES[game])
        state = "Edited" if saved else "Built-in text"
        reset = (f'<button class="plain" name="action" value="reset" formnovalidate>Reset to built-in</button>'
                 if saved else "")
        return (f'<details class="postedit"><summary>Edit text <span class="tag{"" if saved else " off"}">{state}</span>'
                f'</summary><form method="post" action="/s/{server.id}/posttext" data-preview="/s/{server.id}/posttext/preview">'
                f'{self.hidden(csrf, game=game)}'
                '<p class="muted">The first line, starting with <code>#</code>, is the title. <code>##</code> starts a '
                'full-width section and <code>###</code> a small side-by-side box. Press a value to put it where the '
                'cursor is; it fills in live when the post is made. Discord markdown works (<code>**bold**</code>, '
                '<code>*italic*</code>). A section that comes out empty is left out.</p>'
                f'<textarea name="text" rows="16" maxlength="{posttext.TEMPLATE_MAX}" spellcheck="true" '
                f'aria-label="Post text">{e(text)}</textarea>'
                f'<p class="perr" role="status" aria-live="polite"></p>'
                f'<h3>Values</h3><ul class="chips">{chips}</ul>'
                f'<div class="pbtns"><button name="action" value="save">Save text</button>{reset}</div>'
                + ('<p class="muted">Each round\'s results post uses this text when the round ends.</p>'
                   if game == "decrypt_results" else
                   '<p class="muted">Only the post while the game is running uses this text. Solved, closed and result '
                   'posts keep their own wording. A post already up picks up the new text the next time it updates.</p>')
                + '</form></details>')

    def with_preview(self, left: str, preview: str) -> str:
        return f'<div class="split"><div>{left}</div>{preview}</div>'

    def run_button(self, server, csrf: str, action: str, label: str) -> str:
        return (f'<form class="inline" method="post" action="/s/{server.id}/run">{self.hidden(csrf, action=action)}'
                f'<button class="plain">{e(label)}</button></form>')

    async def tab_glitch(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        flagged = await db.channels_flagged(server.id, "glitch_spawn")
        today = grid.local_day().isoformat()
        upcoming = [g for g in await db.upcoming_glitches(server.id) if g["day"] == today]
        soon = (", ".join(pacific(g["spawn_at"]).split(" ", 1)[-1] for g in upcoming) if upcoming
                else "none left today")
        rows = []
        for g in await db.recent_glitches(server.id, 20):
            who = member_name(server, g["winner_id"]) if g["winner_id"] else ("faded" if g["ended"] else "up now")
            rows.append([(pacific(g["posted_at"]), g["posted_at"]), (channel_name(server, g["channel_id"]), g["channel_id"] or 0),
                         (str(g["reward"]), g["reward"]), (who, "")])
        where = "#glitch-hunt (temporary)" if settings["glitch_category_id"] else \
            "a random glitch channel" if flagged else None
        return (self.with_preview(
                    self.settings_form(server, "glitch", settings, csrf)
                    + self.run_button(server, csrf, "glitch_now", "Spawn a glitch now"),
                    self.preview(server, sample_glitch(settings, datetime.now(timezone.utc)),
                                 "How a glitch looks when it appears. The reward shown is halfway between the "
                                 "smallest and biggest; each glitch draws its own.", where=where, settings=settings,
                                 game="glitch", csrf=csrf))
                + f"<p class='muted'>Still to come today (Pacific): {e(soon)}. Times for a day are drawn at its start, "
                  "so changes here apply from tomorrow. A glitch gives Cipher Shards only, not a game win.</p>"
                + self.flag_section(server, csrf, "glitch_spawn", flagged, "Channels glitches can appear in", "glitch",
                                    add_label="Add", remove_label="Remove", channels=text_channels(server))
                + "<p class='muted'>Each glitch picks one of these at random. With none, glitches use the game "
                  "channel.</p><h2>Recent glitches</h2>"
                + table("glitches", [("When (Pacific)", None), ("Channel", None), ("Ciphers", "num"), ("Caught by", None)],
                        rows, "No glitches yet.", search=False))

    async def tab_surge(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        today = grid.local_day()
        monday = grid.week_start(today)
        when = surge_rules.schedule_text(settings["surge_start_day"], settings["surge_hour"])
        cog = self.bot.get_cog("EnergySurge")
        running = await db.open_surges(server.id)
        current = running[-1] if running else None
        planned = settings["surge_next_start"]
        if settings["surge_start_day"] == surge_rules.RANDOM_DAY and planned:
            day = datetime.fromisoformat(planned)
            when = f"{surge_rules.DAY_NAMES[day.weekday()]}, {day:%b} {day.day}, at {surge_rules.hour_text(settings['surge_hour'])} Pacific (drawn at random; members don't see this)"
        if current is not None and cog is not None:
            progress = await cog.progress(server.id, current)
            goals = surge_rules.goals_for(current["kind"], current["target"], current["voice_target"])
            parts = [f"{surge_rules.amount_text(u, progress.get(u, 0))} of {surge_rules.goal_text(u, t)} "
                     f"({surge_rules.percent(progress.get(u, 0), t)}%)" for u, t in goals.items()]
            if current["overcharge_bonus"] and surge_rules.all_hit(progress, goals):
                level = surge_rules.overcharge_level(progress, goals, surge_steps_of(current))
                parts.append(f"overcharge x{level}, paying "
                             f"{surge_rules.overcharge_reward(current['payout'], current['overcharge_bonus'], level)} each")
            label = surge_rules.week_label(datetime.fromisoformat(current["week"]).date(), surge_days_of(current))
            now_text = f"<p>This surge ({e(label)}): {e(', '.join(parts))}.</p>"
        else:
            now_text = f"<p class='muted'>No surge running. The next one posts {e(when)}.</p>"
        auto_text = ""
        settings = dict(settings)
        random_days = settings["surge_random_days"]
        if (settings["surge_auto_adjust"] or random_days) and cog is not None:
            start, kind, days, plan = settings["_surge_plan"] = await self.surge_plan(cog, server, settings)
            parts = []
            for unit, (goal, step, pending, weekly) in plan.items():
                text = f"<strong>{e(surge_rules.goal_text(unit, goal))}</strong>"
                if random_days and weekly and weekly != goal:
                    text += f" ({days}/7 of {e(surge_rules.goal_text(unit, weekly))} a week)"
                if step and step != goal:
                    text += f" (overcharge every {e(surge_rules.goal_text(unit, step))} past it)"
                if pending:
                    text += f", or {e(surge_rules.goal_text(unit, pending))} if the running surge hits its goal"
                parts.append(text)
            if random_days:
                head = (f"Next surge: {e(surge_rules.week_label(start, days))}, "
                        f"<strong>{e(surge_rules.length_text(days))}</strong> (drawn at random; members don't see "
                        f"this), aims for ")
            else:
                head = f"Auto-adjust: the next surge (week of {e(surge_rules.week_label(start))}) aims for "
            auto_text = f"<p>{head}{' and '.join(parts)}.</p>"
        first = monday - timedelta(days=28)
        totals = await db.activity_totals(server.id, first.isoformat(), (monday - timedelta(days=1)).isoformat())
        avg = (f"<p class='muted'>The last four full weeks averaged {totals['messages'] // 4:,} messages and "
               f"{totals['voice_minutes'] / 240:,.0f} voice hours a week (counting only activity that earns Energy).</p>")
        rows = []
        for r in await db.recent_surges(server.id):
            state = ("hit" if r["hit_at"] else "in progress") if not r["closed"] else (
                f"hit, {r['paid_count'] or 0} paid" if r["hit_at"] else "missed")
            if r["closed"] and r["hit_at"] and (r["overcharge_level"] or 0) >= 2 and r["overcharge_bonus"]:
                state = f"overcharged x{r['overcharge_level']}, {r['paid_count'] or 0} paid"
            pay = r["paid_reward"] if r["paid_reward"] is not None else r["payout"]
            run_days = surge_days_of(r)
            rows.append([(e(r["week"]), r["week"]), (str(run_days), run_days),
                         (e(surge_rules.goals_text(surge_rules.goals_for(r["kind"], r["target"], r["voice_target"]))), r["target"]),
                         (e(state), state), (str(pay), pay)])
        return (self.with_preview(
                    self.settings_form(server, "surge", settings, csrf)
                    + self.run_button(server, csrf, "surge_start", "Post this week's surge now"),
                    self.preview(server, sample_surge(settings, datetime.now(timezone.utc)),
                                 ("How the next surge looks when it posts, with its length and goal. The bars "
                                  "fill as the surge goes on." if settings["surge_auto_adjust"] or random_days else
                                  "How a new surge looks when it posts, with today's goal settings. The bars fill as "
                                  "the week goes on."), channel_key="surge_channel_id", settings=settings, game="surge",
                                 where="#energy-surge (temporary)" if settings["surge_category_id"] else None,
                                 csrf=csrf))
                + now_text + auto_text + avg
                + "<p class='muted'>Goal changes apply from the next surge. Payouts are made the moment a surge "
                  "ends (midnight Pacific after its last day), if it hit its goal. If you move the start day, the surge already running finishes its days first, "
                  "and the new schedule starts after it.</p><h2>Recent surges</h2>"
                + table("surges", [("Week of", "text"), ("Days", "num"), ("Goal", None), ("Result", None),
                                   ("Payout", "num")], rows,
                        "No surges yet.", search=False))

    @staticmethod
    async def surge_plan(cog, server, settings) -> tuple:
        """(start day, goal type, days, plan) of the next surge, for the preview and next-surge line."""
        start, kind, days = await cog.next_surge(server.id, settings)
        return start, kind, days, await cog.plan(server.id, settings, start, kind, days)

    async def tab_heist(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        opens = surge_rules.schedule_text(settings["heist_open_day"], settings["heist_open_hour"])
        open_now = await db.open_heists(server.id)
        current = open_now[-1] if open_now else None
        if current is not None:
            stakes = await db.heist_stakes(current["id"])
            vault = heist_rules.vault_total(current["seed"], current["carry_in"], stakes)
            pct = heist_rules.chance(len(stakes), settings["heist_base_chance"], settings["heist_chance_per_member"],
                                     settings["heist_max_chance"])
            now_text = (f"<p>This week's vault: {vault} Cipher Shards, {len(stakes)} crew, {pct}% chance. "
                        f"Cracks {e(pacific(heist_crack_time(current, settings).astimezone(timezone.utc).isoformat()))} Pacific.</p>")
        else:
            now_text = f"<p class='muted'>No open vault. One opens {e(opens)}.</p>"
        rows = []
        for h in await db.recent_heists(server.id):
            stakes = await db.heist_stakes(h["id"])
            vault = heist_rules.vault_total(h["seed"], h["carry_in"], stakes)
            roll = f"{h['roll']} vs {h['chance']}%" if h["roll"] is not None else "—"
            rows.append([(e(h["week"]), h["week"]), (str(len(stakes)), len(stakes)), (str(vault), vault),
                         (e(h["status"]), h["status"]), (e(roll), h["roll"] or 0), (str(h["payout_total"] or 0), h["payout_total"] or 0)])
        return (self.with_preview(
                    self.settings_form(server, "heist", settings, csrf)
                    + self.run_button(server, csrf, "heist_open", "Open this week's vault now"),
                    self.preview(server, sample_heist(settings, datetime.now(timezone.utc)),
                                 "How a new vault looks when it opens. The crew list and chance update as members "
                                 "stake.", channel_key="heist_channel_id", settings=settings, game="heist",
                                 where="#data-heist (temporary)" if settings["heist_category_id"] else None,
                                 csrf=csrf))
                + now_text
                + "<p class='muted'>Chance = base + extra per crew member, capped at the highest chance. Members "
                  "stake their own Cipher Shards; a crack pays the payout share of the whole vault (stakes, the "
                  "starting vault and any carry-over), split by stake.</p><h2>Recent vaults</h2>"
                + table("heists", [("Week of", "text"), ("Crew", "num"), ("Vault", "num"), ("Result", "text"),
                                   ("Roll", None), ("Paid out", "num")], rows, "No vaults yet.", search=False))

    async def tab_recognizer(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        rows = []
        for q in await db.recent_quizzes(server.id):
            guesses = await db.quiz_guesses(q["id"])
            right = sum(1 for g in guesses if g["correct"])
            link = (f'<a href="https://discord.com/channels/{server.id}/{q["source_channel_id"]}/{q["source_message_id"]}">'
                    'message</a>')
            rows.append([(e(q["day"]), q["day"]), (member_name(server, q["author_id"]), q["author_id"]),
                         (f"{right} of {len(guesses)}", right), (link, 0), ("open" if not q["closed"] else "revealed", "")])
        optouts = len(await db.optouts(server.id))
        return (self.with_preview(
                    self.settings_form(server, "recognizer", settings, csrf)
                    + self.run_button(server, csrf, "quiz_start", "Post today's quiz now"),
                    self.preview(server, sample_quiz(settings, datetime.now(timezone.utc)),
                                 "How a quiz looks when it posts. The quote is a sample; a real quiz quotes an old "
                                 "message, and the menu lists four members.", channel_key="recognizer_channel_id",
                                 where=f"#recognizer-patrol (temporary)" if settings["recognizer_category_id"] else None,
                                 settings=settings, game="recognizer", csrf=csrf))
                + "<p class='muted'>Quotes come only from channels the member role (General settings) can see, never "
                  "the game, report or no-Energy channels. Messages with mentions, links or files are skipped. Only the "
                  f"message's ids and author are stored, never its text. {optouts} member{'s' if optouts != 1 else ''} "
                  "opted out with <code>/recognizer optout</code>.</p><h2>Recent quizzes</h2>"
                + table("quizzes", [("Day", "text"), ("Author", None), ("Right", "num"), ("Source", None), ("", None)],
                        rows, "No quizzes yet.", search=False))

    async def tab_trivia(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        days = trivia_rules.parse_days(settings["trivia_days"])
        today = grid.local_day()
        nxt = today if trivia_rules.is_trivia_day(today, days) else trivia_rules.next_trivia_day(today, days)
        when = (f"Days: {e(trivia_rules.days_text(days))}, at {settings['trivia_hour']}:00 Pacific."
                + (f" Next: {e(trivia_rules.DAY_FULL[nxt.weekday()])} {e(nxt.isoformat())}." if nxt else ""))
        sources = {"gemini": "Gemini", "builtin": "Built-in", "mixed": "Gemini + built-in"}
        rows = []
        for r in await db.recent_trivia(server.id):
            total = len(trivia_rules.load(r["questions"]))
            if r["closed"]:
                results = await db.trivia_results(r["id"])
                players = len(results)
                perfect = sum(1 for x in results if x["correct"] == total)
                paid = sum(x["shards"] for x in results)
                state = "closed"
            else:
                players, perfect, paid, state = await db.trivia_players(r["id"]), 0, 0, "open"
            rows.append([(e(r["day"]), r["day"]), (e(sources.get(r["source"], r["source"])), r["source"]),
                         (str(players), players), (str(perfect), perfect), (str(paid), paid), (state, state)])
        return (self.with_preview(
                    self.settings_form(server, "trivia", settings, csrf)
                    + self.run_button(server, csrf, "trivia_start", "Post today's trivia now"),
                    self.preview(server, sample_trivia(settings, datetime.now(timezone.utc)),
                                 "How a round looks when it posts. Members press Start trivia to get their questions "
                                 "privately.", channel_key="trivia_channel_id",
                                 where=f"#grid-trivia (temporary)" if settings["trivia_category_id"] else None, settings=settings,
                                 game="trivia", csrf=csrf))
                + f"<p class='muted'>{when} " + ("Gemini writes a fresh set of questions for each round; if it can't, MCP "
                  "uses its built-in list." if home.is_home(server.id) else "Questions come from the built-in list.")
                + " Questions from the last 60 rounds aren't asked again. Members answer "
                  "privately and only learn their score when the results post at midnight Pacific. Changes apply "
                  "from the next round.</p><h2>Recent rounds</h2>"
                + table("trivia", [("Day", "text"), ("Questions from", "text"), ("Players", "num"),
                                   ("Perfect", "num"), ("Ciphers paid", "num"), ("", None)],
                        rows, "No rounds yet.", search=False))

    def disk_library(self) -> list:
        """The barcode library, from the Disc Check module's copy when it's loaded."""
        cog = self.bot.get_cog("DiskCheck") if hasattr(self.bot, "get_cog") else None
        if cog is not None:
            return cog.library()
        config = getattr(self.bot, "config", None)
        return disk_rules.load_library(disk_rules.library_dir(getattr(config, "db_path", None)))

    async def tab_diskcheck(self, server, member, csrf, request) -> str:
        db = self.bot.db
        settings = await db.get_settings(server.id)
        library = self.disk_library()
        skips = disk_rules.skip_list(settings["diskcheck_skip"])
        skipped = sum(1 for f in library if disk_rules.skipped(f, skips))
        used = set(await db.used_disk_films(server.id))
        fresh = sum(1 for f in library if f.tmdb_id not in used and not disk_rules.skipped(f, skips))
        nxt = disk_rules.next_start(settings["diskcheck_slots"], datetime.now(timezone.utc), grid.ZONE)
        when = (f"Next round: {e(disk_rules.slot_label(nxt.weekday(), nxt.strftime('%H:%M')))} Pacific "
                f"({e(nxt.date().isoformat())})." if nxt and settings["diskcheck_enabled"] else
                "Disc Check is off." if not settings["diskcheck_enabled"] else "No round times are on.")
        weights = disk_rules.parse_weights(settings["diskcheck_hint_weights"])
        hints = ("<h2>Hints in each round</h2>" + table(
            "diskhints", [("Hint", None), ("When", None), ("What it shows", None), ("A guess counts as", None, "n")],
            [[(e(name), ""), (e(at), ""), (e(what), ""), (str(weight) if weight else "—", "")] for name, at, what, weight
             in disk_rules.hint_rows(settings["diskcheck_hours"], settings["diskcheck_hint_mode"],
                                     settings["diskcheck_hint_times"], weights)], "", search=False)
            + "<p class='muted'>Times are from the start of the round and follow your saved Hours open and Hint "
              "timing.</p>")
        rows = []
        for r in await db.recent_disk_rounds(server.id):
            players = await db.disk_guesses(r["id"])
            solved = [p for p in players if p["solved_at"]]
            first = next((p for p in players if p["place"] == 1), None)
            label = f"{r['title']} ({r['year']})" if r["year"] else r["title"]
            film = e(label) if r["closed"] else spoiler(e(label))
            rows.append([(pacific(r["started_at"]), r["started_at"]), (film, r["title"]),
                         (str(len(players)), len(players)), (str(len(solved)), len(solved)),
                         (member_name(server, first["user_id"]) if first else "—", first["user_id"] if first else 0),
                         ("closed" if r["closed"] else f"open until {clock(r['closes_at'])}", r["closed"])])
        status = (f"<p><b>{len(library):,}</b> film{'s' if len(library) != 1 else ''} in the barcode library"
                  + (f", {skipped} skipped" if skipped else "") + f". <b>{fresh:,}</b> haven't had a round yet; once "
                  "every film has had one, they come round again in a new random order."
                  + (f' <a href="/s/{server.id}/audit_barcodes">Barcode progress and new film scans</a> are under Audit.'
                     if home.is_home(server.id) else "") + "</p>")
        if not library:
            status = ("<p class='bad'>The barcode library is empty. Disc Check reads <code>Title (Year) [tmdb-ID].png"
                      "</code> files and the <code>.json</code> beside each from the <code>barcodes</code> folder "
                      "beside the database, or <code>BARCODE_DIR</code>. See BOT_GUIDE.md.</p>")
        return (self.with_preview(
                    self.settings_form(server, "diskcheck", settings, csrf, tips=True)
                    + self.run_button(server, csrf, "diskcheck_start", "Start a round now"),
                    self.preview(server, sample_diskcheck(settings, datetime.now(timezone.utc), len(library)),
                                 "How a round looks when it starts. The stripes are a sample; a real round shows one "
                                 "film's barcode, every moment of the film left to right.",
                                 channel_key="diskcheck_channel_id",
                                 where="#disc-check (temporary)" if settings["diskcheck_category_id"] else None,
                                 settings=settings, game="diskcheck", csrf=csrf, below=hints))
                + status
                + f"<p class='muted'>{when} Members guess as often as they like, once every "
                  f"{disk_rules.GUESS_COOLDOWN} seconds, and only see private replies. Each guess adds 1 to their "
                  "score, or the multiplier once hints are out; the lowest score wins. A guess counts if it is close "
                  "to the title, an alternate title or the original title (one typo per 6 letters, numbers must "
                  "match) and no other film in the library is closer. Changes apply from the next round.</p>"
                  "<h2>Recent rounds</h2>"
                + table("diskcheck", [("Started", "text"), ("Film", "text"), ("Players", "num"),
                                      ("Identified", "num"), ("1st", None), ("", None)],
                        rows, "No rounds yet.", search=False))

    async def tab_welcome(self, server, member, csrf, request) -> tuple[str, str]:
        settings = await self.bot.db.get_settings(server.id)
        rows = "".join(f"<tr><td><code>{e(p)}</code></td><td>{e(what)}</td></tr>"
                       for p, what in (*WELCOME_PLACEHOLDERS[:3], *SERVER_PAGE_HELP))
        channel = server.get_channel(settings["welcome_channel_id"]) if settings["welcome_channel_id"] else None
        where = f"#{channel.name}" if channel is not None else "the welcome channel"
        preview = welcome_preview(server, settings["welcome_template"])
        return ("New members get Rank 1 and this message, which pings only them.", '<div class="split"><div>'
                + self.settings_form(server, "welcome", settings, csrf, button="Save welcome")
                + f'<form class="inline" method="post" action="/s/{server.id}/run">{self.hidden(csrf, action="welcome_test")}'
                  '<button class="plain">Post a test welcome in the audit channel</button></form></div>'
                f'<div><h2 style="margin-top:0">Preview in {e(where)}</h2><div class="discord"><div class="av"></div><div>'
                '<b>Master Control Program</b><p>' + e(preview) + '</p></div></div>'
                '<p class="muted">Shows the saved message, with @NewMember standing in for the new member.</p>'
                '<details><summary><strong>Placeholders</strong> (Server Hub, Events and Members have no link '
                f'Discord lets bots post)</summary><table>{rows}</table></details></div></div>')

    async def tab_status(self, server, member, csrf, request) -> tuple[str, str]:
        settings = await self.bot.db.get_settings(server.id)
        fixed = thoughts.fixed_active(settings["status_fixed"], settings["status_fixed_until"])
        today = settings["status_today"] if settings["status_day"] == grid.local_day().isoformat() else None
        now_text = thoughts.showing(settings)
        if not settings["status_enabled"]:
            state = "Off: MCP shows no thought."
        elif fixed:
            until = settings["status_fixed_until"]
            state = "Showing the fixed message " + (f"until {pacific(until)} Pacific." if until else "forever.")
        elif today:
            state = "Showing today's thought."
        else:
            state = "Today's thought is picked within a minute."
        line = now_text or (today if not settings["status_enabled"] else None) or thoughts.BUILTIN[0]
        preview = ('<div class="mlist"><div class="av"></div><div class="mwho"><b>Master Control Program</b>'
                   '<span class="app">APP</span><div class="thought">' + e(line) + '</div></div></div>')
        today_note = (f'<p class="muted">Today\'s thought: &ldquo;{e(today)}&rdquo;.</p>' if today and fixed else "")
        return ("The short line under MCP's name in the member list, like a custom status. Discord only shows it "
                "while MCP is online.",
                '<div class="split"><div>'
                + self.settings_form(server, "status", settings, csrf, button="Save daily thought")
                + f'<form class="inline" method="post" action="/s/{server.id}/run">{self.hidden(csrf, action="status_new")}'
                  '<button class="plain">Pick a new thought for today</button></form>'
                + '<h2>Fixed message</h2>'
                + self.settings_form(server, "status_fixed", settings, csrf, button="Save fixed message")
                + '</div><div><h2 style="margin-top:0">Preview in the member list</h2>' + preview
                + f'<p class="muted">{e(state)}</p>' + today_note + '</div></div>')

    async def tab_rewards(self, server, member, csrf, request) -> str:
        view = request.query.get("view", "shop")
        if view not in dict(REWARD_VIEWS):
            view = "shop"
        views = ('<nav class="subtabs views" aria-label="Rewards">'
                 + "".join(f'<a href="/s/{server.id}/rewards?view={key}"'
                           f'{' class="active" aria-current="page"' if key == view else ""}>{label}</a>'
                           for key, label in REWARD_VIEWS) + "</nav>")
        settings = dict(await self.bot.db.get_settings(server.id))
        settings["_ranks"] = [(r["rank_number"], f"Rank {r['rank_number']} ({rank_role_name(server, r['role_id'], r['rank_number'])})")
                              for r in await self.bot.db.list_ranks(server.id)]
        body = await getattr(self, f"rewards_{view}")(server, settings, csrf, request)
        return views + body

    async def rewards_shop(self, server, settings, csrf, request) -> str:
        channel = server.get_channel(settings["shop_channel_id"]) if settings["shop_channel_id"] else None
        where = f"#{channel.name}" if channel is not None else "the shop channel"
        custom = await self.bot.db.custom_rewards(server.id, enabled_only=True)
        buttons = tuple(f"{r.emoji} {r.label}" for r in on_sale(settings, custom))
        roles = {r["rank_number"]: r["role_id"] for r in await self.bot.db.list_ranks(server.id) if r["role_id"]}
        preview = embed_html(shop_embed(settings, custom, roles), server, buttons)
        posted = server.get_channel(settings["shop_posted_channel_id"]) if settings["shop_posted_channel_id"] else None
        state = (f"The shop is posted in #{e(posted.name)}. Saving a change here updates that post."
                 if posted is not None and settings["shop_message_id"] else "The shop isn't posted yet.")
        return ('<div class="split"><div>' + self.settings_form(server, "reward_shop", settings, csrf)
                + f'<form class="inline" method="post" action="/s/{server.id}/run">{self.hidden(csrf, action="shop_post")}'
                  '<button class="plain">Post shop (or update the post)</button></form>'
                + f'<p class="muted">{state} Turn each reward on and set its price on its own tab above.</p></div>'
                + f'<div><h2 style="margin-top:0">Preview in {e(where)}</h2><div class="discord"><div class="av"></div>'
                  '<div class="dmsg"><b>Master Control Program</b>' + preview + '</div></div>'
                  '<p class="muted">Pressing a button opens private steps only that member sees.</p></div></div>')

    async def rewards_mute(self, server, settings, csrf, request) -> str:
        rows = [[(member_name(server, m["target_id"]), m["target_id"]), (member_name(server, m["buyer_id"]), m["buyer_id"]),
                 (f"{m['minutes']} min", m["minutes"]), (str(m["cost"]), m["cost"]), (pacific(m["started_at"]), m["started_at"])]
                for m in await self.bot.db.recent_mutes(server.id, 20)]
        warn = ("" if server.me.guild_permissions.mute_members else
                '<div class="box bad">MCP doesn\'t have the Mute Members permission, so every mute goes to the '
                'approval channel for an admin to do by hand (or is refused when there\'s no channel).</div>')
        return (warn + self.settings_form(server, "reward_mute", settings, csrf)
                + "<h2>Recent mutes</h2>" + table("mutes", [("Member", None), ("By", None), ("Length", None),
                                                           ("Ciphers", None), ("When (Pacific)", None)], rows,
                                                  "No mutes yet.", search=False))

    async def rewards_shield(self, server, settings, csrf, request) -> str:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rows = [[(member_name(server, r["user_id"]), r["user_id"]), (pacific(r["ends_at"]), r["ends_at"])]
                for r in await self.bot.db.active_shields(server.id, now)]
        return (self.settings_form(server, "reward_shield", settings, csrf)
                + "<h2>Active shields</h2>" + table("shields", [("Member", None), ("Ends (Pacific)", None)], rows,
                                                    "No active shields.", search=False))

    async def rewards_hint(self, server, settings, csrf, request) -> str:
        rows = [[(member_name(server, h["user_id"]), h["user_id"]), (e(h["day"]), h["day"]),
                 (f"Hint {h['hint']}", h["hint"]), (str(h["cost"]), h["cost"]), (pacific(h["created_at"]), h["created_at"])]
                for h in await self.bot.db.recent_hint_buys(server.id, 20)]
        return (self.settings_form(server, "reward_hint", settings, csrf)
                + '<p class="muted">Each press buys the next hint the member hasn\'t seen yet (hints already posted '
                  'count as seen), up to the last one. The clue hint uses the same clue the public hint shows later. '
                  'Bought hints don\'t lower the reward: a member who buys hint 1 and wins still gets the base for '
                  'the hints posted publicly.</p>'
                + "<h2>Recent hints bought</h2>" + table("hints", [("Member", None), ("Round", None), ("Hint", None),
                                                                   ("Ciphers", None), ("When (Pacific)", None)], rows,
                                                         "No hints bought yet.", search=False))

    async def rewards_gift(self, server, settings, csrf, request) -> str:
        rows = [[(member_name(server, g["user_id"]), g["user_id"]),
                 (member_name(server, int(g["reason"].split()[-1])), 0), (str(-g["amount"]), -g["amount"]),
                 (pacific(g["created_at"]), g["created_at"])] for g in await self.bot.db.recent_gifts(server.id, 20)]
        return (self.settings_form(server, "reward_gift", settings, csrf)
                + "<h2>Recent gifts</h2>" + table("gifts", [("From", None), ("To", None), ("Ciphers", None),
                                                           ("When (Pacific)", None)], rows, "No gifts yet.", search=False))

    def custom_reward_form(self, server, csrf: str, reward=None, ranks=()) -> str:
        """One custom reward's settings, or an empty form to make a new one."""
        new = reward is None
        values = {"label": "", "description": "", "cost": 25, "enabled": 0, "ranks": ""} if new else reward
        buttons = ('<button>Add reward</button>' if new else
                   '<button name="action" value="save">Save</button> '
                   '<button class="plain" name="action" value="delete">Delete</button>')
        return (f'<form class="settings" method="post" action="/s/{server.id}/customreward">'
                + self.hidden(csrf, **({"reward_id": reward["id"]} if not new else {}))
                + ('<input type="hidden" name="action" value="add">' if new else "")
                + field("On", "Show it in the shop.", switch("enabled", values["enabled"]))
                + field("Button text", f"Up to {reward_rules.LABEL_MAX} characters.",
                        f'<input class="text" name="label" maxlength="{reward_rules.LABEL_MAX}" required '
                        f'value="{e(values["label"])}">')
                + field("Description", "Its line in the shop post.",
                        f'<textarea name="description" maxlength="{reward_rules.DESCRIPTION_MAX}" rows="3" '
                        f'style="min-height:90px">{e(values["description"])}</textarea>')
                + field("Cost", "Cipher Shards. 0 makes it free.",
                        number("cost", values["cost"], 0, reward_rules.COST_MAX))
                + field("Who can buy", "Ranks that can buy it. None ticked means every rank.",
                        rank_boxes("ranks", values["ranks"], ranks))
                + buttons + "</form>")

    def custom_fields_html(self, server, csrf: str, reward) -> str:
        """The fields a reward asks for when it's redeemed: one editable row each, then a row to add one."""
        fields = reward_rules.load_fields(reward["fields"])
        kinds = list(reward_rules.FIELD_KINDS.items())
        action = f"/s/{server.id}/customreward"

        def inputs(f) -> str:
            return (f'<input class="text" name="field_name" maxlength="{reward_rules.FIELD_NAME_MAX}" required '
                    f'placeholder="Field name" aria-label="Field name" value="{e(f["name"])}">'
                    f'<input class="text" name="field_request" maxlength="{reward_rules.FIELD_REQUEST_MAX}" '
                    f'placeholder="What you need from them" aria-label="Item requested" value="{e(f["request"])}">'
                    + select("field_kind", kinds, f["kind"]) + switch("field_required", f["required"], "Required"))
        rows = "".join(
            f'<form class="inline cfield" method="post" action="{action}">'
            + self.hidden(csrf, reward_id=reward["id"], index=i) + inputs(f)
            + '<button class="plain" name="action" value="field_save">Save</button>'
              '<button class="plain" name="action" value="field_remove">Remove</button></form>'
            for i, f in enumerate(fields))
        add = ("" if len(fields) >= reward_rules.MAX_FIELDS else
               f'<form class="inline cfield" method="post" action="{action}">'
               + self.hidden(csrf, reward_id=reward["id"], action="field_add")
               + inputs({"name": "", "request": "", "kind": "text", "required": True})
               + '<button>Add field</button></form>')
        return ('<h2>Fields</h2><p class="muted">What the member fills in when they redeem it, in a pop-up: a text '
                f'box, an image upload, or a media upload (an image, sound or video). Up to '
                f'{reward_rules.MAX_FIELDS}. With no fields, they can add an optional note instead. Answers and '
                'uploads go to the admins with the request. Uploads are checked: only images, sounds and video are '
                'accepted, by name, by type and by what the file really contains, so programs (.exe), disk images '
                '(.iso), documents and archives are refused.</p>'
                + (rows or '<p class="muted">No fields yet.</p>') + add)

    async def rewards_custom(self, server, settings, csrf, request) -> str:
        db = self.bot.db
        custom = await db.custom_rewards(server.id)
        ids = [str(r["id"]) for r in custom]
        item = request.query.get("item", "")
        if item not in ids + ["new", "requests"]:
            item = ids[0] if ids else "new"
        tabs = [("new", "New")] + [(str(r["id"]), r["label"] + ("" if r["enabled"] else " (off)")) for r in custom] \
            + [("requests", "Recent requests")]
        nav = ('<nav class="subtabs views" aria-label="Custom rewards">'
               + "".join(f'<a href="/s/{server.id}/rewards?view=custom&amp;item={k}"'
                         f'{' class="active" aria-current="page"' if k == item else ""}>{e(label)}</a>'
                         for k, label in tabs) + "</nav>")
        warn = ("" if request_channel(server, settings) is not None else
                f'<div class="box bad">Pick an approval channel on <a href="/s/{server.id}/rewards?view=shop">Shop</a>'
                f', or an audit log channel on <a href="/s/{server.id}/settings">Settings</a>, first. Requests for '
                'custom rewards go there, so they can\'t be bought without one.</div>')
        if item == "requests":
            rows = []
            for q in await db.recent_reward_requests(server.id, 50):
                state = {"open": "Waiting", "done": "Completed", "cancelled": "Cancelled"}.get(q["status"], q["status"])
                link = webbell.jump(server.id, dict(q))
                shown = (f'<a href="{e(link)}" target="_blank" rel="noopener">{e(state)}</a>'
                         if link and q["status"] == "open" else e(state))
                rows.append([(member_name(server, q["buyer_id"]), q["buyer_id"]), (e(q["label"]), q["label"]),
                             (str(q["cost"]), q["cost"]), (shown, state),
                             (pacific(q["created_at"]), q["created_at"])])
            return nav + warn + table("rewardreqs", [("Member", None), ("Reward", "text"), ("Ciphers", "num"),
                                                     ("Status", "text"), ("When (Pacific)", None)], rows,
                                      "No requests yet.")
        if item == "new":
            return (nav + warn + '<p class="muted">Make your own rewards for the shop. MCP can\'t hand these out '
                    'itself, so when a member buys one it posts a request in the approval channel (set on Shop; the '
                    'audit log channel when it\'s empty), pinging the '
                    'admins, with <b>Complete</b> and <b>Cancel</b> buttons. The Cipher Shards are only taken when '
                    f'an admin presses Complete. Up to {reward_rules.MAX_CUSTOM_ON_SALE} can be on at once. Add '
                    'fields on the reward\'s own tab once it\'s made.</p>'
                    + self.custom_reward_form(server, csrf, ranks=settings["_ranks"]))
        reward = next(r for r in custom if str(r["id"]) == item)
        return (nav + warn + self.custom_reward_form(server, csrf, reward, settings["_ranks"])
                + self.custom_fields_html(server, csrf, reward))

    async def custom_reward_action(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        db = self.bot.db
        page = "rewards?view=custom"
        action = form.get("action")
        reward = None
        if action != "add":
            raw = str(form.get("reward_id", ""))
            reward = await db.get_custom_reward(int(raw)) if raw.isdigit() else None
            if reward is None or reward["server_id"] != server.id:
                raise self._back(server, page, "That reward was already deleted.", bad=True)
            page = f"rewards?view=custom&item={reward['id']}"
        if action == "delete":
            await db.delete_custom_reward(reward["id"])
            await self.log(server, member, "Settings changed: reward_custom", details=f"deleted {reward['label']}")
            msg, page = f"Deleted {reward['label']}.", "rewards?view=custom"
        elif action in ("field_add", "field_save", "field_remove"):
            fields = reward_rules.load_fields(reward["fields"])
            raw = str(form.get("index", ""))
            index = int(raw) if raw.isdigit() else -1
            if action != "field_add" and not 0 <= index < len(fields):
                raise self._back(server, page, "That field was already removed.", bad=True)
            if action == "field_remove":
                gone = fields.pop(index)
                msg = f"Removed {gone['name']}."
            else:
                name = " ".join(str(form.get("field_name", "")).split())
                asked = " ".join(str(form.get("field_request", "")).split())
                kind = str(form.get("field_kind", ""))
                problem = reward_rules.field_problem(name, asked, kind)
                if problem is None and action == "field_add" and len(fields) >= reward_rules.MAX_FIELDS:
                    problem = f"A reward can have up to {reward_rules.MAX_FIELDS} fields."
                if problem:
                    raise self._back(server, page, problem, bad=True)
                field_row = {"name": name, "request": asked, "kind": kind, "required": form.get("field_required") == "1"}
                if action == "field_add":
                    fields.append(field_row)
                else:
                    fields[index] = field_row
                msg = f"Saved the {name} field."
            await db.set_custom_reward_fields(reward["id"], fields)
            await self.log(server, member, "Settings changed: reward_custom",
                           details=f"{reward['label']} fields: " + ", ".join(f["name"] for f in fields))
            raise self._back(server, page, msg)
        elif action in ("add", "save"):
            label = " ".join(str(form.get("label", "")).split())
            description = " ".join(str(form.get("description", "")).split())
            raw_cost = str(form.get("cost", "")).strip()
            cost = int(raw_cost) if raw_cost.isdigit() else -1
            enabled = form.get("enabled") == "1"
            ranks = rank_form(form, "ranks")
            problem = reward_rules.custom_problem(label, description, cost)
            if problem is None and enabled and not (reward and reward["enabled"]):
                on = len(await db.custom_rewards(server.id, enabled_only=True))
                if on >= reward_rules.MAX_CUSTOM_ON_SALE:
                    problem = (f"{reward_rules.MAX_CUSTOM_ON_SALE} custom rewards are already on, the most a shop "
                               "post can hold. Turn one off first.")
            if problem:
                raise self._back(server, page if reward else "rewards?view=custom&item=new", problem, bad=True)
            if reward is None:
                new_id = await db.add_custom_reward(server.id, label, description, cost, enabled, ranks)
                msg, page = f"Added {label}. Add any fields it needs below.", f"rewards?view=custom&item={new_id}"
            else:
                await db.update_custom_reward(reward["id"], label, description, cost, enabled, ranks)
                msg = f"Saved {label}."
            await self.log(server, member, "Settings changed: reward_custom",
                           details=f"{label}: {cost} Cipher Shards, {'on' if enabled else 'off'}"
                                   + (f", ranks {ranks}" if ranks else ""))
        else:
            raise self._back(server, page, "Nothing changed.", bad=True)
        cog = self.bot.get_cog("Rewards")
        note = await cog.refresh_shop(server) if cog else None
        raise self._back(server, page, msg + (" " + note if note else ""))

    async def rewards_rename(self, server, settings, csrf, request) -> str:
        db = self.bot.db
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
        tester = (f'<form class="inline" method="get" action="/s/{server.id}/rewards"><input type="hidden" name="view" value="rename">'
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
        return (self.settings_form(server, "reward_rename", settings, csrf)
                + "<h2>Active renames</h2>" + table("renames", [("Member", None), ("Name", None), ("By", None),
                                                               ("Ends (Pacific)", None), ("", None)], rows,
                                                    "No active renames.", search=False)
                + "<h2>Name filter</h2><p class='muted'>Built in: the LDNOOBW English list plus MCP's own, with "
                  "leetspeak and lookalike letters undone. Add words to block, or allow ordinary words it blocks by "
                  "mistake.</p>" + tester + verdict + add_term
                + table("terms", [("Term", "text"), ("List", "text"), ("", None)], term_rows, "No extra terms.")
                + "<h2>Recent blocked names</h2>" + table("blocks", [("Member", None), ("Tried", None), ("When (Pacific)", None)],
                                                          block_rows, "None.", search=False))

    def slash_commands(self) -> list:
        tree = getattr(self.bot, "tree", None)
        return slash.catalog(tree.get_commands()) if tree is not None else []

    async def tab_commands(self, server, member, csrf, request) -> tuple[str, str]:
        """Settings > Commands: every slash command with what it does and an on/off switch,
        on an Everyone and an Admin sub tab. Off commands are taken out of Discord's / menu for this server."""
        view = request.query.get("view", slash.EVERYONE)
        if view not in dict(slash.VIEWS):
            view = slash.EVERYONE
        views = ('<nav class="subtabs views" aria-label="Commands">'
                 + "".join(f'<a href="/s/{server.id}/commands?view={key}"'
                           f'{' class="active" aria-current="page"' if key == view else ""}>{label}</a>'
                           for key, label in slash.VIEWS) + "</nav>")
        off = await self.bot.db.disabled_commands(server.id)
        shown = [c for c in self.slash_commands() if c.audience == view]
        tip = ("A command that is off disappears from Discord's / menu on this server for everyone, and MCP refuses "
               "it if an out-of-date app still sends it. Discord apps can take a minute to catch up. "
               + ("Admin commands only show for members with the Administrator permission."
                  if view == slash.ADMIN else "Everyone commands show for every member."))
        if not shown:
            return tip, views + '<p class="muted">No commands to show. Is the bot running?</p>'
        tables = []
        groups = slash.sections(shown) if view == slash.ADMIN else [("", "", sorted(shown, key=lambda c: c.name))]
        for section, about, cmds in groups:
            rows = "".join(
                f'<tr><td data-l="Command"><code>{e(c.slash)}</code></td><td data-l="What it does">{e(c.description)}</td>'
                f'<td data-l="On"><input type="hidden" name="cmd" value="{e(c.name)}">'
                f'<label class="switch"><input type="checkbox" name="on" value="{e(c.name)}"'
                f'{"" if c.name in off else " checked"} aria-label="{e(c.slash)} on"></label></td></tr>'
                for c in cmds)
            heading = ""
            if section and view == slash.ADMIN:
                sub = f' <span class="muted">· {e(about)}</span>' if about else ""
                heading = f"<h2>/{e(section)}{sub}</h2>"
            tables.append(f'{heading}<table class="stack commands"><thead><tr><th>Command</th><th>What it does</th>'
                          f'<th>On</th></tr></thead><tbody>{rows}</tbody></table>')
        count = sum(1 for c in shown if c.name in off)
        note = f'<p class="muted">{count} of {len(shown)} turned off.</p>' if count else ""
        return tip, (views + note + f'<form method="post" action="/s/{server.id}/commands">'
                     + self.hidden(csrf, view=view) + "".join(tables) + "<button>Save commands</button></form>")

    async def save_commands(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        view = form.get("view") if form.get("view") in dict(slash.VIEWS) else slash.EVERYONE
        page = f"commands?view={view}"
        known = {c.name for c in self.slash_commands()}
        names = [n for n in form.getall("cmd", []) if n in known]
        before = await self.bot.db.disabled_commands(server.id)
        off_now, on_now = slash.changes(names, form.getall("on", []), before)
        if not off_now and not on_now:
            raise self._back(server, page, "No changes.")
        for name in off_now:
            await self.bot.db.set_command_enabled(server.id, name, False)
        for name in on_now:
            await self.bot.db.set_command_enabled(server.id, name, True)
        details = "; ".join(part for part in (
            "Turned off: " + ", ".join("/" + n for n in off_now) if off_now else "",
            "Turned on: " + ", ".join("/" + n for n in on_now) if on_now else "") if part)
        await audit(self.bot, server, member, "Slash commands changed", details=details)
        sync = getattr(self.bot, "sync_commands", None)
        if sync is not None:
            try:
                await sync(server)
            except discord.HTTPException as exc:
                log.warning("Command sync for %s failed: %s", server.id, exc)
                raise self._back(server, page, "Saved, but Discord refused the new command list. MCP still refuses "
                                               "the commands that are off; it will try again when it restarts.", bad=True)
        raise self._back(server, page, f"Saved. {details}.")

    async def tab_settings(self, server, member, csrf, request) -> str:
        settings = await self.bot.db.get_settings(server.id)
        return self.settings_form(server, "settings", settings, csrf, member)

    # ---- Events (webevents.py) ----
    async def tab_events_calendar(self, server, member, csrf, request) -> str:
        return await webevents.calendar_page(self, server, request)

    async def tab_events(self, server, member, csrf, request) -> str:
        return await webevents.events_page(self, server, csrf, request)

    async def tab_events_games(self, server, member, csrf, request) -> str:
        return await webevents.games_page(self, server, csrf, request)

    async def tab_events_settings(self, server, member, csrf, request) -> str:
        return await webevents.settings_page(self, server, csrf, request)

    async def events_save(self, request): return await webevents.save_event(self, request)
    async def events_action(self, request): return await webevents.event_action(self, request)
    async def events_delete(self, request): return await webevents.delete_event(self, request)
    async def events_settings_save(self, request): return await webevents.save_settings(self, request)
    async def events_game(self, request): return await webevents.game_action(self, request)
    async def events_posttext(self, request): return await webevents.save_posttext(self, request)
    async def events_posttext_preview(self, request): return await webevents.preview_posttext(self, request)

    async def tab_raid(self, server, member, csrf, request) -> str:
        return await webraid.page(self, server, csrf, request)

    async def raid_action(self, request): return await webraid.action(self, request)

    async def tab_audit_ai(self, server, member, csrf, request) -> str:
        return await webai.render(self.bot, server, request)

    async def tab_audit_barcodes(self, server, member, csrf, request) -> str:
        return await webbarcodes.render(self, server, csrf, request)

    async def barcode_scan(self, request): return await webbarcodes.scan(self, request)

    async def pending(self, request): return await webbell.pending(self, request)

    async def tab_audit(self, server, member, csrf, request):
        try:
            pg = max(0, int(request.query.get("page", "0")))
        except ValueError:
            pg = 0
        tag = request.query.get("tag", "")
        tag = tag if tag in auditlog.TAGS else ""
        query = request.query.get("q", "").strip()[:100]
        ids = []
        if query:
            low = query.lower()
            ids = [m.id for m in getattr(server, "members", [])
                   if low in (m.display_name or "").lower() or low in (getattr(m, "name", "") or "").lower()]
        rows = await self.bot.db.audit_page(server.id, AUDIT_PAGE_SIZE + 1, pg * AUDIT_PAGE_SIZE, tag, query, ids)
        counts = await self.bot.db.audit_counts(server.id)
        more = len(rows) > AUDIT_PAGE_SIZE

        def link(**changes) -> str:
            q = {"tag": tag, "q": query, "page": str(pg)}
            q.update(changes)
            q = {k: v for k, v in q.items() if v and v != "0"}
            return f"/s/{server.id}/audit" + ("?" + urlencode(q) if q else "")

        chips = [f'<a class="chip{" on" if not tag else ""}" href="{e(link(tag="", page="0"))}">All '
                 f'<span class="muted">{sum(counts.values())}</span></a>']
        for key, (name, days, what) in auditlog.TAGS.items():
            chips.append(f'<a class="chip{" on" if tag == key else ""}" href="{e(link(tag=key, page="0"))}" '
                         f'title="{e(what)}. Kept {days} days."><i class="tg tg-{key}"></i>{e(name)} '
                         f'<span class="muted">{counts.get(key, 0)}</span></a>')
        search = (f'<form class="lsearch" method="get" action="/s/{server.id}/audit" role="search">'
                  + (f'<input type="hidden" name="tag" value="{e(tag)}">' if tag else "")
                  + f'<input class="text" type="search" name="q" value="{e(query)}" placeholder="Search actions, members, details…" '
                  'aria-label="Search the log"><button class="plain">Search</button>'
                  + (f'<a class="btn plain" href="{e(link(q="", page="0"))}">Clear</a>' if query else "") + "</form>")
        cells = [[(pacific(r["created_at"]), r["created_at"]),
                  (f'<span class="tagpill"><i class="tg tg-{e(r["tag"] or "other")}"></i>'
                   f'{e(auditlog.label(r["tag"]))}</span>', r["tag"]),
                  (member_name(server, r["actor_id"]), ""),
                  (e(r["action"]), r["action"]), (e(r["target"] or ""), ""), (e(r["details"] or ""), "")]
                 for r in rows[:AUDIT_PAGE_SIZE]]
        pager = '<div class="pager">'
        if pg:
            pager += f'<a class="btn plain" href="{e(link(page=str(pg - 1)))}">Newer</a>'
        if more:
            pager += f'<a class="btn plain" href="{e(link(page=str(pg + 1)))}">Older</a>'
        pager += "</div>"
        keep = "; ".join(f"{name} {days} days" for name, days, _ in auditlog.TAGS.values())
        tip = ("Every MCP change, tagged by kind. Entries are deleted once they're older than their tag keeps them: "
               f"{keep}. Web log ins are logged under Security. Hover a tag for what it covers.")
        empty = "Nothing matches." if (tag or query) else "Nothing logged yet."
        return tip, (f'<style>{LOGS_CSS}</style><div class="ltools">{search}<div class="chips">{"".join(chips)}</div></div>'
                     + table("audit", [("When (Pacific)", None), ("Tag", None), ("Who", None), ("Action", None),
                                       ("Target", None), ("Details", None)], cells, empty, search=False) + pager)

    # ---- actions ----
    async def log(self, server, member, action: str, target: str = "", details: str = "") -> None:
        await audit(self.bot, server, member, action, target, (details + VIA).strip())

    async def save_section(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        section = request.match_info["section"]
        if section not in SECTIONS or (SECTION_PAGES.get(section, section) in home.PAGES and not home.is_home(server.id)):
            raise web.HTTPNotFound()
        db = self.bot.db
        current = await db.get_settings(server.id)
        changed, problems = [], []
        for key, label, _, kind in SECTIONS[section]:
            if key == "admin_role_id" and not member.guild_permissions.administrator:
                continue
            if self.no_ai(server, key):         # shown as text, so the form doesn't carry it: keep what was saved
                continue
            raw = form.get(key)
            if kind == "times":      # the Round times card: one row per time, each with its own switch
                raw = form_round_times(form) if raw else current[key]
            if kind == "slots":      # Disc Check's Round times: one row per day + time, each with its own switch
                raw = form_disk_slots(form) if raw else current[key]
            if kind == "hinttimes":  # four H:MM boxes, one per hint
                raw = ",".join((form.get(f"{key}_{i}") or "").strip() for i in range(len(disk_rules.HINT_SHARES))) \
                    if form.get(f"{key}_0") is not None else \
                    ",".join(disk_rules.clock_text(m) for m in disk_rules.parse_hint_times(current[key]))
            if kind == "weights":    # four number boxes, one per hint
                raw = ",".join((form.get(f"{key}_{i}") or "").strip() for i in range(len(disk_rules.HINT_SHARES))) \
                    if form.get(f"{key}_0") is not None else current[key]
            if kind == "places":     # four number boxes: 1st, 2nd, 3rd, everyone else
                raw = ",".join((form.get(f"{key}_{i}") or "").strip() for i in range(disk_rules.PLACES)) \
                    if form.get(f"{key}_0") is not None else current[key]
            if kind == "days":       # one checkbox per weekday, named key_0 (Monday) to key_6
                raw = ",".join(str(i) for i in range(7) if form.get(f"{key}_{i}"))
            if kind == "bonusgames":   # one switch per game, named rank_bonus_<game>
                raw = ",".join(g for g in rankbonus.NAMES if form.get(f"rank_bonus_{g}"))
            if kind == "ranks":      # one checkbox per rank, named key_<rank number>
                raw = rank_form(form, key)
            if kind == "until":      # a date-time box and a Forever tick; no fixed message needs no end
                if form.get(f"{key}_forever") or not (form.get("status_fixed") or "").strip():
                    raw = "forever"
            try:
                value = parse_value(server, kind, raw)
                if kind == "raidrole" and value is not None and (value == current["admin_role_id"] or value in
                                                                 (await rank_roles(self.bot, server.id)).values()):
                    raise ValueError("That's a rank role or the MCP admin role. Any member can get a raid role by joining, "
                                     "so pick another one.")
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
            if on in after and after[on] and not after[where] and any(k == on for k, *_ in SECTIONS[section]) \
                    and not (on == "game_enabled" and after["decrypt_category_id"]):
                problems.append(f"Pick a channel, or {what} have nowhere to go.")
        for on, where, what in (("surge_enabled", "surge_channel_id", "the surge"),
                                ("heist_enabled", "heist_channel_id", "the vault"),
                                ("recognizer_enabled", "recognizer_channel_id", "the quiz"),
                                ("trivia_enabled", "trivia_channel_id", "the trivia"),
                                ("diskcheck_enabled", "diskcheck_channel_id", "the rounds"),
                                ("raid_enabled", "raid_channel_id", "the raids"),
                                ("glitch_enabled", None, "glitches")):
            category = on.replace("_enabled", "_category_id")
            if after[on] and not (where and after[where]) and not after["game_channel_id"] \
                    and not after.get(category) \
                    and any(k == on for k, *_ in SECTIONS[section]):
                if on != "glitch_enabled" or not await db.channels_flagged(server.id, "glitch_spawn"):
                    problems.append(f"Pick a channel (or set the game channel), or {what} have nowhere to go.")
        if section == "glitch":
            if after["glitch_end_hour"] <= after["glitch_start_hour"]:
                problems.append("The latest hour must be after the earliest hour.")
            if after["glitch_max_reward"] < after["glitch_min_reward"]:
                problems.append("The biggest reward is smaller than the smallest, so they're used the other way round.")
        if section == "game" and after["game_enabled"] and not rules.active_slots(after["decrypt_times"]):
            problems.append("No round times are on, so Decrypt the Grid won't post.")
        if section == "diskcheck" and after["diskcheck_enabled"] and not disk_rules.active_slots(after["diskcheck_slots"]):
            problems.append("No round times are on, so Disc Check won't post.")
        if section == "diskcheck" and after["diskcheck_hint_mode"] == "fixed":
            late = len(disk_rules.parse_hint_times(after["diskcheck_hint_times"])) - len(disk_rules.hint_plan(
                after["diskcheck_hours"], "fixed", after["diskcheck_hint_times"]))
            if late:
                problems.append(f"{late} hint time{'s are' if late != 1 else ' is'} at or after the round closes "
                                f"({after['diskcheck_hours']} hours), so {'they' if late != 1 else 'it'} won't post.")
        if section == "trivia" and after["trivia_enabled"] and not trivia_rules.parse_days(after["trivia_days"]):
            problems.append("No days are picked, so Grid Trivia won't post.")
        if section == "heist" and after["heist_max_chance"] < after["heist_base_chance"]:
            problems.append("The highest chance is below the base chance, so every crack uses the highest chance.")
        if section == "raid" and after["raid_enabled"] and after["raid_category_id"] and not after["raid_announce_channel_id"] \
                and not after["game_channel_id"]:
            problems.append("Pick an announcement channel (or set the game channel), or the After-Action Report has "
                            "nowhere to go.")
        if section == "raid_questions" and after["raid_fast_minutes"] > after["raid_slow_minutes"]:
            problems.append("The fastest time is longer than the slowest, so they're used the other way round.")
        if section == "raid_breakout":
            longest = max(after["raid_alert_low"], after["raid_alert_high"])
            if longest > after["raid_breakout_minutes"] * 60:
                problems.append("An alert takes longer than the breakout, so no alerts will post.")
            if after["raid_alert_low"] > after["raid_alert_high"]:
                problems.append("The shortest alert is longer than the longest, so they're used the other way round.")
            if after["raid_heal_low"] > after["raid_heal_high"]:
                problems.append("The smallest heal is bigger than the biggest, so they're used the other way round.")
        if changed:
            await self.log(server, member, f"Settings changed: {section}", details=", ".join(changed))
        msg = ("Saved: " + ", ".join(changed) + ".") if changed else "Nothing changed."
        page = SECTION_PAGES.get(section, section)
        if changed and section.startswith("reward_"):
            cog = self.bot.get_cog("Rewards")
            note = await cog.refresh_shop(server) if cog else None
            if note:
                msg += " " + note
        if changed and section == "rank_bonus":
            before, now_on = rankbonus.parse(current[rankbonus.SETTING]), rankbonus.parse(after[rankbonus.SETTING])
            msg = "Saved. Rank bonus: " + (", ".join(n for g, n in rankbonus.NAMES.items() if g in now_on) or "no games") + "."
            notes = [rankbonus.text_warning(g, g in now_on, after.get(posttext.setting_key(g)))
                     for g in rankbonus.NAMES if g in before ^ now_on]
            msg = " ".join([msg, *filter(None, notes)])
        if changed and section in ("status", "status_fixed"):
            cog = self.bot.get_cog("BotStatus")
            if cog is not None:
                await cog.tick()
        if problems:
            raise self._back(server, page, msg + " Not saved: " + " ".join(problems), bad=True)
        raise self._back(server, page, msg)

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
            fields["min_xp"] = 0
            for k in ("min_messages", "min_energy", "min_wins", "weekly_upkeep"):
                try:
                    fields[k] = parse_value(server, "int:0:1000000", form.get(f"{k}_{n}"))
                except ValueError as exc:
                    problems.append(f"Rank {n}: {exc}")
            if any(r[k] != v for k, v in fields.items()):
                if role_id and role_id != r["role_id"]:
                    new_roles.append(server.get_role(role_id))
                await db.upsert_rank(server.id, n, **fields)
                changed.append(f"Rank {n}")
        settings = await db.get_settings(server.id)
        bonuses = {n: rankbonus.multiplier(settings, n) for n in range(1, max((r["rank_number"] for r in ranks), default=0) + 1)}
        before = dict(bonuses)
        for n in bonuses:
            if form.get(f"bonus_{n}") is None:
                continue
            try:
                bonuses[n] = parse_value(server, f"int:1:{rankbonus.MOST}", form.get(f"bonus_{n}"))
            except ValueError as exc:
                problems.append(f"Rank {n} bonus: {exc}")
        if bonuses != before:
            await db.set_setting(server.id, rankbonus.VALUES, ",".join(map(str, bonuses.values())))
            changed.append("Rank bonus (" + ", ".join(f"Rank {n} x{v}" for n, v in bonuses.items() if v != before[n]) + ")")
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
                raise self._back(server, "members", f"{target.display_name} doesn't have that many Cipher Shards.", bad=True)
            await self.log(server, member, "Cipher Shards adjusted", target.mention, f"{value:+}, balance {balance}")
            raise self._back(server, "members", f"{target.display_name} now has {balance} Cipher Shards.")
        raise web.HTTPBadRequest()

    async def forget_member(self, request: web.Request) -> web.StreamResponse:
        """Delete one member's data in this server (forget.py), for a deletion request."""
        server, member, form = await self._post(request)
        raw = str(form.get("user_id_text", "")).strip() or str(form.get("user_id", ""))
        if not raw.isascii() or not raw.isdigit() or not 15 <= len(raw) <= 20:
            raise self._back(server, "members", "Pick a member or enter a user ID (15 to 20 digits).", bad=True)
        if not form.get("confirm"):
            raise self._back(server, "members", "Tick Confirm to delete their data.", bad=True)
        uid = int(raw)
        db = self.bot.db
        busy = await db.member_busy(server.id, uid)
        if busy:
            raise self._back(server, "members", f"Nothing was deleted: {busy} Try again once it's over.", bad=True)
        rows = await db.delete_member(server.id, uid)
        target = server.get_member(uid)
        note = ""
        if target is not None and not target.bot:
            warnings = await self.bot.engine.set_rank(target, 1, "data deleted", announce=False)
            note = (" They're back to Rank 1." + (" " + " ".join(warnings) if warnings else ""))
        await self.log(server, member, "Member data deleted", f"<@{uid}>", f"{rows} records")
        raise self._back(server, "members", f"Deleted {rows} records for {uid}.{note}")

    async def save_weights(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        stored = grid.weights(await self.bot.db.get_xp_weights(server.id))   # drops old key names
        problems = []
        for key in grid.DEFAULT_WEIGHTS:
            try:
                stored[key] = parse_value(server, "int:0:10000", form.get(key))
            except ValueError as exc:
                problems.append(f"{key}: {exc}")
        if problems:
            raise self._back(server, "activity", " ".join(problems), bad=True)
        for key in grid.MINUTE_KEYS:
            if stored[key] == 0:
                raise self._back(server, "activity", "Minutes can't be 0.", bad=True)
        await self.bot.db.set_setting(server.id, "xp_weights", json.dumps(stored))
        await self.log(server, member, "Energy weights changed", details=json.dumps(stored))
        raise self._back(server, "activity", "Weights saved.")

    async def channel_flag(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        flag, tab = form.get("flag"), form.get("tab")
        if (flag, tab) not in (("excluded_from_xp", "activity"), ("excluded_from_report", "telemetry"),
                               ("glitch_spawn", "glitch"), ("raid_breakout", "raid?view=breakout")):
            raise web.HTTPBadRequest()
        raw = str(form.get("channel_id", ""))
        if not raw.isdigit():
            raise self._back(server, tab, "Pick a channel.", bad=True)
        cid, on = int(raw), form.get("value") == "1"
        if on and server.get_channel(cid) is None:
            raise self._back(server, tab, "That channel isn't in the server.", bad=True)
        await self.bot.db.set_channel_flag(server.id, cid, flag, on)
        if flag == "raid_breakout":
            await self.log(server, member, f"Raid breakout channel {'added' if on else 'removed'}", f"<#{cid}>")
            raise self._back(server, tab, "Saved.")
        if flag == "glitch_spawn":
            await self.log(server, member, f"Glitch Hunt channel {'added' if on else 'removed'}", f"<#{cid}>")
            raise self._back(server, tab, "Saved.")
        what = "Energy" if flag == "excluded_from_xp" else "the report"
        await self.log(server, member, f"{'Excluded from' if on else 'Included in'} {what}", f"<#{cid}>")
        raise self._back(server, tab, "Saved.")

    async def watch_action(self, request: web.Request) -> web.StreamResponse:
        """One row per watched place; its ticked counts are stored as one watch each, or as "all" when every
        count is ticked."""
        server, member, form = await self._post(request)
        db = self.bot.db
        action = form.get("action")
        old = str(form.get("target", ""))
        if action == "remove":
            if old.isdigit() and await db.remove_watches_on(server.id, int(old)):
                await self.log(server, member, "Sector watch removed", f"<#{old}>")
            raise self._back(server, "telemetry", "Watch removed.")
        raw = str(form.get("target_id", ""))
        kinds = watch_rows(str(k) for k in form.getall("kind", []))
        if not raw.isdigit() or server.get_channel(int(raw)) is None:
            raise self._back(server, "telemetry", "Pick a channel or category.", bad=True)
        if not kinds:
            raise self._back(server, "telemetry", "Tick at least one thing to count.", bad=True)
        target = int(raw)
        watched = {w["target_id"] for w in await db.list_watches(server.id)}
        if action == "change":
            if not old.isdigit() or int(old) not in watched:
                raise self._back(server, "telemetry", "That watch is gone. Reload the page.", bad=True)
            if target != int(old) and target in watched:
                raise self._back(server, "telemetry", "That place already has a watch. Change its row instead.", bad=True)
            await db.set_watch_kinds(server.id, int(old), target, kinds)
            await self.log(server, member, "Sector watch changed", f"<#{raw}>", watch_label(kinds))
            raise self._back(server, "telemetry", "Watch updated.")
        if target in watched:
            raise self._back(server, "telemetry", "That place already has a watch. Change its row instead.", bad=True)
        await db.set_watch_kinds(server.id, None, target, kinds)
        await self.log(server, member, "Sector watch added", f"<#{raw}>", watch_label(kinds))
        raise self._back(server, "telemetry", "Watch added.")

    def _posttext_form(self, form) -> tuple[str, str]:
        game = str(form.get("game", ""))
        if game not in posttext.GAMES:
            raise web.HTTPNotFound()
        return game, str(form.get("text", "")).replace("\r\n", "\n")

    async def save_posttext(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        game, text = self._posttext_form(form)
        key, tab, name = posttext.setting_key(game), GAME_TABS[game], posttext.NAMES[game]
        db = self.bot.db
        current = (await db.get_settings(server.id))[key]
        if form.get("action") == "reset":
            if current is not None:
                await db.set_setting(server.id, key, None)
                await self.log(server, member, f"Post text reset: {name}")
            raise self._back(server, tab, f"{name} is back to the built-in text.")
        problems = posttext.problems(game, text)
        if problems:
            raise self._back(server, tab, "Not saved: " + " ".join(problems), bad=True)
        value = None if text.strip() == posttext.DEFAULTS[game].strip() else text.strip("\n")
        if value == current:
            raise self._back(server, tab, "Nothing changed.")
        await db.set_setting(server.id, key, value)
        await self.log(server, member, f"Post text changed: {name}")
        raise self._back(server, tab, f"Saved {name}'s post text. New posts use it.")

    async def preview_posttext(self, request: web.Request) -> web.StreamResponse:
        """The preview for text that isn't saved yet, for the Edit text box to show as you type."""
        server, member, form = await self._post(request)
        game, text = self._posttext_form(form)
        settings = dict(await self.bot.db.get_settings(server.id))
        settings[posttext.setting_key(game)] = text if text.strip() else None
        cog = self.bot.get_cog("EnergySurge")
        if game == "surge" and (settings["surge_auto_adjust"] or settings["surge_random_days"]) and cog is not None:
            settings["_surge_plan"] = await self.surge_plan(cog, server, settings)
        embed, extra, posted = SAMPLES[game](settings, datetime.now(timezone.utc))
        body = {"html": embed_html(embed, server, extra.get("buttons", ()), now=posted, menu=extra.get("menu")),
                "problems": posttext.problems(game, text)}
        return web.json_response(body, headers={"Cache-Control": "no-store"})

    async def word_action(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        db = self.bot.db
        word = rules.normalize(str(form.get("word", "")))
        if form.get("action") == "remove":
            if await db.remove_word(server.id, word):
                await self.log(server, member, "Decrypt word removed", word)
            raise self._back(server, "game?view=plays", f"Removed {word}.")
        given, word = word, rules.uk_spelling(word)
        problem = rules.valid_word(str(form.get("word", ""))) or rules.valid_word(word)
        clue = " ".join(str(form.get("clue", "")).split())[:100] or None
        if problem:
            raise self._back(server, "game?view=plays", problem, bad=True)
        if clue and any(w in rules.normalize(clue) for w in (given, word)):
            raise self._back(server, "game?view=plays", "The clue gives the word away.", bad=True)
        if not await db.seed_words(server.id, [(word, clue)]):
            raise self._back(server, "game?view=plays", f"{word} is already on the list.", bad=True)
        await self.log(server, member, "Decrypt word added", word)
        raise self._back(server, "game?view=plays", f"Added {word}" + (" (UK spelling)." if word != given else "."))

    async def term_action(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        term = " ".join(str(form.get("term", "")).split()).casefold()[:60]
        list_name = form.get("list")
        if list_name not in ("block", "allow") or len(term) < 2:
            raise self._back(server, "rewards?view=rename", "Enter a word or phrase of 2 or more characters.", bad=True)
        if form.get("action") == "remove":
            await self.bot.db.remove_filter_term(server.id, term, list_name)
            await self.log(server, member, f"Name filter: removed from {list_name} list")
            raise self._back(server, "rewards?view=rename", "Removed.")
        await self.bot.db.add_filter_term(server.id, term, list_name)
        await self.log(server, member, f"Name filter: added to {list_name} list",
                       details=term if list_name == "allow" else f"{len(term)} characters")
        raise self._back(server, "rewards?view=rename", "Added.")

    async def end_rename(self, request: web.Request) -> web.StreamResponse:
        server, member, form = await self._post(request)
        raw = str(form.get("rename_id", ""))
        rename = await self.bot.db.get_rename(int(raw)) if raw.isdigit() else None
        cog = self.bot.get_cog("Rename")
        if rename is None or rename["server_id"] != server.id or rename["ended_at"] or cog is None:
            raise self._back(server, "rewards?view=rename", "That rename has already ended.", bad=True)
        await cog.end(server, rename, "ended by an admin")
        await self.log(server, member, "Rename ended", f"<@{rename['target_id']}>")
        raise self._back(server, "rewards?view=rename", "Rename ended and the old name restored.")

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
        if action == "status_new":
            if not home.is_home(server.id):
                raise web.HTTPNotFound()
            cog = self.bot.get_cog("BotStatus")
            if cog is None:
                raise self._back(server, "status", "The status module isn't loaded.", bad=True)
            result = await cog.refresh(server)
            await self.log(server, member, "Status thought changed by hand", details=result)
            raise self._back(server, "status", result)
        if action == "shop_post":
            cog = self.bot.get_cog("Rewards")
            if cog is None:
                raise self._back(server, "rewards?view=shop", "The rewards module isn't loaded.", bad=True)
            try:
                result = await cog.post_shop(server)
            except BotError as exc:
                raise self._back(server, "rewards?view=shop", str(exc), bad=True)
            await self.log(server, member, "Rewards shop posted", details=result)
            raise self._back(server, "rewards?view=shop", result)
        runs = {"glitch_now": ("GlitchHunt", "glitch", "Glitch Hunt spawned by hand"),
                "surge_start": ("EnergySurge", "surge", "Energy Surge started by hand"),
                "heist_open": ("DataHeist", "heist", "Data Heist vault opened by hand"),
                "quiz_start": ("RecognizerPatrol", "recognizer", "Recognizer Patrol started by hand"),
                "trivia_start": ("GridTrivia", "trivia", "Grid Trivia started by hand"),
                "diskcheck_start": ("DiskCheck", "diskcheck", "Disc Check started by hand")}
        if action in runs:
            cog_name, tab, what = runs[action]
            cog = self.bot.get_cog(cog_name)
            if cog is None:
                raise self._back(server, tab, "That game's module isn't loaded.", bad=True)
            result = await cog.run_now(server)
            await self.log(server, member, what, details=result)
            raise self._back(server, tab, result)
        if action == "game_start":
            cog = self.bot.get_cog("Decrypt")
            result = await cog.start_round(server, force=True) if cog else "The game module isn't loaded."
            await self.log(server, member, "Decrypt the Grid started by hand", details=result)
            raise self._back(server, "game", result)
        raise web.HTTPBadRequest()
