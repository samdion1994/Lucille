"""ConstantFolder: MOVE and arithmetic folding, self-reference, poisoning and stops."""

from __future__ import annotations

import pytest

from tests.cobol.unit.analysis.const_fold._helpers import _fold


class TestMoveFolding:
    def test_literal_move_observed_at_display(self):
        fold = _fold(
            "       MAIN-PARA.\n           MOVE 42 TO WS-A.\n           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "42"}

    def test_chained_copy_move(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 42 TO WS-A.\n"
            "           MOVE WS-A TO WS-B.\n"
            "           DISPLAY WS-B.\n"
        )
        assert fold.known == {"WS-B": "42"}

    def test_move_from_unresolvable_source_poisons_target(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE WS-UNKNOWN-FIELD TO WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_quoted_text_literal(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'HELLO' TO WS-NAME.\n"
            "           DISPLAY WS-NAME.\n"
        )
        assert fold.known == {"WS-NAME": "HELLO"}

    def test_text_literal_truncates_to_field_size(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 'HELLOTHERE' TO WS-NAME.\n"
            "           DISPLAY WS-NAME.\n"
        )
        assert fold.known == {"WS-NAME": "HELLO"}

    def test_numeric_overflow_poisons_rather_than_truncates(self):
        # WS-A is PIC 9(3): 12345 does not fit without truncation, and this
        # module never guesses COBOL's own numeric MOVE truncation rule.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 12345 TO WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_negative_into_unsigned_field_poisons(self):
        fold = _fold(
            "       MAIN-PARA.\n           MOVE -5 TO WS-A.\n           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_negative_into_signed_field_folds(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE -5 TO WS-SIGNED.\n"
            "           DISPLAY WS-SIGNED.\n"
        )
        assert fold.known == {"WS-SIGNED": "-5"}

    def test_numeric_to_text_cross_category_move_poisons(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           MOVE WS-A TO WS-NAME.\n"
            "           DISPLAY WS-NAME.\n"
        )
        assert fold.known == {}

    def test_move_corresponding_poisons_its_targets(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           MOVE CORRESPONDING WS-A TO WS-B.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-B.\n"
        )
        # WS-A itself is untouched by the (poisoning) CORRESPONDING move and
        # stays known; WS-B is the corresponding move's target and is poisoned.
        assert fold.known == {"WS-A": "5"}


class TestArithmeticFolding:
    def test_add_accumulate_literal(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 10 TO WS-A.\n"
            "           ADD 5 TO WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "15"}

    def test_add_two_operands_giving(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 10 TO WS-A.\n"
            "           MOVE 20 TO WS-B.\n"
            "           ADD WS-A WS-B GIVING WS-TOTAL.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {"WS-TOTAL": "30"}

    def test_add_to_giving_does_not_modify_the_to_operand(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 10 TO WS-A.\n"
            "           MOVE 5 TO WS-B.\n"
            "           ADD WS-B TO WS-A GIVING WS-TOTAL.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {"WS-A": "10", "WS-TOTAL": "15"}

    def test_subtract_accumulate(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 10 TO WS-A.\n"
            "           MOVE 4 TO WS-B.\n"
            "           SUBTRACT WS-B FROM WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "6"}

    def test_subtract_giving_does_not_modify_the_from_operand(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 10 TO WS-A.\n"
            "           MOVE 4 TO WS-B.\n"
            "           SUBTRACT WS-B FROM WS-A GIVING WS-TOTAL.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {"WS-A": "10", "WS-TOTAL": "6"}

    def test_multiply_format_1_reuses_target_as_second_operand(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           MOVE 3 TO WS-B.\n"
            "           MULTIPLY WS-A BY WS-B.\n"
            "           DISPLAY WS-B.\n"
        )
        assert fold.known == {"WS-B": "15"}

    def test_multiply_giving(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           MOVE 3 TO WS-B.\n"
            "           MULTIPLY WS-A BY WS-B GIVING WS-TOTAL.\n"
            "           DISPLAY WS-B.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {"WS-B": "3", "WS-TOTAL": "15"}

    def test_divide_into_folds_exact_quotient(self):
        # DivideStatement.division_mode now records BY vs INTO, so the
        # unambiguous forms fold -- see _fold_divide and
        # const_fold/test_regressions.py (TestDivideMode) for the poisoned
        # cases (inexact quotient, ROUNDED, REMAINDER, divide-by-zero).
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 10 TO WS-A.\n"
            "           MOVE 2 TO WS-B.\n"
            "           DIVIDE WS-B INTO WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "5"}

    def test_compute_arithmetic_expression(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           COMPUTE WS-TOTAL = WS-A * 2 + 1.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {"WS-TOTAL": "15"}

    def test_compute_with_parentheses_and_division(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 2 TO WS-A.\n"
            "           MOVE 3 TO WS-B.\n"
            "           COMPUTE WS-TOTAL = (WS-A + WS-B) * 2.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {"WS-TOTAL": "10"}

    def test_compute_extreme_exponent_poisons_rather_than_crashes(self):
        # A regression guard: decimal.Overflow is not a subclass of the
        # builtin OverflowError, so an earlier, narrower except clause let
        # this crash the whole walk instead of poisoning the target.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           COMPUTE WS-A = 2 ** 99999.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_compute_inexact_division_poisons(self):
        # 1 / 3 has no exact terminating decimal representation in WS-A's
        # picture -- never rounded/truncated silently.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           COMPUTE WS-A = 1 / 3.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_compute_division_by_zero_poisons(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 0 TO WS-B.\n"
            "           COMPUTE WS-A = 10 / WS-B.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    def test_compute_unknown_operand_poisons(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           COMPUTE WS-TOTAL = WS-A + 1.\n"
            "           DISPLAY WS-TOTAL.\n"
        )
        assert fold.known == {}

    def test_rounded_poisons_the_target(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 10 TO WS-A.\n"
            "           ADD 5 TO WS-A ROUNDED.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}


class TestSelfReference:
    """An operand that is also a target or GIVING name is still an addend.
    ``.operands`` dedups those names, so these used to be poisoned (TO/FROM)
    or silently under-counted (GIVING); ``source_operands`` keeps what was
    written before TO/FROM/GIVING. Every expected value was checked against
    GnuCOBOL."""

    def test_add_x_to_x_doubles_it(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           ADD WS-A TO WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "10"}

    def test_subtract_x_from_x_zeroes_it(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           SUBTRACT WS-A FROM WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "0"}

    def test_add_with_giving_to_one_of_its_own_addends(self):
        # `ADD 7 WS-A GIVING WS-A` is 7 + WS-A, not 7: the GIVING name is an
        # addend too. It used to fold to 7.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           ADD 7 WS-A GIVING WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "12"}

    def test_partial_overlap_is_not_undercounted(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           MOVE 2 TO WS-B.\n"
            "           ADD WS-A, WS-B TO WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "12"}

    def test_subtract_giving_from_its_own_subtrahend(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 5 TO WS-A.\n"
            "           SUBTRACT WS-A FROM 20 GIVING WS-A.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {"WS-A": "15"}


class TestFigurativeZeroAndNational:
    def test_move_zero_then_arithmetic_folds(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE ZERO TO WS-A WS-NAME.\n"
            "           MOVE ZEROES TO WS-B.\n"
            "           ADD 3 TO WS-A.\n"
            "           ADD WS-A ZERO GIVING WS-B.\n"
            "           DISPLAY WS-A WS-B WS-NAME.\n"
        )
        assert fold.known == {"WS-A": "3", "WS-B": "3", "WS-NAME": "00000"}

    def test_national_move_truncates_to_characters_not_bytes(self):
        # PIC N(3) is six bytes but three characters.
        fold = _fold(
            "       MAIN-PARA.\n"
            '           MOVE "ABCDEF" TO WS-NAT.\n'
            "           DISPLAY WS-NAT.\n",
            extra_data="       01  WS-NAT              PIC N(3).\n",
        )
        assert fold.known == {"WS-NAT": "ABC"}


class TestLoopAndBranchPoisoning:
    def test_perform_until_poisons_only_fields_written_inside(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           PERFORM UNTIL WS-FLAG = 'Y'\n"
            "               ADD 1 TO WS-B\n"
            "               MOVE 'Y' TO WS-FLAG\n"
            "           END-PERFORM.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-B.\n"
        )
        assert fold.known == {"WS-A": "7"}

    def test_perform_times_also_poisons_body_writes(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           MOVE 3 TO WS-B.\n"
            "           PERFORM 3 TIMES\n"
            "               ADD 1 TO WS-B\n"
            "           END-PERFORM.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-B.\n"
        )
        assert fold.known == {"WS-A": "7"}

    def test_if_poisons_writes_in_both_arms(self):
        # WS-FLAG is never set, so the walk cannot decide the IF.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           MOVE 1 TO WS-B.\n"
            "           IF WS-FLAG = 'Y'\n"
            "               MOVE 99 TO WS-B\n"
            "           ELSE\n"
            "               MOVE 1 TO WS-B\n"
            "           END-IF.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-B.\n"
        )
        assert fold.known == {"WS-A": "7"}

    def test_evaluate_poisons_writes_in_every_when_and_other(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           MOVE 1 TO WS-B.\n"
            "           EVALUATE WS-FLAG\n"
            "               WHEN 'Y'\n"
            "                   MOVE 10 TO WS-B\n"
            "               WHEN OTHER\n"
            "                   MOVE 20 TO WS-B\n"
            "           END-EVALUATE.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-B.\n"
        )
        assert fold.known == {"WS-A": "7"}

    def test_nested_perform_inside_if_arm_is_also_poisoned(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           MOVE 1 TO WS-B.\n"
            "           IF WS-FLAG = 'Y'\n"
            "               PERFORM HELPER\n"
            "           END-IF.\n"
            "           DISPLAY WS-A.\n"
            "           DISPLAY WS-B.\n"
            "       HELPER.\n"
            "           MOVE 99 TO WS-B.\n"
        )
        assert fold.known == {"WS-A": "7"}


class TestControlFlowStops:
    def test_go_to_stops_the_walk(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           GO TO OTHER-PARA.\n"
            "           MOVE 99 TO WS-A.\n"
            "           DISPLAY WS-A.\n"
            "       OTHER-PARA.\n"
            "           DISPLAY WS-A.\n"
        )
        # The DISPLAY inside OTHER-PARA is never reached by this walk (it is
        # only entered via GO TO, not the entry paragraph's own chain), and
        # the DISPLAY after GO TO in MAIN-PARA is unreachable code -- neither
        # is an observation point, so nothing is ever reported, even though
        # WS-A is "known" internally.
        assert fold.known == {}

    def test_stop_run_stops_the_walk(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           MOVE 7 TO WS-A.\n"
            "           STOP RUN.\n"
            "           DISPLAY WS-A.\n"
        )
        assert fold.known == {}

    @pytest.mark.parametrize("ender", ["STOP RUN", "GOBACK", "EXIT PROGRAM"])
    def test_run_ender_inside_an_arm_makes_later_writes_uncertain(self, ender):
        # #591: the arm may end the run, so the DISPLAY after the IF may
        # never execute -- the scenario taking the arm must not be told it
        # shows 'PROCESSED'.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           IF WS-FLAG = 'Q'\n"
            "              DISPLAY 'QUIT'\n"
            f"              {ender}\n"
            "           END-IF.\n"
            "           MOVE 'DONE' TO WS-NAME.\n"
            "           DISPLAY WS-NAME.\n"
            "           STOP RUN.\n"
        )
        assert "WS-NAME" not in fold.known

    def test_run_ender_in_a_performed_paragraph_inside_an_arm(self):
        fold = _fold(
            "       MAIN-PARA.\n"
            "           IF WS-FLAG = 'Q'\n"
            "              PERFORM QUIT-PARA\n"
            "           END-IF.\n"
            "           MOVE 'DONE' TO WS-NAME.\n"
            "           DISPLAY WS-NAME.\n"
            "           STOP RUN.\n"
            "       QUIT-PARA.\n"
            "           GOBACK.\n"
        )
        assert "WS-NAME" not in fold.known

    def test_stop_literal_inside_an_arm_does_not_end_the_run(self):
        # STOP 'literal' pauses and resumes; it is not a run ender.
        fold = _fold(
            "       MAIN-PARA.\n"
            "           IF WS-FLAG = 'Q'\n"
            "              STOP 'PAUSED'\n"
            "           END-IF.\n"
            "           MOVE 'DONE' TO WS-NAME.\n"
            "           DISPLAY WS-NAME.\n"
            "           STOP RUN.\n"
        )
        assert fold.known == {"WS-NAME": "DONE"}
