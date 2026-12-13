"""/mcp sync: keep existing rank roles, give Rank 1, and backfill Rank 2 from message history."""
from types import SimpleNamespace

from mcpbot.cogs.admin import Admin
from tests.fakes import FakeChannel, mapped_guild, make_bot, run


class HistoryChannel(FakeChannel):
    def __init__(self, id, authors, archived=()):
        super().__init__(id)
        self.authors = authors
        self.archived = list(archived)
        self.parent = None

    async def archived_threads(self, limit=None, **kw):
        if kw.get("private"):
            return
        for t in self.archived:
            yield t

    def history(self, limit=None, oldest_first=False):
        authors = self.authors

        async def gen():
            for a in authors:
                yield SimpleNamespace(author=a)
        return gen()


def test_sync_adopts_roles_and_backfills():
    async def go():
        bot = await make_bot()
        guild = await mapped_guild(bot)
        veteran = guild.add_member(1, roles=[guild.get_role(1004), guild.get_role(1002)])
        chatty = guild.add_member(2)
        quiet = guild.add_member(3)
        guild.add_member(4, bot=True)
        guild.text_channels = [HistoryChannel(10, [chatty, quiet] * 3 + [chatty] * 3)]
        guild.voice_channels, guild.threads = [], []
        cog = Admin(bot)
        adopted, started, promoted = await cog.run_sync(guild, actor=None)
        assert (adopted, started, promoted) == (1, 2, 1)
        assert [r.id for r in veteran.roles] == [1004]
        assert [r.id for r in chatty.roles] == [1002]
        assert [r.id for r in quiet.roles] == [1001]
        row = await bot.db.get_member(guild.id, 2)
        assert (row["current_rank"], row["xp"], row["messages_total"]) == (2, 0, 0)   # no XP for old messages
        await bot.db.close()
    run(go())


def test_backfill_reads_archived_forum_posts():
    async def go():
        import discord
        from datetime import datetime, timezone
        bot = await make_bot()
        guild = await mapped_guild(bot)
        quiet = guild.add_member(3)
        post = HistoryChannel(21, [quiet] * 5)
        post.archive_timestamp = datetime(2026, 6, 1, tzinfo=timezone.utc)
        post.parent_id = 20
        forum = HistoryChannel(20, [], archived=[post])
        forum.type = discord.ChannelType.forum
        post.parent = forum
        guild.text_channels, guild.forums, guild.voice_channels, guild.threads = [], [forum], [], []
        adopted, started, promoted = await Admin(bot).run_sync(guild, actor=None)
        assert promoted == 1 and [r.id for r in quiet.roles] == [1002]
        await bot.db.close()
    run(go())
