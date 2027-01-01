"""Disc Check: library, matching, hints, schedule and payouts (pure rules)."""
import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from mcpbot import diskcheck as dc
from mcpbot.grid import ZONE


def film(tmdb, title, year=2000, **kw):
    return dc.Film(tmdb_id=tmdb, title=title, year=year, image=Path(f"/x/{tmdb}.png"), **kw)


def write_film(folder: Path, tmdb, title, year=2000, png=True, **meta):
    name = f"{title} ({year}) [tmdb-{tmdb}]"
    data = {"title": title, "year": year, "tmdbId": tmdb, **meta}
    (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    if png:
        (folder / f"{name}.png").write_bytes(b"\x89PNG")


def test_load_library_needs_json_and_png(tmp_path):
    write_film(tmp_path, 1, "Tron", 1982, genres=["Science Fiction"], runtimeMinutes=96)
    write_film(tmp_path, 2, "The Abyss", 1989)
    write_film(tmp_path, 3, "No Image", 2001, png=False)
    (tmp_path / "Broken (2000) [tmdb-4].json").write_text("{not json", encoding="utf-8")
    (tmp_path / "Broken (2000) [tmdb-4].png").write_bytes(b"x")
    lib = dc.load_library(tmp_path)
    assert [f.title for f in lib] == ["The Abyss", "Tron"]      # sorted ignoring "The"
    tron = lib[1]
    assert tron.year == 1982 and tron.runtime == 96 and tron.genres == ["Science Fiction"]
    assert tron.image.name == "Tron (1982) [tmdb-1].png"
    assert dc.load_library(tmp_path / "missing") == []


def test_normalize():
    assert dc.normalize("The Lord of the Rings: The Return of the King") == "lord of the rings the return of the king"
    assert dc.normalize("Amélie") == "amelie"
    assert dc.normalize("Fast & Furious") == "fast and furious"
    assert dc.normalize("Ocean's Eleven") == "oceans 11"
    assert dc.normalize("A") == "a"
    assert dc.normalize("Ten Things") == "10 things" and dc.normalize("The One") == "1"
    assert dc.normalize("  ") == ""


def test_match_allows_typos_by_length():
    tron = film(1, "Tron: Legacy", 2010)
    assert dc.is_match("tron legacy", tron)
    assert dc.is_match("Tron Legcy", tron)                       # 10 letters -> 1 typo
    assert not dc.is_match("Trn Lgcy", tron)
    up = film(2, "Up", 2009)
    assert dc.is_match("up", up) and not dc.is_match("us", up)   # short titles must be exact
    assert not dc.is_match("", up)


def test_match_numbers_and_alternate_titles():
    ts2 = film(1, "Toy Story 2", 1999, alternate_titles=["Toy Story II"])
    assert dc.is_match("toy story 2", ts2)
    assert not dc.is_match("toy story 3", ts2)
    assert not dc.is_match("toy story", ts2)
    assert dc.is_match("Toy Story II", ts2)
    seven = film(2, "Se7en", 1995, alternate_titles=["Seven"])
    assert dc.is_match("seven", seven)
    amelie = film(3, "Amélie", 2001, original_title="Le Fabuleux Destin d'Amélie Poulain")
    assert dc.is_match("le fabuleux destin damelie poulain", amelie)


def test_first_film_title_never_wins_a_sequel_round():
    red2 = film(146216, "RED 2", 2013, alternate_titles=["RED 2: Retired, Extremely Dangerous", "RED リターンズ",
                                                         "Red II", "RED: The Legend", "赤焰战场2"])
    red = film(39514, "RED", 2010, alternate_titles=["RED: Retired, Extremely Dangerous", "레드"])
    for lib in ([red2], [red, red2]):
        assert not dc.is_match("Red", red2, lib)
        assert dc.is_match("red 2", red2, lib) and dc.is_match("Red II", red2, lib)
        assert dc.is_match("red リターンズ", red2, lib)                  # the Japanese title itself still counts
    assert dc.is_match("red", red, [red, red2]) and not dc.is_match("red 2", red, [red, red2])
    scary = film(3, "Scary Movie 5", 2013, alternate_titles=["Scary MoVie"])
    assert not dc.is_match("Scary Movie", scary) and dc.is_match("scary movie 5", scary)
    part = film(4, "Back to the Future Part II", 1989, alternate_titles=["Back to the Future", "Back to the Future 2"])
    assert not dc.is_match("back to the future", part) and dc.is_match("back to the future 2", part)
    assert dc.is_match("1917", film(5, "1917", 2019)) and dc.is_match("se7en", film(6, "Seven", 1995,
                                                                                   alternate_titles=["Se7en"]))


def test_roman_numerals_are_numbers():
    mi2 = film(1, "Mission: Impossible II", 2000)
    assert dc.is_match("mission impossible 2", mi2)
    assert not dc.is_match("mission impossible", mi2) and not dc.is_match("mission impossible iii", mi2)
    assert dc.normalize("Rocky V") == "rocky 5" and dc.normalize("V for Vendetta") == "v for vendetta"
    assert dc.normalize("X") == "x"


def test_hint_rows():
    rows = dc.hint_rows(12, "spread", None, [2, 3, 4, 8])
    assert [r[1] for r in rows] == ["At the start", "2 h in", "4 h in", "6 h in", "10 h in"]
    assert [r[3] for r in rows] == [1, 2, 3, 4, 8] and "actor" in rows[2][2]
    late = dc.hint_rows(6, "fixed", "30,90,300,400", [2, 3, 4, 8])
    assert late[1][1] == "30 min in" and late[4][1].startswith("Won't post") and late[4][3] == 0


def test_closer_film_in_library_wins():
    alien, aliens = film(1, "Alien", 1979), film(2, "Aliens", 1986)
    lib = [alien, aliens]
    assert dc.is_match("aliens", aliens, lib)
    assert not dc.is_match("aliens", alien, lib)     # exact match for the other film
    assert dc.is_match("alien", alien, lib)
    assert not dc.is_match("aliens", alien, [alien])  # 5 letters: no typos allowed
    predator = film(3, "Predator", 1987)
    assert dc.is_match("predators", predator, [predator])          # alone in the library, one typo is fine
    assert not dc.is_match("predators", predator, [predator, film(4, "Predators", 2010)])


def test_hints():
    f = film(1, "10 Things I Hate About You", 1999, genres=["Comedy", "Romance", "Drama", "Teen"], runtime=97,
             certification="PG-13", studio="Touchstone",
             cast=["Heath Ledger", "Julia Stiles", "Joseph Gordon-Levitt", "Larisa Oleynik"])
    assert dc.hint_text(f, 1) == "Studio: Touchstone"
    assert dc.hint_text(f, 2) == "Supporting actor: Joseph Gordon-Levitt"
    assert dc.hint_text(f, 3) == "Starring Heath Ledger"
    assert dc.hint_text(f, 4) == "`1_ T_____ I H___ A____ Y__`"
    assert dc.year_text(f) == "1999" and dc.genres_text(f) == "Comedy, Romance, Drama"
    f.collection = "Teen Classics Collection"
    assert dc.hint_text(f, 1) == "Studio: Touchstone"          # the series would give the title away
    f.cast = ["Heath Ledger", "Julia Stiles"]
    assert dc.hint_text(f, 2) == "Supporting actor: Julia Stiles"
    f.cast = ["Heath Ledger"]
    assert dc.hint_text(f, 2) == "No supporting actor on file" and dc.hint_text(f, 3) == "Starring Heath Ledger"
    bare = film(2, "Mystery", None)
    assert dc.hint_text(bare, 1) == "No studio on file" and dc.hint_text(bare, 3) == "No cast on file"
    assert dc.year_text(bare) == "Unknown" and dc.genres_text(None) == "Unknown"
    assert dc.title_pattern("Spider-Man: No Way Home") == "S_____-___: N_ W__ H___"


def test_cast_loads_from_json(tmp_path):
    write_film(tmp_path, 1, "Tron", 1982, cast=["Jeff Bridges", " ", "Bruce Boxleitner"])
    assert dc.load_library(tmp_path)[0].cast == ["Jeff Bridges", "Bruce Boxleitner"]


def test_hint_plans():
    assert dc.hint_minutes(12) == [120, 240, 360, 600]
    assert dc.hint_minutes(3) == [30, 60, 90, 150]
    assert dc.hint_plan(12) == [120, 240, 360, 600]
    assert dc.hint_plan(6, "fixed", "30,90,300,400") == [30, 90, 300]          # 400 min is after a 6 h close
    assert dc.hint_plan(12, "fixed", "junk") == [120, 240, 360, 600]
    assert dc.parse_hint_times("600,120,240,360") == [120, 240, 360, 600]
    assert dc.load_plan(None, 3) == [30, 60, 90, 150] and dc.load_plan("", 3) == []
    assert dc.load_plan(dc.store_plan([90, 200]), 12) == [90, 200]
    assert dc.hours_phrase([120, 240, 360, 600]) == "2, 4, 6 and 10 hours"
    assert dc.hours_phrase([30, 60, 90, 150]) == "30 min, 1 h, 1 h 30 min and 2 h 30 min"
    assert dc.hours_phrase([15, 30, 45, 50]) == "15, 30, 45 and 50 minutes"
    assert dc.hours_phrase([90, 180]) == "1 h 30 min and 3 h"
    assert dc.hours_phrase([]).startswith("never")
    assert dc.parse_clock("2:30") == 150 and dc.parse_clock("4") == 240 and dc.clock_text(705) == "11:45"
    start = datetime(2026, 12, 18, 19, 0, tzinfo=ZONE)
    plan = dc.hint_minutes(12)
    assert dc.hints_due(start, start + timedelta(minutes=119), plan) == 0
    assert dc.hints_due(start, start + timedelta(hours=6), plan) == 3
    assert dc.hints_due(start, start + timedelta(hours=11), plan) == 4


def test_slots_parse_and_format():
    rows = dc.parse_slots("4@19:00 -6@15:00 junk 4@19:00 2@25:00 0@09:30")
    assert rows == [(0, "09:30", True), (4, "19:00", True), (6, "15:00", False)]
    assert dc.format_slots(rows) == "0@09:30 4@19:00 -6@15:00"
    assert dc.active_slots("4@19:00 -6@15:00") == [(4, "19:00")]
    assert dc.slot_label(4, "19:00") == "Friday 7:00 PM"
    assert dc.slot_label(0, "00:05") == "Monday 12:05 AM"


def test_slot_due_and_next_start():
    slots = "4@19:00 4@08:00"       # Fridays twice
    friday = datetime(2026, 12, 18, 19, 10, tzinfo=ZONE)
    assert dc.slot_due(slots, friday, ZONE) == (date(2026, 12, 18), "4@19:00", friday.replace(minute=0))
    assert dc.slot_due(slots, friday.replace(minute=45), ZONE) is None          # missed by over 30 min
    assert dc.slot_due(slots, friday - timedelta(days=1), ZONE) is None
    assert dc.next_start(slots, friday, ZONE) == datetime(2026, 12, 25, 8, 0, tzinfo=ZONE)
    assert dc.next_start(slots, friday.replace(hour=7), ZONE) == friday.replace(hour=8, minute=0)
    assert dc.next_start("", friday, ZONE) is None


def test_pick_film_cycles_and_skips():
    lib = [film(1, "Tron"), film(2, "Alien"), film(3, "Up")]
    picks = {dc.pick_film(lib, [1, 2], rng=random.Random(i)).tmdb_id for i in range(20)}
    assert picks == {3}
    picks = {dc.pick_film(lib, [1, 2, 3], rng=random.Random(i)).tmdb_id for i in range(40)}
    assert picks == {1, 2, 3}                       # everything used: the cycle starts over
    picks = {dc.pick_film(lib, [], ["tron", "Alien (2000)"], random.Random(i)).tmdb_id for i in range(20)}
    assert picks == {3}
    assert dc.pick_film(lib, [], ["3", "Tron", "alien"]) is None
    assert dc.skip_list(" Tron \n\n Up ") == ["Tron", "Up"]


def test_ranking_and_amounts():
    rows = [(10, 3, "2026-12-18T20:00"), (11, 2, "2026-12-18T21:00"), (12, 3, "2026-12-18T19:30")]
    assert [u for u, _, _ in dc.ranking(rows)] == [11, 12, 10]
    amounts = dc.parse_amounts("5,4,3,1", dc.DEFAULT_SHARDS)
    assert [dc.place_amount(amounts, p) for p in range(6)] == [5, 4, 3, 1, 1, 1]
    assert dc.parse_amounts("bad", dc.DEFAULT_ENERGY) == [20, 15, 15, 10]
    assert dc.parse_amounts("1,2", dc.DEFAULT_SHARDS) == [5, 4, 3, 1]


def test_results_lines():
    assert dc.results_lines([], 1, 10) == ["Nobody identified the film this time."]
    placed = [(1, 2, 2, 10, 20), (2, 3, 3, 4, 15), (3, 8, 1, 3, 15), (4, 5, 5, 1, 10), (5, 9, 9, 2, 10)]
    lines = dc.results_lines(placed, 1, 10)
    assert lines[0] == "🥇 <@1> in 2 guesses: **10** Cipher Shards and 20 Energy"
    assert lines[2].startswith("🥉 <@3> scored 8 in 1 guess:")
    assert "**2** more programs" in lines[3]
    assert len(dc.results_lines(placed[:1], 1, 10)) == 1
    assert "XP" not in " ".join(lines)


def test_guess_multipliers():
    assert dc.parse_weights("2,3,4,8") == [2, 3, 4, 8]
    assert dc.parse_weights(" 1, 1,2 ,5") == [1, 1, 2, 5]
    assert dc.parse_weights("2,3") == [2, 3, 4, 8] and dc.parse_weights("0,3,4,8") == [2, 3, 4, 8]
    assert dc.parse_weights("x") == [2, 3, 4, 8]
    assert dc.parse_weights(None) == [1, 1, 1, 1]                 # rounds from before multipliers
    w = [2, 3, 4, 8]
    assert [dc.guess_weight(w, n) for n in range(6)] == [1, 2, 3, 4, 8, 8]
    assert dc.weights_phrase(w) == "2 after hint 1, 3 after hint 2, 4 after hint 3 and 8 after hint 4"
    assert dc.weights_phrase(w, 2) == "2 after hint 1 and 3 after hint 2"   # a round that only posts 2 hints
    assert dc.weights_phrase([1, 1, 1, 1]) == "still 1 (no multipliers)"
    assert dc.score_text(3, 3) == "3 guesses" and dc.score_text(9, 2) == "2 guesses, a score of 9"


# ---- the cog --------------------------------------------------------------------------------------------------------
from datetime import timezone  # noqa: E402

from mcpbot.cogs import diskcheck as cog  # noqa: E402
from tests.fakes import run  # noqa: E402
from tests.test_decrypt import interaction  # noqa: E402
from tests.test_gamechannel import temp_setup  # noqa: E402
from tests.test_games import local, setup, QuizChannel  # noqa: E402


async def game(tmp_path, temp=True):
    if temp:
        bot, guild, games, news, made = await temp_setup("diskcheck")
    else:
        bot, guild, games = await setup(QuizChannel)
        news, made = None, []
        await bot.db.set_setting(guild.id, "diskcheck_enabled", 1)
    write_film(tmp_path, 333371, "10 Cloverfield Lane", 2016, genres=["Thriller"], runtimeMinutes=103,
               certification="PG-13", studio="Bad Robot")
    game_cog = cog.DiskCheck(bot)
    game_cog.folder = tmp_path
    return bot, guild, games, news, made, game_cog


def guess(game_cog, guild, member, round_id, text, now):
    game_cog.cooldowns.clear()
    act = interaction(guild, member)
    return act, game_cog.handle_guess(act, round_id, text, now=now)


def test_disk_check_is_off_by_default(tmp_path):
    async def go():
        bot, guild, games = await setup(QuizChannel)
        settings = await bot.db.get_settings(guild.id)
        assert settings["diskcheck_enabled"] == 0
        assert settings["diskcheck_slots"] == "4@19:00" and settings["diskcheck_hours"] == 12
        game_cog = cog.DiskCheck(bot)
        game_cog.folder = tmp_path
        await game_cog.tick(guild, now=local(2026, 12, 18, 19, 1).astimezone(timezone.utc))
        assert await bot.db.recent_disk_rounds(guild.id) == []
        assert "empty" in await game_cog.run_now(guild)
    run(go())


def test_round_runs_in_its_own_channel_and_pays_by_fewest_guesses(tmp_path):
    async def go():
        bot, guild, games, news, made, game_cog = await game(tmp_path)
        db = bot.db
        start = local(2026, 12, 18, 19, 1).astimezone(timezone.utc)
        await game_cog.tick(guild, now=start - timedelta(hours=1))           # Thursday 6 PM: nothing yet
        assert not made
        await game_cog.tick(guild, now=start)
        await game_cog.tick(guild, now=start + timedelta(minutes=5))         # the same slot never starts twice
        rows = await db.recent_disk_rounds(guild.id)
        assert len(rows) == 1 and len(made) == 1 and made[0].name == "disc-check"
        row = rows[0]
        assert row["slot"] == "4@19:00" and row["temp_channel"] == 1 and row["title"] == "10 Cloverfield Lane"
        post = made[0].messages[row["message_id"]]
        assert post.embed.title == "💿 Disc Check" and post.embed.image.url == "attachment://barcode.png"
        assert "<#80>" in str(post.embed.fields)                             # winners revealed in #announcements
        fields = {f.name: f.value for f in post.embed.fields}
        assert fields["Year"] == "2016" and fields["Genre"] == "Thriller"     # on the post from the start
        assert row["hint_minutes"] == "120,240,360,600"

        # 1st (2 guesses), 2nd and 3rd (3 guesses each, earlier lock-in first), 4th, and a member who never got it
        a, b, c, d, e = (guild.add_member(i) for i in (11, 12, 13, 14, 15))
        await db.ensure_member(guild.id, 11, rank=5)                        # x3 multiplier
        t = start + timedelta(minutes=10)
        for member, texts in ((a, ["Cloverfield", "10 cloverfield lane"]),
                              (c, ["x", "y", "Ten Cloverfield Lane"]),
                              (b, ["x", "y", "10 Cloverfeld Lane"]),
                              (d, ["a", "b", "c", "d", "10 Cloverfield Lane"]),
                              (e, ["Cloverfield"])):
            for text in texts:
                act, call = guess(game_cog, guild, member, row["id"], text, t)
                await call
            t += timedelta(minutes=1)
        assert "after 2 guesses" in act_text(await guess_reply(game_cog, guild, a, row["id"], t))
        assert not news.messages                                             # nothing public until it closes

        await game_cog.tick(guild, now=start + timedelta(hours=2, minutes=1))
        assert (await db.get_disk_round(row["id"]))["hints_revealed"] == 1
        assert any(isinstance(s, str) and s.startswith("💡 **Hint 1**") and "Studio: " in s
                   for s in made[0].sent)
        await game_cog.tick(guild, now=start + timedelta(hours=10, minutes=1))
        assert (await db.get_disk_round(row["id"]))["hints_revealed"] == 4

        await game_cog.tick(guild, now=start + timedelta(hours=12, minutes=1))
        assert made[0].gone
        result = next(iter(news.messages.values())).embed
        assert "**10 Cloverfield Lane (2016)**" in result.description
        assert result.description.index("<@11>") < result.description.index("<@13>") < \
            result.description.index("<@12>")
        assert "**1** more program" in result.description and "<@15>" not in result.description
        paid = {p["user_id"]: (p["place"], p["shards"], p["energy"]) for p in await db.disk_guesses(row["id"])}
        assert paid[11] == (1, 15, 20)      # 5 × x3
        assert paid[13] == (2, 4, 15) and paid[12] == (3, 3, 15) and paid[14] == (4, 1, 10)
        assert paid[15] == (None, 0, 0)
        assert (await db.get_member(guild.id, 11))["game_wins"] == 1
        assert (await db.get_member(guild.id, 12))["game_wins"] == 0
        assert "XP" not in result.description
    run(go())


async def guess_reply(game_cog, guild, member, round_id, now):
    act = interaction(guild, member)
    await game_cog.handle_guess(act, round_id, "anything", now=now)
    return act


def act_text(act):
    return act.response.sent[-1]


def test_wrong_guesses_cooldown_and_closed_round(tmp_path):
    async def go():
        bot, guild, games, news, made, game_cog = await game(tmp_path, temp=False)
        assert (await game_cog.run_now(guild)).startswith("Disc Check started in #games")
        row = (await bot.db.recent_disk_rounds(guild.id))[0]
        now = datetime.fromisoformat(row["started_at"]) + timedelta(minutes=1)
        member = guild.add_member(20)
        act, call = guess(game_cog, guild, member, row["id"], "Cloverfield", now)
        await call
        assert act_text(act).startswith("❌ No match for `Cloverfield`. That's 1 guess so far")
        act = interaction(guild, member)
        await game_cog.handle_guess(act, row["id"], "10 Cloverfield Lane", now=now)      # still recharging
        assert "recharging" in act_text(act)
        press = interaction(guild, member, row["message_id"])
        await game_cog.open_guess(press, now=now)
        assert "recharging" in act_text(press)
        game_cog.cooldowns.clear()
        await game_cog.open_guess(press, now=now)
        assert isinstance(press.response.modal, cog.ScanModal)

        await game_cog.tick(guild, now=datetime.fromisoformat(row["closes_at"]) + timedelta(minutes=1))
        closed = games.messages[row["message_id"]]
        assert closed.embed.title == "💿 Disc Check: scan ended"
        result = [m for m in games.messages.values() if m.id != row["message_id"]][0]
        assert "Nobody identified the film" in result.embed.description
        late = interaction(guild, member, row["message_id"])
        await game_cog.open_guess(late)
        assert act_text(late) == "This scan has ended."
    run(go())


def test_set_hint_times_are_kept_by_the_round(tmp_path):
    async def go():
        bot, guild, games, news, made, game_cog = await game(tmp_path, temp=False)
        await bot.db.set_setting(guild.id, "diskcheck_hint_mode", "fixed")
        await bot.db.set_setting(guild.id, "diskcheck_hint_times", "30,60,90,800")       # 800 min is after the close
        await game_cog.run_now(guild)
        row = (await bot.db.recent_disk_rounds(guild.id))[0]
        assert row["hint_minutes"] == "30,60,90"
        post = games.messages[row["message_id"]]
        assert "Hints post here after 30 min, 1 h and 1 h 30 min." in str(post.embed.fields)
        await bot.db.set_setting(guild.id, "diskcheck_hint_mode", "spread")             # a running round keeps its plan
        start = datetime.fromisoformat(row["started_at"])
        await game_cog.tick(guild, now=start + timedelta(minutes=61))
        assert (await bot.db.get_disk_round(row["id"]))["hints_revealed"] == 2
        await game_cog.tick(guild, now=start + timedelta(hours=11))
        assert (await bot.db.get_disk_round(row["id"]))["hints_revealed"] == 3
    run(go())


def test_guesses_after_hints_count_more(tmp_path):
    async def go():
        bot, guild, games, news, made, game_cog = await game(tmp_path, temp=False)
        await game_cog.run_now(guild)
        db = bot.db
        row = (await db.recent_disk_rounds(guild.id))[0]
        assert row["guess_weights"] == "2,3,4,8"
        post = games.messages[row["message_id"]]
        text = str(post.embed.fields)
        assert "then 2 after hint 1, 3 after hint 2, 4 after hint 3 and 8 after hint 4" in text
        assert "then each guess counts as 2" in text
        start = datetime.fromisoformat(row["started_at"])
        early, waiter, mid = guild.add_member(31), guild.add_member(32), guild.add_member(33)
        for text, t in (("a", 1), ("b", 2), ("10 Cloverfield Lane", 3)):         # 3 guesses before any hint
            game_cog.cooldowns.clear()
            act, call = guess(game_cog, guild, early, row["id"], text, start + timedelta(minutes=t))
            await call
        game_cog.cooldowns.clear()
        act, call = guess(game_cog, guild, mid, row["id"], "nope", start + timedelta(minutes=5))   # 1 before hints
        await call
        await game_cog.tick(guild, now=start + timedelta(hours=2, minutes=1))
        assert any(isinstance(s, str) and s.startswith("💡 **Hint 1**") and "each guess counts as 2" in s
                   for s in games.sent)
        assert "Now each guess counts as 2." in str(games.messages[row["message_id"]].embed.fields)
        game_cog.cooldowns.clear()
        act, call = guess(game_cog, guild, mid, row["id"], "10 Cloverfield Lane", start + timedelta(hours=2, minutes=2))
        await call
        assert "locked in after 2 guesses, a score of 3. That guess counted as 2." in act_text(act)
        await game_cog.tick(guild, now=start + timedelta(hours=10, minutes=1))
        game_cog.cooldowns.clear()
        act, call = guess(game_cog, guild, waiter, row["id"], "10 Cloverfield Lane", start + timedelta(hours=10, minutes=2))
        await call
        assert "1 guess, a score of 8" in act_text(act)
        scores = {p["user_id"]: (p["guesses"], p["score"]) for p in await db.disk_guesses(row["id"])}
        assert scores == {31: (3, 3), 32: (1, 8), 33: (2, 3)}
        await game_cog.tick(guild, now=datetime.fromisoformat(row["closes_at"]) + timedelta(minutes=1))
        places = {p["user_id"]: p["place"] for p in await db.disk_guesses(row["id"])}
        assert places == {31: 1, 33: 2, 32: 3}          # 31 and 33 tie on 3: 31 locked in first
        result = [m for m in games.messages.values()
                  if m.embed is not None and m.embed.title == "💿 Disc Check: disc identified"][0].embed.description
        assert "🥉 <@32> scored 8 in 1 guess" in result and "🥈 <@33> scored 3 in 2 guesses" in result
    run(go())
