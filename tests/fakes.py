"""Small stand-ins for Discord objects, so tests run with no token and no network."""
from __future__ import annotations

import asyncio

import discord
from types import SimpleNamespace

from mcpbot.db import Database
from mcpbot.engine import RankEngine

SERVER = 111


def run(coro):
    return asyncio.run(coro)


class FakeRole:
    def __init__(self, id, name):
        self.id, self.name = id, name
        self.mention = f"<@&{id}>"
        self.managed = False

    def is_default(self):
        return False

    def __eq__(self, other):
        return isinstance(other, FakeRole) and other.id == self.id

    def __hash__(self):
        return hash(self.id)


class FakeChannel:
    def __init__(self, id, name="general", category_id=None, members=()):
        self.id, self.name, self.category_id = id, name, category_id
        self.mention = f"<#{id}>"
        self.members = list(members)
        self.sent = []

    async def send(self, content=None, **kwargs):
        self.sent.append(content)

    def permissions_for(self, member):
        return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True, read_message_history=True)


class FakeMember:
    def __init__(self, id, guild, roles=(), bot=False, voice=None):
        self.id, self.guild, self.bot = id, guild, bot
        self.roles = list(roles)
        self.mention = f"<@{id}>"
        self.display_name = f"user{id}"
        self.voice = voice
        self.dms = []
        self.guild_permissions = SimpleNamespace(administrator=False, manage_roles=True)

    async def add_roles(self, *roles, reason=None):
        for r in roles:
            if r not in self.roles:
                self.roles.append(r)

    async def remove_roles(self, *roles, reason=None):
        self.roles = [r for r in self.roles if r not in roles]

    async def send(self, text):
        self.dms.append(text)


def voice_state(**kw):
    base = dict(self_mute=False, self_deaf=False, mute=False, deaf=False, self_stream=False)
    base.update(kw)
    return SimpleNamespace(**base)


class FakeGuild:
    def __init__(self):
        self.id = SERVER
        self.name = "Example Server"
        self.roles = {}
        self.members_by_id = {}
        self.channels_by_id = {}
        self.voice_channels = []
        self.afk_channel = None
        self.me = SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=True), top_role=None)

    @property
    def members(self):
        return list(self.members_by_id.values())

    @property
    def channels(self):
        return list(self.channels_by_id.values())

    def add_role(self, id, name):
        self.roles[id] = FakeRole(id, name)
        return self.roles[id]

    def add_member(self, id, **kw):
        m = FakeMember(id, self, **kw)
        self.members_by_id[id] = m
        return m

    def add_channel(self, ch):
        self.channels_by_id[ch.id] = ch
        return ch

    def get_role(self, id):
        return self.roles.get(id)

    def get_member(self, id):
        return self.members_by_id.get(id)

    def get_channel(self, id):
        return self.channels_by_id.get(id)

    async def fetch_channel(self, id):
        """Like Discord's: channels the cache missed (`uncached`) are found, anything else is Unknown Channel."""
        channel = getattr(self, "uncached", {}).get(id)
        if channel is None:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")
        return channel


async def make_bot():
    bot = SimpleNamespace()
    bot.db = await Database.open(":memory:")
    bot.engine = RankEngine(bot)
    bot.guilds = []
    return bot


async def mapped_guild(bot, ranks=10):
    """A guild whose ranks 1..N are seeded with defaults and mapped to roles 1001..100N."""
    from mcpbot import grid
    guild = FakeGuild()
    await bot.db.seed_ranks(guild.id, grid.DEFAULT_RANKS)
    for n in range(1, ranks + 1):
        guild.add_role(1000 + n, f"Role{n}")
        await bot.db.upsert_rank(guild.id, n, role_id=1000 + n)
    bot.guilds = [guild]
    return guild
