"""Audit > AI Usage on the admin page: Gemini tokens by day, hour and feature.

Rows come from `ai_usage` (see aiusage.py). The look and the charts are the Stats page's own (webstats CSS, JS and
helpers), so the two pages read alike. One Gemini key serves every server, so the numbers are the whole bot's.
"""
from __future__ import annotations

import html
import os
from datetime import date
from urllib.parse import urlencode

from . import aiusage, grid, stats
from .webstats import BAR, CSS, JS, OTHER, SERIES, card, chart, data_attr, delta, donut, hour_tips, kpis, n1

e = html.escape
tok = aiusage.tokens


def colours(features: list[str]) -> dict[str, str]:
    return {f: SERIES[i] if i < len(SERIES) else OTHER for i, f in enumerate(features)}


def tools(guild_id: int, days: int, start: date, end: date) -> str:
    links = "".join(
        f'<a href="/s/{guild_id}/audit_ai?{urlencode({"r": d})}"'
        + (' class="on" aria-current="true"' if d == days else "") + f">{label}</a>"
        for d, label in stats.RANGES)
    name = f"ai-usage-{start.isoformat()}-to-{end.isoformat()}"
    return (f'<div class="stools"><nav class="seg" aria-label="Date range">{links}</nav>'
            f'<button class="plain" type="button" id="export" data-name="{e(name)}">Export CSV</button></div>')


async def render(bot, guild, request) -> str:
    from .web import qtip, table                        # web imports this module, so import here
    db = bot.db
    days = stats.parse_range(request.query.get("r"))
    today = grid.local_day()
    first = await db.ai_usage_first_day()
    first_day = date.fromisoformat(first) if first else None
    start, end = stats.window(today, days, first_day)
    pstart, pend = stats.previous_window(start, end)
    a, b = start.isoformat(), end.isoformat()
    span = (end - start).days + 1
    dates = stats.days_between(start, end)
    labels = [d.strftime("%b %-d") for d in dates]
    tips = [d.strftime("%A, %b %-d") for d in dates]
    range_text = f"last {days} days" if days else "all time"

    t = (await db.ai_usage_by(a, b))[0]
    prev = (await db.ai_usage_by(pstart.isoformat(), pend.isoformat()))[0]
    features = aiusage.by_feature(await db.ai_usage_by(a, b, "feature"))
    names = list(features)
    colour = colours(names)
    per_day = aiusage.stacked_days(await db.ai_usage_by(a, b, "day, feature"), dates, names)
    day_rows = {r["day"]: r for r in await db.ai_usage_by(a, b, "day")}
    hours = aiusage.by_hour(await db.ai_usage_by(a, b, "hour"))
    heat = stats.heatmap([{"day": r["day"], "hour": r["hour"], "value": r["total_tokens"]}
                          for r in await db.ai_usage_by(a, b, "day, hour")])
    models = [r["model"] for r in await db.ai_usage_by(a, b, "model") if r["model"]]

    output = t["output_tokens"] + t["thoughts_tokens"]
    pout = prev["output_tokens"] + prev["thoughts_tokens"]
    tiles = kpis([
        (tok(t["total_tokens"]), "Tokens", delta(t["total_tokens"], prev["total_tokens"], days)),
        (n1(t["calls"]), "Gemini calls", delta(t["calls"], prev["calls"], days)),
        (tok(t["prompt_tokens"]), "Input tokens", delta(t["prompt_tokens"], prev["prompt_tokens"], days)),
        (tok(output), "Output tokens", delta(output, pout, days)),
        (tok(t["total_tokens"] / span), "Tokens a day", "<em>on average</em>"),
        (n1(t["failed"]), "Failed calls", "<em>no answer, nothing counted</em>" if t["failed"] else ""),
    ])

    peak = max(range(24), key=lambda h: hours[h]) if any(hours) else None
    busiest = max(day_rows.values(), key=lambda r: r["total_tokens"], default=None)
    head_note = []
    if busiest is not None and busiest["total_tokens"]:
        head_note.append(f"Busiest day was {date.fromisoformat(busiest['day']).strftime('%A, %b %-d')} with "
                         f"{tok(busiest['total_tokens'])} tokens.")
    if peak is not None:
        head_note.append(f"Most tokens are used around {hour_tips()[peak]}.")
    if models:
        head_note.append(("Model: " if len(models) == 1 else "Models: ") + ", ".join(models) + ".")
    head_note.append("Pacific time.")

    legend = "".join(f'<span><i style="background:{colour[f]}"></i>{e(f)}</span>' for f in names)
    series = [{"name": f, "color": colour[f], "data": per_day[f]} for f in names] or \
             [{"name": "Tokens", "color": BAR, "data": [0] * len(dates)}]
    day_chart = (f'<div class="legend">{legend}</div>' if legend else "") + chart(
        labels, series, tips, label="Tokens per day", k=1)
    hour_chart = chart([str(h % 12 or 12) for h in range(24)], [{"name": "Tokens", "color": BAR, "data": hours}],
                       hour_tips(), short=True, label="Tokens by hour", lw=22, k=1)

    top = max((f["total_tokens"] for f in features.values()), default=0)
    frows = []
    for name, f in features.items():
        avg = round(f["total_tokens"] / f["calls"]) if f["calls"] else 0
        dot = f'<span class="who2"><i class="dot" style="background:{colour[name]}"></i>{e(name)}</span>'
        frows.append([(dot, name), (n1(f["calls"]), f["calls"]), (n1(avg), avg),
                      (bar_tokens(f["total_tokens"], top), f["total_tokens"]), (n1(f["failed"]), f["failed"])])
    share = [(n, f["total_tokens"]) for n, f in features.items() if f["total_tokens"]]

    drows = []
    for d in reversed(dates):
        r = day_rows.get(d.isoformat())
        vals = {k: (r[k] if r else 0) for k in ("calls", "prompt_tokens", "output_tokens", "thoughts_tokens",
                                                 "total_tokens", "failed")}
        drows.append([(e(d.strftime("%a, %b %-d")), d.isoformat()), (n1(vals["calls"]), vals["calls"]),
                      (n1(vals["prompt_tokens"]), vals["prompt_tokens"]),
                      (n1(vals["output_tokens"]), vals["output_tokens"]),
                      (n1(vals["thoughts_tokens"]), vals["thoughts_tokens"]),
                      (n1(vals["total_tokens"]), vals["total_tokens"]), (n1(vals["failed"]), vals["failed"])])

    about = ("Every Gemini call MCP makes, with the token counts Gemini sends back. Only the counts are kept: no "
             "prompt, reply or member. All servers share one Gemini key, so this is the whole bot's usage.")
    if not os.environ.get("GEMINI_API_KEY", "").strip():
        note = ('<div class="box">GEMINI_API_KEY isn\'t set, so MCP makes no Gemini calls and uses its built-in '
                "words, questions and quips.</div>")
    else:
        note = ("" if first_day else '<div class="box">Nothing logged yet. Each Gemini call is counted from now on '
                "(Decrypt words and clues, Grid Trivia, Firewall Breach, Telemetry quips, the bot status and rename checks).</div>")
    body = (
        f'{tools(guild.id, days, start, end)}{note}'
        f'<h1>{tok(t["total_tokens"])} tokens over {n1(t["calls"])} Gemini calls, {range_text}{qtip(about)}</h1>'
        f'<p class="sub" style="margin:0">{e(" ".join(head_note))}</p>{tiles}'
        + card("Tokens per day", day_chart, "Every call's total tokens (input, output and thinking), by feature")
        + '<div class="cols2">'
        + card("Tokens by hour", hour_chart, f"When usage is highest. Pacific time, {range_text}")
        + card("When Gemini is busiest",
               f'<div class="heat" data-heat="{data_attr({"cells": heat, "unit": "tokens"})}"></div>'
               '<div class="scale">quiet<span></span>busy</div>', "Tokens by weekday and hour, Pacific time")
        + '</div><div class="cols2">'
        + card("Tokens by feature", donut(share, "tokens") if share else '<p class="muted">Nothing yet.</p>',
               "Share of all tokens in the range")
        + card("By feature", '<div class="tw">' + table(
            "aifeatures", [("Feature", "text"), ("Calls", "num", "n"), ("Avg per call", "num", "n opt"),
                           ("Tokens", "num", "n"), ("Failed", "num", "n opt")],
            frows, "No Gemini calls yet.", search=False, cls="keep") + "</div>",
               "Avg per call is total tokens divided by calls")
        + "</div>"
        + card("Usage by day", '<div class="tw tscroll">' + table(
            "aidays", [("Day", "text"), ("Calls", "num", "n"), ("Input", "num", "n"), ("Output", "num", "n"),
                       ("Thinking", "num", "n opt"), ("Total", "num", "n"), ("Failed", "num", "n opt")],
            drows, "No days in range.", search=False, cls="keep") + "</div>",
               "Newest first. Thinking is the model's reasoning tokens, billed as output. Click a heading to sort"))
    return (f'<style>{CSS}{EXTRA_CSS}</style><div id="stats">{body}</div><div id="stip" role="status"></div>'
            f'<script>{JS}</script>')


EXTRA_CSS = ".dot{width:10px;height:10px;border-radius:3px;display:inline-block;flex:none}"


def bar_tokens(v: float, top: float) -> str:
    width = max(2, v / top * 70) if top else 2
    return f'<span class="bar1">{n1(v)}<span style="width:{width:.0f}px"></span></span>'
