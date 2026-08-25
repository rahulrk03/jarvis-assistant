"""Local desktop notifications — how Jarvis reaches you when the window is closed.

macOS only (osascript); silently a no-op elsewhere or when JARVIS_NOTIFY=off. Clicking a
notification can't deep-link from bare osascript, so the body tells the operator where to
look ("open Jarvis for the full brief") and the desktop app's jarvis://brief link does the
rest. Never raises — a failed notification must not affect the run that triggered it.
"""
from __future__ import annotations

import logging
import os
import platform
import subprocess

log = logging.getLogger("jarvis.bridge")

TIMEOUT = 5


def enabled() -> bool:
    if os.environ.get("JARVIS_NOTIFY", "on").strip().lower() in ("0", "off", "false", "no"):
        return False
    return platform.system() == "Darwin"


def _osascript(script: str) -> bool:
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=TIMEOUT)
        return r.returncode == 0
    except Exception:  # noqa: BLE001 — missing binary/timeout
        return False


def notification_script(title: str, body: str, *, sound: str = "Glass") -> str:
    """The AppleScript for a banner. Quotes are stripped from inputs rather than escaped —
    notification text doesn't need them and it keeps the script un-injectable."""
    clean = lambda s: (s or "").replace('"', "'").replace("\\", "")[:240]  # noqa: E731
    return (f'display notification "{clean(body)}" with title "Jarvis" '
            f'subtitle "{clean(title)}" sound name "{sound}"')


def send(title: str, body: str) -> bool:
    """Fire a desktop banner. Returns whether it was actually shown."""
    if not enabled():
        return False
    ok = _osascript(notification_script(title, body))
    if not ok:
        log.debug("notification failed: %s", title)
    return ok


def speak(text: str) -> bool:
    """Optional spoken line via `say` (used for the morning report when the operator opted in
    with JARVIS_NOTIFY_SPEAK=on). Off by default — banners are the polite channel."""
    opted_in = os.environ.get("JARVIS_NOTIFY_SPEAK", "off").lower() in ("1", "on", "true", "yes")
    if not enabled() or not opted_in:
        return False
    try:
        r = subprocess.run(["say", (text or "")[:300]], capture_output=True, timeout=30)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False
