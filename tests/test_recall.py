"""Local FTS recall: indexing, incremental refresh, search, and the chat-context gate —
all against throwaway dirs (no real memory/workspace touched)."""
import json

import pytest

from runner import recall


@pytest.fixture
def stores(tmp_path):
    mem = tmp_path / "memory"
    mem.mkdir()
    (mem / "acmeco.md").write_text(
        "# AcmeCo\n\nDecision: the reporting matview rebuild runs Mondays. The upstream "
        "backfill uses reset-and-reprocess from the gap date.\n", encoding="utf-8")
    (mem / "about-you.md").write_text("Name: Alex. Focus: data tooling.", encoding="utf-8")
    ws = tmp_path / "ws"
    (ws / "sessions").mkdir(parents=True)
    (ws / "sessions" / "s1.json").write_text(json.dumps({
        "id": "s1", "started": 10.0, "updated": 20.0,
        "turns": [
            {"ts": 10.0, "prompt": "debug the AcmeCo ingest gap",
             "response": "Root cause was the IR processing schedule; fixed via reprocess."},
            {"ts": 20.0, "prompt": "thanks", "response": "Anytime, sir."},
        ]}), encoding="utf-8")
    return {"mem": mem, "ws": ws}


def _search(stores, q, **kw):
    return recall.search(q, workspace=stores["ws"], memory_dir=stores["mem"], **kw)


def test_search_finds_memory_and_transcripts(stores):
    hits = _search(stores, "AcmeCo matview rebuild")
    assert hits and hits[0]["source"] == "memory" and hits[0]["name"] == "acmeco.md"
    assert "matview" in hits[0]["snippet"]
    hits = _search(stores, "AcmeCo ingest gap root cause")
    assert any(h["source"] == "transcript" and h["session"] == "s1" for h in hits)


def test_source_filter(stores):
    hits = _search(stores, "ingest", source="transcript")
    assert hits and all(h["source"] == "transcript" for h in hits)


def test_incremental_reindex_picks_up_changes(stores):
    assert not _search(stores, "kraken")
    f = stores["mem"] / "acmeco.md"
    f.write_text(f.read_text() + "\nNew note: the kraken pipeline is paused.\n",
                 encoding="utf-8")
    import os
    os.utime(f, (f.stat().st_mtime + 5, f.stat().st_mtime + 5))
    assert _search(stores, "kraken pipeline")          # changed file re-indexed
    f.unlink()
    assert not _search(stores, "kraken pipeline")      # deleted file dropped


def test_fts_syntax_chars_never_crash(stores):
    assert _search(stores, 'AcmeCo "unbalanced OR (weird* NEAR/3') is not None
    assert _search(stores, "!!! ???") == []


def test_context_for_gates_on_specific_prompts(stores):
    # Short/generic → nothing (recall must not spam every turn).
    assert recall.context_for("hi there", workspace=stores["ws"], memory_dir=stores["mem"]) == ""
    ctx = recall.context_for("what did we decide about the AcmeCo matview rebuild schedule",
                             workspace=stores["ws"], memory_dir=stores["mem"])
    assert "acmeco.md" in ctx and ctx.startswith("[Recall")
    # Unrelated but wordy prompt → no strong match → nothing.
    assert recall.context_for("please write a haiku about mountains and rivers today",
                              workspace=stores["ws"], memory_dir=stores["mem"]) == ""


def test_one_corrupt_session_does_not_kill_recall(stores):
    (stores["ws"] / "sessions" / "bad.json").write_text("{truncated", encoding="utf-8")
    hits = _search(stores, "AcmeCo matview rebuild")
    assert hits and hits[0]["name"] == "acmeco.md"           # recall still works
    # And the good transcript is still indexed alongside the skipped bad file.
    assert _search(stores, "AcmeCo ingest gap", source="transcript")


def test_uppercase_operators_do_not_break_search(stores):
    assert _search(stores, "AcmeCo AND NOT OR matview")      # operators neutralized, matches
