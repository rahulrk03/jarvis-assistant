"""Tests for the skill-doc drift guard (runner/skill_doc_check.py)."""
from pathlib import Path

from runner.skill_doc_check import check_skill_docs, _candidate_refs


def _write(p: Path, text: str = "x") -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_flags_missing_and_passes_existing(tmp_path: Path):
    repo = tmp_path / "repo"
    # Existing files the doc may reference.
    _write(repo / "data_debugging" / "helpers.py")
    _write(repo / "data_debugging" / "recon_shopify.py")
    _write(repo / "discover_x" / "config" / "globex-config.json")

    doc = repo / "SKILL.md"
    _write(doc, (
        "Use `data_debugging/helpers.py` and the bare `recon_shopify.py`.\n"
        "Read `discover_x/config/globex-config.json`.\n"
        "Cached defs live in `data_debugging/reporting_views/*.sql`.\n"  # dir missing → drift
        "See `data_debugging/gone.py` for details.\n"                    # missing → drift
    ))

    findings = check_skill_docs([doc], repo)
    refs = {f["ref"] for f in findings}
    assert refs == {"data_debugging/reporting_views/*.sql", "data_debugging/gone.py"}


def test_glob_passes_when_dir_has_a_match(tmp_path: Path):
    repo = tmp_path / "repo"
    _write(repo / "views" / "a.sql")
    doc = repo / "SKILL.md"
    _write(doc, "defs in `views/*.sql`.")
    assert check_skill_docs([doc], repo) == []


def test_ignores_placeholders_urls_and_non_files():
    text = (
        "config `{client_id}-{source}-config.json` is per-client.\n"
        "backups named `*_backup_<ts>.json`; notes at `notes/jira/<ticket-key>.md`.\n"
        "set `cur.execute(\"SET statement_timeout='300s'\")`.\n"
        "query `information_schema.columns` and `pg_matviews`.\n"
        "docs at `https://example.com/x.json`.\n"
        "tables `sales_*` and `ref_event` are fine.\n"
    )
    # None of these are checkable file references → no candidates extracted.
    assert _candidate_refs(text) == set()


def test_bare_script_name_resolves_anywhere(tmp_path: Path):
    repo = tmp_path / "repo"
    _write(repo / "data_debugging" / "verify_report_765.py")
    doc = repo / "SKILL.md"
    _write(doc, "run `verify_report_765.py` (dry-run).")
    assert check_skill_docs([doc], repo) == []


def test_skip_dirs_not_searched_for_bare_names(tmp_path: Path):
    repo = tmp_path / "repo"
    # A same-named file only inside a skipped dir must NOT count as resolved.
    _write(repo / ".venv" / "lib" / "ghost.py")
    doc = repo / "SKILL.md"
    _write(doc, "run `ghost.py`.")
    assert {f["ref"] for f in check_skill_docs([doc], repo)} == {"ghost.py"}
