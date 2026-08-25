"""Earning autonomy: propose promotion on a clean track record, auto-demote on an incident."""
import pytest

from runner import autonomy as A


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    return tmp_path


import pytest


@pytest.fixture(autouse=True)
def _demo_skill():
    # Register a synthetic demo-DB writer: the generic registry ships none, but the
    # demo_write earn-trust flywheel must keep working for user-added DB skills.
    from runner.profiles import PROFILES, Profile
    PROFILES["db-demo-seed"] = Profile(name="db-demo-seed", db_target="demo",
                                       db_writes="gated-apply")
    yield
    PROFILES.pop("db-demo-seed", None)


def _demo_runs(n, *, errors=0):
    # db-demo-seed writes fall under the demo_write action class.
    rows = [{"type": "turn", "skill": "db-demo-seed", "prompt": f"seed {i}",
             "is_error": i < errors} for i in range(n)]
    return rows


def test_track_record_counts_by_action_class(ws):
    tr = A.track_record("demo_write", _demo_runs(5, errors=1))
    assert tr["runs"] == 5 and tr["incidents"] == 1 and tr["clean"] == 4


def test_promotion_candidate_after_clean_streak(ws):
    cands = A.promotion_candidates(_demo_runs(10), min_clean=10)
    keys = {c["action_class"] for c in cands}
    assert "demo_write" in keys


def test_no_promotion_below_threshold(ws):
    assert A.promotion_candidates(_demo_runs(4), min_clean=10) == []


def test_no_promotion_with_an_incident(ws):
    assert A.promotion_candidates(_demo_runs(12, errors=1), min_clean=10) == []


def test_no_promotion_when_already_granted(ws):
    A.set_rule("demo_write", "*", "AUTONOMOUS")
    cands = A.promotion_candidates(_demo_runs(10), min_clean=10)
    assert "demo_write" not in {c["action_class"] for c in cands}


def test_demote_on_incident_revokes_grant(ws):
    A.set_rule("demo_write", "*", "AUTONOMOUS")
    assert A.decide("demo_write", "demo") == "allow"
    assert A.demote_on_incident("demo_write") is True
    assert A.decide("demo_write", "demo") == "ask"          # back to asking
    assert A.demote_on_incident("demo_write") is False      # nothing left to remove


def test_demote_rejects_non_grantable(ws):
    assert A.demote_on_incident("prod_write") is False
