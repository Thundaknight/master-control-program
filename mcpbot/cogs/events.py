"""The event planner: MCP runs a server event from signup to start.

Each event is set up on the admin page. MCP works on one date at a time. When a date is set up it creates the
Discord scheduled event in the event's voice channel, then posts the signup (and, with a poll, the game
suggestions) in the planning channel, pinging the event's role. Reminders post at their times; a final reminder
tags only those signed up and carries delay buttons. When suggestions close a Discord poll opens; it ends before the
start and the winner is saved as played. Inside the start window, the first signed-up member in the voice channel
starts the Discord event. Nobody there by the end of the window (and no delay) cancels the date. When the date
finishes, the next one is set up.

Signups come from MCP's Sign up button and from Interested clicks on the Discord event (a bot can't add people to a
Discord event, only read who's interested). Every time in a post is a Discord timestamp. Buttons use fixed
custom_ids so they keep working after a restart. Rules live in ../events.py.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import events as rules
from .. import grid
from ..common import NO_PINGS, is_admin, post_embed

log = logging.getLogger("mcp")

SIGNUP_ID = "mcp:event:signup"
SUGGEST_ID = "mcp:event:suggest"
DELAY_SHORT_ID = "mcp:event:delay:short"
DELAY_LONG_ID = "mcp:event:delay:long"
COLOUR = 0x5BC0FF
SUGGEST_COLOUR = 0xFFB000
FINAL_COLOUR = 0x00FF88
WIN_COLOUR = 0xFFD700
CLOSED_COLOUR = 0x3A3F55
LATE_SETUP = timedelta(minutes=5)      # a date found this late is still set up (posts skip what's past)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def ts(at: datetime, style: str = "F") -> str:
    return grid.discord_ts(at, style)


def channel_text(guild, cid) -> str:
    channel = guild.get_channel(cid) if (guild is not None and cid) else None
    return f"🔊 {channel.name}" if channel is not None else "the voice channel"


def base_values(guild, event, date_row) -> dict:
    start = rules.date_start(date_row)
    return {"name": event["name"], "description": event["description"] or "", "time": ts(start, "F"),
            "countdown": ts(start, "R"), "voice": channel_text(guild, event["voice_channel_id"]), "count": 0}


def signup_names(rows, limit: int = 40) -> str:
    if not rows:
        return "Nobody yet. Be the first!"
    names = [f"<@{r['user_id']}>" for r in rows[:limit]]
    more = f" and {len(rows) - limit} more" if len(rows) > limit else ""
    return ", ".join(names) + more


def signup_embed(guild, event, date_row, signups, texts) -> discord.Embed:
    values = {**base_values(guild, event, date_row), "count": len(signups), "signups": signup_names(signups)}
    embed = post_embed("ev_signup", texts.get("ev_signup"), values, COLOUR)
    if date_row["status"] != "scheduled":
        embed.colour = CLOSED_COLOUR
        embed.set_footer(text={"live": "Live now", "done": "This event has finished",
                               "cancelled": "This date was cancelled", "skipped": "This date was skipped"}
                         .get(date_row["status"], ""))
    return embed


def suggest_embed(guild, event, date_row, suggestions, remembered, texts) -> discord.Embed:
    closes = rules.event_suggestions_close(event, rules.date_start(date_row))
    lines = rules.suggestion_lines(suggestions)
    values = {**base_values(guild, event, date_row), "closes": ts(closes, "R"),
              "suggestions": "\n".join(lines) or "Nothing yet.",
              "remembered": "\n".join(f"{g['name']} (played {g['plays']} times)" for g in remembered)}
    embed = post_embed("ev_suggest", texts.get("ev_suggest"), values, SUGGEST_COLOUR)
    if date_row["poll_message_id"] or date_row["status"] != "scheduled":
        embed.colour = CLOSED_COLOUR
        embed.set_footer(text="Suggestions are closed.")
    return embed


def reminder_embed(guild, event, date_row, count: int, final: bool, texts, window_minutes: int) -> discord.Embed:
    start = rules.date_start(date_row)
    game = date_row["winner_game"] or ""
    values = {**base_values(guild, event, date_row), "count": count, "game": game,
              "game_line": f"We're playing **{game}** (won the poll)." if game else "",
              "window_end": ts(start + timedelta(minutes=window_minutes), "t")}
    if final:
        return post_embed("ev_final", texts.get("ev_final"), values, FINAL_COLOUR)
    return post_embed("ev_reminder", texts.get("ev_reminder"), values, COLOUR)


def poll_question(guild, event, date_row, texts) -> str:
    values = {**base_values(guild, event, date_row),
              "day": rules.DAY_NAMES[rules.date_start(date_row).astimezone(grid.ZONE).weekday()]}
    embed = post_embed("ev_poll", texts.get("ev_poll"), values, COLOUR)
    return (embed.title or embed.description or f"What are we playing at {event['name']}?")[:300]


def winner_embed(guild, event, date_row, game: str, votes: int, total: int, texts,
                 multiple: bool = False) -> discord.Embed:
    values = {**base_values(guild, event, date_row), "game": game,
              "votes": rules.vote_sentence(votes, total, multiple)}
    return post_embed("ev_winner", texts.get("ev_winner"), values, WIN_COLOUR)


def cancel_embed(guild, event, date_row, next_at: Optional[datetime], texts, window_minutes: int) -> discord.Embed:
    start = rules.date_start(date_row)
    values = {**base_values(guild, event, date_row), "window_end": ts(start + timedelta(minutes=window_minutes), "t"),
              "next_line": f"Next one: {ts(next_at, 'F')}." if next_at else ""}
    return post_embed("ev_cancel", texts.get("ev_cancel"), values, CLOSED_COLOUR)


def link_button(url: Optional[str]) -> Optional[discord.ui.Button]:
    return discord.ui.Button(label="Discord event", emoji="🔔", url=url) if url else None


class SignupView(discord.ui.View):
    def __init__(self, cog: "Events", url: Optional[str] = None, closed: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        button = discord.ui.Button(label="Sign up", emoji="✅", style=discord.ButtonStyle.primary,
                                   custom_id=SIGNUP_ID, disabled=closed)
        button.callback = self.press
        self.add_item(button)
        link = link_button(url)
        if link is not None:
            self.add_item(link)

    async def press(self, interaction: discord.Interaction) -> None:
        await self.cog.toggle_signup(interaction)


class SuggestView(discord.ui.View):
    def __init__(self, cog: "Events", closed: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        button = discord.ui.Button(label="Suggest a game", emoji="💡", style=discord.ButtonStyle.primary,
                                   custom_id=SUGGEST_ID, disabled=closed)
        button.callback = self.press
        self.add_item(button)

    async def press(self, interaction: discord.Interaction) -> None:
        await self.cog.open_suggest(interaction)


class DelayView(discord.ui.View):
    def __init__(self, cog: "Events", short: int = 15, long: int = 30, closed: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        for cid, minutes in ((DELAY_SHORT_ID, short), (DELAY_LONG_ID, long)):
            button = discord.ui.Button(label=f"Delay {minutes} min", emoji="⏳", style=discord.ButtonStyle.secondary,
                                       custom_id=cid, disabled=closed)
            button.callback = self._press(cid)
            self.add_item(button)

    def _press(self, cid: str):
        async def press(interaction: discord.Interaction) -> None:
            await self.cog.delay(interaction, long=cid == DELAY_LONG_ID)
        return press


class SuggestModal(discord.ui.Modal, title="Suggest a game"):
    game = discord.ui.TextInput(label="Game", placeholder="Lethal Company", max_length=rules.POLL_ANSWER_MAX)

    def __init__(self, cog: "Events", date_id: int):
        super().__init__()
        self.cog, self.date_id = cog, date_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.add_suggestion(interaction, self.date_id, str(self.game.value))


class Events(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(SignupView(self))
        self.bot.add_view(SuggestView(self))
        self.bot.add_view(DelayView(self))
        self.loop.start()

    async def cog_unload(self) -> None:
        self.loop.cancel()

    @tasks.loop(minutes=1)
    async def loop(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.tick(guild)
            except Exception:
                log.exception("Events: tick failed in %s", guild.id)

    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    # ---- the minute loop ------------------------------------------------------------------------------------------
    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        db = self.bot.db
        settings = await db.get_settings(guild.id)
        for event in await db.list_events(guild.id):
            try:
                await self.tick_event(guild, event, settings, now)
            except Exception:
                log.exception("Events: event %s failed", event["id"])

    async def tick_event(self, guild, event, settings, now: datetime) -> None:
        db = self.bot.db
        row = await db.open_event_date(event["id"])
        if row is None:
            if event["paused"]:
                return
            row = await self.next_date(guild, event, now)
            if row is None:
                return
        if row["status"] == "scheduled":
            await self.run_scheduled(guild, event, row, settings, now)
        elif row["status"] == "live":
            await self.check_live(guild, event, row, now)

    async def next_date(self, guild, event, now: datetime):
        """Set up the event's next date, if it has one."""
        db = self.bot.db
        last = await db.last_event_date(event["id"])
        after = rules.parse_iso(last["starts_at"]) if last else now - LATE_SETUP
        after = max(after, now - LATE_SETUP)
        first = datetime.fromisoformat(event["first_date"]).date()
        start = rules.next_start(first, event["repeat"], event["start_time"], after)
        if start is None:
            return None
        date_id = await db.add_event_date(event["id"], guild.id, iso(start), iso(now))
        await db.update_event_date(date_id, channel_id=event["planning_channel_id"])
        row = await db.get_event_date(date_id)
        await self.setup_date(guild, event, row, now)
        return await db.get_event_date(date_id)

    def signup_open(self, event, row, now: datetime) -> bool:
        """Whether the date's signup time has come (its Discord event, signup and suggestions posts go up then)."""
        return rules.signup_open(rules.date_start(row), event["signup_open_amount"], event["signup_open_unit"], now)

    async def setup_date(self, guild, event, row, now: datetime) -> None:
        """Make the Discord event and the first posts for a new date, once its signup time has come."""
        if not self.signup_open(event, row, now):
            return
        await self.ensure_discord_event(guild, event, row, now)
        row = await self.bot.db.get_event_date(row["id"])
        if event["signup_enabled"]:
            await self.post_signup(guild, event, row)
        if event["poll_enabled"]:
            row = await self.bot.db.get_event_date(row["id"])
            await self.post_suggestions(guild, event, row, now)

    async def run_scheduled(self, guild, event, row, settings, now: datetime) -> None:
        db = self.bot.db
        start = rules.date_start(row)
        opened = self.signup_open(event, row, now)
        if opened and not row["discord_event_id"] and start > now:
            await self.ensure_discord_event(guild, event, row, now)
        if opened and event["signup_enabled"] and not row["signup_message_id"] and start > now:
            row = await db.get_event_date(row["id"])
            await self.post_signup(guild, event, row)
        if event["poll_enabled"] and opened:
            row = await db.get_event_date(row["id"])
            if not row["suggest_message_id"] and not row["poll_message_id"] and \
                    now < rules.event_suggestions_close(event, start):
                await self.post_suggestions(guild, event, row, now)
            row = await db.get_event_date(row["id"])
            if not row["poll_message_id"] and not row["poll_closed"] and \
                    now >= rules.event_suggestions_close(event, start):
                await self.open_poll(guild, event, row, settings, now)
            row = await db.get_event_date(row["id"])
            if row["poll_message_id"] and not row["poll_closed"] and \
                    now >= rules.event_poll_ends(event, start):
                await self.close_poll(guild, event, row, now)
        row = await db.get_event_date(row["id"])
        await self.send_reminders(guild, event, row, settings, now)
        row = await db.get_event_date(row["id"])
        if event["autostart_enabled"] and self.someone_in_voice(guild, event, await db.signups(row["id"]), start,
                                                                event["autostart_window"], now):
            await self.start_date(guild, event, row, now)
            return
        window = event["autostart_window"]
        if rules.window_missed(start, window, now):
            if event["cancel_enabled"]:
                await self.cancel_date(guild, event, row, settings, now, reason="Nobody who signed up showed up")
            elif now > rules.date_end(row, event["length_minutes"]):
                await self.finish(guild, event, row, now, status="done", note="Not started by MCP")

    def someone_in_voice(self, guild, event, signups, start: datetime, window: int, now: datetime) -> bool:
        voice = guild.get_channel(event["voice_channel_id"]) if event["voice_channel_id"] else None
        if voice is None:
            return False
        here = [m.id for m in getattr(voice, "members", []) if not getattr(m, "bot", False)]
        return rules.should_start(start, window, now, [s["user_id"] for s in signups], here)

    async def check_live(self, guild, event, row, now: datetime) -> None:
        """A live date finishes when Discord ends its event (a few minutes after voice empties). As a fallback,
        MCP ends it 12 hours after its planned end."""
        ev = await self.discord_event(guild, row)
        status = getattr(ev, "status", None) if ev is not None else None
        if ev is None:
            if now > rules.date_end(row, event["length_minutes"]):
                await self.finish(guild, event, row, now, status="done")
        elif status in (discord.EventStatus.completed, discord.EventStatus.cancelled):
            await self.finish(guild, event, row, now, status="done")
        elif now > rules.date_end(row, event["length_minutes"]) + timedelta(hours=12):
            try:
                await ev.end()
            except discord.HTTPException:
                pass
            await self.finish(guild, event, row, now, status="done")

    # ---- Discord scheduled events ---------------------------------------------------------------------------------
    async def discord_event(self, guild, row):
        if not row["discord_event_id"]:
            return None
        ev = guild.get_scheduled_event(row["discord_event_id"]) if hasattr(guild, "get_scheduled_event") else None
        if ev is not None:
            return ev
        try:
            return await guild.fetch_scheduled_event(row["discord_event_id"])
        except (discord.NotFound, AttributeError):
            return None
        except discord.HTTPException as exc:
            log.warning("Events: couldn't read Discord event %s: %s", row["discord_event_id"], exc)
            return None

    async def ensure_discord_event(self, guild, event, row, now: datetime) -> None:
        start = rules.date_start(row)
        voice = guild.get_channel(event["voice_channel_id"]) if event["voice_channel_id"] else None
        if row["discord_event_id"] or voice is None or start <= now + timedelta(minutes=1) \
                or not self.signup_open(event, row, now):
            return
        try:
            ev = await guild.create_scheduled_event(
                name=event["name"][:rules.NAME_MAX], start_time=start,
                end_time=start + timedelta(minutes=event["length_minutes"]),
                entity_type=discord.EntityType.voice, channel=voice,
                privacy_level=discord.PrivacyLevel.guild_only,
                description=(event["description"] or "")[:rules.DESCRIPTION_MAX],
                reason="MCP event planner")
        except discord.HTTPException as exc:
            log.warning("Events: couldn't create the Discord event for %s: %s", event["name"], exc)
            return
        await self.bot.db.update_event_date(row["id"], discord_event_id=ev.id)

    async def event_url(self, guild, row) -> Optional[str]:
        if not row["discord_event_id"]:
            return None
        return f"https://discord.com/events/{guild.id}/{row['discord_event_id']}"

    # ---- posts ------------------------------------------------------------------------------------------------------
    def planning(self, guild, event, row):
        cid = row["channel_id"] or event["planning_channel_id"]
        return guild.get_channel(cid) if cid else None

    def role_ping(self, guild, event) -> tuple[str, discord.AllowedMentions]:
        role = guild.get_role(event["ping_role_id"]) if event["ping_role_id"] else None
        if role is None:
            return "", NO_PINGS
        if role.is_default():
            return "@everyone", discord.AllowedMentions(everyone=True, users=False, roles=False)
        return role.mention, discord.AllowedMentions(roles=[role], users=False, everyone=False)

    async def send(self, channel, **kwargs):
        if channel is None:
            return None
        try:
            return await channel.send(**kwargs)
        except discord.HTTPException as exc:
            log.warning("Events: couldn't post in #%s: %s", getattr(channel, "name", "?"), exc)
            return None

    async def post_signup(self, guild, event, row) -> None:
        db = self.bot.db
        texts = await db.event_post_texts(event["id"])
        channel = self.planning(guild, event, row)
        ping, mentions = self.role_ping(guild, event)
        embed = signup_embed(guild, event, row, await db.signups(row["id"]), texts)
        message = await self.send(channel, content=ping or None, embed=embed,
                                  view=SignupView(self, await self.event_url(guild, row)), allowed_mentions=mentions)
        if message is not None:
            await db.update_event_date(row["id"], signup_message_id=message.id, channel_id=channel.id)

    async def remembered(self, guild, event) -> list:
        if not event["poll_remembered"]:
            return []
        settings = await self.bot.db.get_settings(guild.id)
        return rules.games_for_event(await self.bot.db.event_games(guild.id), event["tags"],
                                     settings["event_remember_plays"])

    async def post_suggestions(self, guild, event, row, now: datetime) -> None:
        db = self.bot.db
        texts = await db.event_post_texts(event["id"])
        channel = self.planning(guild, event, row)
        ping, mentions = self.role_ping(guild, event)
        embed = suggest_embed(guild, event, row, await db.suggestions(row["id"]), await self.remembered(guild, event),
                              texts)
        message = await self.send(channel, content=ping or None, embed=embed, view=SuggestView(self),
                                  allowed_mentions=mentions)
        if message is not None:
            await db.update_event_date(row["id"], suggest_message_id=message.id, channel_id=channel.id)

    async def edit_post(self, guild, row, message_id, **kwargs) -> None:
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None or not message_id:
            return
        try:
            await channel.get_partial_message(message_id).edit(**kwargs)
        except discord.NotFound:
            pass
        except discord.HTTPException as exc:
            log.warning("Events: couldn't edit post %s: %s", message_id, exc)

    async def refresh_posts(self, guild, event, row) -> None:
        """Bring the signup and suggestions posts up to date (list, times, state)."""
        db = self.bot.db
        row = await db.get_event_date(row["id"])
        texts = await db.event_post_texts(event["id"])
        closed = row["status"] != "scheduled"
        if row["signup_message_id"]:
            await self.edit_post(guild, row, row["signup_message_id"],
                                 embed=signup_embed(guild, event, row, await db.signups(row["id"]), texts),
                                 view=SignupView(self, await self.event_url(guild, row), closed=closed))
        if row["suggest_message_id"]:
            await self.edit_post(guild, row, row["suggest_message_id"],
                                 embed=suggest_embed(guild, event, row, await db.suggestions(row["id"]),
                                                     await self.remembered(guild, event), texts),
                                 view=SuggestView(self, closed=closed or bool(row["poll_message_id"])))

    async def send_reminders(self, guild, event, row, settings, now: datetime) -> None:
        db = self.bot.db
        start = rules.date_start(row)
        created = datetime.fromisoformat(row["created_at"])
        sent = {r["reminder_id"] for r in await db.reminders_sent(row["id"])}
        for rem in await db.event_reminders(event["id"]):
            if not rem["enabled"] or rem["id"] in sent:
                continue
            if not rules.reminder_due(start, rem["amount"], rem["unit"], now, created):
                continue
            if not await db.mark_reminder_sent(row["id"], rem["id"], iso(now)):
                continue
            message = await self.post_reminder(guild, event, row, bool(rem["final"]), settings)
            if message is not None:
                await db.set_reminder_message(row["id"], rem["id"], message.id)

    async def post_reminder(self, guild, event, row, final: bool, settings):
        db = self.bot.db
        signups = await db.signups(row["id"])
        texts = await db.event_post_texts(event["id"])
        embed = reminder_embed(guild, event, row, len(signups), final, texts, event["autostart_window"])
        channel = self.planning(guild, event, row)
        if not final:
            return await self.send(channel, embed=embed, allowed_mentions=NO_PINGS)
        tags = " ".join(f"<@{s['user_id']}>" for s in signups)[:1900]
        view = DelayView(self, settings["event_delay_short"], settings["event_delay_long"],
                         closed=bool(row["delay_minutes"]))
        return await self.send(channel, content=tags or None, embed=embed, view=view,
                               allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))

    # ---- the poll ---------------------------------------------------------------------------------------------------
    async def open_poll(self, guild, event, row, settings, now: datetime) -> None:
        db = self.bot.db
        start = rules.date_start(row)
        options = rules.poll_options(await self.remembered(guild, event), await db.suggestions(row["id"]),
                                     min(event["poll_answers"], settings["event_poll_answers"]),
                                     settings["event_remember_plays"], bool(event["poll_remembered"]))
        texts = await db.event_post_texts(event["id"])
        channel = self.planning(guild, event, row)
        if len(options) < 2:
            await db.update_event_date(row["id"], poll_closed=1)
            if options:
                await self.record_winner(guild, event, row, options[0].name, 0, 0, texts)
            await self.refresh_posts(guild, event, row)
            return
        poll = discord.Poll(question=poll_question(guild, event, row, texts),
                            duration=timedelta(hours=rules.poll_hours(now, rules.event_poll_ends(event, start))),
                            multiple=bool(event["poll_multi"]))
        for o in options:
            poll.add_answer(text=o.name)
        message = await self.send(channel, poll=poll, allowed_mentions=NO_PINGS)
        if message is None:
            await db.update_event_date(row["id"], poll_closed=1)
            return
        await db.update_event_date(row["id"], poll_message_id=message.id, channel_id=channel.id)
        await self.refresh_posts(guild, event, row)

    async def close_poll(self, guild, event, row, now: datetime) -> None:
        db = self.bot.db
        await db.update_event_date(row["id"], poll_closed=1)
        channel = guild.get_channel(row["channel_id"]) if row["channel_id"] else None
        if channel is None:
            return
        try:
            message = await channel.fetch_message(row["poll_message_id"])
            if message.poll is not None and not message.poll.is_finalized():
                try:
                    message = await message.end_poll()
                except discord.HTTPException:
                    pass
                message = await channel.fetch_message(row["poll_message_id"])
        except discord.HTTPException as exc:
            log.warning("Events: couldn't read the poll for %s: %s", event["name"], exc)
            return
        poll = message.poll
        answers = [(a.text, a.vote_count or 0) for a in (poll.answers if poll else [])]
        best = rules.pick_winner(answers)
        if best is None:
            return
        multiple = bool(getattr(poll, "multiple", False))
        total = sum(v for _t, v in answers)
        if multiple:
            total = await self.voter_count(poll, total)
        await self.record_winner(guild, event, row, best[0], best[1], total,
                                 await db.event_post_texts(event["id"]), multiple)

    async def voter_count(self, poll, fallback: int) -> int:
        """How many people voted on a poll that allows several picks: each answer's voters, counted once each.
        Falls back to the vote total if Discord won't list them."""
        voters: set[int] = set()
        try:
            for answer in poll.answers:
                if answer.vote_count:
                    async for user in answer.voters():
                        voters.add(user.id)
        except (discord.HTTPException, discord.ClientException) as exc:
            log.warning("Events: couldn't list poll voters: %s", exc)
            return fallback
        return len(voters) or fallback

    async def record_winner(self, guild, event, row, game: str, votes: int, total: int, texts,
                            multiple: bool = False) -> None:
        db = self.bot.db
        await db.update_event_date(row["id"], winner_game=game)
        day = rules.date_start(row).astimezone(grid.ZONE).date().isoformat()
        await db.add_game_play(guild.id, rules.game_key(game), game, day)
        row = await db.get_event_date(row["id"])
        await self.send(self.planning(guild, event, row), embed=winner_embed(guild, event, row, game, votes, total, texts, multiple),
                        allowed_mentions=NO_PINGS)

    # ---- start, cancel, finish --------------------------------------------------------------------------------------
    async def start_date(self, guild, event, row, now: datetime, actor=None) -> bool:
        db = self.bot.db
        if not await db.set_date_status(row["id"], "live", "scheduled"):
            return False
        await db.update_event_date(row["id"], started_at=iso(now))
        ev = await self.discord_event(guild, row)
        if ev is not None and ev.status == discord.EventStatus.scheduled:
            try:
                await ev.start(reason="MCP event planner: someone who signed up is here")
            except discord.HTTPException as exc:
                log.warning("Events: couldn't start the Discord event for %s: %s", event["name"], exc)
        await self.refresh_posts(guild, event, row)
        await self.close_delay_buttons(guild, row)
        return True

    async def cancel_date(self, guild, event, row, settings, now: datetime, reason: str = "",
                          status: str = "cancelled", announce: bool = True) -> bool:
        db = self.bot.db
        if not await db.set_date_status(row["id"], status, "scheduled"):
            return False
        await db.update_event_date(row["id"], ended_at=iso(now), note=reason[:200] or None)
        ev = await self.discord_event(guild, row)
        if ev is not None and ev.status == discord.EventStatus.scheduled:
            try:
                await ev.cancel(reason=f"MCP event planner: {reason or status}")
            except discord.HTTPException as exc:
                log.warning("Events: couldn't cancel the Discord event for %s: %s", event["name"], exc)
        if announce and status == "cancelled":
            first = datetime.fromisoformat(event["first_date"]).date()
            next_at = None if event["paused"] else rules.next_start(first, event["repeat"], event["start_time"],
                                                                     datetime.fromisoformat(row["starts_at"]))
            texts = await db.event_post_texts(event["id"])
            await self.send(self.planning(guild, event, row),
                            embed=cancel_embed(guild, event, row, next_at, texts, event["autostart_window"]),
                            allowed_mentions=NO_PINGS)
        await self.refresh_posts(guild, event, row)
        await self.close_delay_buttons(guild, row)
        return True

    async def finish(self, guild, event, row, now: datetime, status: str = "done", note: str = "") -> None:
        db = self.bot.db
        if not await db.set_date_status(row["id"], status, row["status"]):
            return
        await db.update_event_date(row["id"], ended_at=iso(now), note=note or row["note"])
        await self.refresh_posts(guild, event, row)
        await self.close_delay_buttons(guild, row)
        if row["started_at"] and event["reward_enabled"]:
            await self.reward(guild, event, await db.get_event_date(row["id"]), now)

    async def close_delay_buttons(self, guild, row) -> None:
        settings = await self.bot.db.get_settings(guild.id)
        finals = {r["id"] for r in await self.bot.db.event_reminders(row["event_id"]) if r["final"]}
        for sent in await self.bot.db.reminders_sent(row["id"]):
            if sent["message_id"]:
                if sent["reminder_id"] in finals:
                    await self.edit_post(guild, row, sent["message_id"],
                                         view=DelayView(self, settings["event_delay_short"], settings["event_delay_long"],
                                                        closed=True))

    async def reward(self, guild, event, row, now: datetime) -> int:
        """Attendance reward (built for later; off on every event for now): signed-up members who were in the voice
        channel at least `reward_minutes` between the start and the end get Energy and Cipher Shards."""
        db = self.bot.db
        if row["rewarded_at"]:
            return 0
        await db.update_event_date(row["id"], rewarded_at=iso(now))
        start = datetime.fromisoformat(row["started_at"])
        end = datetime.fromisoformat(row["ended_at"]) if row["ended_at"] else now
        minutes: dict[int, float] = {}
        for s in await db.voice_sessions_between(guild.id, iso(start), iso(end)):
            if s["channel_id"] != event["voice_channel_id"]:
                continue
            lo = max(start, datetime.fromisoformat(s["started_at"]))
            hi = min(end, datetime.fromisoformat(s["ended_at"] or s["last_seen"]))
            if hi > lo:
                minutes[s["user_id"]] = minutes.get(s["user_id"], 0) + (hi - lo).total_seconds() / 60
        paid = 0
        day = grid.local_day(now).isoformat()
        for s in await db.signups(row["id"]):
            if minutes.get(s["user_id"], 0) < event["reward_minutes"]:
                continue
            if event["reward_energy"]:
                await db.add_activity(guild.id, s["user_id"], event["voice_channel_id"], day,
                                      xp=event["reward_energy"], energy=event["reward_energy"])
            if event["reward_shards"]:
                await db.change_shards(guild.id, s["user_id"], event["reward_shards"], f"Event {event['name']}")
            paid += 1
        return paid

    # ---- buttons ----------------------------------------------------------------------------------------------------
    async def _date_for(self, interaction):
        db = self.bot.db
        row = await db.date_by_message(interaction.message.id)
        event = await db.get_event(row["event_id"]) if row else None
        return row, event

    async def toggle_signup(self, interaction: discord.Interaction) -> None:
        row, event = await self._date_for(interaction)
        if row is None or event is None or row["status"] != "scheduled":
            await interaction.response.send_message("Signups for this date are closed.", ephemeral=True)
            return
        db = self.bot.db
        if await db.add_signup(row["id"], interaction.user.id, "button"):
            start = rules.date_start(row)
            await interaction.response.send_message(
                f"✅ You're signed up for **{event['name']}**, {ts(start, 'F')} ({ts(start, 'R')}). "
                "Press Sign up again to drop out.", ephemeral=True)
        else:
            await db.remove_signup(row["id"], interaction.user.id)
            await interaction.response.send_message(f"You've dropped out of **{event['name']}**.", ephemeral=True)
        await self.refresh_posts(interaction.guild, event, row)

    async def open_suggest(self, interaction: discord.Interaction) -> None:
        row, event = await self._date_for(interaction)
        if row is None or event is None or row["status"] != "scheduled" or row["poll_message_id"]:
            await interaction.response.send_message("Suggestions are closed for this date.", ephemeral=True)
            return
        if await self.bot.db.suggestion_count(row["id"], interaction.user.id) >= rules.SUGGESTIONS_PER_MEMBER:
            await interaction.response.send_message(
                f"You've made {rules.SUGGESTIONS_PER_MEMBER} suggestions for this date already.", ephemeral=True)
            return
        await interaction.response.send_modal(SuggestModal(self, row["id"]))

    async def add_suggestion(self, interaction: discord.Interaction, date_id: int, text: str) -> None:
        from .. import namefilter
        db = self.bot.db
        row = await db.get_event_date(date_id)
        event = await db.get_event(row["event_id"]) if row else None
        name = rules.clean_game(text)
        if row is None or event is None or row["status"] != "scheduled" or row["poll_message_id"]:
            await interaction.response.send_message("Suggestions are closed for this date.", ephemeral=True)
            return
        if not rules.game_key(name):
            await interaction.response.send_message("That doesn't look like a game name.", ephemeral=True)
            return
        if namefilter.blocked_term(name):
            await interaction.response.send_message("That suggestion isn't allowed here. Try another game.",
                                                    ephemeral=True)
            return
        known = await db.get_event_game(interaction.guild_id, rules.game_key(name))
        shown = known["name"] if known else name
        for s in await db.suggestions(date_id):
            if s["game_key"] == rules.game_key(name):
                shown = s["name"]
                break
        if not await db.add_suggestion(date_id, interaction.user.id, rules.game_key(name), shown):
            await interaction.response.send_message(f"You've already suggested **{shown}**.", ephemeral=True)
            return
        await interaction.response.send_message(f"💡 Added **{shown}**. It goes on the poll when suggestions close.",
                                                ephemeral=True)
        await self.refresh_posts(interaction.guild, event, row)

    async def delay(self, interaction: discord.Interaction, long: bool) -> None:
        row, event = await self._date_for(interaction)
        db = self.bot.db
        settings = await db.get_settings(interaction.guild_id)
        now = utcnow()
        if row is None or event is None or row["status"] != "scheduled":
            await interaction.response.send_message("This date can't be delayed any more.", ephemeral=True)
            return
        signed = {s["user_id"] for s in await db.signups(row["id"])}
        admin = await is_admin(self.bot, interaction.user)
        if not admin and (settings["event_delay_who"] == "admins" or interaction.user.id not in signed):
            who = "admins" if settings["event_delay_who"] == "admins" else "people who signed up"
            await interaction.response.send_message(f"Only {who} can delay this event.", ephemeral=True)
            return
        minutes = settings["event_delay_long"] if long else settings["event_delay_short"]
        message = await self.apply_delay(interaction.guild, event, row, minutes, interaction.user, now)
        await interaction.response.send_message(message, ephemeral=True)

    async def apply_delay(self, guild, event, row, minutes: int, actor, now: datetime) -> str:
        db = self.bot.db
        if row["delay_minutes"]:
            return "This date was already delayed once."
        if rules.window_missed(rules.date_start(row), event["autostart_window"], now):
            return "It's too late to delay this date."
        await db.update_event_date(row["id"], delay_minutes=minutes, delayed_by=getattr(actor, "id", None))
        row = await db.get_event_date(row["id"])
        start = rules.date_start(row)
        ev = await self.discord_event(guild, row)
        if ev is not None and ev.status == discord.EventStatus.scheduled and start > now:
            try:
                await ev.edit(start_time=start, end_time=start + timedelta(minutes=event["length_minutes"]),
                              reason=f"MCP event planner: delayed {minutes} minutes")
            except discord.HTTPException as exc:
                log.warning("Events: couldn't move the Discord event for %s: %s", event["name"], exc)
        who = f"<@{actor.id}>" if actor is not None else "An admin"
        await self.send(self.planning(guild, event, row),
                        content=f"⏳ {who} delayed **{event['name']}** by {minutes} minutes. It now starts "
                                f"{ts(start, 't')} ({ts(start, 'R')}).", allowed_mentions=NO_PINGS)
        await self.refresh_posts(guild, event, row)
        await self.close_delay_buttons(guild, row)
        return f"Delayed by {minutes} minutes. It now starts {ts(start, 't')}."

    # ---- Discord event listeners ------------------------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_scheduled_event_user_add(self, ev, user) -> None:
        row = await self.bot.db.date_by_discord_event(ev.id)
        if row is None or row["status"] not in ("scheduled", "live") or getattr(user, "bot", False):
            return
        if await self.bot.db.add_signup(row["id"], user.id, "interested"):
            event = await self.bot.db.get_event(row["event_id"])
            if event is not None:
                await self.refresh_posts(ev.guild, event, row)

    @commands.Cog.listener()
    async def on_scheduled_event_user_remove(self, ev, user) -> None:
        row = await self.bot.db.date_by_discord_event(ev.id)
        if row is None or row["status"] != "scheduled":
            return
        if await self.bot.db.remove_signup(row["id"], user.id, "interested"):
            event = await self.bot.db.get_event(row["event_id"])
            if event is not None:
                await self.refresh_posts(ev.guild, event, row)

    @commands.Cog.listener()
    async def on_scheduled_event_update(self, before, after) -> None:
        """Someone started, ended or cancelled the event in Discord by hand: follow along."""
        row = await self.bot.db.date_by_discord_event(after.id)
        if row is None:
            return
        event = await self.bot.db.get_event(row["event_id"])
        if event is None:
            return
        now = utcnow()
        if after.status == discord.EventStatus.active and row["status"] == "scheduled":
            await self.start_date(after.guild, event, row, now)
        elif after.status == discord.EventStatus.completed and row["status"] in ("scheduled", "live"):
            await self.finish(after.guild, event, row, now, "done")
        elif after.status == discord.EventStatus.cancelled and row["status"] == "scheduled":
            await self.cancel_date(after.guild, event, row, await self.bot.db.get_settings(after.guild.id), now,
                                   reason="Cancelled in Discord", announce=False)

    # ---- for the admin page ---------------------------------------------------------------------------------------
    async def admin_action(self, guild, event_id: int, action: str, actor=None, now: Optional[datetime] = None) -> str:
        """Repost signup, start now, delay, skip or cancel the current date. Returns what happened."""
        db = self.bot.db
        now = now or utcnow()
        event = await db.get_event(event_id)
        if event is None:
            return "That event is gone."
        row = await db.open_event_date(event_id)
        settings = await db.get_settings(guild.id)
        if action == "setup":
            if row is not None:
                return "This event already has a date set up."
            row = await self.next_date(guild, event, now)
            return "Next date set up." if row else "This event has no more dates."
        if row is None:
            return "This event has no date set up right now."
        if action == "repost":
            await self.post_signup(guild, event, row)
            return "Signup posted again."
        if action == "start":
            return "Started." if await self.start_date(guild, event, row, now, actor) else "It's already live."
        if action in ("delay_short", "delay_long"):
            minutes = settings["event_delay_long"] if action == "delay_long" else settings["event_delay_short"]
            return await self.apply_delay(guild, event, row, minutes, actor, now)
        if action == "skip":
            done = await self.cancel_date(guild, event, row, settings, now, reason="Skipped", status="skipped",
                                          announce=False)
            return "Date skipped. The next one is set up within a minute." if done else "Only a scheduled date can be skipped."
        if action == "cancel":
            done = await self.cancel_date(guild, event, row, settings, now, reason="Cancelled by an admin")
            return "Date cancelled." if done else "Only a scheduled date can be cancelled."
        if action == "end":
            ev = await self.discord_event(guild, row)
            if ev is not None and ev.status == discord.EventStatus.active:
                try:
                    await ev.end()
                except discord.HTTPException:
                    pass
            await self.finish(guild, event, row, now, "done")
            return "Ended."
        return "Unknown action."

    async def event_changed(self, guild, event_id: int, now: Optional[datetime] = None) -> None:
        """After an edit on the page: move the open date to the new time, update its Discord event and posts."""
        db = self.bot.db
        now = now or utcnow()
        event = await db.get_event(event_id)
        row = await db.open_event_date(event_id)
        if event is None or row is None or row["status"] != "scheduled":
            return
        first = datetime.fromisoformat(event["first_date"]).date()
        start = rules.next_start(first, event["repeat"], event["start_time"], now - LATE_SETUP)
        if start is None:
            await self.cancel_date(guild, event, row, await db.get_settings(guild.id), now, reason="Event changed",
                                   status="skipped", announce=False)
            return
        if iso(start) != row["starts_at"]:
            await db.update_event_date(row["id"], starts_at=iso(start), delay_minutes=0)
        row = await db.get_event_date(row["id"])
        ev = await self.discord_event(guild, row)
        begin = rules.date_start(row)
        voice = guild.get_channel(event["voice_channel_id"]) if event["voice_channel_id"] else None
        if ev is not None and ev.status == discord.EventStatus.scheduled and begin > now:
            kwargs = dict(name=event["name"][:rules.NAME_MAX], description=(event["description"] or "")[:rules.DESCRIPTION_MAX],
                          start_time=begin, end_time=begin + timedelta(minutes=event["length_minutes"]))
            if voice is not None:
                kwargs.update(channel=voice, entity_type=discord.EntityType.voice)
            try:
                await ev.edit(**kwargs, reason="MCP event planner: event edited")
            except discord.HTTPException as exc:
                log.warning("Events: couldn't update the Discord event for %s: %s", event["name"], exc)
        elif ev is None:
            await self.ensure_discord_event(guild, event, row, now)
        await self.refresh_posts(guild, event, row)

    async def delete_event(self, guild, event_id: int) -> None:
        """Cancel the open date's Discord event, then delete the event and its history."""
        db = self.bot.db
        row = await db.open_event_date(event_id)
        if row is not None:
            ev = await self.discord_event(guild, row)
            if ev is not None:
                try:
                    if ev.status == discord.EventStatus.scheduled:
                        await ev.delete(reason="MCP event planner: event deleted")
                except discord.HTTPException:
                    pass
            await db.update_event_date(row["id"], status="cancelled")
            await self.refresh_posts(guild, await db.get_event(event_id), row)
        await db.delete_event(event_id)


async def setup(bot):
    await bot.add_cog(Events(bot))
