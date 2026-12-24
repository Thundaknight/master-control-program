"""The admin page's Firewall Breach page: Schedule, Setup, Fight, Breakout, Rewards and Post text views.

The settings themselves are ordinary sections in web.SECTIONS; this holds the page, the schedule box and its actions.
"""
from __future__ import annotations

import base64
import html
import json
from datetime import datetime, timedelta, timezone
from typing import Optional

from aiohttp import web

from . import grid, trivia
from . import raid as rules
from .cogs import raid as cog

e = html.escape

VIEWS = (("schedule", "Schedule"), ("setup", "Setup"), ("fight", "Fight"), ("breakout", "Breakout"),
         ("rewards", "Rewards"), ("posts", "Post text"))
# Which view each settings section is on; saving goes back there.
SECTION_VIEWS = {"raid": "setup", "raid_roles": "setup", "raid_boss": "fight", "raid_questions": "fight",
                 "raid_capacitor": "fight", "raid_breakout": "breakout", "raid_rewards": "rewards"}
MAX_SIGNUP, MAX_FIGHT = 72 * 60, 14 * 24 * 60          # minutes

STATUS = {"scheduled": "Scheduled", "signup": "Sign-up", "fight": "Fighting", "breakout": "Breakout", "won": "Won",
          "lost": "Lost", "cancelled": "Called off"}


# ---- samples for the previews -------------------------------------------------------------------------------
def sample_raid(settings, now: datetime, status: str) -> dict:
    hp = rules.boss_hp(settings["raid_base_hp"], settings["raid_player_hp"], 10)
    return {"id": 0, "status": status, "signup_ends": (now + timedelta(hours=settings["raid_signup_hours"])).isoformat(),
            "fight_minutes": settings["raid_hours"] * 60, "hp": hp * 62 // 100, "max_hp": hp, "capacitor": 70, "queued": 1,
            "timer_from": now.isoformat(), "breakout_ends": now.isoformat(), "breakout_done": 0,
            "ends_at": (now + timedelta(hours=settings["raid_hours"] / 2)).isoformat()}


def with_picture(embed, raid, settings):
    name = cog.picture_name(raid, settings)
    if name:
        embed.set_image(url="data:image/jpeg;base64," + base64.b64encode((cog.DATA / name).read_bytes()).decode())
    return embed


TEAMS = {"scanner": 3, "breaker": 4, "patcher": 3}


def sample_signup(settings, now: datetime):
    opens = rules.next_signup(now, settings["raid_signup_day"], settings["raid_signup_hour"], grid.ZONE)
    raid = sample_raid(settings, opens, "signup")
    return (with_picture(cog.signup_embed(raid, TEAMS, settings), raid, settings),
            {"buttons": tuple(f"{rules.ROLE_EMOJI[r]} {rules.ROLE_NAMES[r]} ({n})" for r, n in TEAMS.items())}, opens)


def sample_fight(settings, now: datetime):
    raid = sample_raid(settings, now, "fight")
    return (with_picture(cog.fight_embed(raid, TEAMS, settings), raid, settings),
            {"buttons": (*(f"{rules.ROLE_EMOJI[r]} {rules.ROLE_NAMES[r]} ({n})" for r, n in TEAMS.items()), "🔋 Charge")
             if settings["raid_late_join"] else ("🔋 Charge",)}, now)


def sample_question(settings, now: datetime):
    q = trivia.Question("In the 1982 film Tron, what is the name of the villainous AI?",
                        ["Skynet", "Master Control Program", "HAL 9000", "The Architect"], 1)
    row = {"id": 0, "raid_id": 0, "n": 7, "status": "open", "question": json.dumps(q.to_dict()), "crossed": "0",
           "scans": 1, "solved_by": None}
    return (cog.question_embed(row, settings),
            {"buttons": (*(f"{rules.LETTERS[i]} · {c}" for i, c in enumerate(q.choices)), "🛰️ Scan", "🔋 Charge")}, now)


# ---- the page -----------------------------------------------------------------------------------------------
async def page(app, server, csrf: str, request) -> str:
    view = request.query.get("view", "schedule")
    if view not in dict(VIEWS):
        view = "schedule"
    views = ('<nav class="subtabs views" aria-label="Firewall Breach">'
             + "".join(f'<a href="/s/{server.id}/raid?view={key}"{" class=\"active\" aria-current=\"page\"" if key == view else ""}>'
                       f'{label}</a>' for key, label in VIEWS) + "</nav>")
    settings = await app.bot.db.get_settings(server.id)
    return views + await RENDER[view](app, server, settings, csrf)


def forms(app, server, settings, csrf: str, *sections: tuple[str, str]) -> str:
    return "".join((f"<h2>{e(title)}</h2>" if title else "") + app.settings_form(server, key, settings, csrf, tips=True)
                   for key, title in sections)


async def setup_view(app, server, settings, csrf: str) -> str:
    return forms(app, server, settings, csrf, ("raid", ""), ("raid_roles", "Teams")) + (
        "<p class='muted'>MCP gives a raid role when a member joins that team and takes it back when the raid ends. Its "
        "own role must sit above them, and it needs Manage Roles.</p>")


async def fight_view(app, server, settings, csrf: str) -> str:
    rows = []
    for n in (4, 6, 10, 15, 20):
        hp = rules.boss_hp(settings["raid_base_hp"], settings["raid_player_hp"], n)
        hits = -(-hp // max(1, settings["raid_damage"]))
        rows.append([(str(n), n), (f"{hp:,}", hp), (str(hits), hits)])
    from . import web as w
    boss = w.table("raidhp", [("Players", "num"), ("Firewall HP", "num"), ("Right answers to win", "num")], rows, "",
                   search=False)
    tries = w.table("raiddamage", [("Wrong answers before", "num"), ("Damage, not scanned", "num"),
                                   ("Damage, scanned", "num")],
                    [[(str(n), n), *((f"{d:,}", d) for d in (rules.question_damage(settings, n, s) for s in (False, True)))]
                     for n in range(trivia.CHOICES)], "", search=False)
    return (forms(app, server, settings, csrf, ("raid_boss", "Boss")) + tries + boss
            + "<p class='muted'>HP is set when sign-up closes. The other settings on this page apply straight away, also "
              "to a raid that's running.</p>"
            + forms(app, server, settings, csrf, ("raid_questions", "Questions"), ("raid_capacitor", "Capacitor and charges")))


async def breakout_view(app, server, settings, csrf: str) -> str:
    from . import web as w
    flagged = await app.bot.db.channels_flagged(server.id, "raid_breakout")
    return (forms(app, server, settings, csrf, ("raid_breakout", ""))
            + app.flag_section(server, csrf, "raid_breakout", flagged, "Channels alerts can appear in", "raid?view=breakout",
                               add_label="Add", remove_label="Remove", channels=w.text_channels(server))
            + "<p class='muted'>Each alert picks one of these at random. With none, alerts use every channel that earns "
              "Energy and that the member role (Telemetry page) can see and write in. The raid's own channel is never "
              "used.</p>")


async def rewards_view(app, server, settings, csrf: str) -> str:
    return forms(app, server, settings, csrf, ("raid_rewards", "")) + (
        "<p class='muted'>Useful things are right answers, solved ciphers, charges that added something, phrases typed "
        "and breakouts blocked. The bonus pool grows with each player who contributed in their role. It's split so every "
        "role earns the same on average, and who did more in a role gets more of it. Members who only typed phrases or "
        "blocked alerts can earn the base amount. The rank bonus switch for this game is on "
        f"<a href='/s/{server.id}/ranks#rank-bonus'>Settings, Ranks</a>.</p>")


async def posts_view(app, server, settings, csrf: str) -> str:
    now = datetime.now(timezone.utc)
    where = "#firewall-breach (temporary)" if settings["raid_category_id"] else None
    common = dict(channel_key="raid_channel_id", settings=settings, where=where)
    return ('<div class="split">'
            + app.preview(server, sample_signup(settings, now), "The raid post during sign-up. MCP pins it.", game="raid",
                          csrf=csrf, **common)
            + '<div>' + app.preview(server, sample_fight(settings, now), "The same post during the fight. The numbers are "
                                    "samples.", game="raid_fight", csrf=csrf, **common)
            + app.preview(server, sample_question(settings, now), "A question that has been scanned, with one wrong guess "
                          "crossed out. This post keeps its own wording.", **common) + '</div></div>')


def hours_box(name: str, minutes: int, most: int) -> str:
    value = f"{minutes / 60:.2f}".rstrip("0").rstrip(".")
    return (f'<span class="numu"><input type="number" name="{name}" value="{value}" min="0.25" max="{most // 60}" '
            'step="0.25" required> hours</span>')


def local_value(at: datetime) -> str:
    return at.astimezone(grid.ZONE).strftime("%Y-%m-%dT%H:%M")


def raid_form(app, server, csrf: str, settings, raid=None) -> str:
    """The Schedule a raid box, or the Edit box of an upcoming raid."""
    from . import web as w
    usual = rules.next_signup(datetime.now(timezone.utc), settings["raid_signup_day"], settings["raid_signup_hour"],
                              grid.ZONE)
    # "This weekend" is the coming Friday, whatever the usual day is set to.
    friday = local_value(rules.next_signup(datetime.now(timezone.utc), 4, settings["raid_signup_hour"], grid.ZONE))
    at = local_value(cog.when(raid["signup_at"]) if raid else usual)
    signup = raid["signup_minutes"] if raid else settings["raid_signup_hours"] * 60
    fight = raid["fight_minutes"] if raid else settings["raid_hours"] * 60
    ident = {"raid_id": raid["id"]} if raid else {}
    when_box = (f'<span class="row"><input type="datetime-local" name="signup_at" value="{at}" required>'
                f'<button type="button" class="plain" style="margin-top:0" onclick="this.form.signup_at.value=\'{friday}\'">This weekend</button></span>')
    save = ('<button name="action" value="edit">Save raid</button>' if raid else
            '<span class="row"><button name="action" value="schedule">Schedule raid</button> '
            '<button class="plain" name="action" value="start">Open sign-up now</button></span>')
    return (f'<form class="settings" method="post" action="/s/{server.id}/raid/action">{app.hidden(csrf, **ident)}'
            + w.field("Sign-up opens", "Pacific time. Open sign-up now ignores it.", when_box)
            + w.field("Sign-up lasts", "The fight starts when it ends.", hours_box("signup_hours", signup, MAX_SIGNUP))
            + w.field("Fight lasts", "", hours_box("fight_hours", fight, MAX_FIGHT)) + save + '</form>')


def action_button(app, server, csrf: str, action: str, label: str, ask: str = "", cls: str = "plain", **ids) -> str:
    confirm = f' onsubmit="return confirm(\'{e(ask)}\')"' if ask else ""
    return (f'<form class="inline" method="post" action="/s/{server.id}/raid/action"{confirm}>'
            f'{app.hidden(csrf, action=action, **ids)}<button class="{cls}">{e(label)}</button></form>')


async def now_box(app, server, csrf: str) -> str:
    from . import web as w
    db = app.bot.db
    raid = await db.active_raid(server.id)
    if raid is None or raid["status"] not in rules.RUNNING:
        return "<p class='muted'>No raid is running.</p>"
    teams = await db.raid_teams(raid["id"])
    counts = ", ".join(f"{teams.get(r, 0)} {rules.ROLE_NAMES[r]}{'s' if teams.get(r, 0) != 1 else ''}" for r in rules.ROLES)
    end = action_button(app, server, csrf, "end", "End this raid", "End this raid now? Nobody gets paid.", "warn")
    if raid["status"] == "signup":
        return (f"<p><strong>Sign-up is open</strong> until {e(w.pacific(raid['signup_ends']))} Pacific. {e(counts)}.</p>"
                + action_button(app, server, csrf, "fight", "Start the fight now", "Close sign-up and start the fight?") + end)
    stock = len(await db.raid_questions(raid["id"], "stock"))
    state = "Breakout in progress" if raid["status"] == "breakout" else "The fight is on"
    return (f"<p><strong>{state}.</strong> {raid['hp']:,} of {raid['max_hp']:,} HP, Capacitor {raid['capacitor']}%, "
            f"{raid['queued']} question{'s' if raid['queued'] != 1 else ''} waiting, {stock} written ahead. {e(counts)}. Ends "
            f"{e(w.pacific(raid['ends_at']))} Pacific.</p>" + end)


async def schedule_view(app, server, settings, csrf: str) -> str:
    from . import web as w
    db = app.bot.db
    off = ("" if settings["raid_enabled"] else '<div class="box bad">Firewall Breach is off, so scheduled raids are called '
           f'off when they come up. Turn it on under <a href="/s/{server.id}/raid?view=setup">Setup</a>. Open sign-up now '
           'works either way.</div>')
    upcoming = []
    for r in await db.scheduled_raids(server.id):
        fight = cog.when(r["signup_at"]) + timedelta(minutes=r["signup_minutes"])
        upcoming.append(
            f'<div class="gcard"><h3>{e(w.pacific(r["signup_at"]))} Pacific</h3><p>Fight from {e(w.pacific(fight.isoformat()))} to '
            f'{e(w.pacific((fight + timedelta(minutes=r["fight_minutes"])).isoformat()))}.</p>'
            f'<details><summary>Edit</summary>{raid_form(app, server, csrf, settings, r)}</details>'
            + action_button(app, server, csrf, "cancel", "Cancel raid", "Cancel this raid?", "warn", raid_id=r["id"]) + '</div>')
    rows = []
    for r in await db.recent_raids(server.id):
        players = await db.raid_players(r["id"])
        joined = sum(1 for p in players if p["role"])
        asked = [q for q in await db.raid_questions(r["id"], "done") if q["solved_by"]]
        paid = sum(p["shards"] or 0 for p in players)
        hp = f"{rules.percent(r['hp'], r['max_hp'])}%" if r["max_hp"] else "—"
        status = STATUS[r["status"]] + (f": {r['note']}" if r["note"] else "")
        rows.append([(e(w.pacific(r["signup_at"])), r["signup_at"]), (e(status), status), (str(joined), joined),
                     (str(len(asked)), len(asked)), (hp, r["hp"]),
                     (w.member_name(server, r["finisher_id"]) if r["finisher_id"] else "—", r["finisher_id"] or 0),
                     (str(paid), paid)])
    return (off + "<h2>Now</h2>" + await now_box(app, server, csrf) + "<h2>Schedule a raid</h2>"
            + raid_form(app, server, csrf, settings) + "<h2>Upcoming raids</h2>"
            + ("".join(upcoming) or "<p class='muted'>None scheduled.</p>") + "<h2>Recent raids</h2>"
            + w.table("raids", [("Sign-up (Pacific)", "text"), ("Result", "text"), ("Players", "num"), ("Answered", "num"),
                                ("HP left", "num"), ("Finishing blow", None), ("Ciphers paid", "num")], rows, "No raids yet.",
                      search=False))


RENDER = {"schedule": schedule_view, "setup": setup_view, "fight": fight_view, "breakout": breakout_view,
          "rewards": rewards_view, "posts": posts_view}


async def dash_lines(db, server_id: int) -> list[str]:
    """The Dashboard card."""
    from . import web as w
    raid = await db.active_raid(server_id)
    if raid is not None and raid["status"] in rules.RUNNING:
        players = sum((await db.raid_teams(raid["id"])).values())
        who = f"{players} player{'s' if players != 1 else ''}"
        if raid["status"] == "signup":
            return [f"Sign-up open until {e(w.pacific(raid['signup_ends']))} Pacific, {who} so far."]
        state = "Breakout in progress. " if raid["status"] == "breakout" else ""
        return [f"{state}{rules.percent(raid['hp'], raid['max_hp'])}% HP left, {who}.",
                f"Ends {e(w.pacific(raid['ends_at']))} Pacific."]
    upcoming = await db.scheduled_raids(server_id)
    return [f"Next sign-up {e(w.pacific(upcoming[0]['signup_at']))} Pacific." if upcoming else "No raid is scheduled."]


# ---- actions ------------------------------------------------------------------------------------------------
def read_minutes(form, name: str, label: str, most: int) -> int:
    try:
        minutes = round(float(str(form.get(name, ""))) * 60)
    except (ValueError, OverflowError):
        raise ValueError(f"{label}: enter a number of hours.") from None
    if not 15 <= minutes <= most:
        raise ValueError(f"{label}: enter 0.25 to {most // 60} hours.")
    return minutes


def read_time(form, now: datetime) -> datetime:
    try:
        at = datetime.strptime(str(form.get("signup_at", ""))[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=grid.ZONE)
    except ValueError:
        raise ValueError("Pick the date and time sign-up opens.") from None
    if at <= now:
        raise ValueError("That time has passed. Pick a later one, or press Open sign-up now.")
    return at


async def clash(db, server_id: int, start: datetime, minutes: int, skip: Optional[int] = None) -> bool:
    """Would a raid starting then overlap another one? Only one can run at a time."""
    others = []
    for r in await db.scheduled_raids(server_id):
        if r["id"] != skip:
            at = cog.when(r["signup_at"])
            others.append((at, at + timedelta(minutes=r["signup_minutes"] + r["fight_minutes"])))
    active = await db.active_raid(server_id)
    if active is not None and active["status"] in rules.RUNNING:
        ends = cog.when(active["ends_at"]) if active["ends_at"] else \
            cog.when(active["signup_ends"]) + timedelta(minutes=active["fight_minutes"])
        others.append((cog.when(active["signup_at"]), ends))
    return rules.overlaps(start, start + timedelta(minutes=minutes), others)


async def action(app, request: web.Request) -> web.StreamResponse:
    from . import web as w
    server, member, form = await app._post(request)
    db, what = app.bot.db, form.get("action")
    now, back = datetime.now(timezone.utc), "raid?view=schedule"
    raid = None
    if what in ("edit", "cancel"):
        raw = str(form.get("raid_id", ""))
        raid = await db.get_raid(int(raw)) if raw.isdigit() else None
        if raid is None or raid["server_id"] != server.id or raid["status"] != "scheduled":
            raise app._back(server, back, "That raid can't be changed any more.", bad=True)
    if what == "cancel":
        await db.move_raid(raid["id"], "scheduled", "cancelled", settled=1, note="Cancelled by an admin",
                           ended_at=cog.iso(now))
        await app.log(server, member, "Raid cancelled", details=f"{w.pacific(raid['signup_at'])} Pacific")
        raise app._back(server, back, "Raid cancelled.")
    if what in ("schedule", "edit", "start"):
        try:
            signup = read_minutes(form, "signup_hours", "Sign-up", MAX_SIGNUP)
            fight = read_minutes(form, "fight_hours", "Fight", MAX_FIGHT)
            at = now if what == "start" else read_time(form, now)
        except ValueError as exc:
            raise app._back(server, back, str(exc), bad=True)
        if await clash(db, server.id, at, signup + fight, raid["id"] if raid else None):
            raise app._back(server, back, "That overlaps another raid. Only one can run at a time.", bad=True)
        if what != "start":
            label = f"{w.pacific(cog.iso(at))} Pacific"
            if raid is None:
                await db.create_raid(server.id, cog.iso(at), signup, fight)
            elif not await db.move_raid(raid["id"], "scheduled", "scheduled", signup_at=cog.iso(at), signup_minutes=signup,
                                        fight_minutes=fight, announced=0 if cog.iso(at) != raid["signup_at"] else raid["announced"]):
                raise app._back(server, back, "That raid can't be changed any more.", bad=True)
            await app.log(server, member, "Raid changed" if raid else "Raid scheduled", details=label)
            on = (await db.get_settings(server.id))["raid_enabled"]
            raise app._back(server, back, f"Raid {'saved' if raid else 'scheduled'}. Sign-up opens {label}."
                            + ("" if on else " Firewall Breach is off: turn it on under Setup before then."), bad=not on)
    if what not in ("start", "fight", "end"):
        raise web.HTTPBadRequest()
    game = app.bot.get_cog("FirewallBreach")
    if game is None:
        raise app._back(server, back, "That game's module isn't loaded.", bad=True)
    if what == "start":
        result, title = await game.start_now(server, signup, fight), "Raid sign-up opened by hand"
    elif what == "fight":
        result, title = await game.fight_now(server), "Raid fight started by hand"
    else:
        result, title = await game.end_now(server), "Raid ended by hand"
    await app.log(server, member, title, details=result)
    raise app._back(server, back, result)
