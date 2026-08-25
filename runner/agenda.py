"""The Morning Sync's agenda + the Delegation Ledger's missions (VISION Gap 5).

Two instances of the same person don't chat — they sync. The brief already reports the
PAST; this module supplies the FUTURE and the LEDGER:

  * ``today()`` — what Jarvis intends to do in the next ~24h, as human lines the operator
    can veto one-tap (each carries its task id; veto = the existing DELETE /api/jobs/{id}).
    Noise-filtered: the 6-hourly scan isn't an intention worth announcing.
  * ``missions()`` — delegated work grouped by lineage: a night-shift assessment, the fix
    tasks it queued, the follow-ups those queued — one expandable mission with a cost
    total, PR links, and a status rollup. The task ``source`` chains (``night:<id>``,
    ``job:<id>``, ``ticket:<KEY>``) already encode the lineage; this just assembles it.

Pure functions over the task ledger — no new state.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from . import tasks

# Kinds worth announcing as intent (the scan is background noise, not an intention).
_KIND_LINES = {
    "night_shift": "Run the night shift — assess estate repos and queue small fix PRs",
    "estate_sweep": "Sweep the estate — repo health, stale PRs, dangling WIP",
    "standup": "Draft your standup from yesterday's activity",
    "memory_consolidate": "Consolidate the week's memory into the standing digest",
    "taste_update": "Refresh my model of your taste from your recent commits",
    "ticket_watch": None,   # continuous background — announced via its findings, not itself
    "scan": None,
}
PR_URL = re.compile(r"https://github\.com/\S+/pull/\d+")


def _when_label(run_at: float | None, now: float) -> str:
    if not run_at or run_at <= now:
        return "shortly"
    lt = time.localtime(run_at)
    today = time.localtime(now)
    prefix = "" if lt.tm_yday == today.tm_yday else "tomorrow "
    return f"{prefix}{time.strftime('%H:%M', lt)}"


def _line_for(t: dict, now: float) -> str | None:
    kind = t.get("kind")
    if kind in _KIND_LINES:
        base = _KIND_LINES[kind]
        if base is None:
            return None
    elif str(t.get("source") or "").startswith("ticket:"):
        key = str(t["source"]).split(":", 1)[1]
        base = f"Draft the plan for {key}"
    elif t.get("source") == "preflight":
        base = f"Pre-flight check: {t['prompt'][15:75]}…"
    elif t.get("skill") == "repo-engineer":
        base = f"Engineer a fix: {t['prompt'][:70]}…"
    else:
        base = t["prompt"][:80]
    return f"{base} ({_when_label(t.get('run_at'), now)})"


def today(workspace: Path, *, now: float | None = None,
          horizon_h: float = 24.0, limit: int = 8) -> list[dict]:
    """Today's intent: queued tasks due within the horizon, as vetoable lines
    [{task_id, text, run_at}] — soonest first."""
    now = time.time() if now is None else now
    out: list[dict] = []
    for t in tasks.list_tasks(workspace, status="queued", limit=200):
        run_at = t.get("run_at") or now
        if run_at > now + horizon_h * 3600:
            continue
        line = _line_for(t, now)
        if line is None:
            continue
        out.append({"task_id": t["id"], "text": line, "run_at": round(run_at, 3)})
    out.sort(key=lambda i: i["run_at"])
    return out[:limit]


def spoken_agenda(items: list[dict], *, max_items: int = 3) -> str:
    """One spoken sentence of intent for the Morning Sync ('' when the day is empty)."""
    if not items:
        return ""
    heads = [i["text"].split(" (")[0].rstrip("…").strip() for i in items[:max_items]]
    listed = "; ".join(h[0].lower() + h[1:] for h in heads if h)
    more = f" — and {len(items) - max_items} more" if len(items) > max_items else ""
    return f"Today I intend to: {listed}{more}."


# --------------------------------------------------------------------------- missions

def _mission_title(root: dict) -> str:
    """A human name for a mission — never a wall of machine prompt."""
    src = str(root.get("source") or "")
    if src.startswith("ticket:"):
        return f"Ticket {src.split(':', 1)[1]} — draft plan"
    if root.get("kind"):
        return str(root["kind"]).replace("_", " ").capitalize()
    if src == "preflight":
        return "Pre-flight check"
    return (root.get("prompt") or "")[:80] or root.get("id", "mission")


def _root_of(t: dict, by_id: dict) -> dict:
    """Follow the source chain (night:<id> / job:<id>) up to the originating task."""
    seen = set()
    cur = t
    while True:
        src = str(cur.get("source") or "")
        parent_id = src.split(":", 1)[1] if src.startswith(("night:", "job:")) else None
        if not parent_id or parent_id in seen or parent_id not in by_id:
            return cur
        seen.add(parent_id)
        cur = by_id[parent_id]


def missions(workspace: Path, *, limit: int = 20) -> list[dict]:
    """The Delegation Ledger: lineage-grouped missions, newest activity first.
    [{root: {...}, tasks: [...], cost, prs, open, statuses}] — singleton tasks are
    single-task missions, so ONE view answers 'what have I handed off, and how is it going'."""
    all_tasks = tasks.list_tasks(workspace, limit=400)
    by_id = {t["id"]: t for t in all_tasks}
    groups: dict[str, list[dict]] = {}
    for t in all_tasks:
        root = _root_of(t, by_id)
        groups.setdefault(root["id"], []).append(t)
    out: list[dict] = []
    for root_id, members in groups.items():
        root = by_id.get(root_id) or members[0]
        members.sort(key=lambda t: t.get("created") or 0)
        # A mission whose every task was cancelled/denied is dead weight — the ledger
        # answers 'how is my delegated work going', not 'what did I abort'.
        if all(t.get("status") in ("cancelled", "denied") for t in members):
            continue
        cost = round(sum(t.get("cost") or 0 for t in members), 4)
        prs = sorted({u for t in members
                      for u in PR_URL.findall(str(t.get("summary") or ""))})
        statuses = sorted({t.get("status") for t in members if t.get("status")})
        latest = max((t.get("finished") or t.get("started") or t.get("created") or 0)
                     for t in members)
        out.append({
            "root": {"id": root["id"], "prompt": root.get("prompt", "")[:160],
                     "title": _mission_title(root),
                     "kind": root.get("kind"), "source": root.get("source"),
                     "status": root.get("status")},
            "tasks": [{"id": t["id"], "status": t.get("status"),
                       "summary": (t.get("summary") or t.get("last_summary") or "")[:160],
                       "skill": t.get("skill"), "cost": t.get("cost")}
                      for t in members],
            "cost": cost, "prs": prs, "statuses": statuses,
            "open": any(t.get("status") in ("queued", "running", "needs_approval")
                        for t in members),
            "latest": round(latest, 3),
        })
    out.sort(key=lambda m: -m["latest"])
    return out[:limit]
