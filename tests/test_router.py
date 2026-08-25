"""Heuristic skill auto-router scoring."""
from runner.router import pick_skill, route

SKILLS = [
    {"id": "assistant", "name": "Assistant", "desc": "Personal assistant — technical + non-technical help, web access, no DB/PRs.", "mode": "propose"},
    {"id": "repo-assistant", "name": "Data debugging", "desc": "Read-only investigation of pipeline data issues.", "mode": "propose"},
    {"id": "map-schema", "name": "Map data source", "desc": "Map a new API/feed to the schema (read-only); proposes mapping + DDL.", "mode": "propose"},
    {"id": "add-connector", "name": "Add data source", "desc": "Scaffold a new connector and open a PR.", "mode": "propose"},
]


def test_routes_to_debugging_for_investigation_words():
    r = route("investigation of a pipeline problem", SKILLS)
    assert r["skill"] == "repo-assistant"
    assert r["read_only"] is True


def test_routes_to_mapping():
    r = route("map a new feed to the schema", SKILLS)
    assert r["skill"] == "map-schema"


def test_write_skill_flagged_not_read_only():
    r = route("scaffold a new source and open a pull request", SKILLS)
    assert r["skill"] == "add-connector"
    assert r["read_only"] is False


def test_no_match_returns_none():
    assert route("hello there friend", SKILLS) is None
    assert route("", SKILLS) is None


def test_stopwords_do_not_drive_routing():
    # "data" is a stopword; with only stopwords there should be no confident route.
    assert route("the data for you", SKILLS) is None


def test_stemming_matches_word_variants():
    # "investigate" should match the skill described with "investigation" (prefix stem).
    r = route("investigate a pipeline data problem", SKILLS)
    assert r["skill"] == "repo-assistant"


# --- pick_skill: the autonomous chooser -------------------------------------------------------

def test_pick_switches_on_a_clear_winner():
    d = pick_skill("investigate a pipeline data problem", SKILLS, current="assistant")
    assert d["skill"] == "repo-assistant"
    assert d["confidence"] == "high"
    assert d["switched"] is True
    assert d["via"] == "keyword"


def test_pick_stays_put_when_ambiguous():
    # A greeting has no salient skill words → keep the current skill, low confidence, no switch.
    d = pick_skill("hello there, how are you", SKILLS, current="assistant")
    assert d["skill"] == "assistant"
    assert d["confidence"] == "low"
    assert d["switched"] is False


def test_pick_falls_back_to_default_with_no_current():
    d = pick_skill("hello there", SKILLS, default="assistant")
    assert d["skill"] == "assistant"
    assert d["confidence"] == "low"


def test_pick_trusts_a_graph_hint_outright():
    hint = {"skill": "add-connector", "text": "AcmeCo's recent issue is here"}
    d = pick_skill("anything at all", SKILLS, current="assistant", graph_hint=hint)
    assert d["skill"] == "add-connector"
    assert d["confidence"] == "high"
    assert d["via"] == "graph"


def test_pick_requires_a_margin_over_runner_up():
    # Two skills tying on score is not a clear winner → no autonomous switch.
    tie = [
        {"id": "a", "name": "A", "desc": "mapping schema feed", "mode": "propose"},
        {"id": "b", "name": "B", "desc": "mapping schema feed", "mode": "propose"},
    ]
    d = pick_skill("mapping schema feed", tie, current="a")
    assert d["confidence"] == "low"
    assert d["skill"] == "a"  # stays on current rather than coin-flipping
