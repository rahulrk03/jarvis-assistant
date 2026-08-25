"""Local recall — full-text search over everything Jarvis remembers. Free and offline.

"What did we decide about the cache rebuild?" used to depend on the right memory file
happening to be in the system prompt. This module gives every surface a real lookup:
SQLite FTS5 (stdlib, no embeddings API, no cost) over

  * ``memory/*.md``   — the durable memory files + the structured run log, and
  * ``sessions/*.json`` — every stored conversation turn (web chats AND background jobs).

The index lives at ``<workspace>/recall.db`` and refreshes incrementally: a per-file
mtime ledger means ``ensure_index()`` re-indexes only what changed — cheap enough to run
on every search. Consumers: ``GET /api/recall`` (the History drawer's search), and
``context_for()`` — a compact "from memory:" block the chat path injects when past
material clearly matches the new prompt.

Degrades to empty results (never an exception) where sqlite lacks FTS5.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from pathlib import Path

from .skills_loader import MEMORY_DIR, workspace_dir

log = logging.getLogger("jarvis.bridge")

SNIPPET_WORDS = 18
MAX_QUERY_TOKENS = 12


def _db_path(workspace: Path | None = None) -> Path:
    return (workspace or workspace_dir()) / "recall.db"


def _connect(workspace: Path | None = None) -> sqlite3.Connection | None:
    try:
        con = sqlite3.connect(_db_path(workspace))
        con.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5("
            "source, name, session UNINDEXED, ts UNINDEXED, text)"
        )
        con.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL)")
        return con
    except Exception as exc:  # noqa: BLE001 — no FTS5 / locked db → recall is simply off
        log.warning("recall index unavailable: %s", exc)
        return None


def _index_memory_file(con: sqlite3.Connection, path: Path) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    con.execute("INSERT INTO docs (source, name, session, ts, text) VALUES (?,?,?,?,?)",
                ("memory", path.name, None, path.stat().st_mtime, text[:100_000]))


def _index_session_file(con: sqlite3.Connection, path: Path) -> None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    sid = str(doc.get("id") or path.stem)
    turns = doc.get("turns") or []
    title = ((turns[0].get("prompt") or "").strip().replace("\n", " ")[:80]
             if turns else "(untitled)")
    for i, t in enumerate(turns):
        body = f"{t.get('prompt') or ''}\n{t.get('response') or ''}".strip()
        if body:
            con.execute(
                "INSERT INTO docs (source, name, session, ts, text) VALUES (?,?,?,?,?)",
                ("transcript", title, sid, t.get("ts") or 0, body[:40_000]))


def ensure_index(workspace: Path | None = None,
                 memory_dir: Path | None = None) -> sqlite3.Connection | None:
    """Open the index, folding in any changed/new/removed source files. Returns the live
    connection (caller closes) or None when recall is unavailable."""
    con = _connect(workspace)
    if con is None:
        return None
    try:
        mem = memory_dir or MEMORY_DIR
        sessions = (workspace or workspace_dir()) / "sessions"
        current: dict[str, float] = {}
        for d, pattern in ((mem, "*.md"), (sessions, "*.json")):
            if d.is_dir():
                for f in d.glob(pattern):
                    current[str(f)] = f.stat().st_mtime
        known = dict(con.execute("SELECT path, mtime FROM files"))
        for path_s in known.keys() - current.keys():           # deleted on disk
            p = Path(path_s)
            if p.suffix == ".md":
                con.execute("DELETE FROM docs WHERE source='memory' AND name=?", (p.name,))
            else:
                con.execute("DELETE FROM docs WHERE source='transcript' AND session=?",
                            (p.stem,))
            con.execute("DELETE FROM files WHERE path=?", (path_s,))
        for path_s, mtime in current.items():
            if known.get(path_s) == mtime:
                continue                                        # unchanged — skip
            path = Path(path_s)
            try:
                if path.suffix == ".md":
                    con.execute("DELETE FROM docs WHERE source='memory' AND name=?", (path.name,))
                    _index_memory_file(con, path)
                else:
                    con.execute("DELETE FROM docs WHERE source='transcript' AND session=?",
                                (path.stem,))
                    _index_session_file(con, path)
            except Exception as exc:  # noqa: BLE001 — ONE corrupt file must not disable recall
                log.warning("recall: skipping unreadable %s: %s", path.name, exc)
            # Record the mtime even on failure — otherwise every future search re-walks into
            # the same corrupt file and pays a full failed reindex per chat turn.
            con.execute("INSERT OR REPLACE INTO files (path, mtime) VALUES (?,?)",
                        (path_s, mtime))
        con.commit()
        return con
    except Exception as exc:  # noqa: BLE001
        log.warning("recall reindex failed: %s", exc)
        con.close()
        return None


def _fts_query(q: str) -> str:
    """A crash-proof FTS5 query: bare alphanumeric tokens OR-joined (user text may contain
    FTS syntax chars); bm25 ranking sorts multi-token matches to the top."""
    # Lowercased: bare uppercase AND/OR/NOT are FTS5 OPERATORS and make the query malformed
    # (matching is unaffected — the default tokenizer case-folds).
    tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", q or "")[:MAX_QUERY_TOKENS]]
    return " OR ".join(tokens)


def search(q: str, *, limit: int = 8, source: str | None = None,
           workspace: Path | None = None, memory_dir: Path | None = None) -> list[dict]:
    """Top matches for ``q`` across memory + transcripts:
    ``[{source, name, session?, ts, snippet, score}]`` (score: lower is better)."""
    fq = _fts_query(q)
    if not fq:
        return []
    con = ensure_index(workspace, memory_dir)
    if con is None:
        return []
    try:
        sql = ("SELECT source, name, session, ts, "
               f"snippet(docs, 4, '', '', '…', {SNIPPET_WORDS}) AS snip, bm25(docs) AS score "
               "FROM docs WHERE docs MATCH ?")
        args: list = [fq]
        if source:
            sql += " AND source = ?"
            args.append(source)
        sql += " ORDER BY score LIMIT ?"
        args.append(max(1, min(int(limit), 50)))
        rows = con.execute(sql, args).fetchall()
        return [{"source": r[0], "name": r[1], "session": r[2], "ts": r[3],
                 "snippet": (r[4] or "").replace("\n", " ").strip(), "score": round(r[5], 3)}
                for r in rows]
    except Exception as exc:  # noqa: BLE001
        log.warning("recall search failed: %s", exc)
        return []
    finally:
        con.close()


_STOP = frozenset(
    "the and for with that this from have has are was were did does you your what how when "
    "where why can could should would will please write about into over under between our "
    "out not all any some more most just like get make need want tell show".split())


def _content_tokens(text: str) -> set[str]:
    return {t.lower() for t in re.findall(r"[A-Za-z0-9_]{3,}", text or "")
            if t.lower() not in _STOP}


def context_for(message: str, *, limit: int = 2,
                workspace: Path | None = None, memory_dir: Path | None = None) -> str:
    """A compact recall block to prepend to a chat turn, or "" when nothing clearly
    matches. Deliberately conservative — recall should feel like memory, not noise:
    a hit must share ≥2 distinct content tokens with the prompt (bm25 rank orders the
    candidates, but its absolute score is corpus-relative and can't be thresholded)."""
    qtok = _content_tokens(message)
    if len(qtok) < 2:
        return ""
    hits = search(message, limit=limit, workspace=workspace, memory_dir=memory_dir)
    strong = [h for h in hits if len(qtok & _content_tokens(h["snippet"])) >= 2]
    if not strong:
        return ""
    lines = ["[Recall — possibly relevant past material (verify before relying on it):"]
    for h in strong:
        where = h["name"] if h["source"] == "memory" else f"conversation “{h['name']}”"
        when = ""
        if h.get("ts"):
            days = max(0, (time.time() - float(h["ts"])) / 86400.0)
            when = " (today)" if days < 1 else f" ({int(days)}d ago)"
        lines.append(f"- from {where}{when}: {h['snippet']}")
    return "\n".join(lines) + "]\n\n"
