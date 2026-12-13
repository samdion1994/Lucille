# design/mock/ index

**Start with [`.okf/mock/index.md`](../../.okf/mock/index.md).** The `.okf/mock/` bundle is
the living description of how `lu mock` works. Earlier per-feature design notes
have been archived out of this directory once implemented; their current
behaviour lives in `.okf/mock/`.

## Active / retained design docs

| doc | topic | status |
|---|---|---|
| [2026-12-03-truthful-frictionless-testing-roadmap](2026-12-03-truthful-frictionless-testing-roadmap.md) | 4-phase roadmap: truthful data/semantic diffs, runtime broker + route-minimized carving, stateful DB2/CICS/VSAM emulators, dialect parity + profiles + contract lint + offline L4 | implemented (Phases 1–4: #86, #87, #88, #91) |

## Historical design record (archived from tree)

These design notes were removed after implementation; their shipped behaviour
is documented in [`.okf/mock/index.md`](../../.okf/mock/index.md).

| record | topic | status |
|---|---|---|
| `2026-06-30-mockymock-mvp-design` | MVP | implemented |
| `2026-07-04-docker-toolchain-design` | Docker GnuCOBOL toolchain | implemented |
| `2026-07-05-mock-all-boundaries-design` | Mock every boundary category | implemented |
| `2026-07-05-nested-mock-targets-design` | Nested mock targets | implemented |
| `2026-07-06-dynamic-call-mocks-design` | Dynamic CALL mocks | implemented |
| `2026-07-06-perform-thru-design` | PERFORM THRU | implemented |
| `2026-07-06-realworld-cobol-examples-design` | Real-world example programs | implemented |
| `2026-07-08-goback-stop-run-support-design` | GOBACK / STOP RUN | implemented |
| `2026-07-08-ims-linkage-support-design` | IMS ENTRY / LINKAGE | implemented |
| `2026-07-09-sql-v1-include-cursor-rows-design` | SQL INCLUDE, cursor ROWS | implemented |
| `2026-07-10-conditionally-nested-intermediate-perform-design` | Conditionally nested PERFORM | implemented |
| `2026-07-10-goto-fallthrough-terminator-hazard-design` | GO TO fall-through hazard | implemented |
| `2026-07-10-goto-reachable-terminators-design` | GO TO-reachable terminators | investigation, no fix (refusal stays) |
| `2026-07-10-section-scoped-terminator-support-design` | SECTION-scoped terminators | implemented |
| `2026-07-17-coverage-reporting-design` | `run --coverage` | implemented |
| `2026-07-18-cut-lint-command-design` | `lint` | implemented |
| `2026-07-20-before-blocks-and-file-status-design` | BEFORE blocks, FILE-STATUS sugar | implemented |
| `2026-07-20-paragraph-section-mocks-design` | MOCK PARAGRAPH / SECTION | implemented |
| `2026-07-20-provider-parameterized-test-cases-design` | `USING PROVIDER` | implemented |
| `2026-07-21-debug-trace-design` | `run --trace` | implemented |
| `2026-07-22-dap-debugger-design` | `debug` (DAP) | implemented |
| `2026-07-29-mutation-testing-design` | `mutate` | implemented |
| `2026-07-31-csv-sourced-rows-design` | CSV-sourced ROWS | implemented (`FROM CSV "<path>"` and `BY POSITION`) |
| `2026-08-02-cobol-mocky-mock-publish-pipeline-design` | Skill / plugin publishing | implemented |
| `2026-08-03-mainframe-export-command-design` | `export` | implemented |
| `2026-08-04-record-expectations-design` | `run --record-expectations` | implemented |
| `2026-08-11-argument-capture-design` | `CAPTURE ARG` | implemented |
| `2026-08-17-goto-exit-paragraph-simplification-design` | GO TO -> EXIT PARAGRAPH | implemented |
| `2026-08-17-sort-merge-using-giving-mocking-design` | MOCK SORT / MERGE | implemented |
| `2026-08-19-expect-comparison-operators-design` | EXPECT operators | implemented |
| `2026-08-27-cics-eib-linkage-support-design` | CICS EIB linkage | implemented |
| `2026-09-02-verb-coverage-fail-closed-design` | Every verb mockable or refused | implemented |
| `2026-09-04-export-literal-continuation-design` | `export` literal continuation | implemented |
| `2026-09-04-scenario-branch-verification` | Scenario reaches its branch | implemented (`VERIFY PARAGRAPH`, `VERIFY BRANCH`) |
| `2026-09-15-actionable-refusals-and-fill-design` | Actionable refusals, `generate --fill` | implemented |
| `2026-09-15-cli-ergonomics-design` | CLI ergonomics | implemented |
| `2026-09-15-copybook-discovery-defaults-design` | Copybook discovery | implemented |
| `2026-09-15-cut-editor-intelligence-design` | `.cut` editor support | **partial**: CLI side here; editor in its own repo |
| `2026-09-15-doctor-command-design` | `doctor` | implemented |
| `2026-09-15-init-command-design` | `init` | implemented |
| `2026-09-16-ai-assistant-modes-design` | AI assistant modes | implemented |
| `2026-09-16-universal-yaml-config-design` | `lucille.toml` | implemented |
| `2026-10-10-suite-hooks-design` | Suite hooks | implemented |
| `2026-10-14-multi-suite-layout-design` | Several suites per program | implemented |
| `2026-10-27-section-member-terminators-design` | Terminators in SECTION members | implemented |
| `2026-11-01-baseline-design` | Behaviour baselines | implemented |
| `2026-11-01-real-call-integration-design` | `USE REAL CALL` | implemented |
| `2026-11-01-runner-design` | LegacyLens oracle runner | implemented |
| `2026-11-02-real-dynamic-call-design` | Dynamic CALL to a real program | implemented |
| `2026-11-06-branch-coverage-design` | `run --branch-coverage` | implemented |
| `2026-11-06-real-files-and-job-runs-design` | `USE REAL FILE`, `job` | implemented |
| `2026-11-26-floorplan-mock-picker-design` | `lu mock dependencies`, `generate --real-file`, the floorplan's "Unit test with mocks" panel | implemented (2026-11-26) |

## Open work named by these docs

- A branch arm whose first statement shares its line (`ELSE MOVE ...`),
  or that has no statement, gets no generated reach check
  (scenario-branch-verification).

## Reference

- [options-reference](options-reference.md): every CLI option (living).
- [interface-contract](interface-contract.md): public Python API and cross-package contracts.
