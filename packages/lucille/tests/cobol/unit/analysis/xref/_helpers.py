"""Hand-built AST helpers shared by the cross-reference tests."""

from lucille.cobol.analysis.xref import XrefAnalyzer, XrefReport
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem, PictureClause
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements.data import MoveStatement
from tests.cobol._builders import FAIL_FAST, parse

# ---------------------------------------------------------------------------
# Hand-built AST helpers
# ---------------------------------------------------------------------------


def _data_item(name: str, level: int = 1, line: int = 5) -> CobolDataItem:
    item = CobolDataItem(name, level, SourceLocation(line, 8))
    item.set_picture_clause(PictureClause("X(10)", SourceLocation(line, 30)))
    return item


def _make_program(
    paragraphs: list[tuple[str, list]],
    data_items: list[CobolDataItem] | None = None,
    section_name: str = "WORKING-STORAGE",
    program_name: str = "TEST-PROG",
) -> CobolProgram:
    """Build a CobolProgram with a WORKING-STORAGE section and paragraphs."""
    loc = SourceLocation(1, 1)
    prog = CobolProgram(program_name, loc)
    prog.add_division(CobolDivision("IDENTIFICATION", loc))

    if data_items:
        data_div = CobolDivision("DATA", SourceLocation(3, 8))
        section = CobolSection(section_name, SourceLocation(4, 8))
        for item in data_items:
            section.add_data_item(item)
        data_div.add_section(section)
        prog.add_division(data_div)

    proc_div = CobolDivision("PROCEDURE", SourceLocation(9, 8))
    line = 10
    for pname, stmts in paragraphs:
        para = CobolParagraph(pname, SourceLocation(line, 8))
        for stmt in stmts:
            para.add_statement(stmt)
        proc_div.add_paragraph(para)
        line += 1
    prog.add_division(proc_div)
    return prog


def _move(source: str, *targets: str, line: int = 20) -> MoveStatement:
    stmt = MoveStatement(SourceLocation(line, 12))
    stmt.set_source(source)
    for target in targets:
        stmt.add_target(target)
    return stmt


def _roles(report: XrefReport, name: str) -> list[str]:
    entry = report.entry_for(name)
    assert entry is not None, f"no entry for {name}"
    return [ref.role for ref in entry.references]


def _analyze_source(source: str) -> XrefReport:
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return XrefAnalyzer().analyze(result.ast)
