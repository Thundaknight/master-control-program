"""Temporary game channels: a channel MCP makes for one round of a game and deletes when the round is over.

A game uses one when its category setting (`<game>_category_id`) is set. The channel is made in that category with no
permission overrides of its own, so Discord keeps it synced to the category's permissions. When the round ends, the
game posts its result in the announcement channel (`<game>_announce_channel_id`, else the game channel) and then calls
`remove`. MCP needs Manage Channels in the category. If it can't make the channel, the game posts in its usual channel.
"""
from __future__ import annotations

import logging
from typing import Optional

import discord

from .surge import game_channel

log = logging.getLogger("mcp")


def category_of(guild, settings, game: str):
    """The category picked for `game`'s temporary channels, or None when it's off (or the category is gone)."""
    cid = settings.get(f"{game}_category_id")
    channel = guild.get_channel(cid) if cid else None
    return channel if channel is not None and channel.type == discord.ChannelType.category else None


async def open_channel(guild, settings, game: str, name: str) -> tuple[Optional[object], bool]:
    """Where a new round of `game` posts: (channel, True) for a fresh temporary channel, else the game's usual
    channel and False. (None, False) when there's nowhere to post."""
    category = category_of(guild, settings, game)
    if category is not None:
        try:
            channel = await guild.create_text_channel(name, category=category, reason=f"MCP: a {name} round")
            return channel, True
        except discord.HTTPException as exc:
            log.warning("%s: couldn't make a channel in %s, using the usual channel: %s", game, category.name, exc)
    return game_channel(guild, settings, f"{game}_channel_id"), False


def announce_channel(guild, settings, game: str):
    """Where a temporary round's result goes once its channel is deleted."""
    cid = settings.get(f"{game}_announce_channel_id") or settings.get("game_channel_id")
    return guild.get_channel(cid) if cid else None


async def remove(guild, channel_id: Optional[int], game: str) -> None:
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel is None:
        return
    try:
        await channel.delete(reason=f"MCP: the {game} round is over")
    except discord.NotFound:
        pass
    except discord.HTTPException as exc:
        log.warning("%s: couldn't delete the round channel %s: %s", game, channel_id, exc)
