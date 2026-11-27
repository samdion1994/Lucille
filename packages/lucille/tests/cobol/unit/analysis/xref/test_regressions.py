"""Cross-reference analyzer: review follow-ups and bug-hunt regressions."""

from pathlib import Path

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.unused_variables import (
    UnusedVariableAnalyzer,
    inherited_data_records,
)
from lucille.cobol.analysis.xref import (
    KIND_ALPHABET_NAME,
    KIND_CLASS_NAME,
    KIND_CONDITION_NAME,
    KIND_DATA_ITEM,
    KIND_FILE,
    KIND_MNEMONIC_NAME,
    KIND_SCREEN_ITEM,
    KIND_SYMBOLIC_CHARACTER,
    ROLE_CONDITION,
    ROLE_FILE_OPERATION,
    ROLE_READ,
    ROLE_REFERENCE,
    ROLE_SUBSCRIPT,
    ROLE_WRITE,
    XrefAnalyzer,
    is_special_register,
)
from lucille.cobol.models.statements.base import CobolStatement, walk_statements
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol._builders import FAIL_FAST, parse, program
from tests.cobol.unit.analysis.xref._helpers import _analyze_source, _roles

# ---------------------------------------------------------------------------
# Review follow-ups (PR #212)
# ---------------------------------------------------------------------------


def test_digit_led_procedure_names_are_credited_verbatim():
    """``PERFORM 1000-INIT THRU 1000-EXIT`` must credit those paragraphs, not
    split them into ``INIT``/``EXIT`` (the dominant mainframe convention)."""
    report = _analyze_source("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. DIGITS.
       PROCEDURE DIVISION.
       0000-MAIN.
           PERFORM 1000-INIT THRU 1000-EXIT
           GO TO 2000-LOOP.
       1000-INIT.
           CONTINUE.
       1000-EXIT.
           EXIT.
       2000-LOOP.
           STOP RUN.
""")
    by_name = {entry.name: entry for entry in report.entries}
    assert by_name["1000-INIT"].reference_count == 1
    assert by_name["1000-EXIT"].reference_count == 1
    assert by_name["2000-LOOP"].reference_count == 1
    assert report.undefined == []


def test_contained_program_references_never_read_as_the_outer_units_undefined():
    report = _analyze_source("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-OUT PIC X.
       PROCEDURE DIVISION.
       MAIN.
           MOVE 'A' TO WS-OUT
           STOP RUN.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-IN PIC X.
       PROCEDURE DIVISION.
       INNER-MAIN.
           MOVE 'B' TO WS-IN
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
""")
    assert report.undefined == []
    assert {entry.name for entry in report.entries} >= {"WS-OUT", "MAIN"}
    assert "WS-IN" not in {entry.name for entry in report.entries}


def test_string_literal_words_are_not_undefined_symbols():
    report = _analyze_source("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. STRLIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-OUT PIC X(40).
       PROCEDURE DIVISION.
       MAIN.
           STRING 'VERY LONG TEXT' DELIMITED BY SIZE INTO WS-OUT
           STOP RUN.
""")
    assert report.undefined == []


def test_special_registers_are_excluded_from_undefined_with_a_caveat():
    report = _analyze_source("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. REGS.
       PROCEDURE DIVISION.
       MAIN.
           MOVE 8 TO RETURN-CODE
           STOP RUN.
""")
    assert "RETURN-CODE" not in report.undefined
    assert any("RETURN-CODE" in caveat for caveat in report.caveats)


def test_duplicate_declarations_are_reported_on_the_report():
    # The same record declared twice (a copybook COPYed into both sections):
    # no qualifier can tell the two apart.
    report = _analyze_source("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 CUST-REC.
          05 CUST-ID PIC X(5).
       LINKAGE SECTION.
       01 CUST-REC.
          05 CUST-ID PIC X(5).
       PROCEDURE DIVISION.
       MAIN.
           MOVE 'A' TO CUST-ID
           GOBACK.
""")
    assert report.duplicate_declarations == ["CUST-ID", "CUST-REC"]
    assert "duplicate_declarations" in report.to_dict()


def test_same_named_fields_in_different_records_get_their_own_entries():
    # Issue #258: CUST-ID OF WS-REC and CUST-ID OF LK-REC are two fields,
    # each with its own entry and only its own references.
    report = _analyze_source("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC.
          05 CUST-ID PIC X(5).
       LINKAGE SECTION.
       01 LK-REC.
          05 CUST-ID PIC X(5).
       PROCEDURE DIVISION USING LK-REC.
       MAIN.
           MOVE 'A' TO CUST-ID OF WS-REC
           GOBACK.
""")
    assert report.duplicate_declarations == []
    ws = report.entry_for("CUST-ID OF WS-REC")
    lk = report.entry_for("CUST-ID OF LK-REC")
    assert ws is not None and lk is not None and ws is not lk
    assert [ref.role for ref in ws.references] == ["write"]
    assert lk.references == []
    assert ws.to_dict()["qualified_name"] == "CUST-ID OF WS-REC"


def test_unqualified_reference_to_a_shared_name_counts_for_each_record():
    report = _analyze_source("""       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IN-REC.
          05 AMT PIC 9(4).
       01 OUT-REC.
          05 AMT PIC 9(4).
       PROCEDURE DIVISION.
       MAIN.
           DISPLAY AMT
           GOBACK.
""")
    for qualified in ("AMT OF IN-REC", "AMT OF OUT-REC"):
        entry = report.entry_for(qualified)
        assert entry is not None
        assert [ref.role for ref in entry.references] == ["read"]


_ARITH_HEADER = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ARITH3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  N1 PIC 9(3).
       01  N2 PIC 9(3).
       01  N3 PIC 9(3).
       01  RM PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


def _arith_roles(statement: str) -> dict[str, list[str]]:
    report = _analyze_source(
        _ARITH_HEADER + f"           {statement}\n           STOP RUN.\n"
    )
    return {
        name: sorted(_roles(report, name))
        for name in ("N1", "N2", "N3", "RM")
        if report.entry_for(name) and report.entry_for(name).references
    }


def test_giving_leaves_the_from_operand_unwritten():
    # `SUBTRACT N1 FROM N2 GIVING N3` changes only N3.
    assert _arith_roles("SUBTRACT N1 FROM N2 GIVING N3") == {
        "N1": [ROLE_READ],
        "N2": [ROLE_READ],
        "N3": [ROLE_WRITE],
    }


def test_giving_to_one_of_its_own_operands_still_reads_it():
    assert _arith_roles("ADD N1 N2 GIVING N2") == {
        "N1": [ROLE_READ],
        "N2": sorted([ROLE_READ, ROLE_WRITE]),
    }


def test_multiply_and_divide_forms():
    assert _arith_roles("MULTIPLY N1 BY N2") == {
        "N1": [ROLE_READ],
        "N2": sorted([ROLE_READ, ROLE_WRITE]),
    }
    assert _arith_roles("DIVIDE N1 INTO N2 GIVING N3 REMAINDER RM") == {
        "N1": [ROLE_READ],
        "N2": [ROLE_READ],
        "N3": [ROLE_WRITE],
        "RM": [ROLE_WRITE],
    }


# ---------------------------------------------------------------------------
# Regressions: 2026-09-28 analyzer bug hunt
# ---------------------------------------------------------------------------

_SORT_PROCEDURE_SOURCE = """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SRTPROC.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SRT-FILE ASSIGN TO SORTWK.
       DATA DIVISION.
       FILE SECTION.
       SD SRT-FILE.
       01 SRT-REC.
          05 SRT-KEY PIC X(10).
          05 FILLER  PIC X(70).
       WORKING-STORAGE SECTION.
       01 WS-IN   PIC X(80).
       01 WS-OUT  PIC X(80).
       01 WS-EOF  PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SORT SRT-FILE ON ASCENDING KEY SRT-KEY
                INPUT PROCEDURE IS IN-PROC
                OUTPUT PROCEDURE IS OUT-PROC
           STOP RUN.
       IN-PROC.
           RELEASE SRT-REC FROM WS-IN.
       OUT-PROC.
           RETURN SRT-FILE INTO WS-OUT AT END MOVE 'Y' TO WS-EOF.
"""


def test_release_from_and_return_into_carry_their_roles():
    """RELEASE ... FROM reads its source and RETURN ... INTO writes its
    target; both used to be invisible (the FROM/INTO operand never reached
    ``.operands``), and RETURN's SD file was dropped as a non-data name."""
    report = _analyze_source(_SORT_PROCEDURE_SOURCE)
    assert _roles(report, "WS-IN") == [ROLE_READ]
    assert _roles(report, "WS-OUT") == [ROLE_WRITE]
    assert _roles(report, "SRT-REC") == [ROLE_READ]
    srt_file = report.entry_for("SRT-FILE")
    assert srt_file is not None and srt_file.kind == KIND_FILE
    assert (ROLE_FILE_OPERATION, "ReturnStatement") in [
        (ref.role, ref.statement) for ref in srt_file.references
    ]
    assert not any(
        "ReleaseStatement" in caveat or "ReturnStatement" in caveat
        for caveat in report.caveats
    )


def test_reference_modifier_of_a_receiving_operand_is_read_not_written():
    """``MOVE X TO WS-B (WS-P:WS-L)`` writes WS-B; WS-P and WS-L only
    locate the substring and must not be listed as written."""
    report = _analyze_source("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REFMODW.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A   PIC X(10).
       01  WS-B   PIC X(10).
       01  WS-P   PIC 9(2).
       01  WS-L   PIC 9(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-A TO WS-B (WS-P:WS-L)
           STOP RUN.
""")
    assert _roles(report, "WS-B") == [ROLE_WRITE]
    assert _roles(report, "WS-P") == [ROLE_READ]
    assert _roles(report, "WS-L") == [ROLE_READ]
    assert _roles(report, "WS-A") == [ROLE_READ]


_FILLER_88_SOURCE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. F88.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-SW.
           05  FILLER   PIC X VALUE 'N'.
               88  SW-ON  VALUE 'Y'.
               88  SW-OFF VALUE 'N'.
       01  WS-X PIC X.
           88  X-ON VALUE 'Y'.
       01  WS-REC.
           05  R-A PIC X(3).
           05  R-B PIC 9(2).
       66  R-AB RENAMES R-A THRU R-B.
       PROCEDURE DIVISION.
           SET SW-ON TO TRUE
           IF SW-ON AND X-ON DISPLAY R-AB END-IF
           GOBACK.
"""


def test_condition_names_under_a_filler_are_declared():
    # Issue #485: the FILLER itself is no name, but its level-88s are.
    report = _analyze_source(_FILLER_88_SOURCE)
    assert report.undefined == []
    sw_on = report.entry_for("SW-ON")
    sw_off = report.entry_for("SW-OFF")
    assert sw_on is not None and sw_off is not None
    assert (sw_on.kind, sw_on.level, sw_on.section) == (
        KIND_CONDITION_NAME,
        88,
        "WORKING-STORAGE",
    )
    assert sw_on.definition is not None and sw_on.definition.line == 7
    assert sw_off.kind == KIND_CONDITION_NAME
    assert sw_off.definition is not None and sw_off.definition.line == 8
    assert sw_on.reference_count == 2
    assert sw_off.references == []
    assert report.entry_for("FILLER") is None
    assert report.duplicate_declarations == []


def test_level_66_renames_item_is_declared():
    # Issue #485: a RenamesItem is a section child, not a CobolDataItem.
    report = _analyze_source(_FILLER_88_SOURCE)
    r_ab = report.entry_for("R-AB")
    assert r_ab is not None
    assert (r_ab.kind, r_ab.level, r_ab.section) == (
        KIND_DATA_ITEM,
        66,
        "WORKING-STORAGE",
    )
    assert r_ab.definition is not None and r_ab.definition.line == 14
    assert [ref.role for ref in r_ab.references] == [ROLE_READ]
    assert "R-AB" not in report.undefined


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _program(procedure: str, working_storage: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


_FILE_PROGRAM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INDD
               FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE RECORD VARYING FROM 1 TO 80 DEPENDING ON WS-LEN.
       01 IN-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01 WS-FS PIC XX.
          88 WS-FS-OK VALUE '00'.
       01 WS-LEN PIC 9(4).
       01 WS-N PIC 9(4).
       01 WS-TAB.
          05 WS-E PIC X OCCURS 1 TO 10 DEPENDING ON WS-N.
       PROCEDURE DIVISION.
       P1.
           OPEN INPUT IN-FILE
           IF WS-FS-OK DISPLAY WS-TAB END-IF
           STOP RUN.
"""

# ---------------------------------------------------------------------------
# xref
# ---------------------------------------------------------------------------


def test_xref_indexed_by_name_is_not_a_duplicate_declaration():
    ast = _parse(
        _program(
            "       P1.\n"
            "           SET IX TO 1\n"
            "           DISPLAY WS-T (IX)\n"
            "           STOP RUN.\n",
            "       01 WS-TAB.\n          05 WS-T PIC 9 OCCURS 5 INDEXED BY IX.\n",
        )
    )
    report = XrefAnalyzer().analyze(ast)
    assert report.duplicate_declarations == []
    assert not any("declared more than once" in c for c in report.caveats)
    assert report.entry_for("IX") is not None


def test_xref_records_select_and_data_division_references():
    """FILE STATUS, FD DEPENDING ON and OCCURS DEPENDING ON items are used
    (UnusedVariableAnalyzer says so); xref listed them unreferenced."""
    ast = _parse(_FILE_PROGRAM)
    report = XrefAnalyzer().analyze(ast)
    for name in ("WS-FS", "WS-LEN", "WS-N"):
        entry = report.entry_for(name)
        assert entry is not None
        assert entry.is_referenced, name
    unused = {u.name for u in UnusedVariableAnalyzer().analyze(ast).unused_items}
    assert not unused & {"WS-FS", "WS-LEN", "WS-N"}
    assert report.undefined == []


def _program_2(ws: str, proc: str) -> str:
    return program(
        program_id="R12SQL",
        working_storage=f"{ws}\n",
        procedure=f"{proc}\n           GOBACK.\n",
    )


def _parse_2(ws: str, proc: str):  # type: ignore[no-untyped-def]
    result = parse(_program_2(ws, proc), recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


# ---------------------------------------------------------------------------
# xref: an OF/IN qualifier of a receiving operand is not written
# ---------------------------------------------------------------------------


def test_xref_qualifier_of_receiving_operand_is_not_a_write() -> None:
    ast = _parse_2(
        "       01 WS-GRP.\n          05 WS-PROG PIC X(8).\n       01 WS-X PIC X(8).",
        "           MOVE WS-X TO WS-PROG OF WS-GRP\n"
        "           MOVE 'A' TO WS-PROG IN WS-GRP.",
    )
    report = XrefAnalyzer().analyze(ast)
    entries = {entry.name: entry for entry in report.entries}
    assert [r.role for r in entries["WS-PROG"].references] == [ROLE_WRITE] * 2
    assert [r.role for r in entries["WS-GRP"].references] == [ROLE_REFERENCE] * 2


SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CONTDLY.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-DELAY PIC 9(3) VALUE 5.
       01 WS-FACTOR PIC 9 VALUE 2.
       01 WS-UNUSED PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CONTINUE AFTER WS-DELAY SECONDS
           CONTINUE AFTER (WS-DELAY * WS-FACTOR) + 1 SECONDS
           CONTINUE
           DISPLAY 'DONE'
           STOP RUN.
"""


def test_delay_operands_count_as_read_issue_578() -> None:
    ast = parse(SOURCE, recovery=FAIL_FAST, filename="contdly.cbl").ast
    unused = [i.name for i in UnusedVariableAnalyzer().analyze(ast).unused_items]
    assert unused == ["WS-UNUSED"]

    xref = XrefAnalyzer().analyze(ast)
    roles = {
        entry.name: {ref.role for ref in entry.references} for entry in xref.entries
    }
    assert roles["WS-DELAY"] == {"read"}
    assert roles["WS-FACTOR"] == {"read"}


_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. X2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  CUST-TOTAL  PIC 9(5).
       01  INIT        PIC X.
       01  1ST-NAME    PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'A' TO 1ST-NAME
           PERFORM 1000-INIT THRU 1000-CUST-TOTAL
           PERFORM 2000-INIT
           GO TO 1000-CUST-TOTAL.
       1000-INIT.
           DISPLAY 'R'.
       1000-CUST-TOTAL.
           EXIT.
       2000-INIT.
           STOP RUN.
"""


def _ast(source: str = _SOURCE):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_xref_gives_the_data_items_no_references_issue_487():
    report = XrefAnalyzer().analyze(_ast())
    data = {
        e["name"]: e["reference_count"]
        for e in report.to_dict()["entries"]
        if e["kind"] == "data-item"
    }
    assert data["CUST-TOTAL"] == 0
    assert data["INIT"] == 0
    assert report.to_dict()["undefined"] == []


_RECORDS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ANA8.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IN-REC.
          05 CUST-ID   PIC X(4).
          05 AMT       PIC 9(4).
       01 OUT-REC.
          05 CUST-ID   PIC X(4).
          05 AMT       PIC 9(4).
       01 WS-X         PIC 9(4).
       PROCEDURE DIVISION.
{body}
           STOP RUN.
"""


def _ast_2(source: str):  # type: ignore[no-untyped-def]
    result = parse(source, recovery=FAIL_FAST, filename="issue258.cbl")
    assert result.ast is not None
    return result.ast


def _records(body: str):  # type: ignore[no-untyped-def]
    return _ast_2(_RECORDS.format(body=body))


class TestXrefIssue258:
    def test_each_record_has_its_own_entry_and_references(self):
        ast = _records(
            "           MOVE CUST-ID OF IN-REC TO CUST-ID OF OUT-REC\n"
            "           ADD AMT IN IN-REC TO WS-X"
        )
        report = XrefAnalyzer().analyze(ast)
        refs = {
            e.qualified_name: [r.role for r in e.references]
            for e in report.entries
            if e.qualified_name
        }
        assert refs == {
            "AMT OF IN-REC": ["read"],
            "AMT OF OUT-REC": [],
            "CUST-ID OF IN-REC": ["read"],
            "CUST-ID OF OUT-REC": ["write"],
        }
        assert report.duplicate_declarations == []


ENTERPRISE = Path(__file__).resolve().parents[3] / "samples" / "enterprise"


def _ast_3(name: str):  # type: ignore[no-untyped-def]
    result = parse_cobol((ENTERPRISE / f"{name}.cbl").read_text(), f"{name}.cbl")
    assert result.ast is not None
    return result.ast


def test_dibstat_is_a_special_register_not_undefined_issue_311() -> None:
    assert is_special_register("DIBSTAT")
    report = XrefAnalyzer().analyze(_ast_3("EXECDLI"))
    assert "DIBSTAT" not in report.to_dict()["undefined"]


SOURCE_2 = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. SCR.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-NAME PIC X(20).",
        "01 WS-AGE PIC 99.",
        "01 WS-GRP.",
        "   05 WS-OUT PIC X(10).",
        "01 WS-IDLE PIC X.",
        "SCREEN SECTION.",
        "01 MAIN-SCREEN.",
        "   05 LINE 1 COLUMN 1 VALUE 'NAME:'.",
        "   05 LINE 1 COLUMN 7 PIC X(20) USING WS-NAME.",
        "   05 S-AGE LINE 2 COLUMN 7 PIC 99 TO WS-AGE.",
        "   05 LINE 3 COLUMN 7 PIC X(10) FROM WS-OUT OF WS-GRP.",
        "   05 LINE 4 COLUMN 7 PIC X(3) FROM 'ABC'.",
        "PROCEDURE DIVISION.",
        "    DISPLAY MAIN-SCREEN",
        "    ACCEPT MAIN-SCREEN",
        "    GOBACK.",
    )
)


def _ast_4():
    result = parse(SOURCE_2, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


POSITIONED = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. SCR2.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-ROW PIC 99.",
        "01 WS-COLR PIC 9.",
        "01 I PIC 9.",
        "01 WS-TAB.",
        "   05 WS-E PIC X(3) OCCURS 3.",
        "01 WS-IDLE PIC X.",
        "SCREEN SECTION.",
        "01 MAIN-SCREEN BLANK SCREEN.",
        "   05 LINE WS-ROW COLUMN PLUS 2 PIC X(3) USING WS-E(I)",
        "      FOREGROUND-COLOR IS WS-COLR.",
        "   05 LINE 2 COL 1 VALUE 'X'.",
        "PROCEDURE DIVISION.",
        "    DISPLAY MAIN-SCREEN",
        "    GOBACK.",
    )
)


def test_xref_declares_screens_and_records_bindings_issue_501():
    report = XrefAnalyzer().analyze(_ast_4())
    assert report.undefined == []
    screen = report.entry_for("MAIN-SCREEN")
    assert screen.kind == KIND_SCREEN_ITEM
    assert screen.definition is not None and screen.definition.line == 11
    assert [r.location.line for r in screen.references] == [18, 19]

    def roles(name):
        return [(r.location.line, r.role) for r in report.entry_for(name).references]

    assert sorted(roles("WS-NAME")) == [(13, ROLE_READ), (13, ROLE_WRITE)]
    assert roles("WS-AGE") == [(14, ROLE_WRITE)]
    assert roles("WS-OUT") == [(15, ROLE_READ)]
    assert roles("WS-IDLE") == []


def test_subscripts_and_positional_items_are_used_issue_501():
    ast = parse(POSITIONED, recovery=FAIL_FAST).ast
    report = UnusedVariableAnalyzer().analyze(ast)
    assert {item.name for item in report.unused_items} == {"WS-IDLE"}
    xref = XrefAnalyzer().analyze(ast)
    assert xref.undefined == []
    assert [r.role for r in xref.entry_for("I").references] == [ROLE_SUBSCRIPT]
    assert [r.role for r in xref.entry_for("WS-ROW").references] == [ROLE_REFERENCE]
    assert [r.role for r in xref.entry_for("WS-COLR").references] == [ROLE_REFERENCE]
    assert sorted(r.role for r in xref.entry_for("WS-E").references) == [
        ROLE_READ,
        ROLE_WRITE,
    ]


def _program_3(*lines: str) -> str:
    return "".join(f"       {line}\n" for line in lines)


ISSUE_REPRO = _program_3(
    "IDENTIFICATION DIVISION.",
    "PROGRAM-ID. OUTERP.",
    "DATA DIVISION.",
    "WORKING-STORAGE SECTION.",
    "01  A   PIC X(5) GLOBAL.",
    "01  B   PIC X(5).",
    "PROCEDURE DIVISION.",
    "    CALL 'INNER1' USING A B.",
    "    GOBACK.",
    "IDENTIFICATION DIVISION.",
    "PROGRAM-ID. INNER1.",
    "DATA DIVISION.",
    "LINKAGE SECTION.",
    "01  LX  PIC X(5).",
    "PROCEDURE DIVISION USING LX.",
    "    DISPLAY LX A.",
    "    GOBACK.",
    "END PROGRAM INNER1.",
    "END PROGRAM OUTERP.",
)


def _units(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast, result.ast.contained_programs[0]


class TestXrefIssue504:
    def test_inner_unit_resolves_the_global_item(self):
        _, inner = _units(ISSUE_REPRO)
        report = XrefAnalyzer().analyze(inner)
        assert report.undefined == []
        entry = report.entry_for("A")
        assert entry is not None and entry.definition.line == 5
        assert [r.location.line for r in entry.references] == [16]
        # Only GLOBAL records are visible: B is not.
        assert report.entry_for("B") is None

    def test_outer_unit_lists_the_inner_read(self):
        outer, _ = _units(ISSUE_REPRO)
        entry = XrefAnalyzer().analyze(outer).entry_for("A")
        assert [(r.location.line, r.role) for r in entry.references] == [
            (8, "call-argument"),
            (16, "read"),
        ]

    def test_a_redeclared_name_hides_the_global_one(self):
        source = ISSUE_REPRO.replace(
            "       01  LX  PIC X(5).\n",
            "       01  LX  PIC X(5).\n       01  A   PIC X(5).\n",
        )
        outer, inner = _units(source)
        assert inherited_data_records(inner) == []
        inner_a = XrefAnalyzer().analyze(inner).entry_for("A")
        assert inner_a.definition.line == 15
        outer_a = XrefAnalyzer().analyze(outer).entry_for("A")
        assert [r.location.line for r in outer_a.references] == [8]


def test_mcp_explain_symbol_declares_it_issue_504(tmp_path: Path):
    (tmp_path / "G.cbl").write_text(ISSUE_REPRO)
    result = CobolTools(Workspace(tmp_path)).explain_symbol(
        "G.cbl", "A", program="INNER1"
    )
    (symbol,) = result["answer"]["symbols"]
    assert symbol["declared"] is True
    assert symbol["declared_at"]["line"] == 5
    assert [r["location"]["line"] for r in symbol["references"]] == [16]
    assert result["caveats"] == []


# SPECIAL-NAMES declarations are xref symbols (#519).
#
# The parser keeps SPECIAL-NAMES in the CONFIGURATION SECTION's metadata, but
# xref never read it: UPSI condition names and SYMBOLIC CHARACTERS were listed
# as undefined data items, and mnemonic and class names were not found at all
# (MCP ``explain_symbol`` answered ``declared: false`` / ``found: false``).

SOURCE_3 = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. SN.",
        "ENVIRONMENT DIVISION.",
        "CONFIGURATION SECTION.",
        "SPECIAL-NAMES.",
        "    C01 IS TOP-PAGE",
        "    CLASS HEX-CHARS IS '0' THRU '9' 'A' THRU 'F'",
        "    ALPHABET MY-ALPHA IS EBCDIC",
        "    SYMBOLIC CHARACTERS BELL IS 8",
        "    UPSI-0 ON STATUS IS SW-ON OFF STATUS IS SW-OFF.",
        "INPUT-OUTPUT SECTION.",
        "FILE-CONTROL.",
        "    SELECT PF ASSIGN TO PRT.",
        "DATA DIVISION.",
        "FILE SECTION.",
        "FD PF.",
        "01 PF-REC PIC X(80).",
        "WORKING-STORAGE SECTION.",
        "01 W PIC X.",
        "PROCEDURE DIVISION.",
        "MAIN.",
        "    OPEN OUTPUT PF",
        "    WRITE PF-REC AFTER ADVANCING TOP-PAGE",
        "    IF W IS HEX-CHARS DISPLAY BELL END-IF",
        "    IF SW-ON DISPLAY 'ON' END-IF",
        "    CLOSE PF",
        "    STOP RUN.",
    )
)


def _report():
    result = parse(SOURCE_3, recovery=FAIL_FAST)
    assert result.success, result.errors
    return XrefAnalyzer().analyze(result.ast)


def test_nothing_is_undefined_issue_519():
    assert _report().undefined == []


def test_each_name_is_declared_with_its_kind_issue_519():
    report = _report()
    expected = {
        "TOP-PAGE": KIND_MNEMONIC_NAME,
        "HEX-CHARS": KIND_CLASS_NAME,
        "MY-ALPHA": KIND_ALPHABET_NAME,
        "BELL": KIND_SYMBOLIC_CHARACTER,
        "SW-ON": KIND_CONDITION_NAME,
        "SW-OFF": KIND_CONDITION_NAME,
    }
    for name, kind in expected.items():
        entry = report.entry_for(name)
        assert entry is not None, name
        assert entry.kind == kind
        # No line per entry in the metadata: the CONFIGURATION SECTION's.
        assert entry.definition is not None and entry.definition.line == 4


def test_references_resolve_to_the_declarations_issue_519():
    report = _report()
    lines = {
        name: [ref.location.line for ref in report.entry_for(name).references]
        for name in ("TOP-PAGE", "HEX-CHARS", "BELL", "SW-ON", "MY-ALPHA")
    }
    assert lines == {
        "TOP-PAGE": [23],
        "HEX-CHARS": [24],
        "BELL": [24],
        "SW-ON": [25],
        "MY-ALPHA": [],
    }
    assert report.entry_for("HEX-CHARS").references[0].role == ROLE_CONDITION


def test_mcp_explain_symbol_finds_them_issue_519(tmp_path: Path):
    (tmp_path / "SN.cbl").write_text(SOURCE_3)
    tools = CobolTools(Workspace(tmp_path))
    for name, kind in (
        ("SW-ON", KIND_CONDITION_NAME),
        ("BELL", KIND_SYMBOLIC_CHARACTER),
        ("TOP-PAGE", KIND_MNEMONIC_NAME),
    ):
        result = tools.explain_symbol("SN.cbl", name)
        (symbol,) = result["answer"]["symbols"]
        assert symbol["kind"] == kind
        assert symbol["declared"] is True


# Issue #52: the XREF walk follows clause bodies, not ``node.children``.
#
# ``XrefAnalyzer`` reached nested statements (an IF arm, an EVALUATE WHEN, a
# READ's AT END, an inline PERFORM body) through ``node.children``. That holds
# only while every statement model registers each clause body as a child; the
# other analyzers walk ``iter_clause_bodies()``, the one list of clause
# attributes. Here the child links are cut and every nested reference must
# still be listed, exactly as with them.

SOURCE_4 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. XREFBODY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01 WS-FLAG PIC 9.
       01 WS-THEN PIC X.
       01 WS-ELSE PIC X.
       01 WS-WHEN PIC X.
       01 WS-OTHER PIC X.
       01 WS-EOF PIC X.
       01 WS-LOOP PIC 9.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-FLAG = 1
               MOVE "A" TO WS-THEN
           ELSE
               MOVE "B" TO WS-ELSE
           END-IF
           EVALUATE WS-FLAG
               WHEN 1 MOVE "C" TO WS-WHEN
               WHEN OTHER MOVE "D" TO WS-OTHER
           END-EVALUATE
           READ IN-FILE
               AT END MOVE "Y" TO WS-EOF
           END-READ
           PERFORM 3 TIMES
               ADD 1 TO WS-LOOP
           END-PERFORM
           STOP RUN.
"""

NESTED = ("WS-THEN", "WS-ELSE", "WS-WHEN", "WS-OTHER", "WS-EOF", "WS-LOOP")


def _ast_5():
    result = parse(SOURCE_4, recovery=FAIL_FAST, filename="xrefbody.cbl")
    assert result.ast is not None, result.errors
    return result.ast


def _cut_statement_children(ast) -> None:
    for para in ast.procedure_division.paragraphs:
        for stmt in list(walk_statements(para.statements)):
            if isinstance(stmt, CobolStatement):
                stmt.children = []


def _refs(report) -> dict[str, list[tuple[int, str]]]:
    return {
        e.name: [(r.location.line, r.role) for r in e.references]
        for e in report.entries
    }


def test_nested_bodies_are_listed_without_child_links_issue_52() -> None:
    ast = _ast_5()
    _cut_statement_children(ast)
    refs = _refs(XrefAnalyzer().analyze(ast))
    for name in NESTED:
        assert refs.get(name), f"{name} has no reference"


def test_report_is_the_same_with_and_without_child_links_issue_52() -> None:
    linked = _refs(XrefAnalyzer().analyze(_ast_5()))
    cut_ast = _ast_5()
    _cut_statement_children(cut_ast)
    assert _refs(XrefAnalyzer().analyze(cut_ast)) == linked


_CLASS_PROGRAM = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. CLS.
ENVIRONMENT DIVISION.
CONFIGURATION SECTION.
SPECIAL-NAMES.
    CLASS VALID-CODE IS 'A' THRU 'F' 'X'.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-F ASSIGN TO INDD.
DATA DIVISION.
FILE SECTION.
FD IN-F.
01 IN-REC.
   05 IN-CODE PIC X(3).
   05 IN-AMT  PIC 9(5).
WORKING-STORAGE SECTION.
01 WS-ERR PIC 9(3) VALUE 0.
01 WS-C PIC X.
PROCEDURE DIVISION.
    OPEN INPUT IN-F
    READ IN-F
    IF IN-CODE IS NOT VALID-CODE
       ADD 1 TO WS-ERR
    END-IF
    EVALUATE TRUE
       WHEN WS-C IS VALID-CODE DISPLAY 'V'
    END-EVALUATE
    PERFORM UNTIL WS-C IS NOT VALID-CODE
       MOVE 'Z' TO WS-C
    END-PERFORM
    DISPLAY WS-ERR IN-AMT
    CLOSE IN-F
    GOBACK.
"""


def _parse_3(source: str):
    result = parse(source)
    assert not result.errors
    return result.ast


def test_xref_has_the_field_and_not_the_class_name_issue_539() -> None:
    report = XrefAnalyzer().analyze(_parse_3(_CLASS_PROGRAM)).to_dict()
    entries = {entry["name"]: entry for entry in report["entries"]}
    assert [r["role"] for r in entries["IN-CODE"]["references"]] == ["condition"]
    # Not a data item: since #519 the SPECIAL-NAMES class is declared as
    # its own kind, and the class test references it.
    assert entries["VALID-CODE"]["kind"] == "class-name"
    assert "VALID-CODE" not in report["undefined"]


SOURCE_5 = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. ALLOC2.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-PTR USAGE POINTER.",
        "01 WS-N PIC 9(4) VALUE 10.",
        "LINKAGE SECTION.",
        "01 LK-BUF PIC X(100).",
        "01 LK-BUF2 PIC X(10).",
        "01 LK-UNUSED PIC X(10).",
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        "    ALLOCATE LK-BUF INITIALIZED RETURNING WS-PTR",
        "    ALLOCATE LK-BUF2",
        "    ALLOCATE WS-N CHARACTERS RETURNING WS-PTR",
        "    DISPLAY LK-BUF",
        "    FREE WS-PTR",
        "    GOBACK.",
    )
)


def _ast_6():
    result = parse(SOURCE_5, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_xref_roles_for_allocate_and_free_issue_570():
    report = XrefAnalyzer().analyze(_ast_6())
    roles = {
        entry.name: sorted((ref.role, ref.statement) for ref in entry.references)
        for entry in report.entries
    }
    assert roles["LK-BUF"] == [
        ("read", "DisplayStatement"),
        ("reference", "AllocateStatement"),
    ]
    assert roles["LK-BUF2"] == [("reference", "AllocateStatement")]
    assert roles["WS-N"] == [("read", "AllocateStatement")]
    assert roles["WS-PTR"] == [
        ("write", "AllocateStatement"),
        ("write", "AllocateStatement"),
        ("write", "FreeStatement"),
    ]
    assert not report.caveats


# REPORT SECTION SOURCE / SUM / CONTROL operands are xref references (#571).
#
# ``UnusedVariableAnalyzer`` counted the fields a Report Writer report prints,
# totals and breaks on as used, but ``XrefAnalyzer`` had no REPORT SECTION
# branch: every such field showed 0 references in ``xref`` and MCP
# ``explain_symbol``.

SOURCE_6 = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. RW.",
        "ENVIRONMENT DIVISION.",
        "INPUT-OUTPUT SECTION.",
        "FILE-CONTROL.",
        "    SELECT PRT ASSIGN TO PRTDD.",
        "DATA DIVISION.",
        "FILE SECTION.",
        "FD PRT REPORT IS RPT.",
        "WORKING-STORAGE SECTION.",
        "01 WS-NAME  PIC X(10) VALUE 'ABC'.",
        "01 WS-DEPT  PIC X(4) VALUE 'D1'.",
        "01 WS-AMT   PIC 9(5) VALUE 10.",
        "01 WS-TITLE PIC X(20) VALUE 'TITLE'.",
        "01 WS-IDLE  PIC X.",
        "REPORT SECTION.",
        "RD RPT CONTROLS ARE WS-DEPT PAGE LIMIT 60 LINES.",
        "01 TYPE PAGE HEADING.",
        "   05 LINE 1 COLUMN 1 PIC X(20) SOURCE WS-TITLE.",
        "01 DET TYPE DETAIL LINE PLUS 1.",
        "   05 COLUMN 1 PIC X(10) SOURCE WS-NAME.",
        "   05 COLUMN 20 PIC ZZZZ9 SOURCE WS-AMT.",
        "01 TYPE CONTROL FOOTING WS-DEPT.",
        "   05 COLUMN 20 PIC ZZZZZ9 SUM WS-AMT.",
        "PROCEDURE DIVISION.",
        "MAIN.",
        "    OPEN OUTPUT PRT",
        "    INITIATE RPT",
        "    GENERATE DET",
        "    TERMINATE RPT",
        "    CLOSE PRT",
        "    STOP RUN.",
    )
)


def _ast_7():
    result = parse(SOURCE_6, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_report_operands_are_referenced_at_their_entries_issue_571():
    report = XrefAnalyzer().analyze(_ast_7())
    counts = {
        name: len(report.entry_for(name).references)
        for name in ("WS-TITLE", "WS-NAME", "WS-AMT", "WS-DEPT", "WS-IDLE")
    }
    # WS-AMT: SOURCE on the detail line and SUM on the footing. WS-DEPT: the
    # RD's CONTROLS, once (not once per report group the RD's clauses are
    # copied onto); the CONTROL FOOTING's own name is TYPE text, not an
    # operand the parser keeps.
    assert counts == {
        "WS-TITLE": 1,
        "WS-NAME": 1,
        "WS-AMT": 2,
        "WS-DEPT": 1,
        "WS-IDLE": 0,
    }
    refs = report.entry_for("WS-NAME").references
    assert refs[0].role == ROLE_REFERENCE
    assert refs[0].statement == "REPORT SECTION"
    assert refs[0].location is not None and refs[0].location.line == 21
    # The RD is no node: its CONTROLS are recorded at its first report group.
    assert report.entry_for("WS-DEPT").references[0].location.line == 18


def test_xref_agrees_with_unused_variables_issue_571():
    ast = _ast_7()
    unused = {item.name for item in UnusedVariableAnalyzer().analyze(ast).unused_items}
    xref = XrefAnalyzer().analyze(ast)
    for name in ("WS-TITLE", "WS-NAME", "WS-AMT", "WS-DEPT", "WS-IDLE"):
        assert (name in unused) == (not xref.entry_for(name).is_referenced)


def test_report_writer_counters_are_special_registers_issue_571():
    # ``SOURCE PAGE-COUNTER`` is the usual page-number idiom: now that report
    # operands are recorded, the Report Writer counters must not read as
    # undefined data items.
    heading = "   05 LINE 1 COLUMN 1 PIC X(20) SOURCE WS-TITLE."
    source = SOURCE_6.replace(
        f"       {heading}\n",
        f"       {heading}\n"
        "          05 COLUMN 30 PIC ZZ9 SOURCE PAGE-COUNTER.\n"
        "          05 COLUMN 40 PIC ZZ9 SOURCE LINE-COUNTER.\n",
    )
    assert "PAGE-COUNTER" in source
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    assert XrefAnalyzer().analyze(result.ast).undefined == []
    assert is_special_register("PAGE-COUNTER")
    assert is_special_register("LINE-COUNTER")


SOURCE_7 = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. CI.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 CUSTFIL PIC X(8).",
        "01 SUBPGM  PIC X(8).",
        "01 WS-REC  PIC X(10).",
        "01 WS-RESP PIC S9(8) COMP.",
        "01 WS-FILE PIC X(8).",
        "PROCEDURE DIVISION.",
        "P1.",
        "    EXEC CICS READ FILE('CUSTFIL') INTO(WS-REC)",
        "         RIDFLD('KEY01') RESP(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS LINK PROGRAM('SUBPGM') RESP(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS READ FILE(WS-FILE) INTO(WS-REC) RIDFLD(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS RETURN END-EXEC.",
    )
)


def _ast_8():
    result = parse(SOURCE_7, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_xref_has_no_reference_from_a_literal_issue_588():
    report = XrefAnalyzer().analyze(_ast_8())
    assert report.entry_for("CUSTFIL").references == []
    assert report.entry_for("SUBPGM").references == []
    assert report.entry_for("WS-FILE").references != []


SOURCE_8 = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. DFH.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-REC PIC X(80).",
        "01 WS-KEY PIC X(8).",
        "01 WS-RESP PIC S9(8) COMP.",
        "01 WS-ST PIC S9(8) COMP.",
        "01 NOTFND PIC X.",
        "PROCEDURE DIVISION.",
        "    EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)",
        "         RESP(WS-RESP)",
        "    END-EXEC",
        "    EVALUATE WS-RESP",
        "      WHEN DFHRESP(NORMAL)",
        "        CONTINUE",
        "      WHEN DFHRESP(NOTFND)",
        "        DISPLAY 'NF'",
        "    END-EVALUATE",
        "    MOVE DFHVALUE(ACQUIRED) TO WS-ST",
        "    IF WS-RESP = DFHRESP(LENGERR) DISPLAY 'L' END-IF",
        "    EXEC CICS RETURN END-EXEC.",
    )
)


def _ast_9():
    result = parse(SOURCE_8, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_xref_lists_no_condition_name_as_undefined_issue_594():
    report = XrefAnalyzer().analyze(_ast_9())
    assert report.undefined == []
    assert report.entry_for("NOTFND").references == []
    assert report.entry_for("WS-ST").references != []


def test_jnienvptr_is_a_special_register_issue_594():
    assert is_special_register("JNIENVPTR")


_TEMPLATE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BR3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  A PIC 9(5).
       01  B PIC 9(5).
       01  C PIC 9(5).
       01  R PIC 9(5).
       PROCEDURE DIVISION.
       MAIN.
{body}           STOP RUN.
"""


def _ast_10(body: str):  # type: ignore[no-untyped-def]
    result = parse(_TEMPLATE.format(body=body), recovery=FAIL_FAST, filename="br3.cbl")
    assert result.ast is not None and not result.errors
    return result.ast


def test_xref_does_not_read_the_giving_target_issue_495() -> None:
    report = XrefAnalyzer().analyze(_ast_10("           MULTIPLY A BY A GIVING C\n"))
    roles = {e.name: {r.role for r in e.references} for e in report.entries}
    assert roles["C"] == {"write"}
    assert "read" in roles["A"]


def _program_4(table_lines: list[str]) -> str:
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


def _parse_4(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="occkey.cbl")
    assert result.success, result.errors
    assert result.warnings == [], result.warnings
    return result


def test_xref_has_no_data_item_named_ascending_issue_542():
    xref = XrefAnalyzer().analyze(_parse_4(_program_4(TABLES)).ast)
    assert "ASCENDING" not in {entry.name for entry in xref.entries}


SOURCE_9 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. Q.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 IN-REC.
          05 IN-GRP.
             10 AMT PIC 9(5).
       01 OUT-REC.
          05 OUT-GRP.
             10 AMT PIC 9(5).
       01 SOLO-REC.
          05 SOLO PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE AMT OF IN-REC TO AMT OF OUT-GRP
           MOVE 'A' TO SOLO OF SOLO-REC
           STOP RUN.
"""


@pytest.fixture()
def tools(tmp_path: Path) -> CobolTools:
    (tmp_path / "Q.cbl").write_text(SOURCE_9)
    return CobolTools(Workspace(tmp_path))


@pytest.mark.parametrize(
    "name, line",
    [
        ("SOLO OF SOLO-REC", 12),
        ("SOLO IN SOLO-REC", 12),
        ("AMT OF OUT-REC", 10),
        ("AMT OF OUT-GRP", 10),
        ("AMT IN OUT-GRP OF OUT-REC", 10),
        ("AMT OF IN-REC", 7),
        ("amt  of   in-grp", 7),
    ],
)
def test_explain_symbol_resolves_qualified_names_issue_541(tools, name, line) -> None:
    answer = tools.explain_symbol(file="Q.cbl", name=name)["answer"]
    assert answer.get("found", True) is not False, answer
    (symbol,) = answer["symbols"]
    assert symbol["declared_at"]["line"] == line, answer


def test_wrong_or_misordered_qualifier_is_not_found_issue_541(tools) -> None:
    for name in ("AMT OF SOLO-REC", "AMT OF OUT-REC OF OUT-GRP"):
        answer = tools.explain_symbol(file="Q.cbl", name=name)["answer"]
        assert answer["found"] is False, name


def test_xref_entries_named_issue_541() -> None:
    report = XrefAnalyzer().analyze(parse(SOURCE_9, recovery=FAIL_FAST).ast)
    assert len(report.entries_named("AMT")) == 2
    (entry,) = report.entries_named("AMT IN OUT-REC")
    assert entry.qualified_name == "AMT OF OUT-GRP OF OUT-REC"
    assert report.entry_for("SOLO OF SOLO-REC") is report.entry_for("SOLO")
    assert "ancestors" not in entry.to_dict()


def _program_5(select: list[str], fd: list[str], ws: list[str]) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. P1.",
        "ENVIRONMENT DIVISION.",
        "INPUT-OUTPUT SECTION.",
        "FILE-CONTROL.",
        *select,
        "DATA DIVISION.",
        "FILE SECTION.",
        *fd,
        "WORKING-STORAGE SECTION.",
        *ws,
        "PROCEDURE DIVISION.",
        "MAIN.",
        "    OPEN I-O F1",
        "    READ F1 NEXT RECORD AT END CONTINUE END-READ",
        "    CLOSE F1",
        "    STOP RUN.",
    )
    return "".join(f"       {line}\n" for line in lines)


INDEXED = _program_5(
    [
        "    SELECT F1 ASSIGN TO DD1 ORGANIZATION INDEXED",
        "        ACCESS DYNAMIC RECORD KEY F1-KEY",
        "        ALTERNATE RECORD KEY F1-ALT WITH DUPLICATES",
        "        FILE STATUS WS-FS.",
    ],
    [
        "FD F1.",
        "01 F1-REC.",
        "   05 F1-KEY PIC X(5).",
        "   05 F1-ALT PIC X(5).",
        "   05 F1-DATA PIC X(5).",
    ],
    ["01 WS-FS PIC XX."],
)

RELATIVE = _program_5(
    [
        "    SELECT F1 ASSIGN TO DD1 ORGANIZATION RELATIVE",
        "        ACCESS DYNAMIC RELATIVE KEY WS-RRN",
        "        FILE STATUS WS-FS.",
    ],
    ["FD F1.", "01 F1-REC PIC X(10)."],
    ["01 WS-FS PIC XX.", "01 WS-RRN PIC 9(8) COMP."],
)

PADDED = _program_5(
    [
        "    SELECT F1 ASSIGN TO PRT",
        "        PADDING CHARACTER IS WS-PAD.",
    ],
    ["FD F1.", "01 F1-REC PIC X(10)."],
    ["01 WS-PAD PIC X.", "01 WS-UNUSED PIC X."],
)


def _ast_11(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def _ref_count(source: str, name: str) -> int:
    return len(XrefAnalyzer().analyze(_ast_11(source)).entry_for(name).references)


def test_xref_records_record_and_alternate_keys_issues_549_556():
    assert _ref_count(INDEXED, "F1-KEY") == 1
    assert _ref_count(INDEXED, "F1-ALT") == 1
    assert _ref_count(INDEXED, "WS-FS") == 1


def test_xref_records_relative_key_issues_549_556():
    assert _ref_count(RELATIVE, "WS-RRN") == 1


def test_xref_records_padding_character_item_issues_549_556():
    assert _ref_count(PADDED, "WS-PAD") == 1
