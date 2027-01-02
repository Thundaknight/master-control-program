"""Data Heist: a weekly vault members stake Cipher Shards in, cracked (or not) at the end of the week.

On the opening day and hour (Monday at 9 AM Pacific by default) the vault posts in its own channel, or the game
channel (only on that day: turning the game on mid-week waits for the next opening day), with an "Add Ciphers" button. The
button opens a pop-up for the amount; MCP takes the shards straight away and the post updates. On the crack day and
hour (Friday at 6 PM by default) MCP rolls: a crack pays every crew member their share, a failure loses the stakes. The result is its own post,
with the story of the heist when that is on (../heiststory.py), and the vault's button is greyed out. With a temporary channel category set, the vault gets its
own #data-heist channel for the week: the result posts in the announcement channel and the channel is deleted. The button's custom_id is fixed, so it keeps working after a restart. Rules
live in ../heist.py.
"""
from __future__ import annotations

import logging
import random
from datetime import date, datetime, time, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import grid, heiststory
from .. import heist as rules
from ..common import NO_PINGS, post_embed
from .. import surge as surge_rules
from ..namefilter import TermLists
from ..telemetry import gemini_text
from . import gamechannel

log = logging.getLogger("mcp")

BUTTON_ID = "mcp:heist:stake"
COLOUR = 0xB026FF
CRACKED_COLOUR = 0xFFD700
FAILED_COLOUR = 0xFF3B3B
CLOSED_COLOUR = 0x3A3F55
CREW_SHOWN = 15


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def planned_crack(start: date, settings) -> datetime:
    """When a vault opening on `start` would be cracked, with today's settings."""
    return rules.crack_at(start, settings["heist_crack_hour"], grid.ZONE, settings["heist_open_day"],
                          settings["heist_crack_day"], settings["heist_open_hour"])


def crack_time(row, settings) -> datetime:
    """The vault's crack time: the one saved when it opened (older vaults: from the settings)."""
    if row["crack_at"]:
        return datetime.fromisoformat(row["crack_at"])
    return planned_crack(date.fromisoformat(row["week"]), settings)


def current_open(settings, now: datetime) -> date:
    """The day the vault running at `now` opened (or would have): the latest open day whose hour has passed."""
    return surge_rules.current_start(now, settings["heist_open_day"], settings["heist_open_hour"], grid.ZONE)


def crew_lines(stakes: dict[int, int], payouts: Optional[dict[int, int]] = None) -> str:
    if not stakes:
        return "Nobody yet. Be the first."
    lines = []
    for uid, amount in list(stakes.items())[:CREW_SHOWN]:
        line = f"<@{uid}> staked **{amount}**"
        if payouts is not None:
            line += f" → won **{payouts.get(uid, 0)}**"
        lines.append(line)
    if len(stakes) > CREW_SHOWN:
        lines.append(f"…and {len(stakes) - CREW_SHOWN} more.")
    return "\n".join(lines)


def vault_embed(row, stakes: dict[int, int], settings, payouts: Optional[dict[int, int]] = None,
                story: Optional[str] = None) -> discord.Embed:
    """The vault post, open or resolved. An open vault uses the admin's text (settings' post_heist, posttext). A
    `story` goes above a resolved vault's numbers."""
    vault = rules.vault_total(row["seed"], row["carry_in"], stakes)
    crack = crack_time(row, settings)
    status = row["status"]
    if status == "open":
        pct = rules.chance(len(stakes), settings["heist_base_chance"], settings["heist_chance_per_member"],
                           settings["heist_max_chance"])
        return post_embed("heist", settings.get("post_heist"), {
            "vault": vault, "crew_count": len(stakes), "crew_list": crew_lines(stakes),
            "chance": f"**{pct}%**" if stakes else (f"{settings['heist_base_chance']}% + "
                                                     f"{settings['heist_chance_per_member']}% a member"),
            "crack_day": surge_rules.DAY_NAMES[crack.astimezone(grid.ZONE).weekday()],
            "crack_time": f"<t:{int(crack.timestamp())}:F>", "crack_in": f"<t:{int(crack.timestamp())}:R>",
            "max_stake": settings["heist_max_stake"], "base_chance": settings["heist_base_chance"],
            "per_member": settings["heist_chance_per_member"], "max_chance": settings["heist_max_chance"],
            "payout_pct": settings["heist_multiplier"], "on_fail": rules.fail_text(settings["heist_on_fail"]),
            "seed": row["seed"]}, COLOUR)
    if status == "cracked":
        embed = discord.Embed(
            title="💰 Data Heist: vault cracked!",
            description=f"Rolled **{row['roll']}** against a **{row['chance']}%** chance. The crew split "
                        f"**{row['payout_total']}** Cipher Shards.",
            colour=CRACKED_COLOUR)
    elif status == "failed":
        lost = "The stakes are gone"
        if row["carry_out"]:
            lost += f", and **{row['carry_out']}** Cipher Shards carry over to next week's vault"
        embed = discord.Embed(
            title="🚨 Data Heist: alarm tripped",
            description=f"Rolled **{row['roll']}** against a **{row['chance']}%** chance. {lost}.",
            colour=FAILED_COLOUR)
    else:
        embed = discord.Embed(title="🔒 Data Heist: vault closed", description="Nobody joined the crew this week.",
                              colour=CLOSED_COLOUR)
    if story:
        embed.description = f"{story}\n\n{embed.description}"
    embed.add_field(name="Crew", value=crew_lines(stakes, payouts if status == "cracked" else None), inline=False)
    return embed


def locked_view(label: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=label, emoji="🔒", style=discord.ButtonStyle.secondary, disabled=True,
                                    custom_id=BUTTON_ID))
    return view


class StakeModal(discord.ui.Modal, title="Add Ciphers to the vault"):
    def __init__(self, cog: "DataHeist", heist_id: int, room: int, balance: int):
        super().__init__()
        self.cog, self.heist_id = cog, heist_id
        self.amount = discord.ui.TextInput(label=f"Cipher Shards (you can add up to {min(room, balance)})",
                                           min_length=1, max_length=6, placeholder="10")
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.add_stake(interaction, self.heist_id, self.amount.value)


class StakeView(discord.ui.View):
    def __init__(self, cog: "DataHeist"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Add Ciphers", emoji="💠", style=discord.ButtonStyle.primary, custom_id=BUTTON_ID)
    async def stake(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.open_stake(interaction)


class DataHeist(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.view = StakeView(self)

    async def cog_load(self) -> None:
        self.bot.add_view(self.view)
        self.loop.start()

    async def cog_unload(self) -> None:
        self.loop.cancel()
        self.view.stop()

    @tasks.loop(minutes=5)
    async def loop(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.tick(guild)
            except Exception:
                log.exception("Data Heist: tick failed in %s", guild.id)

    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None,
                   rng: Optional[random.Random] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        for row in await db.open_heists(guild.id):
            if now >= crack_time(row, settings):
                await self.crack(guild, row, rng)
        await gamechannel.sweep(guild, db, "heists", "Data Heist")
        start = current_open(settings, now)
        # Only on the opening day itself (later that day if MCP was offline at the hour). Turning the game on
        # mid-week waits for the next opening day; the admin page's "Open this week's vault now" still opens one early.
        if settings["heist_enabled"] and grid.local_day(now) == start and now < planned_crack(start, settings) \
                and await db.heist_for_week(guild.id, start.isoformat()) is None \
                and not await db.open_heists(guild.id):
            await self.open_vault(guild, settings, start)

    async def run_now(self, guild: discord.Guild) -> str:
        """For the admin page: open this week's vault now, if it isn't open."""
        settings = await self.bot.db.get_settings(guild.id)
        start = current_open(settings, utcnow())
        if utcnow() >= planned_crack(start, settings):
            return (f"This week's crack time has passed. The next vault opens "
                    f"{surge_rules.schedule_text(settings['heist_open_day'], settings['heist_open_hour'])}.")
        if await self.bot.db.open_heists(guild.id):
            return "A vault is already open."
        return await self.open_vault(guild, settings, start)

    async def open_vault(self, guild: discord.Guild, settings, monday: date) -> str:
        db = self.bot.db
        if gamechannel.category_of(guild, settings, "heist") is None \
                and gamechannel.game_channel(guild, settings, "heist_channel_id") is None:
            return "Data Heist has no channel. Pick one on the admin page, or set the game channel."
        last = await db.last_heist_before(guild.id, monday.isoformat())
        carry = (last["carry_out"] or 0) if last is not None else 0
        if await db.heist_for_week(guild.id, monday.isoformat()) is not None:
            return "This week's vault is already open."
        channel, temp = await gamechannel.open_channel(guild, settings, "heist", "data-heist")
        if channel is None:
            return "Data Heist couldn't make its channel and has no other channel to post in."
        heist_id = await db.create_heist(guild.id, monday.isoformat(), settings["heist_seed"], carry)
        if heist_id is None:
            if temp:
                await gamechannel.remove(guild, channel.id, "Data Heist")
            return "This week's vault is already open."
        await db.update_heist(heist_id, channel_id=channel.id, temp_channel=int(temp),
                              crack_at=planned_crack(monday, settings).astimezone(timezone.utc)
                              .isoformat(timespec="seconds"))
        row = await db.get_heist(heist_id)
        message = await channel.send(embed=vault_embed(row, {}, settings), view=self.view, allowed_mentions=NO_PINGS)
        await db.update_heist(heist_id, message_id=message.id)
        where = f"its own channel #{channel.name}" if temp else f"#{channel.name}"
        return f"Data Heist vault opened in {where}."

    async def crack(self, guild: discord.Guild, row, rng: Optional[random.Random] = None) -> Optional[str]:
        """Roll for the vault, pay out or not, and post the result. Returns the new status."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        stakes = await db.heist_stakes(row["id"])
        vault = rules.vault_total(row["seed"], row["carry_in"], stakes)
        payouts: dict[int, int] = {}
        story = None
        if not stakes:
            if not await db.resolve_heist(row["id"], "empty"):
                return None
            await db.update_heist(row["id"], carry_out=row["carry_in"])      # nobody played: the carry waits
            status = "empty"
        else:
            pct = rules.chance(len(stakes), settings["heist_base_chance"], settings["heist_chance_per_member"],
                               settings["heist_max_chance"])
            value = rules.roll(rng)
            status = "cracked" if rules.cracked(value, pct) else "failed"
            if settings["heist_story"]:
                # Before anything is saved: if MCP restarts while Gemini is writing, the vault is still open and the
                # next tick cracks it, instead of the crew never getting a result post.
                story = await self.write_story(guild, list(stakes), status == "cracked")
            if not await db.resolve_heist(row["id"], status):
                return None
            if status == "cracked":
                payouts = rules.payouts(stakes, vault, settings["heist_multiplier"])
                for uid, amount in payouts.items():
                    await db.set_stake_payout(row["id"], uid, amount)
                    if amount:
                        await db.change_shards(guild.id, uid, amount, f"Data Heist payout (vault {row['id']})")
                await db.update_heist(row["id"], chance=pct, roll=value, payout_total=sum(payouts.values()),
                                      carry_out=0)
            else:
                await db.update_heist(row["id"], chance=pct, roll=value, payout_total=0,
                                      carry_out=rules.carry_after_fail(vault, settings["heist_on_fail"]))
        row = await db.get_heist(row["id"])
        if row["temp_channel"]:
            # The vault's channel goes now, so the result (empty vaults too) goes to the announcement channel.
            channel = gamechannel.announce_channel(guild, settings, "heist")
            if channel is not None:
                try:
                    await channel.send(embed=vault_embed(row, stakes, settings, payouts, story),
                                       allowed_mentions=NO_PINGS)
                except discord.HTTPException as exc:
                    log.warning("Data Heist: couldn't post the result: %s", exc)
            await gamechannel.remove(guild, row["channel_id"], "Data Heist")
            return status
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is not None and row["message_id"]:
            try:
                label = {"cracked": "Vault cracked", "failed": "Alarm tripped"}.get(status, "Vault closed")
                await channel.get_partial_message(row["message_id"]).edit(
                    embed=vault_embed(row, stakes, settings, payouts), view=locked_view(label))
            except discord.HTTPException as exc:
                log.warning("Data Heist: couldn't edit vault %s: %s", row["id"], exc)
            if status != "empty":
                try:
                    await channel.send(embed=vault_embed(row, stakes, settings, payouts, story),
                                       allowed_mentions=NO_PINGS)
                except discord.HTTPException as exc:
                    log.warning("Data Heist: couldn't post the result: %s", exc)
        return status

    async def write_story(self, guild: discord.Guild, crew: list[int], success: bool) -> Optional[str]:
        """The story for the result post: Gemini's, or the built-in one. Never raises, so it can't stop a payout."""
        try:
            cast, extras = heiststory.casting(crew)
            text = await gemini_text(heiststory.prompt_for(len(cast), success, random.choice(heiststory.SCENES)),
                                     server_id=guild.id, temperature=1.1, label=heiststory.LABEL, timeout=20,
                                     retry_delays=(3.0,), max_tokens=heiststory.MAX_TOKENS)
            terms = await self.bot.db.filter_terms(guild.id) if text else []
            lists = TermLists({t["term"] for t in terms if t["list"] == "block"},
                              {t["term"] for t in terms if t["list"] == "allow"})
            template = heiststory.parse_reply(text, len(cast), success, lists)
            if text and template is None:
                log.warning("Data Heist: Gemini's story wasn't usable, using the built-in one")
            story = heiststory.render(template, cast, extras) if template else None
            return story or heiststory.render(heiststory.builtin(len(cast), success), cast, extras)
        except Exception:
            log.exception("Data Heist: couldn't write the story in %s", guild.id)
            return None

    async def refresh(self, guild: discord.Guild, heist_id: int) -> None:
        db = self.bot.db
        row = await db.get_heist(heist_id)
        if row is None or not row["message_id"]:
            return
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None:
            return
        settings = await db.get_settings(guild.id)
        try:
            await channel.get_partial_message(row["message_id"]).edit(
                embed=vault_embed(row, await db.heist_stakes(heist_id), settings), view=self.view)
        except discord.HTTPException as exc:
            log.warning("Data Heist: couldn't edit vault %s: %s", heist_id, exc)

    async def _open_row(self, interaction: discord.Interaction, heist_id: Optional[int] = None):
        db = self.bot.db
        row = await db.get_heist(heist_id) if heist_id else await db.heist_by_message(interaction.message.id)
        if row is None or row["status"] != "open":
            return None, None
        settings = await db.get_settings(interaction.guild_id)
        if utcnow() >= crack_time(row, settings):
            return None, None
        return row, settings

    async def open_stake(self, interaction: discord.Interaction) -> None:
        row, settings = await self._open_row(interaction)
        if row is None:
            await interaction.response.send_message("This vault is closed.", ephemeral=True)
            return
        db = self.bot.db
        already = (await db.heist_stakes(row["id"])).get(interaction.user.id, 0)
        member = await db.get_member(interaction.guild_id, interaction.user.id)
        balance = member["cipher_shards"] if member else 0
        room = settings["heist_max_stake"] - already
        problem = rules.stake_problem(1, already, settings["heist_max_stake"], balance)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return
        await interaction.response.send_modal(StakeModal(self, row["id"], room, balance))

    async def add_stake(self, interaction: discord.Interaction, heist_id: int, text: str) -> None:
        row, settings = await self._open_row(interaction, heist_id)
        if row is None:
            await interaction.response.send_message("Too late: this vault is closed.", ephemeral=True)
            return
        db = self.bot.db
        amount = rules.parse_amount(text)
        already = (await db.heist_stakes(heist_id)).get(interaction.user.id, 0)
        member = await db.get_member(interaction.guild_id, interaction.user.id)
        balance = member["cipher_shards"] if member else 0
        problem = rules.stake_problem(amount or 0, already, settings["heist_max_stake"], balance)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return
        total = await db.add_stake(interaction.guild_id, heist_id, interaction.user.id, amount,
                                   settings["heist_max_stake"])
        if total < 0:
            await interaction.response.send_message("That didn't go through. Check your balance and try again.",
                                                    ephemeral=True)
            return
        await interaction.response.send_message(
            f"💠 You added **{amount}** Cipher Shards. Your stake this week is **{total}**, and you have "
            f"**{balance - amount}** left.", ephemeral=True)
        await self.refresh(interaction.guild, heist_id)


async def setup(bot):
    await bot.add_cog(DataHeist(bot))
