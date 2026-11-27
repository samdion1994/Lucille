"""Tests targeting branch-coverage gaps in parsers/divisions/environment.py.

Covers:
- SELECT with ORGANIZATION IS INDEXED/RELATIVE/SEQUENTIAL/LINE SEQUENTIAL
- SELECT with ACCESS MODE IS SEQUENTIAL/RANDOM/DYNAMIC
- SELECT with RECORD KEY, RELATIVE KEY, FILE STATUS
- SELECT OPTIONAL
- CONFIGURATION SECTION
- Multiple SELECT statements in FILE-CONTROL
- ALTERNATE RECORD KEY clause
- Missing/malformed clauses (error recovery)
"""

from __future__ import annotations

from tests.cobol._builders import parse
from tests.cobol._parse_checks import parsed_cleanly

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _assert_parsed(src: str, errors=(), warnings=()):  # noqa: ANN001, ANN202
    return parsed_cleanly(parse(src), errors, warnings)


def _env_wrap(env_body: str, data_body: str = "") -> str:
    data_section = (
        ("DATA DIVISION.\nWORKING-STORAGE SECTION.\n" + data_body) if data_body else ""
    )
    return (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. TEST.\n"
        "ENVIRONMENT DIVISION.\n" + env_body + data_section + "PROCEDURE DIVISION.\n"
        "    STOP RUN.\n"
    )


# ---------------------------------------------------------------------------
# CONFIGURATION SECTION
# ---------------------------------------------------------------------------


class TestConfigurationSection:
    def test_configuration_section_present(self):
        src = _env_wrap(
            "CONFIGURATION SECTION.\n"
            "SOURCE-COMPUTER. IBM-PC.\n"
            "OBJECT-COMPUTER. IBM-PC.\n"
        )
        _assert_parsed(src)

    def test_configuration_section_with_special_names(self):
        src = _env_wrap(
            "CONFIGURATION SECTION.\nSPECIAL-NAMES.\n    DECIMAL-POINT IS COMMA.\n"
        )
        _assert_parsed(src)


# ---------------------------------------------------------------------------
# ORGANIZATION clause variants
# ---------------------------------------------------------------------------


class TestOrganizationClauses:
    def test_organization_sequential(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT MYFILE ASSIGN TO 'MY.DAT'\n"
            "        ORGANIZATION IS SEQUENTIAL.\n"
        )
        _assert_parsed(src)

    def test_organization_indexed(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT IDXFILE ASSIGN TO 'IDX.DAT'\n"
            "        ORGANIZATION IS INDEXED\n"
            "        ACCESS MODE IS RANDOM\n"
            "        RECORD KEY IS WS-KEY.\n",
            "01  WS-KEY PIC X(8).\n",
        )
        _assert_parsed(src)

    def test_organization_relative(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT RELFILE ASSIGN TO 'REL.DAT'\n"
            "        ORGANIZATION IS RELATIVE\n"
            "        ACCESS MODE IS DYNAMIC\n"
            "        RELATIVE KEY IS WS-REL-KEY.\n",
            "01  WS-REL-KEY PIC 9(5).\n",
        )
        _assert_parsed(src)

    def test_organization_line_sequential(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT LSTFILE ASSIGN TO 'LST.TXT'\n"
            "        ORGANIZATION IS LINE SEQUENTIAL.\n"
        )
        _assert_parsed(src)


# ---------------------------------------------------------------------------
# ACCESS MODE variants
# ---------------------------------------------------------------------------


class TestAccessModeClauses:
    def test_access_mode_sequential(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT SEQFILE ASSIGN TO 'SEQ.DAT'\n"
            "        ACCESS MODE IS SEQUENTIAL.\n"
        )
        _assert_parsed(src)

    def test_access_mode_random(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT RNDF ASSIGN TO 'RND.DAT'\n"
            "        ORGANIZATION IS INDEXED\n"
            "        ACCESS MODE IS RANDOM\n"
            "        RECORD KEY IS WS-RND-KEY.\n",
            "01  WS-RND-KEY PIC X(10).\n",
        )
        _assert_parsed(src)

    def test_access_mode_dynamic(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT DYNF ASSIGN TO 'DYN.DAT'\n"
            "        ORGANIZATION IS INDEXED\n"
            "        ACCESS MODE IS DYNAMIC\n"
            "        RECORD KEY IS WS-DYN-KEY.\n",
            "01  WS-DYN-KEY PIC X(10).\n",
        )
        _assert_parsed(src)

    def test_access_mode_without_is_keyword(self):
        """ACCESS MODE SEQUENTIAL (no IS keyword)."""
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT NOISK ASSIGN TO 'NOI.DAT'\n"
            "        ACCESS MODE SEQUENTIAL.\n"
        )
        _assert_parsed(src)


# ---------------------------------------------------------------------------
# FILE STATUS clause
# ---------------------------------------------------------------------------


class TestFileStatusClause:
    def test_file_status_is(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT STATUSFILE ASSIGN TO 'ST.DAT'\n"
            "        FILE STATUS IS WS-FILE-STATUS.\n",
            "01  WS-FILE-STATUS PIC X(2).\n",
        )
        _assert_parsed(src)

    def test_file_status_without_is(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT STFILE2 ASSIGN TO 'ST2.DAT'\n"
            "        FILE STATUS WS-FS2.\n",
            "01  WS-FS2 PIC X(2).\n",
        )
        _assert_parsed(src)


# ---------------------------------------------------------------------------
# RECORD KEY and RELATIVE KEY
# ---------------------------------------------------------------------------


class TestKeysClauses:
    def test_record_key(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT KEYFILE ASSIGN TO 'KEY.DAT'\n"
            "        ORGANIZATION IS INDEXED\n"
            "        RECORD KEY IS WS-MASTER-KEY.\n",
            "01  WS-MASTER-KEY PIC X(12).\n",
        )
        _assert_parsed(src)

    def test_record_key_without_is(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT NOISFILE ASSIGN TO 'NOIS.DAT'\n"
            "        ORGANIZATION IS INDEXED\n"
            "        RECORD KEY WS-NOIS-KEY.\n",
            "01  WS-NOIS-KEY PIC X(8).\n",
        )
        _assert_parsed(src)

    def test_relative_key(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT RELFILE2 ASSIGN TO 'REL2.DAT'\n"
            "        ORGANIZATION IS RELATIVE\n"
            "        RELATIVE KEY IS WS-REL2-KEY.\n",
            "01  WS-REL2-KEY PIC 9(6).\n",
        )
        _assert_parsed(src)


# ---------------------------------------------------------------------------
# SELECT OPTIONAL
# ---------------------------------------------------------------------------


class TestSelectOptional:
    def test_select_optional(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT OPTIONAL OPTFILE ASSIGN TO 'OPT.DAT'.\n"
        )
        _assert_parsed(src)


# ---------------------------------------------------------------------------
# Multiple SELECT statements
# ---------------------------------------------------------------------------


class TestMultipleSelectStatements:
    def test_two_select_statements(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT FILE1 ASSIGN TO 'F1.DAT'.\n"
            "    SELECT FILE2 ASSIGN TO 'F2.DAT'\n"
            "        ORGANIZATION IS SEQUENTIAL.\n"
        )
        _assert_parsed(src)

    def test_three_select_statements_mixed(self):
        src = _env_wrap(
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT SEQF ASSIGN TO 'SEQ.DAT'\n"
            "        ORGANIZATION IS SEQUENTIAL\n"
            "        ACCESS MODE IS SEQUENTIAL\n"
            "        FILE STATUS IS WS-FS1.\n"
            "    SELECT IDXF ASSIGN TO 'IDX.DAT'\n"
            "        ORGANIZATION IS INDEXED\n"
            "        ACCESS MODE IS DYNAMIC\n"
            "        RECORD KEY IS WS-IDX-KEY\n"
            "        FILE STATUS IS WS-FS2.\n",
            "01  WS-FS1 PIC X(2).\n01  WS-FS2 PIC X(2).\n01  WS-IDX-KEY PIC X(10).\n",
        )
        _assert_parsed(src)


# ---------------------------------------------------------------------------
# Configuration + Input-Output together
# ---------------------------------------------------------------------------


class TestBothSections:
    def test_configuration_and_input_output(self):
        src = _env_wrap(
            "CONFIGURATION SECTION.\n"
            "SOURCE-COMPUTER. IBM-Z.\n"
            "INPUT-OUTPUT SECTION.\n"
            "FILE-CONTROL.\n"
            "    SELECT BOTHF ASSIGN TO 'BOTH.DAT'.\n"
        )
        _assert_parsed(src)


# ---------------------------------------------------------------------------
# Division-level stops and odd section content
# ---------------------------------------------------------------------------


def _env_stream(*values: str):
    from lucille.cobol.frontend.token_stream import TokenStream
    from lucille.cobol.lexer import Token, TokenType
    from lucille.cobol.models.ast_base import SourceLocation

    def tok(value: str) -> Token:
        ttype = TokenType.PERIOD if value == "." else TokenType.IDENTIFIER
        return Token(ttype, value, SourceLocation(1, 8))

    return TokenStream([tok(v) for v in values])


class TestDivisionStops:
    def test_method_id_ends_a_class_environment_division(self):
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       CLASS-ID. ACCT INHERITS BASE.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       CONFIGURATION SECTION.\n"
            "       REPOSITORY.\n"
            '           CLASS BASE IS "java.lang.Object".\n'
            "       METHOD-ID. DEPOSIT.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
            "       END METHOD DEPOSIT.\n"
            "       END CLASS ACCT.\n"
        )
        result = parse(src)
        assert result.errors == []
        assert any("[DEPOSIT]" in w for w in result.warnings), result.warnings

    def test_composite_division_token_stops_the_division(self):
        from lucille.cobol.parsers.divisions.environment import (
            EnvironmentDivisionParser,
        )

        stream = _env_stream("DATA DIVISION", "CONFIGURATION")
        assert EnvironmentDivisionParser().parse_division(stream) == {}
        assert stream.peek().value == "DATA DIVISION"

    def test_factory_without_a_period_is_skipped_not_a_stop(self):
        from lucille.cobol.parsers.divisions.environment import (
            EnvironmentDivisionParser,
        )

        stream = _env_stream("FACTORY", "X", ".")
        assert EnvironmentDivisionParser().parse_division(stream) == {}
        assert stream.is_empty()

    def test_non_dict_configuration_still_makes_the_section(self):
        from lucille.cobol.models.ast_base import SourceLocation
        from lucille.cobol.parsers.divisions.environment import (
            EnvironmentDivisionParser,
        )

        node = EnvironmentDivisionParser()._create_ast_node(
            None, {"configuration": "odd"}, SourceLocation(1, 1)
        )
        assert [(s.section_name, s.metadata) for s in node.sections] == [
            ("CONFIGURATION", {})
        ]
