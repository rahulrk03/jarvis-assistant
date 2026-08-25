"""Self-improvement reflector: self-model, heuristic suggestions, cadence, and LLM fallback.

The LLM layer is disabled by default here so the heuristic path is deterministic; the LLM path is
exercised hermetically by monkeypatching the shared transport.
"""
import asyncio

import pytest

from runner import self_improve as S

NOW = 1_700_000_000.0
CFG = {"llm_router": True, "auth": "subscription", "has_api_key": False, "full_autonomy": False}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("JARVIS_SELF_IMPROVE_LLM", "off")
    return tmp_path


def _heur(monkeypatch, *, entries, cfg=CFG, graph=None, repos=None):
    # Pin config so the posture-based suggestions are deterministic regardless of the dev env.
    monkeypatch.setattr(S, "_config", lambda: dict(cfg))
    return S.heuristic_suggestions(now=NOW, entries=entries, graph=graph or {"entities": {}},
                                   repos=repos if repos is not None else [])


def _keys(sugs):
    return {s["key"] for s in sugs}


# --- self-model: Jarvis understands its own architecture --------------------------------------

def test_self_model_shape(ws):
    m = S.self_model()
    assert m["skills"] and all("blast" in s for s in m["skills"])
    assert "router" in m["modules"] and "self_improve" in m["modules"]
    assert isinstance(m["architecture"], list)
    assert set(m["config"]) == {"llm_router", "auth", "has_api_key", "full_autonomy"}


def test_architecture_digest_is_compact_text(ws):
    d = S.architecture_digest(S.self_model())
    assert "ARCHITECTURE" in d and "skills:" in d and "config:" in d


# --- heuristic suggestions fire on real signals ----------------------------------------------

def test_reliability_suggestion_on_high_error_rate(ws, monkeypatch):
    entries = [{"type": "turn", "skill": "repo-assistant", "prompt": f"q{i}",
                "is_error": i < 4} for i in range(5)]
    sugs = _heur(monkeypatch, entries=entries)
    assert "reliability:repo-assistant" in _keys(sugs)
    rel = next(s for s in sugs if s["key"] == "reliability:repo-assistant")
    assert rel["priority"] == 2 and rel["skill"] == "assistant" and rel["action"]


def test_new_skill_suggestion_on_repeated_task(ws, monkeypatch):
    entries = [{"type": "turn", "skill": "repo-engineer",
                "prompt": f"seed demo for AcmeCo on 2026-01-0{i}", "is_error": False}
               for i in range(1, 5)]
    sugs = _heur(monkeypatch, entries=entries)
    assert any(s["area"] == "new-capability" for s in sugs)
    cap = next(s for s in sugs if s["area"] == "new-capability")
    assert cap["skill"] == "skill-builder"


def test_knowledge_gap_suggestion(ws, monkeypatch):
    sugs = _heur(monkeypatch, entries=[], repos=["my-service"])
    assert "knowledge:my-service" in _keys(sugs)


def test_behaviour_summary_captures_how_operator_works(ws):
    entries = (
        [{"type": "turn", "skill": "repo-assistant", "prompt": f"q{i}", "is_error": i == 0}
         for i in range(4)]
        + [{"type": "turn", "skill": "assistant", "prompt": "hi", "is_error": False}]
        + [{"type": "feedback", "signal": "up"}, {"type": "feedback", "signal": "down"}]
    )
    b = S.behaviour_summary(entries)
    assert b["total_runs"] == 5
    assert b["top_skills"][0]["skill"] == "repo-assistant"  # most-used leads
    assert b["top_skills"][0]["runs"] == 4 and b["top_skills"][0]["errors"] == 1
    assert b["feedback"] == {"up": 1, "down": 1}


def test_rhythm_suggestion_from_weekly_habit(ws, monkeypatch):
    # Same skill on the same weekday, several weeks running → a behavioural rhythm.
    base = 1_700_000_000.0  # a Tuesday in UTC
    entries = [{"type": "turn", "skill": "repo-assistant", "prompt": "weekly check",
                "is_error": False, "ts": base + wk * 7 * S.DAY} for wk in range(4)]
    sugs = _heur(monkeypatch, entries=entries)
    assert any(s["area"] == "automation" and s["key"].startswith("rhythm:") for s in sugs)


def test_api_key_suggested_on_subscription_without_key(ws, monkeypatch):
    sugs = _heur(monkeypatch, entries=[])
    assert "config:api-key" in _keys(sugs)


def test_enable_router_suggested_when_off(ws, monkeypatch):
    cfg = {**CFG, "llm_router": False}
    sugs = _heur(monkeypatch, entries=[], cfg=cfg)
    assert "config:llm-router" in _keys(sugs)


def test_autonomy_suggested_when_write_skill_used_and_locked(ws, monkeypatch):
    entries = [{"type": "turn", "skill": "repo-engineer", "prompt": "x", "is_error": False}]
    sugs = _heur(monkeypatch, entries=entries)
    assert "config:autonomy" in _keys(sugs)


def test_autonomy_not_suggested_when_full(ws, monkeypatch):
    entries = [{"type": "turn", "skill": "repo-engineer", "prompt": "x", "is_error": False}]
    sugs = _heur(monkeypatch, entries=entries, cfg={**CFG, "full_autonomy": True})
    assert "config:autonomy" not in _keys(sugs)


def test_quality_suggestion_on_downvotes(ws, monkeypatch):
    entries = [{"type": "feedback", "signal": "down"} for _ in range(3)]
    sugs = _heur(monkeypatch, entries=entries)
    assert "quality:feedback" in _keys(sugs)


def test_clean_usage_yields_few_suggestions(ws, monkeypatch):
    # A healthy skill, an API key present, full autonomy, router on → no posture nags.
    cfg = {"llm_router": True, "auth": "api", "has_api_key": True, "full_autonomy": True}
    entries = [{"type": "turn", "skill": "assistant", "prompt": f"hello {i}", "is_error": False}
               for i in range(3)]
    sugs = _heur(monkeypatch, entries=entries, cfg=cfg)
    assert "config:api-key" not in _keys(sugs)
    assert "config:autonomy" not in _keys(sugs)
    assert "reliability:assistant" not in _keys(sugs)


# --- cadence gate ----------------------------------------------------------------------------

def test_cadence_gate(ws):
    assert S.due(ws, NOW) is True            # never shown → due
    S.mark_shown(ws, NOW)
    assert S.due(ws, NOW + 3600) is False    # within the window → not due
    assert S.due(ws, NOW + 4 * S.DAY) is True  # window elapsed → due again


def test_brief_items_gated_by_cadence(ws, monkeypatch):
    monkeypatch.setattr(S, "_config", lambda: dict(CFG))
    entries = [{"type": "feedback", "signal": "down"} for _ in range(3)]
    first = S.brief_items(now=NOW, workspace=ws, entries=entries)
    assert first and all(i["key"].startswith("self:") for i in first)
    # Immediately after, the cadence suppresses repeat surfacing.
    assert S.brief_items(now=NOW + 60, workspace=ws, entries=entries) == []


# --- LLM reflection layer (hermetic) ---------------------------------------------------------

def test_extract_json_array_with_trailing_prose():
    text = '```json\n[{"title": "A", "area": "skills"}]\n```\nHope that helps! [see notes]'
    out = S._extract_json_array(text)
    assert out == [{"title": "A", "area": "skills"}]


def test_llm_suggestions_disabled_returns_empty(ws):
    assert asyncio.run(S.llm_suggestions(S.self_model(), [])) == []


def test_llm_suggestions_parses_and_shapes(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("JARVIS_SELF_IMPROVE_LLM", "on")
    monkeypatch.setattr("runner.llm.available", lambda: True)

    async def fake_complete(system, user, **kw):
        return '[{"title": "Add a caching layer", "detail": "cache hot reads", ' \
               '"area": "capability", "impact": "high", "effort": "medium"}]'
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    out = asyncio.run(S.llm_suggestions(S.self_model(), []))
    assert len(out) == 1
    assert out[0]["via"] == "llm" and out[0]["title"] == "Add a caching layer"


def test_llm_suggestions_defers_on_bad_output(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("JARVIS_SELF_IMPROVE_LLM", "on")
    monkeypatch.setattr("runner.llm.available", lambda: True)

    async def fake_complete(system, user, **kw):
        return "sorry, I cannot help with that"
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    assert asyncio.run(S.llm_suggestions(S.self_model(), [])) == []
