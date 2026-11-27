"""Cross-reference analyzer: declared entries, undefined symbols, caveats and serialization."""

from lucille.cobol.analysis.xref import (
    KIND_CONDITION_NAME,
    KIND_DATA_ITEM,
    KIND_FILE,
    KIND_PARAGRAPH,
    KIND_SECTION,
    ROLE_CALL_ARGUMENT,
    ROLE_CONDITION,
    ROLE_FILE_OPERATION,
    ROLE_GOTO,
    ROLE_HOST_VARIABLE,
    ROLE_PERFORM,
    ROLE_READ,
    ROLE_REFERENCE,
    ROLE_SUBSCRIPT,
    ROLE_WRITE,
    XREF_ROLES,
    XrefAnalyzer,
    XrefEntry,
    XrefReference,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import ConditionNameItem
from lucille.cobol.models.program import CobolProgram
from lucille.cobol.models.statements.control import PerformStatement
from tests.cobol.unit.analysis.xref._helpers import (
    _analyze_source,
    _data_item,
    _make_program,
    _move,
    _roles,
)

# ---------------------------------------------------------------------------
# Definitions: kinds, levels, sections
# ---------------------------------------------------------------------------


def test_data_item_entry_carries_level_and_section():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEFS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-GRP.
           05  WS-CHILD PIC X(4).
       LINKAGE SECTION.
       01  LK-PARM PIC X(4).
       PROCEDURE DIVISION USING LK-PARM.
       MAIN-PARA.
           MOVE LK-PARM TO WS-CHILD
           STOP RUN.
""")
    child = report.entry_for("WS-CHILD")
    assert child.kind == KIND_DATA_ITEM
    assert child.level == 5
    assert child.section == "WORKING-STORAGE"

    parm = report.entry_for("LK-PARM")
    assert parm.section == "LINKAGE"
    assert parm.level == 1


def test_condition_name_entry_and_set_to_true():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COND88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-FLAG PIC X VALUE 'N'.
           88  WS-DONE VALUE 'Y'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SET WS-DONE TO TRUE
           IF WS-DONE
               DISPLAY 'DONE'
           END-IF
           STOP RUN.
""")
    entry = report.entry_for("WS-DONE")
    assert entry.kind == KIND_CONDITION_NAME
    assert entry.level == 88
    assert entry.section == "WORKING-STORAGE"
    assert {ref.role for ref in entry.references} == {ROLE_WRITE, ROLE_CONDITION}


def test_sections_and_paragraphs_are_both_declared():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECS.
       PROCEDURE DIVISION.
       MAIN-SECTION SECTION.
       MAIN-PARA.
           PERFORM WORK-SECTION
           STOP RUN.
       WORK-SECTION SECTION.
       WORK-PARA.
           CONTINUE.
""")
    assert {e.name for e in report.entries_of_kind(KIND_SECTION)} == {
        "MAIN-SECTION",
        "WORK-SECTION",
    }
    assert {e.name for e in report.entries_of_kind(KIND_PARAGRAPH)} == {
        "MAIN-PARA",
        "WORK-PARA",
    }
    assert _roles(report, "WORK-SECTION") == [ROLE_PERFORM]


def test_entries_sorted_by_kind_then_name():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SORTED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-Z PIC X.
       01  WS-A PIC X.
           88  WS-A-ON VALUE 'Y'.
       PROCEDURE DIVISION.
       Z-PARA.
           MOVE WS-A TO WS-Z.
       A-PARA.
           CONTINUE.
""")
    kinds = [entry.kind for entry in report.entries]
    assert kinds == sorted(
        kinds,
        key=lambda k: [
            "data-item",
            "condition-name",
            "file",
            "paragraph",
            "section",
        ].index(k),
    )
    data_names = [e.name for e in report.entries_of_kind(KIND_DATA_ITEM)]
    assert data_names == sorted(data_names)
    para_names = [e.name for e in report.entries_of_kind(KIND_PARAGRAPH)]
    assert para_names == ["A-PARA", "Z-PARA"]


def test_program_without_divisions_produces_an_empty_report():
    prog = CobolProgram("EMPTY", SourceLocation(1, 1))
    report = XrefAnalyzer().analyze(prog)
    assert report.entries == []
    assert report.undefined == []
    assert report.caveats == []
    assert report.total_references == 0


def test_declared_but_never_referenced_item_has_an_empty_entry():
    prog = _make_program(
        [("MAIN-PARA", [])], data_items=[_data_item("WS-UNUSED", line=5)]
    )
    report = XrefAnalyzer().analyze(prog)
    entry = report.entry_for("WS-UNUSED")
    assert entry.reference_count == 0
    assert entry.is_referenced is False
    assert entry.definition.line == 5


def test_entry_for_is_case_insensitive_and_returns_none_for_unknown():
    prog = _make_program(
        [("MAIN-PARA", [_move("WS-A", "WS-B")])],
        data_items=[_data_item("WS-A"), _data_item("WS-B")],
    )
    report = XrefAnalyzer().analyze(prog)
    assert report.entry_for("ws-a") is report.entry_for("WS-A")
    assert report.entry_for("NOPE") is None


# ---------------------------------------------------------------------------
# Undefined symbols
# ---------------------------------------------------------------------------


def test_parentheses_inside_a_literal_are_no_subscript():
    """NIST CCVS85 writes `MOVE "TEST(S) FAILED" TO ENDER-DESC` in every
    program: the parentheses were split off as a subscript before the
    literal was dropped, so S was reported undeclared."""
    report = _analyze_source("""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  ENDER-DESC PIC X(20).
       01  WS-I       PIC 9.
       PROCEDURE DIVISION.
       P1.
           MOVE "TEST(S) FAILED" TO ENDER-DESC.
           MOVE 'A(WS-I)' TO ENDER-DESC (WS-I:1).
           STOP RUN.
""")
    assert report.undefined == []
    assert report.entry_for("S") is None
    assert "subscript" not in _roles(report, "WS-I")


def test_undefined_data_name_is_reported_not_guessed():
    prog = _make_program(
        [("MAIN-PARA", [_move("WS-A", "WS-MISSING")])],
        data_items=[_data_item("WS-A")],
    )
    report = XrefAnalyzer().analyze(prog)

    assert report.undefined == ["WS-MISSING"]
    entry = report.entry_for("WS-MISSING")
    assert entry.definition is None
    assert entry.kind == KIND_DATA_ITEM
    assert [ref.role for ref in entry.references] == [ROLE_WRITE]
    assert any("inferred from the role" in caveat for caveat in report.caveats)


def test_undefined_paragraph_is_reported_as_a_procedure():
    perform = PerformStatement(SourceLocation(21, 12))
    perform.set_target_paragraph("NO-SUCH-PARA")
    prog = _make_program([("MAIN-PARA", [perform])])
    report = XrefAnalyzer().analyze(prog)

    assert report.undefined == ["NO-SUCH-PARA"]
    assert report.entry_for("NO-SUCH-PARA").kind == KIND_PARAGRAPH


def test_undefined_file_is_reported_as_a_file():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOFILE.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT GHOST-FILE
           STOP RUN.
""")
    assert "GHOST-FILE" in report.undefined
    assert report.entry_for("GHOST-FILE").kind == KIND_FILE


def test_best_effort_extraction_never_invents_an_undefined_symbol():
    """A SEARCH WHEN's raw text may hold keywords/literals -- never undefined."""
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOGUESS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TBL.
           05  WS-ROW OCCURS 5 TIMES INDEXED BY WS-I.
               10  WS-KEY PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           SEARCH WS-ROW
               WHEN WS-KEY (WS-I) = 'ABCD' DISPLAY 'FOUND'
           END-SEARCH
           STOP RUN.
""")
    assert report.undefined == []
    assert _roles(report, "WS-KEY") == [ROLE_CONDITION]
    assert _roles(report, "WS-I") == [ROLE_SUBSCRIPT]


# ---------------------------------------------------------------------------
# Caveats
# ---------------------------------------------------------------------------


def test_search_when_emits_a_best_effort_caveat():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SRCH.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TBL.
           05  WS-ROW OCCURS 5 TIMES INDEXED BY WS-I.
               10  WS-KEY PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           SEARCH WS-ROW
               WHEN WS-KEY (WS-I) = 'ABCD' DISPLAY 'FOUND'
           END-SEARCH
           STOP RUN.
""")
    assert any("SEARCH WHEN" in caveat for caveat in report.caveats)


def test_exec_cics_emits_a_best_effort_caveat_and_a_reference_role():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TEXT PIC X(30).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS SEND TEXT FROM(WS-TEXT) END-EXEC
           STOP RUN.
""")
    assert any("EXEC CICS" in caveat for caveat in report.caveats)
    assert _roles(report, "WS-TEXT") == [ROLE_REFERENCE]


def test_unmapped_statement_type_emits_the_generic_sweep_caveat():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LEGACY.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXHIBIT NAMED WS-A
           STOP RUN.
""")
    assert any("no dedicated role mapping" in caveat for caveat in report.caveats)
    assert _roles(report, "WS-A") == [ROLE_REFERENCE]


def test_intrinsic_function_reference_emits_a_caveat():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FUNC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN  PIC X(10).
       01  WS-OUT PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE FUNCTION UPPER-CASE(WS-IN) TO WS-OUT
           STOP RUN.
""")
    assert any("intrinsic FUNCTION" in caveat for caveat in report.caveats)
    assert ROLE_READ in _roles(report, "WS-IN")
    # The function's own name is not a data item and must not be invented.
    assert "UPPER-CASE" not in report.undefined


def test_statement_without_a_location_falls_back_to_its_paragraph():
    stmt = _move("WS-A", "WS-B")
    stmt.location = SourceLocation(0, 0)
    prog = _make_program(
        [("MAIN-PARA", [stmt])],
        data_items=[_data_item("WS-A"), _data_item("WS-B")],
    )
    report = XrefAnalyzer().analyze(prog)

    assert report.entry_for("WS-A").references[0].location.line == 10
    assert any("no usable statement location" in caveat for caveat in report.caveats)


def test_duplicate_declaration_emits_a_caveat_and_shares_one_entry():
    prog = _make_program(
        [("MAIN-PARA", [_move("WS-DUP", "WS-DUP")])],
        data_items=[_data_item("WS-DUP", line=5), _data_item("WS-DUP", line=6)],
    )
    report = XrefAnalyzer().analyze(prog)

    entries = [e for e in report.entries if e.name == "WS-DUP"]
    assert len(entries) == 1
    assert entries[0].definition.line == 5
    assert any("declared more than once" in caveat for caveat in report.caveats)


def test_caveats_are_deduplicated():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPCAV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN  PIC X(10).
       01  WS-OUT PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE FUNCTION UPPER-CASE(WS-IN) TO WS-OUT
           MOVE FUNCTION LOWER-CASE(WS-IN) TO WS-OUT
           STOP RUN.
""")
    assert len(report.caveats) == len(set(report.caveats))


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def test_reference_to_dict_shape():
    ref = XrefReference(
        location=SourceLocation(12, 4), role=ROLE_WRITE, statement="MoveStatement"
    )
    assert ref.to_dict() == {
        "location": {"line": 12, "column": 4},
        "role": "write",
        "statement": "MoveStatement",
        "context": None,
    }


def test_entry_to_dict_shape():
    entry = XrefEntry(
        name="WS-A",
        kind=KIND_DATA_ITEM,
        definition=SourceLocation(5, 8),
        references=[
            XrefReference(SourceLocation(20, 12), ROLE_READ, "MoveStatement", "MAIN")
        ],
        level=1,
        section="WORKING-STORAGE",
    )
    payload = entry.to_dict()
    assert payload["name"] == "WS-A"
    assert payload["kind"] == "data-item"
    assert payload["definition"] == {"line": 5, "column": 8}
    assert payload["level"] == 1
    assert payload["section"] == "WORKING-STORAGE"
    assert payload["reference_count"] == 1
    assert payload["references"][0]["role"] == "read"
    assert payload["references"][0]["context"] == "MAIN"


def test_entry_to_dict_serializes_a_missing_definition_as_none():
    entry = XrefEntry(name="WS-X", kind=KIND_DATA_ITEM, definition=None)
    assert entry.to_dict()["definition"] is None


def test_report_to_dict_shape():
    prog = _make_program(
        [("MAIN-PARA", [_move("WS-A", "WS-MISSING")])],
        data_items=[_data_item("WS-A"), _data_item("WS-UNUSED")],
    )
    payload = XrefAnalyzer().analyze(prog).to_dict()

    assert set(payload) == {
        "entries",
        "undefined",
        "caveats",
        "duplicate_declarations",
        "summary",
    }
    assert payload["undefined"] == ["WS-MISSING"]
    summary = payload["summary"]
    assert summary["total_symbols"] == 4  # WS-A, WS-UNUSED, MAIN-PARA, WS-MISSING
    assert summary["defined_symbols"] == 3
    assert summary["referenced_symbols"] == 1
    assert summary["unreferenced_symbols"] == 2
    assert summary["undefined_symbols"] == 1
    assert summary["total_references"] == 2
    assert isinstance(payload["entries"], list)
    assert payload["entries"][0]["name"] == "WS-A"


def test_report_is_json_serializable():
    import json

    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. JSONP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC X.
       01  WS-B PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-A TO WS-B
           STOP RUN.
""")
    text = json.dumps(report.to_dict())
    assert '"role": "write"' in text


def test_every_emitted_role_is_in_the_published_vocabulary():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALLROLES.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-IDX  PIC 9(4).
       01  WS-NAME PIC X(10).
       01  WS-TBL.
           05  WS-ENTRY OCCURS 3 TIMES PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           MOVE WS-ENTRY (WS-IDX) TO WS-NAME
           IF WS-IDX > 1
               PERFORM WORK-PARA
           END-IF
           EXEC SQL SELECT 1 INTO :WS-IDX FROM T END-EXEC
           CALL 'SUB' USING WS-NAME
           CLOSE IN-FILE
           GO TO END-PARA.
       WORK-PARA.
           DISPLAY WS-NAME.
       END-PARA.
           STOP RUN.
""")
    emitted = {ref.role for entry in report.entries for ref in entry.references}
    assert emitted <= XREF_ROLES
    assert {
        ROLE_READ,
        ROLE_WRITE,
        ROLE_CONDITION,
        ROLE_SUBSCRIPT,
        ROLE_PERFORM,
        ROLE_GOTO,
        ROLE_CALL_ARGUMENT,
        ROLE_HOST_VARIABLE,
        ROLE_FILE_OPERATION,
    } <= emitted


def test_analyzer_is_reusable_across_programs():
    analyzer = XrefAnalyzer()
    first = analyzer.analyze(
        _make_program(
            [("MAIN-PARA", [_move("WS-A", "WS-B")])],
            data_items=[_data_item("WS-A"), _data_item("WS-B")],
        )
    )
    second = analyzer.analyze(
        _make_program(
            [("OTHER-PARA", [_move("WS-C", "WS-D")])],
            data_items=[_data_item("WS-C"), _data_item("WS-D")],
        )
    )
    assert {e.name for e in second.entries} == {"WS-C", "WS-D", "OTHER-PARA"}
    assert {e.name for e in first.entries} == {"WS-A", "WS-B", "MAIN-PARA"}


def test_nested_statements_are_cross_referenced_with_their_paragraph():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NESTED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(4).
       01  WS-B PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A > 0
               MOVE WS-A TO WS-B
           ELSE
               MOVE 0 TO WS-B
           END-IF
           STOP RUN.
""")
    contexts = {ref.context for ref in report.entry_for("WS-B").references}
    assert contexts == {"MAIN-PARA"}
    assert _roles(report, "WS-B") == [ROLE_WRITE, ROLE_WRITE]


def test_references_are_sorted_by_source_position():
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDERED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(4).
       01  WS-B PIC 9(4).
       PROCEDURE DIVISION.
       LAST-PARA.
           DISPLAY WS-A
           MOVE WS-A TO WS-B
           ADD 1 TO WS-A
           STOP RUN.
""")
    lines = [ref.location.line for ref in report.entry_for("WS-A").references]
    assert lines == sorted(lines)


def test_condition_name_declaration_from_a_hand_built_ast():
    item = _data_item("WS-FLAG", line=5)
    condition = ConditionNameItem("WS-DONE", SourceLocation(6, 12))
    condition.add_value("'Y'")
    item.add_child(condition)

    prog = _make_program([("MAIN-PARA", [])], data_items=[item])
    report = XrefAnalyzer().analyze(prog)

    entry = report.entry_for("WS-DONE")
    assert entry.kind == KIND_CONDITION_NAME
    assert entry.level == 88
    assert entry.definition.line == 6
    assert entry.is_referenced is False
