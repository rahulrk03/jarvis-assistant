"""Structured run-log: entry shape, outcome tagging, capping, crash-safety."""
import pytest

from runner import run_log


@pytest.fixture
def mem_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(run_log, "MEMORY_DIR", tmp_path)
    return tmp_path


def test_outcome_tag():
    assert run_log.outcome_tag(is_error=False, subtype="success") == "resolved"
    assert run_log.outcome_tag(is_error=True, subtype="success") == "error"
    assert run_log.outcome_tag(is_error=False, subtype="error_max_turns") == "error"


def test_append_writes_entry(mem_dir):
    run_log.append_run_log(skill="assistant", prompt="debug the AcmeCo issue", is_error=False,
                           subtype="success", cost=0.12, turns=4, now=0)
    text = (mem_dir / "run_log.md").read_text()
    assert text.startswith(run_log.HEADER)
    assert "assistant" in text and "resolved" in text and "$0.1200" in text
    assert "debug the AcmeCo issue" in text


def test_prompt_truncated_and_single_line(mem_dir):
    run_log.append_run_log(skill="k", prompt="x" * 500 + "\nsecond line", is_error=False,
                           subtype="success", cost=0.0, turns=1, now=0)
    line = [l for l in (mem_dir / "run_log.md").read_text().splitlines() if l.startswith("- ")][0]
    assert "second line" not in line  # newline-truncated
    assert len(line) < 200


def test_capped_to_max_entries(mem_dir):
    for i in range(run_log.MAX_ENTRIES + 12):
        run_log.append_run_log(skill="k", prompt=f"run {i}", is_error=False,
                               subtype="success", cost=0.0, turns=1, now=i)
    lines = [l for l in (mem_dir / "run_log.md").read_text().splitlines() if l.startswith("- ")]
    assert len(lines) == run_log.MAX_ENTRIES
    assert "run 0" not in "\n".join(lines)       # oldest trimmed
    assert f"run {run_log.MAX_ENTRIES + 11}" in "\n".join(lines)  # newest kept


def test_never_raises(monkeypatch, tmp_path):
    blocker = tmp_path / "f"
    blocker.write_text("x")
    monkeypatch.setattr(run_log, "MEMORY_DIR", blocker / "sub")  # parent is a file → write fails
    run_log.append_run_log(skill="k", prompt="p", is_error=False, subtype="s", cost=0.0, turns=1, now=0)
