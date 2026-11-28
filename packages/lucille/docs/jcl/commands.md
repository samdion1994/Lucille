# JCL commands

Every `lu jcl` command. The sample job is [`FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl).

[Back to the JCL index](README.md) · [All commands](../README.md)

## `lu jcl`

Shows the verbs of `lu jcl`. Every verb has its own `--help`.

```bash
lu jcl --help
```

**Output:**

```text
usage: lu jcl <verb> [options]

JCL: parse, analyze, show, lint, check

  parse              Parse JCL to JSON (--json-schema: the schema)
  analyze            Job summary; analyze NAME runs one analysis
  analyze steps      Steps and programs
  analyze procs      PROCs used (--list-available)
  analyze detect     Detect the file type
  analyze metrics    Size and complexity metrics
  analyze datasets   Datasets read and written
  analyze sql        SQL usage
  analyze utilities  Utility steps (SORT, IDCAMS, ...)
  analyze paths      Return-code paths
  analyze lineage    Cross-job dataset lineage of a DIR
  analyze programs   Step to COBOL program and DD map
  show               One STEP, STEP.DD or DD of a job
  lint               Lint files and directories (--list-rules)
  check syntax       Validate files or a directory
  deps               Programs and PROCs the job runs

Run `lu jcl <verb> --help` for a verb's flags.
```

## `lu jcl parse`

Parses a JCL job and prints its structure (job, steps, DD statements) as JSON.

```bash
lu jcl parse examples/jcl/lineage/FEEJOB.jcl
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), lines 1-4:

```jcl
//FEEJOB   JOB (ACCT),'FEE RUN',CLASS=A
//STEP010  EXEC PGM=WRITER
//INFILE   DD  DSN=PROD.TRAN.DAILY(0),DISP=SHR
//OUTFILE  DD  DSN=&&FEES,DISP=(NEW,PASS)
```

**Output:**

```json
{
  "schema_version": "1.0",
  "name": "FEEJOB",
  "accounting_info": "ACCT",
  "parameters": {
    "_pos_1": "FEE RUN",
    "CLASS": "A"
  },
  "line_number": 1,
  "is_procedure_member": false,
  "steps": [
    {
      "type": "step",
      "name": "STEP010",
      "program": "WRITER",
      "procedure": null,
      "parameters": {},
      "dd_statements": [
        {
          "name": "INFILE",
          "dataset_name": "PROD.TRAN.DAILY(0)",
          "disposition": "SHR",
          "parameters": {
            "DSN": "PROD.TRAN.DAILY(0)",
...
```

## `lu jcl show`

> Retired name: use `lu jcl analyze`. `lu jcl show` still runs, but no help lists it.

Prints one step, one DD (`STEP.DD`) or the whole job.

```bash
lu jcl show examples/jcl/lineage/FEEJOB.jcl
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

## `lu jcl lint`

Lints a job against the JCL rules and lists the findings.

```bash
lu jcl lint examples/jcl/lineage/FEEJOB.jcl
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
examples/jcl/lineage/FEEJOB.jcl:1: INFO [JCL-LINT-004] JOB 'FEEJOB' has no TIME= parameter
examples/jcl/lineage/FEEJOB.jcl:1: INFO [JCL-LINT-005] JOB 'FEEJOB' has no REGION= parameter
examples/jcl/lineage/FEEJOB.jcl:3: INFO [JCL-LINT-001] DD 'INFILE' in step 'STEP010' uses literal HLQ in dataset 'PRO...
examples/jcl/lineage/FEEJOB.jcl:7: INFO [JCL-LINT-001] DD 'SORTOUT' in step 'STEP020' uses literal HLQ in dataset 'PR...
examples/jcl/lineage/FEEJOB.jcl:13: INFO [JCL-LINT-001] DD 'FEEIN' in step 'STEP030' uses literal HLQ in dataset 'PRO...
examples/jcl/lineage/FEEJOB.jcl:14: INFO [JCL-LINT-001] DD 'MASTER' in step 'STEP030' uses literal HLQ in dataset 'PR...
6 finding(s) in 1 of 1 file(s)
```

## `lu jcl check syntax`

> Retired name: use `lu jcl analyze FILE --validate`. `lu jcl check syntax` still runs, but no help lists it.

Checks only that the JCL is well formed, and exits non-zero when it is not.

```bash
lu jcl check syntax examples/jcl/lineage/FEEJOB.jcl
```

**Output:**

```text
OK - no errors found.
```

## `lu jcl deps`

Lists the programs and procedures a job runs. `programs` includes the programs
run inside the job's PROCs: in-stream PROCs, PROCs found on `--proc-path`, and
the bundled templates of common IBM PROCs. A PROC found nowhere is listed in
`unresolved_procedures`, since its programs are unknown. When the job cannot be
expanded at all (a circular PROC call, nesting too deep), `programs` holds only
the programs its own steps name and `warnings` says why. `warnings` also lists
what the expansion noticed, such as an undefined `&SYMBOL` in a PROC body.

A step that runs the load module an earlier step created, such as the
`//GO EXEC PGM=*.LKED.SYSLMOD` of a compile-link-go PROC, is resolved against
the earlier steps' DDs. When that DD's dataset names a member
(`&&GOSET(GO)`), the member (`GO`) is listed in `programs`.
`program_references` lists every such reference with its `step`, the
`reference` as coded, the `dataset` it names and the `program` it runs. A
reference that names no earlier DD, or a dataset without a member, has
`"program": null`, is left out of `programs` and gets a `warnings` entry.
`steps` still shows the reference as coded.

A step whose program is a launcher runs another program on its behalf, and
that program is listed in `programs` too, beside the launcher (`lu scan`
records the same programs):

- IKJEFT01, IKJEFT1A and IKJEFT1B: `RUN PROGRAM(X)` and `CALL X` in the TSO
  commands of an in-stream `SYSTSIN` or of `PARM`;
- DFSRRC00 and DFSRRC02: the program in the second field of an IMS batch
  region's `PARM` (`PARM=(BMP,MYPGM,MYPSB)`; `DLI` and `DBB` too, while a
  message region's `PARM` names none);
- BPXBATCH: `PGM X` in `PARM` or an in-stream `STDPARM` (the last part of the
  path, when it is a valid member name).

This works for a launcher step inside a PROC too. `launched_programs` lists
each find with its `step`, the `launcher`, the `program`, `via` (`RUN
PROGRAM`, `CALL`, `EXEC`, `PARM` or `PGM`) and `kind`. A REXX exec or CLIST
the TSO commands run (`%X`, `EX lib(X)`) is listed there with `"kind":
"exec"` but not in `programs`. When a TSO step reads its commands from a
dataset (`//SYSTSIN DD DSN=...`), they cannot be read: unless its `PARM` names
a program, `warnings` says its programs are unknown. `DD DUMMY`, `NULLFILE`, a
temporary `&&` dataset and empty in-stream data name no dataset and get no
warning.

```bash
lu jcl deps examples/jcl/lineage/FEEJOB.jcl
```

**Input:** [`examples/jcl/lineage/FEEJOB.jcl`](../../examples/jcl/lineage/FEEJOB.jcl), line 2:

```jcl
//STEP010  EXEC PGM=WRITER
```

**Output:**

```json
{
  "file": "examples/jcl/lineage/FEEJOB.jcl",
  "job": "FEEJOB",
  "programs": [
    "READER",
    "SORT",
    "WRITER"
  ],
  "procedures": [],
  "steps": [
    {
      "step": "STEP010",
      "program": "WRITER",
      "procedure": null
    },
    {
      "step": "STEP020",
      "program": "SORT",
      "procedure": null
    },
    {
      "step": "STEP030",
      "program": "READER",
      "procedure": null
    }
  ],
  "unresolved_procedures": [],
  "warnings": [],
  "program_references": [],
  "launched_programs": []
}
```

