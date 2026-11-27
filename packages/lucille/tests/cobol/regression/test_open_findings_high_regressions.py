"""Regression tests for the HIGH-severity audit findings H1-H8 (see design/cobol/CHANGELOG.md).

Each test class documents exactly what was broken (per the finding) and
locks down the corrected behavior so future refactors cannot silently
re-introduce the same gap. Test class names carry the finding ID (H1-H9)
for direct traceability back to the report.
"""

from __future__ import annotations

import logging
import os
import tempfile
import textwrap

import pytest

from lucille.cobol.analysis import MoveTypeChecker
from lucille.cobol.frontend.exceptions import ParseError
from lucille.cobol.models.statements import (
    ComputeStatement,
    InspectStatement,
    IOCloseStatement,
    MoveStatement,
    PerformStatement,
    SetStatement,
    StringStatement,
    UnstringStatement,
)
from lucille.cobol.preprocess import PathTraversalError
from lucille.cobol.preprocess.models import CopybookSearchPath
from lucille.cobol.preprocess.path_resolver import (
    PathResolver,
    validate_path_within_directory,
)
from tests.cobol._builders import FAIL_FAST, parse


def _proc_program(procedure_body: str) -> str:
    """Wrap bare PROCEDURE DIVISION statements in a minimal COBOL program."""
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 WS-X PIC X.
        01 WS-PTR USAGE POINTER.
        01 WS-TARGET USAGE POINTER.
        PROCEDURE DIVISION.
        MAIN-PARA.
        {procedure_body}
        """)


def _compute_program(procedure_body: str) -> str:
    """Wrap bare PROCEDURE DIVISION statements with numeric data items for COMPUTE tests."""
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 X PIC 9(4).
        01 A PIC 9(4).
        01 B PIC 9(4).
        PROCEDURE DIVISION.
        MAIN-PARA.
        {procedure_body}
        """)


def _statements(result):
    proc = result.ast.procedure_division
    if proc.paragraphs:
        return proc.paragraphs[0].statements
    if proc.sections and proc.sections[0].paragraphs:
        return proc.sections[0].paragraphs[0].statements
    return []


class TestH1SetAddressOf:
    """H1 — SET ADDRESS OF x TO y produced an empty SetStatement.

    OF lexes as its own dedicated TokenType (not IDENTIFIER), so the
    target-collection loop's ``else: break`` fired immediately on OF and
    never reached the pointer/TO/target tokens that followed.
    """

    def test_set_address_of_populates_target_and_value(self):
        result = parse(
            _proc_program("    SET ADDRESS OF WS-PTR TO WS-TARGET.\n"),
            recovery=FAIL_FAST,
        )
        set_stmts = [s for s in _statements(result) if isinstance(s, SetStatement)]
        assert len(set_stmts) == 1
        stmt = set_stmts[0]
        assert stmt.targets == ["WS-PTR"]
        assert stmt.set_type == "TO"
        assert stmt.value == "WS-TARGET"
        assert not any("Unparsed tokens" in w for w in result.warnings), result.warnings


class TestH1bSetToAddressOf:
    """Companion to H1 — SET x TO ADDRESS OF y (ADDRESS OF on the *value*
    side) left ``OF``/the identifier unconsumed after the TO branch only
    captured the ``ADDRESS`` token itself as the value. The leftover
    ``OF <identifier>`` tokens were then silently reinterpreted as spurious
    paragraph headers by the enclosing PROCEDURE DIVISION parser, with
    ``result.success`` still True and no errors/warnings raised.
    """

    def test_set_to_address_of_populates_value_and_flag(self):
        result = parse(
            _proc_program("    SET WS-PTR TO ADDRESS OF WS-TARGET.\n"),
            recovery=FAIL_FAST,
        )
        set_stmts = [s for s in _statements(result) if isinstance(s, SetStatement)]
        assert len(set_stmts) == 1
        stmt = set_stmts[0]
        assert stmt.targets == ["WS-PTR"]
        assert stmt.set_type == "TO"
        assert stmt.value == "WS-TARGET"
        assert stmt.value_is_address_of is True

    def test_set_to_address_of_does_not_create_spurious_paragraphs(self):
        result = parse(
            _proc_program("    SET WS-PTR TO ADDRESS OF WS-TARGET.\n"),
            recovery=FAIL_FAST,
        )
        proc = result.ast.procedure_division
        assert [p.paragraph_name for p in proc.paragraphs] == ["MAIN-PARA"]

    def test_set_to_plain_value_flag_stays_false(self):
        result = parse(_proc_program("    SET WS-PTR TO NULL.\n"), recovery=FAIL_FAST)
        set_stmts = [s for s in _statements(result) if isinstance(s, SetStatement)]
        assert len(set_stmts) == 1
        assert set_stmts[0].value_is_address_of is False


class TestH2ComputeUnbalancedParens:
    """H2 — COMPUTE with unbalanced parentheses was silently accepted and
    could swallow the following statement.

    ``paren_depth`` was only used to gate the statement-boundary check
    (which fired only at ``paren_depth == 0``); once left non-zero by a
    stray '(' it never returned to zero, so a well-formed statement
    immediately following the malformed COMPUTE got folded into the
    expression string instead of being parsed on its own.
    """

    def test_unbalanced_parens_reported_as_error(self):
        result = parse(
            _compute_program("    COMPUTE X = ((A + B)\n    DISPLAY 'DONE'.\n"),
            recovery=FAIL_FAST,
        )
        assert result.success is False
        assert any("unbalanced parentheses" in str(e).lower() for e in result.errors), (
            result.errors
        )

    def test_unbalanced_parens_does_not_swallow_following_statement(self):
        result = parse(
            _compute_program("    COMPUTE X = ((A + B)\n    DISPLAY 'DONE'.\n")
        )
        stmts = _statements(result)
        display_stmts = [s for s in stmts if type(s).__name__ == "DisplayStatement"]
        assert len(display_stmts) == 1
        assert display_stmts[0].display_items == ['"DONE"']
        compute_stmts = [s for s in stmts if isinstance(s, ComputeStatement)]
        assert not any("DISPLAY" in (c.expression or "") for c in compute_stmts), (
            compute_stmts
        )

    def test_balanced_parens_still_parse_cleanly(self):
        result = parse(
            _compute_program("    COMPUTE X = ((A + B) * 2).\n"), recovery=FAIL_FAST
        )
        assert result.success is True
        assert result.errors == []


def _perform_program(perform_stmt: str) -> str:
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 WS-COUNT PIC 9(2).
        PROCEDURE DIVISION.
        MAIN-PARA.
        {perform_stmt}
        PARA-1.
            DISPLAY 'X'.
        """)


class TestH3PerformTrailingIdentifier:
    """H3 — PERFORM para-name JUNK-TOKEN. silently dropped the trailing
    identifier: no set_times_clause() call, no warning at all
    (errors=[], warnings=[]), times_count stayed None. The dangling
    identifier + period was then left for the procedure-division parser to
    misread as the start of a new (empty) paragraph.
    """

    def test_trailing_junk_identifier_reported_not_silently_dropped(self):
        result = parse(
            _perform_program("    PERFORM PARA-1 JUNK-TOKEN.\n"), recovery=FAIL_FAST
        )
        perform_stmts = [
            s for s in _statements(result) if isinstance(s, PerformStatement)
        ]
        assert len(perform_stmts) == 1
        assert perform_stmts[0].times_count is None
        assert any("JUNK-TOKEN" in w for w in result.warnings), result.warnings
        paragraph_names = [
            p.paragraph_name for p in result.ast.procedure_division.paragraphs
        ]
        assert "JUNK-TOKEN" not in paragraph_names

    def test_numeric_times_clause_still_parses(self):
        result = parse(
            _perform_program("    PERFORM PARA-1 5 TIMES.\n"), recovery=FAIL_FAST
        )
        perform_stmts = [
            s for s in _statements(result) if isinstance(s, PerformStatement)
        ]
        assert perform_stmts[0].times_count == 5
        assert result.warnings == []

    def test_variable_times_clause_still_parses(self):
        result = parse(
            _perform_program("    PERFORM PARA-1 WS-COUNT TIMES.\n"), recovery=FAIL_FAST
        )
        perform_stmts = [
            s for s in _statements(result) if isinstance(s, PerformStatement)
        ]
        assert perform_stmts[0].times_count == "WS-COUNT"
        assert result.warnings == []

    def test_missing_period_before_real_verb_not_swallowed(self):
        # PURGE lexes as a plain IDENTIFIER (no dedicated TokenType); it
        # must not be absorbed as a bogus TIMES candidate just because it
        # follows a PERFORM target with no separating period. (PURGE has
        # had a registered parser since 2026-09-02, so the verb now yields
        # its own PurgeStatement instead of an "unsupported" warning.)
        result = parse(
            _perform_program("    PERFORM PARA-1\n    PURGE WS-COUNT.\n"),
            recovery=FAIL_FAST,
        )
        stmts = _statements(result)
        types = [type(s).__name__ for s in stmts]
        assert "PerformStatement" in types
        assert "PurgeStatement" in types, types
        assert result.warnings == []


class TestH4PerformBareExceptLogging:
    """H4 — perform_parser.py had 5 bare ``except ParseError: pass`` sites
    with zero logging (not even DEBUG), unlike the shared
    ``try_parse_nested_statement`` helper in _utils.py. A VARYING/UNTIL/
    inline-body parse failure could vanish completely untraceable.
    """

    def test_inline_statement_parse_failure_is_logged_at_debug(
        self, monkeypatch, caplog
    ):
        from lucille.cobol.parsers.statements import (
            perform_parser as perform_parser_module,
        )

        def _raise(*args, **kwargs):
            raise ParseError("synthetic failure for H4 regression test")

        monkeypatch.setattr(perform_parser_module, "try_parse_nested_statement", _raise)

        caplog.set_level(logging.DEBUG, logger=perform_parser_module.__name__)

        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            PROCEDURE DIVISION.
            MAIN-PARA.
                PERFORM 3 TIMES
                    DISPLAY 'X'
                END-PERFORM.
                STOP RUN.
            """)
        # Must not raise/crash despite the injected nested-parse failure.
        parse(program, recovery=FAIL_FAST)
        assert any(
            "PERFORM inline statement body parse suppressed" in rec.message
            for rec in caplog.records
        ), [rec.message for rec in caplog.records]


class TestH5MoveTypeCheckerUnresolvedCount:
    """H5 — MoveTypeChecker silently skipped every unresolvable MOVE with
    no count: UNKNOWN/FIGURATIVE source category -> return; UNKNOWN target
    category -> continue. A MoveTypeReport with violations=[] gave a false
    all-clear indistinguishable from "everything was actually checked".
    """

    def test_undeclared_identifiers_are_counted_as_unresolved(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-X PIC X.
            PROCEDURE DIVISION.
            MAIN-PARA.
                MOVE UNDECLARED-1 TO WS-X.
                MOVE UNDECLARED-2 TO WS-X.
                MOVE UNDECLARED-3 TO WS-X.
            """)
        result = parse(program, recovery=FAIL_FAST)
        report = MoveTypeChecker().check(result.ast)
        assert report.violations == []
        assert report.unresolved_count == 3
        assert report.to_dict()["unresolved_count"] == 3

    def test_resolvable_moves_do_not_inflate_unresolved_count(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-A PIC X(5).
            01 WS-B PIC X(5).
            PROCEDURE DIVISION.
            MAIN-PARA.
                MOVE WS-A TO WS-B.
            """)
        result = parse(program, recovery=FAIL_FAST)
        report = MoveTypeChecker().check(result.ast)
        assert report.unresolved_count == 0


def _close_program(close_stmt: str) -> str:
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        PROCEDURE DIVISION.
        MAIN-PARA.
        {close_stmt}
        """)


class TestH8CloseCombinedOptions:
    """H8 — CLOSE used an if/elif chain across REEL/UNIT/WITH (one branch
    per file, applied only once), and the outer per-file loop required the
    next token to be a plain IDENTIFIER to continue -- so once one option
    was consumed, a following non-IDENTIFIER clause token (e.g. WITH)
    ended the whole loop. ``CLOSE F REEL WITH NO REWIND.`` kept only
    ``reel: true`` and silently dropped ``no_rewind``, only warn-masked.
    """

    def test_reel_with_no_rewind_both_survive(self):
        result = parse(
            _close_program("    CLOSE F REEL WITH NO REWIND.\n"), recovery=FAIL_FAST
        )
        assert result.warnings == []
        close_stmts = [
            s for s in _statements(result) if isinstance(s, IOCloseStatement)
        ]
        assert len(close_stmts) == 1
        options = close_stmts[0].close_options["F"]
        assert options["reel"] is True
        assert options["no_rewind"] is True

    def test_multiple_files_with_distinct_combined_options(self):
        program = _close_program("    CLOSE F1 REEL WITH NO REWIND F2 WITH LOCK.\n")
        result = parse(program, recovery=FAIL_FAST)
        assert result.warnings == []
        close_stmts = [
            s for s in _statements(result) if isinstance(s, IOCloseStatement)
        ]
        options = close_stmts[0].close_options
        assert options["F1"]["reel"] is True
        assert options["F1"]["no_rewind"] is True
        assert options["F2"]["with_lock"] is True
        assert options["F2"]["reel"] is False

    def test_plain_close_still_parses(self):
        result = parse(_close_program("    CLOSE F.\n"), recovery=FAIL_FAST)
        assert result.warnings == []
        close_stmts = [
            s for s in _statements(result) if isinstance(s, IOCloseStatement)
        ]
        options = close_stmts[0].close_options["F"]
        assert options == {
            "reel": False,
            "unit": False,
            "no_rewind": False,
            "with_lock": False,
            "for_removal": False,
        }


class TestH7UnterminatedStringWarns:
    """H7 — an unterminated string literal in the default (free-form-lexed)
    parse path was fully silent: lexer.py's error was gated on
    ``if not self.free_form``, and ``CobolParser.parse`` always lexes with
    ``free_form=True`` after normalization, so the literal was silently
    closed at the line boundary with no error and no warning. The lexer
    now records a warning (surfaced via ``ParseResult.warnings``) instead
    of staying silent, without promoting it to a hard error -- a lone
    quote can legitimately appear in a free-form comment.
    """

    def test_unclosed_quote_in_default_path_produces_warning(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            PROCEDURE DIVISION.
            MAIN-PARA.
                DISPLAY "UNCLOSED
                DISPLAY "AFTER".
            """)
        result = parse(program)
        assert result.errors == []
        assert any("Unterminated string literal" in w for w in result.warnings), (
            result.warnings
        )

    def test_well_formed_strings_produce_no_warning(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            PROCEDURE DIVISION.
            MAIN-PARA.
                DISPLAY "CLOSED".
                DISPLAY "ALSO CLOSED".
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.warnings == []

    def test_following_statement_still_parses_after_unclosed_literal(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            PROCEDURE DIVISION.
            MAIN-PARA.
                DISPLAY "UNCLOSED
                DISPLAY "AFTER".
            """)
        result = parse(program)
        stmts = _statements(result)
        display_stmts = [s for s in stmts if type(s).__name__ == "DisplayStatement"]
        assert len(display_stmts) == 2


class TestH6PathResolverContainment:
    """H6 — the Tier-2 (directory-index) copybook resolver fast path
    returned an indexed path with only an ``os.path.getsize()`` check --
    never ``validate_path_within_directory()``. Since the index is built via
    ``os.scandir()`` + ``entry.is_file()`` (which follows symlinks), a
    symlink inside a search directory pointing outside it would be served
    with no containment check. A live Windows symlink needs elevated
    privilege to create in CI, so this test drives the same code path by
    seeding ``_dir_index`` directly with an escaping absolute path -- this
    is exactly what a followed symlink would produce.

    Separately, the naive ``".." in file_path`` substring guard flagged
    filenames merely containing "..", e.g. "weird..name.cpy", as traversal
    attempts despite not being one.
    """

    def test_tier2_fast_path_rejects_index_entry_outside_search_dir(self):
        with (
            tempfile.TemporaryDirectory() as outside,
            tempfile.TemporaryDirectory() as inside,
        ):
            outside_file = os.path.join(outside, "SECRET.CPY")
            with open(outside_file, "w") as f:
                f.write("01 SECRET PIC X.\n")

            cfg = CopybookSearchPath(directories=[inside], extensions=[".CPY"])
            resolver = PathResolver(cfg)
            # Simulate what _build_directory_index() would produce if
            # os.scandir() had followed a symlink pointing outside `inside`.
            resolver._dir_index = {"SECRET": os.path.abspath(outside_file)}

            with pytest.raises(PathTraversalError):
                resolver.resolve("SECRET")

    def test_tier2_fast_path_still_resolves_legitimate_entries(self):
        with tempfile.TemporaryDirectory() as inside:
            member_file = os.path.join(inside, "MEMBER.CPY")
            with open(member_file, "w") as f:
                f.write("01 MEMBER PIC X.\n")

            cfg = CopybookSearchPath(directories=[inside], extensions=[".CPY"])
            resolver = PathResolver(cfg)
            resolved = resolver.resolve("MEMBER")
            assert os.path.abspath(resolved) == os.path.abspath(member_file)

    def test_filename_containing_dotdot_substring_is_not_a_false_positive(self):
        with tempfile.TemporaryDirectory() as base:
            weird = os.path.join(base, "weird..name.cpy")
            with open(weird, "w") as f:
                f.write("x")
            assert validate_path_within_directory(weird, base) is True

    def test_real_traversal_segment_is_still_rejected(self):
        with tempfile.TemporaryDirectory() as base:
            traversal_path = os.path.join(base, "..", "etc", "passwd")
            with pytest.raises(PathTraversalError):
                validate_path_within_directory(traversal_path, base)


class TestH9MissingPeriodParagraphBoundary:
    """H9 — a statement with no terminating period, immediately followed by
    what should be a new paragraph header, absorbed the paragraph name as a
    trailing operand instead of recognizing a paragraph boundary. Fixed via
    ``looks_like_paragraph_boundary()`` (``parsers/statements/_utils.py``):
    an operand-collection loop now stops when the current identifier (a)
    starts its own source line, (b) is immediately followed by a period or
    SECTION, and (c) is not a DATA DIVISION name -- mirroring COBOL's own
    paragraph-name-vs-operand disambiguator instead of guessing from grammar
    shape alone. Applied to the six statement parsers confirmed by direct
    repro to swallow the following paragraph: DISPLAY, MOVE, COMPUTE,
    STRING, UNSTRING, and INSPECT (both TALLYING and REPLACING).
    """

    def test_display_missing_period_does_not_swallow_next_paragraph(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            PROCEDURE DIVISION.
            MAIN-PARA.
                DISPLAY "X"
            NEXT-PARA.
                DISPLAY "Y".
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert [p.paragraph_name for p in paragraphs] == ["MAIN-PARA", "NEXT-PARA"]
        assert paragraphs[0].statements[0].display_items == ['"X"']
        assert paragraphs[1].statements[0].display_items == ['"Y"']
        assert any(
            "NEXT-PARA" in w and "missing its terminating period" in w
            for w in result.warnings
        ), result.warnings

    def test_move_missing_period_does_not_swallow_next_paragraph(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-A PIC X(5).
            01 WS-B PIC X(5).
            PROCEDURE DIVISION.
            MAIN-PARA.
                MOVE WS-A TO WS-B
            NEXT-PARA.
                DISPLAY "Y".
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert [p.paragraph_name for p in paragraphs] == ["MAIN-PARA", "NEXT-PARA"]
        move_stmt = paragraphs[0].statements[0]
        assert isinstance(move_stmt, MoveStatement)
        assert move_stmt.targets == ["WS-B"]
        assert any("NEXT-PARA" in w for w in result.warnings), result.warnings

    def test_compute_missing_period_does_not_swallow_next_paragraph(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 X PIC 9(4).
            01 A PIC 9(4).
            PROCEDURE DIVISION.
            MAIN-PARA.
                COMPUTE X = A + 1
            NEXT-PARA.
                DISPLAY "Y".
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert [p.paragraph_name for p in paragraphs] == ["MAIN-PARA", "NEXT-PARA"]
        compute_stmt = paragraphs[0].statements[0]
        assert isinstance(compute_stmt, ComputeStatement)
        assert "NEXT-PARA" not in (compute_stmt.expression or "")
        assert any("NEXT-PARA" in w for w in result.warnings), result.warnings

    def test_string_missing_period_does_not_swallow_next_paragraph(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-A PIC X(5).
            01 WS-OUT PIC X(20).
            PROCEDURE DIVISION.
            MAIN-PARA.
                STRING WS-A DELIMITED BY SIZE INTO WS-OUT
            NEXT-PARA.
                DISPLAY "Y".
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert [p.paragraph_name for p in paragraphs] == ["MAIN-PARA", "NEXT-PARA"]
        string_stmt = paragraphs[0].statements[0]
        assert isinstance(string_stmt, StringStatement)
        assert "NEXT-PARA" not in string_stmt.operands
        assert any("NEXT-PARA" in w for w in result.warnings), result.warnings

    def test_unstring_missing_period_does_not_swallow_next_paragraph(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-IN PIC X(20).
            01 WS-OUT1 PIC X(10).
            01 WS-OUT2 PIC X(10).
            PROCEDURE DIVISION.
            MAIN-PARA.
                UNSTRING WS-IN DELIMITED BY SPACE INTO WS-OUT1 WS-OUT2
            NEXT-PARA.
                DISPLAY "Y".
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert [p.paragraph_name for p in paragraphs] == ["MAIN-PARA", "NEXT-PARA"]
        unstring_stmt = paragraphs[0].statements[0]
        assert isinstance(unstring_stmt, UnstringStatement)
        assert [t["target"] for t in unstring_stmt.into_targets] == [
            "WS-OUT1",
            "WS-OUT2",
        ]
        assert any("NEXT-PARA" in w for w in result.warnings), result.warnings

    def test_inspect_tallying_missing_period_does_not_swallow_next_paragraph(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-IN PIC X(20).
            01 WS-COUNT PIC 9(4).
            PROCEDURE DIVISION.
            MAIN-PARA.
                INSPECT WS-IN TALLYING WS-COUNT FOR ALL 'A'
            NEXT-PARA.
                DISPLAY "Y".
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert [p.paragraph_name for p in paragraphs] == ["MAIN-PARA", "NEXT-PARA"]
        inspect_stmt = paragraphs[0].statements[0]
        assert isinstance(inspect_stmt, InspectStatement)
        assert [c["counter"] for c in inspect_stmt.tallying_clauses] == ["WS-COUNT"]
        assert any("NEXT-PARA" in w for w in result.warnings), result.warnings
        # Exactly one warning: the inner TALLYING loop's boundary check and
        # the outer "consume to period" trailer both see this token, but
        # only the trailer should record the warning.
        assert sum("NEXT-PARA" in w for w in result.warnings) == 1

    def test_inspect_replacing_missing_period_does_not_swallow_next_paragraph(self):
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-IN PIC X(20).
            PROCEDURE DIVISION.
            MAIN-PARA.
                INSPECT WS-IN REPLACING ALL 'A' BY 'B'
            NEXT-PARA.
                DISPLAY "Y".
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert [p.paragraph_name for p in paragraphs] == ["MAIN-PARA", "NEXT-PARA"]
        inspect_stmt = paragraphs[0].statements[0]
        assert isinstance(inspect_stmt, InspectStatement)
        assert len(inspect_stmt.replacing_clauses) == 1
        assert any("NEXT-PARA" in w for w in result.warnings), result.warnings

    def test_undeclared_trailing_operand_on_same_line_is_not_misread(self):
        # CUST-NAME is undeclared here (simulating an unexpanded COPY), but
        # it's on the same source line as DISPLAY -- a legitimate operand,
        # not a paragraph name -- so it must survive untouched, with no
        # warning at all.
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            PROCEDURE DIVISION.
            MAIN-PARA.
                DISPLAY CUST-NAME.
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        assert result.warnings == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert len(paragraphs) == 1
        assert paragraphs[0].statements[0].display_items == ["CUST-NAME"]

    def test_declared_operand_alone_on_continuation_line_is_not_misread(self):
        # WS-X is a legitimate DISPLAY operand wrapped onto its own
        # continuation line -- a normal COBOL style choice. Being first on
        # its line must not be enough by itself; the DATA DIVISION
        # cross-check must keep this from being misread as a paragraph.
        program = textwrap.dedent("""\
            IDENTIFICATION DIVISION.
            PROGRAM-ID. REGTEST.
            DATA DIVISION.
            WORKING-STORAGE SECTION.
            01 WS-X PIC X.
            PROCEDURE DIVISION.
            MAIN-PARA.
                DISPLAY
                    WS-X.
            """)
        result = parse(program, recovery=FAIL_FAST)
        assert result.errors == []
        assert result.warnings == []
        paragraphs = result.ast.procedure_division.paragraphs
        assert len(paragraphs) == 1
        assert paragraphs[0].statements[0].display_items == ["WS-X"]
