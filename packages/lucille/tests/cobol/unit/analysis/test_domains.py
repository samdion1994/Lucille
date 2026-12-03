"""Unit tests for the Phase 4 constraint solver (lucille.cobol.analysis.domains).

Property-style: for every solved witness, (a) re-checking the constraint set
against the witness value passes, and (b) the rendered value is assignable to
the field (never exceeds its PICTURE). Empty-domain cases return
Unsatisfiable with a reason, never a value.
"""

from __future__ import annotations

import json
import random

import pytest

from lucille.cobol import ErrorRecoveryMode, parse_cobol
from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor, FieldConstraint
from lucille.cobol.analysis.domains import Unsatisfiable, Witness, solve
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from lucille.cobol.generators.scenarios import _picture_ceiling
from lucille.cobol.layout.fields import FieldCategory, FieldSpec
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.layout.program import ResolvedField
from lucille.cobol.layout.values import ValueFactory
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem
from tests.cobol._builders import FAIL_FAST, parse


def _numeric_spec(
    name: str = "WS-QTY",
    integer_digits: int = 3,
    decimal_digits: int = 0,
    is_signed: bool = False,
    condition_values: tuple[str, ...] = (),
) -> FieldSpec:
    picture = ("S" if is_signed else "") + f"9({integer_digits})"
    return FieldSpec(
        name=name,
        path=(name,),
        column=name,
        level=5,
        picture=picture,
        usage="DISPLAY",
        category=FieldCategory.NUMERIC,
        size=integer_digits + decimal_digits,
        integer_digits=integer_digits,
        decimal_digits=decimal_digits,
        is_signed=is_signed,
        condition_values=list(condition_values),
    )


def _text_spec(
    name: str = "WS-STATUS",
    size: int = 1,
    condition_values: tuple[str, ...] = (),
) -> FieldSpec:
    return FieldSpec(
        name=name,
        path=(name,),
        column=name,
        level=5,
        picture=f"X({size})",
        usage="DISPLAY",
        category=FieldCategory.ALPHANUMERIC,
        size=size,
        integer_digits=0,
        decimal_digits=0,
        is_signed=False,
        condition_values=list(condition_values),
    )


def _resolved(spec: FieldSpec) -> ResolvedField:
    record = CobolDataItem(name="WS-REC", level=1, location=SourceLocation(1, 1))
    return ResolvedField(spec=spec, section="working_storage", record=record)


def _constraint(
    spec: FieldSpec, op: str, values: tuple[str, ...], negated: bool = False
) -> FieldConstraint:
    return FieldConstraint(
        field=_resolved(spec), op=op, values=values, origin="TEST", negated=negated
    )


def _float_spec(name: str = "WS-FLT", usage: str = "COMP-2") -> FieldSpec:
    """A PICTURE-less float the way layout.py builds one: 9 integer digits,
    no decimals, unsigned -- a placeholder the solver must not use (#551)."""
    return FieldSpec(
        name=name,
        path=(name,),
        column=name,
        level=5,
        picture=None,
        usage=usage,
        category=FieldCategory.FLOAT,
        size=4 if usage == "COMP-1" else 8,
        integer_digits=9,
        decimal_digits=0,
        is_signed=False,
    )


class TestFloatDomain:
    @pytest.mark.parametrize("usage", ["COMP-1", "COMP-2"])
    def test_negative_bound_is_satisfiable(self, usage):
        spec = _float_spec(usage=usage)
        result = solve(spec, [_constraint(spec, "lt", ("-100",))])
        assert isinstance(result, Witness), result
        assert float(result.value) < -100

    @pytest.mark.parametrize("usage", ["COMP-1", "COMP-2"])
    def test_fractional_interval_is_satisfiable(self, usage):
        spec = _float_spec(usage=usage)
        result = solve(
            spec,
            [_constraint(spec, "gt", ("0.25",)), _constraint(spec, "lt", ("0.75",))],
        )
        assert isinstance(result, Witness), result
        assert 0.25 < float(result.value) < 0.75

    def test_negative_fraction_equality_is_kept_exactly(self):
        spec = _float_spec()
        result = solve(spec, [_constraint(spec, "eq", ("-2.5",))])
        assert isinstance(result, Witness), result
        assert float(result.value) == -2.5


class TestNumericInterval:
    def test_gt_lt_produces_witness_in_range(self):
        spec = _numeric_spec(integer_digits=3)
        result = solve(
            spec, [_constraint(spec, "gt", ("10",)), _constraint(spec, "lt", ("100",))]
        )
        assert isinstance(result, Witness)
        assert 10 < float(result.value) < 100

    def test_contradictory_eq_is_unsatisfiable(self):
        spec = _numeric_spec(integer_digits=3)
        result = solve(
            spec, [_constraint(spec, "eq", ("5",)), _constraint(spec, "eq", ("6",))]
        )
        assert isinstance(result, Unsatisfiable)
        assert result.reason

    def test_eq_then_ne_same_value_is_unsatisfiable(self):
        spec = _numeric_spec(integer_digits=3)
        result = solve(
            spec, [_constraint(spec, "eq", ("5",)), _constraint(spec, "ne", ("5",))]
        )
        assert isinstance(result, Unsatisfiable)

    def test_witness_never_exceeds_picture_digits(self):
        spec = _numeric_spec(integer_digits=2)  # PIC 9(2), max 99
        result = solve(spec, [_constraint(spec, "ge", ("0",))])
        assert isinstance(result, Witness)
        assert len(result.value.lstrip("-")) <= 2

    def test_signed_field_allows_negative(self):
        spec = _numeric_spec(integer_digits=3, is_signed=True)
        result = solve(spec, [_constraint(spec, "lt", ("0",))])
        assert isinstance(result, Witness)
        assert float(result.value) < 0

    def test_unsigned_field_never_goes_negative(self):
        spec = _numeric_spec(integer_digits=3, is_signed=False)
        result = solve(spec, [])
        assert isinstance(result, Witness)
        assert float(result.value) >= 0


class TestEnumDomain88:
    def test_in_set_picks_a_declared_value(self):
        spec = _text_spec(size=1, condition_values=("A", "B"))
        result = solve(spec, [_constraint(spec, "in_set", ("A", "B"))])
        assert isinstance(result, Witness)
        assert result.value in ("A", "B")

    def test_not_in_set_excludes(self):
        spec = _text_spec(size=1, condition_values=("A", "B"))
        result = solve(spec, [_constraint(spec, "not_in_set", ("A",))])
        assert isinstance(result, Witness)
        assert result.value == "B"

    def test_excluding_every_88_value_falls_back_to_the_picture_domain(self):
        """The level-88 enum is a *preference*, not the field's domain. A
        `not_in_set` covering every declared 88 value -- exactly what an
        `EVALUATE TRUE / WHEN <88> ... WHEN OTHER` chain's OTHER arm negates
        to -- empties the enum, but the field's PICTURE still admits plenty
        of other values, so a witness outside the enum is the right answer.
        Reporting Unsatisfiable here (as this used to) made every WHEN OTHER
        scenario a miss for a branch that is perfectly reachable."""
        spec = _text_spec(size=1, condition_values=("A",))
        result = solve(spec, [_constraint(spec, "not_in_set", ("A",))])
        assert isinstance(result, Witness)
        assert result.value != "A"

    def test_enum_still_preferred_when_it_survives_the_exclusion(self):
        """The fallback must not cost us the *useful* witness in the ordinary
        case: with one declared value left, that declared value wins over an
        arbitrary PICTURE-admissible string."""
        spec = _text_spec(size=1, condition_values=("A", "B"))
        result = solve(spec, [_constraint(spec, "not_in_set", ("A",))])
        assert isinstance(result, Witness)
        assert result.value == "B"

    def test_contradictory_set_constraints_are_still_unsatisfiable(self):
        """The picture-domain fallback is not a way to launder a genuine
        contradiction: `in_set ("A")` AND `not_in_set ("A")` has no witness
        in the enum OR in the PICTURE domain."""
        spec = _text_spec(size=1, condition_values=("A", "B"))
        result = solve(
            spec,
            [
                _constraint(spec, "in_set", ("A",)),
                _constraint(spec, "not_in_set", ("A",)),
            ],
        )
        assert isinstance(result, Unsatisfiable)

    def test_numeric_field_enforces_not_in_set_after_fallback(self):
        """A numeric level-88 field whose enum is emptied falls back to the
        NUMERIC domain, where `not_in_set` must be enforced as an exclusion
        -- not silently no-op'd into a witness that violates it.

        The `le 14` bound is load-bearing, not incidental: it puts the
        domain's deterministic midpoint witness exactly on 7, the excluded
        value. Without it the midpoint of a bare PIC 9(2) is ~50, which
        satisfies the assertion whether or not `not_in_set` was enforced --
        a test that passes for the wrong reason. It did exactly that once,
        while `_apply_numeric`'s set-op branch sat below the catch-all
        guard and was unreachable."""
        spec = _numeric_spec(integer_digits=2)
        spec.condition_values = ["7"]
        result = solve(
            spec,
            [
                _constraint(spec, "le", ("14",)),
                _constraint(spec, "not_in_set", ("7",)),
            ],
        )
        assert isinstance(result, Witness)
        assert int(result.value) != 7
        assert int(result.value) <= 14

    def test_numeric_in_set_narrows_to_a_member_after_fallback(self):
        """The other half of the same branch: `in_set` on a numeric fallback
        domain must narrow to one of the listed values, not no-op."""
        spec = _numeric_spec(integer_digits=2)
        spec.condition_values = ["7"]
        result = solve(spec, [_constraint(spec, "in_set", ("7", "9"))])
        assert isinstance(result, Witness)
        assert int(result.value) in (7, 9)


class TestTextDomain:
    def test_eq_literal(self):
        spec = _text_spec(size=3)
        result = solve(spec, [_constraint(spec, "eq", ("XYZ",))])
        assert isinstance(result, Witness)
        assert result.value == "XYZ"

    def test_conflicting_eq_is_unsatisfiable(self):
        spec = _text_spec(size=3)
        result = solve(
            spec, [_constraint(spec, "eq", ("AAA",)), _constraint(spec, "eq", ("BBB",))]
        )
        assert isinstance(result, Unsatisfiable)

    def test_unconstrained_text_picks_something_within_size(self):
        spec = _text_spec(size=4)
        result = solve(spec, [])
        assert isinstance(result, Witness)
        assert len(result.value) <= 4


class TestFigurative:
    def test_figurative_spaces_on_text(self):
        spec = _text_spec(size=3)
        result = solve(spec, [_constraint(spec, "figurative", ("SPACES",))])
        assert isinstance(result, Witness)
        assert result.value == ""

    def test_figurative_zero_on_numeric(self):
        spec = _numeric_spec(integer_digits=3)
        result = solve(spec, [_constraint(spec, "figurative", ("ZEROS",))])
        assert isinstance(result, Witness)
        assert float(result.value) == 0

    def test_negated_figurative_zero_excludes_zero(self):
        spec = _numeric_spec(integer_digits=1)
        result = solve(spec, [_constraint(spec, "figurative", ("ZERO",), negated=True)])
        assert isinstance(result, Witness)
        assert float(result.value) != 0


class TestWitnessSatisfiesConstraints:
    """Every solved witness, re-checked against its own constraint set,
    passes -- independent of the solver's internal domain bookkeeping."""

    @staticmethod
    def _satisfies(value: object, constraint: FieldConstraint) -> bool:
        if constraint.op == "eq":
            return value == constraint.values[0]
        if constraint.op == "ne":
            return value != constraint.values[0]
        if constraint.op in ("gt", "ge", "lt", "le"):
            n = float(value)  # type: ignore[arg-type]
            target = float(constraint.values[0])
            return {
                "gt": n > target,
                "ge": n >= target,
                "lt": n < target,
                "le": n <= target,
            }[constraint.op]
        if constraint.op == "in_set":
            return value in constraint.values
        if constraint.op == "not_in_set":
            return value not in constraint.values
        return True

    def test_numeric_interval_witness_round_trips(self):
        spec = _numeric_spec(integer_digits=3)
        constraints = [
            _constraint(spec, "ge", ("20",)),
            _constraint(spec, "le", ("30",)),
        ]
        result = solve(spec, constraints)
        assert isinstance(result, Witness)
        for c in constraints:
            assert self._satisfies(float(result.value), c)

    def test_enum_witness_round_trips(self):
        spec = _text_spec(size=1, condition_values=("A", "B", "C"))
        constraints = [_constraint(spec, "in_set", ("B", "C"))]
        result = solve(spec, constraints)
        assert isinstance(result, Witness)
        for c in constraints:
            assert self._satisfies(result.value, c)

    def test_never_returns_a_value_when_unsatisfiable(self):
        spec = _numeric_spec(integer_digits=1)  # max 9
        result = solve(
            spec, [_constraint(spec, "ge", ("5",)), _constraint(spec, "le", ("2",))]
        )
        assert isinstance(result, Unsatisfiable)


class TestEnumDomainHonoursRelationalConjuncts:
    """Issue #244: a level-88 field with a relational conjunct alongside a set
    op. `IF NOT HIGH-V AND WS-C > 5` (88s LOW-V=1, HIGH-V=9 on PIC 99) used
    to pick the enum's first surviving value, 1 -- which satisfies
    `not_in_set ("9")` and fails `gt 5`, because the enum path treated every
    relational op as a no-op and never re-checked its pick."""

    @staticmethod
    def _spec() -> FieldSpec:
        return _numeric_spec(name="WS-C", integer_digits=2, condition_values=("1", "9"))

    @pytest.mark.parametrize(
        ("op", "admits"),
        [
            ("gt", lambda n: n > 5),
            ("ge", lambda n: n >= 5),
            ("lt", lambda n: n < 5),
            ("le", lambda n: n <= 5),
        ],
    )
    def test_then_arm_witness_satisfies_the_relational_conjunct(self, op, admits):
        spec = self._spec()
        result = solve(
            spec,
            [
                _constraint(spec, "not_in_set", ("9",)),
                _constraint(spec, op, ("5",)),
            ],
        )
        assert isinstance(result, Witness)
        assert int(result.value) != 9
        assert admits(int(result.value))

    def test_gt_witness_is_inside_the_open_interval(self):
        spec = self._spec()
        result = solve(
            spec,
            [
                _constraint(spec, "not_in_set", ("9",)),
                _constraint(spec, "gt", ("5",)),
            ],
        )
        assert isinstance(result, Witness)
        assert int(result.value) in (6, 7, 8) or int(result.value) > 9

    def test_else_1_arm_still_picks_the_declared_value(self):
        spec = self._spec()
        result = solve(spec, [_constraint(spec, "in_set", ("9",))])
        assert isinstance(result, Witness)
        assert int(result.value) == 9

    def test_else_2_arm_satisfies_le(self):
        spec = self._spec()
        result = solve(spec, [_constraint(spec, "le", ("5",))])
        assert isinstance(result, Witness)
        assert int(result.value) <= 5

    def test_enum_value_that_satisfies_the_relational_op_is_still_preferred(self):
        """The re-check must not cost the useful witness: with `lt 5`, the
        declared value 1 satisfies both conjuncts and stays the answer."""
        spec = self._spec()
        result = solve(
            spec,
            [
                _constraint(spec, "not_in_set", ("9",)),
                _constraint(spec, "lt", ("5",)),
            ],
        )
        assert isinstance(result, Witness)
        assert int(result.value) == 1

    def test_in_set_contradicted_by_a_relational_op_is_unsatisfiable(self):
        """`HIGH-V AND WS-C < 5` has no witness anywhere: the enum's only
        candidate fails `lt 5`, and the picture-domain fallback must still
        report the contradiction rather than hand back 9."""
        spec = self._spec()
        result = solve(
            spec,
            [
                _constraint(spec, "in_set", ("9",)),
                _constraint(spec, "lt", ("5",)),
            ],
        )
        assert isinstance(result, Unsatisfiable)


class TestNumericClassOnAlphanumeric:
    """`IF X IS NUMERIC` tests every character position of the item."""

    def test_numeric_witness_fills_the_whole_field(self):
        """A value shorter than a PIC X(10) is space-padded when moved in,
        and "00000000  " is NOT NUMERIC: the THEN arm was never reached."""
        spec = _text_spec("IN-NAME", size=10)
        result = solve(spec, [_constraint(spec, "class_numeric", ())])
        assert isinstance(result, Witness)
        assert result.value.isdigit()
        assert len(result.value) == 10

    def test_not_numeric_witness_is_still_found(self):
        spec = _text_spec("IN-NAME", size=10)
        result = solve(spec, [_constraint(spec, "class_numeric", (), negated=True)])
        assert isinstance(result, Witness)
        assert not result.value.ljust(10).isdigit()

    def test_short_allowed_literal_is_not_numeric(self):
        """`IF X = '123' AND X IS NUMERIC` on a PIC X(5): "123  " is not
        numeric, so the conjunction has no witness."""
        spec = _text_spec("IN-CODE", size=5)
        result = solve(
            spec,
            [
                _constraint(spec, "eq", ("'123'",)),
                _constraint(spec, "class_numeric", ()),
            ],
        )
        assert isinstance(result, Unsatisfiable)


class TestOdoCounterDomain:
    """The counter of an `OCCURS m TO n DEPENDING ON` table only holds m..n."""

    @staticmethod
    def _counter(low: int = 1, high: int = 5) -> FieldSpec:
        spec = _numeric_spec("DTL-CNT", integer_digits=2)
        spec.odo_counter_bounds = (low, high)
        return spec

    def test_gt_witness_stays_inside_the_occurs_bounds(self):
        """`IF DTL-CNT > 3` used to get 51 (the picture's midpoint) for an
        `OCCURS 1 TO 5`: a loop over the table then ran past its end."""
        spec = self._counter()
        result = solve(spec, [_constraint(spec, "gt", ("3",))])
        assert isinstance(result, Witness)
        assert 3 < int(result.value) <= 5

    def test_value_outside_the_bounds_is_unsatisfiable(self):
        spec = self._counter()
        result = solve(spec, [_constraint(spec, "gt", ("5",))])
        assert isinstance(result, Unsatisfiable)

    def test_lower_bound_is_kept(self):
        spec = self._counter(low=1)
        result = solve(spec, [_constraint(spec, "lt", ("2",))])
        assert isinstance(result, Witness)
        assert int(result.value) == 1


_HEAD = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. HEX.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-F ASSIGN TO INDD.
DATA DIVISION.
FILE SECTION.
FD IN-F.
01 IN-REC.
   05 IN-TYPE PIC X(2).
   05 IN-B    PIC X.
WORKING-STORAGE SECTION.
01 WS-A PIC X.
PROCEDURE DIVISION.
    OPEN INPUT IN-F
    READ IN-F
"""


def _parse(body: str):
    result = parse_cobol(
        _HEAD + body + "    CLOSE IN-F\n    GOBACK.\n",
        free_form=True,
        error_recovery=ErrorRecoveryMode.COLLECT_ALL,
    )
    assert not result.errors
    return result.ast


def _constraints(body: str):
    ast = _parse(body)
    index = ProgramLayoutIndex.build(ast)
    boundaries = BoundaryInventoryAnalyzer().analyze(ast, index)
    return ConstraintExtractor().extract(ast, index, boundaries)


def test_two_byte_hex_literal_fits_a_two_character_field_issue_331() -> None:
    report = _constraints("    IF IN-TYPE = X'0000' DISPLAY 'N' END-IF\n")
    (branch,) = report.branches
    (constraint,) = branch.arms["THEN"]
    assert constraint.values == ("\x00\x00",)
    witness = solve(constraint.field.spec, branch.arms["THEN"])
    assert isinstance(witness, Witness)
    assert witness.value == "\x00\x00"


def _numeric_spec_2(integer_digits: int = 1, decimal_digits: int = 0) -> FieldSpec:
    picture = f"9({integer_digits})" + (
        f"V9({decimal_digits})" if decimal_digits else ""
    )
    return FieldSpec(
        name="WS-N",
        path=("WS-N",),
        column="WS-N",
        level=5,
        picture=picture,
        usage="DISPLAY",
        category=FieldCategory.NUMERIC,
        size=integer_digits + decimal_digits,
        integer_digits=integer_digits,
        decimal_digits=decimal_digits,
        is_signed=False,
        condition_values=[],
    )


def _constraint_2(spec: FieldSpec, op: str, values: tuple[str, ...]) -> FieldConstraint:
    record = CobolDataItem(name="WS-REC", level=1, location=SourceLocation(1, 1))
    return FieldConstraint(
        field=ResolvedField(spec=spec, section="working_storage", record=record),
        op=op,
        values=values,
        origin="TEST",
    )


class TestA6WitnessOnTheDecimalGrid:
    """A-A6: NumericDomain.pick() picks on the field's own decimal grid, so
    the rendered witness can never round back onto an excluded value."""

    def test_pic_9_ne_4_never_renders_4(self):
        # Old behavior: midpoint of [0, 9] was 4.5, which dodged the
        # float-equality exclusion check and RENDERED (rounded) to "4".
        spec = _numeric_spec_2(integer_digits=1)
        result = solve(spec, [_constraint_2(spec, "ne", ("4",))])
        assert isinstance(result, Witness)
        assert result.value != "4"
        assert float(result.value) != 4.0

    def test_decimal_field_witness_is_on_the_grid_and_in_range(self):
        spec = _numeric_spec_2(integer_digits=2, decimal_digits=2)
        result = solve(
            spec,
            [
                _constraint_2(spec, "gt", ("1.25",)),
                _constraint_2(spec, "lt", ("1.27",)),
            ],
        )
        assert isinstance(result, Witness)
        assert result.value == "1.26"  # the only 10^-2 grid point in range

    def test_decimal_exclusion_is_respected_after_quantization(self):
        spec = _numeric_spec_2(integer_digits=2, decimal_digits=2)
        result = solve(
            spec,
            [
                _constraint_2(spec, "ge", ("2.50",)),
                _constraint_2(spec, "le", ("2.52",)),
                _constraint_2(spec, "ne", ("2.51",)),
            ],
        )
        assert isinstance(result, Witness)
        assert result.value in ("2.50", "2.52")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="audit.cbl")
    assert result.ast is not None, result.errors
    return result.ast


def _constraints_2(source: str):
    ast = _ast(source)
    index = ProgramLayoutIndex.build(ast)
    boundaries = BoundaryInventoryAnalyzer().analyze(ast, index)
    return ConstraintExtractor().extract(ast, index, boundaries)


_DATA_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AUDIT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""

# ---------------------------------------------------------------------------
# H2 -- the text domain no longer hands out unsatisfying witnesses
# ---------------------------------------------------------------------------


class TestH2TextDomainWitnesses:
    """`_apply_text` returned "still satisfiable" for every op it did not
    model, so `solve()` returned a witness that did not satisfy it -- and
    the SAME witness for a branch's two opposite arms."""

    CLASS_SOURCE = (
        _DATA_HEADER
        + """\
       01  WS-TXT  PIC X(10).
       PROCEDURE DIVISION.
       MAIN.
           ACCEPT WS-TXT
           IF WS-TXT IS NUMERIC
               DISPLAY "N"
           ELSE
               DISPLAY "A"
           END-IF
           STOP RUN.
"""
    )

    def test_is_numeric_on_a_text_field_gets_a_numeric_witness(self):
        report = _constraints_2(self.CLASS_SOURCE)
        witnesses = {}
        for branch in report.branches:
            for arm, constraints in branch.arms.items():
                result = solve(constraints[0].field.spec, constraints)
                assert isinstance(result, Witness), result
                witnesses[arm] = result.value

        assert witnesses["THEN"].strip().isdigit(), witnesses
        assert not witnesses["ELSE"].strip().isdigit(), witnesses
        # The bug in one line: both arms used to get the same value.
        assert witnesses["THEN"] != witnesses["ELSE"]

    def test_ordering_a_text_domain_is_unsatisfiable_not_satisfied(self):
        """`IF WS-TXT > 0` on a `PIC X` field: an allow/deny set genuinely
        cannot express ordering. Unsatisfiable puts the arm in coverage as
        missed *with this reason*; a witness would have been a claim the
        data does not keep."""
        source = (
            _DATA_HEADER
            + """\
       01  WS-TXT  PIC X(10).
       PROCEDURE DIVISION.
       MAIN.
           ACCEPT WS-TXT
           IF WS-TXT > 0
               DISPLAY "N"
           END-IF
           STOP RUN.
"""
        )
        report = _constraints_2(source)
        constraints = [
            c
            for branch in report.branches
            for cs in branch.arms.values()
            for c in cs
            if c.op in ("gt", "lt", "ge", "le")
        ]
        assert constraints, "expected a relational constraint on the text field"
        for constraint in constraints:
            result = solve(constraint.field.spec, [constraint])
            assert isinstance(result, Unsatisfiable), result
            assert "not modeled" in result.reason


WIDE_LITERAL = "123456789012345678"  # 18 digits: exceeds float64's mantissa

BIG_ID_PROGRAM = f"""       IDENTIFICATION DIVISION.
       PROGRAM-ID. BIGNUM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ACCT-FILE ASSIGN TO 'ACCT'
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  ACCT-FILE.
       01  ACCT-REC.
           05  ACCT-ID      PIC 9(18).
           05  ACCT-NAME    PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-STATUS        PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT ACCT-FILE.
           READ ACCT-FILE
               AT END MOVE 'Y' TO WS-STATUS
           END-READ.
           IF ACCT-ID = {WIDE_LITERAL}
               DISPLAY 'MATCH'
           ELSE
               DISPLAY 'NO MATCH'
           END-IF.
           CLOSE ACCT-FILE.
           STOP RUN.
"""


def _numeric_spec_3(integer_digits, decimal_digits=0, is_signed=False):
    return FieldSpec(
        name="WS-N",
        path=("WS-REC", "WS-N"),
        column="WS-N",
        level=5,
        picture=f"9({integer_digits})",
        usage="DISPLAY",
        category=FieldCategory.NUMERIC,
        size=integer_digits + decimal_digits,
        integer_digits=integer_digits,
        decimal_digits=decimal_digits,
        is_signed=is_signed,
    )


def _constraint_3(spec, op, values):
    record = CobolDataItem(name="WS-REC", level=1, location=SourceLocation(1, 1))
    return FieldConstraint(
        field=ResolvedField(spec=spec, section="working_storage", record=record),
        op=op,
        values=values,
        origin="TEST",
    )


class TestWideNumericPrecision:
    """Finding 1: float64 in the witness pipeline corrupted wide literals."""

    def test_render_preserves_18_digit_literal(self):
        factory = ValueFactory(random.Random(0), DataGeneratorOptions())
        spec = _numeric_spec_3(18)
        assert factory.render(spec, WIDE_LITERAL) == WIDE_LITERAL

    def test_render_preserves_signed_17_digit_literal(self):
        factory = ValueFactory(random.Random(0), DataGeneratorOptions())
        spec = _numeric_spec_3(17, is_signed=True)
        assert factory.render(spec, "-12345678901234567") == "-12345678901234567"

    def test_render_preserves_wide_decimal_literal(self):
        factory = ValueFactory(random.Random(0), DataGeneratorOptions())
        spec = _numeric_spec_3(15, decimal_digits=2)
        assert factory.render(spec, "123456789012345.67") == "123456789012345.67"

    def test_render_still_clamps_overflow(self):
        factory = ValueFactory(random.Random(0), DataGeneratorOptions())
        assert factory.render(_numeric_spec_3(3), "12345") == "999"

    def test_render_still_strips_sign_for_unsigned(self):
        factory = ValueFactory(random.Random(0), DataGeneratorOptions())
        assert factory.render(_numeric_spec_3(4), "-25") == "25"

    def test_solve_eq_wide_literal_is_exact(self):
        spec = _numeric_spec_3(18)
        result = solve(spec, [_constraint_3(spec, "eq", (WIDE_LITERAL,))])
        assert isinstance(result, Witness)
        assert result.value == WIDE_LITERAL

    def test_solve_gt_at_picture_ceiling_is_exact(self):
        spec = _numeric_spec_3(18)
        result = solve(spec, [_constraint_3(spec, "gt", ("999999999999999998",))])
        assert isinstance(result, Witness)
        assert result.value == "999999999999999999"

    def test_picture_ceiling_never_scientific_notation(self):
        # str(float(10**18 - 1)) is '1e+18': wrong value AND a notation the
        # solver mis-parses.
        assert _picture_ceiling(_numeric_spec_3(18)) == "999999999999999999"
        assert _picture_ceiling(_numeric_spec_3(2, decimal_digits=2)) == "99.99"

    def test_generated_fixture_actually_reaches_the_targeted_arm(self):
        """End-to-end: the THEN scenario's READ rows carry the literal
        exactly, so the fixture can actually take the branch that
        ScenarioCoverage reports as targeted."""
        result = parse(BIG_ID_PROGRAM, recovery=FAIL_FAST)
        assert result.errors == []
        index = ProgramLayoutIndex.build(result.ast)
        boundary_report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        bundle = ProgramFixtureGenerator().generate_with_scenarios(
            result.ast, index, boundary_report, mode="branches", seed=7
        )
        data = json.loads(bundle.to_json(bundle_version=1))
        then_scenarios = [s for s in data["scenarios"] if "THEN" in s["name"]]
        assert then_scenarios, [s["name"] for s in data["scenarios"]]
        read_fixtures = [
            f for f in then_scenarios[0]["fixtures"] if f["category"] == "READ"
        ]
        assert read_fixtures
        for row in read_fixtures[0]["sequence"]:
            assert row["ACCT-ID"] == WIDE_LITERAL


class TestConstraintPipelineWideLiteral:
    """The constraint extractor + solver end of finding 1."""

    def test_branch_witnesses_are_exact(self):
        result = parse(BIG_ID_PROGRAM, recovery=FAIL_FAST)
        assert result.errors == []
        index = ProgramLayoutIndex.build(result.ast)
        boundary_report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
        constraint_report = ConstraintExtractor().extract(
            result.ast, index, boundary_report
        )
        eq_witnesses = []
        for branch in constraint_report.branches:
            for constraints in branch.arms.values():
                for constraint in constraints:
                    if constraint.op == "eq":
                        witness = solve(constraint.field.spec, [constraint])
                        assert isinstance(witness, Witness)
                        eq_witnesses.append(witness.value)
        assert eq_witnesses == [WIDE_LITERAL]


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


def _constraints_3(procedure: str):
    ast = _parse_2(procedure)
    index = ProgramLayoutIndex.build(ast)
    boundaries = BoundaryInventoryAnalyzer().analyze(ast, index)
    return ConstraintExtractor().extract(ast, index, boundaries)


def _arm_values(report, arm_prefix: str):
    return [
        (c.op, c.values)
        for branch in report.branches
        for arm, constraints in branch.arms.items()
        if arm.startswith(arm_prefix)
        for c in constraints
    ]


class TestFinding1SignedLiterals:
    def test_if_against_negative_literal_stores_and_solves_the_sign(self):
        report = _constraints_3(
            "           READ IN-FILE\n"
            "           IF IN-NUM = -5\n"
            "               DISPLAY 'T'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        assert _arm_values(report, "THEN") == [("eq", ("-5",))]
        (branch,) = report.branches
        witness = solve(branch.arms["THEN"][0].field.spec, branch.arms["THEN"])
        assert isinstance(witness, Witness) and witness.value == "-5"

    def test_evaluate_when_negative_literal_and_range(self):
        report = _constraints_3(
            "           READ IN-FILE\n"
            "           EVALUATE IN-SN\n"
            "              WHEN -5 DISPLAY 'A'\n"
            "              WHEN -9 THRU -6 DISPLAY 'B'\n"
            "           END-EVALUATE\n"
            "           EVALUATE TRUE\n"
            "              WHEN IN-SN < -3 DISPLAY 'D'\n"
            "           END-EVALUATE\n"
            "           STOP RUN.\n"
        )
        assert _arm_values(report, "WHEN_1") == [("eq", ("-5",)), ("lt", ("-3",))]
        assert _arm_values(report, "WHEN_2") == [
            ("ge", ("-9",)),
            ("le", ("-6",)),
            ("ne", ("-5",)),  # NOT WHEN_1 -- EVALUATE is first-match
        ]
        for branch in report.branches:
            for constraints in branch.arms.values():
                witness = solve(constraints[0].field.spec, constraints)
                assert isinstance(witness, Witness), witness
                assert int(witness.value) < 0

    def test_a_literal_the_numeric_field_cannot_hold_is_unsatisfiable(self):
        report = _constraints_3(
            "           READ IN-FILE\n"
            "           IF IN-NUM = 'X'\n"
            "               DISPLAY 'T'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        # A quoted literal makes it a character comparison (#441), and on a
        # signed field that depends on the ZWB compiler option: not modeled,
        # so the arm is reported rather than solved. An unsigned field
        # gets "unsatisfiable" (tests/cobol/regression/test_issue_441_*).
        (branch,) = report.branches
        assert "THEN" not in branch.arms
        assert any(
            "'X'" in reason and "unsigned integer DISPLAY" in reason
            for reason in branch.unsupported
        )


class TestFinding10TruncatedTextWitness:
    def test_literal_wider_than_the_field_is_unsatisfiable(self):
        report = _constraints_3(
            "           READ IN-FILE\n"
            "           IF IN-X1 = 'AB'\n"
            "               DISPLAY 'T'\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        (branch,) = report.branches
        spec = branch.arms["THEN"][0].field.spec
        result = solve(spec, branch.arms["THEN"])
        assert isinstance(result, Unsatisfiable)
        assert "does not fit" in result.reason
        # The negated arm is still satisfiable, and a fitting literal still solves.
        assert isinstance(solve(spec, branch.arms["ELSE"]), Witness)
        fits = FieldConstraint(branch.arms["THEN"][0].field, "eq", ("A",), "t")
        assert solve(spec, [fits]) == Witness("A")


class TestStrictOffGridBounds:
    """Strict inequalities against off-grid decimals snap to the nearest grid point."""

    def test_unsigned_integer_strict_off_grid_bounds(self):
        spec = _numeric_spec_3(3)
        assert solve(spec, [_constraint_3(spec, "lt", ("0.5",))]) == Witness("0")
        assert solve(spec, [_constraint_3(spec, "gt", ("998.5",))]) == Witness("999")
        assert solve(
            spec,
            [
                _constraint_3(spec, "gt", ("4.5",)),
                _constraint_3(spec, "lt", ("5.5",)),
            ],
        ) == Witness("5")
        assert isinstance(
            solve(spec, [_constraint_3(spec, "lt", ("0",))]), Unsatisfiable
        )
        assert isinstance(
            solve(spec, [_constraint_3(spec, "gt", ("999",))]), Unsatisfiable
        )

    def test_signed_integer_strict_negative_off_grid_bounds(self):
        spec = _numeric_spec_3(3, is_signed=True)
        assert solve(
            spec,
            [
                _constraint_3(spec, "gt", ("-0.5",)),
                _constraint_3(spec, "le", ("0",)),
            ],
        ) == Witness("0")
        assert solve(
            spec,
            [
                _constraint_3(spec, "lt", ("-0.5",)),
                _constraint_3(spec, "ge", ("-1",)),
            ],
        ) == Witness("-1")

    def test_decimal_grid_strict_off_grid_bounds(self):
        spec = _numeric_spec_3(2, decimal_digits=2)
        assert solve(
            spec,
            [
                _constraint_3(spec, "gt", ("1.234",)),
                _constraint_3(spec, "lt", ("1.245",)),
            ],
        ) == Witness("1.24")
