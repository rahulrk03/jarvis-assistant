"""Unit tests for autonomous_runner — the headless agent initiative path."""
from pathlib import Path
from runner.autonomous_runner import (
    MAX_FINDINGS,
    _extract_findings,
    build_auto_task,
)


# --- _extract_findings -----------------------------------------------------------------------

def test_extract_noticed_line():
    text = "Sir, I noticed the nightly ingest failed twice in 24h."
    items = _extract_findings(text)
    assert len(items) == 1
    assert items[0]["priority"] == 2
    assert "Sir, I noticed" in items[0]["text"]
    assert items[0]["key"].startswith("auto:")


def test_extract_normalises_to_noticed():
    """Lines without 'Sir, I noticed' but with a signal keyword get normalised."""
    text = "The last repo-assistant run errored and was never followed up."
    items = _extract_findings(text)
    assert items and items[0]["text"].startswith("Sir, I noticed:")


def test_extract_all_clear_is_silent():
    """'All clear.' must produce no findings — healthy is silent."""
    items = _extract_findings("All clear.")
    assert items == []

    items = _extract_findings("All clear — no anomalies found.")
    assert items == []


def test_extract_caps_at_max_findings():
    """Never return more than MAX_FINDINGS items — prevents noisy briefs."""
    lines = [f"Sir, I noticed error number {i}." for i in range(10)]
    items = _extract_findings("\n".join(lines))
    assert len(items) <= MAX_FINDINGS


def test_extract_ignores_short_lines():
    items = _extract_findings("error\nfailed\nok")
    assert items == []  # all too short (< 20 chars)


# --- build_auto_task -------------------------------------------------------------------------

def _make_error_entry(skill: str = "repo-assistant", ts: float = 1_000_000.0):
    return {"type": "turn", "skill": skill, "is_error": True, "ts": ts,
            "prompt": "check nightly counts"}


def test_build_auto_task_includes_errors(tmp_path: Path):
    entries = [_make_error_entry(ts=float(i)) for i in range(5)]
    task = build_auto_task(tmp_path, entries)
    assert "Recent audit errors" in task
    assert "nightly" in task


def test_build_auto_task_no_errors_still_produces_task(tmp_path: Path):
    task = build_auto_task(tmp_path, [])
    assert "BACKGROUND HEALTH CHECK" in task
    assert "Sir, I noticed" in task  # instructions are present


def test_build_auto_task_includes_open_notes(tmp_path: Path):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "todos.md").write_text("- [ ] follow up on the AcmeCo billing issue\n- [x] done task")
    task = build_auto_task(tmp_path, [])
    assert "todos.md" in task
    assert "follow up" in task


def test_build_auto_task_caps_context(tmp_path: Path):
    """Task must not blow up with large audit logs — context is capped."""
    many_errors = [_make_error_entry(ts=float(i)) for i in range(200)]
    task = build_auto_task(tmp_path, many_errors)
    # Should not have injected all 200 entries (capped at last 5)
    assert task.count('"is_error": true') <= 5


# --- wiring -----------------------------------------------------------------------------------

def test_autonomous_runner_wired_into_run_scan_once():
    """autonomous_run + build_auto_task must be imported inside run_scan_once in server.py."""
    import inspect
    from runner import server
    src = inspect.getsource(server.run_scan_once)
    assert "autonomous_run" in src
    assert "build_auto_task" in src
    assert "JARVIS_AUTO_RUN" in src
