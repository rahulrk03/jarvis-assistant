"""The safety core: a mechanical write gate for the Claude Agent SDK `can_use_tool` callback.

Under automation there is no human in the loop mid-run, so "read-only by default" cannot be
left to the model's judgement. This module DENIES, before execution, any tool call that would
write outside the skill's Profile. See ARCHITECTURE.md §4.

Design: the decision logic lives in a pure, synchronous `evaluate()` (no SDK import → unit
testable without the SDK installed). `make_can_use_tool()` wraps it in the SDK's async
`CanUseTool` contract, returning `PermissionResultAllow` / `PermissionResultDeny`.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .autonomy import decide
from .profiles import Profile

# Reader verbs the skills use for read-only scripts (allowlisted).
READER_PREFIXES = ("recon_", "audit_", "verify_", "diagnose_", "probe_")
# Writer signatures that must never run in a non-apply (propose) job.
WRITER_PREFIXES = ("backfill_", "reprocess_", "dedupe_", "catchup_", "refresh_")
APPLY_FLAG = re.compile(r"(^|\s)--apply(=\S*)?(\s|$)")
# Non-read SQL verbs (case-insensitive) that indicate a DB mutation. Beyond the DML/DDL basics:
# merge/call/copy write rows, refresh rebuilds matviews, vacuum/reindex/cluster rewrite storage.
SQL_WRITE = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|grant|revoke"
    r"|merge|call|copy|refresh|vacuum|reindex|cluster)\b",
    re.I,
)
# Attempts to undo the runner's read-only enforcement (PGOPTIONS default_transaction_read_only).
# These appear verbatim in the Bash command string even inside inline python/psql, so they ARE
# catchable here — unlike a generic psycopg2 INSERT, which the DB-level read-only stops instead.
RW_FLIP = re.compile(
    r"default_transaction_read_only\s*(=|\bto\b)\s*(off|false|0)"
    r"|transaction\s+read\s+write"
    r"|session\s+characteristics\s+as\s+transaction\s+read\s+write",
    re.I,
)
GH_PR = re.compile(r"\bgh\s+pr\b")
# Reading PRs is recon, not a write — `gh pr list/view/…` is safe for every profile. Only the
# mutating subcommands stay behind `allow_gh_pr`. Any subcommand not on this list (create,
# merge, close, edit, comment, review, ready, checkout, …) — or a bare `gh pr` — is gated.
GH_PR_SUB = re.compile(r"\bgh\s+pr\s+([a-z-]+)")
GH_PR_READ_SUBS = frozenset({"list", "view", "diff", "status", "checks"})


def _gh_pr_mutating(cmd: str) -> bool:
    """Whether a command uses `gh pr` beyond the read-only subcommands."""
    subs = GH_PR_SUB.findall(cmd)
    if subs:
        return any(s not in GH_PR_READ_SUBS for s in subs)
    return bool(GH_PR.search(cmd))  # bare/odd `gh pr` usage — treat as mutating
# Clearly destructive / irreversible system commands. Denied for everyone unless the operator has
# explicitly unlocked writes (/unlock) — the "safe actions free, destructive gated" line for the
# mac-control skill (and a safety net for any skill). Mutating one's own files (rm -rf), escalation
# (sudo), power/disk/firmware ops, and process kills all qualify; app automation (osascript/open/
# shortcuts/defaults) is intentionally NOT here so everyday Mac control stays frictionless.
DESTRUCTIVE = re.compile(
    r"\brm\s+-[a-z]*[rf]"                         # rm -r / -f / -rf …
    r"|\bsudo\b|\bsu\b"
    r"|\b(shutdown|reboot|halt|fdesetup)\b"
    r"|\bkillall\b|\bpkill\b"
    r"|\bdiskutil\b|\bmkfs\w*|\bfdisk\b|\bnewfs\w*"
    r"|\bdd\b[^|]*\bof=/dev/"
    r"|>\s*/dev/disk|>\s*/dev/rdisk"
    r"|\bcsrutil\b|\bspctl\b|\bnvram\b"
    r"|\berase(Disk|Volume)\b",
    re.I,
)
# A command that opens a Postgres connection (so a host literal in it is a connection target,
# not an unrelated `-h`/`host=`). Gates the host guard to avoid false positives like `grep -h`.
DB_CONNECT_HINT = re.compile(
    r"\b(psql|pg_dump|pg_restore|psycopg2?|get_db_connection)\b|postgres(?:ql)?://|PGHOST=|\bhost=",
    re.I,
)
# An explicit connection host inside such a command (`-h h`, `--host h`/`--host=h`, `host=h`, `PGHOST=h`).
DB_HOST_LITERAL = re.compile(
    r"(?:-h\s+|--host(?:\s+|=)|\bhost=|PGHOST=)['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)", re.I
)
# The host inside a libpq connection URL (`postgresql://user:pw@HOST:port/db`) — a URL names its
# target without any `-h`/`host=` token, so it must be extracted separately or the host guard is
# bypassed by simply connecting via URL.
DB_URL_HOST = re.compile(r"postgres(?:ql)?://(?:[^\s/@'\"]*@)?([A-Za-z0-9][A-Za-z0-9._-]*)", re.I)
# Writing a *script* file to disk via Bash (redirect / tee / cp / mv / open(...,'w')). Read-only
# profiles investigate with INLINE code only — they must not author durable scripts into the
# (locally, your real) checkout. Data caches (.parquet/.csv/.json) written by existing recon
# scripts are intentionally NOT matched.
SCRIPT_WRITE = re.compile(
    r"(>>?\s*|\btee\s+(-a\s+)?|\bcp\s+\S+\s+|\bmv\s+\S+\s+|\binstall\s+\S+\s+)\S*\.(py|sh|sql|bash)\b"
    r"|open\s*\(\s*['\"][^'\"]+\.(py|sh|sql|bash)['\"]\s*,\s*['\"][wa]",
    re.I,
)

WRITE_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit"}


def expected_hosts() -> dict[str, str]:
    """The host each db_target is *allowed* to reach, from the deployment env. Empty string = the
    deployment hasn't pinned that target (a DB job will refuse to run; see ``assert_db_host``)."""
    return {
        "demo": os.environ.get("JARVIS_DEMO_DB_HOST", ""),
        "prod-replica": os.environ.get("JARVIS_REPLICA_DB_HOST", ""),
        # (Add additional replica endpoints here if your skills target more than one database.)
        # the two prod replicas never collide under one host guard.
    }


def expected_host_for(profile: Profile) -> str | None:
    """The single host this profile may connect to, or None for a no-DB / unconfigured profile."""
    if profile.db_target is None:
        return None
    return expected_hosts().get(profile.db_target) or None


def _named_hosts(cmd: str) -> list[str]:
    """Every explicit connection host the command names — flag/keyword literals AND URL hosts."""
    return DB_HOST_LITERAL.findall(cmd) + DB_URL_HOST.findall(cmd)


def _wrong_host(cmd: str, expected_host: str) -> str | None:
    """If a DB command names an explicit host other than ``expected_host``, return that host; else
    None. Only inspects commands that actually open a Postgres connection (DB_CONNECT_HINT)."""
    if not DB_CONNECT_HINT.search(cmd):
        return None
    for host in _named_hosts(cmd):
        if host != expected_host:
            return host
    return None


def _is_db_write(cmd: str) -> bool:
    """Whether this command would mutate the database (writer script / --apply / non-SELECT psql /
    a read-only flip). Used to classify a command for the autonomy overlay."""
    return bool(
        APPLY_FLAG.search(cmd)
        or RW_FLIP.search(cmd)
        or any(tok.split("/")[-1].startswith(WRITER_PREFIXES) for tok in cmd.split())
        or ("psql" in cmd and SQL_WRITE.search(cmd))
    )


def _bash_is_write(cmd: str) -> str | None:
    """Return a deny-reason if this shell command would write; else None.

    Note: the database itself is opened read-only (PGOPTIONS) for read-only runs, so an
    ad-hoc psycopg2 write fails in the engine. These string checks are the belt to that
    suspenders — they catch the cases visible in the command and, crucially, any attempt to
    turn read-only OFF.
    """
    if RW_FLIP.search(cmd):
        return "blocked: cannot disable read-only (default_transaction_read_only / READ WRITE)"
    if APPLY_FLAG.search(cmd):
        return "blocked: --apply not permitted in a propose/read-only run"
    if any(tok.split("/")[-1].startswith(WRITER_PREFIXES) for tok in cmd.split()):
        return "blocked: writer script (backfill_/reprocess_/...) in a read-only run"
    if "psql" in cmd and SQL_WRITE.search(cmd):
        return "blocked: non-SELECT SQL via psql in a read-only run"
    return None


def evaluate(
    profile: Profile,
    checkout: Path,
    mode: str,
    tool_name: str,
    tool_input: dict,
    writes_unlocked: bool = False,
    expected_host: str | None = None,
    policy: list[dict] | None = None,
) -> tuple[bool, str]:
    """Pure allow/deny decision.

    mode: "propose" (read-only/dry-run) | "apply" (pre-approved headless writer).
    writes_unlocked: the operator has EXPLICITLY enabled create/modify/add for this session
        (the chat ``/unlock`` toggle / web ``unlock`` flag). It is the mechanical realization of
        "only when the user explicitly asks": default False = today's read-only-by-default gate;
        True lets ANY skill write files and run DB writes, still confined to ``checkout`` (an
        isolated throwaway clone on a fresh branch — never the operator's working copy). It does
        NOT widen PRs (still gated by ``allow_gh_pr``) or the path confinement below.
    expected_host: the only DB host this profile may reach (``expected_host_for``). When set, a
        Bash command that names a different connection host is denied before it runs — the
        mechanical "refuse the socket to the wrong host" guard (ARCHITECTURE.md §9). This is
        absolute: it holds even when writes are unlocked.
    policy: standing autonomy rules (``autonomy.load_policy()``). When provided, a TRUSTED+ rule
        for ``demo_write`` promotes an otherwise-gated *demo* write to allow — the scoped,
        set-once replacement for ``/unlock``. None (the default) = no consultation, so the gate
        keeps its existing read-only-by-default behaviour and stays pure for unit tests. The hard
        ceilings (prod writes, path escape) are non-overridable in ``autonomy.decide`` itself.
    """
    # --- file writes ---
    if tool_name in WRITE_TOOLS:
        if not (profile.repo_write or writes_unlocked):
            return False, f"{profile.name} may not write files (writes locked — operator must /unlock)"
        # NotebookEdit carries its target as `notebook_path`, not `file_path`. A missing path
        # must deny — Path("") resolves to the process CWD, which is not a real target.
        raw = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if not raw:
            return False, f"{tool_name} without a target path — blocked"
        path = Path(raw).resolve()
        root = checkout.resolve()
        if path != root and root not in path.parents:
            return False, f"write outside checkout blocked: {path}"
        return True, ""

    # --- shell ---
    if tool_name == "Bash":
        cmd = tool_input.get("command", "")
        if not profile.allow_gh_pr and _gh_pr_mutating(cmd):
            return False, (f"{profile.name} may not mutate PRs (gh pr "
                           f"{'/'.join(sorted(GH_PR_READ_SUBS))} are fine)")
        # Host guard (absolute — holds even when writes are unlocked): refuse a connection to any
        # host other than the one this profile is pinned to. Stops a tunnel/override to prod.
        if profile.db_target is not None:
            if expected_host:
                bad = _wrong_host(cmd, expected_host)
                if bad:
                    return False, (
                        f"host guard: {profile.name} may only reach the {profile.db_target} host "
                        f"{expected_host!r}, not {bad!r} — blocked before connect"
                    )
            elif DB_CONNECT_HINT.search(cmd) and _named_hosts(cmd):
                # No pinned host configured for this target → we cannot verify ANY explicit host.
                # Fail closed rather than open: an unconfigured deployment must not become a
                # connect-anywhere deployment.
                return False, (
                    f"host guard: no pinned host for {profile.db_target!r} (set the "
                    f"JARVIS_*_DB_HOST env) — explicit-host DB connections are refused"
                )
        # Destructive / irreversible system commands are denied unless the operator has unlocked.
        # This is the "safe Mac actions free, dangerous ones gated" line (and a net for any skill);
        # checked before the unlock bypass so /unlock is the deliberate override.
        if not writes_unlocked and DESTRUCTIVE.search(cmd):
            return False, ("blocked: destructive system command (rm -rf / sudo / shutdown / disk / "
                           "firmware / kill). Unlock to run it deliberately.")
        # Writes explicitly unlocked by the operator: permit on-disk script authoring AND DB
        # writes (insert/update/ddl/--apply/writer scripts). The blast radius is still bounded —
        # files go to the isolated clone (path-confined above), and a prod read-replica rejects
        # writes at the engine regardless; only a writable target (demo primary) actually mutates.
        if writes_unlocked:
            return True, ""
        # The approved apply job of a gated-apply DB skill runs the pre-approved writer.
        if mode == "apply" and profile.db_writes == "gated-apply":
            return True, ""
        # Read-only profiles may not author scripts to disk — inline code only.
        if not profile.repo_write and SCRIPT_WRITE.search(cmd):
            return False, "blocked: writing a script file to disk in a read-only run (use inline code)"
        reason = _bash_is_write(cmd)
        if reason:
            # Autonomy overlay: a standing TRUSTED+ rule for demo writes is the scoped, set-once
            # replacement for /unlock. It can promote an otherwise-gated *demo* write to allow.
            # Bounded to demo: prod-replica is never promoted here, and decide() treats prod_write
            # as non-overridable regardless, so the prod ceiling can't be lifted by any rule.
            if (
                policy
                and profile.db_target == "demo"
                and _is_db_write(cmd)
                and decide("demo_write", "demo", policy) == "allow"
            ):
                return True, ""
            return False, reason
        return True, ""

    # read tools (Read/Grep/Glob/TodoWrite/etc.)
    return True, ""


def make_can_use_tool(
    profile: Profile, checkout: Path, mode: str = "propose", writes_unlocked: bool = False
):
    """Build the SDK async `can_use_tool` callback for this profile + run mode.

    writes_unlocked carries the operator's explicit create/modify/add approval into the gate.
    The pinned DB host (``expected_host_for``) and the standing autonomy policy are resolved once
    here and passed into every decision — so the gate enforces the host guard and consults any
    set-once autonomy rules without re-reading the environment per tool call.
    """
    from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

    from .autonomy import load_policy

    expected_host = expected_host_for(profile)
    policy = load_policy()

    async def can_use_tool(tool_name: str, input_data: dict, context):  # noqa: ANN001
        allow, reason = evaluate(
            profile, checkout, mode, tool_name, input_data,
            writes_unlocked=writes_unlocked, expected_host=expected_host, policy=policy,
        )
        if allow:
            return PermissionResultAllow()
        return PermissionResultDeny(message=reason, interrupt=False)

    return can_use_tool


# --- DB connection guards (called by the DB jobs before opening a socket) ------------------

def assert_db_host(profile: Profile, resolved_host: str, expected_hosts: dict[str, str]) -> None:
    """Refuse the socket if the resolved host doesn't match the profile's expected target."""
    if profile.db_target is None:
        raise RuntimeError(f"{profile.name} must not connect to any DB")
    expected = expected_hosts.get(profile.db_target)
    if not expected or resolved_host != expected:
        raise RuntimeError(
            f"host guard: {profile.name} expected {profile.db_target} host {expected!r}, "
            f"got {resolved_host!r} — aborting before connect"
        )
