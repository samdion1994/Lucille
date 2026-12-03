"""Unit tests for DFHVALUE(...) CVDA expansion and DETAIL USE BEFORE REPORTING."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.api import normalize_fixed_format, strip_compiler_directives
from lucille.mock.analysis.cics_resp import (
    DFHVALUE_VALUES,
    expand_dfhvalue,
    expand_dfhvalue_text,
    value_expansion_note,
)
from lucille.mock.analysis.declaratives import unsupported_use, use_procedures
from lucille.mock.analysis.refusal import check_cics_eib_layout
from lucille.mock.dsl.parser import CutParseError, parse_cut
from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.engine.checks import run_static_checks

CICS_CVDA_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CVDASTAT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-OPEN-STATUS      PIC S9(8) COMP VALUE 0.
       01  WS-ENABLE-STATUS    PIC S9(8) COMP VALUE 0.
       01  WS-TYPE             PIC S9(8) COMP VALUE 0.
       01  WS-FLAG             PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS INQUIRE FILE('CUSTFILE')
               OPENSTATUS(WS-OPEN-STATUS)
               ENABLESTATUS(WS-ENABLE-STATUS)
           END-EXEC
           IF WS-OPEN-STATUS = DFHVALUE(OPEN)
               AND WS-ENABLE-STATUS = DFHVALUE(ENABLED)
               MOVE 'Y' TO WS-FLAG
           END-IF
           MOVE DFHVALUE(CHAR) TO WS-TYPE
           DISPLAY 'DFHVALUE(CLOSED)'
           GOBACK.
"""

CICS_CVDA_CUT = """\
TESTSUITE "CVDASTAT"

TESTCASE "file is open and enabled"
    MOCK CICS "INQUIRE FILE"
        MOVE DFHVALUE(OPEN) TO WS-OPEN-STATUS
        MOVE DFHVALUE(ENABLED) TO WS-ENABLE-STATUS
    END-MOCK
    PERFORM MAIN-PARA
    EXPECT WS-FLAG TO BE "Y"
    EXPECT WS-TYPE TO BE DFHVALUE(CHAR)
"""


def _norm_lines(source: str) -> list[str]:
    return normalize_fixed_format(
        strip_compiler_directives(source).splitlines()
    ).splitlines()


def test_dfhvalue_table_matches_ibm_cics_ts_values() -> None:
    assert DFHVALUE_VALUES["OPEN"] == 18
    assert DFHVALUE_VALUES["CLOSED"] == 19
    assert DFHVALUE_VALUES["ENABLED"] == 23
    assert DFHVALUE_VALUES["DISABLED"] == 24
    assert DFHVALUE_VALUES["READABLE"] == 35
    assert DFHVALUE_VALUES["UPDATABLE"] == 37
    assert DFHVALUE_VALUES["CHAR"] == 1019
    assert DFHVALUE_VALUES["BIT"] == 1020
    assert DFHVALUE_VALUES["NORMAL"] == 1016


def test_expand_dfhvalue_preserves_columns_and_skips_strings() -> None:
    lines = _norm_lines(CICS_CVDA_CBL)
    expanded, hits = expand_dfhvalue(list(lines))
    assert [len(ln) for ln in expanded] == [len(ln) for ln in lines]
    assert [(h.name, h.value) for h in hits] == [
        ("OPEN", 18),
        ("ENABLED", 23),
        ("CHAR", 1019),
    ]
    joined = "\n".join(expanded)
    assert "WS-OPEN-STATUS = 18" in joined
    assert "WS-ENABLE-STATUS = 23" in joined
    assert "MOVE 1019" in joined
    assert "DISPLAY 'DFHVALUE(CLOSED)'" in joined
    note = value_expansion_note(hits)
    assert "OPEN=18" in note
    assert "ENABLED=23" in note
    assert "CHAR=1019" in note


def test_expand_dfhvalue_text_expands_known_and_reports_unknown() -> None:
    text, unknown = expand_dfhvalue_text(
        "MOVE DFHVALUE(OPEN) TO WS-STAT *> DFHVALUE(NOSUCH)"
    )
    assert text == "MOVE 18 TO WS-STAT *> DFHVALUE(NOSUCH)"
    assert unknown == []

    bad_text, bad_unknown = expand_dfhvalue_text("MOVE DFHVALUE(BOGUSCVDA) TO WS-X")
    assert bad_text == "MOVE DFHVALUE(BOGUSCVDA) TO WS-X"
    assert bad_unknown == ["BOGUSCVDA"]


def test_parse_cut_expands_dfhvalue_and_rejects_unknown() -> None:
    suite = parse_cut(CICS_CVDA_CUT)
    body = suite.test_cases[0].mocks[0].body_lines
    assert "MOVE 18 TO WS-OPEN-STATUS" in body
    assert "MOVE 23 TO WS-ENABLE-STATUS" in body
    expect_values = [exp.expected_value for exp in suite.test_cases[0].expectations]
    assert "1019" in expect_values

    with pytest.raises(CutParseError, match="DFHVALUE\\(NOSUCHCVDA\\)"):
        parse_cut(
            'TESTSUITE "T"\n'
            'TESTCASE "bad"\n'
            '    MOCK CICS "INQUIRE FILE"\n'
            "        MOVE DFHVALUE(NOSUCHCVDA) TO WS-X\n"
            "    END-MOCK\n"
            "    PERFORM MAIN-PARA\n"
        )


def test_run_static_checks_accepts_known_dfhvalue_and_refuses_unknown(
    tmp_path: Path,
) -> None:
    cbl = tmp_path / "CVDASTAT.cbl"
    cut = tmp_path / "CVDASTAT.cut"
    cbl.write_text(CICS_CVDA_CBL, encoding="utf-8")
    cut.write_text(CICS_CVDA_CUT, encoding="utf-8")
    checked = run_static_checks(cbl, cut, None)
    assert checked.ok, checked.problems
    assert any("OPEN=18" in note and "CHAR=1019" in note for note in checked.notes)

    bad_cbl = tmp_path / "BADCVDA.cbl"
    bad_cbl.write_text(
        CICS_CVDA_CBL.replace("DFHVALUE(CHAR)", "DFHVALUE(UNKNOWN99)"),
        encoding="utf-8",
    )
    bad_checked = run_static_checks(bad_cbl, cut, None)
    assert not bad_checked.ok
    assert any("UNSUPPORTED_CICS_MACRO" in p for p in bad_checked.problems)
    ast = parse_cobol(bad_cbl.read_text(encoding="utf-8")).ast
    assert ast is not None
    reasons = check_cics_eib_layout(
        ast, _norm_lines(bad_cbl.read_text(encoding="utf-8"))
    )
    assert [r.code for r in reasons] == ["UNSUPPORTED_CICS_MACRO"]


DETAIL_REPORTING_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RPTDET.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT REPORT-FILE ASSIGN TO RPTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  REPORT-FILE
           REPORT IS SALES-REPORT.
       WORKING-STORAGE SECTION.
       01  WS-AMOUNT           PIC 9(5) VALUE 100.
       01  WS-LABEL            PIC X(10) VALUE SPACES.
       REPORT SECTION.
       RD  SALES-REPORT
           PAGE LIMIT IS 60 LINES.
       01  DETAIL-LINE TYPE IS DETAIL.
           05  LINE PLUS 1.
               10  COLUMN 1 PIC X(10) SOURCE WS-LABEL.
       PROCEDURE DIVISION.
       DECLARATIVES.
       PREP-DETAIL SECTION.
           USE BEFORE REPORTING DETAIL-LINE.
       PREP-DETAIL-PARA.
           MOVE 'READY' TO WS-LABEL.
       END DECLARATIVES.
       MAIN-SECTION SECTION.
       0000-MAIN.
           OPEN OUTPUT REPORT-FILE
           INITIATE SALES-REPORT
           GENERATE DETAIL-LINE
           TERMINATE SALES-REPORT
           CLOSE REPORT-FILE
           STOP RUN.
"""

DETAIL_REPORTING_CUT = """\
TESTSUITE "RPTDET"

TESTCASE "runs detail reporting declarative before generate"
    MOCK OPEN REPORT-FILE
    END-MOCK
    MOCK INITIATE SALES-REPORT
    END-MOCK
    MOCK GENERATE DETAIL-LINE
    END-MOCK
    MOCK TERMINATE SALES-REPORT
    END-MOCK
    MOCK CLOSE REPORT-FILE
    END-MOCK
    PERFORM 0000-MAIN
    EXPECT WS-LABEL TO BE "READY"
"""


def test_detail_use_before_reporting_is_supported_and_spliced(tmp_path: Path) -> None:
    ast = parse_cobol(DETAIL_REPORTING_CBL).ast
    assert ast is not None
    assert unsupported_use(ast) is None
    uses = use_procedures(ast)
    assert uses is not None
    assert uses.by_report_group == {"DETAIL-LINE": "PREP-DETAIL"}
    assert uses.reporting_perform_lines("DETAIL-LINE") == ["PERFORM PREP-DETAIL"]

    cbl = tmp_path / "RPTDET.cbl"
    cut = tmp_path / "RPTDET.cut"
    cbl.write_text(DETAIL_REPORTING_CBL, encoding="utf-8")
    cut.write_text(DETAIL_REPORTING_CUT, encoding="utf-8")
    checked = run_static_checks(cbl, cut, None)
    assert checked.ok, checked.problems
    assert checked.surface is not None
    assert checked.lines is not None
    assert checked.suite is not None
    instrumented = build_instrumented(checked, BuildOptions())
    assert "PERFORM PREP-DETAIL" in "\n".join(instrumented.source())


def test_suppress_in_detail_use_before_reporting_stays_refused() -> None:
    src = DETAIL_REPORTING_CBL.replace(
        "           MOVE 'READY' TO WS-LABEL.",
        "           SUPPRESS PRINTING.",
    )
    ast = parse_cobol(src).ast
    assert ast is not None
    problem = unsupported_use(ast)
    assert problem is not None
    assert "SUPPRESS" in problem


def test_non_detail_use_before_reporting_stays_refused() -> None:
    src = DETAIL_REPORTING_CBL.replace(
        "TYPE IS DETAIL.",
        "TYPE IS PAGE HEADING.",
    )
    ast = parse_cobol(src).ast
    assert ast is not None
    problem = unsupported_use(ast)
    assert problem is not None
    assert "non-DETAIL" in problem


def test_dfhvalue_in_value_clause_and_omitted_detail_type_and_section_generate(
    tmp_path: Path,
) -> None:
    cbl_val = CICS_CVDA_CBL.replace(
        "01  WS-OPEN-STATUS      PIC S9(8) COMP VALUE 0.",
        "01  WS-OPEN-STATUS      PIC S9(8) COMP VALUE DFHVALUE(OPEN).",
    )
    cbl = tmp_path / "CVDAVAL.cbl"
    cut = tmp_path / "CVDAVAL.cut"
    cbl.write_text(cbl_val, encoding="utf-8")
    cut.write_text(CICS_CVDA_CUT, encoding="utf-8")
    checked = run_static_checks(cbl, cut, None)
    assert checked.ok, checked.problems
    assert any("OPEN=18" in n for n in checked.notes)

    # Omitted TYPE clause on 01 report group defaults to DETAIL, and GENERATE
    # directly under a non-declarative SECTION (empty paragraph_name) must still
    # be spliced with PERFORM PREP-DETAIL.
    src_implicit_detail = DETAIL_REPORTING_CBL.replace(
        "01  DETAIL-LINE TYPE IS DETAIL.",
        "01  DETAIL-LINE.",
    ).replace(
        "       MAIN-SECTION SECTION.\n       0000-MAIN.\n",
        "       MAIN-SECTION SECTION.\n",
    )
    cut_sec = DETAIL_REPORTING_CUT.replace(
        "PERFORM 0000-MAIN",
        "PERFORM MAIN-SECTION",
    )
    rcbl = tmp_path / "RPTIMP.cbl"
    rcut = tmp_path / "RPTIMP.cut"
    rcbl.write_text(src_implicit_detail, encoding="utf-8")
    rcut.write_text(cut_sec, encoding="utf-8")
    rchecked = run_static_checks(rcbl, rcut, None)
    assert rchecked.ok, rchecked.problems
    inst = build_instrumented(rchecked, BuildOptions())
    assert "PERFORM PREP-DETAIL" in "\n".join(inst.source())

    # Literal containing U+2028 must not split the scanner and expand DFHVALUE inside quotes.
    from lucille.mock.analysis.cics_resp import expand_dfhvalue_source

    lit_src = "           DISPLAY 'A\u2028DFHVALUE(OPEN)'\n"
    assert expand_dfhvalue_source(lit_src) == lit_src
