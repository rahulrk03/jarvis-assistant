"""Atomic file writes for the durable state stores.

Every JSON/markdown state file (task ledger, autonomy policy, knowledge graph, attention
queue, transcripts, run log, …) is loaded with a parse-error-tolerant reader that returns
an empty default — so a crash or a concurrent writer that truncates the file mid-write
silently discards the ENTIRE store on the next read. Writing to a temp file and
``os.replace``-ing it in (atomic on the same filesystem) removes that failure mode.
"""
from __future__ import annotations

import os
from pathlib import Path


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically: readers see either the old or the new content,
    never a truncated intermediate. PID-suffixed temp name so concurrent writers don't
    clobber each other's temp files (last replace wins, both are complete documents)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)  # only present if the replace didn't happen
