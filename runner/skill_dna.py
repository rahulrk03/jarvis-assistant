"""Skill DNA — detect when a skill drifts from its established behaviour.

Each run is fingerprinted by the *set of tools it used*. A per-skill baseline accumulates the tools
seen across clean runs (stored in ``<workspace>/baselines/<skill>.json``). When a run uses a tool the
skill has never used before — after the baseline is established — that's flagged as drift (e.g. a
read-only debugging skill suddenly calling ``Edit``). A runtime integrity check on the agent's own
behaviour, valuable for unattended/scheduled runs. Writes never raise into the request path.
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

MIN_RUNS = 5  # baseline isn't trusted (and drift isn't flagged) until this many clean runs
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def fingerprint(steps: list[dict]) -> list[str]:
    """The set of distinct tool names used in a run, sorted — the run's behavioural signature."""
    return sorted({s.get("tool") for s in (steps or []) if s.get("tool")})


def _path(skill: str) -> Path:
    return workspace_dir() / "baselines" / f"{_SAFE.sub('', skill or 'unknown')[:128]}.json"


def _load(skill: str) -> dict:
    try:
        return json.loads(_path(skill).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"tools": [], "runs": 0}


def check_drift(skill: str, fp: list[str], baseline: dict | None = None) -> dict:
    """Compare a run's fingerprint to the skill baseline. Returns
    ``{drift: bool, new_tools: [...]}`` — drift only once the baseline has ≥ MIN_RUNS runs."""
    base = baseline if baseline is not None else _load(skill)
    if int(base.get("runs", 0)) < MIN_RUNS:
        return {"drift": False, "new_tools": []}
    known = set(base.get("tools", []))
    new = [t for t in fp if t not in known]
    return {"drift": bool(new), "new_tools": new}


def update_baseline(skill: str, fp: list[str], now: float | None = None) -> dict:
    """Fold a clean run's fingerprint into the skill baseline (union of tools, run count). Returns
    the updated baseline. Never raises."""
    base = _load(skill)
    base["tools"] = sorted(set(base.get("tools", [])) | set(fp))
    base["runs"] = int(base.get("runs", 0)) + 1
    base["updated"] = round(time.time() if now is None else now, 3)
    try:
        atomic_write_text(_path(skill), json.dumps(base))
    except Exception as exc:  # noqa: BLE001
        log.warning("baseline write failed: %s", exc)
    return base


def accept_tools(skill: str, tools: list[str], now: float | None = None) -> dict:
    """Operator accepts drifted tools into the baseline — the close-the-loop for a legitimately
    evolved skill (drifted runs never reinforce the baseline, so without this a skill that
    gained a tool warned on EVERY run forever). Doesn't bump the run count: acceptance is a
    judgment, not evidence of a clean run. Returns the updated baseline."""
    base = _load(skill)
    base["tools"] = sorted(set(base.get("tools", [])) | {t for t in tools if t})
    base["accepted"] = sorted(set(base.get("accepted", [])) | {t for t in tools if t})
    base["updated"] = round(time.time() if now is None else now, 3)
    try:
        atomic_write_text(_path(skill), json.dumps(base))
    except Exception as exc:  # noqa: BLE001
        log.warning("baseline write failed: %s", exc)
    return base
