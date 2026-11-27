"""Cross-reference analyzer: the role each reference gets."""

from lucille.cobol.analysis.xref import (
    KIND_DATA_ITEM,
    KIND_FILE,
    KIND_PARAGRAPH,
    ROLE_CALL_ARGUMENT,
    ROLE_CONDITION,
    ROLE_FILE_OPERATION,
    ROLE_GOTO,
    ROLE_HOST_VARIABLE,
    ROLE_PERFORM,
    ROLE_READ,
    ROLE_SUBSCRIPT,
    ROLE_WRITE,
    XREF_ROLES,
    XrefAnalyzer,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements.call import CallParameter, CallStatement
from lucille.cobol.models.statements.control import GoStatement, PerformStatement
from tests.cobol.unit.analysis.xref._helpers import (
    _analyze_source,
    _data_item,
    _make_program,
    _move,
    _roles,
)

LOC = SourceLocation(20, 12)


# ---------------------------------------------------------------------------
# Roles: read vs write
# ---------------------------------------------------------------------------


def test_move_separates_read_and_write_roles():
    prog = _make_program(
        [("MAIN-PARA", [_move("WS-SOURCE", "WS-TARGET")])],
        data_items=[_data_item("WS-SOURCE", line=5), _data_item("WS-TARGET", line=6)],
    )
    report = XrefAnalyzer().analyze(prog)

    assert _roles(report, "WS-SOURCE") == [ROLE_READ]
    assert _roles(report, "WS-TARGET") == [ROLE_WRITE]


def test_move_reference_carries_location_statement_and_context():
    prog = _make_program(
        [("MAIN-PARA", [_move("WS-A", "WS-B", line=42)])],
        data_items=[_data_item("WS-A"), _data_item("WS-B")],
    )
    report = XrefAnalyzer().analyze(prog)

    ref = report.entry_for("WS-A").references[0]
    assert ref.location.line == 42
    assert ref.location.column == 12
    assert ref.statement == "MoveStatement"
    assert ref.context == "MAIN-PARA"
    assert ref.role in XREF_ROLES


def test_move_multiple_targets_all_written():
    prog = _make_program(
        [("MAIN-PARA", [_move("WS-A", "WS-B", "WS-C")])],
        data_items=[_data_item("WS-A"), _data_item("WS-B"), _data_item("WS-C")],
    )
    report = XrefAnalyzer().analyze(prog)

    assert _roles(report, "WS-B") == [ROLE_WRITE]
    assert _roles(report, "WS-C") == [ROLE_WRITE]


def test_arithmetic_roles_from_source():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A  PIC 9(4).
       01  WS-B  PIC 9(4).
       01  WS-TOTAL PIC 9(6).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD WS-A TO WS-B
           ADD WS-A WS-B GIVING WS-TOTAL
           STOP RUN.
""")
    assert _roles(report, "WS-TOTAL") == [ROLE_WRITE]
    assert ROLE_READ in _roles(report, "WS-A")
    # `ADD WS-A TO WS-B` writes WS-B; the second statement reads it.
    assert set(_roles(report, "WS-B")) == {ROLE_WRITE, ROLE_READ}


def test_arithmetic_target_recorded_once_per_statement():
    """`target` and `targets` hold the same operand -- one reference per
    role, not two. The accumulating target is both read and written."""
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COUNT PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD 1 TO WS-COUNT
           STOP RUN.
""")
    assert sorted(_roles(report, "WS-COUNT")) == sorted([ROLE_READ, ROLE_WRITE])


def test_compute_target_is_write_and_operands_are_read():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A  PIC 9(4).
       01  WS-B  PIC 9(4).
       01  WS-C  PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           COMPUTE WS-C = WS-A + WS-B
           STOP RUN.
""")
    assert _roles(report, "WS-C") == [ROLE_WRITE]
    assert _roles(report, "WS-A") == [ROLE_READ]
    assert _roles(report, "WS-B") == [ROLE_READ]


def test_string_unstring_and_inspect_roles():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PART  PIC X(10).
       01  WS-TEXT  PIC X(30).
       01  WS-PTR   PIC 9(4).
       01  WS-COUNT PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STRING WS-PART DELIMITED BY SIZE INTO WS-TEXT
               WITH POINTER WS-PTR
           END-STRING
           UNSTRING WS-TEXT DELIMITED BY ',' INTO WS-PART
           END-UNSTRING
           INSPECT WS-TEXT TALLYING WS-COUNT FOR ALL 'A'
           STOP RUN.
""")
    assert ROLE_WRITE in _roles(report, "WS-TEXT")  # STRING INTO
    assert ROLE_READ in _roles(report, "WS-TEXT")  # UNSTRING source / INSPECT
    assert ROLE_READ in _roles(report, "WS-PART")  # STRING source
    assert ROLE_WRITE in _roles(report, "WS-PART")  # UNSTRING INTO
    # POINTER and TALLYING counters are advanced from their current value:
    # read *and* written (#269).
    assert sorted(_roles(report, "WS-PTR")) == sorted([ROLE_READ, ROLE_WRITE])
    assert sorted(_roles(report, "WS-COUNT")) == sorted([ROLE_READ, ROLE_WRITE])


def test_counters_pointers_and_inspect_targets_are_read_write():
    # Issue #269: each of these was recorded write-only.
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RW.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SRC   PIC X(30).
       01  WS-PART  PIC X(10).
       01  WS-UPTR  PIC 9(4).
       01  WS-UTAL  PIC 9(4).
       01  WS-UCNT  PIC 9(4).
       01  WS-REP   PIC X(10).
       01  WS-CONV  PIC X(10).
       01  WS-TR    PIC X(10).
       01  WS-TRCNT PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           UNSTRING WS-SRC DELIMITED BY ',' INTO WS-PART
               COUNT IN WS-UCNT
               WITH POINTER WS-UPTR TALLYING IN WS-UTAL
           END-UNSTRING
           INSPECT WS-REP REPLACING ALL 'A' BY 'B'
           INSPECT WS-CONV CONVERTING 'abc' TO 'ABC'
           INSPECT WS-TR TALLYING WS-TRCNT FOR ALL 'A'
               REPLACING ALL 'A' BY 'B'
           STOP RUN.
""")
    both = sorted([ROLE_READ, ROLE_WRITE])
    for name in ("WS-UPTR", "WS-UTAL", "WS-REP", "WS-CONV", "WS-TR", "WS-TRCNT"):
        assert sorted(_roles(report, name)) == both, name
    # COUNT IN only stores the length: still write-only.
    assert _roles(report, "WS-UCNT") == [ROLE_WRITE]


def test_accept_and_display_roles():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN   PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-IN
           DISPLAY WS-IN
           STOP RUN.
""")
    assert set(_roles(report, "WS-IN")) == {ROLE_WRITE, ROLE_READ}


# ---------------------------------------------------------------------------
# Roles: condition / subscript
# ---------------------------------------------------------------------------


def test_if_condition_operands_get_condition_role():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COND.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A  PIC 9(4).
       01  WS-B  PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A > WS-B
               DISPLAY 'BIG'
           END-IF
           STOP RUN.
""")
    assert _roles(report, "WS-A") == [ROLE_CONDITION]
    assert _roles(report, "WS-B") == [ROLE_CONDITION]


def test_perform_until_guard_is_a_condition():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PU.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IDX  PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM UNTIL WS-IDX > 10
               ADD 1 TO WS-IDX
           END-PERFORM
           STOP RUN.
""")
    assert ROLE_CONDITION in _roles(report, "WS-IDX")


def test_evaluate_subject_is_a_condition():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CODE  PIC X.
       01  WS-OUT   PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE WS-CODE
               WHEN 'A' MOVE 'X' TO WS-OUT
               WHEN OTHER MOVE 'Y' TO WS-OUT
           END-EVALUATE
           STOP RUN.
""")
    assert _roles(report, "WS-CODE") == [ROLE_CONDITION]
    assert set(_roles(report, "WS-OUT")) == {ROLE_WRITE}


def test_subscript_role_from_a_table_reference():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IDX  PIC 9(4).
       01  WS-NAME PIC X(5).
       01  WS-TBL.
           05  WS-ENTRY OCCURS 10 TIMES PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-ENTRY (WS-IDX) TO WS-NAME
           STOP RUN.
""")
    assert _roles(report, "WS-ENTRY") == [ROLE_READ]
    assert _roles(report, "WS-IDX") == [ROLE_SUBSCRIPT]
    assert _roles(report, "WS-NAME") == [ROLE_WRITE]


def test_reference_modification_is_not_a_subscript():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REFMOD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TEXT PIC X(30).
       01  WS-PART PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-TEXT (1:5) TO WS-PART
           STOP RUN.
""")
    assert _roles(report, "WS-TEXT") == [ROLE_READ]
    assert ROLE_SUBSCRIPT not in _roles(report, "WS-TEXT")


def test_index_name_from_indexed_by_is_a_declared_symbol():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IDX.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TBL.
           05  WS-ROW OCCURS 5 TIMES INDEXED BY WS-I.
               10  WS-KEY PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           SET WS-I TO 1
           STOP RUN.
""")
    entry = report.entry_for("WS-I")
    assert entry is not None
    assert entry.kind == KIND_DATA_ITEM
    assert entry.definition is not None
    assert entry.level is None
    assert [ref.role for ref in entry.references] == [ROLE_WRITE]
    assert "WS-I" not in report.undefined


# ---------------------------------------------------------------------------
# Roles: control flow, calls, files, SQL
# ---------------------------------------------------------------------------


def test_perform_and_goto_roles_on_procedures():
    perform = PerformStatement(SourceLocation(21, 12))
    perform.set_target_paragraph("WORK-PARA")
    goto = GoStatement(SourceLocation(22, 12))
    goto.set_target_paragraph("END-PARA")

    prog = _make_program(
        [
            ("MAIN-PARA", [perform, goto]),
            ("WORK-PARA", []),
            ("END-PARA", []),
        ]
    )
    report = XrefAnalyzer().analyze(prog)

    work = report.entry_for("WORK-PARA")
    assert work.kind == KIND_PARAGRAPH
    assert [ref.role for ref in work.references] == [ROLE_PERFORM]
    assert _roles(report, "END-PARA") == [ROLE_GOTO]
    assert report.entry_for("MAIN-PARA").is_referenced is False


def test_perform_thru_marks_both_endpoints():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. THRU.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM A-PARA THRU C-PARA
           STOP RUN.
       A-PARA.
           CONTINUE.
       C-PARA.
           CONTINUE.
""")
    assert _roles(report, "A-PARA") == [ROLE_PERFORM]
    assert _roles(report, "C-PARA") == [ROLE_PERFORM]


def test_call_arguments_get_the_call_argument_role():
    call = CallStatement(SourceLocation(21, 12))
    call.set_called_program("'SUBPROG'")
    call.using_parameters.append(CallParameter(name="WS-ARG"))

    prog = _make_program(
        [("MAIN-PARA", [call])], data_items=[_data_item("WS-ARG", line=5)]
    )
    report = XrefAnalyzer().analyze(prog)

    assert _roles(report, "WS-ARG") == [ROLE_CALL_ARGUMENT]


def test_call_arguments_from_source():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-ARG   PIC X(10).
       01  WS-COUNT PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUBPROG' USING WS-ARG WS-COUNT
           STOP RUN.
""")
    assert _roles(report, "WS-ARG") == [ROLE_CALL_ARGUMENT]
    assert _roles(report, "WS-COUNT") == [ROLE_CALL_ARGUMENT]


def test_by_content_and_by_value_call_arguments_are_reads():
    # The callee receives a copy, so the caller's item is only read; BY
    # REFERENCE (the default) stays call-argument, which may write it.
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REF   PIC X(10).
       01  WS-COPY  PIC X(10).
       01  WS-VAL   PIC S9(9) COMP-5.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUBPROG' USING WS-REF BY CONTENT WS-COPY
                                BY VALUE WS-VAL
           STOP RUN.
""")
    assert _roles(report, "WS-REF") == [ROLE_CALL_ARGUMENT]
    assert _roles(report, "WS-COPY") == [ROLE_READ]
    assert _roles(report, "WS-VAL") == [ROLE_READ]


def test_file_name_gets_the_file_operation_role():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILEOPS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO 'CUST.DAT'
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05  CUST-ID PIC X(6).
       WORKING-STORAGE SECTION.
       01  WS-BUF PIC X(6).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           READ CUST-FILE INTO WS-BUF
           END-READ
           CLOSE CUST-FILE
           STOP RUN.
""")
    entry = report.entry_for("CUST-FILE")
    assert entry is not None
    assert entry.kind == KIND_FILE
    assert entry.definition is not None
    assert [ref.role for ref in entry.references] == [ROLE_FILE_OPERATION] * 3
    assert _roles(report, "WS-BUF") == [ROLE_WRITE]  # READ INTO


def test_file_declared_by_select_and_fd_is_one_entry():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONEFILE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO 'OUT.DAT'
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-REC PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-LINE PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT OUT-FILE
           WRITE OUT-REC FROM WS-LINE
           CLOSE OUT-FILE
           STOP RUN.
""")
    files = report.entries_of_kind(KIND_FILE)
    assert [entry.name for entry in files] == ["OUT-FILE"]
    assert not any("declared more than once" in caveat for caveat in report.caveats)
    assert _roles(report, "WS-LINE") == [ROLE_READ]  # WRITE FROM


def test_sql_host_variables_get_the_host_variable_role():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NAME PIC X(20).
       01  WS-ID   PIC 9(6).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT NAME INTO :WS-NAME FROM CUST WHERE ID = :WS-ID
           END-EXEC
           STOP RUN.
""")
    assert ROLE_HOST_VARIABLE in _roles(report, "WS-NAME")
    assert ROLE_HOST_VARIABLE in _roles(report, "WS-ID")
