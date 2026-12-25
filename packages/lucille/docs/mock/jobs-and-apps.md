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

`run --trace DIR` also records what executed: `DIR/path.json` lists every step in the order it ran, each COBOL step writes its statement trace and its coverage under `DIR/<JOB>/`, `DIR/path.md` is the page to read (the steps, then the routes each program's main loop took and how many passes took each), and `DIR/index.html` links each program's source with the lines that ran marked, like a coverage report. `lu mock job` takes `--trace DIR` too.

```bash
cd examples/mock/appflow
lu mock app run --trace trace -q
```

**Output:**

```text
APP appflow: passed (2 jobs: 2 passed)
  job NITEXT    passed     2/2 steps ran, 1 stubbed
  job DAYRPT    passed     4/4 steps ran
  execution path: trace/path.md (2 COBOL steps traced; steps: path.json beside it)
  lines that ran, on the source: trace/index.html
```

```text
trace/DAYRPT/REPORT.CUSTRPT.coverage.json
trace/DAYRPT/REPORT.CUSTRPT.html
trace/DAYRPT/REPORT.CUSTRPT.trace.json
trace/NITEXT/EXTRACT.CUSTEXT.coverage.json
trace/NITEXT/EXTRACT.CUSTEXT.html
trace/NITEXT/EXTRACT.CUSTEXT.trace.json
trace/index.html
trace/path.json
trace/path.md
```

`lu mock app diff` compares uncommitted working-tree changes against a git revision (`--base`, default `HEAD`), running only the jobs the change can reach (or `--all-jobs` for every job) and reporting any datasets that differ.

For a full walk-through on a real application, with the path each program took, see [Run a whole application and record what executed](whole-app.md).

## `lu mock carve`

Carves route-minimized standalone `.cut` unit tests from a recorded `lu mock job --trace` or `lu mock app run --trace` execution trace (and optional broker boundary recording via `--boundaries`). Passes that follow the same paragraph route collapse into one `TESTCASE`; `MOCK ... ROWS` blocks spill to companion CSV files (`FROM CSV`) when they exceed `--max-inline-rows` (default 10).

```bash
cd examples/mock/appflow
lu mock carve src/CUSTEXT.cbl --trace-dir trace -o CUSTEXT.carved.cut
```

Pass `--trace FILE` to name a single `.trace.json` file directly, `--copybook-path DIR` (repeatable) for `COPY` members, `--force` to overwrite an existing output file, or `--format json` / `--json` for a machine-readable summary.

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

