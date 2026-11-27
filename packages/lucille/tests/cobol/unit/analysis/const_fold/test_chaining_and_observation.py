"""ConstantFolder: PERFORM chaining, observation points, loop variables, aliasing and the walk budget."""

from __future__ import annotations

from lucille.cobol.analysis.const_fold import ConstantFolder
from lucille.cobol.layout.program import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.const_fold._helpers import _fold


class TestPerformChaining:
    def test_simple_perform_paragraph_is_walked_inline(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           PERFORM HELPER.\n"
            "           DISPLAY WS-A.\n"
            "       HELPER.\n"
            "           ADD 10 TO WS-A.\n"
        )
        assert fold.known == {"WS-A": "15"}

    def test_sequential_perform_of_the_same_paragraph_walks_both_times(self):
        # Pins the `visiting` add/discard lifetime: a paragraph performed
        # twice in a row (not a cycle -- the second PERFORM starts only
        # after the first has fully returned) must be walked both times,
        # not skipped the second time as if it were still "in progress".
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 0 TO WS-A.\n"
            "           PERFORM HELPER.\n"
            "           PERFORM HELPER.\n"
            "           DISPLAY WS-A.\n"
            "       HELPER.\n"
            "           ADD 10 TO WS-A.\n"
        )
        assert fold.known == {"WS-A": "20"}

    def test_perform_thru_walks_the_full_range(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           PERFORM STEP-ONE THRU STEP-TWO.\n"
            "           DISPLAY WS-A.\n"
            "       STEP-ONE.\n"
            "           ADD 10 TO WS-A.\n"
            "       STEP-TWO.\n"
            "           ADD 1 TO WS-A.\n"
        )
        assert fold.known == {"WS-A": "16"}

    def test_inline_perform_until_is_still_a_loop(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           PERFORM HELPER UNTIL WS-FLAG = 'Y'.\n"
            "           DISPLAY WS-A.\n"
            "       HELPER.\n"
            "           MOVE 99 TO WS-A.\n"
            "           MOVE 'Y' TO WS-FLAG.\n"
        )
        assert fold.known == {}

    def test_non_looping_perform_cycle_does_not_infinite_loop(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           PERFORM PARA-B.\n"
            "           DISPLAY WS-A.\n"
            "       PARA-B.\n"
            "           ADD 1 TO WS-A.\n"
            "           PERFORM PARA-A.\n"
            "       PARA-A.\n"
            "           PERFORM PARA-B.\n"
        )
        # Just needs to terminate; the exact value is secondary to proving
        # the recursion guard stops a non-looping PERFORM cycle.
        assert "WS-A" in fold.known

    def test_long_straight_line_perform_chain_does_not_blow_the_stack(self):
        # Regression: `_walk_perform` used to follow a chain of out-of-line
        # PERFORMs by recursing through Python's own call stack, one frame
        # per paragraph -- an ordinary large program (a few hundred chained
        # paragraphs, well under sys.getrecursionlimit()'s default of 1000)
        # was enough to raise an uncaught RecursionError. 2000 paragraphs
        # exercises the fix (an explicit frame stack) well past that.
        n = 2000
        # STOP RUN after the PERFORM: without it, control falls through
        # into PARA-1 and re-walks the chain from every paragraph (#246),
        # which is TestWalkBudget's case, not this one.
        paras = [
            "       MAIN-PARA.\n           MOVE 1 TO WS-A.\n           PERFORM PARA-1.\n"
            "           STOP RUN.\n"
        ]
        for i in range(1, n):
            nxt = i + 1
            if nxt < n:
                paras.append(f"       PARA-{i}.\n           PERFORM PARA-{nxt}.\n")
            else:
                paras.append(f"       PARA-{i}.\n           DISPLAY WS-A.\n")
        fold = _fold("".join(paras))
        assert fold.known == {"WS-A": "1"}

    def test_long_perform_chain_inside_a_loop_body_does_not_blow_the_stack(self):
        # Same regression as above, for `_poison_written_names`'s own
        # PERFORM-chain-following (reached when a loop body performs into a
        # long chain of paragraphs, poisoning what each could write).
        n = 2000
        paras = [
            "       MAIN-PARA.\n"
            "           PERFORM UNTIL WS-FLAG = 'Y'\n"
            "               PERFORM PARA-1\n"
            "           END-PERFORM.\n"
            "           STOP RUN.\n"
        ]
        for i in range(1, n):
            nxt = i + 1
            if nxt < n:
                paras.append(f"       PARA-{i}.\n           PERFORM PARA-{nxt}.\n")
            else:
                paras.append(f"       PARA-{i}.\n           MOVE 1 TO WS-A.\n")
        fold = _fold("".join(paras))
        # Reaching this line without a RecursionError is the point; every
        # field in the poisoned loop body is unknowable by construction.
        assert fold.known == {}


class TestObservationPoints:
    def test_known_but_never_displayed_or_written_is_not_reported(self):
        fold = _fold("       MAIN-PARA.\n           MOVE 42 TO WS-A.\n")
        assert fold.known == {}

    def test_write_of_an_elementary_record_is_an_observation_point(self):
        # A dedicated header (rather than the shared _HEADER + _fold) since
        # an FD/FILE SECTION must precede WORKING-STORAGE SECTION.
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. FOLDTEST.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT F1 ASSIGN TO 'F1.DAT'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  F1.\n"
            "       01  F1-REC              PIC 9(3).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE 42 TO F1-REC.\n"
            "           WRITE F1-REC.\n"
        )
        result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
        assert result.ast is not None, result.errors
        index = ProgramLayoutIndex.build(result.ast)
        fold = ConstantFolder().fold(result.ast, index)
        assert fold.known == {"F1-REC": "42"}

    def test_seed_values_feed_the_walk(self):
        fold = _fold(
            "       MAIN-PARA.\n           ADD 1 TO WS-A.\n           DISPLAY WS-A.\n",
            seed_values={"WS-A": "10"},
        )
        assert fold.known == {"WS-A": "11"}

    def test_seed_values_for_unresolvable_names_are_ignored(self):
        fold = _fold(
            "       MAIN-PARA.\n           DISPLAY WS-A.\n",
            seed_values={"NOT-A-REAL-FIELD": "10"},
        )
        assert fold.known == {}

    def test_accept_does_not_poison_its_own_seeded_value(self):
        # Regression: ACCEPT/READ are exactly the boundary categories
        # program_fixtures.py seeds `env` from before the walk starts -- the
        # walker reaching the ACCEPT statement that represents that exact
        # mock-supplied value must not immediately poison it right back out.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           ACCEPT WS-A.\n"
            "           ADD 1 TO WS-A.\n"
            "           DISPLAY WS-A.\n",
            seed_values={"WS-A": "10"},
        )
        assert fold.known == {"WS-A": "11"}

    def test_read_does_not_poison_its_own_seeded_value(self):
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. FOLDTEST.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT F1 ASSIGN TO 'F1.DAT'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  F1.\n"
            "       01  F1-QTY               PIC 9(3).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           READ F1.\n"
            "           ADD 1 TO F1-QTY.\n"
            "           DISPLAY F1-QTY.\n"
        )
        result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
        assert result.ast is not None, result.errors
        index = ProgramLayoutIndex.build(result.ast)
        fold = ConstantFolder().fold(result.ast, index, seed_values={"F1-QTY": "10"})
        assert fold.known == {"F1-QTY": "11"}

    def test_accept_into_reference_modified_target_poisons_rather_than_restores(self):
        # Regression: a subscripted/reference-modified ACCEPT target only
        # writes PART of its base item, unlike the plain-target case in
        # test_accept_does_not_poison_its_own_seeded_value above, so it must
        # be poisoned (forgotten) rather than restored to the seeded value
        # of the WHOLE field.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           ACCEPT WS-NAME(1:2).\n"
            "           DISPLAY WS-NAME.\n",
            seed_values={"WS-NAME": "ABCDE"},
        )
        assert "WS-NAME" not in fold.known

    def test_read_into_reference_modified_target_poisons_rather_than_restores(self):
        # Same regression as above, for READ INTO: only bytes 1-5 of
        # WS-BUFFER are actually written by this READ, so the whole field
        # must not be asserted as the seeded value.
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. FOLDTEST.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT F1 ASSIGN TO 'F1.DAT'.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  F1.\n"
            "       01  F1-REC                PIC X(10).\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-BUFFER             PIC X(20).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           READ F1 INTO WS-BUFFER(1:5).\n"
            "           DISPLAY WS-BUFFER.\n"
        )
        result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
        assert result.ast is not None, result.errors
        index = ProgramLayoutIndex.build(result.ast)
        fold = ConstantFolder().fold(
            result.ast, index, seed_values={"WS-BUFFER": "X" * 20}
        )
        assert "WS-BUFFER" not in fold.known


class TestToDict:
    def test_known_dict_round_trips(self):
        fold = _fold("           MOVE 5 TO WS-A.\n           DISPLAY WS-A.\n")
        assert fold.to_dict() == {"known": {"WS-A": "5"}}
        # to_dict() must be a copy, not an alias, of the internal dict.
        fold.to_dict()["known"]["WS-A"] = "mutated"
        assert fold.known["WS-A"] == "5"


class TestLoopVariablesAndAliases:
    """Writes that hide outside a statement's body/operands: PERFORM VARYING
    / AFTER counters, SEARCH VARYING, and a level-66 RENAMES alias."""

    def test_inline_perform_varying_poisons_its_loop_variable(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           MOVE 5 TO WS-B.\n"
            "           PERFORM VARYING WS-A FROM 1 BY 1 UNTIL WS-A > 3\n"
            "               CONTINUE\n"
            "           END-PERFORM.\n"
            "           DISPLAY WS-A WS-B.\n"
        )
        # WS-A ends at 4, never at its pre-loop 7; WS-B is untouched.
        assert fold.known == {"WS-B": "5"}

    def test_out_of_line_perform_varying_poisons_its_loop_variable(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           PERFORM HELPER VARYING WS-A FROM 1 BY 1 UNTIL WS-A > 3.\n"
            "           DISPLAY WS-A.\n"
            "           STOP RUN.\n"
            "       HELPER.\n"
            "           CONTINUE.\n"
        )
        assert fold.known == {}

    def test_perform_varying_after_poisons_every_loop_variable(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           MOVE 7 TO WS-B.\n"
            "           PERFORM VARYING WS-A FROM 1 BY 1 UNTIL WS-A > 3\n"
            "                   AFTER WS-B FROM 1 BY 1 UNTIL WS-B > 2\n"
            "               CONTINUE\n"
            "           END-PERFORM.\n"
            "           DISPLAY WS-A WS-B.\n"
        )
        assert fold.known == {}

    def test_perform_varying_nested_in_an_if_arm_poisons_its_loop_variable(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           IF WS-FLAG = 'Y'\n"
            "               PERFORM VARYING WS-A FROM 1 BY 1 UNTIL WS-A > 3\n"
            "                   CONTINUE\n"
            "               END-PERFORM\n"
            "           END-IF.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_search_varying_poisons_its_varying_variable(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           SEARCH WS-E VARYING WS-A AT END CONTINUE\n"
            "               WHEN WS-E (IX) = 'A' CONTINUE\n"
            "           END-SEARCH.\n"
            "           DISPLAY WS-A.\n",
            extra_data=(
                "       01  WS-T.\n           05  WS-E PIC X OCCURS 3 INDEXED BY IX.\n"
            ),
        )
        assert fold.known == {}

    def test_write_through_renames_alias_poisons_the_covered_leaves(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'AA' TO WS-G.\n"
            "           MOVE 'XY' TO WS-H.\n"
            "           MOVE 'ZZ' TO WS-I.\n"
            "           MOVE 'BB' TO WS-J.\n"
            "           MOVE 'PQRS' TO WS-RN.\n"
            "           DISPLAY WS-G WS-H WS-I WS-J.\n",
            extra_data=(
                "       01  WS-GRP.\n"
                "           05  WS-G PIC X(2).\n"
                "           05  WS-H PIC X(2).\n"
                "           05  WS-I PIC X(2).\n"
                "           05  WS-J PIC X(2).\n"
                "       66  WS-RN RENAMES WS-H THRU WS-I.\n"
            ),
        )
        # Only WS-H..WS-I share the alias's bytes; WS-G / WS-J stay known.
        assert fold.known == {"WS-GRP.WS-G": "AA", "WS-GRP.WS-J": "BB"}

    def test_single_operand_renames_alias_poisons_its_field(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'XY' TO WS-H.\n"
            "           MOVE 'PQ' TO WS-RN.\n"
            "           DISPLAY WS-H.\n",
            extra_data=(
                "       01  WS-GRP.\n"
                "           05  WS-H PIC X(2).\n"
                "       66  WS-RN RENAMES WS-H.\n"
            ),
        )
        assert fold.known == {}


_ALIASING_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALIASES.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F ASSIGN TO 'F.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD F.
       01 R1.
          05 A PIC X(4).
       01 R2.
          05 B PIC 9(4).
       WORKING-STORAGE SECTION.
       01 X5 PIC X(5).
       01 J3 PIC X(3) JUSTIFIED RIGHT.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


def _fold_aliasing(procedure_body: str):
    result = parse(
        _ALIASING_SOURCE + procedure_body, recovery=FAIL_FAST, filename="t.cbl"
    )
    assert result.ast is not None, result.errors
    assert result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    return ConstantFolder().fold(result.ast, index, seed_values={})


class TestStorageAliasing:
    """Issue #245: three ways two names share storage that the folder used
    to miss, each producing a `field_equals` value the program never held."""

    def test_sibling_fd_records_share_one_record_area(self):
        # Every 01 under one FD implicitly redefines the same area: writing
        # A overwrites B's bytes.
        fold = _fold_aliasing(
            "           MOVE 1234 TO B.\n"
            "           MOVE 'ABCD' TO A.\n"
            "           DISPLAY B.\n"
        )
        assert "R2.B" not in fold.known

    def test_sibling_fd_record_alias_does_not_poison_unrelated_storage(self):
        fold = _fold_aliasing(
            "           MOVE 'ABCDE' TO X5.\n"
            "           MOVE 'ABCD' TO A.\n"
            "           DISPLAY X5.\n"
        )
        assert fold.known == {"X5": "ABCDE"}

    def test_write_from_moves_the_source_into_the_record_first(self):
        fold = _fold_aliasing(
            "           MOVE 'AB' TO A.\n"
            "           MOVE 'ZZZZZ' TO X5.\n"
            "           WRITE R1 FROM X5.\n"
            "           DISPLAY A.\n"
        )
        assert "R1.A" not in fold.known

    def test_rewrite_from_also_overwrites_the_record(self):
        fold = _fold_aliasing(
            "           MOVE 'AB' TO A.\n"
            "           MOVE 'ZZZZZ' TO X5.\n"
            "           REWRITE R1 FROM X5.\n"
            "           DISPLAY A.\n"
        )
        assert "R1.A" not in fold.known

    def test_justified_right_keeps_the_rightmost_of_the_padded_source(self):
        # X5 holds "ABCD " (space-padded to five), so J3 receives "CD ".
        fold = _fold_aliasing(
            "           MOVE 'ABCD' TO X5.\n"
            "           MOVE X5 TO J3.\n"
            "           DISPLAY J3.\n"
        )
        assert fold.known.get("J3") == "CD "

    def test_justified_right_from_a_full_width_source_is_unchanged(self):
        fold = _fold_aliasing(
            "           MOVE 'ABCDE' TO X5.\n"
            "           MOVE X5 TO J3.\n"
            "           DISPLAY J3.\n"
        )
        assert fold.known.get("J3") == "CDE"


class TestValueAtObservationPoint:
    """Issue #246: a `field_equals` value is what the DISPLAY/WRITE emitted
    (decision (a) in the issue), and the walk follows control as it falls
    through from the entry paragraph into the next one."""

    _DATA = "       01  N3                  PIC S9(3).\n"

    def test_a_value_changed_after_the_display_is_not_reported(self):
        # The DISPLAY showed 1, but a test harness checks N3 when the entry
        # paragraph returns, where it holds 2: neither value is reported.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO N3.\n"
            "           DISPLAY N3.\n"
            "           MOVE 2 TO N3.\n"
            "           STOP RUN.\n",
            extra_data=self._DATA,
        )
        assert fold.known == {}

    def test_a_change_after_the_entry_paragraph_returns_does_not_matter(self):
        # Control falls into NEXT-PARA in a real run, but a harness that
        # PERFORMs MAIN-PARA gets control back with N3 still 1.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO N3.\n"
            "           DISPLAY N3.\n"
            "       NEXT-PARA.\n"
            "           MOVE 2 TO N3.\n"
            "           STOP RUN.\n",
            extra_data=self._DATA,
        )
        assert fold.known == {"N3": "1"}

    def test_two_sites_observing_different_values_drop_the_field(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO N3.\n"
            "           DISPLAY N3.\n"
            "           MOVE 2 TO N3.\n"
            "           DISPLAY N3.\n"
            "           STOP RUN.\n",
            extra_data=self._DATA,
        )
        assert "N3" not in fold.known

    def test_two_sites_observing_the_same_value_keep_it(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO N3.\n"
            "           DISPLAY N3.\n"
            "           DISPLAY N3.\n"
            "           STOP RUN.\n",
            extra_data=self._DATA,
        )
        assert fold.known == {"N3": "1"}

    def test_a_site_where_the_value_is_unknown_drops_the_field(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO N3.\n"
            "           DISPLAY N3.\n"
            "           MOVE WS-UNKNOWN TO N3.\n"
            "           DISPLAY N3.\n"
            "           STOP RUN.\n",
            extra_data=self._DATA,
        )
        assert "N3" not in fold.known

    def test_control_falls_through_into_the_next_paragraph(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO N3.\n"
            "           DISPLAY N3.\n"
            "       NEXT-PARA.\n"
            "           MOVE 2 TO N3.\n"
            "           DISPLAY N3.\n"
            "           STOP RUN.\n",
            extra_data=self._DATA,
        )
        # The program displays 1 then 2: no single value is right.
        assert "N3" not in fold.known

    def test_fall_through_reaches_a_display_only_the_next_paragraph_makes(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO N3.\n"
            "       NEXT-PARA.\n"
            "           DISPLAY N3.\n"
            "           STOP RUN.\n",
            extra_data=self._DATA,
        )
        assert fold.known == {"N3": "7"}

    def test_stop_run_in_the_entry_paragraph_ends_the_walk(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 1 TO N3.\n"
            "           DISPLAY N3.\n"
            "           STOP RUN.\n"
            "       NEXT-PARA.\n"
            "           MOVE 2 TO N3.\n"
            "           DISPLAY N4.\n",
            extra_data=self._DATA
            + "       01  N4                  PIC S9(3) VALUE 4.\n",
        )
        # NEXT-PARA is never walked: its MOVE does not leak into N3, and
        # N4, shown only there, is not claimed.
        assert fold.known == {"N3": "1"}


class TestWalkBudget:
    """Fall-through (#246) follows real control flow, so a chain of
    paragraphs that each PERFORM the next and never STOP RUN is re-walked
    from every paragraph -- quadratic. Past `_MAX_WALK_STEPS` the fold
    gives up and reports nothing, quickly, instead of a partial answer."""

    def test_quadratic_fall_through_chain_reports_nothing(self):
        n = 2000
        paras = [
            "       MAIN-PARA.\n           MOVE 1 TO WS-A.\n           PERFORM PARA-1.\n"
        ]
        for i in range(1, n):
            nxt = i + 1
            if nxt < n:
                paras.append(f"       PARA-{i}.\n           PERFORM PARA-{nxt}.\n")
            else:
                paras.append(f"       PARA-{i}.\n           DISPLAY WS-A.\n")
        fold = _fold("".join(paras))
        assert fold.known == {}
