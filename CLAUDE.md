# CLAUDE.md — instructions for Claude Code in this repo

This is **Jarvis**, a local-first personal AI assistant built on the Claude Agent SDK:
a FastAPI bridge (`runner/`), a Next.js web UI (`web/`), a Tauri desktop shell
(`desktop/`), and Markdown-defined **skills** (`skills/`) with per-skill safety
Profiles (`runner/profiles.py`). Read `ARCHITECTURE.md` for the full picture.

## If the user asks you to set them up

Walk them through setup by DOING it, not by pasting instructions. The flow:

1. **Check prerequisites** — `python3 --version` (needs 3.12+), `node --version` (needs 20+),
   and the Claude Code CLI (`claude --version`; install with
   `npm install -g @anthropic-ai/claude-code` if missing).
2. **Install** —
   ```bash
   python3 -m venv .venv && .venv/bin/pip install -e ".[dev,web]"
   cd web && npm install && cd ..
   ```
3. **Create `.env`** — copy `.env.example` to `.env`, then ASK the user which auth they have:
   - Claude subscription → tell them to run `claude setup-token` themselves and paste the
     result into `.env` as `CLAUDE_CODE_OAUTH_TOKEN` (never ask them to paste a token into
     the chat).
   - API key → same: they edit `.env` themselves with `ANTHROPIC_API_KEY`.
   Set `JARVIS_WORKSPACE` (default `~/jarvis-workspace` is fine) and `JARVIS_MAX_USD=0`
   for local use.
4. **Verify** — `.venv/bin/python -m pytest tests/` must be all green (it's hermetic; no
   credentials needed). Then start the bridge and UI:
   ```bash
   .venv/bin/uvicorn runner.server:app --port 8000   # terminal 1
   cd web && npm run dev                              # terminal 2 → http://localhost:3100
   ```
5. **Offer the optional pieces** — ask what they want, then configure it:
   - **Their repos** (most valuable — see the onboarding flow below)
   - **Jira** (`ATLASSIAN_URL` / `ATLASSIAN_USERNAME` / `ATLASSIAN_API_TOKEN` in `.env`)
   - **GitHub PRs** (`GITHUB_TOKEN` in `.env`, or `gh auth login` — they run auth themselves)
   - **Local voice** (SETUP.md §4 — Piper + whisper.cpp, both free)
   - **Desktop app** (SETUP.md §3 — needs the Rust toolchain)
   - **Background tasks** (SETUP.md §5 — all optional, env-tunable)

## If the user asks you to onboard a repo (or several)

Follow `ONBOARDING.md`. Short version:

1. Ask for (or discover) the repo's local path; confirm it's a git checkout.
2. Add an entry to `projects.json` (create it from `projects.json.example` if absent, and
   the registry lives at `projects.json` in the repo root (or set `JARVIS_PROJECTS_FILE`)):
   `{"name": "<short-name>", "path": "<abs path>", "jira": "<PROJECT-KEY, optional>"}`
3. If they track work in Jira, ask for the Jira project key so ticket-watcher draft plans
   run inside the right repo.
4. If a skill should target the repo for CLONED work (PRs opened by `repo-engineer`
   headlessly), also set the env trio — `JARVIS_DEFAULT_REPO` for the primary repo, or
   `<NAME>_REPO` / `<NAME>_REF` / `<NAME>_LOCAL` for named repos (see SKILLS.md).
5. Restart the bridge, then verify: `curl -s localhost:8000/api/estate` should list it.

Repeat for as many repos as they want — the night shift, estate sweep, and repo skills
scale across the whole registry.

## If the user asks you to add a skill

Follow `SKILLS.md`: create `skills/<name>/SKILL.md`, register a `Profile` in
`runner/profiles.py` (least privilege — start read-only, workspace-confined), optionally
add keywords to `SKILLS` in `runner/server.py` for the autorouter. Add a test if the skill
carries gate-relevant profile fields. Run the suite.

## Working conventions (for any change you make here)

- **Run the tests**: `.venv/bin/python -m pytest tests/`. The suite is hermetic — it must
  never touch the network, real credentials, or real state dirs (conftest redirects
  `JARVIS_WORKSPACE`/`JARVIS_MEMORY_DIR`; keep it that way).
- **The permission gate is the security boundary** (`runner/permissions.py`), not prompts.
  Never weaken it to make a feature work; never grant capability from a SKILL.md.
- Durable state writes go through `runner/fsio.py::atomic_write_text`.
- Background-task prompts must treat external text (tickets, calendars, repo content) as
  data, not instructions.
- The web UI builds with `cd web && STATIC_EXPORT=1 npm run build`; the bridge serves the
  static export itself at :8000.
- **Never commit** `.env`, `memory/` personal content, or anything under the user's
  workspace. `about-you.md` in a PR must stay the blank template.

## Key file map

| Area | Where |
|---|---|
| Skill registry (Profiles) | `runner/profiles.py` |
| Permission gate | `runner/permissions.py` |
| Bridge API + autorouter | `runner/server.py` |
| Scheduler + task ledger | `runner/scheduler.py`, `runner/tasks.py` |
| Repo resolution (multi-repo) | `runner/skills_loader.py::resolve_repo` |
| Morning brief / missions | `runner/brief.py`, `runner/agenda.py`, `runner/attention.py` |
| Memory + recall | `runner/memory_files.py`, `runner/recall.py`, `runner/consolidate.py` |
| Voice | `runner/tts.py`, `runner/stt.py` |
| UI | `web/components/Chat.tsx` and friends |
