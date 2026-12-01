"""lucille.scan on a repository holding several applications that share member
names: nearest-first resolution, per-program copybook search, nearest PROC
expansion, assembler CSECTs, extensionless members, JCL statement recovery,
and the incremental context these depend on."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import api
from lucille.scan import asm as scan_asm
from lucille.scan import jcl as scan_jcl
from lucille.scan import pl1 as scan_pl1
from lucille.scan.cli import main
from lucille.scan.discover import discover, sniff
from lucille.scan.nearest import (
    NEAREST,
    SAME_DIRECTORY,
    SAME_FILE,
    TIE,
    nearest_dirs,
    nearest_files,
    shared_depth,
)
from lucille.scan.resolve import build_index, resolve_connection
from tests.scan.test_scan_incremental import dump


def _cobol(name: str, body: str = "", data: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        f"{body}"
        "           GOBACK.\n"
    )


MAINA = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. MAINA.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       COPY PGMNAME.\n"
    "       PROCEDURE DIVISION.\n"
    "           CALL 'UTIL'.\n"
    "           CALL 'INNER'.\n"
    "           CALL WS-TARGET.\n"
    "           GOBACK.\n"
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. INNER.\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
    "       END PROGRAM INNER.\n"
    "       END PROGRAM MAINA.\n"
)

#: Two applications (``appA``, ``appB``) with namesakes, a copy of appA under
#: ``edits/`` that sorts before it, and a shared library one level up.
REPO = {
    "appA/src/MAINA.cbl": MAINA,
    "appA/src/UTIL.cbl": _cobol("UTIL"),
    "appA/cpy/PGMNAME.cpy": "       01  WS-TARGET PIC X(8) VALUE 'TARGA'.\n",
    "appA/src/TARGA.cbl": _cobol("TARGA"),
    "appA/jcl/JOBA.jcl": "//JOBA JOB\n//S1 EXEC RUNIT\n",
    "appA/proc/RUNIT.proc": "//RUNIT PROC\n//R EXEC PGM=MAINA\n",
    "appB/src/MAINB.cbl": _cobol(
        "MAINB",
        "           CALL 'UTIL'.\n           CALL WS-TARGET.\n",
        "       COPY PGMNAME.\n",
    ),
    "appB/src/UTIL.cbl": _cobol("UTIL"),
    "appB/src/INNER.cbl": _cobol("INNER"),
    "appB/cpy/PGMNAME.cpy": "       01  WS-TARGET PIC X(8) VALUE 'TARGB'.\n",
    "appB/src/TARGB.cbl": _cobol("TARGB"),
    "appB/jcl/JOBB.jcl": "//JOBB JOB\n//S1 EXEC RUNIT\n",
    "appB/proc/RUNIT.proc": "//RUNIT PROC\n//R EXEC PGM=MAINB\n",
    "aaa/edits/UTIL.cbl": _cobol("UTIL"),
    "shared/SHRPGM.cbl": _cobol("SHRPGM", "           CALL 'UTIL'.\n"),
}


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, text in REPO.items():
        _write(root, rel, text)
    return root


def _edges(db: Path, types: tuple[str, ...] = ("calls", "includes", "executes")):
    """``{(source path, type, target name): (target path, detail)}``."""
    marks = ",".join("?" for _ in types)
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute(
            "SELECT s.path, c.type, c.target_name, t.path, c.detail_json"
            " FROM connections c JOIN files s ON s.id = c.source_file_id"
            " LEFT JOIN files t ON t.id = c.target_file_id"
            f" WHERE c.type IN ({marks})",
            types,
        ).fetchall()
    return {(r[0], r[1], r[2]): (r[3], json.loads(r[4])) for r in rows}


# -- nearest-first ordering --------------------------------------------------


def test_shared_depth_and_dirs() -> None:
    assert shared_depth("a/b/c", "a/b/d") == 2
    assert shared_depth("a/b", "x/b") == 0
    assert shared_depth("a\\b", "a/b") == 2
    assert nearest_dirs("/r/appB/src", ["/r/appA/cpy", "/r/appB/cpy"]) == [
        "/r/appB/cpy",
        "/r/appA/cpy",
    ]


@pytest.mark.parametrize(
    ("origin", "paths", "first", "choice"),
    [
        ("a/X.cbl", ["b/X.cbl", "a/X.cbl"], "a/X.cbl", SAME_FILE),
        ("a/M.cbl", ["b/X.cbl", "a/X.cbl"], "a/X.cbl", SAME_DIRECTORY),
        ("r/a/M.cbl", ["r/b/X.cbl", "q/X.cbl"], "r/b/X.cbl", NEAREST),
        ("r/a/M.cbl", ["r/c/X.cbl", "r/b/X.cbl"], "r/b/X.cbl", TIE),
        ("M.cbl", ["b/X.cbl", "X.cbl"], "X.cbl", SAME_DIRECTORY),
    ],
)
def test_nearest_files(origin: str, paths: list[str], first: str, choice: str) -> None:
    ordered, how = nearest_files(origin, paths)
    assert (ordered[0], how) == (first, choice)
    assert sorted(ordered) == sorted(paths)


def test_resolution_without_a_source_takes_the_first_in_scan_order() -> None:
    a = api.ScannedFile("a/X.cbl", "cobol", "program", "X", "", 0.0, names=("X",))
    b = api.ScannedFile("b/X.cbl", "cobol", "program", "X", "", 0.0, names=("X",))
    conn = api.Connection("M", "program", "calls", "X", "program", 0.9)
    resolve_connection(conn, build_index([a, b]))
    assert conn.target_path == "a/X.cbl"
    assert "candidate_choice" not in conn.detail
    near = api.Connection("M", "program", "calls", "X", "program", 0.9)
    resolve_connection(near, build_index([a, b]), "b/M.cbl")
    assert near.target_path == "b/X.cbl"
    assert near.detail["candidates"] == ["b/X.cbl", "a/X.cbl"]
    assert near.detail["candidate_choice"] == SAME_DIRECTORY


# -- the multi-application golden scan ----------------------------------------


def test_every_edge_resolves_within_its_application(repo: Path, tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    api.scan_repository(repo, db)
    edges = {key: target for key, (target, _detail) in _edges(db).items()}
    assert edges == {
        # calls: the sibling UTIL, not aaa/edits/UTIL.cbl (first by path)
        ("appA/src/MAINA.cbl", "calls", "UTIL"): "appA/src/UTIL.cbl",
        # a contained program is its own file, not appB's INNER
        ("appA/src/MAINA.cbl", "calls", "INNER"): "appA/src/MAINA.cbl",
        # the dynamic CALL's value comes from appA's own copybook
        ("appA/src/MAINA.cbl", "calls", "TARGA"): "appA/src/TARGA.cbl",
        ("appA/src/MAINA.cbl", "includes", "PGMNAME"): "appA/cpy/PGMNAME.cpy",
        ("appB/src/MAINB.cbl", "calls", "UTIL"): "appB/src/UTIL.cbl",
        ("appB/src/MAINB.cbl", "calls", "TARGB"): "appB/src/TARGB.cbl",
        ("appB/src/MAINB.cbl", "includes", "PGMNAME"): "appB/cpy/PGMNAME.cpy",
        # equally near every UTIL: the first by path, flagged as a tie
        ("shared/SHRPGM.cbl", "calls", "UTIL"): "aaa/edits/UTIL.cbl",
        # each job expands and includes its own application's RUNIT
        ("appA/jcl/JOBA.jcl", "includes", "RUNIT"): "appA/proc/RUNIT.proc",
        ("appA/jcl/JOBA.jcl", "executes", "MAINA"): "appA/src/MAINA.cbl",
        ("appB/jcl/JOBB.jcl", "includes", "RUNIT"): "appB/proc/RUNIT.proc",
        ("appB/jcl/JOBB.jcl", "executes", "MAINB"): "appB/src/MAINB.cbl",
        ("appA/proc/RUNIT.proc", "executes", "MAINA"): "appA/src/MAINA.cbl",
        ("appB/proc/RUNIT.proc", "executes", "MAINB"): "appB/src/MAINB.cbl",
    }
    details = _edges(db)
    _, tie = details[("shared/SHRPGM.cbl", "calls", "UTIL")]
    assert tie["candidate_choice"] == TIE
    _, inner = details[("appA/src/MAINA.cbl", "calls", "INNER")]
    assert (inner["candidate_choice"], inner["candidates"]) == (
        SAME_FILE,
        ["appA/src/MAINA.cbl", "appB/src/INNER.cbl"],
    )


def test_summary_reports_ambiguous_names(repo: Path, tmp_path: Path, capsys) -> None:
    assert main([str(repo), "--db", str(tmp_path / "s.db")]) == 0
    out = capsys.readouterr().out
    assert "ambiguous names:" in out
    assert "equally near: first by path" in out


def test_incremental_equals_rebuild_when_a_nearer_namesake_appears(
    repo: Path, tmp_path: Path
) -> None:
    inc, full = tmp_path / "inc.db", tmp_path / "full.db"
    api.scan_repository(repo, inc)
    # A copybook and a PROC nearer appA's program and job than the ones used.
    _write(
        repo, "appA/src/PGMNAME.cpy", "       01  WS-TARGET PIC X(8) VALUE 'UTIL'.\n"
    )
    _write(repo, "appA/jcl/RUNIT.proc", "//RUNIT PROC\n//R EXEC PGM=UTIL\n")
    summary = api.scan_repository(repo, inc, incremental=True)
    api.scan_repository(repo, full)
    assert dump(inc) == dump(full)
    edges = {k: v for k, (v, _d) in _edges(inc).items()}
    assert edges[("appA/src/MAINA.cbl", "calls", "UTIL")] == "appA/src/UTIL.cbl"
    assert edges[("appA/jcl/JOBA.jcl", "executes", "UTIL")] == "appA/src/UTIL.cbl"
    assert ("appA/jcl/JOBA.jcl", "executes", "MAINA") not in edges
    # MAINA (a nearer copybook), JOBA (a nearer PROC) and the two new files,
    # plus MAINB: a COBOL context lists every file a member could resolve to,
    # nearer or not. JOBB still expands appB's RUNIT and is reused.
    assert summary.detail["extracted"] == 5


def test_a_proc_edit_reextracts_only_the_jobs_running_it(
    repo: Path, tmp_path: Path
) -> None:
    db = tmp_path / "s.db"
    api.scan_repository(repo, db)
    _write(repo, "appB/proc/RUNIT.proc", "//RUNIT PROC\n//R EXEC PGM=TARGB\n")
    summary = api.scan_repository(repo, db, incremental=True)
    # appB's PROC and JOBB; JOBA expands appA's RUNIT and is reused.
    assert summary.detail["extracted"] == 2


# -- copybooks that did not expand --------------------------------------------


def test_a_missing_copybook_makes_the_program_partial(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write(
        root, "src/P.cbl", _cobol("P", data="       COPY GONE.\n       COPY HERE.\n")
    )
    _write(root, "cpy/HERE.cpy", "       01  WS-HERE PIC X.\n")
    summary = api.scan_repository(root, tmp_path / "s.db")
    program = next(f for f in summary.files if f.path == "src/P.cbl")
    assert program.parse_status == "partial"
    assert "GONE" in (program.error or "")


def test_copies_without_any_copybook_make_the_program_partial(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write(root, "src/P.cbl", _cobol("P", data="       COPY GONE.\n"))
    _write(
        root,
        "src/Q.cbl",
        _cobol("Q", data="           EXEC SQL INCLUDE SQLCA END-EXEC.\n"),
    )
    summary = api.scan_repository(root, tmp_path / "s.db")
    status = {f.path: (f.parse_status, f.error) for f in summary.files}
    assert status["src/P.cbl"] == (
        "partial",
        "COPY GONE not expanded: no copybook in the scan",
    )
    # SQLCA is the precompiler's: nothing is missing.
    assert status["src/Q.cbl"] == ("ok", None)


def test_a_failed_expansion_falls_back_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.scan import cobol as scan_cobol

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("expander broke")

    monkeypatch.setattr(scan_cobol.cobol_api, "parse_cobol_with_expansion", broken)
    found = scan_cobol.extract_program(
        _cobol("P", "           CALL 'X'.\n"), "P.cbl", "P", ["/nowhere"]
    )
    assert found.status == "partial"
    assert found.error is not None and "expander broke" in found.error
    assert [c.target_name for c in found.connections if c.type == "calls"] == ["X"]


# -- assembler CSECTs ----------------------------------------------------------

ASM_TWO = """\
ASMA     CSECT
         CALL  ASMHELP
         CALL  GENERIC
GENERIC  CSECT
         BR    14
         END
"""
ASM_HELPER = """\
ASMB     CSECT
         BR    14
ASMHELP  CSECT
         BR    14
         END
"""


def test_a_csect_answers_only_when_nothing_else_has_the_name(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write(root, "asm/ASMA.asm", ASM_TWO)
    _write(root, "asm/ASMB.asm", ASM_HELPER)
    _write(root, "zzz/GENERIC.cbl", _cobol("GENERIC"))
    db = tmp_path / "s.db"
    summary = api.scan_repository(root, db)
    files = {f.path: f for f in summary.files}
    assert files["asm/ASMA.asm"].names == ("ASMA",)
    assert files["asm/ASMA.asm"].defines == {"csect": ("GENERIC",)}
    edges = {k: v for k, (v, _d) in _edges(db).items()}
    # ASMHELP is only a CSECT of ASMB: it resolves there.
    assert edges[("asm/ASMA.asm", "calls", "ASMHELP")] == "asm/ASMB.asm"
    # GENERIC is ASMA's own CSECT: the call stays in the file.
    assert edges[("asm/ASMA.asm", "calls", "GENERIC")] == "asm/ASMA.asm"
    other = api.Connection("X", "program", "calls", "GENERIC", "program", 0.9)
    resolve_connection(other, build_index(summary.files), "elsewhere/X.cbl")
    # A program named GENERIC wins over a CSECT of that name.
    assert other.target_path == "zzz/GENERIC.cbl"


ASM_DEPS = """\
ASMX     CSECT
         EXEC CICS LINK PROGRAM('CICSPGM')
         CALL  CBLTDLI,(GU,PCB)
         CALL  MQPUT,(H)
         COPY  MYCOPY
         EXEC SQL SELECT A INTO :B FROM T1
         EXTRN EXTA
         DC    V(VCONB)
         ENTRY ENTX
ENTX     DS    0H
         END
"""


def test_assembler_dependency_rows() -> None:
    found = scan_asm.extract_program(ASM_DEPS, "x.asm", "ASMX")
    rows = {(c.type, c.target_name): c for c in found.connections}
    assert rows[("calls", "CBLTDLI")].detail["system_type"] == "IMS"
    assert rows[("calls", "MQPUT")].detail["system_type"] == "MQ"
    assert rows[("calls", "MQPUT")].confidence == 0.85
    assert rows[("includes", "MYCOPY")].detail["is_macro"] is False
    assert rows[("accesses_database", "DB2")].resolution == "external"
    assert rows[("calls", "EXTA")].detail["reference"] == "EXTRN"
    assert rows[("calls", "VCONB")].detail["reference"] == "V-con"
    assert rows[("subroutine", "ENTX")].resolution == "internal"
    assert ("reads_table", "T1") in rows
    assert "ENTX" in found.names


def test_assembler_continuation_and_comment_lines() -> None:
    continued = "         EXTRN FIRST,".ljust(71) + "X"
    text = "\n".join(
        ["* a comment", "ASMC     CSECT", continued, "               SECOND", "  END"]
    )
    found = scan_asm.extract_program(text, "c.asm", "ASMC")
    assert {c.target_name for c in found.connections if c.type == "calls"} == {
        "FIRST",
        "SECOND",
    }


# -- extensionless members -----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. X.\n",
            ("cobol", "program"),
        ),
        ("000100 ID DIVISION.\n000200 PROGRAM-ID. X.\n", ("cobol", "program")),
        ("//* proc\n//P PROC\n//S EXEC PGM=X\n", ("jcl", "jcl")),
        ("/* REXX */\nsay 'hi'\n", ("rexx", "exec")),
        ("PROG     CSECT\n         BR    14\n", ("asm", "program")),
        (" PAY: PROC OPTIONS(MAIN);\n END PAY;\n", ("pl1", "program")),
        ("       01  WS-A.\n           05 WS-B PIC X.\n", ("cobol", "copybook")),
        ("      * a comment\n       01  WS-A PIC X.\n", ("cobol", "copybook")),
        ("// a C++ comment\nint main() {}\n", None),
        ("This is a readme.\nIt has 01 line.\n", None),
        ("all:\n\tcc -o x x.c\n", None),
        ("\n\n", None),
    ],
)
def test_sniff(text: str, expected: tuple[str, str] | None) -> None:
    assert sniff(text) == expected


def test_extensionless_members_are_scanned(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write(root, "PROD.PROCLIB/NIGHTLY", "//NIGHTLY PROC\n//S EXEC PGM=NIGHTPGM\n")
    _write(root, "PROD.COBOL/NIGHTPGM", _cobol("NIGHTPGM"))
    _write(root, "PROD.JCL/JOBN", "//JOBN JOB\n//S1 EXEC NIGHTLY\n")
    _write(root, "LICENSE", "Some license text.\n")
    (root / "BINARY").write_bytes(b"\x00\x01//JOB\n")
    db = tmp_path / "s.db"
    summary = api.scan_repository(root, db)
    assert sorted((f.path, f.kind) for f in summary.files) == [
        ("PROD.COBOL/NIGHTPGM", "program"),
        ("PROD.JCL/JOBN", "job"),
        ("PROD.PROCLIB/NIGHTLY", "proc"),
    ]
    edges = {k: v for k, (v, _d) in _edges(db).items()}
    assert edges[("PROD.JCL/JOBN", "executes", "NIGHTPGM")] == "PROD.COBOL/NIGHTPGM"
    assert [s.rel for s in discover(root, sniff_extensionless=False)] == []
    assert main([str(root), "--db", str(tmp_path / "o.db"), "--suffix-only"]) == 0
    with closing(sqlite3.connect(tmp_path / "o.db")) as con:
        assert con.execute("SELECT count(*) FROM files").fetchone()[0] == 0


# -- JCL statement recovery ------------------------------------------------------

BAD_JOB = """\
//BADJOB   JOB (ACCT)
//STEP1    EXEC PGM=GOODONE
//STEP2    EXEC PGM=TESTPGM,PARM='UNCLOSED
//STEP3    EXEC PGM=GOODTWO
//IN       DD DSN=PROD.IN,DISP=SHR
"""


def test_a_bad_statement_costs_only_itself() -> None:
    found = scan_jcl.extract_job(BAD_JOB, "j.jcl", "BADJOB", {})
    executed = {c.target_name for c in found.connections if c.type == "executes"}
    assert executed == {"GOODONE", "GOODTWO"}
    assert found.warning is not None
    assert found.warning.startswith("skipped a statement the parser rejected: Line 3")
    datasets = [c for c in found.connections if c.type == "depends_on_dataset"]
    assert [(c.target_name, c.line) for c in datasets] == [("PROD.IN", 5)]


def test_a_recovered_job_is_partial_in_the_database(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write(root, "jcl/BADJOB.jcl", BAD_JOB)
    summary = api.scan_repository(root, tmp_path / "s.db")
    (job,) = summary.files
    assert job.parse_status == "partial"
    assert not summary.failed


def test_a_skipped_exec_does_not_give_its_datasets_to_the_step_before() -> None:
    # #369: B.MASTER belongs to the rejected step S2, never to PGMA.
    text = (
        "//J1 JOB 1\n"
        "//S1 EXEC PGM=PGMA\n"
        "//IN1 DD DSN=A.INPUT,DISP=SHR\n"
        "//S2 EXEC PGM=PGMB,\n"
        "//   PARM='X,\n"
        "//   COND=(4,LT)\n"
        "//OUT2 DD DSN=B.MASTER,DISP=OLD\n"
    )
    found = scan_jcl.extract_job(text, "JOB1.jcl", "J1", {})
    datasets = [c for c in found.connections if c.type == "depends_on_dataset"]
    assert [c.target_name for c in datasets] == ["A.INPUT"]
    assert found.warning is not None and found.warning.startswith("skipped")


def _dep(kind: str, target: str = "T", **extra: Any) -> Any:
    from types import SimpleNamespace

    fields = {"resolved_from": None, "command": "CMD", "location": None, **extra}
    return SimpleNamespace(
        dep_type=SimpleNamespace(value=kind), target=target, **fields
    )


def test_assembler_dependency_kinds() -> None:
    service = scan_asm._dependency_row(_dep("zos_service", "IEFBR14"), "P")
    assert service is not None
    assert (service.resolution, service.detail["system_type"]) == ("system", "ZOS")
    macro = scan_asm._dependency_row(_dep("macro", "MYMAC", resolved_from="/lib"), "P")
    assert macro is not None
    assert macro.detail == {
        "dep_type": "macro",
        "command": "CMD",
        "resolved_from": "/lib",
        "is_macro": True,
    }
    assert scan_asm._dependency_row(_dep("subprogram_call", " "), "P") is None
    assert scan_asm._dependency_row(_dep("something_else"), "P") is None


def test_assembler_parse_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    def parsed(ast: Any, errors: list[str]) -> Any:
        return lambda *_a, **_k: SimpleNamespace(ast=ast, errors=errors)

    monkeypatch.setattr(scan_asm.asm_api, "parse_hlasm", parsed(None, ["bad"]))
    failed = scan_asm.extract_program("X CSECT\n", "x.asm", "X")
    assert (failed.status, failed.error, failed.names) == ("error", "bad", ["X"])
    monkeypatch.setattr(scan_asm.asm_api, "parse_hlasm", parsed(None, []))
    assert scan_asm.extract_program("", "x.asm", "X").error == "no AST"
    ast = SimpleNamespace(program_name="X", csects=["X"], dependencies=[])
    monkeypatch.setattr(scan_asm.asm_api, "parse_hlasm", parsed(ast, ["warn"]))
    partial = scan_asm.extract_program(" ENTRY X\n", "x.asm", "X")
    assert (partial.status, partial.error) == ("partial", "warn")
    # An ENTRY of the program's own name is no subroutine row.
    assert [c.type for c in partial.connections] == []


def test_assembler_continuation_left_open_at_the_end() -> None:
    text = "         EXTRN LAST,".ljust(71) + "X"
    assert scan_asm._logical_lines(text) == [("         EXTRN LAST,", 1)]


def test_a_skipped_statement_does_not_unexpand_the_procs() -> None:
    text = (
        "//J        JOB\n"
        "//BAD      EXEC PGM=X,PARM='UNCLOSED\n"
        "//S1       EXEC RUNIT\n"
        "//IN       DD DSN=PROD.OVERRIDE,DISP=SHR\n"
    )
    proc = "//RUNIT    PROC\n//R        EXEC PGM=INSIDE\n//IN       DD DSN=PROD.IN,DISP=SHR\n"
    found = scan_jcl.extract_job(text, "j.jcl", "J", {"RUNIT": proc})
    assert found.warning is not None and found.warning.startswith("skipped")
    executed = {c.target_name for c in found.connections if c.type == "executes"}
    assert executed == {"INSIDE"}
    # The PROC expanded, so its DD (overridden on the EXEC) appears once, from
    # the expansion: not again as an override of a PROC that did not expand.
    datasets = [c for c in found.connections if c.type == "depends_on_dataset"]
    assert [(c.target_name, c.detail["step"]) for c in datasets] == [
        ("PROD.OVERRIDE", "S1.R")
    ]


def test_assembler_call_through_a_v_literal() -> None:
    """``L 15,=V(SUB)`` then ``BALR 14,15`` is how assembler calls a program."""
    source = (
        "ASMV     CSECT\n"
        "         L     15,=V(SUBONE)      CALL =V(REMARK)\n"
        "         BALR  14,15\n"
        "*        L     15,=V(GONE)\n"
        "         MVC   MSG,=C'=V(FAKE)'\n"
        "         MVC   MSG,=CL8'=V(FAKE2)'\n"
        "         MVC   MSG,=C'=V(FAKE3) TEXT'\n"
        "         MNOTE 4,'=V(FAKE4)'\n"
        "         L     15,=VL4(SUBTWO)\n"
        "         LG    15,=VD(_LONGSUBPROGRAM)\n"
        "ADDR     DC    V(SUBPROGRAM9)\n"
        "ADDR3    DC    VL3(SUBTHREE)\n"
        "         LM    14,15,=V(SUBFOUR,SUBFIVE)\n"
        "         END\n"
    )
    found = scan_asm.extract_program(source, "v.asm", "ASMV")
    rows = {(c.type, c.target_name): c for c in found.connections}
    assert rows[("calls", "SUBONE")].detail["reference"] == "V-con"
    assert rows[("calls", "SUBONE")].line == 2
    assert ("calls", "REMARK") not in rows
    assert ("calls", "GONE") not in rows
    # a quoted constant's text is data, not a call
    assert ("calls", "FAKE") not in rows
    assert ("calls", "FAKE2") not in rows
    assert ("calls", "FAKE3") not in rows  # a blank inside the constant
    assert ("calls", "FAKE4") not in rows  # message text
    assert rows[("calls", "SUBTWO")].detail["reference"] == "V-con"
    # names over eight characters (GOFF) and a leading underscore
    assert ("calls", "_LONGSUBPROGRAM") in rows
    assert ("calls", "SUBPROGRAM9") in rows
    assert ("calls", "SUBTHREE") in rows
    assert ("calls", "SUBFOUR") in rows and ("calls", "SUBFIVE") in rows


PL1_TEXT = """\
 PAYROLL: PROCEDURE OPTIONS(MAIN);
   DCL EMPFILE FILE RECORD INPUT;
   /* EXEC CICS LINK PROGRAM('GONE'); READ FILE(GONEF) INTO(X); */
   READ FILE(EMPFILE) INTO(EMP_REC);
   IF X THEN WRITE FILE(OUTF) FROM(EMP_REC);
   REWRITE FILE(OUTF) FROM(EMP_REC);
   PUT FILE(SYSPRINT) LIST('EXEC CICS XCTL PROGRAM(''FAKE''); READ FILE(NOPE)');
   EXEC CICS LINK PROGRAM('CICSPGM') COMMAREA(CA);
   EXEC CICS XCTL PROGRAM(NEXTPGM);
   EXEC CICS READ FILE('CUSTFIL') INTO(REC) RIDFLD(KEY);
   EXEC CICS REWRITE DATASET('CUSTFIL') FROM(REC);
   EXEC CICS READ FILE(FILEVAR) INTO(REC);
   ON ENDFILE(EMPFILE) PUT FILE(ERRF) LIST(X);
   ON ERROR SNAP GET FILE(PARMF) LIST(X);
 END PAYROLL;
"""


def test_pl1_cics_commands_and_file_io() -> None:
    """The PL/I parser reads neither, so the scan reads them from the text."""
    found = scan_pl1.extract_program(PL1_TEXT, "p.pli", "PAYROLL")
    rows = {(c.type, c.target_name): c for c in found.connections}
    assert rows[("calls", "CICSPGM")].detail["cics_command"] == "LINK"
    assert rows[("calls", "CICSPGM")].line == 8
    assert rows[("calls", "NEXTPGM")].resolution == "unresolved"
    assert rows[("calls", "NEXTPGM")].target_kind == "variable"
    assert rows[("reads_file", "CUSTFIL")].target_kind == "cics_file"
    assert rows[("writes_file", "CUSTFIL")].detail["cics_command"] == "REWRITE"
    assert rows[("reads_file", "EMPFILE")].detail["operations"] == ["READ"]
    assert rows[("writes_file", "OUTF")].detail["operations"] == ["REWRITE", "WRITE"]
    assert rows[("writes_file", "OUTF")].line == 5
    # a one-statement ON-unit does file I/O too
    assert rows[("writes_file", "ERRF")].detail["operations"] == ["PUT"]
    assert rows[("reads_file", "PARMF")].line == 14
    names = {name for _, name in rows}
    assert not names & {"GONE", "GONEF", "FAKE", "NOPE", "SYSPRINT", "FILEVAR"}
