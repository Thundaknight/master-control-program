"""Entry point: configuration, startup, command sync and error handling."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass

import discord
from discord import app_commands
from discord.ext import commands

from . import aiusage, decrypt, grid
from .common import BotError
from .db import Database
from .engine import RankEngine
from .web import WebApp, WebConfig

log = logging.getLogger("mcp")

EXTENSIONS = (
    "mcpbot.cogs.voice",
    "mcpbot.cogs.activity",
    "mcpbot.cogs.stats",
    "mcpbot.cogs.ranks",
    "mcpbot.cogs.telemetry",
    "mcpbot.cogs.decrypt",
    "mcpbot.cogs.glitch",
    "mcpbot.cogs.surge",
    "mcpbot.cogs.heist",
    "mcpbot.cogs.recognizer",
    "mcpbot.cogs.trivia",
    "mcpbot.cogs.events",
    "mcpbot.cogs.rename",
    "mcpbot.cogs.rewards",
    "mcpbot.cogs.welcome",
    "mcpbot.cogs.status",
    "mcpbot.cogs.admin",
)


@dataclass
class Config:
    token: str
    db_path: str = "/data/mcp.db"

    @classmethod
    def from_env(cls) -> "Config":
        token = os.environ.get("DISCORD_TOKEN", "").strip()
        if not token:
            raise SystemExit("DISCORD_TOKEN is not set.")
        return cls(token=token, db_path=os.environ.get("DB_PATH", "/data/mcp.db"))


class Tree(app_commands.CommandTree):
    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        original = getattr(error, "original", error)
        if isinstance(original, BotError):
            message = str(original)
        elif isinstance(error, app_commands.NoPrivateMessage):
            message = "This command only works inside the server."
        else:
            log.exception("Command failed", exc_info=original)
            message = "Something went wrong running that command. It has been logged."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass


class MasterControlProgram(commands.Bot):
    db: Database

    def __init__(self, config: Config):
        intents = discord.Intents.default()
        intents.members = True          # privileged: "Server Members Intent" in the developer portal
        intents.message_content = True  # privileged: "Message Content Intent" (media and links)
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            tree_cls=Tree,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
        )
        self.config = config
        self.engine = RankEngine(self)

    async def setup_hook(self) -> None:
        self.db = await Database.open(self.config.db_path)
        aiusage.set_recorder(self.db.add_ai_usage)     # Gemini token counts for Audit > AI Usage
        for ext in EXTENSIONS:
            await self.load_extension(ext)
        synced = await self.tree.sync()
        log.info("Synced %d commands", len(synced))
        web_config = WebConfig.from_env()
        if web_config is not None:
            self.web = WebApp(self, web_config)
            await self.web.start()

    async def on_ready(self) -> None:
        log.info("Logged in as %s, in %d server(s)", self.user, len(self.guilds))
        if not self.intents.message_content:
            log.warning("Message Content intent is off: media can't be detected")
        for guild in self.guilds:
            await self.prepare_guild(guild)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self.prepare_guild(guild)

    async def prepare_guild(self, guild: discord.Guild) -> None:
        added = await self.db.seed_ranks(guild.id, grid.DEFAULT_RANKS)
        if added:
            log.info("Created %d default ranks for %s; map them to roles with /mcp rank set", added, guild.id)
        if not await self.db.list_words(guild.id):
            await self.db.seed_words(guild.id, decrypt.load_words())

    async def close(self) -> None:
        if getattr(self, "web", None) is not None:
            await self.web.stop()
        if getattr(self, "db", None) is not None:
            await self.db.close()
        await super().close()


def run() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = Config.from_env()
    MasterControlProgram(config).run(config.token, log_handler=None)
