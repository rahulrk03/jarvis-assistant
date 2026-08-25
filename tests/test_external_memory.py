"""Unit tests for runner.external_memory — cross-project Claude memory ingestion.

A fake Claude home (JARVIS_CLAUDE_HOME) with a couple of project memory stores exercises the
discover / index / body / digest paths offline, plus the env gate and the defensive bounds.
"""
from __future__ import annotations

import importlib

import pytest


def _store(home, slug, *, index, facts):
    """Create ~/.claude/projects/<slug>/memory with a MEMORY.md and per-fact files."""
    mem = home / "projects" / slug / "memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text(index, encoding="utf-8")
    for name, body in facts.items():
        (mem / name).write_text(body, encoding="utf-8")
    return mem


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / ".claude"
    home.mkdir()
    (home / "CLAUDE.md").write_text("# Global\nAlways show your thinking.\n", encoding="utf-8")
    _store(home, "-Users-alex-Work-my-service",
           index="- [Pipeline](pipe.md) — the ingestion pipeline\n",
           facts={"pipe.md": "The pipeline runs nightly.", "db.md": "Postgres on RDS."})
    _store(home, "-Users-apple-Developer-jarvis-skill-agents",
           index="- [Deploy](deploy.md) — EC2 one-box\n", facts={"deploy.md": "Lives on EC2."})
    monkeypatch.setenv("JARVIS_CLAUDE_HOME", str(home))
    monkeypatch.delenv("JARVIS_EXTERNAL_MEMORY", raising=False)
    import runner.external_memory as em
    return importlib.reload(em), home


def test_discover_finds_all_stores(fake_home):
    em, _ = fake_home
    stores = em.discover_stores()
    slugs = {s["slug"] for s in stores}
    assert slugs == {"-Users-alex-Work-my-service",
                     "-Users-apple-Developer-jarvis-skill-agents"}
    ingestion = next(s for s in stores if "my-service" in s["slug"])
    assert ingestion["files"] == 2          # pipe.md + db.md, MEMORY.md excluded
    assert ingestion["label"] == "Work-my-service"
    assert ingestion["index"] is not None


def test_load_indexes_includes_global_and_each_project(fake_home):
    em, _ = fake_home
    out = em.load_indexes()
    assert "Global Claude instructions" in out
    assert "Always show your thinking" in out
    assert "Work-my-service — memory index" in out
    assert "the ingestion pipeline" in out      # MEMORY.md index body present
    assert "The pipeline runs nightly" not in out  # per-fact bodies NOT loaded by indexes


def test_load_bodies_loads_one_projects_facts(fake_home):
    em, _ = fake_home
    out = em.load_bodies("-Users-alex-Work-my-service")
    assert "The pipeline runs nightly." in out
    assert "Postgres on RDS." in out
    # resolvable by readable label too
    assert em.load_bodies("Work-my-service")
    # unknown slug → empty, never raises
    assert em.load_bodies("nope") == ""


def test_summary_counts_stores_and_files(fake_home):
    em, _ = fake_home
    s = em.summary()
    assert s["stores"] == 2
    assert s["files"] == 3
    assert s["updated_epoch"] is not None


def test_cross_project_digest_one_line_per_project(fake_home):
    em, _ = fake_home
    d = em.cross_project_digest()
    assert "CROSS-PROJECT MEMORY" in d
    assert "Work-my-service: 2 notes" in d
    assert "Developer-jarvis-skill-agents: 1 notes" in d


def test_disable_flag_silences_everything(fake_home, monkeypatch):
    em, _ = fake_home
    monkeypatch.setenv("JARVIS_EXTERNAL_MEMORY", "0")
    assert em.enabled() is False
    assert em.load_indexes() == ""
    assert em.load_bodies("-Users-alex-Work-my-service") == ""
    assert em.cross_project_digest() == ""
    assert em.summary() == {"stores": 0, "files": 0, "updated_epoch": None}


def test_missing_claude_home_is_safe(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_HOME", str(tmp_path / "does-not-exist"))
    monkeypatch.delenv("JARVIS_EXTERNAL_MEMORY", raising=False)
    import runner.external_memory as em
    importlib.reload(em)
    assert em.discover_stores() == []
    assert em.load_indexes() == ""
    assert em.summary()["stores"] == 0


def test_oversized_file_is_skipped(fake_home, monkeypatch):
    em, home = fake_home
    big = home / "projects" / "-Users-apple-Big" / "memory"
    big.mkdir(parents=True)
    big.joinpath("MEMORY.md").write_text("x" * (em.MAX_FILE_BYTES + 1), encoding="utf-8")
    out = em.load_indexes()
    # the oversized index is skipped, the small ones still load
    assert "Work-my-service" in out
    assert "x" * 100 not in out
