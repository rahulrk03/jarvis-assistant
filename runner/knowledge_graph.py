"""Persistent knowledge graph — JARVIS's map of your world.

Entities (clients, skills, repos) and the relationships discovered across sessions, stored in
``memory/knowledge_graph.json``. Every run enriches it; future runs query it for context. This is
the difference between JARVIS knowing facts and JARVIS *understanding* your world, and the
foundation for cross-session dot-connecting ("you fixed a similar issue in X last month").

The pure graph operations (seed / extract / enrich / connect) take an explicit vocabulary so they're
unit-testable without touching the registry; thin file-backed wrappers persist to disk and never
raise into the request path. (`.json`, not `.md`, so it is NOT pulled into the system prompt.)
"""
from __future__ import annotations

import json
import logging
import re
import time

from .fsio import atomic_write_text
from .skills_loader import MEMORY_DIR

log = logging.getLogger("jarvis.bridge")

MAX_ISSUES = 6  # recent issues kept per entity


# --- pure graph operations -------------------------------------------------------------------

def empty_graph() -> dict:
    return {"entities": {}, "relationships": []}


def _ensure(graph: dict, eid: str, etype: str, **attrs) -> dict:
    ent = graph["entities"].setdefault(eid, {"type": etype})
    ent.setdefault("type", etype)
    for k, v in attrs.items():
        ent.setdefault(k, v)
    return ent


def _add_rel(graph: dict, src: str, dst: str, rtype: str) -> None:
    rel = {"from": src, "to": dst, "type": rtype}
    if rel not in graph["relationships"]:
        graph["relationships"].append(rel)


def seed(graph: dict, *, clients: list[str], skills: list[str], repos: list[str]) -> dict:
    """Bootstrap entity nodes from known config (idempotent)."""
    for c in clients:
        _ensure(graph, c.lower(), "client", recent_issues=[])
    for s in skills:
        _ensure(graph, s, "skill")
    for r in repos:
        _ensure(graph, r, "repo")
    return graph


def extract_entities(text: str, clients: list[str]) -> list[str]:
    """Client ids mentioned in the text (whole-word, case-insensitive)."""
    t = (text or "").lower()
    return [c.lower() for c in clients if re.search(rf"\b{re.escape(c.lower())}\b", t)]


def enrich(graph: dict, *, skill: str, prompt: str, is_error: bool, clients: list[str],
           repo: str | None = None, now: float | None = None) -> dict:
    """Fold one run into the graph: link the mentioned clients to the skill and record the issue.

    ``repo`` (when known) makes the graph *cross-project*: each issue is tagged with the repo it
    happened in, and the client's ``appears_in`` set accumulates every repo it's been seen in — so
    one AcmeCo node spans my-service, my-other-service, … and the same client is understood to be
    the same client everywhere. The skill node also records which repo it belongs to.
    """
    now = time.time() if now is None else now
    sk = _ensure(graph, skill, "skill")
    if repo:
        _ensure(graph, repo, "repo")
        sk.setdefault("repo", repo)
    issue = (prompt or "").strip().replace("\n", " ")[:120]
    for cid in extract_entities(prompt, clients):
        ent = _ensure(graph, cid, "client", recent_issues=[])
        ent.setdefault("recent_issues", [])
        rec = {"ts": round(now, 3), "skill": skill, "summary": issue,
               "outcome": "error" if is_error else "resolved"}
        if repo:
            rec["repo"] = repo
            appears = ent.setdefault("appears_in", [])
            if repo not in appears:
                appears.append(repo)
            _add_rel(graph, cid, repo, "appears_in")
        ent["recent_issues"].append(rec)
        ent["recent_issues"] = ent["recent_issues"][-MAX_ISSUES:]
        if not is_error:
            ent["typical_fix"] = skill  # last skill that resolved an issue for this client
            # Close the loop: a later success on the SAME skill resolves that skill's earlier
            # error records for this client. Without this, one errored run left a phantom
            # "recent unresolved issue" that hijacked routing (route_with_graph auto-switches
            # on unresolved issues) until 6 newer issues aged it out.
            for old in ent["recent_issues"][:-1]:
                if old.get("outcome") == "error" and old.get("skill") == skill:
                    old["outcome"] = "resolved"
                    old["resolved_ts"] = round(now, 3)
        _add_rel(graph, cid, skill, "uses")
    return graph


def connect(graph: dict, prompt: str, clients: list[str]) -> list[dict]:
    """Cross-session dot-connecting: for clients mentioned in the prompt, surface their resolved
    history so JARVIS can say "you fixed a similar issue with X before". When the resolved fix
    happened in a *different* repo, the suggestion says so — the cross-repo dot-connect."""
    out: list[dict] = []
    for cid in extract_entities(prompt, clients):
        ent = graph.get("entities", {}).get(cid)
        if not ent:
            continue
        resolved = [i for i in ent.get("recent_issues", []) if i.get("outcome") == "resolved"]
        if resolved:
            last = resolved[-1]
            where = f" in {last['repo']}" if last.get("repo") else ""
            out.append({"entity": cid, "skill": last["skill"], "summary": last["summary"],
                        "typical_fix": ent.get("typical_fix"), "repo": last.get("repo"),
                        "text": f"You resolved a similar {cid.upper()} issue before with "
                                f"{last['skill']}{where} (“{last['summary']}”). Try that first?"})
    return out


# --- file-backed wrappers --------------------------------------------------------------------

def _path():
    return MEMORY_DIR / "knowledge_graph.json"


def load_graph() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        data.setdefault("entities", {})
        data.setdefault("relationships", [])
        return data
    except Exception:  # noqa: BLE001 - missing/corrupt → fresh graph
        return empty_graph()


def save_graph(graph: dict) -> None:
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps(graph))
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_graph write failed: %s", exc)


def enrich_run(skill: str, prompt: str, is_error: bool, clients: list[str],
               repo: str | None = None) -> None:
    """Load → enrich with one run → save. Never raises."""
    try:
        g = load_graph()
        enrich(g, skill=skill, prompt=prompt, is_error=is_error, clients=clients, repo=repo)
        save_graph(g)
    except Exception as exc:  # noqa: BLE001
        log.warning("knowledge_graph enrich failed: %s", exc)


def connect_dots(prompt: str, clients: list[str]) -> list[dict]:
    return connect(load_graph(), prompt, clients)
