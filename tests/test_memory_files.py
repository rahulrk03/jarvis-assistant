"""Memory file list/read/write + path-confinement (no directory escape)."""
import pytest

from runner import memory_files as mf


@pytest.fixture
def mem(tmp_path, monkeypatch):
    monkeypatch.setattr(mf, "MEMORY_DIR", tmp_path)
    return tmp_path


def test_write_then_read(mem):
    stat = mf.write_file("note.md", "# hello")
    assert stat["name"] == "note.md" and stat["bytes"] == len("# hello")
    assert mf.read_file("note.md") == "# hello"


def test_list_sorted_newest_first(mem):
    (mem / "a.md").write_text("a")
    (mem / "b.md").write_text("b")
    import os, time
    os.utime(mem / "a.md", (1000, 1000))
    os.utime(mem / "b.md", (2000, 2000))
    names = [f["name"] for f in mf.list_files()]
    assert names == ["b.md", "a.md"]


@pytest.mark.parametrize("bad", [
    "../escape.md", "..%2f.md", "/etc/passwd", "sub/dir.md", "note.txt", ".hidden.md",
    "note.md.exe", "", "a/../b.md",
])
def test_invalid_names_rejected(mem, bad):
    with pytest.raises(mf.MemoryError):
        mf.read_file(bad)
    with pytest.raises(mf.MemoryError):
        mf.write_file(bad, "x")


def test_cannot_escape_directory(mem, tmp_path):
    # Even a crafted name must never write outside MEMORY_DIR.
    outside = tmp_path.parent / "outside.md"
    with pytest.raises(mf.MemoryError):
        mf.write_file("../outside.md", "pwned")
    assert not outside.exists()


def test_read_missing_raises(mem):
    with pytest.raises(mf.MemoryError):
        mf.read_file("nope.md")


def test_oversized_write_rejected(mem, monkeypatch):
    monkeypatch.setattr(mf, "MAX_BYTES", 10)
    with pytest.raises(mf.MemoryError):
        mf.write_file("big.md", "x" * 50)
