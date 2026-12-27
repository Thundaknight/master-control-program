"""HOME_SERVER_IDS: which servers can use Gemini and see the pages about the whole bot."""
import logging

import pytest

from mcpbot import home, telemetry, webbarcodes
from mcpbot.cogs import admin
from mcpbot.cogs.status import BotStatus
from mcpbot.common import BotError
from tests.fakes import SERVER, run
from tests.test_web import client_for, patch_roles

OTHER = "999"


@pytest.mark.parametrize("value, ids", [("", set()), ("5", {5}), ("5, 6 7,", {5, 6, 7}), ("abc", set())])
def test_server_ids(monkeypatch, value, ids):
    monkeypatch.setenv(home.ENV_NAME, value)
    assert home.server_ids() == ids


@pytest.mark.parametrize("value", ["", OTHER])
def test_gemini_is_never_called_for_other_servers(monkeypatch, value):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv(home.ENV_NAME, value)

    class NoCalls:
        def post(self, *args, **kw):
            raise AssertionError("Gemini was called")

    assert run(telemetry.gemini_text("p", server_id=SERVER, session=NoCalls())) is None


def test_other_servers_get_no_shared_pages_or_scan(monkeypatch):
    monkeypatch.setenv(home.ENV_NAME, OTHER)
    monkeypatch.setenv("BARCODE_SCAN_URL", "http://n8n.example/webhook/scan")

    async def scan(url):
        raise AssertionError("the scan ran")

    monkeypatch.setattr(webbarcodes, "call_scan", scan)

    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        for tab in ("audit", "diskcheck"):
            text = await (await client.get(f"/s/{guild.id}/{tab}")).text()
            assert ">Audit</" in text and "audit_ai" not in text and "audit_barcodes" not in text, tab
        for tab in home.PAGES:
            assert (await client.get(f"/s/{guild.id}/{tab}")).status == 404
        assert (await client.post(f"/s/{guild.id}/barcodes/scan", data={"csrf": csrf})).status == 404
        await client.close()
        await bot.db.close()
    run(go())


def test_gemini_switches_are_replaced_and_keep_their_saved_value(monkeypatch):
    monkeypatch.setenv(home.ENV_NAME, OTHER)

    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        for tab, key in (("telemetry", "report_ai"), ("game", "decrypt_ai")):
            text = await (await client.get(f"/s/{guild.id}/{tab}")).text()
            assert home.NO_AI.replace("'", "&#x27;") in text and f'name="{key}"' not in text, tab
        await client.post(f"/s/{guild.id}/save/telemetry", data={"csrf": csrf, "report_streams": "1"},
                          allow_redirects=False)
        saved = await bot.db.get_settings(guild.id)
        assert saved["report_streams"] == 1 and saved["report_ai"] == 1
        await client.close()
        await bot.db.close()
    run(go())


def test_other_servers_cannot_set_the_bot_status(monkeypatch):
    async def go():
        bot, guild, client, csrf = await client_for()
        patch_roles(guild)
        guild.get_role = guild.roles.get
        shown = []

        async def presence(activity=None):
            shown.append(activity)

        bot.change_presence = presence
        cog = BotStatus(bot)
        await bot.db.set_setting(guild.id, "status_enabled", 1)
        await bot.db.set_setting(guild.id, "status_fixed", "Hello")
        assert await cog.tick() == "Hello"
        monkeypatch.setenv(home.ENV_NAME, OTHER)
        assert await cog.tick() is None and shown[-1] is None
        dash = await (await client.get(f"/s/{guild.id}/dashboard")).text()
        assert "Daily thought" not in dash and f"/s/{guild.id}/status" not in dash
        for path, data in (("save/status", {}), ("save/status_fixed", {"status_fixed": "Bad"}),
                           ("run", {"action": "status_new"})):
            resp = await client.post(f"/s/{guild.id}/{path}", data={"csrf": csrf, **data}, allow_redirects=False)
            assert resp.status == 404, path
        assert (await bot.db.get_settings(guild.id))["status_fixed"] == "Hello"
        await client.close()
        await bot.db.close()
    run(go())


def test_commands_refuse_to_turn_gemini_on_elsewhere(monkeypatch):
    admin.need_gemini(SERVER, True)
    monkeypatch.setenv(home.ENV_NAME, OTHER)
    admin.need_gemini(SERVER, False)
    with pytest.raises(BotError):
        admin.need_gemini(SERVER, True)


def test_startup_warns_when_the_key_is_set_but_no_server_is(monkeypatch, caplog):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    with caplog.at_level(logging.WARNING, "mcp"):
        home.warn_if_unset()
        assert not caplog.records
        monkeypatch.delenv(home.ENV_NAME)
        home.warn_if_unset()
    assert home.ENV_NAME in caplog.text
