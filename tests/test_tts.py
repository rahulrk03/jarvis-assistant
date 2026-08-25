"""Neural TTS provider selection, caching, and graceful degradation — hermetic (no network,
no piper binary; providers are monkeypatched)."""
import pytest

from runner import tts


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("JARVIS_TTS", "ELEVENLABS_API_KEY", "JARVIS_TTS_VOICE",
                "JARVIS_PIPER_MODEL", "JARVIS_PIPER_BIN"):
        monkeypatch.delenv(var, raising=False)
    tts._cache.clear()
    tts._cache_bytes = 0


def test_disabled_without_config():
    assert tts.provider() is None
    assert tts.config() == {"enabled": False, "provider": None}
    assert tts.synthesize("hello") is None


def test_off_beats_configured_key(monkeypatch):
    monkeypatch.setenv("JARVIS_TTS", "off")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    assert tts.provider() is None


def test_auto_prefers_elevenlabs(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    assert tts.provider() == "elevenlabs"
    assert tts.config() == {"enabled": True, "provider": "elevenlabs"}


def test_piper_needs_model_and_binary(monkeypatch):
    monkeypatch.setenv("JARVIS_TTS", "piper")
    assert tts.provider() is None  # no model configured
    monkeypatch.setenv("JARVIS_PIPER_MODEL", "/models/en_GB-alan-medium.onnx")
    monkeypatch.setattr(tts.shutil, "which", lambda _b: None)
    assert tts.provider() is None  # binary missing
    monkeypatch.setattr(tts.shutil, "which", lambda _b: "/usr/local/bin/piper")
    assert tts.provider() == "piper"


def test_synthesize_caches_by_text(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    calls = []

    def fake(text):
        calls.append(text)
        return b"AUDIO:" + text.encode(), "audio/mpeg"

    monkeypatch.setitem(tts._SYNTH, "elevenlabs", fake)
    a1 = tts.synthesize("Working on it, sir.")
    a2 = tts.synthesize("Working on it, sir.")
    assert a1 == a2 == (b"AUDIO:Working on it, sir.", "audio/mpeg")
    assert calls == ["Working on it, sir."]  # second hit came from the cache


def test_synthesize_truncates_and_skips_empty(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    seen = {}
    monkeypatch.setitem(tts._SYNTH, "elevenlabs",
                        lambda t: seen.setdefault("len", len(t)) and (b"a", "audio/mpeg") or (b"a", "audio/mpeg"))
    assert tts.synthesize("   ") is None
    tts.synthesize("x" * 5000)
    assert seen["len"] == tts.MAX_TEXT


def test_provider_failure_is_not_cached(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    results = [None, (b"ok", "audio/mpeg")]
    monkeypatch.setitem(tts._SYNTH, "elevenlabs", lambda _t: results.pop(0))
    assert tts.synthesize("retry me") is None      # transient failure → None, nothing cached
    assert tts.synthesize("retry me") == (b"ok", "audio/mpeg")


def test_cache_evicts_oldest(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    monkeypatch.setattr(tts, "CACHE_MAX_ITEMS", 2)
    monkeypatch.setitem(tts._SYNTH, "elevenlabs", lambda t: (t.encode(), "audio/mpeg"))
    tts.synthesize("one")
    tts.synthesize("two")
    tts.synthesize("three")
    assert len(tts._cache) == 2
    calls = []
    monkeypatch.setitem(tts._SYNTH, "elevenlabs", lambda t: (calls.append(t), (b"z", "audio/mpeg"))[1])
    tts.synthesize("one")                          # evicted → re-synthesized
    assert calls == ["one"]


def test_piper_command_shape(monkeypatch):
    monkeypatch.setenv("JARVIS_TTS", "piper")
    monkeypatch.setenv("JARVIS_PIPER_MODEL", "/m/voice.onnx")
    monkeypatch.setattr(tts.shutil, "which", lambda _b: "/bin/piper")
    captured = {}

    def fake_run(argv, **kw):
        captured["argv"] = argv
        captured["input"] = kw.get("input")
        out = argv[argv.index("--output_file") + 1]
        from pathlib import Path
        Path(out).write_bytes(b"RIFFwav")

        class R:
            returncode = 0
            stderr = ""
        return R()

    monkeypatch.setattr(tts.subprocess, "run", fake_run)
    audio = tts.synthesize("Good evening, sir.")
    assert audio == (b"RIFFwav", "audio/wav")
    assert captured["argv"][0] == "piper" and "--model" in captured["argv"]
    assert captured["input"] == "Good evening, sir."
