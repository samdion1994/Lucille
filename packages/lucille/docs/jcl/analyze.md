# `lucille jcl analyze`

Analyzers for a job (or, for `lineage`, a folder of jobs). The sample job is [`FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl).

[Back to the JCL index](README.md) · [All commands](../README.md)

## `lucille jcl analyze`

Runs the analyzers on one job and prints a combined summary.

```bash
lucille jcl analyze examples/jcl/lineage/FEEJOB.jcl
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), lines 1-4:

```jcl
//FEEJOB   JOB (ACCT),'FEE RUN',CLASS=A
//STEP010  EXEC PGM=WRITER
//INFILE   DD  DSN=PROD.TRAN.DAILY(0),DISP=SHR
//OUTFILE  DD  DSN=&&FEES,DISP=(NEW,PASS)
```

**Output:**

```text
Job:    FEEJOB
Acct:   ACCT
Params: FEE RUN, CLASS=A
Steps:  3

  STEP010  PGM=WRITER           DDs: 2
  STEP020  PGM=SORT             DDs: 3
  STEP030  PGM=READER           DDs: 2
```

## `lucille jcl analyze steps`

Lists the steps of a job with the program each one runs.

```bash
lucille jcl analyze steps examples/jcl/lineage/FEEJOB.jcl
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), line 2:

```jcl
//STEP010  EXEC PGM=WRITER
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), line 5:

```jcl
//STEP020  EXEC PGM=SORT
```

**Output:**

```text
  STEP010  PGM=WRITER           DDs: 2
  STEP020  PGM=SORT             DDs: 3
  STEP030  PGM=READER           DDs: 2
```

## `lucille jcl analyze procs`

Lists the procedures (`PROC`) defined inline in a job.

```bash
lucille jcl analyze procs examples/jcl/lineage/FEEJOB.jcl
```

**Output:**

```text
(no inline procedures)
```

## `lucille jcl analyze detect`

Tells whether a file is JCL (it prints the detected language).

```bash
lucille jcl analyze detect examples/jcl/lineage/FEEJOB.jcl
```

**Output:**

```text
JCL
```

## `lucille jcl analyze metrics`

Counts the parts of a job: steps, DD statements, utilities and so on.

```bash
lucille jcl analyze metrics examples/jcl/lineage/FEEJOB.jcl
```

**Output:**

```text
  job_name                  FEEJOB
  step_count                3
  exec_step_count           3
  dd_count                  7
  proc_count                0
  conditional_count         0
  conditional_depth         0
  conditional_branch_count  0
  symbol_count              0
  dataset_fanin             4
  dataset_fanout            2
  unique_datasets           4
  include_count             0
  jcllib_count              0
  output_statement_count    0
  cyclomatic_score          1
```

## `lucille jcl analyze datasets`

Lists the datasets a job reads and writes, with the disposition of each.

```bash
lucille jcl analyze datasets examples/jcl/lineage/FEEJOB.jcl
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), lines 3-4:

```jcl
//INFILE   DD  DSN=PROD.TRAN.DAILY(0),DISP=SHR
//OUTFILE  DD  DSN=&&FEES,DISP=(NEW,PASS)
```

**Output:**

```text
&&FEES
  ALLOCATE     STEP010    line    4  (dd=OUTFILE  status=NEW, normal=PASS)
  OPEN_EXCLUSIVE STEP020    line    6  (dd=SORTIN  status=OLD, normal=PASS)

PROD.ACCT.MASTER
  OPEN_SHARED  STEP030    line   14  (dd=MASTER  status=SHR)

PROD.FEE.SUMMARY(+1)
  ALLOCATE     STEP020    line    7  (dd=SORTOUT  status=NEW, normal=CATLG)
  OPEN_SHARED  STEP030    line   13  (dd=FEEIN  status=SHR)

PROD.TRAN.DAILY(0)
  OPEN_SHARED  STEP010    line    3  (dd=INFILE  status=SHR)
```

## `lucille jcl analyze sql`

Finds SQL statements run by the job (for example by `DSNTEP2` or `IKJEFT01`).

```bash
lucille jcl analyze sql examples/jcl/lineage/FEEJOB.jcl
```

**Output:**

```text
(no SQL detected)
```

## `lucille jcl analyze utilities`

Lists the IBM utilities a job runs (`SORT`, `IEBGENER`, `IDCAMS` ...) and their control cards.

```bash
lucille jcl analyze utilities examples/jcl/lineage/FEEJOB.jcl
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), lines 5-11:

```jcl
//STEP020  EXEC PGM=SORT
//SORTIN   DD  DSN=&&FEES,DISP=(OLD,PASS)
//SORTOUT  DD  DSN=PROD.FEE.SUMMARY(+1),DISP=(NEW,CATLG)
//SYSIN    DD  *
  SORT FIELDS=(1,10,CH,A)
  SUM FIELDS=(20,7,ZD)
/*
```

**Output:**

```text
  STEP020      PGM=SORT
    SORT: sort/merge with 2 control clauses
    note: SORT FIELDS
    note: input: &&FEES
    note: output: PROD.FEE.SUMMARY(+1)
```

## `lucille jcl analyze paths`

Shows the return-code paths through a job (`COND`, `IF`/`THEN`) and reports steps that can never run.

```bash
lucille jcl analyze paths examples/jcl/lineage/FEEJOB.jcl
```

**Output:**

```text
(no feasibility issues found)
```

## `lucille jcl analyze lineage`

Reads a folder of jobs, follows the datasets one job passes to the next, and prints the run order.

```bash
lucille jcl analyze examples/jcl/lineage
```

**Input:** [`examples/jcl/lineage/ZZPROD.jcl`](../../examples/jcl/lineage/ZZPROD.jcl), line 3:

```jcl
//OUT      DD  DSN=PROD.ZZ.OUT,DISP=(NEW,CATLG)
```

**Input:** [`examples/jcl/lineage/AACONS.jcl`](../../examples/jcl/lineage/AACONS.jcl), line 3:

```jcl
//IN       DD  DSN=PROD.ZZ.OUT,DISP=SHR
```

**Output:**

```text
Jobs: 3  (directory examples\jcl\lineage)
  AACONS.jcl: AACONS
  FEEJOB.jcl: FEEJOB
  ZZPROD.jcl: ZZPROD

Run order: FEEJOB.jcl -> ZZPROD.jcl -> AACONS.jcl

Dependencies:
  ZZPROD.jcl -> AACONS.jcl: PROD.ZZ.OUT

External inputs (read, written by no job):
  PROD.ACCT.MASTER
  PROD.TRAN.DAILY
```

## `lucille jcl analyze programs`

Maps each step to the program it runs and to its DD statements.

```bash
lucille jcl analyze programs examples/jcl/lineage/FEEJOB.jcl
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), line 2:

```jcl
//STEP010  EXEC PGM=WRITER
```

**Output:**

```json
{
  "source_file": "examples/jcl/lineage/FEEJOB.jcl",
  "filename": "examples/jcl/lineage/FEEJOB.jcl",
  "jobs": [
    {
      "name": "FEEJOB",
      "parameters": [
        {
          "keyword": "",
          "value": "(ACCT)",
          "subparameters": {},
          "positional": [
            "ACCT"
          ]
...
```

