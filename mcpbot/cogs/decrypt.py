"""Decrypt the Grid: the word game, posted at each of the day's round times (noon Pacific by default), and Cipher Shards.

The round is one embed in the game channel with the rules and a "Transmit guess" button. The button opens a
pop-up; every guess gets a reply only the guesser sees, and one member can guess once every 30 seconds. Hints are
their own embeds in the same channel, deleted when the round closes. The first right guess wins Cipher Shards and
Energy: the announcement channel (or the game channel) gets a winner embed with who won, how many guesses it took and
their total wins, never the word, and the winner gets a private note with their shards and balance. The round stays
open until the next round starts: anyone who decrypts it after the winner gets 1 Cipher Shard,
once, and the word stays hidden until the round closes. When the next round posts, the last round's post and its
winner embed are deleted, so the channel holds only the current round. With several round times a day, each round runs until the next time and its hints fit inside it; a check every minute starts a round once
its time comes. With the Round results post on, a round that ends posts the five fewest-guess
solvers, with the hints each had out, to the announcement channel. With a temporary channel category set,
each round gets its own #decrypt-the-grid channel, which is deleted when the round ends; the results and
Cipher Streak posts then go to the announcement channel (else the game channel).

The button's custom_id is fixed, so it keeps working after a restart. Rules live in ../decrypt.py.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time as clock
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import decrypt as rules
from .. import grid, rankbonus
from ..common import NO_PINGS, BotError, post_embed
from ..telemetry import gemini_text
from . import gamechannel

log = logging.getLogger("mcp")

BUTTON_ID = "mcp:decrypt:guess"
COLOUR = 0x00F0FF
SOLVED_COLOUR = 0x00FF88
CLOSED_COLOUR = 0x3A3F55
HINT_COLOUR = 0xFFB000
WIN_COLOUR = 0xFFD700
RESULTS_COLOUR = 0x00F0FF
WORD_CHECK_TIMEOUT = 8  # seconds: a member is waiting on the answer, so one short try and no retries
EDIT_DELAY = 3          # seconds: guesses close together share one embed edit


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def fallback_clue(word: str) -> str:
    vowels = sum(1 for ch in word if ch in "AEIOU")
    return f"It has {vowels} vowel{'s' if vowels != 1 else ''}."


def column(rnd, key: str):
    """A round column that rounds from before v23 (and made-up preview rounds) may not have."""
    try:
        return rnd[key]
    except (KeyError, IndexError):
        return None


def next_round(rnd) -> datetime:
    """When the round after this one is due: its ends_at, or noon the next day for rounds from before v23."""
    if column(rnd, "ends_at"):
        return rules.iso_to_dt(rnd["ends_at"])
    return rules.next_round_at(date.fromisoformat(rnd["day"]), grid.ZONE)


def offsets(rnd) -> list[int]:
    return rules.hint_offsets(column(rnd, "hint_minutes"))


def hints_text(started: datetime, revealed: int, hint_offsets: Optional[list[int]] = None) -> str:
    hint_offsets = hint_offsets if hint_offsets is not None else rules.hint_offsets(None)
    total = len(hint_offsets)
    if not total:
        return "No hints in a round this short."
    nxt = rules.next_hint_at(started, revealed, hint_offsets)
    if revealed == 0:
        return f"The first hint posts <t:{int(nxt.timestamp())}:R>."
    if nxt is None:
        return f"All {total} hints are posted below."
    return f"{revealed} of {total} posted below. The next one <t:{int(nxt.timestamp())}:R>."


def round_embed(rnd, now: Optional[datetime] = None, streak: Optional[str] = None,
                template: Optional[str] = None, later: int = 0, late_shards: int = rules.LATE_SHARDS,
                rank_bonus: Optional[tuple[int, int]] = None) -> discord.Embed:
    """The round's embed, for any state: open, solved but still open, closed solved or closed unsolved. `streak` is
    the Cipher Streak line, shown while nobody has solved it. `template` is the admin's text for the open post
    (posttext), None for the built-in. `later` is how many decrypted it after the winner."""
    word = rnd["word"]
    started = rules.iso_to_dt(rnd["started_at"])
    revealed = rnd["hints_revealed"]
    if rnd["winner_id"] and rnd["closed"]:
        solved = rules.iso_to_dt(rnd["solved_at"])
        after = f"\n{rules.later_line(later)}" if later else ""
        embed = discord.Embed(
            title="🔓 Decrypt the Grid: decrypted",
            description=(f"The key was **{word}**.\nCracked by <@{rnd['winner_id']}>"
                         f"{rules.guesses_phrase(rnd['winner_guesses'])} <t:{int(solved.timestamp())}:R>.{after}"),
            colour=SOLVED_COLOUR,
        )
    elif rnd["winner_id"]:
        # Solved but still open: the word stays hidden, and anyone else who decrypts it gets the small reward.
        solved = rules.iso_to_dt(rnd["solved_at"])
        after = f" {rules.later_line(later)}" if later else ""
        embed = discord.Embed(
            title="🔓 Decrypt the Grid: decrypted, still open",
            description=(f"Cracked by <@{rnd['winner_id']}>{rules.guesses_phrase(rnd['winner_guesses'])} "
                         f"<t:{int(solved.timestamp())}:R>.{after}\nThe key stays hidden. Decrypt it before the next "
                         f"transmission <t:{int(next_round(rnd).timestamp())}:R> and you get "
                         f"{rules.shards_text(late_shards)}."),
            colour=SOLVED_COLOUR,
        )
        embed.add_field(name="Key", value=f"```{rules.pattern(word, revealed)}```", inline=False)
        embed.add_field(name="Hints", value=hints_text(started, revealed, offsets(rnd)), inline=False)
    elif rnd["closed"]:
        embed = discord.Embed(
            title="🔒 Decrypt the Grid: transmission lost",
            description=f"Nobody cracked it. The key was **{word}**.",
            colour=CLOSED_COLOUR,
        )
    else:
        hints = hints_text(started, revealed, offsets(rnd))
        embed = post_embed("decrypt", template, {
            "key": rules.pattern(word, revealed), "letters": len(word), "reward": rules.base_for(revealed),
            "rank_bonus": rankbonus.phrase("decrypt", rank_bonus),
            "max_multiplier": rank_bonus[1] if rank_bonus else 1,
            "late_reward": f"{late_shards} Cipher Shard{'s' if late_shards != 1 else ''}", "cooldown": rules.GUESS_COOLDOWN,
            "hint_times": rules.hints_phrase(offsets(rnd)) or "no time (this round has none)",
            "hint_hours": rules.hint_hours_value(offsets(rnd)),
            "hints": hints, "next_round": f"<t:{int(next_round(rnd).timestamp())}:R>", "streak": streak or "",
        }, COLOUR)
    embed.set_footer(text=f"{rnd['guesses']} guess{'es' if rnd['guesses'] != 1 else ''} transmitted")
    embed.timestamp = started
    return embed


def hint_embed(rnd, n: int, jump_url: Optional[str] = None, late_shards: int = rules.LATE_SHARDS,
               rank_bonus: Optional[tuple[int, int]] = None) -> discord.Embed:
    """Hint n (1-based) as its own post, with the reward from then on. (The next hint's time is on the round's
    post only: here it would go stale once that hint posts.)"""
    base = rules.base_for(n)
    now_or_still = "still" if base == rules.base_for(n - 1) else "now"
    reward = (f"Already decrypted: anyone who decrypts it now gets {rules.shards_text(late_shards)}."
              if rnd["winner_id"] else
              f"The reward is {now_or_still} **{base}** Cipher Shards{' × your rank multiplier' if rank_bonus else ''}.")
    lines = [rules.hint_body(n, rnd["word"], rnd["clue"], rnd["id"]), "", reward]
    if jump_url:
        lines.append(f"[Back to the transmission]({jump_url}) to guess.")
    return discord.Embed(title=f"📡 {rules.hint_title(n, len(offsets(rnd)))}", description="\n".join(lines), colour=HINT_COLOUR)


def winner_embed(member_mention: str, total_wins: int, guesses: Optional[int] = None,
                 jump_url: Optional[str] = None, late_shards: int = rules.LATE_SHARDS) -> discord.Embed:
    """The public winner post: who won, how many guesses it took them, and how many times they've won. Never the
    word: the round stays open for everyone else."""
    lines = [f"{member_mention} decrypted today's key{rules.guesses_phrase(guesses)}!", rules.wins_line(total_wins),
             f"The round stays open: decrypt it too and get {rules.shards_text(late_shards)}."]
    if jump_url:
        lines.append(f"[Go to the transmission]({jump_url})")
    return discord.Embed(title="🏆 Grid decrypted", description="\n".join(lines), colour=WIN_COLOUR)


def results_embed(values: dict, template: Optional[str] = None) -> discord.Embed:
    """The round's results post, from its editable text (posttext "decrypt_results")."""
    return post_embed("decrypt_results", template, values, RESULTS_COLOUR)


def locked_view(label: str) -> discord.ui.View:
    """The round's button, greyed out (a disabled button needs no handler)."""
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=label, emoji="🔒", style=discord.ButtonStyle.secondary,
                                    disabled=True, custom_id=BUTTON_ID))
    return view


def hint_ids(rnd) -> list[int]:
    return [int(x) for x in (rnd["hint_message_ids"] or "").split()]


def streak_embed(reward: int, paid: int, rank_bonus: Optional[tuple[int, int]] = None) -> discord.Embed:
    """The public post when a whole week of rounds was solved."""
    return discord.Embed(
        title="🔥 Cipher Streak complete!",
        description=(f"Every Decrypt the Grid round from Monday to Sunday was solved. "
                     f"**{paid}** program{'s' if paid != 1 else ''} at Rank 2 and up got **{reward}** Cipher Shards each"
                     f"{', times their rank multiplier' if rank_bonus else ''}."),
        colour=WIN_COLOUR)


@dataclass
class SimpleMention:
    """Enough of a member for announce_winner: their mention."""
    id: int

    @property
    def mention(self) -> str:
        return f"<@{self.id}>"


@dataclass
class Win:
    shards: int
    bonus: int
    balance: int
    base: int
    multiplier: Optional[int]          # None when Decrypt doesn't have the rank bonus
    energy: int
    total_wins: int
    guesses: int = 0
    pct: int = 100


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
        self.builtin_words = {word for word, _ in rules.load_words()}
        self.cooldowns: dict[tuple[int, int], float] = {}
        self.edit_tasks: dict[int, asyncio.Task] = {}
        self.locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        self.bot.add_view(self.view)
        self.schedule.start()
        self.hints.start()

    async def cog_unload(self) -> None:
        self.schedule.cancel()
        self.hints.cancel()
        self.view.stop()

    def lock(self, guild_id: int) -> asyncio.Lock:
        return self.locks.setdefault(guild_id, asyncio.Lock())

    # ---- the rounds -----------------------------------------------------------------------
    @tasks.loop(minutes=1)
    async def schedule(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await gamechannel.sweep(guild, self.bot.db, "word_rounds", "Decrypt the Grid")
                await self.start_due_round(guild)
            except Exception:
                log.exception("Decrypt the Grid: couldn't start a round in %s", guild.id)

    async def start_due_round(self, guild: discord.Guild, now: Optional[datetime] = None) -> Optional[str]:
        """Start the round whose time has come, if it hasn't started. A time missed by more than half an hour (the
        bot was down) is skipped: the round before keeps running until the next time. A round started by hand
        before a time is replaced when that time comes."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if not settings["game_enabled"]:
            return None
        now = (now or utcnow()).astimezone(grid.ZONE)
        due = rules.slot_due(settings["decrypt_times"], now)
        if due is None:
            return None
        day, slot, start = due
        if now - start > rules.SLOT_GRACE:
            return None
        last = await db.latest_round(guild.id)
        if last is not None and rules.iso_to_dt(last["started_at"]) >= start:
            return None
        if await db.round_at(guild.id, day.isoformat(), slot) is not None:
            return None
        return await self.start_round(guild, today=day, slot=slot, now=now)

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

    @schedule.before_loop
    @hints.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def start_round(self, guild: discord.Guild, today=None, force: bool = False, slot: Optional[str] = None,
                          now: Optional[datetime] = None) -> str:
        """Close the running round and post a new one. Returns what happened, for the admin command. `slot` is the
        round time it's for ("HH:MM" Pacific); with `force` (started by hand) and no slot, it's the time now, and the
        round runs until the next round time."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if not settings["game_enabled"] and not force:
            return "Decrypt the Grid is off."
        usual = guild.get_channel(settings["game_channel_id"]) if settings["game_channel_id"] else None
        if usual is None and gamechannel.category_of(guild, settings, "decrypt") is None:
            return "Decrypt the Grid has no channel. Set one with `/mcp game channel`."
        now = (now or utcnow()).astimezone(grid.ZONE)
        today = today or now.date()
        times = settings["decrypt_times"]
        if slot is None:
            slots = rules.active_slots(times)
            slot = now.strftime("%H:%M") if force or not slots else slots[0]
        start = now if force else rules.slot_start(today, slot, grid.ZONE)   # hints fit the round's planned length
        ends, minutes = rules.plan_round(times, settings["decrypt_hint_mode"], start)
        hint_minutes = " ".join(map(str, minutes))
        async with self.lock(guild.id):
            if await db.round_at(guild.id, today.isoformat(), slot) is not None:
                return "That round has already started."
            pct = 100 if not await db.rounds_on_day(guild.id, today.isoformat()) else settings["decrypt_extra_pct"]
            for old in await db.open_rounds():
                if old["server_id"] == guild.id:
                    await db.update_round(old["id"], closed=1)
                    await self.post_results(guild, old["id"], settings)
                    if old["temp_channel"]:
                        # Its own channel goes, and every post in it (round, hints, a winner post made there).
                        if await gamechannel.remove(guild, old["channel_id"], "Decrypt the Grid"):
                            gone = {"message_id": None, "hint_message_ids": None}
                            if old["winner_message_id"] and (old["winner_channel_id"] or old["channel_id"]) \
                                    == old["channel_id"]:
                                gone["winner_message_id"] = None
                            await db.update_round(old["id"], **gone)
                        continue
                    await self.refresh(guild, old["id"])        # reveals the word if the post can't be deleted
                    await self.clear_hints(guild, old["id"])
            await self.clear_old_posts(guild)
            words = await db.list_words(guild.id)
            if not words:
                await db.seed_words(guild.id, rules.load_words())
                words = await db.list_words(guild.id)
            picked, source = None, "list"
            if settings["decrypt_ai"]:
                picked = await self.gemini_word(guild.id, today)
                source = "gemini" if picked else "list"
            if picked is None:
                picked = rules.pick_word(words, today, random.Random())
            if picked is None:
                return "The word list is empty."
            listed, clue = picked
            word = rules.uk_spelling(listed)
            channel, temp = await gamechannel.open_channel(guild, settings, "decrypt", "decrypt-the-grid",
                                                           fallback=usual)
            if channel is None:
                return "Decrypt the Grid couldn't make its channel and has no game channel to post in."
            round_id = await db.create_round(guild.id, today.isoformat(), word, source, slot=slot, ends_at=iso(ends),
                                             hint_minutes=hint_minutes, reward_pct=pct,
                                             started_at=iso(now))
            if round_id is None:
                if temp:
                    await gamechannel.remove(guild, channel.id, "Decrypt the Grid")
                return "That round has already started."
            await db.update_round(round_id, channel_id=channel.id, temp_channel=int(temp))
            for used in {listed, word}:           # a list from before UK spelling may hold either, or both
                await db.mark_word_used(guild.id, used, today.isoformat())
            if clue:
                await db.update_round(round_id, clue=clue)
            rnd = await db.get_round(round_id)
            message = await channel.send(embed=round_embed(rnd, streak=await self.streak_text(guild.id, rnd),
                                                           template=settings["post_decrypt"],
                                                           late_shards=settings["decrypt_late_shards"],
                                                           rank_bonus=rankbonus.span(settings, "decrypt")),
                                         view=self.view, allowed_mentions=NO_PINGS)
            await db.update_round(round_id, message_id=message.id)
        where = f"its own channel #{channel.name}" if temp else f"#{channel.name}"
        return f"Round started in {where}" + (" with Gemini's word." if source == "gemini" else
                                                       " with a word from the list.")

    async def reopen_round(self, guild: discord.Guild, today=None) -> str:
        """Open the current (latest) round again and repost it, for a round that was locked when it was solved before rounds
        stayed open all day. The old round post and the old "Grid decrypted" post (both showed
        the word) are deleted; a fresh round post goes up with the guess button, the hints due so far post again,
        and the winner is announced again without the word. Safe to run on an open round: it just reposts it."""
        db = self.bot.db
        async with self.lock(guild.id):
            rnd = await db.round_for_day(guild.id, today.isoformat()) if today else await db.latest_round(guild.id)
            if rnd is None:
                return "There's no round yet. Start one with `/mcp game start`."
            settings = await db.get_settings(guild.id)
            channel = guild.get_channel(rnd["channel_id"] or settings["game_channel_id"] or 0)
            temp = bool(rnd["temp_channel"]) and channel is not None
            if channel is None or (rnd["temp_channel"] and channel.id != rnd["channel_id"]):
                # Its temporary channel is gone: a fresh one (or the game channel when that's off).
                channel, temp = await gamechannel.open_channel(guild, settings, "decrypt", "decrypt-the-grid",
                                                               fallback=guild.get_channel(settings["game_channel_id"] or 0))
            if channel is None:
                return "Decrypt the Grid has no channel. Set one with `/mcp game channel`."
            await self.clear_hints(guild, rnd["id"])
            for column, where in (("message_id", rnd["channel_id"]),
                                  ("winner_message_id", rnd["winner_channel_id"] or rnd["channel_id"])):
                old = guild.get_channel(where) if rnd[column] and where else None
                if old is None:
                    continue
                try:
                    await old.get_partial_message(rnd[column]).delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException as exc:
                    log.warning("Decrypt the Grid: couldn't delete round %s's post %s: %s", rnd["id"], rnd[column], exc)
            await db.update_round(rnd["id"], closed=0, hints_revealed=0, hint_message_ids=None, message_id=None,
                                  winner_message_id=None, winner_channel_id=None)
            rnd = await db.get_round(rnd["id"])
            later = await db.late_solves(rnd["id"]) if rnd["winner_id"] else 0
            message = await channel.send(embed=round_embed(rnd, streak=await self.streak_text(guild.id, rnd),
                                                           template=settings["post_decrypt"], later=later,
                                                           late_shards=settings["decrypt_late_shards"],
                                                           rank_bonus=rankbonus.span(settings, "decrypt")),
                                         view=self.view, allowed_mentions=NO_PINGS)
            await db.update_round(rnd["id"], channel_id=channel.id, message_id=message.id, temp_channel=int(temp))
            rnd = await db.get_round(rnd["id"])
        await self.reveal_hints(guild, rnd)                  # the hints due so far, as fresh posts
        if rnd["winner_id"]:
            row = await db.get_member(guild.id, rnd["winner_id"])
            win = Win(rnd["shards_awarded"] or 0, 0, 0, 0, 1, 0, row["game_wins"] if row else 1,
                      rnd["winner_guesses"] or 0)
            await self.announce_winner(guild, SimpleMention(rnd["winner_id"]), await db.get_round(rnd["id"]), win)
            return f"The current round is open again in #{channel.name}, with the winner announced again (no word)."
        return f"The current round is reposted in #{channel.name}."

    async def results_values(self, rnd) -> dict[str, str]:
        """The results post's values for a round: who decrypted it, their guesses and the hints they had out."""
        db = self.bot.db
        started = rules.iso_to_dt(rnd["started_at"])
        bought: dict[int, list[tuple[int, datetime]]] = {}
        for row in await db.round_hint_buys(rnd["id"]):
            bought.setdefault(row["user_id"], []).append((row["hint"], rules.iso_to_dt(row["created_at"])))
        solvers = []
        for solver in await db.round_solvers(rnd["id"]):
            solved = rules.iso_to_dt(solver["solved_at"])
            solver["hints"] = rules.hints_out(started, solved, offsets(rnd), bought.get(solver["user_id"], ()))
            solvers.append(solver)
        return rules.results_values(solvers, rnd["word"], started, await db.round_guessers(rnd["id"]))

    async def post_results(self, guild: discord.Guild, round_id: int, settings) -> None:
        """When a round ends, post its results to the announcement channel (else the game channel) if that's on:
        the five fewest-guess solvers with their hints, and the first solver if they're not
        among them. No pings. The post stays up."""
        if not settings["decrypt_results"]:
            return
        rnd = await self.bot.db.get_round(round_id)
        if rnd is None:
            return
        channel = self.lasting_channel(guild, settings, rnd)
        if channel is None:
            return
        try:
            embed = results_embed(await self.results_values(rnd), settings["post_decrypt_results"])
            await channel.send(embed=embed, allowed_mentions=NO_PINGS)
        except discord.HTTPException as exc:
            log.warning("Decrypt the Grid: couldn't post the results for round %s: %s", round_id, exc)
        except Exception:
            log.exception("Decrypt the Grid: results post failed for round %s", round_id)

    @staticmethod
    def lasting_channel(guild: discord.Guild, settings, rnd):
        """Where a post that outlives the round goes: the announcement channel, else the round's channel, or the
        game channel for a round in a temporary channel (that channel is deleted when the round ends)."""
        channel = None
        if settings["decrypt_announce_channel_id"]:
            channel = guild.get_channel(settings["decrypt_announce_channel_id"])
        if channel is None:
            cid = settings["game_channel_id"] if rnd["temp_channel"] else (rnd["channel_id"] or settings["game_channel_id"])
            channel = guild.get_channel(cid) if cid else None
        return channel

    async def gemini_word(self, guild_id: int, today: date) -> Optional[tuple[str, str]]:
        """Gemini's word and clue for today, or None (no key, an error, or two unusable answers) so the list is used.
        Gemini gets only the words used in the last 90 days, to skip them."""
        since = (today - timedelta(days=rules.REUSE_DAYS)).isoformat()
        avoid = await self.bot.db.words_since(guild_id, since)
        for _ in range(2):
            text = await gemini_text(rules.word_prompt(avoid), server_id=guild_id, temperature=1.0, label="Decrypt word")
            if text is None:
                break                                   # no key or Gemini is down: don't wait on a second try
            picked = rules.parse_word_reply(text, avoid)
            if picked:
                return picked
        log.warning("Decrypt the Grid: no usable word from Gemini, using the word list")
        return None

    async def ensure_clue(self, rnd) -> None:
        """Give the round a clue if it has none (Gemini, else the built-in one). A clue bought early in the
        Rewards shop is the same one the public hint shows later."""
        if rnd["clue"]:
            return
        text = await gemini_text(rules.clue_prompt(rnd["word"]), server_id=rnd["server_id"], temperature=0.9,
                                 json_reply=False, label="Decrypt clue")
        await self.bot.db.update_round(rnd["id"], clue=rules.safe_clue(text, rnd["word"]) or fallback_clue(rnd["word"]))

    async def open_round_for(self, guild_id: int):
        """Today's round in this server, if it's still open (solved or not)."""
        for rnd in await self.bot.db.open_rounds():
            if rnd["server_id"] == guild_id:
                return rnd
        return None

    async def buy_hint(self, guild: discord.Guild, member, cost: int) -> str:
        """Sell this member the next hint they haven't seen, privately. Raises BotError when there isn't one."""
        db = self.bot.db
        rnd = await self.open_round_for(guild.id)
        if rnd is None:
            raise BotError("There's no Decrypt the Grid round running right now.")
        if await db.has_solved(rnd["id"], member.id):
            raise BotError("You've already decrypted today's key.")
        seen = max(rnd["hints_revealed"], await db.hints_bought(rnd["id"], member.id))
        total = len(offsets(rnd))
        if seen >= total:
            raise BotError("You've already seen every hint for today's round.")
        n = seen + 1
        if await db.change_shards(guild.id, member.id, -cost, f"Decrypt hint {n} round {rnd['id']}") < 0:
            row = await db.get_member(guild.id, member.id)
            have = row["cipher_shards"] if row else 0
            raise BotError(f"A hint costs **{cost}** Cipher Shards and you have **{have}**.")
        if not await db.buy_hint(guild.id, rnd["id"], member.id, n, cost):
            await db.change_shards(guild.id, member.id, cost, "Decrypt hint refund")
            raise BotError("You already have that hint.")
        if n == 2:
            await self.ensure_clue(rnd)
            rnd = await db.get_round(rnd["id"])
        late = (await db.get_settings(guild.id))["decrypt_late_shards"]
        note = ("Only you can see this. It's already been decrypted, so solving it now gets "
                f"{rules.shards_text(late)}." if rnd["winner_id"] else
                "Only you can see this. You paid for it, so your reward if you win doesn't drop.")
        return f"📡 **{rules.hint_title(n, total)}**\n{rules.hint_body(n, rnd['word'], rnd['clue'], rnd['id'])}\n\n{note}"

    async def reveal_hints(self, guild: discord.Guild, rnd, now: Optional[datetime] = None) -> None:
        """Post every hint that has come due since the last check, each as its own embed."""
        due = rules.hints_due(rules.iso_to_dt(rnd["started_at"]), now or utcnow(), offsets(rnd))
        if due <= rnd["hints_revealed"]:
            return
        db = self.bot.db
        if due >= 2:
            await self.ensure_clue(rnd)
        await db.update_round(rnd["id"], hints_revealed=due)
        rnd = await db.get_round(rnd["id"])
        channel = guild.get_channel(rnd["channel_id"]) if rnd["channel_id"] else None
        if channel is not None:
            jump = (f"https://discord.com/channels/{guild.id}/{channel.id}/{rnd['message_id']}"
                    if rnd["message_id"] else None)
            ids = hint_ids(rnd)
            settings = await db.get_settings(guild.id)
            late, ranked = settings["decrypt_late_shards"], rankbonus.span(settings, "decrypt")
            for n in range(len(ids) + 1, due + 1):          # hints not posted yet (several if the bot was down)
                try:
                    message = await channel.send(embed=hint_embed(rnd, n, jump, late, ranked), allowed_mentions=NO_PINGS)
                    ids.append(message.id)
                except discord.HTTPException as exc:
                    log.warning("Decrypt the Grid: couldn't post hint %s for round %s: %s", n, rnd["id"], exc)
                    break
            await db.update_round(rnd["id"], hint_message_ids=" ".join(map(str, ids)) or None)
        await self.refresh(guild, rnd["id"])

    async def clear_hints(self, guild: discord.Guild, round_id: int) -> None:
        """Delete the round's hint posts (the bot can always delete its own messages)."""
        rnd = await self.bot.db.get_round(round_id)
        if rnd is None or not rnd["hint_message_ids"]:
            return
        channel = guild.get_channel(rnd["channel_id"]) if rnd["channel_id"] else None
        if channel is not None:
            for message_id in hint_ids(rnd):
                try:
                    await channel.get_partial_message(message_id).delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException as exc:
                    log.warning("Decrypt the Grid: couldn't delete hint %s: %s", message_id, exc)
        await self.bot.db.update_round(round_id, hint_message_ids=None)

    async def clear_old_posts(self, guild: discord.Guild) -> None:
        """Delete earlier rounds' posts and their "Grid decrypted" posts. An id is forgotten once its post is gone
        (or was deleted by hand); one that fails for another reason is kept and tried again next round."""
        db = self.bot.db
        for rnd in await db.rounds_with_posts(guild.id):
            gone = {}
            for column in ("message_id", "winner_message_id"):
                if not rnd[column]:
                    continue
                where = rnd["winner_channel_id"] if column == "winner_message_id" and rnd["winner_channel_id"] \
                    else rnd["channel_id"]
                channel = guild.get_channel(where) if where else None
                if channel is None:
                    continue
                try:
                    await channel.get_partial_message(rnd[column]).delete()
                    gone[column] = None
                except discord.NotFound:
                    gone[column] = None
                except discord.HTTPException as exc:
                    log.warning("Decrypt the Grid: couldn't delete round %s's post %s: %s", rnd["id"], rnd[column], exc)
            if gone:
                await db.update_round(rnd["id"], **gone)

    async def refresh(self, guild: discord.Guild, round_id: int) -> None:
        """Edit the round's embed to match the database. Solved and closed rounds get a greyed-out button."""
        rnd = await self.bot.db.get_round(round_id)
        if rnd is None or not rnd["message_id"]:
            return
        channel = guild.get_channel(rnd["channel_id"])
        if channel is None:
            return
        if rnd["closed"]:
            view = locked_view("Decrypted · back at the next round" if rnd["winner_id"] else "Transmission closed")
        else:
            view = self.view                                     # stays open after a win, for later solvers
        try:
            message = channel.get_partial_message(rnd["message_id"])
            template = (await self.bot.db.get_settings(guild.id))["post_decrypt"]
            settings = await self.bot.db.get_settings(guild.id)
            later = await self.bot.db.late_solves(round_id) if rnd["winner_id"] else 0
            await message.edit(embed=round_embed(rnd, streak=await self.streak_text(guild.id, rnd), template=template,
                                                 later=later, late_shards=settings["decrypt_late_shards"],
                                                 rank_bonus=rankbonus.span(settings, "decrypt")), view=view)
        except discord.HTTPException as exc:
            log.warning("Decrypt the Grid: couldn't edit round %s: %s", round_id, exc)

    async def streak_text(self, guild_id: int, rnd) -> Optional[str]:
        """The Cipher Streak line for an open round, or None when the streak reward is off."""
        settings = await self.bot.db.get_settings(guild_id)
        if not settings["streak_enabled"] or not settings["streak_reward"] or rnd["winner_id"] or rnd["closed"]:
            return None
        day = date.fromisoformat(rnd["day"])
        monday = grid.week_start(day)
        solved = await self.bot.db.solved_days(guild_id, monday.isoformat(), (monday + timedelta(days=6)).isoformat(),
                                               settings["streak_needs"])
        return rules.streak_line(solved, monday, day, settings["streak_reward"],
                                 rankbonus.phrase("streak", rankbonus.span(settings, "streak")))

    async def check_streak(self, guild: discord.Guild, rnd) -> int:
        """After a win: if every round from Monday to Sunday of that week is solved, pay everyone Rank 2 and up,
        once. Returns how many members were paid."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        reward = settings["streak_reward"]
        if not settings["streak_enabled"] or not reward:
            return 0
        if settings["streak_needs"] == "all" and rules.later_slot_on_day(settings["decrypt_times"], rnd["slot"]):
            return 0                     # every round of the day counts: wait for the day's last round
        monday = grid.week_start(date.fromisoformat(rnd["day"]))
        solved = await db.solved_days(guild.id, monday.isoformat(), (monday + timedelta(days=6)).isoformat(),
                                      settings["streak_needs"])
        if not rules.streak_complete(solved, monday) or not await db.claim_streak(guild.id, monday.isoformat(), reward):
            return 0
        paid = 0
        for uid in await db.members_at_least(guild.id, 2):
            member = guild.get_member(uid)
            if member is None or getattr(member, "bot", False):
                continue
            amount = reward * await rankbonus.for_member(db, settings, "streak", guild.id, uid)
            await db.change_shards(guild.id, uid, amount, f"Cipher Streak week of {monday.isoformat()}")
            paid += 1
        await db.set_streak_paid(guild.id, monday.isoformat(), paid)
        if rnd["temp_channel"]:
            channel = self.lasting_channel(guild, settings, rnd)     # the round's channel won't last
        else:
            channel = guild.get_channel(rnd["channel_id"]) if rnd["channel_id"] else None
        if channel is not None:
            try:
                await channel.send(embed=streak_embed(reward, paid, rankbonus.span(settings, "streak")), allowed_mentions=NO_PINGS)
            except discord.HTTPException:
                pass
        return paid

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
        if await self.bot.db.has_solved(rnd["id"], interaction.user.id):
            await interaction.response.send_message("✅ You've already decrypted today's key. "
                                                    "Come back for the next transmission.", ephemeral=True)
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
        if rnd is None or rnd["closed"]:
            await interaction.response.send_message("Too late: this transmission has closed.", ephemeral=True)
            return
        if await db.has_solved(round_id, user.id):
            await interaction.response.send_message("✅ You've already decrypted today's key.", ephemeral=True)
            return
        guess = rules.normalize(text)
        reply = interaction.response.send_message
        # A guess of the wrong length only hears the length, so it gives nothing away and isn't worth a Gemini call.
        if guess != rnd["word"] and len(guess) == len(rnd["word"]) \
                and (await db.get_settings(guild.id))["decrypt_word_check"]:
            real = await self.known_word(guild.id, guess)
            if real is None:
                await interaction.response.defer(ephemeral=True, thinking=True)     # Discord only waits 3 seconds
                reply = interaction.followup.send
                real = await self.ask_word(guild.id, guess)
                rnd = await db.get_round(round_id)
                if rnd is None or rnd["closed"]:
                    await reply("Too late: this transmission has closed.", ephemeral=True)
                    return
            if not real:
                await reply(f"⚠️ `{guess}` isn't a word I know, so it wasn't counted as a guess. Try a real word "
                            f"<t:{int(clock.time() + self.cooldown_left(guild.id, user.id)) + 1}:R>.", ephemeral=True)
                return
        mine = await db.count_guess(round_id, user.id, guess or "?", guess == rnd["word"])
        if guess != rnd["word"]:
            await reply(
                f"❌ Decryption failed. `{guess or '?'}` isn't the key. {rules.letter_feedback(guess, rnd['word'])}",
                ephemeral=True)
            self.refresh_soon(guild, round_id)
            return
        win = None if rnd["winner_id"] else await self.award(guild, user, rnd, guesses=mine)
        if win is None:
            await self.late_solve(interaction, round_id, mine)
            return
        how = f"{win.base} × your x{win.multiplier} rank multiplier" if win.multiplier else f"a base of {win.base}"
        if win.pct != 100:
            how += f", {win.pct}% for a later round of the day"
        if win.bonus:
            how += f", plus a {win.bonus}-Cipher Shard streak bonus for your third win this week"
        await interaction.response.send_message(
            f"🔓 Decrypted! **{rnd['word']}** was the key, cracked{rules.guesses_phrase(mine)}.\n"
            f"You won **{win.shards}** Cipher Shards ({how}) and {win.energy} Energy.\n"
            f"You now have **{win.balance}** Cipher Shards.", ephemeral=True)
        await self.refresh(guild, round_id)
        await self.announce_winner(guild, user, await db.get_round(round_id), win)
        try:
            await self.check_streak(guild, rnd)
        except Exception:
            log.exception("Decrypt the Grid: Cipher Streak check failed for round %s", round_id)

    async def known_word(self, guild_id: int, guess: str) -> Optional[bool]:
        """Whether a guess is a real word, from what's known without asking Gemini. None when it has to be asked. The
        server's word list comes before the saved answers, so an admin can add a word Gemini got wrong."""
        if rules.repeated_letter(guess):
            return False
        if guess in self.builtin_words or await self.bot.db.in_word_list(guild_id, guess):
            return True
        return await self.bot.db.word_check(guess)

    async def ask_word(self, guild_id: int, guess: str) -> bool:
        """Gemini's answer on a guess, saved so each word is asked once. No clear answer (no key, an error, too slow)
        lets the guess through and isn't saved: Gemini being down mustn't stop the game."""
        text = await gemini_text(rules.guess_prompt(guess), server_id=guild_id, temperature=0,
                                 label="Decrypt guess", retry_delays=(), timeout=WORD_CHECK_TIMEOUT)
        real = rules.parse_guess_reply(text)
        if real is None:
            return True
        await self.bot.db.save_word_check(guess, real)
        return real

    async def announce_winner(self, guild: discord.Guild, user, rnd, win: Win) -> None:
        """The public "Grid decrypted" post, in the announcement channel if one is set, else the game channel. It
        names the winner, their guesses and wins, never the word."""
        settings = await self.bot.db.get_settings(guild.id)
        channel = None
        if settings["decrypt_announce_channel_id"]:
            channel = guild.get_channel(settings["decrypt_announce_channel_id"])
        if channel is None and rnd["channel_id"]:
            channel = guild.get_channel(rnd["channel_id"])
        if channel is None:
            return
        jump = (f"https://discord.com/channels/{guild.id}/{rnd['channel_id']}/{rnd['message_id']}"
                if rnd["message_id"] and channel.id != rnd["channel_id"] else None)
        try:
            posted = await channel.send(embed=winner_embed(user.mention, win.total_wins, win.guesses, jump,
                                                           settings["decrypt_late_shards"]),
                                        allowed_mentions=NO_PINGS)
            await self.bot.db.update_round(rnd["id"], winner_message_id=posted.id, winner_channel_id=channel.id)
        except discord.HTTPException as exc:
            log.warning("Decrypt the Grid: couldn't post the winner for round %s: %s", rnd["id"], exc)

    async def late_solve(self, interaction: discord.Interaction, round_id: int, guesses: int) -> None:
        """A right guess after someone else won: the late reward, once. Settings: Cipher Shards
        with no rank multiplier (default 1), a share of a win's Energy (default half) and a game win (default on).
        Never the weekly streak bonus."""
        guild, user, db = interaction.guild, interaction.user, self.bot.db
        settings = await db.get_settings(guild.id)
        shards = settings["decrypt_late_shards"]
        if not await db.claim_late_solve(round_id, user.id, shards, guesses):
            await interaction.response.send_message("✅ You've already decrypted today's key.", ephemeral=True)
            return
        rnd = await db.get_round(round_id)
        balance = await db.change_shards(guild.id, user.id, shards, f"Decrypt the Grid {rnd['day']} (after the winner)")
        energy = rules.late_energy(rules.scaled(grid.weights(await db.get_xp_weights(guild.id))["game_win"],
                                                rnd["reward_pct"]), settings["decrypt_late_energy_pct"])
        await db.ensure_member(guild.id, user.id)
        today, channel_id = grid.local_day().isoformat(), rnd["channel_id"] or 0
        if settings["decrypt_late_win"]:
            await db.add_game_win(guild.id, user.id, energy, today, channel_id)
        elif energy:
            await db.add_activity(guild.id, user.id, channel_id, today, xp=energy, energy=energy)
        if energy or settings["decrypt_late_win"]:
            try:
                await self.bot.engine.check_promotion(user)
            except Exception:
                log.exception("Decrypt the Grid: promotion check failed for %s", user.id)
        extras = []
        if energy:
            extras.append(f"{energy} Energy")
        if settings["decrypt_late_win"]:
            extras.append("a win")
        parts = [rules.shards_text(shards)] + extras
        got = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
        await interaction.response.send_message(
            f"🔓 Decrypted! **{rnd['word']}** was the key, cracked{rules.guesses_phrase(guesses)}.\n"
            f"<@{rnd['winner_id']}> got there first, so you get {got}. "
            f"You now have **{balance}** Cipher Shards.\nKeep the key to yourself until the next transmission.",
            ephemeral=True, allowed_mentions=NO_PINGS)
        self.refresh_soon(guild, round_id)

    async def award(self, guild: discord.Guild, member, rnd, guesses: Optional[int] = None) -> Optional[Win]:
        """Pay the winner. None if someone else won first. `guesses` is how many guesses they made this round."""
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        ranked = rankbonus.span(settings, "decrypt")
        times = await rankbonus.for_member(db, settings, "decrypt", guild.id, member.id)
        base = rules.base_for(rnd["hints_revealed"]) * times     # bought hints don't lower it: they were paid for
        day = rules.iso_to_dt(rnd["started_at"]).astimezone(grid.ZONE).date()
        week = grid.week_start(day)
        # The win is recorded first, so the streak count includes it.
        if not await db.claim_win(rnd["id"], member.id, base, guesses):
            return None
        wins = await db.wins_between(guild.id, member.id, week.isoformat(), rnd["day"])
        bonus = rules.streak_bonus(wins)
        pct = rnd["reward_pct"]
        total = rules.scaled(base, pct) + bonus          # a later round of the day pays its share; the bonus stays whole
        if total != base:
            await db.update_round(rnd["id"], shards_awarded=total)
        balance = await db.change_shards(guild.id, member.id, total, f"Decrypt the Grid {rnd['day']}")
        energy = rules.scaled(grid.weights(await db.get_xp_weights(guild.id))["game_win"], pct)
        await db.ensure_member(guild.id, member.id)
        await db.add_game_win(guild.id, member.id, energy, grid.local_day().isoformat(), rnd["channel_id"] or 0)
        total_wins = (await db.get_member(guild.id, member.id))["game_wins"]
        try:
            await self.bot.engine.check_promotion(member)
        except Exception:
            log.exception("Decrypt the Grid: promotion check failed for %s", member.id)
        return Win(total, bonus, balance, rules.base_for(rnd["hints_revealed"]), times if ranked else None,
                   energy, total_wins, guesses or 0, pct)


@app_commands.guild_only()
class Ciphers(commands.Cog):
    """/ciphers: a member's own Cipher Shard balance."""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="ciphers", description="How many Cipher Shards you have")
    @app_commands.guild_only()
    async def ciphers(self, interaction: discord.Interaction):
        row = await self.bot.db.get_member(interaction.guild_id, interaction.user.id)
        n = row["cipher_shards"] if row else 0
        await interaction.response.send_message(f"💠 You have **{n}** Cipher Shard{'s' if n != 1 else ''}.",
                                                ephemeral=True)


async def setup(bot):
    await bot.add_cog(Decrypt(bot))
    await bot.add_cog(Ciphers(bot))
