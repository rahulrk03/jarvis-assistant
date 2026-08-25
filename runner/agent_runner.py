"""Core SDK harness — shared by all three skills.

Responsibilities:
  1. Clone/locate the skill's target repo and load the skill (SKILL.md + companions).
  2. Build ClaudeAgentOptions for the Profile (system prompt + write gate + cwd + tools).
  3. Drive the Claude Agent SDK `query()` loop, collecting text + cost.
  4. Dispatch to the per-skill job and return its result.

See ARCHITECTURE.md §2, §4, §8.
"""
from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .auth import resolve_auth
from .autonomy import decide
from .permissions import expected_host_for, make_can_use_tool
from .profiles import Profile, get_profile
from .skills_loader import SkillContext, ensure_repo_checkout, load_skill

DEFAULT_MODEL = "claude-sonnet-5"  # Sonnet 5; override with JARVIS_MODEL (e.g. claude-opus-5)
DEFAULT_MAX_TURNS = 100              # LOOSE BACKSTOP only — catches a pathological infinite tool loop.
                                     # Cost is the real governor (max_budget_usd below); see BACKLOG.md.
_EFFORTS = {"low", "medium", "high", "xhigh", "max"}

# Appended to every operator note to keep token use (and cost) down without hurting answers.
ECONOMY_NOTE = """\
--- BE TOKEN-EFFICIENT ---
- Prefer Grep / narrow Reads over reading whole files; read only the lines you need.
- Keep SELECTs targeted (filter + LIMIT); don't dump large result sets into context.
- Reuse what you already saw this session instead of re-running the same check.
- Keep the final answer concise (tables/bullets, no preamble); skip restating context.
"""


def _model() -> str:
    # Read at call time, not import time: `.env` is loaded later (in resolve_auth).
    return os.environ.get("JARVIS_MODEL", DEFAULT_MODEL)


def _effort(default: str | None) -> str | None:
    """Per-call reasoning effort, JARVIS_EFFORT overriding the per-skill default.
    Lower effort = less thinking = cheaper; recon/read-only work defaults to 'low'."""
    val = os.environ.get("JARVIS_EFFORT", default)
    return val if val in _EFFORTS else None


def _max_budget() -> float | None:
    """PRIMARY governor: hard per-run cost ceiling in USD (default $5). The run aborts with an
    ``error_max_budget_usd`` result once exceeded — cost is the axis we actually bound; max_turns
    is just a loose backstop. Override with JARVIS_MAX_USD; set JARVIS_MAX_USD=0 to disable."""
    raw = os.environ.get("JARVIS_MAX_USD")
    if raw is None:
        return 5.0
    try:
        return float(raw) or None      # 0 → disabled
    except ValueError:
        return 5.0


def _uncapped() -> bool:
    """JARVIS_MAX_USD=0 (or 'off'/'unlimited') = NO cost ceiling anywhere, per-skill caps
    included. The per-skill caps exist to stop a shared cloud box from silently burning money;
    a local/dev box where the operator watches the spend sets 0 and Jarvis never rations
    itself (or mentions budgets) again."""
    return (os.environ.get("JARVIS_MAX_USD") or "").strip().lower() in {"0", "0.0", "off", "unlimited"}


def resolve_budget(profile: Profile) -> float | None:
    """The cost ceiling actually in force for a run: None when uncapped (JARVIS_MAX_USD=0),
    else the Profile's own cap (0 on the profile = uncapped), else the global default."""
    if _uncapped():
        return None
    if profile.max_budget_usd is not None:
        return profile.max_budget_usd or None
    return _max_budget()


def _readonly_pg_env(profile: Profile, mode: str, writes_unlocked: bool = False) -> dict[str, str]:
    """Force read-only Postgres for any DB-touching run that isn't an approved apply.

    Sets ``PGOPTIONS`` in the agent's shell env, which libpq applies to EVERY connection
    (psycopg2 ``helpers.get_db_connection`` *and* psql alike) — so an ad-hoc INSERT/UPDATE/
    DELETE/DDL fails in the engine ("cannot execute … in a read-only transaction"), not just
    when it matches a gate pattern. This is the mechanical read-only guarantee for inline /
    interpreter queries the command-string gate can't see into.

    No statement_timeout by default (large tables / multi-million-row scans need to run);
    set JARVIS_STATEMENT_TIMEOUT (e.g. "300s") to add one.
    """
    if profile.db_target is None:                       # no DB (e.g. add-data-source)
        return {}
    if mode == "apply" and profile.db_writes == "gated-apply":
        return {}                                       # the approved apply run is allowed to write
    if writes_unlocked:
        return {}                                       # operator explicitly unlocked DB writes
    # Standing demo-write autonomy (a TRUSTED+ rule, set once) is the scoped replacement for
    # /unlock: lift read-only for the demo target so a promoted demo write actually reaches the
    # engine. Bounded to demo — prod-replica is never lifted here, and decide() caps prod writes.
    if profile.db_target == "demo" and decide("demo_write", "demo") == "allow":
        return {}
    opts = ["-c default_transaction_read_only=on"]
    if timeout := os.environ.get("JARVIS_STATEMENT_TIMEOUT"):
        opts.append(f"-c statement_timeout={timeout}")
    return {"PGOPTIONS": " ".join(opts)}


def _sandbox_settings(profile: Profile, mode: str, writes_unlocked: bool = False):
    """OS-level bash sandbox for read-only DB runs: confines filesystem writes to the
    workspace and (optionally) restricts network egress, closing the file-write / exfil
    gap the command-string gate can't see.

    Opt-in via JARVIS_SANDBOX=on — enabling changes how Bash runs (network/filesystem),
    so it must be smoke-tested against a live recon run first (DB + S3 still reachable).
    Disabled for the apply run and for add-data-source (needs git/gh/sam + github).
    """
    if os.environ.get("JARVIS_SANDBOX", "").lower() not in ("1", "on", "true", "yes"):
        return None
    if profile.db_target is None:
        return None
    if mode == "apply" and profile.db_writes == "gated-apply":
        return None
    if writes_unlocked:                                 # unlocked sessions need to write to disk
        return None
    settings: dict = {
        "enabled": True,
        "allowUnsandboxedCommands": False,              # no dangerouslyDisableSandbox escape
        "autoAllowBashIfSandboxed": True,
    }
    # Network egress allowlist is opt-in (raw TCP to RDS is hard to express as a domain);
    # set JARVIS_SANDBOX_DOMAINS="*.amazonaws.com,*.rds.amazonaws.com" once verified.
    if domains := os.environ.get("JARVIS_SANDBOX_DOMAINS"):
        settings["network"] = {"allowedDomains": [d.strip() for d in domains.split(",") if d.strip()]}
    return settings


@dataclass
class RunRequest:
    skill: str
    prompt: str
    mode: str = "propose"            # "propose" | "apply"
    slack_thread: str | None = None
    open_pr: bool = False
    max_turns: int = DEFAULT_MAX_TURNS


@dataclass
class AgentResult:
    text: str
    subtype: str | None = None
    cost_usd: float | None = None
    is_error: bool = False


def build_options(
    *,
    profile: Profile,
    skill_ctx: SkillContext,
    cwd: Path,
    mode: str,
    allowed_tools: list[str],
    system_extra: str = "",
    max_turns: int = DEFAULT_MAX_TURNS,
    write_root: Path | None = None,
    env: dict[str, str] | None = None,
    effort: str | None = None,
    model: str | None = None,
    writes_unlocked: bool = False,
    permission_mode: str | None = None,
    add_dirs: list[Path] | None = None,
    mcp_servers: dict | None = None,
):
    """Assemble ClaudeAgentOptions: skill prompt + operator note, the write gate, hermetic
    settings. Bash is intentionally NOT auto-allowed — it always routes through can_use_tool.

    write_root: directory file-writes are confined to (defaults to the skill-source checkout).
    add-data-source passes its isolated clone here so the gate permits edits in the work repo.
    effort: reasoning depth ('low' for cheap recon … 'high' default); JARVIS_EFFORT overrides.
    writes_unlocked: operator explicitly enabled create/modify/add — relaxes the write gate and
        lifts the DB read-only env/sandbox for this session (see permissions.evaluate).
    """
    from claude_agent_sdk import ClaudeAgentOptions

    from .mcp import allowed_tools_for, configured_servers, tool_note

    system_prompt = skill_ctx.system_prompt
    if system_extra:
        system_prompt += "\n\n" + system_extra

    # External MCP tool servers (e.g. Atlassian Jira/Confluence) are available to EVERY skill when
    # configured — merged here, the one chokepoint all skills build options through. Empty without
    # creds (a pure no-op). A caller may still pass extra/override servers via ``mcp_servers``.
    servers = {**configured_servers(), **(mcp_servers or {})}
    allowed_tools = list(allowed_tools) + allowed_tools_for(servers)
    if note := tool_note(servers):
        system_prompt += "\n\n" + note

    # Merge caller env with the DB read-only enforcement (read-only env wins on conflict).
    run_env = {**(env or {}), **_readonly_pg_env(profile, mode, writes_unlocked)}
    # Pin the connection host to the profile's allowed target so libpq defaults to the right
    # instance; the gate (permissions.evaluate) additionally denies any explicit override to a
    # different host. No-op when the deployment hasn't configured the host (host guard then
    # fails the run fast in the DB job's pre-flight assert_db_host).
    if exp_host := expected_host_for(profile):
        run_env["PGHOST"] = exp_host

    # Personal (local) skills need file writes to actually land. In this SDK version the
    # can_use_tool transport errors ("Stream closed") for write/escalation tools, so we let the
    # CLI auto-accept edits — which it confines to cwd (the workspace): writes outside it and
    # escalations like `gh pr` are still blocked by the CLI. The blast radius stays the workspace.
    # Repo skills keep the default (None → can_use_tool gate governs every write). A local skill
    # with full_gate also keeps the default, because it needs the gate to reliably DENY (e.g.
    # mac-control blocking destructive commands) — acceptEdits would bypass that.
    if permission_mode is None and profile.local_skill and not profile.full_gate:
        permission_mode = "acceptEdits"

    return ClaudeAgentOptions(
        system_prompt=system_prompt,
        cwd=str(cwd),
        add_dirs=[str(d) for d in (add_dirs or [])],  # unlock: the writable clone (cwd stays read-only)
        allowed_tools=allowed_tools,            # safe read tools only; Bash gated by callback
        can_use_tool=make_can_use_tool(
            profile, write_root or skill_ctx.checkout, mode=mode, writes_unlocked=writes_unlocked
        ),
        permission_mode=permission_mode,
        model=model or _model(),
        # Per-skill governors override the global defaults when the Profile sets them (a chat turn
        # and a codegen→PR run shouldn't share one ceiling). None on the Profile = global default.
        max_turns=profile.max_turns_override or max_turns,
        effort=_effort(effort),                 # cheaper, shallower thinking for read-only work
        max_budget_usd=resolve_budget(profile),  # None = uncapped (JARVIS_MAX_USD=0 / profile 0)
        sandbox=_sandbox_settings(profile, mode, writes_unlocked),  # opt-in OS sandbox for read-only DB runs
        setting_sources=[],                     # hermetic: don't load local .claude settings
        env=run_env,
        mcp_servers=servers,                    # external tool servers (e.g. Atlassian); {} = none
    )


async def _as_stream(prompt: str):
    """Wrap a prompt string as the streaming-input message the SDK requires.

    A `can_use_tool` callback forces streaming-input mode, so `query()` must receive an
    AsyncIterable of user-message dicts rather than a plain string. Shape per the SDK.
    """
    yield {
        "type": "user",
        "message": {"role": "user", "content": prompt},
        "parent_tool_use_id": None,
        "session_id": "default",
    }


def _short(text: str, limit: int = 240) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _tool_args(block) -> str:
    """A one-line, human-readable summary of a tool call's salient argument."""
    inp = block.input or {}
    for key in ("command", "file_path", "pattern", "path", "query", "url"):
        if key in inp:
            return _short(inp[key], 160)
    return _short(", ".join(f"{k}={v}" for k, v in inp.items()), 160)


@dataclass
class CostMeter:
    """Accumulates cost across turns so the chat REPL can show a running session total."""
    session_usd: float = 0.0
    turns: int = 0

    def line(self, message) -> str:
        """Record a ResultMessage and format the live cost/usage line."""
        turn = message.total_cost_usd or 0.0
        self.session_usd += turn
        self.turns += 1
        u = message.usage or {}
        tin = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
               + u.get("cache_creation_input_tokens", 0))
        tout = u.get("output_tokens", 0)
        toks = f" · {tin / 1000:.1f}k in / {tout / 1000:.1f}k out" if (tin or tout) else ""
        return (f"  \033[2m· {message.subtype} · turn ${turn:.4f} · "
                f"session ${self.session_usd:.4f}{toks}\033[0m")


def render_message(message, *, stream=sys.stderr, meter: "CostMeter | None" = None) -> None:
    """Print one streamed SDK message as a live progress line (assistant text, tool
    calls, tool results, final cost). Shared by the one-shot runner and the chat REPL."""
    from claude_agent_sdk import (
        AssistantMessage,
        ResultMessage,
        TextBlock,
        ThinkingBlock,
        ToolResultBlock,
        ToolUseBlock,
        UserMessage,
    )

    if isinstance(message, AssistantMessage):
        for block in message.content:
            if isinstance(block, TextBlock):
                if block.text.strip():
                    print(block.text, file=stream, flush=True)
            elif isinstance(block, ThinkingBlock):
                print(f"  \033[2m… {_short(block.thinking, 160)}\033[0m", file=stream, flush=True)
            elif isinstance(block, ToolUseBlock):
                print(f"  \033[36m▸ {block.name}\033[0m  {_tool_args(block)}", file=stream, flush=True)
    elif isinstance(message, UserMessage):
        content = message.content if isinstance(message.content, list) else []
        for block in content:
            if isinstance(block, ToolResultBlock):
                body = block.content
                if isinstance(body, list):
                    body = " ".join(p.get("text", "") for p in body if isinstance(p, dict))
                mark = "\033[31m✗\033[0m" if block.is_error else "\033[32m↳\033[0m"
                print(f"    {mark} {_short(body or '(no output)')}", file=stream, flush=True)
    elif isinstance(message, ResultMessage):
        line = meter.line(message) if meter is not None else (
            f"  \033[2m· {message.subtype} · cost ${message.total_cost_usd:.4f}\033[0m"
            if message.total_cost_usd else f"  \033[2m· {message.subtype}\033[0m")
        print(line, file=stream, flush=True)


async def stream_agent(options, prompt: str, *, progress: bool = True,
                       meter: "CostMeter | None" = None) -> AgentResult:
    """Run one `query()` to completion. Streams each step live (when `progress`) and
    collects assistant text + final result/cost for the return value."""
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, query

    texts: list[str] = []
    res = AgentResult(text="")
    async for message in query(prompt=_as_stream(prompt), options=options):
        if progress:
            render_message(message, meter=meter)
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, TextBlock):
                    texts.append(block.text)
        elif isinstance(message, ResultMessage):
            res.subtype = message.subtype
            res.cost_usd = message.total_cost_usd
            res.is_error = bool(message.is_error)
            if message.result:
                texts.append(message.result)
    res.text = "\n".join(t for t in texts if t)
    return res


def run(req: RunRequest) -> dict:
    """Sync entry point used by the CLI and the Fargate entrypoint."""
    auth = resolve_auth()                                   # picks subscription token or API key
    print(f"[auth] using {auth.method} ({auth.env_var}) · model {_model()}", file=sys.stderr)
    profile = get_profile(req.skill)
    if profile.local_skill:
        # Personal/general skills need no clone: load from this repo's skills/
        # dir and work inside the personal workspace (no clone, no VPC, no DB).
        from .skills_loader import load_local_skill, workspace_dir

        workspace = workspace_dir()
        skill_ctx = load_local_skill(profile, workspace)
        return asyncio.run(_dispatch(req, profile, workspace, skill_ctx))
    checkout = ensure_repo_checkout(profile)
    skill_ctx = load_skill(profile, checkout)
    return asyncio.run(_dispatch(req, profile, checkout, skill_ctx))


async def _dispatch(req: RunRequest, profile: Profile, checkout: Path, skill_ctx: SkillContext) -> dict:
    # No credential is passed to the SDK here: resolve_auth() in run() left exactly one of
    # CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY in the env for the CLI to read.
    from .jobs import assistant

    return await assistant.run(req, profile, checkout, skill_ctx)
