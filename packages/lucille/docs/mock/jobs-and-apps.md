# Jobs and applications

Run whole JCL jobs and applications (several jobs) with mocked programs.

[Back to the COBOL unit tests (`lu mock`) index](README.md) · [All commands](../README.md)

## `lu mock job`

Runs a whole JCL job against sample data: utilities run for real, COBOL steps run with their mocks.

```bash
cd examples/mock/jobflow
lu mock job jcl/CUSTJOB.jcl --src src --data data --expected expected
```

**Output:**

```text
JOB CUSTJOB (jcl/CUSTJOB.jcl): passed
  step CLEANUP  IEFBR14   ran RC=0
  step EXTRACT  CUSTEXT   ran RC=0
  step SORTHI   SORT      ran RC=0
  step REPORT   CUSTRPT   ran RC=0
  dataset PROD.CUST.REPORT: same
```

## `lu mock app`

Describes an application as an ordered list of jobs (`app.toml`) and runs it end to end. `init` writes the file.

```bash
cd examples/mock/appflow
lu mock app init -o my-app.toml
```

**Output:**

```text
wrote my-app.toml
  2 jobs in run order, 2 datasets from outside, 2 results
  2 programs with source (2 resource mocks, 1 DB2 tables), 1 programs with no source stubbed
  1 probe files (scenario records each program also reads where an earlier stage feeds it): CUSTRPT RPTIN
next: lu mock app run --record, then lu mock app run
```

For a full walk-through on a real application, with the path each program took, see [Run a whole application and record what executed](whole-app.md).

## `lu mock datasets`

Generates the input datasets a program needs, one file per DD name, from its copybooks.

```bash
cd examples/mock/jobflow
lu mock datasets src/CUSTEXT.cbl --src src -o out
```

**Output:**

```text
wrote out/CUSTIN  1620 bytes, lu cobol scenarios, for CUSTEXT
```

