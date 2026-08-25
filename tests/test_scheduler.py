"""Scheduler: system tasks, crash recovery, and task execution routing."""
from __future__ import annotations

import asyncio
import time

from runner import scheduler, tasks


def test_enabled_env(monkeypatch):
    monkeypatch.setenv("JARVIS_JOBS", "off")
    assert scheduler.enabled() is False
    monkeypatch.setenv("JARVIS_JOBS", "on")
    assert scheduler.enabled() is True


def test_ensure_system_tasks_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ESTATE_SWEEP", "daily@06:30")
    scheduler.ensure_system_tasks(tmp_path, now=100.0)
    scheduler.ensure_system_tasks(tmp_path, now=200.0)
    sweeps = [t for t in tasks.list_tasks(tmp_path) if t.get("kind") == "estate_sweep"]
    assert len(sweeps) == 1 and sweeps[0]["schedule"] == "daily@06:30"


def test_ensure_system_tasks_off(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ESTATE_SWEEP", "off")
    monkeypatch.setenv("JARVIS_SCAN_INTERVAL_H", "0")
    monkeypatch.setenv("JARVIS_NIGHT_SHIFT", "off")
    monkeypatch.setenv("JARVIS_CONSOLIDATE", "off")
    monkeypatch.setenv("JARVIS_TASTE", "off")
    monkeypatch.setenv("JARVIS_STANDUP", "off")
    monkeypatch.setenv("JARVIS_TICKETS", "off")
    monkeypatch.setenv("JARVIS_OPPORTUNITY", "off")
    scheduler.ensure_system_tasks(tmp_path)
    assert tasks.list_tasks(tmp_path) == []


def test_recover_stuck_requeues_then_errors(tmp_path):
    now = time.time()
    t = tasks.enqueue(tmp_path, "job", now=now - 10 * 3600)
    tasks.update_task(tmp_path, t["id"], status="running", started=now - 9 * 3600, attempts=1)
    assert scheduler.recover_stuck(tmp_path, now=now) == 1
    assert tasks.get_task(tmp_path, t["id"])["status"] == "queued"
    tasks.update_task(tmp_path, t["id"], status="running", started=now - 9 * 3600, attempts=2)
    scheduler.recover_stuck(tmp_path, now=now)
    assert tasks.get_task(tmp_path, t["id"])["status"] == "error"


def test_recover_leaves_fresh_running(tmp_path):
    t = tasks.enqueue(tmp_path, "job")
    tasks.update_task(tmp_path, t["id"], status="running", started=time.time(), attempts=1)
    assert scheduler.recover_stuck(tmp_path) == 0


def test_execute_estate_sweep(tmp_path, monkeypatch):
    from runner import activity, estate
    monkeypatch.setattr(estate, "sweep", lambda *a, **k: {
        "ts": 1.0, "projects": [{"name": "p", "reachable": True}]})
    monkeypatch.setattr(estate, "load_registry", lambda: [])
    monkeypatch.setattr(activity, "scan", lambda *a, **k: {"items": [], "shell": [],
                                                           "commits": [], "ts": 1.0})
    t = tasks.enqueue(tmp_path, "sweep", schedule="daily@06:30", now=1.0)
    tasks.update_task(tmp_path, t["id"], kind="estate_sweep", run_at=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "queued"                      # recurring — requeued
    assert "1/1 projects" in done["last_summary"]
    assert estate.read_sweep(tmp_path)["ts"] == 1.0
    assert activity.read_cache(tmp_path) is not None


def _fake_headless(result_text, ok=True, cost=0.3):
    async def fake(prompt, **kw):
        return {"ok": ok, "text": result_text, "cost": cost, "subtype": "success"}
    return fake


def test_execute_agent_task_done(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "run_headless", _fake_headless("- merged 3 PRs cleanly"))
    t = tasks.enqueue(tmp_path, "review PRs", now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "done" and done["cost"] == 0.3
    assert "merged 3 PRs" in done["summary"]
    report = tmp_path / "jobs" / f"{t['id']}.md"
    assert report.exists() and "review PRs" in report.read_text(encoding="utf-8")


def test_execute_agent_task_parks_approval(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "run_headless", _fake_headless(
        "Found the fix.\nAPPROVAL NEEDED: apply the 2-line patch to prod config"))
    t = tasks.enqueue(tmp_path, "fix the config", now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "needs_approval"
    assert "2-line patch" in done["approval"]


def test_execute_agent_task_error_never_raises(tmp_path, monkeypatch):
    async def boom(prompt, **kw):
        raise RuntimeError("sdk exploded")
    monkeypatch.setattr(scheduler, "run_headless", boom)
    t = tasks.enqueue(tmp_path, "job", now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "error" and "RuntimeError" in done["summary"]


def test_notify_result_routing(monkeypatch):
    sent = []
    monkeypatch.setattr(scheduler.notify, "send", lambda t, b: sent.append((t, b)) or True)
    scheduler._notify_result({"status": "needs_approval", "approval": "write X"})
    scheduler._notify_result({"status": "done", "summary": "did it", "cost": 0.5})
    scheduler._notify_result({"status": "error", "summary": "failed"})
    scheduler._notify_result(None)
    assert [s[0] for s in sent] == ["Approval needed", "Task complete ($0.50)", "Task failed"]
