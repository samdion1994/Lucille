# `lucille cobol analyze`: a folder of programs

Analyzers that search across the programs in a folder. They take `--root` (default: the current folder) and keep a cache on disk; `--no-disk-cache` turns the cache off.

[Back to the COBOL index](README.md) · [All commands](../README.md)

## `lucille cobol analyze slice`

Shows only the statements that affect one variable (a program slice).

```bash
lucille cobol analyze slice tests/cobol/samples/lineage/WRITER.cbl WS-FEE --root tests/cobol/samples/lineage --no-disk-cache
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 31-38:

```cobol
           IF WS-AMT > 100
               COMPUTE WS-FEE = WS-AMT * WS-RATE
           END-IF
           ADD WS-AMT TO WS-TOTAL
           MOVE CORRESPONDING WS-REC TO OUT-REC
           MOVE WS-ACCT TO OUT-ACCT
           MOVE WS-AMT TO OUT-AMT
           MOVE WS-FEE TO OUT-FEE
```

**Output:**

```text
slice WS-FEE (backward) -- WRITER (WRITER.cbl)
==============================================
field: WS-FEE
matched: WS-FEE
direction: backward
found: yes
statement_count: 4
by_role:
  data: 3
  control: 1
fields: IN-REC.IN-AMT, WS-RATE, WS-REC.WS-AMT
ports: call:SUBPGM#1@10+9, call:SUBPGM#2@0+7, file:INFILE@10+9
aliases_not_followed: WS-ALT -> WS-REC.WS-AMT (redefines)
statements:
  MAIN-PARA:
    WRITER.cbl:30  [data]  READ IN-FILE INTO WS-REC
        IN-REC.IN-AMT -> WS-REC.WS-AMT
        file:INFILE@10+9 -> IN-REC.IN-AMT
    WRITER.cbl:31  [control]  IF WS-AMT > 100
    WRITER.cbl:32  [data]  COMPUTE WS-FEE = WS-AMT * WS-RATE
        WS-RATE -> WS-FEE
        WS-REC.WS-AMT -> WS-FEE
    WRITER.cbl:40  [data]  CALL 'SUBPGM' USING WS-REC WS-FEE
        call:SUBPGM#1@10+9 -> WS-REC.WS-AMT
...
```

## `lucille cobol analyze brief`

Gives a one-page summary of a program: size, entry points, files, calls.

```bash
lucille cobol analyze brief tests/cobol/samples/lineage/WRITER.cbl --root tests/cobol/samples/lineage --no-disk-cache
```

**Output:**

```text
brief -- WRITER (WRITER.cbl)
============================
program_id: WRITER
size:
  sections: 0
  paragraphs: 1
  statements: 15
entry_points: MAIN-PARA
perform_cycles: 0
interface_notes:
  - no PROCEDURE DIVISION USING clause and no ENTRY statement: this program declares no calling interface, so a CALL ...
files:
  - IN-FILE
    access: -R--
    open_modes: INPUT
    records: IN-REC
  - OUT-FILE
    access: C---
    open_modes: OUTPUT
    records: OUT-REC
sql_tables:
  - ACCOUNT
    access: --U-
access_legend: C=create R=read U=update D=delete
calls:
  - SUBPGM
    via: CALL
    dynamic: no
...
```

## `lucille cobol analyze callers-of`

Finds every program in a folder that calls a given program.

```bash
lucille cobol analyze callers-of SUBPGM --root tests/cobol/samples/lineage --no-disk-cache
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), line 40:

```cobol
           CALL 'SUBPGM' USING WS-REC WS-FEE
```

**Output:**

```text
callers-of SUBPGM
=================
name: SUBPGM
found: yes
kind: program
scope: workspace
declared_in:
  - file: SUBPGM.cbl
caller_count: 1
calling_programs: WRITER
callers:
  - WRITER.cbl:40  WRITER
    via: CALL
    from: MAIN-PARA
    call_type: CALL literal: static, unless compiled with the DYNAM option
    runs_as: batch
...
```

## `lucille cobol analyze where-from`

Finds where a field's value comes from, across the programs of a folder.

```bash
lucille cobol analyze where-from WS-FEE --root tests/cobol/samples/lineage --no-disk-cache
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 31-38:

```cobol
           IF WS-AMT > 100
               COMPUTE WS-FEE = WS-AMT * WS-RATE
           END-IF
           ADD WS-AMT TO WS-TOTAL
           MOVE CORRESPONDING WS-REC TO OUT-REC
           MOVE WS-ACCT TO OUT-ACCT
           MOVE WS-AMT TO OUT-AMT
           MOVE WS-FEE TO OUT-FEE
```

**Output:**

```text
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
...
```

## `lucille cobol analyze find-statements`

Searches a folder for statements by verb (for example every `MOVE`).

```bash
lucille cobol analyze find-statements --verb MOVE --root tests/cobol/samples/lineage --no-disk-cache
```

**Output:**

```text
find-statements
===============
scope: workspace
filters:
  verb: MOVE
match_count: 10
by_verb:
  MOVE: 10
file_count: 4
by_file:
  WRITER.cbl: 4
  MISC.cbl: 3
  READER.cbl: 2
  SUBPGM.cbl: 1
statements:
  - MISC.cbl:32  MOVE CORRESPONDING WS-A TO WS-B
    program: MISC
    verb: MOVE
...
```

## `lucille cobol analyze change-scope`

Lists what is affected if you change a field: programs, paragraphs and jobs.

```bash
lucille cobol analyze change-scope WS-FEE --root tests/cobol/samples/lineage --no-disk-cache
```

**Output:**

```text
change-scope WS-FEE
===================
field: WS-FEE
found: yes
reference_count: 6
references:
  READER.cbl: 28, 31, 35
  WRITER.cbl: 32, 38, 40
records: WS-FEE
record_detail:
  - record: WS-FEE
    programs: READER, WRITER
recompile: READER, WRITER
declared_in: READER.cbl, WRITER.cbl
note: references: every line naming the field in a statement or in another data item's clause (declarations, comments...

Caveats (what could not be checked):
  - [ambiguous-name] WS-FEE is declared in 2 files (READER.cbl, WRITER.cbl) -- the answer covers
    every one of them; pass copybook to keep one member's declaration
```

## `lucille cobol analyze dataset-users`

Finds the programs (and jobs) that use a dataset.

```bash
lucille cobol analyze dataset-users PROD.ACCT.MASTER --root tests/cobol/samples/lineage --no-disk-cache
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), line 14:

```jcl
//MASTER   DD  DSN=PROD.ACCT.MASTER,DISP=SHR
```

**Output:**

```text
dataset-users PROD.ACCT.MASTER
==============================
dataset: PROD.ACCT.MASTER
use_count: 1
by_access:
  read: READER
jobs: FEEJOB
jobs_by_effect:
  change_it:
    count: 0
  only_read_it:
    count: 1
    jobs: FEEJOB
uses:
  - FEEJOB.jcl:14  FEEJOB
    dataset: PROD.ACCT.MASTER
    file: FEEJOB.jcl
    step: STEP030
...
```

## `lucille cobol analyze jobs-running`

Finds the JCL jobs that run a given program.

```bash
lucille cobol analyze jobs-running WRITER --root tests/cobol/samples/lineage --no-disk-cache
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), lines 1-2:

```jcl
//FEEJOB   JOB (ACCT),'FEE RUN',CLASS=A
//STEP010  EXEC PGM=WRITER
```

**Output:**

```text
jobs-running WRITER
===================
program: WRITER
jcl_files: 1
step_count: 1
steps:
  - FEEJOB.jcl:2  STEP010
    file: FEEJOB.jcl
    job: FEEJOB
    program: WRITER
    dds:
      - FEEJOB.jcl:3
        ddname: INFILE
        kind: dataset
...
```

## `lucille cobol analyze codebase-graph`

Builds the `CALL` graph and the copybook dependency graph for a whole source tree.

```bash
lucille cobol analyze codebase-graph tests/cobol/samples/lineage
```

**Output:**

```json
{
  "programs": [
    {
      "program_id": "MISC",
      "path": "tests\\cobol\\samples\\lineage\\MISC.cbl",
      "calls": [
        "SUBA"
      ],
      "copies": [],
      "parse_failed": false
    },
    {
      "program_id": "READER",
      "path": "tests\\cobol\\samples\\lineage\\READER.cbl",
      "calls": [],
      "copies": [],
      "parse_failed": false
    },
    {
      "program_id": "SUBPGM",
      "path": "tests\\cobol\\samples\\lineage\\SUBPGM.cbl",
      "calls": [],
      "copies": [],
      "parse_failed": false
    },
    {
...
```

## `lucille cobol analyze copybook-impact`

Lists the programs that include a copybook, directly or through other copybooks.

```bash
lucille cobol analyze copybook-impact CUSTREC examples/mock/custprog
```

**Output:**

```json
{
  "member": "CUSTREC",
  "direct_programs": [
    "CUSTPROG"
  ],
  "transitive_programs": [],
  "chains": [],
  "fields": [],
  "unresolved": [
    "member CUSTREC was not resolved to a file, so the data items it contributes are unknown"
  ],
  "caveats": [
    "member CUSTREC was not resolved to a file, so the data items it contributes are unknown"
  ],
  "paths": [],
  "summary": {
...
```

## `lucille cobol analyze unused`

Finds copybooks no program `COPY`s and programs that nothing calls and no JCL step runs.

```bash
lucille cobol analyze unused tests/cobol/samples/lineage --jcl examples/jcl/lineage
```

**Output:**

```json
{
  "unused_copybooks": [],
  "uncalled_programs": [
    {
      "program_id": "MISC",
      "path": "tests\\cobol\\samples\\lineage\\MISC.cbl"
    }
  ],
  "jcl_entry_points": [
    {
      "program_id": "READER",
      "path": "tests\\cobol\\samples\\lineage\\READER.cbl",
      "run_by": [
        "examples/jcl/lineage\\FEEJOB.jcl: FEEJOB.STEP030"
      ]
    },
    {
      "program_id": "WRITER",
      "path": "tests\\cobol\\samples\\lineage\\WRITER.cbl",
      "run_by": [
        "examples/jcl/lineage\\FEEJOB.jcl: FEEJOB.STEP010"
      ]
    }
  ],
  "summary": {
    "programs": 4,
...
```

## `lucille cobol analyze field-impact`

Follows a field across programs, tables and datasets and lists everything its value reaches (or comes from, with `--direction backward`).

```bash
lucille cobol analyze field-impact WS-FEE tests/cobol/samples/lineage
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 31-38:

```cobol
           IF WS-AMT > 100
               COMPUTE WS-FEE = WS-AMT * WS-RATE
           END-IF
           ADD WS-AMT TO WS-TOTAL
           MOVE CORRESPONDING WS-REC TO OUT-REC
           MOVE WS-ACCT TO OUT-ACCT
           MOVE WS-AMT TO OUT-AMT
           MOVE WS-FEE TO OUT-FEE
```

**Output:**

```json
{
  "start": [
    "WS-FEE"
  ],
  "direction": "forward",
  "depth": null,
  "programs": [
    "READER",
    "SUBPGM",
    "WRITER"
  ],
  "tables": [],
  "datasets": [],
  "hits": [
    {
      "program": "READER",
      "field": "console:SYSOUT@0+7",
      "node_kind": "port",
      "derived": false,
      "confidence": "exact",
      "path": [
        {
          "program": "READER",
          "node": "console:SYSOUT@0+7",
          "kind": "display",
          "line": 35,
...
```

## `lucille cobol analyze reach`

Shows which output fields a change to one field would change, following statement order and joining job steps through datasets.

```bash
lucille cobol analyze reach IN-AMT tests/cobol/samples/lineage --jcl examples/jcl/lineage
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), line 13:

```cobol
           05  IN-AMT     PIC 9(7)V99.
```

**Output:**

```json
{
  "start": "IN-AMT",
  "program": null,
  "start_found": true,
  "runs": [
    {
      "program": "WRITER",
      "job": null,
      "step": null,
      "entry": "IN-AMT",
      "writes": [
        {
          "line": 39,
          "verb": "WRITE",
          "record": "OUT-REC",
          "file": "OUT-FILE",
          "dd": "OUTFILE",
          "fields": [
            {
              "name": "OUT-AMT",
              "qualified_name": "OUT-REC.OUT-AMT",
              "offset": 10,
              "length": 9
            },
            {
              "name": "OUT-FEE",
...
```

