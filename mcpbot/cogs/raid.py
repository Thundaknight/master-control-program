"""Firewall Breach: a scheduled raid on one shared boss, in three roles.

Button presses only change the database (under a lock per server); `tick` then makes Discord match: it opens and
closes questions, posts breakout alerts, and pays and reports a raid that has ended. It runs every 10 seconds,
after each press and at the second a breakout alert is due or runs out, and everything it needs is stored, so a restart carries on where the raid was.

Every button's custom_id is "mcp:raid:<action>:<id>[:<value>]", handled in on_interaction, so posts keep working after
a restart. Gemini writes questions, cipher words and charge phrases ahead of time in the background, and the built-in
lists fill in, so a slow reply never holds the game up. Rules live in ../raid.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time as clock
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import discord
from discord.ext import commands, tasks

from .. import decrypt, grid, rankbonus, trivia
from .. import raid as rules
from ..common import NO_PINGS, post_embed
from ..namefilter import TermLists
from ..telemetry import gemini_text
from . import gamechannel
from .activity import channel_ids

log = logging.getLogger("mcp")

PREFIX = "mcp:raid:"
GAME = "Firewall Breach"
COLOUR = 0x00F0FF
FIGHT_COLOUR = 0xFF5A1F
ALERT_COLOUR = 0xFF2E88
DONE_COLOUR = 0x00FF88
OFF_COLOUR = 0x3A3F55
GEMINI_REST = timedelta(minutes=10)       # after Gemini fails, the built-in lists cover for this long
CHORES_SECONDS = 60
DATA = Path(__file__).parent.parent / "data"
PICTURE_HOURS = 12                        # Discord's links to an uploaded picture stop working after about a day


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def when(text: str) -> datetime:
    return datetime.fromisoformat(text)


def pay_of(settings) -> rules.Pay:
    return rules.Pay(settings["raid_pay_min"], settings["raid_pay_base"], settings["raid_pay_pool"],
                     settings["raid_pay_synergy"], settings["raid_pay_finisher"], settings["raid_loss_pct"])


def crossed_of(row) -> set[int]:
    return {int(i) for i in row["crossed"].split(",") if i}


def button(label: str, action: str, *ids, style=discord.ButtonStyle.primary, emoji=None, disabled=False,
           row: Optional[int] = None) -> discord.ui.Button:
    return discord.ui.Button(label=label[:80], emoji=emoji, style=style, disabled=disabled, row=row,
                             custom_id=PREFIX + ":".join([action, *map(str, ids)]))


def view_of(*buttons) -> discord.ui.View:
    # Presses arrive in on_interaction, so the view only carries the buttons.
    view = discord.ui.View(timeout=900)
    for b in buttons:
        view.add_item(b)
    return view


def parse_id(custom_id: str) -> Optional[tuple[str, int, str]]:
    """"mcp:raid:ans:12:3" -> ("ans", 12, "3")."""
    if not custom_id.startswith(PREFIX):
        return None
    action, _, rest = custom_id[len(PREFIX):].partition(":")
    ident, _, value = rest.partition(":")
    return (action, int(ident), value) if ident.isdigit() else None


# ---- posts ----------------------------------------------------------------------------------------------------
def picture_name(raid, settings) -> str:
    """The boss picture for the raid post, or "" when it's switched off."""
    if not settings["raid_picture"]:
        return ""
    pct = 100 if raid["status"] == "signup" else rules.percent(raid["hp"], raid["max_hp"])
    return f"raid-{rules.picture_stage(pct)}.jpg"


def can_attach(channel) -> bool:
    guild = getattr(channel, "guild", None)
    return guild is None or channel.permissions_for(guild.me).attach_files


def picture_url(message) -> Optional[str]:
    embeds = getattr(message, "embeds", None)
    return embeds[0].image.url if embeds and embeds[0].image else None


def signup_embed(raid, teams: dict[str, int], settings) -> discord.Embed:
    paid = bool(settings["raid_payouts"])
    return post_embed("raid", settings["post_raid"], {
        "boss": settings["raid_boss_name"], "teams": rules.teams_text(teams), "players": sum(teams.values()),
        "starts": grid.discord_ts(when(raid["signup_ends"]), "R"), "start_time": grid.discord_ts(when(raid["signup_ends"])),
        "length": rules.length_text(raid["fight_minutes"]), "min_players": settings["raid_min_players"],
        "rewards": rules.rewards_text(pay_of(settings)) if paid else "",
        "rank_bonus": rankbonus.phrase("raid", rankbonus.span(settings, "raid")) if paid else ""}, COLOUR)


def fight_embed(raid, teams: dict[str, int], settings) -> discord.Embed:
    minutes = rules.question_minutes(raid["capacitor"], settings["raid_slow_minutes"], settings["raid_fast_minutes"])
    hp_pct = rules.percent(raid["hp"], raid["max_hp"])
    if raid["status"] == "breakout":
        state = ("🚨 **Breakout!** The Firewall is escaping into other channels. Anyone can press **Block Breakout** "
                 f"there. It ends {grid.discord_ts(when(raid['breakout_ends']), 'R')}.")
        upcoming = "After the breakout"
    else:
        state = "Scan the question, answer it, and keep the Capacitor charged."
        upcoming = (grid.discord_ts(when(raid["timer_from"]) + timedelta(minutes=minutes), "R") if raid["timer_from"]
                    else "The queue is full")
    return post_embed("raid_fight", settings["post_raid_fight"], {
        "boss": settings["raid_boss_name"], "state": state, "hp": f"{raid['hp']:,}", "max_hp": f"{raid['max_hp']:,}",
        "hp_pct": hp_pct, "hp_bar": rules.bar(hp_pct), "capacitor": raid["capacitor"],
        "capacitor_bar": rules.bar(raid["capacitor"]), "interval": rules.minutes_text(minutes),
        "queue": raid["queued"], "next": upcoming, "teams": rules.teams_text(teams),
        "ends": grid.discord_ts(when(raid["ends_at"]), "R")}, FIGHT_COLOUR)


def ended_embed(raid, settings) -> discord.Embed:
    text = {"won": "The Firewall is down. The raid is over.", "lost": "Time ran out. The raid is over.",
            "cancelled": "This raid was called off."}[raid["status"]]
    return discord.Embed(title=f"🧱 {settings['raid_boss_name']}", description=text, colour=OFF_COLOUR)


def join_buttons(raid, teams: dict[str, int]) -> list[discord.ui.Button]:
    return [button(f"{rules.ROLE_NAMES[r]} ({teams.get(r, 0)})", "join", raid["id"], r, emoji=rules.ROLE_EMOJI[r], row=0)
            for r in rules.ROLES]


def charge_button(raid_id: int, row: int) -> discord.ui.Button:
    return button("Charge", "charge", raid_id, emoji="🔋", style=discord.ButtonStyle.success, row=row)


def question_embed(row, settings) -> discord.Embed:
    q = trivia.Question.from_dict(json.loads(row["question"]))
    title = f"🧱 Question {row['n']}"
    if row["status"] == "done":
        text = f"**{q.text}**\n\n**{rules.LETTERS[q.answer]}. {q.choices[q.answer]}**"
        who = f"\n\n<@{row['solved_by']}> broke through for **{row['dealt']}** damage." if row["solved_by"] else \
            "\n\nThe raid ended before anyone answered."
        return discord.Embed(title=title, description=text + who, colour=DONE_COLOUR if row["solved_by"] else OFF_COLOUR)
    crossed = crossed_of(row)
    lines = [f"~~**{rules.LETTERS[i]}.** {c}~~" if i in crossed else f"**{rules.LETTERS[i]}.** {c}"
             for i, c in enumerate(q.choices)]
    damage = rules.question_damage(settings, len(crossed), bool(row["scans"]))
    intel = (f"🛰️ Scanned. A wrong answer drains {settings['raid_drain_scanned']}% of the Capacitor." if row["scans"]
             else f"🛰️ Nobody has scanned this yet. A wrong answer drains {settings['raid_drain_blind']}% of the Capacitor.")
    return discord.Embed(title=title, colour=trivia_colour(row), description="\n".join(
        [f"**{q.text}**", "", *lines, "", f"💥 A right answer deals **{damage}** damage.", intel]))


def trivia_colour(row) -> int:
    return 0x7A5CFF if row["scans"] else 0xFFB000


def question_view(row) -> Optional[discord.ui.View]:
    if row["status"] == "done":
        return None
    q, crossed = trivia.Question.from_dict(json.loads(row["question"])), crossed_of(row)
    return view_of(*(button(f"{rules.LETTERS[i]} · {c}", "ans", row["id"], i, disabled=i in crossed, row=i // 2)
                     for i, c in enumerate(q.choices)),
                   button("Scan", "scan", row["id"], emoji="🛰️", style=discord.ButtonStyle.secondary, row=2),
                   charge_button(row["raid_id"], 2))


def alert_embed(row, settings) -> discord.Embed:
    boss = settings["raid_boss_name"]
    if row["status"] == "blocked":
        return discord.Embed(title="🛡️ Breakout blocked", description=f"<@{row['blocked_by']}> held the line.",
                             colour=DONE_COLOUR)
    return discord.Embed(
        title="🚨 Firewall breakout", colour=ALERT_COLOUR,
        description=f"{boss} is escaping through this channel! Anyone can press **Block Breakout**. It gets through "
                    f"{grid.discord_ts(when(row['expires_at']), 'R')}.")


def alert_view(row) -> Optional[discord.ui.View]:
    return view_of(button("Block Breakout", "block", row["id"], emoji="🛡️", style=discord.ButtonStyle.danger)) \
        if row["status"] == "up" else None


def report_embed(raid, players, paid: dict[int, int], settings, answered: int, alerts) -> discord.Embed:
    """The After-Action Report."""
    won, boss = raid["status"] == "won", settings["raid_boss_name"]
    joined = sum(1 for p in players if p["role"])
    if won:
        text = f"**{boss}** is down."
    else:
        text = (f"**The Grid thanks you for your service.**\n{boss} held with "
                f"{rules.percent(raid['hp'], raid['max_hp'])}% of its HP left.")
        if settings["raid_payouts"] and paid:
            text += f" {rules.share_text(settings['raid_loss_pct'])} paid."
    text += f"\n\n{joined} player{'s' if joined != 1 else ''} answered {answered} question{'s' if answered != 1 else ''}."
    if raid["synergy"]:
        text += " The teams ended close to equal, so everyone who took part gets the **Synergy bonus**." \
            if settings["raid_payouts"] and settings["raid_pay_synergy"] else " The teams ended close to equal."
    embed = discord.Embed(title="🏆 Firewall breached" if won else "🧱 The Firewall held", description=text,
                          colour=DONE_COLOUR if won else OFF_COLOUR)
    tops = (("damage", "⚔️ Most damage", "{:,}"), ("scans", "🛰️ Most ciphers solved", "{}"),
            ("restored", "🔋 Most Capacitor restored", "{}%"), ("typed", "⌨️ Most phrases typed", "{}"),
            ("blocks", "🛡️ Most breakouts blocked", "{}"))
    for key, name, shape in tops:
        best = rules.leader(players, key)
        if best:
            embed.add_field(name=name, value=f"<@{best[0]}> ({shape.format(best[1])})", inline=True)
    if won and raid["finisher_id"]:
        embed.add_field(name="💥 Finishing blow", value=f"<@{raid['finisher_id']}>", inline=True)
    done = [a for a in alerts if a["status"] in ("blocked", "missed")]
    if done:
        embed.add_field(name="🚨 Breakout", inline=True,
                        value=f"{sum(a['status'] == 'blocked' for a in done)} of {len(done)} blocked")
    if paid:
        ranked = sorted(paid.items(), key=lambda x: (-x[1], x[0]))
        lines = [f"<@{uid}> **{amount}**" for uid, amount in ranked[:30]]
        if len(ranked) > 30:
            lines.append(f"and {len(ranked) - 30} more")
        embed.add_field(name="Cipher Shards", value=" · ".join(lines)[:1024], inline=False)
    return embed


class CipherModal(discord.ui.Modal, title="Solve the cipher"):
    def __init__(self, cog: "FirewallBreach", question_id: int):
        super().__init__()
        self.cog, self.question_id = cog, question_id
        self.answer = discord.ui.TextInput(label="Hidden word", min_length=1, max_length=40)
        self.add_item(self.answer)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.solve_cipher(interaction, self.question_id, self.answer.value)


class FirewallBreach(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.state_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)    # held for database work only
        self.step_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)     # one tick at a time
        self.channels: dict[int, int] = {}            # server -> the running raid's channel, for on_message
        self.shown: dict[tuple[str, int], str] = {}   # what each post showed last, so unchanged ones aren't edited
        self.pictures: dict[tuple[str, int], tuple[str, Optional[str], float]] = {}     # (file, Discord's link, uploaded)
        self.filling: dict[int, asyncio.Task] = {}
        self.gemini_rest: dict[int, datetime] = {}
        self.chores_at: dict[int, float] = {}
        self.alert_next: dict[int, datetime] = {}     # server -> when its breakout next needs a tick
        self.rng = random.Random()

    async def cog_load(self) -> None:
        self.loop.start()
        self.alert_clock.start()

    async def cog_unload(self) -> None:
        self.loop.cancel()
        self.alert_clock.cancel()
        for task in self.filling.values():
            task.cancel()

    @tasks.loop(seconds=10)
    async def loop(self) -> None:
        for guild in list(self.bot.guilds):
            await self.safe_tick(guild)

    # An alert is only up for seconds, so the 10-second loop alone would post and delete them noticeably late.
    @tasks.loop(seconds=1)
    async def alert_clock(self) -> None:
        now = utcnow()
        due = [g for g in list(self.bot.guilds) if g.id in self.alert_next and now >= self.alert_next[g.id]]
        for guild in due:
            del self.alert_next[guild.id]
        await asyncio.gather(*(self.safe_tick(g) for g in due))

    async def safe_tick(self, guild: discord.Guild) -> None:
        try:
            await self.tick(guild)
        except Exception:
            log.exception("%s: tick failed in %s", GAME, guild.id)

    @alert_clock.before_loop
    @loop.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def tick(self, guild: discord.Guild, now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        async with self.step_locks[guild.id]:
            settings = await self.bot.db.get_settings(guild.id)
            await self.run_schedule(guild, settings, now)
            raid = await self.bot.db.active_raid(guild.id)
            while raid is not None:
                before = raid["status"]
                await {"signup": self.step_signup, "fight": self.step_fight, "breakout": self.step_breakout}.get(
                    before, self.settle)(guild, settings, raid, now)
                raid = await self.bot.db.active_raid(guild.id)
                if raid is None or raid["status"] == before:
                    break
            if raid is not None and raid["status"] in rules.RUNNING:
                self.channels[guild.id] = raid["channel_id"]
                await self.show_status(guild, settings, raid)
                self.keep_stocked(guild, raid, now)
            else:
                self.channels.pop(guild.id, None)
            if clock.monotonic() - self.chores_at.get(guild.id, -CHORES_SECONDS) >= CHORES_SECONDS:
                self.chores_at[guild.id] = clock.monotonic()
                await self.remove_roles(guild)
                await gamechannel.sweep(guild, self.bot.db, "raids", GAME)

    # ---- posting --------------------------------------------------------------------------------------
    async def send(self, channel, **kwargs):
        """Send, or None when Discord refuses."""
        if channel is None:
            return None
        try:
            return await channel.send(**{"allowed_mentions": NO_PINGS, **kwargs})
        except discord.HTTPException as exc:
            log.warning("%s: couldn't post in #%s: %s", GAME, getattr(channel, "name", "?"), exc)
            return None

    async def show(self, key: tuple[str, int], channel, message_id: int, embed: discord.Embed, view,
                   picture: Optional[str] = None) -> None:
        """Edit a post, only when it changed. `picture` is its file in data/, "" to take the picture off, or None for a
        post that never has one."""
        looks = json.dumps([embed.to_dict(), view.to_components() if view is not None else None, picture], default=str)
        if channel is None or self.shown.get(key) == looks:
            return
        self.shown[key] = looks
        extra = {}
        if picture is not None:
            # The uploaded picture is pointed at again until it changes, so an edit doesn't make it reload.
            name, url, at = self.pictures.get(key, ("", None, 0.0))
            if picture and name == picture and url and clock.monotonic() - at < PICTURE_HOURS * 3600:
                embed.set_image(url=url)
            else:
                extra["attachments"] = [discord.File(DATA / picture)] if picture else []
                if picture:
                    embed.set_image(url=f"attachment://{picture}")
        try:
            message = await channel.get_partial_message(message_id).edit(embed=embed, view=view, **extra)
            if "attachments" in extra:
                self.pictures[key] = (picture, picture_url(message), clock.monotonic())
        except discord.NotFound:
            pass
        except discord.HTTPException as exc:
            self.shown.pop(key, None)
            log.warning("%s: couldn't edit a post: %s", GAME, exc)

    def announce_channel(self, guild, settings, raid):
        channel = gamechannel.announce_channel(guild, settings, "raid")
        if channel is None or (not raid["temp_channel"] and not settings["raid_announce_channel_id"]):
            own = guild.get_channel(raid["channel_id"]) if raid["channel_id"] and not raid["temp_channel"] else None
            return own or channel
        return channel

    async def show_status(self, guild, settings, raid) -> None:
        channel = guild.get_channel(raid["channel_id"])
        if channel is None:
            return
        teams = await self.bot.db.raid_teams(raid["id"])
        if raid["status"] == "signup":
            embed, view = signup_embed(raid, teams, settings), view_of(*join_buttons(raid, teams))
        else:
            embed = fight_embed(raid, teams, settings)
            late = join_buttons(raid, teams) if self.can_join_late(settings, raid) else []
            view = view_of(*late, charge_button(raid["id"], 1))
        picture = picture_name(raid, settings) if can_attach(channel) else ""
        key = ("status", raid["id"])
        if raid["message_id"]:
            await self.show(key, channel, raid["message_id"], embed, view, picture)
            return
        extra = {}
        if picture:
            embed.set_image(url=f"attachment://{picture}")
            extra["file"] = discord.File(DATA / picture)
        message = await self.send(channel, embed=embed, view=view, **extra)
        if message is None:
            return
        self.pictures[key] = (picture, picture_url(message), clock.monotonic())
        await self.bot.db.update_raid(raid["id"], message_id=message.id)
        try:
            await message.pin()
        except discord.HTTPException as exc:
            log.info("%s: couldn't pin the raid post: %s", GAME, exc)

    async def show_questions(self, guild, settings, raid) -> None:
        """Post the open question and update any whose post is behind."""
        db, channel = self.bot.db, guild.get_channel(raid["channel_id"])
        if channel is None:
            return
        for row in await db.raid_questions(raid["id"], "done"):
            if not row["shown"]:
                if row["message_id"]:
                    await self.show(("q", row["id"]), channel, row["message_id"], question_embed(row, settings), None)
                await db.update_raid_question(row["id"], shown=1)
                self.shown.pop(("q", row["id"]), None)
        for row in await db.raid_questions(raid["id"], "open"):
            embed, view = question_embed(row, settings), question_view(row)
            if row["message_id"]:
                await self.show(("q", row["id"]), channel, row["message_id"], embed, view)
                continue
            message = await self.send(channel, embed=embed, view=view)
            if message is not None:
                await db.update_raid_question(row["id"], message_id=message.id)

    # ---- schedule and sign-up -------------------------------------------------------------------------
    async def run_schedule(self, guild, settings, now: datetime) -> None:
        db = self.bot.db
        for raid in await db.scheduled_raids(guild.id):
            opens = when(raid["signup_at"])
            if now < opens:
                if settings["raid_enabled"] and settings["raid_announce"] and not raid["announced"] \
                        and now >= opens - timedelta(hours=settings["raid_announce_hours"]):
                    await db.update_raid(raid["id"], announced=1)
                    await self.announce(guild, settings, "🧱 A raid is coming", (
                        f"**{settings['raid_boss_name']}** was spotted on the edge of the Grid. Sign-up opens "
                        f"{grid.discord_ts(opens, 'F')} ({grid.discord_ts(opens, 'R')})."))
                continue
            if not settings["raid_enabled"]:
                await self.drop(raid, "Firewall Breach was off", now)
            elif now - opens > timedelta(hours=rules.MISSED_HOURS):
                await self.drop(raid, "MCP was offline when sign-up was due", now)
            elif await db.active_raid(guild.id) is None:
                await self.open_signup(guild, settings, raid, now)

    async def drop(self, raid, why: str, now: datetime) -> None:
        """Call off a raid that never opened."""
        log.info("%s: raid %s called off: %s", GAME, raid["id"], why)
        await self.bot.db.move_raid(raid["id"], "scheduled", "cancelled", settled=1, note=why, ended_at=iso(now))

    async def announce(self, guild, settings, title: str, text: str) -> None:
        role = guild.get_role(settings["raid_ping_role_id"]) if settings["raid_ping_role_id"] else None
        await self.send(gamechannel.announce_channel(guild, settings, "raid"), content=role.mention if role else None,
                        embed=discord.Embed(title=title, description=text, colour=COLOUR),
                        allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=[role] if role else False))

    async def open_signup(self, guild, settings, raid, now: datetime) -> bool:
        db = self.bot.db
        channel, temp = await gamechannel.open_channel(guild, settings, "raid", "firewall-breach")
        if channel is None:
            await self.drop(raid, "There was no channel to post in", now)
            return False
        # Opening late (a restart, another raid still running) gives the full sign-up time from now.
        opened = when(raid["signup_at"])
        if now - opened > timedelta(minutes=5):
            opened = now
        if not await db.move_raid(raid["id"], "scheduled", "signup", channel_id=channel.id, temp_channel=int(temp),
                                  signup_ends=iso(opened + timedelta(minutes=raid["signup_minutes"]))):
            if temp:
                await gamechannel.remove(guild, channel.id, GAME)
            return False
        if settings["raid_announce"]:
            await self.announce(guild, settings, "🧱 Raid sign-up is open", (
                f"**{settings['raid_boss_name']}** has sealed off a sector. Pick your role in <#{channel.id}>."))
        return True

    async def step_signup(self, guild, settings, raid, now: datetime) -> None:
        if now >= when(raid["signup_ends"]):
            await self.begin_fight(guild, settings, raid, now)

    async def begin_fight(self, guild, settings, raid, now: datetime, force: bool = False) -> None:
        db = self.bot.db
        async with self.state_locks[guild.id]:
            players = sum((await db.raid_teams(raid["id"])).values())
            enough = players >= (1 if force else settings["raid_min_players"])
            if enough:
                hp = rules.boss_hp(settings["raid_base_hp"], settings["raid_player_hp"], players)
                await db.move_raid(raid["id"], "signup", "fight", hp=hp, max_hp=hp, capacitor=settings["raid_cap_start"],
                                   queued=1, timer_from=iso(now), fight_at=iso(now),
                                   ends_at=iso(now + timedelta(minutes=raid["fight_minutes"])))
            elif not raid["extended"]:
                ends = now + timedelta(minutes=raid["signup_minutes"])
                await db.update_raid(raid["id"], extended=1, signup_ends=iso(ends))
            else:
                await db.move_raid(raid["id"], "signup", "cancelled", note="Not enough players signed up",
                                   ended_at=iso(now))
        channel = guild.get_channel(raid["channel_id"])
        if enough:
            await self.send(channel, embed=discord.Embed(
                title="⚔️ The fight begins", colour=FIGHT_COLOUR,
                description=f"**{settings['raid_boss_name']}** has **{hp:,} HP** and you have "
                            f"{rules.length_text(raid['fight_minutes'])}. The first question is up."))
        elif not raid["extended"]:
            await self.send(channel, embed=discord.Embed(
                title="⏳ Sign-up extended", colour=COLOUR,
                description=f"The raid needs at least {settings['raid_min_players']} players and has {players}. "
                            f"Sign-up now closes {grid.discord_ts(ends, 'R')}."))

    def can_join_late(self, settings, raid) -> bool:
        return bool(settings["raid_late_join"]) and raid["status"] == "fight" and not raid["breakout_done"]

    # ---- the fight ------------------------------------------------------------------------------------
    async def step_fight(self, guild, settings, raid, now: datetime) -> None:
        db = self.bot.db
        if now >= when(raid["ends_at"]):
            async with self.state_locks[guild.id]:
                await db.move_raid(raid["id"], "fight", "lost", ended_at=iso(now))
            return
        async with self.state_locks[guild.id]:
            raid = await db.get_raid(raid["id"])
            if raid["status"] != "fight":
                return
            minutes = rules.question_minutes(raid["capacitor"], settings["raid_slow_minutes"],
                                             settings["raid_fast_minutes"])
            limit = settings["raid_queue"]
            timer, queued = rules.advance_queue(when(raid["timer_from"]) if raid["timer_from"] else None,
                                                raid["queued"], limit, minutes, now)
            if queued and not await db.raid_questions(raid["id"], "open"):
                await self.open_question(guild.id, raid["id"], now)
                queued -= 1
                timer = timer or now
            if (queued, iso(timer) if timer else None) != (raid["queued"], raid["timer_from"]):
                await db.update_raid(raid["id"], queued=queued, timer_from=iso(timer) if timer else None)
        await self.show_questions(guild, settings, raid)

    async def open_question(self, guild_id: int, raid_id: int, now: datetime) -> None:
        db = self.bot.db
        stock = await db.raid_questions(raid_id, "stock")
        if stock:
            question_id = stock[0]["id"]
        else:
            asked, words = await self.used(guild_id)
            picked, _ = trivia.choose([], trivia.load_builtin(self.rng), asked, 1, self.rng)
            question_id = await self.add_question(raid_id, picked[0], self.builtin_word(words), "builtin")
        await db.open_raid_question(raid_id, question_id, iso(now))

    async def add_question(self, raid_id: int, question: trivia.Question, word: tuple[str, str], source: str) -> int:
        return await self.bot.db.add_raid_question(
            raid_id, json.dumps(question.to_dict(), ensure_ascii=False),
            json.dumps(rules.make_cipher(*word, self.rng), ensure_ascii=False),
            rules.pick_intel(question, self.rng), source)

    async def used(self, guild_id: int) -> tuple[set[str], set[str]]:
        """(keys of trivia questions, cipher words) that were asked lately, in raids or Grid Trivia."""
        rows = await self.bot.db.recent_raid_questions(guild_id)
        asked = {trivia.key(json.loads(r["question"])["q"]) for r in rows}
        for row in await self.bot.db.recent_trivia(guild_id, trivia.REPEAT_ROUNDS):
            asked |= {trivia.key(q.text) for q in trivia.load(row["questions"])}
        return asked, {json.loads(r["cipher"])["word"] for r in rows}

    def builtin_word(self, used: set[str]) -> tuple[str, str]:
        words = [(w, clue or "") for w, clue in decrypt.load_words()]
        return self.rng.choice([w for w in words if w[0] not in used] or words)

    # ---- writing ahead --------------------------------------------------------------------------------
    def keep_stocked(self, guild, raid, now: datetime) -> None:
        task = self.filling.get(guild.id)
        if (task is not None and not task.done()) or now < self.gemini_rest.get(guild.id, now):
            return
        self.filling[guild.id] = asyncio.create_task(self._fill(guild.id, raid["id"], now))

    async def _fill(self, guild_id: int, raid_id: int, now: datetime) -> None:
        try:
            await self.fill(guild_id, raid_id, now)
        except Exception:
            self.gemini_rest[guild_id] = now + GEMINI_REST
            log.exception("%s: couldn't prepare questions", GAME)

    async def fill(self, guild_id: int, raid_id: int, now: datetime) -> int:
        """Ask Gemini for a few more questions, cipher words and phrases when stock is low. Returns how many
        questions were added."""
        db = self.bot.db
        if len(await db.raid_questions(raid_id, "stock")) >= rules.STOCK_LOW:
            return 0
        asked, used_words = await self.used(guild_id)
        rows = await db.recent_raid_questions(guild_id, 40)
        text = await gemini_text(trivia.prompt(rules.BATCH, trivia.pick_categories(rules.BATCH, self.rng),
                                               [json.loads(r["question"])["q"] for r in rows]),
                                 server_id=guild_id, temperature=1.0, label=GAME)
        questions = [q for q in trivia.parse_ai(text, self.rng) if trivia.key(q.text) not in asked]
        if not questions:
            self.gemini_rest[guild_id] = now + GEMINI_REST
            return 0
        extras = await gemini_text(rules.extras_prompt(rules.BATCH, 3, sorted(used_words)), server_id=guild_id,
                                   temperature=1.0, label=GAME)
        lists = await self.term_lists(guild_id)
        words, phrases = rules.parse_extras(extras, lists)
        words = [w for w in dict(words).items() if w[0] not in used_words]
        added = 0
        for q in questions:
            if trivia.key(q.text) in asked:
                continue
            asked.add(trivia.key(q.text))
            word = words.pop() if words else self.builtin_word(used_words)
            used_words.add(word[0])
            await self.add_question(raid_id, q, word, "gemini")
            added += 1
        if phrases:
            async with self.state_locks[guild_id]:
                raid = await db.get_raid(raid_id)
                await db.update_raid(raid_id, phrases=json.dumps((json.loads(raid["phrases"]) + phrases)[-30:]))
        return added

    async def term_lists(self, guild_id: int) -> TermLists:
        terms = await self.bot.db.filter_terms(guild_id)
        return TermLists({t["term"] for t in terms if t["list"] == "block"},
                         {t["term"] for t in terms if t["list"] == "allow"})

    # ---- presses --------------------------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type != discord.InteractionType.component or interaction.guild is None:
            return
        parsed = parse_id(str((interaction.data or {}).get("custom_id", "")))
        if parsed is not None:
            await self.press(interaction, *parsed)

    async def press(self, interaction, action: str, ident: int, value: str = "", now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        if action in ("join", "sure"):
            await self.join(interaction, ident, value, now, sure=action == "sure")
        elif action == "ans" and value.isdigit():
            await self.answer(interaction, ident, int(value), now)
        elif action == "scan":
            await self.scan(interaction, ident)
        elif action == "solve":
            await self.open_cipher(interaction, ident, now)
        elif action == "charge":
            await self.charge(interaction, ident, now)
        elif action == "block":
            await self.block(interaction, ident, now)

    @staticmethod
    async def tell(interaction, text: str, view=None) -> None:
        extra = {"view": view} if view is not None else {}
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=NO_PINGS, **extra)

    async def running(self, guild_id: int, raid_id: int, *statuses: str):
        """The raid when it's in one of `statuses` on this server, else None."""
        raid = await self.bot.db.get_raid(raid_id)
        return raid if raid is not None and raid["server_id"] == guild_id and raid["status"] in statuses else None

    async def join(self, interaction, raid_id: int, role: str, now: datetime, sure: bool = False) -> None:
        db, guild, user = self.bot.db, interaction.guild, interaction.user
        settings = await db.get_settings(guild.id)

        async def reply(text: str, view=None) -> None:
            if sure:                                  # pressed on the private warning: replace it
                await interaction.response.edit_message(content=text, view=view)
            else:
                await self.tell(interaction, text, view)

        async with self.state_locks[guild.id]:
            raid = await self.running(guild.id, raid_id, "signup", "fight")
            mine = await db.raid_player(raid_id, user.id) if raid else None
            teams = await db.raid_teams(raid_id)
            late = raid is not None and raid["status"] == "fight"
            problem, view = None, None
            if raid is None or role not in rules.ROLES or (late and not self.can_join_late(settings, raid)):
                problem = "Sign-up for this raid has closed."
            elif mine is not None and mine["role"]:
                problem = f"You're a {rules.ROLE_NAMES[mine['role']]} in this raid. Roles can't be changed."
            else:
                short = rules.short_roles(teams, role, settings["raid_role_gap"]) \
                    if settings["raid_role_warning"] and not sure else []
                if short:
                    problem = rules.crowded_text(teams, role, short)
                    view = view_of(button(f"Join anyway as {rules.ROLE_NAMES[role]}", "sure", raid_id, role,
                                          style=discord.ButtonStyle.secondary),
                                   *(button(f"Join as {rules.ROLE_NAMES[r]}", "sure", raid_id, r,
                                            emoji=rules.ROLE_EMOJI[r]) for r in short))
                else:
                    await db.join_raid(raid_id, user.id, role, iso(now), late)
                    if late and self.rng.random() * 100 < settings["raid_late_chance"]:
                        await db.update_raid(raid_id, hp=raid["hp"] + settings["raid_late_hp"],
                                             max_hp=raid["max_hp"] + settings["raid_late_hp"])
        if problem:
            await reply(problem, view)
            return
        await reply(self.role_help(role, settings))
        role_id = settings[f"raid_{role}_role_id"]
        if role_id != settings["admin_role_id"]:      # joining must never hand out the MCP admin role
            await self.give_role(guild, user, raid_id, role_id)
        await self.tick(guild, now)

    @staticmethod
    def role_help(role: str, settings) -> str:
        head = f"{rules.ROLE_EMOJI[role]} You're a **{rules.ROLE_NAMES[role]}** for this raid.\n"
        if role == "scanner":
            return head + ("Press **Scan** on a question and solve the cipher. You'll see two of its four answers, and "
                           "one of them is right. Tell the Breakers in this channel.")
        if role == "breaker":
            return head + ("Press **A** to **D** to answer a question and damage the Firewall. Wait for a Scanner if you "
                           "can: a wrong answer before a scan drains the most Capacitor.")
        return head + (f"Press **Charge** to get a secret phrase and post it in this channel. For "
                       f"{rules.minutes_text(settings['raid_charge_minutes'])}, everyone who types it adds "
                       f"{settings['raid_charge_pct']}% to the Capacitor, which makes questions come faster.")

    async def give_role(self, guild, member, raid_id: int, role_id: Optional[int]) -> None:
        role = guild.get_role(role_id) if role_id else None
        if role is None or role in getattr(member, "roles", ()):
            return                                    # theirs already, so it isn't MCP's to remove later
        try:
            await member.add_roles(role, reason=f"MCP: joined {GAME}")
        except discord.HTTPException as exc:
            log.warning("%s: couldn't give %s: %s", GAME, role.name, exc)
            return
        await self.bot.db.set_raid_player(raid_id, member.id, role_given=role.id)

    async def remove_roles(self, guild) -> None:
        for p in await self.bot.db.raid_roles_to_remove(guild.id):
            member, role = guild.get_member(p["user_id"]), guild.get_role(p["role_given"])
            if member is not None and role is not None:
                try:
                    await member.remove_roles(role, reason=f"MCP: {GAME} is over")
                except discord.NotFound:
                    pass
                except discord.HTTPException as exc:
                    log.warning("%s: couldn't remove %s: %s", GAME, role.name, exc)
                    continue
            await self.bot.db.set_raid_player(p["raid_id"], p["user_id"], role_given=None)

    async def open_row(self, guild_id: int, question_id: int):
        """(raid, question) while the question can be played, else (None, None)."""
        row = await self.bot.db.get_raid_question(question_id)
        raid = await self.running(guild_id, row["raid_id"], "fight") if row is not None and row["status"] == "open" else None
        return (raid, row) if raid is not None else (None, None)

    async def answer(self, interaction, question_id: int, choice: int, now: datetime) -> None:
        db, guild, user = self.bot.db, interaction.guild, interaction.user
        settings = await db.get_settings(guild.id)
        changed = False
        async with self.state_locks[guild.id]:
            raid, row = await self.open_row(guild.id, question_id)
            mine = await db.raid_player(raid["id"], user.id) if raid else None
            if raid is None or now >= when(raid["ends_at"]):
                text = "Too late: this question is closed."
            elif mine is None or mine["role"] != "breaker":
                text = "Only Breakers can answer." + (" Join the raid from the pinned post." if not (mine and mine["role"]) else "")
            elif mine["wait_until"] and now < when(mine["wait_until"]):
                text = f"Your disc is still coming back. Try again {grid.discord_ts(when(mine['wait_until']), 'R')}."
            elif choice in crossed_of(row) or choice >= trivia.CHOICES:
                text = "That answer has already been ruled out."
            else:
                changed = True
                text = await self.resolve(raid, row, user.id, choice, settings, now)
        await self.tell(interaction, text)
        if changed:
            await self.tick(guild, now)

    async def resolve(self, raid, row, user_id: int, choice: int, settings, now: datetime) -> str:
        """Apply a Breaker's answer. The caller holds the state lock."""
        db = self.bot.db
        crossed = crossed_of(row)
        if choice != json.loads(row["question"])["answer"]:
            amount = settings["raid_drain_scanned" if row["scans"] else "raid_drain_blind"]
            left = rules.drain(raid["capacitor"], amount)
            await db.update_raid_question(row["id"], crossed=",".join(map(str, sorted(crossed | {choice}))))
            await db.update_raid(raid["id"], capacitor=left)
            await db.add_raid_score(raid["id"], user_id, answers_wrong=1)
            again = now + timedelta(seconds=settings["raid_breaker_wait"])
            await db.set_raid_player(raid["id"], user_id, wait_until=iso(again))
            return (f"❌ {rules.LETTERS[choice]} is wrong, and the Capacitor dropped to {left}%. You can answer again "
                    f"{grid.discord_ts(again, 'R')}.")
        damage = rules.question_damage(settings, len(crossed), bool(row["scans"]))
        hp, dealt, outcome = rules.hit(raid["hp"], raid["max_hp"], damage, settings["raid_breakout_pct"],
                                       bool(raid["breakout_done"]))
        await db.update_raid_question(row["id"], status="done", solved_by=user_id, dealt=dealt)
        await db.add_raid_score(raid["id"], user_id, answers_right=1, damage=dealt)
        fields = {"hp": hp, "capacitor": rules.drain(raid["capacitor"], settings["raid_drain_right"])}
        if outcome == "won":
            await db.move_raid(raid["id"], "fight", "won", finisher_id=user_id, ended_at=iso(now), **fields)
            return f"💥 Right! You dealt the finishing blow for **{dealt}** damage."
        if outcome == "breakout":
            length = settings["raid_breakout_minutes"] * 60
            await db.move_raid(raid["id"], "fight", "breakout",
                               breakout_ends=iso(now + timedelta(seconds=length)), **fields)
            for at in rules.alert_times(now, length, rules.alert_seconds(settings)[1], settings["raid_alerts"], self.rng):
                await db.add_raid_alert(raid["id"], iso(at), rules.heal_roll(settings, self.rng))
        else:
            await db.update_raid(raid["id"], **fields)
        return f"✅ Right! You dealt **{dealt}** damage."

    async def scan(self, interaction, question_id: int) -> None:
        db, guild, user = self.bot.db, interaction.guild, interaction.user
        raid, row = await self.open_row(guild.id, question_id)
        mine = await db.raid_player(raid["id"], user.id) if raid else None
        if raid is None:
            await self.tell(interaction, "Too late: this question is closed.")
        elif mine is None or mine["role"] != "scanner":
            await self.tell(interaction, "Only Scanners can scan." + (
                "" if mine and mine["role"] else " Join the raid from the pinned post."))
        elif await db.has_raid_scan(question_id, user.id):
            await self.tell(interaction, self.intel(row))
        else:
            await self.tell(interaction, f"🛰️ **Question {row['n']}:** solve this to narrow it to two answers.\n"
                            + rules.cipher_text(json.loads(row["cipher"])),
                            view_of(button("Enter the word", "solve", question_id, emoji="🔓")))

    @staticmethod
    def intel(row) -> str:
        q = trivia.Question.from_dict(json.loads(row["question"]))
        return f"🛰️ Question {row['n']} is {rules.intel_text(q, row['intel'])}. Tell the Breakers!"

    async def scan_wait(self, raid_id: int, user_id: int, now: datetime) -> Optional[str]:
        mine = await self.bot.db.raid_player(raid_id, user_id)
        if mine is None or mine["role"] != "scanner":
            return "Only Scanners can scan."
        if mine["wait_until"] and now < when(mine["wait_until"]):
            return f"Your scanner is recharging. Try again {grid.discord_ts(when(mine['wait_until']), 'R')}."
        return None

    async def open_cipher(self, interaction, question_id: int, now: datetime) -> None:
        raid, _ = await self.open_row(interaction.guild.id, question_id)
        problem = await self.scan_wait(raid["id"], interaction.user.id, now) if raid else \
            "Too late: this question is closed."
        if problem:
            await self.tell(interaction, problem)
        else:
            await interaction.response.send_modal(CipherModal(self, question_id))

    async def solve_cipher(self, interaction, question_id: int, text: str, now: Optional[datetime] = None) -> None:
        now = now or utcnow()
        db, guild, user = self.bot.db, interaction.guild, interaction.user
        settings = await db.get_settings(guild.id)
        solved = False
        async with self.state_locks[guild.id]:
            raid, row = await self.open_row(guild.id, question_id)
            reply = await self.scan_wait(raid["id"], user.id, now) if raid else "Too late: this question is closed."
            if reply is None and not rules.cipher_solved(json.loads(row["cipher"]), text):
                again = now + timedelta(seconds=settings["raid_scanner_wait"])
                await db.set_raid_player(raid["id"], user.id, wait_until=iso(again))
                reply = f"❌ That isn't the word. Try again {grid.discord_ts(again, 'R')}."
            elif reply is None:
                solved = await db.add_raid_scan(question_id, user.id)
                if solved:
                    await db.update_raid_question(question_id, scans=row["scans"] + 1)
                    await db.add_raid_score(raid["id"], user.id, scans=1)
                reply = self.intel(row)
        await self.tell(interaction, reply)
        if solved:
            await self.tick(guild, now)

    # ---- the Capacitor --------------------------------------------------------------------------------
    async def charge(self, interaction, raid_id: int, now: datetime) -> None:
        db, guild, user = self.bot.db, interaction.guild, interaction.user
        settings = await db.get_settings(guild.id)
        started = False
        async with self.state_locks[guild.id]:
            raid = await self.running(guild.id, raid_id, "fight", "breakout")
            mine = await db.raid_player(raid_id, user.id) if raid else None
            charges = await db.raid_charges(raid_id) if raid else []
            last = charges[0] if charges else None
            ready = when(last["started_at"]) + timedelta(minutes=settings["raid_charge_wait"]) if last else now
            if raid is None:
                text = "The Capacitor can only be charged during the fight."
            elif mine is None or mine["role"] != "patcher":
                text = "Only Patchers can start a charge, but anyone can type the phrase." + (
                    "" if mine and mine["role"] else " Join the raid from the pinned post.")
            elif last and now < when(last["ends_at"]):
                text = f"<@{last['user_id']}>'s phrase is still running, until {grid.discord_ts(when(last['ends_at']), 'R')}."
                if last["user_id"] == user.id:
                    text = (f"Your phrase is **{last['phrase']}**. Post it in this channel. It works until "
                            f"{grid.discord_ts(when(last['ends_at']), 'R')}.")
            elif now < ready:
                text = f"The charge line is cooling down. The next charge can start {grid.discord_ts(ready, 'R')}."
            elif raid["capacitor"] >= 100:
                text = "The Capacitor is already full."
            else:
                started = True
                ends = now + timedelta(minutes=settings["raid_charge_minutes"])
                phrase = await self.take_phrase(raid, {c["phrase"] for c in charges})
                await db.add_raid_charge(raid_id, user.id, phrase, iso(now), iso(ends))
                text = (f"🔋 Your phrase is **{phrase}**. Post it in this channel. Until {grid.discord_ts(ends, 't')}, "
                        f"everyone who types it (you too) adds {settings['raid_charge_pct']}% to the Capacitor.")
        await self.tell(interaction, text)
        if started:
            await self.send(guild.get_channel(raid["channel_id"]), embed=discord.Embed(
                title="🔋 Charge started", colour=DONE_COLOUR,
                description=f"<@{user.id}> has a secret phrase. When they post it here, type it too! Each person adds "
                            f"{settings['raid_charge_pct']}% to the Capacitor. It ends {grid.discord_ts(ends, 'R')}."))

    async def take_phrase(self, raid, used: set[str]) -> str:
        ready = [p for p in json.loads(raid["phrases"]) if p not in used]
        if ready:
            await self.bot.db.update_raid(raid["id"], phrases=json.dumps(ready[1:]))
            return ready[0]
        return self.rng.choice([p for p in rules.PHRASES if p not in used] or list(rules.PHRASES))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or self.channels.get(message.guild.id) != message.channel.id:
            return
        try:
            await self.typed(message)
        except Exception:
            log.exception("%s: couldn't check a phrase", GAME)

    async def typed(self, message, now: Optional[datetime] = None) -> bool:
        """Count a message that is the running charge's phrase. Nothing else about the message is kept."""
        now = now or utcnow()
        db, guild, user = self.bot.db, message.guild, message.author
        settings = await db.get_settings(guild.id)
        async with self.state_locks[guild.id]:
            raid = await db.active_raid(guild.id)
            if raid is None or raid["status"] not in ("fight", "breakout") or raid["channel_id"] != message.channel.id:
                return False
            charge = next(iter(await db.raid_charges(raid["id"])), None)
            if charge is None or now >= when(charge["ends_at"]) or \
                    rules.phrase_key(message.content) != rules.phrase_key(charge["phrase"]):
                return False
            added = max(0, min(settings["raid_charge_pct"], 100 - raid["capacitor"]))
            if not await db.add_raid_typer(charge["id"], user.id, added):
                return False
            await db.add_raid_score(raid["id"], user.id, typed=1)
            if added:
                await db.update_raid(raid["id"], capacitor=raid["capacitor"] + added)
                await db.add_raid_score(raid["id"], charge["user_id"], restored=added, charges=int(not charge["restored"]))
        try:
            await message.add_reaction("⚡")
        except discord.HTTPException:
            pass
        await self.tick(guild, now)
        return True

    # ---- the breakout ---------------------------------------------------------------------------------
    async def step_breakout(self, guild, settings, raid, now: datetime) -> None:
        db = self.bot.db
        channel = guild.get_channel(raid["channel_id"])
        if not raid["breakout_posted"]:
            await db.update_raid(raid["id"], breakout_posted=1)
            await self.show_questions(guild, settings, raid)
            await self.call_out(guild, settings, raid, channel)
        alerts = await db.raid_alerts(raid["id"])
        for a in alerts:
            if a["status"] == "waiting" and now >= when(a["due_at"]):
                await self.post_alert(guild, settings, raid, a, alerts, now)
                alerts = await db.raid_alerts(raid["id"])
        for a in alerts:
            if a["status"] == "up" and now >= when(a["expires_at"]):
                await self.miss_alert(guild, settings, raid["id"], a, channel)
        alerts = await db.raid_alerts(raid["id"])
        # A blocked alert says who blocked it until its time is up; then, like a missed one, it leaves the channel.
        await self.clear_alerts(guild, [a for a in alerts if a["status"] in ("blocked", "missed")
                                        and now >= when(a["expires_at"])])
        for a in alerts:
            if a["status"] == "blocked" and not a["shown"] and now < when(a["expires_at"]):
                await self.show(("alert", a["id"]), guild.get_channel(a["channel_id"]), a["message_id"],
                                alert_embed(a, settings), None)
                await db.update_raid_alert(a["id"], shown=1)
        if now < when(raid["breakout_ends"]) or any(a["status"] in ("waiting", "up") for a in alerts):
            marks = [when(raid["breakout_ends"])] + [when(a["due_at"]) for a in alerts if a["status"] == "waiting"] + \
                [when(a["expires_at"]) for a in alerts if a["status"] in ("up", "blocked")]
            self.alert_next[guild.id] = min((at for at in marks if at > now), default=now + timedelta(seconds=10))
            return
        self.alert_next.pop(guild.id, None)
        async with self.state_locks[guild.id]:
            ends = max(when(raid["ends_at"]), now + timedelta(minutes=settings["raid_extra_minutes"]))
            await db.move_raid(raid["id"], "breakout", "fight", breakout_done=1, queued=max(1, settings["raid_queue"]),
                               timer_from=None, ends_at=iso(ends))
        await self.clear_alerts(guild, alerts)
        raid = await db.get_raid(raid["id"])
        tried = [a for a in alerts if a["status"] in ("blocked", "missed")]
        blocked = sum(a["status"] == "blocked" for a in tried)
        await self.send(channel, embed=discord.Embed(
            title="🛡️ The breakout is over", colour=FIGHT_COLOUR,
            description=f"You blocked {blocked} of {len(tried)}. **{settings['raid_boss_name']}** has "
                        f"**{raid['hp']:,} HP** left, and questions are back. Finish it! The raid ends "
                        f"{grid.discord_ts(ends, 'R')}."))

    async def call_out(self, guild, settings, raid, channel) -> None:
        """The post that starts the breakout, pinging the raid roles (or, with none set, the players)."""
        roles = [r for r in (guild.get_role(settings[f"raid_{k}_role_id"] or 0) for k in rules.ROLES) if r is not None]
        players = [discord.Object(p["user_id"]) for p in await self.bot.db.raid_players(raid["id"]) if p["role"]][:80]
        who = " ".join(r.mention for r in roles) or " ".join(f"<@{p.id}>" for p in players)
        await self.send(channel, content=who or None, embed=discord.Embed(
            title="🚨 Breakout!", colour=ALERT_COLOUR,
            description=f"**{settings['raid_boss_name']}** is trying to escape! For the next "
                        f"{rules.minutes_text(settings['raid_breakout_minutes'])}, alerts will appear in other channels. "
                        f"Press **Block Breakout** within {rules.seconds_text(*rules.alert_seconds(settings))}, "
                        "or it recovers HP. Anyone on the server can help."),
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=roles or False,
                                                     users=False if roles else players))

    async def breakout_channels(self, guild, settings, raid) -> list:
        """Channels alerts can use: the ones picked on the admin page, else every channel that earns Energy and
        members can talk in. MCP has to be able to post there."""
        db = self.bot.db
        picked = await db.channels_flagged(guild.id, "raid_breakout")
        if picked:
            found = [guild.get_channel(cid) for cid in sorted(picked)]
        else:
            excluded = await db.channels_flagged(guild.id, "excluded_from_xp")
            role = guild.get_role(settings["report_member_role_id"]) if settings["report_member_role_id"] else None
            role = role or guild.default_role
            found = [c for c in getattr(guild, "text_channels", []) if not channel_ids(c) & excluded
                     and c.permissions_for(role).view_channel and c.permissions_for(role).send_messages]
        out = []
        for c in found:
            if c is None or c.id == raid["channel_id"] or not hasattr(c, "send"):
                continue
            mine = c.permissions_for(guild.me)
            if mine.view_channel and mine.send_messages and mine.embed_links:
                out.append(c)
        return out

    async def post_alert(self, guild, settings, raid, alert, alerts, now: datetime) -> None:
        db = self.bot.db
        low, high = rules.alert_seconds(settings)
        channels = await self.breakout_channels(guild, settings, raid)
        busy = {a["channel_id"] for a in alerts if a["status"] == "up"}
        channels = [c for c in channels if c.id not in busy] or channels
        if not channels or now >= when(alert["due_at"]) + timedelta(seconds=high):
            # Nowhere to post it, or MCP was offline: nobody could have blocked it, so it doesn't heal the boss.
            await db.move_raid_alert(alert["id"], "waiting", "skipped")
            return
        channel = self.rng.choice(channels)
        await db.move_raid_alert(alert["id"], "waiting", "up", channel_id=channel.id,
                                 expires_at=iso(now + timedelta(seconds=self.rng.randint(low, high))))
        row = await db.get_raid_alert(alert["id"])
        message = await self.send(channel, embed=alert_embed(row, settings), view=alert_view(row))
        if message is None:
            await db.move_raid_alert(alert["id"], "up", "skipped")
        else:
            await db.update_raid_alert(alert["id"], message_id=message.id)

    async def miss_alert(self, guild, settings, raid_id: int, alert, channel) -> None:
        db = self.bot.db
        async with self.state_locks[guild.id]:
            if not await db.move_raid_alert(alert["id"], "up", "missed"):
                return
            raid = await db.get_raid(raid_id)
            back, pct = rules.heal_amount(raid["max_hp"], raid["hp"], alert["heal_pct"], raid["healed_pct"],
                                          settings["raid_heal_cap"])
            await db.update_raid(raid_id, hp=raid["hp"] + back, healed_pct=raid["healed_pct"] + pct)
        gained = f" and recovered **{back:,} HP**" if back else ""
        await self.send(channel, embed=discord.Embed(
            description=f"💨 {settings['raid_boss_name']} slipped through <#{alert['channel_id']}>{gained}.",
            colour=ALERT_COLOUR))

    async def block(self, interaction, alert_id: int, now: datetime) -> None:
        db, guild, user = self.bot.db, interaction.guild, interaction.user
        settings = await db.get_settings(guild.id)
        blocked = False
        async with self.state_locks[guild.id]:
            alert = await db.get_raid_alert(alert_id)
            raid = await self.running(guild.id, alert["raid_id"], "breakout") if alert else None
            mine = await db.raid_player(raid["id"], user.id) if raid else None
            if raid is None or alert["status"] in ("missed", "skipped") or \
                    (alert["status"] == "up" and now >= when(alert["expires_at"])):
                text = "Too late: it already got through."
            elif alert["status"] == "blocked":
                text = "Someone blocked this one first."
            elif mine and mine["block_until"] and now < when(mine["block_until"]):
                text = f"Your shield is recharging. Try again {grid.discord_ts(when(mine['block_until']), 'R')}."
            else:
                blocked = await db.move_raid_alert(alert_id, "up", "blocked", blocked_by=user.id)
                await db.add_raid_score(raid["id"], user.id, blocks=1)
                await db.set_raid_player(raid["id"], user.id,
                                         block_until=iso(now + timedelta(seconds=settings["raid_block_wait"])))
                text = "🛡️ Blocked! The Firewall is still trapped."
        await self.tell(interaction, text)
        if blocked:
            await self.tick(guild, now)

    async def clear_alerts(self, guild, alerts) -> None:
        """Take alert posts out of the other channels. One Discord wouldn't delete is tried again later."""
        for a in alerts:
            channel = guild.get_channel(a["channel_id"]) if a["channel_id"] and a["message_id"] else None
            if channel is None:
                continue
            try:
                await channel.get_partial_message(a["message_id"]).delete()
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                log.info("%s: couldn't delete an alert: %s", GAME, exc)
                continue
            await self.bot.db.update_raid_alert(a["id"], message_id=None)
            self.shown.pop(("alert", a["id"]), None)

    # ---- the end --------------------------------------------------------------------------------------
    async def settle(self, guild, settings, raid, now: datetime) -> None:
        """Pay, report and tidy up a raid that has ended. Each player is paid once even if this is cut short."""
        db = self.bot.db
        for row in await db.raid_questions(raid["id"], "open"):
            await db.update_raid_question(row["id"], status="done")
        alerts = await db.raid_alerts(raid["id"])
        await self.clear_alerts(guild, alerts)
        players = await db.raid_players(raid["id"])
        if raid["status"] == "cancelled":
            embed = discord.Embed(title="🧱 Raid called off", colour=OFF_COLOUR,
                                  description=(raid["note"] or "This raid was called off") + ". No Cipher Shards were paid.")
        else:
            in_sync = rules.synergy(rules.active_teams(players), settings["raid_synergy_pct"])
            await db.update_raid(raid["id"], synergy=int(in_sync))
            raid = await db.get_raid(raid["id"])
            if settings["raid_payouts"]:
                await self.pay(guild.id, settings, raid, players, in_sync)
            players = await db.raid_players(raid["id"])
            answered = sum(1 for q in await db.raid_questions(raid["id"], "done") if q["solved_by"])
            embed = report_embed(raid, players, {p["user_id"]: p["shards"] for p in players if p["shards"]}, settings,
                                 answered, alerts)
        if not await db.update_raid(raid["id"], settled=1):
            return
        await self.send(self.announce_channel(guild, settings, raid), embed=embed)
        if raid["temp_channel"]:
            await gamechannel.remove(guild, raid["channel_id"], GAME)
        else:
            await self.show_questions(guild, settings, raid)
            if raid["message_id"]:
                await self.show(("status", raid["id"]), guild.get_channel(raid["channel_id"]), raid["message_id"],
                                ended_embed(raid, settings), None, "")
        self.shown.clear()
        self.pictures.pop(("status", raid["id"]), None)
        self.chores_at.pop(guild.id, None)                 # the raid roles come off in this same tick

    async def pay(self, guild_id: int, settings, raid, players, in_sync: bool) -> None:
        db = self.bot.db
        owed = rules.payouts(players, pay_of(settings), raid["status"] == "won", in_sync, raid["finisher_id"])
        for user_id, amount in owed.items():
            amount *= await rankbonus.for_member(db, settings, "raid", guild_id, user_id)
            if await db.claim_raid_pay(raid["id"], user_id, amount):
                await db.change_shards(guild_id, user_id, amount, f"{GAME} {raid['id']}")

    # ---- the admin page -------------------------------------------------------------------------------
    async def start_now(self, guild, signup_minutes: int, fight_minutes: int, now: Optional[datetime] = None) -> str:
        """Open sign-up straight away, even with the game off."""
        now = now or utcnow()
        db = self.bot.db
        async with self.step_locks[guild.id]:
            if await db.active_raid(guild.id) is not None:
                return "A raid is already running."
            settings = await db.get_settings(guild.id)
            raid = await db.get_raid(await db.create_raid(guild.id, iso(now), signup_minutes, fight_minutes))
            opened = await self.open_signup(guild, settings, raid, now)
        if not opened:
            return "No channel to post in. Pick a raid channel or category, or set the game channel."
        await self.tick(guild, now)
        raid = await db.get_raid(raid["id"])
        return f"Raid sign-up opened in #{guild.get_channel(raid['channel_id']).name}."

    async def fight_now(self, guild, now: Optional[datetime] = None) -> str:
        """Close sign-up early, with whoever has joined."""
        now = now or utcnow()
        async with self.step_locks[guild.id]:
            raid = await self.bot.db.active_raid(guild.id)
            if raid is None or raid["status"] != "signup":
                return "No raid is taking sign-ups."
            if not await self.bot.db.raid_teams(raid["id"]):
                return "Nobody has joined yet."
            await self.begin_fight(guild, await self.bot.db.get_settings(guild.id), raid, now, force=True)
        await self.tick(guild, now)
        return "Sign-up closed and the fight has started."

    async def end_now(self, guild, now: Optional[datetime] = None) -> str:
        now = now or utcnow()
        raid = await self.bot.db.active_raid(guild.id)
        if raid is None or raid["status"] not in rules.RUNNING:
            return "No raid is running."
        async with self.state_locks[guild.id]:
            raid = await self.bot.db.get_raid(raid["id"])
            await self.bot.db.move_raid(raid["id"], raid["status"], "cancelled", note="An admin ended the raid",
                                        ended_at=iso(now))
        await self.tick(guild, now)
        return "The raid was ended. Nobody was paid."


async def setup(bot):
    await bot.add_cog(FirewallBreach(bot))
