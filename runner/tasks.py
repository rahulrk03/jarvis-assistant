"""Durable task ledger — the queue behind unattended Jarvis work.

Tasks live in ``workspace/tasks.json``: an append-mostly list the scheduler polls. A task is
one bounded headless run ("review the open PRs in my-service") with an optional repo
cwd, budget, and schedule. Lifecycle::

    queued → running → done | error | needs_approval
                       needs_approval → (approve) → queued (apply leg) | (deny) → denied

Recurring tasks (``schedule``) re-queue themselves after each run. ``overnight_items()``
turns everything that finished since the operator last looked into morning-brief items —
the "while you slept" report — and parses agent responses for ```queue-job``` blocks so the
operator can say "do this overnight" in plain chat and the agent queues it.

Pure file-based module (no networking, no SDK) so it stays unit-testable; the scheduler
(`scheduler.py`) owns execution.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

from .fsio import atomic_write_text
import uuid
from pathlib import Path

log = logging.getLogger("jarvis.bridge")

LEDGER = "tasks.json"
MAX_TASKS = 400                    # ledger cap — oldest terminal tasks pruned past this
DEFAULT_BUDGET = float(os.environ.get("JARVIS_JOB_BUDGET", "2.0"))
# When a bare "tonight"/"overnight" job is queued, run it at this local hour.
OVERNIGHT_HOUR = int(os.environ.get("JARVIS_OVERNIGHT_HOUR", "2"))

TERMINAL = ("done", "error", "denied", "cancelled")

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _path(workspace: Path) -> Path:
    return workspace / LEDGER


def _load(workspace: Path) -> list[dict]:
    try:
        data = json.loads(_path(workspace).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 — missing/corrupt → empty ledger
        return []


def _save(workspace: Path, tasks: list[dict]) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    if len(tasks) > MAX_TASKS:
        # Prune the oldest terminal tasks first; never drop live ones.
        terminal = [t for t in tasks if t.get("status") in TERMINAL]
        live = [t for t in tasks if t.get("status") not in TERMINAL]
        terminal.sort(key=lambda t: t.get("created", 0))
        tasks = terminal[len(tasks) - MAX_TASKS:] + live
        tasks.sort(key=lambda t: t.get("created", 0))
    atomic_write_text(_path(workspace), json.dumps(tasks, indent=2))


# --------------------------------------------------------------------------- scheduling

def next_run(schedule: str, now: float) -> float | None:
    """Epoch of the next firing for a schedule string, or None if unparseable.

    Supported: ``daily@HH:MM``, ``weekly@mon 07:00`` (any 3-letter day), ``every 6h``,
    ``every 30m``. Local time.
    """
    s = (schedule or "").strip().lower()
    m = re.fullmatch(r"every\s+(\d+)\s*([hm])", s)
    if m:
        mult = 3600 if m.group(2) == "h" else 60
        return now + int(m.group(1)) * mult
    m = re.fullmatch(r"daily@(\d{1,2}):(\d{2})", s)
    if m:
        return _next_local(now, int(m.group(1)), int(m.group(2)))
    m = re.fullmatch(r"weekly@([a-z]{3})\s+(\d{1,2}):(\d{2})", s)
    if m and m.group(1) in _DAYS:
        want = _DAYS.index(m.group(1))
        t = _next_local(now, int(m.group(2)), int(m.group(3)))
        for _ in range(8):
            if time.localtime(t).tm_wday == want:
                return t
            t += 86400.0
        return None
    return None


def _next_local(now: float, hour: int, minute: int) -> float:
    lt = time.localtime(now)
    candidate = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, minute, 0,
                             0, 0, -1))
    if candidate <= now:
        candidate += 86400.0
    return candidate


def tonight(now: float | None = None) -> float:
    """Epoch for the next overnight window (default 02:00 local)."""
    return _next_local((time.time() if now is None else now), OVERNIGHT_HOUR, 0)


# --------------------------------------------------------------------------- CRUD

def enqueue(workspace: Path, prompt: str, *, skill: str | None = None,
            repo_path: str | None = None, run_at: float | None = None,
            schedule: str | None = None, budget: float | None = None,
            source: str = "api", now: float | None = None) -> dict:
    """Add a task. ``run_at`` None = as soon as the scheduler looks; ``schedule`` set makes it
    recurring (run_at derived when omitted)."""
    now = time.time() if now is None else now
    if schedule and run_at is None:
        run_at = next_run(schedule, now)
    task = {
        "id": uuid.uuid4().hex[:12],
        "prompt": (prompt or "").strip()[:4000],
        "skill": skill,
        "repo_path": repo_path,
        "status": "queued",
        "created": round(now, 3),
        "run_at": round(run_at, 3) if run_at else None,
        "schedule": schedule,
        "budget": budget if isinstance(budget, (int, float)) and budget > 0 else DEFAULT_BUDGET,
        "source": source,
        "attempts": 0,
    }
    tasks = _load(workspace)
    tasks.append(task)
    _save(workspace, tasks)
    log.info("task queued %s (%s) run_at=%s", task["id"], task["prompt"][:60], run_at)
    return task


def list_tasks(workspace: Path, status: str | None = None, limit: int = 100) -> list[dict]:
    tasks = _load(workspace)
    if status:
        tasks = [t for t in tasks if t.get("status") == status]
    return tasks[-limit:]


def get_task(workspace: Path, task_id: str) -> dict | None:
    return next((t for t in _load(workspace) if t.get("id") == task_id), None)


def update_task(workspace: Path, task_id: str, **fields) -> dict | None:
    tasks = _load(workspace)
    for t in tasks:
        if t.get("id") == task_id:
            t.update(fields)
            _save(workspace, tasks)
            return t
    return None


def due_tasks(workspace: Path, now: float | None = None) -> list[dict]:
    """Queued tasks whose run_at has passed (or was never set). Oldest first."""
    now = time.time() if now is None else now
    due = [t for t in _load(workspace)
           if t.get("status") == "queued" and (t.get("run_at") or 0) <= now]
    due.sort(key=lambda t: (t.get("run_at") or t.get("created") or 0))
    return due


def claim(workspace: Path, task_id: str, now: float | None = None) -> dict | None:
    """queued → running (records the attempt). None if the task isn't claimable."""
    t = get_task(workspace, task_id)
    if not t or t.get("status") != "queued":
        return None
    return update_task(workspace, task_id, status="running", deferred=False,
                       started=round((time.time() if now is None else now), 3),
                       attempts=int(t.get("attempts") or 0) + 1)


def finish(workspace: Path, task_id: str, *, ok: bool, summary: str = "",
           cost: float | None = None, needs_approval: str | None = None,
           now: float | None = None) -> dict | None:
    """Terminal transition for one run of the task. ``needs_approval`` (the proposed action
    text) parks it in the approval inbox instead of done. A recurring task re-queues itself."""
    now = time.time() if now is None else now
    t = get_task(workspace, task_id)
    if not t:
        return None
    fields: dict = {"finished": round(now, 3), "summary": (summary or "").strip()[:2000],
                    "cost": round(cost, 4) if isinstance(cost, (int, float)) else None,
                    "fresh": True}   # unseen by the operator until the brief reports it
    if needs_approval:
        fields.update(status="needs_approval", approval=needs_approval[:2000])
    elif not ok:
        fields["status"] = "error"
    elif t.get("schedule"):
        nxt = next_run(t["schedule"], now)
        fields.update(status="queued", run_at=round(nxt, 3) if nxt else None,
                      last_summary=fields["summary"])
    else:
        fields["status"] = "done"
    return update_task(workspace, task_id, **fields)


def approve(workspace: Path, task_id: str, now: float | None = None) -> dict | None:
    """Approve a parked task: it re-queues immediately with the approval granted, so the
    apply leg runs with the proposed action as its mandate."""
    t = get_task(workspace, task_id)
    if not t or t.get("status") != "needs_approval":
        return None
    prompt = (f"APPROVED FOLLOW-THROUGH — the operator approved this proposed action; "
              f"execute it now.\nOriginal task: {t['prompt']}\n"
              f"Approved action: {t.get('approval', '')}")
    return update_task(workspace, task_id, status="queued", prompt=prompt[:4000],
                       run_at=round((time.time() if now is None else now), 3), approved=True, fresh=False)


def deny(workspace: Path, task_id: str) -> dict | None:
    t = get_task(workspace, task_id)
    if not t or t.get("status") != "needs_approval":
        return None
    return update_task(workspace, task_id, status="denied", fresh=False)


def cancel(workspace: Path, task_id: str) -> dict | None:
    t = get_task(workspace, task_id)
    if not t or t.get("status") not in ("queued", "needs_approval"):
        return None
    return update_task(workspace, task_id, status="cancelled", fresh=False)


# --------------------------------------------------------------------------- brief report

def overnight_items(workspace: Path, *, max_items: int = 4) -> list[dict]:
    """Morning-report items for every finished-but-unseen task, approvals first. Marks the
    reported tasks seen (``fresh=False``) so the next brief doesn't repeat them; parked
    approvals keep re-surfacing until decided."""
    tasks = _load(workspace)
    items: list[dict] = []
    dirty = False
    pending = [t for t in tasks if t.get("status") == "needs_approval"]
    for t in pending:
        items.append({
            "priority": 1, "key": f"task:appr:{t['id']}", "open": "tasks",
            "text": f"Awaiting your approval: {t.get('summary') or t['prompt'][:120]}",
            "approve_task": t["id"],
            "action": f"Show me the details of queued task {t['id']} and what it wants to do.",
        })
    fresh = [t for t in tasks
             if t.get("fresh") and t.get("status") in ("done", "error", "queued")]
    for t in sorted(fresh, key=lambda x: x.get("finished") or 0, reverse=True):
        cost = f" (${t['cost']:.2f})" if isinstance(t.get("cost"), (int, float)) else ""
        summary = t.get("summary") or t.get("last_summary") or ""
        if t.get("status") == "error":
            items.append({"priority": 2, "key": f"task:err:{t['id']}",
                          "text": f"While you were away, a queued task failed{cost}: "
                                  f"{t['prompt'][:100]} — {summary[:140]}"})
        else:
            items.append({"priority": 2, "key": f"task:done:{t['id']}",
                          "text": f"While you were away I completed{cost}: "
                                  f"{summary[:180] or t['prompt'][:120]}"})
        t["fresh"] = False
        dirty = True
    if dirty:
        _save(workspace, tasks)
    return items[:max_items]


# --------------------------------------------------------------------------- chat queueing

QUEUE_BLOCK = re.compile(r"```queue-job\s*\n(.*?)```", re.DOTALL)


def parse_queue_blocks(text: str) -> list[dict]:
    """Extract ```queue-job``` JSON blocks the agent emits when the operator asks for
    deferred/overnight work. Shape: {"prompt": …, "skill"?: …, "when"?: "tonight"|"now"|
    "daily@HH:MM"|epoch, "budget"?: n}. Invalid blocks are skipped."""
    out: list[dict] = []
    for m in QUEUE_BLOCK.finditer(text or ""):
        try:
            spec = json.loads(m.group(1))
            if isinstance(spec, dict) and (spec.get("prompt") or "").strip():
                out.append(spec)
        except Exception:  # noqa: BLE001
            continue
    return out


def enqueue_spec(workspace: Path, spec: dict, *, now: float | None = None,
                 source: str = "chat") -> dict:
    """Turn a parsed queue-job spec into a ledger task ('tonight' → the overnight window;
    a recognised schedule string recurs; anything else runs at the next poll)."""
    now = time.time() if now is None else now
    when = spec.get("when")
    run_at: float | None = None
    schedule: str | None = None
    if isinstance(when, (int, float)):
        run_at = float(when)
    elif isinstance(when, str):
        w = when.strip().lower()
        if w in ("tonight", "overnight"):
            run_at = tonight(now)
        elif w and w not in ("now", "asap") and next_run(w, now):
            schedule = w
    return enqueue(workspace, spec["prompt"], skill=spec.get("skill"),
                   repo_path=spec.get("repo_path"), run_at=run_at, schedule=schedule,
                   budget=spec.get("budget"), source=source, now=now)
