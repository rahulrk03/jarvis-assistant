# JARVIS — macOS desktop app (Tauri)

A native macOS shell so JARVIS comes alive when you open your laptop: it lives in the **menu bar**,
can launch the local **Python bridge**, opens the existing Next.js UI in a native window
(boot sequence → "long time no see" → morning briefing run automatically), and can **start on
login**. The wrapper is intentionally thin — all behaviour is the web UI + `runner/` bridge that
already exist (this is the packaging milestone the backlog parked).

> Scope: laptop = the `assistant` + non-DB skills. The DB skills (`ingestion-data-debugging`,
> `*-demo-seeding`) need VPC/RDS reach and won't work off-VPN — the UI degrades gracefully.

## Layout

```
desktop/
├── src-tauri/            # the native app (Rust + Tauri v2)
│   ├── src/main.rs       # tray (menu bar), optional bridge launch, hide-on-close
│   ├── tauri.conf.json   # window → http://localhost:3100
│   └── capabilities/     # core window perms (show/hide/focus from the tray)
├── dist/                 # placeholder frontend (real UI is the Next server)
├── scripts/
│   ├── build-bridge-sidecar.sh  # PyInstaller-freeze runner/server.py → standalone bridge binary
│   └── bridge_entry.py          # uvicorn entry for the frozen bridge
└── LaunchAgent/          # login-item plist
```

**Bridge launch is optional + env-driven.** `main.rs` starts the bridge only if `JARVIS_BRIDGE_CMD`
is set (so the app builds/runs in dev without freezing Python first). In dev you run the bridge
yourself; for a self-contained build, freeze it and point `JARVIS_BRIDGE_CMD` at the binary.

## Prerequisites

- **Rust** + **Tauri CLI v2**: `curl https://sh.rustup.rs -sSf | sh` then `cargo install tauri-cli --version '^2'`
- **Node** (for the web UI) and the repo's **Python venv** (for the bridge).
- App **icons**: drop `icon.icns` + `icon.png` into `src-tauri/icons/` (Tauri can generate them:
  `cargo tauri icon path/to/logo.png`). They're git-ignored so each build supplies its own.

## Architecture: one origin

The **bridge serves the UI *and* the API on `:8000`** (FastAPI mounts the static export at `/`, after
the `/api/*` routes). The Tauri window just loads `http://localhost:8000`. This matters: the React app
makes ~20 **relative** `/api/...` calls (health, skills, brief, sessions, memory…) — only chat/apply
used a configurable base. Embedding the static export in the app binary (origin `tauri://localhost`)
broke all those relative calls (the UI sat on "Connecting…"). Serving from the bridge makes everything
same-origin, so every call just works — no proxy, no CORS, no rewriting call sites.

## Dev run

```bash
# 1. build the UI the bridge serves (static export → web/out)
cd web && STATIC_EXPORT=1 npm run build
# 2. bridge (serves UI + API on :8000) — your CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY in .env
./.venv/bin/uvicorn runner.server:app --port 8000
# 3. native window (loads http://localhost:8000)
cd desktop/src-tauri && cargo tauri dev
```

For live web hot-reload, run `npm run dev` and use a browser at `:3100` (Next's `/api` proxy);
the desktop window is for the packaged experience.

## Production build (.app)

```bash
cd desktop/src-tauri && cargo tauri build
# → target/release/bundle/macos/Jarvis.app   (window loads http://localhost:8000)
```

`beforeBuildCommand` runs the static export (`STATIC_EXPORT=1 npm run build` → `web/out`), which the
bridge serves. The **only** runtime dependency is the Python bridge (the login agent runs it; see
below). The `claude` CLI must be on PATH for chatting.

> After moving the repo, `cargo clean` once — `target/` carries absolute paths from the old location
> and the build fails with a stale-permissions error otherwise.

**`.dmg`:** add `"dmg"` back to `bundle.targets` and build on a normal desktop login session — the dmg
packager drives Finder via AppleScript and can't run headless. The `.app` target needs no GUI session.

## Start on login (full stack: bridge + app + spoken brief)

```bash
./desktop/scripts/install-login-item.sh      # remove with: --remove
```

This installs **two** `RunAtLoad` LaunchAgents:
- `com.jarvis.bridge` — the Python bridge as a **KeepAlive daemon** (stays up, relaunches if it
  dies). It must be its own agent: a bridge spawned by the one-shot launcher gets reaped by launchd
  when that launcher exits.
- `com.jarvis.desktop` — a one-shot ([`jarvis-launch.sh`](scripts/jarvis-launch.sh)) that waits for
  `:8000`, then opens `Jarvis.app` → boot sequence + spoken morning brief.

The installer stages the launcher in `~/Library/Application Support/Jarvis/` and writes absolute
paths into both plists. Verified end-to-end: cold-start at login, persistence after the launcher
exits, and KeepAlive revival.

> ⚠️ **The repo must live OUTSIDE `~/Documents` / `~/Desktop` / `~/Downloads`.** macOS TCC blocks
> `launchd`-spawned processes (the bridge's Python) from those folders — the bridge fails to
> cold-start at login with `Operation not permitted`. Keep the project somewhere like `~/Developer/`
> (this is why it was moved there). The app itself launches fine via LaunchServices regardless; it's
> the bridge that's gated.

App-only autostart (no bridge) is also possible via **System Settings → General → Login Items → +**
→ `Jarvis.app`, but then you start the bridge yourself and there's no brief until it's up.

## Secrets

`ANTHROPIC_API_KEY` (and any other config) are read by the bridge from the repo `.env` / your
environment. Single-user, your machine only — never distribute the built app.

## Status

**`cargo tauri build` produces a working standalone `Jarvis.app`** (≈10 MB) — verified end-to-end:
release compile ✓, static export embedded ✓, app bundle ✓. Working: tray menu-bar app, embedded UI
(no Node at runtime), optional env-driven bridge launch, hide-on-close, login plist, freeze script.

Remaining (smaller): `.dmg` packaging (needs a desktop login session — see above), optional bridge
freeze for a Python-free bundle, and code-signing/notarization if you ever distribute it (you
shouldn't — it carries your keys; single-user only).
