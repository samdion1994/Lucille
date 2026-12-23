"""Conditional-assembly expression evaluation (SETA/SETB/SETC/AIF operands)."""

from __future__ import annotations

import pytest

from lucille.asm.macros.expressions import (
    ExpressionError,
    Value,
    evaluate,
    evaluate_arithmetic,
    evaluate_logical,
    is_self_defining,
    self_defining_value,
    to_int,
)


class Env:
    def __init__(self, **values: Value) -> None:
        self.values = {k.upper(): v for k, v in values.items()}

    def lookup(self, name: str, subscripts: list[int]) -> Value:
        if name not in self.values:
            raise ExpressionError(f"undefined &{name}")
        value = self.values[name]
        if subscripts and isinstance(value, str):
            parts = value.strip("()").split(",")
            return parts[subscripts[0] - 1]
        return value

    def attribute(self, kind: str, name: str, subscripts: list[int]) -> Value:
        value = self.lookup(name, subscripts)
        if kind == "K":
            return len(str(value))
        if kind == "N":
            return 1
        return "O" if value == "" else "U"

    def substitute(self, text: str) -> str:
        for name, value in self.values.items():
            text = text.replace(f"&{name}", str(value))
        return text


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("1+2*3", 7),
        ("(1+2)*3", 9),
        ("-4+10", 6),
        ("7/2", 3),
        ("-7/2", -3),
        ("5/0", 0),
        ("X'1F'", 31),
        ("B'101'", 5),
        ("C'A'", 0xC1),
        ("&N+1", 5),
    ],
)
def test_arithmetic(expr, expected):
    assert evaluate(expr, Env(N=4)) == expected


def test_char_self_defining_escaped_apostrophes():
    assert evaluate_arithmetic("C''''", Env()) == 0x7D
    assert evaluate_arithmetic("C'A''B'", Env()) == 0xC17DC2
    with pytest.raises(ExpressionError):
        evaluate_arithmetic("C'A''", Env())


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("'ABC'", "ABC"),
        ("'A''B'", "A'B"),
        ("'&P'", "XYZ"),
        ("'ABCDEF'(2,3)", "BCD"),
        ("'ABCDEF'(3,*)", "CDEF"),
        ("'AB'.'CD'", "ABCD"),
        ("(3)'AB'", "ABABAB"),
        ("&P", "XYZ"),
    ],
)
def test_character(expr, expected):
    assert evaluate(expr, Env(P="XYZ")) == expected


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("('A' EQ 'A')", 1),
        ("('A' NE 'A')", 0),
        ("('AB' GT 'B')", 1),  # the longer string is greater
        ("('A' LT 'B')", 1),
        ("(3 GE 3)", 1),
        ("(2 LE 1)", 0),
        ("(&N GT 3)", 1),
        ("('&P' EQ '')", 0),
        ("(1 EQ 1 AND 2 EQ 3)", 0),
        ("(1 EQ 1 OR 2 EQ 3)", 1),
        ("(1 EQ 1 XOR 1 EQ 1)", 0),
        ("(NOT 1 EQ 2)", 1),
        ("(1 EQ 1 AND NOT 2 EQ 3)", 1),
        ("(1 EQ 2 OR NOT 2 EQ 3)", 1),
        ("(T'&E EQ 'O')", 1),
        ("(K'&P EQ 3)", 1),
        ("(N'&P EQ 1)", 1),
        ("1", 1),
        ("0", 0),
    ],
)
def test_logical(expr, expected):
    assert evaluate_logical(expr, Env(N="4", P="XYZ", E="")) == expected


@pytest.mark.parametrize(
    "expr",
    [
        "",
        "'unterminated",
        "&",
        "L'&P",
        "K'&",
        "T'&1",
        "T'SYMBOL",
        "FOO",
        "1 +",
        "(1",
        "1 2",
        "'ABC'(1)",
        "'A'(0,1)",
        "X'",
        "X'ZZ'",
        "C'A''",
        "?",
        "&MISSING",
    ],
)
def test_errors(expr):
    with pytest.raises(ExpressionError):
        evaluate(expr, Env(P="XYZ"))


def test_logical_value_must_be_zero_or_one():
    with pytest.raises(ExpressionError):
        evaluate_logical("2", Env())
    with pytest.raises(ExpressionError):
        evaluate_logical("'ABC'", Env())
    assert evaluate_logical("'1'", Env()) == 1


def test_self_defining_terms():
    assert self_defining_value("12") == 12
    assert self_defining_value("X'FF'") == 255
    assert self_defining_value("C'AB'") == 0xC1C2
    assert self_defining_value("C''") is None
    assert self_defining_value("C'ABCDE'") is None
    assert self_defining_value("B''") is None
    assert self_defining_value("B'12'") is None
    assert self_defining_value("REG") is None
    assert is_self_defining("15")
    assert not is_self_defining("R15")


def test_to_int():
    assert to_int(3) == 3
    assert to_int("") == 0
    assert to_int("X'10'") == 16
    with pytest.raises(ExpressionError):
        to_int("ABC")


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("(NOT 0)", -1),
        ("(NOT 1)", -2),
        ("NOT X'FFFFFFFF'", 0),
        ("(6 AND 3)", 2),
        ("(4 OR 1)", 5),
        ("(6 XOR 3)", 5),
        ("(5 AND NOT 1)", 4),
        ("(4 OR NOT 0)", -1),
        ("(1 SLL 3)", 8),
        ("(1 SLL 31)", -(2**31)),
        ("(1 SLL 32)", 0),
        ("(16 SRL 2)", 4),
        ("(-1 SRL 28)", 15),
        ("(-8 SRA 1)", -4),
        ("(-8 SRA 40)", -1),
        ("(3 SLA 2)", 12),
        ("((1+1) SLL 3)", 16),
        ("(1 SLL 2) + 1", 5),
        ("'AB'((1 SLL 1),1)", "B"),
    ],
)
def test_arithmetic_bitwise_and_shifts(expr, expected):
    """#45: in SETA, AND/OR/XOR/NOT are 32-bit bitwise and shifts are read."""
    assert evaluate(expr, Env(), arithmetic=True) == expected


@pytest.mark.parametrize(
    "expr",
    ["(1+1 SLL 3)", "(1 SLL 1+1)", "(2*2 SRA 1)", "(1 SLA 31)", "(1 SLL -1)"],
)
def test_arithmetic_shift_refusals(expr):
    """A shift next to a bare + - * /, an SLA overflow or a negative count."""
    with pytest.raises(ExpressionError):
        evaluate(expr, Env(), arithmetic=True)


def test_logical_context_keeps_logical_operators():
    assert evaluate_logical("(NOT 0)", Env()) == 1
    with pytest.raises(ExpressionError):
        evaluate_logical("(6 AND 3)", Env())
    with pytest.raises(ExpressionError):
        evaluate_logical("(1 SLL 3)", Env())


def test_subscripts_are_arithmetic_in_a_logical_expression():
    assert evaluate_logical("('AB'((NOT -2),1) EQ 'A')", Env()) == 1


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("X'FFFFFFFF'", -1),
        ("X'80000000'", -(2**31)),
        ("X'7FFFFFFF'", 2**31 - 1),
        ("B'11111111111111111111111111111111'", -1),
        ("C'AAAA'", 0xC1C1C1C1 - 2**32),
        ("C'1'", 0xF1),
    ],
)
def test_self_defining_terms_are_32_bit_twos_complement(term, expected):
    """HLASM reads an X/B/C term as a signed 32-bit value: X'FFFFFFFF' is -1."""
    assert self_defining_value(term) == expected


@pytest.mark.parametrize(
    "term",
    [
        "X'-1'",
        "X'+1F'",
        "X'0x1F'",
        "X'1_0'",
        "X' 1F'",
        "B'0b101'",
        "B' 101'",
        "X'100000000'",
        "B'111111111111111111111111111111111'",
    ],
)
def test_malformed_or_too_wide_self_defining_terms(term):
    """int() would read a sign, blanks, '_' or a 0x prefix; HLASM does not."""
    assert self_defining_value(term) is None
    with pytest.raises(ExpressionError):
        evaluate(term, Env(), arithmetic=True)


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("X'FFFFFFFF' EQ -1", 1),
        ("X'FFFFFFFF' LT 0", 1),
        ("C'AAAA' LT 0", 1),
    ],
)
def test_negative_self_defining_terms_compare_as_negative(expr, expected):
    assert evaluate_logical(expr, Env()) == expected


def test_sra_of_a_negative_hex_term_keeps_the_sign():
    assert evaluate("(X'80000000' SRA 4)", Env(), arithmetic=True) == -(2**27)


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("2147483647", 2**31 - 1),
        ("-2147483647-1", -(2**31)),
        ("2147483646+1", 2**31 - 1),
        ("65536*32767", 65536 * 32767),
        ("(-2147483647-1)/1", -(2**31)),
        ("-7/2", -3),
        ("7/-2", -3),
        ("-2147483647/2", -1073741823),
    ],
)
def test_arithmetic_at_the_32_bit_limits(expr, expected):
    assert evaluate(expr, Env(), arithmetic=True) == expected


@pytest.mark.parametrize(
    "expr",
    [
        "2147483647+1",
        "-2147483647-2",
        "65536*65536",
        "X'7FFFFFFF'+1",
        "(-2147483647-1)/-1",
        "-(-2147483647-1)",
        "&BIG+1",
        "2147483648",
        "'ABC'(4294967296,1)",
    ],
)
def test_arithmetic_overflow_is_refused(expr):
    """HLASM reports an overflow past 32 bits; it never yields a wider value."""
    with pytest.raises(ExpressionError):
        evaluate(expr, Env(BIG=2**31 - 1), arithmetic=True)


def test_overflow_is_refused_in_a_logical_expression_too():
    with pytest.raises(ExpressionError):
        evaluate_logical("(2147483647+1 GT 0)", Env())


def test_decimal_terms_are_ascii_and_32_bit():
    assert self_defining_value("2147483647") == 2**31 - 1
    assert self_defining_value("2147483648") is None
    assert self_defining_value("\u00b2") is None  # "²".isdigit() is True
    with pytest.raises(ExpressionError):
        evaluate("\u00b2", Env(), arithmetic=True)


@pytest.mark.parametrize("text", ["&P EQ Ä", "Ä", "§A", "A EQ é"])
def test_a_non_ascii_letter_is_an_expression_error(text: str) -> None:
    """Unicode letters are not HLASM name characters (a cp273 '@' decodes as '§')."""
    with pytest.raises(ExpressionError, match="unexpected"):
        evaluate_logical(text, Env(P="A"))
