# Top-level commands

Commands that are not tied to one language: `init`, `config`, `defs`, `ask`, `scan`, `floorplan`, `entry-points`, `call-tree`, `metrics`, `docs`, `testdata`, `bench` and `mcp`.

Run every example from `packages/lucille/` (the `mock` examples change into a sample folder first, as shown).

## Commands

| Command | What it does |
| --- | --- |
| [`lu init`](commands.md#lucille-init) | Writes `AGENTS.md` and `CLAUDE.md` that point an AI assistant at the right lucille commands for a checkout, and adds the Claude Code hooks that run lucille for it to `.claude/settings.json` (`--no-hooks` to skip). `--dry-run` shows what it would write. |
| [`lu config`](commands.md#lucille-config) | Shows which `lucille.toml` the current folder uses and the settings read from it. |
| [`lu config migrate`](commands.md#lucille-config-migrate) | Converts old per-language config files (`cobol.yml`, ...) to one `lucille.toml`. `--dry-run` prints the result. |
| [`lu defs`](commands.md#lucille-defs) | Reads CICS CSD and BMS, DB2 DDL and IMS DBD/PSB/ACBGEN definition files and prints them as JSON; `--link` cross-checks IMS PSBs, DBDs and ACBGEN statements. |
| [`lu ask`](commands.md#lucille-ask) | Answers a plain-English question about a code folder by picking and running the right analyzer. |
| [`lu scan`](commands.md#lucille-scan) | Records every connection in a checkout (calls, copybooks, job steps, datasets, tables, transactions) in a structured [SQLite database](scan-database.md) that `entry-points`, `call-tree` and `floorplan` read. `--incremental` reparses only what changed. |
| [`lu floorplan`](commands.md#lucille-floorplan) | Draws an interactive map of a checkout (`build`), serves it on 127.0.0.1 with an Ask bar that answers questions through the Claude Code or GitHub Copilot CLI (`serve`). |
| [`lu entry-points`](commands.md#lucille-entry-points) | Lists the batch jobs and online transactions (CSD transactions, CICS programs, IMS message programs, MQ listeners) a `lu scan` database records. |
| [`lu call-tree`](commands.md#lucille-call-tree) | Maps every program, copybook, dataset, table and file a job or transaction reaches, from a `lu scan` database. |
| [`lu metrics`](commands.md#lucille-metrics) | The numbers the scan stores: programs ranked by risk, and for one program, job, copybook, dataset or field its summary, size in tokens, blast radius, dead code, what a test has to mock and test status. |
| [`lu testdata`](commands.md#lucille-testdata) | Generates input files for the batch programs of a checkout, ready to upload to z/OS: one EBCDIC file per dataset a program reads, keys in order, and a field used as the key of another file taking its values from that file. |
| [`lu bench`](commands.md#lucille-bench) | Runs a read-only, offline self-benchmark on a checkout (scan speed, incremental scaling, query latency, parse coverage, and missing dependencies). |
| [`lu mcp`](commands.md#lucille-mcp) | Starts the MCP server (the COBOL questions and the mock runners) so an AI assistant can call lucille as tools. It speaks JSON-RPC on stdin/stdout. |

