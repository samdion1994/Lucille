"""Statements must not be dropped: handler keywords, verb-like literals, separators and clauses."""

import pytest

from tests.cobol._builders import FAIL_FAST, parse

_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AUDIT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  R1                 PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-A               PIC 9(4) VALUE 1.
       01  WS-B               PIC X(4) VALUE 'X'.
       01  WS-N               PIC 9 VALUE 2.
       01  SW-1               PIC X.
       01  SW-2               PIC X.
       01  WS-T.
           05 WS-E OCCURS 3 INDEXED BY WS-I PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


_FOOTER = "       FAIL.\n           STOP RUN.\n"


def _parse(*lines: str):
    body = "".join(f"           {line}\n" for line in lines)
    return parse(_HEADER + body + _FOOTER, recovery=FAIL_FAST)


def _main(result):
    return result.ast.get_division("PROCEDURE").paragraphs[0].statements


def _types(statements):
    return [type(s).__name__ for s in statements]


def _clean(result):
    assert result.errors == [], result.errors
    assert result.warnings == [], result.warnings


# ---------------------------------------------------------------------------
# 3. Optional ON / AT in handler phrases
# ---------------------------------------------------------------------------


class TestOptionalHandlerKeywords:
    def test_add_size_error_without_on(self):
        result = _parse(
            "ADD 1 TO WS-A SIZE ERROR MOVE 'E' TO WS-B",
            "    NOT SIZE ERROR MOVE 'F' TO WS-B END-ADD.",
        )
        _clean(result)
        add = _main(result)[0]
        assert add.operands == ["1", "WS-A"]
        assert _types(add.on_size_error) == ["MoveStatement"]
        assert _types(add.not_on_size_error) == ["MoveStatement"]
        assert _types(_main(result)) == ["AddStatement"]

    def test_add_inside_call_handler_leaves_not_on_exception_alone(self):
        """NIST IC222A: the ADD's size-error scan must not eat the CALL's
        ``NOT ON EXCEPTION``."""
        result = _parse(
            "CALL 'X' USING WS-A",
            "    ON EXCEPTION",
            "        MOVE 'F' TO WS-B",
            "        ADD 2 TO WS-A",
            "    NOT ON EXCEPTION",
            "        MOVE 'P' TO WS-B",
            "END-CALL.",
        )
        _clean(result)
        call = _main(result)[0]
        assert _types(call.on_exception) == ["MoveStatement", "AddStatement"]
        assert _types(call.not_on_exception) == ["MoveStatement"]

    @pytest.mark.parametrize(
        "source,attr",
        [
            (
                "CALL 'X' USING WS-A EXCEPTION MOVE 'E' TO WS-B END-CALL.",
                "on_exception",
            ),
            ("CALL 'X' USING WS-A OVERFLOW MOVE 'E' TO WS-B END-CALL.", "on_overflow"),
        ],
    )
    def test_call_exception_overflow_without_on(self, source, attr):
        result = _parse(source)
        _clean(result)
        call = _main(result)[0]
        assert call.operands == ["X", "WS-A"]
        assert _types(getattr(call, attr)) == ["MoveStatement"]
        assert _types(_main(result)) == ["CallStatement"]

    def test_call_not_exception_without_on(self):
        result = _parse(
            "CALL 'X' USING WS-A ON EXCEPTION MOVE 'E' TO WS-B",
            "    NOT EXCEPTION MOVE 'F' TO WS-B END-CALL.",
        )
        _clean(result)
        call = _main(result)[0]
        assert _types(call.on_exception) == ["MoveStatement"]
        assert _types(call.not_on_exception) == ["MoveStatement"]

    def test_read_end_and_not_end_without_at(self):
        result = _parse(
            "READ F1 END MOVE 'E' TO WS-B NOT END MOVE 'F' TO WS-B",
            "END-READ.",
        )
        _clean(result)
        read = _main(result)[0]
        assert _types(read.at_end_clause) == ["MoveStatement"]
        assert _types(read.not_at_end_clause) == ["MoveStatement"]

    def test_read_bare_end_does_not_eat_end_program(self):
        source = _HEADER + "           READ F1\n       END PROGRAM AUDIT.\n"
        result = parse(source, recovery=FAIL_FAST)
        read = _main(result)[0]
        assert type(read).__name__ == "IOReadStatement"
        assert not read.at_end_clause

    def test_write_end_of_page_without_at(self):
        result = _parse("WRITE R1 END-OF-PAGE MOVE 'E' TO WS-B END-WRITE.")
        _clean(result)
        write = _main(result)[0]
        assert _types(write.at_eop_clause) == ["MoveStatement"]

    def test_return_and_search_end_without_at(self):
        result = _parse(
            "RETURN F1 END MOVE 'E' TO WS-B END-RETURN.",
            "SEARCH WS-E END MOVE 'G' TO WS-B WHEN WS-E (WS-I) = 'A'",
            "    CONTINUE END-SEARCH.",
        )
        _clean(result)
        ret, search = _main(result)[:2]
        assert _types(ret.at_end_clause) == ["MoveStatement"]
        assert _types(search.at_end_clause) == ["MoveStatement"]

    def test_accept_on_exception(self):
        result = _parse(
            "ACCEPT WS-B ON EXCEPTION DISPLAY 'E'",
            "    NOT ON EXCEPTION DISPLAY 'F' END-ACCEPT.",
        )
        _clean(result)
        accept = _main(result)[0]
        assert _types(accept.on_exception) == ["DisplayStatement"]
        assert _types(accept.not_on_exception) == ["DisplayStatement"]
        assert _types(_main(result)) == ["IOAcceptStatement"]
        d = accept.to_dict()
        assert len(d["on_exception"]) == 1 and len(d["not_on_exception"]) == 1


# ---------------------------------------------------------------------------
# 4. Literals spelled like verbs
# ---------------------------------------------------------------------------


class TestLiteralSpelledLikeVerb:
    def test_if_condition_with_literal_if(self):
        result = _parse(
            "IF WS-B EQUAL TO 'IF'",
            "    MOVE 'STOP' TO WS-B",
            "ELSE",
            "    DISPLAY 'MOVE' 'DISPLAY'",
            "END-IF.",
        )
        _clean(result)
        if_stmt = _main(result)[0]
        assert if_stmt.condition.to_dict()["right_operand"] == "'IF'"
        assert _types(if_stmt.then_statements) == ["MoveStatement"]
        assert _types(if_stmt.else_statements) == ["DisplayStatement"]
        assert _types(_main(result)) == ["IfStatement"]

    def test_compound_condition_with_literal_else(self):
        result = _parse("IF WS-B = 'IF' AND WS-A = 1 MOVE 'A' TO WS-B END-IF.")
        _clean(result)
        assert _types(_main(result)) == ["IfStatement"]
        assert _types(_main(result)[0].then_statements) == ["MoveStatement"]

    def test_string_source_literal_if(self):
        result = _parse("STRING 'IF' DELIMITED BY SIZE INTO WS-B.")
        _clean(result)
        assert _main(result)[0].operands == ['"IF"']

    def test_compute_function_argument_literal(self):
        result = _parse("COMPUTE WS-A = FUNCTION LENGTH('IF').")
        _clean(result)
        assert _types(_main(result)) == ["ComputeStatement"]

    def test_perform_until_literal_stop(self):
        result = _parse("PERFORM FAIL UNTIL WS-B = 'STOP'.")
        _clean(result)
        perform = _main(result)[0]
        assert perform.until_condition is not None

    def test_evaluate_when_literal_verb(self):
        result = _parse(
            "EVALUATE WS-B",
            "    WHEN 'IF' MOVE 'A' TO WS-B",
            "    WHEN 'ELSE' MOVE 'B' TO WS-B",
            "END-EVALUATE.",
        )
        _clean(result)
        ev = _main(result)[0]
        assert len(ev.when_clauses) == 2


# ---------------------------------------------------------------------------
# 6. Statement separators
# ---------------------------------------------------------------------------


class TestStatementSeparators:
    def test_comma_between_statements(self):
        result = _parse("PERFORM FAIL, GO TO FAIL.")
        _clean(result)
        assert _types(_main(result)) == ["PerformStatement", "GoStatement"]

    def test_semicolon_before_else(self):
        """NIST NC107A: ``... GO TO X; ELSE PERFORM FAIL, GO TO X.``"""
        result = _parse("IF WS-B = '1' GO TO FAIL; ELSE PERFORM FAIL, GO TO FAIL.")
        _clean(result)
        if_stmt = _main(result)[0]
        assert _types(if_stmt.then_statements) == ["GoStatement"]
        assert _types(if_stmt.else_statements) == ["PerformStatement", "GoStatement"]
        assert _types(_main(result)) == ["IfStatement"]

    def test_semicolon_before_call_handler(self):
        """NIST IC201A: ``CALL ... USING A, B; ON OVERFLOW ...``"""
        result = _parse(
            "CALL 'X' USING WS-A, WS-B;",
            "    ON OVERFLOW MOVE 'E' TO WS-B",
            "    GO TO FAIL.",
        )
        _clean(result)
        call = _main(result)[0]
        assert call.operands == ["X", "WS-A", "WS-B"]
        assert _types(call.on_overflow) == ["MoveStatement", "GoStatement"]

    @pytest.mark.parametrize(
        "source",
        [
            "WRITE R1 BEFORE ADVANCING 1 LINE ; AT EOP MOVE 1 TO WS-A.",
            "READ F1 ; AT END MOVE 1 TO WS-A.",
            "START F1 ; INVALID KEY MOVE 1 TO WS-A.",
        ],
    )
    def test_separator_before_io_handler(self, source):
        result = _parse(source)
        _clean(result)
        assert _types(_main(result)) == [_types(_main(result))[0]]

    def test_semicolons_in_set_targets(self):
        """NIST NC245A: ``SET INAME1; INAME2; INAME3 TO 3.``"""
        result = _parse("SET WS-I; WS-I; WS-I TO 3.")
        _clean(result)
        assert _main(result)[0].targets == ["WS-I", "WS-I", "WS-I"]

    def test_separators_in_open_close_file_lists(self):
        result = _parse("OPEN INPUT F1, F1 OUTPUT F1.", "CLOSE F1,", "      F1.")
        _clean(result)
        assert _types(_main(result)) == ["IOOpenStatement", "IOCloseStatement"]


# ---------------------------------------------------------------------------
# 7. XML GENERATE clause words
# ---------------------------------------------------------------------------


class TestXmlGenerateClauses:
    def test_suppress_and_not_on_exception_stay_inside_the_statement(self):
        result = _parse(
            "XML GENERATE WS-B FROM WS-T",
            "    SUPPRESS WHEN SPACES",
            "    ON EXCEPTION DISPLAY 'X' STOP RUN",
            "    NOT ON EXCEPTION DISPLAY 'OK'",
            "END-XML.",
        )
        _clean(result)
        assert _types(_main(result)) == ["XmlJsonStatement"]
        node = _main(result)[0]
        assert node.clause_text == "SUPPRESS WHEN SPACES"
        # The handler bodies are real statement lists (2026-09-02), not
        # clause text -- and STOP RUN stayed inside the ON EXCEPTION body.
        assert [s.statement_type for s in node.on_exception] == ["DISPLAY", "STOP"]
        assert [s.statement_type for s in node.not_on_exception] == ["DISPLAY"]

    def test_shamrice_xml_generate_sample_is_clean(self):
        source = open(
            "examples/cobol/cobol/shamrice/xml_generate.cbl", encoding="utf-8"
        ).read()
        result = parse(source, recovery=FAIL_FAST)
        assert not any("SUPPRESS" in w for w in result.warnings), result.warnings
        assert not any("Unparsed tokens" in w for w in result.warnings), result.warnings


# ---------------------------------------------------------------------------
# 8. Clause-level gaps from the NIST sweep
# ---------------------------------------------------------------------------


class TestClauseLevelGaps:
    def test_set_multi_group(self):
        result = _parse("SET     SW-1 TO ON", "        SW-2 TO OFF.")
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.targets == ["SW-1"]
        assert stmt.value == "ON"
        assert stmt.groups == [
            {
                "targets": ["SW-2"],
                "set_type": "TO",
                "value": "OFF",
                "value_is_address_of": False,
                "value_is_entry": False,
            }
        ]
        assert stmt.operands == ["SW-1", "ON", "SW-2", "OFF"]
        assert stmt.to_dict()["groups"] == stmt.groups

    def test_set_index_multi_group(self):
        result = _parse("SET WS-I TO 1 WS-I UP BY 2.")
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.set_type == "TO" and stmt.value == "1"
        assert stmt.groups[0]["set_type"] == "UP_BY"
        assert stmt.groups[0]["value"] == "2"

    @pytest.mark.parametrize(
        "source,field",
        [
            ("OPEN OUTPUT F1 WITH NO REWIND.", "no_rewind"),
            ("OPEN INPUT F1 NO REWIND.", "no_rewind"),
            ("OPEN INPUT F1 REVERSED.", "reversed"),
            ("OPEN I-O F1 WITH LOCK.", "with_lock"),
        ],
    )
    def test_open_options(self, source, field):
        result = _parse(source)
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.file_names == ["F1"]
        assert stmt.to_dict()[field] is True

    @pytest.mark.parametrize(
        "source,field",
        [
            ("CLOSE F1 LOCK.", "with_lock"),
            ("CLOSE F1 NO REWIND.", "no_rewind"),
            ("CLOSE F1 WITH LOCK.", "with_lock"),
        ],
    )
    def test_close_bare_options(self, source, field):
        result = _parse(source)
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.file_names == ["F1"]
        assert stmt.to_dict()["close_options"]["F1"][field] is True

    def test_perform_identifier_times_inline(self):
        result = _parse("PERFORM WS-N TIMES ADD 1 TO WS-A END-PERFORM.")
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.times_count == "WS-N"
        assert _types(stmt.inline_statements) == ["AddStatement"]

    def test_perform_with_test_after_varying_inline(self):
        result = _parse(
            "PERFORM WITH TEST AFTER VARYING WS-A FROM 1 BY 1",
            "    UNTIL WS-A > 3 ADD 1 TO WS-N END-PERFORM.",
        )
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.test_timing == "AFTER"
        assert stmt.varying_clause is not None
        assert _types(stmt.inline_statements) == ["AddStatement"]

    def test_perform_bare_test_before(self):
        result = _parse("PERFORM FAIL THRU FAIL TEST BEFORE", "    UNTIL WS-B = 'Y'.")
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.test_timing == "BEFORE"
        assert stmt.until_condition is not None

    def test_perform_section_qualified_target(self):
        result = _parse("PERFORM FAIL OF MAIN-SECTION.")
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.target_paragraph == "FAIL"
        assert stmt.metadata["target_qualifier"] == "MAIN-SECTION"

    @pytest.mark.parametrize(
        "source,condition",
        [
            ("START F1 KEY IS = WS-B INVALID KEY MOVE 'E' TO WS-B END-START.", "="),
            ("START F1 KEY IS >= WS-B INVALID KEY MOVE 'E' TO WS-B.", ">="),
            ("START F1 KEY > WS-B.", ">"),
            ("START F1 KEY GREATER OR EQUAL TO WS-B.", "GREATER OR EQUAL TO"),
        ],
    )
    def test_start_key_conditions(self, source, condition):
        result = _parse(source)
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.key_condition == condition
        assert stmt.key_name == "WS-B"
        assert _types(_main(result)) == ["IOStartStatement"]

    def test_display_qualified_and_small_numeric_items(self):
        result = _parse("DISPLAY WS-E OF WS-T, 21 SPACES 1325.")
        _clean(result)
        assert _main(result)[0].operands == ["WS-E OF WS-T", "21", "SPACES", "1325"]

    def test_read_key_is_after_with_lock(self):
        result = _parse(
            "READ F1 WITH LOCK KEY IS WS-B INVALID KEY DISPLAY 'N'", "END-READ."
        )
        _clean(result)
        stmt = _main(result)[0]
        assert stmt.key_name == "WS-B"
        assert _types(stmt.invalid_key_clause) == ["DisplayStatement"]

    def test_accept_subscripted_target_and_message_count(self):
        result = _parse("ACCEPT WS-E (2).", "ACCEPT WS-T MESSAGE COUNT.")
        _clean(result)
        first, second = _main(result)[:2]
        assert first.target == "WS-E ( 2 )"
        assert second.from_source == "MESSAGE COUNT"

    def test_call_using_numeric_literal_subscript_and_address_of(self):
        result = _parse(
            "CALL 'X' USING BY VALUE 100 BY REFERENCE ADDRESS OF WS-B",
            "    WS-E (2).",
        )
        _clean(result)
        call = _main(result)[0]
        assert [p["name"] for p in call.to_dict()["using_parameters"]] == [
            "100",
            "ADDRESS OF WS-B",
            "WS-E ( 2 )",
        ]

    def test_stop_figurative_constant(self):
        result = _parse("STOP ZERO.")
        _clean(result)
        assert _main(result)[0].stop_type == "ZERO"

    def test_alter_multi_group_with_qualifiers(self):
        result = _parse(
            "ALTER FAIL TO PROCEED TO MAIN-PARA,",
            "    MAIN-PARA IN MAIN-SEC TO PROCEED TO FAIL OF MAIN-SEC.",
        )
        _clean(result)
        stmt = _main(result)[0]
        assert [(a["from_paragraph"], a["to_paragraph"]) for a in stmt.alterations] == [
            ("FAIL", "MAIN-PARA"),
            ("MAIN-PARA", "FAIL"),
        ]
