"""Disc Check: the movie barcode game.

On each weekday + time the admin page lists, MCP opens a temporary #disc-check channel (or uses the game's channel)
and posts one film's barcode from the library folder. Members press **Scan disc** and type titles as often as they
like, once every 15 seconds; every reply is private and nothing public says who is right. Hints post over the round,
and each guess made after a hint counts as more than one (2, 3, 4 and 8 by default).
When it closes, MCP ranks everyone who got it by lowest score, pays Cipher Shards (times the rank multiplier) and
Energy, posts the film and the winners in the announcement channel, and deletes the temporary channel.
Rules live in ../diskcheck.py.
"""
from __future__ import annotations

import logging
import random
import time as clock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import diskcheck as rules
from .. import grid, rankbonus
from ..common import NO_PINGS, post_embed
from . import gamechannel

log = logging.getLogger("mcp")

BUTTON_ID = "mcp:diskcheck:scan"
COLOUR = 0x00F0FF
RESULT_COLOUR = 0xFFB000
IMAGE_NAME = "barcode.png"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def when(row, key: str) -> datetime:
    return datetime.fromisoformat(row[key])


def plan_of(row) -> list[int]:
    return rules.load_plan(row["hint_minutes"], row["hours"])


def weights_of(row) -> list[int]:
    return rules.parse_weights(row["guess_weights"])


def counts_as(weight: int) -> str:
    return f"each guess counts as {weight}"


def hints_text(film: Optional[rules.Film], shown: int, plan: list[int], started: datetime,
               weights: Optional[list[int]] = None) -> str:
    """The post's Hints section: the hints out so far, what a guess counts as now, and when the next hint posts."""
    weights = weights or [1] * len(rules.HINT_SHARES)
    lines = [f"**{i}.** {rules.hint_text(film, i)}" for i in range(1, shown + 1)] if film else []
    now = rules.guess_weight(weights, shown)
    if shown and now > 1:
        lines.append(f"Now {counts_as(now)}.")
    if shown < len(plan):
        at = started + timedelta(minutes=plan[shown])
        after = rules.guess_weight(weights, shown + 1)
        tail = f", then {counts_as(after)}" if after != now else ""
        lines.append(f"Hint {shown + 1} ({rules.HINT_NAMES[shown]}) {grid.discord_ts(at, 'R')}{tail}.")
    return "\n".join(lines) or "None yet."


def round_post(settings, hours: int, started: datetime, closes: datetime, library: int,
               film: Optional[rules.Film], shown: int, results: str, players: int = 0,
               plan: Optional[list[int]] = None, weights: Optional[list[int]] = None) -> discord.Embed:
    """The round post (without its image), from the admin's text (posttext) or the built-in."""
    shards = rules.parse_amounts(settings["diskcheck_shards"], rules.DEFAULT_SHARDS)
    plan = rules.hint_minutes(hours) if plan is None else plan
    weights = rules.parse_weights(settings["diskcheck_hint_weights"]) if weights is None else weights
    embed = post_embed("diskcheck", settings["post_diskcheck"], {
        "closes": grid.discord_ts(closes, "R"), "hours": hours, "library": library,
        "cooldown": rules.GUESS_COOLDOWN, "first": shards[0], "second": shards[1], "third": shards[2],
        "rest": shards[3],
        "rank_bonus": rankbonus.phrase("diskcheck", rankbonus.span(settings, "diskcheck")), "hint_times": rules.hours_phrase(plan),
        "multipliers": rules.weights_phrase(weights, len(plan)),
        "hints": hints_text(film, shown, plan, started, weights), "results": results,
        "year": rules.year_text(film), "genres": rules.genres_text(film)}, COLOUR)
    embed.set_footer(text=f"{players} program{'s' if players != 1 else ''} scanning")
    return embed


class ScanModal(discord.ui.Modal, title="Scan disc"):
    def __init__(self, cog: "DiskCheck", round_id: int):
        super().__init__()
        self.cog, self.round_id = cog, round_id
        self.title_input = discord.ui.TextInput(label="Film title", placeholder="The year isn't needed",
                                                min_length=1, max_length=120)
        self.add_item(self.title_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_guess(interaction, self.round_id, self.title_input.value)


class ScanView(discord.ui.View):
    """The one persistent button. It looks the round up from the message it is on."""

    def __init__(self, cog: "DiskCheck", disabled: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        if disabled:
            for item in self.children:
                item.disabled = True

    @discord.ui.button(label="Scan disc", emoji="💿", style=discord.ButtonStyle.primary, custom_id=BUTTON_ID)
    async def scan(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.open_guess(interaction)


class DiskCheck(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.view = ScanView(self)
        self.cooldowns: dict[tuple[int, int], float] = {}
        config = getattr(bot, "config", None)
        self.folder: Path = rules.library_dir(getattr(config, "db_path", None))
        self._library: list[rules.Film] = []
        self._stamp: Optional[float] = None

    async def cog_load(self) -> None:
        self.bot.add_view(self.view)
        self.loop.start()

    async def cog_unload(self) -> None:
        self.loop.cancel()
        self.view.stop()

    # ---- the library ----------------------------------------------------------------------------------
    def library(self) -> list[rules.Film]:
        """The films, read again only when the folder changes (n8n adds films overnight)."""
        try:
            stamp = self.folder.stat().st_mtime
        except OSError:
            self._library, self._stamp = [], None
            return []
        if stamp != self._stamp:
            self._library, self._stamp = rules.load_library(self.folder), stamp
        return self._library

    def film(self, tmdb_id: int) -> Optional[rules.Film]:
        return next((f for f in self.library() if f.tmdb_id == tmdb_id), None)

    # ---- the clock ------------------------------------------------------------------------------------
    @tasks.loop(minutes=1)
    async def loop(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.tick(guild)
            except Exception:
                log.exception("Disc Check: tick failed in %s", guild.id)

    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        try:
            await gamechannel.sweep(guild, db, "diskcheck_rounds", "Disc Check")
        except Exception:
            log.exception("Disc Check: couldn't clear old round channels in %s", guild.id)
        for row in await db.open_disk_rounds(guild.id):
            if now >= when(row, "closes_at"):
                await self.close(guild, row)
            elif rules.hints_due(when(row, "started_at"), now, plan_of(row)) > row["hints_revealed"]:
                await self.post_hints(guild, row, now)
        settings = await db.get_settings(guild.id)
        if not settings["diskcheck_enabled"]:
            return
        due = rules.slot_due(settings["diskcheck_slots"], now, grid.ZONE)
        if due is not None:
            day, slot, _ = due
            await self.start(guild, now=now, day=day.isoformat(), slot=slot)

    # ---- starting a round -----------------------------------------------------------------------------
    async def run_now(self, guild: discord.Guild) -> str:
        """For the admin page: start a round now, even with Disc Check off."""
        now = utcnow()
        return await self.start(guild, now=now, force=True,
                                slot="now@" + now.astimezone(grid.ZONE).strftime("%H:%M:%S"))

    async def start(self, guild: discord.Guild, now: Optional[datetime] = None, day: Optional[str] = None,
                    slot: str = "now", force: bool = False, rng: Optional[random.Random] = None) -> str:
        now = now or utcnow()
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if not settings["diskcheck_enabled"] and not force:
            return "Disc Check is off."
        if gamechannel.category_of(guild, settings, "diskcheck") is None \
                and gamechannel.game_channel(guild, settings, "diskcheck_channel_id") is None:
            return "Disc Check has no channel. Pick a category or channel on the admin page, or set the game channel."
        library = self.library()
        if not library:
            return f"The barcode library is empty. Disc Check reads films from {self.folder}."
        film = rules.pick_film(library, await db.used_disk_films(guild.id), rules.skip_list(settings["diskcheck_skip"]),
                               rng)
        if film is None:
            return "Every film in the library is on the skip list."
        hours = max(1, int(settings["diskcheck_hours"] or rules.DEFAULT_HOURS))
        closes = now + timedelta(hours=hours)
        day = day or grid.local_day(now).isoformat()
        plan = rules.hint_plan(hours, settings["diskcheck_hint_mode"], settings["diskcheck_hint_times"])
        weights = rules.parse_weights(settings["diskcheck_hint_weights"])
        round_id = await db.create_disk_round(guild.id, day, slot, film.tmdb_id, film.title, film.year, hours,
                                              iso(now), iso(closes), rules.store_plan(plan),
                                              ",".join(str(w) for w in weights))
        if round_id is None:
            return "That round has already started."
        channel, temp = await gamechannel.open_channel(guild, settings, "diskcheck", "disc-check")
        if channel is None:
            await db.close_disk_round(round_id)
            return "Disc Check couldn't make its channel and has no other channel to post in."
        await db.update_disk_round(round_id, channel_id=channel.id, temp_channel=int(temp))
        row = await db.get_disk_round(round_id)
        embed = self.round_embed(guild, row, settings, now)
        embed.set_image(url=f"attachment://{IMAGE_NAME}")
        try:
            sent = await channel.send(embed=embed, file=discord.File(str(film.image), filename=IMAGE_NAME),
                                      view=self.view, allowed_mentions=NO_PINGS)
        except (OSError, discord.HTTPException) as exc:
            log.warning("Disc Check: couldn't post round %s: %s", round_id, exc)
            await db.close_disk_round(round_id)
            if temp:
                await gamechannel.remove(guild, channel.id, "Disc Check")
            return "Disc Check couldn't post the round. Check the bot's permissions and the barcode file."
        await db.update_disk_round(round_id, message_id=sent.id)
        where = f"its own channel #{channel.name}" if temp else f"#{channel.name}"
        return f"Disc Check started in {where}."

    def results_place(self, guild, settings, row) -> str:
        channel = self.results_channel(guild, settings, row)
        return channel.mention if channel is not None else "this channel"

    def results_channel(self, guild, settings, row):
        if row["temp_channel"] or settings["diskcheck_announce_channel_id"]:
            channel = gamechannel.announce_channel(guild, settings, "diskcheck")
            if channel is not None:
                return channel
        return guild.get_channel(row["channel_id"]) if row["channel_id"] else None

    def round_embed(self, guild, row, settings, now: datetime, players: int = 0) -> discord.Embed:
        return round_post(settings, row["hours"], when(row, "started_at"), when(row, "closes_at"),
                          len(self.library()), self.film(row["tmdb_id"]), row["hints_revealed"],
                          self.results_place(guild, settings, row), players, plan_of(row), weights_of(row))

    # ---- hints ----------------------------------------------------------------------------------------
    async def post_hints(self, guild, row, now: datetime) -> None:
        db = self.bot.db
        due = rules.hints_due(when(row, "started_at"), now, plan_of(row))
        film = self.film(row["tmdb_id"])
        weights = weights_of(row)
        await db.update_disk_round(row["id"], hints_revealed=due)
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if film is not None and channel is not None:
            for n in range(row["hints_revealed"] + 1, due + 1):
                weight = rules.guess_weight(weights, n)
                tail = f" From now on, {counts_as(weight)}." if weight > 1 else ""
                try:
                    await channel.send(f"💡 **Hint {n}** ({rules.HINT_NAMES[n - 1]}): {rules.hint_text(film, n)}"
                                       f"{tail}", allowed_mentions=NO_PINGS)
                except discord.HTTPException as exc:
                    log.warning("Disc Check: couldn't post a hint for round %s: %s", row["id"], exc)
        await self.refresh(guild, await db.get_disk_round(row["id"]), now)

    async def _own_message(self, guild, row):
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None or not row["message_id"]:
            return None
        try:
            return await channel.fetch_message(row["message_id"])
        except discord.HTTPException:
            return None

    async def refresh(self, guild, row, now: Optional[datetime] = None) -> None:
        """Redraw the round post (hints, players). The image stays the one already uploaded."""
        message = await self._own_message(guild, row)
        if message is None:
            return
        settings = await self.bot.db.get_settings(guild.id)
        players = len(await self.bot.db.disk_guesses(row["id"]))
        embed = self.round_embed(guild, row, settings, now or utcnow(), players)
        old = message.embeds[0] if message.embeds else None
        if old is not None and old.image and old.image.url:
            embed.set_image(url=old.image.url)
        try:
            await message.edit(embed=embed)
        except discord.HTTPException as exc:
            log.warning("Disc Check: couldn't edit round %s: %s", row["id"], exc)

    # ---- guesses --------------------------------------------------------------------------------------
    def cooldown_left(self, guild_id: int, user_id: int) -> float:
        last = self.cooldowns.get((guild_id, user_id))
        if last is None:
            return 0
        return max(0.0, rules.GUESS_COOLDOWN - (clock.monotonic() - last))

    async def open_guess(self, interaction: discord.Interaction, now: Optional[datetime] = None) -> None:
        db = self.bot.db
        row = await db.disk_round_by_message(interaction.message.id)
        if row is None or row["closed"] or (now or utcnow()) >= when(row, "closes_at"):
            await interaction.response.send_message("This scan has ended.", ephemeral=True)
            return
        mine = await db.disk_player(row["id"], interaction.user.id)
        if mine is not None and mine["solved_at"]:
            await interaction.response.send_message(
                f"✅ You're locked in after {rules.score_text(mine['score'], mine['guesses'])}. Results post "
                f"{grid.discord_ts(when(row, 'closes_at'), 'R')}.", ephemeral=True)
            return
        wait = self.cooldown_left(interaction.guild_id, interaction.user.id)
        if wait:
            await interaction.response.send_message(
                f"Your scanner is recharging. Try again <t:{int(clock.time() + wait) + 1}:R>.", ephemeral=True)
            return
        await interaction.response.send_modal(ScanModal(self, row["id"]))

    async def handle_guess(self, interaction: discord.Interaction, round_id: int, text: str,
                           now: Optional[datetime] = None) -> None:
        guild, user, db = interaction.guild, interaction.user, self.bot.db
        now = now or utcnow()
        if self.cooldown_left(guild.id, user.id):
            await interaction.response.send_message("Your scanner is still recharging.", ephemeral=True)
            return
        row = await db.get_disk_round(round_id)
        if row is None or row["closed"] or now >= when(row, "closes_at"):
            await interaction.response.send_message("Too late: this scan has ended.", ephemeral=True)
            return
        mine = await db.disk_player(round_id, user.id)
        closes = grid.discord_ts(when(row, "closes_at"), "R")
        if mine is not None and mine["solved_at"]:
            await interaction.response.send_message(
                f"✅ You're already locked in after {rules.score_text(mine['score'], mine['guesses'])}.",
                ephemeral=True)
            return
        self.cooldowns[(guild.id, user.id)] = clock.monotonic()
        film = self.film(row["tmdb_id"])
        if film is None:      # the file went missing mid-round: fall back to the stored title
            film = rules.Film(tmdb_id=row["tmdb_id"], title=row["title"], year=row["year"], image=Path())
        right = rules.is_match(text, film, self.library())
        weight = rules.guess_weight(weights_of(row), row["hints_revealed"])     # the hints members can see
        guesses, score, _ = await db.disk_guess(round_id, user.id, right,
                                                now.astimezone(timezone.utc).isoformat(timespec="microseconds"),
                                                weight, " ".join(text.split())[:100] or "?")
        counted = f" That guess counted as {weight}." if weight > 1 else ""
        if right:
            await interaction.response.send_message(
                f"✅ Disc identified: **{film.label}**, locked in after {rules.score_text(score, guesses)}.{counted}\n"
                f"Keep it to yourself. Winners are revealed when the scan ends {closes}.", ephemeral=True)
        else:
            shown = text.strip().replace("`", "'")[:80] or "?"
            so_far = rules.guesses_text(guesses) if score == guesses else f"a score of {score}"
            await interaction.response.send_message(
                f"❌ No match for `{shown}`.{counted} That's {so_far} so far. Try again in "
                f"{rules.GUESS_COOLDOWN} seconds.", ephemeral=True)
        if guesses == 1:       # a new player: update the "N programs scanning" footer
            await self.refresh(guild, row)

    # ---- closing ----------------------------------------------------------------------------------------
    async def close(self, guild: discord.Guild, row) -> None:
        db = self.bot.db
        if not await db.close_disk_round(row["id"]):
            return
        settings = await db.get_settings(guild.id)
        shards = rules.parse_amounts(settings["diskcheck_shards"], rules.DEFAULT_SHARDS)
        energy = rules.parse_amounts(settings["diskcheck_energy"], rules.DEFAULT_ENERGY)
        players = await db.disk_guesses(row["id"])
        counts = {p["user_id"]: p["guesses"] for p in players}
        solvers = rules.ranking([(p["user_id"], p["score"], p["solved_at"]) for p in players if p["solved_at"]])
        placed = []
        today = grid.local_day().isoformat()
        label = f"{row['title']} ({row['year']})" if row["year"] else row["title"]
        for place, (uid, score, _) in enumerate(solvers):
            paid = rules.place_amount(shards, place) * await rankbonus.for_member(db, settings, "diskcheck",
                                                                                  guild.id, uid)
            gained = rules.place_amount(energy, place)
            await db.set_disk_payout(row["id"], uid, place + 1, paid, gained)
            if paid:
                await db.change_shards(guild.id, uid, paid, f"Disc Check {row['day']} ({label}), place {place + 1}")
            await db.ensure_member(guild.id, uid)
            if place == 0:
                await db.add_game_win(guild.id, uid, gained, today, row["channel_id"] or 0)
            elif gained:
                await db.add_activity(guild.id, uid, row["channel_id"] or 0, today, xp=gained, energy=gained)
            member = guild.get_member(uid)
            if member is not None:
                try:
                    await self.bot.engine.check_promotion(member)
                except Exception:
                    log.exception("Disc Check: promotion check failed for %s", uid)
            placed.append((uid, score, counts[uid], paid, gained))
        await self.post_results(guild, row, settings, placed, shards[3], energy[3], len(players))

    async def post_results(self, guild, row, settings, placed, rest_shards: int, rest_energy: int,
                           players: int) -> None:
        film = self.film(row["tmdb_id"])
        label = f"{row['title']} ({row['year']})" if row["year"] else row["title"]
        lines = rules.results_lines(placed, rest_shards, rest_energy, rankbonus.span(settings, "diskcheck"))
        embed = discord.Embed(title="💿 Disc Check: disc identified", colour=RESULT_COLOUR,
                              description=f"The film was **{label}**.\n\n" + "\n".join(lines))
        embed.set_footer(text=f"{players} program{'s' if players != 1 else ''} scanned · "
                              f"{len(placed)} identified it")
        message = await self._own_message(guild, row)
        if message is not None and not row["temp_channel"]:
            closed = self.round_embed(guild, row, settings, utcnow(), players)
            closed.title = "💿 Disc Check: scan ended"
            if message.embeds and message.embeds[0].image and message.embeds[0].image.url:
                closed.set_image(url=message.embeds[0].image.url)
            try:
                await message.edit(embed=closed, view=ScanView(self, disabled=True))
            except discord.HTTPException as exc:
                log.warning("Disc Check: couldn't close round post %s: %s", row["id"], exc)
        channel = self.results_channel(guild, settings, row)
        if channel is not None:
            kwargs = {}
            if film is not None and film.image.is_file():
                embed.set_image(url=f"attachment://{IMAGE_NAME}")
                kwargs["file"] = discord.File(str(film.image), filename=IMAGE_NAME)
            try:
                sent = await channel.send(embed=embed, allowed_mentions=NO_PINGS, **kwargs)
                await self.bot.db.update_disk_round(row["id"], results_message_id=sent.id)
            except discord.HTTPException as exc:
                log.warning("Disc Check: couldn't post results for round %s: %s", row["id"], exc)
        if row["temp_channel"]:
            await gamechannel.remove(guild, row["channel_id"], "Disc Check")


async def setup(bot):
    await bot.add_cog(DiskCheck(bot))
