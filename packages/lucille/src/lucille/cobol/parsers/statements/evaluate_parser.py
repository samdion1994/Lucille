"""Evaluate statement parser implementing IStatementParser interface."""

import logging
import re
from typing import Any

from lucille.cobol.parsers.statements._utils import (
    LITERAL_TOKEN_TYPES,
    SCOPE_TERMINATORS,
    STATEMENT_KEYWORDS,
    ends_at_paragraph_header,
    get_parse_context,
    is_bare_separator,
    is_parenthesized_name,
    keyword_upper,
    matches_keyword,
    paren_depth_after,
    report_parse_error,
    skip_statement_separators,
    try_parse_nested_statement,
)

from ...frontend.exceptions import ParseError, UnexpectedEndOfInput
from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import TokenType
from ...models.ast_base import SourceLocation
from ...models.statements import CobolExpression, EvaluateStatement, WhenClause
from ._conditions import (
    build_condition_expression,
    condition_symbols,
    condition_token_text,
    join_operand,
    typed_literal_prefix,
)

logger = logging.getLogger(__name__)

# Words that make a WHEN phrase a condition rather than a value. Symbols
# and logical connectives count anywhere; the relational words
# (``X GREATER THAN 1``, ``X EQUAL TO 1``) and the class tests
# (``X IS NUMERIC``) cannot open a value either, so they count anywhere too.
_CONDITION_SYMBOLS = frozenset({"AND", "OR", "NOT", "=", "<", ">", "<=", ">=", "<>"})
_RELATIONAL_WORDS = frozenset({"GREATER", "LESS", "EQUAL", "EQUALS"})
_CLASS_TEST_WORDS = frozenset(
    {
        "NUMERIC",
        "ALPHABETIC",
        "ALPHABETIC-LOWER",
        "ALPHABETIC-UPPER",
        "DBCS",
        "KANJI",
    }
)
# A sign test only when it follows a subject: a lone ``WHEN ZERO`` is the
# figurative constant, a value selector.
_SIGN_TEST_WORDS = frozenset({"POSITIVE", "NEGATIVE", "ZERO"})
_CONDITION_WORDS = _CONDITION_SYMBOLS | _RELATIONAL_WORDS | _CLASS_TEST_WORDS


def _is_condition_phrase(words: list[str]) -> bool:
    """Whether a WHEN selector's (unquoted) words spell a condition.

    ``IS`` after a subject (``WHEN X IS VALID-CODE``, a SPECIAL-NAMES class
    test; ``WHEN L IS OMITTED``) and ``OMITTED`` cannot appear in a value
    selector either (#539); without them a user class test read as the
    literal ``'X IS VALID-CODE'``.
    """
    return any(
        word in _CONDITION_WORDS
        or (index > 0 and word in _SIGN_TEST_WORDS)
        or (index > 0 and word in ("IS", "OMITTED"))
        for index, word in enumerate(words)
    )


_ARITHMETIC_SYMBOLS = frozenset({"+", "-", "*", "/", "**"})
_NUMBER_RE = re.compile(r"^\d+(\.\d*)?$|^\.\d+$")


def _is_expression_selector(pairs: list[tuple[str, TokenType | None]]) -> bool:
    """Whether a multi-token value selector is a computed operand, not a
    literal (#333): a subscripted / reference-modified item (``WS-T (2)``,
    ``WS-B (1:2)``), arithmetic (``WS-N + 1``), or several tokens none of
    which is a literal (``FUNCTION CURRENT-DATE``). A signed number (``- 5``)
    and ``ALL 'X'`` stay literals.
    """
    if len(pairs) < 2:
        return False
    words = [
        "" if token_type == TokenType.STRING_LITERAL else token
        for token, token_type in pairs
    ]
    if "(" in words:
        return True
    if any(word in _ARITHMETIC_SYMBOLS for word in words[1:]):
        return True
    if words[0].upper() == "ALL":
        return False
    return not any(
        token_type in (TokenType.STRING_LITERAL, TokenType.FIGURATIVE_CONSTANT)
        or _NUMBER_RE.match(token)
        for token, token_type in pairs
    )


def _has_logical_or(words: list[str]) -> bool:
    """Whether an OR in *words* joins conditions.

    The OR of ``GREATER THAN OR EQUAL TO`` is part of the relational
    operator, not a connective.
    """
    return any(
        word == "OR" and words[index + 1 : index + 2] not in (["EQUAL"], ["EQUALS"])
        for index, word in enumerate(words)
    )


#: A Condition selector's tokens, kept on the dict only between
#: `_build_selector` and `parse` (the selector's shape stays as documented).
_TOKENS_KEY = "_condition_tokens"


def _selector_tree(
    selector: dict[str, Any], location: SourceLocation, context: Any
) -> CobolExpression | None:
    """The structural tree of a Condition selector (``WHEN A > 1 AND B =
    'X'``), built with the machinery IF and SEARCH WHEN use; None for any
    other selector or a condition that machinery cannot build."""
    tokens = selector.pop(_TOKENS_KEY, None)
    if not tokens:
        return None
    try:
        return build_condition_expression(
            list(tokens), location, symbols=condition_symbols(context)
        )
    except Exception:
        logger.debug("no condition tree for an EVALUATE selector", exc_info=True)
        return None


def _selector_value(kept: list[tuple[str, TokenType | None, str]]) -> str:
    """Join a selector or range-bound slice without stripping a single string
    literal's leading or trailing spaces (e.g. ``WHEN ' A'``)."""
    if len(kept) == 1 and kept[0][1] == TokenType.STRING_LITERAL:
        return kept[0][0]
    return join_operand([token for token, _, _ in kept])


class EvaluateStatementParser(IStatementParser):
    """Parser for EVALUATE statements using IStatementParser interface."""

    def matches(self, token_stream: ITokenStream) -> bool:
        return matches_keyword(token_stream, TokenType.EVALUATE, "EVALUATE")

    def _parse_when_other_clause(
        self,
        token_stream: ITokenStream,
        stmt: EvaluateStatement,
        context: Any,
        when_location: SourceLocation,
        found_when_other: bool,
    ) -> bool:
        """Parse a ``WHEN OTHER`` clause; return True if period-terminated."""
        token_stream.consume()
        if found_when_other and stmt.default_when is not None:
            report_parse_error(
                context,
                "Multiple WHEN OTHER clauses not allowed",
                when_location,
            )
            # Malformed input: reuse the existing default clause
            # instead of attaching a second one. set_default_when
            # always calls add_child, so a fresh clause each time
            # would leave orphaned WhenClause children that the
            # tree-walk APIs surface but default_when / to_dict()
            # (which reference only the last) do not.
            default_clause = stmt.default_when
        else:
            default_clause = WhenClause([], when_location)
            # Use set_default_when (not direct assignment) so the
            # clause is registered as an AST child and its nested
            # statements are reachable via find_all_by_type /
            # traverse_depth_first.
            stmt.set_default_when(default_clause)
        statements, period_terminated = self._skip_clause_statements(token_stream)
        if statements:
            for nested_statement in statements:
                default_clause.add_statement(nested_statement)
        if period_terminated:
            return True
        lookahead = token_stream.peek()
        if lookahead and lookahead.value and lookahead.value.upper() == "WHEN":
            report_parse_error(
                context,
                "WHEN OTHER must be the last WHEN clause",
                when_location,
            )
        return False

    def _parse_when_selector_clause(
        self,
        token_stream: ITokenStream,
        stmt: EvaluateStatement,
        context: Any,
        when_location: SourceLocation,
        subject_count: int,
    ) -> bool:
        """Parse a regular ``WHEN <selectors>`` clause; return True if period-terminated."""
        selectors, selector_count, issues = self._parse_selectors(token_stream)
        for issue in issues:
            report_parse_error(context, issue, when_location)

        if selector_count == 0:
            report_parse_error(
                context,
                "WHEN clause must have at least one selector",
                when_location,
            )

        if subject_count > 0 and selector_count > 0 and selector_count != subject_count:
            report_parse_error(
                context,
                f"Selector count mismatch: expected {subject_count} selectors, got {selector_count}",
                when_location,
            )

        trees = [
            _selector_tree(selector, when_location, context) for selector in selectors
        ]
        when_clause = WhenClause(selectors, when_location)
        when_clause.condition_trees = trees
        # Use add_when_clause (not direct list append) so the clause is
        # registered as an AST child and its nested statements are
        # reachable via find_all_by_type / traverse_depth_first.
        stmt.add_when_clause(when_clause)
        when_clause.stacked = self._at_stacked_when(token_stream, when_location.line)
        statements, period_terminated = self._skip_clause_statements(token_stream)
        if statements:
            for nested_statement in statements:
                when_clause.add_statement(nested_statement)
        return period_terminated

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> EvaluateStatement:
        """Parse an EVALUATE statement with contract-level diagnostics."""
        try:
            start_token = token_stream.consume()
            if not start_token:
                raise UnexpectedEndOfInput("EVALUATE keyword")

            start_location = (
                start_token.location
                if hasattr(start_token, "location")
                else SourceLocation(0, 0)
            )
            stmt = EvaluateStatement(start_location)
            context = get_parse_context(token_stream)

            subject_count = self._parse_subjects(token_stream, stmt)

            found_when_clause = False
            found_end_evaluate = False
            found_when_other = False

            while not token_stream.is_empty():
                token = token_stream.peek()
                if not token:
                    break

                token_val_upper = token.value.upper() if token.value else ""

                if token_val_upper == "END-EVALUATE":
                    token_stream.consume()
                    found_end_evaluate = True
                    break

                if token_val_upper != "WHEN":
                    # A malformed EVALUATE (missing its first WHEN, or with
                    # stray tokens between clauses) must not vacuum forward
                    # past a following statement's verb in search of a WHEN
                    # or END-EVALUATE that may only exist inside a *later*,
                    # unrelated statement (e.g. a second EVALUATE) -- that
                    # silently folded whole intervening statements into this
                    # one with zero errors/warnings. Stop and let the missing
                    # WHEN / missing END-EVALUATE errors below report it.
                    if (
                        token.type not in LITERAL_TOKEN_TYPES
                        and self._is_statement_keyword(token_val_upper)
                    ):
                        break
                    token_stream.consume()
                    continue

                found_when_clause = True
                when_location = (
                    token.location if hasattr(token, "location") else start_location
                )
                token_stream.consume()
                # A selector always follows WHEN, so a line break here is
                # layout: ``WHEN <newline> OTHER`` must still be the default.
                skip_statement_separators(token_stream)

                next_token = token_stream.peek()
                if (
                    next_token
                    and next_token.value
                    and next_token.value.upper() == "OTHER"
                ):
                    period_terminated = self._parse_when_other_clause(
                        token_stream, stmt, context, when_location, found_when_other
                    )
                    found_when_other = True
                else:
                    period_terminated = self._parse_when_selector_clause(
                        token_stream, stmt, context, when_location, subject_count
                    )
                if period_terminated:
                    found_end_evaluate = True
                    break

            if not found_when_clause:
                report_parse_error(
                    context,
                    "EVALUATE statement must have at least one WHEN clause",
                    start_location,
                )

            if not found_end_evaluate:
                report_parse_error(
                    context,
                    "EVALUATE statement missing END-EVALUATE terminator",
                    start_location,
                )

            return stmt
        except ParseError:
            return EvaluateStatement(SourceLocation(0, 0))

    def _parse_subjects(
        self, token_stream: ITokenStream, stmt: EvaluateStatement
    ) -> int:
        """Parse EVALUATE subjects before the first WHEN clause.

        Subjects are added via ``stmt.add_subject()`` -- not appended to
        ``stmt.subjects`` directly -- so each string subject also lands in
        the generic ``.operands`` bag that ``.operands``-based consumers
        (intrinsic-function detection, ``LanguageEnvironmentAnalyzer``, ``BoundaryInventoryAnalyzer``'s
        caller-dataflow rung) scan.
        """

        def add_current() -> None:
            # Guarded add: an all-noise buffer joins to "" and is dropped
            # rather than recorded as an empty subject.
            subject = " ".join(current_subject).strip()
            if subject:
                stmt.add_subject(subject)

        current_subject: list[str] = []
        paren_depth = 0

        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token:
                break

            token_val_upper = token.value.upper() if token.value else ""
            if token_val_upper in ("WHEN", "END-EVALUATE"):
                break

            # A malformed/period-less EVALUATE (missing its first WHEN)
            # must not swallow a following statement's verb into the
            # subject list -- this hit even fully-supported verbs like
            # STOP RUN, not just unsupported ones.
            if (
                token.type not in LITERAL_TOKEN_TYPES
                and not is_parenthesized_name(token, paren_depth)
                and self._is_statement_keyword(token_val_upper)
            ):
                break

            if token_val_upper == "ALSO":
                add_current()
                current_subject = []
                token_stream.consume()
                continue

            # A separator comma/semicolon is a space (#386): ``EVALUATE Y;``
            # evaluates ``Y``, not ``Y ;``.
            if token.type != TokenType.NEWLINE and not is_bare_separator(
                token, paren_depth
            ):
                paren_depth = paren_depth_after(token, paren_depth)
                current_subject.append(condition_token_text(token))
            token_stream.consume()

        add_current()
        return len(stmt.subjects)

    @staticmethod
    def _selector_token_pair(token: Any) -> tuple[str, str]:
        """Format one selector token into ``(value, text)``."""
        value = token.value if token.value else ""
        # The lexer strips quotes off string literals, so a blank
        # literal (WHEN '  ' — the IMS DL/I "call succeeded" status
        # idiom) arrives as whitespace-only text that _build_selector
        # would filter out as an empty artifact, collapsing the WHEN
        # to zero selectors. Re-quote it so the value survives.
        # Non-blank literals keep their unquoted representation —
        # the selector-dict shape is pinned by
        # tests/regression/test_evaluate_space_literal_when.py.
        if token.type == TokenType.STRING_LITERAL and not value.strip():
            value = f"'{value}'"
        # A typed literal keeps its prefix (#331): ``WHEN X'00'`` is
        # one byte, not the two characters ``00``.
        if typed_literal_prefix(token):
            value = condition_token_text(token)
        text = (
            condition_token_text(token)
            if token.type == TokenType.STRING_LITERAL
            else value
        )
        return value, text

    def _flush_selector(
        self,
        selectors: list[dict[str, Any]],
        current_selector: list[str],
        current_types: list[TokenType],
        current_texts: list[str],
    ) -> int:
        """Build and append a buffered selector; return 1 if added else 0."""
        selector = self._build_selector(current_selector, current_types, current_texts)
        if selector:
            selectors.append(selector)
            return 1
        return 0

    def _stops_selector_scan(
        self, token: Any, token_val_upper: str, paren_depth: int
    ) -> bool:
        """True when *token* ends a WHEN selector list."""
        if token_val_upper in ("WHEN", "END-EVALUATE"):
            return True
        return (
            token.type not in LITERAL_TOKEN_TYPES
            and not is_parenthesized_name(token, paren_depth)
            and self._is_statement_keyword(token_val_upper)
        )

    def _parse_selectors(
        self, token_stream: ITokenStream
    ) -> tuple[list[Any], int, list[str]]:
        """Parse selector list for a WHEN clause, including validation issues."""
        selectors: list[dict[str, Any]] = []
        current_selector: list[str] = []
        current_types: list[TokenType] = []
        # The same tokens as written (string literals re-quoted), for a
        # Condition selector's ``text``.
        current_texts: list[str] = []
        issues: list[str] = []
        selector_count = 0
        expecting_selector = True
        saw_separator = False
        paren_depth = 0

        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token:
                break

            # WHEN / END-EVALUATE / ALSO only as words: ``WHEN "WHEN"`` is a
            # selector value (the lexer strips the literal's quotes).
            token_val_upper = keyword_upper(token)

            # Stop at WHEN, END-EVALUATE, or statement keywords (a literal
            # spelled like a verb -- ``WHEN "IF"`` -- is a selector value)
            if self._stops_selector_scan(token, token_val_upper, paren_depth):
                break

            # Handle ALSO separator (move to next selector)
            if token_val_upper == "ALSO":
                if expecting_selector:
                    issues.append("Consecutive ALSO keywords without selector")
                elif current_selector:
                    selector_count += self._flush_selector(
                        selectors, current_selector, current_types, current_texts
                    )
                    current_selector = []
                    current_types = []
                    current_texts = []
                expecting_selector = True
                saw_separator = True
                token_stream.consume()
                continue

            # A separator comma/semicolon is a space (#386): ``WHEN 1;``
            # selects ``1``, not ``1 ;``.
            if token.type != TokenType.NEWLINE and not is_bare_separator(
                token, paren_depth
            ):
                paren_depth = paren_depth_after(token, paren_depth)
                value, text = self._selector_token_pair(token)
                current_selector.append(value)
                current_types.append(token.type)
                current_texts.append(text)
                expecting_selector = False
                saw_separator = False
            token_stream.consume()

        # Save final selector if any
        if current_selector:
            selector_count += self._flush_selector(
                selectors, current_selector, current_types, current_texts
            )
        elif saw_separator:
            issues.append("Consecutive ALSO keywords without selector")

        for selector in selectors:
            is_range = selector.get("type") == "Range" or "end" in selector
            if is_range and not selector.get("end"):
                issues.append("THRU/THROUGH range is incomplete - missing end value")

        return selectors, selector_count, issues

    @staticmethod
    def _build_range_selector(
        kept: list[tuple[str, TokenType | None, str]],
        words: list[list[str]],
        condition_text: str,
        index: int,
    ) -> dict[str, Any]:
        """Build a Range (or negated range Condition) selector split at *index*."""
        negated = words[0] == ["NOT"] and index > 1
        first = 1 if negated else 0
        start_value = _selector_value(kept[first:index])
        end_value = _selector_value(kept[index + 1 :])
        if negated:
            # ``WHEN NOT 1 THRU 5`` selects everything *outside* the
            # range. As a plain Range it read as ``start="NOT 1"``,
            # which a consumer takes for the range itself -- the
            # opposite arm. A negated selector is a Condition, as
            # ``WHEN NOT 'Y'`` already is; the bounds stay readable.
            return {
                "type": "Condition",
                "text": condition_text,
                "negated": True,
                "start": start_value,
                "end": end_value,
            }
        range_selector: dict[str, Any] = {
            "type": "Range",
            "start": start_value,
            "end": end_value,
        }
        # The same additive marker a plain Literal carries: the
        # lexer strips the quotes, so ``'a' THRU 'c'`` and
        # ``A THRU C`` would otherwise read alike (#391).
        for key, bound in (
            ("start_quoted", kept[first:index]),
            ("end_quoted", kept[index + 1 :]),
        ):
            if (
                len(bound) == 1
                and bound[0][1] == TokenType.STRING_LITERAL
                and bound[0][2][:1] in ("'", '"')
            ):
                # Not for a typed bound (``X'00'``, #331): its value
                # already is its quoted source spelling.
                range_selector[key] = True
        return range_selector

    @staticmethod
    def _build_literal_selector(
        selector_text: str,
        pairs: list[tuple[str, TokenType | None]],
        types_known: bool,
        single_type: TokenType | None,
        texts: list[str],
    ) -> dict[str, Any]:
        """Build a Literal selector dict with its additive token-kind marker."""
        literal: dict[str, Any] = {"type": "Literal", "value": selector_text}
        if types_known and _is_expression_selector(pairs):
            # ``WHEN WS-N + 1`` / ``WHEN WS-B (1:2)``: a value only the
            # running program knows, not the literal text ``WS-N + 1`` (#333).
            literal["expression"] = True
        elif single_type == TokenType.IDENTIFIER:
            literal["identifier"] = True
        elif single_type == TokenType.FIGURATIVE_CONSTANT:
            literal["figurative"] = True
        elif single_type == TokenType.STRING_LITERAL:
            if texts[0][:1] in ("'", '"'):
                literal["quoted"] = True
            else:
                # A typed literal (#331): ``value`` is its source spelling,
                # prefix and quotes included (``X'00'``), since its content
                # alone (``00``) means something else -- so not ``quoted``,
                # which says ``value`` is the content with quotes stripped.
                literal["typed"] = True
        return literal

    def _build_selector(
        self,
        selector_tokens: list[str],
        token_types: list[TokenType] | None = None,
        token_texts: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Convert raw selector tokens into a selector dictionary.

        A plain value selector is always ``{"type": "Literal", "value": ...}``
        -- the lexer strips string quotes, so ``WHEN "AB"`` and ``WHEN WS-AB``
        were indistinguishable in the dict. When the selector is a single
        IDENTIFIER token the dict additionally carries ``"identifier": True``;
        a single FIGURATIVE_CONSTANT token (``WHEN SPACES``) carries
        ``"figurative": True`` and a single STRING_LITERAL (``WHEN 'SPACES'``)
        ``"quoted": True`` -- without them the two read as the same value.
        The ``type`` key deliberately stays ``"Literal"``: the constraint
        extractor (``analysis/constraints.py``) keys EVALUATE TRUE
        condition-name selectors on it, so an additive marker is the
        backward-compatible way to make the distinction visible.
        """
        types_known = bool(token_types) and len(token_types or ()) == len(
            selector_tokens
        )
        types: list[TokenType | None] = (
            list(token_types or ()) if types_known else [None] * len(selector_tokens)
        )
        texts: list[str] = (
            list(token_texts)
            if token_texts and len(token_texts) == len(selector_tokens)
            else list(selector_tokens)
        )
        kept = [
            (token, token_type, text)
            for token, token_type, text in zip(
                selector_tokens, types, texts, strict=True
            )
            if token and token.strip()
        ]
        if not kept:
            return None
        pairs = [(token, token_type) for token, token_type, _ in kept]
        # A Condition's text keeps string literals quoted: ``WHEN A = "B"``
        # stored as ``A = B`` read the literal as the data name ``B``.
        condition_text = join_operand([text for _, _, text in kept])
        single_type = (
            token_types[0]
            if token_types and len(token_types) == len(selector_tokens) == 1
            else None
        )

        # Keywords and operators are recognized only as *words*: the lexer
        # strips a string literal's quotes, so WHEN "ANY" / "THRU" / "AND"
        # / "<" -- a COBOL tokenizer's operator table -- would otherwise
        # read as a wildcard, a broken range (a spurious error) or a
        # condition. A STRING_LITERAL token is always a value.
        words = [
            [] if token_type == TokenType.STRING_LITERAL else token.upper().split()
            for token, token_type in pairs
        ]
        flat_words = [word for token_words in words for word in token_words]

        if len(pairs) == 1 and words[0] == ["ANY"]:
            return {"type": "Any"}

        for index, token_words in enumerate(words):
            if token_words[:1] in (["THRU"], ["THROUGH"]):
                return self._build_range_selector(kept, words, condition_text, index)

        if _is_condition_phrase(flat_words):
            selector: dict[str, Any] = {"type": "Condition", "text": condition_text}
            # The tokens as written (literals re-quoted), taken back out by
            # `parse` to build the condition's structural tree: the text
            # alone cannot be re-split safely (a quoted literal may hold a
            # blank or an operator word).
            selector[_TOKENS_KEY] = [text for _, _, text in kept]
            if _has_logical_or(flat_words):
                selector["operator"] = "OR"
            elif "AND" in flat_words:
                selector["operator"] = "AND"
            return selector

        return self._build_literal_selector(
            _selector_value(kept), pairs, types_known, single_type, texts
        )

    def _skip_clause_statements(
        self, token_stream: ITokenStream
    ) -> tuple[list[Any] | None, bool]:
        """Parse statements within a WHEN clause, building nested AST nodes.

        Returns ``(statements, period_terminated)`` where:
        - ``statements``: list of parsed nested statement nodes, or ``None`` if
          empty.
        - ``period_terminated``: ``True`` when the EVALUATE was closed by a
          period rather than ``END-EVALUATE`` — valid IBM COBOL / NIST-85 style.

        Period-termination is detected by checkpointing ``token_stream._pos``
        before and after each nested parse: if any PERIOD token appears in the
        consumed range, the EVALUATE scope has ended.  This lets us both build
        AST nodes for nested statements *and* detect period-termination, even
        when statement parsers consume the period internally (e.g. via
        parse_size_error_clauses).
        """
        period_terminated = False
        statements = []

        while not token_stream.is_empty():
            skip_statement_separators(token_stream)
            token = token_stream.peek()
            if not token:
                break

            token_val_upper = token.value.upper() if token.value else ""

            if token_val_upper in ("WHEN", "END-EVALUATE"):
                break

            if keyword_upper(token) in SCOPE_TERMINATORS:
                # Another statement's terminator (END-PERFORM of an
                # enclosing inline PERFORM, ...) ends that statement and the
                # EVALUATE nested in it (CORPUS-C12); it is left for its
                # owner to consume.
                period_terminated = True
                break

            if token.type == TokenType.PERIOD:
                # Period still visible — EVALUATE closed here.
                token_stream.consume()
                period_terminated = True
                break

            if ends_at_paragraph_header(token_stream):
                # The next paragraph's header after a missing period: the
                # EVALUATE ends here, as it would at that period.
                period_terminated = True
                break

            # Snapshot the stream position so we can inspect which tokens were
            # consumed by the nested parser (including any trailing PERIOD).
            pos_before = getattr(token_stream, "_pos", None)
            tokens_list = getattr(token_stream, "_tokens", None)

            nested = try_parse_nested_statement(token_stream)
            if nested is not None:
                statements.append(nested)
                # Check whether the nested parser consumed a PERIOD as its own
                # trailing terminator (IBM-style period-terminated EVALUATE
                # where the scope ends mid-WHEN body, e.g. a statement parser
                # that consumes its own trailing period internally via
                # parse_size_error_clauses). Only the LAST meaningful
                # (non-NEWLINE) token consumed counts -- not "any" PERIOD in
                # the whole range: an EXEC SQL/CICS/DLI statement's embedded
                # text can legally contain periods that are not COBOL
                # statement terminators at all (e.g. a schema-qualified SQL
                # table name like "BANK.GL_ACCOUNT"), and treating one of
                # those as ending the EVALUATE misparses everything after it
                # in the WHEN clause as trailing top-level paragraph
                # statements instead of the clause's own body.
                if pos_before is not None and tokens_list is not None:
                    pos_after = getattr(token_stream, "_pos", 0)
                    last_meaningful = next(
                        (
                            t
                            for t in reversed(tokens_list[pos_before:pos_after])
                            if t.type != TokenType.NEWLINE
                        ),
                        None,
                    )
                    if (
                        last_meaningful is not None
                        and last_meaningful.type == TokenType.PERIOD
                    ):
                        period_terminated = True
                        break
            else:
                # No parser matched (NEWLINE, unrecognised token, or partial-
                # parse failure). Consume one token only if position did not
                # advance — partial failures may have already moved the cursor.
                pos_after = getattr(token_stream, "_pos", None)
                if pos_before is not None and pos_after == pos_before:
                    token_stream.consume()

        return statements if statements else None, period_terminated

    @staticmethod
    def _at_stacked_when(token_stream: ITokenStream, when_line: int) -> bool:
        """True when the next phrase is another (non-OTHER) WHEN.

        Called right after a WHEN's selectors: nothing but layout between
        them and the next WHEN means the two phrases share one body (a
        stacked WHEN). WHEN OTHER cannot be stacked onto. Text removed before
        lexing (an unexpanded COPY) on the lines from this WHEN to the next
        is a body that never reached the AST, not a stack.
        """
        skip_statement_separators(token_stream)
        token = token_stream.peek()
        if token is None or not token.value or token.value.upper() != "WHEN":
            return False
        next_line = token.location.line if token.location else when_line
        omitted = getattr(token_stream, "omitted_source_lines", ())
        if any(first <= next_line and last >= when_line for first, last in omitted):
            return False
        offset = 1
        while True:
            following = token_stream.peek(offset)
            if following is None or following.type != TokenType.NEWLINE:
                break
            offset += 1
        return not (
            following is not None
            and following.value
            and following.value.upper() == "OTHER"
        )

    @staticmethod
    def _is_statement_keyword(word: str) -> bool:
        """Check if word is a known statement keyword."""
        return word.upper() in STATEMENT_KEYWORDS
