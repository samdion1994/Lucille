"""Unit tests for InitializeStatementParser and InspectStatementParser.

Tests parser directly via TokenStream, asserting on AST node fields.
Covers:
- INITIALIZE basic targets
- INITIALIZE WITH FILLER
- INITIALIZE REPLACING category DATA BY value (with/without DATA keyword)
- INSPECT TALLYING FOR CHARACTERS / ALL / LEADING
- INSPECT TALLYING with BEFORE/AFTER INITIAL
- INSPECT REPLACING CHARACTERS / ALL / LEADING / FIRST
- INSPECT REPLACING with BEFORE/AFTER INITIAL
- INSPECT CONVERTING from TO to
- INSPECT TALLYING then REPLACING (combined)
- matches() on correct and wrong tokens
"""

import textwrap

from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.lexer import Token, TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.parsers.statements.initialize_inspect_parsers import (
    InitializeStatementParser,
    InspectStatementParser,
)
from tests.cobol._builders import FAIL_FAST, parse


def _loc(line: int = 1, col: int = 1) -> SourceLocation:
    return SourceLocation(line, col)


def _tok(ttype: TokenType, value: str, line: int = 1, col: int = 1) -> Token:
    return Token(ttype, value, _loc(line, col))


def _ident(value: str, col: int = 1) -> Token:
    return _tok(TokenType.IDENTIFIER, value, col=col)


def _period() -> Token:
    return _tok(TokenType.PERIOD, ".")


def _eof() -> Token:
    return _tok(TokenType.EOF, "")


def _stream(*tokens: Token) -> TokenStream:
    return TokenStream(list(tokens))


# ---------------------------------------------------------------------------
# InitializeStatementParser
# ---------------------------------------------------------------------------


class TestInitializeStatementParserMatches:
    def test_matches_initialize_token(self):
        parser = InitializeStatementParser()
        stream = _stream(_tok(TokenType.INITIALIZE, "INITIALIZE"), _eof())
        assert parser.matches(stream) is True

    def test_matches_initialize_identifier_fallback(self):
        parser = InitializeStatementParser()
        stream = _stream(_ident("INITIALIZE"), _eof())
        assert parser.matches(stream) is True

    def test_does_not_match_other_keyword(self):
        parser = InitializeStatementParser()
        stream = _stream(_tok(TokenType.MOVE, "MOVE"), _eof())
        assert parser.matches(stream) is False

    def test_does_not_match_empty_stream(self):
        parser = InitializeStatementParser()
        stream = _stream(_eof())
        assert parser.matches(stream) is False


class TestInitializeStatementParserParse:
    def test_single_target(self):
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("WS-RECORD"),
            _period(),
            _eof(),
        ]
        stmt = InitializeStatementParser().parse(_stream(*tokens))
        assert stmt.statement_type == "INITIALIZE"
        assert "WS-RECORD" in stmt.targets

    def test_multiple_targets(self):
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("WS-REC-A"),
            _ident("WS-REC-B"),
            _ident("WS-REC-C"),
            _period(),
            _eof(),
        ]
        stmt = InitializeStatementParser().parse(_stream(*tokens))
        assert "WS-REC-A" in stmt.targets
        assert "WS-REC-B" in stmt.targets
        assert "WS-REC-C" in stmt.targets

    def test_with_filler_clause(self):
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("WS-RECORD"),
            _ident("WITH"),
            _ident("FILLER"),
            _period(),
            _eof(),
        ]
        stmt = InitializeStatementParser().parse(_stream(*tokens))
        assert stmt.with_filler is True
        assert "WS-RECORD" in stmt.targets

    def test_replacing_numeric_category(self):
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("WS-RECORD"),
            _ident("REPLACING"),
            _ident("NUMERIC"),
            _ident("DATA"),
            _ident("BY"),
            _tok(TokenType.NUMERIC_LITERAL, "0"),
            _period(),
            _eof(),
        ]
        stmt = InitializeStatementParser().parse(_stream(*tokens))
        assert len(stmt.replacing_clauses) == 1
        assert stmt.replacing_clauses[0]["category"] == "NUMERIC"
        assert stmt.replacing_clauses[0]["by_value"] == "0"

    def test_replacing_without_data_keyword(self):
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("WS-RECORD"),
            _ident("REPLACING"),
            _ident("ALPHANUMERIC"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "SPACES"),
            _period(),
            _eof(),
        ]
        stmt = InitializeStatementParser().parse(_stream(*tokens))
        assert len(stmt.replacing_clauses) == 1
        assert stmt.replacing_clauses[0]["category"] == "ALPHANUMERIC"

    def test_replacing_multiple_categories(self):
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("WS-REC"),
            _ident("REPLACING"),
            _ident("NUMERIC"),
            _ident("DATA"),
            _ident("BY"),
            _tok(TokenType.NUMERIC_LITERAL, "0"),
            _ident("ALPHANUMERIC"),
            _ident("DATA"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "SPACES"),
            _period(),
            _eof(),
        ]
        stmt = InitializeStatementParser().parse(_stream(*tokens))
        assert len(stmt.replacing_clauses) == 2

    def test_subscripted_and_qualified_targets_kept_whole(self):
        """`INITIALIZE TBL(1) B OF C` used to yield targets ["TBL"], the
        subscript and the second (qualified) target dropped as unparsed."""
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("TBL"),
            _tok(TokenType.LEFT_PAREN, "("),
            _tok(TokenType.NUMERIC_LITERAL, "1"),
            _tok(TokenType.RIGHT_PAREN, ")"),
            _ident("B"),
            _tok(TokenType.OF, "OF"),
            _ident("C"),
            _period(),
            _eof(),
        ]
        stream = _stream(*tokens)
        stmt = InitializeStatementParser().parse(stream)
        assert stmt.targets == ["TBL ( 1 )", "B OF C"]
        assert stream.is_empty() or stream.peek().type == TokenType.EOF

    def test_replacing_by_qualified_value(self):
        """`REPLACING NUMERIC BY WS-X OF GRP` -- the BY value is one
        qualified item, not `WS-X` with `OF GRP` stranded."""
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("WS-REC"),
            _ident("REPLACING"),
            _ident("NUMERIC"),
            _ident("BY"),
            _ident("WS-X"),
            _tok(TokenType.OF, "OF"),
            _ident("GRP"),
            _period(),
            _eof(),
        ]
        stream = _stream(*tokens)
        stmt = InitializeStatementParser().parse(stream)
        assert stmt.replacing_clauses == [
            {"category": "NUMERIC", "by_value": "WS-X OF GRP"}
        ]
        assert stream.is_empty() or stream.peek().type == TokenType.EOF

    def test_no_targets_no_crash(self):
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _period(),
            _eof(),
        ]
        stmt = InitializeStatementParser().parse(_stream(*tokens))
        assert stmt.statement_type == "INITIALIZE"
        assert stmt.targets == []

    def test_to_dict_structure(self):
        tokens = [
            _tok(TokenType.INITIALIZE, "INITIALIZE"),
            _ident("WS-RECORD"),
            _period(),
            _eof(),
        ]
        stmt = InitializeStatementParser().parse(_stream(*tokens))
        d = stmt.to_dict()
        assert d["statement_type"] == "INITIALIZE"
        assert "targets" in d
        assert "replacing_clauses" in d
        assert "with_filler" in d


# ---------------------------------------------------------------------------
# InspectStatementParser
# ---------------------------------------------------------------------------


class TestInspectStatementParserMatches:
    def test_matches_inspect_token(self):
        parser = InspectStatementParser()
        stream = _stream(_tok(TokenType.INSPECT, "INSPECT"), _eof())
        assert parser.matches(stream) is True

    def test_matches_inspect_identifier_fallback(self):
        parser = InspectStatementParser()
        stream = _stream(_ident("INSPECT"), _eof())
        assert parser.matches(stream) is True

    def test_does_not_match_other_token(self):
        parser = InspectStatementParser()
        stream = _stream(_tok(TokenType.SORT, "SORT"), _eof())
        assert parser.matches(stream) is False

    def test_does_not_match_empty_stream(self):
        parser = InspectStatementParser()
        stream = _stream(_eof())
        assert parser.matches(stream) is False


class TestInspectTallying:
    def test_tallying_for_characters(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("TALLYING"),
            _ident("WS-COUNT"),
            _ident("FOR"),
            _ident("CHARACTERS"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        assert stmt.target == "WS-FIELD"
        assert stmt.inspect_type == "TALLYING"
        assert len(stmt.tallying_clauses) == 1
        clause = stmt.tallying_clauses[0]
        assert clause["counter"] == "WS-COUNT"
        assert clause["for_type"] == "CHARACTERS"

    def test_tallying_for_all(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("TALLYING"),
            _ident("WS-COUNT"),
            _ident("FOR"),
            _ident("ALL"),
            _tok(TokenType.STRING_LITERAL, "A"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        assert stmt.inspect_type == "TALLYING"
        clause = stmt.tallying_clauses[0]
        assert clause["for_type"] == "ALL"
        assert clause["value"] == '"A"'

    def test_tallying_for_leading(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("TALLYING"),
            _ident("WS-COUNT"),
            _ident("FOR"),
            _ident("LEADING"),
            _tok(TokenType.STRING_LITERAL, "0"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        clause = stmt.tallying_clauses[0]
        assert clause["for_type"] == "LEADING"
        assert clause["value"] == '"0"'

    def test_tallying_with_before_initial(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("TALLYING"),
            _ident("WS-COUNT"),
            _ident("FOR"),
            _ident("ALL"),
            _tok(TokenType.STRING_LITERAL, "A"),
            _ident("BEFORE"),
            _ident("INITIAL"),
            _tok(TokenType.STRING_LITERAL, "B"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        clause = stmt.tallying_clauses[0]
        assert clause["before"] == '"B"'

    def test_tallying_with_after_initial(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("TALLYING"),
            _ident("WS-COUNT"),
            _ident("FOR"),
            _ident("ALL"),
            _tok(TokenType.STRING_LITERAL, "A"),
            _ident("AFTER"),
            _ident("INITIAL"),
            _tok(TokenType.STRING_LITERAL, "X"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        clause = stmt.tallying_clauses[0]
        assert clause["after"] == '"X"'


class TestInspectReplacing:
    def test_replacing_characters_by(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("REPLACING"),
            _ident("CHARACTERS"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "X"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        assert stmt.inspect_type == "REPLACING"
        assert len(stmt.replacing_clauses) == 1
        clause = stmt.replacing_clauses[0]
        assert clause["replace_type"] == "CHARACTERS"
        assert clause["to_value"] == '"X"'

    def test_replacing_all_by(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("REPLACING"),
            _ident("ALL"),
            _tok(TokenType.STRING_LITERAL, "A"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "B"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        clause = stmt.replacing_clauses[0]
        assert clause["replace_type"] == "ALL"
        assert clause["from_value"] == '"A"'
        assert clause["to_value"] == '"B"'

    def test_replacing_first_by(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("REPLACING"),
            _ident("FIRST"),
            _tok(TokenType.STRING_LITERAL, "X"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "Y"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        clause = stmt.replacing_clauses[0]
        assert clause["replace_type"] == "FIRST"

    def test_replacing_leading_by(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("REPLACING"),
            _ident("LEADING"),
            _tok(TokenType.STRING_LITERAL, "0"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "SPACE"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        clause = stmt.replacing_clauses[0]
        assert clause["replace_type"] == "LEADING"

    def test_replacing_with_before_initial(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("REPLACING"),
            _ident("ALL"),
            _tok(TokenType.STRING_LITERAL, "A"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "B"),
            _ident("BEFORE"),
            _ident("INITIAL"),
            _tok(TokenType.STRING_LITERAL, "C"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        clause = stmt.replacing_clauses[0]
        assert clause["before"] == '"C"'

    def test_replacing_with_after_initial(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("REPLACING"),
            _ident("ALL"),
            _tok(TokenType.STRING_LITERAL, "A"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "B"),
            _ident("AFTER"),
            _ident("INITIAL"),
            _tok(TokenType.STRING_LITERAL, "D"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        clause = stmt.replacing_clauses[0]
        assert clause["after"] == '"D"'


class TestInspectConverting:
    def test_converting_from_to(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("CONVERTING"),
            _tok(TokenType.STRING_LITERAL, "ABCDE"),
            _ident("TO"),
            _tok(TokenType.STRING_LITERAL, "abcde"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        assert stmt.inspect_type == "CONVERTING"
        assert stmt.converting_from == '"ABCDE"'
        assert stmt.converting_to == '"abcde"'


class TestInspectTallyingReplacing:
    def test_tallying_then_replacing_sets_combined_type(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("TALLYING"),
            _ident("WS-COUNT"),
            _ident("FOR"),
            _ident("CHARACTERS"),
            _ident("REPLACING"),
            _ident("CHARACTERS"),
            _ident("BY"),
            _tok(TokenType.STRING_LITERAL, "X"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        assert stmt.inspect_type == "TALLYING_REPLACING"
        assert len(stmt.tallying_clauses) >= 1
        assert len(stmt.replacing_clauses) >= 1


class TestInspectToDict:
    def test_to_dict_tallying_structure(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("TALLYING"),
            _ident("WS-COUNT"),
            _ident("FOR"),
            _ident("CHARACTERS"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        d = stmt.to_dict()
        assert d["statement_type"] == "INSPECT"
        assert "target" in d
        assert "inspect_type" in d
        # tallying_clauses is only present when non-empty
        assert "tallying_clauses" in d
        assert len(d["tallying_clauses"]) >= 1
        # replacing_clauses and converting fields are conditionally serialized
        # (only present when non-empty/non-None) - not asserted here

    def test_to_dict_converting_structure(self):
        tokens = [
            _tok(TokenType.INSPECT, "INSPECT"),
            _ident("WS-FIELD"),
            _ident("CONVERTING"),
            _tok(TokenType.STRING_LITERAL, "ABC"),
            _ident("TO"),
            _tok(TokenType.STRING_LITERAL, "abc"),
            _period(),
            _eof(),
        ]
        stmt = InspectStatementParser().parse(_stream(*tokens))
        d = stmt.to_dict()
        # converting fields are conditionally serialised — assert directly on d
        # so that a missing key in to_dict() is caught rather than masked by the
        # stmt attribute fallback.
        assert d["converting_from"] == '"ABC"'
        assert d["converting_to"] == '"abc"'


def _program(body: str, data: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{data}"
        "       PROCEDURE DIVISION.\n"
        f"{body}"
        "           STOP RUN.\n"
    )


# -- PROCEDURE DIVISION operands -------------------------------------------


def test_inspect_replacing_characters_has_no_from_value() -> None:
    # The CHARACTERS keyword was recorded as the search operand, which
    # reads as a reference to a data item named CHARACTERS.
    result = parse(
        _program(
            '           INSPECT A REPLACING CHARACTERS BY "X" AFTER INITIAL "Y".\n'
            '           INSPECT A REPLACING ALL "A" BY "B" CHARACTERS BY "Z".\n',
            data="       01 A PIC X(10).\n",
        ),
        recovery=FAIL_FAST,
    )
    first, second = result.ast.find_all_by_type("InspectStatement")[:2]
    assert first.replacing_clauses[0]["replace_type"] == "CHARACTERS"
    assert first.replacing_clauses[0]["from_value"] is None
    assert first.replacing_clauses[0]["to_value"] == '"X"'
    assert second.replacing_clauses[0]["from_value"] is not None
    assert second.replacing_clauses[1]["from_value"] is None


_HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LE2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  A   PIC X(10).
       01  N   PIC 9(5).
       01  T.
           05 TE PIC X OCCURS 5 INDEXED BY IX.
       PROCEDURE DIVISION.
"""


def _parse(body: str):
    result = parse(_HEAD + body + "           GOBACK.\n", recovery=FAIL_FAST)
    assert result.errors == []
    assert result.warnings == []
    return result.ast


def test_inspect_parser_keeps_a_function_operand_whole_issue_506():
    ast = _parse("""\
           INSPECT A TALLYING N FOR ALL FUNCTION LOWER-CASE(A).
           INSPECT A REPLACING ALL 'X' BY FUNCTION CHAR(66).
           INSPECT A CONVERTING FUNCTION TRIM(A) TO 'abc'.
""")
    tally, replace, convert = [
        s for s in ast.get_all_statements() if s.statement_type == "INSPECT"
    ]
    assert [c["value"] for c in tally.tallying_clauses] == ["FUNCTION LOWER-CASE ( A )"]
    assert replace.replacing_clauses[0]["to_value"] == "FUNCTION CHAR ( 66 )"
    assert convert.converting_from == "FUNCTION TRIM ( A )"
    assert convert.converting_to == '"abc"'


def _proc_program(procedure_body: str) -> str:
    """Wrap bare PROCEDURE DIVISION statements in a minimal COBOL program."""
    return textwrap.dedent(f"""\
        IDENTIFICATION DIVISION.
        PROGRAM-ID. REGTEST.
        DATA DIVISION.
        WORKING-STORAGE SECTION.
        01 WS-X PIC X.
        PROCEDURE DIVISION.
        MAIN-PARA.
        {procedure_body}
            STOP RUN.
        """)


# ===========================================================================
# Group 6 — MOVE / SUBTRACT swallowing a following un-punctuated statement
# ===========================================================================


def _statement_type_names(result) -> list:
    return [type(s).__name__ for s in result.ast.get_all_statements()]


def _first_of_type(result, type_name: str):
    return next(
        s for s in result.ast.get_all_statements() if type(s).__name__ == type_name
    )


# ===========================================================================
# Group 7 — INSPECT / STRING / UNSTRING swallowing a following statement
# ===========================================================================
#
# When these statements are not terminated by a period (a legal COBOL
# sentence may contain several statements with no separating period), the
# parser consumed the *following* statement instead of stopping at its
# boundary — INSPECT's trailing "consume to period" loop, and the STRING /
# UNSTRING main-loop `else: consume()` fall-through, never consulted the
# STATEMENT_KEYWORDS / SCOPE_TERMINATORS / CONTROL_FLOW_BOUNDARIES guards
# that MOVE / arithmetic parsers already use. Audit 2026-07-06 H2.


class TestInspectDoesNotSwallowFollowingStatement:
    """INSPECT with no trailing period, immediately followed by another
    statement, previously ran its trailing "consume to period" loop straight
    through the following statement (and every statement up to the next
    period), so both the DISPLAY and the STOP RUN vanished from the AST with
    errors=0."""

    _SRC = "    INSPECT WS-X TALLYING WS-X FOR ALL 'A'\n    DISPLAY 'SENTINEL'\n"

    def test_following_display_survives(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"Errors: {result.errors}"
        names = _statement_type_names(result)
        assert "DisplayStatement" in names, (
            "DISPLAY after an un-punctuated INSPECT must survive — was "
            f"swallowed before fix. Statements found: {names}"
        )

    def test_stop_run_after_it_also_survives(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert "StopStatement" in _statement_type_names(result)

    def test_inspect_still_parsed(self):
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        assert "InspectStatement" in _statement_type_names(result)

    def test_inspect_content_not_contaminated(self):
        """The INSPECT must not have absorbed any fragment of the following
        DISPLAY (it breaks *before* consuming the boundary token)."""
        result = parse(_proc_program(self._SRC), recovery=FAIL_FAST, filename="reg.cbl")
        stmt = _first_of_type(result, "InspectStatement")
        blob = str(stmt.to_dict()).upper()
        assert "SENTINEL" not in blob
        assert "DISPLAY" not in blob

    def test_tallying_replacing_combined_form_stops_at_boundary(self):
        """The combined TALLYING ... REPLACING form (which re-enters
        _parse_replacing via the trailing loop's `continue`) must still stop
        at a following statement rather than swallow it."""
        src = (
            "    INSPECT WS-X TALLYING WS-X FOR ALL 'A' "
            "REPLACING ALL 'B' BY 'C'\n"
            "    DISPLAY 'SENTINEL'\n"
        )
        result = parse(_proc_program(src), recovery=FAIL_FAST, filename="reg.cbl")
        assert result.success, f"Errors: {result.errors}"
        names = _statement_type_names(result)
        assert "InspectStatement" in names
        assert "DisplayStatement" in names, (
            "DISPLAY after a combined TALLYING/REPLACING INSPECT must survive. "
            f"Found: {names}"
        )
        stmt = _first_of_type(result, "InspectStatement")
        assert "SENTINEL" not in str(stmt.to_dict()).upper()
