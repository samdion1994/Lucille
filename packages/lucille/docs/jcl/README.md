# JCL

Parse, lint and analyze z/OS JCL jobs, and work out the run order of a folder of jobs.

Run every example from `packages/lucille/`.

## Pages

- [All JCL commands](commands.md)
- [`analyze`](analyze.md)

## Commands

| Command | What it does |
| --- | --- |
| [`lu jcl`](commands.md#lu-jcl) | Shows the verbs of `lu jcl`. Every verb has its own `--help`. |
| [`lu jcl parse`](commands.md#lu-jcl-parse) | Parses a JCL job and prints its structure (job, steps, DD statements) as JSON. |
| [`lu jcl show`](commands.md#lu-jcl-show) | Prints one step, one DD (`STEP.DD`) or the whole job. Retired: use `lu jcl analyze`. |
| [`lu jcl lint`](commands.md#lu-jcl-lint) | Lints a job against the JCL rules and lists the findings. |
| [`lu jcl check syntax`](commands.md#lu-jcl-check-syntax) | Checks only that the JCL is well formed, and exits non-zero when it is not. Retired (along with `lu jcl check`): use `lu jcl analyze FILE --validate`. |
| [`lu jcl deps`](commands.md#lu-jcl-deps) | Lists the programs (inside its PROCs too, and those its launcher steps run) and procedures a job runs. |
| [`lu jcl analyze`](analyze.md#lu-jcl-analyze) | Runs the analyzers on one job and prints a combined summary. |
| [`lu jcl analyze steps`](analyze.md#lu-jcl-analyze-steps) | Lists the steps of a job with the program each one runs. |
| [`lu jcl analyze procs`](analyze.md#lu-jcl-analyze-procs) | Lists the procedures (`PROC`) in a job (inline and, with `--proc-path`, external). |
| [`lu jcl analyze detect`](analyze.md#lu-jcl-analyze-detect) | Detects whether a file is a JCL job (`JCL`), a procedure (`PROC`), or neither (`UNKNOWN`). |
| [`lu jcl analyze metrics`](analyze.md#lu-jcl-analyze-metrics) | Counts the parts of a job: steps, DD statements, utilities and so on. |
| [`lu jcl analyze datasets`](analyze.md#lu-jcl-analyze-datasets) | Lists the datasets a job reads and writes, with the disposition of each. |
| [`lu jcl analyze sql`](analyze.md#lu-jcl-analyze-sql) | Finds SQL statements run by the job (for example by `DSNTEP2` or `IKJEFT01`). |
| [`lu jcl analyze utilities`](analyze.md#lu-jcl-analyze-utilities) | Lists the IBM utilities a job runs (`SORT`, `IEBGENER`, `IDCAMS` ...) and their control cards. |
| [`lu jcl analyze paths`](analyze.md#lu-jcl-analyze-paths) | Shows the return-code paths through a job (`COND`, `IF`/`THEN`) and reports steps that can never run. |
| [`lu jcl analyze lineage`](analyze.md#lu-jcl-analyze-lineage) | Reads a folder of jobs, follows the datasets one job passes to the next, and prints the run order. |
| [`lu jcl analyze programs`](analyze.md#lu-jcl-analyze-programs) | Maps each step to the program it runs and to its DD statements. |

