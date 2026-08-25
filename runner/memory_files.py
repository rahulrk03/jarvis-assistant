"""Read/write access to the persistent memory store for the in-UI memory viewer/editor.

Lets the operator list, read, and edit `memory/*.md` without SSH. Every path is confined to
``MEMORY_DIR`` and restricted to ``.md`` files with a safe basename — there is no way to escape the
directory (no slashes, no ``..``, no absolute paths), so the endpoint can't be turned into an
arbitrary-file read/write primitive.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .skills_loader import MEMORY_DIR

# A safe memory filename: a basename, .md extension, no path separators or dot-dot.
_SAFE = re.compile(r"^[A-Za-z0-9._-]+\.md$")
MAX_BYTES = 256_000  # generous cap so a runaway write can't fill the disk


class MemoryError(Exception):
    """Raised for an invalid name or oversized content (mapped to a 400 by the endpoint)."""


def _resolve(name: str) -> Path:
    if not _SAFE.match(name or "") or name.startswith(".") or "/" in name or "\\" in name:
        raise MemoryError("invalid memory filename")
    path = (MEMORY_DIR / name).resolve()
    # Defense in depth: the resolved path must still live directly inside MEMORY_DIR.
    if path.parent != MEMORY_DIR.resolve():
        raise MemoryError("path escapes memory directory")
    return path


def list_files() -> list[dict]:
    """All memory files (name, bytes, mtime), newest first."""
    if not MEMORY_DIR.exists():
        return []
    out = []
    for f in MEMORY_DIR.glob("*.md"):
        st = f.stat()
        out.append({"name": f.name, "bytes": st.st_size, "mtime": round(st.st_mtime, 3)})
    out.sort(key=lambda d: d["mtime"], reverse=True)
    return out


def read_file(name: str) -> str:
    path = _resolve(name)
    if not path.exists():
        raise MemoryError("not found")
    return path.read_text(encoding="utf-8")


def write_file(name: str, content: str) -> dict:
    """Create or overwrite a memory file. Returns its updated stat."""
    path = _resolve(name)
    if len(content.encode("utf-8")) > MAX_BYTES:
        raise MemoryError("content too large")
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    st = path.stat()
    return {"name": name, "bytes": st.st_size, "mtime": round(st.st_mtime, 3)}
