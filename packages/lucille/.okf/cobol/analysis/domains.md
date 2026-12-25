---
type: Module
title: Domain-Propagation Witness Solver
description: domains.solve (domains.py) -- Decimal-exact numeric grid, float, text, and level-88 enum domain propagation producing concrete Witness values or Unsatisfiable for gen-fixtures.
tags: [analysis, fixtures, domains, solver, witness, decimal]
timestamp: 2026-12-19T00:00:00Z
---

# Domain-Propagation Witness Solver

Phase 4b of `gen-fixtures`: `src/lucille/cobol/analysis/domains.py` turns a
field's `FieldSpec` and list of `FieldConstraint`s (from
[constraints.md](constraints.md)) into a concrete, deterministic `Witness`
value or `Unsatisfiable`.

## API

```python
from lucille.cobol.analysis.domains import (
    solve, Witness, Unsatisfiable, NumericDomain, TextDomain, EnumDomain,
)

result = solve(field_spec, constraints)   # Witness | Unsatisfiable
```

## Domain rules and invariants

* **Decimal everywhere, never float.** `NumericDomain` bounds/exclusions,
  `_apply_numeric` literal parsing, `_rendered_numeric_ok`,
  `scenarios._picture_ceiling`, and `ValueFactory._format_number` /
  `_fit_domain_value` use `Decimal` (with `localcontext(prec=80)` around wide
  multiplications/nudges). Avoids float64 rounding past ~16 digits on `PIC
  9(17)`/`9(18)` keys.
* **Numeric witnesses live on the decimal grid.** `NumericDomain.pick()`
  enumerates integer steps of `10**-decimals` from the grid midpoint (scanning
  up, wrapping to low bound), quantizes exclusions onto the grid, snaps strict
  `gt`/`lt` bounds to representable grid points (`_next_grid_above` /
  `_prev_grid_below`, so `< 0.5` on `PIC 9(3)` gives `hi = 0`), and `solve()`
  re-verifies the rendered witness (`_rendered_numeric_ok`). Pinned by
  `tests/cobol/unit/analysis/test_domains.py::TestA6WitnessOnTheDecimalGrid`.
* **COMP-1 / COMP-2 float domain (#551).** Floating-point fields have no
  PICTURE; `_picture_domain` gives `FieldCategory.FLOAT` a signed
  `[-FLOAT_LIMIT, FLOAT_LIMIT]` (`1E15`) domain on a `FLOAT_DECIMALS` (4)
  grid (matching `scenarios._picture_ceiling`). Equality literals with > 4
  decimals are off-grid and return `Unsatisfiable`
  (`tests/cobol/unit/analysis/test_domains.py::TestFloatDomain`).
* **OCCURS DEPENDING ON counter bounds (#832).** `_initial_numeric_domain`
  clamps fields carrying `odo_counter_bounds` (including standalone 01
  counters linked by `_link_odo_counters_across_records`) to `min..max`
  occurrences so generated counters never overrun tables.
* **Level-88 `EnumDomain` is a preference, not a hard wall (#244).**
  `solve()` tries `EnumDomain(spec.condition_values)` first when a set op is
  present so `NOT TYPE-M` prefers another declared 88 value. Each surviving
  enum candidate is pinned (`eq`) into a fresh `_picture_domain()` and checked
  against every non-set conjunct (`_pinned_picture_domain`) so relational or
  class conjuncts are never ignored. If the enum empties (e.g. `WHEN OTHER`
  excluding all 88s) or no candidate satisfies all conjuncts, `solve()` falls
  back to `_picture_domain()` where `_apply_numeric` / `TextDomain` enforce
  `in_set` / `not_in_set` directly; true contradictions remain `Unsatisfiable`.
* **Quoted literals on numeric fields (#441).** When `FieldConstraint.quoted`
  is set on an unsigned integer DISPLAY item, `_apply` resolves
  `field_constraint.character_digits()`: a matching digit string solves as its
  number, non-matching `eq` returns `Unsatisfiable`, and non-matching `ne`
  narrows nothing.
* **Figurative constants.** Alphanumeric `figurative` fills the field's full
  width (`ZEROS` on `PIC X(3)` -> `"000"`). Unrepresentable binary/null
  figuratives (`LOW-VALUES`, `HIGH-VALUES`, `NULL`) and non-zero figuratives
  against numeric fields (`SPACES`, `QUOTES`, ...) return `Unsatisfiable` on
  positive equality rather than fabricating spaces or arbitrary numbers
  (`tests/cobol/regression/test_domains_unrepresentable_figuratives.py`);
  negated forms narrow nothing.
* **`class_numeric` / `class_alphabetic` (#403).** Narrow `TextDomain`
  (`require_numeric`, `require_alphabetic`; no-op on `NumericDomain`).
  `NUMERIC` checks the full padded width (`size`, not capped at 8).
  `alphabetic_word()` and `alphabetic_class_holds()` (shared with
  `verification.satisfies`) distinguish `ALPHABETIC` (`A-Za-z `),
  `ALPHABETIC-UPPER` (`A-Z `), and `ALPHABETIC-LOWER` (`a-z `; `pick()` tries
  lowercase first).
* **SQLCODE preferences (#840).** `SQLCODE_PREFERENCES` biases synthetic
  `SQL@<line>.SQLCODE` / `FETCH@<line>.SQLCODE` witnesses toward realistic DB2
  codes (`0`, `100`, `-911`, `-805`, `-803`, `-811`, `-904`, `-180`; FETCH
  prefers `100` and `-911` before `0`) over numeric midpoints.
* **Internal structure.** `solve()` delegates enum/preferred candidate lookup
  and rendered-witness verification to `_try_enum_witness`,
  `_try_preferred_witness`, and `_validate_rendered_witness`; `_apply_numeric`
  dispatches figurative, set, and relational constraints to
  `_apply_numeric_figurative`, `_apply_numeric_set`, and
  `_apply_numeric_relation`.

Tests: `tests/cobol/unit/analysis/test_domains.py`.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [constraints.md](constraints.md) -- `ConstraintExtractor` and `FieldConstraint`
* [fixtures-support.md](fixtures-support.md) -- `BoundaryInventoryAnalyzer` and `Literal values`
* [../generators.md](../generators.md) -- `ScenarioPlanner`, `ValueFactory`, `verification.satisfies`
