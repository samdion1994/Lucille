"""Regression tests for bugs found in the 2026-12-10 COBOL parse bug hunt."""

from __future__ import annotations

from lucille.cobol import parse_cobol
from lucille.cobol._literals import is_quoted_literal, unquote_literal
from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.lexer import CobolLexer
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.sql_statements import parse_exec_sql
from lucille.cobol.parsers.statements.ibm_exec_statements import (
    ExecCicsStatementParser,
    ExecImsStatementParser,
    ExecSqlStatementParser,
)
from lucille.cobol.preprocess.replace_statement import apply_replace_statements

# ---------------------------------------------------------------------------
# 1. _literals: is_quoted_literal / unquote_literal & 3-part mixed & concat
# ---------------------------------------------------------------------------


def test_is_quoted_literal_rejects_multi_literal_expressions() -> None:
    assert is_quoted_literal("'A'")
    assert is_quoted_literal("'IT''S'")
    assert is_quoted_literal('"A""B"')
    assert is_quoted_literal('X"0102"')
    assert is_quoted_literal("NX'0041'")

    assert not is_quoted_literal('X"0102" & "AB"')
    assert not is_quoted_literal('"AB" & X"0102"')
    assert not is_quoted_literal("'A' OR 'B'")
    assert not is_quoted_literal('"A" + "B"')


def test_unquote_literal_preserves_multi_literal_text() -> None:
    assert unquote_literal("'IT''S'") == "IT'S"
    assert unquote_literal('"A""B"') == 'A"B'
    assert unquote_literal("'A' OR 'B'") == "'A' OR 'B'"
    assert unquote_literal('"A" & "B"') == '"A" & "B"'


def test_three_part_mixed_hex_alphanumeric_concatenation() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TMIXED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(6) VALUE X"0102" & "AB" & X"0304".
       01 WS-B PIC X(6) VALUE "AB" & X"0102" & "CD".
       PROCEDURE DIVISION.
           STOP RUN.
"""
    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    assert not result.warnings
    items = {
        i.name: i.value_clause for i in result.ast.find_all_by_type("CobolDataItem")
    }
    assert items["WS-A"] == 'X"0102" & "AB" & X"0304"'
    assert items["WS-B"] == '"AB" & X"0102" & "CD"'


# ---------------------------------------------------------------------------
# 2. preprocess/replace_statement: preserve adjacency after ')' in REPLACE
# ---------------------------------------------------------------------------


def test_replace_preserves_picture_token_adjacency() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TREPL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       REPLACE ==:AMT:== BY ==S9(7)V99==
               ==:EDT:== BY ==Z(5).99==.
       01 WS-AMT PIC :AMT:.
       01 WS-EDT PIC :EDT:.
       REPLACE OFF.
       PROCEDURE DIVISION.
           STOP RUN.
"""
    replaced = apply_replace_statements(source)
    assert "PIC S9(7)V99." in replaced
    assert "PIC Z(5).99." in replaced

    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    assert not result.warnings
    items = {i.name: i for i in result.ast.find_all_by_type("CobolDataItem")}
    assert items["WS-AMT"].picture_clause is not None
    assert items["WS-AMT"].picture_clause.pattern == "S9(7)V99"
    assert items["WS-AMT"].calculate_size() == 9
    assert items["WS-EDT"].picture_clause is not None
    assert items["WS-EDT"].picture_clause.pattern == "Z(5).99"
    assert items["WS-EDT"].calculate_size() == 8


def test_replace_preserves_space_before_open_paren() -> None:
    source = "REPLACE ==:COND:== BY ==IF (A = 1)==.\n:COND:\nREPLACE OFF.\n"
    replaced = apply_replace_statements(source)
    assert "IF (A = 1)" in replaced


# ---------------------------------------------------------------------------
# 3. procedure_boundaries: verbs & string literals spelled "SECTION"
# ---------------------------------------------------------------------------


def test_statements_with_section_string_literal_not_misparsed_as_sections() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TSEC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC X(10).
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
           DISPLAY "SECTION".
           MOVE "SECTION" TO WS-X.
           CALL "SECTION".
           STOP RUN.
"""
    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    assert not result.warnings
    pdiv = result.ast.get_division("PROCEDURE")
    assert pdiv is not None
    assert [s.section_name for s in pdiv.sections] == ["MAIN-SEC"]
    stmt_types = [type(s).__name__ for s in result.ast.get_all_statements()]
    assert stmt_types == [
        "DisplayStatement",
        "MoveStatement",
        "CallStatement",
        "StopStatement",
    ]


# ---------------------------------------------------------------------------
# 4. data_clauses: multi-char CURRENCY SIGN with PICTURE SYMBOL '$'
# ---------------------------------------------------------------------------


def test_multi_char_currency_sign_on_dollar_symbol_widens_size() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TCURR.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           CURRENCY SIGN IS 'USD ' WITH PICTURE SYMBOL '$'.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-AMT PIC $$$,$$9.99.
       PROCEDURE DIVISION.
           STOP RUN.
"""
    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    item = result.ast.find_all_by_type("CobolDataItem")[0]
    assert item.picture_clause is not None
    assert item.picture_clause.currency_signs == {"$": "USD "}
    assert item.calculate_size() == 13


# ---------------------------------------------------------------------------
# 5. models/sql_statements: WITH RECURSIVE, EXECUTE IMMEDIATE, WORK boundary
# ---------------------------------------------------------------------------


def test_sql_with_recursive_cte_parsed_as_select() -> None:
    stmt = parse_exec_sql(
        "WITH RECURSIVE TREE (ID) AS (SELECT ID FROM NODES) SELECT ID FROM TREE",
        SourceLocation(1, 1),
    )
    assert stmt.sql_type == "SELECT"
    assert stmt.tables == ["NODES"]
    assert stmt.select_columns == ["ID"]


def test_sql_execute_immediate_has_no_prepared_statement_name() -> None:
    stmt = parse_exec_sql("EXECUTE IMMEDIATE :WS-SQL", SourceLocation(1, 1))
    assert stmt.sql_type == "EXECUTE"
    assert stmt.prepared_statement_name is None
    assert stmt.host_variables == ["WS-SQL"]


def test_sql_rollback_savepoint_with_work_substring_not_marked_is_work() -> None:
    stmt = parse_exec_sql("ROLLBACK TO SAVEPOINT MY_WORK_SP", SourceLocation(1, 1))
    assert stmt.sql_type == "ROLLBACK"
    assert stmt.savepoint_name == "MY_WORK_SP"
    assert stmt.is_work is False

    work_stmt = parse_exec_sql("ROLLBACK WORK TO SAVEPOINT SP1", SourceLocation(1, 1))
    assert work_stmt.is_work is True
    assert work_stmt.savepoint_name == "SP1"


# ---------------------------------------------------------------------------
# 6. set_parser: comma/semicolon between SET groups & arithmetic subscripts
# ---------------------------------------------------------------------------


def test_set_multiple_groups_with_comma_and_arithmetic_subscript() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TSET.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9.
       01 WS-B PIC 9.
       01 WS-TBL PIC 9 OCCURS 5.
       01 WS-I PIC 9.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SET WS-A TO 1, WS-B TO 2.
           SET WS-A TO 1 WS-TBL(WS-I + 1) TO 2.
           STOP RUN.
"""
    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    assert not result.warnings
    sets = [
        s for s in result.ast.get_all_statements() if type(s).__name__ == "SetStatement"
    ]
    assert len(sets) == 2
    assert sets[0].targets == ["WS-A"]
    assert len(sets[0].groups) == 1
    assert sets[0].groups[0]["targets"] == ["WS-B"]
    assert sets[0].groups[0]["value"] == "2"

    assert sets[1].targets == ["WS-A"]
    assert len(sets[1].groups) == 1
    assert sets[1].groups[0]["targets"] == ["WS-TBL ( WS-I + 1 )"]
    assert sets[1].groups[0]["value"] == "2"


# ---------------------------------------------------------------------------
# 7. _conditions: abbreviated ALL literal & NOT <>
# ---------------------------------------------------------------------------


def test_abbreviated_all_literal_and_not_not_equal_conditions() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TCOND.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(5).
       01 WS-B PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A = ALL '*' OR ALL '-'
               DISPLAY "YES"
           END-IF.
           IF WS-A NOT <> WS-B
               DISPLAY "EQ"
           END-IF.
           STOP RUN.
"""
    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    ifs = [
        s for s in result.ast.get_all_statements() if type(s).__name__ == "IfStatement"
    ]
    assert len(ifs) == 2

    abbreviated_rhs = ifs[0].condition.right_condition
    assert abbreviated_rhs.operator == "EQUAL"
    assert abbreviated_rhs.left_operand == "WS-A"
    assert abbreviated_rhs.right_operand == "ALL '-'"

    assert ifs[1].condition.operator == "EQUAL"
    assert ifs[1].condition.left_operand == "WS-A"
    assert ifs[1].condition.right_operand == "WS-B"


# ---------------------------------------------------------------------------
# 8. arithmetic_parsers: COMPUTE expression tree subscript + refmod / OF
# ---------------------------------------------------------------------------


def test_compute_expression_tree_handles_subscript_refmod_and_qualifiers() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TCOMP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC 9(5).
       01 WS-GRP.
          05 WS-TBL PIC 9(5) OCCURS 5.
       PROCEDURE DIVISION.
       MAIN-PARA.
           COMPUTE WS-X = WS-TBL(1)(2:3) + 1.
           COMPUTE WS-X = WS-TBL(1) OF WS-GRP + 1.
           STOP RUN.
"""
    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    computes = [
        s
        for s in result.ast.get_all_statements()
        if type(s).__name__ == "ComputeStatement"
    ]
    assert len(computes) == 2
    assert computes[0].expression_tree is not None
    assert computes[0].expression_tree.operator == "+"
    assert computes[0].expression_tree.left_operand == "WS-TBL ( 1 ) ( 2 : 3 )"
    assert computes[1].expression_tree is not None
    assert computes[1].expression_tree.operator == "+"
    assert computes[1].expression_tree.left_operand == "WS-TBL ( 1 ) OF WS-GRP"


# ---------------------------------------------------------------------------
# 9. call_parser: BY CONTENT ALL literal and keyword-named FUNCTION RANDOM
# ---------------------------------------------------------------------------


def test_call_using_all_literal_and_keyword_named_function() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-X PIC X(5).
       01 WS-SEED PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "SUB" USING BY CONTENT ALL "*" WS-X.
           CALL "SUB" USING BY CONTENT FUNCTION RANDOM(WS-SEED) WS-X.
           STOP RUN.
"""
    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    assert not result.warnings
    calls = [
        s
        for s in result.ast.get_all_statements()
        if type(s).__name__ == "CallStatement"
    ]
    assert len(calls) == 2
    assert [(p.name, p.passing_mode) for p in calls[0].using_parameters] == [
        ('ALL "*"', "CONTENT"),
        ("WS-X", "CONTENT"),
    ]
    assert [(p.name, p.passing_mode) for p in calls[1].using_parameters] == [
        ("FUNCTION RANDOM(WS-SEED)", "CONTENT"),
        ("WS-X", "CONTENT"),
    ]


# ---------------------------------------------------------------------------
# 10. search_parser: DFHVALUE(DELETE) inside SEARCH WHEN condition
# ---------------------------------------------------------------------------


def test_search_when_preserves_dfhvalue_verb_argument() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TSRCH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-TAB.
          05 WS-ROW OCCURS 5 INDEXED BY IX.
             10 WS-CODE PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           SEARCH WS-ROW
               WHEN WS-CODE(IX) = DFHVALUE(DELETE)
                   DISPLAY "FOUND"
           END-SEARCH.
           STOP RUN.
"""
    result = parse_cobol(source)
    assert result.ast is not None
    assert not result.errors
    assert not result.warnings
    searches = [
        s
        for s in result.ast.get_all_statements()
        if type(s).__name__ == "SearchStatement"
    ]
    assert len(searches) == 1
    assert searches[0].when_clauses[0]["condition"] == (
        "WS-CODE ( IX ) = DFHVALUE ( DELETE )"
    )
    assert [type(s).__name__ for s in searches[0].when_clauses[0]["statements"]] == [
        "DisplayStatement"
    ]


# ---------------------------------------------------------------------------
# 11. _utils / ibm_exec_statements: COMMENT tokens inside EXEC blocks
# ---------------------------------------------------------------------------


def test_exec_parsers_skip_comment_tokens_directly() -> None:
    sql_tokens = CobolLexer(
        "EXEC SQL *> fetch\n SELECT A FROM T *> from FAKE\n END-EXEC.",
        free_form=True,
    ).tokenize()
    sql_stmt = ExecSqlStatementParser().parse(TokenStream(sql_tokens))
    assert sql_stmt.sql_type == "SELECT"
    assert sql_stmt.tables == ["T"]
    assert "*>" not in sql_stmt.sql_text

    cics_tokens = CobolLexer(
        "EXEC CICS *> send\n SEND MAP('M1') *> mapset\n MAPSET('S1') END-EXEC.",
        free_form=True,
    ).tokenize()
    cics_stmt = ExecCicsStatementParser().parse(TokenStream(cics_tokens))
    assert cics_stmt.cics_command == "SEND"
    assert cics_stmt.options == {"MAP": "M1", "MAPSET": "S1"}

    ims_tokens = CobolLexer(
        "EXEC DLI *> get\n GU SEGMENT(CUST) END-EXEC.",
        free_form=True,
    ).tokenize()
    ims_stmt = ExecImsStatementParser().parse(TokenStream(ims_tokens))
    assert ims_stmt.ims_command == "GU"
    assert ims_stmt.ims_call_type == "GU"
    assert ims_stmt.arguments == ["SEGMENT(CUST)"]
