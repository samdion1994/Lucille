"""Analyzer bugs the open-source corpus run turned up (2026-11-11)."""

from __future__ import annotations

from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.program_flow.analyzer import ProgramFlowAnalyzer
from lucille.cobol.analysis.redundancy import RedundancyAnalyzer
from lucille.cobol.analysis.unused_variables import UnusedVariableAnalyzer
from lucille.cobol.analysis.value_tracker import DynamicCallAnalyzer
from lucille.cobol.layout.copybook import parse_copybook_records
from lucille.cobol.layout.fields import (
    _MAX_EXPANDED_OCCURRENCES,
    flatten_record,
    occurs_expansion_caveats,
)
from lucille.cobol.models import CobolProgram
from tests.cobol._builders import FAIL_FAST, parse


def _ast(source: str) -> CobolProgram:
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None and not result.errors, result.errors
    return result.ast


DYNAMIC_CALL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DYN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8) VALUE 'SUBA'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-PGM
           PERFORM CALL-PARA
           STOP RUN.
       CALL-PARA.
           MOVE 'SUBB' TO WS-PGM
           EXEC CICS XCTL PROGRAM(WS-PGM) END-EXEC
           DISPLAY 'DONE'.
       OTHER-PARA.
           MOVE 'SUBB' TO WS-PGM
           EXEC CICS XCTL PROGRAM(WS-PGM) END-EXEC
           DISPLAY 'DONE'.
"""


def test_clone_digests_ignore_xctl_target_annotations() -> None:
    fresh = RedundancyAnalyzer().analyze(_ast(DYNAMIC_CALL)).to_dict()
    annotated = _ast(DYNAMIC_CALL)
    DynamicCallAnalyzer().analyze(annotated)
    calls = annotated.find_all_by_type("ExecCicsStatement")
    assert all(call.get_metadata("possible_values_incomplete") for call in calls)
    assert RedundancyAnalyzer().analyze(annotated).to_dict() == fresh


VARYING_WITHOUT_BY = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. V.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 K PIC 99.
       01 J PIC 99.
       PROCEDURE DIVISION.
           PERFORM VARYING K FROM 1 UNTIL K > 5
               AFTER J FROM 1 UNTIL J > 2
               DISPLAY 'X'
           END-PERFORM
           STOP RUN.
"""


def test_perform_varying_without_by_implies_by_one() -> None:
    result = parse(VARYING_WITHOUT_BY, recovery=FAIL_FAST)
    assert result.ast is not None and not result.errors and not result.warnings
    (perform,) = result.ast.find_all_by_type("PerformStatement")
    data = perform.to_dict()
    assert data["varying_clause"]["by_value"] == "1"
    assert data["after_clauses"][0]["by_value"] == "1"
    assert data["varying_clause"]["by_implied"] is True
    assert data["after_clauses"][0]["by_implied"] is True
    unused = UnusedVariableAnalyzer().analyze(result.ast).to_dict()
    assert not unused["unused_variables"]


def test_perform_varying_with_by_is_not_marked_implied() -> None:
    ast = _ast(VARYING_WITHOUT_BY.replace("FROM 1 UNTIL K", "FROM 1 BY 2 UNTIL K"))
    data = ast.find_all_by_type("PerformStatement")[0].to_dict()
    assert data["varying_clause"]["by_value"] == "2"
    assert "by_implied" not in data["varying_clause"]
    # Only the AFTER phrase omitted BY, and only it says so.
    assert data["after_clauses"][0]["by_implied"] is True


QUALIFIED_ALTER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. A.
       PROCEDURE DIVISION.
       S1 SECTION.
       P-MAIN.
           ALTER P-A IN S1 TO PROCEED TO P-X OF S2.
           PERFORM P-A.
           STOP RUN.
       P-A.
           GO TO P-X.
       P-X.
           DISPLAY 'S1'
           STOP RUN.
       S2 SECTION.
       P-X.
           DISPLAY 'S2'.
"""


def test_alter_keeps_section_qualifiers() -> None:
    (alter,) = _ast(QUALIFIED_ALTER).find_all_by_type("AlterStatement")
    assert alter.alterations == [
        {
            "from_paragraph": "P-A",
            "to_paragraph": "P-X",
            "from_qualifier": "S1",
            "to_qualifier": "S2",
        }
    ]


def test_unqualified_alter_has_no_qualifier_keys() -> None:
    source = QUALIFIED_ALTER.replace(" IN S1", "").replace(" OF S2", "")
    (alter,) = _ast(source).find_all_by_type("AlterStatement")
    assert alter.alterations == [{"from_paragraph": "P-A", "to_paragraph": "P-X"}]


def test_qualified_alter_target_is_live_in_its_own_section() -> None:
    dead = DeadCodeAnalyzer().analyze(_ast(QUALIFIED_ALTER)).to_dict()["dead_code"]
    assert not [d for d in dead if d["name"] == "P-X"]


def test_qualified_alter_edge_points_at_the_named_section() -> None:
    flow = ProgramFlowAnalyzer().analyze(_ast(QUALIFIED_ALTER)).to_dict()
    alter_targets = {
        edge["target"] for edge in flow["edges"] if edge["type"] == "ALTER"
    }
    assert alter_targets
    assert alter_targets == {"P-X OF S2"}


NESTED_TABLES = """\
       01 REC.
          05 OUTER OCCURS 10.
             10 INNER OCCURS 2200.
{fields}
"""


def test_occurs_budget_counts_every_field_of_a_table() -> None:
    fields = "\n".join(f"                15 F{i} PIC X." for i in range(47))
    record = parse_copybook_records(NESTED_TABLES.format(fields=fields))[0]
    specs = flatten_record(record)
    assert len(specs) <= _MAX_EXPANDED_OCCURRENCES
    caveats = occurs_expansion_caveats(record)
    assert caveats and "fields across nested tables" in caveats[0]


def test_occurs_budget_leaves_small_tables_whole() -> None:
    fields = "\n".join(f"                15 F{i} PIC X." for i in range(3))
    copybook = NESTED_TABLES.format(fields=fields).replace("2200", "20")
    record = parse_copybook_records(copybook)[0]
    assert len(flatten_record(record)) == 10 * 20 * 3
    assert occurs_expansion_caveats(record) == []


def test_a_single_level_table_is_not_weighted_by_its_fields() -> None:
    """4,000 occurrences of 30 fields is 120,000 FieldSpecs, over the
    nested-table budget, but an outermost table answers only to the
    per-table cap: the record image keeps the length data-items reports."""
    fields = "\n".join(f"          10 F{i} PIC X(2)." for i in range(30))
    record = parse_copybook_records(
        "01 REC.\n   05 HDR PIC X(4).\n   05 T OCCURS 4000.\n"
        + fields
        + "\n   05 TRL PIC X(4).\n"
    )[0]
    specs = flatten_record(record)
    assert len(specs) == 4000 * 30 + 2
    assert sum(spec.storage_size for spec in specs) == 4 + 4000 * 60 + 4
    assert occurs_expansion_caveats(record) == []
