"""Refusal gate, per-case checks: the file-statement family, GO TO, SECTION PERFORMs and SEARCH WHEN bodies."""

from lucille.mock.analysis.mock_surface import analyze
from lucille.mock.analysis.refusal import check_test_case
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.unit.refusal._helpers import _case

# START/UNLOCK/SORT are file I/O just like OPEN/READ/WRITE; console ACCEPT
# reads stdin at runtime. All must hit the per-case refusal gate when
# reachable, and must NOT when the test only reaches pure-compute paragraphs.
FILE_FAMILY_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FILEFAM.

       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ORDER-FILE ASSIGN TO "ORDERS"
               ORGANIZATION IS INDEXED
               RECORD KEY IS ORDER-KEY.

       DATA DIVISION.
       FILE SECTION.
       FD  ORDER-FILE.
       01  ORDER-RECORD.
           05  ORDER-KEY      PIC X(5).
           05  ORDER-BODY     PIC X(6).

       WORKING-STORAGE SECTION.
       01  WS-KEY             PIC X(5).
       01  WS-NAME            PIC X(10).

       PROCEDURE DIVISION.
       STARTS-THE-FILE.
           START ORDER-FILE KEY IS EQUAL TO ORDER-KEY.

       SORTS-THE-FILE.
           SORT SORT-FILE ON ASCENDING KEY WS-KEY
               USING IN-FILE GIVING OUT-FILE.

       READS-THE-CONSOLE.
           ACCEPT WS-NAME.

       CALLS-STARTS-THE-FILE.
           PERFORM STARTS-THE-FILE.

       PURE-COMPUTE.
           MOVE WS-KEY TO WS-NAME.
"""


def _file_family_result():
    result = parse(FILE_FAMILY_SOURCE, recovery=FAIL_FAST, filename="filefam.cbl")
    assert result.success, result.errors
    return result


def test_per_case_check_refuses_reachable_start_statement():
    result = _file_family_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("CALLS-STARTS-THE-FILE", call_names=())
    )
    assert any(r.code == "UNMOCKED_FILE_OP" for r in reasons)


def test_per_case_check_refuses_reachable_sort_statement():
    # SORTS-THE-FILE's `SORT ... USING ... GIVING ...` is the plain
    # file-to-file form -- no INPUT/OUTPUT PROCEDURE -- so it is mockable
    # (MockCategory.SORT) since the SORT/MERGE USING/GIVING mocking
    # feature landed; an unmocked reachable site refuses UNMOCKED_FILE_OP
    # like any other file-op boundary, not UNSUPPORTED_SORT_MERGE (that
    # code is now reserved for the INPUT/OUTPUT PROCEDURE form -- see
    # test_sort_merge_mocking.py for both).
    result = _file_family_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("SORTS-THE-FILE", call_names=())
    )
    assert any(r.code == "UNMOCKED_FILE_OP" for r in reasons)


def test_per_case_check_refuses_reachable_console_accept():
    result = _file_family_result()
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("READS-THE-CONSOLE", call_names=())
    )
    assert any(r.code == "UNMOCKED_CONSOLE_ACCEPT" for r in reasons)


def test_per_case_check_allows_pure_compute_next_to_file_family():
    result = _file_family_result()
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("PURE-COMPUTE", call_names=()))
    assert reasons == []


# --- GO TO edges (audit 1.1) -------------------------------------------------

# The audit's own repro: MAIN-PARA reaches HIDDEN-PARA only via GO TO. A BFS
# that traverses only PerformStatement edges never sees HIDDEN-PARA and lets
# its CALL stay live (fail-open). GO TO EXIT-PARA is idiomatic COBOL, so
# refusing GO TO outright is not an option -- the edge must be modeled.
GOTO_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AMOUNT          PIC 9(5)V99.

       PROCEDURE DIVISION.
       MAIN-PARA.
           GO TO HIDDEN-PARA.

       HIDDEN-PARA.
           CALL "REALPGM" USING WS-AMOUNT.
"""


# Computed GO TO: every target of GO TO ... DEPENDING ON is a real edge.
DEPENDING_GOTO_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEPSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X               PIC 9.
       01  WS-AMOUNT          PIC 9(5)V99.

       PROCEDURE DIVISION.
       MAIN-PARA.
           GO TO P-ONE P-TWO P-THREE DEPENDING ON WS-X.

       P-ONE.
           DISPLAY "1".

       P-TWO.
           DISPLAY "2".

       P-THREE.
           CALL "THIRDPGM" USING WS-AMOUNT.
"""


BAD_GOTO_SOURCE = GOTO_SOURCE.replace("GO TO HIDDEN-PARA.", "GO TO NO-SUCH-PARA.")


def test_per_case_check_follows_go_to_edge_to_hidden_call():
    """Audit finding 1.1: `MAIN-PARA. GO TO HIDDEN-PARA.` with a CALL in
    HIDDEN-PARA used to produce zero refusals while the CALL stayed live."""
    result = parse(GOTO_SOURCE, recovery=FAIL_FAST, filename="gotosamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("MAIN-PARA", call_names=()))
    assert any(r.code == "UNMOCKED_CALL" for r in reasons)

    mocked = check_test_case(
        surface, result.ast, _case("MAIN-PARA", call_names={"REALPGM"})
    )
    assert mocked == []


def test_per_case_check_follows_every_depending_on_target():
    result = parse(DEPENDING_GOTO_SOURCE, recovery=FAIL_FAST, filename="depsamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("MAIN-PARA", call_names=()))
    unmocked = [r for r in reasons if r.code == "UNMOCKED_CALL"]
    assert len(unmocked) == 1
    assert "THIRDPGM" in unmocked[0].message


def test_per_case_check_refuses_unresolvable_go_to_target():
    """Fail closed: a GO TO target the model cannot resolve refuses instead
    of being silently skipped."""
    result = parse(BAD_GOTO_SOURCE, recovery=FAIL_FAST, filename="badgoto.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("MAIN-PARA", call_names=()))
    flow = [r for r in reasons if r.code == "UNRESOLVED_FLOW_TARGET"]
    assert len(flow) == 1
    assert "NO-SUCH-PARA" in flow[0].message
    assert "GO TO" in flow[0].message


# --- PERFORM <section-name> (audit 1.2) -------------------------------------

# PERFORM WORK-SECTION: the section's paragraphs (including the phantom ""
# paragraph lucille.cobol emits for statements before the first paragraph
# header) must all become reachable. Before the fix the target resolved to
# nothing and was silently dropped mid-BFS.
SECTION_PERFORM_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AMOUNT          PIC 9(5)V99.

       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-SECTION.
           STOP RUN.

       WORK-SECTION SECTION.
       WORK-PARA.
           CALL "SUBPGM" USING WS-AMOUNT.

       TAIL-SECTION SECTION.
       TAIL-PARA.
           CALL "TAILPGM" USING WS-AMOUNT.
"""


BAD_PERFORM_SOURCE = SECTION_PERFORM_SOURCE.replace(
    "PERFORM WORK-SECTION.", "PERFORM GHOST-SECTION."
)


def test_per_case_check_follows_perform_of_a_section():
    """Audit finding 1.2: PERFORM WORK-SECTION whose section body contains a
    CALL used to produce no refusal and no mock requirement."""
    result = parse(SECTION_PERFORM_SOURCE, recovery=FAIL_FAST, filename="secsamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("MAIN-PARA", call_names=()))
    unmocked = [r for r in reasons if r.code == "UNMOCKED_CALL"]
    assert len(unmocked) == 1
    assert "SUBPGM" in unmocked[0].message  # TAIL-SECTION stays unreachable

    mocked = check_test_case(
        surface, result.ast, _case("MAIN-PARA", call_names={"SUBPGM"})
    )
    assert mocked == []


def test_per_case_check_accepts_section_name_as_driver_target():
    """A .cut whose PERFORM target is a SECTION name must not be rejected as
    UNKNOWN_PARAGRAPH -- performing a section is legal COBOL."""
    result = parse(SECTION_PERFORM_SOURCE, recovery=FAIL_FAST, filename="secsamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(
        surface, result.ast, _case("WORK-SECTION", call_names={"SUBPGM"})
    )
    assert reasons == []


def test_per_case_check_refuses_unresolvable_perform_target():
    """Fail closed: before the fix an unresolvable PERFORM target was
    `continue`d mid-BFS with no refusal at all."""
    result = parse(BAD_PERFORM_SOURCE, recovery=FAIL_FAST, filename="badperf.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("MAIN-PARA", call_names=()))
    flow = [r for r in reasons if r.code == "UNRESOLVED_FLOW_TARGET"]
    assert len(flow) == 1
    assert "GHOST-SECTION" in flow[0].message
    assert "PERFORM" in flow[0].message


# --- SEARCH ... WHEN bodies (audit 1.3) --------------------------------------

SEARCH_WHEN_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SRCHSAMP.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TAB.
           05  WS-ENT OCCURS 3 TIMES INDEXED BY WS-IDX PIC X.
       01  WS-AMOUNT          PIC 9(5)V99.

       PROCEDURE DIVISION.
       MAIN-PARA.
           SEARCH WS-ENT
               AT END DISPLAY "NONE"
               WHEN WS-ENT (WS-IDX) = "A"
                   CALL "HIDDENPGM" USING WS-AMOUNT
           END-SEARCH.
           STOP RUN.
"""


def test_per_case_check_sees_call_inside_search_when_body():
    """Audit finding 1.3: a CALL inside SEARCH ... WHEN used to be invisible
    (`boundary_sites == []`) -- no site, no refusal, no splice."""
    result = parse(SEARCH_WHEN_SOURCE, recovery=FAIL_FAST, filename="srchsamp.cbl")
    assert result.success, result.errors
    surface = analyze(result.ast)
    reasons = check_test_case(surface, result.ast, _case("MAIN-PARA", call_names=()))
    unmocked = [r for r in reasons if r.code == "UNMOCKED_CALL"]
    assert len(unmocked) == 1
    assert "HIDDENPGM" in unmocked[0].message
