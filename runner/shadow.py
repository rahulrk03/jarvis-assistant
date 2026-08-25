"""Judgment shadowing — trust as a measured, per-domain quantity (VISION Gap 4).

A twin earns autonomy by *predicting the operator's decisions and being right*. Whenever
something parks for his call (a task in the approval inbox), Jarvis first records its OWN
predicted verdict — privately, before he decides. His actual approve/deny scores it. Per-
domain agreement rates accumulate; at a sustained threshold the brief makes the offer in
his own terms: "I've predicted your call on repo-engineer approvals correctly 19 of 20
times — grant it and I'll stop asking." Disagreements pull the rate straight back down.

The prediction uses the small shared model with the task, the proposed action, the taste
profile, and the domain's own track record as context. Model unavailable → no prediction
recorded (never a guess that games the rate). State in ``workspace/shadow.json``.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from .fsio import atomic_write_text

log = logging.getLogger("jarvis.bridge")

STATE = "shadow.json"    # {predictions: {task_id: {...}}, tallies: {domain: {agree,total}}}
MAX_PREDICTIONS = 300
PROMOTE_MIN_TOTAL = 10
PROMOTE_THRESHOLD = 0.9

SYSTEM = (
    "You are JARVIS predicting your operator's decision on a parked action, BEFORE he "
    "makes it. Consider what the task is, what the proposed action would do, his taste "
    "profile, and your past agreement record in this domain. Reply with exactly one word: "
    "APPROVE or DENY — your honest prediction of HIS call, not your preference."
)


def _path(workspace: Path) -> Path:
    return workspace / STATE


def _load(workspace: Path) -> dict:
    try:
        data = json.loads(_path(workspace).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save(workspace: Path, state: dict) -> None:
    preds = state.get("predictions") or {}
    if len(preds) > MAX_PREDICTIONS:  # keep the newest; tallies already hold the history
        keep = sorted(preds.items(), key=lambda kv: kv[1].get("ts", 0))[-MAX_PREDICTIONS:]
        state["predictions"] = dict(keep)
    try:
        atomic_write_text(_path(workspace), json.dumps(state, indent=2))
    except Exception as exc:  # noqa: BLE001
        log.warning("shadow state write failed: %s", exc)


def domain_of(task: dict) -> str:
    return str(task.get("skill") or task.get("kind") or "task")


async def predict(workspace: Path, task: dict) -> str | None:
    """Record Jarvis's predicted verdict for a just-parked task. Returns the prediction
    ('approve'/'deny') or None when the model is unavailable (nothing recorded)."""
    from .llm import complete
    from .taste import load_profile

    domain = domain_of(task)
    tally = (_load(workspace).get("tallies") or {}).get(domain) or {"agree": 0, "total": 0}
    user = (
        f"Domain: {domain} (past agreement: {tally['agree']}/{tally['total']})\n"
        f"Task: {str(task.get('prompt') or '')[:600]}\n"
        f"Proposed action awaiting his call: {str(task.get('approval') or '')[:400]}\n"
        f"Taste profile:\n{load_profile()[:1200] or '(none yet)'}"
    )
    text = await complete(SYSTEM, user, max_tokens=5, timeout=20)
    verdict = None
    if text:
        w = text.strip().split()[0].upper() if text.strip() else ""
        verdict = {"APPROVE": "approve", "DENY": "deny"}.get(w)
    if verdict is None:
        return None
    state = _load(workspace)
    state.setdefault("predictions", {})[task["id"]] = {
        "domain": domain, "verdict": verdict, "ts": round(time.time(), 3)}
    _save(workspace, state)
    log.info("shadow: predicted %s for %s (%s)", verdict, task["id"], domain)
    return verdict


def score(workspace: Path, task_id: str, actual: str) -> dict | None:
    """The operator decided — score the stored prediction. Returns
    {domain, predicted, actual, agreed, rate, total} or None (no prediction on file)."""
    actual = "approve" if str(actual).lower().startswith("app") else "deny"
    state = _load(workspace)
    pred = (state.get("predictions") or {}).pop(task_id, None)
    if not pred:
        return None
    domain = pred["domain"]
    agreed = pred["verdict"] == actual
    tally = state.setdefault("tallies", {}).setdefault(domain, {"agree": 0, "total": 0})
    tally["total"] += 1
    tally["agree"] += 1 if agreed else 0
    _save(workspace, state)
    rate = tally["agree"] / tally["total"]
    log.info("shadow: %s on %s (%s) — agreement now %d/%d",
             "agreed" if agreed else "DISAGREED", task_id, domain,
             tally["agree"], tally["total"])
    return {"domain": domain, "predicted": pred["verdict"], "actual": actual,
            "agreed": agreed, "rate": round(rate, 3), "total": tally["total"]}


def rates(workspace: Path) -> dict:
    """Per-domain agreement: {domain: {agree, total, rate}} — the trust dial's data."""
    out = {}
    for domain, t in (_load(workspace).get("tallies") or {}).items():
        total = int(t.get("total") or 0)
        if total:
            out[domain] = {"agree": int(t.get("agree") or 0), "total": total,
                           "rate": round(int(t.get("agree") or 0) / total, 3)}
    return out


def promotion_offers(workspace: Path, *, min_total: int = PROMOTE_MIN_TOTAL,
                     threshold: float = PROMOTE_THRESHOLD) -> list[dict]:
    """Domains where measured agreement has earned the autonomy conversation — brief items
    with the evidence in the operator's own terms."""
    out = []
    for domain, r in rates(workspace).items():
        if r["total"] >= min_total and r["rate"] >= threshold:
            out.append({
                "priority": 2, "key": f"shadow:{domain}",
                "text": (f"Sir, I've predicted your call on {domain} approvals correctly "
                         f"{r['agree']} of {r['total']} times. Grant standing permission "
                         "and I'll stop asking — any miss and I go back to asking."),
                "promote": "open_pr" if "engineer" in domain else None,
            })
    return out
