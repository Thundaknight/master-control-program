"""Glitch Hunt: Capture buttons that appear at random times in random channels.

A day's glitch times are drawn when the day starts (or when the bot first runs that day) and kept in the database.
At its time a glitch posts as an embed with a Capture button in a random channel from the admin's list (or the game
channel). The first press wins its Cipher Shards; the post then shows who caught it. A glitch nobody catches fades
after a few minutes. With a temporary channel category set, each glitch gets its own
#glitch-hunt channel instead, which lives only while the glitch is up: a capture is announced in the announcement
channel, and the channel is deleted on the next minute's check after the glitch is captured or fades (so the winner
still sees their private reply). The button's custom_id is fixed, so it keeps working after a restart. Rules live in ../glitch.py.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import glitch as rules
from .. import grid, rankbonus
from ..common import NO_PINGS, post_embed
from ..trivia import parse_days
from . import gamechannel

log = logging.getLogger("mcp")

BUTTON_ID = "mcp:glitch:capture"
COLOUR = 0xFF2E88
CAUGHT_COLOUR = 0x00FF88
FADED_COLOUR = 0x3A3F55


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def glitch_embed(row, now: Optional[datetime] = None, template: Optional[str] = None,
                 minutes: Optional[int] = None, rank_bonus: Optional[tuple[int, int]] = None) -> discord.Embed:
    """The glitch post in any state: up, caught or faded. `template` is the admin's text for a glitch that's up
    (posttext), None for the built-in."""
    if row["winner_id"]:
        return discord.Embed(
            title="✅ Glitch captured",
            description=f"<@{row['winner_id']}> captured it and won **{row['reward']}** Cipher Shards.",
            colour=CAUGHT_COLOUR)
    if row["ended"]:
        return discord.Embed(title="💨 Glitch faded", description="Nobody captured it in time. Stay alert.",
                             colour=FADED_COLOUR)
    expires = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else (now or utcnow())
    return post_embed("glitch", template, {
        "flavour": rules.flavour(row["id"]), "reward": row["reward"],
        "rank_bonus": rankbonus.phrase("glitch", rank_bonus), "fades": f"<t:{int(expires.timestamp())}:R>",
        "minutes": minutes if minutes is not None else ""}, COLOUR)


def done_view(label: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, disabled=True,
                                    custom_id=BUTTON_ID))
    return view


class CaptureView(discord.ui.View):
    def __init__(self, cog: "GlitchHunt"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Capture", emoji="⚡", style=discord.ButtonStyle.danger, custom_id=BUTTON_ID)
    async def capture(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.capture(interaction)


class GlitchHunt(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.view = CaptureView(self)

    async def cog_load(self) -> None:
        self.bot.add_view(self.view)
        self.loop.start()

    async def cog_unload(self) -> None:
        self.loop.cancel()
        self.view.stop()

    @tasks.loop(minutes=1)
    async def loop(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.tick(guild)
            except Exception:
                log.exception("Glitch Hunt: tick failed in %s", guild.id)

    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None,
                   rng: Optional[random.Random] = None) -> None:
        now = now or utcnow()
        settings = await self.bot.db.get_settings(guild.id)
        if settings["glitch_enabled"]:
            await self.draw_day(guild, settings, now, rng)
        await self.post_due(guild, settings, now, rng)
        await self.fade_expired(guild, now)
        await gamechannel.sweep(guild, self.bot.db, "glitches", "Glitch Hunt")   # channels of glitches that ended
        await self.remove_old(guild, settings, now)

    async def run_now(self, guild: discord.Guild) -> str:
        """For the admin page: post one glitch right now, even with Glitch Hunt off."""
        db = self.bot.db
        now = utcnow()
        settings = await db.get_settings(guild.id)
        reward = rules.reward(settings["glitch_min_reward"], settings["glitch_max_reward"])
        glitch_id = await db.add_glitch(guild.id, grid.local_day(now).isoformat(), iso(now), reward)
        await self.post_due(guild, {**settings, "glitch_enabled": 1}, now)
        row = await db.get_glitch(glitch_id)
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if not row["message_id"] or channel is None:
            return "No channel to post in. Add Glitch Hunt channels or set the game channel."
        return f"A glitch worth {reward} Cipher Shards appeared in #{channel.name}."

    async def draw_day(self, guild: discord.Guild, settings, now: datetime,
                       rng: Optional[random.Random] = None) -> int:
        """Draw today's glitch times, once a day. Returns how many were added."""
        db = self.bot.db
        today = grid.local_day(now)
        if today.weekday() not in parse_days(settings["glitch_days"]):
            return 0                     # not a glitch day (not marked, so turning the day on later still works)
        if not await db.glitch_day_drawn(guild.id, today.isoformat()):
            return 0
        rng = rng or random.Random()
        count = rules.daily_count(settings["glitch_per_day"], settings["glitch_max_per_day"], rng)
        times = rules.spawn_times(today, grid.ZONE, count, settings["glitch_start_hour"],
                                  settings["glitch_end_hour"], rng, after=now)
        for at in times:
            reward = rules.reward(settings["glitch_min_reward"], settings["glitch_max_reward"], rng)
            await db.add_glitch(guild.id, today.isoformat(), iso(at), reward)
        return len(times)

    def channel_for(self, guild: discord.Guild, settings, flagged: set[int],
                    rng: Optional[random.Random] = None):
        """A random channel from the admin's list where MCP can post, or the game channel."""
        usable = []
        for cid in sorted(flagged):
            channel = guild.get_channel(cid)
            if channel is None or not hasattr(channel, "send"):
                continue
            perms = channel.permissions_for(guild.me)
            if perms.view_channel and perms.send_messages and perms.embed_links:
                usable.append(cid)
        cid = rules.pick_channel(usable, settings["game_channel_id"], rng)
        return guild.get_channel(cid) if cid else None

    async def post_due(self, guild: discord.Guild, settings, now: datetime,
                       rng: Optional[random.Random] = None) -> None:
        db = self.bot.db
        flagged = await db.channels_flagged(guild.id, "glitch_spawn")
        for row in await db.due_glitches(iso(now)):
            if row["server_id"] != guild.id:
                continue
            late = now - datetime.fromisoformat(row["spawn_at"]) > timedelta(minutes=settings["glitch_minutes"])
            if not settings["glitch_enabled"] or late or row["day"] != grid.local_day(now).isoformat():
                await db.update_glitch(row["id"], ended=1)       # missed while off or down: skip it
                continue
            channel, temp = await gamechannel.open_channel(guild, settings, "glitch", "glitch-hunt",
                                                           fallback=self.channel_for(guild, settings, flagged, rng))
            if channel is None:
                await db.update_glitch(row["id"], ended=1)
                log.warning("Glitch Hunt: no channel to post in for %s", guild.id)
                continue
            expires = now + timedelta(minutes=settings["glitch_minutes"])
            await db.update_glitch(row["id"], posted_at=iso(now), expires_at=iso(expires), channel_id=channel.id,
                                   temp_channel=int(temp))
            row = await db.get_glitch(row["id"])
            try:
                message = await channel.send(embed=glitch_embed(row, now, settings["post_glitch"], settings["glitch_minutes"],
                                                                  rankbonus.span(settings, "glitch")),
                                               view=self.view, allowed_mentions=NO_PINGS)
            except discord.HTTPException as exc:
                log.warning("Glitch Hunt: couldn't post in #%s: %s", getattr(channel, "name", "?"), exc)
                await db.update_glitch(row["id"], ended=1)
                if temp:
                    await gamechannel.remove(guild, channel.id, "Glitch Hunt")
                continue
            await db.update_glitch(row["id"], message_id=message.id)

    async def fade_expired(self, guild: discord.Guild, now: datetime) -> None:
        db = self.bot.db
        for row in await db.expired_glitches(iso(now)):
            if row["server_id"] != guild.id:
                continue
            await db.update_glitch(row["id"], ended=1)
            await self.refresh(guild, row["id"])

    async def remove_old(self, guild: discord.Guild, settings, now: datetime) -> int:
        """Delete glitch posts a while (60 minutes by default) after they were captured or faded. Returns how many."""
        minutes = settings["glitch_delete_minutes"]
        if not minutes:
            return 0
        db = self.bot.db
        removed = 0
        for row in await db.glitches_to_remove(guild.id, iso(now - timedelta(minutes=minutes))):
            channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
            if channel is not None:
                try:
                    await channel.get_partial_message(row["message_id"]).delete()
                except discord.NotFound:
                    pass                                   # someone already deleted it
                except discord.HTTPException as exc:
                    log.warning("Glitch Hunt: couldn't remove glitch %s: %s", row["id"], exc)
                    continue                               # try again next minute
            await db.update_glitch(row["id"], removed_at=iso(now))
            removed += 1
        return removed

    async def refresh(self, guild: discord.Guild, glitch_id: int) -> None:
        row = await self.bot.db.get_glitch(glitch_id)
        if row is None or not row["message_id"]:
            return
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None:
            return
        view = done_view("Captured" if row["winner_id"] else "Faded") if row["ended"] else self.view
        try:
            settings = await self.bot.db.get_settings(guild.id)
            embed = glitch_embed(row, template=settings["post_glitch"], minutes=settings["glitch_minutes"],
                                 rank_bonus=rankbonus.span(settings, "glitch"))
            await channel.get_partial_message(row["message_id"]).edit(embed=embed, view=view)
        except discord.HTTPException as exc:
            log.warning("Glitch Hunt: couldn't edit glitch %s: %s", glitch_id, exc)

    async def capture(self, interaction: discord.Interaction, now: Optional[datetime] = None) -> None:
        db = self.bot.db
        row = await db.glitch_by_message(interaction.message.id)
        if row is None or row["ended"]:
            await interaction.response.send_message("Too late: this glitch is gone.", ephemeral=True)
            return
        now = now or utcnow()
        times = await rankbonus.for_member(db, await db.get_settings(interaction.guild_id), "glitch",
                                           interaction.guild_id, interaction.user.id)
        reward = row["reward"] * times
        if not await db.claim_glitch(row["id"], interaction.user.id, iso(now), reward):
            await interaction.response.send_message("Too slow: another program captured it first.", ephemeral=True)
            return
        balance = await db.change_shards(interaction.guild_id, interaction.user.id, reward,
                                         f"Glitch Hunt {row['id']}")
        how = f" ({row['reward']} × your x{times} rank multiplier)" if times > 1 else ""
        await interaction.response.send_message(
            f"⚡ Captured! You won **{reward}** Cipher Shards{how}. You now have **{balance}**.", ephemeral=True)
        await self.refresh(interaction.guild, row["id"])
        if row["temp_channel"]:
            await self.announce_capture(interaction.guild, row["id"])

    async def announce_capture(self, guild: discord.Guild, glitch_id: int) -> None:
        """A glitch in a temporary channel: its channel is about to go, so the capture posts in the announcement
        channel. A glitch that fades isn't announced."""
        settings = await self.bot.db.get_settings(guild.id)
        channel = gamechannel.announce_channel(guild, settings, "glitch")
        if channel is None:
            return
        try:
            await channel.send(embed=glitch_embed(await self.bot.db.get_glitch(glitch_id)), allowed_mentions=NO_PINGS)
        except discord.HTTPException as exc:
            log.warning("Glitch Hunt: couldn't announce the capture of glitch %s: %s", glitch_id, exc)


async def setup(bot):
    await bot.add_cog(GlitchHunt(bot))
