"""Scheduled rank checks and the member-facing /status command.

- Every night at 00:10 Pacific: re-check promotions for everyone (catches anything missed), prune the audit log and
  delete the data of servers MCP left (forget.py).
- Monday 09:00 Pacific: the weekly demotion check for last Monday to Sunday.
- Thursday 09:00 Pacific: upkeep warnings by DM, when turned on.
"""
from __future__ import annotations

import logging
from datetime import datetime, time, timedelta, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import forget, grid
from ..common import rank_role_name

log = logging.getLogger("mcp")

MONDAY, THURSDAY = 0, 3


class Ranks(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.nightly.start()
        self.morning.start()

    async def cog_unload(self) -> None:
        self.nightly.cancel()
        self.morning.cancel()

    @tasks.loop(time=time(0, 10, tzinfo=grid.ZONE))
    async def nightly(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                promoted = await self.bot.engine.recheck_all(guild)
                if promoted:
                    log.info("Nightly recheck promoted %d member(s) in %s", promoted, guild.id)
            except Exception:
                log.exception("Nightly rank recheck failed in %s", guild.id)
        try:                                            # audit entries past their tag's keep time
            gone = await self.bot.db.prune_audit()
            if gone:
                log.info("Pruned %d old audit log entries", gone)
        except Exception:
            log.exception("Audit log prune failed")
        try:
            await self.forget_departed()
        except Exception:
            log.exception("Deleting departed servers failed")

    async def forget_departed(self, when: Optional[datetime] = None) -> list[int]:
        """Delete servers MCP left more than forget.LEFT_DAYS ago. Returns their ids."""
        cutoff = ((when or datetime.now(timezone.utc)) - timedelta(days=forget.LEFT_DAYS)).isoformat(timespec="seconds")
        gone = []
        for server_id in await self.bot.db.departed_before(cutoff):
            if self.bot.get_guild(server_id) is not None:      # added back while no event reached MCP
                await self.bot.db.clear_departed(server_id)
                continue
            rows = await self.bot.db.delete_server(server_id)
            log.info("Deleted %d rows for server %s, %d days after MCP left it", rows, server_id, forget.LEFT_DAYS)
            gone.append(server_id)
        return gone

    @tasks.loop(time=time(9, 0, tzinfo=grid.ZONE))
    async def morning(self) -> None:
        today = grid.local_day()
        for guild in list(self.bot.guilds):
            try:
                if today.weekday() == MONDAY:
                    dropped = await self.bot.engine.weekly_demotions(guild, today)
                    log.info("Weekly check in %s: %d demotion(s)", guild.id, len(dropped))
                elif today.weekday() == THURSDAY:
                    await self.bot.engine.upkeep_warnings(guild, today)
            except Exception:
                log.exception("Morning rank job failed in %s", guild.id)

    @nightly.before_loop
    @morning.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="status", description="Show Grid rank and Energy")
    @app_commands.describe(member="Whose status to show (yourself if empty)")
    @app_commands.guild_only()
    async def status(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        member = member or interaction.user
        db = self.bot.db
        row = await db.ensure_member(interaction.guild_id, member.id)
        ranks = await db.list_ranks(interaction.guild_id)
        today = grid.local_day()
        first, last = grid.rolling_week(today)
        week_energy = await db.energy_between(interaction.guild_id, member.id, first.isoformat(), last.isoformat())
        by_number = {r["rank_number"]: r for r in ranks}
        current = by_number.get(row["current_rank"])
        name = rank_role_name(interaction.guild, current["role_id"] if current else None, row["current_rank"])
        embed = discord.Embed(title=f"Grid status: {member.display_name}", colour=0x00F0FF)
        embed.add_field(name="Rank", value=f"{row['current_rank']} · {name}", inline=True)
        embed.add_field(name="Energy", value=f"{row['energy']:,} (last 7 days: {week_energy:,})", inline=True)
        if current and current["weekly_upkeep"]:
            embed.add_field(name="Weekly upkeep", value=f"{current['weekly_upkeep']} Energy", inline=True)
        nxt = by_number.get(row["current_rank"] + 1)
        if nxt is not None:
            nxt_name = rank_role_name(interaction.guild, nxt["role_id"], nxt["rank_number"])
            embed.add_field(name=f"Next: {nxt_name}", value=grid.describe_requirement(nxt), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Ranks(bot))
