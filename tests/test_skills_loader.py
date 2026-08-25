"""Unit tests for runner.skills_loader against a synthetic target-repo checkout.

These exercise the load/locate path (no git clone, no SDK) by building a tiny checkout in
tmp_path and pointing JARVIS_DEFAULT_LOCAL at it.
"""
from __future__ import annotations

import pytest

from runner.profiles import Profile


@pytest.fixture
def checkout(tmp_path):
    """A minimal target-repo checkout: .claude/skills/<name>/SKILL.md + one companion."""
    skill = tmp_path / ".claude" / "skills" / "my-db-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# My DB skill\nDo the thing safely.")
    (tmp_path / "GUIDE.md").write_text("# Guide\ncompanion content")
    return tmp_path


def test_ensure_checkout_uses_local(monkeypatch, checkout):
    import runner.skills_loader as sl
    monkeypatch.setenv("JARVIS_DEFAULT_LOCAL", str(checkout))
    assert sl.ensure_repo_checkout() == checkout


def test_load_skill_includes_prompt_and_companions(checkout):
    import runner.skills_loader as sl
    profile = Profile(name="my-db-skill", companions=("GUIDE.md",))
    ctx = sl.load_skill(profile, checkout)
    assert "Do the thing safely." in ctx.system_prompt
    assert "# === GUIDE.md ===" in ctx.system_prompt
    assert ctx.skill_dir.name == "my-db-skill"


def test_missing_skill_dir_raises(checkout):
    import runner.skills_loader as sl
    with pytest.raises(FileNotFoundError):
        sl.load_skill(Profile(name="nope"), sl.Path("/nonexistent"))


# --- repo resolution --------------------------------------------------------------------------

def test_resolve_repo_default_from_env(monkeypatch):
    """No repo on the profile → the default repo (JARVIS_DEFAULT_* env)."""
    import runner.skills_loader as sl
    monkeypatch.delenv("JARVIS_DEFAULT_LOCAL", raising=False)
    monkeypatch.setenv("JARVIS_DEFAULT_REPO", "https://github.com/acme/my-service.git")
    monkeypatch.setenv("JARVIS_DEFAULT_REF", "release")
    spec = sl.resolve_repo(None)
    assert spec.name == "my-service"
    assert spec.ref == "release"
    assert spec.slug == "acme/my-service"


def test_resolve_repo_named_derives_url_and_slug(monkeypatch):
    """A named repo with no explicit env derives github.com/<org>/<repo>."""
    import runner.skills_loader as sl
    monkeypatch.delenv("MY_OTHER_REPO", raising=False)
    monkeypatch.delenv("MY_OTHER_LOCAL", raising=False)
    monkeypatch.setenv("JARVIS_GITHUB_ORG", "myorg")
    spec = sl.resolve_repo(Profile(name="x", repo="my-other"))
    assert spec.name == "my-other"
    assert spec.url == "https://github.com/myorg/my-other.git"
    assert spec.slug == "myorg/my-other"
    assert spec.ref == "main"


def test_resolve_repo_named_env_overrides(monkeypatch):
    """<PREFIX>_REPO/_REF/_LOCAL win over the derived defaults."""
    import runner.skills_loader as sl
    monkeypatch.setenv("MY_OTHER_REPO", "git@github.com:acme/other.git")
    monkeypatch.setenv("MY_OTHER_REF", "develop")
    monkeypatch.setenv("MY_OTHER_LOCAL", "/work/other-copy")
    spec = sl.resolve_repo(Profile(name="x", repo="my-other"))
    assert spec.ref == "develop"
    assert spec.local == "/work/other-copy"
    assert spec.slug == "acme/other"


def test_pr_create_hint_uses_profile_repo(monkeypatch):
    import runner.skills_loader as sl
    monkeypatch.delenv("MY_OTHER_REPO", raising=False)
    monkeypatch.setenv("JARVIS_GITHUB_ORG", "myorg")
    hint = sl.pr_create_hint(Profile(name="x", repo="my-other"))
    assert "--repo myorg/my-other" in hint
