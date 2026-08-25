#!/usr/bin/env bash
# Install (or refresh) JARVIS login autostart: two LaunchAgents —
#   com.jarvis.bridge   the Python bridge as a KeepAlive daemon (RunAtLoad, restarts if it dies)
#   com.jarvis.desktop  a one-shot that waits for the bridge, then opens Jarvis.app (boot + brief)
# The bridge MUST be its own agent — a bridge spawned by the one-shot launcher gets reaped by
# launchd when that launcher exits. Idempotent. Uninstall: --remove.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
LA="$HOME/Library/LaunchAgents"
STAGE_DIR="$HOME/Library/Application Support/Jarvis"
LAUNCHER="$STAGE_DIR/jarvis-launch.sh"
VENV_UVICORN="$REPO/.venv/bin/uvicorn"
BRIDGE_DEST="$LA/com.jarvis.bridge.plist"
DESKTOP_DEST="$LA/com.jarvis.desktop.plist"

if [ "${1:-}" = "--remove" ]; then
  launchctl unload -w "$DESKTOP_DEST" 2>/dev/null || true
  launchctl unload -w "$BRIDGE_DEST" 2>/dev/null || true
  rm -f "$DESKTOP_DEST" "$BRIDGE_DEST"
  echo "✓ removed both agents (com.jarvis.bridge, com.jarvis.desktop)"
  exit 0
fi

# Bridge program: PREFER the PyInstaller-frozen self-contained binary (no venv/Python needed at
# login) when it's been built; fall back to the venv's uvicorn for a dev checkout.
FROZEN_BRIDGE="$REPO/desktop/src-tauri/binaries/jarvis-bridge"
if [ -x "$FROZEN_BRIDGE" ]; then
  USING_FROZEN=1
elif [ -x "$VENV_UVICORN" ]; then
  USING_FROZEN=0
else
  echo "✗ no bridge to run. Build the frozen binary (./desktop/scripts/build-bridge-sidecar.sh)"
  echo "  or set up the venv (uv venv && uv pip install -e '.[web]')."
  exit 1
fi
mkdir -p "$LA" "$STAGE_DIR"

# Stage the launcher out of the (possibly TCC-protected) repo into a launchd-executable location.
cp "$REPO/desktop/scripts/jarvis-launch.sh" "$LAUNCHER"
chmod +x "$LAUNCHER"

# Bridge agent — fill venv/repo/home placeholders.
sed -e "s#__VENV_UVICORN__#$VENV_UVICORN#g" -e "s#__JARVIS_REPO__#$REPO#g" -e "s#__HOME__#$HOME#g" \
  "$REPO/desktop/LaunchAgent/com.jarvis.bridge.plist" > "$BRIDGE_DEST"

# When the frozen binary exists, swap the bridge agent to run IT instead of `uvicorn runner.server:app`
# — a single self-contained executable, no system Python at login. The runner's repo-relative data
# dirs (memory/, skills/, web/out) resolve via __file__ inside the bundle when frozen, so point them
# back at the real checkout through the env knobs the runner honors (JARVIS_REPO_ROOT / JARVIS_WEB_DIR).
if [ "$USING_FROZEN" = "1" ]; then
  /usr/libexec/PlistBuddy -c "Delete :ProgramArguments" "$BRIDGE_DEST"
  /usr/libexec/PlistBuddy -c "Add :ProgramArguments array" "$BRIDGE_DEST"
  /usr/libexec/PlistBuddy -c "Add :ProgramArguments:0 string $FROZEN_BRIDGE" "$BRIDGE_DEST"
  /usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:JARVIS_REPO_ROOT string $REPO" "$BRIDGE_DEST"
  /usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:JARVIS_WEB_DIR string $REPO/web/out" "$BRIDGE_DEST"
  /usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:JARVIS_BRIDGE_PORT string 8000" "$BRIDGE_DEST"
fi

# Desktop agent — fill launcher/repo/home placeholders.
sed -e "s#__JARVIS_LAUNCHER__#$LAUNCHER#g" -e "s#__JARVIS_REPO__#$REPO#g" -e "s#__HOME__#$HOME#g" \
  "$REPO/desktop/LaunchAgent/com.jarvis.desktop.plist" > "$DESKTOP_DEST"

# Machine-local bridge env (gitignored, never committed): inject KEY=VALUE lines from
# bridge.env into the bridge agent's EnvironmentVariables. This is where opt-in secrets/flags live
# (e.g. JARVIS_ALLOW_PROD_APPLY=on) so the committed plist stays safe-by-default.
ENV_FILE="$STAGE_DIR/bridge.env"
if [ -f "$ENV_FILE" ]; then
  while IFS='=' read -r k v; do
    [ -z "$k" ] && continue
    case "$k" in \#*) continue ;; esac
    /usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:$k string $v" "$BRIDGE_DEST" 2>/dev/null \
      || /usr/libexec/PlistBuddy -c "Set :EnvironmentVariables:$k $v" "$BRIDGE_DEST"
  done < "$ENV_FILE"
  echo "  injected bridge env from $ENV_FILE"
fi

# Free :8000 so the managed bridge agent can bind it (kills any manually-started bridge).
lsof -ti :8000 2>/dev/null | xargs kill 2>/dev/null || true

# (Re)load both — bridge first so it's up before the desktop launcher waits on it.
launchctl unload -w "$DESKTOP_DEST" 2>/dev/null || true
launchctl unload -w "$BRIDGE_DEST" 2>/dev/null || true
launchctl load -w "$BRIDGE_DEST"
launchctl load -w "$DESKTOP_DEST"

echo "✓ installed JARVIS login autostart (repo: $REPO)"
if [ "$USING_FROZEN" = "1" ]; then
  echo "    com.jarvis.bridge   → $BRIDGE_DEST   (KeepAlive daemon, FROZEN binary — no venv needed)"
  echo "                          runs $FROZEN_BRIDGE"
else
  echo "    com.jarvis.bridge   → $BRIDGE_DEST   (KeepAlive daemon, venv uvicorn)"
  echo "                          tip: ./desktop/scripts/build-bridge-sidecar.sh then re-run this to go self-contained"
fi
echo "    com.jarvis.desktop  → $DESKTOP_DEST  (opens the app)"
echo "  Logs: ~/Library/Logs/jarvis-bridge.log  and  ~/Library/Logs/jarvis-login.log"
echo "  Remove: $0 --remove"
