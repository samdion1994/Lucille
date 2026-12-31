"""Conditional-assembly expressions: the operands of ``SETA``/``SETB``/``SETC``/``AIF``.

A small recursive-descent evaluator covering the expressions macro bodies use
to choose what they generate:

* arithmetic: decimal numbers, self-defining terms (``X'1F'``, ``B'101'``,
  ``C'A'``), ``+ - * /``, parentheses;
* character: quoted strings (variable symbols inside are substituted, ``''``
  is one apostrophe), concatenation with ``.``, substrings ``'ABC'(2,1)``
  (length ``*`` means "to the end"), duplication ``(3)'AB'``;
* logical/relational: ``EQ NE LT GT LE GE``, ``AND OR XOR NOT`` (also
  ``AND NOT`` / ``OR NOT``). In an arithmetic (``SETA``) expression these are
  bitwise on 32-bit two's-complement values (``(NOT 0)`` is -1, ``(6 AND 3)``
  is 2), and the shifts ``SLA SLL SRA SRL`` are read too; a shift whose
  operand holds a bare ``+ - * /`` must be parenthesized, since the evaluator
  does not guess their relative priority;
* variable symbols ``&X``, subscripted ``&X(n)``, ``&SYSLIST(n)`` /
  ``&SYSLIST(n,m)``;
* attribute references ``K'&P`` (count), ``N'&P`` (number of sublist
  elements) and ``T'&P`` (type: ``O`` omitted, ``N`` self-defining term,
  ``U`` otherwise -- there is no symbol table of the assembled program, so
  ordinary symbols are not typed).

Anything else (built-in functions, ``L'``/``D'``/``I'``/``S'`` attributes,
ordinary symbols in arithmetic, ...) raises :class:`ExpressionError`; the
expander then leaves that macro call unexpanded rather than guess which way
an ``AIF`` would branch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

#: A SET-symbol value: ``SETA``/``SETB`` are ints (``SETB`` is 0 or 1),
#: ``SETC`` values and macro parameters are strings.
Value = int | str


#: Longest character value a SETC expression may build (#93). HLASM's own
#: limit is far lower; this one only stops a runaway duplication or
#: doubling loop from allocating gigabytes.
MAX_SETC_LENGTH = 65_536
_TOO_LONG = f"character value longer than {MAX_SETC_LENGTH} characters"


class ExpressionError(ValueError):
    """An expression the evaluator does not support or cannot evaluate."""


def check_length(text: str) -> str:
    """*text*, or :class:`ExpressionError` when it is longer than
    :data:`MAX_SETC_LENGTH`."""
    if len(text) > MAX_SETC_LENGTH:
        raise ExpressionError(_TOO_LONG)
    return text


class Environment(Protocol):
    """What the evaluator needs from the expansion that is running."""

    def lookup(self, name: str, subscripts: list[int]) -> Value:
        """Value of variable symbol ``&name`` (with its subscripts)."""

    def attribute(self, kind: str, name: str, subscripts: list[int]) -> Value:
        """Attribute ``kind`` (``K``/``N``/``T``) of variable symbol ``&name``."""

    def substitute(self, text: str) -> str:
        """Text with its variable symbols replaced (inside quoted strings)."""


_RELATIONAL = {"EQ", "NE", "LT", "GT", "LE", "GE"}
_LOGICAL = {"AND", "OR", "XOR", "NOT"}
_SHIFTS = {"SLA", "SLL", "SRA", "SRL"}
_MASK = 0xFFFFFFFF
_SUPPORTED_ATTRIBUTES = {"K", "N", "T"}
_ALL_ATTRIBUTES = set("KNTLDISO")
_NAME_RE = re.compile(r"[A-Z@#$_][A-Z0-9@#$_]*", re.IGNORECASE)
_SELF_DEFINING_RE = re.compile(r"^(?:[XBC]'.*'|\d+)$", re.IGNORECASE | re.DOTALL)
# At most 32 bits: eight hex digits, 32 binary digits.
_HEX_DIGITS_RE = re.compile(r"[0-9A-F]{1,8}", re.IGNORECASE)
_BIN_DIGITS_RE = re.compile(r"[01]{1,32}")
# ASCII only: str.isdigit() also takes "²", which int() then rejects.
_DEC_DIGITS_RE = re.compile(r"[0-9]+")
#: The range of a SETA value (a signed 32-bit integer).
_SETA_MIN = -(1 << 31)
_SETA_MAX = (1 << 31) - 1


@dataclass
class _Tok:
    kind: str  # NUM STR VAR ATTR WORD OP LP RP COMMA DOT
    value: str
    # VAR / ATTR: name; ATTR: kind letter in ``extra``
    extra: str = ""


def self_defining_value(text: str) -> int | None:
    """Value of a self-defining term (``12``, ``X'0C'``, ``B'1100'``, ``C'A'``).

    X, B and C terms are 32-bit two's-complement values, as HLASM reads them:
    ``X'FFFFFFFF'`` is -1 and ``C'AAAA'`` (x'C1C1C1C1') is negative. A term
    wider than 32 bits, or with anything but hex / binary digits in it, is
    not a self-defining term; nor is a decimal term over 2147483647.
    """
    t = text.strip()
    if _DEC_DIGITS_RE.fullmatch(t):
        number = int(t)
        return number if number <= _SETA_MAX else None
    m = re.fullmatch(r"([XBC])'(.*)'", t, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    kind, body = m.group(1).upper(), m.group(2)
    # int() alone would also take a sign, blanks, "_" or a 0x / 0b prefix.
    if kind == "X":
        if not _HEX_DIGITS_RE.fullmatch(body):
            return None
        return _int32(int(body, 16))
    if kind == "B":
        if not _BIN_DIGITS_RE.fullmatch(body):
            return None
        return _int32(int(body, 2))
    # C'..': EBCDIC code points of up to four characters.
    body = body.replace("''", "'").replace("&&", "&")
    if not body or len(body) > 4:
        return None
    try:
        raw = body.encode("cp037")
    except UnicodeEncodeError:
        return None
    return _int32(int.from_bytes(raw, "big"))


def is_self_defining(text: str) -> bool:
    return self_defining_value(text) is not None


_SINGLE_CHAR_TOKENS: dict[str, str] = {
    "+": "OP",
    "-": "OP",
    "*": "OP",
    "/": "OP",
    "(": "LP",
    ")": "RP",
    ",": "COMMA",
    ".": "DOT",
}


def _scan_string(text: str, i: int) -> tuple[_Tok, int]:
    j = i + 1
    n = len(text)
    buf: list[str] = []
    while j < n:
        if text[j] == "'":
            if j + 1 < n and text[j + 1] == "'":
                buf.append("'")
                j += 2
                continue
            break
        buf.append(text[j])
        j += 1
    if j >= n:
        raise ExpressionError(f"unterminated string in {text!r}")
    return _Tok("STR", "".join(buf)), j + 1


def _scan_var(text: str, i: int) -> tuple[_Tok, int]:
    m = _NAME_RE.match(text, i + 1)
    if not m:
        raise ExpressionError(f"bad variable symbol in {text!r}")
    return _Tok("VAR", m.group(0).upper()), m.end()


def _scan_decimal(text: str, i: int) -> tuple[_Tok, int]:
    j = i
    n = len(text)
    while j < n and "0" <= text[j] <= "9":
        j += 1
    if int(text[i:j]) > _SETA_MAX:
        raise ExpressionError(f"decimal term {text[i:j]} is over {_SETA_MAX}")
    return _Tok("NUM", text[i:j]), j


def _scan_self_defining(text: str, i: int) -> tuple[_Tok, int]:
    c_upper = text[i].upper()
    n = len(text)
    j = text.find("'", i + 2)
    while j != -1 and c_upper == "C" and j + 1 < n and text[j + 1] == "'":
        j = text.find("'", j + 2)
    if j == -1:
        raise ExpressionError(f"unterminated self-defining term in {text!r}")
    value = self_defining_value(text[i : j + 1])
    if value is None:
        raise ExpressionError(f"bad self-defining term {text[i : j + 1]!r}")
    return _Tok("NUM", str(value)), j + 1


def _scan_attribute(text: str, i: int) -> tuple[_Tok, int]:
    kind = text[i].upper()
    if kind not in _SUPPORTED_ATTRIBUTES:
        raise ExpressionError(f"{kind}' attribute is not supported")
    if i + 2 < len(text) and text[i + 2] == "&":
        m = _NAME_RE.match(text, i + 3)
        if not m:
            raise ExpressionError(f"bad attribute reference in {text!r}")
        return _Tok("ATTR", m.group(0).upper(), kind), m.end()
    raise ExpressionError(f"{kind}' of an ordinary symbol is not supported")


def _scan_word_or_special(text: str, i: int) -> tuple[_Tok, int]:
    c = text[i]
    c_upper = c.upper()
    has_quote = i + 1 < len(text) and text[i + 1] == "'"
    # Self-defining term X'..' / B'..' / C'..'
    if c_upper in "XBC" and has_quote:
        return _scan_self_defining(text, i)
    # Attribute reference K'&P / T'&P / N'&SYSLIST(...)
    if c_upper in _ALL_ATTRIBUTES and has_quote:
        return _scan_attribute(text, i)
    m = _NAME_RE.match(text, i)
    if m is None:
        raise ExpressionError(f"unexpected {c!r} in {text!r}")
    return _Tok("WORD", m.group(0).upper()), m.end()


def _tokenize(text: str) -> list[_Tok]:
    toks: list[_Tok] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if c == "'":
            tok, i = _scan_string(text, i)
            toks.append(tok)
        elif c == "&":
            tok, i = _scan_var(text, i)
            toks.append(tok)
        elif "0" <= c <= "9":
            tok, i = _scan_decimal(text, i)
            toks.append(tok)
        # str.isalpha() also takes "Ä" or "§" (a national code page's "@" / "#"),
        # which _NAME_RE does not.
        elif (c.isascii() and c.isalpha()) or c in "@#$_":
            tok, i = _scan_word_or_special(text, i)
            toks.append(tok)
        elif (kind := _SINGLE_CHAR_TOKENS.get(c)) is not None:
            toks.append(_Tok(kind, c))
            i += 1
        else:
            raise ExpressionError(f"unexpected {c!r} in {text!r}")
    return toks


def to_int(value: Value) -> int:
    """Arithmetic value of ``value``: a character value must be a self-defining term."""
    if isinstance(value, int):
        return value
    if value == "":
        return 0
    number = self_defining_value(value)
    if number is None:
        raise ExpressionError(f"{value!r} is not an arithmetic value")
    return number


def _compare_strings(left: str, right: str) -> int:
    """HLASM character comparison: a shorter string is always the lesser."""
    if len(left) != len(right):
        return -1 if len(left) < len(right) else 1
    left_b = left.encode("cp037", errors="replace")
    right_b = right.encode("cp037", errors="replace")
    return (left_b > right_b) - (left_b < right_b)


def _int32(value: int) -> int:
    """Wrap *value* to a signed 32-bit integer, as a SETA symbol holds it."""
    value &= _MASK
    return value - (1 << 32) if value & 0x80000000 else value


def _checked(value: int, what: str) -> int:
    """*value*, or :class:`ExpressionError` when it does not fit a SETA symbol.

    HLASM reports an arithmetic overflow (it does not wrap), so the macro is
    refused rather than expanded with a value HLASM would never compute.
    """
    if not _SETA_MIN <= value <= _SETA_MAX:
        raise ExpressionError(f"arithmetic overflow: {what}")
    return value


def _divide(a: int, b: int) -> int:
    """``a / b`` as HLASM computes it: truncated toward zero, and 0 for ``b = 0``."""
    if b == 0:
        return 0
    quotient = abs(a) // abs(b)
    return _checked(-quotient if (a < 0) != (b < 0) else quotient, f"{a} / {b}")


def _shift(op: str, value: int, count: int) -> int:
    if count < 0:
        raise ExpressionError(f"negative shift count {count}")
    if op == "SLL":
        return _int32(value << count) if count < 32 else 0
    if op == "SRL":
        return _int32((value & _MASK) >> count) if count < 32 else 0
    if op == "SRA":
        return value >> min(count, 31)
    # SLA keeps the sign bit; HLASM reports an overflow, so refuse one.
    result = value * (1 << count)
    if count >= 32 or _int32(result) != result:
        raise ExpressionError(f"SLA overflow: {value} SLA {count}")
    return result


class _Parser:
    def __init__(self, toks: list[_Tok], env: Environment, arithmetic: bool) -> None:
        self.toks = toks
        self.pos = 0
        self.env = env
        #: SETA context: AND/OR/XOR/NOT are bitwise and shifts are allowed.
        self.arithmetic = arithmetic
        #: Set when a bare binary ``+ - * /`` was applied (see ``shift``).
        self._bare_arith = False

    def arithmetic_expr(self) -> int:
        """A subscript, substring bound or duplication factor: always SETA."""
        saved = self.arithmetic
        self.arithmetic = True
        try:
            return to_int(self.expr())
        finally:
            self.arithmetic = saved

    def _bitwise(self, op: str, left: Value, right: Value, negate: bool) -> int:
        b = to_int(right)
        if negate:
            b = ~b
        a = to_int(left)
        if op == "AND":
            return _int32(a & b)
        return _int32(a | b) if op == "OR" else _int32(a ^ b)

    def peek(self, offset: int = 0) -> _Tok | None:
        idx = self.pos + offset
        return self.toks[idx] if idx < len(self.toks) else None

    def take(self) -> _Tok:
        tok = self.peek()
        if tok is None:
            raise ExpressionError("unexpected end of expression")
        self.pos += 1
        return tok

    def expect(self, kind: str) -> _Tok:
        tok = self.take()
        if tok.kind != kind:
            raise ExpressionError(f"expected {kind}, found {tok.value!r}")
        return tok

    def _next_is(self, kind: str) -> bool:
        tok = self.peek()
        return tok is not None and tok.kind == kind

    def at_word(self, *words: str) -> bool:
        tok = self.peek()
        return tok is not None and tok.kind == "WORD" and tok.value in words

    # Grammar, loosest first: OR/XOR, AND, NOT, relational, concat, +-, */, unary
    def expr(self) -> Value:
        left = self.and_expr()
        while self.at_word("OR", "XOR"):
            op = self.take().value
            if self.arithmetic:
                left = self._bitwise(op, left, self.and_expr(), False)
                continue
            right = _truth(self.and_expr())
            lb = _truth(left)
            left = (lb | right) if op == "OR" else (lb ^ right)
        return left

    def and_expr(self) -> Value:
        left = self.not_expr()
        while self.at_word("AND"):
            self.take()
            if self.arithmetic:
                left = self._bitwise("AND", left, self.not_expr(), False)
                continue
            right = _truth(self.not_expr())
            left = _truth(left) & right
        return left

    def not_expr(self) -> Value:
        if self.at_word("NOT"):
            self.take()
            if self.arithmetic:
                return _int32(~to_int(self.not_expr()))
            return 1 - _truth(self.not_expr())
        return self.relational()

    def _has_char_expr(self, start: int, end: int) -> bool:
        """True when tokens ``[start:end]`` include a quoted string or ``T'`` attribute."""
        return any(
            t.kind == "STR" or (t.kind == "ATTR" and t.extra == "T")
            for t in self.toks[start:end]
        )

    def relational(self) -> Value:
        left_start = self.pos
        left = self.shift()
        left_end = self.pos
        tok = self.peek()
        if tok is not None and tok.kind == "WORD" and tok.value in _RELATIONAL:
            op = self.take().value
            right_start = self.pos
            right = self.shift()
            right_end = self.pos
            if (
                isinstance(left, str)
                and isinstance(right, str)
                and (
                    self._has_char_expr(left_start, left_end)
                    or self._has_char_expr(right_start, right_end)
                )
            ):
                cmp = _compare_strings(left, right)
            else:
                a, b = to_int(left), to_int(right)
                cmp = (a > b) - (a < b)
            return int(
                {
                    "EQ": cmp == 0,
                    "NE": cmp != 0,
                    "LT": cmp < 0,
                    "GT": cmp > 0,
                    "LE": cmp <= 0,
                    "GE": cmp >= 0,
                }[op]
            )
        return left

    def concat(self) -> Value:
        left = self.additive()
        while True:
            tok = self.peek()
            if tok is not None and tok.kind == "DOT" and isinstance(left, str):
                self.take()
                right = self.additive()
                left = left + (right if isinstance(right, str) else str(right))
                continue
            # Adjacent strings / variables in a character expression
            # ('&A''&B' is one string; '&A'.'&B' uses DOT above).
            if tok is not None and tok.kind == "STR" and isinstance(left, str):
                right = self.additive()
                left = left + (right if isinstance(right, str) else str(right))
                continue
            return left

    def shift(self) -> Value:
        saved = self._bare_arith
        self._bare_arith = False
        left = self.concat()
        while self.at_word(*_SHIFTS):
            op = self.take().value
            if not self.arithmetic:
                raise ExpressionError(f"{op} in a logical expression")
            left_mixed = self._bare_arith
            self._bare_arith = False
            right = self.concat()
            if left_mixed or self._bare_arith:
                raise ExpressionError(f"{op} next to a bare + - * / needs parentheses")
            left = _shift(op, to_int(left), to_int(right))
        self._bare_arith = saved
        return left

    def additive(self) -> Value:
        left = self.term()
        while True:
            tok = self.peek()
            if tok is None or tok.kind != "OP" or tok.value not in "+-":
                return left
            self.take()
            self._bare_arith = True
            right = self.term()
            a, b = to_int(left), to_int(right)
            result = a + b if tok.value == "+" else a - b
            left = _checked(result, f"{a} {tok.value} {b}")

    def term(self) -> Value:
        left = self.unary()
        while True:
            tok = self.peek()
            if tok is None or tok.kind != "OP" or tok.value not in "*/":
                return left
            self.take()
            self._bare_arith = True
            right = self.unary()
            a, b = to_int(left), to_int(right)
            if tok.value == "*":
                left = _checked(a * b, f"{a} * {b}")
            else:
                left = _divide(a, b)

    def unary(self) -> Value:
        tok = self.peek()
        if tok is not None and tok.kind == "OP" and tok.value in "+-":
            self.take()
            value = to_int(self.unary())
            return _checked(-value, f"-({value})") if tok.value == "-" else value
        return self.primary()

    def subscripts(self) -> list[int]:
        """Parse ``(e1[,e2...])`` right after a variable symbol, if present."""
        tok = self.peek()
        if tok is None or tok.kind != "LP":
            return []
        self.take()
        subs = [self.arithmetic_expr()]
        while self._next_is("COMMA"):
            self.take()
            subs.append(self.arithmetic_expr())
        self.expect("RP")
        return subs

    def substring(self, value: str) -> str:
        """Apply a ``(start,length)`` substring right after a string, if present."""
        tok = self.peek()
        if tok is None or tok.kind != "LP":
            return value
        self.take()
        start = self.arithmetic_expr()
        self.expect("COMMA")
        nxt = self.peek()
        if nxt is not None and nxt.kind == "OP" and nxt.value == "*":
            self.take()
            length = max(0, len(value) - start + 1)
        else:
            length = self.arithmetic_expr()
        self.expect("RP")
        if start < 1 or length < 0:
            raise ExpressionError(f"bad substring ({start},{length})")
        return value[start - 1 : start - 1 + length]

    def primary(self) -> Value:
        tok = self.take()
        if tok.kind == "NUM":
            return int(tok.value)
        if tok.kind == "STR":
            return self.substring(self.env.substitute(tok.value))
        if tok.kind == "VAR":
            subs = self.subscripts_for(tok.value)
            value = self.env.lookup(tok.value, subs)
            if isinstance(value, str):
                return self.substring(value) if self._substring_follows() else value
            return value
        if tok.kind == "ATTR":
            subs = self.subscripts_for(tok.value)
            return self.env.attribute(tok.extra, tok.value, subs)
        if tok.kind == "LP":
            return self._paren_primary()
        raise ExpressionError(f"unexpected {tok.value!r}")

    def _is_duplication_factor(self) -> bool:
        """True when the current ``(`` closes right before a ``STR`` token."""
        depth = 1
        idx = self.pos
        n = len(self.toks)
        while idx < n:
            kind = self.toks[idx].kind
            if kind == "LP":
                depth += 1
            elif kind == "RP":
                depth -= 1
                if depth == 0:
                    return idx + 1 < n and self.toks[idx + 1].kind == "STR"
            idx += 1
        return False

    def _paren_primary(self) -> Value:
        saved = self._bare_arith
        if self._is_duplication_factor():
            count_val = self.arithmetic_expr()
            self._bare_arith = saved
            self.expect("RP")
            nxt = self.take()
            text = self.substring(self.env.substitute(nxt.value))
            count = max(0, count_val)
            if text and count > MAX_SETC_LENGTH // len(text):
                raise ExpressionError(_TOO_LONG)
            return text * count
        inner = self.expr()
        self._bare_arith = saved
        self.expect("RP")
        if isinstance(inner, str):
            return self.substring(inner)
        return inner

    def subscripts_for(self, name: str) -> list[int]:
        return self.subscripts()

    def _substring_follows(self) -> bool:
        tok = self.peek()
        return tok is not None and tok.kind == "LP"


def _truth(value: Value) -> int:
    if isinstance(value, str):
        number = self_defining_value(value)
        if number is None:
            raise ExpressionError(f"{value!r} is not a logical value")
        value = number
    if value not in (0, 1):
        raise ExpressionError(f"{value} is not a logical value (0 or 1)")
    return value


def evaluate(text: str, env: Environment, *, arithmetic: bool = False) -> Value:
    """Evaluate a whole expression; trailing text is an error.

    With *arithmetic* (a ``SETA`` operand, a subscript, ``ACTR``, a computed
    ``AGO`` index) ``AND``/``OR``/``XOR``/``NOT`` are bitwise and the shift
    operators are read; otherwise they are logical (0 or 1 only).
    """
    toks = _tokenize(text)
    if not toks:
        raise ExpressionError("empty expression")
    parser = _Parser(toks, env, arithmetic)
    value = parser.expr()
    rest = parser.peek()
    if rest is not None:
        raise ExpressionError(f"unexpected {rest.value!r} in {text!r}")
    return value


def evaluate_arithmetic(text: str, env: Environment) -> int:
    """Evaluate a ``SETA``-style arithmetic expression to an integer."""
    return to_int(evaluate(text, env, arithmetic=True))


def evaluate_logical(text: str, env: Environment) -> int:
    """Evaluate a ``SETB``/``AIF`` condition to 0 or 1."""
    return _truth(evaluate(text, env))


__all__ = [
    "Environment",
    "ExpressionError",
    "Value",
    "evaluate",
    "evaluate_arithmetic",
    "evaluate_logical",
    "is_self_defining",
    "self_defining_value",
    "to_int",
]
