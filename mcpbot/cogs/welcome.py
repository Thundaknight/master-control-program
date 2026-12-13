"""New members: Rank 1 role and the welcome message."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from ..common import render_welcome

log = logging.getLogger("mcp")


def channel_names(guild: discord.Guild) -> dict[str, int]:
    return {c.name: c.id for c in guild.channels}


class Welcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        try:
            await self.bot.db.ensure_member(member.guild.id, member.id, rank=1)
            await self.bot.engine.set_rank(member, 1, "join", from_rank=1, announce=False)
        except Exception:
            log.exception("Welcome: couldn't give Rank 1 in %s", member.guild.id)
        try:
            await self.send_welcome(member)
        except Exception:
            log.exception("Welcome: couldn't post the welcome in %s", member.guild.id)

    async def send_welcome(self, member: discord.Member, channel=None, test: bool = False) -> bool:
        """Post the welcome. `channel` overrides the configured one; `test` (the audit channel preview) pings
        nobody and is labelled as a test."""
        settings = await self.bot.db.get_settings(member.guild.id)
        if channel is None:
            if not settings["welcome_enabled"] or not settings["welcome_channel_id"]:
                return False
            channel = member.guild.get_channel(settings["welcome_channel_id"])
            if channel is None:
                return False
        text = render_welcome(
            settings["welcome_template"], user=member.mention, server=member.guild.name,
            channels=channel_names(member.guild),
        )
        if test:
            await channel.send("🧪 **Welcome message test** (what new members will see):\n\n" + text,
                               allowed_mentions=discord.AllowedMentions.none())
        else:
            await channel.send(text, allowed_mentions=discord.AllowedMentions(users=[member]))
        return True


async def setup(bot):
    await bot.add_cog(Welcome(bot))
