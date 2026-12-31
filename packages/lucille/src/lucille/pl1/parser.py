"""PL/1 parser implementation.

PL1Parser walks the token list once (``_walk_tokens``) and hands each CALL,
FETCH, %INCLUDE, ENTRY and PROCEDURE to its statement parser's
``parse_from_tokens``; the outcome is a ParseResult.

Tracks control-flow nesting (IF/THEN/ELSE, DO, SELECT/WHEN) so that
every extracted CALL and FETCH carries the context it appears in.
"""

import bisect
import copy
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TypeVar

from lucille.core.frontend import ParseResult as _FrontEndParseResult
from lucille.core.source_io import read_source

from ._margins import Margins, apply_margins, margins_notes
from ._preprocess import apply_preprocessor
from ._source_manager import extract_source_manager_includes
from .lexer import Lexer, Token, TokenType
from .models.ast_base import SourceLocation
from .models.program import PL1Program
from .models.statements.base import NestingContext
from .models.statements.call import CallStatement, FetchStatement
from .models.statements.misc import EntryStatement
from .parsers.statements._utils import collect_condition, parse_paren_items
from .parsers.statements.call_parser import KEYWORD_TYPES, CallStatementParser
from .parsers.statements.declare_scanner import (
    DECLARE_KEYWORDS,
    EntryDecl,
    scan_entry_aliases,
    scan_entry_declarations,
    scan_generic_members,
)
from .parsers.statements.entry_parser import EntryStatementParser
from .parsers.statements.fetch_parser import FetchStatementParser
from .parsers.statements.include_parser import IncludeStatementParser
from .parsers.statements.procedure_parser import ProcedureStatementParser
from .plugins.errors import ParseError
from .plugins.options import (
    ErrorRecoveryMode,
    MemoryConfiguration,
    ParseStatistics,
    SerializationConfig,
)

_T = TypeVar("_T")
#: PL/I has no reserved words: any keyword token may be an ENTRY/function name.
_NAME_TYPES = KEYWORD_TYPES | {TokenType.IDENTIFIER}


@dataclass
class ParseResult(_FrontEndParseResult[PL1Program]):
    """Result of parsing operation with AST and metadata (the shared
    :class:`lucille.core.frontend.ParseResult`)."""

    ast: PL1Program | None
    errors: list[ParseError]
    warnings: list[str]
    statistics: ParseStatistics
    #: The warnings (also in ``warnings``) that lose nothing: stray
    #: characters the walker skipped while reading every statement around
    #: them. The other warnings mean source text was not read as statements.
    notes: list[str] = field(default_factory=list)


class PL1Parser:
    """PL/1 parser orchestrator.

    ``_walk_tokens`` calls each statement parser's ``parse_from_tokens``
    directly. Supports error recovery modes and configuration options
    matching the COBOL parser architecture.
    """

    def __init__(
        self,
        *,
        keep_raw: bool = True,
        error_recovery: ErrorRecoveryMode = ErrorRecoveryMode.FAIL_FAST,
        memory_config: MemoryConfiguration | None = None,
        serialization_config: SerializationConfig | None = None,
        margins: Margins = "auto",
    ):
        self.keep_raw = keep_raw
        #: Source margins: ``(left, right)`` columns, ``None`` for the whole
        #: line, or ``"auto"`` (default) to apply the MARGINS option of the
        #: leading ``*PROCESS`` statements, else MARGINS(2,72) when the
        #: source looks sequence-numbered in columns 73-80.
        self.margins: Margins = margins
        self.error_recovery = _recovery_mode(error_recovery)
        #: The mode of the parse in progress: ``parse()``'s override, else
        #: ``error_recovery``. An override lasts for that one parse.
        self._mode = self.error_recovery
        self.memory_config = memory_config or MemoryConfiguration()
        self.serialization_config = serialization_config or SerializationConfig()

        # Parser state
        self.errors: list[ParseError] = []
        self.warnings: list[str] = []
        self.notes: list[str] = []
        #: What reading the file of the last :meth:`parse_file` warned (a
        #: lossy decode, EBCDIC records with no separators); they also lead
        #: that result's ``warnings``. :meth:`parse` clears them.
        self.source_warnings: list[str] = []
        self.statistics = ParseStatistics()
        self._error_limit_reached: bool = False
        self._unit_starts: set[int] = set()
        #: Whether the label name at a position is where a statement may
        #: begin (``_stray_may_follow``), valid while ``_unit_starts`` holds
        #: ``_label_starts_marks`` positions.
        self._label_starts: dict[int, bool] = {}
        self._label_starts_marks = 0

        # Statement parsers, called by _walk_tokens on the token list
        self._call_parser = CallStatementParser(keep_raw=keep_raw)
        self._fetch_parser = FetchStatementParser(keep_raw=keep_raw)
        self._include_parser = IncludeStatementParser(keep_raw=keep_raw)
        self._entry_parser = EntryStatementParser(keep_raw=keep_raw)
        self._procedure_parser = ProcedureStatementParser(keep_raw=keep_raw)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def parse(
        self,
        source: str,
        filename: str = "<string>",
        error_recovery: ErrorRecoveryMode | None = None,
    ) -> ParseResult:
        """Parse PL/1 source code into AST.

        Args:
            source: PL/1 source code
            filename: Source filename for error reporting
            error_recovery: Override error recovery mode

        Returns:
            ParseResult with AST and metadata
        """
        self._mode = (
            self.error_recovery
            if error_recovery is None
            else _recovery_mode(error_recovery)
        )

        self._reset_state()
        self.statistics.start_timing()

        # Count the source lines up front so a parse that fails in the
        # lexer still reports how much input it was given. Only "\n" ends a
        # line, as in the lexer: str.splitlines() would also split on form
        # feed, NEL and U+2028 and over-count.
        self.statistics.lines_processed = source.count("\n") + (
            1 if source and not source.endswith("\n") else 0
        )

        try:
            source, sm_includes = extract_source_manager_includes(
                source, self.margins, keep_raw=self.keep_raw
            )
            if self.margins == "auto":
                # Whether those columns hide statements is not known, so
                # these are notes, not partial-parse warnings (#501).
                for margins_note in margins_notes(source):
                    self.add_note(margins_note)
            source = apply_margins(source, self.margins)
            source = apply_preprocessor(source)
            lexer = Lexer(source, warn=False)
            tokens = lexer.tokenize()
            for problem in lexer.get_errors():
                self.add_warning(problem.message)
            self.statistics.tokens_processed = len(tokens)
            program = self._walk_tokens(tokens, source, filename)
            if sm_includes:
                program.includes = sorted(
                    program.includes + sm_includes,
                    key=lambda inc: (inc.location.line, inc.location.column),
                )
            self.statistics.end_timing()
            # Only \n ends a line for the lexer (str.splitlines also breaks
            # at \f, \v, NEL...), so this agrees with the tokens' lines.
            lines = source.count("\n")
            if source and not source.endswith("\n"):
                lines += 1
            self.statistics.lines_parsed = lines
            return self._create_result(program)
        except Exception as e:
            self.statistics.end_timing()
            self.add_error(
                ParseError(f"Parser error: {str(e)}", line_number=1, column=1)
            )
            return self._create_result(None)

    def parse_file(
        self,
        file_path: str | Path,
        error_recovery: ErrorRecoveryMode | None = None,
    ) -> ParseResult:
        """Parse a PL/1 source file.

        What reading the file warned (a lossy decode, EBCDIC records with no
        separators) comes first in the result's ``warnings`` and is kept in
        :attr:`source_warnings`.

        Args:
            file_path: Path to PL/1 source file
            error_recovery: Override error recovery mode

        Returns:
            ParseResult with AST and metadata
        """
        path = Path(file_path)
        source_warnings: list[str] = []
        try:
            source = read_source(path, warnings=source_warnings)
        except OSError as e:
            self._reset_state()
            self.add_error(ParseError(f"File error: {str(e)}", line_number=1, column=1))
            return self._create_result(None)
        result = self.parse(source, filename=path.name, error_recovery=error_recovery)
        self.source_warnings = source_warnings
        return add_source_warnings(result, source_warnings)

    # ------------------------------------------------------------------
    # Error management
    # ------------------------------------------------------------------

    def add_error(self, error: ParseError) -> None:
        """Add a parse error, respecting the configured max_error_count limit."""
        if self._error_limit_reached:
            return
        max_errors = self.memory_config.max_error_count
        if self.statistics.error_count >= max_errors:
            self._error_limit_reached = True
            self.errors.append(
                ParseError(
                    f"Error limit reached ({max_errors}); further errors suppressed",
                    line_number=getattr(error, "line_number", None),
                    column=getattr(error, "column", None),
                )
            )
            self.statistics.error_count += 1
            return
        self.errors.append(error)
        self.statistics.error_count += 1

    def add_warning(self, message: str) -> None:
        """Add a warning message."""
        self.warnings.append(message)
        self.statistics.warning_count += 1

    def add_note(self, message: str) -> None:
        """Add a warning that loses nothing (see ``ParseResult.notes``)."""
        self.add_warning(message)
        self.notes.append(message)

    def create_error(
        self, message: str, location: SourceLocation | None = None
    ) -> ParseError:
        """Create a ParseError from a source location."""
        if location and hasattr(location, "line") and hasattr(location, "column"):
            return ParseError(
                message,
                line_number=location.line,
                column=location.column,
                location=location,
            )
        return ParseError(message, line_number=1, column=1)

    def _reset_state(self) -> None:
        """Clear the errors, warnings and statistics of the previous parse."""
        self.statistics.reset()
        self.errors.clear()
        self.warnings.clear()
        self.notes.clear()
        self.source_warnings = []
        self._error_limit_reached = False

    def _create_result(self, ast: PL1Program | None) -> ParseResult:
        """Create parse result with current state.

        The result gets its own copies: a parser is reused across files, and
        the next parse must not rewrite an earlier result's statistics.
        """
        return ParseResult(
            ast=ast,
            errors=self.errors.copy(),
            warnings=self.warnings.copy(),
            statistics=self.statistics.copy(),
            notes=self.notes.copy(),
        )

    # ------------------------------------------------------------------
    # Token-stream walker with nesting context
    # ------------------------------------------------------------------

    def _walk_tokens(
        self, tokens: list[Token], source: str, file_name: str
    ) -> PL1Program:
        # Positions where an embedded statement begins although the token
        # before it is not a statement opener (``WHEN (1) CALL X;``,
        # ``ON ERROR CALL X;``).
        self._unit_starts = set()
        self._label_starts = {}
        self._label_starts_marks = 0
        walk = _TokenWalk(self, tokens, source, file_name)
        walk.run()
        self._resolve_calls(walk)
        return walk.program

    def _resolve_calls(self, walk: "_TokenWalk") -> None:
        """Run the passes after the walk over ``walk.program.calls``."""
        program = walk.program
        scopes = walk.scopes
        is_internal = walk.is_internal
        program.calls.extend(
            self._resolution_pass(
                "function references",
                lambda: self._function_references(
                    walk.tokens,
                    walk.entry_decls,
                    walk.checkpoints,
                    walk.declare_spans,
                    is_internal,
                    scopes,
                    walk.source,
                    walk.pp_proc_spans,
                    generics=walk.generics,
                ),
                [],
            )
        )
        program.calls.sort(key=lambda c: (c.location.line, c.location.column))

        program.calls = self._resolution_pass(
            "generic expansion",
            lambda: self._expand_generics(
                program.calls,
                walk.generics,
                scopes,
                entry_decls=walk.entry_decls,
                proc_decls=walk.proc_decls,
            ),
            program.calls,
        )

        # The classification and alias passes change the calls in place, so
        # a failure halfway restores the calls as they were before the pass.
        before = _snapshot_calls(program.calls, scopes)
        if not self._resolution_pass(
            "call classification",
            lambda: (
                self._classify_calls(program.calls, walk.entry_decls, scopes) or True
            ),
            False,
        ):
            program.calls = _restore_calls(before, scopes)

        # Filter out internal procedure calls
        program.calls = self._resolution_pass(
            "internal call filter",
            lambda: [
                c
                for c in program.calls
                if not is_internal(
                    c.target.upper(),
                    scopes.get(id(c), ()),
                    (c.location.line, c.location.column),
                )
            ],
            program.calls,
        )

        program.calls = self._resolution_pass(
            "entry variable candidates",
            lambda: self._entry_variable_candidates(
                program.calls, walk.entry_decls, walk.assignments, scopes, is_internal
            ),
            program.calls,
        )

        before = _snapshot_calls(program.calls, scopes)
        if not self._resolution_pass(
            "alias resolution",
            lambda: self._resolve_aliases(program, walk.entry_aliases, scopes) or True,
            False,
        ):
            program.calls = _restore_calls(before, scopes)

    def _recover_statement(self, tokens: list[Token], pos: int, exc: Exception) -> int:
        """Record *exc* for the statement at *pos* and return where to resume.

        COLLECT_ALL only: the walk resumes at the ``;`` that ends the
        statement (or at EOF), so one statement the walker cannot handle
        costs only that statement, and the ``;`` still closes an enclosing
        single-statement IF/ELSE. A failure on the ``;`` itself resumes
        after it.
        """
        pos = min(pos, len(tokens) - 1)
        tok = tokens[pos]
        self.add_error(
            ParseError(
                f"Parser error: {exc}; statement skipped",
                line_number=tok.line,
                column=tok.column,
            )
        )
        end = pos
        while end < len(tokens) and tokens[end].type not in (
            TokenType.SEMICOLON,
            TokenType.EOF,
        ):
            end += 1
        return end if end > pos else pos + 1

    def _resolution_pass(self, name: str, run: Callable[[], _T], fallback: _T) -> _T:
        """Run one pass that resolves the walked program.

        In COLLECT_ALL a failing pass is recorded and its input kept
        (*fallback*), so the rest of the AST survives; in FAIL_FAST the
        exception ends the parse as before.
        """
        try:
            return run()
        except Exception as exc:
            if self._mode is not ErrorRecoveryMode.COLLECT_ALL:
                raise
            self.add_error(ParseError(f"Parser error in {name}: {exc}; pass skipped"))
            return fallback

    @staticmethod
    def _classify_calls(
        calls: list[CallStatement],
        entry_decls: dict[str, list["_Decl"]],
        scopes: dict[int, tuple[int, ...]],
    ) -> None:
        """Mark CALLs of built-in subroutines and of entry variables.

        A name declared ``BUILTIN`` in a visible block, or one of IBM's
        built-in subroutines with no visible ENTRY declaration of its own, is
        a built-in (#42). A name declared ``ENTRY VARIABLE``, ``ENTRY
        BASED(...)``, or as an ENTRY parameter holds an entry and is none
        (#37).
        """
        for call in calls:
            if call.is_dynamic:
                continue
            decl = _visible_decl(
                entry_decls.get(call.target),
                scopes.get(id(call), ()),
                (call.location.line, call.location.column),
            )
            if decl is None or not (decl.entry or decl.builtin or decl.param):
                # No declaration, or a data item / parameter the DECLARE
                # scan records only for shadowing (#45).
                call.is_builtin = call.target in PLI_BUILTIN_SUBROUTINES
            elif decl.builtin:
                call.is_builtin = True
            elif decl.variable or decl.param:
                call.is_entry_variable = True
                call.is_dynamic = True

    @staticmethod
    def _entry_variable_candidates(
        calls: list[CallStatement],
        entry_decls: dict[str, list["_Decl"]],
        assignments: list[tuple[str, str, tuple[int, ...], tuple[int, int]]],
        scopes: dict[int, tuple[int, ...]],
        is_internal: Callable[[str, tuple[int, ...], tuple[int, int]], bool],
    ) -> list[CallStatement]:
        """Add, after each CALL of an entry variable, the entries it may hold.

        Those are the names of its ``INIT(...)`` and of the ``F = NAME;``
        assignments to the same declaration. Each candidate is a CALL with
        ``entry_variable`` naming the variable and ``is_dynamic`` set (which
        one runs is decided at run time); a name that is an internal procedure
        where it is written (the declaration or the assignment) is left out.
        """
        result: list[CallStatement] = []
        for call in calls:
            result.append(call)
            if not call.is_entry_variable or "." in call.target or "->" in call.target:
                continue
            at = (call.location.line, call.location.column)
            decl = _visible_decl_entry(
                entry_decls.get(call.target), scopes.get(id(call), ()), at
            )
            if decl is None:
                continue
            candidates = [(name, decl.chain, decl.at) for name in decl.value.init]
            for target, value, chain_, pos in assignments:
                if (
                    target == call.target
                    and _visible_decl_entry(entry_decls.get(target), chain_, pos)
                    is decl
                ):
                    candidates.append((value, chain_, pos))
            seen: set[str] = set()
            for name, where, pos in candidates:
                if name in seen or name == call.target or is_internal(name, where, pos):
                    continue
                seen.add(name)
                twin = _twin(call, target=name)
                twin.is_entry_variable = False
                twin.entry_variable = call.target
                scopes[id(twin)] = where
                result.append(twin)
        return result

    def _is_non_call_context(
        self,
        tokens: list[Token],
        k: int,
        entry_decls: dict[str, list["_Decl"]],
        chain_: tuple[int, ...],
        at: tuple[int, int],
        has_args: bool,
    ) -> bool:
        """True when the identifier at *k* sits in a non-invocation position."""
        length = len(tokens)
        prev = tokens[k - 1] if k else None
        nxt = tokens[k + 1] if k + 1 < length else None
        if tokens[k].type in KEYWORD_TYPES and self._starts_statement(tokens, k):
            return True
        if prev is not None and _is_non_call_prev(prev):
            return True
        if nxt is not None and self._is_non_call_next(tokens, k, nxt):
            return True
        if not has_args and self._is_entry_var_rhs(tokens, k, entry_decls, chain_, at):
            return True
        return False

    def _is_entry_var_rhs(
        self,
        tokens: list[Token],
        k: int,
        entry_decls: dict[str, list["_Decl"]],
        chain_: tuple[int, ...],
        at: tuple[int, int],
    ) -> bool:
        """True for ``FN = FOO;`` where ``FN`` is a simple, visible entry variable."""
        if not _is_simple_assignment_rhs(tokens, k) or not self._starts_statement(
            tokens, k - 2
        ):
            return False
        lhs_decl = _visible_decl(
            entry_decls.get(tokens[k - 2].value.upper()), chain_, at
        )
        return lhs_decl is not None and lhs_decl.entry and lhs_decl.variable

    def _is_non_call_next(self, tokens: list[Token], k: int, nxt: Token) -> bool:
        if nxt.type == TokenType.COLON:
            return True
        if nxt.type == TokenType.LPAREN:
            return self._starts_statement(tokens, k) and _is_assignment_target(
                tokens, k
            )
        if nxt.type != TokenType.UNKNOWN:
            return False
        if nxt.value == ".":
            return True
        if (
            nxt.value == "-"
            and k + 2 < len(tokens)
            and tokens[k + 2].type == TokenType.UNKNOWN
            and tokens[k + 2].value == ">"
            and tokens[k + 2].offset == nxt.offset + 1
        ):
            return True
        return nxt.value == "=" and self._starts_statement(tokens, k)

    @staticmethod
    def _is_visible_generic(
        decl_entry: "_Decl | None",
        gen_entry: "_Decl | None",
    ) -> bool:
        """True when *gen_entry* is visible and not shadowed by *decl_entry*."""
        if gen_entry is None:
            return False
        if decl_entry is None:
            return True
        if len(decl_entry.chain) != len(gen_entry.chain):
            return len(decl_entry.chain) < len(gen_entry.chain)
        return decl_entry.at == gen_entry.at

    @classmethod
    def _is_callable_reference(
        cls,
        name: str,
        entry_decls: dict[str, list["_Decl"]],
        generics: dict[str, list["_Decl"]] | None,
        chain_: tuple[int, ...],
        at: tuple[int, int],
        has_args: bool,
    ) -> bool:
        """True when *name* at *(chain_, at)* is a callable entry or GENERIC."""
        decl_entry = _visible_decl_entry(entry_decls.get(name), chain_, at)
        if decl_entry is not None:
            decl = decl_entry.value
            if decl.entry and not decl.builtin:
                return has_args if decl.variable else bool(has_args or decl.returns)
        if not has_args or not generics:
            return False
        gen_entry = _visible_decl_entry(generics.get(name), chain_, at)
        return cls._is_visible_generic(decl_entry, gen_entry)

    def _function_references(
        self,
        tokens: list[Token],
        entry_decls: dict[str, list["_Decl"]],
        checkpoints: list[tuple[int, tuple[int, ...], list[NestingContext]]],
        declare_spans: list[tuple[int, int]],
        is_internal: Any,
        scopes: dict[int, tuple[int, ...]],
        source: str,
        pp_proc_spans: list[tuple[int, int]] | None = None,
        *,
        generics: dict[str, list["_Decl"]] | None = None,
    ) -> list[CallStatement]:
        """Function references to declared entries and GENERICs (``X = Q(1)``, #36).

        A name declared ``ENTRY`` (not a builtin) in a visible block, that is
        not an internal procedure, used as ``NAME(...)`` -- or as ``NAME`` alone
        for an entry constant declared with ``RETURNS`` -- invokes it, as does a
        visible ``GENERIC`` name used as ``NAME(...)``. Each becomes a CALL-like
        statement with ``statement_type`` ``"FUNCTION"``. DECLARE, DEFINE
        STRUCTURE, EXEC SQL/CICS/DLI, preprocessor procedure bodies, CALL /
        FETCH / ATTACH / RELEASE / INCLUDE targets, labels, qualified names and
        entry-variable assignments are not references.
        """
        refs: list[CallStatement] = []
        if not entry_decls and not generics:
            return refs
        positions = [c[0] for c in checkpoints]
        spans = iter(_merged_excluded_spans(declare_spans, pp_proc_spans))
        span = next(spans, None)
        length = len(tokens)
        for k, tok in enumerate(tokens):
            while span is not None and span[1] < k:
                span = next(spans, None)
            if span is not None and span[0] <= k <= span[1]:
                continue
            if tok.type not in _NAME_TYPES:
                continue
            name = tok.value.upper()
            if name not in entry_decls and (not generics or name not in generics):
                continue
            cp = (
                checkpoints[bisect.bisect_right(positions, k) - 1]
                if positions
                else None
            )
            chain_ = cp[1] if cp else ()
            at = (tok.line, tok.column)
            decl_entry = _visible_decl_entry(entry_decls.get(name), chain_, at)
            args_pos = _call_args_pos(tokens, k, decl_entry)
            has_args = args_pos is not None
            if self._is_non_call_context(tokens, k, entry_decls, chain_, at, has_args):
                continue
            if not self._is_callable_reference(
                name, entry_decls, generics, chain_, at, has_args
            ) or is_internal(name, chain_, at):
                continue
            items, end = (
                parse_paren_items(tokens, args_pos)
                if args_pos is not None
                else ([], k + 1)
            )
            ref = CallStatement(
                SourceLocation(tok.line, tok.column),
                target=name,
                arguments=[text for text, _ in items],
                literal_arguments=[lit for _, lit in items],
                raw_statement=(
                    source[
                        tok.offset : tokens[end].offset if end < length else len(source)
                    ].strip()
                    if self.keep_raw
                    else ""
                ),
                nesting=list(cp[2]) if cp else [],
                statement_type="FUNCTION",
            )
            scopes[id(ref)] = chain_
            refs.append(ref)
        return refs

    @staticmethod
    def _visible_generic_members(
        name: str,
        generics: dict[str, list["_Decl"]],
        entry_decls: dict[str, list["_Decl"]] | None,
        proc_decls: dict[str, list["_Decl"]] | None,
        chain_: tuple[int, ...],
        at: tuple[int, int],
    ) -> list[str] | None:
        """Return visible GENERIC members for *name*, or None when shadowed."""
        gen_entry = _visible_decl_entry(generics.get(name), chain_, at)
        if gen_entry is None:
            return None
        if entry_decls is not None:
            decl_entry = _visible_decl_entry(entry_decls.get(name), chain_, at)
            if not PL1Parser._is_visible_generic(decl_entry, gen_entry):
                return None
        if proc_decls is not None:
            proc_entry = _visible_decl_entry(proc_decls.get(name), chain_, at)
            if proc_entry is not None and len(proc_entry.chain) >= len(gen_entry.chain):
                return None
        members: list[str] = gen_entry.value
        return members

    @staticmethod
    def _expand_generics(
        calls: list[CallStatement],
        generics: dict[str, list["_Decl"]],
        scopes: dict[int, tuple[int, ...]],
        *,
        entry_decls: dict[str, list["_Decl"]] | None = None,
        proc_decls: dict[str, list["_Decl"]] | None = None,
    ) -> list[CallStatement]:
        """Replace each CALL of a GENERIC name by one CALL per member.

        Which member the compiler picks depends on the argument types, which
        are not evaluated, so every member is reported as a candidate, with
        ``generic_name`` set to the name the source used.
        """
        expanded: list[CallStatement] = []
        for call in calls:
            members = None
            if not call.is_dynamic:
                members = PL1Parser._visible_generic_members(
                    call.target,
                    generics,
                    entry_decls,
                    proc_decls,
                    scopes.get(id(call), ()),
                    (call.location.line, call.location.column),
                )
            if not members:
                expanded.append(call)
                continue
            for member in members:
                twin = _twin(call, target=member)
                twin.generic_name = call.target
                scopes[id(twin)] = scopes.get(id(call), ())
                expanded.append(twin)
        return expanded

    @staticmethod
    def _resolve_aliases(
        program: PL1Program,
        entry_aliases: dict[str, list["_Decl"]],
        scopes: dict[int, tuple[int, ...]] | None = None,
    ) -> None:
        """Add a resolved twin after each CALL/FETCH of a local alias.

        A local entry name can stand for another program: ``DCL L ENTRY
        EXTERNAL('REALPGM')`` binds it at link time, ``FETCH L TITLE('DYNPGM')``
        at run time (and a later ``CALL L`` then runs DYNPGM). The statement as
        written keeps its local ``target`` and gains ``external_name``; a twin
        with ``target`` = the real program and ``local_name`` = the alias is
        inserted right after it. So ``dependencies`` reports both names and
        consumers keyed on the alias keep working.

        A ``DCL ... EXTERNAL`` alias is scoped like any declaration: a use
        sees the declarations of its own block and the blocks enclosing it
        (PROCEDURE / BEGIN), the innermost winning; a sibling procedure's
        declaration is not visible. Within one block the nearest declaration
        *before* the use wins, falling back to the first one after it (a PL/I
        declaration may follow its use).

        ``FETCH ... TITLE`` associations are made at run time and are not
        scoped. Each FETCH loads what its own statement names: its static
        ``TITLE('x')``, else (no TITLE, or ``TITLE(variable)``) the entry
        itself, never another FETCH's title (#47). A CALL runs what the
        nearest FETCH before it loaded; when that FETCH has no static title,
        the CALL resolves to nothing from titles. A CALL with no FETCH before
        it takes the first FETCH after it (#20).
        """
        scopes = scopes or {}
        # Every FETCH of an entry, with its static title or None.
        loads: dict[str, list[tuple[tuple[int, int], str | None]]] = {}
        for f in program.fetches:
            loads.setdefault(f.target, []).append(
                ((f.location.line, f.location.column), f.title)
            )
        for fetched in loads.values():
            fetched.sort(key=lambda load: load[0])

        def fetched_title(name: str, at: tuple[int, int]) -> str | None:
            """The static title of the FETCH a CALL of *name* at *at* runs."""
            fetched = loads.get(name)
            if not fetched:
                return None
            before = [title for pos, title in fetched if pos <= at]
            return before[-1] if before else fetched[0][1]

        def by_decl(stmt: CallStatement | FetchStatement) -> str | None:
            at = (stmt.location.line, stmt.location.column)
            return _visible_decl(  # type: ignore[no-any-return]
                entry_aliases.get(stmt.target), scopes.get(id(stmt), ()), at
            )

        def resolve(
            stmt: CallStatement | FetchStatement, own_title: str | None = None
        ) -> str | None:
            name = stmt.target
            if isinstance(stmt, FetchStatement):
                real = own_title or by_decl(stmt)
            else:
                # A FETCH with no static title loads the entry itself (or a
                # run-time TITLE): the CALL then resolves through a DECLARE
                # only, never through another FETCH's title.
                at = (stmt.location.line, stmt.location.column)
                real = fetched_title(name, at) or by_decl(stmt)
            return real if real and real != name else None

        calls: list[CallStatement] = []
        for call in program.calls:
            calls.append(call)
            real = (
                None if call.is_dynamic and not call.entry_variable else resolve(call)
            )
            if real:
                call.external_name = real
                twin = _twin(call, target=real)
                twin.external_name = None
                twin.local_name = call.target
                calls.append(twin)
        program.calls = calls

        fetches: list[FetchStatement] = []
        for fetch in program.fetches:
            fetches.append(fetch)
            real = resolve(fetch, fetch.title)
            if real:
                fetch.external_name = real
                fetches.append(
                    FetchStatement(
                        fetch.location,
                        target=real,
                        raw_statement=fetch.raw_statement,
                        nesting=list(fetch.nesting),
                        title=fetch.title,
                        local_name=fetch.target,
                    )
                )
        program.fetches = fetches

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _peek_next_meaningful(tokens: list[Token], pos: int) -> TokenType:
        """Return the TokenType of the next program token at *pos* (or EOF).

        Preprocessor statements (``%PAGE;``, ``%SKIP(2);``, ``%INCLUDE M;``)
        are passed over: one between an IF's THEN unit and its ELSE does not
        end the IF.
        """
        length = len(tokens)
        while pos < length:
            kind = tokens[pos].type
            if kind == TokenType.PERCENT:
                pos = PL1Parser._skip_preprocessor_statement(tokens, pos)
                continue
            if kind in (TokenType.INCLUDE, TokenType.COPY):
                while pos < length and tokens[pos].type != TokenType.SEMICOLON:
                    pos += 1
                pos += 1
                continue
            return kind
        return TokenType.EOF

    @staticmethod
    def _skip_preprocessor_if(tokens: list[Token], pos: int) -> int:
        """Advance past a ``%IF <cond> %THEN`` header, stopping before its body."""
        length = len(tokens)
        while pos < length:
            tok = tokens[pos]
            if tok.type in (TokenType.INCLUDE, TokenType.COPY):
                return pos
            if tok.type == TokenType.THEN or (
                tok.type == TokenType.PERCENT and tok.value.upper() == "%THEN"
            ):
                return pos + 1
            if tok.type == TokenType.SEMICOLON:
                return pos + 1
            pos += 1
        return pos

    @staticmethod
    def _after_pp_labels(tokens: list[Token], pos: int) -> int | None:
        """Return token index after ``%LABEL: [LABEL: ...]``, or None."""
        length = len(tokens)
        if pos + 1 >= length or tokens[pos + 1].type != TokenType.COLON:
            return None
        k = pos + 2
        while (
            k + 1 < length
            and (_is_name(tokens[k]) or tokens[k].type == TokenType.PERCENT)
            and tokens[k + 1].type == TokenType.COLON
        ):
            k += 2
        return k if k < length else None

    @staticmethod
    def _is_preprocessor_proc(tokens: list[Token], pos: int) -> bool:
        """True when *pos* starts ``%NAME: PROC ...`` or ``%PROC ...``."""
        directive = tokens[pos].value.upper()
        if directive in ("%PROC", "%PROCEDURE"):
            return not _is_assignment_target(tokens, pos)
        after = PL1Parser._after_pp_labels(tokens, pos)
        return (
            after is not None
            and tokens[after].type in (TokenType.PROC, TokenType.PROCEDURE)
            and not _is_assignment_target(tokens, after)
        )

    @staticmethod
    def _is_preprocessor_do(tokens: list[Token], pos: int) -> bool:
        """True when *pos* starts ``%DO`` or ``%LABEL: DO``."""
        if tokens[pos].value.upper() == "%DO":
            return not _is_assignment_target(tokens, pos)
        after = PL1Parser._after_pp_labels(tokens, pos)
        return (
            after is not None
            and tokens[after].type == TokenType.DO
            and not _is_assignment_target(tokens, after)
        )

    @staticmethod
    def _is_preprocessor_select(tokens: list[Token], pos: int) -> bool:
        """True when *pos* starts ``%SELECT`` or ``%LABEL: SELECT``."""
        if tokens[pos].value.upper() == "%SELECT":
            return not _is_assignment_target(tokens, pos)
        after = PL1Parser._after_pp_labels(tokens, pos)
        return (
            after is not None
            and tokens[after].type == TokenType.SELECT
            and not _is_assignment_target(tokens, after)
        )

    @staticmethod
    def _advance_past_semicolon(tokens: list[Token], pos: int) -> int:
        """Return the index right after the next ``;`` (or EOF)."""
        length = len(tokens)
        while pos < length:
            kind = tokens[pos].type
            pos += 1
            if kind == TokenType.SEMICOLON:
                break
        return pos

    @staticmethod
    def _skip_preprocessor_proc(
        tokens: list[Token],
        pos: int,
        skipped_spans: list[tuple[int, int]] | None = None,
    ) -> int:
        """Skip a preprocessor procedure from ``%NAME: PROC`` through its matching ``%END;``."""
        start = pos
        pos = PL1Parser._advance_past_semicolon(tokens, pos + 1)
        depth = 1
        length = len(tokens)
        while pos < length and depth > 0:
            if tokens[pos].type == TokenType.PERCENT:
                directive = tokens[pos].value.upper()
                if directive == "%END" and not _is_assignment_target(tokens, pos):
                    depth -= 1
                    pos = PL1Parser._advance_past_semicolon(tokens, pos + 1)
                    continue
                if (
                    PL1Parser._is_preprocessor_do(tokens, pos)
                    or PL1Parser._is_preprocessor_select(tokens, pos)
                    or PL1Parser._is_preprocessor_proc(tokens, pos)
                ):
                    depth += 1
                    pos = PL1Parser._advance_past_semicolon(tokens, pos + 1)
                    continue
            pos += 1
        if skipped_spans is not None:
            skipped_spans.append((start, pos))
        return pos

    @staticmethod
    def _skip_preprocessor_when(tokens: list[Token], pos: int) -> int:
        """Advance past ``(...)`` after ``%WHEN``, stopping before its controlled statement."""
        length = len(tokens)
        if pos >= length or tokens[pos].type != TokenType.LPAREN:
            return PL1Parser._advance_past_semicolon(tokens, pos)
        depth = 0
        while pos < length:
            kind = tokens[pos].type
            if kind == TokenType.LPAREN:
                depth += 1
            elif kind == TokenType.RPAREN:
                depth -= 1
                if depth == 0:
                    return pos + 1
            elif kind == TokenType.SEMICOLON:
                return pos + 1
            pos += 1
        return pos

    @staticmethod
    def _skip_preprocessor_statement(
        tokens: list[Token],
        pos: int,
        skipped_spans: list[tuple[int, int]] | None = None,
    ) -> int:
        """Return the position after the preprocessor statement at *pos*.

        For ``%IF cond %THEN <stmt>;``, ``%ELSE <stmt>;``, ``%WHEN (...) <stmt>;``,
        and ``%OTHERWISE <stmt>;``, stops right before the controlled PL/I
        statement (``CALL``, ``FETCH``, ``DCL``, ``%INCLUDE``, ``%DO``, etc.)
        so it is still parsed.
        For preprocessor procedures (``%NAME: PROC ... %END;``), skips the
        entire compile-time procedure body through its matching ``%END;``.
        Also stops early at a ``%INCLUDE`` / ``%COPY`` so the include is
        still recorded.
        """
        directive = tokens[pos].value.upper()
        if directive in ("%ELSE", "%THEN", "%OTHERWISE", "%OTHER"):
            return pos + 1
        if directive == "%IF":
            return PL1Parser._skip_preprocessor_if(tokens, pos + 1)
        if directive == "%WHEN":
            return PL1Parser._skip_preprocessor_when(tokens, pos + 1)
        if PL1Parser._is_preprocessor_proc(tokens, pos):
            return PL1Parser._skip_preprocessor_proc(tokens, pos, skipped_spans)
        pos += 1
        length = len(tokens)
        while pos < length:
            kind = tokens[pos].type
            if kind in (TokenType.INCLUDE, TokenType.COPY):
                return pos
            pos += 1
            if kind == TokenType.SEMICOLON:
                break
        return pos

    @staticmethod
    def _pp_else_follows(tokens: list[Token], pos: int) -> bool:
        """Return True when ``%ELSE`` follows *pos* (skipping ``%PAGE;`` etc.)."""
        length = len(tokens)
        while pos < length:
            tok = tokens[pos]
            if tok.type == TokenType.PERCENT:
                directive = tok.value.upper()
                if directive == "%ELSE":
                    return True
                if directive in ("%IF", "%THEN", "%DO", "%END"):
                    return False
                pos = PL1Parser._skip_preprocessor_statement(tokens, pos)
                continue
            if tok.type in (TokenType.INCLUDE, TokenType.COPY):
                pos = _statement_end(tokens, pos) + 1
                continue
            return False
        return False

    #: Tokens after which a new statement may begin. The lexer drops comments
    #: and whitespace, so ``tokens[pos - 1]`` is the previous *significant*
    #: token (but see ``_STRAY_AFTER``).
    _STATEMENT_OPENERS = frozenset(
        {
            TokenType.SEMICOLON,
            TokenType.THEN,
            TokenType.ELSE,
            TokenType.DO,
            TokenType.OTHERWISE,
        }
    )

    def _starts_statement(self, tokens: list[Token], pos: int) -> bool:
        """Return True when the token at *pos* could open a statement.

        Besides the position after a statement opener, that is the first
        token of an embedded statement the walker has marked: a SELECT arm's
        (``WHEN (1) CALL X;``) or an ON-unit's (``ON ERROR CALL X;``).
        """
        if pos == 0 or pos in self._unit_starts:
            return True
        prev_tok = tokens[pos - 1]
        if prev_tok.type in self._STATEMENT_OPENERS or _is_percent_opener(prev_tok):
            return True
        if prev_tok.type == TokenType.COLON:
            return self._is_label_colon(tokens, pos - 1)
        # Stray characters between statements (a ``?`` on a line of its own)
        # belong to neither, and must not hide the statement after them (#539).
        # Only the token after them looks back, so a long run (NUL padding)
        # costs one scan, not one per character.
        if tokens[pos].type == TokenType.UNKNOWN:
            return False
        prev = pos - 1
        while prev >= 0 and tokens[prev].type == TokenType.UNKNOWN:
            prev -= 1
        return self._stray_may_follow(tokens, prev)

    def _stray_may_follow(self, tokens: list[Token], prev: int) -> bool:
        """True when stray characters right after *prev* (-1 for the start
        of the file) sit where a statement may begin.

        That includes a label's colon (``L: ?``), not one between bounds
        (``A(L:-1)``): a label is a name where a statement may begin.
        """
        if prev < 0 or tokens[prev].type in _STRAY_AFTER:
            return True
        if tokens[prev].type == TokenType.COLON:
            return self._is_label_colon(tokens, prev)
        return False

    def _step_before_colon(self, tokens: list[Token], colon_pos: int) -> bool | int:
        """Step past a label, subscripted label, or condition prefix before ``:``."""
        name = colon_pos - 1
        if name < 0:
            return False
        if tokens[name].type == TokenType.RPAREN:
            lp = _matching_open_paren(tokens, name)
            if lp is None:
                return False
            step = self._label_step_back(tokens, lp)
            if step is not False:
                return step
            if lp > 0 and _is_name(tokens[lp - 1]):
                return self._label_step_back(tokens, lp - 1)
            return False
        if not _is_name(tokens[name]):
            return False
        return self._label_step_back(tokens, name)

    def _is_label_colon(self, tokens: list[Token], colon_pos: int) -> bool:
        """True when ``tokens[colon_pos]`` is ``:`` closing a label or condition
        prefix at a statement start (not array bounds or an SQL host variable)."""
        if len(self._unit_starts) != self._label_starts_marks:
            self._label_starts.clear()
            self._label_starts_marks = len(self._unit_starts)
        seen: list[int] = []
        cur = colon_pos
        while True:
            known = self._label_starts.get(cur)
            if known is not None:
                answer = known
                break
            seen.append(cur)
            step = self._step_before_colon(tokens, cur)
            if isinstance(step, bool):
                answer = step
                break
            cur = step
        for pos in seen:
            self._label_starts[pos] = answer
        return answer

    def _label_step_back(self, tokens: list[Token], prefix: int) -> bool | int:
        """Check whether *prefix* starts a statement, or return an earlier colon."""
        if prefix == 0 or prefix in self._unit_starts:
            return True
        before = tokens[prefix - 1]
        if before.type in self._STATEMENT_OPENERS or _is_percent_opener(before):
            return True
        if before.type == TokenType.COLON:
            return prefix - 1
        if before.type != TokenType.UNKNOWN:
            return False
        prev = prefix - 1
        while prev >= 0 and tokens[prev].type == TokenType.UNKNOWN:
            prev -= 1
        if prev < 0 or tokens[prev].type in _STRAY_AFTER:
            return True
        return prev if tokens[prev].type == TokenType.COLON else False


def _is_percent_opener(tok: Token) -> bool:
    return tok.type == TokenType.PERCENT and tok.value.upper() in (
        "%THEN",
        "%ELSE",
        "%OTHERWISE",
        "%OTHER",
    )


def _matching_open_paren(tokens: list[Token], rparen_pos: int) -> int | None:
    """Return index of ``(`` matching ``tokens[rparen_pos] == ')'`` within a statement."""
    depth = 0
    k = rparen_pos
    while k >= 0:
        kind = tokens[k].type
        if kind == TokenType.RPAREN:
            depth += 1
        elif kind == TokenType.LPAREN:
            depth -= 1
            if depth == 0:
                return k
        elif kind == TokenType.SEMICOLON:
            return None
        k -= 1
    return None


def _paren_group_end(tokens: list[Token], lparen_pos: int) -> int | None:
    """Return index right after ``)`` matching ``tokens[lparen_pos] == '('``."""
    depth = 0
    k = lparen_pos
    while k < len(tokens):
        kind = tokens[k].type
        if kind == TokenType.LPAREN:
            depth += 1
        elif kind == TokenType.RPAREN:
            depth -= 1
            if depth == 0:
                return k + 1
        elif kind in (TokenType.SEMICOLON, TokenType.EOF):
            return None
        k += 1
    return None


def _call_args_pos(
    tokens: list[Token], k: int, decl_entry: "_Decl | None"
) -> int | None:
    """Return index of the argument-list ``(`` for a call at *k*, or None.

    For a dimensioned entry variable (``DCL ARR(5) ENTRY``), one ``(...)``
    is a subscript (element read, not invocation); a function invocation
    requires a second ``(...)`` right after the subscript (``ARR(1)(X)``).
    """
    nxt_pos = k + 1
    if nxt_pos >= len(tokens) or tokens[nxt_pos].type != TokenType.LPAREN:
        return None
    if decl_entry is not None and decl_entry.value.dimensioned:
        after_sub = _paren_group_end(tokens, nxt_pos)
        if (
            after_sub is None
            or after_sub >= len(tokens)
            or tokens[after_sub].type != TokenType.LPAREN
        ):
            return None
        return after_sub
    return nxt_pos


#: Statement openers a stray character may follow (``_starts_statement``).
#: Not ``DO``, which may name a variable (``DO = -X;``), and ``:`` only after
#: a label (``_stray_may_follow``): it also separates bounds (``A(-5:-1)``).
#: After those an operator character may be code, not a stray.
_STRAY_AFTER = frozenset(
    {TokenType.SEMICOLON, TokenType.THEN, TokenType.ELSE, TokenType.OTHERWISE}
)


#: Stray characters a warning lists (a NUL-padded member has thousands).
_STRAY_SHOWN = 8

#: Statement openers that may also name a variable (``X = ELSE + 1;``).
_MAY_BE_VARIABLES = frozenset({TokenType.THEN, TokenType.ELSE, TokenType.OTHERWISE})

#: Characters that continue an expression (operators, the period of a
#: qualified name), so a run of them after a keyword that may name a
#: variable is not reported as stray.
_OPERATOR_CHARACTERS = frozenset("+-*/|&<>=^¬~.")


def _shown_character(ch: str) -> str:
    return f"'{ch}'" if ch.isprintable() and not ch.isspace() else f"U+{ord(ch):04X}"


#: Keywords the walker acts on that a variable may also be named.
_ASSIGNABLE_KEYWORDS = frozenset(
    {
        TokenType.END,
        TokenType.DO,
        TokenType.SELECT,
        TokenType.WHEN,
        TokenType.OTHERWISE,
        TokenType.IF,
    }
)


def _has_top_level_then(tokens: list[Token], eq_pos: int) -> bool:
    """True when ``THEN`` appears at paren depth 0 after *eq_pos* before ``;``."""
    depth = 0
    k = eq_pos + 1
    while k < len(tokens):
        kind = tokens[k].type
        if kind == TokenType.LPAREN:
            depth += 1
        elif kind == TokenType.RPAREN and depth > 0:
            depth -= 1
        elif kind in (TokenType.SEMICOLON, TokenType.EOF):
            return False
        elif kind == TokenType.THEN and depth == 0 and k > eq_pos + 1:
            return True
        k += 1
    return False


def _is_assignment_target(tokens: list[Token], pos: int) -> bool:
    """The token at *pos* is the target of an assignment: ``=`` follows it,
    directly or after one balanced ``( ... )`` (a subscripted target).

    For ``IF``, a parenthesised prefix followed by ``=`` (``IF (A) = 1 THEN``)
    is a conditional expression when ``THEN`` follows at top level before ``;``.
    """
    nxt = pos + 1
    had_parens = False
    if nxt < len(tokens) and tokens[nxt].type == TokenType.LPAREN:
        had_parens = True
        depth = 0
        while nxt < len(tokens):
            kind = tokens[nxt].type
            if kind == TokenType.LPAREN:
                depth += 1
            elif kind == TokenType.RPAREN:
                depth -= 1
                if depth == 0:
                    break
            elif kind in (TokenType.SEMICOLON, TokenType.EOF):
                return False
            nxt += 1
        nxt += 1
    if not (nxt < len(tokens) and tokens[nxt].value == "="):
        return False
    if had_parens and tokens[pos].type == TokenType.IF:
        return not _has_top_level_then(tokens, nxt)
    return True


def _merged_excluded_spans(
    declare_spans: list[tuple[int, int]],
    pp_proc_spans: list[tuple[int, int]] | None,
) -> list[tuple[int, int]]:
    """Return sorted, non-overlapping inclusive ``(start, end)`` token spans.

    *declare_spans* are inclusive ``[start, end]`` intervals; *pp_proc_spans*
    are half-open ``[start, end)`` intervals skipped for preprocessor
    procedures.
    """
    raw = list(declare_spans)
    if pp_proc_spans:
        raw.extend((start, end - 1) for start, end in pp_proc_spans if end > start)
    if not raw:
        return []
    raw.sort()
    merged: list[tuple[int, int]] = [raw[0]]
    for start, end in raw[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + 1:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


_NON_CALL_PREV_TYPES = frozenset(
    {
        TokenType.CALL,
        TokenType.FETCH,
        TokenType.ENTRY,
        TokenType.PERCENT,
        TokenType.END,
        TokenType.INCLUDE,
        TokenType.COPY,
    }
)
_NON_CALL_PREV_WORDS = frozenset({"ATTACH", "RELEASE", "GO", "GOTO"})


def _is_non_call_prev(prev: Token) -> bool:
    """True when *prev* proves the following identifier is not a function call."""
    if prev.type in _NON_CALL_PREV_TYPES:
        return True
    if prev.type == TokenType.UNKNOWN and prev.value in (".", ">"):
        return True
    return (
        prev.type == TokenType.IDENTIFIER and prev.value.upper() in _NON_CALL_PREV_WORDS
    )


def _is_simple_assignment_rhs(tokens: list[Token], k: int) -> bool:
    """True for ``<ident> = <tokens[k]>;`` with no preceding ``.`` or ``>``."""
    if k < 2 or k + 1 >= len(tokens):
        return False
    if (
        (tokens[k - 1].type, tokens[k - 1].value) != (TokenType.UNKNOWN, "=")
        or tokens[k + 1].type != TokenType.SEMICOLON
        or tokens[k - 2].type != TokenType.IDENTIFIER
    ):
        return False
    return k < 3 or (tokens[k - 3].type, tokens[k - 3].value) not in (
        (TokenType.UNKNOWN, "."),
        (TokenType.UNKNOWN, ">"),
    )


def _fetch_entry_spans(
    tokens: list[Token], start: int, end: int
) -> list[tuple[int, int]]:
    """Return ``(pos, pos)`` spans for each entry target of ``FETCH e1 ..., e2 ...;``."""
    spans: list[tuple[int, int]] = []
    depth = 0
    expect_entry = True
    for pos in range(start + 1, end):
        tok = tokens[pos]
        if tok.type == TokenType.LPAREN:
            depth += 1
        elif tok.type == TokenType.RPAREN:
            depth = max(0, depth - 1)
        elif depth == 0 and tok.type == TokenType.COMMA:
            expect_entry = True
        elif depth == 0 and expect_entry:
            spans.append((pos, pos))
            expect_entry = False
    return spans


@dataclass
class _Frame:
    """One entry of the walker's block stack."""

    ctx: NestingContext
    #: Label prefixes of the group/block (``OUTER: DO``), upper-cased.
    labels: tuple[str, ...] = ()
    #: Declaration scope id for a PROCEDURE / BEGIN / PACKAGE block.
    scope: int | None = None
    #: A block (PROC, BEGIN, PACKAGE), never reported in ``nesting``.
    block: bool = False
    #: A procedure or package: hides the contexts enclosing it from nesting.
    procedure: bool = False
    #: The parameter names of a procedure (upper-cased).
    params: frozenset[str] = frozenset()
    #: True when a single-statement IF's THEN unit finished and only awaits ELSE.
    then_done: bool = False


@dataclass
class _PPFrame:
    """One entry of the walker's preprocessor conditional/group stack."""

    #: ``"IF"`` for ``%IF ... %THEN``, or ``"DO"`` for ``%DO ... %END``.
    kind: str
    #: Snapshot of ``_TokenWalk.stack`` when ``%IF`` opened, restored on ``%ELSE``.
    saved_stack: list[_Frame] = field(default_factory=list)


def _ended_at_then(tokens: list[Token], start: int, end: int) -> bool:
    """Return True when ``_skip_preprocessor_if`` stopped right after ``[%]THEN``."""
    if end <= start + 1:
        return False
    prev = tokens[end - 1]
    return prev.type == TokenType.THEN or (
        prev.type == TokenType.PERCENT and prev.value.upper() == "%THEN"
    )


@dataclass
class _Decl:
    """A scoped declaration: its block chain, position and value."""

    chain: tuple[int, ...]
    at: tuple[int, int]
    value: Any


def _visible_nesting(stack: list[_Frame]) -> list[NestingContext]:
    """Nesting of the current statement: the control groups that enclose it.

    A nested procedure does not run inside the groups around its
    declaration, so only frames after the innermost procedure count; BEGIN
    blocks are transparent.
    """
    start = 0
    for k, frame in enumerate(stack):
        if frame.procedure:
            start = k + 1
    return [f.ctx for f in stack[start:] if not f.block]


def _snapshot_calls(
    calls: list[CallStatement], scopes: dict[int, tuple[int, ...]]
) -> list[tuple[CallStatement, tuple[int, ...]]]:
    """Copies of *calls* with their scope chains (``scopes`` is keyed by
    ``id()``), for :func:`_restore_calls`."""
    return [(copy.deepcopy(c), scopes.get(id(c), ())) for c in calls]


def _restore_calls(
    saved: list[tuple[CallStatement, tuple[int, ...]]],
    scopes: dict[int, tuple[int, ...]],
) -> list[CallStatement]:
    calls = []
    for call, chain_ in saved:
        scopes[id(call)] = chain_
        calls.append(call)
    return calls


def _recovery_mode(mode: ErrorRecoveryMode | str) -> ErrorRecoveryMode:
    """*mode*, or the member a string names (``"collect_all"``,
    ``"COLLECT_ALL"``, ``"collect-all"``); anything else raises ValueError."""
    if isinstance(mode, ErrorRecoveryMode):
        return mode
    if isinstance(mode, str):
        key = mode.strip().upper().replace("-", "_")
        if key in ErrorRecoveryMode.__members__:
            return ErrorRecoveryMode[key]
    raise ValueError(f"unknown error recovery mode: {mode!r}")


def _placeholder_frame(
    tokens: list[Token], pos: int, labels_at: Callable[[int], tuple[str, ...]]
) -> _Frame | None:
    """A frame standing in for the group a failed statement at *pos* opens
    (DO, SELECT, BEGIN, PROC, PACKAGE), or None for any other statement."""
    labels = list(labels_at(pos))
    j = pos
    while (
        j + 1 < len(tokens)
        and _is_name(tokens[j])
        and tokens[j + 1].type == TokenType.COLON
    ):
        labels.append(tokens[j].value.upper())
        j += 2
    if j >= len(tokens):
        return None
    head = tokens[j]
    word = head.value.upper()
    if head.type in (TokenType.DO, TokenType.SELECT):
        kind = "DO" if head.type == TokenType.DO else "SELECT"
        return _Frame(
            NestingContext(type=kind, keyword_line=head.line), labels=tuple(labels)
        )
    if head.type in (TokenType.PROC, TokenType.PROCEDURE) or word == "PACKAGE":
        kind = "PACKAGE" if word == "PACKAGE" else "PROC"
        return _Frame(
            NestingContext(type=kind, keyword_line=head.line),
            labels=tuple(labels),
            block=True,
            procedure=True,
        )
    if word == "BEGIN":
        return _Frame(
            NestingContext(type="BEGIN", keyword_line=head.line),
            labels=tuple(labels),
            block=True,
        )
    return None


def _close_group(stack: list[_Frame], label: str | None) -> None:
    """Pop the group an END closes.

    ``END label`` closes every group up to and including the one carrying
    that label (PL/I multiple closure). A plain ``END`` closes the innermost
    group; closing a SELECT arm closes its SELECT too.
    """
    if label is not None and any(label in f.labels for f in stack):
        while stack:
            frame = stack.pop()
            if label in frame.labels:
                break
        return
    if stack:
        top = stack.pop().ctx.type
        if top in ("WHEN", "OTHERWISE") and stack and stack[-1].ctx.type == "SELECT":
            stack.pop()


def _visible_decl(
    decls: list[_Decl] | None, chain: tuple[int, ...], at: tuple[int, int]
) -> Any:
    """Return the value of the declaration a use at *at* in *chain* sees.

    Visible are the declarations of an enclosing block (whose chain is a
    prefix of the use's); the innermost block wins, and within it the nearest
    declaration before the use, else the first one after it.
    """
    decl = _visible_decl_entry(decls, chain, at)
    return decl.value if decl is not None else None


def _visible_decl_entry(
    decls: list[_Decl] | None, chain: tuple[int, ...], at: tuple[int, int]
) -> _Decl | None:
    """Like :func:`_visible_decl`, returning the declaration itself."""
    if not decls:
        return None
    visible = [d for d in decls if chain[: len(d.chain)] == d.chain]
    if not visible:
        return None
    depth = max(len(d.chain) for d in visible)
    innermost = [d for d in visible if len(d.chain) == depth]
    before = [d for d in innermost if d.at <= at]
    return before[-1] if before else innermost[0]


def _twin(call: CallStatement, *, target: str) -> CallStatement:
    """A copy of *call* with another target and its own lists."""
    twin = copy.copy(call)
    twin.parent = None
    twin.children = []
    twin._metadata = dict(call._metadata)
    twin._type_cache = None
    twin.target = target
    twin.arguments = list(call.arguments)
    twin.literal_arguments = list(call.literal_arguments)
    twin.nesting = list(call.nesting)
    return twin


def _declare_params(
    entry_decls: dict[str, list[_Decl]],
    params: frozenset[str],
    chain: tuple[int, ...],
    at: tuple[int, int],
) -> None:
    """Record *params* as names of the block *chain*.

    A parameter shadows an outer ENTRY until a DECLARE says otherwise, and
    the header's parameter list references nothing (#45). Undeclared, a
    parameter that is called is an entry variable (#48).
    """
    for param in params:
        decl = EntryDecl()
        decl.param = True
        entry_decls.setdefault(param, []).append(_Decl(chain, at, decl))


def _procedure_params(stack: list[_Frame]) -> frozenset[str]:
    """The parameters of the innermost procedure on the block stack."""
    for frame in reversed(stack):
        if frame.procedure:
            return frame.params
    return frozenset()


def _statement_end(tokens: list[Token], pos: int) -> int:
    """Index of the ``;`` (or EOF) that ends the statement at *pos*."""
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.SEMICOLON,
        TokenType.EOF,
    ):
        pos += 1
    return pos


#: IBM-supplied built-in subroutines: they come with the compiler and
#: Language Environment, never an application program (#42).
PLI_BUILTIN_SUBROUTINES = frozenset(
    {
        "PLIRETC",
        "PLIDUMP",
        "PLITEST",
        "PLICKPT",
        "PLIREST",
        "PLICANC",
        "PLISRTA",
        "PLISRTB",
        "PLISRTC",
        "PLISRTD",
        "PLISAXA",
        "PLISAXB",
        "PLISAXC",
        "PLISAXD",
        "PLIFILL",
        "PLIFREE",
        "PLIMOVE",
        "PLIOVER",
    }
)


def _is_name(tok: Token) -> bool:
    """True for a token that can be a PL/I name (no reserved words)."""
    return tok.type == TokenType.IDENTIFIER or tok.type in KEYWORD_TYPES


def _on_unit_start(tokens: list[Token], pos: int) -> int:
    """Return the position of the on-unit of ``ON condition [SNAP] unit``.

    *pos* is the token after ``ON``. Conditions may carry a parenthesised
    qualifier (``ENDFILE(SYSIN)``) and be listed with commas.
    """
    length = len(tokens)
    while pos < length:
        if not _is_name(tokens[pos]):
            return pos
        pos += 1
        if pos < length and tokens[pos].type == TokenType.LPAREN:
            depth = 0
            while pos < length:
                if tokens[pos].type == TokenType.LPAREN:
                    depth += 1
                elif tokens[pos].type == TokenType.RPAREN:
                    depth -= 1
                    if depth == 0:
                        pos += 1
                        break
                elif tokens[pos].type in (TokenType.SEMICOLON, TokenType.EOF):
                    return pos
                pos += 1
        if pos < length and tokens[pos].type == TokenType.COMMA:
            pos += 1
            continue
        break
    if (
        pos < length
        and tokens[pos].type == TokenType.IDENTIFIER
        and tokens[pos].value.upper() == "SNAP"
    ):
        pos += 1
    return pos


class _TokenWalk:
    """One walk of a token list (``PL1Parser._walk_tokens``) and its state.

    ``run`` steps through the tokens; each step reads one statement (or one
    token) and returns where the next step begins. Tracks the block stack for
    nesting, and the declarations, assignments and checkpoints that the
    passes after the walk (``PL1Parser._resolve_calls``) read.
    """

    def __init__(
        self, parser: PL1Parser, tokens: list[Token], source: str, file_name: str
    ) -> None:
        self.parser = parser
        self.tokens = tokens
        self.source = source
        self.length = len(tokens)
        self.program = PL1Program(file_name=file_name)
        self.stack: list[_Frame] = []
        # Preprocessor %IF / %DO stack: preserves runtime control-flow frames
        # across %IF ... %THEN ... %ELSE alternatives.
        self.pp_stack: list[_PPFrame] = []
        self.last_closed_ifs: list[_Frame] = []
        self.entry_aliases: dict[str, list[_Decl]] = {}
        self.generics: dict[str, list[_Decl]] = {}
        self.scopes: dict[int, tuple[int, ...]] = {}
        # ENTRY / BUILTIN declarations, and where each internal procedure
        # or ENTRY name is declared (the block enclosing the procedure).
        self.entry_decls: dict[str, list[_Decl]] = {}
        self.proc_decls: dict[str, list[_Decl]] = {}
        # ``F = NAME;`` assignments: (target, value, chain, position).
        self.assignments: list[tuple[str, str, tuple[int, ...], tuple[int, int]]] = []
        # (token index, chain, nesting) whenever the block stack changes, and
        # the token spans of DECLARE statements -- for function references.
        self.checkpoints: list[tuple[int, tuple[int, ...], list[NestingContext]]] = []
        self.declare_spans: list[tuple[int, int]] = []
        self.pp_proc_spans: list[tuple[int, int]] = []
        self.checkpoint_depth = -1
        self.next_scope = 0
        # Label prefixes waiting for the statement they label: (pos, labels).
        self.pending_labels: tuple[int, tuple[str, ...]] = (-1, ())

    # -- state helpers ---------------------------------------------------

    def labels_at(self, pos: int) -> tuple[str, ...]:
        return self.pending_labels[1] if self.pending_labels[0] == pos else ()

    def nesting(self) -> list[NestingContext]:
        return _visible_nesting(self.stack)

    def chain(self) -> tuple[int, ...]:
        return tuple(f.scope for f in self.stack if f.scope is not None)

    def owner_chain(self) -> tuple[int, ...]:
        """The chain of the block that declares the innermost procedure,
        where an ENTRY name of that procedure is known."""
        stack = self.stack
        for k in range(len(stack) - 1, -1, -1):
            if stack[k].procedure:
                return tuple(f.scope for f in stack[:k] if f.scope is not None)
        return ()

    def new_scope(self) -> int:
        self.next_scope += 1
        return self.next_scope

    def is_internal(
        self, name: str, chain_: tuple[int, ...], at: tuple[int, int]
    ) -> bool:
        """A procedure or ENTRY name known where it is used (declared in
        an enclosing block), unless an EXTERNAL entry, entry variable,
        parameter, or BUILTIN declared in a block nested inside the
        procedure's own scope shadows it."""
        proc = _visible_decl_entry(self.proc_decls.get(name), chain_, at)
        if proc is None:
            return False
        ext = _visible_decl_entry(self.entry_decls.get(name), chain_, at)
        if ext is None:
            return True
        decl = ext.value
        shadows = (
            (decl.entry and (decl.external or decl.external_name or decl.variable))
            or decl.param
            or decl.builtin
        )
        if not shadows:
            return True
        return len(proc.chain) >= len(ext.chain)

    def _push(
        self,
        kind: str,
        tok: Token,
        condition: str = "",
        *,
        labels: tuple[str, ...] = (),
        scope: int | None = None,
        block: bool = False,
        procedure: bool = False,
        params: frozenset[str] = frozenset(),
    ) -> None:
        self.stack.append(
            _Frame(
                NestingContext(type=kind, keyword_line=tok.line, condition=condition),
                labels=labels,
                scope=scope,
                block=block,
                procedure=procedure,
                params=params,
            )
        )
        self.checkpoint_depth = -1

    def _skip_to_semicolon(self, i: int) -> int:
        tokens = self.tokens
        while i < self.length and tokens[i].type not in (
            TokenType.SEMICOLON,
            TokenType.EOF,
        ):
            i += 1
        return i

    # -- the walk --------------------------------------------------------

    def run(self) -> None:
        i = 0
        while i < self.length:
            i = self._guarded_step(i)

    def _guarded_step(self, stmt_start: int) -> int:
        """One step; in COLLECT_ALL a failure skips the statement.

        A branch can move past the statement before code that may still
        raise, so the state the step may change is saved first.
        """
        saved_stack = list(self.stack)
        saved_pp_stack = list(self.pp_stack)
        saved_labels = self.pending_labels
        try:
            return self._step(stmt_start)
        except Exception as exc:
            if self.parser._mode is not ErrorRecoveryMode.COLLECT_ALL:
                raise
            # Undo what the failed statement did to the block stack (a
            # WHEN arm pops the previous arm before it can fail), then
            # stand in for a group it opened, so its END closes the
            # stand-in and not the enclosing group.
            self.stack[:] = saved_stack
            self.pp_stack[:] = saved_pp_stack
            self.pending_labels = saved_labels
            placeholder = (
                _placeholder_frame(self.tokens, stmt_start, self.labels_at)
                if self.parser._starts_statement(self.tokens, stmt_start)
                else None
            )
            if placeholder is not None:
                if placeholder.block:
                    placeholder.scope = self.new_scope()
                self.stack.append(placeholder)
            return self.parser._recover_statement(self.tokens, stmt_start, exc)

    def _step(self, i: int) -> int:
        tokens = self.tokens
        tok = tokens[i]
        starts = self.parser._starts_statement(tokens, i)
        if (
            starts
            and tok.type in _ASSIGNABLE_KEYWORDS
            and _is_assignment_target(tokens, i)
        ):
            # ``END = END + 1;`` / ``DO(1) = 2;``: no reserved words in
            # PL/I, so an assignment to a variable named END, DO or
            # SELECT opens or closes nothing (#83).
            starts = False
        self._note_stray(i)
        self._checkpoint(i)

        # -- %PAGE; %SKIP; %DCL ...; %A = 1; %IF/%ELSE/%DO/%END --
        # Preprocessor statements are not part of the program's control flow:
        # their ';' must not close an enclosing single-statement IF/ELSE, and
        # %IF/%ELSE alternatives preserve the runtime control stack.
        if tok.type == TokenType.PERCENT:
            return self._preprocessor(tok, i)
        self.last_closed_ifs.clear()
        if tok.type == TokenType.SEMICOLON:
            return self._semicolon(i)
        # -- %INCLUDE / %XINCLUDE / %COPY member | lib(member) --
        if tok.type in (TokenType.INCLUDE, TokenType.COPY):
            i = self._consume_include(i)
            self._pop_finished_pp_ifs(i)
            return i
        if starts:
            nxt = self._statement(tok, i)
            if nxt is not None:
                return nxt
        nxt = self._labelled(tok, i, starts)
        return i + 1 if nxt is None else nxt

    def _consume_include(self, i: int) -> int:
        """Parse one ``%INCLUDE`` / ``%COPY`` directive, consuming its ``;``."""
        inc_start = i
        incs, i = self.parser._include_parser.parse_all_from_tokens(
            self.tokens, i, self.source
        )
        self.program.includes.extend(incs)
        # Consume the directive's trailing ';' so it does not close an
        # enclosing single-statement IF/ELSE.
        if i < self.length and self.tokens[i].type == TokenType.SEMICOLON:
            i += 1
        self.declare_spans.append((inc_start, i - 1))
        return i

    def _preprocessor(self, tok: Token, i: int) -> int:
        """Handle a preprocessor ``%`` directive and return the next index."""
        directive = tok.value.upper()
        nxt = self.parser._skip_preprocessor_statement(
            self.tokens, i, self.pp_proc_spans
        )
        if directive == "%IF":
            closed = self.last_closed_ifs
            self.last_closed_ifs = []
            if _ended_at_then(self.tokens, i, nxt):
                snapshot = [replace(f) for f in self.stack] + [
                    replace(f, then_done=True) for f in closed
                ]
                self.pp_stack.append(_PPFrame("IF", snapshot))
            return nxt
        self.last_closed_ifs.clear()
        if directive == "%ELSE":
            if self.pp_stack and self.pp_stack[-1].kind == "IF":
                self.stack[:] = self.pp_stack.pop().saved_stack
                self._drop_completed_ifs(nxt)
                self.checkpoint_depth = -1
            return nxt
        if directive == "%WHEN":
            if nxt > i + 1 and self.tokens[nxt - 1].type == TokenType.RPAREN:
                self.parser._unit_starts.add(nxt)
            return nxt
        if directive in ("%OTHERWISE", "%OTHER"):
            return nxt
        if self.parser._is_preprocessor_do(
            self.tokens, i
        ) or self.parser._is_preprocessor_select(self.tokens, i):
            self.pp_stack.append(_PPFrame("DO"))
            return nxt
        if directive == "%END":
            self._close_pp_do(nxt)
            return nxt
        if directive != "%THEN":
            self._pop_finished_pp_ifs(nxt)
        return nxt

    def _drop_completed_ifs(self, next_pos: int) -> None:
        """Pop any restored IF frames whose THEN unit already finished when
        the ``%ELSE`` branch does not begin with a runtime ``ELSE``."""
        nxt = self.parser._peek_next_meaningful(self.tokens, next_pos)
        if nxt == TokenType.ELSE:
            return
        while (
            self.stack and self.stack[-1].ctx.type == "IF" and self.stack[-1].then_done
        ):
            self.stack.pop()

    def _close_pp_do(self, nxt: int) -> None:
        if any(f.kind == "DO" for f in self.pp_stack):
            while self.pp_stack:
                if self.pp_stack.pop().kind == "DO":
                    break
        self._pop_finished_pp_ifs(nxt)

    def _pop_finished_pp_ifs(self, next_pos: int) -> None:
        """Drop ``%IF`` frames whose ``%THEN`` unit finished without ``%ELSE``."""
        if (
            not self.pp_stack
            or self.pp_stack[-1].kind != "IF"
            or self.parser._pp_else_follows(self.tokens, next_pos)
        ):
            return
        while (
            self.pp_stack
            and self.pp_stack[-1].kind == "IF"
            and len(self.stack) <= len(self.pp_stack[-1].saved_stack)
        ):
            self.pp_stack.pop()

    def _note_stray(self, i: int) -> None:
        """Warn about stray characters between statements that end their
        line (a ``?`` or ``.`` on a line of its own): the walker skips
        them. Not those followed on their line by more text, such as the
        ``*`` of a ``*PROCESS`` line, nor operators after a THEN, ELSE or
        OTHERWISE that may be a variable (``X = ELSE +`` at a line end)."""
        tokens = self.tokens
        if tokens[i].type != TokenType.UNKNOWN or (
            i and not self.parser._stray_may_follow(tokens, i - 1)
        ):
            return
        last = i
        while tokens[last + 1].type == TokenType.UNKNOWN:
            last += 1  # the list ends with EOF
        after = tokens[last + 1]
        if after.type != TokenType.EOF and after.line == tokens[last].line:
            return
        run = tokens[i : last + 1]
        if i and tokens[i - 1].type in _MAY_BE_VARIABLES:
            if all(t.value in _OPERATOR_CHARACTERS for t in run):
                return
        shown = " ".join(_shown_character(t.value) for t in run[:_STRAY_SHOWN])
        if len(run) > _STRAY_SHOWN:
            shown += f" ... ({len(run)} characters)"
        self.parser.add_note(
            f"Stray {shown} between statements at line {tokens[i].line} ignored"
        )

    def _checkpoint(self, i: int) -> None:
        here = self.chain()
        if (
            not self.checkpoints
            or self.checkpoints[-1][1] != here
            or (self.checkpoint_depth != len(self.stack))
        ):
            self.checkpoints.append((i, here, self.nesting()))
            self.checkpoint_depth = len(self.stack)

    def _statement(self, tok: Token, i: int) -> int | None:
        """A statement keyword where a statement may begin; None to go on."""
        handler = _KEYWORD_STEPS.get(tok.type)
        if handler is not None:
            return handler(self, tok, i)
        if tok.type == TokenType.IDENTIFIER:
            return self._identifier(tok, i)
        return None

    # -- control flow ----------------------------------------------------

    def _open_if(self, tok: Token, i: int) -> int:
        cond, end = collect_condition(self.tokens, i + 1, TokenType.THEN)
        self._push("IF", tok, cond)
        return end

    def _open_else(self, tok: Token, i: int) -> int:
        stack = self.stack
        if stack and stack[-1].ctx.type == "IF":
            prev = stack.pop().ctx
            self._push("ELSE", tok, f"NOT ({prev.condition})" if prev.condition else "")
        else:
            self._push("ELSE", tok)
        return i + 1

    def _open_select(self, tok: Token, i: int) -> int:
        cond, end = collect_condition(self.tokens, i + 1, TokenType.SEMICOLON)
        self._push("SELECT", tok, cond, labels=self.labels_at(i))
        return end

    def _open_when(self, tok: Token, i: int) -> int:
        # A SELECT arm only where a statement may begin. Elsewhere WHEN is
        # the GENERIC attribute's (``DCL G GENERIC (G1 WHEN (FIXED));``),
        # and pushing an arm there made the next END pop it instead of
        # the enclosing DO.
        if self.stack and self.stack[-1].ctx.type in ("WHEN", "OTHERWISE"):
            self.stack.pop()
        cond, end = collect_condition(self.tokens, i + 1, TokenType.RPAREN)
        self._push("WHEN", tok, cond)
        self.parser._unit_starts.add(end)
        return end

    def _open_otherwise(self, tok: Token, i: int) -> int:
        # OTHERWISE (or its abbreviation OTHER, only as a select-group
        # arm: PL/I has no reserved words) -- likewise only where a
        # statement may begin, not as GENERIC's ``G2 OTHERWISE``.
        tok.type = TokenType.OTHERWISE
        if self.stack and self.stack[-1].ctx.type in ("WHEN", "OTHERWISE"):
            self.stack.pop()
        self._push("OTHERWISE", tok)
        return i + 1

    def _open_do(self, tok: Token, i: int) -> int:
        cond, end = collect_condition(self.tokens, i + 1, TokenType.SEMICOLON)
        self._push("DO", tok, cond, labels=self.labels_at(i))
        return end

    def _begin_follows(self, i: int) -> bool:
        if i + 1 >= self.length:
            return False
        nxt = self.tokens[i + 1]
        return (
            nxt.type in (TokenType.SEMICOLON, TokenType.OPTIONS)
            or nxt.type == TokenType.REORDER
            or nxt.value.upper() == "ORDER"
        )

    def _open_begin(self, tok: Token, i: int) -> int:
        # -- BEGIN block: a scope of its own, invisible in nesting --
        self._push(
            "BEGIN", tok, labels=self.labels_at(i), scope=self.new_scope(), block=True
        )
        return self._skip_to_semicolon(i)

    def _close_end(self, tok: Token, i: int) -> int:
        # -- Control-flow: pop context on END [label] --
        tokens = self.tokens
        label = None
        if (
            i + 2 < self.length
            and _is_name(tokens[i + 1])
            and tokens[i + 2].type == TokenType.SEMICOLON
        ):
            label = tokens[i + 1].value.upper()
        _close_group(self.stack, label)
        return i + 2 if label else i + 1

    def _else_follows(self, i: int) -> bool:
        return self.parser._peek_next_meaningful(self.tokens, i + 1) == TokenType.ELSE

    def _semicolon(self, i: int) -> int:
        # -- Semicolon can close a single-statement IF/ELSE --
        stack = self.stack
        closed_ifs: list[_Frame] = []
        if stack and stack[-1].ctx.type in ("IF", "ELSE"):
            if stack[-1].ctx.type == "IF" and self._else_follows(i):
                stack[-1].then_done = True
            else:
                popped = stack.pop()
                if popped.ctx.type == "IF":
                    closed_ifs.append(popped)
                while stack and stack[-1].ctx.type in ("IF", "ELSE"):
                    if stack[-1].ctx.type == "IF" and self._else_follows(i):
                        stack[-1].then_done = True
                        break
                    popped = stack.pop()
                    if popped.ctx.type == "IF":
                        closed_ifs.append(popped)
        closed_ifs.reverse()
        self.last_closed_ifs = closed_ifs
        self._pop_finished_pp_ifs(i + 1)
        return i + 1

    # -- dependency statements -------------------------------------------

    def _call(self, tok: Token, i: int) -> int:
        # -- CALL target [(args)] -- only where a statement may begin:
        # elsewhere CALL is an ordinary name (``DCL 1 R, 2 CALL FIXED;``).
        call, i = self.parser._call_parser.parse_from_tokens(
            self.tokens, i, self.source, self.nesting()
        )
        if call:
            self.program.calls.append(call)
            self.scopes[id(call)] = self.chain()
        return i

    def _fetch(self, tok: Token, i: int) -> int:
        # -- FETCH entry [, entry]... --
        fetch_start = i
        fetches, i = self.parser._fetch_parser.parse_all_from_tokens(
            self.tokens, i, self.source, self.nesting()
        )
        self.declare_spans.extend(_fetch_entry_spans(self.tokens, fetch_start, i))
        for fetch in fetches:
            self.program.fetches.append(fetch)
            self.scopes[id(fetch)] = self.chain()
        return i

    def _entry(self, tok: Token, i: int) -> int:
        # -- ENTRY name [(params)] -- only where a statement may begin.
        # Elsewhere ENTRY is a DECLARE attribute (``DCL F ENTRY VARIABLE;``)
        # and the word after it is another attribute, not an entry name.
        entry_start = i
        entry, i = self.parser._entry_parser.parse_from_tokens(
            self.tokens, i, self.source
        )
        self.declare_spans.append((entry_start, i))
        if entry:
            self.program.entry_points.append(entry)
            self.proc_decls.setdefault(entry.name.upper(), []).append(
                _Decl(self.owner_chain(), (tok.line, tok.column), True)
            )
        return i

    def _record_entry_assignment(self, tok: Token, word: str, i: int) -> None:
        """Record ``name = name;`` as a possible entry-variable assignment."""
        tokens = self.tokens
        if (
            i + 3 < self.length
            and tokens[i + 1].type == TokenType.UNKNOWN
            and tokens[i + 1].value == "="
            and tokens[i + 2].type == TokenType.IDENTIFIER
            and tokens[i + 3].type == TokenType.SEMICOLON
        ):
            self.assignments.append(
                (
                    word,
                    tokens[i + 2].value.upper(),
                    self.chain(),
                    (tok.line, tok.column),
                )
            )

    def _skip_declare(self, i: int) -> int:
        tokens = self.tokens
        while i < self.length and tokens[i].type not in (
            TokenType.SEMICOLON,
            TokenType.EOF,
            TokenType.INCLUDE,
            TokenType.COPY,
        ):
            i += 1
        return i

    def _continues_non_call(self, i: int, depth: int) -> bool:
        """True when tokens at *i* after an inline ``%INCLUDE`` still belong to
        an enclosing ``DEFINE`` / ``EXEC`` statement rather than a new statement."""
        return i < self.length and (
            depth > 0
            or self.tokens[i].type
            in (
                TokenType.NUMBER,
                TokenType.COMMA,
                TokenType.SEMICOLON,
                TokenType.INCLUDE,
                TokenType.COPY,
            )
        )

    def _skip_statement_with_includes(self, start: int) -> int:
        """Exclude a ``DEFINE``/``EXEC`` span up to its ``;``, preserving inline
        ``%INCLUDE``/``%COPY`` directives and trailing structure items."""
        tokens = self.tokens
        i = start
        depth = 0
        while i < self.length:
            kind = tokens[i].type
            if kind == TokenType.LPAREN:
                depth += 1
            elif kind == TokenType.RPAREN:
                depth = max(0, depth - 1)
            elif kind in (TokenType.SEMICOLON, TokenType.EOF):
                self.declare_spans.append((start, i))
                return i
            elif kind in (TokenType.INCLUDE, TokenType.COPY):
                if i > start:
                    self.declare_spans.append((start, i - 1))
                i = self._consume_include(i)
                if not self._continues_non_call(i, depth):
                    self._pop_finished_pp_ifs(i)
                    return i
                start = i
                continue
            i += 1
        self.declare_spans.append((start, i))
        return i

    def _skip_non_call_statement(self, word: str, i: int) -> int | None:
        """Exclude RELEASE, DEFINE STRUCTURE/ALIAS/ORDINAL, and EXEC SQL/CICS/DLI."""
        tokens = self.tokens
        if word == "RELEASE" and not _is_assignment_target(tokens, i):
            self.declare_spans.append((i, _statement_end(tokens, i)))
            return i + 1
        if i + 1 >= self.length or tokens[i + 1].type != TokenType.IDENTIFIER:
            return None
        nxt = tokens[i + 1].value.upper()
        if (word == "DEFINE" and nxt in _DEFINE_KINDS) or (
            word == "EXEC" and nxt in _EXEC_SUBSYSTEMS
        ):
            return self._skip_statement_with_includes(i)
        return None

    def _identifier(self, tok: Token, i: int) -> int | None:
        """An identifier where a statement may begin; None to go on."""
        tokens = self.tokens
        word = tok.value.upper()
        if (
            word == "OTHER"
            and self.stack
            and self.stack[-1].ctx.type in ("SELECT", "WHEN", "OTHERWISE")
            and not _is_assignment_target(tokens, i)
        ):
            return self._open_otherwise(tok, i)
        if word == "BEGIN" and self._begin_follows(i):
            return self._open_begin(tok, i)

        # -- DCL name ENTRY ... EXTERNAL('x') / name GENERIC (...) --
        if word in DECLARE_KEYWORDS and not _is_assignment_target(tokens, i):
            self._declare(tok, i)
            return self._skip_declare(i + 1)

        # -- ATTACH entry [THREAD(t)] [ENVIRONMENT(...)] -- starts the
        # entry as a thread: a call of it (``ATTACH = 1`` is not).
        if word == "ATTACH" and i + 1 < self.length and _is_name(tokens[i + 1]):
            call, i = self.parser._call_parser.parse_from_tokens(
                tokens, i, self.source, self.nesting()
            )
            if call:
                call.statement_type = "ATTACH"
                self.program.calls.append(call)
                self.scopes[id(call)] = self.chain()
            return i

        skipped = self._skip_non_call_statement(word, i)
        if skipped is not None:
            return skipped

        self._record_entry_assignment(tok, word, i)

        # -- ON condition [SNAP] on-unit -- the on-unit is a statement
        if word == "ON":
            self.parser._unit_starts.add(_on_unit_start(tokens, i + 1))
            return i + 1
        return None

    def _declare(self, tok: Token, i: int) -> None:
        tokens = self.tokens
        at = (tok.line, tok.column)
        for name, real in scan_entry_aliases(tokens, i).items():
            self.entry_aliases.setdefault(name, []).append(
                _Decl(self.chain(), at, real)
            )
        params = _procedure_params(self.stack)
        for name, decl in scan_entry_declarations(tokens, i, include_data=True).items():
            if decl.entry and name in params:
                # An ENTRY parameter holds whatever entry the
                # caller passed: an entry variable.
                decl = decl.copy()
                decl.variable = True
            self.entry_decls.setdefault(name, []).append(_Decl(self.chain(), at, decl))
        self.declare_spans.append((i, _statement_end(tokens, i)))
        for name, members in scan_generic_members(tokens, i).items():
            self.generics.setdefault(name, []).append(_Decl(self.chain(), at, members))

    # -- labelled statements ---------------------------------------------

    def _labelled(self, tok: Token, i: int, starts: bool) -> int | None:
        """``label: [label:]... statement``; None when *tok* is no label.

        A PROCEDURE / ENTRY / PACKAGE header is recognised wherever it
        appears, as it always was: ``name: PROC`` cannot be anything
        else, and the record before it may lack a statement end (a
        ``*PROCESS`` line without ``;``). Other labels need ``starts``.
        """
        tokens = self.tokens
        length = self.length
        if not (
            _is_name(tok) and i + 1 < length and tokens[i + 1].type == TokenType.COLON
        ):
            return None
        j = i
        labels: list[str] = []
        while (
            j + 1 < length
            and _is_name(tokens[j])
            and tokens[j + 1].type == TokenType.COLON
        ):
            labels.append(tokens[j].value.upper())
            j += 2
        if j >= length:
            return length  # ends the walk
        head = tokens[j]
        if head.type in (TokenType.PROCEDURE, TokenType.PROC):
            return self._procedure(head, j, labels)
        if head.type == TokenType.ENTRY:
            return self._labelled_entry(head, j, labels)
        if head.type == TokenType.IDENTIFIER and head.value.upper() == "PACKAGE":
            return self._package(head, i, labels)
        # Any other labelled statement (DO, SELECT, BEGIN, ...): hand
        # its labels to it and carry on at its first word, the one after
        # any stray characters (``L: ? DO;``), which the walk then notes.
        if starts:
            first = j
            while tokens[first].type == TokenType.UNKNOWN:
                first += 1  # the list ends with EOF
            self.pending_labels = (first, tuple(labels))
            return j
        return None

    def _procedure(self, head: Token, j: int, labels: list[str]) -> int:
        # -- name : PROCEDURE / PROC [(params)] [options] --
        program = self.program
        proc, i = self.parser._procedure_parser.parse_from_tokens(
            self.tokens, j - 2, self.source
        )
        if proc:
            proc.entry_names = labels[:-1]
            program.procedures.append(proc)
            if program.program_name is None:
                program.program_name = proc.name
            for name in labels:
                self.proc_decls.setdefault(name, []).append(
                    _Decl(self.chain(), (head.line, head.column), True)
                )
        self._push(
            "PROC",
            head,
            labels=tuple(labels),
            scope=self.new_scope(),
            block=True,
            procedure=True,
            params=frozenset(p.upper() for p in (proc.parameters if proc else [])),
        )
        # A parameter is a name of the procedure's own block: it
        # shadows an outer ENTRY until a DECLARE says otherwise,
        # and the header's parameter list references nothing (#45).
        _declare_params(
            self.entry_decls,
            self.stack[-1].params,
            self.chain(),
            (head.line, head.column),
        )
        self.declare_spans.append((j, i))
        return i

    def _labelled_entry(self, head: Token, j: int, labels: list[str]) -> int:
        # -- name : ENTRY [(params)] -- the real secondary entry point
        entry, i = self.parser._entry_parser.parse_labelled_from_tokens(
            self.tokens, j - 2, self.source
        )
        # Unparsed, the parser hands back the label position:
        # step past ENTRY, or the walk never ends.
        i = max(i, j + 1)
        self.declare_spans.append((j, i))
        if entry:
            self._add_labelled_entry(entry, head, j, labels)
        return i

    def _add_labelled_entry(
        self, entry: EntryStatement, head: Token, j: int, labels: list[str]
    ) -> None:
        # ``E1: E2: ENTRY;`` -- every label prefix names an
        # entry point of the program, not only the last (#55).
        for k, name in enumerate(labels[:-1]):
            label_tok = self.tokens[j - 2 * (len(labels) - k)]
            self.program.entry_points.append(
                EntryStatement(
                    SourceLocation(label_tok.line, label_tok.column),
                    name=name,
                    parameters=list(entry.parameters),
                    raw_statement=entry.raw_statement,
                )
            )
        self.program.entry_points.append(entry)
        for name in labels:
            self.proc_decls.setdefault(name, []).append(
                _Decl(self.owner_chain(), (head.line, head.column), True)
            )
        # An ENTRY's parameters are names of the procedure
        # block it sits in, like the PROCEDURE's own.
        new = frozenset(p.upper() for p in entry.parameters)
        for frame in reversed(self.stack):
            if frame.procedure:
                frame.params = frame.params | new
                break
        _declare_params(self.entry_decls, new, self.chain(), (head.line, head.column))

    def _package(self, head: Token, i: int, labels: list[str]) -> int:
        # -- name : PACKAGE [EXPORTS(...)] ... --
        if self.program.program_name is None:
            self.program.program_name = labels[-1]
        self._push(
            "PACKAGE",
            head,
            labels=tuple(labels),
            scope=self.new_scope(),
            block=True,
            procedure=True,
        )
        end = self._skip_to_semicolon(i)
        self.declare_spans.append((i, end))
        return end


_DEFINE_KINDS = frozenset({"STRUCTURE", "STRUCT", "ALIAS", "ORDINAL"})
_EXEC_SUBSYSTEMS = frozenset({"SQL", "CICS", "DLI"})

# The statement keywords ``_TokenWalk._statement`` dispatches on, where a
# statement may begin (an identifier goes to ``_TokenWalk._identifier``).
_KEYWORD_STEPS: dict[TokenType, Callable[[_TokenWalk, Token, int], int]] = {
    TokenType.IF: _TokenWalk._open_if,
    TokenType.ELSE: _TokenWalk._open_else,
    TokenType.SELECT: _TokenWalk._open_select,
    TokenType.WHEN: _TokenWalk._open_when,
    TokenType.OTHERWISE: _TokenWalk._open_otherwise,
    TokenType.DO: _TokenWalk._open_do,
    TokenType.END: _TokenWalk._close_end,
    TokenType.CALL: _TokenWalk._call,
    TokenType.FETCH: _TokenWalk._fetch,
    TokenType.ENTRY: _TokenWalk._entry,
}


def add_source_warnings(result: ParseResult, warnings: list[str]) -> ParseResult:
    """Put *warnings*, from reading the source of *result*, ahead of its own
    warnings (and in its ``warning_count``); return *result*."""
    if warnings:
        result.warnings[:0] = warnings
        result.statistics.warning_count += len(warnings)
    return result


def parse_pl1(
    source: str,
    filename: str = "<string>",
    error_recovery: ErrorRecoveryMode = ErrorRecoveryMode.FAIL_FAST,
    keep_raw: bool = True,
    margins: Margins = "auto",
) -> ParseResult:
    """Convenience function to parse PL/1 source code.

    Args:
        source: PL/1 source code
        filename: Source filename for error reporting
        error_recovery: Error recovery mode
        keep_raw: Whether to keep raw statement text
        margins: Source margins (see :class:`PL1Parser`)

    Returns:
        ParseResult with AST and metadata
    """
    parser = PL1Parser(
        keep_raw=keep_raw, error_recovery=error_recovery, margins=margins
    )
    return parser.parse(source, filename)
