"""Messages and voice minutes turn into XP and Energy."""
from types import SimpleNamespace

import discord

from mcpbot.cogs.activity import Activity, channel_ids
from tests.fakes import FakeChannel, mapped_guild, make_bot, run, voice_state


def message(guild, author, channel, content="hi", attachments=()):
    return SimpleNamespace(guild=guild, author=author, channel=channel, content=content,
                           attachments=list(attachments), type=discord.MessageType.default)


def test_message_xp_cooldown_media_and_exclusion():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        cog = Activity(bot)
        author = guild.add_member(1)
        general = FakeChannel(10, "general", category_id=500)
        memes = FakeChannel(11, "memes", category_id=600)
        assert await cog.count_message(message(guild, author, general, attachments=[object()]))
        assert not await cog.count_message(message(guild, author, general, attachments=[object()]))  # cooldown
        row = await bot.db.get_member(guild.id, 1)
        assert (row["messages_total"], row["media_total"], row["xp"], row["energy"]) == (1, 1, 5, 5)
        cog._last_counted.clear()
        await bot.db.set_channel_flag(guild.id, 600, "excluded_from_xp", True)   # a whole category
        assert not await cog.count_message(message(guild, author, memes))
        await bot.db.close()
    run(go())


def test_thread_inherits_parent_and_category():
    parent = SimpleNamespace(id=20, category_id=500)
    thread = SimpleNamespace(id=21, parent=parent)
    assert channel_ids(thread) == {21, 20, 500}


def test_voice_minutes_need_company_and_unmuted():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        cog = Activity(bot)
        a = guild.add_member(1, voice=voice_state())
        b = guild.add_member(2, voice=voice_state(self_mute=True))
        c = guild.add_member(3, voice=voice_state(self_stream=True))
        bot_member = guild.add_member(4, bot=True, voice=voice_state())
        lounge = FakeChannel(30, "Gaming Lounge", members=[a, b, c, bot_member])
        lonely = FakeChannel(31, "Solo", members=[guild.add_member(5, voice=voice_state())])
        afk = FakeChannel(32, "AFK", members=[guild.add_member(6, voice=voice_state()),
                                              guild.add_member(7, voice=voice_state())])
        guild.voice_channels = [lounge, lonely, afk]
        guild.afk_channel = afk
        for _ in range(10):
            assert await cog.credit_voice(guild) == 2          # a and c only
        ra, rc = await bot.db.get_member(guild.id, 1), await bot.db.get_member(guild.id, 3)
        assert (ra["voice_minutes_total"], ra["xp"], ra["energy"], ra["voice_pending"]) == (10, 1, 1, 0)
        assert (rc["stream_minutes_total"], rc["xp"], rc["energy"]) == (10, 2, 2)   # Go Live adds Energy too
        assert await bot.db.get_member(guild.id, 2) is None
        assert await bot.db.get_member(guild.id, 5) is None
        await bot.db.close()
    run(go())


def test_media_and_plain_messages_have_separate_cooldowns():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        cog = Activity(bot)
        author = guild.add_member(1)
        general = FakeChannel(10, "general", category_id=500)
        assert await cog.count_message(message(guild, author, general))
        assert await cog.count_message(message(guild, author, general, attachments=[object()]))
        assert not await cog.count_message(message(guild, author, general, attachments=[object()]))
        row = await bot.db.get_member(guild.id, 1)
        assert row["energy"] == 3 + 5
        await bot.db.close()
    run(go())
