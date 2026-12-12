"""/mcp: admin commands. These stand in for the admin web page until it is built (phase 4).

Access: Discord Administrator, or the MCP admin role set with /mcp config adminrole.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional, Union

import discord
from discord import app_commands
from discord.ext import commands

from .. import grid
from .activity import channel_ids
from ..common import (
    DEFAULT_WELCOME, NO_PINGS, WELCOME_PLACEHOLDERS, BotError, audit, check_can_post, hierarchy_warnings,
    rank_role_name, require_admin, with_warnings,
)

log = logging.getLogger("mcp")

AnyChannel = Union[discord.TextChannel, discord.VoiceChannel, discord.CategoryChannel, discord.ForumChannel,
                   discord.StageChannel, discord.Thread]
WeightKey = Literal["message", "media_bonus", "message_cooldown", "voice_minutes_per_xp",
                    "stream_minutes_per_xp", "game_win"]

BACKFILL_TARGET = 5


class WelcomeTemplateModal(discord.ui.Modal, title="Welcome message"):
    def __init__(self, cog: "Admin", current: str):
        super().__init__()
        self.cog = cog
        self.template = discord.ui.TextInput(
            label="Message (placeholders: {user} {server} {channel:name})",
            style=discord.TextStyle.paragraph, default=current, max_length=1800,
        )
        self.add_item(self.template)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        value = self.template.value.strip()
        await self.cog.bot.db.set_setting(interaction.guild_id, "welcome_template",
                                          None if value == DEFAULT_WELCOME else value)
        await audit(self.cog.bot, interaction.guild, interaction.user, "Welcome message changed")
        await interaction.response.send_message("Welcome message saved. Use `/mcp welcome test` to preview it.",
                                                ephemeral=True)


@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
class Admin(commands.GroupCog, group_name="mcp", group_description="Master Control Program administration"):
    rank = app_commands.Group(name="rank", description="Rank roles and requirements")
    member = app_commands.Group(name="member", description="Manage a member's rank")
    xp = app_commands.Group(name="xp", description="XP weights and excluded channels")
    welcome = app_commands.Group(name="welcome", description="Welcome messages")
    config = app_commands.Group(name="config", description="Channels, admin role and rank rules")

    def __init__(self, bot):
        self.bot = bot
        self._sync_lock = asyncio.Lock()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        await require_admin(self.bot, interaction)
        return True

    # ---- /mcp rank -----------------------------------------------------------------
    @rank.command(name="list", description="Show every rank, its Discord role and requirements")
    async def rank_list(self, interaction: discord.Interaction):
        ranks = await self.bot.db.list_ranks(interaction.guild_id)
        lines = []
        for r in ranks:
            role = f"<@&{r['role_id']}>" if r["role_id"] else "*no role mapped*"
            lines.append(f"**{r['rank_number']}** · {role} · {grid.describe_requirement(r)}")
        floor = (await self.bot.db.get_settings(interaction.guild_id))["demotion_floor"]
        embed = discord.Embed(title="Grid ranks", description="\n".join(lines) or "No ranks yet.", colour=0x00F0FF)
        embed.set_footer(text=f"Ranks never drop below Rank {floor}.")
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=NO_PINGS)

    @rank.command(name="set", description="Map a rank to a Discord role and set its requirements (adds new ranks too)")
    @app_commands.describe(
        number="Rank number (1, 2, 3 ...)", role="The Discord role for this rank",
        min_messages="Lifetime messages needed", min_xp="Lifetime XP needed", min_energy="Lifetime Energy needed",
        min_wins="Decrypt the Grid wins needed", weekly_upkeep="Energy needed each week to keep this rank",
    )
    async def rank_set(
        self, interaction: discord.Interaction, number: app_commands.Range[int, 1, 100],
        role: Optional[discord.Role] = None, min_messages: Optional[app_commands.Range[int, 0]] = None,
        min_xp: Optional[app_commands.Range[int, 0]] = None, min_energy: Optional[app_commands.Range[int, 0]] = None,
        min_wins: Optional[app_commands.Range[int, 0]] = None,
        weekly_upkeep: Optional[app_commands.Range[int, 0]] = None,
    ):
        fields = {k: v for k, v in {
            "role_id": role.id if role else None, "min_messages": min_messages, "min_xp": min_xp,
            "min_energy": min_energy, "min_wins": min_wins, "weekly_upkeep": weekly_upkeep,
        }.items() if v is not None}
        if role is not None:
            if role.is_default():
                raise BotError("@everyone can't be a rank role.")
            taken = [r for r in await self.bot.db.list_ranks(interaction.guild_id)
                     if r["role_id"] == role.id and r["rank_number"] != number]
            if taken:
                raise BotError(f"{role.mention} is already the role for Rank {taken[0]['rank_number']}.")
        await self.bot.db.upsert_rank(interaction.guild_id, number, **fields)
        row = await self.bot.db.get_rank(interaction.guild_id, number)
        await audit(self.bot, interaction.guild, interaction.user, "Rank updated", f"Rank {number}",
                    grid.describe_requirement(row))
        name = rank_role_name(interaction.guild, row["role_id"], number)
        text = f"Rank {number} ({name}): {grid.describe_requirement(row)}."
        warnings = hierarchy_warnings(interaction.guild, [role]) if role else []
        await interaction.response.send_message(with_warnings(text, warnings), ephemeral=True)

    @rank.command(name="remove", description="Remove a rank (only the highest one)")
    async def rank_remove(self, interaction: discord.Interaction, number: app_commands.Range[int, 1, 100]):
        ranks = await self.bot.db.list_ranks(interaction.guild_id)
        if not ranks or ranks[-1]["rank_number"] != number:
            raise BotError("Only the highest rank can be removed, so the ranks stay numbered in order.")
        holders = [m for m in await self.bot.db.list_members(interaction.guild_id) if m["current_rank"] == number]
        if holders:
            raise BotError(f"{len(holders)} member(s) hold Rank {number}. Move them first with `/mcp member setrank`.")
        await self.bot.db.remove_rank(interaction.guild_id, number)
        await audit(self.bot, interaction.guild, interaction.user, "Rank removed", f"Rank {number}")
        await interaction.response.send_message(f"Rank {number} removed.", ephemeral=True)

    # ---- /mcp member ---------------------------------------------------------------
    @member.command(name="setrank", description="Set a member's rank by hand")
    async def member_setrank(self, interaction: discord.Interaction, member: discord.Member,
                             rank: app_commands.Range[int, 1, 100]):
        if member.bot:
            raise BotError("Bots don't hold ranks.")
        if await self.bot.db.get_rank(interaction.guild_id, rank) is None:
            raise BotError(f"There is no Rank {rank}. See `/mcp rank list`.")
        await interaction.response.defer(ephemeral=True)
        warnings = await self.bot.engine.set_rank(member, rank, "manual", actor=interaction.user)
        await interaction.followup.send(with_warnings(f"{member.mention} is now Rank {rank}.", warnings),
                                        ephemeral=True, allowed_mentions=NO_PINGS)

    @member.command(name="hold", description="Skip a member's weekly upkeep check for some days (0 to clear)")
    async def member_hold(self, interaction: discord.Interaction, member: discord.Member,
                          days: app_commands.Range[int, 0, 365]):
        await self.bot.db.ensure_member(interaction.guild_id, member.id)
        until = None
        if days:
            until = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
        await self.bot.db.set_hold(interaction.guild_id, member.id, until)
        await audit(self.bot, interaction.guild, interaction.user, "Upkeep hold", member.mention,
                    f"{days} days" if days else "cleared")
        if until:
            text = f"{member.mention} is on hold until {grid.discord_ts(datetime.fromisoformat(until), 'F')}."
        else:
            text = f"Hold cleared for {member.mention}."
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=NO_PINGS)

    # ---- /mcp xp -------------------------------------------------------------------
    @xp.command(name="show", description="Show XP weights and channels excluded from XP")
    async def xp_show(self, interaction: discord.Interaction):
        w = grid.weights(await self.bot.db.get_xp_weights(interaction.guild_id))
        excluded = await self.bot.db.channels_flagged(interaction.guild_id, "excluded_from_xp")
        lines = [f"`{k}`: {v}" for k, v in w.items()]
        lines.append("Excluded: " + (", ".join(f"<#{c}>" for c in sorted(excluded)) or "none"))
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @xp.command(name="weight", description="Change one XP weight")
    async def xp_weight(self, interaction: discord.Interaction, key: WeightKey,
                        value: app_commands.Range[int, 0, 10000]):
        stored = await self.bot.db.get_xp_weights(interaction.guild_id)
        stored[key] = value
        await self.bot.db.set_setting(interaction.guild_id, "xp_weights", json.dumps(stored))
        await audit(self.bot, interaction.guild, interaction.user, "XP weight changed", key, str(value))
        await interaction.response.send_message(f"`{key}` is now {grid.weights(stored)[key]}.", ephemeral=True)

    @xp.command(name="exclude", description="Stop a channel or category from earning XP")
    async def xp_exclude(self, interaction: discord.Interaction, channel: AnyChannel):
        await self.bot.db.set_channel_flag(interaction.guild_id, channel.id, "excluded_from_xp", True)
        await audit(self.bot, interaction.guild, interaction.user, "Excluded from XP", channel.mention)
        await interaction.response.send_message(f"{channel.mention} no longer earns XP.", ephemeral=True)

    @xp.command(name="include", description="Let an excluded channel or category earn XP again")
    async def xp_include(self, interaction: discord.Interaction, channel: AnyChannel):
        await self.bot.db.set_channel_flag(interaction.guild_id, channel.id, "excluded_from_xp", False)
        await audit(self.bot, interaction.guild, interaction.user, "Included in XP", channel.mention)
        await interaction.response.send_message(f"{channel.mention} earns XP again.", ephemeral=True)

    # ---- /mcp welcome --------------------------------------------------------------
    @welcome.command(name="channel", description="Where welcome messages are posted (empty turns them off)")
    async def welcome_channel(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        if channel is not None:
            check_can_post(channel, interaction.guild.me)
        gid = interaction.guild_id
        await self.bot.db.set_setting(gid, "welcome_channel_id", channel.id if channel else None)
        await self.bot.db.set_setting(gid, "welcome_enabled", 1 if channel else 0)
        await audit(self.bot, interaction.guild, interaction.user, "Welcome channel",
                    channel.mention if channel else "off")
        text = f"New members will be welcomed in {channel.mention}." if channel else "Welcome messages are off."
        await interaction.response.send_message(text, ephemeral=True)

    @welcome.command(name="edit", description="Edit the welcome message")
    async def welcome_edit(self, interaction: discord.Interaction):
        current = (await self.bot.db.get_settings(interaction.guild_id))["welcome_template"] or DEFAULT_WELCOME
        await interaction.response.send_modal(WelcomeTemplateModal(self, current))

    @welcome.command(name="test", description="Post the welcome message for yourself, here, only visible as a test")
    async def welcome_test(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("Welcome")
        await interaction.response.defer(ephemeral=True)
        await cog.send_welcome(interaction.user, channel=interaction.channel)
        help_text = "\n".join(f"`{p}`: {d}" for p, d in WELCOME_PLACEHOLDERS)
        await interaction.followup.send(f"Posted a test welcome here.\n\nPlaceholders:\n{help_text}", ephemeral=True)

    # ---- /mcp config ---------------------------------------------------------------
    @config.command(name="adminrole", description="A role whose holders can run MCP admin commands (empty clears)")
    async def config_adminrole(self, interaction: discord.Interaction, role: Optional[discord.Role] = None):
        if not interaction.user.guild_permissions.administrator:
            raise BotError("Only members with Administrator can change the MCP admin role.")
        if role is not None and role.is_default():
            raise BotError("@everyone can't be the admin role.")
        await self.bot.db.set_setting(interaction.guild_id, "admin_role_id", role.id if role else None)
        await audit(self.bot, interaction.guild, interaction.user, "Admin role", role.mention if role else "cleared")
        text = f"{role.mention} can now run MCP admin commands." if role else "MCP admin role cleared."
        await interaction.response.send_message(text + " Administrators always can.", ephemeral=True,
                                                allowed_mentions=NO_PINGS)

    @config.command(name="auditlog", description="Channel where every MCP change is logged")
    async def config_auditlog(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        if channel is not None:
            check_can_post(channel, interaction.guild.me)
        await self.bot.db.set_setting(interaction.guild_id, "audit_channel_id", channel.id if channel else None)
        await audit(self.bot, interaction.guild, interaction.user, "Audit channel",
                    channel.mention if channel else "cleared")
        await interaction.response.send_message("Audit channel saved.", ephemeral=True)

    @config.command(name="promotions", description="Where rank upgrades are announced (empty turns them off)")
    async def config_promotions(self, interaction: discord.Interaction,
                                channel: Optional[discord.TextChannel] = None,
                                announce_demotions: Optional[bool] = None):
        gid = interaction.guild_id
        if channel is not None:
            check_can_post(channel, interaction.guild.me)
        await self.bot.db.set_setting(gid, "promo_channel_id", channel.id if channel else None)
        if announce_demotions is not None:
            await self.bot.db.set_setting(gid, "announce_demotions", int(announce_demotions))
        await audit(self.bot, interaction.guild, interaction.user, "Promotion announcements",
                    channel.mention if channel else "off")
        await interaction.response.send_message("Promotion announcements saved.", ephemeral=True)

    @config.command(name="upkeep", description="Demotion floor and midweek upkeep warnings")
    @app_commands.describe(floor="Lowest rank the weekly check can drop anyone to",
                           warnings="DM members on Thursday when they are behind on upkeep")
    async def config_upkeep(self, interaction: discord.Interaction,
                            floor: Optional[app_commands.Range[int, 1, 100]] = None,
                            warnings: Optional[Literal["off", "dm"]] = None):
        gid = interaction.guild_id
        if floor is not None:
            await self.bot.db.set_setting(gid, "demotion_floor", floor)
        if warnings is not None:
            await self.bot.db.set_setting(gid, "upkeep_warning", warnings)
        s = await self.bot.db.get_settings(gid)
        await audit(self.bot, interaction.guild, interaction.user, "Upkeep settings",
                    details=f"floor {s['demotion_floor']}, warnings {s['upkeep_warning']}")
        await interaction.response.send_message(
            f"Demotion floor: Rank {s['demotion_floor']}. Midweek warnings: {s['upkeep_warning']}.", ephemeral=True)

    @config.command(name="show", description="Show MCP's settings")
    async def config_show(self, interaction: discord.Interaction):
        s = await self.bot.db.get_settings(interaction.guild_id)

        def ch(cid):
            return f"<#{cid}>" if cid else "not set"

        embed = discord.Embed(title="Master Control Program settings", colour=0x00F0FF)
        embed.add_field(name="Admin role", value=f"<@&{s['admin_role_id']}>" if s["admin_role_id"] else "not set")
        embed.add_field(name="Audit log", value=ch(s["audit_channel_id"]))
        embed.add_field(name="Welcome", value=ch(s["welcome_channel_id"]) if s["welcome_enabled"] else "off")
        embed.add_field(name="Promotions", value=ch(s["promo_channel_id"]))
        embed.add_field(name="Demotions announced", value="yes" if s["announce_demotions"] else "no")
        embed.add_field(name="Demotion floor", value=f"Rank {s['demotion_floor']}")
        embed.add_field(name="Upkeep warnings", value=s["upkeep_warning"])
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=NO_PINGS)

    # ---- /mcp sync -----------------------------------------------------------------
    @app_commands.command(name="sync", description="First-run setup: adopt rank roles, give Rank 1, and backfill Rank 2")
    async def sync(self, interaction: discord.Interaction):
        if self._sync_lock.locked():
            raise BotError("A sync is already running.")
        ranks = await self.bot.db.list_ranks(interaction.guild_id)
        missing = [r["rank_number"] for r in ranks if r["rank_number"] <= 2 and r["role_id"] is None]
        if missing:
            raise BotError("Map Ranks 1 and 2 to Discord roles first with `/mcp rank set`.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self._sync_lock:
            adopted, started, promoted = await self.run_sync(interaction.guild, interaction.user)
        await interaction.followup.send(
            f"Sync complete. Kept {adopted} existing rank(s), gave Rank 1 to {started} member(s), and moved "
            f"{promoted} member(s) with {BACKFILL_TARGET}+ past messages to Rank 2.", ephemeral=True)

    async def run_sync(self, guild: discord.Guild, actor) -> tuple[int, int, int]:
        db, engine = self.bot.db, self.bot.engine
        ranks = await db.list_ranks(guild.id)
        role_rank = {r["role_id"]: r["rank_number"] for r in ranks if r["role_id"]}
        adopted = started = 0
        for member in guild.members:
            if member.bot:
                continue
            held = [role_rank[r.id] for r in member.roles if r.id in role_rank]
            row = await db.ensure_member(guild.id, member.id)
            if held:
                rank = max(held)
                await engine.set_rank(member, rank, "sync", actor=actor, ranks=ranks,
                                      from_rank=row["current_rank"], announce=False)
                adopted += 1
            else:
                await engine.set_rank(member, 1, "sync", actor=actor, ranks=ranks,
                                      from_rank=row["current_rank"], announce=False)
                started += 1
        promoted = await self.backfill_rank2(guild, actor, ranks)
        await audit(self.bot, guild, actor, "Sync run",
                    details=f"{adopted} kept, {started} given Rank 1, {promoted} backfilled to Rank 2")
        return adopted, started, promoted

    async def backfill_rank2(self, guild: discord.Guild, actor, ranks) -> int:
        """Read message history only to find Rank 1 members who already have 5 messages. No XP is
        given for old messages: they just start at Rank 2."""
        db = self.bot.db
        waiting = {m["user_id"] for m in await db.list_members(guild.id) if m["current_rank"] < 2}
        if not waiting:
            return 0
        excluded = await db.channels_flagged(guild.id, "excluded_from_xp")
        counts: dict[int, int] = {}
        me = guild.me
        rooms = [*guild.text_channels, *guild.voice_channels, *guild.threads]
        for room in rooms:
            if not waiting:
                break
            if channel_ids(room) & excluded:
                continue
            perms = room.permissions_for(me)
            if not (perms.view_channel and perms.read_message_history):
                continue
            try:
                async for msg in room.history(limit=None, oldest_first=False):
                    uid = msg.author.id
                    if uid not in waiting or msg.author.bot:
                        continue
                    counts[uid] = counts.get(uid, 0) + 1
                    if counts[uid] >= BACKFILL_TARGET:
                        waiting.discard(uid)
                        if not waiting:
                            break
            except discord.HTTPException as exc:
                log.warning("Backfill: couldn't read %s: %s", room.id, exc)
        promoted = 0
        for uid, n in counts.items():
            member = guild.get_member(uid)
            if n >= BACKFILL_TARGET and member is not None:
                await self.bot.engine.set_rank(member, 2, "backfill", actor=actor, ranks=ranks, announce=False)
                promoted += 1
        return promoted


async def setup(bot):
    await bot.add_cog(Admin(bot))
