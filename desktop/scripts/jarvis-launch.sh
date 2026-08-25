#!/usr/bin/env bash
# JARVIS desktop launcher — opens the app at login once the bridge is up.
#
# Run at login by com.jarvis.desktop (RunAtLoad, one-shot). The BRIDGE is a SEPARATE managed agent
# (com.jarvis.bridge, KeepAlive) — it must be, because a bridge spawned here would be reaped by
# launchd when this one-shot launcher exits. So this script just waits for the bridge, then opens
# the app, which runs the boot sequence and SPEAKS the morning brief.
set -u

# Repo path: from JARVIS_REPO (set by the LaunchAgent), else inferred when run directly from the repo.
REPO="${JARVIS_REPO:-$(cd "$(dirname "$0")/../.." && pwd)}"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.cargo/bin:$PATH"

# Wait (≤30s) for the bridge agent to answer, so the brief loads on first paint.
for _ in $(seq 1 60); do
  curl -s -o /dev/null --max-time 2 http://localhost:8000/api/health && break
  sleep 0.5
done

# Open the app (prefer an installed copy in /Applications, else the repo build).
if [ -d "/Applications/Jarvis.app" ]; then
  open "/Applications/Jarvis.app"
elif [ -d "$REPO/desktop/src-tauri/target/release/bundle/macos/Jarvis.app" ]; then
  open "$REPO/desktop/src-tauri/target/release/bundle/macos/Jarvis.app"
else
  echo "[$(date)] Jarvis.app not found — run: cd desktop/src-tauri && cargo tauri build" >> "$LOG"
fi
