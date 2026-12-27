"""Shared test setup."""
import pytest

from tests.fakes import SERVER


@pytest.fixture(autouse=True)
def home_server(monkeypatch):
    """The fake server is the operator's own, so it has Gemini and every admin page."""
    monkeypatch.setenv("HOME_SERVER_IDS", str(SERVER))
