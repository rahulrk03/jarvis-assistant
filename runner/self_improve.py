"""Self-improvement reflector — Jarvis reads its own architecture and how it's being used, then
proposes concrete ways to serve the operator better, surfaced 'time to time' in the briefing.

Two layers, mirroring the rest of the runtime:

  * a **deterministic** layer (``self_model`` + ``heuristic_suggestions``) that always works
    offline and is unit-testable — it turns observable signals (per-skill error rates, knowledge
    gaps, recurring tasks, configuration posture, negative feedback, stale memory) into concrete
    improvement suggestions;
  * an optional **LLM** layer (``llm_suggestions``) that, given a compact digest of the
    architecture and usage, proposes deeper capability/architecture improvements. Strictly
    additive: it defers to the heuristics on disabled/no-auth/timeout/bad output.

A suggestion is ``{key, area, title, detail, priority, impact, effort, [skill, action]}``. ``key``
lets the briefing dedupe/suppress it via the existing recommendation-repetition policy, and
``action`` (+``skill``) makes it one-tap actionable like every other brief item.

The briefing path (``brief_items``) is heuristic-only and cadence-gated so session open stays fast
and the suggestions feel like occasional wisdom, not nagging; the dedicated endpoint can opt into
the deeper LLM reflection.
"""
from __future__ import annotations

import json
import logging
import os
from collections import Counter
from pathlib import Path

log = logging.getLogger("jarvis.bridge")

DAY = 86400.0
# JARVIS_REPO_ROOT lets the frozen desktop bridge point self-knowledge (ARCHITECTURE.md) at the
# real checkout; unset → the original __file__-relative path. See skills_loader for the rationale.
_REPO_ROOT = Path(os.environ.get("JARVIS_REPO_ROOT") or Path(__file__).resolve().parent.parent)
_STATE_FILE = "self_improve_last.json"


# --- Self-knowledge: Jarvis's model of its own architecture -----------------------------------

def runner_modules() -> list[str]:
    """The runtime's own Python modules — a coarse capability map of what Jarvis is made of."""
    here = Path(__file__).resolve().parent
    return sorted(p.stem for p in here.glob("*.py")
                  if not p.stem.startswith("_"))


def architecture_sections() -> list[str]:
    """Top-level section headings from ARCHITECTURE.md (best-effort) — how Jarvis is documented."""
    try:
        text = (_REPO_ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 - doc not present (e.g. packaged runtime) → no sections
        return []
    return [ln.lstrip("# ").strip() for ln in text.splitlines()
            if ln.startswith("## ") and ln.strip("# ").strip()]


def _default_skills() -> list[dict]:
    from .profiles import PROFILES
    return [{"id": k, "name": k, "desc": ""} for k in PROFILES]


def _config() -> dict:
    """The current operating posture — the levers Jarvis can reason about for self-improvement."""
    from .auth import resolve_auth
    from .autonomy import is_full_autonomy
    from .llm_router import enabled as router_enabled
    try:
        auth = resolve_auth(require=False)
        method = getattr(auth, "method", None) if auth else None
    except Exception:  # noqa: BLE001
        method = None
    return {
        "llm_router": router_enabled(),
        "auth": method,
        "has_api_key": bool(os.environ.get("ANTHROPIC_API_KEY")),
        "full_autonomy": is_full_autonomy(),
    }


def self_model(skills: list[dict] | None = None) -> dict:
    """A structured picture of Jarvis itself — skills (+ blast radius), runtime modules, documented
    architecture, and current config. This is the 'understands its own architecture' core; both the
    digest for the LLM and the heuristic suggestions are derived from it."""
    from .profiles import blast_radius
    skills = skills or _default_skills()
    return {
        "skills": [{"id": s["id"], "name": s.get("name", s["id"]),
                    "desc": s.get("desc", ""), "blast": blast_radius(s["id"])}
                   for s in skills],
        "modules": runner_modules(),
        "architecture": architecture_sections(),
        "config": _config(),
    }


def architecture_digest(model: dict) -> str:
    """A compact text rendering of the self-model for an LLM prompt."""
    cfg = model.get("config", {})
    skills = ", ".join(f"{s['id']}({s['blast'].get('db', 'none')})" for s in model.get("skills", []))
    return (
        "ARCHITECTURE\n"
        f"- skills: {skills}\n"
        f"- runtime modules: {', '.join(model.get('modules', []))}\n"
        f"- documented sections: {', '.join(model.get('architecture', [])) or 'n/a'}\n"
        f"- config: llm_router={cfg.get('llm_router')}, auth={cfg.get('auth')}, "
        f"api_key={cfg.get('has_api_key')}, full_autonomy={cfg.get('full_autonomy')}"
    )


# --- Heuristic suggestions (deterministic, offline, testable) ---------------------------------

def _sug(key, area, title, detail, *, priority=3, impact="medium", effort="medium",
         skill=None, action=None) -> dict:
    s = {"key": key, "area": area, "title": title, "detail": detail,
         "priority": priority, "impact": impact, "effort": effort, "via": "heuristic"}
    if skill:
        s["skill"] = skill
    if action:
        s["action"] = action
    return s


def behaviour_summary(entries: list[dict]) -> dict:
    """A structured read of *how this operator actually works* — the behavioural signal that
    grounds the suggestions: which skills they lean on, their weekly rhythms, the tasks they
    repeat, where they hit errors, and their feedback sentiment."""
    from .analytics import recurring_patterns, skill_candidates
    turns = [e for e in entries if e.get("type") in (None, "turn") and e.get("skill")]
    counts = Counter(e["skill"] for e in turns)
    top = []
    for skill, n in counts.most_common(5):
        errs = sum(1 for e in turns if e["skill"] == skill and e.get("is_error"))
        top.append({"skill": skill, "runs": n, "errors": errs})
    downs = sum(1 for e in entries if e.get("type") == "feedback" and e.get("signal") == "down")
    ups = sum(1 for e in entries if e.get("type") == "feedback" and e.get("signal") == "up")
    return {
        "total_runs": len(turns),
        "top_skills": top,
        "rhythms": recurring_patterns(entries=entries),          # (skill, weekday) habits
        "repeated_tasks": skill_candidates(entries=entries)[:3],  # same-shape repeats
        "feedback": {"up": ups, "down": downs},
    }


def _behaviour_digest(summary: dict) -> str:
    """Render the behaviour summary as compact text for the LLM reflector."""
    lines = ["BEHAVIOUR (how this operator actually works)",
             f"- total recent runs: {summary['total_runs']}"]
    if summary["top_skills"]:
        lines.append("- most-used skills: " + ", ".join(
            f"{t['skill']} ({t['runs']} runs, {t['errors']} err)" for t in summary["top_skills"]))
    for r in summary["rhythms"][:3]:
        lines.append(f"- rhythm: tends to run {r['skill']} on {r.get('weekday_name', '?')}s "
                     f"({r['count']}×)")
    for c in summary["repeated_tasks"]:
        lines.append(f"- repeats a {c['skill']} task {c['count']}× (e.g. “{(c.get('example') or '')[:50]}”)")
    fb = summary["feedback"]
    if fb["up"] or fb["down"]:
        lines.append(f"- feedback: {fb['up']} up / {fb['down']} down")
    return "\n".join(lines)


_WRITE_SKILLS = {"repo-engineer",
                 "save-social-recon-script"}


def heuristic_suggestions(*, now: float, skills: list[dict] | None = None,
                          entries: list[dict] | None = None, graph: dict | None = None,
                          repos: list[str] | None = None) -> list[dict]:
    """Concrete improvements derived purely from observable signals — always available, no model.
    ``entries`` defaults to the audit tail; ``graph``/``repos`` default to the live knowledge graph
    and the known repo set."""
    from .analytics import skill_candidates, skill_health
    from .skills_loader import memory_summary

    if entries is None:
        from .audit import tail
        entries = tail(200)
    model = self_model(skills)
    cfg = model["config"]
    out: list[dict] = []

    # 1) Reliability — a skill that errors often is the clearest "improve yourself" signal.
    for s in model["skills"]:
        h = skill_health(s["id"], entries)
        if h["runs"] >= 3 and h["error_rate"] >= 0.4:
            pct = round(h["error_rate"] * 100)
            out.append(_sug(
                f"reliability:{s['id']}", "reliability",
                f"Improve the {s['name']} skill — it fails {pct}% of the time",
                f"{s['id']} errored on {pct}% of its last {h['runs']} runs; its SKILL.md or scripts "
                "may be stale. Review the failing runs and tighten the skill.",
                priority=2, impact="high", effort="medium",
                skill="assistant",
                action=f"Review recent failed runs of {s['id']} and propose fixes to its SKILL.md/scripts."))

    # 2) New capability — a task shape that recurs is worth capturing as a reusable skill.
    for c in skill_candidates(entries=entries)[:1]:
        ex = (c.get("example") or "").strip()[:60]
        out.append(_sug(
            f"new-skill:{c['skill']}:{c.get('pattern', '')[:32]}", "new-capability",
            f"Turn a repeated {c['skill']} task into a reusable skill",
            f"You've run a similar task {c['count']}× (e.g. “{ex}”). Capturing it as a parameterised "
            "skill would let me do it in one step next time.",
            priority=2, impact="high", effort="medium",
            skill="skill-builder",
            action=f"Draft a reusable, parameterised skill for this repeated task: {c.get('example', '')}"))

    # 2b) Rhythm — a habit (same skill, same weekday) is a behaviour worth getting ahead of.
    from .analytics import recurring_patterns
    for r in recurring_patterns(entries=entries)[:1]:
        day = r.get("weekday_name", "that day")
        out.append(_sug(
            f"rhythm:{r['skill']}:{r.get('weekday', '')}", "automation",
            f"Automate your {day} {r['skill']} habit",
            f"You've run {r['skill']} on {day}s {r['count']}× — I could run it on a schedule and "
            "have the findings waiting for you instead of you kicking it off each time.",
            priority=2, impact="high", effort="low",
            skill="assistant",
            action=f"Set up a recurring {day} run of {r['skill']} and brief me on the results."))

    # 3) Knowledge — repos Jarvis barely knows limit how well it can help on them.
    if graph is None:
        from .knowledge_graph import load_graph
        graph = load_graph()
    if repos is None:
        repos = _known_repos()
    from .intel import knowledge_gaps
    for gap in knowledge_gaps(graph, repos)[:1]:
        out.append(_sug(
            f"knowledge:{gap['repo']}", "knowledge",
            f"Let me learn {gap['repo']} better",
            gap.get("text", f"I have thin knowledge of {gap['repo']}."),
            priority=3, impact="medium", effort="low",
            skill="assistant",
            action=f"Give me a short walkthrough of {gap['repo']} so I can help you better there."))

    # 4) Config posture — concrete levers that make Jarvis serve you better.
    if not cfg["llm_router"]:
        out.append(_sug(
            "config:llm-router", "routing",
            "Enable the LLM skill router for smarter autonomy",
            "The semantic skill router is off, so I fall back to keyword matching and may pick the "
            "wrong skill on jargon-free requests. Re-enable it (unset JARVIS_LLM_ROUTER) for better "
            "self-routing.",
            priority=4, impact="medium", effort="low"))
    if not cfg["has_api_key"] and cfg["auth"] == "subscription":
        out.append(_sug(
            "config:api-key", "latency",
            "Add an API key to cut my routing latency",
            "On subscription auth my routing/reflection calls spawn a CLI subprocess (~10s). An "
            "ANTHROPIC_API_KEY would route through the fast API path (~1-2s) and make me feel "
            "instant.",
            priority=4, impact="medium", effort="low"))
    if not cfg["full_autonomy"] and any(e.get("skill") in _WRITE_SKILLS for e in entries):
        out.append(_sug(
            "config:autonomy", "autonomy",
            "Grant standing autonomy so I stop asking before safe writes",
            "You run write skills but haven't granted standing autonomy, so I pause for approval "
            "each time. Granting 'all permissions' (PRs + demo writes; prod stays gated) lets me "
            "finish those tasks end-to-end.",
            priority=3, impact="medium", effort="low",
            action="Grant me standing autonomy for PRs and demo writes."))

    # 5) Memory freshness — I tailor better when your notes about you/projects are current.
    mem = memory_summary()
    if mem.get("updated_epoch") and now - mem["updated_epoch"] > 14 * DAY:
        out.append(_sug(
            "memory:stale", "personalization",
            "Refresh your project/about-you notes",
            "Your memory notes haven't changed in over two weeks. Refreshing them helps me tailor "
            "answers to what you're actually working on now.",
            priority=4, impact="medium", effort="low",
            skill="assistant",
            action="Help me refresh my about-you and project notes with what I'm working on now."))

    # 6) Quality — sustained negative feedback means my answers are missing the mark.
    downs = sum(1 for e in entries if e.get("type") == "feedback" and e.get("signal") == "down")
    ups = sum(1 for e in entries if e.get("type") == "feedback" and e.get("signal") == "up")
    if downs >= 3 and downs >= ups:
        out.append(_sug(
            "quality:feedback", "quality",
            "My recent answers haven't landed — let's recalibrate",
            f"You downvoted {downs} of the last {downs + ups} rated turns. Tell me what was missing "
            "and I'll adjust how I respond.",
            priority=2, impact="high", effort="low",
            skill="assistant",
            action="Let's review what my recent answers got wrong and how I should respond instead."))

    out.sort(key=lambda s: s["priority"])
    return out


def _known_repos() -> list[str]:
    from .profiles import PROFILES
    return sorted({(p.repo or "default") for p in PROFILES.values()})


# --- LLM reflection (optional, strictly additive) ---------------------------------------------

def _llm_enabled() -> bool:
    if os.environ.get("JARVIS_SELF_IMPROVE_LLM", "on").lower() in ("0", "off", "false", "no"):
        return False
    from .llm import available
    return available()


def _extract_json_array(text: str) -> list | None:
    """Pull the first balanced JSON array out of a model reply (tolerates fences/prose)."""
    s = text or ""
    start = s.find("[")
    while start != -1:
        depth = 0
        for i in range(start, len(s)):
            if s[i] == "[":
                depth += 1
            elif s[i] == "]":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(s[start:i + 1])
                    except Exception:  # noqa: BLE001
                        break
                    return obj if isinstance(obj, list) else None
        start = s.find("[", start + 1)
    return None


_LLM_SYSTEM = (
    "You are Jarvis reflecting on your OWN architecture and on how ONE specific operator actually "
    "works, to propose how you could serve THEM better. You are given a digest of your architecture "
    "and a BEHAVIOUR section describing their real usage — the skills they lean on, their weekly "
    "rhythms, the tasks they repeat, where they hit errors, and their feedback.\n"
    "Ground EVERY suggestion in that behaviour: tie each one to a specific pattern, rhythm, repeated "
    "task, or pain point you can see in their usage. Do NOT give generic best-practice advice that "
    "isn't justified by how this operator works. If the behaviour signal is thin, say so by "
    "returning fewer items rather than inventing generic ones. Prefer high-impact, low-effort ideas. "
    "Respond with ONLY a JSON array, no prose:\n"
    '[{"title": "...", "detail": "one or two sentences naming the behaviour it is based on", '
    '"area": "skills|routing|autonomy|memory|capability|reliability|automation", '
    '"impact": "high|medium|low", "effort": "high|medium|low"}]\n'
    "Return at most 4 items. Do not repeat ideas already obvious from the heuristics."
)


async def llm_suggestions(model: dict, entries: list[dict], *, limit: int = 4) -> list[dict]:
    """Ask the model to reflect on the architecture + usage and propose deeper improvements.
    Returns suggestion dicts (``via="llm"``) or ``[]`` on any failure (disabled, no auth, bad
    output) so the caller keeps the heuristic suggestions regardless."""
    if not _llm_enabled():
        return []
    from .llm import complete
    from .external_memory import cross_project_digest
    user = architecture_digest(model) + "\n\n" + _behaviour_digest(behaviour_summary(entries))
    # Ground deep reflection in the operator's WHOLE body of work, not just this runtime: a compact
    # map of the other projects' Claude memory on this machine (see external_memory.load_indexes).
    if xproj := cross_project_digest():
        user += "\n\n" + xproj
    # Deep reflection is an explicit, on-demand action and generates more tokens than the router,
    # so allow a longer ceiling for the slow SDK subprocess path (the API path is far faster).
    timeout = float(os.environ.get("JARVIS_SELF_IMPROVE_TIMEOUT", "90"))
    text = await complete(_LLM_SYSTEM, user, max_tokens=700, timeout=timeout)
    arr = _extract_json_array(text or "")
    if not arr:
        return []
    out: list[dict] = []
    for i, item in enumerate(arr[:limit]):
        if not isinstance(item, dict) or not item.get("title"):
            continue
        title = str(item["title"]).strip()
        out.append({
            "key": f"llm:{i}:{title[:40]}", "area": str(item.get("area") or "capability"),
            "title": title, "detail": str(item.get("detail") or "").strip(),
            "priority": 3, "impact": str(item.get("impact") or "medium"),
            "effort": str(item.get("effort") or "medium"), "via": "llm",
        })
    return out


# --- Composition + cadence-gated briefing surface ---------------------------------------------

async def suggestions(*, now: float, skills: list[dict] | None = None,
                      entries: list[dict] | None = None, deep: bool = False) -> dict:
    """The full report: the self-model plus heuristic (and, when ``deep``, LLM) suggestions,
    deduped and ordered. Shape: ``{model, suggestions}``."""
    if entries is None:
        from .audit import tail
        entries = tail(200)
    model = self_model(skills)
    sugs = heuristic_suggestions(now=now, skills=skills, entries=entries)
    if deep:
        for s in await llm_suggestions(model, entries):
            if not _similar_exists(s, sugs):
                sugs.append(s)
    sugs.sort(key=lambda s: s["priority"])
    return {"model": model, "behaviour": behaviour_summary(entries), "suggestions": sugs}


def _similar_exists(candidate: dict, existing: list[dict]) -> bool:
    """Cheap de-dup: drop an LLM idea whose area+title closely echoes a heuristic one."""
    ct = candidate["title"].lower()
    for s in existing:
        if s["area"] == candidate["area"] and (ct in s["title"].lower() or s["title"].lower() in ct):
            return True
    return False


def _state_path(workspace: Path) -> Path:
    return workspace / _STATE_FILE


def due(workspace: Path, now: float, every_days: float = 3.0) -> bool:
    """True when enough time has passed since self-improvement suggestions were last surfaced in
    the briefing — the 'time to time' cadence so it's occasional, not every session."""
    try:
        last = json.loads(_state_path(workspace).read_text(encoding="utf-8")).get("ts")
    except Exception:  # noqa: BLE001 - never shown yet / unreadable → due
        return True
    return not isinstance(last, (int, float)) or (now - last) >= every_days * DAY


def mark_shown(workspace: Path, now: float) -> None:
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        _state_path(workspace).write_text(json.dumps({"ts": round(now, 3)}), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning("self_improve state write failed: %s", exc)


def brief_items(*, now: float, workspace: Path, skills: list[dict] | None = None,
                entries: list[dict] | None = None, suppress=None, limit: int = 2,
                every_days: float = 3.0) -> list[dict]:
    """Cadence-gated, heuristic-only self-improvement items for the morning briefing. Returns []
    until the cadence is due; otherwise the top suggestions as brief items and stamps the cadence.
    LLM reflection is intentionally NOT run here — the briefing must stay fast."""
    if not due(workspace, now, every_days):
        return []
    sugs = heuristic_suggestions(now=now, skills=skills, entries=entries)
    items: list[dict] = []
    for s in sugs:
        key = f"self:{s['key']}"
        if suppress and suppress(key):
            continue
        item = {"priority": s["priority"], "key": key,
                "text": f"Self-improvement: {s['title']}. {s['detail']}"}
        if s.get("skill"):
            item["skill"] = s["skill"]
        if s.get("action"):
            item["action"] = s["action"]
        items.append(item)
        if len(items) >= limit:
            break
    if items:
        mark_shown(workspace, now)
    return items
