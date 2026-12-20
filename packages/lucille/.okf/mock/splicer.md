---
type: Module
title: Splicer
description: Routing page for the mock splicer reference — orchestration, span detection, dispatch and clause lifting, linkage/terminator neutralization, storage reset, test driver scaffold, snapshots, real files, and broker/CICS/DL-I wire codegen.
tags: [splicer, injection, cobol-source]
timestamp: 2026-12-19T00:00:00Z
---

# Splicer

The splicer (`src/lucille/mock/splicer/`) is `lucille.mock`'s codegen back-end: it takes a `MockSurface` ([analysis.md](analysis.md)), a parsed `MockTestSuite` ([dsl.md](dsl.md)), and normalized free-form COBOL lines, and emits the instrumented COBOL program compiled by GnuCOBOL. The reference is split under [splicer/](splicer/) — load only the page your task needs.

## Which file?

| Task / module | Load |
|---|---|
| `orchestrator.py` (`splice_program`, `splice_program_with_origins`, `_Splice` pass order, line origins), `source_map.py` (spans, top-level own-line guard), `_source_edits.py` | [splicer/pipeline.md](splicer/pipeline.md) |
| `insertion.py` (`insert_driver`, `mark_recursive`, `comment_out_redundant_periods`), `headers.py`, `naming.py` (`TallyRegistry`, `UT-*` widths), `sqlca.py` (DATA DIVISION `EXEC SQL`) | [splicer/pipeline.md](splicer/pipeline.md) |
| `injector.py` (site & flow-mock dispatch, default-success/FILE-STATUS/CICS/MQ/SQL/DLI defaults, `ROWS`, `WHENEVER`/`HANDLE CONDITION`, `READ INTO`/`WRITE FROM`, merged branches, magic tokens) | [splicer/dispatch-and-clauses.md](splicer/dispatch-and-clauses.md) |
| `captures.py` (`CAPTURE ARG`, `UT-CAP-*`), `cics_eib.py` (`DFHEIBLK`/`DLIDIB`), `DFHRESP` expansion, lifted clause bodies (`UT-MOCK-STATUS`) & boundaries inside clauses | [splicer/dispatch-and-clauses.md](splicer/dispatch-and-clauses.md) |
| `linkage.py` (`ENTRY`/`LINKAGE` neutralization, `SET ADDRESS OF` on folded items, `BASED` rebinds vs `UT-ADDR-SINK`) | [splicer/control-and-linkage.md](splicer/control-and-linkage.md) |
| Terminator neutralization (`GOBACK`/`STOP RUN`/`EXIT PROGRAM`/CICS exits: Approach B, `UT-PROGRAM-END`, `CALL "LUCILLE-RUN-CASE"`), `GO TO` exit-paragraph simplification | [splicer/control-and-linkage.md](splicer/control-and-linkage.md) |
| `reset.py` (per-case `WORKING-STORAGE`/`LOCAL-STORAGE`/`FILE SECTION` reset, `FILLER`/ODO/ambiguous groups, `UT-RST-IDX`, `INDEXED BY` save/restore, wider `REDEFINES`) | [splicer/control-and-linkage.md](splicer/control-and-linkage.md) |
| `driver.py` (`build_driver`, `EXPECT`/`VERIFY`, ordering `VERIFY`s, probes, `record_targets`, `count_targets`, protocol `token` & `RETURN-CODE`) | [splicer/driver-and-recording.md](splicer/driver-and-recording.md) |
| `snapshot.py` (`BEFORE-ALL` state snapshot), `real_programs.py` (`USE REAL CALL`, `EXTERNAL` state), `behaviour.py` (`--record-baseline`/`--baseline`) | [splicer/driver-and-recording.md](splicer/driver-and-recording.md) |
| `real_files.py` (organizations, `rewrite_assigns`, VB/indexed staging), `file_keys.py` (foreign `SELECT` keys), `semantic_diff.py` (field-level record diffs) | [splicer/real-files-and-wire.md](splicer/real-files-and-wire.md) |
| `_wire_common.py`, `broker_splice.py` (`USE REAL SQL`, VARCHAR, `__SHAPES`, chunked responses), `cics_wire.py` (`EXEC CICS SET`, `LINK` COMMAREA), `dli_wire.py` | [splicer/real-files-and-wire.md](splicer/real-files-and-wire.md) |

## Pipeline at a glance

```
normalized COBOL lines (lucille.cobol.preprocess.normalize_fixed_format)
  ├─ early line-preserving edits: linkage.neutralize, redirect_address_of,
  │    expand_dfhresp, terminate_program_id, rewrite_foreign_record_keys
  ├─ orchestrator.splice_program[_with_origins]   (all spans precomputed, applied bottom-up)
  │    ├─ injector: site dispatch, EXEC traps, flow-mock headers, clause lifting
  │    ├─ terminators, GO TO exits, WHENEVER/HANDLE, probes, chain checks, loop limits
  │    └─ naming.TallyRegistry: deterministic UT-*-TALLY / -FIRST / -LAST / UT-SITE-*
  ├─ sqlca.transform_data_division_exec[_with_origins]   (runs AFTER splice_program)
  ├─ driver.build_driver + reset.reset_move_lines + snapshot.plan_snapshot
  └─ insertion.insert_driver[_with_origins]   (prepends UT-TESTSUITE-*/UT-TESTCASE-*)
```

## Key invariants

- **Normalized free-form only**: every AST `SourceLocation.line` indexes into `normalize_fixed_format` output split with `lucille.core.lines.split_source_lines` (never `str.splitlines()`).
- **One binary per suite**: all test cases share one physical copy of each spliced statement, so dispatch switches on `UT-CURRENT-CASE` (`PIC X(9)`) and `UT-RESET-WORKING-STORAGE` resets all mutable state between cases.
- **Post-splice DATA DIVISION expansion**: `sqlca.transform_data_division_exec` and `insertion.insert_driver` always run *after* `orchestrator.splice_program` so inserted DATA DIVISION lines never shift PROCEDURE DIVISION span indices.
- **Bottom-up application & fail-closed guards**: `orchestrator` validates spans (`_validate_ops`) and applies all edits descending by `(end, 1 if insert else 0)`; unmocked reachable boundaries, unspliceable layouts, and unliftable clause bodies fail closed before codegen.

## See also

- [dsl.md](dsl.md) — `MockTestSuite` / `MockTestCase` / `MockDirective` model and `.cut` grammar
- [analysis.md](analysis.md) — `mock_surface`, reachability, and refusal gates upstream of splicing
- [runtime.md](runtime.md) — GnuCOBOL compilation, execution, broker, and CICS/IMS wire runtimes
- [report.md](report.md) — stdout protocol parsing, `RECORD`/`COUNT` rewriting, and baseline diffs
- [integration.md](integration.md) — normalization and `lucille.cobol` integration boundary

## Anchors (archived log references)

### DFHRESP Expansion (cics_resp.py, 2026-09-28)
Moved to [splicer/dispatch-and-clauses.md](splicer/dispatch-and-clauses.md#dfhresp-expansion-and-cics-eibdlidib-synthesis).

### Merged case branches
Moved to [splicer/dispatch-and-clauses.md](splicer/dispatch-and-clauses.md#merged-case-branches-and-magic-tokens).

### `SET ADDRESS OF` on a folded item (2026-08-28 fix)
Moved to [splicer/control-and-linkage.md](splicer/control-and-linkage.md#set-address-of-on-folded-items).

### Terminator Neutralization (GOBACK/STOP RUN, Approach B)
Moved to [splicer/control-and-linkage.md](splicer/control-and-linkage.md#terminator-neutralization).
