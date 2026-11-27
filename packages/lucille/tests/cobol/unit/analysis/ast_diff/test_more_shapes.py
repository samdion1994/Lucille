"""Structural diff: nested clauses, more data-item and file shapes, review follow-ups."""

from __future__ import annotations

from lucille.cobol.analysis.ast_diff import ProgramDiffer
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import RenamesItem
from lucille.cobol.models.program import CobolDivision, CobolProgram, CobolSection
from tests.cobol.unit.analysis.ast_diff._helpers import _diff, _of_kind, _program

# ---------------------------------------------------------------------------
# Nested clause shapes
# ---------------------------------------------------------------------------


_SEARCH_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SEARCHP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-TAB.
           05  WS-ENT OCCURS 5 TIMES INDEXED BY WS-IDX.
               10  WS-K PIC X(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           SEARCH WS-ENT
               AT END DISPLAY '{at_end}'
               WHEN WS-K = '{when}'
                   MOVE 1 TO WS-A
           END-SEARCH
           STOP RUN.
"""


def test_search_when_condition_change_is_tagged_with_its_arm():
    report = _diff(
        _SEARCH_PROGRAM.format(at_end="NONE", when="AAA"),
        _SEARCH_PROGRAM.format(at_end="NONE", when="BBB"),
    )

    changes = _of_kind(report, "condition-changed")
    assert len(changes) == 1
    assert "SEARCH/WHEN1" in changes[0].detail


def test_search_at_end_body_change_is_tagged_with_its_arm():
    report = _diff(
        _SEARCH_PROGRAM.format(at_end="NONE", when="AAA"),
        _SEARCH_PROGRAM.format(at_end="EMPTY", when="AAA"),
    )

    changes = _of_kind(report, "statement-changed")
    assert len(changes) == 1
    assert "AT-END" in changes[0].detail


_READ_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. READP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ IN-FILE
               AT END MOVE '{value}' TO WS-EOF
           END-READ
           STOP RUN.
"""


def test_read_at_end_handler_change_is_tagged_with_its_clause():
    report = _diff(_READ_PROGRAM.format(value="Y"), _READ_PROGRAM.format(value="Z"))

    changes = _of_kind(report, "move-source-changed")
    assert len(changes) == 1
    assert "AT-END" in changes[0].detail


def test_inline_perform_until_condition_shows_both_conditions():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VARYP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I PIC 9(3).
       01  WS-A PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > {limit}
               ADD 1 TO WS-A
           END-PERFORM
           STOP RUN.
"""
    report = _diff(template.format(limit="5"), template.format(limit="9"))

    changes = _of_kind(report, "condition-changed")
    assert len(changes) == 1
    assert changes[0].old != changes[0].new
    assert "5" in (changes[0].old or "")
    assert "9" in (changes[0].new or "")


def test_evaluate_subject_change():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EVALP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       01  WS-C PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE {subject}
               WHEN 1
                   MOVE 1 TO WS-C
               WHEN OTHER
                   MOVE 2 TO WS-C
           END-EVALUATE
           STOP RUN.
"""
    report = _diff(template.format(subject="WS-A"), template.format(subject="WS-B"))

    changes = _of_kind(report, "condition-changed")
    assert len(changes) == 1
    assert "EVALUATE" in changes[0].detail


def test_evaluate_when_other_body_change():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EVALP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-C PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE WS-A
               WHEN 1
                   MOVE 1 TO WS-C
               WHEN OTHER
                   MOVE {value} TO WS-C
           END-EVALUATE
           STOP RUN.
"""
    report = _diff(template.format(value="2"), template.format(value="3"))

    changes = _of_kind(report, "move-source-changed")
    assert len(changes) == 1
    assert "WHEN-OTHER" in changes[0].detail


# ---------------------------------------------------------------------------
# More data-item shapes
# ---------------------------------------------------------------------------


def test_occurs_depending_on_indexed_by_and_key_changes():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ODOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CNT PIC 9(3).
       01  WS-CNT2 PIC 9(3).
       01  WS-TAB.
           05  WS-ENT OCCURS 1 TO 10 TIMES DEPENDING ON {counter}
                   INDEXED BY {index}
                   ASCENDING KEY IS WS-K.
               10  WS-K PIC X(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    report = _diff(
        template.format(counter="WS-CNT", index="WS-IDX"),
        template.format(counter="WS-CNT2", index="WS-IDX2"),
    )

    changes = _of_kind(report, "occurs-changed")
    assert len(changes) == 1
    assert "DEPENDING ON WS-CNT" in (changes[0].old or "")
    assert "INDEXED BY WS-IDX2" in (changes[0].new or "")
    assert "ASCENDING" in (changes[0].new or "")


def test_repeated_filler_entries_are_keyed_by_position_with_a_caveat():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILLP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-GRP.
           05  FILLER PIC X(3) VALUE 'AAA'.
           05  FILLER PIC X(3) VALUE '{value}'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    report = _diff(template.format(value="BBB"), template.format(value="CCC"))

    changes = _of_kind(report, "value-changed")
    assert len(changes) == 1
    assert changes[0].symbol == "WS-GRP.FILLER#2"
    assert any("FILLER entries" in caveat for caveat in report.caveats)


def test_unnamed_entries_are_implicit_fillers_not_keyed_by_line():
    # `05 PIC X(3).` has no data-name; the parser's synthetic name carries
    # its line number, which must not make a line shift read as a change.
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ANONP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
{extra}       01  WS-GRP.
           05  PIC X(3) VALUE 'AAA'.
           05  PIC X(3) VALUE '{value}'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    old = template.format(extra="", value="BBB")
    shifted = template.format(extra="       01  WS-NEW PIC X.\n", value="BBB")
    report = _diff(old, shifted)
    assert [c.symbol for c in report.changes] == ["WS-NEW"]

    report = _diff(old, template.format(extra="", value="CCC"))
    changes = _of_kind(report, "value-changed")
    assert [c.symbol for c in changes] == ["WS-GRP.FILLER#2"]


def test_level_66_renames_entries_are_caveated():
    loc = SourceLocation(1, 1)

    def build() -> CobolProgram:
        program = CobolProgram("RENP", loc)
        division = CobolDivision("DATA", loc)
        section = CobolSection("WORKING-STORAGE", SourceLocation(5, 8))
        section.add_child(RenamesItem("WS-REN", "WS-X", "WS-Y", SourceLocation(8, 8)))
        division.add_section(section)
        program.add_division(division)
        return program

    report = ProgramDiffer().diff(build(), build())

    assert any("RENAMES" in caveat for caveat in report.caveats)
    assert report.changes == []


# ---------------------------------------------------------------------------
# More file shapes
# ---------------------------------------------------------------------------


def test_fd_becoming_an_sd_is_reported():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SORTP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SORT-FILE ASSIGN TO 'SORTWK'.
       DATA DIVISION.
       FILE SECTION.
       {kind}  SORT-FILE.
       01  SORT-REC.
           05  S-KEY PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    report = _diff(template.format(kind="FD"), template.format(kind="SD"))

    changes = _of_kind(report, "fd-type-changed")
    assert len(changes) == 1
    assert (changes[0].old, changes[0].new) == ("FD", "SD")


def test_optional_clause_change_renders_as_yes_no():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OPTP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT {optional}IN-FILE ASSIGN TO 'IN.DAT'
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    report = _diff(template.format(optional=""), template.format(optional="OPTIONAL "))

    changes = _of_kind(report, "file-optional-changed")
    assert len(changes) == 1
    assert (changes[0].old, changes[0].new) == ("no", "yes")


def test_duplicate_select_for_one_file_is_caveated():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPSEL.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'
               ORGANIZATION IS SEQUENTIAL.
           SELECT IN-FILE ASSIGN TO 'IN2.DAT'
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    report = _diff(source, source)

    assert any("more than once" in caveat for caveat in report.caveats)
    assert report.changes == []


def test_select_added_for_a_file_that_only_had_an_fd():
    loc = SourceLocation(1, 1)

    def build(with_select: bool) -> CobolProgram:
        from lucille.cobol.models.data_items import CobolDataItem
        from lucille.cobol.models.statements.misc import SelectStatement

        program = CobolProgram("FDONLY", loc)
        data = CobolDivision("DATA", loc)
        file_section = CobolSection("FILE", SourceLocation(5, 8))
        record = CobolDataItem("IN-REC", 1, SourceLocation(6, 8))
        record.set_metadata("fd_file_name", "IN-FILE")
        record.set_metadata("fd_clauses", {})
        record.set_metadata("fd_record_type", "FD")
        file_section.add_data_item(record)
        data.add_section(file_section)
        program.add_division(data)

        if with_select:
            environment = CobolDivision("ENVIRONMENT", loc)
            select = SelectStatement(SourceLocation(3, 12))
            select.set_file_name("IN-FILE")
            environment.add_child(select)
            program.add_division(environment)
        return program

    added = ProgramDiffer().diff(build(False), build(True))
    assert [c.kind for c in _of_kind(added, "file-select-added")] == [
        "file-select-added"
    ]

    removed = ProgramDiffer().diff(build(True), build(False))
    assert [c.kind for c in _of_kind(removed, "file-select-removed")] == [
        "file-select-removed"
    ]


def test_evaluate_range_selector_change():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RANGEP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-C PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE WS-A
               WHEN 1 THRU {end}
                   MOVE 1 TO WS-C
               WHEN WS-A > 50
                   MOVE 2 TO WS-C
           END-EVALUATE
           STOP RUN.
"""
    report = _diff(template.format(end="5"), template.format(end="7"))

    changes = _of_kind(report, "condition-changed")
    assert len(changes) == 1
    assert "RANGE:1..5" in (changes[0].old or "")
    assert "RANGE:1..7" in (changes[0].new or "")


_ALT_KEY_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALTP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO 'C.DAT'
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS CUST-ID
               ALTERNATE RECORD KEY IS {alt} WITH DUPLICATES.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE
           RECORDING MODE IS {mode}.
       01  CUST-REC.
           05  CUST-ID PIC X(6).
           05  CUST-A  PIC X(6).
           05  CUST-B  PIC X(6).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""


def test_alternate_key_and_recording_mode_changes():
    report = _diff(
        _ALT_KEY_PROGRAM.format(alt="CUST-A", mode="F"),
        _ALT_KEY_PROGRAM.format(alt="CUST-B", mode="V"),
    )

    alt = _of_kind(report, "file-alternate-keys-changed")
    assert len(alt) == 1
    assert "CUST-A" in (alt[0].old or "")
    assert "CUST-B" in (alt[0].new or "")

    mode = _of_kind(report, "fd-recording-mode-changed")
    assert [(c.old, c.new) for c in mode] == [("F", "V")]


def test_report_section_clauses_are_caveated_not_silently_compared():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RPTP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RPT-FILE ASSIGN TO 'R.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  RPT-FILE
           REPORT IS SALES-REPORT.
       REPORT SECTION.
       RD  SALES-REPORT
           PAGE LIMIT IS 60 LINES.
       01  DETAIL-LINE TYPE IS DETAIL.
           05  LINE NUMBER IS PLUS 1.
               10  COLUMN NUMBER IS {column} PIC X(10) SOURCE WS-A.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    report = _diff(template.format(column="5"), template.format(column="9"))

    assert any("REPORT SECTION group clauses" in c for c in report.caveats)
    # The COLUMN change itself is not modelled -- the caveat is what keeps the
    # empty change list from reading as "nothing changed".
    assert report.changes == []


def test_third_repeated_filler_gets_its_own_positional_key():
    template = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILL3P.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-GRP.
           05  FILLER PIC X(3) VALUE 'AAA'.
           05  FILLER PIC X(3) VALUE 'BBB'.
           05  FILLER PIC X(3) VALUE '{value}'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""
    report = _diff(template.format(value="CCC"), template.format(value="DDD"))

    changes = _of_kind(report, "value-changed")
    assert [c.symbol for c in changes] == ["WS-GRP.FILLER#3"]


# ---------------------------------------------------------------------------
# Review follow-ups (PR #212)
# ---------------------------------------------------------------------------


def test_statements_without_a_dedicated_signature_still_report_an_edit():
    """A COMPUTE's expression, an OPEN's mode and an EXEC SQL's text live off
    ``operands``; the fallback signature must not read them as unchanged."""
    old = _program(
        "       MAIN.\n"
        "           COMPUTE WS-N = WS-M + 1\n"
        "           OPEN INPUT F1\n"
        "           EXEC SQL SELECT A INTO :WS-N FROM T END-EXEC\n"
        "           STOP RUN.\n",
        data=(
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-N PIC 9(4).\n"
            "       01 WS-M PIC 9(4).\n"
        ),
    )
    new = (
        old.replace("WS-M + 1", "WS-M * 2")
        .replace("OPEN INPUT F1", "OPEN OUTPUT F1")
        .replace("SELECT A INTO", "SELECT B INTO")
    )
    report = _diff(old, new)
    assert len(report.changes) >= 3, [c.to_dict() for c in report.changes]
