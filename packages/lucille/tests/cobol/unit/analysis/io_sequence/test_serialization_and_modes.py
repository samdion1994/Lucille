"""I/O sequence: serialization, open modes and messages."""

import json

from lucille.cobol.analysis.io_sequence import (
    IOSequenceAnalyzer,
    IOSequenceReport,
    IOSequenceViolation,
    IOViolationKind,
)
from lucille.cobol.models.statements.io import (
    IOOpenStatement,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.io_sequence._helpers import (
    _LOC,
    _analyze,
    _close,
    _make_program,
    _open,
    _read,
    _rewrite,
    _stop,
    _write,
)

# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


class TestIOSequenceSerialization:
    def test_violation_to_dict(self):
        v = IOSequenceViolation(
            kind=IOViolationKind.READ_BEFORE_OPEN,
            file_name="MY-FILE",
            location=_LOC,
            message="READ on file 'MY-FILE' before it was OPENed",
        )
        d = v.to_dict()
        assert d["kind"] == "READ_BEFORE_OPEN"
        assert d["file_name"] == "MY-FILE"
        assert d["location"]["line"] == 1
        assert "READ" in d["message"]

    def test_violation_to_dict_no_location(self):
        v = IOSequenceViolation(
            kind=IOViolationKind.FILE_LEFT_OPEN,
            file_name="F",
            location=None,
            message="left open",
        )
        d = v.to_dict()
        assert d["location"] is None

    def test_report_to_dict_is_json_serializable(self):
        report = _analyze(_open("F"), _stop())
        json.dumps(report.to_dict())  # must not raise

    def test_report_to_dict_structure(self):
        report = _analyze()
        d = report.to_dict()
        assert "has_violations" in d
        assert "violation_count" in d
        assert "violations" in d
        assert d["has_violations"] is False
        assert d["violation_count"] == 0

    def test_exported_from_package(self):
        from lucille.cobol import IOSequenceAnalyzer as A
        from lucille.cobol import IOSequenceReport as R
        from lucille.cobol import IOSequenceViolation as V
        from lucille.cobol import IOViolationKind as K

        assert A is IOSequenceAnalyzer
        assert R is IOSequenceReport
        assert V is IOSequenceViolation
        assert K is IOViolationKind


# ---------------------------------------------------------------------------
# Round-trip through the parser
# ---------------------------------------------------------------------------


class TestIOSequenceRoundTrip:
    def test_well_formed_program_no_violations(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MY-FILE ASSIGN TO 'MYFILE.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD MY-FILE.
       01 MY-REC PIC X(80).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           OPEN INPUT MY-FILE
           READ MY-FILE
           CLOSE MY-FILE
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.ast is not None
        report = IOSequenceAnalyzer().analyze(result.ast)
        # A well-formed OPEN → READ → CLOSE program has no violations at all.
        assert report.has_violations is False
        assert report.violations == []


# ---------------------------------------------------------------------------
# Additional edge cases
# ---------------------------------------------------------------------------


class TestMultipleFilesInOneStatement:
    """OPEN / CLOSE with multiple files in a single statement."""

    def test_open_two_files_both_tracked(self):
        """A single IOOpenStatement with two files should track both."""
        open_stmt = IOOpenStatement(_LOC)
        open_stmt.set_open_mode("INPUT")
        open_stmt.add_file("FILE-A")
        open_stmt.add_file("FILE-B")
        prog = _make_program(open_stmt, _close("FILE-A"), _close("FILE-B"))
        report = IOSequenceAnalyzer().analyze(prog)
        assert not report.has_violations

    def test_open_two_files_only_one_closed_leaves_other_open(self):
        open_stmt = IOOpenStatement(_LOC)
        open_stmt.set_open_mode("INPUT")
        open_stmt.add_file("FILE-A")
        open_stmt.add_file("FILE-B")
        prog = _make_program(open_stmt, _close("FILE-A"), _stop())
        report = IOSequenceAnalyzer().analyze(prog)
        left_open = [
            v for v in report.violations if v.kind == IOViolationKind.FILE_LEFT_OPEN
        ]
        assert len(left_open) == 1
        assert left_open[0].file_name.upper() == "FILE-B"

    def test_open_two_files_double_open_one(self):
        open_stmt = IOOpenStatement(_LOC)
        open_stmt.set_open_mode("INPUT")
        open_stmt.add_file("FILE-A")
        open_stmt.add_file("FILE-B")
        prog = _make_program(open_stmt, _open("FILE-B"))
        report = IOSequenceAnalyzer().analyze(prog)
        assert any(v.kind == IOViolationKind.DOUBLE_OPEN for v in report.violations)


class TestOpenModes:
    """Different OPEN modes (INPUT / OUTPUT / I-O / EXTEND) should all register the file."""

    def test_open_output_write_close(self):
        report = _analyze(
            _open("OUTFILE", "OUTPUT"),
            _write("REC", "OUTFILE"),
            _close("OUTFILE"),
        )
        assert not report.has_violations

    def test_open_io_read_write_close(self):
        report = _analyze(
            _open("IOFILE", "I-O"),
            _read("IOFILE"),
            _rewrite("REC", "IOFILE"),
            _close("IOFILE"),
        )
        assert not report.has_violations

    def test_open_extend_write_close(self):
        report = _analyze(
            _open("EXTFILE", "EXTEND"),
            _write("REC", "EXTFILE"),
            _close("EXTFILE"),
        )
        assert not report.has_violations


class TestReopenAfterClose:
    """Closing then reopening a file is legal — should not emit violations."""

    def test_reopen_valid(self):
        report = _analyze(
            _open("F"),
            _read("F"),
            _close("F"),
            _open("F"),
            _read("F"),
            _close("F"),
        )
        assert not report.has_violations

    def test_use_after_reopen_valid(self):
        report = _analyze(
            _open("F"),
            _close("F"),
            _open("F", "OUTPUT"),
            _write("REC", "F"),
            _close("F"),
        )
        assert not report.has_violations


class TestAnalyzerStateReset:
    """analyze() must fully reset internal state between calls."""

    def test_second_call_does_not_carry_open_files_from_first(self):
        analyzer = IOSequenceAnalyzer()
        # First call: opens FILE-A but never closes it
        prog1 = _make_program(_open("FILE-A"))
        analyzer.analyze(prog1)

        # Second call: clean program with no IO — should report no violations
        prog2 = _make_program()
        report2 = analyzer.analyze(prog2)
        assert not report2.has_violations

    def test_second_call_independent_violations(self):
        analyzer = IOSequenceAnalyzer()
        analyzer.analyze(_make_program(_open("FILE-A"), _stop()))  # first run
        report2 = analyzer.analyze(_make_program(_read("FILE-B")))  # second run
        # Only FILE-B violation from the second run
        names = {v.file_name.upper() for v in report2.violations}
        assert "FILE-B" in names
        assert "FILE-A" not in names


class TestMismatchedFileName:
    """READ/WRITE with a file name that doesn't match what was opened."""

    def test_read_wrong_file_after_open(self):
        report = _analyze(_open("FILE-A"), _read("FILE-B"))
        assert any(
            v.kind == IOViolationKind.READ_BEFORE_OPEN for v in report.violations
        )
        assert report.violations[0].file_name.upper() == "FILE-B"

    def test_write_wrong_file_after_open(self):
        report = _analyze(_open("FILE-A", "OUTPUT"), _write("REC", "FILE-B"))
        assert any(
            v.kind == IOViolationKind.WRITE_BEFORE_OPEN for v in report.violations
        )


class TestViolationMessages:
    """Violation messages must contain actionable information."""

    def test_read_before_open_message_contains_verb_and_file(self):
        report = _analyze(_read("MY-FILE"))
        msg = report.violations[0].message
        assert "READ" in msg
        assert "MY-FILE" in msg

    def test_double_open_message_contains_file(self):
        report = _analyze(_open("F"), _open("F"))
        v = next(v for v in report.violations if v.kind == IOViolationKind.DOUBLE_OPEN)
        assert "F" in v.message

    def test_file_left_open_message_contains_file(self):
        report = _analyze(_open("BIGFILE"), _stop())
        v = next(
            v for v in report.violations if v.kind == IOViolationKind.FILE_LEFT_OPEN
        )
        assert "BIGFILE" in v.message

    def test_close_not_open_message_contains_file(self):
        report = _analyze(_close("GHOST-FILE"))
        v = next(
            v for v in report.violations if v.kind == IOViolationKind.CLOSE_NOT_OPEN
        )
        assert "GHOST-FILE" in v.message
