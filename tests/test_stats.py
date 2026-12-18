"""Server stats: media kinds, emoji, ranges, and what the stats cog records."""
from datetime import date
from types import SimpleNamespace

import discord

from mcpbot import stats
from mcpbot.cogs.stats import ServerStats
from tests.fakes import FakeChannel, mapped_guild, make_bot, run, voice_state


def att(filename, content_type=None):
    return SimpleNamespace(filename=filename, content_type=content_type)


def test_media_kind():
    assert stats.media_kind([att("cat.png", "image/png")]) == "images"
    assert stats.media_kind([att("dance.gif", "image/gif")]) == "gifs"
    assert stats.media_kind([att("clip.mp4", "video/mp4"), att("x.png")]) == "videos"   # first attachment
    assert stats.media_kind([att("notes.txt", "text/plain")]) == "files"
    assert stats.media_kind([att("photo.JPG")]) == "images"
    assert stats.media_kind([], "lol https://tenor.com/view/abc") == "gifs"
    assert stats.media_kind([], "just text") is None


def test_emoji_in():
    found = stats.emoji_in("gg 😂😂 <:grid_glitch:123456789012345678> <a:spin:223456789012345678> ❤️ 👍🏽 🇨🇦 → ©")
    assert found["😂"] == 2
    assert found["<:grid_glitch:123456789012345678>"] == 1
    assert found["<a:spin:223456789012345678>"] == 1
    assert found["❤"] == 1                 # the variation selector is dropped so ❤ and ❤️ count together
    assert found["👍🏽"] == 1 and found["🇨🇦"] == 1
    assert "→" not in found and "©" not in found
    assert stats.emoji_in("👨‍👩‍👧 hi") == {"👨‍👩‍👧": 1}   # one family emoji, not three people
    assert stats.emoji_in("") == {}


def test_reaction_key_and_custom():
    assert stats.reaction_key(SimpleNamespace(id=5, name="wave", animated=True)) == "<a:wave:5>"
    assert stats.reaction_key(SimpleNamespace(id=None, name="❤️", animated=False)) == "❤"
    assert stats.parse_custom("<:grid_glitch:123456789012345678>") == ("grid_glitch", 123456789012345678, False)
    assert stats.parse_custom("😂") is None
    assert stats.emoji_name("😂") == "face with tears of joy" and stats.emoji_name("🇨🇦") == "flag CA"


def test_ranges_and_shaping():
    today = date(2026, 12, 15)
    assert stats.parse_range("30") == 30 and stats.parse_range("5") == 14 and stats.parse_range("x") == 14
    assert stats.window(today, 7, None) == (date(2026, 12, 9), today)
    assert stats.window(today, 0, date(2026, 12, 1)) == (date(2026, 12, 1), today)
    assert stats.previous_window(date(2026, 12, 9), today) == (date(2026, 12, 2), date(2026, 12, 8))
    rows = [{"day": "2026-12-14", "messages": 4}]
    assert stats.series(rows, date(2026, 12, 13), today, "messages") == [0, 4, 0]
    assert stats.moving_average([3, 6], 2, before=[0]) == [1.5, 4.5]
    assert stats.moving_average([3, 6], 3) == [None, None]
    assert stats.change(15, 10) == 50 and stats.change(5, 0) is None
    heat = stats.heatmap([{"day": "2026-12-13", "hour": 20, "value": 7}])   # a Sunday
    assert heat[0][20] == 7 and sum(map(sum, heat)) == 7
    assert stats.top_share({"a": 5, "b": 3, "c": 1}, k=2) == [("a", 5), ("b", 3), (None, 1)]
    assert stats.favourite({"😂": 2, "🔥": 5}) == "🔥" and stats.favourite({}) is None
    assert stats.hour_label(0) == "12 AM" and stats.hour_label(13) == "1 PM"


def message(guild, author, channel, content="hi", attachments=()):
    return SimpleNamespace(guild=guild, author=author, channel=channel, content=content,
                           attachments=list(attachments), type=discord.MessageType.default)


def test_cog_records_messages_reactions_and_voice():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        cog = ServerStats(bot)
        author = guild.add_member(1)
        general = guild.add_channel(FakeChannel(10, "general", category_id=500))
        thread = SimpleNamespace(id=12, parent=general, category_id=None)
        secret = guild.add_channel(FakeChannel(11, "mod-chat", category_id=600))
        # No cooldown: both messages count, unlike Energy.
        assert await cog.record_message(message(guild, author, general, "lol 😂", [att("a.gif", "image/gif")]))
        assert await cog.record_message(message(guild, author, thread, "<:mcp:123456789012345678> 😂"))
        await bot.db.set_channel_flag(guild.id, 600, "excluded_from_report", True)
        assert not await cog.record_message(message(guild, author, secret))
        payload = SimpleNamespace(guild_id=guild.id, channel_id=10, member=author,
                                  emoji=SimpleNamespace(id=None, name="🔥", animated=False))
        assert await cog.record_reaction(payload)

        a = guild.add_member(2, voice=voice_state(self_mute=True))
        b = guild.add_member(3, voice=voice_state(self_stream=True))
        robot = guild.add_member(4, bot=True, voice=voice_state())
        lounge = FakeChannel(30, "Lounge", members=[a, b, robot])
        afk = FakeChannel(31, "AFK", members=[guild.add_member(5, voice=voice_state())])
        guild.voice_channels, guild.afk_channel = [lounge, afk], afk
        assert await cog.record_voice(guild) == 2           # muted counts, bots and AFK don't

        day = (await bot.db.stats_first_day(guild.id))
        total = (await bot.db.stats_by(guild.id, day, day))[0]
        assert (total["messages"], total["gifs"], total["emoji"], total["reactions"]) == (2, 1, 3, 1)
        assert (total["voice_minutes"], total["stream_minutes"], total["people"]) == (2, 1, 3)
        by_channel = {r["channel_id"]: r["messages"] for r in await bot.db.stats_by(guild.id, day, day, "channel_id")}
        assert by_channel[10] == 2                          # the thread counts in its parent
        emoji = {r["emoji"]: (r["in_messages"], r["reactions"]) for r in await bot.db.emoji_by(guild.id, day, day, "emoji")}
        assert emoji == {"😂": (2, 0), "<:mcp:123456789012345678>": (1, 0), "🔥": (0, 1)}
        await bot.db.close()
    run(go())


def test_stats_tabs_render_with_data():
    from mcpbot import grid
    from tests.test_web import client_for, patch_roles

    async def go():
        bot, guild, client, _ = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        guild.emojis = [SimpleNamespace(id=123456789012345678, name="mcp", animated=False)]
        day = grid.local_day().isoformat()
        await bot.db.add_stats(guild.id, day, 20, 2, 50, emojis={"😂": 2, "<:mcp:123456789012345678>": 1},
                               messages=3, gifs=1, emoji=3)
        await bot.db.add_stats(guild.id, day, 21, 2, 50, voice_minutes=90, stream_minutes=30)
        await bot.db.add_stats(guild.id, day, 21, 1, 50, emojis={"🔥": 1}, emoji_kind="reaction", reactions=1)
        pages = {"stats": "3 messages and 1.5 voice hours", "stats_messages": "Share of messages",
                 "stats_voice": "Go Live", "stats_media": "GIFs", "stats_emoji": ":mcp:",
                 "stats_channels": "general", "stats_members?member=2&r=7": "Favourite emoji"}
        for path, expect in pages.items():
            resp = await client.get(f"/s/{guild.id}/{path}")
            text = await resp.text()
            assert resp.status == 200, (path, text)
            assert expect in text, path
            assert 'class="subrow"' in text and "Stats counted since" in text, path
        text = await (await client.get(f"/s/{guild.id}/stats_emoji")).text()
        assert '<h1>Emoji<span class="qtip"' in text and "Only counts are kept." in text
        text = await (await client.get(f"/s/{guild.id}/stats")).text()
        assert '<h3>Messages per day<span class="qtip"' in text and "<p>Every message in the channels" not in text
        await client.close()
        await bot.db.close()
    run(go())


def test_stats_since_counts_from_the_report_hour():
    async def go():
        bot = await make_bot()
        await bot.db.add_stats(1, "2026-12-17", 8, 5, 50, messages=4)           # before the 9 AM report: left out
        await bot.db.add_stats(1, "2026-12-17", 9, 5, 50, messages=2)
        await bot.db.add_stats(1, "2026-12-17", 23, 6, 50, voice_minutes=30)
        await bot.db.add_stats(1, "2026-12-18", 8, 5, 50, messages=1)           # 8:59 AM next day: still in
        got = await bot.db.stats_since(1, "2026-12-17", 9)
        assert got == {"messages": 3, "voice_minutes": 30, "people": 2}
    run(go())
