"""The estate — every project Jarvis manages on this machine.

The registry (``projects.json`` at the repo root, or ``JARVIS_PROJECTS_FILE``) lists each
project: name, local path, and optional notes. ``discover()`` drafts the registry by scanning
configured roots for git repos so the operator never hand-types ten paths. ``sweep()`` walks
every registered project — uncommitted work, branch, last commit age, open PRs (best-effort
``gh``) — and distils the estate into prioritized morning-brief items. The latest sweep is
cached in ``workspace/estate_sweep.json`` so the brief reads it for free; the scheduler
refreshes it nightly.

Everything degrades gracefully: a missing registry, a moved repo, or no ``gh`` auth each cost
one skipped section, never an exception.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path

from .fsio import atomic_write_text

log = logging.getLogger("jarvis.bridge")

_REPO_ROOT = Path(os.environ.get("JARVIS_REPO_ROOT") or Path(__file__).resolve().parents[1])

# Roots scanned by discover(); override with JARVIS_PROJECT_ROOTS (colon-separated).
DEFAULT_ROOTS = ("~/Developer", "~/Documents/ai_poc", "~/Documents/Work")
MAX_DISCOVER = 40          # sanity ceiling on drafted registry size
GIT_TIMEOUT = 10           # seconds per git call — a wedged repo must not stall the sweep
GH_TIMEOUT = 8             # seconds per gh call
STALE_PR_DAYS = 3.0
STALE_WIP_DAYS = 2.0       # uncommitted changes older than this get flagged


def registry_path() -> Path:
    return Path(os.environ.get("JARVIS_PROJECTS_FILE") or (_REPO_ROOT / "projects.json"))


def load_registry() -> list[dict]:
    """The registered projects: [{name, path, notes?, jira?, sweep?:bool}]. [] when absent."""
    try:
        data = json.loads(registry_path().read_text(encoding="utf-8"))
        projects = data.get("projects") if isinstance(data, dict) else data
        out = []
        for p in projects or []:
            if isinstance(p, dict) and p.get("name") and p.get("path"):
                out.append(p)
        return out
    except FileNotFoundError:
        return []
    except Exception as exc:  # noqa: BLE001 — a corrupt registry must not break the brief
        log.warning("estate registry unreadable: %s", exc)
        return []


def save_registry(projects: list[dict]) -> None:
    atomic_write_text(registry_path(), json.dumps({"projects": projects}, indent=2) + "\n")


def discover(roots: list[str] | None = None) -> list[dict]:
    """Draft a registry by scanning the roots for git repos (one level deep). Existing
    registry entries are kept and deduped by resolved path — discovery only ever adds."""
    raw = roots or [r for r in (os.environ.get("JARVIS_PROJECT_ROOTS") or "").split(":") if r] \
        or list(DEFAULT_ROOTS)
    existing = load_registry()
    seen = {str(Path(p["path"]).expanduser().resolve()) for p in existing}
    found: list[dict] = list(existing)
    for root in raw:
        base = Path(root).expanduser()
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if len(found) >= MAX_DISCOVER:
                break
            try:
                if not child.is_dir() or not (child / ".git").exists():
                    continue
                resolved = str(child.resolve())
                if resolved in seen:
                    continue
                seen.add(resolved)
                found.append({"name": child.name, "path": str(child)})
            except OSError:
                continue
    return found


# --------------------------------------------------------------------------- sweep

def _run(cmd: list[str], cwd: str, timeout: int = GIT_TIMEOUT) -> str | None:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:  # noqa: BLE001 — missing binary / timeout / bad cwd
        return None


def sweep_project(project: dict, *, now: float | None = None, with_prs: bool = True) -> dict:
    """One project's health snapshot. Never raises; unreachable repos report reachable=False."""
    now = time.time() if now is None else now
    path = Path(project["path"]).expanduser()
    out: dict = {"name": project["name"], "path": str(path), "reachable": False}
    if not (path / ".git").exists():
        return out
    out["reachable"] = True

    branch = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], str(path))
    if branch:
        out["branch"] = branch
    status = _run(["git", "status", "--porcelain"], str(path))
    if status is not None:
        out["dirty_files"] = len([ln for ln in status.splitlines() if ln.strip()])
    last = _run(["git", "log", "-1", "--format=%ct"], str(path))
    if last and last.isdigit():
        out["last_commit_age_days"] = round((now - int(last)) / 86400.0, 1)
    # Unpushed local commits (only meaningful when an upstream exists).
    ahead = _run(["git", "rev-list", "--count", "@{u}..HEAD"], str(path))
    if ahead and ahead.isdigit():
        out["unpushed"] = int(ahead)

    if with_prs:
        prs = _run(["gh", "pr", "list", "--json", "title,createdAt,url", "--limit", "20"],
                   str(path), timeout=GH_TIMEOUT)
        if prs:
            try:
                parsed = json.loads(prs)
                import datetime as _dt
                items = []
                for pr in parsed:
                    age = None
                    try:
                        created = _dt.datetime.fromisoformat(
                            pr["createdAt"].replace("Z", "+00:00")).timestamp()
                        age = round((now - created) / 86400.0, 1)
                    except Exception:  # noqa: BLE001
                        pass
                    items.append({"title": pr.get("title"), "url": pr.get("url"),
                                  "age_days": age})
                out["open_prs"] = items
            except Exception:  # noqa: BLE001
                pass
    return out


def sweep(projects: list[dict] | None = None, *, now: float | None = None,
          with_prs: bool = True) -> dict:
    """Walk the whole estate. Returns {ts, projects: [snapshot…]}. Projects with
    ``"sweep": false`` in the registry are skipped."""
    now = time.time() if now is None else now
    projects = projects if projects is not None else load_registry()
    snaps = [sweep_project(p, now=now, with_prs=with_prs)
             for p in projects if p.get("sweep", True)]
    return {"ts": now, "projects": snaps}


def _sweep_cache(workspace: Path) -> Path:
    return workspace / "estate_sweep.json"


def write_sweep(workspace: Path, doc: dict) -> None:
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        atomic_write_text(_sweep_cache(workspace), json.dumps(doc, indent=2))
    except Exception as exc:  # noqa: BLE001
        log.warning("estate sweep cache write failed: %s", exc)


def read_sweep(workspace: Path) -> dict | None:
    try:
        return json.loads(_sweep_cache(workspace).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- engineer clone

def engineer_clone(project_path: str, dest_root: Path, task_id: str) -> dict:
    """An isolated clone of an estate project for a PR-bound change: cloned from the LOCAL
    working copy (fast, and never touches it), on a fresh ``jarvis/<task>`` branch, with
    ``origin`` re-pointed at the project's real GitHub remote so push + ``gh pr create``
    work. Returns {path, branch, origin}; raises RuntimeError when the project can't be
    cloned (no git, no origin remote)."""
    src = Path(project_path).expanduser()
    if not (src / ".git").exists():
        raise RuntimeError(f"not a git repo: {src}")
    origin = _run(["git", "remote", "get-url", "origin"], str(src))
    if not origin:
        raise RuntimeError(f"{src.name} has no 'origin' remote — nowhere to open a PR")
    dest = dest_root / "clones" / f"{src.name}-{task_id}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    branch = f"jarvis/{task_id}"
    for cmd in ((["git", "clone", "--quiet", str(src), str(dest)], str(dest.parent)),
                (["git", "checkout", "-q", "-b", branch], str(dest)),
                (["git", "remote", "set-url", "origin", origin], str(dest))):
        if _run(cmd[0], cmd[1], timeout=60) is None:
            raise RuntimeError(f"engineer clone failed at: {' '.join(cmd[0][:3])}")
    return {"path": dest, "branch": branch, "origin": origin}


# --------------------------------------------------------------------------- brief items

def brief_items(doc: dict | None, *, now: float | None = None, max_items: int = 3) -> list[dict]:
    """Distil a sweep into at most ``max_items`` prioritized brief items — the estate report.
    Quiet projects stay silent; only things needing the operator surface."""
    if not doc or not doc.get("projects"):
        return []
    now = time.time() if now is None else now
    if now - float(doc.get("ts") or 0) > 2 * 86400:
        return []  # a stale sweep is worse than none — don't report old news as current
    items: list[dict] = []
    for p in doc["projects"]:
        name = p.get("name", "?")
        if not p.get("reachable"):
            items.append({"priority": 4, "key": f"estate:gone:{name}",
                          "text": f"Project {name} is registered but its path is unreachable."})
            continue
        for pr in (p.get("open_prs") or []):
            age = pr.get("age_days")
            if age is not None and age >= STALE_PR_DAYS:
                items.append({"priority": 2, "key": f"estate:pr:{name}:{pr.get('title', '')[:40]}",
                              "text": f"{name}: PR “{pr.get('title', 'untitled')}” open "
                                      f"{int(age)} days with no merge.",
                              "url": pr.get("url")})
        dirty = p.get("dirty_files") or 0
        age_d = p.get("last_commit_age_days")
        if dirty and age_d is not None and age_d >= STALE_WIP_DAYS:
            items.append({"priority": 3, "key": f"estate:wip:{name}",
                          "text": f"{name} has {dirty} uncommitted file(s) untouched for "
                                  f"{int(age_d)} days — work left dangling?",
                          "skill": "assistant",
                          "action": f"Summarize the uncommitted changes in {p.get('path', name)} "
                                    "and suggest whether to commit, stash, or drop them."})
        unpushed = p.get("unpushed") or 0
        if unpushed >= 3:
            items.append({"priority": 3, "key": f"estate:unpushed:{name}",
                          "text": f"{name}: {unpushed} local commits not pushed."})
    items.sort(key=lambda i: i["priority"])
    return items[:max_items]
