---
type: Module
title: Bundle-driven scaffolding (--with-data, --rows, --placeholder)
description: How lucille.mock turns a lucille.cobol FixtureBundle into populated .cut suites -- fixture_bundle.py, call_arguments.py, normalize.py, boundary key join, bundle.py, counts.py, and --rows/--placeholder downgrades.
tags: [dsl, generator, fixture-bundle, with-data, placeholder, counts]
timestamp: 2026-12-23T00:00:00Z
---

# Bundle-driven scaffolding (`--with-data`, `--rows`, `--placeholder`)

When `scaffold_cut(suite_name, surface, bundle=bundle, placeholder_keys=...)` receives a
`FixtureBundle` (from `generate --with-data` or `--fixtures`), it delegates to
`_scaffold_with_bundle` (emitting bundle notes via `_emit_bundle_notes` and building each
scenario case via `_build_scenario_case_lines`, `_scenario_directives`,
`_apply_conditional_call_count_overrides`, `_apply_source_and_scope_overrides`,
`_apply_use_procedure_overrides`, and `_render_scenario_checks`). This page covers the
bundle loader, CALL-argument backfill, normalization passes, boundary key join, body
generation, exact call-count analysis, and `--rows` / `--placeholder` downgrades.

## Contents

- [Bundle loader (`dsl/fixture_bundle.py`)](#bundle-loader-dslfixture_bundlepy)
- [CALL-argument backfill (`dsl/call_arguments.py`)](#call-argument-backfill-dslcall_argumentspy)
- [Normalization passes (`generator/normalize.py`)](#normalization-passes-generatornormalizepy)
- [Boundary key join & physical site grouping](#boundary-key-join--physical-site-grouping)
- [Per-category bundle bodies & data formatting](#per-category-bundle-bodies--data-formatting)
- [Exact call counts & expectations (`generator/counts.py`)](#exact-call-counts--expectations-generatorcountspy)
- [`--rows` and `--placeholder` downgrades](#--rows-and---placeholder-downgrades)
- [Lint gate & contract tests](#lint-gate--contract-tests)
- [See also](#see-also)

## Bundle loader (`dsl/fixture_bundle.py`)

Lightweight JSON loader for `lucille.cobol`'s `ProgramFixtureGenerator` output (schema:
[fixture-bundle-schema.md](../../../design/cobol/fixture-bundle-schema.md)):

- Entry points: `load_fixture_bundle(path)` / `parse_fixture_bundle(data)` ->
  `FixtureBundle` (holding `Scenario`, `BoundaryFixture`, `FieldSpec`, `Expectation`, and
  `inline_fixtures`).
- Raises `UnsupportedBundleVersionError` on unknown schema versions and
  `MalformedBundleError` on structural errors (including validating `coverage` as a JSON
  object via `_object` and validating v2 `scenarios`/`fixtures` lists inside
  `inline_fixtures`).
- `Scenario.verification` carries `verified`/`unverified` branch verdicts; older v1 bundles
  without `verification` are treated as "no verdict recorded" (never unverified).
- `Scenario.entry_copies` carries COMMAREA copy metadata consumed by
  `scaffold._entry_copy_lines`.

## CALL-argument backfill (`dsl/call_arguments.py`)

`lucille.cobol`'s `ProgramLayoutIndex` only indexes elementary fields and `01`/`77`
records, so `CALL` `USING` arguments naming sub-01 groups (`05 WS-PARMS`) or single-index
table elements (`WS-CODE(WS-I)`) arrive as `unresolved` notes. `fill_call_arguments`
backfills them from the program's `DATA DIVISION` via `argument_fields` (split into
`_parse_argument_reference` and `_flatten_argument_specs`; best-effort, so failures leave
the bundle unchanged):

- Sub-01 group / unsubscripted item: flattened via `flatten_record` into elementary fields.
- Single-subscript table element: fields of one occurrence `MOVE`d through the site's own
  subscript expression (`MOVE ... TO WS-CODE(WS-I)`).
- Non-data arguments (`is_non_data_argument`: literals, `_FIGURATIVES`, `OMITTED`,
  `LENGTH OF`, `ADDRESS OF`, `FUNCTION ...`): note dropped with no field generated.
- Reference-modified, multi-subscript, or ambiguous arguments retain their `unresolved`
  note. OUT-only arguments receive a `stub` expectation.

## Normalization passes (`generator/normalize.py`)

Before directives or counts are built, `_scaffold_with_bundle` runs normalization passes on
the bundle in order:

1. `_with_site_lines` (must run first; splits into `_site_lines_by_key`,
   `_bundle_lines_by_key`, and `_compute_line_remapping`): remaps fixture line numbers onto
   `lucille.mock`'s own `BoundarySite` line numbers (preserving per-`(category, key)` site
   order) so bundles generated under a different copybook expansion still match `READ`
   sites and `AT END` clauses.
2. `_with_read_forms` & `_with_open_modes`: qualifies `READ` and `OPEN` fixture keys when
   `split_read_files` / `split_open_files` split a file into multiple forms/modes, dropping
   key fields set by the program on keyed `READ`s and fixing impossible statuses.
3. `_with_accept_keys`: normalizes `ACCEPT` fixture keys to match `MockSurface`.
4. `_with_site_call_counts`: restores per-site counts for keys left uncounted by v3.1+
   bundles (skipping `error status:` / `file status NN:` failure scenarios via
   `_is_failure_path_scenario`) so downstream count/demotion analysis runs uniformly.
5. `_with_error_outcomes`: for failure scenarios (`error status: <VERB> <KEY> <cond>`) where
   no fixture of the key already fails, injects the failing code (`ON EXCEPTION`/`ON
   OVERFLOW` -> `"EX"`, `INVALID KEY` -> `22` for `WRITE` else `23`, `AT END` -> `10`) into
   its status field or `MOCK_OUTCOME_FIELD` (`UT-MOCK-STATUS`), creating a `STATUS_ONLY`
   fixture for output verbs (`WRITE`/`REWRITE`).
6. `_sql_statement_counts`: assigns per-site counts to SQL stub statements (`INSERT`,
   `UPDATE`, `DELETE`), matching statement sites only on a whole-name boundary
   (`_starts_with_name` so `DELETE FROM CUST` does not match `DELETE FROM CUSTOMER_X`).

## Boundary key join & physical site grouping

- **One `TESTCASE` per `bundle.scenarios[]`**: enters `scenario.entry` (falling back to
  `_first_paragraph` — first named section or paragraph — when `entry == ""`, e.g., IMS
  `ENTRY 'DLITCBL'`; `generate --with-data` exits 1 if zero cases are produced).
  Scenarios whose rendered body (ignoring comments) duplicates an earlier case
  (`_case_identity`) are dropped, with a `*> NOTE:` under `TESTSUITE` and a stderr note.
- **Reachability filter**: only boundaries reachable from the scenario's entry
  (`ProgramContext.reachable_from`, or main-line `THRU` range) are mocked, preventing
  `UNMATCHED_MOCK`.
- **Key-set join (`keys.py`)**: compares `_mock_boundary_keys(surface)` (expanding every
  key in `site.keys` for multi-file `OPEN`/`CLOSE`) against `_bundle_boundary_keys(bundle)`
  (all fixture keys plus `call_count`/`stub` expectation refs so OUT-direction boundaries
  like `WRITE` and SQL `INSERT`/`UPDATE`/`DELETE` are included). Disagreements print to
  stderr via `_warn_on_key_mismatch`. Expected one-sided shapes excluded from warnings:
  - Mock-only: `RELEASE`/`RETURN` (`_BUNDLELESS_CATEGORIES`) and all-OUT `CALL`/`DYNCALL`
    boundaries (`_program_supplied_call_keys`).
  - Bundle-only: `SQL`/`CICS`/`DLI` keys covered by a shorter generated prefix key
    (`_covered_by_shorter_key`), with a separate warning if the longer key carried distinct
    records (`_bundle_data_keys`) or a different outcome status (`_status_dropped`).
- **Physical-site grouping (`bundle._bundle_mock_directives`)**: groups scenario fixtures by
  `id(site)` via `_group_scenario_fixtures` rather than key so a multi-file `OPEN`/`CLOSE`
  emits one directive under `file_op_key` with merged status moves
  (`_merged_status_only_body`, writing `UT-MOCK-STATUS` as a `MOVE`, never
  `FILE-STATUS IS`), avoiding `AMBIGUOUS_MOCK`. Any reachable mock key absent from the
  bundle gets a bundle-less placeholder via `_append_uncovered_placeholders` (calling
  `_directive_for`), and loop-driving call-count overrides cascade to sibling boundaries in
  the same paragraph via `_cascade_loop_call_count_overrides`. Returns `(lines,
  declared_keys, call_count_overrides)` where `declared_keys` strictly gates `VERIFY`
  emission so `VERIFY_WITHOUT_MOCK` never fires.

## Per-category bundle bodies & data formatting

`_bundle_directive_for_group` / `_bundle_directive_for` (delegating downgrades to
`_downgraded_bundle_body` / `_downgraded_read_body` and single-row bodies to
`_single_row_directive_body` / `_append_loop_end_lines`) render bodies by boundary shape:

- **Status-only (`OPEN`/`CLOSE`/`START`/`UNLOCK`/`DELETE`)**: `_status_only_body` emits
  `FILE-STATUS IS` only for non-`"00"`/`"0"` statuses (file-ops default to `"00"`); SQL
  always sets `SQLCODE` explicitly (`MOVE 0 TO SQLCODE` when omitted).
- **Single-row (`READ`/`ACCEPT`/`WRITE`/`CICS`/`CALL`)**: `_single_row_body` emits plain
  field `MOVE`s. `SELECT`/`FETCH` filters to `into_variables` (`_sql_output_layout`);
  `CICS` filters via `_cics_output_layout`, `receive_map_layout`, and `_cics_resp_names`.
- **Multi-row `READ`**: `_read_body` emits an `EVALUATE TRUE` / `WHEN <tally> = N` chain
  (intentionally not `MOCK READ ... ROWS` sugar, which is hand-authoring syntax). A keyed
  `READ` whose rows move nothing omits the `EVALUATE`; an empty row emits `CONTINUE`.
  Failed `READ`s with non-`0x` status are status-only (`02`/`04` keep the record).
- **Multi-row `SQL FETCH`**: `_sql_wants_rows` (looped fetch via `_is_looped_fetch`) emits
  real `MOCK SQL "..." ROWS (...) END-MOCK` sugar via `_sql_rows_directive`.
- **Field & value rules (`rows.py`)**:
  - Fixture `RECORD.FIELD` names use the leaf (or `FIELD OF RECORD` when ambiguous; an
    ambiguous `EXPECT` leaf becomes a stub comment).
  - `_bundle_rendered_value` renders numeric `FieldSpec` categories bare and others quoted
    and escaped; honors `ProgramContext.decimal_comma` (`DECIMAL-POINT IS COMMA`, writing
    `9,99` in mock `MOVE`s, SQL `ROWS`, and Tier 2 `EXPECT`s).
  - `POINTER` -> `SET <field> TO NULL` in mock bodies (`*>` comment in case setup);
    `INDEX` -> skipped; `alphanumeric-edited` -> reference-modified `MOVE "..." TO F(1:)`
    so `cobc` does not re-edit the bytes.
  - `RECORD VARYING ... DEPENDING ON`: `_row_move_lines` appends `MOVE <length> TO <item>`
    (`_record_length_move`, via `VaryingLength.from_fd_clauses`, clamped to FD bounds).
  - `UNSTRING` targets: `ProgramContext.unstring_layouts` rebuilds single-delimiter
    `UNSTRING` input fields with matching delimiters and target-sized parts
    (`_delimited_value`).

## Exact call counts & expectations (`generator/counts.py`)

- **Exact-count scope (`analysis/exact_counts.py`)**: a `VERIFY ... WAS CALLED n TIMES`
  line is emitted only when every reachable site of the key is in `exact_count_scope`
  (passing main-line `THRU` when used):
  - For non-`READ`/`RETURN` categories, looping `PERFORM`s, inline loop bodies, repeated
    straight `PERFORM`s, conditional branches, `GO TO` / `SORT` / `XML` targets, sites
    after a conditional stop or `GO TO`, and keys with any site outside the entry's
    reachable set are all out of scope and demoted to `*> VERIFY <mock> WAS CALLED <count
    not exact ...>` (`_LOOPED_SITE_REASON`, `_UNREACHED_SITE_REASON`,
    `_SEVERAL_SITES_REASON`, etc.).
  - `READ`/`RETURN` use `exact_count_scope(..., loops_exact=True)` (counting the bundle's
    row model), **except** a `READ` with no `AT END` in a loop (`_NO_END_READ_REASON`,
    unless covered by `status_read_eof`) or a `READ` inside a loop whose rows can trigger
    an early stop or loop-flag exit (`analysis.row_stops.RowStops`, `_early_exit_read_keys`,
    `_EARLY_EXIT_READ_REASON`).
  - `_once_per_site_counts` pins one-shot categories (`_ONE_SHOT_CATEGORIES`) to their
    reachable site count when all sites are in exact scope.
  - `run --record-expectations` promotes demoted count comments into exact `VERIFY` lines.
- **Expectation tiers (`_render_expectation`)**:
  - Tier 1 (`call_count`): `VERIFY` gated on `declared_keys` and `call_count_overrides`.
  - Tier 2 (`field_equals`): `EXPECT <name> TO BE <value>` formatted via
    `dsl.pictures.render_expect_value` using `ProgramContext.pictures`.
  - Tier 3 (`stub`): `*> STUB EXPECT ...`. Boundary-level `"CAT:KEY"` refs are dropped only
    when a live `VERIFY` was actually emitted for that key (`_rendered_call_count_refs`).
    `WRITE`/`REWRITE`/`RELEASE` (`_RECORD_OUTPUT_CATEGORIES`) render as `*> STUB EXPECT
    <record> -- last record written by <VERB> <record>` so `--record-expectations` records
    the output buffer. Unrecordable CICS `"CICS:<key>"` stubs are omitted when
    `ProgramContext` is present (replaced by `cics_sent.py`).
- **Diagnostics**: `FixtureBundle.unresolved` and `BoundaryFixture.unresolved` emit
  `*> NOTE:` lines (above the fixture's `MOCK` or under `TESTSUITE`) and print once to
  stderr. `Scenario.verification` with verdict `unverified` emits a `*> UNVERIFIED:` block
  above the `TESTCASE` (`_verification_comment_lines`).

## `--rows` and `--placeholder` downgrades

- **`--rows N`**: handled upstream in `src/lucille/mock/engine/generate_suite.py` via
  `DataGeneratorOptions(rows=N)` before the bundle reaches `scaffold_cut` (hence `--rows`
  with `--fixtures` is rejected at the CLI). Does not override `--scenarios all`'s fixed
  0-row "empty input" scenario family.
- **`--placeholder CATEGORY:KEY`** (`placeholder_keys: frozenset[tuple[str, str]]`): strips
  seeded data from matching fixtures while keeping them mocked so the suite stays runnable:
  - Most categories fall back to `_placeholder_body_for`.
  - **`READ`**: downgrades to `_read_exhaustion_lines` (immediate EOF status + replicated/
    lifted `AT END`), never an empty body, preventing infinite loops.
  - **`SQL` (when `_sql_wants_rows`)**: downgrades to `_SQL_ROWS_EXHAUSTED_BODY` (`MOVE 100
    TO SQLCODE`, plus `MOVE "02000" TO SQLSTATE` when `SQLSTATE` is referenced).
- **`CallCountOverride` recompute**: a downgraded `READ` with a real termination signal or
  a downgraded `SQL`-`ROWS` fixture gets `CallCountOverride(count=1)`; a downgraded `READ`
  lacking any termination signal gets `CallCountOverride(demote_reason=...)` (demoted to a
  `*> VERIFY ...` comment). **Scope limit**: recompute applies only to the downgraded
  boundary's own `VERIFY`, not to sibling boundaries (e.g. a per-row `CALL`) inside the
  same loop.

## Lint gate & contract tests

- `tests/mock/unit/test_fixture_bundle_contract.py` pins the `_mock_boundary_keys` vs
  `_bundle_boundary_keys` join across the `examples/*/` corpus.
- `tests/mock/integration/test_generate_with_data_lint_gate.py` runs `generate --with-data`
  across all three `--scenarios` modes (`happy`/`branches`/`all`) and asserts
  `engine.checks.run_static_checks` finds zero problems.
- Targeted suites: `tests/mock/unit/test_entry_copies.py`,
  `tests/mock/unit/test_exact_counts.py`, `tests/mock/unit/test_error_scenario_outcomes.py`,
  `tests/mock/integration/test_commarea_reaches_branch.py`,
  `tests/mock/integration/test_error_scenarios_fail.py`.

## See also

- [generator.md](generator.md) — package layout, placeholder scaffold, and domain helpers
- [model-and-parser.md](model-and-parser.md) — `pictures.py` and `stub_expectations.py`
- [../../../design/cobol/fixture-bundle-schema.md](../../../design/cobol/fixture-bundle-schema.md) — upstream `FixtureBundle` JSON schema
- [../cli.md](../cli.md) — `lu mock generate` and `lu mock init` flags
