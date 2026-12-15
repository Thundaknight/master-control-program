"""Server stats for the Stats tab: every message, media post, emoji, reaction and minute in voice.

Separate from Energy on purpose: there are no cooldowns and voice counts everyone in a voice channel (not only
unmuted members with company), so the numbers match what people see in the server. Counts are kept per Pacific
hour, member and channel (threads count in their parent channel). Channels left out of the Telemetry report
are left out here too, and so is the AFK channel. No message text is stored.
"""
from __future__ import annotations

import logging
from datetime import datetime

import discord
from discord.ext import commands, tasks

from .. import grid, stats
from .activity import COUNTED_TYPES, channel_ids

log = logging.getLogger("mcp")


def stats_channel(channel):
    """The channel a message counts in: a thread's parent, otherwise the channel itself."""
    return getattr(channel, "parent", None) or channel


def local_hour() -> tuple[str, int]:
    now = datetime.now(grid.ZONE)
    return now.date().isoformat(), now.hour


class ServerStats(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.voice_tick.start()

    async def cog_unload(self) -> None:
        self.voice_tick.cancel()

    async def excluded(self, guild_id: int) -> set[int]:
        return await self.bot.db.channels_flagged(guild_id, "excluded_from_report")

    @commands.Cog.listener("on_message")
    async def on_stats_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.type not in COUNTED_TYPES:
            return
        try:
            await self.record_message(message)
        except Exception:
            log.exception("Stats: couldn't count a message in %s", message.guild.id)

    async def record_message(self, message) -> bool:
        if channel_ids(message.channel) & await self.excluded(message.guild.id):
            return False
        kind = stats.media_kind(message.attachments, message.content)
        emoji = stats.emoji_in(message.content)
        counts = {"messages": 1, "emoji": sum(emoji.values())}
        if kind:
            counts[kind] = 1
        day, hour = local_hour()
        await self.bot.db.add_stats(message.guild.id, day, hour, message.author.id,
                                    stats_channel(message.channel).id, emojis=dict(emoji), **counts)
        return True

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None or payload.member is None or payload.member.bot:
            return
        try:
            await self.record_reaction(payload)
        except Exception:
            log.exception("Stats: couldn't count a reaction in %s", payload.guild_id)

    async def record_reaction(self, payload) -> bool:
        guild = payload.member.guild
        channel = guild.get_channel_or_thread(payload.channel_id) if hasattr(guild, "get_channel_or_thread") \
            else guild.get_channel(payload.channel_id)
        if channel is None or channel_ids(channel) & await self.excluded(guild.id):
            return False
        day, hour = local_hour()
        await self.bot.db.add_stats(guild.id, day, hour, payload.member.id, stats_channel(channel).id,
                                    emojis={stats.reaction_key(payload.emoji): 1}, emoji_kind="reaction", reactions=1)
        return True

    @tasks.loop(minutes=1)
    async def voice_tick(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.record_voice(guild)
            except Exception:
                log.exception("Stats: voice minute failed in %s", guild.id)

    @voice_tick.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def record_voice(self, guild) -> int:
        """One minute for everyone in voice right now (not bots, not the AFK channel). Returns how many."""
        excluded = await self.excluded(guild.id)
        afk_id = guild.afk_channel.id if guild.afk_channel else None
        day, hour = local_hour()
        counted = 0
        for vc in guild.voice_channels:
            if vc.id == afk_id or channel_ids(vc) & excluded:
                continue
            for member in vc.members:
                if member.bot:
                    continue
                streaming = bool(member.voice and member.voice.self_stream)
                await self.bot.db.add_stats(guild.id, day, hour, member.id, vc.id,
                                            voice_minutes=1, stream_minutes=int(streaming))
                counted += 1
        return counted


async def setup(bot):
    await bot.add_cog(ServerStats(bot))
