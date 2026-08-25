# Security model

Jarvis assumes the model may be wrong, over-eager, or prompt-injected — so the guarantees
are **mechanical**, not behavioral. The system prompt asks nicely; the gate enforces.

## The permission gate

Every tool call from every skill routes through `runner/permissions.py::evaluate` (the SDK's
`canUseTool` callback), configured from the skill's Profile:

- **File writes** are confined to the skill's `write_root` (the personal workspace, or an
  isolated clone). A write anywhere else is denied — including path-traversal attempts.
- **Write-capable repo skills never touch your working copy.** They get a throwaway clone on
  a fresh branch; the change ships as a pull request you review. Merge = the human gate.
- **Destructive commands** (`rm -rf`, `sudo`, `shutdown`, `diskutil`, …) are denied for
  gated skills unless the operator explicitly unlocks the session.
- **Databases (optional layer)**: a `db_writes="deny"` profile has every non-SELECT blocked
  at the gate AND the session forced read-only via `PGOPTIONS`; host guards pin connections
  to the configured endpoint so "wrong database" is mechanically impossible. Gated writes
  (`gated-apply`) run only in an explicitly approved apply job, after a backup.

## The autonomy ladder

Unattended actions are classed (`open_pr`, `demo_write`, …) and each class carries a level:
SUPERVISED → ASSISTED → TRUSTED → AUTONOMOUS. Levels are **earned** via a clean track record
and promoted only by the operator (one tap in the brief). Production-touching classes are
non-overridable — they can never reach AUTONOMOUS, regardless of grants.

## Cost containment

- Per-run budget ceilings (global `JARVIS_MAX_USD`, per-skill `max_budget_usd`); the run
  aborts with a summary when exceeded.
- Turn backstop and idle timeout per run.
- Scheduler tasks carry their own budgets; a failed task retries once (optionally on a
  deeper model) and then parks for review rather than looping.

## Data locality

Conversations, transcripts, memory, audit log, task ledger, and voice audio all live on your
disk (`memory/`, `<workspace>/`). Prompts and responses go to Anthropic's API; nothing else
leaves the machine. The bridge binds to localhost and pins CORS to the local UI origins
(`JARVIS_CORS_ORIGINS` to extend).

## Injection posture

Background tasks that ingest external text (tickets, calendar notes, repo content) wrap it
as **data, not instructions** in their prompts, and their outputs land as *proposals*
(drafts, queued approvals) rather than actions. Anything that would touch the world goes
through the gate + the autonomy ladder above.

## Reporting

Found a hole? Open a GitHub issue with the `security` label (or a private advisory).
