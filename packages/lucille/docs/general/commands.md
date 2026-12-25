# Top-level commands

Commands that work on any language or on the project as a whole.

[Back to the Top-level commands index](README.md) · [All commands](../README.md)

## `lu init`

Sets a checkout up so lucille runs for an AI assistant. It writes `AGENTS.md` and `CLAUDE.md` that point the assistant at the right lucille commands, writes a starter `lucille.toml` when none exists (`--no-config-file` to skip), adds four Claude Code hooks to `.claude/settings.json` (`lu ask` and `lu mock app diff` run before a prompt, `lu cobol check edits` and `lu mock affected` after an edit, so the assistant starts from their output), and warms the per-user facts cache (`--no-warm` to skip). A prompt hook that cannot answer within its time budget (60 seconds for `lu ask`, 120 for `lu mock app diff`; `LUCILLE_HOOK_BUDGET` sets another number of seconds) says so and names the command to run, so the prompt is not held for nothing. Rerunning it adds nothing twice. `--no-hooks` leaves the settings file alone, and `--dry-run` shows what it would write.

```bash
lu init --root examples/mock/custprog --dry-run
```

**Output:**

````text
--- would write AGENTS.md
<!-- lu init: start -->
## COBOL analysis: run lu cobol first

This checkout has COBOL programs. Answer questions about them with `lu cobol` (and `lu jcl`) before reading sou...

Which command answers which question:

```
  If field X of an input changes, which output fields change (step by step
  through the job, every job that reads the dataset)?
      reach X ./ --jcl jcl/ --dataset INPUT.DSN   (or --program PGM)
  What does widening / changing field X touch: every line that refers to
  it, the records that change length, the programs to recompile?
...
````

## `lu config`

Shows which `lucille.toml` the current folder uses and the settings read from it.

```bash
cd tests/cobol/eval/shop
lu config
```

**Output:**

```text
Config file: tests/cobol/eval/shop/lucille.toml
Schema version: 1

[cobol.project]
  copybook_path:
    - tests/cobol/eval/shop/orders/copy
    - tests/cobol/eval/shop/enterprise/copybooks  (not an existing directory)
    - tests/cobol/eval/shop/legacy/copy  (not an existing directory)
  dialect: ibm-enterprise
  extensions:
    - .cbl
    - .CBL
```

## `lu config migrate`

Converts old per-language config files (`cobol.yml`, ...) to one `lucille.toml`. `--dry-run` prints the result.

```bash
lu config migrate examples/cobol/config --dry-run
```

**Input:** [`examples/cobol/config/cobol.yml`](../../examples/cobol/config/cobol.yml), lines 1-2:

```yaml
copybook_paths:
  - copy
```

**Output:**

```text
# Migrated by `lu config migrate` from: cobol.yml

[cobol.project]
copybook_path = ["copy"]
```

## `lu cache`

Shows and clears what lucille keeps for you outside any checkout: the MCP
facts cache, a scan cache, lucille mock's toolchain/work directories and its generated
Claude plugin. They live under one folder: `%LOCALAPPDATA%\lucille` on
Windows, `~/Library/Caches/lucille` on macOS, `~/.cache/lucille` (or
`$XDG_CACHE_HOME/lucille`) elsewhere, or `$LUCILLE_STATE_DIR`. The caches are
kept under 2 GiB together (`$LUCILLE_CACHE_MAX_BYTES`), the least recently
used going first.

```bash
lu cache info
```

**Output** (on Linux, nothing cached yet):

```text
lucille state: ~/.cache/lucille
  facts              0 B     0 entries  ~/.cache/lucille/cache/facts
  scan               0 B     0 entries  ~/.cache/lucille/cache/scan
  toolchains         0 B     0 entries  ~/.cache/lucille/toolchains
  plugins            0 B     0 entries  ~/.cache/lucille/plugins
cache limit: 2.0 GiB (cache/ areas, LUCILLE_CACHE_MAX_BYTES)
```

`lu cache info --json` prints the same as JSON. `lu cache clear`
removes the caches (they are rebuilt on demand); `--area NAME` clears one
area, and `--all` also removes the toolchains and plugins, which are slow to
rebuild.

## `lu defs`

Reads CICS CSD and BMS, DB2 DDL, IMS DBD/PSB/ACBGEN and MFS (FMT and MSG source, `--kind mfs`) definition files and prints them as JSON.
With `--link`, it reads several IMS members (DBDs, PSBs, ACBGEN control
statements) and cross-checks them instead: every PCB's DBD, each SENSEG and
SENFLD against the DBD, `KEYLEN=`, `PROCSEQ=` indexes, logical and index DBD
sources, and what each ACBGEN `BUILD` builds (`--strict` exits 1 on any finding):

```bash
lu defs tests/defs/samples/BANKCSD.csd
```

**Input:** [`tests/defs/samples/BANKCSD.csd`](../../tests/defs/samples/BANKCSD.csd), lines 1-6:

```text
* CICS RESOURCE DEFINITIONS FOR THE BANK APPLICATION (DFHCSDUP INPUT)
DEFINE TRANSACTION(ACCT) GROUP(BANKGRP)
       PROGRAM(ACCTINQ) TWASIZE(0) PROFILE(DFHCICST)
       DESCRIPTION(Account inquiry from the
       branch terminals)
DEFINE TRANSACTION(ACUP) GROUP(BANKGRP) PROGRAM(ACCTUPD)
```

**Output:**

```json
{
  "source_file": "tests/defs/samples/BANKCSD.csd",
  "kind": "CSD",
  "transactions": [
    {
      "transid": "ACCT",
      "program": "ACCTINQ",
      "group": "BANKGRP",
      "description": "Account inquiry from the branch terminals",
      "profile": "DFHCICST",
      "remote_system": null,
      "status": null,
      "db2_entry": null,
      "db2_plan": null,
      "source": "DFHCSDUP",
      "line": 2
    },
    {
      "transid": "ACUP",
      "program": "ACCTUPD",
      "group": "BANKGRP",
      "description": "Account update",
...
```

With `--link`, it cross-checks IMS DBDs, PSBs and ACBGEN control statements:

```bash
lu defs --link tests/defs/samples/ims/*.dbd tests/defs/samples/ims/ORDPSB.psb tests/defs/samples/ims/ACBGEN.acb
```

**Output:**

```json
{
  "source_files": [
    "tests/defs/samples/ims/ORDCUSX.dbd",
    "tests/defs/samples/ims/ORDDB.dbd",
...
  ],
  "kind": "IMS",
  "databases": [
    {
      "name": "ORDCUSX",
      "organization": "INDEX",
      "references": ["ORDDB"],
      "used_by_psbs": ["ORDPSB"]
    },
...
  ],
  "psbs": [
    {
      "name": "ORDPSB",
      "pcb_databases": ["ORDDB", "ORDLDB"],
      "databases": ["ORDCUSX", "ORDDB", "ORDIX", "ORDLDB", "PARTDB"]
    }
  ],
  "findings": []
}
```

## `lu ask`

Answers a plain-English question about a code folder by picking and running the right analyzer.

```bash
lu ask where does WS-FEE come from --root tests/cobol/samples/lineage
```

**Output:**

```text
$ lu cobol analyze where-from WS-FEE --root . --format text
where-from WS-FEE
=================
field: WS-FEE
kind: field
direction: backward
found: yes
depth: -
programs: READER, SUBPGM, WRITER
tables: ACCOUNT.BALANCE
datasets: FEEJOB/&&FEES, PROD.FEE.SUMMARY, PROD.TRAN.DAILY
hit_count: 16
by_confidence:
  exact: 15
  overlap: 1
may_be_overwritten: 0
trail_ends:
  - WRITER:WS-RATE
  - PROD.TRAN.DAILY@10+9
  - WRITER:WS-TOTAL
  - SUBPGM:LK-REC.LK-AMT
  - WRITER:OUT-REC.OUT-FEE
  - WRITER:WS-ALT
hits:
  - READER.cbl:28  FEE-REC.FEE-FEE
    program: READER
    node_kind: item
    derived: no
    confidence: exact
    file: READER.cbl
    path: READER:FEE-REC.FEE-FEE (MOVE at READER.cbl:28)
...
```

## `lu scan`

Records a repository's connections in a SQLite or PostgreSQL database: COBOL, copybooks, JCL, PL/I, HLASM, REXX and the CICS, DB2 and IMS definitions, with every call, include, job step, dataset, table and transaction between them. A name with several candidate files resolves to the nearest one.

```bash
lu scan examples/mock/oraclemix/src --db oraclemix.db --no-progress
```

**Output:**

```text
scanned 31 files in examples/mock/oraclemix/src (1.1s): bms 1, copybook 3, job 6, program 21
mode: rebuild
connections: 176 (resolved 30, system 17, external 89, internal 40)
  by type: COBOL_DATASET_READS 14, COBOL_DATASET_WRITES 6, accesses_database 1, accesses_file 30, calls 19, creates_dataset 2, declares_cursor 1, depends_on_dataset 28, executes 14, fetches_cursor 1, file_io_manifest 11, includes 11, names_dataset 2, reads_file 17, reads_table 2, receives_map 1, sends_map 1, starts_transaction 1, subroutine 2, writes_file 11, writes_table 1
entry points: 10 (batch_job 6, cics_program 2, ims_transaction 1, mq_listener 1)
metrics: 21 programs scored, 27 summaries (`lu metrics`)
results: 293 data items, 566 field flows
database: oraclemix.db
```

`--db FILE|URL` accepts a SQLite file path or a PostgreSQL URL (`postgresql://...`, requiring `lucille[postgres]`; default: `$LUCILLE_DB_URL`, `[scan].db` in `lucille.toml`, or `./.lucille/lucille-connections.db`). `--incremental` reuses what an earlier scan of the same database read and reparses only the files that changed; `--no-results` skips storing per-program COBOL analysis tables for a faster scan; `--suffix-only` turns off content sniffing of files without a known suffix; `--jobs N` sets the worker count; `-v` / `--debug` / `--trace` and `--log-file FILE` log per-phase timing. See [Scan database](scan-database.md) for the full schema (tables, views, and example SQL queries).

## `lu floorplan`

Draws an interactive map of a checkout: programs, copybooks, jobs and definitions grouped into parts, the calls, includes and job steps between them, and the tables, datasets and IMS databases they use. The self-contained page is built on the [floorplan](https://github.com/haydenschmitty/floorplan) viewer (MIT); open it in a browser. Without `--out` the map goes to `<repo>/.lucille/floorplan/`.

The build checks an existing scan's inputs and reuses it without rewriting the database when it is current; otherwise it runs an incremental scan without filling analysis results (`lu scan --no-results`). Previously stored results for unchanged files are carried over, but changed files' analysis results are not refreshed; run `lu scan --incremental` to fill them. `--db FILE` reads a scan as-is without checking or updating it.

Build progress and elapsed time are reported on stderr, including scan refresh,
batch processing and dataset layouts. Use `--no-progress` to suppress them.
Add `--debug-freshness` for timed freshness substeps, including reading and
hashing, preprocessing and dependency checks. It also works with
`--no-progress`; preprocessing is included in the input-preparation total.

Processed JCL is cached in `<out>/.cache/preprocessed-jcl.sqlite` for the
freshness check and batch model. Changing the source, hook, declared
dependencies, Python runtime or Lucille build invalidates the corresponding
entries. If the cache cannot be used, a warning is logged and the hooks run
normally. Hooks must declare their external inputs as described in
[Templated sources](../getting-started.md#templated-sources-preprocessors).
On Windows, processed-JCL caching is disabled because private cache permissions
cannot be verified.

Dataset layouts are collected for all bound programs and datasets. A warning
identifies unreadable programs and file bindings without a record layout.
Builds reuse successful layouts from a cache under the output directory when
their inputs are unchanged; unreadable programs are retried. Preprocessors
must declare their external inputs as described in
[Templated sources](../getting-started.md#templated-sources-preprocessors) for
cached layouts to be reused safely. The COBOL parser caps pathological
`OCCURS` expansion and notes this in layout caveats.

```bash
lu floorplan build examples/mock/oraclemix/src --out /tmp/oraclemix-map --no-progress
```

**Output** (the last lines):

```text
parts: 8 (CICS, Batch jobs, Programs, Copybooks, DB2 tables, Datasets, CICS files, IBM and vendor programs), 18 smaller
files: 31, links: 87, transactions: 0, flows: 4
descriptions: files 20/31, transactions 0/0
health: 0 to look at (high 0, medium 0), screens: 1
recent work: 0 card(s)
map: /tmp/oraclemix-map/index.html
```

The map opens in one of three modes, switched at the top of the page: **Analyst** (business areas, screens and jobs to follow, datasets in plain names, and the business rules each program checks, in the words of its own messages), **Developer** (members, technical detail, what each program calls, copies and reads or writes with its line numbers, its cyclomatic complexity, and Health) and **Architect** (an architecture diagram: numbered lanes for CICS, IMS TM and MQ, batch jobs and shared copybooks, columns from what starts work through the programs to the data they keep and what goes out, links typed as control, reads, writes or messages, and a CICS file whose dataset the checkout cannot prove drawn dashed with the reason; click a part to light up what it touches, export it as SVG or PNG. Its Cards view is the board of the online areas, the batch schedules, the datasets and databases both use, the interfaces (data that comes in or goes out, MQ, file transfers), and the biggest programs with their complexity). Rules and complexity come from the scan, which stores them for every COBOL program in its `business_rules` and `program_metrics` tables. `--mode analyst|developer|architect` picks the one it opens in (default: from `architecture.json`'s audience, else analyst); each viewer's last choice is kept in their browser. On the served map, the Ask bar's starter questions and the wording of its answers follow the mode.

```bash
lu floorplan build . --mode architect
```

`lu floorplan serve REPO` serves the built map on 127.0.0.1 with what a file copy cannot do: the Ask bar (answered by the Claude Code CLI or the GitHub Copilot CLI on your account, read-only, in the repository), saved flows, and reload when the map is built again. `lu floorplan describe` writes worksheets for naming members; `lu floorplan query` is what the Ask bar's agent runs.

The Ask bar treats the mapped repository's own agent settings as untrusted, since anyone who can commit to it can write them:

- **Claude Code** is fully isolated. It loads only your own settings (`~/.claude/settings.json`) and managed settings. The repository's `.claude/settings.json` and `.claude/settings.local.json` are ignored, so their hooks do not run and their allow rules, environment variables and plugins do not apply. Your own hooks still run.
- **GitHub Copilot** loads a repository's hooks (`.github/hooks/*.json`, the `hooks` in `.github/copilot/settings.json` and in `.claude/settings.json`), workspace MCP servers and extensions only in a folder you have trusted. The Ask bar never trusts the folder for you: it does not pass `--trust-folder` and drops `COPILOT_ALLOW_ALL` and the `GITHUB_COPILOT_PROMPT_MODE_*` variables. If you have already trusted the repository's folder, or a folder above it, in Copilot, its hooks still run when the Ask bar asks a question; Copilot CLI has no option to skip them. To avoid that, do not trust that folder in Copilot, or remove it (and any parent) from `trustedFolders` in `~/.copilot/config.json` before you serve the map, or answer with Claude Code (`--engine claude`; `auto`, the default, picks it whenever it is installed).

## `lu entry-points`

Lists the batch jobs and online transactions a `lu scan` database records: JCL jobs that execute a program (a job running only utilities such as IDCAMS or SORT counts, its programs then those utilities), CSD transactions, CICS programs no transaction starts or whose opening paragraph has CICS start-up code (an EIBCALEN or DFHCOMMAREA test, RECEIVE, RETURN TRANSID), IMS message programs, MQ listeners, and the `ENTRY 'name'` statements right after PROCEDURE DIVISION (`program_entry`; DLITCBL marks IMS DL/I batch).

```bash
lu scan examples/mock/oraclemix/src --db oraclemix.db --no-progress
lu entry-points --db oraclemix.db
```

**Output:**

```text
batch_job         ACCTJOB    ACCTUPD  (ACCTJOB.jcl)
batch_job         CUSTJOB    CUSTEXT, CUSTSUM  (CUSTJOB.jcl)
batch_job         DB2JOB     DB2RPT  (DB2JOB.jcl)
batch_job         IMSJOB     IMSBMP  (IMSJOB.jcl)
batch_job         MISCJOB    DYNDRV, NESTPGM  (MISCJOB.jcl)
batch_job         VSAMJOB    VSKSDSR, VSKSDSD, VSESDS, VSRRDS  (VSAMJOB.jcl)
cics_program      CUSTINQ    CUSTINQ  (CUSTINQ.cbl)
cics_program      VSCICS     VSCICS  (VSCICS.cbl)
ims_transaction   PRTINQ     PRTINQ  (PRTINQ.cbl)
mq_listener       MQLSN      MQLSN  (MQLSN.cbl)
10 entry points: batch_job 6, cics_program 2, ims_transaction 1, mq_listener 1
```

`--kind K` keeps one kind (repeatable); `--format json` prints each entry point's kind, name, path, programs and detail.

`lu scan` already stores the same entry points and their flows in the database (tables `entry_points` and `flow_nodes`, view `entry_point_members`), so other tools can query them with SQL, for example every entry point that reaches a copybook:

```sql
SELECT e.kind, e.name FROM entry_point_members m
JOIN entry_points e ON e.id = m.entry_point_id WHERE m.name = 'CUSTREC';
```

## `lu call-tree`

Maps everything a job or transaction reaches from a `lu scan` database: the programs, REXX execs and copybooks it runs, calls and includes (followed), and the PROCs, datasets, files, tables, IMS segments, CICS files, MQ / DL/I calls and utilities they name. NAME is a job name, a TRANSID or a program; `--all` maps every entry point.

```bash
lu call-tree ACCTJOB --db oraclemix.db
```

**Output:**

```text
batch_job ACCTJOB  (ACCTJOB.jcl)
|-- executes IDCAMS [program] system
|-- executes ACCTUPD [program]  ACCTUPD.cbl
|   |-- reads_file TRAN-FILE [file] internal
|   |-- reads_file ACCT-MAST [file] internal
|   |-- writes_file ACCT-MAST [file] internal
|   |-- includes CUSTREC [copybook]  CUSTREC.cpy
|   |-- COBOL_DATASET_READS PROD.ACCT.TRANS [dataset] external
|   |-- COBOL_DATASET_READS PROD.ACCT.KSDS [dataset] external
|   `-- COBOL_DATASET_WRITES PROD.ACCT.KSDS [dataset] external
|-- depends_on_dataset PROD.LOADLIB [dataset] external
|-- depends_on_dataset PROD.ACCT.TRANS [dataset] external
`-- depends_on_dataset PROD.ACCT.KSDS [dataset] external
  copybooks (1): CUSTREC
  datasets (3): PROD.ACCT.KSDS, PROD.ACCT.TRANS, PROD.LOADLIB
  files (2): ACCT-MAST, TRAN-FILE
  programs (1): ACCTUPD
  utilities (1): IDCAMS
```

`--summary` prints only the lists at the end, `--depth N` stops the walk after N levels, `--format json` prints the tree and the lists. Delete `oraclemix.db` afterwards.

## `lu metrics`

Shows the numbers `lu scan` stores, so nobody has to walk the graph or read a program to get them. With no name it ranks the programs (`--by risk`, the default, `blast`, `complexity`, `tokens`, `fan-in`, `dead` or `lint`; `--top N`, `--min N`), lists the files that were not read whole or changed since the scan, what nothing uses (programs nothing runs, copybooks nothing COPYs, dead paragraphs, unused fields; `--unreachable` lists every unreached program) and the lint findings by severity. With a name (a program, job, copybook, dataset, `COPYBOOK.FIELD` or a field) it prints the stored summary first, then size and token cost, complexity, dead code, what a change reaches, what a test has to mock, test status, risk, `UNUSED` when nothing uses it, and its lint errors and warnings (`--fields` lists every one). `--format json` gives the same as data.

```bash
lu metrics --db carddemo.db --top 3
lu metrics COACTUPC CVACT01Y.ACCT-ID --db carddemo.db
```

**Output:**

```text
118 files scanned 2026-11-28T19:52:57+00:00: copybook 47, job 38, proc 2, program 31
not read whole (17): answers about these may miss facts
  src/COACTUPC.cbl: partial COPY DFHBMSCA was not expanded; its content is omitted from the parsed program (and 3 more)
  ...
changed since the scan: none
risk: 17 high, 12 medium, 2 low; 0 programs have tests
top 3 programs by risk:
  COACTUPC   risk 95 high     4236 lines ~ 45415 tokens  reach  16  complexity 167 in 3300-SETUP-SCREEN-ATTRS; 66 GO TO; 16 programs depend on it; reached by 17 entry points; no tests
  COCRDUPC   risk 84 high     1560 lines ~ 15330 tokens  reach  16  complexity 35 in 3300-SETUP-SCREEN-ATTRS; 21 GO TO; 16 programs depend on it; reached by 17 entry points; no tests
  COCRDLIC   risk 79 high     1459 lines ~ 14627 tokens  reach  16  complexity 29 in YYYY-STORE-PFKEY; 16 GO TO; 16 programs depend on it; reached by 17 entry points; no tests
one item: lu metrics NAME (a program, job, copybook, dataset or COPYBOOK.FIELD)
```

```text
COACTUPC  src/COACTUPC.cbl  (cobol program)
NOT READ WHOLE (partial): COPY DFHBMSCA was not expanded; its content is omitted from the parsed program (and 3 more)
COACTUPC: COBOL CICS online program, 4,236 lines, 101 paragraphs, complexity up to 167. Calls COMEN01C, CSUTLDTC. Reads ACCTDAT, CUSTDAT, CXACAIX; writes ACCTDAT, CUSTDAT. 42 validations, 2 calculations. Uses 16 copybooks. ...
size       4,236 lines (3,368 code), ~45,415 tokens to read whole; summary ~106, business rules ~501
complexity max 167 (3300-SETUP-SCREEN-ATTRS), total 521, 101 paragraphs, 1,415 statements, nesting 3, 66 GO TO, 0 ALTER
dead code  5 paragraphs nothing reaches: 0000-MAIN-EXIT (1021), 1230-EDIT-ALPHANUM-REQD (1955), ...
unused     17 fields of its own nothing names: LIT-CARDUPDATE-PGM (541), ... (+9 more); 20 more in its copybooks
reach      fan-in 1, fan-out 18; a change reaches 16 programs and 0 jobs (16 files), 17 entry points, 5 datasets written
to mock    call CSUTLDTC; cics COACTUPC, COMEN01C; cics_command ABEND, HANDLE, READ, RECEIVE, RETURN (+4 more); cics_file ACCTDAT, CUSTDAT, CXACAIX
tests      none
risk       95 high: complexity 167 in 3300-SETUP-SCREEN-ATTRS; 66 GO TO; 16 programs depend on it; reached by 17 entry points; no tests

CVACT01Y.ACCT-ID  (field, level 5, copy/CVACT01Y.cpy:5)
use        named by 8 programs, 2 more through a group; a change reaches 24 programs and 6 jobs
```

The token counts are estimates (no tokenizer is bundled), meant for deciding whether to read a file whole. The risk score ranks what to test first: complexity, how far a change travels, and how little would catch a mistake. The same numbers are in the database for SQL:

```sql
SELECT name, risk, risk_level, blast_programs, test_result, summary
FROM program_overview ORDER BY risk DESC LIMIT 10;
```

## `lu docs`

Writes documentation for a checkout as Markdown, from the database `lu scan` wrote: one page per program and per job, an index, and two cross-references (`data.md`: every dataset, table and file with what reads and writes it; `copybooks.md`: every copybook with what includes it). Nothing is parsed again and no AI is asked, so it takes a moment and the pages say only what the scan found. A program page gives what its own header comment says it is for, the stored summary, a diagram of its direct neighbours, what starts it (jobs, CICS transactions), what it calls and what calls it, its copybooks, the tables, datasets and files it reads and writes, its business rules with their lines, then size, complexity, reach, tests and risk. A job page draws its steps with the datasets passing through them, then lists the steps in order with what each runs and the datasets each step reads and writes (by what the step's program does with the file where the scan knows it, else by the DISP). The diagrams are Mermaid blocks, which GitHub, GitLab and VS Code draw. Pages link to each other, and a page says so when its source was not read whole or changed after the scan.

```bash
lu scan examples/mock/jobflow --db jobflow.db --no-progress
lu docs --db jobflow.db --out jobflow-docs
```

```text
wrote 2 program pages and 1 job pages to jobflow-docs (6 pages: 6 written, 0 unchanged, 0 removed)
start at jobflow-docs/index.md
```

`jobflow-docs/jobs/CUSTJOB.md` then holds, among the rest:

```text
| # | Step | Runs | Line |
| --- | --- | --- | --- |
| 1 | `CLEANUP` | `IEFBR14` (system) | 3 |
| 2 | `EXTRACT` | [CUSTEXT](../programs/CUSTEXT.md) | 6 |
| 3 | `SORTHI` | `SORT` (system) | 10 |
| 4 | `REPORT` | [CUSTRPT](../programs/CUSTRPT.md) | 18 |
```

You can also pass a positional `FOLDER` (`lu docs FOLDER`) to scan and document into `FOLDER/.lucille/docs`. Without `--out` the pages go to `./.lucille/docs`; without `--db` the command uses `./.lucille/lucille-connections.db`, scanning `--repo` first when it does not exist and bringing it up to date otherwise. Run it again after a change: pages whose content is the same are left alone (they carry no date, only the index does), and the page of a program that was deleted is removed. It only ever touches files it wrote, which open with a "Generated by `lu docs`" comment, and stops when another file is in the way. `--format json` prints the counts as data. Delete `jobflow.db` and `jobflow-docs` afterwards. [examples/docs/carddemo](../../examples/docs/carddemo/README.md) holds what it writes for a whole application, AWS CardDemo.

## `lu testdata`

Generates input files for the batch programs of a checkout, ready to upload to z/OS (or to run locally under GnuCOBOL with `--encoding ascii`). It writes one file per dataset a COBOL program reads through a job's DD, from the record the program holds it in (the record it is `READ ... INTO` when that is as long as the file's own, else the file's own record): EBCDIC code page 037 by default (`--encoding ebcdic`, the only EBCDIC code page written), fixed-length records with no separators, packed and binary fields as z/OS holds them. Where a program moves a field of one file into the `RECORD KEY` of another, that field takes its values from the other file, so the lookup finds a record. An indexed file's records are in key order, one per key. Everything comes from the database `lu scan` wrote; run `lu init` first so the scan finds the copybooks.

```bash
lu scan examples/mock/jobflow --db jobflow.db --no-progress
lu testdata --db jobflow.db --out jobflow-testdata --rows 5
```

```text
wrote 1 file to jobflow-testdata
  PROD.CUST.MASTER: 5 records of 20 bytes, from CUST-IN-REC in CUSTEXT
code page: IBM-037
where each file goes and how to upload it: jobflow-testdata/README.md
```

`jobflow-testdata/readable/PROD.CUST.MASTER.csv` holds the same five records as text:

```text
CI-ID,CI-NAME,CI-BALANCE
47057,JOSEPH TAY,22472
34433,CHARLES MA,19293
56459,WILLIAM LE,7798
23089,RICHARD BR,4096
75767,MICHAEL WI,72059
```

`jobflow-testdata/README.md` lists each file with its record length, record count, key, the record and program it came from and where it goes: the dataset to upload it as, and the job to run after when a job of the checkout loads the dataset from a flat file with `REPRO`. It then lists the fields made to agree across files, each with the MOVE that says they should, what was left out and why, and the FTP commands to upload. `--rows N` (`-n N`) sets the records per file (default `100`), `--seed N` gives other values (the same seed writes the same files), `--mask` masks non-key PII fields (SSN, card numbers, emails, DOB, names, keyed by `--seed` or `LUCILLE_MASK_KEY`), `--encoding ascii` writes records as a GnuCOBOL-compiled program reads them (accepted by `lu mock screens` on a `TESTDATA` line), and `--format json` prints the report as data. Without `--out` the files go to `./.lucille/testdata`; the database is found as `lu docs` finds it. A folder holding a `README.md` this command did not write is left alone.

Letters, digits, spaces and the common punctuation are the same bytes under every EBCDIC code page; the output and the README name any file holding a character that is not (`!`, `[`, `]`, `^`, `|`, `@`, `#`, `$` and others), which is right for 037 and to be checked on a system using another. The values fit each field's PICTURE, USAGE and level 88 values and nothing more: a program may still reject a record on a rule of its own. Not generated, and named in the output: a file whose record is mostly one opaque field (including a single block redefined elsewhere) and variable-length records. A record with an inline `REDEFINES` overlay is generated through one overlay, with a note naming it. Fields are matched across files where a program moves a field into another file's key, passes a key to a called program, or uses it as an `EXEC CICS` `RIDFLD` bound to a dataset in a CSD; files only CICS programs read are not generated. The files have not been loaded on z/OS by Lucille. [The use case](../use-cases/test-data.md) shows a whole application. Delete `jobflow.db` and `jobflow-testdata` afterwards.

## `lu bench`

Runs a read-only, offline self-benchmark on a mainframe checkout: measures cold and incremental scan speed, memory footprint, query and map latency, parse coverage by language and encoding, reference resolution, and top missing dependencies (`--redact` strips paths, member names, and diagnostic samples for safe sharing).

```bash
lu bench examples/mock/oraclemix/src --quick --no-progress --jobs 1
```

**Output:**

```text
lu bench -- examples/mock/oraclemix/src
Generated: 2026-11-26T19:56:00+00:00 | Mode: quick | lucille 1.0.0 | Python 3.14.7 | Windows AMD64 (16 CPU, jobs=1)

Cold scan:
  wall=827.9 ms, files=31 (37.4 files/s), lines=1,287 (1,554 lines/s), size=46.1 KB
  phases: discover=18.6 ms, read=12.7 ms, extract=671.1 ms, resolve=0.6 ms, write=123.2 ms
  db=236.0 KB, peak_rss=55.8 MB (process)

Incremental probes:
  noop            240.2 ms  reused=31, extracted=0, deleted=0
  single_program  164.3 ms  reused=30, extracted=1, deleted=0 [ACCTUPD.cbl]
  hot_copybook    269.0 ms  reused=23, extracted=8, deleted=0 [CUSTREC.cpy]

Query & map probes:
  entry_points        2.8 ms  12 entry point(s)
  call_tree           0.1 ms  VSAMJOB (batch_job): 37 node(s)

Inventory & parse health (31 files, 1,287 lines, extensionless=0, encodings: utf-8=31):
  cobol    files=24    lines=1212     ok=24    partial=0    error=0    clean=100.0%
  jcl      files=6     lines=65       ok=6     partial=0    error=0    clean=100.0%
  defs     files=1     lines=10       ok=1     partial=0    error=0    clean=100.0%

Resolution (100.0% resolved vs unresolved; ambiguous=0, ties=0):
  resolved=28, system=17, external=86, internal=40

Estate snapshot: entry_points=12 (batch_job=6, cics_program=2, ims_transaction=1, mq_listener=1, program_entry=2), business_rules=10, unreached_programs=0
  shared copybook: CUSTREC (CUSTREC.cpy) -> 7 file(s)
...
```

## `lu mcp`

Starts the MCP server (the COBOL questions and the mock runners) so an AI assistant can call lucille as tools. It speaks JSON-RPC on stdin/stdout.

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"demo","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | lu mcp --root tests/cobol/samples/lineage --no-mock --no-warm-up
```

**Output:**

```json
{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-06-18","capabilities":{"experimental":{},"prompts":{"listChanged":false},"resources":{"subscribe":false,"listChanged":false},"tools":{"listCha ...
{"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"codebase_overview","description":"The whole workspace on one page: programs (COBOL, PL/I, assembler)\nand health grades, call graph, missing program ...
```

