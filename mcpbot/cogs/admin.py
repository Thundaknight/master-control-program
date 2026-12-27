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

from .. import grid, home
from .activity import channel_ids
from ..common import (
    DEFAULT_WELCOME, NO_PINGS, WELCOME_PLACEHOLDERS, BotError, audit, check_can_post, hierarchy_warnings,
    rank_role_name, require_admin, with_warnings,
)

log = logging.getLogger("mcp")

AnyChannel = Union[discord.TextChannel, discord.VoiceChannel, discord.CategoryChannel, discord.ForumChannel,
                   discord.StageChannel, discord.Thread]
WeightKey = Literal["message", "media", "message_cooldown", "media_cooldown", "voice_points", "voice_minutes",
                    "stream_points", "stream_minutes", "game_win"]

BACKFILL_TARGET = 5


def need_gemini(guild_id: int, enabled: bool) -> None:
    """Refuse to turn a Gemini feature on in a server that can't use Gemini (home.py)."""
    if enabled and not home.is_home(guild_id):
        raise BotError(home.NO_AI)


class WelcomeTemplateModal(discord.ui.Modal, title="Welcome message"):
    def __init__(self, cog: "Admin", current: str):
        super().__init__()
        self.cog = cog
        self.template = discord.ui.TextInput(
            label="Message ({user} {server} {channel:name})",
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
    xp = app_commands.Group(name="energy", description="Energy weights and channels that earn none")
    welcome = app_commands.Group(name="welcome", description="Welcome messages")
    config = app_commands.Group(name="config", description="Channels, admin role and rank rules")
    report = app_commands.Group(name="report", description="The daily Telemetry Report")
    game = app_commands.Group(name="game", description="Decrypt the Grid and Cipher Shards")
    renames = app_commands.Group(name="rename", description="Cipher Shard renames and the name filter")
    rewards = app_commands.Group(name="rewards", description="The Rewards shop and the mute reward")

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
        min_messages="Lifetime messages needed", min_energy="Lifetime Energy needed",
        min_wins="Decrypt the Grid wins needed", weekly_upkeep="Energy needed each week to keep this rank",
    )
    async def rank_set(
        self, interaction: discord.Interaction, number: app_commands.Range[int, 1, 100],
        role: Optional[discord.Role] = None, min_messages: Optional[app_commands.Range[int, 0]] = None,
        min_energy: Optional[app_commands.Range[int, 0]] = None,
        min_wins: Optional[app_commands.Range[int, 0]] = None,
        weekly_upkeep: Optional[app_commands.Range[int, 0]] = None,
    ):
        fields = {k: v for k, v in {
            "role_id": role.id if role else None, "min_messages": min_messages,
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
    @xp.command(name="show", description="Show Energy weights and channels that earn no Energy")
    async def xp_show(self, interaction: discord.Interaction):
        w = grid.weights(await self.bot.db.get_xp_weights(interaction.guild_id))
        excluded = await self.bot.db.channels_flagged(interaction.guild_id, "excluded_from_xp")
        lines = [f"`{k}`: {v}" for k, v in w.items()]
        lines.append("Excluded: " + (", ".join(f"<#{c}>" for c in sorted(excluded)) or "none"))
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @xp.command(name="weight", description="Change one Energy weight")
    async def xp_weight(self, interaction: discord.Interaction, key: WeightKey,
                        value: app_commands.Range[int, 0, 10000]):
        if key in grid.MINUTE_KEYS and value < 1:
            raise BotError("Minutes must be 1 or more.")
        stored = grid.weights(await self.bot.db.get_xp_weights(interaction.guild_id))   # drops old key names
        stored[key] = value
        await self.bot.db.set_setting(interaction.guild_id, "xp_weights", json.dumps(stored))
        await audit(self.bot, interaction.guild, interaction.user, "Energy weight changed", key, str(value))
        await interaction.response.send_message(f"`{key}` is now {grid.weights(stored)[key]}.", ephemeral=True)

    @xp.command(name="exclude", description="Stop a channel or category from earning Energy")
    async def xp_exclude(self, interaction: discord.Interaction, channel: AnyChannel):
        await self.bot.db.set_channel_flag(interaction.guild_id, channel.id, "excluded_from_xp", True)
        await audit(self.bot, interaction.guild, interaction.user, "Excluded from Energy", channel.mention)
        await interaction.response.send_message(f"{channel.mention} no longer earns Energy.", ephemeral=True)

    @xp.command(name="include", description="Let an excluded channel or category earn Energy again")
    async def xp_include(self, interaction: discord.Interaction, channel: AnyChannel):
        await self.bot.db.set_channel_flag(interaction.guild_id, channel.id, "excluded_from_xp", False)
        await audit(self.bot, interaction.guild, interaction.user, "Included in Energy", channel.mention)
        await interaction.response.send_message(f"{channel.mention} earns Energy again.", ephemeral=True)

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

    @welcome.command(name="test", description="Post the welcome message, with you as the new member, in the audit channel")
    async def welcome_test(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("Welcome")
        settings = await self.bot.db.get_settings(interaction.guild_id)
        channel = interaction.guild.get_channel(settings["audit_channel_id"]) if settings["audit_channel_id"] else None
        if channel is None:
            raise BotError("Set an audit channel first with `/mcp config auditlog`: the test is posted there.")
        check_can_post(channel, interaction.guild.me)
        await interaction.response.defer(ephemeral=True)
        await cog.send_welcome(interaction.user, channel=channel, test=True)
        help_text = "\n".join(f"`{p}`: {d}" for p, d in WELCOME_PLACEHOLDERS)
        await interaction.followup.send(f"Posted a test welcome in {channel.mention} (no pings).\n\n"
                                        f"Placeholders:\n{help_text}", ephemeral=True)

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

    # ---- /mcp report ---------------------------------------------------------------
    @report.command(name="channel", description="Where the Telemetry report posts at 9 AM Pacific (empty turns it off)")
    async def report_channel(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        if channel is not None:
            check_can_post(channel, interaction.guild.me)
        gid = interaction.guild_id
        await self.bot.db.set_setting(gid, "report_channel_id", channel.id if channel else None)
        await self.bot.db.set_setting(gid, "report_enabled", 1 if channel else 0)
        await audit(self.bot, interaction.guild, interaction.user, "Telemetry channel",
                    channel.mention if channel else "off")
        text = (f"The Telemetry report will post in {channel.mention} every day at 9 AM Pacific."
                if channel else "The Telemetry report is off.")
        await interaction.response.send_message(text, ephemeral=True)

    @report.command(name="ai", description="Turn Gemini's quips on or off (built-in quips are used otherwise)")
    async def report_ai(self, interaction: discord.Interaction, enabled: bool):
        need_gemini(interaction.guild_id, enabled)
        await self.bot.db.set_setting(interaction.guild_id, "report_ai", int(enabled))
        await audit(self.bot, interaction.guild, interaction.user, "Telemetry AI quips", "on" if enabled else "off")
        await interaction.response.send_message(f"Gemini quips are {'on' if enabled else 'off'}.", ephemeral=True)

    @report.command(name="thresholds", description="Activity units where each Grid status starts, e.g. 40,100,200,350")
    async def report_thresholds(self, interaction: discord.Interaction, values: str):
        from ..telemetry import parse_thresholds
        try:
            parsed = parse_thresholds(values)
        except ValueError as exc:
            raise BotError(str(exc)) from None
        text = ",".join(str(n) for n in parsed)
        await self.bot.db.set_setting(interaction.guild_id, "report_thresholds", text)
        await audit(self.bot, interaction.guild, interaction.user, "Telemetry thresholds", text)
        await interaction.response.send_message(f"Grid status thresholds: {text}.", ephemeral=True)

    @report.command(name="memberrole", description="A role whose channels count as public in the report")
    async def report_memberrole(self, interaction: discord.Interaction, role: Optional[discord.Role] = None):
        await self.bot.db.set_setting(interaction.guild_id, "report_member_role_id", role.id if role else None)
        await audit(self.bot, interaction.guild, interaction.user, "Telemetry member role",
                    role.mention if role else "cleared")
        await interaction.response.send_message("Saved.", ephemeral=True)

    @report.command(name="exclude", description="Leave a channel or category out of the report")
    async def report_exclude(self, interaction: discord.Interaction, channel: AnyChannel):
        await self.bot.db.set_channel_flag(interaction.guild_id, channel.id, "excluded_from_report", True)
        await audit(self.bot, interaction.guild, interaction.user, "Excluded from Telemetry", channel.mention)
        await interaction.response.send_message(f"{channel.mention} is left out of the report.", ephemeral=True)

    @report.command(name="include", description="Count an excluded channel or category in the report again")
    async def report_include(self, interaction: discord.Interaction, channel: AnyChannel):
        await self.bot.db.set_channel_flag(interaction.guild_id, channel.id, "excluded_from_report", False)
        await audit(self.bot, interaction.guild, interaction.user, "Included in Telemetry", channel.mention)
        await interaction.response.send_message(f"{channel.mention} counts in the report again.", ephemeral=True)

    @report.command(name="watch", description="Add a sector watch: count images, videos, messages or voice in a place")
    async def report_watch(self, interaction: discord.Interaction, channel: AnyChannel,
                           kind: Literal["images", "videos", "messages", "voice", "all"]):
        try:
            await self.bot.db.add_watch(interaction.guild_id, channel.id, kind)
        except Exception:
            raise BotError("That watch already exists.") from None
        await audit(self.bot, interaction.guild, interaction.user, "Sector watch added", channel.mention, kind)
        await interaction.response.send_message(f"Watching {kind} in {channel.mention}.", ephemeral=True)

    @report.command(name="unwatch", description="Remove a sector watch (see /mcp report show for numbers)")
    async def report_unwatch(self, interaction: discord.Interaction, watch: app_commands.Range[int, 1]):
        if not await self.bot.db.remove_watch(interaction.guild_id, watch):
            raise BotError("No watch with that number.")
        await audit(self.bot, interaction.guild, interaction.user, "Sector watch removed", f"#{watch}")
        await interaction.response.send_message("Watch removed.", ephemeral=True)

    @report.command(name="show", description="Show the Telemetry settings and sector watches")
    async def report_show(self, interaction: discord.Interaction):
        gid = interaction.guild_id
        s = await self.bot.db.get_settings(gid)
        excluded = await self.bot.db.channels_flagged(gid, "excluded_from_report")
        watches = await self.bot.db.list_watches(gid)
        lines = [
            "Channel: " + (f"<#{s['report_channel_id']}>" if s["report_enabled"] and s["report_channel_id"] else "off"),
            f"Gemini quips: {'on' if s['report_ai'] and home.is_home(gid) else 'off'}",
            f"Live streams: {'on' if s['report_streams'] else 'off'}",
            f"Thresholds: {s['report_thresholds']}",
            "Member role: " + (f"<@&{s['report_member_role_id']}>" if s["report_member_role_id"] else "none"),
            "Excluded: " + (", ".join(f"<#{c}>" for c in sorted(excluded)) or "none"),
            "Watches: " + ("; ".join(f"#{w['id']} {w['kind']} in <#{w['target_id']}>" for w in watches) or "none"),
        ]
        await interaction.response.send_message("\n".join(lines), ephemeral=True, allowed_mentions=NO_PINGS)

    @report.command(name="test", description="Post yesterday's report in the audit channel now")
    async def report_test(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("Telemetry")
        if cog is None:
            raise BotError("The Telemetry module isn't loaded.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await cog.post(interaction.guild, test=True)
        await interaction.followup.send(result, ephemeral=True)

    # ---- /mcp game ------------------------------------------------------------------
    @game.command(name="channel", description="Where Decrypt the Grid posts at noon Pacific (empty turns it off)")
    async def game_channel(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        if channel is not None:
            check_can_post(channel, interaction.guild.me)
        gid = interaction.guild_id
        await self.bot.db.set_setting(gid, "game_channel_id", channel.id if channel else None)
        await self.bot.db.set_setting(gid, "game_enabled", 1 if channel else 0)
        await audit(self.bot, interaction.guild, interaction.user, "Decrypt the Grid channel",
                    channel.mention if channel else "off")
        text = (f"Decrypt the Grid will post in {channel.mention} at its round times (noon Pacific unless the admin "
                "page's Round times say otherwise)."
                if channel else "Decrypt the Grid is off.")
        await interaction.response.send_message(text, ephemeral=True)

    @game.command(name="start", description="Start a new round now; it runs until the next round time")
    async def game_start(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("Decrypt")
        if cog is None:
            raise BotError("The Decrypt the Grid module isn't loaded.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await cog.start_round(interaction.guild, force=True)
        await audit(self.bot, interaction.guild, interaction.user, "Decrypt the Grid started by hand", details=result)
        await interaction.followup.send(result, ephemeral=True)

    @game.command(name="reopen", description="Repost the current round with its guess button, if it was locked")
    async def game_reopen(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("Decrypt")
        if cog is None:
            raise BotError("The Decrypt the Grid module isn't loaded.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await cog.reopen_round(interaction.guild)
        await audit(self.bot, interaction.guild, interaction.user, "Decrypt the Grid reopened by hand", details=result)
        await interaction.followup.send(result, ephemeral=True)

    @game.command(name="ai", description="Let Gemini pick each day's word and clue (the word list is the fallback)")
    async def game_ai(self, interaction: discord.Interaction, enabled: bool):
        need_gemini(interaction.guild_id, enabled)
        await self.bot.db.set_setting(interaction.guild_id, "decrypt_ai", int(enabled))
        await audit(self.bot, interaction.guild, interaction.user, "Decrypt the Grid Gemini words", "on" if enabled else "off")
        text = ("Gemini picks each day's word and clue. The word list is used when Gemini can't answer."
                if enabled else "Each day's word comes from the word list.")
        await interaction.response.send_message(text, ephemeral=True)

    @game.command(name="addword", description="Add a word (4 to 10 letters) with an optional clue")
    async def game_addword(self, interaction: discord.Interaction, word: str,
                           clue: Optional[app_commands.Range[str, 3, 100]] = None):
        from .. import decrypt as rules
        given = rules.normalize(word)
        clean = rules.uk_spelling(given)
        problem = rules.valid_word(word) or rules.valid_word(clean)
        if problem:
            raise BotError(problem)
        if clue and any(w in rules.normalize(clue) for w in (given, clean)):
            raise BotError("The clue gives the word away.")
        if not await self.bot.db.seed_words(interaction.guild_id, [(clean, clue)]):
            raise BotError(f"{clean} is already on the list.")
        await audit(self.bot, interaction.guild, interaction.user, "Decrypt word added", clean)
        await interaction.response.send_message(f"Added **{clean}**" + (" (UK spelling)." if clean != given else "."),
                                                ephemeral=True)

    @game.command(name="removeword", description="Take a word off the list")
    async def game_removeword(self, interaction: discord.Interaction, word: str):
        from .. import decrypt as rules
        clean = rules.normalize(word)
        if not await self.bot.db.remove_word(interaction.guild_id, clean):
            raise BotError(f"{clean or word} isn't on the list.")
        await audit(self.bot, interaction.guild, interaction.user, "Decrypt word removed", clean)
        await interaction.response.send_message(f"Removed **{clean}**.", ephemeral=True)

    @game.command(name="words", description="How many words are on the list, and the recent rounds")
    async def game_words(self, interaction: discord.Interaction):
        from .. import decrypt as rules
        db = self.bot.db
        gid = interaction.guild_id
        words = await db.list_words(gid)
        if not words:
            await db.seed_words(gid, rules.load_words())
            words = await db.list_words(gid)
        cutoff = (grid.local_day() - timedelta(days=rules.REUSE_DAYS)).isoformat()
        fresh = sum(1 for w in words if not w["last_used"] or w["last_used"] < cutoff)
        ai = (await db.get_settings(gid))["decrypt_ai"] and home.is_home(gid)
        lines = [f"{len(words)} words on the list, {fresh} not used in the last {rules.REUSE_DAYS} days.",
                 "Gemini picks each round's word; the list is the fallback." if ai else "Words come from the list.", ""]
        for r in await db.recent_rounds(gid, 7):
            when = f"{r['day']} {rules.slot_label(r['slot'])}"
            if not (r["winner_id"] or r["closed"]):
                lines.append(f"{when}: in progress, {r['guesses']} guesses{' (Gemini)' if r['word_source'] == 'gemini' else ''}")
            elif r["winner_id"]:
                lines.append(f"{when}: **{r['word']}** by <@{r['winner_id']}> ({r['shards_awarded']} Cipher Shards)"
                             + (" (Gemini)" if r["word_source"] == "gemini" else ""))
            else:
                lines.append(f"{when}: **{r['word']}**, unsolved" + (" (Gemini)" if r["word_source"] == "gemini" else ""))
        await interaction.response.send_message("\n".join(lines), ephemeral=True, allowed_mentions=NO_PINGS)

    @game.command(name="ciphers", description="Give (or with a negative amount, take) Cipher Shards")
    async def game_shards(self, interaction: discord.Interaction, member: discord.Member,
                          amount: app_commands.Range[int, -10000, 10000], reason: Optional[str] = None):
        if amount == 0 or member.bot:
            raise BotError("Pick a member and an amount other than 0.")
        balance = await self.bot.db.change_shards(interaction.guild_id, member.id, amount,
                                                  f"admin: {reason or 'adjustment'}")
        if balance < 0:
            raise BotError(f"{member.mention} doesn't have that many Cipher Shards.")
        await audit(self.bot, interaction.guild, interaction.user, "Cipher Shards adjusted", member.mention,
                    f"{amount:+} ({reason or 'no reason'}), balance {balance}")
        await interaction.response.send_message(f"{member.mention} now has **{balance}** Cipher Shards.",
                                                ephemeral=True, allowed_mentions=NO_PINGS)

    # ---- /mcp rename ----------------------------------------------------------------
    @renames.command(name="setup", description="Turn renames on or off and pick where they are announced")
    async def rename_setup(self, interaction: discord.Interaction, enabled: bool,
                           channel: Optional[discord.TextChannel] = None):
        if channel is not None:
            check_can_post(channel, interaction.guild.me)
        gid = interaction.guild_id
        await self.bot.db.set_setting(gid, "rename_enabled", int(enabled))
        await self.bot.db.set_setting(gid, "rename_channel_id", channel.id if channel else None)
        await audit(self.bot, interaction.guild, interaction.user, "Renames", "on" if enabled else "off",
                    channel.mention if channel else "no announcements")
        warn = ""
        if enabled and not interaction.guild.me.guild_permissions.manage_nicknames:
            warn = "\n⚠️ I don't have Manage Nicknames yet, so renames will fail until I do."
        await self.refresh_shop(interaction.guild)
        await interaction.response.send_message(f"Renames are {'on' if enabled else 'off'}.{warn}", ephemeral=True)

    @renames.command(name="prices", description="Cipher Shards a rename costs, Cipher Shards to undo one, and days it lasts")
    async def rename_prices(self, interaction: discord.Interaction,
                            cost: Optional[app_commands.Range[int, 0, 10000]] = None,
                            undo_cost: Optional[app_commands.Range[int, 0, 10000]] = None,
                            days: Optional[app_commands.Range[int, 1, 60]] = None):
        gid = interaction.guild_id
        for key, value in (("rename_cost", cost), ("rename_undo_cost", undo_cost), ("rename_days", days)):
            if value is not None:
                await self.bot.db.set_setting(gid, key, value)
        s = await self.bot.db.get_settings(gid)
        text = f"Rename {s['rename_cost']} Cipher Shards, undo {s['rename_undo_cost']} Cipher Shards, lasts {s['rename_days']} days."
        await audit(self.bot, interaction.guild, interaction.user, "Rename prices", details=text)
        await self.refresh_shop(interaction.guild)
        await interaction.response.send_message(text, ephemeral=True)

    @renames.command(name="immune", description="A role whose members can't be renamed (empty clears it)")
    async def rename_immune(self, interaction: discord.Interaction, role: Optional[discord.Role] = None):
        await self.bot.db.set_setting(interaction.guild_id, "rename_immune_role_id", role.id if role else None)
        await audit(self.bot, interaction.guild, interaction.user, "Rename immune role",
                    role.mention if role else "cleared")
        await interaction.response.send_message("Saved.", ephemeral=True)

    @renames.command(name="aicheck", description="Also ask Gemini whether a name is OK (after the word filter)")
    async def rename_aicheck(self, interaction: discord.Interaction, enabled: bool):
        need_gemini(interaction.guild_id, enabled)
        await self.bot.db.set_setting(interaction.guild_id, "rename_ai_check", int(enabled))
        await audit(self.bot, interaction.guild, interaction.user, "Rename AI check", "on" if enabled else "off")
        await interaction.response.send_message(f"Gemini name check is {'on' if enabled else 'off'}.", ephemeral=True)

    @renames.command(name="block", description="Add a word or phrase the name filter blocks")
    async def rename_block(self, interaction: discord.Interaction, term: app_commands.Range[str, 2, 60]):
        term = term.strip().casefold()
        await self.bot.db.add_filter_term(interaction.guild_id, term, "block")
        await audit(self.bot, interaction.guild, interaction.user, "Name filter: blocked a term", details=f"{len(term)} characters")
        await interaction.response.send_message("Blocked.", ephemeral=True)

    @renames.command(name="allow", description="Allow an ordinary word the name filter blocks by mistake")
    async def rename_allow(self, interaction: discord.Interaction, word: app_commands.Range[str, 2, 40]):
        word = word.strip().casefold()
        await self.bot.db.add_filter_term(interaction.guild_id, word, "allow")
        await audit(self.bot, interaction.guild, interaction.user, "Name filter: allowed a word", word)
        await interaction.response.send_message(f"Allowed `{word}`.", ephemeral=True)

    @renames.command(name="unlist", description="Remove a term you blocked or a word you allowed")
    async def rename_unlist(self, interaction: discord.Interaction, term: str, list_name: Literal["block", "allow"]):
        if not await self.bot.db.remove_filter_term(interaction.guild_id, term.strip().casefold(), list_name):
            raise BotError("That term isn't on the list.")
        await audit(self.bot, interaction.guild, interaction.user, f"Name filter: removed from {list_name} list")
        await interaction.response.send_message("Removed.", ephemeral=True)

    @renames.command(name="test", description="Check a name against the filter without renaming anyone")
    async def rename_test(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 40]):
        cog = self.bot.get_cog("Rename")
        if cog is None:
            raise BotError("The rename module isn't loaded.")
        from .. import namefilter
        verdict = namefilter.check(name, await cog.term_lists(interaction.guild_id),
                                   [m.display_name for m in interaction.guild.members])
        text = "✅ Allowed." if verdict.ok else f"🚫 Blocked: {verdict.reason}" + (
            f" (`{verdict.term}`)" if verdict.term else "")
        await interaction.response.send_message(text, ephemeral=True)

    @renames.command(name="end", description="End a member's rename now and restore their name (no refund)")
    async def rename_end(self, interaction: discord.Interaction, member: discord.Member):
        cog = self.bot.get_cog("Rename")
        current = await self.bot.db.active_rename(interaction.guild_id, member.id)
        if cog is None or current is None:
            raise BotError(f"{member.mention} has no active rename.")
        await cog.end(interaction.guild, current, "ended by an admin")
        await audit(self.bot, interaction.guild, interaction.user, "Rename ended", member.mention)
        await interaction.response.send_message(f"{member.mention}'s rename has ended.", ephemeral=True,
                                                allowed_mentions=NO_PINGS)

    @renames.command(name="list", description="Active renames and recent blocked tries")
    async def rename_list(self, interaction: discord.Interaction):
        gid = interaction.guild_id
        active = await self.bot.db.list_renames(gid, active_only=True, limit=20)
        blocks = await self.bot.db.recent_rename_blocks(gid, 5)
        lines = ["**Active**"] + [
            f"<@{r['target_id']}> is **{discord.utils.escape_markdown(r['new_name'])}** (by <@{r['renamer_id']}>), "
            f"ends <t:{int(datetime.fromisoformat(r['expires_at']).timestamp())}:R>" for r in active] or ["none"]
        if not active:
            lines.append("none")
        lines += ["", "**Recent blocked tries**"] + (
            [f"<@{b['user_id']}> <t:{int(datetime.fromisoformat(b['created_at']).timestamp())}:R>" for b in blocks]
            or ["none"])
        await interaction.response.send_message("\n".join(lines), ephemeral=True, allowed_mentions=NO_PINGS)

    # ---- /mcp rewards ---------------------------------------------------------------
    async def refresh_shop(self, guild: discord.Guild) -> None:
        cog = self.bot.get_cog("Rewards")
        if cog is not None:
            await cog.refresh_shop(guild)

    @rewards.command(name="shop", description="Post the Rewards shop (or update the post that is already there)")
    @app_commands.describe(channel="Where the shop goes. Leave empty to use the shop channel already set.")
    async def rewards_shop(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        cog = self.bot.get_cog("Rewards")
        if cog is None:
            raise BotError("The rewards module isn't loaded.")
        if channel is not None:
            check_can_post(channel, interaction.guild.me)
            await self.bot.db.set_setting(interaction.guild_id, "shop_channel_id", channel.id)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await cog.post_shop(interaction.guild)
        await audit(self.bot, interaction.guild, interaction.user, "Rewards shop posted", details=result)
        await interaction.followup.send(result, ephemeral=True)

    @rewards.command(name="mute", description="Turn the voice mute reward on or off, and set its price and times")
    @app_commands.describe(cost="Cipher Shards a mute costs", minutes="How long a mute lasts",
                           protect_hours="Hours before the same member can be muted again",
                           buyer_hours="Hours a member waits between mutes they buy")
    async def rewards_mute(self, interaction: discord.Interaction, enabled: bool,
                           cost: Optional[app_commands.Range[int, 0, 10000]] = None,
                           minutes: Optional[app_commands.Range[int, 1, 1440]] = None,
                           protect_hours: Optional[app_commands.Range[int, 0, 168]] = None,
                           buyer_hours: Optional[app_commands.Range[int, 0, 168]] = None):
        gid = interaction.guild_id
        await self.bot.db.set_setting(gid, "mute_enabled", int(enabled))
        for key, value in (("mute_cost", cost), ("mute_minutes", minutes), ("mute_protect_hours", protect_hours),
                           ("mute_buyer_hours", buyer_hours)):
            if value is not None:
                await self.bot.db.set_setting(gid, key, value)
        s = await self.bot.db.get_settings(gid)
        text = (f"Mutes are {'on' if enabled else 'off'}: {s['mute_cost']} Cipher Shards for {s['mute_minutes']} "
                f"minutes, one per member every {s['mute_buyer_hours']} hours, and the same member can be muted "
                f"again after {s['mute_protect_hours']} hours.")
        if enabled and not interaction.guild.me.guild_permissions.mute_members:
            text += "\n⚠️ I don't have Mute Members yet, so until I do, mutes go to the admins to do by hand."
        await audit(self.bot, interaction.guild, interaction.user, "Mute reward", details=text)
        await self.refresh_shop(interaction.guild)
        await interaction.response.send_message(text, ephemeral=True)

    @rewards.command(name="shield", description="Turn the shield reward on or off, and set its price and length")
    @app_commands.describe(cost="Cipher Shards a shield costs", days="How long a shield lasts")
    async def rewards_shield(self, interaction: discord.Interaction, enabled: bool,
                             cost: Optional[app_commands.Range[int, 0, 10000]] = None,
                             days: Optional[app_commands.Range[int, 1, 30]] = None):
        gid = interaction.guild_id
        await self.bot.db.set_setting(gid, "shield_enabled", int(enabled))
        for key, value in (("shield_cost", cost), ("shield_days", days)):
            if value is not None:
                await self.bot.db.set_setting(gid, key, value)
        s = await self.bot.db.get_settings(gid)
        text = f"Shields are {'on' if enabled else 'off'}: {s['shield_cost']} Cipher Shards for {s['shield_days']} days."
        await audit(self.bot, interaction.guild, interaction.user, "Shield reward", details=text)
        await self.refresh_shop(interaction.guild)
        await interaction.response.send_message(text, ephemeral=True)

    @rewards.command(name="hint", description="Turn buying Decrypt the Grid hints early on or off, and set the price")
    @app_commands.describe(cost="Cipher Shards each hint costs")
    async def rewards_hint(self, interaction: discord.Interaction, enabled: bool,
                           cost: Optional[app_commands.Range[int, 0, 10000]] = None):
        gid = interaction.guild_id
        await self.bot.db.set_setting(gid, "hint_enabled", int(enabled))
        if cost is not None:
            await self.bot.db.set_setting(gid, "hint_cost", cost)
        s = await self.bot.db.get_settings(gid)
        text = f"Decrypt hints are {'on' if enabled else 'off'} at {s['hint_cost']} Cipher Shards each."
        await audit(self.bot, interaction.guild, interaction.user, "Decrypt hint reward", details=text)
        await self.refresh_shop(interaction.guild)
        await interaction.response.send_message(text, ephemeral=True)

    @rewards.command(name="gift", description="Turn gifting Cipher Shards on or off, and set the daily limit")
    @app_commands.describe(daily_max="Most Cipher Shards one member can gift in 24 hours")
    async def rewards_gift(self, interaction: discord.Interaction, enabled: bool,
                           daily_max: Optional[app_commands.Range[int, 1, 10000]] = None):
        gid = interaction.guild_id
        await self.bot.db.set_setting(gid, "gift_enabled", int(enabled))
        if daily_max is not None:
            await self.bot.db.set_setting(gid, "gift_daily_max", daily_max)
        s = await self.bot.db.get_settings(gid)
        text = f"Gifts are {'on' if enabled else 'off'}, up to {s['gift_daily_max']} Cipher Shards a day per member."
        await audit(self.bot, interaction.guild, interaction.user, "Gift reward", details=text)
        await self.refresh_shop(interaction.guild)
        await interaction.response.send_message(text, ephemeral=True)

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
        """Read message history only to find Rank 1 members who already have 5 messages. No Energy is
        given for old messages: they just start at Rank 2."""
        db = self.bot.db
        waiting = {m["user_id"] for m in await db.list_members(guild.id) if m["current_rank"] < 2}
        if not waiting:
            return 0
        excluded = await db.channels_flagged(guild.id, "excluded_from_xp")
        counts: dict[int, int] = {}
        me = guild.me
        from .telemetry import list_rooms
        # Every text channel, voice chat, forum post and thread, archived ones included.
        rooms = [room for room, _ in await list_rooms(guild, datetime(2015, 1, 1, tzinfo=timezone.utc))]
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
