from lucille.cobol.models.statements import MoveStatement
from tests.cobol._builders import FAIL_FAST, parse


def get_procedure_statements(proc_div):
    """Get statements from procedure division, handling both architectures."""
    if proc_div.paragraphs:
        return proc_div.paragraphs[0].statements
    elif proc_div.sections:
        return (
            proc_div.sections[0].paragraphs[0].statements
            if proc_div.sections[0].paragraphs
            else []
        )
    return []


def test_move_multiple_targets():
    src = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MULTI-MOVE.
       PROCEDURE DIVISION.
           MOVE "Hello" TO A B C.
    """
    result = parse(src, recovery=FAIL_FAST)
    assert result.ast is not None
    assert result.ast.procedure_division is not None

    # In simple programs without sections, statements are in paragraphs
    stmts = get_procedure_statements(result.ast.procedure_division)
    assert len(stmts) == 1
    assert isinstance(stmts[0], MoveStatement)
    mv = stmts[0]

    assert mv.source == '"Hello"'
    assert len(mv.targets) == 3
    assert mv.targets == ["A", "B", "C"]


def test_move_corresponding():
    src = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CORR-MOVE.
       PROCEDURE DIVISION.
           MOVE CORR GROUP-1 TO GROUP-2.
           MOVE CORRESPONDING GROUP-3 TO GROUP-4.
    """
    result = parse(src, recovery=FAIL_FAST)
    assert result.ast is not None
    assert result.ast.procedure_division is not None

    stmts = get_procedure_statements(result.ast.procedure_division)
    assert len(stmts) == 2

    mv1 = stmts[0]
    assert mv1.is_corresponding is True
    assert mv1.source == "GROUP-1"
    assert mv1.targets == ["GROUP-2"]

    mv2 = stmts[1]
    assert mv2.is_corresponding is True
    assert mv2.source == "GROUP-3"
    assert mv2.targets == ["GROUP-4"]


def test_move_complex_source():
    src = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMPLEX.
       PROCEDURE DIVISION.
           MOVE TABLE(1) TO TARGET.
           MOVE TABLE (1, 2) TO TARGET-2.
    """
    result = parse(src, recovery=FAIL_FAST)
    if result.ast is None:
        print(f"Errors: {result.errors}")
    assert result.ast is not None
    assert result.ast.procedure_division is not None

    stmts = get_procedure_statements(result.ast.procedure_division)

    mv1 = stmts[0]
    # Source might be normalized differently in legacy vs new
    # New parser accumulates tokens: 'TABLE', '(', '1', ')'
    # Note: Whitespace might be stripped or retained depending on lexer
    print(f"MV1 Source: {mv1.source}")
    assert "TABLE" in mv1.source
    assert "1" in mv1.source


def _move_program(move_line: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MOVSRC.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-GRP.\n"
        "          05 WS-A PIC X(5).\n"
        "       01 WS-B PIC X(5).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"           {move_line}\n"
        "           STOP RUN.\n"
    )


def _first_move(result):
    moves = result.ast.find_all_by_type("MoveStatement")
    assert moves, "MOVE statement missing from AST"
    return moves[0]


class TestPB1MoveSourceJoin:
    """P-B1: multi-token MOVE sources must keep their word separation."""

    def test_qualified_source_keeps_of_separators(self):
        result = parse(
            _move_program("MOVE WS-A OF WS-GRP TO WS-B."),
            recovery=FAIL_FAST,
            filename="m.cbl",
        )
        assert result.success, [str(e) for e in result.errors]
        assert _first_move(result).source == "WS-A OF WS-GRP"

    def test_function_call_source_keeps_function_keyword_separate(self):
        result = parse(
            _move_program("MOVE FUNCTION UPPER-CASE(WS-A) TO WS-B."),
            recovery=FAIL_FAST,
            filename="m.cbl",
        )
        assert result.success, [str(e) for e in result.errors]
        assert _first_move(result).source == "FUNCTION UPPER-CASE(WS-A)"

    def test_single_token_source_unchanged(self):
        result = parse(
            _move_program("MOVE WS-A TO WS-B."), recovery=FAIL_FAST, filename="m.cbl"
        )
        assert _first_move(result).source == "WS-A"

    def test_literal_source_unchanged(self):
        result = parse(
            _move_program('MOVE "HELLO" TO WS-B.'), recovery=FAIL_FAST, filename="m.cbl"
        )
        assert _first_move(result).source == '"HELLO"'

    def test_subscripted_source_has_no_space_before_paren(self):
        result = parse(
            _move_program("MOVE WS-A (1, 2) TO WS-B."),
            recovery=FAIL_FAST,
            filename="m.cbl",
        )
        assert _first_move(result).source == "WS-A(1, 2)"

    def test_signed_numeric_source_keeps_sign_attached(self):
        result = parse(
            _move_program("MOVE -5 TO WS-B."), recovery=FAIL_FAST, filename="m.cbl"
        )
        assert _first_move(result).source == "-5"
