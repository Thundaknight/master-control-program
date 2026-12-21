"""Audit > Barcodes: library progress read from the folder, and the Scan for new movies button."""
import json
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from mcpbot import auditlog, barcodes, webbarcodes
from tests.fakes import run
from tests.test_diskcheck import write_film
from tests.test_web import client_for

ZONE = ZoneInfo("America/Vancouver")


def stamp(folder, title, year, tmdb, when):
    path = folder / f"{title} ({year}) [tmdb-{tmdb}].png"
    os.utime(path, (when.timestamp(), when.timestamp()))


def library(tmp_path, scan=True):
    write_film(tmp_path, 1, "Tron", 1982)
    write_film(tmp_path, 2, "The Abyss", 1989)
    write_film(tmp_path, 3, "Gone Film", 1990)              # made, but no longer in Radarr
    night1 = datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc)     # 3 AM Pacific, Dec 20
    stamp(tmp_path, "Tron", 1982, 1, night1)
    stamp(tmp_path, "Gone Film", 1990, 3, night1)
    stamp(tmp_path, "The Abyss", 1989, 2, night1 + timedelta(days=1))
    (tmp_path / ".failed-4").write_text("x")
    (tmp_path / ".queued-5").write_text("")
    (tmp_path / ".queued-1").write_text("")                  # already made: not waiting any more
    if scan:
        (tmp_path / barcodes.STATUS_FILE).write_text(json.dumps({
            "scannedAt": "2026-12-21T01:37:31.097Z", "trigger": "daily", "notDownloaded": 7,
            "libraryIds": ["1", "2", "4", "5", "6", "7"], "lastNewAt": "2026-12-21T01:37:31Z",
            "lastNewFilms": [{"title": "Brand New", "year": 2026, "tmdbId": 5}, {"title": "Tron", "tmdbId": 1}]}))


def test_status_counts_made_failed_queued_and_what_is_left(tmp_path):
    library(tmp_path)
    s = barcodes.read_status(tmp_path)
    assert s.made[0].label == "The Abyss (1989)" and len(s.made) == 3
    assert s.total == 6 and s.done == 2 and s.failed_in_library == 1 and s.remaining == 3
    assert s.queued_films() == [(5, "Brand New (2026)")]
    assert s.scanned_at == datetime(2026, 12, 21, 1, 37, 31, 97000, tzinfo=timezone.utc)
    by_day = barcodes.made_by_day(s.made, ZONE, date(2026, 12, 19), date(2026, 12, 21))
    assert by_day == {date(2026, 12, 19): 0, date(2026, 12, 20): 2, date(2026, 12, 21): 1}
    assert barcodes.per_night(by_day) == 1.5 and barcodes.nights_left(3, 1.5) == 2
    assert barcodes.nights_left(None, 2) is None and barcodes.per_night({date(2026, 1, 1): 0}) is None


def test_status_without_a_scan_or_folder(tmp_path):
    library(tmp_path, scan=False)
    s = barcodes.read_status(tmp_path)
    assert s.total is None and s.remaining is None and s.done == 3 and s.queued_films() == [(5, "TMDB 5")]
    (tmp_path / barcodes.STATUS_FILE).write_text("{broken")
    assert barcodes.read_status(tmp_path).scan is None
    gone = barcodes.read_status(tmp_path / "missing")
    assert not gone.folder_found and gone.done == 0


def test_scan_message():
    assert barcodes.scan_message({"ok": True, "newThisScan": 0, "libraryFilms": 1069, "remaining": 906}) == \
        "No new films since the last scan. 906 of 1,069 films still need a barcode."
    assert barcodes.scan_message({"ok": True, "newThisScan": 3, "newlyQueued": 2}) == \
        "Found 3 new films, 2 queued for the next night's run."
    assert barcodes.scan_message({"ok": True, "firstScan": True, "newThisScan": 1}).startswith("First scan")
    assert barcodes.scan_message({"ok": False, "error": "n8n answered HTTP 404"}) == \
        "The scan didn't finish: n8n answered HTTP 404"
    assert barcodes.scan_message(None) == "The scan didn't finish."
    assert auditlog.tag_for("Barcode library scanned") == "games"


def test_audit_barcodes_page_and_scan_button(tmp_path, monkeypatch):
    library(tmp_path)
    monkeypatch.setenv("BARCODE_DIR", str(tmp_path))
    monkeypatch.setenv("BARCODE_SCAN_URL", "http://n8n.example/webhook/scan")
    calls = []

    async def fake_scan(url):
        calls.append(url)
        return {"ok": True, "newThisScan": 2, "newlyQueued": 2, "libraryFilms": 8, "remaining": 5}

    monkeypatch.setattr(webbarcodes, "call_scan", fake_scan)

    async def go():
        bot, guild, client, csrf = await client_for()
        logs = await (await client.get(f"/s/{guild.id}/audit")).text()
        page = await (await client.get(f"/s/{guild.id}/audit_barcodes")).text()
        resp = await client.post(f"/s/{guild.id}/barcodes/scan", data={"csrf": csrf}, allow_redirects=False)
        again = await client.post(f"/s/{guild.id}/barcodes/scan", data={"csrf": csrf}, allow_redirects=False)
        bad = await client.post(f"/s/{guild.id}/barcodes/scan", data={"csrf": "nope"}, allow_redirects=False)
        rows = await bot.db.audit_page(guild.id, 10, 0, "", "", None)
        await client.close()
        await bot.db.close()
        return logs, page, resp, again, bad, rows

    logs, page, resp, again, bad, rows = run(go())
    assert ">Barcodes</a>" in logs
    assert "2 of 6 movie barcodes made" in page and 'role="progressbar"' in page and "33% done." in page
    assert "Brand New (2026)" in page and "The Abyss (1989)" in page and "Scan for new movies" in page
    assert "(daily scan)" in page and "7 films without a file" in page
    assert 'aria-label="Barcodes made per night"' in page
    assert "msg=" in resp.headers["Location"] and "Found%202%20new%20films" in resp.headers["Location"]
    assert calls == ["http://n8n.example/webhook/scan"]
    assert "err=" in again.headers["Location"] and "just%20ran" in again.headers["Location"]
    assert bad.status == 403
    assert any(r["action"] == "Barcode library scanned" for r in rows)


def test_no_scan_button_without_the_url(tmp_path, monkeypatch):
    monkeypatch.setenv("BARCODE_DIR", str(tmp_path))
    monkeypatch.delenv("BARCODE_SCAN_URL", raising=False)

    async def go():
        bot, guild, client, csrf = await client_for()
        page = await (await client.get(f"/s/{guild.id}/audit_barcodes")).text()
        resp = await client.post(f"/s/{guild.id}/barcodes/scan", data={"csrf": csrf}, allow_redirects=False)
        await client.close()
        await bot.db.close()
        return page, resp

    page, resp = run(go())
    assert "0 movie barcodes made" in page and "Scan for new movies" not in page and "No scan yet." in page
    assert "BARCODE_SCAN_URL" in page and "err=" in resp.headers["Location"]
