"""The admin page's Events tab: Calendar, Events and Settings.

Calendar is a month of every event's dates (Pacific time) with a hover card for each; a click opens the event.
Events lists them and holds the event page: the current date's panel, the event's settings in Event and Options tabs
(reminders are a list, the poll is added with a button) and a preview of every post with an Edit text box.
Settings holds the defaults for new events and the remembered games. The pages read and write through the database;
anything that touches Discord goes through the Events cog.
"""
from __future__ import annotations

import html
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import discord
from aiohttp import web

from . import events as rules
from . import grid, posttext
from .cogs import events as evcog

e = html.escape

KINDS_SHOWN = ("ev_signup", "ev_suggest", "ev_poll", "ev_winner", "ev_reminder", "ev_final", "ev_cancel")
KIND_NOTES = {
    "ev_signup": "Posted when the date is set up. Pings the event's role.",
    "ev_suggest": "Posted with the signup when the event has a poll. Pings the event's role.",
    "ev_poll": "A Discord poll. Only the question can be edited; the answers are the games.",
    "ev_winner": "Posted when the poll ends. The winner is saved as played.",
    "ev_reminder": "Posted at each reminder's time. No ping.",
    "ev_final": "Posted at each final reminder's time. Tags only those signed up.",
    "ev_cancel": "Posted when nobody who signed up shows and no delay was pressed.",
}

CSS = r"""
html,body{overflow-x:clip}
.appb{margin-left:6px;padding:0 5px;border-radius:3px;background:#5865F2;color:#fff;font:700 11px system-ui;vertical-align:1px}
button.sm,a.btn.sm{min-height:36px;padding:0 12px;font-size:14px}
.calbar{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;margin:0 0 14px}
.calwrap{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:32px;align-items:start}
.calwrap aside h2{font-size:14px;letter-spacing:.06em;text-transform:uppercase;margin:12px 0 14px}
.cal{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));border:1px solid var(--line);border-radius:10px;background:linear-gradient(180deg,var(--panel2),var(--panel));box-shadow:0 12px 32px rgba(0,0,0,.35)}
.wd{padding:10px 12px;font-size:12px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);border-bottom:1px solid var(--line)}
.day{min-height:118px;padding:8px;border-right:1px solid var(--rule);border-bottom:1px solid var(--rule);position:relative}
.day:nth-child(7n){border-right:0} .day:nth-last-child(-n+7){border-bottom:0}
.day.out{background:rgba(0,0,0,.25)} .day.out .dn{color:#4A505A}
.dn{font:600 14px var(--hfont);color:var(--sub);margin:0 0 6px}
.day.today{box-shadow:inset 0 0 0 1px var(--accent)} .day.today .dn{display:inline-flex;align-items:center;justify-content:center;min-width:26px;height:26px;border-radius:13px;background:var(--metal);color:var(--btnink)}
a.ev{position:relative;display:grid;grid-template-columns:auto 1fr;align-items:center;column-gap:6px;padding:5px 8px;margin:0 0 4px;border-radius:6px;font-size:13px;line-height:1.3;text-decoration:none;color:var(--ink);background:rgba(255,255,255,.05);border:1px solid var(--edge);border-left:3px solid var(--accent)}
a.ev .et{color:var(--sub);font-weight:600;font-size:12px} a.ev .en{grid-column:1/-1;font-weight:600;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
a.ev:hover,a.ev:focus{border-color:var(--accent);background:rgba(255,255,255,.09)}
a.ev.c1{border-left-color:#D6DEE8} a.ev.c2{border-left-color:#7FA88C} a.ev.c3{border-left-color:#C9A46A} a.ev.c4{border-left-color:#8FA3C9} a.ev.c5{border-left-color:#B58FB0}
a.ev.done,a.ev.skipped{opacity:.6} a.ev.cancelled .en,a.ev.skipped .en{text-decoration:line-through;color:var(--muted)}
i.st{flex:none;width:9px;height:9px;border-radius:50%;border:2px solid var(--accent);background:transparent;display:inline-block}
a.ev.done i.st,a.ev.skipped i.st,i.st.done{border-color:#5A616C;background:#5A616C} a.ev.cancelled i.st,i.st.can{border-color:var(--warn);background:transparent}
i.st.live,a.ev.live i.st{background:#fff;border-color:#fff;box-shadow:0 0 6px rgba(255,255,255,.5)}
.legend{display:flex;flex-wrap:wrap;gap:8px 20px;margin:12px 0 0;font-size:14px;color:var(--sub)} .legend span{display:inline-flex;align-items:center;gap:8px}
.pop{display:none;position:absolute;z-index:30;left:0;top:calc(100% + 6px);width:300px;padding:14px 16px;border-radius:10px;background:#1A1D22;border:1px solid var(--edge);box-shadow:0 16px 40px rgba(0,0,0,.6);color:var(--ink);white-space:normal;cursor:default}
.day:nth-child(7n) .pop,.day:nth-child(7n-1) .pop{left:auto;right:0}
a.ev:hover .pop,a.ev:focus-within .pop,a.ev.open .pop{display:block}
.pop b{font:600 15px var(--hfont)} .pwhen{color:var(--sub);font-size:13px;margin:2px 0 10px}
.pgrid{display:grid;gap:6px;font-size:13px} .pgrid div{display:grid;grid-template-columns:70px 1fr;gap:8px} .pgrid span{color:var(--muted);font-weight:600}
.pop .obtn{display:inline-flex;align-items:center;min-height:34px;margin-top:12px;padding:0 12px;border:1px solid var(--edge);border-radius:8px;font-weight:600;color:var(--ink)}
a.upc{display:flex;gap:14px;align-items:center;padding:12px 14px;margin:0 0 10px;border:1px solid var(--line);border-radius:10px;background:linear-gradient(180deg,var(--panel2),var(--panel));text-decoration:none;color:var(--ink)}
a.upc:hover{border-color:var(--accent)} a.upc.now{border-color:var(--accent);box-shadow:0 0 0 1px var(--glow)}
.ud{flex:none;width:48px;text-align:center;border-right:1px solid var(--rule);padding-right:12px} .ud b{display:block;font:600 22px/1 var(--hfont)} .ud span{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em}
a.upc .muted{font-size:13px}
td.n,th.n{text-align:right}
.tlist{display:grid;gap:10px} .tlist .switch{margin:0}
.numu{display:inline-flex;flex-wrap:wrap;align-items:center;gap:8px;color:var(--sub);font-size:15px;margin:4px 12px 4px 0} .numu input{flex:none} .numu select{width:auto;min-width:0;flex:none}
.evpage .field,.evset .field{grid-template-columns:minmax(150px,240px) minmax(0,1fr)} .field.full,form.settings.two .field.full{grid-template-columns:1fr;gap:12px}
.field textarea.desc{min-height:90px}
input[type=date],input[type=time]{min-height:44px;padding:0 12px;border-radius:8px;border:1px solid var(--edge);background:var(--field);color:var(--ink);font:16px var(--bfont);color-scheme:dark}
h3.mini{margin:20px 0 8px;font-size:12px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.chipsrow{display:flex;flex-wrap:wrap;gap:8px} .who-chip{display:inline-flex;align-items:baseline;gap:6px;padding:4px 10px;border:1px solid var(--edge);border-radius:999px;font-weight:600;font-size:14px}
.who-chip small{color:var(--muted);font-weight:500;font-size:12px}
ol.tline{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px}
ol.tline li{padding:10px 12px;border:1px solid var(--rule);border-radius:8px;font-size:14px;color:var(--sub)} ol.tline li b{display:block;color:var(--ink);font-size:13px}
ol.tline li.done{opacity:.55} ol.tline li.done b::before{content:"✓ "} ol.tline li.hot{border-color:var(--accent)}
.ppane{display:none} .ppane.on{display:block} .tpane{display:none} .tpane.on{display:block}
.stick{position:sticky;top:16px}
.dpoll{margin-top:6px;max-width:440px;padding:14px 16px;background:#2B2D31;border:1px solid #1E1F22;border-radius:8px;font-family:system-ui,sans-serif}
.pq{font-weight:700;color:#F2F3F5;font-size:16px} .pm{font-size:13px;color:#949BA4;margin:2px 0 10px} .pm:last-child{margin:10px 0 0}
.pa{position:relative;display:flex;justify-content:space-between;gap:10px;padding:10px 12px;margin:0 0 6px;border:1px solid #3F4147;border-radius:6px;overflow:hidden;font-size:14px;color:#DBDEE1}
.stackn{display:grid;gap:2px}
form.settings.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:56px;align-items:start}
form.settings.two .col{min-width:0} form.settings.two .field{border-top:0;border-bottom:1px solid var(--rule);grid-template-columns:minmax(160px,260px) minmax(0,1fr)}
form.settings.two>button,form.settings.two>.pbtns{grid-column:1/-1;justify-self:start}
.ocard{padding:16px 24px 20px;margin:0 0 24px;background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:10px;box-shadow:inset 0 1px 0 rgba(255,255,255,.06),0 12px 32px rgba(0,0,0,.35)}
.ohead{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between} .ohead h3{margin:0;font:600 17px var(--hfont)}
.rhelp,.nopoll{font-size:14px;margin:6px 0 10px}
.rem{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;padding:10px 0;border-top:1px solid var(--rule)}
.rem .numu{margin:0} .rem select{min-width:0;width:auto} .rem .rm{margin-left:auto}
.pollbody .field:first-child{border-top:1px solid var(--rule)} .pollbody .rmpoll{margin-top:14px}
.evpage .ocard form.settings,.evpage .tpane>form.settings{margin-bottom:24px}
.tagadds{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px} button.tagadd{min-height:32px;padding:0 10px;font-size:13px}
.tagnote{margin:8px 0 0;font-size:14px} .tagform,.gameform{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0;width:300px;max-width:100%;text-align:left}
.tagform .tagbox{display:contents} .tagform .tagadds{order:3;flex-basis:100%;margin:0}
.tagform input.text{flex:1 1 150px;min-width:0;width:auto} .gameform input.text{flex:1 1 100%;min-width:0;width:auto}
.tagform button,.gameform button{white-space:nowrap} td.nw{white-space:nowrap}
[hidden]{display:none!important}
@media (max-width:1100px){.calwrap{grid-template-columns:1fr} form.settings.two{display:block} .stick{position:static}}
@media (max-width:700px){
.day{min-height:64px;padding:4px} .dn{font-size:12px;margin-bottom:4px} .wd{padding:8px 4px;font-size:11px;text-align:center;letter-spacing:0}
a.ev{padding:3px 2px;display:block;text-align:center;font-size:11px} a.ev .en,a.ev i.st,a.ev .tl{display:none} a.ev .ts{display:inline!important;white-space:nowrap;font-size:10.5px}
.pop{position:fixed;left:12px!important;right:12px!important;top:auto;bottom:12px;width:auto}
.evpage .field,.evset .field,form.settings.two .field{grid-template-columns:1fr}
.calbar .row{width:100%}
}
.ts{display:none}
"""

JS = r"""
(function(){
var touch=window.matchMedia&&window.matchMedia('(hover: none)').matches;
document.querySelectorAll('a.ev').forEach(function(a){a.addEventListener('click',function(ev){
 if(touch&&!a.classList.contains('open')){ev.preventDefault();
 document.querySelectorAll('a.ev.open').forEach(function(o){o.classList.remove('open');});a.classList.add('open');}});});
function tabs(sel,item,pane,key){document.querySelectorAll(sel).forEach(function(nav){var box=nav.parentNode;
 nav.querySelectorAll('a').forEach(function(a){a.addEventListener('click',function(ev){ev.preventDefault();
 nav.querySelectorAll('a').forEach(function(b){b.classList.toggle('active',b===a);});
 box.querySelectorAll(pane).forEach(function(p){p.classList.toggle('on',p.dataset[key]===a.dataset[key]);});});});});}
tabs('nav.pv','a','.ppane','p'); tabs('nav.et','a','.tpane','t');
var n=1000;
document.querySelectorAll('form.etabs[data-new]').forEach(function(f){f.addEventListener('submit',function(){
 f.querySelectorAll('input.posttext').forEach(function(i){i.remove();});
 document.querySelectorAll('details.postedit textarea[data-kind]').forEach(function(t){if(t.value===t.defaultValue)return;
  var i=document.createElement('input');i.type='hidden';i.className='posttext';i.name='post_'+t.dataset.kind;i.value=t.value;f.appendChild(i);});});});
document.addEventListener('click',function(ev){var t=ev.target;
 var ta=t.closest('.tagadd');
 if(ta){var ti=ta.closest('.tagbox').querySelector('input'),have=ti.value.split(',').map(function(x){return x.trim();}).filter(Boolean),
   low=ta.dataset.tag.toLowerCase(),at=have.map(function(x){return x.toLowerCase();}).indexOf(low);
  if(at<0)have.push(ta.dataset.tag);else have.splice(at,1);ti.value=have.join(', ');}
 else if(t.closest('.addrem')){var c=t.closest('.ocard');var h=c.querySelector('template.remtpl').innerHTML.replace(/__N__/g,String(n++));
  c.querySelector('.rems').insertAdjacentHTML('beforeend',h);}
 else if(t.closest('.rem .rm')){t.closest('.rem').remove();}
 else if(t.closest('.addpoll')||t.closest('.rmpoll')){var p=t.closest('.poll'),on=!!t.closest('.addpoll');
  p.querySelector('.pollbody').hidden=!on;p.querySelector('.addpoll').hidden=on;p.querySelector('.nopoll').hidden=on;
  p.querySelector('input[name=poll_enabled]').value=on?'1':'0';}});
})();
"""


# ---- small helpers --------------------------------------------------------------------------------------------------
def qtip(text: str) -> str:
    from .web import qtip as _q
    return _q(text)


def tog(name: str, on: bool, label: str = "On") -> str:
    return (f'<label class="switch"><input type="checkbox" name="{e(name)}" value="1"{" checked" if on else ""}> '
            f'{e(label)}</label>')


def num(name: str, value, unit: str, low: int = 0, high: int = 100000, width: int = 90) -> str:
    return (f'<span class="numu"><input type="number" name="{e(name)}" value="{e(str(value))}" min="{low}" '
            f'max="{high}" style="width:{width}px"> {e(unit)}</span>')


def field(label: str, help_text: str, control: str) -> str:
    """A settings row with its explanation in a ? tooltip beside the label, not under it."""
    tip = qtip(help_text) if help_text else ""
    return f'<div class="field"><div><strong>{e(label)}</strong>{tip}</div><div>{control}</div></div>'


def voice_channels(guild) -> list[tuple[int, str]]:
    from .web import channel_label, sidebar
    kinds = (discord.ChannelType.voice, discord.ChannelType.stage_voice)
    return [(c.id, channel_label(c)) for c in sidebar(guild) if c.type in kinds]


def ping_roles(guild) -> list[tuple[int, str]]:
    from .web import roles
    return [(guild.id, "@everyone")] + [(rid, "@" + name) for rid, name in roles(guild)]


def pacific(at: datetime, fmt: str = "%a, %b %-d · %-I:%M %p") -> str:
    return at.astimezone(grid.ZONE).strftime(fmt)


def chan_name(guild, cid) -> str:
    c = guild.get_channel(cid) if cid else None
    if c is None:
        return "not set"
    return ("🔊 " if c.type in (discord.ChannelType.voice, discord.ChannelType.stage_voice) else "#") + c.name


def as_int(form, key: str, low: int, high: int, default: int) -> int:
    try:
        value = int(float(str(form.get(key, default)).strip() or default))
    except ValueError:
        return default
    return max(low, min(high, value))


def as_id(form, key: str) -> Optional[int]:
    raw = str(form.get(key, "")).strip()
    return int(raw) if raw.isdigit() else None


def colour_class(event_id: int) -> str:
    return f"c{(event_id - 1) % 5 + 1}"


def defaults_from(settings, server_id: int) -> dict[str, Any]:
    """A new event's fields, from Events > Settings."""
    today = grid.local_day()
    return {"id": None, "server_id": server_id, "name": "", "description": "",
            "planning_channel_id": settings["event_planning_channel_id"],
            "voice_channel_id": settings["event_voice_channel_id"], "first_date": today.isoformat(),
            "start_time": settings["event_start_time"], "length_minutes": settings["event_length_minutes"],
            "repeat": settings["event_repeat"], "ping_role_id": settings["event_ping_role_id"],
            "signup_enabled": settings["event_on_signup"], "autostart_enabled": settings["event_on_autostart"],
            "autostart_window": settings["event_window_minutes"], "cancel_enabled": settings["event_on_cancel"],
            "poll_enabled": settings["event_on_poll"], "suggest_close_hours": settings["event_suggest_hours"],
            "poll_end_hours": settings["event_poll_hours"],
            "suggest_close_unit": settings["event_suggest_unit"], "poll_end_unit": settings["event_poll_unit"], "poll_answers": settings["event_poll_answers"],
            "poll_remembered": 1, "poll_multi": settings["event_poll_multi"], "tags": "",
            "reward_enabled": settings["event_on_reward"], "reward_energy": 10,
            "reward_shards": 0, "reward_minutes": 60, "paused": 0,
            "signup_open_amount": settings["event_signup_amount"], "signup_open_unit": settings["event_signup_unit"]}


def default_reminders(settings) -> list[dict]:
    out = []
    if settings["event_on_reminder"]:
        out.append({"enabled": 1, "final": 0, "amount": settings["event_reminder_hours"], "unit": "hours"})
    if settings["event_on_final"]:
        out.append({"enabled": 1, "final": 1, "amount": settings["event_final_minutes"], "unit": "minutes"})
    return out


# ---- sample posts for the previews ----------------------------------------------------------------------------------
def sample_date(event, row=None) -> dict:
    """The open date, or a made-up one at the event's next start, for the previews."""
    if row is not None:
        return dict(row)
    first = datetime.fromisoformat(event["first_date"]).date() if event.get("first_date") else grid.local_day()
    now = datetime.now(timezone.utc)
    start = None
    try:
        start = rules.next_start(first, event["repeat"], event["start_time"], now)
    except ValueError:
        pass
    start = start or now + timedelta(days=1)
    return {"id": 0, "starts_at": start.isoformat(timespec="seconds"), "delay_minutes": 0, "status": "scheduled",
            "poll_message_id": None, "winner_game": "Lethal Company", "channel_id": event.get("planning_channel_id")}


def poll_html(question: str, options: list[str], multiple: bool = False) -> str:
    rows = "".join(f'<div class="pa"><span>{e(o)}</span><span class="muted">0 votes</span></div>' for o in options[:10])
    pick = "Select one or more answers" if multiple else "Select one answer"
    return (f'<div class="dpoll"><div class="pq">{e(question)}</div><div class="pm">{pick}</div>{rows}'
            '<div class="pm">ends when the poll closes</div></div>')


def kind_html(guild, event, date_row, kind: str, texts: dict, settings, signups=(), suggestions=(),
              remembered=()) -> str:
    """One post as Discord shows it, for the preview column."""
    from .web import embed_html
    now = datetime.now(timezone.utc)
    window = event["autostart_window"]
    if kind == "ev_signup":
        rows = list(signups) or [{"user_id": 0}]
        embed = evcog.signup_embed(guild, event, date_row, list(signups), texts)
        if not signups:
            embed = evcog.signup_embed(guild, event, date_row, [], texts)
        return embed_html(embed, guild, ("✅ Sign up", "🔔 Discord event"), now=now)
    if kind == "ev_suggest":
        sugg = list(suggestions) or [{"game_key": "lethalcompany", "name": "Lethal Company"},
                                     {"game_key": "lethalcompany", "name": "Lethal Company"},
                                     {"game_key": "minecraft", "name": "Minecraft"}]
        embed = evcog.suggest_embed(guild, event, {**date_row, "poll_message_id": None}, sugg, list(remembered), texts)
        return embed_html(embed, guild, ("💡 Suggest a game",), now=now)
    if kind == "ev_poll":
        options = [o.name for o in rules.poll_options(list(remembered), list(suggestions), event["poll_answers"],
                                                     settings["event_remember_plays"], bool(event["poll_remembered"]))]
        return poll_html(evcog.poll_question(guild, event, date_row, texts),
                         options or ["Lethal Company", "Minecraft", "Among Us"], bool(event["poll_multi"]))
    if kind == "ev_winner":
        return embed_html(evcog.winner_embed(guild, event, date_row, date_row.get("winner_game") or "Lethal Company",
                                             4, 9, texts, bool(event["poll_multi"])), guild, now=now)
    if kind == "ev_reminder":
        return embed_html(evcog.reminder_embed(guild, event, date_row, len(signups), False, texts, window), guild, now=now)
    if kind == "ev_final":
        tags = " ".join("@" + (getattr(guild.get_member(s["user_id"]), "display_name", "member")) for s in signups)
        drawn = embed_html(evcog.reminder_embed(guild, event, date_row, len(signups), True, texts, window), guild,
                           (f"⏳ Delay {settings['event_delay_short']} min", f"⏳ Delay {settings['event_delay_long']} min"),
                           now=now)
        return (f'<p style="margin:0 0 4px">{e(tags or "@Nova @Pixel @Rook")}</p>' + drawn)
    if kind == "ev_cancel":
        first = datetime.fromisoformat(event["first_date"]).date()
        nxt = rules.next_start(first, event["repeat"], event["start_time"], rules.date_start(date_row))
        return embed_html(evcog.cancel_embed(guild, event, date_row, nxt, texts, window), guild, now=now)
    return ""


def post_editor(server, event_id, kind: str, texts: dict, csrf: str) -> str:
    """The Edit text box under a post's preview. On a new event (event_id None) the text is kept in the box and saved
    with the event when Create event is pressed."""
    saved = texts.get(kind)
    text = posttext.template_for(kind, saved)
    chips = "".join(f'<li><button type="button" class="chip" data-insert="{{{e(n)}}}">{{{e(n)}}}</button>'
                    f'<span>{e(w)}</span></li>' for n, w in posttext.VARIABLES[kind])
    state = "Edited" if saved else "Built-in text"
    reset = ('<button class="plain" name="action" value="reset" formnovalidate>Reset to built-in</button>'
             if saved else "")
    new = event_id is None
    buttons = ('<p class="muted">Saved with the event when you press <b>Create event</b>.</p>' if new else
               f'<div class="pbtns"><button name="action" value="save">Save text</button>{reset}</div>')
    return (f'<details class="postedit"><summary>Edit text <span class="tag{"" if saved else " off"}">{state}</span>'
            f'</summary><form method="post" action="/s/{server.id}/events/posttext" '
            f'data-preview="/s/{server.id}/events/posttext/preview">'
            f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="event" value="{"new" if new else event_id}">'
            f'<input type="hidden" name="kind" value="{kind}">'
            '<p class="muted">The first line, starting with <code>#</code>, is the title. <code>##</code> starts a '
            'full-width section and <code>###</code> a small side-by-side box. Times from a value show in each '
            'reader\'s own time zone. A section that comes out empty is left out.</p>'
            f'<textarea name="text" rows="10" maxlength="{posttext.TEMPLATE_MAX}" aria-label="Post text" data-kind="{kind}">{e(text)}</textarea>'
            '<p class="perr" role="status" aria-live="polite"></p>'
            f'<h3>Values</h3><ul class="chips">{chips}</ul>'
            f'{buttons}</form></details>')


# ---- Calendar -------------------------------------------------------------------------------------------------------
async def calendar_page(app, server, request) -> str:
    db = app.bot.db
    today = grid.local_day()
    try:
        year, month = (int(x) for x in request.query.get("m", "").split("-"))
        date(year, month, 1)
    except ValueError:
        year, month = today.year, today.month
    days = rules.month_grid(year, month)
    lo, hi = days[0], days[-1]
    events = {ev["id"]: ev for ev in await db.list_events(server.id)}
    by_day: dict[date, list] = {}
    start_utc = datetime.combine(lo, datetime.min.time(), grid.ZONE).astimezone(timezone.utc)
    end_utc = datetime.combine(hi + timedelta(days=1), datetime.min.time(), grid.ZONE).astimezone(timezone.utc)
    stored = await db.event_dates_between(server.id, start_utc.isoformat(), end_utc.isoformat())
    known: set[tuple[int, date]] = set()
    counts: dict[int, int] = {}
    for row in stored:
        ev = events.get(row["event_id"])
        if ev is None:
            continue
        at = rules.date_start(row)
        day = at.astimezone(grid.ZONE).date()
        known.add((ev["id"], datetime.fromisoformat(row["starts_at"]).astimezone(grid.ZONE).date()))
        counts[row["id"]] = len(await db.signups(row["id"]))
        by_day.setdefault(day, []).append((at, ev, row))
    now = datetime.now(timezone.utc)
    for ev in events.values():
        if ev["paused"]:
            continue
        last = await db.last_event_date(ev["id"])
        after = datetime.fromisoformat(last["starts_at"]) if last else now - timedelta(minutes=5)
        first = datetime.fromisoformat(ev["first_date"]).date()
        for day in rules.dates_between(first, ev["repeat"], lo, hi):
            at = rules.start_on(day, ev["start_time"])
            if at <= after or (ev["id"], day) in known:
                continue
            by_day.setdefault(day, []).append((at, ev, None))
    cells = []
    for day in days:
        cls = ["day"] + (["out"] if day.month != month else []) + (["today"] if day == today else [])
        chips = []
        for at, ev, row in sorted(by_day.get(day, []), key=lambda t: t[0]):
            status = row["status"] if row else "scheduled"
            t = at.astimezone(grid.ZONE)
            short = f"{(t.hour % 12) or 12}{'' if t.minute == 0 else f':{t.minute:02d}'}{'a' if t.hour < 12 else 'p'}"
            chips.append(f'<a class="ev {status} {colour_class(ev["id"])}" href="/s/{server.id}/events?event={ev["id"]}">'
                         f'<i class="st"></i><span class="et"><span class="tl">{e(t.strftime("%-I:%M %p"))}</span>'
                         f'<span class="ts">{short}</span></span> <span class="en">{e(ev["name"])}</span>'
                         + pop(server, ev, row, at, counts.get(row["id"]) if row else None) + "</a>")
        cells.append(f'<div class="{" ".join(cls)}"><div class="dn">{day.day}</div>{"".join(chips)}</div>')
    head = "".join(f'<div class="wd">{d}</div>' for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"))
    prev_m = date(year, month, 1) - timedelta(days=1)
    next_m = date(year, month, 28) + timedelta(days=7)
    base = f"/s/{server.id}/events_calendar"
    upcoming = await upcoming_list(app, server, events, now)
    return (f'<div class="calbar"><div class="row" style="margin:0"><h2 style="margin:0">{date(year, month, 1):%B %Y}</h2>'
            + qtip("Times are Pacific (BC, UTC-7). Hover an event for its details, click it to open it.")
            + f'</div><div class="row" style="margin:0"><a class="btn plain sm" href="{base}?m={prev_m:%Y-%m}" '
              f'aria-label="Previous month">‹</a><a class="btn plain sm" href="{base}">Today</a>'
              f'<a class="btn plain sm" href="{base}?m={next_m:%Y-%m}" aria-label="Next month">›</a>'
              f'<a class="btn sm" href="/s/{server.id}/events?event=new">New event</a></div></div>'
              f'<div class="calwrap"><div><div class="cal">{head}{"".join(cells)}</div>'
              '<div class="legend"><span><i class="st"></i>Scheduled</span><span><i class="st live"></i>Live</span>'
              '<span><i class="st done"></i>Done</span><span><i class="st can"></i>Cancelled</span></div></div>'
              f'<aside><h2>Upcoming</h2>{upcoming}</aside></div>')


def pop(server, ev, row, at: datetime, signups: Optional[int]) -> str:
    status = rules.STATUSES.get(row["status"], row["status"]) if row else "Planned"
    first = datetime.fromisoformat(ev["first_date"]).date()
    on = [n for n, k in (("Signup", "signup_enabled"), ("poll", "poll_enabled"), ("auto start", "autostart_enabled"))
          if ev[k]]
    extra = ""
    if row is not None:
        extra += f'<div><span>Signups</span>{signups or 0}</div>'
        if row["winner_game"]:
            extra += f'<div><span>Game</span>{e(row["winner_game"])}</div>'
        if row["note"]:
            extra += f'<div><span>Note</span>{e(row["note"])}</div>'
    hours = ev["length_minutes"] / 60
    length = f"{hours:g} h" if ev["length_minutes"] % 30 == 0 else f'{ev["length_minutes"]} min'
    return (f'<span class="pop" role="tooltip"><b>{e(ev["name"])}</b><span class="pwhen" style="display:block">'
            f'{e(pacific(at))} Pacific · {length}</span><span class="pgrid">'
            f'<div><span>Status</span>{e(status)}</div><div><span>Voice</span>{e(chan_name(server, ev["voice_channel_id"]))}</div>'
            f'<div><span>Planning</span>{e(chan_name(server, ev["planning_channel_id"]))}</div>'
            f'<div><span>Repeat</span>{e(rules.REPEATS.get(ev["repeat"], ev["repeat"]))}</div>{extra}'
            f'<div><span>On</span>{e(", ".join(on) or "nothing extra")}</div></span>'
            '<span class="obtn">Open event →</span></span>')


async def upcoming_list(app, server, events: dict, now: datetime, count: int = 6) -> str:
    db = app.bot.db
    items = []
    for ev in events.values():
        row = await db.open_event_date(ev["id"])
        if row is not None:
            n = len(await db.signups(row["id"]))
            items.append((rules.date_start(row), ev, f"{n} signed up" + (" · live now" if row["status"] == "live" else ""),
                          row["status"] == "live" or rules.date_start(row) - now < timedelta(hours=24)))
            after = datetime.fromisoformat(row["starts_at"])
        else:
            if ev["paused"]:
                continue
            last = await db.last_event_date(ev["id"])
            after = max(datetime.fromisoformat(last["starts_at"]) if last else now, now)
        first = datetime.fromisoformat(ev["first_date"]).date()
        for _ in range(3):
            nxt = None if ev["paused"] else rules.next_start(first, ev["repeat"], ev["start_time"], after)
            if nxt is None:
                break
            items.append((nxt, ev, rules.REPEATS.get(ev["repeat"], ""), False))
            after = nxt
    items.sort(key=lambda t: t[0])
    if not items:
        return '<p class="muted">Nothing planned yet.</p>'
    out = []
    for at, ev, note, hot in items[:count]:
        local = at.astimezone(grid.ZONE)
        out.append(f'<a class="upc{" now" if hot else ""}" href="/s/{server.id}/events?event={ev["id"]}">'
                   f'<div class="ud"><b>{local.day}</b><span>{local:%b}</span></div><div><b>{e(ev["name"])}</b>'
                   f'<div class="muted">{local:%a} {e(local.strftime("%-I:%M %p"))} · {e(note)}</div></div></a>')
    return "".join(out)


# ---- Events list and the event page ---------------------------------------------------------------------------------
async def events_page(app, server, csrf, request) -> str:
    which = request.query.get("event", "")
    if which == "new":
        return await event_page(app, server, csrf, None)
    if which.isdigit():
        ev = await app.bot.db.get_event(int(which))
        if ev is not None and ev["server_id"] == server.id:
            return await event_page(app, server, csrf, ev)
    return await events_list(app, server)


async def events_list(app, server) -> str:
    db = app.bot.db
    rows = []
    for ev in await db.list_events(server.id):
        row = await db.open_event_date(ev["id"])
        last = await db.last_event_date(ev["id"])
        if row is not None:
            when = pacific(rules.date_start(row))
            signups = len(await db.signups(row["id"]))
            state = '<span class="tag">Live</span>' if row["status"] == "live" else '<span class="tag">Signups open</span>'
        else:
            first = datetime.fromisoformat(ev["first_date"]).date()
            nxt = None if ev["paused"] else rules.next_start(first, ev["repeat"], ev["start_time"],
                                                              datetime.now(timezone.utc))
            when = pacific(nxt) if nxt else "—"
            signups = 0
            state = ('<span class="tag off">Paused</span>' if ev["paused"] else
                     f'<span class="tag off">Done {e(pacific(rules.date_start(last), "%b %-d"))}</span>' if last and not nxt
                     else '<span class="tag off">Setting up</span>')
        rows.append(f'<tr><td><a href="/s/{server.id}/events?event={ev["id"]}"><b>{e(ev["name"])}</b></a></td>'
                    f'<td>{e(when)}</td><td>{e(rules.REPEATS.get(ev["repeat"], ev["repeat"]))}</td>'
                    f'<td>{e(chan_name(server, ev["planning_channel_id"]))} → {e(chan_name(server, ev["voice_channel_id"]))}</td>'
                    f'<td class="n">{signups}</td><td>{state}</td>'
                    f'<td><a class="btn plain sm" href="/s/{server.id}/events?event={ev["id"]}">Edit</a></td></tr>')
    body = "".join(rows) or '<tr><td colspan="7" class="muted">No events yet. Press New event to plan one.</td></tr>'
    return (f'<div class="calbar"><div class="row" style="margin:0"><h2 style="margin:0">All events</h2>'
            + qtip("Each event makes a Discord event in its voice channel. A repeating event sets up its next date "
                   "when the last one finishes.")
            + f'</div><a class="btn sm" href="/s/{server.id}/events?event=new">New event</a></div>'
              '<table><thead><tr><th>Event</th><th>Next date (Pacific)</th><th>Repeat</th><th>Planning → voice</th>'
              f'<th class="n">Signups</th><th>Status</th><th></th></tr></thead><tbody>{body}</tbody></table>')


def unit_pick(name: str, amount, unit_name: str, unit: str, after: str, units_from=rules.SIGNUP_UNITS,
              low: int = 0) -> str:
    units = "".join(f'<option value="{u}"{" selected" if u == unit else ""}>{u}</option>' for u in units_from)
    return (f'<span class="numu"><input type="number" name="{name}" value="{e(str(amount))}" min="{low}" max="1440" '
            f'style="width:80px" aria-label="How long before"> <select name="{unit_name}" aria-label="Unit">{units}'
            f'</select> {e(after)}</span>')


def reminder_row(uid: str, enabled: bool, final: bool, amount: int, unit: str) -> str:
    units = "".join(f'<option value="{u}"{" selected" if u == unit else ""}>{u}</option>' for u in rules.UNITS)
    return (f'<div class="rem"><input type="hidden" name="rem" value="{uid}">'
            f'{tog(f"rem_on_{uid}", enabled)}{tog(f"rem_final_{uid}", final, "Final")}'
            f'<span class="numu"><input type="number" name="rem_amount_{uid}" value="{amount}" min="1" max="20160" '
            f'style="width:80px" aria-label="How long before"> <select name="rem_unit_{uid}" aria-label="Unit">{units}'
            '</select> before</span><button type="button" class="plain sm rm" aria-label="Remove reminder">Remove</button></div>')


def tag_box(value: str, known: list[str], label: str) -> str:
    """A comma list of tags, with a button for each tag already in use so the spelling matches."""
    size = rules.TAGS_MAX * (rules.TAG_MAX + 2)
    buttons = "".join(f'<button type="button" class="plain tagadd" data-tag="{e(t)}">+ {e(t)}</button>' for t in known)
    return (f'<div class="tagbox"><input class="text" name="tags" maxlength="{size}" value="{e(value)}" '
            f'aria-label="{e(label)}" placeholder="guest night, co-op">'
            + (f'<div class="tagadds">{buttons}</div>' if buttons else "") + "</div>")


def tag_matches(ev: dict, remembered: list) -> str:
    """Which remembered games an event's saved tags let through."""
    if not (rules.parse_tags(ev["tags"]) and ev["poll_enabled"] and ev["poll_remembered"]):
        return ""
    if not remembered:
        return ('<p class="muted tagnote">No remembered game has a matching tag yet, so the poll would hold only '
                'members\' suggestions. Tag games on Events &gt; Games.</p>')
    names = ", ".join(g["name"] for g in remembered[:8])
    more = f" and {len(remembered) - 8} more" if len(remembered) > 8 else ""
    return f'<p class="muted tagnote">Matching games: {e(names)}{more}</p>'


def event_form(server, ev: dict, reminders: list, csrf: str, settings, remembered: list, known_tags: list[str]) -> str:
    from .web import select, text_channels
    eid = ev["id"] or "new"
    first = ev["first_date"]
    hint = ""
    try:
        hint = rules.repeat_text(datetime.fromisoformat(first).date(), ev["repeat"], ev["start_time"])
    except ValueError:
        pass
    repeat = select("repeat", list(rules.REPEATS.items()), ev["repeat"])
    basics = (field("Name", "", f'<input class="text" name="name" maxlength="{rules.NAME_MAX}" required '
                                f'value="{e(ev["name"])}" placeholder="Event name">')
              + field("Description", "Shown on the Discord event and the signup post.",
                      f'<textarea class="desc" name="description" maxlength="{rules.DESCRIPTION_MAX}">{e(ev["description"])}</textarea>')
              + field("Planning channel", "Signup, suggestions, poll and reminders go here.",
                      select("planning_channel_id", text_channels(server), ev["planning_channel_id"], blank="pick one"))
              + field("Voice channel", "The Discord event is held here.",
                      select("voice_channel_id", voice_channels(server), ev["voice_channel_id"], blank="pick one"))
              + field("Date and start", "Pacific time (BC, UTC-7). For a repeating event, the first date.",
                      f'<div class="row" style="margin:0"><input type="date" name="first_date" value="{e(first)}" required>'
                      f'<input type="time" name="start_time" value="{e(ev["start_time"])}" required></div>')
              + field("Signup start time", "When the signup post and the Discord event go up. 0 = as soon as the "
                      "date is set up (right after the last date ends).",
                      unit_pick("signup_open_amount", ev["signup_open_amount"], "signup_open_unit",
                                ev["signup_open_unit"], "before the start"))
              + field("Length", "", num("length_hours", f'{ev["length_minutes"] / 60:g}', "hours", 0, 24, 80)
                      .replace('type="number"', 'type="number" step="0.25"'))
              + field("Repeat", "", repeat + (f'<div class="muted" style="margin-top:6px">{e(hint)}</div>' if hint else ""))
              + field("Tags", "Separate tags with commas. With a tag, this event's game poll only recommends remembered "
                      "games that have one of the same tags (set on Events > Games). Members can still suggest "
                      "anything. No tags = every remembered game.",
                      tag_box(ev["tags"], known_tags, "Tags") + tag_matches(ev, remembered))
              + field("Ping role", "Pinged on the signup and suggestions posts.",
                      select("ping_role_id", ping_roles(server), ev["ping_role_id"], blank="none")))
    always = (field("Signup post", "Sign up button and live list. Interested clicks on the Discord event count too.",
                    tog("signup_enabled", ev["signup_enabled"]))
              + field("Auto start", "Starts the Discord event when someone signed up is in the voice channel.",
                      tog("autostart_enabled", ev["autostart_enabled"])
                      + num("autostart_window", ev["autostart_window"], "minutes either side", 1, 180))
              + field("Cancel if nobody shows", "At the end of the window, unless a delay was pressed.",
                      tog("cancel_enabled", ev["cancel_enabled"]))
              + field("Attendance reward", "For future events: signed-up members in the voice channel long enough.",
                      tog("reward_enabled", ev["reward_enabled"])
                      + '<div class="row" style="margin:6px 0 0">'
                      + num("reward_energy", ev["reward_energy"], "Energy", 0, 1000, 80)
                      + num("reward_shards", ev["reward_shards"], "Cipher Shards", 0, 1000, 80)
                      + num("reward_minutes", ev["reward_minutes"], "minutes in voice", 1, 1440, 80) + "</div>")
              + field("Pause", "A paused event sets up no new dates.", tog("paused", ev["paused"])))
    rems = "".join(reminder_row(str(i), bool(r["enabled"]), bool(r["final"]), r["amount"], r["unit"])
                   for i, r in enumerate(reminders))
    reminders_card = ('<div class="ocard"><div class="ohead"><h3>Reminders'
                      + qtip("A reminder posts a countdown in the planning channel with no ping. Final tags only those "
                             f"signed up and adds the Delay {settings['event_delay_short']} min and Delay "
                             f"{settings['event_delay_long']} min buttons.")
                      + '</h3><button type="button" class="plain sm addrem">+ Add reminder</button></div>'
                      f'<div class="rems">{rems}</div><template class="remtpl">'
                      + reminder_row("__N__", True, False, 1, "hours") + '</template></div>')
    added = bool(ev["poll_enabled"])
    poll_card = (f'<div class="ocard poll"><input type="hidden" name="poll_enabled" value="{1 if added else 0}">'
                 '<div class="ohead"><h3>Game poll</h3>'
                 f'<button type="button" class="plain sm addpoll"{" hidden" if added else ""}>+ Add poll</button></div>'
                 f'<p class="muted nopoll"{" hidden" if added else ""}>No poll for this event. Adding one also posts '
                 'the game suggestions.</p>'
                 f'<div class="pollbody"{"" if added else " hidden"}>'
                 + field("Suggestions close", "The suggestions post opens with the signup and pings the event's role.",
                         unit_pick("suggest_close_hours", ev["suggest_close_hours"], "suggest_close_unit",
                                   ev["suggest_close_unit"], "before", rules.UNITS, 1))
                 + field("Poll ends", "The winner is posted when the poll ends.",
                         unit_pick("poll_end_hours", ev["poll_end_hours"], "poll_end_unit", ev["poll_end_unit"],
                                   "before", rules.UNITS))
                 + field("Poll answers", "Discord allows up to 10.", num("poll_answers", ev["poll_answers"], "answers", 2, 10, 80))
                 + field("Poll choice", "Single choice: each member picks one game. Multiple choice: members can pick "
                         "as many as they like, and the game with the most votes wins. A poll that is already open "
                         "doesn't change.",
                         select("poll_multi", [(0, "Single choice"), (1, "Multiple choice")], ev["poll_multi"]))
                 + field("Use remembered games",
                         f'Up to half the poll comes from games that won {settings["event_remember_plays"]} or more polls: the 2 '
                         'most recent winners, then random ones. The rest are the most suggested. If the event has tags, only games with a matching tag count. See Events > Games.',
                         tog("poll_remembered", ev["poll_remembered"]))
                 + '<button type="button" class="warn sm rmpoll">Remove poll</button></div></div>')
    buttons = ('<button>Save event</button>' if ev["id"] else '<button>Create event</button>')
    return (f'<form method="post" action="/s/{server.id}/events/save" class="etabs"{"" if ev["id"] else " data-new"}>'
            f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="event" value="{eid}">'
            '<nav class="subtabs views et"><a href="#" class="active" data-t="ev">Event</a>'
            '<a href="#" data-t="op">Options</a></nav>'
            f'<div class="tpane on" data-t="ev"><div class="settings panel" style="padding:4px 24px 12px;margin-bottom:24px">{basics}</div></div>'
            f'<div class="tpane" data-t="op"><div class="settings panel" style="padding:4px 24px 12px;margin-bottom:24px">{always}</div>'
            f'{reminders_card}{poll_card}</div><div class="pbtns">{buttons}</div></form>')


async def event_page(app, server, csrf, ev_row) -> str:
    db = app.bot.db
    settings = await db.get_settings(server.id)
    if ev_row is None:
        ev = defaults_from(settings, server.id)
        reminders = default_reminders(settings)
        texts, row = {}, None
    else:
        ev = dict(ev_row)
        reminders = [dict(r) for r in await db.event_reminders(ev["id"])]
        texts = await db.event_post_texts(ev["id"])
        row = await db.open_event_date(ev["id"])
    signups = await db.signups(row["id"]) if row else []
    suggestions = await db.suggestions(row["id"]) if row else []
    games = await db.event_games(server.id)
    remembered = rules.games_for_event(games, ev["tags"], settings["event_remember_plays"])
    known_tags = rules.tags_in_use([*games, *await db.list_events(server.id)])
    sample = sample_date(ev, row)
    parts = [f'<p style="margin:0 0 8px"><a href="/s/{server.id}/events">← All events</a></p>']
    if ev["id"] is None:
        parts.append('<h1>New event</h1><p class="sub">Starts from Events &gt; Settings. Each post\'s text can be edited '
                     'before you create it. Saving makes the Discord event and posts the signup when its signup start '
                     'time comes.</p>')
    else:
        first = datetime.fromisoformat(ev["first_date"]).date()
        tags = f'<span class="tag">{e(rules.REPEATS.get(ev["repeat"], ev["repeat"]))}</span>'
        tags += "".join(f'<span class="tag off">{e(t)}</span>' for t in rules.parse_tags(ev["tags"]))
        if ev["paused"]:
            tags += '<span class="tag off">Paused</span>'
        parts.append(f'<div class="row" style="margin:0 0 6px"><h1 style="margin:0">{e(ev["name"])}</h1>{tags}</div>'
                     f'<p class="sub">{e(chan_name(server, ev["planning_channel_id"]))} → '
                     f'{e(chan_name(server, ev["voice_channel_id"]))} · {e(rules.repeat_text(first, ev["repeat"], ev["start_time"]))} Pacific'
                     + (f' · <a href="https://discord.com/events/{server.id}/{row["discord_event_id"]}">Open the Discord event</a>'
                        if row and row["discord_event_id"] else "") + "</p>")
        parts.append(await this_date_panel(app, server, ev, row, signups, suggestions, reminders, csrf))
    previews = []
    tabs = []
    for i, kind in enumerate(KINDS_SHOWN):
        if kind in ("ev_suggest", "ev_poll", "ev_winner") and not ev["poll_enabled"] and ev["id"] is not None:
            continue
        drawn = kind_html(server, {**ev, "name": ev["name"] or "New event"}, sample, kind, texts, settings, signups,
                          suggestions, remembered)
        editor = post_editor(server, ev["id"], kind, texts, csrf)
        on = " on" if not previews else ""
        tabs.append(f'<a href="#" data-p="{kind}"{" class=active" if not tabs else ""}>{e(posttext.EVENT_KIND_NAMES[kind])}</a>')
        previews.append(f'<div class="ppane{on}" data-p="{kind}"><div class="discord"><div class="av"></div><div class="dmsg">'
                        f'<b>Master Control Program</b><span class="appb">APP</span><div class="drawn">{drawn}</div></div></div>'
                        f'<p class="muted">{e(KIND_NOTES[kind])}</p>{editor}</div>')
    where = chan_name(server, ev["planning_channel_id"])
    parts.append('<div class="split evpage" style="margin-top:8px"><div><h2>Event setup'
                 + qtip("Event holds the basics. Options holds the switches, reminders and poll for this event; "
                        "new events start from Events > Settings.") + "</h2>"
                 + event_form(server, ev, reminders, csrf, settings, remembered, known_tags)
                 + (f'<form method="post" action="/s/{server.id}/events/delete" style="margin-top:12px" '
                    f'onsubmit="return confirm(\'Delete this event and its Discord event?\')">'
                    f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="event" value="{ev["id"]}">'
                    '<button class="warn">Delete event</button></form>' if ev["id"] else "")
                 + '</div><div class="stick"><h2>Posts'
                 + qtip(f"How each post looks in {where}. Times show in each reader's own time zone; here they're Pacific.")
                 + f'</h2><nav class="subtabs views pv">{"".join(tabs)}</nav>{"".join(previews)}</div></div>')
    if ev["id"] is not None:
        parts.append(await history(app, server, ev))
    return "".join(parts)


async def this_date_panel(app, server, ev, row, signups, suggestions, reminders, csrf) -> str:
    sid = server.id

    def action(name: str, label: str, cls: str = "plain") -> str:
        return (f'<form class="inline" method="post" action="/s/{sid}/events/action"><input type="hidden" name="csrf" '
                f'value="{csrf}"><input type="hidden" name="event" value="{ev["id"]}"><input type="hidden" name="action" '
                f'value="{name}"><button class="{cls} sm">{e(label)}</button></form>')
    if row is None:
        note = "Paused: no new dates are set up." if ev["paused"] else "No date is set up right now."
        return (f'<div class="panel thisdate"><div class="calbar" style="margin:0"><h2 style="margin:0">{e(note)}</h2>'
                + ("" if ev["paused"] else action("setup", "Set up the next date")) + "</div></div>")
    settings = await app.bot.db.get_settings(server.id)
    start = rules.date_start(row)
    now = datetime.now(timezone.utc)
    left = start - now
    until = (f"{max(0, int(left.total_seconds() // 3600))} h" if left > timedelta(hours=1)
             else f"{max(0, int(left.total_seconds() // 60))} min")
    buttons = []
    if row["status"] == "scheduled":
        buttons += [action("repost", "Repost signup"), action("start", "Start now")]
        if not row["delay_minutes"]:
            buttons.append(action("delay_short", f"Delay {settings['event_delay_short']} min"))
        buttons += [action("skip", "Skip this date"), action("cancel", "Cancel this date", "warn")]
    else:
        buttons.append(action("end", "End now", "warn"))
    if row["winner_game"]:
        game = f"<strong>{e(row['winner_game'])}</strong><span>poll winner</span>"
    elif row["poll_message_id"]:
        game = "<strong>Open</strong><span>poll</span>"
    elif ev["poll_enabled"]:
        game = f"<strong>{len(suggestions)}</strong><span>suggestions</span>"
    else:
        game = "<strong>—</strong><span>no poll</span>"
    stats = (f'<div class="stats" style="grid-template-columns:repeat(4,minmax(0,1fr));margin-top:12px">'
             f'<div><strong>{len(signups)}</strong><span>signed up</span></div><div>{game}</div>'
             f'<div><strong>{"Live" if row["status"] == "live" else until}</strong>'
             f'<span>{"now" if row["status"] == "live" else "until start"}</span></div>'
             f'<div><strong>{row["delay_minutes"] or 0} min</strong><span>delay</span></div></div>')
    chips = "".join(f'<span class="who-chip">{e(getattr(server.get_member(s["user_id"]), "display_name", str(s["user_id"])))}'
                    f'<small>{"Interested" if s["source"] == "interested" else "button"}</small></span>' for s in signups)
    sent = {r["reminder_id"] for r in await app.bot.db.reminders_sent(row["id"])}
    opens = rules.signup_opens(start, ev["signup_open_amount"], ev["signup_open_unit"])
    if opens is None:
        steps = [(datetime.fromisoformat(row["created_at"]), "Date set up, signup posted", True)]
    else:
        steps = [(opens, "Signup posted, Discord event made" if ev["signup_enabled"] else "Discord event made",
                  bool(row["signup_message_id"] or row["discord_event_id"]))]
    if ev["poll_enabled"]:
        close = rules.event_suggestions_close(ev, start)
        steps.append((close, "Suggestions close, poll posted", bool(row["poll_message_id"]) or row["poll_closed"]))
        steps.append((rules.event_poll_ends(ev, start), "Poll ends, winner posted", bool(row["poll_closed"])))
    for r in reminders:
        if r["enabled"]:
            steps.append((start - rules.offset(r["amount"], r["unit"]), "Final reminder" if r["final"] else "Reminder",
                          r["id"] in sent))
    lo, hi = rules.window(start, ev["autostart_window"])
    steps.sort(key=lambda s: s[0])
    items = "".join(f'<li class="{"done" if done else ""}"><b>{e(pacific(at, "%b %-d, %-I:%M %p"))}</b> {e(label)}</li>'
                    for at, label, done in steps)
    items += (f'<li class="hot"><b>{e(pacific(lo, "%-I:%M %p"))} to {e(pacific(hi, "%-I:%M %p"))}</b> '
              f'{"Auto start window" if ev["autostart_enabled"] else "Start window"}</li>')
    return (f'<div class="panel thisdate"><div class="calbar" style="margin:0 0 4px"><h2 style="margin:0">'
            f'This date: {e(pacific(start, "%A, %b %-d · %-I:%M %p"))}</h2><div class="row" style="margin:0">'
            f'{"".join(buttons)}</div></div>{stats}'
            f'<h3 class="mini">Signed up</h3><div class="chipsrow">{chips or "<span class=muted>Nobody yet.</span>"}</div>'
            f'<h3 class="mini">Timeline (Pacific)</h3><ol class="tline">{items}</ol></div>')


async def history(app, server, ev) -> str:
    db = app.bot.db
    rows = []
    for row in await db.event_dates_for(ev["id"], 12):
        if row["status"] in ("scheduled", "live"):
            continue
        rows.append(f'<tr><td>{e(pacific(rules.date_start(row)))}</td>'
                    f'<td>{e(rules.STATUSES.get(row["status"], row["status"]))}</td>'
                    f'<td class="n">{len(await db.signups(row["id"]))}</td><td>{e(row["winner_game"] or "—")}</td>'
                    f'<td>{e(row["note"] or "")}</td></tr>')
    if not rows:
        return ""
    return ('<h2>Past dates</h2><table><thead><tr><th>Date (Pacific)</th><th>Status</th><th class="n">Signups</th>'
            f'<th>Game</th><th>Note</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')


# ---- Settings -------------------------------------------------------------------------------------------------------
async def settings_page(app, server, csrf, request) -> str:
    from .web import select, text_channels
    db = app.bot.db
    s = await db.get_settings(server.id)
    left = (field("Default planning channel", "", select("event_planning_channel_id", text_channels(server),
                                                         s["event_planning_channel_id"], blank="none"))
            + field("Default voice channel", "", select("event_voice_channel_id", voice_channels(server),
                                                        s["event_voice_channel_id"], blank="none"))
            + field("Default ping role", "Signup and suggestions posts.",
                    select("event_ping_role_id", ping_roles(server), s["event_ping_role_id"], blank="none"))
            + field("Default repeat", "", select("event_repeat", list(rules.REPEATS.items()), s["event_repeat"]))
            + field("Default start and length", "Pacific time.",
                    f'<div class="row" style="margin:0"><input type="time" name="event_start_time" '
                    f'value="{e(s["event_start_time"])}">'
                    + num("event_length_hours", f'{s["event_length_minutes"] / 60:g}', "hours", 0, 24, 80)
                    .replace('type="number"', 'type="number" step="0.25"') + "</div>")
            + field("Default signup start time", "0 = as soon as the date is set up.",
                    unit_pick("event_signup_amount", s["event_signup_amount"], "event_signup_unit",
                              s["event_signup_unit"], "before the start"))
            + '<div class="field full"><div><strong>Default Times</strong></div><div class="stackn">'
            + num("event_reminder_hours", s["event_reminder_hours"], "hours before: event reminder", 1, 336)
            + num("event_final_minutes", s["event_final_minutes"], "minutes before: final reminder", 1, 1440)
            + unit_pick("event_suggest_hours", s["event_suggest_hours"], "event_suggest_unit", s["event_suggest_unit"],
                        "before: suggestions close", rules.UNITS, 1)
            + unit_pick("event_poll_hours", s["event_poll_hours"], "event_poll_unit", s["event_poll_unit"],
                        "before: poll ends", rules.UNITS) + "</div></div>"
            + field("Delay buttons", "On the final reminder.",
                    num("event_delay_short", s["event_delay_short"], "and", 1, 120, 70)
                    + num("event_delay_long", s["event_delay_long"], "minutes", 1, 240, 70)))
    toggles = "".join(tog(k, s[k], label) for k, label in (
        ("event_on_signup", "Signup post"),
        ("event_on_reminder", f"Event reminder, {s['event_reminder_hours']} hours before"),
        ("event_on_final", f"Final reminder, {s['event_final_minutes']} minutes before"),
        ("event_on_poll", "Game poll and suggestions"), ("event_on_autostart", "Auto start"),
        ("event_on_cancel", "Cancel if nobody shows"), ("event_on_reward", "Attendance reward")))
    right = (f'<div class="field full"><div><strong>New Event Defaults</strong></div><div class="tlist">{toggles}</div></div>'
             + field("Auto start window", "Minutes either side of the start time.",
                     num("event_window_minutes", s["event_window_minutes"], "minutes", 1, 180))
             + field("Who can delay", "", select("event_delay_who", [("signed", "Anyone signed up, and admins"),
                                                                     ("admins", "Admins only")], s["event_delay_who"]))
             + field("Remember a game after", "Remembered games fill up to half of each poll. See Events > Games.",
                     num("event_remember_plays", s["event_remember_plays"], "poll wins", 1, 100, 80))
             + field("Poll answers", "Discord allows up to 10.",
                     num("event_poll_answers", s["event_poll_answers"], "answers", 2, 10, 80))
             + field("Default poll choice", "For new events; each event can change it under Options, Game poll. "
                     "Multiple choice lets members pick as many games as they like.",
                     select("event_poll_multi", [(0, "Single choice"), (1, "Multiple choice")], s["event_poll_multi"])))
    return ('<div class="evset"><h2 style="margin-top:0">Event defaults'
            + qtip("Used for new events. Each event can change these on its own page.") + "</h2>"
            f'<form class="settings two" method="post" action="/s/{server.id}/events/settings">'
            f'<input type="hidden" name="csrf" value="{csrf}"><div class="col">{left}</div><div class="col">{right}</div>'
            '<button>Save settings</button></form></div>')


# ---- Games ----------------------------------------------------------------------------------------------------------
def game_row(server, g, csrf: str, extra: str, known_tags: list[str]) -> str:
    form = (f'<form class="gameform" method="post" action="/s/{server.id}/events/game">'
            f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="game" value="{e(g["game_key"])}">'
            f'<input class="text" name="name" value="{e(g["name"])}" aria-label="New name or game to merge into">'
            '<button class="plain sm" name="action" value="rename">Rename or merge</button>'
            '<button class="warn sm" name="action" value="forget">Forget</button></form>')
    tags = (f'<form class="tagform" method="post" action="/s/{server.id}/events/game">'
            f'<input type="hidden" name="csrf" value="{csrf}"><input type="hidden" name="game" value="{e(g["game_key"])}">'
            + tag_box(g["tags"], known_tags, f'Tags for {g["name"]}')
            + '<button class="plain sm" name="action" value="tags">Save tags</button></form>')
    return (f'<tr><td><b>{e(g["name"])}</b></td><td class="n">{g["plays"]}</td>'
            f'<td class="nw">{e(g["last_played"] or "—")}</td><td class="nw">{extra}</td><td>{tags}</td><td>{form}</td></tr>')


async def games_page(app, server, csrf, request) -> str:
    """Events > Games: the remembered games, which polls draw on, and the ones on their way."""
    db = app.bot.db
    s = await db.get_settings(server.id)
    need = s["event_remember_plays"]
    games = list(await db.event_games(server.id))
    known_tags = rules.tags_in_use([*games, *await db.list_events(server.id)])
    remembered = [g for g in games if g["plays"] >= need]
    remembered.sort(key=lambda g: (g["last_played"] or "", g["plays"], g["name"].casefold()), reverse=True)
    others = [g for g in games if g["plays"] < need]
    rows = []
    for i, g in enumerate(remembered):
        tag = ('<span class="tag">Recent winner: always on</span>' if i < rules.RECENT_WINNERS
               else '<span class="tag off">Random pick</span>')
        rows.append(game_row(server, g, csrf, tag, known_tags))
    body = "".join(rows) or (f'<tr><td colspan="6" class="muted">No remembered games yet. A game is remembered once it '
                             f'wins {need} poll{"s" if need != 1 else ""}.</td></tr>')
    head = ('<table><thead><tr><th>Game</th><th class="n">Wins</th><th>Last won</th><th>On the poll</th><th>Tags</th><th></th></tr>'
            '</thead><tbody>')
    out = ('<h2 style="margin-top:0">Remembered games'
           + qtip(f"Games that won {need} or more polls (change it in Events > Settings). An event with Use remembered "
                  "games on fills up to half its poll with them: the 2 that won most recently, then random ones from "
                  "the rest. An event with tags only draws on games that share one of them. Typing another game's "
                  "name merges the two.") + "</h2>" + head + body + "</tbody></table>")
    if others:
        rows = []
        for g in others:
            left = need - g["plays"]
            rows.append(game_row(server, g, csrf, f'<span class="tag off">{left} more win{"s" if left != 1 else ""}</span>',
                                 known_tags))
        out += ('<h2>Not remembered yet' + qtip("Poll winners that haven't won often enough to be remembered.") + "</h2>"
                + head.replace("On the poll", "Remembered after") + "".join(rows) + "</tbody></table>")
    return out


# ---- saving -----------------------------------------------------------------------------------------------------------
def read_event_form(server, form) -> tuple[dict, list[tuple[int, int, int, str]]]:
    hours = str(form.get("length_hours", "3")).strip() or "3"
    try:
        length = round(float(hours) * 60)
    except ValueError:
        length = 0
    role = as_id(form, "ping_role_id")
    fields = {
        "name": str(form.get("name", "")).strip()[:rules.NAME_MAX],
        "description": str(form.get("description", "")).strip()[:rules.DESCRIPTION_MAX],
        "planning_channel_id": as_id(form, "planning_channel_id"),
        "voice_channel_id": as_id(form, "voice_channel_id"),
        "first_date": str(form.get("first_date", "")).strip(),
        "start_time": str(form.get("start_time", "")).strip(),
        "length_minutes": length,
        "repeat": str(form.get("repeat", "weekly")),
        "ping_role_id": role,
        "signup_enabled": 1 if form.get("signup_enabled") else 0,
        "autostart_enabled": 1 if form.get("autostart_enabled") else 0,
        "autostart_window": as_int(form, "autostart_window", 1, 180, 30),
        "cancel_enabled": 1 if form.get("cancel_enabled") else 0,
        "poll_enabled": 1 if str(form.get("poll_enabled", "0")) == "1" else 0,
        "suggest_close_unit": unit_of(form, "suggest_close_unit"),
        "suggest_close_hours": as_int(form, "suggest_close_hours", 1, 1440, 24),
        "poll_end_unit": unit_of(form, "poll_end_unit"),
        "poll_end_hours": as_int(form, "poll_end_hours", 0, 1440, 1),
        "poll_answers": as_int(form, "poll_answers", 2, 10, 10),
        "poll_remembered": 1 if form.get("poll_remembered") else 0,
        "poll_multi": as_int(form, "poll_multi", 0, 1, 0),
        "tags": rules.join_tags(rules.parse_tags(str(form.get("tags", "")))),
        "reward_enabled": 1 if form.get("reward_enabled") else 0,
        "reward_energy": as_int(form, "reward_energy", 0, 1000, 10),
        "reward_shards": as_int(form, "reward_shards", 0, 1000, 0),
        "reward_minutes": as_int(form, "reward_minutes", 1, 1440, 60),
        "paused": 1 if form.get("paused") else 0,
        "signup_open_amount": 0,
        "signup_open_unit": "days",
    }
    fields["signup_open_unit"], fields["signup_open_amount"] = signup_pick(form, "signup_open_unit", "signup_open_amount")
    reminders = []
    for uid in form.getall("rem", []):
        uid = str(uid)
        if not uid.replace("_", "").isalnum():
            continue
        unit = str(form.get(f"rem_unit_{uid}", "hours"))
        unit = unit if unit in rules.UNITS else "hours"
        amount = as_int(form, f"rem_amount_{uid}", 1, rules.REMINDER_MAX_MINUTES, 1)
        if unit == "hours":
            amount = min(amount, rules.REMINDER_MAX_MINUTES // 60)
        reminders.append((1 if form.get(f"rem_on_{uid}") else 0, 1 if form.get(f"rem_final_{uid}") else 0, amount, unit))
    return fields, reminders[:20]


def unit_of(form, key: str) -> str:
    unit = str(form.get(key, "hours"))
    return unit if unit in rules.UNITS else "hours"


def signup_pick(form, unit_key: str, amount_key: str) -> tuple[str, int]:
    unit = str(form.get(unit_key, "days"))
    unit = unit if unit in rules.SIGNUP_UNITS else "days"
    top = rules.SIGNUP_MAX_DAYS * (1 if unit == "days" else 24)
    return unit, as_int(form, amount_key, 0, top, 0)


def event_problems(server, fields) -> list[str]:
    out = rules.check_event(fields)
    try:
        day = date.fromisoformat(fields["first_date"])
    except ValueError:
        out.append("Pick the date.")
        day = None
    try:
        rules.parse_hhmm(fields["start_time"])
    except ValueError:
        out.append("Pick the start time.")
        day = None
    if fields["planning_channel_id"] and server.get_channel(fields["planning_channel_id"]) is None:
        out.append("That planning channel is gone.")
    if fields["voice_channel_id"] and server.get_channel(fields["voice_channel_id"]) is None:
        out.append("That voice channel is gone.")
    if day is not None and fields["repeat"] == "once" and \
            rules.start_on(day, fields["start_time"]) <= datetime.now(timezone.utc):
        out.append("That date and time has passed. Pick a time in the future.")
    return out


async def save_event(app, request) -> web.StreamResponse:
    server, member, form = await app._post(request)
    db = app.bot.db
    which = str(form.get("event", "new"))
    fields, reminders = read_event_form(server, form)
    back = f"events?event={which}"
    problems = event_problems(server, fields)
    if problems:
        raise app._back(server, back, "Not saved: " + " ".join(problems), bad=True)
    cog = app.bot.get_cog("Events")
    if which == "new":
        texts = {}
        for kind in posttext.EVENT_KINDS:
            text = str(form.get(f"post_{kind}", "")).replace("\r\n", "\n")
            if not text.strip() or text.strip() == posttext.DEFAULTS[kind].strip():
                continue
            bad = posttext.problems(kind, text)
            if bad:
                raise app._back(server, back, f"Not saved: {posttext.EVENT_KIND_NAMES[kind]}: " + " ".join(bad),
                                bad=True)
            texts[kind] = text.strip("\n")
        event_id = await db.create_event(server.id, member.id, **fields)
        await db.set_event_reminders(event_id, reminders)
        for kind, text in texts.items():
            await db.set_event_post_text(event_id, kind, text)
        await app.log(server, member, "Event created", fields["name"])
        if cog is not None and not fields["paused"]:
            await cog.admin_action(server, event_id, "setup", member)
        raise app._back(server, f"events?event={event_id}", f"Created {fields['name']}. MCP set up its first date.")
    if not which.isdigit():
        raise web.HTTPNotFound()
    ev = await db.get_event(int(which))
    if ev is None or ev["server_id"] != server.id:
        raise web.HTTPNotFound()
    await db.update_event(ev["id"], **fields)
    await db.set_event_reminders(ev["id"], reminders)
    await app.log(server, member, "Event changed", fields["name"])
    if cog is not None:
        await cog.event_changed(server, ev["id"])
    raise app._back(server, back, f"Saved {fields['name']}.")


async def event_action(app, request) -> web.StreamResponse:
    server, member, form = await app._post(request)
    which = str(form.get("event", ""))
    ev = await app.bot.db.get_event(int(which)) if which.isdigit() else None
    if ev is None or ev["server_id"] != server.id:
        raise web.HTTPNotFound()
    action = str(form.get("action", ""))
    cog = app.bot.get_cog("Events")
    if cog is None:
        raise app._back(server, f"events?event={ev['id']}", "The events module isn't loaded.", bad=True)
    result = await cog.admin_action(server, ev["id"], action, member)
    await app.log(server, member, f"Event date: {action}", ev["name"], result)
    raise app._back(server, f"events?event={ev['id']}", result)


async def delete_event(app, request) -> web.StreamResponse:
    server, member, form = await app._post(request)
    which = str(form.get("event", ""))
    ev = await app.bot.db.get_event(int(which)) if which.isdigit() else None
    if ev is None or ev["server_id"] != server.id:
        raise web.HTTPNotFound()
    cog = app.bot.get_cog("Events")
    if cog is not None:
        await cog.delete_event(server, ev["id"])
    else:
        await app.bot.db.delete_event(ev["id"])
    await app.log(server, member, "Event deleted", ev["name"])
    raise app._back(server, "events", f"Deleted {ev['name']}.")


SETTING_INTS = {"event_reminder_hours": (1, 336), "event_final_minutes": (1, 1440), "event_suggest_hours": (1, 1440),
                "event_poll_hours": (0, 1440), "event_delay_short": (1, 120), "event_delay_long": (1, 240),
                "event_window_minutes": (1, 180), "event_remember_plays": (1, 100), "event_poll_answers": (2, 10),
                "event_poll_multi": (0, 1)}
SETTING_FLAGS = ("event_on_signup", "event_on_reminder", "event_on_final", "event_on_poll", "event_on_autostart",
                 "event_on_cancel", "event_on_reward")


async def save_settings(app, request) -> web.StreamResponse:
    server, member, form = await app._post(request)
    db = app.bot.db
    old = await db.get_settings(server.id)
    new: dict[str, Any] = {}
    for key in ("event_planning_channel_id", "event_voice_channel_id", "event_ping_role_id"):
        new[key] = as_id(form, key)
    repeat = str(form.get("event_repeat", "weekly"))
    new["event_repeat"] = repeat if repeat in rules.REPEATS else "weekly"
    try:
        new["event_start_time"] = rules.parse_hhmm(str(form.get("event_start_time", ""))).strftime("%H:%M")
    except ValueError:
        raise app._back(server, "events_settings", "Not saved: pick a default start time.", bad=True)
    try:
        new["event_length_minutes"] = max(15, min(1440, round(float(str(form.get("event_length_hours", "3"))) * 60)))
    except ValueError:
        new["event_length_minutes"] = old["event_length_minutes"]
    for key, (lo, hi) in SETTING_INTS.items():
        new[key] = as_int(form, key, lo, hi, old[key])
    for key in SETTING_FLAGS:
        new[key] = 1 if form.get(key) else 0
    new["event_suggest_unit"] = unit_of(form, "event_suggest_unit")
    new["event_poll_unit"] = unit_of(form, "event_poll_unit")
    new["event_signup_unit"], new["event_signup_amount"] = signup_pick(form, "event_signup_unit", "event_signup_amount")
    who = str(form.get("event_delay_who", "signed"))
    new["event_delay_who"] = who if who in ("signed", "admins") else "signed"
    changed = [k for k, v in new.items() if old.get(k) != v]
    for key in changed:
        await db.set_setting(server.id, key, new[key])
    if changed:
        await app.log(server, member, "Event settings changed", details=", ".join(changed))
    raise app._back(server, "events_settings", "Saved." if changed else "Nothing changed.")


async def game_action(app, request) -> web.StreamResponse:
    server, member, form = await app._post(request)
    db = app.bot.db
    key = str(form.get("game", ""))
    game = await db.get_event_game(server.id, key)
    if game is None:
        raise app._back(server, "events_games", "That game is gone.", bad=True)
    if form.get("action") == "forget":
        await db.forget_event_game(server.id, key)
        await app.log(server, member, "Event game forgotten", game["name"])
        raise app._back(server, "events_games", f"Forgot {game['name']}.")
    if form.get("action") == "tags":
        tags = rules.join_tags(rules.parse_tags(str(form.get("tags", ""))))
        if tags == game["tags"]:
            raise app._back(server, "events_games", "Nothing changed.")
        await db.set_event_game_tags(server.id, key, tags)
        await app.log(server, member, "Event game tagged", game["name"], tags or "no tags")
        raise app._back(server, "events_games", f"Tagged {game['name']}: {tags}." if tags
                        else f"Removed the tags from {game['name']}.")
    name = rules.clean_game(str(form.get("name", "")))
    if not rules.game_key(name):
        raise app._back(server, "events_games", "Type a name.", bad=True)
    new_key = rules.game_key(name)
    other = await db.get_event_game(server.id, new_key)
    if other is not None and new_key != key:
        name = other["name"] if name.casefold() == other["name"].casefold() else name
    await db.rename_event_game(server.id, key, new_key, name)
    merged = other is not None and new_key != key
    await app.log(server, member, "Event game merged" if merged else "Event game renamed", game["name"], name)
    raise app._back(server, "events_games", f"Merged {game['name']} into {name}." if merged
                    else f"Renamed {game['name']} to {name}.")


async def _posttext_form(app, request):
    server, member, form = await app._post(request)
    which = str(form.get("event", ""))
    ev = await app.bot.db.get_event(int(which)) if which.isdigit() else None
    if which == "new" and request.path.endswith("/preview"):        # a new event's box: preview only
        ev = defaults_from(await app.bot.db.get_settings(server.id), server.id)
        ev["name"] = "New event"
    kind = str(form.get("kind", ""))
    if ev is None or ev["server_id"] != server.id or kind not in posttext.EVENT_KINDS:
        raise web.HTTPNotFound()
    text = str(form.get("text", "")).replace("\r\n", "\n")
    return server, member, form, ev, kind, text


async def save_posttext(app, request) -> web.StreamResponse:
    server, member, form, ev, kind, text = await _posttext_form(app, request)
    db = app.bot.db
    back = f"events?event={ev['id']}"
    name = posttext.EVENT_KIND_NAMES[kind]
    current = (await db.event_post_texts(ev["id"])).get(kind)
    if form.get("action") == "reset":
        if current is not None:
            await db.set_event_post_text(ev["id"], kind, None)
            await app.log(server, member, f"Event post text reset: {name}", ev["name"])
        raise app._back(server, back, f"{name} is back to the built-in text.")
    problems = posttext.problems(kind, text)
    if problems:
        raise app._back(server, back, "Not saved: " + " ".join(problems), bad=True)
    value = None if text.strip() == posttext.DEFAULTS[kind].strip() else text.strip("\n")
    if value == current:
        raise app._back(server, back, "Nothing changed.")
    await db.set_event_post_text(ev["id"], kind, value)
    await app.log(server, member, f"Event post text changed: {name}", ev["name"])
    raise app._back(server, back, f"Saved the {name.lower()} text. New posts use it.")


async def preview_posttext(app, request) -> web.StreamResponse:
    server, member, form, ev, kind, text = await _posttext_form(app, request)
    db = app.bot.db
    settings = await db.get_settings(server.id)
    texts = dict(await db.event_post_texts(ev["id"])) if ev["id"] else {}
    texts[kind] = text if text.strip() else None
    row = await db.open_event_date(ev["id"]) if ev["id"] else None
    signups = await db.signups(row["id"]) if row else []
    suggestions = await db.suggestions(row["id"]) if row else []
    remembered = rules.games_for_event(await db.event_games(server.id), ev["tags"], settings["event_remember_plays"])
    drawn = kind_html(server, dict(ev), sample_date(dict(ev), row), kind, texts, settings, signups, suggestions,
                      remembered)
    return web.json_response({"html": drawn, "problems": posttext.problems(kind, text)},
                             headers={"Cache-Control": "no-store"})
