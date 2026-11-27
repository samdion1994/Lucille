"""Structural diff: determinism, program level, procedures and sections."""

from __future__ import annotations

import json

from lucille.cobol.analysis.ast_diff import ProgramDiffer
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import CobolDivision, CobolParagraph, CobolProgram
from tests.cobol.unit.analysis.ast_diff._helpers import _WS, _diff, _of_kind, _program

# ---------------------------------------------------------------------------
# Identical programs / determinism
# ---------------------------------------------------------------------------


def test_identical_programs_produce_no_changes():
    source = _program(
        "       MAIN-PARA.\n"
        "           PERFORM INIT-PARA\n"
        "           MOVE 1 TO WS-A\n"
        "           STOP RUN.\n"
        "       INIT-PARA.\n"
        "           MOVE SPACES TO WS-B.\n",
        data=_WS,
    )
    report = _diff(source, source)

    assert report.changes == []
    assert report.change_count == 0
    assert report.has_changes is False
    assert report.old_program == "DIFFPROG"
    assert report.new_program == "DIFFPROG"


def test_reformatting_alone_is_not_a_change():
    """Extra blank lines / indentation shift every source line, nothing else."""
    old = _program(
        "       MAIN-PARA.\n           MOVE 1 TO WS-A\n           STOP RUN.\n",
        data=_WS,
    )
    new = _program(
        "\n       MAIN-PARA.\n\n            MOVE 1 TO WS-A\n\n            STOP RUN.\n",
        data=_WS,
    )
    report = _diff(old, new)

    assert report.changes == []


def test_diffing_the_same_pair_twice_is_byte_identical():
    old = _program(
        "       MAIN-PARA.\n"
        "           PERFORM ONE-PARA\n"
        "           CALL 'SUBA'\n"
        "           STOP RUN.\n"
        "       ONE-PARA.\n"
        "           MOVE 1 TO WS-A.\n"
        "       TWO-PARA.\n"
        "           MOVE 2 TO WS-A.\n",
        data=_WS,
    )
    new = _program(
        "       MAIN-PARA.\n"
        "           PERFORM TWO-PARA\n"
        "           CALL 'SUBB'\n"
        "           STOP RUN.\n"
        "       TWO-PARA.\n"
        "           MOVE 2 TO WS-A.\n"
        "       THREE-PARA.\n"
        "           MOVE 3 TO WS-B.\n",
        data=_WS,
        program_id="OTHERPRG",
    )

    first = _diff(old, new).to_dict()
    second = _diff(old, new).to_dict()

    assert first == second
    assert json.dumps(first) == json.dumps(second)


def test_changes_are_sorted_by_category_then_symbol_then_kind():
    old = _program(
        "       MAIN-PARA.\n           MOVE 1 TO WS-A\n           STOP RUN.\n",
        data=_WS,
    )
    new = _program(
        "       MAIN-PARA.\n           MOVE 2 TO WS-B\n           STOP RUN.\n"
        "       EXTRA-PARA.\n           MOVE 3 TO WS-A.\n",
        data=(
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-A             PIC 9(7).\n"
            "       01  WS-B             PIC X(10).\n"
        ),
        program_id="RENAMED",
    )
    report = _diff(old, new)

    keys = [(change.category, change.symbol, change.kind) for change in report.changes]
    assert keys == sorted(keys)
    assert {change.category for change in report.changes} >= {
        "data",
        "procedure",
        "program",
    }


# ---------------------------------------------------------------------------
# Program level
# ---------------------------------------------------------------------------


def test_program_id_changed():
    old = _program("       MAIN-PARA.\n           STOP RUN.\n", program_id="ALPHA")
    new = _program("       MAIN-PARA.\n           STOP RUN.\n", program_id="BETA")
    report = _diff(old, new)

    changes = _of_kind(report, "program-id-changed")
    assert len(changes) == 1
    assert changes[0].category == "program"
    assert changes[0].old == "ALPHA"
    assert changes[0].new == "BETA"
    assert "ALPHA" in changes[0].detail and "BETA" in changes[0].detail


def test_program_id_case_change_is_not_a_change():
    old = _program("       MAIN-PARA.\n           STOP RUN.\n", program_id="ALPHA")
    new = _program("       MAIN-PARA.\n           STOP RUN.\n", program_id="Alpha")
    assert _of_kind(_diff(old, new), "program-id-changed") == []


def test_division_added_and_removed():
    old = _program("       MAIN-PARA.\n           STOP RUN.\n")
    new = _program("       MAIN-PARA.\n           STOP RUN.\n", data=_WS)

    added = _of_kind(_diff(old, new), "division-added")
    assert [change.symbol for change in added] == ["DATA DIVISION"]

    removed = _of_kind(_diff(new, old), "division-removed")
    assert [change.symbol for change in removed] == ["DATA DIVISION"]


def test_procedure_division_using_changed():
    template = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. USINGPRG.\n"
        "       DATA DIVISION.\n"
        "       LINKAGE SECTION.\n"
        "       01  L-A PIC X.\n"
        "       01  L-B PIC X.\n"
        "       PROCEDURE DIVISION USING {params}.\n"
        "       MAIN-PARA.\n"
        "           GOBACK.\n"
    )
    report = _diff(template.format(params="L-A"), template.format(params="L-A L-B"))

    changes = _of_kind(report, "procedure-using-changed")
    assert len(changes) == 1
    assert changes[0].old == "L-A"
    assert changes[0].new == "L-A, L-B"


# ---------------------------------------------------------------------------
# Procedures: rename, move, add, remove
# ---------------------------------------------------------------------------


_RENAME_BODY = (
    "       MAIN-PARA.\n"
    "           PERFORM {target}\n"
    "           STOP RUN.\n"
    "       {name}.\n"
    "           MOVE 1 TO WS-A\n"
    "           MOVE SPACES TO WS-B\n"
    "           ADD 1 TO WS-A.\n"
)


def test_pure_rename_is_a_rename_not_add_plus_remove():
    old = _program(
        _RENAME_BODY.format(name="OLD-NAME-PARA", target="OLD-NAME-PARA"), data=_WS
    )
    new = _program(
        _RENAME_BODY.format(name="NEW-NAME-PARA", target="NEW-NAME-PARA"), data=_WS
    )
    report = _diff(old, new)

    renames = _of_kind(report, "paragraph-renamed")
    assert len(renames) == 1
    assert renames[0].old == "OLD-NAME-PARA"
    assert renames[0].new == "NEW-NAME-PARA"
    assert renames[0].symbol == "NEW-NAME-PARA"
    assert renames[0].category == "procedure"

    assert _of_kind(report, "paragraph-added") == []
    assert _of_kind(report, "paragraph-removed") == []
    # The renamed paragraph's own body did not change.
    assert [c.symbol for c in _of_kind(report, "paragraph-body-changed")] == [
        "MAIN-PARA"
    ]


def test_renamed_paragraph_keeps_its_source_locations():
    old = _program(
        _RENAME_BODY.format(name="OLD-NAME-PARA", target="OLD-NAME-PARA"), data=_WS
    )
    new = _program(
        "\n\n" + _RENAME_BODY.format(name="NEW-NAME-PARA", target="NEW-NAME-PARA"),
        data=_WS,
    )
    change = _of_kind(_diff(old, new), "paragraph-renamed")[0]

    assert change.old_location is not None
    assert change.new_location is not None
    assert change.new_location.line > change.old_location.line


def test_empty_bodies_never_rename_match():
    """Two empty paragraphs are no evidence of a rename (ratio would be 1.0)."""
    old = _program(
        "       MAIN-PARA.\n           STOP RUN.\n       OLD-STUB.\n           EXIT.\n"
    )
    new = _program(
        "       MAIN-PARA.\n           STOP RUN.\n       NEW-STUB.\n           EXIT.\n"
    )
    report = _diff(old, new)

    # EXIT is a statement, so these stubs are not literally empty -- but they
    # are identical, so the rename must be *found*, not refused.
    assert [c.new for c in _of_kind(report, "paragraph-renamed")] == ["NEW-STUB"]


def test_truly_empty_bodies_are_reported_as_add_plus_remove():
    loc = SourceLocation(1, 1)
    old = CobolProgram("EMPTYP", loc)
    new = CobolProgram("EMPTYP", loc)
    for program, name in ((old, "OLD-EMPTY"), (new, "NEW-EMPTY")):
        division = CobolDivision("PROCEDURE", loc)
        division.add_paragraph(CobolParagraph(name, SourceLocation(10, 8)))
        program.add_division(division)

    report = ProgramDiffer().diff(old, new)

    assert _of_kind(report, "paragraph-renamed") == []
    assert [c.new for c in _of_kind(report, "paragraph-added")] == ["NEW-EMPTY"]
    assert [c.old for c in _of_kind(report, "paragraph-removed")] == ["OLD-EMPTY"]


def test_reorder_is_a_move_not_a_body_change():
    old = _program(
        "       MAIN-PARA.\n"
        "           PERFORM A-PARA\n"
        "           PERFORM B-PARA\n"
        "           STOP RUN.\n"
        "       A-PARA.\n"
        "           MOVE 1 TO WS-A.\n"
        "       B-PARA.\n"
        "           MOVE 2 TO WS-A.\n",
        data=_WS,
    )
    new = _program(
        "       MAIN-PARA.\n"
        "           PERFORM A-PARA\n"
        "           PERFORM B-PARA\n"
        "           STOP RUN.\n"
        "       B-PARA.\n"
        "           MOVE 2 TO WS-A.\n"
        "       A-PARA.\n"
        "           MOVE 1 TO WS-A.\n",
        data=_WS,
    )
    report = _diff(old, new)

    moved = _of_kind(report, "paragraph-moved")
    assert len(moved) == 1
    assert moved[0].symbol in {"A-PARA", "B-PARA"}
    assert moved[0].old != moved[0].new
    assert "position" in moved[0].detail

    assert _of_kind(report, "paragraph-body-changed") == []
    assert _of_kind(report, "paragraph-added") == []
    assert _of_kind(report, "paragraph-removed") == []


def test_inserting_a_paragraph_does_not_report_everything_after_it_as_moved():
    old = _program(
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       A-PARA.\n           MOVE 1 TO WS-A.\n"
        "       B-PARA.\n           MOVE 2 TO WS-A.\n",
        data=_WS,
    )
    new = _program(
        "       NEW-FIRST.\n           MOVE 9 TO WS-A.\n"
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       A-PARA.\n           MOVE 1 TO WS-A.\n"
        "       B-PARA.\n           MOVE 2 TO WS-A.\n",
        data=_WS,
    )
    report = _diff(old, new)

    assert [c.new for c in _of_kind(report, "paragraph-added")] == ["NEW-FIRST"]
    assert _of_kind(report, "paragraph-moved") == []


def test_added_and_removed_paragraphs():
    old = _program(
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       GONE-PARA.\n           MOVE 1 TO WS-A\n           ADD 1 TO WS-A.\n",
        data=_WS,
    )
    new = _program(
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       FRESH-PARA.\n"
        "           DISPLAY 'HI'\n"
        "           MOVE SPACES TO WS-B.\n",
        data=_WS,
    )
    report = _diff(old, new)

    assert [c.symbol for c in _of_kind(report, "paragraph-added")] == ["FRESH-PARA"]
    assert [c.symbol for c in _of_kind(report, "paragraph-removed")] == ["GONE-PARA"]
    assert _of_kind(report, "paragraph-renamed") == []


def test_near_miss_rename_is_reported_as_add_plus_remove_with_a_caveat():
    old = _program(
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       GONE-PARA.\n           MOVE 1 TO WS-A\n           ADD 1 TO WS-A.\n",
        data=_WS,
    )
    new = _program(
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       FRESH-PARA.\n"
        "           DISPLAY 'HI'\n"
        "           MOVE SPACES TO WS-B.\n",
        data=_WS,
    )
    report = _diff(old, new)

    assert any("below the 0.80 rename threshold" in caveat for caveat in report.caveats)
    assert any("GONE-PARA" in caveat for caveat in report.caveats)


def test_rename_threshold_is_configurable():
    body = (
        "       MAIN-PARA.\n           STOP RUN.\n"
        "       {name}.\n"
        "           MOVE 1 TO WS-A\n"
        "           MOVE 2 TO WS-A\n"
        "           MOVE 3 TO WS-A\n"
        "           MOVE 4 TO WS-A\n"
        "           {last}.\n"
    )
    old = _program(body.format(name="OLD-WORK", last="MOVE 5 TO WS-A"), data=_WS)
    new = _program(body.format(name="NEW-WORK", last="MOVE 9 TO WS-B"), data=_WS)

    lenient = _diff(old, new, rename_threshold=0.5)
    assert [c.new for c in _of_kind(lenient, "paragraph-renamed")] == ["NEW-WORK"]
    # A renamed paragraph whose body also changed reports both facts.
    assert [c.symbol for c in _of_kind(lenient, "paragraph-body-changed")] == [
        "NEW-WORK"
    ]

    strict = _diff(old, new, rename_threshold=1.0)
    assert _of_kind(strict, "paragraph-renamed") == []
    assert [c.symbol for c in _of_kind(strict, "paragraph-added")] == ["NEW-WORK"]
    assert [c.symbol for c in _of_kind(strict, "paragraph-removed")] == ["OLD-WORK"]


def test_default_rename_threshold_is_documented_value():
    assert ProgramDiffer().rename_threshold == 0.8


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


_SECTION_PROGRAM = (
    "       {first} SECTION.\n"
    "       MAIN-PARA.\n"
    "           PERFORM WORK-PARA\n"
    "           STOP RUN.\n"
    "       {second} SECTION.\n"
    "       WORK-PARA.\n"
    "           MOVE 1 TO WS-A\n"
    "           MOVE SPACES TO WS-B.\n"
)


def test_section_added_and_removed():
    old = _program(
        "       ONLY-SECT SECTION.\n       MAIN-PARA.\n           STOP RUN.\n",
        data=_WS,
    )
    new = _program(
        "       ONLY-SECT SECTION.\n"
        "       MAIN-PARA.\n"
        "           STOP RUN.\n"
        "       EXTRA-SECT SECTION.\n"
        "       EXTRA-PARA.\n"
        "           MOVE 1 TO WS-A.\n",
        data=_WS,
    )
    report = _diff(old, new)

    assert [c.symbol for c in _of_kind(report, "section-added")] == ["EXTRA-SECT"]
    assert [c.symbol for c in _of_kind(_diff(new, old), "section-removed")] == [
        "EXTRA-SECT"
    ]


def test_section_renamed_by_fingerprint():
    old = _program(
        _SECTION_PROGRAM.format(first="MAIN-SECT", second="OLD-SECT"), data=_WS
    )
    new = _program(
        _SECTION_PROGRAM.format(first="MAIN-SECT", second="NEW-SECT"), data=_WS
    )
    report = _diff(old, new)

    renames = _of_kind(report, "section-renamed")
    assert [(c.old, c.new) for c in renames] == [("OLD-SECT", "NEW-SECT")]
    assert _of_kind(report, "section-added") == []
    assert _of_kind(report, "section-removed") == []


def test_section_body_changed_is_reported_for_the_section_too():
    old = _program(
        _SECTION_PROGRAM.format(first="MAIN-SECT", second="WORK-SECT"), data=_WS
    )
    new = _program(
        (
            "       MAIN-SECT SECTION.\n"
            "       MAIN-PARA.\n"
            "           PERFORM WORK-PARA\n"
            "           STOP RUN.\n"
            "       WORK-SECT SECTION.\n"
            "       WORK-PARA.\n"
            "           MOVE 2 TO WS-A\n"
            "           MOVE SPACES TO WS-B.\n"
        ),
        data=_WS,
    )
    report = _diff(old, new)

    assert [c.symbol for c in _of_kind(report, "section-body-changed")] == ["WORK-SECT"]
    assert "WORK-PARA" in [c.symbol for c in _of_kind(report, "paragraph-body-changed")]


def test_paragraph_moved_between_sections_is_reported_as_a_move():
    old = _program(
        "       A-SECT SECTION.\n"
        "       SHARED-PARA.\n"
        "           MOVE 1 TO WS-A.\n"
        "       B-SECT SECTION.\n"
        "       OTHER-PARA.\n"
        "           STOP RUN.\n",
        data=_WS,
    )
    new = _program(
        "       A-SECT SECTION.\n"
        "       OTHER-PARA.\n"
        "           STOP RUN.\n"
        "       B-SECT SECTION.\n"
        "       SHARED-PARA.\n"
        "           MOVE 1 TO WS-A.\n",
        data=_WS,
    )
    report = _diff(old, new)

    moved = {c.symbol for c in _of_kind(report, "paragraph-moved")}
    assert "SHARED-PARA" in moved
    assert any("section" in c.detail for c in _of_kind(report, "paragraph-moved"))
