"""Regression tests for confirmed PL/I bugs fixed in audit pass."""

from __future__ import annotations

from lucille.pl1 import parse_pl1, tokenize_pl1
from lucille.pl1.lexer import TokenType
from lucille.pl1.parsers.statements.declare_scanner import scan_entry_declarations

# ---------------------------------------------------------------------------
# Bug 10: Distinct EntryDecl instances across factored DECLARE names
# ---------------------------------------------------------------------------


def test_factored_entry_decl_not_shared_between_param_and_non_param() -> None:
    """Marking a parameter EntryDecl variable=True must not mutate other factored names."""
    src = """\
MAIN: PROC(F1);
  DCL (F1, F2) ENTRY;
  CALL F1;
  CALL F2;
END MAIN;
"""
    result = parse_pl1(src)
    calls = {c.target: c for c in result.ast.calls}
    assert calls["F1"].is_dynamic is True
    assert calls["F2"].is_dynamic is False


# ---------------------------------------------------------------------------
# Bug 11: Per-item attributes inside factored DECLARE parentheses
# ---------------------------------------------------------------------------


def test_factored_declare_per_item_attributes_not_registered_as_names() -> None:
    """DCL (F1 VARIABLE, F2 EXTERNAL) ENTRY must apply VARIABLE per-item, not as a name."""
    tokens = tokenize_pl1("DCL (F1 VARIABLE, F2 EXTERNAL) ENTRY;")
    decls = scan_entry_declarations(tokens, 0)
    assert set(decls.keys()) == {"F1", "F2"}
    assert "VARIABLE" not in decls
    assert "EXTERNAL" not in decls
    assert decls["F1"].entry is True
    assert decls["F1"].variable is True
    assert decls["F2"].entry is True
    assert decls["F2"].variable is False
    assert decls["F1"] is not decls["F2"]


def test_factored_variable_entry_calls_filtered_properly() -> None:
    """Calling F1 from DCL (F1 VARIABLE, F2 EXTERNAL) ENTRY marks only F1 dynamic."""
    src = """\
MAIN: PROC;
  DCL (F1 VARIABLE, F2 EXTERNAL) ENTRY;
  CALL F1;
  CALL F2;
END MAIN;
"""
    result = parse_pl1(src)
    calls = {c.target: c for c in result.ast.calls}
    assert calls["F1"].is_dynamic is True
    assert calls["F2"].is_dynamic is False


# ---------------------------------------------------------------------------
# Bug 12: WHEN, OTHERWISE, and IF as assignment targets
# ---------------------------------------------------------------------------


def test_when_otherwise_if_assignments_do_not_corrupt_nesting_stack() -> None:
    """Assigning to WHEN, OTHERWISE, or IF must not push unpopped control-flow frames."""
    src = """\
MAIN: PROC;
  WHEN = 1;
  OTHERWISE = 2;
  IF = 3;
  IF(1) = 4;
  CALL AFTER_ASSIGN;
END MAIN;
"""
    result = parse_pl1(src)
    calls = {c.target: c for c in result.ast.calls}
    assert "AFTER_ASSIGN" in calls
    assert calls["AFTER_ASSIGN"].nesting == []


def test_parenthesised_if_condition_still_parsed_as_if_statement() -> None:
    """IF (A) = 1 THEN CALL X; must remain an IF statement, not an assignment."""
    src = """\
MAIN: PROC;
  IF (A) = 1 THEN
    CALL GUARDED;
  CALL AFTER_IF;
END MAIN;
"""
    result = parse_pl1(src)
    calls = {c.target: c for c in result.ast.calls}
    assert [ctx.type for ctx in calls["GUARDED"].nesting] == ["IF"]
    assert calls["AFTER_IF"].nesting == []


# ---------------------------------------------------------------------------
# Bug 13: Skip preprocessor procedure bodies (%NAME: PROC ... %END;)
# ---------------------------------------------------------------------------


def test_preprocessor_procedure_body_is_skipped() -> None:
    """Compile-time code inside %NAME: PROC ... %END; must not produce runtime calls."""
    src = """\
%HELPER: PROC(X) RETURNS(CHAR);
  DCL X CHAR;
  CALL COMPILE_TIME_ONLY;
  DO;
    CALL ALSO_COMPILE_TIME;
  END;
  %DO;
    CALL NESTED_PP_DO;
  %END;
  RETURN(X);
%END HELPER;

MAIN: PROC;
  CALL RUNTIME_SUB;
END MAIN;
"""
    result = parse_pl1(src)
    targets = [c.target for c in result.ast.calls]
    assert targets == ["RUNTIME_SUB"]


def test_preprocessor_proc_assignments_are_not_skipped_as_procedures() -> None:
    """%PROC=1; and %LBL: PROC(1)=2; are assignments, not preprocessor procedures."""
    src = """\
MAIN: PROC;
  %PROC = 1;
  %PROC(1) = 2;
  %LBL: PROC = 3;
  %LBL2: PROC(1) = 4;
  %GEN: PROC(X) RETURNS(CHAR);
    %PROC = 9;
    %INNER: PROC(1) = 10;
    CALL INSIDE_PP_PROC;
    RETURN(X);
  %END GEN;
  CALL AFTER_PP_ASSIGN;
END MAIN;
"""
    result = parse_pl1(src)
    targets = [c.target for c in result.ast.calls]
    assert targets == ["AFTER_PP_ASSIGN"]


def test_function_reference_inside_preprocessor_proc_is_excluded() -> None:
    """Function calls inside %GEN: PROC ... %END; are excluded while runtime ones stay."""
    src = """\
MAIN: PROC;
  DCL PP_FUNC ENTRY RETURNS(FIXED BIN(31));
  DCL REAL_FUNC ENTRY RETURNS(FIXED BIN(31));
  DCL BEFORE_FUNC ENTRY RETURNS(FIXED BIN(31));
  A = BEFORE_FUNC(0);
  %GEN: PROC(X) RETURNS(CHAR);
    X = PP_FUNC(1);
    RETURN(X);
  %END GEN;
  Y = REAL_FUNC(1);
END MAIN;
"""
    result = parse_pl1(src)
    targets = [c.target for c in result.ast.calls]
    assert targets == ["BEFORE_FUNC", "REAL_FUNC"]
    assert all(c.statement_type == "FUNCTION" for c in result.ast.calls)


# ---------------------------------------------------------------------------
# Bug 14: Newlines and comments between % and INCLUDE / COPY
# ---------------------------------------------------------------------------


def test_percent_directive_allows_newlines_and_comments() -> None:
    """Newlines and block comments between % and INCLUDE/COPY must still lex and parse."""
    src = """\
MAIN: PROC;
  %
    INCLUDE MEM1;
  % /* a comment */ INCLUDE MEM2;
  % /* first */
    /* second */ COPY MEM3;
END MAIN;
"""
    tokens = tokenize_pl1(src)
    directive_types = [
        t.type for t in tokens if t.type in (TokenType.INCLUDE, TokenType.COPY)
    ]
    assert directive_types == [TokenType.INCLUDE, TokenType.INCLUDE, TokenType.COPY]

    result = parse_pl1(src)
    include_names = [inc.member_name for inc in result.ast.includes]
    assert include_names == ["MEM1", "MEM2", "MEM3"]


# ---------------------------------------------------------------------------
# Bug 15: Stop *PROCESS without semicolon at end-of-line
# ---------------------------------------------------------------------------


def test_unterminated_process_does_not_scan_into_dcl_mar() -> None:
    """A *PROCESS line without ';' stops at EOL and ignores later DCL MAR(2, 72)."""
    src = (
        "*PROCESS GONUMBER\n"
        "MAIN: PROC OPTIONS(MAIN);\n"
        "  DCL MAR(2, 72) FIXED BIN(31);\n"
        "  CALL TARGET1;\n"
        "END MAIN;\n"
    )
    result = parse_pl1(src)
    assert result.ast.program_name == "MAIN"
    assert [c.target for c in result.ast.calls] == ["TARGET1"]


def test_explicitly_continued_process_still_reads_margins() -> None:
    """A *PROCESS statement continued with a trailing comma still reads MARGINS."""
    src = (
        "*PROCESS LIMITS(EXTNAME(31)),\n"
        " MARGINS(2,72);\n"
        " MAIN: PROC;\n"
        "  CALL TARGET2;\n"
        " END MAIN;\n"
    )
    result = parse_pl1(src)
    assert result.ast.program_name == "MAIN"
    assert [c.target for c in result.ast.calls] == ["TARGET2"]
