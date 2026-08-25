"""Usage-limit awareness — a rate-limited night defers, it doesn't fail.

When the subscription window is exhausted, the CLI ends runs with a distinctive line
("You've hit your session limit · resets 3:20am (Asia/Calcutta)") and $0 cost. Before
this module the scheduler marked such tasks *errored* — a whole night's queue died the
moment the window closed, and the morning brief read like a failure instead of a delay.

Now: ``is_limit_hit()`` recognizes the phrasing, ``defer_until()`` parses the advertised
reset time (local clock, am/pm or 24h) into an epoch a few minutes past the reset — and
the scheduler re-queues the task there instead of erroring. Unparseable reset → a
45-minute retry backstop. Pure functions, no I/O.
"""
from __future__ import annotations

import re
import time

# "hit your session limit", "hit your usage limit", "hit the weekly limit", … The qualifier
# is REQUIRED — a bare "hit the limit" appears in ordinary agent prose ("we hit the limit of
# 400 tasks") and must never trigger a defer.
LIMIT_RE = re.compile(
    r"\bhit\s+(?:your|the)\s+(?:session|usage|weekly|5-hour|5 hour)\s+limit\b", re.I)
# "resets 3:20am", "resets at 15:20", "resets 3am" — the timezone tail is display-only
# (the CLI prints the reset in the machine's local clock).
RESET_RE = re.compile(r"\bresets?\s*(?:at\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)

BUFFER_SECS = 5 * 60          # start a bit after the advertised reset, not on the second
FALLBACK_DEFER_SECS = 45 * 60  # phrase present but time unparseable → retry in a while
TAIL_CHARS = 400              # the CLI's limit line TERMINATES the output — only the tail counts
MAX_DEFERS = 3                # a task deferred this many times errors out instead of looping


def is_limit_hit(text: str, cost: float | None = None) -> bool:
    """True only for a genuine rate-limited run: the phrase must sit in the output's TAIL
    (the CLI's limit message ends the run — mid-answer prose quoting limits doesn't), and a
    run that actually SPENT money completed real work regardless of what its text says."""
    if isinstance(cost, (int, float)) and cost > 0.001:
        return False
    return bool(LIMIT_RE.search((text or "")[-TAIL_CHARS:]))


def parse_reset_epoch(text: str, now: float) -> float | None:
    """The epoch of the advertised reset (local clock), or None when no time is stated.
    A stated time already behind the clock means tomorrow's occurrence."""
    m = RESET_RE.search(text or "")
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").lower()
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    lt = time.localtime(now)
    candidate = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, minute, 0,
                             0, 0, -1))
    if candidate <= now:
        candidate += 86400.0
    return candidate


def defer_until(text: str, now: float | None = None) -> float:
    """When to re-run a limit-hit task: shortly after the advertised reset, or the
    fallback backoff when the message names no time."""
    now = time.time() if now is None else now
    reset = parse_reset_epoch(text, now)
    return (reset + BUFFER_SECS) if reset else (now + FALLBACK_DEFER_SECS)
