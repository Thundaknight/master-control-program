"""Renames: spend Cipher Shards to give another member a nickname for a week.

/rename costs 25 shards (an admin setting) and lasts 7 days, or until someone else renames that member, which
starts a fresh 7 days. The renamed member can pay 10 shards with /unrename to end it early. When a rename ends,
the member gets back the nickname they had before the first rename (or none).

Every name goes through namefilter.py (and, if an admin turns it on, a Gemini check). A blocked name gets a
generic private reply; three blocked tries in 24 hours lock /rename for that member for a day.

Members who can change their own nickname can still do that; it ends the rename (logged as "changed").
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import namefilter
from ..common import NO_PINGS, BotError, audit
from ..telemetry import gemini_text

log = logging.getLogger("mcp")

RENAME_COOLDOWN = timedelta(hours=24)     # one rename per renamer per day
BLOCK_LIMIT = 3                           # blocked tries in 24 hours before /rename locks
BLOCKED_REPLY = "🚫 That name can't be used. Pick something else."


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def ts(text: str, style: str = "R") -> str:
    return f"<t:{int(datetime.fromisoformat(text).timestamp())}:{style}>"


def protected_names(guild: discord.Guild, target: discord.Member) -> list[str]:
    """Names a nickname may not copy: MCP, the owner, admins and every other member."""
    names = []
    me = guild.me
    if me is not None:
        names += [me.display_name, me.name]
    for m in guild.members:
        if m.id == target.id:
            continue
        names += [m.display_name, m.name, getattr(m, "global_name", None) or ""]
    return [n for n in names if n]


class Rename(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.own_edits: set[tuple[int, int]] = set()    # (guild, member) nickname edits MCP is making right now

    async def cog_load(self) -> None:
        self.expiry.start()

    async def cog_unload(self) -> None:
        self.expiry.cancel()

    # ---- checks -------------------------------------------------------------------------------
    async def term_lists(self, guild_id: int) -> namefilter.TermLists:
        lists = namefilter.TermLists()
        for row in await self.bot.db.filter_terms(guild_id):
            (lists.block if row["list"] == "block" else lists.allow).add(row["term"])
        return lists

    async def ai_ok(self, name: str) -> bool:
        """Gemini's second opinion. Fails open: the word filter already passed."""
        text = await gemini_text(namefilter.ai_prompt(name), temperature=0, label="Rename check")
        if text is None:
            return True
        try:
            return bool(json.loads(text).get("ok", True))
        except (ValueError, AttributeError):
            return True

    async def name_verdict(self, guild: discord.Guild, target: discord.Member, name: str,
                           settings) -> namefilter.Verdict:
        verdict = namefilter.check(name, await self.term_lists(guild.id), protected_names(guild, target))
        if verdict.ok and settings["rename_ai_check"] and not await self.ai_ok(name):
            return namefilter.Verdict(False, "AI check")
        return verdict

    def target_problem(self, guild: discord.Guild, renamer, target, settings) -> Optional[str]:
        if target.id == renamer.id:
            return "You can't rename yourself. Spend your Cipher Shards on someone else!"
        if target.bot:
            return "Programs that run the Grid can't be renamed."
        if target.id == guild.owner_id:
            return "The server owner can't be renamed."
        immune = settings["rename_immune_role_id"]
        if immune and any(r.id == immune for r in target.roles):
            return f"{target.mention} is immune to renames."
        me = guild.me
        if not me.guild_permissions.manage_nicknames:
            return "I need the Manage Nicknames permission to rename anyone."
        if target.top_role >= me.top_role:
            return f"{target.mention}'s roles are above mine, so I can't change their nickname."
        return None

    async def shield_problem(self, guild: discord.Guild, target) -> Optional[str]:
        """A Rewards-shop shield blocks new renames (an existing rename keeps running)."""
        shield = await self.bot.db.active_shield(guild.id, target.id, iso(utcnow()))
        if shield is None:
            return None
        return f"🛡️ {target.mention} has a shield until {ts(shield['ends_at'], 'f')}."

    # ---- doing it -----------------------------------------------------------------------------
    async def set_nick(self, member: discord.Member, nick: Optional[str], reason: str) -> None:
        key = (member.guild.id, member.id)
        self.own_edits.add(key)
        try:
            await member.edit(nick=nick, reason=reason)
        finally:
            self.own_edits.discard(key)

    async def do_rename(self, guild: discord.Guild, renamer: discord.Member, target: discord.Member,
                        name: str) -> str:
        """Run every check, charge the shards and change the nickname. Returns the private reply.
        Raises BotError for anything the renamer should fix."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if not settings["rename_enabled"]:
            raise BotError("Renaming is switched off.")
        name = " ".join(name.split())
        now = utcnow()
        blocks = await db.rename_blocks_since(guild.id, renamer.id, iso(now - timedelta(hours=24)))
        if blocks >= BLOCK_LIMIT:
            raise BotError("Renaming is locked for you for a day after too many blocked names.")
        last = await db.last_rename_by(guild.id, renamer.id)
        if last is not None:
            again = datetime.fromisoformat(last["started_at"]) + RENAME_COOLDOWN
            if again > now:
                raise BotError(f"You can rename again {ts(iso(again))}.")
        problem = self.target_problem(guild, renamer, target, settings) or await self.shield_problem(guild, target)
        if problem:
            raise BotError(problem)
        cost = settings["rename_cost"]
        row = await db.get_member(guild.id, renamer.id)
        have = row["cipher_shards"] if row else 0
        if have < cost:
            raise BotError(f"A rename costs **{cost}** Cipher Shards and you have **{have}**. "
                           "Win Decrypt the Grid to earn more.")
        verdict = await self.name_verdict(guild, target, name, settings)
        if not verdict.ok:
            count = await db.add_rename_block(guild.id, renamer.id, name)
            await audit(self.bot, guild, renamer, "Rename blocked", target.mention,
                        f"{verdict.reason}" + (f" ({verdict.term})" if verdict.term else ""))
            if count >= BLOCK_LIMIT:
                await audit(self.bot, guild, renamer, "Rename locked for 24 hours", renamer.mention)
                raise BotError(BLOCKED_REPLY + " That's three blocked names today, so /rename is locked for a day.")
            raise BotError(BLOCKED_REPLY)
        if await db.change_shards(guild.id, renamer.id, -cost, f"rename {target.id}") < 0:
            raise BotError("You don't have enough Cipher Shards.")
        current = await db.active_rename(guild.id, target.id)
        original = current["original_nick"] if current else target.nick
        try:
            await self.set_nick(target, name, f"Renamed by {renamer} for {cost} Cipher Shards")
        except discord.HTTPException as exc:
            await db.change_shards(guild.id, renamer.id, cost, "rename refund")
            log.warning("Rename failed for %s: %s", target.id, exc)
            raise BotError("Discord wouldn't let me change that nickname. Your Cipher Shards were refunded.") from None
        if current:
            await db.end_rename(current["id"], "overwritten")
        expires = iso(now + timedelta(days=settings["rename_days"]))
        await db.start_rename(guild.id, renamer.id, target.id, original, name, cost, expires)
        await audit(self.bot, guild, renamer, "Rename", target.mention, f"to {name}, until {expires}")
        await self.announce(guild, settings,
                            f"✏️ {renamer.mention} spent **{cost}** Cipher Shards to rename {target.mention} to "
                            f"**{discord.utils.escape_markdown(name)}** until {ts(expires, 'f')}.")
        return f"Done. {target.mention} is **{name}** until {ts(expires, 'f')}."

    async def undo(self, guild: discord.Guild, member: discord.Member) -> str:
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        current = await db.active_rename(guild.id, member.id)
        if current is None:
            raise BotError("You don't have a rename to undo.")
        cost = settings["rename_undo_cost"]
        if await db.change_shards(guild.id, member.id, -cost, "undo rename") < 0:
            raise BotError(f"Undoing a rename costs **{cost}** Cipher Shards. It ends by itself {ts(current['expires_at'])}.")
        try:
            await self.set_nick(member, current["original_nick"], "Rename undone with Cipher Shards")
        except discord.HTTPException:
            await db.change_shards(guild.id, member.id, cost, "undo refund")
            raise BotError("Discord wouldn't let me change your nickname. Your Cipher Shards were refunded.") from None
        await db.end_rename(current["id"], "undone")
        await audit(self.bot, guild, member, "Rename undone", member.mention, f"paid {cost}")
        await self.announce(guild, settings, f"↩️ {member.mention} paid **{cost}** Cipher Shards to restore their name.")
        return "Your name is restored."

    async def end(self, guild: discord.Guild, rename, reason: str) -> None:
        """End a rename and put the old nickname back (expired or ended by an admin)."""
        await self.bot.db.end_rename(rename["id"], reason)
        member = guild.get_member(rename["target_id"])
        if member is None or member.nick != rename["new_name"]:
            return       # they left, or the nickname was changed since
        try:
            await self.set_nick(member, rename["original_nick"], f"Rename {reason}")
        except discord.HTTPException as exc:
            log.warning("Couldn't restore %s's nickname: %s", member.id, exc)

    async def announce(self, guild: discord.Guild, settings, text: str) -> None:
        channel = guild.get_channel(settings["rename_channel_id"]) if settings["rename_channel_id"] else None
        if channel is None:
            return
        try:
            await channel.send(text, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            pass

    # ---- loops and listeners --------------------------------------------------------------------
    @tasks.loop(minutes=1)
    async def expiry(self) -> None:
        for rename in await self.bot.db.expired_renames(iso(utcnow())):
            guild = self.bot.get_guild(rename["server_id"])
            if guild is None:
                continue
            try:
                await self.end(guild, rename, "expired")
            except Exception:
                log.exception("Couldn't end rename %s", rename["id"])

    @expiry.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if before.nick == after.nick or (after.guild.id, after.id) in self.own_edits:
            return
        current = await self.bot.db.active_rename(after.guild.id, after.id)
        if current is not None and after.nick != current["new_name"]:
            await self.bot.db.end_rename(current["id"], "changed")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        current = await self.bot.db.active_rename(member.guild.id, member.id)
        if current is not None:
            await self.bot.db.end_rename(current["id"], "left")

    # ---- commands -------------------------------------------------------------------------------
    @app_commands.command(name="rename", description="Spend Cipher Shards to give another member a nickname for a week")
    @app_commands.guild_only()
    @app_commands.describe(member="Who to rename", name="Their new nickname (2 to 32 characters, keep it friendly)")
    async def rename(self, interaction: discord.Interaction, member: discord.Member,
                     name: app_commands.Range[str, 1, 32]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        reply = await self.do_rename(interaction.guild, interaction.user, member, name)
        await interaction.followup.send(reply, ephemeral=True, allowed_mentions=NO_PINGS)

    @app_commands.command(name="unrename", description="Spend Cipher Shards to undo the rename someone gave you")
    @app_commands.guild_only()
    async def unrename(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        reply = await self.undo(interaction.guild, interaction.user)
        await interaction.followup.send(reply, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Rename(bot))
