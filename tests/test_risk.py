"""Calibrated pushback risk assessment."""
from runner.risk import assess

REPLICA = {"db": "prod-replica", "db_writes": "deny"}
DEMO = {"db": "demo", "db_writes": "gated-apply"}
WORKSPACE = {"db": "none", "db_writes": "deny", "workspace_only": True}


def test_quiet_for_safe_request():
    assert assess("show me the row counts for AcmeCo", WORKSPACE, unlock=False) is None


def test_destructive_phrasing_warns():
    w = assess("drop table sponsor_value", WORKSPACE, unlock=False)
    assert w and "destructive" in w


def test_unlock_on_prod_replica_warns():
    w = assess("update the records", REPLICA, unlock=True)
    assert w and "production replica" in w


def test_unlock_on_demo_is_quiet():
    # Demo DB is low blast radius — unlocking there shouldn't trigger pushback on its own.
    assert assess("seed some demo rows", DEMO, unlock=True) is None


def test_locked_prod_replica_is_quiet():
    assert assess("read the latest imported rows", REPLICA, unlock=False) is None


def test_combines_signals():
    w = assess("truncate the table", REPLICA, unlock=True)
    assert "destructive" in w and "production replica" in w
