"""Weekly memory consolidation — hermetic (llm.complete faked; isolated memory dir)."""
import asyncio

import pytest

from runner import consolidate, scheduler, tasks


@pytest.fixture
def mem(tmp_path, monkeypatch):
    m = tmp_path / "memory"
    m.mkdir()
    (m / "run_log.md").write_text(
        "# Run log\n- 2026-08-20 · debug · resolved · $0.30 · 5 turns · fixed AcmeCo IR gap\n",
        encoding="utf-8")
    monkeypatch.setattr(consolidate, "MEMORY_DIR", m)
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path / "ws"))
    return m


def test_build_input_distills_sources():
    raw = consolidate.build_input(
        run_log_text="- run one",
        graph={"entities": {"acmeco": {"recent_issues": [
            {"outcome": "resolved", "summary": "IR gap", "skill": "debug"}],
            "typical_fix": "debug"}}},
        audit_entries=[{"type": "turn", "skill": "debug", "is_error": False},
                       {"type": "turn", "skill": "debug", "is_error": True}])
    assert "Recent run log" in raw and "acmeco" in raw and "1 ok / 1 errored" in raw


def test_consolidate_writes_digest(mem, monkeypatch):
    async def fake_complete(system, user, **kw):
        assert "distill" in system.lower() and "AcmeCo" in user
        return "# Consolidated memory\n\n## AcmeCo\n- IR gaps resolve via reprocess\n"
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    res = asyncio.run(consolidate.consolidate(now=1756000000))
    assert res["ok"] and res["wrote"]
    body = (mem / "consolidated.md").read_text(encoding="utf-8")
    assert "machine-written" in body and "IR gaps resolve" in body


def test_model_failure_keeps_previous_digest(mem, monkeypatch):
    (mem / "consolidated.md").write_text("old digest", encoding="utf-8")

    async def fake_complete(system, user, **kw):
        return None
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    res = asyncio.run(consolidate.consolidate())
    assert res["ok"] and not res["wrote"]
    assert (mem / "consolidated.md").read_text() == "old digest"


def test_scheduler_runs_consolidation_task(mem, tmp_path, monkeypatch):
    ws = tmp_path / "ws2"
    ws.mkdir()

    async def fake_complete(system, user, **kw):
        return "# Consolidated memory\n- one fact\n"
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    t = tasks.enqueue(ws, "consolidate", schedule="weekly@sun 05:00", now=1.0)
    tasks.update_task(ws, t["id"], kind="memory_consolidate")
    tasks.claim(ws, t["id"])
    done = asyncio.run(scheduler.execute_task(ws, tasks.get_task(ws, t["id"])))
    assert done["status"] == "queued"          # recurring
    assert "consolidated" in done["last_summary"].lower()
    assert (mem / "consolidated.md").exists()
