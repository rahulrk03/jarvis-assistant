"""Cross-repo activity watcher — Jarvis notices the repetitive work you do OUTSIDE it.

The audit-log synthesis (`analytics.skill_candidates`) only sees prompts typed into Jarvis.
This module watches the operator's actual working surfaces on this machine — shell history
and git activity across the registered estate — and clusters repeated shapes into
"shall I take this over?" suggestions for the morning brief.

Sources (all local files, nothing leaves the machine):
  * zsh history (``~/.zsh_history``, extended or plain format) — repeated non-trivial
    command shapes (paths/numbers/dates masked, so ``pytest tests/test_a.py`` and
    ``pytest tests/test_b.py`` cluster together).
  * git log across estate repos — the operator's own recent commits, surfacing which
    projects are hot and repeated commit-message shapes (e.g. weekly "bump deps").

Suggestions go through the same suppression policy as every other recommendation, keyed
``act:<hash>`` — dismissed once, quiet for 14 days; three times, gone for good.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path

from .fsio import atomic_write_text

log = logging.getLogger("jarvis.bridge")


def _digest(text: str) -> str:
    """Stable 8-hex content key — builtin hash() is salted per process, so persisted
    dedup/dismissal keys built from it broke on every bridge restart."""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]

HISTORY_LINES = 3000          # how far back in shell history to look
MIN_COUNT = 4                 # a shape must repeat this often to be worth mentioning
GIT_TIMEOUT = 10
LOOKBACK_DAYS = 14

# Commands that repeat naturally and mean nothing — never suggest automating these.
TRIVIAL = re.compile(
    r"^(ls|ll|cd|pwd|clear|exit|history|cat|less|head|tail|which|man|echo"
    r"|git\s+(status|diff|log|add|commit|push|pull|checkout|switch|stash)"
    r"|vim?|nvim|code|open|brew\s+(update|upgrade)|source|\.)\b")
MIN_CMD_LEN = 12              # short commands are muscle memory, not toil


def _mask(cmd: str) -> str:
    """Normalize a command to its shape: absolute/relative paths, numbers, dates, and
    quoted strings collapse so parameter-only variants cluster."""
    s = cmd.strip()
    s = re.sub(r"([\"']).*?\1", "<str>", s)
    s = re.sub(r"(?:~|\.{1,2})?/[\w.\-/]+|\b[\w.\-]+/[\w.\-/]+", "<path>", s)
    s = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "<date>", s)
    s = re.sub(r"\b\d+\b", "<n>", s)
    return re.sub(r"\s+", " ", s)[:160]


def read_shell_history(path: Path | None = None, limit: int = HISTORY_LINES) -> list[str]:
    """Recent shell commands, oldest first. Handles zsh extended format (`: ts:0;cmd`)
    and plain lines; [] when unreadable."""
    p = path or Path(os.environ.get("JARVIS_SHELL_HISTORY")
                     or Path.home() / ".zsh_history")
    try:
        raw = p.read_bytes().decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — no history file → no signal
        return []
    cmds: list[str] = []
    for line in raw.splitlines()[-limit:]:
        m = re.match(r"^:\s*\d+:\d+;(.*)$", line)
        cmd = (m.group(1) if m else line).strip()
        if cmd:
            cmds.append(cmd)
    return cmds


def shell_patterns(commands: list[str], min_count: int = MIN_COUNT) -> list[dict]:
    """Cluster repeated non-trivial command shapes: [{shape, count, example}] by count desc."""
    shapes: Counter[str] = Counter()
    examples: dict[str, str] = {}
    for cmd in commands:
        if len(cmd) < MIN_CMD_LEN or TRIVIAL.match(cmd):
            continue
        shape = _mask(cmd)
        shapes[shape] += 1
        examples.setdefault(shape, cmd)
    return [{"shape": s, "count": n, "example": examples[s][:120]}
            for s, n in shapes.most_common(10) if n >= min_count]


def _git(args: list[str], cwd: str) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                           timeout=GIT_TIMEOUT)
        return r.stdout if r.returncode == 0 else None
    except Exception:  # noqa: BLE001
        return None


def repo_commit_shapes(projects: list[dict], *, now: float | None = None,
                       days: int = LOOKBACK_DAYS) -> list[dict]:
    """Repeated commit-message shapes across the estate in the lookback window —
    the 'you hand-roll this same change everywhere' signal. [{shape, count, repos}]."""
    now = time.time() if now is None else now
    shapes: Counter[str] = Counter()
    repos: dict[str, set] = {}
    for p in projects:
        path = Path(p.get("path", "")).expanduser()
        if not (path / ".git").exists():
            continue
        out = _git(["log", f"--since={days} days ago", "--format=%s", "--no-merges"],
                   str(path))
        for subject in (out or "").splitlines():
            subject = subject.strip()
            if len(subject) < 10:
                continue
            shape = _mask(subject)
            shapes[shape] += 1
            repos.setdefault(shape, set()).add(p["name"])
    return [{"shape": s, "count": n, "repos": sorted(repos[s])}
            for s, n in shapes.most_common(8) if n >= 3]


def brief_items(*, shell: list[dict] | None = None, commits: list[dict] | None = None,
                max_items: int = 2) -> list[dict]:
    """Turn watcher findings into 'shall I take this over?' brief items (suppression-keyed)."""
    items: list[dict] = []
    for s in (shell or []):
        key = f"act:sh:{_digest(s['shape'])}"
        items.append({
            "priority": 3, "key": key,
            "text": (f"You've run “{s['example']}” (or a variant) {s['count']}× recently — "
                     "shall I capture it as a skill and run it for you?"),
            "skill": "skill-builder",
            "action": (f"Draft a reusable skill wrapping this repeated shell task: "
                       f"`{s['example']}` (shape: {s['shape']})"),
        })
    for c in (commits or []):
        if len(c.get("repos", [])) < 2:
            continue  # single-repo commit rhythms are just normal work
        key = f"act:ci:{_digest(c['shape'])}"
        items.append({
            "priority": 3, "key": key,
            "text": (f"You've hand-made the same kind of change ({c['shape'][:70]}) "
                     f"{c['count']}× across {len(c['repos'])} repos — want me to handle "
                     "those estate-wide next time?"),
        })
    return items[:max_items]


def scan(projects: list[dict] | None = None, *, now: float | None = None) -> dict:
    """One full watcher pass (used by the API and the scheduler's sweep)."""
    shell = shell_patterns(read_shell_history())
    commits = repo_commit_shapes(projects or [], now=now)
    return {"ts": (time.time() if now is None else now), "shell": shell, "commits": commits,
            "items": brief_items(shell=shell, commits=commits)}


# The git walk across ten repos is too slow for every brief open, so the nightly sweep
# caches a scan here and the brief reads it for free.
def write_cache(workspace: Path, doc: dict) -> None:
    try:
        import json
        workspace.mkdir(parents=True, exist_ok=True)
        atomic_write_text(workspace / "activity.json", json.dumps(doc, indent=2))
    except Exception as exc:  # noqa: BLE001
        log.warning("activity cache write failed: %s", exc)


def read_cache(workspace: Path) -> dict | None:
    try:
        import json
        return json.loads((workspace / "activity.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
