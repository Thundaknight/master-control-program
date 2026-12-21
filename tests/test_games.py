"""Glitch Hunt, Energy Surge, Data Heist, Recognizer Patrol and the Cipher Streak."""
import random
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from mcpbot import decrypt, glitch, grid, heist, recognizer, surge
from mcpbot.cogs import decrypt as decrypt_cog
from mcpbot.cogs import glitch as glitch_cog
from mcpbot.cogs import heist as heist_cog
from mcpbot.cogs import recognizer as recognizer_cog
from mcpbot.cogs import surge as surge_cog
from tests.fakes import mapped_guild, make_bot, run
from tests.test_decrypt import GameChannel, interaction


class QuizChannel(GameChannel):
    async def fetch_message(self, id):
        msg = self.messages[id]
        msg.embeds = [msg.embed]
        return msg


async def setup(channel_cls=GameChannel):
    bot = await make_bot()
    guild = await mapped_guild(bot)
    channel = guild.add_channel(channel_cls(60, "games"))
    await bot.db.get_settings(guild.id)
    await bot.db.set_setting(guild.id, "game_channel_id", 60)
    bot.get_guild = lambda gid: guild
    return bot, guild, channel


def local(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=grid.ZONE)


# ---- Glitch Hunt ---------------------------------------------------------------------------------------
def test_glitch_times_stay_in_the_window_and_apart():
    day = date(2026, 12, 15)
    for seed in range(200):
        times = glitch.spawn_times(day, grid.ZONE, 3, 10, 22, random.Random(seed))
        assert len(times) == 3 and times == sorted(times)
        for t in times:
            assert local(2026, 12, 15, 10) <= t < local(2026, 12, 15, 22)
        gaps = [(b - a).total_seconds() / 60 for a, b in zip(times, times[1:])]
        assert all(g >= glitch.MIN_GAP_MINUTES for g in gaps)
    later = glitch.spawn_times(day, grid.ZONE, 2, 10, 22, random.Random(1), after=local(2026, 12, 15, 21, 30))
    assert len(later) == 1 and later[0] > local(2026, 12, 15, 21, 30)      # only one fits in the last 30 minutes
    assert glitch.spawn_times(day, grid.ZONE, 2, 10, 22, after=local(2026, 12, 15, 23)) == []
    assert glitch.spawn_times(day, grid.ZONE, 2, 22, 10) == []
    assert glitch.pick_channel([], 60) == 60 and glitch.pick_channel([5], 60) == 5
    assert all(3 <= glitch.reward(3, 8, random.Random(i)) <= 8 for i in range(50))


def test_glitch_daily_count_is_random_in_the_range_or_fixed():
    counts = {glitch.daily_count(0, 3, random.Random(i)) for i in range(200)}
    assert counts == {0, 1, 2, 3}
    assert {glitch.daily_count(2, 0, random.Random(i)) for i in range(50)} == {2}     # max 0 = always the min
    assert {glitch.daily_count(4, 2, random.Random(i)) for i in range(50)} == {4}     # max below min = the min
    assert glitch.daily_count(3, 3) == 3 and glitch.daily_count(0, 0) == 0
    assert glitch.daily_count(5, 50, random.Random(1)) <= glitch.MAX_PER_DAY


def test_glitch_day_draws_a_random_count_between_the_settings():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "glitch_enabled", 1)
        await db.set_setting(guild.id, "glitch_per_day", 0)
        await db.set_setting(guild.id, "glitch_max_per_day", 3)
        hunt = glitch_cog.GlitchHunt(bot)
        seen = set()
        for i in range(12):
            morning = local(2026, 12, 1 + i, 8).astimezone(timezone.utc)
            settings = await db.get_settings(guild.id)
            seen.add(await hunt.draw_day(guild, settings, morning, random.Random(i)))
        assert seen <= {0, 1, 2, 3} and len(seen) > 1
        await db.set_setting(guild.id, "glitch_per_day", 2)
        await db.set_setting(guild.id, "glitch_max_per_day", 0)            # max 0: always the fewest
        settings = await db.get_settings(guild.id)
        assert await hunt.draw_day(guild, settings, local(2026, 12, 20, 8).astimezone(timezone.utc)) == 2
        await db.close()
    run(go())


def test_glitch_posts_is_captured_once_and_pays():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "glitch_enabled", 1)
        hunt = glitch_cog.GlitchHunt(bot)
        morning = local(2026, 12, 15, 8).astimezone(timezone.utc)
        await hunt.tick(guild, now=morning, rng=random.Random(3))
        upcoming = await db.upcoming_glitches(guild.id)
        assert len(upcoming) == 2 and not channel.messages
        await hunt.tick(guild, now=morning + timedelta(minutes=5))
        assert len(await db.upcoming_glitches(guild.id)) == 2            # drawn once a day only

        at = datetime.fromisoformat(upcoming[0]["spawn_at"])
        await hunt.tick(guild, now=at)
        row = await db.get_glitch(upcoming[0]["id"])
        assert row["message_id"] in channel.messages and row["channel_id"] == 60
        assert "Glitch detected" in channel.messages[row["message_id"]].embed.title

        a, b = guild.add_member(7), guild.add_member(8)
        click = interaction(guild, a, row["message_id"])
        await hunt.capture(click, now=at + timedelta(minutes=1))
        assert "Captured" in click.response.sent[0]
        late = interaction(guild, b, row["message_id"])
        await hunt.capture(late, now=at + timedelta(minutes=1))
        assert "gone" in late.response.sent[0]
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == row["reward"]
        post = channel.messages[row["message_id"]]
        assert "captured" in post.embed.title and post.view.children[0].disabled

        # The second one fades if nobody presses it.
        at2 = datetime.fromisoformat(upcoming[1]["spawn_at"])
        await hunt.tick(guild, now=at2)
        await hunt.tick(guild, now=at2 + timedelta(minutes=11))
        second = await db.get_glitch(upcoming[1]["id"])
        assert second["ended"] == 1 and second["winner_id"] is None
        assert "faded" in channel.messages[second["message_id"]].embed.title
        await db.close()
    run(go())


def test_glitch_uses_the_admin_channel_list_and_skips_missed_ones():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        other = guild.add_channel(GameChannel(61, "lounge"))
        await db.set_channel_flag(guild.id, 61, "glitch_spawn", True)
        await db.set_setting(guild.id, "glitch_enabled", 1)
        hunt = glitch_cog.GlitchHunt(bot)
        morning = local(2026, 12, 15, 8).astimezone(timezone.utc)
        await hunt.tick(guild, now=morning, rng=random.Random(5))
        first, second = await db.upcoming_glitches(guild.id)
        await hunt.tick(guild, now=datetime.fromisoformat(first["spawn_at"]))
        assert len(other.messages) == 1 and not channel.messages
        # The bot was down for the second: it's skipped, not posted late.
        await hunt.tick(guild, now=datetime.fromisoformat(second["spawn_at"]) + timedelta(minutes=30))
        assert (await db.get_glitch(second["id"]))["ended"] == 1 and len(other.sent) == 1    # never posted
        await db.close()
    run(go())


# ---- Energy Surge ----------------------------------------------------------------------------------------
def test_surge_rules():
    assert surge.kind_for_week("messages", date(2026, 12, 14)) == "messages"
    kinds = {surge.kind_for_week("alternate", date(2026, 12, 14) + timedelta(days=7 * i)) for i in range(2)}
    assert kinds == {"messages", "voice"}
    assert surge.target_for("voice", 500, 40) == 2400 and surge.target_for("messages", 500, 40) == 500
    assert surge.amount_text("voice", 90) == "1.5 voice hours" and surge.amount_text("voice", 60) == "1 voice hour"
    assert surge.amount_text("messages", 1) == "1 message"
    assert surge.bar(250, 500, 10) == "▰▰▰▰▰▱▱▱▱▱" and surge.bar(900, 500, 4) == "▰▰▰▰"
    assert surge.eligible({1: 25, 2: 5, 3: 20}, 20) == [1, 3]
    assert surge.week_label(date(2026, 12, 28)) == "Dec 28 to Jan 3"


def test_surge_posts_tracks_and_pays_the_active_members():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "surge_enabled", 1)
        await db.set_setting(guild.id, "surge_kind", "messages")
        await db.set_setting(guild.id, "surge_messages", 10)
        cog = surge_cog.EnergySurge(bot)
        await cog.tick(guild, now=local(2026, 12, 14, 8).astimezone(timezone.utc))
        assert not channel.messages                                      # not before Monday 9 AM
        await cog.tick(guild, now=local(2026, 12, 14, 9, 5).astimezone(timezone.utc))
        row = await db.surge_for_week(guild.id, "2026-12-14")
        assert row["kind"] == "messages" and row["target"] == 10 and row["message_id"] in channel.messages

        for uid in (7, 8, 9):
            guild.add_member(uid)
        await db.add_activity(guild.id, 7, 60, "2026-12-15", messages=8, energy=24)
        await db.add_activity(guild.id, 8, 60, "2026-12-16", messages=2, energy=6)       # below 20 Energy
        await db.add_activity(guild.id, 9, 60, "2026-12-21", messages=50, energy=150)    # next week
        await cog.tick(guild, now=local(2026, 12, 16, 12).astimezone(timezone.utc))
        row = await db.get_surge(row["id"])
        assert row["hit_at"] is not None
        assert "goal reached" in channel.messages[row["message_id"]].embed.title
        assert any(getattr(m, "title", "") == "⚡ Surge goal reached!" for m in channel.sent)

        await cog.tick(guild, now=local(2026, 12, 20, 23, 55).astimezone(timezone.utc))
        assert (await db.get_surge(row["id"]))["closed"] == 0                # still running late Sunday
        await cog.tick(guild, now=local(2026, 12, 21, 0, 5).astimezone(timezone.utc))
        row = await db.get_surge(row["id"])
        assert row["closed"] == 1 and row["paid_count"] == 1                 # paid right when the surge ends
        assert await db.surge_for_week(guild.id, "2026-12-21") is None      # next one still waits for 9 AM
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 10
        assert (await db.get_member(guild.id, 8))["cipher_shards"] == 0
        assert (await db.get_member(guild.id, 9))["cipher_shards"] == 0
        assert "complete" in channel.messages[row["message_id"]].embed.title
        await cog.tick(guild, now=local(2026, 12, 21, 9, 5).astimezone(timezone.utc))
        assert await db.surge_for_week(guild.id, "2026-12-21") is not None    # the next week's surge posted
        await db.close()
    run(go())


# ---- Data Heist -------------------------------------------------------------------------------------------
def test_heist_how_it_works_wording():
    crack = datetime(2026, 12, 18, 18, tzinfo=grid.ZONE)
    text = heist.how_it_works(50, 40, 5, 80, 150, "lose", crack)
    assert "to charge the overload, up to 50 each" in text and "If the overload works" in text
    assert "consumes all the Ciphers and the whole vault is lost" in text
    assert "half the vault carries over" in heist.how_it_works(50, 40, 5, 80, 150, "half", crack)


def test_heist_rules():
    assert heist.chance(0, 40, 5, 80) == 0
    assert [heist.chance(n, 40, 5, 80) for n in (1, 4, 8, 20)] == [45, 60, 80, 80]
    shares = heist.payouts({1: 10, 2: 20, 3: 5}, 45, 150)
    assert sum(shares.values()) == 67 and shares[2] > shares[1] > shares[3]
    assert heist.payouts({}, 10, 150) == {}
    assert heist.carry_after_fail(41, "lose") == 0
    assert heist.carry_after_fail(41, "half") == 20 and heist.carry_after_fail(41, "keep") == 41
    assert heist.stake_problem(5, 48, 50, 100).startswith("You can add at most **2**")
    assert heist.stake_problem(5, 0, 50, 3).startswith("You only have **3**")
    assert heist.stake_problem(0, 0, 50, 3)
    assert heist.stake_problem(5, 0, 50, 10) is None
    assert heist.parse_amount(" 1,000 ") == 1000 and heist.parse_amount("ten") is None
    assert heist.crack_at(date(2026, 12, 14), 18, grid.ZONE) == local(2026, 12, 18, 18)


def test_heist_stakes_crack_and_pay():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "heist_enabled", 1)
        cog = heist_cog.DataHeist(bot)
        monday = local(2026, 12, 14, 9, 5).astimezone(timezone.utc)
        await cog.tick(guild, now=monday)
        row = await db.heist_for_week(guild.id, "2026-12-14")
        assert row["seed"] == 10 and row["message_id"] in channel.messages

        a, b = guild.add_member(7), guild.add_member(8)
        await db.change_shards(guild.id, 7, 40, "test")
        await db.change_shards(guild.id, 8, 20, "test")
        orig = heist_cog.utcnow
        heist_cog.utcnow = lambda: monday + timedelta(hours=1)
        try:
            click = interaction(guild, a, row["message_id"])
            await cog.open_stake(click)
            assert click.response.modal is not None
            for who, amount in ((a, "30"), (b, "10"), (a, "25")):
                await cog.add_stake(interaction(guild, who, row["message_id"]), row["id"], amount)
        finally:
            heist_cog.utcnow = orig
        assert await db.heist_stakes(row["id"]) == {7: 30, 8: 10}                # the 25 would pass the 50 cap
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 10
        post = channel.messages[row["message_id"]].embed
        assert next(f.value for f in post.fields if f.name == "Vault") == "**50** Cipher Shards"
        assert next(f.value for f in post.fields if f.name == "Crack chance") == "**50%**"

        # Friday 6 PM: a roll of 1 always cracks.
        await cog.tick(guild, now=local(2026, 12, 18, 18, 1).astimezone(timezone.utc),
                       rng=SimpleNamespace(randint=lambda lo, hi: 1))
        row = await db.get_heist(row["id"])
        assert row["status"] == "cracked" and row["payout_total"] == 75
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 10 + 56
        assert (await db.get_member(guild.id, 8))["cipher_shards"] == 10 + 19
        assert channel.messages[row["message_id"]].view.children[0].disabled
        assert "cracked" in channel.sent[-1].title
        await db.close()
    run(go())


def test_failed_heist_loses_the_vault_by_default():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "heist_enabled", 1)
        cog = heist_cog.DataHeist(bot)
        await cog.tick(guild, now=local(2026, 12, 14, 9, 5).astimezone(timezone.utc))
        row = await db.heist_for_week(guild.id, "2026-12-14")
        guild.add_member(7)
        await db.change_shards(guild.id, 7, 20, "test")
        assert await db.add_stake(guild.id, row["id"], 7, 20, 50) == 20
        await cog.tick(guild, now=local(2026, 12, 18, 18, 1).astimezone(timezone.utc),
                       rng=SimpleNamespace(randint=lambda lo, hi: 100))
        row = await db.get_heist(row["id"])
        assert row["status"] == "failed" and row["carry_out"] == 0
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 0
        await cog.tick(guild, now=local(2026, 12, 21, 9, 5).astimezone(timezone.utc))
        nxt = await db.heist_for_week(guild.id, "2026-12-21")
        assert nxt["carry_in"] == 0 and nxt["seed"] == 10
        await db.close()
    run(go())


# ---- Recognizer Patrol ----------------------------------------------------------------------------------------
def test_recognizer_sent_shows_month_only():
    # Midnight UTC on Nov 1 is still October 31 in Pacific time.
    assert recognizer.sent_month(datetime(2026, 11, 1, 3, tzinfo=timezone.utc)) == "October 2026"
    closes = datetime(2026, 12, 17, 6, tzinfo=timezone.utc)
    embed = recognizer_cog.quiz_embed("that boss fight was absolutely wild", datetime(2026, 10, 1, 20, tzinfo=timezone.utc),
                                      3, 2, closes)
    text = embed.description + "".join(f.value for f in embed.fields)
    assert "October 2026" in text and ":D>" not in text and "October 1" not in text


def test_recognizer_rules():
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    old = now - timedelta(days=40)
    ok = dict(author_bot=False, has_files=False, created=old, now=now)
    assert recognizer.quotable("that boss fight was absolutely wild", **ok)
    assert not recognizer.quotable("lol", **ok)
    assert not recognizer.quotable("check this out https://example.com now", **ok)
    assert not recognizer.quotable("hey <@123> are you coming tonight", **ok)
    assert not recognizer.quotable("that boss fight was absolutely wild", **{**ok, "created": now - timedelta(days=3)})
    assert not recognizer.quotable("that boss fight was absolutely wild", **{**ok, "author_bot": True})
    assert not recognizer.quotable("that boss fight was absolutely wild", **ok, opted_out=True)
    assert not recognizer.quotable("!play some really loud music please", **ok)
    picks = recognizer.pick_choices(5, [1, 2, 3, 4, 5, 6], random.Random(2))
    assert len(picks) == 4 and 5 in picks and len(set(picks)) == 4
    assert recognizer.pick_choices(5, [5], random.Random(1)) == [5]
    assert recognizer.payout(True, True, 3, 2) == 5 and recognizer.payout(False, True, 3, 2) == 0
    assert recognizer.quote_block("a\nb") == "> a\n> b"


def test_recognizer_quiz_guesses_and_reveal():
    async def go():
        bot, guild, channel = await setup(QuizChannel)
        db = bot.db
        await db.set_setting(guild.id, "recognizer_enabled", 1)
        author, a, b, c = (guild.add_member(uid) for uid in (5, 6, 7, 8))
        cog = recognizer_cog.RecognizerPatrol(bot)
        source = SimpleNamespace(id=9001, content="that boss fight was absolutely wild", author=author,
                                 channel=SimpleNamespace(id=70), created_at=datetime(2026, 10, 1, tzinfo=timezone.utc))

        async def fake_find(*args, **kw):
            return source
        cog.find_message = fake_find
        start = local(2026, 12, 15, 18, 2).astimezone(timezone.utc)
        await cog.tick(guild, now=start)
        quiz = await db.quiz_for_day(guild.id, "2026-12-15")
        assert quiz["author_id"] == 5 and quiz["source_message_id"] == 9001
        assert "text" not in quiz.keys()                                     # never stored
        post = channel.messages[quiz["message_id"]]
        assert "> that boss fight was absolutely wild" in post.embed.description
        assert {int(o.value) for o in post.view.children[0].options} == set(map(int, quiz["choices"].split()))

        own = interaction(guild, author, quiz["message_id"])
        await cog.guess(own, 5, now=start)
        assert "doesn't earn Cipher Shards" in own.response.sent[0]       # the author may guess, unpaid
        assert (await db.get_member(guild.id, 5) or {"cipher_shards": 0})["cipher_shards"] == 0
        right = interaction(guild, a, quiz["message_id"])
        await cog.guess(right, 5, now=start)
        assert "**5** Cipher Shards" in right.response.sent[0]               # 3 + 2 for the first
        again = interaction(guild, a, quiz["message_id"])
        await cog.guess(again, 5, now=start)
        assert "already" in again.response.sent[0]
        second = interaction(guild, b, quiz["message_id"])
        await cog.guess(second, 5, now=start)
        assert "**3** Cipher Shards" in second.response.sent[0]
        wrong_choice = next(uid for uid in map(int, quiz["choices"].split()) if uid != 5)
        wrong = interaction(guild, c, quiz["message_id"])
        await cog.guess(wrong, wrong_choice, now=start)
        assert "Not a match" in wrong.response.sent[0]
        assert (await db.get_member(guild.id, 6))["cipher_shards"] == 5

        await cog.tick(guild, now=start + timedelta(hours=6, minutes=1))
        quiz = await db.get_quiz(quiz["id"])
        assert quiz["closed"] == 1 and quiz["first_id"] == 6
        assert "identified" in post.embed.title and post.view.children[0].disabled
        assert "<@5>" in channel.sent[-1].description and "**2** programs" in channel.sent[-1].description
        await db.close()
    run(go())


def test_every_new_game_is_off_by_default():
    async def go():
        bot, guild, channel = await setup()
        s = await bot.db.get_settings(guild.id)
        assert [s[k] for k in ("glitch_enabled", "surge_enabled", "heist_enabled", "recognizer_enabled",
                               "streak_enabled")] == [0, 0, 0, 0, 0]
        await bot.db.set_setting(guild.id, "game_enabled", 1)
        await bot.db.seed_words(guild.id, [("CIPHER", "x")])
        game = decrypt_cog.Decrypt(bot)
        await game.start_round(guild, today=date(2026, 12, 14))
        rnd = await bot.db.round_for_day(guild.id, "2026-12-14")
        post = channel.messages[rnd["message_id"]].embed
        assert "Cipher Streak" not in [f.name for f in post.fields]
        await bot.db.close()
    run(go())


def test_optout_is_kept():
    async def go():
        bot, guild, _ = await setup()
        await bot.db.set_optout(guild.id, 5, True)
        assert await bot.db.optouts(guild.id) == {5}
        await bot.db.set_optout(guild.id, 5, False)
        assert await bot.db.optouts(guild.id) == set()
        await bot.db.close()
    run(go())


# ---- Cipher Streak ----------------------------------------------------------------------------------------------
def test_streak_rules():
    monday = date(2026, 12, 14)
    solved = {(monday + timedelta(days=i)).isoformat() for i in range(3)}
    assert decrypt.streak_count(solved, monday) == 3 and not decrypt.streak_complete(solved, monday)
    assert not decrypt.streak_broken(solved, monday, monday + timedelta(days=3))
    assert decrypt.streak_broken(solved, monday, monday + timedelta(days=4))
    assert "**3 of 7**" in decrypt.streak_line(solved, monday, monday + timedelta(days=3), 10)
    assert "broken" in decrypt.streak_line(solved, monday, monday + timedelta(days=5), 10)
    week = {(monday + timedelta(days=i)).isoformat() for i in range(7)}
    assert decrypt.streak_complete(week, monday)


def test_solving_every_round_of_a_week_pays_rank_2_and_up():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "game_enabled", 1)
        await db.set_setting(guild.id, "streak_enabled", 1)
        await db.seed_words(guild.id, [("CIPHER", "x"), ("GRID", "y"), ("DISC", "z"), ("USER", "w")])
        game = decrypt_cog.Decrypt(bot)
        solver = guild.add_member(7)
        await db.ensure_member(guild.id, 7, rank=1)
        guild.add_member(8)
        await db.ensure_member(guild.id, 8, rank=3)
        await db.ensure_member(guild.id, 9, rank=5)            # left the server: not paid
        for i in range(7):
            day = date(2026, 12, 14) + timedelta(days=i)
            await game.start_round(guild, today=day)
            rnd = await db.round_for_day(guild.id, day.isoformat())
            if i == 3:
                post = channel.messages[rnd["message_id"]].embed
                assert "**3 of 7**" in next(f.value for f in post.fields if f.name == "Cipher Streak")
            game.cooldowns.clear()
            await game.handle_guess(interaction(guild, solver), rnd["id"], rnd["word"])
        assert (await db.streak_for_week(guild.id, "2026-12-14"))["paid_count"] == 1
        assert (await db.get_member(guild.id, 8))["cipher_shards"] == 10
        assert (await db.get_member(guild.id, 9))["cipher_shards"] == 0
        assert any(getattr(m, "title", "") == "🔥 Cipher Streak complete!" for m in channel.sent)
        for task in game.edit_tasks.values():
            task.cancel()
        await db.close()
    run(go())


def test_surge_schedule_rules():
    zone = grid.ZONE
    thursday_6pm = 3, 18
    # Wednesday Dec 16: the running week started Thursday Dec 10.
    assert surge.current_start(local(2026, 12, 16, 12), *thursday_6pm, zone) == date(2026, 12, 10)
    # Thursday Dec 17 before 6 PM: still last week's; from 6 PM the new week.
    assert surge.current_start(local(2026, 12, 17, 17, 59), *thursday_6pm, zone) == date(2026, 12, 10)
    assert surge.current_start(local(2026, 12, 17, 18), *thursday_6pm, zone) == date(2026, 12, 17)
    assert surge.current_start(local(2026, 12, 14, 9), 0, 9, zone) == date(2026, 12, 14)
    assert surge.schedule_text(3, 18) == "Thursday at 6 PM Pacific"
    assert [surge.hour_text(h) for h in (0, 9, 12, 23)] == ["midnight", "9 AM", "noon", "11 PM"]
    goals = surge.goals_for("both", 500, 2400)
    assert surge.goals_text(goals) == "500 messages and 40 voice hours"
    assert not surge.all_hit({"messages": 600, "voice": 2000}, goals)
    assert surge.all_hit({"messages": 500, "voice": 2400}, goals)
    assert surge.overall_percent({"messages": 500, "voice": 1200}, goals) == 50
    assert surge.kind_for_week("both", date(2026, 12, 14)) == "both"
    assert "both goals" in surge.how_it_works("both", 10, 20, date(2026, 12, 17))
    assert "by the end of Wednesday" in surge.how_it_works("voice", 10, 20, date(2026, 12, 17))
    assert "when the surge subsides" in surge.how_it_works("voice", 10, 20, date(2026, 12, 14))
    assert surge.ends_at(date(2026, 12, 14), zone) == datetime(2026, 12, 21, 0, tzinfo=zone)


def test_surge_on_a_thursday_evening_with_both_goals():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        for key, value in (("surge_enabled", 1), ("surge_kind", "both"), ("surge_messages", 10),
                           ("surge_voice_hours", 1), ("surge_start_day", 3), ("surge_hour", 18)):
            await db.set_setting(guild.id, key, value)
        cog = surge_cog.EnergySurge(bot)
        # Enabled on a Wednesday: the week that started last Thursday ends tonight, so it posts that one.
        await cog.tick(guild, now=local(2026, 12, 16, 12).astimezone(timezone.utc))
        assert (await db.surge_for_week(guild.id, "2026-12-10")) is not None
        await cog.tick(guild, now=local(2026, 12, 17, 17).astimezone(timezone.utc))     # Thursday 5 PM: too early
        assert await db.surge_for_week(guild.id, "2026-12-17") is None
        await cog.tick(guild, now=local(2026, 12, 17, 18, 5).astimezone(timezone.utc))
        row = await db.surge_for_week(guild.id, "2026-12-17")
        assert row["kind"] == "both" and row["target"] == 10 and row["voice_target"] == 60
        assert (await db.surge_for_week(guild.id, "2026-12-10"))["closed"] == 1
        post = channel.messages[row["message_id"]].embed
        assert "10 messages and 1 voice hour" in post.description
        progress = next(f.value for f in post.fields if f.name == "Progress")
        assert progress.count("%") == 2

        guild.add_member(7)
        await db.add_activity(guild.id, 7, 60, "2026-12-18", messages=12, energy=36)
        await cog.tick(guild, now=local(2026, 12, 18, 12).astimezone(timezone.utc))
        assert (await db.get_surge(row["id"]))["hit_at"] is None           # messages done, voice not yet
        await db.add_activity(guild.id, 7, 60, "2026-12-23", voice_minutes=60)
        await cog.tick(guild, now=local(2026, 12, 23, 12).astimezone(timezone.utc))
        assert (await db.get_surge(row["id"]))["hit_at"] is not None
        await cog.tick(guild, now=local(2026, 12, 24, 18, 5).astimezone(timezone.utc))
        assert (await db.get_surge(row["id"]))["paid_count"] == 1
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 10
        await db.close()
    run(go())


def test_moving_the_start_day_lets_the_running_surge_finish():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "surge_enabled", 1)
        cog = surge_cog.EnergySurge(bot)
        await cog.tick(guild, now=local(2026, 12, 14, 9, 5).astimezone(timezone.utc))        # Monday's surge
        await db.set_setting(guild.id, "surge_start_day", 3)                                  # now Thursdays
        await cog.tick(guild, now=local(2026, 12, 17, 9, 5).astimezone(timezone.utc))
        monday = await db.surge_for_week(guild.id, "2026-12-14")
        assert monday["closed"] == 0 and await db.surge_for_week(guild.id, "2026-12-17") is None
        await cog.tick(guild, now=local(2026, 12, 21, 9, 5).astimezone(timezone.utc))       # Monday's week ends
        assert (await db.get_surge(monday["id"]))["closed"] == 1
        await cog.tick(guild, now=local(2026, 12, 24, 9, 5).astimezone(timezone.utc))       # next Thursday
        assert await db.surge_for_week(guild.id, "2026-12-24") is not None
        await db.close()
    run(go())


def test_heist_open_and_crack_days_are_settings():
    assert heist.crack_at(date(2026, 12, 19), 20, grid.ZONE, open_day=5, crack_day=2, open_hour=9) == \
        local(2026, 12, 23, 20)                                 # Saturday vault, cracked Wednesday 8 PM
    assert heist.crack_at(date(2026, 12, 14), 9, grid.ZONE, open_day=0, crack_day=0, open_hour=9) == \
        local(2026, 12, 21, 9)                                  # same day and hour: a week later

    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        for key, value in (("heist_enabled", 1), ("heist_open_day", 5), ("heist_open_hour", 10),
                           ("heist_crack_day", 2), ("heist_crack_hour", 20)):
            await db.set_setting(guild.id, key, value)
        cog = heist_cog.DataHeist(bot)
        await cog.tick(guild, now=local(2026, 12, 19, 9).astimezone(timezone.utc))       # Saturday 9 AM: not yet
        assert not await db.open_heists(guild.id)
        await cog.tick(guild, now=local(2026, 12, 19, 10, 5).astimezone(timezone.utc))
        row = await db.heist_for_week(guild.id, "2026-12-19")
        assert datetime.fromisoformat(row["crack_at"]) == local(2026, 12, 23, 20)
        await db.set_setting(guild.id, "heist_crack_hour", 22)             # doesn't move the running vault
        await cog.tick(guild, now=local(2026, 12, 23, 20, 1).astimezone(timezone.utc))
        assert (await db.get_heist(row["id"]))["status"] == "empty"
        await cog.tick(guild, now=local(2026, 12, 24, 12).astimezone(timezone.utc))      # no second vault this week
        assert len(await db.recent_heists(guild.id)) == 1
        await db.close()
    run(go())


def test_glitch_and_quiz_only_on_their_days():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "glitch_enabled", 1)
        await db.set_setting(guild.id, "glitch_days", "5,6")                 # weekends only
        hunt = glitch_cog.GlitchHunt(bot)
        await hunt.tick(guild, now=local(2026, 12, 15, 8).astimezone(timezone.utc))      # Tuesday
        assert await db.upcoming_glitches(guild.id) == []
        await hunt.tick(guild, now=local(2026, 12, 19, 8).astimezone(timezone.utc))      # Saturday
        assert len(await db.upcoming_glitches(guild.id)) == 2

        await db.set_setting(guild.id, "recognizer_enabled", 1)
        await db.set_setting(guild.id, "recognizer_days", "0")              # Mondays only
        quiz = recognizer_cog.RecognizerPatrol(bot)
        started = []

        async def fake_start(g, now=None, **kw):
            started.append(now)
            return "ok"
        quiz.start = fake_start
        await quiz.tick(guild, now=local(2026, 12, 15, 18, 5).astimezone(timezone.utc))   # Tuesday
        assert started == []
        await quiz.tick(guild, now=local(2026, 12, 21, 18, 5).astimezone(timezone.utc))   # Monday
        assert len(started) == 1
        await db.close()
    run(go())


def test_random_start_day_rules():
    now = local(2026, 12, 15, 12)                                      # Tuesday noon
    starts = {surge.random_next_start(now, 9, grid.ZONE, rng=random.Random(i)) for i in range(200)}
    assert starts == {date(2026, 12, 16) + timedelta(days=i) for i in range(7)}       # 9 AM passed: from tomorrow
    early = {surge.random_next_start(local(2026, 12, 15, 8), 9, grid.ZONE, rng=random.Random(i)) for i in range(200)}
    assert min(early) == date(2026, 12, 15)
    after = {surge.random_next_start(now, 9, grid.ZONE, previous=date(2026, 12, 14), rng=random.Random(i))
             for i in range(200)}
    assert min(after) == date(2026, 12, 21) and max(after) == date(2026, 12, 27)
    closing = local(2026, 12, 21, 9, 5)                               # the tick right after the last one closed
    assert surge.random_next_start(closing, 9, grid.ZONE, previous=date(2026, 12, 14),
                                   rng=SimpleNamespace(randint=lambda lo, hi: 0)) == date(2026, 12, 21)
    assert surge.schedule_text(surge.RANDOM_DAY, 9) == "a random day at 9 AM Pacific"
    assert surge.next_kind("alternate", date(2026, 12, 14), "voice") == "messages"
    assert surge.next_kind("both", date(2026, 12, 14), "voice") == "both"


def test_random_start_day_surges_run_a_week_then_redraw():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "surge_enabled", 1)
        await db.set_setting(guild.id, "surge_start_day", surge.RANDOM_DAY)
        cog = surge_cog.EnergySurge(bot)
        always_two = SimpleNamespace(randint=lambda lo, hi: 2)
        await cog.tick(guild, now=local(2026, 12, 15, 12).astimezone(timezone.utc), rng=always_two)
        s = await db.get_settings(guild.id)
        assert s["surge_next_start"] == "2026-12-18" and not channel.messages     # Wednesday + 2 days
        await cog.tick(guild, now=local(2026, 12, 18, 9, 5).astimezone(timezone.utc), rng=always_two)
        first = await db.surge_for_week(guild.id, "2026-12-18")
        assert first is not None and (await db.get_settings(guild.id))["surge_next_start"] is None
        await cog.tick(guild, now=local(2026, 12, 24, 12).astimezone(timezone.utc), rng=always_two)
        assert (await db.get_surge(first["id"]))["closed"] == 0                  # still within its seven days
        await cog.tick(guild, now=local(2026, 12, 25, 9, 5).astimezone(timezone.utc), rng=always_two)
        assert (await db.get_surge(first["id"]))["closed"] == 1
        assert (await db.get_settings(guild.id))["surge_next_start"] == "2026-12-27"   # Dec 25 + 2
        await cog.tick(guild, now=local(2026, 12, 27, 9, 5).astimezone(timezone.utc), rng=always_two)
        second = await db.surge_for_week(guild.id, "2026-12-27")
        assert second is not None and second["kind"] != first["kind"]            # alternate still alternates
        await db.close()
    run(go())


def test_glitch_posts_are_removed_an_hour_after_they_end():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        hunt = glitch_cog.GlitchHunt(bot)
        await db.set_setting(guild.id, "glitch_enabled", 1)
        await db.set_setting(guild.id, "glitch_days", "")                    # no drawn glitches: only these two
        at = local(2026, 12, 15, 12).astimezone(timezone.utc)
        caught = await db.add_glitch(guild.id, "2026-12-15", glitch_cog.iso(at), 5)
        faded = await db.add_glitch(guild.id, "2026-12-15", glitch_cog.iso(at), 4)
        await hunt.tick(guild, now=at)
        caught_row, faded_row = await db.get_glitch(caught), await db.get_glitch(faded)
        await hunt.capture(interaction(guild, guild.add_member(7), caught_row["message_id"]), now=at + timedelta(minutes=2))
        await hunt.tick(guild, now=at + timedelta(minutes=11))                  # the other fades at 10 minutes
        assert len(channel.messages) == 2
        await hunt.tick(guild, now=at + timedelta(minutes=62))                  # 60 min after the capture
        assert caught_row["message_id"] in channel.deleted and faded_row["message_id"] in channel.messages
        await hunt.tick(guild, now=at + timedelta(minutes=70))                  # 60 min after the fade
        assert faded_row["message_id"] in channel.deleted and not channel.messages
        assert (await db.get_glitch(faded))["removed_at"] is not None
        await hunt.tick(guild, now=at + timedelta(minutes=80))                  # nothing is deleted twice
        assert len(channel.deleted) == 2
        await db.set_setting(guild.id, "glitch_delete_minutes", 0)
        kept = await db.add_glitch(guild.id, "2026-12-15", glitch_cog.iso(at + timedelta(hours=3)), 3)
        await hunt.tick(guild, now=at + timedelta(hours=3))
        await hunt.tick(guild, now=at + timedelta(hours=6))
        assert (await db.get_glitch(kept))["message_id"] in channel.messages     # 0 keeps it
        await db.close()
    run(go())


def test_telemetry_glitch_line():
    from mcpbot import telemetry
    line = telemetry.glitch_line([(5, 1), (6, 2)])
    assert line.text == "👾 **2 programs** found glitches. Congrats to <@5> and <@6> (x2)!"
    assert telemetry.glitch_line([(5, 1)]).text == "👾 **1 program** found a glitch. Congrats to <@5>!"
    assert telemetry.glitch_line([(5, 3)]).text == "👾 **1 program** found glitches. Congrats to <@5> (x3)!"
    stats = telemetry.Stats(glitch_catchers=[(5, 1), (6, 1), (7, 1)])
    lines = telemetry.build_lines(stats)
    assert lines[-1].key == "glitches" and "<@5>, <@6> and <@7>" in lines[-1].text
    facts = telemetry.facts_for_ai(lines, stats, date(2026, 12, 15))
    assert facts["facts"]["glitches"] == 3 and "<@" not in str(facts)           # Gemini gets the count only


def test_heist_turned_on_mid_week_waits_for_the_opening_day():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "heist_enabled", 1)
        cog = heist_cog.DataHeist(bot)
        await cog.tick(guild, now=local(2026, 12, 18, 1, 30).astimezone(timezone.utc))   # turned on Friday night
        await cog.tick(guild, now=local(2026, 12, 15, 9).astimezone(timezone.utc))       # or on Tuesday
        assert not await db.open_heists(guild.id) and not channel.messages
        await cog.tick(guild, now=local(2026, 12, 21, 15).astimezone(timezone.utc))      # Monday, offline at 9 AM
        assert await db.heist_for_week(guild.id, "2026-12-21") is not None
        await db.close()
    run(go())


def test_surge_overcharge_rules():
    goals = {"messages": 100}
    assert [surge.overcharge_level({"messages": n}, goals) for n in (99, 100, 199, 200, 350)] == [0, 1, 1, 2, 3]
    assert [surge.overcharge_reward(10, 10, n) for n in (0, 1, 2, 3, 4)] == [10, 10, 30, 60, 100]
    assert surge.overcharge_reward(10, 0, 4) == 10                       # off
    assert surge.overcharge_reward(15, 5, 3) == 15 + 10 + 15
    both = surge.goals_for("both", 100, 600)
    assert surge.overcharge_level({"messages": 450, "voice": 1300}, both) == 2       # the slower goal decides
    assert surge.overcharge_text(10, 0, {"messages": 500}, goals) == ""
    text = surge.overcharge_text(10, 10, {"messages": 230}, goals)
    assert "x2 **30**" in text and "Overcharged to **x2**" in text and "x3** at 300 messages for **60**" in text
    assert "Next" not in surge.overcharge_text(10, 10, {"messages": 230}, goals, closed=True)
    assert "x2** at 200 messages" in surge.overcharge_text(10, 10, {"messages": 20}, goals)
    assert surge.result_line(True, 2, 60, 3).startswith("Overcharged to x3!")


def test_surge_overcharge_grows_the_payout():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        for key, value in (("surge_enabled", 1), ("surge_kind", "messages"), ("surge_messages", 10),
                           ("surge_overcharge", 1), ("surge_overcharge_bonus", 10)):
            await db.set_setting(guild.id, key, value)
        cog = surge_cog.EnergySurge(bot)
        await cog.tick(guild, now=local(2026, 12, 14, 9, 5).astimezone(timezone.utc))
        row = await db.surge_for_week(guild.id, "2026-12-14")
        assert row["overcharge_bonus"] == 10
        assert "Overcharge" in channel.messages[row["message_id"]].embed.description or any(
            f.name == "Overcharge" for f in channel.messages[row["message_id"]].embed.fields)

        guild.add_member(7)
        await db.add_activity(guild.id, 7, 60, "2026-12-15", messages=12, energy=36)
        await cog.tick(guild, now=local(2026, 12, 15, 12).astimezone(timezone.utc))
        assert any(getattr(m, "title", "") == "⚡ Surge goal reached!" for m in channel.sent)
        await db.add_activity(guild.id, 7, 60, "2026-12-16", messages=20, energy=60)     # 32 messages: x3
        await cog.tick(guild, now=local(2026, 12, 16, 12).astimezone(timezone.utc))
        assert any(getattr(m, "title", "") == "⚡ Grid overcharged: x3!" for m in channel.sent)
        row = await db.get_surge(row["id"])
        assert row["overcharge_level"] == 3
        assert "overcharged x3" in channel.messages[row["message_id"]].embed.title

        await cog.tick(guild, now=local(2026, 12, 21, 0, 5).astimezone(timezone.utc))
        row = await db.get_surge(row["id"])
        assert row["paid_count"] == 1 and row["paid_reward"] == 60
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 60
        await db.close()
    run(go())


def test_surge_overcharge_off_keeps_the_plain_payout():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        for key, value in (("surge_enabled", 1), ("surge_kind", "messages"), ("surge_messages", 10)):
            await db.set_setting(guild.id, key, value)
        cog = surge_cog.EnergySurge(bot)
        await cog.tick(guild, now=local(2026, 12, 14, 9, 5).astimezone(timezone.utc))
        guild.add_member(7)
        await db.add_activity(guild.id, 7, 60, "2026-12-15", messages=50, energy=150)
        await cog.tick(guild, now=local(2026, 12, 16, 12).astimezone(timezone.utc))
        assert not any("overcharged" in getattr(m, "title", "") for m in channel.sent)
        await cog.tick(guild, now=local(2026, 12, 21, 0, 5).astimezone(timezone.utc))
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 10
        await db.close()
    run(go())


def test_surge_auto_adjust_rules():
    assert [surge.raise_goal(g) for g in (100, 120, 2400, 1)] == [120, 144, 2880, 1]
    assert surge.auto_goal(500, None, False, False) == (500, 500)        # no earlier surge of this type
    assert surge.auto_goal(500, 100, False, False) == (120, 100)         # first auto run raises whatever happened
    assert surge.auto_goal(500, 120, True, True) == (144, 120)           # met: up 20%, steps by the last goal
    assert surge.auto_goal(500, 144, True, False) == (120, 144)          # missed: back to the goal before it
    assert surge.auto_goal(500, 120, True, False) == (100, 120)          # and again, one raise lower each miss
    goals, steps = {"messages": 120}, {"messages": 100}
    assert surge.level_goals(goals, steps, 1) == {"messages": 120}
    assert surge.level_goals(goals, steps, 3) == {"messages": 320}
    assert [surge.overcharge_level({"messages": n}, goals, steps) for n in (119, 120, 219, 220, 320)] == [0, 1, 1, 2, 3]
    assert surge.overcharge_level({"messages": 240}, goals) == 2          # no step: twice the goal, as before
    text = surge.overcharge_text(10, 10, {"messages": 20}, goals, steps=steps)
    assert "another 100 messages" in text and "x2** at 220 messages" in text


def test_surge_auto_adjust_follows_each_goal_type():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        for key, value in (("surge_enabled", 1), ("surge_messages", 100), ("surge_voice_hours", 10),
                           ("surge_overcharge", 1)):
            await db.set_setting(guild.id, key, value)
        guild.add_member(7)
        cog = surge_cog.EnergySurge(bot)
        weeks = [date(2026, 12, 14) + timedelta(days=7 * i) for i in range(5)]

        async def run_week(start, messages=0, voice=0):
            await cog.tick(guild, now=local(start.year, start.month, start.day, 9, 5).astimezone(timezone.utc))
            await db.add_activity(guild.id, 7, 60, (start + timedelta(days=1)).isoformat(), messages=messages,
                                  voice_minutes=voice, energy=50)
            return await db.surge_for_week(guild.id, start.isoformat())

        def goal(row):
            return row["kind"], row["target"], row["step"]

        first = await run_week(weeks[0], messages=150, voice=600)        # fixed goals, before auto-adjust
        assert goal(first) == ("voice", 600, None)                       # alternate starts on voice this week
        await db.set_setting(guild.id, "surge_auto_adjust", 1)
        assert goal(await run_week(weeks[1], messages=150)) == ("messages", 100, 100)   # no messages surge yet
        assert goal(await run_week(weeks[2], voice=1000)) == ("voice", 720, 600)        # first auto run: +20%
        assert goal(await run_week(weeks[3])) == ("messages", 120, 100)                 # last messages week met
        assert goal(await run_week(weeks[4])) == ("voice", 864, 720)                    # 1000 met the 720
        sixth = date(2027, 1, 18)
        await cog.tick(guild, now=local(2027, 1, 18, 9, 5).astimezone(timezone.utc))
        assert goal(await db.surge_for_week(guild.id, sixth.isoformat())) == ("messages", 100, 120)   # missed: drops
        await db.close()
    run(go())


def test_surge_random_length_rules():
    assert [surge.scale("messages", 120, d) for d in (1, 2, 7)] == [17, 34, 120]
    assert surge.scale("messages", 144, 7) == 144 and surge.scale("messages", 3, 1) == 1     # never below 1
    assert surge.scale("voice", 2880, 2) == 840                       # 13.7 hours rounds to 14 whole hours
    assert surge.scale("voice", 600, 1) == 60                         # at least one hour
    assert [surge.lower_goal(g) for g in (144, 120, 2880)] == [120, 100, 2400]
    assert all(surge.lower_goal(surge.raise_goal(g)) == g for g in range(1, 5000))
    assert {surge.random_days(random.Random(i)) for i in range(300)} == set(range(1, 8))
    assert surge.last_day(date(2026, 12, 16), 2) == date(2026, 12, 17)
    assert surge.ends_at(date(2026, 12, 16), grid.ZONE, 2) == datetime(2026, 12, 18, 0, tzinfo=grid.ZONE)
    assert surge.week_label(date(2026, 12, 16), 2) == "Dec 16 to 17"
    assert surge.week_label(date(2026, 12, 16), 1) == "Dec 16"
    after = {surge.random_next_start(local(2026, 12, 15, 12), 9, grid.ZONE, previous=date(2026, 12, 14),
                                     rng=random.Random(i), previous_days=2) for i in range(200)}
    assert min(after) == date(2026, 12, 16) and max(after) == date(2026, 12, 22)   # from the day after it ended


def test_surge_random_length_scales_auto_adjusted_goals():
    """Thunder's example: 7 days at 100 met, 2 days of 120 = 34 met, 7 days at 144 missed, 1 day of 120 = 17."""
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        for key, value in (("surge_enabled", 1), ("surge_kind", "messages"), ("surge_messages", 100),
                           ("surge_auto_adjust", 1), ("surge_random_days", 1), ("surge_overcharge", 1)):
            await db.set_setting(guild.id, key, value)
        guild.add_member(7)
        cog = surge_cog.EnergySurge(bot)
        weeks = [date(2026, 12, 14) + timedelta(days=7 * i) for i in range(4)]

        async def run_week(start, days, messages):
            await db.set_setting(guild.id, "surge_next_days", days)
            await cog.tick(guild, now=local(start.year, start.month, start.day, 9, 5).astimezone(timezone.utc))
            await db.add_activity(guild.id, 7, 60, start.isoformat(), messages=messages, energy=50)
            row = await db.surge_for_week(guild.id, start.isoformat())
            end = surge.ends_at(start, grid.ZONE, days)
            await cog.tick(guild, now=(end - timedelta(minutes=5)).astimezone(timezone.utc))
            assert not (await db.get_surge(row["id"]))["closed"]           # still running on its last day
            await cog.tick(guild, now=(end + timedelta(minutes=5)).astimezone(timezone.utc))
            assert (await db.get_surge(row["id"]))["closed"]               # ends at midnight after its last day
            return row["days"], row["target"], row["weekly"], row["step"]

        assert await run_week(weeks[0], 7, 100) == (7, 100, 100, 100)
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 10
        assert await run_week(weeks[1], 2, 34) == (2, 34, 120, 29)          # 2/7 of 120; overcharge steps by 2/7 of 100
        assert await run_week(weeks[2], 7, 100) == (7, 144, 144, 120)       # missed
        assert await run_week(weeks[3], 1, 0) == (1, 17, 120, 21)           # back to 120 a week: 1/7 is 17
        await cog.tick(guild, now=local(2027, 1, 7, 9, 5).astimezone(timezone.utc))
        assert len(await db.recent_surges(guild.id)) == 4                   # no second surge in a short week
        await db.close()
    run(go())


def test_surge_random_length_with_random_start_day():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        for key, value in (("surge_enabled", 1), ("surge_start_day", surge.RANDOM_DAY), ("surge_random_days", 1)):
            await db.set_setting(guild.id, key, value)
        cog = surge_cog.EnergySurge(bot)
        await db.set_setting(guild.id, "surge_next_start", "2026-12-16")
        await db.set_setting(guild.id, "surge_next_days", 2)
        await cog.tick(guild, now=local(2026, 12, 16, 9, 5).astimezone(timezone.utc))
        row = (await db.open_surges(guild.id))[0]
        assert row["days"] == 2
        assert (await db.get_settings(guild.id))["surge_next_days"] is None      # drawn afresh for the next one
        await cog.tick(guild, now=local(2026, 12, 18, 0, 5).astimezone(timezone.utc), rng=random.Random(3))
        settings = await db.get_settings(guild.id)
        nxt = date.fromisoformat(settings["surge_next_start"])
        assert date(2026, 12, 18) <= nxt <= date(2026, 12, 24)                  # 0 to 6 days after it ended
        assert 1 <= settings["surge_next_days"] <= 7
        start, kind, days = await cog.next_surge(guild.id, settings)
        assert (start, days) == (nxt, settings["surge_next_days"])
        await db.close()
    run(go())
