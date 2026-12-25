---
type: Module
title: Scenario Planning and Verification
description: Phases 5-6 of the gen-fixtures stack — ScenarioPlanner (src/lucille/cobol/generators/scenarios.py: branch/arm targeting, path conditions, cross-record correlation, merging, naming, edge/caller scenarios, fixed families) and self-verification (src/lucille/cobol/generators/verification.py).
tags: [generators, scenarios, verification, gen-fixtures, path-conditions, correlation, coverage]
timestamp: 2026-12-19T00:00:00Z
---

# Scenario Planning and Verification

`src/lucille/cobol/generators/scenarios.py` (Phase 5) turns
`ConstraintReport` and `ProgramFlowAnalyzer`'s CFG into named `PlannedScenario`s
with exact arm coverage accounting. `src/lucille/cobol/generators/verification.py`
independently re-verifies every planned conjunct against the concrete rendered
fixture rows emitted by `ProgramFixtureGenerator` ([fixtures.md](fixtures.md)).

```python
from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.cobol.generators import ProgramLayoutIndex
from lucille.cobol.generators.scenarios import ScenarioPlanner

index = ProgramLayoutIndex.build(ast)
boundary_report = BoundaryInventoryAnalyzer().analyze(ast, index)
constraint_report = ConstraintExtractor().extract(ast, index, boundary_report)
flow_report = ProgramFlowAnalyzer().analyze(ast)
# generate_with_scenarios shares one ProgramContext across all steps

plan = ScenarioPlanner().plan(
    constraint_report, flow_report, boundary_report, mode="all"
)
plan.scenarios           # list[PlannedScenario]: name, intent, field_constraints,
                         # witnesses, row_witnesses, sequence_constraints,
                         # status_overrides, arm_keys, path_gaps, correlations
plan.coverage            # ScenarioCoverage: total_arms == targeted + merged + missed
plan.coverage.details    # list[ArmOutcome]: arm_key, parent_proc, status,
                         # merged_into, reason, origin
```

`ScenarioPlanner.plan(..., *, mode="branches")` defaults to `"branches"`
(`ProgramFixtureGenerator.generate_with_scenarios` defaults to `"happy"`).

## Contents

- [Branch targeting, merging, and naming](#branch-targeting-merging-and-naming)
- [Path conditions](#path-conditions)
- [Cross-record correlation](#cross-record-correlation)
- [Edge and caller scenarios](#edge-and-caller-scenarios)
- [Fixed families (`mode="all"`)](#fixed-families-modeall)
- [Self-verification (`verification.py`)](#self-verification-verificationpy)
- [Tests](#tests)
- [See also](#see-also)

## Branch targeting, merging, and naming

- **CFG join by `(line, column)`:** `ScenarioPlanner.plan()` delegates branch
  and arm targeting to `_BranchArmPlanner` (`plan_all_branches()`,
  `_plan_branch()`, `_plan_arm()`, `_build_arm_scenario()`, `_record_followups()`,
  with `_assemble_arm_scenario()`). `BranchConstraints` joins to `BranchNode` on
  `(line, column)` (both from the statement's `SourceLocation`), never on
  `branch_id` counters or `parent_proc` casing (`scanner.py` uppercases while
  `ConstraintExtractor` preserves case).
- **OR-split arms:** `BranchNode` has one `BranchArm` per slot (`THEN`/`ELSE`/
  `WHEN`/`WHEN_OTHER`), while `ConstraintExtractor` may split into `"ELSE#1"`,
  `"ELSE#2"`, ... Any representation (bare or `#N`) counts the base arm as
  covered; only zero representations are `"missed: ..."`.
- **Unmodeled arms (#509):** arms in `BranchConstraints.unmodeled_arms` (e.g.
  complex `WHEN OTHER`, every SEARCH `AT_END`) carry `[]` meaning "precondition
  unknown". The planner marks them `missed` (`"precondition not modeled: ..."`)
  before solving and appends a note to `ScenarioPlan.unresolved` (propagated to
  `FixtureBundle.unresolved`, so `--strict` exits 2). Unreachable/unsatisfiable
  arms and `WHEN OTHER` following an unsupported WHEN (`_reason_for_missing_arm`)
  are program facts and add no `unresolved` note.
- **Unsatisfiable arms:** each distinct field is solved via `domains.solve()`;
  any `Unsatisfiable` field marks the arm `missed` with `"unsatisfiable: ..."`.
- **Merging (`_merge_candidates`):** greedy, deterministic in `(line, column,
  arm_id)` order. Two candidates merge when they touch disjoint fields (treating
  `CICS@<line>.<field>` as the shared field via `_touched_fields`), agree on
  shared sequence constraints, do not pin two different 01 records of the same
  FD (`_shared_record_areas` / `_record_areas`), and neither is `ends_run`
  (`BranchConstraints.ending_arms`: `STOP RUN`, `GOBACK`, `EXEC CICS RETURN`/
  `XCTL`/`ABEND` #109, or writing a `PERFORM UNTIL` flag). Merging carries both
  candidates' `path_gaps` forward so a merged scenario never falsely reads
  `verified`.
- **Naming (#267):** single arm = `"<proc>: <VERB>@<line> <arm label>"` (verb
  from conjunct `origin` else CFG `branch_type`; OR-split appends `"[WS-A = 'Z']"`
  or `"[alt N]"`). Merged scenarios join arm names with `" + "` (omitting repeated
  `"<proc>: "`), capping at 120 chars with `" (+N more arms)"`; `bundle._unique_names`
  deduplicates repeats (`-2`, `-3`, ...). `ArmOutcome.merged_into` holds the
  final name.

## Path conditions

A scenario must satisfy every enclosing decision along the path to its target
arm, not just the arm's own conjuncts. `ConstraintExtractor` records `enclosing`
`(branch_id, arm_id)` chains (including earlier early-exit guards via `_guard_arm`
in [../analysis/fixtures-support.md](../analysis/fixtures-support.md));
`scenarios._path_options()` + `_solve_with_path()` fold them before solving:

- **Unsatisfiable with path:** e.g. outer `X > 5` with inner `X < 3` lands in
  `missed` (`"unsatisfiable with its own path condition: ..."`).
- **Unmodeled enclosing arms -> `path_gaps`:** any unmodelled enclosing arm adds
  a `PlannedScenario.path_gaps` entry, making the scenario `unverified`. If the
  enclosing arm tests an unfed field (`field not boundary-fed: X`), the gap names
  it (`"(it tests X, which no fixture row feeds: ...)"`).
- **OR-split enclosing arms:** `_register_variants` registers `THEN#1`/`THEN#2`
  with no bare `THEN`. `_path_options` offers every `#N` variant as an
  alternative (capped by `_MAX_PATH_COMBINATIONS`) and keeps the first
  satisfiable combination with the target arm; multi-arm guard ids
  (`WHEN_1|WHEN_2`, `GUARD_ALTERNATIVES`) expand the same way.
- **Cross-paragraph reach (`_ParagraphReach.path_to`, #310):** prepends the arms
  needed to reach `parent_proc` using `ConstraintReport.transfer_sites` and CFG
  incoming edges. Entry paragraphs or any unconditional transfer need nothing; a
  single guarded site folds its arms recursively; multiple guarded sites,
  `GO TO ... DEPENDING ON`, SORT/XML/handler/ALTER transfers, or cycles add a
  `path_gaps` entry. Fall-through counts only when control can run off a
  procedure's end (`_falls_off`); sections flow into their first paragraph and
  return on `PERFORM S`.
- **SEARCH `AT END` (`_ARM_BEARING_ATTRS`):** `_extract_search` registers
  `arms["AT_END"]` with no conjuncts so nested branches record a `path_gaps`
  entry instead of appearing top-level `verified`. Non-branch handlers
  (`ON EXCEPTION`) contribute no arm id.
- **Pre-test loops (#534):** inline `PERFORM UNTIL`/`VARYING`/`TIMES` bodies and
  paragraphs they PERFORM prepend `(entry_id, "ENTER")` pairs via `_loop_path`
  from `ConstraintReport.loop_entries` (`_add_loop_entries`). Entries that cannot
  enter add a `path_gaps` reason via `_loop_gaps` (`"PERFORM@N never runs ..."`).
  Loops entered by initial values or `WITH TEST AFTER` add nothing; retry loops
  pin the prior command's answer.
- **Shared CICS RESP ambiguity:** when several CICS commands share one `RESP`
  field and cannot be told apart, `_shared_response_gaps` adds a `path_gaps`
  entry naming the field and `IF@n` unless the witness is `0` (#525, #527).

## Cross-record correlation

An arm comparing a boundary-fed field against the *previous* record's value
(`IF TXN-BRANCH = WS-PREV-BRANCH`, carried by `MOVE TXN-BRANCH TO
WS-PREV-BRANCH`) produces `BranchConstraints.correlations[arm_id]`
(`CorrelationConstraint`s, [../analysis/fixtures-support.md](../analysis/fixtures-support.md)):

- `ScenarioPlanner.plan()` collects the arm's and exact enclosing arms'
  correlations (`_path_correlations`; an OR-split enclosing arm with a
  correlation adds a `path_gaps` entry).
- `_solve_correlations()` pins two rows in `row_witnesses`: row 1 gets the
  compared field's value (witness or `solve(spec, own)`); row 0 gets a carried-
  field value satisfying the flipped operator against row 1.
- Both fields must belong to one READ boundary's records (`"not read by one READ
  sequence"`) and be satisfiable (`"unsatisfiable: no value of X in the record
  before ..."`), else `missed`.
- Correlated scenarios keep `correlations` (serialized only when non-empty), are
  never merged, and label OR-split disjuncts `[F1-KEY <> previous F1-KEY]`.
- `verify_scenario` checks each correlation (`"<field> vs the previous record's
  <source>"`): `satisfied` if any row `n >= 1` satisfies it against row `n - 1`.

## Edge and caller scenarios

- **Edge scenarios (`_edge_scenarios`):** after merged branch scenarios, each
  targeted arm is emitted once per numeric `<`, `<=`, `>`, `>=` conjunct of its
  own with that field pinned to the exact inclusive/exclusive boundary (`<arm> at
  <FIELD> = <value>`). Never merged; add no `ArmOutcome`.
- **Caller scenarios (`_via_scenario`):** for an arm in a paragraph reached from
  multiple guarded callers (`_ParagraphReach.callers`), emitted once per caller
  with a fully-modelled path (`<arm> via <caller scenario>`, capped at
  `_MAX_CALLERS = 8`), placed between merged and edge scenarios. Never merged,
  add no `ArmOutcome`, and read `verified` (while the base scenario keeps its
  `"reached from N places"` gap). Only direct callers are split. Tests:
  `tests/cobol/regression/test_shared_paragraph_callers.py`.

## Fixed families (`mode="all"`)

- **empty input:** one combined scenario setting `SequenceConstraint(length=0)`
  on every `IN` READ and `status_overrides = "100"` on every `IN` SQL boundary
  *except* statements with `StatementSite.always_one_row` (aggregate `SELECT`
  without `GROUP BY`).
- **error status:** one scenario per *declared* handler (`INVALID_KEY` -> `"23"`,
  or `"22"` on WRITE; CALL `ON_EXCEPTION` -> `"12"`; OPEN INPUT/I-O/EXTEND with
  `status_field` -> `"35"`, never OPEN OUTPUT). File statements fail per site
  (`site_status_key`: `"READ:F@99"`) so other READs on the same file keep running.
- **file status (`_file_status_scenarios`):** one scenario per `(statement,
  code)` tested in `ConstraintReport.status_tests`, filtered via
  `_eligible_file_status_codes()` / `_narrow_status_codes()` against
  `_STATUS_CODES_BY_OPERATION` and `_IMPOSSIBLE_BY_ORGANIZATION` (no `"02"`/`"2x"`
  on sequential, no `"34"` on indexed/relative, no `"23"` on sequential READ,
  `"02"` only if `StatementSite.duplicate_key`, never `"35"` on OPEN OUTPUT). A
  program testing only `"00"` gets `_TYPICAL_FAILURE` (or
  `_TYPICAL_SEQUENTIAL_FAILURE`: `"34"` on WRITE, `"44"` on REWRITE). Capped at
  `_MAX_FILE_STATUS_SCENARIOS` (40); skips pairs already in error status.
- **Path pinning for both status families (`_StatusPath.pin`):** pins the path
  to `ConstraintReport.statement_sites` (via `_ParagraphReach` + enclosing arms
  + enclosing `INVALID KEY` failure codes); unpinnable guards go to `path_gaps`.
- **boundary values:** two combined scenarios (`"minimum"` / `"maximum"`) pinning
  every constrained numeric field via `eq` (not `ge`/`le`, since `domains.solve()`
  returns midpoints): `-ceiling` or `0` vs `ceiling`; ODO counters use their
  table's bounds rather than PIC; `COMP-1`/`COMP-2` use `-/+domains.FLOAT_LIMIT`
  (#551); `CICS@<line>.<field>` collapses to the shared field (#527).

## Self-verification (`verification.py`)

`verify_scenario(planned, scenario) -> ScenarioVerification` (`status`:
`"verified"`/`"unverified"`, `fields: list[FieldVerdict]` of `field`/`status`/
`detail`/`rows`, `gaps`; `None` for `mode="happy"`) re-evaluates every planned
conjunct directly against the concrete rendered strings emitted into the
scenario's fixtures (and `entry_parameters`), completely independent of the
solver:

- **Per-field verdicts:** `satisfied` (some row satisfies every conjunct),
  `violated` (present and no row satisfies), `absent` (no fixture emits the
  field), or `unknown` (cannot decide from rendered strings, e.g. alphanumeric
  `PIC X(10)` ordered against numeric `0`; equality still resolves on mixed
  types).
- **Category-aware comparison (#383):** numeric comparison only on numeric fields
  (or fieldless constraints); alphanumeric fields compare space-padded characters
  (`'1'` != `'01'`).
- **Quoted literal on numeric field (#441):** `FieldConstraint.quoted` (unsigned
  integer DISPLAY compared to quoted literal, e.g. `IF IN-N = '5'` on `PIC 9(3)`
  -> `'005'` vs `'5  '`) checks `_character_relational` with zero-padded digits
  against space-padded literal (`unknown` if ordering literal is non-digits or
  wrong width).
- **Alphabetic classes (#403):** `class_alphabetic` calls
  `domains.alphabetic_class_holds()` preserving `ALPHABETIC-UPPER` /
  `ALPHABETIC-LOWER` case (ASCII letters + spaces only; `_render_constraint`
  names the exact word).
- **Demotion on `violated` (#244):** `generate_with_scenarios` runs
  `_demote_violated_arms`, re-counting every `targeted`/`merged` arm of a
  scenario with any `violated` field as `missed` (`"witness failed verification:
  ..."`) and adding a `bundle.unresolved` entry so `gen-fixtures --strict` exits
  2. `absent`/`unknown` do not demote (`unverified` already flags them). CLI
  `gen-fixtures` prints unverified summaries on stderr (keeping stdout JSON-only),
  and `lu mock generate --with-data` renders `*> UNVERIFIED:` comments.

## Tests

- `tests/cobol/unit/test_scenario_planner.py` — THEN/ELSE targeting, merging,
  unsatisfiable arms, fixed families, coverage accounting
- `tests/cobol/integration/test_scenario_planner_corpus.py` —
  `examples/cobol/shamrice/*.cbl` (`branches` & `all`)
- `tests/cobol/unit/generators/test_scenario_verification.py` /
  `test_row_witnesses.py` / `test_cross_record_correlation.py` (incl. GnuCOBOL
  run of `tests/cobol/samples/correlation/BRKRPT.cbl`)
- `tests/cobol/regression/test_shared_paragraph_callers.py`,
  `test_issue_525_shared_cics_resp_witness.py`,
  `test_issue_527_nested_cics_resp_checks.py`

## See also

- [fixtures.md](fixtures.md) — `ProgramFixtureGenerator`, `FixtureBundle`,
  expectations tiers 1-2, COMMAREA/CICS, `.cut` emitter
- [program-layout.md](program-layout.md) — `ProgramLayoutIndex`
- [../analysis/fixtures-support.md](../analysis/fixtures-support.md) —
  `BoundaryInventoryAnalyzer`, `ConstraintExtractor`, `domains.solve()`,
  `ConstantFolder`, `invocation_counts`
- [../generators.md](../generators.md) — generators routing page
