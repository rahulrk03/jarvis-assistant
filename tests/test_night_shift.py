"""The overnight engineer: rotation, fix-block parsing, and the full night-shift task —
hermetic (run_headless is faked; no SDK, no network)."""
import asyncio
import json

import pytest

from runner import night_shift, scheduler, tasks


@pytest.fixture
def repos(tmp_path):
    out = []
    for name in ("alpha", "beta", "gamma"):
        d = tmp_path / "repos" / name
        d.mkdir(parents=True)
        out.append({"name": name, "path": str(d)})
    return out


FIX_TEXT = (
    "Assessment done.\n\n```fix-task\n"
    + json.dumps({"title": "Fix the stale README badge",
                  "prompt": "In README.md the CI badge points at the old repo slug. "
                            "Update it to the current slug, verify the link resolves, and "
                            "open a PR titled 'Fix stale CI badge'."})
    + "\n```\n"
)


def test_parse_fix_variants():
    fix = night_shift.parse_fix(FIX_TEXT)
    assert fix and fix["title"].startswith("Fix the stale")
    assert night_shift.parse_fix("NOTHING TONIGHT") is None
    assert night_shift.parse_fix("```fix-task\nnot json\n```") is None
    # A one-line "prompt" is not a real engineering mandate.
    assert night_shift.parse_fix('```fix-task\n{"title": "x", "prompt": "do it"}\n```') is None


def test_pick_repos_rotates_least_recent_first(tmp_path, repos):
    ws = tmp_path / "ws"
    ws.mkdir()
    first = night_shift.pick_repos(repos, ws, count=2)
    assert [p["name"] for p in first] == ["alpha", "beta"]
    for p in first:
        night_shift.mark_assessed(ws, p["path"], now=100.0)
    nxt = night_shift.pick_repos(repos, ws, count=2)
    assert nxt[0]["name"] == "gamma"  # the un-assessed repo now leads the rotation


def test_pick_repos_skips_opted_out_and_missing(tmp_path, repos):
    ws = tmp_path / "ws"
    ws.mkdir()
    repos[0]["night"] = False                       # opted out in projects.json
    repos[1]["path"] = str(tmp_path / "gone")       # moved/removed repo
    picked = night_shift.pick_repos(repos, ws, count=5)
    assert [p["name"] for p in picked] == ["gamma"]


def test_night_shift_task_queues_engineer_fixes(tmp_path, repos, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(scheduler.estate, "load_registry", lambda: repos[:2])
    seen = []

    async def fake_headless(prompt, **kw):
        seen.append(kw["cwd"].name)
        # alpha finds a fix; beta has a quiet night.
        text = FIX_TEXT if kw["cwd"].name == "alpha" else "All tidy.\nNOTHING TONIGHT"
        return {"ok": True, "text": text, "cost": 0.12, "subtype": None}

    monkeypatch.setattr(scheduler, "run_headless", fake_headless)
    t = tasks.enqueue(ws, "night", schedule="daily@02:30", now=1.0)
    tasks.update_task(ws, t["id"], kind="night_shift")
    tasks.claim(ws, t["id"])
    done = asyncio.run(scheduler.execute_task(ws, tasks.get_task(ws, t["id"])))
    assert done["status"] == "queued"               # recurring
    assert "assessed 2 repo(s), queued 1 fix" in done["last_summary"]
    assert seen == ["alpha", "beta"]                # read-only pass visited both
    fixes = [x for x in tasks.list_tasks(ws) if x.get("skill") == "repo-engineer"]
    assert len(fixes) == 1
    assert fixes[0]["repo_path"] == repos[0]["path"]
    assert fixes[0]["source"].startswith("night:")
    assert "README" in fixes[0]["prompt"]
    report = (ws / "jobs" / f"{t['id']}.md").read_text(encoding="utf-8")
    assert "queued fix" in report and "nothing worth a PR tonight" in report
    # Both repos are marked assessed → tomorrow's rotation moves on.
    state = json.loads((ws / "night_shift.json").read_text())
    assert set(state["assessed"]) == {repos[0]["path"], repos[1]["path"]}


def test_night_shift_respects_fix_cap(tmp_path, repos, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("JARVIS_NIGHT_FIXES", "1")
    monkeypatch.setattr(scheduler.estate, "load_registry", lambda: repos)
    monkeypatch.setenv("JARVIS_NIGHT_REPOS", "3")

    async def fake_headless(prompt, **kw):
        return {"ok": True, "text": FIX_TEXT, "cost": 0.1, "subtype": None}

    monkeypatch.setattr(scheduler, "run_headless", fake_headless)
    t = tasks.enqueue(ws, "night", schedule="daily@02:30", now=1.0)
    tasks.update_task(ws, t["id"], kind="night_shift")
    tasks.claim(ws, t["id"])
    asyncio.run(scheduler.execute_task(ws, tasks.get_task(ws, t["id"])))
    fixes = [x for x in tasks.list_tasks(ws) if x.get("skill") == "repo-engineer"]
    assert len(fixes) == 1                          # cap held even with 3 candidates


def test_seed_waits_for_the_night_window(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ESTATE_SWEEP", "off")
    monkeypatch.setenv("JARVIS_SCAN_INTERVAL_H", "0")
    scheduler.ensure_system_tasks(tmp_path, now=1.0)
    (t,) = [x for x in tasks.list_tasks(tmp_path) if x.get("kind") == "night_shift"]
    assert t["run_at"] > 1.0                        # NOT an immediate first firing
    assert t["schedule"] == night_shift.schedule()


def test_night_shift_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ESTATE_SWEEP", "off")
    monkeypatch.setenv("JARVIS_SCAN_INTERVAL_H", "0")
    monkeypatch.setenv("JARVIS_NIGHT_SHIFT", "off")
    scheduler.ensure_system_tasks(tmp_path, now=1.0)
    assert not [x for x in tasks.list_tasks(tmp_path) if x.get("kind") == "night_shift"]


class _GhResult:
    def __init__(self, state):
        self.returncode = 0
        self.stdout = state


def test_outcome_loop_pauses_closed_heavy_repo(tmp_path, repos):
    ws = tmp_path / "ws"
    ws.mkdir()
    # Two PRs on alpha, one on beta.
    night_shift.record_pr(ws, repos[0]["path"], "https://github.com/a/x/pull/1", now=1.0)
    night_shift.record_pr(ws, repos[0]["path"], "https://github.com/a/x/pull/2", now=2.0)
    night_shift.record_pr(ws, repos[1]["path"], "https://github.com/a/y/pull/3", now=3.0)
    fates = {"pull/1": "CLOSED", "pull/2": "CLOSED", "pull/3": "MERGED"}

    def fake_gh(argv, **kw):
        return _GhResult(next(v for k, v in fates.items() if k in argv[3]))

    changed = night_shift.reconcile_prs(ws, runner=fake_gh, now=5.0)
    assert len(changed["closed"]) == 2 and len(changed["merged"]) == 1
    assert night_shift.paused_repos(ws) == {repos[0]["path"]}   # closures ≥ merges + 2
    # alpha is skipped by the rotation; beta (merged) and gamma remain.
    picked = night_shift.pick_repos(repos, ws, count=5)
    assert [p["name"] for p in picked] == ["beta", "gamma"]
    # Reconcile is idempotent — terminal PRs aren't re-queried.
    calls = []

    def counting_gh(argv, **kw):
        calls.append(argv)
        return _GhResult("MERGED")

    assert night_shift.reconcile_prs(ws, runner=counting_gh, now=6.0) == {"merged": [], "closed": []}
    assert calls == []


def test_gh_failure_leaves_prs_open(tmp_path, repos):
    ws = tmp_path / "ws"
    ws.mkdir()
    night_shift.record_pr(ws, repos[0]["path"], "https://github.com/a/x/pull/9", now=1.0)

    def broken_gh(argv, **kw):
        raise OSError("no gh")

    assert night_shift.reconcile_prs(ws, runner=broken_gh, now=5.0) == {"merged": [], "closed": []}
    assert night_shift.paused_repos(ws) == set()             # unknown fate ≠ a bad outcome


def test_reconcile_newest_first_and_stale_retirement(tmp_path, repos):
    ws = tmp_path / "ws"
    ws.mkdir()
    base = 1_000_000.0
    # 12 open PRs — more than RECONCILE_CAP — oldest first.
    for i in range(12):
        night_shift.record_pr(ws, repos[0]["path"], f"https://github.com/a/x/pull/{i}",
                              now=base + i)
    queried = []

    def fake_gh(argv, **kw):
        queried.append(argv[3])
        return _GhResult("OPEN")

    night_shift.reconcile_prs(ws, runner=fake_gh, now=base + 100)
    # Newest first: the two OLDEST are the ones left out — no permanent starvation window.
    assert len(queried) == night_shift.RECONCILE_CAP
    assert "pull/11" in queried[0] and all("pull/0" not in q and "pull/1" != q for q in queried)
    # A PR ignored past STALE_DAYS retires (neutral — no outcome counted, no more queries).
    later = base + (night_shift.STALE_DAYS + 1) * 86400.0
    queried.clear()
    night_shift.reconcile_prs(ws, runner=fake_gh, now=later)
    assert queried == []
    assert night_shift.paused_repos(ws) == set()
