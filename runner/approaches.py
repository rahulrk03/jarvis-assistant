"""Approach arm memory — the A/B loop finally has a B.

``intel.ab_suggestion`` tells the agent a mixed-record task deserves "a materially
different approach" — but nothing recorded which approaches were already tried, so the
next attempt could re-run the same failed arm forever. This ledger closes it:

  * When the A/B note is injected, the agent is told what was ALREADY TRIED (and how each
    went), and asked to end its reply with one ``APPROACH: <one line>`` describing the arm
    it took this time.
  * On ``done``, ``extract_approach()`` pulls that line and ``record()`` files it with the
    outcome under the task's (skill, normalized-prompt-shape) key.

Stored in ``workspace/approaches.json``, capped per key. Pure helpers + one tiny store.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

from .analytics import _normalize_prompt
from .fsio import atomic_write_text

log = logging.getLogger("jarvis.bridge")

STORE = "approaches.json"
MAX_PER_KEY = 8
APPROACH_LINE = re.compile(r"^APPROACH:\s*(.{5,200})$", re.MULTILINE)

# Appended to the A/B note so the arm gets captured for next time.
CAPTURE_NOTE = ("End your reply with one line 'APPROACH: <one short line naming the approach "
                "you took this time>' so future attempts know what has been tried.")


def _key(skill: str, prompt: str) -> str | None:
    shape = _normalize_prompt(prompt)
    return f"{skill}|{shape}" if shape else None


def _path(workspace: Path) -> Path:
    return workspace / STORE


def _load(workspace: Path) -> dict:
    try:
        data = json.loads(_path(workspace).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def tried(workspace: Path, skill: str, prompt: str) -> list[dict]:
    """Arms already tried for this task shape: [{ts, approach, ok}], oldest first."""
    key = _key(skill, prompt)
    return list(_load(workspace).get(key, [])) if key else []


def record(workspace: Path, skill: str, prompt: str, approach: str, ok: bool,
           now: float | None = None) -> None:
    """File one tried arm with its outcome. Never raises."""
    key = _key(skill, prompt)
    approach = (approach or "").strip()
    if not key or not approach:
        return
    data = _load(workspace)
    arms = data.setdefault(key, [])
    arms.append({"ts": round(time.time() if now is None else now, 3),
                 "approach": approach[:200], "ok": bool(ok)})
    data[key] = arms[-MAX_PER_KEY:]
    if len(data) > 200:  # unbounded keys are the only growth vector — drop the stalest shape
        oldest = min(data, key=lambda k: max((a.get("ts", 0) for a in data[k]), default=0))
        data.pop(oldest, None)
    try:
        atomic_write_text(_path(workspace), json.dumps(data, indent=2))
    except Exception as exc:  # noqa: BLE001
        log.warning("approach ledger write failed: %s", exc)


def extract_approach(text: str) -> str | None:
    """The reply's 'APPROACH: …' line (last one wins), or None."""
    matches = APPROACH_LINE.findall(text or "")
    return matches[-1].strip() if matches else None


def note_lines(arms: list[dict]) -> str:
    """The 'already tried' block for the A/B note ('' when no arms are on file)."""
    if not arms:
        return ""
    lines = [f"  {i}. {'worked' if a.get('ok') else 'FAILED'}: {a.get('approach', '')}"
             for i, a in enumerate(arms, 1)]
    return ("Approaches already tried for this exact kind of task:\n" + "\n".join(lines)
            + "\n  Do NOT repeat a FAILED approach; prefer something none of these tried.")
