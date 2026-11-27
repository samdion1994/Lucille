"""Regressions of `lucille.cobol.analysis.dead_code`, each named after its issue or finding."""

from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from tests.cobol._builders import FAIL_FAST, parse


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _program(procedure: str, working_storage: str = "", head: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        f"{head}"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


# ---------------------------------------------------------------------------
# Sentences before the first paragraph header (the parser's unnamed paragraph)
# ---------------------------------------------------------------------------

_SECTION_BODY = _program(
    "       MAIN SECTION.\n"
    "           PERFORM WORK-SEC\n"
    "           STOP RUN.\n"
    "       M-DEAD.\n"
    "           DISPLAY 'DEAD'.\n"
    "       WORK-SEC SECTION.\n"
    "           DISPLAY 'W'.\n"
    "       UNUSED SECTION.\n"
    "       U1.\n"
    "           DISPLAY 'DEAD'.\n"
)


def test_dead_code_sees_stop_run_in_a_section_body():
    dead = [
        d.name for d in DeadCodeAnalyzer().analyze(_parse(_SECTION_BODY)).dead_items
    ]
    # MAIN's own STOP RUN ends the program: nothing after it falls through.
    assert "M-DEAD" in dead
    assert "UNUSED" in dead and "U1" in dead
    assert "WORK-SEC" not in dead


def test_dead_code_sees_stop_run_before_the_first_paragraph():
    ast = _parse(
        _program(
            "           PERFORM P2\n"
            "           STOP RUN.\n"
            "       P1.\n"
            "           DISPLAY 'DEAD'.\n"
            "       P2.\n"
            "           DISPLAY 'LIVE'.\n"
        )
    )
    dead = [d.name for d in DeadCodeAnalyzer().analyze(ast).dead_items]
    assert dead == ["P1"]


def test_dead_code_leading_sentences_without_terminator_still_fall_through():
    ast = _parse(
        _program("           DISPLAY 'X'.\n       P1.\n           STOP RUN.\n")
    )
    assert DeadCodeAnalyzer().analyze(ast).dead_items == []


# Regression tests for issue #734: a GO TO onto a THRU range end that runs
# outside a PERFORM of that range.
#
# ``GO TO P2`` inside ``PERFORM P1 THRU P2`` ends the range and returns (the
# #381 idiom), so the paragraph after P2 stays dead. But when the jumping
# paragraph is also fallen into, or lies outside every range closing on P2,
# the jump lands in P2 with no PERFORM to return to and P2 falls into the
# next paragraph -- which dead-code reported dead although it runs (each
# source below was checked against GnuCOBOL 3.1.2).


def _dead(procedure: str) -> list[str]:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DC.\n"
        "       PROCEDURE DIVISION.\n"
        + "".join(f"       {line}\n" for line in procedure.strip("\n").split("\n"))
    )
    result = parse(source, recovery=FAIL_FAST, filename="dc.cbl")
    assert result.ast is not None, result.errors
    return [item.name for item in DeadCodeAnalyzer().analyze(result.ast).dead_items]


def test_range_member_fallen_into_runs_past_the_range_end_issue_734() -> None:
    # Runs P0 P1 P2 P2 P3: P0 falls into P1, whose GO TO P2 returns nowhere.
    assert (
        _dead("""
P0.
    PERFORM P1 THRU P2.
P1.
    GO TO P2.
P2.
    DISPLAY 'P2'.
P3.
    DISPLAY 'P3'.
""")
        == []
    )


def test_go_to_from_outside_the_range_runs_past_its_end_issue_734() -> None:
    # Runs P0 P7 P4 P5: P7 is PERFORMed, but GO TO P4 leaves its range and
    # P4 is the end only of P2 THRU P4, which P7 is not in.
    assert "P5" not in _dead("""
P0.
    PERFORM P7
    STOP RUN.
P2.
    DISPLAY 'P2'.
P4.
    DISPLAY 'P4'.
P5.
    DISPLAY 'P5'
    PERFORM P2 THRU P4
    STOP RUN.
P7.
    GO TO P4.
""")


def test_go_to_into_a_range_end_in_another_section_issue_734() -> None:
    # Runs P0 P1 P3 P4; P2 never runs.
    assert _dead("""
S0 SECTION.
P0.
    PERFORM P1 2 TIMES
    STOP RUN.
P1.
    GO TO P3.
P2.
    PERFORM P2 THRU P3
    PERFORM P1.
S1 SECTION.
P3.
    DISPLAY 'P3'.
P4.
    DISPLAY 'P4'.
""") == ["P2"]


def test_early_exit_of_a_performed_range_still_returns_issue_734() -> None:
    # The #381 idiom is unchanged: P1 only ever runs under the PERFORM.
    assert _dead("""
P0.
    PERFORM P1 THRU P2
    STOP RUN.
P1.
    GO TO P2.
P2.
    DISPLAY 'P2'.
P3.
    DISPLAY 'P3'.
""") == ["P3"]


def test_go_to_out_of_a_smaller_perform_runs_past_the_range_end_issue_734() -> None:
    # Runs P0 P2 P4 P5: P2 is PERFORMed on its own, so its GO TO P4 leaves
    # that PERFORM; P2 THRU P4 is never running.
    assert "P5" not in _dead("""
P0.
    PERFORM P2
    STOP RUN.
P2.
    GO TO P4.
P3.
    PERFORM P2 THRU P4
    STOP RUN.
P4.
    DISPLAY 'P4'.
P5.
    DISPLAY 'P5'.
""")


def test_many_exit_ranges_stay_fast() -> None:
    """The #734 settling ran in O(jumps x ranges x procedures): 1,500
    ``PERFORM Pn THRU Pn-EXIT`` with a ``GO TO Pn-EXIT`` each took ~95 s."""
    import time

    n = 1500
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. BIG.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01 WS-A PIC 9.",
        "       PROCEDURE DIVISION.",
        "       MAIN.",
    ]
    lines += [f"           PERFORM P{i} THRU P{i}-EXIT" for i in range(n)]
    lines.append("           STOP RUN.")
    for i in range(n):
        lines += [
            f"       P{i}.",
            f"           IF WS-A = 1 GO TO P{i}-EXIT END-IF",
            "           MOVE 1 TO WS-A.",
            f"       P{i}-EXIT.",
            "           EXIT.",
        ]
    ast = parse("\n".join(lines) + "\n", recovery=FAIL_FAST, filename="BIG.cbl").ast
    began = time.perf_counter()
    report = DeadCodeAnalyzer().analyze(ast)
    assert time.perf_counter() - began < 10
    assert report.dead_items == []


_SECTIONS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ANA3.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       MAIN-PARA.
{body}
           STOP RUN.
       S1 SECTION.
       X1.
           DISPLAY 'S1 X1 NEVER RUNS'.
       S1-EXIT.
           EXIT.
       S2 SECTION.
       X1.
           DISPLAY 'S2 X1'.
"""


def _ast(source: str):  # type: ignore[no-untyped-def]
    result = parse(source, recovery=FAIL_FAST, filename="issue258.cbl")
    assert result.ast is not None
    return result.ast


def _sections(body: str):  # type: ignore[no-untyped-def]
    return _ast(_SECTIONS.format(body=body))


class TestDeadCodeIssue258:
    def test_issue_repro_reports_the_shadowed_paragraph(self):
        report = DeadCodeAnalyzer().analyze(_sections("           PERFORM X1 OF S2"))
        dead = [(i.name, i.location.line, i.qualified_name) for i in report.dead_items]
        assert dead == [
            ("S1", 8, None),
            ("X1", 9, "X1 OF S1"),
            ("S1-EXIT", 11, None),
        ]
        assert report.dead_items[1].to_dict()["qualified_name"] == "X1 OF S1"

    def test_unqualified_reference_resolves_within_its_own_section(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SAMESEC.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       MAIN-PARA.
           PERFORM S2
           STOP RUN.
       S1 SECTION.
       X1.
           DISPLAY 'S1 X1'.
       S2 SECTION.
       S2-START.
           PERFORM X1
           GO TO S2-END.
       X1.
           DISPLAY 'S2 X1'.
       S2-END.
           EXIT.
"""
        report = DeadCodeAnalyzer().analyze(_ast(source))
        assert [(i.name, i.qualified_name) for i in report.dead_items] == [
            ("S1", None),
            ("X1", "X1 OF S1"),
        ]

    def test_ambiguous_reference_keeps_every_candidate_alive(self):
        report = DeadCodeAnalyzer().analyze(_sections("           PERFORM X1"))
        assert [i.name for i in report.dead_items] == ["S1-EXIT"]


def _fixed(body: str) -> str:
    return "".join(f"       {line}\n" for line in body.strip("\n").splitlines())


def _parse_2(body: str):
    result = parse(_fixed(body), recovery=FAIL_FAST, filename="review.cbl")
    assert not result.errors, [str(e) for e in result.errors]
    assert result.ast is not None
    return result.ast


# ---------------------------------------------------------------------------
# 2. dead-code: GO TO onto a THRU range end does not fall out of the range
# ---------------------------------------------------------------------------


class TestFinding2DeadCodeAfterThruExit:
    PROGRAM = """
IDENTIFICATION DIVISION.
PROGRAM-ID. DEADX.
DATA DIVISION.
WORKING-STORAGE SECTION.
01  WS-FLAG           PIC X VALUE 'N'.
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 1000-INIT THRU 1000-EXIT.
    STOP RUN.
1000-INIT.
    IF WS-FLAG = 'Y'
        GO TO 1000-EXIT
    END-IF.
    DISPLAY 'INIT'.
1000-EXIT.
    EXIT.
9999-NEVER-CALLED.
    DISPLAY 'DEAD'.
9998-ALSO-DEAD.
    DISPLAY 'DEAD 2'.
"""

    def test_paragraphs_after_exit_are_dead(self):
        report = DeadCodeAnalyzer().analyze(_parse_2(self.PROGRAM))
        assert [d.name for d in report.dead_items] == [
            "9999-NEVER-CALLED",
            "9998-ALSO-DEAD",
        ]

    def test_goto_onto_plain_paragraph_still_falls_through(self):
        # Same shape without the PERFORM THRU: the GO TO target is an
        # ordinary paragraph, control keeps running from it.
        ast = _parse_2("""
IDENTIFICATION DIVISION.
PROGRAM-ID. DEADY.
DATA DIVISION.
WORKING-STORAGE SECTION.
01  WS-FLAG           PIC X VALUE 'N'.
PROCEDURE DIVISION.
0000-MAIN.
    IF WS-FLAG = 'Y'
        GO TO 2000-LATER
    END-IF.
    STOP RUN.
1000-SKIPPED.
    DISPLAY 'SKIPPED'.
2000-LATER.
    DISPLAY 'LATER'.
3000-REACHED.
    DISPLAY 'REACHED BY FALL-THROUGH'.
""")
        report = DeadCodeAnalyzer().analyze(ast)
        assert [d.name for d in report.dead_items] == ["1000-SKIPPED"]


# ---------------------------------------------------------------------------
# 9. dead-code: same-named paragraphs in different sections
# ---------------------------------------------------------------------------


class TestFinding9SameNamedParagraphs:
    PROGRAM = """
IDENTIFICATION DIVISION.
PROGRAM-ID. QPF.
PROCEDURE DIVISION.
0000-MAIN SECTION.
0000-START.
    PERFORM 100-DO OF SEC-A.
    PERFORM 100-DO IN SEC-B.
    STOP RUN.
SEC-A SECTION.
100-DO.
    DISPLAY 'A'.
SEC-B SECTION.
100-DO.
    DISPLAY 'B'.
SEC-C SECTION.
200-DEAD.
    DISPLAY 'DEAD'.
"""

    def test_every_section_holding_the_name_is_live(self):
        report = DeadCodeAnalyzer().analyze(_parse_2(self.PROGRAM))
        assert [d.name for d in report.dead_items] == ["SEC-C", "200-DEAD"]
