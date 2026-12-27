"""Gemini token usage: parsing, recording from gemini_text, the database sums and Audit > AI Usage."""
import asyncio
from datetime import datetime, timezone

import pytest

from mcpbot import aiusage, telemetry
from mcpbot.db import Database

from .fakes import SERVER
from .test_web import client_for


def run(coro):
    return asyncio.run(coro)


def test_parse_usage_reads_gemini_counts_and_fills_the_total():
    data = {"usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30, "thoughtsTokenCount": 10,
                              "totalTokenCount": 160}}
    assert aiusage.parse_usage(data) == {"prompt_tokens": 120, "output_tokens": 30, "thoughts_tokens": 10,
                                         "total_tokens": 160}
    assert aiusage.parse_usage({"usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": "7"}})["total_tokens"] == 12
    assert aiusage.parse_usage(None) == {"prompt_tokens": 0, "output_tokens": 0, "thoughts_tokens": 0, "total_tokens": 0}
    assert aiusage.parse_usage({"usageMetadata": {"promptTokenCount": "bad"}})["prompt_tokens"] == 0


def test_short_token_counts():
    assert [aiusage.tokens(n) for n in (0, 950, 1234, 12_400, 3_100_000)] == ["0", "950", "1.2K", "12K", "3.1M"]


def test_record_passes_counts_and_feature_and_never_raises():
    seen = []

    async def recorder(**row):
        seen.append(row)

    async def broken(**row):
        raise RuntimeError("disk full")

    async def go():
        aiusage.set_recorder(recorder)
        await aiusage.record("Telemetry", "gemini-x", {"usageMetadata": {"totalTokenCount": 9}})
        await aiusage.record("Decrypt word", "gemini-x", ok=False)
        aiusage.set_recorder(broken)
        await aiusage.record("Status", "gemini-x")            # logged and swallowed
        aiusage.set_recorder(None)

    run(go())
    assert seen[0]["feature"] == "Telemetry quips" and seen[0]["total_tokens"] == 9 and seen[0]["ok"]
    assert seen[1]["feature"] == "Decrypt word" and not seen[1]["ok"] and seen[1]["total_tokens"] == 0


class FakeResp:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._data


class FakeSession:
    """Answers each post with the next (status, data); the last one repeats."""
    def __init__(self, status, data, *more):
        self.replies = [(status, data), *more]
        self.headers = None
        self.posts = 0

    def post(self, url, json=None, headers=None):
        self.headers = headers
        status, data = self.replies[min(self.posts, len(self.replies) - 1)]
        self.posts += 1
        return FakeResp(status, data)


def test_gemini_text_logs_usage_and_failures(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test")
    seen = []

    async def recorder(**row):
        seen.append(row)

    reply = {"candidates": [{"content": {"parts": [{"text": "hi"}]}}],
             "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 2, "totalTokenCount": 42}}

    async def go():
        aiusage.set_recorder(recorder)
        try:
            ok = await telemetry.gemini_text("p", server_id=SERVER, session=FakeSession(200, reply), label="Grid Trivia")
            bad = await telemetry.gemini_text("p", server_id=SERVER, session=FakeSession(400, {}), label="Rename check")
        finally:
            aiusage.set_recorder(None)
        return ok, bad

    ok, bad = run(go())
    assert ok == "hi" and bad is None
    assert seen[0] == {"feature": "Grid Trivia", "model": "gemini-test", "ok": True, "prompt_tokens": 40,
                       "output_tokens": 2, "thoughts_tokens": 0, "total_tokens": 42}
    assert seen[1]["feature"] == "Rename check" and seen[1]["ok"] is False


def test_gemini_text_tries_again_when_gemini_is_busy(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    reply = {"candidates": [{"content": {"parts": [{"text": "word"}]}}]}
    seen = []

    async def recorder(**row):
        seen.append(row["ok"])

    async def go():
        aiusage.set_recorder(recorder)
        try:
            busy = FakeSession(503, {}, (503, {}), (200, reply))
            ok = await telemetry.gemini_text("p", server_id=SERVER, session=busy, label="Decrypt word", retry_delays=(0, 0))
            down = FakeSession(503, {})
            gone = await telemetry.gemini_text("p", server_id=SERVER, session=down, label="Decrypt word", retry_delays=(0, 0))
            refused = FakeSession(400, {}, (200, reply))
            bad = await telemetry.gemini_text("p", server_id=SERVER, session=refused, label="Rename check", retry_delays=(0, 0))
        finally:
            aiusage.set_recorder(None)
        return ok, busy.posts, gone, down.posts, bad, refused.posts

    ok, busy_posts, gone, down_posts, bad, refused_posts = run(go())
    assert ok == "word" and busy_posts == 3          # two 503s, then the word
    assert gone is None and down_posts == 3          # three tries, then the word list takes over
    assert bad is None and refused_posts == 1        # a 400 won't fix itself: no second try
    assert seen == [False, False, True, False, False, False, False]


def test_database_sums_by_pacific_day_hour_and_feature():
    async def go():
        db = await Database.open(":memory:")
        # 2026-12-18 03:30 UTC is 8:30 PM on Dec 17 in BC (fixed UTC-7).
        await db.add_ai_usage("Grid Trivia", "m", prompt_tokens=100, output_tokens=50, total_tokens=150,
                              when=datetime(2026, 12, 18, 3, 30, tzinfo=timezone.utc))
        await db.add_ai_usage("Grid Trivia", "m", ok=False, when=datetime(2026, 12, 18, 20, 0, tzinfo=timezone.utc))
        await db.add_ai_usage("Bot status", "m", total_tokens=30, when=datetime(2026, 12, 18, 20, 5, tzinfo=timezone.utc))
        total = (await db.ai_usage_by("2026-12-01", "2026-12-31"))[0]
        days = {r["day"]: r["total_tokens"] for r in await db.ai_usage_by("2026-12-01", "2026-12-31", "day")}
        hours = {r["hour"]: r["calls"] for r in await db.ai_usage_by("2026-12-01", "2026-12-31", "hour")}
        feats = aiusage.by_feature(await db.ai_usage_by("2026-12-01", "2026-12-31", "feature"))
        first = await db.ai_usage_first_day()
        with pytest.raises(ValueError):
            await db.ai_usage_by("a", "b", "feature; DROP TABLE ai_usage")
        await db.close()
        return total, days, hours, feats, first

    total, days, hours, feats, first = run(go())
    assert total["calls"] == 3 and total["failed"] == 1 and total["total_tokens"] == 180
    assert days == {"2026-12-17": 150, "2026-12-18": 30} and first == "2026-12-17"
    assert hours == {20: 1, 13: 2}
    assert list(feats) == ["Grid Trivia", "Bot status"] and feats["Grid Trivia"]["calls"] == 2


def test_audit_has_logs_and_ai_usage_sub_tabs(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")

    async def go():
        bot, guild, client, _ = await client_for()
        await bot.db.add_ai_usage("Decrypt word", "gemini-test", prompt_tokens=900, output_tokens=100,
                                  total_tokens=1000)
        await bot.db.add_ai_usage("Telemetry quips", "gemini-test", total_tokens=250)
        logs = await (await client.get(f"/s/{guild.id}/audit")).text()
        page = await (await client.get(f"/s/{guild.id}/audit_ai?r=7")).text()
        await client.close()
        await bot.db.close()
        return logs, page

    logs, page = run(go())
    assert ">Audit</a>" in logs and ">Logs</a>" in logs and ">AI Usage</a>" in logs and "Audit log</a>" not in logs
    assert "1.2K tokens over 2 Gemini calls, last 7 days" in page
    assert "Decrypt word" in page and "Telemetry quips" in page and "gemini-test" in page
    assert 'aria-label="Tokens per day"' in page and 'aria-label="Tokens by hour"' in page and "data-heat" in page
    assert 'id="aidays"' in page and 'class="qtip' in page


# ---- audit log tags, retention, log ins and search ---------------------------------------
from datetime import timedelta  # noqa: E402

from mcpbot import auditlog  # noqa: E402


def test_audit_actions_get_tags_that_set_how_long_they_are_kept():
    cases = {"Web log in": "security", "Admin role": "security", "Audit channel": "security",
             "Settings changed: settings": "security", "Rank 3": "ranks", "Upkeep hold": "ranks", "Sync run": "ranks",
             "Cipher Shards adjusted": "energy", "Energy weights changed": "energy", "Excluded from Energy": "energy",
             "Settings changed: game": "settings", "Mute reward": "settings", "Telemetry channel": "settings",
             "Decrypt the Grid started by hand": "games", "Rename": "rewards", "Decrypt hint bought": "rewards",
             "Event created": "events", "Something new": "other"}
    assert {a: auditlog.tag_for(a) for a in cases} == cases
    assert auditlog.keep_days("security") == 180 and auditlog.keep_days("settings") == 90
    assert auditlog.keep_days("nonsense") == 90


def test_prune_keeps_admin_entries_twice_as_long_and_tags_old_rows():
    async def go():
        db = await Database.open(":memory:")
        now = datetime.now(timezone.utc)

        async def add(action, days_ago, tag=None):
            await db.add_audit(5, 1, action)
            when = (now - timedelta(days=days_ago)).isoformat(timespec="seconds")
            sql = "UPDATE audit_log SET created_at = ?" + (", tag = ?" if tag is not None else "") + \
                  " WHERE id = (SELECT MAX(id) FROM audit_log)"
            await db._run(sql, (when, tag) if tag is not None else (when,))

        await add("Settings changed: game", 100)        # 90-day tag, too old
        await add("Settings changed: game", 30)
        await add("Admin role", 100)                     # 180-day tag, kept
        await add("Admin role", 200)                     # too old
        await add("Something new", 100)                  # other: 90 days
        await add("Rank 4", 120, tag="")                 # written before tags: tagged on open
        await db._tag_audit()
        await db.add_ai_usage("Status", total_tokens=5, when=now - timedelta(days=400))
        await db.add_ai_usage("Status", total_tokens=5, when=now)
        gone = await db.prune_audit()
        left = [r["action"] for r in await db.audit_page(5, 50)]
        ai = (await db.ai_usage_by("2000-01-01", "2100-01-01"))[0]["calls"]
        await db.close()
        return gone, left, ai

    gone, left, ai = run(go())
    assert gone == 3 and sorted(left) == ["Admin role", "Rank 4", "Settings changed: game"] and ai == 1


def test_logs_page_filters_by_tag_and_searches_text_and_names():
    async def go():
        bot, guild, client, _ = await client_for()
        boss = guild.get_member(1)
        boss.display_name = boss.name = "Boss"
        await bot.db.add_audit(guild.id, 1, "Admin role", "MCP Admins")
        await bot.db.add_audit(guild.id, 2, "Rename", "Neo", "100% legit_name")
        await bot.db.add_audit(guild.id, None, "Event created", "Movie night")
        await w_app(bot).log_login(1, "Boss")
        await w_app(bot).log_login(2, "Member")
        base = f"/s/{guild.id}/audit"
        pages = {k: await (await client.get(base + q)).text() for k, q in
                 (("all", ""), ("sec", "?tag=security"), ("q", "?q=movie"), ("name", "?q=boss"),
                  ("pct", "?q=%25"), ("none", "?q=nothing-here"))}
        await client.close()
        await bot.db.close()
        return pages

    from mcpbot import web as w

    def w_app(bot):
        return w.WebApp(bot, w.WebConfig("http://localhost", "1", "s", "x" * 40))

    pages = run(go())
    assert "Movie night" in pages["all"] and 'class="chip on"' in pages["all"] and "Kept 180 days" in pages["all"]
    assert "Admin role" in pages["sec"] and "Web log in" in pages["sec"] and "Movie night" not in pages["sec"]
    assert "Web log in refused (not an admin)" in pages["sec"]
    assert "Movie night" in pages["q"] and "MCP Admins" not in pages["q"]
    assert "MCP Admins" in pages["name"] and "Neo" not in pages["name"]   # matched by the member's name
    assert "Neo" in pages["pct"] and "Movie night" not in pages["pct"]   # % is literal, not a wildcard
    assert "Nothing matches." in pages["none"]
