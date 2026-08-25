"""Higher-order JARVIS intelligence over the knowledge graph + run log.

The flywheel's predictive / cross-project / presence layer, built on the data the lower layers
already capture (``knowledge_graph.py`` entities, ``analytics.py`` clusters, the audit log). Every
analysis function is **pure** — it takes the graph/entries/now explicitly so it's unit-testable
without touching disk — and the file-backed helpers (task memory, quip rate-limiting) never raise
into the request path. See BACKLOG.md "Intelligence flywheel" / "Multi-project intelligence".
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from pathlib import Path

from .analytics import _normalize_prompt
from .knowledge_graph import extract_entities

log = logging.getLogger("jarvis.bridge")

# Operations whose history is worth flagging before a run (long/expensive/irreversible-ish).
_COSTLY = ("matview", "materialized", "rebuild", "reprocess", "backfill", "reset", "refresh",
           "migration", "reindex")


# --- Predictive intelligence ------------------------------------------------------------------

def failure_prediction(prompt: str, clients: list[str], graph: dict, min_count: int = 2) -> list[dict]:
    """Front-load the most likely failure. For each client in the prompt, find the skill its past
    *errors* cluster on; if it failed there ≥ ``min_count`` times, suggest checking that first.
    "The last N times AcmeCo had a problem it was during repo debugging — checking that first."
    """
    out: list[dict] = []
    ents = graph.get("entities", {})
    for cid in extract_entities(prompt, clients):
        issues = (ents.get(cid) or {}).get("recent_issues", [])
        errs = [i for i in issues if i.get("outcome") == "error"]
        if not errs:
            continue
        skill, n = Counter(i.get("skill") for i in errs).most_common(1)[0]
        if n >= min_count:
            out.append({"entity": cid, "skill": skill, "count": n,
                        "text": f"The last {n} times {cid.upper()} had a problem it was during "
                                f"{skill} — checking that first."})
    return out


def pre_run_risk(prompt: str, clients: list[str], graph: dict) -> list[dict]:
    """KG-aware pre-run risk: surface forgotten history relevant to what's about to run. If a
    mentioned client has touched a costly operation before (index rebuild, backfill…), say so.
    Complements ``risk.py`` (prompt-pattern pushback) with *historical* awareness."""
    out: list[dict] = []
    ents = graph.get("entities", {})
    p = (prompt or "").lower()
    hit = next((w for w in _COSTLY if w in p), None)
    for cid in extract_entities(prompt, clients):
        issues = (ents.get(cid) or {}).get("recent_issues", [])
        past = next((i for i in issues if any(w in (i.get("summary") or "").lower() for w in _COSTLY)), None)
        if hit and past:
            out.append({"entity": cid, "operation": hit,
                        "text": f"This touches a {hit} operation for {cid.upper()} — you've done "
                                f"something similar before (“{past.get('summary', '')[:60]}”). Worth noting."})
    return out


def ab_suggestion(skill: str, prompt: str, entries: list[dict]) -> dict | None:
    """Approach A/B: when a recurring problem-class has *mixed* results (resolved some runs, failed
    others), nudge trying a different approach. Returns the cluster's record, or None when the
    class is unseen / consistently succeeds / consistently fails (nothing to A/B)."""
    shape = _normalize_prompt(prompt)
    if not shape:
        return None
    rows = [e for e in entries
            if e.get("skill") == skill and e.get("prompt")
            and _normalize_prompt(e["prompt"]) == shape]
    total = len(rows)
    if total < 3:
        return None
    resolved = sum(1 for e in rows if not e.get("is_error"))
    if resolved == 0 or resolved == total:
        return None  # unambiguous — no value in switching approach
    rate = resolved / total
    if rate >= 0.6:
        return None  # working well enough; don't churn the approach
    return {"skill": skill, "pattern": shape, "resolved": resolved, "total": total,
            "text": f"This kind of {skill} task has worked only {resolved}/{total} times — "
                    f"I'll try a different approach this time."}


# --- Cross-project intelligence ---------------------------------------------------------------

def knowledge_gaps(graph: dict, repos: list[str], min_signal: int = 1) -> list[dict]:
    """Repos JARVIS has thin knowledge of → propose a walkthrough. Counts the issues/skills tied to
    each repo in the graph; a repo at or below ``min_signal`` is a gap worth a 5-minute briefing."""
    ents = graph.get("entities", {})
    signal: Counter = Counter()
    for ent in ents.values():
        for issue in ent.get("recent_issues", []):
            if issue.get("repo"):
                signal[issue["repo"]] += 1
    for ent in ents.values():
        if ent.get("type") == "skill" and ent.get("repo"):
            signal[ent["repo"]] += 1
    out = []
    for repo in repos:
        if signal[repo] <= min_signal:
            out.append({"repo": repo, "signal": signal[repo],
                        "text": f"I don't have much context on {repo} yet. A short walkthrough "
                                f"would help me give better recommendations — shall we?"})
    return out


def cross_project_patterns(graph: dict) -> list[dict]:
    """Patterns only visible across repos: a client whose issues span ≥2 repos (tracked together),
    and the same problem-shape recurring in ≥2 repos. The intelligence a human can't hold at scale."""
    out: list[dict] = []
    ents = graph.get("entities", {})
    for cid, ent in ents.items():
        if ent.get("type") != "client":
            continue
        repos = ent.get("appears_in") or []
        if len(repos) >= 2:
            out.append({"kind": "client_multi_repo", "entity": cid, "repos": list(repos),
                        "text": f"{cid.upper()} appears in {', '.join(repos)} — its issues are "
                                f"tracked together across all of them."})
    shape_repos: dict[str, set] = {}
    for ent in ents.values():
        for issue in ent.get("recent_issues", []):
            repo = issue.get("repo")
            if not repo:
                continue
            shape = _normalize_prompt(issue.get("summary") or "")
            if shape:
                shape_repos.setdefault(shape, set()).add(repo)
    for shape, repos in shape_repos.items():
        if len(repos) >= 2:
            out.append({"kind": "problem_multi_repo", "pattern": shape, "repos": sorted(repos),
                        "text": f"The same pattern (“{shape}”) appears in {', '.join(sorted(repos))} "
                                f"— a fix in one likely applies to the others."})
    return out


def route_with_graph(prompt: str, skills: list[dict], graph: dict, clients: list[str]) -> dict | None:
    """Cross-project routing: if a client in the prompt has a recent *unresolved* issue, pre-select
    the skill (and repo) that issue happened in — "AcmeCo's most recent issue is in my-service,
    shall I use social-data-debugging?". Returns None to let the keyword router decide."""
    skill_ids = {s.get("id") for s in skills}
    ents = graph.get("entities", {})
    for cid in extract_entities(prompt, clients):
        issues = (ents.get(cid) or {}).get("recent_issues", [])
        unresolved = [i for i in issues if i.get("outcome") == "error"]
        if not unresolved:
            continue
        last = unresolved[-1]
        skill = last.get("skill")
        if skill in skill_ids:
            where = f" in {last['repo']}" if last.get("repo") else ""
            return {"skill": skill, "repo": last.get("repo"), "entity": cid, "via": "graph",
                    "text": f"{cid.upper()}'s most recent unresolved issue is{where} — "
                            f"shall I use {skill}?"}
    return None


# --- Presence: "I've been thinking…" — open threads across notes + memory -----------------------

# Markers that signal an unfinished thread the operator (or a past JARVIS turn) left behind.
_OPEN_LINE = re.compile(r"^\s*(?:[-*]\s*\[ \]\s*|todo[:\s]|open[:\s]|follow[\s-]?up[:\s]|next[:\s])",
                        re.IGNORECASE)


def unresolved_threads(workspace: Path, *, memory_dir: Path | None = None, limit: int = 3) -> list[dict]:
    """Lightweight pass over the operator's ``notes/`` and persistent ``memory/`` for unfinished
    threads — unchecked ``- [ ]`` items and ``TODO:/Open:/Follow-up:/Next:`` lines. Returns up to
    ``limit`` ``{text, source, ts}`` dicts, most-recent files first (``ts`` = the note file's
    mtime — the thread's age, used by ``correlate_threads`` to align it with logged activity).
    Powers the deeper "I've been thinking — you left X open" briefing line. Pure-ish (reads files);
    never raises."""
    from .skills_loader import MEMORY_DIR
    roots = [workspace / "notes", memory_dir or MEMORY_DIR]
    files: list[Path] = []
    for root in roots:
        try:
            files += [p for p in root.rglob("*.md") if p.is_file()]
        except Exception:  # noqa: BLE001 - missing dir
            continue
    files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    out: list[dict] = []
    seen: set[str] = set()
    for p in files:
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
            mtime = p.stat().st_mtime
        except Exception:  # noqa: BLE001
            continue
        for ln in lines:
            if not _OPEN_LINE.match(ln):
                continue
            text = re.sub(r"^\s*[-*]\s*\[ \]\s*", "", ln).strip()
            text = re.sub(r"^(todo|open|follow[\s-]?up|next)[:\s]+", "", text, flags=re.IGNORECASE).strip()
            key = text.lower()[:80]
            if len(text) < 4 or key in seen:
                continue
            seen.add(key)
            out.append({"text": text[:120], "source": p.name, "ts": round(mtime, 3)})
            if len(out) >= limit:
                return out
    return out


# --- Presence: "I've been thinking…" — cross-source timing correlation ------------------------

def _ago_phrase(secs: float | None) -> str:
    """Human 'how long ago' for a correlation line. ``None`` → a neutral 'recently'."""
    if secs is None:
        return "recently"
    d = secs / 86400.0
    if d < 0.5:
        return "earlier today"
    if d < 1.5:
        return "yesterday"
    if d < 14:
        return f"{int(round(d))} days ago"
    if d < 60:
        return f"{int(round(d / 7))} weeks ago"
    return f"{int(round(d / 30))} months ago"


def correlate_threads(workspace: Path, *, graph: dict, clients: list[str] | None = None,
                      now: float | None = None, memory_dir: Path | None = None,
                      window_days: float = 30.0, limit: int = 1) -> list[dict]:
    """The genuine "the timing aligns with the gaps" reasoning: connect an unfinished note/memory
    thread to a logged issue on the **same client** whose timing lines up.

    For each open thread that names a known client, look in the knowledge graph for that client's
    ``recent_issues`` and pick the most recent one whose timestamp falls within ``window_days`` of
    the note's age. When found, surface a reasoned observation linking the two by time (and the
    client's ``typical_fix`` as a one-tap next step) — strictly richer than echoing the bare note.

    Pure over its inputs (``graph``/``clients``/``now``); reads note files via ``unresolved_threads``.
    ``clients`` defaults to every client entity already in the graph, so no external list is needed.
    Returns up to ``limit`` briefing ``{priority, key, text, …}`` items; never raises."""
    now = time.time() if now is None else now
    ents = graph.get("entities", {}) if isinstance(graph, dict) else {}
    if clients is None:
        clients = [eid for eid, ent in ents.items() if ent.get("type") == "client"]
    if not clients:
        return []
    window = window_days * 86400.0
    out: list[dict] = []
    for t in unresolved_threads(workspace, memory_dir=memory_dir, limit=8):
        note_ts = t.get("ts")
        for cid in extract_entities(t["text"], clients):
            issues = ents.get(cid, {}).get("recent_issues", [])
            aligned = [i for i in issues
                       if isinstance(i.get("ts"), (int, float))
                       and (note_ts is None or abs(i["ts"] - note_ts) <= window)]
            if not aligned:
                continue
            issue = max(aligned, key=lambda i: i["ts"])
            label = cid.upper()
            note_age = _ago_phrase(None if note_ts is None else now - note_ts)
            issue_age = _ago_phrase(now - issue["ts"])
            fix = ents.get(cid, {}).get("typical_fix")
            tail = f" That last resolved with {fix} — shall I start there?" if fix \
                else " Shall we look at it?"
            out.append({
                "priority": 2, "key": f"corr:{cid}:{round(issue['ts'])}",
                "entity": cid, "source": t["source"],
                "text": (f"I've been thinking, sir — your note on {label} in {t['source']} "
                         f"({note_age}) lines up with activity I logged on {label} {issue_age} "
                         f"(“{issue.get('summary', 'an issue')}”). The timing aligns.{tail}"),
                "action": (f"Pick up the open {label} thread (“{t['text']}”) — "
                           f"recent activity: {issue.get('summary', '')}").strip(),
            })
            if len(out) >= limit:
                return out
    return out


# --- Presence: task memory across sessions ----------------------------------------------------

def extract_next_step(text: str) -> str | None:
    """Parse the 'Next: …' line the NEXT_STEP_NOTE prompt asks the agent to write.

    Scans the response from the end (the next step is always the last meaningful line)
    and returns the step text, or None when the task was complete / no next step stated.
    """
    for line in reversed((text or "").splitlines()):
        m = re.match(r"^Next:\s*(.+)", line.strip(), re.I)
        if m:
            return m.group(1).strip()[:200]
    return None


def write_last_task(workspace: Path, *, skill: str | None, prompt: str, summary: str | None = None,
                    next_step: str | None = None, open_items: str | None = None,
                    now: float | None = None) -> None:
    """Write ``last_task.json`` (read by ``brief.build_brief``) so JARVIS can offer to pick up where
    you left off. ``next_step`` is the parsed "Next:" line — lets the brief say exactly what to
    do next rather than a vague "continue?". ``summary`` defaults to the truncated prompt. Never raises."""
    now = time.time() if now is None else now
    summ = (summary or (prompt or "").strip().replace("\n", " "))[:160]
    if not summ:
        return
    rec = {"skill": skill, "summary": summ, "ts": round(now, 3)}
    if next_step:
        rec["next_step"] = next_step
    if open_items:
        rec["open"] = open_items[:200]
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "last_task.json").write_text(json.dumps(rec), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning("last_task write failed: %s", exc)


# --- Presence: JARVIS dry humour (very rarely) ------------------------------------------------

QUIPS = {
    "economical": [
        "That was rather economical, sir.",
        "Efficient. I do enjoy a tidy result.",
        "Maximum effect, minimal expenditure — as it should be.",
    ],
    "wasteful": [
        "Perhaps we should revisit the approach, sir.",
        "A costly outing for so little. I'd not frame it on the wall.",
        "Expensive and inconclusive — even I have limits, sir.",
    ],
}


def classify_outcome(cost: float | None, is_error: bool,
                     cheap: float = 0.15, dear: float = 2.0) -> str | None:
    """Map a run to a quip-worthy extreme, or None for the unremarkable middle. A cheap clean run
    is 'economical'; an expensive run that still errored is 'wasteful'."""
    if not isinstance(cost, (int, float)):
        return None
    if is_error and cost >= dear:
        return "wasteful"
    if not is_error and cost <= cheap:
        return "economical"
    return None


def quip(outcome: str, *, seed: int = 0) -> str | None:
    """Pick a quip for an outcome class. ``seed`` (e.g. a run counter) varies the choice
    deterministically — no Math.random, which isn't available here anyway."""
    bank = QUIPS.get(outcome)
    return bank[seed % len(bank)] if bank else None


def maybe_quip(workspace: Path, *, cost: float | None, is_error: bool, every: int = 5) -> str | None:
    """Rarely (≤ once per ``every`` runs) return a dry quip for an outcome extreme. The rarity is
    what makes it land — planned spontaneity. State in ``briefs/quips.json``. Never raises."""
    outcome = classify_outcome(cost, is_error)
    path = workspace / "briefs" / "quips.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        state = {}
    runs = int(state.get("runs", 0)) + 1
    last = int(state.get("last_quip_run", -every))
    text = None
    if outcome and (runs - last) >= every:
        text = quip(outcome, seed=runs)
        state["last_quip_run"] = runs
    state["runs"] = runs
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning("quips state write failed: %s", exc)
    return text


# --- Reactive recommendation (Phase 1): the agent ends with a concrete next step ---------------

NEXT_STEP_NOTE = """\
--- NEXT STEP ---
End your final message with exactly one line beginning "Next:" — a single concrete, actionable
next step if an obvious one exists (a specific check to run, a fix to apply, a skill to switch to).
Omit it only when the task is genuinely complete with nothing to follow. Keep it to one line."""


# Interactive questions (T1 + T2). On *material* ambiguity, the agent stops and asks as its final
# output using a fenced block the UI turns into clickable options — instead of guessing. The user's
# choice comes back as the next turn (ARCH §3 "ask → end turn → re-trigger", made selectable).
QUESTION_NOTE = """\
--- ASK WHEN GENUINELY AMBIGUOUS ---
If the request is materially ambiguous and a wrong guess would waste a run or do the wrong thing,
do NOT assume — STOP and ask, as the very last thing in your message, with a fenced block:
```ask-question
{"question": "<one clear question>", "options": ["<option A>", "<option B>", "<option C>"]}
```
Use 2–4 concrete options. Ask at most one such block, only when it truly matters; otherwise proceed
and make a reasonable assumption (state it). Your turn then ends and the user picks an option."""


# --- Quality: a final self-review pass before presenting substantive work ----------------------
# The single behaviour that most separates "first draft" from "co-pilot": do the work, then critique
# and correct it BEFORE the operator sees it — the automated stand-in for the review the operator
# would otherwise have to do. Prompt-only; scoped so trivial replies pay no tax.
CONTEXT_FIRST_NOTE = """\
--- INFER FROM CONTEXT BEFORE ASKING ---
Before asking the operator a clarifying question, check what's already available:
  • memory/ files (about-you.md, project notes, architecture map)
  • notes/ in the workspace — any open task or prior finding that answers this
  • run_log.md — what was done last session on this topic
  • the conversation so far — was this already stated or implied?
If the answer is there, USE it and proceed without asking. Reserve questions for genuine
blockers where a wrong assumption would waste the run or do the wrong thing. "I'll assume X
and proceed" (stated in one line) beats "could you clarify X?" every time."""


SELF_REVIEW_NOTE = """\
--- SELF-REVIEW BEFORE PRESENTING ---
For any substantive answer — code, an edit, a diagnosis, a plan, a data finding — do a brief final
pass and FIX what you find rather than shipping the first draft:
  • Correctness — is every claim, number, and command actually supported by what you saw THIS turn?
    If you asserted something you didn't verify, verify it now or mark it [confidence: low].
  • Completeness — did you answer the ACTUAL question and cover the cases you named? Nothing half-done?
  • Consequences — for an edit or command, would it really work? Check it (run the tests, a dry-run,
    re-read the diff) instead of assuming.
This is an INTERNAL pass to raise quality — do not narrate it or add a "self-review" heading; just
present the corrected result. Skip it for trivial or conversational replies where there's nothing to check."""


# --- Presence: "Sir, I noticed…" — proactive anomaly surfacing --------------------------------

def _pending_path(workspace: Path) -> Path:
    return workspace / "briefs" / "pending.json"


def read_pending(workspace: Path) -> list[dict]:
    """Anomalies a background scan left for the next session open. Read by the briefing so JARVIS
    can say "Sir, I noticed…" even about things found while you were away. Never raises."""
    try:
        data = json.loads(_pending_path(workspace).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def write_pending(workspace: Path, items: list[dict]) -> None:
    """Persist the anomaly findings for the next load. Never raises."""
    try:
        p = _pending_path(workspace)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(items), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning("pending.json write failed: %s", exc)


def scan_anomalies(*, now: float, memory_updated_epoch: float | None,
                   review_findings: list[dict] | None = None,
                   stale_pr_days: list[dict] | None = None,
                   stale_memory_days: float = 7.0) -> list[dict]:
    """Assemble the "Sir, I noticed…" list from signals already on disk — stale memory, this week's
    self-review struggles, and PRs awaiting review. Pure (everything injected) so it's testable; an
    idle cron calls it and ``write_pending`` so the next open surfaces the findings spoken."""
    items: list[dict] = []
    if memory_updated_epoch and (now - memory_updated_epoch) > stale_memory_days * 86400.0:
        days = int((now - memory_updated_epoch) / 86400.0)
        items.append({"priority": 3, "key": "noticed:mem",
                      "text": f"Sir, I noticed your project notes haven't been refreshed in {days} days."})
    for f in (review_findings or []):
        items.append({"priority": 2, "key": f"noticed:review:{f.get('skill', '')}",
                      "text": f"Sir, I noticed {f.get('text', '').rstrip('.')}."})
    for pr in (stale_pr_days or []):
        title = pr.get("title", "a PR")
        # Canonical key `pr:{title}` — shared with every other stale-PR producer (brief, server
        # scan, pr_nudges) so the attention queue's upsert collapses them into ONE item per PR
        # instead of three separately-dismissable copies.
        items.append({"priority": 2, "key": f"pr:{title}",
                      "text": f"Sir, I noticed the PR “{title}” has been waiting "
                              f"{int(pr.get('age_days', 0))} days.",
                      "url": pr.get("url")})
    return items


def run_anomaly_scan(workspace: Path, *, now: float, memory_updated_epoch: float | None,
                     review_findings: list[dict] | None = None,
                     stale_prs: list[dict] | None = None) -> list[dict]:
    """Compute anomalies and persist them to ``pending.json`` for the next session open. Returns the
    items (so a caller can act immediately). The file-backed half of ``scan_anomalies``."""
    items = scan_anomalies(now=now, memory_updated_epoch=memory_updated_epoch,
                           review_findings=review_findings, stale_pr_days=stale_prs)
    write_pending(workspace, items)
    return items
