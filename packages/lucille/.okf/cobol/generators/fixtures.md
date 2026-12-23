---
type: Module
title: Program Fixtures
description: Phases 3, 6, 7 of the gen-fixtures stack — ProgramFixtureGenerator and FixtureBundle (program_fixtures.py, data/bundle.py), .cut suite emission (data/cut_emitter.py), COMMAREA and CICS entry parameters (commarea.py), Tier 1-2 expectations, per-category generation rules, determinism, and write_csv_dir.
tags: [generators, fixtures, gen-fixtures, bundle, commarea, expectations, cut-emitter, lu mock]
timestamp: 2026-12-19T00:00:00Z
---

# Program Fixtures

The `gen-fixtures` stack generates program-scoped mock fixtures and expectations:
Phase 1 `ProgramLayoutIndex` ([program-layout.md](program-layout.md)), Phase 2
`BoundaryInventoryAnalyzer` ([../analysis/fixtures-support.md](../analysis/fixtures-support.md)),
Phase 3 `ProgramFixtureGenerator` + `FixtureBundle` (this file), Phase 5
`ScenarioPlanner` + `verification.py` ([scenarios.md](scenarios.md)), Phase 6
scenario-mode wiring and Phase 7 Tier 1-2 expectations (this file), plus
`generators/data/cut_emitter.py` for direct `lu mock` `.cut` suite emission.
CLI: `gen-fixtures` ([../cli.md](../cli.md)); JSON schema:
[`design/cobol/fixture-bundle-schema.md`](../../../design/cobol/fixture-bundle-schema.md).

## Contents

- [Program fixtures and `FixtureBundle`](#program-fixtures-and-fixturebundle)
- [Scenario-mode wiring](#scenario-mode-wiring)
- [Entry parameters, COMMAREA, and CICS](#entry-parameters-commarea-and-cics)
- [Expectations: tiers 1-2](#expectations-tiers-1-2)
- [Per-category generation rules](#per-category-generation-rules)
- [`.cut` suite emission (`cut_emitter.py`)](#cut-suite-emission-cut_emitterpy)
- [Determinism, `unresolved`, callees, `write_csv_dir`](#determinism-unresolved-callees-write_csv_dir)
- [Tests](#tests)
- [See also](#see-also)

## Program fixtures and `FixtureBundle`

`program_fixtures.py` + `generators/data/bundle.py` (`BUNDLE_VERSION = 2`,
`SUPPORTED_BUNDLE_VERSIONS = (1, 2)`, `Expectation`, `BoundaryFixture`,
`CoverageSummary`, `Scenario`, `FixtureBundle`, `expand_shared_fixtures()`):

- **Bundle v2 deduplication:** `FixtureBundle.to_dict(bundle_version=None)`
  hoists distinct fixtures (canonical-JSON equal) into a top-level `fixtures`
  table (`_share_fixtures()`, ids `CATEGORY:KEY`, then `#2`, `#3`, ...) and
  stores id lists on each scenario. `bundle_version=1` (`--bundle-version 1`)
  writes the inline shape; `expand_shared_fixtures(d)` expands v2 back to v1;
  `write_csv_dir`'s `MANIFEST.json` stays inline (each fixture holds `csv_path`).
  The checked-in `examples/cobol/fixtures/FIXTUREDEMO.bundle.json` is v2.
- **Reuses `ValueFactory`** ([layout.md](layout.md)). Across scenarios in a
  single `generate_with_scenarios` run, `ProgramFixtureGenerator` caches
  `_fields_for_name` and per-boundary `ValueFactory` streams via
  `_CachedValueFactory` (when `unique_fields` is empty): each boundary starts a
  session (`start_session`), replaying recorded values only when prior calls
  match (same row and equal `FieldSpec`), else replaying a fresh factory to that
  point — avoiding re-seeding PRNGs on huge `DFHCOMMAREA` (`OCCURS 1 TO 32767`)
  layouts while staying identical to a fresh factory per boundary.
- **Unique columns across records (#365):** `_unique_columns()` deduplicates on
  `(qualified_name, subscripts)` and, on a name collision across multiple
  records (e.g. CALL `USING` args), re-runs `layout.assign_columns` on *copies*
  of the specs so colliding fields get `REC-A.AMT` / `REC-B.AMT` while others
  stay short.

```python
from lucille.cobol.generators import ProgramFixtureGenerator

generator = ProgramFixtureGenerator()                  # or pass DataGeneratorOptions
bundle = generator.generate_from_file(
    "INVUPDT.cbl", copybook_paths=[...], callee_paths=[...], seed=7,
)
bundle.scenarios[0].fixtures       # list[BoundaryFixture]; under expansion
                                   # `origin` = (file, line) via stamp_fixture_origins
bundle.scenarios[0].expectations   # list[Expectation]
bundle.coverage                    # CoverageSummary
bundle.unresolved                  # Phases 1-2-3 merged, deduplicated (#505)
bundle.to_json()
bundle.write_csv_dir("out/")       # out/<scenario-slug>/<KEY>.csv + MANIFEST.json

bundle = generator.generate_with_scenarios_from_file(
    "INVUPDT.cbl", mode="all", seed=7,
)
bundle.scenario_coverage           # ScenarioCoverage.to_dict(), None in mode="happy"
```

## Scenario-mode wiring

`generate_with_scenarios(ast, index, report, mode="happy"|"branches"|"all",
seed=...)`: `mode="happy"` routes straight to `generate()` (byte-identical,
`test_happy_mode_is_byte_identical_to_generate`). `"branches"`/`"all"` run
`ConstraintExtractor` + `ProgramFlowAnalyzer` + `ScenarioPlanner` on one shared
`ProgramContext`, always prepending the happy-path scenario so bundles are never
empty. Every scenario gets a complete fixture for every boundary; `override:
PlannedScenario | None` threads pins into `_build_fixture` /
`_build_call_fixture` / `_status_dict`:

- **`witnesses`:** keyed by `FieldSpec.qualified_name`, pins one value across
  every row of a sequence.
- **`row_witnesses`:** 0-based row -> `{qname: value}`, overrides `witnesses`
  for one row and raises `_sequence_length` as needed (used by cross-record
  correlation, [scenarios.md](scenarios.md)).
- **`sequence_constraints`:** keyed by `(category, key)`, overrides READ row
  count (e.g. `length=0` for empty input).
- **`status_overrides`:** keyed by `"<CATEGORY>:<KEY>"` or per-site
  `"<CATEGORY>:<KEY>@<line>"` (site wins); a failed OUT boundary becomes
  `STATUS_ONLY` with that status.
- **Keyed READ key (#322, all scenarios including happy path):** for INDEXED
  RANDOM/DYNAMIC keyed READs (`const_fold.keyed_read_key`), `_pin_read_keys`
  writes the folded key (`ConstantFoldResult.read_keys`, matched by `(file,
  line)`) into every row of that READ's fixture, overriding generated values and
  witnesses. Unfolded keys stay generated with one happy-path `unresolved` note.
- **Multi-01 guard:** if any scenario still pins fields of two different 01
  records of one FD, its arms demote to `missed` just like violated witnesses.

## Entry parameters, COMMAREA, and CICS

- **Entry parameters (`entry_parameters=True`, mocky-mock#275):**
  `_attach_entry_parameters` treats `PROCEDURE DIVISION USING` items (excluding
  `DFHEIBLK`) as `Scenario.entry_parameters` (`ref="ENTRY:<PROGRAM-ID>"`, layout
  registered in `bundle.layouts["ENTRY:<PROGRAM-ID>"]`), seeded via
  `_sub_seed(seed, "ENTRY", program)`. Emits a `stub` expectation per field
  whose path contains a LINKAGE item written by xref in its own 01 record
  (`_written_linkage_names`), or written through a `REDEFINES` overlay
  (`_names_written_through_overlays`, mapping written byte ranges onto the USING
  record's elementary items, omitting ambiguous offsets, #907), plus `RETURNING`.
  Passes entry names to `ConstraintExtractor.extract(..., extra_fed_names=...)`.
  Off by default (no `entry_parameters` key). Tests:
  `tests/cobol/unit/generators/test_entry_parameters.py`.
- **COMMAREA copies (`generators/commarea.py`):** online programs copy
  `DFHCOMMAREA(1:EIBCALEN)` into a WORKING-STORAGE record and branch on it.
  `commarea_copies(ast, index)` finds exact single-target copies into whole
  non-LINKAGE records of known length (start `1` or `LENGTH OF <rec> + 1`,
  extent covering the whole record, non-overlapping, fitting `DFHCOMMAREA`).
  `_attach_entry_parameters` carries pinned fields into `entry_parameters`
  (`_commarea_carried`), records `Scenario.entry_copies` (`{"from", "to",
  "start", "length"}`, omitted when empty), and sets `EIBCALEN` to cover them
  (`_pass_commarea_length`, skipped when a scenario pins `EIBCALEN = 0`).
  `clamp_length` clamps `EIBCALEN >= 0` in `_value_for` across *all* fixtures
  (preventing negative `OCCURS DEPENDING ON EIBCALEN`). Tests:
  `tests/cobol/unit/generators/test_commarea.py`.
- **CICS interface:** with `entry_parameters=True` and a CICS boundary,
  `_add_cics_interface` ensures `DFHEIBLK` exists (`index.add_cics_interface()`)
  and `_entry_parameter_names` includes `DFHCOMMAREA` + `DFHEIBLK`. Only
  witness-pinned EIB fields enter the row so the happy path keeps CICS defaults.
  A command's `RESP`/`RESP2` defaults to `"0"` (`DFHRESP(NORMAL)`) unless pinned;
  when multiple commands share one `RESP` field, a per-command witness on
  `CICS@<line>.<field>` (#525, #527) routes only to that command's column via
  its `alias` while other commands stay `"0"`. Tests:
  `tests/cobol/unit/test_cics_entry_scenarios.py`.

## Expectations: tiers 1-2

Both run once per scenario (including `generate()` / `mode="happy"`) after all
fixtures are populated:

- **Tier 1 (`_CallCounter`, #363):** emits one `Expectation(kind="call_count",
  ref="<CATEGORY>:<KEY>", value=times)` per mocked `(category, key)` when exact
  (via `lucille.cobol.analysis.invocation_counts.count_invocations`). Main line
  and simple PERFORMs count once per reach; `PERFORM n TIMES` multiplies;
  branches/handlers/`PERFORM UNTIL|VARYING`/SORT/post-transfer sites have no
  count — except plain read-until-EOF loops (`is_plain_eof_loop`), which count
  `len(sequence) + 1` across priming + loop READs. Straight-line `READ ... AT
  END` counts once.
- **Failure-path counts (#318, #435, #840):** `_failed_refs` collects
  `status_overrides` keys, non-zero SQLCODE fixtures, and non-zero CICS
  `EIBRESP`/`EIBRESP2`. If `InvocationCounts.failure_may_leave` is True (error
  arm can `GOBACK`/`GO TO`/`EXIT PERFORM`/`EXEC CICS RETURN`/`CEE3ABD`, or
  DECLARATIVES/`WHENEVER GO TO`/`HANDLE CONDITION|ABEND`),
  `_drop_failure_path_counts` keeps only a failing non-READ boundary's own count;
  otherwise it keeps all non-READ counts (an error arm may still flip a read
  loop's EOF flag). Tier 2 is skipped completely on failure-path scenarios.
- **Tier 2 (`_tier2_expectations`):** seeds `ConstantFolder`
  ([../analysis/fixtures-support.md](../analysis/fixtures-support.md)) with every
  single-row `BoundaryFixture` (and `entry_parameters`), passing
  `InvocationCounts.success_skipped` (#591), and emits `Expectation(kind=
  "field_equals", ref=qname, value=folded)` for every field knowable at a
  `DISPLAY`/`WRITE` and still holding that value at entry return.

## Per-category generation rules

| Category / direction | Generated output |
|---|---|
| `READ` (IN) | `options.rows` rows; if `"AT_END"` in `handlers`, `terminal = {resolved_field: "10"}` only when `_resolve_status_field` finds a real field (never a placeholder `"FILE-STATUS"`). |
| `WRITE` / `REWRITE` (OUT) | No fixture — one `Expectation(kind="stub")`. |
| `OPEN` / `CLOSE` / `DELETE` / `START` / `UNLOCK` (`STATUS_ONLY`) | `status` only (e.g. `{"WS-FS": "00"}`), no `layout`/`sequence`. |
| `SQL` SELECT / FETCH (IN) | One row; `status={"SQLCODE": "0"}` or scenario SQLCODE witness (`SQL@<line>.SQLCODE` / `FETCH@<line>.SQLCODE`, #840). |
| `SQL` INSERT / UPDATE / DELETE (OUT) | Expectation stub. |
| `CICS` / `DLI` (`BIDIRECTIONAL`) | Best-effort values for resolved fields + stub; `RESP`/`RESP2` default to `"0"` unless pinned. |
| `ACCEPT` (IN) | One value. |
| `CALL` / `DYNCALL` | Combined single row for IN/BIDIRECTIONAL args + `RETURNING`/`GIVING` (`provenance="giving-parameter"`) + `CALL@<line>.RETURN-CODE` when tested (#831, default `0`); stubs for OUT/BIDIRECTIONAL args. Literals, figuratives, `LENGTH OF x`, `FUNCTION ...`, and `OMITTED` are skipped (no gap, #579, #582); `ADDRESS OF x` resolves `x`; subscripted/ref-mod args emit an `unresolved` note. `_call_direction` sets `IN` or `BIDIRECTIONAL` (never empty `""`). |

- **Whole records & root REDEFINES (#254):** `_fields_for_name` falls back from
  `resolve()` to `record_named()` and flattens whole records with
  `ignore_root_redefines=True` (nested REDEFINES stay excluded).
- **Multiple 01 records under one FD (#364):** `_record_view()` picks one 01 per
  scenario (most pinned fields, first in source order on tie) so competing views
  never concatenate; unused alternates are reported once in `bundle.unresolved`
  (`TestMultipleRecordsUnderOneFd`, `TestArmsOnTwoRecordsOfOneFd`).
- **Condition-owning FILLER:** `ProgramFixtureGenerator` enables
  `include_condition_filler`, naming each condition-owning FILLER `FILLER#<n>`
  (`layout_segment()`) so `ProgramLayoutIndex` and witnesses address each flag
  uniquely (`TestFillerOwningConditionName`).

## `.cut` suite emission (`cut_emitter.py`)

`emit_cut_suite()` (`gen-fixtures --emit-test` / `--format cut`, pure
`lucille.cobol`, zero `lucille.mock` imports) serializes a `FixtureBundle` into a
runnable `.cut` test suite: resolves `PROGRAM "<path>"` relative to `output_path`
(passed from `cli/commands/data.py --output`, whose `_cmd_gen_data` and
`_cmd_decode` handlers delegate option/decoder setup and emission to
`_list_copybook_records`, `_build_gen_data_options`, `_emit_gen_data_record`,
`_emit_gen_data_output`, `_build_record_decoder`, and `_warn_decode_result`),
emits `ROWS` with non-default
`status` overrides, placeholder mocks for expectation-only output boundaries,
case-preserving static `CALL` keys, bare `DYNCALL` targets, bare COBOL special
registers, `OF`-qualified ambiguous refs, quoted file-I/O statuses, zero-row
READ/SQL fixtures mocked with `terminal` values (unless a scenario pinned a
failure status), and `field_equals` expectations resolved via `bundle.layouts` +
in-memory `bundle.expected_fields` (omitting multiply-declared names) with
category-aware quoting and `*> STUB EXPECT` fallback on ambiguous/unresolved refs.

## Determinism, `unresolved`, callees, `write_csv_dir`

- **CLI size guards:** `gen-fixtures` defaults `--max-occurs` to
  `GEN_FIXTURES_DEFAULT_MAX_OCCURS` (10; `--max-occurs all` lifts it), writes
  compact JSON unless `--pretty`, and warns above `GEN_FIXTURES_SIZE_WARNING_BYTES`
  (10 MB). The library API keeps `max_occurs=None`.
- **Per-boundary sub-seeds:** `zlib.crc32(f"{category}|{key}".encode()) ^
  bundle_seed` isolates each boundary's RNG from unrelated layout edits. The
  scenario name is excluded and `_value_for` still draws when overridden, so
  unpinned boundaries match the happy path and deduplicate in v2 bundles.
- **`bundle.unresolved`:** merges Phases 1, 2, and 3 deduplicated (#505).
- **`--callee-path` (`_resolve_callees`):** merges `contained_programs` with a
  directory search (`NAME`/`name` x `""`/`.cbl`/`.CBL`/`.cob`/`.COB`), vetted by
  optional `accept(path) -> bool` (MCP passes `Workspace.under_root`); bad callees
  fall through without failing the bundle.
- **`write_csv_dir`:** writes `<slug>/<KEY>.csv` for non-empty fixtures and
  header-only CSVs for zero-row IN/BIDIRECTIONAL fixtures (`_writes_csv`, #568).
  `MANIFEST.json` keeps v1 shape with `sequence: []` and `csv_path` (`null` if no
  CSV). `_unique_names` and `_csv_names` suffix collisions (`-2`, `-3`, ...) so
  distinct rows never overwrite each other.

## Tests

- `tests/cobol/unit/program_fixtures/` — bundle assembly, CALL/SQL/record rules,
  determinism, `write_csv_dir`, scenario modes
- `tests/cobol/unit/cli/test_gen_fixtures_cli.py` — flags, `--list-boundaries`,
  `--format json|csv-dir`, `--strict`
- `tests/cobol/integration/test_gen_fixtures_corpus.py` — shamrice corpus
- `tests/cobol/contracts/test_fixture_bundle_contract.py` — bundle/mode contract
- `tests/cobol/regression/test_fixturedemo_golden.py` — `FIXTUREDEMO.cbl` seed 42
  golden JSON

## See also

- [program-layout.md](program-layout.md) — `ProgramLayoutIndex` (`layout/program.py`)
- [scenarios.md](scenarios.md) — `ScenarioPlanner`, path conditions, verification
- [layout.md](layout.md) · [record-data.md](record-data.md) — `FieldSpec`,
  `ValueFactory`, record images
- [../analysis/fixtures-support.md](../analysis/fixtures-support.md) — Phases 2, 4, 7
  analyzers
- [../generators.md](../generators.md) — generators routing page
- [`design/cobol/fixture-bundle-schema.md`](../../../design/cobol/fixture-bundle-schema.md)
- [../history/generators.md](../history/generators.md) — archived dated notes
