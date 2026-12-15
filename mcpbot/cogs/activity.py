"""Activity tracking: Energy from messages, media and voice.

Messages: one counted plain message per member per message cooldown (30 s), and one counted image, GIF or
file message per media cooldown (30 s), on separate timers; excluded channels earn nothing.
Voice: once a minute, everyone in a voice channel who is unmuted, undeafened, not in the AFK
channel and with at least one other person there earns an eligible voice minute. Every `voice_minutes`
eligible minutes is `voice_points` Energy (default 1 per 10); Go Live adds `stream_points` every
`stream_minutes` (default 1 per 10). A message with an image, GIF or file earns `media` instead of `message`. (The `xp` column is kept
equal to `energy`.)
"""
from __future__ import annotations

import logging
import time as clock

import discord
from discord.ext import commands, tasks

from .. import grid

log = logging.getLogger("mcp")

COUNTED_TYPES = (discord.MessageType.default, discord.MessageType.reply)


def channel_ids(channel) -> set[int]:
    """The IDs an exclusion can name for a channel: itself, its parent (threads) and its category."""
    ids = {channel.id}
    parent = getattr(channel, "parent", None)
    top = parent or channel
    ids.add(top.id)
    category_id = getattr(top, "category_id", None)
    if category_id:
        ids.add(category_id)
    return ids


def voice_eligible(member: discord.Member) -> bool:
    vs = member.voice
    return vs is not None and not (vs.self_mute or vs.self_deaf or vs.mute or vs.deaf)


class Activity(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._last_counted: dict[tuple[int, int, bool], float] = {}

    async def cog_load(self) -> None:
        self.voice_tick.start()

    async def cog_unload(self) -> None:
        self.voice_tick.cancel()

    # ---- messages ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.type not in COUNTED_TYPES:
            return
        try:
            await self.count_message(message)
        except Exception:
            log.exception("Activity: couldn't count a message in %s", message.guild.id)

    async def count_message(self, message: discord.Message) -> bool:
        guild_id, user_id = message.guild.id, message.author.id
        excluded = await self.bot.db.channels_flagged(guild_id, "excluded_from_xp")
        if channel_ids(message.channel) & excluded:
            return False
        w = grid.weights(await self.bot.db.get_xp_weights(guild_id))
        media = grid.is_media(message.attachments, message.content)
        key = (guild_id, user_id, media)             # plain messages and media messages have separate timers
        now = clock.monotonic()
        last = self._last_counted.get(key)
        if last is not None and now - last < w["media_cooldown" if media else "message_cooldown"]:
            return False
        self._last_counted[key] = now
        await self.bot.db.add_activity(
            guild_id, user_id, message.channel.id, grid.local_day().isoformat(),
            messages=1, media=int(media),
            xp=w["media"] if media else w["message"], energy=w["media"] if media else w["message"],
        )
        if isinstance(message.author, discord.Member):
            await self.bot.engine.check_promotion(message.author)
        return True

    # ---- voice ---------------------------------------------------------------------
    @tasks.loop(minutes=1)
    async def voice_tick(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.credit_voice(guild)
            except Exception:
                log.exception("Activity: voice credit failed in %s", guild.id)

    @voice_tick.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def credit_voice(self, guild: discord.Guild) -> int:
        """Credit one eligible voice minute to everyone who qualifies right now. Returns how many."""
        db = self.bot.db
        excluded = await db.channels_flagged(guild.id, "excluded_from_xp")
        w = grid.weights(await db.get_xp_weights(guild.id))
        day = grid.local_day().isoformat()
        afk_id = guild.afk_channel.id if guild.afk_channel else None
        credited = 0
        for vc in guild.voice_channels:
            if vc.id == afk_id or channel_ids(vc) & excluded:
                continue
            humans = [m for m in vc.members if not m.bot]
            if len(humans) < 2:
                continue
            for member in humans:
                if not voice_eligible(member):
                    continue
                row = await db.ensure_member(guild.id, member.id)
                xp = energy = 0
                voice_pending = row["voice_pending"] + 1
                if voice_pending >= w["voice_minutes"]:
                    xp += w["voice_points"]
                    energy += w["voice_points"]
                    voice_pending -= w["voice_minutes"]
                streaming = bool(member.voice.self_stream)
                stream_pending = row["stream_pending"] + (1 if streaming else 0)
                if stream_pending >= w["stream_minutes"]:
                    xp += w["stream_points"]
                    energy += w["stream_points"]
                    stream_pending -= w["stream_minutes"]
                await db.add_activity(
                    guild.id, member.id, vc.id, day,
                    voice_minutes=1, stream_minutes=1 if streaming else 0, xp=xp, energy=energy,
                    voice_pending=voice_pending, stream_pending=stream_pending,
                )
                credited += 1
                if xp:
                    await self.bot.engine.check_promotion(member)
        return credited


async def setup(bot):
    await bot.add_cog(Activity(bot))
