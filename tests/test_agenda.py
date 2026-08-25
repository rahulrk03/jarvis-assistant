"""Morning Sync agenda + Delegation Ledger missions — pure functions over the ledger."""
from runner import agenda, tasks


def test_today_filters_noise_and_orders(tmp_path):
    t1 = tasks.enqueue(tmp_path, "night", schedule="daily@02:30", run_at=2000.0, now=1.0)
    tasks.update_task(tmp_path, t1["id"], kind="night_shift")
    t2 = tasks.enqueue(tmp_path, "scan", run_at=1500.0, now=1.0)
    tasks.update_task(tmp_path, t2["id"], kind="scan")            # background noise
    tasks.enqueue(tmp_path, "user thing to do", run_at=1200.0, now=1.0)
    far = tasks.enqueue(tmp_path, "next week", run_at=1.0 + 48 * 3600, now=1.0)
    items = agenda.today(tmp_path, now=1000.0)
    texts = [i["text"] for i in items]
    assert len(items) == 2                                        # scan + far-future excluded
    assert "user thing to do" in texts[0]                         # soonest first
    assert "night shift" in texts[1]
    assert far["id"] not in [i["task_id"] for i in items]


def test_spoken_agenda_composes_one_sentence(tmp_path):
    items = [{"task_id": "a", "text": "Run the night shift — assess repos (02:30)", "run_at": 1},
             {"task_id": "b", "text": "Draft the plan for NRT-214 (shortly)", "run_at": 2}]
    line = agenda.spoken_agenda(items)
    assert line.startswith("Today I intend to: run the night shift")
    assert "draft the plan for NRT-214" in line
    assert agenda.spoken_agenda([]) == ""


def test_missions_group_by_lineage(tmp_path):
    root = tasks.enqueue(tmp_path, "night root", now=1.0)
    tasks.update_task(tmp_path, root["id"], kind="night_shift", status="done", cost=0.3,
                      finished=10.0)
    fix = tasks.enqueue(tmp_path, "fix the badge", skill="repo-engineer",
                        source=f"night:{root['id']}", now=2.0)
    tasks.update_task(tmp_path, fix["id"], status="done", cost=1.1, finished=20.0,
                      summary="PR opened: https://github.com/a/x/pull/9 — fixed")
    follow = tasks.enqueue(tmp_path, "review that PR", source=f"job:{fix['id']}", now=3.0)
    tasks.update_task(tmp_path, follow["id"], status="queued")
    lone = tasks.enqueue(tmp_path, "unrelated chat job", source="chat", now=4.0)
    tasks.update_task(tmp_path, lone["id"], status="done", finished=5.0)

    ms = agenda.missions(tmp_path)
    assert len(ms) == 2
    night = next(m for m in ms if m["root"]["id"] == root["id"])
    assert len(night["tasks"]) == 3                               # root + fix + follow-up
    assert night["cost"] == 1.4
    assert night["prs"] == ["https://github.com/a/x/pull/9"]
    assert night["open"] is True                                  # the follow-up still queued
    solo = next(m for m in ms if m["root"]["id"] == lone["id"])
    assert len(solo["tasks"]) == 1 and solo["open"] is False


def test_missions_hide_dead_and_carry_titles(tmp_path):
    # Cancelled/denied-only missions are dead weight — the ledger shows delegated work,
    # not the abort log. And ticket drafts get a human title, not the machine prompt.
    dead = tasks.enqueue(tmp_path, "aborted thing", now=1.0)
    tasks.update_task(tmp_path, dead["id"], status="cancelled")
    draft = tasks.enqueue(tmp_path, "TICKET DRAFT for NRT-214 — long machine mandate…",
                          source="ticket:NRT-214", now=2.0)
    tasks.update_task(tmp_path, draft["id"], status="done", finished=3.0)

    ms = agenda.missions(tmp_path)
    assert [m["root"]["id"] for m in ms] == [draft["id"]]         # dead mission filtered
    assert ms[0]["root"]["title"] == "Ticket NRT-214 — draft plan"
    # A cancelled member inside a LIVE mission must not hide the mission.
    fix = tasks.enqueue(tmp_path, "fix", source=f"job:{draft['id']}", now=4.0)
    tasks.update_task(tmp_path, fix["id"], status="cancelled")
    ms = agenda.missions(tmp_path)
    assert len(ms) == 1 and len(ms[0]["tasks"]) == 2
