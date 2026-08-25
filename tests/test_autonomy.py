"""Graduated autonomy ladder: defaults, promotion, and the non-overridable prod ceiling."""
import pytest

from runner import autonomy as A


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    return tmp_path


def test_defaults(ws):
    assert A.decide("read_only") == "allow"
    assert A.decide("open_pr") == "ask"
    assert A.decide("demo_write") == "ask"
    assert A.decide("file_outside_workspace") == "deny"


def test_promote_demo_writes_to_autonomous(ws):
    assert A.set_rule("demo_write", "demo", "AUTONOMOUS") is True
    assert A.decide("demo_write", "demo") == "allow"


def test_assisted_level_is_ask(ws):
    A.set_rule("open_pr", "*", "ASSISTED")
    assert A.decide("open_pr", "anything") == "ask"


def test_prod_write_never_autonomous(ws):
    # The hard ceiling: a standing rule can't make prod writes autonomous, and decide ignores rules.
    assert A.set_rule("prod_write", "acmeco", "AUTONOMOUS") is False
    A.set_rule("prod_write", "acmeco", "TRUSTED")  # even a stored TRUSTED rule...
    assert A.decide("prod_write", "acmeco") == "ask"  # ...is ignored for the non-overridable class


def test_file_outside_workspace_stays_denied(ws):
    assert A.set_rule("file_outside_workspace", "/etc", "AUTONOMOUS") is False
    assert A.decide("file_outside_workspace") == "deny"


def test_invalid_inputs_rejected(ws):
    assert A.set_rule("bogus", "x", "TRUSTED") is False
    assert A.set_rule("demo_write", "x", "GODMODE") is False


def test_set_rule_replaces_same_target(ws):
    A.set_rule("demo_write", "demo", "ASSISTED")
    A.set_rule("demo_write", "demo", "AUTONOMOUS")
    rules = [r for r in A.load_policy() if r["action_class"] == "demo_write" and r["target"] == "demo"]
    assert len(rules) == 1 and rules[0]["level"] == "AUTONOMOUS"


# --- "All permissions given": the blanket grant Jarvis runs under -----------------------------

def test_grant_all_promotes_grantable_classes_only(ws):
    granted = A.grant_all()
    assert set(granted) == set(A.GRANTABLE)
    assert A.is_full_autonomy() is True
    assert A.decide("open_pr", "anything") == "allow"
    assert A.decide("demo_write", "anything") == "allow"
    # The hard ceiling is untouched even under "all permissions".
    assert A.decide("prod_write", "acmeco") == "ask"
    assert A.decide("file_outside_workspace") == "deny"


def test_revoke_all_returns_to_ask(ws):
    A.grant_all()
    assert A.is_full_autonomy() is True
    A.revoke_all()
    assert A.is_full_autonomy() is False
    assert A.decide("demo_write", "anything") == "ask"


def test_full_autonomy_false_before_any_grant(ws):
    assert A.is_full_autonomy() is False


# --- writes_allowed_for: blast-radius → autonomous write posture -----------------------------

def test_read_only_skill_runs_without_unlock(ws):
    blast = {"workspace_only": False, "repo_write": False, "gh_pr": False,
             "db": "prod-replica", "db_writes": "deny"}
    w = A.writes_allowed_for(blast)
    assert w["decision"] == "allow" and w["needs_unlock"] is False


def test_pr_skill_is_allowed_the_pr_is_the_gate(ws):
    blast = {"workspace_only": False, "repo_write": True, "gh_pr": True,
             "db": "none", "db_writes": "deny"}
    w = A.writes_allowed_for(blast)
    assert w["action_class"] == "open_pr"
    assert w["decision"] == "allow" and w["needs_unlock"] is False


def test_demo_writer_asks_until_granted(ws):
    blast = {"workspace_only": False, "repo_write": False, "gh_pr": False,
             "db": "demo", "db_writes": "gated-apply"}
    w = A.writes_allowed_for(blast)
    assert w["action_class"] == "demo_write"
    assert w["decision"] == "ask" and w["needs_unlock"] is True
    A.grant_all()
    w2 = A.writes_allowed_for(blast)
    assert w2["decision"] == "allow" and w2["needs_unlock"] is True


def test_workspace_skill_writes_in_sandbox_without_unlock(ws):
    blast = {"workspace_only": True, "repo_write": True, "gh_pr": False,
             "db": "none", "db_writes": "deny"}
    w = A.writes_allowed_for(blast)
    assert w["decision"] == "allow" and w["needs_unlock"] is False
