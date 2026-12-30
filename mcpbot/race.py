"""Light cycle race mode: riders share one endless course while hunters try to capture them.

No Discord calls here. The bot runs every race (the course, the hunters, light walls, bumps and captures) and the page
draws what it is sent, so everyone in a voice channel sees the same race. Riders pass through each other: it's all of
them against the hunters, ranked by how far each gets.
"""
from __future__ import annotations

import math
import random
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Optional

from .lightcycle import COUNTDOWN, Arena, Seat

W, HALF = 34.0, 17.0                # course width; u is the distance across it from the middle line
BIKE_H, STEP_UP, STICK, GRAVITY = 1.4, 1.0, 0.7, 45.0
CRUISE, TOP, ACCEL, BRAKE, STEER, ASSIST = 24.0, 46.0, 16.0, 10.0, 2.2, 0.7
DECK, PIT = 6.0, -5.0
STEP, SNAPSHOT_STEPS = 1 / 60, 3
GRAB_R, HIT_R, GRAB_TIME, NEAR_Y = 3.6, 2.5, 2.0, 2.2
WALL, PIECE, WALL_LIFE, POWER = 1.7, 1.5, 6.0, 8.0     # a rider's light wall: 8 s of power, pieces fade after 6 s
CELL = 8.0                          # wall pieces are kept in buckets this long along the course, to test only nearby ones
AHEAD, BEHIND = 700.0, 150.0        # course kept ahead of the leader and behind the last rider
MAX_HUNTERS = 12
OPEN_ROAD = ("flat", "climb", "jump")


def clamp(v: float, a: float, b: float) -> float:
    return max(a, min(b, v))


def centre(z: float) -> float:
    return 34 * math.sin(z / 210) + 14 * math.sin(z / 97 + 1)


def slope(z: float) -> float:
    return 34 / 210 * math.cos(z / 210) + 14 / 97 * math.cos(z / 97 + 1)


def track_angle(z: float) -> float:
    """The road's heading at z (bikes head along +z)."""
    return math.atan2(1, slope(z))


def ramp(z: float, a: float, ha: float, b: float, hb: float) -> float:
    return ha + (hb - ha) * clamp((z - a) / (b - a), 0, 1)


# ---- the course ----------------------------------------------------------------------------------
@dataclass
class Piece:
    kind: str
    z0: float
    z1: float
    side: int                       # which side an overpass climbs
    walls: dict                     # {-1: kind, 1: kind}: "bounce" (red) or "crash" (bright blue)

    def public(self) -> list:
        return [self.kind, round(self.z0, 2), round(self.z1, 2), self.side, self.walls[-1], self.walls[1]]

    def surfaces(self, z: float, u: float) -> list[tuple[float, float]]:
        """What is solid here, as (top, bottom) pairs."""
        s = z - self.z0
        if self.kind == "climb":        # up a ramp onto a raised deck, along it, and down again
            return [(ramp(s, 0, 0, 30, DECK) if s < 30 else DECK if s < 90 else ramp(s, 90, DECK, 120, 0), -1)]
        if self.kind == "jump":         # a kicker that throws you into the air
            return [(ramp(s, 20, 0, 40, 3.5) if 20 <= s < 40 else 0, -1)]
        if self.kind == "overpass":     # one side climbs to a deck that ends in a drop; the other stays low
            if self.side * u <= 0 or s < 10 or s >= 120:
                return [(0, -1)]
            if s < 45:
                return [(ramp(s, 10, 0, 45, DECK), -1)]
            return [(DECK, DECK - 0.8), (0, -1)]
        if self.kind == "dip":          # down into a covered tunnel and back up; ride over the roof or dive under
            floor = (ramp(s, 0, 0, 25, PIT) if s < 25 else PIT if s < 85 else ramp(s, 85, PIT, 110, 0), -1)
            return [(0, -0.6), floor] if 25 <= s < 85 else [floor]
        return [(0, -1)]


LENGTHS = {"climb": 120, "jump": 70, "overpass": 130, "dip": 110, "tunnel": 90}
FEATURES = ("flat", "climb", "jump", "overpass", "overpass", "dip", "tunnel")


class Course:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self.pieces: list[Piece] = []
        self.starts: list[float] = []
        self.sent = 0                   # pieces the browsers already have

    def wall_kinds(self, z0: float) -> dict:
        """Red walls only at first, then more bright blue ones the further the race goes."""
        odds = 0 if z0 < 250 else min(0.6, 0.3 + z0 / 4000)
        return {-1: "crash" if self.rng.random() < odds else "bounce", 1: "crash" if self.rng.random() < odds else "bounce"}

    def _push(self, p: Piece) -> None:
        self.pieces.append(p)
        self.starts.append(p.z0)

    def add(self) -> None:
        z0 = self.pieces[-1].z1 if self.pieces else -60.0
        first = z0 < 200
        kind = "flat" if first else self.rng.choice(FEATURES)
        length = 260 if first else LENGTHS.get(kind) or 50 + self.rng.random() * 50
        p = Piece(kind, z0, z0 + length, -1 if self.rng.random() < 0.5 else 1, self.wall_kinds(z0))
        if self.pieces and self.pieces[-1].kind != "flat" and kind != "flat":     # a breather between features
            self._push(Piece("flat", z0, z0 + 30, 1, self.pieces[-1].walls))
            p.z0, p.z1 = p.z0 + 30, p.z1 + 30
        self._push(p)

    def extend(self, to: float) -> None:
        while not self.pieces or self.pieces[-1].z1 < to:
            self.add()

    def trim(self, behind: float) -> None:
        """Forget road everyone has left behind. Pieces the browsers haven't been sent are kept."""
        drop = 0
        while drop < min(self.sent, len(self.pieces) - 1) and self.pieces[drop].z1 < behind:
            drop += 1
        if drop:
            del self.pieces[:drop], self.starts[:drop]
            self.sent -= drop

    def piece_at(self, z: float) -> Optional[Piece]:
        i = bisect_right(self.starts, z) - 1
        if i < 0:
            return None
        p = self.pieces[i]
        return p if z < p.z1 else None

    def surfaces(self, z: float, u: float) -> list[tuple[float, float]]:
        p = self.piece_at(z)
        return p.surfaces(z, u) if p else [(0, -1)]

    def ground(self, z: float, u: float, y: float) -> tuple[float, bool]:
        """The surface to ride on at height y, and whether something solid is in the way."""
        support, blocked = -math.inf, False
        for top, bottom in self.surfaces(z, u):
            if top <= y + STEP_UP:
                support = max(support, top)
            elif bottom < y + BIKE_H:
                blocked = True
        return support, blocked

    def wall_at(self, z: float, side: int) -> str:
        p = self.piece_at(z)
        return p.walls[side] if p else "bounce"

    def new(self) -> list[list]:
        out = [p.public() for p in self.pieces[self.sent:]]
        self.sent = len(self.pieces)
        return out


# ---- bikes --------------------------------------------------------------------------------------
@dataclass(eq=False)
class Bike:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    h: float = math.pi / 2
    speed: float = 0.0
    vy: float = 0.0
    steer: float = 0.0
    px: float = 0.0                 # a bump's shove, fading
    pz: float = 0.0


@dataclass(eq=False)
class Racer(Bike):
    id: str = ""
    name: str = ""
    color: int = 0
    gas: bool = False
    alive: bool = True
    cause: str = ""
    grab: float = 0.0               # how close the hunters are to capturing this rider, 0 to 1
    kos: int = 0
    wall_on: bool = False
    power: float = 1.0
    last: Optional[tuple] = None    # where the wall piece still growing behind the bike starts
    pieces: list = field(default_factory=list)      # [ax, ay, az, bx, by, bz, t]
    sent: int = 0
    bot: bool = False               # race riders are all people; kept so the page treats them like arena riders

    @property
    def dist(self) -> int:
        return max(0, round(self.z))

    def state(self) -> list:
        live = [round(v, 2) for v in self.last] if self.wall_on and self.last else []
        return [self.id, round(self.x, 2), round(self.y, 2), round(self.z, 2), round(self.h, 3), round(self.speed, 1),
                int(self.vy != 0), round(self.grab, 2), int(self.wall_on), round(self.power, 2), self.steer, self.kos,
                live]

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "color": self.color, "bot": False, "alive": self.alive,
                "dist": self.dist, "kos": self.kos}


@dataclass(eq=False)
class Hunter(Bike):
    id: int = 0
    target: str = ""
    side: int = 1                   # which side of its target it pulls alongside
    wits: float = 0.7               # how often it notices a light wall in time
    want: float = CRUISE
    think: float = 0.0
    dodge: int = 0
    stun: float = 0.0
    bump_wait: float = 0.0
    enter: Optional[dict] = None    # riding in from off the course: its outside lane, kicker and landing
    gone: bool = False

    def state(self) -> list:
        return [self.id, round(self.x, 2), round(self.y, 2), round(self.z, 2), round(self.h, 3), round(self.speed, 1),
                int(self.enter is not None), int(self.stun > 0)]

    def public(self) -> dict:
        e = self.enter
        return {"id": self.id, "target": self.target,
                "enter": None if e is None else {k: round(e[k], 2) for k in ("from", "kick", "out")}}


def lanes(count: int) -> list[float]:
    gap = min(4.0, (W - 8) / max(1, count - 1))
    return [(i - (count - 1) / 2) * gap for i in range(count)]


class Race:
    def __init__(self, riders: list[Racer], rng: Optional[random.Random] = None):
        self.rng = rng or random.Random()
        self.course = Course(self.rng)
        self.course.extend(AHEAD)
        self.riders = riders
        self.hunters: list[Hunter] = []
        self.clock = -COUNTDOWN
        self.steps = 0
        self.spawn_in = 4.0
        self.next_id = 1
        self.buckets: dict[int, list] = {}
        self.pending: list[dict] = []   # riders who left between steps, told with the next update
        order = list(range(len(riders)))
        self.rng.shuffle(order)
        for rider, u in zip(riders, (lanes(len(riders))[i] for i in order)):
            rider.x, rider.y, rider.z, rider.h = centre(0) + u, 0.0, 0.0, track_angle(0)

    def rider(self, rider_id: str) -> Optional[Racer]:
        return next((r for r in self.riders if r.id == rider_id), None)

    @property
    def alive(self) -> list[Racer]:
        return [r for r in self.riders if r.alive]

    @property
    def over(self) -> bool:
        return not self.alive

    def remove(self, rider: Racer, cause: str) -> None:
        rider.alive, rider.cause, rider.wall_on, rider.last = False, cause, False, None

    def leave(self, rider: Racer) -> None:
        """A rider who chose to stop: out at once, so they can start again once the race ends."""
        if rider.alive:
            self.pending.append(self._out(rider, "left"))

    def toggle_wall(self, rider: Racer) -> None:
        if not rider.alive or self.clock < 0:
            return
        rider.wall_on = not rider.wall_on and rider.power > 0.05
        rider.last = (rider.x, rider.y, rider.z) if rider.wall_on else None

    # ---- moving ----
    def move(self, b: Bike, dt: float, hunter: bool) -> str:
        """Move a bike by dt along the course: steering, throttle, ramps, falls and the course walls."""
        c = self.course
        grounded, track = b.vy == 0, track_angle(b.z)
        if hunter:
            b.speed += clamp(b.want - b.speed, -30 * dt, 30 * dt)
        else:
            b.speed = min(TOP, max(CRUISE, b.speed) + ACCEL * dt) if b.gas else max(CRUISE, b.speed - BRAKE * dt)
        if grounded or hunter:
            b.h += b.steer * STEER * dt
            if not b.steer and not hunter:      # a light pull along the road
                b.h += clamp(track - b.h, -ASSIST * dt, ASSIST * dt)
        b.h = track + clamp(b.h - track, -1.2, 1.2)
        fade = math.exp(-dt * 2.5)
        b.px, b.pz = b.px * fade, b.pz * fade
        nx = b.x + (math.cos(b.h) * b.speed + b.px) * dt
        nz = b.z + (math.sin(b.h) * b.speed + b.pz) * dt
        u = nx - centre(nz)
        support, blocked = c.ground(nz, u, b.y)
        edge = abs(u) > HALF - 0.9
        if edge and c.wall_at(nz, 1 if u > 0 else -1) == "crash":
            b.x, b.z = nx, nz
            return "crash"
        if edge or blocked:                 # a red wall or a raised side: bounce off it
            into = (1 if u > 0 else -1) if edge else (math.copysign(1, u - (b.x - centre(b.z))) or 1)
            b.h = track - (b.h - track) * 0.6 - into * 0.05
            b.x = centre(b.z) + clamp(b.x - centre(b.z), -HALF + 1, HALF - 1)
            b.speed *= 0.95 if hunter else 0.88
            return "bounce"
        y = b.y
        if grounded and support >= y - STICK:
            y = support
        else:
            b.vy = min(b.vy, -0.01) - GRAVITY * dt
            y += b.vy * dt
            if y <= support:
                y, b.vy = support, 0.0
        b.x, b.y, b.z = nx, y, nz
        return ""

    # ---- light walls ----
    def _cells(self, az: float, bz: float) -> range:
        return range(math.floor(min(az, bz) / CELL), math.floor(max(az, bz) / CELL) + 1)

    def _run_wall(self, r: Racer, dt: float) -> None:
        if r.wall_on:
            r.power -= dt / POWER
            if r.power <= 0:
                r.power, r.wall_on, r.last = 0.0, False, None
        else:
            r.power = min(1.0, r.power + dt / (POWER * 2))
        if r.wall_on and r.alive:
            here = (r.x, r.y, r.z)
            if r.last is None:
                r.last = here
            elif math.hypot(here[0] - r.last[0], here[2] - r.last[2]) >= PIECE:
                piece = [*r.last, *here, self.clock]
                r.pieces.append(piece)
                for k in self._cells(piece[2], piece[5]):
                    self.buckets.setdefault(k, []).append((piece, r))
                r.last = here
        while r.pieces and self.clock - r.pieces[0][6] > WALL_LIFE:
            old = r.pieces.pop(0)
            r.sent = max(0, r.sent - 1)
            for k in self._cells(old[2], old[5]):
                bucket = self.buckets.get(k, [])
                bucket[:] = [e for e in bucket if e[0] is not old]
                if not bucket:
                    self.buckets.pop(k, None)

    def crosses(self, px: float, pz: float, qx: float, qz: float, y: float) -> Optional[Racer]:
        """Whose light wall going from p to q at height y crosses, the pieces still growing behind bikes included."""
        seen = set()
        near = [e for k in self._cells(pz, qz) for e in self.buckets.get(k, ())]
        near += [((*r.last, r.x, r.y, r.z), r) for r in self.riders if r.wall_on and r.last]
        rx, rz = qx - px, qz - pz
        for w, owner in near:
            if id(w) in seen:
                continue
            seen.add(id(w))
            sx, sz = w[3] - w[0], w[5] - w[2]
            d = rx * sz - rz * sx
            if abs(d) < 1e-9:
                continue
            t = ((w[0] - px) * sz - (w[2] - pz) * sx) / d
            s = ((w[0] - px) * rz - (w[2] - pz) * rx) / d
            if 0 <= t <= 1 and 0 <= s <= 1:
                wy = w[1] + (w[4] - w[1]) * s
                if y + BIKE_H > wy and y < wy + WALL:
                    return owner
        return None

    # ---- hunters ----
    def _targets(self) -> list[Racer]:
        """Riders that can take another hunter, fewest hunters first; the one furthest ahead breaks ties."""
        count = {r.id: 0 for r in self.alive}
        for h in self.hunters:
            if h.target in count:
                count[h.target] += 1
        room = [r for r in self.alive if count[r.id] < min(6, 2 + int(r.z // 500))]
        return sorted(room, key=lambda r: (count[r.id], -r.z))

    def spawn(self) -> Optional[Hunter]:
        """A hunter rides in along a lane outside the course, hits a kicker and jumps over the wall ahead of its rider."""
        if len(self.hunters) >= MAX_HUNTERS:
            return None
        for target in self._targets():          # the next rider along may have open road where the first has none
            h = self._spawn_at(target)
            if h is not None:
                return h
        return None

    def _spawn_at(self, target: Racer) -> Optional[Hunter]:
        side = -1 if self.rng.random() < 0.5 else 1
        speed = max(CRUISE, target.speed) + 6
        land = target.z + 60 + self.rng.random() * 40
        kick = land - 24
        start = kick - speed * 1.3
        for z in (kick - 10, kick, land, land + 20):      # land on open road, not in a tunnel or by a deck
            p = self.course.piece_at(z)
            if p is None or p.kind not in OPEN_ROAD:
                return None
        out, inn = side * (HALF + 9), side * (HALF - 5)
        h = Hunter(x=centre(start) + out, z=start, h=track_angle(start), speed=speed, id=self.next_id,
                   target=target.id, side=-1 if self.rng.random() < 0.5 else 1, wits=0.55 + self.rng.random() * 0.35)
        h.enter = {"from": start, "kick": kick, "land": land, "out": out, "inn": inn,
                   "y1": self.course.surfaces(land, inn)[0][0]}
        self.next_id += 1
        self.hunters.append(h)
        return h

    def _jump_in(self, h: Hunter, dt: float) -> None:
        e = h.enter
        px, pz = h.x, h.z
        h.z += h.speed * dt
        if h.z < e["kick"]:
            h.x, h.y, h.h = centre(h.z) + e["out"], ramp(h.z, e["kick"] - 10, 0, e["kick"], 3), track_angle(h.z)
            return
        f = clamp((h.z - e["kick"]) / (e["land"] - e["kick"]), 0, 1)
        peak = 7 + max(0, e["y1"])
        h.x = centre(h.z) + e["out"] + (e["inn"] - e["out"]) * f
        h.y = 3 + (e["y1"] - 3) * f + peak * 4 * f * (1 - f)
        h.h = math.atan2(h.z - pz, h.x - px)
        if f >= 1:
            h.y, h.vy, h.enter, h.h, h.want = e["y1"], 0.0, None, track_angle(h.z), h.speed

    def _steer(self, h: Hunter, me: Racer, dt: float) -> None:
        """Pull in alongside its rider and hold there, which is what captures; dodge light walls it notices."""
        t = track_angle(me.z)
        side_x, side_z = math.sin(t) * h.side * 2.8, -math.cos(t) * h.side * 2.8
        lead = min(12, math.hypot(me.x - h.x, me.z - h.z) * 0.4)
        tz = me.z + side_z + math.sin(me.h) * lead
        tx = centre(tz) + clamp(me.x + side_x + math.cos(me.h) * lead - centre(tz), -HALF + 3, HALF - 3)
        d = math.atan2(tz - h.z, tx - h.x) - h.h
        d = math.atan2(math.sin(d), math.cos(d))
        h.steer = clamp(d * 3, -1, 1)
        h.think -= dt
        if h.think <= 0:
            h.think = 0.15

            def look(a: float) -> bool:
                return self.crosses(h.x, h.z, h.x + math.cos(a) * 9, h.z + math.sin(a) * 9, h.y) is not None
            if look(h.h) and self.rng.random() < h.wits:
                h.dodge = -1 if not look(h.h - 0.6) else 1 if not look(h.h + 0.6) else 0
            else:
                h.dodge = 0
        if h.dodge:
            h.steer = h.dodge
        if h.stun > 0:                  # a bumped hunter wobbles off before it can turn back in
            h.steer = 0
        h.want = clamp(me.speed + (me.z + side_z - h.z) * 0.8, 8, TOP + 6)

    def _ko(self, h: Hunter, by: Optional[Racer], how: str) -> dict:
        h.gone = True
        if by is not None:
            by.kos += 1
        return {"t": "ko", "c": round(self.clock, 3), "id": h.id, "by": by.id if by else None, "how": how,
                "at": [round(h.x, 2), round(h.y, 2), round(h.z, 2)]}

    def _out(self, r: Racer, cause: str) -> dict:
        self.remove(r, cause)
        return {"t": "out", "c": round(self.clock, 3), "id": r.id, "cause": cause, "dist": r.dist, "kos": r.kos,
                "at": [round(r.x, 2), round(r.y, 2), round(r.z, 2)]}

    # ---- a step ----
    def step(self, dt: float = STEP) -> list[dict]:
        """Move the race on by dt. Returns what happened, in order."""
        self.clock += dt
        self.steps += 1
        if self.clock < 0:
            return []
        events = []
        alive = self.alive
        for r in alive:
            if self.move(r, dt, False) == "crash":
                events.append(self._out(r, "crash"))
        alive = self.alive
        if not alive:
            return events
        lead = max(r.z for r in alive)
        self.spawn_in -= dt
        if self.spawn_in <= 0:
            h = self.spawn()
            gap = max(2.5, 5 - lead / 600) / math.sqrt(len(alive))
            self.spawn_in = gap if h else 0.5
            if h:
                events.append({"t": "hunter", "c": round(self.clock, 3), **h.public()})
        for r in self.riders:
            self._run_wall(r, dt)
        near = {r.id: math.inf for r in alive}
        by_id = {r.id: r for r in alive}
        for h in self.hunters:
            if h.enter is not None:
                self._jump_in(h, dt)
                continue
            me = by_id.get(h.target)
            if me is None:                  # its rider is out: go after another
                pick = min(alive, key=lambda r: abs(r.z - h.z))
                h.target, me = pick.id, pick
            self._steer(h, me, dt)
            px, pz, py = h.x, h.z, h.y
            if self.move(h, dt, True) == "crash":
                events.append(self._ko(h, me, "crash"))
                continue
            owner = self.crosses(px, pz, h.x, h.z, py)
            if owner is not None:
                events.append(self._ko(h, owner, "wall"))
                continue
            h.bump_wait, h.stun = max(0.0, h.bump_wait - dt), max(0.0, h.stun - dt)
            for r in alive:
                dx, dz, dy = h.x - r.x, h.z - r.z, abs(h.y - r.y)
                if dy >= NEAR_Y:
                    continue
                d = math.hypot(dx, dz)
                if d < HIT_R:
                    nx, nz = dx / (d or 1), dz / (d or 1)
                    h.x, h.z = r.x + nx * HIT_R, r.z + nz * HIT_R
                    # Ramming knocks back its hold and shoves it away, maybe into a blue wall. Only a light wall
                    # derezzes it.
                    closing = (math.cos(r.h) * r.speed - math.cos(h.h) * h.speed) * nx \
                        + (math.sin(r.h) * r.speed - math.sin(h.h) * h.speed) * nz
                    if closing > 2.5 and not h.bump_wait:
                        shove = 14 + closing * 2
                        h.px, h.pz, h.stun, h.bump_wait = nx * shove, nz * shove, 0.7, 0.5
                        r.grab = max(0.0, r.grab - 0.4)
                        events.append({"t": "bump", "c": round(self.clock, 3), "id": h.id, "by": r.id,
                                       "at": [round(h.x, 2), round(h.y, 2), round(h.z, 2)]})
                near[r.id] = min(near[r.id], d)
                if d < GRAB_R and not h.stun:
                    r.grab += dt / GRAB_TIME
            if me.z - h.z > 160:
                h.gone = True
        self.hunters = [h for h in self.hunters if not h.gone]
        for r in alive:
            if near[r.id] > GRAB_R:
                r.grab = max(0.0, r.grab - dt * 0.4)
            if r.grab >= 1:
                events.append(self._out(r, "caught"))
        alive = self.alive
        if alive:
            self.course.extend(max(r.z for r in alive) + AHEAD)
            self.course.trim(min(r.z for r in alive) - BEHIND)
        return events

    def state(self) -> dict:
        walls = {}
        for r in self.riders:
            if r.sent < len(r.pieces):
                walls[r.id] = [[round(v, 2) for v in p] for p in r.pieces[r.sent:]]
                r.sent = len(r.pieces)
        out = {"t": "s", "c": round(self.clock, 3), "r": [r.state() for r in self.alive],
               "h": [h.state() for h in self.hunters], "w": walls}
        course = self.course.new()
        if course:
            out["k"] = course
        return out

    def snapshot(self) -> dict:
        """The whole race, for its start and for someone who opens the page during it. It changes nothing, so the
        others' updates carry on from where they were."""
        return {"t": "round", "race": True, "c": round(self.clock, 3), "course": [p.public() for p in self.course.pieces],
                "riders": [{**r.public(), "s": r.state(), "w": [[round(v, 2) for v in p] for p in r.pieces]}
                           for r in self.riders],
                "hunters": [{**h.public(), "s": h.state()} for h in self.hunters]}


# ---- the arena ----------------------------------------------------------------------------------
class RaceArena(Arena):
    """A race for one voice channel (or one person): every rider against the hunters, so one rider is enough."""

    def __init__(self, arena_id: str, name: str, rules, server: str = "", rng: Optional[random.Random] = None,
                 shared: bool = False):
        super().__init__(arena_id, name, rules, server, practice=True, rng=rng, bots=0, shared=shared)
        self.best: dict[str, int] = {}

    @property
    def min_riders(self) -> int:
        return 1

    def set_bots(self, count: int) -> None:
        return None                     # the hunters are the bots

    def control(self, seat_id: str, steer: int, gas: bool) -> None:
        if self.rides(seat_id):
            r = self.round.rider(seat_id)
            r.steer, r.gas = float(max(-1, min(1, steer))), gas

    def forfeit(self, seat_id: str) -> None:
        if self.rides(seat_id):
            self.round.leave(self.round.rider(seat_id))

    def toggle_wall(self, seat_id: str) -> None:
        if self.rides(seat_id):
            self.round.toggle_wall(self.round.rider(seat_id))

    def _start_round(self, ready: list[Seat], bots: int) -> None:
        self.round = Race([Racer(id=s.id, name=s.name, color=s.color) for s in ready], rng=self.rng)
        self.round.course.sent = len(self.round.course.pieces)      # the first snapshot carries them

    def snapshot(self) -> dict:
        return self.round.snapshot()

    def _state(self) -> dict:
        return self.round.state()

    def _ride(self, now: float) -> list[dict]:
        rnd = self.round
        events, rnd.pending = rnd.pending, []
        if now - self.next_tick > 0.25:
            self.next_tick = now
        while not rnd.over and now >= self.next_tick:
            events += rnd.step()
            self.next_tick += STEP
            if rnd.steps % SNAPSHOT_STEPS == 0:
                events.append(rnd.state())
        if rnd.over:
            events += [rnd.state(), self._finish()]
        return events

    def _finish(self) -> dict:
        self.riding = False
        ranks = sorted(self.round.riders, key=lambda r: (-r.dist, -r.kos))
        for r in ranks:
            if r.dist > self.best.get(r.id, 0):
                self.best[r.id] = r.dist
        top = ranks[0]
        text = (f"You rode {top.dist} m and knocked out {top.kos} hunter{'' if top.kos == 1 else 's'}."
                if len(ranks) == 1 else f"{top.name} rode farthest: {top.dist} m.")
        for seat in self.seats.values():
            seat.color, seat.away_since = None, None
        return {"t": "end", "c": round(self.round.clock, 3), "race": True, "winner": None, "color": None, "text": text,
                "ranks": [{"id": r.id, "name": r.name, "color": r.color, "dist": r.dist, "kos": r.kos,
                           "cause": r.cause, "best": self.best.get(r.id, 0)} for r in ranks]}
