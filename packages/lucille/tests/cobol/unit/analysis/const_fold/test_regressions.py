"""Regressions of `lucille.cobol.analysis.const_fold`, each named after its issue or finding."""

import gc
import weakref
from decimal import Decimal, localcontext
from fractions import Fraction

import pytest

from lucille.cobol.analysis import const_fold
from lucille.cobol.analysis.const_fold import (
    ConstantFolder,
    _exact_divide,
    _fits_exactly,
)
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.layout.options import DataGeneratorOptions
from tests.cobol._builders import FAIL_FAST, parse, program


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


# ---------------------------------------------------------------------------
# IODiagnosticHelper
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ConstantFolder
# ---------------------------------------------------------------------------


def test_const_fold_entry_skips_declaratives():
    ast = _parse(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-FILE ASSIGN TO INDD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD IN-FILE.\n"
        "       01 IN-REC PIC X(80).\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-A PIC X.\n"
        "       01 WS-B PIC X.\n"
        "       PROCEDURE DIVISION.\n"
        "       DECLARATIVES.\n"
        "       ERR SECTION.\n"
        "           USE AFTER ERROR PROCEDURE ON IN-FILE.\n"
        "       ERR-P.\n"
        "           MOVE 'E' TO WS-B\n"
        "           DISPLAY WS-B.\n"
        "       END DECLARATIVES.\n"
        "       MAIN SECTION.\n"
        "       M1.\n"
        "           MOVE 'M' TO WS-A\n"
        "           DISPLAY WS-A\n"
        "           STOP RUN.\n"
    )
    result = ConstantFolder().fold(ast, ProgramLayoutIndex.build(ast))
    # WS-B is shown only inside the USE procedure, a site the walk never
    # reaches (the runtime may still run it), so it is not knowable.
    assert result.known == {"WS-A": "M"}


_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CACHE374.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO F1DD FILE STATUS IS WS-FS1.
       DATA DIVISION.
       FILE SECTION.
       FD F1.
       01 R1.
          05 R1-AMT  PIC 9(5).
       WORKING-STORAGE SECTION.
       01 WS-FS1 PIC XX.
       01 WS-EOF PIC X VALUE 'N'.
       01 WS-A   PIC 9(3).
       01 WS-TOT PIC 9(7) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT F1
           MOVE 42 TO WS-A
           READ F1 AT END MOVE 'Y' TO WS-EOF END-READ
           IF R1-AMT > 10
              ADD 1 TO WS-TOT
           ELSE
              ADD 2 TO WS-TOT
           END-IF
           DISPLAY WS-A WS-TOT R1-AMT
           CLOSE F1
           GOBACK.
"""


def _program():
    result = parse(_SOURCE, recovery=FAIL_FAST, filename="cache374.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    return result.ast, ProgramLayoutIndex.build(result.ast)


_SKIP_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SKIP591.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-FLAG PIC X.
       01 WS-NAME PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-FLAG = 'Q'
              DISPLAY 'QUIT'
              STOP RUN
           END-IF.
           MOVE 'DONE' TO WS-NAME.
           DISPLAY WS-NAME.
           STOP RUN.
"""


def test_repeated_folds_equal_a_fresh_fold_issue_374():
    ast, index = _program()
    folder = ConstantFolder()
    first = folder.fold(ast, index)
    seeded = folder.fold(ast, index, seed_values={"R1-AMT": "00099"})
    again = folder.fold(ast, index)
    seeded_again = folder.fold(ast, index, seed_values={"R1-AMT": "00099"})

    fresh_ast, fresh_index = _program()
    fresh = ConstantFolder().fold(fresh_ast, fresh_index)
    fresh_seeded = ConstantFolder().fold(
        fresh_ast, fresh_index, seed_values={"R1-AMT": "00099"}
    )

    assert first.known == again.known == fresh.known
    assert first.known["WS-A"] == "42"
    assert seeded.known == seeded_again.known == fresh_seeded.known
    assert first.read_keys == again.read_keys == fresh.read_keys


def test_memoised_unseeded_fold_is_never_shared_issue_374():
    ast, index = _program()
    folder = ConstantFolder()
    first = folder.fold(ast, index)
    first.known["WS-A"] = "999"
    first.known["INJECTED"] = "x"
    second = folder.fold(ast, index)
    assert second.known["WS-A"] == "42"
    assert "INJECTED" not in second.known
    assert second is not first


def test_memo_is_per_index_issue_374():
    ast, index = _program()
    other_index = ProgramLayoutIndex.build(ast)
    assert ConstantFolder().fold(ast, index).known == (
        ConstantFolder().fold(ast, other_index).known
    )


def test_no_walk_leaks_outside_a_fold_issue_374():
    ast, index = _program()
    ConstantFolder().fold(ast, index, seed_values={"R1-AMT": "00001"})
    assert const_fold._CURRENT_WALK.get() is None


def test_the_cache_does_not_keep_a_folded_program_alive_issue_374():
    # Everything the walk holds leads back to the AST (statement ``parent``
    # chains, ``index.ast``): keyed weakly on the AST, the entry kept its
    # own key alive and no folded program was ever freed.
    ast, index = _program()
    folder = ConstantFolder()
    folder.fold(ast, index)
    folder.fold(ast, index, seed_values={"R1-AMT": "00099"})
    ast_ref, index_ref = weakref.ref(ast), weakref.ref(index)
    del ast, index
    gc.collect()
    assert ast_ref() is None
    assert index_ref() is None


def test_an_index_folded_with_another_ast_does_not_reuse_its_walk_issue_374():
    ast, index = _program()
    other_ast, _ = _program()
    ConstantFolder().fold(ast, index)
    walk = const_fold._WALK_CACHE[index]
    ConstantFolder().fold(other_ast, index)
    assert const_fold._WALK_CACHE[index] is not walk
    assert const_fold._WALK_CACHE[index].program() is other_ast


def test_unseeded_memo_is_keyed_on_success_skipped_issue_374():
    # #374 x #591: the unseeded fold depends on ``success_skipped`` (an arm a
    # success status never takes does not make later writes uncertain), so
    # the memo must not hand one set's answer to a fold under another.
    result = parse(_SKIP_SOURCE, recovery=FAIL_FAST, filename="skip591.cbl")
    assert result.ast is not None
    ast, index = result.ast, ProgramLayoutIndex.build(result.ast)
    (if_stmt,) = ast.find_all_by_type("IfStatement")
    skipped = {id(if_stmt.then_statements[0])}
    folder = ConstantFolder()

    plain = folder.fold(ast, index)
    with_skip = folder.fold(ast, index, success_skipped=skipped)
    plain_again = folder.fold(ast, index)
    with_skip_again = folder.fold(ast, index, success_skipped=skipped)

    assert "WS-NAME" not in plain.known
    assert with_skip.known == {"WS-NAME": "DONE"}
    assert plain_again.known == plain.known
    assert with_skip_again.known == with_skip.known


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


def _ast(body: str):  # type: ignore[no-untyped-def]
    result = parse(_TEMPLATE.format(body=body), recovery=FAIL_FAST, filename="br3.cbl")
    assert result.ast is not None and not result.errors
    return result.ast


def test_const_fold_uses_both_operands_issue_495() -> None:
    ast = _ast(
        "           MOVE 3 TO A\n"
        "           MULTIPLY A BY A GIVING C\n"
        "           DISPLAY C\n"
    )
    fold = ConstantFolder().fold(ast, ProgramLayoutIndex.build(ast))
    assert fold.known.get("C") == "9"


def _source(io_control: str, procedure: str) -> str:
    return program(
        program_id="SAME2",
        environment=(
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT IN-FILE ASSIGN TO INDD.\n"
            "           SELECT OUT-FILE ASSIGN TO OUTDD.\n"
            "           SELECT LOG-FILE ASSIGN TO LOGDD.\n"
            "       I-O-CONTROL.\n"
            f"           {io_control}.\n"
        ),
        file_section=(
            "       FD IN-FILE.\n"
            "       01 IN-REC.\n"
            "          05 IN-ID PIC X(5).\n"
            "          05 IN-AMT PIC 9(5).\n"
            "       FD OUT-FILE.\n"
            "       01 OUT-REC.\n"
            "          05 OUT-ID PIC X(5).\n"
            "          05 OUT-AMT PIC 9(5).\n"
            "       FD LOG-FILE.\n"
            "       01 LOG-REC.\n"
            "          05 LOG-ID PIC X(5).\n"
        ),
        procedure="".join(
            f"           {line}\n" for line in procedure.strip().splitlines()
        )
        + "           STOP RUN.\n",
    )


_FOLD_BODY = """
OPEN OUTPUT OUT-FILE LOG-FILE
MOVE 'AAAAA' TO OUT-ID
MOVE 12345 TO OUT-AMT
MOVE 'CCCCC' TO LOG-ID
MOVE 'BBBBB' TO IN-ID
DISPLAY OUT-ID
DISPLAY LOG-ID
WRITE OUT-REC
WRITE LOG-REC
CLOSE OUT-FILE LOG-FILE
"""


def _ast_2(io_control: str, procedure: str):
    result = parse(
        _source(io_control, procedure), recovery=FAIL_FAST, filename="same2.cbl"
    )
    assert result.ast is not None and result.errors == [], result.errors
    return result.ast


def _fold(io_control: str) -> dict[str, str]:
    ast = _ast_2(io_control, _FOLD_BODY)
    return ConstantFolder().fold(ast, ProgramLayoutIndex.build(ast)).known


class TestConstantFoldingIssue497:
    def test_move_to_one_file_poisons_the_other_files_record(self) -> None:
        known = _fold("SAME RECORD AREA FOR IN-FILE OUT-FILE")
        # OUT-ID holds 'BBBBB' at run time (IN-ID shares its bytes).
        assert "OUT-REC.OUT-ID" not in known
        # LOG-FILE is not in the clause: its record is its own storage.
        assert known["LOG-REC.LOG-ID"] == "CCCCC"

    def test_plain_same_area_does_not_alias_records(self) -> None:
        known = _fold("SAME AREA FOR IN-FILE OUT-FILE")
        assert known["OUT-REC.OUT-ID"] == "AAAAA"

    def test_gen_fixtures_asserts_no_wrong_field_equals(self, tmp_path) -> None:
        path = tmp_path / "same2.cbl"
        path.write_text(_source("SAME RECORD AREA FOR IN-FILE OUT-FILE", _FOLD_BODY))
        bundle = ProgramFixtureGenerator().generate_from_file(path, seed=1)
        refs = {
            e.ref
            for scenario in bundle.scenarios
            for e in scenario.expectations
            if e.kind == "field_equals"
        }
        assert "OUT-REC.OUT-ID" not in refs


def _ast_3(source: str, filename: str = "audit.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=filename)
    assert result.ast is not None, result.errors
    return result.ast


def _fold_2(source: str):
    ast = _ast_3(source)
    index = ProgramLayoutIndex.build(ast)
    return ConstantFolder().fold(ast, index)


class TestA1HandlerBodiesPoisonTheFold:
    """A-A1: a conditional handler body may or may not fire, so every field
    it could write must be poisoned -- 'exact by construction, or absent'."""

    def test_at_end_move_poisons_the_eof_flag(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ATENDPOISON.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'N' TO WS-EOF
           READ F1
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           DISPLAY WS-EOF
           STOP RUN.
"""
        result = _fold_2(source)
        # Emitting WS-EOF="N" would be wrong in any scenario where AT END
        # fires; the field must be absent, never guessed.
        assert "WS-EOF" not in result.known

    def test_without_a_handler_the_flag_still_folds(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOHANDLER.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO 'F1.DAT'.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  F1-REC PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-EOF PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'N' TO WS-EOF
           READ F1
           DISPLAY WS-EOF
           STOP RUN.
"""
        result = _fold_2(source)
        assert result.known.get("WS-EOF") == "N"

    def test_on_size_error_poisons_only_what_the_handler_writes(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SIZEERR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 5 TO WS-A
           MOVE 1 TO WS-B
           ADD 1 TO WS-B
               ON SIZE ERROR MOVE 0 TO WS-A
           END-ADD
           DISPLAY WS-A
           DISPLAY WS-B
           STOP RUN.
"""
        result = _fold_2(source)
        assert "WS-A" not in result.known  # the handler could set it to 0
        assert result.known.get("WS-B") == "2"  # untouched by the handler

    def test_handler_write_to_the_statements_own_target_wins(self):
        # `ADD 1 TO X ON SIZE ERROR MOVE 0 TO X`: the handler poisoning must
        # run AFTER the fold of the ADD itself, or a stale folded value for X
        # would survive.
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SELFTGT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO WS-X
           ADD 1 TO WS-X
               ON SIZE ERROR MOVE 0 TO WS-X
           END-ADD
           DISPLAY WS-X
           STOP RUN.
"""
        result = _fold_2(source)
        assert "WS-X" not in result.known


class TestA4OrderedParagraphsInterleaveSections:
    """A-A4: PERFORM THRU across a top-level paragraph and a section-owned
    one resolves against a source-ordered list, not sections-first."""

    SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDERING.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A PIC 9(3).
       01  WS-B PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM INIT-PARA THRU P1
           DISPLAY WS-A
           DISPLAY WS-B
           STOP RUN.
       INIT-PARA.
           MOVE 1 TO WS-A.
       SEC-1 SECTION.
       P1.
           MOVE 2 TO WS-B.
"""

    def test_thru_range_spanning_a_section_boundary_folds(self):
        # With the old sections-first ordering, P1 sorted BEFORE INIT-PARA,
        # the THRU range came back empty, and neither MOVE was seen.
        result = _fold_2(self.SOURCE)
        assert result.known.get("WS-A") == "1"
        assert result.known.get("WS-B") == "2"


# Regressions for the defects found by the 2026-09-16 repo audit.
#
# Two of the three are the same defect wearing different clothes: an
# "exactness" check in `analysis/const_fold.py` that was itself performed in
# inexact decimal arithmetic, so the gate meant to keep a fabricated value out
# of a generated fixture waved it through. The third is a YAML comment-stripper
# that mis-tracked a backslash escape.
#
# Each test names the thing that used to be silently wrong, so a reappearance
# is legible from the failure alone rather than from a diff.

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


_COMPUTE_PROGRAM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. FOLDT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-T   PIC S9(9)V9(9).
       PROCEDURE DIVISION.
       0000-MAIN.
           COMPUTE WS-T = %s.
           DISPLAY WS-T.
"""


def _fold_compute(expression: str) -> Decimal | str | None:
    """Fold ``COMPUTE WS-T = <expression>`` and return what the walk claims
    to know about WS-T, or None when it (correctly) poisoned the field."""
    result = parse(
        _COMPUTE_PROGRAM % expression, recovery=FAIL_FAST, filename="foldt.cbl"
    )
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    folded = ConstantFolder().fold(result.ast, index)
    for name, value in folded.known.items():
        if name.endswith("WS-T"):
            return value
    return None


def _spec(picture: str, integer_digits: int, decimal_digits: int):
    """The FieldSpec `_fits_exactly` would be handed for `picture`."""
    from lucille.cobol.generators.data.copybook import parse_copybook_records
    from lucille.cobol.layout.fields import flatten_record

    source = f"       01  R.\n           05  F PIC {picture}.\n"
    records = parse_copybook_records(source)
    specs = flatten_record(records[0], DataGeneratorOptions())
    spec = specs[0]
    assert spec.integer_digits == integer_digits
    assert spec.decimal_digits == decimal_digits
    return spec


# ---------------------------------------------------------------------------
# const_fold: the exactness gate must not be decided in inexact arithmetic
# ---------------------------------------------------------------------------


# Each quotient is just *under* a whole number, so COBOL (which truncates
# toward zero) stores 8.999999999 / 9.999999999 -- never the round number.
# At the default 28-digit decimal precision every one of them rounds up to
# the round number, and used to be recorded as such.
@pytest.mark.parametrize(
    "expression",
    [
        "3 / 0.3333333333333333333333333333334",
        "3 / 0.33333333333333333333333333333334",
        "1 / 0.1000000000000000000000000000001",
        "7 / 0.7000000000000000000000000000001",
        "2 / 0.2000000000000000000000000000001",
    ],
)
def test_compute_divide_never_folds_a_rounded_quotient(expression: str) -> None:
    """A COMPUTE quotient that only *looks* whole after context rounding is
    poisoned, not recorded as the whole number.

    These folded to exactly 9 / 10 while the value a COBOL program stores is
    8.999999999 / 9.999999999 -- a wrong integer digit, emitted as a
    `field_equals` expectation into a generated fixture bundle.
    """
    assert _fold_compute(expression) is None


def test_compute_divide_still_folds_a_genuinely_exact_quotient() -> None:
    """The fix poisons inexact quotients only -- an exact one still folds.

    `known` holds each value already rendered through the target's PICTURE,
    so WS-T (``PIC S9(9)V9(9)``) reads back with its nine decimal places.
    """
    assert _fold_compute("10 / 4") == "2.500000000"
    assert _fold_compute("9 / 3") == "3.000000000"


def test_exact_divide_rejects_what_a_decimal_multiply_back_cannot_see() -> None:
    """`_exact_divide`'s proof of exactness must not be performed in the same
    precision as the division.

    The rounding error is by construction too small for that precision to
    represent, so `quotient * divisor` rounded straight back to `dividend`
    and the check passed for every inexact quotient it existed to catch.
    """
    dividend = Decimal(3)
    divisor = Decimal("0.3333333333333333333333333333334")

    # The old check, reproduced: it passes, which is why it was no check.
    with localcontext() as ctx:
        ctx.prec = 80
        quotient = dividend / divisor
        assert quotient * divisor == dividend
    # ... while the quotient is not actually 3 / divisor.
    assert Fraction(quotient) * Fraction(divisor) != Fraction(dividend)

    assert _exact_divide(dividend, divisor) is None
    # An exactly-representable quotient is still returned.
    assert _exact_divide(Decimal(10), Decimal(4)) == Decimal("2.5")
    assert _exact_divide(Decimal(1), Decimal(0)) is None


def test_fits_exactly_is_not_fooled_by_ambient_context_rounding() -> None:
    """`_fits_exactly` is the last gate before a value is recorded; it must
    decide over exact arithmetic.

    It scaled with `Decimal` operators, which run in the ambient 28-digit
    context: a value carrying more precision than that was silently rounded
    by the very `abs()` and `*` used to test it, so 8.999...9982 arrived
    already rounded to 9 and passed as an exact fit for PIC S9(9)V9(9).
    """
    spec = _spec("S9(9)V9(9)", 9, 9)

    with localcontext() as ctx:
        ctx.prec = 80
        just_under_nine = Decimal(3) / Decimal("0.3333333333333333333333333333334")

    assert just_under_nine < 9
    assert _fits_exactly(just_under_nine, spec) is False

    # Values that really do fit are unaffected.
    assert _fits_exactly(Decimal("8.999999999"), spec) is True
    assert _fits_exactly(Decimal("2.5"), spec) is True
    # One digit too many on the right, and one too many on the left.
    assert _fits_exactly(Decimal("1.0000000001"), spec) is False
    assert _fits_exactly(Decimal("1000000000"), spec) is False


def test_fits_exactly_rejects_non_finite_values() -> None:
    """NaN/Infinity can reach the gate through a poisoned arithmetic path;
    `Fraction()` would raise on them, so they are refused up front."""
    spec = _spec("S9(9)V9(9)", 9, 9)
    assert _fits_exactly(Decimal("NaN"), spec) is False
    assert _fits_exactly(Decimal("Infinity"), spec) is False


FOLD_HEADER = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9(4).
       01 WS-B PIC 9(4).
       01 WS-R PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


class TestDivideMode:
    """Finding 3: DivideStatement dropped the BY/INTO distinction."""

    @pytest.mark.parametrize(
        ("statement", "mode"),
        [
            ("DIVIDE WS-A BY 3 GIVING WS-B.", "BY"),
            ("DIVIDE 3 INTO WS-A GIVING WS-B.", "INTO"),
            ("DIVIDE 3 INTO WS-A.", "INTO"),
        ],
    )
    def test_division_mode_recorded_and_serialized(self, statement, mode):
        result = parse(FOLD_HEADER + f"           {statement}\n", recovery=FAIL_FAST)
        assert result.errors == []
        divide = result.ast.find_all_by_type("DivideStatement")[0]
        assert divide.division_mode == mode
        assert divide.to_dict()["division_mode"] == mode

    def _fold(self, body):
        source = FOLD_HEADER + body + "           DISPLAY WS-A WS-B WS-R.\n"
        result = parse(source, recovery=FAIL_FAST)
        assert result.errors == []
        index = ProgramLayoutIndex.build(result.ast)
        return ConstantFolder().fold(result.ast, index).known

    def test_fold_divide_by_giving(self):
        known = self._fold(
            "           MOVE 12 TO WS-A.\n           DIVIDE WS-A BY 3 GIVING WS-B.\n"
        )
        assert known == {"WS-A": "12", "WS-B": "4"}

    def test_fold_divide_into_giving(self):
        known = self._fold(
            "           MOVE 12 TO WS-A.\n           DIVIDE 3 INTO WS-A GIVING WS-B.\n"
        )
        assert known == {"WS-A": "12", "WS-B": "4"}

    def test_fold_divide_into_in_place(self):
        known = self._fold(
            "           MOVE 12 TO WS-A.\n           DIVIDE 3 INTO WS-A.\n"
        )
        assert known == {"WS-A": "4"}

    def test_fold_poisons_inexact_quotient(self):
        known = self._fold(
            "           MOVE 10 TO WS-A.\n           DIVIDE WS-A BY 3 GIVING WS-B.\n"
        )
        assert known == {"WS-A": "10"}

    def test_fold_poisons_divide_by_zero(self):
        known = self._fold(
            "           MOVE 12 TO WS-A.\n           DIVIDE WS-A BY 0 GIVING WS-B.\n"
        )
        assert known == {"WS-A": "12"}

    def test_fold_poisons_rounded(self):
        known = self._fold(
            "           MOVE 12 TO WS-A.\n"
            "           DIVIDE WS-A BY 3 GIVING WS-B ROUNDED.\n"
        )
        assert known == {"WS-A": "12"}

    def test_fold_remainder_target_poisoned_giving_still_folds(self):
        known = self._fold(
            "           MOVE 12 TO WS-A.\n"
            "           DIVIDE WS-A BY 3 GIVING WS-B REMAINDER WS-R.\n"
        )
        assert known == {"WS-A": "12", "WS-B": "4"}
        assert "WS-R" not in known


_PROGRAM_HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. REVIEW.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN' FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-CODE     PIC X(3).
           05 IN-NUM      PIC S9(3).
           05 IN-SN       PIC S9(2).
              88 CV-NEG   VALUE -9 THRU -1.
           05 IN-X1       PIC X.
       WORKING-STORAGE SECTION.
       01  WS-FS          PIC XX.
       01  WS-GRP.
           05 WS-A        PIC 9(3).
           05 WS-B        PIC X(3).
       01  WS-GRP2.
           05 WS-C        PIC 9(3).
           05 WS-D        PIC X(3).
       01  WS-J           PIC X(3) JUSTIFIED RIGHT.
       01  WS-R           PIC X(3).
       01  WS-RR REDEFINES WS-R PIC 9(3).
       01  WS-G           PIC X(3).
       01  WS-EOF         PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN.
"""


def _parse_2(procedure: str):
    result = parse(_PROGRAM_HEAD + procedure, recovery=FAIL_FAST, filename="review.cbl")
    assert result.ast is not None, result.errors
    return result.ast


def _fold_3(procedure: str, seeds: dict[str, str] | None = None) -> dict[str, str]:
    ast = _parse_2(procedure)
    index = ProgramLayoutIndex.build(ast)
    return ConstantFolder().fold(ast, index, seed_values=seeds or {}).known


class TestFinding2GroupLevelWrites:
    def test_move_to_group_forgets_child(self):
        assert (
            _fold_3(
                "           MOVE 5 TO WS-A\n"
                "           MOVE SPACES TO WS-GRP\n"
                "           DISPLAY WS-A\n"
                "           STOP RUN.\n"
            )
            == {}
        )

    def test_group_to_group_move_initialize_and_corr_forget_children(self):
        for stmt in (
            "MOVE WS-GRP TO WS-GRP2",
            "INITIALIZE WS-GRP2",
            "MOVE CORRESPONDING WS-GRP TO WS-GRP2",
            "CALL 'SUB' USING WS-GRP2",
        ):
            known = _fold_3(
                f"           MOVE 5 TO WS-C\n           {stmt}\n"
                "           DISPLAY WS-C\n           STOP RUN.\n"
            )
            assert known == {}, stmt

    def test_sibling_group_is_untouched(self):
        assert _fold_3(
            "           MOVE 5 TO WS-C\n"
            "           MOVE SPACES TO WS-GRP\n"
            "           DISPLAY WS-C\n"
            "           STOP RUN.\n"
        ) == {"WS-GRP2.WS-C": "5"}


class TestFinding3OverwritingStatements:
    def test_read_overwrites_record_fields_and_into_target(self):
        assert (
            _fold_3(
                "           MOVE 'ABC' TO IN-CODE\n"
                "           MOVE 5 TO WS-A\n"
                "           READ IN-FILE INTO WS-GRP\n"
                "           DISPLAY IN-CODE WS-A\n"
                "           STOP RUN.\n"
            )
            == {}
        )

    def test_first_read_reseeds_the_record_from_the_scenario_inputs(self):
        known = _fold_3(
            "           MOVE 'ABC' TO IN-CODE\n"
            "           READ IN-FILE\n"
            "           DISPLAY IN-CODE\n"
            "           STOP RUN.\n",
            seeds={"IN-CODE": "XYZ"},
        )
        assert known == {"IN-REC.IN-CODE": "XYZ"}

    def test_second_read_of_the_same_file_poisons_the_seed(self):
        known = _fold_3(
            "           READ IN-FILE\n"
            "           READ IN-FILE\n"
            "           DISPLAY IN-CODE\n"
            "           STOP RUN.\n",
            seeds={"IN-CODE": "XYZ"},
        )
        assert known == {}

    def test_accept_sql_string_unstring_and_refmod_overwrite(self):
        cases = {
            "ACCEPT WS-A": "WS-A",
            "ACCEPT WS-GRP": "WS-A",
            "EXEC SQL SELECT C INTO :WS-A FROM T END-EXEC": "WS-A",
            "STRING 'X' DELIMITED SIZE INTO WS-B": "WS-B",
            "UNSTRING WS-D DELIMITED BY ' ' INTO WS-B": "WS-B",
            "MOVE 'Z' TO WS-B(1:1)": "WS-B",
        }
        for stmt, shown in cases.items():
            known = _fold_3(
                "           MOVE 5 TO WS-A\n"
                "           MOVE 'ABC' TO WS-B\n"
                f"           {stmt}\n"
                f"           DISPLAY {shown}\n"
                "           STOP RUN.\n"
            )
            assert known == {}, (stmt, known)

    def test_seeded_accept_still_survives_its_own_statement(self):
        known = _fold_3(
            "           ACCEPT WS-A\n"
            "           ADD 1 TO WS-A\n"
            "           DISPLAY WS-A\n"
            "           STOP RUN.\n",
            seeds={"WS-A": "10"},
        )
        assert known == {"WS-GRP.WS-A": "11"}


class TestFinding7RedefinesAndJustified:
    def test_write_through_redefines_alias_forgets_the_redefined_item(self):
        assert (
            _fold_3(
                "           MOVE 'ABC' TO WS-R\n"
                "           MOVE 123 TO WS-RR\n"
                "           DISPLAY WS-R\n"
                "           STOP RUN.\n"
            )
            == {}
        )
        assert (
            _fold_3(
                "           MOVE 123 TO WS-RR\n"
                "           MOVE 'ABC' TO WS-R\n"
                "           DISPLAY WS-RR\n"
                "           STOP RUN.\n"
            )
            == {}
        )

    def test_justified_right_keeps_the_rightmost_characters(self):
        assert _fold_3(
            "           MOVE 'ABCDE' TO WS-J\n           DISPLAY WS-J\n           STOP RUN.\n"
        ) == {"WS-J": "CDE"}
        # A short value is left-padded by the compiler, which the folder
        # does not model: absent, never wrong.
        assert (
            _fold_3(
                "           MOVE 'AB' TO WS-J\n           DISPLAY WS-J\n           STOP RUN.\n"
            )
            == {}
        )


class TestFinding9PowerAssociativity:
    def test_exponentiation_chains_fold_left_to_right(self):
        assert _fold_3(
            "           COMPUTE WS-A = 2 ** 3 ** 2\n"
            "           DISPLAY WS-A\n"
            "           STOP RUN.\n"
        ) == {"WS-GRP.WS-A": "64"}
        assert _fold_3(
            "           COMPUTE WS-A = 2 ** (3 ** 2)\n"
            "           DISPLAY WS-A\n"
            "           STOP RUN.\n"
        ) == {"WS-GRP.WS-A": "512"}
        # A negative exponent is 1 / (2 ** 1) under IBM's *division* rules:
        # into integral PIC 9(3), dmax is 0, so the intermediate quotient is
        # truncated to 0 and IBM stores 0, not 50. Poisoned, not folded
        # (tests/regression/test_const_fold_intermediate_precision.py).
        assert (
            _fold_3(
                "           COMPUTE WS-A = 100 * 2 ** -1\n"
                "           DISPLAY WS-A\n"
                "           STOP RUN.\n"
            )
            == {}
        )

    def test_unary_minus_applies_before_exponentiation(self):
        # IBM hierarchy: unary sign first, then **: (-2) ** 2 + 10 == 14.
        # Read as -(2 ** 2) this folded to 6.
        assert _fold_3(
            "           COMPUTE WS-A = - 2 ** 2 + 10\n"
            "           DISPLAY WS-A\n"
            "           STOP RUN.\n"
        ) == {"WS-GRP.WS-A": "14"}
