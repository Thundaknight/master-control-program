"""Stats > Games: the pure numbers (gamestats.py), the database reads and the page."""
from datetime import date, datetime, timedelta, timezone

from mcpbot import gamestats as gs
from mcpbot.trivia import Question, dump
from tests.fakes import run

QUESTIONS = dump([Question("What colour is a light cycle?", ["Red", "Blue", "Gold", "Green"], 1),
                  Question("Who made the Grid?", ["Clu", "Sam", "Flynn", "Quorra"], 2)])


def test_ledger_sources_and_refunds():
    rows = [{"user_id": 1, "amount": 5, "reason": "Decrypt the Grid 2026-12-20"},
            {"user_id": 1, "amount": 1, "reason": "Decrypt the Grid 2026-12-20 (after the winner)"},
            {"user_id": 2, "amount": 4, "reason": "Glitch Hunt 7"},
            {"user_id": 2, "amount": 10, "reason": "Cipher Streak week of 2026-12-14"},
            {"user_id": 2, "amount": -25, "reason": "rename 1"},
            {"user_id": 2, "amount": 25, "reason": "rename refund"},
            {"user_id": 1, "amount": -10, "reason": "undo rename"},
            {"user_id": 1, "amount": -3, "reason": "Decrypt hint 1 round 4"},
            {"user_id": 1, "amount": -20, "reason": "Data Heist stake (vault 2)"},
            {"user_id": 1, "amount": 30, "reason": "Data Heist payout (vault 2)"},
            {"user_id": 1, "amount": 50, "reason": "admin: web page"},
            {"user_id": 1, "amount": -5, "reason": "gift to 2"},
            {"user_id": 2, "amount": 5, "reason": "gift from 1"}]
    earned, spent, by_member = gs.shard_flows(rows)
    assert earned == {"Decrypt the Grid": 6, "Glitch Hunt": 4, "Cipher Streak": 10, "Data Heist": 30}
    assert spent == {"Rename undos": 10, "Decrypt hints": 3, "Data Heist stakes": 20}   # rename refunded in full
    assert by_member == {1: {"Decrypt the Grid": 6, "Data Heist": 30}, 2: {"Glitch Hunt": 4, "Cipher Streak": 10}}


def test_summary_streaks_and_durations():
    plays = [gs.play("decrypt", 1, "2026-12-18", 1, 4, 1, True, 600),
             gs.play("decrypt", 1, "2026-12-18", 2, 6, 0, False),
             gs.play("decrypt", 2, "2026-12-19", 1, 2, 1, True, 60),
             gs.play("decrypt", 3, "2026-12-20", 1, 3, 1, False, 90),
             gs.play("trivia", 9, "2026-12-20", 2, 5, 5, True, 4.0),
             gs.play("glitch", 5, "2026-12-20", 2, None, 1, True, 12)]
    t = gs.summary(plays)
    assert (t["rounds"], t["players"], t["guesses"], t["wins"]) == (5, 2, 20, 4)
    assert t["solve_rate"] == 3 / 4 and t["guesses_per_solve"] == 3
    me = gs.by_member(plays)[1]
    assert me["guesses"] == 9 and me["right"] == 3 and me["solve_rate"] == 1
    assert gs.by_member(plays)[2]["accuracy"] == 5 / 11          # 0 of 6 Decrypt guesses + 5 of 5 Trivia answers
    days = [date(2026, 12, 18) + timedelta(days=i) for i in range(3)]
    assert gs.per_day(plays, days) == {"decrypt": [2, 1, 1], "trivia": [0, 0, 1], "glitch": [0, 0, 1]}
    assert gs.streaks(gs.solve_days(plays), date(2026, 12, 21)) == {1: (3, 3)}
    assert gs.streaks({1: {"2026-12-01", "2026-12-02", "2026-12-10"}}, date(2026, 12, 21)) == {1: (2, 0)}
    tough = {r["round"]: r for r in gs.rounds_table(plays)}
    assert tough[1]["players"] == 2 and tough[1]["solvers"] == 1 and tough[1]["first_solve"] == 600
    assert [gs.duration(x) for x in (None, 42, 600, 3600, 3900)] == ["–", "42 s", "10 min", "1 h", "1 h 5 min"]


async def seed(db, server, day):
    """One round of each game: users 1 and 2 play, 1 wins most."""
    t0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)
    at = lambda m: (t0 + timedelta(minutes=m)).isoformat()      # noqa: E731
    c = db.conn
    await c.execute("INSERT INTO word_rounds (id, server_id, day, slot, word, started_at, closed, winner_id, solved_at, "
                    "winner_guesses) VALUES (1, ?, ?, '12:00', 'GRIDLOCK', ?, 1, 1, ?, 3)", (server, day, at(0), at(5)))
    await c.execute("INSERT INTO word_guesses VALUES (1, 1, 3), (1, 2, 7)")
    await c.execute("INSERT INTO word_solves VALUES (1, 2, 1, 7, ?)", (at(9),))
    await c.execute("INSERT INTO diskcheck_rounds (id, server_id, day, slot, tmdb_id, title, year, hours, started_at, "
                    "closes_at, closed) VALUES (1, ?, ?, '18:00', 9, 'Tron', 1982, 12, ?, ?, 0)", (server, day, at(0), at(600)))
    await c.execute("INSERT INTO diskcheck_guesses (round_id, user_id, guesses, solved_at, place) VALUES "
                    "(1, 1, 2, ?, NULL), (1, 2, 5, NULL, NULL)", (at(30),))
    await c.execute("INSERT INTO recognizer_rounds (id, server_id, day, source_channel_id, source_message_id, author_id, "
                    "choices, started_at, closes_at, first_id) VALUES (1, ?, ?, 10, 99, 3, '1 2 3 4', ?, ?, 2)",
                    (server, day, at(0), at(360)))
    await c.execute("INSERT INTO recognizer_guesses VALUES (1, 2, 3, 1, 5, ?), (1, 1, 2, 0, 0, ?)", (at(2), at(3)))
    await c.execute("INSERT INTO trivia_rounds (id, server_id, day, questions, source, seconds, reward, perfect_bonus, "
                    "started_at, closes_at) VALUES (1, ?, ?, ?, 'list', 20, 2, 5, ?, ?)",
                    (server, day, QUESTIONS, at(0), at(60)))
    await c.execute("INSERT INTO trivia_answers VALUES (1, 1, 0, ?, 1, 1, ?), (1, 1, 1, ?, 2, 1, ?)",
                    (at(1), at(1.1), at(2), at(2.1)))
    await c.execute("INSERT INTO glitches (server_id, day, spawn_at, reward, posted_at, winner_id, caught_at, ended) "
                    "VALUES (?, ?, ?, 5, ?, 2, ?, 1)", (server, day, at(0), at(0), at(0.5)))
    await c.commit()
    await db.change_shards(server, 1, 8, f"Decrypt the Grid {day}")
    await db.change_shards(server, 2, 5, "Glitch Hunt 1")
    await db.change_shards(server, 2, 50, "admin: test")
    await db.change_shards(server, 2, -25, "rename 1")


def test_game_rows_turn_into_plays():
    from tests.test_web import client_for

    async def go():
        bot, guild, client, _ = await client_for()
        day = "2026-12-20"
        await seed(bot.db, guild.id, day)
        plays = gs.plays_from(await bot.db.game_rows(guild.id, day, day))
        got = sorted((x["game"], x["user_id"], x["guesses"], x["right"], x["won"]) for x in plays)
        assert got == [("decrypt", 1, 3, 1, True), ("decrypt", 2, 7, 1, False),
                       ("diskcheck", 1, 2, 1, False), ("diskcheck", 2, 5, 0, False),
                       ("glitch", 2, None, 1, True),
                       ("recognizer", 1, 1, 0, False), ("recognizer", 2, 1, 1, True),
                       ("trivia", 1, 2, 2, True)]
        decrypt_win = next(x for x in plays if x["game"] == "decrypt" and x["won"])
        assert decrypt_win["seconds"] == 300
        assert (await bot.db.game_rounds_held(guild.id, day, day))["glitch"] == 1
        await client.close()
        await bot.db.close()
    run(go())


def test_games_page_renders():
    from mcpbot import grid
    from tests.test_web import client_for, patch_roles

    async def go():
        bot, guild, client, _ = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        day = grid.local_day().isoformat()
        await seed(bot.db, guild.id, day)
        text = await (await client.get(f"/s/{guild.id}/stats_games")).text()
        for expect in ("Guesses per member", "Games at a glance", "GRIDLOCK", "hidden until it closes",
                       "Where Cipher Shards come from", "Renames", "Fastest glitch catches", ">Games</a>"):
            assert expect in text, expect
        for g in ("decrypt", "diskcheck", "recognizer", "trivia", "glitch", "heist", "nonsense"):
            resp = await client.get(f"/s/{guild.id}/stats_games?g={g}&r=7")
            assert resp.status == 200, (g, await resp.text())
        text = await (await client.get(f"/s/{guild.id}/stats_members?member=1&r=7")).text()
        assert "Most played game" in text and "Game wins" in text
        await client.close()
        await bot.db.close()
    run(go())


async def play_rounds(db, server, day):
    """Two more rounds with their guesses kept: Decrypt 2 (closed) and Disc Check 1 (still open)."""
    await db.conn.execute("INSERT INTO word_rounds (id, server_id, day, slot, word, started_at, closed) "
                          "VALUES (2, ?, ?, '18:00', 'CIPHER', ?, 0)", (server, day, datetime.now(timezone.utc).isoformat()))
    for uid, guess in ((1, "CANDLE"), (2, "SILVER"), (1, "CIRCLE"), (1, "CIPHER")):
        await db.count_guess(2, uid, guess, guess == "CIPHER")
    await db.claim_win(2, 1, 5, 3)
    await db.disk_guess(1, 2, False, guess="<b>Blade</b>")
    await db._run("UPDATE word_rounds SET closed = 1 WHERE id = 2")
    await db._run("UPDATE trivia_rounds SET closed = 1")
    await db._run("UPDATE recognizer_rounds SET closed = 1")


def test_guess_history_keeps_the_order():
    from tests.test_web import client_for

    async def go():
        bot, guild, client, _ = await client_for()
        day = "2026-12-20"
        await seed(bot.db, guild.id, day)
        await play_rounds(bot.db, guild.id, day)
        raw = await bot.db.game_rows(guild.id, day, day)

        async def history(uid):
            mine = await bot.db.member_guess_rows(guild.id, uid, day, day)
            return {(h["game"], h["round"]): h for h in gs.guess_history(raw, mine, uid, lambda i: f"user {i}")}
        mine = await history(1)
        got = mine[("decrypt", 2)]
        assert got["answer"] == "CIPHER" and got["won"] and got["count"] == 3
        assert [(g["text"], g["right"]) for g in got["guesses"]] == [("CANDLE", False), ("CIRCLE", False), ("CIPHER", True)]
        old = mine[("decrypt", 1)]                 # from before the text was kept
        assert old["guesses"] == [] and old["count"] == 3
        pick = mine[("recognizer", 1)]
        assert pick["answer"] == "user 3" and pick["guesses"] == [{"text": "user 2", "right": False}]
        assert [(g["question"], g["text"], g["key"]) for g in mine[("trivia", 1)]["guesses"]] == [
            ("What colour is a light cycle?", "Blue", "Blue"), ("Who made the Grid?", "Flynn", "Flynn")]
        assert [g["text"] for g in (await history(2))[("decrypt", 2)]["guesses"]] == ["SILVER"]
        await client.close()
        await bot.db.close()
    run(go())


def test_player_guesses_page():
    from mcpbot import grid
    from tests.test_web import client_for, patch_roles

    async def go():
        bot, guild, client, _ = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        await seed(bot.db, guild.id, grid.local_day().isoformat())
        await play_rounds(bot.db, guild.id, grid.local_day().isoformat())
        base = f"/s/{guild.id}/stats_games"
        text = await (await client.get(base)).text()
        assert "player=1#guesses" in text and 'id="guesses"' not in text
        text = await (await client.get(f"{base}?player=1")).text()
        assert text.index("CANDLE") < text.index("CIRCLE") < text.index("CIPHER ✓")
        assert "3 guesses made before MCP kept" in text and "Who made the Grid?" in text
        text = await (await client.get(f"{base}?player=2&g=diskcheck")).text()
        assert "Blade" not in text and "6 guesses, hidden until it closes" in text      # the round is still open
        await bot.db.close_disk_round(1)
        text = await (await client.get(f"{base}?player=2&g=diskcheck")).text()
        assert "&lt;b&gt;Blade&lt;/b&gt;" in text and "<b>Blade" not in text and "Tron (1982)" in text
        assert (await client.get(f"{base}?player=nope")).status == 200
        await client.close()
        await bot.db.close()
    run(go())
