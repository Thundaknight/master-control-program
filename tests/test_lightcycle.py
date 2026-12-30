"""Light cycles: crashes, the terrain, the launch bay, bots, readiness, the voice grace period, and the page's login,
sockets and settings."""
import json
import math
import random
import time
from types import SimpleNamespace

import discord
import pytest
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from mcpbot import web as w
from mcpbot import weblightcycle as wl
from mcpbot.lightcycle import (BAY_AREA, BAY_SECONDS, COUNTDOWN, CRUISE, MAX_RIDERS, PIT, STEP, TOP, Arena, Rider,
                               Round, Rules, Terrain)
from tests.fakes import FakeChannel, make_bot, mapped_guild, run

SECRET = "x" * 40
NAMES = ("LIGHTCYCLE_ENABLED", "LIGHTCYCLE_TEST_MODE", "LIGHTCYCLE_MIN_RIDERS", "LIGHTCYCLE_GRACE_SECONDS",
         "LIGHTCYCLE_START_SECONDS", "GEMINI_API_KEY")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


# ---- the terrain ----
def test_ramps_slope_and_tall_sides_block():
    land = Terrain()
    assert land.ground(100, 0, 0) == (0.0, False)                   # open floor
    assert land.ground(-55, 0, 3.8)[0] == pytest.approx(4)          # halfway up the west ramp
    assert land.ground(0, 0, 8) == (8.0, False)                     # on the plateau
    assert land.ground(0, -24, 0)[1]                                # the plateau's side, from the floor
    assert land.ground(250, 0, 0) == (-math.inf, True)              # past the edge


def test_trench_floor_and_bridges_over_it():
    land = Terrain()
    assert land.ground(-121, 0, PIT) == (PIT, False)                # in the trench, between bridges
    assert land.ground(-121, -40, 0) == (0.0, False)                # on a bridge
    assert land.ground(-121, -40, PIT) == (PIT, False)              # under the same bridge
    support, blocked = land.ground(-121, 0, 0)                      # riding off the edge into the trench
    assert support == PIT and not blocked


def test_the_bay_rises_to_flat_ground():
    land = Terrain()
    assert land.ground(0, 116, PIT)[0] == PIT
    land.bay = 0
    assert land.ground(0, 116, 0) == (0.0, False)


# ---- the round ----
def put(game, rider, x, y, z, h):
    rider.x, rider.y, rider.z, rider.h, rider.safe, rider.speed = x, y, z, h, False, CRUISE
    rider.pts = [[x, y, z]]


def go(game, seconds):
    crashed = []
    for _ in range(round(seconds / STEP)):
        crashed += game.step()
    return crashed


def started(*names, bots=False):
    game = Round([Rider(str(i), n, i, bot=bots) for i, n in enumerate(names)], rng=random.Random(1))
    game.clock = 0
    return game


def test_riders_start_side_by_side_in_the_bay_and_wait_for_the_countdown():
    game = Round([Rider(str(i), f"R{i}", i) for i in range(4)], rng=random.Random(1))
    assert game.clock == -COUNTDOWN
    assert len({r.x for r in game.riders}) == 4 and {(r.y, r.z) for r in game.riders} == {(PIT, 116)}
    assert all(r.safe and BAY_AREA.inside(r.x, r.z) for r in game.riders)
    before = [(r.x, r.z) for r in game.riders]
    go(game, COUNTDOWN - 0.1)
    assert [(r.x, r.z) for r in game.riders] == before


def test_edge_crash():
    game = started("A", "B")
    put(game, game.riders[0], 195, 0, -100, 0)
    put(game, game.riders[1], 0, 0, -100, math.pi)
    crashed = go(game, 1)
    assert [r.id for r in crashed] == ["0"] and crashed[0].cause == "edge"


def test_terrain_crash_and_riding_up_a_ramp():
    game = started("A", "B")
    put(game, game.riders[0], 0, 0, -40, math.pi / 2)              # heading south into the plateau's north face
    put(game, game.riders[1], -100, 0, 0, 0)                        # heading east, up the west ramp
    crashed = go(game, 3.6)
    assert [r.id for r in crashed] == ["0"] and crashed[0].cause == "terrain"
    assert game.riders[1].alive and game.riders[1].y == pytest.approx(8)


def test_falling_off_a_mesa_lands_on_the_floor():
    game = started("A", "B")
    put(game, game.riders[0], 30, 8, 20, math.pi / 2)               # south off the plateau's edge
    put(game, game.riders[1], 100, 0, -100, 0)
    go(game, 0.45)
    assert game.riders[0].vy < 0 and game.riders[0].y < 8
    go(game, 1)
    assert game.riders[0].alive and game.riders[0].y == 0 and game.riders[0].vy == 0


def test_own_wall_and_another_wall():
    game = started("A", "B", "C")
    put(game, game.riders[0], 100, 0, -60, 0)
    game.riders[0].steer = 1                                        # circles back into its own wall
    put(game, game.riders[1], -100, 0, -100, 0)
    put(game, game.riders[2], -90, 0, -120, math.pi / 2)            # crosses B's path just after B
    crashed = {r.id: r for r in go(game, 6)}
    assert crashed["0"].cause == "self"
    assert crashed["2"].cause == "other" and crashed["2"].by is game.riders[1]


def test_a_wall_on_another_level_is_passed_by():
    game = started("A", "B")
    put(game, game.riders[0], -121, 0, -70, math.pi / 2)            # over a bridge, southward
    put(game, game.riders[1], -121, PIT, -30, -math.pi / 2)         # under the same bridge, northward
    crashed = go(game, 1.5)
    assert crashed == [] and all(r.alive for r in game.riders)


def test_a_crashed_bike_takes_its_wall_with_it():
    game = started("A", "B")
    put(game, game.riders[0], 100, 0, -100, math.pi)
    put(game, game.riders[1], 60, 0, -120, math.pi / 2)
    go(game, 1)
    game.riders[0].alive = False
    assert go(game, 2) == [] and game.riders[1].alive


def test_throttle_speeds_up_and_letting_go_eases_back_to_cruise():
    game = started("A", "B")
    put(game, game.riders[0], 0, 0, -100, 0)
    put(game, game.riders[1], 0, 0, -60, 0)
    game.riders[0].gas = True
    go(game, 1)
    assert CRUISE < game.riders[0].speed <= TOP and game.riders[1].speed == CRUISE
    game.riders[0].gas = False
    go(game, 3)
    assert game.riders[0].speed == CRUISE


def test_shield_holds_in_the_bay_and_drops_outside_it():
    game = started("A", "B")
    a, b = game.riders
    a.h = 0                                                         # straight into the bay's east wall
    go(game, 3)
    assert a.alive and a.safe and BAY_AREA.inside(a.x, a.z)
    b.gas = True
    go(game, 3)                                                     # B rides up the ramp and out
    assert b.alive and not b.safe and not BAY_AREA.inside(b.x, b.z)


def test_the_bay_rises_once_it_is_empty_or_after_a_while():
    game = started("A", "B")
    for r in game.riders:
        put(game, r, r.x, 0, -100 + r.x, 0)
    go(game, 2)
    assert game.terrain.bay == 0
    game = started("A", "B")
    go(game, BAY_SECONDS + 2)
    assert game.terrain.bay == 0
    assert all(r.y == pytest.approx(0) for r in game.riders if r.alive and BAY_AREA.inside(r.x, r.z))


def test_bots_ride_out_of_the_bay_and_rounds_end():
    lengths = []
    for seed in range(4):
        game = Round([Rider(f"bot:{i}", str(i), i, bot=True) for i in range(4)], rng=random.Random(seed))
        game.riders[0].bot = False                  # one person, so the round isn't over at once
        game.riders[0].gas = True
        while len(game.alive) > 1 and game.clock < 120:
            game.step()
        lengths.append(game.clock)
    assert min(lengths) > 3 and game.terrain.bay == 0


def test_round_is_over_when_only_bots_are_left():
    game = started("A", "B", "C")
    game.riders[1].bot = game.riders[2].bot = True
    game.remove(game.riders[0], "voice")
    assert len(game.alive) == 2 and game.over


# ---- the arena ----
def voice_arena(people=2, **rules):
    arena = Arena("1:2", "Lounge", Rules(**rules), rng=random.Random(1))
    arena.people = people
    for i in range(people):
        arena.join(str(i), f"P{i}")
    return arena


def start(arena, now=0.0):
    for seat in arena.seats:
        assert arena.set_ready(seat, True) == ""
    arena.update(now)
    events = arena.update(now + arena.rules.start_seconds)
    assert [e["t"] for e in events] == ["round"] and arena.riding
    return now + arena.rules.start_seconds + COUNTDOWN


def test_needs_two_in_voice_and_two_ready():
    arena = voice_arena(people=1)
    assert "1 more person" in arena.set_ready("0", True)
    arena = voice_arena()
    assert arena.set_ready("0", True) == "" and arena.update(0) == [] and arena.start_at is None
    arena.set_ready("1", True)
    arena.update(1)
    assert arena.start_at == 6
    arena.set_ready("1", False)
    assert arena.update(2) == [] and arena.start_at is None and not arena.riding


def test_more_than_two_can_be_required():
    arena = voice_arena(people=3, min_riders=4)
    assert "1 more person" in arena.set_ready("0", True)


def test_leaving_voice_before_the_round_stands_you_down():
    arena = voice_arena()
    arena.set_ready("0", True)
    arena.set_present("0", False, 0)
    assert not arena.seats["0"].ready and "Join a voice channel" in arena.set_ready("0", True)


def test_grace_period_then_out_and_the_other_wins():
    arena = voice_arena()
    now = start(arena)
    arena.set_present("0", False, now)
    assert arena.grace_left(arena.seats["0"], now + 5) == 10
    arena.set_present("0", True, now + 5)
    assert arena.seats["0"].away_since is None
    arena.set_present("0", False, now + 6)
    arena.set_present("0", False, now + 10)      # still away: the clock keeps its start
    arena.next_tick = now + 100                  # hold the bikes, so nobody crashes first
    assert arena.update(now + 20.9) == []
    events = arena.update(now + 21)
    assert events[0]["t"] == "out" and events[0]["id"] == "0" and events[0]["cause"] == "voice"
    assert events[-1]["t"] == "end" and events[-1]["winner"] == "1" and arena.seats["1"].wins == 1
    assert not arena.riding and not arena.seats["1"].ready


def test_a_late_step_does_not_jump():
    arena = voice_arena()
    now = start(arena)
    assert len([e for e in arena.update(now + 30) if e["t"] == "s"]) <= 1


def test_steering_and_snapshots():
    arena = voice_arena()
    now = start(arena)
    arena.control("0", 5, True)
    arena.control("nobody", 1, True)
    rider = arena.round.rider("0")
    assert (rider.steer, rider.gas) == (1.0, True)
    events = [e for k in range(1, 31) for e in arena.update(now + k / 60)]
    states = [e for e in events if e["t"] == "s"]
    assert len(states) >= 8 and {r[0] for r in states[-1]["r"]} == {"0", "1"}
    snap = arena.snapshot()
    assert snap["t"] == "round" and all(len(r["pts"]) <= len(arena.round.rider(r["id"]).pts) for r in snap["riders"])


def test_practice_starts_at_once_against_a_bot():
    arena = Arena("practice", "Practice", Rules(), practice=True)
    arena.join("g1", "Rider 1")
    arena.set_bots(99)
    assert arena.bots == MAX_RIDERS - 1
    arena.set_ready("g1", True)
    events = arena.update(0)
    assert events[0]["t"] == "round" and len(events[0]["riders"]) == MAX_RIDERS
    assert len({r["color"] for r in events[0]["riders"]}) == MAX_RIDERS


# ---- settings ----
def test_off_by_default_and_test_mode_only_locally(monkeypatch):
    local = "http://localhost:8095"
    assert wl.LightcycleConfig.from_env(local) is None
    monkeypatch.setenv("LIGHTCYCLE_TEST_MODE", "1")
    assert wl.LightcycleConfig.from_env(local).test_mode
    assert wl.LightcycleConfig.from_env("http://192.168.1.50:8095").test_mode
    assert wl.LightcycleConfig.from_env("https://bot.example.com") is None
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "yes")
    assert not wl.LightcycleConfig.from_env("https://bot.example.com").test_mode


def test_numbers_are_kept_in_range(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")
    monkeypatch.setenv("LIGHTCYCLE_START_SECONDS", "900")
    monkeypatch.setenv("LIGHTCYCLE_MIN_RIDERS", "1")
    monkeypatch.setenv("LIGHTCYCLE_GRACE_SECONDS", "soon")
    rules = wl.LightcycleConfig.from_env("https://bot.example.com").rules
    assert (rules.start_seconds, rules.min_riders, rules.grace_seconds) == (60, 2, 15)


# ---- the page ----
class Voice(FakeChannel):
    type = discord.ChannelType.voice
    hidden_from = ()

    def permissions_for(self, member):
        return SimpleNamespace(view_channel=member.id not in self.hidden_from)


def sit(member, channel):
    """Put a member in a voice channel, or take them out with None."""
    old = member.voice.channel if member.voice else None
    if old:
        old.members.remove(member)
    member.voice = SimpleNamespace(channel=channel) if channel else None
    if channel:
        channel.members.append(member)


async def setup(base="http://localhost"):
    bot = await make_bot()
    guild = await mapped_guild(bot)
    guild.get_role = guild.roles.get
    for uid in (1, 2, 3):
        guild.add_member(uid)
    bot.get_cog = lambda name: None
    app = w.WebApp(bot, w.WebConfig(base, "1", "s", SECRET))
    client = TestClient(TestServer(app.app))
    await client.start_server()
    return bot, guild, app, client


def cookie(uid):
    session = {"uid": uid, "name": f"user{uid}", "exp": int(time.time()) + 600}
    return {"Cookie": f"{w.SESSION_COOKIE}={w.sign(SECRET, session)}"}


async def open_game(client, uid=None, query="", mode="voice"):
    """A page, with `mode` picked from its start menu (None stays on the menu)."""
    origin = f"http://{client.host}:{client.port}"
    ws = await client.ws_connect("/lightcycle/ws" + query, headers={"Origin": origin, **(cookie(uid) if uid else {})})
    if mode:
        await ws.send_json({"t": "mode", "m": mode})
    return ws


async def until(ws, test):
    """The next message that passes `test`."""
    for _ in range(3000):
        message = json.loads((await ws.receive(timeout=5)).data)
        if test(message):
            return message
    raise AssertionError("never came")


def lobby_with(**want):
    return lambda m: m["t"] == "lobby" and all(m.get(k) == v for k, v in want.items())


def test_pages_do_not_exist_when_off():
    async def go():
        bot, guild, app, client = await setup()
        for path in ("/lightcycle", "/lightcycle/ws", "/lightcycle/app.js"):
            assert (await client.get(path)).status == 404
        resp = await client.get("/login?next=lightcycle", allow_redirects=False)
        assert "next" not in w.unsign(SECRET, resp.cookies[w.STATE_COOKIE].value)
        await client.close()
        await bot.db.close()
    run(go())


def test_login_returns_to_the_game_without_a_refused_entry(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")

    async def go():
        bot, guild, app, client = await setup()
        guild.get_member(2).guild_permissions.administrator = True
        resp = await client.get("/lightcycle", allow_redirects=False)
        assert resp.headers["Location"] == "/login?next=lightcycle"

        async def log_in(uid, query):
            async def exchange_code(code):
                return {"id": str(uid), "username": f"user{uid}"}
            app.exchange_code = exchange_code
            resp = await client.get("/login" + query, allow_redirects=False)
            state = w.unsign(SECRET, resp.cookies[w.STATE_COOKIE].value)["state"]
            resp = await client.get(f"/callback?code=c&state={state}", allow_redirects=False,
                                    headers={"Cookie": f"{w.STATE_COOKIE}={resp.cookies[w.STATE_COOKIE].value}"})
            return resp.headers["Location"]

        async def entries():
            async with bot.db.conn.execute("SELECT action FROM audit_log ORDER BY id") as cur:
                return [r[0] for r in await cur.fetchall()]

        assert await log_in(1, "?next=lightcycle") == "/lightcycle"
        assert await entries() == []
        assert await log_in(2, "?next=lightcycle") == "/lightcycle"
        assert await entries() == ["Web log in"]
        assert await log_in(1, "?next=https://evil.example") == "/"
        assert (await entries())[-1] == "Web log in refused (not an admin)"
        await client.close()
        await bot.db.close()
    run(go())


def test_socket_needs_login_and_its_own_origin(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")

    async def go():
        bot, guild, app, client = await setup()
        for headers in ({}, {"Origin": "https://evil.example"}):
            with pytest.raises(WSServerHandshakeError):
                await client.ws_connect("/lightcycle/ws", headers={**cookie(1), **headers})
        for uid in (None, 99):                      # not logged in, and not a member
            with pytest.raises(WSServerHandshakeError):
                await open_game(client, uid)
        assert "Members only" in await (await client.get("/lightcycle", headers=cookie(99))).text()
        assert (await client.get("/lightcycle", headers=cookie(1))).status == 200
        await client.close()
        await bot.db.close()
    run(go())


def test_test_mode_plays_a_round_in_one_tab(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_TEST_MODE", "1")
    monkeypatch.setattr("mcpbot.lightcycle.COUNTDOWN", 0.05)

    async def go():
        bot, guild, app, client = await setup()
        page = await (await client.get("/lightcycle")).text()
        assert "app.js" in page and (await client.get("/lightcycle/app.js")).status == 200
        ws = await open_game(client, mode=None)
        hello = await until(ws, lambda m: m["t"] == "hello")
        assert (await until(ws, lobby_with(mode="menu")))["voice"] == "Test channel"
        await ws.send_json({"t": "mode", "m": "bots"})
        await until(ws, lobby_with(name="Bot game", bots=3))
        await ws.send_json({"t": "bots", "n": 1})
        assert hello["test"] and hello["arena"]["zones"] and hello["lines"]["count.0"] == "Three!"
        assert hello["voice"] == [] and (await client.get("/lightcycle/voice/count.0.wav")).status == 404
        await ws.send_json({"t": "second", "on": True})
        await until(ws, lobby_with(second=True))
        await ws.send_str("not json")
        await ws.send_json({"t": "ping", "n": 1234.5})       # the connection readout
        pong = await until(ws, lambda m: m["t"] == "pong")
        assert pong["n"] == 1234.5 and pong["q"] >= 0
        await ws.send_json({"t": "ready", "on": True})
        riders = (await until(ws, lambda m: m["t"] == "round"))["riders"]
        assert [r["bot"] for r in riders] == [False, False, True]
        for p in (0, 1):                            # both riders circle until they hit something
            await ws.send_json({"t": "in", "s": 1, "g": True, "p": p})
        assert (await until(ws, lambda m: m["t"] == "end"))["text"]
        await until(ws, lobby_with(riding=False, ready=False))
        await ws.close()
        ws = await open_game(client, 1, "?voice=1")         # the real rules stay reachable
        assert not (await until(ws, lambda m: m["t"] == "hello"))["test"]
        await client.close()
        await bot.db.close()
    run(go())


def test_voice_channels_are_arenas_and_others_watch(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")
    monkeypatch.setenv("LIGHTCYCLE_START_SECONDS", "0")
    monkeypatch.setenv("LIGHTCYCLE_GRACE_SECONDS", "0")
    monkeypatch.setattr("mcpbot.lightcycle.COUNTDOWN", 5)
    monkeypatch.setattr(wl, "SYNC_SECONDS", 0.05)

    async def go():
        bot, guild, app, client = await setup()
        lounge = guild.add_channel(Voice(70, "Lounge"))
        lounge.guild = guild
        one, two, three = (guild.get_member(i) for i in (1, 2, 3))
        a, watcher = await open_game(client, 1), await open_game(client, 3, mode="watch")
        await until(a, lobby_with(arena=None))
        sit(one, lounge)
        await until(a, lambda m: m["t"] == "lobby" and "1 more person" in m.get("blocked", ""))
        assert (await until(watcher, lobby_with(name="Lounge")))["seat"] is False
        lounge.hidden_from = (3,)
        assert (await until(watcher, lobby_with(arena=None)))["arenas"] == []
        lounge.hidden_from = ()
        await until(watcher, lobby_with(name="Lounge"))
        sit(two, lounge)
        b = await open_game(client, 2)
        await until(b, lobby_with(blocked=""))
        await watcher.send_json({"t": "ready", "on": True})
        await until(watcher, lobby_with(notice="You're watching."))
        await a.send_json({"t": "ready", "on": True})
        await b.send_json({"t": "ready", "on": True})
        for ws in (a, b, watcher):
            assert [r["id"] for r in (await until(ws, lambda m: m["t"] == "round"))["riders"]] == ["1", "2"]
        sit(two, None)
        assert (await until(watcher, lambda m: m["t"] == "end"))["winner"] == "1"
        await client.close()
        assert not app.lightcycle.clients and not app.lightcycle.arenas
        await bot.db.close()
    run(go())


def test_tutorial_and_bot_games_are_private_and_need_no_voice(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")
    monkeypatch.setattr("mcpbot.lightcycle.COUNTDOWN", 0.05)

    async def go():
        bot, guild, app, client = await setup()
        a, b = await open_game(client, 1, mode="tutorial"), await open_game(client, 2, mode="bots")
        assert (await until(a, lobby_with(name="Tutorial")))["blocked"] == ""
        await until(b, lobby_with(name="Bot game"))
        assert len(app.lightcycle.arenas) == 2 and app.lightcycle.watchable(app.lightcycle.clients.pop()) == []
        await client.close()
        await bot.db.close()
    run(go())


def test_a_voice_channel_shares_one_bot_game(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")
    monkeypatch.setenv("LIGHTCYCLE_START_SECONDS", "1")
    monkeypatch.setattr("mcpbot.lightcycle.COUNTDOWN", 0.05)
    monkeypatch.setattr(wl, "SYNC_SECONDS", 0.05)

    async def go():
        bot, guild, app, client = await setup()
        lounge = guild.add_channel(Voice(70, "Lounge"))
        lounge.guild = guild
        one, two, three = (guild.get_member(i) for i in (1, 2, 3))
        sit(one, lounge)
        sit(two, lounge)
        a, b = await open_game(client, 1, mode="bots"), await open_game(client, 2, mode="bots")
        c = await open_game(client, 3, mode="bots")          # not in voice: a bot game of their own
        await until(a, lobby_with(name="Lounge bot game"))
        await until(b, lobby_with(name="Lounge bot game"))
        await until(c, lobby_with(name="Bot game"))
        await a.send_json({"t": "ready", "on": True})
        assert (await until(a, lambda m: m["t"] == "lobby" and m.get("starts") is not None))["blocked"] == ""
        await b.send_json({"t": "ready", "on": True})
        riders = (await until(a, lambda m: m["t"] == "round"))["riders"]
        assert sorted(r["id"] for r in riders if not r["bot"]) == ["1", "2"] and sum(r["bot"] for r in riders) == 3
        await client.close()
        await bot.db.close()
    run(go())


def test_a_lone_rider_in_a_bot_game_starts_at_once():
    arena = Arena("bots:1", "Bot game", Rules(start_seconds=5), practice=True, bots=2, shared=True)
    arena.join("1", "A")
    arena.set_ready("1", True)
    assert arena.update(0)[-1]["t"] == "round"
    two = Arena("bots:2", "Bot game", Rules(start_seconds=5), practice=True, bots=2, shared=True)
    for i in ("1", "2"):
        two.join(i, i)
    two.set_ready("1", True)
    assert two.update(0) == [] and two.start_at == 5


def test_tutorial_rides_alone_until_it_crashes():
    arena = Arena("tutorial:1", "Tutorial", Rules(), practice=True, solo=True)
    arena.join("1", "A")
    arena.set_bots(5)
    assert arena.bots == 0 and arena.set_ready("1", True) == ""
    events = arena.update(0)
    assert events[-1]["t"] == "round" and len(events[-1]["riders"]) == 1
    assert not arena.round.over
    arena.round.remove(arena.round.riders[0], "edge")
    assert arena.round.over and "tutorial" in arena._finish()["text"]


def test_the_arena_grows_with_more_riders():
    from mcpbot.lightcycle import AW, arena_scale
    assert arena_scale(1) == arena_scale(2) == 1 and arena_scale(3) == pytest.approx(1.2)
    assert arena_scale(8) == pytest.approx(2.2)
    big = Terrain(arena_scale(4))
    assert big.layout()["w"] == pytest.approx(AW * 1.4) and big.ground(-55 * 1.4, 0, 3.8)[0] == pytest.approx(4)
    arena = Arena("p", "P", Rules(), practice=True, bots=5)
    arena.join("1", "A")
    arena.set_ready("1", True)
    snap = arena.update(0)[-1]
    assert snap["arena"]["w"] == pytest.approx(AW * 1.8) and arena.round.terrain.hw == pytest.approx(200 * 1.8)


def test_a_duel_is_two_riders_and_ends_with_the_stake():
    arena = voice_arena(people=3)
    for seat in ("0", "1", "2"):
        arena.join(seat, f"P{seat}")
    arena.bots = 2
    arena.set_ready("2", True)
    assert arena.start_duel("0", "1", 20, 0) == "" and not arena.seats["2"].ready
    assert "challenge" in arena.set_ready("2", True)
    events = arena.update(arena.rules.start_seconds)
    assert [r["id"] for r in events[-1]["riders"]] == ["0", "1"]
    now = arena.rules.start_seconds
    arena.round.remove(arena.round.rider("1"), "voice")
    end = arena.update(now + 1)[-1]
    assert end["winner"] == "0" and end["duel"] == {"a": "0", "b": "1", "amount": 20} and arena.duel is None


def test_a_duel_is_off_if_one_leaves_voice_first():
    arena = voice_arena()
    arena.start_duel("0", "1", 5, 0)
    arena.set_present("1", False, 1)
    assert arena.update(2) == [{"t": "duel-off", "a": "0", "b": "1"}] and arena.duel is None
    arena.start_duel("0", "1", 5, 3)
    assert arena.set_ready("1", False) == "" and arena.duel is None and not arena.seats["0"].ready


def test_challenge_for_cipher_shards(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")
    monkeypatch.setenv("LIGHTCYCLE_START_SECONDS", "0")
    monkeypatch.setattr("mcpbot.lightcycle.COUNTDOWN", 0.05)
    monkeypatch.setattr(wl, "SYNC_SECONDS", 0.05)

    async def go():
        bot, guild, app, client = await setup()
        lounge = guild.add_channel(Voice(70, "Lounge"))
        lounge.guild = guild
        for uid in (1, 2):
            sit(guild.get_member(uid), lounge)
        await bot.db.change_shards(guild.id, 1, 100, "test")
        await bot.db.change_shards(guild.id, 2, 30, "test")
        await bot.db.set_setting(guild.id, "gift_daily_max", 40)
        a, b = await open_game(client, 1), await open_game(client, 2)
        await until(b, lobby_with(name="Lounge"))
        await a.send_json({"t": "purse"})
        assert (await until(a, lambda m: m["t"] == "purse")) == {"t": "purse", "have": 100, "room": 40, "on": True}
        await a.send_json({"t": "challenge", "to": "2", "n": 35})
        await until(a, lobby_with(notice="user2 doesn't have 35 Ciphers."))
        await a.send_json({"t": "challenge", "to": "2", "n": 50})
        await until(a, lobby_with(notice="You can ride for 40 Ciphers more today."))
        await a.send_json({"t": "challenge", "to": "2", "n": 25})
        assert (await until(b, lambda m: m["t"] == "lobby" and m["offers"]))["offers"] == [{"from": "1", "amount": 25}]
        await b.send_json({"t": "answer", "from": "1", "yes": True})
        riders = (await until(a, lambda m: m["t"] == "round"))["riders"]
        assert [r["id"] for r in riders] == ["1", "2"]
        sit(guild.get_member(2), None)              # leaving voice loses (no grace set in this test: 15 s is long)
        app.lightcycle.arenas[f"{guild.id}:70"].round.remove(
            app.lightcycle.arenas[f"{guild.id}:70"].round.rider("2"), "voice")
        assert (await until(a, lambda m: m["t"] == "paid"))["text"] == "user1 wins 25 Ciphers from user2."
        assert (await bot.db.get_member(guild.id, 1))["cipher_shards"] == 125
        assert (await bot.db.get_member(guild.id, 2))["cipher_shards"] == 5
        assert [r["amount"] for r in await bot.db.recent_challenges(guild.id)] == [25]
        await client.close()
        await bot.db.close()
    run(go())


def test_a_bike_left_in_the_bay_loses_its_shield_when_the_bay_rises():
    game = started("A", "B")
    go(game, BAY_SECONDS + 2)
    assert game.terrain.bay == 0 and not any(r.safe for r in game.alive)
