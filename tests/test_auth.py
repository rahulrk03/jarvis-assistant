"""Unit tests for runner.auth.resolve_auth — pure logic, no SDK or network.

Every test uses the `clean_env` + `no_dotenv` fixtures so a real credential in a
developer's `.env` can never leak in and flip an assertion.
"""
from __future__ import annotations

import pytest

from runner.auth import API_KEY_ENV, OAUTH_TOKEN_ENV, SELECT_ENV, resolve_auth

pytestmark = pytest.mark.usefixtures("no_dotenv")


def test_api_key_only(clean_env):
    clean_env.setenv(API_KEY_ENV, "sk-test")
    info = resolve_auth()
    assert info.method == "api"
    assert info.env_var == API_KEY_ENV


def test_oauth_token_only(clean_env):
    clean_env.setenv(OAUTH_TOKEN_ENV, "oat-test")
    info = resolve_auth()
    assert info.method == "subscription"
    assert info.env_var == OAUTH_TOKEN_ENV


def test_both_set_api_wins_and_oauth_removed(clean_env):
    clean_env.setenv(API_KEY_ENV, "sk-test")
    clean_env.setenv(OAUTH_TOKEN_ENV, "oat-test")
    info = resolve_auth()
    assert info.method == "api"
    # the unused credential is stripped so the CLI can't pick the wrong one
    import os

    assert OAUTH_TOKEN_ENV not in os.environ
    assert os.environ[API_KEY_ENV] == "sk-test"


def test_force_subscription_with_both_set(clean_env):
    clean_env.setenv(API_KEY_ENV, "sk-test")
    clean_env.setenv(OAUTH_TOKEN_ENV, "oat-test")
    clean_env.setenv(SELECT_ENV, "subscription")
    info = resolve_auth()
    assert info.method == "subscription"
    import os

    assert API_KEY_ENV not in os.environ


def test_force_subscription_without_token_errors(clean_env):
    clean_env.setenv(API_KEY_ENV, "sk-test")
    clean_env.setenv(SELECT_ENV, "subscription")
    with pytest.raises(RuntimeError, match=OAUTH_TOKEN_ENV):
        resolve_auth()


def test_invalid_select_errors(clean_env):
    clean_env.setenv(API_KEY_ENV, "sk-test")
    clean_env.setenv(SELECT_ENV, "bogus")
    with pytest.raises(RuntimeError, match="invalid"):
        resolve_auth()


def test_no_credentials_errors(clean_env):
    with pytest.raises(RuntimeError, match="No Claude credentials"):
        resolve_auth()


def test_no_credentials_optional_returns_none(clean_env):
    assert resolve_auth(require=False) is None
