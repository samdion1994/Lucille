"""Unused variables: host structures and false positives."""

from pathlib import Path

from lucille.cobol import LintAnalyzer, parse_cobol
from lucille.cobol.analysis.unused_variables import (
    UnusedVariableAnalyzer,
)
from tests.cobol._builders import FAIL_FAST, parse

_DB2BATCH = (
    Path(__file__).resolve().parents[3] / "samples" / "enterprise" / "DB2BATCH.cbl"
)


_SOURCE_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT A FROM T WHERE K = :WS-KEY
           END-EXEC.
       01 WS-KEY.
          05 WS-KEY-A PIC X(3).
       01 HV.
          49 HV-LEN PIC S9(4) COMP.
          49 HV-TXT PIC X(30).
       01 HV2.
          05 HV2-A PIC X(3).
          05 HV2-B PIC X(3).
       01 HV2-IND.
          05 HV2-IND-A PIC S9(4) COMP.
          05 HV2-IND-B PIC S9(4) COMP.
       01 WS-GRP.
          05 WS-GRP-A PIC X.
       01 WS-UNUSED PIC X.
       PROCEDURE DIVISION.
           EXEC SQL SELECT NAME INTO :HV FROM T END-EXEC
           EXEC SQL SELECT A, B INTO :HV2:HV2-IND FROM T END-EXEC
           MOVE SPACES TO WS-GRP
           GOBACK.
"""


def _ast_6():
    result = parse(_SOURCE_2, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_host_structure_varchar_and_indicator_fields_are_used_issue_531():
    unused = {i.name for i in UnusedVariableAnalyzer().analyze(_ast_6()).unused_items}
    for name in (
        "HV-LEN",
        "HV-TXT",
        "HV2-A",
        "HV2-B",
        "HV2-IND-A",
        "HV2-IND-B",
        "WS-KEY",
        "WS-KEY-A",
    ):
        assert name not in unused
    # Still assessed: a plain group reference does not use its fields, and
    # an item nothing names stays unused.
    assert {"WS-GRP-A", "WS-UNUSED"} <= unused


def test_issue_378_db2batch_sample_parm_branch():
    ast = parse_cobol(_DB2BATCH.read_text()).ast
    unused = {i.name for i in UnusedVariableAnalyzer().analyze(ast).unused_items}
    assert "PARM-BRANCH" not in unused


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _ast_7(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="audit.cbl")
    assert result.ast is not None, result.errors
    return result.ast


def _unused(source: str) -> list[str]:
    report = UnusedVariableAnalyzer().analyze(_ast_7(source))
    return sorted(item.name.upper() for item in report.unused_items)


_DATA_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AUDIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""


# ---------------------------------------------------------------------------
# M1 -- unused-variables false positives
# ---------------------------------------------------------------------------


class TestM1UnusedVariableFalsePositives:
    """Four constructs that reference a data item without the analyzer
    seeing it. Each reported a used variable as dead."""

    def test_unstring_delimited_by_identifier(self):
        assert (
            _unused(
                _DATA_HEADER
                + """\
       01 WS-SRC   PIC X(20) VALUE 'A|B'.
       01 WS-DELIM PIC X VALUE '|'.
       01 WS-P1    PIC X(10).
       PROCEDURE DIVISION.
       MAIN.
           UNSTRING WS-SRC DELIMITED BY WS-DELIM
               INTO WS-P1
           END-UNSTRING
           STOP RUN.
"""
            )
            == []
        )

    def test_string_delimited_by_identifier(self):
        assert (
            _unused(
                _DATA_HEADER
                + """\
       01 WS-A   PIC X(4).
       01 WS-D   PIC X.
       01 WS-OUT PIC X(20).
       PROCEDURE DIVISION.
       MAIN.
           STRING WS-A DELIMITED BY WS-D INTO WS-OUT
           END-STRING
           STOP RUN.
"""
            )
            == []
        )

    def test_group_passed_to_call_using_marks_its_children_used(self):
        """`CALL 'SUB' USING WS-GRP` hands the whole group to code this
        analyzer cannot see, so every field under it is consumed."""
        assert (
            _unused(
                _DATA_HEADER
                + """\
       01 WS-GRP.
           05 WS-CHILD PIC X(4).
       PROCEDURE DIVISION.
       MAIN.
           CALL 'SUB' USING WS-GRP
           STOP RUN.
"""
            )
            == []
        )

    def test_a_group_merely_moved_to_still_reports_its_fields(self):
        """The CALL rule is deliberately narrow. `MOVE SPACES TO WS-GRP`
        really does leave WS-CHILD never individually referenced, and that
        is a finding worth keeping -- propagating parent -> child for every
        group reference would have silenced it."""
        assert _unused(
            _DATA_HEADER
            + """\
       01 WS-GRP.
           05 WS-CHILD PIC X(4).
       PROCEDURE DIVISION.
       MAIN.
           MOVE SPACES TO WS-GRP
           STOP RUN.
"""
        ) == ["WS-CHILD"]

    def test_report_section_source_and_sum_are_references(self):
        """A Report Writer program never names these fields in its
        PROCEDURE DIVISION -- the report groups do. Scanning only the
        PROCEDURE DIVISION reported every field of every such program dead.
        """
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RPT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RPT-FILE ASSIGN TO "R".
       DATA DIVISION.
       FILE SECTION.
       FD  RPT-FILE REPORT IS SALES-RPT.
       WORKING-STORAGE SECTION.
       01  IN-AMOUNT   PIC 9(7)V99.
       01  IN-DEPT     PIC X(4).
       01  IN-UNUSED   PIC 9(7)V99.
       REPORT SECTION.
       RD  SALES-RPT CONTROL IS IN-DEPT.
       01  DETAIL-LINE TYPE IS DETAIL.
           05  COLUMN 10  PIC $$$,$$9.99  SOURCE IN-AMOUNT.
       01  TOT-LINE TYPE IS CONTROL FOOTING.
           05  COLUMN 25  PIC $$$,$$9.99  SUM IN-AMOUNT.
       PROCEDURE DIVISION.
       MAIN.
           OPEN OUTPUT RPT-FILE
           INITIATE SALES-RPT
           TERMINATE SALES-RPT
           CLOSE RPT-FILE
           STOP RUN.
"""
        # IN-UNUSED is the control: a genuinely dead item must still be
        # reported, or this fix would have bought silence rather than
        # accuracy.
        assert _unused(source) == ["IN-UNUSED"]


# ---------------------------------------------------------------------------
# 2. Abbreviated combined conditions nested under a further AND/OR are pinned
#    in tests/cobol/unit/parser/test_audit_findings.py
#    (TestFinding08ConditionTrees).
# ---------------------------------------------------------------------------


def _program_2(ws: str, proc: str, extra_header: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. REG1008.\n"
        + extra_header
        + "       DATA DIVISION.\n"
        + ws
        + "       PROCEDURE DIVISION.\n"
        + proc
    )


UNUSED_WS = """\
       FILE SECTION.
       FD  OUT-F.
       01  OUT-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-T PIC 9.
       01  WS-ADV PIC 9.
       01  WS-ZERO PIC 9.
       01  WS-G1.
           05 WS-A PIC 9.
           05 WS-B PIC 9.
       01  WS-G2.
           05 WS-A PIC 9.
           05 WS-C PIC 9.
       01  WS-G3.
           05 WS-D PIC 9.
       01  WS-DOC PIC X(100).
       01  WS-GRP.
           05 WS-F1 PIC X.
       01  WS-JGRP.
           05 WS-J1 PIC X.
       01  WS-UNUSED PIC X.
       01  1ST-NAME PIC X(5).
       01  2ND-NAME PIC X(5).
"""


UNUSED_ENV = """\
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO OUTFILE.
"""


UNUSED_PROC = """\
       MAIN.
           PERFORM P2 WS-T TIMES
           WRITE OUT-REC AFTER ADVANCING WS-ADV LINES
           INITIALIZE WS-G3 REPLACING NUMERIC DATA BY WS-ZERO
           MOVE CORRESPONDING WS-G1 TO WS-G2
           XML GENERATE WS-DOC FROM WS-GRP
           JSON PARSE WS-DOC INTO WS-JGRP
           MOVE 1ST-NAME TO 2ND-NAME
           GOBACK.
       P2.
           DISPLAY 'P2'.
"""


class TestUnusedVariableReferences:
    """4. References the unused-variable analyzer did not see: a ``PERFORM
    ... n TIMES`` count, a ``WRITE ... ADVANCING n LINES`` count, an
    ``INITIALIZE ... REPLACING ... BY item`` value, the same-named
    subordinates of a ``CORRESPONDING`` pair, the subordinates of an ``XML
    GENERATE ... FROM`` / ``JSON PARSE ... INTO`` group, and digit-led user
    words (``1ST-NAME``), which the identifier tokenizer cut to ``ST-NAME``."""

    def _unused(self):
        from lucille.cobol import UnusedVariableAnalyzer

        result = parse(
            _program_2(UNUSED_WS, UNUSED_PROC, UNUSED_ENV), recovery=FAIL_FAST
        )
        assert result.errors == []
        report = UnusedVariableAnalyzer().analyze(result.ast)
        return sorted(item.name for item in report.unused_items), result

    def test_only_the_truly_unused_items_are_reported(self):
        unused, _ = self._unused()
        # WS-B / WS-C have no same-named twin, so CORRESPONDING skips them;
        # WS-D sits under an INITIALIZE target, which (like MOVE SPACES TO a
        # group) never names its fields.
        assert unused == ["WS-B", "WS-C", "WS-D", "WS-UNUSED"]

    def test_digit_led_names_resolve_in_xref(self):
        from lucille.cobol.analysis.xref import XrefAnalyzer

        _, result = self._unused()
        report = XrefAnalyzer().analyze(result.ast).to_dict()
        assert report["undefined"] in (None, [])
        by_name = {e["name"]: e for e in report["entries"]}
        assert by_name["1ST-NAME"]["references"]
        assert by_name["2ND-NAME"]["references"]
        assert any(r["role"] == "read" for r in by_name["WS-ADV"]["references"]), (
            by_name["WS-ADV"]
        )


def _program_3(select: list[str], fd: list[str], ws: list[str]) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. P1.",
        "ENVIRONMENT DIVISION.",
        "INPUT-OUTPUT SECTION.",
        "FILE-CONTROL.",
        *select,
        "DATA DIVISION.",
        "FILE SECTION.",
        *fd,
        "WORKING-STORAGE SECTION.",
        *ws,
        "PROCEDURE DIVISION.",
        "MAIN.",
        "    OPEN I-O F1",
        "    READ F1 NEXT RECORD AT END CONTINUE END-READ",
        "    CLOSE F1",
        "    STOP RUN.",
    )
    return "".join(f"       {line}\n" for line in lines)


PADDED = _program_3(
    [
        "    SELECT F1 ASSIGN TO PRT",
        "        PADDING CHARACTER IS WS-PAD.",
    ],
    ["FD F1.", "01 F1-REC PIC X(10)."],
    ["01 WS-PAD PIC X.", "01 WS-UNUSED PIC X."],
)


PADDED_LITERAL = _program_3(
    [
        "    SELECT F1 ASSIGN TO PRT",
        "        PADDING CHARACTER IS '*'.",
    ],
    ["FD F1.", "01 F1-REC PIC X(10)."],
    ["01 WS-UNUSED PIC X."],
)


def _ast_8(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_unused_variables_counts_padding_character_item_issues_549_556():
    report = UnusedVariableAnalyzer().analyze(_ast_8(PADDED))
    assert {item.name for item in report.unused_items} == {"F1-REC", "WS-UNUSED"}
    findings = LintAnalyzer(["unused-variables"]).analyze(_ast_8(PADDED)).findings
    assert "WS-PAD" not in {f.symbol for f in findings}


def test_padding_literal_references_nothing_issues_549_556():
    report = UnusedVariableAnalyzer().analyze(_ast_8(PADDED_LITERAL))
    assert {item.name for item in report.unused_items} == {"F1-REC", "WS-UNUSED"}


def _fixed(body: str) -> str:
    return "".join(f"       {line}\n" for line in body.strip("\n").splitlines())


def _parse_2(body: str):
    result = parse(_fixed(body), recovery=FAIL_FAST, filename="review.cbl")
    assert not result.errors, [str(e) for e in result.errors]
    assert result.ast is not None
    return result.ast


# ---------------------------------------------------------------------------
# 7. unused-variables: SELECT / FD clause references count as uses
# ---------------------------------------------------------------------------


class TestFinding7SelectAndFdReferences:
    PROGRAM = """
IDENTIFICATION DIVISION.
PROGRAM-ID. UNU.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-FILE ASSIGN TO INFILE
        ORGANIZATION IS INDEXED ACCESS IS DYNAMIC
        RECORD KEY IS IN-KEY
        ALTERNATE RECORD KEY IS IN-ALT WITH DUPLICATES
        FILE STATUS IS WS-FS.
    SELECT REL-FILE ASSIGN TO RELFILE
        ORGANIZATION IS RELATIVE ACCESS IS RANDOM
        RELATIVE KEY IS WS-RELKEY.
DATA DIVISION.
FILE SECTION.
FD  IN-FILE
    RECORD VARYING FROM 10 TO 80 DEPENDING ON WS-RECLEN.
01  IN-REC.
    05 IN-KEY         PIC X(5).
    05 IN-ALT         PIC X(5).
    05 IN-DATA        PIC X(70).
FD  REL-FILE.
01  REL-REC           PIC X(20).
WORKING-STORAGE SECTION.
01  WS-FS             PIC XX.
01  WS-RECLEN         PIC 9(4).
01  WS-RELKEY         PIC 9(4).
01  WS-UNUSED-REAL    PIC X.
PROCEDURE DIVISION.
0000-MAIN.
    OPEN INPUT IN-FILE.
    READ IN-FILE.
    DISPLAY IN-DATA.
    READ REL-FILE.
    DISPLAY REL-REC.
    GOBACK.
"""

    def test_clause_referenced_items_are_used(self):
        report = UnusedVariableAnalyzer().analyze(_parse_2(self.PROGRAM))
        unused = {item.name for item in report.unused_items}
        for name in ("WS-FS", "WS-RECLEN", "WS-RELKEY", "IN-KEY", "IN-ALT"):
            assert name not in unused, name
        # Positive control: an item nothing names is still reported.
        assert "WS-UNUSED-REAL" in unused
