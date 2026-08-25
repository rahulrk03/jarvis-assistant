"""Structured run log — the flywheel's Layer 1.

After every completed turn we append a one-line entry to ``memory/run_log.md``: when, which skill,
the outcome tag, cost/turns, and a truncated prompt. Because ``memory/*.md`` is concatenated into
the system prompt (see ``skills_loader.load_memory``), this means *future* runs start informed —
they can see what was recently asked and how it went, instead of starting cold.

The file is capped to the most recent ``MAX_ENTRIES`` lines so it can't bloat the prompt over time.
Writing never raises into the request path.
"""
from __future__ import annotations

import logging
import re
import time

from .fsio import atomic_write_text
from .skills_loader import MEMORY_DIR

log = logging.getLogger("jarvis.bridge")

MAX_ENTRIES = 30
HEADER = "# Run log (most recent runs — auto-written)\n"


def outcome_tag(*, is_error: bool, subtype: str | None) -> str:
    """Coarse outcome classification for the entry."""
    if is_error or (subtype and subtype.startswith("error")):
        return "error"
    return "resolved"


# Lead-ins the model often opens with that carry no information about the outcome.
_FILLER = ("sure", "certainly", "of course", "here", "here's", "here is", "i'll", "i will",
           "let me", "done", "okay", "ok", "got it", "absolutely", "great")


def summarize_run(response: str, limit: int = 140) -> str:
    """A concise 'what was found / left open' line distilled from JARVIS's own answer — so the run
    log records the OUTCOME, not just the prompt. Free and deterministic (no model call): strip
    markdown, drop conversational filler, and take the first substantive sentence(s).

    The server upgrades this to a model-written summary via ``llm_summarize()`` in the background
    (default on; ``JARVIS_RUNLOG_SUMMARY=off`` disables); this stays the instant fallback."""
    text = re.sub(r"```.*?```", " ", response or "", flags=re.DOTALL)        # drop code blocks
    text = re.sub(r"[`*_#>]+", " ", text)                                     # markdown punctuation
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    parts = re.split(r"(?<=[.!?:])\s+", text)
    out: list[str] = []
    for p in parts:
        low = p.lower().strip().rstrip(".!?:")
        first = low.split()[0] if low.split() else ""
        if not out and (len(low) < 3 or low in _FILLER or first in _FILLER):
            continue                                   # skip a leading "Sure!/Here's/Let me…" clause
        out.append(p.strip())
        if sum(len(s) for s in out) >= limit:
            break
    summary = " ".join(out).strip() or text
    return summary[:limit].rstrip()


async def llm_summarize(prompt: str, response: str) -> str | None:
    """A model-written one-line outcome summary, or None on any failure (no auth / timeout / empty).
    Pure LLM — the caller decides whether to run it (the server schedules it in the BACKGROUND, so
    it never adds latency to the turn). ``summarize_run`` is the synchronous fallback."""
    try:
        from .llm import available, complete
        if not available():
            return None
        sysmsg = ("Summarize this completed task in ONE terse line (<140 chars): what was found or "
                  "done, and what's still open if anything. No preamble, no markdown.")
        user = f"Task: {prompt[:500]}\n\nAssistant answer:\n{(response or '')[:4000]}"
        txt = await complete(sysmsg, user, max_tokens=80, timeout=25)
        return re.sub(r"\s+", " ", txt).strip()[:140] if txt else None
    except Exception as exc:  # noqa: BLE001 - any failure → caller keeps the deterministic summary
        log.info("llm_summarize failed (%s)", exc)
        return None


def _entry_line(*, skill: str | None, is_error: bool, subtype: str | None, cost: float | None,
                turns: int | None, summary: str, now: float | None = None) -> str:
    ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(now if now is not None else time.time()))
    tag = outcome_tag(is_error=is_error, subtype=subtype)
    cost_s = f"${cost:.4f}" if isinstance(cost, (int, float)) else "$?"
    one = (summary or "").strip().replace("\n", " ")[:140]
    return f"- {ts} · {skill or '?'} · {tag} · {cost_s} · {turns if turns is not None else '?'} turns · {one}"


def swap_summary(entry: str, new_summary: str) -> str:
    """Rebuild a run-log line with a new trailing summary (the rest of the fields unchanged)."""
    parts = entry.split(" · ")
    if len(parts) < 2:
        return entry
    parts[-1] = (new_summary or "").strip().replace("\n", " ")[:140]
    return " · ".join(parts)


def replace_entry(old_entry: str, new_entry: str) -> bool:
    """Swap one exact run-log line for another (used by the background LLM-summary upgrade). Returns
    True if the line was found and replaced. Never raises."""
    if not old_entry or old_entry == new_entry:
        return False
    try:
        path = MEMORY_DIR / "run_log.md"
        txt = path.read_text(encoding="utf-8")
        if old_entry not in txt:
            return False
        atomic_write_text(path, txt.replace(old_entry, new_entry, 1))
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("run_log replace failed: %s", exc)
        return False


def append_run_log(*, skill: str | None, prompt: str, is_error: bool, subtype: str | None,
                   cost: float | None, turns: int | None, summary: str | None = None,
                   now: float | None = None) -> str | None:
    """Append one run-log entry and trim to the last MAX_ENTRIES. Returns the entry line written
    (so a background task can later upgrade its summary via ``replace_entry``), or None on failure.
    ``summary`` records the outcome distilled from the answer, so future runs see what happened."""
    entry = _entry_line(skill=skill, is_error=is_error, subtype=subtype, cost=cost, turns=turns,
                        summary=summary or prompt or "", now=now)
    try:
        path = MEMORY_DIR / "run_log.md"
        existing: list[str] = []
        if path.exists():
            existing = [ln for ln in path.read_text(encoding="utf-8").splitlines()
                        if ln.startswith("- ")]
        existing.append(entry)
        existing = existing[-MAX_ENTRIES:]
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, HEADER + "\n".join(existing) + "\n")
        return entry
    except Exception as exc:  # noqa: BLE001 - logging must never break a turn
        log.warning("run_log append failed: %s", exc)
        return None
