"""Recommendation repetition policy: cooldown, permanent drop, crash-safety."""
import pytest

from runner import recommendations as R


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    return tmp_path


def test_unknown_key_not_suppressed(ws):
    assert R.is_suppressed("pr:x", now=1000.0) is False


def test_dismissal_suppresses_within_cooldown(ws):
    R.record_dismissal("pr:x", now=1000.0)
    assert R.is_suppressed("pr:x", now=1000.0 + 5 * R.DAY) is True       # within 14d
    assert R.is_suppressed("pr:x", now=1000.0 + 15 * R.DAY) is False     # cooldown elapsed


def test_permanent_drop_after_three(ws):
    for i in range(R.PERMANENT_AFTER):
        R.record_dismissal("pat:k:0", now=1000.0 + i * 20 * R.DAY)
    # Even long after the last dismissal, 3+ strikes means dropped for good.
    assert R.is_suppressed("pat:k:0", now=1000.0 + 999 * R.DAY) is True


def test_suppressed_keys_subset(ws):
    R.record_dismissal("a", now=1000.0)
    out = R.suppressed_keys(["a", "b"], now=1000.0 + R.DAY)
    assert out == {"a"}


def test_empty_key_ignored(ws):
    R.record_dismissal("", now=1000.0)
    assert R.suppressed_keys([""], now=1000.0) == set()


def test_write_never_raises(tmp_path, monkeypatch):
    blocker = tmp_path / "f"
    blocker.write_text("x")
    monkeypatch.setenv("JARVIS_WORKSPACE", str(blocker))  # workspace path is a file → writes fail
    R.record_dismissal("k", now=1.0)  # must not raise


# --- self-calibrating volume (acted vs dismissed ratio) ---------------------------------------

def test_volume_louder_when_acted(ws):
    for _ in range(4):
        R.record_action("pr:x")
    R.record_dismissal("pr:y", now=1000.0)   # same type "pr", one dismissal
    assert R.volume("pr") == "louder"        # 4 acted / 5 total = 0.8


def test_volume_quieter_when_dismissed(ws):
    for i in range(4):
        R.record_dismissal("synth:a", now=1000.0 + i)
    R.record_action("synth:b")               # 1 acted / 5 total = 0.2
    assert R.volume("synth") == "quieter"


def test_volume_normal_without_enough_signal(ws):
    R.record_action("pat:x")
    assert R.volume("pat") == "normal"       # < 3 datapoints
    assert R.volume("never-seen") == "normal"
