"""CRUD matrix generator: files, SQL, cursors and open modes."""

import pytest

from lucille.cobol.analysis.crud_matrix import (
    CRUDMatrixGenerator,
)
from tests.cobol._builders import FAIL_FAST, parse

# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – file CRUD
# ---------------------------------------------------------------------------

_FILE_CRUD_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILECRUD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUSTOMER-FILE
               ASSIGN TO 'CUST.DAT'
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS CUST-KEY
               FILE STATUS IS WS-STATUS.
           SELECT REPORT-FILE
               ASSIGN TO 'REPORT.TXT'
               ORGANIZATION IS SEQUENTIAL
               ACCESS MODE IS SEQUENTIAL
               FILE STATUS IS WS-RPT-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD CUSTOMER-FILE.
       01 CUSTOMER-RECORD.
          05 CUST-KEY     PIC 9(8).
          05 CUST-NAME    PIC X(30).
       FD REPORT-FILE.
       01 REPORT-RECORD  PIC X(132).
       WORKING-STORAGE SECTION.
       01 WS-STATUS       PIC XX.
       01 WS-RPT-STATUS   PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUSTOMER-FILE
           OPEN OUTPUT REPORT-FILE
           READ CUSTOMER-FILE
               AT END MOVE 'Y' TO WS-STATUS
           END-READ
           WRITE REPORT-RECORD FROM CUSTOMER-RECORD
           REWRITE CUSTOMER-RECORD
           DELETE CUSTOMER-FILE RECORD
           CLOSE CUSTOMER-FILE
           CLOSE REPORT-FILE
           STOP RUN.
"""


class TestCRUDMatrixGeneratorFiles:
    @pytest.fixture(autouse=True)
    def _parse(self):
        result = parse(_FILE_CRUD_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        gen = CRUDMatrixGenerator()
        self.matrix = gen.analyze(result.ast)

    def test_customer_file_crud(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert "CUSTOMER-FILE" in files
        cf = files["CUSTOMER-FILE"]
        assert cf.crud.read, "READ should set R"
        assert cf.crud.update, "REWRITE should set U"
        assert cf.crud.delete, "DELETE should set D"
        # No WRITE to CUSTOMER-FILE
        assert not cf.crud.create

    def test_report_file_create(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert "REPORT-FILE" in files
        rf = files["REPORT-FILE"]
        assert rf.crud.create, "WRITE should set C"
        assert not rf.crud.read
        assert not rf.crud.update
        assert not rf.crud.delete

    def test_open_modes_tracked(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        cf = files["CUSTOMER-FILE"]
        assert "INPUT" in cf.open_modes
        rf = files["REPORT-FILE"]
        assert "OUTPUT" in rf.open_modes

    def test_file_metadata_from_select(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        cf = files["CUSTOMER-FILE"]
        assert cf.organization == "INDEXED"
        assert cf.access_mode == "DYNAMIC"

    def test_no_table_entries(self):
        assert self.matrix.table_entries == []

    def test_crud_string(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert files["CUSTOMER-FILE"].crud.as_string() == "-RUD"


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – SQL CRUD
# ---------------------------------------------------------------------------

_SQL_CRUD_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLCRUD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-CUST-ID    PIC 9(8).
       01 WS-CUST-NAME  PIC X(30).
       01 WS-SQLCODE    PIC S9(9) COMP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT CUST_NAME INTO :WS-CUST-NAME
               FROM CUSTOMER
               WHERE CUST_ID = :WS-CUST-ID
           END-EXEC
           EXEC SQL
               INSERT INTO ORDERS (ORD_ID, CUST_ID)
               VALUES (:WS-CUST-ID, :WS-CUST-ID)
           END-EXEC
           EXEC SQL
               UPDATE CUSTOMER SET CUST_NAME = :WS-CUST-NAME
               WHERE CUST_ID = :WS-CUST-ID
           END-EXEC
           EXEC SQL
               DELETE FROM AUDIT_LOG
               WHERE CUST_ID = :WS-CUST-ID
           END-EXEC
           STOP RUN.
"""


class TestCRUDMatrixGeneratorSQL:
    @pytest.fixture(autouse=True)
    def _parse(self):
        result = parse(_SQL_CRUD_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        gen = CRUDMatrixGenerator()
        self.matrix = gen.analyze(result.ast)

    def test_customer_read_and_update(self):
        tables = {e.table_name: e for e in self.matrix.table_entries}
        assert "CUSTOMER" in tables
        ct = tables["CUSTOMER"]
        assert ct.crud.read, "SELECT should mark R"
        assert ct.crud.update, "UPDATE should mark U"
        assert not ct.crud.create
        assert not ct.crud.delete

    def test_orders_create(self):
        tables = {e.table_name: e for e in self.matrix.table_entries}
        assert "ORDERS" in tables
        assert tables["ORDERS"].crud.create
        assert not tables["ORDERS"].crud.read

    def test_audit_log_delete(self):
        tables = {e.table_name: e for e in self.matrix.table_entries}
        assert "AUDIT_LOG" in tables
        assert tables["AUDIT_LOG"].crud.delete
        assert not tables["AUDIT_LOG"].crud.create

    def test_no_file_entries(self):
        assert self.matrix.file_entries == []

    def test_program_name_set(self):
        assert self.matrix.program_name == "SQLCRUD"


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – DECLARE CURSOR + FETCH
# ---------------------------------------------------------------------------

_CURSOR_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CURSTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ORD-ID   PIC 9(8).
       01 WS-ORD-AMT  PIC 9(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               DECLARE ORDER-CURSOR CURSOR FOR
               SELECT ORD_ID, ORD_AMOUNT FROM ORDERS
               WHERE STATUS = 'OPEN'
           END-EXEC
           EXEC SQL
               OPEN ORDER-CURSOR
           END-EXEC
           EXEC SQL
               FETCH ORDER-CURSOR INTO :WS-ORD-ID, :WS-ORD-AMT
           END-EXEC
           EXEC SQL
               CLOSE ORDER-CURSOR
           END-EXEC
           STOP RUN.
"""


class TestCRUDMatrixGeneratorCursor:
    @pytest.fixture(autouse=True)
    def _parse(self):
        result = parse(_CURSOR_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        gen = CRUDMatrixGenerator()
        self.matrix = gen.analyze(result.ast)

    def test_orders_read_via_cursor(self):
        tables = {e.table_name: e for e in self.matrix.table_entries}
        assert "ORDERS" in tables
        ot = tables["ORDERS"]
        assert ot.crud.read, "DECLARE CURSOR + FETCH should mark R"
        assert not ot.crud.create
        assert not ot.crud.update
        assert not ot.crud.delete

    def test_cursor_name_tracked(self):
        tables = {e.table_name: e for e in self.matrix.table_entries}
        ot = tables["ORDERS"]
        assert "ORDER-CURSOR" in ot.cursors


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – empty / no-IO program
# ---------------------------------------------------------------------------

_EMPTY_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOOP.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'Hello'.
           STOP RUN.
"""


class TestCRUDMatrixGeneratorEmpty:
    def test_empty_program_returns_empty_matrix(self):
        result = parse(_EMPTY_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        gen = CRUDMatrixGenerator()
        matrix = gen.analyze(result.ast)
        assert matrix.file_entries == []
        assert matrix.table_entries == []
        assert matrix.program_name == "NOOP"


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – mixed file + SQL
# ---------------------------------------------------------------------------

_MIXED_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MIXED.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRANS-FILE
               ASSIGN TO 'TRANS.DAT'
               ORGANIZATION IS SEQUENTIAL
               ACCESS MODE IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD TRANS-FILE.
       01 TRANS-RECORD PIC X(80).
       WORKING-STORAGE SECTION.
       01 WS-AMOUNT PIC 9(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT TRANS-FILE
           READ TRANS-FILE AT END STOP RUN END-READ
           EXEC SQL
               INSERT INTO TRANSACTION_LOG (AMOUNT)
               VALUES (:WS-AMOUNT)
           END-EXEC
           CLOSE TRANS-FILE
           STOP RUN.
"""


class TestCRUDMatrixGeneratorMixed:
    @pytest.fixture(autouse=True)
    def _parse(self):
        result = parse(_MIXED_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        gen = CRUDMatrixGenerator()
        self.matrix = gen.analyze(result.ast)

    def test_file_read(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert "TRANS-FILE" in files
        assert files["TRANS-FILE"].crud.read
        assert not files["TRANS-FILE"].crud.create

    def test_table_create(self):
        tables = {e.table_name: e for e in self.matrix.table_entries}
        assert "TRANSACTION_LOG" in tables
        assert tables["TRANSACTION_LOG"].crud.create

    def test_csv_has_both_resource_types(self):
        csv_text = self.matrix.to_csv()
        assert "FILE" in csv_text
        assert "TABLE" in csv_text

    def test_reanalyze_is_idempotent(self):
        """Calling analyze() twice on same generator resets state."""
        result = parse(_MIXED_SOURCE, recovery=FAIL_FAST)
        gen = CRUDMatrixGenerator()
        m1 = gen.analyze(result.ast)
        m2 = gen.analyze(result.ast)
        assert len(m1.file_entries) == len(m2.file_entries)
        assert len(m1.table_entries) == len(m2.table_entries)


# ---------------------------------------------------------------------------
# CRUDMatrixGenerator – multiple OPEN modes on same file
# ---------------------------------------------------------------------------

_MULTI_OPEN_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MULTIOPEN.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MASTER-FILE
               ASSIGN TO 'MASTER.DAT'
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC.
       DATA DIVISION.
       FILE SECTION.
       FD MASTER-FILE.
       01 MASTER-RECORD.
          05 MASTER-KEY PIC 9(8).
       WORKING-STORAGE SECTION.
       PROCEDURE DIVISION.
       INIT-PARA.
           OPEN I-O MASTER-FILE
           READ MASTER-FILE AT END STOP RUN END-READ
           REWRITE MASTER-RECORD
           DELETE MASTER-FILE RECORD
           WRITE MASTER-RECORD
           CLOSE MASTER-FILE
           STOP RUN.
"""


class TestMultipleOpenModes:
    @pytest.fixture(autouse=True)
    def _parse(self):
        result = parse(_MULTI_OPEN_SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        gen = CRUDMatrixGenerator()
        self.matrix = gen.analyze(result.ast)

    def test_all_crud_set(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        mf = files["MASTER-FILE"]
        assert mf.crud.create
        assert mf.crud.read
        assert mf.crud.update
        assert mf.crud.delete
        assert mf.crud.as_string() == "CRUD"

    def test_io_open_mode_tracked(self):
        files = {e.file_name: e for e in self.matrix.file_entries}
        assert "I-O" in files["MASTER-FILE"].open_modes


# ---------------------------------------------------------------------------
# Public API import
# ---------------------------------------------------------------------------


def test_public_api_imports():
    """CRUDMatrixGenerator and friends are importable from lucille.cobol."""
    from lucille.cobol import (
        CRUDFlags,
        CRUDMatrix,
        CRUDMatrixGenerator,
        FileEntry,
        TableEntry,
    )

    assert CRUDMatrixGenerator is not None
    assert CRUDMatrix is not None
    assert CRUDFlags is not None
    assert FileEntry is not None
    assert TableEntry is not None
