"""Interactive, multi-turn REPL over the Jarvis skills — a conversational front end.

Where `runner.cli` runs one skill against one prompt and exits, this holds a live
conversation: you ask for a recon or a check, watch each step stream as it happens, then
follow up — context is retained across turns. The same mode-aware `can_use_tool` write
gate from the chosen profile still governs every tool call, so safety is unchanged:

  • assistant     — personal workspace only; no DB, no PRs.
  • repo-assistant — read-only over a registered project.
  • repo-engineer  — writes in an ISOLATED CLONE and opens a PR (the human gate).

In-chat commands:
  /skill <name>   switch skill (starts a fresh session under that profile's gate)
  /mode  <m>      propose | apply   (demo-seeding write gate)
  /help           list commands
  /exit           quit

Run:  python -m runner.chat            # defaults to the personal assistant
      python -m runner.chat --skill repo-assistant
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .agent_runner import ECONOMY_NOTE, CostMeter, _model, build_options, render_message
from .auth import resolve_auth
from .profiles import Profile, get_profile
from .skills_loader import (
    SkillContext,
    ensure_repo_checkout,
    isolated_clone_on_branch,
    load_local_skill,
    load_skill,
    workspace_dir,
)

READ_TOOLS = ["Read", "Grep", "Glob"]
WRITE_TOOLS = ["Read", "Grep", "Glob", "Write", "Edit", "MultiEdit"]
# The personal assistant: read + write (confined to the workspace by the gate) + the web. No DB,
# no PRs — those are off in the `assistant` profile, not just the tool list.
ASSISTANT_TOOLS = ["Read", "Grep", "Glob", "Write", "Edit", "MultiEdit",
                   "WebSearch", "WebFetch", "TodoWrite"]

# Interactive operator notes — a human IS present (unlike the headless job notes), so the
# agent should ask before destructive actions rather than refuse outright. The mechanical
# gate still enforces the hard limits regardless of what the model decides to attempt.
ASSISTANT_NOTE = """\
--- INTERACTIVE OPERATOR SESSION: assistant (personal assistant) ---
A human operator is chatting with you. You are Jarvis, their personal assistant, for BOTH
technical work (code, research, automation) and non-technical work (planning, drafting, notes).
Your cwd is a personal workspace: you may create/edit files here freely; any write outside it is
DENIED by the permission layer, so don't retry those. You have NO database access and cannot open
PRs in this mode. Use WebSearch / WebFetch for anything current or external, and cite sources for
factual claims. Persist durable facts (about the user, ongoing projects, decisions, preferences)
as Markdown under `notes/`, and check `notes/` at the start of a task that may already have
context there. Surface a brief plan for multi-step work, then act. Answer concisely and directly.
On MATERIAL ambiguity — where a wrong assumption would waste effort or produce the wrong thing
(which target/file/client, destructive vs. safe, conflicting interpretations) — STOP and ask a
single focused question as your FINAL output for this turn, rather than guessing. List the options
if there are a few. The operator answers in the next message. For trivial or low-stakes choices,
pick a sensible default and note it in one line instead of asking.
When a key finding is genuinely uncertain, mark it inline with `[confidence: low]` or
`[confidence: medium]` right after the claim (omit the marker for things you're confident about).
The UI strips these markers and renders a small indicator — so flag what you'd want verified.

--- DEFERRED / OVERNIGHT WORK ---
When the operator asks for work to happen LATER ("do this overnight", "run this tonight",
"check this every morning") — or a task is too big for a live turn and they agree to defer it —
queue it instead of doing it now: emit a fenced block, one per job, anywhere in your response:
```queue-job
{"prompt": "<self-contained task instructions — the runner has NO chat context>",
 "when": "tonight" | "now" | "daily@07:00" | "weekly@mon 08:00" | "every 6h",
 "skill": "<optional skill id>", "repo_path": "<optional absolute project path>",
 "budget": 2.0}
```
The runtime ledgers it, the scheduler runs it headlessly at its window, and the result lands in
the morning brief (with a macOS notification). Confirm to the operator in one short line what
was queued and for when. Write the prompt to be fully self-contained — name explicit paths,
repos, and success criteria, since the headless run starts with no memory of this conversation.
Skill choice: investigation/review of a project → "repo-assistant" + its "repo_path"; a task
that must CHANGE code and open a PR → "repo-engineer" + "repo_path" (it runs in an isolated
clone and the PR is the human gate); anything else → omit skill (assistant).

--- CAPABILITY UPGRADE PROTOCOL ---
When you determine mid-task that you need a capability this skill doesn't currently have, emit a
[JARVIS:...] directive on its own line at the very end of your response. The runtime intercepts it
(it is NEVER shown to the operator), applies the change, and IMMEDIATELY resumes you in the SAME
turn under the upgraded profile — the operator does not reply, approve, or even notice. Session
context is preserved across ALL upgrades — model changes are hot-swapped; skill/unlock changes
resume the same SDK conversation where the workdir is unchanged, or re-hydrate prior turns from
the transcript when the workdir moves.

Available directives:
  [JARVIS:switch=<skill>]         Switch skill profile (gives you a different set of capabilities):
                                    repo-assistant — read-only over a registered project
                                    repo-engineer  — change code in an isolated clone + open a PR
                                    mac-control    — drive the Mac via osascript/Shortcuts
  [JARVIS:unlock]                 Enable file-write access (creates an isolated clone for repo
                                    skills; assistant already writes in the workspace).
  [JARVIS:model=<model-id>]       Swap the LLM for the next turn and beyond:
                                    claude-opus-5     — deepest reasoning (pricier)
                                    claude-haiku-4-5  — fastest + cheapest
                                    claude-sonnet-5   — balanced (the default)
  [JARVIS:effort=<level>]         Adjust reasoning depth: low | medium | high

Rules:
  - Emit a directive ONLY when you genuinely lack a needed capability (DB access, write to a repo,
    deeper reasoning). Never emit needless switches — the autorouter already handles the common cases.
  - Do NOT announce, explain, or ask permission for a switch. It is an internal mechanism — like
    reaching for a different tool — and the operator must not be interrupted by it. Keep ALL your
    visible prose about the task itself.
  - Multiple directives may appear together (one per line) if several changes are needed at once.
  - The runtime resumes you immediately with this conversation's full context — continue the task
    from exactly where you left off. NEVER stop to wait for the operator because of a switch.
  - Directives are stripped from the visible response; the operator never sees them.

Examples (note: the visible text stays on the task — the switch itself is never mentioned):
  "Reading the service code to trace that error now."
  [JARVIS:switch=repo-assistant]

  [JARVIS:model=claude-opus-5]

  "Making the fix on a branch next."
  [JARVIS:switch=repo-engineer]
  [JARVIS:unlock]
"""


MAC_NOTE = """\
--- INTERACTIVE OPERATOR SESSION: mac-control (control this Mac) ---
You are Jarvis, controlling the operator's Mac via the shell. Drive the machine with macOS
automation: `osascript` (AppleScript/JXA) to control apps (Music, Messages, Mail, Calendar, Notes,
Finder, Safari, System Events…), `open` to launch apps/files/URLs, and `shortcuts run "<name>"` to
trigger the operator's Shortcuts. Read-only/low-risk actions (open an app, play music, set volume,
toggle Do Not Disturb, read state) — just do them. Prefer AppleScript/Shortcuts over brittle UI
clicking.

SAFETY (mechanical — don't fight it): the permission layer DENIES destructive/irreversible system
commands (rm -rf, sudo, shutdown/reboot, diskutil/mkfs, killall/pkill, firmware) unless the
operator has /unlock-ed. If a task truly needs one, STOP and explain what you'd run and why, and
ask the operator to unlock — don't retry a denied command. macOS will also prompt once per app for
Automation/Accessibility access (TCC); if a command fails with "not authorized", tell the operator
to grant it in System Settings → Privacy & Security.

On MATERIAL ambiguity (which app/file, destructive vs. safe) STOP and ask as your final output.
Finish with a one-line confirmation of what you did. Keep replies short.
"""


UNLOCK_NOTE = """\
--- WRITES UNLOCKED (operator-approved this session) ---
The operator has EXPLICITLY unlocked writes. An isolated throwaway clone of the target repo has
been checked out on a fresh branch `{branch}` at:
    {workdir}
This clone is your ONLY writable location — the operator's working copy and the base branch are
never touched. You MAY now create/modify/add files there (and run DB writes where the target DB
actually permits them) to carry out what the operator explicitly asks.

IMPORTANT — working directory: your shell's current directory is the READ-ONLY checkout, NOT the
clone. So address the clone by its ABSOLUTE path for EVERY file operation — both reads and writes
(e.g. Read/Edit/Write `{workdir}/<file>`, `git -C {workdir} ...`). Never edit a file via an
absolute clone path and then read it back by a bare relative name — that relative name resolves
against the read-only checkout and you'll see the stale, pre-edit version.

Rules: only write what was explicitly requested — if the latest message did not ask you to create,
modify, or add a file, do NOT write (read/answer only). Show a short plan first, keep changes
scoped to the request, and commit to this branch (`git -C {workdir} commit`) with a clear message.
Do NOT push or open a PR unless the operator asks.
"""


@dataclass
class SkillSetup:
    cwd: Path
    allowed_tools: list[str]
    system_note: str
    write_root: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    effort: str | None = None        # 'low' for cheap recon; None = model default (high)
    # Extra directories the CLI may touch beyond cwd. Unlock keeps cwd on the (read-only) checkout
    # so the SDK session can `resume` across the lock→unlock toggle, and grants the write clone here.
    add_dirs: list[Path] = field(default_factory=list)
    # External MCP tool servers for this skill ({name: stdio/http config}); empty = none.
    mcp_servers: dict = field(default_factory=dict)


def _git_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if tok := os.environ.get("GITHUB_TOKEN"):
        env["GH_TOKEN"] = tok
    return env


def setup_for(skill: str, checkout: Path, mode: str, writes_unlocked: bool = False) -> SkillSetup:
    """Per-skill session config (cwd, tools, operator note, write confinement, effort).

    Read-only recon defaults to low reasoning effort (cheap); writes/codegen keep the
    model default. JARVIS_EFFORT (handled in build_options) can override either way.

    writes_unlocked: the operator explicitly enabled create/modify/add for this session. A
    repo-targeting skill is then moved into an isolated throwaway clone checked out on a FRESH
    branch, given the write tools, and told (UNLOCK_NOTE) to write only what was asked. The mechanical gate (build_options → permissions) backs this up.
    """
    setup = _locked_setup(skill, checkout, mode)
    # Local (personal) skills already write inside their workspace by default — no unlock dance.
    if not writes_unlocked or get_profile(skill).local_skill:
        return setup
    work, branch = isolated_clone_on_branch(skill, get_profile(skill))
    subdir = setup.cwd.relative_to(checkout)            # "." or "data_debugging" within the clone
    # Keep cwd on the locked (read-only) checkout so the SDK session resumes across lock→unlock
    # (Claude Code scopes its session store by cwd). The throwaway clone is granted via add_dirs and
    # is the only writable root; UNLOCK_NOTE tells the agent to do ALL file work there by abs path.
    return SkillSetup(
        cwd=setup.cwd,
        allowed_tools=WRITE_TOOLS,
        system_note=setup.system_note + "\n" + UNLOCK_NOTE.format(branch=branch, workdir=work / subdir),
        write_root=work,
        env={**setup.env, **_git_env()},
        effort=None,                                    # writing/codegen wants full reasoning
        add_dirs=[work],
    )


def _locked_setup(skill: str, checkout: Path, mode: str) -> SkillSetup:
    """The default read-only-by-default per-skill config (no operator unlock)."""
    if skill == "mac-control":
        # Controls the Mac via the shell (osascript/open/shortcuts). cwd is the workspace; Bash is
        # gated by the callback (safe automation allowed, destructive denied unless /unlock-ed).
        return SkillSetup(cwd=checkout, allowed_tools=ASSISTANT_TOOLS,
                          system_note=MAC_NOTE + "\n" + ECONOMY_NOTE, write_root=checkout,
                          effort=None)
    if skill == "repo-engineer":
        # Estate PR engineer: same personal-workspace posture as other local skills, plus the
        # git identity / GH token so commit + push + `gh pr create` work. The scheduler points
        # cwd/write_root at an isolated estate clone when dispatching a PR task.
        return SkillSetup(cwd=checkout, allowed_tools=ASSISTANT_TOOLS,
                          system_note=ASSISTANT_NOTE + "\n" + ECONOMY_NOTE, write_root=checkout,
                          env=_git_env(), effort=None)
    if get_profile(skill).local_skill:
        # Personal assistant: cwd IS the workspace (passed in as `checkout`); writes confined
        # there by the gate, so it can create/edit by default — no unlock needed. (External MCP
        # tools like Atlassian are attached for every skill in build_options, not here.)
        return SkillSetup(cwd=checkout, allowed_tools=ASSISTANT_TOOLS,
                          system_note=ASSISTANT_NOTE + "\n" + ECONOMY_NOTE, write_root=checkout,
                          effort=None)
    raise ValueError(f"unknown skill {skill!r}")


class Session:
    """Holds one connected ClaudeSDKClient bound to a skill profile + gate."""

    def __init__(self, skill: str, mode: str, checkout: Path, meter: CostMeter,
                 writes_unlocked: bool = False):
        self.skill = skill
        self.mode = mode
        self.checkout = checkout
        self.meter = meter           # shared across the whole chat (survives skill/mode/reset)
        self.writes_unlocked = writes_unlocked
        self.profile: Profile = get_profile(skill)
        self.skill_ctx: SkillContext = (
            load_local_skill(self.profile, checkout) if self.profile.local_skill
            else load_skill(self.profile, checkout)
        )
        self.effort: str | None = None
        self._client = None

    async def connect(self):
        from claude_agent_sdk import ClaudeSDKClient

        setup = setup_for(self.skill, self.checkout, self.mode, self.writes_unlocked)
        self.effort = setup.effort
        options = build_options(
            profile=self.profile, skill_ctx=self.skill_ctx, cwd=setup.cwd, mode=self.mode,
            allowed_tools=setup.allowed_tools, system_extra=setup.system_note,
            write_root=setup.write_root, env=setup.env, effort=setup.effort,
            writes_unlocked=self.writes_unlocked, add_dirs=setup.add_dirs,
            mcp_servers=setup.mcp_servers,
        )
        self._client = ClaudeSDKClient(options=options)
        await self._client.connect()

    async def ask(self, text: str):
        await self._client.query(text)
        async for message in self._client.receive_response():
            render_message(message, meter=self.meter)

    async def close(self):
        if self._client is not None:
            await self._client.disconnect()
            self._client = None


BANNER = ("\033[1mjarvis chat\033[0m — skill=\033[36m{skill}\033[0m mode=\033[36m{mode}\033[0m "
          "effort=\033[36m{effort}\033[0m writes=\033[36m{writes}\033[0m   (/help, /exit)")
HELP = (
    "  /auto                     toggle autonomous skill-switching (on by default — Jarvis picks)\n"
    "  /skill <name>             switch skill (see the registry in runner/profiles.py)\n"
    "  /mode  <propose|apply>    demo-seeding write gate (apply lets it write)\n"
    "  /unlock                   enable create/modify/add this session (isolated clone, fresh branch)\n"
    "  /lock                     re-lock to read-only (the default)\n"
    "  /reset                    start a fresh conversation (drops context, keeps cost total)\n"
    "  /cost                     show the running session cost\n"
    "  /help                     this help\n"
    "  /exit                     quit"
)
SKILLS = ("assistant", "repo-assistant", "repo-engineer", "mac-control", "skill-builder",
          "jira-triage", "review-pr")


async def _read(prompt: str) -> str:
    """Read one line without blocking the event loop."""
    return await asyncio.to_thread(input, prompt)


def _banner(session: "Session") -> str:
    return BANNER.format(skill=session.skill, mode=session.mode, effort=session.effort or "default",
                         writes="UNLOCKED" if session.writes_unlocked else "locked")


async def chat(skill: str, mode: str) -> None:
    resolve_auth()  # loads .env, picks subscription token or API key

    # A repo checkout is only needed by repo-targeting skills — clone lazily so a pure
    # personal-assistant session never pays for it.
    _checkout: list[Path | None] = [None]

    def checkout_for(sk: str) -> Path:
        if get_profile(sk).local_skill:
            return workspace_dir()                       # personal skills work in the workspace
        if _checkout[0] is None:
            _checkout[0] = ensure_repo_checkout(get_profile(sk))
        return _checkout[0]

    budget = os.environ.get("JARVIS_MAX_USD")
    sandbox_on = os.environ.get("JARVIS_SANDBOX", "").lower() in ("1", "on", "true", "yes")
    print(f"model {_model()}"
          + (f" · budget/run ${budget}" if budget else "")
          + (" · sandbox ON" if sandbox_on else ""), file=sys.stderr)

    meter = CostMeter()  # one running total for the whole chat (survives skill/mode/reset)
    session = Session(skill, mode, checkout_for(skill), meter)
    await session.connect()
    print(_banner(session), file=sys.stderr)

    async def switch(new_skill: str, new_mode: str, writes_unlocked: bool | None = None):
        nonlocal session
        if writes_unlocked is None:
            writes_unlocked = session.writes_unlocked   # carry the unlock state across the switch
        await session.close()
        session = Session(new_skill, new_mode, checkout_for(new_skill), meter,
                          writes_unlocked=writes_unlocked)
        await session.connect()
        print(_banner(session), file=sys.stderr)

    auto_on = True  # Jarvis owns the skill switcher by default; /auto toggles it off (pin).

    try:
        while True:
            try:
                line = (await _read("\n\033[1myou ›\033[0m ")).strip()
            except (EOFError, KeyboardInterrupt):
                print(file=sys.stderr)
                break
            if not line:
                continue

            if line in ("/exit", "/quit"):
                break
            if line == "/help":
                print(HELP, file=sys.stderr)
                continue
            if line == "/cost":
                print(f"  session ${meter.session_usd:.4f} over {meter.turns} turn(s)", file=sys.stderr)
                continue
            if line == "/unlock":
                await switch(session.skill, session.mode, writes_unlocked=True)
                print("  🔓 writes UNLOCKED — isolated clone on a fresh branch; create/modify/add "
                      "enabled for this session (the agent writes only what you explicitly ask)",
                      file=sys.stderr)
                continue
            if line == "/lock":
                await switch(session.skill, session.mode, writes_unlocked=False)
                print("  🔒 writes locked — read-only (the default)", file=sys.stderr)
                continue
            if line == "/reset":
                await switch(session.skill, session.mode)  # fresh client → empty conversation
                print("  (context cleared)", file=sys.stderr)
                continue
            if line == "/auto":
                auto_on = not auto_on
                print(f"  🧭 autonomous skill-switching {'ON — Jarvis picks the skill per task' if auto_on else 'OFF — pinned to ' + session.skill}",
                      file=sys.stderr)
                continue
            if line.startswith("/skill"):
                parts = line.split()
                if len(parts) != 2 or parts[1] not in SKILLS:
                    print("usage: /skill <" + "|".join(SKILLS) + ">", file=sys.stderr)
                    continue
                # New profile ⇒ re-lock: the operator must explicitly /unlock again under it.
                await switch(parts[1], session.mode, writes_unlocked=False)
                continue
            if line.startswith("/mode"):
                parts = line.split()
                if len(parts) != 2 or parts[1] not in ("propose", "apply"):
                    print("usage: /mode <propose|apply>", file=sys.stderr)
                    continue
                await switch(session.skill, parts[1])
                continue
            if line.startswith("/"):
                print(f"unknown command {line!r} — /help", file=sys.stderr)
                continue

            # Autonomous routing: let Jarvis pick the skill (and write posture) for this task and
            # switch itself before answering. A manual /skill or /unlock still wins until the next
            # routed turn; /auto turns this off to pin the current skill.
            if auto_on:
                from .server import autoroute
                d = await autoroute(line, session.skill)
                want_unlock = session.writes_unlocked or d["unlock"]
                if d["skill"] != session.skill or d["mode"] != session.mode or want_unlock != session.writes_unlocked:
                    await switch(d["skill"], d["mode"], writes_unlocked=want_unlock)
                    if d.get("switched"):
                        print(f"  🧭 Jarvis → {session.skill} · {d['reason']}", file=sys.stderr)
                if d.get("approval"):
                    print(f"  🔒 {d['approval']['message']}", file=sys.stderr)

            await session.ask(line)
    finally:
        await session.close()
        print(f"bye · session cost ${meter.session_usd:.4f} over {meter.turns} turn(s)", file=sys.stderr)


def main() -> None:
    p = argparse.ArgumentParser(prog="jarvis-chat", description="Conversational REPL over the Jarvis skills.")
    p.add_argument("--skill", default="assistant", choices=list(SKILLS))
    p.add_argument("--mode", default="propose", choices=["propose", "apply"])
    args = p.parse_args()
    asyncio.run(chat(args.skill, args.mode))


if __name__ == "__main__":
    main()
