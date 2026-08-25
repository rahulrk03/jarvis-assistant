"""Recommendation repetition policy — so suggestions feel like wisdom, not nagging.

When the operator dismisses a proactive suggestion (a briefing item), we remember it. The policy:

  1st surfacing            → shown (wisdom)
  dismissed, <14 days      → suppressed
  re-surfaced after 14 days → shown again (reminder)
  dismissed 3 times        → dropped permanently

State lives in ``<workspace>/briefs/dismissed.json`` keyed by a stable item key. All pure-ish and
unit-testable (``now`` is injected); writes never raise into the request path.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from .fsio import atomic_write_text
from .skills_loader import workspace_dir

log = logging.getLogger("jarvis.bridge")

COOLDOWN_DAYS = 14
PERMANENT_AFTER = 3  # dismissals before a suggestion is dropped for good
DAY = 86400.0


def _path() -> Path:
    return workspace_dir() / "briefs" / "dismissed.json"


def _tuning_path() -> Path:
    return workspace_dir() / "briefs" / "tuning.json"


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing/corrupt → empty
        return {}


def _save(data: dict) -> None:
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps(data))
    except Exception as exc:  # noqa: BLE001
        log.warning("dismissed.json write failed: %s", exc)


def record_dismissal(key: str, now: float | None = None) -> None:
    """Mark a suggestion key as dismissed (increments its count, stamps the time)."""
    if not key:
        return
    now = time.time() if now is None else now
    data = _load()
    rec = data.get(key) or {"count": 0}
    rec["count"] = int(rec.get("count", 0)) + 1
    rec["at"] = round(now, 3)
    data[key] = rec
    _save(data)
    _bump(_rec_type(key), "dismissed")


# --- Self-calibrating volume: louder on suggestions you act on, quieter on ones you dismiss ----

LOUDER_AT = 0.8     # act-on ratio at/above which a recommendation type speaks up more
QUIETER_AT = 0.4    # at/below which it goes quieter


def _rec_type(key: str) -> str:
    """The recommendation *type* — the key's prefix before the first ':' ("pr", "synth", "pat", …)."""
    return (key or "").split(":", 1)[0] or "misc"


def _load_tuning() -> dict:
    try:
        return json.loads(_tuning_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing/corrupt → empty
        return {}


def _bump(rec_type: str, field: str) -> None:
    if not rec_type:
        return
    data = _load_tuning()
    rec = data.get(rec_type) or {"acted": 0, "dismissed": 0}
    rec[field] = int(rec.get(field, 0)) + 1
    data[rec_type] = rec
    try:
        p = _tuning_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps(data))
    except Exception as exc:  # noqa: BLE001
        log.warning("tuning.json write failed: %s", exc)


def record_action(key: str) -> None:
    """Record that the operator *acted on* a suggestion (tapped its action) — the positive signal
    that balances dismissals when calibrating how loud a recommendation type should be."""
    _bump(_rec_type(key), "acted")


def volume(rec_type: str, data: dict | None = None) -> str:
    """How loud a recommendation type should be, from its acted/dismissed history:
    "louder" (you act on ≥80%), "quieter" (≤40%), else "normal". Used to rank/gate briefing items."""
    rec = (data if data is not None else _load_tuning()).get(rec_type)
    if not rec:
        return "normal"
    acted, dismissed = int(rec.get("acted", 0)), int(rec.get("dismissed", 0))
    total = acted + dismissed
    if total < 3:
        return "normal"  # not enough signal yet
    ratio = acted / total
    if ratio >= LOUDER_AT:
        return "louder"
    if ratio <= QUIETER_AT:
        return "quieter"
    return "normal"


def volumes(now: float | None = None) -> dict:
    """All recommendation types → their current volume, from one read (for the briefing/UI)."""
    data = _load_tuning()
    return {t: volume(t, data) for t in data}


def is_suppressed(key: str, now: float | None = None, data: dict | None = None) -> bool:
    """True if this suggestion should be hidden right now (in cooldown, or permanently dropped)."""
    now = time.time() if now is None else now
    rec = (data if data is not None else _load()).get(key)
    if not rec:
        return False
    if int(rec.get("count", 0)) >= PERMANENT_AFTER:
        return True
    at = rec.get("at")
    return isinstance(at, (int, float)) and (now - at) < COOLDOWN_DAYS * DAY


def suppressed_keys(keys: list[str], now: float | None = None) -> set[str]:
    """Of the given candidate keys, the subset currently suppressed (one file read)."""
    data = _load()
    return {k for k in keys if is_suppressed(k, now, data)}


def suppressor(now: float | None = None):
    """Return a predicate ``key -> bool`` backed by a single load of the dismissal state — so the
    briefing can filter items inline in one pass."""
    now = time.time() if now is None else now
    data = _load()
    return lambda key: is_suppressed(key, now, data)
