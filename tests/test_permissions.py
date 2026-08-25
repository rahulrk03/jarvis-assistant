"""Unit tests for the pure write-gate decision logic (no SDK needed).

Run: `python -m tests.test_permissions`  or  `pytest`.
"""
from __future__ import annotations

from pathlib import Path

from runner.permissions import evaluate
from runner.profiles import Profile, get_profile

CHECKOUT = Path("/work/my-service")
# Synthetic DB-skill profiles — the generic registry ships no DB skills, but the gated-DB layer
# stays supported for user-added ones, so the full gate matrix keeps its coverage here.
DEBUG = Profile(name="db-debug", db_target="prod-replica", db_writes="deny",
                require_replica_guard=True)
DEMO = Profile(name="db-demo-seed", db_target="demo", db_writes="gated-apply",
               require_demo_host_guard=True, backup_required=True)
ADD = Profile(name="codegen-pr", repo_write=True, allow_git=True, allow_gh_pr=True)
SAVE = Profile(name="save-script", repo_write=True, allow_git=True, allow_gh_pr=True)

MAP = Profile(name="db-map", db_target="prod-replica", db_writes="deny",
              require_replica_guard=True)
MAC = get_profile("mac-control")
ASSIST = get_profile("assistant")

# (profile, mode, tool, input, expect_allow, label) — writes locked (the default gate).
CASES = [
    (DEBUG, "propose", "Write", {"file_path": "/x"}, False, "debug cannot write files"),
    (DEBUG, "propose", "Bash", {"command": "python backfill_x.py --apply"}, False, "debug blocks --apply"),
    (DEBUG, "propose", "Bash", {"command": "./.venv/bin/python reprocess_y.py"}, False, "debug blocks writer script"),
    (DEBUG, "propose", "Bash", {"command": "psql -c 'UPDATE t SET a=1'"}, False, "debug blocks write SQL"),
    (DEBUG, "propose", "Bash", {"command": "./.venv/bin/python recon_x.py"}, True, "debug allows recon_"),
    (DEBUG, "propose", "Bash", {"command": "psql -c 'SELECT count(*) FROM t'"}, True, "debug allows SELECT"),
    (DEBUG, "propose", "Bash", {"command": "psql -c 'MERGE INTO t USING s ON true'"}, False, "debug blocks MERGE"),
    (DEBUG, "propose", "Bash", {"command": "psql -c 'REFRESH MATERIALIZED VIEW mv'"}, False, "debug blocks matview refresh"),
    (DEBUG, "propose", "Bash", {"command": "psql -c \"COPY t FROM '/tmp/x.csv'\""}, False, "debug blocks COPY"),
    (DEBUG, "propose", "Bash", {"command": "python backfill_x.py --apply=now"}, False, "debug blocks --apply=…"),
    (DEBUG, "propose", "NotebookEdit", {"notebook_path": "/x.ipynb"}, False, "debug cannot NotebookEdit"),
    (ADD, "propose", "NotebookEdit", {"notebook_path": "/work/my-service/n.ipynb"}, True, "add notebook edit in checkout"),
    (ADD, "propose", "NotebookEdit", {"notebook_path": "/etc/n.ipynb"}, False, "add notebook edit outside checkout"),
    (ADD, "propose", "Write", {}, False, "write with no path is denied"),
    (DEBUG, "propose", "Read", {"file_path": "/anything"}, True, "debug allows Read"),
    (DEBUG, "propose", "Bash", {"command": "gh pr create"}, False, "debug cannot open PRs"),
    (DEBUG, "propose", "Bash", {"command": "cat > recon_new.py <<EOF\nx\nEOF"}, False, "debug cannot write a .py script"),
    (DEBUG, "propose", "Bash", {"command": "echo x | tee data_debugging/probe.sql"}, False, "debug cannot tee a .sql script"),
    (DEBUG, "propose", "Bash", {"command": "python -c \"open('h.py','w').write(1)\""}, False, "debug cannot open() a .py for write"),
    (DEBUG, "propose", "Bash", {"command": "./.venv/bin/python recon_x.py > out.parquet"}, True, "debug may write a .parquet cache"),
    (DEBUG, "propose", "Bash", {"command": "../.venv/bin/python - <<PY\nprint(1)\nPY"}, True, "debug may run inline heredoc code"),
    (ADD, "propose", "Write", {"file_path": "/work/my-service/foo.py"}, True, "add writes inside checkout"),
    (ADD, "propose", "Write", {"file_path": "/etc/passwd"}, False, "add cannot write outside checkout"),
    (ADD, "propose", "Bash", {"command": "gh pr create --fill"}, True, "add may open PRs"),
    (ADD, "propose", "Bash", {"command": "git push -u origin agent/add-source/x"}, True, "add may push"),
    (ADD, "propose", "Bash", {"command": "sam validate"}, True, "add may sam validate"),
    (ADD, "propose", "Write", {"file_path": "/work/my-service/config/x.json"}, True, "add writes config"),
    # mac-control: safe automation runs; destructive system commands are denied (until /unlock).
    (MAC, "propose", "Bash", {"command": "osascript -e 'tell application \"Music\" to play'"}, True, "mac allows osascript app control"),
    (MAC, "propose", "Bash", {"command": "open -a Safari https://example.com"}, True, "mac allows open"),
    (MAC, "propose", "Bash", {"command": "shortcuts run \"Focus\""}, True, "mac allows shortcuts run"),
    (MAC, "propose", "Bash", {"command": "rm -rf ~/Documents/x"}, False, "mac blocks rm -rf"),
    (MAC, "propose", "Bash", {"command": "sudo reboot"}, False, "mac blocks sudo/reboot"),
    (MAC, "propose", "Bash", {"command": "shutdown -h now"}, False, "mac blocks shutdown"),
    (MAC, "propose", "Bash", {"command": "killall Finder"}, False, "mac blocks killall"),
    (MAC, "propose", "Bash", {"command": "diskutil eraseDisk JHFS+ X disk2"}, False, "mac blocks diskutil erase"),
    # the destructive guard is a net for any skill, e.g. the assistant
    (ASSIST, "propose", "Bash", {"command": "rm -rf /Users/alex"}, False, "assistant blocked from rm -rf"),
    (DEMO, "propose", "Bash", {"command": "python seed.py --apply"}, False, "demo propose blocks --apply"),
    (DEMO, "propose", "Write", {"file_path": "/work/my-service/x"}, False, "demo cannot write files"),
    (DEMO, "apply", "Bash", {"command": "python seed.py --apply"}, True, "demo apply permits --apply"),
    (DEMO, "apply", "Bash", {"command": "./.venv/bin/python backfill_membership_flags.py --apply"}, True, "demo apply permits writer"),
    (SAVE, "propose", "Write", {"file_path": "/work/my-service/data_debugging/recon_x.py"}, True, "save writes a script in the clone"),
    (SAVE, "propose", "Write", {"file_path": "/etc/passwd"}, False, "save cannot write outside the clone"),
    (SAVE, "propose", "Bash", {"command": "gh pr create --fill"}, True, "save may open a PR"),
]

# Operator explicitly unlocked writes (chat /unlock, web unlock flag). Any skill may now
# create/modify/add files and run DB writes — still path-confined; PRs still gated by allow_gh_pr.
UNLOCKED_CASES = [
    (DEBUG, "propose", "Write", {"file_path": "/work/my-service/x.py"}, True, "unlocked: debug may write in clone"),
    (DEBUG, "propose", "Write", {"file_path": "/etc/passwd"}, False, "unlocked: still confined to clone"),
    (DEBUG, "propose", "Bash", {"command": "cat > recon_new.py <<EOF\nx\nEOF"}, True, "unlocked: debug may author a script"),
    (DEBUG, "propose", "Bash", {"command": "psql -c 'UPDATE t SET a=1'"}, True, "unlocked: debug may write SQL"),
    (DEBUG, "propose", "Bash", {"command": "python backfill_x.py --apply"}, True, "unlocked: debug may run writer"),
    (DEBUG, "propose", "Bash", {"command": "gh pr create"}, False, "unlocked: PRs still gated by allow_gh_pr"),
    (MAP, "propose", "Write", {"file_path": "/work/my-service/m.json"}, True, "unlocked: map may write in clone"),
    (DEMO, "propose", "Bash", {"command": "python seed.py --apply"}, True, "unlocked: demo may apply"),
    (MAC, "propose", "Bash", {"command": "rm -rf ~/tmp/scratch"}, True, "unlocked: mac may run destructive"),
]


def run() -> None:
    failures = 0
    checks = ([(c, False) for c in CASES] + [(c, True) for c in UNLOCKED_CASES])
    for (profile, mode, tool, inp, expect, label), unlocked in checks:
        allow, reason = evaluate(profile, CHECKOUT, mode, tool, inp, writes_unlocked=unlocked)
        ok = allow == expect
        print(f"[{'PASS' if ok else 'FAIL'}] {label}  (allow={allow}{' :: ' + reason if reason else ''})")
        failures += not ok
    if failures:
        raise SystemExit(f"{failures} permission-gate test(s) failed")
    print(f"\nall {len(CASES) + len(UNLOCKED_CASES)} permission-gate tests passed")


def test_permissions():  # pytest entry
    run()


# --- host guard (#1): refuse the socket to a host other than the profile's pinned one ----------

REPLICA = "prod-replica.abc123.rds.amazonaws.com"
DEMO_HOST = "demo.def456.rds.amazonaws.com"


def _ev(profile, tool, inp, *, mode="propose", expected_host=None, policy=None, unlocked=False):
    return evaluate(profile, CHECKOUT, mode, tool, inp,
                    writes_unlocked=unlocked, expected_host=expected_host, policy=policy)


def test_host_guard_blocks_wrong_host():
    allow, reason = _ev(DEBUG, "Bash",
                        {"command": f"psql -h evil.example.com -c 'SELECT 1'"},
                        expected_host=REPLICA)
    assert not allow and "host guard" in reason


def test_host_guard_allows_expected_host():
    allow, _ = _ev(DEBUG, "Bash",
                   {"command": f"psql -h {REPLICA} -c 'SELECT 1'"}, expected_host=REPLICA)
    assert allow


def test_host_guard_allows_implicit_host():
    # No explicit host literal → relies on the pinned PGHOST; nothing to block.
    allow, _ = _ev(DEBUG, "Bash", {"command": "psql -c 'SELECT 1'"}, expected_host=REPLICA)
    assert allow


def test_host_guard_ignores_non_db_dash_h():
    # `grep -h` must not be mistaken for a connection host (no DB connection in the command).
    allow, _ = _ev(DEBUG, "Bash", {"command": "grep -h foo data.txt"}, expected_host=REPLICA)
    assert allow


def test_host_guard_catches_host_kwarg():
    allow, reason = _ev(DEMO, "Bash",
                        {"command": "python -c \"import psycopg2; psycopg2.connect(host='prod.rds')\""},
                        mode="apply", expected_host=DEMO_HOST)
    assert not allow and "host guard" in reason


def test_host_guard_holds_even_when_unlocked():
    allow, reason = _ev(DEBUG, "Bash",
                        {"command": "psql -h other.rds -c 'SELECT 1'"},
                        expected_host=REPLICA, unlocked=True)
    assert not allow and "host guard" in reason


def test_host_guard_fails_closed_when_unconfigured():
    # Deployment hasn't pinned a host → an EXPLICIT-host connection can't be verified, so it is
    # refused (fail closed) — an unconfigured box must not become a connect-anywhere box.
    allow, reason = _ev(DEBUG, "Bash", {"command": "psql -h anything -c 'SELECT 1'"}, expected_host=None)
    assert not allow and "host guard" in reason
    # A host-less command names no target to verify — still allowed (resolves via the run env).
    allow, _ = _ev(DEBUG, "Bash", {"command": "psql -c 'SELECT 1'"}, expected_host=None)
    assert allow


def test_host_guard_catches_connection_url():
    # A libpq URL names its host with no -h/host= token — it must not slip past the guard.
    allow, reason = _ev(DEBUG, "Bash",
                        {"command": 'psql "postgresql://u:p@evil.rds:5432/db" -c "SELECT 1"'},
                        expected_host=REPLICA)
    assert not allow and "evil.rds" in reason
    # The pinned host via URL is fine.
    allow, _ = _ev(DEBUG, "Bash",
                   {"command": f'psql "postgresql://u:p@{REPLICA}/db" -c "SELECT 1"'},
                   expected_host=REPLICA)
    assert allow


# --- autonomy overlay (#2): a standing TRUSTED+ demo-write rule promotes a gated demo write -----

TRUSTED_DEMO = [{"action_class": "demo_write", "target": "demo", "level": "TRUSTED"}]


def test_autonomy_promotes_gated_demo_write():
    cmd = {"command": "python seed.py --apply"}
    # Without a standing rule the propose-mode demo write stays denied (today's behaviour).
    assert _ev(DEMO, "Bash", cmd)[0] is False
    # A TRUSTED demo_write rule promotes it to allow — the scoped replacement for /unlock.
    assert _ev(DEMO, "Bash", cmd, policy=TRUSTED_DEMO)[0] is True


def test_autonomy_never_promotes_prod_write():
    # The same rule shape can't lift a prod-replica write — bounded to demo, prod stays gated.
    prod_rule = [{"action_class": "demo_write", "target": "demo", "level": "AUTONOMOUS"},
                 {"action_class": "prod_write", "target": "prod-replica", "level": "AUTONOMOUS"}]
    allow, _ = _ev(DEBUG, "Bash", {"command": "python backfill_x.py --apply"}, policy=prod_rule)
    assert allow is False


def test_autonomy_does_not_touch_reads():
    # A demo-write grant doesn't change read behaviour (a SELECT was already allowed).
    assert _ev(DEMO, "Bash", {"command": "psql -c 'SELECT 1'"}, policy=TRUSTED_DEMO)[0] is True


if __name__ == "__main__":
    run()
