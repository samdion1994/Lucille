# Scan database

`lu scan` parses a checkout (COBOL, copybooks, JCL, PL/I, HLASM, REXX, and CICS/DB2/IMS definitions) and writes a structured **SQLite** (default: `./.lucille/lucille-connections.db`) or **PostgreSQL** (`--db postgresql://...`, requiring `pip install 'lucille[postgres]'`) database.

[Back to the Top-level commands index](README.md) · [`lu scan` command](commands.md#lu-scan) · [All commands](../README.md)

Commands like `lu floorplan`, `lu entry-points`, `lu call-tree`, `lu metrics`, `lu docs`, and `lu testdata` read this database, and you can also query it directly with `sqlite3`, `psql`, or any SQL client without needing Lucille installed.

```bash
lu scan .
sqlite3 .lucille/lucille-connections.db ".tables"
```

Database target selection order: `--db FILE|URL`, then `$LUCILLE_DB_URL`, then `[scan].db` in `lucille.toml` (or `[tool.lucille.scan].db` in `pyproject.toml`), else `./.lucille/lucille-connections.db`. Open the file or URL `lu scan` names on its `database:` line (if an older version's `./lucille-connections.db` could not be moved into `.lucille/`, the scan says so and writes that one).

- **Incremental updates:** `lu scan . --incremental` reuses extracted data for unchanged files and only reparses modified or new files.
- **Atomic writes:** On SQLite, the database is built in a temporary file beside the target and renamed over it only when complete; on PostgreSQL, Lucille-owned tables and views are swapped atomically.
- **Schema version:** Stored in `PRAGMA user_version` on SQLite and in `schema_meta` on PostgreSQL (currently `12`).
- **Skipping deep COBOL analysis:** Pass `--no-results` for a faster scan that omits per-program COBOL analysis tables (`data_items`, `field_flows`, `statements`, etc.).

To exclude files or directories from a scan, list their literal paths relative
to the scanned repository root in `lucille.toml`:

```toml
[scan]
exclude = ["archive", "generated/old.cbl"]
```

Excluded directories include their descendants. Paths are not glob patterns;
they must stay inside the scan root. Incremental scans remove previously
scanned excluded files from the current results. The setting affects `lu scan`,
not standalone analysis commands. An explicitly configured external library
or a non-excluded library may still provide dependencies to included files.

## Tables and views

### Core graph

Defined in [`lucille.scan.store`](../../src/lucille/scan/store.py) and [`lucille.scan.relations`](../../src/lucille/scan/relations.py).

| Table / View | Purpose | Key columns |
| --- | --- | --- |
| `scans` | History of scan runs on this database | `id`, `repo_root`, `mode`, `started_at`, `finished_at`, `lucille_version`, `detail_json` |
| `files` | Every scanned file and its parse status | `id`, `path`, `language`, `kind`, `name`, `sha256`, `parse_status`, `error`, `names_json`, `defines_json`, `traits_json` |
| `connections` | Directed edges between files and external resources (calls, copybook includes, job steps, datasets, tables, files, IMS segments) | `id`, `source_file_id`, `source_name`, `source_kind`, `type`, `target_name`, `target_kind`, `target_file_id`, `resolution`, `confidence`, `line`, `detail_json`, `derived` |
| `connections_all` *(view)* | `connections` plus derived inverse rows (`called_by`, `included_by`, `executed_by`, `main_program`) with `inverse = 1` | Same columns as `connections`, plus `inverse` (`0` or `1`) |
| `data_relations` | Derived directed dataflow edges (`source -> target`) between datasets, VSAM files, DB2 tables, IMS segments/DBs, and CICS files through batch programs, JCL utilities, temp datasets, online programs, views, and AIX definitions | `id`, `source_name`, `source_kind`, `target_name`, `target_kind`, `program`, `program_file_id`, `job`, `job_file_id`, `step`, `via`, `confidence`, `detail_json` |
| `copy_members` | Cached copybook-to-copybook member names keyed by content hash for incremental scans | `sha256`, `members_json` |

`connections.resolution` classifies each target as `resolved` (matched a scanned file), `system` (IBM/vendor utility or interface), `builtin_proc` (bundled JCL PROC), `external` (dataset, database, or DB2 location), `internal` (file, cursor, or prepared statement declared in the same source), or `unresolved`.

### Entry points and call flows

Defined in [`lucille.scan.flows`](../../src/lucille/scan/flows.py).

| Table / View | Purpose | Key columns |
| --- | --- | --- |
| `entry_points` | Batch jobs, CSD transactions, CICS programs, IMS message programs, MQ listeners, and `ENTRY` points | `id`, `kind`, `name`, `file_id`, `programs_json`, `detail_json` |
| `flow_nodes` | Depth-first call tree for each entry point (root at `depth = 0`) | `id`, `entry_point_id`, `parent_id`, `depth`, `name`, `kind`, `via`, `file_id`, `resolution`, `seen`, `category`, `detail_json` |
| `entry_point_members` *(view)* | Distinct members reached by each entry point (excluding the root) | `entry_point_id`, `category`, `name`, `file_id` |

### Business rules, metrics, and risk

Defined in [`lucille.scan.store`](../../src/lucille/scan/store.py), [`lucille.scan.metrics`](../../src/lucille/scan/metrics.py), and [`lucille.scan.findings`](../../src/lucille/scan/findings.py).

| Table / View | Purpose | Key columns |
| --- | --- | --- |
| `business_rules` | Extracted COBOL validations, calculations, and decisions | `id`, `file_id`, `seq`, `kind`, `text`, `source`, `line`, `paragraph`, `copybook` |
| `program_metrics` | Per-program rule counts and cyclomatic complexity | `file_id`, `validations`, `calculations`, `decisions`, `max_complexity`, `total_complexity`, `paragraphs`, `worst_paragraph` |
| `file_metrics` | File sizes, fan-in/fan-out, and transitive blast radius | `file_id`, `bytes`, `lines`, `code_lines`, `comment_lines`, `tokens`, `fan_in`, `fan_out`, `blast_files`, `blast_programs`, `blast_jobs`, `blast_entry_points`, `blast_datasets` |
| `program_code` | COBOL statement counts, nesting, `GOTO`/`ALTER`, dead paragraphs, and unused fields | `file_id`, `statements`, `max_nesting`, `gotos`, `alters`, `extended_complexity`, `dead_paragraphs`, `unused_fields`, `unused_in_copybooks`, `dead_json`, `unused_json` |
| `field_metrics` | Copybook field usage and blast radius across programs and jobs | `id`, `file_id`, `copybook`, `field`, `level`, `line`, `programs`, `via_group`, `blast_programs`, `blast_jobs` |
| `dataset_metrics` | Per-dataset reader/writer program and job step counts, plus GDG metadata | `name`, `reading_programs`, `writing_programs`, `jobs`, `read_steps`, `write_steps`, `gdg`, `gdg_limit` |
| `dataset_touches` | Ordered JCL step touches per dataset (`read`, `write`, `update`, `delete`, `define`) | `id`, `dataset`, `file_id`, `job`, `step`, `seq`, `ddname`, `mode`, `program`, `line`, `generation` |
| `mock_needs` | External dependencies a COBOL unit test must mock (`CALL`, files, SQL, CICS, IMS) | `file_id`, `kind`, `name`, `uses` |
| `test_status` | Unit test coverage and latest run results from `lu mock` | `file_id`, `suites`, `cases`, `result`, `passed`, `failed`, `ran_at`, `mutation_score`, `suites_json` |
| `risk` | Composite risk score and level per program | `file_id`, `score`, `level`, `reasons_json` |
| `summaries` | Generated plain-text summary and token counts per file | `file_id`, `text`, `tokens`, `rules_tokens` |
| `lint_findings` | Every `lu cobol lint` finding per COBOL program (read with its copybooks) and every `lu jcl lint` finding per job and PROC, default rules and severities | `id`, `file_id`, `language`, `rule`, `severity`, `path` (the file the finding is in, a copybook's when a program brought it in), `line`, `col`, `symbol`, `message` |
| `unused_code` | What nothing uses: `program` (no job, transaction or entry point reaches it), `copybook` (nothing COPYs it), `paragraph` (dead), `field` (a program's own, never named), `copybook_field` (no program names it) | `id`, `file_id`, `kind`, `name`, `line`, `reason` |
| `program_overview` *(view)* | One-row-per-program summary joining `files`, `file_metrics`, `program_metrics`, `program_code`, `test_status`, `risk`, and `summaries` | `file_id`, `path`, `name`, `language`, `lines`, `max_complexity`, `blast_jobs`, `test_result`, `risk`, `risk_level`, `summary`, `lint_issues` (lint errors and warnings) |

### COBOL analysis and statement index

Defined in [`lucille.scan.results`](../../src/lucille/scan/results.py). Populated unless `--no-results` is passed.

| Table | Purpose | Key columns |
| --- | --- | --- |
| `data_items` | Every COBOL data item with record name, level, byte offset, length, usage, and PICTURE | `id`, `file_id`, `program`, `qualified_name`, `name`, `level`, `is_group`, `record`, `offset`, `length`, `usage`, `picture` |
| `field_flows` | Value lineage between fields, files, call arguments, and SQL columns | `id`, `file_id`, `program`, `source_kind`, `source`, `source_field`, `target_kind`, `target`, `target_field`, `kind`, `statement`, `line`, `paragraph`, `guarded`, `exact` |
| `statements` | Indexed COBOL statements with verb, paragraph, section, and source text | `id`, `file`, `seq`, `program`, `source_file`, `line`, `verb`, `verb_words`, `paragraph`, `section`, `text`, `operands` |
| `statement_operands` | Operands referenced by each statement and their roles | `statement`, `name`, `leaf`, `roles` |
| `field_declarations` | Field declaration locations per program | `id`, `file`, `unit`, `program`, `seq`, `name`, `declared_in`, `parent` |
| `field_references` | Line-level field references across programs | `id`, `file`, `program`, `field`, `referenced_in`, `line` |
| `program_dd_uses` | COBOL DD/file open modes per program | `file`, `unit`, `program`, `ddname`, `mode`, `file_name`, `opened_in`, `line` |
| `scope_files` / `scope_names` / `file_results` | Cached per-file COBOL analyzer outputs and stamps reused by codebase commands | `path`, `namespace`, `stamps`, `facts` |

## Example SQL queries

Top 10 highest-risk programs:

```sql
SELECT name, lines, max_complexity, blast_jobs, test_result, risk, risk_level
FROM program_overview
ORDER BY risk DESC
LIMIT 10;
```

Every entry point (batch job or online transaction) that reaches a copybook:

```sql
SELECT e.kind, e.name
FROM entry_point_members m
JOIN entry_points e ON e.id = m.entry_point_id
WHERE m.name = 'CUSTREC';
```

All callers of a program (using `connections_all`):

```sql
SELECT target_name AS caller, line
FROM connections_all
WHERE source_name = 'CBACT04C' AND type = 'called_by'
ORDER BY target_name, line;
```

Every job step that reads or writes a dataset, in step order:

```sql
SELECT job, seq, step, program, ddname, mode
FROM dataset_touches
WHERE dataset = 'PROD.ACCT.KSDS'
ORDER BY job, seq;
```

Byte offsets and lengths of fields in a program's record:

```sql
SELECT level, name, offset, length, usage
FROM data_items
WHERE program = 'CBACT04C' AND record = 'ACCOUNT-RECORD'
ORDER BY offset, level;
```
