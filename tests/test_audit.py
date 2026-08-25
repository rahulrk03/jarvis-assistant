"""Audit-trail append/tail behaviour, prompt truncation, and crash-safety."""
import json

import pytest

from runner import audit


@pytest.fixture
def audit_file(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("JARVIS_AUDIT_PATH", str(path))
    return path


def _done(**over):
    base = {"type": "done", "subtype": "success", "is_error": False, "cost": 0.0123,
            "session_cost": 0.5, "turns": 4, "in_tokens": 1200, "out_tokens": 300}
    base.update(over)
    return base


def test_record_appends_one_line(audit_file):
    audit.record(session_id="s1", skill="assistant", prompt="hello world", done=_done())
    audit.record(session_id="s1", skill="assistant", prompt="again", done=_done(cost=0.02))
    lines = audit_file.read_text().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["skill"] == "assistant"
    assert first["prompt"] == "hello world"
    assert first["cost"] == 0.0123
    assert first["turns"] == 4
    assert "ts" in first


def test_prompt_is_truncated(audit_file):
    long = "x" * 5000
    audit.record(session_id="s", skill="k", prompt=long, done=_done())
    entry = json.loads(audit_file.read_text().splitlines()[0])
    assert len(entry["prompt"]) == audit.PROMPT_CAP


def test_tail_returns_recent_oldest_first(audit_file):
    for i in range(5):
        audit.record(session_id="s", skill="k", prompt=f"p{i}", done=_done())
    out = audit.tail(3)
    assert [e["prompt"] for e in out] == ["p2", "p3", "p4"]


def test_tail_missing_file_is_empty(audit_file):
    assert audit.tail() == []


def test_tail_skips_malformed_lines(audit_file):
    audit_file.write_text('{"skill":"ok"}\nnot json\n{"skill":"ok2"}\n')
    out = audit.tail()
    assert [e["skill"] for e in out] == ["ok", "ok2"]


def test_estimate_insufficient_history(audit_file):
    assert audit.estimate("assistant") == {"n": 0}
    audit.record(session_id="s", skill="assistant", prompt="p", done=_done(cost=0.1))
    assert audit.estimate("assistant") == {"n": 1}  # needs >=2 to estimate a range


def test_estimate_median_and_band(audit_file):
    for c in (0.10, 0.20, 0.30):
        audit.record(session_id="s", skill="assistant", prompt="p", done=_done(cost=c))
    # a different skill's runs must not leak into the estimate
    audit.record(session_id="s", skill="other", prompt="p", done=_done(cost=9.0))
    est = audit.estimate("assistant")
    assert est["n"] == 3
    assert est["median"] == 0.2
    assert est["low"] < est["median"] < est["high"]


def test_estimate_only_counts_successful_runs(audit_file):
    audit.record(session_id="s", skill="k", prompt="p", done=_done(cost=0.1))
    audit.record(session_id="s", skill="k", prompt="p", done=_done(cost=5.0, is_error=True))
    est = audit.estimate("k")
    assert est["n"] == 1


def test_record_feedback_normalizes_and_appends(audit_file):
    assert audit.record_feedback(session_id="s", turn_id="t1", signal="up") == "up"
    assert audit.record_feedback(session_id="s", turn_id="t2", signal="nope") == "down"
    rows = audit.tail()
    assert all(r["type"] == "feedback" for r in rows)
    assert [r["signal"] for r in rows] == ["up", "down"]
    assert rows[0]["turn"] == "t1"


def test_feedback_excluded_from_cost_estimate(audit_file):
    audit.record(session_id="s", skill="k", prompt="p", done=_done(cost=0.1))
    audit.record(session_id="s", skill="k", prompt="p", done=_done(cost=0.3))
    audit.record_feedback(session_id="s", turn_id="t", signal="up")  # must not skew the estimate
    est = audit.estimate("k")
    assert est["n"] == 2


def test_record_never_raises_on_bad_path(monkeypatch, tmp_path):
    # Point at a path whose parent is a file, so mkdir/open fails — record must swallow it.
    blocker = tmp_path / "afile"
    blocker.write_text("x")
    monkeypatch.setenv("JARVIS_AUDIT_PATH", str(blocker / "sub" / "audit.jsonl"))
    audit.record(session_id="s", skill="k", prompt="p", done=_done())  # must not raise


def test_tail_cache_invalidates_on_append(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_AUDIT_PATH", str(tmp_path / "a.jsonl"))
    audit.record(session_id="s", skill="k", prompt="one", done={"cost": 0.1})
    assert len(audit.tail(10)) == 1
    audit.record(session_id="s", skill="k", prompt="two", done={"cost": 0.1})
    assert [e["prompt"] for e in audit.tail(10)] == ["one", "two"]  # cache saw the new line


def test_rotation_keeps_newest_lines_live(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_AUDIT_PATH", str(tmp_path / "a.jsonl"))
    monkeypatch.setattr(audit, "MAX_BYTES", 200)     # tiny cap → rotate quickly
    monkeypatch.setattr(audit, "KEEP_LINES", 3)
    for i in range(8):
        audit.record(session_id="s", skill="k", prompt=f"p{i}", done={"cost": 0.1})
    live = (tmp_path / "a.jsonl").read_text().strip().splitlines()
    assert len(live) <= 4                            # newest KEEP_LINES (+ the triggering append)
    assert (tmp_path / "a.jsonl.1").exists()         # older lines archived, not lost
    assert [e["prompt"] for e in audit.tail(2)][-1] == "p7"  # newest entry still served
