# Top-level commands

Commands that are not tied to one language: `init`, `config`, `defs`, `ask`, `scan`, `floorplan`, `entry-points`, `call-tree`, `bench` and `mcp`.

Run every example from `packages/zlens/` (the `mock` examples change into a sample folder first, as shown).

## Commands

| Command | What it does |
| --- | --- |
| [`zlens init`](commands.md#zlens-init) | Writes `AGENTS.md` and `CLAUDE.md` that point an AI assistant at the right zlens commands for a checkout. `--dry-run` shows what it would write. |
| [`zlens config`](commands.md#zlens-config) | Shows which `zlens.toml` the current folder uses and the settings read from it. |
| [`zlens config migrate`](commands.md#zlens-config-migrate) | Converts old per-language config files (`cobol.yml`, ...) to one `zlens.toml`. `--dry-run` prints the result. |
| [`zlens defs`](commands.md#zlens-defs) | Reads CICS CSD and BMS, DB2 DDL and IMS DBD/PSB/ACBGEN definition files and prints them as JSON; `--link` cross-checks IMS PSBs, DBDs and ACBGEN statements. |
| [`zlens ask`](commands.md#zlens-ask) | Answers a plain-English question about a code folder by picking and running the right analyzer. |
| [`zlens scan`](commands.md#zlens-scan) | Records every connection in a checkout (calls, copybooks, job steps, datasets, tables, transactions) in a SQLite database that `entry-points`, `call-tree` and `floorplan` read. `--incremental` reparses only what changed. |
| [`zlens floorplan`](commands.md#zlens-floorplan) | Draws an interactive map of a checkout (`build`), serves it on 127.0.0.1 with an Ask bar that answers questions through the Claude Code or GitHub Copilot CLI (`serve`). |
| [`zlens entry-points`](commands.md#zlens-entry-points) | Lists the batch jobs and online transactions (CSD transactions, CICS programs, IMS message programs, MQ listeners) a `zlens scan` database records. |
| [`zlens call-tree`](commands.md#zlens-call-tree) | Maps every program, copybook, dataset, table and file a job or transaction reaches, from a `zlens scan` database. |
| [`zlens bench`](commands.md#zlens-bench) | Runs a read-only, offline self-benchmark on a checkout (scan speed, incremental scaling, query latency, parse coverage, and missing dependencies). |
| [`zlens mcp`](commands.md#zlens-mcp) | Starts the MCP server (the COBOL questions and the mock runners) so an AI assistant can call zlens as tools. It speaks JSON-RPC on stdin/stdout. |

