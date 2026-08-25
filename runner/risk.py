"""Calibrated pushback — JARVIS voices concern *before* executing something risky.

This is advisory, not a block: the permission gate still enforces the hard limits. ``assess()``
pattern-matches the prompt against the active skill's blast radius and the operator's unlock state,
and returns a short spoken-style warning when the combination warrants a second thought (a
destructive-looking request, or writes unlocked against a production target). Pure + unit-testable.
"""
from __future__ import annotations

import re

# Phrasings that read as destructive enough to pause on.
_DESTRUCTIVE = re.compile(
    r"\b(drop\s+(table|database|schema)|truncate|delete\s+from|rm\s+-rf|wipe|destroy|"
    r"force[\s-]?push|reset\s+--hard)\b",
    re.IGNORECASE,
)


def assess(prompt: str, blast: dict | None, unlock: bool) -> str | None:
    """Return a brief warning to voice before running, or None if nothing stands out.
    ``blast`` is the skill's blast-radius summary (see ``profiles.blast_radius``)."""
    blast = blast or {}
    parts: list[str] = []

    if _DESTRUCTIVE.search(prompt or ""):
        parts.append("that phrasing looks destructive")

    if unlock and blast.get("db") == "prod-replica":
        parts.append("writes are unlocked and this skill is pointed at the production replica")
    elif unlock and blast.get("db_writes") == "gated-apply" and blast.get("db") not in (None, "none", "demo"):
        parts.append("writes are unlocked against a non-demo database")

    if not parts:
        return None
    return ("Sir, " + " and ".join(parts)
            + ". The gate still protects you, but I'd recommend confirming before proceeding.")
