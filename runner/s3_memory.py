"""Durable personal memory via S3 (single-user).

``memory/`` lives on the container FS today, so a rebuild wipes it. With ``JARVIS_MEMORY_BUCKET`` set,
this syncs ``memory/`` ↔ ``s3://<bucket>/jarvis-memory/`` using the AWS CLI (`aws s3 sync`, which the
deploy box has and the instance IAM role authorises): pull on boot, push after a memory change. No
DB, no per-user keying. Graceful — without the bucket or the `aws` CLI it's a silent no-op, so local
dev is unaffected.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess

from .skills_loader import MEMORY_DIR

log = logging.getLogger("jarvis.bridge")


def _prefix() -> str | None:
    bucket = os.environ.get("JARVIS_MEMORY_BUCKET")
    return f"s3://{bucket}/jarvis-memory" if bucket else None


def sync_cmd(direction: str) -> list[str] | None:
    """Build the `aws s3 sync` argv for "pull" (S3→local) or "push" (local→S3), or None if no bucket
    is configured or the AWS CLI isn't installed. Pure enough to unit-test."""
    prefix = _prefix()
    if not prefix or not shutil.which("aws"):
        return None
    local = str(MEMORY_DIR)
    if direction == "pull":
        return ["aws", "s3", "sync", prefix, local]
    if direction == "push":
        return ["aws", "s3", "sync", local, prefix]
    return None


def _run(direction: str) -> bool:
    cmd = sync_cmd(direction)
    if not cmd:
        return False
    try:
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            log.warning("s3 memory %s failed: %s", direction, (r.stderr or "")[:200])
            return False
        return True
    except Exception as exc:  # noqa: BLE001 - never break a request on a sync failure
        log.warning("s3 memory %s error: %s", direction, exc)
        return False


def pull() -> bool:
    """Pull memory from S3 to local (on boot). True if a sync ran."""
    return _run("pull")


def push() -> bool:
    """Push local memory to S3 (after a memory change). True if a sync ran."""
    return _run("push")
