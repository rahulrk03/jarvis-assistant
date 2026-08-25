"""Shared one-shot LLM transport — the single place that knows how to make a small model call
with whatever auth the runtime is using.

Two consumers: the skill router (`llm_router`, classify a task → skill) and the self-improvement
reflector (`self_improve`, read the architecture → suggestions). Both want the same thing: send a
system + user prompt, get text back, and degrade gracefully if the model is unavailable.

Dual path, picked by auth:
  * ``ANTHROPIC_API_KEY`` set → a direct Messages-API call over httpx (~1-2s, no subprocess).
  * otherwise (subscription OAuth token) → a one-shot SDK ``query`` (works with any runtime auth,
    at the cost of a CLI cold-start).

Every failure — no auth, transport error, timeout, empty reply — returns ``None`` so callers fall
back to their non-LLM behaviour. This module never raises.
"""
from __future__ import annotations

import asyncio
import logging
import os

log = logging.getLogger("jarvis.bridge")

DEFAULT_MODEL = os.environ.get("JARVIS_LLM_HELPER_MODEL", "claude-haiku-4-5")
DEFAULT_TIMEOUT = float(os.environ.get("JARVIS_LLM_HELPER_TIMEOUT", "30"))
_API_URL = "https://api.anthropic.com/v1/messages"


def available() -> bool:
    """True when some usable auth is configured (so a call has a chance of succeeding)."""
    from .auth import resolve_auth
    try:
        return resolve_auth(require=False) is not None
    except Exception:  # noqa: BLE001
        return False


async def _complete_api(system: str, user: str, model: str, max_tokens: int,
                        timeout: float = 20.0) -> str | None:
    import httpx

    headers = {"x-api-key": os.environ["ANTHROPIC_API_KEY"],
               "anthropic-version": "2023-06-01", "content-type": "application/json"}
    payload = {"model": model, "max_tokens": max_tokens, "system": system,
               "messages": [{"role": "user", "content": user}]}
    # The client timeout must track the caller's — a hardcoded 20s silently capped any
    # longer timeout passed to complete() (e.g. the reflector's 90s).
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(_API_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


async def _complete_sdk(system: str, user: str, model: str) -> str | None:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, TextBlock, query

    opts = ClaudeAgentOptions(
        system_prompt=system,
        allowed_tools=[],          # pure text generation — no tools, ends in one turn
        model=model,
        effort="low",
        setting_sources=[],        # hermetic: ignore local .claude settings
    )
    chunks: list[str] = []
    async for msg in query(prompt=user, options=opts):
        if isinstance(msg, AssistantMessage):
            chunks.extend(b.text for b in msg.content if isinstance(b, TextBlock))
    return "".join(chunks)


async def complete(system: str, user: str, *, model: str | None = None, max_tokens: int = 400,
                   timeout: float | None = None) -> str | None:
    """Run one system+user completion and return the assistant text, or ``None`` on any problem
    (no auth, transport/timeout error, empty reply). Prefers the fast API path when a key is set."""
    if not (user or "").strip() or not available():
        return None
    mdl = model or DEFAULT_MODEL
    tmo = timeout if timeout is not None else DEFAULT_TIMEOUT
    try:
        if os.environ.get("ANTHROPIC_API_KEY"):
            text = await asyncio.wait_for(_complete_api(system, user, mdl, max_tokens, tmo), tmo)
        else:
            text = await asyncio.wait_for(_complete_sdk(system, user, mdl), tmo)
    except Exception as exc:  # noqa: BLE001 - any SDK/transport/timeout error → caller falls back
        log.info("llm.complete failed, falling back (%s)", exc)
        return None
    return text or None
