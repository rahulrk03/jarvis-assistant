"""Headless autonomous agent runs — Jarvis investigates while you're away.

``autonomous_run()`` fires a bounded one-shot agent turn under the assistant skill using
a system-generated, data-injected task prompt. The agent doesn't need tool calls (the
relevant data is in the prompt) so it produces findings in one fast, cheap pass.

Flow (called from ``run_scan_once`` in ``server.py``):
  1. ``build_auto_task`` snapshots the run log + recent audit errors + open TODOs.
  2. ``autonomous_run`` runs a Haiku turn under the assistant profile, bounded to
     AUTO_RUN_BUDGET USD and AUTO_RUN_TURNS turns.
  3. ``_extract_findings`` parses "Sir, I noticed…" bullets from the response.
  4. Findings are appended to ``pending.json`` so the NEXT session open surfaces them
     in the morning brief — "Sir, I noticed while you were away…".

JARVIS_AUTO_RUN=off  disables autonomous runs (defaults to on).
JARVIS_AUTO_RUN_BUDGET / JARVIS_AUTO_RUN_TURNS / JARVIS_AUTO_RUN_MODEL tune cost+depth.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path

log = logging.getLogger("jarvis.bridge")


def _digest(text: str) -> str:
    """Stable 8-hex content key — builtin hash() is salted per process, so persisted
    dedup/dismissal keys built from it broke on every bridge restart."""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]

# Budget ceiling per autonomous run (USD). Haiku at this ceiling is ~8-10 turns of work.
AUTO_RUN_BUDGET = float(os.environ.get("JARVIS_AUTO_RUN_BUDGET", "0.20"))
# Turn backstop — hard cut after this many tool calls even if under budget.
AUTO_RUN_TURNS  = int(os.environ.get("JARVIS_AUTO_RUN_TURNS", "8"))
# Model: Haiku is fast + cheap and good enough for structured health checks.
AUTO_RUN_MODEL  = os.environ.get("JARVIS_AUTO_RUN_MODEL", "claude-haiku-4-5")
# Max findings to emit per run (prevents noisy briefs).
MAX_FINDINGS = 3


def build_auto_task(workspace: Path, entries: list[dict]) -> str:
    """Build the autonomous task prompt with relevant context injected.

    Pulls recent errors from the audit entries and open items from the run log + notes, then
    injects them directly into the prompt. The agent can then answer in ONE pass without tool
    calls — fast, cheap, and reliable (no path confusion).
    """
    # Recent errors from the audit log.
    recent_errors = [
        e for e in entries[-100:]
        if e.get("is_error") and e.get("type") in (None, "turn")
    ][-5:]

    # Last few lines of the run log for open/unresolved context. The run log lives in the
    # repo's memory dir (run_log.MEMORY_DIR) — the old workspace-relative guesses pointed at
    # paths that never exist, so the scan silently ran without its main input.
    run_log_snip = ""
    from .skills_loader import MEMORY_DIR
    run_log_path = MEMORY_DIR / "run_log.md"
    try:
        lines = run_log_path.read_text(encoding="utf-8").splitlines()
        run_log_snip = "\n".join(lines[-20:])
    except Exception:  # noqa: BLE001
        pass

    # Open TODO / unresolved items from notes/
    open_items: list[str] = []
    notes_dir = workspace / "notes"
    if notes_dir.is_dir():
        for p in sorted(notes_dir.glob("*.md"))[:5]:
            try:
                text = p.read_text(encoding="utf-8")
                # Quick grep for unchecked boxes or TODO markers
                hits = [ln.strip() for ln in text.splitlines()
                        if re.search(r"\[ \]|TODO|OPEN|FOLLOW.?UP|unresolved", ln, re.I)]
                if hits:
                    open_items.append(f"**{p.name}**: " + "; ".join(hits[:3]))
            except Exception:  # noqa: BLE001
                pass

    parts: list[str] = []
    if recent_errors:
        parts.append("**Recent audit errors (last 5):**\n"
                     + json.dumps(recent_errors, indent=2)[:600])
    if run_log_snip:
        parts.append(f"**Recent run log (last 20 lines):**\n{run_log_snip}")
    if open_items:
        parts.append("**Open items found in notes/:**\n" + "\n".join(open_items))

    context = "\n\n".join(parts) if parts else "No recent errors or open notes found."

    return (
        "BACKGROUND HEALTH CHECK — You are Jarvis running proactively while the operator is away.\n\n"
        "Review the context below and surface anything worth flagging. Look for:\n"
        "- Recent failed runs that haven't been followed up\n"
        "- Tasks mentioned as open or unresolved\n"
        "- Any pattern suggesting something is broken or stale\n\n"
        f"{context}\n\n"
        "Report ONLY what genuinely stands out — 2 to 4 bullets, each starting exactly with "
        '"Sir, I noticed". If everything looks healthy, write a single line: "All clear."\n'
        "Keep the total response under 200 words. NO tool calls — the data is above."
    )


def _extract_findings(text: str) -> list[dict]:
    """Extract 'Sir, I noticed…' bullets from an autonomous run response.

    Parses the model's text for lines that contain real observations. Returns at most
    ``MAX_FINDINGS`` items so the brief doesn't get buried.
    """
    items: list[dict] = []
    for line in text.splitlines():
        line = line.strip().lstrip("-•*0123456789. ")
        if len(line) < 20:
            continue
        if re.match(r"all\s+clear", line, re.I):
            continue  # healthy — silent
        has_signal = bool(re.search(
            r"sir,?\s*i\s*noticed"
            r"|error|fail|broke|stale|open|unresolved|no\s+activit"
            r"|spike|alert|warn|not\s+follow",
            line, re.I,
        ))
        if not has_signal:
            continue
        # Normalise to "Sir, I noticed…" phrasing
        if not re.match(r"sir", line, re.I):
            line = f"Sir, I noticed: {line}"
        items.append({
            "priority": 2,
            "key": f"auto:{_digest(line)}",
            "text": line,
        })
        if len(items) >= MAX_FINDINGS:
            break
    return items


async def autonomous_run(workspace: Path, task: str) -> list[dict]:
    """Fire a bounded headless one-shot agent turn under the assistant skill.

    Uses the same ``build_options`` path as the normal web chat but runs headless (no
    user-facing SSE stream). Returns extracted findings; returns [] on any failure — a
    scan failure must never crash the server.
    """
    try:
        from claude_agent_sdk import AssistantMessage, TextBlock, query

        from .agent_runner import _as_stream, build_options
        from .chat import setup_for
        from .profiles import get_profile
        from .skills_loader import load_local_skill

        profile = get_profile("assistant")
        skill_ctx = load_local_skill(profile, workspace)
        setup = setup_for("assistant", workspace, "propose", False)
        options = build_options(
            profile=profile,
            skill_ctx=skill_ctx,
            cwd=workspace,
            mode="propose",
            allowed_tools=setup.allowed_tools,
            system_extra=setup.system_note,
            write_root=workspace,
            env=setup.env,
            effort="low",
            model=AUTO_RUN_MODEL,
            writes_unlocked=False,
            mcp_servers={},  # no MCP in background runs
        )
        options.max_turns = AUTO_RUN_TURNS
        options.max_budget_usd = AUTO_RUN_BUDGET

        texts: list[str] = []
        async for msg in query(prompt=_as_stream(task), options=options):
            if isinstance(msg, AssistantMessage):
                texts += [b.text for b in msg.content if isinstance(b, TextBlock)]

        findings = _extract_findings("\n".join(texts))
        log.info("autonomous run complete: %d findings", len(findings))
        return findings

    except Exception as exc:  # noqa: BLE001 — a scan failure must not kill the loop
        log.warning("autonomous run failed: %s", exc)
        return []
