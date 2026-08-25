"""Cross-project Claude memory ingestion — let Jarvis learn from EVERY project's persistent
memory, not just its own repo's ``memory/`` store.

Claude Code keeps a per-project persistent memory store under
``~/.claude/projects/<slug>/memory/`` — a ``MEMORY.md`` index of one-line pointers plus per-fact
``*.md`` files — alongside a global ``~/.claude/CLAUDE.md``. The operator works across a dozen
repos, so all of that is signal about who they are and what they're building. This module
discovers those stores and exposes them at two depths:

  * ``load_indexes()`` — the small ``MEMORY.md`` index from every project plus the global
    ``CLAUDE.md``, concatenated for the system prompt. Tiny (~5K tokens across a dozen projects)
    and cheap enough to load every session, it gives Jarvis a cross-project MAP of what the
    operator works on.
  * ``load_bodies(slug=...)`` — the full per-fact bodies for ONE project, read on demand when a
    task is actually about that project (the full corpus is far too large to inject every run).

The module is strictly READ-ONLY and defensive: every path is confined under the Claude home,
oversized files are skipped, and every function degrades to empty rather than raising into the
request path. It is gated by ``JARVIS_EXTERNAL_MEMORY`` (default ON; ``0/off/false/no`` disables)
and the Claude home is overridable via ``JARVIS_CLAUDE_HOME`` (tests / non-standard installs).
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

log = logging.getLogger("jarvis.bridge")

# Bounds so a runaway/garbage store can never bloat the prompt or stall a read.
MAX_FILE_BYTES = 64_000        # skip any single memory file larger than this
MAX_INDEX_BYTES = 80_000       # total cap for the always-on index bundle (~20K tokens ceiling)
MAX_BODY_BYTES = 200_000       # total cap for an on-demand per-project body load


def enabled() -> bool:
    """External memory is on unless explicitly disabled. The operator opted into 'indexes always';
    the flag is an escape hatch (JARVIS_EXTERNAL_MEMORY=0) rather than an opt-in."""
    return os.environ.get("JARVIS_EXTERNAL_MEMORY", "on").lower() not in ("0", "off", "false", "no")


def claude_home() -> Path:
    """The Claude Code home that holds the global config and per-project memory. Overridable for
    tests / non-standard installs via JARVIS_CLAUDE_HOME."""
    return Path(os.environ.get("JARVIS_CLAUDE_HOME") or (Path.home() / ".claude"))


def _projects_root() -> Path:
    return claude_home() / "projects"


def _label(slug: str) -> str:
    """A readable project label from a Claude project slug (the original path with '/'→'-').
    We can't perfectly reverse the slug, but trimming the '-Users-<name>-' home prefix leaves the
    informative tail, e.g. '-Users-alex-Work-my-service' → 'Work-my-service'."""
    return re.sub(r"^-?Users-[^-]+-", "", slug or "").strip("-") or (slug or "project")


def _within(path: Path, root: Path) -> bool:
    """True iff ``path`` resolves to somewhere under ``root`` — defence against symlink escapes."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except Exception:  # noqa: BLE001 - not relative, or unresolvable
        return False


def _read_capped(path: Path) -> str | None:
    """Read a memory file, or None if missing / oversized / unreadable. Never raises."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None


def discover_stores() -> list[dict]:
    """Every per-project memory store under the Claude home, most-recently-touched first. Each is
    ``{slug, label, dir, index, files, mtime}`` where ``index`` is the MEMORY.md path (or None) and
    ``files`` counts per-fact ``*.md`` (excluding the index). Never raises."""
    root = _projects_root()
    out: list[dict] = []
    try:
        candidates = sorted(root.glob("*/memory"))
    except Exception:  # noqa: BLE001 - no projects dir
        return []
    for mem_dir in candidates:
        if not mem_dir.is_dir() or not _within(mem_dir, claude_home()):
            continue
        try:
            mds = [p for p in mem_dir.glob("*.md") if p.is_file()]
        except Exception:  # noqa: BLE001
            continue
        index = mem_dir / "MEMORY.md"
        facts = [p for p in mds if p.name != "MEMORY.md"]
        mtime = max((p.stat().st_mtime for p in mds), default=0.0)
        out.append({
            "slug": mem_dir.parent.name,
            "label": _label(mem_dir.parent.name),
            "dir": mem_dir,
            "index": index if index.exists() else None,
            "files": len(facts),
            "mtime": round(mtime, 3),
        })
    out.sort(key=lambda s: s["mtime"], reverse=True)
    return out


def load_indexes() -> str:
    """The always-on cross-project map: the global ``CLAUDE.md`` plus each project's ``MEMORY.md``
    index, concatenated under clear headers and capped at ``MAX_INDEX_BYTES``. Empty string when
    disabled or nothing is found. Never raises — safe to call on every request."""
    if not enabled():
        return ""
    parts: list[str] = []
    budget = MAX_INDEX_BYTES

    global_md = _read_capped(claude_home() / "CLAUDE.md")
    if global_md:
        block = f"# === Global Claude instructions (~/.claude/CLAUDE.md) ===\n{global_md}"
        parts.append(block)
        budget -= len(block)

    for store in discover_stores():
        if not store["index"] or budget <= 0:
            continue
        body = _read_capped(store["index"])
        if not body:
            continue
        block = f"\n\n# === {store['label']} — memory index ({store['files']} notes) ===\n{body}"
        if len(block) > budget:
            continue  # skip rather than truncate mid-note; keep remaining smaller stores
        parts.append(block)
        budget -= len(block)

    if not parts:
        return ""
    header = ("# === Cross-project Claude memory (other projects on this machine) ===\n"
              "What the operator works on across their other repos. Use it to connect context; "
              "read a project's full notes on demand from its memory/ dir only when relevant.\n")
    return header + "\n".join(parts)


def load_bodies(slug: str) -> str:
    """The full per-fact bodies for ONE project's store, for on-demand deep context when a task is
    about that project. ``slug`` is the project slug (or its readable label). Capped at
    ``MAX_BODY_BYTES``; empty when disabled / unknown slug / nothing readable. Never raises."""
    if not enabled() or not slug:
        return ""
    store = next((s for s in discover_stores()
                  if s["slug"] == slug or s["label"] == slug), None)
    if not store:
        return ""
    parts: list[str] = []
    budget = MAX_BODY_BYTES
    for f in sorted(store["dir"].glob("*.md")):
        if budget <= 0:
            break
        body = _read_capped(f)
        if not body:
            continue
        block = f"# === {store['label']}/{f.name} ===\n{body}"
        if len(block) > budget:
            continue
        parts.append(block)
        budget -= len(block)
    return "\n\n".join(parts)


def summary() -> dict:
    """Cheap stat of the cross-project memory for the briefing / self-improvement, no bodies read:
    ``{stores, files, updated_epoch}``. ``stores`` is 0 when disabled."""
    if not enabled():
        return {"stores": 0, "files": 0, "updated_epoch": None}
    stores = discover_stores()
    files = sum(s["files"] for s in stores)
    newest = max((s["mtime"] for s in stores if s["mtime"]), default=None)
    return {"stores": len(stores), "files": files, "updated_epoch": newest}


def cross_project_digest(limit: int = 12) -> str:
    """A compact, one-line-per-project digest for the self-improvement reflector — the operator's
    whole body of work at a glance, without loading any bodies. Empty when disabled / no stores."""
    if not enabled():
        return ""
    stores = discover_stores()
    if not stores:
        return ""
    lines = ["CROSS-PROJECT MEMORY (other projects this operator works on)"]
    for s in stores[:limit]:
        lines.append(f"- {s['label']}: {s['files']} notes")
    return "\n".join(lines)
