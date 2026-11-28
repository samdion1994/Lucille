# JCL

Parse, lint and analyze z/OS JCL jobs, and work out the run order of a folder of jobs.

Run every example from `packages/lucille/` (the `mock` examples change into a sample folder first, as shown).

## Pages

- [All JCL commands](commands.md)
- [`analyze`](analyze.md)

## Commands

| Command | What it does |
| --- | --- |
| [`lu jcl`](commands.md#lucille-jcl) | Shows the verbs of `lu jcl`. Every verb has its own `--help`. |
| [`lu jcl parse`](commands.md#lucille-jcl-parse) | Parses a JCL job and prints its structure (job, steps, DD statements) as JSON. |
| [`lu jcl show`](commands.md#lucille-jcl-show) | Prints one step, one DD (`STEP.DD`) or the whole job. Retired: use `lu jcl analyze`. |
| [`lu jcl lint`](commands.md#lucille-jcl-lint) | Lints a job against the JCL rules and lists the findings. |
| [`lu jcl check syntax`](commands.md#lucille-jcl-check-syntax) | Checks only that the JCL is well formed, and exits non-zero when it is not. Retired: use `lu jcl analyze FILE --validate`. |
| [`lu jcl deps`](commands.md#lucille-jcl-deps) | Lists the programs (inside its PROCs too, and those its launcher steps run) and procedures a job runs. |
| [`lu jcl analyze`](analyze.md#lucille-jcl-analyze) | Runs the analyzers on one job and prints a combined summary. |
| [`lu jcl analyze steps`](analyze.md#lucille-jcl-analyze-steps) | Lists the steps of a job with the program each one runs. |
| [`lu jcl analyze procs`](analyze.md#lucille-jcl-analyze-procs) | Lists the procedures (`PROC`) defined inline in a job. |
| [`lu jcl analyze detect`](analyze.md#lucille-jcl-analyze-detect) | Tells whether a file is JCL (it prints the detected language). |
| [`lu jcl analyze metrics`](analyze.md#lucille-jcl-analyze-metrics) | Counts the parts of a job: steps, DD statements, utilities and so on. |
| [`lu jcl analyze datasets`](analyze.md#lucille-jcl-analyze-datasets) | Lists the datasets a job reads and writes, with the disposition of each. |
| [`lu jcl analyze sql`](analyze.md#lucille-jcl-analyze-sql) | Finds SQL statements run by the job (for example by `DSNTEP2` or `IKJEFT01`). |
| [`lu jcl analyze utilities`](analyze.md#lucille-jcl-analyze-utilities) | Lists the IBM utilities a job runs (`SORT`, `IEBGENER`, `IDCAMS` ...) and their control cards. |
| [`lu jcl analyze paths`](analyze.md#lucille-jcl-analyze-paths) | Shows the return-code paths through a job (`COND`, `IF`/`THEN`) and reports steps that can never run. |
| [`lu jcl analyze lineage`](analyze.md#lucille-jcl-analyze-lineage) | Reads a folder of jobs, follows the datasets one job passes to the next, and prints the run order. |
| [`lu jcl analyze programs`](analyze.md#lucille-jcl-analyze-programs) | Maps each step to the program it runs and to its DD statements. |

