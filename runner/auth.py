"""Credential resolution — pick the auth method for the Claude Agent SDK.

The SDK drives the Claude Code CLI under the hood, which accepts either of two
credentials via the environment:

  * ``CLAUDE_CODE_OAUTH_TOKEN`` — a long-lived token from ``claude setup-token``
    that bills against your Claude Pro/Max **subscription**. Great for local dev
    (step 1/2); it's a personal credential, so not ideal for the always-on
    Fargate service.
  * ``ANTHROPIC_API_KEY`` — a pay-per-token API key. The intended path for the
    deployed service, pulled from Secrets Manager by the dispatcher.

We don't hand the credential to the SDK explicitly — the CLI reads it from the
environment. Our job is just to (a) load ``.env`` for local runs, (b) decide
which method is in play, and (c) make the choice *unambiguous* by removing the
other variable from the environment, so the CLI can't silently pick the one you
didn't mean. If neither is set we fail early with an actionable message instead
of letting the SDK die deep in a subprocess.

Selection:
  * ``JARVIS_AUTH=subscription|api`` forces a method (errors if its var is unset).
  * Otherwise auto-detect: whichever single var is present wins. If *both* are
    present we default to the API key (production-safe) and note the override.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

API_KEY_ENV = "ANTHROPIC_API_KEY"
OAUTH_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
SELECT_ENV = "JARVIS_AUTH"  # optional override: "subscription" | "api"


@dataclass(frozen=True)
class AuthInfo:
    method: str          # "subscription" | "api"
    env_var: str         # the variable the SDK/CLI will read


def _load_dotenv() -> None:
    """Load a local .env if python-dotenv is installed; a no-op in containers."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv()


def resolve_auth(*, require: bool = True) -> AuthInfo | None:
    """Decide the auth method, normalize the environment, and return what we chose.

    Mutates ``os.environ`` so exactly one of the two credentials remains set,
    which is what the Claude Code CLI expects. Raises ``RuntimeError`` when
    ``require`` is True and no usable credential is available.
    """
    _load_dotenv()

    api_key = os.environ.get(API_KEY_ENV)
    oauth = os.environ.get(OAUTH_TOKEN_ENV)
    forced = (os.environ.get(SELECT_ENV) or "").strip().lower()

    if forced == "subscription":
        if not oauth:
            raise RuntimeError(
                f"{SELECT_ENV}=subscription but {OAUTH_TOKEN_ENV} is not set. "
                f"Run `claude setup-token` (needs Claude Pro/Max) and export it."
            )
        chosen = "subscription"
    elif forced == "api":
        if not api_key:
            raise RuntimeError(f"{SELECT_ENV}=api but {API_KEY_ENV} is not set.")
        chosen = "api"
    elif forced:
        raise RuntimeError(
            f"{SELECT_ENV}={forced!r} is invalid; use 'subscription' or 'api'."
        )
    elif api_key and oauth:
        # Ambiguous — prefer the API key (production default).
        chosen = "api"
    elif api_key:
        chosen = "api"
    elif oauth:
        chosen = "subscription"
    else:
        if not require:
            return None
        raise RuntimeError(
            "No Claude credentials found. Set one of:\n"
            f"  {OAUTH_TOKEN_ENV}  (subscription; `claude setup-token`, needs Pro/Max)\n"
            f"  {API_KEY_ENV}       (pay-per-token API key)\n"
            f"Force a choice with {SELECT_ENV}=subscription|api."
        )

    # Make the choice unambiguous for the CLI: drop the credential we're not using.
    if chosen == "subscription":
        os.environ.pop(API_KEY_ENV, None)
        return AuthInfo("subscription", OAUTH_TOKEN_ENV)
    os.environ.pop(OAUTH_TOKEN_ENV, None)
    return AuthInfo("api", API_KEY_ENV)
