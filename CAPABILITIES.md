# What Jarvis can do — and where you can take it

A map of the capabilities in this repo today, who they serve, and the expansion paths the
architecture was built for. (How-to details live in [SETUP.md](SETUP.md),
[ONBOARDING.md](ONBOARDING.md), and [SKILLS.md](SKILLS.md).)

## Capabilities today

### Converse and assist
- Streaming chat (web HUD or desktop app) with a personal **assistant** skill: research
  with live web access, drafting, planning, explaining code, file work in a sandboxed
  personal workspace.
- **Hands-free voice**: wake word ("Jarvis…"), local speech-to-text (whisper.cpp), neural
  text-to-speech (Piper) — zero cloud speech APIs, zero per-word cost.
- **Memory**: persistent Markdown memory it cites and updates ("remember that…"), full-text
  recall over every past conversation, weekly consolidation into a digest.
- **Skill autorouting**: it picks the right capability per message and switches silently
  mid-task; you can pin one. "Auto" model tiering routes each task to the cheapest capable
  Claude model and escalates on failure.

### Work your codebase (any language)
- **Estate registry**: register any number of git repos ([ONBOARDING.md](ONBOARDING.md)).
- **repo-assistant** — read-only investigation of any registered repo: explain, audit, trace.
- **repo-engineer** — makes changes in an isolated clone and opens a **pull request** (your
  working copy is never touched; merge is the human gate).
- **review-pr** — reviews any GitHub PR; posts inline comments only with an explicit flag.
- **Nightly estate sweep** — repo health in your morning brief: dangling WIP, stale
  branches, unreviewed PRs.
- **Night shift** — while you sleep, it assesses repos and queues small, safe fix PRs,
  learning from which ones you merge vs. close.

### Run your workday
- **Morning brief**: absence-aware greeting, prioritized items (Critical / Needs you /
  Intelligence / FYI), today's intent list with one-tap veto.
- **Jira**: ticket triage in chat (via the Atlassian MCP), a watcher that drafts an
  implementation plan *inside the mapped repo* for every new assigned ticket, and a daily
  standup composed from your real commits and ticket states.
- **Delegation ledger**: every background mission — lineage, cost, PRs, status — in one
  panel; queue work from chat with "do this overnight".
- **Calendar & ops awareness** (optional): point it at an `.ics` file for pre-flight prep
  the night before events; watch AWS Lambda error rates via CloudWatch.

### Learn you, safely
- **Taste profile** mined from your commits; **judgment shadowing** that predicts your
  calls, scores itself, and earns trust per domain.
- **Earned autonomy**: action classes start supervised; a clean track record makes
  promotion *offerable* — you grant it with one tap. Production access is never
  self-promotable.
- **Mechanical safety**: every tool call passes a permission gate (path confinement,
  PR-as-gate, destructive-command denial, optional read-only DB enforcement). Prompts ask;
  the gate enforces. See [SECURITY.md](SECURITY.md).

## Who is it for?

**Software engineers / developers** — the deepest fit today. Your repos become an estate
Jarvis sweeps, fixes, and reasons over; Jira tickets arrive pre-planned; standups write
themselves; PRs get reviewed; and the trust ladder means it earns more autonomy only as
its judgment converges with yours.

**Engineers beyond software** (data, ops, platform) — the same machinery works on anything
git-shaped: Terraform/IaC repos, notebooks, pipeline configs. The optional gated-DB layer
adds read-only production investigation and dry-run-then-approve writes against a demo
database. CloudWatch watching and scheduled headless jobs cover the ops loop.

**Non-technical users** — the assistant + voice + memory + mac-control slice needs no
programming: research and drafting with sources, "remember that…" durable memory, daily
scheduled jobs ("check the weather and my calendar every morning"), and Mac automation
(open apps, play music, run Shortcuts) by voice. Setup is the one technical hurdle — the
guided path (open Claude Code, say "set me up", see [CLAUDE.md](CLAUDE.md)) exists exactly
for this.

## Stacks it speaks today

| Stack | Support |
|---|---|
| **Any git repo, any language** | Estate features are language-agnostic (git + your repo's own tooling) |
| **GitHub** | PRs, reviews, stale-PR detection via `gh` / `GITHUB_TOKEN` |
| **Jira / Confluence** | Atlassian MCP tools + REST watcher/standup |
| **macOS** | Desktop app, launchd services, mac-control (AppleScript / Shortcuts) |
| **Postgres** | Optional gated-DB layer: enforced read-only replicas, approve-gated demo writes |
| **AWS** | Optional CloudWatch Lambda error watching |
| **Calendar** | Any `.ics` feed |
| **Anthropic Claude** | Haiku / Sonnet / Opus tiering with escalation; subscription or API key |

The runtime itself is Python (FastAPI) + Next.js + Tauri — but what it *operates on* is
whatever your repos and tools are.

## Where you can take it

The extension points are deliberately few and simple:

1. **A skill** (`SKILL.md` + Profile) — new behavior with least-privilege capability. Ask
   the built-in skill-builder to draft one.
2. **An MCP server** (`runner/mcp.py`) — new *tools* every skill can use. Anything with an
   MCP server (Slack, Notion, Linear, GitLab, Sentry, Grafana, Home Assistant, …) is one
   config block away.
3. **A scheduler task** (`runner/scheduler.py`) — new recurring background work with
   budgets, retries, and brief reporting for free.
4. **An intelligence layer** (`runner/analytics.py`, `intel.py`) — new patterns mined from
   the audit log into the brief.

Ideas by audience, roughly easiest-first:

**For developers**
- CI watcher: poll GitHub Actions, brief you on red mains, queue a fix draft for failures.
- Dependency patrol: nightly `npm audit` / `pip-audit` across the estate → small update PRs.
- Release-notes writer: draft the changelog from merged PRs each Friday.
- GitLab/Gitea support: swap the `gh` calls in `estate.py`/`night.py` behind a thin interface.
- Linear/Notion/Slack via MCP: tickets and standups for non-Jira teams.

**For engineers**
- Incident triage skill: read your alert webhook or Sentry/Grafana MCP, correlate with
  recent deploys from the estate, draft the timeline.
- More DB targets: the gated-DB layer generalizes to MySQL/BigQuery read-only investigation.
- Runbook skills: encode your on-call runbooks as SKILL.md files — executable, gated docs.
- K8s awareness: a read-only `kubectl` skill (the gate already denies mutating verbs
  patterns you configure).

**For non-technical users**
- Email/calendar drafting via an MCP server for your provider.
- Journaling: a nightly task that interviews you by voice and files entries in memory.
- Household ops: bills/renewals from an `.ics` or a notes file into the morning brief.
- Home Assistant MCP: "Jarvis, lights" — the wake word is already listening.

**For the ambitious**
- The Twin: taste + shadowing are the seed of an assistant that drafts *as you* — expand
  shadowing domains until delegation is the default and review is the exception.
- Multi-box: run the bridge on a home server; the UI is already a thin client (CORS knob
  + a reverse proxy are the only work).
- Local models: `runner/llm.py` isolates the small-model calls — point them at a local
  runner for the classify/summarize paths and keep frontier models for the hard turns.

PRs welcome — [SKILLS.md](SKILLS.md) for the skill format, [CLAUDE.md](CLAUDE.md) for
working conventions.
