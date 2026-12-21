"""How far the Disc Check barcode library has got (Thunder, 2026-12-21). Pure logic: no Discord, no network.

The n8n workflow that makes barcodes writes into the library folder; MCP only reads it:
- `Title (Year) [tmdb-ID].png` (+ `.json`): a film that's done.
- `.failed-<tmdbId>`: a film ffmpeg couldn't read. It isn't tried again.
- `.queued-<tmdbId>`: a film the scan found new in Radarr. The nightly run makes these before the backlog.
- `.library-status.json`: the last scan's view of Radarr: when it ran, how many films Radarr has with a file
  (`libraryIds`), and which were new (`lastNewFilms`). Without it MCP can count what's made, not what's left.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Optional

STATUS_FILE = ".library-status.json"
SCAN_COOLDOWN = 60          # seconds between Scan button presses (the scan reads Radarr and the folder)
PNG = re.compile(r"^(?P<label>.+) \[tmdb-(?P<id>\d+)\]\.png$")
FAILED = re.compile(r"^\.failed-(\d+)$")
QUEUED = re.compile(r"^\.queued-(\d+)$")


@dataclass
class Made:
    tmdb_id: int
    label: str              # "Title (Year)"
    at: datetime            # the file's time, UTC


@dataclass
class LibraryStatus:
    made: list[Made] = field(default_factory=list)     # newest first
    failed: set[int] = field(default_factory=set)
    queued: set[int] = field(default_factory=set)
    scan: Optional[dict] = None                        # .library-status.json, when a scan has run
    folder_found: bool = True

    @property
    def made_ids(self) -> set[int]:
        return {m.tmdb_id for m in self.made}

    @property
    def library_ids(self) -> Optional[set[int]]:
        """Films Radarr has a file for, at the last scan; None before the first scan."""
        if not self.scan or not isinstance(self.scan.get("libraryIds"), list):
            return None
        out = set()
        for v in self.scan["libraryIds"]:
            try:
                out.add(int(v))
            except (TypeError, ValueError):
                continue
        return out

    @property
    def total(self) -> Optional[int]:
        ids = self.library_ids
        return None if ids is None else len(ids)

    @property
    def done(self) -> int:
        """Barcodes made for films still in the library (all of them before the first scan)."""
        ids = self.library_ids
        made = self.made_ids
        return len(made) if ids is None else len(made & ids)

    @property
    def failed_in_library(self) -> int:
        ids = self.library_ids
        return len(self.failed) if ids is None else len(self.failed & ids)

    @property
    def remaining(self) -> Optional[int]:
        ids = self.library_ids
        return None if ids is None else len(ids - self.made_ids - self.failed)

    @property
    def scanned_at(self) -> Optional[datetime]:
        return parse_time((self.scan or {}).get("scannedAt"))

    def queued_films(self) -> list[tuple[int, str]]:
        """(tmdb id, "Title (Year)") for each film still waiting in the queue, named from the scan's list."""
        names = {}
        for f in (self.scan or {}).get("lastNewFilms") or (self.scan or {}).get("newFilms") or []:
            try:
                names[int(f["tmdbId"])] = film_label(f.get("title"), f.get("year"))
            except (KeyError, TypeError, ValueError):
                continue
        waiting = self.queued - self.made_ids - self.failed
        return sorted(((i, names.get(i, f"TMDB {i}")) for i in waiting), key=lambda p: p[1].lower())


def film_label(title, year) -> str:
    title = str(title or "").strip() or "Unknown film"
    return f"{title} ({year})" if year else title


def parse_time(text) -> Optional[datetime]:
    if not text:
        return None
    try:
        at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def read_status(folder: str | os.PathLike) -> LibraryStatus:
    """Everything the folder says, in one listing (a few stats; no .json is opened but the status file)."""
    root = Path(folder)
    if not root.is_dir():
        return LibraryStatus(folder_found=False)
    status = LibraryStatus()
    try:
        entries = list(os.scandir(root))
    except OSError:
        return LibraryStatus(folder_found=False)
    for entry in entries:
        name = entry.name
        m = PNG.match(name)
        if m:
            try:
                at = datetime.fromtimestamp(entry.stat().st_mtime, timezone.utc)
            except OSError:
                continue
            status.made.append(Made(int(m["id"]), m["label"], at))
            continue
        m = FAILED.match(name)
        if m:
            status.failed.add(int(m[1]))
            continue
        m = QUEUED.match(name)
        if m:
            status.queued.add(int(m[1]))
    status.made.sort(key=lambda x: x.at, reverse=True)
    try:
        scan = json.loads((root / STATUS_FILE).read_text(encoding="utf-8"))
        status.scan = scan if isinstance(scan, dict) else None
    except (OSError, ValueError):
        status.scan = None
    return status


def made_by_day(made: list[Made], zone: tzinfo, start: date, end: date) -> dict[date, int]:
    """Barcodes made on each local day from start to end (the n8n run makes them overnight, so a day is a night)."""
    out = {start + timedelta(days=i): 0 for i in range((end - start).days + 1)}
    for m in made:
        d = m.at.astimezone(zone).date()
        if d in out:
            out[d] += 1
    return out


def per_night(by_day: dict[date, int]) -> Optional[float]:
    """The average of the nights that made any barcodes; None when none did."""
    nights = [n for n in by_day.values() if n]
    return sum(nights) / len(nights) if nights else None


def nights_left(remaining: Optional[int], rate: Optional[float]) -> Optional[int]:
    if remaining is None or not rate:
        return None
    return -(-remaining // max(1, round(rate)))      # ceiling


def scan_message(result: dict) -> str:
    """The admin page's one line after a scan, from the n8n workflow's answer."""
    if not isinstance(result, dict) or not result.get("ok"):
        why = (result or {}).get("error") if isinstance(result, dict) else None
        return "The scan didn't finish" + (f": {why}" if why else ".")
    new = int(result.get("newThisScan") or 0)
    queued = int(result.get("newlyQueued") or 0)
    total = result.get("libraryFilms")
    left = result.get("remaining")
    head = ("No new films since the last scan." if not new else
            f"Found {new} new film{'s' if new != 1 else ''}" + (f", {queued} queued for the next night's run."
                                                                  if queued else "."))
    if result.get("firstScan"):
        head = "First scan, so only films added in the last week count as new. " + head
    tail = f" {left:,} of {total:,} films still need a barcode." if isinstance(total, int) and isinstance(left, int) else ""
    return head + tail
