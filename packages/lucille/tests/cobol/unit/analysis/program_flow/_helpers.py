"""Hand-built AST helpers shared by the program flow tests."""

from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements.base import CobolExpression
from lucille.cobol.models.statements.call import CallStatement
from lucille.cobol.models.statements.control import (
    EvaluateStatement,
    GoStatement,
    IfStatement,
    PerformStatement,
    StopStatement,
    WhenClause,
)
from lucille.cobol.models.statements.misc import (
    ContinueStatement,
    ExitStatement,
    GobackStatement,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

LOC = SourceLocation(1, 12)


def _make_program(
    paragraphs: list[tuple[str, list]],
    sections: list[tuple[str, list[tuple[str, list]]]] | None = None,
) -> CobolProgram:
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
    stmt = PerformStatement(LOC)
    stmt.set_target_paragraph(target)
    if thru:
        stmt.set_thru_paragraph(thru)
    return stmt


def _goto(target: str) -> GoStatement:
    stmt = GoStatement(LOC)
    stmt.set_target_paragraph(target)
    return stmt


def _goto_depending(targets: list[str], var: str) -> GoStatement:
    stmt = GoStatement(LOC)
    # First target is the primary; mirrors go_parser.py's
    # set_target_paragraph()/add_target_paragraph() calls.
    if targets:
        stmt.set_target_paragraph(targets[0])
    for t in targets[1:]:
        stmt.add_target_paragraph(t)
    stmt.set_depending_on_variable(var)
    return stmt


def _call(program: str, is_dynamic: bool = False) -> CallStatement:
    stmt = CallStatement(LOC)
    stmt.set_called_program(program, is_dynamic)
    return stmt


def _stop_run() -> StopStatement:
    stmt = StopStatement(LOC)
    stmt.stop_type = "RUN"
    return stmt


def _goback() -> GobackStatement:
    return GobackStatement(LOC)


def _exit_program() -> ExitStatement:
    stmt = ExitStatement(LOC)
    stmt.set_exit_type("PROGRAM")
    return stmt


def _if_stmt(then_stmts: list, else_stmts: list | None = None) -> IfStatement:
    stmt = IfStatement(LOC)
    cond = CobolExpression("COMPARISON", LOC)
    stmt.set_condition(cond)
    for s in then_stmts:
        stmt.add_then_statement(s)
    for s in else_stmts or []:
        stmt.add_else_statement(s)
    return stmt


def _evaluate(when_count: int = 1) -> EvaluateStatement:
    stmt = EvaluateStatement(LOC)
    stmt.add_subject("WS-VAR")
    for _ in range(when_count):
        wc = WhenClause([{"type": "Literal", "value": "1"}], LOC)
        wc.add_statement(ContinueStatement(LOC))
        stmt.add_when_clause(wc)
    return stmt


def _continue() -> ContinueStatement:
    return ContinueStatement(LOC)
