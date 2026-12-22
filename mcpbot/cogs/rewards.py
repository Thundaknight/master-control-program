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

A mute MCP doesn't make itself (the member owns the server, is an Administrator or has roles above MCP's, MCP lacks
Mute Members, or Discord refuses) goes to the admins as a request, like the custom rewards below. An admin server
mutes the member by hand and presses Complete; only then are the Cipher Shards charged and the mute's time started.
If MCP can't lift a mute when it ends, it asks the admins the same way. With no channel for requests, MCP refuses
those mutes.

Custom rewards are made on the admin page with their own button text, description, cost and
on/off switch. MCP can't carry them out, so buying one posts a request in the approval channel (the audit channel
when none is set), pinging the admins,
with Complete and Cancel (like name change requests). The Cipher Shards are only taken when an admin presses
Complete. A member can have one open request per custom reward. With neither channel set they can't be bought.
"""
from __future__ import annotations

import io
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import rewards
from ..common import NO_PINGS, BotError, audit, check_reward_rank, is_admin, rank_roles, request_channel
from .rename import admin_roles

log = logging.getLogger("mcp")

PREFIX = "mcp:shop:"
REQUEST_ID = "mcp:rewardreq:"     # + done:<id> or cancel:<id>; works after a restart


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def ts(at: datetime, style: str = "R") -> str:
    return f"<t:{int(at.timestamp())}:{style}>"


def shop_embed(settings, custom=(), rank_roles=None) -> discord.Embed:
    title, description, fields, footer = rewards.shop_text(settings, custom, rank_roles)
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


class CustomShopButton(discord.ui.DynamicItem[discord.ui.Button],
                       template=r"mcp:shop:custom:(?P<id>[0-9]+)"):
    """A custom reward's button on the shop post. Its id is in the custom_id, so it works after a restart."""

    def __init__(self, reward_id: int, label: str = "Reward", emoji: Optional[str] = rewards.CUSTOM_EMOJI):
        super().__init__(discord.ui.Button(label=label[:80], emoji=emoji, style=discord.ButtonStyle.secondary,
                                           custom_id=f"{PREFIX}{rewards.CUSTOM_KEY}{reward_id}"))
        self.reward_id = reward_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(int(match["id"]), item.label or "Reward", item.emoji)

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Rewards")
        try:
            if cog is None:
                raise BotError("The shop isn't available right now.")
            await cog.press_custom(interaction, self.reward_id)
        except BotError as exc:
            await reply(interaction, f"⚠️ {exc}")
        except Exception:
            log.exception("Custom reward %s failed", self.reward_id)
            await reply(interaction, "⚠️ Something went wrong. Try again in a moment.")


class RewardRequestButton(discord.ui.DynamicItem[discord.ui.Button],
                          template=r"mcp:rewardreq:(?P<action>done|cancel):(?P<id>[0-9]+)"):
    """Complete or Cancel on a reward request (custom, mute or unmute) in the approval channel."""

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
        cog = interaction.client.get_cog("Rewards")
        try:
            if cog is None:
                raise BotError("The shop isn't available right now.")
            text = await cog.press_request(interaction, self.request_id, self.action)
        except BotError as exc:
            text = f"⚠️ {exc}"
        except Exception:
            log.exception("Reward request %s failed", self.request_id)
            text = "⚠️ Something went wrong. Try again in a moment."
        await reply(interaction, text)


def request_view(request_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(RewardRequestButton("done", request_id))
    view.add_item(RewardRequestButton("cancel", request_id))
    return view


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
            reward_id = rewards.custom_id(item.key)
            if reward_id is not None:
                self.add_item(CustomShopButton(reward_id, item.label, item.emoji))
            else:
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


class CustomModal(discord.ui.Modal):
    """Redeeming a custom reward: the reward's own fields (text boxes, image or file uploads), or an optional note
    for the admins when it has none. Submit sends the request."""

    def __init__(self, cog: "Rewards", reward):
        super().__init__(title=f"Buy {reward['label']}"[:45])
        self.cog, self.reward_id = cog, reward["id"]
        self.fields = rewards.load_fields(reward["fields"])
        self.inputs: list = []
        price = rewards.ciphers(reward["cost"]) if reward["cost"] else "Free"
        if not self.fields:
            self.note = discord.ui.TextInput(label="Note for the admins (optional)", required=False,
                                             max_length=rewards.NOTE_MAX, style=discord.TextStyle.paragraph,
                                             placeholder=f"{price}, taken when an admin completes it."[:100])
            self.add_item(self.note)
            return
        for field in self.fields:
            if field["kind"] == "text":
                item = discord.ui.TextInput(style=discord.TextStyle.paragraph, required=field["required"],
                                            max_length=rewards.ANSWER_MAX)
            else:
                item = discord.ui.FileUpload(required=field["required"], min_values=1 if field["required"] else 0,
                                             max_values=1)
            self.inputs.append(item)
            self.add_item(discord.ui.Label(text=field["name"], description=field["request"] or None, component=item))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            answers, files = await self.collect(interaction.guild)
            note = "" if self.fields else (self.note.value or "")
            text = await self.cog.request_custom(interaction.guild, interaction.user, self.reward_id, note,
                                                 answers, files)
        except BotError as exc:
            text = f"⚠️ {exc}"
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=NO_PINGS)

    async def collect(self, guild) -> tuple[list[dict], list[discord.File]]:
        """The answers to save, and the uploads to post with the request. Every upload is checked (rewards.py):
        only images, sounds and video, by name, by type and by its actual contents, and no bigger than the
        server lets MCP post."""
        answers, files = [], []
        limit = getattr(guild, "filesize_limit", 10 * 1024 * 1024)
        for field, item in zip(self.fields, self.inputs):
            if field["kind"] == "text":
                answers.append({"name": field["name"], "kind": "text", "value": (item.value or "").strip()})
                continue
            uploads = list(item.values)
            problem = rewards.upload_problem(field, [(a.filename, a.content_type, a.size) for a in uploads], limit)
            if problem:
                raise BotError(problem)
            names = []
            for upload in uploads:
                data = await upload.read()
                problem = rewards.content_problem(field, upload.filename, data[:rewards.SNIFF_BYTES])
                if problem:
                    raise BotError(problem)
                files.append(discord.File(io.BytesIO(data), filename=upload.filename))
                names.append(upload.filename)
            answers.append({"name": field["name"], "kind": field["kind"], "value": names})
        return answers, files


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
        self.bot.add_dynamic_items(CustomShopButton, RewardRequestButton)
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
    def shop_view(self, settings, custom=()) -> Optional[ShopView]:
        items = rewards.on_sale(settings, custom)
        return ShopView(self, items) if items else None

    async def post_shop(self, guild: discord.Guild) -> str:
        """Post the shop in the shop channel, or update the post that is already there. Returns a note."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        channel = guild.get_channel(settings["shop_channel_id"]) if settings["shop_channel_id"] else None
        if channel is None:
            raise BotError("Pick a shop channel first.")
        custom = await db.custom_rewards(guild.id, enabled_only=True)
        embed, view = shop_embed(settings, custom, await rank_roles(self.bot, guild.id)), self.shop_view(settings, custom)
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
        custom = await self.bot.db.custom_rewards(guild.id, enabled_only=True)
        try:
            await message.edit(embed=shop_embed(settings, custom, await rank_roles(self.bot, guild.id)),
                               view=self.shop_view(settings, custom))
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
            custom = await self.bot.db.custom_rewards(guild.id, enabled_only=True)
            rank = row["current_rank"] if row else 1
            limits = {f"{rewards.CUSTOM_KEY}{c['id']}": c["ranks"] for c in custom}
            limits.update({k: settings[v] for k, v in rewards.RANK_LIMITED.items()})
            items = [r for r in rewards.on_sale(settings, custom) if r.cost
                     and rewards.rank_problem(limits.get(r.key, ""), rank) is None]
            can = [f"{r.emoji} {r.title}" for r in items if r.cost <= have]
            more = f" You can afford: {', '.join(can)}." if can else ""
            await reply(interaction, f"💠 You have **{rewards.ciphers(have)}**.{more}")
            return
        if key == "unrename":
            await interaction.response.defer(ephemeral=True, thinking=True)
            await reply(interaction, await self.rename_cog().undo(guild, interaction.user))
            return
        if key in rewards.RANK_LIMITED and settings[f"{key}_enabled"]:
            await check_reward_rank(self.bot, guild, interaction.user, settings[rewards.RANK_LIMITED[key]])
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

    # ---- custom rewards (an admin hands them out) -------------------------------------------------
    async def custom_checks(self, guild: discord.Guild, member, reward_id: int):
        """The custom reward row, if this member can buy it now."""
        db = self.bot.db
        reward = await db.get_custom_reward(reward_id)
        if reward is None or reward["server_id"] != guild.id or not reward["enabled"]:
            raise BotError("That reward isn't on sale any more.")
        on_sale = await db.custom_rewards(guild.id, enabled_only=True)
        if reward_id not in [r["id"] for r in on_sale[:rewards.MAX_CUSTOM_ON_SALE]]:
            raise BotError("That reward isn't on sale any more.")
        await check_reward_rank(self.bot, guild, member, reward["ranks"])
        settings = await db.get_settings(guild.id)
        if request_channel(guild, settings) is None:
            raise BotError("This reward can't be bought right now: the admins haven't set a channel for requests.")
        if await db.open_reward_request(guild.id, member.id, reward_id):
            raise BotError(f"You already asked for **{discord.utils.escape_markdown(reward['label'])}**. "
                           "Wait for an admin to finish it.")
        row = await db.get_member(guild.id, member.id)
        have = row["cipher_shards"] if row else 0
        if have < reward["cost"]:
            raise BotError(f"That costs **{rewards.ciphers(reward['cost'])}** and you have **{rewards.ciphers(have)}**.")
        return reward

    async def press_custom(self, interaction: discord.Interaction, reward_id: int) -> None:
        if interaction.guild is None:
            raise BotError("The shop only works in the server.")
        reward = await self.custom_checks(interaction.guild, interaction.user, reward_id)
        await interaction.response.send_modal(CustomModal(self, reward))

    async def request_custom(self, guild: discord.Guild, member, reward_id: int, note: str = "",
                             answers: Optional[list[dict]] = None, files: Optional[list] = None) -> str:
        """Send the admins a request for a custom reward. Nothing is charged until they press Complete."""
        db = self.bot.db
        reward = await self.custom_checks(guild, member, reward_id)
        settings = await db.get_settings(guild.id)
        channel = request_channel(guild, settings)
        note = " ".join(note.split())[:rewards.NOTE_MAX]
        request_id = await db.add_reward_request(guild.id, reward_id, reward["label"], reward["cost"], member.id, note,
                                                 answers)
        if not await self.post_request(guild, settings, channel, request_id, files):
            raise BotError("I couldn't reach the admins, so nothing was bought. Try again later.")
        await db.add_audit(guild.id, member.id, "Custom reward requested", reward["label"],
                           f"{reward['cost']} Cipher Shards when completed")
        price = f"**{rewards.ciphers(reward['cost'])}** are" if reward["cost"] else "Nothing is"
        return (f"{rewards.CUSTOM_EMOJI} Sent to the admins. {price} taken from you when an admin completes "
                "it.")

    async def post_request(self, guild: discord.Guild, settings, channel, request_id: int,
                           files: Optional[list] = None) -> bool:
        """Post a saved request, pinging the admins. False (and the request is closed) if Discord refused."""
        db = self.bot.db
        request = await db.get_reward_request(request_id)
        roles = admin_roles(guild, settings)
        pings = " ".join(r.mention for r in roles) or f"<@{guild.owner_id}>"
        try:
            message = await channel.send(
                f"{pings} a reward needs an admin.", embed=self.request_embed(request), view=request_view(request_id),
                files=files or [],
                allowed_mentions=discord.AllowedMentions(everyone=False, users=not roles, roles=roles))
        except discord.HTTPException as exc:
            log.warning("Could not post a reward request: %s", exc)
            await db.resolve_reward_request(request_id, "cancelled", 0)
            return False
        if message is not None:
            await db.set_reward_request_message(request_id, message.channel.id, message.id)
        return True

    @staticmethod
    def request_embed(request, status: str = "", by: Optional[int] = None) -> discord.Embed:
        label, cost, buyer = discord.utils.escape_markdown(request["label"]), request["cost"], request["buyer_id"]
        price = f"That takes **{cost}** Cipher Shards from <@{buyer}>." if cost else "It's free."
        text = (f"<@{buyer}> bought **{label}**.\nGive it to them, then press **Complete**. {price} "
                "Press **Cancel** if it can't be done; nothing is charged.")
        title = f"{rewards.CUSTOM_EMOJI} Reward needs an admin"
        if request["kind"] == "mute":
            title = "🔇 Mute needs an admin"
            text = (f"<@{buyer}> wants to mute <@{request['target_id']}> in voice for {request['minutes']} minutes.\n"
                    "Right-click them in the voice channel and pick **Server Mute**, then press **Complete**. "
                    f"{price} The {request['minutes']} minutes start when you press it. "
                    "Press **Cancel** if it can't be done; nothing is charged.")
        elif request["kind"] == "unmute":
            title = "🔊 Unmute needs an admin"
            text = (f"<@{request['target_id']}>'s mute is over. Take **Server Mute** off them in the voice channel, "
                    "then press **Complete**. Nothing is charged.")
        colour = {"done": 0x2ECC71, "cancelled": 0x7F8C8D}.get(status, 0xFFB000)
        embed = discord.Embed(title=title, description=text, colour=colour, timestamp=discord.utils.utcnow())
        if request["why"]:
            embed.add_field(name="Why MCP couldn't", value=request["why"][:1024], inline=False)
        if request["note"]:
            embed.add_field(name="Their note", value=discord.utils.escape_markdown(request["note"])[:1024],
                            inline=False)
        for answer in rewards.load_answers(request["answers"])[:rewards.MAX_FIELDS]:
            value = answer.get("value")
            if isinstance(value, list):
                shown = ", ".join(v if v.startswith("https://") else f"`{v}` (attached)" for v in map(str, value))
            else:
                shown = discord.utils.escape_markdown(str(value or ""))
            embed.add_field(name=str(answer.get("name", "Field"))[:256], value=(shown or "(left empty)")[:1024],
                            inline=False)
        if status:
            embed.add_field(name="Completed by" if status == "done" else "Cancelled by", value=f"<@{by}>")
        embed.set_footer(text=f"Reward request {request['id']}")
        return embed

    async def press_request(self, interaction: discord.Interaction, request_id: int, action: str) -> str:
        guild, admin = interaction.guild, interaction.user
        if guild is None or not await is_admin(self.bot, admin):
            raise BotError("Only Grid administrators can complete reward requests.")
        db = self.bot.db
        request = await db.get_reward_request(request_id)
        if request is None or request["server_id"] != guild.id or request["status"] != "open":
            raise BotError("That request has already been handled.")
        status = "done" if action == "done" else "cancelled"
        if not await db.resolve_reward_request(request_id, status, admin.id):
            raise BotError("That request has already been handled.")
        handle = self.close_custom if request["kind"] == "custom" else self.close_mute_request
        try:
            text = await handle(guild, request, admin, status)
        except BotError:
            await db.reopen_reward_request(request_id)
            raise
        message = getattr(interaction, "message", None)
        if message is not None:
            try:
                await message.edit(embed=self.request_embed(request, status, admin.id), view=None)
            except discord.HTTPException as exc:
                log.warning("Could not update reward request %s: %s", request_id, exc)
        return text

    async def charge_request(self, guild: discord.Guild, request, reason: str) -> None:
        buyer, cost = request["buyer_id"], request["cost"]
        if cost and await self.bot.db.change_shards(guild.id, buyer, -cost, reason[:100]) < 0:
            raise BotError(f"<@{buyer}> doesn't have **{cost}** Cipher Shards any more. Cancel the request instead.")

    async def close_custom(self, guild: discord.Guild, request, admin, status: str) -> str:
        db = self.bot.db
        buyer, cost, label = request["buyer_id"], request["cost"], request["label"]
        if status == "done":
            await self.charge_request(guild, request, f"reward {label}")
            await db.add_audit(guild.id, admin.id, "Custom reward completed", f"<@{buyer}>",
                               f"{label}, {cost} Cipher Shards")
            settings = await db.get_settings(guild.id)
            await self.announce(guild, settings, f"{rewards.CUSTOM_EMOJI} <@{buyer}> bought "
                                                 f"**{discord.utils.escape_markdown(label)}**.")
            return f"Done. {cost} Cipher Shards taken from <@{buyer}>." if cost else "Done. It was free."
        await db.add_audit(guild.id, admin.id, "Custom reward cancelled", f"<@{buyer}>", f"{label}, nothing charged")
        return "Cancelled. Nothing was charged."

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
        await check_reward_rank(self.bot, guild, member, settings["shield_ranks"])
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
        await check_reward_rank(self.bot, guild, giver, settings["gift_ranks"])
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
        immune = settings["rename_immune_role_id"]
        if immune and any(r.id == immune for r in target.roles):
            return f"{target.mention} is immune to rewards."
        why = self.why_manual(guild, target)
        if why and request_channel(guild, settings) is None:
            return f"I can't mute {target.mention}: {why}."
        if target.voice is None or target.voice.channel is None:
            return f"{target.mention} isn't in a voice channel right now. Mutes only work on members in voice."
        if target.voice.mute:
            return f"{target.mention} is already server muted."
        return None

    @staticmethod
    def why_manual(guild: discord.Guild, target) -> str:
        """Why an admin has to mute this member by hand; empty when MCP can do it (or shouldn't without asking)."""
        if target.id == guild.owner_id:
            return "they own the server"
        if target.guild_permissions.administrator:
            return "they're a server Administrator"
        if not guild.me.guild_permissions.mute_members:
            return "I don't have the Mute Members permission"
        if target.top_role >= guild.me.top_role:
            return "their roles are above mine"
        return ""

    async def mute_checks(self, guild: discord.Guild, buyer, target, settings) -> None:
        if not settings["mute_enabled"]:
            raise BotError("Mutes are switched off.")
        await check_reward_rank(self.bot, guild, buyer, settings["mute_ranks"])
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
        if await db.open_mute_request(guild.id, "mute", buyer_id=buyer.id):
            raise BotError("You already have a mute waiting for an admin.")
        if await db.open_mute_request(guild.id, "mute", target_id=target.id):
            raise BotError(f"{target.mention} already has a mute waiting for an admin.")

    async def confirm_mute(self, interaction: discord.Interaction, target: discord.Member) -> None:
        settings = await self.bot.db.get_settings(interaction.guild.id)
        await self.mute_checks(interaction.guild, interaction.user, target, settings)
        by_hand = (" I can't mute them myself, so this goes to the admins, and you only pay if one does it."
                   if self.why_manual(interaction.guild, target) else "")
        await interaction.response.edit_message(
            content=f"🔇 Mute {target.mention} for **{settings['mute_minutes']} minutes** for "
                    f"**{rewards.ciphers(settings['mute_cost'])}**?{by_hand}",
            view=ConfirmMute(self, target), allowed_mentions=NO_PINGS)

    async def do_mute(self, guild: discord.Guild, buyer: discord.Member, target: discord.Member) -> str:
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        await self.mute_checks(guild, buyer, target, settings)
        cost, minutes = settings["mute_cost"], settings["mute_minutes"]
        row = await db.get_member(guild.id, buyer.id)
        have = row["cipher_shards"] if row else 0
        too_poor = f"A mute costs **{cost}** Cipher Shards and you have **{have}**."
        sent = (f"⏳ I can't mute {target.mention} myself, so I've asked the admins to do it. Your **{cost}** Cipher Shards "
                "are only taken when an admin completes it.")
        why = self.why_manual(guild, target)
        if why:
            if have < cost:
                raise BotError(too_poor)
            if not await self.ask_mute(guild, settings, "mute", buyer.id, target, why, cost, minutes):
                raise BotError("I couldn't reach the admins, so nothing was bought. Try again later.")
            return sent
        if await db.change_shards(guild.id, buyer.id, -cost, f"mute {target.id}") < 0:
            raise BotError(too_poor)
        try:
            await target.edit(mute=True, reason=f"Muted by {buyer} for {cost} Cipher Shards")
        except discord.HTTPException as exc:
            await db.change_shards(guild.id, buyer.id, cost, "mute refund")
            log.warning("Mute failed for %s: %s", target.id, exc)
            # Only a refusal is worth an admin's time; other errors (they just left voice) aren't fixed by hand.
            if exc.status == 403 and await self.ask_mute(guild, settings, "mute", buyer.id, target,
                                                         f"Discord refused: {exc.text or exc.status}"[:200], cost, minutes):
                return sent
            raise BotError("Discord wouldn't let me mute them. Your Cipher Shards were refunded.") from None
        until = await self.record_mute(guild, settings, buyer.id, target, cost, minutes)
        return f"Done. {target.mention} is muted in voice until {ts(until, 't')}."

    async def record_mute(self, guild: discord.Guild, settings, buyer_id: int, target, cost: int, minutes: int,
                          by_hand: bool = False) -> datetime:
        """Start the mute's time (after they're muted and the shards are charged), log and announce it."""
        now = utcnow()
        until = now + timedelta(minutes=minutes)
        await self.bot.db.start_mute(guild.id, buyer_id, target.id, cost, minutes, iso(now), iso(until))
        await audit(self.bot, guild, guild.get_member(buyer_id), "Mute completed by hand" if by_hand else "Mute",
                    target.mention, f"{minutes} min for {cost} Cipher Shards")
        await self.announce(guild, settings, f"🔇 <@{buyer_id}> spent **{cost}** Cipher Shards to mute "
                                             f"{target.mention} in voice until {ts(until, 't')}.")
        return until

    async def ask_mute(self, guild: discord.Guild, settings, kind: str, buyer_id: int, target, why: str,
                       cost: int = 0, minutes: int = 0, mute_id: Optional[int] = None) -> bool:
        """Ask the admins to mute (or unmute) a member by hand. False if there's nowhere to ask."""
        channel = request_channel(guild, settings)
        if channel is None:
            return False
        label = f"{'Mute' if kind == 'mute' else 'Unmute'} {target.display_name}"
        request_id = await self.bot.db.add_mute_request(guild.id, kind, label, buyer_id, target.id, why, cost,
                                                        minutes, mute_id)
        if not await self.post_request(guild, settings, channel, request_id):
            return False
        await self.bot.db.add_audit(guild.id, buyer_id if kind == "mute" else None,
                                    "Mute sent to admins" if kind == "mute" else "Unmute sent to admins",
                                    target.mention, why)
        return True

    async def close_mute_request(self, guild: discord.Guild, request, admin, status: str) -> str:
        db = self.bot.db
        kind, target_id = request["kind"], request["target_id"]
        mention, target = f"<@{target_id}>", guild.get_member(target_id)
        voice = target.voice if target is not None else None
        in_voice = voice is not None and voice.channel is not None
        if kind == "unmute":
            if status == "done" and in_voice and voice.mute:
                raise BotError(f"{mention} is still server muted. Unmute them first, then press Complete.")
            await db.lift_mute(request["mute_id"])      # also on Cancel, or MCP would ask again every minute
            await db.add_audit(guild.id, admin.id, "Unmute completed by hand" if status == "done" else
                               "Unmute cancelled", mention)
            return "Marked as done." if status == "done" else "Cancelled. I won't ask again."
        if status == "cancelled":
            await db.add_audit(guild.id, admin.id, "Mute cancelled", mention, "nothing charged")
            return "Cancelled. Nothing was charged."
        if target is None:
            await db.add_audit(guild.id, admin.id, "Mute closed", mention, "they left the server")
            return "They've left the server, so nothing was charged."
        if not in_voice or not voice.mute:
            raise BotError(f"{mention} isn't server muted in a voice channel right now. Mute them first, then press "
                           "Complete, or press Cancel.")
        await self.charge_request(guild, request, f"mute {target_id}")
        until = await self.record_mute(guild, await db.get_settings(guild.id), request["buyer_id"], target,
                                       request["cost"], request["minutes"], by_hand=True)
        return (f"Done. {request['cost']} Cipher Shards taken from <@{request['buyer_id']}>. The mute runs until "
                f"{ts(until, 't')}. I'll unmute them then, or ask here if I can't.")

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
                if exc.status == 403 and not await self.bot.db.open_mute_request(guild.id, "unmute", target_id=member.id):
                    await self.ask_mute(guild, await self.bot.db.get_settings(guild.id), "unmute", mute["buyer_id"],
                                        member, f"Discord refused: {exc.text or exc.status}"[:200], mute_id=mute["id"])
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
