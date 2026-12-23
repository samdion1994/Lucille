"""Unused variables: contained programs, long chains and items named like other things."""

import time

import pytest

from lucille.cobol import LintAnalyzer
from lucille.cobol.analysis.program_flow.condition_text import render_condition_text
from lucille.cobol.analysis.unused_variables import (
    UnusedVariableAnalyzer,
)
from tests.cobol._builders import FAIL_FAST, parse


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


# ---------------------------------------------------------------------------
# unused variables
# ---------------------------------------------------------------------------

_NESTED = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X.
       01 WS-B PIC X.
       01 WS-G PIC X IS GLOBAL.
       PROCEDURE DIVISION.
       P1.
           DISPLAY WS-A
           CALL 'INNER'
           STOP RUN.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-B PIC X.
       PROCEDURE DIVISION.
       IP.
           DISPLAY WS-B
           DISPLAY WS-G
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""


def test_unused_variables_ignores_contained_program_references():
    """INNER's WS-B is its own; OUTER's WS-B is unused. OUTER's GLOBAL
    WS-G is visible to INNER, so INNER's reference still counts."""
    ast = _parse(_NESTED)
    unused = {u.name for u in UnusedVariableAnalyzer().analyze(ast).unused_items}
    assert unused == {"WS-B"}
    inner = ast.contained_programs[0]
    assert UnusedVariableAnalyzer().analyze(inner).unused_items == []


def _program(body: str) -> str:
    head = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. D.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 A PIC 9.\n       01 B PIC 9.\n       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
    )
    return head + body + "           STOP RUN.\n"


def _chain(terms: list[str], joiner: str) -> str:
    lines, line = [], "           IF"
    for index, term in enumerate(terms):
        piece = f" {term}" if index == 0 else f" {joiner} {term}"
        if len(line) + len(piece) > 70:
            lines.append(line)
            line = "              "
        line += piece
    lines.append(line)
    return "\n".join(lines) + "\n               DISPLAY 'X'\n           END-IF\n"


def _if(result):
    (stmt,) = [s for s in result.ast.get_all_statements() if s.statement_type == "IF"]
    return stmt


@pytest.mark.parametrize("joiner", ["OR", "AND"])
def test_long_chain_parses_quickly_and_is_walkable_issue_375(joiner: str) -> None:
    source = _program(_chain([f"A = {i % 10}" for i in range(3000)], joiner))
    start = time.perf_counter()
    result = parse(source, recovery=FAIL_FAST)
    elapsed = time.perf_counter() - start
    assert result.success, result.errors
    assert elapsed < 5
    stmt = _if(result)
    # The tree is shallow enough for every recursive walker.
    stmt.to_dict()
    assert render_condition_text(stmt.condition).count(joiner) == 2999
    UnusedVariableAnalyzer().analyze(result.ast)


_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. X2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  CUST-TOTAL  PIC 9(5).
       01  INIT        PIC X.
       01  1ST-NAME    PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'A' TO 1ST-NAME
           PERFORM 1000-INIT THRU 1000-CUST-TOTAL
           PERFORM 2000-INIT
           GO TO 1000-CUST-TOTAL.
       1000-INIT.
           DISPLAY 'R'.
       1000-CUST-TOTAL.
           EXIT.
       2000-INIT.
           STOP RUN.
"""


_SAME_NAME = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. X3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  INIT        PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM INIT
           GO TO P-END.
       INIT.
           EXIT.
       P-END.
           STOP RUN.
"""


def _ast(source: str = _SOURCE):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_unused_variables_reports_the_tail_named_items_issue_487():
    unused = {i.name for i in UnusedVariableAnalyzer().analyze(_ast()).unused_items}
    assert {"CUST-TOTAL", "INIT"} <= unused
    assert "1ST-NAME" not in unused


def test_a_paragraph_named_like_a_data_item_does_not_use_it_issue_487():
    unused = {
        i.name for i in UnusedVariableAnalyzer().analyze(_ast(_SAME_NAME)).unused_items
    }
    assert "INIT" in unused


_RECORDS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ANA8.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IN-REC.
          05 CUST-ID   PIC X(4).
          05 AMT       PIC 9(4).
       01 OUT-REC.
          05 CUST-ID   PIC X(4).
          05 AMT       PIC 9(4).
       01 WS-X         PIC 9(4).
       PROCEDURE DIVISION.
{body}
           STOP RUN.
"""


def _ast_2(source: str):  # type: ignore[no-untyped-def]
    result = parse(source, recovery=FAIL_FAST, filename="issue258.cbl")
    assert result.ast is not None
    return result.ast


def _records(body: str):  # type: ignore[no-untyped-def]
    return _ast_2(_RECORDS.format(body=body))


class TestUnusedVariablesIssue258:
    def test_issue_repro_reports_the_unreferenced_output_field(self):
        ast = _records(
            "           MOVE CUST-ID OF IN-REC TO CUST-ID OF OUT-REC\n"
            "           ADD AMT IN IN-REC TO WS-X"
        )
        report = UnusedVariableAnalyzer().analyze(ast)
        assert [(i.name, i.location.line) for i in report.unused_items] == [("AMT", 10)]
        assert report.unused_items[0].qualified_name == "AMT OF OUT-REC"
        assert report.to_dict()["unused_variables"][0]["qualified_name"] == (
            "AMT OF OUT-REC"
        )

    def test_unqualified_reference_to_a_shared_name_keeps_every_candidate(self):
        ast = _records("           MOVE AMT TO WS-X")
        report = UnusedVariableAnalyzer().analyze(ast)
        assert "AMT" not in {i.name for i in report.unused_items}

    def test_unresolvable_qualifier_keeps_every_candidate(self):
        ast = _records("           MOVE AMT OF NO-SUCH-REC TO WS-X")
        report = UnusedVariableAnalyzer().analyze(ast)
        assert "AMT" not in {i.name for i in report.unused_items}

    def test_qualified_condition_name(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COND88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IN-REC.
          05 REC-STATUS PIC X.
             88 REC-OK VALUE 'Y'.
       01 OUT-REC.
          05 REC-STATUS PIC X.
             88 REC-OK VALUE 'Y'.
       PROCEDURE DIVISION.
           IF REC-OK OF IN-REC DISPLAY 'OK' END-IF
           STOP RUN.
"""
        report = UnusedVariableAnalyzer().analyze(_ast_2(source))
        assert [i.qualified_name for i in report.unused_items] == [
            None,
            "REC-STATUS OF OUT-REC",
        ]
        assert report.unused_items[0].name == "OUT-REC"

    def test_redefines_resolves_to_its_own_sibling(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REDEF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IN-REC.
          05 KEY-AREA  PIC X(4).
          05 KEY-NUM REDEFINES KEY-AREA PIC 9(4).
       01 OUT-REC.
          05 KEY-AREA  PIC X(4).
       PROCEDURE DIVISION.
           DISPLAY KEY-NUM
           STOP RUN.
"""
        report = UnusedVariableAnalyzer().analyze(_ast_2(source))
        assert [i.qualified_name for i in report.unused_items] == [
            None,
            "KEY-AREA OF OUT-REC",
        ]

    def test_unique_names_carry_no_qualified_name(self):
        ast = _records("           MOVE CUST-ID OF IN-REC TO CUST-ID OF OUT-REC")
        report = UnusedVariableAnalyzer().analyze(ast)
        ws_x = next(i for i in report.unused_items if i.name == "WS-X")
        assert ws_x.qualified_name is None
        assert "qualified_name" not in ws_x.to_dict()


SOURCE = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. SCR.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-NAME PIC X(20).",
        "01 WS-AGE PIC 99.",
        "01 WS-GRP.",
        "   05 WS-OUT PIC X(10).",
        "01 WS-IDLE PIC X.",
        "SCREEN SECTION.",
        "01 MAIN-SCREEN.",
        "   05 LINE 1 COLUMN 1 VALUE 'NAME:'.",
        "   05 LINE 1 COLUMN 7 PIC X(20) USING WS-NAME.",
        "   05 S-AGE LINE 2 COLUMN 7 PIC 99 TO WS-AGE.",
        "   05 LINE 3 COLUMN 7 PIC X(10) FROM WS-OUT OF WS-GRP.",
        "   05 LINE 4 COLUMN 7 PIC X(3) FROM 'ABC'.",
        "PROCEDURE DIVISION.",
        "    DISPLAY MAIN-SCREEN",
        "    ACCEPT MAIN-SCREEN",
        "    GOBACK.",
    )
)


def _ast_3():
    result = parse(SOURCE, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_unused_variables_and_lint_count_screen_bindings_issue_501():
    report = UnusedVariableAnalyzer().analyze(_ast_3())
    assert {item.name for item in report.unused_items} == {"WS-IDLE"}
    findings = LintAnalyzer(["unused-variables"]).analyze(_ast_3()).findings
    assert [f.symbol for f in findings] == ["WS-IDLE"]


SOURCE_2 = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. CI.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 CUSTFIL PIC X(8).",
        "01 SUBPGM  PIC X(8).",
        "01 WS-REC  PIC X(10).",
        "01 WS-RESP PIC S9(8) COMP.",
        "01 WS-FILE PIC X(8).",
        "PROCEDURE DIVISION.",
        "P1.",
        "    EXEC CICS READ FILE('CUSTFIL') INTO(WS-REC)",
        "         RIDFLD('KEY01') RESP(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS LINK PROGRAM('SUBPGM') RESP(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS READ FILE(WS-FILE) INTO(WS-REC) RIDFLD(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS RETURN END-EXEC.",
    )
)


def _ast_4():
    result = parse(SOURCE_2, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_unused_variables_reports_items_named_like_literals_issue_588():
    report = UnusedVariableAnalyzer().analyze(_ast_4())
    assert {item.name for item in report.unused_items} == {"CUSTFIL", "SUBPGM"}


SOURCE_3 = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. DFH.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-REC PIC X(80).",
        "01 WS-KEY PIC X(8).",
        "01 WS-RESP PIC S9(8) COMP.",
        "01 WS-ST PIC S9(8) COMP.",
        "01 NOTFND PIC X.",
        "PROCEDURE DIVISION.",
        "    EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)",
        "         RESP(WS-RESP)",
        "    END-EXEC",
        "    EVALUATE WS-RESP",
        "      WHEN DFHRESP(NORMAL)",
        "        CONTINUE",
        "      WHEN DFHRESP(NOTFND)",
        "        DISPLAY 'NF'",
        "    END-EVALUATE",
        "    MOVE DFHVALUE(ACQUIRED) TO WS-ST",
        "    IF WS-RESP = DFHRESP(LENGERR) DISPLAY 'L' END-IF",
        "    EXEC CICS RETURN END-EXEC.",
    )
)


def _ast_5():
    result = parse(SOURCE_3, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_unused_variables_reports_the_same_named_item_issue_594():
    report = UnusedVariableAnalyzer().analyze(_ast_5())
    assert "NOTFND" in {item.name for item in report.unused_items}


def test_call_using_records_unnamed_subordinates_in_via_group_lines():
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLGRP.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 ORD-REC.\n"
        "          05 ORD-ID     PIC X(6).\n"
        "          05 ORD-UNUSED PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "           MOVE '000001' TO ORD-ID\n"
        "           CALL 'SUB' USING ORD-REC\n"
        "           STOP RUN.\n"
    )
    report = UnusedVariableAnalyzer().analyze(_ast_2(source))
    assert report.unused_items == []
    # Line 5 (ORD-REC) and line 6 (ORD-ID) are named directly; line 7 (ORD-UNUSED)
    # is only reached through CALL 'SUB' USING ORD-REC.
    assert report.via_group_lines == frozenset({7})
