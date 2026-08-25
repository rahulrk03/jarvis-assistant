"""Advisory working-tree lock — stop two autonomous sessions corrupting one checkout.

The concurrency hazard we hit live: two Jarvis sessions whose runs mutate the **same git checkout**
(branch switches, commits, file writes) race on HEAD / index / working-tree and corrupt each other.
This is a cooperative advisory lock keyed on the checkout directory — a *write-enabled* run acquires
it before touching the tree; a second session's write run is **refused** (with a clear message) while
the first holds it. Read-only runs never take the lock (they can't corrupt git state).

Design choices that keep it safe:
  * **Lives outside the repo.** The lock file is `<JARVIS_WORKLOCK_DIR>/<hash-of-checkout>.json`,
    not inside the checkout, so it never shows up in `git status` or gets committed by accident.
  * **Self-healing.** A lock whose holder PID is dead, or older than ``STALE_SECONDS``, is stolen —
    a crashed run can't wedge the workspace forever.
  * **Reentrant.** The same session re-acquiring just refreshes its own lock.
  * **Fails OPEN.** Every operation returns success / no-op on any IO error, so a bug in the lock can
    only ever *add* protection — it can never block a legitimate run.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path

log = logging.getLogger("jarvis.bridge")

# A run holding the lock longer than this is assumed crashed → its lock is stealable.
STALE_SECONDS = 1800.0


def _lock_root(root: Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    return Path(os.environ.get("JARVIS_WORKLOCK_DIR") or (Path(tempfile.gettempdir()) / "jarvis-worklocks"))


def _lock_path(checkout, root: Path | None = None) -> Path:
    key = hashlib.sha1(str(Path(checkout).resolve()).encode("utf-8")).hexdigest()[:16]
    return _lock_root(root) / f"{key}.json"


def _alive(pid) -> bool:
    """Is ``pid`` a live process? Conservative: an unknown/odd pid is treated as not-alive so a
    stale lock from a dead run is reclaimable."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists but owned by another user
    except OSError:
        return False
    return True


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - missing / unreadable / corrupt → treat as no lock
        return None


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)  # atomic on the same filesystem


def holder(checkout, *, now: float | None = None, root: Path | None = None,
           stale: float = STALE_SECONDS) -> dict | None:
    """The current *live* holder of ``checkout``'s lock, or None (a dead/stale lock reads as free)."""
    now = time.time() if now is None else now
    cur = _read(_lock_path(checkout, root))
    if cur is None:
        return None
    if _alive(cur.get("pid")) and (now - float(cur.get("ts", 0))) < stale:
        return cur
    return None


def acquire(checkout, session: str, *, now: float | None = None, root: Path | None = None,
            stale: float = STALE_SECONDS) -> dict:
    """Try to take the lock for ``checkout`` on behalf of ``session``.

    Returns ``{"ok": True, "holder": None}`` when acquired (fresh, reentrant, or after reclaiming a
    dead/stale lock), or ``{"ok": False, "holder": <info>}`` when another live session holds it.
    Fails OPEN (``ok=True``) on any IO error — a lock bug must never block a real run.
    """
    now = time.time() if now is None else now
    try:
        path = _lock_path(checkout, root)
        cur = _read(path)
        if cur is not None:
            same_session = cur.get("session") == session
            live = _alive(cur.get("pid")) and (now - float(cur.get("ts", 0))) < stale
            if live and not same_session:
                return {"ok": False, "holder": cur}
            # ours, dead, or stale → fall through and (re)take it
        _write(path, {"session": session, "pid": os.getpid(), "ts": round(now, 3),
                      "checkout": str(checkout)})
        return {"ok": True, "holder": None}
    except Exception as exc:  # noqa: BLE001 - never let the guard break a run
        log.warning("worklock.acquire failed (failing open): %s", exc)
        return {"ok": True, "holder": None}


def release(checkout, session: str, *, root: Path | None = None) -> bool:
    """Release ``checkout``'s lock if ``session`` owns it. Returns True if a lock was removed."""
    try:
        path = _lock_path(checkout, root)
        cur = _read(path)
        if cur and cur.get("session") == session:
            path.unlink(missing_ok=True)
            return True
    except Exception as exc:  # noqa: BLE001
        log.warning("worklock.release failed: %s", exc)
    return False
