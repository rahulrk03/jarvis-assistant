"""The morning briefing — what JARVIS volunteers on session open.

`build_brief()` assembles a time- and absence-aware greeting plus up to five prioritized items
from data already on disk: the audit log (last run, cost), memory freshness, the last in-flight
task, and (optionally, best-effort) open PRs. No networking happens here — the endpoint passes any
`gh pr list` results in, so this stays pure and unit-testable.

The greeting gets warmer the longer you've been away (the "long time no see" ladder); `last_seen`
is read for the diff and then rewritten to `now` so the next open measures from this visit.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from .skills_loader import MEMORY_DIR, memory_summary, workspace_dir

log = logging.getLogger("jarvis.bridge")

MAX_ITEMS = 5
DAY = 86400.0
LAST_TASK_TTL = DAY  # "continue last session" is a same-day offer, not a standing banner
AMBIENT_AFTER = 4 * 3600.0  # absence (s) after which JARVIS frames findings as "I've been thinking…"

# Human-readable tier label per numeric priority — so the briefing can group under headings
# ("Critical / Needs you / Intelligence / FYI") instead of an unlabelled sorted list.
TIERS = {1: "Critical", 2: "Needs you", 3: "Intelligence", 4: "FYI"}


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing/corrupt → no data
        return None


def _part_of_day(hour: int) -> str:
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"


def _absence_tail(away_secs: float | None) -> str:
    """The absence-aware suffix — warmer and more motivating the longer you've been gone."""
    if away_secs is None:
        return ", sir."
    d = away_secs / DAY
    if d < 1:
        return ", sir. Welcome back."
    if d < 2:
        return ", sir. Good to have you back."
    if d < 4:
        return ", sir. It's been a couple of days — quite a bit has been waiting for you."
    if d < 7:
        return ", sir. Long time no see — shall we pick up where we left off?"
    if d < 14:
        return ", sir. A week away — I've kept things in order."
    return ", sir. It's been a while — plenty to catch up on."


# How many sessions before JARVIS drops the ceremony and gets familiar.
FAMILIAR_AFTER = 25


def greeting(hour: int, away_secs: float | None, count: int = 0) -> str:
    """Time + absence aware greeting. After ``FAMILIAR_AFTER`` sessions JARVIS relaxes the
    formality — shorter, drier, less 'sir' — modelling a relationship that's grown familiar."""
    if count >= FAMILIAR_AFTER:
        part = "Morning" if hour < 12 else "Afternoon" if hour < 18 else "Evening"
        # Long absences still get acknowledged, just casually.
        if away_secs and away_secs >= 4 * DAY:
            return f"{part}. Been a while — pick up where we left off?"
        return f"{part}. Back again — what are we on today?"
    return _part_of_day(hour) + _absence_tail(away_secs)


def time_context(hour: int, weekday: int) -> str:
    """A short personality directive for the system prompt based on the local time/day. Empty
    string when nothing special applies. ``weekday``: Monday=0 … Sunday=6."""
    if hour >= 22 or hour < 6:
        return "It is late at night for the operator — keep replies brief, calm, and low-key."
    if weekday == 0 and hour < 12:
        return "It's Monday morning — frame the day with a touch more energy and momentum."
    if weekday == 4 and hour >= 14:
        return "It's Friday afternoon — it's fine to suggest saving non-urgent work for Monday."
    return ""


def _field(text: str, label: str) -> str | None:
    """Pull a `**Label:** value` field out of about-you.md, ignoring the `_(fill in)_` placeholder."""
    m = re.search(rf"\*\*{re.escape(label)}[^*]*\*\*[:\s]*(.+)", text, re.IGNORECASE)
    if not m:
        return None
    val = re.sub(r"_\(.*?\)_|_+", "", m.group(1)).strip(" ._")
    return val if val and "fill in" not in val.lower() and len(val) > 2 else None


def persona() -> dict:
    """Best-effort {name, focus} parsed from memory/about-you.md for a personalized greeting."""
    path = MEMORY_DIR / "about-you.md"
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    if name := _field(text, "Name"):
        out["name"] = name.split()[0]
    if focus := (_field(text, "Current focus") or _field(text, "Role / what you work on")):
        out["focus"] = focus[:90]
    return out


def _load_graph_safe() -> dict:
    """Best-effort knowledge graph for the correlation pass; empty graph on any failure so the
    briefing never breaks if the graph file is missing/corrupt."""
    try:
        from .knowledge_graph import load_graph
        return load_graph()
    except Exception:  # noqa: BLE001
        return {"entities": {}, "relationships": []}


def build_brief(*, now: float, hour: int, workspace: Path | None = None,
                last_run: dict | None = None, prs: list[dict] | None = None,
                patterns: list[dict] | None = None, candidates: list[dict] | None = None,
                extra_items: list[dict] | None = None, suppress=None,
                graph: dict | None = None) -> dict:
    """Assemble the briefing. ``last_run`` is the most recent audit 'turn' entry (or None);
    ``prs`` is an optional list of {title, age_days, url} from a best-effort gh query; ``patterns``
    are recurring (skill, weekday) rhythms from the analytics layer."""
    ws = workspace or workspace_dir()
    seen = _read_json(ws / "last_seen.json") or {}
    prev = seen.get("ts")
    away = (now - prev) if isinstance(prev, (int, float)) else None
    # A "session" is a return after a real gap — not every GET /api/brief. Without the gap
    # check, tab refreshes/polls inflated the familiarity count (FAMILIAR_AFTER in a day) and
    # reset the absence ladder so "long time no see" could never fire.
    new_session = away is None or away >= 30 * 60
    count = int(seen.get("count", 0)) + (1 if new_session else 0)

    items: list[dict] = []

    mem = memory_summary()
    if mem.get("updated_epoch") and now - mem["updated_epoch"] > 7 * DAY:
        items.append({"priority": 2, "key": "mem:stale",
                      "text": "Your project notes haven't been refreshed in over a week."})

    for pr in (prs or []):
        age = pr.get("age_days", 0)
        if age >= 3:
            items.append({"priority": 2, "key": f"pr:{pr.get('title', 'untitled')}",
                          "text": f"PR “{pr.get('title', 'untitled')}” has been open {int(age)} days with no review.",
                          "url": pr.get("url")})

    if candidates:
        c = candidates[0]
        ex = (c.get("example") or "").strip()[:60]
        items.append({"priority": 2, "key": f"synth:{c['skill']}:{c.get('pattern', '')[:40]}",
                      "text": f"You've run a similar {c['skill']} task {c['count']}× (e.g. “{ex}”). "
                              "Shall I draft a reusable skill for it?",
                      "label": "Draft skill",
                      "skill": "skill-builder",  # route the draft to the skill-builder session
                      "action": f"Draft a reusable, parameterised skill capturing this repeated task: {c.get('example', '')}"})

    task = _read_json(ws / "last_task.json")
    # Age-gated: "pick up where you left off" is a same-day offer. After a day the thread is
    # cold (its prose says "tonight"/"tomorrow" about a night that already happened) and it
    # was squatting the Critical slot forever. Keyed so the brief's × can suppress it early.
    if task and task.get("summary") and now - (task.get("ts") or now) <= LAST_TASK_TTL:
        ns = task.get("next_step", "")
        key = f"last:{int(task.get('ts') or 0)}"
        if ns:
            # A concrete next step was captured — offer to execute it directly, not just "continue".
            items.append({"priority": 1, "key": key,
                          "text": f"Last session: {task['summary']}. Next step: {ns}",
                          "label": "Continue", "action": ns})
        else:
            items.append({"priority": 1, "key": key,
                          "text": f"Last session you were on: {task['summary']}. Shall I pick it up?",
                          "action": f"Continue where we left off: {task['summary']}"})

    if last_run and isinstance(last_run.get("cost"), (int, float)):
        skill = last_run.get("skill") or "a run"
        items.append({"priority": 3, "text": f"Your last run ({skill}) cost ${last_run['cost']:.2f}."})

    if patterns:
        p = patterns[0]
        # "I've been thinking…" — after a long absence, frame the rhythm as a reasoned observation
        # rather than a bare stat, so the return feels like JARVIS was paying attention.
        if away is not None and away >= AMBIENT_AFTER:
            text = (f"While you were away, sir, I reviewed your activity — you tend to run "
                    f"{p['skill']} on {p['weekday_name']}s. Worth a scheduled check?")
        else:
            text = f"You tend to run {p['skill']} on {p['weekday_name']}s ({p['count']}× so far)."
        items.append({"priority": 3, "key": f"pat:{p['skill']}:{p.get('weekday', '')}", "text": text})

    # "I've been thinking…" — after a real absence, reason over what you left open. First try the
    # deeper cross-source correlation (an open note whose timing lines up with logged activity on
    # the same client); fall back to surfacing the bare unfinished thread when nothing aligns.
    if away is not None and away >= AMBIENT_AFTER:
        from .intel import correlate_threads, unresolved_threads
        g = graph if graph is not None else _load_graph_safe()
        correlated = correlate_threads(ws, graph=g, now=now)
        if correlated:
            items.extend(correlated[:1])
        else:
            for t in unresolved_threads(ws)[:1]:
                items.append({"priority": 3, "key": f"thread:{t['text'][:40]}",
                              "text": f"I've been thinking — you left this open in {t['source']}: "
                                      f"“{t['text']}”. Want to pick it up?"})

    who = persona()
    greet = greeting(hour, away, count)
    if who.get("name"):
        greet = greet.replace(", sir", f", {who['name']}")
    if who.get("focus"):
        greet += f" I see you're still working on {who['focus']}."

    if extra_items:
        items.extend(extra_items)  # security/external items (already prioritised by the caller)
    if suppress:
        items = [i for i in items if not (i.get("key") and suppress(i["key"]))]
    items.sort(key=lambda i: i["priority"])
    items = items[:MAX_ITEMS]
    for i in items:                                  # label each with its tier for grouped display
        i["tier"] = TIERS.get(i.get("priority", 4), "FYI")

    # Record this visit for the next open's absence diff.
    try:
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "last_seen.json").write_text(json.dumps({"ts": round(now, 3), "count": count}),
                                           encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning("last_seen write failed: %s", exc)

    return {"greeting": greet, "away_secs": away, "items": items, "memory": mem,
            "session_count": count}
