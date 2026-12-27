"""The light cycle page at /lightcycle: sockets, login and voice channels around the rules in `lightcycle`.

It runs in the bot's process, because that is where Discord's live voice information is. Everyone in one voice channel
shares one arena. Other members can watch the arenas of channels they can see. Browsers send their steering, throttle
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
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from aiohttp import WSCloseCode, WSMsgType, web

from . import announcer
from .cogs.voice import trackable
from .lightcycle import Arena, Rules, Terrain

log = logging.getLogger("mcp")

PATH = "/lightcycle"
VOICE_PATH = PATH + "?voice=1"          # the real rules, on a bot that is in test mode
LOGIN_TARGETS = {"lightcycle": PATH, "lightcycle-voice": VOICE_PATH}     # /login?next=, the only places it may return to
FILES = Path(__file__).parent / "data"
PRACTICE = "practice"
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


class Lightcycle:
    def __init__(self, bot, config: LightcycleConfig, webapp):
        self.bot, self.config, self.webapp = bot, config, webapp
        self.arenas: dict[str, Arena] = {}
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
        ])
        app.on_startup.append(self.startup)
        app.on_shutdown.append(self.shutdown)

    async def startup(self, app: web.Application) -> None:
        self.record_task = asyncio.create_task(announcer.keep_recording(self.clips))

    async def shutdown(self, app: web.Application) -> None:
        """Close open pages first: aiohttp would otherwise wait for them and hold up the bot's stop."""
        for task in (self.loop_task, self.record_task):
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
                raise web.HTTPFound("/login?next=" + ("lightcycle-voice" if "voice" in request.query else "lightcycle"))
            if member_name(self.bot, session["uid"]) is None:
                return self.webapp._page("Light cycles", "<h1>Members only</h1><p>Light cycles is for members of a "
                                                         "server this bot is in.</p>", session)
        return web.FileResponse(FILES / "lightcycle.html", headers=HEADERS)

    async def file(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(FILES / ("lightcycle.js" if request.path.endswith(".js") else "lightcycle.css"),
                                headers=HEADERS)

    async def voice(self, request: web.Request) -> web.StreamResponse:
        """An announcer clip. No login needed: they're the same fixed lines for everyone."""
        path = self.clips.file(request.match_info["key"])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "public, max-age=86400"})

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
                         "arena": Terrain.layout(), "lines": announcer.all_lines(), "voice": self.clips.ready()})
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
            client.watch = str(data.get("id", ""))[:64]
            self.place(client, time.monotonic())
        self.push(time.monotonic())

    # ---- arenas ----
    def watchable(self, client: Client) -> list[Arena]:
        return [a for a in self.arenas.values() if not a.practice and can_watch(self.bot, client.uid, a.id)]

    def place(self, client: Client, now: float) -> None:
        """Put a client in the arena they belong to: their voice channel's, or one to watch."""
        if client.uid is None:
            arena = self.arenas.get(PRACTICE)
            if arena is None:
                arena = self.arenas[PRACTICE] = Arena(PRACTICE, "Practice grid", self.config.rules, practice=True)
            self.move(client, arena, seat=True)
            return
        here = client.arena
        if here is not None and here.rides(client.id):
            return                          # keep the round on screen through the grace period
        place = find_place(self.bot, client.uid)
        if place is not None:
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
                if not any(c.arena is old for c in self.clients):
                    self.arenas.pop(old.id, None)
        if arena is None:
            return
        if seat:
            arena.join(client.id, client.name)
        if old is not arena:
            if arena.round is not None and arena.riding:
                client.send(arena.snapshot(time.monotonic()))
            else:
                client.send({"t": "clear"})

    def sync(self, now: float) -> None:
        """Follow people between voice channels, and forget riders whose page is closed once their round is over."""
        for client in list(self.clients):
            self.place(client, now)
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
        out = {"t": "lobby", "me": client.id, "arena": None, "notice": client.notice}
        if client.uid is not None:
            out["arenas"] = [{"id": a.id, "name": a.name, "server": a.server, "riding": a.riding}
                             for a in self.watchable(client)]
        if arena is None:
            return out
        seat = arena.seats.get(client.id)
        riding = arena.riding
        out.update({
            "arena": arena.id, "name": arena.name, "server": arena.server, "riding": riding,
            "seat": seat is not None, "ready": bool(seat and seat.ready), "min": arena.rules.min_riders,
            "blocked": arena.blocked(seat) if seat else "Join a voice channel to ride.",
            "starts": None if arena.start_at is None else max(0, math.ceil(arena.start_at - now)),
            "grace": arena.grace_left(seat, now) if seat else None,
            "bots": arena.bots, "second": client.second,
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
            texts = [json.dumps(event, separators=(",", ":")) for event in events]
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
