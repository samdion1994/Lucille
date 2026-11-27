"""CRUD matrix: nested units, CICS files, cursors and samples."""

from pathlib import Path

import pytest

from lucille.cobol.analysis.crud_matrix import (
    CRUDMatrixGenerator,
)
from lucille.cobol.config.project import ProjectConfig
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.sql_statements import ExecSQLStatement, SQLStatementType
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol._builders import FAIL_FAST, parse, program

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTF.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-F.
       01 OUT-REC PIC X(80).
       PROCEDURE DIVISION.
           CALL 'INNER'
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INF.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT IN-F
           READ IN-F
           CLOSE IN-F
           EXEC SQL DELETE FROM T2 END-EXEC
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""


@pytest.fixture
def outer():
    ast = parse(SOURCE, recovery=FAIL_FAST).ast
    assert ast is not None and ast.program_name == "OUTER"
    return ast


def _names(matrix) -> set[str]:
    data = matrix.to_dict()
    return {
        entry["resource_name"].upper()
        for key in ("files", "tables")
        for entry in data.get(key, [])
    }


@pytest.mark.unit
def test_crud_matrix_covers_the_outer_unit_only_issue_87(outer) -> None:
    names = _names(CRUDMatrixGenerator().analyze(outer))
    assert "IN-F" not in names
    assert "T2" not in names


@pytest.mark.unit
def test_crud_matrix_of_the_nested_unit_issue_87(outer) -> None:
    inner = outer.find_program_unit("INNER")
    names = _names(CRUDMatrixGenerator().analyze(inner))
    assert {"IN-F", "T2"} <= names


@pytest.mark.unit
def test_crud_matrix_whole_compilation_unit_on_request_issue_87(outer) -> None:
    names = _names(CRUDMatrixGenerator(include_contained=True).analyze(outer))
    assert {"IN-F", "T2"} <= names


@pytest.mark.unit
def test_program_brief_does_not_give_outer_the_nested_file_issue_87(
    tmp_path: Path,
) -> None:
    (tmp_path / "T3.cbl").write_text(SOURCE)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    outer = tools.program_brief("T3.cbl", program="OUTER")["answer"]
    assert "IN-F" not in {f["name"] for f in outer.get("files", [])}
    inner = tools.program_brief("T3.cbl", program="INNER")["answer"]
    assert "IN-F" in {f["name"] for f in inner.get("files", [])}


# Regression tests for issue #341: dialect and CRUD-matrix gaps.
#
# ``EXEC SQL TRUNCATE TABLE t`` parsed as ``UNKNOWN``, so the CRUD matrix
#    gave the table no D (delete) mark.

_LOC = SourceLocation(1, 1)


class TestTruncateTableIssue341:
    @pytest.mark.parametrize(
        ("sql", "table"),
        [
            ("TRUNCATE TABLE T15 IMMEDIATE", "T15"),
            ("TRUNCATE SCH.T16 REUSE STORAGE", "SCH.T16"),
        ],
    )
    def test_sql_type_and_table(self, sql, table):
        stmt = ExecSQLStatement(_LOC)
        stmt.set_sql_text(sql)
        assert stmt.sql_type == SQLStatementType.TRUNCATE
        assert stmt.tables == [table]

    def test_crud_matrix_marks_truncated_table_deleted(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TRUNC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL TRUNCATE TABLE T15 IMMEDIATE END-EXEC
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST)
        assert result.ast is not None
        matrix = CRUDMatrixGenerator().analyze(result.ast)
        crud = {e.table_name: e.crud.as_string() for e in matrix.table_entries}
        assert crud == {"T15": "---D"}


# Regression tests for issue #538: EXEC CICS file control in the CRUD matrix.
#
# Every CICS program reaches its VSAM data through ``EXEC CICS READ / WRITE /
# REWRITE / DELETE / STARTBR / READNEXT / READPREV FILE(...)``. The CRUD
# matrix looked only at native COBOL I/O and EXEC SQL, so such a program had
# no file rows and MCP ``program_brief`` answered ``files: []`` with no
# caveat.

_ENTERPRISE = Path(__file__).resolve().parents[3] / "samples" / "enterprise"


_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ID PIC X(8).
       01 WS-FNAME PIC X(8) VALUE 'CUSTF'.
       PROCEDURE DIVISION.
"""


def _matrix(body: str):
    result = parse(_HEADER + body + "           GOBACK.\n", recovery=FAIL_FAST)
    assert result.errors == []
    return CRUDMatrixGenerator().analyze(result.ast)


def _files(body: str) -> dict[str, str]:
    return {e.file_name: e.crud.as_string() for e in _matrix(body).file_entries}


def test_cicslink_sample_reads_and_updates_custmst_issue_538():
    source = (_ENTERPRISE / "CICSLINK.cbl").read_text()
    matrix = CRUDMatrixGenerator().analyze(parse(source, recovery=FAIL_FAST).ast)
    assert {e.file_name: e.crud.as_string() for e in matrix.file_entries} == {
        "CUSTMST": "-RU-"
    }
    assert matrix.caveats == []


@pytest.mark.parametrize(
    "command, crud",
    [
        ("READ FILE('CUSTF') INTO(WS-ID) RIDFLD(WS-ID)", "-R--"),
        ("STARTBR FILE('CUSTF') RIDFLD(WS-ID)", "-R--"),
        ("READNEXT FILE('CUSTF') INTO(WS-ID) RIDFLD(WS-ID)", "-R--"),
        ("READPREV FILE('CUSTF') INTO(WS-ID) RIDFLD(WS-ID)", "-R--"),
        ("WRITE FILE('CUSTF') FROM(WS-ID) RIDFLD(WS-ID)", "C---"),
        ("WRITE DATASET('CUSTF') FROM(WS-ID) RIDFLD(WS-ID)", "C---"),
        ("REWRITE FILE('CUSTF') FROM(WS-ID)", "--U-"),
        ("DELETE FILE('CUSTF') RIDFLD(WS-ID)", "---D"),
    ],
)
def test_each_file_command_marks_its_flag_issue_538(command, crud):
    body = f"           EXEC CICS {command}\n           END-EXEC.\n"
    assert _files(body) == {"CUSTF": crud}


def test_commands_without_a_file_add_no_row_issue_538():
    body = (
        "           EXEC CICS WRITEQ TS QUEUE('Q') FROM(WS-ID) END-EXEC.\n"
        "           EXEC CICS DELETEQ TS QUEUE('Q') END-EXEC.\n"
        "           EXEC CICS WRITE OPERATOR TEXT(WS-ID) END-EXEC.\n"
        "           EXEC CICS ENDBR FILE('CUSTF') END-EXEC.\n"
    )
    matrix = _matrix(body)
    assert matrix.file_entries == []
    assert matrix.caveats == []


def test_a_file_named_through_a_data_item_is_a_caveat_issue_538():
    matrix = _matrix(
        "           EXEC CICS DELETE FILE(WS-FNAME) RIDFLD(WS-ID) END-EXEC.\n"
    )
    assert matrix.file_entries == []
    assert len(matrix.caveats) == 1
    assert "FILE(WS-FNAME)" in matrix.caveats[0]
    assert matrix.to_dict()["caveats"] == matrix.caveats


def test_mcp_program_brief_lists_cics_files_and_the_caveat_issue_538(tmp_path: Path):
    (tmp_path / "CICSF.cbl").write_text(
        _HEADER
        + "           EXEC CICS READ FILE('CUSTF') INTO(WS-ID) RIDFLD(WS-ID)\n"
        + "           END-EXEC.\n"
        + "           EXEC CICS WRITE FILE(WS-FNAME) FROM(WS-ID) RIDFLD(WS-ID)\n"
        + "           END-EXEC.\n"
        + "           GOBACK.\n"
    )
    result = CobolTools(Workspace(tmp_path, ProjectConfig())).program_brief("CICSF.cbl")
    assert {"name": "CUSTF", "access": "-R--"} in result["answer"]["files"]
    assert any(
        c["kind"] == "incomplete-analysis" and "FILE(WS-FNAME)" in c["detail"]
        for c in result["caveats"]
    )


# Regression tests for issue #518: a cursor DECLAREd in WORKING-STORAGE.
#
# The DB2 precompiler accepts ``EXEC SQL DECLARE c CURSOR FOR SELECT ...``
# in the DATA DIVISION, and many shops put it there. The CRUD matrix read
# only ``get_all_statements()`` (PROCEDURE DIVISION), so the cursor's table
# was missing from the matrix -- and from MCP ``program_brief``'s
# ``sql_tables`` -- and a FETCH from it marked nothing.

_WS_CURSOR = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WSCURS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT A FROM WSTAB WHERE B = 1
           END-EXEC.
           EXEC SQL DECLARE C2 CURSOR FOR
               SELECT A FROM UPTAB FOR UPDATE OF A
           END-EXEC.
       01 WS-A PIC X(10).
       PROCEDURE DIVISION.
           EXEC SQL OPEN C1 END-EXEC.
           EXEC SQL FETCH C1 INTO :WS-A END-EXEC.
           EXEC SQL UPDATE UPTAB SET A = 1 WHERE CURRENT OF C2 END-EXEC.
           STOP RUN.
"""


_NESTED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       PROCEDURE DIVISION.
           STOP RUN.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE C9 CURSOR FOR SELECT A FROM INTAB END-EXEC.
       PROCEDURE DIVISION.
           EXEC SQL OPEN C9 END-EXEC.
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""


def _tables(source: str, unit: int | None = None) -> dict[str, tuple[str, list[str]]]:
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    ast = result.ast if unit is None else result.ast.contained_programs[unit]
    matrix = CRUDMatrixGenerator().analyze(ast)
    return {
        e.table_name: (e.crud.as_string(), list(e.cursors))
        for e in matrix.table_entries
    }


def test_working_storage_cursor_reaches_the_matrix_issue_518():
    tables = _tables(_WS_CURSOR)
    assert tables["WSTAB"] == ("-R--", ["C1"])


def test_for_update_cursor_with_where_current_of_issue_518():
    tables = _tables(_WS_CURSOR)
    assert tables["UPTAB"] == ("-RU-", ["C2"])


def test_same_as_a_procedure_division_cursor_issue_518():
    moved = _WS_CURSOR.replace(
        """           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT A FROM WSTAB WHERE B = 1
           END-EXEC.
""",
        "",
    ).replace(
        "           EXEC SQL OPEN C1 END-EXEC.\n",
        "           EXEC SQL DECLARE C1 CURSOR FOR\n"
        "               SELECT A FROM WSTAB WHERE B = 1\n"
        "           END-EXEC.\n"
        "           EXEC SQL OPEN C1 END-EXEC.\n",
    )
    assert _tables(moved)["WSTAB"] == _tables(_WS_CURSOR)["WSTAB"]


def test_a_contained_programs_cursor_stays_its_own_issue_518():
    assert _tables(_NESTED) == {}
    assert _tables(_NESTED, unit=0) == {"INTAB": ("-R--", ["C9"])}


def test_mcp_program_brief_lists_the_table_issue_518(tmp_path: Path):
    (tmp_path / "WSCURS.cbl").write_text(_WS_CURSOR)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    answer = tools.program_brief("WSCURS.cbl")["answer"]
    assert {"name": "WSTAB", "access": "-R--", "cursors": ["C1"]} in answer[
        "sql_tables"
    ]


_SAMPLE = Path(__file__).resolve().parents[3] / "samples" / "enterprise" / "RPTWRTR.cbl"


_RW = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RW1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RPT-FILE ASSIGN TO RPTF.
       DATA DIVISION.
       FILE SECTION.
       FD RPT-FILE REPORT IS SALES-RPT.
       WORKING-STORAGE SECTION.
       01 WS-AMT PIC 9(5)V99 VALUE 10.
       01 WS-REGION PIC X(4) VALUE 'EAST'.
       REPORT SECTION.
       RD SALES-RPT CONTROLS ARE WS-REGION PAGE LIMIT 60 LINES.
       01 DET-LINE TYPE IS DETAIL.
          05 LINE PLUS 1.
             10 COLUMN 1 PIC X(4) SOURCE WS-REGION.
             10 COLUMN 10 PIC ZZ,ZZ9.99 SOURCE WS-AMT.
       PROCEDURE DIVISION.
           OPEN OUTPUT RPT-FILE
           INITIATE SALES-RPT
           GENERATE DET-LINE
           TERMINATE SALES-RPT
           CLOSE RPT-FILE
           GOBACK.
"""


def _ast(source: str = _RW):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_crud_marks_the_report_file_created_issue_499():
    matrix = CRUDMatrixGenerator().analyze(_ast())
    assert {e.file_name: e.crud.as_string() for e in matrix.file_entries} == {
        "RPT-FILE": "C---"
    }


def test_crud_on_the_enterprise_sample_issue_499():
    matrix = CRUDMatrixGenerator().analyze(_ast(_SAMPLE.read_text()))
    crud = {e.file_name: e.crud.as_string() for e in matrix.file_entries}
    assert crud["REPORT-FILE"] == "C---"


def _program_2(sql: str) -> str:
    return program(
        program_id="P",
        working_storage="       01 X PIC X.\n",
        procedure=f"           EXEC SQL {sql}\n           END-EXEC.\n           STOP RUN.\n",
    )


def _parse_2(sql: str):
    result = parse(_program_2(sql), recovery=FAIL_FAST)
    assert result.errors == []
    statements = [
        s for s in result.ast.get_all_statements() if isinstance(s, ExecSQLStatement)
    ]
    assert len(statements) == 1
    return result.ast, statements[0]


@pytest.mark.parametrize(
    "sql, tables, crud",
    [
        ('SELECT X INTO :X FROM "PROD"."CUST"', ["PROD.CUST"], "-R--"),
        ('UPDATE "CUST" SET X = 1', ["CUST"], "--U-"),
        ('INSERT INTO "HIST" (ID) VALUES (1)', ["HIST"], "C---"),
        ('DELETE FROM "CUST" WHERE ID = 1', ["CUST"], "---D"),
    ],
)
def test_delimited_table_names_reach_tables_and_crud_issue_597(sql, tables, crud):
    ast, stmt = _parse_2(sql)
    assert stmt.tables == tables
    matrix = CRUDMatrixGenerator().analyze(ast)
    assert {e.table_name: e.crud.as_string() for e in matrix.table_entries} == {
        tables[0]: crud
    }


def _ast_2(source: str, filename: str = "audit.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=filename)
    assert result.ast is not None, result.errors
    return result.ast


class TestA3OpenModesPerFile:
    """A-A3: `OPEN INPUT IN-FILE OUTPUT OUT-FILE` records each file under
    its own mode group, not the statement's first mode for all files."""

    SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OPENMODES.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'.
           SELECT OUT-FILE ASSIGN TO 'OUT.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(10).
       FD  OUT-FILE.
       01  OUT-REC PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE.
           CLOSE IN-FILE OUT-FILE.
           STOP RUN.
"""

    def test_each_file_gets_its_own_mode(self):
        matrix = CRUDMatrixGenerator().analyze(_ast_2(self.SOURCE))
        modes = {e.file_name: e.open_modes for e in matrix.entries}
        assert modes["IN-FILE"] == ["INPUT"]
        assert modes["OUT-FILE"] == ["OUTPUT"]
