"""Per-skill run governors: a Profile's budget/turn caps override the global defaults."""
from pathlib import Path

from runner.agent_runner import DEFAULT_MAX_TURNS, build_options
from runner.profiles import PROFILES, Profile, get_profile
from runner.skills_loader import SkillContext


def _opts(skill, **kw):
    prof = get_profile(skill)
    ctx = SkillContext(system_prompt="P", checkout=Path("/tmp"), skill_dir=Path("/tmp"))
    return build_options(profile=prof, skill_ctx=ctx, cwd=Path("/tmp"), mode="propose",
                         allowed_tools=["Read"], **kw)


def test_assistant_has_its_own_cheaper_budget(monkeypatch):
    monkeypatch.delenv("JARVIS_MAX_USD", raising=False)  # global default would be $5
    assert get_profile("assistant").max_budget_usd == 5.0
    assert _opts("assistant").max_budget_usd == 5.0


def test_repo_engineer_has_more_headroom(monkeypatch):
    monkeypatch.setenv("JARVIS_MAX_USD", "50")  # global is 50; codegen profile overrides to 10
    assert _opts("repo-engineer").max_budget_usd == 10.0


def test_profile_none_inherits_global_budget(monkeypatch):
    monkeypatch.setenv("JARVIS_MAX_USD", "7")
    assert get_profile("mac-control").max_budget_usd is None
    assert _opts("mac-control").max_budget_usd == 7.0


def test_env_zero_uncaps_everything(monkeypatch):
    # JARVIS_MAX_USD=0 = local/dev "unlimited" — it lifts PER-SKILL caps too, not just the
    # global default. (The per-skill caps protect the shared cloud box, whose env never sets 0.)
    monkeypatch.setenv("JARVIS_MAX_USD", "0")
    assert _opts("jira-triage").max_budget_usd is None       # profile caps at 3.0 otherwise
    assert _opts("repo-engineer").max_budget_usd is None     # profile caps at 10.0 otherwise
    assert _opts("mac-control").max_budget_usd is None
    monkeypatch.setenv("JARVIS_MAX_USD", "unlimited")        # spelled-out alias
    assert _opts("assistant").max_budget_usd is None


def test_zero_on_profile_means_uncapped(monkeypatch):
    monkeypatch.setenv("JARVIS_MAX_USD", "9")
    # A profile that explicitly sets 0 disables the cap regardless of the global.
    prof = Profile(name="x", local_skill=True, repo_write=True, max_budget_usd=0)
    monkeypatch.setitem(PROFILES, "x", prof)
    ctx = SkillContext(system_prompt="P", checkout=Path("/tmp"), skill_dir=Path("/tmp"))
    opts = build_options(profile=prof, skill_ctx=ctx, cwd=Path("/tmp"), mode="propose",
                         allowed_tools=["Read"])
    assert opts.max_budget_usd is None


def test_max_turns_override(monkeypatch):
    prof = Profile(name="y", local_skill=True, repo_write=True, max_turns_override=12)
    ctx = SkillContext(system_prompt="P", checkout=Path("/tmp"), skill_dir=Path("/tmp"))
    opts = build_options(profile=prof, skill_ctx=ctx, cwd=Path("/tmp"), mode="propose",
                         allowed_tools=["Read"])
    assert opts.max_turns == 12
    # No override → the global backstop.
    assert _opts("assistant").max_turns == DEFAULT_MAX_TURNS
