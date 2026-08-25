"""Judgment shadowing — predict, score, rates, and the promotion threshold. Hermetic."""
import asyncio

import pytest

from runner import scheduler, shadow, tasks


def _fake_llm(reply):
    async def fake_complete(system, user, **kw):
        return reply
    return fake_complete


def test_predict_records_and_score_settles(tmp_path, monkeypatch):
    monkeypatch.setattr("runner.llm.complete", _fake_llm("APPROVE"))
    task = {"id": "t1", "skill": "repo-engineer", "prompt": "fix the badge",
            "approval": "Open a PR on alpha"}
    verdict = asyncio.run(shadow.predict(tmp_path, task))
    assert verdict == "approve"
    res = shadow.score(tmp_path, "t1", "approve")
    assert res["agreed"] is True and res["rate"] == 1.0 and res["total"] == 1
    # Scoring consumes the prediction — a second decision on the same id is a no-op.
    assert shadow.score(tmp_path, "t1", "deny") is None


def test_disagreement_pulls_the_rate_down(tmp_path, monkeypatch):
    monkeypatch.setattr("runner.llm.complete", _fake_llm("APPROVE"))
    for i in range(4):
        asyncio.run(shadow.predict(tmp_path, {"id": f"t{i}", "skill": "repo-engineer",
                                              "prompt": "x", "approval": "y"}))
    for i in range(3):
        shadow.score(tmp_path, f"t{i}", "approve")
    res = shadow.score(tmp_path, "t3", "deny")               # he disagreed
    assert res["agreed"] is False and res["rate"] == 0.75
    assert shadow.rates(tmp_path)["repo-engineer"] == {"agree": 3, "total": 4, "rate": 0.75}


def test_model_unavailable_records_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("runner.llm.complete", _fake_llm(None))
    assert asyncio.run(shadow.predict(tmp_path, {"id": "t9", "skill": "s",
                                                 "prompt": "x"})) is None
    assert shadow.score(tmp_path, "t9", "approve") is None   # no guess, no gamed rate


def test_promotion_offer_needs_sustained_agreement(tmp_path, monkeypatch):
    monkeypatch.setattr("runner.llm.complete", _fake_llm("APPROVE"))
    for i in range(shadow.PROMOTE_MIN_TOTAL):
        asyncio.run(shadow.predict(tmp_path, {"id": f"p{i}", "skill": "repo-engineer",
                                              "prompt": "x", "approval": "y"}))
        assert shadow.promotion_offers(tmp_path) == []       # not until the record exists
        shadow.score(tmp_path, f"p{i}", "approve")
    (offer,) = shadow.promotion_offers(tmp_path)
    assert offer["key"] == "shadow:repo-engineer" and "10 of 10" in offer["text"]
    assert offer["promote"] == "open_pr"


def test_parked_engineer_task_gets_a_prediction(tmp_path, monkeypatch):
    import subprocess
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "a").write_text("x", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/a/x.git"],
                   cwd=repo, check=True)
    monkeypatch.setattr("runner.autonomy.decide", lambda *a, **k: "ask")
    monkeypatch.setattr("runner.llm.complete", _fake_llm("APPROVE"))
    t = tasks.enqueue(tmp_path, "fix the typo", skill="repo-engineer",
                      repo_path=str(repo), now=1.0)
    tasks.claim(tmp_path, t["id"])
    done = asyncio.run(scheduler.execute_task(tmp_path, tasks.get_task(tmp_path, t["id"])))
    assert done["status"] == "needs_approval"
    # The prediction was recorded at park time; his approval scores it.
    res = shadow.score(tmp_path, t["id"], "approve")
    assert res and res["agreed"] is True and res["domain"] == "repo-engineer"
