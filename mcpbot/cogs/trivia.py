"""Grid Trivia: a daily set of timed multiple-choice questions, on the weekdays picked on the admin page.

The round is one embed with a "Start trivia" button, in the trivia channel (or the game channel). The button starts a
private run: one question at a time, each with A to D buttons and a timer. Answers are stored as they come and nobody
is told what they got right until midnight Pacific, when the round closes, the answers are shown and the results post
with every player's score and Cipher Shards. Rules live in ../trivia.py.

The answer buttons' custom_ids carry the round, question and choice ("mcp:trivia:a:<round>:<n>:<choice>") and are
handled in on_interaction, so a run carries on after a restart; pressing Start again also resumes a run, with the
timer still counting from when the question was first shown.
"""
from __future__ import annotations

import logging
import random
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import grid, rankbonus
from .. import trivia as rules
from ..common import NO_PINGS, post_embed
from ..telemetry import gemini_text
from . import gamechannel

log = logging.getLogger("mcp")

START_ID = "mcp:trivia:start"
ANSWER_PREFIX = "mcp:trivia:a:"
COLOUR = 0x00F0FF
QUESTION_COLOUR = 0x7A5CFF
CLOSED_COLOUR = 0xFFB000
DONE_COLOUR = 0x00FF88


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def round_embed(row, players: int, template: Optional[str] = None, rank_bonus: Optional[tuple[int, int]] = None) -> discord.Embed:
    """The round's post. `template` is the admin's text for an open round (posttext), None for the built-in."""
    questions = rules.load(row["questions"])
    closes = datetime.fromisoformat(row["closes_at"])
    if row["closed"]:
        embed = discord.Embed(title="🧠 Grid Trivia: closed",
                              description=("The answers are in. Results are posted below.\n\n"
                                           + rules.answer_key(questions))[:4000], colour=CLOSED_COLOUR)
    else:
        embed = post_embed("trivia", template, {
            "questions": len(questions), "seconds": row["seconds"], "timer": rules.timer_text(row["seconds"]),
            "reward": row["reward"], "perfect_bonus": row["perfect_bonus"],
            "rank_bonus": rankbonus.phrase("trivia", rank_bonus),
            "closes": f"<t:{int(closes.timestamp())}:R>"}, COLOUR)
    embed.set_footer(text=f"{players} player{'s' if players != 1 else ''}")
    embed.timestamp = datetime.fromisoformat(row["started_at"])
    return embed


def results_embed(row, results: list[tuple[int, int, int]], total: int) -> discord.Embed:
    lines = rules.results_lines(results, total)
    perfect = sum(1 for _, c, _ in results if c == total)
    paid = sum(s for _, _, s in results)
    if not lines:
        body = "Nobody played this time."
    else:
        body = "\n".join(lines)
        body += (f"\n\n{len(results)} player{'s' if len(results) != 1 else ''}, {perfect} perfect, "
                 f"{paid} Cipher Shards paid.")
    return discord.Embed(title="🧠 Grid Trivia results", description=body[:4000], colour=DONE_COLOUR)


def question_embed(q: rules.Question, n: int, total: int, deadline: Optional[datetime]) -> discord.Embed:
    embed = discord.Embed(title=f"🧠 Question {n + 1} of {total}",
                          description=rules.question_text(q, n, total, deadline), colour=QUESTION_COLOUR)
    return embed


def answer_view(round_id: int, n: int, q: rules.Question) -> discord.ui.View:
    # The presses are handled in on_interaction, so this view only carries the buttons (and can expire).
    view = discord.ui.View(timeout=900)
    for i, choice in enumerate(q.choices):
        view.add_item(discord.ui.Button(label=f"{rules.LETTERS[i]} · {choice}"[:80], style=discord.ButtonStyle.primary,
                                        custom_id=f"{ANSWER_PREFIX}{round_id}:{n}:{i}", row=i))
    return view


def closed_view() -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Trivia closed", emoji="🔒", style=discord.ButtonStyle.secondary,
                                    disabled=True, custom_id=START_ID))
    return view


def parse_answer_id(custom_id: str) -> Optional[tuple[int, int, int]]:
    if not custom_id.startswith(ANSWER_PREFIX):
        return None
    try:
        round_id, n, choice = (int(x) for x in custom_id[len(ANSWER_PREFIX):].split(":"))
    except ValueError:
        return None
    return round_id, n, choice


class StartView(discord.ui.View):
    """The one persistent Start button. It looks the round up from the message it is on."""

    def __init__(self, cog: "GridTrivia"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Start trivia", emoji="🧠", style=discord.ButtonStyle.primary, custom_id=START_ID)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.press_start(interaction)


class GridTrivia(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.view = StartView(self)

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
                log.exception("Grid Trivia: tick failed in %s", guild.id)

    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        try:
            await gamechannel.sweep(guild, db, "trivia_rounds", "Grid Trivia")
        except Exception:
            log.exception("Grid Trivia: couldn't clear old round channels in %s", guild.id)
        for row in await db.open_trivia():
            if row["server_id"] == guild.id and now >= datetime.fromisoformat(row["closes_at"]):
                await self.close(guild, row)
        settings = await db.get_settings(guild.id)
        if not settings["trivia_enabled"]:
            return
        today = grid.local_day(now)
        if not rules.is_trivia_day(today, rules.parse_days(settings["trivia_days"])):
            return
        if now >= rules.start_at(today, settings["trivia_hour"], grid.ZONE) \
                and await db.trivia_for_day(guild.id, today.isoformat()) is None:
            await self.start(guild, now=now)

    # ---- the round ------------------------------------------------------------------------------------
    async def run_now(self, guild: discord.Guild) -> str:
        """For the admin page: post today's trivia now, even on a day it's off or with Grid Trivia off."""
        return await self.start(guild, force=True)

    async def questions_for(self, guild_id: int, count: int, rng: random.Random) -> tuple[list[rules.Question], str]:
        recent = set()
        for row in await self.bot.db.recent_trivia(guild_id, rules.REPEAT_ROUNDS):
            recent |= {rules.key(q.text) for q in rules.load(row["questions"])}
        avoid = [q.text for row in await self.bot.db.recent_trivia(guild_id, 8) for q in rules.load(row["questions"])]
        # Ask for a few extra so a bad or repeated one can be dropped.
        categories = rules.pick_categories(count + 2, rng)
        text = await gemini_text(rules.prompt(len(categories), categories, avoid), server_id=guild_id,
                                 temperature=1.0, label="Grid Trivia")
        ai = rules.parse_ai(text, rng)
        return rules.choose(ai, rules.load_builtin(rng), recent, count, rng)

    async def start(self, guild: discord.Guild, now: Optional[datetime] = None, force: bool = False,
                    rng: Optional[random.Random] = None) -> str:
        now = now or utcnow()
        rng = rng or random.Random()
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        if not settings["trivia_enabled"] and not force:
            return "Grid Trivia is off."
        if gamechannel.category_of(guild, settings, "trivia") is None \
                and gamechannel.game_channel(guild, settings, "trivia_channel_id") is None:
            return "Grid Trivia has no channel. Pick one on the admin page, or set the game channel."
        today = grid.local_day(now)
        if await db.trivia_for_day(guild.id, today.isoformat()) is not None:
            return "Today's trivia has already posted."
        questions, source = await self.questions_for(guild.id, settings["trivia_questions"], rng)
        if not questions:
            return "No questions could be found."
        channel, temp = await gamechannel.open_channel(guild, settings, "trivia", "grid-trivia")
        if channel is None:
            return "Grid Trivia couldn't make its channel and has no other channel to post in."
        closes = rules.close_at(today, grid.ZONE)
        round_id = await db.create_trivia(guild.id, today.isoformat(), rules.dump(questions), source,
                                          settings["trivia_seconds"], settings["trivia_reward"],
                                          settings["trivia_perfect_bonus"], iso(now), iso(closes))
        if round_id is None:
            if temp:
                await gamechannel.remove(guild, channel.id, "Grid Trivia")
            return "Today's trivia has already posted."
        await db.update_trivia(round_id, channel_id=channel.id, temp_channel=int(temp))
        row = await db.get_trivia(round_id)
        sent = await channel.send(embed=round_embed(row, 0, settings["post_trivia"],
                                                  rankbonus.span(settings, "trivia")), view=self.view, allowed_mentions=NO_PINGS)
        await db.update_trivia(round_id, message_id=sent.id)
        made = {"gemini": "Gemini", "builtin": "the built-in list", "mixed": "Gemini and the built-in list"}[source]
        where = f"its own channel #{channel.name}" if temp else f"#{channel.name}"
        return f"Grid Trivia posted in {where} ({len(questions)} questions from {made})."

    async def _own_message(self, guild, row):
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None or not row["message_id"]:
            return None
        return channel.get_partial_message(row["message_id"])

    async def refresh(self, guild, round_id: int) -> None:
        row = await self.bot.db.get_trivia(round_id)
        message = await self._own_message(guild, row) if row else None
        if message is None:
            return
        players = await self.bot.db.trivia_players(round_id)
        try:
            settings = await self.bot.db.get_settings(row["server_id"])
            await message.edit(embed=round_embed(row, players, settings["post_trivia"],
                                                 rankbonus.span(settings, "trivia")), view=closed_view() if row["closed"] else self.view)
        except discord.HTTPException as exc:
            log.warning("Grid Trivia: couldn't edit round %s: %s", round_id, exc)

    async def close(self, guild: discord.Guild, row, now: Optional[datetime] = None) -> None:
        """Score every player, pay them, show the answers and post the results. Runs once per round."""
        db = self.bot.db
        if not await db.close_trivia(row["id"]):
            return
        total = len(rules.load(row["questions"]))
        scores: dict[int, int] = {}
        for a in await db.trivia_answers(row["id"]):
            scores[a["user_id"]] = scores.get(a["user_id"], 0) + (1 if a["correct"] else 0)
        results = []
        settings = await db.get_settings(guild.id)
        for user_id, correct in scores.items():
            shards = rules.payout(correct, total, row["reward"], row["perfect_bonus"])
            shards *= await rankbonus.for_member(db, settings, "trivia", guild.id, user_id)
            await db.add_trivia_result(row["id"], user_id, correct, shards)
            if shards:
                await db.change_shards(guild.id, user_id, shards, f"Grid Trivia {row['day']}")
            results.append((user_id, correct, shards))
        embeds = [results_embed(row, results, total)]
        if row["temp_channel"]:
            # The round's channel is about to go, so the answers go with the results.
            channel = gamechannel.announce_channel(guild, settings, "trivia")
            embeds.append(discord.Embed(title="🧠 The answers", description=rules.answer_key(
                rules.load(row["questions"]))[:4000], colour=CLOSED_COLOUR))
        else:
            await self.refresh(guild, row["id"])
            channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is not None:
            try:
                await channel.send(embeds=embeds, allowed_mentions=NO_PINGS)
            except discord.HTTPException as exc:
                log.warning("Grid Trivia: couldn't post results for round %s: %s", row["id"], exc)
        if row["temp_channel"]:
            await gamechannel.remove(guild, row["channel_id"], "Grid Trivia")

    # ---- playing --------------------------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type != discord.InteractionType.component:
            return
        parsed = parse_answer_id(str((interaction.data or {}).get("custom_id", "")))
        if parsed is not None:
            await self.press_answer(interaction, *parsed)

    async def _open_round(self, round_id: int, now: datetime):
        row = await self.bot.db.get_trivia(round_id)
        if row is None or row["closed"] or now >= datetime.fromisoformat(row["closes_at"]):
            return None
        return row

    async def next_step(self, row, user_id: int, now: datetime):
        """Where a member's run is: (question number, its deadline or None) for the next question to show, or None
        when they've answered every one. A question left unanswered past its timer counts as wrong."""
        db = self.bot.db
        total = len(rules.load(row["questions"]))
        answers = {a["question"]: a for a in await db.trivia_answers(row["id"], user_id)}
        for n in range(total):
            a = answers.get(n)
            if a is None:
                await db.show_trivia_question(row["id"], user_id, n, iso(now))
                return n, (now + timedelta(seconds=row["seconds"])) if row["seconds"] else None
            if a["choice"] is None:
                shown = datetime.fromisoformat(a["shown_at"])
                if rules.timed_out(shown, now, row["seconds"]):
                    await db.answer_trivia(row["id"], user_id, n, -1, False, iso(now))
                    continue
                return n, (shown + timedelta(seconds=row["seconds"])) if row["seconds"] else None
        return None

    def done_text(self, row) -> str:
        closes = datetime.fromisoformat(row["closes_at"])
        return (f"✅ All answers transmitted. Your score and Cipher Shards post with the results "
                f"<t:{int(closes.timestamp())}:R>. Keep the answers to yourself until then!")

    async def step_payload(self, row, user_id: int, now: datetime, note: str = "") -> dict:
        step = await self.next_step(row, user_id, now)
        if step is None:
            return {"content": (note + "\n" if note else "") + self.done_text(row), "embed": None, "view": None}
        n, deadline = step
        questions = rules.load(row["questions"])
        return {"content": note or None, "embed": question_embed(questions[n], n, len(questions), deadline),
                "view": answer_view(row["id"], n, questions[n])}

    async def press_start(self, interaction: discord.Interaction, now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        row = await self.bot.db.trivia_by_message(interaction.message.id)
        if row is not None:
            row = await self._open_round(row["id"], now)
        if row is None:
            await interaction.response.send_message("This trivia round has closed.", ephemeral=True)
            return
        had = await self.bot.db.trivia_answers(row["id"], interaction.user.id)
        payload = await self.step_payload(row, interaction.user.id, now,
                                          note="Picking up where you left off." if had else "")
        kwargs = {k: v for k, v in payload.items() if v is not None}
        await interaction.response.send_message(ephemeral=True, **kwargs)
        if not had:
            await self.refresh(interaction.guild, row["id"])

    async def press_answer(self, interaction: discord.Interaction, round_id: int, n: int, choice: int,
                           now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        row = await self._open_round(round_id, now)
        if row is None:
            await interaction.response.edit_message(content="This trivia round has closed.", embed=None, view=None)
            return
        user_id = interaction.user.id
        questions = rules.load(row["questions"])
        current = {a["question"]: a for a in await db.trivia_answers(round_id, user_id)}.get(n)
        note = ""
        if current is None or current["choice"] is not None or not 0 <= choice < rules.CHOICES or n >= len(questions):
            note = "That question was already answered."
        else:
            late = rules.timed_out(datetime.fromisoformat(current["shown_at"]), now, row["seconds"])
            correct = not late and choice == questions[n].answer
            await db.answer_trivia(round_id, user_id, n, -1 if late else choice, correct, iso(now))
            note = "⏱️ Time ran out on that one, so it doesn't count." if late else \
                f"Answer {rules.LETTERS[choice]} locked in."
        payload = await self.step_payload(row, user_id, now, note=note)
        await interaction.response.edit_message(content=payload["content"], embed=payload["embed"],
                                                view=payload["view"])


async def setup(bot):
    await bot.add_cog(GridTrivia(bot))
