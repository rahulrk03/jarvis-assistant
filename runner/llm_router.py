"""LLM-backed skill picker — the semantic upgrade to the keyword heuristic.

``router.pick_skill()`` is a fast, deterministic keyword/graph matcher: it nails clear requests
but deliberately punts on ambiguous ones (keeps the generalist rather than guess). This module
fills that gap — when the heuristic is uncertain, a small, fast model *reads the task* and chooses
the right skill from the catalog.

It is **strictly additive**: it uses the same auth/SDK as every other run, executes with no tools
and a one-turn budget, and on ANY problem — disabled, no auth, timeout, malformed output, an
unknown id, or a low-confidence answer — returns ``None`` so the caller falls back to the
heuristic. So enabling it can only *improve* routing on hard cases, never introduce a new failure
mode. The single chokepoint (``router.pick_skill``'s return shape) is preserved: ``llm_pick``
returns the same dict shape with ``via="llm"``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os

log = logging.getLogger("jarvis.bridge")

# A fast, cheap model is the right tool for a one-shot classification — override if desired.
ROUTER_MODEL = os.environ.get("JARVIS_ROUTER_MODEL", "claude-haiku-4-5")
# Generous enough for the SDK subprocess path (CLI cold-start); the API path returns in ~1-2s.
ROUTER_TIMEOUT = float(os.environ.get("JARVIS_ROUTER_TIMEOUT", "30"))


def enabled() -> bool:
    """The LLM picker runs unless explicitly disabled (``JARVIS_LLM_ROUTER=off``) and only when
    auth is actually configured — otherwise the call would just fail into the heuristic anyway."""
    if os.environ.get("JARVIS_LLM_ROUTER", "on").lower() in ("0", "off", "false", "no"):
        return False
    from .llm import available
    return available()


def _system_prompt(skills: list[dict]) -> str:
    catalog = "\n".join(f"- {s['id']}: {s.get('name', '')} — {s.get('desc', '')}" for s in skills)
    return (
        "You are the skill router for an autonomous engineering agent named Jarvis. Read the "
        "user's task and choose the SINGLE best skill to handle it from this catalog:\n"
        f"{catalog}\n\n"
        "Respond with ONLY a JSON object and nothing else:\n"
        '{"skill": "<exact id from the catalog, or none>", "confidence": "high|low", '
        '"reason": "<one short clause>"}\n'
        'Use "none" (or confidence "low") when the task is general conversation or does not '
        "clearly match a specialised skill — the generalist assistant will take it. Prefer the "
        "least-powerful skill that fits; never pick a write or database skill unless the task "
        "clearly requires changing code or data."
    )


def _extract_json(text: str) -> dict | None:
    """Pull the first balanced JSON object out of the model's reply. Robust to code fences and to
    trailing prose (the model sometimes appends clarifying questions after the JSON, or emits a
    second message containing braces) — a greedy regex would span those and fail, so we scan for
    the first ``{…}`` that actually parses as a dict."""
    s = text or ""
    start = s.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(s)):
            if s[i] == "{":
                depth += 1
            elif s[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(s[start:i + 1])
                    except Exception:  # noqa: BLE001 - not valid JSON; try the next opening brace
                        break
                    return obj if isinstance(obj, dict) else None
        start = s.find("{", start + 1)
    return None


async def _ask(prompt: str, skills: list[dict], model: str) -> dict | None:
    """One-shot classification via the shared LLM transport. Returns the parsed JSON object or
    None (no auth / transport error / empty / malformed)."""
    from .llm import complete
    text = await complete(_system_prompt(skills), prompt, model=model, max_tokens=200,
                          timeout=ROUTER_TIMEOUT)
    return _extract_json(text) if text else None


async def llm_pick(prompt: str, skills: list[dict], *, current: str | None = None,
                   default: str | None = None, model: str | None = None) -> dict | None:
    """Ask a fast model for the best skill. Returns a decision dict shaped like
    ``router.pick_skill`` (``via="llm"``) only on a **confident, valid** choice; otherwise ``None``
    so the caller keeps the heuristic result. Conservative by design: a low-confidence or "none"
    answer defers rather than switching (especially important before a write skill)."""
    if not (prompt or "").strip() or not skills or not enabled():
        return None
    by_id = {s["id"]: s for s in skills}
    try:
        obj = await asyncio.wait_for(_ask(prompt, skills, model or ROUTER_MODEL), ROUTER_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - any SDK/transport/timeout error → defer to heuristic
        log.info("llm_router: deferring to heuristic (%s)", exc)
        return None
    if not obj:
        return None
    skill = str(obj.get("skill") or "").strip()
    if skill in ("", "none") or skill not in by_id:
        return None
    if str(obj.get("confidence") or "").lower() != "high":
        return None  # only override the heuristic when the model is sure
    from .router import _read_only
    cfg = by_id[skill]
    return {"skill": skill, "name": cfg.get("name", skill), "score": 99, "confidence": "high",
            "via": "llm", "read_only": _read_only(cfg.get("desc", "")),
            "reason": str(obj.get("reason") or "model selected this skill for the task"),
            "switched": bool(skill != current)}
