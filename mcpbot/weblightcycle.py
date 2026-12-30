"""The light cycle page at /lightcycle: sockets, login and voice channels around the rules in `lightcycle`.

It runs in the bot's process, because that is where Discord's live voice information is. The page opens on a menu:
the tutorial and bot games are private arenas anyone logged in can use; everyone in one voice channel shares that
channel's arena, where they can also challenge each other for Cipher Shards. Other members can watch the arenas of
channels they can see. Browsers send their steering, throttle
and button presses only; the bot moves the bikes and decides crashes. The announcer's recorded clips (`announcer`) are
served from here too.

Off unless LIGHTCYCLE_ENABLED is set. LIGHTCYCLE_TEST_MODE also turns it on and lets anyone who can open the page ride
without Discord login or voice, against bots; it's refused unless WEB_BASE_URL is a local address.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from aiohttp import WSCloseCode, WSMsgType, web

from . import announcer
from .cogs.voice import trackable
from .lightcycle import MAX_BOTS, Arena, Rules, Terrain
from .race import RaceArena

log = logging.getLogger("mcp")

PATH = "/lightcycle"
VOICE_PATH = PATH + "?voice=1"          # the real rules, on a bot that is in test mode
RACE_PATH = PATH + "/race"
# /login?next=, the only places it may return to
LOGIN_TARGETS = {"lightcycle": PATH, "lightcycle-voice": VOICE_PATH, "lightcycle-race": RACE_PATH}
FILES = Path(__file__).parent / "data"
MUSIC_PATH = PATH + "/music/race.mp3"
PRACTICE = "practice"                   # test mode's shared arena, standing in for a voice channel
MODES = ("menu", "tutorial", "bots", "voice", "watch", "race")
OFFER_SECONDS = 60
MAX_STAKE = 100000
IDLE_SECONDS = 0.1
SYNC_SECONDS = 0.5
OUTBOX = 200                            # messages a slow browser may fall behind before it is dropped
MAX_CLIENTS = 100
MAX_PER_PERSON = 4
MESSAGES_PER_SECOND = 40
HEADERS = {
    "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
    "Cache-Control": "no-cache",
}


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _number(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(low, min(high, int(raw)))
    except ValueError:
        log.warning("%s isn't a whole number; using %d", name, default)
        return default


def is_local(url: str) -> bool:
    """An address only this computer or its own network can reach."""
    host = urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


@dataclass(frozen=True)
class LightcycleConfig:
    rules: Rules = Rules()
    test_mode: bool = False

    @classmethod
    def from_env(cls, base_url: str) -> Optional["LightcycleConfig"]:
        test = _flag("LIGHTCYCLE_TEST_MODE")
        if test and not is_local(base_url):
            log.warning("LIGHTCYCLE_TEST_MODE ignored: it skips login, so WEB_BASE_URL must be a local address")
            test = False
        if not test and not _flag("LIGHTCYCLE_ENABLED"):
            return None
        base = Rules()
        return cls(Rules(
            min_riders=_number("LIGHTCYCLE_MIN_RIDERS", base.min_riders, 2, 8),
            grace_seconds=_number("LIGHTCYCLE_GRACE_SECONDS", base.grace_seconds, 0, 120),
            start_seconds=_number("LIGHTCYCLE_START_SECONDS", base.start_seconds, 0, 60),
        ), test)


def stamped(page: Path) -> str:
    """The page, with its script and style links naming the files' versions. A browser or proxy that kept an old copy
    of a script would otherwise pair it with a new page, so a new button could do nothing."""
    html = page.read_text()
    for url, file in (("/lightcycle/app.js", "lightcycle.js"), ("/lightcycle/app.css", "lightcycle.css"),
                      ("/lightcycle/race.js", "lightcycle-race.js")):
        html = html.replace(f'"{url}"', f'"{url}?v={int((FILES / file).stat().st_mtime)}"')
    return html


def music_file() -> Optional[Path]:
    """`music/race.mp3` in the folder that holds the database."""
    path = announcer.folder().parent / "music" / "race.mp3"
    return path if path.is_file() else None


# ---- Discord --------------------------------------------------------------------------------
@dataclass(frozen=True)
class Place:
    """The voice channel someone is in."""
    arena_id: str
    name: str
    server: str
    people: int


def arena_key(guild, channel) -> str:
    return f"{guild.id}:{channel.id}"


def find_place(bot, uid: int) -> Optional[Place]:
    for guild in list(getattr(bot, "guilds", [])):
        member = guild.get_member(uid)
        channel = getattr(getattr(member, "voice", None), "channel", None)
        if channel is not None and trackable(channel):
            return Place(arena_key(guild, channel), channel.name, guild.name,
                         sum(not m.bot for m in channel.members))
    return None


def can_watch(bot, uid: int, arena_id: str) -> bool:
    """Whether this person can see the arena's channel in Discord, so a private channel's name stays private."""
    for guild in list(getattr(bot, "guilds", [])):
        member = guild.get_member(uid)
        if member is None or not arena_id.startswith(f"{guild.id}:"):
            continue
        channel = guild.get_channel(int(arena_id.split(":")[1]))
        return channel is not None and channel.permissions_for(member).view_channel
    return False


def member_name(bot, uid: int) -> Optional[str]:
    """Their name in a server the bot shares with them, or None if there is none."""
    for guild in list(getattr(bot, "guilds", [])):
        member = guild.get_member(uid)
        if member is not None:
            return member.display_name
    return None


# ---- sockets --------------------------------------------------------------------------------
@dataclass(eq=False)
class Client:
    ws: web.WebSocketResponse
    id: str
    name: str
    uid: Optional[int] = None           # None in test mode
    transport: Optional[asyncio.Transport] = None
    arena: Optional[Arena] = None
    watch: str = ""                     # the arena picked to watch
    mode: str = "menu"
    voice: str = ""                     # the voice channel they're in, for the menu
    second: bool = False                # test mode: a second rider on the same keyboard
    notice: str = ""
    last_lobby: str = ""
    outbox: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(OUTBOX))
    window: float = 0.0
    count: int = 0

    @property
    def seats(self) -> list[str]:
        return [self.id, self.id + "b"] if self.second else [self.id]

    def send(self, message: dict) -> None:
        self.send_text(json.dumps(message, separators=(",", ":")))

    def send_text(self, text: str) -> None:
        try:
            self.outbox.put_nowait(text)
        except asyncio.QueueFull:       # too far behind to be playable; the page connects again
            if self.transport is not None:
                self.transport.abort()

    def too_fast(self, now: float) -> bool:
        if now - self.window >= 1:
            self.window, self.count = now, 0
        self.count += 1
        return self.count > MESSAGES_PER_SECOND


@dataclass
class Offer:
    """A challenge one rider has sent another, waiting for an answer."""
    arena: str
    to: str
    amount: int
    until: float


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def ciphers(n: int) -> str:
    return f"{n} Cipher{'' if n == 1 else 's'}"


class Lightcycle:
    def __init__(self, bot, config: LightcycleConfig, webapp):
        self.bot, self.config, self.webapp = bot, config, webapp
        self.arenas: dict[str, Arena] = {}
        self.offers: dict[str, Offer] = {}      # by who sent it
        self.tasks: set[asyncio.Task] = set()
        self.clients: set[Client] = set()
        self.loop_task: Optional[asyncio.Task] = None
        self.record_task: Optional[asyncio.Task] = None
        self.guests = 0
        self.clips = announcer.Clips()

    def attach(self, app: web.Application) -> None:
        app.add_routes([
            web.get(PATH, self.page), web.get(PATH + "/ws", self.socket),
            web.get(PATH + "/app.js", self.file), web.get(PATH + "/app.css", self.file),
            web.get(PATH + "/voice/{key}.wav", self.voice),
            web.get(RACE_PATH, self.page), web.get(RACE_PATH + ".js", self.file),
            web.get(MUSIC_PATH, self.music),
        ])
        app.on_startup.append(self.startup)
        app.on_shutdown.append(self.shutdown)

    async def startup(self, app: web.Application) -> None:
        self.record_task = asyncio.create_task(announcer.keep_recording(self.clips))

    async def shutdown(self, app: web.Application) -> None:
        """Close open pages first: aiohttp would otherwise wait for them and hold up the bot's stop."""
        for task in (self.loop_task, self.record_task, *self.tasks):
            if task is not None:
                task.cancel()
        await asyncio.gather(*(c.ws.close(code=WSCloseCode.GOING_AWAY) for c in list(self.clients)),
                             return_exceptions=True)

    def testing(self, request: web.Request) -> bool:
        return self.config.test_mode and "voice" not in request.query

    # ---- pages ----
    async def page(self, request: web.Request) -> web.StreamResponse:
        if not self.testing(request):
            session = self.webapp.session(request)
            if session is None:
                target = "lightcycle-race" if request.path == RACE_PATH else \
                    "lightcycle-voice" if "voice" in request.query else "lightcycle"
                raise web.HTTPFound("/login?next=" + target)
            if member_name(self.bot, session["uid"]) is None:
                return self.webapp._page("Light cycles", "<h1>Members only</h1><p>Light cycles is for members of a "
                                                         "server this bot is in.</p>", session)
        name = "lightcycle-race.html" if request.path == RACE_PATH else "lightcycle.html"
        return web.Response(text=stamped(FILES / name), content_type="text/html", headers=HEADERS)

    async def file(self, request: web.Request) -> web.StreamResponse:
        name = "lightcycle-race.js" if request.path == RACE_PATH + ".js" else \
            "lightcycle.js" if request.path.endswith(".js") else "lightcycle.css"
        return web.FileResponse(FILES / name, headers=HEADERS)

    async def voice(self, request: web.Request) -> web.StreamResponse:
        """An announcer clip. No login needed: they're the same fixed lines for everyone."""
        path = self.clips.file(request.match_info["key"])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400"})

    async def music(self, request: web.Request) -> web.StreamResponse:
        """The race's background music, if the server's admin put one beside the database. It's their own file, so
        it isn't part of the bot."""
        path = music_file()
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=3600"})

    async def socket(self, request: web.Request) -> web.StreamResponse:
        # Browsers send cookies with a socket opened by any site, so another site's page must be turned away here.
        origin = urlsplit(request.headers.get("Origin", ""))
        if origin.netloc not in (request.host, urlsplit(self.webapp.config.base_url).netloc):
            raise web.HTTPForbidden(text="Open the game from its own page.")
        if len(self.clients) >= MAX_CLIENTS:
            raise web.HTTPServiceUnavailable(text="Too many people have the game open.")
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1024)
        if self.testing(request):
            self.guests += 1
            client = Client(ws, f"g{self.guests}", f"Rider {self.guests}", transport=request.transport)
        else:
            session = self.webapp.session(request)
            name = member_name(self.bot, session["uid"]) if session else None
            if name is None:
                raise web.HTTPForbidden(text="Log in first.")
            client = Client(ws, str(session["uid"]), name, session["uid"], request.transport)
            if sum(c.id == client.id for c in self.clients) >= MAX_PER_PERSON:
                raise web.HTTPTooManyRequests(text="You have the game open too many times.")
        await ws.prepare(request)
        self.clients.add(client)
        sender = asyncio.create_task(self._send(client))
        try:
            client.send({"t": "hello", "test": client.uid is None, "can_test": self.config.test_mode,
                         "arena": Terrain().layout(), "lines": announcer.all_lines(), "voice": self.clips.ready(),
                         "music": music_file() is not None})
            self.place(client, time.monotonic())
            self.push(time.monotonic())
            if self.loop_task is None or self.loop_task.done():
                self.loop_task = asyncio.create_task(self._loop())
            async for message in ws:
                if message.type is not WSMsgType.TEXT or client.too_fast(time.monotonic()):
                    break
                self.receive(client, message.data)
        finally:
            self.clients.discard(client)
            self.move(client, None)
            sender.cancel()
            await ws.close()
        return ws

    async def _send(self, client: Client) -> None:
        """Each browser has its own sender, so one on a bad connection can't slow the round for the others."""
        try:
            while True:
                await client.ws.send_str(await client.outbox.get())
        except (ConnectionError, RuntimeError):
            pass

    def receive(self, client: Client, text: str) -> None:
        try:
            data = json.loads(text)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        kind, arena = data.get("t"), client.arena
        if kind == "in" and arena is not None:
            steer, second = data.get("s"), bool(data.get("p"))
            if type(steer) is int and (client.second or not second):
                arena.control(client.seats[1 if second else 0], steer, bool(data.get("g")))
            return
        if kind == "wall" and isinstance(arena, RaceArena):
            arena.toggle_wall(client.id)
            return
        if kind == "forfeit" and isinstance(arena, RaceArena):
            arena.forfeit(client.id)
            return
        if kind == "ping":              # the connection readout: the time there and back, and how far behind sending is
            client.send({"t": "pong", "n": data.get("n") if type(data.get("n")) in (int, float) else 0,
                         "q": client.outbox.qsize()})
            return
        client.notice = ""
        if kind == "ready" and arena is not None:
            for seat_id in client.seats:
                client.notice = arena.set_ready(seat_id, bool(data.get("on"))) or client.notice
        elif kind == "bots" and arena is not None and type(data.get("n")) is int:
            arena.set_bots(data["n"])
        elif kind == "second" and client.uid is None and arena is not None and not arena.riding:
            client.second = bool(data.get("on"))
            if client.second:
                arena.join(client.id + "b", f"{client.name} (P2)")
                if arena.seats[client.id].ready:
                    client.notice = arena.set_ready(client.id + "b", True)
            else:
                arena.leave(client.id + "b")
        elif kind == "watch" and client.uid is not None:
            client.watch, client.mode = str(data.get("id", ""))[:64], "watch"
            self.place(client, time.monotonic())
        elif kind == "mode" and data.get("m") in MODES and not (arena is not None and arena.rides(client.id)):
            client.mode = data["m"]
            if client.mode not in ("bots", "race"):
                client.second = False
            self.place(client, time.monotonic())
        elif kind == "purse":
            self.spawn(self.purse(client))
        elif kind == "challenge":
            to, amount = data.get("to"), data.get("n")
            if to is None:
                self.offers.pop(client.id, None)
            elif isinstance(to, str) and type(amount) is int:
                self.spawn(self.offer(client, to[:32], amount))
        elif kind == "answer" and isinstance(data.get("from"), str):
            self.spawn(self.answer(client, data["from"][:32], bool(data.get("yes"))))
        self.push(time.monotonic())

    # ---- challenges ----
    def spawn(self, job) -> None:
        task = asyncio.create_task(job)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def challenge_arena(self, client: Client) -> Optional[Arena]:
        arena = client.arena
        if client.uid is None or arena is None or arena.practice or arena.id not in self.arenas:
            return None
        seat = arena.seats.get(client.id)
        return arena if seat is not None and seat.present else None

    async def room(self, server_id: int, uid: int, settings) -> tuple[int, int]:
        """(their Cipher Shards, how many more they may stake today)."""
        db = self.bot.db
        row = await db.get_member(server_id, uid)
        have = row["cipher_shards"] if row else 0
        limit = settings["lightcycle_challenge_daily_max"] or settings["gift_daily_max"]
        used = await db.challenged_since(server_id, uid, iso(datetime.now(timezone.utc) - timedelta(hours=24)))
        used += sum(o.amount for k, o in self.offers.items() if str(uid) in (k, o.to))
        used += sum(a.duel.amount for a in self.arenas.values() if a.duel and str(uid) in (a.duel.a, a.duel.b))
        return have, max(0, limit - used)

    async def problem(self, arena: Arena, a: str, b: str, amount: int, exclude: str = "") -> str:
        """Why a challenge between these two for this much can't go ahead, or an empty string."""
        server_id = int(arena.id.split(":")[0])
        settings = await self.bot.db.get_settings(server_id)
        if not settings["lightcycle_challenge_enabled"]:
            return "Challenges are off on this server."
        if amount < 1 or amount > MAX_STAKE:
            return "Pick how many Cipher Shards to ride for."
        if a == b or b not in arena.seats or not arena.seats[b].present:
            return "You can only challenge someone in this voice channel with the game open."
        held = self.offers.pop(exclude, None)        # an offer being answered doesn't count against itself
        try:
            for who, you in ((a, True), (b, False)):
                have, room = await self.room(server_id, int(who), settings)
                if have < amount:
                    return (f"You have {ciphers(have)}." if you else
                            f"{arena.seats[who].name} doesn't have {ciphers(amount)}.")
                if room < amount:
                    return (f"You can ride for {ciphers(room)} more today." if you else
                            f"{arena.seats[who].name} can't ride for that much more today.")
        finally:
            if held is not None:
                self.offers[exclude] = held
        return ""

    async def purse(self, client: Client) -> None:
        arena = self.challenge_arena(client)
        if arena is None:
            return
        server_id = int(arena.id.split(":")[0])
        settings = await self.bot.db.get_settings(server_id)
        have, room = await self.room(server_id, client.uid, settings)
        client.send({"t": "purse", "have": have, "room": room, "on": bool(settings["lightcycle_challenge_enabled"])})

    async def offer(self, client: Client, to: str, amount: int) -> None:
        arena = self.challenge_arena(client)
        if arena is None or arena.riding or arena.duel is not None:
            client.notice = "Challenges are for voice channels, between rounds."
        else:
            self.offers.pop(client.id, None)
            client.notice = await self.problem(arena, client.id, to, amount)
            if not client.notice:
                self.offers[client.id] = Offer(arena.id, to, amount, time.monotonic() + OFFER_SECONDS)
        self.push(time.monotonic())

    async def answer(self, client: Client, sender: str, yes: bool) -> None:
        offer = self.offers.get(sender)
        arena = self.challenge_arena(client)
        if offer is None or offer.to != client.id or arena is None or offer.arena != arena.id:
            client.notice = "That challenge has ended."
        elif not yes:
            self.offers.pop(sender, None)
            self.tell(sender, f"{client.name} said no to your challenge.")
        else:
            reason = await self.problem(arena, sender, client.id, offer.amount, exclude=sender)
            if self.offers.get(sender) is not offer:
                reason = "That challenge has ended."
            reason = reason or arena.start_duel(sender, client.id, offer.amount, time.monotonic())
            self.offers.pop(sender, None)
            client.notice = reason
            if reason:
                self.tell(sender, reason)
        self.push(time.monotonic())

    def tell(self, seat_id: str, text: str) -> None:
        for c in self.clients:
            if c.id == seat_id:
                c.notice = text

    async def settle(self, arena_id: str, end: dict) -> None:
        duel, winner = end["duel"], end["winner"]
        text = "A draw: no Cipher Shards change hands."
        if winner in (duel["a"], duel["b"]):
            loser = duel["b"] if winner == duel["a"] else duel["a"]
            server_id = int(arena_id.split(":")[0])
            names = {c.id: c.name for c in self.clients}
            try:
                moved = await self.bot.db.settle_challenge(server_id, int(winner), int(loser), duel["amount"])
            except Exception:                   # noqa: BLE001 - the page must hear something either way
                log.exception("Light cycles: couldn't pay a challenge")
                moved = 0
            win, lose = names.get(winner, "The winner"), names.get(loser, "the other rider")
            text = (f"{win} wins {ciphers(moved)} from {lose}." if moved else
                    f"{win} wins, but {lose} has no Cipher Shards left to pay.")
        for c in self.clients:
            if c.arena is not None and c.arena.id == arena_id:
                c.send({"t": "paid", "text": text})

    # ---- arenas ----
    def watchable(self, client: Client) -> list[Arena]:
        return [a for a in self.arenas.values() if not a.practice and can_watch(self.bot, client.uid, a.id)]

    def shared_race(self, place: Place) -> Arena:
        """The race everyone in this voice channel shares."""
        arena_id = f"race:{place.arena_id}"
        arena = self.arenas.get(arena_id)
        if arena is None:
            arena = self.arenas[arena_id] = RaceArena(arena_id, f"{place.name} race", self.config.rules, place.server,
                                                      shared=True)
        arena.people = place.people
        return arena

    def private(self, client: Client, kind: str) -> Arena:
        arena_id = f"{kind}:{client.id}"
        arena = self.arenas.get(arena_id)
        if arena is None and kind == "race":
            arena = self.arenas[arena_id] = RaceArena(arena_id, "Race", self.config.rules)
        if arena is None:
            arena = self.arenas[arena_id] = Arena(arena_id, "Tutorial" if kind == "tutorial" else "Bot game",
                                                  self.config.rules, practice=True, solo=kind == "tutorial",
                                                  bots=3)
        return arena

    def shared_bots(self, place: Place) -> Arena:
        """The bot game everyone in this voice channel shares, so friends can ride against the bots together."""
        arena_id = f"bots:{place.arena_id}"
        arena = self.arenas.get(arena_id)
        if arena is None:
            arena = self.arenas[arena_id] = Arena(arena_id, f"{place.name} bot game", self.config.rules, place.server,
                                                  practice=True, bots=3, shared=True)
        arena.people = place.people
        return arena

    def place(self, client: Client, now: float) -> None:
        """Put a client in the arena their menu choice and voice channel give them, or none for the menu."""
        here = client.arena
        if here is not None and here.rides(client.id):
            return                          # keep the round on screen, through the grace period too
        place = find_place(self.bot, client.uid) if client.uid is not None else None
        client.voice = "Test channel" if client.uid is None else place.name if place else ""
        if client.mode == "race":
            if client.uid is None:          # test mode: every tab shares one race, as if in one voice channel
                place = Place(PRACTICE, "Test channel", "", 0)
            self.move(client, self.shared_race(place) if place is not None else self.private(client, "race"), seat=True)
            return
        if client.mode == "bots" and place is not None:
            self.move(client, self.shared_bots(place), seat=True)
            return
        if client.mode in ("tutorial", "bots"):
            self.move(client, self.private(client, client.mode), seat=True)
            return
        if client.mode == "menu":
            self.move(client, None)
            return
        if client.uid is None:
            arena = self.arenas.get(PRACTICE)
            if arena is None:
                arena = self.arenas[PRACTICE] = Arena(PRACTICE, "Test channel", self.config.rules, practice=True,
                                                      bots=0)
            self.move(client, arena, seat=True)
            return
        if place is not None and client.mode == "voice":
            arena = self.arenas.get(place.arena_id)
            if arena is None:
                arena = self.arenas[place.arena_id] = Arena(place.arena_id, place.name, self.config.rules, place.server)
            arena.name, arena.people = place.name, place.people
            self.move(client, arena, seat=True)
            return
        choices = self.watchable(client)
        arena = next((a for a in choices if a.id == client.watch), None) or (here if here in choices else None) \
            or next((a for a in choices if a.riding), None) or next(iter(choices), None)
        self.move(client, arena)

    def move(self, client: Client, arena: Optional[Arena], seat: bool = False) -> None:
        old = client.arena
        if old is not arena or not seat:
            client.arena = arena
            if old is not None:
                for seat_id in client.seats:
                    if not any(c.id == client.id and c.arena is old and c is not client for c in self.clients):
                        old.leave(seat_id)
                if isinstance(old, RaceArena) and old.riding:
                    for seat_id in client.seats:        # their bike rides on, straight, until they come back
                        if not any(c.id == client.id and c.arena is old and c is not client for c in self.clients):
                            old.control(seat_id, 0, False)
                elif not any(c.arena is old for c in self.clients):
                    self.arenas.pop(old.id, None)
        if arena is None:
            return
        if seat:
            arena.join(client.id, client.name)
        if old is not arena:
            if arena.round is not None and arena.riding:
                client.send(arena.snapshot())
            else:
                client.send({"t": "clear"})

    def sync(self, now: float) -> None:
        """Follow people between voice channels, and forget riders whose page is closed once their round is over."""
        for client in list(self.clients):
            self.place(client, now)
        mono = time.monotonic()
        for sender, offer in list(self.offers.items()):
            arena = self.arenas.get(offer.arena)
            if offer.until < mono or arena is None or sender not in arena.seats or offer.to not in arena.seats:
                del self.offers[sender]
        for arena in list(self.arenas.values()):
            if arena.practice:
                here = {s for c in self.clients if c.arena is arena for s in c.seats}
            else:
                here = {c.id for c in self.clients if c.arena is arena}
                for seat in list(arena.seats.values()):
                    place = find_place(self.bot, int(seat.id))
                    arena.set_present(seat.id, place is not None and place.arena_id == arena.id, now)
                    if place is not None and place.arena_id == arena.id:
                        arena.people = place.people
            for seat_id in [s for s in arena.seats if s not in here]:
                arena.leave(seat_id)

    def lobby(self, client: Client, now: float) -> dict:
        arena = client.arena
        out = {"t": "lobby", "me": client.id, "arena": None, "notice": client.notice, "mode": client.mode,
               "voice": client.voice}
        if client.uid is not None:
            out["arenas"] = [{"id": a.id, "name": a.name, "server": a.server, "riding": a.riding}
                             for a in self.watchable(client)]
        if arena is None:
            return out
        seat = arena.seats.get(client.id)
        riding = arena.riding
        mine = self.offers.get(client.id)
        out.update({
            "arena": arena.id, "name": arena.name, "server": arena.server, "riding": riding,
            "seat": seat is not None, "ready": bool(seat and seat.ready), "min": arena.rules.min_riders,
            "blocked": arena.blocked(seat) if seat else "Join a voice channel to ride.",
            "starts": None if arena.start_at is None else max(0, math.ceil(arena.start_at - now)),
            "grace": arena.grace_left(seat, now) if seat else None,
            "bots": arena.bots, "second": client.second, "practice": arena.practice, "solo": arena.solo,
            "race": isinstance(arena, RaceArena),
            "duel": None if arena.duel is None else {"a": arena.duel.a, "b": arena.duel.b, "amount": arena.duel.amount},
            "offers": [{"from": k, "amount": o.amount} for k, o in self.offers.items()
                       if o.to == client.id and o.arena == arena.id],
            "offer": ({"to": mine.to, "amount": mine.amount} if mine is not None and mine.arena == arena.id else None),
            "people": [{"id": s.id, "name": s.name, "color": s.color, "wins": s.wins,
                        "grace": arena.grace_left(s, now),
                        "riding": arena.rides(s.id)} for s in arena.seats.values()],
        })
        return out

    def push(self, now: float) -> None:
        for client in self.clients:
            text = json.dumps(self.lobby(client, now), separators=(",", ":"))
            if text != client.last_lobby:
                client.last_lobby = text
                client.send_text(text)

    def advance(self, now: float) -> bool:
        """Move every arena on to `now`. True if a round started or ended."""
        changed = False
        for arena in list(self.arenas.values()):
            before = arena.riding
            try:
                events = arena.update(now)
            except Exception:                   # noqa: BLE001 - one broken round mustn't stop the other arenas
                log.exception("Light cycles: a round failed")
                self.arenas.pop(arena.id, None)
                for client in self.clients:
                    if client.arena is arena:
                        client.arena = None     # the next sync gives them a fresh arena
                continue
            for event in events:
                if event["t"] == "end" and "duel" in event:
                    self.spawn(self.settle(arena.id, event))
                elif event["t"] == "duel-off":
                    for seat_id in (event["a"], event["b"]):
                        self.tell(seat_id, "The challenge is off: you both need to stay in the voice channel.")
            texts = [json.dumps(event, separators=(",", ":")) for event in events if event["t"] != "duel-off"]
            for client in self.clients:
                if client.arena is arena:
                    for text in texts:
                        client.send_text(text)
            changed = changed or arena.riding != before
        return changed

    async def _loop(self) -> None:
        """The clock. It runs only while someone has the page open."""
        synced = 0.0
        while self.clients:
            now = time.monotonic()
            due = now - synced >= SYNC_SECONDS
            if due:
                self.sync(now)
                synced = now
            if self.advance(now) or due or not any(a.riding for a in self.arenas.values()):
                self.push(now)
            wake = min([a.next_tick for a in self.arenas.values() if a.riding] + [now + IDLE_SECONDS])
            await asyncio.sleep(max(0.001, wake - time.monotonic()))
