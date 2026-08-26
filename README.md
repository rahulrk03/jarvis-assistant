# Jarvis — a personal AI assistant you actually own

An Iron-Man-inspired personal assistant built on the [Claude Agent SDK](https://docs.claude.com/en/api/agent-sdk/overview).
It lives on your machine, talks (fully local voice — no cloud speech APIs), remembers,
works while you sleep, and is extended by dropping in **skills** — small Markdown-defined
capabilities with per-skill safety profiles.

**Everything runs locally.** Your conversations, memory, transcripts, and voice audio never
leave your machine (model calls go to Anthropic; everything else is on-disk).

## What it does

- **Chat + voice** — a web/desktop HUD with streaming replies, wake-word ("Jarvis…"),
  local speech-to-text (whisper.cpp) and neural text-to-speech (Piper). No paid speech APIs.
- **Skills** — each skill is a folder with a `SKILL.md` (the instructions) plus an execution
  *Profile* (what it may touch: files, git, PRs, databases). An autorouter picks the right
  skill per message; you can pin one manually.
- **Safety model** — every tool call passes a permission gate derived from the skill's
  profile. Write-capable skills work in **isolated clones** and finish as **pull requests**
  (the PR is the human gate). Destructive commands are denied unless you explicitly unlock.
- **Memory** — persistent Markdown memory + full-text recall over every past conversation,
  consolidated weekly into a digest. Ask "what did we decide about X last month?" and it knows.
- **The morning brief** — on open, Jarvis greets you with what happened while you were away:
  finished background jobs, tickets that landed, stale PRs, patterns it noticed.
- **Overnight engineer** — a scheduler runs queued work headlessly: night-shift repo
  assessments that open small fix PRs, estate sweeps across your projects, a drafted standup,
  Jira ticket watching with auto-drafted implementation plans.
- **Delegation ledger** — every background mission (its cost, PRs, status lineage) in one
  panel, with one-tap veto over tomorrow's agenda.
- **Model tiering** — an "Auto" mode routes each task to the cheapest capable Claude model
  (Haiku for chit-chat, Sonnet for standard work, Opus for hard problems) with automatic
  escalation when a task fails.
- **Trust ladder** — autonomy is earned: action classes (open a PR, write to a demo DB) start
  supervised and can be promoted after a clean track record. Production access is never
  self-promotable.

## Quickstart

Prerequisites: **Python 3.11+**, **Node 20+**, the **[Claude Code](https://claude.com/claude-code) CLI**
(the SDK shells out to it), and either a Claude subscription (`claude setup-token`) or an
`ANTHROPIC_API_KEY`.

```bash
git clone https://github.com/rahulrk03/jarvis-assistant.git
cd jarvis-assistant

# Python bridge
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env        # then edit: auth, workspace path, optional integrations

# Web UI
cd web && npm install && cd ..

# Run (two terminals)
.venv/bin/uvicorn runner.server:app --port 8000     # the bridge
cd web && npm run dev                                # the UI → http://localhost:3100
```

Open http://localhost:3100 — Jarvis boots, greets you, and you're talking.

> **Prefer a guided setup?** This repo ships a [CLAUDE.md](CLAUDE.md): open
> [Claude Code](https://claude.com/claude-code) here and say **"set me up"** — Claude runs
> the install, walks you through `.env`, and onboards your repos interactively. Later,
> "onboard my repos" or "add a skill" work the same way.

- **Tests**: `.venv/bin/python -m pytest tests/` (hermetic — no network, no credentials).
- **Desktop app**: see [SETUP.md](SETUP.md#desktop-app) (Tauri shell + frozen bridge sidecar).
- **Voice**: see [SETUP.md](SETUP.md#voice-free-and-fully-local) (Piper + whisper.cpp, both free).

## Adding your own skills

Two ways:

1. **Ask Jarvis.** Switch to the `skill-builder` skill and describe what you want ("teach
   yourself to review my team's release notes"). It interviews you and drafts a `SKILL.md`
   + Profile for your review.
2. **By hand.** Drop a folder in `skills/<name>/SKILL.md` and register a Profile — the full
   guide with the safety-field reference is in [SKILLS.md](SKILLS.md).

Skills shipped in the box: `assistant` (default), `repo-assistant`, `repo-engineer`,
`review-pr`, `jira-triage`, `mac-control`, `skill-builder`.

## Configuration

Everything is env-driven — see [.env.example](.env.example) for the full annotated list.
The important ones:

| Variable | What it does |
|---|---|
| `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` | Auth (subscription token preferred) |
| `JARVIS_WORKSPACE` | The assistant's personal working directory (default `~/jarvis-workspace`) |
| `JARVIS_MODEL` | Default model (or use the UI's Auto tiering) |
| `JARVIS_MAX_USD` | Per-run cost ceiling (`0` = uncapped for local use) |
| `JARVIS_PROJECTS_FILE` | Estate registry path (default `./projects.json`; see ONBOARDING.md) |
| `ATLASSIAN_URL` / `ATLASSIAN_USERNAME` / `ATLASSIAN_API_TOKEN` | Enables the Jira ticket watcher + triage |
| `GITHUB_TOKEN` | Lets write skills push branches and open PRs |
| `JARVIS_STT_HINTS` | Comma-separated domain words to bias local speech recognition |

## Documentation

- [CAPABILITIES.md](CAPABILITIES.md) — what it can do, who it's for, and where to take it
- [ONBOARDING.md](ONBOARDING.md) — register your repos: the estate, Jira mapping, PR access, multi-repo examples
- [SETUP.md](SETUP.md) — full install: bridge, UI, desktop app, voice, scheduler, launchd
- [SKILLS.md](SKILLS.md) — the skill system: SKILL.md format, Profiles, safety fields, examples
- [ARCHITECTURE.md](ARCHITECTURE.md) — how the pieces fit: bridge, gate, scheduler, memory, Twin modules
- [SECURITY.md](SECURITY.md) — the safety model in depth

## License

MIT — see [LICENSE](LICENSE).
