# JCL

Parse, lint and analyze z/OS JCL jobs, and work out the run order of a folder of jobs.

Run every example from `packages/zlens/` (the `mock` examples change into a sample folder first, as shown).

## Pages

- [All JCL commands](commands.md)
- [`analyze`](analyze.md)

## Commands

| Command | What it does |
| --- | --- |
| [`zlens jcl`](commands.md#zlens-jcl) | Shows the verbs of `zlens jcl`. Every verb has its own `--help`. |
| [`zlens jcl parse`](commands.md#zlens-jcl-parse) | Parses a JCL job and prints its structure (job, steps, DD statements) as JSON. |
| [`zlens jcl show`](commands.md#zlens-jcl-show) | Prints one step, one DD (`STEP.DD`) or the whole job. |
| [`zlens jcl lint`](commands.md#zlens-jcl-lint) | Lints a job against the JCL rules and lists the findings. |
| [`zlens jcl check syntax`](commands.md#zlens-jcl-check-syntax) | Checks only that the JCL is well formed, and exits non-zero when it is not. |
| [`zlens jcl deps`](commands.md#zlens-jcl-deps) | Lists the programs (inside its PROCs too, and those its launcher steps run) and procedures a job runs. |
| [`zlens jcl analyze`](analyze.md#zlens-jcl-analyze) | Runs the analyzers on one job and prints a combined summary. |
| [`zlens jcl analyze steps`](analyze.md#zlens-jcl-analyze-steps) | Lists the steps of a job with the program each one runs. |
| [`zlens jcl analyze procs`](analyze.md#zlens-jcl-analyze-procs) | Lists the procedures (`PROC`) defined inline in a job. |
| [`zlens jcl analyze detect`](analyze.md#zlens-jcl-analyze-detect) | Tells whether a file is JCL (it prints the detected language). |
| [`zlens jcl analyze metrics`](analyze.md#zlens-jcl-analyze-metrics) | Counts the parts of a job: steps, DD statements, utilities and so on. |
| [`zlens jcl analyze datasets`](analyze.md#zlens-jcl-analyze-datasets) | Lists the datasets a job reads and writes, with the disposition of each. |
| [`zlens jcl analyze sql`](analyze.md#zlens-jcl-analyze-sql) | Finds SQL statements run by the job (for example by `DSNTEP2` or `IKJEFT01`). |
| [`zlens jcl analyze utilities`](analyze.md#zlens-jcl-analyze-utilities) | Lists the IBM utilities a job runs (`SORT`, `IEBGENER`, `IDCAMS` ...) and their control cards. |
| [`zlens jcl analyze paths`](analyze.md#zlens-jcl-analyze-paths) | Shows the return-code paths through a job (`COND`, `IF`/`THEN`) and reports steps that can never run. |
| [`zlens jcl analyze lineage`](analyze.md#zlens-jcl-analyze-lineage) | Reads a folder of jobs, follows the datasets one job passes to the next, and prints the run order. |
| [`zlens jcl analyze programs`](analyze.md#zlens-jcl-analyze-programs) | Maps each step to the program it runs and to its DD statements. |

