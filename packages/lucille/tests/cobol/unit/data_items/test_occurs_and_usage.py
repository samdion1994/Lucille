"""Data items: OCCURS keys, comments, USAGE words and serialization."""

from lucille.cobol.lexer import CobolLexer, TokenType
from tests.cobol._builders import FAIL_FAST, parse


def _program_2(table_lines: list[str]) -> str:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. OCCKEY.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-N PIC 9 VALUE 5.",
        *table_lines,
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        "    SEARCH ALL E2 WHEN K2(IX2) = 'A' DISPLAY 'F' END-SEARCH",
        "    STOP RUN.",
    ]
    return "".join(f"       {line}\n" for line in lines)


TABLES = [
    "01 T2.",
    "   05 E2 OCCURS 5 INDEXED BY IX2 ASCENDING KEY IS K2.",
    "      10 K2 PIC X.",
    "01 T4.",
    "   05 E4 OCCURS 5 TIMES",
    "         INDEXED BY IX4",
    "         ASCENDING KEY K4.",
    "      10 K4 PIC X.",
    "01 T5.",
    "   05 E5 OCCURS 1 TO 5 DEPENDING ON WS-N",
    "         DESCENDING KEY IS K5 INDEXED BY IX5, IX6",
    "         ASCENDING L5.",
    "      10 K5 PIC X.",
    "      10 L5 PIC X.",
]


def _parse_2(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="occkey.cbl")
    assert result.success, result.errors
    assert result.warnings == [], result.warnings
    return result


def _occurs(result, name: str):
    for item in result.ast.find_all_by_type("CobolDataItem"):
        if item.name == name:
            return item.occurs_clause
    raise AssertionError(name)


def test_key_after_indexed_by_is_a_key_not_an_index_name_issue_542():
    result = _parse_2(_program_2(TABLES))
    e2 = _occurs(result, "E2")
    assert e2.index_names == ["IX2"]
    assert e2.key_clauses == [{"direction": "ASCENDING", "keys": ["K2"]}]
    e4 = _occurs(result, "E4")
    assert e4.index_names == ["IX4"]
    assert e4.key_clauses == [{"direction": "ASCENDING", "keys": ["K4"]}]


def test_phrases_interleave_and_repeat_issue_542():
    e5 = _occurs(_parse_2(_program_2(TABLES)), "E5")
    assert e5.index_names == ["IX5", "IX6"]
    assert e5.key_clauses == [
        {"direction": "DESCENDING", "keys": ["K5"]},
        {"direction": "ASCENDING", "keys": ["L5"]},
    ]


def _prog(*ws: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        + "".join(line + "\n" for line in ws)
        + "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )


def _items(result) -> dict[str, dict]:
    out = {}
    for item in result.ast.find_all_by_type("CobolDataItem"):
        out[item.name] = item.to_dict()
    return out


# ---------------------------------------------------------------------------
# 1. An OCCURS count past INT_MAX raised OverflowError
# ---------------------------------------------------------------------------


class TestOccursCountBeyondCInt:
    """A compiled clause loop held OCCURS counts in C ``int``s. ``int()`` of
    a count past 2**31-1 then raised ``OverflowError`` -- not one of the
    ``TypeError``/``ValueError`` the loop guards against -- and the division
    loop recovered by abandoning the whole DATA DIVISION: every item gone,
    one "value too large to convert to int" error at line 1. The pure-Python
    walker keeps the count as a Python int."""

    SRC = _prog(
        "       01 WS-T.",
        "          05 WS-E PIC X OCCURS 3000000000 TIMES.",
        "          05 WS-F PIC X OCCURS 1 TO 2147483648 TIMES DEPENDING ON WS-N.",
        "       01 WS-N PIC 9(10).",
    )

    def test_large_counts_keep_the_division(self):
        result = parse(self.SRC, recovery=FAIL_FAST)
        assert result.errors == []
        items = _items(result)
        assert set(items) == {"WS-T", "WS-E", "WS-F", "WS-N"}
        assert items["WS-E"]["occurs_clause"]["max_times"] == 3000000000
        assert items["WS-F"]["occurs_clause"]["min_times"] == 1
        assert items["WS-F"]["occurs_clause"]["max_times"] == 2147483648


# ---------------------------------------------------------------------------
# 3. `*>` floating comments inside a data description entry
# ---------------------------------------------------------------------------


class TestFloatingCommentInDataEntry:
    """A ``*>`` floating comment (Enterprise COBOL 6.x) can end any line of a
    data description entry, including one that breaks between a clause
    keyword and its operand. The sub-clause readers skipped line breaks but
    not COMMENT tokens, so the operand after the comment was dropped as an
    "unparsed token" -- or, for ``OCCURS *> ...`` / ``10 TIMES``, read as a
    phantom data item with level number 10. Both clause loops did it."""

    def test_indexed_by_after_a_comment(self):
        result = parse(
            _prog(
                "       01 WS-T.",
                "          05 WS-E PIC X OCCURS 10 TIMES *> one per region",
                "                  INDEXED BY IX.",
            ),
            recovery=FAIL_FAST,
        )
        assert result.warnings == []
        occurs = _items(result)["WS-E"]["occurs_clause"]
        assert occurs["max_times"] == 10
        assert occurs["index_names"] == ["IX"]

    def test_occurs_count_after_a_comment_is_not_a_level_number(self):
        result = parse(
            _prog(
                "       01 WS-T.",
                "          05 WS-E PIC X OCCURS *> sized for the worst case",
                "                  10 TIMES DEPENDING ON WS-N.",
                "       01 WS-N PIC 99.",
            ),
            recovery=FAIL_FAST,
        )
        assert result.warnings == []
        items = _items(result)
        assert set(items) == {"WS-T", "WS-E", "WS-N"}
        occurs = items["WS-E"]["occurs_clause"]
        assert (occurs["max_times"], occurs["depending_on"]) == (10, "WS-N")

    def test_picture_and_value_operands_after_a_comment(self):
        result = parse(
            _prog(
                "       01 WS-A PIC *> customer name",
                "              X(10) VALUE *> blank until read",
                "              SPACES.",
                "       01 WS-B REDEFINES *> same bytes",
                "              WS-A PIC 9(10).",
            ),
            recovery=FAIL_FAST,
        )
        assert result.warnings == []
        items = _items(result)
        assert items["WS-A"]["picture_clause"]["pattern"] == "X(10)"
        assert items["WS-A"]["value_clause"] == "SPACES"
        assert items["WS-B"]["redefines"] == "WS-A"


HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REG1008.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""


FOOTER = """\
       PROCEDURE DIVISION.
       MAIN.
           GOBACK.
"""


def _item(decl: str, name: str = "M"):
    result = parse(
        HEADER + "       01  REC.\n           " + decl + "\n" + FOOTER,
        recovery=FAIL_FAST,
    )
    assert result.errors == []
    items = [i for i in result.ast.find_all_by_type("CobolDataItem") if i.name == name]
    assert len(items) == 1, items
    return items[0], result.warnings


class TestPictureScanStopsAtAGap:
    def test_unknown_word_after_a_space_is_not_picture(self):
        item, warnings = _item("05  M PIC X(3) FOO.")
        assert item.picture_clause.pattern == "X(3)"
        assert item.calculate_size() == 3
        assert any("FOO" in str(w) for w in warnings)

    def test_values_are_on_an_elementary_item(self):
        item, warnings = _item("05  M PIC X(3) VALUES ARE 'ABC'.")
        assert item.picture_clause.pattern == "X(3)"
        assert item.calculate_size() == 3
        assert any("VALUES" in str(w) for w in warnings)

    def test_edited_picture_with_symbol_tokens_is_whole(self):
        item, warnings = _item("05  M PIC $$,$$9.99CR.")
        assert item.picture_clause.pattern == "$$,$$9.99CR"
        assert item.calculate_size() == 11
        assert warnings == []

    def test_continued_picture_keeps_both_halves(self):
        src = HEADER + ("       01  M PIC 9(3)\n      -    V99.\n") + FOOTER
        result = parse(src, recovery=FAIL_FAST)
        item = [
            i for i in result.ast.find_all_by_type("CobolDataItem") if i.name == "M"
        ][0]
        assert item.picture_clause.pattern == "9(3)V99"
        assert item.calculate_size() == 5

    def test_picture_on_the_next_line_still_tolerated(self):
        src = HEADER + "       01  M PIC\n              X(4).\n" + FOOTER
        result = parse(src, recovery=FAIL_FAST)
        item = [
            i for i in result.ast.find_all_by_type("CobolDataItem") if i.name == "M"
        ][0]
        assert item.picture_clause.pattern == "X(4)"


HEADER_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REG0928.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""


FOOTER_2 = """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""


def _parse_3(ws_source: str):
    result = parse(
        HEADER_2 + ws_source + FOOTER_2, recovery=FAIL_FAST, filename="reg0928.cbl"
    )
    assert result.success, result.errors
    return result


def _item_2(result, name: str):
    for item in result.ast.find_all_by_type("DataItem"):
        if item.name == name:
            return item
    raise AssertionError(f"no data item {name}")


class TestBareUsageWords:
    def test_bare_national_is_the_usage_not_part_of_the_picture(self):
        result = _parse_3(
            "       01  REC.\n"
            "           05  A  PIC N(5) NATIONAL.\n"
            "           05  B  PIC 9(5) NATIONAL VALUE 12.\n"
        )
        assert result.warnings == []
        a = _item_2(result, "A")
        assert a.picture_clause.pattern == "N(5)"
        assert a.usage == "NATIONAL"
        assert a.calculate_size() == 10
        b = _item_2(result, "B")
        assert b.picture_clause.pattern == "9(5)"
        assert b.usage == "NATIONAL"
        assert b.value_clause == "12"

    def test_bare_display_1_and_is_national(self):
        result = _parse_3(
            "       01  REC.\n"
            "           05  G1  PIC G(5) DISPLAY-1.\n"
            "           05  N1  PIC 9(4) IS NATIONAL.\n"
        )
        assert result.warnings == []
        assert _item_2(result, "G1").usage == "DISPLAY-1"
        assert _item_2(result, "N1").usage == "NATIONAL"

    def test_bare_utf8(self):
        result = _parse_3("       01  U1  PIC U(4) UTF-8.\n")
        assert result.warnings == []
        u1 = _item_2(result, "U1")
        assert u1.picture_clause.pattern == "U(4)"
        assert u1.usage == "UTF-8"


class TestOccursQualifiedDependingOn:
    SOURCE = (
        "       01  REC.\n"
        "           05  TBL OCCURS 1 TO 10 TIMES DEPENDING ON CNT OF CTL\n"
        "                   ASCENDING KEY IS K1 OF TBL K2\n"
        "                   DESCENDING K3\n"
        "                   INDEXED BY IX1 IX2.\n"
        "               10  K1   PIC X.\n"
        "               10  K2   PIC X.\n"
        "               10  K3   PIC X.\n"
        "       01  CTL.\n"
        "           05  CNT      PIC 9(2).\n"
    )

    def test_keys_and_indexes_survive_a_qualified_counter(self):
        result = _parse_3(self.SOURCE)
        assert result.warnings == []
        occurs = _item_2(result, "TBL").occurs_clause
        assert occurs.depending_on == "CNT"
        assert occurs.depending_on_qualifiers == ["CTL"]
        assert occurs.max_times == 10
        assert occurs.key_clauses == [
            {"direction": "ASCENDING", "keys": ["K1", "K2"]},
            {"direction": "DESCENDING", "keys": ["K3"]},
        ]
        assert occurs.index_names == ["IX1", "IX2"]
        assert occurs.to_dict()["depending_on_qualifiers"] == ["CTL"]

    def test_unqualified_counter_serializes_no_qualifiers(self):
        result = _parse_3(
            "       01  REC.\n"
            "           05  N  PIC 9.\n"
            "           05  T  PIC X OCCURS 1 TO 5 DEPENDING ON N\n"
            "                  INDEXED BY TX.\n"
        )
        occurs = _item_2(result, "T").occurs_clause
        assert occurs.depending_on_qualifiers == []
        assert "depending_on_qualifiers" not in occurs.to_dict()
        assert occurs.index_names == ["TX"]


class TestAddressUsageSizes:
    def test_procedure_pointer_is_a_doubleword(self):
        result = _parse_3(
            "       01  REC.\n"
            "           05  P1  USAGE PROCEDURE-POINTER.\n"
            "           05  P2  USAGE FUNCTION-POINTER.\n"
            "           05  P3  USAGE POINTER.\n"
            "           05  P4  USAGE OBJECT REFERENCE.\n"
        )
        assert _item_2(result, "P1").calculate_size() == 8
        assert _item_2(result, "P2").calculate_size() == 4
        assert _item_2(result, "P3").calculate_size() == 4
        assert _item_2(result, "P4").calculate_size() == 4
        assert _item_2(result, "REC").calculate_size() == 20


_CURRENCY_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           CURRENCY SIGN IS 'EUR' WITH PICTURE SYMBOL '#'.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-AMT PIC ###9.99.
       01 WS-#N PIC 9.
       PROCEDURE DIVISION.
           MOVE 1 TO WS-#N.
           GOBACK.
"""


def test_currency_symbol_still_currency_in_picture_issues_814_809() -> None:
    tokens = CobolLexer(_CURRENCY_SOURCE).tokenize()
    line9 = [t for t in tokens if t.location and t.location.line == 9]
    assert [t.type for t in line9 if t.value == "#"] == [TokenType.CURRENCY] * 3


def _program_3(data: str = "", proc: str = "", env: str = "", file_section: str = ""):
    env_block = f"{env}\n" if env else ""
    fs_block = f"FILE SECTION.\n{file_section}\n" if file_section else ""
    return (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        f"{env_block}"
        "DATA DIVISION.\n"
        f"{fs_block}"
        "WORKING-STORAGE SECTION.\n"
        f"{data}\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        f"{proc}\n"
        "    STOP RUN.\n"
    )


def _ws_items(result):
    for div in result.ast.divisions:
        for sec in div.sections:
            if getattr(sec, "section_name", "").upper().startswith("WORKING"):
                return sec.data_items
    raise AssertionError("no WORKING-STORAGE section")


class TestFinding03UsageDisplay:
    def test_usage_is_display_usage_display_and_bare_display(self):
        result = parse(
            _program_3(
                "01 Q2 PIC X(3) USAGE IS DISPLAY.\n"
                "01 Q3 PIC X(3) USAGE DISPLAY.\n"
                "01 Q4 PIC X(3) DISPLAY.\n"
                "01 Q5 PIC S9(4) USAGE IS DISPLAY SIGN IS LEADING SEPARATE."
            )
        )
        assert result.warnings == []
        items = {i.name: i for i in _ws_items(result)}
        for name in ("Q2", "Q3", "Q4", "Q5"):
            assert items[name].usage == "DISPLAY", name
            assert items[name].picture_clause.pattern.startswith(("X", "S9"))
        assert items["Q5"].sign_clause == "LEADING SEPARATE"


class TestConditionNamesAndRenamesSerialization:
    """C5 — 88/66 level items must survive the to_dict() boundary."""

    SOURCE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC.
          05 WS-X PIC 9(3).
          05 WS-Y PIC X(4).
       66 WS-REN RENAMES WS-X THRU WS-Y.
       01 WS-FLAG PIC X.
          88 FLAG-ON VALUE 'Y'.
          88 FLAG-OFF VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN.
           GOBACK.
"""

    def test_condition_names_serialized_under_parent(self):
        result = parse(self.SOURCE, filename="probe.cbl")
        section = result.ast.to_dict()["divisions"]["DATA"]["sections"][
            "WORKING-STORAGE"
        ]
        flag = next(d for d in section["data_items"] if d["name"] == "WS-FLAG")
        names = {c["name"] for c in flag["condition_names"]}
        assert names == {"FLAG-ON", "FLAG-OFF"}
        flag_on = next(c for c in flag["condition_names"] if c["name"] == "FLAG-ON")
        assert flag_on["values"] == ["Y"]

    def test_renames_serialized_on_section(self):
        result = parse(self.SOURCE, filename="probe.cbl")
        section = result.ast.to_dict()["divisions"]["DATA"]["sections"][
            "WORKING-STORAGE"
        ]
        renames = section["renames_items"]
        assert len(renames) == 1
        assert renames[0]["name"] == "WS-REN"
        assert renames[0]["renames_from"] == "WS-X"
        assert renames[0]["renames_through"] == "WS-Y"


DATA_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
{data}
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'HI'.
"""


def _parse_data(data: str):
    return parse(
        DATA_TEMPLATE.format(data=data), recovery=FAIL_FAST, filename="probe.cbl"
    )


def _occurs_2(item_name: str, result):
    for di in result.ast.find_all_by_type("CobolDataItem"):
        d = di.to_dict()
        if d.get("name") == item_name and d.get("occurs_clause"):
            return d["occurs_clause"]
    return None


class TestOccursKeyAndIndex:
    def test_ascending_key_captured_and_indexed_by_survives(self):
        result = _parse_data(
            "       01 TBL.\n"
            "          05 ELT OCCURS 5 ASCENDING KEY IS ELT-K INDEXED BY IDX.\n"
            "             10 ELT-K PIC X(4)."
        )
        oc = _occurs_2("ELT", result)
        assert oc is not None
        assert oc.get("key_clauses") == [{"direction": "ASCENDING", "keys": ["ELT-K"]}]
        # The KEY clause no longer eats the following INDEXED BY.
        assert oc.get("indexed_by") == "IDX"

    def test_descending_key_multiple_keys_and_indexes(self):
        result = _parse_data(
            "       01 TBL.\n"
            "          05 E OCCURS 5 DESCENDING KEY IS EK EJ INDEXED BY I1 I2.\n"
            "             10 EK PIC X(4).\n"
            "             10 EJ PIC X(4)."
        )
        oc = _occurs_2("E", result)
        assert oc is not None
        assert oc.get("key_clauses") == [
            {"direction": "DESCENDING", "keys": ["EK", "EJ"]}
        ]
        assert oc.get("index_names") == ["I1", "I2"]
        assert oc.get("indexed_by") == "I1"

    def test_plain_indexed_by_still_works(self):
        result = _parse_data(
            "       01 TBL.\n"
            "          05 ELT OCCURS 5 INDEXED BY IDX.\n"
            "             10 ELT-K PIC X(4)."
        )
        oc = _occurs_2("ELT", result)
        assert oc is not None
        assert oc.get("indexed_by") == "IDX"
        assert oc.get("key_clauses") is None
