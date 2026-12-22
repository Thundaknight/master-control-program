"""The rank bonus: which games multiply winnings by rank, and the switches on the Ranks page."""
from datetime import datetime, timedelta, timezone

from mcpbot import posttext, rankbonus, surge
from mcpbot.cogs import glitch as glitch_cog, recognizer as recognizer_cog, surge as surge_cog, trivia as trivia_cog
from mcpbot.db import SETTINGS_DEFAULTS
from tests.test_decrypt import interaction, run
from tests.test_games import setup
from tests.test_web import client_for, patch_roles


def test_rules():
    assert [rankbonus.multiplier(n) for n in range(1, 13)] == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 5, 5]
    assert rankbonus.parse("trivia,heist,,decrypt") == {"trivia", "decrypt"}
    assert rankbonus.store(["surge", "decrypt", "heist"]) == "decrypt,surge"
    assert rankbonus.parse(SETTINGS_DEFAULTS["rank_bonus_games"]) == {"decrypt", "diskcheck"}


def test_text_warning():
    assert rankbonus.text_warning("trivia", True, None) is None
    assert rankbonus.text_warning("trivia", True, "Win {reward}{rank_bonus}") is None
    assert "doesn't mention" in rankbonus.text_warning("trivia", True, "Win {reward}")
    assert "still mentions" in rankbonus.text_warning("decrypt", False, "{reward} up to x{max_multiplier}")
    assert rankbonus.text_warning("diskcheck", False, "Guesses count {multipliers}") is None


def test_every_games_text_can_use_the_value():
    for game in rankbonus.NAMES:
        if game != "streak":
            assert "{rank_bonus}" in posttext.DEFAULTS[game] and not posttext.unknown(game, posttext.DEFAULTS[game])


async def _glitch(bot, guild, channel, uid):
    db, now = bot.db, datetime.now(timezone.utc)
    glitch_id = await db.add_glitch(guild.id, "2026-12-15", now.isoformat(), 5)
    post = await channel.send(embed=None)
    await db.update_glitch(glitch_id, posted_at=now.isoformat(), message_id=post.id, channel_id=channel.id,
                           expires_at=(now + timedelta(minutes=10)).isoformat(timespec="seconds"))
    click = interaction(guild, guild.add_member(uid), post.id)
    await glitch_cog.GlitchHunt(bot).capture(click, now=now)
    return click.response.sent[0], await db.get_glitch(glitch_id)


def test_glitch_pays_by_rank_only_when_on():
    async def go():
        bot, guild, channel = await setup()
        for uid in (7, 8):
            await bot.db.ensure_member(guild.id, uid, rank=6)
        _, row = await _glitch(bot, guild, channel, 7)
        assert row["reward"] == 5 and (await bot.db.get_member(guild.id, 7))["cipher_shards"] == 5
        await bot.db.set_setting(guild.id, "rank_bonus_games", "glitch")
        said, row = await _glitch(bot, guild, channel, 8)
        assert row["reward"] == 15 and (await bot.db.get_member(guild.id, 8))["cipher_shards"] == 15
        assert "**15** Cipher Shards (5 × your x3 rank multiplier)" in said
        await bot.db.close()
    run(go())


def test_surge_pays_each_member_by_rank():
    async def go():
        bot, guild, channel = await setup()
        db = bot.db
        await db.set_setting(guild.id, "rank_bonus_games", "surge")
        for uid, rank in ((7, 1), (8, 10)):
            guild.add_member(uid)
            await db.ensure_member(guild.id, uid, rank=rank)
            await db.add_activity(guild.id, uid, 60, "2026-12-15", messages=5, energy=30)
        sid = await db.create_surge(guild.id, "2026-12-14", "messages", 10, 10, 20)
        await db.update_surge(sid, channel_id=60)
        cog = surge_cog.EnergySurge(bot)
        assert await cog.close(guild, await db.get_surge(sid)) == 2
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 10
        assert (await db.get_member(guild.id, 8))["cipher_shards"] == 50
        row = await db.get_surge(sid)
        assert row["paid_reward"] == 10 and row["paid_total"] == 60
        assert "times their rank multiplier (**60** in all)" in surge_cog.surge_embed(row, {"messages": 10}).fields[-1].value
        assert "multiplier" not in surge.result_line(True, 2, 10, 1, 20)
        assert (await db.weekly_games(guild.id, "2026-12-14", "2026-12-14"))[0]["paid"] == 60
        await db.close()
    run(go())


def test_trivia_and_recognizer_pay_by_rank():
    async def go():
        bot, guild, channel = await setup()
        db, now = bot.db, datetime.now(timezone.utc)
        await db.set_setting(guild.id, "rank_bonus_games", "trivia,recognizer")
        guild.add_member(7)
        await db.ensure_member(guild.id, 7, rank=4)
        trivia = trivia_cog.GridTrivia(bot)
        await trivia.run_now(guild)
        row = (await db._all("SELECT * FROM trivia_rounds"))[0]
        assert "times your rank multiplier" in channel.messages[row["message_id"]].embed.description \
            or any("times your rank multiplier" in f.value for f in channel.messages[row["message_id"]].embed.fields)
        await db.show_trivia_question(row["id"], 7, 0, now.isoformat())
        await db.answer_trivia(row["id"], 7, 0, 1, True, now.isoformat())
        await trivia.close(guild, row)
        assert (await db.get_member(guild.id, 7))["cipher_shards"] == 4          # one right at 2, times x2
        embed = recognizer_cog.quiz_embed("hello", now, 3, 2, now, rank_bonus=True)
        assert "2** more, times your rank multiplier (x1 to x5)." in str(embed.to_dict())
        await db.close()
    run(go())


def test_ranks_page_shows_and_saves_the_bonus():
    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        page = await (await client.get(f"/s/{guild.id}/ranks")).text()
        assert "Rank bonus" in page and '<strong>x3</strong>' in page
        assert 'name="rank_bonus_decrypt" value="1" checked' in page
        assert 'name="rank_bonus_trivia" value="1">' in page and "rank_bonus_heist" not in page
        await bot.db.set_setting(guild.id, "post_trivia", "# Trivia\nWin {reward}")
        resp = await client.post(f"/s/{guild.id}/save/rank_bonus", allow_redirects=False,
                                 data={"csrf": csrf, "rank_bonus_trivia": "1", "rank_bonus_diskcheck": "1"})
        assert resp.status in (302, 303) and "/ranks?" in resp.headers["Location"]
        assert "edited%20post%20text" in resp.headers["Location"]
        settings = await bot.db.get_settings(guild.id)
        assert settings["rank_bonus_games"] == "diskcheck,trivia"
        game = await (await client.get(f"/s/{guild.id}/game")).text()
        assert "with no rank bonus" in game and "× your rank multiplier" not in game
        resp = await client.post(f"/s/{guild.id}/save/rank_bonus", data={"csrf": csrf}, allow_redirects=False)
        assert (await bot.db.get_settings(guild.id))["rank_bonus_games"] == ""
        await client.close()
        await bot.db.close()
    run(go())
