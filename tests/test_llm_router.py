"""LLM-backed skill picker: JSON extraction, gating, and the conservative fallback contract.

No network — the one SDK call (``_ask``) is monkeypatched, so these exercise the validation and
fallback logic that guarantees the picker is strictly additive over the heuristic.
"""
import asyncio

import pytest

from runner import llm_router as L

SKILLS = [
    {"id": "assistant", "name": "Assistant", "desc": "Personal assistant.", "mode": "propose"},
    {"id": "add-data-source", "name": "Add data source", "desc": "Scaffold a source and open a PR.", "mode": "propose"},
]


@pytest.fixture
def enabled(monkeypatch):
    """Turn the picker on and pretend auth is configured (no real credentials touched)."""
    monkeypatch.setenv("JARVIS_LLM_ROUTER", "on")
    monkeypatch.setattr("runner.auth.resolve_auth", lambda require=True: object())
    return monkeypatch


def _ask_returns(monkeypatch, obj):
    async def fake_ask(prompt, skills, model):
        return obj
    monkeypatch.setattr(L, "_ask", fake_ask)


def _pick(message="do the thing", current="assistant"):
    return asyncio.run(L.llm_pick(message, SKILLS, current=current))


# --- JSON extraction -------------------------------------------------------------------------

def test_extract_json_from_noisy_text():
    out = L._extract_json('sure!\n```json\n{"skill": "assistant", "confidence": "high"}\n```')
    assert out == {"skill": "assistant", "confidence": "high"}


def test_extract_json_returns_none_on_garbage():
    assert L._extract_json("no json here") is None
    assert L._extract_json("{not valid}") is None


def test_extract_json_takes_first_object_despite_trailing_prose():
    # The model often appends clarifying questions (and a second braced snippet) after the JSON.
    text = ('```json\n{"skill": "add-data-source", "confidence": "high", "reason": "ship it"}\n```\n'
            "Before we start I'll need a few details, e.g. {example: placeholder}.")
    out = L._extract_json(text)
    assert out == {"skill": "add-data-source", "confidence": "high", "reason": "ship it"}


# --- enabled() gating ------------------------------------------------------------------------

def test_disabled_by_env(monkeypatch):
    monkeypatch.setenv("JARVIS_LLM_ROUTER", "off")
    assert L.enabled() is False


def test_disabled_when_no_auth(monkeypatch):
    monkeypatch.setenv("JARVIS_LLM_ROUTER", "on")
    monkeypatch.setattr("runner.auth.resolve_auth", lambda require=True: None)
    assert L.enabled() is False


# --- llm_pick contract -----------------------------------------------------------------------

def test_confident_valid_choice_is_used(enabled, monkeypatch):
    _ask_returns(monkeypatch, {"skill": "add-data-source", "confidence": "high", "reason": "new source"})
    d = _pick()
    assert d["skill"] == "add-data-source"
    assert d["via"] == "llm" and d["confidence"] == "high"
    assert d["switched"] is True


def test_low_confidence_defers_to_heuristic(enabled, monkeypatch):
    _ask_returns(monkeypatch, {"skill": "add-data-source", "confidence": "low", "reason": "maybe"})
    assert _pick() is None  # only a confident answer overrides the heuristic


def test_none_choice_defers(enabled, monkeypatch):
    _ask_returns(monkeypatch, {"skill": "none", "confidence": "high"})
    assert _pick() is None


def test_unknown_skill_id_defers(enabled, monkeypatch):
    _ask_returns(monkeypatch, {"skill": "not-a-real-skill", "confidence": "high"})
    assert _pick() is None


def test_malformed_output_defers(enabled, monkeypatch):
    _ask_returns(monkeypatch, None)
    assert _pick() is None


def test_sdk_error_defers(enabled, monkeypatch):
    async def boom(prompt, skills, model):
        raise RuntimeError("transport exploded")
    monkeypatch.setattr(L, "_ask", boom)
    assert _pick() is None


def test_disabled_returns_none_without_calling_model(monkeypatch):
    monkeypatch.setenv("JARVIS_LLM_ROUTER", "off")
    # _ask must never be reached when disabled.
    async def fail(*a, **k):  # pragma: no cover
        raise AssertionError("should not call the model when disabled")
    monkeypatch.setattr(L, "_ask", fail)
    assert _pick() is None
