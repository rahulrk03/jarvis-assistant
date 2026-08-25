"""Skill-doc drift guard — catch SKILL.md / CATALOGUE.md references that no longer resolve.

Operational skill docs rot. A documented script gets renamed, a path is deleted, a cached dir is
removed — and the agent then follows the stale instruction and burns turns (and, now that writes
are autonomous, unsupervised cost) on "Path does not exist". This linter extracts the file / script
/ path references a skill's markdown points at and flags the ones that don't exist in the repo, so
drift is caught by a test instead of at runtime. (This is the guard against ``skill-doc
debugging`` rot: a stale path, a renamed script, a missing cache dir, etc.)

It is deliberately **conservative** — it only flags *unambiguous* references (a backticked token
that has a file extension), and skips anything with a ``{placeholder}``, a URL, or no extension.
A noisy guard gets ignored, so when in doubt it stays silent: false negatives over false positives.

Signature-level drift (a documented kwarg that no longer exists, like the ``options=`` bug) is out
of scope — that needs AST analysis. This catches the far more common *path/script* rot.
"""
from __future__ import annotations

import re
from pathlib import Path

# Extensions that mark a backticked token as "a file this doc points at".
_EXTS = (".py", ".sql", ".json", ".yaml", ".yml", ".csv", ".md", ".sh")
# Dirs never worth searching for a bare-name reference.
_SKIP_PARTS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".cache"}

_BACKTICK = re.compile(r"`([^`\n]+)`")


def _candidate_refs(text: str) -> set[str]:
    """File/script references worth checking, pulled from backticked tokens in the markdown."""
    out: set[str] = set()
    for tok in _BACKTICK.findall(text):
        tok = tok.strip()
        if not tok or any(c in tok for c in "{}<>") or "://" in tok or tok.startswith("http"):
            continue  # {placeholder} / <placeholder> / URL → unresolvable, don't guess
        first = tok.split()[0].rstrip("),.;:'\"")  # first word, trim trailing punctuation
        if not first.endswith(_EXTS):
            continue  # only extension-bearing tokens are treated as file refs
        # A bare token with a dotted module path but no slash (e.g. information_schema.columns,
        # psycopg2.connect) isn't a file — require either a slash or a single dot (name.ext).
        if "/" not in first and first.count(".") != 1:
            continue
        out.add(first)
    return out


def _resolves(ref: str, repo_root: Path) -> bool:
    """Does ``ref`` point at something that exists under ``repo_root``?"""
    if "*" in ref:  # glob: parent dir must exist and the pattern must match at least one file
        parent, _, pattern = ref.rpartition("/")
        d = repo_root / parent if parent else repo_root
        return d.is_dir() and any(d.glob(pattern))
    if "/" in ref:  # explicit relative path
        return (repo_root / ref).exists()
    # bare script name — does a file of that name exist anywhere meaningful in the repo?
    return any(
        not any(part in _SKIP_PARTS for part in p.parts)
        for p in repo_root.rglob(ref)
    )


def check_skill_docs(doc_paths: list[Path], repo_root: Path) -> list[dict]:
    """Return drift findings — references in the docs that don't resolve under ``repo_root``.

    Each finding: ``{doc, ref}``. An empty list means every checkable reference resolves.
    """
    findings: list[dict] = []
    seen: set[str] = set()
    repo_root = Path(repo_root)
    for doc in doc_paths:
        try:
            text = Path(doc).read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001 - unreadable doc → nothing to check
            continue
        for ref in sorted(_candidate_refs(text)):
            if ref in seen:
                continue
            seen.add(ref)
            if not _resolves(ref, repo_root):
                findings.append({"doc": str(doc), "ref": ref})
    return findings


def check_skill_dir(skill_dir: Path, repo_root: Path) -> list[dict]:
    """Convenience: lint every ``*.md`` in a skill directory against ``repo_root``."""
    skill_dir = Path(skill_dir)
    return check_skill_docs(sorted(skill_dir.glob("*.md")), repo_root)


if __name__ == "__main__":  # pragma: no cover - CLI: python -m runner.skill_doc_check DIR REPO
    import sys

    if len(sys.argv) != 3:
        print("usage: python -m runner.skill_doc_check <skill_dir> <repo_root>")
        raise SystemExit(2)
    drift = check_skill_dir(Path(sys.argv[1]), Path(sys.argv[2]))
    if not drift:
        print("✓ no doc drift — every referenced path resolves")
    else:
        for f in drift:
            print(f"✗ {Path(f['doc']).name}: `{f['ref']}` does not resolve")
        raise SystemExit(1)
