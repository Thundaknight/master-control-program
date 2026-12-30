"""The light cycle announcer: its lines, cutting a batch recording into clips, and the daily request cap."""
import json
import math
import struct
from datetime import date

import pytest

from mcpbot import announcer as an
from tests.fakes import run

RATE = an.RATE


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("LIGHTCYCLE_VOICE", "LIGHTCYCLE_TTS_MODEL", "LIGHTCYCLE_TTS_PER_DAY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def speech(lengths, gap=1.0, rate=RATE):
    """Fake speech: a tone for each length in seconds, with `gap` seconds of quiet around and between them."""
    quiet = b"\0\0" * int(rate * gap)
    out = [quiet]
    for length in lengths:
        n = int(rate * length)
        out.append(struct.pack(f"<{n}h", *(int(8000 * math.sin(i / 8)) for i in range(n))))
        out.append(quiet)
    return b"".join(out)


def test_every_line_is_in_one_batch_and_there_are_eight_batches():
    lines, batches = an.all_lines(), an.batches()
    assert len(batches) == 8 <= an.daily_limit()
    keys = [k for _, batch in batches for k, _ in batch]
    assert sorted(keys) == sorted(lines) and len(keys) == len(set(keys))
    assert lines["self.orange.0"] == "Orange rider has derezzed itself!"
    assert all("{" not in text for text in lines.values())


def test_split_cuts_at_the_pauses():
    clips = an.split_pcm(speech([1.0, 0.6, 2.0]), 3)
    assert [round(len(c) / 2 / RATE, 1) for c in clips] == [1.2, 0.8, 2.2]      # each line plus 80 ms either side


def test_split_refuses_a_recording_with_too_few_pauses_or_odd_lengths():
    assert an.split_pcm(speech([1.0, 1.0]), 3) is None
    assert an.split_pcm(speech([1.0, 1.0], gap=0.2), 2) is None                   # pauses too short to be sure
    assert an.split_pcm(speech([1.0, 12.0]), 2) is None                           # far too long for one line
    assert an.split_pcm(b"\0\0" * RATE, 1) is None


def test_wav_round_trip():
    pcm = speech([0.5])
    assert an.pcm_of(an.wav_bytes(pcm)) == (pcm, RATE)
    assert an.pcm_of(pcm) == (pcm, RATE)                                          # headerless audio


def fake_recorder(calls, good=True):
    async def recorder(http, lines):
        calls.append(lines)
        return an.wav_bytes(speech([0.8] * len(lines))) if good else b"\0\0" * RATE
    return recorder


def test_makes_clips_within_the_daily_cap_and_keeps_them(tmp_path, monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_TTS_PER_DAY", "3")
    clips, calls = an.Clips(tmp_path), []
    made = run(clips.make_missing(None, date(2026, 12, 27), fake_recorder(calls), pause=0))
    assert len(calls) == 3 and made == sum(len(b) for _, b in an.batches()[:3])
    assert run(clips.make_missing(None, date(2026, 12, 27), fake_recorder(calls), pause=0)) == 0 and len(calls) == 3
    assert clips.file("count.0").is_file() and clips.file("win.white.0") is None
    again = an.Clips(tmp_path)                                    # after a restart
    assert again.ready() == clips.ready() and again.left_today(date(2026, 12, 27)) == 0
    run(again.make_missing(None, date(2026, 12, 28), fake_recorder(calls), pause=0))
    assert len(calls) == 6
    run(again.make_missing(None, date(2026, 12, 29), fake_recorder(calls), pause=0))
    assert len(calls) == 8 and not again.missing() and len(again.ready()) == len(an.all_lines())


def test_a_bad_recording_still_counts_and_is_tried_again(tmp_path, monkeypatch):
    monkeypatch.setenv("LIGHTCYCLE_TTS_PER_DAY", "2")
    clips, calls = an.Clips(tmp_path), []
    assert run(clips.make_missing(None, date(2026, 12, 27), fake_recorder(calls, good=False), pause=0)) == 0
    assert len(calls) == 2 and clips.left_today(date(2026, 12, 27)) == 0
    assert json.loads((tmp_path / "usage.json").read_text())["count"] == 2
    assert len(clips.missing()) == 8


def test_a_new_voice_makes_the_clips_again(tmp_path, monkeypatch):
    clips = an.Clips(tmp_path)
    run(clips.make_missing(None, date(2026, 12, 27), fake_recorder([]), pause=0))
    assert not clips.missing()
    monkeypatch.setenv("LIGHTCYCLE_VOICE", "Fenrir")
    assert clips.ready() == [] and len(clips.missing()) == 8 and clips.file("count.0") is None


def test_no_key_no_requests(tmp_path, caplog):
    clips = an.Clips(tmp_path)
    with caplog.at_level("INFO"):
        run(an.keep_recording(clips))                             # returns at once without a key
    assert clips.missing() and "no GEMINI_API_KEY" in caplog.text
    assert run(an.record(None, ["Three!"])) is None


class FakeResponse:
    def __init__(self, status, data):
        self.status, self.data = status, data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self.data

    async def text(self):
        return json.dumps(self.data)


class FakeHttp:
    def __init__(self, response):
        self.response, self.calls = response, []

    def post(self, url, json=None, headers=None):
        self.calls.append((url, json, headers))
        return self.response


def test_the_request_reads_only_the_lines_and_keeps_the_key_in_a_header(monkeypatch):
    import base64
    monkeypatch.setenv("GEMINI_API_KEY", "k" * 20)
    audio = b"\1\0" * 10
    http = FakeHttp(FakeResponse(200, {"candidates": [{"content": {"parts": [
        {"inlineData": {"mimeType": "audio/L16;rate=24000", "data": base64.b64encode(audio).decode()}}]}}]}))
    assert run(an.record(http, ["Three!", "Two!"])) == audio
    url, body, headers = http.calls[0]
    part = body["contents"][0]["parts"][0]
    assert part["text"] == "Three!" + an.GAP + "Two!" and part["speech_metadata"]["style"] == an.DEFAULT_STYLE
    assert body["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == "Alnilam"
    assert headers["x-goog-api-key"] == "k" * 20 and "k" * 20 not in url
    with pytest.raises(an.Busy):
        run(an.record(FakeHttp(FakeResponse(429, {"error": "busy"})), ["Three!"]))
    assert run(an.record(FakeHttp(FakeResponse(400, {"error": "bad voice"})), ["Three!"])) is None


def test_a_chosen_voice_and_style_go_in_the_request_and_remake_the_clips(monkeypatch):
    import base64
    monkeypatch.setenv("GEMINI_API_KEY", "k" * 20)
    before = an.fingerprint("Go!")
    monkeypatch.setenv("LIGHTCYCLE_VOICE", "Mako")
    monkeypatch.setenv("LIGHTCYCLE_TTS_STYLE", "High-energy, booming, theatrical game show host hyping up the studio")
    assert an.fingerprint("Go!") != before
    http = FakeHttp(FakeResponse(200, {"candidates": [{"content": {"parts": [
        {"inlineData": {"mimeType": "audio/L16;rate=24000", "data": base64.b64encode(b"\1\0").decode()}}]}}]}))
    run(an.record(http, ["Go!"]))
    body = http.calls[0][1]
    assert body["contents"][0]["parts"][0]["speech_metadata"]["style"].startswith("High-energy, booming")
    assert body["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == "Mako"


def test_recordings_are_spaced_out_and_a_rate_limit_stops_the_run(tmp_path, monkeypatch):
    waits, calls = [], []
    async def fake_sleep(seconds):
        waits.append(seconds)
    monkeypatch.setattr(an.asyncio, "sleep", fake_sleep)
    clips = an.Clips(tmp_path)
    run(clips.make_missing(None, date(2026, 12, 27), fake_recorder(calls)))
    assert len(calls) == 8 and waits == [an.PACE] * 7          # under Gemini's 3 requests a minute

    async def busy(http, lines):
        calls.append(lines)
        raise an.Busy()
    fresh = an.Clips(tmp_path / "b")
    assert run(fresh.make_missing(None, date(2026, 12, 27), busy, pause=0)) == 0
    assert len(calls) == 9 and len(fresh.missing()) == 8      # one try, then it waits for the next hour
