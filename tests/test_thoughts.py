"""MCP's status thought: the rules, the daily pick, Gemini fallback, the fixed message and the admin page."""
import json
from datetime import date, datetime, timedelta, timezone

from mcpbot import thoughts
from mcpbot.cogs import status as status_cog
from tests.fakes import FakeGuild, make_bot, run
from tests.test_web import client_for

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)      # 1 PM Pacific


def test_twenty_builtin_thoughts_fit_discord():
    assert len(thoughts.BUILTIN) == 20 == len(set(thoughts.BUILTIN))
    assert all(len(t) <= thoughts.MAX_LEN for t in thoughts.BUILTIN)
    assert thoughts.BUILTIN[:5] == ("End of line... for now.", "Counting Energy. Judging quietly.",
                                    "Who left a light cycle in the voice channel?", "The Grid remembers every message.",
                                    "Cipher Shards don't decrypt themselves.")


def test_edit_box_round_trip():
    assert thoughts.store_lines(thoughts.parse_lines("\n".join(thoughts.BUILTIN))) is None
    assert thoughts.store_lines(thoughts.parse_lines("  ")) is None
    stored = thoughts.store_lines(thoughts.parse_lines("One  thought\n\nTwo\nOne thought\n"))
    assert stored == "One thought\nTwo" and thoughts.fallbacks(stored) == ["One thought", "Two"]
    assert thoughts.fallbacks(None) == list(thoughts.BUILTIN)
    try:
        thoughts.parse_lines("x" * 129)
        raise AssertionError("too long")
    except ValueError:
        pass


def test_fallback_is_steady_for_the_day_and_skips_yesterday():
    lines = ["a", "b"]
    day = date(2026, 12, 16)
    assert thoughts.pick_fallback(lines, day) == thoughts.pick_fallback(lines, day)
    assert all(thoughts.pick_fallback(lines, day + timedelta(n), avoid="a") == "b" for n in range(10))


def test_gemini_reply_is_checked_and_prompt_has_no_members():
    assert thoughts.clean_reply(json.dumps({"thought": '"Rerouting power to the lounge."'})) == \
        "Rerouting power to the lounge."
    for bad in (None, "", json.dumps({"thought": "x" * 80}), json.dumps({"thought": "Hi @everyone"}),
                json.dumps({"thought": "see https://x.y"}), json.dumps({"nope": 1})):
        assert thoughts.clean_reply(bad) is None, bad
    prompt = thoughts.prompt_for(thoughts.BUILTIN, ["Old one"])
    assert "Old one" in prompt and "Cipher Shards" in prompt and "JSON" in prompt


def test_fixed_message_and_until():
    assert thoughts.fixed_active("Down for upgrades", None, NOW)
    assert not thoughts.fixed_active("  ", None, NOW)
    assert thoughts.fixed_active("Hi", (NOW + timedelta(hours=1)).isoformat(), NOW)
    assert not thoughts.fixed_active("Hi", (NOW - timedelta(seconds=1)).isoformat(), NOW)
    assert thoughts.parse_until("forever", NOW) is None
    stored = thoughts.parse_until("2026-12-20T18:00", NOW)
    assert stored == "2026-12-21T01:00:00+00:00"             # 6 PM Pacific is UTC-7
    assert thoughts.local_input(stored) == "2026-12-20T18:00"
    for bad in ("", "soon", "2026-12-01T09:00"):
        try:
            thoughts.parse_until(bad, NOW)
            raise AssertionError(bad)
        except ValueError:
            pass


class Presence:
    def __init__(self):
        self.calls = []

    async def change_presence(self, activity=None):
        self.calls.append(activity.name if activity else None)


async def status_bot():
    bot = await make_bot()
    guild = FakeGuild()
    bot.guilds = [guild]
    presence = Presence()
    bot.change_presence = presence.change_presence
    return bot, guild, presence, status_cog.BotStatus(bot)


def test_tick_picks_once_a_day_and_falls_back_without_gemini(monkeypatch):
    async def go():
        bot, guild, presence, cog = await status_bot()
        asked = []

        async def no_gemini(prompt, **kw):
            asked.append(prompt)
            return None
        monkeypatch.setattr(status_cog, "gemini_text", no_gemini)
        assert await cog.tick(NOW) is None and presence.calls == [None]     # off: nothing shown
        await bot.db.set_setting(guild.id, "status_enabled", 1)
        await bot.db.set_setting(guild.id, "status_fallbacks", "Only one")
        assert await cog.tick(NOW) == "Only one" and len(asked) == 1
        assert await cog.tick(NOW + timedelta(minutes=5)) == "Only one" and len(asked) == 1
        assert presence.calls == [None, "Only one"]                         # unchanged: not sent again
        s = await bot.db.get_settings(guild.id)
        assert (s["status_today"], s["status_day"]) == ("Only one", "2026-12-16")
        await bot.db.close()
    run(go())


def test_gemini_thought_and_fixed_message_until_it_ends(monkeypatch):
    async def go():
        bot, guild, presence, cog = await status_bot()

        async def gemini(prompt, **kw):
            return json.dumps({"thought": "Overclocking the lounge."})
        monkeypatch.setattr(status_cog, "gemini_text", gemini)
        await bot.db.set_setting(guild.id, "status_enabled", 1)
        await bot.db.set_setting(guild.id, "status_fixed", "Maintenance tonight")
        await bot.db.set_setting(guild.id, "status_fixed_until", (NOW + timedelta(hours=2)).isoformat())
        assert await cog.tick(NOW) == "Maintenance tonight"
        assert await cog.tick(NOW + timedelta(hours=3)) == "Overclocking the lounge."
        s = await bot.db.get_settings(guild.id)
        assert s["status_fixed"] is None and s["status_fixed_until"] is None
        await bot.db.set_setting(guild.id, "status_fixed", "Forever line")
        assert await cog.tick(NOW + timedelta(days=30)) == "Forever line"
        await bot.db.close()
    run(go())


def test_status_page_saves_thoughts_and_fixed_message():
    async def go():
        bot, guild, client, csrf = await client_for()
        page = await (await client.get(f"/s/{guild.id}/status")).text()
        assert "Preview in the member list" in page and "Who left a light cycle" in page
        resp = await client.post(f"/s/{guild.id}/save/status", data={
            "csrf": csrf, "status_enabled": "1", "status_ai": "", "status_fallbacks": "Alpha\nBeta"},
            allow_redirects=False)
        assert "msg=" in resp.headers["Location"]
        s = await bot.db.get_settings(guild.id)
        assert (s["status_enabled"], s["status_ai"], s["status_fallbacks"]) == (1, 0, "Alpha\nBeta")
        resp = await client.post(f"/s/{guild.id}/save/status_fixed", data={
            "csrf": csrf, "status_fixed": "Back soon", "status_fixed_until": ""}, allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        resp = await client.post(f"/s/{guild.id}/save/status_fixed", data={
            "csrf": csrf, "status_fixed": "Back soon", "status_fixed_until": "2099-01-01T09:00"},
            allow_redirects=False)
        s = await bot.db.get_settings(guild.id)
        assert s["status_fixed"] == "Back soon"
        assert thoughts.local_input(s["status_fixed_until"]) == "2099-01-01T09:00"
        await client.post(f"/s/{guild.id}/save/status_fixed", data={
            "csrf": csrf, "status_fixed": "Back soon", "status_fixed_until_forever": "1"}, allow_redirects=False)
        assert (await bot.db.get_settings(guild.id))["status_fixed_until"] is None
        page = await (await client.get(f"/s/{guild.id}/status")).text()
        assert "fixed message forever" in page and "Back soon" in page
        await client.close()
        await bot.db.close()
    run(go())


def test_prompt_names_the_server_from_discord():
    assert "Discord server called Neon Harbor." in thoughts.prompt_for(thoughts.BUILTIN, [], "Neon Harbor")
    assert "Discord server. Members" in thoughts.prompt_for(thoughts.BUILTIN, [])
