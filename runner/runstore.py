"""Run replay store — the tool-call sequence of each run, for time-travel debugging + skill DNA.

Every run's ordered steps (tool name, a short input summary, ok/fail, timestamp) are written to
``<workspace>/runs/<run_id>.json``. The UI can scrub through them; the skill-DNA layer fingerprints
them to detect behavioural drift. Run ids are sanitized; writing never raises into the request path.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

from .skills_loader import workspace_dir

log = logging.getLogger("jarvis.bridge")

MAX_STEPS = 500
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def _dir() -> Path:
    return workspace_dir() / "runs"


def _safe(run_id: str) -> str:
    return _SAFE.sub("", run_id or "")[:128] or "run"


def record_run(run_id: str, *, session: str, skill: str | None, steps: list[dict],
               cost: float | None = None, now: float | None = None) -> None:
    """Persist one run's tool-call sequence. ``steps`` is a list of {tool, summary, ok}. Never raises."""
    now = time.time() if now is None else now
    doc = {"id": _safe(run_id), "session": session, "skill": skill, "ts": round(now, 3),
           "cost": cost, "steps": (steps or [])[:MAX_STEPS]}
    try:
        path = _dir() / f"{_safe(run_id)}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - replay capture must never break a turn
        log.warning("run record failed: %s", exc)


def list_runs(limit: int = 50) -> list[dict]:
    """Summaries (id, skill, steps count, ts) of stored runs, newest first."""
    d = _dir()
    if not d.exists():
        return []
    out = []
    for f in d.glob("*.json"):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        out.append({"id": doc.get("id", f.stem), "skill": doc.get("skill"),
                    "steps": len(doc.get("steps") or []), "ts": doc.get("ts", 0)})
    out.sort(key=lambda r: r.get("ts", 0), reverse=True)
    return out[:limit]


def read_run(run_id: str) -> dict | None:
    """Full step sequence for one run, or None if absent/unreadable."""
    path = _dir() / f"{_safe(run_id)}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
