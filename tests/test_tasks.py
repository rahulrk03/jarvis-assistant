"""Task ledger: lifecycle, scheduling, the overnight report, and chat queue-blocks."""
from __future__ import annotations

import time

from runner import tasks


def test_enqueue_and_due(tmp_path):
    t = tasks.enqueue(tmp_path, "review the PRs", now=100.0)
    assert t["status"] == "queued" and t["run_at"] is None
    due = tasks.due_tasks(tmp_path, now=101.0)
    assert [d["id"] for d in due] == [t["id"]]


def test_future_task_not_due(tmp_path):
    tasks.enqueue(tmp_path, "later", run_at=5000.0, now=100.0)
    assert tasks.due_tasks(tmp_path, now=4999.0) == []
    assert len(tasks.due_tasks(tmp_path, now=5001.0)) == 1


def test_claim_then_finish_done(tmp_path):
    t = tasks.enqueue(tmp_path, "job", now=1.0)
    claimed = tasks.claim(tmp_path, t["id"], now=2.0)
    assert claimed["status"] == "running" and claimed["attempts"] == 1
    assert tasks.claim(tmp_path, t["id"]) is None          # can't claim twice
    done = tasks.finish(tmp_path, t["id"], ok=True, summary="all good", cost=0.5, now=3.0)
    assert done["status"] == "done" and done["cost"] == 0.5 and done["fresh"]


def test_finish_error(tmp_path):
    t = tasks.enqueue(tmp_path, "job", now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = tasks.finish(tmp_path, t["id"], ok=False, summary="boom")
    assert done["status"] == "error"


def test_recurring_requeues(tmp_path):
    t = tasks.enqueue(tmp_path, "sweep", schedule="every 6h", now=100.0)
    assert t["run_at"] == 100.0 + 6 * 3600
    tasks.update_task(tmp_path, t["id"], run_at=100.0)
    tasks.claim(tmp_path, t["id"], now=101.0)
    done = tasks.finish(tmp_path, t["id"], ok=True, summary="swept", now=200.0)
    assert done["status"] == "queued" and done["run_at"] == 200.0 + 6 * 3600
    assert done["last_summary"] == "swept"


def test_approval_flow(tmp_path):
    t = tasks.enqueue(tmp_path, "risky job", now=1.0)
    tasks.claim(tmp_path, t["id"])
    parked = tasks.finish(tmp_path, t["id"], ok=True, summary="needs a write",
                          needs_approval="UPDATE 42 rows in demo", now=2.0)
    assert parked["status"] == "needs_approval"
    approved = tasks.approve(tmp_path, t["id"], now=3.0)
    assert approved["status"] == "queued" and approved["approved"]
    assert "APPROVED FOLLOW-THROUGH" in approved["prompt"]
    assert "UPDATE 42 rows" in approved["prompt"]


def test_deny_and_cancel(tmp_path):
    t = tasks.enqueue(tmp_path, "risky", now=1.0)
    tasks.claim(tmp_path, t["id"])
    tasks.finish(tmp_path, t["id"], ok=True, needs_approval="drop it")
    assert tasks.deny(tmp_path, t["id"])["status"] == "denied"
    t2 = tasks.enqueue(tmp_path, "queued one", now=1.0)
    assert tasks.cancel(tmp_path, t2["id"])["status"] == "cancelled"
    assert tasks.cancel(tmp_path, t2["id"]) is None        # already terminal


def test_next_run_formats():
    now = time.mktime((2026, 7, 8, 12, 0, 0, 0, 0, -1))    # a Wednesday
    assert tasks.next_run("every 30m", now) == now + 1800
    daily = tasks.next_run("daily@06:30", now)
    lt = time.localtime(daily)
    assert (lt.tm_hour, lt.tm_min) == (6, 30) and daily > now
    weekly = tasks.next_run("weekly@mon 09:00", now)
    assert time.localtime(weekly).tm_wday == 0
    assert tasks.next_run("whenever", now) is None


def test_overnight_items_report_once(tmp_path):
    t = tasks.enqueue(tmp_path, "job", now=1.0)
    tasks.claim(tmp_path, t["id"])
    tasks.finish(tmp_path, t["id"], ok=True, summary="merged 3 PRs", cost=1.2)
    first = tasks.overnight_items(tmp_path)
    assert any("merged 3 PRs" in i["text"] for i in first)
    assert tasks.overnight_items(tmp_path) == []           # reported once, then quiet


def test_overnight_items_approvals_persist(tmp_path):
    t = tasks.enqueue(tmp_path, "risky", now=1.0)
    tasks.claim(tmp_path, t["id"])
    tasks.finish(tmp_path, t["id"], ok=True, summary="wants a write", needs_approval="X")
    a = tasks.overnight_items(tmp_path)
    b = tasks.overnight_items(tmp_path)                    # approvals re-surface until decided
    assert a and b and a[0]["approve_task"] == t["id"] == b[0]["approve_task"]
    assert a[0]["priority"] == 1


def test_parse_queue_blocks():
    text = ('Queued for tonight.\n```queue-job\n{"prompt": "sweep the estate", '
            '"when": "tonight"}\n```\nAnd one bad block:\n```queue-job\nnot json\n```')
    specs = tasks.parse_queue_blocks(text)
    assert len(specs) == 1 and specs[0]["prompt"] == "sweep the estate"


def test_enqueue_spec_windows(tmp_path):
    now = time.mktime((2026, 7, 8, 12, 0, 0, 0, 0, -1))
    night = tasks.enqueue_spec(tmp_path, {"prompt": "p", "when": "tonight"}, now=now)
    assert night["run_at"] == tasks.tonight(now)
    recur = tasks.enqueue_spec(tmp_path, {"prompt": "p", "when": "daily@07:00"}, now=now)
    assert recur["schedule"] == "daily@07:00" and recur["run_at"]
    asap = tasks.enqueue_spec(tmp_path, {"prompt": "p", "when": "now"}, now=now)
    assert asap["run_at"] is None and asap["schedule"] is None


def test_ledger_prunes_terminal_first(tmp_path):
    for i in range(tasks.MAX_TASKS + 5):
        t = tasks.enqueue(tmp_path, f"job {i}", now=float(i))
        if i < tasks.MAX_TASKS:                            # leave the newest 5 queued
            tasks.update_task(tmp_path, t["id"], status="done")
    all_tasks = tasks.list_tasks(tmp_path, limit=500)
    assert len(all_tasks) <= tasks.MAX_TASKS
    assert all(t["status"] == "queued" for t in all_tasks[-5:])
