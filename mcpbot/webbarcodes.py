"""Audit > Barcodes on the admin page: how far the Disc Check barcode library has got, and a Scan button.

The counts come from the library folder (see barcodes.py). The Scan button asks the n8n scan workflow at
BARCODE_SCAN_URL to compare Radarr with the folder; films new since its last scan are queued, and the nightly
barcode run makes them before the backlog. There is one library for the whole bot, so every server sees the same.
"""
from __future__ import annotations

import html
import logging
import os
import time
from datetime import timedelta

import aiohttp
from aiohttp import web

from . import barcodes, grid, home
from .webstats import BAR, CSS, JS, card, chart, kpis, n1

e = html.escape
log = logging.getLogger(__name__)
NIGHTS = 14                 # the chart's span
SCAN_TIMEOUT = 90           # seconds; a scan is one folder listing and one Radarr request
TRIGGERS = {"button": "Scan button", "daily": "daily scan", "manual": "run by hand in n8n"}


def scan_url() -> str:
    return os.environ.get("BARCODE_SCAN_URL", "").strip()


def folder(bot):
    from .diskcheck import library_dir
    config = getattr(bot, "config", None)
    return library_dir(getattr(config, "db_path", None))


async def render(app, server, csrf, request) -> str:
    from .web import pacific, qtip, table                # web imports this module, so import here
    status = barcodes.read_status(folder(app.bot))
    today = grid.local_day()
    start = today - timedelta(days=NIGHTS - 1)
    by_day = barcodes.made_by_day(status.made, grid.ZONE, start, today)
    rate = barcodes.per_night(by_day)
    total, left, done = status.total, status.remaining, status.done
    eta = barcodes.nights_left(left, rate)
    queued = status.queued_films()
    scan = status.scan or {}

    if total:
        pct = done / total * 100
        head = f"{n1(done)} of {n1(total)} movie barcodes made"
        bar = (f'<div class="bprog" role="progressbar" aria-valuemin="0" aria-valuemax="{total}" '
               f'aria-valuenow="{done}" aria-label="Barcodes made"><span style="width:{pct:.1f}%"></span></div>'
               f'<p class="sub" style="margin:6px 0 0">{pct:.0f}% done.</p>')
    else:
        head = f"{n1(done)} movie barcode{'s' if done != 1 else ''} made"
        bar = ""
    about = ("The Disc Check barcode library. Barcodes are made overnight by the n8n barcode workflow from the "
             "films Radarr has downloaded. Still to make and Total come from the last scan of Radarr; the rest is "
             "read from the library folder each time this page opens. One library serves every server.")
    tiles = kpis([
        (n1(done), "Made", "<em>in the library</em>" if total else "<em>scan to see the total</em>"),
        (n1(left) if left is not None else "—", "Still to make", f"<em>of {n1(total)}</em>" if total else ""),
        (n1(len(queued)), "New films queued", "<em>made first</em>" if queued else ""),
        (f"{rate:.0f}" if rate else "—", "A night", f"<em>average, last {NIGHTS} days</em>" if rate else ""),
        (n1(eta) if eta is not None else "—", "Nights to go", "<em>at that pace</em>" if eta is not None else ""),
        (n1(status.failed_in_library), "Failed", "<em>ffmpeg couldn't read the file</em>"
         if status.failed_in_library else ""),
    ])

    last = status.scanned_at
    when = (f"Last scan {e(pacific(last.isoformat()))} Pacific"
            + (f" ({e(TRIGGERS.get(scan.get('trigger'), 'scan'))})" if scan.get("trigger") else "") + "."
            if last else "No scan yet.")
    if scan_url():
        button = (f'<form class="inline" method="post" action="/s/{server.id}/barcodes/scan">'
                  f'<input type="hidden" name="csrf" value="{e(csrf)}">'
                  '<button class="plain">Scan for new movies</button></form>')
        scan_help = ("Checks Radarr for films downloaded since the last scan and queues them for the next night's "
                     "barcode run (3 to 8 AM Pacific). It also runs by itself every night at 2:30 AM.")
    else:
        button = ""
        scan_help = ("Set BARCODE_SCAN_URL to the n8n scan workflow's webhook to get a Scan button here. See "
                     "BOT_GUIDE.md, Disc Check.")
    tools = (f'<div class="stools"><p class="sub" style="margin:0">{when}{qtip(scan_help)}</p>{button}</div>')

    notes = []
    if not status.folder_found:
        notes.append('<div class="box bad">The barcode library folder isn\'t there yet. Disc Check reads '
                     "<code>barcodes</code> beside the database, or <code>BARCODE_DIR</code>.</div>")
    nd = scan.get("notDownloaded")
    if isinstance(nd, int) and nd:
        notes.append(f'<p class="muted">Radarr also lists {n1(nd)} film{"s" if nd != 1 else ""} without a file '
                     "(wanted, not downloaded). They get a barcode once they're downloaded and a scan finds them.</p>")

    labels = [d.strftime("%b %-d") for d in by_day]
    tips = [d.strftime("Night of %A, %b %-d") for d in by_day]
    night_chart = chart(labels, [{"name": "Barcodes", "color": BAR, "data": list(by_day.values())}], tips,
                        label="Barcodes made per night", k=1)

    qrows = [[(e(name), name.lower()), (str(i), i)] for i, name in queued]
    recent = [[(e(m.label), m.label.lower()), (e(pacific(m.at.isoformat())), m.at.isoformat())]
              for m in status.made[:12]]
    new_at = barcodes.parse_time(scan.get("lastNewAt"))
    qsub = ("Films a scan found new in Radarr that don't have a barcode yet. The nightly run makes them before "
            "the rest" + (f". Last new films found {pacific(new_at.isoformat())} Pacific" if new_at else ""))
    body = (
        f'{tools}<h1>{head}{qtip(about)}</h1>{bar}{tiles}{"".join(notes)}'
        + card("Barcodes made per night", night_chart,
               f"How many barcodes each night's run made, last {NIGHTS} days. The run works 3 to 8 AM Pacific")
        + '<div class="cols2">'
        + card("Queued new films", '<div class="tw tscroll">' + table(
            "bqueue", [("Film", "text"), ("TMDB", "num", "n opt")], qrows,
            "Nothing queued. New films show here after a scan finds them.", search=False, cls="keep") + "</div>", qsub)
        + card("Recently made", '<div class="tw tscroll">' + table(
            "brecent", [("Film", "text"), ("Made (Pacific)", "text")], recent,
            "No barcodes yet.", search=False, cls="keep") + "</div>", "The newest barcodes in the library")
        + "</div>")
    return (f'<style>{CSS}{EXTRA_CSS}</style><div id="stats">{body}</div><div id="stip" role="status"></div>'
            f'<script>{JS}</script>')


EXTRA_CSS = (".bprog{height:12px;border-radius:6px;background:var(--field);border:1px solid var(--line);"
             "overflow:hidden;margin:14px 0 0}.bprog span{display:block;height:100%;background:var(--metal)}")


async def call_scan(url: str) -> dict:
    """POST to the n8n scan webhook and return its answer (the workflow replies when the scan is saved)."""
    timeout = aiohttp.ClientTimeout(total=SCAN_TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        async with http.post(url, json={"from": "mcp"}) as resp:
            if resp.status >= 400:
                return {"ok": False, "error": f"n8n answered HTTP {resp.status}"}
            try:
                data = await resp.json(content_type=None)
            except ValueError:
                return {"ok": False, "error": "n8n's answer wasn't JSON"}
            return data if isinstance(data, dict) else {"ok": False, "error": "n8n's answer wasn't an object"}


async def scan(app, request):
    """The Scan for new movies button."""
    server, member, _ = await app._post(request)
    if not home.is_home(server.id):      # one library and one workflow for the whole bot
        raise web.HTTPNotFound()
    url = scan_url()
    if not url:
        raise app._back(server, "audit_barcodes", "BARCODE_SCAN_URL isn't set, so MCP can't start a scan.", bad=True)
    now = time.monotonic()
    wait = barcodes.SCAN_COOLDOWN - (now - getattr(app, "_barcode_scan_at", -1e9))
    if wait > 0:
        raise app._back(server, "audit_barcodes", f"A scan just ran. Try again in {int(wait) + 1} seconds.", bad=True)
    app._barcode_scan_at = now
    try:
        result = await call_scan(url)
    except (aiohttp.ClientError, TimeoutError) as exc:
        log.warning("Barcode scan failed: %s", type(exc).__name__)
        result = {"ok": False, "error": "couldn't reach n8n" if not isinstance(exc, TimeoutError) else
                  "n8n didn't answer in time"}
    message = barcodes.scan_message(result)
    await app.log(server, member, "Barcode library scanned", details=message)
    raise app._back(server, "audit_barcodes", message, bad=not result.get("ok"))
