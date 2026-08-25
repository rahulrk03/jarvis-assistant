"""Graduated autonomy ladder — per-action-class autonomy, bounded by blast radius.

Film-JARVIS "just do it" without unconditional autonomy on prod. Autonomy is granted per
action-class (read-only / open-PR / demo-write / prod-write / file-write-outside-workspace), not
all-or-nothing. Standing, scoped rules (set once) replace the one-shot per-session `/unlock`.

This module is the **policy data + decision layer** — it decides allow / ask / deny for an
(action_class, target). It deliberately does NOT modify the live permission gate (`permissions.py`,
the single safety chokepoint); wiring `evaluate()` to consult `decide()` is a separate, security-
sensitive step. The one invariant enforced here in code: **prod DB writes are ALWAYS gated** — no
policy rule can lift that ceiling.

State: ``<workspace>/autonomy_policy.json`` — a list of rules ``{action_class, target, level}``.
Levels: SUPERVISED < ASSISTED < TRUSTED < AUTONOMOUS.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from .fsio import atomic_write_text
from .skills_loader import workspace_dir

log = logging.getLogger("jarvis.bridge")

LEVELS = ("SUPERVISED", "ASSISTED", "TRUSTED", "AUTONOMOUS")

# Action classes and their *default* outcome before any standing rule is applied.
ACTION_CLASSES = {
    "read_only": "allow",        # cannot change anything → autonomous already
    "open_pr": "ask",            # the PR review is the human gate; can be promoted to allow
    "demo_write": "ask",         # throwaway data; can be promoted to allow
    "prod_replica": "allow",     # engine rejects writes regardless → reads are fine
    "prod_write": "ask",         # ALWAYS gated — non-overridable (enforced below)
    "file_outside_workspace": "deny",  # path confinement stays
}

# Action classes whose gating can never be lifted by a standing rule.
NON_OVERRIDABLE = {"prod_write", "file_outside_workspace"}


def _path() -> Path:
    return workspace_dir() / "autonomy_policy.json"


def load_policy() -> list[dict]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 - missing/corrupt → no standing rules
        return []


def set_rule(action_class: str, target: str, level: str, now: float | None = None) -> bool:
    """Add/replace a standing rule. Returns False (and stores nothing) for an unknown action class,
    an invalid level, or an attempt to grant autonomy on a non-overridable class. Never raises."""
    if action_class not in ACTION_CLASSES or level not in LEVELS:
        return False
    if action_class in NON_OVERRIDABLE and level == "AUTONOMOUS":
        return False  # the hard ceiling: prod writes / path-escape can't be made autonomous
    rules = [r for r in load_policy() if not (r.get("action_class") == action_class and r.get("target") == target)]
    rules.append({"action_class": action_class, "target": target, "level": level,
                  "at": round(time.time() if now is None else now, 3)})
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps(rules))
    except Exception as exc:  # noqa: BLE001
        log.warning("autonomy_policy write failed: %s", exc)
    return True


def decide(action_class: str, target: str = "", policy: list[dict] | None = None) -> str:
    """Decide ``"allow"`` / ``"ask"`` / ``"deny"`` for an action. Prod writes and writes outside the
    workspace are always at most ``"ask"``/``"deny"`` regardless of any standing rule."""
    base = ACTION_CLASSES.get(action_class, "ask")
    if action_class in NON_OVERRIDABLE:
        return base  # hard ceiling — ignore standing rules entirely
    rules = load_policy() if policy is None else policy
    match = next((r for r in rules
                  if r.get("action_class") == action_class
                  and r.get("target") in (target, "*", "", None)), None)
    if match and match.get("level") in ("TRUSTED", "AUTONOMOUS"):
        return "allow"
    if match and match.get("level") == "ASSISTED":
        return "ask"
    return base


# --- "All permissions given" — the standing grant Jarvis runs autonomously under ---------------
#
# The overridable write classes a blanket grant can promote to autonomous. ``prod_write`` and
# ``file_outside_workspace`` are deliberately absent — they're the hard ceiling and stay gated
# even under "grant all", so an autonomous run can never silently commit to a prod DB or escape
# the workspace.
GRANTABLE = ("open_pr", "demo_write")


def grant_all(target: str = "*", now: float | None = None) -> list[str]:
    """The "I trust Jarvis — all permissions given" switch: promote every *grantable* write class
    to AUTONOMOUS for ``target`` (default all). Returns the classes actually granted. The hard
    ceiling (prod writes, path-escape) is untouched by design."""
    granted = [ac for ac in GRANTABLE if set_rule(ac, target, "AUTONOMOUS", now=now)]
    return granted


def revoke_all(target: str = "*") -> int:
    """Drop the standing grant rules for ``target`` (back to ask-each-time). Returns the count
    removed. With no target, clears every standing rule."""
    rules = load_policy()
    keep = [r for r in rules
            if not (r.get("action_class") in GRANTABLE
                    and (target == "*" or r.get("target") == target))]
    removed = len(rules) - len(keep)
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps(keep))
    except Exception as exc:  # noqa: BLE001
        log.warning("autonomy_policy write failed: %s", exc)
    return removed


def is_full_autonomy(target: str = "*", policy: list[dict] | None = None) -> bool:
    """True when every grantable write class is currently ``allow`` for ``target`` — i.e. the
    operator has handed Jarvis blanket write authority (PRs + demo writes)."""
    return all(decide(ac, target, policy) == "allow" for ac in GRANTABLE)


# Map a skill's blast-radius shape (from ``profiles.blast_radius``) to the action class whose
# autonomy policy governs whether Jarvis may write under it autonomously.
def action_class_for(blast: dict) -> str:
    """The single action class that gates *this skill's* writes. Read-only skills → ``read_only``;
    PR/codegen skills → ``open_pr``; demo-DB writers → ``demo_write``; prod-replica reads →
    ``prod_replica``. Workspace-only (local) skills write inside the sandbox and need no grant."""
    if blast.get("workspace_only"):
        return "read_only"            # confined to the workspace; the path gate is the guard
    if blast.get("db") == "demo" and blast.get("db_writes") == "gated-apply":
        return "demo_write"
    if blast.get("db") == "prod-replica":
        return "prod_replica"         # engine rejects writes; reads are fine
    if blast.get("repo_write") or blast.get("gh_pr"):
        return "open_pr"
    return "read_only"


def writes_allowed_for(blast: dict, target: str = "*", policy: list[dict] | None = None) -> dict:
    """Should Jarvis run a skill — and unlock its writes — autonomously? Returns
    ``{action_class, decision, needs_unlock}`` where decision is ``allow`` / ``ask`` / ``deny``.

    The decision is driven by what *kind* of write the skill performs:

      * read-only / prod-replica / workspace-only → ``allow``, no unlock. Either it can't change
        anything, or it writes inside the sandbox where the path gate is the guard.
      * ``open_pr`` (codegen→PR skills like add-data-source) → ``allow``, no unlock. These write to
        an *isolated clone* and open a pull request by default — the **PR review is the human gate**
        (ARCHITECTURE §3), so running one autonomously has the same blast radius as selecting it.
      * ``demo_write`` (mutates the demo DB) → governed by the standing autonomy policy: ``allow``
        (grant present → unlock + run in apply) or ``ask`` (no grant → run read-only, prompt first).
      * ``prod_write`` → always ``ask`` (the non-overridable hard ceiling).
    """
    ac = action_class_for(blast)
    if ac in ("read_only", "prod_replica", "open_pr"):
        return {"action_class": ac, "decision": "allow", "needs_unlock": False}
    return {"action_class": ac, "decision": decide(ac, target, policy), "needs_unlock": True}


# --- "Earning" autonomy: propose promotion on a clean track record, demote on an incident --------

def _skill_action_class(skill: str) -> str:
    """The action class a skill's writes fall under (via its blast radius)."""
    from .profiles import blast_radius
    return action_class_for(blast_radius(skill))


def track_record(action_class: str, entries: list[dict]) -> dict:
    """Clean-vs-incident tally over audit turns for the skills whose writes fall under
    ``action_class``. Returns ``{runs, clean, incidents}``."""
    rows = [e for e in entries
            if e.get("type") in (None, "turn") and e.get("skill")
            and _skill_action_class(e["skill"]) == action_class]
    incidents = sum(1 for e in rows if e.get("is_error"))
    return {"runs": len(rows), "clean": len(rows) - incidents, "incidents": incidents}


def promotion_candidates(entries: list[dict], *, min_clean: int = 10,
                         policy: list[dict] | None = None) -> list[dict]:
    """Action classes Jarvis has *earned* the right to do autonomously: a grantable class that
    isn't granted yet but has ≥ ``min_clean`` runs with **zero** incidents. Returns proposals
    ``{action_class, runs, clean, incidents, text}`` for the briefing to offer one-tap."""
    pol = load_policy() if policy is None else policy
    out: list[dict] = []
    for ac in GRANTABLE:
        if decide(ac, "*", pol) == "allow":
            continue  # already autonomous — nothing to propose
        tr = track_record(ac, entries)
        if tr["runs"] >= min_clean and tr["incidents"] == 0:
            label = ac.replace("_", " ")
            out.append({"action_class": ac, **tr,
                        "text": f"I've handled {label} cleanly {tr['clean']}/{tr['runs']} times with "
                                f"no incidents — shall I do it autonomously from now on?"})
    return out


def demote_on_incident(action_class: str, target: str = "*") -> bool:
    """Revoke a standing grant for ``action_class`` after something went wrong, so Jarvis goes back
    to asking. Returns True if a rule was actually removed. The auto-demotion half of earning."""
    if action_class not in GRANTABLE:
        return False
    rules = load_policy()
    keep = [r for r in rules
            if not (r.get("action_class") == action_class
                    and (target == "*" or r.get("target") in (target, "*")))]
    if len(keep) == len(rules):
        return False
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps(keep))
    except Exception as exc:  # noqa: BLE001
        log.warning("autonomy demote write failed: %s", exc)
    return True
