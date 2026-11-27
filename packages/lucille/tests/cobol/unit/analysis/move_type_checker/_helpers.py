"""Helpers shared by the MOVE type checker tests."""

from lucille.cobol.analysis.move_type_checker import (
    MoveTypeChecker,
    MoveTypeReport,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem, PictureClause
from lucille.cobol.models.program import (
    CobolDivision,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements import MoveStatement
from tests.cobol._builders import FAIL_FAST, parse

_LOC = SourceLocation(1, 1)


# ---------------------------------------------------------------------------
# DataCategory classification helpers
# ---------------------------------------------------------------------------


def _pic(pattern: str) -> PictureClause:
    return PictureClause(pattern, _LOC)


# ---------------------------------------------------------------------------
# Build AST helpers
# ---------------------------------------------------------------------------


def _make_program_with_items(
    items: list[tuple[str, str]],  # [(name, pic_pattern), ...]
    moves: list[tuple[str, list[str]]],  # [(source, [targets]), ...]
) -> CobolProgram:
    prog = CobolProgram("TEST", _LOC)

    # DATA DIVISION with WORKING-STORAGE section
    data_div = CobolDivision("DATA", _LOC)
    ws_section = CobolSection("WORKING-STORAGE", _LOC)
    for name, pattern in items:
        item = CobolDataItem(name, 1, _LOC)
        item.level = 1
        item.set_picture_clause(PictureClause(pattern, _LOC))
        ws_section.add_data_item(item)
    data_div.add_section(ws_section)
    prog.add_division(data_div)

    # PROCEDURE DIVISION with MOVE statements
    proc_div = CobolDivision("PROCEDURE", _LOC)
    from lucille.cobol.models.program import CobolParagraph

    para = CobolParagraph("MAIN", _LOC)
    for source, targets in moves:
        stmt = MoveStatement(_LOC)
        stmt.set_source(source)
        for t in targets:
            stmt.add_target(t)
        para.add_statement(stmt)
    proc_div.add_paragraph(para)
    prog.add_division(proc_div)
    return prog


def _check(
    items: list[tuple[str, str]],
    moves: list[tuple[str, list[str]]],
) -> MoveTypeReport:
    prog = _make_program_with_items(items, moves)
    return MoveTypeChecker().check(prog)


def _check_source(data: str, move: str) -> MoveTypeReport:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        f"           {move}.\n"
        "           STOP RUN.\n"
    )
    result = parse(src, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return MoveTypeChecker().check(result.ast)


SOURCE = "".join(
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
