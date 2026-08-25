"""Estate registry, sweep, and brief distillation."""
from __future__ import annotations

import json
import subprocess
import time

import pytest

from runner import estate


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "projects.json"
    monkeypatch.setenv("JARVIS_PROJECTS_FILE", str(path))
    return path


def _git_repo(base, name):
    repo = base / name
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "--allow-empty", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def test_registry_roundtrip(registry):
    assert estate.load_registry() == []
    estate.save_registry([{"name": "a", "path": "/tmp/a"}, {"bad": "entry"}])
    assert estate.load_registry() == [{"name": "a", "path": "/tmp/a"}]


def test_registry_corrupt_is_empty(registry):
    registry.write_text("{nope", encoding="utf-8")
    assert estate.load_registry() == []


def test_discover_finds_git_repos(registry, tmp_path):
    root = tmp_path / "dev"
    _git_repo(root, "proj-a")
    (root / "not-a-repo").mkdir()
    found = estate.discover(roots=[str(root)])
    assert [p["name"] for p in found] == ["proj-a"]


def test_discover_keeps_existing(registry, tmp_path):
    estate.save_registry([{"name": "keep", "path": "/somewhere/keep"}])
    root = tmp_path / "dev"
    _git_repo(root, "proj-b")
    names = {p["name"] for p in estate.discover(roots=[str(root)])}
    assert names == {"keep", "proj-b"}


def test_sweep_project_git_facts(tmp_path):
    repo = _git_repo(tmp_path, "proj")
    (repo / "wip.txt").write_text("x", encoding="utf-8")
    snap = estate.sweep_project({"name": "proj", "path": str(repo)}, with_prs=False)
    assert snap["reachable"] and snap["dirty_files"] == 1
    assert snap["last_commit_age_days"] < 1
    assert "branch" in snap


def test_sweep_unreachable(tmp_path):
    snap = estate.sweep_project({"name": "gone", "path": str(tmp_path / "nope")})
    assert snap["reachable"] is False


def test_sweep_cache_roundtrip(tmp_path):
    doc = {"ts": 1.0, "projects": []}
    estate.write_sweep(tmp_path, doc)
    assert estate.read_sweep(tmp_path) == doc
    assert estate.read_sweep(tmp_path / "missing") is None


def test_brief_items_prioritized():
    now = time.time()
    doc = {"ts": now, "projects": [
        {"name": "quiet", "reachable": True, "dirty_files": 0},
        {"name": "stale-pr", "reachable": True,
         "open_prs": [{"title": "fix", "age_days": 5.0, "url": "u"}]},
        {"name": "wip", "reachable": True, "dirty_files": 4, "last_commit_age_days": 3.0},
        {"name": "gone", "reachable": False},
    ]}
    items = estate.brief_items(doc, now=now, max_items=10)
    texts = " | ".join(i["text"] for i in items)
    assert "stale-pr" in texts and "wip" in texts and "gone" in texts
    assert "quiet" not in texts
    assert items[0]["priority"] <= items[-1]["priority"]   # sorted, PR item first


def test_brief_items_stale_sweep_silent():
    doc = {"ts": 100.0, "projects": [{"name": "x", "reachable": False}]}
    assert estate.brief_items(doc, now=100.0 + 3 * 86400) == []
    assert estate.brief_items(None) == []


def test_wip_item_carries_action():
    now = time.time()
    doc = {"ts": now, "projects": [
        {"name": "wip", "path": "/p/wip", "reachable": True,
         "dirty_files": 2, "last_commit_age_days": 5.0}]}
    (item,) = estate.brief_items(doc, now=now)
    assert item["skill"] == "assistant" and "/p/wip" in item["action"]
