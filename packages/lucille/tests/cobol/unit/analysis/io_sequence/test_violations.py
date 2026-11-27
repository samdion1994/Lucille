"""I/O sequence: the basic violations."""

from lucille.cobol.analysis.io_sequence import (
    IOSequenceAnalyzer,
    IOViolationKind,
)
from lucille.cobol.models.statements.control import IfStatement
from lucille.cobol.models.statements.io import (
    IODeleteStatement,
    IOStartStatement,
)
from lucille.cobol.models.statements.misc import GobackStatement
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.io_sequence._helpers import (
    _LOC,
    _analyze,
    _close,
    _open,
    _read,
    _rewrite,
    _stop,
    _write,
)


def _delete(file_name: str) -> IODeleteStatement:
    stmt = IODeleteStatement(_LOC)
    stmt.set_file_name(file_name)
    return stmt


def _start(file_name: str) -> IOStartStatement:
    stmt = IOStartStatement(_LOC)
    stmt.set_file_name(file_name)
    return stmt


def _goback() -> GobackStatement:
    return GobackStatement(_LOC)


def _if(*, then=(), otherwise=()) -> IfStatement:
    stmt = IfStatement(_LOC)
    for s in then:
        stmt.add_then_statement(s)
    for s in otherwise:
        stmt.add_else_statement(s)
    return stmt


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


class TestIOSequenceHappyPath:
    def test_no_io_no_violations(self):
        report = _analyze()
        assert not report.has_violations
        assert report.violations == []

    def test_open_close_no_violations(self):
        report = _analyze(_open("MY-FILE"), _close("MY-FILE"))
        assert not report.has_violations

    def test_open_read_close_no_violations(self):
        report = _analyze(_open("MY-FILE"), _read("MY-FILE"), _close("MY-FILE"))
        assert not report.has_violations

    def test_open_write_close_no_violations(self):
        report = _analyze(
            _open("MY-FILE", "OUTPUT"),
            _write("MY-REC", "MY-FILE"),
            _close("MY-FILE"),
        )
        assert not report.has_violations

    def test_multiple_files_proper_lifecycle(self):
        report = _analyze(
            _open("FILE-A"),
            _open("FILE-B", "OUTPUT"),
            _read("FILE-A"),
            _write("REC-B", "FILE-B"),
            _close("FILE-A"),
            _close("FILE-B"),
        )
        assert not report.has_violations

    def test_stop_run_after_close(self):
        report = _analyze(_open("F"), _close("F"), _stop())
        assert not report.has_violations


# ---------------------------------------------------------------------------
# Violation: use before OPEN
# ---------------------------------------------------------------------------


class TestUseBeforeOpen:
    def test_read_before_open(self):
        report = _analyze(_read("MY-FILE"))
        assert report.has_violations
        assert report.violations[0].kind == IOViolationKind.READ_BEFORE_OPEN
        assert "MY-FILE" in report.violations[0].file_name

    def test_write_before_open(self):
        report = _analyze(_write("MY-REC", "MY-FILE"))
        assert report.has_violations
        assert report.violations[0].kind == IOViolationKind.WRITE_BEFORE_OPEN

    def test_rewrite_before_open(self):
        report = _analyze(_rewrite("MY-REC", "MY-FILE"))
        assert report.has_violations
        assert report.violations[0].kind == IOViolationKind.REWRITE_BEFORE_OPEN

    def test_delete_before_open(self):
        report = _analyze(_delete("MY-FILE"))
        assert report.has_violations
        assert report.violations[0].kind == IOViolationKind.DELETE_BEFORE_OPEN

    def test_start_before_open(self):
        report = _analyze(_start("MY-FILE"))
        assert report.has_violations
        assert report.violations[0].kind == IOViolationKind.START_BEFORE_OPEN

    def test_read_after_close_is_also_violation(self):
        # Open → Read → Close → Read again: the second read must be flagged
        report = _analyze(_open("F"), _read("F"), _close("F"), _read("F"))
        kinds = [v.kind for v in report.violations]
        assert IOViolationKind.READ_BEFORE_OPEN in kinds


# ---------------------------------------------------------------------------
# Violation: DOUBLE_OPEN
# ---------------------------------------------------------------------------


class TestDoubleOpen:
    def test_double_open_same_file(self):
        report = _analyze(_open("MY-FILE"), _open("MY-FILE"))
        assert any(v.kind == IOViolationKind.DOUBLE_OPEN for v in report.violations)

    def test_double_open_different_files_no_violation(self):
        report = _analyze(_open("FILE-A"), _open("FILE-B"))
        assert not any(v.kind == IOViolationKind.DOUBLE_OPEN for v in report.violations)


# ---------------------------------------------------------------------------
# Violation: CLOSE_NOT_OPEN
# ---------------------------------------------------------------------------


class TestCloseNotOpen:
    def test_close_never_opened(self):
        report = _analyze(_close("MY-FILE"))
        assert any(v.kind == IOViolationKind.CLOSE_NOT_OPEN for v in report.violations)

    def test_double_close(self):
        """Second CLOSE of the same file emits DOUBLE_CLOSE, not CLOSE_NOT_OPEN."""
        report = _analyze(_open("F"), _close("F"), _close("F"))
        kinds = [v.kind for v in report.violations]
        assert IOViolationKind.DOUBLE_CLOSE in kinds
        assert IOViolationKind.CLOSE_NOT_OPEN not in kinds


# ---------------------------------------------------------------------------
# Violation: FILE_LEFT_OPEN
# ---------------------------------------------------------------------------


class TestFileLeftOpen:
    def test_open_without_close_at_stop_run(self):
        report = _analyze(_open("MY-FILE"), _stop())
        kinds = [v.kind for v in report.violations]
        assert IOViolationKind.FILE_LEFT_OPEN in kinds

    def test_open_without_close_at_goback(self):
        report = _analyze(_open("MY-FILE"), _goback())
        kinds = [v.kind for v in report.violations]
        assert IOViolationKind.FILE_LEFT_OPEN in kinds

    def test_open_without_close_at_end_of_program(self):
        # No explicit STOP RUN: analyze() adds FILE_LEFT_OPEN for remaining open files
        report = _analyze(_open("MY-FILE"))
        # FILE_LEFT_OPEN emitted either in the body (STOP) or at end of analyze()
        kinds = [v.kind for v in report.violations]
        assert IOViolationKind.FILE_LEFT_OPEN in kinds

    def test_multiple_files_left_open(self):
        report = _analyze(_open("FILE-A"), _open("FILE-B"), _stop())
        left_open = [
            v for v in report.violations if v.kind == IOViolationKind.FILE_LEFT_OPEN
        ]
        file_names = {v.file_name.upper() for v in left_open}
        assert "FILE-A" in file_names
        assert "FILE-B" in file_names


# ---------------------------------------------------------------------------
# Conditional GOBACK / STOP RUN must not be treated as unconditional
# ---------------------------------------------------------------------------


class TestConditionalTerminator:
    """A GOBACK/STOP RUN nested inside an IF branch is not guaranteed to
    execute. Since conditional branches are not forked (the analyzer shares
    one state across both paths — see the class docstring), treating it as
    unconditional program termination wipes open-file state for the path
    that doesn't take that branch too. This is exactly the common
    `IF NOT WS-FILE-OK ... STOP RUN END-IF` guard idiom right after an OPEN.
    """

    def test_read_after_conditional_stop_run_guard_not_flagged(self):
        report = _analyze(
            _open("PARMFILE"),
            _if(then=[_stop()]),
            _read("PARMFILE"),
            _close("PARMFILE"),
        )
        assert not report.has_violations

    def test_read_after_conditional_goback_guard_not_flagged(self):
        report = _analyze(
            _open("PARMFILE"),
            _if(then=[_goback()]),
            _read("PARMFILE"),
            _close("PARMFILE"),
        )
        assert not report.has_violations

    def test_conditional_stop_run_does_not_falsely_close_file(self):
        # Before the fix, the conditional STOP RUN cleared _closed_files too,
        # so the later legitimate CLOSE looked like CLOSE_NOT_OPEN.
        report = _analyze(
            _open("PARMFILE"),
            _if(then=[_stop()]),
            _close("PARMFILE"),
        )
        assert not report.has_violations

    def test_top_level_stop_run_still_flags_file_left_open(self):
        # Regression guard: the fix must not lose real FILE_LEFT_OPEN
        # detection for a STOP RUN that IS a paragraph's own top-level
        # (unconditional) statement.
        report = _analyze(_open("MY-FILE"), _stop())
        kinds = [v.kind for v in report.violations]
        assert IOViolationKind.FILE_LEFT_OPEN in kinds

    def test_top_level_goback_still_flags_file_left_open(self):
        report = _analyze(_open("MY-FILE"), _goback())
        kinds = [v.kind for v in report.violations]
        assert IOViolationKind.FILE_LEFT_OPEN in kinds

    def test_read_after_guarded_stop_run_via_full_source(self):
        """End-to-end reproduction of the false positive against the real
        parser: OPEN, then an IF-guarded STOP RUN error handler, then a
        READ of the same file the guard would have aborted on failure."""
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MY-FILE ASSIGN TO 'MYFILE.DAT'
               FILE STATUS IS WS-FILE-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD MY-FILE.
       01 MY-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01 WS-FILE-STATUS PIC X(02).
           88 WS-FILE-OK VALUE '00'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           OPEN INPUT MY-FILE
           IF NOT WS-FILE-OK
               STOP RUN
           END-IF
           READ MY-FILE
           CLOSE MY-FILE
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.ast is not None
        report = IOSequenceAnalyzer().analyze(result.ast)
        assert report.has_violations is False


# ---------------------------------------------------------------------------
# Multiple violations
# ---------------------------------------------------------------------------


class TestMultipleViolations:
    def test_read_and_write_before_open(self):
        report = _analyze(_read("A"), _write("B-REC", "B"))
        assert len(report.violations) >= 2

    def test_open_then_left_open_plus_read_on_another(self):
        report = _analyze(
            _open("FILE-A"),
            _read("FILE-B"),  # before open
            _stop(),  # FILE-A left open
        )
        kinds = {v.kind for v in report.violations}
        assert IOViolationKind.READ_BEFORE_OPEN in kinds
        assert IOViolationKind.FILE_LEFT_OPEN in kinds


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class TestEdgeCases:
    def test_empty_file_name_skipped(self):
        """Operations with empty file names should not emit violations."""
        report = _analyze(_read(""))
        assert not report.has_violations

    def test_case_insensitive_tracking(self):
        """File names should be tracked case-insensitively."""
        report = _analyze(_open("my-file"), _read("MY-FILE"), _close("MY-FILE"))
        assert not report.has_violations

    def test_open_stores_via_file_names_list(self):
        """Verify _get_open_files reads IOOpenStatement.file_names correctly."""
        stmt = _open("TEST-FILE")
        assert "TEST-FILE" in stmt.file_names
