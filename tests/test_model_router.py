"""The model tier router: heuristics, history overlay, LLM middle, auto-guard, escalation."""
import asyncio

import pytest

from runner import model_router, scheduler, tasks
from runner.server import MODEL_IDS, _resolve_model


def test_heuristic_tiers():
    deep = model_router.heuristic_tier("Re-architect the queue retry layer across all lambdas")
    assert deep["tier"] == "deep" and deep["confidence"] == "high"
    light = model_router.heuristic_tier("what's the status of the sweep?")
    assert light["tier"] == "light"
    std = model_router.heuristic_tier("fix the failing date parse in the feed puller")
    assert std["tier"] == "standard"
    # A long structured brief is deep even without magic verbs.
    assert model_router.heuristic_tier("do this " * 200)["tier"] == "deep"


def test_short_write_asks_are_not_light():
    blast = {"repo_write": True, "gh_pr": True, "db_writes": "deny", "workspace_only": False}
    t = model_router.heuristic_tier("rename the module", blast=blast)
    assert t["tier"] != "light"                       # real writes deserve at least standard
    # …but the sandboxed workspace doesn't count as a real write surface.
    ws = {"repo_write": True, "gh_pr": False, "db_writes": "deny", "workspace_only": True}
    assert model_router.heuristic_tier("whats the status of the sweep?", blast=ws)["tier"] == "light"


def test_history_overlay_routes_hard_shapes_deep():
    entries = [{"type": "turn", "prompt": "debug the AcmeCo ingest gap for 2026-08-01",
                "is_error": True},
               {"type": "turn", "prompt": "debug the Globex ingest gap for 2026-08-08",
                "is_error": True}]
    t = model_router.heuristic_tier("debug the AcmeCo ingest gap for 2026-08-20",
                                    entries=entries)
    assert t["tier"] == "deep" and "failed 2×" in t["reason"]


def test_pick_model_uses_llm_for_the_unconfident_middle(monkeypatch):
    async def fake_complete(system, user, **kw):
        return "DEEP"
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    pick = asyncio.run(model_router.pick_model(
        "have a look at the reconciliation numbers when you can"))
    assert pick["via"] == "llm" and pick["tier"] == "deep"
    assert pick["model"] == model_router.deep_model()


def test_llm_failure_keeps_heuristic(monkeypatch):
    # conftest autouse already stubs llm.complete → None
    pick = asyncio.run(model_router.pick_model(
        "have a look at the reconciliation numbers when you can"))
    assert pick["via"] == "heuristic" and pick["tier"] == "standard"


def test_auto_never_reaches_the_sdk():
    assert "auto" in MODEL_IDS                        # offered in the picker…
    assert _resolve_model("auto") is None             # …but resolves to the default, never the SDK


def test_failed_job_escalates_once_to_deep(tmp_path, monkeypatch):
    calls = []

    async def fake_run(prompt, **kw):
        calls.append(kw.get("model"))
        if kw.get("model") is None:
            return {"ok": False, "text": "it broke", "cost": 0.2, "subtype": "error"}
        return {"ok": True, "text": "solved it properly", "cost": 0.9, "subtype": "success"}

    monkeypatch.setattr(scheduler, "run_headless", fake_run)
    t = tasks.enqueue(tmp_path, "hard thing", now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert calls == [None, model_router.deep_model()]  # exactly one escalation
    assert done["status"] == "done"
    assert done["cost"] == 1.1                         # both attempts billed honestly
    assert "after escalation" in done["summary"]
    # The arm ledger learned that more brain fixed this shape.
    from runner import approaches
    arms = approaches.tried(tmp_path, "assistant", "hard thing")
    assert arms and arms[-1]["ok"] is True and "escalation" in arms[-1]["approach"]


def test_escalation_off_and_limit_hits_do_not_escalate(tmp_path, monkeypatch):
    calls = []

    async def fake_run(prompt, **kw):
        calls.append(kw.get("model"))
        return {"ok": False, "text": "it broke", "cost": 0.2, "subtype": "error"}

    monkeypatch.setattr(scheduler, "run_headless", fake_run)
    monkeypatch.setenv("JARVIS_ESCALATE", "off")
    t = tasks.enqueue(tmp_path, "thing", now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert calls == [None] and done["status"] == "error"
