"""Skill auto-router — score a free-text request against the skill catalog and pick the best.

Two layers, both cheap and deterministic (no LLM call, so instant and unit-testable):

  * ``route()``      — the original suggest-and-confirm scorer (keyword overlap). The UI uses it
                        to *propose* a skill; kept stable because ``/api/route`` + tests need it.
  * ``pick_skill()`` — the **autonomous** chooser. Jarvis owns the skill switcher: this returns a
                        decision the server acts on without asking, including a *confidence* signal
                        (a clear winner must beat the runner-up by a margin) so an ambiguous request
                        falls back to the generalist instead of guessing into a specialised skill.

``pick_skill`` is intentionally a single chokepoint: today it scores on keyword + graph signal, but
its return shape is the contract the server depends on, so a smarter (LLM-backed) picker can be
dropped in here later without touching the call sites.
"""
from __future__ import annotations

import re

# Common words that shouldn't drive routing.
_STOP = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you", "are", "can", "what",
    "how", "why", "when", "into", "out", "please", "could", "would", "should", "have", "has",
    "run", "check", "show", "get", "find", "look", "need", "want", "data", "issue", "help",
}

# A skill is "read-only" (safe to auto-suggest entering) when its description says so.
_READONLY = re.compile(r"read-only|investigat|inspect|diagnos|audit|validate", re.IGNORECASE)


# Overlap is scored on 5-char prefixes ("stems") rather than whole words, so morphological
# variants collide — investigate/investigation/investigating, map/mapping, seed/seeding,
# debug/debugging — which a whole-word match would miss. Cheap, no NLP dependency.
_STEM_LEN = 5

# Keywords listed in a skill's ``keywords`` list are domain-specific phrases the user is likely
# to type verbatim. They get a score multiplier vs a plain desc/name hit so a strong domain
# match always beats an accidental stem overlap in the description.
_KW_BOOST = 2


def _tokens(text: str) -> set[str]:
    """Content-word stems for overlap scoring: drop short/stop words, then truncate to a prefix
    so word variants match. Stopword filtering still runs on the full word."""
    return {w[:_STEM_LEN] for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(w) > 3 and w not in _STOP}


def _read_only(desc: str) -> bool:
    return bool(_READONLY.search(desc or ""))


def score_skills(prompt: str, skills: list[dict]) -> list[dict]:
    """Score every skill by keyword overlap with the prompt, best first. Each entry is
    ``{skill, name, desc, score, read_only}``. Skills that score 0 are dropped.

    Scoring is additive across three signal sources:

      1. ``id`` + ``name`` + ``desc``  — base stem overlap (weight 1 per token match)
      2. ``keywords`` list entries     — domain phrases the user would actually type;
                                         each matched token contributes ``_KW_BOOST`` (default 2×)
                                         so a domain-specific hit always outweighs a generic desc hit.

    Skills without a ``keywords`` key behave identically to the original scorer.
    """
    words = _tokens(prompt)
    if not words or not skills:
        return []
    scored: list[dict] = []
    for s in skills:
        # Base score: stem overlap against id + name + desc (weight 1).
        base_tokens = _tokens(f"{s.get('id', '')} {s.get('name', '')} {s.get('desc', '')}")
        base_score = len(words & base_tokens)

        # Keyword boost: each entry in the ``keywords`` list is tokenised independently;
        # matching tokens contribute _KW_BOOST each instead of 1.
        kw_score = 0
        for phrase in s.get("keywords") or []:
            kw_tokens = _tokens(phrase)
            kw_score += len(words & kw_tokens) * _KW_BOOST

        score = base_score + kw_score
        if score > 0:
            scored.append({"skill": s["id"], "name": s.get("name", s["id"]),
                           "desc": s.get("desc", ""), "score": score,
                           "read_only": _read_only(s.get("desc", ""))})
    scored.sort(key=lambda r: r["score"], reverse=True)
    return scored


def route(prompt: str, skills: list[dict]) -> dict | None:
    """Return ``{skill, name, score, read_only}`` for the best-matching skill, or None when nothing
    scores. ``skills`` are the dicts from the bridge's SKILLS list (id/name/desc/mode)."""
    scored = score_skills(prompt, skills)
    if not scored:
        return None
    best = scored[0]
    return {"skill": best["skill"], "name": best["name"], "score": best["score"],
            "read_only": best["read_only"]}


def pick_skill(prompt: str, skills: list[dict], *, current: str | None = None,
               default: str | None = None, graph_hint: dict | None = None,
               min_score: int = 2, margin: int = 1) -> dict:
    """Autonomously choose the skill for ``prompt`` — the decision Jarvis acts on without asking.

    Returns ``{skill, name, score, confidence, via, read_only, reason, switched}``:

      * ``skill``      — the id to run under (never None; falls back to ``current``/``default``/first).
      * ``confidence`` — ``"high"`` only when the choice is safe to auto-switch into: a graph hint,
                          or a keyword winner that clears ``min_score`` **and** beats the runner-up by
                          ``margin``. ``"low"`` means the request was ambiguous → stay put.
      * ``via``        — ``"graph"`` | ``"keyword"`` | ``"current"`` | ``"default"`` (how we decided).
      * ``switched``   — True when ``skill`` differs from ``current`` (the server emits an event).

    A low-confidence pick deliberately keeps the current skill (or the generalist default) rather
    than diving into a specialised, higher-blast-radius skill on a weak keyword brush.
    """
    fallback = current or default or (skills[0]["id"] if skills else None)
    by_id = {s["id"]: s for s in skills}

    def _decision(skill: str, *, score: int, confidence: str, via: str, reason: str) -> dict:
        cfg = by_id.get(skill, {})
        return {"skill": skill, "name": cfg.get("name", skill), "score": score,
                "confidence": confidence, "via": via,
                "read_only": _read_only(cfg.get("desc", "")), "reason": reason,
                "switched": bool(skill and skill != current)}

    # 1) A graph hint (a client's recent unresolved issue → its skill) is a strong, intentional
    #    signal — trust it outright.
    if graph_hint and graph_hint.get("skill") in by_id:
        return _decision(graph_hint["skill"], score=99, confidence="high", via="graph",
                         reason=graph_hint.get("text") or "matched a recent unresolved issue")

    # 2) Keyword scoring with a margin test, so only a *clear* winner auto-switches.
    scored = score_skills(prompt, skills)
    if scored:
        best = scored[0]
        runner_up = scored[1]["score"] if len(scored) > 1 else 0
        clear = best["score"] >= min_score and (best["score"] - runner_up) >= margin
        if clear:
            return _decision(best["skill"], score=best["score"], confidence="high", via="keyword",
                             reason=f"best keyword match ({best['score']} vs {runner_up})")
        # A weak/tied signal: surface the leaning but don't switch on it.
        if fallback:
            return _decision(fallback, score=best["score"], confidence="low",
                             via="current" if fallback == current else "default",
                             reason=f"ambiguous (top {best['skill']}={best['score']}, "
                                    f"runner-up {runner_up}) — staying on {fallback}")

    # 3) Nothing scored — keep the current skill or fall to the generalist default.
    return _decision(fallback, score=0, confidence="low",
                     via="current" if fallback == current else "default",
                     reason="no keyword signal — staying on the current/default skill")
