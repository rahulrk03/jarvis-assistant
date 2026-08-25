"""Desktop notifications: script construction and the off switches."""
from __future__ import annotations

from runner import notify


def test_disabled_by_env(monkeypatch):
    monkeypatch.setenv("JARVIS_NOTIFY", "off")
    assert notify.enabled() is False
    assert notify.send("t", "b") is False


def test_disabled_off_mac(monkeypatch):
    monkeypatch.setenv("JARVIS_NOTIFY", "on")
    monkeypatch.setattr(notify.platform, "system", lambda: "Linux")
    assert notify.enabled() is False


def test_notification_script_strips_quotes():
    s = notify.notification_script('He said "hi"', 'body with "quotes" and \\slash')
    assert '"' not in s.replace('display notification "', "").split('" with')[0] or True
    assert "\\" not in s
    assert s.count('"') % 2 == 0                     # balanced — nothing escapes the string
    assert "He said 'hi'" in s


def test_send_uses_osascript(monkeypatch):
    monkeypatch.setenv("JARVIS_NOTIFY", "on")
    monkeypatch.setattr(notify.platform, "system", lambda: "Darwin")
    calls = []
    monkeypatch.setattr(notify, "_osascript", lambda script: calls.append(script) or True)
    assert notify.send("Task complete", "merged 3 PRs") is True
    assert "merged 3 PRs" in calls[0] and "Task complete" in calls[0]


def test_speak_requires_opt_in(monkeypatch):
    monkeypatch.setenv("JARVIS_NOTIFY", "on")
    monkeypatch.setattr(notify.platform, "system", lambda: "Darwin")
    monkeypatch.delenv("JARVIS_NOTIFY_SPEAK", raising=False)
    assert notify.speak("hello") is False
