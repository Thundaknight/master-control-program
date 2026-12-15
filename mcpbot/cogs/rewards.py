"""The Rewards shop: one embed an admin posts in a channel, with a button for each reward on sale.

Buttons have fixed custom_ids, so the post keeps working after a restart. Pressing one opens private
(ephemeral) steps: pick a member, then type a name (Rename) or confirm (Mute). Rename and Undo rename reuse
the Rename cog's rules, so they match /rename and /unrename exactly. Rules and the shop text are in
../rewards.py.

Mute is a voice server mute (text chat isn't affected), so MCP needs the Mute Members permission and the target
must be in a voice channel. The expiry loop lifts it when the time is up; if the member left voice first, it's
lifted when they next join (Discord can only unmute someone who is connected). A member can buy one
mute every mute_buyer_hours; a muted member can't be muted again for mute_protect_hours. The immune role covers
mutes too. Shield blocks new renames and mutes on its owner for shield_days. Gift moves Cipher Shards to another
member, up to gift_daily_max a day per giver. Decrypt hint sells the next hint of today's round early, privately
(the Decrypt cog does the work; bought hints don't lower the winner's reward).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import rewards
from ..common import NO_PINGS, BotError, audit

log = logging.getLogger("mcp")

PREFIX = "mcp:shop:"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def ts(at: datetime, style: str = "R") -> str:
    return f"<t:{int(at.timestamp())}:{style}>"


def shop_embed(settings) -> discord.Embed:
    title, description, fields, footer = rewards.shop_text(settings)
    embed = discord.Embed(title=title, description=description, colour=rewards.SHOP_COLOUR)
    for name, value in fields:
        embed.add_field(name=name, value=value, inline=False)
    if footer:
        embed.set_footer(text=footer)
    return embed


STYLES = {"rename": discord.ButtonStyle.primary, "unrename": discord.ButtonStyle.secondary,
          "mute": discord.ButtonStyle.danger, "shield": discord.ButtonStyle.success,
          "hint": discord.ButtonStyle.secondary, "gift": discord.ButtonStyle.primary,
          "balance": discord.ButtonStyle.secondary}


async def reply(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=NO_PINGS)
    else:
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=NO_PINGS)


class ShopButton(discord.ui.Button):
    def __init__(self, cog: "Rewards", key: str, label: str, emoji: str):
        super().__init__(label=label, emoji=emoji, style=STYLES[key], custom_id=PREFIX + key)
        self.cog, self.key = cog, key

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await self.cog.press(interaction, self.key)
        except BotError as exc:
            await reply(interaction, f"⚠️ {exc}")
        except Exception:
            log.exception("Rewards shop button %s failed", self.key)
            await reply(interaction, "⚠️ Something went wrong. Try again in a moment.")


class ShopView(discord.ui.View):
    """The shop's buttons. Registered once with every button so any of them works after a restart; each post
    shows only the rewards on sale."""

    def __init__(self, cog: "Rewards", items: Optional[list[rewards.Reward]] = None):
        super().__init__(timeout=None)
        if items is None:
            from ..db import SETTINGS_DEFAULTS
            everything = {**SETTINGS_DEFAULTS, "rename_enabled": 1, "mute_enabled": 1, "shield_enabled": 1,
                          "gift_enabled": 1, "hint_enabled": 1}
            items = rewards.on_sale(everything)
        for item in items:
            self.add_item(ShopButton(cog, item.key, item.label, item.emoji))


class PickView(discord.ui.View):
    """A private member picker; what happens next depends on the reward."""

    def __init__(self, cog: "Rewards", key: str):
        super().__init__(timeout=180)
        self.cog, self.key = cog, key
        picker = discord.ui.UserSelect(placeholder="Pick a member", min_values=1, max_values=1)
        picker.callback = self.picked
        self.picker = picker
        self.add_item(picker)

    async def picked(self, interaction: discord.Interaction) -> None:
        target = self.picker.values[0]
        if not isinstance(target, discord.Member):
            target = interaction.guild.get_member(target.id)
        try:
            if target is None:
                raise BotError("That member isn't in the server.")
            if self.key == "rename":
                rename = self.cog.rename_cog()
                settings = await self.cog.bot.db.get_settings(interaction.guild.id)
                problem = (rename.target_problem(interaction.guild, interaction.user, target, settings)
                           or await rename.shield_problem(interaction.guild, target))
                if problem:
                    raise BotError(problem)
                await interaction.response.send_modal(NameModal(self.cog, target))
            elif self.key == "gift":
                self.cog.gift_target_problem(interaction.user, target)
                await interaction.response.send_modal(GiftModal(self.cog, target))
            else:
                await self.cog.confirm_mute(interaction, target)
        except BotError as exc:
            await reply(interaction, f"⚠️ {exc}")


class NameModal(discord.ui.Modal, title="Rename a member"):
    def __init__(self, cog: "Rewards", target: discord.Member):
        super().__init__()
        self.cog, self.target = cog, target
        self.name = discord.ui.TextInput(label=f"New name for {target.display_name}"[:45], min_length=2,
                                         max_length=32, placeholder="Keep it friendly")
        self.add_item(self.name)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            text = await self.cog.rename_cog().do_rename(interaction.guild, interaction.user, self.target,
                                                        self.name.value)
        except BotError as exc:
            text = f"⚠️ {exc}"
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=NO_PINGS)


class GiftModal(discord.ui.Modal, title="Gift Ciphers"):
    def __init__(self, cog: "Rewards", target: discord.Member):
        super().__init__()
        self.cog, self.target = cog, target
        self.amount = discord.ui.TextInput(label=f"Ciphers for {target.display_name}"[:45], min_length=1,
                                           max_length=5, placeholder="How many?")
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            raw = self.amount.value.strip()
            if not raw.isdigit():
                raise BotError("Type a whole number.")
            text = await self.cog.do_gift(interaction.guild, interaction.user, self.target, int(raw))
        except BotError as exc:
            text = f"⚠️ {exc}"
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=NO_PINGS)


class ConfirmShield(discord.ui.View):
    def __init__(self, cog: "Rewards"):
        super().__init__(timeout=120)
        self.cog = cog

    @discord.ui.button(label="Buy shield", emoji="🛡️", style=discord.ButtonStyle.success)
    async def go(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(content="Raising your shield…", view=None)
        try:
            text = await self.cog.do_shield(interaction.guild, interaction.user)
        except BotError as exc:
            text = f"⚠️ {exc}"
        await interaction.edit_original_response(content=text, allowed_mentions=NO_PINGS)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(content="Cancelled. No Ciphers spent.", view=None)


class ConfirmMute(discord.ui.View):
    def __init__(self, cog: "Rewards", target: discord.Member):
        super().__init__(timeout=120)
        self.cog, self.target = cog, target

    @discord.ui.button(label="Mute them", emoji="🔇", style=discord.ButtonStyle.danger)
    async def go(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(content="Muting…", view=None)
        try:
            text = await self.cog.do_mute(interaction.guild, interaction.user, self.target)
        except BotError as exc:
            text = f"⚠️ {exc}"
        await interaction.edit_original_response(content=text, allowed_mentions=NO_PINGS)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(content="Cancelled. No Ciphers spent.", view=None)


class Rewards(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.view = ShopView(self)

    async def cog_load(self) -> None:
        self.bot.add_view(self.view)
        self.unmuter.start()

    async def cog_unload(self) -> None:
        self.view.stop()
        self.unmuter.cancel()

    def rename_cog(self):
        cog = self.bot.get_cog("Rename")
        if cog is None:
            raise BotError("Renames aren't available right now.")
        return cog

    # ---- the shop post --------------------------------------------------------------------------
    def shop_view(self, settings) -> Optional[ShopView]:
        items = rewards.on_sale(settings)
        return ShopView(self, items) if items else None

    async def post_shop(self, guild: discord.Guild) -> str:
        """Post the shop in the shop channel, or update the post that is already there. Returns a note."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        channel = guild.get_channel(settings["shop_channel_id"]) if settings["shop_channel_id"] else None
        if channel is None:
            raise BotError("Pick a shop channel first.")
        embed, view = shop_embed(settings), self.shop_view(settings)
        old = await self.find_post(guild, settings)
        if old is not None and old.channel.id == channel.id:
            await old.edit(embed=embed, view=view)
            return f"Updated the shop in #{channel.name}."
        if old is not None:
            try:
                await old.delete()
            except discord.HTTPException:
                pass
        try:
            message = await channel.send(embed=embed, view=view)
        except discord.HTTPException as exc:
            raise BotError(f"I couldn't post in #{channel.name}: {exc.text or exc}") from None
        await db.set_setting(guild.id, "shop_posted_channel_id", channel.id)
        await db.set_setting(guild.id, "shop_message_id", message.id)
        return f"Posted the shop in #{channel.name}."

    async def find_post(self, guild: discord.Guild, settings):
        channel = guild.get_channel(settings["shop_posted_channel_id"]) if settings["shop_posted_channel_id"] else None
        if channel is None or not settings["shop_message_id"]:
            return None
        try:
            return await channel.fetch_message(settings["shop_message_id"])
        except discord.HTTPException:
            return None

    async def refresh_shop(self, guild: discord.Guild) -> Optional[str]:
        """Update the shop post after a price or switch changes. Does nothing if there's no post."""
        settings = await self.bot.db.get_settings(guild.id)
        message = await self.find_post(guild, settings)
        if message is None:
            return None
        try:
            await message.edit(embed=shop_embed(settings), view=self.shop_view(settings))
        except discord.HTTPException as exc:
            log.warning("Couldn't update the shop post: %s", exc)
            return None
        return "The shop post is updated."

    # ---- buttons --------------------------------------------------------------------------------
    async def press(self, interaction: discord.Interaction, key: str) -> None:
        guild = interaction.guild
        if guild is None:
            raise BotError("The shop only works in the server.")
        settings = await self.bot.db.get_settings(guild.id)
        if key == "balance":
            row = await self.bot.db.get_member(guild.id, interaction.user.id)
            have = row["cipher_shards"] if row else 0
            items = [r for r in rewards.on_sale(settings) if r.cost]
            can = [f"{r.emoji} {r.title}" for r in items if r.cost <= have]
            more = f" You can afford: {', '.join(can)}." if can else ""
            await reply(interaction, f"💠 You have **{rewards.ciphers(have)}**.{more}")
            return
        if key == "unrename":
            await interaction.response.defer(ephemeral=True, thinking=True)
            await reply(interaction, await self.rename_cog().undo(guild, interaction.user))
            return
        if key == "rename":
            if not settings["rename_enabled"]:
                raise BotError("Renaming is switched off.")
            text = (f"✏️ Who do you want to rename? It costs **{rewards.ciphers(settings['rename_cost'])}**. "
                    "You type the name next.")
        elif key == "mute":
            if not settings["mute_enabled"]:
                raise BotError("Mutes are switched off.")
            text = (f"🔇 Who do you want to mute for {settings['mute_minutes']} minutes? It costs "
                    f"**{rewards.ciphers(settings['mute_cost'])}**. You confirm next.")
        elif key == "shield":
            if not settings["shield_enabled"]:
                raise BotError("Shields are switched off.")
            await self.shield_checks(guild, interaction.user, settings)
            guards = "renames" + (" and mutes" if settings["mute_enabled"] else "")
            await interaction.response.send_message(
                f"🛡️ Block new {guards} on you for **{rewards.plural(settings['shield_days'], 'day')}** for "
                f"**{rewards.ciphers(settings['shield_cost'])}**?", view=ConfirmShield(self), ephemeral=True)
            return
        elif key == "hint":
            if not settings["hint_enabled"]:
                raise BotError("Decrypt hints are switched off.")
            decrypt = self.bot.get_cog("Decrypt")
            if decrypt is None:
                raise BotError("Decrypt the Grid isn't running right now.")
            await interaction.response.defer(ephemeral=True, thinking=True)
            text = await decrypt.buy_hint(guild, interaction.user, settings["hint_cost"])
            await audit(self.bot, guild, interaction.user, "Decrypt hint bought", details=f"{settings['hint_cost']} "
                                                                                          "Cipher Shards")
            await reply(interaction, text)
            return
        elif key == "gift":
            if not settings["gift_enabled"]:
                raise BotError("Gifts are switched off.")
            text = "🎁 Who do you want to gift Ciphers to? You type the amount next."
        else:
            raise BotError("That reward isn't on sale.")
        await interaction.response.send_message(text, view=PickView(self, key), ephemeral=True)

    # ---- shields --------------------------------------------------------------------------------
    async def shield_checks(self, guild: discord.Guild, member, settings) -> None:
        if not settings["shield_enabled"]:
            raise BotError("Shields are switched off.")
        current = await self.bot.db.active_shield(guild.id, member.id, iso(utcnow()))
        if current is not None:
            raise BotError(f"Your shield is already up until {ts(datetime.fromisoformat(current['ends_at']), 'f')}.")

    async def do_shield(self, guild: discord.Guild, member: discord.Member) -> str:
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        await self.shield_checks(guild, member, settings)
        cost = settings["shield_cost"]
        if await db.change_shards(guild.id, member.id, -cost, "shield") < 0:
            row = await db.get_member(guild.id, member.id)
            have = row["cipher_shards"] if row else 0
            raise BotError(f"A shield costs **{cost}** Cipher Shards and you have **{have}**.")
        now = utcnow()
        until = now + timedelta(days=settings["shield_days"])
        await db.start_shield(guild.id, member.id, cost, iso(now), iso(until))
        await audit(self.bot, guild, member, "Shield", member.mention, f"until {iso(until)} for {cost} Cipher Shards")
        await self.announce(guild, settings, f"🛡️ {member.mention} raised a shield until {ts(until, 'f')}.")
        return f"🛡️ Your shield is up until {ts(until, 'f')}."

    # ---- gifts ----------------------------------------------------------------------------------
    @staticmethod
    def gift_target_problem(giver, target) -> None:
        if target.id == giver.id:
            raise BotError("You can't gift Ciphers to yourself.")
        if target.bot:
            raise BotError("Programs that run the Grid don't need Ciphers.")

    async def do_gift(self, guild: discord.Guild, giver: discord.Member, target: discord.Member, amount: int) -> str:
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if not settings["gift_enabled"]:
            raise BotError("Gifts are switched off.")
        self.gift_target_problem(giver, target)
        row = await db.get_member(guild.id, giver.id)
        have = row["cipher_shards"] if row else 0
        given = await db.gifted_since(guild.id, giver.id, iso(utcnow() - timedelta(hours=24)))
        problem = rewards.gift_problem(amount, have, given, settings["gift_daily_max"])
        if problem:
            raise BotError(problem)
        left = await db.gift(guild.id, giver.id, target.id, amount)
        if left < 0:
            raise BotError("You don't have enough Cipher Shards.")
        await audit(self.bot, guild, giver, "Gift", target.mention, f"{amount} Cipher Shards")
        await self.announce(guild, settings, f"🎁 {giver.mention} gifted **{rewards.ciphers(amount)}** to "
                                             f"{target.mention}.")
        return f"🎁 Sent **{rewards.ciphers(amount)}** to {target.mention}. You have **{rewards.ciphers(left)}** left."

    # ---- mutes ----------------------------------------------------------------------------------
    def mute_problem(self, guild: discord.Guild, buyer, target, settings) -> Optional[str]:
        if target.id == buyer.id:
            return "You can't mute yourself."
        if target.bot:
            return "Programs that run the Grid can't be muted."
        if target.id == guild.owner_id or target.guild_permissions.administrator:
            return "Server owners and admins can't be muted."
        immune = settings["rename_immune_role_id"]
        if immune and any(r.id == immune for r in target.roles):
            return f"{target.mention} is immune to rewards."
        me = guild.me
        if not me.guild_permissions.mute_members:
            return "I need the Mute Members permission to mute anyone."
        if target.top_role >= me.top_role:
            return f"{target.mention}'s roles are above mine, so I can't mute them."
        if target.voice is None or target.voice.channel is None:
            return f"{target.mention} isn't in a voice channel right now. Mutes only work on members in voice."
        if target.voice.mute:
            return f"{target.mention} is already server muted."
        return None

    async def mute_checks(self, guild: discord.Guild, buyer, target, settings) -> None:
        if not settings["mute_enabled"]:
            raise BotError("Mutes are switched off.")
        problem = self.mute_problem(guild, buyer, target, settings)
        if problem:
            raise BotError(problem)
        db = self.bot.db
        bought, on = await db.last_mute_by(guild.id, buyer.id), await db.last_mute_on(guild.id, target.id)
        who, when = rewards.mute_wait(utcnow(), datetime.fromisoformat(bought["started_at"]) if bought else None,
                                      datetime.fromisoformat(on["started_at"]) if on else None,
                                      settings["mute_buyer_hours"], settings["mute_protect_hours"])
        shield = await db.active_shield(guild.id, target.id, iso(utcnow()))
        if shield is not None:
            raise BotError(f"🛡️ {target.mention} has a shield until "
                           f"{ts(datetime.fromisoformat(shield['ends_at']), 'f')}.")
        if who == "buyer":
            raise BotError(f"You can buy another mute {ts(when)}.")
        if who == "target":
            raise BotError(f"{target.mention} was muted recently. They can be muted again {ts(when)}.")

    async def confirm_mute(self, interaction: discord.Interaction, target: discord.Member) -> None:
        settings = await self.bot.db.get_settings(interaction.guild.id)
        await self.mute_checks(interaction.guild, interaction.user, target, settings)
        await interaction.response.edit_message(
            content=f"🔇 Mute {target.mention} for **{settings['mute_minutes']} minutes** for "
                    f"**{rewards.ciphers(settings['mute_cost'])}**?",
            view=ConfirmMute(self, target), allowed_mentions=NO_PINGS)

    async def do_mute(self, guild: discord.Guild, buyer: discord.Member, target: discord.Member) -> str:
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        await self.mute_checks(guild, buyer, target, settings)
        cost, minutes = settings["mute_cost"], settings["mute_minutes"]
        if await db.change_shards(guild.id, buyer.id, -cost, f"mute {target.id}") < 0:
            row = await db.get_member(guild.id, buyer.id)
            have = row["cipher_shards"] if row else 0
            raise BotError(f"A mute costs **{cost}** Cipher Shards and you have **{have}**.")
        now = utcnow()
        until = now + timedelta(minutes=minutes)
        try:
            await target.edit(mute=True, reason=f"Muted by {buyer} for {cost} Cipher Shards")
        except discord.HTTPException as exc:
            await db.change_shards(guild.id, buyer.id, cost, "mute refund")
            log.warning("Mute failed for %s: %s", target.id, exc)
            raise BotError("Discord wouldn't let me mute them. Your Cipher Shards were refunded.") from None
        await db.start_mute(guild.id, buyer.id, target.id, cost, minutes, iso(now), iso(until))
        await audit(self.bot, guild, buyer, "Mute", target.mention, f"{minutes} min for {cost} Cipher Shards")
        await self.announce(guild, settings, f"🔇 {buyer.mention} spent **{cost}** Cipher Shards to mute "
                                             f"{target.mention} in voice until {ts(until, 't')}.")
        return f"Done. {target.mention} is muted in voice until {ts(until, 't')}."

    async def lift(self, guild: discord.Guild, mute) -> None:
        """Unmute a member whose mute is over. If they're not in voice, wait until they join (Discord can't
        unmute someone who isn't connected)."""
        member = guild.get_member(mute["target_id"])
        if member is None:
            await self.bot.db.lift_mute(mute["id"])          # they left the server
            return
        if member.voice is None or member.voice.channel is None:
            return
        if member.voice.mute:
            try:
                await member.edit(mute=False, reason="Cipher Shard mute is over")
            except discord.HTTPException as exc:
                log.warning("Couldn't unmute %s: %s", member.id, exc)
                return
        await self.bot.db.lift_mute(mute["id"])

    @tasks.loop(minutes=1)
    async def unmuter(self) -> None:
        for mute in await self.bot.db.mutes_to_lift(iso(utcnow())):
            guild = self.bot.get_guild(mute["server_id"])
            if guild is None:
                continue
            try:
                await self.lift(guild, mute)
            except Exception:
                log.exception("Couldn't lift mute %s", mute["id"])

    @unmuter.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before, after) -> None:
        """A member whose mute ended while they were out of voice gets unmuted as they join."""
        if after.channel is None or not after.mute or (before.channel is not None and before.mute):
            return
        mute = await self.bot.db.active_mute(member.guild.id, member.id)
        if mute is not None and mute["ends_at"] <= iso(utcnow()):
            await self.lift(member.guild, mute)

    async def announce(self, guild: discord.Guild, settings, text: str) -> None:
        channel = guild.get_channel(settings["rename_channel_id"]) if settings["rename_channel_id"] else None
        if channel is None:
            return
        try:
            await channel.send(text, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            pass


async def setup(bot):
    await bot.add_cog(Rewards(bot))
