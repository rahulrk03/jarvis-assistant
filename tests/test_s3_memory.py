"""S3 durable-memory sync-command construction + graceful absence."""
import shutil

from runner import s3_memory as S


def test_no_bucket_means_no_sync(monkeypatch):
    monkeypatch.delenv("JARVIS_MEMORY_BUCKET", raising=False)
    assert S.sync_cmd("pull") is None
    assert S.pull() is False and S.push() is False


def test_pull_and_push_commands(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_MEMORY_BUCKET", "my-bucket")
    monkeypatch.setattr(S, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(S.shutil, "which", lambda _: "/usr/bin/aws")  # pretend aws CLI is present
    pull = S.sync_cmd("pull")
    push = S.sync_cmd("push")
    assert pull == ["aws", "s3", "sync", "s3://my-bucket/jarvis-memory", str(tmp_path)]
    assert push == ["aws", "s3", "sync", str(tmp_path), "s3://my-bucket/jarvis-memory"]


def test_no_aws_cli_means_no_sync(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_MEMORY_BUCKET", "b")
    monkeypatch.setattr(S.shutil, "which", lambda _: None)
    assert S.sync_cmd("pull") is None


def test_unknown_direction(monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_BUCKET", "b")
    monkeypatch.setattr(S.shutil, "which", lambda _: "/usr/bin/aws")
    assert S.sync_cmd("sideways") is None


# keep `shutil` import meaningful for linters
_ = shutil
