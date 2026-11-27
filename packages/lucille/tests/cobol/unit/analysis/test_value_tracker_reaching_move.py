"""A dynamic CALL / LINK / XCTL site reaches the value the MOVE just before
it leaves, not every value its variable takes in the program.

CardDemo's COUSR00C moves 'COUSR02C' into CDEMO-TO-PROGRAM in one WHEN
branch and XCTLs right after; another paragraph moves 'COSGN00C' there. The
site in the WHEN branch reaches COUSR02C only.
"""

from __future__ import annotations

from typing import Any

from lucille.cobol.analysis import DynamicCallAnalyzer
from tests.cobol._builders import FAIL_FAST, parse, program


def _program(procedure: str) -> str:
    return program(
        program_id="MENUPGM",
        working_storage=(
            "       01 WS-SEL        PIC X.\n"
            "       01 WS-CTX        PIC 9.\n"
            "          88 CTX-ENTER  VALUE 0.\n"
            "       01 WS-DTL        PIC X(8) VALUE 'PGMDTL'.\n"
            "       01 TO-PGM        PIC X(8).\n"
            "       01 PGM-GRP.\n"
            "          05 GRP-PGM    PIC X(8).\n"
        ),
        procedure=procedure + "       BACK-PARA.\n"
        "           MOVE 'SIGNON' TO TO-PGM\n"
        "           MOVE 'SIGNON' TO GRP-PGM.\n",
    )


def _sites(procedure: str) -> list[dict[str, Any]]:
    result = parse(_program(procedure), recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    DynamicCallAnalyzer().analyze(result.ast)
    sites = [
        *result.ast.find_all_by_type("EXEC_CICS"),
        *result.ast.find_all_by_type("CallStatement"),
    ]
    rows = []
    for site in sites:
        everywhere = (
            site.possible_values
            if hasattr(site, "possible_values")
            else site.get_metadata("possible_values")
        )
        narrowed = site.get_metadata("site_values")
        rows.append(
            {
                "line": site.location.line,
                "everywhere": everywhere,
                "values": everywhere if narrowed is None else narrowed,
                "incomplete": bool(
                    site.get_metadata("site_values_incomplete")
                    if narrowed is not None
                    else site.get_metadata("possible_values_incomplete")
                ),
            }
        )
    return sorted(rows, key=lambda r: r["line"])


def test_move_in_the_same_when_branch_decides_the_target() -> None:
    sites = _sites(
        "       MAIN-PARA.\n"
        "           EVALUATE WS-SEL\n"
        "             WHEN 'U'\n"
        "               MOVE 'PGMUPD' TO TO-PGM\n"
        "               MOVE 1 TO WS-CTX\n"
        "               SET CTX-ENTER TO TRUE\n"
        "               EXEC CICS XCTL PROGRAM(TO-PGM) END-EXEC\n"
        "             WHEN 'D'\n"
        "               MOVE 'PGMDEL' TO TO-PGM\n"
        "               CALL TO-PGM\n"
        "           END-EVALUATE\n"
        "           PERFORM BACK-PARA.\n"
    )
    assert [s["values"] for s in sites] == [["PGMUPD"], ["PGMDEL"]]
    assert not any(s["incomplete"] for s in sites)
    # possible_values (the backend contract) still holds every value.
    assert sites[0]["everywhere"] == ["PGMDEL", "PGMUPD", "SIGNON"]


def test_move_from_an_item_with_no_value_is_incomplete() -> None:
    [site] = _sites(
        "       MAIN-PARA.\n           MOVE WS-SEL TO TO-PGM\n           CALL TO-PGM.\n"
    )
    assert site["values"] == [] and site["incomplete"]


def test_move_from_a_data_item_gives_that_items_values() -> None:
    [site] = _sites(
        "       MAIN-PARA.\n"
        "           MOVE WS-DTL TO TO-PGM\n"
        "           EXEC CICS XCTL PROGRAM(TO-PGM) END-EXEC.\n"
    )
    assert site["values"] == ["PGMDTL"]


def test_conditional_move_before_the_site_keeps_every_value() -> None:
    # An IF between the MOVE and the site may or may not have run.
    [site] = _sites(
        "       MAIN-PARA.\n"
        "           IF WS-SEL = 'X'\n"
        "              MOVE 'PGMUPD' TO TO-PGM\n"
        "           END-IF\n"
        "           EXEC CICS XCTL PROGRAM(TO-PGM) END-EXEC.\n"
    )
    assert site["values"] == ["PGMUPD", "SIGNON"]


def test_perform_between_move_and_site_keeps_every_value() -> None:
    [site] = _sites(
        "       MAIN-PARA.\n"
        "           MOVE 'PGMUPD' TO TO-PGM\n"
        "           PERFORM BACK-PARA\n"
        "           EXEC CICS XCTL PROGRAM(TO-PGM) END-EXEC.\n"
    )
    assert site["values"] == ["PGMUPD", "SIGNON"]


def test_write_to_the_group_between_keeps_every_value() -> None:
    [site] = _sites(
        "       MAIN-PARA.\n"
        "           MOVE 'PGMUPD' TO GRP-PGM\n"
        "           MOVE SPACES TO PGM-GRP\n"
        "           CALL GRP-PGM.\n"
    )
    # Not narrowed to PGMUPD: the group MOVE overwrote it.
    assert "PGMUPD" in site["values"] and len(site["values"]) > 1


QUALIFIED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  G1.
           05  WS-PGM        PIC X(8).
       01  G2.
           05  WS-PGM        PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
{body}           GOBACK.
"""


def _call_values(body: str) -> tuple[list[str] | None, list[str]]:
    """(site_values, possible_values) of the one dynamic CALL."""
    result = parse(QUALIFIED.format(body=body), recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    DynamicCallAnalyzer().analyze(result.ast)
    [call] = result.ast.find_all_by_type("CallStatement")
    return call.get_metadata("site_values"), call.possible_values


def test_move_to_a_same_named_item_of_another_group_is_not_the_sites() -> None:
    # MOVE ... TO WS-PGM OF G2 is not the CALL's WS-PGM OF G1: the site is
    # not narrowed to BBBB (it keeps every value, AAAA among them).
    narrowed, everywhere = _call_values(
        "           MOVE 'AAAA' TO WS-PGM OF G1\n"
        "           MOVE 'BBBB' TO WS-PGM OF G2\n"
        "           CALL WS-PGM OF G1\n"
    )
    assert narrowed is None
    assert "AAAA" in everywhere


def test_move_to_the_same_qualified_item_narrows() -> None:
    narrowed, _ = _call_values(
        "           MOVE 'BBBB' TO WS-PGM OF G2\n"
        "           MOVE 'AAAA' TO WS-PGM  of g1\n"
        "           CALL WS-PGM OF G1\n"
    )
    assert narrowed == ["AAAA"]


def test_bare_move_before_a_qualified_site_is_not_trusted() -> None:
    narrowed, _ = _call_values(
        "           MOVE 'AAAA' TO WS-PGM\n           CALL WS-PGM OF G1\n"
    )
    assert narrowed is None
