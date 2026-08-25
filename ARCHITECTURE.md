# Architecture

One runtime, many skills. A FastAPI **bridge** hosts the Claude Agent SDK, a permission
gate, a scheduler, and the memory/intelligence layers; a Next.js **web UI** (optionally
wrapped in a Tauri **desktop shell**) is the HUD on top.

```
┌────────────────────┐     SSE / REST      ┌─────────────────────────────────────────┐
│  Web UI / Desktop  │ ◄─────────────────► │  Bridge (runner/server.py, :8000)       │
│  Next.js + Tauri   │                     │                                         │
│  wake word · TTS   │                     │  autoroute → Profile → build_options    │
└────────────────────┘                     │        │                                │
                                           │        ▼                                │
                                           │  Claude Agent SDK (shells out to the    │
                                           │  Claude Code CLI)                       │
                                           │        │ every tool call                │
                                           │        ▼                                │
                                           │  permission gate (permissions.py)       │
                                           │   · write_root confinement              │
                                           │   · git/PR grants · DB guards           │
                                           │   · destructive-command deny            │
                                           ├─────────────────────────────────────────┤
                                           │  scheduler (tasks.json ledger)          │
                                           │   scan · sweep · night shift · tickets  │
                                           │   standup · consolidate · taste · opp   │
                                           ├─────────────────────────────────────────┤
                                           │  memory/ (markdown) · recall.db (FTS5)  │
                                           │  attention queue · knowledge graph      │
                                           │  audit.jsonl · transcripts              │
                                           └─────────────────────────────────────────┘
```

## 1. Skills and Profiles

A skill = `skills/<name>/SKILL.md` (instructions) + a `Profile` (`runner/profiles.py`) — the
execution envelope: file-write scope, git/PR grants, optional DB target, budget governors.
The shared runner (`agent_runner.build_options`) turns a Profile into SDK options + the
`canUseTool` gate. **Capability comes from the Profile, never from the prompt.**

`local_skill=True` skills load from this repo and run in the personal workspace
(`JARVIS_WORKSPACE`). Repo-targeting skills resolve their repo via `skills_loader.resolve_repo`
(env-driven; see SKILLS.md) and run in isolated clones — a local bare-mirror cache makes
clone-per-task cheap.

## 2. The chat path

`POST /api/chat` (SSE). A `WebSession` holds a live SDK client per conversation. Per turn:

1. **Autoroute** (`server.autoroute`): keyword heuristic + knowledge-graph hint + optional
   small-model classifier pick the skill; a granted write posture may unlock. Manual `/skill`
   pins win.
2. **Model tiering** (`model_router.py`): "Auto" picks Haiku/Sonnet/Opus per task from
   heuristics + outcome history; failed shapes escalate.
3. **Recall injection**: an FTS query over memory + past transcripts prepends a compact
   "from memory:" block when clearly relevant.
4. The turn streams; `[JARVIS:…]` directives (skill/model/effort switches) are intercepted
   in-stream and applied silently — context is preserved across hot-swaps and resumes.
5. Transcript, audit entry, run-log line, and knowledge-graph updates are written after.

## 3. Background work

The scheduler (`scheduler.py`) runs a durable task ledger (`tasks.json`): user-queued jobs
("run this overnight"), system tasks (night shift, estate sweep, ticket watcher, standup,
memory consolidation, taste refresh, opportunity pitch), and follow-ups those spawn. Tasks
carry budgets, retry-once-with-escalation, park on repeated failure, and record lineage
(`source` chains) — which the **Delegation Ledger** (`agenda.missions`) groups into missions.
Results land in the **attention queue** → the morning **brief**.

Headless dispatch of write-capable work requires an autonomy grant (`autonomy.py` ladder)
or an operator approval from the brief.

## 4. Memory and intelligence

- `memory/*.md` — persistent operator memory, editable in the UI, loaded into prompts for
  `load_memory` skills. Weekly consolidation distills the week into a digest.
- `recall.py` — SQLite FTS5 over memory + all transcripts; powers history search and recall
  injection. Incremental, self-pruning index.
- `knowledge_graph.py` — entities (clients, repos, skills) + relationships mined from runs;
  feeds routing hints and "connect the dots" brief items.
- `analytics.py` / `self_improve.py` — rhythm detection, skill-synthesis candidates,
  reliability suggestions; all read the audit log.
- `taste.py` / `shadow.py` — the "twin" layer: a taste profile mined from your commits, and
  judgment shadowing (predict-your-call → score → per-domain agreement) that gates
  trust promotion suggestions.

## 5. Voice

Fully local: Piper (neural TTS, `tts.py` with a thread-safe on-disk cache) and whisper.cpp
(STT, `stt.py`, vocabulary-biased via `JARVIS_STT_HINTS`). The browser's Web Speech API only
handles wake-word listening; captured commands are transcribed locally. Falls back to
browser speech when neither binary is installed.

## 6. File map

```
runner/
  server.py         # FastAPI bridge: chat SSE, brief, tasks, sessions, memory, voice APIs
  agent_runner.py   # Profile → SDK options + gate; the shared run loop
  permissions.py    # the mechanical gate (write scope, git/PR, DB, destructive commands)
  profiles.py       # the skill registry (Profiles)
  skills_loader.py  # SKILL.md loading, repo resolution, isolated clones, workspace
  chat.py           # terminal REPL + shared per-skill session setup (setup_for)
  scheduler.py      # background loop over the task ledger
  tasks.py          # the durable ledger (queue, approvals, recurrence, overnight report)
  model_router.py   # Auto model tiering + escalation
  brief.py agenda.py attention.py    # morning sync, missions, one attention queue
  night.py estate.py tickets.py      # night shift, estate sweep, Jira watcher/standup
  taste.py shadow.py opportunity.py  # the twin layer
  recall.py memory_files.py consolidate.py knowledge_graph.py intel.py analytics.py
  tts.py stt.py     # local voice
  autonomy.py risk.py limits.py fsio.py audit.py transcripts.py …
skills/<name>/SKILL.md
web/                # Next.js UI (HUD, brief card, delegation drawer, skill ring, voice)
desktop/            # Tauri shell + PyInstaller sidecar scripts
tests/              # hermetic unit suite
```

## 7. Design invariants

- The gate, not the prompt, is the security boundary (see SECURITY.md).
- Durable state writes go through `fsio.atomic_write_text`.
- Background prompts treat external text as data, not instructions.
- Everything the UI shows comes from the bridge's own disk state — no third-party services.
