"""Predictive analytics over audit entries: baseline, anomaly, rhythm, health."""
from runner import analytics as A

# A Monday in UTC (2024-01-01 was a Monday); +N days steps the weekday.
MON = 1_704_067_200.0  # 2024-01-01 00:00:00 UTC
DAY = 86400.0


def _turn(skill, cost=0.1, turns=4, is_error=False, ts=MON):
    return {"type": "turn", "skill": skill, "cost": cost, "turns": turns,
            "is_error": is_error, "ts": ts}


def test_baseline_needs_three_runs():
    assert A.skill_baseline("k", entries=[_turn("k"), _turn("k")]) == {"n": 2}
    b = A.skill_baseline("k", entries=[_turn("k", 0.1), _turn("k", 0.2), _turn("k", 0.3)])
    assert b["n"] == 3 and b["cost_mean"] == 0.2 and b["cost_sd"] > 0


def test_baseline_ignores_errors_and_other_skills():
    entries = [_turn("k", 0.1), _turn("k", 0.2), _turn("k", 0.3),
               _turn("k", 9.0, is_error=True), _turn("other", 9.0)]
    assert A.skill_baseline("k", entries=entries)["n"] == 3


def test_anomaly_flags_high_cost():
    entries = [_turn("k", 0.10), _turn("k", 0.11), _turn("k", 0.12), _turn("k", 0.10)]
    res = A.is_anomalous("k", cost=2.0, entries=entries)
    assert res["anomalous"] is True and res["reasons"]


def test_anomaly_quiet_within_baseline():
    entries = [_turn("k", 0.10), _turn("k", 0.11), _turn("k", 0.12)]
    assert A.is_anomalous("k", cost=0.11, entries=entries)["anomalous"] is False


def test_anomaly_no_baseline_is_not_anomalous():
    assert A.is_anomalous("k", cost=99.0, entries=[_turn("k")])["anomalous"] is False


def test_recurring_patterns_groups_by_weekday():
    # 3 Monday runs of skill k + 1 Tuesday run; only the Monday cluster should surface at min 3.
    entries = [_turn("k", ts=MON), _turn("k", ts=MON + 7 * DAY), _turn("k", ts=MON + 14 * DAY),
               _turn("k", ts=MON + DAY)]
    pats = A.recurring_patterns(min_count=3, entries=entries)
    assert len(pats) == 1
    assert pats[0]["skill"] == "k" and pats[0]["weekday_name"] == "Monday" and pats[0]["count"] == 3


def test_skill_health_error_rate():
    entries = [_turn("k"), _turn("k", is_error=True), _turn("k"), _turn("k")]
    h = A.skill_health("k", entries=entries)
    assert h["runs"] == 4 and h["error_rate"] == 0.25
    assert A.skill_health("missing", entries=entries) == {"runs": 0, "error_rate": 0.0}


def _turnp(skill, prompt, **kw):
    return {**_turn(skill, **kw), "prompt": prompt}


def test_skill_candidates_clusters_by_shape():
    # Same shape differing only by client/date → one parameterisable candidate.
    entries = [
        _turnp("k", "reset video processing for AcmeCo from 2026-06-01"),
        _turnp("k", "reset video processing for Initech from 2026-06-08"),
        _turnp("k", "reset video processing for Hearts from 2026-06-15"),
        _turnp("k", "something entirely different"),
    ]
    cands = A.skill_candidates(min_count=3, entries=entries)
    assert len(cands) == 1
    assert cands[0]["count"] == 3 and cands[0]["skill"] == "k"
    assert "reset video processing" in cands[0]["pattern"]


def test_skill_candidates_respects_min_count():
    entries = [_turnp("k", "do the thing 1"), _turnp("k", "do the thing 2")]
    assert A.skill_candidates(min_count=3, entries=entries) == []


def test_weekly_review_flags_struggling_skill():
    now = 1_000_000.0
    entries = [_turn("k", ts=now - 100, is_error=True) for _ in range(3)] + [_turn("k", ts=now - 100)]
    findings = A.weekly_review(now, entries=entries)
    assert any(f["kind"] == "struggling" and f["skill"] == "k" for f in findings)


def test_weekly_review_flags_expensive_failure():
    now = 1_000_000.0
    entries = [_turn("k", ts=now - 100, cost=2.5, is_error=True)]
    findings = A.weekly_review(now, entries=entries)
    assert any(f["kind"] == "expensive_failure" for f in findings)


def test_weekly_review_ignores_old_and_clean_runs():
    now = 1_000_000.0
    entries = [_turn("k", ts=now - 30 * A.DAY, is_error=True)] + [_turn("k", ts=now - 100) for _ in range(5)]
    assert A.weekly_review(now, entries=entries) == []


# --- cross_domain_summary -----------------------------------------------------------------------

NOW = 1_800_000.0  # fixed reference point for cross-domain tests


def test_cross_domain_errored_run_surfaces():
    """An errored last run on a project domain must appear at priority 2."""
    entries = [_turn("repo-assistant", is_error=True, ts=NOW - 3600,
                     cost=0.5)]
    items = A.cross_domain_summary(now=NOW, entries=entries)
    assert len(items) == 1
    item = items[0]
    assert item["domain"] == "repos"
    assert item["priority"] == 2
    assert "error" in item["key"]
    assert "Worth retrying" in item["text"]


def test_cross_domain_stale_surfaces():
    """A domain that hasn't been used for > staleness_days must surface at priority 3."""
    entries = [_turn("jira-triage", is_error=False, ts=NOW - 10 * DAY)]
    items = A.cross_domain_summary(now=NOW, staleness_days=5.0, entries=entries)
    assert len(items) == 1
    item = items[0]
    assert item["domain"] == "jira"
    assert item["priority"] == 3
    assert "stale" in item["key"]
    assert "no activity" in item["text"].lower()


def test_cross_domain_recent_clean_is_silent():
    """A domain with a recent successful run must NOT appear — no noise when all is well."""
    entries = [_turn("jira-triage", is_error=False, ts=NOW - 3600)]
    items = A.cross_domain_summary(now=NOW, staleness_days=5.0, entries=entries)
    assert items == []


def test_cross_domain_never_used_is_silent():
    """A domain with no history must not spam the brief."""
    items = A.cross_domain_summary(now=NOW, entries=[])
    assert items == []


def test_cross_domain_wired_into_scan_producer():
    """cross_domain_summary must feed the attention queue via run_scan_once — the single
    intelligence producer the brief reads from (it must NOT run in the brief-open path)."""
    import inspect
    from runner import server
    src = inspect.getsource(server)
    scan_idx = src.find("async def run_scan_once()")
    brief_idx = src.find("async def brief()")
    assert scan_idx != -1 and brief_idx != -1
    scan_body = src[scan_idx:src.find("\nUPLOAD_BASE", scan_idx)]
    assert "cross_domain_summary" in scan_body, "cross_domain_summary must run in the scan"
    brief_body = src[brief_idx:src.find("@app.", brief_idx + 1)]
    assert "cross_domain_summary" not in brief_body, "brief must stay a fast reader"
    assert "attention.peek" in brief_body


def test_skill_candidates_skip_machine_prompts():
    # Continuation markers and system mandates recur by construction — never skill material.
    entries = [{"type": "turn", "skill": "add-data-source", "prompt": p, "ts": i}
               for i, p in enumerate(["[auto-continued under add-data-source]"] * 4
                                     + ["APPROVED FOLLOW-THROUGH — the operator approved x"] * 3)]
    from runner.analytics import skill_candidates
    assert skill_candidates(entries=entries) == []
