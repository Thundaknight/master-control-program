"""Temporary game channels: made in the picked category for a round, results to the announcement channel, deleted."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord

from mcpbot import web
from mcpbot.cogs import gamechannel
from mcpbot.cogs import recognizer as recognizer_cog
from mcpbot.cogs import trivia as trivia_cog
from tests.fakes import run
from tests.test_games import QuizChannel, local, setup
from tests.test_trivia import ai_reply, press


class Category:
    type = discord.ChannelType.category

    def __init__(self, id, name="Game Night"):
        self.id, self.name, self.category_id, self.position = id, name, None, 0

    def permissions_for(self, member):
        return SimpleNamespace(view_channel=True, manage_channels=True)


class RoundChannel(QuizChannel):
    type = discord.ChannelType.text

    async def delete(self, reason=None):
        self.guild.channels_by_id.pop(self.id, None)
        self.gone = True


async def temp_setup(game, fail=False):
    bot, guild, games = await setup(QuizChannel)
    db = bot.db
    guild.add_channel(Category(90))
    news = guild.add_channel(QuizChannel(80, "announcements"))
    await db.set_setting(guild.id, f"{game}_enabled", 1)
    await db.set_setting(guild.id, f"{game}_category_id", 90)
    await db.set_setting(guild.id, f"{game}_announce_channel_id", 80)
    made = []

    async def create_text_channel(name, category=None, reason=None, **kw):
        if fail:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        assert not kw, "no overwrites, so Discord syncs the channel to the category"
        channel = RoundChannel(700 + len(made), name, category_id=category.id)
        channel.guild, channel.gone = guild, False
        made.append(channel)
        return guild.add_channel(channel)
    guild.create_text_channel = create_text_channel
    return bot, guild, games, news, made


def test_trivia_gets_its_own_channel_then_announces_and_deletes_it(monkeypatch):
    async def fake_gemini(prompt, **kw):
        return ai_reply(7)
    monkeypatch.setattr(trivia_cog, "gemini_text", fake_gemini)

    async def go():
        bot, guild, games, news, made = await temp_setup("trivia")
        db = bot.db
        cog = trivia_cog.GridTrivia(bot)
        start = local(2026, 12, 15, 15, 2).astimezone(timezone.utc)
        await cog.tick(guild, now=start)
        row = await db.trivia_for_day(guild.id, "2026-12-15")
        assert len(made) == 1 and made[0].name == "grid-trivia" and made[0].category_id == 90
        assert row["channel_id"] == made[0].id and row["temp_channel"] == 1
        assert row["message_id"] in made[0].messages and not games.messages
        q = trivia_cog.rules.load(row["questions"])
        ace = guild.add_member(6)
        await cog.press_start(press(guild, ace, row["message_id"]), now=start)
        for n, question in enumerate(q):
            await cog.press_answer(press(guild, ace), row["id"], n, question.answer, now=start)

        await cog.tick(guild, now=local(2026, 12, 16, 0, 2).astimezone(timezone.utc))
        assert made[0].gone and guild.get_channel(made[0].id) is None
        post = next(iter(news.messages.values()))
        assert post.embed.title == "🧠 Grid Trivia results" and "<@6>" in post.embed.description
        assert post.all_embeds[1].title == "🧠 The answers"
        assert not games.messages
        await db.close()
    run(go())


def test_recognizer_gets_its_own_channel_then_announces_and_deletes_it():
    async def go():
        bot, guild, games, news, made = await temp_setup("recognizer")
        db = bot.db
        author, a = guild.add_member(5), guild.add_member(6)
        for uid in (7, 8):
            guild.add_member(uid)
        cog = recognizer_cog.RecognizerPatrol(bot)
        source = SimpleNamespace(id=9001, content="that boss fight was absolutely wild", author=author,
                                 channel=SimpleNamespace(id=70), created_at=datetime(2026, 10, 1, tzinfo=timezone.utc))

        async def fake_find(*args, **kw):
            return source
        cog.find_message = fake_find
        start = local(2026, 12, 15, 18, 2).astimezone(timezone.utc)
        await cog.tick(guild, now=start)
        quiz = await db.quiz_for_day(guild.id, "2026-12-15")
        assert made[0].name == "recognizer-patrol" and quiz["channel_id"] == made[0].id and quiz["temp_channel"]
        await cog.guess(press(guild, a, quiz["message_id"]), 5, now=start)

        await cog.tick(guild, now=start + timedelta(hours=6, minutes=1))
        assert made[0].gone
        post = news.sent[-1]
        assert "identified" in post.title and "> that boss fight" in post.description
        assert "<@5>" in post.fields[0].value and not games.messages
        await db.close()
    run(go())


def test_no_category_access_falls_back_to_the_usual_channel(monkeypatch):
    async def fake_gemini(prompt, **kw):
        return ai_reply(7)
    monkeypatch.setattr(trivia_cog, "gemini_text", fake_gemini)

    async def go():
        bot, guild, games, news, made = await temp_setup("trivia", fail=True)
        cog = trivia_cog.GridTrivia(bot)
        start = local(2026, 12, 15, 15, 2).astimezone(timezone.utc)
        await cog.tick(guild, now=start)
        row = await bot.db.trivia_for_day(guild.id, "2026-12-15")
        assert row["channel_id"] == games.id and not row["temp_channel"] and row["message_id"] in games.messages
        await cog.tick(guild, now=local(2026, 12, 16, 0, 2).astimezone(timezone.utc))
        assert games.sent[-1].title == "🧠 Grid Trivia results"         # results in the round's channel, as before
        assert guild.get_channel(games.id) is games
        await bot.db.close()
    run(go())


def test_category_setting_only_takes_categories():
    guild = SimpleNamespace(get_channel=lambda cid: {90: Category(90), 60: RoundChannel(60)}.get(cid),
                            me=None)
    assert web.parse_value(guild, "category", "90") == 90
    assert web.parse_value(guild, "category", "") is None
    try:
        web.parse_value(guild, "category", "60")
        raise AssertionError("a text channel was accepted as a category")
    except ValueError as exc:
        assert "category" in str(exc)


def test_a_channel_left_behind_is_deleted_on_the_next_tick(monkeypatch):
    """If deleting the round channel fails when the round ends, the game's loop keeps trying until it's gone."""
    async def fake_gemini(prompt, **kw):
        return ai_reply(7)
    monkeypatch.setattr(trivia_cog, "gemini_text", fake_gemini)

    async def go():
        bot, guild, games, news, made = await temp_setup("trivia")
        cog = trivia_cog.GridTrivia(bot)
        await cog.tick(guild, now=local(2026, 12, 15, 15, 2).astimezone(timezone.utc))
        channel = made[0]
        real_delete, calls = channel.delete, []

        async def flaky_delete(reason=None):
            calls.append(reason)
            if len(calls) == 1:
                raise discord.HTTPException(SimpleNamespace(status=500, reason="Server Error"), "try again")
            await real_delete(reason)
        channel.delete = flaky_delete

        await cog.tick(guild, now=local(2026, 12, 16, 0, 2).astimezone(timezone.utc))
        assert not channel.gone and news.sent[-1].title == "🧠 Grid Trivia results"   # results posted, delete failed
        await cog.tick(guild, now=local(2026, 12, 16, 0, 3).astimezone(timezone.utc))
        assert channel.gone and len(calls) == 2
        await cog.tick(guild, now=local(2026, 12, 16, 0, 4).astimezone(timezone.utc))
        assert len(calls) == 2                                          # nothing left to sweep
        await bot.db.close()
    run(go())


def test_remove_fetches_a_channel_the_cache_missed():
    async def go():
        bot, guild, games, news, made = await temp_setup("recognizer")
        stray = RoundChannel(777, "disc-check")
        stray.guild, stray.gone = guild, False
        guild.uncached = {777: stray}
        assert await gamechannel.remove(guild, 777, "Disc Check") and stray.gone
        assert await gamechannel.remove(guild, 778, "Disc Check")      # already gone counts as removed
        await bot.db.close()
    run(go())


def test_sweep_only_touches_finished_temporary_rounds():
    async def go():
        bot, guild, games, news, made = await temp_setup("trivia")
        db = bot.db
        try:
            await db.closed_temp_rounds("members", guild.id)
            raise AssertionError("any table name was accepted")
        except ValueError:
            pass
        assert await db.closed_temp_rounds("diskcheck_rounds", guild.id) == []
        await bot.db.close()
    run(go())
