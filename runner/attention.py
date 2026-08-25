"""The attention queue — the ONE channel for "tell the operator" items.

Before this, five independent producers (anomaly scan, overnight task reports, estate sweep,
activity watcher, self-improvement) each had a bespoke store the brief endpoint stitched
together with a dozen lazy imports — and the expensive parts (gh, per-repo git walks) ran in
the page-open path. Now every producer ``push()``-es into one prioritized, deduped, durable
store (``workspace/attention.json``) at ITS OWN cadence (mostly the scheduler's background
tasks), and the brief just ``peek()``-s: fast, uniform suppression, one semantics.

Item lifecycle:
  * ``push`` — upsert by ``key`` (same key refreshes text/ts instead of duplicating).
  * ``peek`` — read the top items (priority, then recency); never mutates.
  * ``ack`` — the brief acked the items it actually DISPLAYED: non-sticky ones leave the
    queue (report-once); sticky ones (approvals — anything carrying ``approve_task``) stay
    until explicitly ``remove``-d on approve/deny/dismiss.
  * expiry — un-displayed items die after ``ttl_days`` so a dead queue can't grow stale junk.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

from .fsio import atomic_write_text

log = logging.getLogger("jarvis.bridge")

STORE = "attention.json"
DEFAULT_TTL_DAYS = 3.0
MAX_QUEUE = 100          # hard cap — oldest non-sticky drop first past this


def _path(workspace: Path) -> Path:
    return workspace / STORE


def _load(workspace: Path) -> list[dict]:
    try:
        data = json.loads(_path(workspace).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 — missing/corrupt → empty queue
        return []


def _save(workspace: Path, items: list[dict]) -> None:
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        atomic_write_text(_path(workspace), json.dumps(items, indent=2))
    except Exception as exc:  # noqa: BLE001 — attention is best-effort, never fatal
        log.warning("attention store write failed: %s", exc)


def _key_of(item: dict) -> str:
    key = item.get("key")
    if key:
        return str(key)
    # Content digest, NOT hash(): builtin str hashing is salted per process, so keys persisted
    # to disk (dedup, dismissal counters) would change on every bridge restart.
    digest = hashlib.sha1(str(item.get("text", "")).encode("utf-8")).hexdigest()[:8]
    return f"anon:{digest}"


def _is_sticky(item: dict) -> bool:
    return bool(item.get("approve_task") or item.get("sticky"))


def _fresh(items: list[dict], now: float) -> list[dict]:
    # Sticky items (pending approvals) never expire — the module contract says they re-surface
    # until approved/denied/dismissed, and an approval silently timing out breaks that promise.
    return [i for i in items if _is_sticky(i) or float(i.get("expires") or 0) > now]


def push(workspace: Path, items: list[dict], *, now: float | None = None,
         ttl_days: float = DEFAULT_TTL_DAYS) -> int:
    """Upsert items into the queue (dedupe by key). Returns how many are new."""
    if not items:
        return 0
    now = time.time() if now is None else now
    queue = _fresh(_load(workspace), now)
    by_key = {_key_of(i): idx for idx, i in enumerate(queue)}
    added = 0
    for raw in items:
        if not raw.get("text"):
            continue
        item = {**raw, "key": _key_of(raw), "ts": round(now, 3),
                "expires": round(now + ttl_days * 86400.0, 3)}
        idx = by_key.get(item["key"])
        if idx is None:
            queue.append(item)
            by_key[item["key"]] = len(queue) - 1
            added += 1
        else:
            queue[idx] = item                       # refresh in place — no duplicates
    if len(queue) > MAX_QUEUE:
        sticky = [i for i in queue if _is_sticky(i)]
        rest = sorted((i for i in queue if not _is_sticky(i)), key=lambda i: i.get("ts", 0))
        queue = sticky + rest[len(queue) - MAX_QUEUE:]
    _save(workspace, queue)
    return added


def peek(workspace: Path, *, limit: int = 10, suppress=None,
         now: float | None = None, volume_of=None) -> list[dict]:
    """The top items for display — priority first, then newest. Read-only (call ``ack``
    with the keys actually shown). ``suppress`` is the recommendation-policy predicate.
    ``volume_of(rec_type) -> "louder"|"normal"|"quieter"`` is the self-calibrating feedback
    signal (recommendations.volume): types the operator acts on rank up, types they keep
    dismissing rank down — this is where the recorded tuning actually governs output."""
    now = time.time() if now is None else now
    items = _fresh(_load(workspace), now)
    if suppress:
        items = [i for i in items if not suppress(i["key"])]

    def _rank(i: dict) -> tuple:
        prio = float(i.get("priority", 4))
        if volume_of:
            vol = volume_of(str(i.get("key", "")).split(":", 1)[0])
            prio += {"louder": -0.5, "quieter": 1.0}.get(vol, 0.0)
        return (prio, -float(i.get("ts", 0)))

    items.sort(key=_rank)
    return items[:limit]


def ack(workspace: Path, keys: list[str], *, now: float | None = None) -> None:
    """The brief displayed these keys: report-once (non-sticky) items leave the queue;
    sticky ones (pending approvals) keep re-surfacing until resolved."""
    if not keys:
        return
    now = time.time() if now is None else now
    keyset = set(keys)
    queue = [i for i in _fresh(_load(workspace), now)
             if _is_sticky(i) or _key_of(i) not in keyset]
    _save(workspace, queue)


def remove(workspace: Path, key: str) -> bool:
    """Explicitly drop an item (approval decided, recommendation dismissed)."""
    queue = _load(workspace)
    kept = [i for i in queue if _key_of(i) != key]
    if len(kept) == len(queue):
        return False
    _save(workspace, kept)
    return True


def size(workspace: Path, now: float | None = None) -> int:
    return len(_fresh(_load(workspace), time.time() if now is None else now))
