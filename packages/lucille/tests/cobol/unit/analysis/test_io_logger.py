"""Unit tests for IOLogger, IOLogReport, and IOOperation.

Tests the IO logging analyzer that extracts all input/output operations
from parsed COBOL programs, covering CALL linkage, EXEC SQL, file I/O,
and console I/O.
"""

import json

import pytest

from lucille.cobol.analysis.io_logger import IOLogger, IOLogReport, IOOperation
from tests.cobol._builders import FAIL_FAST, parse, program


class TestIOOperation:
    """Tests for the IOOperation dataclass."""

    def test_to_dict(self):
        op = IOOperation(
            category="CALL",
            operation="CALL SUBPROG",
            direction="INPUT",
            variables=["WS-PARAM"],
            target="SUBPROG",
            line=10,
            details={"passing_mode": "CONTENT"},
        )
        d = op.to_dict()
        assert d["category"] == "CALL"
        assert d["operation"] == "CALL SUBPROG"
        assert d["direction"] == "INPUT"
        assert d["variables"] == ["WS-PARAM"]
        assert d["target"] == "SUBPROG"
        assert d["line"] == 10
        assert d["details"]["passing_mode"] == "CONTENT"

    def test_defaults(self):
        op = IOOperation(category="SQL", operation="SELECT", direction="OUTPUT")
        assert op.variables == []
        assert op.target is None
        assert op.line is None
        assert op.details == {}


class TestIOLogReport:
    """Tests for the IOLogReport dataclass."""

    def test_empty_report(self):
        report = IOLogReport(program_name="TESTPROG", operations=[])
        assert report.inputs == []
        assert report.outputs == []
        assert report.bidirectional == []
        assert report.calls == []
        assert report.sql_operations == []
        assert report.file_operations == []
        assert report.console_operations == []

    def test_filter_properties(self):
        ops = [
            IOOperation("CALL", "CALL X", "INPUT", ["A"], "X"),
            IOOperation("CALL", "CALL X", "OUTPUT", ["B"], "X"),
            IOOperation("CALL", "CALL X", "BIDIRECTIONAL", ["C"], "X"),
            IOOperation("SQL", "SELECT", "OUTPUT", ["D"], "T1"),
            IOOperation("FILE-IO", "READ", "INPUT", ["E"], "F1"),
            IOOperation("CONSOLE-IO", "DISPLAY", "OUTPUT", ["F"]),
            IOOperation("ENTRY", "ENTRY Y", "BIDIRECTIONAL", ["G"], "Y"),
        ]
        report = IOLogReport(program_name="TEST", operations=ops)

        assert len(report.inputs) == 2  # CALL INPUT + FILE-IO READ
        assert len(report.outputs) == 3  # CALL OUTPUT + SQL + DISPLAY
        assert len(report.bidirectional) == 2  # CALL BIDIR + ENTRY
        assert len(report.calls) == 4  # 3 CALL + 1 ENTRY
        assert len(report.sql_operations) == 1
        assert len(report.file_operations) == 1
        assert len(report.console_operations) == 1

    def test_to_dict_structure(self):
        ops = [
            IOOperation("CALL", "CALL X", "INPUT", ["A"], "X", 10),
        ]
        report = IOLogReport(program_name="MYPROG", operations=ops)
        d = report.to_dict()

        assert d["program_name"] == "MYPROG"
        assert len(d["operations"]) == 1
        assert d["summary"]["total"] == 1
        assert d["summary"]["inputs"] == 1
        assert d["summary"]["outputs"] == 0
        assert d["summary"]["by_category"]["CALL"] == 1

    def test_to_json(self):
        report = IOLogReport(program_name="JSONTEST", operations=[])
        j = report.to_json()
        parsed = json.loads(j)
        assert parsed["program_name"] == "JSONTEST"
        assert parsed["summary"]["total"] == 0


class TestIOLoggerCallStatements:
    """Tests for CALL statement I/O extraction."""

    def test_call_by_reference(self):
        """BY REFERENCE parameters are BIDIRECTIONAL."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PARAM PIC X(10).
       PROCEDURE DIVISION.
           CALL 'SUBPROG' USING BY REFERENCE WS-PARAM.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        call_ops = report.calls
        assert len(call_ops) >= 1
        ref_op = [o for o in call_ops if o.details.get("passing_mode") == "REFERENCE"]
        assert len(ref_op) >= 1
        assert ref_op[0].direction == "BIDIRECTIONAL"
        assert "WS-PARAM" in ref_op[0].variables

    def test_call_by_content(self):
        """BY CONTENT parameters are OUTPUT."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PARAM PIC X(10).
       PROCEDURE DIVISION.
           CALL 'SUBPROG' USING BY CONTENT WS-PARAM.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        call_ops = report.calls
        content_ops = [
            o for o in call_ops if o.details.get("passing_mode") == "CONTENT"
        ]
        assert len(content_ops) >= 1
        assert content_ops[0].direction == "OUTPUT"

    def test_call_by_value(self):
        """BY VALUE parameters are OUTPUT."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NUM PIC 9(5).
       PROCEDURE DIVISION.
           CALL 'SUBPROG' USING BY VALUE WS-NUM.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        call_ops = report.calls
        value_ops = [o for o in call_ops if o.details.get("passing_mode") == "VALUE"]
        assert len(value_ops) >= 1
        assert value_ops[0].direction == "OUTPUT"

    def test_call_returning(self):
        """RETURNING parameter is INPUT."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PARAM PIC X(10).
       01  WS-RESULT PIC 9(5).
       PROCEDURE DIVISION.
           CALL 'SUBPROG' USING WS-PARAM
               RETURNING WS-RESULT.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        call_ops = report.calls
        ret_ops = [o for o in call_ops if o.details.get("passing_mode") == "RETURNING"]
        assert len(ret_ops) >= 1
        assert ret_ops[0].direction == "INPUT"
        assert "WS-RESULT" in ret_ops[0].variables

    def test_call_mixed_modes(self):
        """Multiple parameters with different passing modes."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X(10).
       01  WS-B PIC X(10).
       01  WS-C PIC 9(5).
       01  WS-RET PIC 9(5).
       PROCEDURE DIVISION.
           CALL 'MIXED' USING BY REFERENCE WS-A
                               BY CONTENT WS-B
                               BY VALUE WS-C
               RETURNING WS-RET.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        call_ops = [o for o in report.calls if o.category == "CALL"]
        assert len(call_ops) == 4  # 3 USING + 1 RETURNING

        modes = {o.details["passing_mode"]: o.direction for o in call_ops}
        assert modes["REFERENCE"] == "BIDIRECTIONAL"
        assert modes["CONTENT"] == "OUTPUT"
        assert modes["VALUE"] == "OUTPUT"
        assert modes["RETURNING"] == "INPUT"

    def test_call_target_program_name(self):
        """Target is set to the called program name."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(10).
       PROCEDURE DIVISION.
           CALL 'MY-SUBPROG' USING WS-X.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        assert len(report.calls) >= 1
        assert report.calls[0].target == "MY-SUBPROG"
        assert "CALL MY-SUBPROG" in report.calls[0].operation

    def test_call_no_parameters(self):
        """A CALL with no USING or RETURNING still appears in the report."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTCALL.
       PROCEDURE DIVISION.
           CALL 'CLEANUP'.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        call_ops = [o for o in report.calls if o.category == "CALL"]
        assert len(call_ops) >= 1
        assert call_ops[0].target == "CLEANUP"
        assert call_ops[0].direction == "BIDIRECTIONAL"
        assert call_ops[0].variables == []


class TestIOLoggerEntryStatements:
    """Tests for ENTRY statement I/O extraction."""

    def test_entry_no_parameters(self):
        """An ENTRY with no USING still appears in the report."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTENTRY.
       PROCEDURE DIVISION.
           ENTRY 'ALTENTRY'.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        entry_ops = [o for o in report.calls if o.category == "ENTRY"]
        assert len(entry_ops) >= 1
        assert entry_ops[0].target == "ALTENTRY"
        assert entry_ops[0].direction == "BIDIRECTIONAL"
        assert entry_ops[0].variables == []

    def test_entry_parameters_bidirectional(self):
        """ENTRY parameters are BIDIRECTIONAL (linkage section)."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTENTRY.
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING WS-PCB1 WS-PCB2.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        entry_ops = [o for o in report.calls if o.category == "ENTRY"]
        assert len(entry_ops) >= 1
        for op in entry_ops:
            assert op.direction == "BIDIRECTIONAL"
            assert op.target == "DLITCBL"


class TestIOLoggerSQLStatements:
    """Tests for EXEC SQL I/O extraction."""

    def test_sql_select_into(self):
        """SELECT INTO extracts input variables and output host variables."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NAME PIC X(30).
       01  WS-ID   PIC 9(5).
       PROCEDURE DIVISION.
           EXEC SQL
               SELECT NAME INTO :WS-NAME
               FROM EMPLOYEE
               WHERE EMP-ID = :WS-ID
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        sql_ops = report.sql_operations
        assert len(sql_ops) >= 1

        received_ops = [o for o in sql_ops if o.direction == "INPUT"]
        assert len(received_ops) >= 1
        assert "WS-NAME" in received_ops[0].variables

        sent_ops = [o for o in sql_ops if o.direction == "OUTPUT"]
        assert len(sent_ops) >= 1
        assert "WS-ID" in sent_ops[0].variables

    def test_sql_insert(self):
        """INSERT with host variables extracts inputs."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NAME PIC X(30).
       01  WS-DEPT PIC X(10).
       PROCEDURE DIVISION.
           EXEC SQL
               INSERT INTO EMPLOYEE (NAME, DEPT)
               VALUES (:WS-NAME, :WS-DEPT)
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        sql_ops = report.sql_operations
        sent_ops = [o for o in sql_ops if o.direction == "OUTPUT"]
        assert len(sent_ops) >= 1
        vars_found = sent_ops[0].variables
        assert "WS-NAME" in vars_found
        assert "WS-DEPT" in vars_found

    def test_sql_details_include_type_and_tables(self):
        """SQL operations include sql_type and tables in details."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLTEST.
       PROCEDURE DIVISION.
           EXEC SQL
               SELECT NAME INTO :WS-NAME
               FROM EMPLOYEE
               WHERE ID = :WS-ID
           END-EXEC.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        sql_ops = report.sql_operations
        assert len(sql_ops) >= 1
        details = sql_ops[0].details
        assert details["sql_type"] == "SELECT"
        assert "EMPLOYEE" in details.get("tables", [])


class TestIOLoggerFileIO:
    """Tests for file I/O extraction."""

    def test_read_statement(self):
        """READ is INPUT from file."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILETEST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUSTOMER-FILE ASSIGN TO 'CUST.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  CUSTOMER-FILE.
       01  CUST-RECORD PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-RECORD PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT CUSTOMER-FILE.
           READ CUSTOMER-FILE INTO WS-RECORD
               AT END DISPLAY 'END OF FILE'
           END-READ.
           CLOSE CUSTOMER-FILE.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        file_ops = report.file_operations
        read_ops = [o for o in file_ops if o.operation == "READ"]
        assert len(read_ops) >= 1
        assert read_ops[0].direction == "INPUT"
        assert read_ops[0].target == "CUSTOMER-FILE"

    def test_write_statement(self):
        """WRITE is OUTPUT to file."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILETEST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO 'OUT.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-RECORD PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-DATA PIC X(80).
       PROCEDURE DIVISION.
           OPEN OUTPUT OUT-FILE.
           WRITE OUT-RECORD FROM WS-DATA.
           CLOSE OUT-FILE.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        file_ops = report.file_operations
        write_ops = [o for o in file_ops if o.operation == "WRITE"]
        assert len(write_ops) >= 1
        assert write_ops[0].direction == "OUTPUT"

    def test_open_modes(self):
        """OPEN modes map to correct directions."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILETEST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'.
           SELECT OUT-FILE ASSIGN TO 'OUT.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(80).
       FD  OUT-FILE.
       01  OUT-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT IN-FILE.
           OPEN OUTPUT OUT-FILE.
           CLOSE IN-FILE.
           CLOSE OUT-FILE.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        file_ops = report.file_operations
        open_ops = [o for o in file_ops if o.operation.startswith("OPEN")]

        open_input = [o for o in open_ops if "INPUT" in o.operation]
        open_output = [o for o in open_ops if "OUTPUT" in o.operation]

        if open_input:
            assert open_input[0].direction == "INPUT"
        if open_output:
            assert open_output[0].direction == "OUTPUT"

    def test_close_statement(self):
        """CLOSE is BIDIRECTIONAL."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILETEST.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MY-FILE ASSIGN TO 'DATA.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  MY-FILE.
       01  MY-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT MY-FILE.
           CLOSE MY-FILE.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        file_ops = report.file_operations
        close_ops = [o for o in file_ops if o.operation == "CLOSE"]
        assert len(close_ops) >= 1
        assert close_ops[0].direction == "BIDIRECTIONAL"


class TestIOLoggerConsoleIO:
    """Tests for ACCEPT and DISPLAY I/O extraction."""

    def test_accept_is_input(self):
        """ACCEPT is INPUT."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONSTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-INPUT PIC X(20).
       PROCEDURE DIVISION.
           ACCEPT WS-INPUT.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        console_ops = report.console_operations
        accept_ops = [o for o in console_ops if o.operation == "ACCEPT"]
        assert len(accept_ops) >= 1
        assert accept_ops[0].direction == "INPUT"

    def test_display_is_output(self):
        """DISPLAY is OUTPUT."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONSTEST.
       PROCEDURE DIVISION.
           DISPLAY 'HELLO WORLD'.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        console_ops = report.console_operations
        display_ops = [o for o in console_ops if o.operation == "DISPLAY"]
        assert len(display_ops) >= 1
        assert display_ops[0].direction == "OUTPUT"


class TestIOLoggerCombined:
    """Tests for programs with multiple I/O types."""

    def test_combined_program(self):
        """A program with CALL, SQL, file I/O, and DISPLAY."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMBINED.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'INPUT.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-DATA PIC X(80).
       01  WS-NAME PIC X(30).
       01  WS-ID   PIC 9(5).
       PROCEDURE DIVISION.
           OPEN INPUT IN-FILE.
           READ IN-FILE INTO WS-DATA
               AT END DISPLAY 'EOF'
           END-READ.
           CALL 'PROCESS' USING BY REFERENCE WS-DATA.
           EXEC SQL
               SELECT NAME INTO :WS-NAME
               FROM CUSTOMER
               WHERE CUST-ID = :WS-ID
           END-EXEC.
           DISPLAY WS-NAME.
           CLOSE IN-FILE.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        assert len(report.operations) >= 4
        assert len(report.file_operations) >= 2  # OPEN + READ + CLOSE
        assert len(report.calls) >= 1
        assert len(report.sql_operations) >= 1
        assert len(report.console_operations) >= 1

    def test_report_program_name(self):
        """Report captures the program name."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MYPROG.
       PROCEDURE DIVISION.
           DISPLAY 'HI'.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)
        assert report.program_name == "MYPROG"

    def test_to_json_roundtrip(self):
        """to_json produces valid JSON that can be parsed back."""
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. JSONTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(10).
       PROCEDURE DIVISION.
           CALL 'SUB1' USING WS-X.
           DISPLAY 'DONE'.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        logger = IOLogger()
        report = logger.analyze(result.ast)

        j = report.to_json()
        parsed = json.loads(j)
        assert parsed["program_name"] == "JSONTEST"
        assert isinstance(parsed["operations"], list)
        assert isinstance(parsed["summary"], dict)


class TestIOLoggerReuse:
    """Tests that the analyzer can be reused across multiple programs."""

    def test_reuse_analyzer(self):
        """Calling analyze() twice resets state."""
        src1 = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG1.
       PROCEDURE DIVISION.
           DISPLAY 'A'.
           STOP RUN.
        """
        src2 = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X(10).
       PROCEDURE DIVISION.
           CALL 'SUB' USING WS-X.
           STOP RUN.
        """
        logger = IOLogger()

        r1 = parse(src1, recovery=FAIL_FAST)
        assert r1.ast is not None
        report1 = logger.analyze(r1.ast)

        r2 = parse(src2, recovery=FAIL_FAST)
        assert r2.ast is not None
        report2 = logger.analyze(r2.ast)

        assert report1.program_name == "PROG1"
        assert report2.program_name == "PROG2"
        # report2 should not contain operations from report1
        assert all(o.category != "CONSOLE-IO" for o in report2.operations)


def test_directions_share_the_program_point_of_view():
    """#912: data the program receives is INPUT whatever it comes from (a
    file, DB2, a callee); data it sends is OUTPUT."""
    result = parse(
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POV.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTF.
       DATA DIVISION.
       FILE SECTION.
       FD CUST-FILE.
       01 CUST-REC PIC X(20).
       WORKING-STORAGE SECTION.
       01 WS-NAME PIC X(20).
       01 WS-ID PIC 9(4).
       01 WS-RATE PIC 9(4).
       PROCEDURE DIVISION.
           READ CUST-FILE INTO WS-NAME
           EXEC SQL SELECT NAME INTO :WS-NAME FROM CUSTOMER
                WHERE ID = :WS-ID END-EXEC
           CALL 'GETRATE' USING BY CONTENT WS-ID RETURNING WS-RATE
           DISPLAY WS-NAME
           STOP RUN.
    """,
        recovery=FAIL_FAST,
    )
    assert result.ast is not None
    report = IOLogger().analyze(result.ast)
    received = {(o.category, v) for o in report.inputs for v in o.variables}
    sent = {(o.category, v) for o in report.outputs for v in o.variables}
    assert {
        ("FILE-IO", "WS-NAME"),
        ("SQL", "WS-NAME"),
        ("CALL", "WS-RATE"),
    } <= received
    assert {("SQL", "WS-ID"), ("CALL", "WS-ID"), ("CONSOLE-IO", "WS-NAME")} <= sent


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


# ---------------------------------------------------------------------------
# io_logger: SET :hv = ... writes the host variable
# ---------------------------------------------------------------------------


def test_sql_set_assignment_target_is_input() -> None:
    ast = _parse(
        "       01 WS-X PIC X(26).\n       01 WS-Y PIC X(26).",
        "           EXEC SQL SET :WS-X = CURRENT TIMESTAMP END-EXEC.\n"
        "           EXEC SQL SET :WS-Y = :WS-X END-EXEC.",
    )
    ops = IOLogger().analyze(ast).sql_operations
    by_line = {}
    for op in ops:
        by_line.setdefault(op.line, []).append((op.direction, op.variables))
    assert sorted(by_line.values()) == [
        [("INPUT", ["WS-X"])],
        [("INPUT", ["WS-Y"]), ("OUTPUT", ["WS-X"])],
    ]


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


@pytest.mark.unit
def test_io_logger_covers_the_outer_unit_only_issue_87(outer) -> None:
    operations = IOLogger().analyze(outer).operations
    assert not [op for op in operations if "IN-F" in str(op)]
    everything = IOLogger(include_contained=True).analyze(outer).operations
    assert [op for op in everything if "IN-F" in str(op)]


# Regression tests for issue #573: IOLogger's REWRITE FROM and plain READ.
#
# ``REWRITE rec FROM item`` logged the record instead of ``item`` (WRITE already
# logged the FROM item), and ``READ file`` with no INTO logged no variables at
# all, because READ never sets ``record_name`` and the FD's records were never
# looked up.

_SRC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IO573.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'
               ORGANIZATION IS SEQUENTIAL.
           SELECT F2 ASSIGN TO 'F2.DAT'
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD F1.
       01 R1.
          05 K1 PIC X(4).
       01 R1-ALT PIC X(4).
       FD F2.
       01 R2 PIC X(4).
       WORKING-STORAGE SECTION.
       01 WS-X PIC X(4).
       01 WS-Y PIC X(4).
       PROCEDURE DIVISION.
           OPEN I-O F1 INPUT F2
           READ F1
           READ F2 INTO WS-Y
           REWRITE R1 FROM WS-X
           REWRITE R1
           WRITE R1 FROM WS-X
           CLOSE F1 F2
           GOBACK.
"""


def _ops(operation: str):
    result = parse(_SRC, recovery=FAIL_FAST)
    assert result.errors == []
    report = IOLogger().analyze(result.ast)
    return [op for op in report.operations if op.operation == operation]


def test_rewrite_from_logs_the_from_item_like_write_issue_573():
    rewrite_from, rewrite_plain = _ops("REWRITE")
    assert rewrite_from.variables == ["WS-X"]
    assert rewrite_from.details == {"from_clause": "WS-X"}
    assert rewrite_from.target == "F1"
    (write,) = _ops("WRITE")
    assert rewrite_from.variables == write.variables


def test_rewrite_without_from_still_logs_the_record_issue_573():
    _, rewrite_plain = _ops("REWRITE")
    assert rewrite_plain.variables == ["R1"]
    assert rewrite_plain.details == {"from_clause": None}


def test_read_without_into_logs_the_fd_records_issue_573():
    read_f1, read_f2 = _ops("READ")
    assert read_f1.target == "F1"
    # every 01 under the FD shares the record area the READ fills
    assert read_f1.variables == ["R1", "R1-ALT"]


def test_read_into_still_logs_the_into_target_issue_573():
    _, read_f2 = _ops("READ")
    assert read_f2.variables == ["WS-Y"]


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


def test_iologger_logs_each_verb_as_a_write_issue_499():
    ops = [
        (o.operation, o.target, o.details.get("verb"))
        for o in IOLogger().analyze(_ast()).operations
        if o.category == "FILE-IO"
    ]
    assert ("WRITE", "RPT-FILE", "INITIATE") in ops
    assert ("WRITE", "RPT-FILE", "GENERATE") in ops
    assert ("WRITE", "RPT-FILE", "TERMINATE") in ops


def _fixed(body: str) -> str:
    return "".join(f"       {line}\n" for line in body.strip("\n").splitlines())


def _parse_2(body: str):
    result = parse(_fixed(body), recovery=FAIL_FAST, filename="review.cbl")
    assert not result.errors, [str(e) for e in result.errors]
    assert result.ast is not None
    return result.ast


# ---------------------------------------------------------------------------
# 8. IOLogger: per-file OPEN mode, WRITE/REWRITE target
# ---------------------------------------------------------------------------


class TestFinding8IOLoggerModesAndTargets:
    PROGRAM = """
IDENTIFICATION DIVISION.
PROGRAM-ID. IOL.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-FILE ASSIGN TO INFILE.
    SELECT OUT-FILE ASSIGN TO OUTFILE.
DATA DIVISION.
FILE SECTION.
FD  IN-FILE.
01  IN-REC            PIC X(80).
FD  OUT-FILE.
01  OUT-REC           PIC X(80).
PROCEDURE DIVISION.
0000-MAIN.
    OPEN INPUT IN-FILE OUTPUT OUT-FILE.
    READ IN-FILE.
    WRITE OUT-REC FROM IN-REC.
    REWRITE OUT-REC.
    CLOSE IN-FILE OUT-FILE.
    STOP RUN.
"""

    def test_open_mode_is_per_file(self):
        report = IOLogger().analyze(_parse_2(self.PROGRAM))
        opens = {
            op.target: (op.operation, op.direction)
            for op in report.operations
            if op.operation.startswith("OPEN")
        }
        assert opens == {
            "IN-FILE": ("OPEN INPUT", "INPUT"),
            "OUT-FILE": ("OPEN OUTPUT", "OUTPUT"),
        }

    def test_write_and_rewrite_target_the_record_file(self):
        report = IOLogger().analyze(_parse_2(self.PROGRAM))
        targets = {
            op.operation: op.target
            for op in report.operations
            if op.operation in ("WRITE", "REWRITE")
        }
        assert targets == {"WRITE": "OUT-FILE", "REWRITE": "OUT-FILE"}
