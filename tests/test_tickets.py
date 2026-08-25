"""Ticket watcher + standup prep — hermetic (Jira via injected getter; git in tmp)."""
import asyncio
import json
import subprocess

import pytest

from runner import tasks, tickets

ISSUE = {
    "key": "NRT-214",
    "fields": {
        "summary": "Real-time ingest for AcmeCo",
        "status": {"name": "To Do"},
        "updated": "2026-08-25T10:00:00.000+0530",
        "description": {"type": "doc", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Sub-minute "},
                                              {"type": "text", "text": "latency."}]},
            {"type": "paragraph", "content": [{"type": "text", "text": "Use the queue."}]},
        ]},
    },
}


@pytest.fixture
def creds(monkeypatch):
    monkeypatch.setenv("ATLASSIAN_URL", "https://x.atlassian.net")
    monkeypatch.setenv("ATLASSIAN_USERNAME", "op@example.com")
    monkeypatch.setenv("ATLASSIAN_API_TOKEN", "tok")
    monkeypatch.delenv("JARVIS_TICKETS", raising=False)


def test_configured_requires_all_creds(monkeypatch):
    for v in ("ATLASSIAN_URL", "ATLASSIAN_USERNAME", "ATLASSIAN_API_TOKEN"):
        monkeypatch.delenv(v, raising=False)
    assert not tickets.configured()


def test_adf_flattens_to_text():
    text = tickets.adf_text(ISSUE["fields"]["description"])
    assert "Sub-minute latency." in text and "Use the queue." in text


def test_fetch_assigned_parses_issues(creds, monkeypatch):
    def getter(url, params):
        assert url.endswith("/rest/api/3/search/jql") and "currentUser()" in params["jql"]
        return {"issues": [ISSUE]}
    got = tickets.fetch_assigned(getter=getter)
    assert got == [{"key": "NRT-214", "summary": "Real-time ingest for AcmeCo",
                    "status": "To Do", "updated": "2026-08-25T10:00:00.000+0530",
                    "description": got[0]["description"]}]
    assert "Sub-minute" in got[0]["description"]


def test_first_pass_baselines_without_drafting(creds, tmp_path, monkeypatch):
    # 20 standing tickets on day one must NOT become 20 surprise agent runs.
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: [
        {"key": f"EV-{i}", "summary": "s", "status": "To Do", "updated": "u",
         "description": ""} for i in range(20)])
    res = tickets.watch_once(tmp_path, [])
    assert res["checked"] == 20 and res["new"] == []
    assert "watching your Jira queue" in res["items"][0]["text"]
    assert tasks.list_tasks(tmp_path) == []                   # zero drafts queued


def test_watch_once_drafts_new_tickets_once(creds, tmp_path, monkeypatch):
    repo = tmp_path / "nrt-repo"
    repo.mkdir()
    registry = [{"name": "nrt", "path": str(repo), "jira": "NRT"}]
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: [])
    tickets.watch_once(tmp_path, registry)                    # baseline pass (empty queue)
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: [{
        "key": "NRT-214", "summary": "Real-time ingest", "status": "To Do",
        "updated": "u1", "description": "Sub-minute latency."}])
    monkeypatch.setattr("runner.recall.search",
                        lambda q, **kw: [{"name": "s1", "snippet": "upstream rate limits"}])
    res = tickets.watch_once(tmp_path, registry)
    assert res["new"] == ["NRT-214"] and len(res["items"]) == 1
    # Human-first prose: opens the Delegation drawer, never leaks internal task ids.
    item = res["items"][0]
    assert item["open"] == "tasks"
    assert "task " not in item["text"] and "NRT-214" in item["text"]
    (draft,) = [t for t in tasks.list_tasks(tmp_path) if t["source"] == "ticket:NRT-214"]
    assert draft["repo_path"] == str(repo)                 # jira→repo mapping grounds the plan
    assert "TICKET DRAFT for NRT-214" in draft["prompt"]
    assert "upstream rate limits" in draft["prompt"]       # recall rides along
    # Second pass: same ticket → no duplicate draft.
    res2 = tickets.watch_once(tmp_path, registry)
    assert res2["new"] == []
    assert len([t for t in tasks.list_tasks(tmp_path)
                if str(t["source"]).startswith("ticket:")]) == 1


def test_watch_groups_simultaneous_arrivals(creds, tmp_path, monkeypatch):
    # 3 tickets landing in one pass → ONE announcement, not three near-identical rows.
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: [])
    tickets.watch_once(tmp_path, [])                          # baseline pass
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: [
        {"key": f"EV-{i}", "summary": f"s{i}", "status": "To Do", "updated": "u",
         "description": ""} for i in range(3)])
    monkeypatch.setattr("runner.recall.search", lambda q, **kw: [])
    res = tickets.watch_once(tmp_path, [])
    assert res["new"] == ["EV-0", "EV-1", "EV-2"]
    assert len(res["items"]) == 1
    item = res["items"][0]
    assert "3 new tickets" in item["text"] and "EV-0, EV-1, EV-2" in item["text"]
    assert item["open"] == "tasks"
    # Every ticket still got its own draft leg — grouping is announcement-only.
    assert len([t for t in tasks.list_tasks(tmp_path)
                if str(t["source"]).startswith("ticket:")]) == 3


def test_watch_survives_fetch_failure(creds, tmp_path, monkeypatch):
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: None)
    assert tickets.watch_once(tmp_path, []) == {"checked": 0, "new": [], "items": []}
    # A failed fetch must NOT count as the baseline pass.
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: [
        {"key": "EV-1", "summary": "s", "status": "x", "updated": "u", "description": ""}])
    assert tickets.watch_once(tmp_path, [])["new"] == []      # this IS the baseline


def _repo_with_commit(base):
    repo = base / "alpha"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "a.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=o@e", "-c", "user.name=O",
                    "commit", "-q", "-m", "feat(x): ship the widget"], cwd=repo, check=True)
    return repo


def test_standup_composes_from_record(tmp_path, monkeypatch):
    repo = _repo_with_commit(tmp_path)

    async def fake_complete(system, user, **kw):
        assert "ship the widget" in user
        return "**Yesterday**\n- shipped the widget\n\n**Today**\n- NRT-214\n\n**Blockers**\n- None"
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: [])
    res = asyncio.run(tickets.compose_standup(tmp_path, [{"name": "alpha", "path": str(repo)}]))
    assert res["ok"] and "shipped the widget" in res["text"]
    assert "shipped the widget" in (tmp_path / "standup.md").read_text()


def test_standup_deterministic_fallback(tmp_path, monkeypatch):
    repo = _repo_with_commit(tmp_path)

    async def fake_complete(system, user, **kw):
        return None
    monkeypatch.setattr("runner.llm.complete", fake_complete)
    monkeypatch.setattr(tickets, "fetch_assigned", lambda getter=None: [])
    res = asyncio.run(tickets.compose_standup(tmp_path, [{"name": "alpha", "path": str(repo)}]))
    assert "ship the widget" in res["text"] and "**Blockers**" in res["text"]
