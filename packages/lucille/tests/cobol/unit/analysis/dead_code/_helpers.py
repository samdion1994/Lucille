"""Hand-built AST helpers shared by the dead code tests."""

from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements.control import (
    GoStatement,
    PerformStatement,
    StopStatement,
)
from lucille.cobol.models.statements.misc import (
    AlterStatement,
    ContinueStatement,
    SortStatement,
)
from tests.cobol._builders import FAIL_FAST, parse

# ---------------------------------------------------------------------------
# Helper to build a minimal AST for unit tests
# ---------------------------------------------------------------------------


def _make_program(
    paragraphs: list[tuple[str, list]],
    sections: list[tuple[str, list[tuple[str, list]]]] | None = None,
) -> CobolProgram:
    """Build a CobolProgram with the given procedure-division layout.

    Args:
        paragraphs: list of (name, [statement, ...]) for top-level paragraphs
        sections: optional list of (section_name, [(para_name, [stmt, ...]), ...])
    """
    loc = SourceLocation(1, 1)
    prog = CobolProgram("TEST-PROG", loc)

    id_div = CobolDivision("IDENTIFICATION", loc)
    prog.add_division(id_div)

    proc_div = CobolDivision("PROCEDURE", loc)
    prog.add_division(proc_div)

    line = 10
    if sections:
        for sec_name, sec_paras in sections:
            sec = CobolSection(sec_name, SourceLocation(line, 8))
            line += 1
            for pname, stmts in sec_paras:
                para = CobolParagraph(pname, SourceLocation(line, 8))
                for s in stmts:
                    para.add_statement(s)
                sec.add_paragraph(para)
                line += 1
            proc_div.add_section(sec)
    else:
        for pname, stmts in paragraphs:
            para = CobolParagraph(pname, SourceLocation(line, 8))
            for s in stmts:
                para.add_statement(s)
            proc_div.add_paragraph(para)
            line += 1

    return prog


def _perform(target: str, thru: str | None = None) -> PerformStatement:
    loc = SourceLocation(1, 12)
    stmt = PerformStatement(loc)
    stmt.set_target_paragraph(target)
    if thru:
        stmt.set_thru_paragraph(thru)
    return stmt


def _goto(target: str) -> GoStatement:
    loc = SourceLocation(1, 12)
    stmt = GoStatement(loc)
    stmt.set_target_paragraph(target)
    return stmt


def _goto_depending(targets: list[str], var: str) -> GoStatement:
    loc = SourceLocation(1, 12)
    stmt = GoStatement(loc)
    # First target is the primary; mirrors go_parser.py's
    # set_target_paragraph()/add_target_paragraph() calls.
    if targets:
        stmt.set_target_paragraph(targets[0])
    for t in targets[1:]:
        stmt.add_target_paragraph(t)
    stmt.set_depending_on_variable(var)
    return stmt


def _sort_with_procedures(
    input_proc: str | None = None,
    input_thru: str | None = None,
    output_proc: str | None = None,
    output_thru: str | None = None,
) -> SortStatement:
    loc = SourceLocation(1, 12)
    stmt = SortStatement(loc)
    stmt.set_file_name("SORT-FILE")
    if input_proc:
        stmt.set_input_procedure(input_proc, input_thru)
    if output_proc:
        stmt.set_output_procedure(output_proc, output_thru)
    return stmt


def _alter(from_para: str, to_para: str) -> AlterStatement:
    loc = SourceLocation(1, 12)
    stmt = AlterStatement(loc)
    stmt.add_alteration(from_para, to_para)
    return stmt


def _continue() -> ContinueStatement:
    return ContinueStatement(SourceLocation(1, 12))


def _stop_run() -> StopStatement:
    stmt = StopStatement(SourceLocation(1, 12))
    stmt.stop_type = "RUN"
    return stmt


def _dead_names(source: str) -> list[str]:
    result = parse(source, recovery=FAIL_FAST, filename="dc4.cbl")
    assert result.ast is not None
    return sorted(i.name for i in DeadCodeAnalyzer().analyze(result.ast).dead_items)


def _thru_program(body: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. THRU381.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9.
       PROCEDURE DIVISION.
{body}"""
