"""Light cycles: crashes, bots, readiness, the voice grace period, and the page's login, sockets and settings."""
import json
import random
import time
from types import SimpleNamespace

import discord
import pytest
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from mcpbot import web as w
from mcpbot import weblightcycle as wl
from mcpbot.lightcycle import (DOWN, HOLD_SECONDS, LEFT, MAX_RIDERS, RIGHT, UP, Arena, Rider, Round, Rules,
                               start_slots)
from tests.fakes import FakeChannel, make_bot, mapped_guild, run

SECRET = "x" * 40
NAMES = ("LIGHTCYCLE_ENABLED", "LIGHTCYCLE_TEST_MODE", "LIGHTCYCLE_MIN_RIDERS", "LIGHTCYCLE_GRACE_SECONDS",
         "LIGHTCYCLE_SPEED", "LIGHTCYCLE_START_SECONDS")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


# ---- the round ----
def race(*places, width=20, height=20):
    """A round with bikes put at (x, y, direction)."""
    game = Round([Rider(str(i), f"R{i}", i) for i in range(len(places))], width, height, random.Random(1))
    game.board = bytearray(width * height)
    for i, (rider, (x, y, d)) in enumerate(zip(game.riders, places)):
        rider.x, rider.y, rider.d, rider.path = x, y, d, [[x, y]]
        game.board[y * width + x] = i + 1
    return game


def test_edge_and_trail_crash():
    game = race((18, 5, RIGHT), (5, 10, RIGHT), (0, 0, DOWN))
    assert game.step() == []
    assert [r.id for r in game.step()] == ["0"]
    game = race((5, 5, RIGHT), (7, 6, UP), (0, 0, DOWN))
    assert game.step() == []                     # bike 1 enters (7, 5) as bike 0 enters (6, 5)
    assert [r.id for r in game.step()] == ["0"]


def test_two_bikes_into_one_cell_both_crash():
    game = race((5, 5, RIGHT), (7, 5, LEFT))
    assert {r.id for r in game.step()} == {"0", "1"} and game.over and not game.alive
    game = race((5, 5, RIGHT), (6, 5, LEFT))     # nose to nose, swapping cells
    assert {r.id for r in game.step()} == {"0", "1"}


def test_a_crashed_bike_takes_its_wall_with_it():
    game = race((18, 5, RIGHT), (5, 10, RIGHT), (0, 0, DOWN))
    game.step()
    assert not game.free(19, 5) and not game.free(18, 5)
    game.step()
    assert game.free(19, 5) and game.free(18, 5) and not game.free(5, 10)


def test_turns_queue_and_reversing_is_ignored():
    rider = Rider("a", "A", 0, d=RIGHT)
    assert not rider.turn(LEFT) and not rider.turn(RIGHT) and not rider.turn(7)
    assert rider.turn(UP) and not rider.turn(DOWN) and rider.turn(LEFT)
    game = race((10, 10, RIGHT), (0, 0, RIGHT))
    game.riders[0].turn(UP)
    game.riders[0].turn(LEFT)
    game.step()
    game.step()
    assert (game.riders[0].x, game.riders[0].y) == (9, 9)
    assert game.riders[0].path == [[10, 10], [10, 10], [10, 9]]


def test_start_places_are_apart_and_inside():
    for count in range(2, MAX_RIDERS + 1):
        slots = start_slots(count, 100, 64)
        assert len({s[:2] for s in slots}) == count
        assert all(5 < x < 95 and 5 < y < 59 for x, y, _ in slots)


def test_bots_survive_and_rounds_end():
    lengths = []
    for seed in range(6):
        riders = [Rider("me", "Me", 0)] + [Rider(f"bot:{i}", str(i), i, bot=True) for i in range(1, 4)]
        riders[0].bot = True                    # drive every bike, so the round is only over at the last one
        game = Round(riders, rng=random.Random(seed))
        while len(game.alive) > 1:
            game.step()
            assert game.ticks < 6400
        lengths.append(game.ticks)
    assert min(lengths) > 60


def test_round_is_over_when_only_bots_are_left():
    game = race((19, 5, RIGHT), (5, 10, RIGHT), (0, 0, DOWN))
    game.riders[1].bot = game.riders[2].bot = True
    game.step()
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
    return now + arena.rules.start_seconds + HOLD_SECONDS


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
    arena = voice_arena(speed=5)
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
    assert events[0]["out"] == ["0"] and events[0]["why"] == "voice"
    assert events[-1]["t"] == "end" and events[-1]["winner"] == "1" and arena.seats["1"].wins == 1
    assert not arena.riding and not arena.seats["1"].ready


def test_a_late_tick_does_not_jump():
    arena = voice_arena()
    now = start(arena)
    assert len([e for e in arena.update(now + 30) if e["t"] == "tick"]) == 1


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
    monkeypatch.setenv("LIGHTCYCLE_SPEED", "900")
    monkeypatch.setenv("LIGHTCYCLE_MIN_RIDERS", "1")
    monkeypatch.setenv("LIGHTCYCLE_GRACE_SECONDS", "soon")
    rules = wl.LightcycleConfig.from_env("https://bot.example.com").rules
    assert (rules.speed, rules.min_riders, rules.grace_seconds) == (30, 2, 15)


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


async def open_game(client, uid=None, query=""):
    origin = f"http://{client.host}:{client.port}"
    return await client.ws_connect("/lightcycle/ws" + query, headers={"Origin": origin, **(cookie(uid) if uid else {})})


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
    monkeypatch.setenv("LIGHTCYCLE_SPEED", "30")
    monkeypatch.setattr("mcpbot.lightcycle.HOLD_SECONDS", 0.05)

    async def go():
        bot, guild, app, client = await setup()
        page = await (await client.get("/lightcycle")).text()
        assert "app.js" in page and (await client.get("/lightcycle/app.js")).status == 200
        ws = await open_game(client)
        assert (await until(ws, lambda m: m["t"] == "hello"))["test"]
        await ws.send_json({"t": "second", "on": True})
        await until(ws, lobby_with(second=True))
        await ws.send_str("not json")
        await ws.send_json({"t": "ready", "on": True})
        riders = (await until(ws, lambda m: m["t"] == "round"))["riders"]
        assert [r["bot"] for r in riders] == [False, False, True]
        for p in (0, 1):                            # steer both riders into a wall
            await ws.send_json({"t": "turn", "d": UP, "p": p})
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
    monkeypatch.setattr("mcpbot.lightcycle.HOLD_SECONDS", 5)
    monkeypatch.setattr(wl, "SYNC_SECONDS", 0.05)

    async def go():
        bot, guild, app, client = await setup()
        lounge = guild.add_channel(Voice(70, "Lounge"))
        lounge.guild = guild
        one, two, three = (guild.get_member(i) for i in (1, 2, 3))
        a, watcher = await open_game(client, 1), await open_game(client, 3)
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
