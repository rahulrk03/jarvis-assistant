"""The scheduler — Jarvis works while you're away.

An in-process asyncio loop (started by the bridge, which already runs as a login
KeepAlive agent) that polls the task ledger (`tasks.py`) and executes due tasks one at a
time as bounded headless agent runs — same `build_options` + permission gate as a web
turn, no SSE consumer. Writes stay confined to the workspace regardless of skill; gated
actions come back as an approval request in the ledger, never as a silent write.

Also seeds the standing system tasks (the nightly estate sweep) and recovers tasks left
"running" by a bridge restart. Serial execution on purpose: this is a laptop, and one
bounded job at a time keeps cost and load predictable.

Knobs: JARVIS_JOBS=off · JARVIS_JOBS_POLL_SECS · JARVIS_JOB_TIMEOUT · JARVIS_JOB_MODEL ·
JARVIS_ESTATE_SWEEP (schedule, default daily@06:30, off to disable).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from pathlib import Path

from . import estate, notify, tasks

log = logging.getLogger("jarvis.bridge")

POLL_SECS = float(os.environ.get("JARVIS_JOBS_POLL_SECS", "60"))
JOB_TIMEOUT = float(os.environ.get("JARVIS_JOB_TIMEOUT", "1800"))   # hard wall per job (s)
JOB_MODEL = os.environ.get("JARVIS_JOB_MODEL") or None              # None → global default
STALE_RUNNING_SECS = 2 * 3600.0

# A headless run can't click an Approve button — the agent signals a gated action instead.
APPROVAL_MARK = re.compile(r"^APPROVAL NEEDED:\s*(.+)", re.MULTILINE)
APPLY_BLOCK = re.compile(r"```apply-(?:sql|python)\b")
PR_URL = re.compile(r"https://github\.com/\S+/pull/\d+")

HEADLESS_NOTE = (
    "\n\nHEADLESS RUN — you are executing a queued task with no operator present. "
    "Work autonomously within your read/workspace permissions and END with a compact "
    "result summary (what you did / found, ≤6 bullets). Only pre-approved read-only "
    "git/gh command shapes run in this mode — an unexpected shell command will be DENIED; "
    "treat a denial as a gated action (do not retry or work around it). If completing the "
    "task needs a gated or risky action (DB write, destructive command, anything you'd "
    "normally confirm), do NOT attempt it: describe it on a single line starting exactly "
    "with 'APPROVAL NEEDED: ' and stop — the operator approves it from the morning brief. "
    "FOLLOW-THROUGH: if this task has a natural next step you promised or implied (e.g. "
    "review the PR you just opened), queue it yourself by emitting a fenced ```queue-job "
    "block containing JSON {\"prompt\": \"…\", \"skill\"?: \"…\", \"repo_path\"?: \"…\", "
    "\"when\"?: \"now\"|\"tonight\"} — do not leave promised work for the operator to re-ask."
)

# The SDK's can_use_tool transport errors ("Stream closed") on the headless query() path, so
# Bash can't be gated by the callback here — instead a curated command-prefix allowlist is
# auto-approved and EVERYTHING else is denied by default. This is the mechanical form of the
# "standing grant for read-only git/gh" — recon commands run free, mutations don't exist in
# the read set. The engineer set adds the PR flow (add/commit/push/pr create + test runners)
# and is only attached after the open_pr autonomy grant / operator approval at dispatch.
BASH_READ_ALLOW = (
    "Bash(git status:*)", "Bash(git log:*)", "Bash(git diff:*)", "Bash(git show:*)",
    "Bash(git branch:*)", "Bash(git remote:*)", "Bash(git rev-parse:*)",
    "Bash(gh pr list:*)", "Bash(gh pr view:*)", "Bash(gh pr diff:*)",
    "Bash(gh pr status:*)", "Bash(gh pr checks:*)",
    "Bash(gh issue list:*)", "Bash(gh issue view:*)", "Bash(gh run list:*)",
    "Bash(ls:*)", "Bash(wc:*)",
)
BASH_ENGINEER_ALLOW = (
    "Bash(git add:*)", "Bash(git commit:*)", "Bash(git push:*)", "Bash(git checkout:*)",
    "Bash(git restore:*)", "Bash(gh pr create:*)",
    "Bash(pytest:*)", "Bash(uv run pytest:*)", "Bash(npm test:*)", "Bash(npm run:*)",
    "Bash(make test:*)",
)
# Tools that write files — stripped for read-posture runs (a repo-pointed cwd + auto-approved
# Write would let edits land in the real repo; see run_headless postures).
_WRITE_TOOL_NAMES = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})


def enabled() -> bool:
    return os.environ.get("JARVIS_JOBS", "on").strip().lower() not in ("0", "off", "false", "no")


def _seed(workspace: Path, kind: str, prompt: str, sched: str, now: float | None,
          first_run_now: bool = True) -> None:
    """Idempotently queue one recurring system task; its first run fires immediately (so the
    brief has data today), then finish() recurs it on the schedule. ``first_run_now=False``
    waits for the first scheduled window instead — for tasks that spend agent tokens."""
    if sched in ("0", "off", "false", "no"):
        return
    now_f = time.time() if now is None else now
    if tasks.next_run(sched, now_f) is None:
        log.warning("system task %s: schedule %r unparseable — not scheduled", kind, sched)
        return
    # "running" counts too: a bridge restart mid-execution must not enqueue a second recurring
    # copy of the same system task (recover_stuck re-queues the interrupted one).
    if any(t.get("kind") == kind and t.get("status") in ("queued", "running")
           for t in tasks.list_tasks(workspace, limit=400)):
        return
    t = tasks.enqueue(workspace, prompt, schedule=sched, source="system", now=now)
    tasks.update_task(workspace, t["id"], kind=kind,
                      run_at=round(now_f if first_run_now else tasks.next_run(sched, now_f), 3))


def ensure_system_tasks(workspace: Path, now: float | None = None) -> None:
    """Seed the standing system tasks (idempotent): the nightly estate sweep, the periodic
    anomaly scan, and the night shift (the scan used to be its own loop in server startup;
    everything now rides this scheduler so there is ONE background execution path)."""
    _seed(workspace, "estate_sweep", "Nightly estate sweep (system task)",
          os.environ.get("JARVIS_ESTATE_SWEEP", "daily@06:30").strip().lower(), now)
    hours = float(os.environ.get("JARVIS_SCAN_INTERVAL_H", "6") or 0)
    if hours > 0:
        _seed(workspace, "scan", "Anomaly scan (system task)",
              f"every {max(1, round(hours))}h", now)
    # The overnight engineer — first firing waits for the night window (assessments cost
    # agent tokens; an immediate first run on every fresh workspace would surprise-bill).
    from . import night_shift
    _seed(workspace, "night_shift",
          "Night shift: assess estate repos and queue small fix PRs (system task)",
          night_shift.schedule(), now, first_run_now=False)
    # Weekly memory consolidation — also token-spending, also waits for its window.
    from . import consolidate as _consolidate
    _seed(workspace, "memory_consolidate",
          "Weekly memory consolidation (system task)",
          _consolidate.schedule(), now, first_run_now=False)
    # Weekly taste distillation (VISION Gap 1) — the twin's model of the operator.
    from . import taste as _taste
    _seed(workspace, "taste_update",
          "Weekly operator taste-profile distillation (system task)",
          _taste.schedule(), now, first_run_now=False)
    # The ticket watcher (VISION Gap 2) — only with Atlassian creds configured. First
    # firing immediate: a watch pass is cheap (one API call; drafts only on NEW tickets).
    from . import tickets as _tickets
    if _tickets.configured():
        _seed(workspace, "ticket_watch", "Jira ticket watch (system task)",
              _tickets.schedule(), now)
    # Standup prep — waits for its morning window.
    _seed(workspace, "standup", "Daily standup draft (system task)",
          _tickets.standup_schedule(), now, first_run_now=False)
    # The weekly opportunity pitch (VISION Gap 3) — waits for its window.
    from . import opportunity as _opportunity
    _seed(workspace, "opportunity", "Weekly opportunity pitch (system task)",
          _opportunity.schedule(), now, first_run_now=False)


def recover_stuck(workspace: Path, now: float | None = None) -> int:
    """Re-queue (once) tasks a crashed/restarted bridge left in 'running'; a second failure
    marks them errored so nothing loops forever."""
    now = time.time() if now is None else now
    n = 0
    for t in tasks.list_tasks(workspace, status="running", limit=400):
        if now - float(t.get("started") or 0) < STALE_RUNNING_SECS:
            continue
        if int(t.get("attempts") or 0) >= 2:
            tasks.update_task(workspace, t["id"], status="error", fresh=True,
                              summary="abandoned after a bridge restart (2 attempts)")
        else:
            tasks.update_task(workspace, t["id"], status="queued")
        n += 1
    return n


# --------------------------------------------------------------------------- execution

def _job_dir(workspace: Path) -> Path:
    d = workspace / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _first_line(text: str, limit: int = 180) -> str:
    for ln in (text or "").splitlines():
        if ln.strip():
            return ln.strip()[:limit]
    return ""


def _transcript(tid: str, prompt: str, response: str, cost: float | None = None) -> None:
    """Every task run is also a conversation: store it under the ``job-<id>`` session so the
    operator can open it from the Tasks drawer and keep talking about that specific piece of
    work (same transcript-resume path the History drawer uses). Never raises."""
    from .transcripts import append_turn
    append_turn(f"job-{tid}", prompt=prompt, response=response, cost=cost)


def _system_report(workspace: Path, tid: str, prompt: str, summary: str,
                   items: list[dict]) -> str:
    """Persist a system task's ACTUAL findings (not just the count) on the task record —
    report file + transcript. The brief is report-once, so without this a missed brief made
    the findings unrecoverable from the UI. Returns the report body."""
    lines = "\n".join(f"- {i.get('text', '')}" for i in items if i.get("text"))
    text = f"{summary}\n\n{lines}" if lines else f"{summary}\n\n(nothing flagged)"
    (_job_dir(workspace) / f"{tid}.md").write_text(
        f"# Task {tid}\n\n**Prompt:** {prompt}\n\n---\n\n{text}\n", encoding="utf-8")
    _transcript(tid, prompt, text)
    return text


async def run_headless(prompt: str, *, skill: str, cwd: Path, workspace: Path,
                       budget: float, model: str | None = None,
                       write_root: Path | None = None,
                       posture: str = "workspace") -> dict:
    """One bounded headless agent run. Returns {ok, text, cost, subtype}.

    posture — who may write what (the CLI auto-approves allowed tools and confines their
    writes to cwd, so the tool list + cwd ARE the write boundary headless):
      * "read":      no file-write tools at all + the read-only git/gh Bash allowlist.
                     For runs whose cwd is a REAL estate repo (repo-assistant).
      * "workspace": full local-skill tools (writes land in cwd = the workspace) + read Bash.
      * "engineer":  full tools with cwd = an isolated estate clone, + the PR-flow Bash set.
    """
    from claude_agent_sdk import AssistantMessage, ClaudeSDKClient, ResultMessage, TextBlock

    from .agent_runner import build_options
    from .chat import setup_for
    from .profiles import PROFILES, get_profile
    from .skills_loader import load_local_skill

    if skill not in PROFILES:
        skill = "assistant"
    profile = get_profile(skill)
    if not profile.local_skill:
        # Non-local skills need a repo checkout; headless keeps to local ones for now.
        profile, skill = get_profile("assistant"), "assistant"
    skill_ctx = load_local_skill(profile, workspace)
    setup = setup_for(skill, workspace, "propose", False)
    tools = list(setup.allowed_tools) + list(BASH_READ_ALLOW)
    if posture == "read":
        tools = [t for t in tools if t not in _WRITE_TOOL_NAMES]
    elif posture == "engineer":
        tools += list(BASH_ENGINEER_ALLOW)
    options = build_options(
        profile=profile, skill_ctx=skill_ctx, cwd=cwd, mode="propose",
        allowed_tools=tools, system_extra=setup.system_note + HEADLESS_NOTE,
        write_root=write_root or workspace, env=setup.env, effort=None,
        model=model or JOB_MODEL, writes_unlocked=False, mcp_servers={},
    )
    options.max_budget_usd = budget

    texts: list[str] = []
    cost: float | None = None
    ok, subtype = True, None
    # ClaudeSDKClient (the interactive path), NOT one-shot query(): the can_use_tool
    # transport errors "Stream closed" on the query() path in this SDK version, which
    # denies EVERY gated Bash call. The client path is what every web session uses, so
    # the gate demonstrably works there.
    client = ClaudeSDKClient(options=options)
    await client.connect()
    try:
        await client.query(prompt)
        async for msg in client.receive_response():
            if isinstance(msg, AssistantMessage):
                texts += [b.text for b in msg.content if isinstance(b, TextBlock)]
            elif isinstance(msg, ResultMessage):
                cost = getattr(msg, "total_cost_usd", None)
                subtype = getattr(msg, "subtype", None)
                ok = not getattr(msg, "is_error", False)
    finally:
        await client.disconnect()
    return {"ok": ok, "text": "\n".join(texts), "cost": cost, "subtype": subtype}


async def execute_task(workspace: Path, task: dict) -> dict | None:
    """Run one claimed task to a terminal state. Never raises."""
    tid = task["id"]
    try:
        if task.get("kind") == "scan":
            # The "Sir, I noticed…" anomaly pass (disk scan + bounded autonomous turn) —
            # findings land in pending.json for the next brief. Lazy import (server imports
            # this module lazily at startup, so no cycle at module load).
            from .server import run_scan_once
            found = await run_scan_once()
            summary = f"Anomaly scan: {len(found)} finding(s) noted."
            _system_report(workspace, tid, task["prompt"], summary, found)
            return tasks.finish(workspace, tid, ok=True, summary=summary)

        if task.get("kind") == "estate_sweep":
            doc = await asyncio.to_thread(estate.sweep)
            estate.write_sweep(workspace, doc)
            # The activity watcher rides the nightly sweep (its git walk is too slow for
            # a live brief open) — cache the scan for the brief to read for free.
            from . import activity
            act = await asyncio.to_thread(activity.scan, estate.load_registry())
            activity.write_cache(workspace, act)
            reachable = [p for p in doc["projects"] if p.get("reachable")]
            flagged = estate.brief_items(doc, now=doc["ts"], max_items=10)
            # Both feeds go straight to the attention queue — the brief reads one store.
            from . import attention
            attention.push(workspace, flagged + (act.get("items") or []))
            summary = (f"Estate sweep: {len(reachable)}/{len(doc['projects'])} projects "
                       f"reachable, {len(flagged)} item(s) flagged, "
                       f"{len(act.get('items') or [])} repetition candidate(s).")
            unreachable = [p for p in doc["projects"] if not p.get("reachable")]
            findings = flagged + (act.get("items") or []) + [
                {"text": f"Unreachable: {p.get('name') or p.get('path')}"} for p in unreachable]
            _system_report(workspace, tid, task["prompt"], summary, findings)
            return tasks.finish(workspace, tid, ok=True, summary=summary)

        if task.get("kind") == "memory_consolidate":
            # Weekly distillation: run log + graph history → memory/consolidated.md, which
            # rides the normal memory load into every system prompt. A model failure keeps
            # the previous digest (old knowledge beats none).
            from .consolidate import consolidate
            res = await consolidate()
            _system_report(workspace, tid, task["prompt"], res["summary"],
                           [{"text": res["summary"]}])
            return tasks.finish(workspace, tid, ok=res["ok"], summary=res["summary"])

        if task.get("kind") == "opportunity":
            # The weekly pitch — the twin initiates (VISION Gap 3). One idea, or honestly none.
            from . import attention, opportunity
            res = await opportunity.weekly_pitch(workspace, estate.load_registry())
            if res["item"]:
                attention.push(workspace, [res["item"]])
            body = ([{"text": res["summary"]}]
                    + ([{"text": f"Proposal: {res['pitch']['proposal']}"},
                        {"text": f"Build mandate: {res['pitch']['build_prompt']}"}]
                       if res["pitch"] else []))
            _system_report(workspace, tid, task["prompt"], res["summary"], body)
            return tasks.finish(workspace, tid, ok=res["ok"], summary=res["summary"])

        if task.get("kind") == "ticket_watch":
            # The twin watches his ticket queue: a new assigned Jira issue triggers a
            # draft leg (plan + architecture, parked for review) — VISION Gap 2.
            from . import attention, tickets
            res = await asyncio.to_thread(tickets.watch_once, workspace,
                                          estate.load_registry())
            if res["items"]:
                attention.push(workspace, res["items"])
            summary = (f"Ticket watch: {res['checked']} assigned, "
                       f"{len(res['new'])} new → drafting {', '.join(res['new'])}."
                       if res["new"] else
                       f"Ticket watch: {res['checked']} assigned, nothing new.")
            return tasks.finish(workspace, tid, ok=True, summary=summary)

        if task.get("kind") == "standup":
            from . import attention, tickets
            res = await tickets.compose_standup(workspace, estate.load_registry())
            if res["text"]:
                _system_report(workspace, tid, task["prompt"], res["summary"],
                               [{"text": res["text"]}])
                attention.push(workspace, [{
                    "priority": 2, "key": f"standup:{time.strftime('%Y-%m-%d')}",
                    "open": "tasks",
                    "text": "Your standup draft is ready — tap to open it.",
                }])
            return tasks.finish(workspace, tid, ok=res["ok"], summary=res["summary"])

        if task.get("kind") == "taste_update":
            # The twin studies its operator: distill his commit corpus + PR verdicts +
            # communication style into memory/taste.md (rides every future run).
            from . import taste
            res = await taste.update_profile(estate.load_registry(), workspace)
            _system_report(workspace, tid, task["prompt"], res["summary"],
                           [{"text": res["summary"]}])
            return tasks.finish(workspace, tid, ok=res["ok"], summary=res["summary"])

        if task.get("kind") == "night_shift":
            # The overnight engineer: bounded read-only assessment per rotated repo → a
            # repo-engineer fix task per confident finding. The engineer legs run through
            # the EXISTING gated path below (open_pr grant or parked approval), and their
            # results ride the same overnight report as any queued task.
            from . import night_shift
            # Learn from last night first: which tracked PRs got merged (confidence) or
            # closed unmerged (back off) — closures past the margin pause that repo.
            recon = await asyncio.to_thread(night_shift.reconcile_prs, workspace)
            findings: list[dict] = []
            for url in recon["merged"]:
                findings.append({"text": f"You merged my PR {url} — noted, confidence up."})
            for url in recon["closed"]:
                findings.append({"text": f"My PR {url} was closed unmerged — I'll go easier "
                                         "on that repo."})
            paused = night_shift.paused_repos(workspace)
            if paused:
                findings.append({"text": "Paused for repeated unmerged closures: "
                                         + ", ".join(Path(p).name for p in sorted(paused))
                                         + " (a merge, or 'night': true intent, re-enables)."})
            repos = night_shift.pick_repos(estate.load_registry(), workspace)
            queued = 0
            for p in repos:
                try:
                    res = await asyncio.wait_for(
                        run_headless(night_shift.assess_prompt(p["name"]),
                                     skill="repo-assistant",
                                     cwd=Path(p["path"]).expanduser(), workspace=workspace,
                                     budget=night_shift.assess_budget(), posture="read"),
                        timeout=JOB_TIMEOUT)
                except Exception as exc:  # noqa: BLE001 — one bad repo must not end the shift
                    log.warning("night shift: assessment of %s failed: %s", p["name"], exc)
                    findings.append({"text": f"{p['name']}: assessment failed ({type(exc).__name__})"})
                    continue
                finally:
                    night_shift.mark_assessed(workspace, p["path"])
                # The window closing mid-shift pauses the WHOLE shift until the reset —
                # burning the remaining repos on guaranteed limit errors helps nobody.
                from . import limits
                if limits.is_limit_hit(res["text"], cost=res["cost"]):
                    run_at = limits.defer_until(res["text"])
                    log.info("night shift %s deferred to %s (usage limit)", tid,
                             time.strftime("%H:%M", time.localtime(run_at)))
                    return tasks.update_task(
                        workspace, tid, status="queued", run_at=round(run_at, 3),
                        deferred=True,
                        attempts=max(0, int(task.get("attempts") or 1) - 1),
                        summary=f"usage limit hit mid-shift — resuming at "
                                f"{time.strftime('%H:%M', time.localtime(run_at))}")
                fix = night_shift.parse_fix(res["text"]) if res["ok"] else None
                if fix and queued < night_shift.max_fixes():
                    ft = tasks.enqueue(workspace, fix["prompt"], skill="repo-engineer",
                                       repo_path=p["path"], budget=night_shift.fix_budget(),
                                       source=f"night:{tid}")
                    queued += 1
                    findings.append({"text": f"{p['name']}: queued fix “{fix['title']}” "
                                             f"(task {ft['id']})"})
                elif fix:
                    findings.append({"text": f"{p['name']}: found “{fix['title']}” but the "
                                             "nightly fix cap is reached — resurfacing tomorrow"})
                else:
                    findings.append({"text": f"{p['name']}: "
                                             + ("nothing worth a PR tonight" if res["ok"]
                                                else "assessment errored")})
            summary = (f"Night shift: assessed {len(repos)} repo(s), "
                       f"queued {queued} fix task(s).")
            _system_report(workspace, tid, task["prompt"], summary, findings)
            return tasks.finish(workspace, tid, ok=True, summary=summary)

        cwd = workspace
        rp = task.get("repo_path")
        if rp and Path(rp).expanduser().is_dir():
            cwd = Path(rp).expanduser()
        skill = task.get("skill") or ("repo-assistant" if rp else "assistant")
        # Posture picks the write boundary (see run_headless): a real estate repo as cwd
        # must never get write tools; only the engineer's isolated clone may be written.
        posture = "read" if rp else "workspace"
        write_root = None
        prompt = task["prompt"]
        if skill == "repo-engineer":
            # PR-bound change: needs a target project, and headless dispatch is gated on the
            # open_pr autonomy grant — no grant, no silent PR; the task parks for approval
            # instead (approving re-queues it with `approved`, which bypasses this check —
            # the approval WAS the grant for this one task).
            if not rp:
                return tasks.finish(workspace, tid, ok=False,
                                    summary="repo-engineer task needs a repo_path")
            from .autonomy import decide
            if not task.get("approved") and decide("open_pr") != "allow":
                parked = tasks.finish(
                    workspace, tid, ok=True, summary=f"PR change on {Path(rp).name} awaits "
                    "your go-ahead (no standing open_pr grant).",
                    needs_approval=f"Open a PR on {Path(rp).name}: {task['prompt'][:300]}")
                # Shadow: record Jarvis's own predicted verdict before the operator sees it.
                if parked is not None:
                    from . import shadow
                    await shadow.predict(workspace, parked)
                return parked
            clone = await asyncio.to_thread(estate.engineer_clone, rp, workspace, tid)
            cwd = write_root = clone["path"]
            posture = "engineer"
            from . import taste
            prompt = (f"{task['prompt']}\n\n[Your isolated clone of {Path(rp).name} is your "
                      f"cwd, on branch {clone['branch']}; origin → {clone['origin']}. Follow "
                      "the repo-engineer contract: change → verify → push → gh pr create → "
                      "report the PR URL.]" + taste.engineer_note())
        result = await asyncio.wait_for(
            run_headless(prompt, skill=skill, cwd=cwd, workspace=workspace,
                         budget=float(task.get("budget") or tasks.DEFAULT_BUDGET),
                         write_root=write_root, posture=posture),
            timeout=JOB_TIMEOUT)

        # The escalation ladder: a failed standard-tier run gets ONE retry on the deep
        # model — sometimes the fix is more brain, not a different approach. The outcome
        # lands in the arm ledger, which feeds the router's history overlay (shapes that
        # only resolve on deep get routed there upfront next time). Limit hits defer, not
        # escalate; governor exhaustion isn't a capability problem either.
        from . import limits
        if (not result["ok"] and not limits.is_limit_hit(result["text"], cost=result["cost"])
                and "budget" not in str(result.get("subtype") or "")
                and os.environ.get("JARVIS_ESCALATE", "on").lower() not in ("0", "off", "false", "no")):
            from .approaches import record as record_arm
            from .model_router import deep_model
            deep = deep_model()
            log.info("job %s failed on the standard tier — escalating once to %s", tid, deep)
            retry = await asyncio.wait_for(
                run_headless(prompt, skill=skill, cwd=cwd, workspace=workspace,
                             budget=float(task.get("budget") or tasks.DEFAULT_BUDGET),
                             write_root=write_root, posture=posture, model=deep),
                timeout=JOB_TIMEOUT)
            record_arm(workspace, skill, task["prompt"],
                       f"model-tier escalation to {deep}", ok=retry["ok"])
            if retry["ok"]:
                retry["cost"] = round((retry.get("cost") or 0) + (result.get("cost") or 0), 6)
                retry["model"] = deep
                result = retry
                result["escalated"] = True
            # A failed retry keeps the ORIGINAL result — clearer diagnostics than the echo.

        text = result["text"]
        # A rate-limited run is a DELAY, not a failure: re-queue for just after the
        # advertised reset instead of erroring the task out of the night's queue.
        # Bounded (MAX_DEFERS) so a false positive can never loop paid runs forever, and a
        # defer refunds the claim's attempt — it must not consume the crash-retry budget.
        from . import limits
        if limits.is_limit_hit(text, cost=result["cost"]):
            defers = int(task.get("defers") or 0) + 1
            if defers > limits.MAX_DEFERS:
                return tasks.finish(workspace, tid, ok=False,
                                    summary=f"still rate-limited after {limits.MAX_DEFERS} "
                                            "deferrals — giving up on this task")
            run_at = limits.defer_until(text)
            log.info("job %s deferred to %s (usage limit, defer %d/%d)", tid,
                     time.strftime("%H:%M", time.localtime(run_at)), defers, limits.MAX_DEFERS)
            return tasks.update_task(
                workspace, tid, status="queued", run_at=round(run_at, 3),
                defers=defers, deferred=True,
                attempts=max(0, int(task.get("attempts") or 1) - 1),
                summary=f"usage limit hit — deferred to "
                        f"{time.strftime('%H:%M', time.localtime(run_at))}")
        (_job_dir(workspace) / f"{tid}.md").write_text(
            f"# Task {tid}\n\n**Prompt:** {task['prompt']}\n\n---\n\n{text}\n",
            encoding="utf-8")
        _transcript(tid, task["prompt"], text, result["cost"])
        # Follow-through: a headless run may queue its own next step (```queue-job blocks), so
        # promised follow-ups ("once the PR opens, review it") happen without being asked again.
        for _spec in tasks.parse_queue_blocks(text):
            _qt = tasks.enqueue_spec(workspace, _spec, source=f"job:{tid}")
            log.info("job %s queued follow-up %s (%s)", tid, _qt["id"], _qt["prompt"][:60])
        m = APPROVAL_MARK.search(text)
        needs = m.group(1).strip() if m else ("Proposed gated change awaiting your approval."
                                              if APPLY_BLOCK.search(text) else None)
        summary = _first_line(m.group(1) if m else text) or task["prompt"][:120]
        if result.get("escalated"):
            summary = f"(resolved on {result.get('model') or 'the deep tier'} after escalation) " + summary
        _pr_urls = PR_URL.findall(text)
        if not needs and _pr_urls:
            # The run's OWN PR is stated last; earlier URLs are usually references to others.
            pr_url = _pr_urls[-1]
            summary = f"PR opened: {pr_url} — {summary}"[:200]
            # Outcome loop: a night-sourced fix's PR is tracked so later shifts learn
            # whether the operator merged it (assess more) or closed it (back off).
            if str(task.get("source") or "").startswith("night:") and task.get("repo_path"):
                from . import night_shift
                night_shift.record_pr(workspace, task["repo_path"], pr_url)
        # Feed the flywheel: queued runs are runs too.
        try:
            from .audit import record
            from .run_log import append_run_log
            record(session_id=f"job-{tid}", skill=skill, prompt=task["prompt"],
                   done={"cost": result["cost"], "is_error": not result["ok"],
                         "subtype": result["subtype"]})
            append_run_log(skill=skill, prompt=task["prompt"], summary=summary,
                           is_error=not result["ok"], subtype=result["subtype"],
                           cost=result["cost"], turns=None)
        except Exception:  # noqa: BLE001 — bookkeeping must not fail the task
            log.warning("job %s: audit/run-log write failed", tid, exc_info=True)
        finished = tasks.finish(workspace, tid, ok=result["ok"], summary=summary,
                                cost=result["cost"], needs_approval=needs)
        if needs and finished is not None:
            from . import shadow
            await shadow.predict(workspace, finished)
        return finished
    except asyncio.TimeoutError:
        return tasks.finish(workspace, tid, ok=False, summary="hit the job wall-clock limit")
    except Exception as exc:  # noqa: BLE001 — one bad task must not kill the loop
        log.warning("job %s failed: %s", tid, exc)
        return tasks.finish(workspace, tid, ok=False, summary=f"{type(exc).__name__}: {exc}")


def _notify_result(task: dict | None) -> None:
    if not task:
        return
    status = task.get("status")
    if status == "needs_approval":
        notify.send("Approval needed", (task.get("approval") or task.get("summary") or "")[:200]
                    + " — open Jarvis to approve.")
    elif status == "queued" and task.get("deferred"):
        return  # a limit deferral is neither complete nor failed — no notification
    elif status in ("done", "queued"):  # queued = a recurring task that just completed a run
        cost = task.get("cost")
        tail = f" (${cost:.2f})" if isinstance(cost, (int, float)) else ""
        body = task.get("summary") or task.get("last_summary") or task.get("prompt", "")
        notify.send("Task complete" + tail, body[:200])
    elif status == "error":
        notify.send("Task failed", (task.get("summary") or task.get("prompt", ""))[:200])


async def scheduler_loop(workspace: Path) -> None:
    """Poll → claim → execute, forever. Started once from the bridge startup hook."""
    ensure_system_tasks(workspace)
    recover_stuck(workspace)
    log.info("job scheduler on · poll=%ss · timeout=%ss", int(POLL_SECS), int(JOB_TIMEOUT))
    while True:
        try:
            for t in tasks.due_tasks(workspace):
                claimed = tasks.claim(workspace, t["id"])
                if not claimed:
                    continue
                log.info("job %s starting (%s)", t["id"], t["prompt"][:80])
                done = await execute_task(workspace, claimed)
                _notify_result(done)
                # The overnight report rides the attention queue: fresh completions become
                # report-once items, parked approvals become sticky ones (they re-surface
                # until decided; approve/deny removes them).
                from . import attention
                attention.push(workspace, tasks.overnight_items(workspace))
        except Exception as exc:  # noqa: BLE001 — the loop must survive anything
            log.warning("scheduler loop error: %s", exc)
        await asyncio.sleep(POLL_SECS)
