"""Briefing tier labels: every item carries a human-readable tier for grouped display."""
import pytest

from runner.brief import TIERS, build_brief


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    return tmp_path


def test_every_item_gets_a_tier_label(ws):
    extra = [{"priority": 1, "key": "x", "text": "critical thing"},
             {"priority": 3, "key": "y", "text": "fyi-ish thing"}]
    out = build_brief(now=1_700_000_000.0, hour=9, last_run={"skill": "assistant", "cost": 0.2},
                      extra_items=extra)
    assert out["items"], "expected at least one briefing item"
    assert all("tier" in i for i in out["items"])
    crit = next(i for i in out["items"] if i.get("key") == "x")
    assert crit["tier"] == TIERS[1] == "Critical"
    last = next(i for i in out["items"] if i["priority"] == 3)
    assert last["tier"] == "Intelligence"
