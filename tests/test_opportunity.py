"""The opportunity engine — one pitch, never a repeat, volume-governed. Hermetic."""
import asyncio
import json

import pytest

from runner import opportunity

PITCH_TEXT = (
    "Thinking...\n```pitch\n" + json.dumps({
        "title": "Shared resilience layer for the ingestion lambdas",
        "problem": "Nine lambdas re-implement retry/backoff separately; drift causes "
                   "inconsistent failure handling.",
        "proposal": "Extract a common resilience module with retry, backoff and circuit "
                    "breaking; migrate the two noisiest lambdas first as the proving pair.",
        "effort": "M",
        "build_prompt": "In my-service create common/resilience.py implementing "
                        "retry/backoff/circuit-break; migrate sm_facebook_pull and "
                        "feed pull to it; verify with the existing test suite; PR "
                        "describes the pattern and the migration path.",
    }) + "\n```\n"
)


def test_parse_and_reject_thin_pitches():
    p = opportunity.parse_pitch(PITCH_TEXT)
    assert p and p["effort"] == "M" and "resilience" in p["title"]
    assert opportunity.parse_pitch("NO PITCH THIS WEEK") is None
    assert opportunity.parse_pitch('```pitch\n{"title": "x", "proposal": "y", '
                                   '"build_prompt": "z"}\n```') is None


def test_repeat_detection():
    history = [{"title": "Shared resilience layer for the ingestion lambdas"}]
    assert opportunity.is_repeat("Shared resilience layer for ingestion lambdas", history)
    assert not opportunity.is_repeat("Client-facing anomaly digest for the dashboard", history)


def test_weekly_pitch_emits_item_and_records_history(tmp_path, monkeypatch):
    async def fake_complete(system, user, **kw):
        assert "Registered repos" in user
        return PITCH_TEXT
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    res = asyncio.run(opportunity.weekly_pitch(tmp_path, [{"name": "pi", "path": "/x"}],
                                               now=1000.0))
    assert res["pitch"] and res["item"]["key"].startswith("pitch:")
    assert "one idea this week" in res["item"]["text"]
    assert res["item"]["action"].startswith("Queue this as an overnight")
    # Next week, the model proposes the same thing → honestly no pitch.
    res2 = asyncio.run(opportunity.weekly_pitch(tmp_path, [], now=2000.0))
    assert res2["pitch"] is None and "cleared the bar" in res2["summary"]


def test_volume_quieter_skips_the_week(tmp_path, monkeypatch):
    called = []

    async def fake_complete(system, user, **kw):
        called.append(1)
        return PITCH_TEXT
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    monkeypatch.setattr("runner.recommendations.volume", lambda t, data=None: "quieter")
    res = asyncio.run(opportunity.weekly_pitch(tmp_path, []))
    assert res["pitch"] is None and "quieter" in res["summary"]
    assert called == []                                    # no wasted model call


def test_no_pitch_week_is_honored(tmp_path, monkeypatch):
    async def fake_complete(system, user, **kw):
        return "NO PITCH THIS WEEK"
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    res = asyncio.run(opportunity.weekly_pitch(tmp_path, []))
    assert res["ok"] and res["pitch"] is None and res["item"] is None
