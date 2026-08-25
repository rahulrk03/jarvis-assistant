"""Shared pytest fixtures.

Keeps the unit suite hermetic: no real `.env`, no real credentials, and all durable state
redirected to a session temp dir so tests can never pollute the real stores.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# HERMETIC STATE — set BEFORE any `runner` import (conftest loads first), because
# skills_loader binds MEMORY_DIR at import time. Without this, any test that reaches a
# server/scheduler path writes fixture runs into the REAL stores: memory/run_log.md,
# ~/jarvis-workspace/audit.jsonl, and hundreds of junk session transcripts — which the
# anomaly scan then reports as "repeating assistant skill errors". Forced (not setdefault):
# a developer shell exporting JARVIS_WORKSPACE must not re-open the leak.
_TEST_STATE = Path(tempfile.mkdtemp(prefix="jarvis-test-state-"))
os.environ["JARVIS_WORKSPACE"] = str(_TEST_STATE / "workspace")
os.environ["JARVIS_MEMORY_DIR"] = str(_TEST_STATE / "memory")
os.environ.pop("JARVIS_AUDIT_PATH", None)  # default = <workspace>/audit.jsonl → redirected too

_CRED_VARS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "JARVIS_AUTH")


@pytest.fixture
def clean_env(monkeypatch):
    """Remove any real credentials from the environment for the duration of a test.

    Auth resolution reads process env (and, in real runs, `.env`). Tests that
    exercise it must start from a known-empty slate so a developer's real token
    in `.env` can't change the outcome.
    """
    for var in _CRED_VARS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


@pytest.fixture
def no_dotenv(monkeypatch):
    """Stop auth.resolve_auth() from loading the developer's local `.env`."""
    monkeypatch.setattr("runner.auth._load_dotenv", lambda: None)


@pytest.fixture(autouse=True)
def _hermetic_twin_env(monkeypatch):
    """Autouse hermeticity for the twin layer.

    The developer's login environment can carry real Atlassian creds (which would seed
    the ticket watcher inside unrelated seed tests) and real Claude auth (which lets
    shadow.predict make an actual, slow model call from any test that parks a task).
    Neutralize both by default; tests that want them set their own env / setattr —
    a test-body monkeypatch overrides this fixture's.
    """
    for var in ("ATLASSIAN_URL", "ATLASSIAN_USERNAME", "ATLASSIAN_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    async def _no_model(system, user, **kw):  # noqa: ANN001
        return None

    monkeypatch.setattr("runner.llm.complete", _no_model)
