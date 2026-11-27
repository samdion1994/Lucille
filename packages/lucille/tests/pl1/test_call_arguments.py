"""CALL arguments and conditions render as coded: constants, operators, exponents, concatenation."""

from lucille.pl1 import parse_pl1

# Issue #51: CALL arguments keep string, bit and hex constants as coded.

SRC = """MAIN: PROC;
 IF S || 'x' = '0F'X THEN CALL Q(S || 'x', '0F'X, 'q' || V, 'ok', 'A'B, '');
END;
"""


def _call():
    result = parse_pl1(SRC, filename="x.pli")
    assert result.success
    return result.ast.calls[0]


def test_mixed_and_suffixed_arguments_keep_quotes_issue_51() -> None:
    call = _call()
    assert call.arguments == ["S || 'x'", "'0F'X", "'q' || V", "ok", "'A'B", ""]
    assert call.literal_arguments == [False, False, False, True, False, True]


def test_nesting_condition_renders_concatenation_whole_issue_51() -> None:
    call = _call()
    assert call.nesting[0].condition == "S || 'x' = '0F'X"


def test_spaced_bars_stay_apart_issue_51() -> None:
    src = "MAIN: PROC;\n CALL Q(A | | B);\nEND;\n"
    call = parse_pl1(src, filename="y.pli").ast.calls[0]
    assert call.arguments == ["A | | B"]


def test_embedded_quote_is_doubled_issue_51() -> None:
    src = "MAIN: PROC;\n CALL Q('it''s' || V);\nEND;\n"
    call = parse_pl1(src, filename="z.pli").ast.calls[0]
    assert call.arguments == ["'it''s' || V"]


def _calls(src: str):
    result = parse_pl1(src, filename="x.pli")
    assert result.success
    return result.ast.calls


def test_two_character_operators_render_whole_issue_54() -> None:
    calls = _calls(""" P: PROC;
 IF K <= 10 THEN CALL S1;
 IF X = 1.5E-3 & P->Q ^= NULL() THEN CALL S2;
 IF A**2 > 4 | A ¬< B | A <> B | Z >= 1E+2 | A ¬= B THEN CALL S3;
 END P;
""")
    assert [c.nesting[0].condition for c in calls] == [
        "K <= 10",
        "X = 1.5E-3 & P -> Q ^= NULL ( )",
        "A ** 2 > 4 | A ¬< B | A <> B | Z >= 1E+2 | A ¬= B",
    ]


def test_call_arguments_keep_exponents_and_pointers_issue_54() -> None:
    (call,) = _calls(" P: PROC; CALL A(5E2, ADDR(Q)->R, 2e-1); END P;\n")
    assert call.arguments == ["5E2", "ADDR ( Q ) -> R", "2e-1"]


def test_spaced_operators_and_subtraction_stay_apart_issue_54() -> None:
    (call,) = _calls(" P: PROC; CALL A(X < = Y, E - 1, 1E2-3, 2 E1); END P;\n")
    assert call.arguments == ["X < = Y", "E - 1", "1E2 - 3", "2 E1"]


def test_binary_and_imaginary_suffixes_stay_on_their_number() -> None:
    """Issue #63: ``B`` / ``I`` suffixes (and ``E3B``) are part of the number."""
    calls = _calls(""" P: PROC;
   CALL S('1'B, 1011B, 'C1'X, 3I, 1.5E3B, 'AB'BX, 2E+3I, 'X'G, 101BI);
   IF MASK = 1011B THEN CALL T;
   CALL U(3 B, 1E2-3I);
 END P;
""")
    assert calls[0].arguments == [
        "'1'B",
        "1011B",
        "'C1'X",
        "3I",
        "1.5E3B",
        "'AB'BX",
        "2E+3I",
        "'X'G",
        "101BI",
    ]
    assert calls[1].nesting[0].condition == "MASK = 1011B"
    assert calls[2].arguments == ["3 B", "1E2 - 3I"]


def test_leading_point_decimals_stay_whole() -> None:
    """Issue #65: ``.5`` is one constant; a qualifier's ``.`` is not."""
    calls = _calls(""" P: PROC OPTIONS(MAIN);
 CALL A(.5, X*.25, .5E2, -.75, 1.5, .5E-1);
 IF R < .01 THEN CALL B(1);
 END P;
""")
    assert calls[0].arguments == [".5", "X * .25", ".5E2", "- .75", "1.5", ".5E-1"]
    assert calls[1].nesting[0].condition == "R < .01"


class TestLiteralArguments:
    """#25: literals can be told apart, an empty-string argument is kept."""

    def test_flags_and_empty_string(self):
        ast = parse_pl1(
            "P: PROC OPTIONS(MAIN);\n CALL X('ABC', ABC, '');\n CALL Y('');\nEND P;\n"
        ).ast
        x, y = ast.calls
        assert x.arguments == ["ABC", "ABC", ""]
        assert x.literal_arguments == [True, False, True]
        assert y.arguments == [""] and y.literal_arguments == [True]
        assert x.to_dict()["literal_arguments"] == [True, False, True]

    def test_no_arguments(self):
        call = parse_pl1("M: PROC; CALL Z(); CALL W; END;").ast.calls
        assert [(c.arguments, c.literal_arguments) for c in call] == [
            ([], []),
            ([], []),
        ]


def _ast(src):
    result = parse_pl1(src)
    assert result.success, result.errors
    return result.ast


# -- #35: conditions keep string literals as coded --------------------------


def test_conditions_keep_quotes_issue_35():
    src = (
        " P: PROC OPTIONS(MAIN);\n"
        " IF A = 'Y' THEN CALL X;\n"
        " SELECT; WHEN (C = '(') CALL Y; END;\n"
        " IF BITS = '0101'B THEN CALL Z;\n"
        " SELECT; WHEN ('C1C2'X) CALL W; END;\n"
        " IF Q = 'it''s' THEN CALL V;\n"
        " END P;\n"
    )
    conds = {c.target: c.nesting[-1].condition for c in _ast(src).calls}
    assert conds == {
        "X": "A = 'Y'",
        "Y": "( C = '(' )",
        "Z": "BITS = '0101'B",
        "W": "( 'C1C2'X )",
        "V": "Q = 'it''s'",
    }
