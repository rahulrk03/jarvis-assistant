"""Durable conversation transcripts — so sessions survive a refresh/restart.

Each completed turn (prompt + the assistant's response text + cost) is appended to a per-session
JSON file under ``<workspace>/sessions/<id>.json``. The bridge then exposes a list of past sessions
and their turns so the UI can show a history sidebar. The session id is sanitized to a safe basename
(it's a client UUID), so there's no path-escape surface; response text is capped to keep files small.
Writing never raises into the request path.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

from .fsio import atomic_write_text

from .skills_loader import workspace_dir

log = logging.getLogger("jarvis.bridge")

RESPONSE_CAP = 8000   # chars of assistant text stored per turn
TITLE_CAP = 80
_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]")  # client UUIDs are hex+hyphens; dots/slashes stripped


def _dir() -> Path:
    return workspace_dir() / "sessions"


def _safe_id(session_id: str) -> str:
    sid = _SAFE_ID.sub("", session_id or "")[:128]
    return sid or "default"


def _path(session_id: str) -> Path:
    return _dir() / f"{_safe_id(session_id)}.json"


def append_turn(session_id: str, *, prompt: str, response: str, cost: float | None,
                now: float | None = None) -> None:
    """Append one (prompt, response, cost, ts) turn to the session's transcript. Never raises."""
    now = time.time() if now is None else now
    turn = {"ts": round(now, 3), "prompt": (prompt or "")[:1000],
            "response": (response or "")[:RESPONSE_CAP], "cost": cost}
    try:
        path = _path(session_id)
        doc = {}
        if path.exists():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - corrupt → start fresh
                doc = {}
        doc.setdefault("id", _safe_id(session_id))
        doc.setdefault("started", round(now, 3))
        doc.setdefault("turns", [])
        if not isinstance(doc["turns"], list):
            doc["turns"] = []
        doc["turns"].append(turn)
        doc["updated"] = round(now, 3)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(doc))
    except Exception as exc:  # noqa: BLE001 - persistence must never break a turn
        log.warning("transcript append failed: %s", exc)


def list_sessions(limit: int = 50) -> list[dict]:
    """Summaries of stored sessions (id, title from first prompt, turn count, updated), newest first."""
    d = _dir()
    if not d.exists():
        return []
    out = []
    for f in d.glob("*.json"):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        turns = doc.get("turns") or []
        if not turns:
            continue
        # Title from the first HUMAN prompt — machine preambles ("[Resuming…", task
        # mandates) make the history list unreadable ("thing", "night", "[Resuming an…").
        _machine = ("[", "PRE-FLIGHT", "APPROVED", "NIGHT-SHIFT", "TICKET DRAFT")
        human = next((tu.get("prompt", "").strip() for tu in turns
                      if tu.get("prompt", "").strip()
                      and not tu["prompt"].strip().startswith(_machine)), "")
        title = (human or (turns[0].get("prompt") or "").strip()).replace("\n", " ")[:TITLE_CAP] \
            or "(untitled)"
        out.append({"id": doc.get("id", f.stem), "title": title, "turns": len(turns),
                    "updated": doc.get("updated", 0)})
    out.sort(key=lambda s: s.get("updated", 0), reverse=True)
    return out[:limit]


def read_session(session_id: str) -> dict | None:
    """Full transcript for one session, or None if absent/unreadable."""
    path = _path(session_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def resume_preamble(doc: dict | None, max_turns: int = 6) -> str:
    """A compact context block reconstructed from a stored transcript, so re-opening a past session
    can *continue* it: the agent (a fresh, stateless SDK session) is handed the last few turns as
    read-only context. Returns "" when there's nothing to resume. Pure — caller prepends it to the
    next user message (and logs the original message, not this preamble)."""
    turns = (doc or {}).get("turns") or []
    if not turns:
        return ""
    lines = ["[Resuming an earlier conversation. The turns below are prior context — do not "
             "re-answer them; continue from the new message that follows.]"]
    for t in turns[-max_turns:]:
        p = (t.get("prompt") or "").strip().replace("\n", " ")[:300]
        r = (t.get("response") or "").strip().replace("\n", " ")[:500]
        if p:
            lines.append(f"User: {p}")
        if r:
            lines.append(f"You: {r}")
    return "\n".join(lines) + "\n\n"
