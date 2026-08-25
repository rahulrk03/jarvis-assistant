"""Local speech-to-text — the last non-local piece of the voice loop, made local.

Browser SpeechRecognition streams the operator's microphone to Google and only works in
Chrome with a network. This module runs whisper.cpp instead (``whisper-cli``, Homebrew;
Metal-accelerated on Apple Silicon): the UI records an utterance as 16kHz WAV and POSTs
it to ``/api/stt`` — audio never leaves the machine, your domain words (set JARVIS_STT_HINTS)
transcribe far better than Google's recognizer, and it works in any browser.

Config mirrors tts.py: ``JARVIS_STT`` (auto|whisper|off — auto enables when the binary
and model are present), ``JARVIS_WHISPER_BIN`` (default ``whisper-cli``),
``JARVIS_WHISPER_MODEL`` (a ggml *.bin path). Unconfigured → disabled, and the UI keeps
using Web Speech. Every failure returns None so the UI can fall back per-utterance.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

log = logging.getLogger("jarvis.bridge")

MAX_AUDIO_BYTES = 8_000_000   # ~4 minutes of 16kHz mono 16-bit — far beyond any utterance
TIMEOUT_SECS = 60
# Each whisper-cli fork loads the full ggml model — bound concurrency so a burst of
# utterances can't stack N multi-hundred-MB processes.
_sem = threading.Semaphore(int(os.environ.get("JARVIS_STT_CONCURRENCY", "2") or 2))
# whisper emits bracketed non-speech annotations ("[BLANK_AUDIO]", "(wind blowing)") — strip.
_NOISE = re.compile(r"[\[(][^\])]{0,40}[\])]")


def _binary() -> str:
    return os.environ.get("JARVIS_WHISPER_BIN", "whisper-cli")


def _model() -> str:
    return os.environ.get("JARVIS_WHISPER_MODEL", "")


def provider() -> str | None:
    mode = (os.environ.get("JARVIS_STT") or "auto").strip().lower()
    if mode in ("off", "0", "false", "no"):
        return None
    ready = bool(_model()) and Path(_model()).expanduser().is_file() and bool(shutil.which(_binary()))
    return "whisper" if ready else None


def config() -> dict:
    p = provider()
    return {"enabled": p is not None, "provider": p}


def transcribe(wav_bytes: bytes) -> str | None:
    """16kHz mono WAV bytes → transcript text, or None (disabled / failed / silence).
    The UI treats None as "fall back to Web Speech for this utterance"."""
    if provider() is None or not wav_bytes or len(wav_bytes) > MAX_AUDIO_BYTES:
        return None
    try:
        with _sem, tempfile.TemporaryDirectory(prefix="jarvis-stt-") as d:
            wav = Path(d) / "in.wav"
            wav.write_bytes(wav_bytes)
            args = [_binary(), "-m", str(Path(_model()).expanduser()), "-f", str(wav),
                    "-nt", "-np", "--language", "en"]
            # Vocabulary bias: your domain words (JARVIS_STT_HINTS) transcribe far
            # better when whisper is primed with them. Comma/space-separated env text.
            hints = os.environ.get("JARVIS_STT_HINTS", "").strip()
            if hints:
                args += ["--prompt", hints[:400]]
            r = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT_SECS)
            if r.returncode != 0:
                log.warning("whisper failed (%s): %s", r.returncode, (r.stderr or "")[:200])
                return None
            text = _NOISE.sub(" ", r.stdout or "")
            text = re.sub(r"\s+", " ", text).strip()
            return text or None
    except Exception as exc:  # noqa: BLE001 — STT must never break the request path
        log.warning("whisper transcribe failed: %s", exc)
        return None
