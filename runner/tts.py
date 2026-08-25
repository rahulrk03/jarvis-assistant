"""Neural TTS for the JARVIS voice — the bridge half of a real voice upgrade.

The browser's speechSynthesis (macOS "Daniel") is free but unmistakably robotic. This module
gives the web UI a `POST /api/tts` it can fetch audio from and play through the Web Audio
graph (real amplitude for the reactor, ambient ducking). Providers, picked by env:

  * ``elevenlabs`` — hosted, best quality. Needs ``ELEVENLABS_API_KEY``; voice id via
    ``JARVIS_TTS_VOICE`` (default: "Daniel", ElevenLabs' British narrator), model via
    ``JARVIS_TTS_MODEL`` (default eleven_turbo_v2_5 — the low-latency tier).
  * ``piper`` — local, free, offline. Needs the ``piper`` binary (``JARVIS_PIPER_BIN``)
    and a voice model path in ``JARVIS_PIPER_MODEL`` (e.g. en_GB-alan-medium.onnx).
  * ``JARVIS_TTS`` — ``auto`` (default: elevenlabs if keyed, else piper if configured,
    else disabled) | ``elevenlabs`` | ``piper`` | ``off``.

Unconfigured deployments stay exactly as before: config() reports disabled and the UI keeps
using Web Speech. Every failure path returns None so the UI can fall back mid-sentence.

Short phrases repeat constantly ("Working on it, sir.") — an in-memory LRU keyed on
(provider, voice, text) means each costs one synthesis per bridge lifetime.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

log = logging.getLogger("jarvis.bridge")

MAX_TEXT = 1200            # narration sentences are short; cap protects cost + latency
CACHE_MAX_ITEMS = 64
CACHE_MAX_BYTES = 12_000_000

# ElevenLabs premade "Daniel" — a deep British narrator, the closest stock match to JARVIS.
DEFAULT_ELEVEN_VOICE = "onwK4e9ZLuTAKqWW03F9"
DEFAULT_ELEVEN_MODEL = "eleven_turbo_v2_5"

_cache: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
_cache_bytes = 0
# synthesize() runs in asyncio.to_thread workers — the cache needs a lock, and the
# subprocess/model load needs a concurrency bound (each piper fork loads the whole voice).
_cache_lock = threading.Lock()
_synth_sem = threading.Semaphore(int(os.environ.get("JARVIS_TTS_CONCURRENCY", "2") or 2))


def provider() -> str | None:
    """The active provider name, or None when TTS is off/unconfigured."""
    mode = (os.environ.get("JARVIS_TTS") or "auto").strip().lower()
    if mode in ("off", "0", "false", "no"):
        return None
    has_eleven = bool(os.environ.get("ELEVENLABS_API_KEY"))
    has_piper = bool(os.environ.get("JARVIS_PIPER_MODEL")) and bool(
        shutil.which(os.environ.get("JARVIS_PIPER_BIN", "piper")))
    if mode == "elevenlabs":
        return "elevenlabs" if has_eleven else None
    if mode == "piper":
        return "piper" if has_piper else None
    # auto: best available
    if has_eleven:
        return "elevenlabs"
    if has_piper:
        return "piper"
    return None


def config() -> dict:
    """What the UI needs to decide its speech path. Never includes secrets."""
    p = provider()
    return {"enabled": p is not None, "provider": p}


def _cache_key(prov: str, voice: str, text: str) -> str:
    return hashlib.sha1(f"{prov}|{voice}|{text}".encode("utf-8")).hexdigest()


def _cache_get(key: str) -> tuple[bytes, str] | None:
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
        return hit


def _cache_put(key: str, audio: bytes, mime: str) -> None:
    global _cache_bytes
    if len(audio) > CACHE_MAX_BYTES:
        return
    with _cache_lock:
        prev = _cache.get(key)
        if prev is not None:
            _cache_bytes -= len(prev[0])  # overwrite must not double-count the bytes
        _cache[key] = (audio, mime)
        _cache.move_to_end(key)
        _cache_bytes += len(audio)
        while len(_cache) > CACHE_MAX_ITEMS or _cache_bytes > CACHE_MAX_BYTES:
            _, (old, _m) = _cache.popitem(last=False)
            _cache_bytes -= len(old)


def _synth_elevenlabs(text: str) -> tuple[bytes, str] | None:
    import httpx
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    voice = os.environ.get("JARVIS_TTS_VOICE") or DEFAULT_ELEVEN_VOICE
    model = os.environ.get("JARVIS_TTS_MODEL") or DEFAULT_ELEVEN_MODEL
    try:
        r = httpx.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
            headers={"xi-api-key": key, "accept": "audio/mpeg"},
            json={"text": text, "model_id": model,
                  "voice_settings": {"stability": 0.5, "similarity_boost": 0.75}},
            timeout=20,
        )
        if r.status_code != 200:
            log.warning("elevenlabs tts %s: %s", r.status_code, r.text[:200])
            return None
        return r.content, "audio/mpeg"
    except Exception as exc:  # noqa: BLE001 — network failure → UI falls back to Web Speech
        log.warning("elevenlabs tts failed: %s", exc)
        return None


def _synth_piper(text: str) -> tuple[bytes, str] | None:
    model = os.environ.get("JARVIS_PIPER_MODEL", "")
    binary = os.environ.get("JARVIS_PIPER_BIN", "piper")
    if not model:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-tts-") as d:
            out = Path(d) / "out.wav"
            r = subprocess.run(
                [binary, "--model", model, "--output_file", str(out)],
                input=text, capture_output=True, text=True, timeout=30,
            )
            if r.returncode != 0 or not out.exists():
                log.warning("piper tts failed (%s): %s", r.returncode, (r.stderr or "")[:200])
                return None
            return out.read_bytes(), "audio/wav"
    except Exception as exc:  # noqa: BLE001
        log.warning("piper tts failed: %s", exc)
        return None


_SYNTH = {"elevenlabs": _synth_elevenlabs, "piper": _synth_piper}


def synthesize(text: str) -> tuple[bytes, str] | None:
    """Text → (audio bytes, mime), or None when disabled / failed (the UI then falls back).
    Long inputs are truncated at MAX_TEXT — narration feeds sentences, never essays."""
    prov = provider()
    text = (text or "").strip()[:MAX_TEXT]
    if not prov or not text:
        return None
    # The cache key's voice component must belong to the ACTIVE provider — keying piper
    # audio under the ElevenLabs voice id served stale audio across a piper model switch.
    voice = (os.environ.get("JARVIS_TTS_VOICE") or DEFAULT_ELEVEN_VOICE) \
        if prov == "elevenlabs" else os.environ.get("JARVIS_PIPER_MODEL", "")
    key = _cache_key(prov, voice, text)
    hit = _cache_get(key)
    if hit is not None:
        return hit
    with _synth_sem:  # bound concurrent model loads — a burst must not fork N pipers
        hit = _cache_get(key)  # a peer may have synthesized it while we waited
        if hit is not None:
            return hit
        result = _SYNTH[prov](text)
    if result is not None:
        _cache_put(key, *result)
    return result
