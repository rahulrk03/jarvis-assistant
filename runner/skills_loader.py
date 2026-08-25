"""Load skills + companion assets — local skills from this repo, repo skills from a clone.

Repo-targeting skills are NOT copied into this repo. The runner clones the target repo (pinned ref,
shallow) and reads the live SKILL.md, companion docs, and data_debugging/ scripts. Single
source of truth — improving a skill in the target repo flows straight
through. See ARCHITECTURE.md §5.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .profiles import Profile

# The DEFAULT target repo for repo-cloning skills with no per-profile `repo` field.
# Configure via env: JARVIS_DEFAULT_REPO (clone URL), JARVIS_DEFAULT_REF (branch),
# JARVIS_DEFAULT_LOCAL (a local working copy to read instead of cloning).
DEFAULT_REPO_REF = "main"
SKILLS_SUBDIR = ".claude/skills"

# Local skills + persistent memory live in THIS repo, not in any cloned target repo.
#
# JARVIS_REPO_ROOT override: when the bridge runs as a PyInstaller-frozen binary, `__file__`
# resolves inside the bundle's temp dir, so the repo-relative skills/ and memory/ would point at
# nothing. The frozen desktop agent sets JARVIS_REPO_ROOT to the real checkout so memory + local
# skills resolve correctly. Unset (the venv/dev path) → identical to the original __file__ logic.
_REPO_ROOT = Path(os.environ.get("JARVIS_REPO_ROOT") or Path(__file__).resolve().parent.parent)


def _resolve_local_skills_dir() -> Path:
    """Where the local SKILL.md files live. Prefer the real checkout (writable, editable):
    ``JARVIS_REPO_ROOT/skills`` or the ``__file__``-relative repo. When the bridge is a
    PyInstaller-frozen binary and that checkout isn't reachable, fall back to the skills bundled
    INTO the binary at ``sys._MEIPASS/skills`` (added via build-bridge-sidecar.sh's --add-data) —
    so the frozen bridge can load skills even without JARVIS_REPO_ROOT set. Memory stays out of the
    bundle (it must be writable) and resolves via _REPO_ROOT only."""
    repo_skills = _REPO_ROOT / "skills"
    if repo_skills.is_dir():
        return repo_skills
    meipass = getattr(sys, "_MEIPASS", None)  # set only inside a PyInstaller bundle
    if meipass:
        bundled = Path(meipass) / "skills"
        if bundled.is_dir():
            return bundled
    return repo_skills  # original path → a clear FileNotFoundError if a skill is genuinely missing


LOCAL_SKILLS_DIR = _resolve_local_skills_dir()
# JARVIS_MEMORY_DIR relocates durable memory (tests point it at a temp dir so fixture runs
# can never pollute the real run log / knowledge graph; unset in production → repo memory/).
MEMORY_DIR = (Path(os.environ["JARVIS_MEMORY_DIR"]).expanduser()
              if os.environ.get("JARVIS_MEMORY_DIR") else _REPO_ROOT / "memory")
DEFAULT_WORKSPACE = "~/jarvis-workspace"


def workspace_dir() -> Path:
    """The personal workspace a local skill reads/writes in — its cwd and the gate's write_root.
    Confined here, the assistant creates/edits files freely without escaping into your repos.
    Override with JARVIS_WORKSPACE; created on first use."""
    d = Path(os.environ.get("JARVIS_WORKSPACE", DEFAULT_WORKSPACE)).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_memory() -> str:
    """Concatenate persistent personal memory (memory/MEMORY.md + memory/*.md) for the system
    prompt, so a stateless run still knows who you are and what you're working on. Empty if none.

    Beyond this repo's own store, append a lean cross-project map — the MEMORY.md indexes of every
    OTHER project's Claude memory on this machine (see ``external_memory.load_indexes``) — so Jarvis
    learns from the operator's whole body of work, not just the project it's running in. That layer
    is always-on but bounded to the small index files; full per-fact bodies are pulled on demand."""
    from . import external_memory
    index = MEMORY_DIR / "MEMORY.md"
    parts: list[str] = []
    if index.exists():
        parts.append(f"# === Persistent memory (memory/MEMORY.md) ===\n{index.read_text()}")
        for f in sorted(MEMORY_DIR.glob("*.md")):
            if f.name == "MEMORY.md":
                continue
            parts.append(f"\n\n# === memory/{f.name} ===\n{f.read_text()}")
    if external := external_memory.load_indexes():
        parts.append(f"\n\n{external}")
    return "\n".join(parts)


def memory_summary() -> dict:
    """Cheap stat of the persistent memory store for the UI boot sequence / briefing:
    how many memory files exist and how long ago the most recent one was touched. No file
    bodies are read — just `stat`. Returns {"files": int, "updated_epoch": float|None}."""
    files = sorted(MEMORY_DIR.glob("*.md")) if MEMORY_DIR.exists() else []
    newest = max((f.stat().st_mtime for f in files), default=None)
    return {"files": len(files), "updated_epoch": newest}


def load_local_skill(profile: Profile, workspace: Path) -> SkillContext:
    """Load a skill defined in THIS repo's skills/<name>/ (no clone needed). The SkillContext's
    ``checkout`` is the personal workspace — i.e. the gate's write_root and the agent's cwd."""
    skill_dir = LOCAL_SKILLS_DIR / profile.name
    parts = [(skill_dir / "SKILL.md").read_text()]
    for name in profile.companions:
        candidate = skill_dir / name
        if candidate.exists():
            parts.append(f"\n\n# === {name} ===\n{candidate.read_text()}")
    if profile.load_memory:
        if mem := load_memory():
            parts.append(f"\n\n{mem}")
    return SkillContext(skill_dir=skill_dir, system_prompt="\n".join(parts), checkout=workspace)


# Default GitHub org for named repos (env JARVIS_GITHUB_ORG; falls back to the default repo's org).
def _default_github_org() -> str | None:
    m = re.search(r"github\.com[:/]+([^/]+)/", os.environ.get("JARVIS_DEFAULT_REPO", ""))
    return m.group(1) if m else None


@dataclass(frozen=True)
class RepoSpec:
    """How to obtain one skill's target repo, resolved from its Profile + the environment."""
    name: str                    # the repo's short name (used for clone/cache dirs)
    url: str                     # clone URL (GitHub remote, or "" when only a local copy is set)
    ref: str                     # branch to clone / base the work branch on
    local: str | None            # a local working copy to read instead of cloning, if set
    slug: str | None             # owner/repo for `gh`, or None for a non-GitHub source


# Read env at call time, not import time: `.env` is loaded later (in resolve_auth), so a
# module-level capture would miss *_LOCAL overrides and wrongly fall back to cloning.
def _env_prefix(repo: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", repo.upper()).strip("_")


def _github_slug(url: str) -> str | None:
    m = re.search(r"github\.com[:/]+([^/]+/[^/\s]+?)(?:\.git)?/?$", url or "")
    return m.group(1) if m else None


def resolve_repo(profile: Profile | None = None) -> RepoSpec:
    """Resolve the repo a skill targets. ``profile.repo is None`` uses the DEFAULT repo
    (JARVIS_DEFAULT_REPO/_REF/_LOCAL env). A named repo (e.g. "my-service") reads
    ``<PREFIX>_REPO/_REF/_LOCAL`` env, defaulting the URL to
    ``github.com/<JARVIS_GITHUB_ORG>/<repo>`` and the ref to ``profile.repo_ref`` or "main"."""
    repo = getattr(profile, "repo", None) if profile else None
    if not repo:
        url = os.environ.get("JARVIS_DEFAULT_REPO", "")
        ref = os.environ.get("JARVIS_DEFAULT_REF", DEFAULT_REPO_REF)
        local = os.environ.get("JARVIS_DEFAULT_LOCAL")
        name = (_github_slug(url) or "default/repo").split("/")[-1]
        return RepoSpec(name=name, url=url, ref=ref, local=local, slug=_github_slug(url))
    pre = _env_prefix(repo)
    org = os.environ.get("JARVIS_GITHUB_ORG") or _default_github_org()
    url = os.environ.get(f"{pre}_REPO", f"https://github.com/{org}/{repo}.git" if org else "")
    ref = os.environ.get(f"{pre}_REF") or getattr(profile, "repo_ref", None) or DEFAULT_REPO_REF
    local = os.environ.get(f"{pre}_LOCAL")
    return RepoSpec(name=repo, url=url, ref=ref, local=local, slug=_github_slug(url))


# Convenience accessors for the default repo.
def default_repo_local() -> str | None:
    return resolve_repo().local


def default_repo_slug() -> str | None:
    return resolve_repo().slug


def pr_create_hint(profile: Profile | None = None) -> str:
    """The exact `gh pr create` command for operator notes — repo from the profile's RepoSpec,
    never hardcoded. Falls back to letting `gh` infer the repo from the clone origin."""
    slug = resolve_repo(profile).slug
    return f"gh pr create --repo {slug} --fill" if slug else "gh pr create --fill  # (clone origin)"


@dataclass
class SkillContext:
    skill_dir: Path
    system_prompt: str           # SKILL.md + companions concatenated for the agent
    checkout: Path


def ensure_repo_checkout(profile: Profile | None = None, dest: Path | None = None) -> Path:
    """Locate (or shallow-clone) the skill's target repo. Reads a local working copy when one is
    configured (``*_LOCAL``); otherwise clones the resolved ref to ``/work/<repo>``."""
    spec = resolve_repo(profile)
    if spec.local:
        return Path(spec.local).expanduser()
    dest = dest or Path("/work") / spec.name
    if not dest.exists():
        subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", spec.ref, spec.url, str(dest)],
            check=True,
        )
    return dest


def _mirror_cache_dir() -> Path:
    return Path(os.environ.get("JARVIS_REPO_CACHE") or Path.home() / ".cache" / "jarvis" / "repos")


def _cached_clone_source(spec) -> str | None:
    """A local bare mirror of the repo, refreshed best-effort on each use, so isolated clones are
    local-disk copies (seconds) instead of full network clones (a minute+ per skill switch — the
    dominant connect latency once Jarvis switches skills seamlessly mid-task). Returns the mirror
    path to clone from, or None when there's no remote / mirroring fails (callers then clone the
    remote directly, exactly as before)."""
    if not spec.url:
        return None
    try:
        base = _mirror_cache_dir()
        base.mkdir(parents=True, exist_ok=True)
        mirror = base / f"{spec.name}.git"
        if not mirror.exists():
            subprocess.run(["git", "clone", "--mirror", spec.url, str(mirror)],
                           check=True, timeout=300)
        else:
            # Refresh so new branches/commits are visible; a stale mirror (offline, slow network)
            # still beats a failed clone, so failure here is non-fatal. --git-dir (not -C):
            # `safe.bareRepository=explicit` git configs reject implicit bare-repo discovery.
            subprocess.run(["git", "--git-dir", str(mirror), "fetch", "--prune", "--quiet",
                            "origin"], check=False, timeout=60)
        return str(mirror)
    except Exception:  # noqa: BLE001 — cache is an optimization; fall back to the remote
        return None


def isolated_clone(profile: Profile | None = None, dest: Path | None = None) -> Path:
    """A fresh, throwaway clone for jobs that MUTATE the repo (add-*-source), so we never touch
    the user's working copy. Prefers the GitHub remote so `gh pr create` has a GitHub `origin`;
    falls back to a local clone (no PR push) when only a *_LOCAL copy is set.

    Clones from a local mirror cache when one is available (seconds instead of a full network
    clone), with `origin` re-pointed at the real remote so fetch/push/PR still hit GitHub.

    NOTE: a clone only contains *tracked* files. If `.claude/skills`, `CLAUDE.md`, or the
    read-only `data_debugging/` scripts are untracked in the target repo, commit them (or run
    with the repo's *_LOCAL) — see ARCHITECTURE.md §5.
    """
    spec = resolve_repo(profile)
    dest = dest or Path(tempfile.mkdtemp(prefix=f"{spec.name}-work-"))
    src = spec.url  # GitHub remote — required for opening a PR
    if not src and spec.local:
        src = f"file://{Path(spec.local).expanduser().resolve()}"
    mirror = _cached_clone_source(spec)
    if mirror:
        subprocess.run(["git", "clone", "--branch", spec.ref, mirror, str(dest)], check=True)
        # The work clone must talk to the REAL remote (fetch other branches, push, open PRs) —
        # never to the local mirror it was copied from.
        subprocess.run(["git", "-C", str(dest), "remote", "set-url", "origin", spec.url],
                       check=True)
    else:
        subprocess.run(["git", "clone", "--branch", spec.ref, src, str(dest)], check=True)
    return dest


def isolated_clone_on_branch(
    label: str, profile: Profile | None = None, dest: Path | None = None
) -> tuple[Path, str]:
    """A throwaway clone (see ``isolated_clone``) checked out onto a FRESH branch.

    Backs the operator's explicit "unlock writes" for any skill: create/modify/add lands on a
    new branch in a disposable clone, never the operator's working copy and never the base ref.
    Returns ``(clone_dir, branch_name)``. ``label`` (the skill name) is slugged into the branch.
    """
    dest = isolated_clone(profile, dest)
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "writes"
    branch = f"jarvis/{slug}/{time.strftime('%Y%m%d-%H%M%S')}"
    subprocess.run(["git", "-C", str(dest), "checkout", "-b", branch], check=True)
    return dest, branch


def load_skill(profile: Profile, checkout: Path) -> SkillContext:
    skill_dir = checkout / SKILLS_SUBDIR / profile.name
    parts = [(skill_dir / "SKILL.md").read_text()]
    # Companion files referenced by the skill (CATALOGUE.md, RECIPES.md, CLAUDE.md, ...).
    for name in profile.companions:
        for candidate in (skill_dir / name, checkout / name):
            if candidate.exists():
                parts.append(f"\n\n# === {name} ===\n{candidate.read_text()}")
                break
    return SkillContext(skill_dir=skill_dir, system_prompt="\n".join(parts), checkout=checkout)
