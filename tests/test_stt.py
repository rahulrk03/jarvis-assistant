"""Local STT provider gating and transcription — hermetic (whisper-cli faked)."""
import pytest

from runner import stt


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for var in ("JARVIS_STT", "JARVIS_WHISPER_BIN", "JARVIS_WHISPER_MODEL"):
        monkeypatch.delenv(var, raising=False)
    model = tmp_path / "ggml-base.en.bin"
    model.write_bytes(b"fake model")
    return model


def test_disabled_without_model():
    assert stt.provider() is None
    assert stt.config() == {"enabled": False, "provider": None}
    assert stt.transcribe(b"RIFFxxxx") is None


def test_enabled_with_model_and_binary(clean_env, monkeypatch):
    monkeypatch.setenv("JARVIS_WHISPER_MODEL", str(clean_env))
    monkeypatch.setattr(stt.shutil, "which", lambda _b: "/opt/homebrew/bin/whisper-cli")
    assert stt.config() == {"enabled": True, "provider": "whisper"}
    monkeypatch.setenv("JARVIS_STT", "off")
    assert stt.provider() is None                     # off beats configured


def test_transcribe_strips_noise_annotations(clean_env, monkeypatch):
    monkeypatch.setenv("JARVIS_WHISPER_MODEL", str(clean_env))
    monkeypatch.setattr(stt.shutil, "which", lambda _b: "/bin/whisper-cli")

    class R:
        returncode = 0
        stdout = " [BLANK_AUDIO]  Run the estate sweep.  (typing sounds) \n"
        stderr = ""

    monkeypatch.setattr(stt.subprocess, "run", lambda *a, **k: R())
    assert stt.transcribe(b"RIFFxxxx") == "Run the estate sweep."


def test_silence_and_failure_return_none(clean_env, monkeypatch):
    monkeypatch.setenv("JARVIS_WHISPER_MODEL", str(clean_env))
    monkeypatch.setattr(stt.shutil, "which", lambda _b: "/bin/whisper-cli")

    class Silent:
        returncode = 0
        stdout = "[BLANK_AUDIO]"
        stderr = ""

    monkeypatch.setattr(stt.subprocess, "run", lambda *a, **k: Silent())
    assert stt.transcribe(b"RIFF") is None

    class Broken:
        returncode = 1
        stdout = ""
        stderr = "boom"

    monkeypatch.setattr(stt.subprocess, "run", lambda *a, **k: Broken())
    assert stt.transcribe(b"RIFF") is None
    assert stt.transcribe(b"x" * (stt.MAX_AUDIO_BYTES + 1)) is None  # oversize rejected


def test_hints_bias_the_command(clean_env, monkeypatch):
    monkeypatch.setenv("JARVIS_WHISPER_MODEL", str(clean_env))
    monkeypatch.setenv("JARVIS_STT_HINTS", "acmeco, kubernetes, matview")
    monkeypatch.setattr(stt.shutil, "which", lambda _b: "/bin/whisper-cli")
    captured = {}

    class R:
        returncode = 0
        stdout = "ok"
        stderr = ""

    monkeypatch.setattr(stt.subprocess, "run",
                        lambda argv, **k: captured.update(argv=argv) or R())
    stt.transcribe(b"RIFF")
    assert "--prompt" in captured["argv"]
    assert captured["argv"][captured["argv"].index("--prompt") + 1] == "acmeco, kubernetes, matview"
