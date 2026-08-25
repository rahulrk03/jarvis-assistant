"""Calendar pre-flight: matching, windowing, and the one-task-per-event ledger."""
from runner import preflight, tasks

EVENTS = [
    {"summary": "product demo with the board", "in_days": 1.1},
    {"summary": "Globex sync", "in_days": 4.0},            # outside the window
    {"summary": "dentist", "in_days": 0.5},              # no known entity
]
KNOWN = ["product", "globex", "acmeco"]


def test_plan_matches_window_and_entity():
    hits = preflight.plan(EVENTS, KNOWN, now=1000.0)
    assert len(hits) == 1
    assert hits[0]["entity"] == "product" and hits[0]["in_days"] == 1.1


def test_plan_matches_whole_words_only():
    hits = preflight.plan([{"summary": "codecraft meetup", "in_days": 1.0}], ["raft"], now=0.0)
    assert hits == []                                     # 'raft' inside 'codecraft' ≠ a match


def test_ensure_tasks_queues_once_per_event(tmp_path):
    created = preflight.ensure_tasks(tmp_path, EVENTS, KNOWN, now=1000.0)
    assert len(created) == 1
    t = created[0]
    assert t["source"] == "preflight" and "product" in t["prompt"]
    assert t["run_at"] is not None
    # Every later scan sees the same event → no duplicate task.
    assert preflight.ensure_tasks(tmp_path, EVENTS, KNOWN, now=2000.0) == []
    assert len([x for x in tasks.list_tasks(tmp_path) if x["source"] == "preflight"]) == 1


def test_same_day_event_runs_immediately(tmp_path):
    ev = [{"summary": "AcmeCo review", "in_days": 0.2}]     # before tonight's 02:00 window
    (t,) = preflight.ensure_tasks(tmp_path, ev, KNOWN, now=1000.0)
    assert t["run_at"] == 1000.0                          # as soon as the scheduler looks
