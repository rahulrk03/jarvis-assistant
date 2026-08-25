"""Blast-radius summary derived from skill profiles."""
from runner.profiles import PROFILES, blast_radius


def test_assistant_is_workspace_only():
    b = blast_radius("assistant")
    assert b["workspace_only"] is True
    assert b["db"] == "none" and b["gh_pr"] is False


def test_repo_engineer_can_open_pr():
    b = blast_radius("repo-engineer")
    assert b["gh_pr"] is True and b["repo_write"] is True


def test_db_profiles_summarize(monkeypatch):
    # The registry ships no DB skills, but user-added ones must summarize correctly.
    from runner.profiles import Profile
    monkeypatch.setitem(PROFILES, "db-demo-seed",
                        Profile(name="db-demo-seed", db_target="demo", db_writes="gated-apply"))
    monkeypatch.setitem(PROFILES, "db-debug",
                        Profile(name="db-debug", db_target="prod-replica", db_writes="deny"))
    assert blast_radius("db-demo-seed")["db"] == "demo"
    assert blast_radius("db-demo-seed")["db_writes"] == "gated-apply"
    b = blast_radius("db-debug")
    assert b["db"] == "prod-replica" and b["db_writes"] == "deny"


def test_unknown_skill_most_restrictive():
    b = blast_radius("does-not-exist")
    assert b == {"workspace_only": True, "repo_write": False, "gh_pr": False,
                 "db": "none", "db_writes": "deny"}


def test_every_profile_summarizes_without_error():
    for name in PROFILES:
        b = blast_radius(name)
        assert set(b) == {"workspace_only", "repo_write", "gh_pr", "db", "db_writes"}


def test_skill_builder_registered_and_workspace_confined():
    assert "skill-builder" in PROFILES
    p = PROFILES["skill-builder"]
    assert p.local_skill is True and p.repo_write is True
    # The skill builder must never touch a DB or open PRs directly — the draft review is the gate.
    b = blast_radius("skill-builder")
    assert b["workspace_only"] is True and b["db"] == "none" and b["gh_pr"] is False

