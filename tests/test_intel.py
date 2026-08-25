"""Tests for the higher-order intelligence layer (runner.intel) + repo-aware knowledge graph."""
from __future__ import annotations

from pathlib import Path

from runner import intel
from runner.knowledge_graph import empty_graph, enrich

CLIENTS = ["acmeco", "globex", "initech"]
SKILLS = [{"id": "repo-assistant"}, {"id": "repo-assistant"},
          {"id": "db-demo-seed"}]


def _graph_with(*runs) -> dict:
    """Build a graph from (skill, prompt, is_error, repo) tuples."""
    g = empty_graph()
    for i, (skill, prompt, err, repo) in enumerate(runs):
        enrich(g, skill=skill, prompt=prompt, is_error=err, clients=CLIENTS, repo=repo, now=1000 + i)
    return g


# --- repo-aware knowledge graph ---------------------------------------------------------------

def test_enrich_tags_repo_and_appears_in():
    g = _graph_with(("repo-assistant", "AcmeCo ingest gap", False, "my-service"),
                    ("repo-assistant", "AcmeCo IR processing", True, "my-other-service"))
    acmeco = g["entities"]["acmeco"]
    assert set(acmeco["appears_in"]) == {"my-service", "my-other-service"}
    assert {i["repo"] for i in acmeco["recent_issues"]} == {"my-service", "my-other-service"}


# --- failure prediction -----------------------------------------------------------------------

def test_failure_prediction_surfaces_recurring_error_skill():
    g = _graph_with(("repo-assistant", "AcmeCo oauth fail", True, "my-other-service"),
                    ("repo-assistant", "AcmeCo oauth fail again", True, "my-other-service"))
    out = intel.failure_prediction("check the AcmeCo issue", CLIENTS, g)
    assert out and out[0]["entity"] == "acmeco" and out[0]["skill"] == "repo-assistant"
    assert out[0]["count"] == 2


def test_failure_prediction_silent_without_repeated_errors():
    g = _graph_with(("repo-assistant", "AcmeCo fine", False, "my-other-service"))
    assert intel.failure_prediction("AcmeCo", CLIENTS, g) == []


# --- pre-run risk (KG-aware) ------------------------------------------------------------------

def test_pre_run_risk_flags_costly_history():
    g = _graph_with(("db-demo-seed", "rebuild matview for AcmeCo", False, "my-service"))
    out = intel.pre_run_risk("reset and rebuild the matview for AcmeCo", CLIENTS, g)
    assert out and out[0]["operation"] in intel._COSTLY


def test_pre_run_risk_quiet_when_prompt_not_costly():
    g = _graph_with(("db-demo-seed", "rebuild matview for AcmeCo", False, "my-service"))
    assert intel.pre_run_risk("just count AcmeCo rows", CLIENTS, g) == []


# --- approach A/B -----------------------------------------------------------------------------

def test_ab_suggestion_on_mixed_results():
    entries = [{"skill": "x", "prompt": "reset video for AcmeCo on 2026-06-01", "is_error": True},
               {"skill": "x", "prompt": "reset video for Initech on 2026-06-08", "is_error": True},
               {"skill": "x", "prompt": "reset video for Globex on 2026-06-09", "is_error": False}]
    out = intel.ab_suggestion("x", "reset video for Hearts on 2026-06-10", entries)
    assert out and out["resolved"] == 1 and out["total"] == 3


def test_ab_suggestion_none_when_consistent():
    entries = [{"skill": "x", "prompt": "reset video for AcmeCo on 2026-06-01", "is_error": False}
               for _ in range(3)]
    assert intel.ab_suggestion("x", "reset video for Hearts on 2026-06-10", entries) is None


# --- cross-project ----------------------------------------------------------------------------

def test_knowledge_gaps_flags_thin_repos():
    g = _graph_with(("repo-assistant", "AcmeCo", False, "my-service"),
                    ("repo-assistant", "AcmeCo", False, "my-service"))
    gaps = intel.knowledge_gaps(g, ["my-service", "my-third-service"])
    repos = {x["repo"] for x in gaps}
    assert "my-third-service" in repos and "my-service" not in repos


def test_cross_project_patterns_client_multi_repo():
    g = _graph_with(("repo-assistant", "AcmeCo gap", False, "my-service"),
                    ("repo-assistant", "AcmeCo gap", True, "my-other-service"))
    out = intel.cross_project_patterns(g)
    kinds = {p["kind"] for p in out}
    assert "client_multi_repo" in kinds


def test_route_with_graph_prefers_unresolved_issue():
    g = _graph_with(("repo-assistant", "AcmeCo IR processing", True, "my-other-service"))
    r = intel.route_with_graph("check the AcmeCo issue", SKILLS, g, CLIENTS)
    assert r and r["skill"] == "repo-assistant" and r["repo"] == "my-other-service"
    assert r["via"] == "graph"


def test_route_with_graph_none_when_resolved():
    g = _graph_with(("repo-assistant", "AcmeCo IR processing", False, "my-other-service"))
    assert intel.route_with_graph("AcmeCo", SKILLS, g, CLIENTS) is None


# --- presence: task memory + quips ------------------------------------------------------------

def test_write_last_task_roundtrips(tmp_path: Path):
    intel.write_last_task(tmp_path, skill="repo-assistant",
                          prompt="debug the AcmeCo IR gap", now=1000)
    import json
    rec = json.loads((tmp_path / "last_task.json").read_text())
    assert rec["skill"] == "repo-assistant" and "AcmeCo" in rec["summary"]


def test_classify_outcome_extremes():
    assert intel.classify_outcome(0.05, is_error=False) == "economical"
    assert intel.classify_outcome(3.0, is_error=True) == "wasteful"
    assert intel.classify_outcome(0.5, is_error=False) is None


def test_maybe_quip_is_rare(tmp_path: Path):
    # First cheap-clean run quips; the next few are silent (rate-limited to once per `every`).
    first = intel.maybe_quip(tmp_path, cost=0.05, is_error=False, every=5)
    assert first in intel.QUIPS["economical"]
    silent = [intel.maybe_quip(tmp_path, cost=0.05, is_error=False, every=5) for _ in range(3)]
    assert all(s is None for s in silent)


# --- presence: "Sir, I noticed…" anomaly scan -------------------------------------------------

def test_scan_anomalies_flags_stale_memory_and_prs():
    now = 1_000_000.0
    items = intel.scan_anomalies(
        now=now, memory_updated_epoch=now - 10 * 86400.0,
        review_findings=[{"skill": "x", "text": "x failed 3/4 runs this week"}],
        stale_pr_days=[{"title": "A", "age_days": 6}])
    keys = {i["key"] for i in items}
    assert keys == {"noticed:mem", "noticed:review:x", "pr:A"}  # pr: = canonical shared key
    assert all(i["text"].startswith("Sir, I noticed") for i in items)


def test_run_anomaly_scan_roundtrips_pending(tmp_path: Path):
    intel.run_anomaly_scan(tmp_path, now=1_000_000.0, memory_updated_epoch=1.0)  # very stale
    pending = intel.read_pending(tmp_path)
    assert pending and pending[0]["key"] == "noticed:mem"


def test_read_pending_empty_when_absent(tmp_path: Path):
    assert intel.read_pending(tmp_path) == []


def test_scan_task_fires_immediately_on_seed(tmp_path, monkeypatch):
    """The anomaly scan (now a scheduler system task, not its own loop in server.py) must be
    seeded with run_at=now so the first poll runs it at boot — not one full interval later.
    Regression guard: a delayed first scan means no 'Sir, I noticed…' items until hours
    after every restart."""
    from runner import scheduler, tasks
    monkeypatch.setenv("JARVIS_SCAN_INTERVAL_H", "6")
    monkeypatch.setenv("JARVIS_ESTATE_SWEEP", "off")
    scheduler.ensure_system_tasks(tmp_path, now=100.0)
    (t,) = [x for x in tasks.list_tasks(tmp_path) if x.get("kind") == "scan"]
    assert t["run_at"] == 100.0, "scan must be due immediately at boot, not after 6h"
    assert t["schedule"] == "every 6h"


# --- "I've been thinking…" cross-source timing correlation ------------------------------------

def _note(workspace: Path, name: str, body: str, *, mtime: float) -> None:
    """Write a notes/ markdown file with a controlled mtime (the thread's age)."""
    import os
    nd = workspace / "notes"
    nd.mkdir(parents=True, exist_ok=True)
    p = nd / name
    p.write_text(body, encoding="utf-8")
    os.utime(p, (mtime, mtime))


def test_correlate_threads_aligns_note_with_logged_issue(tmp_path: Path):
    now = 2_000_000.0
    # An open AcmeCo thread left ~12 days ago…
    _note(tmp_path, "acmeco.md", "- [ ] AcmeCo IR processing schedule still looks off\n",
          mtime=now - 12 * 86400.0)
    # …and a logged issue on AcmeCo ~2 days ago — within the window → should correlate.
    g = empty_graph()
    enrich(g, skill="repo-assistant", prompt="AcmeCo IR processing gap", is_error=True,
           clients=CLIENTS, repo="my-other-service", now=now - 2 * 86400.0)
    out = intel.correlate_threads(tmp_path, graph=g, now=now)
    assert len(out) == 1
    item = out[0]
    assert item["entity"] == "acmeco"
    assert "timing aligns" in item["text"].lower()
    assert "acmeco.md" in item["text"].lower()
    assert item["key"].startswith("corr:acmeco:")


def test_correlate_threads_skips_when_no_temporal_alignment(tmp_path: Path):
    now = 2_000_000.0
    # Note is recent, but the only AcmeCo activity is ~200 days old → outside the 30-day window.
    _note(tmp_path, "acmeco.md", "TODO: revisit AcmeCo IR processing\n", mtime=now - 1 * 86400.0)
    g = empty_graph()
    enrich(g, skill="repo-assistant", prompt="AcmeCo IR processing gap", is_error=True,
           clients=CLIENTS, repo="my-other-service", now=now - 200 * 86400.0)
    assert intel.correlate_threads(tmp_path, graph=g, now=now) == []


def test_correlate_threads_needs_a_named_client(tmp_path: Path):
    now = 2_000_000.0
    # Open thread mentions no known client → nothing to align against.
    _note(tmp_path, "misc.md", "- [ ] tidy up the dashboard styling\n", mtime=now - 3 * 86400.0)
    g = empty_graph()
    enrich(g, skill="repo-assistant", prompt="AcmeCo IR processing gap", is_error=True,
           clients=CLIENTS, repo="my-other-service", now=now - 2 * 86400.0)
    assert intel.correlate_threads(tmp_path, graph=g, now=now) == []


def test_correlate_threads_uses_typical_fix_as_next_step(tmp_path: Path):
    now = 2_000_000.0
    _note(tmp_path, "initech.md", "- [ ] Initech data gap after the weekend fixture\n",
          mtime=now - 5 * 86400.0)
    g = empty_graph()
    # A resolved run sets typical_fix on the client → the correlation offers it.
    enrich(g, skill="repo-assistant", prompt="Initech data gap reprocess", is_error=False,
           clients=CLIENTS, repo="my-other-service", now=now - 1 * 86400.0)
    out = intel.correlate_threads(tmp_path, graph=g, now=now)
    assert out and "repo-assistant" in out[0]["text"]


# --- Self-review pass (quality gate wired into the web system prompt) ---------------------------

def test_self_review_note_exists_and_is_scoped():
    note = intel.SELF_REVIEW_NOTE
    assert "SELF-REVIEW BEFORE PRESENTING" in note
    # It must cover the three review axes...
    for axis in ("Correctness", "Completeness", "Consequences"):
        assert axis in note
    # ...stay an internal pass (not narrated)...
    assert "do not narrate" in note.lower()
    # ...and explicitly exempt trivial replies so cheap turns pay no tax.
    assert "trivial" in note.lower()


def test_self_review_note_wired_into_web_system_extra():
    """The web launch path must append SELF_REVIEW_NOTE to every skill's system note."""
    import inspect

    from runner import server
    src = inspect.getsource(server.WebSession._launch)
    assert "SELF_REVIEW_NOTE" in src
    # imported from intel alongside the other prompt halves
    assert "from .intel import" in src and "SELF_REVIEW_NOTE" in src


# --- extract_next_step -----------------------------------------------------------------------

def test_extract_next_step_parses_last_next_line():
    text = "Here is the answer.\n\nNext: run pytest on the new module"
    assert intel.extract_next_step(text) == "run pytest on the new module"

def test_extract_next_step_returns_none_when_absent():
    assert intel.extract_next_step("All done. Nothing left.") is None

def test_extract_next_step_picks_last_occurrence():
    # Edge case: 'Next:' appears mid-response then again at end
    text = "Next: first mention (mid-text)\n\nsome more work\n\nNext: final step"
    assert intel.extract_next_step(text) == "final step"

def test_write_last_task_stores_next_step(tmp_path):
    intel.write_last_task(tmp_path, skill="assistant", prompt="debug X",
                          summary="Investigated X", next_step="check the logs")
    import json
    rec = json.loads((tmp_path / "last_task.json").read_text())
    assert rec["next_step"] == "check the logs"

def test_context_first_note_exists_and_wired():
    assert "CONTEXT_FIRST_NOTE" in dir(intel)
    note = intel.CONTEXT_FIRST_NOTE
    assert "memory/" in note or "memory" in note.lower()
    assert "run_log" in note or "run log" in note.lower()
    import inspect
    from runner import server
    src = inspect.getsource(server)
    assert "CONTEXT_FIRST_NOTE" in src
