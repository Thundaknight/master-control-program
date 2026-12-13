"""Decrypt the Grid: the daily word game, posted at noon Pacific, and Cipher Shards.

The round is one embed in the game channel with a "Transmit guess" button. The button opens a pop-up; wrong
guesses get a private "Decryption failed" reply and the embed's guess count goes up. The first right guess wins
Cipher Shards and Decrypt XP, the embed shows the winner, and the channel gets one line (with no pings).

The button's custom_id is fixed, so it keeps working after a restart. Rules live in ../decrypt.py.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time as clock
from datetime import datetime, time, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import decrypt as rules
from .. import grid
from ..common import NO_PINGS, BotError
from ..telemetry import gemini_text

log = logging.getLogger("mcp")

ROUND_TIME = time(12, 0, tzinfo=grid.ZONE)
BUTTON_ID = "mcp:decrypt:guess"
COLOUR = 0x00F0FF
SOLVED_COLOUR = 0x00FF88
CLOSED_COLOUR = 0x3A3F55
EDIT_DELAY = 3          # seconds: guesses close together share one embed edit


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def fallback_clue(word: str) -> str:
    vowels = sum(1 for ch in word if ch in "AEIOU")
    return f"It has {vowels} vowel{'s' if vowels != 1 else ''}."


def round_embed(rnd, winner_name: Optional[str] = None, now: Optional[datetime] = None) -> discord.Embed:
    """The round's embed, for any state: open, solved or closed unsolved."""
    word = rnd["word"]
    started = rules.iso_to_dt(rnd["started_at"])
    revealed = rnd["hints_revealed"]
    if rnd["winner_id"]:
        solved = rules.iso_to_dt(rnd["solved_at"])
        embed = discord.Embed(
            title="🔓 Decrypt the Grid: decrypted",
            description=(f"The key was **{word}**.\nCracked by <@{rnd['winner_id']}> <t:{int(solved.timestamp())}:R> "
                         f"for **{rnd['shards_awarded']}** Cipher Shards."),
            colour=SOLVED_COLOUR,
        )
    elif rnd["closed"]:
        embed = discord.Embed(
            title="🔒 Decrypt the Grid: transmission lost",
            description=f"Nobody cracked it. The key was **{word}**.",
            colour=CLOSED_COLOUR,
        )
    else:
        embed = discord.Embed(
            title="🔐 Decrypt the Grid",
            description=("An encrypted transmission was intercepted. Unscramble it and press **Transmit guess**.\n"
                         "The first program to decrypt it wins Cipher Shards."),
            colour=COLOUR,
        )
        embed.add_field(name="Cipher", value=f"```{' '.join(rules.scramble(word, rnd['id']))}```", inline=False)
        embed.add_field(name="Length", value=f"{len(word)} letters")
        embed.add_field(name="Reward", value=f"{rules.base_for(revealed)} Cipher Shards × your rank multiplier (x1 to x{rules.MAX_MULTIPLIER})")
        hints = []
        if revealed >= 1:
            hints.append(f"`{rules.pattern(word, revealed)}`")
        if revealed >= 2 and rnd["clue"]:
            hints.append(f"Clue: *{rnd['clue']}*")
        nxt = rules.next_hint_at(started, revealed)
        if nxt is not None:
            hints.append(f"Next hint <t:{int(nxt.timestamp())}:R>")
        embed.add_field(name="Hints", value="\n".join(hints) or "None yet", inline=False)
    embed.set_footer(text=f"{rnd['guesses']} guess{'es' if rnd['guesses'] != 1 else ''} transmitted")
    embed.timestamp = started
    return embed


class GuessModal(discord.ui.Modal, title="Transmit guess"):
    def __init__(self, cog: "Decrypt", round_id: int, length: int):
        super().__init__()
        self.cog, self.round_id = cog, round_id
        self.guess = discord.ui.TextInput(label=f"Decryption key ({length} letters)", min_length=1, max_length=32)
        self.add_item(self.guess)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_guess(interaction, self.round_id, self.guess.value)


class GuessView(discord.ui.View):
    """The one persistent button. It looks the round up from the message it is on."""

    def __init__(self, cog: "Decrypt"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Transmit guess", emoji="🔐", style=discord.ButtonStyle.primary, custom_id=BUTTON_ID)
    async def transmit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.open_guess(interaction)


class Decrypt(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.view = GuessView(self)
        self.cooldowns: dict[tuple[int, int], float] = {}
        self.edit_tasks: dict[int, asyncio.Task] = {}
        self.locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        self.bot.add_view(self.view)
        self.noon.start()
        self.hints.start()

    async def cog_unload(self) -> None:
        self.noon.cancel()
        self.hints.cancel()
        self.view.stop()

    def lock(self, guild_id: int) -> asyncio.Lock:
        return self.locks.setdefault(guild_id, asyncio.Lock())

    # ---- the daily round ------------------------------------------------------------------
    @tasks.loop(time=ROUND_TIME)
    async def noon(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.start_round(guild)
            except Exception:
                log.exception("Decrypt the Grid: couldn't start a round in %s", guild.id)

    @tasks.loop(minutes=5)
    async def hints(self) -> None:
        for rnd in await self.bot.db.open_rounds():
            guild = self.bot.get_guild(rnd["server_id"])
            if guild is None:
                continue
            try:
                await self.reveal_hints(guild, rnd)
            except Exception:
                log.exception("Decrypt the Grid: hint update failed for round %s", rnd["id"])

    @noon.before_loop
    @hints.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def start_round(self, guild: discord.Guild, today=None, force: bool = False) -> str:
        """Close yesterday's round and post today's. Returns what happened, for the admin command."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if not settings["game_enabled"] and not force:
            return "Decrypt the Grid is off."
        channel = guild.get_channel(settings["game_channel_id"]) if settings["game_channel_id"] else None
        if channel is None:
            return "Decrypt the Grid has no channel. Set one with `/mcp game channel`."
        today = today or grid.local_day()
        async with self.lock(guild.id):
            if await db.round_for_day(guild.id, today.isoformat()) is not None:
                return "Today's round has already started."
            for old in await db.open_rounds():
                if old["server_id"] == guild.id:
                    await db.update_round(old["id"], closed=1)
                    await self.refresh(guild, old["id"])
            words = await db.list_words(guild.id)
            if not words:
                await db.seed_words(guild.id, rules.load_words())
                words = await db.list_words(guild.id)
            picked = rules.pick_word(words, today, random.Random())
            if picked is None:
                return "The word list is empty."
            word, clue = picked
            round_id = await db.create_round(guild.id, today.isoformat(), word)
            if round_id is None:
                return "Today's round has already started."
            await db.mark_word_used(guild.id, word, today.isoformat())
            if clue:
                await db.update_round(round_id, clue=clue)
            rnd = await db.get_round(round_id)
            message = await channel.send(embed=round_embed(rnd), view=self.view, allowed_mentions=NO_PINGS)
            await db.update_round(round_id, channel_id=channel.id, message_id=message.id)
        return f"Round started in #{channel.name}."

    async def reveal_hints(self, guild: discord.Guild, rnd, now: Optional[datetime] = None) -> None:
        due = rules.hints_due(rules.iso_to_dt(rnd["started_at"]), now or utcnow())
        if due <= rnd["hints_revealed"]:
            return
        fields = {"hints_revealed": due}
        if due >= 2 and not rnd["clue"]:
            text = await gemini_text(rules.clue_prompt(rnd["word"]), temperature=0.9, json_reply=False,
                                     label="Decrypt clue")
            fields["clue"] = rules.safe_clue(text, rnd["word"]) or fallback_clue(rnd["word"])
        await self.bot.db.update_round(rnd["id"], **fields)
        await self.refresh(guild, rnd["id"])

    async def refresh(self, guild: discord.Guild, round_id: int) -> None:
        """Edit the round's embed to match the database. Closed and solved rounds lose the button."""
        rnd = await self.bot.db.get_round(round_id)
        if rnd is None or not rnd["message_id"]:
            return
        channel = guild.get_channel(rnd["channel_id"])
        if channel is None:
            return
        try:
            message = channel.get_partial_message(rnd["message_id"])
            done = bool(rnd["winner_id"] or rnd["closed"])
            await message.edit(embed=round_embed(rnd), view=None if done else self.view)
        except discord.HTTPException as exc:
            log.warning("Decrypt the Grid: couldn't edit round %s: %s", round_id, exc)

    def refresh_soon(self, guild: discord.Guild, round_id: int) -> None:
        if round_id in self.edit_tasks and not self.edit_tasks[round_id].done():
            return

        async def later():
            await asyncio.sleep(EDIT_DELAY)
            await self.refresh(guild, round_id)

        self.edit_tasks[round_id] = asyncio.create_task(later())

    # ---- guesses ------------------------------------------------------------------------------
    async def current_round(self, guild_id: int, message_id: int):
        for rnd in await self.bot.db.open_rounds():
            if rnd["server_id"] == guild_id and rnd["message_id"] == message_id:
                return rnd
        return None

    async def open_guess(self, interaction: discord.Interaction) -> None:
        rnd = await self.current_round(interaction.guild_id, interaction.message.id)
        if rnd is None:
            await interaction.response.send_message("This transmission has closed.", ephemeral=True)
            return
        wait = self.cooldown_left(interaction.guild_id, interaction.user.id)
        if wait:
            await interaction.response.send_message(
                f"Your transmitter is recharging. Try again <t:{int(clock.time() + wait) + 1}:R>.", ephemeral=True)
            return
        await interaction.response.send_modal(GuessModal(self, rnd["id"], len(rnd["word"])))

    def cooldown_left(self, guild_id: int, user_id: int) -> float:
        last = self.cooldowns.get((guild_id, user_id))
        if last is None:
            return 0
        return max(0.0, rules.GUESS_COOLDOWN - (clock.monotonic() - last))

    async def handle_guess(self, interaction: discord.Interaction, round_id: int, text: str) -> None:
        guild, user = interaction.guild, interaction.user
        if self.cooldown_left(guild.id, user.id):
            await interaction.response.send_message("Your transmitter is still recharging.", ephemeral=True)
            return
        self.cooldowns[(guild.id, user.id)] = clock.monotonic()
        db = self.bot.db
        rnd = await db.get_round(round_id)
        if rnd is None or rnd["winner_id"] or rnd["closed"]:
            await interaction.response.send_message("Too late: this transmission has closed.", ephemeral=True)
            return
        guess = rules.normalize(text)
        await db.count_guess(round_id)
        if guess != rnd["word"]:
            await interaction.response.send_message(
                f"❌ Decryption failed. `{guess or '?'}` isn't the key. {rules.letter_feedback(guess, rnd['word'])}",
                ephemeral=True)
            self.refresh_soon(guild, round_id)
            return
        result = await self.award(guild, user, rnd)
        if result is None:
            await interaction.response.send_message("So close: another program decrypted it first.", ephemeral=True)
            return
        shards, bonus, balance, (base, multiplier) = result
        extra = f" ({base} × your x{multiplier} rank multiplier"
        extra += f", plus a {bonus}-shard streak bonus)" if bonus else ")"
        await interaction.response.send_message(
            f"🔓 Decrypted! **{rnd['word']}** was the key. You earned **{shards}** Cipher Shards{extra}. "
            f"Balance: **{balance}**.", ephemeral=True)
        await self.refresh(guild, round_id)
        channel = guild.get_channel(rnd["channel_id"])
        if channel is not None:
            try:
                await channel.send(f"🔓 {user.mention} decrypted **{rnd['word']}** and earned **{shards}** Cipher Shards.",
                                   allowed_mentions=NO_PINGS)
            except discord.HTTPException:
                pass

    async def award(self, guild: discord.Guild, member, rnd) -> Optional[tuple[int, int, int]]:
        """Pay the winner. None if someone else won first. Returns (shards, streak bonus, balance, (base, multiplier))."""
        db = self.bot.db
        row = await db.get_member(guild.id, member.id)
        rank = row["current_rank"] if row else 1
        base = rules.shards_for(rank, rnd["hints_revealed"])
        day = rules.iso_to_dt(rnd["started_at"]).astimezone(grid.ZONE).date()
        week = grid.week_start(day)
        # The win is recorded first, so the streak count includes it.
        if not await db.claim_win(rnd["id"], member.id, base):
            return None
        wins = await db.wins_between(guild.id, member.id, week.isoformat(), rnd["day"])
        bonus = rules.streak_bonus(wins)
        total = base + bonus
        if bonus:
            await db.update_round(rnd["id"], shards_awarded=total)
        balance = await db.change_shards(guild.id, member.id, total, f"Decrypt the Grid {rnd['day']}")
        xp = grid.weights(await db.get_xp_weights(guild.id))["game_win"]
        await db.ensure_member(guild.id, member.id)
        await db.add_game_win(guild.id, member.id, xp, grid.local_day().isoformat(), rnd["channel_id"] or 0)
        try:
            await self.bot.engine.check_promotion(member)
        except Exception:
            log.exception("Decrypt the Grid: promotion check failed for %s", member.id)
        return total, bonus, balance, (rules.base_for(rnd["hints_revealed"]), rules.rank_multiplier(rank))


@app_commands.guild_only()
class Shards(commands.GroupCog, group_name="shards", group_description="Cipher Shards from Decrypt the Grid"):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="balance", description="How many Cipher Shards you (or someone) have")
    async def balance(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        who = member or interaction.user
        row = await self.bot.db.get_member(interaction.guild_id, who.id)
        n = row["cipher_shards"] if row else 0
        name = "You have" if who.id == interaction.user.id else f"{who.mention} has"
        await interaction.response.send_message(f"💠 {name} **{n}** Cipher Shard{'s' if n != 1 else ''}.",
                                                ephemeral=True, allowed_mentions=NO_PINGS)

    @app_commands.command(name="top", description="The programs holding the most Cipher Shards")
    async def top(self, interaction: discord.Interaction):
        rows = await self.bot.db.shard_leaders(interaction.guild_id, 10)
        if not rows:
            raise BotError("Nobody holds any Cipher Shards yet. Win a round of Decrypt the Grid!")
        medals = ["🥇", "🥈", "🥉"]
        lines = [f"{medals[i] if i < 3 else f'`{i + 1}.`'} <@{r['user_id']}>: **{r['cipher_shards']}**"
                 for i, r in enumerate(rows)]
        embed = discord.Embed(title="💠 Cipher Shard leaders", description="\n".join(lines), colour=COLOUR)
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=NO_PINGS)


async def setup(bot):
    await bot.add_cog(Decrypt(bot))
    await bot.add_cog(Shards(bot))
