"""Flywheel additions: run-log outcome summary, per-problem-type history, unresolved threads."""
from runner.analytics import approach_history
from runner.intel import unresolved_threads
from runner.run_log import append_run_log, replace_entry, summarize_run, swap_summary


# --- summarize_run (run-log "what was found") -------------------------------------------------

def test_summarize_strips_filler_and_markdown():
    s = summarize_run("Sure! **Here's** what I found: the AcmeCo feed stopped on 2026-01-01.")
    assert "found" in s.lower() or "acmeco" in s.lower()
    assert "**" not in s and not s.lower().startswith("sure")


def test_summarize_drops_code_blocks():
    s = summarize_run("The count is wrong.\n```sql\nSELECT 1;\n```\n")
    assert "SELECT" not in s and "count is wrong" in s.lower()


def test_summarize_caps_length():
    assert len(summarize_run("x. " * 200, limit=140)) <= 140


def test_summarize_empty():
    assert summarize_run("") == ""
    assert summarize_run("```\nonly code\n```") == ""


# --- run-log entry round-trip + background summary upgrade -------------------------------------

def test_append_returns_entry_and_swap_replaces_summary(tmp_path, monkeypatch):
    monkeypatch.setattr("runner.run_log.MEMORY_DIR", tmp_path)
    entry = append_run_log(skill="assistant", prompt="do a thing", summary="found X; Y open",
                           is_error=False, subtype="success", cost=0.12, turns=2)
    assert entry and "found X; Y open" in entry
    # The background LLM upgrade swaps just the summary, keeping the rest of the line.
    upgraded = swap_summary(entry, "resolved the gap; nothing left open")
    assert upgraded.rsplit(" · ", 1)[0] == entry.rsplit(" · ", 1)[0]   # prefix unchanged
    assert replace_entry(entry, upgraded) is True
    text = (tmp_path / "run_log.md").read_text(encoding="utf-8")
    assert "resolved the gap" in text and "found X; Y open" not in text
    assert replace_entry(entry, upgraded) is False  # already gone → no-op


# --- approach_history (outcome per problem-type) ----------------------------------------------

def _turns(skill, prompt, results):
    return [{"type": "turn", "skill": skill, "prompt": prompt, "is_error": not ok} for ok in results]


def test_approach_history_none_below_min():
    rows = _turns("repo-assistant", "check AcmeCo feed", [True])
    assert approach_history("repo-assistant", "check AcmeCo feed", rows) is None


def test_approach_history_verdicts():
    rows = _turns("repo-assistant", "check AcmeCo feed", [True, True, True, True])
    h = approach_history("repo-assistant", "check Initech feed", rows)  # same shape
    assert h["total"] == 4 and h["verdict"] == "reliable"

    mixed = _turns("repo-assistant", "reset AcmeCo video", [True, False, False])
    m = approach_history("repo-assistant", "reset Initech video", mixed)
    assert m["verdict"] in ("mixed", "struggling") and m["resolved"] == 1


# --- unresolved_threads ("I've been thinking…") -----------------------------------------------

def test_unresolved_threads_finds_open_items(tmp_path):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "todos.md").write_text(
        "# Todos\n- [ ] follow up on the Initech backfill\n- [x] done thing\nTODO: ping ops\n",
        encoding="utf-8")
    out = unresolved_threads(tmp_path, memory_dir=tmp_path / "none")
    texts = " ".join(t["text"].lower() for t in out)
    assert "initech backfill" in texts
    assert "ping ops" in texts
    assert "done thing" not in texts  # checked items are skipped


def test_unresolved_threads_empty_when_nothing_open(tmp_path):
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "n.md").write_text("Just prose, nothing open.\n", encoding="utf-8")
    assert unresolved_threads(tmp_path, memory_dir=tmp_path / "none") == []
