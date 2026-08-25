# Setup

Full install guide. The quickstart in [README.md](README.md) covers the minimum; this file
covers everything: desktop app, voice, scheduler, and the optional integrations.

## 1. Prerequisites

- **Python 3.11+** and **Node 20+**
- **Claude Code CLI** — the Agent SDK shells out to it: `npm install -g @anthropic-ai/claude-code`
- **Auth** (one of):
  - Claude subscription: `claude setup-token` → put the token in `.env` as `CLAUDE_CODE_OAUTH_TOKEN`
  - API key: `ANTHROPIC_API_KEY=sk-ant-…`
- Optional: `gh` CLI (authenticated) for PR-opening skills; `git` identity configured.

## 2. Bridge + web UI

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env                                  # edit it
.venv/bin/python -m pytest tests/                     # hermetic; should be all green

.venv/bin/uvicorn runner.server:app --port 8000       # bridge (API + serves the built UI)
cd web && npm install && npm run dev                  # dev UI on :3100 (proxies /api → :8000)
```

For a production-style single process: `cd web && STATIC_EXPORT=1 npm run build` — the bridge
then serves the static UI itself at http://localhost:8000 (one origin, no CORS).

## 3. Desktop app

The desktop app is a thin [Tauri](https://tauri.app) shell over `http://localhost:8000`, with
the bridge frozen into a sidecar binary so it runs without a Python install.

```bash
# one-time: Rust toolchain for Tauri
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh

cd web && STATIC_EXPORT=1 npm run build && cd ..      # bake the UI
./desktop/scripts/build-bridge-sidecar.sh             # PyInstaller-freeze the bridge
cd desktop && npm install && npm run tauri build      # → src-tauri/target/release/bundle/macos/Jarvis.app
```

`desktop/scripts/install-login-item.sh` installs a launchd agent so the bridge starts at
login (macOS). After rebuilding the bridge, reload it:
`launchctl bootout gui/$(id -u)/com.jarvis.bridge; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jarvis.bridge.plist`.

## 4. Voice (free and fully local)

No cloud speech APIs, no per-word billing:

- **TTS — [Piper](https://github.com/rhasspy/piper)**: `pip install piper-tts`, then download
  a voice (e.g. `en_GB-alan-medium`) into `~/jarvis-workspace/voices/`. Set
  `JARVIS_TTS=piper` and `JARVIS_PIPER_VOICE=<path>.onnx`.
- **STT — [whisper.cpp](https://github.com/ggml-org/whisper.cpp)**: `brew install whisper-cpp`,
  download `ggml-small.en.bin`, set `JARVIS_STT=whisper` + `JARVIS_WHISPER_MODEL=<path>`.
  Bias domain words with `JARVIS_STT_HINTS="myproject, kubernetes, …"`.
- **Wake word**: browser Web Speech API listens for "Jarvis" continuously; captured commands
  are transcribed locally by whisper. Toggle in the header.

Without either installed, Jarvis falls back to the browser's built-in speech — still free.

## 5. The scheduler and background work

The bridge runs a task scheduler (ledger at `<workspace>/tasks.json`). Background system
tasks seed themselves on first run — all optional, all env-tunable:

| Task | Default | Env knob |
|---|---|---|
| Anomaly scan | every 6h | `JARVIS_SCAN` |
| Estate sweep (repo health, stale PRs) | daily 06:30 | `JARVIS_SWEEP` |
| Night shift (assess repos, queue small fix PRs) | daily 02:30 | `JARVIS_NIGHT_SHIFT` |
| Memory consolidation | Sun 05:00 | `JARVIS_CONSOLIDATE` |
| Taste profile refresh (learns your code style) | Sat 06:30 | `JARVIS_TASTE` |
| Jira ticket watcher → draft plans | every 2h | `JARVIS_TICKETS` (needs Atlassian creds) |
| Standup draft | daily 08:45 | `JARVIS_STANDUP` |
| Opportunity pitch (one proactive build idea) | Wed 03:30 | `JARVIS_OPPORTUNITY` |

Set any to `off` to disable. Queue your own from chat: "run this overnight" — the assistant
emits a job the scheduler picks up, and results land in the morning brief.

## 6. The estate registry

`projects.json` at the repo root (or via `JARVIS_PROJECTS_FILE`) lists the repos Jarvis may reason over — the
night shift, estate sweep, and repo skills all read it:

```json
{"projects": [
  {"name": "my-service", "path": "~/code/my-service", "jira": "PROJ"}
]}
```

`"jira": "PROJ"` maps Jira ticket keys (PROJ-123) to the repo so ticket-watcher draft plans
run grounded in the actual code. **Full guide with multi-repo examples: [ONBOARDING.md](ONBOARDING.md).**

## 7. Optional integrations

- **Jira**: `ATLASSIAN_URL`, `ATLASSIAN_USERNAME`, `ATLASSIAN_API_TOKEN` — enables the
  ticket watcher, standup composer, and `jira-triage` (which also uses the Atlassian MCP).
- **GitHub**: `GITHUB_TOKEN` (or an authenticated `gh`) — write skills push branches + PRs.
- **Autonomy grants**: in the UI, grant `open_pr` to let the night shift open PRs unattended;
  everything starts supervised. Production classes are not self-promotable.
