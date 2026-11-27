"""Function references honour block scoping: data and parameters shadow an outer ENTRY (#45)."""

from lucille.pl1 import parse_pl1


def _calls(src: str) -> list[tuple[str, int]]:
    result = parse_pl1(src)
    assert result.success, result.errors
    return [(c.target, c.location.line) for c in result.ast.calls]


def test_inner_data_item_shadows_outer_entry() -> None:
    src = """ A: PROC OPTIONS(MAIN);
  DCL F ENTRY RETURNS(FIXED BIN);
 B: PROC;
    DCL F FIXED BIN INIT(0);
    F = F + 1;
 END B;
 X = F(3);
 END A;"""
    assert _calls(src) == [("F", 7)]


def test_parameter_list_of_procedure_header_is_not_a_call() -> None:
    src = """ A: PROC OPTIONS(MAIN);
  DCL F ENTRY RETURNS(FIXED BIN);
 C: PROC(F);
    DCL F CHAR(8);
 END C;
 END A;"""
    result = parse_pl1(src)
    assert result.ast.calls == []
    assert result.ast.dependencies == []


def test_array_in_begin_block_shadows_entry() -> None:
    src = """ A: PROC OPTIONS(MAIN);
  DCL F ENTRY RETURNS(FIXED BIN);
    BEGIN; DCL F(10) FIXED BIN; X = F(1); END;
    Y = F(2);
 END A;"""
    assert _calls(src) == [("F", 4)]


def test_parameter_array_and_undeclared_parameter_shadow_entry() -> None:
    src = """ A: PROC OPTIONS(MAIN);
  DCL F ENTRY RETURNS(FIXED BIN);
 E: PROC(F); DCL F(*) FIXED BIN; X = F(1); END E;
 G: PROC(F); X = F(1); END G;
 END A;"""
    assert _calls(src) == []


def test_inner_entry_redeclaration_still_a_call() -> None:
    src = """ A: PROC OPTIONS(MAIN);
  DCL F FIXED BIN;
 B: PROC;
    DCL F ENTRY RETURNS(FIXED BIN);
    X = F(1);
 END B;
 END A;"""
    assert _calls(src) == [("F", 5)]


def _ast(src):
    result = parse_pl1(src)
    assert result.success, result.errors
    return result.ast


# -- #36: function references to declared entries --------------------------


def test_function_references_issue_36():
    src = (
        " PK: PACKAGE EXPORTS(P1, P2);\n"
        "   P1: PROC; END P1;\n"
        "   P2: PROC RETURNS(FIXED BIN(31));\n"
        "     DCL Q ENTRY EXTERNAL('QREAL') RETURNS(FIXED);\n"
        "     DCL DATECHK ENTRY RETURNS(BIT(1));\n"
        "     X = Q(1);\n"
        "     IF DATECHK(D) THEN RETURN(1);\n"
        "     Y = SUBSTR(Z, 1, 2);\n"
        "     RETURN(P1());\n"
        "   END P2;\n"
        " END PK;\n"
    )
    ast = _ast(src)
    assert ast.dependencies == ["DATECHK", "Q", "QREAL"]
    q = next(c for c in ast.calls if c.target == "Q")
    assert q.statement_type == "FUNCTION"
    assert q.arguments == ["1"]
    assert q.external_name == "QREAL"
