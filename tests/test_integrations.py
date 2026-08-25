"""Parsing logic for the external-awareness integrations (perimeter + calendar)."""
import json

from runner import integrations as I


def _line(status, ip, ts):
    return json.dumps({"status": status, "ts": ts, "request": {"remote_ip": ip}})


def test_intruder_counts_recent_401s():
    now = 1000.0
    lines = [_line(401, "1.2.3.4", now - 10) for _ in range(4)] + [_line(200, "1.2.3.4", now - 5)]
    alerts = I.parse_intruders(lines, now=now, window_s=900, threshold=3)
    assert alerts == [{"ip": "1.2.3.4", "count": 4}]


def test_intruder_ignores_old_and_below_threshold():
    now = 1000.0
    lines = [_line(401, "9.9.9.9", now - 99999)] + [_line(403, "5.5.5.5", now - 5)]  # old + single
    assert I.parse_intruders(lines, now=now) == []


def test_intruder_skips_malformed_lines():
    now = 1000.0
    lines = ["not json", "", _line(401, "2.2.2.2", now)] * 3
    out = I.parse_intruders(lines, now=now, threshold=3)
    assert out == [{"ip": "2.2.2.2", "count": 3}]


ICAL = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:client demo
DTSTART:20240104T140000Z
END:VEVENT
BEGIN:VEVENT
SUMMARY:Far future thing
DTSTART:20250101T090000Z
END:VEVENT
END:VCALENDAR"""


def test_calendar_returns_events_within_window():
    # now = 2024-01-01 00:00 UTC; demo is 3 days out, the other is a year out.
    now = 1_704_067_200.0
    events = I.parse_events(ICAL, now=now, days=7)
    assert len(events) == 1
    assert events[0]["summary"] == "client demo"
    assert 2.5 < events[0]["in_days"] < 4


def test_calendar_empty_for_no_events():
    assert I.parse_events("BEGIN:VCALENDAR\nEND:VCALENDAR", now=0.0) == []


def test_pr_nudges_flags_beyond_cadence():
    prs = [{"title": "A", "age_days": 1, "url": "u1"},
           {"title": "B", "age_days": 2, "url": "u2"},
           {"title": "C", "age_days": 9, "url": "u3"}]
    out = I.pr_nudges(prs, stale_days=3)
    titles = {n["title"] for n in out}
    assert titles == {"C"}                    # median ~2d, only C (9d) is past both thresholds


def test_pr_nudges_empty_without_prs():
    assert I.pr_nudges([]) == []
