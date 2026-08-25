"""PyInstaller entry point for the bundled bridge sidecar.

Runs the existing FastAPI bridge (runner/server.py) with uvicorn on the port the desktop window
loads. Kept tiny so the freeze is just "start the server we already have"; all logic stays in
runner/. Honors JARVIS_BRIDGE_PORT (default 8000) and serves the same /api/* the web UI calls.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# When frozen, the repo isn't importable by default — add it so `runner` resolves.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def main() -> None:
    import uvicorn

    from runner.server import app  # the FastAPI bridge (same object as `uvicorn runner.server:app`)

    port = int(os.environ.get("JARVIS_BRIDGE_PORT", "8000"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
