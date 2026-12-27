"""MCP's status thought under its name in the member list (a Discord custom status).

Checked every minute: a fixed message wins until it ends; otherwise each Pacific day gets one thought, picked
when the day's first check runs (just after midnight) and kept in settings, so a restart doesn't change it.
A bot has one presence for every server, so the first of the operator's own servers (home.py) with the thought turned on decides it.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import grid, home, thoughts
from ..telemetry import gemini_text

log = logging.getLogger("mcp")

UNSET = object()


class BotStatus(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.applied = UNSET

    async def cog_load(self) -> None:
        self.loop.start()

    async def cog_unload(self) -> None:
        self.loop.cancel()

    @tasks.loop(minutes=1)
    async def loop(self) -> None:
        try:
            await self.tick()
        except Exception:
            log.exception("Status: tick failed")

    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        self.applied = UNSET        # a fresh connection: send the presence again

    async def tick(self, now: Optional[datetime] = None) -> Optional[str]:
        """Work out what the status should say and set it if it changed. Returns the text (None for nothing)."""
        now = now or datetime.now(timezone.utc)
        text = None
        for guild in list(self.bot.guilds):
            if not home.is_home(guild.id):
                continue
            settings = await self.bot.db.get_settings(guild.id)
            if not settings["status_enabled"]:
                continue
            text = await self.text_for(guild, settings, now)
            break
        await self.apply(text)
        return text

    async def text_for(self, guild, settings, now: datetime) -> Optional[str]:
        db = self.bot.db
        if settings["status_fixed"] and settings["status_fixed_until"] \
                and not thoughts.fixed_active(settings["status_fixed"], settings["status_fixed_until"], now):
            await db.set_setting(guild.id, "status_fixed", None)
            await db.set_setting(guild.id, "status_fixed_until", None)
            log.info("Status: the fixed message ended in %s", guild.id)
            settings = await db.get_settings(guild.id)
        text = thoughts.showing(settings, now)
        if text is None:
            text = await self.new_thought(guild, settings, now)
        return text

    async def new_thought(self, guild, settings, now: Optional[datetime] = None) -> str:
        """Pick (and save) a thought for today: Gemini's when that's on and it answers, else one from the list."""
        now = now or datetime.now(timezone.utc)
        today = grid.local_day(now)
        lines = thoughts.fallbacks(settings["status_fallbacks"])
        yesterday = settings["status_today"]
        thought = None
        if settings["status_ai"]:
            reply = await gemini_text(thoughts.prompt_for(lines, [yesterday], guild.name), server_id=guild.id, label="Status")
            thought = thoughts.clean_reply(reply)
            if thought is None:
                log.info("Status: no usable Gemini thought, using the built-in list")
        thought = thought or thoughts.pick_fallback(lines, today, avoid=yesterday)
        await self.bot.db.set_setting(guild.id, "status_today", thought)
        await self.bot.db.set_setting(guild.id, "status_day", today.isoformat())
        return thought

    async def apply(self, text: Optional[str]) -> None:
        if text == self.applied:
            return
        activity = discord.CustomActivity(name=text[:thoughts.MAX_LEN]) if text else None
        await self.bot.change_presence(activity=activity)
        self.applied = text

    async def refresh(self, guild) -> str:
        """For the admin page: a new thought for today right away. Returns a line for the admin."""
        settings = await self.bot.db.get_settings(guild.id)
        thought = await self.new_thought(guild, settings)
        await self.tick()
        if not settings["status_enabled"]:
            return f"Today's thought is now \"{thought}\". The thought is off, so it isn't showing."
        if thoughts.fixed_active(settings["status_fixed"], settings["status_fixed_until"]):
            return f"Today's thought is now \"{thought}\". It shows once the fixed message ends."
        return f"New thought: \"{thought}\"."


async def setup(bot):
    await bot.add_cog(BotStatus(bot))
