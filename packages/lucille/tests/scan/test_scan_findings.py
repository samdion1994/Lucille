"""Lint findings and unused code in the scan database (``lucille.scan.findings``),
and ``lu metrics`` reading them (the Health panel: ``tests/workspace/floorplan/
test_floorplan_findings.py``)."""

from __future__ import annotations

import json
import ntpath
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lucille.scan import findings, measures, metrics_cli
from lucille.scan.api import metrics_main, scan_repository

from .test_scan_metrics import COPYBOOK, JOB, MAINPGM, SUBPGM

LONELY = SUBPGM.replace("SUBPGM", "LONELY")

#: A PROC member with no PROC statement: the scan adds one line before it.
PROC_MEMBER = """\
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=PROD.SCRATCH,DISP=(OLD,DELETE)
"""

SILENCED = MAINPGM.replace(
    "       ORPHAN-PARA.\n",
    "      *> cobol-lint: disable-next-line=dead-code\n       ORPHAN-PARA.\n",
)


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "copy/CUSTREC.cpy", COPYBOOK)
    _write(root, "copy/NOBODY.cpy", COPYBOOK.replace("CUST", "NOB"))
    _write(root, "src/MAINPGM.cbl", MAINPGM)
    _write(root, "src/SUBPGM.cbl", SUBPGM)
    _write(root, "src/LONELY.cbl", LONELY)
    _write(root, "jcl/JOB1.jcl", JOB)
    _write(root, "proclib/SCRATCH.prc", PROC_MEMBER)
    return root


@pytest.fixture
def db(repo: Path, tmp_path: Path) -> Path:
    path = tmp_path / "scan.db"
    scan_repository(repo, path)
    return path


def _all(db: Path, sql: str, *args: object) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(db)) as con:
        return con.execute(sql, args).fetchall()


def _lint(db: Path, name: str) -> list[tuple[Any, ...]]:
    return _all(
        db,
        "SELECT l.language, l.rule, l.severity, l.path, l.line, l.col, l.symbol"
        " FROM lint_findings l JOIN files f ON f.id = l.file_id"
        " WHERE f.name = ? ORDER BY l.id",
        name,
    )


# ---------- lint_findings ----------


def test_cobol_lint_is_stored_as_lu_cobol_lint_reports_it(db: Path) -> None:
    found = _lint(db, "MAINPGM")
    assert (
        "cobol",
        "dead-code",
        "warning",
        "src/MAINPGM.cbl",
        33,
        8,
        "ORPHAN-PARA",
    ) in found
    assert (
        "cobol",
        "unused-variables",
        "warning",
        "src/MAINPGM.cbl",
        16,
        8,
        "WS-NEVER-USED",
    ) in found


def test_a_finding_in_a_copybook_names_the_copybook(db: Path) -> None:
    found = _lint(db, "SUBPGM")
    assert (
        "cobol",
        "unused-variables",
        "info",
        "copy/CUSTREC.cpy",
        2,
        12,
        "CUST-ID",
    ) in found


def test_an_inline_directive_silences_a_stored_finding(
    repo: Path, tmp_path: Path
) -> None:
    _write(repo, "src/MAINPGM.cbl", SILENCED)
    path = tmp_path / "silenced.db"
    scan_repository(repo, path)
    rules = [row[1] for row in _lint(path, "MAINPGM")]
    assert "dead-code" not in rules
    assert "unused-variables" in rules


def test_jcl_lint_is_stored_per_job_and_proc(db: Path) -> None:
    job = _lint(db, "JOB1")
    assert ("jcl", "JCL-LINT-004", "info", "jcl/JOB1.jcl", 1, None, "") in job
    assert {row[1] for row in job} >= {"JCL-LINT-001", "JCL-LINT-005"}
    proc = _lint(db, "SCRATCH")
    # its lines are the member's own, not those of the PROC line added
    lines = {row[4] for row in proc if row[4]}
    assert lines and lines <= {1, 2}
    assert all(row[3] == "proclib/SCRATCH.prc" for row in proc)


def test_jcl_the_system_would_reject_is_stored(repo: Path, tmp_path: Path) -> None:
    _write(
        repo,
        "jcl/BAD.jcl",
        JOB.replace("JOB1", "BAD") + ("//DD9      DD DSN=PROD.X,DISP=(XYZ)\n"),
    )
    _write(repo, "proclib/BROKEN.prc", PROC_MEMBER + "//STEP2    EXEC\n")
    path = tmp_path / "bad.db"
    scan_repository(repo, path)
    bad = [row for row in _lint(path, "BAD") if row[1] == "JCL-VALID-000"]
    assert bad and all(row[2] == "error" for row in bad)
    # a PROC member is not validated: its rejected statement is a parse error,
    # on the member's own line
    broken = [row for row in _lint(path, "BROKEN") if row[2] == "error"]
    assert [row[1] for row in broken] == ["JCL-PARSE-000"]
    assert broken[0][4] == 3


def test_a_rejected_statement_is_stored_once() -> None:
    text = "//J JOB\n//S1 EXEC PGM=IEFBR14\n//S2 EXEC\n"
    job, skipped = findings.jcl_api.parse_jcl_recovering(text)
    errors = [
        row[0]
        for row in findings.jcl_lint(job, text, "J.jcl", skipped, validate=True)
        if row[1] == "error"
    ]
    assert errors == ["JCL-VALID-000"]


def test_a_disable_comment_silences_a_rejected_statement() -> None:
    text = (
        "//J JOB\n//S1 EXEC PGM=IEFBR14\n"
        "//* jcl-lint: disable=JCL-PARSE-000\n//S2 EXEC\n"
    )
    job, skipped = findings.jcl_api.parse_jcl_recovering(text)
    assert skipped
    rows = findings.jcl_lint(job, text, "J.jcl", skipped)
    assert not any(row[0] == "JCL-PARSE-000" for row in rows)


def test_an_incremental_scan_keeps_the_same_lint(repo: Path, db: Path) -> None:
    before = _all(db, "SELECT * FROM lint_findings ORDER BY id")
    summary = scan_repository(repo, db, incremental=True)
    assert summary.detail["reused"] > 0
    assert _all(db, "SELECT * FROM lint_findings ORDER BY id") == before


def test_lint_that_fails_costs_only_the_lint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NoAst:
        ast = None

    assert findings.cobol_lint(NoAst(), "X.cbl", "/x/X.cbl", "") == []

    class Broken:
        ast = object()

    assert findings.cobol_lint(Broken(), "X.cbl", "/x/X.cbl", "") == []

    def boom(*_args: object, **_kwargs: object) -> list[Any]:
        raise RuntimeError("rule crashed")

    monkeypatch.setattr(findings.jcl_api, "lint_job", boom)
    assert findings.jcl_lint(object(), "", "X.jcl") == []


def test_a_finding_path_outside_the_checkout_is_kept_as_given() -> None:
    assert findings._relative("/elsewhere/A.cpy", "src/P.cbl", "/r/src/P.cbl") == (
        "/elsewhere/A.cpy"
    )
    assert findings._relative("/r/copy/A.cpy", "src/P.cbl", "/r/src/P.cbl") == (
        "copy/A.cpy"
    )
    assert findings._relative("src/P.cbl", "src/P.cbl", "/r/src/P.cbl") == "src/P.cbl"
    assert findings._relative("c:\\x\\A.cpy", "P.cbl", "P.cbl") == "c:/x/A.cpy"


def test_a_windows_path_under_the_checkout_is_made_relative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(findings, "os", SimpleNamespace(path=ntpath))
    got = findings._relative("C:\\r\\copy\\A.cpy", "src\\P.cbl", "C:\\r\\src\\P.cbl")
    assert got == "copy/A.cpy"
    assert findings._relative("D:\\o\\A.cpy", "P.cbl", "C:\\r\\P.cbl") == ("D:/o/A.cpy")


def test_suppressions_are_read_from_an_ebcdic_copybook(tmp_path: Path) -> None:
    text = "      *> cobol-lint: disable-next-line=dead-code\n       01 X PIC X.\n"
    copybook = tmp_path / "A.cpy"
    copybook.write_bytes(text.encode("cp037"))
    read = findings._reader("/x/P.cbl", "main")
    assert read("/x/P.cbl") == "main"
    assert read(str(copybook)) == text
    assert read(str(tmp_path / "missing.cpy")) is None


# ---------- unused_code ----------


def _unused(db: Path) -> list[tuple[Any, ...]]:
    return _all(
        db,
        "SELECT u.kind, f.path, u.name, u.line FROM unused_code u"
        " JOIN files f ON f.id = u.file_id ORDER BY u.id",
    )


def test_what_nothing_uses_is_stored(db: Path) -> None:
    rows = _unused(db)
    assert ("program", "src/LONELY.cbl", "LONELY", None) in rows
    assert ("copybook", "copy/NOBODY.cpy", "NOBODY", None) in rows
    assert ("paragraph", "src/MAINPGM.cbl", "ORPHAN-PARA", 33) in rows
    assert ("field", "src/MAINPGM.cbl", "WS-NEVER-USED", 16) in rows
    kinds = {row[0] for row in rows}
    assert kinds <= set(findings.UNUSED_KINDS)
    # called, run by a job: used
    assert not any(
        row[1] in ("src/SUBPGM.cbl", "src/MAINPGM.cbl")
        for row in rows
        if row[0] == "program"
    )
    # an unused copybook's fields are covered by its own row
    assert not any(
        row[0] == "copybook_field" and row[1] == "copy/NOBODY.cpy" for row in rows
    )


def test_a_copybook_field_no_program_uses(repo: Path, tmp_path: Path) -> None:
    _write(repo, "copy/CUSTREC.cpy", COPYBOOK + "       01  CUST-NEVER     PIC X.\n")
    path = tmp_path / "field.db"
    scan_repository(repo, path)
    assert ("copybook_field", "copy/CUSTREC.cpy", "CUST-NEVER", 6) in _unused(path)


def test_every_dead_paragraph_is_stored(repo: Path, tmp_path: Path) -> None:
    extra = "".join(
        f"       DEAD-{n:03d}.\n           DISPLAY 'X'.\n" for n in range(60)
    )
    _write(repo, "src/MAINPGM.cbl", MAINPGM + extra)
    path = tmp_path / "dead.db"
    scan_repository(repo, path)
    dead = [row for row in _unused(path) if row[0] == "paragraph"]
    assert len(dead) == 61
    listed = _all(
        path,
        "SELECT dead_paragraphs, dead_json FROM program_code c"
        " JOIN files f ON f.id = c.file_id WHERE f.name = 'MAINPGM'",
    )[0]
    assert listed[0] == 61
    assert len(json.loads(listed[1])) == measures.NAMES_KEPT


def test_a_program_below_the_call_tree_depth_is_used() -> None:
    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE files (id INTEGER, name TEXT, path TEXT, kind TEXT,"
        " language TEXT);"
        "CREATE TABLE entry_points (id INTEGER, kind TEXT, file_id INTEGER);"
        "CREATE TABLE flow_nodes (entry_point_id INTEGER, file_id INTEGER);"
        "CREATE TABLE connections (source_file_id INTEGER, type TEXT,"
        " target_file_id INTEGER);"
    )
    count = 60
    con.executemany(
        "INSERT INTO files VALUES (?, ?, ?, 'program', 'cobol')",
        [(n, f"P{n}", f"P{n}.cbl") for n in range(count + 1)],
    )
    con.execute("INSERT INTO entry_points VALUES (1, 'job', 0)")
    # the stored tree stopped at 50 levels; the calls go on to P59
    con.executemany("INSERT INTO flow_nodes VALUES (1, ?)", [(n,) for n in range(51)])
    con.executemany(
        "INSERT INTO connections VALUES (?, 'calls', ?)",
        [(n, n + 1) for n in range(count - 1)],
    )
    assert [row[2] for row in findings._unreached_programs(con)] == [f"P{count}"]


def test_no_program_row_without_the_flows(db: Path) -> None:
    with closing(sqlite3.connect(db)) as con:
        rows = findings.unused_rows(con, {}, reached=False)
    assert rows and all(row[1] != "program" for row in rows)


# ---------- lu metrics ----------


def test_metrics_overview_counts_unused_code_and_lint(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert metrics_main(["--db", str(db), "--by", "lint", "--top", "2"]) == 0
    out = capsys.readouterr().out
    assert "unused: 1 programs nothing runs, 1 copybooks nothing COPYs" in out
    assert "programs: src/LONELY.cbl" in out
    assert "copybooks: copy/NOBODY.cpy" in out
    assert "lint: 0 errors, 2 warnings" in out
    assert "top 2 programs by lint:" in out
    assert out.split("top 2 programs by lint:\n")[1].split()[0] == "MAINPGM"
    assert metrics_main(["--db", str(db), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["unused"]["counts"]["program"] == 1
    assert data["lint"]["by_severity"]["warning"] == 2
    assert data["lint"]["top_rules"][0]["rule"] in ("dead-code", "unused-variables")


def test_metrics_of_one_file_show_its_findings(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert metrics_main(["LONELY", "--db", str(db)]) == 0
    assert "UNUSED     no job, transaction or entry point reaches it" in (
        capsys.readouterr().out
    )
    assert metrics_main(["MAINPGM", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "lint       0 errors, 2 warnings" in out
    assert "warning dead-code" in out
    assert "src/MAINPGM.cbl:33" in out
    assert metrics_main(["MAINPGM", "--db", str(db), "--format", "json"]) == 0
    item = json.loads(capsys.readouterr().out)[0]
    assert {f["rule"] for f in item["lint"]} >= {"dead-code", "unused-variables"}
    assert {u["kind"] for u in item["unused"]} == {"paragraph", "field"}


def test_metrics_list_every_warning_with_fields(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    extra = "".join(
        f"       DEAD-{n:03d}.\n           DISPLAY 'X'.\n" for n in range(12)
    )
    _write(repo, "src/MAINPGM.cbl", MAINPGM + extra)
    path = tmp_path / "many.db"
    scan_repository(repo, path)
    assert metrics_main(["MAINPGM", "--db", str(path)]) == 0
    assert "more: --fields lists every one" in capsys.readouterr().out
    assert metrics_main(["MAINPGM", "--db", str(path), "--fields"]) == 0
    out = capsys.readouterr().out
    assert "DEAD-011" in out
    assert "more: --fields" not in out


def test_metrics_by_lint_on_an_older_database_asks_for_a_scan(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            "CREATE TABLE old AS SELECT * FROM program_overview;"
            "ALTER TABLE old DROP COLUMN lint_issues;"
            "DROP VIEW program_overview;"
            "ALTER TABLE old RENAME TO program_overview;"
        )
    assert metrics_main(["--db", str(db), "--by", "lint"]) == 2
    assert "--by lint needs a newer scan" in capsys.readouterr().err
    assert metrics_main(["--db", str(db), "--by", "risk"]) == 0
    with closing(sqlite3.connect(db)) as con:
        assert metrics_cli._missing_rank(con, "risk") is None


def test_metrics_after_a_failed_metrics_write_report_no_findings(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with closing(sqlite3.connect(db)) as con:
        con.execute("DELETE FROM file_metrics")
        con.commit()
    assert metrics_main(["--db", str(db), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["unused"] is None and data["lint"] is None


def test_metrics_read_a_database_without_the_findings(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with closing(sqlite3.connect(db)) as con:
        con.execute("DROP TABLE unused_code")
        con.commit()
    assert metrics_main(["--db", str(db), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["unused"] is None and data["lint"] is None
    assert metrics_main(["MAINPGM", "--db", str(db)]) == 0
    assert "lint " not in capsys.readouterr().out
