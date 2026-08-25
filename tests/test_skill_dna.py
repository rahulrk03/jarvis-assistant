"""Skill DNA: fingerprint, baseline accumulation, drift detection."""
import pytest

from runner import skill_dna as D


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    return tmp_path


def test_fingerprint_is_sorted_distinct_tools():
    steps = [{"tool": "Read"}, {"tool": "Bash"}, {"tool": "Read"}, {"tool": None}]
    assert D.fingerprint(steps) == ["Bash", "Read"]


def test_no_drift_before_baseline_established(ws):
    # Fewer than MIN_RUNS clean runs → never flags drift, even for a brand-new tool.
    for _ in range(D.MIN_RUNS - 1):
        D.update_baseline("k", ["Read"])
    assert D.check_drift("k", ["Edit"])["drift"] is False


def test_drift_flagged_after_baseline(ws):
    for _ in range(D.MIN_RUNS):
        D.update_baseline("k", ["Read", "Grep"])
    res = D.check_drift("k", ["Read", "Edit"])  # Edit is new
    assert res["drift"] is True and res["new_tools"] == ["Edit"]


def test_known_tools_do_not_drift(ws):
    for _ in range(D.MIN_RUNS):
        D.update_baseline("k", ["Read", "Grep"])
    assert D.check_drift("k", ["Read"])["drift"] is False


def test_baseline_unions_tools_and_counts_runs(ws):
    D.update_baseline("k", ["Read"])
    b = D.update_baseline("k", ["Grep"])
    assert b["runs"] == 2 and b["tools"] == ["Grep", "Read"]


def test_accept_tools_closes_the_drift_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    for _ in range(D.MIN_RUNS):
        D.update_baseline("debug", ["Read", "Grep"])
    assert D.check_drift("debug", ["Read", "Grep", "Edit"])["drift"] is True
    base = D.accept_tools("debug", ["Edit"])
    assert "Edit" in base["tools"] and base["accepted"] == ["Edit"]
    # Accepted → the same fingerprint no longer warns, forever.
    assert D.check_drift("debug", ["Read", "Grep", "Edit"]) == {"drift": False, "new_tools": []}
    # Acceptance is a judgment, not a clean run — the run count is untouched.
    assert D._load("debug")["runs"] == D.MIN_RUNS
