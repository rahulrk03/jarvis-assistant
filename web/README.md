# Jarvis chat UI

A Next.js front end that replicates the Claude chat experience over the Jarvis skill agents.
It's a thin client: a clean streaming chat (token-by-token text, collapsible thinking, tool-call
cards) talking to the Python SSE bridge in [`runner/server.py`](../runner/server.py), which holds
a live `ClaudeSDKClient` per session — the same write gate and read-only DB enforcement as the
terminal REPL.

```
browser ──/api/*──▶ Next.js (rewrite) ──▶ runner/server.py (FastAPI/SSE) ──▶ Claude Agent SDK
```

## Run it (two terminals)

**1. The agent bridge** (from the repo root — needs your `.env` with a Claude credential):

```bash
uv pip install -e ".[web]"          # fastapi + uvicorn (first time only)
./.venv/bin/uvicorn runner.server:app --port 8000
```

**2. The UI:**

```bash
cd web
npm install
npm run dev        # http://localhost:3000
```

Open http://localhost:3000 and chat. The bridge defaults to the read-only
default skill; point the UI at a bridge on another host with
`JARVIS_BRIDGE_URL`.

## What it does (and deliberately doesn't)

- **Does:** streaming responses, markdown, collapsible thinking, expandable tool calls with
  inputs/results, per-turn cost, new chat, stop generation — the Claude chat experience.
- **Doesn't:** no auth, no persisted history, no skill/mode switcher, no settings. Just the chat.
