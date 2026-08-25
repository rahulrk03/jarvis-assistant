"""The model tier router — right skill, right BRAIN, per task.

The skill autorouter picks the worker; this picks the brain. Three tiers, env-overridable:

  * ``light``    — claude-haiku-4-5: lookups, small edits, quick questions.
  * ``standard`` — the bridge default (Sonnet 5): normal engineering work.
  * ``deep``     — claude-opus-5: architecture, cross-cutting refactors, root-cause hunts,
                   and any prompt-shape that HISTORY shows only resolves on more brain.

Same two-tier design the skill router proved: a free deterministic heuristic first
(verbs, length, blast radius, and an audit-history overlay), then one cheap Haiku
classification only when the heuristic isn't confident. The operator's explicit pick
always pins (the "Auto" entry in the model menu is what enables routing); the
``[JARVIS:model=…]`` directive still self-escalates mid-run on top of this.

The escalation ladder lives in the scheduler: a failed standard-tier background run
retries ONCE on deep, and the outcome lands in the A/B arm ledger — so shapes that only
resolve on Opus get routed there upfront next time (via the history overlay).

Knobs: ``JARVIS_MODEL_ROUTER`` (on/off) · ``JARVIS_MODEL_ROUTER_LLM`` (off = heuristic
only) · ``JARVIS_MODEL_LIGHT`` / ``_STANDARD`` / ``_DEEP`` · ``JARVIS_ESCALATE`` (on/off).
"""
from __future__ import annotations

import logging
import os
import re

log = logging.getLogger("jarvis.bridge")

AUTO_ID = "auto"


def enabled() -> bool:
    return os.environ.get("JARVIS_MODEL_ROUTER", "on").strip().lower() \
        not in ("0", "off", "false", "no")


def light_model() -> str:
    return os.environ.get("JARVIS_MODEL_LIGHT", "claude-haiku-4-5")


def standard_model() -> str:
    from .agent_runner import _model
    return os.environ.get("JARVIS_MODEL_STANDARD") or _model()


def deep_model() -> str:
    return os.environ.get("JARVIS_MODEL_DEEP", "claude-opus-5")


def model_for(tier: str) -> str:
    return {"light": light_model(), "deep": deep_model()}.get(tier) or standard_model()


# Deep work announces itself in the verbs: designing, migrating, root-causing, auditing
# across things. Light work is short and mechanical.
DEEP_RE = re.compile(
    r"\b(architect|architecture|re-?design|redesign|refactor|migrat\w+|root.?cause|"
    r"investigate|deep.?dive|audit|security review|design (a|the|an)\b|"
    r"across (all|the|every)|end.to.end|think (hard|carefully|deeply)|comprehensive|"
    r"thorough(ly)?|strategy|trade.?offs?)\b", re.I)
LIGHT_RE = re.compile(
    r"^(what|what's|whats|who|when|where|which|show|list|status|hi|hello|hey|thanks?|"
    r"open|read|cat|print)\b|\b(typo|rename|one.?liner|quick(ly)? check)\b", re.I)
DEEP_LEN = 700       # a long, structured brief is rarely a light task
LIGHT_MAX_LEN = 90   # light heuristics only apply to short prompts


def heuristic_tier(prompt: str, *, blast: dict | None = None,
                   entries: list[dict] | None = None) -> dict:
    """Free tier decision: {tier, confidence, reason}. The history overlay wins outright:
    a prompt-shape that previously errored/exhausted on the standard tier gets deep."""
    text = (prompt or "").strip()
    # History overlay — the audit log knows which shapes need more brain.
    if entries:
        from .analytics import _normalize_prompt
        shape = _normalize_prompt(text)
        if shape:
            same = [e for e in entries
                    if e.get("type") in (None, "turn") and e.get("prompt")
                    and _normalize_prompt(e["prompt"]) == shape]
            hard = [e for e in same if e.get("is_error")
                    and e.get("subtype") != "error_empty_response"]
            if len(hard) >= 2:
                return {"tier": "deep", "confidence": "high",
                        "reason": f"this task shape failed {len(hard)}× before — more brain upfront"}
    if DEEP_RE.search(text) or len(text) >= DEEP_LEN:
        return {"tier": "deep", "confidence": "high",
                "reason": "deep-work verbs / a long structured brief"}
    if len(text) <= LIGHT_MAX_LEN and LIGHT_RE.search(text):
        # REAL writes (repo/PR/DB) deserve at least standard even when the ask is terse —
        # but the sandboxed workspace (the assistant's own scratch space) doesn't count,
        # or every quick question would be floored to standard.
        writes = bool(blast and not blast.get("workspace_only")
                      and (blast.get("repo_write") or blast.get("gh_pr")
                           or blast.get("db_writes") not in (None, "deny")))
        if not writes:
            return {"tier": "light", "confidence": "high", "reason": "short lookup/chat"}
    mid = len(text) > 25  # a real sentence but no strong signal either way
    return {"tier": "standard", "confidence": "medium" if mid else "high",
            "reason": "no strong depth signal"}


async def llm_tier(prompt: str) -> str | None:
    """One cheap classification for the unconfident middle. None on any failure."""
    if os.environ.get("JARVIS_MODEL_ROUTER_LLM", "on").strip().lower() \
            in ("0", "off", "false", "no"):
        return None
    from .llm import complete
    text = await complete(
        "Classify how much model capability this task needs. LIGHT = trivial lookup/small "
        "edit/chat. DEEP = architecture, multi-system reasoning, root-cause investigation, "
        "high-stakes review. STANDARD = everything else (most engineering work). Reply "
        "with exactly one word: LIGHT, STANDARD, or DEEP.",
        (prompt or "")[:800], max_tokens=4, timeout=12)
    if not text:
        return None
    word = text.strip().split()[0].upper() if text.strip() else ""
    return {"LIGHT": "light", "STANDARD": "standard", "DEEP": "deep"}.get(word)


async def pick_model(prompt: str, *, skill: str | None = None,
                     entries: list[dict] | None = None) -> dict:
    """The routed model for an 'auto' turn: {model, tier, via, reason}. Callers only
    invoke this when the operator did NOT pin a model."""
    blast = None
    if skill:
        try:
            from .profiles import blast_radius
            blast = blast_radius(skill)
        except Exception:  # noqa: BLE001
            blast = None
    pick = heuristic_tier(prompt, blast=blast, entries=entries)
    via = "heuristic"
    if pick["confidence"] != "high":
        if tier := await llm_tier(prompt):
            pick = {"tier": tier, "confidence": "high", "reason": "model-read classification"}
            via = "llm"
    return {"model": model_for(pick["tier"]), "tier": pick["tier"],
            "via": via, "reason": pick["reason"]}
