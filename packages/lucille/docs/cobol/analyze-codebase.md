# `lu cobol analyze`: a folder of programs

Analyzers that search across the programs in a folder. They take `--root` (default: the current folder) and keep a cache on disk; `--no-disk-cache` turns the cache off.

[Back to the COBOL index](README.md) · [All commands](../README.md)

## `lu cobol analyze slice`

> Retired name: use `lu cobol analyze where-from FIELD FILE --statements`. `lu cobol analyze slice` still runs, but no help lists it.

Shows only the statements that affect one variable (a program slice).

```bash
lu cobol analyze slice tests/cobol/samples/lineage/WRITER.cbl WS-FEE --root tests/cobol/samples/lineage --no-disk-cache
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

## `lu cobol analyze brief`

Gives a one-page summary of a program: size, entry points, files, calls.

```bash
lu cobol analyze brief tests/cobol/samples/lineage/WRITER.cbl --root tests/cobol/samples/lineage --no-disk-cache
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

## `lu cobol analyze callers-of`

Finds every program in a folder that calls a given program.

```bash
lu cobol analyze callers-of SUBPGM --root tests/cobol/samples/lineage --no-disk-cache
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

## `lu cobol analyze where-from`

Finds where a field's value comes from, across the programs of a folder.

```bash
lu cobol analyze where-from WS-FEE --root tests/cobol/samples/lineage --no-disk-cache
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

## `lu cobol analyze find-statements`

Searches a folder for statements by verb (for example every `MOVE`).

```bash
lu cobol analyze find-statements --verb MOVE --root tests/cobol/samples/lineage --no-disk-cache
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

## `lu cobol analyze change-scope`

Lists what is affected if you change a field: programs, paragraphs and jobs.

```bash
lu cobol analyze change-scope WS-FEE --root tests/cobol/samples/lineage --no-disk-cache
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

With `--to PIC` it answers "what breaks if this field gets that size", before any edit. The summary comes first: the programs to change, the programs to recompile, the records and files that change size, the jobs to rerun and the `.cut` test suites to rerun. The copybook folders, the job folders and the PROC library under `--root` are found without a flag.

```bash
lu cobol analyze change-scope WS-FEE --to '9(7)V99' --root tests/cobol/samples/lineage --no-disk-cache
```

**Output:**

```text
WS-FEE -> PIC 9(7)V99
  WS-FEE  PIC 9(5)V99 (7 bytes) -> PIC 9(7)V99 (9 bytes) in 2 programs
Summary:
  programs to change (2): SUBPGM, WRITER
  programs to recompile (3): READER, SUBPGM, WRITER
  record WS-FEE: 7 -> 9 bytes in 2 program(s)
  jobs to rerun (1): FEEJOB
  tests to rerun: none
ERROR   truncation   SUBPGM:LK-FEE (line 11)
        the value reaches a field holding 5 integer + 2 decimal digits; the new PICTURE carries 7 integer + 2 decimal digits: loses high-order digits
ERROR   truncation   WRITER:OUT-REC.OUT-FEE (line 38)
        the value reaches a field holding 5 integer + 2 decimal digits; the new PICTURE carries 7 integer + 2 decimal digits: loses high-order digits
...
INFO    same-layout  WS-FEE  in 2 programs: READER, WRITER
        declares the same field with PIC 9(5)V99 (the same copybook, or a copy of it): change it there too, or the programs disagree about the record
```

## `lu cobol analyze dataset-users`

Finds the programs (and jobs) that use a dataset.

```bash
lu cobol analyze dataset-users PROD.ACCT.MASTER --root tests/cobol/samples/lineage --no-disk-cache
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

## `lu cobol analyze jobs-running`

Finds the JCL jobs that run a given program.

```bash
lu cobol analyze jobs-running WRITER --root tests/cobol/samples/lineage --no-disk-cache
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

## `lu cobol analyze codebase-graph`

Builds the `CALL` graph and the copybook dependency graph for a whole source tree.

```bash
lu cobol analyze codebase-graph tests/cobol/samples/lineage
```

**Output:**

```json
{
  "programs": [
    {
      "program_id": "MISC",
      "path": "tests/cobol/samples/lineage/MISC.cbl",
      "calls": [
        "SUBA"
      ],
      "copies": [],
      "parse_failed": false,
      "transitive_copies": []
    },
    {
      "program_id": "READER",
      "path": "tests/cobol/samples/lineage/READER.cbl",
      "calls": [],
      "copies": [],
      "parse_failed": false,
      "transitive_copies": []
    },
    {
      "program_id": "SUBPGM",
      "path": "tests/cobol/samples/lineage/SUBPGM.cbl",
      "calls": [],
      "copies": [],
      "parse_failed": false,
      "transitive_copies": []
    },
    {
...
```

## `lu cobol analyze copybook-impact`

Lists the programs that include a copybook, directly or through other copybooks.

```bash
lu cobol analyze copybook-impact CUSTREC examples/mock/custprog --copybook-path examples/mock/custprog/copybooks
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
  "fields": [
    "CUST-ID",
    "CUST-NAME",
    "CUSTREC"
  ],
  "unresolved": [],
  "caveats": [],
  "paths": [
    "examples/mock/custprog/copybooks/CUSTREC.CPY"
  ],
  "summary": {
    "direct_count": 1,
    "transitive_count": 0,
    "program_count": 1,
    "field_count": 3,
    "unresolved_count": 0
  }
}
```

## `lu cobol analyze unused`

Finds copybooks no program `COPY`s and programs that nothing calls and no JCL step runs.

```bash
lu cobol analyze unused tests/cobol/samples/lineage --jcl examples/jcl/lineage
```

**Output:**

```json
{
  "unused_copybooks": [],
  "uncalled_programs": [
    {
      "program_id": "MISC",
      "path": "tests/cobol/samples/lineage/MISC.cbl"
    }
  ],
  "jcl_entry_points": [
    {
      "program_id": "READER",
      "path": "tests/cobol/samples/lineage/READER.cbl",
      "run_by": [
        "examples/jcl/lineage/FEEJOB.jcl: FEEJOB.STEP030"
      ]
    },
    {
      "program_id": "WRITER",
      "path": "tests/cobol/samples/lineage/WRITER.cbl",
      "run_by": [
        "examples/jcl/lineage/FEEJOB.jcl: FEEJOB.STEP010"
      ]
    }
  ],
  "summary": {
    "programs": 4,
...
```

## `lu cobol analyze field-impact`

> Retired name: use `lu cobol analyze reach --all-paths`. `lu cobol analyze field-impact` still runs, but no help lists it.

Follows a field across programs, tables and datasets and lists everything its value reaches (or comes from, with `--direction backward`).

```bash
lu cobol analyze field-impact WS-FEE tests/cobol/samples/lineage --jcl examples/jcl/lineage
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
  "datasets": [
    "FEEJOB/&&FEES",
    "PROD.FEE.SUMMARY"
  ],
  "hits": [
    {
      "program": null,
      "field": "FEEJOB/&&FEES@19+7",
      "node_kind": "dataset",
      "derived": false,
      "confidence": "exact",
      "path": [
        {
          "program": "WRITER",
          "node": "OUT-REC.OUT-FEE",
          "kind": "move",
          "line": 38,
          "statement": "MOVE",
          "confidence": "exact"
        },
        {
          "program": "WRITER",
          "node": "file:OUTFILE@19+7",
          "kind": "write",
          "line": 39,
          "statement": "WRITE",
          "confidence": "exact"
        },
...
```

## `lu cobol analyze reach`

Shows which output fields a change to one field would change, following statement order and joining job steps through datasets.

```bash
lu cobol analyze reach IN-AMT tests/cobol/samples/lineage --jcl examples/jcl/lineage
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

