"""Gemini token usage: parsing, recording from gemini_text, the database sums and Audit > AI Usage."""
import asyncio
from datetime import datetime, timezone

import pytest

from mcpbot import aiusage, telemetry
from mcpbot.db import Database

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
    def __init__(self, status, data):
        self.resp = FakeResp(status, data)
        self.headers = None

    def post(self, url, json=None, headers=None):
        self.headers = headers
        return self.resp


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
            ok = await telemetry.gemini_text("p", session=FakeSession(200, reply), label="Grid Trivia")
            bad = await telemetry.gemini_text("p", session=FakeSession(429, {}), label="Rename check")
        finally:
            aiusage.set_recorder(None)
        return ok, bad

    ok, bad = run(go())
    assert ok == "hi" and bad is None
    assert seen[0] == {"feature": "Grid Trivia", "model": "gemini-test", "ok": True, "prompt_tokens": 40,
                       "output_tokens": 2, "thoughts_tokens": 0, "total_tokens": 42}
    assert seen[1]["feature"] == "Rename check" and seen[1]["ok"] is False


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
