"""External awareness integrations — CloudWatch, perimeter (Caddy logs), and calendar.

Each is **best-effort and graceful**: with no service/config present it returns ``[]`` so the morning
briefing simply omits it (mirrors ``_gh_open_prs``). Config is via env vars so nothing is hard-coded:

  JARVIS_CLOUDWATCH_LAMBDAS   comma-separated Lambda names to watch (needs boto3 + AWS creds)
  JARVIS_CADDY_LOG            path to Caddy's JSON access log (for the intruder check)
  JARVIS_ICAL_FILE            path to an .ics file  (calendar awareness)
  JARVIS_ICAL_URL             OR a URL to fetch the .ics from

The parsing/threshold logic is pure and unit-tested; the network/AWS calls are wrapped so a missing
dependency or permission can never break a request.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

log = logging.getLogger("jarvis.bridge")


# --- perimeter / intruder alert (Caddy access log) -------------------------------------------

def parse_intruders(lines: list[str], *, now: float, window_s: float = 900,
                    threshold: int = 3) -> list[dict]:
    """Count recent auth failures (401/403) by client IP in a Caddy JSON access log; return IPs at
    or above ``threshold`` within the window. Pure — feed it the log lines."""
    counts: dict[str, int] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("status") not in (401, 403):
            continue
        ts = ev.get("ts")
        if isinstance(ts, (int, float)) and now - ts > window_s:
            continue
        req = ev.get("request") or {}
        ip = req.get("remote_ip") or req.get("remote_addr") or req.get("client_ip") or "unknown"
        ip = str(ip).split(":")[0]
        counts[ip] = counts.get(ip, 0) + 1
    return [{"ip": ip, "count": n} for ip, n in counts.items() if n >= threshold]


def intruder_alerts(now: float | None = None) -> list[dict]:
    path = os.environ.get("JARVIS_CADDY_LOG")
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            lines = fh.readlines()[-5000:]
    except OSError:
        return []
    return parse_intruders(lines, now=time.time() if now is None else now)


# --- calendar awareness (iCal) ---------------------------------------------------------------

def _ical_dt(value: str) -> float | None:
    """Parse an iCal DTSTART value (date or datetime) to an epoch, or None. ``Z`` means UTC."""
    import calendar
    v = value.split(":")[-1].strip()
    # UTC-suffixed datetimes use timegm (UTC); naive ones fall back to local time.
    for fmt, utc in (("%Y%m%dT%H%M%SZ", True), ("%Y%m%dT%H%M%S", False), ("%Y%m%d", True)):
        try:
            tm = time.strptime(v, fmt)
            return float(calendar.timegm(tm)) if utc else time.mktime(tm)
        except ValueError:
            continue
    return None


def parse_events(ical_text: str, *, now: float, days: float = 7.0) -> list[dict]:
    """Extract {summary, ts, in_days} for VEVENTs starting within the next ``days``. Pure."""
    out: list[dict] = []
    for block in re.split(r"BEGIN:VEVENT", ical_text or "")[1:]:
        block = block.split("END:VEVENT")[0]
        sm = re.search(r"^SUMMARY[^:]*:(.+)$", block, re.MULTILINE)
        dm = re.search(r"^DTSTART[^:]*:(.+)$", block, re.MULTILINE)
        if not sm or not dm:
            continue
        ts = _ical_dt(dm.group(1))
        if ts is None:
            continue
        delta_days = (ts - now) / 86400.0
        if 0 <= delta_days <= days:
            out.append({"summary": sm.group(1).strip()[:80], "ts": round(ts, 0),
                        "in_days": round(delta_days, 1)})
    out.sort(key=lambda e: e["ts"])
    return out


def upcoming_events(now: float | None = None, days: float = 7.0) -> list[dict]:
    text = None
    f = os.environ.get("JARVIS_ICAL_FILE")
    if f and os.path.exists(f):
        try:
            text = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            text = None
    elif os.environ.get("JARVIS_ICAL_URL"):
        try:
            import urllib.request
            with urllib.request.urlopen(os.environ["JARVIS_ICAL_URL"], timeout=6) as r:  # noqa: S310
                text = r.read().decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            text = None
    if not text:
        return []
    return parse_events(text, now=time.time() if now is None else now, days=days)


# --- GitHub intelligence (PR review cadence) -------------------------------------------------

def pr_nudges(prs: list[dict], *, stale_days: float = 3.0) -> list[dict]:
    """Observe PR review cadence and flag the ones that have outrun it. ``prs`` are the
    ``{title, age_days, url}`` dicts the bridge already gathers from ``gh pr list``. A PR older than
    both ``stale_days`` and the *typical* age of the current open set is worth a nudge — JARVIS
    learns the cadence from the data on hand instead of a hardcoded number alone. Pure + testable."""
    ages = [float(p.get("age_days", 0)) for p in prs if isinstance(p.get("age_days"), (int, float))]
    if not ages:
        return []
    typical = sorted(ages)[len(ages) // 2]  # median age of the open set = the observed cadence
    threshold = max(stale_days, typical)
    out: list[dict] = []
    for p in prs:
        age = float(p.get("age_days", 0))
        if age > threshold:
            title = p.get("title", "untitled")
            out.append({"title": title, "age_days": age, "url": p.get("url"),
                        "text": f"PR “{title}” has been open {int(age)} days — past the usual "
                                f"review cadence (~{int(typical)}d). Shall I post a nudge?"})
    return out


# --- CloudWatch awareness (Lambda error rates) -----------------------------------------------

def cloudwatch_alerts(error_threshold: float = 0.05) -> list[dict]:
    """Flag watched Lambdas whose recent error rate exceeds ``error_threshold``. Needs boto3 + AWS
    creds (the instance IAM role). Returns [] if boto3/creds/config are absent (graceful)."""
    names = [n.strip() for n in os.environ.get("JARVIS_CLOUDWATCH_LAMBDAS", "").split(",") if n.strip()]
    if not names:
        return []
    try:
        import boto3  # type: ignore
        cw = boto3.client("cloudwatch")
    except Exception:  # noqa: BLE001 - boto3 missing / no region / no creds
        return []
    out: list[dict] = []
    end = time.time()
    for fn in names:
        try:
            def _sum(metric: str) -> float:
                r = cw.get_metric_statistics(
                    Namespace="AWS/Lambda", MetricName=metric,
                    Dimensions=[{"Name": "FunctionName", "Value": fn}],
                    StartTime=end - 3600, EndTime=end, Period=3600, Statistics=["Sum"])
                pts = r.get("Datapoints") or []
                return float(pts[0]["Sum"]) if pts else 0.0
            invocations = _sum("Invocations")
            errors = _sum("Errors")
            rate = (errors / invocations) if invocations else 0.0
            if rate > error_threshold and errors >= 1:
                out.append({"lambda": fn, "error_rate": round(rate, 3), "errors": int(errors)})
        except Exception as exc:  # noqa: BLE001
            log.warning("cloudwatch metric for %s failed: %s", fn, exc)
    return out
