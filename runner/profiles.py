"""Skill -> execution profile registry.

A Profile is the *only* thing that differs between skills at runtime: what the agent may
touch, where it runs, and how a write is allowed to happen. The shared runner
(`agent_runner.py`) reads a Profile and configures the SDK + the `canUseTool` gate
(`permissions.py`) from it. See ARCHITECTURE.md §1 and §4.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

DbTarget = Literal["demo", "prod-replica"]
DbWrites = Literal["deny", "gated-apply"]


@dataclass(frozen=True)
class Profile:
    name: str
    # --- repo / codegen ---
    repo_write: bool = False            # may Edit/Write inside the checkout
    allow_git: bool = False
    allow_gh_pr: bool = False
    # Which git repo this skill clones / opens PRs into. A named repo (e.g. "my-service")
    # resolves its URL and clone source from <PREFIX>_REPO/_REF/_LOCAL env (PREFIX = repo
    # upper-snake), defaulting to github.com/<JARVIS_GITHUB_ORG>/<repo>. This lets skills for
    # different codebases coexist in one deployment. See skills_loader.resolve_repo.
    repo: Optional[str] = None
    repo_ref: Optional[str] = None      # default branch for `repo` (env <PREFIX>_REF overrides)
    # --- database ---
    db_target: Optional[DbTarget] = None
    db_writes: DbWrites = "deny"
    require_demo_host_guard: bool = False
    require_replica_guard: bool = False
    backup_required: bool = False
    # --- shared ---
    # SKILL.md + companion files the runner must load into the agent's context.
    companions: tuple[str, ...] = field(default_factory=tuple)
    statement_timeout_s: int = 60
    # --- per-skill run governors (None = inherit the global default) ---
    # Different skills have different natural costs: a chat turn is cents, a codegen→PR run is
    # dollars. These let each skill carry its own ceiling instead of one global JARVIS_MAX_USD /
    # turns / idle for all. None falls back to the global default in agent_runner / server.
    max_budget_usd: Optional[float] = None   # hard per-run cost ceiling for THIS skill
    max_turns_override: Optional[int] = None  # turn backstop for THIS skill
    idle_timeout_s: Optional[int] = None      # abort after this much silence for THIS skill
    # --- local (personal) skills ---
    # local_skill: load SKILL.md from THIS repo's skills/<name>/ instead of cloning a target
    #   repo — for general skills that aren't tied to any external codebase.
    # load_memory: prepend persistent personal memory (memory/) to the system prompt so the
    #   assistant remembers you across stateless runs.
    local_skill: bool = False
    load_memory: bool = False
    # full_gate: keep the default permission mode (every tool routes through the can_use_tool gate,
    # so allow AND deny work cleanly) instead of the local-skill `acceptEdits` shortcut. Needed when
    # a local skill must have destructive commands reliably DENIED (e.g. mac-control). See
    # agent_runner.build_options and permissions.evaluate (DESTRUCTIVE).
    full_gate: bool = False


PROFILES: dict[str, Profile] = {
    # Personal assistant — general technical + non-technical help. No DB, no PRs, no git.
    # Works inside a personal workspace dir (JARVIS_WORKSPACE); the gate confines file writes
    # there, so create/edit is allowed by default while writes still can't escape the workspace.
    "assistant": Profile(
        name="assistant",
        repo_write=True,        # may create/edit files — confined to the workspace by the gate
        allow_git=False,
        allow_gh_pr=False,
        db_target=None,
        local_skill=True,
        load_memory=True,
        max_budget_usd=5.0,     # a chat turn is cents; cap it well below the global ceiling
    ),
    # Conversational skill builder. Interviews the operator, then DRAFTS a new SKILL.md + Profile
    # snippet into the workspace for review. Workspace-confined (no DB, no PR) — the human review
    # of the draft is the gate; it never edits the live registry itself.
    "skill-builder": Profile(
        name="skill-builder",
        repo_write=True,        # writes drafts — confined to the workspace by the gate
        allow_git=False,
        allow_gh_pr=False,
        db_target=None,
        local_skill=True,
        load_memory=True,
    ),
    # Mac control — drive the local machine via osascript / `open` / `shortcuts` (the Iron-Man
    # "control my Mac" skill). Local, no DB, no PR. `full_gate` keeps the default permission mode
    # so the gate can reliably DENY destructive system commands (rm -rf, shutdown, sudo,
    # diskutil…) unless the operator /unlock-s; safe app/automation commands run freely. macOS
    # will prompt for Automation/Accessibility access per app the first time (TCC).
    "mac-control": Profile(
        name="mac-control",
        repo_write=False,
        allow_git=False,
        allow_gh_pr=False,
        db_target=None,
        local_skill=True,
        load_memory=True,
        full_gate=True,
    ),
    # Estate-wide repo assistant — the generic "point me at any registered project" skill.
    # Read-only over the target repo (cwd is set per task from projects.json); file writes are
    # confined to the personal workspace by the gate. No git/PR/DB grants — a code change comes
    # back as a proposed diff for a write-capable skill, or an APPROVAL NEEDED item headless.
    "repo-assistant": Profile(
        name="repo-assistant",
        repo_write=True,        # workspace notes/reports only — write_root confines it
        allow_git=False,
        allow_gh_pr=False,
        db_target=None,
        local_skill=True,
        load_memory=True,
        max_budget_usd=5.0,
    ),
    # Estate-wide repo ENGINEER — the write-capable sibling of repo-assistant: makes a code
    # change in an ISOLATED CLONE of any registered project (the scheduler provides the clone
    # as cwd/write_root — never the operator's working copy) and opens a PR, which is the human
    # gate. full_gate keeps every tool routed through the permission gate; headless dispatch
    # additionally requires the open_pr autonomy grant (or an operator approval) before running.
    "repo-engineer": Profile(
        name="repo-engineer",
        repo_write=True,
        allow_git=True,
        allow_gh_pr=True,
        db_target=None,
        local_skill=True,
        load_memory=True,
        full_gate=True,
        max_budget_usd=10.0,    # codegen → PR needs more headroom than a chat turn
    ),
    # Jira triage — local skill, no DB, no PR. Reads Jira freely via Atlassian MCP;
    # writes (comments/transitions) require explicit operator confirmation per SKILL.md.
    "jira-triage": Profile(
        name="jira-triage",
        repo_write=False,
        allow_git=False,
        allow_gh_pr=False,
        db_target=None,
        db_writes="deny",
        local_skill=True,
        load_memory=True,
        max_budget_usd=3.0,
    ),
    # PR reviewer — cross-repo, read-only by default. Fetches the diff + context via `gh`,
    # reports findings in chat. With --comment, posts inline review comments via `gh pr review`
    # (the flag is the human gate; the skill never approves, merges, or edits code).
    "review-pr": Profile(
        name="review-pr",
        repo_write=False,
        allow_git=False,
        allow_gh_pr=True,   # needed for `gh pr review --comment`
        db_target=None,
        db_writes="deny",
        local_skill=True,
        load_memory=True,
        max_budget_usd=3.0,
    ),
}


def get_profile(skill: str) -> Profile:
    try:
        return PROFILES[skill]
    except KeyError:
        raise ValueError(f"unknown skill {skill!r}; known: {sorted(PROFILES)}")


def blast_radius(skill: str) -> dict:
    """A structured summary of what a skill is *allowed* to touch — the data behind the blast-radius
    visualiser. Unknown skills fall back to the most restrictive (workspace-only, no DB/PR) shape."""
    try:
        p = PROFILES[skill]
    except KeyError:
        return {"workspace_only": True, "repo_write": False, "gh_pr": False,
                "db": "none", "db_writes": "deny"}
    return {
        "workspace_only": p.local_skill,          # confined to the personal workspace by the gate
        "repo_write": p.repo_write,               # may Edit/Write files (in an isolated clone)
        "gh_pr": p.allow_gh_pr,                    # may open a pull request
        "db": p.db_target or "none",              # none | demo | prod-replica
        "db_writes": p.db_writes,                 # deny | gated-apply
    }
