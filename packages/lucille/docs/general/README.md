# Top-level commands

Commands that are not tied to one language: `init`, `config`, `cache`, `defs`, `ask`, `scan`, `floorplan`, `entry-points`, `call-tree`, `metrics`, `docs`, `testdata`, `field-impact`, `pr-impact`, `slice`, `spec`, `bench` and `mcp`.

Run every example from `packages/lucille/`.

## Commands

| Command | What it does |
| --- | --- |
| [`lu init`](commands.md#lu-init) | Writes `AGENTS.md`, `CLAUDE.md`, and `lucille.toml` (when none exists) for a checkout, adds the Claude Code hooks to `.claude/settings.json` (`--no-hooks` to skip), and warms the cache (`--no-warm` to skip). `--dry-run` shows what it would write. |
| [`lu config`](commands.md#lu-config) | Shows which `lucille.toml` the current folder uses and the settings read from it. |
| [`lu config migrate`](commands.md#lu-config-migrate) | Converts old per-language config files (`cobol.yml`, ...) to one `lucille.toml`. `--dry-run` prints the result. |
| [`lu cache`](commands.md#lu-cache) | Shows (`info`) and clears (`clear`) per-user caches, toolchains and generated plugins outside any checkout. |
| [`lu defs`](commands.md#lu-defs) | Reads CICS CSD and BMS, DB2 DDL, and IMS DBD/PSB/ACBGEN/MFS definition files and prints them as JSON; `--link` cross-checks IMS PSBs, DBDs and ACBGEN statements. |
| [`lu ask`](commands.md#lu-ask) | Answers a plain-English question about a code folder by picking and running the right analyzer. |
| [`lu scan`](commands.md#lu-scan) | Records every connection in a checkout (calls, copybooks, job steps, datasets, tables, transactions) in a structured [SQLite or PostgreSQL database](scan-database.md) that `entry-points`, `call-tree`, `metrics`, `docs`, `testdata`, `slice` and `floorplan` read. `--incremental` reparses only what changed; `--import-stats PATH` ingests production SMF/CICS/JCL/DB2 runtime stats (CSV or JSON). |
| [`lu floorplan`](commands.md#lu-floorplan) | Draws an interactive map of a checkout (`build`), serves it on 127.0.0.1 with an Ask bar through the Claude Code or GitHub Copilot CLI and an opt-in read-only source code viewer (`[floorplan] code_viewer = true` in `lucille.toml`, `LUCILLE_FLOORPLAN_CODE_VIEWER=1`, or `--code-viewer`: workspace-wide search, split & dual-pane contract view, ego neighborhood strip & trail, diagram↔code sync, execution sequence diagram, inline copybook peek, COBOL data-item hover definitions, paragraph call tree, field-level dataflow, runtime indirection callouts, paragraph lenses, JCL↔COBOL DD jumps, git diff gutter, deep links, Ask/Mock bridges) (`serve`), generates member worksheets (`describe`), and queries built maps (`query`). |
| [`lu entry-points`](commands.md#lu-entry-points) | Lists the batch jobs and online transactions (CSD transactions, CICS programs, IMS message programs, MQ listeners, `ENTRY` points) a `lu scan` database records. |
| [`lu call-tree`](commands.md#lu-call-tree) | Maps every program, copybook, dataset, table and file a job or transaction reaches, from a `lu scan` database. |
| [`lu metrics`](commands.md#lu-metrics) | The numbers the scan stores: programs ranked by risk, and for one program, job, copybook, dataset or field its summary, size in tokens, blast radius, dead code, what a test has to mock, test status and lint findings. |
| [`lu docs`](commands.md#lu-docs) | Writes Markdown documentation (one page per program and job, an index, and `data.md` / `copybooks.md` cross-references) from a `lu scan` database. |
| [`lu testdata`](commands.md#lu-testdata) | Generates input files for the batch programs of a checkout (`ebcdic` IBM-037 for z/OS by default, or `ascii` for GnuCOBOL; `--mask` masks non-key PII fields): one file per input dataset, keys in order, and cross-file keys matched. |
| [`lu field-impact`](commands.md#lu-field-impact) | Analyzes cross-program COBOL field and record-layout impact: byte lengths, sibling offset shifts, `REDEFINES` collisions, `MOVE`/`LINKAGE` truncations, JCL LRECL mismatches, DB2 DDL width mismatches, and CICS BMS screen truncations. |
| [`lu pr-impact`](commands.md#lu-pr-impact) | Analyzes pull-request change risk, mainframe blast radius, COBOL business-rule diffs, and affected `.cut` mock test coverage, with optional CI gates (`--fail-on-risk`, `--fail-on-uncovered`, `--run-mocks`). |
| [`lu slice`](commands.md#lu-slice) | Ranks Strangler-Fig vertical extraction slices by domain, CICS transaction, or batch job, synthesizes an OpenAPI 3.1 interface contract (`--openapi`), and builds a characterization mock test plan (`--scaffold-mocks`). |
| [`lu spec`](commands.md#lu-spec) | Generates a living functional specification and automated `EVALUATE`/`IF` decision tables for a COBOL program, CICS transaction, or JCL batch job, with inputs/outputs, business rules, error codes, side effects, and `.cut` verification coverage. |
| [`lu bench`](commands.md#lu-bench) | Runs a read-only, offline self-benchmark on a checkout (scan speed, incremental scaling, query latency, parse coverage, and missing dependencies). |
| [`lu mcp`](commands.md#lu-mcp) | Starts the MCP server (the COBOL questions and the mock runners) so an AI assistant can call lucille as tools. It speaks JSON-RPC on stdin/stdout. |

