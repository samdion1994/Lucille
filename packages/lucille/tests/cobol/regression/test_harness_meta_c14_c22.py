"""Line-break and separator findings from parser-harness (2026-11-16):
META-C14..C22. Each was found by a meaning-preserving rewrite (one word per
line, separator commas, literal continuation) that changed the parse."""

from tests.cobol._builders import parse


def _parse(source: str):
    result = parse(source)
    assert result.ast is not None
    assert result.errors == []
    assert result.warnings == [] or all("program units" in w for w in result.warnings)
    return result.ast.to_dict()


def _ws(tree):
    return tree["divisions"]["DATA"]["sections"]["WORKING-STORAGE"]["data_items"]


def _stmts(tree, paragraph=0):
    return tree["divisions"]["PROCEDURE"]["paragraphs"][paragraph]["statements"]


def test_meta_c14_level_88_value_all_on_the_next_line():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. ALLNEXT.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-CODE PIC X(4).\n"
        "           88 CODE-BAC VALUE ALL\n"
        "               'BAC'.\n"
        "           88 CODE-BLANK VALUE ALL\n"
        "               SPACES.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    items = _ws(tree)
    assert items[0]["condition_names"][0]["values"] == ['ALL "BAC"']
    assert items[0]["condition_names"][1]["values"] == ["ALL SPACES"]


def test_meta_c15_external_as_name_on_the_next_line():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. EXTAS.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 PRG-VAR PIC X(5) EXTERNAL AS\n"
        "           'WRK-VAR'.\n"
        "       01 NEXT-VAR PIC X(3).\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    items = _ws(tree)
    assert [i["name"] for i in items] == ["PRG-VAR", "NEXT-VAR"]
    assert items[0]["is_external"] is True


def test_meta_c16_occurs_count_then_value_on_the_next_line():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OCCNEXT.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 TBL.\n"
        "           05 TBL-ENTRY PIC 9 OCCURS\n"
        "               3 VALUE 0.\n"
        "       01 LINE-REC.\n"
        "           05 LINE-CHAR OCCURS 1 TO\n"
        "               80,\n"
        "               PIC X.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    tbl, rec = _ws(tree)
    assert len(tbl["children"]) == 1
    assert tbl["children"][0]["occurs_clause"]["max_times"] == 3
    assert tbl["children"][0]["value_clause"] == "0"
    assert tbl["calculated_size"] == 3
    assert rec["children"][0]["occurs_clause"]["max_times"] == 80
    assert rec["calculated_size"] == 80


def test_meta_c17_stop_run_returning_on_the_next_line():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. STOPRET.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 RET PIC 9 VALUE 4.\n"
        "       PROCEDURE DIVISION.\n"
        "           IF RET = 4\n"
        "               STOP RUN RETURNING\n"
        "                   RET\n"
        "           END-IF\n"
        "           DISPLAY 'NOT STOPPED'.\n"
        "           STOP RUN.\n"
    )
    stmt = _stmts(tree)[0]
    assert [s["returning"] for s in stmt["then_statements"]] == ["RET"]


def test_meta_c18_perform_times_after_a_separator_comma():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PERFCOMMA.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 N PIC 9 VALUE 0.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-1.\n"
        "           PERFORM ADD-ONE, 3 TIMES.\n"
        "           DISPLAY N.\n"
        "           STOP RUN.\n"
        "       ADD-ONE.\n"
        "           ADD 1 TO N.\n"
    )
    stmt = _stmts(tree)[0]
    assert stmt["perform_type"] == "TIMES"
    assert stmt["times_count"] == 3
    assert stmt["target_paragraph"] == "ADD-ONE"


def test_meta_c19_end_program_name_on_the_next_line_before_process():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. FIRST-PGM.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
        "       END PROGRAM\n"
        "           FIRST-PGM.\n"
        "       PROCESS OPT\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SECOND-PGM.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
        "       END PROGRAM SECOND-PGM.\n"
    )
    assert tree["program_name"] == "FIRST-PGM"
    assert [p["program_name"] for p in tree["contained_programs"]] == ["SECOND-PGM"]


def test_meta_c20_call_function_arguments_on_the_next_line():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLFN.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-CMD PIC X(20) VALUE 'ls'.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'SYSTEM' USING FUNCTION TRIM\n"
        "                (WS-CMD)\n"
        "           STOP RUN.\n"
    )
    stmt = _stmts(tree)[0]
    assert [p["name"] for p in stmt["using_parameters"]] == ["FUNCTION TRIM(WS-CMD)"]


def test_meta_c21_display_item_broken_inside_parentheses():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DISPFN.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(10) VALUE 'ABC'.\n"
        "       PROCEDURE DIVISION.\n"
        "           DISPLAY 'LEN ' FUNCTION LENGTH (WS-A)\n"
        "                   ' PART ' FUNCTION UPPER-CASE (WS-A\n"
        "                   (1:2))\n"
        "           STOP RUN.\n"
    )
    stmt = _stmts(tree)[0]
    assert stmt["display_items"] == [
        '"LEN "',
        "FUNCTION LENGTH(WS-A)",
        '" PART "',
        "FUNCTION UPPER-CASE(WS-A(1:2))",
    ]


def test_meta_c22_next_group_next_page_over_two_lines():
    tree = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. RWNEXT.\n"
        "       DATA DIVISION.\n"
        "       REPORT SECTION.\n"
        "       RD SALES-REPORT.\n"
        "       01 REGION-FOOT TYPE CONTROL FOOTING REGION NEXT GROUP NEXT\n"
        "           PAGE.\n"
        "           05 COLUMN 1 PIC X(5) VALUE 'TOTAL'.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    item = tree["divisions"]["DATA"]["sections"]["REPORT"]["data_items"][0]
    assert item["metadata"]["report_clauses"]["next_group"] == "NEXT PAGE"
