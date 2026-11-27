"""CRUD matrix: SQL and cursor edge cases."""

from lucille.cobol.analysis.crud_matrix import (
    CRUDMatrixGenerator,
)
from tests.cobol._builders import FAIL_FAST, parse, program

# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – SQL: same table with all four DML operations
# ---------------------------------------------------------------------------

_ALL_SQL_OPS_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALLSQL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ID PIC 9(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT ID FROM MYTABLE WHERE ID = :WS-ID
           END-EXEC
           EXEC SQL
               INSERT INTO MYTABLE (ID) VALUES (:WS-ID)
           END-EXEC
           EXEC SQL
               UPDATE MYTABLE SET ID = :WS-ID WHERE ID = :WS-ID
           END-EXEC
           EXEC SQL
               DELETE FROM MYTABLE WHERE ID = :WS-ID
           END-EXEC
           STOP RUN.
"""


class TestSQLAllOperationsOneTable:
    def test_all_crud_flags_set(self):
        result = parse(_ALL_SQL_OPS_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        tables = {e.table_name: e for e in m.table_entries}
        assert "MYTABLE" in tables
        assert tables["MYTABLE"].crud.as_string() == "CRUD"


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – SQL: SELECT with JOIN marks multiple tables as R
# ---------------------------------------------------------------------------

_JOIN_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. JOINPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-STATUS PIC X(6).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT C.NAME, O.AMOUNT
               FROM CUSTOMER C
               JOIN ORDERS O ON C.ID = O.CUST_ID
               WHERE C.STATUS = :WS-STATUS
           END-EXEC
           STOP RUN.
"""


class TestSQLSelectWithJoin:
    def test_both_tables_marked_read(self):
        result = parse(_JOIN_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        tables = {e.table_name: e for e in m.table_entries}
        assert "CUSTOMER" in tables
        assert "ORDERS" in tables
        assert tables["CUSTOMER"].crud.read
        assert tables["ORDERS"].crud.read

    def test_no_create_update_delete_from_select_join(self):
        result = parse(_JOIN_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        tables = {e.table_name: e for e in m.table_entries}
        for table in tables.values():
            assert not table.crud.create
            assert not table.crud.update
            assert not table.crud.delete


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – SQL: non-DML statements produce no table entries
# ---------------------------------------------------------------------------

_NONDML_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NONDML.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL COMMIT WORK END-EXEC
           EXEC SQL ROLLBACK END-EXEC
           EXEC SQL WHENEVER SQLERROR CONTINUE END-EXEC
           EXEC SQL INCLUDE SQLCA END-EXEC
           STOP RUN.
"""


class TestSQLNonDMLStatements:
    def test_commit_rollback_whenever_include_produce_no_entries(self):
        result = parse(_NONDML_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        assert m.table_entries == []
        assert m.file_entries == []


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – Cursor edge cases
# ---------------------------------------------------------------------------

_TWO_CURSORS_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWOCURS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ID  PIC 9(8).
       01 WS-AMT PIC 9(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               DECLARE CUR1 CURSOR FOR
               SELECT ID FROM ORDERS
           END-EXEC
           EXEC SQL
               DECLARE CUR2 CURSOR FOR
               SELECT AMT FROM ORDERS
           END-EXEC
           EXEC SQL
               FETCH CUR1 INTO :WS-ID
           END-EXEC
           EXEC SQL
               FETCH CUR2 INTO :WS-AMT
           END-EXEC
           STOP RUN.
"""


_ORPHAN_CURSOR_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORPHANC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-VAL PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               FETCH ORPHAN-CURSOR INTO :WS-VAL
           END-EXEC
           STOP RUN.
"""


_CURSOR_NO_TABLES_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CNTBL.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               DECLARE DYN-CUR CURSOR FOR STMT1
           END-EXEC
           EXEC SQL
               FETCH DYN-CUR INTO :WS1
           END-EXEC
           STOP RUN.
"""


class TestCursorEdgeCases:
    def test_two_cursors_on_same_table_both_tracked(self):
        result = parse(_TWO_CURSORS_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        tables = {e.table_name: e for e in m.table_entries}
        assert "ORDERS" in tables
        cursors = sorted(tables["ORDERS"].cursors)
        assert "CUR1" in cursors
        assert "CUR2" in cursors

    def test_two_cursors_on_same_table_single_entry(self):
        result = parse(_TWO_CURSORS_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        assert len(m.table_entries) == 1

    def test_fetch_for_undeclared_cursor_no_crash(self):
        result = parse(_ORPHAN_CURSOR_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        assert m.table_entries == []

    def test_declare_cursor_no_tables_no_entry(self):
        """DECLARE CURSOR using a prepared statement name has no FROM tables."""
        result = parse(_CURSOR_NO_TABLES_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        assert m.table_entries == []


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – SQL: a write statement's subquery tables are only read
# ---------------------------------------------------------------------------

_SUBQUERY_WRITES_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBQ.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL DELETE FROM ORDERS
               WHERE CUST_ID IN (SELECT ID FROM CLOSED_CUST)
           END-EXEC
           EXEC SQL UPDATE ACCOUNT SET RATE = 1
               WHERE TIER = (SELECT MAX(TIER) FROM TIERS)
           END-EXEC
           EXEC SQL INSERT INTO ARCHIVE SELECT * FROM HISTORY END-EXEC
           EXEC SQL MERGE INTO BALANCE B USING DAILY_TXN D
               ON B.ID = D.ID
               WHEN MATCHED THEN UPDATE SET B.AMT = D.AMT
               WHEN NOT MATCHED THEN INSERT (ID, AMT) VALUES (D.ID, D.AMT)
           END-EXEC
           EXEC SQL SELECT EXTRACT(YEAR FROM HIRE_DATE) INTO :WS-Y
               FROM EMP
           END-EXEC
           STOP RUN.
"""


class TestSQLWriteSubqueryTables:
    def test_crud_per_table(self):
        result = parse(_SUBQUERY_WRITES_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        crud = {e.table_name: e.crud.as_string() for e in m.table_entries}
        assert crud == {
            "ORDERS": "---D",
            "CLOSED_CUST": "-R--",
            "ACCOUNT": "--U-",
            "TIERS": "-R--",
            "ARCHIVE": "C---",
            "HISTORY": "-R--",
            "BALANCE": "C-U-",
            "DAILY_TXN": "-R--",
            "EMP": "-R--",
        }


# ---------------------------------------------------------------------------
# Regression (2026-09-28): SORT/MERGE USING/GIVING and RELEASE/RETURN
# ---------------------------------------------------------------------------

_SORT_USING_GIVING_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SRTUG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE  ASSIGN TO INFILE.
           SELECT OUT-FILE ASSIGN TO OUTFILE.
           SELECT M2-FILE  ASSIGN TO M2FILE.
           SELECT SRT-FILE ASSIGN TO SORTWK.
           SELECT WRK-FILE ASSIGN TO SORTWK2.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC  PIC X(80).
       FD OUT-FILE.
       01 OUT-REC PIC X(80).
       FD M2-FILE.
       01 M2-REC  PIC X(80).
       SD SRT-FILE.
       01 SRT-REC.
          05 SRT-KEY PIC X(10).
          05 FILLER  PIC X(70).
       SD WRK-FILE.
       01 WRK-REC.
          05 WRK-KEY PIC X(10).
          05 FILLER  PIC X(70).
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SORT SRT-FILE ON ASCENDING KEY SRT-KEY
                USING IN-FILE GIVING OUT-FILE
           MERGE SRT-FILE ON ASCENDING KEY SRT-KEY
                USING IN-FILE M2-FILE GIVING OUT-FILE
           SORT WRK-FILE ON ASCENDING KEY WRK-KEY
                INPUT PROCEDURE IS IN-PROC
                OUTPUT PROCEDURE IS OUT-PROC
           STOP RUN.
       IN-PROC.
           RELEASE WRK-REC.
       OUT-PROC.
           RETURN WRK-FILE AT END MOVE 'Y' TO WS-EOF.
"""


class TestSortMergeFileAccess:
    """A SORT/MERGE reads its USING files and writes its GIVING files
    itself -- no READ/WRITE statement of the program names them -- so they
    used to come out of the matrix as ``----``."""

    def test_crud_per_file(self):
        result = parse(_SORT_USING_GIVING_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        m = CRUDMatrixGenerator().analyze(result.ast)
        crud = {e.file_name: e.crud.as_string() for e in m.file_entries}
        assert crud["IN-FILE"] == "-R--"
        assert crud["M2-FILE"] == "-R--"
        assert crud["OUT-FILE"] == "C---"
        # RELEASE writes the SD work file, RETURN reads it back.
        assert crud["WRK-FILE"] == "CR--"


def _program(ws: str, proc: str) -> str:
    return program(
        program_id="R12SQL",
        working_storage=f"{ws}\n",
        procedure=f"{proc}\n           GOBACK.\n",
    )


def _parse(ws: str, proc: str):  # type: ignore[no-untyped-def]
    result = parse(_program(ws, proc), recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _crud(ast) -> dict[str, str]:  # type: ignore[no-untyped-def]
    matrix = CRUDMatrixGenerator().analyze(ast)
    rows = matrix.to_csv().splitlines()[1:]
    return {row.split(",")[2]: row.split(",")[7] for row in rows if row}


def test_crud_matrix_for_final_table_and_delete_without_from() -> None:
    ast = _parse(
        "       01 W-ID PIC S9(9) COMP.",
        "           EXEC SQL SELECT ID INTO :W-ID\n"
        "             FROM FINAL TABLE (INSERT INTO T8 (A) VALUES (1))\n"
        "           END-EXEC.\n"
        "           EXEC SQL DELETE T11 WHERE A IN\n"
        "             (SELECT A FROM T2) END-EXEC.",
    )
    crud = _crud(ast)
    assert "FINAL" not in crud
    assert "C" in crud["T8"]
    assert crud["T11"] == "---D"
    assert crud["T2"] == "-R--"


def test_scroll_cursor_fetch_reaches_crud_matrix() -> None:
    ast = _parse(
        "       01 W-A PIC X(8).",
        "           EXEC SQL DECLARE C2 INSENSITIVE SCROLL CURSOR FOR\n"
        "             SELECT A FROM T1 END-EXEC.\n"
        "           EXEC SQL FETCH C2 INTO :W-A END-EXEC.",
    )
    matrix = CRUDMatrixGenerator().analyze(ast)
    [entry] = [e for e in matrix.table_entries if e.table_name == "T1"]
    assert entry.cursors == ["C2"]
