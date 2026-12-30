"""Admin web page: signing, access, CSRF, and that every tab renders and saves."""
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
from aiohttp.test_utils import TestClient, TestServer

from mcpbot import grid
from mcpbot import rewards as rewards_rules
from mcpbot import web as w
from tests.fakes import FakeChannel, FakeRole, make_bot, mapped_guild, run

SECRET = "x" * 40


def test_sign_round_trip_and_tamper():
    token = w.sign(SECRET, {"uid": 5, "exp": time.time() + 60})
    assert w.unsign(SECRET, token)["uid"] == 5
    assert w.unsign("y" * 40, token) is None
    assert w.unsign(SECRET, token[:-2] + "aa") is None
    assert w.unsign(SECRET, w.sign(SECRET, {"uid": 5, "exp": time.time() - 1})) is None


def test_config_needs_everything(monkeypatch):
    for name in w.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    assert w.WebConfig.from_env() is None
    monkeypatch.setenv("WEB_BASE_URL", "https://bot.example.com/")
    monkeypatch.setenv("DISCORD_CLIENT_ID", "1")
    monkeypatch.setenv("DISCORD_CLIENT_SECRET", "s")
    monkeypatch.setenv("WEB_SESSION_SECRET", "short")
    assert w.WebConfig.from_env() is None
    monkeypatch.setenv("WEB_SESSION_SECRET", SECRET)
    cfg = w.WebConfig.from_env()
    assert cfg.redirect_uri == "https://bot.example.com/callback" and cfg.secure


class Chan(FakeChannel):
    type = discord.ChannelType.text
    position = 0


def web_guild(guild):
    guild.name = "Example Server"
    for r in guild.roles.values():
        r.position, r.is_default = r.id - 1000, (lambda: False)
    guild.text_channels = [guild.add_channel(Chan(50, "general")), guild.add_channel(Chan(51, "audit"))]
    guild.me.guild_permissions.manage_nicknames = True
    guild.me.guild_permissions.mute_members = True
    guild.me.top_role = SimpleNamespace(position=100)
    for m in guild.members:
        m.name = m.display_name
    return guild


async def client_for(admin=True):
    bot = await make_bot()
    guild = web_guild(await mapped_guild(bot))
    boss = guild.add_member(1)
    boss.guild_permissions = SimpleNamespace(administrator=admin, manage_roles=True)
    guild.add_member(2)
    bot.get_cog = lambda name: None
    app = w.WebApp(bot, w.WebConfig("http://localhost", "1", "s", SECRET))
    client = TestClient(TestServer(app.app))
    await client.start_server()
    session = {"uid": 1, "name": "Boss", "exp": int(time.time()) + 600}
    client.session.cookie_jar.update_cookies({w.SESSION_COOKIE: w.sign(SECRET, session)})
    return bot, guild, client, w.csrf_token(SECRET, session)


def patch_roles(guild):
    # FakeGuild keeps roles in a dict; the page iterates guild.roles like discord.py's list.
    guild.roles = _RoleDict(guild.roles)


class _RoleDict(dict):
    def __iter__(self):
        return iter(self.values())

    def get(self, key, default=None):
        return super().get(key, default)


def test_tabs_render_and_saving_needs_csrf():
    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        for tab, _ in w.TABS:
            resp = await client.get(f"/s/{guild.id}/{tab}")
            assert resp.status == 200, (tab, await resp.text())
            assert "Example Server" in await resp.text()
        resp = await client.post(f"/s/{guild.id}/save/game", data={"game_enabled": "1", "game_channel_id": "50"},
                                 allow_redirects=False)
        assert resp.status == 403
        resp = await client.post(f"/s/{guild.id}/save/game",
                                 data={"csrf": csrf, "game_enabled": "1", "game_channel_id": "50", "streak_reward": "10",
                                       "decrypt_late_shards": "1", "decrypt_late_energy_pct": "50",
                                       "decrypt_hint_mode": "spread", "decrypt_extra_pct": "50", "streak_needs": "any"},
                                 allow_redirects=False)
        assert resp.status == 302 and "msg=" in resp.headers["Location"]
        s = await bot.db.get_settings(guild.id)
        assert s["game_enabled"] == 1 and s["game_channel_id"] == 50
        glitch = {"csrf": csrf, "glitch_enabled": "1", "glitch_per_day": "3", "glitch_max_per_day": "5",
                  "glitch_start_hour": "20",
                  "glitch_end_hour": "9", "glitch_min_reward": "3", "glitch_max_reward": "8", "glitch_minutes": "10"}
        resp = await client.post(f"/s/{guild.id}/save/glitch", data=glitch, allow_redirects=False)
        assert "err=" in resp.headers["Location"] and "latest%20hour" in resp.headers["Location"]
        saved = await bot.db.get_settings(guild.id)
        assert saved["glitch_per_day"] == 3 and saved["glitch_max_per_day"] == 5
        resp = await client.post(f"/s/{guild.id}/flag", data={"csrf": csrf, "flag": "glitch_spawn", "channel_id": "50",
                                                              "value": "1", "tab": "glitch"}, allow_redirects=False)
        assert resp.status == 302 and await bot.db.channels_flagged(guild.id, "glitch_spawn") == {50}
        resp = await client.get(f"/s/{guild.id}/glitch")
        assert "Channels glitches can appear in" in await resp.text()
        trivia = {"csrf": csrf, "trivia_enabled": "1", "trivia_channel_id": "50", "trivia_days_0": "1",
                  "trivia_days_4": "1", "trivia_hour": "15", "trivia_questions": "5", "trivia_seconds": "20",
                  "trivia_reward": "2", "trivia_perfect_bonus": "5"}
        resp = await client.post(f"/s/{guild.id}/save/trivia", data=trivia, allow_redirects=False)
        assert "msg=" in resp.headers["Location"]
        assert (await bot.db.get_settings(guild.id))["trivia_days"] == "0,4"
        resp = await client.get(f"/s/{guild.id}/trivia")
        page = await resp.text()
        assert "Days: Mon, Fri" in page and 'name="trivia_days_4" value="1" checked' in page
        # On/off settings are toggle switches; multi-pick boxes like the weekdays stay plain checkboxes.
        assert '<label class="switch"><input type="checkbox" name="trivia_enabled" value="1" checked> On</label>' in page
        assert '<label><input type="checkbox" name="trivia_days_4"' in page
        resp = await client.post(f"/s/{guild.id}/save/trivia", data={**trivia, "trivia_days_0": "", "trivia_days_4": ""},
                                 allow_redirects=False)
        assert "No%20days" in resp.headers["Location"]
        resp = await client.post(f"/s/{guild.id}/save/telemetry", data={"csrf": csrf, "report_thresholds": "5,4,3,2"},
                                 allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        resp = await client.post(f"/s/{guild.id}/member", data={"csrf": csrf, "user_id": "2", "action": "shards",
                                                               "value": "30"}, allow_redirects=False)
        assert (await bot.db.get_member(guild.id, 2))["cipher_shards"] == 30
        resp = await client.post(f"/s/{guild.id}/word", data={"csrf": csrf, "action": "add", "word": "Neon",
                                                             "clue": "Glowing gas"}, allow_redirects=False)
        assert [r["word"] for r in await bot.db.list_words(guild.id)] == ["NEON"]
        resp = await client.post(f"/s/{guild.id}/word", data={"csrf": csrf, "action": "add", "word": "Caldron"},
                                 allow_redirects=False)
        assert "CAULDRON" in resp.headers["Location"] and await bot.db.in_word_list(guild.id, "CAULDRON")
        await bot.db.remove_word(guild.id, "CAULDRON")
        await bot.db.add_watch(guild.id, 50, "messages")
        await bot.db.add_watch(guild.id, 50, "images")
        page = await (await client.get(f"/s/{guild.id}/telemetry")).text()
        assert page.count('id="watch50"') == 1 and "<summary>Images, Messages</summary>" in page
        await client.post(f"/s/{guild.id}/watch", data=[("csrf", csrf), ("action", "change"), ("target", "50"),
                                                        ("target_id", "51"), ("kind", "images"), ("kind", "videos"),
                                                        ("kind", "messages"), ("kind", "voice")], allow_redirects=False)
        assert [(r["target_id"], r["kind"]) for r in await bot.db.list_watches(guild.id)] == [(51, "all")]
        page = await (await client.get(f"/s/{guild.id}/telemetry")).text()
        assert "<summary>All (images, videos, messages, voice)</summary>" in page
        await client.post(f"/s/{guild.id}/watch", data=[("csrf", csrf), ("action", "change"), ("target", "51"),
                                                        ("target_id", "51"), ("kind", "voice"), ("kind", "images")],
                          allow_redirects=False)
        assert sorted(r["kind"] for r in await bot.db.list_watches(guild.id)) == ["images", "voice"]
        resp = await client.post(f"/s/{guild.id}/watch", data={"csrf": csrf, "action": "change", "target": "51",
                                                               "target_id": "51"}, allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        resp = await client.post(f"/s/{guild.id}/watch", data={"csrf": csrf, "action": "add", "target_id": "51",
                                                               "kind": "messages"}, allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        await client.post(f"/s/{guild.id}/watch", data={"csrf": csrf, "action": "remove", "target": "51"},
                          allow_redirects=False)
        assert await bot.db.list_watches(guild.id) == []
        await client.close()
        await bot.db.close()
    run(go())


def test_non_admin_is_turned_away():
    async def go():
        bot, guild, client, csrf = await client_for(admin=False)
        resp = await client.get("/")
        assert "Access denied" in await resp.text()
        resp = await client.get(f"/s/{guild.id}/dashboard")
        assert resp.status == 403
        await client.close()
        await bot.db.close()
    run(go())


def test_welcome_preview_names_channels_and_server_pages():
    guild = SimpleNamespace(name="Example Server", channels=[SimpleNamespace(name="rules", id=77)])
    text = w.welcome_preview(guild, "Hi {user}, read {channel:Rules} and {channel:Channels & Roles} in {server}.")
    assert text == "Hi @NewMember, read #rules and Channels & Roles in Example Server."


def test_channel_labels_show_ids_kinds_and_sidebar_order():
    def ch(id, name, kind, pos, cat=None):
        return SimpleNamespace(id=id, name=name, type=kind, position=pos, category_id=cat,
                               flags=SimpleNamespace(value=0), guild=None)
    g = SimpleNamespace(channels=[
        ch(3, "Community", discord.ChannelType.category, 0),
        ch(5, "art-forum", discord.ChannelType.forum, 1, 3),
        ch(4, "general", discord.ChannelType.text, 0, 3),
        ch(9, "rules", discord.ChannelType.text, 0),
        ch(6, "Lounge", discord.ChannelType.voice, 2, 3),
    ])
    labels = [label for _, label in w.any_channels(g)]
    assert labels[0] == "# rules (9)"
    assert labels[1] == "📁 Community (3)"
    assert labels[2].endswith("# general (4)") and labels[3].endswith("💬 art-forum (5)")
    assert [i for i, _ in w.text_channels(g)] == [9, 4, 6]


def test_game_preview_draws_the_round_embed():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)
    rnd = w.sample_round(now)
    out = w.embed_html(w.round_embed(rnd, now), None, ("🔐 Transmit guess",), now=now)
    assert "Decrypt the Grid" in out and "Transmit guess" in out and "<pre>" in out
    assert "<t:" not in out and "**" not in out and "CIRCUIT" not in out
    assert "<strong>Transmit guess</strong>" in out


def test_every_game_page_has_a_preview_of_its_post():
    async def go():
        bot, guild, client, csrf = await client_for()
        await bot.db.set_setting(guild.id, "trivia_channel_id", 51)
        expect = {"game": ("Decrypt the Grid", "Transmit guess"), "glitch": ("Glitch detected", "Capture"),
                  "surge": ("Energy Surge", "Cipher Shards each"), "heist": ("Data Heist", "Add Ciphers"),
                  "recognizer": ("Recognizer Patrol", "Who sent it?"), "trivia": ("Grid Trivia", "Start trivia")}
        for tab, words in expect.items():
            page = await (await client.get(f"/s/{guild.id}/{tab}")).text()
            assert "Preview in" in page and 'class="embed"' in page, tab
            for word in words:
                assert word in page, (tab, word)
            drawn = page.split('class="postedit"')[0]      # the Edit text box holds the raw text, on purpose
            assert "<t:" not in drawn and "**" not in drawn, tab
            assert 'class="postedit"' in page and "Save text" in page, tab
        page = await (await client.get(f"/s/{guild.id}/trivia")).text()
        assert "Preview in #audit" in page and "0 players •" in page
        page = await (await client.get(f"/s/{guild.id}/recognizer")).text()
        assert "<blockquote>" in page and 'class="dselect"' in page
        await client.close()
    run(go())


def test_discord_markdown_quotes():
    out = w.discord_markdown("Who?\n\n> line one\n> line <two>\nafter")
    assert out == "Who?<br><br><blockquote>line one<br>line &lt;two&gt;</blockquote>after"


def test_game_has_settings_and_plays_views():
    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        await bot.db.seed_words(guild.id, [("NEON", "Glowing gas")])
        settings = await (await client.get(f"/s/{guild.id}/game")).text()
        assert "Preview in" in settings and "Word list" not in settings
        plays = await (await client.get(f"/s/{guild.id}/game?view=plays")).text()
        assert "Word list (1)" in plays and "Recent rounds" in plays and "Preview in" not in plays
        assert "this list is the fallback" in plays and "Gemini words" in settings
        resp = await client.post(f"/s/{guild.id}/word", data={"csrf": csrf, "action": "add", "word": "Laser"},
                                 allow_redirects=False)
        assert resp.headers["Location"].startswith(f"/s/{guild.id}/game?view=plays&msg=")
        await client.close()
        await bot.db.close()
    run(go())


def test_logo_and_favicon_are_served_without_login():
    async def go():
        bot, guild, client, csrf = await client_for()
        client.session.cookie_jar.clear()
        for path in ("/logo.png", "/favicon.png", "/favicon.ico"):
            resp = await client.get(path)
            assert resp.status == 200 and (await resp.read())[:4] == b"\x89PNG", path
        await client.close()
        await bot.db.close()
    run(go())


def test_rewards_has_a_view_per_reward_and_saves_back_to_it():
    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        for view in ("shop", "rename", "mute", "shield", "hint", "gift"):
            page = await (await client.get(f"/s/{guild.id}/rewards?view={view}")).text()
            assert 'aria-label="Rewards"' in page, view
        shop = await (await client.get(f"/s/{guild.id}/rewards")).text()
        assert "Preview in" in shop and "closed" in shop
        resp = await client.get(f"/s/{guild.id}/renames", allow_redirects=False)
        assert resp.headers["Location"] == f"/s/{guild.id}/rewards?view=rename"
        resp = await client.post(f"/s/{guild.id}/save/reward_mute",
                                 data={"csrf": csrf, "mute_enabled": "1", "mute_cost": "60", "mute_minutes": "10",
                                       "mute_buyer_hours": "12", "mute_protect_hours": "48"}, allow_redirects=False)
        assert resp.headers["Location"].startswith(f"/s/{guild.id}/rewards?view=mute&msg=")
        s = await bot.db.get_settings(guild.id)
        assert (s["mute_enabled"], s["mute_cost"], s["mute_minutes"], s["mute_buyer_hours"]) == (1, 60, 10, 12)
        shop = await (await client.get(f"/s/{guild.id}/rewards?view=shop")).text()
        assert "Mute · 60 Ciphers" in shop and "10 minutes" in shop
        page = await (await client.get(f"/s/{guild.id}/rewards?view=mute")).text()
        assert 'name="mute_ranks_3"' in page and "Rank 3 (Role3)" in page
        await client.post(f"/s/{guild.id}/save/reward_mute",
                          data={"csrf": csrf, "mute_enabled": "1", "mute_cost": "60", "mute_minutes": "10",
                                "mute_buyer_hours": "12", "mute_protect_hours": "48", "mute_ranks_5": "1",
                                "mute_ranks_3": "1"})
        assert (await bot.db.get_settings(guild.id))["mute_ranks"] == "3,5"
        shop = await (await client.get(f"/s/{guild.id}/rewards?view=shop")).text()
        assert "Only for @Role3 or @Role5." in shop

        custom = f"/s/{guild.id}/customreward"
        page = await (await client.get(f"/s/{guild.id}/rewards?view=custom")).text()
        assert 'aria-label="Custom rewards"' in page and "Add reward" in page and "audit log channel" in page
        resp = await client.post(custom, data={"csrf": csrf, "action": "add", "label": "", "cost": "5"},
                                 allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        resp = await client.post(custom, data={"csrf": csrf, "action": "add", "label": "Pick movie night",
                                               "description": "Choose <b>Friday's</b> film.", "cost": "80",
                                               "enabled": "1", "ranks_2": "1"}, allow_redirects=False)
        reward = (await bot.db.custom_rewards(guild.id))[0]
        assert resp.headers["Location"].startswith(f"/s/{guild.id}/rewards?view=custom&item={reward['id']}&msg=")
        assert (reward["label"], reward["cost"], reward["enabled"], reward["ranks"]) == ("Pick movie night", 80, 1, "2")
        page = await (await client.get(f"/s/{guild.id}/rewards?view=custom")).text()    # opens on the first reward
        assert ">New</a>" in page and ">Pick movie night</a>" in page and ">Recent requests</a>" in page
        assert "Add field" in page and "No fields yet" in page
        shop = await (await client.get(f"/s/{guild.id}/rewards?view=shop")).text()
        assert "Pick movie night · 80 Ciphers" in shop and "<b>Friday" not in shop

        rid = str(reward["id"])
        await client.post(custom, data={"csrf": csrf, "action": "field_add", "reward_id": rid, "field_name": "Movie",
                                        "field_request": "Which film?", "field_kind": "text", "field_required": "1"})
        await client.post(custom, data={"csrf": csrf, "action": "field_add", "reward_id": rid, "field_name": "Poster",
                                        "field_request": "", "field_kind": "image"})
        resp = await client.post(custom, data={"csrf": csrf, "action": "field_add", "reward_id": rid,
                                               "field_name": "Bad", "field_kind": "video"}, allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        fields = rewards_rules.load_fields((await bot.db.get_custom_reward(reward["id"]))["fields"])
        assert fields == [{"name": "Movie", "request": "Which film?", "kind": "text", "required": True},
                          {"name": "Poster", "request": "", "kind": "image", "required": False}]
        await client.post(custom, data={"csrf": csrf, "action": "field_save", "reward_id": rid, "index": "1",
                                        "field_name": "Trailer", "field_request": "A clip", "field_kind": "file",
                                        "field_required": "1"})
        await client.post(custom, data={"csrf": csrf, "action": "field_remove", "reward_id": rid, "index": "0"})
        fields = rewards_rules.load_fields((await bot.db.get_custom_reward(reward["id"]))["fields"])
        assert fields == [{"name": "Trailer", "request": "A clip", "kind": "file", "required": True}]
        page = await (await client.get(f"/s/{guild.id}/rewards?view=custom&item=requests")).text()
        assert "No requests yet" in page

        await client.post(custom, data={"csrf": csrf, "action": "save", "reward_id": rid,
                                        "label": "Pick movie night", "description": "", "cost": "90"})
        assert (await bot.db.get_custom_reward(reward["id"]))["enabled"] == 0        # unticked switch = off
        assert "Pick movie night" not in await (await client.get(f"/s/{guild.id}/rewards?view=shop")).text()
        await client.post(custom, data={"csrf": csrf, "action": "delete", "reward_id": rid})
        assert await bot.db.custom_rewards(guild.id) == []
        await client.close()
        await bot.db.close()
    run(go())


def test_dashboard_lists_modules_games_and_rotating_leaders():
    async def go():
        from mcpbot import grid
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        db, sid = bot.db, guild.id
        today = grid.local_day().isoformat()
        await db.set_setting(sid, "game_enabled", 1)
        await db.add_activity(sid, 2, 50, today, messages=3, energy=42)
        await db.change_shards(sid, 1, 77, "test")
        await db.create_round(sid, today, "CIRCUIT")
        page = await (await client.get(f"/s/{sid}/dashboard")).text()
        assert "animation:pulse" not in page                       # lights stay steady
        assert page.count('class="light on"') == 1                  # only Decrypt is on
        for name in ("Telemetry report", "Glitch Hunt", "Grid Trivia", "Cipher Streak", "Mute", "Decrypt hints"):
            assert f">{name}</a>" in page
        assert '<span class="spoiler"' in page and "<code>CIRCUIT</code>" in page
        assert "Off: " not in page and "Each band is one rank" not in page
        assert "Click a dark bar to show what it hides." in page and 'class="qtip"' in page
        assert 'class="rotator" data-every="30"' in page
        for tab, words in (("ranks", "Role names always come from Discord"), ("activity", "Voice counts while unmuted"),
                           ("welcome", "New members get Rank 1"), ("telemetry", "Count images, videos")):
            text = await (await client.get(f"/s/{sid}/{tab}")).text()
            assert 'class="qtip"' in text and words in text and '<p class="sub">' + words not in text, tab
        assert "Top Energy today" in page and ">42<" in page
        assert "Top Cipher Shard holders" in page and ">77<" in page
        await client.close()
        await bot.db.close()
    run(go())


def test_post_text_saves_previews_and_resets():
    async def go():
        bot, guild, client, csrf = await client_for()
        url = f"/s/{guild.id}/posttext"
        text = ("# 🧠 Trivia time\nBeat the clock.\n## Rules\n{questions} questions, {reward} Cipher Shards each.\n"
                "### Ends\n{closes}")
        resp = await client.post(url + "/preview", data={"csrf": csrf, "game": "trivia", "text": text})
        body = await resp.json()
        assert resp.status == 200 and body["problems"] == []
        assert "Trivia time" in body["html"] and "5 questions, 2 Cipher Shards each." in body["html"]
        resp = await client.post(url + "/preview", data={"csrf": csrf, "game": "trivia", "text": "{questionz}"})
        assert "{questionz}" in (await resp.json())["problems"][0]
        resp = await client.post(url, data={"csrf": csrf, "game": "trivia", "text": "{oops}", "action": "save"},
                                 allow_redirects=False)
        assert "err=" in resp.headers["Location"] and (await bot.db.get_settings(guild.id))["post_trivia"] is None
        resp = await client.post(url, data={"csrf": csrf, "game": "trivia", "text": text, "action": "save"},
                                 allow_redirects=False)
        assert resp.headers["Location"].startswith(f"/s/{guild.id}/trivia?msg=")
        assert (await bot.db.get_settings(guild.id))["post_trivia"] == text
        page = await (await client.get(f"/s/{guild.id}/trivia")).text()
        assert "Trivia time" in page and "Reset to built-in" in page
        resp = await client.post(url, data={"csrf": csrf, "game": "trivia", "text": "", "action": "reset"},
                                 allow_redirects=False)
        assert (await bot.db.get_settings(guild.id))["post_trivia"] is None
        resp = await client.post(url, data={"csrf": "nope", "game": "trivia", "text": text}, allow_redirects=False)
        assert resp.status == 403
        await client.close()
        await bot.db.close()
    run(go())


def test_login_page_names_the_server_from_discord():
    async def go():
        bot, guild, client, csrf = await client_for()
        client.session.cookie_jar.clear()
        guild.name = "Neon Harbor"
        text = await (await client.get("/")).text()
        assert "for Neon Harbor" in text and "Log in with Discord" in text
        bot.guilds = []
        text = await (await client.get("/")).text()
        assert "for your Discord server" in text and "Neon Harbor" not in text
        await client.close()
        await bot.db.close()
    run(go())


def test_commands_tab_lists_commands_in_sub_tabs_and_turns_them_off():
    from tests.test_slash import _tree_commands

    async def go():
        bot, guild, client, csrf = await client_for()
        bot.tree = SimpleNamespace(get_commands=_tree_commands)
        synced = []

        async def sync_commands(server):
            synced.append(await bot.db.disabled_commands(server.id))
        bot.sync_commands = sync_commands
        page = await (await client.get(f"/s/{guild.id}/commands")).text()
        assert 'aria-label="Commands"' in page and "/status" in page and "/recognizer optout" in page
        assert "<code>/mcp rank set</code>" not in page and 'value="status" checked' in page
        admin = await (await client.get(f"/s/{guild.id}/commands?view=admin")).text()
        assert "/mcp rank set" in admin and "Map a rank" in admin and "<h2>/mcp rank" in admin
        assert "<code>/status</code>" not in admin
        resp = await client.post(f"/s/{guild.id}/commands",
                                 data=[("csrf", csrf), ("view", "admin"), ("cmd", "mcp rank list"),
                                       ("cmd", "mcp rank set"), ("cmd", "mcp sync"), ("on", "mcp rank list"),
                                       ("on", "mcp sync"), ("cmd", "not a command")], allow_redirects=False)
        assert resp.headers["Location"].startswith(f"/s/{guild.id}/commands?view=admin&msg=")
        assert await bot.db.disabled_commands(guild.id) == {"mcp rank set"} and synced == [{"mcp rank set"}]
        admin = await (await client.get(f"/s/{guild.id}/commands?view=admin")).text()
        assert 'value="mcp rank set" aria-label' in admin and "1 of 3 turned off" in admin
        log = await bot.db._all("SELECT action, details FROM audit_log WHERE action = 'Slash commands changed'")
        assert log and "/mcp rank set" in log[0]["details"]
        await client.post(f"/s/{guild.id}/commands", data=[("csrf", csrf), ("view", "admin"), ("cmd", "mcp rank set"),
                                                           ("on", "mcp rank set")])
        assert await bot.db.disabled_commands(guild.id) == set()
        await client.close()
    run(go())


def test_phone_menu_lists_every_section_and_sub_tab():
    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        page = await (await client.get(f"/s/{guild.id}/ranks")).text()
        await client.close()
        menu = page.split('<nav class="mnav"', 1)[1].split("</nav>", 1)[0]
        assert 'aria-controls="mnav"' in page and ">MCP<" in page
        assert "Master Control Program" in menu and "Example Server" in menu and 'action="/logout"' in menu
        for key, label, pages in w.NAV:
            for p in pages or (key,):
                assert f'href="/s/{guild.id}/{p}"' in menu, p
        assert f'<a href="/s/{guild.id}/ranks" class="active" aria-current="page">' in menu
    run(go())


def test_disk_check_page_saves_round_times_and_counts_the_library(tmp_path, monkeypatch):
    from tests.test_diskcheck import write_film
    write_film(tmp_path, 1, "Tron", 1982)
    write_film(tmp_path, 2, "The Abyss", 1989)
    monkeypatch.setenv("BARCODE_DIR", str(tmp_path))

    async def go():
        bot, guild, client, csrf = await client_for()
        page = await (await client.get(f"/s/{guild.id}/diskcheck")).text()
        assert "<b>2</b> films in the barcode library" in page and "Disc Check is off." in page
        assert 'name="dslot_day_0"' in page and "+ Add round" in page and "💿 Scan disc" in page
        assert 'class="eimg" src="data:image/svg+xml;base64,' in page
        assert 'name="diskcheck_hint_weights_3" value="8"' in page and "Guess multipliers" in page
        assert "Hints in each round" in page and "A main actor" in page and ">4 h in<" in page
        assert "then 2 after hint 1, 3 after hint 2, 4 after hint 3 and 8 after hint 4" in page   # the preview
        form = {"csrf": csrf, "diskcheck_enabled": "1", "diskcheck_slots": "1", "diskcheck_hours": "12",
                "diskcheck_channel_id": "50", "dslot": ["0", "7", "8"],
                "dslot_on_0": "1", "dslot_day_0": "4", "dslot_time_0": "19:00",
                "dslot_on_7": "1", "dslot_day_7": "4", "dslot_time_7": "09:30",
                "dslot_day_8": "6", "dslot_time_8": "15:00",
                "diskcheck_shards_0": "6", "diskcheck_shards_1": "4", "diskcheck_shards_2": "3", "diskcheck_shards_3": "1",
                "diskcheck_energy_0": "20", "diskcheck_energy_1": "15", "diskcheck_energy_2": "15",
                "diskcheck_energy_3": "10", "diskcheck_skip": " Tron \n\n",
                "diskcheck_hint_mode": "fixed", "diskcheck_hint_times_0": "4", "diskcheck_hint_times_1": "1:30",
                "diskcheck_hint_times_2": "6:00", "diskcheck_hint_times_3": "11:45",
                "diskcheck_hint_weights_0": "1", "diskcheck_hint_weights_1": "2", "diskcheck_hint_weights_2": "4",
                "diskcheck_hint_weights_3": "10"}
        data = [(k, v) for k, vals in form.items() for v in (vals if isinstance(vals, list) else [vals])]
        resp = await client.post(f"/s/{guild.id}/save/diskcheck", data=data, allow_redirects=False)
        assert "msg=" in resp.headers["Location"], resp.headers["Location"]
        s = await bot.db.get_settings(guild.id)
        assert s["diskcheck_slots"] == "4@09:30 4@19:00 -6@15:00"
        assert s["diskcheck_shards"] == "6,4,3,1" and s["diskcheck_skip"] == "Tron"
        assert s["diskcheck_hint_mode"] == "fixed" and s["diskcheck_hint_times"] == "90,240,360,705"
        assert s["diskcheck_hint_weights"] == "1,2,4,10"
        page = await (await client.get(f"/s/{guild.id}/diskcheck")).text()
        assert ", 1 skipped" in page and "Next round: Friday " in page
        bad = [(k, v) for k, v in data if not k.startswith("dslot_on")]
        resp = await client.post(f"/s/{guild.id}/save/diskcheck", data=bad, allow_redirects=False)
        assert "No%20round%20times" in resp.headers["Location"]
        bad = [(k, "x" if k == "diskcheck_energy_1" else v) for k, v in data]
        resp = await client.post(f"/s/{guild.id}/save/diskcheck", data=bad, allow_redirects=False)
        assert "err=" in resp.headers["Location"]
        late = [(k, "12" if k == "diskcheck_hours" else v) for k, v in data]
        resp = await client.post(f"/s/{guild.id}/save/diskcheck", data=late, allow_redirects=False)
        assert "won't%20post" not in resp.headers["Location"]
        late = [(k, "6" if k == "diskcheck_hours" else v) for k, v in data]
        resp = await client.post(f"/s/{guild.id}/save/diskcheck", data=late, allow_redirects=False)
        assert "2%20hint%20times%20are%20at%20or%20after" in resp.headers["Location"]
        bad = [(k, "2:75" if k == "diskcheck_hint_times_1" else v) for k, v in data]
        resp = await client.post(f"/s/{guild.id}/save/diskcheck", data=bad, allow_redirects=False)
        assert "Hint%202" in resp.headers["Location"]
        bad = [(k, "0" if k == "diskcheck_hint_weights_2" else v) for k, v in data]
        resp = await client.post(f"/s/{guild.id}/save/diskcheck", data=bad, allow_redirects=False)
        assert "Guess%20multipliers" in resp.headers["Location"]
        assert (await bot.db.get_settings(guild.id))["diskcheck_hint_weights"] == "1,2,4,10"
    run(go())


def test_surge_page_shows_the_auto_adjusted_next_goal():
    async def go():
        from mcpbot.cogs import surge as surge_cog
        bot, guild, client, csrf = await client_for()
        cog = surge_cog.EnergySurge(bot)
        bot.get_cog = lambda name: cog if name == "EnergySurge" else None
        db = bot.db
        await db.get_settings(guild.id)
        await db.set_setting(guild.id, "surge_kind", "messages")
        old = (grid.local_day() - timedelta(days=30)).isoformat()
        sid = await db.create_surge(guild.id, old, "messages", 100, 10, 20)
        await db.update_surge(sid, closed=1, hit_at="2026-01-01T00:00:00")
        page = await (await client.get(f"/s/{guild.id}/surge")).text()
        assert "Auto-adjust goal" in page and 'class="qtip"' in page and "Auto-adjust: the next" not in page
        await db.set_setting(guild.id, "surge_auto_adjust", 1)
        page = await (await client.get(f"/s/{guild.id}/surge")).text()
        assert "Auto-adjust: the next surge" in page and "<strong>120 messages</strong>" in page
        assert "overcharge every 100 messages" in page
        assert "of 120 messages" in page                         # the preview shows the adjusted goal
        await db.set_setting(guild.id, "surge_random_days", 1)
        await db.set_setting(guild.id, "surge_next_days", 2)
        page = await (await client.get(f"/s/{guild.id}/surge")).text()
        assert "Random length" in page and "<strong>2 days</strong>" in page
        assert "<strong>34 messages</strong> (2/7 of 120 messages a week)" in page
        assert "of 34 messages" in page                          # the preview is cut to the drawn length
        await client.close()
        await bot.db.close()
    run(go())


def test_bell_counts_requests_waiting_for_an_admin():
    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        page = await (await client.get(f"/s/{guild.id}/dashboard")).text()
        assert 'class="bell"' in page and "No requests waiting" in page and "Nothing to approve" in page
        reward_id = await bot.db.add_custom_reward(guild.id, "<b>Pick</b> a film", "", 20, True)
        req = await bot.db.add_reward_request(guild.id, reward_id, "<b>Pick</b> a film", 20, 2)
        await bot.db.set_reward_request_message(req, 51, 777)
        await bot.db.add_name_request(guild.id, "restore", None, 2, "Old", "Old")
        page = await (await client.get(f"/s/{guild.id}/rewards")).text()
        assert "2 requests waiting for an admin" in page
        assert "&lt;b&gt;Pick&lt;/b&gt; a film" in page and "<b>Pick</b> a film" not in page
        assert f"https://discord.com/channels/{guild.id}/51/777" in page and "Name restore" in page
        resp = await client.get(f"/s/{guild.id}/pending.json")
        data = await resp.json()
        assert resp.status == 200 and data["count"] == 2
        assert {i["key"] for i in data["items"]} == {f"reward-{req}", "name-1"}
        await bot.db.resolve_reward_request(req, "done", 1)
        assert (await (await client.get(f"/s/{guild.id}/pending.json")).json())["count"] == 1
        # The approval channel is a Shop setting.
        page = await (await client.get(f"/s/{guild.id}/rewards?view=shop")).text()
        assert 'name="reward_request_channel_id"' in page
        client.session.cookie_jar.clear()
        assert (await client.get(f"/s/{guild.id}/pending.json")).status == 401
        await client.close()
        await bot.db.close()
    run(go())


def test_instance_label_marks_a_second_copy(monkeypatch):
    monkeypatch.delenv("INSTANCE_LABEL", raising=False)
    assert '<i class="inst">' not in w.page("Hi", "").text
    monkeypatch.setenv("INSTANCE_LABEL", "<TEST>")
    text = w.page("Hi", "").text
    assert '<i class="inst">&lt;TEST&gt;</i>' in text and "<title>[&lt;TEST&gt;] Hi" in text


def test_light_cycle_challenge_settings():
    async def go():
        bot, guild, client, csrf = await client_for()
        page = await (await client.get(f"/s/{guild.id}/lightcycle")).text()
        assert "The game is off on this bot" in page and "up to 50 Cipher Shards a day" in page
        resp = await client.post(f"/s/{guild.id}/save/lightcycle",
                                 data={"csrf": csrf, "lightcycle_challenge_daily_max": "25"}, allow_redirects=False)
        assert resp.headers["Location"].startswith(f"/s/{guild.id}/lightcycle?msg=")
        settings = await bot.db.get_settings(guild.id)
        assert settings["lightcycle_challenge_daily_max"] == 25 and settings["lightcycle_challenge_enabled"] == 0
        await client.close()
        await bot.db.close()
    run(go())
