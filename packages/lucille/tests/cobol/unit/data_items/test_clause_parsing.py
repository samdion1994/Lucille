"""Data items: RENAMES, level 88, level 66 and OCCURS DEPENDING ON."""

from lucille.cobol import parse_cobol
from lucille.cobol.models.data_items import (
    CobolDataItem,
    ConditionNameItem,
    RenamesItem,
)
from tests.cobol._builders import FAIL_FAST, parse


def _program(data_lines: str, *, extra_divisions: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. R10.\n"
        f"{extra_divisions}"
        "       DATA DIVISION.\n"
        f"{data_lines}"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )


def _ws(entries: str) -> str:
    return _program("       WORKING-STORAGE SECTION.\n" + entries)


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result


def _conditions(result) -> dict[str, ConditionNameItem]:
    found: dict[str, ConditionNameItem] = {}

    def walk(item: CobolDataItem) -> None:
        for child in item.children:
            if isinstance(child, ConditionNameItem):
                found[child.name] = child
            elif isinstance(child, CobolDataItem):
                walk(child)

    for section in result.ast.get_division("DATA").sections:
        for record in section.data_items:
            walk(record)
    return found


def _renames(result) -> dict[str, RenamesItem]:
    return {
        child.name: child
        for section in result.ast.get_division("DATA").sections
        for child in section.children
        if isinstance(child, RenamesItem)
    }


# ---------------------------------------------------------------------------
# FD RECORD VARYING: an omitted FROM/TO bound was filled from the other
# ---------------------------------------------------------------------------


def _fd_record_clause(record_clause: str) -> dict:
    source = _program(
        "       FILE SECTION.\n"
        "       FD F\n"
        f"           {record_clause}.\n"
        "       01 F-REC PIC X(80).\n",
        extra_divisions=(
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT F ASSIGN TO DD1.\n"
        ),
    )
    record = _parse(source).ast.get_division("DATA").sections[0].data_items[0]
    return record.get_metadata("fd_clauses")["record"]


# ---------------------------------------------------------------------------
# Level-66 RENAMES: line breaks and qualifiers lost the THRU operand
# ---------------------------------------------------------------------------


def test_renames_operands_across_lines_and_qualified() -> None:
    result = _parse(
        _ws(
            "       01 REC.\n"
            "          05 A PIC X(2).\n"
            "          05 B PIC X(3).\n"
            "          05 C PIC X(4).\n"
            "       66 R-SPLIT RENAMES A\n"
            "                  THRU C.\n"
            "       66 R-NEXT RENAMES\n"
            "                  B.\n"
            "       66 R-QUAL RENAMES A OF REC THRU C OF REC.\n"
            "       66 R-LATE\n"
            "                  RENAMES B THRU C.\n"
            "       01 AFTER-REC PIC X.\n"
        )
    )
    assert result.warnings == []
    renames = _renames(result)
    assert (renames["R-SPLIT"].renames_from, renames["R-SPLIT"].renames_through) == (
        "A",
        "C",
    )
    assert (renames["R-NEXT"].renames_from, renames["R-NEXT"].renames_through) == (
        "B",
        None,
    )
    qual = renames["R-QUAL"]
    assert (qual.renames_from, qual.renames_through) == ("A", "C")
    assert qual.renames_from_qualifiers == ["REC"]
    assert qual.to_dict()["renames_through_qualifiers"] == ["REC"]
    assert (renames["R-LATE"].renames_from, renames["R-LATE"].renames_through) == (
        "B",
        "C",
    )
    names = [
        item.name for item in result.ast.get_division("DATA").sections[0].data_items
    ]
    assert names == ["REC", "AFTER-REC"]


def test_level_88_when_set_to_false_split_across_lines() -> None:
    conditions = _conditions(
        _parse(
            _ws(
                "       01 REC.\n"
                "          05 F PIC X.\n"
                "             88 F-YES VALUE 'Y'\n"
                "                WHEN SET TO\n"
                "                FALSE IS 'N'.\n"
                "             88 F-NO VALUE 'N' WHEN SET TO FALSE 'Y'.\n"
                "          05 G PIC X.\n"
            )
        )
    )
    assert conditions["F-YES"].values == ["Y"]
    assert conditions["F-YES"].false_value == "N"
    assert conditions["F-NO"].false_value == "Y"


def test_fd_record_varying_bounds_are_read_by_keyword() -> None:
    to_only = _fd_record_clause("RECORD IS VARYING IN SIZE TO 80 CHARACTERS")
    assert (to_only["min"], to_only["max"]) == (None, 80)
    from_only = _fd_record_clause("RECORD VARYING FROM 20 CHARACTERS")
    assert (from_only["min"], from_only["max"]) == (20, None)
    both = _fd_record_clause("RECORD VARYING IN SIZE FROM 20 TO 80")
    assert (both["min"], both["max"]) == (20, 80)
    fixed = _fd_record_clause("RECORD CONTAINS 20 TO 80 CHARACTERS")
    assert (fixed["varying"], fixed["min"], fixed["max"]) == (False, 20, 80)


# -- 8. level-88 entries -----------------------------------------------------


def _level88(entry: str):
    src = (
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 A PIC X.\n" + entry + "01 B PIC X.\n"
        "PROCEDURE DIVISION.\n"
        "    STOP RUN.\n"
    )
    result = parse_cobol(src, free_form=True)
    item = result.ast.find_all_by_type("CobolDataItem")[0]
    return result, item.to_dict()["condition_names"][0]


# -- 1. CURRENCY SIGN IS "<": an operator-shaped currency symbol -------------


def test_operator_currency_symbol_lexes_as_picture_symbol():
    """``PIC <(3),<<<.99`` under ``CURRENCY SIGN IS "<"`` lexed as LESS
    operators: the picture was lost and bogus ANONYMOUS items appeared."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       CONFIGURATION SECTION.\n"
        "       SPECIAL-NAMES.\n"
        '           CURRENCY SIGN IS "<".\n'
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 G.\n"
        '          03 FL-LESS PICTURE <(3),<<<.99 VALUE " <1,111.11".\n'
        "          03 NXT PIC X.\n"
        "       PROCEDURE DIVISION.\n"
        '           IF NXT < "A" DISPLAY "Y".\n'
        "           STOP RUN.\n"
    )
    result = parse(src, recovery=FAIL_FAST)
    assert result.errors == [] and result.warnings == []
    items = {i.name: i.to_dict() for i in result.ast.find_all_by_type("CobolDataItem")}
    assert set(items) == {"G", "FL-LESS", "NXT"}
    picture = items["FL-LESS"]["picture_clause"]
    assert picture["pattern"] == "<(3),<<<.99"
    assert picture["metadata"]["currency_symbols"] == ["<"]
    (stmt,) = result.ast.find_all_by_type("IfStatement")
    assert stmt.to_dict()["condition"]["operator"] == "LESS"


def test_level88_false_phrase_without_when_set_to():
    """``88 V VALUE 'A' FALSE 'Z'`` (WHEN SET TO omitted) lost the false
    value silently."""
    result, cond = _level88('   88 V VALUES ARE "A" "B" THRU "D" FALSE "Z".\n')
    assert result.warnings == []
    assert cond["values"] == ["A", "B", "THROUGH:D"]
    assert cond["false_value"] == "Z"


def test_level88_unparsed_tail_is_reported():
    result, cond = _level88('   88 V VALUE "A" FOO BAR.\n')
    assert cond["values"] == ["A"]
    assert any("'FOO'" in w and "condition-name 'V'" in w for w in result.warnings)


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


# ---------------------------------------------------------------------------
# DECIMAL-POINT IS COMMA: a digit-comma-digit picture run keeps its comma
# ---------------------------------------------------------------------------


def test_decimal_point_comma_float_picture_keeps_its_decimal_comma():
    source = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           DECIMAL-POINT IS COMMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 F1 PIC -9,9(5)E-99.
       01 F2 PIC 9,99.
       PROCEDURE DIVISION.
           STOP RUN.
"""
    ast = _ast(source)
    items = ast.get_division("DATA").get_section_by_name("WORKING-STORAGE").data_items
    f1, f2 = (item.picture_clause for item in items)
    assert f1.pattern == "-9,9(5)E-99"
    assert (f1.integer_digits, f1.decimal_digits) == (1, 5)
    assert f2.pattern == "9,99"
    assert (f2.integer_digits, f2.decimal_digits) == (1, 2)


class TestLevel88ConditionNames:
    COBOL_88 = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TEST88.
000300 DATA DIVISION.
000400 WORKING-STORAGE SECTION.
000500 01  WS-STATUS        PIC X.
000600     88  STATUS-OPEN  VALUE "O".
000700     88  STATUS-CLOSED VALUE "C" "D".
000800 PROCEDURE DIVISION.
000900 MAIN-PARA.
001000     STOP RUN.
"""

    def test_88_items_parsed(self):
        result = parse(self.COBOL_88)
        all_nodes = result.ast.find_all_by_type("ConditionNameItem")
        assert len(all_nodes) == 2, (
            f"Expected 2 ConditionNameItems, got {len(all_nodes)}"
        )

    def test_88_item_name(self):
        result = parse(self.COBOL_88)
        nodes = result.ast.find_all_by_type("ConditionNameItem")
        names = {n.name for n in nodes}
        assert "STATUS-OPEN" in names
        assert "STATUS-CLOSED" in names

    def test_88_item_single_value(self):
        result = parse(self.COBOL_88)
        nodes = result.ast.find_all_by_type("ConditionNameItem")
        open_node = next(n for n in nodes if n.name == "STATUS-OPEN")
        assert "O" in open_node.values

    def test_88_multi_value(self):
        result = parse(self.COBOL_88)
        nodes = result.ast.find_all_by_type("ConditionNameItem")
        closed_node = next(n for n in nodes if n.name == "STATUS-CLOSED")
        assert len(closed_node.values) == 2
        assert "C" in closed_node.values
        assert "D" in closed_node.values

    def test_88_attached_to_parent(self):
        from lucille.cobol.models.data_items import ConditionNameItem

        result = parse(self.COBOL_88)
        ws_items = result.ast.find_all_by_type("DataItem")
        ws_status = next(
            (i for i in ws_items if getattr(i, "name", "") == "WS-STATUS"), None
        )
        assert ws_status is not None
        cond_children = [
            c for c in ws_status.children if isinstance(c, ConditionNameItem)
        ]
        assert len(cond_children) == 2

    def test_88_to_dict(self):
        result = parse(self.COBOL_88)
        nodes = result.ast.find_all_by_type("ConditionNameItem")
        d = nodes[0].to_dict()
        assert d["node_type"] == "ConditionNameItem"
        assert "name" in d
        assert "values" in d


class TestLevel66Renames:
    COBOL_66 = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TEST66.
000300 DATA DIVISION.
000400 WORKING-STORAGE SECTION.
000500 01  WS-RECORD.
000600     05  WS-FIRST    PIC X(5).
000700     05  WS-SECOND   PIC X(5).
000800 66  WS-ALIAS        RENAMES WS-FIRST.
000900 66  WS-RANGE        RENAMES WS-FIRST THROUGH WS-SECOND.
001000 PROCEDURE DIVISION.
001100 MAIN-PARA.
001200     STOP RUN.
"""

    def test_66_items_parsed(self):
        result = parse(self.COBOL_66)
        nodes = result.ast.find_all_by_type("RenamesItem")
        assert len(nodes) == 2

    def test_66_item_name(self):
        result = parse(self.COBOL_66)
        nodes = result.ast.find_all_by_type("RenamesItem")
        names = {n.name for n in nodes}
        assert "WS-ALIAS" in names
        assert "WS-RANGE" in names

    def test_66_renames_target(self):
        result = parse(self.COBOL_66)
        nodes = result.ast.find_all_by_type("RenamesItem")
        alias = next(n for n in nodes if n.name == "WS-ALIAS")
        assert alias.renames_from == "WS-FIRST"
        assert alias.renames_through is None

    def test_66_renames_range(self):
        result = parse(self.COBOL_66)
        nodes = result.ast.find_all_by_type("RenamesItem")
        rng = next(n for n in nodes if n.name == "WS-RANGE")
        assert rng.renames_from == "WS-FIRST"
        assert rng.renames_through == "WS-SECOND"

    def test_66_to_dict(self):
        result = parse(self.COBOL_66)
        nodes = result.ast.find_all_by_type("RenamesItem")
        d = nodes[0].to_dict()
        assert d["node_type"] == "RenamesItem"
        assert "renames_from" in d


class TestOccursDependingOn:
    COBOL_ODO = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TESTODO.
000300 DATA DIVISION.
000400 WORKING-STORAGE SECTION.
000500 01  WS-TABLE-SIZE    PIC 9(3).
000600 01  WS-TABLE.
000700     05  WS-ENTRY     PIC X(10)
000800                      OCCURS 1 TO 50 TIMES
000900                      DEPENDING ON WS-TABLE-SIZE
001000                      INDEXED BY WS-IDX.
001100 PROCEDURE DIVISION.
001200 MAIN-PARA.
001300     STOP RUN.
"""

    def test_variable_occurs_min_max(self):
        result = parse(self.COBOL_ODO)
        items = result.ast.find_all_by_type("DataItem")
        entry = next((i for i in items if getattr(i, "name", "") == "WS-ENTRY"), None)
        assert entry is not None
        assert entry.occurs_clause is not None
        assert entry.occurs_clause.min_times == 1
        assert entry.occurs_clause.max_times == 50

    def test_variable_occurs_depending_on(self):
        result = parse(self.COBOL_ODO)
        items = result.ast.find_all_by_type("DataItem")
        entry = next(i for i in items if getattr(i, "name", "") == "WS-ENTRY")
        assert entry.occurs_clause.depending_on == "WS-TABLE-SIZE"

    def test_variable_occurs_indexed_by(self):
        result = parse(self.COBOL_ODO)
        items = result.ast.find_all_by_type("DataItem")
        entry = next(i for i in items if getattr(i, "name", "") == "WS-ENTRY")
        assert entry.occurs_clause.indexed_by == "WS-IDX"

    def test_fixed_occurs_unchanged(self):
        cobol = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TESTFIX.
000300 DATA DIVISION.
000400 WORKING-STORAGE SECTION.
000500 01  WS-ARRAY.
000600     05  WS-ITEM  PIC 9  OCCURS 10 TIMES.
000700 PROCEDURE DIVISION.
000800 MAIN-PARA.
000900     STOP RUN.
"""
        result = parse(cobol)
        items = result.ast.find_all_by_type("DataItem")
        item = next(i for i in items if getattr(i, "name", "") == "WS-ITEM")
        assert item.occurs_clause.min_times == 10
        assert item.occurs_clause.max_times == 10
        assert item.occurs_clause.depending_on is None
