"""Activity watcher: shell/commit shape clustering and the take-this-over brief items."""
from __future__ import annotations

from runner import activity


def test_mask_clusters_parameter_variants():
    a = activity._mask("pytest tests/test_a.py --since 2026-06-01 -n 4")
    b = activity._mask("pytest tests/test_b.py --since 2026-07-01 -n 8")
    assert a == b
    assert "<path>" in a and "<date>" in a and "<n>" in a


def test_read_shell_history_zsh_extended(tmp_path):
    h = tmp_path / "hist"
    h.write_text(": 1720000000:0;make deploy ENV=staging\nplain command here\n",
                 encoding="utf-8")
    cmds = activity.read_shell_history(h)
    assert cmds == ["make deploy ENV=staging", "plain command here"]
    assert activity.read_shell_history(tmp_path / "missing") == []


def test_shell_patterns_filters_trivial():
    cmds = (["ls -la"] * 10 + ["git status"] * 10
            + ["aws s3 sync ./out s3://bucket/x --delete"] * 5)
    pats = activity.shell_patterns(cmds, min_count=4)
    assert len(pats) == 1 and pats[0]["count"] == 5
    assert "aws s3 sync" in pats[0]["example"]


def test_shell_patterns_needs_min_count():
    assert activity.shell_patterns(["aws s3 sync a b --flag"] * 3, min_count=4) == []


def test_brief_items_shell_carries_skill_builder_action():
    (item,) = activity.brief_items(
        shell=[{"shape": "make deploy ENV=<str>", "count": 6,
                "example": "make deploy ENV=staging"}])
    assert item["skill"] == "skill-builder"
    assert "make deploy" in item["action"]
    assert item["key"].startswith("act:sh:")


def test_brief_items_commits_need_multi_repo():
    single = {"shape": "bump deps", "count": 5, "repos": ["one"]}
    multi = {"shape": "bump deps", "count": 5, "repos": ["one", "two", "three"]}
    assert activity.brief_items(commits=[single]) == []
    (item,) = activity.brief_items(commits=[multi])
    assert "3 repos" in item["text"]


def test_cache_roundtrip(tmp_path):
    doc = {"ts": 1.0, "items": [{"text": "x"}]}
    activity.write_cache(tmp_path, doc)
    assert activity.read_cache(tmp_path) == doc
    assert activity.read_cache(tmp_path / "nope") is None


def test_scan_composes(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_SHELL_HISTORY", str(tmp_path / "hist"))
    (tmp_path / "hist").write_text("\n".join(["docker compose up --build -d svc"] * 6),
                                   encoding="utf-8")
    doc = activity.scan([])
    assert doc["shell"] and doc["items"]
    assert doc["commits"] == []
