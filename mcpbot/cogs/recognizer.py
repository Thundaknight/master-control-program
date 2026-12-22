"""Recognizer Patrol: the daily "who said it?" quiz, and /recognizer optout.

Every day at the quiz hour (6 PM Pacific by default) MCP picks a random old message from a channel the member role
can see, quotes it in the game channel (or the quiz's own channel) and offers a menu of possible authors. Each
member gets one guess; a right guess pays straight away, with a bonus for the first. When the quiz closes the post
reveals the author. Only the message's ids and author are stored, never its text. Rules live in ../recognizer.py.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime, time, timedelta, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import grid, rankbonus
from .. import recognizer as rules
from ..common import NO_PINGS, post_embed
from ..trivia import parse_days
from . import gamechannel

log = logging.getLogger("mcp")

SELECT_ID = "mcp:recognizer:pick"
COLOUR = 0x00F0FF
REVEAL_COLOUR = 0xFFB000
ATTEMPTS = 12            # channels/moments to try before giving up for the day
DECOY_DAYS = 30          # decoys are members active in the last 30 days
OLDEST_DAYS = 730        # look back at most two years


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def choice_ids(row) -> list[int]:
    return [int(x) for x in row["choices"].split()]


def display(guild, uid: int) -> str:
    member = guild.get_member(uid)
    return member.display_name if member is not None else f"Former member {str(uid)[-4:]}"


def quiz_embed(text: str, sent_at: datetime, reward: int, first_bonus: int, closes: datetime,
               template: Optional[str] = None, hours: Optional[int] = None,
               rank_bonus: Optional[tuple[int, int]] = None) -> discord.Embed:
    """The quiz post. `template` is the admin's text (posttext), None for the built-in."""
    embed = post_embed("recognizer", template, {
        "quote": rules.quote_block(text), "sent": rules.sent_month(sent_at), "reward": reward,
        "first_bonus": first_bonus, "rank_bonus": rankbonus.phrase("recognizer", rank_bonus),
        "reveal": f"<t:{int(closes.timestamp())}:R>",
        "hours": hours if hours is not None else ""}, COLOUR)
    embed.set_footer(text="0 guesses")
    return embed


class PickSelect(discord.ui.Select):
    def __init__(self, cog: "RecognizerPatrol", options: list[discord.SelectOption], disabled: bool = False,
                 placeholder: str = "Who sent it?"):
        super().__init__(custom_id=SELECT_ID, placeholder=placeholder, options=options, disabled=disabled,
                         min_values=1, max_values=1)
        self.cog = cog

    async def callback(self, interaction: discord.Interaction) -> None:
        values = (interaction.data or {}).get("values") or self.values
        await self.cog.guess(interaction, int(values[0]))


def pick_view(cog, guild, ids: list[int], disabled: bool = False, placeholder: str = "Who sent it?") -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    options = [discord.SelectOption(label=display(guild, uid)[:100], value=str(uid)) for uid in ids]
    view.add_item(PickSelect(cog, options, disabled, placeholder))
    return view


class RecognizerPatrol(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        # Registered so picks keep working after a restart (the options come from the message itself).
        self.view = discord.ui.View(timeout=None)
        self.view.add_item(PickSelect(self, [discord.SelectOption(label="?", value="0")]))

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
                log.exception("Recognizer Patrol: tick failed in %s", guild.id)

    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        try:
            await gamechannel.sweep(guild, db, "recognizer_rounds", "Recognizer Patrol")
        except Exception:
            log.exception("Recognizer Patrol: couldn't clear old round channels in %s", guild.id)
        for row in await db.open_quizzes():
            if row["server_id"] == guild.id and now >= datetime.fromisoformat(row["closes_at"]):
                await self.reveal(guild, row)
        settings = await db.get_settings(guild.id)
        if not settings["recognizer_enabled"]:
            return
        today = grid.local_day(now)
        if today.weekday() not in parse_days(settings["recognizer_days"]):
            return
        starts = datetime.combine(today, time(settings["recognizer_hour"]), tzinfo=grid.ZONE)
        closes = starts + timedelta(hours=settings["recognizer_open_hours"])
        if starts <= now < closes and await db.quiz_for_day(guild.id, today.isoformat()) is None:
            await self.start(guild, now=now)

    # ---- picking a message ----------------------------------------------------------------------------
    def source_channels(self, guild: discord.Guild, settings, skip: set[int]) -> list:
        """Text channels the member role (or @everyone) can see and MCP can read, minus game and NSFW channels."""
        role = guild.get_role(settings["report_member_role_id"]) if settings["report_member_role_id"] else None
        role = role or guild.default_role
        out = []
        for channel in getattr(guild, "text_channels", []):
            if channel.id in skip or (hasattr(channel, "is_nsfw") and channel.is_nsfw()):
                continue
            if not channel.permissions_for(role).view_channel:
                continue
            mine = channel.permissions_for(guild.me)
            if mine.view_channel and mine.read_message_history:
                out.append(channel)
        return out

    async def find_message(self, guild: discord.Guild, settings, now: datetime,
                           rng: Optional[random.Random] = None):
        """A random quotable message, or None."""
        rng = rng or random.Random()
        db = self.bot.db
        skip = {settings[k] for k in ("game_channel_id", "recognizer_channel_id", "surge_channel_id",
                                      "heist_channel_id", "report_channel_id") if settings[k]}
        skip |= await db.channels_flagged(guild.id, "excluded_from_xp")
        channels = self.source_channels(guild, settings, skip)
        if not channels:
            return None
        optouts = await db.optouts(guild.id)
        used = await db.recent_quiz_sources(guild.id)
        newest = now - timedelta(days=settings["recognizer_min_age_days"])
        for _ in range(ATTEMPTS):
            channel = rng.choice(channels)
            oldest = max(channel.created_at, now - timedelta(days=OLDEST_DAYS))
            if oldest >= newest:
                continue
            moment = rules.random_moment(oldest, newest, rng)
            found = []
            try:
                async for message in channel.history(limit=100, around=moment):
                    author = message.author
                    if message.id in used or guild.get_member(author.id) is None:
                        continue
                    if rules.quotable(message.content, author_bot=author.bot,
                                      has_files=bool(message.attachments or message.stickers or message.embeds),
                                      created=message.created_at, now=now,
                                      min_age_days=settings["recognizer_min_age_days"],
                                      opted_out=author.id in optouts):
                        found.append(message)
            except discord.HTTPException as exc:
                log.warning("Recognizer Patrol: couldn't read #%s: %s", channel.name, exc)
                continue
            if found:
                return rng.choice(found)
        return None

    async def decoys(self, guild: discord.Guild, author_id: int, now: datetime) -> list[int]:
        today = grid.local_day(now)
        active = await self.bot.db.active_member_ids(guild.id, (today - timedelta(days=DECOY_DAYS)).isoformat(),
                                                     today.isoformat())
        pool = [uid for uid in active if (m := guild.get_member(uid)) is not None and not m.bot]
        if len(set(pool) - {author_id}) < rules.CHOICES - 1:
            pool += [m.id for m in guild.members if not m.bot]
        return pool

    # ---- the quiz -------------------------------------------------------------------------------------
    async def run_now(self, guild: discord.Guild) -> str:
        """For the admin page: post today's quiz now, even with Recognizer Patrol off."""
        return await self.start(guild, force=True)

    async def start(self, guild: discord.Guild, now: Optional[datetime] = None, force: bool = False,
                    rng: Optional[random.Random] = None) -> str:
        now = now or utcnow()
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if not settings["recognizer_enabled"] and not force:
            return "Recognizer Patrol is off."
        if gamechannel.category_of(guild, settings, "recognizer") is None \
                and gamechannel.game_channel(guild, settings, "recognizer_channel_id") is None:
            return "Recognizer Patrol has no channel. Pick one on the admin page, or set the game channel."
        today = grid.local_day(now).isoformat()
        if await db.quiz_for_day(guild.id, today) is not None:
            return "Today's quiz has already posted."
        message = await self.find_message(guild, settings, now, rng)
        if message is None:
            return "No message old enough and safe to quote was found. Try again later."
        rng = rng or random.Random()
        ids = rules.pick_choices(message.author.id, await self.decoys(guild, message.author.id, now), rng)
        if len(ids) < 2:
            return "Not enough members for a quiz."
        channel, temp = await gamechannel.open_channel(guild, settings, "recognizer", "recognizer-patrol")
        if channel is None:
            return "Recognizer Patrol couldn't make its channel and has no other channel to post in."
        closes = now + timedelta(hours=settings["recognizer_open_hours"])
        quiz_id = await db.create_quiz(guild.id, today, message.channel.id, message.id, message.author.id,
                                       " ".join(map(str, ids)), iso(now), iso(closes))
        if quiz_id is None:
            if temp:
                await gamechannel.remove(guild, channel.id, "Recognizer Patrol")
            return "Today's quiz has already posted."
        await db.update_quiz(quiz_id, channel_id=channel.id, temp_channel=int(temp))
        embed = quiz_embed(message.content, message.created_at, settings["recognizer_reward"],
                           settings["recognizer_first_bonus"], closes, settings["post_recognizer"],
                           settings["recognizer_open_hours"], rankbonus.span(settings, "recognizer"))
        sent = await channel.send(embed=embed, view=pick_view(self, guild, ids), allowed_mentions=NO_PINGS)
        await db.update_quiz(quiz_id, message_id=sent.id)
        where = f"its own channel #{channel.name}" if temp else f"#{channel.name}"
        return f"Recognizer Patrol posted in {where}."

    async def guess(self, interaction: discord.Interaction, choice: int, now: Optional[datetime] = None) -> None:
        db = self.bot.db
        now = now or utcnow()
        row = await db.quiz_by_message(interaction.message.id)
        if row is None or row["closed"] or now >= datetime.fromisoformat(row["closes_at"]):
            await interaction.response.send_message("This quiz has closed.", ephemeral=True)
            return
        user = interaction.user
        own = user.id == row["author_id"]           # the author may guess, but earns nothing for it
        if choice not in choice_ids(row):
            await interaction.response.send_message("Pick a name from the menu.", ephemeral=True)
            return
        correct = choice == row["author_id"]
        if not await db.add_quiz_guess(row["id"], user.id, choice, correct):
            await interaction.response.send_message("You've already made your one guess today.", ephemeral=True)
            return
        closes = datetime.fromisoformat(row["closes_at"])
        if own:
            note = "✅ That's you, nice memory!" if correct else "❌ Not a match... even though it's your own message."
            await interaction.response.send_message(
                f"{note} The original author doesn't earn Cipher Shards this time. Keep it secret until the reveal "
                f"<t:{int(closes.timestamp())}:R>.", ephemeral=True)
        elif not correct:
            await interaction.response.send_message(
                f"❌ Not a match. The sender is revealed <t:{int(closes.timestamp())}:R>.", ephemeral=True)
        else:
            settings = await db.get_settings(interaction.guild_id)
            first = await db.claim_quiz_first(row["id"], user.id)
            base = rules.payout(True, first, settings["recognizer_reward"], settings["recognizer_first_bonus"])
            times = await rankbonus.for_member(db, settings, "recognizer", interaction.guild_id, user.id)
            shards = base * times
            how = f" ({base} × your x{times} rank multiplier)" if times > 1 else ""
            await db.set_guess_shards(row["id"], user.id, shards)
            balance = await db.change_shards(interaction.guild_id, user.id, shards, f"Recognizer Patrol {row['day']}")
            extra = " You were the first to get it!" if first else ""
            await interaction.response.send_message(
                f"✅ Identified! You won **{shards}** Cipher Shards{how}.{extra} You now have **{balance}**. Keep it secret "
                f"until the reveal <t:{int(closes.timestamp())}:R>.", ephemeral=True)
        await self.update_count(interaction.guild, row)

    async def _own_message(self, guild, row):
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None or not row["message_id"]:
            return None
        try:
            return await channel.fetch_message(row["message_id"])
        except discord.HTTPException:
            return None

    async def update_count(self, guild, row) -> None:
        message = await self._own_message(guild, row)
        if message is None or not message.embeds:
            return
        n = len(await self.bot.db.quiz_guesses(row["id"]))
        embed = message.embeds[0]
        embed.set_footer(text=f"{n} guess{'es' if n != 1 else ''}")
        try:
            await message.edit(embed=embed)
        except discord.HTTPException as exc:
            log.warning("Recognizer Patrol: couldn't edit quiz %s: %s", row["id"], exc)

    async def reveal(self, guild: discord.Guild, row) -> None:
        db = self.bot.db
        if not await db.close_quiz(row["id"]):
            return
        guesses = await db.quiz_guesses(row["id"])
        right = [g["user_id"] for g in guesses if g["correct"] and g["user_id"] != row["author_id"]]
        result = rules.result_line(right, row["first_id"])
        answer = f"It was sent by <@{row['author_id']}>."
        message = await self._own_message(guild, row)
        identified = None
        if message is not None and message.embeds:
            identified = message.embeds[0]
            identified.title = "🛰️ Recognizer Patrol: identified"
            identified.colour = REVEAL_COLOUR
            identified.clear_fields()
            identified.add_field(name="Answer", value=f"{answer}\n{result}", inline=False)
            identified.set_footer(text=f"{len(guesses)} guess{'es' if len(guesses) != 1 else ''}")
            if not row["temp_channel"]:
                try:
                    await message.edit(embed=identified, view=pick_view(self, guild, choice_ids(row), disabled=True,
                                                                        placeholder="Quiz closed"))
                except discord.HTTPException as exc:
                    log.warning("Recognizer Patrol: couldn't edit quiz %s: %s", row["id"], exc)
        if row["temp_channel"]:
            # The quiz channel is about to go: the announcement carries the quote and the answer.
            channel = gamechannel.announce_channel(guild, await db.get_settings(guild.id), "recognizer")
            embed = identified or discord.Embed(title="🛰️ Program identified", description=f"{answer}\n{result}",
                                                colour=REVEAL_COLOUR)
        else:
            channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
            embed = discord.Embed(title="🛰️ Program identified", description=f"{answer}\n{result}",
                                  colour=REVEAL_COLOUR)
        if channel is not None:
            try:
                await channel.send(embed=embed, allowed_mentions=NO_PINGS)
            except discord.HTTPException:
                pass
        if row["temp_channel"]:
            await gamechannel.remove(guild, row["channel_id"], "Recognizer Patrol")


@app_commands.guild_only()
class Recognizer(commands.GroupCog, group_name="recognizer", group_description="Recognizer Patrol, the who-said-it quiz"):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="optout", description="Keep your messages out of the Recognizer Patrol quiz")
    async def optout(self, interaction: discord.Interaction):
        await self.bot.db.set_optout(interaction.guild_id, interaction.user.id, True)
        await interaction.response.send_message(
            "🛡️ Done. Your messages won't be quoted in Recognizer Patrol. Use `/recognizer optin` to undo it.",
            ephemeral=True)

    @app_commands.command(name="optin", description="Let the Recognizer Patrol quiz quote your old messages again")
    async def optin(self, interaction: discord.Interaction):
        await self.bot.db.set_optout(interaction.guild_id, interaction.user.id, False)
        await interaction.response.send_message("✅ Your old messages can be quoted in Recognizer Patrol again.",
                                                ephemeral=True)


async def setup(bot):
    await bot.add_cog(RecognizerPatrol(bot))
    await bot.add_cog(Recognizer(bot))
