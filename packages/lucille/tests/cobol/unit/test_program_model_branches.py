"""Tests targeting uncovered branches in models/program.py.

Covers branch coverage gaps (45 missing branches) in:
- get_all_statements: nested statement attributes traversal (lines 366-394)
- to_dict: SerializationConfig options (lines 651-668)
- to_json: config_or_indent overloads (lines 670-679)
- validate: missing divisions, division order (lines 550-600)
- _calculate_statistics: node type checks (lines 619-636)
- CobolSection.get_paragraph_by_name (lines 45-53)
- CobolDivision sections/paragraphs management
- has_sql, has_ims: False paths (lines 423-445)
"""

import json

from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.plugins.options import SerializationConfig
from tests.cobol._builders import FAIL_FAST, parse


def _make_minimal_program():
    """Create a minimal program with all divisions."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TEST-PROG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X(10).\n"
        "       01 WS-B PIC 9(4) VALUE 0.\n"
        "       01 WS-C PIC 9(4) VALUE 100.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-LOGIC.\n"
        "           MOVE WS-A TO WS-B.\n"
        "           DISPLAY WS-C.\n"
        "           STOP RUN.\n"
    )
    return parse(src, recovery=FAIL_FAST)


class TestGetAllStatements:
    """Tests for get_all_statements traversal (lines 321-396)."""

    def test_get_all_statements_basic(self):
        """get_all_statements returns all statements."""
        result = _make_minimal_program()
        stmts = result.ast.get_all_statements()
        types = [s.statement_type for s in stmts]
        assert "MOVE" in types
        assert "DISPLAY" in types

    def test_get_all_statements_with_nested_if(self):
        """get_all_statements traverses nested IF/ELSE branches."""
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST-IF.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-X PIC 9(4) VALUE 5.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-LOGIC.\n"
            "           IF WS-X > 3\n"
            "               DISPLAY 'BIG'\n"
            "           ELSE\n"
            "               DISPLAY 'SMALL'\n"
            "           END-IF.\n"
            "           STOP RUN.\n"
        )
        result = parse(src, recovery=FAIL_FAST)
        stmts = result.ast.get_all_statements()
        types = [s.statement_type for s in stmts]
        assert "IF" in types
        assert types.count("DISPLAY") >= 2

    def test_find_statements_by_type(self):
        """find_statements filters by type."""
        result = _make_minimal_program()
        move_stmts = result.ast.find_statements(stmt_type="MOVE")
        assert all(s.statement_type == "MOVE" for s in move_stmts)

    def test_find_statements_all(self):
        """find_statements with no type returns all."""
        result = _make_minimal_program()
        all_stmts = result.ast.find_statements()
        assert len(all_stmts) == len(result.ast.get_all_statements())


class TestHasSqlCicsIms:
    """Tests for has_sql, has_ims returning False (lines 423-445)."""

    def test_has_sql_false(self):
        result = _make_minimal_program()
        assert result.ast.has_sql() is False

    def test_has_ims_false(self):
        result = _make_minimal_program()
        assert result.ast.has_ims() is False

    def test_uses_ims_interface_false(self):
        result = _make_minimal_program()
        assert result.ast.uses_ims_interface() is False

    def test_get_sql_statements_empty(self):
        result = _make_minimal_program()
        assert result.ast.get_sql_statements() == []

    def test_get_cics_statements_empty(self):
        result = _make_minimal_program()
        assert result.ast.get_cics_statements() == []

    def test_get_ims_statements_empty(self):
        result = _make_minimal_program()
        assert result.ast.get_ims_statements() == []

    def test_get_ims_interface_calls_empty(self):
        result = _make_minimal_program()
        assert result.ast.get_ims_interface_calls() == []


class TestValidate:
    """Tests for validate method branch coverage (lines 550-600)."""

    def test_validate_complete_program(self):
        """Program with all divisions validates without errors."""
        result = _make_minimal_program()
        validation = result.ast.validate()
        assert len(validation.errors) == 0

    def test_validate_missing_identification(self):
        """Program without IDENTIFICATION reports error."""
        program = CobolProgram("", SourceLocation(1, 1))
        validation = program.validate()
        assert any("IDENTIFICATION" in e for e in validation.errors)

    def test_validate_missing_program_id(self):
        """Program with IDENTIFICATION but no PROGRAM-ID reports error."""
        program = CobolProgram("", SourceLocation(1, 1))
        id_div = CobolDivision("IDENTIFICATION", SourceLocation(1, 1))
        program.add_division(id_div)
        validation = program.validate()
        assert any("PROGRAM-ID" in e for e in validation.errors)

    def test_validate_empty_procedure(self):
        """Empty PROCEDURE DIVISION warns."""
        program = CobolProgram("TEST", SourceLocation(1, 1))
        id_div = CobolDivision("IDENTIFICATION", SourceLocation(1, 1))
        proc_div = CobolDivision("PROCEDURE", SourceLocation(2, 1))
        program.add_division(id_div)
        program.add_division(proc_div)
        validation = program.validate()
        assert any("empty" in w.lower() for w in validation.warnings)

    def test_validate_empty_data_division(self):
        """Empty DATA DIVISION warns about no sections."""
        program = CobolProgram("TEST", SourceLocation(1, 1))
        id_div = CobolDivision("IDENTIFICATION", SourceLocation(1, 1))
        data_div = CobolDivision("DATA", SourceLocation(2, 1))
        program.add_division(id_div)
        program.add_division(data_div)
        validation = program.validate()
        assert any("no sections" in w.lower() for w in validation.warnings)


class TestToDictToJson:
    """Tests for to_dict/to_json with SerializationConfig (lines 638-679)."""

    def test_to_dict_default_config(self):
        """to_dict with default config."""
        result = _make_minimal_program()
        d = result.ast.to_dict()
        assert "program_name" in d
        assert "divisions" in d

    def test_to_dict_with_source_locations(self):
        """to_dict with include_source_locations=True."""
        result = _make_minimal_program()
        config = SerializationConfig(include_source_locations=True)
        d = result.ast.to_dict(config)
        assert "location" in d

    def test_to_dict_with_metadata(self):
        """to_dict with include_metadata=True."""
        result = _make_minimal_program()
        config = SerializationConfig(include_metadata=True)
        d = result.ast.to_dict(config)
        assert "metadata" in d
        assert "statistics" in d["metadata"]

    def test_to_dict_with_all_options(self):
        """to_dict with both source locations and metadata."""
        result = _make_minimal_program()
        config = SerializationConfig(
            include_source_locations=True, include_metadata=True
        )
        d = result.ast.to_dict(config)
        assert "location" in d
        assert "metadata" in d
        assert d["metadata"].get("source_locations") is True

    def test_to_json_with_int_indent(self):
        """to_json with integer indent."""
        result = _make_minimal_program()
        j = result.ast.to_json(4)
        data = json.loads(j)
        assert "program_name" in data

    def test_to_json_with_config(self):
        """to_json with SerializationConfig."""
        result = _make_minimal_program()
        config = SerializationConfig(include_metadata=True)
        j = result.ast.to_json(config)
        data = json.loads(j)
        assert "metadata" in data

    def test_to_json_default(self):
        """to_json with no arguments."""
        result = _make_minimal_program()
        j = result.ast.to_json()
        data = json.loads(j)
        assert "program_name" in data


class TestGetStatistics:
    """Tests for get_statistics / _calculate_statistics (lines 602-636)."""

    def test_get_statistics(self):
        """get_statistics returns calculated stats."""
        result = _make_minimal_program()
        stats = result.ast.get_statistics()
        assert stats["division_count"] >= 2
        assert stats["statement_count"] >= 2
        assert stats["data_item_count"] >= 3

    def test_get_statistics_cached(self):
        """get_statistics returns same dict on second call."""
        result = _make_minimal_program()
        stats1 = result.ast.get_statistics()
        stats2 = result.ast.get_statistics()
        assert stats1 is stats2


class TestCobolSectionEdgeCases:
    """Tests for CobolSection methods."""

    def test_get_paragraph_by_name_found(self):
        """get_paragraph_by_name returns matching paragraph."""
        section = CobolSection("TEST-SECTION", SourceLocation(1, 1))
        para = CobolParagraph("TARGET-PARA", SourceLocation(2, 1))
        section.add_paragraph(para)
        assert section.get_paragraph_by_name("TARGET-PARA") is para

    def test_get_paragraph_by_name_not_found(self):
        """get_paragraph_by_name returns None when not found."""
        section = CobolSection("TEST-SECTION", SourceLocation(1, 1))
        para = CobolParagraph("OTHER-PARA", SourceLocation(2, 1))
        section.add_paragraph(para)
        assert section.get_paragraph_by_name("MISSING") is None

    def test_section_to_dict(self):
        """CobolSection.to_dict returns expected structure."""
        section = CobolSection("MY-SECTION", SourceLocation(1, 1))
        d = section.to_dict()
        assert d["section_name"] == "MY-SECTION"
        assert d["node_type"] == "Section"


class TestGetProcedures:
    """Tests for get_procedures (lines 494-512)."""

    def test_get_procedures_with_sections_and_paragraphs(self):
        """Program with sections containing paragraphs."""
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TEST-PROCS.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-SECTION SECTION.\n"
            "       PARA-1.\n"
            "           DISPLAY 'HELLO'.\n"
            "       PARA-2.\n"
            "           STOP RUN.\n"
        )
        result = parse(src, recovery=FAIL_FAST)
        procs = result.ast.get_procedures()
        assert len(procs) >= 2
