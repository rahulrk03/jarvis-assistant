"""Predictive intelligence over the audit log — the flywheel's analysis layer.

Pure functions over the audit entries (``audit.tail``): per-skill cost/turn baselines, anomaly
detection relative to that baseline, recurring (skill, weekday) operational rhythms, and per-skill
health (error rate). All deterministic and unit-testable — they take an optional ``entries`` list so
tests don't depend on a real log, and weekday is computed in UTC so it isn't timezone-flaky.
"""
from __future__ import annotations

import re
import time
from collections import Counter

from .audit import tail

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAY = 86400.0


def _turn_rows(entries: list[dict] | None) -> list[dict]:
    rows = entries if entries is not None else tail(1000)
    return [e for e in rows if e.get("type") in (None, "turn") and e.get("skill")]


def _weekday(ts: float) -> int:
    """UTC weekday (Monday=0) — deterministic for tests, good enough for rhythm grouping."""
    return time.gmtime(ts).tm_wday


def _mean_sd(xs: list[float]) -> tuple[float, float]:
    n = len(xs)
    m = sum(xs) / n
    sd = (sum((x - m) ** 2 for x in xs) / n) ** 0.5
    return m, sd


def skill_baseline(skill: str, entries: list[dict] | None = None) -> dict:
    """Cost/turn baseline (mean ± sd) over a skill's *successful* runs, or ``{n}`` if too few."""
    rows = [e for e in _turn_rows(entries)
            if e.get("skill") == skill and not e.get("is_error")
            and isinstance(e.get("cost"), (int, float))]
    if len(rows) < 3:
        return {"n": len(rows)}
    cm, csd = _mean_sd([float(e["cost"]) for e in rows])
    tm, tsd = _mean_sd([float(e.get("turns") or 0) for e in rows])
    return {"n": len(rows), "cost_mean": round(cm, 4), "cost_sd": round(csd, 4),
            "turns_mean": round(tm, 2), "turns_sd": round(tsd, 2)}


def is_anomalous(skill: str, *, cost: float | None = None, turns: float | None = None,
                 k: float = 2.0, entries: list[dict] | None = None) -> dict:
    """Flag a run that deviates > k·sd from the skill baseline. Returns
    ``{anomalous: bool, reasons: [...]}`` (empty/false when there's no baseline yet)."""
    base = skill_baseline(skill, entries)
    reasons: list[str] = []
    if base.get("n", 0) >= 3:
        if cost is not None and base["cost_sd"] > 0 and cost > base["cost_mean"] + k * base["cost_sd"]:
            reasons.append(f"cost ${cost:.2f} vs baseline ${base['cost_mean']:.2f}")
        if turns is not None and base["turns_sd"] > 0 and turns > base["turns_mean"] + k * base["turns_sd"]:
            reasons.append(f"{int(turns)} turns vs baseline {base['turns_mean']:.0f}")
    return {"anomalous": bool(reasons), "reasons": reasons}


def recurring_patterns(min_count: int = 3, entries: list[dict] | None = None) -> list[dict]:
    """(skill, weekday) clusters that have occurred ≥ ``min_count`` times — JARVIS's read on your
    operational rhythm ("deploy debugging tends to happen on Mondays")."""
    c: Counter = Counter()
    for e in _turn_rows(entries):
        ts = e.get("ts")
        if isinstance(ts, (int, float)):
            c[(e["skill"], _weekday(ts))] += 1
    out = [{"skill": s, "weekday": wd, "weekday_name": WEEKDAYS[wd], "count": n}
           for (s, wd), n in c.items() if n >= min_count]
    out.sort(key=lambda d: d["count"], reverse=True)
    return out


def skill_health(skill: str, entries: list[dict] | None = None) -> dict:
    """Per-skill run count + error rate — for skill-health monitoring ("this skill has struggled")."""
    rows = [e for e in _turn_rows(entries) if e.get("skill") == skill]
    if not rows:
        return {"runs": 0, "error_rate": 0.0}
    errors = sum(1 for e in rows if e.get("is_error"))
    return {"runs": len(rows), "error_rate": round(errors / len(rows), 3)}


def _normalize_prompt(prompt: str) -> str:
    """Collapse a prompt to its parameterisable shape — the things that usually vary between
    repeated manual tasks (proper nouns like a client name, dates, numbers) become placeholders, so
    "reset cache for AcmeCo on 2026-06-01" and "reset cache for Globex on 2026-06-08" share a shape."""
    s = re.sub(r"\b[A-Z][A-Za-z]{2,}\b", "<name>", prompt or "")  # proper nouns / client codes
    s = s.lower()
    s = re.sub(r"\d{4}-\d{2}-\d{2}", "<date>", s)
    s = re.sub(r"\b\d[\d,.]*\b", "<n>", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:80]


def skill_candidates(min_count: int = 3, entries: list[dict] | None = None) -> list[dict]:
    """Proactive skill synthesis — clusters of prompts that recur in the same shape on the same
    skill (differing only by date/number) are candidates to capture as a parameterised skill.
    Returns ``[{skill, pattern, count, example}]`` for clusters seen ≥ ``min_count`` times."""
    # Machine-generated prompts (continuation markers, approval follow-throughs, system task
    # mandates) recur by construction — offering to "capture them as a skill" is nonsense.
    machine = ("[", "APPROVED FOLLOW-THROUGH", "PRE-FLIGHT", "NIGHT-SHIFT", "TICKET DRAFT",
               "Repo: ")
    groups: dict[tuple[str, str], list[str]] = {}
    for e in _turn_rows(entries):
        prompt = e.get("prompt")
        if not prompt or prompt.strip().startswith(machine):
            continue
        key = (e["skill"], _normalize_prompt(prompt))
        if key[1]:
            groups.setdefault(key, []).append(prompt)
    out = [{"skill": s, "pattern": pat, "count": len(examples), "example": examples[0]}
           for (s, pat), examples in groups.items() if len(examples) >= min_count]
    out.sort(key=lambda d: d["count"], reverse=True)
    return out


def approach_history(skill: str, prompt: str, entries: list[dict] | None = None,
                     min_count: int = 2) -> dict | None:
    """Outcome tracking per *problem type*: how this exact kind of task (same skill + normalized
    prompt shape) has gone historically. Returns ``{skill, shape, total, resolved, rate, verdict}``
    where verdict is ``reliable`` (≥80%), ``mixed`` (≥40%), or ``struggling`` — or None when there
    aren't ≥ ``min_count`` prior runs of this shape. Powers pre-run "this usually works / has been
    flaky" intelligence and the A/B approach nudge."""
    shape = _normalize_prompt(prompt)
    if not shape:
        return None
    rows = [e for e in _turn_rows(entries)
            if e.get("skill") == skill and e.get("prompt")
            and _normalize_prompt(e["prompt"]) == shape]
    total = len(rows)
    if total < min_count:
        return None
    resolved = sum(1 for e in rows if not e.get("is_error"))
    rate = resolved / total
    verdict = "reliable" if rate >= 0.8 else "mixed" if rate >= 0.4 else "struggling"
    return {"skill": skill, "shape": shape, "total": total, "resolved": resolved,
            "rate": round(rate, 3), "verdict": verdict}


def weekly_review(now: float, window_days: float = 7.0, entries: list[dict] | None = None) -> list[dict]:
    """JARVIS's honest self-evaluation over the recent run log — where it struggled. Flags skills
    with a high error rate and individual expensive-but-failed runs. Returns a list of
    ``{kind, skill, text}`` findings (empty when nothing stands out)."""
    cutoff = now - window_days * DAY
    rows = [e for e in _turn_rows(entries)
            if isinstance(e.get("ts"), (int, float)) and e["ts"] >= cutoff]
    findings: list[dict] = []
    by_skill: dict[str, list[dict]] = {}
    for e in rows:
        by_skill.setdefault(e["skill"], []).append(e)
    for skill, es in by_skill.items():
        errs = sum(1 for e in es if e.get("is_error"))
        if len(es) >= 3 and errs / len(es) >= 0.4:
            findings.append({"kind": "struggling", "skill": skill,
                             "text": f"{skill} failed {errs}/{len(es)} runs this week — its SKILL.md may be stale."})
    for e in rows:
        cost = e.get("cost")
        if e.get("is_error") and isinstance(cost, (int, float)) and cost >= 1.0:
            findings.append({"kind": "expensive_failure", "skill": e["skill"],
                             "text": f"A {e['skill']} run cost ${cost:.2f} and still errored — worth a different approach."})
    return findings


# ---------------------------------------------------------------------------
# Cross-project morning brief — per-domain activity summary
# ---------------------------------------------------------------------------

# Maps skill names to their project domain. Skills NOT listed here (assistant, skill-builder,
# mac-control …) are personal tools and are intentionally excluded from the cross-project brief.
# Extend this when you add skills for your own projects — e.g. {"my-service-debug": "my-service"}.
SKILL_DOMAINS: dict[str, str] = {
    "repo-assistant": "repos",
    "repo-engineer":  "repos",
    "jira-triage":    "jira",
}

_DOMAIN_LABELS = {"repos": "Project repos", "jira": "Jira"}
_DOMAIN_ORDER  = ("repos", "jira")


def cross_domain_summary(
    now: float,
    staleness_days: float = 5.0,
    entries: list[dict] | None = None,
) -> list[dict]:
    """Per-domain activity items for the cross-project morning brief.

    Scans the audit log for project skills (repos / jira) and emits one brief item
    per domain where something stands out:
      * last run errored                    → priority 2 "worth retrying?"
      * no activity for > ``staleness_days``  → priority 3 "no activity in N days"

    Domains with recent clean runs are silent (no noise for what's working).
    Domains that have NEVER been used are also silent — don't spam the brief with
    "Jira never used" on a fresh install.
    """
    rows = _turn_rows(entries)
    # Find the latest audit entry per domain.
    latest: dict[str, dict] = {}
    for row in rows:
        skill = row.get("skill") or ""
        domain = SKILL_DOMAINS.get(skill)
        if not domain:
            continue
        ts = float(row.get("ts") or 0)
        prev_ts = float((latest.get(domain) or {}).get("ts") or 0)
        if ts > prev_ts:
            latest[domain] = row

    items: list[dict] = []
    for domain in _DOMAIN_ORDER:
        if domain not in latest:
            continue  # never used — stay silent
        row = latest[domain]
        ts = float(row.get("ts") or 0)
        age_days = (now - ts) / DAY if ts > 0 else 0.0
        skill = row.get("skill") or domain
        prompt_snip = (row.get("prompt") or "").strip()[:55]
        label = _DOMAIN_LABELS[domain]

        if row.get("is_error"):
            items.append({
                "priority": 2,
                "key": f"cross:{domain}:error",
                "text": (f"{label}: last {skill} run errored"
                         + (f' — "{prompt_snip}"' if prompt_snip else "")
                         + ". Worth retrying?"),
                "domain": domain,
                "skill": skill,
            })
        elif age_days > staleness_days:
            items.append({
                "priority": 3,
                "key": f"cross:{domain}:stale",
                "text": (f"{label}: no activity in {int(age_days)} days"
                         + (f' — last: "{prompt_snip}"' if prompt_snip else "") + "."),
                "domain": domain,
                "skill": skill,
            })
        # recent + clean → silent; no item emitted
    return items
