"""A/B arm memory: the loop that stops 'try a different approach' repeating the same arm."""
from runner import approaches

PROMPT = "debug the AcmeCo ingest gap for last weekend"


def test_record_and_tried_roundtrip(tmp_path):
    assert approaches.tried(tmp_path, "debug", PROMPT) == []
    approaches.record(tmp_path, "debug", PROMPT, "reprocess the IR batch", ok=False, now=1.0)
    approaches.record(tmp_path, "debug", PROMPT, "rebuild the matview instead", ok=True, now=2.0)
    arms = approaches.tried(tmp_path, "debug", PROMPT)
    assert [a["approach"] for a in arms] == ["reprocess the IR batch", "rebuild the matview instead"]
    assert [a["ok"] for a in arms] == [False, True]
    # A same-shape prompt (client names / dates are masked by normalization) hits the same key.
    assert approaches.tried(tmp_path, "debug", "debug the Globex ingest gap for last weekend")
    # A different skill does not.
    assert approaches.tried(tmp_path, "assistant", PROMPT) == []


def test_ledger_caps_per_key(tmp_path):
    for i in range(approaches.MAX_PER_KEY + 3):
        approaches.record(tmp_path, "s", PROMPT, f"arm {i}", ok=False, now=float(i))
    arms = approaches.tried(tmp_path, "s", PROMPT)
    assert len(arms) == approaches.MAX_PER_KEY
    assert arms[-1]["approach"] == f"arm {approaches.MAX_PER_KEY + 2}"


def test_extract_approach_takes_the_last_line():
    text = ("Findings...\nAPPROACH: reprocess the IR batch\nMore text after a "
            "capability hop.\nAPPROACH: rebuild the matview from scratch\n")
    assert approaches.extract_approach(text) == "rebuild the matview from scratch"
    assert approaches.extract_approach("no line here") is None
    assert approaches.extract_approach("APPROACH: x") is None  # too short to be a real arm


def test_note_lines_marks_failures(tmp_path):
    approaches.record(tmp_path, "s", PROMPT, "patch the rows", ok=False, now=1.0)
    approaches.record(tmp_path, "s", PROMPT, "full rebuild", ok=True, now=2.0)
    note = approaches.note_lines(approaches.tried(tmp_path, "s", PROMPT))
    assert "1. FAILED: patch the rows" in note
    assert "2. worked: full rebuild" in note
    assert "Do NOT repeat a FAILED approach" in note
    assert approaches.note_lines([]) == ""
