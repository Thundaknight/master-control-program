"""The public Terms of Service and Privacy Policy pages."""
import pytest

from mcpbot import auditlog, legal
from tests.fakes import run
from tests.test_web import client_for


def test_pages_are_public_linked_from_login_and_name_no_server():
    async def go():
        bot, guild, client, _ = await client_for()
        client.session.cookie_jar.clear()
        guild.name = "Neon Harbor"
        login = await (await client.get("/")).text()
        assert 'href="/terms"' in login and 'href="/privacy"' in login
        for path, title in (("/terms", "Terms of Service"), ("/privacy", "Privacy Policy")):
            resp = await client.get(path, allow_redirects=False)
            text = await resp.text()
            assert resp.status == 200 and f"<h1>{title}</h1>" in text
            assert "Neon Harbor" not in text and "hosted" not in text.lower()
        await client.close()
        await bot.db.close()
    run(go())


@pytest.mark.parametrize("value, shown", [
    ("", legal.DEFAULT_CONTACT),
    ("https://discord.gg/example", '<a href="https://discord.gg/example">'),
    ("help@example.com", '<a href="mailto:help@example.com">'),
    ("Ask in <b>#help</b>", "Ask in &lt;b&gt;#help&lt;/b&gt;"),
])
def test_contact_comes_from_the_environment(monkeypatch, value, shown):
    monkeypatch.setenv("LEGAL_CONTACT", value)
    assert shown in legal.terms() and shown in legal.privacy()


def test_privacy_states_the_real_audit_retention():
    text = legal.privacy()
    for days in {d for _, d, _ in auditlog.TAGS.values()} | {auditlog.AI_USAGE_DAYS}:
        assert f"{days} days" in text
