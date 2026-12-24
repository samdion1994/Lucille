"""Refusal gate: DECLARATIVES, ALTER, phantom terminator paragraphs, REDEFINES, CANCEL, shared lines and lossy copybook decodes."""

import pytest

from lucille.cobol.api import normalize_fixed_format as _normalize
from lucille.mock.analysis.mock_surface import _all_paragraphs, analyze
from lucille.mock.analysis.refusal import (
    check_expansion_warnings,
    check_nested_exec,
    check_test_case,
    check_whole_program,
)
from lucille.mock.analysis.source_map import annotate_nested_sites as _annotate
from lucille.mock.analysis.source_map import collect_scope_map as _scope_map
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.unit.refusal._helpers import COPY_PROGRAM_SOURCE, _case, _result

# --- DECLARATIVES and ALTER (audit 1.4, 1.5) ---------------------------------

DECLARATIVES_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DECLSAMP.

       PROCEDURE DIVISION.
       DECLARATIVES.
       ERR-SEC SECTION.
           USE AFTER ERROR PROCEDURE ON INPUT.
       ERR-PARA.
           CALL "ERRPGM".
       END DECLARATIVES.

       MAIN-SEC SECTION.
       MAIN-PARA.
           DISPLAY "HI".
           STOP RUN.
"""


ALTER_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALTSAMP.

       PROCEDURE DIVISION.
       MAIN-PARA.
           ALTER SWITCH-PARA TO PROCEED TO P-TWO.
           GO TO SWITCH-PARA.

       SWITCH-PARA.
           GO TO P-ONE.

       P-ONE.
           DISPLAY "1".

       P-TWO.
           DISPLAY "2".
"""


def test_whole_program_check_accepts_use_after_exception_declaratives():
    """Audit finding 1.4 refused every DECLARATIVES block. Since 2026-11-03
    a mocked file statement's exception outcome PERFORMs the USE AFTER
    procedure that applies and the reachability walk follows that edge
    (`analysis.declaratives`), so a USE AFTER ERROR ON INPUT passes the
    whole-program gate."""
    result = parse(DECLARATIVES_SOURCE, recovery=FAIL_FAST, filename="declsamp.cbl")
    assert result.success, result.errors
    assert not result.warnings
    reasons = check_whole_program(result)
    assert not any(r.code == "UNSUPPORTED_DECLARATIVES" for r in reasons)


def test_whole_program_check_refuses_use_before_reporting():
    """A USE BEFORE REPORTING runs before a Report Writer group, and
    GENERATE is mocked whole: still refused."""
    source = DECLARATIVES_SOURCE.replace(
        "USE AFTER ERROR PROCEDURE ON INPUT.", "USE BEFORE REPORTING DETAIL-LINE."
    )
    result = parse(source, recovery=FAIL_FAST, filename="declsamp.cbl")
    reasons = check_whole_program(result)
    assert any(
        r.code == "UNSUPPORTED_DECLARATIVES" and "REPORTING" in r.message
        for r in reasons
    )


def test_whole_program_check_refuses_declaratives_via_use_statement_fallback():
    """GH issue Landparty/mocky-mock#106: the primary DECLARATIVES signal
    (a stray paragraph literally named DECLARATIVES -- see
    _check_unsupported_control_flow's docstring) is a coincidental
    lucille.cobol parsing artifact, not a modeled flag. If that artifact is
    ever lost -- resynchronization after unrelated dropped content
    elsewhere in the program, or a future parser change -- the refusal
    must not silently disappear with it: a USE statement is legal nowhere
    outside a DECLARATIVES section, so its mere presence is an independent,
    structural signal that the same refusal fires on. Simulates the loss
    directly (renaming the AST paragraph) since the pinned lucille.cobol
    reliably leaves the artifact behind for every DECLARATIVES shape tried
    -- the whole point is that lu mock must not depend on that holding
    forever."""
    result = parse(DECLARATIVES_SOURCE, recovery=FAIL_FAST, filename="declsamp.cbl")
    assert result.success, result.errors
    procedure = result.ast.get_division("PROCEDURE")
    # Remove every primary signal: the modelled ``declarative`` section flag
    # (lu cobol 2026-09-15+) and, on an older parser, the stray
    # DECLARATIVES paragraph artifact. Only the USE statement remains.
    removed = False
    for section in procedure._sections.values():
        if section.get_metadata("declarative"):
            section.set_metadata("declarative", False)
            removed = True
    for paragraph in _all_paragraphs(procedure):
        if paragraph.paragraph_name.upper() == "DECLARATIVES":
            paragraph.paragraph_name = "NOT-DECLARATIVES-ANYMORE"
            removed = True
    assert removed  # precondition: a primary signal was there to remove
    reasons = check_whole_program(result)
    declaratives = [r for r in reasons if r.code == "UNSUPPORTED_DECLARATIVES"]
    assert len(declaratives) == 1
    assert "USE statement" in declaratives[0].message


def test_whole_program_check_accepts_alter_of_a_plain_go_to():
    """Audit finding 1.5 refused every ALTER. Since 2026-11-03 the ALTER
    runs real, the analyses see the altered GO TO as naming every ALTER
    target (`analysis.alter`), and each case starts unaltered."""
    result = parse(ALTER_SOURCE, recovery=FAIL_FAST, filename="altsamp.cbl")
    assert result.success, result.errors
    assert not result.warnings  # precondition: ALTER parses warning-free
    assert not [r for r in check_whole_program(result) if r.code == "UNSUPPORTED_ALTER"]


def test_whole_program_check_refuses_alter_of_a_paragraph_that_is_no_go_to():
    source = ALTER_SOURCE.replace(
        "       SWITCH-PARA.\n           GO TO P-ONE.\n",
        '       SWITCH-PARA.\n           DISPLAY "X"\n           GO TO P-ONE.\n',
    )
    result = parse(source, recovery=FAIL_FAST, filename="altsamp.cbl")
    assert result.success, result.errors
    alter = [r for r in check_whole_program(result) if r.code == "UNSUPPORTED_ALTER"]
    assert len(alter) == 1
    assert "'SWITCH-PARA'" in alter[0].message
    assert "not one plain GO TO" in alter[0].message


def test_whole_program_check_does_not_flag_clean_programs_for_control_flow():
    assert check_whole_program(_result()) == []


# --- phantom arithmetic-terminator paragraphs (2026-08-10 audit Finding 2) ---

PHANTOM_PARAGRAPH_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PHANTOMSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X               PIC 9(4) VALUE 1.
       01  WS-RESULT          PIC X(10) VALUE "UNSET".

       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE "START" TO WS-RESULT.
           ADD 1 TO WS-X
           END-ADD.
           MOVE "DONE" TO WS-RESULT.
"""


# Negative control: a paragraph legitimately named after job-completion
# convention, not one of the five reserved arithmetic scope terminators --
# a guard matching the broad `^END-[A-Z]+\\.$` pattern instead of the exact
# five names would wrongly refuse this valid program.
LEGITIMATE_END_PARAGRAPH_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ENDRUNSAMP.

       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY "WORKING".
           PERFORM END-OF-JOB.

       END-OF-JOB.
           DISPLAY "DONE".
           STOP RUN.
"""


def _assert_phantom_terminator_handled(result, terminator: str) -> None:
    """The guard's contract is version-dependent on purpose. lu cobol
    releases before its 2026-09-02 statement-coverage work parse a
    standalone `END-ADD.` (and the four siblings) as a PARAGRAPH named
    END-ADD, silently reparenting everything after it -- the refusal gate
    must catch that. Releases at or after that work consume the terminator
    as the arithmetic statement's own scope terminator, so no phantom
    paragraph exists and the guard must stay dormant (refusing a correctly
    parsed program would be an over-refusal). Either outcome is asserted
    exactly; the one thing that must never happen is a phantom paragraph
    the gate lets through."""
    assert result.success, result.errors
    assert not result.warnings  # precondition: nothing else would catch it
    paragraph_names = {
        p.paragraph_name for p in result.ast.procedure_division.paragraphs
    }
    reasons = check_whole_program(result)
    phantom = [r for r in reasons if r.code == "UNSUPPORTED_PHANTOM_PARAGRAPH"]
    if terminator in paragraph_names:
        # older lu cobol: the upstream bug reproduces, the guard fires
        assert len(phantom) == 1
        assert terminator in phantom[0].message
    else:
        # fixed lu cobol: the terminator was consumed, every statement
        # stayed in MAIN-PARA, and the guard has nothing to refuse
        assert paragraph_names == {"MAIN-PARA"}
        assert phantom == []


def test_whole_program_check_refuses_phantom_arithmetic_terminator_paragraph():
    """2026-08-10 audit Finding 2: lucille.cobol parsed a standalone
    `END-ADD.` (and the SUBTRACT/MULTIPLY/DIVIDE/COMPUTE siblings) as a
    paragraph name rather than consuming it as ADD's scope terminator,
    silently reparenting every following statement -- warning-free, so
    nothing else catches it. Fail closed like DECLARATIVES/ALTER. Fixed
    upstream in lucille cobol's 2026-09-02 statement-coverage work; see
    `_assert_phantom_terminator_handled` for the two accepted outcomes."""
    result = parse(
        PHANTOM_PARAGRAPH_SOURCE, recovery=FAIL_FAST, filename="phantomsamp.cbl"
    )
    _assert_phantom_terminator_handled(result, "END-ADD")


# A paragraph header written END-ADD (no ADD precedes it). Up to 3.x
# lu cobol parsed it as a paragraph; 4.0 reads the reserved word as a
# stray terminator and keeps its statements in MAIN-PARA. The guard is kept
# for an AST that still carries such a paragraph, so the test below renames
# a real paragraph to reach it.
REAL_PHANTOM_NAMED_PARAGRAPH_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PHANTOMNAME.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESULT           PIC X(5).

       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE "START" TO WS-RESULT.
       OTHER-PARA.
           MOVE "DONE" TO WS-RESULT.
"""


def test_whole_program_check_refuses_paragraph_literally_named_after_terminator():
    result = parse(
        REAL_PHANTOM_NAMED_PARAGRAPH_SOURCE, recovery=FAIL_FAST, filename="phn.cbl"
    )
    assert result.success, result.errors
    [other] = [
        p
        for p in result.ast.procedure_division.paragraphs
        if p.paragraph_name == "OTHER-PARA"
    ]
    other.paragraph_name = "END-ADD"
    reasons = check_whole_program(result)
    phantom = [r for r in reasons if r.code == "UNSUPPORTED_PHANTOM_PARAGRAPH"]
    assert len(phantom) == 1
    assert "END-ADD" in phantom[0].message


# The other four reserved terminators, each with its own minimal fixture
# (SUBTRACT/MULTIPLY/DIVIDE/COMPUTE have different parser classes than ADD
# in lucille.cobol -- code-review follow-up on the 2026-08-10 audit fix, not
# safe to assume from ADD's shape alone).
_OTHER_PHANTOM_TERMINATOR_STATEMENTS = {
    "SUBTRACT": ("SUBTRACT 1 FROM WS-X", "END-SUBTRACT"),
    "MULTIPLY": ("MULTIPLY WS-X BY 2", "END-MULTIPLY"),
    "DIVIDE": ("DIVIDE WS-X BY WS-Y GIVING WS-X", "END-DIVIDE"),
    "COMPUTE": ("COMPUTE WS-X = WS-Y + 1", "END-COMPUTE"),
}


@pytest.mark.parametrize(
    "verb, statement_and_terminator",
    _OTHER_PHANTOM_TERMINATOR_STATEMENTS.items(),
)
def test_whole_program_check_refuses_every_phantom_arithmetic_terminator(
    verb, statement_and_terminator
):
    statement, terminator = statement_and_terminator
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PHANTOMALL.\n"
        "\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-X               PIC 9(4) VALUE 1.\n"
        "       01  WS-Y               PIC 9(4) VALUE 2.\n"
        "\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"           {statement}\n"
        f"           {terminator}.\n"
    )
    result = parse(source, recovery=FAIL_FAST, filename="phantomall.cbl")
    _assert_phantom_terminator_handled(result, terminator)


def test_whole_program_check_allows_legitimate_end_prefixed_paragraph():
    """Regression guard against over-refusing: a paragraph name that merely
    starts with END- (END-OF-JOB) but isn't one of the five reserved
    arithmetic terminators must not be flagged."""
    result = parse(
        LEGITIMATE_END_PARAGRAPH_SOURCE, recovery=FAIL_FAST, filename="endrunsamp.cbl"
    )
    assert result.success, result.errors
    assert not result.warnings
    reasons = check_whole_program(result)
    assert not any(r.code == "UNSUPPORTED_PHANTOM_PARAGRAPH" for r in reasons)


# --- REDEFINES data items -----------------------------------------------------

# Two REDEFINES of the same nested (level 05) item, back-to-back: one
# elementary with an explicit PICTURE, one a PICTURE-less group (its shape
# comes from its own children). Column widths are kept well inside the
# fixed-format code area (columns 8-72) -- REDEFINES itself parses cleanly;
# see lucille cobol's test_data_division_branches.py for the AST-level checks.
REDEFINES_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REDEFSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RECORD.
           05  VARIABLE           PIC X(08).
           05  VARIABLE-NAME REDEFINES VARIABLE PIC 9(08).
           05  BARIABLE REDEFINES VARIABLE.
               10  BARIABLE-B1  PIC X(04).
               10  BARIABLE-B2  PIC X(04).

       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""


def test_redefines_data_items_parse_clean_with_no_warnings():
    """Precondition for the no-refusal check below: a program declaring both
    REDEFINES shapes must parse warning-free, or PARSE_WARNING would refuse
    it regardless of what this test is actually checking."""
    result = parse(REDEFINES_SOURCE, recovery=FAIL_FAST, filename="redefsamp.cbl")
    assert result.success, result.errors
    assert result.warnings == []


def test_whole_program_check_does_not_flag_redefines_data_items():
    result = parse(REDEFINES_SOURCE, recovery=FAIL_FAST, filename="redefsamp.cbl")
    assert check_whole_program(result) == []


# --- CANCEL coverage (audit 1.6) ----------------------------------------------

CANCEL_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CANSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AMOUNT          PIC 9(5)V99.

       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "SUBPGM" USING WS-AMOUNT.
           CANCEL "SUBPGM".

       CANCEL-ONLY-PARA.
           CANCEL "SUBPGM".
"""


def test_reachable_cancel_is_covered_by_matching_call_mock():
    """CANCEL of a program whose CALLs the case mocks is a guaranteed
    GnuCOBOL no-op (the mocked CALL never loads the module), so it counts
    as covered -- left in place, never spliced."""
    result = parse(CANCEL_SOURCE, recovery=FAIL_FAST, filename="cansamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("MAIN-PARA", call_names={"SUBPGM"})
    )
    assert reasons == []


def test_reachable_cancel_without_call_mock_refuses():
    result = parse(CANCEL_SOURCE, recovery=FAIL_FAST, filename="cansamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("MAIN-PARA", call_names=()))
    codes = [r.code for r in reasons]
    assert "UNMOCKED_CALL" in codes  # the CALL itself still refuses
    assert "UNMOCKED_CANCEL" in codes


def test_call_mock_covering_only_a_cancel_is_not_unmatched():
    """A MOCK CALL "SUBPGM" whose only reachable use is covering a CANCEL
    must not be flagged UNMATCHED_MOCK -- covering the CANCEL is its job."""
    result = parse(CANCEL_SOURCE, recovery=FAIL_FAST, filename="cansamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("CANCEL-ONLY-PARA", call_names={"SUBPGM"})
    )
    assert reasons == []


# --- top-level "owns its line" guard (audit 2.1) ------------------------------

SHARED_LINE_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SHARESAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A               PIC 9(3).

       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO WS-A CALL "SHAREPGM" USING WS-A.

       ONE-LINER-PARA. CALL "LINERPGM" USING WS-A.

       CLEAN-PARA.
           CALL "CLEANPGM" USING WS-A.
"""


def _annotated_shared_surface():
    result = parse(SHARED_LINE_SOURCE, recovery=FAIL_FAST, filename="sharesamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    lines = _normalize(SHARED_LINE_SOURCE.splitlines()).splitlines()
    _annotate(surface, _scope_map(result.ast, lines), lines)
    return result, surface


def test_mocked_top_level_call_sharing_its_line_refuses():
    """Audit finding 2.1: `MOVE 1 TO WS-A CALL "X" USING WS-A.` on one line
    used to be spliced whole-line, silently deleting the MOVE."""
    result, surface = _annotated_shared_surface()
    reasons = check_test_case(
        surface, result.ast, _case("MAIN-PARA", call_names={"SHAREPGM"})
    )
    layout = [r for r in reasons if r.code == "UNSUPPORTED_MOCK_TARGET_LAYOUT"]
    assert len(layout) == 1
    assert "does not start its own line" in layout[0].message


def test_mocked_call_in_one_line_paragraph_refuses():
    """`P1. CALL "X".` -- splicing would comment out the paragraph header."""
    result, surface = _annotated_shared_surface()
    reasons = check_test_case(
        surface, result.ast, _case("ONE-LINER-PARA", call_names={"LINERPGM"})
    )
    assert any(r.code == "UNSUPPORTED_MOCK_TARGET_LAYOUT" for r in reasons)


def test_mocked_top_level_call_owning_its_line_still_passes():
    result, surface = _annotated_shared_surface()
    reasons = check_test_case(
        surface, result.ast, _case("CLEAN-PARA", call_names={"CLEANPGM"})
    )
    assert reasons == []


def test_unmocked_top_level_exec_sharing_its_line_refuses_program_wide():
    """An unmocked EXEC gets a trap splice regardless of reachability, so a
    layout problem on a top-level EXEC refuses the whole program."""
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXECSHARE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-ID              PIC 9(5).

       PROCEDURE DIVISION.
       SQL-PARA. EXEC SQL DELETE FROM T WHERE ID = :WS-ID END-EXEC.

       OTHER-PARA.
           DISPLAY "HI".
"""
    result = parse(source, recovery=FAIL_FAST, filename="execshare.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    lines = _normalize(source.splitlines()).splitlines()
    _annotate(surface, _scope_map(result.ast, lines), lines)
    reasons = check_nested_exec(surface)
    unspliceable = [r for r in reasons if r.code == "UNSPLICEABLE_EXEC"]
    assert len(unspliceable) == 1
    assert "does not start its own line" in unspliceable[0].message


# Regression: bug hunt round 11.


# --- lossy copybook decode refusal is still live -------------------------------


def test_cp1252_copybook_refuses_only_when_the_decode_is_lossy(tmp_path):
    """The round-10 finding: lu cobol now decodes a non-UTF-8 byte near
    the top of a copybook as cp1252 (lossless), so no EXPANSION_WARNING
    must fire for it; the refusal stays pinned by
    refusal/test_whole_program.py::test_expansion_warnings_refuse_lossy_copybook_decode
    for the case that is still lossy."""
    from lucille.cobol.api import expand_copybooks

    (tmp_path / "BADREC.CPY").write_bytes(
        b"       01  BAD-FIELD PIC X(5) VALUE 'ab\xffcd'.\n"
    )
    expansion = expand_copybooks(COPY_PROGRAM_SOURCE, copybook_paths=[str(tmp_path)])
    refusals = check_expansion_warnings(expansion)
    if "abÿcd" in expansion.expanded_source:
        # lu cobol releases that detect cp1252 decode the byte
        # losslessly: nothing to refuse.
        assert refusals == []
    else:
        # Older published releases still decode it lossily (U+FFFD) and
        # warn; that warning must still refuse. The compat CI job runs
        # the published wheel, so both branches are exercised.
        assert "\ufffd" in expansion.expanded_source
        assert refusals


def test_real_file_top_level_passthrough_on_shared_line_not_refused(tmp_path):
    """Wave 2 bug fix: top-level USE REAL FILE pass-through statements sharing
    a line are never spliced, so UNSUPPORTED_MOCK_TARGET_LAYOUT must not fire
    (while non-pass-through MOCK WRITE on the same line still refuses)."""
    from lucille.mock.engine.checks import run_static_checks

    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RFLAY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-F ASSIGN TO "OUTF"
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-F.
       01  OUT-REC PIC X(4).
       WORKING-STORAGE SECTION.
       01  WS-FS PIC XX VALUE "00".
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT OUT-F
           MOVE "ABCD" TO OUT-REC WRITE OUT-REC
           CLOSE OUT-F
           GOBACK.
       OTHER-PARA.
           MOVE "EFGH" TO OUT-REC WRITE OUT-REC
           GOBACK.
"""
    cbl = tmp_path / "RFLAY.cbl"
    cbl.write_text(source, encoding="utf-8")

    cut_real = tmp_path / "real.cut"
    cut_real.write_text(
        'TESTSUITE "RFLAY"\n'
        'TESTCASE "pass-through shared line"\n'
        "    USE REAL FILE OUT-F\n"
        "    PERFORM MAIN-PARA\n"
        '    EXPECT WS-FS TO BE "00"\n',
        encoding="utf-8",
    )
    checked_real = run_static_checks(cbl, cut_real, None)
    assert checked_real.problems == []

    cut_mock = tmp_path / "mock.cut"
    cut_mock.write_text(
        'TESTSUITE "RFLAY"\n'
        'TESTCASE "mocked shared line refused"\n'
        "    MOCK OPEN OUT-F\n"
        '        MOVE "00" TO WS-FS\n'
        "    END-MOCK\n"
        "    MOCK WRITE OUT-REC\n"
        '        MOVE "00" TO WS-FS\n'
        "    END-MOCK\n"
        "    MOCK CLOSE OUT-F\n"
        '        MOVE "00" TO WS-FS\n'
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
        '    EXPECT WS-FS TO BE "00"\n',
        encoding="utf-8",
    )
    checked_mock = run_static_checks(cbl, cut_mock, None)
    assert any("UNSUPPORTED_MOCK_TARGET_LAYOUT" in p for p in checked_mock.problems), (
        checked_mock.problems
    )
