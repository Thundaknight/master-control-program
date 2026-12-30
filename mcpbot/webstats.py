"""The Stats tab of the admin page: messages, voice, media, emoji, channels and members, with charts.

The numbers come from `stats_hourly` and `stats_emoji` (see stats.py and cogs/stats.py) and, for voice sessions,
from `voice_sessions`. The Games view reads the games' own tables and the shard ledger (gamestats.py). Charts are drawn
in the browser from JSON in data attributes, by the small script below (plain SVG, no chart library). Tables use the page's own sortable, searchable table.
"""
from __future__ import annotations

import html
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

from . import gamestats as gs
from . import grid, stats

e = html.escape
VIEWS = {"overview": "stats", "messages": "stats_messages", "voice": "stats_voice", "media": "stats_media",
         "emoji": "stats_emoji", "channels": "stats_channels", "members": "stats_members", "games": "stats_games"}
BAR = "var(--bar)"
SERIES = ("var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)", "var(--s5)", "var(--s6)")
OTHER = "var(--other)"
MEDIA = (("images", "Images"), ("gifs", "GIFs"), ("videos", "Videos"), ("files", "Other files"))
MA_CHOICES = (0, 7, 14, 21)

CSS = """
:root{--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#9887ef;--other:#5A616C;--bar:#C9D0D9}
.stools{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;margin:0 0 26px}
.seg{display:inline-flex;gap:4px;padding:3px;background:var(--field);border:1px solid var(--line);border-radius:10px;max-width:100%;overflow-x:auto}
.seg a{flex:none;white-space:nowrap;display:flex;align-items:center;min-height:36px;padding:0 12px;border-radius:8px;font-size:14px;font-weight:600;color:var(--muted);text-decoration:none}
.seg a:hover{color:var(--ink)} .seg a.on{background:var(--metal);color:var(--btnink)}
.stools button{min-height:40px;font-size:14px}
.kpis{display:grid;grid-template-columns:repeat(var(--n,6),minmax(0,1fr));border-top:1px solid var(--line);border-bottom:1px solid var(--line);margin:22px 0 8px}
.kpis>div{padding:18px 16px 18px 0;min-width:0}
.kpis strong{display:block;font:600 34px/1.1 var(--hfont);background:var(--metal);-webkit-background-clip:text;background-clip:text;color:transparent;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kpis strong.plain{background:none;color:#fff;font-size:24px;line-height:1.5}
.kpis span{color:var(--sub);font-size:15px;display:block}
.kpis em{font-style:normal;font-size:13px;font-weight:600;color:var(--muted)}
.kpis em.up{color:#9FD8B5} .kpis em.down{color:var(--warnink)}
.card{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:10px;padding:18px 18px 12px;min-width:0;box-shadow:inset 0 1px 0 rgba(255,255,255,.06),0 12px 32px rgba(0,0,0,.35)}
.card>h3{font:600 17px var(--hfont);margin:0;color:#fff}
.card .hd{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:baseline;justify-content:space-between;margin:0 0 4px}
.card .hd h3{font:600 17px var(--hfont);margin:0;color:#fff;display:flex;align-items:center} .card .hd h3 .qtip{margin-left:10px}
.card .hd p{margin:0;font-size:14px;color:var(--muted)}
.card .hd a{font-size:13px;font-weight:600;color:var(--muted);text-decoration:none} .card .hd a:hover{color:#fff}
.card table{margin:8px 0 0;box-shadow:none}
.chart{width:100%;height:250px;display:block} .chart.short{height:190px}
.chart text{fill:var(--muted);font:12px var(--bfont)}
.chart .grid{stroke:var(--rule)} .chart .base{stroke:var(--edge)}
.chart .hit{fill:transparent} .chart .hit:hover{fill:rgba(255,255,255,.04)}
.cols2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,520px),1fr));gap:20px;margin:20px 0}
.cols4{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,250px),1fr));gap:20px;margin:20px 0}
.cols3{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:20px;margin:20px 0}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0 2px}
.chip{display:inline-flex;align-items:center;gap:8px;min-height:36px;padding:0 12px;border:1px solid var(--edge);border-radius:18px;color:var(--sub);font:600 13px var(--bfont);text-decoration:none}
.chip.on{border-color:var(--accent);color:#fff} .chip:hover{color:#fff}
.chip i{width:10px;height:10px;border-radius:50%;display:inline-block}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13px;color:var(--sub);margin:6px 0 4px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;vertical-align:-1px}
.av{display:inline-grid;place-items:center;width:30px;height:30px;border-radius:50%;background:var(--metal);color:#0B0C0E;font:700 12px var(--hfont);flex:none;object-fit:cover}
.who2{display:flex;align-items:center;gap:10px;color:var(--ink);text-decoration:none} a.who2:hover{color:#fff}
.who2 small{display:block;color:var(--muted);font-size:12px}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.bar1{display:flex;align-items:center;gap:8px;justify-content:flex-end}
.bar1 span{display:block;height:6px;border-radius:3px;background:var(--bar);opacity:.8}
.tscroll{max-height:460px;overflow:auto;border-radius:10px} .tscroll thead th{position:sticky;top:0;background:#1A1D21;z-index:1}
.tw{overflow-x:auto}
.donut{display:grid;grid-template-columns:minmax(0,220px) minmax(0,1fr);gap:20px;align-items:center}
.donut svg{width:100%;height:auto}
.donut ul{list-style:none;margin:0;padding:0;font-size:14px}
.donut li{display:flex;gap:10px;align-items:center;padding:5px 0;border-bottom:1px solid var(--rule)}
.donut li b{flex:1;font-weight:500;color:var(--ink);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap} .donut li span{color:var(--muted);font-variant-numeric:tabular-nums}
.donut li i{width:10px;height:10px;border-radius:3px;flex:none}
.heat{display:grid;grid-template-columns:44px repeat(24,minmax(0,1fr));gap:3px;margin:12px 0 4px;font-size:12px;color:var(--muted)}
.heat div{aspect-ratio:1.6/1;border-radius:3px;min-height:10px}
.heat .lab{display:flex;align-items:center} .heat .hr{text-align:center}
.scale{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted);justify-content:flex-end}
.scale span{width:120px;height:8px;border-radius:4px;background:linear-gradient(90deg,#1B1E23,#F3F5F8)}
#stip{position:fixed;z-index:50;pointer-events:none;background:#F3F5F8;color:#0B0C0E;border-radius:8px;padding:8px 10px;font-size:13px;line-height:1.4;box-shadow:0 8px 24px rgba(0,0,0,.5);display:none;max-width:260px}
#stip b{display:block;font-weight:700} #stip i{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:6px}
.mini{display:inline-flex;gap:2px;align-items:flex-end;height:22px;width:90px;vertical-align:middle}
.mini span{flex:1;background:var(--bar);opacity:.75;border-radius:1px;min-height:1px}
.cem{width:28px;height:28px;object-fit:contain;flex:none;vertical-align:middle} .uem{font-size:24px;line-height:1;width:28px;text-align:center;flex:none}
.kpis .uem{font-size:34px;width:auto} .kpis .cem{width:40px;height:40px}
.phead{display:flex;flex-wrap:wrap;gap:16px;align-items:center;justify-content:space-between}
.phead .av{width:56px;height:56px;font-size:20px} .phead h2{margin:0}
#guesses{margin:20px 0;scroll-margin-top:84px} @media (min-width:701px){#guesses td.opt{white-space:nowrap}} #guesses td{vertical-align:top} #guesses td small{display:block;color:var(--muted);font-size:13px}
.glist{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:6px}
.glist li{display:inline-flex;gap:7px;align-items:baseline;padding:3px 9px;border:1px solid var(--line);border-radius:7px;background:var(--field);overflow-wrap:anywhere}
.glist li i{font-style:normal;font-size:12px;color:var(--muted)} .glist li.ok{border-color:#9FD8B5;color:#9FD8B5}
.glist.qs{display:grid;gap:8px} .glist.qs li{border:0;background:none;padding:0;color:inherit} .glist.qs .ok b{color:#9FD8B5}
.empty{padding:28px 0;color:var(--sub)}
@media (max-width:1100px){.kpis{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media (max-width:700px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))} .kpis strong{font-size:26px}
.donut{grid-template-columns:1fr} .donut svg{max-width:200px;margin:0 auto}
.heat{grid-template-columns:30px repeat(24,minmax(0,1fr));gap:2px} .heat .hr.odd{visibility:hidden}
.chart{height:210px} .stools{flex-direction:column;align-items:stretch}
.card{padding:14px 12px 10px} .tscroll{max-height:none} .opt{display:none}
.card th,.card td{padding:10px 8px} .card th{font-size:11px} .who2 .av{width:26px;height:26px;font-size:10px} .bar1 span{display:none}}
"""

JS = r"""
{
const tip=document.getElementById('stip');
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const n1=x=>x>=100?Math.round(x).toLocaleString():(Math.round(x*10)/10).toLocaleString();
const show=(ev,h)=>{tip.innerHTML=h;tip.style.display='block';const r=tip.getBoundingClientRect();let x=ev.clientX+14,y=ev.clientY-r.height-10;if(x+r.width>innerWidth-8)x=ev.clientX-r.width-14;if(y<8)y=ev.clientY+16;tip.style.left=x+'px';tip.style.top=y+'px'};
const hide=()=>{tip.style.display='none'};
const nice=v=>{if(v<=0)return 1;const p=10**Math.floor(Math.log10(v)),s=v/p;return (s<=1?1:s<=2?2:s<=2.5?2.5:s<=5?5:10)*p};
const draws=[];
document.querySelectorAll('svg[data-chart]').forEach(svg=>{
  const o=JSON.parse(svg.dataset.chart), labels=o.labels, series=o.series;
  const draw=()=>{
    const W=svg.clientWidth,H=svg.clientHeight;if(!W)return;
    const ax=o.k?(x=>x>=1000?(Math.round(x/100)/10).toLocaleString()+'K':n1(x)):n1;
    const L=40,R=8,T=12,B=26,pw=W-L-R,ph=H-T-B,n=labels.length;
    const tot=labels.map((_,i)=>series.reduce((s,z)=>s+(z.data[i]||0),0));
    const max=nice(Math.max(1,...tot,...(o.line?o.line.data.filter(v=>v!=null):[0]))*1.05);
    let g='';
    for(let k=0;k<=4;k++){const y=T+ph-ph*k/4;g+=`<line class="${k?'grid':'base'}" x1="${L}" x2="${W-R}" y1="${y}" y2="${y}"/><text x="${L-8}" y="${y+4}" text-anchor="end">${ax(max*k/4)}</text>`}
    const cw=pw/n,bw=Math.max(2,Math.min(cw*.62,46)),every=Math.ceil(n/Math.max(1,Math.floor(pw/(o.lw||58))));
    for(let i=0;i<n;i++){
      const x=L+cw*i+(cw-bw)/2;let y0=T+ph;
      series.forEach((s,si)=>{const v=s.data[i]||0,h=ph*v/max;if(h<=0)return;
        const top=series.slice(si+1).every(z=>!z.data[i]);const r=top?Math.min(4,bw/2,h):0;y0-=h;
        g+=top?`<path fill="${s.color}" d="M${x},${y0+h} V${y0+r} q0,-${r} ${r},-${r} H${x+bw-r} q${r},0 ${r},${r} V${y0+h} Z"/>`
              :`<rect fill="${s.color}" x="${x}" y="${y0}" width="${bw}" height="${Math.max(0,h-1.5)}"/>`});
      if(i%every===0)g+=`<text x="${L+cw*i+cw/2}" y="${H-8}" text-anchor="middle">${esc(labels[i])}</text>`;
    }
    if(o.line){const p=o.line.data.map((v,i)=>v==null?null:`${L+cw*i+cw/2},${T+ph-ph*v/max}`).filter(Boolean);
      g+=`<polyline fill="none" stroke="${o.line.color}" stroke-width="2" stroke-linejoin="round" points="${p.join(' ')}"/>`}
    if(o.avg){const y=T+ph-ph*o.avg/max;g+=`<line x1="${L}" x2="${W-R}" y1="${y}" y2="${y}" stroke="#d28e05" stroke-width="1.5" stroke-dasharray="5 4"/><rect x="${L+6}" y="${y-11}" width="100" height="20" rx="4" fill="#d28e05"/><text x="${L+56}" y="${y+3}" text-anchor="middle" style="fill:#0B0C0E;font-weight:700">Average ${n1(o.avg)}</text>`}
    for(let i=0;i<n;i++)g+=`<rect class="hit" data-i="${i}" x="${L+cw*i}" y="${T}" width="${cw}" height="${ph}"/>`;
    svg.setAttribute('viewBox',`0 0 ${W} ${H}`);svg.innerHTML=g;
  };
  svg.addEventListener('mousemove',ev=>{const i=ev.target.dataset&&ev.target.dataset.i;if(i==null)return hide();
    const rows=series.map(s=>`<i style="background:${s.color}"></i>${esc(s.name)}: <b style="display:inline">${n1(s.data[i]||0)}</b>`).join('<br>');
    const line=o.line&&o.line.data[i]!=null?`<br><i style="background:${o.line.color}"></i>${esc(o.line.name)}: ${n1(o.line.data[i])}`:'';
    show(ev,`<b>${esc((o.tips||labels)[i])}</b>${rows}${line}`)});
  svg.addEventListener('mouseleave',hide);draws.push(draw);
});
document.querySelectorAll('[data-donut]').forEach(el=>{
  const o=JSON.parse(el.dataset.donut),items=o.items,tot=items.reduce((s,x)=>s+x.v,0)||1;
  let a=-Math.PI/2,g='';const R=100,r=62,c=110;
  items.forEach((x,k)=>{const da=x.v/tot*Math.PI*2,gap=items.length>1?.012:0,a0=a+gap,a1=a+da-gap;
    const p=(rr,t)=>`${c+rr*Math.cos(t)},${c+rr*Math.sin(t)}`,big=a1-a0>Math.PI?1:0;
    if(items.length===1)g+=`<circle data-k="0" cx="${c}" cy="${c}" r="${(R+r)/2}" fill="none" stroke="${x.color}" stroke-width="${R-r}"/>`;
    else g+=`<path data-k="${k}" fill="${x.color}" d="M${p(R,a0)} A${R},${R} 0 ${big} 1 ${p(R,a1)} L${p(r,a1)} A${r},${r} 0 ${big} 0 ${p(r,a0)} Z"/>`;a+=da});
  g+=`<text x="110" y="106" text-anchor="middle" style="fill:#fff;font:600 26px Sora,sans-serif">${n1(tot)}</text><text x="110" y="128" text-anchor="middle" style="fill:#8C939E;font:13px Manrope,sans-serif">${esc(o.unit)}</text>`;
  el.innerHTML=`<svg viewBox="0 0 220 220" role="img" aria-label="Share">${g}</svg><ul>${items.map(x=>`<li><i style="background:${x.color}"></i><b>${esc(x.name)}</b><span>${n1(x.v)} · ${Math.round(x.v/tot*100)}%</span></li>`).join('')}</ul>`;
  const svg=el.querySelector('svg');svg.addEventListener('mousemove',ev=>{const k=ev.target.dataset.k;if(k==null)return hide();const x=items[k];show(ev,`<b>${esc(x.name)}</b>${n1(x.v)} ${esc(o.unit)}, ${Math.round(x.v/tot*100)}%`)});
  svg.addEventListener('mouseleave',hide);
});
document.querySelectorAll('[data-heat]').forEach(el=>{
  const o=JSON.parse(el.dataset.heat),cells=o.cells,days=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'],max=Math.max(1,...cells.flat());
  const col=v=>{const t=(v/max)**.7,a=[27,30,35],b=[243,245,248];return `rgb(${a.map((x,i)=>Math.round(x+(b[i]-x)*t)).join(',')})`};
  let h='<span></span>'+Array.from({length:24},(_,i)=>`<span class="hr${i%6?' odd':''}">${i%3?'':(i%12||12)+(i<12?'a':'p')}</span>`).join('');
  for(let d=0;d<7;d++)h+=`<span class="lab">${days[d]}</span>`+cells[d].map((v,i)=>`<div data-d="${d}" data-h="${i}" style="background:${col(v)}"></div>`).join('');
  el.innerHTML=h;
  el.addEventListener('mousemove',ev=>{const t=ev.target;if(t.dataset.h==null)return hide();const hh=+t.dataset.h;
    show(ev,`<b>${days[t.dataset.d]}, ${hh%12||12} ${hh<12?'AM':'PM'}</b>${n1(cells[t.dataset.d][hh])} ${esc(o.unit)}`)});
  el.addEventListener('mouseleave',hide);
});
const redraw=()=>draws.forEach(f=>f());
new ResizeObserver(redraw).observe(document.getElementById('stats'));redraw();
const exp=document.getElementById('export');
if(exp)exp.addEventListener('click',()=>{
  const q=v=>/[",\n]/.test(v)?'"'+v.replace(/"/g,'""')+'"':v,out=[];
  document.querySelectorAll('#stats table').forEach(t=>{
    const card=t.closest('.card'),title=card&&card.querySelector('h3')?card.querySelector('h3').textContent.trim():'';
    if(out.length)out.push('');if(title)out.push(q(title));
    t.querySelectorAll('tr').forEach(tr=>{if(tr.style.display==='none')return;
      out.push(Array.prototype.map.call(tr.cells,c=>q((c.dataset.sort!=null&&c.dataset.sort!==''&&!isNaN(+c.dataset.sort)?c.dataset.sort:c.textContent).trim())).join(','))});
  });
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([out.join('\n')],{type:'text/csv'}));
  a.download=exp.dataset.name+'.csv';document.body.appendChild(a);a.click();a.remove();
});
}
"""


def data_attr(obj: Any) -> str:
    return e(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), quote=True)


def n1(x: float) -> str:
    return f"{round(x):,}" if x >= 100 else f"{round(x, 1):,}".removesuffix(".0")


def chart(labels: list[str], series: list[dict], tips: Optional[list[str]] = None, short: bool = False,
          label: str = "Chart", **extra) -> str:
    obj = {"labels": labels, "series": series, **({"tips": tips} if tips else {}), **extra}
    return (f'<svg class="chart{" short" if short else ""}" role="img" aria-label="{e(label)}" '
            f'data-chart="{data_attr(obj)}"></svg>')


def donut(items: list[tuple[str, float]], unit: str) -> str:
    colored = [{"name": name, "v": round(v, 1), "color": OTHER if i == len(SERIES) else SERIES[i]}
               for i, (name, v) in enumerate(items)]
    return f'<div class="donut" data-donut="{data_attr({"items": colored, "unit": unit})}"></div>'


def card(title: str, body: str, sub: str = "", link: str = "") -> str:
    """A panel. `sub` (a short note on what it counts) shows as a ? tooltip beside the title."""
    from .web import qtip                               # web imports this module, so import here
    tip = qtip(html.unescape(re.sub(r"<[^>]+>", "", sub))) if sub else ""
    return f'<div class="card"><div class="hd"><h3>{title}{tip}</h3>{link}</div>{body}</div>'


def kpis(items: list[tuple]) -> str:
    """Tiles of (value html, label, extra html[, plain]). A plain tile shows its value in white, not metal
    (for emoji, names and times)."""
    tiles = []
    for v, label, extra, *plain in items:
        cls = ' class="plain"' if plain and plain[0] else ""
        tiles.append(f"<div><strong{cls}>{v}</strong><span>{e(label)}</span>{extra}</div>")
    return f'<div class="kpis" style="--n:{len(items)}">{"".join(tiles)}</div>'


def delta(now: float, before: float, days: int) -> str:
    if not days:
        return ""
    pct = stats.change(now, before)
    if pct is None:
        return "<em>nothing the period before</em>"
    up = pct >= 0
    return f'<em class="{"up" if up else "down"}">{"▲" if up else "▼"} {abs(pct)}% vs previous {days} days</em>'


def bar_cell(v: float, top: float, text: Optional[str] = None) -> str:
    width = max(2, v / top * 70) if top else 2
    return f'<span class="bar1">{text if text is not None else n1(v)}<span style="width:{width:.0f}px"></span></span>'


def hour_tips() -> list[str]:
    return [f"{h % 12 or 12}:00 {'AM' if h < 12 else 'PM'}" for h in range(24)]


class Page:
    """Everything one Stats view needs: the server, the range and a few lookups."""

    def __init__(self, bot, guild, view: str, request):
        self.bot, self.db, self.guild, self.view = bot, bot.db, guild, view
        self.query = request.query
        self.days = stats.parse_range(self.query.get("r"))
        self.today = grid.local_day()

    async def load(self) -> None:
        first = await self.db.stats_first_day(self.guild.id)
        self.first = date.fromisoformat(first) if first else None
        self.start, self.end = stats.window(self.today, self.days, self.first)
        self.pstart, self.pend = stats.previous_window(self.start, self.end)
        self.ranks = {r["user_id"]: r["current_rank"] for r in await self.db.list_members(self.guild.id)}
        self.span = (self.end - self.start).days + 1
        self.dates = stats.days_between(self.start, self.end)
        self.labels = [d.strftime("%b %-d") for d in self.dates]
        self.tips = [d.strftime("%A, %b %-d") for d in self.dates]
        self.voice_names: dict[int, str] = {}

    @property
    def a(self) -> str:
        return self.start.isoformat()

    @property
    def b(self) -> str:
        return self.end.isoformat()

    @property
    def range_text(self) -> str:
        return f"last {self.days} days" if self.days else "all time"

    def url(self, view: Optional[str] = None, **params) -> str:
        q = {"r": str(self.days)}
        q.update({k: str(v) for k, v in params.items() if v is not None})
        return f"/s/{self.guild.id}/{VIEWS[view or self.view]}?{urlencode(q)}"

    # ---- names -----------------------------------------------------------------------------
    def avatar(self, uid: int, size: int = 30) -> str:
        m = self.guild.get_member(uid)
        url = getattr(getattr(m, "display_avatar", None), "url", None) if m is not None else None
        if url:
            return f'<img class="av" src="{e(url)}" alt="" loading="lazy" width="{size}" height="{size}">'
        return f'<span class="av">{e(self.member_name(uid)[:2].upper())}</span>'

    def member_cell(self, uid: int, link: bool = True, rank: bool = True, href: str = "") -> tuple[str, str]:
        """(picture and name, name). Links to `href`, or to their profile on the Members view."""
        name = self.member_name(uid)
        pic = self.avatar(uid)
        sub = f"<small>Rank {self.ranks[uid]}</small>" if rank and uid in self.ranks else ""
        inner = f"{pic}<span>{e(name)}{sub}</span>"
        cell = (f'<a class="who2" href="{e(href or self.url("members", member=uid))}">{inner}</a>' if link
                else f'<span class="who2">{inner}</span>')
        return cell, name

    def member_name(self, uid: int) -> str:
        m = self.guild.get_member(uid)
        return m.display_name if m is not None else f"left ({uid})"

    def channel(self, cid: int) -> tuple[str, str]:
        """(icon + name, kind) for a channel, using the name a voice stay remembered for deleted channels."""
        c = self.guild.get_channel(cid)
        if c is not None:
            voice = "voice" in str(getattr(c, "type", ""))
            return (f"{'🔊 ' if voice else '#'}{c.name}", "Voice" if voice else "Text")
        if cid in self.voice_names:
            return (f"🔊 {self.voice_names[cid]}", "Voice")
        return (f"deleted channel ({cid})", "Gone")

    async def remember_voice_names(self) -> list:
        start_utc, end_utc = self.utc_bounds()
        stays = await self.db.voice_stays_between(self.guild.id, start_utc, end_utc)
        for s in stays:
            if s["channel_name"]:
                self.voice_names[s["channel_id"]] = s["channel_name"]
        return stays

    def utc_bounds(self) -> tuple[str, str]:
        lo = datetime.combine(self.start, datetime.min.time(), grid.ZONE).astimezone(timezone.utc)
        hi = datetime.combine(self.end + timedelta(days=1), datetime.min.time(), grid.ZONE).astimezone(timezone.utc)
        return lo.isoformat(timespec="seconds"), hi.isoformat(timespec="seconds")

    def emoji_cell(self, key: str, with_name: bool = True) -> tuple[str, str]:
        custom = stats.parse_custom(key)
        if custom is None:
            shown = key + "\uFE0F" if len(key) == 1 and ord(key) < 0x1F000 else key   # emoji look, not text
            name = stats.emoji_name(key)
            icon = f'<span class="uem" title="{e(name)}">{e(shown)}</span>'
            return (f'<span class="who2">{icon}<span>{e(name)}</span></span>' if with_name else icon), f"{key} {name}"
        name, eid, animated = custom
        live = next((x for x in getattr(self.guild, "emojis", ()) if x.id == eid), None)
        name = live.name if live is not None else name
        img = f'<img class="cem" src="{e(stats.emoji_url(eid, animated))}" alt=":{e(name)}:" title=":{e(name)}:" loading="lazy">'
        return (f'<span class="who2">{img}<span>:{e(name)}:</span></span>' if with_name else img), f":{name}:"

    # ---- shared pieces ---------------------------------------------------------------------
    def tools(self, extra: Optional[dict] = None) -> str:
        links = "".join(
            f'<a href="{e(self.url(**{**(extra or {}), "r": d}))}"'
            + (' class="on" aria-current="true"' if d == self.days else "") + f">{label}</a>"
            for d, label in stats.RANGES)
        name = f"stats-{self.view}-{self.start.isoformat()}-to-{self.end.isoformat()}"
        return (f'<div class="stools"><nav class="seg" aria-label="Date range">{links}</nav>'
                f'<button class="plain" type="button" id="export" data-name="{e(name)}">Export CSV</button></div>')

    def hourly(self, rows, key: str, scale: float = 1.0) -> list[float]:
        out = [0.0] * 24
        for r in rows:
            out[r["hour"]] += (r[key] or 0) * scale
        return [round(v, 1) for v in out]


# ---- the views ----------------------------------------------------------------------------------
async def overview(p: Page) -> str:
    db, gid = p.db, p.guild.id
    t = (await db.stats_by(gid, p.a, p.b))[0]
    prev = (await db.stats_by(gid, p.pstart.isoformat(), p.pend.isoformat()))[0]
    by_day = await db.stats_by(gid, p.a, p.b, "day")
    msgs = stats.series(by_day, p.start, p.end, "messages")
    voice = stats.series(by_day, p.start, p.end, "voice_minutes", 1 / 60)
    busiest = max(range(len(msgs)), key=lambda i: msgs[i]) if any(msgs) else None
    heat_rows = await db.stats_by(gid, p.a, p.b, "day, hour")
    heat = stats.heatmap([{"day": r["day"], "hour": r["hour"], "value": r["messages"] + r["voice_minutes"] / 10}
                          for r in heat_rows])
    vh, pvh = t["voice_minutes"] / 60, prev["voice_minutes"] / 60
    tiles = kpis([
        (n1(t["messages"]), "Messages", delta(t["messages"], prev["messages"], p.days)),
        (n1(vh), "Voice hours", delta(vh, pvh, p.days)),
        (n1(t["images"]), "Images", delta(t["images"], prev["images"], p.days)),
        (n1(t["gifs"]), "GIFs", delta(t["gifs"], prev["gifs"], p.days)),
        (n1(t["people"]), "Active members", delta(t["people"], prev["people"], p.days)),
        (n1(t["messages"] / p.span), "Messages a day", "<em>on average</em>"),
    ])
    members = await db.stats_by(gid, p.a, p.b, "user_id")
    await p.remember_voice_names()
    chans = await db.stats_by(gid, p.a, p.b, "channel_id")

    def top5(rows, key, scale, cell) -> str:
        ranked = sorted((r for r in rows if r[key]), key=lambda r: -r[key])[:5]
        if not ranked:
            return '<p class="muted">Nothing yet.</p>'
        mx = ranked[0][key] * scale
        body = "".join(f'<tr><td class="muted" style="width:28px">{i + 1}</td><td>{cell(r)}</td>'
                       f'<td class="n">{bar_cell(r[key] * scale, mx)}</td></tr>' for i, r in enumerate(ranked))
        return f'<table class="keep"><tbody>{body}</tbody></table>'

    busy = (f"Busiest day was {p.dates[busiest].strftime('%A, %b %-d')} with {n1(msgs[busiest])} messages. "
            if busiest is not None else "")
    return (f'{p.tools()}<h1>{n1(t["messages"])} messages and {n1(vh)} voice hours, {p.range_text}</h1>'
            f'<p class="sub" style="margin:0">{busy}Pacific time.</p>{tiles}'
            '<div class="cols2">'
            + card("Messages per day", chart(p.labels, [{"name": "Messages", "color": BAR, "data": msgs}], p.tips,
                                             label="Messages per day"),
                   "Every message in the channels the stats count", f'<a href="{e(p.url("messages"))}">Details →</a>')
            + card("Voice hours per day", chart(p.labels, [{"name": "Voice hours", "color": BAR, "data": voice}], p.tips,
                                                label="Voice hours per day"),
                   "Member hours across every voice channel", f'<a href="{e(p.url("voice"))}">Details →</a>')
            + "</div>"
            + card("When the Grid is busy", f'<div class="heat" data-heat="{data_attr({"cells": heat, "unit": "activity"})}"></div>'
                   '<div class="scale">quiet<span></span>busy</div>', "Messages plus voice minutes (÷10) by weekday and hour")
            + '<div class="cols3">'
            + card("Top chatters", top5(members, "messages", 1, lambda r: p.member_cell(r["user_id"], rank=False)[0]),
                   "Messages", f'<a href="{e(p.url("members"))}">All members →</a>')
            + card("Top in voice", top5(members, "voice_minutes", 1 / 60, lambda r: p.member_cell(r["user_id"], rank=False)[0]),
                   "Hours")
            + card("Top channels", top5(chans, "messages", 1, lambda r: e(p.channel(r["channel_id"])[0])),
                   "Messages", f'<a href="{e(p.url("channels"))}">All channels →</a>')
            + "</div>")


async def messages(p: Page, w) -> str:
    db, gid = p.db, p.guild.id
    t = (await db.stats_by(gid, p.a, p.b))[0]
    prev = (await db.stats_by(gid, p.pstart.isoformat(), p.pend.isoformat()))[0]
    try:
        ma = int(p.query.get("ma", "7"))
    except ValueError:
        ma = 7
    ma = ma if ma in MA_CHOICES else 7
    before_start = p.start - timedelta(days=ma)
    by_day = await db.stats_by(gid, before_start.isoformat(), p.b, "day")
    before = stats.series(by_day, before_start, p.start - timedelta(days=1), "messages") if ma else []
    msgs = stats.series(by_day, p.start, p.end, "messages")
    has_history = bool(p.first) and p.first <= p.start - timedelta(days=ma)
    line = stats.moving_average(msgs, ma, before if has_history else ()) if ma else None
    chips = "".join(
        f'<a class="chip{" on" if v == ma else ""}" href="{e(p.url(ma=v))}">'
        + (f'<i style="background:var(--s2)"></i>Moving average: {v} days' if v else "No average line") + "</a>"
        for v in MA_CHOICES)
    extra = {"avg": round(t["messages"] / p.span, 2)}
    if line and any(v is not None for v in line):
        extra["line"] = {"name": f"{ma} day average", "color": "var(--s2)", "data": line}
    members = [r for r in await db.stats_by(gid, p.a, p.b, "user_id") if r["messages"]]
    mx = max((r["messages"] for r in members), default=0)
    rows = [[p.member_cell(r["user_id"]), (bar_cell(r["messages"], mx), r["messages"]),
             (str(r["images"]), r["images"]), (str(r["gifs"]), r["gifs"])] for r in members]
    rows.sort(key=lambda row: -row[1][1])
    share = stats.top_share({r["user_id"]: r["messages"] for r in members})
    await p.remember_voice_names()
    chans = [r for r in await db.stats_by(gid, p.a, p.b, "channel_id") if r["messages"]]
    cm = max((r["messages"] for r in chans), default=0)
    crow = [[(e(p.channel(r["channel_id"])[0]), p.channel(r["channel_id"])[0]), (bar_cell(r["messages"], cm), r["messages"]),
             (str(r["people"]), r["people"])] for r in chans]
    crow.sort(key=lambda row: -row[1][1])
    hours = p.hourly(await db.stats_by(gid, p.a, p.b, "hour"), "messages")
    return (f'{p.tools({"ma": ma})}<h1>Messages</h1>'
            + kpis([(n1(t["messages"]), "Total messages", delta(t["messages"], prev["messages"], p.days)),
                    (n1(t["people"]), "Members who chatted", ""), (n1(t["channels"]), "Channels used", ""),
                    (n1(t["messages"] / p.span), "A day on average", "")])
            + card("Messages per day", f'<div class="chips">{chips}</div>'
                   + chart(p.labels, [{"name": "Messages", "color": BAR, "data": msgs}], p.tips, label="Messages per day", **extra))
            + '<div class="cols2">'
            + card("Top members", '<div class="tw tscroll">' + w.table(
                "smembers", [("Member", "text"), ("Messages", "num", "n"), ("Images", "num", "n opt"), ("GIFs", "num", "n")],
                rows, "No messages yet.", cls="keep", placeholder="Search members…") + "</div>", "Click a member for their profile")
            + card("Share of messages", donut([(p.member_name(k) if k else "Everyone else", v) for k, v in share], "messages")
                   if share else '<p class="muted">No messages yet.</p>', "Top six and everyone else")
            + '</div><div class="cols2">'
            + card("Top channels", '<div class="tw tscroll">' + w.table(
                "schannels", [("Channel", "text"), ("Messages", "num", "n"), ("Members", "num", "n")], crow,
                "No messages yet.", cls="keep", placeholder="Search channels…") + "</div>")
            + card("Messages by hour", chart([str(h % 12 or 12) for h in range(24)],
                                             [{"name": "Messages", "color": BAR, "data": hours}], hour_tips(),
                                             short=True, label="Messages by hour", lw=22), f"Pacific time, {p.range_text}")
            + "</div>")


async def voice(p: Page, w) -> str:
    db, gid = p.db, p.guild.id
    t = (await db.stats_by(gid, p.a, p.b))[0]
    prev = (await db.stats_by(gid, p.pstart.isoformat(), p.pend.isoformat()))[0]
    by_day = await db.stats_by(gid, p.a, p.b, "day")
    plain = [round(v - s, 2) for v, s in zip(stats.series(by_day, p.start, p.end, "voice_minutes", 1 / 60),
                                             stats.series(by_day, p.start, p.end, "stream_minutes", 1 / 60))]
    live = stats.series(by_day, p.start, p.end, "stream_minutes", 1 / 60)
    stays = await p.remember_voice_names()
    excluded = await db.channels_flagged(gid, "excluded_from_report")
    stays = [s for s in stays if s["channel_id"] not in excluded and (s["category_id"] or 0) not in excluded]

    def minutes(s) -> float:
        try:
            a = datetime.fromisoformat(s["started_at"])
            b = datetime.fromisoformat(s["ended_at"])
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, (b - a).total_seconds() / 60)
    stays = [(s, minutes(s)) for s in stays]
    stays = [(s, m) for s, m in stays if m >= 1]
    sessions = defaultdict(int)
    for s, _ in stays:
        sessions[s["user_id"]] += 1
    vh = t["voice_minutes"] / 60
    avg = sum(m for _, m in stays) / len(stays) if stays else 0
    members = [r for r in await db.stats_by(gid, p.a, p.b, "user_id") if r["voice_minutes"]]
    mx = max((r["voice_minutes"] for r in members), default=0) / 60
    rows = [[p.member_cell(r["user_id"]), (bar_cell(r["voice_minutes"] / 60, mx), round(r["voice_minutes"] / 60, 2)),
             (n1(r["stream_minutes"] / 60), round(r["stream_minutes"] / 60, 2)),
             (str(sessions[r["user_id"]]), sessions[r["user_id"]])] for r in members]
    rows.sort(key=lambda row: -row[1][1])
    share = stats.top_share({r["user_id"]: r["voice_minutes"] / 60 for r in members})
    chans = [r for r in await db.stats_by(gid, p.a, p.b, "channel_id") if r["voice_minutes"]]
    cm = max((r["voice_minutes"] for r in chans), default=0) / 60
    crow = [[(e(p.channel(r["channel_id"])[0]), p.channel(r["channel_id"])[0]),
             (bar_cell(r["voice_minutes"] / 60, cm), round(r["voice_minutes"] / 60, 2)),
             (str(r["people"]), r["people"])] for r in chans]
    crow.sort(key=lambda row: -row[1][1])
    hours = p.hourly(await db.stats_by(gid, p.a, p.b, "hour"), "voice_minutes", 1 / 60)
    longest = sorted(stays, key=lambda sm: -sm[1])[:10]
    lrows = []
    for s, m in longest:
        at = datetime.fromisoformat(s["started_at"]).astimezone(grid.ZONE)
        name = s["channel_name"] or p.channel(s["channel_id"])[0]
        lrows.append([p.member_cell(s["user_id"], rank=False), (e(name), name),
                      (e(at.strftime("%b %-d, %-I %p")), at.isoformat()), (f"{int(m // 60)} h {int(m % 60)} min", round(m))])
    return (f'{p.tools()}<h1>Voice</h1>'
            + kpis([(n1(vh), "Voice hours", delta(vh, prev["voice_minutes"] / 60, p.days)),
                    (n1(len(stays)), "Sessions", ""), (f"{round(avg)} min", "Average session", ""),
                    (n1(t["stream_minutes"] / 60), "Go Live hours", ""),
                    (n1(len(members)), "Members in voice", "")])
            + card("Voice hours per day", '<div class="legend"><span><i style="background:var(--bar)"></i>Voice</span>'
                   '<span><i style="background:var(--s1)"></i>Go Live</span></div>'
                   + chart(p.labels, [{"name": "Voice", "color": BAR, "data": plain},
                                      {"name": "Go Live", "color": "var(--s1)", "data": live}], p.tips, label="Voice hours per day"),
                   "Member hours; Go Live is part of the total")
            + '<div class="cols2">'
            + card("Top members", '<div class="tw tscroll">' + w.table(
                "svmembers", [("Member", "text"), ("Hours", "num", "n"), ("Go Live h", "num", "n"), ("Sessions", "num", "n opt")],
                rows, "No voice yet.", cls="keep", placeholder="Search members…") + "</div>", "Click a member for their profile")
            + card("Share of voice time", donut([(p.member_name(k) if k else "Everyone else", v) for k, v in share], "hours")
                   if share else '<p class="muted">No voice yet.</p>', "Top six and everyone else")
            + '</div><div class="cols2">'
            + card("Top voice channels", '<div class="tw">' + w.table(
                "svchannels", [("Channel", "text"), ("Hours", "num", "n"), ("Members", "num", "n")], crow, "No voice yet.",
                cls="keep", placeholder="Search channels…") + "</div>")
            + card("Voice by hour", chart([str(h % 12 or 12) for h in range(24)],
                                          [{"name": "Voice hours", "color": BAR, "data": hours}], hour_tips(), short=True,
                                          label="Voice by hour", lw=22), "Pacific time")
            + "</div>"
            + card("Longest sessions", '<div class="tw">' + w.table(
                "svlong", [("Member", "text"), ("Channel", "text", "opt"), ("Started", "text", "opt"), ("Length", "num", "n")],
                lrows, "No voice sessions yet.", search=False, cls="keep") + "</div>"))


async def media(p: Page, w) -> str:
    db, gid = p.db, p.guild.id
    t = (await db.stats_by(gid, p.a, p.b))[0]
    prev = (await db.stats_by(gid, p.pstart.isoformat(), p.pend.isoformat()))[0]
    by_day = await db.stats_by(gid, p.a, p.b, "day")
    total = sum(t[k] for k, _ in MEDIA)
    series = [{"name": label, "color": SERIES[i], "data": stats.series(by_day, p.start, p.end, k)}
              for i, (k, label) in enumerate(MEDIA)]
    members = [r for r in await db.stats_by(gid, p.a, p.b, "user_id") if sum(r[k] for k, _ in MEDIA)]
    rows = [[p.member_cell(r["user_id"]), (str(r["images"]), r["images"]), (str(r["gifs"]), r["gifs"]),
             (str(r["videos"]), r["videos"]), (f"<b>{sum(r[k] for k, _ in MEDIA)}</b>", sum(r[k] for k, _ in MEDIA))]
            for r in members]
    rows.sort(key=lambda row: -row[4][1])
    await p.remember_voice_names()
    chans = [r for r in await db.stats_by(gid, p.a, p.b, "channel_id") if sum(r[k] for k, _ in MEDIA)]
    cm = max((sum(r[k] for k, _ in MEDIA) for r in chans), default=0)
    crow = []
    for r in chans:
        n = sum(r[k] for k, _ in MEDIA)
        share = n / r["messages"] if r["messages"] else 0
        crow.append([(e(p.channel(r["channel_id"])[0]), p.channel(r["channel_id"])[0]), (bar_cell(n, cm), n),
                     (f"{round(share * 100)}%", round(share, 3))])
    crow.sort(key=lambda row: -row[1][1])
    return (f'{p.tools()}<h1>Images, GIFs and videos</h1>'
            + kpis([(n1(t[k]), label, delta(t[k], prev[k], p.days)) for k, label in MEDIA]
                   + [(n1(total), "All media posts", "")])
            + card("Media per day", '<div class="legend">' + "".join(
                f'<span><i style="background:{SERIES[i]}"></i>{label}</span>' for i, (_, label) in enumerate(MEDIA))
                   + "</div>" + chart(p.labels, series, p.tips, label="Media per day"),
                   "Each post counted once, by its first attachment. Tenor and Giphy links count as GIFs.")
            + '<div class="cols2">'
            + card("Top posters", '<div class="tw tscroll">' + w.table(
                "smedia", [("Member", "text"), ("Images", "num", "n"), ("GIFs", "num", "n"), ("Videos", "num", "n opt"),
                           ("Total", "num", "n")], rows, "No media yet.", cls="keep", placeholder="Search members…") + "</div>")
            + card("Where media gets posted", '<div class="tw tscroll">' + w.table(
                "smchannels", [("Channel", "text"), ("Media posts", "num", "n"), ("Share of messages", "num", "n")],
                crow, "No media yet.", cls="keep", placeholder="Search channels…") + "</div>")
            + "</div>")


async def emoji(p: Page, w) -> str:
    db, gid = p.db, p.guild.id
    pairs = await db.emoji_by(gid, p.a, p.b, "emoji")
    prev = await db.emoji_by(gid, p.pstart.isoformat(), p.pend.isoformat(), "emoji")
    in_m, reac = sum(r["in_messages"] for r in pairs), sum(r["reactions"] for r in pairs)
    p_in, p_re = sum(r["in_messages"] for r in prev), sum(r["reactions"] for r in prev)
    custom = sum(r["in_messages"] + r["reactions"] for r in pairs if stats.parse_custom(r["emoji"]))
    ranked = sorted(pairs, key=lambda r: -(r["in_messages"] + r["reactions"]))
    top = ranked[0]["emoji"] if ranked else None
    by_day = await db.emoji_by(gid, p.a, p.b, "day")
    series = [{"name": "In messages", "color": BAR, "data": stats.series(by_day, p.start, p.end, "in_messages")},
              {"name": "Reactions", "color": "var(--s1)", "data": stats.series(by_day, p.start, p.end, "reactions")}]
    mx = (ranked[0]["in_messages"] + ranked[0]["reactions"]) if ranked else 0
    rows = []
    for r in ranked:
        cell, name = p.emoji_cell(r["emoji"])
        tot = r["in_messages"] + r["reactions"]
        rows.append([(cell, name), ("Server" if stats.parse_custom(r["emoji"]) else "Standard",) * 2,
                     (str(r["in_messages"]), r["in_messages"]), (str(r["reactions"]), r["reactions"]),
                     (bar_cell(tot, mx), tot)])
    per_member: dict[int, dict[str, int]] = defaultdict(dict)
    used = defaultdict(lambda: [0, 0])
    for r in await db.emoji_by(gid, p.a, p.b, "user_id, emoji"):
        per_member[r["user_id"]][r["emoji"]] = r["in_messages"] + r["reactions"]
        used[r["user_id"]][0] += r["in_messages"]
        used[r["user_id"]][1] += r["reactions"]
    urows = []
    for uid, (a, b) in used.items():
        fav = stats.favourite(per_member[uid])
        urows.append([p.member_cell(uid), (str(a), a), (str(b), b),
                      (p.emoji_cell(fav, with_name=False)[0] if fav else "–", fav or "")])
    urows.sort(key=lambda row: -(row[1][1] + row[2][1]))
    month = (p.today - timedelta(days=29)).isoformat()
    recent = {r["emoji"] for r in await db.emoji_by(gid, month, p.today.isoformat(), "emoji")}
    unused = [x for x in getattr(p.guild, "emojis", ()) if not any(
        (stats.parse_custom(k) or ("", 0, False))[1] == x.id for k in recent)]
    first_note = ""
    if p.first and p.first > p.today - timedelta(days=29):
        first_note = f" (stats started {p.first.strftime('%b %-d')})"
    unused_html = ("".join(
        f'<span class="chip"><img class="cem" src="{e(stats.emoji_url(x.id, getattr(x, "animated", False)))}" alt="">'
        f':{e(x.name)}:</span>' for x in unused) if unused else '<p class="muted">Every server emoji got used.</p>')
    return (f'{p.tools()}<h1>Emoji' + w.qtip("Emoji typed in messages and emoji reactions, standard and this "
                                       "server's own. Only counts are kept.") + "</h1>"
            + kpis([(n1(in_m), "Emoji in messages", delta(in_m, p_in, p.days)),
                    (n1(reac), "Reactions", delta(reac, p_re, p.days)),
                    (n1(len(pairs)), "Different emoji", ""),
                    (f"{round(custom / (in_m + reac) * 100) if in_m + reac else 0}%", "Server emoji share", ""),
                    (p.emoji_cell(top, with_name=False)[0] if top else "–", "Most used", "", True)])
            + card("Emoji per day", '<div class="legend"><span><i style="background:var(--bar)"></i>In messages</span>'
                   '<span><i style="background:var(--s1)"></i>Reactions</span></div>'
                   + chart(p.labels, series, p.tips, label="Emoji per day"))
            + '<div class="cols2">'
            + card("Top emoji", '<div class="tw tscroll">' + w.table(
                "semoji", [("Emoji", "text"), ("Kind", "text", "opt"), ("In messages", "num", "n opt"),
                           ("Reactions", "num", "n"), ("Total", "num", "n")], rows, "No emoji yet.", cls="keep",
                placeholder="Search emoji…") + "</div>")
            + card("Top emoji users", '<div class="tw tscroll">' + w.table(
                "seusers", [("Member", "text"), ("In messages", "num", "n"), ("Reactions", "num", "n"),
                            ("Favourite", None, "n")], urows, "No emoji yet.", cls="keep",
                placeholder="Search members…") + "</div>")
            + "</div>"
            + card(f"Server emoji nobody used in 30 days{first_note}", f'<div class="chips">{unused_html}</div>',
                   "Candidates to swap out for new ones"))


async def channels(p: Page, w) -> str:
    db, gid = p.db, p.guild.id
    await p.remember_voice_names()
    rows_raw = await db.stats_by(gid, p.a, p.b, "channel_id")
    spark_from = max(p.start, p.end - timedelta(days=27))
    daily = defaultdict(dict)
    for r in await db.stats_by(gid, spark_from.isoformat(), p.b, "channel_id, day"):
        daily[r["channel_id"]][r["day"]] = r["messages"] + r["voice_minutes"] / 10
    spark_days = [d.isoformat() for d in stats.days_between(spark_from, p.end)]
    rows = []
    for r in rows_raw:
        name, kind = p.channel(r["channel_id"])
        vals = [daily[r["channel_id"]].get(d, 0) for d in spark_days]
        top = max(vals) or 1
        spark = '<span class="mini">' + "".join(f'<span style="height:{max(4, v / top * 100):.0f}%"></span>' for v in vals) + "</span>"
        media_n = sum(r[k] for k, _ in MEDIA)
        rows.append([(e(name), name), (kind, kind), (n1(r["messages"]), r["messages"]), (n1(media_n), media_n),
                     (n1(r["voice_minutes"] / 60), round(r["voice_minutes"] / 60, 2)), (str(r["people"]), r["people"]),
                     (spark, 0)])
    rows.sort(key=lambda row: -(row[2][1] + row[4][1] * 6))
    return (f'{p.tools()}<h1>Channels' + w.qtip("Every channel the stats count. Channels left out of the Telemetry "
                                          "report (Settings, Telemetry) are left out here too.") + "</h1>"
            + '<div class="tw" style="margin-top:16px">' + w.table(
                "sallchannels", [("Channel", "text"), ("Type", "text", "opt"), ("Messages", "num", "n"),
                                 ("Media", "num", "n opt"), ("Voice h", "num", "n"), ("Members", "num", "n opt"),
                                 (f"Last {len(spark_days)} days", None, "opt")],
                rows, "Nothing counted yet.", cls="keep", placeholder="Search channels…") + "</div>")


async def members(p: Page, w) -> str:
    db, gid = p.db, p.guild.id
    stats_rows = {r["user_id"]: r for r in await db.stats_by(gid, p.a, p.b, "user_id")}
    emoji_rows = defaultdict(int)
    for r in await db.emoji_by(gid, p.a, p.b, "user_id, emoji"):
        emoji_rows[r["user_id"]] += r["in_messages"] + r["reactions"]
    energy = await db.energy_by_member(gid, p.a, p.b)
    last = {}
    for r in await db.stats_by(gid, p.first.isoformat() if p.first else p.a, p.today.isoformat(), "user_id, day"):
        if r["messages"] or r["voice_minutes"] or r["reactions"]:
            last[r["user_id"]] = max(last.get(r["user_id"], ""), r["day"])
    people = set(stats_rows) | {m.id for m in p.guild.members if not m.bot}

    def ago(day: Optional[str]) -> tuple[str, int]:
        if not day:
            return "never", -1
        n = (p.today - date.fromisoformat(day)).days
        return ("today" if n == 0 else "yesterday" if n == 1 else f"{n} days ago"), -n
    rows = []
    for uid in people:
        r = stats_rows.get(uid)
        g = (lambda k: r[k] if r else 0)
        when, sort = ago(last.get(uid))
        rows.append([p.member_cell(uid), (n1(g("messages")), g("messages")),
                     (n1(g("voice_minutes") / 60), round(g("voice_minutes") / 60, 2)),
                     (str(g("images")), g("images")), (str(g("gifs")), g("gifs")),
                     (str(emoji_rows[uid]), emoji_rows[uid]), (str(energy.get(uid, 0)), energy.get(uid, 0)),
                     (when, sort)])
    rows.sort(key=lambda row: (-row[1][1], -row[2][1]))
    profile = ""
    try:
        uid = int(p.query.get("member", ""))
    except ValueError:
        uid = None
    if uid is not None:
        profile = await member_profile(p, uid)
    return (f'{p.tools({"member": uid})}<h1>Members' + w.qtip("Search, sort, or click a member to see their own stats.") + "</h1>" + profile
            + '<div class="tw" style="margin-top:16px">' + w.table(
                "sallmembers", [("Member", "text"), ("Messages", "num", "n"), ("Voice h", "num", "n"),
                                ("Images", "num", "n opt"), ("GIFs", "num", "n opt"), ("Emoji", "num", "n opt"),
                                ("Energy earned", "num", "n opt"), ("Last active", "num", "opt")],
                rows, "Nobody yet.", cls="keep", placeholder="Search members…") + "</div>")


async def member_profile(p: Page, uid: int) -> str:
    db, gid = p.db, p.guild.id
    t = (await db.stats_by(gid, p.a, p.b, user_id=uid))[0]
    by_day = await db.stats_by(gid, p.a, p.b, "day", user_id=uid)
    hours = p.hourly(await db.stats_by(gid, p.a, p.b, "hour", user_id=uid), "messages")
    vhours = p.hourly(await db.stats_by(gid, p.a, p.b, "hour", user_id=uid), "voice_minutes", 1 / 10)
    busy = [a + b for a, b in zip(hours, vhours)]
    peak = max(range(24), key=lambda h: busy[h]) if any(busy) else None
    await p.remember_voice_names()
    chans = await db.stats_member_channels(gid, p.a, p.b, uid)
    fav_chan = max(chans, key=lambda r: r["messages"], default=None)
    emo = {r["emoji"]: r["in_messages"] + r["reactions"]
           for r in await db.emoji_by(gid, p.a, p.b, "user_id, emoji") if r["user_id"] == uid}
    fav_emoji = stats.favourite(emo)
    name = p.member_name(uid)
    rank = f"Rank {p.ranks[uid]} · " if uid in p.ranks else ""
    media_n = sum(t[k] for k, _ in MEDIA)
    tiles = kpis([(n1(t["messages"]), "Messages", ""), (n1(t["voice_minutes"] / 60), "Voice hours", ""),
                  (n1(media_n), "Media posts", ""),
                  (e(p.channel(fav_chan["channel_id"])[0]) if fav_chan and fav_chan["messages"] else "–",
                   "Favourite channel", "", True),
                  (p.emoji_cell(fav_emoji, with_name=False)[0] if fav_emoji else "–", "Favourite emoji", "", True),
                  (stats.hour_label(peak) if peak is not None else "–", "Busiest hour", "", True)])
    mine = [x for x in gs.plays_from(await db.game_rows(gid, p.a, p.b)) if x["user_id"] == uid]
    game_tiles = ""
    if mine:
        gt = gs.summary(mine)
        played = gs.by_game(mine)
        fav = max(played, key=lambda k: played[k]["plays"])
        game_tiles = kpis([(n1(gt["rounds"]), "Game rounds", ""), (n1(gt["guesses"]), "Guesses", ""),
                           (n1(gt["right"]), "Right", ""), (n1(gt["wins"]), "Game wins", ""),
                           (num(gt["guesses_per_solve"])[0], "Guesses per solve", ""),
                           (e(gs.LABELS[fav]), "Most played game", "", True)])
    close = f'<a class="btn plain" href="{e(p.url("members"))}">Close</a>'
    if mine:
        close = f'<div class="row"><a class="btn plain" href="{e(p.url("games", player=uid))}#guesses">Guesses</a>{close}</div>'
    return (f'<div class="card" style="margin:20px 0"><div class="phead"><div class="who2">{p.avatar(uid, 56)}<div><h2>{e(name)}</h2>'
            f'<span class="muted">{rank}{p.range_text}</span></div></div>{close}</div>{tiles}{game_tiles}'
            '<div class="legend"><span><i style="background:var(--bar)"></i>Messages</span>'
            '<span><i style="background:var(--s1)"></i>Voice hours</span></div><div class="cols2" style="margin:0">'
            + chart(p.labels, [{"name": "Messages", "color": BAR, "data": stats.series(by_day, p.start, p.end, "messages")}],
                    p.tips, short=True, label="Messages per day")
            + chart(p.labels, [{"name": "Voice hours", "color": "var(--s1)",
                                "data": stats.series(by_day, p.start, p.end, "voice_minutes", 1 / 60)}],
                    p.tips, short=True, label="Voice hours per day")
            + "</div></div>")


def pct(x: Optional[float]) -> tuple[str, float]:
    return (f"{round(x * 100)}%", round(x, 4)) if x is not None else ("–", -1)


def num(x: Optional[float], digits: int = 1) -> tuple[str, float]:
    return (f"{round(x, digits):,}".removesuffix(".0"), round(x, 3)) if x is not None else ("–", -1)


def round_when(day: str, slot: str) -> str:
    return date.fromisoformat(day).strftime("%b %-d") + (f", {slot}" if slot and slot != "12:00" else "")


def guess_items(h: dict) -> str:
    """The Guesses cell of one round in a player's guess history."""
    count = h["count"]
    if not h["closed"]:            # a guess can give the answer away, and an admin may be playing too
        n = f'{count} guess{"" if count == 1 else "es"}, ' if count else ""
        return f'<span class="muted">{n}hidden until it closes</span>'
    items = []
    for i, x in enumerate(h["guesses"], 1):
        mark = " ✓" if x["right"] else ""
        if "question" in x:
            key = "" if x["right"] else f' <span class="muted">(answer: {e(x["key"])})</span>'
            items.append(f'<li{" class=ok" if x["right"] else ""}><i>{i} </i><span>{e(x["question"])}<br>'
                         f'<b>{e(x["text"])}{mark}</b>{key}</span></li>')
        else:
            items.append(f'<li{" class=ok" if x["right"] else ""}><i>{i} </i><span>{e(x["text"])}{mark} </span></li>')
    out = f'<ol class="glist{" qs" if h["game"] == "trivia" else ""}">{"".join(items)}</ol>' if items else ""
    if h["game"] == "trivia":
        return out
    missing = (count or 0) - len(items)
    if missing > 0:
        out = (f'<small>{missing} guess{"" if missing == 1 else "es"} made before MCP kept what was guessed</small>'
               + out)
    return out or '<span class="muted">not recorded</span>'


async def guess_panel(p: Page, w, uid: int, g: str, raw: dict) -> str:
    """One player's guesses, round by round, in the order they made them."""
    mine = await p.db.member_guess_rows(p.guild.id, uid, p.a, p.b)
    history = [h for h in gs.guess_history(raw, mine, uid, p.member_name) if not g or h["game"] == g]
    rows = []
    for h in history:
        label = gs.LABELS[h["game"]]
        if h["game"] == "trivia":
            answer, result = "–", f'{h["right"]} of {len(h["guesses"])} right' if h["closed"] else "Still open"
        else:
            answer = h["answer"] if h["closed"] else ""
            result = "Still open" if not h["closed"] else "Solved first" if h["won"] and h["right"] else \
                "Solved" if h["right"] else "Not solved"
        words = " ".join(x["text"] for x in h["guesses"]) if h["closed"] else ""
        rows.append([(f'{e(round_when(h["day"], h["slot"]))}<small>{e(label)}</small>',
                      f'{h["day"]} {h["slot"]} {label}'),
                     (f"<b>{e(answer)}</b>" if answer else '<span class="muted">hidden until it closes</span>', answer),
                     (guess_items(h), words), (e(result), result)])
    name = p.member_name(uid)
    buttons = (f'<div class="row"><a class="btn plain" href="{e(p.url("members", member=uid))}">Full profile</a>'
               f'<a class="btn plain" href="{e(p.url(g=g or None))}">Close</a></div>')
    what = f"{gs.LABELS[g]} guesses" if g else "Guesses"
    return (f'<div class="card" id="guesses"><div class="phead"><div class="who2">{p.avatar(uid, 56)}<div><h2>{e(name)}</h2>'
            f'<span class="muted">{e(what)}, {p.range_text}, newest round first</span></div></div>{buttons}</div>'
            '<div class="tw tscroll">' + w.table(
                "sgguesses", [("Round", "text"), ("Answer", "text"), ("Guesses, in order", "text"),
                              ("Result", "text", "opt")],
                rows, "No guesses in this range.", cls="keep", placeholder="Search answers and guesses…") + "</div></div>")


async def games(p: Page, w) -> str:
    db, gid = p.db, p.guild.id
    g = p.query.get("g", "")
    g = g if g in gs.LABELS else ""
    try:
        player = int(p.query.get("player", ""))
    except ValueError:
        player = None
    guessing = g not in ("glitch", "heist")          # those two have nothing to guess
    raw = await db.game_rows(gid, p.a, p.b)
    held = await db.game_rounds_held(gid, p.a, p.b)
    every = gs.plays_from(raw)
    prev = gs.plays_from(await db.game_rows(gid, p.pstart.isoformat(), p.pend.isoformat()))
    if g:
        every_g = [x for x in every if x["game"] == g]
        prev = [x for x in prev if x["game"] == g]
    else:
        every_g = every
    plays = every_g
    start_utc, end_utc = p.utc_bounds()
    earned, spent, by_member_src = gs.shard_flows(await db.shard_ledger_between(gid, start_utc, end_utc))
    t, pt = gs.summary(plays), gs.summary(prev)
    label = gs.LABELS.get(g)

    def from_games(uid: int) -> int:
        src = by_member_src.get(uid, {})
        return src.get(label, 0) if g else sum(src.values())
    ciphers = earned.get(label, 0) if g else sum(earned.values())
    chips = "".join(
        f'<a class="chip{" on" if key == g else ""}" href="{e(p.url(g=key or None, player=player))}">'
        + (f'<i style="background:{SERIES[i - 1]}"></i>' if key else "") + f"{e(name)}</a>"
        for i, (key, name) in enumerate((("", "All games"),) + gs.GAMES))
    tiles = [(n1(t["rounds"]), "Rounds played", delta(t["rounds"], pt["rounds"], p.days)),
             (n1(t["players"]), "Players", delta(t["players"], pt["players"], p.days))]
    if g == "glitch":
        caught = [x["seconds"] for x in plays if x["seconds"] is not None]
        tiles += [(n1(t["wins"]), "Glitches caught", ""),
                  (f'{round(t["wins"] / held["glitch"] * 100)}%' if held.get("glitch") else "–", "Caught before fading", ""),
                  (gs.duration(sorted(caught)[len(caught) // 2]) if caught else "–", "Typical catch time", "")]
    elif g == "heist":
        staked = sum(r["amount"] for r in raw["heist"])
        tiles += [(n1(staked), "Cipher Shards staked", ""), (n1(t["wins"]), "Stakes paid out", "")]
    elif g == "trivia":
        tiles += [(n1(t["guesses"]), "Answers", delta(t["guesses"], pt["guesses"], p.days)),
                  (pct(t["accuracy"])[0], "Right answers", ""), (n1(t["wins"]), "Perfect rounds", "")]
    else:
        tiles += [(n1(t["guesses"]), "Guesses", delta(t["guesses"], pt["guesses"], p.days)),
                  (pct(t["solve_rate"])[0], "Solve rate", ""),
                  (num(t["guesses_per_solve"])[0], "Guesses per solve", "")]
    tiles = kpis(tiles + [(n1(ciphers), "Cipher Shards earned", "")])
    daily = gs.per_day(plays, p.dates)
    colors = {key: SERIES[i] for i, (key, _) in enumerate(gs.GAMES)}
    series = [{"name": gs.LABELS[k], "color": colors[k], "data": v} for k, v in daily.items()]
    legend = '<div class="legend">' + "".join(
        f'<span><i style="background:{x["color"]}"></i>{e(x["name"])}</span>' for x in series) + "</div>"
    day_chart = card("Players per day", (legend if len(series) > 1 else "")
                     + chart(p.labels, series or [{"name": "Plays", "color": BAR, "data": [0] * len(p.dates)}],
                             p.tips, label="Players per day"),
                     "Members taking part each day, one count per member per round. Weekly Data Heists count on "
                     "their Monday.")
    members = gs.by_member(plays)
    top_guesses = max((m["guesses"] for m in members.values()), default=0)
    rows = []
    for uid, m in members.items():
        href = p.url(g=g or None, player=uid) + "#guesses" if guessing else ""
        rows.append([p.member_cell(uid, href=href), (str(m["rounds"]), m["rounds"]),
                     (bar_cell(m["guesses"], top_guesses, str(m["guesses"])), m["guesses"]),
                     (str(m["right"]), m["right"]), pct(m["solve_rate"]), num(m["guesses_per_solve"]),
                     (str(m["wins"]), m["wins"]), (str(from_games(uid)), from_games(uid))])
    rows.sort(key=lambda r: (-r[2][1], -r[1][1]))
    member_table = card(
        "Guesses per member", '<div class="tw tscroll">' + w.table(
            "sgmembers", [("Member", "text"), ("Rounds", "num", "n"), ("Guesses", "num", "n"), ("Right", "num", "n opt"),
                          ("Solved", "num", "n opt"), ("Per solve", "num", "n"), ("Wins", "num", "n opt"),
                          ("Ciphers", "num", "n opt")],
            rows, "Nobody has played yet.", cls="keep", placeholder="Search members…") + "</div>",
        ("Click a member to see what they guessed. " if guessing else "")
        + "Guesses: every Decrypt and Disc Check guess, one per Recognizer pick, each Trivia question answered. "
        "Right: solves and right answers. Solved: share of Decrypt, Disc Check and Recognizer rounds they got. "
        "Per solve: average guesses in the rounds they solved. Wins: first solver, first right pick, perfect Trivia "
        "round, glitch caught or Heist payout. Ciphers: Cipher Shards earned from games.")
    per_game = gs.by_game(every)
    grow = []
    for key, name in gs.GAMES:
        s_ = per_game.get(key)
        if s_ is None and not held.get(key):
            continue
        s_ = s_ or gs.summary([])
        guesses = (str(s_["guesses"]), s_["guesses"]) if key not in ("glitch", "heist") else ("–", -1)
        solves = pct(s_["solve_rate"]) if key in gs.SOLVE_GAMES else ("–", -1)
        grow.append([(f'<a href="{e(p.url(g=key))}" style="color:inherit;text-decoration:none">{e(name)}</a>', name),
                     (str(held.get(key, 0)), held.get(key, 0)), (str(s_["rounds"]), s_["rounds"]),
                     (str(s_["players"]), s_["players"]), guesses, solves,
                     num(s_["guesses_per_solve"]) if key in gs.SOLVE_GAMES else ("–", -1),
                     (str(earned.get(name, 0)), earned.get(name, 0))])
    for name in ("Energy Surge", "Cipher Streak"):
        if earned.get(name):
            grow.append([(e(name), name), ("–", -1), ("–", -1), ("–", -1), ("–", -1), ("–", -1), ("–", -1),
                         (str(earned[name]), earned[name])])
    game_table = card("Games at a glance", '<div class="tw">' + w.table(
        "sggames", [("Game", "text"), ("Held", "num", "n opt"), ("Played", "num", "n"), ("Players", "num", "n opt"),
                    ("Guesses", "num", "n opt"), ("Solved", "num", "n"), ("Per solve", "num", "n opt"),
                    ("Ciphers", "num", "n")], grow, "No game has run yet.", search=False, cls="keep") + "</div>",
        "Held: rounds posted. Played: rounds at least one member took part in. Solved: share of plays that "
        "solved the round. Ciphers: Cipher Shards paid out.")

    def board(ranked: list[tuple[int, str, float]], empty: str) -> str:
        if not ranked:
            return f'<p class="muted">{e(empty)}</p>'
        body = "".join(f'<tr><td class="muted" style="width:28px">{i + 1}</td><td>{p.member_cell(uid, rank=False)[0]}</td>'
                       f'<td class="n" style="white-space:nowrap">{text}</td></tr>' for i, (uid, text, _) in enumerate(ranked))
        return f'<table class="keep"><tbody>{body}</tbody></table>'
    boards = []
    if g in ("", "decrypt", "diskcheck"):
        guessy = gs.by_member([x for x in every_g if x["game"] in ("decrypt", "diskcheck")])
        sharp = sorted(((uid, num(m["guesses_per_solve"])[0], m["guesses_per_solve"]) for uid, m in guessy.items()
                        if m["guesses_per_solve"] is not None and m["right"] >= 3), key=lambda r: r[2])[:5]
        boards.append(card("Sharpest solvers", board(sharp, "Nobody has solved 3 rounds yet."),
                           "Fewest guesses per solve in Decrypt the Grid and Disc Check, at least 3 solves"))
    if g in ("", "decrypt"):
        runs = gs.streaks(gs.solve_days(every, "decrypt"), p.today)
        ranked = sorted(((uid, f"{best} days" + (f" <small class='muted'>(now {cur})</small>" if cur else ""), best)
                         for uid, (best, cur) in runs.items() if best > 1), key=lambda r: -r[2])[:5]
        boards.append(card("Longest Decrypt streaks", board(ranked, "No one has solved two days in a row yet."),
                           "Most days in a row with a Decrypt the Grid solve, in this range. “now” is a run still going."))
    if g in ("", "recognizer", "trivia"):
        sel = [x for x in every_g if x["game"] in ("recognizer", "trivia")]
        acc = gs.by_member(sel)
        ranked = sorted(((uid, f"{pct(m['accuracy'])[0]} <small class='muted'>of {m['guesses']}</small>",
                          m["accuracy"]) for uid, m in acc.items() if m["accuracy"] is not None and m["guesses"] >= 5),
                        key=lambda r: -r[2])[:5]
        boards.append(card("Best guessers", board(ranked, "Nobody has 5 Recognizer picks or Trivia answers yet."),
                           "Share of Recognizer Patrol picks and Grid Trivia answers that were right, at least 5"))
    if g in ("", "glitch"):
        catches = sorted(((x["user_id"], gs.duration(x["seconds"]), x["seconds"]) for x in every_g
                          if x["game"] == "glitch" and x["seconds"] is not None), key=lambda r: r[2])[:5]
        boards.append(card("Fastest glitch catches", board(catches, "No glitch caught yet."),
                           "Time from the glitch appearing to its capture"))
    if g == "trivia":
        speed = sorted(((uid, gs.duration(m), m) for uid, m in _avg_seconds(every_g, "trivia").items()),
                       key=lambda r: r[2])[:5]
        boards.append(card("Quickest Trivia answers", board(speed, "No answers yet."), "Average time to answer a question"))
    board_html = f'<div class="cols4">{"".join(boards)}</div>' if boards else ""
    donuts = ""
    if not g:
        donuts = ('<div class="cols2">'
                  + card("Where Cipher Shards come from",
                         donut(sorted(earned.items(), key=lambda kv: -kv[1])[:7], "shards") if earned
                         else '<p class="muted">No Cipher Shards earned yet.</p>',
                         "Cipher Shards earned from each game, Energy Surge and Cipher Streak (gifts and admin changes left out)")
                  + card("What Cipher Shards are spent on",
                         donut(sorted(spent.items(), key=lambda kv: -kv[1])[:7], "shards") if spent
                         else '<p class="muted">No Cipher Shards spent yet.</p>',
                         "The shop, renames, Decrypt hints and Data Heist stakes, less refunds")
                  + "</div>")
    meta = {}
    for r in raw["decrypt"]:
        meta[("decrypt", r["round_id"])] = (r["word"] if r["closed"] else "", r["slot"])
    for r in raw["diskcheck"]:
        meta[("diskcheck", r["round_id"])] = (gs.film_label(r["title"], r["year"]) if r["closed"] else "", r["slot"])
    rrows = []
    for r in gs.rounds_table(every_g):
        answer, slot = meta.get((r["game"], r["round"]), ("", ""))
        when = round_when(r["day"], slot)
        rrows.append([(e(gs.LABELS[r["game"]]), gs.LABELS[r["game"]]), (e(when), f'{r["day"]} {slot}'),
                      (e(answer) if answer else '<span class="muted">hidden until it closes</span>'
                       if r["game"] != "recognizer" else "–", answer),
                      (str(r["players"]), r["players"]), (str(r["guesses"]), r["guesses"]),
                      (str(r["solvers"]), r["solvers"]),
                      (gs.duration(r["first_solve"]), r["first_solve"] if r["first_solve"] is not None else 10 ** 9)])
    rrows.sort(key=lambda r: (r[5][1] / max(1, r[3][1]), -r[4][1]))
    rounds_card = card("Rounds, toughest first", '<div class="tw tscroll">' + w.table(
        "sgrounds", [("Game", "text", "opt"), ("Round", "text"), ("Answer", "text"), ("Players", "num", "n opt"),
                     ("Guesses", "num", "n"), ("Solvers", "num", "n"), ("First solve", "num", "n opt")],
        rrows, "No rounds played yet.", cls="keep", placeholder="Search rounds…") + "</div>",
        "Decrypt the Grid, Disc Check and Recognizer Patrol rounds, fewest solvers per player first. "
        "First solve: time from the round starting to its first solve.") if g in ("", "decrypt", "diskcheck", "recognizer") else ""
    weekly = ""
    if g in ("", "heist"):
        wk_from = (p.start - timedelta(days=6)).isoformat()
        wrows = []
        for r in await db.weekly_games(gid, wk_from, p.b):
            if g == "heist" and r["game"] != "heist":
                continue
            wk = date.fromisoformat(r["week"])
            if r["game"] == "heist":
                result = {"cracked": "Cracked", "failed": "Failed", "empty": "Nobody staked", "open": "Open"}.get(
                    r["status"], r["status"])
                if r["status"] in ("cracked", "failed") and r["chance"] is not None:
                    result += f' ({r["chance"]}% chance)'
                who = f'{r["people"]} crew, {r["staked"] or 0} staked'
            else:
                result = {"hit": "Goal hit", "missed": "Missed", "open": "Running"}[r["status"]]
                who = f'{r["people"]} paid' if r["people"] else "–"
            name = "Data Heist" if r["game"] == "heist" else "Energy Surge"
            wrows.append([(e(wk.strftime("%b %-d")), r["week"]), (e(name), name), (e(result), result),
                          (e(who), r["people"] or 0), (str(r["paid"] or 0), r["paid"] or 0)])
        if wrows:
            weekly = card("Weekly games", '<div class="tw">' + w.table(
                "sgweekly", [("Week of", "text"), ("Game", "text"), ("Result", "text"), ("Members", "num", "opt"),
                             ("Ciphers paid", "num", "n")], wrows, "", search=False, cls="keep") + "</div>",
                "Data Heist vaults and Energy Surges that started in this range")
    title = f"{label}" if g else "Games"
    head = (f"{n1(t['rounds'])} rounds played by {n1(t['players'])} members, {p.range_text}" if plays
            else f"No game rounds played, {p.range_text}")
    return (f'{p.tools({"g": g or None, "player": player})}<h1>{e(title)}'
            + w.qtip("Read from what the games record: rounds, guesses, answers, catches, stakes and the Cipher Shard "
                     "ledger.") + "</h1>"
            + f'<p class="sub" style="margin:0">{e(head)}.</p><div class="chips">{chips}</div>{tiles}{day_chart}'
            + (await guess_panel(p, w, player, g, raw) if player is not None and guessing else "")
            + f'<div style="margin:20px 0">{member_table}</div>{game_table}{board_html}{donuts}{rounds_card}{weekly}')


def _avg_seconds(plays: list[dict], game: str) -> dict[int, float]:
    sums: dict[int, list[float]] = defaultdict(list)
    for x in plays:
        if x["game"] == game and x["seconds"] is not None:
            sums[x["user_id"]].append(x["seconds"])
    return {uid: sum(v) / len(v) for uid, v in sums.items()}


async def render(bot, guild, view: str, request) -> str:
    from . import web as w
    p = Page(bot, guild, view, request)
    await p.load()
    if view == "overview":
        body = await overview(p)
    else:
        body = await {"messages": messages, "voice": voice, "media": media, "emoji": emoji, "channels": channels,
                      "members": members, "games": games}[view](p, w)
    if p.first is None:
        note = ('<div class="box">Stats start counting from the day this version of MCP was installed, so these '
                "pages fill in as people chat and join voice.</div>")
    else:
        note = ""                     # "Stats counted since" is a ? beside the sub tabs (web.py)
    return f'<style>{CSS}</style><div id="stats">{note}{body}</div><div id="stip" role="status"></div><script>{JS}</script>'
