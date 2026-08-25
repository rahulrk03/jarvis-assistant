"""Personal assistant job — general technical + non-technical help.

Unlike repo-targeting skills, this profile has no DB target, no PR plumbing, and no
propose/apply split. It runs the Claude Agent SDK loop inside a personal workspace dir
(JARVIS_WORKSPACE), with file writes confined there by the permission gate, plus web
search/fetch for anything that needs current information. Persistent personal context is
loaded from memory/ into the system prompt (see skills_loader.load_local_skill).

This is the generalization of the runtime: same harness, same mechanical write gate — just a
benign profile whose blast radius is a single scratch directory instead of prod infra.
"""
from __future__ import annotations

from pathlib import Path

from ..agent_runner import ECONOMY_NOTE, RunRequest, build_options, stream_agent
from ..profiles import Profile
from ..skills_loader import SkillContext

# Tools the agent may use. Writes (Write/Edit/MultiEdit) are auto-accepted by the CLI under the
# local-skill `acceptEdits` mode (set in build_options) and CONFINED to cwd = the workspace —
# escapes and `gh pr` are blocked by the CLI. Bash still works inside the workspace. WebSearch/
# WebFetch cover non-technical work. Mirrors chat.ASSISTANT_TOOLS so all front-ends behave alike.
TOOLS = ["Read", "Grep", "Glob", "Write", "Edit", "MultiEdit",
         "WebSearch", "WebFetch", "TodoWrite"]

OPERATOR_NOTE = """\
--- PERSONAL ASSISTANT CONTEXT (read this) ---
You are Jarvis, a personal assistant running autonomously (no human approves actions mid-run).
You help with BOTH technical work (code, debugging, research, automation) and non-technical work
(planning, drafting, organizing notes, answering questions).

Workspace & safety (mechanical, enforced by the permission layer — don't fight it):
- Your working directory is a personal workspace. You may create/edit files here freely; any
  write outside it is DENIED — don't retry such calls.
- You have NO database access and cannot open pull requests in this mode.
- Use WebSearch / WebFetch whenever a task needs current or external information.
- Persist durable facts (about the user, ongoing projects, decisions, preferences) by
  writing/updating Markdown under the workspace `notes/` directory, so future stateless runs
  pick them up. Check `notes/` at the start of a task that might already have context there.

On MATERIAL ambiguity — where a wrong assumption would waste effort or produce the wrong thing
(which target/file/client, destructive vs. safe, conflicting interpretations) — STOP and ask a
single focused question as your FINAL output rather than guessing; the operator re-triggers with
the answer. For trivial choices, pick a sensible default and note it in one line.

Finish with a concise, direct answer — no preamble. Use bullets/tables where they help.
"""


async def run(req: RunRequest, profile: Profile, checkout: Path, skill_ctx: SkillContext) -> dict:
    # For local skills, SkillContext.checkout IS the personal workspace (see load_local_skill):
    # it is both the agent's cwd and the gate's write_root, so writes can't escape it.
    workspace = checkout

    options = build_options(
        profile=profile,
        skill_ctx=skill_ctx,
        cwd=workspace,
        mode="propose",                 # no apply/propose split here; mode is informational
        allowed_tools=TOOLS,
        system_extra=OPERATOR_NOTE + "\n" + ECONOMY_NOTE,
        max_turns=req.max_turns,
        write_root=workspace,           # confine Edit/Write to the workspace
    )

    result = await stream_agent(options, req.prompt)

    return {
        "skill": profile.name,
        "status": "error" if result.is_error else "ok",
        "summary": result.text,
        "cost_usd": result.cost_usd,
        "subtype": result.subtype,
    }
