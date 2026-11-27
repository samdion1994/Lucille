"""Structural diff: statement and data-item changes."""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.ast_diff import DiffReport
from tests.cobol.unit.analysis.ast_diff._helpers import (
    _WS,
    _diff,
    _kinds,
    _of_kind,
    _program,
)

# ---------------------------------------------------------------------------
# Statements
# ---------------------------------------------------------------------------


def _statement_diff(old_body: str, new_body: str) -> DiffReport:
    return _diff(
        _program(f"       MAIN-PARA.\n{old_body}", data=_WS),
        _program(f"       MAIN-PARA.\n{new_body}", data=_WS),
    )


def test_changed_perform_target():
    report = _statement_diff(
        "           PERFORM ONE-PARA\n           STOP RUN.\n"
        "       ONE-PARA.\n           MOVE 1 TO WS-A.\n"
        "       TWO-PARA.\n           MOVE 2 TO WS-B.\n",
        "           PERFORM TWO-PARA\n           STOP RUN.\n"
        "       ONE-PARA.\n           MOVE 1 TO WS-A.\n"
        "       TWO-PARA.\n           MOVE 2 TO WS-B.\n",
    )

    changes = _of_kind(report, "perform-target-changed")
    assert len(changes) == 1
    assert changes[0].symbol == "MAIN-PARA"
    assert changes[0].old == "PERFORM ONE-PARA"
    assert changes[0].new == "PERFORM TWO-PARA"
    assert _of_kind(report, "statement-changed") == []


def test_set_up_to_down_is_a_change_with_distinct_text():
    # #274: both sides used to render as "SET WS-A TO 1".
    report = _statement_diff(
        "           SET WS-A UP BY 1\n           STOP RUN.\n",
        "           SET WS-A DOWN BY 1\n           STOP RUN.\n",
    )

    changes = _of_kind(report, "statement-changed")
    assert len(changes) == 1
    assert changes[0].old == "SET WS-A UP BY 1"
    assert changes[0].new == "SET WS-A DOWN BY 1"


def test_perform_varying_from_change_has_distinct_text():
    tail = "           STOP RUN.\n       P2.\n           CONTINUE.\n"
    report = _statement_diff(
        "           PERFORM P2 VARYING WS-A FROM 1 BY 1 UNTIL WS-A > 3\n" + tail,
        "           PERFORM P2 VARYING WS-A FROM 2 BY 1 UNTIL WS-A > 3\n" + tail,
    )

    changes = _of_kind(report, "statement-changed")
    assert len(changes) == 1
    assert changes[0].old == "PERFORM P2 VARYING WS-A FROM 1 BY 1 UNTIL WS-A > 3"
    assert changes[0].new == "PERFORM P2 VARYING WS-A FROM 2 BY 1 UNTIL WS-A > 3"


def test_compute_rounded_change_has_distinct_text():
    report = _statement_diff(
        "           COMPUTE WS-A = WS-A / 3\n           STOP RUN.\n",
        "           COMPUTE WS-A ROUNDED = WS-A / 3\n           STOP RUN.\n",
    )

    changes = _of_kind(report, "statement-changed")
    assert len(changes) == 1
    assert changes[0].old == "COMPUTE WS-A = WS-A / 3"
    assert changes[0].new == "COMPUTE WS-A ROUNDED = WS-A / 3"


def test_changed_call_target():
    report = _statement_diff(
        "           CALL 'SUBA' USING WS-A\n           STOP RUN.\n",
        "           CALL 'SUBB' USING WS-A\n           STOP RUN.\n",
    )

    changes = _of_kind(report, "call-target-changed")
    assert len(changes) == 1
    assert "SUBA" in (changes[0].old or "")
    assert "SUBB" in (changes[0].new or "")


def test_changed_call_arguments():
    report = _statement_diff(
        "           CALL 'SUBA' USING WS-A\n           STOP RUN.\n",
        "           CALL 'SUBA' USING WS-A WS-B\n           STOP RUN.\n",
    )

    assert len(_of_kind(report, "call-arguments-changed")) == 1
    assert _of_kind(report, "call-target-changed") == []


def test_static_to_dynamic_call_is_a_call_target_change():
    # #316: CALL 'WS-A' and CALL WS-A share called_program; only is_dynamic
    # tells them apart, and it was left out of the signature.
    report = _statement_diff(
        "           CALL 'WS-A' USING WS-B\n           STOP RUN.\n",
        "           CALL WS-A USING WS-B\n           STOP RUN.\n",
    )

    changes = _of_kind(report, "call-target-changed")
    assert len(changes) == 1
    assert changes[0].old == "CALL 'WS-A'"
    assert changes[0].new == "CALL WS-A"
    assert _of_kind(report, "call-arguments-changed") == []


def test_unstring_delimited_by_all_is_a_change():
    # #316: DELIMITED BY ALL ',' lives only in delimiter_all.
    report = _statement_diff(
        "           UNSTRING WS-B DELIMITED BY ',' INTO WS-A\n           STOP RUN.\n",
        "           UNSTRING WS-B DELIMITED BY ALL ',' INTO WS-A\n"
        "           STOP RUN.\n",
    )

    changes = _of_kind(report, "statement-changed")
    assert len(changes) == 1
    assert changes[0].old == 'UNSTRING WS-B DELIMITED BY "," INTO WS-A'
    assert changes[0].new == 'UNSTRING WS-B DELIMITED BY ALL "," INTO WS-A'


def test_changed_move_target_and_source():
    target_changed = _statement_diff(
        "           MOVE 1 TO WS-A\n           STOP RUN.\n",
        "           MOVE 1 TO WS-B\n           STOP RUN.\n",
    )
    assert len(_of_kind(target_changed, "move-target-changed")) == 1

    source_changed = _statement_diff(
        "           MOVE 1 TO WS-A\n           STOP RUN.\n",
        "           MOVE 2 TO WS-A\n           STOP RUN.\n",
    )
    assert len(_of_kind(source_changed, "move-source-changed")) == 1


def test_changed_if_condition_is_a_condition_change_not_a_rewrite():
    report = _statement_diff(
        "           IF WS-A > 5\n"
        "              MOVE 1 TO WS-A\n"
        "           END-IF\n"
        "           STOP RUN.\n",
        "           IF WS-A > 9\n"
        "              MOVE 1 TO WS-A\n"
        "           END-IF\n"
        "           STOP RUN.\n",
    )

    changes = _of_kind(report, "condition-changed")
    assert len(changes) == 1
    assert "IF" in changes[0].detail
    # The unchanged statement inside the THEN arm is not reported.
    assert _of_kind(report, "statement-added") == []
    assert _of_kind(report, "statement-removed") == []


def test_change_inside_a_branch_is_reported_at_the_branch_it_lives_in():
    report = _statement_diff(
        "           IF WS-A > 5\n"
        "              MOVE 1 TO WS-A\n"
        "           ELSE\n"
        "              MOVE 2 TO WS-A\n"
        "           END-IF\n"
        "           STOP RUN.\n",
        "           IF WS-A > 5\n"
        "              MOVE 1 TO WS-A\n"
        "           ELSE\n"
        "              MOVE 3 TO WS-A\n"
        "           END-IF\n"
        "           STOP RUN.\n",
    )

    changes = _of_kind(report, "move-source-changed")
    assert len(changes) == 1
    assert "IF/ELSE" in changes[0].detail


def test_changed_perform_until_condition():
    report = _statement_diff(
        "           PERFORM UNTIL WS-A > 5\n"
        "              ADD 1 TO WS-A\n"
        "           END-PERFORM\n"
        "           STOP RUN.\n",
        "           PERFORM UNTIL WS-A > 9\n"
        "              ADD 1 TO WS-A\n"
        "           END-PERFORM\n"
        "           STOP RUN.\n",
    )

    changes = _of_kind(report, "condition-changed")
    assert len(changes) == 1
    assert "PERFORM UNTIL" in changes[0].detail


def test_changed_evaluate_when_selector():
    report = _statement_diff(
        "           EVALUATE WS-A\n"
        "              WHEN 1\n"
        "                 MOVE 1 TO WS-B\n"
        "              WHEN OTHER\n"
        "                 MOVE 2 TO WS-B\n"
        "           END-EVALUATE\n"
        "           STOP RUN.\n",
        "           EVALUATE WS-A\n"
        "              WHEN 7\n"
        "                 MOVE 1 TO WS-B\n"
        "              WHEN OTHER\n"
        "                 MOVE 2 TO WS-B\n"
        "           END-EVALUATE\n"
        "           STOP RUN.\n",
    )

    changes = _of_kind(report, "condition-changed")
    assert len(changes) == 1
    assert "WHEN" in changes[0].detail


@pytest.mark.parametrize(
    ("old_selector", "new_selector"),
    [
        ("SPACES", "'SPACES'"),  # figurative vs. quoted literal (#313)
        ("WS-B", "'WS-B'"),  # data name vs. quoted literal
    ],
)
def test_figurative_or_identifier_selector_to_quoted_literal_is_a_change(
    old_selector: str, new_selector: str
):
    def body(selector: str) -> str:
        return (
            "           EVALUATE WS-B\n"
            f"              WHEN {selector}\n"
            "                 MOVE 1 TO WS-A\n"
            "           END-EVALUATE\n"
            "           STOP RUN.\n"
        )

    report = _statement_diff(body(old_selector), body(new_selector))

    changes = _of_kind(report, "condition-changed")
    assert len(changes) == 1, _kinds(report)
    assert "WHEN" in changes[0].detail


def test_changed_goto_target():
    report = _statement_diff(
        "           GO TO ONE-PARA.\n"
        "       ONE-PARA.\n           MOVE 1 TO WS-A.\n"
        "       TWO-PARA.\n           MOVE 2 TO WS-B.\n",
        "           GO TO TWO-PARA.\n"
        "       ONE-PARA.\n           MOVE 1 TO WS-A.\n"
        "       TWO-PARA.\n           MOVE 2 TO WS-B.\n",
    )

    assert len(_of_kind(report, "goto-target-changed")) == 1


def test_added_and_removed_statements():
    report = _statement_diff(
        "           MOVE 1 TO WS-A\n           STOP RUN.\n",
        "           MOVE 1 TO WS-A\n           DISPLAY 'DONE'\n           STOP RUN.\n",
    )

    added = _of_kind(report, "statement-added")
    assert len(added) == 1
    assert "DISPLAY" in (added[0].new or "")
    assert added[0].symbol == "MAIN-PARA"

    reverse = _statement_diff(
        "           MOVE 1 TO WS-A\n           DISPLAY 'DONE'\n           STOP RUN.\n",
        "           MOVE 1 TO WS-A\n           STOP RUN.\n",
    )
    removed = _of_kind(reverse, "statement-removed")
    assert len(removed) == 1
    assert "DISPLAY" in (removed[0].old or "")


def test_replaced_statement_of_a_different_verb_is_add_plus_remove():
    report = _statement_diff(
        "           MOVE 1 TO WS-A\n           STOP RUN.\n",
        "           ADD 1 TO WS-A\n           STOP RUN.\n",
    )

    assert len(_of_kind(report, "statement-added")) == 1
    assert len(_of_kind(report, "statement-removed")) == 1
    assert _of_kind(report, "statement-changed") == []


def test_generic_statement_change_falls_back_to_statement_changed():
    report = _statement_diff(
        "           DISPLAY 'ONE'\n           STOP RUN.\n",
        "           DISPLAY 'TWO'\n           STOP RUN.\n",
    )

    changes = _of_kind(report, "statement-changed")
    assert len(changes) == 1
    assert "ONE" in (changes[0].old or "")
    assert "TWO" in (changes[0].new or "")


def test_generic_statement_clause_change_is_not_missed():
    # The rendered summary of STRING / READ omits INTO; the change must
    # still be reported, while a nested AT END body stays compared apart.
    report = _statement_diff(
        "           STRING 'X' DELIMITED BY SIZE INTO WS-B\n           STOP RUN.\n",
        "           STRING 'X' DELIMITED BY SIZE INTO WS-A\n           STOP RUN.\n",
    )
    assert len(_of_kind(report, "statement-changed")) == 1

    report = _statement_diff(
        "           STRING 'X' DELIMITED BY SIZE INTO WS-B\n"
        "               ON OVERFLOW DISPLAY 'A'\n"
        "           END-STRING\n           STOP RUN.\n",
        "           STRING 'X' DELIMITED BY SIZE INTO WS-B\n"
        "               ON OVERFLOW DISPLAY 'B'\n"
        "           END-STRING\n           STOP RUN.\n",
    )
    changes = _of_kind(report, "statement-changed")
    assert [change.old for change in changes] == ['DISPLAY "A"']


# ---------------------------------------------------------------------------
# Data items
# ---------------------------------------------------------------------------


def _data_diff(old_data: str, new_data: str) -> DiffReport:
    body = "       MAIN-PARA.\n           STOP RUN.\n"
    return _diff(_program(body, data=old_data), _program(body, data=new_data))


def test_picture_changed():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n       01  WS-A PIC X(5).\n",
        "       WORKING-STORAGE SECTION.\n       01  WS-A PIC X(9).\n",
    )

    changes = _of_kind(report, "picture-changed")
    assert len(changes) == 1
    assert changes[0].category == "data"
    assert changes[0].symbol == "WS-A"
    assert changes[0].old == "X(5)"
    assert changes[0].new == "X(9)"


def test_equivalent_picture_spellings_are_not_a_change():
    # `X(2)` and `XX` (and `S9(3)V9(2)` / `S999V99`) are one PICTURE; a
    # rewrite from one spelling to the other used to read as picture-changed.
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(2).\n"
        "       01  WS-B PIC S9(3)V9(2).\n"
        "       01  WS-C PIC 9(4).\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC XX.\n"
        "       01  WS-B PIC S999V99.\n"
        "       01  WS-C PIC 9(5).\n",
    )

    changes = _of_kind(report, "picture-changed")
    assert [(c.symbol, c.old, c.new) for c in changes] == [("WS-C", "9(4)", "9(5)")]


def test_usage_synonyms_are_not_a_change():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC S9(5) COMP-3.\n"
        "       01  WS-B PIC S9(4) COMP.\n"
        "       01  WS-C PIC S9(4) COMPUTATIONAL-4.\n"
        "       01  WS-D PIC S9(4) COMP.\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC S9(5) PACKED-DECIMAL.\n"
        "       01  WS-B PIC S9(4) BINARY.\n"
        "       01  WS-C PIC S9(4) COMP.\n"
        "       01  WS-D PIC S9(4) COMP-5.\n",
    )

    # COMP-5 is not truncated to its PICTURE, so COMP -> COMP-5 is real.
    changes = _of_kind(report, "usage-changed")
    assert [(c.symbol, c.old, c.new) for c in changes] == [("WS-D", "COMP", "COMP-5")]


def test_usage_level_and_value_changed():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-GRP.\n"
        "           05  WS-A PIC 9(5) VALUE 1.\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-GRP.\n"
        "           03  WS-A PIC 9(5) COMP-3 VALUE 2.\n",
    )

    assert [c.symbol for c in _of_kind(report, "usage-changed")] == ["WS-GRP.WS-A"]
    assert [c.symbol for c in _of_kind(report, "level-changed")] == ["WS-GRP.WS-A"]
    assert [c.symbol for c in _of_kind(report, "value-changed")] == ["WS-GRP.WS-A"]


def test_occurs_changed():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-TAB.\n"
        "           05  WS-ENT OCCURS 5 TIMES PIC 9(3).\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-TAB.\n"
        "           05  WS-ENT OCCURS 10 TIMES PIC 9(3).\n",
    )

    changes = _of_kind(report, "occurs-changed")
    assert len(changes) == 1
    assert changes[0].old == "5..5"
    assert changes[0].new == "10..10"


def test_redefines_retargeted():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(10).\n"
        "       01  WS-B PIC X(10).\n"
        "       01  WS-C REDEFINES WS-A PIC 9(10).\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(10).\n"
        "       01  WS-B PIC X(10).\n"
        "       01  WS-C REDEFINES WS-B PIC 9(10).\n",
    )

    changes = _of_kind(report, "redefines-changed")
    assert len(changes) == 1
    assert changes[0].old == "WS-A"
    assert changes[0].new == "WS-B"


def test_data_item_added_and_removed():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n       01  WS-A PIC X(5).\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(5).\n"
        "       01  WS-NEW PIC 9(4).\n",
    )
    assert [c.symbol for c in _of_kind(report, "data-item-added")] == ["WS-NEW"]

    reverse = _data_diff(
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(5).\n"
        "       01  WS-NEW PIC 9(4).\n",
        "       WORKING-STORAGE SECTION.\n       01  WS-A PIC X(5).\n",
    )
    assert [c.symbol for c in _of_kind(reverse, "data-item-removed")] == ["WS-NEW"]


def test_level_88_condition_names_are_compared():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-FLAG PIC X.\n"
        "           88  WS-FLAG-ON  VALUE 'Y'.\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-FLAG PIC X.\n"
        "           88  WS-FLAG-ON  VALUE 'T'.\n"
        "           88  WS-FLAG-OFF VALUE 'N'.\n",
    )

    changed = _of_kind(report, "condition-value-changed")
    assert [c.symbol for c in changed] == ["WS-FLAG.WS-FLAG-ON"]
    assert [c.symbol for c in _of_kind(report, "condition-name-added")] == [
        "WS-FLAG.WS-FLAG-OFF"
    ]


def test_data_section_added_and_removed():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n       01  WS-A PIC X(5).\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(5).\n"
        "       LINKAGE SECTION.\n"
        "       01  L-A PIC X(5).\n",
    )

    assert [c.symbol for c in _of_kind(report, "data-section-added")] == [
        "LINKAGE SECTION"
    ]
    reverse = _data_diff(
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC X(5).\n"
        "       LINKAGE SECTION.\n"
        "       01  L-A PIC X(5).\n",
        "       WORKING-STORAGE SECTION.\n       01  WS-A PIC X(5).\n",
    )
    assert [c.symbol for c in _of_kind(reverse, "data-section-removed")] == [
        "LINKAGE SECTION"
    ]


def test_same_name_in_two_sections_is_not_confused():
    """The key is section-qualified, so LINKAGE:WS-A is not WORKING-STORAGE:WS-A."""
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n       01  SHARED-NAME PIC X(5).\n",
        "       LINKAGE SECTION.\n       01  SHARED-NAME PIC X(5).\n",
    )

    assert [c.symbol for c in _of_kind(report, "data-item-added")] == ["SHARED-NAME"]
    assert [c.symbol for c in _of_kind(report, "data-item-removed")] == ["SHARED-NAME"]
    assert _of_kind(report, "picture-changed") == []


def test_sign_and_flag_clause_changes_are_not_silently_ignored():
    report = _data_diff(
        "       WORKING-STORAGE SECTION.\n       01  WS-A PIC S9(5) SIGN IS LEADING.\n",
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-A PIC S9(5) SIGN IS TRAILING SEPARATE CHARACTER.\n",
    )

    assert len(_of_kind(report, "sign-changed")) == 1
