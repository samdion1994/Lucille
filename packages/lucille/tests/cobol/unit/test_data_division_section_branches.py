"""DATA DIVISION section scanning: the branches the other tests leave open.

Each case is a real DATA DIVISION parsed through ``CobolParser`` and checked
on the sections and items that come out: unit boundaries (a header-less
PROGRAM-ID, ``END`` / ``PROGRAM`` split over two lines), section headers
without ``SECTION`` or a period, FD / RD entries without a name, report
groups before any RD, group USAGE over an edited picture, and the SCREEN
SECTION skipper's stops. A few division-level paths the lexer cannot
produce (a composite ``PROCEDURE DIVISION`` token, non-dict section
content) are driven directly.
"""

from lucille.cobol import CobolParser, ErrorRecoveryMode

HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. D1.
       DATA DIVISION.
"""
PROC = """\
       PROCEDURE DIVISION.
           STOP RUN.
"""
SCREEN = """\
       SCREEN SECTION.
       01 S1.
          05 F1 PIC X USING WS-A.
"""


def _parse(source: str):
    parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
    result = parser.parse(source, "d.cbl")
    assert result.ast is not None
    assert result.errors == []
    return result


def _sections(program) -> dict[str, object]:
    return {s.section_name: s for s in program.data_division.sections}


def _names(section) -> list[str]:
    return [c.name for c in section.children]


def _screen_warning_only(result) -> None:
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("SCREEN SECTION at line 4")


class TestUnitBoundaries:
    def test_headerless_program_id_ends_the_data_division(self):
        result = _parse(
            HEAD + "       WORKING-STORAGE SECTION.\n       01 A PIC X.\n"
            "       PROGRAM-ID. D2.\n       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n       01 B PIC X.\n" + PROC
        )
        assert _names(_sections(result.ast)["WORKING-STORAGE"]) == ["A"]
        (d2,) = result.ast.contained_programs
        assert _names(_sections(d2)["WORKING-STORAGE"]) == ["B"]

    def test_end_program_split_over_two_lines(self):
        result = _parse(
            HEAD + "       WORKING-STORAGE SECTION.\n       01 A PIC X.\n"
            "       END\n           PROGRAM D1.\n"
        )
        assert result.warnings == []
        assert _names(_sections(result.ast)["WORKING-STORAGE"]) == ["A"]


class TestSectionHeaders:
    def test_header_without_the_section_keyword(self):
        result = _parse(HEAD + "       WORKING-STORAGE.\n       01 A PIC X.\n" + PROC)
        assert _names(_sections(result.ast)["WORKING-STORAGE"]) == ["A"]

    def test_header_without_its_period(self):
        result = _parse(
            HEAD + "       WORKING-STORAGE SECTION\n       01 A PIC X.\n" + PROC
        )
        assert _names(_sections(result.ast)["WORKING-STORAGE"]) == ["A"]

    def test_section_word_without_section_inside_a_section(self):
        result = _parse(
            HEAD + "       WORKING-STORAGE SECTION.\n       01 A PIC X.\n"
            "       LINKAGE.\n       01 B PIC X.\n" + PROC
        )
        sections = _sections(result.ast)
        assert _names(sections["WORKING-STORAGE"]) == ["A"]
        assert _names(sections["LINKAGE"]) == ["B"]


class TestFileAndReportEntries:
    def test_fd_without_a_file_name(self):
        result = _parse(
            HEAD + "       FILE SECTION.\n       FD.\n       01 R PIC X.\n" + PROC
        )
        (record,) = _sections(result.ast)["FILE"].children
        assert record.name == "R"
        assert "fd_file_name" not in record.metadata

    def test_rd_without_a_report_name(self):
        result = _parse(
            HEAD
            + "       REPORT SECTION.\n       RD.\n       01 R TYPE DETAIL.\n"
            + PROC
        )
        (group,) = _sections(result.ast)["REPORT"].children
        assert "rd_report_name" not in group.metadata
        assert "rd_clauses" in group.metadata

    def test_report_group_before_any_rd(self):
        result = _parse(
            HEAD + "       REPORT SECTION.\n       01 R TYPE DETAIL.\n" + PROC
        )
        (group,) = _sections(result.ast)["REPORT"].children
        assert "rd_report_name" not in group.metadata
        assert group.metadata["rd_clauses"] == {}


class TestGroupUsage:
    def test_comp3_group_skips_an_edited_numeric_child(self):
        result = _parse(
            HEAD + "       WORKING-STORAGE SECTION.\n       01 G COMP-3.\n"
            "          05 A PIC Z9.\n          05 B PIC S9(3).\n" + PROC
        )
        (group,) = _sections(result.ast)["WORKING-STORAGE"].children
        assert [(c.name, c.usage) for c in group.children] == [
            ("A", "DISPLAY"),
            ("B", "COMP-3"),
        ]

    def test_group_usage_with_its_own_usage_clause(self):
        result = _parse(
            HEAD + "       WORKING-STORAGE SECTION.\n"
            "       01 G GROUP-USAGE NATIONAL USAGE NATIONAL.\n"
            "          05 A PIC N.\n" + PROC
        )
        (group,) = _sections(result.ast)["WORKING-STORAGE"].children
        assert group.usage == "NATIONAL"
        assert [(c.name, c.usage) for c in group.children] == [("A", "NATIONAL")]


class TestScreenSection:
    def _screen(self, result):
        return _sections(result.ast)["SCREEN"].metadata

    def test_header_without_its_period(self):
        result = _parse(HEAD + SCREEN.replace("SECTION.", "SECTION", 1) + PROC)
        _screen_warning_only(result)
        assert [i["name"] for i in self._screen(result)["screen_items"]] == [
            "S1",
            "F1",
        ]

    def test_next_section_ends_it(self):
        result = _parse(
            HEAD + SCREEN + "       LINKAGE SECTION.\n       01 L PIC X.\n" + PROC
        )
        _screen_warning_only(result)
        assert _names(_sections(result.ast)["LINKAGE"]) == ["L"]
        refs = self._screen(result)["screen_references"]
        assert [r["text"] for r in refs] == ["WS-A"]

    def test_literal_spelled_procedure_does_not_end_it(self):
        result = _parse(
            HEAD + "       SCREEN SECTION.\n       01 S1.\n"
            "          05 F1 VALUE 'PROCEDURE'.\n" + PROC
        )
        _screen_warning_only(result)
        assert [i["name"] for i in self._screen(result)["screen_items"]] == [
            "S1",
            "F1",
        ]

    def test_end_program_ends_it(self):
        result = _parse(HEAD + SCREEN + "       END PROGRAM D1.\n")
        _screen_warning_only(result)
        assert [r["text"] for r in self._screen(result)["screen_references"]] == [
            "WS-A"
        ]

    def test_operand_still_open_at_the_end(self):
        result = _parse(HEAD + SCREEN.replace("WS-A.", "WS-A", 1) + PROC)
        _screen_warning_only(result)
        assert [r["text"] for r in self._screen(result)["screen_references"]] == [
            "WS-A"
        ]


def test_level_88_before_any_item_is_reported():
    result = _parse(
        HEAD + "       WORKING-STORAGE SECTION.\n       88 FLAG VALUE 1.\n"
        "       01 A PIC X.\n" + PROC
    )
    assert result.warnings == [
        "Level-88 condition-name 'FLAG' at line 5 has no data item before it; "
        "it is not in the AST"
    ]
    assert _names(_sections(result.ast)["WORKING-STORAGE"]) == ["A"]


def test_level_88_under_an_item_is_not_reported():
    result = _parse(
        HEAD + "       WORKING-STORAGE SECTION.\n       01 A PIC X.\n"
        "          88 FLAG VALUE 'Y'.\n" + PROC
    )
    assert result.warnings == []
    (item,) = _sections(result.ast)["WORKING-STORAGE"].children
    conditions = [c for c in item.children if type(c).__name__ == "ConditionNameItem"]
    assert [c.name for c in conditions] == ["FLAG"]


class TestDrivenDirectly:
    def test_composite_division_token_stops_the_division(self):
        from lucille.cobol.frontend.token_stream import TokenStream
        from lucille.cobol.lexer import Token, TokenType
        from lucille.cobol.models.ast_base import SourceLocation
        from lucille.cobol.parsers.divisions.data import DataDivisionParser

        stream = TokenStream(
            [
                Token(TokenType.IDENTIFIER, value, SourceLocation(1, 8))
                for value in ("PROCEDURE DIVISION", "WORKING-STORAGE")
            ]
        )
        assert DataDivisionParser().parse_division(stream) == {}
        assert stream.peek().value == "PROCEDURE DIVISION"

    def test_section_content_that_is_not_a_dict(self):
        from lucille.cobol.models.ast_base import SourceLocation
        from lucille.cobol.parsers.divisions.data import DataDivisionParser

        node = DataDivisionParser()._create_ast_node(
            None, {"working_storage": "odd"}, SourceLocation(1, 1)
        )
        assert [(s.section_name, s.children) for s in node.sections] == [
            ("WORKING-STORAGE", [])
        ]

    def test_skipping_a_section_with_no_host_and_nothing_after_it(self):
        from lucille.cobol.frontend.token_stream import TokenStream
        from lucille.cobol.lexer import Token, TokenType
        from lucille.cobol.models.ast_base import SourceLocation
        from lucille.cobol.parsers.divisions.data import DataDivisionParser

        parser = DataDivisionParser()
        parser.host = None
        stream = TokenStream(
            [Token(TokenType.IDENTIFIER, "SCREEN", SourceLocation(4, 8))]
        )
        result = parser._skip_section(stream, "SCREEN")
        assert stream.is_empty()
        assert result["type"] == "screen"
        assert result["data_items"] == []
        assert "screen_items" not in result
