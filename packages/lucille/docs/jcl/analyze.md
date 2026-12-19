# `lu jcl analyze`

Analyzers for a job (or, for `lineage`, a folder of jobs). The sample job is [`FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl).

[Back to the JCL index](README.md) · [All commands](../README.md)

## `lu jcl analyze`

Runs the analyzers on one job and prints a combined summary.

```bash
lu jcl analyze examples/jcl/lineage/FEEJOB.jcl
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

## `lu jcl analyze steps`

Lists the steps of a job with the program each one runs.

```bash
lu jcl analyze steps examples/jcl/lineage/FEEJOB.jcl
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

## `lu jcl analyze procs`

Lists the procedures (`PROC`) defined inline in a job (and external PROCs when `--proc-path` is given, or available library PROCs with `--list-available`).

```bash
lu jcl analyze procs tests/cobol/samples/jcl/payproc.jcl
```

**Input:** [`tests/cobol/samples/jcl/payproc.jcl`](../../tests/cobol/samples/jcl/payproc.jcl), lines 5-16:

```jcl
//PAYPROC  PROC HLQ=TEST.PAY,MEMBER=DEFAULT,SOUT=*
//EXTRACT  EXEC PGM=PAYEXTR,PARM='&MEMBER'
//PAYMAST  DD DSN=&HLQ..MASTER,DISP=SHR
//PAYEXT   DD DSN=&&PAYWORK,DISP=(NEW,PASS),
//            UNIT=SYSDA,SPACE=(CYL,(5,5)),
//            DCB=(RECFM=FB,LRECL=120,BLKSIZE=12000)
//SYSPRINT DD SYSOUT=&SOUT
//REPORT   EXEC PGM=PAYRPT
//PAYEXT   DD DSN=&&PAYWORK,DISP=(OLD,DELETE)
//PAYRPT   DD SYSOUT=&SOUT
//SYSPRINT DD SYSOUT=&SOUT
//         PEND
```

**Output:**

```text
PROC: PAYPROC  [inline]
  HLQ=TEST.PAY
  MEMBER=DEFAULT
  SOUT=*
  Steps: 2
    EXTRACT  PGM=PAYEXTR
      PAYMAST      &HLQ..MASTER  DISP=SHR
      PAYEXT       &&PAYWORK  DISP=(NEW,PASS)
      SYSPRINT     SYSOUT=&SOUT
    REPORT  PGM=PAYRPT
      PAYEXT       &&PAYWORK  DISP=(OLD,DELETE)
      PAYRPT       SYSOUT=&SOUT
      SYSPRINT     SYSOUT=&SOUT
```

## `lu jcl analyze detect`

Detects whether a file is a JCL job (`JCL`), a procedure (`PROC`), or neither (`UNKNOWN`).

```bash
lu jcl analyze detect examples/jcl/lineage/FEEJOB.jcl
```

**Output:**

```text
JCL
```

## `lu jcl analyze metrics`

Counts the parts of a job: steps, DD statements, utilities and so on.

```bash
lu jcl analyze metrics examples/jcl/lineage/FEEJOB.jcl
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

## `lu jcl analyze datasets`

Lists the datasets a job reads and writes, with the disposition of each.

```bash
lu jcl analyze datasets examples/jcl/lineage/FEEJOB.jcl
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

## `lu jcl analyze sql`

Finds SQL statements run by the job (for example by `DSNTEP2` or `IKJEFT01`).

```bash
lu jcl analyze sql examples/mock/oraclemix/src/DB2JOB.jcl
```

**Input:** [`examples/mock/oraclemix/src/DB2JOB.jcl`](../../examples/mock/oraclemix/src/DB2JOB.jcl), lines 1-10:

```jcl
//DB2JOB   JOB (ACCT),'DB2 REPORT',CLASS=A,MSGCLASS=X
//RUNRPT   EXEC PGM=IKJEFT01,DYNAMNBR=20
//STEPLIB  DD DSN=DSN.SDSNLOAD,DISP=SHR
//RPTOUT   DD SYSOUT=*
//SYSTSPRT DD SYSOUT=*
//SYSTSIN  DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(DB2RPT) PLAN(DB2RPTP) LIB('PROD.LOADLIB')
  END
/*
```

**Output:**

```text
  RUNRPT       PGM=IKJEFT01 [DB2 program]
```

## `lu jcl analyze utilities`

Lists the IBM utilities a job runs (`SORT`, `IEBGENER`, `IDCAMS` ...) and their control cards.

```bash
lu jcl analyze utilities examples/jcl/lineage/FEEJOB.jcl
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

## `lu jcl analyze paths`

Shows the return-code paths through a job (`COND`, `IF`/`THEN`) and reports steps that can never run.

```bash
lu jcl analyze paths tests/jcl/fixtures/sample_jcl/conditional_if_then_else.jcl
```

**Input:** [`tests/jcl/fixtures/sample_jcl/conditional_if_then_else.jcl`](../../tests/jcl/fixtures/sample_jcl/conditional_if_then_else.jcl), lines 5-19:

```jcl
//  SET VAR1=10
//  SET VAR2=20
//  SET ENV='TEST'
...
//  IF &VAR1 > &VAR2 THEN
//    SET BIGGER='VAR1'
//  ELSE
//    SET BIGGER='VAR2'
//  ENDIF
```

**Output:**

```text
Contradictory conditions:
  10 > 20  vs  never true over RC domain
  10 < 10  vs  never true over RC domain
  10 > 25  vs  never true over RC domain
  10 > 50  vs  never true over RC domain
Not analysed:
  TEST = 'TEST'  (not analysed: the condition is not a relational expression the parser understands)
...
```

## `lu jcl analyze lineage`

Reads a folder of jobs, follows the datasets one job passes to the next, and prints the run order.

```bash
lu jcl analyze lineage examples/jcl/lineage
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
Jobs: 3  (directory examples/jcl/lineage)
  AACONS.jcl: AACONS
  FEEJOB.jcl: FEEJOB
  ZZPROD.jcl: ZZPROD

Run order: FEEJOB.jcl -> ZZPROD.jcl -> AACONS.jcl

Dependencies:
  ZZPROD.jcl -> AACONS.jcl: PROD.ZZ.OUT

External inputs (read, written by no job):
  PROD.ACCT.MASTER
  PROD.TRAN.DAILY

Note: A step counts as writing a dataset from its DISP (NEW, MOD) or an IDCAMS command. A program that opens a DISP=SHR or OLD dataset for output is listed as reading it: `lu cobol analyze dataset-users DSN` reads the programs too.
```

## `lu jcl analyze programs`

Maps each step to the program it runs and to its DD statements.

```bash
lu jcl analyze programs examples/jcl/lineage/FEEJOB.jcl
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

