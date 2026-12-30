"""Light cycles: the rules of the browser game. No Discord calls, no sockets and no clock of its own.

Bikes ride freely on a 3D arena: a position, a heading and a speed, steered left and right, faster while the rider
holds the throttle. Every bike leaves a light wall behind it, kept as a chain of short straight pieces. The arena has
a floor, raised mesas with ramps, sunken trenches with bridges over them, and a sunken launch bay where every round
starts. Bikes are shielded until they leave the bay, and the bay rises to flat ground once everyone is out.

`Round` is one race. `Arena` is what a group shares: who is ready, the countdown, the round, and the grace period for
a rider who leaves voice. Times are passed in as monotonic seconds, so tests need no waiting. `weblightcycle` connects
both to the web page and to Discord's voice channels; the page draws the arena from `Terrain.layout()`,
which grows with the number of riders.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Optional

AW, AH = 400, 260                   # arena size; the floor is at height 0
HW, HH = AW / 2, AH / 2
WALL = 1.7                          # light wall height
PIECE = 1.5                         # a new wall corner every this far
BIKE_H = 1.4
STEP_UP = 1.0                       # a ledge this high is ridden over, a higher one is a crash
STICK = 0.7                         # a drop this small keeps the bike on the ground (down a ramp)
GRAVITY = 45.0
CRUISE, TOP, ACCEL, BRAKE, STEER = 18.0, 40.0, 18.0, 10.0, 2.0
NOSE = 1.3                          # the front wheel, ahead of the bike's middle, is what hits things
PIT = -6.0                          # depth of the trenches and the launch bay
STEP = 1 / 60                       # the simulation's fixed step
SNAPSHOT_STEPS = 3                  # positions go to the browsers every 3 steps (20 a second)
COUNTDOWN = 3.0
BAY_SECONDS = 10.0                  # the bay rises after this long even if someone is still in it
BAY_RISE = 1.5
MAX_RIDERS = 8                      # one colour each; the page and the announcer have the same eight
MAX_BOTS = MAX_RIDERS - 1
MAX_POINTS = 6000                   # wall corners per bike; about 4 minutes at top speed
BUCKET = 10.0
BOT_NAMES = ("CLU", "Rinzler", "Sark", "Gem", "Castor", "Jarvis", "Dyson")
BOT_THINK = 0.12
BOT_REACH = 48.0
BOT_RAYS = (-1.1, -0.55, -0.22, 0.0, 0.22, 0.55, 1.1)
CAUSES = ("self", "other", "edge", "terrain", "voice")


@dataclass(frozen=True)
class Rules:
    min_riders: int = 2
    grace_seconds: int = 15
    start_seconds: int = 5      # from enough riders being ready to the round, so others can still join


# ---- the arena ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Zone:
    """A rectangle with a top surface. A solid (mesa, ramp, trench floor) fills from `bottom` to its top; a bridge is
    a thin deck with room under it. A ramp's top slopes along `axis` from height `ha` at `a` to `hb` at `b`."""
    kind: str
    x0: float
    x1: float
    z0: float
    z1: float
    top: float = 0.0
    bottom: float = -50.0
    axis: str = ""
    a: float = 0.0
    ha: float = 0.0
    b: float = 0.0
    hb: float = 0.0

    def inside(self, x: float, z: float) -> bool:
        return self.x0 <= x < self.x1 and self.z0 <= z < self.z1


def _ramp(kind, x0, x1, z0, z1, axis, a, ha, b, hb, bottom=-50.0) -> Zone:
    return Zone(kind, x0, x1, z0, z1, max(ha, hb), bottom, axis, a, ha, b, hb)


def build_zones() -> tuple[Zone, ...]:
    zones = [
        # The middle: a plateau with ramps on three sides.
        Zone("mesa", -40, 40, -25, 25, 8),
        _ramp("ramp", -70, -40, -8, 8, "x", -70, 0, -40, 8),
        _ramp("ramp", 40, 70, -8, 8, "x", 40, 8, 70, 0),
        _ramp("ramp", -8, 8, 25, 55, "z", 25, 8, 55, 0),
        # Corner mesas.
        Zone("mesa", 150, 192, -122, -86, 5),
        _ramp("ramp", 160, 182, -86, -60, "z", -86, 5, -60, 0),
        Zone("mesa", -192, -150, 86, 122, 5),
        _ramp("ramp", -182, -160, 60, 86, "z", 60, 0, 86, 5),
    ]
    # Two trenches, north to south, with a ramp at each end and two bridges over each (the tunnels).
    for x0, x1 in ((-128, -114), (114, 128)):
        zones += [
            Zone("trench", x0, x1, -110, 110),
            _ramp("tramp", x0, x1, -110, -86, "z", -110, 0, -86, PIT),
            Zone("tfloor", x0, x1, -86, 86, PIT),
            _ramp("tramp", x0, x1, 86, 110, "z", 86, PIT, 110, 0),
            Zone("bridge", x0, x1, -58, -22, 0, -0.8),
            Zone("bridge", x0, x1, 18, 62, 0, -0.8),
        ]
    # The launch bay, sunk into the south edge, and its ramp up to the floor.
    zones += [Zone("bay", -22, 22, 90, 126, PIT), _ramp("bayramp", -22, 22, 62, 90, "z", 62, 0, 90, PIT)]
    return tuple(zones)


ZONES = build_zones()
HOLES = frozenset(("mesa", "ramp", "trench", "bay", "bayramp"))      # where the floor at 0 isn't
BAY_AREA = Zone("bayarea", -22, 22, 62, 126)
BAY_Z = 116.0


def arena_scale(riders: int) -> float:
    """How much wider and longer the arena is for this many riders: the base size for two, 20% more for each one
    after that."""
    return 1 + 0.2 * max(0, riders - 2)


def scaled(zone: Zone, k: float) -> Zone:
    """The zone stretched across the floor by k. Heights stay, so ramps get gentler."""
    return Zone(zone.kind, zone.x0 * k, zone.x1 * k, zone.z0 * k, zone.z1 * k, zone.top, zone.bottom, zone.axis,
                zone.a * k, zone.ha, zone.b * k, zone.hb)


class Terrain:
    def __init__(self, scale: float = 1.0):
        self.scale = scale
        self.zones = tuple(scaled(z, scale) for z in ZONES)
        self.hw, self.hh = HW * scale, HH * scale
        self.bay_area = scaled(BAY_AREA, scale)
        self.bay_z = BAY_Z * scale
        zones = self.zones
        self.bay = 1.0                  # 1 = sunken, 0 = risen to flat ground
        self.cells: dict[tuple[int, int], list[Zone]] = {}
        for zone in zones:
            for cx in range(math.floor(zone.x0 / BUCKET), math.floor(zone.x1 / BUCKET) + 1):
                for cz in range(math.floor(zone.z0 / BUCKET), math.floor(zone.z1 / BUCKET) + 1):
                    self.cells.setdefault((cx, cz), []).append(zone)

    def top(self, zone: Zone, x: float, z: float) -> float:
        if zone.axis:
            k = ((x if zone.axis == "x" else z) - zone.a) / (zone.b - zone.a)
            h = zone.ha + (zone.hb - zone.ha) * min(1.0, max(0.0, k))
        else:
            h = zone.top
        return h * self.bay if zone.kind in ("bay", "bayramp") else h

    def ground(self, x: float, z: float, y: float) -> tuple[float, bool]:
        """(the surface to ride on, whether something solid is in the way) for a bike at (x, z) and height y."""
        if not (-self.hw <= x <= self.hw and -self.hh <= z <= self.hh):
            return -math.inf, True
        support, blocked, floor = -math.inf, False, True
        for zone in self.cells.get((math.floor(x / BUCKET), math.floor(z / BUCKET)), ()):
            if not zone.inside(x, z):
                continue
            if zone.kind in HOLES:
                floor = False
            if zone.kind == "trench":
                continue
            top = self.top(zone, x, z)
            if top <= y + STEP_UP:
                support = max(support, top)
            elif zone.bottom < y + BIKE_H:
                blocked = True
        if floor:
            if y + STEP_UP >= 0:
                support = max(support, 0.0)
            else:
                blocked = True
        return support, blocked

    def layout(self) -> dict:
        """The arena for the page to draw."""
        b = self.bay_area
        return {"w": AW * self.scale, "h": AH * self.scale, "pit": PIT, "wall": WALL, "bay": [b.x0, b.x1, b.z0, b.z1],
                "zones": [{"k": z.kind, "r": [z.x0, z.x1, z.z0, z.z1], "top": z.top, "bottom": z.bottom,
                           **({"ramp": [z.axis, z.a, z.ha, z.b, z.hb]} if z.axis else {})} for z in self.zones]}


# ---- riders and walls ---------------------------------------------------------------------------
@dataclass(eq=False)
class Rider:
    id: str
    name: str
    color: int
    bot: bool = False
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    h: float = -math.pi / 2         # heading: 0 is +x, and -pi/2 faces north (the bay's ramp)
    speed: float = 0.0
    vy: float = 0.0
    alive: bool = True
    safe: bool = True               # shielded until it leaves the launch bay
    steer: float = 0.0              # -1 full left to 1 full right; people send -1, 0 or 1
    room: float = BOT_REACH         # a bot's clear road ahead, for its throttle
    gas: bool = False
    think: float = 0.0
    pts: list = field(default_factory=list)
    sent: int = 0                   # how many of `pts` the browsers already have
    cause: str = ""
    by: Optional["Rider"] = None

    def public(self, upto: Optional[int] = None) -> dict:
        """Who the rider is, and their wall's corners up to `upto` (the rest come with the next positions)."""
        return {"id": self.id, "name": self.name, "color": self.color, "bot": self.bot, "alive": self.alive,
                "pts": [[round(v, 2) for v in p] for p in self.pts[:upto]]}

    def state(self) -> list:
        return [self.id, round(self.x, 2), round(self.y, 2), round(self.z, 2), round(self.h, 3), round(self.speed, 1),
                int(self.safe), int(self.vy != 0)]


@dataclass(eq=False)
class Piece:
    ax: float
    ay: float
    az: float
    bx: float
    by: float
    bz: float
    rider: Rider
    n: int


def bay_lanes(count: int) -> list[float]:
    """x for each bike, side by side across the bay."""
    gap = min(8.0, 36.0 / max(1, count - 1))
    return [(i - (count - 1) / 2) * gap for i in range(count)]


class Round:
    def __init__(self, riders: list[Rider], rng: Optional[random.Random] = None, terrain: Optional[Terrain] = None,
                 solo: bool = False):
        self.rng = rng or random.Random()
        self.solo = solo                # the tutorial: one bike, riding until it crashes
        self.terrain = terrain or Terrain()
        self.riders = riders
        self.clock = -COUNTDOWN
        self.buckets: dict[tuple[int, int], list[Piece]] = {}
        self.bay_up: Optional[float] = None
        self.steps = 0
        lanes = bay_lanes(len(riders))
        order = list(range(len(riders)))
        self.rng.shuffle(order)
        for rider, lane in zip(riders, (lanes[i] for i in order)):
            rider.x, rider.y, rider.z, rider.h = lane, PIT, self.terrain.bay_z, -math.pi / 2
            rider.pts = [[rider.x, rider.y, rider.z]]

    def rider(self, rider_id: str) -> Optional[Rider]:
        return next((r for r in self.riders if r.id == rider_id), None)

    @property
    def alive(self) -> list[Rider]:
        return [r for r in self.riders if r.alive]

    @property
    def over(self) -> bool:
        """One bike left, or only bots left: nobody should have to wait for bots to finish."""
        alive = self.alive
        if self.solo:
            return not alive
        return len(alive) <= 1 or all(r.bot for r in alive)

    # ---- walls ----
    def _add_piece(self, rider: Rider, a: list, b: list) -> None:
        piece = Piece(*a, *b, rider, len(rider.pts))
        for cx in range(math.floor(min(a[0], b[0]) / BUCKET), math.floor(max(a[0], b[0]) / BUCKET) + 1):
            for cz in range(math.floor(min(a[2], b[2]) / BUCKET), math.floor(max(a[2], b[2]) / BUCKET) + 1):
                self.buckets.setdefault((cx, cz), []).append(piece)

    def wall_hit(self, rider: Rider, px: float, pz: float, qx: float, qz: float, y: float
                 ) -> tuple[float, Optional[Rider]]:
        """(where along p→q a light wall is first crossed at height y, as a fraction, or inf; whose wall)."""
        best, owner, seen = math.inf, None, set()
        live = [Piece(*o.pts[-1], o.x, o.y, o.z, o, -1) for o in self.riders if o.alive and o is not rider]
        cells = (self.buckets.get((cx, cz), ())
                 for cx in range(math.floor((min(px, qx) - 1) / BUCKET), math.floor((max(px, qx) + 1) / BUCKET) + 1)
                 for cz in range(math.floor((min(pz, qz) - 1) / BUCKET), math.floor((max(pz, qz) + 1) / BUCKET) + 1))
        rx, rz = qx - px, qz - pz
        for piece in (p for cell in [*cells, live] for p in cell):
            if id(piece) in seen or not piece.rider.alive or (piece.rider is rider and piece.n >= len(rider.pts) - 2):
                continue
            seen.add(id(piece))
            sx, sz = piece.bx - piece.ax, piece.bz - piece.az
            d = rx * sz - rz * sx
            if abs(d) < 1e-9:
                continue
            t = ((piece.ax - px) * sz - (piece.az - pz) * sx) / d
            u = ((piece.ax - px) * rz - (piece.az - pz) * rx) / d
            if not (0 <= t <= 1 and 0 <= u <= 1) or t >= best:
                continue
            wy = piece.ay + (piece.by - piece.ay) * u
            if y + BIKE_H > wy and y < wy + WALL:       # a wall on another level is passed by
                best, owner = t, piece.rider
        return best, owner

    # ---- bots ----
    def bot_steer(self, rider: Rider) -> float:
        """Look along a fan of rays, following the ground, and turn towards the longest clear one."""
        best, score = 0.0, -math.inf
        for off in BOT_RAYS:
            a = rider.h + off
            cos, sin = math.cos(a), math.sin(a)
            y, d = rider.y, BOT_REACH
            s = 4.0
            while s <= BOT_REACH:
                support, blocked = self.terrain.ground(rider.x + cos * s, rider.z + sin * s, y)
                if blocked:
                    d = s - 4
                    break
                y = max(support, y - 6)
                s += 4.0
            if not rider.safe:
                hit, _ = self.wall_hit(rider, rider.x, rider.z, rider.x + cos * BOT_REACH, rider.z + sin * BOT_REACH,
                                       rider.y)
                d = min(d, hit * BOT_REACH)
            if off == 0:
                rider.room = d
            value = d - abs(off) * 4 + self.rng.random() * 2
            if value > score:
                best, score = off, value
        return max(-1.0, min(1.0, best * 2.2))

    # ---- one step ----
    def step(self, dt: float = STEP) -> list[Rider]:
        """Move every bike on by dt. Returns the bikes that crashed, each with its `cause` and `by`."""
        self.clock += dt
        self.steps += 1
        if self.clock < 0:
            return []
        crashed, moves = [], {}
        for r in self.alive:
            if r.bot:
                r.think -= dt
                if r.think <= 0:
                    r.steer, r.think = self.bot_steer(r), BOT_THINK
                r.gas = r.room > 30          # bots ease off when the road ahead is short
            r.speed = min(TOP, max(CRUISE, r.speed) + ACCEL * dt) if r.gas else max(CRUISE, r.speed - BRAKE * dt)
            grounded = r.vy == 0
            if grounded:                # no steering in the air
                r.h += r.steer * STEER * dt
            nx, nz = r.x + math.cos(r.h) * r.speed * dt, r.z + math.sin(r.h) * r.speed * dt
            fx, fz = nx + math.cos(r.h) * NOSE, nz + math.sin(r.h) * NOSE
            under, _ = self.terrain.ground(nx, nz, r.y)
            _, solid = self.terrain.ground(fx, fz, r.y)
            solid = solid or under == -math.inf
            if solid and r.safe:        # shielded: the bay's walls stop the bike instead
                r.speed = CRUISE
                continue
            hit, owner = (math.inf, None) if solid or r.safe else self.wall_hit(r, r.x, r.z, fx, fz, r.y)
            if solid or hit <= 1:
                out = abs(fx) > self.terrain.hw - 0.5 or abs(fz) > self.terrain.hh - 0.5
                r.cause = ("edge" if out else "terrain") if solid else "self" if owner is r else "other"
                r.by = owner
                crashed.append(r)
                continue
            y = r.y
            if grounded and under >= y - STICK:
                y = under                   # follow ramps up and down
            else:
                r.vy = min(r.vy, -0.01) - GRAVITY * dt
                y += r.vy * dt
                if y <= under:
                    y, r.vy = under, 0.0
            moves[r] = (nx, y, nz)
        for r in crashed:
            r.alive = False
        for r, (x, y, z) in moves.items():
            r.x, r.y, r.z = x, y, z
            if r.safe and not self.terrain.bay_area.inside(x, z):
                r.safe = False
            last = r.pts[-1]
            if math.dist(last, (x, y, z)) >= PIECE and len(r.pts) < MAX_POINTS:
                self._add_piece(r, last, [x, y, z])
                r.pts.append([x, y, z])
        self._raise_bay(dt)
        return crashed

    def _raise_bay(self, dt: float) -> None:
        if self.bay_up is None and (self.clock > BAY_SECONDS
                                    or not any(self.terrain.bay_area.inside(r.x, r.z) for r in self.alive)):
            self.bay_up = self.clock
        if self.bay_up is not None and self.terrain.bay > 0:
            self.terrain.bay = max(0.0, 1 - (self.clock - self.bay_up) / BAY_RISE)
            for r in self.alive:            # anyone still in the bay rises with it
                if self.terrain.bay_area.inside(r.x, r.z) and r.vy == 0:
                    r.y = self.terrain.ground(r.x, r.z, 0)[0]
                if self.terrain.bay == 0:   # a bike that stayed behind loses its shield with the bay, or it could
                    r.safe = False          # ride through the walls others left on their way out

    def remove(self, rider: Rider, cause: str) -> None:
        rider.alive, rider.cause, rider.by = False, cause, None


# ---- the arena a voice channel shares -------------------------------------------------------------
@dataclass
class Seat:
    """A person in an arena who may ride."""
    id: str
    name: str
    color: Optional[int] = None     # held while ready
    present: bool = True            # in this arena's voice channel
    away_since: Optional[float] = None
    wins: int = 0

    @property
    def ready(self) -> bool:
        return self.color is not None


@dataclass(frozen=True)
class Duel:
    """A challenge: two riders alone in a round, for `amount` Cipher Shards."""
    a: str
    b: str
    amount: int


class Arena:
    def __init__(self, arena_id: str, name: str, rules: Rules, server: str = "", practice: bool = False,
                 rng: Optional[random.Random] = None, solo: bool = False, bots: Optional[int] = None,
                 shared: bool = False):
        self.id, self.name, self.server, self.rules, self.practice = arena_id, name, server, rules, practice
        self.solo = solo                # the tutorial
        self.shared = shared            # a voice channel's bot game: more than one person may ride
        self.rng = rng or random.Random()
        self.seats: dict[str, Seat] = {}
        self.people = 0                 # humans in the voice channel, playing or not
        self.bots = 0 if solo or not practice else (1 if bots is None else max(0, min(MAX_BOTS, bots)))
        self.duel: Optional[Duel] = None
        self.round: Optional[Round] = None
        self.riding = False
        self.start_at: Optional[float] = None
        self.next_tick = 0.0

    # ---- people ----
    def join(self, seat_id: str, name: str) -> Seat:
        seat = self.seats.get(seat_id)
        if seat is None:
            seat = self.seats[seat_id] = Seat(seat_id, name)
        return seat

    def leave(self, seat_id: str) -> None:
        """Forget someone who closed the page. In a round their bike rides on, so a reload doesn't cost them it."""
        if not self.rides(seat_id):
            self.seats.pop(seat_id, None)

    def rides(self, seat_id: str) -> bool:
        rider = self.round.rider(seat_id) if self.riding else None
        return rider is not None and rider.alive

    def set_present(self, seat_id: str, present: bool, now: float) -> None:
        """Note whether someone is in the voice channel. Leaving takes a waiting rider off the ready list at once; in
        a round it starts the grace period."""
        seat = self.seats.get(seat_id)
        if seat is None:
            return
        seat.present = present
        if present:
            seat.away_since = None
        elif self.rides(seat_id):
            if seat.away_since is None:
                seat.away_since = now
        else:
            seat.color, seat.away_since = None, None

    def grace_left(self, seat: Seat, now: float) -> Optional[int]:
        if seat.away_since is None:
            return None
        return max(0, math.ceil(seat.away_since + self.rules.grace_seconds - now))

    @property
    def min_riders(self) -> int:
        return 1 if self.solo else self.rules.min_riders

    def blocked(self, seat: Seat) -> str:
        """Why this person can't get ready now, or an empty string."""
        if self.practice:
            return ""
        if not seat.present:
            return "Join a voice channel to ride."
        if self.people < self.rules.min_riders:
            need = self.rules.min_riders - self.people
            return f"Waiting for {need} more {'person' if need == 1 else 'people'} in this voice channel."
        return ""

    def set_ready(self, seat_id: str, ready: bool) -> str:
        """Get ready, or step back. Returns the reason when it's refused."""
        seat = self.seats.get(seat_id)
        if seat is None:
            return "You're watching."
        if self.riding:
            return "A round is running. You can join the next one."
        if self.duel is not None:
            if seat_id in (self.duel.a, self.duel.b) and not ready:
                self.duel, self.start_at = None, None       # stepping back calls the challenge off
                for s in self.seats.values():
                    s.color = None
                return ""
            return "A challenge is about to start. You can ride in the next round."
        if not ready:
            seat.color = None
            return ""
        reason = self.blocked(seat)
        if reason or seat.ready:
            return reason
        used = {s.color for s in self.seats.values()}
        free = [c for c in range(MAX_RIDERS) if c not in used]
        if not free:
            return f"The grid is full ({MAX_RIDERS} riders)."
        seat.color = free[0]
        return ""

    def start_duel(self, a: str, b: str, amount: int, now: float) -> str:
        """Begin a challenge's countdown: only these two ride. Returns the reason when it can't."""
        if self.riding or self.duel is not None:
            return "A round is running here. Try again when it ends."
        for seat_id in (a, b):
            seat = self.seats.get(seat_id)
            if seat is None or not seat.present:
                return "You both need to be in this voice channel with the game open."
        for seat in self.seats.values():
            seat.color = None
        self.seats[a].color, self.seats[b].color = 0, 1
        self.duel = Duel(a, b, amount)
        self.start_at = now + self.rules.start_seconds
        return ""

    def set_bots(self, count: int) -> None:
        if self.practice and not self.solo and not self.riding:
            self.bots = max(0, min(MAX_BOTS, count))

    def control(self, seat_id: str, steer: int, gas: bool) -> None:
        if self.rides(seat_id):
            rider = self.round.rider(seat_id)
            rider.steer, rider.gas = float(max(-1, min(1, steer))), gas

    # ---- time ----
    def update(self, now: float) -> list[dict]:
        """Move the arena on to `now`. Returns what everyone watching should be told, in order."""
        if self.riding:
            return self._ride(now)
        events = []
        ready = [s for s in self.seats.values() if s.ready]
        for seat in ready:
            if self.duel is not None and seat.id in (self.duel.a, self.duel.b):
                if not seat.present:            # left voice before the start: the challenge is off
                    seat.color = None
            elif self.blocked(seat):
                seat.color = None
        ready = [s for s in ready if s.ready]
        if self.duel is not None and len(ready) < 2:
            events.append({"t": "duel-off", "a": self.duel.a, "b": self.duel.b})
            self.duel = None
            for seat in ready:
                seat.color = None
            ready = []
        bots = 0 if self.duel is not None else self.bots
        if not ready or len(ready) + bots < self.min_riders:
            self.start_at = None
            return events
        if self.start_at is None:
            # A shared bot game waits like a voice round once a second person is there, so they can get ready too.
            wait = not self.practice or (self.shared and len(self.seats) > 1)
            self.start_at = now + (self.rules.start_seconds if wait else 0)
        if now < self.start_at:
            return events
        self.start_at = None
        self._start_round(ready, bots)
        self.riding = True
        self.next_tick = now
        return events + [self.snapshot()]

    def _start_round(self, ready: list[Seat], bots: int) -> None:
        riders = [Rider(s.id, s.name, s.color) for s in ready]
        free = [c for c in range(MAX_RIDERS) if c not in {s.color for s in ready}]
        riders += [Rider(f"bot:{name}", name, color, bot=True) for name, color in zip(BOT_NAMES[:bots], free)]
        self.round = Round(riders, rng=self.rng, terrain=Terrain(arena_scale(len(riders))), solo=self.solo)
        for r in riders:
            r.sent = len(r.pts)

    def snapshot(self) -> dict:
        """The whole round, for its start and for someone who opens the page during it."""
        rnd = self.round
        return {"t": "round", "c": round(rnd.clock, 3), "bay": rnd.terrain.bay, "arena": rnd.terrain.layout(),
                "riders": [{**r.public(r.sent), "s": r.state()} for r in rnd.riders]}

    def _state(self) -> dict:
        rnd, new = self.round, {}
        for r in rnd.riders:
            if r.sent < len(r.pts):
                new[r.id] = [[round(v, 2) for v in p] for p in r.pts[r.sent:]]
                r.sent = len(r.pts)
        return {"t": "s", "c": round(rnd.clock, 3), "bay": round(rnd.terrain.bay, 3),
                "r": [r.state() for r in rnd.alive], "p": new}

    def _ride(self, now: float) -> list[dict]:
        events = []
        rnd = self.round
        for seat in self.seats.values():
            if seat.away_since is not None and self.grace_left(seat, now) == 0 and self.rides(seat.id):
                rider = rnd.rider(seat.id)
                rnd.remove(rider, "voice")
                events.append(self._out(rider))
        # A busy moment in the bot shouldn't make the bikes jump ahead, so lost time is dropped, not caught up.
        if now - self.next_tick > 0.25:
            self.next_tick = now
        while not rnd.over and now >= self.next_tick:
            crashed = rnd.step()
            self.next_tick += STEP
            events += [self._out(r) for r in crashed]
            if rnd.steps % SNAPSHOT_STEPS == 0:
                events.append(self._state())
        if rnd.over:
            events += [self._state(), self._finish()]
        return events

    def _out(self, rider: Rider) -> dict:
        return {"t": "out", "c": round(self.round.clock, 3), "id": rider.id, "cause": rider.cause,
                "by": rider.by.id if rider.by is not None else None,
                "at": [round(rider.x, 2), round(rider.y, 2), round(rider.z, 2)]}

    def _finish(self) -> dict:
        self.riding = False
        alive = self.round.alive
        if self.solo:
            winner, text = None, "Derezzed. That's the tutorial done."
        elif not alive:
            winner, text = None, "Draw. Nobody is left on the grid."
        elif len(alive) > 1:
            winner, text = None, "The bots win."
        else:
            winner, text = alive[0].id, f"{alive[0].name} wins."
            if winner in self.seats:
                self.seats[winner].wins += 1
        for seat in self.seats.values():
            seat.color, seat.away_since = None, None
        end = {"t": "end", "c": round(self.round.clock, 3), "winner": winner,
               "color": alive[0].color if len(alive) == 1 and not self.solo else None, "text": text}
        if self.duel is not None:
            end["duel"] = {"a": self.duel.a, "b": self.duel.b, "amount": self.duel.amount}
            self.duel = None
        return end
