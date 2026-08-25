#!/usr/bin/env bash
# Freeze the Python bridge (runner/server.py) into a single standalone binary, so a packaged .app
# can launch it without a system Python. The app runs it via JARVIS_BRIDGE_CMD (see desktop/README).
# This is the fiddly ~80% the backlog called out: shipping Python with the app.
#
# Usage:  ./desktop/scripts/build-bridge-sidecar.sh
# Re-run whenever the Python runner changes.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"          # repo root
OUT="$ROOT/desktop/src-tauri/binaries"
mkdir -p "$OUT"

echo "→ freezing jarvis-bridge"
cd "$ROOT"
# Prefer the project's uv-managed venv; fall back to system python3.
PY="${PYTHON:-.venv/bin/python}"; [ -x "$PY" ] || PY="python3"
uv pip install --quiet pyinstaller 2>/dev/null || "$PY" -m pip install --quiet pyinstaller
# Entry point: a tiny launcher that runs the bridge (uvicorn server:app). See bridge_entry.py.
#
# Hidden-import hardening — the static analyzer misses two things here:
#   • runner.server does many LAZY imports inside functions (`from .autonomy import …`,
#     `from .intel import …`, …) → collect every runner submodule so a route doesn't crash the
#     first time one fires in the frozen binary.
#   • uvicorn[standard] lazily loads its loop/http/ws backends (asyncio, httptools, websockets) →
#     --collect-all uvicorn pulls them in; anyio is starlette's async backend.
# --add-data bundles the local SKILL.md files INTO the binary (extracted to sys._MEIPASS/skills at
# runtime) so a frozen bridge can load skills even when the repo checkout isn't reachable — the
# fallback path in skills_loader._resolve_local_skills_dir(). With JARVIS_REPO_ROOT set (the desktop
# agent does), the live repo skills win; this is the safety net when it isn't.
"$PY" -m PyInstaller --onefile --name jarvis-bridge \
  --distpath "$OUT" --workpath "$ROOT/desktop/.build" --specpath "$ROOT/desktop/.build" \
  --collect-all claude_agent_sdk \
  --collect-submodules runner \
  --collect-all uvicorn \
  --collect-submodules anyio \
  --hidden-import fastapi \
  --add-data "$ROOT/skills:skills" \
  "$ROOT/desktop/scripts/bridge_entry.py"

echo "✓ wrote $OUT/jarvis-bridge"
echo "  point the app at it:  export JARVIS_BRIDGE_CMD='$OUT/jarvis-bridge'"
echo "  note: claude_agent_sdk shells out to the 'claude' CLI — ensure it's on PATH at runtime."
