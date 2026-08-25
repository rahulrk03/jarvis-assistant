"""Usage-limit awareness: phrase detection, reset parsing, and the defer-not-fail path."""
import asyncio
import time

from runner import limits, scheduler, tasks

LIMIT_TEXT = "You've hit your session limit · resets 3:20am (Asia/Calcutta)"


def _epoch(hour, minute, base=None):
    lt = time.localtime(base or time.time())
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, minute, 0, 0, 0, -1))


def test_detects_limit_phrasings():
    assert limits.is_limit_hit(LIMIT_TEXT)
    assert limits.is_limit_hit("you have hit the usage limit for this window")
    assert not limits.is_limit_hit("rate limit on the upstream API — backing off")
    assert not limits.is_limit_hit("all done, sir")


def test_parse_reset_am_pm_and_rollover():
    noon = _epoch(12, 0)
    assert limits.parse_reset_epoch("resets 3:20pm", noon) == _epoch(15, 20, noon)
    # A stated time already behind the clock → tomorrow's occurrence.
    assert limits.parse_reset_epoch("resets 3:20am", noon) == _epoch(3, 20, noon) + 86400
    assert limits.parse_reset_epoch("resets at 15:20", noon) == _epoch(15, 20, noon)
    assert limits.parse_reset_epoch("resets 12am", noon) == _epoch(0, 0, noon) + 86400
    assert limits.parse_reset_epoch("no time here", noon) is None


def test_defer_until_buffers_or_falls_back():
    noon = _epoch(12, 0)
    assert limits.defer_until("resets 3:20pm", noon) == _epoch(15, 20, noon) + limits.BUFFER_SECS
    assert limits.defer_until("hit your limit, no reset stated", noon) == noon + limits.FALLBACK_DEFER_SECS


def test_limited_task_defers_instead_of_erroring(tmp_path, monkeypatch):
    async def fake_run(prompt, **kw):
        return {"ok": False, "text": LIMIT_TEXT, "cost": 0.0, "subtype": "error"}
    monkeypatch.setattr(scheduler, "run_headless", fake_run)
    t = tasks.enqueue(tmp_path, "do the thing overnight", now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "queued"                      # NOT error
    assert done["run_at"] > time.time()                    # parked until after the reset
    assert "deferred" in done["summary"]


def test_limited_night_shift_pauses_whole_shift(tmp_path, monkeypatch):
    repos = []
    for name in ("alpha", "beta"):
        d = tmp_path / "repos" / name
        d.mkdir(parents=True)
        repos.append({"name": name, "path": str(d)})
    monkeypatch.setattr(scheduler.estate, "load_registry", lambda: repos)
    calls = []

    async def fake_run(prompt, **kw):
        calls.append(kw["cwd"].name)
        return {"ok": False, "text": LIMIT_TEXT, "cost": 0.0, "subtype": "error"}
    monkeypatch.setattr(scheduler, "run_headless", fake_run)
    t = tasks.enqueue(tmp_path, "night", schedule="daily@02:30", now=1.0)
    tasks.update_task(tmp_path, t["id"], kind="night_shift")
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "queued" and "mid-shift" in done["summary"]
    assert calls == ["alpha"]                              # beta was NOT burned on the dead window


def test_benign_prose_is_not_a_limit_hit():
    # Mid-answer prose about limits (a code review quoting limits.py, a log summary) must
    # never defer a task that actually completed work.
    prose = "The scan stopped once we hit the limit of 400 tasks.\n" + "More findings.\n" * 40
    assert not limits.is_limit_hit(prose)
    # The real message sits in the TAIL; the same phrase buried mid-text doesn't count.
    buried = LIMIT_TEXT + ("\nlots of later output\n" * 40)
    assert not limits.is_limit_hit(buried)
    assert limits.is_limit_hit("some output\n" + LIMIT_TEXT)


def test_paid_run_is_never_a_limit_hit():
    assert not limits.is_limit_hit(LIMIT_TEXT, cost=0.42)  # it spent money → it ran
    assert limits.is_limit_hit(LIMIT_TEXT, cost=0.0)


def test_defer_cap_errors_out(tmp_path, monkeypatch):
    async def fake_run(prompt, **kw):
        return {"ok": False, "text": LIMIT_TEXT, "cost": 0.0, "subtype": "error"}
    monkeypatch.setattr(scheduler, "run_headless", fake_run)
    t = tasks.enqueue(tmp_path, "task", now=1.0)
    for _ in range(limits.MAX_DEFERS + 1):
        tasks.update_task(tmp_path, t["id"], status="queued", run_at=1.0)
        tasks.claim(tmp_path, t["id"])
        done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "error"                       # bounded — no infinite paid loop
    assert "still rate-limited" in done["summary"]
