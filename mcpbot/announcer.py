"""The light cycle announcer: its lines, and the recorded clips Gemini's text-to-speech makes of them.

Riders are named by colour, so every line is fixed text and Gemini never gets a member's name. The clips are made once
and kept as .wav files in an `announcer` folder beside the database; only a line that is new, or a voice change,
is made again. Gemini's speech model allows few requests a day, so each request records a whole batch of lines (one
colour's) with pauses between them, and `split_pcm` cuts the recording at the
pauses. A recording that doesn't cut into the right number of lines is thrown away and tried on a later day. At most
`daily_limit()` requests are made a day. Until a line has a clip, the page speaks it with the browser's own voice.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import struct
import wave
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

import aiohttp

from . import aiusage
from .grid import ZONE

log = logging.getLogger("mcp")

COLORS = ("Blue", "Orange", "Green", "Pink", "Yellow", "Red", "Purple", "White")    # the page's eight bike colours
GENERAL = {
    "count": ["Three!", "Two!", "One!"],
    "start": ["Riders, enter the Grid!", "Light cycles, go! Ride for glory!", "The Grid is yours. Ride!",
              "Only one program leaves this arena. Go!", "Power up and ride, programs!"],
    "draw": ["No program survives. End of line.", "The Grid takes them all. Draw!"],
}
PER_COLOR = {
    "self": ["{c} rider has derezzed itself!", "{c} rider rode straight into its own light wall!",
             "{c} rider got tangled in its own trail. Derezzed!", "{c} rider was trapped by its own wall!"],
    "other": ["{c} rider was cut off!", "{c} rider slammed into a light wall!", "{c} rider got boxed in. Derezzed!",
              "{c} rider couldn't escape the trap!"],
    "edge": ["{c} rider hit the edge of the Grid!", "{c} rider tried to leave the Grid. Derezzed!",
             "{c} rider found the end of the arena!"],
    "terrain": ["{c} rider crashed into the terrain!", "{c} rider forgot to take the ramp!",
                "{c} rider hit an arena wall. Derezzed!", "{c} rider ran out of road!"],
    "voice": ["{c} rider left the channel and was derezzed!", "{c} rider lost the signal. Derezzed!"],
    "win": ["{c} rider is the last program standing!", "{c} rider wins! End of line.", "Victory to {c} rider!"],
}
# Gemini's speech models read `text` word for word, so delivery goes in the style and the gaps between lines are pause
# tags, long enough for `split_pcm` to find.
DEFAULT_STYLE = "Booming, heroic stadium announcer at a championship light cycle race, thrilled and dramatic"
GAP = " <long pause> <long pause> "
DEFAULT_MODEL = "gemini-3.8-flash-tts"
DEFAULT_VOICE = "Alnilam"
DEFAULT_PER_DAY = 8
# Gemini's free speech tier allows 3 requests a minute, but 25 s apart still ran into it, so recordings wait a full
# minute between requests.
PACE = 60
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
LABEL = "Light cycles voice"
RATE = 24000                    # Gemini's speech is 24 kHz, 16-bit, mono


def all_lines() -> dict[str, str]:
    """{clip key: text} for every line, such as "self.orange.0"."""
    out = {f"{kind}.{i}": text for kind, lines in GENERAL.items() for i, text in enumerate(lines)}
    for color in COLORS:
        for kind, lines in PER_COLOR.items():
            for i, text in enumerate(lines):
                out[f"{kind}.{color.lower()}.{i}"] = text.format(c=color)
    return out


def batches() -> list[tuple[str, list[tuple[str, str]]]]:
    """(batch name, [(key, text)]) for each recording: one per colour, the first with the countdown, start and draw
    lines too, so all of them fit in one day's allowance."""
    lines = all_lines()
    out = [(color.lower(), [(k, t) for k, t in lines.items() if f".{color.lower()}." in k]) for color in COLORS]
    out[0][1][:0] = [(k, t) for k, t in lines.items() if k.split(".")[0] in GENERAL]
    return out


def model() -> str:
    return os.environ.get("LIGHTCYCLE_TTS_MODEL", "").strip() or DEFAULT_MODEL


def voice() -> str:
    return os.environ.get("LIGHTCYCLE_VOICE", "").strip() or DEFAULT_VOICE


def style() -> str:
    return os.environ.get("LIGHTCYCLE_TTS_STYLE", "").strip()[:300] or DEFAULT_STYLE


def daily_limit() -> int:
    try:
        return max(0, min(50, int(os.environ.get("LIGHTCYCLE_TTS_PER_DAY", "") or DEFAULT_PER_DAY)))
    except ValueError:
        return DEFAULT_PER_DAY


def folder() -> Path:
    db = os.environ.get("DB_PATH", "/data/mcp.db")
    return Path(os.path.dirname(os.path.abspath(db))) / "announcer"


def fingerprint(text: str) -> str:
    """What a clip was made from. A changed line, voice or style means the clip is made again."""
    return hashlib.sha256(f"{voice()}|{model()}|{style()}|{GAP}|{text}".encode()).hexdigest()[:16]


# ---- cutting a recording into lines ---------------------------------------------------------------
def split_pcm(pcm: bytes, count: int, rate: int = RATE) -> Optional[list[bytes]]:
    """Cut 16-bit mono audio into `count` clips at its `count - 1` longest pauses, or None if it doesn't have that
    many clear pauses or a clip comes out too short or too long to be one line."""
    samples = len(pcm) // 2
    if samples == 0 or count < 1:
        return None
    window = rate // 50                                     # 20 ms
    values = struct.unpack(f"<{samples}h", pcm[:samples * 2])
    loud = [max(abs(v) for v in values[i:i + window]) > 900 for i in range(0, samples, window)]
    if not any(loud):
        return None
    first, last = loud.index(True), len(loud) - 1 - loud[::-1].index(True)
    gaps, start = [], None                                  # (length, first window, last window) of each pause
    for i in range(first, last + 1):
        if not loud[i] and start is None:
            start = i
        elif loud[i] and start is not None:
            gaps.append((i - start, start, i - 1))
            start = None
    gaps = [g for g in gaps if g[0] * window >= rate * 0.3]
    if len(gaps) < count - 1:
        return None
    cuts = sorted(gaps, key=lambda g: -g[0])[:count - 1]
    edges = [first] + [x for _, a, b in sorted(cuts, key=lambda g: g[1]) for x in (a, b + 1)] + [last + 1]
    pad = window * 4                                        # 80 ms of quiet kept around each line
    clips = []
    for a, b in zip(edges[::2], edges[1::2]):
        lo, hi = max(0, a * window - pad), min(samples, b * window + pad)
        if not rate * 0.35 <= hi - lo <= rate * 9:
            return None
        clips.append(pcm[lo * 2:hi * 2])
    return clips


def wav_bytes(pcm: bytes, rate: int = RATE) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def pcm_of(audio: bytes) -> tuple[bytes, int]:
    """(raw samples, rate) from Gemini's audio, which may come as a .wav or as headerless 16-bit PCM."""
    if audio[:4] == b"RIFF":
        with wave.open(io.BytesIO(audio)) as w:
            if w.getsampwidth() != 2 or w.getnchannels() != 1:
                raise ValueError("not 16-bit mono")
            return w.readframes(w.getnframes()), w.getframerate()
    return audio, RATE


class Busy(Exception):
    """Gemini said too many requests: stop for now and try again later."""


# ---- Gemini ---------------------------------------------------------------------------------------
async def record(http: aiohttp.ClientSession, lines: list[str]) -> Optional[bytes]:
    """One speech request for `lines`. The audio, or None. The key goes in a header and is never logged."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    body = {"contents": [{"role": "user", "parts": [{"text": GAP.join(lines), "speech_metadata": {"style": style()}}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"voice": voice()}}}}
    data: Any = None
    try:
        async with http.post(URL.format(model=model()), json=body,
                             headers={"x-goog-api-key": key, "Content-Type": "application/json"}) as resp:
            if resp.status != 200:
                log.warning("Announcer: Gemini answered HTTP %s: %s", resp.status, (await resp.text())[:300])
                await aiusage.record(LABEL, model(), ok=False)
                if resp.status == 429:
                    raise Busy()
                return None
            data = await resp.json()
        await aiusage.record(LABEL, model(), data)
        part = next(p for p in data["candidates"][0]["content"]["parts"] if "inlineData" in p)
        return base64.b64decode(part["inlineData"]["data"])
    except (aiohttp.ClientError, TimeoutError) as exc:
        log.warning("Announcer: Gemini failed (%s)", type(exc).__name__)
        if data is None:
            await aiusage.record(LABEL, model(), ok=False)
        return None
    except (KeyError, IndexError, StopIteration, TypeError, ValueError) as exc:
        log.warning("Announcer: Gemini's reply had no audio (%s)", type(exc).__name__)
        return None


class Clips:
    """The clip folder: which lines have clips, and making the missing ones within the day's allowance."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path or folder()
        self.manifest: dict[str, str] = {}
        self.used: dict[str, Any] = {"day": "", "count": 0}
        try:
            self.manifest = json.loads((self.path / "manifest.json").read_text())
            self.used = json.loads((self.path / "usage.json").read_text())
        except (OSError, ValueError):
            pass
        self.manifest = {k: v for k, v in self.manifest.items() if (self.path / f"{k}.wav").is_file()}

    def ready(self) -> list[str]:
        """The keys whose clip matches today's line and voice."""
        lines = all_lines()
        return sorted(k for k, v in self.manifest.items() if k in lines and v == fingerprint(lines[k]))

    def missing(self) -> list[tuple[str, list[tuple[str, str]]]]:
        have = set(self.ready())
        return [(name, lines) for name, lines in batches() if any(k not in have for k, _ in lines)]

    def file(self, key: str) -> Optional[Path]:
        return self.path / f"{key}.wav" if key in self.ready() else None

    def left_today(self, today: date) -> int:
        if self.used.get("day") != today.isoformat():
            self.used = {"day": today.isoformat(), "count": 0}
        return max(0, daily_limit() - int(self.used.get("count", 0)))

    def _save(self) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / "manifest.json").write_text(json.dumps(self.manifest, indent=1, sort_keys=True))
        (self.path / "usage.json").write_text(json.dumps(self.used))

    async def make_missing(self, http: aiohttp.ClientSession, today: Optional[date] = None, recorder=record,
                           pause: float = PACE) -> int:
        """Record missing batches while today's allowance lasts, `pause` seconds apart. Returns how many lines got
        clips."""
        today = today or datetime.now(ZONE).date()
        made = 0
        for n, (name, lines) in enumerate(self.missing()):
            if not self.left_today(today):
                break
            if n:
                await asyncio.sleep(pause)
            self.used["count"] = int(self.used.get("count", 0)) + 1
            self._save()                                    # count the request even if the bot stops mid-way
            try:
                audio = await recorder(http, [t for _, t in lines])
            except Busy:
                log.warning("Announcer: Gemini's rate limit was hit; trying again in an hour")
                break
            clips = None
            if audio:
                try:
                    pcm, rate = pcm_of(audio)
                    clips = split_pcm(pcm, len(lines), rate)
                except (ValueError, wave.Error, EOFError):
                    clips = None
                if clips is None:
                    log.warning("Announcer: the %s recording didn't cut into %d lines; trying again later",
                                name, len(lines))
            if not clips:
                continue
            for (key, text), clip in zip(lines, clips):
                (self.path / f"{key}.wav").write_bytes(wav_bytes(clip, rate))
                self.manifest[key] = fingerprint(text)
            self._save()
            made += len(lines)
            log.info("Announcer: recorded the %s lines", name)
        return made


async def keep_recording(clips: Clips, on_change=None) -> None:
    """Runs while the bot does: makes missing clips now, and again each hour until every line has one
    (the allowance resets each day, Pacific time)."""
    # Say what it's doing at start: otherwise a missing key or a spent allowance looks like nothing happening.
    if not os.environ.get("GEMINI_API_KEY", "").strip():
        log.info("Announcer: no GEMINI_API_KEY, so the page uses the browser's voice")
        return
    if not clips.missing():
        log.info("Announcer: every line is recorded with the %s voice", voice())
        return
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as http:
        while clips.missing():
            left = clips.left_today(datetime.now(ZONE).date())
            log.info("Announcer: %d recordings to make with the %s voice, %d requests left today",
                     len(clips.missing()), voice(), left)
            try:
                if await clips.make_missing(http) and on_change:
                    on_change()
            except OSError as exc:
                log.warning("Announcer: couldn't save clips in %s (%s)", clips.path, exc)
            if not clips.missing():
                break
            await asyncio.sleep(3600)
