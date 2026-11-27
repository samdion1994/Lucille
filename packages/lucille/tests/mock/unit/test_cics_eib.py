from pathlib import Path

import pytest

from lucille.cobol.api import normalize_fixed_format
from lucille.mock.analysis.cics_eib import cics_eib_plan
from lucille.mock.analysis.refusal import check_cics_eib_layout
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.splicer.cics_eib import reset_lines, working_storage_lines
from tests.cobol._builders import FAIL_FAST, parse

# Mirrors CUSTINQ's real shape (examples/custinq/CUSTINQ.cbl) plus the
# common EIBCALEN-first-invocation idiom: no LINKAGE SECTION, no DFHEIBLK
# declared anywhere, EIBCALEN referenced from ordinary PROCEDURE DIVISION
# code outside any EXEC CICS block.
EIB_REFERENCE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EIBSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       PROCEDURE DIVISION.
       0000-MAIN.
           IF EIBCALEN = 0
               DISPLAY 'FIRST INVOCATION'
           END-IF
           IF EIBAID = 'X'
               DISPLAY 'PF3 PRESSED'
           END-IF
           STOP RUN.
"""

# Ordinary non-CICS program: no EIB reference anywhere.
ORDINARY_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PLAINSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY WS-DONE
           STOP RUN.
"""

# Regression for a hyphenated data name that merely CONTAINS an EIB field
# name as a substring (COBOL identifiers may contain hyphens, which are not
# `\w` characters, so a plain `\b...\b` regex false-matches inside one) --
# this program never references the real EIBCALEN at all.
HYPHENATED_LOOKALIKE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOKALIKE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-EIBCALEN-SAVED PIC S9(4) COMP VALUE 0.

       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY WS-EIBCALEN-SAVED
           STOP RUN.
"""

# Regression for case-insensitive matching: COBOL identifiers are
# case-insensitive, so a lowercase EIB reference is exactly as real as an
# uppercase one.
LOWERCASE_REFERENCE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOWERSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       PROCEDURE DIVISION.
       0000-MAIN.
           IF eibcalen = 0
               DISPLAY 'FIRST INVOCATION'
           END-IF
           STOP RUN.
"""

# Program that hand-declares its own DFHEIBLK (e.g. via COPY DFHEIBLK) --
# synthesis must not double-declare it.
ALREADY_DECLARED_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OWNEIBSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DFHEIBLK.
           05  EIBCALEN PIC S9(4) COMP.

       PROCEDURE DIVISION.
       MAIN-PARA.
           IF EIBCALEN = 0
               DISPLAY 'FIRST INVOCATION'
           END-IF
           STOP RUN.
"""

# DFHRESP(...) used directly in an ordinary condition -- the CICS-translator
# macro-function this feature deliberately refuses (UNSUPPORTED_CICS_MACRO).
DFHRESP_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RESPSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP PIC S9(8) COMP VALUE 0.

       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-RESP = DFHRESP(NORMAL)
               DISPLAY 'OK'
           END-IF
           STOP RUN.
"""

# DFHCOMMAREA referenced but never declared anywhere -- unknowable size,
# UNSUPPORTED_CICS_DFHCOMMAREA.
UNDECLARED_DFHCOMMAREA_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMMSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY DFHCOMMAREA
           STOP RUN.
"""

# Regression: a hyphenated data name that merely CONTAINS "DFHCOMMAREA" as
# a substring must not trigger the undeclared-DFHCOMMAREA refusal -- this
# program never references the real DFHCOMMAREA at all.
HYPHENATED_DFHCOMMAREA_LOOKALIKE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMMLOOKALIKE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DFHCOMMAREA-LEN PIC 9(4) VALUE 0.

       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY WS-DFHCOMMAREA-LEN
           STOP RUN.
"""

# DFHCOMMAREA hand-declared in LINKAGE SECTION, no ENTRY at all -- the
# idiomatic CICS shape Part 1's generalized `linkage_plan` now covers
# instead of refusing here.
DECLARED_DFHCOMMAREA_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMMSAMP2.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DONE PIC X VALUE 'N'.

       LINKAGE SECTION.
       01  DFHCOMMAREA.
           05  CA-FIELD PIC X(10).

       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY DFHCOMMAREA
           STOP RUN.
"""


def _parse(source: str, name: str = "SAMP.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=name)
    assert result.success, result.errors
    assert not result.warnings
    lines = normalize_fixed_format(source.splitlines()).splitlines()
    return result.ast, lines


def test_cics_eib_plan_none_for_ordinary_program():
    program, lines = _parse(ORDINARY_SOURCE)
    assert cics_eib_plan(program, lines) is None


def test_cics_eib_plan_finds_referenced_fields():
    program, lines = _parse(EIB_REFERENCE_SOURCE)
    plan = cics_eib_plan(program, lines)
    assert plan is not None
    assert plan.referenced_names == ["EIBAID", "EIBCALEN"]


def test_cics_eib_plan_none_when_already_declared():
    program, lines = _parse(ALREADY_DECLARED_SOURCE)
    assert cics_eib_plan(program, lines) is None


def test_cics_eib_plan_none_for_hyphenated_lookalike_name():
    program, lines = _parse(HYPHENATED_LOOKALIKE_SOURCE)
    assert cics_eib_plan(program, lines) is None


def test_cics_eib_plan_finds_lowercase_reference():
    program, lines = _parse(LOWERCASE_REFERENCE_SOURCE)
    plan = cics_eib_plan(program, lines)
    assert plan is not None
    assert plan.referenced_names == ["EIBCALEN"]


def test_check_cics_eib_layout_clean_for_ordinary_program():
    program, lines = _parse(ORDINARY_SOURCE)
    assert check_cics_eib_layout(program, lines) == []


def test_check_cics_eib_layout_clean_for_eib_reference_program():
    program, lines = _parse(EIB_REFERENCE_SOURCE)
    assert check_cics_eib_layout(program, lines) == []


def test_check_cics_eib_layout_refuses_dfhresp_macro():
    program, lines = _parse(DFHRESP_SOURCE)
    reasons = check_cics_eib_layout(program, lines)
    assert any(r.code == "UNSUPPORTED_CICS_MACRO" for r in reasons)


def test_check_cics_eib_layout_refuses_undeclared_dfhcommarea():
    program, lines = _parse(UNDECLARED_DFHCOMMAREA_SOURCE)
    reasons = check_cics_eib_layout(program, lines)
    assert any(r.code == "UNSUPPORTED_CICS_DFHCOMMAREA" for r in reasons)


def test_check_cics_eib_layout_clean_for_hyphenated_dfhcommarea_lookalike():
    program, lines = _parse(HYPHENATED_DFHCOMMAREA_LOOKALIKE_SOURCE)
    assert check_cics_eib_layout(program, lines) == []


def test_check_cics_eib_layout_clean_when_dfhcommarea_is_declared():
    # Covered by Part 1's generalized linkage_plan (see test_linkage.py's
    # no-ENTRY DFHCOMMAREA case) instead of this guardrail.
    program, lines = _parse(DECLARED_DFHCOMMAREA_SOURCE)
    assert check_cics_eib_layout(program, lines) == []


def test_working_storage_lines_declares_dfheiblk_group():
    program, lines = _parse(EIB_REFERENCE_SOURCE)
    plan = cics_eib_plan(program, lines)
    ws_lines = working_storage_lines(plan)
    assert ws_lines[0] == "01  DFHEIBLK."
    joined = "\n".join(ws_lines)
    for name in ("EIBCALEN", "EIBAID", "EIBTIME", "EIBRESP2"):
        assert name in joined


def test_reset_lines_initializes_dfheiblk():
    program, lines = _parse(EIB_REFERENCE_SOURCE)
    plan = cics_eib_plan(program, lines)
    assert reset_lines(plan) == ["INITIALIZE DFHEIBLK"]


# Regression: executed bug hunt of 2026-10-05 (issues #139-#150); the executed
# counterparts are the test_<issue>_... tests under tests/mock/integration/.


DIB_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DIB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SEG    PIC X(20).
       01  WS-FOUND  PIC X VALUE "N".
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC DLI GU SEGMENT(CLAIM) INTO(WS-SEG) END-EXEC
           IF DIBSTAT = SPACES
               MOVE "Y" TO WS-FOUND
           ELSE
               MOVE "N" TO WS-FOUND
           END-IF
           GOBACK.
"""


DIB_CUT = """\
TESTSUITE "dib"
TESTCASE "found"
MOCK DLI "GU"
    MOVE "CLAIM-1" TO WS-SEG
END-MOCK
PERFORM MAIN-PARA
EXPECT WS-FOUND TO BE "Y"
TESTCASE "not found"
MOCK DLI "GU"
    MOVE "GE" TO DIBSTAT
END-MOCK
PERFORM MAIN-PARA
EXPECT WS-FOUND TO BE "N"
TESTCASE "found again after a GE"
MOCK DLI "GU"
    MOVE "CLAIM-2" TO WS-SEG
END-MOCK
PERFORM MAIN-PARA
EXPECT WS-FOUND TO BE "Y"
"""


def _parsed(cbl: str):
    from lucille.cobol.api import normalize_fixed_format

    return parse(cbl, recovery=FAIL_FAST).ast, normalize_fixed_format(
        cbl.splitlines()
    ).splitlines()


def test_145_dibstat_reference_plans_a_dlidib_block() -> None:
    from lucille.mock.analysis.cics_eib import cics_eib_plan
    from lucille.mock.splicer import cics_eib

    program, lines = _parsed(DIB_CBL)
    plan = cics_eib_plan(program, lines)
    assert plan is not None
    assert plan.referenced_names == []
    assert plan.dib_names == ["DIBSTAT"]
    storage = cics_eib.working_storage_lines(plan)
    assert storage[0] == "01  DLIDIB."
    assert any("DIBSTAT" in line for line in storage)
    assert not any("DFHEIBLK" in line for line in storage)
    assert cics_eib.reset_lines(plan) == ["INITIALIZE DLIDIB"]


def test_145_a_declared_dib_is_left_alone() -> None:
    from lucille.mock.analysis.cics_eib import cics_eib_plan

    cbl = DIB_CBL.replace(
        "       01  WS-SEG    PIC X(20).",
        "       01  DLIDIB.\n           05  DIBSTAT PIC XX.\n"
        "       01  WS-SEG    PIC X(20).",
    )
    program, lines = _parsed(cbl)
    assert cics_eib_plan(program, lines) is None


# Issue #245: a CICS LINK server's `IF EIBCALEN < LENGTH OF DFHCOMMAREA
# EXEC CICS ABEND` guard was always taken by the generated happy path (the
# reset zeroes EIBCALEN, and a mocked ABEND ends the run), so the scaffold's
# own VERIFYs for what follows failed. Every generated case now starts with
# the commarea a real LINK passes.

ENTERPRISE = Path(__file__).resolve().parents[2] / "cobol" / "samples" / "enterprise"

SEED = "    MOVE LENGTH OF DFHCOMMAREA TO EIBCALEN"


def _generate(tmp_path, name: str, *flags: str) -> str:
    from lucille.mock.cli.main import main

    out = tmp_path / f"{name}.cut"
    args = ["generate", str(ENTERPRISE / f"{name}.cbl"), *flags, "-o", str(out)]
    assert main(args) == 0
    return out.read_text()


@pytest.mark.parametrize(
    "flags", [(), ("--with-data", "--seed", "1"), ("--per-paragraph",)]
)
def test_link_server_cases_pass_the_commarea_issue_245(tmp_path, flags) -> None:
    lines = _generate(tmp_path, "CICSLINK", *flags).splitlines()
    performs = [i for i, line in enumerate(lines) if line.startswith("    PERFORM ")]
    assert performs
    starts = [i for i, line in enumerate(lines) if line.startswith("TESTCASE ")]
    for index in performs:
        # In the case's own setup, before its PERFORM (the COMMAREA the
        # caller passes may be MOVEd between them).
        start = max((s for s in starts if s < index), default=0)
        assert SEED in lines[start:index]


def test_first_time_path_of_a_pseudo_conversational_program_is_kept_issue_245(
    tmp_path,
) -> None:
    # CICSONLN's `IF EIBCALEN = 0` sends its fresh map: a genuine path, not
    # an ABEND guard.
    assert "EIBCALEN" not in _generate(tmp_path, "CICSONLN")


# Issue #269: an EIB field named only by the .cut (setup MOVE, EXPECT, a
# mock body) still gets the synthesized DFHEIBLK it needs to compile.

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CEIB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC   PIC X(10).
       01  WS-KEY   PIC X(5) VALUE "K1".
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS READ FILE('CUST') INTO(WS-REC) RIDFLD(WS-KEY)
           END-EXEC
           GOBACK.
"""

CUT = """\
TESTSUITE "eib"
TESTCASE "found"
    MOCK CICS "READ"
        MOVE "SMITH" TO WS-REC
    END-MOCK
    MOVE 0 TO EIBCALEN
    PERFORM MAIN-PARA
    EXPECT EIBRESP TO BE 0
"""


def test_eib_fields_named_only_in_the_cut_are_synthesized_issue_269(tmp_path) -> None:
    program = tmp_path / "CEIB.cbl"
    program.write_text(PROGRAM)
    cut = tmp_path / "CEIB.cut"
    cut.write_text(CUT)
    checked = run_static_checks(program, cut, None)
    assert checked.problems == []
    assert checked.cics_eib is not None
    assert checked.cics_eib.referenced_names == ["EIBCALEN", "EIBRESP"]


def test_no_eib_anywhere_synthesizes_nothing_issue_269(tmp_path) -> None:
    program = tmp_path / "CEIB.cbl"
    program.write_text(PROGRAM)
    cut = tmp_path / "CEIB.cut"
    cut.write_text(
        CUT.replace("    MOVE 0 TO EIBCALEN\n", "").replace(
            "    EXPECT EIBRESP TO BE 0\n", '    EXPECT WS-REC TO BE "SMITH"\n'
        )
    )
    assert run_static_checks(program, cut, None).cics_eib is None
