"""HTTP/SSE bridge that puts the conversational REPL (``runner.chat``) behind a web UI.

This is the thin server the Next.js chat front-end (``web/``) talks to. It reuses the exact
same building blocks as the terminal REPL — the per-skill ``setup_for`` config, ``build_options``
(skill prompt + the mode-aware write gate), and a live ``ClaudeSDKClient`` held open across turns
so context is retained — and simply turns each streamed SDK message into a Server-Sent Event.

Endpoints:
  GET  /api/health              liveness + which skill/model is configured
  POST /api/chat                {message, session_id?} -> text/event-stream of chat events
  POST /api/reset               {session_id}           -> drop a session's context

Safety is unchanged from the REPL: every tool call still flows through the chosen profile's
``can_use_tool`` write gate, and read-only DB runs stay read-only at the engine (PGOPTIONS).
The web UI drives the personal ``assistant`` skill by default.

Run:  ./.venv/bin/uvicorn runner.server:app --port 8000
"""
from __future__ import annotations

import asyncio
import calendar
import itertools
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from .agent_runner import CostMeter, _model, _short, _tool_args, build_options
from .auth import _load_dotenv, resolve_auth

# Load .env BEFORE the module-level env-derived constants below (MODELS' Fable gate,
# skill keywords, …). The startup event re-runs resolve_auth() for credential selection, but
# by then module constants are already frozen — under launchd (plist env only) the
# JARVIS_ENABLE_FABLE flag in .env was invisible to the picker.
_load_dotenv()
from .chat import setup_for
from .profiles import get_profile

# --- logging ---------------------------------------------------------------------------------
# One named logger with timestamps so each request's lifecycle is visible in the bridge console:
# received → started → tool calls → done (cost/turns/duration) | error | timeout.
log = logging.getLogger("jarvis.bridge")
if not log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-5s jarvis.bridge | %(message)s", "%H:%M:%S"))
    log.addHandler(_h)
    log.setLevel(os.environ.get("JARVIS_LOG_LEVEL", "INFO").upper())
    log.propagate = False

_rid_seq = itertools.count(1)
# Emit a heartbeat event during idle gaps so the UI shows "working … Ns" (and frames keep
# flowing so a proxy can't silently buffer). Abort a turn that exceeds the hard timeout.
HEARTBEAT_SECS = float(os.environ.get("JARVIS_HEARTBEAT_SECS", "5"))
# IDLE (inactivity) timeout, NOT total wall-clock: a turn is aborted only after this many seconds
# with NO agent output (a hung/silent CLI). A long-but-active task streams tool events and so stays
# alive indefinitely — runaway COST is bounded separately by max_budget_usd. JARVIS_TURN_TIMEOUT is
# kept as a back-compat alias for the env-var name.
IDLE_TIMEOUT_SECS = float(os.environ.get("JARVIS_IDLE_TIMEOUT")
                          or os.environ.get("JARVIS_TURN_TIMEOUT", "300"))
from .skills_loader import (ensure_repo_checkout, load_local_skill, load_skill,
                            memory_summary, workspace_dir)

# ---------------------------------------------------------------------------
# Capability-upgrade signal protocol — [JARVIS:key=value] directives
# ---------------------------------------------------------------------------
# When I (the assistant) emit a [JARVIS:...] line at the end of a response, the
# server intercepts it, applies the change to the live session, and IMMEDIATELY
# continues the task in the SAME stream under the new capability — the operator
# never has to reply (or even notice) to unblock a switch. The UI receives a
# `capability_upgrade` SSE event purely for silent state sync (skill chip, unlock
# indicator); no chat-visible announcement is made.
#
# Supported directives:
#   [JARVIS:switch=<skill>]        switch to a different skill profile
#   [JARVIS:unlock]                enable write access (isolated clone for non-local skills)
#   [JARVIS:model=<model-id>]      swap the LLM (hot-swap for model-only, relaunch otherwise)
#   [JARVIS:effort=<low|med|high>] adjust reasoning depth
_JARVIS_DIRECTIVE_RE = re.compile(
    r'\[JARVIS:(?P<key>[a-zA-Z_]+)(?:=(?P<value>[^\]\s"]+))?'
    r'(?:\s+reason="(?P<reason>[^"]*)")?\]',
)


def _parse_jarvis_directives(text: str) -> dict:
    """Scan assistant response text for [JARVIS:key=value] capability-upgrade signals.

    Returns a dict of {key: value_or_True}, e.g.:
        {"switch": "repo-assistant", "model": "claude-opus-5"}
    Returns {} when no directives are found.
    """
    result: dict = {}
    for m in _JARVIS_DIRECTIVE_RE.finditer(text):
        key = m.group("key").lower()
        value: str | bool = m.group("value") or True
        result[key] = value
    return result


async def _apply_directives(sess: "WebSession", directives: dict, mode: str) -> None:
    """Apply parsed [JARVIS:...] directives to the live session (the in-stream
    continuation picks them up immediately — no operator turn required).

    Wraps ``WebSession.ensure()`` so model, effort, skill, and write-unlock changes all go
    through the same context-preserving path (hot-swap for model-only, resume for same-workdir
    changes, transcript re-hydration for cross-domain switches).
    """
    from .profiles import PROFILES

    new_skill = str(directives.get("switch", sess.skill))
    if new_skill not in PROFILES:
        log.warning("JARVIS directive: unknown skill %r — ignoring switch", new_skill)
        new_skill = sess.skill
    new_model: str | None = str(directives["model"]) if "model" in directives else sess.model
    new_effort: str | None = str(directives["effort"]) if "effort" in directives else sess.effort_override
    # An unlock directive comes from the MODEL'S OWN OUTPUT — which tool results (web pages,
    # fetched files) can shape. It must never self-grant the write posture the architecture
    # reserves for a deliberate operator action: honor it only when the standing autonomy
    # policy already allows writes for the target skill's blast radius (the same check the
    # autoroute path uses); otherwise ignore it and let the run continue read-only — the
    # permission gate's deny messages tell the operator how to unlock deliberately.
    new_unlock: bool = sess.writes_unlocked
    if "unlock" in directives and not new_unlock:
        from .autonomy import writes_allowed_for
        from .profiles import blast_radius
        w = writes_allowed_for(blast_radius(new_skill))
        if w["needs_unlock"] and w["decision"] == "allow":
            new_unlock = True
        else:
            log.warning("JARVIS directive: unlock requested by the model for %s but no standing "
                        "grant covers it — ignored (operator must unlock)", new_skill)
    try:
        await sess.ensure(new_skill, mode, new_model, writes_unlocked=new_unlock, effort=new_effort)
    except Exception as exc:  # noqa: BLE001 — log + leave session as-is; next turn will show the error
        log.error("JARVIS directive apply failed (%s): %s", directives, exc)

# The skills the UI can pick (slash-command or dropdown). The first is the auto-selected
# default — used whenever a request arrives without a (valid) skill. Mirrors the REPL's /skill.
SKILLS = [
    {
        "id": "assistant",
        "name": "Assistant",
        "desc": "Personal assistant — technical + non-technical help, web access, no DB/PRs.",
        "mode": "propose",
        "keywords": [
            "web search", "browse", "summarise", "summary", "explain",
            "draft email", "write", "general question", "translate",
            "remind", "personal task",
        ],
    },
    {
        "id": "repo-assistant",
        "name": "Repo assistant",
        "desc": "Investigate/review ANY registered project (read-only; reports to the workspace).",
        "mode": "propose",
        "keywords": [
            "repo", "project", "review pr", "investigate repo", "codebase",
            "estate", "audit project", "check project", "look at the repo",
        ],
    },
    {
        "id": "repo-engineer",
        "name": "Repo engineer",
        "desc": "Make a change in ANY registered project and open a PR (isolated clone; PR is the gate).",
        "mode": "propose",
        "keywords": [
            "fix in repo", "change in project", "patch", "raise pr", "open pr in",
            "implement in", "refactor in", "apply fix", "estate pr",
        ],
    },
    {
        "id": "skill-builder",
        "name": "Skill builder",
        "desc": "Teach Jarvis a new skill by talking to it — drafts a SKILL.md + Profile for review.",
        "mode": "propose",
        "keywords": [
            "teach jarvis", "new skill", "build skill", "create skill",
            "skill profile", "skill.md", "jarvis skill", "draft skill",
            "add capability", "train jarvis",
        ],
    },
    {
        "id": "mac-control",
        "name": "Mac control",
        "desc": "Control this Mac — open apps/files, play music, run Shortcuts, automate apps. Destructive commands gated.",
        "mode": "propose",
        "keywords": [
            "open app", "open file", "play music", "spotify", "apple music",
            "run shortcut", "shortcuts", "screenshot", "type text", "click",
            "launch", "close app", "volume", "brightness",
            "notifications", "do not disturb", "finder",
        ],
    },
    {
        "id": "jira-triage",
        "name": "Jira triage",
        "desc": "Triage, label, prioritise and update Jira tickets; link duplicates; post comments.",
        "mode": "propose",
        "keywords": [
            "jira", "jira ticket", "jira issue", "triage ticket", "triage issue",
            "label ticket", "prioritise ticket", "prioritize ticket",
            "assign ticket", "update ticket", "link duplicate", "mark duplicate",
            "close ticket", "resolve ticket", "jira comment",
            "sprint planning", "backlog", "epic", "story points",
        ],
    },
    {
        "id": "review-pr",
        "name": "Review PR",
        "desc": "Review any GitHub PR for bugs and quality issues; report in chat or post inline comments with --comment.",
        "mode": "propose",
        "keywords": [
            "review pr", "review pull request", "code review", "pr review",
            "review #", "check pr", "look at pr", "pr comments", "pr feedback",
            "review changes", "diff review", "pr diff",
        ],
    },
]
SKILLS_BY_ID = {s["id"]: s for s in SKILLS}
DEFAULT_SKILL = os.environ.get("JARVIS_WEB_SKILL", SKILLS[0]["id"])

# Models the UI can switch between (the `/` palette / model picker). Default is the bridge's
# configured model (_model(), i.e. JARVIS_MODEL or the Sonnet default).
# Current generation first (verified available on this subscription), previous gen kept for
# continuity. Sonnet 5 is the default: same tier as Sonnet 4.6 at the same list price, newer.
MODELS = [
    {"id": "auto", "name": "Auto", "desc": "Jarvis picks the right brain per task (Haiku/Sonnet/Opus)"},
    {"id": "claude-sonnet-5", "name": "Sonnet 5", "desc": "Balanced ($3/$15 per MTok)"},
    {"id": "claude-opus-5", "name": "Opus 5", "desc": "Max capability ($5/$25 per MTok)"},
    {"id": "claude-haiku-4-5", "name": "Haiku 4.5", "desc": "Fastest, cheapest ($1/$5 per MTok)"},
    {"id": "claude-sonnet-4-6", "name": "Sonnet 4.6", "desc": "Previous gen — balanced"},
    {"id": "claude-opus-4-8", "name": "Opus 4.8", "desc": "Previous gen — max capability"},
]
# Fable 5 is the most capable model but also the priciest ($10/$50 per MTok, 2× Opus 5) and has
# a different API surface (thinking always-on, `refusal` stop reason, 30-day retention required
# — no ZDR). Off by default so it isn't a casual expensive click; opt in with JARVIS_ENABLE_FABLE.
if os.environ.get("JARVIS_ENABLE_FABLE", "").strip().lower() in {"1", "on", "true", "yes"}:
    MODELS.insert(3,
        {"id": "claude-fable-5", "name": "Fable 5", "desc": "Deepest reasoning ($10/$50 per MTok)"})
MODEL_IDS = {m["id"] for m in MODELS}

# Client / project names the intelligence layer should recognize in prompts (comma-separated
# env, e.g. "acme,globex"). Purely optional — empty means no client tagging.
CLIENT_TAGS = [t.strip() for t in os.environ.get("JARVIS_CLIENT_TAGS", "").split(",") if t.strip()]


def skill_repo(skill: str) -> str:
    """The repo a skill targets, for cross-project tagging — its Profile ``repo`` or the
    default repo. Best-effort: unknown skills fall back to the default."""
    try:
        from .profiles import get_profile
        return get_profile(skill).repo or "default"
    except Exception:  # noqa: BLE001
        return "default"


def known_repos() -> list[str]:
    """Every distinct repo across the skill registry — the estate JARVIS reasons over."""
    from .profiles import PROFILES
    repos = {(p.repo or "default") for p in PROFILES.values()}
    return sorted(repos)


def _resolve_skill(skill: str | None) -> dict:
    """Map a requested skill id to its config, falling back to the default (auto-select)."""
    return SKILLS_BY_ID.get(skill or "", SKILLS_BY_ID[DEFAULT_SKILL])


async def autoroute(message: str, current_skill: str, *, target: str = "*") -> dict:
    """Jarvis owns the skill switcher: pick the skill for this turn and decide its write posture.

    Pipeline: graph hint (a client's recent unresolved issue) → keyword picker with a confidence
    margin. When that heuristic is **not** confident, hand the task to a fast model that reads it
    and disambiguates (``llm_router.llm_pick``); the LLM call is skipped on clear cases (free,
    instant) and falls back to the heuristic on any failure. Then resolve the chosen skill's write
    posture against the standing autonomy policy ("all permissions given" or ask-each-time):

      * ``unlock``   — True when the skill needs a write unlock *and* the policy already allows it.
      * ``mode``     — ``apply`` only for a demo-DB writer that's been granted; else ``propose``.
      * ``approval`` — set when the skill wants to write but no standing grant covers it; the turn
                       runs read-only and the server surfaces this so the operator can grant + retry.

    Returns the picker decision augmented with ``mode``, ``unlock``, ``writes`` and ``approval``.
    """
    from .autonomy import writes_allowed_for
    from .intel import route_with_graph
    from .knowledge_graph import load_graph
    from .profiles import blast_radius
    from .router import pick_skill

    graph_hint = route_with_graph(message, SKILLS, load_graph(), [])
    pick = pick_skill(message, SKILLS, current=current_skill, default=DEFAULT_SKILL,
                      graph_hint=graph_hint)
    # Heuristic unsure (no clear keyword winner, no graph hint) → let the model read the task.
    if pick["confidence"] != "high":
        from .llm_router import llm_pick
        if llm := await llm_pick(message, SKILLS, current=current_skill, default=DEFAULT_SKILL):
            pick = llm
    chosen = pick["skill"] or current_skill or DEFAULT_SKILL

    w = writes_allowed_for(blast_radius(chosen), target=target)
    allow_write = w["needs_unlock"] and w["decision"] == "allow"
    unlock = bool(allow_write)
    # Only a granted demo-DB writer escalates to apply; everything else proposes.
    mode = "apply" if (w["action_class"] == "demo_write" and allow_write) else \
        SKILLS_BY_ID.get(chosen, {}).get("mode", "propose")
    approval = None
    if w["needs_unlock"] and w["decision"] == "ask":
        approval = {"action_class": w["action_class"], "target": target,
                    "message": f"“{pick['name']}” needs permission to "
                               f"{'open a pull request' if w['action_class'] == 'open_pr' else 'write to the demo database'}. "
                               f"Running read-only for now — grant ‘all permissions’ (or re-send "
                               f"with unlock) and I'll complete it."}
    return {**pick, "skill": chosen, "mode": mode, "unlock": unlock,
            "writes": w, "approval": approval}


def _resolve_model(model: str | None) -> str | None:
    """A requested model id if it's one we offer, else None (→ the bridge default).
    "auto" is a picker entry, not a model — it must never reach the SDK (the chat path
    replaces it via the router before resolution; anywhere else it means default)."""
    return model if model in MODEL_IDS and model != "auto" else None


def _is_exhaustion(done: dict) -> bool:
    """True when a turn ended because it hit a run governor (cost budget or turn cap), as opposed to
    a genuine error. The SDK reports these as ``error_max_budget_usd`` / ``error_max_turns``."""
    sub = (done.get("subtype") or "").lower()
    return bool(done.get("is_error")) and ("budget" in sub or "max_turn" in sub)


def _exhaustion_note(done: dict, skill: str) -> str:
    """A graceful, actionable message for a governor cut — so it reads as 'reached a limit, here's
    where it stopped' rather than a bare error. The partial output already streamed stays visible."""
    sub = (done.get("subtype") or "").lower()
    if "budget" in sub:
        from .agent_runner import resolve_budget
        amt = resolve_budget(get_profile(skill))
        cap = f"${amt:.2f}" if isinstance(amt, (int, float)) else "the cost cap"
        return (f"I reached this run's cost ceiling ({cap}) and stopped here. The findings above are "
                "what I gathered so far — say “continue” to resume, or raise JARVIS_MAX_USD.")
    return ("I reached this run's step limit and stopped here. The findings above are what I gathered "
            "so far — say “continue” to resume.")


def _sse(event: dict) -> str:
    """Encode one event as an SSE ``data:`` frame."""
    return f"data: {json.dumps(event)}\n\n"


def _gh_open_prs() -> list[dict]:
    """Best-effort list of open PRs via the `gh` CLI for the morning briefing. Returns [] on any
    failure (no gh, no auth, not a repo, timeout) — the briefing degrades gracefully without it.

    Runs with an explicit cwd (the default repo working copy when configured, else this repo) —
    without one, `gh` queried whatever directory the bridge PROCESS was started in, which under
    launchd is `/` or `~`, so the deployed layout silently reported no PRs at all."""
    import subprocess

    from .skills_loader import _REPO_ROOT, default_repo_local
    cwd = default_repo_local() or str(_REPO_ROOT)
    try:
        out = subprocess.run(
            ["gh", "pr", "list", "--state", "open", "--limit", "20",
             "--json", "title,url,createdAt"],
            capture_output=True, text=True, timeout=6, cwd=cwd,
        )
        if out.returncode != 0:
            return []
        rows = json.loads(out.stdout or "[]")
    except Exception:  # noqa: BLE001 - gh missing / not authed / not a repo / timeout
        return []
    now = time.time()
    prs: list[dict] = []
    for r in rows:
        created = r.get("createdAt", "")
        age_days = 0.0
        try:
            # createdAt is ISO-8601 UTC, e.g. 2026-06-20T10:00:00Z — timegm, not mktime:
            # mktime reads the struct as LOCAL time, skewing ages by the UTC offset.
            ts = calendar.timegm(time.strptime(created, "%Y-%m-%dT%H:%M:%SZ"))
            age_days = max(0.0, (now - ts) / 86400.0)
        except Exception:  # noqa: BLE001
            pass
        prs.append({"title": r.get("title", "untitled"), "url": r.get("url"), "age_days": age_days})
    return prs


# Background tasks (LLM run-log upgrades) — held so the event loop doesn't GC them mid-flight.
_BG_TASKS: set = set()


def _schedule_runlog_upgrade(entry: str, prompt: str, response: str) -> None:
    """After a turn, upgrade its run-log line to a model-written summary IN THE BACKGROUND, so the
    LLM call never adds latency to the turn. Default on; ``JARVIS_RUNLOG_SUMMARY=off`` disables it.
    No-op without auth. The line was already written with the free deterministic summary."""
    if not entry or os.environ.get("JARVIS_RUNLOG_SUMMARY", "on").strip().lower() in (
            "0", "off", "false", "no"):
        return
    from .llm import available
    if not available():
        return

    async def _job():
        from .run_log import llm_summarize, replace_entry, swap_summary
        better = await llm_summarize(prompt, response)
        if better:
            replace_entry(entry, swap_summary(entry, better))

    task = asyncio.create_task(_job())
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


async def run_scan_once() -> list[dict]:
    """The intelligence pass — gather EVERYTHING worth the operator's attention and push it
    to the attention queue (the one store the brief reads). Runs as a recurring scheduler
    system task (first firing at boot) and via POST /api/scan.

    This is deliberately where the slow parts live — `gh pr list`, CloudWatch, the
    knowledge-graph walks, the bounded autonomous Haiku turn — so opening the UI never
    pays for them. Returns the items pushed, so the scan task can keep the actual findings
    on its record (the brief is report-once; a missed brief must not lose them).
    """
    from . import attention, self_improve
    from .analytics import cross_domain_summary, weekly_review
    from .audit import tail as _atail
    from .autonomy import promotion_candidates
    from .integrations import cloudwatch_alerts, intruder_alerts, pr_nudges, upcoming_events
    from .intel import cross_project_patterns, knowledge_gaps, run_anomaly_scan
    from .knowledge_graph import load_graph
    from .recommendations import suppressor
    from .skills_loader import memory_summary, workspace_dir
    ws = workspace_dir()
    now = time.time()
    items: list[dict] = []

    # Anomalies: disk scan (stale memory / struggling skills / stale PRs). The stale-PR items
    # come out of the anomaly scan under the canonical `pr:{title}` key — no separate loop here,
    # so one PR is one queue item (pr_nudges below upgrades it in place when a nudge applies).
    prs = await asyncio.to_thread(_gh_open_prs)
    stale = [p for p in prs if p.get("age_days", 0) >= 3]
    items += run_anomaly_scan(ws, now=now,
                              memory_updated_epoch=memory_summary().get("updated_epoch"),
                              review_findings=weekly_review(now), stale_prs=stale)
    # External awareness (each returns [] without its service/config).
    for a in await asyncio.to_thread(intruder_alerts):
        items.append({"priority": 1, "key": f"intruder:{a['ip']}",
                      "text": f"Sir, {a['count']} failed login attempts from {a['ip']} recently."})
    for a in await asyncio.to_thread(cloudwatch_alerts):
        items.append({"priority": 1, "key": f"cw:{a['lambda']}",
                      "text": f"{a['lambda']} has a {a['error_rate']:.0%} error rate — worth investigating."})
    events = await asyncio.to_thread(upcoming_events)
    for e in events:
        when = "today" if e["in_days"] < 1 else f"in {round(e['in_days'])} days"
        items.append({"priority": 4, "key": f"cal:{e['summary']}",
                      "text": f"Upcoming: {e['summary']} ({when})."})
    # Calendar pre-flight: an imminent event naming a known client/project gets a read-only
    # health-check task queued for the night before — findings land in the brief BEFORE the
    # room, not after. One task per event ever (preflight.json ledger).
    from .estate import load_registry
    from .preflight import ensure_tasks as preflight_ensure
    known = [p["name"] for p in load_registry()]
    for pt in preflight_ensure(ws, events, known, now=now):
        items.append({"priority": 2, "key": f"pfq:{pt['id']}",
                      "text": f"Sir, I've queued a pre-flight check ahead of your upcoming "
                              f"event: “{pt['prompt'][15:75]}…”"})
    for n in pr_nudges(prs):
        # Same canonical key as the anomaly item — the actionable nudge upserts over it.
        items.append({"priority": 2, "key": f"pr:{n['title']}", "text": n["text"],
                      "url": n.get("url"), "label": "Nudge",
                      "action": f"Post a polite review reminder for the PR “{n['title']}”."})
    # Cross-project awareness: the knowledge graph + per-domain activity summary.
    g = load_graph()
    for p in cross_project_patterns(g)[:2]:
        items.append({"priority": 3, "key": f"cross:{p.get('entity') or p.get('pattern')}",
                      "text": p["text"]})
    for gap in knowledge_gaps(g, known_repos())[:1]:
        items.append({"priority": 3, "key": f"gap:{gap['repo']}", "text": gap["text"],
                      "skill": "assistant",
                      "action": f"Give me a short walkthrough of {gap['repo']} so I can help better."})
    items += cross_domain_summary(now=now, entries=_atail(500))
    # Self-reflection (cadence-gated inside) + earned-autonomy promotions.
    items += self_improve.brief_items(now=now, workspace=ws, skills=SKILLS,
                                      entries=_atail(200), suppress=suppressor())
    # Judgment-shadowing promotions: measured agreement has earned the conversation.
    from .shadow import promotion_offers
    items += promotion_offers(ws)
    for c in promotion_candidates(_atail(300))[:1]:
        items.append({"priority": 2, "key": f"earned:{c['action_class']}",
                      "text": "Sir, " + c["text"], "promote": c["action_class"]})
    # Autonomous investigation: a bounded headless Haiku turn over the run log + recent
    # errors surfaces findings the disk scan can't see. JARVIS_AUTO_RUN=off disables.
    if os.environ.get("JARVIS_AUTO_RUN", "on").lower() not in ("0", "off", "false", "no"):
        try:
            from .autonomous_runner import autonomous_run, build_auto_task
            auto_items = await autonomous_run(ws, build_auto_task(ws, _atail(100)))
            if auto_items:
                items += auto_items
                log.info("autonomous run: +%d findings", len(auto_items))
        except Exception as exc:  # noqa: BLE001 — autonomous failure must not kill the scan
            log.warning("autonomous run skipped: %s", exc)

    attention.push(ws, items, now=now)
    return items


# Attached files are written to a per-session temp dir so the agent can Read them / pass their
# path to a script (e.g. profile_api_source.py --file <path>). Cleaned up on /api/reset.
UPLOAD_BASE = Path(tempfile.gettempdir()) / "jarvis-uploads"
MAX_UPLOAD_BYTES = 10_000_000
MAX_UPLOAD_FILES = 10


def _upload_dir(session_id: str) -> Path:
    return UPLOAD_BASE / (re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:64] or "default")


def _pdf_to_text(path: Path) -> str:
    """Extract text from a PDF (API docs etc.); '' if pypdf is missing or it fails."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        return "\n\n".join((pg.extract_text() or "") for pg in reader.pages).strip()
    except Exception:  # noqa: BLE001
        return ""


def _persist_uploads(session_id: str, files: list) -> list[str]:
    """Write attached files to the session dir; return the paths to hand the agent.

    Text files ({encoding:'text'}) are written as-is. Binary files ({encoding:'base64'}, e.g.
    PDFs) are decoded and written; for PDFs we also extract the text to a sibling .txt and point
    the agent at that (the readable form). Filenames are basename-sanitized.
    """
    out: list[str] = []
    d = _upload_dir(session_id)
    d.mkdir(parents=True, exist_ok=True)
    for f in (files or [])[:MAX_UPLOAD_FILES]:
        content = f.get("content")
        if not isinstance(content, str):
            continue
        name = os.path.basename(str(f.get("name") or "file")).strip()[:128] or "file"
        path = d / name
        try:
            if f.get("encoding") == "base64":
                import base64
                path.write_bytes(base64.b64decode(content)[:MAX_UPLOAD_BYTES])
                if name.lower().endswith(".pdf"):
                    text = _pdf_to_text(path)
                    if text:
                        (d / (name + ".txt")).write_text(text[:MAX_UPLOAD_BYTES], encoding="utf-8")
                        out.append(str(d / (name + ".txt")))  # readable extraction first
                out.append(str(path))                          # plus the original (Read can open PDFs)
            else:
                path.write_text(content[:MAX_UPLOAD_BYTES], encoding="utf-8")
                out.append(str(path))
        except (OSError, ValueError):
            pass
    return out


def _events_from(message, meter: CostMeter):
    """Translate one streamed SDK message into zero or more UI events.

    Text and thinking stream as deltas off ``StreamEvent`` (token-by-token, like claude.ai);
    tool calls/results and the final cost line come off the assembled messages. Text/thinking
    blocks on the assembled ``AssistantMessage`` are skipped — they're already streamed.
    """
    from claude_agent_sdk import (
        AssistantMessage,
        ResultMessage,
        StreamEvent,
        ToolResultBlock,
        ToolUseBlock,
        UserMessage,
    )

    if isinstance(message, StreamEvent):
        ev = message.event or {}
        kind = ev.get("type")
        if kind == "content_block_start":
            block = ev.get("content_block") or {}
            if block.get("type") in ("text", "thinking"):
                yield {"type": "block_start", "index": ev.get("index"), "block": block["type"]}
        elif kind == "content_block_delta":
            delta = ev.get("delta") or {}
            if delta.get("type") == "text_delta":
                yield {"type": "text", "index": ev.get("index"), "delta": delta.get("text", "")}
            elif delta.get("type") == "thinking_delta":
                yield {"type": "thinking", "index": ev.get("index"), "delta": delta.get("thinking", "")}
        return

    if isinstance(message, AssistantMessage):
        for block in message.content:
            if isinstance(block, ToolUseBlock):
                yield {
                    "type": "tool_use",
                    "id": block.id,
                    "name": block.name,
                    "summary": _tool_args(block),
                    "input": block.input or {},
                }
        return

    if isinstance(message, UserMessage):
        content = message.content if isinstance(message.content, list) else []
        for block in content:
            if isinstance(block, ToolResultBlock):
                body = block.content
                if isinstance(body, list):
                    body = " ".join(p.get("text", "") for p in body if isinstance(p, dict))
                yield {
                    "type": "tool_result",
                    "tool_id": block.tool_use_id,
                    "ok": not block.is_error,
                    "text": _short(body or "(no output)", 4000),
                }
        return

    if isinstance(message, ResultMessage):
        turn = message.total_cost_usd or 0.0
        meter.session_usd += turn
        meter.turns += 1
        u = message.usage or {}
        tin = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
               + u.get("cache_creation_input_tokens", 0))
        tout = u.get("output_tokens", 0)
        yield {
            "type": "done",
            "subtype": message.subtype,
            "is_error": bool(message.is_error),
            "cost": turn,
            "session_cost": round(meter.session_usd, 4),
            "turns": meter.turns,
            "in_tokens": tin,
            "out_tokens": tout,
        }


async def _observe(events, *, rid: str, label: str, idle: float = IDLE_TIMEOUT_SECS):
    """Wrap an event async-iterator with heartbeat + hard timeout + lifecycle logging.

    - Emits a ``heartbeat`` event every HEARTBEAT_SECS of silence so the UI shows "working … Ns"
      and frames keep flowing (a buffering proxy can't then sit on a silent stream).
    - Aborts a turn only after IDLE_TIMEOUT_SECS with NO agent output (a hung/silent CLI), emitting
      an ``error`` event. Active long-running turns keep the connection alive — every real event
      resets the idle clock; runaway cost is bounded by max_budget_usd, not by this timeout.
    - Logs tool calls, the final ``done``, errors, and total duration — so the console makes it
      obvious whether a request is running, finished, errored, or stalled.
    """
    queue: asyncio.Queue = asyncio.Queue()
    SENTINEL = object()

    async def _pump():
        try:
            async for ev in events:
                await queue.put(ev)
        except Exception as exc:  # noqa: BLE001 - surfaced to the client + logged
            log.exception("[%s] %s producer crashed", rid, label)
            await queue.put({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        finally:
            await queue.put(SENTINEL)

    task = asyncio.create_task(_pump())
    start = time.monotonic()
    last_activity = start
    n = 0
    try:
        while True:
            remaining = idle - (time.monotonic() - last_activity)
            if remaining <= 0:
                idle = time.monotonic() - last_activity
                log.warning("[%s] %s STALLED: no output for %.1fs (%d events, %.1fs total)",
                            rid, label, idle, n, time.monotonic() - start)
                yield {"type": "error", "message": f"stalled — no agent output for {int(idle)}s"}
                return
            try:
                item = await asyncio.wait_for(queue.get(), timeout=min(HEARTBEAT_SECS, remaining))
            except asyncio.TimeoutError:
                yield {"type": "heartbeat", "elapsed": round(time.monotonic() - start, 1)}
                continue
            last_activity = time.monotonic()   # real agent event → reset the idle clock
            if item is SENTINEL:
                log.info("[%s] %s COMPLETE in %.1fs (%d events)", rid, label, time.monotonic() - start, n)
                return
            n += 1
            kind = item.get("type")
            if kind == "tool_use":
                log.info("[%s]   tool ▸ %s  %s", rid, item.get("name"), (item.get("summary") or "")[:90])
            elif kind == "tool_result" and not item.get("ok"):
                log.warning("[%s]   tool ✗ %s", rid, (item.get("text") or "")[:120])
            elif kind == "done":
                log.info("[%s] %s done: %s · cost $%.4f · turns %s · %d/%d tok",
                         rid, label, item.get("subtype"), item.get("cost", 0), item.get("turns"),
                         item.get("in_tokens", 0), item.get("out_tokens", 0))
            elif kind == "error":
                log.error("[%s] %s ERROR: %s", rid, label, item.get("message"))
            elif kind == "saved":
                log.info("[%s] %s saved: pr_url=%s", rid, label, item.get("pr_url"))
            yield item
    finally:
        if not task.done():
            task.cancel()


@dataclass
class WebSession:
    """One live ClaudeSDKClient bound to a skill profile + write gate, plus a running cost meter."""

    skill: str
    mode: str
    checkout: object
    write_root: object = None        # the dir this session's writes actually land in (from setup)
    model: str | None = None         # None → the bridge default (_model())
    writes_unlocked: bool = False    # operator explicitly enabled create/modify/add this session
    meter: CostMeter = field(default_factory=CostMeter)
    effort: str | None = None            # the effort actually in force (override or per-skill default)
    effort_override: str | None = None   # per-request operator choice (low/medium/high); None → skill default
    _client: object = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # A stable SDK session id we own, so a relaunch can `resume` the same conversation instead of
    # starting over. Claude Code scopes its session store by cwd, so resume only finds the
    # conversation when the working dir is unchanged — see `_launch`.
    _sid: str = field(default_factory=lambda: str(uuid.uuid4()))
    _launched_cwd: str | None = None     # cwd the live CLI subprocess was launched under
    _reset_reason: str | None = None     # set when a relaunch could NOT carry context; drained by the caller

    async def ensure(self, skill: str, mode: str, model: str | None, writes_unlocked: bool = False,
                     effort: str | None = None):
        """Apply a mid-session change *in place*, preserving the conversation wherever the SDK allows.

          • nothing changed              → no-op.
          • only the model changed       → live ``set_model()``; the conversation continues untouched.
          • effort / mode / a skill that keeps the same working dir → relaunch the CLI but ``resume``
            the same SDK session id, so the full conversation carries over.
          • a change that moves the working dir (cross-domain skill, unlock-into-a-clone) → a fresh
            session is unavoidable (the session store is cwd-scoped); we record ``_reset_reason`` so
            the caller can re-hydrate prior turns from the transcript and tell the operator.

        The running cost meter survives all of the above."""
        if (self._client is not None and self.skill == skill and self.mode == mode
                and self.model == model and self.writes_unlocked == writes_unlocked
                and self.effort_override == effort):
            return
        # Model-only change: hot-swap on the live client — no relaunch, conversation untouched.
        if (self._client is not None and self.skill == skill and self.mode == mode
                and self.writes_unlocked == writes_unlocked and self.effort_override == effort):
            self.model = model
            await self._client.set_model(model)
            return
        # Everything else needs a CLI relaunch (cwd / system-prompt / effort / env are launch-time).
        self.skill, self.mode, self.model, self.writes_unlocked = skill, mode, model, writes_unlocked
        self.effort_override = effort
        await self._relaunch(prefer_resume=True)

    def consume_reset(self) -> str | None:
        """Return-and-clear the reason the last relaunch dropped context (or None). The chat
        endpoint uses this to hydrate the transcript and emit a `session_reset` notice."""
        reason, self._reset_reason = self._reset_reason, None
        return reason

    async def connect(self):
        """Initial launch (startup / after a hard reset). Always a fresh session under our sid."""
        await self._relaunch(prefer_resume=False)

    def _compute_launch(self):
        """Resolve (profile, skill_ctx, setup) for the current skill/mode/unlock. Pure except that
        an unlocked repo skill clones an isolated work-tree here (so call it once per relaunch)."""
        profile = get_profile(self.skill)
        # Local (personal) skills work in the workspace, not a repo clone — and clone the
        # default repo lazily so the assistant serves even with no default repo configured.
        if profile.local_skill:
            checkout = workspace_dir()
            skill_ctx = load_local_skill(profile, checkout)
        else:
            checkout = self.checkout or ensure_repo_checkout(profile)
            skill_ctx = load_skill(profile, checkout)
        setup = setup_for(self.skill, checkout, self.mode, self.writes_unlocked)
        return profile, skill_ctx, setup

    async def _relaunch(self, *, prefer_resume: bool):
        """Tear down the live client and start a new one. Resumes the same conversation when the
        working dir is unchanged; otherwise starts fresh and flags the dropped context."""
        prev_cwd = self._launched_cwd
        await self.close()
        profile, skill_ctx, setup = self._compute_launch()
        cwd = str(setup.cwd)
        want_resume = prefer_resume and prev_cwd is not None and cwd == prev_cwd
        if want_resume:
            try:
                await self._launch(profile, skill_ctx, setup, resume=True)
                return
            except Exception:
                # The store had no conversation for our sid (e.g. it was never flushed, or a prior
                # connect was poisoned). Fall back to a clean session rather than a dead client.
                await self.close()
                self._reset_reason = "resume-failed"
        elif prev_cwd is not None:
            # We had a live conversation but the working dir moved — resume can't find it.
            self._reset_reason = "workdir-change"
        if self._reset_reason is not None:
            self._sid = str(uuid.uuid4())            # never reuse a sid we couldn't resume
        await self._launch(profile, skill_ctx, setup, resume=False)

    async def _launch(self, profile, skill_ctx, setup, *, resume: bool):
        from claude_agent_sdk import ClaudeSDKClient

        # Per-request effort overrides the skill default when the operator picked one.
        self.effort = self.effort_override or setup.effort
        # Seasonal / time-aware personality: a short directive for the current local time/day.
        from .brief import time_context
        from .intel import CONTEXT_FIRST_NOTE, NEXT_STEP_NOTE, QUESTION_NOTE, SELF_REVIEW_NOTE
        lt = time.localtime()
        tnote = time_context(lt.tm_hour, lt.tm_wday)
        # Reactive next-step + stop-and-ask-on-ambiguity (interactive questions, T1 prompt half) +
        # a final self-review pass (do the work, then critique/correct it before the operator sees it).
        system_extra = (setup.system_note + (f"\n\n{tnote}" if tnote else "")
                        + "\n\n" + CONTEXT_FIRST_NOTE
                        + "\n\n" + SELF_REVIEW_NOTE
                        + "\n\n" + NEXT_STEP_NOTE
                        + "\n\n" + QUESTION_NOTE)
        options = build_options(
            profile=profile, skill_ctx=skill_ctx, cwd=setup.cwd, mode=self.mode,
            allowed_tools=setup.allowed_tools, system_extra=system_extra,
            write_root=setup.write_root, env=setup.env, effort=self.effort, model=self.model,
            writes_unlocked=self.writes_unlocked, add_dirs=setup.add_dirs,
            mcp_servers=setup.mcp_servers,
        )
        options.include_partial_messages = True  # token-level streaming for the UI
        # Carry the conversation across the relaunch (resume) or start it under our own id so a
        # later relaunch can resume it (fresh). Both keep the sid stable for resume eligibility.
        if resume:
            options.resume = self._sid
        else:
            options.session_id = self._sid
        self._client = ClaudeSDKClient(options=options)
        try:
            await self._client.connect()
        except Exception:
            # Don't leave a half-initialized client. connect() assigns self._client *before* the
            # transport is live, and ensure() treats any non-None client as healthy (early-return).
            # Null it on failure so the next ensure()/ask() rebuilds instead of reusing a poisoned,
            # never-connected client (e.g. after a "working directory does not exist" crash).
            self._client = None
            raise
        self._launched_cwd = str(setup.cwd)
        self.write_root = setup.write_root  # the concurrency lock must key on where writes LAND

    async def ask(self, text: str):
        """Stream UI events for one user turn. Serialized per session via the lock.

        Self-heals a dropped connection: if the CLI subprocess died between turns, query() raises
        a connection/process error — rebuild the client once and retry. The retry wraps only
        query() (before any event is streamed), so a mid-stream failure surfaces normally and a
        partial turn is never double-emitted.
        """
        from claude_agent_sdk import CLIConnectionError, ProcessError

        async with self._lock:
            try:
                if self._client is None:        # session was reset/poisoned — rebuild first
                    await self._relaunch(prefer_resume=True)
                await self._client.query(text)
            except (CLIConnectionError, ProcessError):
                # The CLI subprocess died mid-session — relaunch and resume so the operator keeps
                # the conversation across the hiccup (falls back to a fresh session if unresumable).
                await self._relaunch(prefer_resume=True)
                await self._client.query(text)
            async for message in self._client.receive_response():
                for event in _events_from(message, self.meter):
                    yield event

    async def close(self):
        if self._client is not None:
            await self._client.disconnect()
            self._client = None


# --- app -------------------------------------------------------------------------------------

def create_app():
    app = FastAPI(title="jarvis chat bridge")
    # CORS is pinned to the known UI origins — NEVER "*". The bridge binds localhost with no
    # request auth, so a wildcard let any web page open in the operator's browser drive the
    # whole API cross-origin (read memory/recall, spend tokens via /api/chat, queue tasks).
    # Same-origin traffic (the bridge serving web/out on :8000, the desktop shell) needs no
    # CORS at all; the list only exists for the dev server. Extend via JARVIS_CORS_ORIGINS.
    _extra = [o.strip() for o in os.environ.get("JARVIS_CORS_ORIGINS", "").split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3100", "http://127.0.0.1:3100",
                       "http://localhost:3000", "http://127.0.0.1:3000", *_extra],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    state: dict[str, object] = {"checkout": None, "sessions": {}}

    @app.on_event("startup")
    async def _startup():
        resolve_auth()                                  # loads .env, picks the one credential
        # Clone the default repo for repo-targeting skills, but tolerate its absence: a box
        # that only serves the personal `assistant` skill needs no repo access. Repo skills
        # then clone lazily on first use (WebSession.connect).
        try:
            state["checkout"] = ensure_repo_checkout()
        except Exception as exc:                         # noqa: BLE001 — log and degrade gracefully
            state["checkout"] = None
            log.warning("default repo checkout unavailable (%s) — repo skills will clone on first "
                        "use; the assistant skill works without it", exc)
        # Durable memory: pull from S3 on boot (no-op without JARVIS_MEMORY_BUCKET / aws CLI).
        from .s3_memory import pull as _s3_pull
        if await asyncio.to_thread(_s3_pull):
            log.info("memory pulled from S3")
        # Unattended work: ONE background execution path — the job scheduler polls the task
        # ledger and runs due tasks headlessly (overnight jobs, the nightly estate sweep, and
        # the periodic anomaly scan, which used to be its own loop here). JARVIS_JOBS=off
        # disables; the scan cadence stays on JARVIS_SCAN_INTERVAL_H (0 = off).
        from .scheduler import enabled as _jobs_on, scheduler_loop
        if _jobs_on():
            from .skills_loader import workspace_dir as _ws
            state["jobs_task"] = asyncio.create_task(scheduler_loop(_ws()))
        log.info("bridge ready · model=%s · default skill=%s · checkout=%s · idle-timeout=%ss",
                 _model(), DEFAULT_SKILL, state["checkout"], int(IDLE_TIMEOUT_SECS))

    async def _get_session(session_id: str, skill: str | None, model: str | None,
                           unlock: bool = False, effort: str | None = None,
                           mode: str | None = None) -> WebSession:
        """Fetch-or-create a session, then ensure it's on the requested skill/model/unlock/effort
        (auto-selecting the defaults when none/unknown is given). ``mode`` overrides the skill's
        default mode — the autonomous router uses it to run a granted demo writer in ``apply``."""
        cfg = _resolve_skill(skill)
        mdl = _resolve_model(model)
        eff = effort if effort in ("low", "medium", "high") else None
        run_mode = mode or cfg["mode"]
        sessions: dict[str, WebSession] = state["sessions"]  # type: ignore[assignment]
        sess = sessions.get(session_id)
        if sess is None:
            sess = WebSession(skill=cfg["id"], mode=run_mode, checkout=state["checkout"],
                              model=mdl, writes_unlocked=unlock)
            sessions[session_id] = sess
        await sess.ensure(cfg["id"], run_mode, mdl, writes_unlocked=unlock, effort=eff)
        return sess

    @app.get("/api/health")
    async def health():
        return {"ok": True, "skill": DEFAULT_SKILL, "model": _model(),
                "skills": SKILLS, "default": DEFAULT_SKILL,
                "models": MODELS, "default_model": "auto",
                "memory": memory_summary()}  # {files, updated_epoch} — fuels the UI boot sequence

    @app.post("/api/dna/accept")
    async def dna_accept(req: Request):
        """Accept drifted tools into a skill's DNA baseline (the drift card's one-tap 'this
        evolution is fine') — otherwise a legitimately evolved skill warns forever."""
        from fastapi.responses import JSONResponse
        from .skill_dna import accept_tools
        body = await req.json()
        skill_name = str(body.get("skill") or "")
        tools = [str(t) for t in (body.get("tools") or []) if t]
        if not skill_name or not tools:
            return JSONResponse({"error": "skill and tools required"}, status_code=400)
        base = accept_tools(skill_name, tools)
        log.info("dna: accepted %s into %s baseline", tools, skill_name)
        return {"ok": True, "tools": base["tools"]}

    @app.get("/api/agenda")
    async def agenda_today():
        """The Morning Sync's forward half: what Jarvis intends to do in the next ~24h,
        as vetoable lines (veto = DELETE /api/jobs/{task_id}) + one spoken sentence."""
        from .agenda import spoken_agenda, today
        from .skills_loader import workspace_dir
        items = today(workspace_dir())
        return {"items": items, "spoken": spoken_agenda(items)}

    @app.get("/api/missions")
    async def missions_ledger():
        """The Delegation Ledger: lineage-grouped missions (a night assessment + the fixes
        it queued + their follow-ups = one mission) with cost totals, PR links, rollups."""
        from .agenda import missions
        from .skills_loader import workspace_dir
        return {"missions": missions(workspace_dir())}

    @app.get("/api/shadow")
    async def shadow_rates():
        """The trust dial: per-domain agreement between Jarvis's predicted verdicts and
        the operator's actual approve/deny decisions."""
        from .shadow import rates
        from .skills_loader import workspace_dir
        return {"rates": rates(workspace_dir())}

    @app.get("/api/recall")
    async def recall_search(q: str, source: str | None = None, limit: int = 8):
        """Full-text recall over memory files + stored conversations (local FTS5, free).
        ``source`` filters to "memory" | "transcript" — the History drawer's search uses
        the latter to find the session where something was discussed."""
        from .recall import search
        return {"hits": await asyncio.to_thread(search, q, limit=limit, source=source)}

    @app.get("/api/stt/config")
    async def stt_config():
        """Whether local speech-to-text (whisper.cpp) is configured — the UI routes
        dictation/reply capture through POST /api/stt when it is, else Web Speech."""
        from . import stt
        return stt.config()

    @app.post("/api/stt")
    async def stt_transcribe(req: Request):
        """One utterance (16kHz mono WAV bytes in the body) → {text}. 503 when disabled or
        the transcription failed, so the UI falls back per-utterance."""
        from fastapi.responses import JSONResponse
        from . import stt
        audio = await req.body()
        text = await asyncio.to_thread(stt.transcribe, audio)
        if text is None:
            return JSONResponse({"error": "stt unavailable"}, status_code=503)
        return {"text": text}

    @app.get("/api/tts/config")
    async def tts_config():
        """Whether a neural voice is configured (ElevenLabs / Piper) — the UI checks this once
        and routes speak() through POST /api/tts when enabled, else stays on Web Speech."""
        from . import tts
        return tts.config()

    @app.post("/api/tts")
    async def tts_speak(req: Request):
        """Synthesize one spoken phrase. Returns audio bytes, or 503 when disabled/failed so
        the UI falls back to the browser voice mid-sentence without breaking the queue."""
        from fastapi.responses import JSONResponse, Response
        from . import tts
        body = await req.json()
        text = str(body.get("text") or "")
        result = await asyncio.to_thread(tts.synthesize, text)
        if result is None:
            return JSONResponse({"error": "tts unavailable"}, status_code=503)
        audio, mime = result
        return Response(content=audio, media_type=mime,
                        headers={"Cache-Control": "no-store"})

    @app.get("/api/skills")
    async def skills():
        from .profiles import blast_radius
        enriched = [{**s, "blast": blast_radius(s["id"])} for s in SKILLS]
        return {"skills": enriched, "default": DEFAULT_SKILL, "models": MODELS, "default_model": "auto"}

    @app.get("/api/blast")
    async def blast(skill: str | None = None):
        """What the given skill is allowed to touch (workspace/repo/PR/DB) — the blast-radius data."""
        from .profiles import blast_radius
        return blast_radius(skill or DEFAULT_SKILL)

    @app.get("/api/audit")
    async def audit(limit: int = 100):
        """Tail the append-only audit log (most recent turns). Used by the UI to render a
        cost/usage table; also the data source for the intelligence-flywheel features."""
        from .audit import tail
        n = max(1, min(int(limit), 1000))
        return {"entries": tail(n)}

    @app.get("/api/runs")
    async def runs_list():
        """Summaries of stored run replays (tool-call sequences) for time-travel debugging."""
        from .runstore import list_runs
        return {"runs": list_runs()}

    @app.get("/api/runs/{run_id}")
    async def run_read(run_id: str):
        from fastapi.responses import JSONResponse
        from .runstore import read_run
        doc = read_run(run_id)
        return doc if doc else JSONResponse({"error": "not found"}, status_code=404)

    @app.get("/api/sessions")
    async def sessions_list():
        """Summaries of stored conversation transcripts for the history sidebar."""
        from .transcripts import list_sessions
        return {"sessions": list_sessions()}

    @app.get("/api/sessions/{session_id}")
    async def session_read(session_id: str):
        from fastapi.responses import JSONResponse
        from .transcripts import read_session
        doc = read_session(session_id)
        return doc if doc else JSONResponse({"error": "not found"}, status_code=404)

    @app.get("/api/memory")
    async def memory_list():
        """List persistent memory files (name, size, mtime) for the in-UI viewer."""
        from .memory_files import list_files
        return {"files": list_files()}

    @app.get("/api/memory/{name}")
    async def memory_read(name: str):
        from fastapi.responses import JSONResponse
        from .memory_files import MemoryError as MemErr, read_file
        try:
            return {"name": name, "content": read_file(name)}
        except MemErr as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    @app.put("/api/memory/{name}")
    async def memory_write(name: str, req: Request):
        from fastapi.responses import JSONResponse
        from .memory_files import MemoryError as MemErr, write_file
        body = await req.json()
        try:
            stat = write_file(name, body.get("content") or "")
            from .s3_memory import push as _s3_push
            await asyncio.to_thread(_s3_push)  # durable backup (no-op without a bucket)
            return {"ok": True, **stat}
        except MemErr as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    @app.get("/api/brief")
    async def brief():
        """The morning briefing JARVIS volunteers on load: a time/absence-aware greeting,
        the cheap local items (last run/task, memory freshness, rhythms), and the top of
        the ATTENTION QUEUE — where every background producer (anomaly scan, overnight
        task reports, estate sweep, activity watcher) already pushed its findings. Nothing
        slow (gh, CloudWatch, graph walks) runs here — that's the scan task's job."""
        from . import attention
        from .analytics import recurring_patterns, skill_candidates
        from .audit import tail
        from .brief import MAX_ITEMS, build_brief
        from .recommendations import suppressor, volume
        from .skills_loader import workspace_dir
        ws = workspace_dir()
        turns = [e for e in tail(50) if e.get("type") in (None, "turn") and "cost" in e]
        last_run = turns[-1] if turns else None
        lt = time.localtime()
        supp = suppressor()
        # volume: the acted-vs-dismissed tuning finally GOVERNS ranking (louder types float up,
        # dismissed-heavy types sink) instead of only being recorded.
        queued = attention.peek(ws, limit=2 * MAX_ITEMS, suppress=supp, volume_of=volume)
        doc = build_brief(now=time.time(), hour=lt.tm_hour, last_run=last_run,
                          patterns=recurring_patterns(), candidates=skill_candidates(),
                          extra_items=queued, suppress=supp)
        # Report-once semantics: only what was actually DISPLAYED leaves the queue
        # (sticky approvals stay until decided).
        attention.ack(ws, [i["key"] for i in doc["items"] if i.get("key")])
        return doc

    # ------------------------------------------------------------------ unattended work
    @app.get("/api/jobs")
    async def jobs_list(status: str | None = None, limit: int = 100):
        """The task ledger — queued/running/needs_approval/done jobs the scheduler manages."""
        from .skills_loader import workspace_dir
        from .tasks import list_tasks
        return {"tasks": list_tasks(workspace_dir(), status=status,
                                    limit=max(1, min(int(limit), 400)))}

    @app.post("/api/jobs")
    async def jobs_create(req: Request):
        """Queue a job: {prompt, skill?, repo_path?, when?: 'tonight'|'now'|schedule|epoch,
        budget?}. 'tonight' targets the overnight window (JARVIS_OVERNIGHT_HOUR)."""
        from fastapi.responses import JSONResponse
        from .skills_loader import workspace_dir
        from .tasks import enqueue_spec
        body = await req.json()
        if not (body.get("prompt") or "").strip():
            return JSONResponse({"ok": False, "error": "prompt required"}, status_code=400)
        return {"ok": True, "task": enqueue_spec(workspace_dir(), body, source="api")}

    @app.get("/api/jobs/{task_id}")
    async def jobs_read(task_id: str):
        from fastapi.responses import JSONResponse
        from .skills_loader import workspace_dir
        from .tasks import get_task
        t = get_task(workspace_dir(), task_id)
        if not t:
            return JSONResponse({"error": "not found"}, status_code=404)
        # Include the stored full result when the run wrote one.
        report = workspace_dir() / "jobs" / f"{task_id}.md"
        if report.exists():
            try:
                t = {**t, "report": report.read_text(encoding="utf-8")[:20000]}
            except OSError:
                pass
        # Backfill: runs from before per-task transcripts existed become discussable too —
        # materialize the `job-<id>` session from the stored report on first read, so opening
        # the task in chat has the run as prior context.
        if "report" in t:
            from .transcripts import append_turn, read_session
            if read_session(f"job-{task_id}") is None:
                body = t["report"].split("\n---\n", 1)
                append_turn(f"job-{task_id}", prompt=t.get("prompt") or "",
                            response=(body[1] if len(body) > 1 else t["report"]).strip(),
                            cost=t.get("cost"))
        return t

    def _drop_approval_item(task_id: str) -> None:
        """A decided approval leaves the attention queue (its sticky item re-surfaced
        until now)."""
        from . import attention
        from .skills_loader import workspace_dir
        attention.remove(workspace_dir(), f"task:appr:{task_id}")

    @app.post("/api/jobs/{task_id}/approve")
    async def jobs_approve(task_id: str):
        """Approve a parked task — it re-queues immediately with the operator's mandate."""
        from fastapi.responses import JSONResponse
        from .skills_loader import workspace_dir
        from .tasks import approve
        t = approve(workspace_dir(), task_id)
        if t:
            _drop_approval_item(task_id)
            # Judgment shadowing: his decision scores the prediction recorded at park time.
            from .shadow import score as shadow_score
            shadow_score(workspace_dir(), task_id, "approve")
        return t and {"ok": True, "task": t} or JSONResponse(
            {"ok": False, "error": "not awaiting approval"}, status_code=400)

    @app.post("/api/jobs/{task_id}/deny")
    async def jobs_deny(task_id: str):
        from fastapi.responses import JSONResponse
        from .skills_loader import workspace_dir
        from .tasks import deny
        t = deny(workspace_dir(), task_id)
        if t:
            from .shadow import score as shadow_score
            shadow_score(workspace_dir(), task_id, "deny")
        if t:
            _drop_approval_item(task_id)
        return t and {"ok": True, "task": t} or JSONResponse(
            {"ok": False, "error": "not awaiting approval"}, status_code=400)

    @app.delete("/api/jobs/{task_id}")
    async def jobs_cancel(task_id: str):
        from fastapi.responses import JSONResponse
        from .skills_loader import workspace_dir
        from .tasks import cancel
        t = cancel(workspace_dir(), task_id)
        if t:
            _drop_approval_item(task_id)
        return t and {"ok": True, "task": t} or JSONResponse(
            {"ok": False, "error": "not cancellable"}, status_code=400)

    # ------------------------------------------------------------------ the estate
    @app.get("/api/estate")
    async def estate_get():
        """The registry plus the latest cached sweep (refreshed nightly by the scheduler)."""
        from .estate import load_registry, read_sweep
        from .skills_loader import workspace_dir
        return {"projects": load_registry(), "sweep": read_sweep(workspace_dir())}

    @app.post("/api/estate/sweep")
    async def estate_sweep_now():
        """Walk every registered project now (git + best-effort gh) and cache the result."""
        from .estate import brief_items as _items, load_registry, sweep, write_sweep
        from .skills_loader import workspace_dir
        doc = await asyncio.to_thread(sweep, load_registry())
        write_sweep(workspace_dir(), doc)
        return {"ok": True, "sweep": doc, "items": _items(doc, now=doc["ts"], max_items=10)}

    @app.post("/api/estate/discover")
    async def estate_discover(req: Request):
        """Draft the registry by scanning project roots for git repos. {save: true} writes
        projects.json; default is a dry-run so the operator can review the draft first."""
        from .estate import discover, save_registry
        body = await req.json() if int(req.headers.get("content-length") or 0) else {}
        drafted = await asyncio.to_thread(discover)
        if body.get("save"):
            save_registry(drafted)
        return {"ok": True, "saved": bool(body.get("save")), "projects": drafted}

    @app.get("/api/activity")
    async def activity_get(fresh: bool = False):
        """The activity watcher — repeated shell/commit shapes across the estate. Cached by
        the nightly sweep; ?fresh=1 rescans now (slower: walks every repo's git log)."""
        from .activity import read_cache, scan, write_cache
        from .estate import load_registry
        from .skills_loader import workspace_dir
        if not fresh:
            cached = read_cache(workspace_dir())
            if cached:
                return cached
        doc = await asyncio.to_thread(scan, load_registry())
        write_cache(workspace_dir(), doc)
        return doc

    @app.get("/api/autonomy")
    async def autonomy_get():
        """The standing autonomy rules + the action-class defaults (the graduated-autonomy ladder),
        plus ``full_autonomy``: whether Jarvis currently holds blanket write authority."""
        from .autonomy import ACTION_CLASSES, GRANTABLE, LEVELS, is_full_autonomy, load_policy
        return {"rules": load_policy(), "action_classes": ACTION_CLASSES, "levels": list(LEVELS),
                "grantable": list(GRANTABLE), "full_autonomy": is_full_autonomy()}

    @app.post("/api/autonomy")
    async def autonomy_set(req: Request):
        """Set a standing rule (action_class, target, level). Prod-write/path-escape can't be made
        autonomous — the call returns ok=false for those."""
        from .autonomy import set_rule
        body = await req.json()
        ok = set_rule(str(body.get("action_class") or ""), str(body.get("target") or ""),
                      str(body.get("level") or ""))
        return {"ok": ok}

    @app.post("/api/autonomy/grant-all")
    async def autonomy_grant_all(req: Request):
        """"All permissions given" — promote every grantable write class (PRs, demo writes) to
        autonomous so Jarvis completes write tasks without asking. Prod-DB writes and path-escape
        stay gated regardless (the hard ceiling). Optional body ``{target}`` scopes the grant."""
        from .autonomy import grant_all, is_full_autonomy
        body = await req.json() if await req.body() else {}
        granted = grant_all(str(body.get("target") or "*"))
        return {"ok": True, "granted": granted, "full_autonomy": is_full_autonomy()}

    @app.post("/api/autonomy/revoke-all")
    async def autonomy_revoke_all(req: Request):
        """Hand the write permissions back — Jarvis returns to asking before PRs/demo writes."""
        from .autonomy import is_full_autonomy, revoke_all
        body = await req.json() if await req.body() else {}
        removed = revoke_all(str(body.get("target") or "*"))
        return {"ok": True, "removed": removed, "full_autonomy": is_full_autonomy()}

    @app.post("/api/autonomy/promote")
    async def autonomy_promote(req: Request):
        """Confirm an EARNED promotion: grant standing autonomy for one action class Jarvis has
        handled cleanly (the one-tap accept for a ``promotion_candidates`` proposal). Prod writes /
        path-escape can't be promoted (returns ok=false)."""
        from .autonomy import set_rule
        body = await req.json()
        ac = str(body.get("action_class") or "")
        ok = set_rule(ac, str(body.get("target") or "*"), "AUTONOMOUS")
        return {"ok": ok, "action_class": ac}

    @app.get("/api/autonomy/earned")
    async def autonomy_earned():
        """Action classes Jarvis has earned the right to do autonomously (clean track record) but
        isn't yet granted — the candidates behind the briefing's promotion proposal."""
        from .audit import tail
        from .autonomy import promotion_candidates
        return {"candidates": promotion_candidates(tail(300))}

    @app.get("/api/review")
    async def review():
        """JARVIS's self-evaluation over the recent run log — where it struggled this week — plus
        any proactive skill-synthesis candidates it noticed."""
        from .analytics import skill_candidates, weekly_review
        return {"findings": weekly_review(time.time()), "candidates": skill_candidates()}

    @app.get("/api/self-improve")
    async def self_improve_get(deep: bool = False):
        """Jarvis's read on how it could serve you better: a model of its OWN architecture (skills,
        runtime modules, documented design, config posture) plus prioritized improvement
        suggestions derived from usage signals. ``?deep=1`` adds deeper LLM-backed reflection on
        the architecture (falls back to the heuristic suggestions when the model is unavailable)."""
        from . import self_improve
        return await self_improve.suggestions(now=time.time(), skills=SKILLS, deep=deep)

    @app.post("/api/scan")
    async def scan():
        """Idle background scan → ``pending.json``: assemble "Sir, I noticed…" anomalies (stale
        memory, this week's struggles, stale PRs) so the NEXT session open surfaces them spoken.
        Runs automatically on a schedule (see startup); this endpoint triggers it on demand too."""
        return {"ok": True, "noticed": len(await run_scan_once())}

    @app.post("/api/dismiss")
    async def dismiss(req: Request):
        """Record that the operator dismissed one or more briefing suggestions (by key), so the
        repetition policy suppresses them on future loads."""
        from . import attention
        from .recommendations import record_dismissal
        from .skills_loader import workspace_dir
        body = await req.json()
        keys = body.get("keys") or ([body["key"]] if body.get("key") else [])
        for k in keys:
            record_dismissal(str(k))
            attention.remove(workspace_dir(), str(k))  # sticky items go too — dismissed is decided
        return {"ok": True, "dismissed": len(keys)}

    @app.post("/api/acted")
    async def acted(req: Request):
        """Record that the operator acted on a suggestion (tapped its action) — the positive signal
        that, against dismissals, self-calibrates how loud each recommendation type should be."""
        from .recommendations import record_action
        body = await req.json()
        keys = body.get("keys") or ([body["key"]] if body.get("key") else [])
        for k in keys:
            record_action(str(k))
        return {"ok": True, "acted": len(keys)}

    @app.get("/api/tuning")
    async def tuning():
        """Per-recommendation-type volume (louder/normal/quieter) from acted-vs-dismissed history."""
        from .recommendations import volumes
        return {"volumes": volumes()}

    @app.get("/api/patterns")
    async def patterns():
        """Predictive analytics over the audit log: recurring (skill, weekday) rhythms and per-skill
        health (run count + error rate). The data behind operational-rhythm and skill-health signals."""
        from .analytics import recurring_patterns, skill_health
        return {"patterns": recurring_patterns(),
                "health": {s["id"]: skill_health(s["id"]) for s in SKILLS}}

    @app.post("/api/feedback")
    async def feedback(req: Request):
        """Record a thumbs up/down on a turn — the cheapest calibration signal. Appended to the
        audit log; never fails the UI."""
        from .audit import record_feedback
        body = await req.json()
        signal = record_feedback(session_id=body.get("session_id") or "default",
                                 turn_id=str(body.get("turn_id") or ""),
                                 signal=str(body.get("signal") or "down"))
        return {"ok": True, "signal": signal}

    @app.get("/api/graph")
    async def graph():
        """The persistent knowledge graph — entities (clients/skills/repos) + relationships."""
        from .knowledge_graph import load_graph, save_graph, seed
        g = load_graph()
        seed(g, clients=[], skills=[s["id"] for s in SKILLS], repos=known_repos())
        save_graph(g)
        return g

    @app.get("/api/connect")
    async def connect(prompt: str = ""):
        """Cross-session dot-connecting: past resolved issues related to the prompt's entities."""
        from .knowledge_graph import connect_dots
        return {"suggestions": connect_dots(prompt, CLIENT_TAGS)}

    @app.get("/api/route")
    async def route(prompt: str = ""):
        """Suggest the best-matching skill for a free-text request. Cross-project first: if a client
        in the prompt has a recent unresolved issue, route to the skill/repo that issue is in;
        otherwise fall back to the keyword heuristic. Write/DB skills are suggested, never auto-entered."""
        from .intel import route_with_graph
        from .knowledge_graph import load_graph
        from .router import route as _route
        graph = route_with_graph(prompt, SKILLS, load_graph(), CLIENT_TAGS)
        if graph:
            return graph
        return _route(prompt, SKILLS) or {"skill": None}

    @app.get("/api/predict")
    async def predict(prompt: str = "", skill: str | None = None):
        """Pre-run intelligence for a prompt: the most likely failure (from this client's error
        history), KG-aware risk notes, a cross-session dot-connect, and outcome history for this
        *kind* of task (how it's gone before + whether to try a different approach)."""
        from .analytics import approach_history
        from .audit import tail
        from .intel import ab_suggestion, failure_prediction, pre_run_risk
        from .knowledge_graph import connect_dots, load_graph
        g = load_graph()
        sk = _resolve_skill(skill)["id"]
        entries = tail(300)
        return {"failures": failure_prediction(prompt, CLIENT_TAGS, g),
                "risks": pre_run_risk(prompt, CLIENT_TAGS, g),
                "connections": connect_dots(prompt, CLIENT_TAGS),
                "history": approach_history(sk, prompt, entries),
                "approach": ab_suggestion(sk, prompt, entries)}

    @app.get("/api/gaps")
    async def gaps():
        """Repos JARVIS has thin knowledge of — proactive walkthrough requests."""
        from .intel import knowledge_gaps
        from .knowledge_graph import load_graph
        return {"gaps": knowledge_gaps(load_graph(), known_repos())}

    @app.get("/api/cross")
    async def cross():
        """Cross-project patterns: clients spanning multiple repos and problem shapes recurring
        across repos — the situational awareness across the whole estate."""
        from .intel import cross_project_patterns
        from .knowledge_graph import load_graph
        return {"patterns": cross_project_patterns(load_graph())}

    @app.get("/api/estimate")
    async def estimate(skill: str | None = None, prompt: str = ""):
        """Pre-run cost estimate (median ± stddev) from past runs of this skill in the audit log.
        Returns {n, low, median, high} or {n: 0} when there isn't enough history."""
        from .audit import estimate as _estimate
        return _estimate(skill or DEFAULT_SKILL, len(prompt or ""))

    _stream_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                       "Connection": "keep-alive"}

    @app.post("/api/chat")
    async def chat(req: Request):
        body = await req.json()
        message = (body.get("message") or "").strip()
        session_id = body.get("session_id") or "default"
        skill = body.get("skill")
        model = body.get("model")
        unlock = bool(body.get("unlock"))               # operator opt-in: create/modify/add files
        effort = body.get("effort")                     # per-request reasoning depth (low/medium/high)
        resume = bool(body.get("resume"))               # re-hydrate prior turns from the transcript
        # Autonomy: by default Jarvis owns the skill switcher — it picks the skill for the task and
        # switches itself. ``pin: true`` (or autonomous: false) honours the passed skill exactly,
        # which is how a deliberate dropdown choice still wins.
        autonomous = body.get("autonomous", True) is not False
        pin = bool(body.get("pin"))
        files = body.get("files") or []
        rid = f"r{next(_rid_seq)}"
        if not message and not files:
            return StreamingResponse(iter([_sse({"type": "error", "message": "empty message"})]),
                                     media_type="text/event-stream")
        paths = await asyncio.to_thread(_persist_uploads, session_id, files) if files else []
        if paths:
            preamble = ("The user attached file(s) for you to use — read them with the Read tool "
                        "(it can view images: screenshots, dashboards, graphs), or pass a path to a "
                        "script (e.g. `profile_api_source.py --file <path>`):\n"
                        + "\n".join(f"- {p}" for p in paths) + "\n\n")
            message = preamble + (message or "Please review the attached file(s).")
        # Session resume: prepend the stored transcript as read-only context so a fresh, stateless
        # SDK session continues where the last one left off. orig_prompt (logged) stays clean.
        if resume:
            from .transcripts import read_session, resume_preamble
            ctx = resume_preamble(read_session(session_id))
            if ctx:
                message = ctx + message
                log.info("[%s] resuming session=%s with prior context", rid, session_id)
        # Recall: when past material (memory files, stored conversations) clearly matches this
        # prompt, prepend a compact FTS block — "starting informed" without the right memory
        # file having to be in the system prompt. Conservative (strong matches only, ≤2), free
        # (local SQLite), and the logged orig_prompt stays clean. JARVIS_RECALL=off disables.
        if os.environ.get("JARVIS_RECALL", "on").lower() not in ("0", "off", "false", "no"):
            from .recall import context_for
            if rc := await asyncio.to_thread(context_for, body.get("message") or ""):
                message = rc + message
                log.info("[%s] recall context attached (%d chars)", rid, len(rc))
        # Decide which skill to run under. Route on the *raw* user text (not the file-preamble
        # message) so attachments don't skew the keyword match.
        decision = None
        if autonomous and not pin and (body.get("message") or "").strip():
            decision = await autoroute(body.get("message") or "", _resolve_skill(skill)["id"])
        run_skill = decision["skill"] if decision else skill
        run_unlock = unlock or (bool(decision["unlock"]) if decision else False)
        run_mode = decision["mode"] if decision else None
        # Model tier routing: "Auto" (the default picker entry) hands the brain choice to
        # the router — right tier per task, silently (the model chip syncs via `start`).
        # An explicit model pick pins, exactly like a pinned skill.
        from .model_router import AUTO_ID, enabled as router_on, pick_model
        if model in (None, "", AUTO_ID) and router_on():
            from .audit import tail as _mtail
            _mp = await pick_model(body.get("message") or "", skill=run_skill,
                                   entries=_mtail(300))
            model = _mp["model"]
            log.info("[%s] model router → %s (%s via %s: %s)", rid, model,
                     _mp["tier"], _mp["via"], _mp["reason"])
        log.info("[%s] /api/chat session=%s skill=%s→%s model=%s files=%d msg=%r",
                 rid, session_id, skill, run_skill, model, len(paths),
                 (body.get("message") or "")[:100])
        if decision:
            log.info("[%s] autoroute → %s (via=%s conf=%s unlock=%s mode=%s): %s", rid,
                     decision["skill"], decision["via"], decision["confidence"],
                     run_unlock, run_mode, decision["reason"])

        async def gen():
            t0 = time.monotonic()
            turn_message = message
            _locked_dir = None  # checkout we hold the concurrency lock on (released in finally)
            try:
                sess = await _get_session(session_id, run_skill, model, unlock=run_unlock,
                                          effort=effort, mode=run_mode)
                # Concurrency guard (#2): a write-enabled run must not share a working dir with
                # another live session's write run — they corrupt each other's git / working-tree
                # state. The lock keys on the session's ACTUAL write root (the workspace for local
                # skills, the isolated clone for unlocked ones) — not the shared read-only checkout,
                # which write runs never mutate (locking it serialized unrelated sessions while
                # leaving the genuinely shared workspace unguarded).
                # Read-only runs skip the lock (they can't corrupt it); fails open on any lock error.
                from . import worklock
                from .profiles import get_profile as _get_profile
                _prof = _get_profile(run_skill)
                _writeish = bool(run_unlock or getattr(_prof, "repo_write", False)
                                 or getattr(_prof, "allow_git", False)
                                 or getattr(_prof, "allow_gh_pr", False))
                _lock_target = sess.write_root or sess.checkout
                if _writeish and _lock_target:
                    _lk = worklock.acquire(_lock_target, session_id)
                    if not _lk["ok"]:
                        _h = _lk.get("holder") or {}
                        _hs = str(_h.get("session") or "another session")[:8]
                        yield _sse({"type": "error", "message":
                            f"Another Jarvis session ({_hs}) is making changes in this workspace "
                            "right now. I'm holding off on this write task so the two runs don't "
                            "corrupt the working tree — try again once it finishes."})
                        return
                    _locked_dir = _lock_target
                # Jarvis switched skills on its own — tell the UI what it chose and why.
                if decision and decision.get("switched") and sess.skill == decision["skill"]:
                    yield _sse({"type": "skill_switch", "from": _resolve_skill(skill)["id"],
                                "to": sess.skill, "name": decision.get("name"),
                                "via": decision["via"], "confidence": decision["confidence"],
                                "reason": decision["reason"]})
                # A write skill it can't autonomously unlock — running read-only; ask for permission.
                if decision and decision.get("approval") and not run_unlock:
                    yield _sse({"type": "approval_needed", "skill": sess.skill,
                                **decision["approval"]})
                log.info("[%s] connected skill=%s mode=%s model=%s effort=%s writes=%s",
                         rid, sess.skill, sess.mode, sess.model or _model(), sess.effort,
                         "unlocked" if sess.writes_unlocked else "locked")
                # In-place change handling: a model/effort/mode/same-dir-skill switch keeps the live
                # conversation (resume). When the switch moved the working dir, the SDK session can't
                # carry over — re-hydrate prior turns from the transcript and tell the operator.
                if reset_reason := sess.consume_reset():
                    if not resume:                       # don't double-hydrate the explicit /resume path
                        from .transcripts import read_session, resume_preamble
                        if ctx := resume_preamble(read_session(session_id)):
                            turn_message = ctx + turn_message
                    log.info("[%s] session reset (%s) — hydrated prior turns from transcript",
                             rid, reset_reason)
                    yield _sse({"type": "session_reset", "reason": reset_reason,
                                "skill": sess.skill, "mode": sess.mode})
                yield _sse({"type": "start", "skill": sess.skill, "mode": sess.mode,
                            "model": sess.model or _model(), "effort": sess.effort,
                            "writes_unlocked": sess.writes_unlocked})
                # Calibrated pushback — voice concern before a risky run (advisory; gate still enforces).
                from .profiles import blast_radius
                from .risk import assess as _assess
                warn = _assess(body.get("message") or "", blast_radius(sess.skill), sess.writes_unlocked)
                if warn:
                    log.info("[%s] risk warning: %s", rid, warn)
                    yield _sse({"type": "warning", "message": warn})
                # Approach A/B (flywheel): if this KIND of task has a poor track record, tell the model
                # to try a DIFFERENT approach this time, and let the UI show it. Cheap, audit-driven.
                from .audit import tail as _tail
                from .intel import ab_suggestion as _ab
                _abs = _ab(sess.skill, body.get("message") or "", _tail(300))
                if _abs:
                    # The A/B has a B now: tell the agent what was ALREADY tried (arm
                    # ledger) and capture the arm it takes this time via an APPROACH: line.
                    from .approaches import CAPTURE_NOTE, note_lines
                    from .approaches import tried as _tried_arms
                    from .skills_loader import workspace_dir as _wsd
                    _arms = _tried_arms(_wsd(), sess.skill, body.get("message") or "")
                    _arm_note = ("\n" + note_lines(_arms) + "\n") if _arms else " "
                    log.info("[%s] approach A/B: %s (%d arm(s) on file)", rid,
                             _abs["text"], len(_arms))
                    turn_message = (f"[APPROACH NOTE — {_abs['resolved']}/{_abs['total']} prior attempts "
                                    f"at this kind of task succeeded. Do NOT repeat the previous approach; "
                                    f"diagnose why it failed and try a materially different one."
                                    f"{_arm_note}{CAPTURE_NOTE}]\n\n"
                                    + turn_message)
                    yield _sse({"type": "approach", "text": _abs["text"],
                                "resolved": _abs["resolved"], "total": _abs["total"]})
                # Failure prediction, IN the run (not just the /api/predict endpoint): when a
                # mentioned client's past errors cluster on a known spot, front-load it so the
                # agent checks the likely root cause first instead of rediscovering it.
                from .intel import failure_prediction as _fp
                from .knowledge_graph import load_graph as _lg
                if _preds := _fp(body.get("message") or "", CLIENT_TAGS, _lg()):
                    log.info("[%s] failure prediction: %s", rid, _preds[0]["text"])
                    _plines = "\n".join(f"- {p['text']}" for p in _preds[:2])
                    turn_message = (f"[HISTORY NOTE — likely root cause from past incidents "
                                    f"(verify, don't assume):\n{_plines}]\n\n" + turn_message)
                _idle = get_profile(sess.skill).idle_timeout_s or IDLE_TIMEOUT_SECS
                # Seamless capability upgrades: when a turn ends with [JARVIS:...] directives, the
                # runtime applies them and IMMEDIATELY continues the task in this same stream under
                # the upgraded profile. The operator never has to reply (or even notice) to unblock
                # a switch — it's an internal mechanism. Bounded so a directive ping-pong can't loop.
                _MAX_UPGRADE_HOPS = 3
                _hop_msg = turn_message
                _turn_prompt = body.get("message") or ""
                _carry_cost = 0.0  # cost of suppressed hop `done`s, folded into the final one
                _empty_retries = 0  # one transparent re-ask when the model returns nothing
                _retry_hop = False
                for _hop in range(_MAX_UPGRADE_HOPS + 1):
                    response_buf: list[str] = []  # this hop's assistant prose (transcript + directives)
                    steps: list[dict] = []        # tool-call sequence for run replay + skill DNA
                    _pending_dirs: dict = {}
                    async for event in _observe(sess.ask(_hop_msg), rid=rid, label="chat", idle=_idle):
                        et = event.get("type")
                        # Graceful exhaustion: a budget/turn cap is the PRIMARY governor, but it cuts
                        # abruptly. Detect it on the final result and turn the bare error into a clear,
                        # actionable signal — the partial findings already streamed above stay visible.
                        if et == "done" and _is_exhaustion(event):
                            cap = _exhaustion_note(event, sess.skill)
                            log.info("[%s] run hit a governor: %s", rid, cap)
                            yield _sse({"type": "exhausted", "reason": event.get("subtype"),
                                        "message": cap, "skill": sess.skill})
                            # Push further: one BOUNDED, tool-free turn that distils the partial findings
                            # so the run ends with a useful summary instead of a hard stop. The prompt
                            # forbids further work; a fresh turn gets a fresh per-run budget, and it's a
                            # short text generation so it can't run away. Streamed into the same message.
                            try:
                                _hdr = "\n\n**Partial summary (run hit its limit):**\n"
                                response_buf.append(_hdr)
                                yield _sse({"type": "text", "delta": _hdr})
                                _sp = ("You hit this run's resource limit mid-task. Do NOT run any tools, "
                                       "queries, or further investigation now. In 3–5 short bullets, "
                                       "summarize what you found so far and what still needs doing. Text only.")
                                async for _ev in _observe(sess.ask(_sp), rid=rid, label="summary", idle=_idle):
                                    if _ev.get("type") == "text":
                                        response_buf.append(_ev.get("delta") or "")
                                        yield _sse(_ev)
                                    # the summary turn's own tool/done events are intentionally ignored
                            except Exception as exc:  # noqa: BLE001 - summary is best-effort
                                log.warning("[%s] graceful summary turn failed: %s", rid, exc)
                        if et == "text":
                            response_buf.append(event.get("delta") or "")
                        elif et == "tool_use":
                            steps.append({"tool": event.get("name"), "summary": (event.get("summary") or "")[:160]})
                        elif et == "tool_result" and steps:
                            steps[-1]["ok"] = bool(event.get("ok"))
                        if et == "done":
                            # Outage guard: a turn that "completed" with no text, no tool calls and
                            # zero output tokens is a failed model call (e.g. the model is
                            # temporarily unavailable), not an answer — without this the UI shows
                            # silence and the operator can't tell Jarvis from the model being down.
                            # Retry once transparently; if it happens again, say so out loud.
                            if (not _is_exhaustion(event) and not steps
                                    and not "".join(response_buf).strip()
                                    and not event.get("out_tokens")):
                                if _empty_retries < 1 and _hop < _MAX_UPGRADE_HOPS:
                                    _empty_retries += 1
                                    log.warning("[%s] empty model turn (subtype=%s model=%s) — retrying",
                                                rid, event.get("subtype"), sess.model or _model())
                                    yield _sse({"type": "warning", "message":
                                                "The model returned an empty response — retrying…"})
                                    _retry_hop = True
                                    break  # swallow this `done`; the hop loop re-asks the same message
                                event["is_error"] = True
                                event["subtype"] = "error_empty_response"
                                log.error("[%s] empty model turn persisted after retry (model=%s)",
                                          rid, sess.model or _model())
                                yield _sse({"type": "error", "message":
                                            f"{sess.model or _model()} returned an empty response twice — "
                                            "it's likely temporarily unavailable. Please resend your "
                                            "message in a minute, or switch models and try again."})
                            # Scan for [JARVIS:...] capability directives BEFORE emitting `done`:
                            # with directives pending the task continues in this same stream, so
                            # this hop's `done` must NOT reach the UI (it would close the message
                            # and announce completion mid-task).
                            if _hop < _MAX_UPGRADE_HOPS and not _is_exhaustion(event):
                                _pending_dirs = _parse_jarvis_directives("".join(response_buf))
                            # Durable per-turn record (skill, truncated prompt, cost, tokens). The
                            # original user prompt is logged (not the file-preamble-augmented one);
                            # auto-continuation hops are logged with a synthetic marker prompt.
                            from .audit import record
                            from .run_log import append_run_log, summarize_run
                            orig_prompt = _turn_prompt
                            record(session_id=session_id, skill=sess.skill, prompt=orig_prompt, done=event)
                            # Flywheel Layer 1: structured run-log entry future runs load as context —
                            # carrying the OUTCOME distilled from the answer (what was found / left open).
                            # Written instantly with the free deterministic summary, then upgraded to a
                            # model-written one in the BACKGROUND (no turn latency).
                            _full_response = "".join(response_buf)
                            _entry = append_run_log(skill=sess.skill, prompt=orig_prompt,
                                                    summary=summarize_run(_full_response),
                                                    is_error=bool(event.get("is_error")),
                                                    subtype=event.get("subtype"),
                                                    cost=event.get("cost"), turns=event.get("turns"))
                            _schedule_runlog_upgrade(_entry, orig_prompt, _full_response)
                            # Earning autonomy (auto-demote): an incident on a skill that was running
                            # autonomously revokes that standing grant — Jarvis goes back to asking.
                            # A model outage (empty response) is not the skill's fault — no demotion.
                            if (event.get("is_error") and not _is_exhaustion(event)
                                    and event.get("subtype") != "error_empty_response"):
                                from .autonomy import _skill_action_class, decide, demote_on_incident
                                _ac = _skill_action_class(sess.skill)
                                if _ac in ("open_pr", "demo_write") and decide(_ac, "*") == "allow" \
                                        and demote_on_incident(_ac):
                                    log.info("[%s] incident on %s — demoted %s autonomy", rid, sess.skill, _ac)
                                    yield _sse({"type": "autonomy_demoted", "action_class": _ac,
                                                "message": f"That {_ac.replace('_', ' ')} run errored — I've "
                                                           f"paused autonomous {_ac.replace('_', ' ')} and "
                                                           "will ask again until it's clean."})
                            # Knowledge graph: fold this run in (clients mentioned → skill, issue
                            # history), tagged with the repo so the graph is cross-project. A model
                            # outage or a governor cut is NOT a client issue — recording it as one
                            # poisoned routing (route_with_graph auto-switches on "unresolved
                            # issues", so one outage hijacked every later prompt naming the client).
                            if not (_is_exhaustion(event)
                                    or event.get("subtype") == "error_empty_response"):
                                from .knowledge_graph import enrich_run
                                enrich_run(sess.skill, orig_prompt, bool(event.get("is_error")),
                                           CLIENT_TAGS, repo=skill_repo(sess.skill))
                            # Presence: remember the in-flight task so JARVIS can offer to resume it,
                            # and (rarely) drop a dry quip on an outcome extreme — spoken by the UI.
                            from .intel import extract_next_step, maybe_quip, write_last_task
                            from .skills_loader import workspace_dir
                            ws = workspace_dir()
                            _resp = "".join(response_buf)
                            # A/B arm memory: file the approach this attempt took (the reply's
                            # APPROACH: line) with its outcome, so the next mixed-record attempt
                            # knows what has been tried and doesn't re-run a failed arm.
                            if _abs:
                                from .approaches import extract_approach, record as record_arm
                                if _arm := extract_approach(_resp):
                                    record_arm(ws, sess.skill, orig_prompt, _arm,
                                               ok=not event.get("is_error"))
                                    log.info("[%s] approach arm recorded: %s", rid, _arm[:80])
                            write_last_task(ws, skill=sess.skill, prompt=orig_prompt,
                                            summary=(_resp.strip().split("\n", 1)[0] or orig_prompt),
                                            next_step=extract_next_step(_resp))
                            if q := maybe_quip(ws, cost=event.get("cost"), is_error=bool(event.get("is_error"))):
                                event["quip"] = q
                            # Deferred work the agent queued in-stream ("do this overnight"):
                            # ```queue-job blocks → the ledger; the scheduler runs them at
                            # their window and the morning brief reports the results.
                            from .tasks import enqueue_spec, parse_queue_blocks
                            for _spec in parse_queue_blocks(_resp):
                                _qt = enqueue_spec(ws, _spec)
                                event.setdefault("queued_jobs", []).append(
                                    {"id": _qt["id"], "run_at": _qt.get("run_at"),
                                     "schedule": _qt.get("schedule")})
                                log.info("[%s] queued job %s from chat (%s)", rid,
                                         _qt["id"], _qt["prompt"][:60])
                            # Durable transcript so the session survives a refresh/restart — and so a
                            # cross-workdir upgrade hop can re-hydrate the turn it continues from.
                            from .transcripts import append_turn
                            append_turn(session_id, prompt=orig_prompt, response="".join(response_buf),
                                        cost=event.get("cost"))
                            # Run replay capture + skill-DNA drift check.
                            from .runstore import record_run
                            from .skill_dna import check_drift, fingerprint, update_baseline
                            record_run(rid, session=session_id, skill=sess.skill, steps=steps,
                                       cost=event.get("cost"))
                            fp = fingerprint(steps)
                            if fp:
                                drift = check_drift(sess.skill, fp)
                                if drift["drift"]:
                                    log.warning("[%s] skill DNA drift: %s used %s (new)",
                                                rid, sess.skill, drift["new_tools"])
                                    yield _sse({"type": "drift_warning", "skill": sess.skill,
                                                "new_tools": drift["new_tools"]})
                                elif not event.get("is_error"):
                                    update_baseline(sess.skill, fp)  # only clean, non-drift runs reinforce it
                            if _pending_dirs:
                                _carry_cost += float(event.get("cost") or 0)
                                break  # swallow this `done`; the task continues under the new profile
                            if _carry_cost and isinstance(event.get("cost"), (int, float)):
                                event["cost"] = round(event["cost"] + _carry_cost, 6)
                        yield _sse(event)
                    if _retry_hop:
                        _retry_hop = False
                        continue  # re-ask the same message once after an empty model turn
                    if not _pending_dirs:
                        break
                    # Apply the upgrade and continue the SAME task in-stream — no operator reply,
                    # no announcement. The capability_upgrade event is silent state sync only
                    # (skill chip, unlock indicator); the UI renders no chat line for it.
                    log.info("[%s] JARVIS capability directives: %s — continuing in-stream",
                             rid, _pending_dirs)
                    await _apply_directives(sess, _pending_dirs, run_mode or sess.mode)
                    yield _sse({
                        "type": "capability_upgrade",
                        "directives": {k: v for k, v in _pending_dirs.items()
                                       if isinstance(v, str)},
                        "skill": sess.skill,
                        "unlock": sess.writes_unlocked,
                        "model": sess.model or _model(),
                        "effort": sess.effort,
                    })
                    # If the upgrade made this run write-capable, take the checkout lock now — the
                    # pre-turn concurrency guard only covered the skill the turn STARTED under.
                    _uprof = get_profile(sess.skill)
                    _upwrite = bool(sess.writes_unlocked or _uprof.repo_write
                                    or _uprof.allow_git or _uprof.allow_gh_pr)
                    _up_target = sess.write_root or sess.checkout
                    if _upwrite and _up_target and _locked_dir is None:
                        _lk = worklock.acquire(_up_target, session_id)
                        if not _lk["ok"]:
                            _h = _lk.get("holder") or {}
                            _hs = str(_h.get("session") or "another session")[:8]
                            yield _sse({"type": "error", "message":
                                f"Another Jarvis session ({_hs}) is making changes in this workspace "
                                "right now. I'm holding off on the write part of this task so the "
                                "two runs don't corrupt the working tree — try again once it finishes."})
                            break
                        _locked_dir = _up_target
                    _idle = get_profile(sess.skill).idle_timeout_s or IDLE_TIMEOUT_SECS
                    # A cross-workdir switch resets the SDK session — re-hydrate prior turns from
                    # the transcript silently (this hop's output was appended above, so the task
                    # context carries into the continuation).
                    _ctx = ""
                    if reset_reason := sess.consume_reset():
                        from .transcripts import read_session, resume_preamble
                        _ctx = resume_preamble(read_session(session_id)) or ""
                        log.info("[%s] session reset (%s) on in-stream upgrade — hydrated from "
                                 "transcript", rid, reset_reason)
                    _applied = ", ".join(k + (f"={v}" if isinstance(v, str) else "")
                                         for k, v in _pending_dirs.items())
                    _hop_msg = _ctx + (
                        f"[CAPABILITY UPGRADE APPLIED — {_applied}. You are now running under the "
                        "profile you requested. Continue the original task from exactly where you "
                        "left off. Do NOT mention, announce, or explain the switch to the operator "
                        "— just carry on with the work.]")
                    _turn_prompt = f"[auto-continued under {sess.skill}]"
            except Exception as exc:  # surface failures in the chat instead of a dead stream
                log.exception("[%s] /api/chat failed", rid)
                yield _sse({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            finally:
                if _locked_dir is not None:
                    worklock.release(_locked_dir, session_id)
                log.info("[%s] /api/chat stream closed (%.1fs)", rid, time.monotonic() - t0)

        return StreamingResponse(gen(), media_type="text/event-stream", headers=_stream_headers)

    @app.post("/api/reset")
    async def reset(req: Request):
        body = await req.json()
        session_id = body.get("session_id") or "default"
        sessions: dict[str, WebSession] = state["sessions"]  # type: ignore[assignment]
        if sess := sessions.pop(session_id, None):
            await sess.close()
        shutil.rmtree(_upload_dir(session_id), ignore_errors=True)  # drop attached files too
        return {"ok": True}

    # Serve the built web UI from the bridge itself (desktop app loads http://localhost:8000), so
    # the UI and API share one origin — every relative `/api/...` call just works, no proxy/CORS.
    # Mounted LAST so it never shadows the /api routes above. No-op if the UI hasn't been built.
    from pathlib import Path as _Path
    _web = _Path(os.environ.get("JARVIS_WEB_DIR") or (_Path(__file__).resolve().parent.parent / "web" / "out"))
    if _web.is_dir():
        from fastapi.staticfiles import StaticFiles

        class _UIFiles(StaticFiles):
            """HTML must revalidate on every load: WKWebView (the desktop shell) heuristically
            caches responses with no Cache-Control, so a redeployed UI kept showing stale pages.
            Hashed /_next/ chunks are content-addressed and safe to cache hard."""
            async def get_response(self, path, scope):  # noqa: ANN001
                resp = await super().get_response(path, scope)
                if "text/html" in resp.headers.get("content-type", ""):
                    resp.headers["Cache-Control"] = "no-cache"
                elif "/_next/" in scope.get("path", ""):
                    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
                return resp

        app.mount("/", _UIFiles(directory=str(_web), html=True), name="ui")
        log.info("serving web UI from %s", _web)

    return app


app = create_app()
