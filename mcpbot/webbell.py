"""The bell in the admin page's header: rewards and name changes still waiting for an admin.

Custom rewards, and renames and mutes MCP can't make itself, are approved with the Complete and Cancel buttons on their
request post in Discord. The bell counts the open ones, lists what each is, who asked and when, and links to the
post. The page asks for the list again every minute, and a request this browser hasn't shown yet pops up as a
notice in the corner once; after that only the count stays on the bell (steady, no flashing).
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Optional

from aiohttp import web

from . import grid

e = html.escape
POLL_SECONDS = 60
SHOWN = 20          # the dropdown lists this many; the count covers all of them
NAME_KINDS = {"rename": ("✏️", "Rename"), "undo": ("↩️", "Rename undo"), "restore": ("↩️", "Name restore")}
REWARD_EMOJI = "🎟️"
MUTE_EMOJI = {"mute": "🔇", "unmute": "🔊"}

ICON = ('<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" '
        'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3'
        's3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>')


def describe(row: dict) -> tuple[str, str, Optional[int]]:
    """(emoji, what, who asked) for one open request."""
    if row["source"] == "reward":
        return MUTE_EMOJI.get(row["kind"], REWARD_EMOJI), row["label"], row["buyer_id"]
    emoji, what = NAME_KINDS.get(row["kind"], ("✏️", "Name change"))
    return emoji, what, row["requester_id"] or row["target_id"]


def ago(text: str, now: datetime) -> str:
    try:
        then = datetime.fromisoformat(text)
    except ValueError:
        return ""
    mins = max(0, int((now - then).total_seconds() // 60))
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins} min ago"
    if mins < 48 * 60:
        return f"{mins // 60} h ago"
    return f"{mins // 1440} days ago"


def when(text: str) -> str:
    try:
        at = datetime.fromisoformat(text).astimezone(grid.ZONE)
    except ValueError:
        return e(text)
    return e(at.strftime("%b %-d, %-I:%M %p"))


def item_key(row: dict) -> str:
    return f"{row['source']}-{row['id']}"


def jump(server_id: int, row: dict) -> str:
    if row.get("channel_id") and row.get("message_id"):
        return f"https://discord.com/channels/{server_id}/{row['channel_id']}/{row['message_id']}"
    return ""


def panel_html(server, rows: list[dict], now: Optional[datetime] = None) -> str:
    """The dropdown's contents. Every name and label is escaped here."""
    now = now or datetime.now(timezone.utc)
    head = (f'<div class="bhead"><b>Waiting for an admin</b><span>{len(rows)}</span></div>' if rows else
            '<div class="bhead"><b>Waiting for an admin</b></div>')
    if not rows:
        body = '<p class="bnone">Nothing to approve. New requests show here.</p>'
    else:
        items = []
        for row in rows[:SHOWN]:
            emoji, what, who = describe(row)
            member = server.get_member(who) if who else None
            name = e(member.display_name) if member is not None else (f"left ({who})" if who else "MCP")
            link = jump(server.id, row)
            extra = f" · {row['cost']} Ciphers" if row.get("cost") else ""
            go = (f'<a class="bgo" href="{e(link)}" target="_blank" rel="noopener">Approve in Discord</a>' if link else
                  '<span class="bgo muted">No post found</span>')
            items.append(f'<li><span class="bemo" aria-hidden="true">{emoji}</span><div><b>{e(what)}</b>'
                         f'<span class="bwho">{name}{e(extra)}</span>'
                         f'<span class="bwhen" title="{when(row["created_at"])} Pacific">{e(ago(row["created_at"], now))}'
                         f'</span>{go}</div></li>')
        more = (f'<p class="bmore muted">and {len(rows) - SHOWN} more</p>' if len(rows) > SHOWN else "")
        body = f'<ul>{"".join(items)}</ul>{more}'
    foot = (f'<div class="bfoot"><a href="/s/{server.id}/rewards?view=custom&amp;item=requests">All reward requests'
            f'</a><a href="/s/{server.id}/rewards?view=shop">Approval channel</a></div>')
    return head + body + foot


def feed(server, rows: list[dict], now: Optional[datetime] = None) -> dict:
    """What the page script polls for: the count, the dropdown, and a short line per request for the pop-up."""
    items = []
    for row in rows:
        emoji, what, who = describe(row)
        member = server.get_member(who) if who else None
        by = f" from {member.display_name}" if member is not None else ""
        items.append({"key": item_key(row), "text": f"{emoji} {what}{by}"})
    return {"count": len(rows), "html": panel_html(server, rows, now), "items": items}


def bell_html(server, rows: list[dict], now: Optional[datetime] = None) -> str:
    count = len(rows)
    label = f"{count} request{'s' if count != 1 else ''} waiting for an admin" if count else "No requests waiting"
    return (f'<details class="bell" data-feed="/s/{server.id}/pending.json" data-server="{server.id}" '
            f'data-poll="{POLL_SECONDS}"><summary aria-label="{e(label)}" title="{e(label)}">{ICON}'
            f'<span class="bcount"{"" if count else " hidden"}>{count if count < 100 else "99+"}</span></summary>'
            f'<div class="bpanel" role="region" aria-label="Requests waiting">{panel_html(server, rows, now)}</div>'
            '</details>')


async def pending(app, request: web.Request) -> web.StreamResponse:
    session = app.session(request)
    if session is None:
        raise web.HTTPUnauthorized()
    server, _member = await app.require_server(request, session)
    rows = await app.bot.db.open_requests(server.id)
    return web.json_response(feed(server, rows), headers={"Cache-Control": "no-store"})


CSS = """
details.bell{position:relative;font-size:14px}
details.bell>summary{list-style:none;position:relative;display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;border-radius:50%;border:1px solid var(--edge);background:rgba(255,255,255,.03);color:var(--sub);cursor:pointer}
details.bell>summary::-webkit-details-marker{display:none}
details.bell>summary:hover,details.bell[open]>summary{color:#fff;border-color:var(--sub);background:rgba(255,255,255,.06)}
details.bell .bcount{position:absolute;top:-4px;right:-6px;min-width:20px;height:20px;padding:0 6px;border-radius:10px;background:var(--metal);color:var(--btnink);font:700 12px/20px var(--bfont);text-align:center;box-shadow:0 0 0 2px var(--panel),0 0 10px var(--glow)}
details.bell .bcount[hidden]{display:none}
details.bell .bpanel{position:absolute;right:0;top:calc(100% + 10px);width:min(380px,92vw);max-height:70vh;overflow:auto;padding:14px;border-radius:12px;background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);box-shadow:0 18px 40px rgba(0,0,0,.55);color:var(--ink);z-index:30;text-align:left}
.bell .bhead{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:0 2px 10px;border-bottom:1px solid var(--rule)}
.bell .bhead b{font:600 15px var(--hfont);color:#fff} .bell .bhead span{color:var(--muted);font-weight:600}
.bell ul{list-style:none;margin:0;padding:0}
.bell li{display:flex;gap:12px;padding:12px 2px;border-bottom:1px solid var(--rule)}
.bell .bemo{font-size:20px;line-height:1.2}
.bell li div{display:flex;flex-direction:column;min-width:0;gap:2px}
.bell li b{font-weight:600;color:var(--ink);overflow-wrap:anywhere}
.bell .bwho,.bell .bwhen{color:var(--sub);font-size:13px} .bell .bwhen{color:var(--muted)}
.bell .bgo{margin-top:4px;font-weight:600;font-size:13px}
.bell .bnone{margin:14px 2px;color:var(--muted)} .bell .bmore{margin:10px 2px 0;font-size:13px}
.bell .bfoot{display:flex;justify-content:space-between;gap:12px;padding:12px 2px 0;font-size:13px}
.btoast{position:fixed;right:clamp(12px,3vw,32px);bottom:clamp(12px,3vw,32px);z-index:40;width:min(360px,calc(100vw - 24px));padding:14px 16px;border-radius:12px;background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--edge);border-left:4px solid var(--accent);box-shadow:0 18px 40px rgba(0,0,0,.6);color:var(--ink);font-size:14px;transition:opacity .25s,transform .25s}
.btoast.out{opacity:0;transform:translateY(10px)}
.btoast b{display:block;font:600 15px var(--hfont);color:#fff;margin-bottom:4px} .btoast p{margin:2px 0;color:var(--sub)}
.btoast .brow{display:flex;gap:14px;margin-top:10px;font-weight:600}
.btoast button{all:unset;cursor:pointer;color:var(--link)} .btoast button:hover{color:#fff}
@media (max-width:760px){details.bell .bpanel{position:fixed;left:12px;right:12px;top:68px;width:auto}}
"""

JS = r"""
(function(){
var bell=document.querySelector('details.bell'); if(!bell)return;
var key='mcp-seen-'+bell.dataset.server, count=bell.querySelector('.bcount'), panel=bell.querySelector('.bpanel'), toastEl=null;
function seen(){try{return JSON.parse(localStorage.getItem(key)||'[]');}catch(e){return [];}}
function remember(keys){try{localStorage.setItem(key,JSON.stringify(keys));}catch(e){}}
function hide(){if(!toastEl)return;var t=toastEl;toastEl=null;t.classList.add('out');setTimeout(function(){t.remove();},300);}
function toast(items){
  hide(); var t=document.createElement('div'); t.className='btoast'; t.setAttribute('role','status');
  var h=document.createElement('b'); h.textContent=items.length===1?'A reward needs an admin':items.length+' rewards need an admin'; t.appendChild(h);
  items.slice(0,3).forEach(function(i){var p=document.createElement('p');p.textContent=i.text;t.appendChild(p);});
  var row=document.createElement('div'); row.className='brow';
  var show=document.createElement('button'); show.type='button'; show.textContent='Show';
  show.addEventListener('click',function(){bell.open=true;hide();});
  var close=document.createElement('button'); close.type='button'; close.textContent='Dismiss'; close.addEventListener('click',hide);
  row.appendChild(show); row.appendChild(close); t.appendChild(row); document.body.appendChild(t); toastEl=t;
  setTimeout(function(){if(toastEl===t)hide();},15000);
}
function apply(j){
  count.hidden=!j.count; count.textContent=j.count>99?'99+':String(j.count);
  var label=j.count?j.count+' request'+(j.count===1?'':'s')+' waiting for an admin':'No requests waiting';
  var face=bell.querySelector('summary'); face.setAttribute('aria-label',label); face.title=label;
  panel.innerHTML=j.html;
  var old=seen(), fresh=j.items.filter(function(i){return old.indexOf(i.key)<0;});
  if(fresh.length&&!bell.open)toast(fresh);
  remember(j.items.map(function(i){return i.key;}));
}
function poll(){
  fetch(bell.dataset.feed,{credentials:'same-origin',cache:'no-store'})
    .then(function(r){return r.ok?r.json():null;}).then(function(j){if(j)apply(j);}).catch(function(){});
}
bell.addEventListener('toggle',function(){if(bell.open)hide();});
document.addEventListener('click',function(ev){if(bell.open&&!bell.contains(ev.target))bell.open=false;});
document.addEventListener('keydown',function(ev){if(ev.key==='Escape'&&bell.open){bell.open=false;bell.querySelector('summary').focus();}});
poll(); setInterval(function(){if(!document.hidden)poll();},(+bell.dataset.poll||60)*1000);
document.addEventListener('visibilitychange',function(){if(!document.hidden)poll();});
})();
"""
