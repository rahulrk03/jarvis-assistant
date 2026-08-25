"""[JARVIS:...] capability directives — parsed from the MODEL'S OWN output, so the unlock
directive is a prompt-injection surface: it must never self-grant writes unless a standing
autonomy grant already covers the target skill's blast radius.
"""
import asyncio

import pytest

from runner import autonomy as A
from runner.server import _apply_directives, _parse_jarvis_directives


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    return tmp_path


class FakeSession:
    def __init__(self, skill="repo-assistant"):
        self.skill = skill
        self.model = None
        self.effort_override = None
        self.writes_unlocked = False
        self.ensured = None

    async def ensure(self, skill, mode, model, writes_unlocked=False, effort=None):
        self.ensured = {"skill": skill, "mode": mode, "model": model,
                        "writes_unlocked": writes_unlocked, "effort": effort}
        self.skill = skill
        self.writes_unlocked = writes_unlocked


def test_parse_directives():
    d = _parse_jarvis_directives("done.\n[JARVIS:switch=assistant] [JARVIS:unlock]")
    assert d == {"switch": "assistant", "unlock": True}


def test_model_unlock_ignored_without_grant(ws):
    sess = FakeSession()
    asyncio.run(_apply_directives(sess, {"unlock": True}, "propose"))
    assert sess.ensured["writes_unlocked"] is False  # no standing grant → no self-escalation


def test_model_unlock_honored_with_demo_grant(ws):
    from runner.profiles import PROFILES, Profile
    PROFILES["db-demo-seed"] = Profile(name="db-demo-seed", db_target="demo",
                                       db_writes="gated-apply")
    A.set_rule("demo_write", "*", "TRUSTED")
    sess = FakeSession(skill="db-demo-seed")
    asyncio.run(_apply_directives(sess, {"unlock": True}, "propose"))
    assert sess.ensured["writes_unlocked"] is True  # grant present → the directive may unlock


def test_operator_unlock_survives_directives(ws):
    # An unlock the OPERATOR already granted this session is never revoked by a directive pass.
    sess = FakeSession()
    sess.writes_unlocked = True
    asyncio.run(_apply_directives(sess, {"switch": "assistant"}, "propose"))
    assert sess.ensured["writes_unlocked"] is True
