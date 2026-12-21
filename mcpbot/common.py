"""Shared helpers: errors, admin checks, audit log, welcome text, and rank role changes."""
from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands

if TYPE_CHECKING:
    from .main import MasterControlProgram

log = logging.getLogger("mcp")

NO_PINGS = discord.AllowedMentions.none()


class BotError(app_commands.AppCommandError):
    """An expected problem; its text is shown privately to whoever ran the command."""


# ---- admins -------------------------------------------------------------------------
async def is_admin(bot: "MasterControlProgram", member: discord.Member) -> bool:
    """Discord Administrator, or the MCP admin role an admin picked."""
    if member.guild_permissions.administrator:
        return True
    role_id = (await bot.db.get_settings(member.guild.id))["admin_role_id"]
    return role_id is not None and any(r.id == role_id for r in member.roles)


async def require_admin(bot: "MasterControlProgram", interaction: discord.Interaction) -> None:
    if not await is_admin(bot, interaction.user):
        raise BotError("Access denied. Only Grid administrators can use this command.")


def check_can_post(channel, me) -> None:
    perms = channel.permissions_for(me)
    if not (perms.view_channel and perms.send_messages and perms.embed_links):
        raise BotError(f"I can't post in {channel.mention}. I need View Channel, Send Messages and Embed Links there.")


def request_channel(guild: discord.Guild, settings):
    """Where requests that need an admin go: the approval channel when one is set and still exists, otherwise
    the audit channel. None when neither is."""
    for key in ("reward_request_channel_id", "audit_channel_id"):
        channel = guild.get_channel(settings[key]) if settings[key] else None
        if channel is not None:
            return channel
    return None


# ---- audit ----------------------------------------------------------------------------
async def audit(
    bot: "MasterControlProgram",
    guild: discord.Guild,
    actor: Optional[discord.abc.User],
    action: str,
    target: str = "",
    details: str = "",
) -> None:
    """Record an action, and mirror it to the audit channel when one is set."""
    await bot.db.add_audit(guild.id, actor.id if actor else None, action, target, details)
    channel_id = (await bot.db.get_settings(guild.id))["audit_channel_id"]
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel is None:
        return
    embed = discord.Embed(title=action, colour=0x00F0FF, timestamp=discord.utils.utcnow())
    if actor is not None:
        embed.add_field(name="By", value=f"{actor.mention}", inline=True)
    if target:
        embed.add_field(name="Target", value=target[:1024], inline=True)
    if details:
        embed.add_field(name="Details", value=details[:1024], inline=False)
    try:
        await channel.send(embed=embed, allowed_mentions=NO_PINGS)
    except discord.HTTPException as exc:
        log.warning("Could not post to the audit channel: %s", exc)


# ---- welcome --------------------------------------------------------------------------
DEFAULT_WELCOME = (
    "Hey {user}! We're absolutely thrilled to welcome you to {server}, a place we hope you'll quickly call "
    "home. Whether you're here to dive into epic gaming sessions, embark on thrilling adventures, or share "
    "your streams with the world, you've found your community.\n\n"
    "We're building a cozy corner of the internet where everyone feels welcome to connect, play, and create "
    "together. Get ready to team up, explore new worlds, and share countless awesome moments!\n\n"
    "Ready to jump in? Visit {channel:Channels & Roles} to see all channels and roles!"
)

WELCOME_PLACEHOLDERS = (
    ("{user}", "mentions the new member"),
    ("{server}", "the server's name"),
    ("{channel:<name>}", "a link to that channel, found by name (or by ID)"),
    ("{channel:Channels & Roles}", "Discord's built-in Channels & Roles page (also: Browse Channels, Server Guide, "
                                   "Linked Roles)"),
)

_CHANNEL_TOKEN = re.compile(r"\{channel:([^}]+)\}")


def _norm(name: str) -> str:
    """Channel names match loosely: case, spaces, dashes and decorations don't matter."""
    return re.sub(r"[^a-z0-9]", "", name.casefold().replace("&", "and"))


# Community servers' built-in pages have no channel ID; Discord links them with these mentions.
SERVER_PAGES = {
    "channelsandroles": "<id:customize>", "customize": "<id:customize>",
    "browsechannels": "<id:browse>", "browse": "<id:browse>",
    "serverguide": "<id:guide>", "guide": "<id:guide>",
    "linkedroles": "<id:linked-roles>",
}
# Shown on the web page and in /mcp welcome test, so the names are easy to find later.
SERVER_PAGE_HELP = (
    ("{channel:Channels & Roles}", "Discord's Channels & Roles page"),
    ("{channel:Browse Channels}", "the Browse Channels page"),
    ("{channel:Server Guide}", "the Server Guide"),
    ("{channel:Linked Roles}", "the Linked Roles page"),
)


def render_welcome(template: Optional[str], *, user: str, server: str, channels: dict[str, int]) -> str:
    """Fill the welcome template. `channels` maps channel names to IDs; an unknown channel name is
    left as plain text so a typo never breaks the welcome."""
    text = (template or DEFAULT_WELCOME).replace("{user}", user).replace("{server}", server)
    lookup = {_norm(name): cid for name, cid in channels.items()}

    def channel(match: re.Match) -> str:
        wanted = match.group(1).strip()
        if wanted.isdigit():
            return f"<#{wanted}>"
        cid = lookup.get(_norm(wanted))
        if cid:
            return f"<#{cid}>"
        return SERVER_PAGES.get(_norm(wanted), wanted)

    return _CHANNEL_TOKEN.sub(channel, text)


# ---- rank roles -----------------------------------------------------------------------
async def rank_roles(bot, guild_id: int) -> dict[int, int]:
    """{rank number: role id} for the ranks that have a role."""
    return {r["rank_number"]: r["role_id"] for r in await bot.db.list_ranks(guild_id) if r["role_id"]}


async def check_reward_rank(bot, guild, member, allowed_text) -> None:
    """Raise BotError if a reward limited to `allowed_text` (rewards.parse_ranks) isn't for this member's rank."""
    from . import rewards
    if not rewards.parse_ranks(allowed_text):
        return
    row = await bot.db.get_member(guild.id, member.id)
    problem = rewards.rank_problem(allowed_text, row["current_rank"] if row else 1, await rank_roles(bot, guild.id))
    if problem:
        raise BotError(problem)


def rank_role_name(guild: discord.Guild, role_id: Optional[int], rank_number: int) -> str:
    """The live Discord name of a rank's role."""
    role = guild.get_role(role_id) if role_id else None
    return role.name if role is not None else f"Rank {rank_number}"


async def apply_rank_role(member: discord.Member, ranks, rank_number: int, reason: str) -> list[str]:
    """Give the member exactly one rank role: the one for `rank_number`. Returns warnings instead of
    raising, so the bot's own record stays correct when Discord refuses a role change."""
    warnings: list[str] = []
    target_id = next((r["role_id"] for r in ranks if r["rank_number"] == rank_number), None)
    rank_role_ids = {r["role_id"] for r in ranks if r["role_id"] is not None}
    remove = [r for r in member.roles if r.id in rank_role_ids and r.id != target_id]
    add = member.guild.get_role(target_id) if target_id else None
    try:
        if remove:
            await member.remove_roles(*remove, reason=reason)
        if add is not None and add not in member.roles:
            await member.add_roles(add, reason=reason)
    except discord.Forbidden:
        warnings.append("I couldn't change rank roles. My role must be above every rank role and I need Manage Roles.")
    except discord.HTTPException as exc:
        warnings.append(f"Discord refused a rank role change: {exc.text or exc}")
    if target_id is not None and add is None:
        warnings.append(f"The role for Rank {rank_number} no longer exists in Discord.")
    return warnings


def hierarchy_warnings(guild: discord.Guild, roles) -> list[str]:
    me = guild.me
    out = []
    if me is not None and not me.guild_permissions.manage_roles:
        out.append("I don't have the Manage Roles permission yet.")
    for role in roles:
        if role is None:
            continue
        if role.managed or role.is_default():
            out.append(f"{role.mention} is managed by Discord or an integration and can't be assigned.")
        elif me is not None and role >= me.top_role:
            out.append(f"{role.mention} is above my highest role. Move the MCP role above it.")
    return out


def with_warnings(text: str, warnings: list[str]) -> str:
    if not warnings:
        return text
    return text + "\n\n**Needs attention:**\n" + "\n".join(f"- {w}" for w in warnings)


# ---- editable game posts ----------------------------------------------------------------
def post_embed(game: str, saved: Optional[str], values: dict, colour) -> discord.Embed:
    """A game's running post from its editable text (posttext). `saved` is the admin's text, None for the built-in."""
    from . import posttext
    post = posttext.render(game, saved, values)
    embed = discord.Embed(title=post.title, description=post.description, colour=colour)
    for name, value, inline in post.fields:
        embed.add_field(name=name, value=value, inline=inline)
    return embed
