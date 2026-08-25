"""The taste profile — corpus assembly, distillation, and engineer-leg injection.
Hermetic: git repos are built in tmp; the model is faked."""
import asyncio
import json
import subprocess

import pytest

from runner import taste


def _repo(base, name, subjects):
    repo = base / name
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "op@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Operator"], cwd=repo, check=True)
    for i, s in enumerate(subjects):
        (repo / f"f{i}.py").write_text(f"def fn_{i}():\n    return {i}\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", s], cwd=repo, check=True)
    return repo


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = _repo(tmp_path, "alpha", ["feat(x): add the frobnicator", "fix(y): guard nulls"])
    ws = tmp_path / "ws"
    (ws / "sessions").mkdir(parents=True)
    (ws / "sessions" / "s1.json").write_text(json.dumps({"id": "s1", "turns": [
        {"ts": 1, "prompt": "Review once more and suggest enhancement", "response": "…"},
        {"ts": 2, "prompt": "[Resuming an earlier conversation…]", "response": "…"},
        {"ts": 3, "prompt": "NIGHT-SHIFT ASSESSMENT of the repo", "response": "…"},
    ]}), encoding="utf-8")
    (ws / "night_shift.json").write_text(json.dumps({"prs": {
        "https://github.com/a/x/pull/1": {"repo": str(repo), "ts": 1, "state": "merged"},
        "https://github.com/a/x/pull/2": {"repo": str(repo), "ts": 2, "state": "closed"},
    }}), encoding="utf-8")
    mem = tmp_path / "memory"
    mem.mkdir()
    monkeypatch.setattr(taste, "MEMORY_DIR", mem)
    return {"repo": repo, "ws": ws, "mem": mem}


def test_corpus_gathers_all_three_evidence_kinds(world):
    corpus = taste.build_corpus([{"name": "alpha", "path": str(world["repo"])}], world["ws"])
    assert "frobnicator" in corpus and "sample diff" in corpus       # commits + real diffs
    assert "merged: https://github.com/a/x/pull/1" in corpus         # his verdicts
    assert "Review once more" in corpus                              # his own words…
    assert "Resuming an earlier" not in corpus                       # …not machine prompts
    assert "NIGHT-SHIFT" not in corpus


def test_update_writes_profile_and_engineer_note(world, monkeypatch):
    async def fake_complete(system, user, **kw):
        assert "frobnicator" in user
        return "# Operator taste profile\n\n## Commits\n- write subjects as type(scope): …\n"
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    res = asyncio.run(taste.update_profile(
        [{"name": "alpha", "path": str(world["repo"])}], world["ws"], now=1756000000))
    assert res["ok"] and res["wrote"]
    assert "type(scope)" in taste.load_profile()
    note = taste.engineer_note()
    assert note.startswith("\n\n[OPERATOR TASTE") and "type(scope)" in note


def test_model_failure_keeps_previous_profile(world, monkeypatch):
    taste.profile_path().write_text("# old profile\n- keep me\n", encoding="utf-8")

    async def fake_complete(system, user, **kw):
        return None
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    res = asyncio.run(taste.update_profile(
        [{"name": "alpha", "path": str(world["repo"])}], world["ws"]))
    assert res["ok"] and not res["wrote"]
    assert "keep me" in taste.load_profile()


def test_thin_corpus_skips_distillation(world, monkeypatch):
    called = []

    async def fake_complete(system, user, **kw):
        called.append(1)
        return "x"
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    res = asyncio.run(taste.update_profile([], world["ws"]))   # no repos → thin corpus
    assert res["ok"] and not res["wrote"] and called == []     # no wasted model call


def test_engineer_note_empty_without_profile(world):
    assert taste.engineer_note() == ""
