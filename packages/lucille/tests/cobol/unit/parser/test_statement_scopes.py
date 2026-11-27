"""CobolParser: where WRITE, READ, RETURN, SEARCH and SORT phrases end."""

from lucille.cobol import parse_cobol
from tests.cobol._builders import FAIL_FAST, parse


def _parse(body: str):
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R10STMT.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 A PIC 9(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       P1.\n" + body + "           STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST, filename="r10.cbl")
    assert result.errors == [], [str(e) for e in result.errors]
    return result


def _paragraphs(result) -> list:
    return list(result.ast.get_procedures())


def _statements(result) -> list:
    (paragraph,) = _paragraphs(result)
    return list(paragraph.statements)


def _types(statements) -> list[str]:
    return [s.statement_type for s in statements or []]


# -- WRITE / REWRITE FROM a literal ------------------------------------------------


def test_write_and_rewrite_from_literals_and_figuratives():
    result = _parse(
        "           WRITE R1 FROM SPACES AFTER ADVANCING 1 LINE.\n"
        "           REWRITE R1 FROM ALL '*'.\n"
        "           WRITE R1 FROM 12.\n"
        "           REWRITE R1 FROM 'ABC'.\n"
        "           DISPLAY 'AFTER'.\n"
    )
    assert result.warnings == []
    assert len(_paragraphs(result)) == 1
    w1, rw1, w2, rw2, display, _stop = _statements(result)
    assert w1.from_clause == "SPACES"
    assert w1.advancing_mode == "AFTER"
    assert rw1.from_clause == 'ALL "*"'
    assert w2.from_clause == "12"
    # quoted, so it cannot be mistaken for a data name ABC
    assert rw2.from_clause == '"ABC"'
    assert display.statement_type == "DISPLAY"


def test_write_in_at_end_is_not_given_the_reads_not_at_end():
    result = _parse(
        "           READ F1\n"
        "               AT END\n"
        "                   WRITE R1\n"
        "               NOT AT END\n"
        "                   DISPLAY 'NAE'\n"
        "           END-READ.\n"
        "           WRITE R1 AT EOP DISPLAY 'P'\n"
        "               NOT AT END-OF-PAGE DISPLAY 'Q'\n"
        "           END-WRITE.\n"
    )
    read, write, _stop = _statements(result)
    (inner_write,) = read.at_end_clause
    assert not inner_write.not_at_eop_clause
    assert _types(read.not_at_end_clause) == ["DISPLAY"]
    assert _types(write.at_eop_clause) == ["DISPLAY"]
    assert _types(write.not_at_eop_clause) == ["DISPLAY"]


def test_phrase_less_statements_stop_at_enclosing_not_phrase():
    nested = [
        "INSPECT A TALLYING C FOR ALL 'X'",
        "PERFORM P2 UNTIL A = 1",
        "SORT T ASCENDING K",
        "JSON GENERATE A FROM B",
    ]
    handlers = [
        ("READ F1", "AT END", "NOT AT END", "END-READ", "at_end_clause"),
        ("CALL 'Z'", "ON EXCEPTION", "NOT ON EXCEPTION", "END-CALL", "on_exception"),
        (
            "ADD 1 TO Q",
            "ON SIZE ERROR",
            "NOT ON SIZE ERROR",
            "END-ADD",
            "on_size_error",
        ),
    ]
    for inner in nested:
        for outer, phrase, not_phrase, end, attr in handlers:
            result = _parse(
                f"           {outer}\n"
                f"               {phrase}\n"
                f"                   {inner}\n"
                f"               {not_phrase}\n"
                "                   DISPLAY 'NEG'\n"
                f"           {end}.\n"
            )
            statement, _stop = _statements(result)
            assert len(getattr(statement, attr)) == 1, (inner, outer)
            not_attr = "not_" + attr
            assert _types(getattr(statement, not_attr)) == ["DISPLAY"], (inner, outer)


def test_return_in_invalid_key_leaves_not_invalid_key_to_the_read():
    result = _parse(
        "           READ F1 KEY IS K\n"
        "               INVALID KEY\n"
        "                   RETURN SF\n"
        "               NOT INVALID KEY\n"
        "                   DISPLAY 'V'\n"
        "           END-READ.\n"
    )
    read, _stop = _statements(result)
    assert _types(read.invalid_key_clause) == ["RETURN"]
    assert _types(read.not_invalid_key_clause) == ["DISPLAY"]


def test_search_qualified_table_and_varying_index():
    result = _parse(
        "           SEARCH T OF G VARYING IX OF G2\n"
        "               AT END DISPLAY 1\n"
        "               WHEN K (IX) = 1 DISPLAY 2\n"
        "           END-SEARCH.\n"
    )
    assert result.warnings == []
    search, _stop = _statements(result)
    assert search.table_name == "T OF G"
    assert search.varying_variable == "IX OF G2"
    assert _types(search.at_end_clause) == ["DISPLAY"]
    assert len(search.when_clauses) == 1


# -- SEARCH ends at the sentence period -------------------------------------------


def test_search_when_body_ends_at_sentence_period():
    result = _parse(
        "           SEARCH T AT END DISPLAY 1\n"
        "               WHEN K (IX) = 1 DISPLAY 2.\n"
        "           DISPLAY 3.\n"
        "           SEARCH T AT END DISPLAY 4.\n"
        "           DISPLAY 5.\n"
    )
    statements = _statements(result)
    assert _types(statements) == ["SEARCH", "DISPLAY", "SEARCH", "DISPLAY", "STOP"]
    first, _d3, second, _d5, _stop = statements
    (when,) = first.when_clauses
    assert _types(when["statements"]) == ["DISPLAY"]
    assert _types(second.at_end_clause) == ["DISPLAY"]


_FILE_HDR = """IDENTIFICATION DIVISION.
PROGRAM-ID. T.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT F ASSIGN TO "F" ORGANIZATION INDEXED RECORD KEY FK
        ACCESS DYNAMIC.
DATA DIVISION.
FILE SECTION.
FD F.
01 FR.
   05 FK PIC X(5).
WORKING-STORAGE SECTION.
01 G.
   05 A PIC X(5).
   05 B PIC X(5).
   05 N PIC 99.
PROCEDURE DIVISION.
P1.
"""


def _free(body: str):
    return parse_cobol(_FILE_HDR + body, free_form=True)


# -- 4. qualifiers on SORT/MERGE keys and CANCEL -----------------------------


def test_sort_key_qualifier_kept_and_later_keys_not_lost():
    """``KEY K OF SR`` dropped ``OF SR`` and ended the key list, losing the
    DESCENDING key after it."""
    src = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "ENVIRONMENT DIVISION.\n"
        "INPUT-OUTPUT SECTION.\n"
        "FILE-CONTROL.\n"
        '    SELECT SF ASSIGN TO "S".\n'
        '    SELECT IF1 ASSIGN TO "I".\n'
        "DATA DIVISION.\n"
        "FILE SECTION.\n"
        "SD SF.\n"
        "01 SR.\n"
        "   05 K PIC X(3).\n"
        "FD IF1.\n"
        "01 IR PIC X(3).\n"
        "WORKING-STORAGE SECTION.\n"
        "01 G.\n"
        "   05 X PIC X(8).\n"
        "PROCEDURE DIVISION.\n"
        "    SORT SF ON ASCENDING KEY K OF SR DESCENDING K IN SR\n"
        "        USING IF1 GIVING IF1\n"
        "    MERGE SF ON ASCENDING KEY K OF SR USING IF1 IF1 GIVING IF1\n"
        "    CANCEL X OF G\n"
        "    STOP RUN.\n"
    )
    result = parse_cobol(src, free_form=True)
    assert result.errors == [] and result.warnings == []
    (sort,) = result.ast.find_all_by_type("SortStatement")
    assert sort.keys == [
        {"field": "K OF SR", "order": "ASCENDING"},
        {"field": "K IN SR", "order": "DESCENDING"},
    ]
    assert sort.using_files == ["IF1"]
    (merge,) = result.ast.find_all_by_type("MergeStatement")
    assert merge.keys == [{"field": "K OF SR", "order": "ASCENDING"}]
    (cancel,) = result.ast.find_all_by_type("CancelStatement")
    assert cancel.program_names == ["X OF G"]


# -- 12. SPECIAL-NAMES SYMBOLIC CHARACTERS followed by CLASS -----------------


def test_symbolic_characters_do_not_swallow_class_clause():
    """``... TAB IS 10 CLASS HEX IS "0" THRU "F"`` recorded CLASS as a
    symbolic character with ordinal 0 and lost the class definition."""
    result = parse_cobol(
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "ENVIRONMENT DIVISION.\n"
        "CONFIGURATION SECTION.\n"
        "SPECIAL-NAMES.\n"
        "    SYMBOLIC CHARACTERS BELL IS 8 TAB IS 10\n"
        '    CLASS HEXCHARS IS "0" THRU "9" "A" THRU "F".\n'
        "PROCEDURE DIVISION.\n"
        "    STOP RUN.\n",
        free_form=True,
    )
    env = result.ast.to_dict()["divisions"]["ENVIRONMENT"]
    names = env["sections"]["CONFIGURATION"]["metadata"]["special_names"]
    assert [s["name"] for s in names["symbolic_characters"]] == ["BELL", "TAB"]
    assert names["class_definitions"] == [
        {"name": "HEXCHARS", "ranges": ["0", "THRU", "9", "A", "THRU", "F"]}
    ]


# -- 13. WRITE ... ADVANCING qualified identifier ----------------------------


def test_write_advancing_qualified_line_count():
    result = _free("    WRITE FR AFTER ADVANCING N OF G LINES\n    STOP RUN.\n")
    assert result.warnings == []
    (write,) = result.ast.find_all_by_type("IOWriteStatement")
    assert write.to_dict()["advancing_clause"] == {
        "type": "AFTER",
        "value": "N OF G",
        "unit": "LINES",
    }
