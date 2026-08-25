"""Morning briefing assembly: greeting tiers, prioritized items, last_seen round-trip."""
import json

from runner import brief


def test_time_context_tiers():
    assert "late at night" in brief.time_context(23, 2)
    assert "late at night" in brief.time_context(3, 2)
    assert "Monday morning" in brief.time_context(9, 0)
    assert "Friday afternoon" in brief.time_context(16, 4)
    assert brief.time_context(14, 2) == ""  # ordinary Wednesday afternoon → no directive


def test_part_of_day():
    assert brief.greeting(9, None).startswith("Good morning")
    assert brief.greeting(14, None).startswith("Good afternoon")
    assert brief.greeting(20, None).startswith("Good evening")


def test_absence_tiers():
    assert "Welcome back" in brief.greeting(9, 3600)            # < 1 day
    assert "couple of days" in brief.greeting(9, 3 * brief.DAY)  # 2-3 days
    assert "Long time no see" in brief.greeting(9, 5 * brief.DAY)  # 4-6 days
    assert "while" in brief.greeting(9, 30 * brief.DAY)          # 2+ weeks


def test_relationship_progression_formal_then_casual():
    assert "Good morning" in brief.greeting(9, None, 0)          # early sessions: formal
    casual = brief.greeting(9, None, brief.FAMILIAR_AFTER + 5)   # many sessions: familiar
    assert "Good morning" not in casual
    assert "Back again" in casual or "Been a while" in casual


def test_session_count_increments_and_persists(tmp_path):
    import json
    b1 = brief.build_brief(now=1.0, hour=9, workspace=tmp_path)
    assert b1["session_count"] == 1
    # A refresh seconds later is the SAME session — quick reloads/polls must not inflate
    # the familiarity count.
    b2 = brief.build_brief(now=2.0, hour=9, workspace=tmp_path)
    assert b2["session_count"] == 1
    # A return after a real gap (>30 min) is a new session.
    b3 = brief.build_brief(now=2.0 + 31 * 60, hour=9, workspace=tmp_path)
    assert b3["session_count"] == 2
    assert json.loads((tmp_path / "last_seen.json").read_text())["count"] == 2


def test_build_brief_writes_last_seen_and_diffs(tmp_path):
    # First visit: no prior last_seen → no absence info, file gets written.
    b1 = brief.build_brief(now=1000.0, hour=9, workspace=tmp_path)
    assert b1["away_secs"] is None
    saved = json.loads((tmp_path / "last_seen.json").read_text())
    assert saved["ts"] == 1000.0
    # Second visit later: away_secs is the diff.
    b2 = brief.build_brief(now=1000.0 + 2 * brief.DAY, hour=9, workspace=tmp_path)
    assert abs(b2["away_secs"] - 2 * brief.DAY) < 1


def test_items_include_stale_pr_and_last_run_sorted_by_priority(tmp_path):
    b = brief.build_brief(
        now=1_000_000.0, hour=10, workspace=tmp_path,
        last_run={"skill": "data-debugging", "cost": 0.84},
        prs=[{"title": "add-social-source", "age_days": 6, "url": "http://x"},
             {"title": "fresh", "age_days": 1}],  # fresh PR excluded (<3 days)
    )
    texts = [i["text"] for i in b["items"]]
    assert any("add-social-source" in t for t in texts)
    assert not any("fresh" in t for t in texts)
    assert any("$0.84" in t for t in texts)
    # priorities are non-decreasing (sorted)
    pr = [i["priority"] for i in b["items"]]
    assert pr == sorted(pr)


def test_last_task_surfaces_first_with_action(tmp_path):
    (tmp_path / "last_task.json").write_text(json.dumps({"summary": "the AcmeCo IR issue"}))
    b = brief.build_brief(now=5.0, hour=10, workspace=tmp_path)
    assert b["items"]
    assert "AcmeCo IR issue" in b["items"][0]["text"]
    assert b["items"][0]["priority"] == 1
    assert "Continue where we left off" in b["items"][0]["action"]  # "Shall I?" actionable


def test_last_task_expires_after_a_day(tmp_path):
    # "Pick up where you left off" is a same-day offer — a days-old record must not
    # squat the Critical slot forever (its prose says "tonight" about a past night).
    (tmp_path / "last_task.json").write_text(json.dumps(
        {"summary": "five jobs queued tonight", "ts": 100.0, "next_step": "review the PRs"}))
    stale = brief.build_brief(now=100.0 + brief.LAST_TASK_TTL + 1, hour=10, workspace=tmp_path)
    assert not any("five jobs" in i["text"] for i in stale["items"])
    fresh = brief.build_brief(now=100.0 + 3600, hour=10, workspace=tmp_path)
    (item,) = [i for i in fresh["items"] if "five jobs" in i["text"]]
    assert item["key"] == "last:100"                       # dismissable via the brief's ×


def test_patterns_surface_as_rhythm_item(tmp_path):
    b = brief.build_brief(now=5.0, hour=10, workspace=tmp_path,
                          patterns=[{"skill": "data-debugging", "weekday": 0, "weekday_name": "Monday", "count": 4}])
    assert any("Mondays" in i["text"] and "data-debugging" in i["text"] for i in b["items"])


def test_skill_candidate_surfaces_with_action(tmp_path):
    cands = [{"skill": "k", "pattern": "reset video for <name>", "count": 4,
              "example": "reset video for AcmeCo from 2026-06-01"}]
    b = brief.build_brief(now=5.0, hour=10, workspace=tmp_path, candidates=cands)
    item = next(i for i in b["items"] if "draft a reusable skill" in i["text"].lower())
    assert "4×" in item["text"]
    assert item["action"].startswith("Draft a reusable")
    assert item["key"].startswith("synth:k:")


def test_ambient_framing_after_long_absence(tmp_path):
    import json
    pats = [{"skill": "k", "weekday": 0, "weekday_name": "Monday", "count": 4}]
    # Seed a prior visit far in the past so `away` exceeds the ambient threshold.
    (tmp_path / "last_seen.json").write_text(json.dumps({"ts": 0.0, "count": 1}))
    b = brief.build_brief(now=brief.AMBIENT_AFTER + 100, hour=10, workspace=tmp_path, patterns=pats)
    assert any("While you were away" in i["text"] for i in b["items"])


def test_no_ambient_framing_when_present(tmp_path):
    import json
    pats = [{"skill": "k", "weekday": 0, "weekday_name": "Monday", "count": 4}]
    (tmp_path / "last_seen.json").write_text(json.dumps({"ts": 1000.0, "count": 1}))
    b = brief.build_brief(now=1000.0 + 60, hour=10, workspace=tmp_path, patterns=pats)  # 1 min away
    assert any("tend to run" in i["text"] for i in b["items"])
    assert not any("While you were away" in i["text"] for i in b["items"])


def test_suppress_predicate_filters_items(tmp_path):
    pats = [{"skill": "k", "weekday": 0, "weekday_name": "Monday", "count": 4}]
    full = brief.build_brief(now=5.0, hour=10, workspace=tmp_path, patterns=pats)
    assert any("Mondays" in i["text"] for i in full["items"])
    # Suppress the pattern key → item drops out.
    filtered = brief.build_brief(now=5.0, hour=10, workspace=tmp_path, patterns=pats,
                                 suppress=lambda key: key == "pat:k:0")
    assert not any("Mondays" in i["text"] for i in filtered["items"])


def test_persona_parses_name_and_focus(tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "MEMORY_DIR", tmp_path)
    (tmp_path / "about-you.md").write_text(
        "- **Name:** Tony Stark\n- **Current focus:** the platform migration\n")
    p = brief.persona()
    assert p["name"] == "Tony"
    assert "platform migration" in p["focus"]


def test_persona_skips_placeholders(tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "MEMORY_DIR", tmp_path)
    (tmp_path / "about-you.md").write_text(
        "- **Name:** _(fill in)_\n- **Current focus:** _(fill in — e.g. x)_\n")
    assert brief.persona() == {}


def test_greeting_personalized_when_name_known(tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "MEMORY_DIR", tmp_path)
    (tmp_path / "about-you.md").write_text("- **Name:** Tony\n- **Current focus:** the migration\n")
    b = brief.build_brief(now=5.0, hour=9, workspace=tmp_path)
    assert "Tony" in b["greeting"]
    assert "still working on the migration" in b["greeting"]
