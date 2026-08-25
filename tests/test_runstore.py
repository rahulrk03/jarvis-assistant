"""Run replay store: record, list, read, id sanitization, crash-safety."""
import pytest

from runner import runstore as R


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    return tmp_path


def _steps():
    return [{"tool": "Read", "summary": "file.py", "ok": True},
            {"tool": "Bash", "summary": "psql ...", "ok": True}]


def test_record_and_read(ws):
    R.record_run("r1", session="s", skill="debug", steps=_steps(), cost=0.05, now=10.0)
    doc = R.read_run("r1")
    assert doc["id"] == "r1" and doc["skill"] == "debug" and len(doc["steps"]) == 2
    assert doc["steps"][0]["tool"] == "Read"


def test_list_newest_first(ws):
    R.record_run("a", session="s", skill="k", steps=_steps(), now=10.0)
    R.record_run("b", session="s", skill="k", steps=_steps(), now=20.0)
    assert [r["id"] for r in R.list_runs()] == ["b", "a"]
    assert R.list_runs()[0]["steps"] == 2


def test_id_sanitized_no_escape(ws):
    R.record_run("../../etc/x", session="s", skill="k", steps=_steps(), now=1.0)
    runs_dir = (ws / "runs").resolve()
    files = list(runs_dir.glob("*.json"))
    assert len(files) == 1 and files[0].resolve().parent == runs_dir


def test_read_missing_is_none(ws):
    assert R.read_run("nope") is None
    assert R.list_runs() == []


def test_record_never_raises(tmp_path, monkeypatch):
    blocker = tmp_path / "f"
    blocker.write_text("x")
    monkeypatch.setenv("JARVIS_WORKSPACE", str(blocker))
    R.record_run("r", session="s", skill="k", steps=_steps(), now=1.0)  # must not raise
