"""Calendar-aware pre-flight — the night before a demo, Jarvis checks the ground.

The scan already *mentions* upcoming calendar events; this closes the gap between
knowing and acting. When an event inside the pre-flight window (~36h) names a known
entity — a client, an estate project — a read-only investigation task is queued for the
overnight window before it, once per event: "client demo Thursday" → Wednesday night
a health-check task runs and anything broken is in Thursday's brief BEFORE the room.

Matching is deliberately literal (whole-word entity name in the event summary) and the
per-event dedupe ledger (``workspace/preflight.json``) means one event = one task ever,
however many scans see it. No calendar configured → no-op, like every integration.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

from .fsio import atomic_write_text

log = logging.getLogger("jarvis.bridge")

STATE = "preflight.json"       # {done: {event_key: epoch_queued}}
WINDOW_DAYS = 1.5              # only events this close get a pre-flight


def _state_path(workspace: Path) -> Path:
    return workspace / STATE


def _load_done(workspace: Path) -> dict:
    try:
        data = json.loads(_state_path(workspace).read_text(encoding="utf-8"))
        return data.get("done", {}) if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _mark_done(workspace: Path, key: str, now: float) -> None:
    done = _load_done(workspace)
    done[key] = round(now, 3)
    # Prune entries older than 30 days — the ledger tracks upcoming events, not history.
    done = {k: v for k, v in done.items() if now - float(v) < 30 * 86400.0}
    try:
        atomic_write_text(_state_path(workspace), json.dumps({"done": done}, indent=2))
    except Exception as exc:  # noqa: BLE001
        log.warning("preflight state write failed: %s", exc)


def plan(events: list[dict], known: list[str], *, now: float) -> list[dict]:
    """Which events deserve a pre-flight: within WINDOW_DAYS and naming a known entity
    (whole-word, case-insensitive). Pure. Returns [{key, entity, summary, in_days}]."""
    out: list[dict] = []
    names = [n for n in known if n and len(n) >= 3]
    for e in events or []:
        days = float(e.get("in_days", 99))
        summary = str(e.get("summary") or "")
        if not summary or days > WINDOW_DAYS or days < 0:
            continue
        hit = next((n for n in names
                    if re.search(rf"\b{re.escape(n)}\b", summary, re.I)), None)
        if not hit:
            continue
        # The key includes the event's calendar DAY — a recurring "client demo" gets a
        # fresh pre-flight per occurrence, not one ever.
        event_day = int((now + days * 86400.0) // 86400.0)
        out.append({"key": f"pf:{event_day}:{summary[:60]}", "entity": hit,
                    "summary": summary, "in_days": days})
    return out


def ensure_tasks(workspace: Path, events: list[dict], known: list[str],
                 *, now: float | None = None) -> list[dict]:
    """Queue one read-only pre-flight task per qualifying event (dedupe ledger — an event
    is pre-flighted once, however many scans see it). Returns the queued task dicts."""
    from . import tasks
    now = time.time() if now is None else now
    done = _load_done(workspace)
    created: list[dict] = []
    for p in plan(events, known, now=now):
        if p["key"] in done:
            continue
        when = "today" if p["in_days"] < 1 else "tomorrow"
        # Overnight window if there's still a night before the event; else as soon as the
        # scheduler looks — a same-day event can't wait for 02:00 tomorrow.
        night = tasks.tonight(now)
        run_at = night if (now + p["in_days"] * 86400.0) > night else now
        t = tasks.enqueue(
            workspace,
            f"PRE-FLIGHT for “{p['summary']}” ({when}): run a read-only health check of "
            f"everything related to {p['entity']} — recent run history, memory notes, open "
            f"issues/PRs, anything unresolved or broken. Surface what the operator should "
            f"know BEFORE this event, most critical first.",
            run_at=run_at, source="preflight", now=now)
        _mark_done(workspace, p["key"], now)
        created.append(t)
        log.info("preflight queued for %r (entity=%s, run_at=%s)",
                 p["summary"], p["entity"], run_at)
    return created
