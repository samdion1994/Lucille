# Truthful, Frictionless Application Mocking & Unit Testing Roadmap

**Date:** 2026-12-03
**Status:** implemented (Phases 1–4 shipped in PRs #86, #87, #88, #91; online CICS/IMS screens extended in #111–#129)

## Goal & Design Constraints

Make mocking and unit testing a mainframe application in `lu mock` both **truthful** (a green test reliably predicts z/OS production behavior, and every remaining gap is surfaced explicitly) and **frictionless** (going from a raw checkout to meaningful whole-app and unit tests requires minimal manual wiring).

### Core constraints

1. **Primary users:** Both human developers (CLI + IDE) and AI coding agents (MCP + packaged skills). Every capability ships with structured JSON output and deterministic diagnostics alongside readable CLI output.
2. **Strictly offline / air-gapped:** Zero network requirements for local execution, emulation, or verification.
3. **Zero new core runtime dependencies:** Pure Python stdlib (including `sqlite3`) + GnuCOBOL (`cobc`, native or Docker) only.
4. **Fail-honest posture:** Lucille flags or refuses unsupported constructs rather than silently degrading or inventing behavior. Escape hatches are explicit and reflected in the run's trust/verification verdict.
5. **Layering discipline (`.importlinter`):**
   `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`
   `mock` and `workspace` remain mutually independent; shared repository-level dataset/key planning lives in `scan` (exposed via `lucille.scan.api`).

---

## Architecture Overview

```mermaid
flowchart TD
    subgraph Data["Phase 1: Truthful Data & Semantic Diffs"]
        D1["Real EBCDIC / COMP-3 / VB Dumps"] --> C1["convert.py + masking.py"]
        D2["Scan DB (data_items + field_flows)"] --> T1["scan.testdata (key-linked builder)"]
        C1 --> A1["lu mock app init / run"]
        T1 --> A1
        A1 --> S1["Field-level semantic diffs"]
    end

    subgraph Broker["Phase 2: Unified Runtime Broker & Carving"]
        A1 --> B1["COBOL <-> Python Runtime Broker (pipe/stdio)"]
        B1 --> R1["Live Boundary Recorder"]
        R1 --> V1["lu mock carve (route-minimized .cut via cut_emitter.py)"]
        B2["Compiled Binary Cache + affected --run"]
    end

    subgraph Emulators["Phase 3: Stateful Boundary Emulators"]
        DEFS["lucille.defs (DB2 DDL / CICS CSD+BMS / IMS)"] --> B1
        B1 --> E1["SQLite DB2 Engine (USE REAL SQL)"]
        B1 --> E2["Stateful CICS Harness (COMMAREA / TSQ / XCTL / LINK)"]
        B1 --> E3["VSAM KSDS / Duplicate-Key AIX Store"]
    end

    subgraph Fidelity["Phase 4: Dialect Parity, Contracts & Offline L4"]
        F1["[mock.dialect] -> GnuCOBOL flags + dialect_risk"]
        F2["[mock.profiles] (USE PROFILE) + Mock Contract Lint"]
        F3["Fail-closed SORT/utilities (--allow-degraded)"]
        F4["Offline L4 Artifact Oracle (lu mock report --mainframe-output)"]
    end
```

---

## Phase 1: Truthful Data, Key-Linked App Runs & Semantic Diffs

**Objective:** Close the gap between the layout codecs/PII masker/key-linker Lucille already has and what `lu mock app` / `lu mock job` / `lu mock run` actually execute.

### 1.1 Promote key-linked dataset generation into `lucille.scan`
* Move the scan-DB-driven key-linking planner and builder core from `lucille.workspace.testdata` (`plan.py`, `match.py`, `build.py`) down into `lucille.scan` (public entry points in `lucille.scan.api`), keeping `lucille.workspace.testdata` as a thin CLI/adapter wrapper.
* Update `lu mock app init` (`src/lucille/mock/jobstream/datasets.py` and `app.py`) to call the `scan` key-linked builder by default whenever outside datasets are not supplied via `--data`, so synthetic batch runs preserve cross-file keys (e.g., accounts ↔ cards ↔ xrefs ↔ daily transactions) instead of rejecting every record.

### 1.2 Layout-aware EBCDIC / `COMP` / `COMP-3` ingestion & PII safety
* Replace the text-only `holds_binary` refusal in `src/lucille/mock/jobstream/real_data.py` with copybook-driven conversion using `lucille.cobol.generators.data.convert` (`RecordDecoder` + `encode_record`) against the reading program's record layout.
* **Fail-honest defaults:**
  * Refuse a file with an actionable diagnostic when decoding fails (invalid packed digits, unexpected trailing bytes) or when a `REDEFINES` layout has no unambiguous view; allow an explicit view/override selector per dataset in `app.toml`.
  * Automatically run `lucille.cobol.analysis.pii` over ingested `--data` layouts and emit a prominent warning whenever PII fields are detected without `--mask-pii`.
  * Support `--mask-pii` (powered by `lucille.cobol.generators.data.masking`) during ingestion, plus key-preserving referentially-intact subsetting (e.g., `--subset N` keeping matched rows across linked datasets).

### 1.3 Zero-hand-wiring app ergonomics
* **Auto-detect mainframe sign overpunch:** When ingesting `--data` or reading EBCDIC inputs, detect zoned-decimal mainframe overpunch bytes automatically and configure `signs = "mainframe"` (reporting the choice explicitly in `app.toml` and CLI output) instead of letting records silently reject.
* **Date / clock mismatch diagnostics:** When a batch step reads non-empty input but writes 0 filtered records and the program or `SORT` references `CURRENT-DATE` or a date-range control card, surface a clear diagnostic pointing to `LUCILLE_MOCK_CURRENT_DATE` and the observed date bounds in the data.

### 1.4 Field-level semantic diffs
* Upgrade `EXPECT FILE` and `lu mock app` / `app diff` mismatch reporting to decode expected vs. actual records through the copybook layout (`convert.py`) when a layout is known.
* Report exact record index, field name, `PICTURE`/`USAGE`, byte span, and decoded expected vs. actual values (and, when `--trace` is active, link the paragraph/line that last modified the mismatched field). Keep raw hex/byte diffs as fallback when no layout exists.

---

## Phase 2: Unified COBOL↔Python Runtime Broker, Carving & Fast Inner Loop

**Objective:** Introduce one cross-platform, zero-dependency live runtime bridge that powers both trace-to-unit-test carving (Phase 2) and stateful boundary emulators (Phase 3), while making the local edit-test loop feel instant.

### 2.1 Unified COBOL↔Python runtime broker
* **Protocol:** A minimal line-framed request/response protocol between the compiled GnuCOBOL binary and a Python sidecar broker in `lucille.mock.runtime` (over pipes/stdio — no C compiler headers, no `libsqlite3-dev`, works identically on Linux, macOS, Windows, and Docker).
* **Splicer integration:** For boundaries marked live/brokered (or under recording mode), the splicer emits a lightweight serialize → send → receive → deserialize block around the boundary site, using copybook field layouts already resolved by `lucille.mock.analysis`.
* **Hybrid coexistence:** Static `.cut` `MOCK` directives and brokered live boundaries can coexist in the same program and test case; static `MOCK` overrides take precedence for targeted sites.

### 2.2 Route-minimized carving (`lu mock carve`)
* Record every boundary interaction (arguments, host variables, file records, `SQLCODE`/`EIBRESP`, outputs) during a `lu mock job`, `lu mock app`, or live brokered run.
* Group recorded iterations by **distinct execution route** (reusing `jobstream/path_report.py`'s paragraph/branch route grouping) so a 300-transaction batch step carves into a handful of compact, readable `TESTCASE` blocks—one per unique business route—rather than a monolithic dump.
* Emit runnable `.cut` suites through `lucille.cobol.generators.data.cut_emitter`:
  * Inline `ROWS` for small data sets; companion CSV files (`FROM CSV`) when row counts exceed a configurable threshold.
  * Automatically tag carved expectations with `*> CHARACTERIZATION: carved from <JOB>.<STEP> (route <N>)` so they remain distinct from `*> INTENT:` assertions.
  * Emit `CAPTURE` / `EXPECT` checks on observed outputs and `VERIFY` checks on boundary calls.

### 2.3 Fast incremental inner loop
* **Compiled-binary cache:** Cache compiled GnuCOBOL binaries under `.lucille/cache/` keyed by content hash of `(program source, expanded copybooks, spliced .cut / broker config, dialect flags, cobc version)`. Re-running unchanged compilations skips `cobc` entirely.
* **Incremental execution:** Add `lu mock affected --run` (and optional `--watch`) so source or copybook edits re-run only impacted suites/cases with cached binaries.

---

## Phase 3: Stateful Boundary Emulators (DB2 SQLite, CICS Chains & VSAM)

**Objective:** Turn "I scripted the mock response I expected" into real stateful execution of DB2 queries, multi-screen CICS transactions, and indexed VSAM files—all inside the Phase 2 broker.

### 3.1 SQLite-backed DB2 (`USE REAL SQL`)
* **Schema & seeding:** Load DB2 `CREATE TABLE` / `CREATE INDEX` / constraints parsed by `lucille.defs.ddl` into an isolated in-memory or scratch `sqlite3` database per test case / job run. Seed rows from CSV/JSON fixtures, real masked extracts, or `scan.testdata`.
* **Translation & fail-closed lint:** Translate a documented DB2 core to SQLite (`SELECT ... INTO`, `INSERT`, `UPDATE`, `DELETE`, `DECLARE`/`OPEN`/`FETCH`/`CLOSE` cursors including `WITH HOLD`, host variables and null indicators, `FETCH FIRST N ROWS ONLY`, `WITH UR`, `COALESCE`/`VALUE`, `CURRENT DATE`/`TIMESTAMP`, `SQLERRD(3)` row counts, and faithful `SQLCODE` mapping for `0`, `100`, `-803`, `-811`, `-530`).
* **Per-statement fail-closed gate:** At `lu mock lint` time, validate every reachable `EXEC SQL` statement in `USE REAL SQL` mode. Refuse any untranslatable DB2 construct (e.g., vendor stored procedures, unsupported OLAP/XML functions) with a diagnostic telling the user to add a targeted `MOCK SQL` override for just that statement while keeping the rest of the program on real SQLite.

### 3.2 Stateful CICS session & screen-chain runner
* Extend the broker with an in-memory CICS transaction context:
  * `COMMAREA` and `CHANNEL`/`CONTAINER` state passed across `XCTL`, `LINK`, and pseudo-conversational `RETURN TRANSID`.
  * `TSQ` / `TDQ` queues, `ASSIGN`, `ASKTIME`/`FORMATTIME` (honoring `LUCILLE_MOCK_CURRENT_DATE`), and BMS map `SEND MAP` / `RECEIVE MAP` driven by `lucille.defs.bms` + `lucille.defs.csd`.
  * Scripted user-turn scenarios (e.g., sign-on screen → menu selection → account inquiry) that step across multiple CICS programs end to end, with full statement tracing and route carving across the chain.

### 3.3 VSAM KSDS & duplicate-key AIX fidelity
* Support staging (`FROM`) and asserting (`EXPECT FILE`) indexed VSAM KSDS files and alternate indexes—including **duplicate-key AIX paths**—backed by SQLite/key-ordered storage in the broker and jobstream runner, lifting the current `REAL_FILE_ORGANIZATION` limitation for KSDS/AIX workflows.

---

## Phase 4: Dialect Parity, Profiles, Contract Lint, Offline L4 & Schedulers

**Objective:** Harden truthfulness to enterprise audit grade and eliminate remaining multi-suite / multi-job boilerplate.

### 4.1 Shop compiler parity (`[mock.dialect]` in `lucille.toml`)
* Add a `[mock.dialect]` section to `lucille.toml` (`trunc = "STD" | "OPT" | "BIN"`, `collating = "EBCDIC" | "ASCII"`, `signs = "mainframe" | "native"`, `codepage = "cp037"`, `arith = "COMPAT" | "EXTEND"`).
* Map configured options to GnuCOBOL compile/runtime flags (e.g., `-fbinary-truncate` / `-fno-binary-truncate`, EBCDIC collating sequence).
* Update `lucille.mock.analysis.dialect_risk` to inspect `[mock.dialect]` and clear/downgrade risks that the active compiler configuration genuinely neutralizes, while keeping un-neutralized risks (`HEX_LITERAL`, `INTERMEDIATE_PRECISION`, etc.) visible and blocking L3.

### 4.2 Explicit mock profiles & static mock-vs-callee contract checks
* **Explicit opt-in profiles (`USE PROFILE "<name>"`):** Define reusable mock sets under `[mock.profiles.<name>]` in `lucille.toml` (e.g., shop LE/abend/logging stubs). Suites and `app.toml` opt in explicitly via `USE PROFILE` so no mock is ever hidden invisibly; `lu mock explain` and run output record active profiles.
* **Mock contract checking in `lu mock lint`:** Cross-check `MOCK CALL` and `MOCK SQL` directives against the real callee's `LINKAGE SECTION` (when source is present in the repo/scan DB) and DB2 DDL:
  * **Refusal (error)** on hard contract breaks: mismatched argument count, unknown SQL table/column, or incompatible type category.
  * **Warning** on softer drift: field length mismatch, unexercised output parameter, or copybook revision drift.
* **CLI assertion-quality summary:** Surface characterization vs. intent assertion counts (`assertion_labels.py`) and vacuous test cases (0 `EXPECT`/`VERIFY`) directly in standard `lu mock run` console & JSON output, not only in `lu mock report`.

### 4.3 Fail-closed utility emulation & offline L4 verification
* **Fail-closed `SORT` / utilities:** Replace silent copy-through fallback on unsupported `SORT` control cards (`INCLUDE`/`OMIT` nesting, `JOINKEYS`, `SUM FIELDS`, signed `OUTREC EDIT=`) with a clear refusal by default. Provide `--allow-degraded` to let users proceed during onboarding while explicitly downgrading the run's trust verdict and naming every degraded step.
* **Offline L4 artifact oracle:** Extend `lu mock export` + `lu mock report --mainframe-output <dir>` so teams can run exported tests on z/OS through their existing process, drop the returned JES spool / output datasets into `<dir>`, and let Lucille perform copybook-aware differential comparison against the local GnuCOBOL run—promoting matching cases to **L4 (Mainframe-confirmed)**.

### 4.4 Pluggable batch scheduler-order importers
* Add read-only importers for common mainframe scheduler exports (Control-M XML, CA-7, TWS/IWS) to derive job dependencies and `--order` automatically during `lu mock app init`, falling back to dataset-lineage ordering when no scheduler export is supplied.

---

## Verification & Quality Gates (Every Phase)

Every phase must preserve all repository gates:
* `lint-imports` and `tests/test_import_contracts.py` (no new baselines; `mock` and `workspace` stay decoupled).
* `ruff check .`, `ruff format --check .`, `tools/mypy_ratchet.py`, `tools/complexity_ratchet.py`, `tools/silent_except_ratchet.py`.
* `tests/cli/golden_commands.tsv` and `tests/cli/test_e2e_commands.py` updated for every new command path the controller routes. A new flag of an existing command (`mock app init --subset`) is not in the TSV: it gets a behavior test and a line in `ai/skills/lucille-mock/reference/cli-flags.md` (`tests/mock/unit/test_cobol_testing_plugin.py` checks that).
* `packages/lucille/.okf/` topic pages updated alongside touched source modules and verified via `python tools/okf_check.py`.
* Cross-platform compatibility across Linux, macOS, Windows, and Docker (`LUCILLE_REQUIRE_TOOLCHAIN=1 pytest tests/mock/integration`).
