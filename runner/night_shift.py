"""The night shift — Jarvis ships small fixes while the operator sleeps.

A nightly system task (kind ``night_shift``) that turns the autonomy plumbing into
delivered work product: pick a couple of estate repos (least-recently-assessed first),
run a bounded READ-ONLY assessment over each ("find ONE small, high-confidence fix a PR
could deliver"), and queue a ``repo-engineer`` task per confident finding. The engineer
leg is the existing, already-gated path: isolated clone → change → verify → push →
``gh pr create`` — and headless dispatch still requires the ``open_pr`` autonomy grant,
so without a standing grant the fix parks in the approval inbox instead of shipping
silently. The morning brief then reads: what was assessed, what was queued, which PRs
opened overnight.

Assessment is deliberately static: the read posture's Bash allowlist is git/gh-only, so
the assessor reads code, dirty state, and recent history — it cannot run test suites.
Verification (pytest / npm test) happens in the engineer leg, which has those commands.

Knobs: ``JARVIS_NIGHT_SHIFT`` (schedule, default daily@02:30, ``off`` disables) ·
``JARVIS_NIGHT_REPOS`` (repos assessed per night, default 2) · ``JARVIS_NIGHT_FIXES``
(max fix tasks queued per night, default 2) · ``JARVIS_NIGHT_ASSESS_USD`` /
``JARVIS_NIGHT_FIX_USD`` (per-run budgets).
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from .fsio import atomic_write_text

log = logging.getLogger("jarvis.bridge")

# {assessed: {repo_path: epoch}, prs: {url: {repo, ts, state}}}
STATE = "night_shift.json"
FIX_BLOCK = re.compile(r"```fix-task\s*\n(.*?)```", re.DOTALL)
GH_TIMEOUT = 8
RECONCILE_CAP = 10                 # gh calls per shift — bounded, best-effort
PAUSE_MARGIN = 2                   # closed-unmerged exceeding merged by this pauses a repo
STALE_DAYS = 21                    # an open PR ignored this long stops being reconciled
PRUNE_DAYS = 90                    # terminal ledger entries drop after this


def schedule() -> str:
    return os.environ.get("JARVIS_NIGHT_SHIFT", "daily@02:30").strip().lower()


def repos_per_night() -> int:
    return max(1, int(os.environ.get("JARVIS_NIGHT_REPOS", "2") or 2))


def max_fixes() -> int:
    return max(0, int(os.environ.get("JARVIS_NIGHT_FIXES", "2") or 2))


def assess_budget() -> float:
    return float(os.environ.get("JARVIS_NIGHT_ASSESS_USD", "0.50") or 0.5)


def fix_budget() -> float:
    return float(os.environ.get("JARVIS_NIGHT_FIX_USD", "2.0") or 2.0)


def _state_path(workspace: Path) -> Path:
    return workspace / STATE


def _load_state(workspace: Path) -> dict:
    try:
        data = json.loads(_state_path(workspace).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — missing/corrupt → start fresh
        return {}


def _save_state(workspace: Path, state: dict) -> None:
    try:
        atomic_write_text(_state_path(workspace), json.dumps(state, indent=2))
    except Exception as exc:  # noqa: BLE001
        log.warning("night-shift state write failed: %s", exc)


def mark_assessed(workspace: Path, repo_path: str, now: float | None = None) -> None:
    state = _load_state(workspace)
    state.setdefault("assessed", {})[str(repo_path)] = round(
        time.time() if now is None else now, 3)
    _save_state(workspace, state)


# --- the outcome loop: the shift learns from what the operator does with its PRs ----------------

def record_pr(workspace: Path, repo_path: str, url: str, now: float | None = None) -> None:
    """A night-sourced fix task opened a PR — remember it so later shifts can learn its fate."""
    state = _load_state(workspace)
    state.setdefault("prs", {})[url] = {
        "repo": str(repo_path), "ts": round(time.time() if now is None else now, 3),
        "state": "open"}
    _save_state(workspace, state)
    log.info("night shift: tracking PR %s (%s)", url, Path(repo_path).name)


def reconcile_prs(workspace: Path, runner=subprocess.run,
                  now: float | None = None) -> dict:
    """Check the fate of tracked open PRs (best-effort ``gh pr view``, bounded). MERGED and
    CLOSED are terminal; a repo whose closures outpace its merges by PAUSE_MARGIN gets
    paused. Newest PRs first — with >RECONCILE_CAP open, the same stale ten must not starve
    every newer PR forever; PRs ignored past STALE_DAYS stop being queried (neutral fate),
    and terminal entries eventually prune so the ledger can't grow without bound.
    Returns {merged: [...], closed: [...]} — the URLs that changed this pass."""
    now = time.time() if now is None else now
    state = _load_state(workspace)
    prs: dict = state.get("prs") or {}
    changed: dict = {"merged": [], "closed": []}
    dirty = False
    for url, rec in list(prs.items()):
        age = now - float(rec.get("ts") or 0)
        if rec.get("state") == "open" and age > STALE_DAYS * 86400.0:
            rec["state"] = "stale"      # ignored ≠ rejected — stop querying, count nothing
            dirty = True
        elif rec.get("state") in ("merged", "closed", "stale") and age > PRUNE_DAYS * 86400.0:
            prs.pop(url, None)
            dirty = True
    open_prs = sorted(((u, r) for u, r in prs.items() if r.get("state") == "open"),
                      key=lambda ur: -float(ur[1].get("ts") or 0))[:RECONCILE_CAP]
    for url, rec in open_prs:
        try:
            out = runner(["gh", "pr", "view", url, "--json", "state", "-q", ".state"],
                         capture_output=True, text=True, timeout=GH_TIMEOUT)
            gh_state = (out.stdout or "").strip().upper() if out.returncode == 0 else ""
        except Exception:  # noqa: BLE001 — no gh / offline → try again next shift
            gh_state = ""
        if gh_state == "MERGED":
            rec["state"] = "merged"
            changed["merged"].append(url)
        elif gh_state == "CLOSED":
            rec["state"] = "closed"
            changed["closed"].append(url)
    if changed["merged"] or changed["closed"] or dirty:
        _save_state(workspace, state)
    return changed


def repo_outcomes(workspace: Path) -> dict:
    """Per-repo merged/closed tally over every tracked PR: {repo_path: {merged, closed}}."""
    out: dict = {}
    for rec in (_load_state(workspace).get("prs") or {}).values():
        tally = out.setdefault(rec.get("repo", ""), {"merged": 0, "closed": 0})
        if rec.get("state") in ("merged", "closed"):
            tally[rec["state"]] += 1
    return out


def paused_repos(workspace: Path) -> set[str]:
    """Repos whose night fixes the operator keeps closing unmerged — the shift backs off
    (they re-earn attention when a merge shifts the balance, or via 'night': true intent)."""
    return {repo for repo, t in repo_outcomes(workspace).items()
            if t["closed"] >= t["merged"] + PAUSE_MARGIN}


def pick_repos(registry: list[dict], workspace: Path, *, count: int | None = None) -> list[dict]:
    """The repos to assess tonight: registered, present on disk, not opted out
    (``night: false`` in projects.json), not outcome-paused (their PRs keep getting closed
    unmerged), least-recently-assessed first — so the rotation covers the whole estate over
    successive nights instead of hammering the same repo."""
    count = repos_per_night() if count is None else count
    assessed = _load_state(workspace).get("assessed", {})
    paused = paused_repos(workspace)
    candidates = [
        p for p in registry
        if p.get("night", True) is not False
        and str(p["path"]) not in paused
        and Path(p["path"]).expanduser().is_dir()
    ]
    candidates.sort(key=lambda p: float(assessed.get(str(p["path"]), 0.0)))
    return candidates[:count]


def assess_prompt(name: str) -> str:
    return (
        f"NIGHT-SHIFT ASSESSMENT of the repo '{name}' (your cwd — READ-ONLY; you cannot run "
        "tests or write files in this pass).\n\n"
        "Look for ONE small, high-confidence improvement that a pull request could deliver "
        "tonight without a human answering questions first. Good candidates: a clear bug in "
        "recently-touched code, a broken/stale README or doc section, a missing edge-case "
        "guard, dead code behind an obvious removal, a TODO whose fix is fully determined by "
        "the surrounding code. Read the code, `git status`, and recent `git log` to ground "
        "your pick.\n\n"
        "REJECT anything that: needs a product decision, touches configuration/secrets/CI "
        "permissions, is a large refactor, or you are less than ~90% sure is correct AND "
        "wanted. An empty night is a fine outcome.\n\n"
        "If (and only if) you found a qualifying fix, END your reply with exactly one fenced "
        "block:\n"
        "```fix-task\n"
        '{"title": "<≤80-char imperative summary>", "prompt": "<the full, self-contained '
        "mandate for an engineer agent working in a fresh clone: what to change, in which "
        "files, how to verify (which test command), and what the PR description should "
        'say>"}\n'
        "```\n"
        "Otherwise end with the single line: NOTHING TONIGHT"
    )


def parse_fix(text: str) -> dict | None:
    """The assessment's ```fix-task block as {title, prompt}, or None (no/invalid block)."""
    m = FIX_BLOCK.search(text or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except Exception:  # noqa: BLE001 — a malformed block is a no-op night, not an error
        log.warning("night shift: unparseable fix-task block")
        return None
    title = str(data.get("title") or "").strip()[:120]
    prompt = str(data.get("prompt") or "").strip()
    if not title or len(prompt) < 40:  # a real mandate is never a one-liner
        return None
    return {"title": title, "prompt": prompt[:4000]}
