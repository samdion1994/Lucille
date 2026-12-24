"""
HLASM Parser — converts tokenized HLASM source into an AST.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Sequence

from .analysis.dependency_extractor import DependencyExtractor
from .dialects.ibm_hlasm import HLASM_ASSEMBLER_DIRECTIVES
from .lexer import (
    HlasmLexer,
    Token,
    TokenType,
    is_symbol_start,
    split_source_lines,
)
from .macros.expander import (
    ExpandedStatement,
    ExpansionResult,
    MacroExpander,
    SourceStatement,
)
from .macros.library import (
    CompositeMacroLibrary,
    DirectoryMacroLibrary,
    MacroLibrary,
    library_from_env,
)
from .models.ast_base import SourceLocation
from .models.program import HlasmProgram
from .models.statements import (
    AssemblerDirective,
    HlasmStatement,
    MachineInstruction,
    MacroStatement,
)
from .plugins.errors import ParseError
from .plugins.options import ErrorRecoveryMode, ParseStatistics
from .plugins.result import ParseResult

logger = logging.getLogger(__name__)

#: Directives that begin (or resume) an executable control section. ``START``
#: begins the first one and ``RSECT`` is a read-only CSECT.
_SECTION_DIRECTIVES = frozenset({"CSECT", "RSECT", "START"})


class HlasmParser:
    """Parser for HLASM (High Level Assembler) source code.

    Converts tokenized source into an AST and extracts dependencies.

    Macro calls are expanded before dependencies are extracted, the way the
    assembler expands them, so the code a macro generates is analysed like
    open code. Definitions come from the source (``MACRO`` ... ``MEND``) and
    from the macro library (the SYSLIB concatenation), which also supplies
    ``COPY`` and ``EXEC SQL INCLUDE`` members.

    Args:
        recovery_mode: ``FAIL_FAST`` (the default) stops at the first
            unexpected failure and returns no AST. ``COLLECT_ALL`` recovers
            per statement: a statement that fails to tokenize or build is
            skipped, a macro call or member whose expansion fails is kept
            unexpanded, and a statement whose dependency extraction fails
            yields none. Each failure is a :class:`ParseError` on the result,
            which then carries the partial AST with ``success`` False.
        macro_library: Where macro definitions and ``COPY`` members are found.
        macro_paths: Directories searched for members, in order (a
            :class:`~lucille.asm.macros.DirectoryMacroLibrary`); searched
            after ``macro_library`` when both are given.
        expand_macros: False keeps the source as written: no macro call is
            expanded and no member included.

    With neither ``macro_library`` nor ``macro_paths``, the directories in
    ``$HLASM_MACLIB_PATH`` (``os.pathsep``-separated) are the library, if set.
    """

    def __init__(
        self,
        recovery_mode: ErrorRecoveryMode = ErrorRecoveryMode.FAIL_FAST,
        macro_library: MacroLibrary | None = None,
        *,
        macro_paths: Sequence[str | os.PathLike[str]] | None = None,
        expand_macros: bool = True,
    ) -> None:
        self._recovery_mode = recovery_mode
        self._lexer = HlasmLexer()
        self._extractor = DependencyExtractor()
        self._expand_macros = expand_macros
        libraries: list[MacroLibrary] = []
        if macro_library is not None:
            libraries.append(macro_library)
        if macro_paths:
            libraries.append(DirectoryMacroLibrary(macro_paths))
        if not libraries:
            from_env = library_from_env()
            if from_env is not None:
                libraries.append(from_env)
        self._macro_library: MacroLibrary | None = (
            None
            if not libraries
            else (
                libraries[0]
                if len(libraries) == 1
                else CompositeMacroLibrary(libraries)
            )
        )

    @property
    def macro_library(self) -> MacroLibrary | None:
        """The macro library calls and ``COPY`` members are resolved from."""
        return self._macro_library

    def parse(self, source: str, filename: str | None = None) -> ParseResult:
        """Parse HLASM source code and return a ParseResult.

        Args:
            source: HLASM source code as a string
            filename: Optional filename for error messages

        Returns:
            ParseResult with success status, AST, errors, and statistics
        """
        stats = ParseStatistics()
        errors: list[ParseError] = []
        warnings: list[str] = []

        start = time.perf_counter()

        # ``len(source)`` sits inside the guarded block on purpose: a non-string
        # ``source`` must surface as an unsuccessful ParseResult (the documented
        # contract, pinned by test_parse_failure_returns_unsuccessful_result),
        # not as a TypeError escaping from a log call.
        try:
            logger.debug(
                "Parsing %s (%d characters)", filename or "<unknown>", len(source)
            )

            collect = self._recovery_mode is ErrorRecoveryMode.COLLECT_ALL
            tokens = self._lexer.tokenize(
                source,
                _recorder(errors, "Tokenizer error", "statement skipped")
                if collect
                else None,
            )
            stats.tokens_processed = len(tokens)

            lines = split_source_lines(source)
            stats.lines_processed = len(lines)

            # Build statement nodes; records after END are not part of it.
            stmts, ignored_after_end, expansion = self._build_statements(
                tokens, collect_errors=errors if collect else None
            )
            stats.lines_parsed = sum(1 for s in stmts if s.macro_origin is None)
            stats.macros_expanded = expansion.macros_expanded
            stats.statements_generated = sum(
                1 for s in stmts if s.macro_origin is not None
            )
            warnings.extend(expansion.warnings)
            if self._macro_library is not None:
                warnings.extend(self._macro_library.take_warnings())
            if ignored_after_end:
                warnings.append(
                    f"{ignored_after_end} statement(s) after END were ignored"
                )

            program_name = (
                self._detect_program_name(stmts)
                or _program_name_from_filename(filename)
                or "UNKNOWN"
            )
            program = HlasmProgram(
                program_name=program_name,
                location=SourceLocation(line=1, column=1),
            )
            program.macro_invocations = list(expansion.invocations)

            for stmt in stmts:
                program.add_child(stmt)
                # Collect CSECT/DSECT names, upper-cased: HLASM symbols are not
                # case-sensitive, and dependency targets are upper-cased too.
                # A repeated name resumes the same section, so it is listed once.
                if (
                    stmt.node_type == "ASSEMBLER_DIRECTIVE"
                    and stmt.label
                    and not stmt.in_macro_definition
                ):
                    directive = getattr(stmt, "directive", "").upper()
                    name = stmt.label.upper()
                    if directive in _SECTION_DIRECTIVES:
                        if name not in program.csects:
                            program.csects.append(name)
                    elif directive == "DSECT" and name not in program.dsects:
                        program.dsects.append(name)

            # Extract dependencies
            deps = self._extractor.extract(
                program,
                _recorder(errors, "Dependency extraction error", "statement skipped")
                if collect
                else None,
            )
            for dep in deps:
                program.add_dependency(dep)

            elapsed = time.perf_counter() - start
            stats.parse_time_seconds = elapsed
            stats.total_time_ms = elapsed * 1000.0
            stats.warning_count = len(warnings)
            stats.error_count = len(errors)

            logger.debug(
                "Parsed %s: program=%s, %d statement(s), %d dependency(ies) in %.2f ms",
                filename or "<unknown>",
                program_name,
                len(stmts),
                len(deps),
                stats.total_time_ms,
            )

            return ParseResult(
                ast=program,
                errors=errors,
                warnings=warnings,
                statistics=stats,
                source_filename=filename,
            )

        except Exception as exc:
            elapsed = time.perf_counter() - start
            stats.parse_time_seconds = elapsed
            stats.total_time_ms = elapsed * 1000.0
            stats.error_count = 1

            logger.warning(
                "Parse failed for %s: %r",
                filename or "<unknown>",
                exc,
                exc_info=True,
            )

            err = ParseError(str(exc))
            errors.append(err)

            return ParseResult(
                ast=None,
                errors=errors,
                warnings=warnings,
                statistics=stats,
                source_filename=filename,
            )

    @staticmethod
    def _detect_program_name(stmts: list[HlasmStatement]) -> str | None:
        """Name the program after the label of its first control section.

        ``CSECT``, ``RSECT`` and ``START`` all begin an executable section.
        """
        for stmt in stmts:
            if (
                stmt.node_type == "ASSEMBLER_DIRECTIVE"
                and stmt.label
                and not stmt.in_macro_definition
                and stmt.opcode.upper() in _SECTION_DIRECTIVES
            ):
                return stmt.label.upper()
        return None

    @staticmethod
    def _group_statements(tokens: list[Token]) -> list[tuple[int, list[Token]]]:
        """Group tokens into statements: one record plus its continuations.

        The lexer emits a statement's tokens contiguously, starting with its
        LABEL, OPCODE or BLANK_COMMENT. Continuation records produce no LABEL
        or OPCODE, so their tokens (such as their comment field) stay with the
        statement they continue even though they carry their own line number.
        """
        groups: list[tuple[int, list[Token]]] = []
        for tok in tokens:
            starts = tok.type in (TokenType.LABEL, TokenType.BLANK_COMMENT) or (
                tok.type == TokenType.OPCODE
                and (not groups or groups[-1][0] != tok.line)
            )
            if starts or not groups:
                groups.append((tok.line, [tok]))
            else:
                groups[-1][1].append(tok)
        return groups

    def _source_statements(self, tokens: list[Token]) -> list[SourceStatement]:
        """The statements of a token stream: label, opcode, operands, comment."""
        stmts: list[SourceStatement] = []
        for line_num, line_tokens in self._group_statements(tokens):
            label: str | None = None
            opcode: str | None = None
            operands = ""
            comments: list[str] = []
            for tok in line_tokens:
                if tok.type == TokenType.LABEL:
                    label = tok.value
                elif tok.type == TokenType.OPCODE:
                    opcode = tok.value
                elif tok.type == TokenType.OPERAND:
                    operands = tok.value
                elif tok.type == TokenType.COMMENT:
                    comments.append(tok.value)
            if opcode is None:
                continue
            stmts.append(
                SourceStatement(
                    line=line_num,
                    label=label,
                    opcode=opcode,
                    operands=operands,
                    comment=" ".join(comments),
                )
            )
        return stmts

    def _parse_member(self, text: str) -> list[SourceStatement]:
        """The statements of a macro library member."""
        return self._source_statements(self._lexer.tokenize(text))

    def _expand(
        self,
        tokens: list[Token],
        on_error: Callable[[Exception, int], None] | None = None,
    ) -> ExpansionResult:
        """Expand macro calls and members, or keep the source as written."""
        source = self._source_statements(tokens)
        if not self._expand_macros:
            return ExpansionResult([ExpandedStatement(s) for s in source], [], [])
        expander = MacroExpander(
            self._macro_library, self._parse_member, on_error=on_error
        )
        return expander.expand(source)

    def _build_statements(
        self,
        tokens: list[Token],
        collect_errors: list[ParseError] | None = None,
    ) -> tuple[list[HlasmStatement], int, ExpansionResult]:
        """Build statement AST nodes from tokens, macro calls expanded.

        Statements between ``MACRO`` and its ``MEND`` (definitions may nest)
        are marked ``in_macro_definition``: they are a template, not open code.
        The first ``END`` in open code ends the source module; the statements
        after it are not built, and their count is returned. Statements a
        macro call generated (or a member included) follow the call and carry
        a ``macro_origin``.

        With ``collect_errors``, a statement that fails to expand is kept
        unexpanded and one that fails to build is skipped; each failure is
        appended there. Without it the first failure propagates.
        """
        record_expand: Callable[[Exception, int], None] | None = None
        record_build: Callable[[Exception, int], None] | None = None
        if collect_errors is not None:
            record_expand = _recorder(
                collect_errors, "Macro expansion error", "statement kept unexpanded"
            )
            record_build = _recorder(
                collect_errors, "Parser error", "statement skipped"
            )
        expansion = self._expand(tokens, record_expand)
        stmts: list[HlasmStatement] = []
        macro_depth = 0
        ended = False
        ignored = 0

        for item in expansion.statements:
            if ended:
                ignored += 1
                continue
            try:
                stmt = self._build_statement(item)
            except Exception as exc:
                if record_build is None:
                    raise
                record_build(exc, item.stmt.line)
                continue
            if stmt is None:
                continue

            op_upper = item.stmt.opcode.upper()
            in_macro, macro_depth, is_end = _track_macro_def(
                op_upper, item, macro_depth
            )
            stmt.in_macro_definition = in_macro
            if is_end:
                ended = True
            stmts.append(stmt)

        return stmts, ignored, expansion

    @staticmethod
    def _build_statement(item: ExpandedStatement) -> HlasmStatement | None:
        """The AST node of one statement, None when it has no valid opcode."""
        raw = item.stmt
        loc = SourceLocation(line=raw.line, column=1)
        opcode = raw.opcode
        op_upper = opcode.upper()
        invocation = item.invocation

        stmt: HlasmStatement | None = None
        if op_upper in HLASM_ASSEMBLER_DIRECTIVES:
            stmt = AssemblerDirective(
                directive=opcode,
                location=loc,
                label=raw.label,
                operands=raw.operands,
            )
        elif op_upper == "EXEC" or (
            invocation is not None and invocation.source in ("inline", "library")
        ):
            # EXEC CICS / EXEC SQL blocks, and calls of macros whose
            # definition was found, are macro statements.
            macro = MacroStatement(
                macro_name=opcode,
                location=loc,
                label=raw.label,
                operands=raw.operands,
            )
            macro.invocation = invocation
            stmt = macro
        elif is_symbol_start(op_upper):
            # Machine instruction or a macro that is not available
            stmt = MachineInstruction(
                mnemonic=opcode,
                location=loc,
                label=raw.label,
                operands=raw.operands,
            )
        if stmt is None:
            return None
        stmt.comment = raw.comment
        stmt.macro_origin = item.origin
        return stmt


def _recorder(
    errors: list[ParseError], kind: str, outcome: str
) -> Callable[[Exception, int], None]:
    """An ``on_error`` callback that records a failure as a ParseError."""

    def record(exc: Exception, line: int) -> None:
        logger.debug("%s at line %d: %r", kind, line, exc, exc_info=exc)
        detail = str(exc) or type(exc).__name__
        errors.append(ParseError(f"{kind}: {detail}; {outcome}", line=line))

    return record


def _program_name_from_filename(filename: str | None) -> str | None:
    """Derive a program name from a filename: upper-cased basename, no extension.

    ``/src/asm/noname.asm`` becomes ``NONAME``. Both ``/`` and ``\\`` count as
    path separators so a Windows path given on any host is handled too.
    """
    if not filename:
        return None
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0] if "." in base[1:] else base
    return stem.upper() or None


def _track_macro_def(
    op_upper: str,
    item: ExpandedStatement,
    macro_depth: int,
) -> tuple[bool, int, bool]:
    """Return ``(in_macro_def, next_macro_depth, ends_module)`` for *item*."""
    if item.in_macro_def is not None:
        return item.in_macro_def, 0, op_upper == "END" and not item.in_macro_def
    if op_upper == "MACRO":
        macro_depth += 1
    in_macro = macro_depth > 0
    if op_upper == "MEND" and macro_depth:
        macro_depth -= 1
    return in_macro, macro_depth, op_upper == "END" and not in_macro


def parse_hlasm(
    source: str,
    filename: str | None = None,
    *,
    macro_library: MacroLibrary | None = None,
    macro_paths: Sequence[str | os.PathLike[str]] | None = None,
    expand_macros: bool = True,
    recovery_mode: ErrorRecoveryMode = ErrorRecoveryMode.FAIL_FAST,
) -> ParseResult:
    """Convenience function: parse HLASM source and return ParseResult.

    Args:
        source: HLASM source code as a string
        filename: Optional filename for error messages
        macro_library: Where macro definitions and ``COPY`` members are found
        macro_paths: Directories searched for macro/``COPY`` members
        expand_macros: False to keep macro calls as written
        recovery_mode: ``COLLECT_ALL`` to recover per statement and return
            the partial AST (see :class:`HlasmParser`)

    Returns:
        ParseResult with success status, AST, errors, and statistics
    """
    return HlasmParser(
        recovery_mode,
        macro_library=macro_library,
        macro_paths=macro_paths,
        expand_macros=expand_macros,
    ).parse(source, filename=filename)


__all__ = ["HlasmParser", "parse_hlasm"]
