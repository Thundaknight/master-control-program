"""SQLite storage for Master Control Program.

Every table carries server_id so nothing needs restructuring if MCP ever runs in a second server.
Timestamps are UTC ISO-8601 strings with seconds, so comparing strings compares times. Days in
`daily_activity` are local (America/Vancouver) dates, because "yesterday" and "this week" are local.

Migration rule (learned on Frostgate): never edit a migration that may have shipped. Every schema
change is a new entry in MIGRATIONS and a new SCHEMA_VERSION.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import aiosqlite

SCHEMA_VERSION = 1

_SCHEMA_V1 = """
CREATE TABLE settings (
    server_id            INTEGER PRIMARY KEY,
    admin_role_id        INTEGER,
    audit_channel_id     INTEGER,
    welcome_enabled      INTEGER NOT NULL DEFAULT 0,
    welcome_channel_id   INTEGER,
    welcome_template     TEXT,
    promo_channel_id     INTEGER,
    announce_demotions   INTEGER NOT NULL DEFAULT 0,
    demotion_floor       INTEGER NOT NULL DEFAULT 5,
    upkeep_warning       TEXT    NOT NULL DEFAULT 'off',
    xp_weights           TEXT    NOT NULL DEFAULT '{}',
    last_weekly_check    TEXT,
    last_upkeep_warning  TEXT
);

-- One row per rank. Only the role ID is stored, never its name: names and colours are read
-- live from Discord so renaming a role there needs no change here.
CREATE TABLE ranks (
    server_id     INTEGER NOT NULL,
    rank_number   INTEGER NOT NULL,
    role_id       INTEGER,
    min_messages  INTEGER NOT NULL DEFAULT 0,
    min_xp        INTEGER NOT NULL DEFAULT 0,
    min_energy    INTEGER NOT NULL DEFAULT 0,
    min_wins      INTEGER NOT NULL DEFAULT 0,
    weekly_upkeep INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (server_id, rank_number)
);

CREATE TABLE members (
    server_id            INTEGER NOT NULL,
    user_id              INTEGER NOT NULL,
    current_rank         INTEGER NOT NULL DEFAULT 1,
    xp                   INTEGER NOT NULL DEFAULT 0,
    energy               INTEGER NOT NULL DEFAULT 0,
    messages_total       INTEGER NOT NULL DEFAULT 0,
    media_total          INTEGER NOT NULL DEFAULT 0,
    voice_minutes_total  INTEGER NOT NULL DEFAULT 0,
    stream_minutes_total INTEGER NOT NULL DEFAULT 0,
    voice_pending        INTEGER NOT NULL DEFAULT 0,
    stream_pending       INTEGER NOT NULL DEFAULT 0,
    game_wins            INTEGER NOT NULL DEFAULT 0,
    cipher_shards        INTEGER NOT NULL DEFAULT 0,
    hold_until           TEXT,
    created_at           TEXT    NOT NULL,
    PRIMARY KEY (server_id, user_id)
);

-- Per member, per channel, per local day. Counts only: no message text is ever stored.
CREATE TABLE daily_activity (
    server_id      INTEGER NOT NULL,
    day            TEXT    NOT NULL,
    user_id        INTEGER NOT NULL,
    channel_id     INTEGER NOT NULL,
    messages       INTEGER NOT NULL DEFAULT 0,
    media          INTEGER NOT NULL DEFAULT 0,
    voice_minutes  INTEGER NOT NULL DEFAULT 0,
    stream_minutes INTEGER NOT NULL DEFAULT 0,
    xp             INTEGER NOT NULL DEFAULT 0,
    energy         INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (server_id, day, user_id, channel_id)
);
CREATE INDEX idx_daily_user ON daily_activity (server_id, user_id, day);

-- Voice stays for the Telemetry report (same shape as Frostgate's).
CREATE TABLE voice_sessions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    started_at TEXT    NOT NULL,
    last_seen  TEXT    NOT NULL,
    ended_at   TEXT
);
CREATE INDEX idx_voice_open ON voice_sessions (server_id, ended_at);

CREATE TABLE channel_settings (
    server_id            INTEGER NOT NULL,
    channel_id           INTEGER NOT NULL,
    excluded_from_xp     INTEGER NOT NULL DEFAULT 0,
    excluded_from_report INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (server_id, channel_id)
);

CREATE TABLE rank_changes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    from_rank  INTEGER NOT NULL,
    to_rank    INTEGER NOT NULL,
    reason     TEXT    NOT NULL,
    actor_id   INTEGER,
    created_at TEXT    NOT NULL
);
CREATE INDEX idx_rank_changes ON rank_changes (server_id, created_at);

CREATE TABLE audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    actor_id   INTEGER,
    action     TEXT    NOT NULL,
    target     TEXT,
    details    TEXT,
    created_at TEXT    NOT NULL
);
"""

MIGRATIONS = {1: _SCHEMA_V1}

SETTINGS_DEFAULTS: dict[str, Any] = {
    "admin_role_id": None,
    "audit_channel_id": None,
    "welcome_enabled": 0,
    "welcome_channel_id": None,
    "welcome_template": None,
    "promo_channel_id": None,
    "announce_demotions": 0,
    "demotion_floor": 5,
    "upkeep_warning": "off",
    "xp_weights": "{}",
    "last_weekly_check": None,
    "last_upkeep_warning": None,
}
SETTINGS_EDITABLE = set(SETTINGS_DEFAULTS)

RANK_FIELDS = ("role_id", "min_messages", "min_xp", "min_energy", "min_wins", "weekly_upkeep")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, conn: aiosqlite.Connection):
        self.conn = conn

    @classmethod
    async def open(cls, path: str) -> "Database":
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            await conn.execute("PRAGMA journal_mode = WAL")
        db = cls(conn)
        await db._migrate()
        return db

    async def close(self) -> None:
        await self.conn.close()

    async def _migrate(self) -> None:
        cur = await self.conn.execute("PRAGMA user_version")
        version = (await cur.fetchone())[0]
        for target in range(version + 1, SCHEMA_VERSION + 1):
            await self.conn.executescript(MIGRATIONS[target])
            await self.conn.execute(f"PRAGMA user_version = {target}")
            await self.conn.commit()

    async def _one(self, sql: str, params: Iterable[Any] = ()) -> Optional[aiosqlite.Row]:
        cur = await self.conn.execute(sql, tuple(params))
        return await cur.fetchone()

    async def _all(self, sql: str, params: Iterable[Any] = ()) -> list[aiosqlite.Row]:
        cur = await self.conn.execute(sql, tuple(params))
        return list(await cur.fetchall())

    async def _run(self, sql: str, params: Iterable[Any] = ()) -> int:
        cur = await self.conn.execute(sql, tuple(params))
        await self.conn.commit()
        return cur.lastrowid or cur.rowcount

    async def _count(self, sql: str, params: Iterable[Any] = ()) -> int:
        cur = await self.conn.execute(sql, tuple(params))
        await self.conn.commit()
        return cur.rowcount

    # ---- settings ---------------------------------------------------------------
    async def get_settings(self, server_id: int) -> dict[str, Any]:
        row = await self._one("SELECT * FROM settings WHERE server_id = ?", (server_id,))
        if row is None:
            return {"server_id": server_id, **SETTINGS_DEFAULTS}
        return dict(row)

    async def set_setting(self, server_id: int, key: str, value: Any) -> None:
        if key not in SETTINGS_EDITABLE:
            raise ValueError(f"unknown setting {key}")
        await self._run(
            f"INSERT INTO settings (server_id, {key}) VALUES (?, ?) "
            f"ON CONFLICT(server_id) DO UPDATE SET {key} = excluded.{key}",
            (server_id, value),
        )

    async def get_xp_weights(self, server_id: int) -> dict[str, int]:
        settings = await self.get_settings(server_id)
        try:
            stored = json.loads(settings["xp_weights"] or "{}")
        except json.JSONDecodeError:
            stored = {}
        return stored if isinstance(stored, dict) else {}

    # ---- ranks ---------------------------------------------------------------------
    async def list_ranks(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM ranks WHERE server_id = ? ORDER BY rank_number", (server_id,))

    async def get_rank(self, server_id: int, rank_number: int) -> Optional[aiosqlite.Row]:
        return await self._one(
            "SELECT * FROM ranks WHERE server_id = ? AND rank_number = ?", (server_id, rank_number)
        )

    async def seed_ranks(self, server_id: int, defaults: Iterable[dict[str, int]]) -> int:
        """Create the default rank rows for a server that has none yet. Returns how many were added."""
        if await self._one("SELECT 1 FROM ranks WHERE server_id = ? LIMIT 1", (server_id,)):
            return 0
        added = 0
        for r in defaults:
            await self.conn.execute(
                "INSERT INTO ranks (server_id, rank_number, min_messages, min_xp, min_energy, min_wins, weekly_upkeep) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (server_id, r["rank_number"], r.get("min_messages", 0), r.get("min_xp", 0),
                 r.get("min_energy", 0), r.get("min_wins", 0), r.get("weekly_upkeep", 0)),
            )
            added += 1
        await self.conn.commit()
        return added

    async def upsert_rank(self, server_id: int, rank_number: int, **fields: Any) -> None:
        bad = set(fields) - set(RANK_FIELDS)
        if bad:
            raise ValueError(f"unknown rank fields {bad}")
        await self._run(
            "INSERT INTO ranks (server_id, rank_number) VALUES (?, ?) ON CONFLICT(server_id, rank_number) DO NOTHING",
            (server_id, rank_number),
        )
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            await self._run(
                f"UPDATE ranks SET {sets} WHERE server_id = ? AND rank_number = ?",
                (*fields.values(), server_id, rank_number),
            )

    async def remove_rank(self, server_id: int, rank_number: int) -> int:
        return await self._count(
            "DELETE FROM ranks WHERE server_id = ? AND rank_number = ?", (server_id, rank_number)
        )

    # ---- members -------------------------------------------------------------------
    async def ensure_member(self, server_id: int, user_id: int, rank: int = 1) -> aiosqlite.Row:
        await self._run(
            "INSERT INTO members (server_id, user_id, current_rank, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(server_id, user_id) DO NOTHING",
            (server_id, user_id, rank, now()),
        )
        return await self.get_member(server_id, user_id)

    async def get_member(self, server_id: int, user_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM members WHERE server_id = ? AND user_id = ?", (server_id, user_id))

    async def list_members(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM members WHERE server_id = ? ORDER BY user_id", (server_id,))

    async def set_member_rank(self, server_id: int, user_id: int, rank: int) -> None:
        await self._run(
            "UPDATE members SET current_rank = ? WHERE server_id = ? AND user_id = ?", (rank, server_id, user_id)
        )

    async def set_member_messages_at_least(self, server_id: int, user_id: int, count: int) -> None:
        await self._run(
            "UPDATE members SET messages_total = MAX(messages_total, ?) WHERE server_id = ? AND user_id = ?",
            (count, server_id, user_id),
        )

    async def set_hold(self, server_id: int, user_id: int, until: Optional[str]) -> None:
        await self._run(
            "UPDATE members SET hold_until = ? WHERE server_id = ? AND user_id = ?", (until, server_id, user_id)
        )

    async def add_activity(
        self,
        server_id: int,
        user_id: int,
        channel_id: int,
        day: str,
        *,
        messages: int = 0,
        media: int = 0,
        voice_minutes: int = 0,
        stream_minutes: int = 0,
        xp: int = 0,
        energy: int = 0,
        voice_pending: Optional[int] = None,
        stream_pending: Optional[int] = None,
    ) -> None:
        """Add counts to a member's totals and to today's row for that channel, in one transaction."""
        await self.conn.execute(
            "INSERT INTO members (server_id, user_id, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(server_id, user_id) DO NOTHING",
            (server_id, user_id, now()),
        )
        extra_sets, extra_vals = "", []
        if voice_pending is not None:
            extra_sets += ", voice_pending = ?"
            extra_vals.append(voice_pending)
        if stream_pending is not None:
            extra_sets += ", stream_pending = ?"
            extra_vals.append(stream_pending)
        await self.conn.execute(
            "UPDATE members SET xp = xp + ?, energy = energy + ?, messages_total = messages_total + ?, "
            "media_total = media_total + ?, voice_minutes_total = voice_minutes_total + ?, "
            f"stream_minutes_total = stream_minutes_total + ?{extra_sets} WHERE server_id = ? AND user_id = ?",
            (xp, energy, messages, media, voice_minutes, stream_minutes, *extra_vals, server_id, user_id),
        )
        await self.conn.execute(
            "INSERT INTO daily_activity (server_id, day, user_id, channel_id, messages, media, voice_minutes, "
            "stream_minutes, xp, energy) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(server_id, day, user_id, channel_id) DO UPDATE SET "
            "messages = messages + excluded.messages, media = media + excluded.media, "
            "voice_minutes = voice_minutes + excluded.voice_minutes, "
            "stream_minutes = stream_minutes + excluded.stream_minutes, "
            "xp = xp + excluded.xp, energy = energy + excluded.energy",
            (server_id, day, user_id, channel_id, messages, media, voice_minutes, stream_minutes, xp, energy),
        )
        await self.conn.commit()

    async def energy_between(self, server_id: int, user_id: int, first_day: str, last_day: str) -> int:
        """Energy earned on local days first_day..last_day, both included."""
        row = await self._one(
            "SELECT COALESCE(SUM(energy), 0) AS e FROM daily_activity "
            "WHERE server_id = ? AND user_id = ? AND day >= ? AND day <= ?",
            (server_id, user_id, first_day, last_day),
        )
        return int(row["e"])

    # ---- channels ------------------------------------------------------------------
    async def set_channel_flag(self, server_id: int, channel_id: int, flag: str, value: bool) -> None:
        if flag not in ("excluded_from_xp", "excluded_from_report"):
            raise ValueError(f"unknown channel flag {flag}")
        await self._run(
            f"INSERT INTO channel_settings (server_id, channel_id, {flag}) VALUES (?, ?, ?) "
            f"ON CONFLICT(server_id, channel_id) DO UPDATE SET {flag} = excluded.{flag}",
            (server_id, channel_id, int(value)),
        )

    async def channels_flagged(self, server_id: int, flag: str) -> set[int]:
        if flag not in ("excluded_from_xp", "excluded_from_report"):
            raise ValueError(f"unknown channel flag {flag}")
        rows = await self._all(
            f"SELECT channel_id FROM channel_settings WHERE server_id = ? AND {flag} = 1", (server_id,)
        )
        return {r["channel_id"] for r in rows}

    # ---- rank history and audit ----------------------------------------------------
    async def add_rank_change(
        self, server_id: int, user_id: int, from_rank: int, to_rank: int, reason: str, actor_id: Optional[int] = None
    ) -> None:
        await self._run(
            "INSERT INTO rank_changes (server_id, user_id, from_rank, to_rank, reason, actor_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (server_id, user_id, from_rank, to_rank, reason, actor_id, now()),
        )

    async def rank_changes_between(self, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM rank_changes WHERE server_id = ? AND created_at >= ? AND created_at < ? ORDER BY id",
            (server_id, start, end),
        )

    async def add_audit(
        self, server_id: int, actor_id: Optional[int], action: str, target: str = "", details: str = ""
    ) -> None:
        await self._run(
            "INSERT INTO audit_log (server_id, actor_id, action, target, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (server_id, actor_id, action, target, details, now()),
        )

    # ---- voice stays (from Frostgate) -------------------------------------------------
    async def open_voice(self, server_id: int, channel_id: int, user_id: int, at: str) -> int:
        return await self._run(
            "INSERT INTO voice_sessions (server_id, channel_id, user_id, started_at, last_seen) VALUES (?, ?, ?, ?, ?)",
            (server_id, channel_id, user_id, at, at),
        )

    async def close_voice(self, server_id: int, user_id: int, at: str) -> int:
        return await self._count(
            "UPDATE voice_sessions SET ended_at = ?, last_seen = ? "
            "WHERE server_id = ? AND user_id = ? AND ended_at IS NULL",
            (at, at, server_id, user_id),
        )

    async def end_voice_session(self, session_id: int, at: str) -> None:
        await self._run("UPDATE voice_sessions SET ended_at = ? WHERE id = ?", (at, session_id))

    async def open_voice_sessions(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM voice_sessions WHERE server_id = ? AND ended_at IS NULL", (server_id,))

    async def touch_voice(self, at: str) -> None:
        await self._run("UPDATE voice_sessions SET last_seen = ? WHERE ended_at IS NULL", (at,))

    async def voice_sessions_between(self, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM voice_sessions WHERE server_id = ? AND started_at < ? AND (ended_at IS NULL OR ended_at > ?)",
            (server_id, end, start),
        )

    async def prune_voice(self, before: str) -> int:
        return await self._count("DELETE FROM voice_sessions WHERE ended_at IS NOT NULL AND ended_at < ?", (before,))
