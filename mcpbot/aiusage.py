"""Gemini token usage: what each call cost, and which feature made it. No Discord calls.

Every Gemini reply carries `usageMetadata` (prompt, reply and thinking token counts). `telemetry.gemini_text`
hands it to `record`, which passes it to the recorder the bot sets at startup (the database). Nothing about the
prompt, the reply or any member is kept: only the counts, the model, the feature and the time.

All servers share one GEMINI_API_KEY, so usage is counted for the whole bot, not per server.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable, Iterable, Optional

from .grid import ZONE

log = logging.getLogger(__name__)

# The `label` each caller passes to gemini_text, and the name the AI Usage page shows for it.
FEATURES = {
    "Decrypt word": "Decrypt word",
    "Decrypt clue": "Decrypt clue",
    "Decrypt guess": "Decrypt guess check",
    "Grid Trivia": "Grid Trivia",
    "Firewall Breach": "Firewall Breach",
    "Telemetry": "Telemetry quips",
    "Status": "Bot status",
    "Rename check": "Rename check",
    "Rank up": "Rank-up lines",
    "Light cycles voice": "Light cycles announcer",
}
TOKEN_KEYS = ("prompt_tokens", "output_tokens", "thoughts_tokens", "total_tokens")

Recorder = Callable[..., Awaitable[Any]]
_recorder: Optional[Recorder] = None


def set_recorder(recorder: Optional[Recorder]) -> None:
    """The bot calls this with `db.add_ai_usage` once the database is open (None turns recording off)."""
    global _recorder
    _recorder = recorder


def feature_name(label: str) -> str:
    return FEATURES.get(label, label or "Other")


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def parse_usage(data: Any) -> dict[str, int]:
    """Token counts from a Gemini reply's `usageMetadata` (zeros when it has none). The total is Gemini's own
    when given, else the parts added up."""
    meta = data.get("usageMetadata") if isinstance(data, dict) else None
    meta = meta if isinstance(meta, dict) else {}
    prompt = _int(meta.get("promptTokenCount"))
    output = _int(meta.get("candidatesTokenCount"))
    thoughts = _int(meta.get("thoughtsTokenCount"))
    total = _int(meta.get("totalTokenCount")) or prompt + output + thoughts
    return {"prompt_tokens": prompt, "output_tokens": output, "thoughts_tokens": thoughts, "total_tokens": total}


def local_slot(when: Optional[datetime] = None) -> tuple[str, int]:
    """The Pacific day (ISO) and hour a call falls in."""
    local = (when or datetime.now(timezone.utc)).astimezone(ZONE)
    return local.date().isoformat(), local.hour


async def record(label: str, model: str, data: Any = None, ok: bool = True) -> None:
    """Log one call. Never raises: a broken log mustn't break the feature that called Gemini."""
    if _recorder is None:
        return
    try:
        await _recorder(feature=feature_name(label), model=model, ok=ok, **parse_usage(data))
    except Exception as exc:                                    # noqa: BLE001 - logging only
        log.warning("AI usage: couldn't log a Gemini call (%s)", type(exc).__name__)


def by_feature(rows: Iterable[Any]) -> dict[str, dict[str, int]]:
    """{feature: totals} from rows with `feature`, `calls`, `failed` and the token columns, largest first."""
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        slot = out.setdefault(r["feature"], {"calls": 0, "failed": 0, **{k: 0 for k in TOKEN_KEYS}})
        for k in ("calls", "failed", *TOKEN_KEYS):
            slot[k] += r[k] or 0
    return dict(sorted(out.items(), key=lambda kv: (-kv[1]["total_tokens"], -kv[1]["calls"], kv[0])))


def stacked_days(rows: Iterable[Any], days: list[date], features: list[str], key: str = "total_tokens"
                 ) -> dict[str, list[int]]:
    """One list per feature, one value per day, from rows with `day`, `feature` and `key`."""
    index = {d.isoformat(): i for i, d in enumerate(days)}
    out = {f: [0] * len(days) for f in features}
    for r in rows:
        i = index.get(r["day"])
        if i is not None and r["feature"] in out:
            out[r["feature"]][i] += r[key] or 0
    return out


def by_hour(rows: Iterable[Any], key: str = "total_tokens") -> list[int]:
    out = [0] * 24
    for r in rows:
        out[r["hour"]] += r[key] or 0
    return out


def tokens(n: float) -> str:
    """Short token count: 950, 12.4K, 3.1M."""
    n = float(n or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}".removesuffix(".0") + "M"
    if n >= 10_000:
        return f"{n / 1000:.0f}K"
    if n >= 1000:
        return f"{n / 1000:.1f}".removesuffix(".0") + "K"
    return f"{round(n):,}"
