"""The gh-PR gate: read-only `gh pr` subcommands are recon and allowed for every profile;
mutating ones stay behind allow_gh_pr."""
from __future__ import annotations

from pathlib import Path

from runner.permissions import _gh_pr_mutating, evaluate
from runner.profiles import get_profile

WS = Path("/tmp/ws")


def _bash(profile, cmd):
    return evaluate(profile, WS, "propose", "Bash", {"command": cmd})


def test_read_subcommands_allowed_without_pr_grant():
    assistant = get_profile("assistant")           # allow_gh_pr=False
    for cmd in ("gh pr list --limit 20", "gh pr view 74 --json title",
                "gh pr diff 74", "gh pr status", "gh pr checks 74"):
        ok, reason = _bash(assistant, cmd)
        assert ok, f"{cmd!r} should be allowed: {reason}"


def test_mutating_subcommands_still_gated():
    assistant = get_profile("assistant")
    for cmd in ("gh pr create --title x", "gh pr merge 74", "gh pr close 74",
                "gh pr review 74 --approve", "gh pr comment 74 -b hi", "gh pr edit 74"):
        ok, _ = _bash(assistant, cmd)
        assert not ok, f"{cmd!r} should be denied"


def test_mixed_command_is_gated():
    ok, _ = _bash(get_profile("assistant"), "gh pr list && gh pr merge 74")
    assert not ok


def test_bare_gh_pr_is_gated():
    assert _gh_pr_mutating("gh pr")
    ok, _ = _bash(get_profile("assistant"), "echo | gh pr")
    assert not ok


def test_pr_profile_may_mutate():
    eng = get_profile("repo-engineer")             # allow_gh_pr=True
    ok, reason = _bash(eng, "gh pr create --title 'fix' --body 'x'")
    assert ok, reason


def test_engineer_writes_confined_to_clone(tmp_path):
    eng = get_profile("repo-engineer")
    clone = tmp_path / "clone"
    ok, _ = evaluate(eng, clone, "propose", "Write",
                     {"file_path": str(clone / "src" / "a.py")})
    assert ok
    ok, _ = evaluate(eng, clone, "propose", "Write",
                     {"file_path": str(tmp_path / "outside.py")})
    assert not ok
