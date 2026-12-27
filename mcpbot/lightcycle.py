"""Light cycles: the rules of the browser game. No Discord calls, no sockets and no clock of its own.

`Round` is one race on a grid: every tick each bike moves one cell and leaves a wall behind it. Browsers only send
turns; crashes are decided here. `Arena` is what a group shares: who is ready, the countdown, the round, and the
grace period for a rider who leaves voice. Times are passed in as monotonic seconds, so tests need no waiting.
`weblightcycle` connects both to the web page and to Discord's voice channels.
"""
from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

WIDTH, HEIGHT = 100, 64
UP, RIGHT, DOWN, LEFT = range(4)
STEPS = ((0, -1), (1, 0), (0, 1), (-1, 0))
MAX_RIDERS = 8                  # one colour each; the page has the same number of colours
MAX_BOTS = MAX_RIDERS - 1
HOLD_SECONDS = 2.0              # bikes are shown standing still, so riders can find theirs
QUEUED_TURNS = 3                # enough for a quick U-turn typed within one tick
BOT_NAMES = ("CLU", "Rinzler", "Sark", "Gem", "Castor", "Jarvis", "Dyson")
LOOKAHEAD = 350                 # cells a bot counts when it compares its ways out; keeps a tick cheap


@dataclass(frozen=True)
class Rules:
    min_riders: int = 2
    grace_seconds: int = 15
    speed: int = 14             # cells per second
    start_seconds: int = 5      # from enough riders being ready to the grid, so others can still join


@dataclass
class Rider:
    id: str
    name: str
    color: int
    bot: bool = False
    x: int = 0
    y: int = 0
    d: int = RIGHT
    alive: bool = True
    path: list = field(default_factory=list)            # the start and every corner, for someone who joins mid-round
    turns: deque = field(default_factory=deque)

    def turn(self, d: int) -> bool:
        """Queue a turn. A turn straight on or back into the own wall is ignored."""
        last = self.turns[-1] if self.turns else self.d
        if d not in (UP, RIGHT, DOWN, LEFT) or d % 2 == last % 2 or len(self.turns) >= QUEUED_TURNS:
            return False
        self.turns.append(d)
        return True

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "color": self.color, "bot": self.bot, "x": self.x, "y": self.y,
                "d": self.d, "alive": self.alive, "path": [*self.path, [self.x, self.y]]}


class Round:
    def __init__(self, riders: list[Rider], width: int = WIDTH, height: int = HEIGHT,
                 rng: Optional[random.Random] = None):
        self.w, self.h, self.rng = width, height, rng or random.Random()
        self.riders = riders
        self.board = bytearray(width * height)          # 0 = free, otherwise the rider's place in the list + 1
        self.ticks = 0
        slots = start_slots(len(riders), width, height)
        self.rng.shuffle(slots)
        for i, (rider, (x, y, d)) in enumerate(zip(riders, slots)):
            rider.x, rider.y, rider.d, rider.path = x, y, d, [[x, y]]
            self.board[y * width + x] = i + 1

    def rider(self, rider_id: str) -> Optional[Rider]:
        return next((r for r in self.riders if r.id == rider_id), None)

    @property
    def alive(self) -> list[Rider]:
        return [r for r in self.riders if r.alive]

    @property
    def over(self) -> bool:
        """One bike left, or only bots left: nobody should have to wait for bots to finish."""
        alive = self.alive
        return len(alive) <= 1 or all(r.bot for r in alive)

    def free(self, x: int, y: int) -> bool:
        return 0 <= x < self.w and 0 <= y < self.h and not self.board[y * self.w + x]

    def remove(self, rider: Rider) -> None:
        """Take a bike and its wall off the grid."""
        rider.alive = False
        mark = self.riders.index(rider) + 1
        self.board = self.board.replace(bytes([mark]), b"\0")

    def step(self) -> list[Rider]:
        """Move every bike one cell. Returns the bikes that crashed.

        All bikes move at once: they're checked against the walls as they stood before the move, and two bikes that
        enter the same cell both crash. Nobody gains from their place in the list."""
        self.ticks += 1
        moving = self.alive
        for rider in moving:
            if rider.bot:
                rider.turns.clear()
                rider.turn(self.bot_turn(rider))
        target = {}
        for rider in moving:
            if rider.turns:
                rider.d = rider.turns.popleft()
                rider.path.append([rider.x, rider.y])
            dx, dy = STEPS[rider.d]
            target[rider.id] = (rider.x + dx, rider.y + dy)
        cells = list(target.values())
        crashed = [r for r in moving if not self.free(*target[r.id]) or cells.count(target[r.id]) > 1]
        for rider in moving:
            if rider not in crashed:
                rider.x, rider.y = target[rider.id]
                self.board[rider.y * self.w + rider.x] = self.riders.index(rider) + 1
        for rider in crashed:
            self.remove(rider)
        return crashed

    # ---- bots ----
    def room(self, x: int, y: int, limit: int = LOOKAHEAD) -> int:
        """How many free cells can be reached from here, counted up to `limit`."""
        if not self.free(x, y):
            return 0
        seen, queue = {(x, y)}, deque([(x, y)])
        while queue and len(seen) < limit:
            cx, cy = queue.popleft()
            for dx, dy in STEPS:
                cell = (cx + dx, cy + dy)
                if cell not in seen and self.free(*cell):
                    seen.add(cell)
                    queue.append(cell)
        return min(len(seen), limit)

    def bot_turn(self, rider: Rider) -> int:
        """The way a bot goes next: the most room, away from cells another bike could enter in the same tick, and
        straight on when it makes no difference. Now and then it wanders, so it isn't the same race every time."""
        rivals = {(r.x + dx, r.y + dy) for r in self.alive if r is not rider for dx, dy in STEPS}
        best, best_score = rider.d, -math.inf
        for d in (rider.d, (rider.d + 1) % 4, (rider.d + 3) % 4):
            dx, dy = STEPS[d]
            x, y = rider.x + dx, rider.y + dy
            score = float(self.room(x, y))
            if score and (x, y) in rivals:
                score /= 4
            if d == rider.d:
                score += 3
                if self.rng.random() < 0.04:
                    score -= 6
            else:
                score += self.rng.random()
            if score > best_score:
                best, best_score = d, score
        return best


def start_slots(count: int, width: int, height: int) -> list[tuple[int, int, int]]:
    """(x, y, direction) for each bike: spread around the grid, heading inwards."""
    slots = []
    for i in range(count):
        angle = math.pi + 2 * math.pi * i / count
        cos, sin = math.cos(angle), math.sin(angle)
        x, y = round((width - 1) * (0.5 + 0.38 * cos)), round((height - 1) * (0.5 + 0.38 * sin))
        if abs(cos) >= abs(sin) - 1e-9:
            d = RIGHT if cos < 0 else LEFT
        else:
            d = DOWN if sin < 0 else UP
        slots.append((x, y, d))
    return slots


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


class Arena:
    def __init__(self, arena_id: str, name: str, rules: Rules, server: str = "", practice: bool = False,
                 rng: Optional[random.Random] = None):
        self.id, self.name, self.server, self.rules, self.practice = arena_id, name, server, rules, practice
        self.rng = rng or random.Random()
        self.seats: dict[str, Seat] = {}
        self.people = 0                 # humans in the voice channel, playing or not
        self.bots = 1 if practice else 0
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

    def set_bots(self, count: int) -> None:
        if self.practice and not self.riding:
            self.bots = max(0, min(MAX_BOTS, count))

    def turn(self, seat_id: str, d: int) -> None:
        if self.rides(seat_id):
            self.round.rider(seat_id).turn(d)

    # ---- time ----
    def update(self, now: float) -> list[dict]:
        """Move the arena on to `now`. Returns what everyone watching should be told, in order."""
        if self.riding:
            return self._ride(now)
        ready = [s for s in self.seats.values() if s.ready]
        for seat in ready:
            if self.blocked(seat):
                seat.color = None
        ready = [s for s in ready if s.ready]
        if not ready or len(ready) + self.bots < self.rules.min_riders:
            self.start_at = None
            return []
        if self.start_at is None:
            self.start_at = now + (0 if self.practice else self.rules.start_seconds)
        if now < self.start_at:
            return []
        self.start_at = None
        riders = [Rider(s.id, s.name, s.color) for s in ready]
        free = [c for c in range(MAX_RIDERS) if c not in {s.color for s in ready}]
        riders += [Rider(f"bot:{name}", name, color, bot=True)
                   for name, color in zip(BOT_NAMES[:self.bots], free)]
        self.round = Round(riders, rng=self.rng)
        self.riding = True
        self.next_tick = now + HOLD_SECONDS
        return [self.snapshot(now)]

    def snapshot(self, now: float) -> dict:
        """The whole round, for its start and for someone who opens the page during it."""
        hold = max(0.0, self.next_tick - now) if self.riding and not self.round.ticks else 0.0
        return {"t": "round", "w": self.round.w, "h": self.round.h, "speed": self.rules.speed, "hold": round(hold, 2),
                "riders": [r.public() for r in self.round.riders]}

    def _ride(self, now: float) -> list[dict]:
        events = []
        left = []
        for seat in self.seats.values():
            if seat.away_since is not None and self.grace_left(seat, now) == 0 and self.rides(seat.id):
                self.round.remove(self.round.rider(seat.id))
                left.append(seat.id)
        if left:
            events.append({"t": "tick", "m": [], "out": left, "why": "voice"})
        # A busy moment in the bot shouldn't make the bikes jump ahead, so lost time is dropped, not caught up.
        if now - self.next_tick > 0.5:
            self.next_tick = now
        while not self.round.over and now >= self.next_tick:
            crashed = self.round.step()
            self.next_tick += 1 / self.rules.speed
            events.append({"t": "tick", "m": [[r.id, r.x, r.y, r.d] for r in self.round.alive],
                           "out": [r.id for r in crashed], "why": "crash"})
        if self.round.over:
            events.append(self._finish())
        return events

    def _finish(self) -> dict:
        self.riding = False
        alive = self.round.alive
        if not alive:
            winner, text = None, "Draw. Nobody is left on the grid."
        elif len(alive) > 1:
            winner, text = None, "The bots win."
        else:
            winner, text = alive[0].id, f"{alive[0].name} wins."
            if winner in self.seats:
                self.seats[winner].wins += 1
        for seat in self.seats.values():
            seat.color, seat.away_since = None, None
        return {"t": "end", "winner": winner, "text": text}
