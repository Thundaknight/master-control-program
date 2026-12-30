"""Deleting a member's data on request, and a whole server's data some time after MCP leaves it. No Discord calls.

Every table is placed below or has a server_id column. tests/test_forget.py fails when a table or a member column is
added without being placed, so new data can't slip past a deletion request.
"""
from __future__ import annotations

from .raid import RUNNING

LEFT_DAYS = 30          # a server MCP left this long ago is deleted, so an accidental kick can be undone
DELETED = "a deleted member"

# Tables with no server_id, and the parent rows that tie them to a server (:s).
CHILDREN: dict[str, tuple[str, str]] = {
    "word_guesses": ("round_id", "SELECT id FROM word_rounds WHERE server_id = :s"),
    "word_solves": ("round_id", "SELECT id FROM word_rounds WHERE server_id = :s"),
    "diskcheck_guesses": ("round_id", "SELECT id FROM diskcheck_rounds WHERE server_id = :s"),
    "trivia_answers": ("round_id", "SELECT id FROM trivia_rounds WHERE server_id = :s"),
    "trivia_results": ("round_id", "SELECT id FROM trivia_rounds WHERE server_id = :s"),
    "recognizer_guesses": ("round_id", "SELECT id FROM recognizer_rounds WHERE server_id = :s"),
    "heist_stakes": ("heist_id", "SELECT id FROM heists WHERE server_id = :s"),
    "raid_typers": ("charge_id", "SELECT id FROM raid_charges WHERE raid_id IN (SELECT id FROM raids WHERE server_id = :s)"),
    "raid_scans": ("question_id", "SELECT id FROM raid_questions WHERE raid_id IN (SELECT id FROM raids WHERE server_id = :s)"),
    "raid_players": ("raid_id", "SELECT id FROM raids WHERE server_id = :s"),
    "raid_charges": ("raid_id", "SELECT id FROM raids WHERE server_id = :s"),
    "raid_questions": ("raid_id", "SELECT id FROM raids WHERE server_id = :s"),
    "raid_alerts": ("raid_id", "SELECT id FROM raids WHERE server_id = :s"),
    "event_reminders_sent": ("date_id", "SELECT id FROM event_dates WHERE server_id = :s"),
    "event_signups": ("date_id", "SELECT id FROM event_dates WHERE server_id = :s"),
    "event_suggestions": ("date_id", "SELECT id FROM event_dates WHERE server_id = :s"),
    "event_reminders": ("event_id", "SELECT id FROM events WHERE server_id = :s"),
    "event_posts": ("event_id", "SELECT id FROM events WHERE server_id = :s"),
}
# Shared by every server and holding nothing about members.
GLOBAL = frozenset({"ai_usage", "word_checks", "sqlite_sequence"})

# A member's own rows: (table, columns that name them). Child tables are limited to this server through CHILDREN.
MEMBER_ROWS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("raid_typers", ("user_id",)), ("raid_scans", ("user_id",)), ("raid_players", ("user_id",)),
    ("raid_charges", ("user_id",)), ("word_guesses", ("user_id",)), ("word_solves", ("user_id",)),
    ("diskcheck_guesses", ("user_id",)), ("trivia_answers", ("user_id",)), ("trivia_results", ("user_id",)),
    ("recognizer_guesses", ("user_id",)), ("heist_stakes", ("user_id",)), ("event_signups", ("user_id",)),
    ("event_suggestions", ("user_id",)), ("guess_log", ("user_id",)),
    ("recognizer_rounds", ("author_id",)),           # a quiz on their message goes, with its guesses
    ("members", ("user_id",)), ("daily_activity", ("user_id",)), ("stats_hourly", ("user_id",)),
    ("stats_emoji", ("user_id",)), ("voice_sessions", ("user_id",)), ("stream_starts", ("user_id",)),
    ("rank_changes", ("user_id",)), ("shard_ledger", ("user_id",)), ("shields", ("user_id",)),
    ("hint_buys", ("user_id",)), ("rename_blocks", ("user_id",)), ("renames", ("renamer_id", "target_id")),
    ("mutes", ("buyer_id", "target_id")), ("name_requests", ("requester_id", "target_id")),
    ("reward_requests", ("buyer_id", "target_id")),
)
# Other people's rows that mention them: the mention is cleared and the row kept.
MEMBER_REFS: tuple[tuple[str, str], ...] = (
    ("word_rounds", "winner_id"), ("glitches", "winner_id"), ("recognizer_rounds", "first_id"),
    ("raids", "finisher_id"), ("rank_changes", "actor_id"), ("events", "created_by"), ("event_dates", "delayed_by"),
    ("name_requests", "resolved_by"), ("reward_requests", "resolved_by"), ("raid_questions", "solved_by"),
    ("raid_alerts", "blocked_by"),
)
# Kept on purpose: the audit log is the security record and expires by itself (auditlog.py), and an opt-out keeps
# their messages out of Recognizer Patrol.
KEPT: tuple[tuple[str, str], ...] = (("audit_log", "actor_id"), ("recognizer_optout", "user_id"))
# shard_ledger reasons on other members' rows that carry their id.
LEDGER_REASONS = ("gift to {uid}", "gift from {uid}", "rename {uid}", "mute {uid}")

_RAID = "SELECT id FROM raids WHERE server_id = :s AND status IN ({})".format(", ".join(f"'{s}'" for s in RUNNING))
# Something still running would break, or pay twice, without their rows. (query, why), :s server, :u member, :now.
BUSY: tuple[tuple[str, str], ...] = (
    ("SELECT 1 FROM renames WHERE server_id = :s AND ended_at IS NULL AND (renamer_id = :u OR target_id = :u)",
     "a rename they're part of is still running. End it under Settings, Rewards, Rename."),
    ("SELECT 1 FROM mutes WHERE server_id = :s AND lifted_at IS NULL AND ends_at > :now AND (buyer_id = :u OR target_id = :u)",
     "a mute they're part of hasn't ended yet."),
    ("SELECT 1 FROM name_requests WHERE server_id = :s AND status = 'open' AND (requester_id = :u OR target_id = :u)",
     "a name change request about them is waiting for an admin."),
    ("SELECT 1 FROM reward_requests WHERE server_id = :s AND status = 'open' AND (buyer_id = :u OR target_id = :u)",
     "a reward request about them is waiting for an admin."),
    ("SELECT 1 FROM word_rounds r WHERE r.server_id = :s AND r.closed = 0 AND (r.winner_id = :u"
     " OR EXISTS (SELECT 1 FROM word_guesses g WHERE g.round_id = r.id AND g.user_id = :u)"
     " OR EXISTS (SELECT 1 FROM word_solves g WHERE g.round_id = r.id AND g.user_id = :u))",
     "they're in a Decrypt the Grid round that's still open."),
    ("SELECT 1 FROM diskcheck_guesses WHERE user_id = :u AND round_id IN "
     "(SELECT id FROM diskcheck_rounds WHERE server_id = :s AND closed = 0)",
     "they're in a Disc Check round that's still open."),
    ("SELECT 1 FROM trivia_answers WHERE user_id = :u AND round_id IN "
     "(SELECT id FROM trivia_rounds WHERE server_id = :s AND closed = 0)",
     "they're in a Grid Trivia round that's still open."),
    ("SELECT 1 FROM recognizer_rounds r WHERE r.server_id = :s AND r.closed = 0 AND (r.author_id = :u OR r.first_id = :u"
     " OR EXISTS (SELECT 1 FROM recognizer_guesses g WHERE g.round_id = r.id AND g.user_id = :u))",
     "they're in a Recognizer Patrol quiz that's still open."),
    ("SELECT 1 FROM glitches WHERE server_id = :s AND ended = 0 AND winner_id = :u",
     "they caught a glitch that's still being paid out."),
    ("SELECT 1 FROM heist_stakes WHERE user_id = :u AND heist_id IN "
     "(SELECT id FROM heists WHERE server_id = :s AND status = 'open')",
     "they have a stake in a Data Heist vault that's still open."),
    (f"SELECT 1 FROM raid_players WHERE user_id = :u AND raid_id IN ({_RAID}) UNION ALL "
     f"SELECT 1 FROM raid_charges WHERE user_id = :u AND raid_id IN ({_RAID})",
     "they're in a Firewall Breach raid that's still running."),
)


def where_member(table: str, columns: tuple[str, ...]) -> str:
    """The WHERE clause for a member's own rows in one table."""
    who = " OR ".join(f"{c} = :u" for c in columns)
    if table in CHILDREN:
        column, parents = CHILDREN[table]
        return f"({who}) AND {column} IN ({parents})"
    return f"server_id = :s AND ({who})"


def where_server(table: str) -> str:
    column, parents = CHILDREN[table]
    return f"{column} IN ({parents})"
