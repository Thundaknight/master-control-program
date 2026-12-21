"""Temporary game channels: a channel MCP makes for one round of a game and deletes when the round is over.

Every game can use one (Thunder, 2026-12-21): Decrypt the Grid, Grid Trivia, Recognizer Patrol and Disc Check for a
round, Glitch Hunt for one glitch (until it's captured or fades), Energy Surge for its seven days and Data Heist while
the vault is open. A game uses one when its category setting (`<game>_category_id`) is set. The channel is made in that category with no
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


_USUAL = object()


async def open_channel(guild, settings, game: str, name: str, fallback=_USUAL) -> tuple[Optional[object], bool]:
    """Where a new round of `game` posts: (channel, True) for a fresh temporary channel, else the game's usual
    channel and False. (None, False) when there's nowhere to post. `fallback` is that usual channel for a game
    without a `<game>_channel_id` setting (Decrypt uses the game channel, Glitch Hunt a random one of its list)."""
    category = category_of(guild, settings, game)
    if category is not None:
        try:
            channel = await guild.create_text_channel(name, category=category, reason=f"MCP: a {name} round")
            return channel, True
        except discord.HTTPException as exc:
            log.warning("%s: couldn't make a channel in %s, using the usual channel: %s", game, category.name, exc)
    if fallback is _USUAL:
        fallback = game_channel(guild, settings, f"{game}_channel_id")
    return fallback, False


def announce_channel(guild, settings, game: str):
    """Where a temporary round's result goes once its channel is deleted."""
    cid = settings.get(f"{game}_announce_channel_id") or settings.get("game_channel_id")
    return guild.get_channel(cid) if cid else None


async def remove(guild, channel_id: Optional[int], game: str) -> bool:
    """Delete a round's temporary channel. True once it's gone (or was already), False if Discord refused.

    The channel is looked up in the cache first, then fetched, so a channel the cache missed is still deleted."""
    if not channel_id:
        return True
    channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except discord.NotFound:
            return True
        except (discord.HTTPException, AttributeError) as exc:
            log.warning("%s: couldn't find the round channel %s to delete it: %s", game, channel_id, exc)
            return False
    try:
        await channel.delete(reason=f"MCP: the {game} round is over")
    except discord.NotFound:
        return True
    except discord.HTTPException as exc:
        log.warning("%s: couldn't delete the round channel %s: %s", game, channel_id, exc)
        return False
    log.info("%s: deleted the round channel %s", game, channel_id)
    return True


async def sweep(guild, db, table: str, game: str) -> None:
    """Delete temporary channels left behind by rounds that are already over.

    A round normally deletes its channel when it ends. If that was cut short (an error, a restart, Discord refusing),
    the channel would stay forever, so each game's loop calls this to retry. Only channels still on the server are
    tried, so a finished sweep costs nothing."""
    for row in await db.closed_temp_rounds(table, guild.id):
        if row["channel_id"] and guild.get_channel(row["channel_id"]) is not None:
            await remove(guild, row["channel_id"], game)
