"""Tests for the advisory working-tree lock (runner/worklock.py)."""
import os

from runner import worklock


def test_acquire_then_conflict_then_release(tmp_path):
    root = tmp_path / "locks"
    checkout = tmp_path / "repo"
    checkout.mkdir()

    # Session A takes it.
    a = worklock.acquire(checkout, "sessA", root=root)
    assert a["ok"] is True

    # Session B is refused while A (this live pid) holds it.
    b = worklock.acquire(checkout, "sessB", root=root)
    assert b["ok"] is False
    assert b["holder"]["session"] == "sessA"

    # A releases; now B can take it.
    assert worklock.release(checkout, "sessA", root=root) is True
    b2 = worklock.acquire(checkout, "sessB", root=root)
    assert b2["ok"] is True


def test_reentrant_same_session(tmp_path):
    root = tmp_path / "locks"
    checkout = tmp_path / "repo"
    checkout.mkdir()
    assert worklock.acquire(checkout, "sessA", root=root)["ok"] is True
    # Same session re-acquiring is fine (refreshes its own lock).
    assert worklock.acquire(checkout, "sessA", root=root)["ok"] is True


def test_stale_lock_is_reclaimed(tmp_path):
    root = tmp_path / "locks"
    checkout = tmp_path / "repo"
    checkout.mkdir()
    # A holds it "now".
    worklock.acquire(checkout, "sessA", root=root, now=1000.0)
    # Much later, B acquires past the stale window → reclaim succeeds.
    b = worklock.acquire(checkout, "sessB", root=root, now=1000.0 + worklock.STALE_SECONDS + 1)
    assert b["ok"] is True


def test_dead_holder_pid_is_reclaimed(tmp_path):
    root = tmp_path / "locks"
    checkout = tmp_path / "repo"
    checkout.mkdir()
    # Hand-write a lock owned by an impossible pid (treated as dead).
    path = worklock._lock_path(checkout, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"session":"ghost","pid":0,"ts":999999999999}', encoding="utf-8")
    # A live session reclaims it despite the recent ts, because pid 0 isn't alive.
    assert worklock.acquire(checkout, "sessA", root=root)["ok"] is True


def test_holder_reports_live_owner_and_none_when_free(tmp_path):
    root = tmp_path / "locks"
    checkout = tmp_path / "repo"
    checkout.mkdir()
    assert worklock.holder(checkout, root=root) is None
    worklock.acquire(checkout, "sessA", root=root)
    h = worklock.holder(checkout, root=root)
    assert h and h["session"] == "sessA" and h["pid"] == os.getpid()


def test_distinct_checkouts_dont_collide(tmp_path):
    root = tmp_path / "locks"
    (tmp_path / "r1").mkdir()
    (tmp_path / "r2").mkdir()
    assert worklock.acquire(tmp_path / "r1", "sessA", root=root)["ok"] is True
    # A different checkout is an independent lock — B is not blocked.
    assert worklock.acquire(tmp_path / "r2", "sessB", root=root)["ok"] is True
