"""Knowledge graph: seed, entity extraction, enrichment, dot-connecting, persistence."""
import pytest

from runner import knowledge_graph as KG

CLIENTS = ["globex", "acmeco", "initech"]


def test_seed_is_idempotent():
    g = KG.empty_graph()
    KG.seed(g, clients=CLIENTS, skills=["assistant"], repos=["my-service"])
    KG.seed(g, clients=CLIENTS, skills=["assistant"], repos=["my-service"])
    assert g["entities"]["acmeco"]["type"] == "client"
    assert g["entities"]["assistant"]["type"] == "skill"
    assert g["entities"]["my-service"]["type"] == "repo"
    assert len(g["entities"]) == 5  # no duplicates


def test_extract_entities_whole_word():
    assert KG.extract_entities("debug the AcmeCo ingestion issue", CLIENTS) == ["acmeco"]
    # substring-only matches must not fire (no false 'globex' inside another word)
    assert KG.extract_entities("the globexx club", CLIENTS) == []


def test_enrich_records_issue_and_relationship():
    g = KG.empty_graph()
    KG.enrich(g, skill="repo-assistant", prompt="debug AcmeCo IR processing gap",
              is_error=False, clients=CLIENTS, now=100.0)
    ent = g["entities"]["acmeco"]
    assert ent["recent_issues"][-1]["outcome"] == "resolved"
    assert ent["typical_fix"] == "repo-assistant"
    assert {"from": "acmeco", "to": "repo-assistant", "type": "uses"} in g["relationships"]


def test_enrich_caps_issue_history():
    g = KG.empty_graph()
    for i in range(KG.MAX_ISSUES + 4):
        KG.enrich(g, skill="k", prompt=f"acmeco issue {i}", is_error=False, clients=CLIENTS, now=i)
    assert len(g["entities"]["acmeco"]["recent_issues"]) == KG.MAX_ISSUES


def test_error_run_does_not_set_typical_fix():
    g = KG.empty_graph()
    KG.enrich(g, skill="k", prompt="acmeco broke", is_error=True, clients=CLIENTS, now=1.0)
    assert "typical_fix" not in g["entities"]["acmeco"]


def test_later_success_resolves_same_skill_error():
    # One errored run must not leave a phantom "unresolved issue" that hijacks routing after
    # a later success on the same skill fixed it.
    g = KG.empty_graph()
    KG.enrich(g, skill="k", prompt="acmeco broke", is_error=True, clients=CLIENTS, now=1.0)
    KG.enrich(g, skill="k", prompt="acmeco fixed now", is_error=False, clients=CLIENTS, now=2.0)
    outcomes = [i["outcome"] for i in g["entities"]["acmeco"]["recent_issues"]]
    assert outcomes == ["resolved", "resolved"]
    # A DIFFERENT skill's error stays open — only the same skill's success closes it.
    KG.enrich(g, skill="other", prompt="acmeco broke again", is_error=True, clients=CLIENTS, now=3.0)
    KG.enrich(g, skill="k", prompt="acmeco unrelated success", is_error=False, clients=CLIENTS, now=4.0)
    assert [i["outcome"] for i in g["entities"]["acmeco"]["recent_issues"]][2] == "error"


def test_connect_surfaces_resolved_history():
    g = KG.empty_graph()
    KG.enrich(g, skill="reset-and-reprocess", prompt="reset AcmeCo video", is_error=False,
              clients=CLIENTS, now=1.0)
    sugg = KG.connect(g, "the AcmeCo pipeline is broken again", CLIENTS)
    assert sugg and sugg[0]["entity"] == "acmeco"
    assert "reset-and-reprocess" in sugg[0]["text"]


def test_connect_quiet_for_unknown_entity():
    assert KG.connect(KG.empty_graph(), "something about acmeco", CLIENTS) == []


def test_file_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(KG, "MEMORY_DIR", tmp_path)
    KG.enrich_run("k", "debug initech data", is_error=False, clients=CLIENTS)
    g = KG.load_graph()
    assert "initech" in g["entities"]
    assert KG.connect_dots("initech again", CLIENTS)[0]["entity"] == "initech"
