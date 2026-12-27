"""Renames: spend Cipher Shards to give another member a nickname for a week.

/rename costs 25 shards (an admin setting) and lasts 7 days, or until someone else renames that member, which
starts a fresh 7 days. The renamed member can pay 10 shards with /unrename to end it early. When a rename ends,
the member gets back the nickname they had before the first rename (or none).

Every name goes through namefilter.py (and, if an admin turns it on, a Gemini check). A blocked name gets a
generic private reply; three blocked tries in 24 hours lock /rename for that member for a day.

Members who can change their own nickname can still do that; it ends the rename (logged as "changed").

Name changes MCP can't make itself (the member's roles are above MCP's, MCP lacks Manage Nicknames, or Discord
refuses) go to the admins instead: MCP posts the request in the approval channel (the audit channel when none is set),
pinging the MCP admin role and the Administrator roles, with Complete and Cancel buttons. The admin changes the nickname by
hand and presses Complete; only then are the Cipher Shards charged and the rename started. Undos and the name
restore when a rename ends work the same way. With neither channel set, MCP refuses as before.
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
from ..common import NO_PINGS, BotError, audit, check_reward_rank, is_admin, request_channel
from ..telemetry import gemini_text

log = logging.getLogger("mcp")

RENAME_COOLDOWN = timedelta(hours=24)     # one rename per renamer per day
BLOCK_LIMIT = 3                           # blocked tries in 24 hours before /rename locks
BLOCKED_REPLY = "🚫 That name can't be used. Pick something else."
REQUEST_ID = "mcp:namereq:"               # + done:<id> or cancel:<id>; works after a restart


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


def admin_roles(guild: discord.Guild, settings) -> list:
    """Roles to ping on a name change request: the MCP admin role and every role with Administrator."""
    roles = []
    if settings["admin_role_id"]:
        role = guild.get_role(settings["admin_role_id"])
        if role is not None:
            roles.append(role)
    for role in getattr(guild, "roles", None) or []:
        perms = getattr(role, "permissions", None)
        if perms is not None and perms.administrator and not role.managed and not role.is_default() \
                and role not in roles:
            roles.append(role)
    return roles


def nick_text(nick: Optional[str]) -> str:
    return f"**{discord.utils.escape_markdown(nick)}**" if nick else "no nickname (clear it)"


class RequestButton(discord.ui.DynamicItem[discord.ui.Button],
                    template=r"mcp:namereq:(?P<action>done|cancel):(?P<id>[0-9]+)"):
    """Complete or Cancel on a name change request in the approval channel."""

    def __init__(self, action: str, request_id: int):
        done = action == "done"
        super().__init__(discord.ui.Button(
            label="Complete" if done else "Cancel", emoji="✅" if done else None,
            style=discord.ButtonStyle.success if done else discord.ButtonStyle.secondary,
            custom_id=f"{REQUEST_ID}{action}:{request_id}"))
        self.action, self.request_id = action, request_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(match["action"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Rename")
        try:
            if cog is None:
                raise BotError("Renames aren't available right now.")
            text = await cog.press_request(interaction, self.request_id, self.action)
        except BotError as exc:
            text = f"⚠️ {exc}"
        except Exception:
            log.exception("Name change request %s failed", self.request_id)
            text = "⚠️ Something went wrong. Try again in a moment."
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True, allowed_mentions=NO_PINGS)
        else:
            await interaction.response.send_message(text, ephemeral=True, allowed_mentions=NO_PINGS)


def request_view(request_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(RequestButton("done", request_id))
    view.add_item(RequestButton("cancel", request_id))
    return view


class Rename(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.own_edits: set[tuple[int, int]] = set()    # (guild, member) nickname edits MCP is making right now

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(RequestButton)
        self.expiry.start()

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(RequestButton)
        self.expiry.cancel()

    # ---- checks -------------------------------------------------------------------------------
    async def term_lists(self, guild_id: int) -> namefilter.TermLists:
        lists = namefilter.TermLists()
        for row in await self.bot.db.filter_terms(guild_id):
            (lists.block if row["list"] == "block" else lists.allow).add(row["term"])
        return lists

    async def ai_ok(self, guild_id: int, name: str) -> bool:
        """Gemini's second opinion. Fails open: the word filter already passed."""
        text = await gemini_text(namefilter.ai_prompt(name), server_id=guild_id, temperature=0, label="Rename check")
        if text is None:
            return True
        try:
            return bool(json.loads(text).get("ok", True))
        except (ValueError, AttributeError):
            return True

    async def name_verdict(self, guild: discord.Guild, target: discord.Member, name: str,
                           settings) -> namefilter.Verdict:
        verdict = namefilter.check(name, await self.term_lists(guild.id), protected_names(guild, target))
        if verdict.ok and settings["rename_ai_check"] and not await self.ai_ok(guild.id, name):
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
        if request_channel(guild, settings) is not None or self.can_edit(guild, target):
            return None     # the admins get the ones MCP can't change itself
        if not guild.me.guild_permissions.manage_nicknames:
            return "I need the Manage Nicknames permission to rename anyone."
        return f"{target.mention}'s roles are above mine, so I can't change their nickname."

    @staticmethod
    def can_edit(guild: discord.Guild, member) -> bool:
        """Can MCP change this member's nickname itself?"""
        me = guild.me
        return bool(me.guild_permissions.manage_nicknames) and member.id != guild.owner_id \
            and member.top_role < me.top_role

    @staticmethod
    def why_manual(guild: discord.Guild) -> str:
        if not guild.me.guild_permissions.manage_nicknames:
            return "I don't have the Manage Nicknames permission"
        return "their roles are above mine"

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
        await check_reward_rank(self.bot, guild, renamer, settings["rename_ranks"])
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
        if await db.open_name_request(guild.id, requester_id=renamer.id, kind="rename"):
            raise BotError("You already have a rename waiting for an admin.")
        problem = self.target_problem(guild, renamer, target, settings) or await self.shield_problem(guild, target)
        if problem:
            raise BotError(problem)
        if await db.open_name_request(guild.id, target_id=target.id):
            raise BotError(f"{target.mention} already has a name change waiting for an admin.")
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
        current = await db.active_rename(guild.id, target.id)
        original = current["original_nick"] if current else target.nick
        days = settings["rename_days"]
        sent = (f"⏳ I can't change {target.mention}'s nickname myself, so I've sent your rename to **{name}** to the "
                f"admins. Your **{cost}** Cipher Shards are only taken when an admin completes it.")
        if not self.can_edit(guild, target):
            if not await self.ask_admins(guild, "rename", renamer.id, target, name, original, cost, days,
                                         why=self.why_manual(guild)):
                raise BotError(f"{target.mention}'s roles are above mine, so I can't change their nickname.")
            return sent
        if await db.change_shards(guild.id, renamer.id, -cost, f"rename {target.id}") < 0:
            raise BotError("You don't have enough Cipher Shards.")
        try:
            await self.set_nick(target, name, f"Renamed by {renamer} for {cost} Cipher Shards")
        except discord.HTTPException as exc:
            await db.change_shards(guild.id, renamer.id, cost, "rename refund")
            log.warning("Rename failed for %s: %s", target.id, exc)
            if await self.ask_admins(guild, "rename", renamer.id, target, name, original, cost, days,
                                     why=f"Discord refused: {exc.text or exc.status}"[:200]):
                return sent
            raise BotError("Discord wouldn't let me change that nickname. Your Cipher Shards were refunded.") from None
        if current:
            await db.end_rename(current["id"], "overwritten")
        expires = await self.record_rename(guild, settings, renamer.id, target, name, original, cost, days)
        return f"Done. {target.mention} is **{name}** until {ts(expires, 'f')}."

    async def record_rename(self, guild: discord.Guild, settings, renamer_id: int, target, name: str,
                            original: Optional[str], cost: int, days: int, by_hand: bool = False) -> str:
        """Start the rename (after the nickname is changed and the shards are charged), log and announce it."""
        db = self.bot.db
        current = await db.active_rename(guild.id, target.id)
        if current:
            await db.end_rename(current["id"], "overwritten")
        expires = iso(utcnow() + timedelta(days=days))
        await db.start_rename(guild.id, renamer_id, target.id, original, name, cost, expires)
        renamer = guild.get_member(renamer_id)
        await audit(self.bot, guild, renamer, "Rename completed by hand" if by_hand else "Rename", target.mention,
                    f"to {name}, until {expires}")
        await self.announce(guild, settings,
                            f"✏️ <@{renamer_id}> spent **{cost}** Cipher Shards to rename {target.mention} to "
                            f"**{discord.utils.escape_markdown(name)}** until {ts(expires, 'f')}.")
        return expires

    async def undo(self, guild: discord.Guild, member: discord.Member) -> str:
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        current = await db.active_rename(guild.id, member.id)
        if current is None:
            raise BotError("You don't have a rename to undo.")
        cost = settings["rename_undo_cost"]
        if await db.open_name_request(guild.id, target_id=member.id):
            raise BotError("Your name change is already waiting for an admin.")
        too_poor = f"Undoing a rename costs **{cost}** Cipher Shards. It ends by itself {ts(current['expires_at'])}."
        sent = ("⏳ I can't change your nickname myself, so I've asked the admins to restore it. Your "
                f"**{cost}** Cipher Shards are only taken when an admin completes it.")
        if not self.can_edit(guild, member):
            row = await db.get_member(guild.id, member.id)
            if (row["cipher_shards"] if row else 0) < cost:
                raise BotError(too_poor)
            if not await self.ask_admins(guild, "undo", member.id, member, current["original_nick"],
                                         current["original_nick"], cost, rename_id=current["id"],
                                         why=self.why_manual(guild)):
                raise BotError("Your roles are above mine, so I can't change your nickname.")
            return sent
        if await db.change_shards(guild.id, member.id, -cost, "undo rename") < 0:
            raise BotError(too_poor)
        try:
            await self.set_nick(member, current["original_nick"], "Rename undone with Cipher Shards")
        except discord.HTTPException as exc:
            await db.change_shards(guild.id, member.id, cost, "undo refund")
            if await self.ask_admins(guild, "undo", member.id, member, current["original_nick"],
                                     current["original_nick"], cost, rename_id=current["id"],
                                     why=f"Discord refused: {exc.text or exc.status}"[:200]):
                return sent
            raise BotError("Discord wouldn't let me change your nickname. Your Cipher Shards were refunded.") from None
        await self.record_undo(guild, settings, member, current, cost)
        return "Your name is restored."

    async def record_undo(self, guild: discord.Guild, settings, member, rename, cost: int,
                          by_hand: bool = False) -> None:
        await self.bot.db.end_rename(rename["id"], "undone")
        await audit(self.bot, guild, member, "Rename undone by hand" if by_hand else "Rename undone", member.mention,
                    f"paid {cost}")
        await self.announce(guild, settings, f"↩️ {member.mention} paid **{cost}** Cipher Shards to restore their name.")

    async def end(self, guild: discord.Guild, rename, reason: str) -> None:
        """End a rename and put the old nickname back (expired or ended by an admin)."""
        await self.bot.db.end_rename(rename["id"], reason)
        member = guild.get_member(rename["target_id"])
        if member is None or member.nick != rename["new_name"]:
            return       # they left, or the nickname was changed since
        if not self.can_edit(guild, member):
            await self.ask_restore(guild, member, rename, reason, self.why_manual(guild))
            return
        try:
            await self.set_nick(member, rename["original_nick"], f"Rename {reason}")
        except discord.HTTPException as exc:
            log.warning("Couldn't restore %s's nickname: %s", member.id, exc)
            await self.ask_restore(guild, member, rename, reason, f"Discord refused: {exc.text or exc.status}"[:200])

    async def ask_restore(self, guild: discord.Guild, member, rename, reason: str, why: str) -> None:
        if await self.bot.db.open_name_request(guild.id, target_id=member.id):
            return
        await self.ask_admins(guild, "restore", None, member, rename["original_nick"], rename["original_nick"],
                              rename_id=rename["id"], why=f"Rename {reason}; {why}")

    # ---- name changes the admins do by hand ---------------------------------------------------------
    async def ask_admins(self, guild: discord.Guild, kind: str, requester_id: Optional[int], target,
                         new_nick: Optional[str], original: Optional[str], cost: int = 0, days: int = 0,
                         rename_id: Optional[int] = None, why: str = "") -> bool:
        """Post a name change request in the approval channel (or the audit channel), pinging the admins. False
        if it couldn't be posted (no channel for it, or Discord refused), and then nothing is saved."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        channel = request_channel(guild, settings)
        if channel is None:
            return False
        request_id = await db.add_name_request(guild.id, kind, requester_id, target.id, new_nick, original, cost,
                                               days, rename_id, why)
        request = await db.get_name_request(request_id)
        roles = admin_roles(guild, settings)
        pings = " ".join(r.mention for r in roles) or f"<@{guild.owner_id}>"
        try:
            message = await channel.send(
                f"{pings} a name change needs an admin.", embed=self.request_embed(request),
                view=request_view(request_id),
                allowed_mentions=discord.AllowedMentions(everyone=False, users=not roles, roles=roles))
        except discord.HTTPException as exc:
            log.warning("Could not post a name change request: %s", exc)
            await db.resolve_name_request(request_id, "cancelled", 0)
            return False
        if message is not None:
            await db.set_name_request_message(request_id, message.channel.id, message.id)
        action = {"rename": "Rename sent to admins", "undo": "Rename undo sent to admins",
                  "restore": "Rename restore sent to admins"}[kind]
        await db.add_audit(guild.id, requester_id, action, target.mention, why)
        return True

    @staticmethod
    def request_embed(request, status: str = "", by: Optional[int] = None) -> discord.Embed:
        target, cost = f"<@{request['target_id']}>", request["cost"]
        if request["kind"] == "rename":
            title = "✏️ Rename needs an admin"
            text = (f"<@{request['requester_id']}> wants to rename {target} to {nick_text(request['new_nick'])} "
                    f"for {request['days']} days.\nSet the nickname by hand, then press **Complete**. That takes "
                    f"**{cost}** Cipher Shards from <@{request['requester_id']}> and starts the rename.")
        elif request["kind"] == "undo":
            title = "↩️ Rename undo needs an admin"
            text = (f"{target} wants to undo their rename. Set their nickname back to "
                    f"{nick_text(request['new_nick'])}, then press **Complete**. That takes **{cost}** Cipher Shards "
                    f"from {target}.")
        else:
            title = "↩️ Name restore needs an admin"
            text = (f"{target}'s rename has ended. Set their nickname back to {nick_text(request['new_nick'])}, "
                    "then press **Complete**. Nothing is charged.")
        colour = {"done": 0x2ECC71, "cancelled": 0x7F8C8D}.get(status, 0xFFB000)
        embed = discord.Embed(title=title, description=text, colour=colour, timestamp=discord.utils.utcnow())
        if request["why"]:
            embed.add_field(name="Why MCP couldn't", value=request["why"][:1024], inline=False)
        if status:
            embed.add_field(name="Completed by" if status == "done" else "Cancelled by", value=f"<@{by}>")
        embed.set_footer(text=f"Request {request['id']}")
        return embed

    async def press_request(self, interaction: discord.Interaction, request_id: int, action: str) -> str:
        guild, admin = interaction.guild, interaction.user
        if guild is None or not await is_admin(self.bot, admin):
            raise BotError("Only Grid administrators can complete name change requests.")
        db = self.bot.db
        request = await db.get_name_request(request_id)
        if request is None or request["server_id"] != guild.id or request["status"] != "open":
            raise BotError("That request has already been handled.")
        status = "done" if action == "done" else "cancelled"
        if not await db.resolve_name_request(request_id, status, admin.id):
            raise BotError("That request has already been handled.")
        try:
            text = await (self.complete(guild, request, admin) if status == "done" else self.cancel(guild, request, admin))
        except BotError:
            await db.reopen_name_request(request_id)
            raise
        message = getattr(interaction, "message", None)
        if message is not None:
            try:
                await message.edit(embed=self.request_embed(request, status, admin.id), view=None)
            except discord.HTTPException as exc:
                log.warning("Could not update name change request %s: %s", request_id, exc)
        return text

    async def complete(self, guild: discord.Guild, request, admin) -> str:
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        kind, cost, target_id = request["kind"], request["cost"], request["target_id"]
        target = guild.get_member(target_id)
        if kind == "restore":
            await db.add_audit(guild.id, admin.id, "Rename restore completed by hand", f"<@{target_id}>")
            return "Marked as done."
        if target is None:
            await db.add_audit(guild.id, admin.id, "Name change closed", f"<@{target_id}>", "they left the server")
            return "They've left the server, so nothing was charged."
        if kind == "undo":
            current = await db.active_rename(guild.id, target_id)
            if current is None or current["id"] != request["rename_id"]:
                await db.add_audit(guild.id, admin.id, "Rename undo closed", target.mention, "the rename had ended")
                return "The rename had already ended, so nothing was charged."
            if await db.change_shards(guild.id, target_id, -cost, "undo rename") < 0:
                raise BotError(f"{target.mention} doesn't have **{cost}** Cipher Shards any more. Cancel the request "
                               "instead.")
            await self.record_undo(guild, settings, target, current, cost, by_hand=True)
            return f"Done. {cost} Cipher Shards taken from {target.mention} and the rename ended."
        requester = request["requester_id"]
        if await db.change_shards(guild.id, requester, -cost, f"rename {target_id}") < 0:
            raise BotError(f"<@{requester}> doesn't have **{cost}** Cipher Shards any more. Cancel the request "
                           "instead.")
        expires = await self.record_rename(guild, settings, requester, target, request["new_nick"],
                                           request["original_nick"], cost, request["days"], by_hand=True)
        return (f"Done. {cost} Cipher Shards taken from <@{requester}>. The rename runs until {ts(expires, 'f')}, "
                "and I'll ask again when the old name needs putting back.")

    async def cancel(self, guild: discord.Guild, request, admin) -> str:
        await self.bot.db.add_audit(guild.id, admin.id, "Name change cancelled", f"<@{request['target_id']}>",
                                    f"{request['kind']}, nothing charged")
        return "Cancelled. Nothing was charged."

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
        if await self.bot.db.open_name_request(after.guild.id, target_id=after.id):
            return       # an admin is doing a requested change; Complete records it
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
