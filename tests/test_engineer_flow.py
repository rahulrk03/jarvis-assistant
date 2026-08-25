"""The estate PR path: engineer clones, autonomy gating, and scan-task unification."""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from runner import estate, scheduler, tasks


def _git_repo_with_origin(base, name, origin="https://github.com/acme/x.git"):
    repo = base / name
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "remote", "add", "origin", origin], cwd=repo, check=True)
    return repo


def test_engineer_clone(tmp_path):
    src = _git_repo_with_origin(tmp_path, "proj")
    clone = estate.engineer_clone(str(src), tmp_path / "ws", "abc123")
    assert clone["branch"] == "jarvis/abc123"
    assert clone["origin"].endswith("acme/x.git")
    assert (clone["path"] / "README.md").exists()
    head = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                          cwd=clone["path"], capture_output=True, text=True).stdout.strip()
    assert head == "jarvis/abc123"
    origin = subprocess.run(["git", "remote", "get-url", "origin"],
                            cwd=clone["path"], capture_output=True, text=True).stdout.strip()
    assert origin == clone["origin"]


def test_engineer_clone_requires_origin(tmp_path):
    repo = tmp_path / "no-origin"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    with pytest.raises(RuntimeError, match="origin"):
        estate.engineer_clone(str(repo), tmp_path / "ws", "x")


def test_engineer_task_parks_without_grant(tmp_path, monkeypatch):
    src = _git_repo_with_origin(tmp_path, "proj")
    monkeypatch.setattr("runner.autonomy.decide", lambda *a, **k: "ask")
    t = tasks.enqueue(tmp_path, "fix the typo", skill="repo-engineer",
                      repo_path=str(src), now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "needs_approval"
    assert "Open a PR on proj" in done["approval"]


def test_engineer_task_runs_with_grant(tmp_path, monkeypatch):
    src = _git_repo_with_origin(tmp_path, "proj")
    monkeypatch.setattr("runner.autonomy.decide", lambda *a, **k: "allow")
    seen = {}

    async def fake_run(prompt, **kw):
        seen.update(kw, prompt=prompt)
        return {"ok": True, "cost": 0.4, "subtype": "success",
                "text": "Done. PR: https://github.com/acme/x/pull/9"}
    monkeypatch.setattr(scheduler, "run_headless", fake_run)
    t = tasks.enqueue(tmp_path, "fix the typo", skill="repo-engineer",
                      repo_path=str(src), now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "done"
    assert "PR opened: https://github.com/acme/x/pull/9" in done["summary"]
    # The run was pointed at the isolated clone, not the source repo or workspace.
    assert seen["cwd"] == seen["write_root"]
    assert "clones" in str(seen["cwd"]) and str(src) not in str(seen["cwd"])
    assert "jarvis/" in seen["prompt"]
    assert seen["posture"] == "engineer"


def test_repo_pointed_task_runs_read_posture(tmp_path, monkeypatch):
    """A repo_path task without the engineer skill must NEVER get write tools — its cwd is
    the operator's REAL working copy and auto-approved writes would land there."""
    src = _git_repo_with_origin(tmp_path, "proj")
    seen = {}

    async def fake_run(prompt, **kw):
        seen.update(kw)
        return {"ok": True, "cost": 0.1, "subtype": "success", "text": "looked around"}
    monkeypatch.setattr(scheduler, "run_headless", fake_run)
    t = tasks.enqueue(tmp_path, "investigate", repo_path=str(src), now=1.0)
    tasks.claim(tmp_path, t["id"])
    asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert seen["posture"] == "read" and seen["cwd"] == src


def test_approved_engineer_task_bypasses_grant_check(tmp_path, monkeypatch):
    src = _git_repo_with_origin(tmp_path, "proj")
    monkeypatch.setattr("runner.autonomy.decide", lambda *a, **k: "ask")

    async def fake_run(prompt, **kw):
        return {"ok": True, "cost": 0.1, "subtype": "success", "text": "done"}
    monkeypatch.setattr(scheduler, "run_headless", fake_run)
    t = tasks.enqueue(tmp_path, "fix", skill="repo-engineer", repo_path=str(src), now=1.0)
    tasks.claim(tmp_path, t["id"])
    asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    approved = tasks.approve(tmp_path, t["id"], now=2.0)   # operator said yes
    tasks.claim(tmp_path, approved["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "done"                        # ran despite decide()=="ask"


def test_scan_system_task(tmp_path, monkeypatch):
    async def fake_scan():
        return [{"text": "stale PR"}, {"text": "error spike"}, {"text": "memory gap"}]
    monkeypatch.setattr("runner.server.run_scan_once", fake_scan)
    monkeypatch.setenv("JARVIS_SCAN_INTERVAL_H", "6")
    monkeypatch.setenv("JARVIS_ESTATE_SWEEP", "off")
    scheduler.ensure_system_tasks(tmp_path, now=1.0)
    (t,) = [x for x in tasks.list_tasks(tmp_path) if x.get("kind") == "scan"]
    assert t["schedule"] == "every 6h" and t["run_at"] == 1.0
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "queued"                      # recurring
    assert "3 finding(s)" in done["last_summary"]
    report = (tmp_path / "jobs" / f"{t['id']}.md").read_text(encoding="utf-8")
    assert "stale PR" in report                            # findings, not just the count


def test_system_tasks_seed_both(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_SCAN_INTERVAL_H", "6")
    monkeypatch.setenv("JARVIS_ESTATE_SWEEP", "daily@06:30")
    scheduler.ensure_system_tasks(tmp_path, now=1.0)
    kinds = sorted(t.get("kind") for t in tasks.list_tasks(tmp_path))
    # standup always seeds; ticket_watch needs Atlassian creds (absent in tests).
    assert kinds == ["estate_sweep", "memory_consolidate", "night_shift", "opportunity",
                     "scan", "standup", "taste_update"]
