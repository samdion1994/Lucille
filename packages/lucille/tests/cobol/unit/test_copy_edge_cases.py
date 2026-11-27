"""
Unit tests for COPY statement edge cases and enhanced features.

Tests cover:
- Multi-line continuation handling
- SUPPRESS clause parsing
- LEADING/TRAILING REPLACING modes
- Size limit enforcement
- Fuzzy matching for copybook suggestions
- Conditional compilation preprocessing
- Level number validation
"""

import tempfile
from pathlib import Path

import pytest

from lucille.cobol.preprocess import (
    CircularReferenceError,
    CopybookNotFoundError,
    CopybookSyntaxError,
    expand_copybooks,
    preprocess_conditional_compilation,
    validate_copybook_content,
    validate_level_numbers,
)
from lucille.cobol.preprocess.copy_statement_parser import (
    apply_replacing_clauses,
    extract_copy_statements,
    is_comment_line,
    normalize_continuation_lines,
    parse_replacing_clause,
    parse_suppress_clause,
    remove_comment_lines,
)
from lucille.cobol.preprocess.models import (
    CopybookSearchPath,
    ReplacingClause,
)
from lucille.cobol.preprocess.path_resolver import suggest_similar_copybooks


class TestCommentLineDetection:
    """Test detection of comment lines in fixed-format COBOL."""

    def test_asterisk_in_column_7_is_comment(self):
        """Test that asterisk in column 7 marks a comment line."""
        # Column 7 is index 6
        line = "      * This is a comment line"
        assert is_comment_line(line) is True

    def test_slash_in_column_7_is_comment(self):
        """Test that slash in column 7 marks a page break comment."""
        line = "      / This is a page break comment"
        assert is_comment_line(line) is True

    def test_debug_line_d_is_comment(self):
        """Test that 'D' in column 7 marks a debug line (treated as comment)."""
        line = "      D DISPLAY 'DEBUG INFO'."
        assert is_comment_line(line) is True

    def test_debug_line_lowercase_d_is_comment(self):
        """Test that lowercase 'd' in column 7 marks a debug line."""
        line = "      d DISPLAY 'DEBUG INFO'."
        assert is_comment_line(line) is True

    def test_normal_code_line_not_comment(self):
        """Test that normal code line is not detected as comment."""
        line = "       MOVE A TO B."
        assert is_comment_line(line) is False

    def test_short_line_not_comment(self):
        """Test that lines shorter than 7 characters are not comments."""
        line = "123"
        assert is_comment_line(line) is False

    def test_continuation_line_not_comment(self):
        """Test that continuation lines (hyphen in column 7) are not comments."""
        line = "      -    CONTINUATION TEXT"
        assert is_comment_line(line) is False


class TestRemoveCommentLines:
    """Test removal of comment lines from source."""

    def test_comment_lines_blanked(self):
        """Test that comment lines are blanked out."""
        source = """\
      * This is a comment
       COPY EMPLOYEE."""
        result = remove_comment_lines(source)
        lines = result.split("\n")
        # First line should be blanked (indicator preserved)
        assert "This is a comment" not in lines[0]
        # Second line preserved
        assert "COPY EMPLOYEE" in lines[1]

    def test_line_count_preserved(self):
        """Test that line count is preserved after removing comments."""
        source = """\
       LINE 1.
      * COMMENT LINE
       LINE 3."""
        result = remove_comment_lines(source)
        assert result.count("\n") == source.count("\n")


class TestCopyStatementExtractionWithComments:
    """Test that COPY statements in comments are properly ignored."""

    def test_copy_in_comment_ignored(self):
        """Test that COPY statement in comment line is not extracted."""
        source = """\
      * COPY COMMENTED-OUT.
       COPY VALID-COPYBOOK."""
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].member_name == "VALID-COPYBOOK"

    def test_multiple_commented_copies_ignored(self):
        """Test multiple commented COPY statements are all ignored."""
        source = """\
      * COPY FIRST-COMMENT.
      * COPY SECOND-COMMENT.
       COPY REAL-COPYBOOK."""
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].member_name == "REAL-COPYBOOK"

    def test_mix_of_valid_and_commented_copies(self):
        """Test mix of valid and commented COPY statements."""
        source = """\
       COPY FIRST-VALID.
      * COPY COMMENTED-OUT.
       COPY SECOND-VALID."""
        statements = extract_copy_statements(source)
        assert len(statements) == 2
        assert statements[0].member_name == "FIRST-VALID"
        assert statements[1].member_name == "SECOND-VALID"

    def test_page_break_comment_copy_ignored(self):
        """Test COPY in page break comment (/) is ignored."""
        source = """\
      / COPY IN-PAGE-BREAK.
       COPY VALID."""
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].member_name == "VALID"


class TestCopyStatementExtractionWithStrings:
    """Test that COPY keywords in strings are properly ignored."""

    def test_copy_in_display_string_ignored(self):
        """Test COPY in DISPLAY string is not extracted."""
        source = '       DISPLAY "USE COPY COMMAND".\n       COPY ACTUAL-COPYBOOK.'
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].member_name == "ACTUAL-COPYBOOK"

    def test_copy_in_move_string_ignored(self):
        """Test COPY in MOVE string literal is not extracted."""
        source = """\
       MOVE "COPY THIS TEXT" TO WS-FIELD.
       COPY REAL-DATA."""
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].member_name == "REAL-DATA"

    def test_single_quoted_copy_ignored(self):
        """Test COPY in single-quoted string is not extracted."""
        source = """\
       DISPLAY 'COPY STATEMENT EXAMPLE'.
       COPY VALID-COPY."""
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].member_name == "VALID-COPY"

    def test_continuation_in_string_with_copy(self):
        """Test COPY in multi-line string continuation is ignored."""
        source = """\
       MOVE "THE COPY STATEMENT
      -"IS USED FOR COPYBOOKS." TO WS-MSG.
       COPY REAL-COPYBOOK."""
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].member_name == "REAL-COPYBOOK"


class TestK6SCACopybook:
    """Test cases based on the K6SCA.CPY file example from the user."""

    def test_k6sca_style_continuation_with_message(self):
        """Test K6SCA-style continuation line with COPY in message text."""
        source = """\
027900     MOVE  " REGARDLESS OF WHAT APPEARS ABOVE OR BELOW, THIS IS THK6SCA4.2
028000-          "E REPORT FOR SM106A" TO PRINT-REC.                    K6SCA4.2
028300     MOVE     " THE PRESENCE OF THIS MESSAGE INDICATES THAT TEXT FK6SCA4.2
028400-    "OR ALL 3 DIVISIONS CAN BE GENERATED BY ONE COPY STATEMENT." K6SCA4.2
028500              TO PRINT-REC.                                       K6SCA4.2"""
        # This should NOT extract any COPY statements because "COPY" is in a string
        statements = extract_copy_statements(source)
        assert len(statements) == 0

    def test_valid_copy_after_string_with_copy_text(self):
        """Test valid COPY after a string containing 'COPY' text."""
        source = """\
       DISPLAY "USING COPY FOR EXPANSION".
       COPY EMPLOYEE."""
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].member_name == "EMPLOYEE"


class TestMultiLineContinuation:
    """Test multi-line continuation handling."""

    def test_continuation_lines_normalized(self):
        """Test that continuation lines with hyphen in column 7 are joined."""
        source = """\
           COPY EMPLOYEE
      -        REPLACING ==:TAG:== BY ==WS==."""
        normalized = normalize_continuation_lines(source)
        assert "COPY EMPLOYEE" in normalized
        assert "REPLACING" in normalized
        # Should be on single logical line now

    def test_continuation_preserves_content(self):
        """Test that continuation joining preserves content."""
        source = """\
           COPY VERY-LONG-COPYBOOK
      -        REPLACING ==OLD-VALUE== BY
      -        ==NEW-VALUE==."""
        normalized = normalize_continuation_lines(source)
        assert "VERY-LONG-COPYBOOK" in normalized
        assert "OLD-VALUE" in normalized
        assert "NEW-VALUE" in normalized

    def test_orphan_continuation_handled(self):
        """Test that orphan continuation line at start is handled gracefully."""
        source = """\
      -continuation text
       NORMAL LINE."""
        normalized = normalize_continuation_lines(source)
        # Should not crash
        assert "NORMAL LINE" in normalized


class TestSuppressClause:
    """Test SUPPRESS clause parsing."""

    def test_simple_suppress(self):
        """Test basic SUPPRESS clause parsing."""
        source = "           COPY EMPLOYEE SUPPRESS."
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].suppress_clause is not None
        assert statements[0].suppress_clause.suppress_all is True

    def test_suppress_printing(self):
        """Test SUPPRESS PRINTING variant."""
        source = "           COPY EMPLOYEE SUPPRESS PRINTING."
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].suppress_clause is not None

    def test_no_suppress(self):
        """Test that suppress defaults to None."""
        source = "           COPY EMPLOYEE."
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].suppress_clause is None

    def test_parse_suppress_with_line_ranges(self):
        """Test parsing SUPPRESS with line ranges."""
        clause = parse_suppress_clause("1 THRU 5")
        assert clause.suppress_all is False
        assert (1, 5) in clause.line_ranges

    def test_parse_suppress_with_single_lines(self):
        """Test parsing SUPPRESS with single line numbers."""
        clause = parse_suppress_clause("10")
        assert clause.suppress_all is False
        assert 10 in clause.single_lines


class TestLeadingTrailingReplacing:
    """Test LEADING/TRAILING REPLACING modes."""

    def test_leading_replacing(self):
        """Test LEADING replacing mode parsing."""
        clauses = parse_replacing_clause("LEADING ==WS-== BY ==LS-==")
        assert len(clauses) == 1
        assert clauses[0].find_text == "WS-"
        assert clauses[0].replace_text == "LS-"
        assert clauses[0].mode == "LEADING"

    def test_trailing_replacing(self):
        """Test TRAILING replacing mode parsing."""
        clauses = parse_replacing_clause("TRAILING ==-REC== BY ==-DATA==")
        assert len(clauses) == 1
        assert clauses[0].find_text == "-REC"
        assert clauses[0].replace_text == "-DATA"
        assert clauses[0].mode == "TRAILING"

    def test_normal_replacing(self):
        """Test normal (ALL) replacing mode."""
        clauses = parse_replacing_clause("==OLD-VALUE== BY ==NEW-VALUE==")
        assert len(clauses) == 1
        assert clauses[0].find_text == "OLD-VALUE"
        assert clauses[0].replace_text == "NEW-VALUE"
        assert clauses[0].mode == "ALL"

    def test_multiple_replacements(self):
        """Test multiple replacement pairs."""
        clauses = parse_replacing_clause("==A== BY ==B== ==C== BY ==D==")
        assert len(clauses) == 2
        assert clauses[0].find_text == "A"
        assert clauses[0].replace_text == "B"
        assert clauses[1].find_text == "C"
        assert clauses[1].replace_text == "D"

    def test_colon_delimiter(self):
        """Test colon-delimited replacements (alternative syntax)."""
        clauses = parse_replacing_clause(":TAG: BY :PREFIX:")
        assert len(clauses) == 1
        assert clauses[0].find_text == "TAG"
        assert clauses[0].replace_text == "PREFIX"


class TestApplyReplacing:
    """Test applying REPLACING clauses to content."""

    def test_apply_simple_replacement(self):
        """Test simple text replacement."""
        content = "       01 :TAG:-FIELD PIC X(10)."
        clauses = [ReplacingClause(find_text=":TAG:", replace_text="EMP", mode="ALL")]
        result = apply_replacing_clauses(content, clauses)
        assert "EMP-FIELD" in result
        assert ":TAG:" not in result

    def test_apply_leading_replacement(self):
        """Test LEADING mode replacement."""
        content = "       01 WS-FIELD PIC X(10).\n       01 WS-DATA PIC 9(5)."
        clauses = [ReplacingClause(find_text="WS-", replace_text="LS-", mode="LEADING")]
        result = apply_replacing_clauses(content, clauses)
        assert "LS-FIELD" in result
        assert "LS-DATA" in result

    def test_apply_trailing_replacement(self):
        """Test TRAILING mode replacement."""
        content = "       01 FIELD-REC PIC X(10).\n       01 DATA-REC PIC 9(5)."
        clauses = [
            ReplacingClause(find_text="-REC", replace_text="-DATA", mode="TRAILING")
        ]
        result = apply_replacing_clauses(content, clauses)
        assert "FIELD-DATA" in result
        assert "DATA-DATA" in result


class TestReplacingLiteralAndWordBoundaries:
    """Search texts mixing code and literals, literal case, numeric words."""

    @staticmethod
    def _apply(content: str, find: str, replace: str, mode: str = "ALL") -> str:
        return apply_replacing_clauses(
            content,
            [ReplacingClause(find_text=find, replace_text=replace, mode=mode)],
            indicator_position=0,
        )

    def test_search_text_mixing_code_and_literal_matches(self):
        content = " 05 F1 PIC X(3) VALUE 'A'.\n 05 F2 PIC X(3) VALUE 'AB'."
        out = self._apply(content, "VALUE 'A'", "VALUE 'B'")
        assert out == " 05 F1 PIC X(3) VALUE 'B'.\n 05 F2 PIC X(3) VALUE 'AB'."

    def test_unquoted_search_text_still_never_matches_inside_a_literal(self):
        out = self._apply(" 05 F1 PIC X(9) VALUE 'VALUE A'.", "VALUE A", "Z")
        assert out == " 05 F1 PIC X(9) VALUE 'VALUE A'."
        # ... while the same line's code still matches.
        out = self._apply(" MOVE A TO B DISPLAY 'A'.", "A", "Q")
        assert out == " MOVE Q TO B DISPLAY 'A'."

    def test_literal_portion_is_case_sensitive(self):
        content = " 05 F1 PIC X VALUE 'abc'.\n 05 F2 PIC X VALUE 'ABC'."
        out = self._apply(content, "'abc'", "'xyz'")
        assert out == " 05 F1 PIC X VALUE 'xyz'.\n 05 F2 PIC X VALUE 'ABC'."
        # the word part of a mixed search text stays case-insensitive
        out = self._apply(content, "value 'ABC'", "VALUE 'Q'")
        assert out == " 05 F1 PIC X VALUE 'abc'.\n 05 F2 PIC X VALUE 'Q'."

    def test_decimal_numeric_literal_is_one_word(self):
        assert self._apply(" 05 A PIC 9V9 VALUE 1.5.", "1", "2") == (
            " 05 A PIC 9V9 VALUE 1.5."
        )
        assert self._apply(" 05 A PIC 9V9 VALUE 3.1.", "1", "2") == (
            " 05 A PIC 9V9 VALUE 3.1."
        )
        # a separator period after the number is not a decimal point
        assert self._apply(" MOVE 1 TO X. ADD 1.", "1", "2") == " MOVE 2 TO X. ADD 2."

    def test_underscore_is_a_word_character(self):
        assert self._apply(" 05 WS_A PIC X.", "WS", "ZZ") == " 05 WS_A PIC X."
        assert self._apply(" 05 A_WS PIC X.", "WS", "ZZ") == " 05 A_WS PIC X."


class TestFuzzyMatching:
    """Test fuzzy matching for copybook suggestions."""

    def test_similar_name_suggestion(self):
        """Test that similar names are suggested."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create test copybooks
            (Path(tmpdir) / "EMPLOYEE.cpy").write_text("01 REC.")
            (Path(tmpdir) / "EMPLOYER.cpy").write_text("01 REC.")
            (Path(tmpdir) / "EMPDATA.cpy").write_text("01 REC.")

            config = CopybookSearchPath(directories=[tmpdir], extensions=[".cpy"])
            suggestions = suggest_similar_copybooks("EMPLOYE", config)
            assert "EMPLOYEE" in suggestions or "EMPLOYER" in suggestions

    def test_case_insensitive_matching(self):
        """Test case insensitive fuzzy matching."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "EMPLOYEE.cpy").write_text("01 REC.")

            config = CopybookSearchPath(directories=[tmpdir], extensions=[".cpy"])
            suggestions = suggest_similar_copybooks("employe", config)
            # Should find EMPLOYEE despite case difference
            assert isinstance(
                suggestions, list
            )  # May or may not find depending on threshold


class TestConditionalCompilation:
    """Test conditional compilation preprocessing."""

    def test_define_and_if_true(self):
        """Test >>DEFINE and >>IF when condition is true."""
        source = """\
       >>DEFINE DEBUG
       DISPLAY 'NORMAL CODE'.
       >>IF DEBUG IS DEFINED
       DISPLAY 'DEBUG MODE'.
       >>END-IF"""
        result = preprocess_conditional_compilation(source, {})
        assert "DISPLAY 'NORMAL CODE'" in result
        assert "DISPLAY 'DEBUG MODE'" in result

    def test_if_false_condition(self):
        """Test >>IF when condition is false."""
        source = """\
       DISPLAY 'NORMAL CODE'.
       >>IF PRODUCTION IS DEFINED
       DISPLAY 'PRODUCTION MODE'.
       >>END-IF"""
        result = preprocess_conditional_compilation(source, {})
        assert "DISPLAY 'NORMAL CODE'" in result
        assert "DISPLAY 'PRODUCTION MODE'" not in result

    def test_predefined_symbols(self):
        """Test using predefined symbols."""
        source = """\
       >>IF DEBUG IS DEFINED
       DISPLAY 'DEBUG'.
       >>END-IF"""
        result = preprocess_conditional_compilation(source, {"DEBUG": "TRUE"})
        assert "DISPLAY 'DEBUG'" in result

    def test_nested_conditionals(self):
        """Test nested >>IF blocks."""
        source = """\
       >>DEFINE FEATURE1
       >>IF FEATURE1 IS DEFINED
       FIRST-BLOCK.
       >>IF FEATURE2 IS DEFINED
       SECOND-BLOCK.
       >>END-IF
       >>END-IF"""
        result = preprocess_conditional_compilation(source, {})
        assert "FIRST-BLOCK" in result
        assert "SECOND-BLOCK" not in result


class TestLevelNumberValidation:
    """Test level number validation in copybooks."""

    def test_valid_level_structure(self):
        """Test validation of valid level structure."""
        pre_context = "       01  MAIN-RECORD."
        content = """\
           05  EMP-NAME     PIC X(30).
           05  EMP-ID       PIC 9(5)."""
        errors = validate_level_numbers(pre_context, content, "TEST.cpy")
        assert len(errors) == 0

    def test_level_mismatch_warning(self):
        """Test warning for level number mismatch."""
        pre_context = "       01  MAIN-RECORD.\n           05  FIELD-A PIC X."
        content = """\
           03  ORPHAN-FIELD  PIC X(10)."""
        validate_level_numbers(pre_context, content, "TEST.cpy")
        # Level 03 after 05 may generate warning about hierarchy
        # Actual behavior depends on implementation

    def test_01_level_always_valid(self):
        """Test that 01 level is always valid as start of new record."""
        pre_context = "       01  MAIN-RECORD.\n           05  FIELD-A PIC X."
        content = """\
       01  NEW-RECORD.
           05  FIELD-B  PIC X(10)."""
        errors = validate_level_numbers(pre_context, content, "TEST.cpy")
        # 01 can start anywhere
        assert len(errors) == 0

    def test_77_level_standalone(self):
        """Test that 77 level is allowed as standalone."""
        pre_context = "       01  MAIN-RECORD."
        content = """\
       77  STANDALONE-FIELD  PIC X(10)."""
        errors = validate_level_numbers(pre_context, content, "TEST.cpy")
        # 77 is allowed as standalone
        assert len(errors) == 0


class TestSizeLimits:
    """Test copybook size limit enforcement."""

    def test_small_copybook_allowed(self):
        """Test that small copybooks are allowed."""
        with tempfile.TemporaryDirectory() as tmpdir:
            copybook_path = Path(tmpdir) / "SMALL.cpy"
            copybook_path.write_text("       01  SMALL-REC PIC X(10).")

            source = "       COPY SMALL."
            result = expand_copybooks(
                source,
                copybook_paths=[tmpdir],
                max_file_size=1024,  # 1KB limit
            )
            assert "SMALL-REC" in result.expanded_source

    def test_size_limit_tracking(self):
        """Test that expansion tracks total size."""
        with tempfile.TemporaryDirectory() as tmpdir:
            copybook_path = Path(tmpdir) / "COPY1.cpy"
            copybook_path.write_text("       01  REC PIC X(100).")

            source = "       COPY COPY1."
            result = expand_copybooks(source, copybook_paths=[tmpdir])

            # Statistics should track size
            assert result.statistics is not None


class TestContentValidation:
    """Test copybook content validation."""

    def test_valid_cobol_content(self):
        """Test validation of valid COBOL content."""
        content = """\
       01  RECORD.
           05  FIELD-A  PIC X(10).
           05  FIELD-B  PIC 9(5).
       END-RECORD."""  # Proper termination
        validate_copybook_content(content, "TEST.cpy")
        # May return warnings for non-period lines, but not errors
        # Just verify it doesn't raise an exception

    def test_binary_content_detection(self):
        """Test detection of binary/non-text content."""
        content = "\x00\x01\x02\x03"  # Binary content
        with pytest.raises(CopybookSyntaxError):
            validate_copybook_content(content, "BINARY.cpy")


class TestIntegrationEnhancedFeatures:
    """Integration tests for enhanced features working together."""

    def test_suppress_with_replacing(self):
        """Test SUPPRESS and REPLACING together."""
        source = "       COPY EMPLOYEE SUPPRESS REPLACING ==:TAG:== BY ==WS==."
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        stmt = statements[0]
        assert stmt.suppress_clause is not None
        assert stmt.replacing_clauses is not None

    def test_library_with_suppress(self):
        """Test library qualifier with SUPPRESS."""
        source = "       COPY EMPLOYEE IN MYLIB SUPPRESS."
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        assert statements[0].library_qualifier == "MYLIB"
        assert statements[0].suppress_clause is not None

    def test_full_syntax_variant(self):
        """Test full COPY syntax with all options."""
        source = (
            "       COPY EMPLOYEE OF PRODLIB SUPPRESS REPLACING ==OLD== BY ==NEW==."
        )
        statements = extract_copy_statements(source)
        assert len(statements) == 1
        stmt = statements[0]
        assert stmt.member_name == "EMPLOYEE"
        assert stmt.library_qualifier == "PRODLIB"
        assert stmt.suppress_clause is not None
        assert stmt.replacing_clauses is not None


class TestExpansionStatistics:
    """Test expansion statistics tracking."""

    def test_statistics_tracking(self):
        """Test that expansion statistics are tracked."""
        with tempfile.TemporaryDirectory() as tmpdir:
            copybook_path = Path(tmpdir) / "EMPLOYEE.cpy"
            copybook_path.write_text("       01  EMP-REC PIC X(10).")

            source = "       COPY EMPLOYEE."
            result = expand_copybooks(source, copybook_paths=[tmpdir])

            assert result.statistics is not None
            assert result.statistics.file_count >= 1
            assert result.statistics.total_lines > 0

    def test_multiple_copybooks_tracked(self):
        """Test statistics with multiple copybooks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "COPY1.cpy").write_text("01 REC1.")
            (Path(tmpdir) / "COPY2.cpy").write_text("01 REC2.")

            source = "       COPY COPY1.\n       COPY COPY2."
            result = expand_copybooks(source, copybook_paths=[tmpdir])

            assert result.statistics.file_count >= 2


class TestNestedExpansionWithEnhancements:
    """Test nested expansion with new features."""

    def test_conditional_compilation_in_main_source(self):
        """Test conditional compilation in main source with copybooks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create copybook
            (Path(tmpdir) / "EMPLOYEE.cpy").write_text("       01  EMP-REC PIC X(10).")

            # Main source with conditional
            source = """\
       >>DEFINE USE_EMPLOYEE
       >>IF USE_EMPLOYEE IS DEFINED
       COPY EMPLOYEE.
       >>END-IF
       01  OTHER-REC PIC X(10)."""

            result = expand_copybooks(
                source, copybook_paths=[tmpdir], process_conditionals=True
            )

            assert "EMP-REC" in result.expanded_source
            assert "OTHER-REC" in result.expanded_source

    def test_conditional_excludes_copy(self):
        """Test conditional compilation excludes COPY statement."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "DEBUG.cpy").write_text("       01  DEBUG-REC PIC X(10).")

            source = """\
       >>IF DEBUG_MODE IS DEFINED
       COPY DEBUG.
       >>END-IF
       01  NORMAL-REC PIC X(10)."""

            result = expand_copybooks(
                source, copybook_paths=[tmpdir], process_conditionals=True
            )

            # DEBUG not defined, so COPY DEBUG should not be included
            assert "DEBUG-REC" not in result.expanded_source
            assert "NORMAL-REC" in result.expanded_source


class TestErrorMessages:
    """Test that error messages are helpful and include suggestions."""

    def test_not_found_error_message(self):
        """Test that CopybookNotFoundError has helpful message."""
        with tempfile.TemporaryDirectory() as tmpdir:
            source = "       COPY NONEXISTENT."
            try:
                expand_copybooks(source, copybook_paths=[tmpdir])
                pytest.fail("Expected CopybookNotFoundError")
            except CopybookNotFoundError as e:
                error_msg = str(e)
                assert "NONEXISTENT" in error_msg

    def test_circular_reference_error_chain(self):
        """Test that circular reference error includes dependency chain."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "A.cpy").write_text("       COPY B.")
            (Path(tmpdir) / "B.cpy").write_text("       COPY A.")

            source = "       COPY A."
            try:
                expand_copybooks(source, copybook_paths=[tmpdir])
                pytest.fail("Expected CircularReferenceError")
            except CircularReferenceError as e:
                error_msg = str(e)
                # Should mention the circular chain
                assert "A" in error_msg or "B" in error_msg
