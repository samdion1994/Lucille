"""Procedure Division parser for COBOL programs.

This module implements parsing of the Procedure Division which contains:
- Paragraphs and sections: Named executable units
- Statements: Program logic and control flow

Uses StatementParserRegistry for pluggable statement parsing and dispatch.

The :class:`ProcedureDivisionParser` owns the paragraph/section dispatch loop
and the AST node creation. The supporting concerns are delegated to focused
collaborator modules:

- :mod:`~.procedure_registry` — builds the shared
  :class:`StatementParserRegistry` with every statement parser
- :mod:`~.procedure_boundaries` — paragraph/section/statement boundary
  lookahead predicates
- :mod:`~.procedure_recovery` — :class:`StatementRecoveryHandler`:
  unsupported-statement warnings, error recording (FAIL_FAST/COLLECT_ALL),
  and stream resynchronization
"""

import dataclasses
import logging
from collections.abc import Callable
from typing import Any

from lucille.cobol._errors import ParseError
from lucille.cobol.frontend.interfaces import ITokenStream, ParseContext
from lucille.cobol.frontend.registry import StatementParserRegistry
from lucille.cobol.lexer import TokenType
from lucille.cobol.models.ast_base import ASTNode, SourceLocation
from lucille.cobol.models.data_references import DataReferenceIndexBuilder
from lucille.cobol.models.program import CobolDivision, CobolParagraph, CobolSection
from lucille.cobol.parsers.statements._utils import (
    STATEMENT_TOKEN_TYPES,
    UNRESERVED_KEYWORD_TYPES,
    mark_top_level_statement,
    peek_past_noise,
    record_parsed_statement,
    skip_statement_separators,
    skip_whitespace,
)

from .base import BaseDivisionParser
from .procedure_boundaries import (
    is_header_missing_period,
    is_leftover_word,
    is_not_a_header,
    is_paragraph_or_section_start,
    is_section_marker,
    is_statement_keyword,
)
from .procedure_recovery import (
    STRAY_MARKERS,
    UNSUPPORTED_VERBS,
    StatementRecoveryHandler,
)
from .procedure_registry import create_statement_registry

logger = logging.getLogger(__name__)

#: The words of :data:`UNRESERVED_KEYWORD_TYPES` (``GOTO``): only a program
#: that declares one of them needs ``_retype_declared_keywords``.
_UNRESERVED_WORDS = frozenset(t.name for t in UNRESERVED_KEYWORD_TYPES)


#: The word after ``END`` that closes an object-oriented unit (IBM Enterprise
#: COBOL ``END METHOD`` / ``END FACTORY`` / ``END OBJECT`` / ``END CLASS``).
_OO_UNIT_END_WORDS: frozenset[str] = frozenset({"METHOD", "FACTORY", "OBJECT", "CLASS"})


class ProcedureDivisionParser(BaseDivisionParser):
    """Parser for COBOL Procedure Division with registry-based statement parsing.

    Handles paragraphs, sections, and program logic statements using the
    StatementParserRegistry for pluggable statement type recognition and parsing.

    Supports PERFORM, IF, EVALUATE, MOVE, DISPLAY, arithmetic statements, and others.
    """

    division_name: str | None = "PROCEDURE"
    division_keywords: tuple[str, ...] = ()

    # Class-level cache for the shared statement registry. The set of
    # statement parsers is identical for every ProcedureDivisionParser
    # instance and the parsers themselves are stateless, so a single
    # registry can be reused across parses -- letting the registry's
    # dispatch cache warm up across batches instead of starting empty
    # for every program.
    _SHARED_REGISTRY: StatementParserRegistry | None = None

    # Kept as class-level aliases for discoverability/introspection; the
    # authoritative sets live in procedure_recovery.py.
    _STRAY_MARKERS: frozenset[str] = STRAY_MARKERS
    _UNSUPPORTED_VERBS: frozenset[str] = UNSUPPORTED_VERBS

    def __init__(self, host: Any = None) -> None:
        """Initialize Procedure Division parser with statement registry.

        Args:
            host: Parent parser (CobolParser) for creating ParseContext
        """
        super().__init__()
        self.host = host
        self._data_reference_builder: DataReferenceIndexBuilder | None = None
        if ProcedureDivisionParser._SHARED_REGISTRY is None:
            ProcedureDivisionParser._SHARED_REGISTRY = self._create_statement_registry()
        self._statement_registry = ProcedureDivisionParser._SHARED_REGISTRY
        self._recovery = StatementRecoveryHandler(self)

    def set_host(self, host: Any) -> None:
        """Set the host parser after initialization.

        Args:
            host: Parent parser (CobolParser) for creating ParseContext
        """
        self.host = host

    def _collect_condition_names(self) -> frozenset[str]:
        """Upper-cased level-88 condition-names of the DATA DIVISION, so the
        condition builder keeps the CONDITION_NAME reading for them and
        expands any other declared data name in an abbreviated combined
        relation (#562). Best-effort, like :meth:`_collect_known_data_names`.
        """
        program = getattr(self.host, "current_program", None)
        data_division = getattr(program, "data_division", None) if program else None
        if data_division is None:
            return frozenset()
        return frozenset(
            item.name.upper()
            for item in data_division.find_all_by_type("ConditionNameItem")
            if getattr(item, "name", None)
        )

    def _collect_known_data_names(self) -> frozenset[str]:
        """Upper-cased DATA DIVISION item names, for H9's paragraph-boundary
        disambiguation (see ``looks_like_paragraph_boundary`` in
        ``parsers/statements/_utils.py``). Best-effort: a name declared only
        via an unexpanded COPY member won't be here, since ``parse_cobol()``
        doesn't expand copybooks -- callers that need full coverage should
        parse with copybook expansion enabled.
        """
        program = getattr(self.host, "current_program", None)
        data_division = getattr(program, "data_division", None) if program else None
        if data_division is None:
            return frozenset()
        names = set()
        for item in data_division.find_all_by_type("CobolDataItem"):
            name = getattr(item, "name", None)
            if name:
                names.add(name.upper())
        return frozenset(names)

    def _collect_known_file_names(self) -> frozenset[str]:
        """Upper-cased file names of the ENVIRONMENT DIVISION's ``SELECT``
        entries, for H9's paragraph-boundary disambiguation: a file name
        alone on the last line of a sentence (``SORT ... GIVING`` / ``F1.``)
        is an operand, not a paragraph header -- free format has no Area A
        to tell the two apart (GEN-C1). Best-effort, like
        :meth:`_collect_known_data_names`.
        """
        program = getattr(self.host, "current_program", None)
        environment = (
            getattr(program, "environment_division", None) if program else None
        )
        if environment is None:
            return frozenset()
        return frozenset(
            select.file_name.upper()
            for select in environment.find_all_by_type("SelectStatement")
            if getattr(select, "file_name", None)
        )

    def _retype_declared_keywords(self, token_stream: ITokenStream) -> None:
        """Read an unreserved keyword the program declares as a data or
        condition name (``77 GOTO PIC X``) as an IDENTIFIER from here on, so
        ``MOVE "N" TO GOTO`` keeps its target (CORPUS-C2). An undeclared
        GOTO keeps its keyword type and stays a statement boundary."""
        declared = self._known_data_names | self._condition_names
        tokens = getattr(token_stream, "_tokens", None)
        start = getattr(token_stream, "_pos", 0)
        # Nothing to retype unless one of those keywords is declared: the
        # walk to the end of the stream ran once per program unit, so a
        # file of N stacked programs cost N squared (#197).
        if not declared & _UNRESERVED_WORDS or not isinstance(tokens, list):
            return
        for i in range(start, len(tokens)):
            token = tokens[i]
            if (
                token.type in UNRESERVED_KEYWORD_TYPES
                and (token.value or "").upper() in declared
            ):
                tokens[i] = dataclasses.replace(token, type=TokenType.IDENTIFIER)

    def _create_statement_registry(self) -> StatementParserRegistry:
        """Create and populate statement registry with all available parsers.

        Delegates to :func:`~.procedure_registry.create_statement_registry`,
        which registers every statement parser in priority order.

        Returns:
            StatementParserRegistry with all statement parsers registered
        """
        return create_statement_registry()

    def parse_division(self, token_stream: ITokenStream) -> dict[str, Any]:
        """Parse Procedure Division content using registry-based statement parsing.

        Parses paragraphs and sections containing executable statements.
        Each paragraph contains statements parsed using the StatementParserRegistry.

        Structure:
        - Paragraphs with or without sections
        - Each paragraph contains statements terminated by periods

        Args:
            token_stream: Token stream positioned after division header

        Returns:
            Dictionary containing parsed paragraphs, sections, and statements
        """
        state = _ProcedureState()

        # H9 paragraph-boundary disambiguation: computed once per division
        # parse and threaded to statement parsers via ParseContext.
        self._known_data_names = self._collect_known_data_names()
        self._condition_names = self._collect_condition_names()
        self._known_file_names = self._collect_known_file_names()
        self._retype_declared_keywords(token_stream)

        # Skip initial whitespace and comments
        skip_whitespace(token_stream)

        # Parse paragraphs and sections until EOF
        while not token_stream.is_empty():
            # Skip whitespace/comments (and stray ``,``/``;`` separators)
            # at start of each iteration
            skip_statement_separators(token_stream)

            token = token_stream.peek(0)
            # The EOF sentinel token has an empty value, which isn't in the
            # keyword-exclusion tuple below, so without this check it falls
            # through to the "unknown token -> paragraph name" branch and
            # manufactures a spurious empty-named, zero-statement trailing
            # paragraph on every program.
            if not token or token.type == TokenType.EOF:
                break

            # A bare period ends a sentence, exactly as in
            # ``_parse_paragraph_statements``. Statements before the first
            # paragraph header (an implicit paragraph, or the start of a
            # SECTION) are dispatched one at a time from this loop, and the
            # EXEC / EVALUATE / CALL parsers leave the period after their
            # scope terminator (``END-EXEC.``) in the stream; it then fell
            # through to the paragraph-name branch and opened a phantom
            # paragraph named ``.`` holding the rest of the code (#503).
            if token.type == TokenType.PERIOD or token.value == ".":
                token_stream.consume()
                continue

            token_value = token.value.upper() if token.value else ""
            if token.type == TokenType.IDENTIFICATION_DIVISION:
                # ``ID DIVISION`` opening a contained program (CORPUS-C9).
                token_value = "IDENTIFICATION"

            if self._ends_procedure_unit(token_stream, token_value):
                break
            if self._take_declaratives_marker(token_stream, token_value, state):
                continue
            # Skip stray control markers so following statements can be recovered.
            if token_value in ("ELSE", "WHEN", "END-IF", "END-PERFORM", "END-EVALUATE"):
                token_stream.consume()
                continue

            if self._is_section_marker(token_stream):
                self._open_section(token_stream, token, token_value, state)
            elif (
                self._is_statement_keyword(token_value)
                or token.type in STATEMENT_TOKEN_TYPES
            ):
                # This is a statement keyword without an explicit paragraph
                # (by value, or by token type: the legacy verbs EXAMINE,
                # NOTE, ... are only typed, see ``STATEMENT_KEYWORDS``)
                self._parse_loose_statement(token_stream, token, state)
            elif token_value not in _NOT_PARAGRAPH_NAMES:
                if self._drop_leftover_word(token_stream):
                    continue
                self._parse_named_paragraph(token_stream, token, token_value, state)
            else:
                token_stream.consume()

        return state.result()

    def _ends_procedure_unit(
        self, token_stream: ITokenStream, token_value: str
    ) -> bool:
        """True when *token_value* ends this PROCEDURE DIVISION's unit."""
        # Check for next division start or END PROGRAM/DIVISION
        # Handle both bare keywords and composite tokens (e.g. "DATA DIVISION")
        if token_value in _STOP_DIVISIONS or token_value in _STOP_DIVISION_HEADERS:
            return True
        # A METHOD-ID / CLASS-ID header ends the (usually empty)
        # PROCEDURE DIVISION of a FACTORY / OBJECT paragraph and starts
        # the next unit; the program-level parser takes over from here.
        # A FUNCTION-ID with no IDENTIFICATION DIVISION header in front
        # starts the next unit the same way. So does a header-less
        # PROGRAM-ID (a nested or stacked program with no IDENTIFICATION
        # DIVISION header): reading it as a paragraph swallowed that
        # program's divisions into this one.
        if token_value in ("METHOD-ID", "CLASS-ID", "FUNCTION-ID", "PROGRAM-ID"):
            return True
        # END PROGRAM / END DIVISION (unit ends) and the object-oriented
        # unit ends END METHOD / END FACTORY / END OBJECT / END CLASS.
        if token_value != "END":
            return False
        next_value = _word_after(token_stream)
        return next_value in ("PROGRAM", "FUNCTION", "DIVISION") or (
            next_value in _OO_UNIT_END_WORDS
        )

    def _take_declaratives_marker(
        self, token_stream: ITokenStream, token_value: str, state: "_ProcedureState"
    ) -> bool:
        """Consume ``DECLARATIVES.`` or ``END DECLARATIVES.`` at the cursor."""
        # ``DECLARATIVES.`` opens the declaratives span; the marker is
        # not a paragraph (previously it produced one named
        # DECLARATIVES, and ``END DECLARATIVES.`` a second one).
        if token_value == "DECLARATIVES" and self._next_is_period(token_stream):
            token_stream.consume()  # DECLARATIVES
            token_stream.consume()  # .
            state.in_declaratives = True
            state.current_section = None
            return True
        if token_value == "END" and _word_after(token_stream) == "DECLARATIVES":
            token_stream.consume()  # END
            skip_whitespace(token_stream)
            token_stream.consume()  # DECLARATIVES
            if self._next_is_period(token_stream, offset=0):
                token_stream.consume()  # .
            state.in_declaratives = False
            state.current_section = None
            return True
        return False

    def _open_section(
        self,
        token_stream: ITokenStream,
        token: Any,
        section_name: str,
        state: "_ProcedureState",
    ) -> None:
        """Consume a ``name SECTION [segment] .`` header and make it current."""
        section_location = _location_of(token)
        token_stream.consume()  # consume section name

        # Skip to SECTION keyword
        _ps = token_stream.peek(0)
        while (
            not token_stream.is_empty()
            and _ps
            and _ps.value
            and _ps.value.upper() != "SECTION"
        ):
            token_stream.consume()
            _ps = token_stream.peek(0)

        if not token_stream.is_empty():
            token_stream.consume()  # consume SECTION

        # ``S1 SECTION 50.``: a COBOL-85 segment-number (priority).
        # It was left in the stream and became a paragraph named
        # ``50`` (NIST SG101A).
        _seg = token_stream.peek(0)
        if (
            _seg is not None
            and _seg.type in (TokenType.LEVEL_NUMBER, TokenType.NUMERIC_LITERAL)
            and (_seg.value or "").isdigit()
            and self._next_is_period(token_stream, offset=1)
        ):
            token_stream.consume()

        _pp = token_stream.peek(0)
        if not token_stream.is_empty() and _pp and _pp.value == ".":
            token_stream.consume()  # consume period

        if section_name in state.sections:
            # Invalid COBOL, but the second header used to replace
            # the first section silently, losing its statements.
            # Keep both bodies under the one name and say so.
            current_section = state.sections[section_name]
            state.current_section = current_section
            self._warn_duplicate_section(
                section_name, current_section["location"], section_location
            )
            current_section.setdefault("duplicate_lines", []).append(
                getattr(section_location, "line", None)
            )
            return
        section_dict = {
            "type": "section",
            "name": section_name,
            "location": section_location,
            "paragraphs": [],
            "declarative": state.in_declaratives,
        }
        state.section_order.append(section_name)
        state.sections[section_name] = section_dict
        state.current_section = section_dict

    def _parse_loose_statement(
        self, token_stream: ITokenStream, token: Any, state: "_ProcedureState"
    ) -> None:
        """Parse one statement that has no paragraph header of its own."""
        active = state.active_paragraphs()
        # Create implicit paragraph if needed (only if no paragraphs or last is named)
        if not active or not active[-1].get("_is_implicit_paragraph"):
            active.append(
                {
                    "type": "paragraph",
                    "name": "",  # Implicit paragraph has empty name
                    "location": _location_of(token),
                    "statements": [],
                    "_is_implicit_paragraph": True,
                }
            )

        parser = self._statement_registry.find_parser(token_stream)
        if not parser:
            # No parser found, skip the statement — but tell the
            # caller about it so the drop is not silent.
            logger.debug(
                "No statement parser matched %s=%r; skipping",
                token.type.name,
                token.value,
            )
            self._warn_unsupported_statement(token)
            self._skip_to_next_statement(token_stream)
            return
        logger.debug("Dispatch %s -> %s", token.value, type(parser).__name__)
        self._attach_context(token_stream)
        mark_top_level_statement(token_stream)
        try:
            statement = parser.parse(token_stream)
            record_parsed_statement(token_stream, statement)
            active[-1]["statements"].append(
                {
                    "type": "statement",
                    "node_type": type(statement).__name__,
                    "statement": statement,
                }
            )
        except ParseError as e:
            self._handle_statement_error(e, token, token_stream)
        except Exception as e:
            self._handle_statement_error(
                self._wrap_unexpected(e, token), token, token_stream
            )

    def _parse_named_paragraph(
        self,
        token_stream: ITokenStream,
        token: Any,
        para_name: str,
        state: "_ProcedureState",
    ) -> None:
        """Parse a paragraph header and the statements up to the next one."""
        para_location = _location_of(token)
        token_stream.consume()  # consume paragraph name

        # Skip period after paragraph name if present
        _pn = token_stream.peek(0)
        if not token_stream.is_empty() and _pn and _pn.value == ".":
            token_stream.consume()

        # Parse statements in paragraph until next paragraph/section or EOF
        statements = self._parse_paragraph_statements(token_stream)
        state.active_paragraphs().append(
            {
                "type": "paragraph",
                "name": para_name,
                "location": para_location,
                "statements": statements,
                "_is_implicit_paragraph": False,
            }
        )

    def _parse_matched_statement(
        self,
        token_stream: ITokenStream,
        token: Any,
        parser: Any,
        statements: list[dict[str, Any]],
    ) -> None:
        """Invoke *parser* on *token_stream* and record its AST or error."""
        logger.debug("Dispatch %r -> %s", token.value, type(parser).__name__)
        self._attach_context(token_stream)
        mark_top_level_statement(token_stream)
        try:
            statement = parser.parse(token_stream)
            record_parsed_statement(token_stream, statement)
            statements.append(
                {
                    "type": "statement",
                    "node_type": type(statement).__name__,
                    "statement": statement,
                }
            )
        except ParseError as e:
            self._handle_statement_error(e, token, token_stream)
        except Exception as e:
            self._handle_statement_error(
                self._wrap_unexpected(e, token), token, token_stream
            )

    def _handle_unmatched_paragraph_token(
        self, token_stream: ITokenStream, token: Any
    ) -> None:
        """Handle a non-statement token inside a paragraph (period, missing-period header, or skip)."""
        if token.value == ".":
            # Period terminates statement - consume it and continue
            token_stream.consume()
            return
        if is_header_missing_period(
            token_stream,
            fixed_format=getattr(self.host, "source_is_fixed_format", False) is True,
            declared_names=self._declared_names(),
        ):
            self._report_header_missing_period(token)
            token_stream.consume()
            return
        # No parser found for this statement - skip it, but record a
        # warning so callers can tell content was dropped.
        logger.debug(
            "No statement parser matched %s=%r; skipping",
            token.type.name,
            token.value,
        )
        self._warn_unsupported_statement(token)
        self._skip_to_next_statement(token_stream)

    def _parse_paragraph_statements(
        self, token_stream: ITokenStream
    ) -> list[dict[str, Any]]:
        """Parse all statements within a paragraph until next paragraph/section.

        Uses StatementParserRegistry to dispatch to appropriate statement parser.
        Collects statements until encountering:
        - Next paragraph (identifier followed by period)
        - Next section (identifier followed by SECTION)
        - End of stream

        Args:
            token_stream: Token stream positioned at start of statements

        Returns:
            List of parsed statement dictionaries
        """
        statements: list[dict[str, Any]] = []

        while not token_stream.is_empty():
            # Skip whitespace/comments and the optional ``,``/``;``
            # separators COBOL allows between statements (``PERFORM A, GO
            # TO B.``) -- previously each one was reported as dropped
            # "unparsed tokens".
            skip_statement_separators(token_stream)

            if token_stream.is_empty():
                break

            token = token_stream.peek(0)
            if not token:
                break

            # Check for next paragraph or section. A word a statement parser
            # left behind (``STOP RUN 33.``) is dropped with a warning
            # instead: it is not a header, and the statements after it stay
            # in this paragraph.
            if self._is_paragraph_or_section_start(token_stream):
                if not self._drop_leftover_word(token_stream):
                    break
                continue

            # Check for division end marker
            if token.type == TokenType.IDENTIFICATION_DIVISION:
                break
            if token.value and token.value.upper() in (
                "END",
                "IDENTIFICATION",
                "ENVIRONMENT",
                "DATA",
            ):
                break

            logger.debug(
                "Looking for parser for token %s=%r",
                token.type.name,
                token.value,
            )

            # Try to find and use statement parser
            parser = self._statement_registry.find_parser(token_stream)
            if parser:
                self._parse_matched_statement(token_stream, token, parser, statements)
            else:
                self._handle_unmatched_paragraph_token(token_stream, token)

        return statements

    def _attach_context(self, token_stream: ITokenStream) -> None:
        """Attach the statement registry and a fresh ParseContext to the stream.

        Statement parsers retrieve this context via ``_utils.get_parse_context``
        to report recoverable errors. Recreating the context on each statement
        keeps recovery decisions tied to the host parser's current state.
        """
        if not hasattr(token_stream, "_registry"):
            token_stream._registry = self._statement_registry  # type: ignore[attr-defined]
        context = ParseContext(
            self.host,
            self._statement_registry,
            known_data_names=getattr(self, "_known_data_names", frozenset()),
            condition_names=getattr(self, "_condition_names", frozenset()),
            known_file_names=getattr(self, "_known_file_names", frozenset()),
            data_reference_recorder=self._data_reference_recorder(),
        )
        token_stream.context = context
        token_stream._context = context  # type: ignore[attr-defined]

    def _data_reference_recorder(self) -> Callable[[Any], None] | None:
        """Return the active unit's builder, initializing its transient index."""
        program = getattr(self.host, "current_program", None)
        if program is None:
            return None
        if (
            self._data_reference_builder is None
            or self._data_reference_builder.program is not program
        ):
            self._data_reference_builder = DataReferenceIndexBuilder(program)
            program.data_references = self._data_reference_builder.references
        return self._data_reference_builder.record_statement

    # ------------------------------------------------------------------
    # Delegating wrappers.
    #
    # Boundary detection lives in procedure_boundaries.py and the
    # warn/record/recover logic in procedure_recovery.py (see the module
    # docstring). These wrappers keep the historical method names on the
    # division parser itself.
    # ------------------------------------------------------------------

    def _declared_names(self) -> frozenset[str]:
        """Data, condition and file names the program declares."""
        names: frozenset[str] = frozenset()
        for attr in ("_known_data_names", "_condition_names", "_known_file_names"):
            names = names | getattr(self, attr, frozenset())
        return names

    def _report_header_missing_period(self, token: Any) -> None:
        """Record the error for a paragraph name written without its period."""
        host = getattr(self, "host", None)
        if host is None or not hasattr(host, "add_error"):
            return
        location = getattr(token, "location", None)
        host.add_error(
            ParseError(
                f"Paragraph name '{token.value}' has no period; a paragraph "
                "name must end with a period, so it is not a paragraph and "
                "the statements after it stay in the paragraph before it",
                line_number=getattr(location, "line", None),
                column=getattr(location, "column", None),
                location=location,
            )
        )

    def _warn_unsupported_statement(self, token: Any) -> None:
        """Warn about skipped content (delegates to StatementRecoveryHandler)."""
        self._recovery.warn_unsupported_statement(token)

    @staticmethod
    def _next_is_period(token_stream: ITokenStream, offset: int = 1) -> bool:
        """True when the token at *offset* is the separator period."""
        token = token_stream.peek(offset)
        return bool(token is not None and token.value == ".")

    def _is_paragraph_or_section_start(self, token_stream: ITokenStream) -> bool:
        """Check for a paragraph/section start (delegates to procedure_boundaries)."""
        return is_paragraph_or_section_start(token_stream)

    def _drop_leftover_word(self, token_stream: ITokenStream) -> bool:
        """Consume and warn about a word a statement parser left behind, or
        one that is not a header because more of the sentence follows it on
        its line.

        Returns False (consuming nothing) when the word at the cursor can
        be a paragraph header; see ``procedure_boundaries.is_leftover_word``.
        """
        nxt = token_stream.peek(1)
        if nxt is not None and (nxt.value or "").upper() == "SECTION":
            return False
        if is_not_a_header(token_stream):
            # Not a header: the rest of a sentence nobody parsed (``GIVING
            # 2.`` after ``GOBACK``) or an unsupported verb. One warning,
            # then resynchronize at the next statement, as for any
            # unsupported statement.
            self._warn_unsupported_statement(token_stream.peek(0))
            self._skip_to_next_statement(token_stream)
            return True
        fixed = getattr(self.host, "source_is_fixed_format", False) is True
        if not is_leftover_word(token_stream, fixed_format=fixed):
            return False
        self._warn_unsupported_statement(token_stream.peek(0))
        token_stream.consume()
        return True

    def _warn_duplicate_section(
        self, name: str, first: SourceLocation, again: SourceLocation
    ) -> None:
        """Warn that a section name is defined twice."""
        message = (
            f"Section '{name}' is defined again at line "
            f"{getattr(again, 'line', '?')} (first at line "
            f"{getattr(first, 'line', '?')}): section names must be unique; "
            "the paragraphs of both are kept in one section"
        )
        add_warning = getattr(self.host, "add_warning", None)
        if callable(add_warning):
            add_warning(message)

    def _is_section_marker(self, token_stream: ITokenStream) -> bool:
        """Check for a section marker (delegates to procedure_boundaries)."""
        return is_section_marker(token_stream)

    @staticmethod
    def _is_statement_keyword(word: str) -> bool:
        """Check for a statement keyword (delegates to procedure_boundaries)."""
        return is_statement_keyword(word)

    def _wrap_unexpected(self, exc: BaseException, token: Any) -> ParseError:
        """Wrap an unexpected exception (delegates to StatementRecoveryHandler)."""
        return self._recovery.wrap_unexpected(exc, token)

    def _handle_statement_error(
        self,
        error: ParseError,
        token: Any,
        token_stream: ITokenStream,
    ) -> None:
        """Record/recover a statement error (delegates to StatementRecoveryHandler)."""
        self._recovery.handle_statement_error(error, token, token_stream)

    def _skip_to_next_statement(self, token_stream: ITokenStream) -> None:
        """Resynchronize the stream (delegates to StatementRecoveryHandler)."""
        self._recovery.skip_to_next_statement(token_stream)

    def _create_ast_node(
        self,
        division_token: Any,
        division_content: dict[str, Any],
        start_location: SourceLocation,
    ) -> ASTNode:
        """Create AST node for Procedure Division.

        Creates a CobolDivision node with paragraphs and sections containing parsed statements.

        Args:
            division_token: The PROCEDURE token
            division_content: Parsed content from parse_division()
            start_location: Start location for the AST node

        Returns:
            CobolDivision AST node with procedure structure and statements
        """
        # Create division node
        division_node = CobolDivision("PROCEDURE", start_location)

        # Add top-level paragraphs (those not inside any section)
        for para_info in division_content.get("paragraphs", []):
            para = CobolParagraph(
                para_info.get("name", ""), para_info.get("location", start_location)
            )

            # Add statements to paragraph
            for stmt_info in para_info.get("statements", []):
                if stmt_info.get("statement"):
                    para.add_statement(stmt_info["statement"])

            division_node.add_paragraph(para)

        # Add sections in parse order, each with their paragraphs
        section_order = division_content.get("section_order", [])
        sections_data = division_content.get("sections", {})
        # Fall back to dict key order if section_order not present
        ordered_names = section_order if section_order else list(sections_data.keys())

        for section_name in ordered_names:
            section_info = sections_data.get(section_name, {})
            section_location = section_info.get("location", start_location)
            section = CobolSection(section_name, section_location)
            if section_info.get("declarative"):
                section.set_metadata("declarative", True)
            if section_info.get("duplicate_lines"):
                section.set_metadata(
                    "duplicate_header_lines", list(section_info["duplicate_lines"])
                )

            # Add paragraphs belonging to this section
            for para_info in section_info.get("paragraphs", []):
                para = CobolParagraph(
                    para_info.get("name", ""),
                    para_info.get("location", section_location),
                )
                for stmt_info in para_info.get("statements", []):
                    if stmt_info.get("statement"):
                        para.add_statement(stmt_info["statement"])
                section.add_paragraph(para)

            division_node.add_section(section)

        # Count all statements across top-level paragraphs and section paragraphs
        total_paragraphs = len(division_content.get("paragraphs", []))
        total_statements = sum(
            len(p.get("statements", [])) for p in division_content.get("paragraphs", [])
        )
        for sec_info in sections_data.values():
            sec_paras = sec_info.get("paragraphs", [])
            total_paragraphs += len(sec_paras)
            total_statements += sum(len(p.get("statements", [])) for p in sec_paras)

        # Store metadata
        division_node.metadata.update(
            {
                "paragraph_count": total_paragraphs,
                "section_count": len(sections_data),
                "statement_count": total_statements,
            }
        )

        return division_node


#: Division words that end the PROCEDURE DIVISION, bare or as a composite
#: ``"DATA DIVISION"`` token.
_STOP_DIVISIONS = ("IDENTIFICATION", "ENVIRONMENT", "DATA")
_STOP_DIVISION_HEADERS = tuple(f"{kw} DIVISION" for kw in _STOP_DIVISIONS)

#: Words never taken as a paragraph name.
_NOT_PARAGRAPH_NAMES = (
    "SECTION",
    "IDENTIFICATION",
    "ENVIRONMENT",
    "DATA",
    "END",
    "PROGRAM",
    "DIVISION",
)


def _location_of(token: Any) -> Any:
    return token.location if hasattr(token, "location") else SourceLocation(0, 0)


def _word_after(token_stream: ITokenStream) -> str:
    """The upper-cased word after the cursor's token.

    The second word may start the next line (``END`` alone on a line): a
    bare peek(1) saw the NEWLINE, so END DECLARATIVES never closed the span.
    """
    next_token, _ = peek_past_noise(token_stream, 1)
    return next_token.value.upper() if next_token and next_token.value else ""


def _clean_implicit(para_list: list[dict[str, Any]]) -> None:
    """Remove trailing empty implicit paragraphs."""
    while (
        para_list
        and para_list[-1].get("_is_implicit_paragraph")
        and not para_list[-1].get("statements")
    ):
        para_list.pop()


@dataclasses.dataclass
class _ProcedureState:
    """What ``parse_division`` keeps while it reads one PROCEDURE DIVISION."""

    paragraphs: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    sections: dict[str, Any] = dataclasses.field(default_factory=dict)
    #: Ordered list of section names for AST creation.
    section_order: list[str] = dataclasses.field(default_factory=list)
    #: The current section, so paragraphs are associated correctly.
    current_section: dict[str, Any] | None = None
    #: True between ``DECLARATIVES.`` and ``END DECLARATIVES.``: every
    #: section opened in that span is a declarative (USE) procedure the
    #: runtime invokes, not one the program's own control flow reaches.
    in_declaratives: bool = False

    def active_paragraphs(self) -> list[dict[str, Any]]:
        """The paragraph list new paragraphs go to: the section's, or the top's."""
        if self.current_section is not None:
            paras: list[dict[str, Any]] = self.current_section["paragraphs"]
            return paras
        return self.paragraphs

    def result(self) -> dict[str, Any]:
        _clean_implicit(self.paragraphs)
        for sec in self.sections.values():
            _clean_implicit(sec["paragraphs"])
        return {
            "paragraphs": self.paragraphs,
            "sections": self.sections,
            "section_order": self.section_order,
        }
