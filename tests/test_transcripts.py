"""Conversation transcript persistence: append, list, read, id sanitization, crash-safety."""
import pytest

from runner import transcripts as T


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKSPACE", str(tmp_path))
    return tmp_path


def test_append_and_read(ws):
    T.append_turn("s1", prompt="hello", response="hi there", cost=0.01, now=100.0)
    T.append_turn("s1", prompt="again", response="ok", cost=0.02, now=200.0)
    doc = T.read_session("s1")
    assert doc["id"] == "s1" and len(doc["turns"]) == 2
    assert doc["turns"][0]["prompt"] == "hello" and doc["turns"][0]["response"] == "hi there"
    assert doc["started"] == 100.0 and doc["updated"] == 200.0


def test_list_sessions_newest_first_with_title(ws):
    T.append_turn("a", prompt="first A prompt", response="x", cost=0, now=100.0)
    T.append_turn("b", prompt="first B prompt", response="y", cost=0, now=200.0)
    sess = T.list_sessions()
    assert [s["id"] for s in sess] == ["b", "a"]
    assert sess[0]["title"] == "first B prompt" and sess[0]["turns"] == 1


def test_title_skips_machine_prompts(ws):
    # A session that opens with a machine preamble titles itself from the first HUMAN
    # prompt — "[Resuming an earlier…" made the history list unreadable.
    T.append_turn("m", prompt="[Resuming an earlier conversation]\ncontext…", response="ok",
                  cost=0, now=100.0)
    T.append_turn("m", prompt="fix the upstream rate limiter", response="done", cost=0, now=200.0)
    (sess,) = T.list_sessions()
    assert sess["title"] == "fix the upstream rate limiter"
    # All-machine session still gets a title (falls back to the first turn).
    T.append_turn("n", prompt="NIGHT-SHIFT: assess repos", response="ok", cost=0, now=300.0)
    titles = {s["id"]: s["title"] for s in T.list_sessions()}
    assert titles["n"].startswith("NIGHT-SHIFT")


def test_id_is_sanitized(ws):
    T.append_turn("../../etc/passwd", prompt="p", response="r", cost=0, now=1.0)
    # No traversal: the only file created is directly inside the sessions dir.
    sessions_dir = (ws / "sessions").resolve()
    files = list(sessions_dir.glob("*.json"))
    assert len(files) == 1
    assert files[0].resolve().parent == sessions_dir       # never escapes
    assert "/" not in files[0].name and "\\" not in files[0].name


def test_response_capped(ws):
    T.append_turn("s", prompt="p", response="x" * 50000, cost=0, now=1.0)
    assert len(T.read_session("s")["turns"][0]["response"]) == T.RESPONSE_CAP


def test_read_missing_is_none(ws):
    assert T.read_session("nope") is None
    assert T.list_sessions() == []


def test_append_never_raises(tmp_path, monkeypatch):
    blocker = tmp_path / "f"
    blocker.write_text("x")
    monkeypatch.setenv("JARVIS_WORKSPACE", str(blocker))  # workspace path is a file → writes fail
    T.append_turn("s", prompt="p", response="r", cost=0, now=1.0)  # must not raise


# --- session resume preamble ------------------------------------------------------------------

def test_resume_preamble_builds_context(ws):
    T.append_turn("s1", prompt="debug the AcmeCo gap", response="found it in IR layer", cost=0.1, now=100.0)
    T.append_turn("s1", prompt="why", response="batch timing", cost=0.1, now=200.0)
    pre = T.resume_preamble(T.read_session("s1"))
    assert "Resuming" in pre and "AcmeCo" in pre and "IR layer" in pre
    assert pre.endswith("\n\n")  # ready to prepend to the next message


def test_resume_preamble_caps_turns(ws):
    for i in range(10):
        T.append_turn("s2", prompt=f"q{i}", response=f"a{i}", cost=0, now=100.0 + i)
    pre = T.resume_preamble(T.read_session("s2"), max_turns=3)
    assert "q9" in pre and "q0" not in pre   # only the last 3 turns


def test_resume_preamble_empty_for_no_turns(ws):
    assert T.resume_preamble(None) == ""
    assert T.resume_preamble({"turns": []}) == ""
