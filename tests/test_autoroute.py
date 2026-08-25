"""The server's autonomous router (autoroute): Jarvis picks the skill + write posture per turn.

The LLM picker is disabled here so these assert the deterministic heuristic path; the LLM picker
itself is covered hermetically in test_llm_router.py.
"""
import asyncio

import pytest

from runner import autonomy as A
from runner.server import autoroute


@pytest.fixture
def ws(tmp_path, monkeypatch):
    # Isolate the autonomy policy + knowledge graph under a throwaway workspace, and pin to the
    # heuristic router (no network) for deterministic assertions.
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("JARVIS_LLM_ROUTER", "off")
    return tmp_path


def _route(message, current):
    return asyncio.run(autoroute(message, current))


def test_ambiguous_request_stays_on_current_skill(ws):
    d = _route("hi, how's it going", "assistant")
    assert d["skill"] == "assistant"
    assert d["switched"] is False
    assert d["confidence"] == "low"


def test_clear_request_switches_skill(ws):
    d = _route("triage this week's new jira tickets in the backlog", "assistant")
    assert d["skill"] == "jira-triage"
    assert d["switched"] is True
    assert d["confidence"] == "high"
    # Read-only skill: nothing to unlock, runs straight away.
    assert d["unlock"] is False and d["approval"] is None


def test_pr_skill_runs_without_approval_the_pr_is_the_gate(ws):
    d = _route("patch the badge bug and raise pr", "assistant")
    assert d["skill"] == "repo-engineer"
    assert d["approval"] is None
    assert d["mode"] == "propose"
