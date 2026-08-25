"""The attention queue: dedupe, priority ordering, report-once ack, sticky approvals, expiry."""
from __future__ import annotations

from runner import attention


def _item(key, text="something worth noting here", priority=3, **kw):
    return {"key": key, "text": text, "priority": priority, **kw}


def test_push_dedupes_by_key(tmp_path):
    assert attention.push(tmp_path, [_item("a"), _item("b")], now=1.0) == 2
    assert attention.push(tmp_path, [_item("a", text="updated text for the same key")],
                          now=2.0) == 0
    items = attention.peek(tmp_path, now=2.0)
    assert len(items) == 2
    assert next(i for i in items if i["key"] == "a")["text"].startswith("updated")


def test_peek_orders_by_priority_then_recency(tmp_path):
    attention.push(tmp_path, [_item("low", priority=4)], now=1.0)
    attention.push(tmp_path, [_item("old-high", priority=1)], now=2.0)
    attention.push(tmp_path, [_item("new-high", priority=1)], now=3.0)
    keys = [i["key"] for i in attention.peek(tmp_path, now=3.0)]
    assert keys == ["new-high", "old-high", "low"]


def test_ack_drops_displayed_but_keeps_sticky(tmp_path):
    attention.push(tmp_path, [_item("once"), _item("appr", approve_task="t1")], now=1.0)
    attention.ack(tmp_path, ["once", "appr"], now=1.0)
    keys = [i["key"] for i in attention.peek(tmp_path, now=1.0)]
    assert keys == ["appr"]                           # approval re-surfaces until decided


def test_remove_drops_sticky(tmp_path):
    attention.push(tmp_path, [_item("appr", approve_task="t1")], now=1.0)
    assert attention.remove(tmp_path, "appr") is True
    assert attention.peek(tmp_path, now=1.0) == []
    assert attention.remove(tmp_path, "appr") is False


def test_items_expire(tmp_path):
    attention.push(tmp_path, [_item("stale")], now=0.0, ttl_days=1.0)
    assert attention.size(tmp_path, now=0.5 * 86400) == 1
    assert attention.peek(tmp_path, now=2 * 86400) == []


def test_suppress_filters(tmp_path):
    attention.push(tmp_path, [_item("shown"), _item("muted")], now=1.0)
    items = attention.peek(tmp_path, suppress=lambda k: k == "muted", now=1.0)
    assert [i["key"] for i in items] == ["shown"]


def test_textless_items_ignored(tmp_path):
    assert attention.push(tmp_path, [{"key": "empty", "text": ""}], now=1.0) == 0


def test_queue_caps_dropping_oldest_nonsticky(tmp_path):
    attention.push(tmp_path, [_item("keep-appr", approve_task="x")], now=0.0)
    for i in range(attention.MAX_QUEUE + 10):
        attention.push(tmp_path, [_item(f"k{i}")], now=float(i + 1))
    assert attention.size(tmp_path, now=float(attention.MAX_QUEUE + 11)) <= attention.MAX_QUEUE
    keys = {i["key"] for i in attention.peek(tmp_path, limit=200,
                                             now=float(attention.MAX_QUEUE + 11))}
    assert "keep-appr" in keys                        # sticky survives the cap
    assert "k0" not in keys                           # oldest non-sticky dropped


def test_sweep_pushes_to_attention(tmp_path, monkeypatch):
    """The estate sweep task feeds the queue, not a bespoke store the brief must know about."""
    import asyncio
    from runner import activity, estate, scheduler, tasks
    monkeypatch.setattr(estate, "sweep", lambda *a, **k: {
        "ts": 1.0, "projects": [{"name": "p", "reachable": True, "dirty_files": 3,
                                 "last_commit_age_days": 9.0, "path": "/p"}]})
    monkeypatch.setattr(estate, "load_registry", lambda: [])
    monkeypatch.setattr(activity, "scan", lambda *a, **k: {
        "ts": 1.0, "shell": [], "commits": [],
        "items": [{"priority": 3, "key": "act:sh:x", "text": "repeated command shape found"}]})
    t = tasks.enqueue(tmp_path, "sweep", now=1.0)
    tasks.update_task(tmp_path, t["id"], kind="estate_sweep")
    tasks.claim(tmp_path, t["id"])
    asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    keys = {i["key"] for i in attention.peek(tmp_path, limit=20)}
    assert "estate:wip:p" in keys and "act:sh:x" in keys


def test_sticky_items_never_expire(tmp_path):
    attention.push(tmp_path, [
        {"priority": 2, "key": "appr", "text": "approve me", "approve_task": "t1"},
        {"priority": 2, "key": "plain", "text": "fyi"},
    ], now=0.0)
    # Way past the TTL: the plain item is gone, the pending approval still re-surfaces.
    keys = {i["key"] for i in attention.peek(tmp_path, limit=10, now=30 * 86400.0)}
    assert keys == {"appr"}


def test_volume_feedback_governs_ranking(tmp_path):
    attention.push(tmp_path, [
        {"priority": 2, "key": "pat:x", "text": "a pattern"},
        {"priority": 2, "key": "pr:y", "text": "a pr nudge"},
    ], now=1.0)
    vol = {"pat": "quieter", "pr": "louder"}.get
    items = attention.peek(tmp_path, limit=10, now=2.0, volume_of=lambda t: vol(t) or "normal")
    assert [i["key"] for i in items] == ["pr:y", "pat:x"]  # acted-on type outranks dismissed-heavy


def test_anon_keys_are_stable_content_digests(tmp_path):
    # Same text → same key (dedup across restarts); the old hash()-based key was process-salted.
    attention.push(tmp_path, [{"priority": 3, "text": "same finding"}], now=1.0)
    attention.push(tmp_path, [{"priority": 3, "text": "same finding"}], now=2.0)
    items = attention.peek(tmp_path, limit=10, now=3.0)
    assert len(items) == 1 and items[0]["key"].startswith("anon:")
