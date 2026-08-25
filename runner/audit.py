"""Append-only audit trail of completed turns.

Every finished turn (the bridge's ``done`` event) is written as one JSON line to
``<workspace>/audit.jsonl`` — skill, truncated prompt, cost, token counts, turn count, subtype,
timestamp. This is the durable record that transient Docker logs lose on restart, and the data
source for the intelligence flywheel (run history, pattern recognition, pre-run cost estimates).

Safety: the prompt is truncated to PROMPT_CAP chars and the response text is never stored — the
log is for cost/usage accounting, not transcript capture. Writing never raises into the request
path: a failed append is logged and swallowed so it can't break a turn.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

from .skills_loader import workspace_dir

log = logging.getLogger("jarvis.bridge")

PROMPT_CAP = 200  # only the first N chars of the prompt are stored (no secrets / no full text)
# Rotation: past this size the older lines move to audit.jsonl.1 (one generation kept) and the
# live file keeps the newest KEEP_LINES — so analytics windows (tail ≤1000) stay continuous
# while the hot file stops growing forever.
MAX_BYTES = int(float(os.environ.get("JARVIS_AUDIT_MAX_MB", "5")) * 1_000_000)
KEEP_LINES = 1000


def audit_path() -> Path:
    """Where the JSONL log lives. Defaults to ``<workspace>/audit.jsonl``; override with
    JARVIS_AUDIT_PATH (e.g. to point at a mounted volume)."""
    override = os.environ.get("JARVIS_AUDIT_PATH")
    return Path(override).expanduser() if override else workspace_dir() / "audit.jsonl"


def _rotate(path: Path) -> None:
    """Move all but the newest KEEP_LINES lines to ``<path>.1`` (replacing the previous
    generation). Every reader windows through tail(≤1000), so the live file keeping exactly
    that much history makes rotation invisible to the flywheel."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    if len(lines) <= KEEP_LINES:
        return  # a few huge lines, not many lines — nothing sensible to split off
    older, newer = lines[:-KEEP_LINES], lines[-KEEP_LINES:]
    archive = path.with_suffix(path.suffix + ".1")
    archive.write_text("".join(older), encoding="utf-8")
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text("".join(newer), encoding="utf-8")
    os.replace(tmp, path)
    log.info("audit log rotated: %d lines archived to %s", len(older), archive.name)


def _append(entry: dict) -> None:
    """Append one JSON line to the audit log. Never raises — a failed write is logged and dropped."""
    try:
        path = audit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if path.stat().st_size > MAX_BYTES:
            _rotate(path)
    except Exception as exc:  # noqa: BLE001 - auditing must never break a turn
        log.warning("audit append failed: %s", exc)


def record(*, session_id: str, skill: str | None, prompt: str, done: dict) -> None:
    """Append one audit line for a completed turn. ``done`` is the bridge's done event (carries
    cost/session_cost/turns/in_tokens/out_tokens/subtype/is_error). Never raises."""
    _append({
        "ts": round(time.time(), 3),
        "type": "turn",
        "session": session_id,
        "skill": skill,
        "prompt": (prompt or "")[:PROMPT_CAP],
        "cost": done.get("cost"),
        "session_cost": done.get("session_cost"),
        "turns": done.get("turns"),
        "in_tokens": done.get("in_tokens"),
        "out_tokens": done.get("out_tokens"),
        "subtype": done.get("subtype"),
        "is_error": done.get("is_error"),
    })


def record_feedback(*, session_id: str, turn_id: str, signal: str) -> str:
    """Append a thumbs up/down signal for a turn. Returns the normalized signal ("up"/"down").
    The cheapest calibration signal there is — which answers the operator valued."""
    norm = "up" if str(signal).lower() in ("up", "1", "good", "positive", "true") else "down"
    _append({"ts": round(time.time(), 3), "type": "feedback",
             "session": session_id, "turn": turn_id, "signal": norm})
    return norm


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2


def estimate(skill: str | None, prompt_len: int = 0) -> dict:
    """Estimate this turn's cost from past runs of the same skill in the audit log. Returns
    ``{n, low, median, high}`` (dollars) or ``{n: 0}`` when there isn't enough history.

    Buckets by skill, then — if the current prompt length is known and enough same-skill history
    exists — narrows to runs of similar length (within 2x) so a one-liner isn't priced like a
    paragraph. ``low``/``high`` are median ∓/± one standard deviation, clamped at zero."""
    rows = [e for e in tail(1000)
            if e.get("skill") == skill and not e.get("is_error") and isinstance(e.get("cost"), (int, float))]
    if prompt_len and len(rows) >= 6:
        band = [e for e in rows if e.get("prompt") is not None
                and 0.5 * prompt_len <= max(1, len(e["prompt"])) <= 2 * prompt_len]
        if len(band) >= 3:
            rows = band
    costs = [float(e["cost"]) for e in rows]
    if len(costs) < 2:
        return {"n": len(costs)}
    med = _median(costs)
    mean = sum(costs) / len(costs)
    sd = (sum((c - mean) ** 2 for c in costs) / len(costs)) ** 0.5
    return {"n": len(costs), "low": round(max(0.0, med - sd), 4),
            "median": round(med, 4), "high": round(med + sd, 4)}


# One parse of the file per change: a single brief/chat turn calls tail() up to ~5×
# (estimates, patterns, self-improve, A/B, scans), and each call re-read + re-parsed the whole
# log. Keyed on (path, mtime_ns, size) so any writer — this process or another — invalidates.
_tail_cache: dict = {"key": None, "entries": []}


def tail(n: int = 100) -> list[dict]:
    """Return the most recent ``n`` audit entries (oldest→newest), skipping malformed lines.
    Empty list if the log doesn't exist yet."""
    path = audit_path()
    try:
        st = path.stat()
    except FileNotFoundError:
        return []
    except Exception as exc:  # noqa: BLE001
        log.warning("audit read failed: %s", exc)
        return []
    key = (str(path), st.st_mtime_ns, st.st_size)
    if _tail_cache["key"] != key:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except Exception as exc:  # noqa: BLE001
            log.warning("audit read failed: %s", exc)
            return []
        entries: list[dict] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        _tail_cache["key"] = key
        _tail_cache["entries"] = entries
    return _tail_cache["entries"][-n:]
