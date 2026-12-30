import math
import random

from mcpbot.lightcycle import Rules
from mcpbot.race import (GRAB_TIME, HALF, STEP, Course, Hunter, Piece, Race, RaceArena, Racer, centre,
                         track_angle)


def race(n=1, seed=1):
    return Race([Racer(id=str(i), name=f"R{i}", color=i) for i in range(n)], rng=random.Random(seed))


def ride(r, steps):
    events = []
    for _ in range(steps):
        events += r.step()
    return events


def test_the_course_joins_up_and_stays_ahead_of_the_leader():
    c = Course(random.Random(3))
    c.extend(5000)
    assert all(a.z1 == b.z0 for a, b in zip(c.pieces, c.pieces[1:]))
    assert all(p.kind == "flat" for p in c.pieces if p.z0 < 200)
    assert all(p.walls == {-1: "bounce", 1: "bounce"} for p in c.pieces if p.z0 < 250)
    assert c.piece_at(1234).z0 <= 1234 < c.piece_at(1234).z1
    first = c.new()
    assert len(first) == len(c.pieces) and c.new() == []
    c.trim(3000)
    assert c.pieces[0].z1 >= 3000 - 200 and c.piece_at(3500) is not None


def test_riders_start_side_by_side_and_wait_for_the_countdown():
    r = race(4)
    xs = sorted(b.x - centre(0) for b in r.riders)
    assert len(set(round(x, 3) for x in xs)) == 4 and all(abs(x) < HALF - 2 for x in xs)
    r.step()
    assert all(b.z == 0 for b in r.riders) and r.clock < 0


def test_a_blue_wall_derezzes_and_a_red_one_bounces():
    r = race()
    r.clock = 0
    me = r.riders[0]
    p = r.course.piece_at(me.z)
    p.walls = {-1: "bounce", 1: "bounce"}
    me.h = track_angle(0) - 1.2              # straight at the right-hand wall (u grows as heading turns toward +x)
    events = ride(r, 120)
    assert me.alive and abs(me.x - centre(me.z)) < HALF
    p.walls = {-1: "crash", 1: "crash"}
    me.h = track_angle(me.z) - 1.2
    events = ride(r, 120)
    assert not me.alive and me.cause == "crash" and events[-1]["t"] == "out"


def test_a_hunter_beside_you_captures_you():
    r = race()
    r.clock, r.spawn_in = 0, 999
    me = r.riders[0]
    events = []
    h = Hunter(x=me.x + 2, z=me.z, h=me.h, speed=me.speed, id=1, target="0", wits=0)
    r.hunters.append(h)
    for _ in range(int(GRAB_TIME / STEP) + 30):
        h.x, h.y, h.z, h.h, h.speed = me.x + 2.6, me.y, me.z, me.h, me.speed      # hold it alongside
        events += r.step()
        if not me.alive:
            break
    assert me.cause == "caught" and r.over and events[-1]["t"] == "out"


def test_riding_into_a_light_wall_derezzes_a_hunter_and_counts_for_its_owner():
    r = race(2)
    r.clock, r.spawn_in = 0, 999
    me = r.riders[0]
    r.toggle_wall(me)
    ride(r, 60)
    assert me.wall_on and me.pieces
    a = me.pieces[len(me.pieces) // 2]
    mid = ((a[0] + a[3]) / 2, (a[2] + a[5]) / 2)
    assert r.crosses(mid[0] - 2, mid[1], mid[0] + 2, mid[1], a[1]) is me
    assert r.crosses(mid[0] - 2, mid[1], mid[0] + 2, mid[1], a[1] + 5) is None       # jumping over it
    h = Hunter(x=mid[0] - 3, y=a[1], z=mid[1], h=0.0, speed=30, want=30, id=7, target="1", wits=0)
    r.hunters.append(h)
    events = []
    for _ in range(30):
        h.target = "1"
        events += r.step()
    ko = next(e for e in events if e["t"] == "ko")
    assert ko["id"] == 7 and ko["by"] == "0" and ko["how"] == "wall" and me.kos == 1 and not r.hunters


def test_wall_power_runs_out_and_recharges():
    r = race()
    r.clock = 0
    me = r.riders[0]
    r.toggle_wall(me)
    ride(r, int(8.5 / STEP))
    assert not me.wall_on and me.power < 0.05
    ride(r, int(4 / STEP))
    assert 0.25 < me.power < 0.32           # half speed while it's off


def test_ramming_a_hunter_knocks_back_its_hold():
    r = race()
    r.clock, r.spawn_in = 0, 999
    me = r.riders[0]
    me.grab = 0.8
    h = Hunter(x=me.x + 2, y=me.y, z=me.z, h=me.h, speed=me.speed, want=me.speed, id=1, target="0", wits=0)
    r.hunters.append(h)
    me.h -= 0.5                              # swerve into it
    me.speed = 40
    events = ride(r, 10)
    assert any(e["t"] == "bump" and e["by"] == "0" for e in events)
    assert me.grab < 0.6 and h.stun > 0


def test_hunters_jump_in_ahead_and_share_out_the_riders():
    r = race(3)
    spawned = [r.spawn() for _ in range(3)]          # the first stretch is open road, so each one fits
    assert len({h.target for h in spawned}) == 3
    for h in spawned:
        rider = r.rider(h.target)
        assert h.enter["kick"] > h.z and h.enter["land"] > rider.z + 50 and abs(h.x - centre(h.z)) > HALF
    r.clock = 0
    ride(r, int(3 / STEP))
    assert all(h.enter is None and abs(h.x - centre(h.z)) < HALF for h in r.hunters)


def test_messages_carry_only_whats_new():
    r = race(2)
    snap = r.snapshot()
    assert snap["race"] and len(snap["riders"]) == 2 and snap["course"]
    r.clock = 0
    r.toggle_wall(r.riders[0])
    ride(r, 60)
    s = r.state()
    assert s["w"]["0"] and "1" not in s["w"] and r.state()["w"] == {}
    for b in r.riders:
        b.z = 900
    ride(r, 1)
    assert r.state().get("k")


def test_a_race_arena_starts_with_one_rider_and_ranks_by_distance():
    arena = RaceArena("race:1", "Race", Rules(start_seconds=5))
    arena.join("1", "A")
    arena.set_bots(5)
    assert arena.bots == 0 and arena.set_ready("1", True) == ""
    start = arena.update(0)[-1]
    assert start["t"] == "round" and start["race"]
    arena.control("1", 1, True)
    assert arena.round.riders[0].steer == 1 and arena.round.riders[0].gas
    arena.round.riders[0].z = 321.4
    arena.round.remove(arena.round.riders[0], "caught")
    end = arena.update(1)[-1]
    assert end["t"] == "end" and end["ranks"][0]["dist"] == 321 and arena.best["1"] == 321 and not arena.riding
    assert "321 m" in end["text"]


def test_a_shared_race_waits_for_friends():
    arena = RaceArena("race:g:c", "Lounge race", Rules(start_seconds=5), shared=True)
    for i in ("1", "2"):
        arena.join(i, i)
    arena.set_ready("1", True)
    assert arena.update(0) == [] and arena.start_at == 5
    arena.set_ready("2", True)
    start = arena.update(5)[-1]
    assert sorted(r["id"] for r in start["riders"]) == ["1", "2"]
    arena.toggle_wall("1")
    assert not arena.round.riders[0].wall_on             # not during the countdown
    arena.round.clock = 0
    arena.toggle_wall("1")
    assert arena.round.rider("1").wall_on


# ---- the web page ----
from tests.test_lightcycle import Voice, lobby_with, open_game, setup, sit, until   # noqa: E402
from mcpbot import weblightcycle as wl                                            # noqa: E402
from tests.fakes import run                                                       # noqa: E402


def test_the_race_page_logs_in_and_returns_to_the_race(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")

    async def go():
        bot, guild, app, client = await setup()
        resp = await client.get("/lightcycle/race", allow_redirects=False)
        assert resp.headers["Location"] == "/login?next=lightcycle-race"
        assert wl.LOGIN_TARGETS["lightcycle-race"] == "/lightcycle/race"
        assert wl.stamped(wl.FILES / "lightcycle-race.html").count("/lightcycle/race.js?v=") == 1
        assert "/lightcycle/app.js?v=" in wl.stamped(wl.FILES / "lightcycle.html")
        js = await client.get("/lightcycle/race.js?v=1")
        assert js.status == 200 and "race" in await js.text()
        await client.close()
        await bot.db.close()
    run(go())


def test_a_voice_channel_shares_one_race(monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")
    monkeypatch.setenv("LIGHTCYCLE_START_SECONDS", "1")
    monkeypatch.setattr("mcpbot.lightcycle.COUNTDOWN", 0.05)
    monkeypatch.setattr(wl, "SYNC_SECONDS", 0.05)

    async def go():
        bot, guild, app, client = await setup()
        lounge = guild.add_channel(Voice(70, "Lounge"))
        lounge.guild = guild
        one, two = guild.get_member(1), guild.get_member(2)
        sit(one, lounge)
        sit(two, lounge)
        a, b = await open_game(client, 1, mode="race"), await open_game(client, 2, mode="race")
        c = await open_game(client, 3, mode="race")          # not in voice: a race of their own
        assert (await until(a, lobby_with(name="Lounge race")))["race"] is True
        await until(b, lobby_with(name="Lounge race"))
        await until(c, lobby_with(name="Race"))
        await a.send_json({"t": "ready", "on": True})
        await b.send_json({"t": "ready", "on": True})
        start = await until(a, lambda m: m["t"] == "round")
        assert start["race"] and sorted(r["id"] for r in start["riders"]) == ["1", "2"]
        arena = app.lightcycle.arenas["race:" + wl.arena_key(guild, lounge)]
        await until(a, lambda m: m["t"] == "s" and m["c"] > 0)
        await a.send_json({"t": "wall"})
        await a.send_json({"t": "in", "s": 1, "g": 1})
        await until(a, lambda m: m["t"] == "s" and any(r[0] == "1" and r[8] == 1 for r in m["r"]))
        assert arena.round.rider("1").gas and not arena.round.rider("2").wall_on
        await client.close()
        await bot.db.close()
    run(go())


def test_race_music_is_served_only_when_the_server_has_a_file(monkeypatch, tmp_path):
    monkeypatch.setenv("LIGHTCYCLE_ENABLED", "1")

    async def go():
        bot, guild, app, client = await setup()
        monkeypatch.setenv("DB_PATH", str(tmp_path / "mcp.db"))
        assert (await client.get("/lightcycle/music/race.mp3")).status == 404
        (tmp_path / "music").mkdir()
        (tmp_path / "music" / "race.mp3").write_bytes(b"ID3 song")
        resp = await client.get("/lightcycle/music/race.mp3")
        assert resp.status == 200 and await resp.read() == b"ID3 song"
        ws = await open_game(client, 1, mode=None)
        assert (await until(ws, lambda m: m["t"] == "hello"))["music"] is True
        await client.close()
        await bot.db.close()
    run(go())


def test_a_rider_who_comes_back_can_leave_and_the_others_keep_their_updates():
    arena = RaceArena("race:g:c", "Lounge race", Rules(start_seconds=0), shared=True)
    for i in ("1", "2"):
        arena.join(i, i)
        arena.set_ready(i, True)
    arena.update(0)
    arena.round.clock = 0
    arena.toggle_wall("1")
    arena.update(1)
    sent = (arena.round.course.sent, arena.round.rider("1").sent)
    assert arena.snapshot()["riders"][0]["w"] is not None
    assert (arena.round.course.sent, arena.round.rider("1").sent) == sent        # a late page's snapshot changes nothing
    arena.forfeit("1")
    out = next(e for e in arena.update(1.02) if e["t"] == "out")
    assert out["id"] == "1" and out["cause"] == "left" and arena.riding
    arena.forfeit("2")
    assert arena.update(1.04)[-1]["t"] == "end" and not arena.riding
