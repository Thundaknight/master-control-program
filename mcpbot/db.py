"""SQLite storage for Master Control Program.

Every table carries server_id so nothing needs restructuring if MCP ever runs in a second server.
Timestamps are UTC ISO-8601 strings with seconds, so comparing strings compares times. Days in
`daily_activity` are local (America/Vancouver) dates, because "yesterday" and "this week" are local.

Migration rule (learned on Frostgate): never edit a migration that may have shipped. Every schema
change is a new entry in MIGRATIONS and a new SCHEMA_VERSION.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import aiosqlite

from . import auditlog, forget
from .events import join_tags, parse_tags
from .grid import ZONE

SCHEMA_VERSION = 53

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

# v2: everything for phases 2 to 5 (Telemetry report, Decrypt the Grid, Cipher Shards, renames).
_SCHEMA_V2 = """
ALTER TABLE settings ADD COLUMN report_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN report_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN report_ai INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN report_thresholds TEXT NOT NULL DEFAULT '40,100,200,350';
ALTER TABLE settings ADD COLUMN report_member_role_id INTEGER;
ALTER TABLE settings ADD COLUMN report_last_posted TEXT;
ALTER TABLE settings ADD COLUMN game_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN game_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN rename_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN rename_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN rename_cost INTEGER NOT NULL DEFAULT 25;
ALTER TABLE settings ADD COLUMN rename_undo_cost INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN rename_days INTEGER NOT NULL DEFAULT 7;
ALTER TABLE settings ADD COLUMN rename_ai_check INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN rename_immune_role_id INTEGER;

-- Sector watches for the report: a channel or category and what to count there.
-- kind: images, videos, messages, voice or all (checked in code, not with CHECK, so new kinds need no rebuild).
CREATE TABLE report_watches (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    kind      TEXT    NOT NULL,
    UNIQUE (server_id, target_id, kind)
);

-- Each time someone starts a Go Live stream in voice.
CREATE TABLE stream_starts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    started_at TEXT    NOT NULL
);
CREATE INDEX idx_stream_starts ON stream_starts (server_id, started_at);

CREATE TABLE word_list (
    server_id INTEGER NOT NULL,
    word      TEXT    NOT NULL,
    clue      TEXT,
    last_used TEXT,
    PRIMARY KEY (server_id, word)
);

-- One Decrypt the Grid round per local day.
CREATE TABLE word_rounds (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id      INTEGER NOT NULL,
    day            TEXT    NOT NULL,
    word           TEXT    NOT NULL,
    channel_id     INTEGER,
    message_id     INTEGER,
    started_at     TEXT    NOT NULL,
    hints_revealed INTEGER NOT NULL DEFAULT 0,
    clue           TEXT,
    guesses        INTEGER NOT NULL DEFAULT 0,
    winner_id      INTEGER,
    solved_at      TEXT,
    shards_awarded INTEGER,
    closed         INTEGER NOT NULL DEFAULT 0,
    UNIQUE (server_id, day)
);

-- Every Cipher Shard earned or spent.
CREATE TABLE shard_ledger (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    amount     INTEGER NOT NULL,
    reason     TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);
CREATE INDEX idx_shard_ledger ON shard_ledger (server_id, user_id);

-- Shard-paid renames. original_nick is the nickname before the first rename in a chain (NULL = none).
CREATE TABLE renames (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id     INTEGER NOT NULL,
    renamer_id    INTEGER NOT NULL,
    target_id     INTEGER NOT NULL,
    original_nick TEXT,
    new_name      TEXT    NOT NULL,
    cost          INTEGER NOT NULL,
    started_at    TEXT    NOT NULL,
    expires_at    TEXT    NOT NULL,
    ended_at      TEXT,
    end_reason    TEXT
);
CREATE INDEX idx_renames_open ON renames (server_id, ended_at);

-- Extra name filter terms admins add: list is 'block' or 'allow'.
CREATE TABLE name_filter_terms (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id INTEGER NOT NULL,
    term      TEXT    NOT NULL,
    list      TEXT    NOT NULL,
    UNIQUE (server_id, term, list)
);

-- Blocked rename attempts (three in a day locks /rename for that member for 24 hours).
CREATE TABLE rename_blocks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    attempted  TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);
"""

# v3: XP and Energy become one number, Energy. Everything earned so far counts as Energy, and rank
# requirements on XP move to Energy. The xp columns stay (always equal to energy from now on).
_SCHEMA_V3 = """
UPDATE members SET energy = MAX(energy, xp), xp = MAX(energy, xp);
UPDATE daily_activity SET energy = MAX(energy, xp), xp = MAX(energy, xp);
UPDATE ranks SET min_energy = MAX(min_energy, min_xp), min_xp = 0;
"""

# v4: remember each voice stay's category and channel name, because temporary voice channels (VoiceMaster's
# join-to-create) are deleted when everyone leaves, long before the 9 AM report.
_SCHEMA_V4 = """
ALTER TABLE voice_sessions ADD COLUMN category_id INTEGER;
ALTER TABLE voice_sessions ADD COLUMN channel_name TEXT;
"""

# v5: Decrypt the Grid hints are their own posts in the game channel, removed when the round ends. Their
# message ids are kept (space separated) so they can be removed after a restart too.
_SCHEMA_V5 = """
ALTER TABLE word_rounds ADD COLUMN hint_message_ids TEXT;
"""

# v6: server stats for the Stats tab. Unlike daily_activity (Energy, with cooldowns), these count every message
# and every minute in voice, per Pacific hour, member and channel. Media is split by kind; emoji are counted
# by emoji (custom ones as <:name:id>). Only counts, never message text.
_SCHEMA_V6 = """
CREATE TABLE stats_hourly (
    server_id      INTEGER NOT NULL,
    day            TEXT    NOT NULL,
    hour           INTEGER NOT NULL,
    user_id        INTEGER NOT NULL,
    channel_id     INTEGER NOT NULL,
    messages       INTEGER NOT NULL DEFAULT 0,
    images         INTEGER NOT NULL DEFAULT 0,
    gifs           INTEGER NOT NULL DEFAULT 0,
    videos         INTEGER NOT NULL DEFAULT 0,
    files          INTEGER NOT NULL DEFAULT 0,
    emoji          INTEGER NOT NULL DEFAULT 0,
    reactions      INTEGER NOT NULL DEFAULT 0,
    voice_minutes  INTEGER NOT NULL DEFAULT 0,
    stream_minutes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (server_id, day, hour, user_id, channel_id)
);
CREATE INDEX idx_stats_user ON stats_hourly (server_id, user_id, day);

CREATE TABLE stats_emoji (
    server_id  INTEGER NOT NULL,
    day        TEXT    NOT NULL,
    user_id    INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    emoji      TEXT    NOT NULL,
    kind       TEXT    NOT NULL,
    count      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (server_id, day, user_id, channel_id, emoji, kind)
);
"""

# v7: five more games (2026-12-15). Glitch Hunt (random Capture buttons), Energy Surge (a weekly server goal),
# Data Heist (a weekly shared vault), Recognizer Patrol (a daily "who said it?" quiz) and the Cipher Streak (every
# Decrypt the Grid round of a week solved). Recognizer keeps only message ids and the author, never message text.
_SCHEMA_V7 = """
ALTER TABLE settings ADD COLUMN glitch_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN glitch_per_day INTEGER NOT NULL DEFAULT 2;
ALTER TABLE settings ADD COLUMN glitch_start_hour INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN glitch_end_hour INTEGER NOT NULL DEFAULT 22;
ALTER TABLE settings ADD COLUMN glitch_min_reward INTEGER NOT NULL DEFAULT 3;
ALTER TABLE settings ADD COLUMN glitch_max_reward INTEGER NOT NULL DEFAULT 8;
ALTER TABLE settings ADD COLUMN glitch_minutes INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN surge_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN surge_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN surge_kind TEXT NOT NULL DEFAULT 'alternate';
ALTER TABLE settings ADD COLUMN surge_messages INTEGER NOT NULL DEFAULT 500;
ALTER TABLE settings ADD COLUMN surge_voice_hours INTEGER NOT NULL DEFAULT 40;
ALTER TABLE settings ADD COLUMN surge_payout INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN surge_min_energy INTEGER NOT NULL DEFAULT 20;
ALTER TABLE settings ADD COLUMN heist_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN heist_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN heist_seed INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN heist_max_stake INTEGER NOT NULL DEFAULT 50;
ALTER TABLE settings ADD COLUMN heist_base_chance INTEGER NOT NULL DEFAULT 40;
ALTER TABLE settings ADD COLUMN heist_chance_per_member INTEGER NOT NULL DEFAULT 5;
ALTER TABLE settings ADD COLUMN heist_max_chance INTEGER NOT NULL DEFAULT 80;
ALTER TABLE settings ADD COLUMN heist_multiplier INTEGER NOT NULL DEFAULT 150;
ALTER TABLE settings ADD COLUMN heist_on_fail TEXT NOT NULL DEFAULT 'lose';
ALTER TABLE settings ADD COLUMN heist_crack_hour INTEGER NOT NULL DEFAULT 18;
ALTER TABLE settings ADD COLUMN recognizer_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN recognizer_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN recognizer_hour INTEGER NOT NULL DEFAULT 18;
ALTER TABLE settings ADD COLUMN recognizer_open_hours INTEGER NOT NULL DEFAULT 6;
ALTER TABLE settings ADD COLUMN recognizer_reward INTEGER NOT NULL DEFAULT 3;
ALTER TABLE settings ADD COLUMN recognizer_first_bonus INTEGER NOT NULL DEFAULT 2;
ALTER TABLE settings ADD COLUMN recognizer_min_age_days INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN streak_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN streak_reward INTEGER NOT NULL DEFAULT 10;
ALTER TABLE channel_settings ADD COLUMN glitch_spawn INTEGER NOT NULL DEFAULT 0;

-- Days whose glitch times were already drawn (so a restart doesn't draw them again).
CREATE TABLE glitch_days (
    server_id INTEGER NOT NULL,
    day       TEXT    NOT NULL,
    PRIMARY KEY (server_id, day)
);

CREATE TABLE glitches (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    day        TEXT    NOT NULL,
    spawn_at   TEXT    NOT NULL,
    channel_id INTEGER,
    message_id INTEGER,
    reward     INTEGER NOT NULL DEFAULT 0,
    posted_at  TEXT,
    expires_at TEXT,
    winner_id  INTEGER,
    caught_at  TEXT,
    ended      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_glitches_open ON glitches (ended, spawn_at);

-- One Energy Surge per Monday-to-Sunday week. kind: messages or voice; target in messages or voice minutes.
CREATE TABLE surges (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    week       TEXT    NOT NULL,
    kind       TEXT    NOT NULL,
    target     INTEGER NOT NULL,
    payout     INTEGER NOT NULL,
    min_energy INTEGER NOT NULL,
    channel_id INTEGER,
    message_id INTEGER,
    hit_at     TEXT,
    closed     INTEGER NOT NULL DEFAULT 0,
    paid_count INTEGER,
    UNIQUE (server_id, week)
);

-- One Data Heist vault per week. status: open, cracked, failed or empty (nobody staked).
CREATE TABLE heists (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id    INTEGER NOT NULL,
    week         TEXT    NOT NULL,
    seed         INTEGER NOT NULL,
    carry_in     INTEGER NOT NULL DEFAULT 0,
    channel_id   INTEGER,
    message_id   INTEGER,
    status       TEXT    NOT NULL DEFAULT 'open',
    chance       INTEGER,
    roll         INTEGER,
    payout_total INTEGER,
    carry_out    INTEGER,
    resolved_at  TEXT,
    UNIQUE (server_id, week)
);

CREATE TABLE heist_stakes (
    heist_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    amount   INTEGER NOT NULL DEFAULT 0,
    payout   INTEGER,
    PRIMARY KEY (heist_id, user_id)
);

-- One Recognizer Patrol quiz per local day. choices: member ids, space separated, in menu order.
CREATE TABLE recognizer_rounds (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id         INTEGER NOT NULL,
    day               TEXT    NOT NULL,
    source_channel_id INTEGER NOT NULL,
    source_message_id INTEGER NOT NULL,
    author_id         INTEGER NOT NULL,
    choices           TEXT    NOT NULL,
    channel_id        INTEGER,
    message_id        INTEGER,
    started_at        TEXT    NOT NULL,
    closes_at         TEXT    NOT NULL,
    first_id          INTEGER,
    closed            INTEGER NOT NULL DEFAULT 0,
    UNIQUE (server_id, day)
);

CREATE TABLE recognizer_guesses (
    round_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    choice     INTEGER NOT NULL,
    correct    INTEGER NOT NULL,
    shards     INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL,
    PRIMARY KEY (round_id, user_id)
);

-- Members who don't want their messages quoted in Recognizer Patrol.
CREATE TABLE recognizer_optout (
    server_id INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    PRIMARY KEY (server_id, user_id)
);

-- Weeks whose Cipher Streak was paid. week = the Monday.
CREATE TABLE cipher_streaks (
    server_id  INTEGER NOT NULL,
    week       TEXT    NOT NULL,
    paid_at    TEXT    NOT NULL,
    paid_count INTEGER NOT NULL,
    reward     INTEGER NOT NULL,
    PRIMARY KEY (server_id, week)
);
"""

# v8: Grid Trivia (2026-12-15). On the days picked on the admin page, a set of multiple-choice questions posts at the
# trivia hour; members answer privately, one timed question at a time, and scores are paid at the end of the day.
# questions holds the set as JSON (question, choices, answer index). Only answers are stored per member.
_SCHEMA_V8 = """
ALTER TABLE settings ADD COLUMN trivia_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN trivia_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN trivia_days TEXT NOT NULL DEFAULT '0,1,2,3,4,5,6';
ALTER TABLE settings ADD COLUMN trivia_hour INTEGER NOT NULL DEFAULT 15;
ALTER TABLE settings ADD COLUMN trivia_questions INTEGER NOT NULL DEFAULT 5;
ALTER TABLE settings ADD COLUMN trivia_seconds INTEGER NOT NULL DEFAULT 20;
ALTER TABLE settings ADD COLUMN trivia_reward INTEGER NOT NULL DEFAULT 2;
ALTER TABLE settings ADD COLUMN trivia_perfect_bonus INTEGER NOT NULL DEFAULT 5;

CREATE TABLE trivia_rounds (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id          INTEGER NOT NULL,
    day                TEXT    NOT NULL,
    questions          TEXT    NOT NULL,
    source             TEXT    NOT NULL,
    seconds            INTEGER NOT NULL,
    reward             INTEGER NOT NULL,
    perfect_bonus      INTEGER NOT NULL,
    channel_id         INTEGER,
    message_id         INTEGER,
    started_at         TEXT    NOT NULL,
    closes_at          TEXT    NOT NULL,
    closed             INTEGER NOT NULL DEFAULT 0,
    UNIQUE (server_id, day)
);

-- One row per question shown to a member. choice is NULL until they answer (-1 when time ran out).
CREATE TABLE trivia_answers (
    round_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    question    INTEGER NOT NULL,
    shown_at    TEXT    NOT NULL,
    choice      INTEGER,
    correct     INTEGER NOT NULL DEFAULT 0,
    answered_at TEXT,
    PRIMARY KEY (round_id, user_id, question)
);

-- Each player's result, written when the round closes.
CREATE TABLE trivia_results (
    round_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    correct  INTEGER NOT NULL,
    shards   INTEGER NOT NULL,
    PRIMARY KEY (round_id, user_id)
);
"""

# v9: the Rewards shop. An admin posts one shop embed (its channel and message are remembered so it can be
# updated in place). New rewards: a mute (a Discord timeout) for another member, a shield against renames
# and mutes, gifts of Cipher Shards (logged in shard_ledger as "gift to <id>" / "gift from <id>"), and
# Decrypt the Grid hints bought early (hint_buys; bought hints don't lower the winner's reward).
_SCHEMA_V9 = """
ALTER TABLE settings ADD COLUMN shop_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN shop_posted_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN shop_message_id INTEGER;
ALTER TABLE settings ADD COLUMN mute_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN mute_cost INTEGER NOT NULL DEFAULT 40;
ALTER TABLE settings ADD COLUMN mute_minutes INTEGER NOT NULL DEFAULT 5;
ALTER TABLE settings ADD COLUMN mute_protect_hours INTEGER NOT NULL DEFAULT 24;
ALTER TABLE settings ADD COLUMN mute_buyer_hours INTEGER NOT NULL DEFAULT 24;
ALTER TABLE settings ADD COLUMN shield_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN shield_cost INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN shield_days INTEGER NOT NULL DEFAULT 3;
ALTER TABLE settings ADD COLUMN gift_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN gift_daily_max INTEGER NOT NULL DEFAULT 50;
ALTER TABLE settings ADD COLUMN hint_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN hint_cost INTEGER NOT NULL DEFAULT 5;

CREATE TABLE hint_buys (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    round_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    hint       INTEGER NOT NULL,
    cost       INTEGER NOT NULL,
    created_at TEXT    NOT NULL,
    UNIQUE (round_id, user_id, hint)
);

CREATE TABLE shields (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    cost       INTEGER NOT NULL,
    started_at TEXT    NOT NULL,
    ends_at    TEXT    NOT NULL
);
CREATE INDEX idx_shields_user ON shields (server_id, user_id, ends_at);

CREATE TABLE mutes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    buyer_id   INTEGER NOT NULL,
    target_id  INTEGER NOT NULL,
    cost       INTEGER NOT NULL,
    minutes    INTEGER NOT NULL,
    started_at TEXT    NOT NULL,
    ends_at    TEXT    NOT NULL
);
CREATE INDEX idx_mutes_buyer ON mutes (server_id, buyer_id, started_at);
CREATE INDEX idx_mutes_target ON mutes (server_id, target_id, started_at);
"""

# v10: Mute became a voice server mute instead of a timeout (Thunder, 2026-12-15). MCP lifts it itself when
# the time is up, or when the member next joins voice if they had left; lifted_at records that.
_SCHEMA_V10 = """
ALTER TABLE mutes ADD COLUMN lifted_at TEXT;
"""

# v11: Energy Surge's week can start on any day, posting at any hour (Thunder, 2026-12-15). 0 = Monday. A "both"
# week needs the messages goal (target) and the voice goal (voice_target, in minutes). The other new games get the
# same day and hour choices: Glitch Hunt and Recognizer Patrol pick their days, Data Heist its open and crack day and
# hour. A vault keeps the crack time it opened with (crack_at), so a settings change never moves a running heist.
_SCHEMA_V11 = """
ALTER TABLE settings ADD COLUMN surge_start_day INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN surge_hour INTEGER NOT NULL DEFAULT 9;
ALTER TABLE surges ADD COLUMN voice_target INTEGER;
ALTER TABLE settings ADD COLUMN glitch_days TEXT NOT NULL DEFAULT '0,1,2,3,4,5,6';
ALTER TABLE settings ADD COLUMN recognizer_days TEXT NOT NULL DEFAULT '0,1,2,3,4,5,6';
ALTER TABLE settings ADD COLUMN heist_open_day INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN heist_open_hour INTEGER NOT NULL DEFAULT 9;
ALTER TABLE settings ADD COLUMN heist_crack_day INTEGER NOT NULL DEFAULT 4;
ALTER TABLE heists ADD COLUMN crack_at TEXT;
"""

# v12: Energy Surge's start day can be Random (surge_start_day = 7). Each surge still runs seven days; the next one's
# day is drawn when it's needed and kept in surge_next_start (a local date), so a restart doesn't redraw it.
_SCHEMA_V12 = """
ALTER TABLE settings ADD COLUMN surge_next_start TEXT;
"""

# v13: Decrypt the Grid counts each member's guesses in a round, so the solve posts can say how many guesses the
# winner made (Thunder, 2026-12-15). winner_guesses is copied onto the round when it's won; older rounds keep NULL.
_SCHEMA_V13 = """
CREATE TABLE word_guesses (
    round_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    guesses  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (round_id, user_id)
);
ALTER TABLE word_rounds ADD COLUMN winner_guesses INTEGER;
"""

# v14: temporary game channels (Thunder, 2026-12-16). When a game has a category picked, MCP makes a channel for each
# round in that category (it takes the category's permissions), posts the result in the announcement channel when the
# round ends and then deletes the channel. temp_channel marks a round whose channel_id is one of those, to delete.
_SCHEMA_V14 = """
ALTER TABLE settings ADD COLUMN trivia_category_id INTEGER;
ALTER TABLE settings ADD COLUMN trivia_announce_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN recognizer_category_id INTEGER;
ALTER TABLE settings ADD COLUMN recognizer_announce_channel_id INTEGER;
ALTER TABLE trivia_rounds ADD COLUMN temp_channel INTEGER NOT NULL DEFAULT 0;
ALTER TABLE recognizer_rounds ADD COLUMN temp_channel INTEGER NOT NULL DEFAULT 0;
"""

# v15: editable game posts (Thunder, 2026-12-16). Each game's running post can be rewritten on its admin page, with
# {name}s for live values (posttext). NULL means the built-in text.
_SCHEMA_V15 = """
ALTER TABLE settings ADD COLUMN post_decrypt TEXT;
ALTER TABLE settings ADD COLUMN post_glitch TEXT;
ALTER TABLE settings ADD COLUMN post_surge TEXT;
ALTER TABLE settings ADD COLUMN post_heist TEXT;
ALTER TABLE settings ADD COLUMN post_recognizer TEXT;
ALTER TABLE settings ADD COLUMN post_trivia TEXT;
"""

# v16: MCP's status thought (Thunder, 2026-12-16): the line under its name in the member list. One a day, from Gemini
# or the editable list (status_fallbacks, NULL = the 20 built-in ones); status_today and status_day keep the day's
# pick so a restart doesn't change it. status_fixed shows instead until status_fixed_until (UTC), NULL = forever.
_SCHEMA_V16 = """
ALTER TABLE settings ADD COLUMN status_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN status_ai INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN status_fallbacks TEXT;
ALTER TABLE settings ADD COLUMN status_today TEXT;
ALTER TABLE settings ADD COLUMN status_day TEXT;
ALTER TABLE settings ADD COLUMN status_fixed TEXT;
ALTER TABLE settings ADD COLUMN status_fixed_until TEXT;
"""

# v17: Glitch Hunt posts are removed a while after they're captured or fade (glitch_delete_minutes, 0 keeps them);
# removed_at marks the ones already removed.
_SCHEMA_V17 = """
ALTER TABLE settings ADD COLUMN glitch_delete_minutes INTEGER NOT NULL DEFAULT 60;
ALTER TABLE glitches ADD COLUMN removed_at TEXT;
"""

# v18: Decrypt the Grid deletes the last round's post and its "Grid decrypted" post when the next round starts
# (Thunder, 2026-12-16). winner_message_id is that winner post; both ids are set to NULL once deleted.
_SCHEMA_V18 = """
ALTER TABLE word_rounds ADD COLUMN winner_message_id INTEGER;
"""

# v19: Gemini picks Decrypt the Grid's word and clue each day (Thunder, 2026-12-16); the word list is the fallback.
# decrypt_ai turns it off; word_source says where each round's word came from ("gemini" or "list", NULL = older rounds).
_SCHEMA_V19 = """
ALTER TABLE settings ADD COLUMN decrypt_ai INTEGER NOT NULL DEFAULT 1;
ALTER TABLE word_rounds ADD COLUMN word_source TEXT;
"""

# v20: Decrypt the Grid stays open all day after it's solved (Thunder, 2026-12-17). The first solver still wins
# (winner_id); everyone who solves it after that gets decrypt_late_shards Cipher Shards (no rank multiplier),
# decrypt_late_energy_pct percent of a win's Energy and, when decrypt_late_win is on, a game win, once, recorded in
# word_solves. The "Grid decrypted"
# post can go to its own announcement channel (decrypt_announce_channel_id, NULL = the game channel), so the round
# remembers where it posted (winner_channel_id) to delete it when the next round starts.
_SCHEMA_V20 = """
CREATE TABLE word_solves (
    round_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    shards    INTEGER NOT NULL,
    guesses   INTEGER,
    solved_at TEXT NOT NULL,
    PRIMARY KEY (round_id, user_id)
);
ALTER TABLE settings ADD COLUMN decrypt_announce_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN decrypt_late_shards INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN decrypt_late_energy_pct INTEGER NOT NULL DEFAULT 50;
ALTER TABLE settings ADD COLUMN decrypt_late_win INTEGER NOT NULL DEFAULT 1;
ALTER TABLE word_rounds ADD COLUMN winner_channel_id INTEGER;
"""

# v21: Glitch Hunt's count a day can be random. glitch_per_day is now the fewest, glitch_max_per_day the most;
# 0 (or anything below the fewest) keeps the count fixed at glitch_per_day, so existing servers behave the same.
_SCHEMA_V21 = """
ALTER TABLE settings ADD COLUMN glitch_max_per_day INTEGER NOT NULL DEFAULT 0;
"""

# v22: the event planner (Thunder, 2026-12-18). An event is the plan (name, channels, start time, repeat, options); each
# date it runs on is an event_dates row with its own Discord scheduled event and posts, made when the date before it
# finishes. Reminders are a list per event (final = tags only those signed up and carries the delay buttons). Signups
# come from MCP's Sign up button or Discord's Interested click (source). Game suggestions are per date; event_games
# remembers how often each game won a poll. event_posts holds edited post text per event and kind (NULL row = the
# built-in text). Times are UTC ISO strings; the start time and first date are Pacific, as typed on the page.
_SCHEMA_V22 = """
CREATE TABLE events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id           INTEGER NOT NULL,
    name                TEXT    NOT NULL,
    description         TEXT    NOT NULL DEFAULT '',
    planning_channel_id INTEGER,
    voice_channel_id    INTEGER,
    first_date          TEXT    NOT NULL,
    start_time          TEXT    NOT NULL DEFAULT '19:00',
    length_minutes      INTEGER NOT NULL DEFAULT 180,
    repeat              TEXT    NOT NULL DEFAULT 'weekly',
    ping_role_id        INTEGER,
    signup_enabled      INTEGER NOT NULL DEFAULT 1,
    autostart_enabled   INTEGER NOT NULL DEFAULT 1,
    autostart_window    INTEGER NOT NULL DEFAULT 30,
    cancel_enabled      INTEGER NOT NULL DEFAULT 1,
    poll_enabled        INTEGER NOT NULL DEFAULT 0,
    suggest_close_hours INTEGER NOT NULL DEFAULT 24,
    poll_end_hours      INTEGER NOT NULL DEFAULT 1,
    poll_answers        INTEGER NOT NULL DEFAULT 10,
    poll_remembered     INTEGER NOT NULL DEFAULT 1,
    reward_enabled      INTEGER NOT NULL DEFAULT 0,
    reward_energy       INTEGER NOT NULL DEFAULT 10,
    reward_shards       INTEGER NOT NULL DEFAULT 0,
    reward_minutes      INTEGER NOT NULL DEFAULT 60,
    paused              INTEGER NOT NULL DEFAULT 0,
    created_by          INTEGER,
    created_at          TEXT    NOT NULL
);
CREATE INDEX idx_events_server ON events (server_id);

CREATE TABLE event_reminders (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    enabled  INTEGER NOT NULL DEFAULT 1,
    final    INTEGER NOT NULL DEFAULT 0,
    amount   INTEGER NOT NULL DEFAULT 4,
    unit     TEXT    NOT NULL DEFAULT 'hours'
);

CREATE TABLE event_posts (
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    kind     TEXT    NOT NULL,
    text     TEXT    NOT NULL,
    PRIMARY KEY (event_id, kind)
);

CREATE TABLE event_dates (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id            INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    server_id           INTEGER NOT NULL,
    starts_at           TEXT    NOT NULL,
    status              TEXT    NOT NULL DEFAULT 'scheduled',
    delay_minutes       INTEGER NOT NULL DEFAULT 0,
    delayed_by          INTEGER,
    discord_event_id    INTEGER,
    channel_id          INTEGER,
    signup_message_id   INTEGER,
    suggest_message_id  INTEGER,
    poll_message_id     INTEGER,
    poll_closed         INTEGER NOT NULL DEFAULT 0,
    winner_game         TEXT,
    started_at          TEXT,
    ended_at            TEXT,
    rewarded_at         TEXT,
    note                TEXT,
    created_at          TEXT    NOT NULL
);
CREATE INDEX idx_event_dates_open ON event_dates (server_id, status);
CREATE INDEX idx_event_dates_event ON event_dates (event_id, starts_at);

CREATE TABLE event_reminders_sent (
    date_id     INTEGER NOT NULL REFERENCES event_dates(id) ON DELETE CASCADE,
    reminder_id INTEGER NOT NULL,
    message_id  INTEGER,
    sent_at     TEXT    NOT NULL,
    PRIMARY KEY (date_id, reminder_id)
);

CREATE TABLE event_signups (
    date_id    INTEGER NOT NULL REFERENCES event_dates(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL,
    source     TEXT    NOT NULL DEFAULT 'button',
    created_at TEXT    NOT NULL,
    PRIMARY KEY (date_id, user_id)
);

CREATE TABLE event_suggestions (
    date_id    INTEGER NOT NULL REFERENCES event_dates(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL,
    game_key   TEXT    NOT NULL,
    name       TEXT    NOT NULL,
    created_at TEXT    NOT NULL,
    PRIMARY KEY (date_id, user_id, game_key)
);

CREATE TABLE event_games (
    server_id   INTEGER NOT NULL,
    game_key    TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    plays       INTEGER NOT NULL DEFAULT 0,
    last_played TEXT,
    PRIMARY KEY (server_id, game_key)
);

ALTER TABLE settings ADD COLUMN event_planning_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN event_voice_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN event_ping_role_id INTEGER;
ALTER TABLE settings ADD COLUMN event_repeat TEXT NOT NULL DEFAULT 'weekly';
ALTER TABLE settings ADD COLUMN event_start_time TEXT NOT NULL DEFAULT '19:00';
ALTER TABLE settings ADD COLUMN event_length_minutes INTEGER NOT NULL DEFAULT 180;
ALTER TABLE settings ADD COLUMN event_on_signup INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN event_on_reminder INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN event_on_final INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN event_on_poll INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN event_on_autostart INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN event_on_cancel INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN event_on_reward INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN event_reminder_hours INTEGER NOT NULL DEFAULT 4;
ALTER TABLE settings ADD COLUMN event_final_minutes INTEGER NOT NULL DEFAULT 15;
ALTER TABLE settings ADD COLUMN event_suggest_hours INTEGER NOT NULL DEFAULT 24;
ALTER TABLE settings ADD COLUMN event_poll_hours INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN event_window_minutes INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN event_delay_short INTEGER NOT NULL DEFAULT 15;
ALTER TABLE settings ADD COLUMN event_delay_long INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN event_delay_who TEXT NOT NULL DEFAULT 'signed';
ALTER TABLE settings ADD COLUMN event_remember_plays INTEGER NOT NULL DEFAULT 2;
ALTER TABLE settings ADD COLUMN event_poll_answers INTEGER NOT NULL DEFAULT 10;
"""

# v23 (Thunder, 2026-12-18): when an event's signup opens, as an amount before the start (0 = as soon as the date is
# set up, which is how v22 worked).
_SCHEMA_V23 = """
ALTER TABLE events ADD COLUMN signup_open_amount INTEGER NOT NULL DEFAULT 0;
ALTER TABLE events ADD COLUMN signup_open_unit TEXT NOT NULL DEFAULT 'days';
ALTER TABLE settings ADD COLUMN event_signup_amount INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN event_signup_unit TEXT NOT NULL DEFAULT 'days';
"""

# v24 (Thunder, 2026-12-18): suggestions close and poll ends can be hours or minutes before the start, like
# reminders. The amounts stay in suggest_close_hours / poll_end_hours (and the settings' *_hours); the unit says which.
_SCHEMA_V24 = """
ALTER TABLE events ADD COLUMN suggest_close_unit TEXT NOT NULL DEFAULT 'hours';
ALTER TABLE events ADD COLUMN poll_end_unit TEXT NOT NULL DEFAULT 'hours';
ALTER TABLE settings ADD COLUMN event_suggest_unit TEXT NOT NULL DEFAULT 'hours';
ALTER TABLE settings ADD COLUMN event_poll_unit TEXT NOT NULL DEFAULT 'hours';
"""

# v25: Decrypt the Grid can run several rounds a day (Thunder, 2026-12-18). decrypt_times is the day's round times,
# Pacific "HH:MM" separated by spaces, a "-" in front of one that is switched off. A round is now one per day AND slot
# (its start time), so the table is rebuilt to swap UNIQUE (server_id, day) for UNIQUE (server_id, day, slot); old
# rounds get slot 12:00. ends_at is when the next round is due (NULL on old rounds: noon the next day), hint_minutes
# the round's hint times in minutes after the start (NULL: 2, 4, 6 and 10 hours) and reward_pct the share of a win's
# Cipher Shards and Energy it pays (decrypt_extra_pct from the day's second round on). streak_needs says whether any
# round or every round of a day has to be solved for the Cipher Streak.
_SCHEMA_V25 = """
CREATE TABLE word_rounds_v25 (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id         INTEGER NOT NULL,
    day               TEXT    NOT NULL,
    slot              TEXT    NOT NULL DEFAULT '12:00',
    word              TEXT    NOT NULL,
    channel_id        INTEGER,
    message_id        INTEGER,
    started_at        TEXT    NOT NULL,
    ends_at           TEXT,
    hint_minutes      TEXT,
    reward_pct        INTEGER NOT NULL DEFAULT 100,
    hints_revealed    INTEGER NOT NULL DEFAULT 0,
    clue              TEXT,
    guesses           INTEGER NOT NULL DEFAULT 0,
    winner_id         INTEGER,
    solved_at         TEXT,
    shards_awarded    INTEGER,
    closed            INTEGER NOT NULL DEFAULT 0,
    hint_message_ids  TEXT,
    winner_guesses    INTEGER,
    winner_message_id INTEGER,
    word_source       TEXT,
    winner_channel_id INTEGER,
    UNIQUE (server_id, day, slot)
);
INSERT INTO word_rounds_v25 (id, server_id, day, slot, word, channel_id, message_id, started_at, hints_revealed, clue,
                             guesses, winner_id, solved_at, shards_awarded, closed, hint_message_ids, winner_guesses,
                             winner_message_id, word_source, winner_channel_id)
    SELECT id, server_id, day, '12:00', word, channel_id, message_id, started_at, hints_revealed, clue, guesses,
           winner_id, solved_at, shards_awarded, closed, hint_message_ids, winner_guesses, winner_message_id,
           word_source, winner_channel_id FROM word_rounds;
DROP TABLE word_rounds;
ALTER TABLE word_rounds_v25 RENAME TO word_rounds;
CREATE INDEX idx_word_rounds_server_day ON word_rounds (server_id, day);
ALTER TABLE settings ADD COLUMN decrypt_times TEXT NOT NULL DEFAULT '12:00';
ALTER TABLE settings ADD COLUMN decrypt_hint_mode TEXT NOT NULL DEFAULT 'spread';
ALTER TABLE settings ADD COLUMN decrypt_extra_pct INTEGER NOT NULL DEFAULT 50;
ALTER TABLE settings ADD COLUMN streak_needs TEXT NOT NULL DEFAULT 'any';
"""

# v26 (Thunder, 2026-12-18): audit entries get a tag (auditlog.py; it decides how long they're kept), and Gemini
# token usage per call, for Audit > AI Usage. One key serves every server, so
# rows carry no server_id. `day` and `hour` are Pacific. Only counts are kept: no prompt, reply or member.
_SCHEMA_V26 = """
CREATE TABLE ai_usage (
    id              INTEGER PRIMARY KEY,
    created_at      TEXT    NOT NULL,
    day             TEXT    NOT NULL,
    hour            INTEGER NOT NULL,
    feature         TEXT    NOT NULL,
    model           TEXT    NOT NULL DEFAULT '',
    ok              INTEGER NOT NULL DEFAULT 1,
    prompt_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens   INTEGER NOT NULL DEFAULT 0,
    thoughts_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_ai_usage_day ON ai_usage (day);
ALTER TABLE audit_log ADD COLUMN tag TEXT NOT NULL DEFAULT '';
CREATE INDEX idx_audit_server_tag ON audit_log (server_id, tag, created_at);
"""

# v27 (Thunder, 2026-12-18): name changes MCP can't make itself (the member's roles are above MCP's, or Discord
# refused) go to the admins in the audit channel with a Complete button. kind: rename, undo or restore.
# Cipher Shards are only charged when an admin presses Complete. status: open, done or cancelled.
_SCHEMA_V27 = """
CREATE TABLE name_requests (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id     INTEGER NOT NULL,
    kind          TEXT    NOT NULL,
    requester_id  INTEGER,
    target_id     INTEGER NOT NULL,
    new_nick      TEXT,
    original_nick TEXT,
    cost          INTEGER NOT NULL DEFAULT 0,
    days          INTEGER NOT NULL DEFAULT 0,
    rename_id     INTEGER,
    why           TEXT    NOT NULL DEFAULT '',
    channel_id    INTEGER,
    message_id    INTEGER,
    status        TEXT    NOT NULL DEFAULT 'open',
    created_at    TEXT    NOT NULL,
    resolved_at   TEXT,
    resolved_by   INTEGER
);
CREATE INDEX idx_name_requests_open ON name_requests (server_id, status);
"""

# v28 (Thunder, 2026-12-18): Energy Surge overcharge. With surge_overcharge on, the Grid can go past the goal and
# every further full goal adds surge_overcharge_bonus x its level to the payout (surge.overcharge_reward). Each surge
# keeps the bonus it started with (0 = overcharge off), the highest level announced, and what each member was paid.
_SCHEMA_V28 = """
ALTER TABLE settings ADD COLUMN surge_overcharge INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN surge_overcharge_bonus INTEGER NOT NULL DEFAULT 10;
ALTER TABLE surges ADD COLUMN overcharge_bonus INTEGER NOT NULL DEFAULT 0;
ALTER TABLE surges ADD COLUMN overcharge_level INTEGER NOT NULL DEFAULT 0;
ALTER TABLE surges ADD COLUMN paid_reward INTEGER;
"""

# v29 (Thunder, 2026-12-18): custom rewards an admin makes on Settings > Rewards > Custom (button text, post text,
# cost, on/off). MCP can't do them itself, so buying one posts a request in the audit channel with Complete and
# Cancel, like name_requests. Cipher Shards are only taken on Complete. A request keeps the label and cost it was
# bought at, so editing or deleting the reward later doesn't change it. status: open, done or cancelled.
_SCHEMA_V29 = """
CREATE TABLE custom_rewards (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id   INTEGER NOT NULL,
    label       TEXT    NOT NULL,
    description TEXT    NOT NULL DEFAULT '',
    cost        INTEGER NOT NULL DEFAULT 0,
    enabled     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL
);
CREATE INDEX idx_custom_rewards_server ON custom_rewards (server_id);
CREATE TABLE reward_requests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id   INTEGER NOT NULL,
    reward_id   INTEGER,
    label       TEXT    NOT NULL,
    cost        INTEGER NOT NULL DEFAULT 0,
    buyer_id    INTEGER NOT NULL,
    note        TEXT    NOT NULL DEFAULT '',
    channel_id  INTEGER,
    message_id  INTEGER,
    status      TEXT    NOT NULL DEFAULT 'open',
    created_at  TEXT    NOT NULL,
    resolved_at TEXT,
    resolved_by INTEGER
);
CREATE INDEX idx_reward_requests_server ON reward_requests (server_id, status);
"""

# v30 (Thunder, 2026-12-18): custom rewards can ask the buyer for things when they redeem: up to 5 fields, each a
# text box, an image upload or a file upload (rewards.normalize_fields). `fields` is a JSON list of
# {"name", "request", "kind", "required"}; a request's `answers` is a JSON list of {"name", "kind", "value"} where
# value is the text, or the names of the files posted with the request in the audit channel.
_SCHEMA_V30 = """
ALTER TABLE custom_rewards ADD COLUMN fields TEXT NOT NULL DEFAULT '[]';
ALTER TABLE reward_requests ADD COLUMN answers TEXT NOT NULL DEFAULT '[]';
"""

# v31 (Thunder, 2026-12-18): Gemini writes a fresh line for each rank upgrade post (rankup.py) unless this is off.
_SCHEMA_V31 = """
ALTER TABLE settings ADD COLUMN rankup_ai INTEGER NOT NULL DEFAULT 1;
"""

# v32 (Thunder, 2026-12-18): rewards can be limited to ranks. Each is a comma list of rank numbers that may buy it
# (rewards.parse_ranks); empty means every rank. Undo rename has none: anyone renamed can always undo.
_SCHEMA_V32 = """
ALTER TABLE custom_rewards ADD COLUMN ranks TEXT NOT NULL DEFAULT '';
ALTER TABLE settings ADD COLUMN rename_ranks TEXT NOT NULL DEFAULT '';
ALTER TABLE settings ADD COLUMN mute_ranks TEXT NOT NULL DEFAULT '';
ALTER TABLE settings ADD COLUMN shield_ranks TEXT NOT NULL DEFAULT '';
ALTER TABLE settings ADD COLUMN hint_ranks TEXT NOT NULL DEFAULT '';
ALTER TABLE settings ADD COLUMN gift_ranks TEXT NOT NULL DEFAULT '';
"""

# v33 (Thunder, 2026-12-18): slash commands an admin turned off on Settings > Commands, by full name ("mcp rank
# set"). Off commands are left out of the server's command list in Discord (slash.filter_payload).
_SCHEMA_V33 = """
CREATE TABLE disabled_commands (
    server_id INTEGER NOT NULL,
    name      TEXT    NOT NULL,
    PRIMARY KEY (server_id, name)
);
"""

# v34 (Thunder, 2026-12-19): Disc Check, the movie barcode game. Rounds start on admin-listed weekday + time slots
# (diskcheck_slots, "4@19:00 -6@15:00": Monday 0, "-" = off) and stay open diskcheck_hours. tmdb_id names the film in
# the barcode library folder; title and year are kept so old rounds still read after the files change. Guesses keep
# a count per member; solved_at is when they locked in (the tie-break). place/shards/energy are filled at close.
_SCHEMA_V34 = """
ALTER TABLE settings ADD COLUMN diskcheck_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN diskcheck_slots TEXT NOT NULL DEFAULT '4@19:00';
ALTER TABLE settings ADD COLUMN diskcheck_hours INTEGER NOT NULL DEFAULT 12;
ALTER TABLE settings ADD COLUMN diskcheck_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN diskcheck_category_id INTEGER;
ALTER TABLE settings ADD COLUMN diskcheck_announce_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN diskcheck_shards TEXT NOT NULL DEFAULT '5,4,3,1';
ALTER TABLE settings ADD COLUMN diskcheck_energy TEXT NOT NULL DEFAULT '20,15,15,10';
ALTER TABLE settings ADD COLUMN diskcheck_skip TEXT NOT NULL DEFAULT '';
ALTER TABLE settings ADD COLUMN post_diskcheck TEXT;

CREATE TABLE diskcheck_rounds (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id      INTEGER NOT NULL,
    day            TEXT    NOT NULL,
    slot           TEXT    NOT NULL,
    tmdb_id        INTEGER NOT NULL,
    title          TEXT    NOT NULL,
    year           INTEGER,
    channel_id     INTEGER,
    message_id     INTEGER,
    temp_channel   INTEGER NOT NULL DEFAULT 0,
    hours          INTEGER NOT NULL,
    hints_revealed INTEGER NOT NULL DEFAULT 0,
    started_at     TEXT    NOT NULL,
    closes_at      TEXT    NOT NULL,
    closed         INTEGER NOT NULL DEFAULT 0,
    results_message_id INTEGER,
    UNIQUE (server_id, day, slot)
);

CREATE TABLE diskcheck_guesses (
    round_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    guesses   INTEGER NOT NULL DEFAULT 0,
    solved_at TEXT,
    place     INTEGER,
    shards    INTEGER NOT NULL DEFAULT 0,
    energy    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (round_id, user_id)
);
"""

# v35 (Thunder, 2026-12-20): Disc Check hint timing is a spread over the round or the admin's own times
# (diskcheck_hint_mode "spread"/"fixed"; diskcheck_hint_times = minutes after the start, comma separated). Each round
# keeps the plan it started with in hint_minutes (NULL on older rounds = the spread from its hours).
_SCHEMA_V35 = """
ALTER TABLE settings ADD COLUMN diskcheck_hint_mode TEXT NOT NULL DEFAULT 'spread';
ALTER TABLE settings ADD COLUMN diskcheck_hint_times TEXT NOT NULL DEFAULT '120,240,360,600';
ALTER TABLE diskcheck_rounds ADD COLUMN hint_minutes TEXT;
"""

# v36 (Thunder, 2026-12-21): event game polls can let each member pick more than one game (Events > Settings,
# off by default = one pick, as before).
_SCHEMA_V36 = """
ALTER TABLE settings ADD COLUMN event_poll_multi INTEGER NOT NULL DEFAULT 0;
"""

# v37 (Thunder, 2026-12-21): Disc Check guess multipliers. Once hint N is out, each guess counts as
# diskcheck_hint_weights[N-1] guesses ("2,3,4,8"). A round keeps the multipliers it started with in guess_weights
# (NULL on older rounds = every guess counts 1). score is the weighted total the ranking uses; guesses stays the
# plain count. Existing rows start with score = guesses.
_SCHEMA_V37 = """
ALTER TABLE settings ADD COLUMN diskcheck_hint_weights TEXT NOT NULL DEFAULT '2,3,4,8';
ALTER TABLE diskcheck_rounds ADD COLUMN guess_weights TEXT;
ALTER TABLE diskcheck_guesses ADD COLUMN score INTEGER NOT NULL DEFAULT 0;
UPDATE diskcheck_guesses SET score = guesses;
"""

# v38: Decrypt the Grid can post each round's results to the announcement channel when the round ends (Thunder,
# 2026-12-21): the five members who decrypted it in the fewest guesses, with the hints they had out, and a line for the
# first solver if they aren't in it. decrypt_results turns it on (off by default); post_decrypt_results is its editable
# text (posttext, NULL = built-in).
_SCHEMA_V38 = """
ALTER TABLE settings ADD COLUMN decrypt_results INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN post_decrypt_results TEXT;
"""

# v39: temporary channels for every game (Thunder, 2026-12-21). Decrypt the Grid, Glitch Hunt, Energy Surge and Data
# Heist get the same "Temporary channel category" (empty = off) and "Announcement channel" settings as Grid Trivia,
# Recognizer Patrol and Disc Check. Decrypt already had its announcement channel (decrypt_announce_channel_id).
_SCHEMA_V39 = """
ALTER TABLE settings ADD COLUMN decrypt_category_id INTEGER;
ALTER TABLE settings ADD COLUMN glitch_category_id INTEGER;
ALTER TABLE settings ADD COLUMN glitch_announce_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN surge_category_id INTEGER;
ALTER TABLE settings ADD COLUMN surge_announce_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN heist_category_id INTEGER;
ALTER TABLE settings ADD COLUMN heist_announce_channel_id INTEGER;
ALTER TABLE word_rounds ADD COLUMN temp_channel INTEGER NOT NULL DEFAULT 0;
ALTER TABLE glitches ADD COLUMN temp_channel INTEGER NOT NULL DEFAULT 0;
ALTER TABLE surges ADD COLUMN temp_channel INTEGER NOT NULL DEFAULT 0;
ALTER TABLE heists ADD COLUMN temp_channel INTEGER NOT NULL DEFAULT 0;
"""

# v40: rewards that need an admin (custom rewards, and name changes MCP can't make itself) can go to their own
# channel instead of the busy audit channel. NULL keeps them in the audit channel.
_SCHEMA_V40 = """
ALTER TABLE settings ADD COLUMN reward_request_channel_id INTEGER;
"""

# v41: Energy Surge auto-adjust. With surge_auto_adjust on, each goal type follows its own last surge (raised 20%
# when it was met, the same when it wasn't) and overcharge steps by that last goal. step / voice_step are the
# overcharge steps a surge started with (messages or voice minutes, voice_step for a "both" week's voice goal); NULL
# means the surge wasn't auto-adjusted and steps by its own goal, as before.
_SCHEMA_V41 = """
ALTER TABLE settings ADD COLUMN surge_auto_adjust INTEGER NOT NULL DEFAULT 0;
ALTER TABLE surges ADD COLUMN step INTEGER;
ALTER TABLE surges ADD COLUMN voice_step INTEGER;
"""

# v42: Energy Surge random length. With surge_random_days on, each surge runs 1 to 7 days (surges.days) and its goals
# are that share of a full week's goal. surge_next_days is the next surge's length, drawn ahead and kept so a restart
# or the admin page doesn't redraw it. weekly / voice_weekly are the full-week goals a surge was scaled from, which
# auto-adjust follows; NULL on older surges, which ran seven days, so their goal is the weekly goal. Auto-adjust now
# drops a missed goal back one raise instead of keeping it (no schema change for that).
_SCHEMA_V42 = """
ALTER TABLE settings ADD COLUMN surge_random_days INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN surge_next_days INTEGER;
ALTER TABLE surges ADD COLUMN days INTEGER NOT NULL DEFAULT 7;
ALTER TABLE surges ADD COLUMN weekly INTEGER;
ALTER TABLE surges ADD COLUMN voice_weekly INTEGER;
"""

# v43: the rank bonus (winnings times x1 to x5 by rank) is picked per game. rank_bonus_games is a comma list of
# rankbonus.GAMES keys; the default is the two games that already had it. surges.paid_total is what a surge paid
# altogether, since members no longer all get the same; NULL on older surges (paid_count times paid_reward).
_SCHEMA_V43 = """
ALTER TABLE settings ADD COLUMN rank_bonus_games TEXT NOT NULL DEFAULT 'decrypt,diskcheck';
ALTER TABLE surges ADD COLUMN paid_total INTEGER;
"""

# v44: each rank's bonus can be edited. A comma list, Rank 1 first; the default is the fixed x1 to x5 from before.
_SCHEMA_V44 = """
ALTER TABLE settings ADD COLUMN rank_bonus_values TEXT NOT NULL DEFAULT '1,1,2,2,3,3,4,4,5,5';
"""

# v45: a mute MCP can't make (or lift) itself becomes a reward request too. kind is custom, mute or unmute. target_id
# and minutes are the mute asked for, mute_id the running mute an unmute request ends, why the reason MCP couldn't.
_SCHEMA_V45 = """
ALTER TABLE reward_requests ADD COLUMN kind TEXT NOT NULL DEFAULT 'custom';
ALTER TABLE reward_requests ADD COLUMN target_id INTEGER;
ALTER TABLE reward_requests ADD COLUMN minutes INTEGER NOT NULL DEFAULT 0;
ALTER TABLE reward_requests ADD COLUMN mute_id INTEGER;
ALTER TABLE reward_requests ADD COLUMN why TEXT NOT NULL DEFAULT '';
"""

# v46: tags on events and on remembered games (comma lists), so a tagged event's poll only draws on remembered games
# that share a tag. Single or multiple choice moves from one server-wide switch to each event; events that already
# exist keep what the switch said, and the switch is now the default for new events.
_SCHEMA_V46 = """
ALTER TABLE events ADD COLUMN tags TEXT NOT NULL DEFAULT '';
ALTER TABLE event_games ADD COLUMN tags TEXT NOT NULL DEFAULT '';
ALTER TABLE events ADD COLUMN poll_multi INTEGER NOT NULL DEFAULT 0;
UPDATE events SET poll_multi = COALESCE(
    (SELECT event_poll_multi FROM settings WHERE settings.server_id = events.server_id), 0);
"""

# v47: Decrypt guesses must be real words. word_checks keeps each answer from Gemini, so a word is only asked about
# once. The words are shared by every server; who guessed them isn't kept here.
_SCHEMA_V47 = """
ALTER TABLE settings ADD COLUMN decrypt_word_check INTEGER NOT NULL DEFAULT 1;
CREATE TABLE word_checks (
    word TEXT PRIMARY KEY,
    is_word INTEGER NOT NULL,
    checked_at TEXT NOT NULL
);
"""

# v48: the Telemetry report's live stream line gets its own switch. Off, Go Live starts aren't recorded either.
_SCHEMA_V48 = """
ALTER TABLE settings ADD COLUMN report_streams INTEGER NOT NULL DEFAULT 0;
"""

# v49: Firewall Breach, the raid game. raids is one raid from its schedule to its end (status: raid.py). queued is how
# many questions wait behind the open one, and timer_from when the last one arrived (NULL while the queue is full).
# settled is set once an ended raid is paid and reported, so a restart in between finishes the job. raid_questions
# holds questions written ahead ("stock") as well as asked ones; crossed is the choices ruled out, intel the two a
# solved cipher leaves. A raid_players row with no role is someone who only typed a phrase or blocked an alert.
# role_given is the Discord role MCP added and still has to remove. shards is NULL until the player is paid.
_SCHEMA_V49 = """
ALTER TABLE settings ADD COLUMN raid_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN raid_signup_day INTEGER NOT NULL DEFAULT 4;
ALTER TABLE settings ADD COLUMN raid_signup_hour INTEGER NOT NULL DEFAULT 20;
ALTER TABLE settings ADD COLUMN raid_signup_hours INTEGER NOT NULL DEFAULT 8;
ALTER TABLE settings ADD COLUMN raid_hours INTEGER NOT NULL DEFAULT 48;
ALTER TABLE settings ADD COLUMN raid_min_players INTEGER NOT NULL DEFAULT 3;
ALTER TABLE settings ADD COLUMN raid_late_join INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN raid_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN raid_category_id INTEGER;
ALTER TABLE settings ADD COLUMN raid_announce_channel_id INTEGER;
ALTER TABLE settings ADD COLUMN raid_announce INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN raid_announce_hours INTEGER NOT NULL DEFAULT 24;
ALTER TABLE settings ADD COLUMN raid_ping_role_id INTEGER;
ALTER TABLE settings ADD COLUMN raid_scanner_role_id INTEGER;
ALTER TABLE settings ADD COLUMN raid_breaker_role_id INTEGER;
ALTER TABLE settings ADD COLUMN raid_patcher_role_id INTEGER;
ALTER TABLE settings ADD COLUMN raid_role_warning INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN raid_role_gap INTEGER NOT NULL DEFAULT 3;
ALTER TABLE settings ADD COLUMN raid_boss_name TEXT NOT NULL DEFAULT 'The Firewall';
ALTER TABLE settings ADD COLUMN raid_base_hp INTEGER NOT NULL DEFAULT 2000;
ALTER TABLE settings ADD COLUMN raid_player_hp INTEGER NOT NULL DEFAULT 200;
ALTER TABLE settings ADD COLUMN raid_late_chance INTEGER NOT NULL DEFAULT 50;
ALTER TABLE settings ADD COLUMN raid_late_hp INTEGER NOT NULL DEFAULT 200;
ALTER TABLE settings ADD COLUMN raid_damage INTEGER NOT NULL DEFAULT 100;
ALTER TABLE settings ADD COLUMN raid_wrong_cut INTEGER NOT NULL DEFAULT 25;
ALTER TABLE settings ADD COLUMN raid_min_damage INTEGER NOT NULL DEFAULT 25;
ALTER TABLE settings ADD COLUMN raid_scan_bonus INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN raid_picture INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN raid_slow_minutes INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN raid_fast_minutes INTEGER NOT NULL DEFAULT 5;
ALTER TABLE settings ADD COLUMN raid_queue INTEGER NOT NULL DEFAULT 4;
ALTER TABLE settings ADD COLUMN raid_breaker_wait INTEGER NOT NULL DEFAULT 120;
ALTER TABLE settings ADD COLUMN raid_scanner_wait INTEGER NOT NULL DEFAULT 15;
ALTER TABLE settings ADD COLUMN raid_cap_start INTEGER NOT NULL DEFAULT 100;
ALTER TABLE settings ADD COLUMN raid_drain_right INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN raid_drain_scanned INTEGER NOT NULL DEFAULT 20;
ALTER TABLE settings ADD COLUMN raid_drain_blind INTEGER NOT NULL DEFAULT 50;
ALTER TABLE settings ADD COLUMN raid_charge_pct INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN raid_charge_minutes INTEGER NOT NULL DEFAULT 15;
ALTER TABLE settings ADD COLUMN raid_charge_wait INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN raid_breakout_pct INTEGER NOT NULL DEFAULT 5;
ALTER TABLE settings ADD COLUMN raid_breakout_minutes INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN raid_alert_minutes INTEGER NOT NULL DEFAULT 2;
ALTER TABLE settings ADD COLUMN raid_alerts INTEGER NOT NULL DEFAULT 8;
ALTER TABLE settings ADD COLUMN raid_heal_low INTEGER NOT NULL DEFAULT 5;
ALTER TABLE settings ADD COLUMN raid_heal_high INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN raid_heal_cap INTEGER NOT NULL DEFAULT 25;
ALTER TABLE settings ADD COLUMN raid_block_wait INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN raid_extra_minutes INTEGER NOT NULL DEFAULT 60;
ALTER TABLE settings ADD COLUMN raid_payouts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE settings ADD COLUMN raid_pay_min INTEGER NOT NULL DEFAULT 3;
ALTER TABLE settings ADD COLUMN raid_pay_base INTEGER NOT NULL DEFAULT 15;
ALTER TABLE settings ADD COLUMN raid_pay_pool INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN raid_pay_synergy INTEGER NOT NULL DEFAULT 5;
ALTER TABLE settings ADD COLUMN raid_synergy_pct INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings ADD COLUMN raid_pay_finisher INTEGER NOT NULL DEFAULT 10;
ALTER TABLE settings ADD COLUMN raid_loss_pct INTEGER NOT NULL DEFAULT 50;
ALTER TABLE settings ADD COLUMN post_raid TEXT;
ALTER TABLE settings ADD COLUMN post_raid_fight TEXT;
ALTER TABLE channel_settings ADD COLUMN raid_breakout INTEGER NOT NULL DEFAULT 0;

CREATE TABLE raids (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    signup_at TEXT NOT NULL,
    signup_minutes INTEGER NOT NULL,
    fight_minutes INTEGER NOT NULL,
    announced INTEGER NOT NULL DEFAULT 0,
    signup_ends TEXT,
    extended INTEGER NOT NULL DEFAULT 0,
    fight_at TEXT,
    ends_at TEXT,
    ended_at TEXT,
    settled INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    channel_id INTEGER,
    message_id INTEGER,
    temp_channel INTEGER NOT NULL DEFAULT 0,
    hp INTEGER NOT NULL DEFAULT 0,
    max_hp INTEGER NOT NULL DEFAULT 0,
    capacitor INTEGER NOT NULL DEFAULT 0,
    queued INTEGER NOT NULL DEFAULT 0,
    timer_from TEXT,
    phrases TEXT NOT NULL DEFAULT '[]',
    breakout_ends TEXT,
    breakout_posted INTEGER NOT NULL DEFAULT 0,
    breakout_done INTEGER NOT NULL DEFAULT 0,
    healed_pct INTEGER NOT NULL DEFAULT 0,
    finisher_id INTEGER,
    synergy INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX raids_by_server ON raids (server_id, status);

CREATE TABLE raid_players (
    raid_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT,
    joined_at TEXT,
    late INTEGER NOT NULL DEFAULT 0,
    role_given INTEGER,
    answers_right INTEGER NOT NULL DEFAULT 0,
    answers_wrong INTEGER NOT NULL DEFAULT 0,
    damage INTEGER NOT NULL DEFAULT 0,
    scans INTEGER NOT NULL DEFAULT 0,
    charges INTEGER NOT NULL DEFAULT 0,
    restored INTEGER NOT NULL DEFAULT 0,
    typed INTEGER NOT NULL DEFAULT 0,
    blocks INTEGER NOT NULL DEFAULT 0,
    wait_until TEXT,
    block_until TEXT,
    shards INTEGER,
    PRIMARY KEY (raid_id, user_id)
);

CREATE TABLE raid_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    raid_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'stock',
    n INTEGER,
    question TEXT NOT NULL,
    cipher TEXT NOT NULL,
    intel TEXT NOT NULL,
    source TEXT NOT NULL,
    opened_at TEXT,
    message_id INTEGER,
    crossed TEXT NOT NULL DEFAULT '',
    scans INTEGER NOT NULL DEFAULT 0,
    solved_by INTEGER,
    dealt INTEGER NOT NULL DEFAULT 0,
    shown INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX raid_questions_by_raid ON raid_questions (raid_id, status);
CREATE TABLE raid_scans (
    question_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (question_id, user_id)
);

CREATE TABLE raid_charges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    raid_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    phrase TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    restored INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE raid_typers (
    charge_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (charge_id, user_id)
);

CREATE TABLE raid_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    raid_id INTEGER NOT NULL,
    due_at TEXT NOT NULL,
    heal_pct INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    channel_id INTEGER,
    message_id INTEGER,
    expires_at TEXT,
    blocked_by INTEGER,
    shown INTEGER NOT NULL DEFAULT 0
);
"""

# v50: servers MCP was removed from, and when. Their data is deleted forget.LEFT_DAYS later unless MCP is added back.
_SCHEMA_V50 = """
CREATE TABLE departed_servers (
    server_id INTEGER PRIMARY KEY,
    left_at   TEXT    NOT NULL
);
"""

# v51: what each member guessed in Decrypt the Grid and Disc Check, in order (id), for Stats > Games. The games kept
# only counts before, so rounds from before this have none. Recognizer Patrol and Grid Trivia already keep each answer.
_SCHEMA_V51 = """
CREATE TABLE guess_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id  INTEGER NOT NULL,
    game       TEXT    NOT NULL,
    round_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    guess      TEXT    NOT NULL,
    correct    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL
);
CREATE INDEX idx_guess_log_member ON guess_log (server_id, user_id);
"""

# v52: a story of the heist under the Data Heist result (heiststory.py). The story itself isn't stored.
_SCHEMA_V52 = """
ALTER TABLE settings ADD COLUMN heist_story INTEGER NOT NULL DEFAULT 0;
"""

# v53: Firewall Breach breakouts with many short alerts. Alert time is in seconds, and the heal settings are the ends of
# a range. Settings still on their old default move to the new one; changed ones stay. SQLite can't change a column's
# default, so those columns are rebuilt, or a server added later would get the old numbers.
_SCHEMA_V53 = """
ALTER TABLE settings ADD COLUMN raid_alert_low INTEGER NOT NULL DEFAULT 20;
ALTER TABLE settings ADD COLUMN raid_alert_high INTEGER NOT NULL DEFAULT 30;
ALTER TABLE settings DROP COLUMN raid_alert_minutes;
ALTER TABLE settings ADD COLUMN raid_breakout_minutes_new INTEGER NOT NULL DEFAULT 15;
ALTER TABLE settings ADD COLUMN raid_alerts_new INTEGER NOT NULL DEFAULT 20;
ALTER TABLE settings ADD COLUMN raid_heal_low_new INTEGER NOT NULL DEFAULT 1;
ALTER TABLE settings ADD COLUMN raid_heal_high_new INTEGER NOT NULL DEFAULT 5;
UPDATE settings SET raid_breakout_minutes_new = raid_breakout_minutes WHERE raid_breakout_minutes != 30;
UPDATE settings SET raid_alerts_new = raid_alerts WHERE raid_alerts != 8;
UPDATE settings SET raid_heal_low_new = raid_heal_low, raid_heal_high_new = raid_heal_high
    WHERE raid_heal_low != 5 OR raid_heal_high != 10;
ALTER TABLE settings DROP COLUMN raid_breakout_minutes;
ALTER TABLE settings DROP COLUMN raid_alerts;
ALTER TABLE settings DROP COLUMN raid_heal_low;
ALTER TABLE settings DROP COLUMN raid_heal_high;
ALTER TABLE settings RENAME COLUMN raid_breakout_minutes_new TO raid_breakout_minutes;
ALTER TABLE settings RENAME COLUMN raid_alerts_new TO raid_alerts;
ALTER TABLE settings RENAME COLUMN raid_heal_low_new TO raid_heal_low;
ALTER TABLE settings RENAME COLUMN raid_heal_high_new TO raid_heal_high;
"""

MIGRATIONS = {1: _SCHEMA_V1, 2: _SCHEMA_V2, 3: _SCHEMA_V3, 4: _SCHEMA_V4, 5: _SCHEMA_V5, 6: _SCHEMA_V6, 7: _SCHEMA_V7, 8: _SCHEMA_V8,
              9: _SCHEMA_V9, 10: _SCHEMA_V10, 11: _SCHEMA_V11, 12: _SCHEMA_V12,
              13: _SCHEMA_V13, 14: _SCHEMA_V14, 15: _SCHEMA_V15, 16: _SCHEMA_V16, 17: _SCHEMA_V17,
              18: _SCHEMA_V18, 19: _SCHEMA_V19, 20: _SCHEMA_V20, 21: _SCHEMA_V21,
              22: _SCHEMA_V22, 23: _SCHEMA_V23, 24: _SCHEMA_V24, 25: _SCHEMA_V25, 26: _SCHEMA_V26,
              27: _SCHEMA_V27, 28: _SCHEMA_V28, 29: _SCHEMA_V29, 30: _SCHEMA_V30,
              31: _SCHEMA_V31, 32: _SCHEMA_V32, 33: _SCHEMA_V33,
              34: _SCHEMA_V34, 35: _SCHEMA_V35, 36: _SCHEMA_V36, 37: _SCHEMA_V37,
              38: _SCHEMA_V38, 39: _SCHEMA_V39, 40: _SCHEMA_V40, 41: _SCHEMA_V41, 42: _SCHEMA_V42,
              43: _SCHEMA_V43, 44: _SCHEMA_V44, 45: _SCHEMA_V45, 46: _SCHEMA_V46,
              47: _SCHEMA_V47, 48: _SCHEMA_V48, 49: _SCHEMA_V49, 50: _SCHEMA_V50, 51: _SCHEMA_V51,
              52: _SCHEMA_V52, 53: _SCHEMA_V53}

SETTINGS_DEFAULTS: dict[str, Any] = {
    "admin_role_id": None,
    "audit_channel_id": None,
    "welcome_enabled": 0,
    "welcome_channel_id": None,
    "welcome_template": None,
    "promo_channel_id": None,
    "announce_demotions": 0,
    "rankup_ai": 1,
    "demotion_floor": 5,
    "rank_bonus_games": "decrypt,diskcheck",
    "rank_bonus_values": "1,1,2,2,3,3,4,4,5,5",
    "upkeep_warning": "off",
    "xp_weights": "{}",
    "last_weekly_check": None,
    "last_upkeep_warning": None,
    "report_enabled": 0,
    "report_channel_id": None,
    "report_ai": 1,
    "report_streams": 0,
    "report_thresholds": "40,100,200,350",
    "report_member_role_id": None,
    "report_last_posted": None,
    "game_enabled": 0,
    "decrypt_ai": 1,
    "decrypt_word_check": 1,
    "decrypt_announce_channel_id": None,
    "decrypt_category_id": None,
    "glitch_category_id": None,
    "glitch_announce_channel_id": None,
    "surge_category_id": None,
    "surge_announce_channel_id": None,
    "heist_category_id": None,
    "heist_announce_channel_id": None,
    "decrypt_late_shards": 1,
    "decrypt_late_energy_pct": 50,
    "decrypt_late_win": 1,
    "decrypt_times": "12:00",
    "decrypt_hint_mode": "spread",
    "decrypt_extra_pct": 50,
    "decrypt_results": 0,
    "post_decrypt_results": None,
    "game_channel_id": None,
    "rename_enabled": 0,
    "rename_channel_id": None,
    "reward_request_channel_id": None,
    "rename_cost": 25,
    "rename_undo_cost": 10,
    "rename_days": 7,
    "rename_ai_check": 0,
    "rename_immune_role_id": None,
    "glitch_enabled": 0,
    "glitch_days": "0,1,2,3,4,5,6",
    "recognizer_days": "0,1,2,3,4,5,6",
    "heist_open_day": 0,
    "heist_open_hour": 9,
    "heist_crack_day": 4,
    "glitch_per_day": 2,
    "glitch_max_per_day": 0,
    "glitch_start_hour": 10,
    "glitch_end_hour": 22,
    "glitch_min_reward": 3,
    "glitch_max_reward": 8,
    "glitch_minutes": 10,
    "glitch_delete_minutes": 60,
    "surge_enabled": 0,
    "surge_channel_id": None,
    "surge_kind": "alternate",
    "surge_start_day": 0,
    "surge_hour": 9,
    "surge_next_start": None,
    "surge_messages": 500,
    "surge_voice_hours": 40,
    "surge_payout": 10,
    "surge_min_energy": 20,
    "surge_overcharge": 0,
    "surge_overcharge_bonus": 10,
    "surge_auto_adjust": 0,
    "surge_random_days": 0,
    "surge_next_days": None,
    "heist_enabled": 0,
    "heist_channel_id": None,
    "heist_seed": 10,
    "heist_max_stake": 50,
    "heist_base_chance": 40,
    "heist_chance_per_member": 5,
    "heist_max_chance": 80,
    "heist_multiplier": 150,
    "heist_on_fail": "lose",
    "heist_crack_hour": 18,
    "heist_story": 0,
    "recognizer_enabled": 0,
    "recognizer_channel_id": None,
    "recognizer_category_id": None,
    "recognizer_announce_channel_id": None,
    "recognizer_hour": 18,
    "recognizer_open_hours": 6,
    "recognizer_reward": 3,
    "recognizer_first_bonus": 2,
    "recognizer_min_age_days": 30,
    "streak_enabled": 0,
    "streak_reward": 10,
    "streak_needs": "any",
    "trivia_enabled": 0,
    "trivia_channel_id": None,
    "trivia_category_id": None,
    "trivia_announce_channel_id": None,
    "trivia_days": "0,1,2,3,4,5,6",
    "trivia_hour": 15,
    "trivia_questions": 5,
    "trivia_seconds": 20,
    "trivia_reward": 2,
    "trivia_perfect_bonus": 5,
    "shop_channel_id": None,
    "shop_posted_channel_id": None,
    "shop_message_id": None,
    "mute_enabled": 0,
    "mute_cost": 40,
    "mute_minutes": 5,
    "mute_protect_hours": 24,
    "mute_buyer_hours": 24,
    "shield_enabled": 0,
    "shield_cost": 30,
    "shield_days": 3,
    "gift_enabled": 0,
    "gift_daily_max": 50,
    "rename_ranks": "",
    "mute_ranks": "",
    "shield_ranks": "",
    "hint_ranks": "",
    "gift_ranks": "",
    "hint_enabled": 0,
    "hint_cost": 5,
    "post_decrypt": None,
    "post_glitch": None,
    "post_surge": None,
    "post_heist": None,
    "post_recognizer": None,
    "post_trivia": None,
    "status_enabled": 0,
    "status_ai": 1,
    "status_fallbacks": None,
    "status_today": None,
    "status_day": None,
    "status_fixed": None,
    "status_fixed_until": None,
    "event_planning_channel_id": None,
    "event_voice_channel_id": None,
    "event_ping_role_id": None,
    "event_repeat": "weekly",
    "event_start_time": "19:00",
    "event_length_minutes": 180,
    "event_on_signup": 1,
    "event_on_reminder": 1,
    "event_on_final": 1,
    "event_on_poll": 0,
    "event_on_autostart": 1,
    "event_on_cancel": 1,
    "event_on_reward": 0,
    "event_reminder_hours": 4,
    "event_final_minutes": 15,
    "event_suggest_hours": 24,
    "event_poll_hours": 1,
    "event_window_minutes": 30,
    "event_delay_short": 15,
    "event_delay_long": 30,
    "event_delay_who": "signed",
    "event_remember_plays": 2,
    "event_poll_answers": 10,
    "event_poll_multi": 0,
    "event_signup_amount": 0,
    "event_signup_unit": "days",
    "event_suggest_unit": "hours",
    "event_poll_unit": "hours",
    "diskcheck_enabled": 0,
    "diskcheck_slots": "4@19:00",
    "diskcheck_hours": 12,
    "diskcheck_channel_id": None,
    "diskcheck_category_id": None,
    "diskcheck_announce_channel_id": None,
    "diskcheck_shards": "5,4,3,1",
    "diskcheck_energy": "20,15,15,10",
    "diskcheck_skip": "",
    "post_diskcheck": None,
    "diskcheck_hint_mode": "spread",
    "diskcheck_hint_times": "120,240,360,600",
    "diskcheck_hint_weights": "2,3,4,8",
    "raid_enabled": 0,
    "raid_signup_day": 4,
    "raid_signup_hour": 20,
    "raid_signup_hours": 8,
    "raid_hours": 48,
    "raid_min_players": 3,
    "raid_late_join": 1,
    "raid_channel_id": None,
    "raid_category_id": None,
    "raid_announce_channel_id": None,
    "raid_announce": 0,
    "raid_announce_hours": 24,
    "raid_ping_role_id": None,
    "raid_scanner_role_id": None,
    "raid_breaker_role_id": None,
    "raid_patcher_role_id": None,
    "raid_role_warning": 1,
    "raid_role_gap": 3,
    "raid_boss_name": "The Firewall",
    "raid_base_hp": 2000,
    "raid_player_hp": 200,
    "raid_late_chance": 50,
    "raid_late_hp": 200,
    "raid_damage": 100,
    "raid_wrong_cut": 25,
    "raid_min_damage": 25,
    "raid_scan_bonus": 0,
    "raid_picture": 1,
    "raid_slow_minutes": 30,
    "raid_fast_minutes": 5,
    "raid_queue": 4,
    "raid_breaker_wait": 120,
    "raid_scanner_wait": 15,
    "raid_cap_start": 100,
    "raid_drain_right": 10,
    "raid_drain_scanned": 20,
    "raid_drain_blind": 50,
    "raid_charge_pct": 10,
    "raid_charge_minutes": 15,
    "raid_charge_wait": 30,
    "raid_breakout_pct": 5,
    "raid_breakout_minutes": 15,
    "raid_alert_low": 20,
    "raid_alert_high": 30,
    "raid_alerts": 20,
    "raid_heal_low": 1,
    "raid_heal_high": 5,
    "raid_heal_cap": 25,
    "raid_block_wait": 30,
    "raid_extra_minutes": 60,
    "raid_payouts": 0,
    "raid_pay_min": 3,
    "raid_pay_base": 15,
    "raid_pay_pool": 10,
    "raid_pay_synergy": 5,
    "raid_synergy_pct": 30,
    "raid_pay_finisher": 10,
    "raid_loss_pct": 50,
    "post_raid": None,
    "post_raid_fight": None,
}
SETTINGS_EDITABLE = set(SETTINGS_DEFAULTS)

CHANNEL_FLAGS = ("excluded_from_xp", "excluded_from_report", "glitch_spawn", "raid_breakout")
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
        await db._tag_audit()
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

    async def _tag_audit(self) -> None:
        """Tag audit entries written before tags existed (once; new entries are tagged as they're written)."""
        rows = await self._all("SELECT id, action FROM audit_log WHERE tag = ''")
        if rows:
            await self.conn.executemany("UPDATE audit_log SET tag = ? WHERE id = ?",
                                        [(auditlog.tag_for(r["action"]), r["id"]) for r in rows])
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

    # ---- slash commands turned off (Settings > Commands) ---------------------------------
    async def disabled_commands(self, server_id: int) -> set[str]:
        rows = await self._all("SELECT name FROM disabled_commands WHERE server_id = ?", (server_id,))
        return {r["name"] for r in rows}

    async def set_command_enabled(self, server_id: int, name: str, enabled: bool) -> None:
        if enabled:
            await self._run("DELETE FROM disabled_commands WHERE server_id = ? AND name = ?", (server_id, name))
        else:
            await self._run("INSERT OR IGNORE INTO disabled_commands (server_id, name) VALUES (?, ?)",
                            (server_id, name))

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
        removed = await self._count(
            "DELETE FROM ranks WHERE server_id = ? AND rank_number = ?", (server_id, rank_number)
        )
        # The highest rank's bonus goes with it, so game posts don't promise a bonus nobody can reach.
        bonuses = (await self.get_settings(server_id))["rank_bonus_values"].split(",")
        if removed and 1 < rank_number <= len(bonuses):
            await self.set_setting(server_id, "rank_bonus_values", ",".join(bonuses[:rank_number - 1]))
        return removed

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
        if flag not in CHANNEL_FLAGS:
            raise ValueError(f"unknown channel flag {flag}")
        await self._run(
            f"INSERT INTO channel_settings (server_id, channel_id, {flag}) VALUES (?, ?, ?) "
            f"ON CONFLICT(server_id, channel_id) DO UPDATE SET {flag} = excluded.{flag}",
            (server_id, channel_id, int(value)),
        )

    async def channels_flagged(self, server_id: int, flag: str) -> set[int]:
        if flag not in CHANNEL_FLAGS:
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
            "INSERT INTO audit_log (server_id, actor_id, action, target, details, created_at, tag) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (server_id, actor_id, action, target, details, now(), auditlog.tag_for(action)),
        )

    async def prune_audit(self, when: Optional[datetime] = None) -> int:
        """Delete audit entries older than their tag keeps them (auditlog.TAGS), and AI usage older than a year.
        Returns how many audit entries went."""
        gone = 0
        for days, cutoff in auditlog.cutoffs(when).items():
            tags = auditlog.tags_with(days)
            marks = ", ".join("?" * len(tags))
            other = " OR tag NOT IN (" + ", ".join("?" * len(auditlog.TAGS)) + ")" if "other" in tags else ""
            params = [cutoff, *tags] + (list(auditlog.TAGS) if other else [])
            gone += await self._count(f"DELETE FROM audit_log WHERE created_at < ? AND (tag IN ({marks}){other})",
                                      params)
        year = ((when or datetime.now(timezone.utc)) - timedelta(days=auditlog.AI_USAGE_DAYS)).astimezone(ZONE)
        await self._count("DELETE FROM ai_usage WHERE day < ?", (year.date().isoformat(),))
        return gone

    # ---- deleting data (forget.py) ----------------------------------------------------
    async def member_busy(self, server_id: int, user_id: int) -> Optional[str]:
        """Why a member's data can't be deleted right now, or None."""
        values = {"s": server_id, "u": user_id, "now": now()}
        for sql, why in forget.BUSY:
            if await (await self.conn.execute(sql, values)).fetchone():
                return why
        return None

    async def delete_member(self, server_id: int, user_id: int) -> int:
        """Delete everything stored about one member in one server, in one transaction. Returns how many rows went.
        Check member_busy first."""
        values = {"s": server_id, "u": user_id}
        gone = 0
        try:
            # A quiz on their message takes its guesses with it.
            await self.conn.execute("DELETE FROM recognizer_guesses WHERE round_id IN "
                                    "(SELECT id FROM recognizer_rounds WHERE server_id = :s AND author_id = :u)", values)
            # Other members typing their raid charge's phrase hang off their charge.
            await self.conn.execute("DELETE FROM raid_typers WHERE charge_id IN (SELECT id FROM raid_charges WHERE "
                                    "user_id = :u AND raid_id IN (SELECT id FROM raids WHERE server_id = :s))", values)
            for table, columns in forget.MEMBER_ROWS:
                cur = await self.conn.execute(f"DELETE FROM {table} WHERE {forget.where_member(table, columns)}", values)
                gone += cur.rowcount
            for table, column in forget.MEMBER_REFS:
                scope = f"{forget.CHILDREN[table][0]} IN ({forget.CHILDREN[table][1]})" if table in forget.CHILDREN \
                    else "server_id = :s"
                await self.conn.execute(f"UPDATE {table} SET {column} = NULL WHERE {scope} AND {column} = :u", values)
            for reason in forget.LEDGER_REASONS:
                await self.conn.execute("UPDATE shard_ledger SET reason = ? WHERE server_id = ? AND reason = ?",
                                        (reason.format(uid=forget.DELETED), server_id, reason.format(uid=user_id)))
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise
        return gone

    async def delete_server(self, server_id: int) -> int:
        """Delete everything stored for a server, its settings included. Returns how many rows went."""
        values = {"s": server_id}
        gone = 0
        try:
            for table in forget.CHILDREN:               # listed children first, before the parents they point at
                gone += (await self.conn.execute(f"DELETE FROM {table} WHERE {forget.where_server(table)}", values)).rowcount
            for table in await self.server_tables():
                gone += (await self.conn.execute(f"DELETE FROM {table} WHERE server_id = :s", values)).rowcount
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise
        return gone

    async def server_tables(self) -> list[str]:
        """Every table with a server_id column, so a new one is covered without being listed."""
        out = []
        for row in await self._all("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
            columns = {c["name"] for c in await self._all(f"PRAGMA table_info({row['name']})")}
            if "server_id" in columns:
                out.append(row["name"])
        return out

    async def known_servers(self) -> set[int]:
        rows = await self._all("SELECT server_id FROM settings UNION SELECT server_id FROM members")
        return {r["server_id"] for r in rows}

    async def mark_departed(self, server_id: int, at: Optional[str] = None) -> None:
        """Remember when MCP left a server. A second call keeps the first time."""
        await self._run("INSERT OR IGNORE INTO departed_servers (server_id, left_at) VALUES (?, ?)",
                        (server_id, at or now()))

    async def clear_departed(self, server_id: int) -> None:
        await self._run("DELETE FROM departed_servers WHERE server_id = ?", (server_id,))

    async def departed_before(self, cutoff: str) -> list[int]:
        rows = await self._all("SELECT server_id FROM departed_servers WHERE left_at < ?", (cutoff,))
        return [r["server_id"] for r in rows]

    # ---- voice stays (from Frostgate) -------------------------------------------------
    async def open_voice(self, server_id: int, channel_id: int, user_id: int, at: str,
                         category_id: Optional[int] = None, channel_name: Optional[str] = None) -> int:
        return await self._run(
            "INSERT INTO voice_sessions (server_id, channel_id, user_id, started_at, last_seen, category_id, channel_name) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (server_id, channel_id, user_id, at, at, category_id, channel_name),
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

    # ---- report: watches, streams, rank changes ---------------------------------------
    async def list_watches(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM report_watches WHERE server_id = ? ORDER BY id", (server_id,))

    async def add_watch(self, server_id: int, target_id: int, kind: str) -> int:
        return await self._run(
            "INSERT INTO report_watches (server_id, target_id, kind) VALUES (?, ?, ?)", (server_id, target_id, kind)
        )

    async def change_watch(self, server_id: int, watch_id: int, target_id: int, kind: str) -> int:
        """Point a watch at another place or count. Raises sqlite3.IntegrityError if that watch already exists."""
        return await self._count(
            "UPDATE report_watches SET target_id = ?, kind = ? WHERE server_id = ? AND id = ?",
            (target_id, kind, server_id, watch_id),
        )

    async def remove_watch(self, server_id: int, watch_id: int) -> int:
        return await self._count("DELETE FROM report_watches WHERE server_id = ? AND id = ?", (server_id, watch_id))

    async def set_watch_kinds(self, server_id: int, old_target: Optional[int], target_id: int, kinds: list[str]) -> None:
        """Replace every watch on `old_target` (none for a new watch) with one row per kind on `target_id`."""
        if old_target is not None:
            await self.conn.execute("DELETE FROM report_watches WHERE server_id = ? AND target_id = ?",
                                    (server_id, old_target))
        await self.conn.executemany(
            "INSERT OR IGNORE INTO report_watches (server_id, target_id, kind) VALUES (?, ?, ?)",
            [(server_id, target_id, kind) for kind in kinds],
        )
        await self.conn.commit()

    async def remove_watches_on(self, server_id: int, target_id: int) -> int:
        return await self._count("DELETE FROM report_watches WHERE server_id = ? AND target_id = ?",
                                 (server_id, target_id))

    async def add_stream_start(self, server_id: int, user_id: int, channel_id: int, at: str) -> None:
        await self._run(
            "INSERT INTO stream_starts (server_id, user_id, channel_id, started_at) VALUES (?, ?, ?, ?)",
            (server_id, user_id, channel_id, at),
        )

    async def stream_starts_between(self, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM stream_starts WHERE server_id = ? AND started_at >= ? AND started_at < ?",
            (server_id, start, end),
        )

    async def prune_streams(self, before: str) -> int:
        return await self._count("DELETE FROM stream_starts WHERE started_at < ?", (before,))

    # ---- Cipher Shards -------------------------------------------------------------------
    async def change_shards(self, server_id: int, user_id: int, amount: int, reason: str) -> int:
        """Add (or, negative, spend) shards and log it. Refuses to go below zero: returns the new balance,
        or -1 when the member can't afford it (nothing changes then)."""
        await self.conn.execute(
            "INSERT INTO members (server_id, user_id, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(server_id, user_id) DO NOTHING",
            (server_id, user_id, now()),
        )
        cur = await self.conn.execute(
            "UPDATE members SET cipher_shards = cipher_shards + ? "
            "WHERE server_id = ? AND user_id = ? AND cipher_shards + ? >= 0",
            (amount, server_id, user_id, amount),
        )
        if cur.rowcount == 0:
            await self.conn.commit()
            return -1
        await self.conn.execute(
            "INSERT INTO shard_ledger (server_id, user_id, amount, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (server_id, user_id, amount, reason, now()),
        )
        await self.conn.commit()
        row = await self.get_member(server_id, user_id)
        return row["cipher_shards"]

    async def shard_history(self, server_id: int, user_id: Optional[int] = None, limit: int = 50) -> list[aiosqlite.Row]:
        if user_id is None:
            return await self._all(
                "SELECT * FROM shard_ledger WHERE server_id = ? ORDER BY id DESC LIMIT ?", (server_id, limit)
            )
        return await self._all(
            "SELECT * FROM shard_ledger WHERE server_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
            (server_id, user_id, limit),
        )

    # ---- Decrypt the Grid ----------------------------------------------------------------
    async def seed_words(self, server_id: int, words: Iterable[tuple[str, Optional[str]]]) -> int:
        """Add (word, clue) pairs; words already listed are left alone."""
        added = 0
        for w, clue in words:
            cur = await self.conn.execute(
                "INSERT INTO word_list (server_id, word, clue) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                (server_id, w, clue),
            )
            added += cur.rowcount
        await self.conn.commit()
        return added

    async def list_words(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM word_list WHERE server_id = ? ORDER BY word", (server_id,))

    async def remove_word(self, server_id: int, word: str) -> int:
        return await self._count("DELETE FROM word_list WHERE server_id = ? AND word = ?", (server_id, word))

    async def in_word_list(self, server_id: int, word: str) -> bool:
        return await self._one("SELECT 1 FROM word_list WHERE server_id = ? AND word = ?", (server_id, word)) is not None

    async def word_check(self, word: str) -> Optional[bool]:
        """Gemini's saved answer on whether this is a real word, None when it was never asked."""
        row = await self._one("SELECT is_word FROM word_checks WHERE word = ?", (word,))
        return None if row is None else bool(row["is_word"])

    async def save_word_check(self, word: str, is_word: bool) -> None:
        await self._run("INSERT OR REPLACE INTO word_checks (word, is_word, checked_at) VALUES (?, ?, ?)",
                        (word, int(is_word), now()))

    async def mark_word_used(self, server_id: int, word: str, day: str) -> None:
        await self._run("UPDATE word_list SET last_used = ? WHERE server_id = ? AND word = ?", (day, server_id, word))

    async def create_round(self, server_id: int, day: str, word: str, source: Optional[str] = None,
                           slot: str = "12:00", ends_at: Optional[str] = None, hint_minutes: Optional[str] = None,
                           reward_pct: int = 100, started_at: Optional[str] = None) -> Optional[int]:
        """Start a round (`started_at` defaults to now). Returns its id, or None when this day already has a round at this slot (its start time,
        "HH:MM" Pacific). `source` is "gemini" or "list"; `ends_at` is when the next round is due, `hint_minutes` the
        hint times after the start, `reward_pct` the share of a win's reward it pays."""
        cur = await self.conn.execute(
            "INSERT INTO word_rounds (server_id, day, slot, word, started_at, word_source, ends_at, hint_minutes, "
            "reward_pct) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (server_id, day, slot, word, started_at or now(), source, ends_at, hint_minutes, reward_pct),
        )
        await self.conn.commit()
        return cur.lastrowid if cur.rowcount else None

    async def words_since(self, server_id: int, day: str) -> list[str]:
        """Every round's word from `day` on, newest first (for the 90-day repeat check on Gemini's picks)."""
        rows = await self._all("SELECT word FROM word_rounds WHERE server_id = ? AND day >= ? ORDER BY day DESC",
                               (server_id, day))
        return [r["word"] for r in rows]

    async def get_round(self, round_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM word_rounds WHERE id = ?", (round_id,))

    async def round_for_day(self, server_id: int, day: str) -> Optional[aiosqlite.Row]:
        """The day's latest round (the only one when there's one round a day)."""
        return await self._one("SELECT * FROM word_rounds WHERE server_id = ? AND day = ? ORDER BY id DESC LIMIT 1",
                               (server_id, day))

    async def round_at(self, server_id: int, day: str, slot: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM word_rounds WHERE server_id = ? AND day = ? AND slot = ?",
                               (server_id, day, slot))

    async def latest_round(self, server_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM word_rounds WHERE server_id = ? ORDER BY id DESC LIMIT 1", (server_id,))

    async def rounds_on_day(self, server_id: int, day: str) -> int:
        row = await self._one("SELECT COUNT(*) AS n FROM word_rounds WHERE server_id = ? AND day = ?", (server_id, day))
        return row["n"]

    async def open_rounds(self) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM word_rounds WHERE closed = 0 ORDER BY id")

    async def rounds_with_posts(self, server_id: int) -> list[aiosqlite.Row]:
        """Rounds whose round post or winner post is still up (called before the next round is made)."""
        return await self._all(
            "SELECT * FROM word_rounds WHERE server_id = ? "
            "AND (message_id IS NOT NULL OR winner_message_id IS NOT NULL) ORDER BY id", (server_id,)
        )

    async def recent_rounds(self, server_id: int, limit: int = 30) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM word_rounds WHERE server_id = ? ORDER BY day DESC, id DESC LIMIT ?", (server_id, limit)
        )

    async def update_round(self, round_id: int, **fields: Any) -> None:
        allowed = {"channel_id", "message_id", "hints_revealed", "clue", "closed", "shards_awarded", "hint_message_ids",
                   "temp_channel",
                   "winner_message_id", "winner_channel_id"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown round fields {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self._run(f"UPDATE word_rounds SET {sets} WHERE id = ?", (*fields.values(), round_id))

    async def wins_between(self, server_id: int, user_id: int, first_day: str, last_day: str) -> int:
        """Rounds this member won with day in [first_day, last_day]."""
        row = await self._one(
            "SELECT COUNT(*) AS n FROM word_rounds WHERE server_id = ? AND winner_id = ? AND day >= ? AND day <= ?",
            (server_id, user_id, first_day, last_day),
        )
        return row["n"]

    async def _log_guess(self, game: str, rounds: str, round_id: int, user_id: int, guess: str, correct: bool) -> None:
        """Keep one guess's text. Doesn't commit: it goes in with the count it belongs to."""
        await self.conn.execute(
            "INSERT INTO guess_log (server_id, game, round_id, user_id, guess, correct, created_at) "
            f"SELECT server_id, ?, id, ?, ?, ?, ? FROM {rounds} WHERE id = ?",
            (game, user_id, guess, int(correct), now(), round_id))

    async def count_guess(self, round_id: int, user_id: Optional[int] = None, guess: Optional[str] = None,
                          correct: bool = False) -> int:
        """Count one guess on the round, and on the member's own tally if given, keeping its text if given. Returns
        the member's count."""
        await self.conn.execute("UPDATE word_rounds SET guesses = guesses + 1 WHERE id = ?", (round_id,))
        if user_id is None:
            await self.conn.commit()
            return 0
        await self.conn.execute(
            "INSERT INTO word_guesses (round_id, user_id, guesses) VALUES (?, ?, 1) "
            "ON CONFLICT (round_id, user_id) DO UPDATE SET guesses = guesses + 1",
            (round_id, user_id),
        )
        if guess is not None:
            await self._log_guess("decrypt", "word_rounds", round_id, user_id, guess, correct)
        await self.conn.commit()
        return await self.member_guesses(round_id, user_id)

    async def member_guesses(self, round_id: int, user_id: int) -> int:
        row = await self._one("SELECT guesses FROM word_guesses WHERE round_id = ? AND user_id = ?", (round_id, user_id))
        return row["guesses"] if row else 0

    async def claim_win(self, round_id: int, user_id: int, shards: int, guesses: Optional[int] = None) -> bool:
        """Record the winner, only if nobody won first. True if this call won. `guesses` is how many guesses the
        winner made in the round, the winning one included. The round stays open for later solvers."""
        cur = await self.conn.execute(
            "UPDATE word_rounds SET winner_id = ?, solved_at = ?, shards_awarded = ?, winner_guesses = ? "
            "WHERE id = ? AND winner_id IS NULL AND closed = 0",
            (user_id, now(), shards, guesses, round_id),
        )
        await self.conn.commit()
        return cur.rowcount == 1

    async def claim_late_solve(self, round_id: int, user_id: int, shards: int, guesses: Optional[int] = None) -> bool:
        """Record a solve after the winner's, once per member, only while the round is open and someone else won.
        True if this call recorded it."""
        cur = await self.conn.execute(
            "INSERT INTO word_solves (round_id, user_id, shards, guesses, solved_at) "
            "SELECT ?, ?, ?, ?, ? FROM word_rounds WHERE id = ? AND closed = 0 AND winner_id IS NOT NULL "
            "AND winner_id != ? ON CONFLICT DO NOTHING",
            (round_id, user_id, shards, guesses, now(), round_id, user_id),
        )
        await self.conn.commit()
        return cur.rowcount == 1

    async def has_solved(self, round_id: int, user_id: int) -> bool:
        """True if this member already decrypted this round, as its winner or after."""
        row = await self._one(
            "SELECT 1 AS x FROM word_rounds WHERE id = ? AND winner_id = ? UNION ALL "
            "SELECT 1 FROM word_solves WHERE round_id = ? AND user_id = ? LIMIT 1", (round_id, user_id, round_id, user_id))
        return row is not None

    async def round_solvers(self, round_id: int) -> list[dict]:
        """Everyone who decrypted the round: the winner first, then later solvers in order. Each is a dict with
        user_id, guesses (None for rounds from before guesses were counted), solved_at and first."""
        rnd = await self.get_round(round_id)
        out = []
        if rnd is not None and rnd["winner_id"]:
            out.append({"user_id": rnd["winner_id"], "guesses": rnd["winner_guesses"], "solved_at": rnd["solved_at"],
                        "first": True})
        for row in await self._all("SELECT user_id, guesses, solved_at FROM word_solves WHERE round_id = ? "
                                   "ORDER BY solved_at, rowid", (round_id,)):
            out.append({"user_id": row["user_id"], "guesses": row["guesses"], "solved_at": row["solved_at"],
                        "first": False})
        return out

    async def round_guessers(self, round_id: int) -> int:
        """How many members guessed in the round at all."""
        row = await self._one("SELECT COUNT(*) AS n FROM word_guesses WHERE round_id = ?", (round_id,))
        return int(row["n"])

    async def round_hint_buys(self, round_id: int) -> list[aiosqlite.Row]:
        """Every hint bought for the round: user_id, hint and created_at."""
        return await self._all("SELECT user_id, hint, created_at FROM hint_buys WHERE round_id = ? ORDER BY id",
                               (round_id,))

    async def late_solves(self, round_id: int) -> int:
        """How many members decrypted the round after its winner."""
        row = await self._one("SELECT COUNT(*) AS n FROM word_solves WHERE round_id = ?", (round_id,))
        return int(row["n"])

    async def add_game_win(self, server_id: int, user_id: int, xp: int, day: str, channel_id: int) -> None:
        await self.conn.execute(
            "UPDATE members SET game_wins = game_wins + 1 WHERE server_id = ? AND user_id = ?", (server_id, user_id)
        )
        await self.conn.commit()
        await self.add_activity(server_id, user_id, channel_id, day, xp=xp, energy=xp)

    # ---- renames -------------------------------------------------------------------------
    async def active_rename(self, server_id: int, target_id: int) -> Optional[aiosqlite.Row]:
        return await self._one(
            "SELECT * FROM renames WHERE server_id = ? AND target_id = ? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
            (server_id, target_id),
        )

    async def last_rename_by(self, server_id: int, renamer_id: int) -> Optional[aiosqlite.Row]:
        return await self._one(
            "SELECT * FROM renames WHERE server_id = ? AND renamer_id = ? ORDER BY id DESC LIMIT 1",
            (server_id, renamer_id),
        )

    async def start_rename(self, server_id: int, renamer_id: int, target_id: int, original_nick: Optional[str],
                           new_name: str, cost: int, expires_at: str) -> int:
        return await self._run(
            "INSERT INTO renames (server_id, renamer_id, target_id, original_nick, new_name, cost, started_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (server_id, renamer_id, target_id, original_nick, new_name, cost, now(), expires_at),
        )

    async def end_rename(self, rename_id: int, reason: str) -> None:
        await self._run(
            "UPDATE renames SET ended_at = ?, end_reason = ? WHERE id = ? AND ended_at IS NULL", (now(), reason, rename_id)
        )

    async def expired_renames(self, at: str) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM renames WHERE ended_at IS NULL AND expires_at <= ?", (at,))

    async def list_renames(self, server_id: int, active_only: bool = False, limit: int = 50) -> list[aiosqlite.Row]:
        where = " AND ended_at IS NULL" if active_only else ""
        return await self._all(
            f"SELECT * FROM renames WHERE server_id = ?{where} ORDER BY id DESC LIMIT ?", (server_id, limit)
        )

    async def get_rename(self, rename_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM renames WHERE id = ?", (rename_id,))

    # ---- name change requests (done by an admin) -------------------------------------------
    async def add_name_request(self, server_id: int, kind: str, requester_id: Optional[int], target_id: int,
                               new_nick: Optional[str], original_nick: Optional[str], cost: int = 0, days: int = 0,
                               rename_id: Optional[int] = None, why: str = "") -> int:
        return await self._run(
            "INSERT INTO name_requests (server_id, kind, requester_id, target_id, new_nick, original_nick, cost, days, "
            "rename_id, why, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (server_id, kind, requester_id, target_id, new_nick, original_nick, cost, days, rename_id, why, now()),
        )

    async def get_name_request(self, request_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM name_requests WHERE id = ?", (request_id,))

    async def set_name_request_message(self, request_id: int, channel_id: int, message_id: int) -> None:
        await self._run("UPDATE name_requests SET channel_id = ?, message_id = ? WHERE id = ?",
                        (channel_id, message_id, request_id))

    async def open_name_request(self, server_id: int, *, requester_id: Optional[int] = None,
                                target_id: Optional[int] = None, kind: Optional[str] = None) -> Optional[aiosqlite.Row]:
        where, params = ["server_id = ?", "status = 'open'"], [server_id]
        for column, value in (("requester_id", requester_id), ("target_id", target_id), ("kind", kind)):
            if value is not None:
                where.append(f"{column} = ?")
                params.append(value)
        return await self._one(f"SELECT * FROM name_requests WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT 1",
                               params)

    async def resolve_name_request(self, request_id: int, status: str, by: int) -> bool:
        """Close an open request. False if someone else already closed it."""
        return await self._count(
            "UPDATE name_requests SET status = ?, resolved_at = ?, resolved_by = ? WHERE id = ? AND status = 'open'",
            (status, now(), by, request_id),
        ) > 0

    async def reopen_name_request(self, request_id: int) -> None:
        await self._run("UPDATE name_requests SET status = 'open', resolved_at = NULL, resolved_by = NULL WHERE id = ?",
                        (request_id,))

    # ---- custom rewards (Rewards > Custom) ------------------------------------------------------
    async def custom_rewards(self, server_id: int, enabled_only: bool = False) -> list[aiosqlite.Row]:
        where = " AND enabled = 1" if enabled_only else ""
        return await self._all(f"SELECT * FROM custom_rewards WHERE server_id = ?{where} ORDER BY id", (server_id,))

    async def get_custom_reward(self, reward_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM custom_rewards WHERE id = ?", (reward_id,))

    async def add_custom_reward(self, server_id: int, label: str, description: str, cost: int, enabled: bool,
                                ranks: str = "") -> int:
        return await self._run(
            "INSERT INTO custom_rewards (server_id, label, description, cost, enabled, ranks, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", (server_id, label, description, cost, int(enabled), ranks, now()))

    async def update_custom_reward(self, reward_id: int, label: str, description: str, cost: int,
                                   enabled: bool, ranks: Optional[str] = None) -> None:
        await self._run("UPDATE custom_rewards SET label = ?, description = ?, cost = ?, enabled = ? WHERE id = ?",
                        (label, description, cost, int(enabled), reward_id))
        if ranks is not None:
            await self._run("UPDATE custom_rewards SET ranks = ? WHERE id = ?", (ranks, reward_id))

    async def set_custom_reward_fields(self, reward_id: int, fields: list[dict]) -> None:
        await self._run("UPDATE custom_rewards SET fields = ? WHERE id = ?", (json.dumps(fields), reward_id))

    async def delete_custom_reward(self, reward_id: int) -> None:
        await self._run("DELETE FROM custom_rewards WHERE id = ?", (reward_id,))

    async def add_reward_request(self, server_id: int, reward_id: int, label: str, cost: int, buyer_id: int,
                                 note: str = "", answers: Optional[list[dict]] = None) -> int:
        return await self._run(
            "INSERT INTO reward_requests (server_id, reward_id, label, cost, buyer_id, note, answers, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (server_id, reward_id, label, cost, buyer_id, note, json.dumps(answers or []), now()))

    async def add_mute_request(self, server_id: int, kind: str, label: str, buyer_id: int, target_id: int, why: str,
                               cost: int = 0, minutes: int = 0, mute_id: Optional[int] = None) -> int:
        """A mute (kind "mute") or the end of one (kind "unmute") an admin has to do by hand."""
        return await self._run(
            "INSERT INTO reward_requests (server_id, kind, label, cost, buyer_id, target_id, minutes, mute_id, why, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (server_id, kind, label, cost, buyer_id, target_id, minutes, mute_id, why, now()))

    async def open_mute_request(self, server_id: int, kind: str, buyer_id: Optional[int] = None,
                                target_id: Optional[int] = None) -> Optional[aiosqlite.Row]:
        where, args = "server_id = ? AND kind = ? AND status = 'open'", [server_id, kind]
        for column, value in (("buyer_id", buyer_id), ("target_id", target_id)):
            if value is not None:
                where += f" AND {column} = ?"
                args.append(value)
        return await self._one(f"SELECT * FROM reward_requests WHERE {where} ORDER BY id DESC LIMIT 1", tuple(args))

    async def get_reward_request(self, request_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM reward_requests WHERE id = ?", (request_id,))

    async def set_reward_request_message(self, request_id: int, channel_id: int, message_id: int) -> None:
        await self._run("UPDATE reward_requests SET channel_id = ?, message_id = ? WHERE id = ?",
                        (channel_id, message_id, request_id))

    async def open_reward_request(self, server_id: int, buyer_id: int, reward_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM reward_requests WHERE server_id = ? AND buyer_id = ? AND reward_id = ? "
                               "AND status = 'open' ORDER BY id DESC LIMIT 1", (server_id, buyer_id, reward_id))

    async def resolve_reward_request(self, request_id: int, status: str, by: int) -> bool:
        """Close an open request. False if someone else already closed it."""
        return await self._count(
            "UPDATE reward_requests SET status = ?, resolved_at = ?, resolved_by = ? WHERE id = ? AND status = 'open'",
            (status, now(), by, request_id)) > 0

    async def reopen_reward_request(self, request_id: int) -> None:
        await self._run("UPDATE reward_requests SET status = 'open', resolved_at = NULL, resolved_by = NULL "
                        "WHERE id = ?", (request_id,))

    async def recent_reward_requests(self, server_id: int, limit: int = 20) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM reward_requests WHERE server_id = ? ORDER BY id DESC LIMIT ?",
                               (server_id, limit))

    async def open_requests(self, server_id: int) -> list[dict]:
        """Every reward and name change still waiting for an admin, newest first, for the web page's bell."""
        rewards = await self._all("SELECT * FROM reward_requests WHERE server_id = ? AND status = 'open'",
                                  (server_id,))
        names = await self._all("SELECT * FROM name_requests WHERE server_id = ? AND status = 'open'", (server_id,))
        out = [dict(r, source="reward") for r in rewards] + [dict(r, source="name") for r in names]
        out.sort(key=lambda r: r["created_at"], reverse=True)
        return out

    # ---- mutes (Rewards shop) -------------------------------------------------------------
    async def start_mute(self, server_id: int, buyer_id: int, target_id: int, cost: int, minutes: int,
                         started_at: str, ends_at: str) -> int:
        return await self._run(
            "INSERT INTO mutes (server_id, buyer_id, target_id, cost, minutes, started_at, ends_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (server_id, buyer_id, target_id, cost, minutes, started_at, ends_at),
        )

    async def last_mute_by(self, server_id: int, buyer_id: int) -> Optional[aiosqlite.Row]:
        return await self._one(
            "SELECT * FROM mutes WHERE server_id = ? AND buyer_id = ? ORDER BY id DESC LIMIT 1", (server_id, buyer_id)
        )

    async def last_mute_on(self, server_id: int, target_id: int) -> Optional[aiosqlite.Row]:
        return await self._one(
            "SELECT * FROM mutes WHERE server_id = ? AND target_id = ? ORDER BY id DESC LIMIT 1", (server_id, target_id)
        )

    async def mutes_to_lift(self, at: str) -> list[aiosqlite.Row]:
        """Mutes whose time is up that MCP hasn't lifted yet (every server)."""
        return await self._all("SELECT * FROM mutes WHERE lifted_at IS NULL AND ends_at <= ? ORDER BY id", (at,))

    async def active_mute(self, server_id: int, target_id: int) -> Optional[aiosqlite.Row]:
        """The member's newest mute that MCP hasn't lifted yet, ended or not."""
        return await self._one(
            "SELECT * FROM mutes WHERE server_id = ? AND target_id = ? AND lifted_at IS NULL ORDER BY id DESC LIMIT 1",
            (server_id, target_id),
        )

    async def lift_mute(self, mute_id: int) -> None:
        await self._run("UPDATE mutes SET lifted_at = ? WHERE id = ? AND lifted_at IS NULL", (now(), mute_id))

    async def recent_mutes(self, server_id: int, limit: int = 20) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM mutes WHERE server_id = ? ORDER BY id DESC LIMIT ?", (server_id, limit))

    # ---- shields and gifts (Rewards shop) -------------------------------------------------
    async def active_shield(self, server_id: int, user_id: int, at: str) -> Optional[aiosqlite.Row]:
        return await self._one(
            "SELECT * FROM shields WHERE server_id = ? AND user_id = ? AND ends_at > ? ORDER BY ends_at DESC LIMIT 1",
            (server_id, user_id, at),
        )

    async def start_shield(self, server_id: int, user_id: int, cost: int, started_at: str, ends_at: str) -> int:
        return await self._run(
            "INSERT INTO shields (server_id, user_id, cost, started_at, ends_at) VALUES (?, ?, ?, ?, ?)",
            (server_id, user_id, cost, started_at, ends_at),
        )

    async def active_shields(self, server_id: int, at: str) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM shields WHERE server_id = ? AND ends_at > ? ORDER BY ends_at",
                               (server_id, at))

    async def gifted_since(self, server_id: int, user_id: int, since: str) -> int:
        row = await self._one(
            "SELECT COALESCE(-SUM(amount), 0) AS n FROM shard_ledger WHERE server_id = ? AND user_id = ? "
            "AND reason LIKE 'gift to %' AND created_at >= ?", (server_id, user_id, since),
        )
        return int(row["n"])

    async def gift(self, server_id: int, giver_id: int, receiver_id: int, amount: int) -> int:
        """Move shards from one member to another. Returns the giver's new balance, or -1 if they can't afford it."""
        left = await self.change_shards(server_id, giver_id, -amount, f"gift to {receiver_id}")
        if left >= 0:
            await self.change_shards(server_id, receiver_id, amount, f"gift from {giver_id}")
        return left

    async def recent_gifts(self, server_id: int, limit: int = 20) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM shard_ledger WHERE server_id = ? AND reason LIKE 'gift to %' ORDER BY id DESC LIMIT ?",
            (server_id, limit),
        )

    # ---- Decrypt hints bought early (Rewards shop) -----------------------------------------
    async def hints_bought(self, round_id: int, user_id: int) -> int:
        """The highest hint this member has bought for this round (0 for none)."""
        row = await self._one("SELECT COALESCE(MAX(hint), 0) AS n FROM hint_buys WHERE round_id = ? AND user_id = ?",
                              (round_id, user_id))
        return int(row["n"])

    async def buy_hint(self, server_id: int, round_id: int, user_id: int, hint: int, cost: int) -> bool:
        """Record a bought hint. False if this member already bought it."""
        return await self._count(
            "INSERT INTO hint_buys (server_id, round_id, user_id, hint, cost, created_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT DO NOTHING", (server_id, round_id, user_id, hint, cost, now()),
        ) == 1

    async def recent_hint_buys(self, server_id: int, limit: int = 20) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT h.*, r.day FROM hint_buys h JOIN word_rounds r ON r.id = h.round_id WHERE h.server_id = ? "
            "ORDER BY h.id DESC LIMIT ?", (server_id, limit),
        )

    async def filter_terms(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM name_filter_terms WHERE server_id = ? ORDER BY list, term", (server_id,))

    async def add_filter_term(self, server_id: int, term: str, list_name: str) -> int:
        return await self._count(
            "INSERT INTO name_filter_terms (server_id, term, list) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            (server_id, term, list_name),
        )

    async def remove_filter_term(self, server_id: int, term: str, list_name: str) -> int:
        return await self._count(
            "DELETE FROM name_filter_terms WHERE server_id = ? AND term = ? AND list = ?", (server_id, term, list_name)
        )

    async def add_rename_block(self, server_id: int, user_id: int, attempted: str) -> int:
        """Log a blocked rename; returns how many this member has had in the last 24 hours."""
        await self._run(
            "INSERT INTO rename_blocks (server_id, user_id, attempted, created_at) VALUES (?, ?, ?, ?)",
            (server_id, user_id, attempted, now()),
        )
        return await self.rename_blocks_since(server_id, user_id, _hours_ago(24))

    async def rename_blocks_since(self, server_id: int, user_id: int, since: str) -> int:
        row = await self._one(
            "SELECT COUNT(*) AS n FROM rename_blocks WHERE server_id = ? AND user_id = ? AND created_at >= ?",
            (server_id, user_id, since),
        )
        return int(row["n"])

    async def recent_rename_blocks(self, server_id: int, limit: int = 50) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM rename_blocks WHERE server_id = ? ORDER BY id DESC LIMIT ?", (server_id, limit)
        )

    # ---- audit log (read) ---------------------------------------------------------------
    async def audit_page(self, server_id: int, limit: int = 50, offset: int = 0, tag: str = "", query: str = "",
                         actor_ids: Iterable[int] = ()) -> list[aiosqlite.Row]:
        """Newest first. `tag` keeps one tag; `query` matches the action, target or details (any case), or an
        entry by one of `actor_ids` (members whose name matched)."""
        where, params = "server_id = ?", [server_id]
        if tag:
            where += " AND tag = ?"
            params.append(tag)
        query = query.strip()
        if query:
            like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            ors = ["action LIKE ? ESCAPE '\\'", "target LIKE ? ESCAPE '\\'", "details LIKE ? ESCAPE '\\'"]
            params += [like, like, like]
            ids = list(actor_ids)
            if ids:
                ors.append("actor_id IN (" + ", ".join("?" * len(ids)) + ")")
                params += ids
            where += " AND (" + " OR ".join(ors) + ")"
        return await self._all(f"SELECT * FROM audit_log WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                               [*params, limit, offset])

    async def audit_counts(self, server_id: int) -> dict[str, int]:
        return {r["tag"]: r["n"] for r in await self._all(
            "SELECT tag, COUNT(*) AS n FROM audit_log WHERE server_id = ? GROUP BY tag", (server_id,))}

    async def rank_counts(self, server_id: int) -> dict[int, int]:
        rows = await self._all(
            "SELECT current_rank, COUNT(*) AS n FROM members WHERE server_id = ? GROUP BY current_rank", (server_id,)
        )
        return {r["current_rank"]: r["n"] for r in rows}

    # ---- server stats (Stats tab) ----------------------------------------------------------------
    STAT_COLUMNS = ("messages", "images", "gifs", "videos", "files", "emoji", "reactions", "voice_minutes",
                    "stream_minutes")
    STAT_GROUPS = ("day", "hour", "user_id", "channel_id", "day, hour", "user_id, day", "channel_id, day")

    async def add_stats(self, server_id: int, day: str, hour: int, user_id: int, channel_id: int,
                        emojis: Optional[dict[str, int]] = None, emoji_kind: str = "message", **counts: int) -> None:
        """Add to one hour's stats for a member in a channel, and count each emoji (kind message or reaction)."""
        cols = [c for c in counts if counts[c]]
        bad = set(cols) - set(self.STAT_COLUMNS)
        if bad:
            raise ValueError(f"unknown stats columns {bad}")
        if cols:
            names = ", ".join(cols)
            await self.conn.execute(
                f"INSERT INTO stats_hourly (server_id, day, hour, user_id, channel_id, {names}) "
                f"VALUES (?, ?, ?, ?, ?, {', '.join('?' for _ in cols)}) "
                f"ON CONFLICT(server_id, day, hour, user_id, channel_id) DO UPDATE SET "
                + ", ".join(f"{c} = {c} + excluded.{c}" for c in cols),
                (server_id, day, hour, user_id, channel_id, *(counts[c] for c in cols)),
            )
        for key, n in (emojis or {}).items():
            await self.conn.execute(
                "INSERT INTO stats_emoji (server_id, day, user_id, channel_id, emoji, kind, count) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(server_id, day, user_id, channel_id, emoji, kind) "
                "DO UPDATE SET count = count + excluded.count",
                (server_id, day, user_id, channel_id, key, emoji_kind, n),
            )
        await self.conn.commit()

    async def stats_by(self, server_id: int, first_day: str, last_day: str, group: Optional[str] = None,
                       user_id: Optional[int] = None) -> list[aiosqlite.Row]:
        """Summed stats between two days (inclusive), grouped by one of STAT_GROUPS (or one total row).
        Each row also has `people` (distinct members) and `channels` (distinct channels)."""
        if group is not None and group not in self.STAT_GROUPS:
            raise ValueError(f"unknown stats group {group}")
        sums = ", ".join(f"COALESCE(SUM({c}),0) AS {c}" for c in self.STAT_COLUMNS)
        where = "server_id = ? AND day >= ? AND day <= ?"
        params: list[Any] = [server_id, first_day, last_day]
        if user_id is not None:
            where += " AND user_id = ?"
            params.append(user_id)
        lead = f"{group}, " if group else ""
        tail = f" GROUP BY {group}" if group else ""
        return await self._all(
            f"SELECT {lead}{sums}, COUNT(DISTINCT user_id) AS people, "
            f"COUNT(DISTINCT CASE WHEN messages > 0 THEN channel_id END) AS channels "
            f"FROM stats_hourly WHERE {where}{tail}", params)

    async def stats_since(self, server_id: int, day: str, hour: int) -> dict[str, int]:
        """Messages, voice minutes and distinct members from a Pacific day and hour up to now (the Telemetry
        report's window, which starts at 9 AM)."""
        row = await self._one(
            "SELECT COALESCE(SUM(messages),0) AS messages, COALESCE(SUM(voice_minutes),0) AS voice_minutes, "
            "COUNT(DISTINCT CASE WHEN messages > 0 OR voice_minutes > 0 THEN user_id END) AS people "
            "FROM stats_hourly WHERE server_id = ? AND (day > ? OR (day = ? AND hour >= ?))",
            (server_id, day, day, hour))
        return dict(row)

    async def stats_member_channels(self, server_id: int, first_day: str, last_day: str,
                                    user_id: int) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT channel_id, SUM(messages) AS messages, SUM(voice_minutes) AS voice_minutes FROM stats_hourly "
            "WHERE server_id = ? AND day >= ? AND day <= ? AND user_id = ? GROUP BY channel_id",
            (server_id, first_day, last_day, user_id))

    # ---- AI usage (Gemini token counts) ---------------------------------------------------
    AI_GROUPS = ("day", "hour", "feature", "model", "day, feature", "day, hour")

    async def add_ai_usage(self, feature: str, model: str = "", ok: bool = True, prompt_tokens: int = 0,
                           output_tokens: int = 0, thoughts_tokens: int = 0, total_tokens: int = 0,
                           when: Optional[datetime] = None) -> None:
        when = when or datetime.now(timezone.utc)
        local = when.astimezone(ZONE)
        await self._run(
            "INSERT INTO ai_usage (created_at, day, hour, feature, model, ok, prompt_tokens, output_tokens, "
            "thoughts_tokens, total_tokens) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (when.astimezone(timezone.utc).isoformat(timespec="seconds"), local.date().isoformat(), local.hour,
             feature, model, 1 if ok else 0, prompt_tokens, output_tokens, thoughts_tokens, total_tokens))

    async def ai_usage_by(self, first_day: str, last_day: str, group: Optional[str] = None) -> list[aiosqlite.Row]:
        """Gemini calls and tokens between two Pacific days (inclusive), grouped by one of AI_GROUPS (or one
        total row). Each row has calls, failed and the four token sums."""
        if group is not None and group not in self.AI_GROUPS:
            raise ValueError(f"unknown AI usage group {group}")
        lead = f"{group}, " if group else ""
        tail = f" GROUP BY {group} ORDER BY {group}" if group else ""
        return await self._all(
            f"SELECT {lead}COUNT(*) AS calls, COALESCE(SUM(ok = 0),0) AS failed, "
            "COALESCE(SUM(prompt_tokens),0) AS prompt_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens, "
            "COALESCE(SUM(thoughts_tokens),0) AS thoughts_tokens, COALESCE(SUM(total_tokens),0) AS total_tokens "
            f"FROM ai_usage WHERE day >= ? AND day <= ?{tail}", (first_day, last_day))

    async def ai_usage_first_day(self) -> Optional[str]:
        row = await self._one("SELECT MIN(day) AS day FROM ai_usage")
        return row["day"] if row else None

    async def stats_first_day(self, server_id: int) -> Optional[str]:
        row = await self._one("SELECT MIN(day) AS day FROM stats_hourly WHERE server_id = ?", (server_id,))
        return row["day"] if row else None

    async def emoji_by(self, server_id: int, first_day: str, last_day: str, group: str) -> list[aiosqlite.Row]:
        """Emoji counts between two days, grouped by `emoji`, `user_id, emoji` or `day`, split into
        in_messages and reactions."""
        if group not in ("emoji", "user_id, emoji", "day"):
            raise ValueError(f"unknown emoji group {group}")
        return await self._all(
            f"SELECT {group}, COALESCE(SUM(CASE WHEN kind = 'message' THEN count END),0) AS in_messages, "
            f"COALESCE(SUM(CASE WHEN kind = 'reaction' THEN count END),0) AS reactions "
            f"FROM stats_emoji WHERE server_id = ? AND day >= ? AND day <= ? GROUP BY {group}",
            (server_id, first_day, last_day))

    async def voice_stays_between(self, server_id: int, start_iso: str, end_iso: str) -> list[aiosqlite.Row]:
        """Voice stays that started between two UTC times; open stays end at their last heartbeat."""
        return await self._all(
            "SELECT user_id, channel_id, category_id, channel_name, started_at, COALESCE(ended_at, last_seen) AS ended_at "
            "FROM voice_sessions WHERE server_id = ? AND started_at >= ? AND started_at < ?",
            (server_id, start_iso, end_iso))

    async def energy_by_member(self, server_id: int, first_day: str, last_day: str) -> dict[int, int]:
        rows = await self._all(
            "SELECT user_id, COALESCE(SUM(energy),0) AS energy FROM daily_activity "
            "WHERE server_id = ? AND day >= ? AND day <= ? GROUP BY user_id", (server_id, first_day, last_day))
        return {r["user_id"]: r["energy"] for r in rows}

    async def game_rows(self, server_id: int, first_day: str, last_day: str) -> dict[str, list[aiosqlite.Row]]:
        """Raw rows for Stats > Games (gamestats.plays_from), per game, for rounds on Pacific days first_day to
        last_day. Weekly Data Heists count when their week's Monday is in the range. Reads only what the games
        already keep."""
        span = (server_id, first_day, last_day)
        decrypt = await self._all(
            "WITH p AS (SELECT round_id, user_id FROM word_guesses "
            "  UNION SELECT id, winner_id FROM word_rounds WHERE winner_id IS NOT NULL "
            "  UNION SELECT round_id, user_id FROM word_solves) "
            "SELECT r.id AS round_id, r.day, r.slot, r.word, r.closed, r.started_at, p.user_id, "
            "  COALESCE(g.guesses, CASE WHEN r.winner_id = p.user_id THEN r.winner_guesses END, s.guesses) AS guesses, "
            "  COALESCE(r.winner_id = p.user_id, 0) AS won, "
            "  (COALESCE(r.winner_id = p.user_id, 0) OR s.user_id IS NOT NULL) AS solved, "
            "  CASE WHEN r.winner_id = p.user_id THEN r.solved_at ELSE s.solved_at END AS solved_at "
            "FROM p JOIN word_rounds r ON r.id = p.round_id "
            "LEFT JOIN word_guesses g ON g.round_id = p.round_id AND g.user_id = p.user_id "
            "LEFT JOIN word_solves s ON s.round_id = p.round_id AND s.user_id = p.user_id "
            "WHERE r.server_id = ? AND r.day >= ? AND r.day <= ?", span)
        diskcheck = await self._all(
            "SELECT r.id AS round_id, r.day, r.slot, r.title, r.year, r.closed, r.started_at, g.user_id, g.guesses, "
            "g.solved_at, g.place FROM diskcheck_guesses g JOIN diskcheck_rounds r ON r.id = g.round_id "
            "WHERE r.server_id = ? AND r.day >= ? AND r.day <= ?", span)
        recognizer = await self._all(
            "SELECT r.id AS round_id, r.day, r.started_at, r.closed, r.first_id, r.author_id, g.user_id, g.correct, g.created_at "
            "FROM recognizer_guesses g JOIN recognizer_rounds r ON r.id = g.round_id "
            "WHERE r.server_id = ? AND r.day >= ? AND r.day <= ?", span)
        trivia = await self._all(
            "SELECT r.id AS round_id, r.day, r.started_at, r.closed, a.user_id, json_array_length(r.questions) AS questions, "
            "  SUM(a.choice IS NOT NULL AND a.choice >= 0) AS answered, SUM(a.correct) AS right, "
            "  AVG(CASE WHEN a.choice >= 0 THEN (julianday(a.answered_at) - julianday(a.shown_at)) * 86400 END) "
            "    AS answer_seconds "
            "FROM trivia_answers a JOIN trivia_rounds r ON r.id = a.round_id "
            "WHERE r.server_id = ? AND r.day >= ? AND r.day <= ? GROUP BY r.id, a.user_id", span)
        glitch = await self._all(
            "SELECT id, day, winner_id, reward, posted_at, caught_at FROM glitches "
            "WHERE server_id = ? AND day >= ? AND day <= ? AND winner_id IS NOT NULL", span)
        heist = await self._all(
            "SELECT s.heist_id, h.week, h.status, s.user_id, s.amount, s.payout FROM heist_stakes s "
            "JOIN heists h ON h.id = s.heist_id WHERE h.server_id = ? AND h.week >= ? AND h.week <= ? AND s.amount > 0",
            span)
        return {"decrypt": decrypt, "diskcheck": diskcheck, "recognizer": recognizer, "trivia": trivia,
                "glitch": glitch, "heist": heist}

    async def member_guess_rows(self, server_id: int, user_id: int, first_day: str,
                                last_day: str) -> dict[str, list[aiosqlite.Row]]:
        """What one member guessed, in order, for gamestats.guess_history: "log" (Decrypt and Disc Check guesses, any
        day), and the Recognizer picks and Trivia answers of rounds on Pacific days first_day to last_day."""
        span = (user_id, server_id, first_day, last_day)
        return {
            "log": await self._all("SELECT game, round_id, guess, correct FROM guess_log "
                                   "WHERE server_id = ? AND user_id = ? ORDER BY id", (server_id, user_id)),
            "recognizer": await self._all(
                "SELECT g.round_id, g.choice, g.correct FROM recognizer_guesses g JOIN recognizer_rounds r "
                "ON r.id = g.round_id WHERE g.user_id = ? AND r.server_id = ? AND r.day >= ? AND r.day <= ?", span),
            "trivia": await self._all(
                "SELECT a.round_id, a.question, a.choice, a.correct, r.questions FROM trivia_answers a "
                "JOIN trivia_rounds r ON r.id = a.round_id WHERE a.user_id = ? AND r.server_id = ? AND r.day >= ? "
                "AND r.day <= ? ORDER BY a.round_id, a.question", span)}

    async def game_rounds_held(self, server_id: int, first_day: str, last_day: str) -> dict[str, int]:
        """How many rounds each game ran in the range, played or not (glitches: posted ones)."""
        out = {}
        for game, table, extra in (("decrypt", "word_rounds", ""), ("diskcheck", "diskcheck_rounds", ""),
                                   ("recognizer", "recognizer_rounds", ""), ("trivia", "trivia_rounds", ""),
                                   ("glitch", "glitches", " AND posted_at IS NOT NULL")):
            row = await self._one(f"SELECT COUNT(*) AS n FROM {table} WHERE server_id = ? AND day >= ? AND day <= ?{extra}",
                                  (server_id, first_day, last_day))
            out[game] = row["n"]
        row = await self._one("SELECT COUNT(*) AS n FROM heists WHERE server_id = ? AND week >= ? AND week <= ? "
                              "AND status != 'open'", (server_id, first_day, last_day))
        out["heist"] = row["n"]
        return out

    async def weekly_games(self, server_id: int, first_day: str, last_day: str) -> list[aiosqlite.Row]:
        """Data Heists and Energy Surges whose week starts in the range, newest first, one shape for both."""
        return await self._all(
            "SELECT 'heist' AS game, week, status, "
            "  (SELECT COUNT(*) FROM heist_stakes s WHERE s.heist_id = h.id AND s.amount > 0) AS people, "
            "  (SELECT COALESCE(SUM(amount),0) FROM heist_stakes s WHERE s.heist_id = h.id) AS staked, "
            "  payout_total AS paid, chance, roll, NULL AS kind, NULL AS target "
            "FROM heists h WHERE server_id = ? AND week >= ? AND week <= ? "
            "UNION ALL SELECT 'surge', week, CASE WHEN hit_at IS NOT NULL THEN 'hit' WHEN closed THEN 'missed' "
            "  ELSE 'open' END, paid_count, NULL, "
            "  COALESCE(paid_total, paid_count * COALESCE(paid_reward, payout)), NULL, NULL, kind, target "
            "FROM surges WHERE server_id = ? AND week >= ? AND week <= ? ORDER BY week DESC",
            (server_id, first_day, last_day, server_id, first_day, last_day))

    async def shard_ledger_between(self, server_id: int, start_iso: str, end_iso: str) -> list[aiosqlite.Row]:
        """Shard ledger rows (user_id, amount, reason) made between two UTC times."""
        return await self._all(
            "SELECT user_id, amount, reason FROM shard_ledger WHERE server_id = ? AND created_at >= ? AND created_at < ?",
            (server_id, start_iso, end_iso))

    async def activity_totals(self, server_id: int, first_day: str, last_day: str) -> dict[str, int]:
        row = await self._one(
            "SELECT COALESCE(SUM(messages),0) AS messages, COALESCE(SUM(media),0) AS media, "
            "COALESCE(SUM(voice_minutes),0) AS voice_minutes, COUNT(DISTINCT user_id) AS people "
            "FROM daily_activity WHERE server_id = ? AND day >= ? AND day <= ?",
            (server_id, first_day, last_day),
        )
        return dict(row)


    # ---- Glitch Hunt ----------------------------------------------------------------------------
    async def glitch_day_drawn(self, server_id: int, day: str) -> bool:
        """Mark a day's glitch times as drawn. True if this call marked it (it wasn't before)."""
        cur = await self.conn.execute(
            "INSERT INTO glitch_days (server_id, day) VALUES (?, ?) ON CONFLICT DO NOTHING", (server_id, day))
        await self.conn.commit()
        return cur.rowcount == 1

    async def add_glitch(self, server_id: int, day: str, spawn_at: str, reward: int) -> int:
        return await self._run(
            "INSERT INTO glitches (server_id, day, spawn_at, reward) VALUES (?, ?, ?, ?)", (server_id, day, spawn_at, reward))

    async def get_glitch(self, glitch_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM glitches WHERE id = ?", (glitch_id,))

    async def glitch_by_message(self, message_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM glitches WHERE message_id = ?", (message_id,))

    async def due_glitches(self, at: str) -> list[aiosqlite.Row]:
        """Glitches whose time has come and that haven't posted yet."""
        return await self._all(
            "SELECT * FROM glitches WHERE ended = 0 AND posted_at IS NULL AND spawn_at <= ? ORDER BY spawn_at", (at,))

    async def expired_glitches(self, at: str) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM glitches WHERE ended = 0 AND posted_at IS NOT NULL AND expires_at <= ?", (at,))

    async def update_glitch(self, glitch_id: int, **fields: Any) -> None:
        allowed = {"channel_id", "message_id", "posted_at", "expires_at", "ended", "removed_at", "temp_channel"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown glitch fields {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self._run(f"UPDATE glitches SET {sets} WHERE id = ?", (*fields.values(), glitch_id))

    async def claim_glitch(self, glitch_id: int, user_id: int, at: str, reward: int) -> bool:
        """Record the catcher and what they won, only if the glitch is still up. True if this call caught it."""
        cur = await self.conn.execute(
            "UPDATE glitches SET winner_id = ?, caught_at = ?, reward = ?, ended = 1 "
            "WHERE id = ? AND winner_id IS NULL AND ended = 0 AND posted_at IS NOT NULL AND expires_at > ?",
            (user_id, at, reward, glitch_id, at))
        await self.conn.commit()
        return cur.rowcount == 1

    async def glitches_to_remove(self, server_id: int, before: str) -> list[aiosqlite.Row]:
        """Ended glitch posts still in Discord whose capture (or fade) was at or before `before`."""
        return await self._all(
            "SELECT * FROM glitches WHERE server_id = ? AND ended = 1 AND message_id IS NOT NULL AND removed_at IS NULL "
            "AND COALESCE(caught_at, expires_at) <= ?", (server_id, before))

    # ---- game results for the Telemetry report --------------------------------------------------
    async def word_results_between(self, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        """Decrypt rounds first solved in [start, end), or closed unsolved with their end in it, oldest first."""
        return await self._all(
            "SELECT * FROM word_rounds WHERE server_id = ? AND ((winner_id IS NOT NULL AND solved_at >= ? AND solved_at < ?) "
            "OR (winner_id IS NULL AND closed = 1 AND ends_at >= ? AND ends_at < ?)) ORDER BY started_at, id",
            (server_id, start, end, start, end))

    async def closed_rounds_between(self, table: str, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        """A timed game's closed rounds whose closing time is in [start, end), oldest first."""
        if table not in ("diskcheck_rounds", "trivia_rounds", "recognizer_rounds"):
            raise ValueError(f"not a timed round table: {table}")
        return await self._all(f"SELECT * FROM {table} WHERE server_id = ? AND closed = 1 AND closes_at >= ? "
                               "AND closes_at < ? ORDER BY closes_at, id", (server_id, start, end))

    async def heists_resolved_between(self, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        """Data Heists cracked or failed in [start, end); vaults nobody staked in are left out."""
        return await self._all(
            "SELECT * FROM heists WHERE server_id = ? AND status IN ('cracked', 'failed') AND resolved_at >= ? "
            "AND resolved_at < ? ORDER BY resolved_at", (server_id, start, end))

    async def streak_paid_between(self, server_id: int, start: str, end: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM cipher_streaks WHERE server_id = ? AND paid_at >= ? AND paid_at < ? "
                               "ORDER BY paid_at DESC LIMIT 1", (server_id, start, end))

    async def glitches_caught_between(self, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        """Captured glitches with caught_at in [start, end), oldest first."""
        return await self._all(
            "SELECT * FROM glitches WHERE server_id = ? AND winner_id IS NOT NULL AND caught_at >= ? AND caught_at < ? "
            "ORDER BY caught_at", (server_id, start, end))

    async def recent_glitches(self, server_id: int, limit: int = 20) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM glitches WHERE server_id = ? AND posted_at IS NOT NULL ORDER BY id DESC LIMIT ?",
            (server_id, limit))

    async def upcoming_glitches(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all(
            "SELECT * FROM glitches WHERE server_id = ? AND posted_at IS NULL AND ended = 0 ORDER BY spawn_at",
            (server_id,))

    # ---- Energy Surge ---------------------------------------------------------------------------
    async def create_surge(self, server_id: int, week: str, kind: str, target: int, payout: int,
                           min_energy: int, voice_target: Optional[int] = None,
                           overcharge_bonus: int = 0, step: Optional[int] = None,
                           voice_step: Optional[int] = None, days: int = 7, weekly: Optional[int] = None,
                           voice_weekly: Optional[int] = None) -> Optional[int]:
        cur = await self.conn.execute(
            "INSERT INTO surges (server_id, week, kind, target, payout, min_energy, voice_target, overcharge_bonus, "
            "step, voice_step, days, weekly, voice_weekly) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT DO NOTHING",
            (server_id, week, kind, target, payout, min_energy, voice_target, overcharge_bonus, step, voice_step,
             days, weekly, voice_weekly))
        await self.conn.commit()
        return cur.lastrowid if cur.rowcount else None

    async def get_surge(self, surge_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM surges WHERE id = ?", (surge_id,))

    async def surge_for_week(self, server_id: int, week: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM surges WHERE server_id = ? AND week = ?", (server_id, week))

    async def open_surges(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM surges WHERE server_id = ? AND closed = 0 ORDER BY week", (server_id,))

    async def recent_surges(self, server_id: int, limit: int = 12) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM surges WHERE server_id = ? ORDER BY week DESC LIMIT ?", (server_id, limit))

    async def update_surge(self, surge_id: int, **fields: Any) -> None:
        allowed = {"channel_id", "message_id", "hit_at", "closed", "paid_count", "overcharge_level", "paid_reward", "paid_total",
                   "temp_channel"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown surge fields {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self._run(f"UPDATE surges SET {sets} WHERE id = ?", (*fields.values(), surge_id))

    async def close_surge(self, surge_id: int) -> bool:
        """Mark a surge closed, once. True if this call closed it (so only one caller pays out)."""
        cur = await self.conn.execute("UPDATE surges SET closed = 1 WHERE id = ? AND closed = 0", (surge_id,))
        await self.conn.commit()
        return cur.rowcount == 1

    # ---- Data Heist -----------------------------------------------------------------------------
    async def create_heist(self, server_id: int, week: str, seed: int, carry_in: int) -> Optional[int]:
        cur = await self.conn.execute(
            "INSERT INTO heists (server_id, week, seed, carry_in) VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (server_id, week, seed, carry_in))
        await self.conn.commit()
        return cur.lastrowid if cur.rowcount else None

    async def get_heist(self, heist_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM heists WHERE id = ?", (heist_id,))

    async def heist_for_week(self, server_id: int, week: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM heists WHERE server_id = ? AND week = ?", (server_id, week))

    async def heist_by_message(self, message_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM heists WHERE message_id = ?", (message_id,))

    async def open_heists(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM heists WHERE server_id = ? AND status = 'open' ORDER BY week",
                               (server_id,))

    async def last_heist_before(self, server_id: int, week: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM heists WHERE server_id = ? AND week < ? ORDER BY week DESC LIMIT 1",
                               (server_id, week))

    async def recent_heists(self, server_id: int, limit: int = 12) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM heists WHERE server_id = ? ORDER BY week DESC LIMIT ?", (server_id, limit))

    async def update_heist(self, heist_id: int, **fields: Any) -> None:
        allowed = {"channel_id", "message_id", "chance", "roll", "payout_total", "carry_out", "resolved_at", "crack_at",
                   "temp_channel"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown heist fields {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self._run(f"UPDATE heists SET {sets} WHERE id = ?", (*fields.values(), heist_id))

    async def resolve_heist(self, heist_id: int, status: str) -> bool:
        """Move an open vault to its result, once. True if this call did it."""
        cur = await self.conn.execute(
            "UPDATE heists SET status = ?, resolved_at = ? WHERE id = ? AND status = 'open'", (status, now(), heist_id))
        await self.conn.commit()
        return cur.rowcount == 1

    async def heist_stakes(self, heist_id: int) -> dict[int, int]:
        rows = await self._all("SELECT user_id, amount FROM heist_stakes WHERE heist_id = ? ORDER BY amount DESC, user_id",
                               (heist_id,))
        return {r["user_id"]: r["amount"] for r in rows}

    async def add_stake(self, server_id: int, heist_id: int, user_id: int, amount: int, cap: int) -> int:
        """Take `amount` Cipher Shards from the member into the vault, if they have them and stay under the cap.
        Returns the member's new total stake, or -1 when it's refused (nothing changes then)."""
        row = await self._one("SELECT amount FROM heist_stakes WHERE heist_id = ? AND user_id = ?", (heist_id, user_id))
        already = row["amount"] if row else 0
        if amount <= 0 or already + amount > cap:
            return -1
        if await self.change_shards(server_id, user_id, -amount, f"Data Heist stake (vault {heist_id})") < 0:
            return -1
        await self._run(
            "INSERT INTO heist_stakes (heist_id, user_id, amount) VALUES (?, ?, ?) "
            "ON CONFLICT(heist_id, user_id) DO UPDATE SET amount = amount + excluded.amount",
            (heist_id, user_id, amount))
        return already + amount

    async def set_stake_payout(self, heist_id: int, user_id: int, payout: int) -> None:
        await self._run("UPDATE heist_stakes SET payout = ? WHERE heist_id = ? AND user_id = ?", (payout, heist_id, user_id))

    # ---- Recognizer Patrol ----------------------------------------------------------------------
    async def create_quiz(self, server_id: int, day: str, source_channel_id: int, source_message_id: int,
                          author_id: int, choices: str, started_at: str, closes_at: str) -> Optional[int]:
        cur = await self.conn.execute(
            "INSERT INTO recognizer_rounds (server_id, day, source_channel_id, source_message_id, author_id, choices, "
            "started_at, closes_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (server_id, day, source_channel_id, source_message_id, author_id, choices, started_at, closes_at))
        await self.conn.commit()
        return cur.lastrowid if cur.rowcount else None

    async def get_quiz(self, quiz_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM recognizer_rounds WHERE id = ?", (quiz_id,))

    async def quiz_for_day(self, server_id: int, day: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM recognizer_rounds WHERE server_id = ? AND day = ?", (server_id, day))

    async def quiz_by_message(self, message_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM recognizer_rounds WHERE message_id = ?", (message_id,))

    # Each game's round table, and when one of its rounds is over (so its temporary channel can go).
    TEMP_ROUND_TABLES = {"trivia_rounds": "closed = 1", "recognizer_rounds": "closed = 1",
                         "diskcheck_rounds": "closed = 1", "word_rounds": "closed = 1", "glitches": "ended = 1",
                         "surges": "closed = 1", "heists": "status != 'open'", "raids": "settled = 1"}

    async def closed_temp_rounds(self, table: str, server_id: int, limit: int = 20) -> list[aiosqlite.Row]:
        """The latest finished rounds of a game that ran in a temporary channel, to make sure each channel is gone."""
        if table not in self.TEMP_ROUND_TABLES:
            raise ValueError(f"not a game round table: {table}")
        done = self.TEMP_ROUND_TABLES[table]
        return await self._all(f"SELECT id, channel_id FROM {table} WHERE server_id = ? AND {done} "
                               "AND temp_channel = 1 ORDER BY id DESC LIMIT ?", (server_id, limit))

    async def open_quizzes(self) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM recognizer_rounds WHERE closed = 0 ORDER BY id")

    async def recent_quizzes(self, server_id: int, limit: int = 14) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM recognizer_rounds WHERE server_id = ? ORDER BY day DESC LIMIT ?",
                               (server_id, limit))

    async def recent_quiz_sources(self, server_id: int, limit: int = 365) -> set[int]:
        rows = await self._all("SELECT source_message_id FROM recognizer_rounds WHERE server_id = ? ORDER BY id DESC LIMIT ?",
                               (server_id, limit))
        return {r["source_message_id"] for r in rows}

    async def update_quiz(self, quiz_id: int, **fields: Any) -> None:
        allowed = {"channel_id", "message_id", "first_id", "closed", "temp_channel"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown quiz fields {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self._run(f"UPDATE recognizer_rounds SET {sets} WHERE id = ?", (*fields.values(), quiz_id))

    async def close_quiz(self, quiz_id: int) -> bool:
        cur = await self.conn.execute("UPDATE recognizer_rounds SET closed = 1 WHERE id = ? AND closed = 0", (quiz_id,))
        await self.conn.commit()
        return cur.rowcount == 1

    async def add_quiz_guess(self, quiz_id: int, user_id: int, choice: int, correct: bool) -> bool:
        """Record a member's one guess. False if they already guessed."""
        cur = await self.conn.execute(
            "INSERT INTO recognizer_guesses (round_id, user_id, choice, correct, created_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT DO NOTHING", (quiz_id, user_id, choice, int(correct), now()))
        await self.conn.commit()
        return cur.rowcount == 1

    async def claim_quiz_first(self, quiz_id: int, user_id: int) -> bool:
        cur = await self.conn.execute(
            "UPDATE recognizer_rounds SET first_id = ? WHERE id = ? AND first_id IS NULL", (user_id, quiz_id))
        await self.conn.commit()
        return cur.rowcount == 1

    async def set_guess_shards(self, quiz_id: int, user_id: int, shards: int) -> None:
        await self._run("UPDATE recognizer_guesses SET shards = ? WHERE round_id = ? AND user_id = ?",
                        (shards, quiz_id, user_id))

    async def quiz_guesses(self, quiz_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM recognizer_guesses WHERE round_id = ? ORDER BY created_at, user_id",
                               (quiz_id,))

    async def set_optout(self, server_id: int, user_id: int, out: bool) -> None:
        if out:
            await self._run("INSERT INTO recognizer_optout (server_id, user_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                            (server_id, user_id))
        else:
            await self._run("DELETE FROM recognizer_optout WHERE server_id = ? AND user_id = ?", (server_id, user_id))

    async def optouts(self, server_id: int) -> set[int]:
        rows = await self._all("SELECT user_id FROM recognizer_optout WHERE server_id = ?", (server_id,))
        return {r["user_id"] for r in rows}

    # ---- Disc Check -----------------------------------------------------------------------------
    async def create_disk_round(self, server_id: int, day: str, slot: str, tmdb_id: int, title: str,
                                year: Optional[int], hours: int, started_at: str, closes_at: str,
                                hint_minutes: Optional[str] = None,
                                guess_weights: Optional[str] = None) -> Optional[int]:
        """A new round, or None when that day's slot already had one. `hint_minutes` is its hint plan and
        `guess_weights` what a guess counts as after each hint."""
        cur = await self.conn.execute(
            "INSERT INTO diskcheck_rounds (server_id, day, slot, tmdb_id, title, year, hours, started_at, closes_at, "
            "hint_minutes, guess_weights) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (server_id, day, slot, tmdb_id, title, year, hours, started_at, closes_at, hint_minutes, guess_weights))
        await self.conn.commit()
        return cur.lastrowid if cur.rowcount else None

    async def get_disk_round(self, round_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM diskcheck_rounds WHERE id = ?", (round_id,))

    async def disk_round_by_message(self, message_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM diskcheck_rounds WHERE message_id = ?", (message_id,))

    async def open_disk_rounds(self, server_id: Optional[int] = None) -> list[aiosqlite.Row]:
        if server_id is None:
            return await self._all("SELECT * FROM diskcheck_rounds WHERE closed = 0 ORDER BY id")
        return await self._all("SELECT * FROM diskcheck_rounds WHERE closed = 0 AND server_id = ? ORDER BY id",
                               (server_id,))

    async def recent_disk_rounds(self, server_id: int, limit: int = 14) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM diskcheck_rounds WHERE server_id = ? ORDER BY id DESC LIMIT ?",
                               (server_id, limit))

    async def used_disk_films(self, server_id: int) -> list[int]:
        """Films already played, newest first."""
        rows = await self._all("SELECT tmdb_id FROM diskcheck_rounds WHERE server_id = ? ORDER BY id DESC", (server_id,))
        return [r["tmdb_id"] for r in rows]

    async def update_disk_round(self, round_id: int, **fields: Any) -> None:
        allowed = {"channel_id", "message_id", "temp_channel", "hints_revealed", "results_message_id"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown Disc Check round fields {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self._run(f"UPDATE diskcheck_rounds SET {sets} WHERE id = ?", (*fields.values(), round_id))

    async def close_disk_round(self, round_id: int) -> bool:
        cur = await self.conn.execute("UPDATE diskcheck_rounds SET closed = 1 WHERE id = ? AND closed = 0", (round_id,))
        await self.conn.commit()
        return cur.rowcount == 1

    async def disk_guess(self, round_id: int, user_id: int, solved: bool,
                         at: Optional[str] = None, weight: int = 1,
                         guess: Optional[str] = None) -> tuple[int, int, Optional[str]]:
        """Count one guess, adding `weight` to the score (the hint multiplier) and keeping its text if given. Returns (guesses so far, score,
        solved at). Once solved, nothing more is counted. `at` is when (UTC ISO, to the microsecond, since it
        breaks ties)."""
        query = "SELECT guesses, score, solved_at FROM diskcheck_guesses WHERE round_id = ? AND user_id = ?"
        row = await self._one(query, (round_id, user_id))
        if row and row["solved_at"]:
            return row["guesses"], row["score"], row["solved_at"]
        stamp = (at or datetime.now(timezone.utc).isoformat(timespec="microseconds")) if solved else None
        if guess is not None:
            await self._log_guess("diskcheck", "diskcheck_rounds", round_id, user_id, guess, solved)
        await self._run(
            "INSERT INTO diskcheck_guesses (round_id, user_id, guesses, score, solved_at) VALUES (?, ?, 1, ?, ?) "
            "ON CONFLICT(round_id, user_id) DO UPDATE SET guesses = guesses + 1, score = score + excluded.score, "
            "solved_at = excluded.solved_at",
            (round_id, user_id, weight, stamp))
        row = await self._one(query, (round_id, user_id))
        return row["guesses"], row["score"], row["solved_at"]

    async def disk_player(self, round_id: int, user_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM diskcheck_guesses WHERE round_id = ? AND user_id = ?", (round_id, user_id))

    async def disk_guesses(self, round_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM diskcheck_guesses WHERE round_id = ? ORDER BY user_id", (round_id,))

    async def set_disk_payout(self, round_id: int, user_id: int, place: int, shards: int, energy: int) -> None:
        await self._run("UPDATE diskcheck_guesses SET place = ?, shards = ?, energy = ? WHERE round_id = ? AND user_id = ?",
                        (place, shards, energy, round_id, user_id))

    # ---- Firewall Breach ------------------------------------------------------------------------
    async def _update(self, table: str, row_id: int, allowed: set[str], fields: dict[str, Any], where: str = "",
                      params: tuple = ()) -> bool:
        """Set `fields` on one row, only while `where` still holds. True if it did, so one caller wins."""
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown {table} fields {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        return await self._count(f"UPDATE {table} SET {sets} WHERE id = ?{where}",
                                 (*fields.values(), row_id, *params)) == 1

    RAID_FIELDS = {"status", "signup_at", "signup_minutes", "fight_minutes", "announced", "signup_ends", "extended",
                   "fight_at", "ends_at", "ended_at", "settled", "note", "channel_id", "message_id", "temp_channel",
                   "hp", "max_hp", "capacitor", "queued", "timer_from", "phrases", "breakout_ends", "breakout_posted",
                   "breakout_done", "healed_pct", "finisher_id", "synergy"}

    async def create_raid(self, server_id: int, signup_at: str, signup_minutes: int, fight_minutes: int) -> int:
        return await self._run("INSERT INTO raids (server_id, signup_at, signup_minutes, fight_minutes) "
                               "VALUES (?, ?, ?, ?)", (server_id, signup_at, signup_minutes, fight_minutes))

    async def get_raid(self, raid_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM raids WHERE id = ?", (raid_id,))

    async def scheduled_raids(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM raids WHERE server_id = ? AND status = 'scheduled' ORDER BY signup_at, id",
                               (server_id,))

    async def active_raid(self, server_id: int) -> Optional[aiosqlite.Row]:
        """The raid that's running, or has ended and still has to be paid and reported."""
        return await self._one("SELECT * FROM raids WHERE server_id = ? AND status != 'scheduled' AND settled = 0 "
                               "ORDER BY id LIMIT 1", (server_id,))

    async def recent_raids(self, server_id: int, limit: int = 12) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM raids WHERE server_id = ? AND status != 'scheduled' "
                               "ORDER BY signup_at DESC, id DESC LIMIT ?", (server_id, limit))

    async def raids_ended_between(self, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM raids WHERE server_id = ? AND status IN ('won', 'lost') "
                               "AND ended_at >= ? AND ended_at < ? ORDER BY ended_at", (server_id, start, end))

    async def update_raid(self, raid_id: int, **fields: Any) -> bool:
        return await self._update("raids", raid_id, self.RAID_FIELDS, fields)

    async def move_raid(self, raid_id: int, from_status: str, to_status: str, **fields: Any) -> bool:
        """Move a raid to its next stage, once."""
        return await self._update("raids", raid_id, self.RAID_FIELDS, {"status": to_status, **fields},
                                  " AND status = ?", (from_status,))

    async def raid_player(self, raid_id: int, user_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM raid_players WHERE raid_id = ? AND user_id = ?", (raid_id, user_id))

    async def raid_players(self, raid_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM raid_players WHERE raid_id = ? ORDER BY user_id", (raid_id,))

    async def raid_teams(self, raid_id: int) -> dict[str, int]:
        rows = await self._all("SELECT role, COUNT(*) AS n FROM raid_players WHERE raid_id = ? AND role IS NOT NULL "
                               "GROUP BY role", (raid_id,))
        return {r["role"]: r["n"] for r in rows}

    async def join_raid(self, raid_id: int, user_id: int, role: str, at: str, late: bool) -> bool:
        """Give a member their role for the raid. False if they already have one."""
        return await self._count(
            "INSERT INTO raid_players (raid_id, user_id, role, joined_at, late) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(raid_id, user_id) DO UPDATE SET role = excluded.role, joined_at = excluded.joined_at, "
            "late = excluded.late WHERE role IS NULL", (raid_id, user_id, role, at, int(late))) == 1

    async def add_raid_score(self, raid_id: int, user_id: int, **amounts: int) -> None:
        bad = set(amounts) - {"answers_right", "answers_wrong", "damage", "scans", "charges", "restored", "typed", "blocks"}
        if bad:
            raise ValueError(f"unknown raid scores {bad}")
        await self._run("INSERT INTO raid_players (raid_id, user_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                        (raid_id, user_id))
        await self._run(f"UPDATE raid_players SET {', '.join(f'{k} = {k} + ?' for k in amounts)} "
                        "WHERE raid_id = ? AND user_id = ?", (*amounts.values(), raid_id, user_id))

    async def set_raid_player(self, raid_id: int, user_id: int, **fields: Any) -> None:
        bad = set(fields) - {"wait_until", "block_until", "role_given"}
        if bad:
            raise ValueError(f"unknown raid player fields {bad}")
        await self._run(f"UPDATE raid_players SET {', '.join(f'{k} = ?' for k in fields)} "
                        "WHERE raid_id = ? AND user_id = ?", (*fields.values(), raid_id, user_id))

    async def claim_raid_pay(self, raid_id: int, user_id: int, shards: int) -> bool:
        """Record what a player is paid, once. True if this call did it."""
        return await self._count("UPDATE raid_players SET shards = ? WHERE raid_id = ? AND user_id = ? "
                                 "AND shards IS NULL", (shards, raid_id, user_id)) == 1

    async def raid_roles_to_remove(self, server_id: int) -> list[aiosqlite.Row]:
        """Discord roles MCP gave for raids that are over."""
        return await self._all("SELECT p.* FROM raid_players p JOIN raids r ON r.id = p.raid_id WHERE r.server_id = ? "
                               "AND r.status IN ('won', 'lost', 'cancelled') AND p.role_given IS NOT NULL", (server_id,))

    async def add_raid_question(self, raid_id: int, question: str, cipher: str, intel: str, source: str) -> int:
        return await self._run("INSERT INTO raid_questions (raid_id, question, cipher, intel, source) "
                               "VALUES (?, ?, ?, ?, ?)", (raid_id, question, cipher, intel, source))

    async def get_raid_question(self, question_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM raid_questions WHERE id = ?", (question_id,))

    async def raid_questions(self, raid_id: int, status: str) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM raid_questions WHERE raid_id = ? AND status = ? ORDER BY id",
                               (raid_id, status))

    async def recent_raid_questions(self, server_id: int, limit: int = 300) -> list[aiosqlite.Row]:
        return await self._all("SELECT q.question, q.cipher FROM raid_questions q JOIN raids r ON r.id = q.raid_id "
                               "WHERE r.server_id = ? ORDER BY q.id DESC LIMIT ?", (server_id, limit))

    async def open_raid_question(self, raid_id: int, question_id: int, at: str) -> None:
        await self._run("UPDATE raid_questions SET status = 'open', opened_at = ?, n = (SELECT COUNT(*) + 1 FROM "
                        "raid_questions WHERE raid_id = ? AND status != 'stock') WHERE id = ?", (at, raid_id, question_id))

    async def update_raid_question(self, question_id: int, **fields: Any) -> bool:
        return await self._update("raid_questions", question_id,
                                  {"status", "message_id", "crossed", "scans", "solved_by", "dealt", "shown"}, fields)

    async def add_raid_scan(self, question_id: int, user_id: int) -> bool:
        return await self._count("INSERT INTO raid_scans (question_id, user_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                                 (question_id, user_id)) == 1

    async def has_raid_scan(self, question_id: int, user_id: int) -> bool:
        return await self._one("SELECT 1 FROM raid_scans WHERE question_id = ? AND user_id = ?",
                               (question_id, user_id)) is not None

    async def add_raid_charge(self, raid_id: int, user_id: int, phrase: str, started_at: str, ends_at: str) -> int:
        return await self._run("INSERT INTO raid_charges (raid_id, user_id, phrase, started_at, ends_at) "
                               "VALUES (?, ?, ?, ?, ?)", (raid_id, user_id, phrase, started_at, ends_at))

    async def raid_charges(self, raid_id: int) -> list[aiosqlite.Row]:
        """The raid's charges, newest first."""
        return await self._all("SELECT * FROM raid_charges WHERE raid_id = ? ORDER BY id DESC", (raid_id,))

    async def add_raid_typer(self, charge_id: int, user_id: int, restored: int) -> bool:
        """Count a member's phrase towards a charge. False if they already typed this one."""
        if await self._count("INSERT INTO raid_typers (charge_id, user_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                             (charge_id, user_id)) != 1:
            return False
        await self._run("UPDATE raid_charges SET restored = restored + ? WHERE id = ?", (restored, charge_id))
        return True

    async def add_raid_alert(self, raid_id: int, due_at: str, heal_pct: int) -> int:
        return await self._run("INSERT INTO raid_alerts (raid_id, due_at, heal_pct) VALUES (?, ?, ?)",
                               (raid_id, due_at, heal_pct))

    async def get_raid_alert(self, alert_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM raid_alerts WHERE id = ?", (alert_id,))

    async def raid_alerts(self, raid_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM raid_alerts WHERE raid_id = ? ORDER BY due_at, id", (raid_id,))

    async def update_raid_alert(self, alert_id: int, **fields: Any) -> bool:
        return await self._update("raid_alerts", alert_id, self.ALERT_FIELDS, fields)

    ALERT_FIELDS = {"status", "channel_id", "message_id", "expires_at", "blocked_by", "shown"}

    async def move_raid_alert(self, alert_id: int, from_status: str, to_status: str, **fields: Any) -> bool:
        return await self._update("raid_alerts", alert_id, self.ALERT_FIELDS, {"status": to_status, **fields},
                                  " AND status = ?", (from_status,))

    # ---- Cipher Streak --------------------------------------------------------------------------
    async def solved_days(self, server_id: int, first_day: str, last_day: str, needs: str = "any") -> set[str]:
        """Days in [first_day, last_day] with a solved round, or with `needs` "all", whose every round so far is
        solved."""
        having = "SUM(winner_id IS NULL) = 0" if needs == "all" else "SUM(winner_id IS NOT NULL) > 0"
        rows = await self._all(
            f"SELECT day FROM word_rounds WHERE server_id = ? AND day >= ? AND day <= ? GROUP BY day HAVING {having}",
            (server_id, first_day, last_day))
        return {r["day"] for r in rows}

    async def claim_streak(self, server_id: int, week: str, reward: int) -> bool:
        """Mark a week's Cipher Streak paid, once. True if this call claimed it."""
        cur = await self.conn.execute(
            "INSERT INTO cipher_streaks (server_id, week, paid_at, paid_count, reward) VALUES (?, ?, ?, 0, ?) "
            "ON CONFLICT DO NOTHING", (server_id, week, now(), reward))
        await self.conn.commit()
        return cur.rowcount == 1

    async def set_streak_paid(self, server_id: int, week: str, count: int) -> None:
        await self._run("UPDATE cipher_streaks SET paid_count = ? WHERE server_id = ? AND week = ?", (count, server_id, week))

    async def streak_for_week(self, server_id: int, week: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM cipher_streaks WHERE server_id = ? AND week = ?", (server_id, week))

    async def top_shards(self, server_id: int, limit: int = 10) -> list[aiosqlite.Row]:
        """The members holding the most Cipher Shards right now (none with zero)."""
        return await self._all(
            "SELECT user_id, cipher_shards FROM members WHERE server_id = ? AND cipher_shards > 0 "
            "ORDER BY cipher_shards DESC, user_id LIMIT ?", (server_id, limit))

    async def members_at_least(self, server_id: int, rank: int) -> list[int]:
        rows = await self._all("SELECT user_id FROM members WHERE server_id = ? AND current_rank >= ? ORDER BY user_id",
                               (server_id, rank))
        return [r["user_id"] for r in rows]

    async def active_member_ids(self, server_id: int, first_day: str, last_day: str) -> list[int]:
        rows = await self._all(
            "SELECT DISTINCT user_id FROM daily_activity WHERE server_id = ? AND day >= ? AND day <= ? ORDER BY user_id",
            (server_id, first_day, last_day))
        return [r["user_id"] for r in rows]

    # ---- Grid Trivia ------------------------------------------------------------------------------------
    async def create_trivia(self, server_id: int, day: str, questions: str, source: str, seconds: int, reward: int,
                            perfect_bonus: int, started_at: str, closes_at: str) -> Optional[int]:
        cur = await self.conn.execute(
            "INSERT INTO trivia_rounds (server_id, day, questions, source, seconds, reward, perfect_bonus, started_at, "
            "closes_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (server_id, day, questions, source, seconds, reward, perfect_bonus, started_at, closes_at))
        await self.conn.commit()
        return cur.lastrowid if cur.rowcount else None

    async def get_trivia(self, round_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM trivia_rounds WHERE id = ?", (round_id,))

    async def trivia_for_day(self, server_id: int, day: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM trivia_rounds WHERE server_id = ? AND day = ?", (server_id, day))

    async def trivia_by_message(self, message_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM trivia_rounds WHERE message_id = ?", (message_id,))

    async def open_trivia(self) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM trivia_rounds WHERE closed = 0 ORDER BY id")

    async def recent_trivia(self, server_id: int, limit: int = 14) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM trivia_rounds WHERE server_id = ? ORDER BY day DESC LIMIT ?",
                               (server_id, limit))

    async def update_trivia(self, round_id: int, **fields: Any) -> None:
        allowed = {"channel_id", "message_id", "temp_channel"}
        if not fields or set(fields) - allowed:
            raise ValueError(f"unknown trivia fields {set(fields) - allowed}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        await self._run(f"UPDATE trivia_rounds SET {cols} WHERE id = ?", (*fields.values(), round_id))

    async def close_trivia(self, round_id: int) -> bool:
        """Mark the round closed. False if it already was (so results are paid once)."""
        return await self._count("UPDATE trivia_rounds SET closed = 1 WHERE id = ? AND closed = 0", (round_id,)) == 1

    async def trivia_answers(self, round_id: int, user_id: Optional[int] = None) -> list[aiosqlite.Row]:
        if user_id is None:
            return await self._all("SELECT * FROM trivia_answers WHERE round_id = ? ORDER BY user_id, question",
                                   (round_id,))
        return await self._all("SELECT * FROM trivia_answers WHERE round_id = ? AND user_id = ? ORDER BY question",
                               (round_id, user_id))

    async def show_trivia_question(self, round_id: int, user_id: int, question: int, at: str) -> None:
        """Note when a member first saw a question (showing it again keeps the first time, so the timer holds)."""
        await self._run("INSERT INTO trivia_answers (round_id, user_id, question, shown_at) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT DO NOTHING", (round_id, user_id, question, at))

    async def answer_trivia(self, round_id: int, user_id: int, question: int, choice: int, correct: bool,
                            at: str) -> bool:
        """Record an answer. False if that question was never shown or was already answered."""
        return await self._count(
            "UPDATE trivia_answers SET choice = ?, correct = ?, answered_at = ? "
            "WHERE round_id = ? AND user_id = ? AND question = ? AND choice IS NULL",
            (choice, int(correct), at, round_id, user_id, question)) == 1

    async def trivia_players(self, round_id: int) -> int:
        row = await self._one("SELECT COUNT(DISTINCT user_id) AS n FROM trivia_answers WHERE round_id = ?", (round_id,))
        return row["n"]

    async def add_trivia_result(self, round_id: int, user_id: int, correct: int, shards: int) -> None:
        await self._run("INSERT OR REPLACE INTO trivia_results (round_id, user_id, correct, shards) VALUES (?, ?, ?, ?)",
                        (round_id, user_id, correct, shards))

    async def trivia_results(self, round_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM trivia_results WHERE round_id = ? ORDER BY correct DESC, user_id",
                               (round_id,))

    # ---- events ---------------------------------------------------------------------------------
    EVENT_FIELDS = ("name", "description", "planning_channel_id", "voice_channel_id", "first_date", "start_time",
                    "length_minutes", "repeat", "ping_role_id", "signup_enabled", "autostart_enabled",
                    "autostart_window", "cancel_enabled", "poll_enabled", "suggest_close_hours", "poll_end_hours",
                    "poll_answers", "poll_remembered", "reward_enabled", "reward_energy", "reward_shards",
                    "reward_minutes", "paused", "signup_open_amount", "signup_open_unit",
                    "suggest_close_unit", "poll_end_unit", "tags", "poll_multi")
    DATE_FIELDS = ("starts_at", "status", "delay_minutes", "delayed_by", "discord_event_id", "channel_id",
                   "signup_message_id", "suggest_message_id", "poll_message_id", "poll_closed", "winner_game",
                   "started_at", "ended_at", "rewarded_at", "note")

    async def create_event(self, server_id: int, created_by: Optional[int], **fields: Any) -> int:
        bad = set(fields) - set(self.EVENT_FIELDS)
        if bad:
            raise ValueError(f"unknown event fields {bad}")
        cols = ["server_id", "created_by", "created_at", *fields]
        return await self._run(
            f"INSERT INTO events ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            (server_id, created_by, now(), *fields.values()))

    async def update_event(self, event_id: int, **fields: Any) -> None:
        bad = set(fields) - set(self.EVENT_FIELDS)
        if bad:
            raise ValueError(f"unknown event fields {bad}")
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            await self._run(f"UPDATE events SET {sets} WHERE id = ?", (*fields.values(), event_id))

    async def get_event(self, event_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM events WHERE id = ?", (event_id,))

    async def list_events(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM events WHERE server_id = ? ORDER BY name COLLATE NOCASE", (server_id,))

    async def delete_event(self, event_id: int) -> None:
        await self._run("DELETE FROM events WHERE id = ?", (event_id,))

    async def event_reminders(self, event_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM event_reminders WHERE event_id = ? ORDER BY id", (event_id,))

    async def set_event_reminders(self, event_id: int, reminders: Iterable[tuple[int, int, int, str]]) -> None:
        """Replace an event's reminders with (enabled, final, amount, unit) rows, keeping the ids of rows that match
        in order so a date that already sent reminder 2 doesn't send it again after a save."""
        old = await self.event_reminders(event_id)
        new = list(reminders)
        for i, (enabled, final, amount, unit) in enumerate(new):
            if i < len(old):
                await self.conn.execute(
                    "UPDATE event_reminders SET enabled = ?, final = ?, amount = ?, unit = ? WHERE id = ?",
                    (enabled, final, amount, unit, old[i]["id"]))
            else:
                await self.conn.execute(
                    "INSERT INTO event_reminders (event_id, enabled, final, amount, unit) VALUES (?, ?, ?, ?, ?)",
                    (event_id, enabled, final, amount, unit))
        for row in old[len(new):]:
            await self.conn.execute("DELETE FROM event_reminders WHERE id = ?", (row["id"],))
        await self.conn.commit()

    async def event_post_texts(self, event_id: int) -> dict[str, str]:
        rows = await self._all("SELECT kind, text FROM event_posts WHERE event_id = ?", (event_id,))
        return {r["kind"]: r["text"] for r in rows}

    async def set_event_post_text(self, event_id: int, kind: str, text: Optional[str]) -> None:
        if text is None:
            await self._run("DELETE FROM event_posts WHERE event_id = ? AND kind = ?", (event_id, kind))
        else:
            await self._run("INSERT INTO event_posts (event_id, kind, text) VALUES (?, ?, ?) "
                            "ON CONFLICT(event_id, kind) DO UPDATE SET text = excluded.text", (event_id, kind, text))

    async def add_event_date(self, event_id: int, server_id: int, starts_at: str,
                             created_at: Optional[str] = None) -> int:
        return await self._run("INSERT INTO event_dates (event_id, server_id, starts_at, created_at) VALUES (?, ?, ?, ?)",
                               (event_id, server_id, starts_at, created_at or now()))

    async def get_event_date(self, date_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM event_dates WHERE id = ?", (date_id,))

    async def update_event_date(self, date_id: int, **fields: Any) -> None:
        bad = set(fields) - set(self.DATE_FIELDS)
        if bad:
            raise ValueError(f"unknown event date fields {bad}")
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            await self._run(f"UPDATE event_dates SET {sets} WHERE id = ?", (*fields.values(), date_id))

    async def set_date_status(self, date_id: int, status: str, from_status: str) -> bool:
        """Move a date from one status to another, only if it's still in `from_status`. True if this call moved it."""
        cur = await self.conn.execute("UPDATE event_dates SET status = ? WHERE id = ? AND status = ?",
                                      (status, date_id, from_status))
        await self.conn.commit()
        return cur.rowcount == 1

    async def open_event_date(self, event_id: int) -> Optional[aiosqlite.Row]:
        """The date an event is working on: scheduled or live."""
        return await self._one("SELECT * FROM event_dates WHERE event_id = ? AND status IN ('scheduled', 'live') "
                               "ORDER BY starts_at LIMIT 1", (event_id,))

    async def last_event_date(self, event_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM event_dates WHERE event_id = ? ORDER BY starts_at DESC LIMIT 1",
                               (event_id,))

    async def open_event_dates(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM event_dates WHERE server_id = ? AND status IN ('scheduled', 'live') "
                               "ORDER BY starts_at", (server_id,))

    async def event_dates_between(self, server_id: int, start: str, end: str) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM event_dates WHERE server_id = ? AND starts_at >= ? AND starts_at < ? "
                               "ORDER BY starts_at", (server_id, start, end))

    async def event_dates_for(self, event_id: int, limit: int = 20) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM event_dates WHERE event_id = ? ORDER BY starts_at DESC LIMIT ?",
                               (event_id, limit))

    async def date_by_discord_event(self, discord_event_id: int) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM event_dates WHERE discord_event_id = ? ORDER BY id DESC LIMIT 1",
                               (discord_event_id,))

    async def date_by_message(self, message_id: int) -> Optional[aiosqlite.Row]:
        """The date whose signup, suggestions or poll post this is, or whose reminder it is."""
        row = await self._one("SELECT * FROM event_dates WHERE signup_message_id = ? OR suggest_message_id = ? "
                              "OR poll_message_id = ?", (message_id, message_id, message_id))
        if row is not None:
            return row
        return await self._one("SELECT d.* FROM event_dates d JOIN event_reminders_sent s ON s.date_id = d.id "
                               "WHERE s.message_id = ?", (message_id,))

    async def mark_reminder_sent(self, date_id: int, reminder_id: int, at: str) -> bool:
        cur = await self.conn.execute(
            "INSERT INTO event_reminders_sent (date_id, reminder_id, sent_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            (date_id, reminder_id, at))
        await self.conn.commit()
        return cur.rowcount == 1

    async def set_reminder_message(self, date_id: int, reminder_id: int, message_id: int) -> None:
        await self._run("UPDATE event_reminders_sent SET message_id = ? WHERE date_id = ? AND reminder_id = ?",
                        (message_id, date_id, reminder_id))

    async def reminders_sent(self, date_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM event_reminders_sent WHERE date_id = ?", (date_id,))

    async def add_signup(self, date_id: int, user_id: int, source: str = "button") -> bool:
        cur = await self.conn.execute(
            "INSERT INTO event_signups (date_id, user_id, source, created_at) VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (date_id, user_id, source, now()))
        await self.conn.commit()
        return cur.rowcount == 1

    async def remove_signup(self, date_id: int, user_id: int, source: Optional[str] = None) -> bool:
        """Drop a signup; with `source`, only one that came that way (an un-Interested click leaves a button signup)."""
        sql, params = "DELETE FROM event_signups WHERE date_id = ? AND user_id = ?", [date_id, user_id]
        if source:
            sql += " AND source = ?"
            params.append(source)
        return await self._count(sql, params) == 1

    async def signups(self, date_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM event_signups WHERE date_id = ? ORDER BY created_at, user_id", (date_id,))

    async def add_suggestion(self, date_id: int, user_id: int, game_key: str, name: str) -> bool:
        cur = await self.conn.execute(
            "INSERT INTO event_suggestions (date_id, user_id, game_key, name, created_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT DO NOTHING", (date_id, user_id, game_key, name, now()))
        await self.conn.commit()
        return cur.rowcount == 1

    async def suggestions(self, date_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM event_suggestions WHERE date_id = ? ORDER BY created_at", (date_id,))

    async def suggestion_count(self, date_id: int, user_id: int) -> int:
        row = await self._one("SELECT COUNT(*) AS n FROM event_suggestions WHERE date_id = ? AND user_id = ?",
                              (date_id, user_id))
        return row["n"]

    async def event_games(self, server_id: int) -> list[aiosqlite.Row]:
        return await self._all("SELECT * FROM event_games WHERE server_id = ? ORDER BY plays DESC, name COLLATE NOCASE",
                               (server_id,))

    async def get_event_game(self, server_id: int, game_key: str) -> Optional[aiosqlite.Row]:
        return await self._one("SELECT * FROM event_games WHERE server_id = ? AND game_key = ?", (server_id, game_key))

    async def add_game_play(self, server_id: int, game_key: str, name: str, day: str, plays: int = 1) -> None:
        await self._run(
            "INSERT INTO event_games (server_id, game_key, name, plays, last_played) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(server_id, game_key) DO UPDATE SET plays = MAX(0, plays + excluded.plays), "
            "last_played = CASE WHEN excluded.plays > 0 THEN excluded.last_played ELSE last_played END",
            (server_id, game_key, name, plays, day))

    async def rename_event_game(self, server_id: int, game_key: str, new_key: str, name: str) -> None:
        """Rename a game, or merge it into another (when `new_key` is already a game): plays add up and the
        tags of both are kept."""
        old = await self.get_event_game(server_id, game_key)
        if old is None:
            return
        if new_key == game_key:
            await self._run("UPDATE event_games SET name = ? WHERE server_id = ? AND game_key = ?",
                            (name, server_id, game_key))
            return
        other = await self.get_event_game(server_id, new_key)
        last = max(filter(None, [old["last_played"], other["last_played"] if other else None]), default=None)
        tags = join_tags(parse_tags(f'{other["tags"] if other else ""},{old["tags"]}'))
        await self.conn.execute(
            "INSERT INTO event_games (server_id, game_key, name, plays, last_played, tags) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(server_id, game_key) DO UPDATE SET plays = plays + excluded.plays, name = excluded.name, "
            "last_played = excluded.last_played, tags = excluded.tags",
            (server_id, new_key, name, old["plays"], last, tags))
        await self.conn.execute("DELETE FROM event_games WHERE server_id = ? AND game_key = ?", (server_id, game_key))
        await self.conn.commit()

    async def set_event_game_tags(self, server_id: int, game_key: str, tags: str) -> None:
        await self._run("UPDATE event_games SET tags = ? WHERE server_id = ? AND game_key = ?",
                        (tags, server_id, game_key))

    async def forget_event_game(self, server_id: int, game_key: str) -> int:
        return await self._count("DELETE FROM event_games WHERE server_id = ? AND game_key = ?", (server_id, game_key))




def _hours_ago(hours: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
