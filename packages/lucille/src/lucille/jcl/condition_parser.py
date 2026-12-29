"""
JCL IF condition expression parser.

Parses the condition string from ``// IF condition THEN`` statements into a
structured AST.  The AST nodes can be inspected programmatically and evaluated
against known step return-code results.

Grammar (simplified)::

    condition  := not_expr ( ('AND' | '&' | 'OR' | '|') not_expr )*
    not_expr   := ('NOT' | '¬' | '^' | '~') not_expr | primary
    primary    := '(' condition ')' | atom
    atom       := step_ref 'RC' op integer
               |  integer op step_ref 'RC'
               |  integer op integer             (constants, e.g. after SET substitution)
               |  step_ref 'ABEND' [ ('=' | '¬=') ('TRUE' | 'FALSE') ]
               |  step_ref 'ABENDCC' op abend_code
               |  step_ref 'RUN'   [ ('=' | '¬=') ('TRUE' | 'FALSE') ]
    step_ref   := IDENTIFIER '.'                  (optional — omitted means "all steps so far")
               |  IDENTIFIER '.' IDENTIFIER '.'   (qualified after PROC explosion)
    op         := EQ | NE | LT | GT | LE | GE | = | ¬= | ^= | ~= | != | <> | < | > | <= | >=

Usage::

    from lucille.jcl.condition_parser import parse_condition
    ast = parse_condition("STEP1.RC EQ 0 AND NOT STEP2.ABEND")
    result = ast.evaluate({"STEP1": (0, False), "STEP2": (4, False)})
    # result is True

Operator precedence follows the IBM *z/OS MVS JCL Reference*, "IF/THEN/ELSE/
ENDIF statement construct" (the operator table under "Relational-expression
keywords"): ``NOT`` is evaluated first, the comparison operators second, and
``AND`` and ``OR`` third, *at the same level*, left to right.  So
``S1.RC = 0 | S1.RC = 4 & S2.ABEND`` is ``(S1.RC = 0 | S1.RC = 4) & S2.ABEND``,
not the C-style ``S1.RC = 0 | (S1.RC = 4 & S2.ABEND)``.  Parentheses group as
usual.

Without a step name, ``RC`` is the highest return code of the steps run so far
and ``ABEND`` is true if any of them abended (IBM semantics).

A step known *not* to have run is mapped to :data:`NOT_RUN`; a relational
expression naming it (``STEP.RC op n``, ``STEP.ABEND``, ``STEP.RUN``) is then
false, as IBM specifies.  A step absent from the mapping is *unknown*, so its
``RC`` / ``ABEND`` / ``RUN`` tests evaluate to ``None``; ``NOT`` / ``AND`` /
``OR`` combine ``None`` with Kleene three-valued logic (``None AND False`` is
``False``, ``None OR True`` is ``True``, anything else with ``None`` is
``None``).

Unparseable conditions — including any trailing text the grammar does not
cover — return ``None`` from :func:`parse_condition` so the raw
string stored on :attr:`~lucille.jcl.model.ConditionalBlock.condition` always
remains authoritative.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# AST node types
# ---------------------------------------------------------------------------


class _NotRun:
    """Type of :data:`NOT_RUN`, the result of a step that did not execute."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NOT_RUN"


#: ``step_results`` value for a step known not to have executed (as opposed
#: to a step absent from the mapping, whose outcome is unknown).
NOT_RUN = _NotRun()

StepResult = tuple[int, bool] | _NotRun


def _ran_results(step_results: dict[str, StepResult]) -> list[tuple[int, bool]]:
    """The ``(rc, abended)`` results of the steps that actually ran."""
    return [r for r in step_results.values() if not isinstance(r, _NotRun)]


class ConditionNode:
    """Base class for all condition expression nodes."""

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        """
        Evaluate the condition against known step results.

        Args:
            step_results: Mapping of *uppercase* step name to
                ``(return_code, abended)`` tuples, or :data:`NOT_RUN` for a
                step known not to have executed.

        Returns:
            ``True`` or ``False`` when all referenced steps are present,
            ``None`` when a referenced step's outcome is unknown.
        """
        raise NotImplementedError


@dataclass
class ReturnCodeCondition(ConditionNode):
    """``[STEPNAME.]RC op value``"""

    step_name: str | None  # None means "highest RC of the steps run so far"
    operator: str  # EQ NE LT GT LE GE
    value: int

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        if self.step_name:
            result = step_results.get(self.step_name.upper())
            if result is None:
                return None
            if isinstance(result, _NotRun):
                return False  # IBM: a test of a step that did not run is false
            if result[1]:
                return False  # IBM: an abended step has no return code
            rc = result[0]
        else:
            ran = _ran_results(step_results)
            if not ran:
                return None
            normal = [r for r in ran if not r[1]]
            if not normal:
                return False  # IBM: no normally completed step has a return code
            rc = max(r[0] for r in normal)

        return _compare(rc, self.operator, self.value)


def _compare(left: int, op: str, right: int) -> bool | None:
    """``left op right`` for a normalised operator (``EQ`` ... ``GE``)."""
    if op == "EQ":
        return left == right
    if op == "NE":
        return left != right
    if op == "LT":
        return left < right
    if op == "GT":
        return left > right
    if op == "LE":
        return left <= right
    if op == "GE":
        return left >= right
    return None


@dataclass
class ConstantComparison(ConditionNode):
    """``number op number`` -- a comparison of two constants.

    It arises once a SET symbol has been substituted into the condition:
    Zowe's IBM-shipped ``SZWESAMP`` members code ``// SET OPT=1`` and then
    ``// IF (&OPT EQ 1) THEN``, which z/OS evaluates as ``(1 EQ 1)``.
    Its value never depends on the steps.
    """

    left: int
    operator: str  # EQ NE LT GT LE GE
    right: int

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        return _compare(self.left, self.operator, self.right)


@dataclass
class BooleanLiteral(ConditionNode):
    """``TRUE`` or ``FALSE`` -- a constant boolean literal in an IF condition."""

    value: bool

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        return self.value


@dataclass
class AbendCondition(ConditionNode):
    """``[STEPNAME.]ABEND``"""

    step_name: str | None

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        if self.step_name:
            result = step_results.get(self.step_name.upper())
            if result is None:
                return None
            if isinstance(result, _NotRun):
                return False
            return result[1]
        ran = _ran_results(step_results)
        if not ran:
            return None
        return any(r[1] for r in ran)


@dataclass
class AbendCodeCondition(AbendCondition):
    """``[STEPNAME.]ABENDCC op Sxxx`` / ``Uxxxx`` (``=``, ``¬=``, ``<``,
    ``<=``, ``>``, ``>=``, etc.): whether the step abended with a code
    satisfying *operator* against *code*. The code an abend will have is
    not known before the job runs, so for an abended step the answer is
    unknown (None), either way. A step that did not run makes the test
    false, ``=`` and ``¬=`` alike (relational tests on a step that did not
    run are false); one that ran without abending is false for equality and
    ordering tests and unknown for ``¬=``."""

    code: str = ""
    negated: bool = False
    operator: str = "EQ"

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        abended = super().evaluate(step_results)
        if abended is None or abended:
            return None
        if self.step_name and isinstance(
            step_results.get(self.step_name.upper()), _NotRun
        ):
            return False
        return None if (self.negated or self.operator == "NE") else False


@dataclass
class RunCondition(ConditionNode):
    """``[STEPNAME.]RUN`` — true if the step was executed."""

    step_name: str | None

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        if self.step_name:
            result = step_results.get(self.step_name.upper())
            if result is None:
                return None  # unknown step: whether it ran is unknown too
            return not isinstance(result, _NotRun)
        return bool(_ran_results(step_results))


@dataclass
class NotCondition(ConditionNode):
    """``NOT condition``"""

    operand: ConditionNode

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        inner = self.operand.evaluate(step_results)
        return None if inner is None else not inner


@dataclass
class AndCondition(ConditionNode):
    """``condition AND condition``"""

    left: ConditionNode
    right: ConditionNode

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        lv = self.left.evaluate(step_results)
        rv = self.right.evaluate(step_results)
        if lv is False or rv is False:
            return False  # short-circuit: one False makes the AND False
        if lv is None or rv is None:
            return None
        return True


@dataclass
class OrCondition(ConditionNode):
    """``condition OR condition``"""

    left: ConditionNode
    right: ConditionNode

    def evaluate(self, step_results: dict[str, StepResult]) -> bool | None:
        lv = self.left.evaluate(step_results)
        rv = self.right.evaluate(step_results)
        if lv is True or rv is True:
            return True  # short-circuit: one True makes the OR True
        if lv is None or rv is None:
            return None
        return False


# ---------------------------------------------------------------------------
# Operator mapping
# ---------------------------------------------------------------------------

_OP_MAP: dict[str, str] = {
    "EQ": "EQ",
    "NE": "NE",
    "LT": "LT",
    "GT": "GT",
    "LE": "LE",
    "GE": "GE",
    # Symbol forms
    "=": "EQ",
    "¬=": "NE",
    "^=": "NE",
    "~=": "NE",
    "!=": "NE",
    "<>": "NE",
    "<": "LT",
    ">": "GT",
    "<=": "LE",
    ">=": "GE",
    # NOT-less-than / NOT-greater-than  (equivalent to GE / LE)
    "¬<": "GE",
    "^<": "GE",
    "~<": "GE",
    "!<": "GE",
    "¬>": "LE",
    "^>": "LE",
    "~>": "LE",
    "!>": "LE",
    # Mnemonic NOT-greater-than / NOT-less-than
    "NG": "LE",
    "NL": "GE",
}

# Symbolic Boolean operators (IBM: & is AND, | is OR, ¬ is NOT; ^ and ~ stand in
# for ¬ on code pages without it).
_SYMBOL_KEYWORDS: dict[str, str] = {
    "&": "AND",
    "|": "OR",
    "¬": "NOT",
    "^": "NOT",
    "~": "NOT",
}

# The operator that keeps a comparison true with its operands swapped:
# ``4 LT RC`` is ``RC GT 4``.
_MIRRORED_OP: dict[str, str] = {
    "EQ": "EQ",
    "NE": "NE",
    "LT": "GT",
    "GT": "LT",
    "LE": "GE",
    "GE": "LE",
}

# Two-character operator prefixes (characters that combine with = / < / >)
_TWO_CHAR_OP_STARTS = frozenset("¬^~!<>")

# Precompiled regex pattern for numeric token matching
#: A system (``S0C4``) or user (``U0100``) abend code.
_RE_ABEND_CODE = re.compile(r"^(?:S[0-9A-F]{3}|U\d{1,4})$")
_RE_DIGITS = re.compile(r"\d+$")


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------


def _tokenize(text: str) -> list[str]:
    """Split a condition string into tokens."""
    tokens: list[str] = []
    i = 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        token, i = _next_token(text, i)
        tokens.append(token)
    return tokens


def _next_token(text: str, i: int) -> tuple[str, int]:
    """Read the token starting at *text[i]* (not a blank); return it and the next index."""
    ch = text[i]

    # Parentheses
    if ch in "()":
        return ch, i + 1

    # Two-character symbolic operators (¬=  ^=  ~=  !=  <=  >=  <>  ¬<  etc.)
    two = text[i : i + 2]
    if ch in _TWO_CHAR_OP_STARTS and len(two) == 2 and two in _OP_MAP:
        return two, i + 2

    # Standalone Boolean symbols (after the two-character check, so that
    # "¬=" stays a comparison operator)
    if ch in _SYMBOL_KEYWORDS:
        return _SYMBOL_KEYWORDS[ch], i + 1

    # Single-character symbolic operators, or <= / >=
    if ch in "=<>":
        if two in _OP_MAP:
            return two, i + 2
        return ch, i + 1

    # Quoted string literal (e.g. values like 'PRODUCTION')
    if ch == "'":
        j = _end_of_quoted(text, i)
        return text[i:j], j

    # Word: identifier, keyword, number, or step.attr reference
    if ch.isalnum() or ch in "@#$_":
        j = i
        while j < len(text) and (text[j].isalnum() or text[j] in "@#$_.-"):
            j += 1
        return text[i:j], j

    # Anything else (``-``, ``*``, ``;`` ...) is outside the grammar.
    # Skipping it silently changed the condition -- ``RC = -1`` read as
    # ``RC = 1`` -- so the whole condition is unparseable instead.
    raise ValueError(f"Unexpected character in condition: {ch!r}")


def _end_of_quoted(text: str, start: int) -> int:
    """Index just past the quoted string opening at *text[start]* (``''`` escapes)."""
    j = start + 1
    n = len(text)
    while j < n:
        if text[j] == "'" and j + 1 < n and text[j + 1] == "'":
            j += 2  # escaped apostrophe
        elif text[j] == "'":
            return j + 1
        else:
            j += 1
    return j


# ---------------------------------------------------------------------------
# Recursive descent parser
# ---------------------------------------------------------------------------


def _split_step_ref(token: str) -> tuple[str | None, str]:
    """Split ``[STEP.[INNER.]]ATTR`` into ``(step_name, ATTR)`` (uppercased).

    Multi-level qualified step names (``OUTER.MID.INNER.ATTR`` from nested
    PROC explosion) keep the full step path before the final ``.``.
    """
    if "." not in token:
        return None, token.upper()
    step_part, attr = token.rsplit(".", 1)
    if not step_part or "" in step_part.split("."):
        raise ValueError(f"Invalid step reference in condition: {token!r}")
    return step_part.upper(), attr.upper()


class _Parser:
    """Internal recursive-descent parser for condition expressions."""

    def __init__(self, tokens: list[str]) -> None:
        self._tokens = tokens
        self._pos = 0

    def _peek(self) -> str | None:
        if self._pos < len(self._tokens):
            return self._tokens[self._pos]
        return None

    def _consume(self) -> str:
        tok = self._tokens[self._pos]
        self._pos += 1
        return tok

    def _peek_upper(self) -> str | None:
        t = self._peek()
        return t.upper() if t else None

    # -- grammar rules -------------------------------------------------------

    def parse(self) -> ConditionNode:
        node = self._parse_or()
        # A stray trailing ')' changes nothing and is tolerated.
        while self._peek() == ")":
            self._consume()
        if self._peek() is not None:
            # Leftover tokens mean the grammar did not cover the whole
            # expression; returning the prefix would silently change it.
            raise ValueError(f"Unexpected token in condition: {self._peek()!r}")
        return node

    def _parse_or(self) -> ConditionNode:
        """``AND`` / ``OR`` chain: one precedence level, left to right.

        IBM ranks ``AND`` and ``OR`` equally (see the module docstring), so
        ``A | B & C`` is ``(A | B) & C`` -- not ``A | (B & C)`` as in C.
        """
        left = self._parse_not()
        while (op := self._peek_upper()) in ("AND", "OR"):
            self._consume()
            right = self._parse_not()
            if op == "AND":
                left = AndCondition(left, right)
            else:
                left = OrCondition(left, right)
        return left

    def _parse_not(self) -> ConditionNode:
        if self._peek_upper() == "NOT":
            self._consume()
            return NotCondition(self._parse_not())
        return self._parse_primary()

    def _parse_primary(self) -> ConditionNode:
        tok = self._peek()
        if tok is None:
            raise ValueError("Unexpected end of condition expression")

        if tok == "(":
            self._consume()
            node = self._parse_or()
            if self._peek() == ")":
                self._consume()
            elif self._peek() is not None:
                # Only a ')' missing at the very end is tolerated.
                raise ValueError("Unbalanced parentheses in condition")
            return node

        # Atom: [STEPNAME.]RC op value | [STEPNAME.]ABEND | [STEPNAME.]RUN
        # Three-level form: PROCSTEP.INNERSTEP.RC  (qualified step reference
        # produced after PROC explosion; "PROCSTEP.INNERSTEP" is used as the
        # step-name key in step_results).
        return self._parse_atom(self._consume())

    def _parse_atom(self, token: str) -> ConditionNode:
        step_name, attr = _split_step_ref(token)
        if attr == "ABEND":
            return self._boolean_test(AbendCondition(step_name=step_name))
        if attr == "RUN":
            return self._boolean_test(RunCondition(step_name=step_name))
        if attr == "ABENDCC":
            return self._abend_code(step_name)
        if attr == "RC":
            return self._rc_comparison(step_name)
        if attr in ("TRUE", "FALSE") and step_name is None:
            return self._boolean_test(BooleanLiteral(value=(attr == "TRUE")))
        if _RE_DIGITS.match(attr) and step_name is None:
            return self._value_first_comparison(attr)
        if _RE_ABEND_CODE.match(attr) and step_name is None:
            return self._value_first_abend_code(attr)
        raise ValueError(f"Unrecognised condition atom: {token!r}")

    def _rc_comparison(self, step_name: str | None) -> ConditionNode:
        """Parse ``op value`` after ``[STEP.]RC``."""
        op_tok = self._peek()
        op = _OP_MAP.get(op_tok.upper()) if op_tok else None
        if op is None:
            # ``RC`` is not a Boolean: without a comparison it tests
            # nothing, and reading it as ``RC EQ 0`` invents one.
            raise ValueError(f"Expected an operator after RC, got {op_tok!r}")
        self._consume()  # consume operator

        val_tok = self._peek()
        if val_tok is not None and _RE_DIGITS.match(val_tok):
            self._consume()
            return ReturnCodeCondition(
                step_name=step_name, operator=op, value=int(val_tok)
            )
        # A non-numeric value (e.g. an unresolved &SYMBOL) cannot be
        # compared; reading it as 0 would invent a different condition.
        raise ValueError(f"Expected a numeric RC value, got {val_tok!r}")

    def _value_first_comparison(self, value: str) -> ConditionNode:
        """Parse ``op [STEP.]RC`` after a leading number (rare).

        The operands are the other way round, so the operator is mirrored --
        ``4 LT RC`` holds when RC is greater than 4, i.e. ``RC GT 4``.  A
        bare number with no comparison tests nothing; reading it as
        ``RC EQ n`` would invent a condition (issue #86, like the bare
        ``RC`` of issue #63), so it is rejected.
        """
        op_tok = self._peek()
        op = _OP_MAP.get(op_tok.upper()) if op_tok else None
        if op is None:
            raise ValueError(f"Expected an operator after {value}, got {op_tok!r}")
        self._consume()
        next_tok = self._peek()
        if next_tok is not None and _RE_DIGITS.match(next_tok):
            # ``1 EQ 1``: two constants, e.g. after SET substitution.
            self._consume()
            return ConstantComparison(left=int(value), operator=op, right=int(next_tok))
        ref = next_tok.upper() if next_tok else ""
        if ref != "RC" and not ref.endswith(".RC"):
            raise ValueError(f"Expected RC after {value} {op_tok}, got {next_tok!r}")
        self._consume()
        ref_step = ref[: -len(".RC")] if ref != "RC" else None
        return ReturnCodeCondition(
            step_name=ref_step or None,
            operator=_MIRRORED_OP[op],
            value=int(value),
        )

    def _value_first_abend_code(self, code: str) -> ConditionNode:
        """Parse ``op [STEP.]ABENDCC`` after a leading abend code (e.g. ``S0C7 = S1.ABENDCC``)."""
        op_tok = self._peek()
        op = _OP_MAP.get(op_tok.upper()) if op_tok else None
        if op is None:
            raise ValueError(f"Expected an operator after {code}, got {op_tok!r}")
        self._consume()
        next_tok = self._peek()
        if next_tok is None:
            raise ValueError(f"Expected ABENDCC after {code} {op_tok}, got None")
        ref_step, ref_attr = _split_step_ref(next_tok)
        if ref_attr != "ABENDCC":
            raise ValueError(
                f"Expected ABENDCC after {code} {op_tok}, got {next_tok!r}"
            )
        self._consume()
        mirrored = _MIRRORED_OP[op]
        return AbendCodeCondition(
            step_name=ref_step,
            code=code,
            negated=mirrored == "NE",
            operator=mirrored,
        )

    def _abend_code(self, step_name: str | None) -> ConditionNode:
        """Parse ``op code`` after ``[STEP.]ABENDCC`` (equality or ordering)."""
        op_tok = self._peek()
        op = _OP_MAP.get(op_tok.upper()) if op_tok else None
        if op is None:
            raise ValueError(
                f"Expected a comparison operator after ABENDCC, got {op_tok!r}"
            )
        self._consume()
        code = self._peek_upper()
        if not code or not _RE_ABEND_CODE.match(code):
            raise ValueError(f"Expected an abend code (Sxxx, Uxxxx), got {code!r}")
        self._consume()
        return AbendCodeCondition(
            step_name=step_name, code=code, negated=op == "NE", operator=op
        )

    def _boolean_test(self, node: ConditionNode) -> ConditionNode:
        """Consume an optional ``= TRUE`` / ``= FALSE`` after ABEND or RUN."""
        op_tok = self._peek()
        op = _OP_MAP.get(op_tok.upper()) if op_tok else None
        if op not in ("EQ", "NE"):
            return node
        self._consume()
        value_tok = self._peek_upper()
        if value_tok not in ("TRUE", "FALSE"):
            raise ValueError(f"Expected TRUE or FALSE, got {value_tok!r}")
        self._consume()
        if (value_tok == "TRUE") == (op == "EQ"):
            return node
        return NotCondition(node)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse_condition(condition_str: str) -> ConditionNode | None:
    """
    Parse a JCL IF condition string into a structured AST.

    The raw condition string (from ``// IF condition THEN``) must have
    the trailing ``THEN`` keyword already stripped.

    Args:
        condition_str: Raw condition text, e.g.
            ``"STEP1.RC EQ 0 AND NOT STEP2.ABEND"``

    Returns:
        A :class:`ConditionNode` subclass instance, or ``None`` if the
        condition could not be parsed (the caller should fall back to the
        raw string in that case).
    """
    if not condition_str or not condition_str.strip():
        return None
    try:
        tokens = _tokenize(condition_str.strip())
        if not tokens:
            return None
        parser = _Parser(tokens)
        return parser.parse()
    except (ValueError, TypeError, IndexError, AttributeError, RecursionError):
        # RecursionError: nesting (parentheses, NOT chains) deeper than the
        # recursive-descent parser can follow; fall back to the raw string.
        return None
