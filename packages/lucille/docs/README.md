# lu command examples

One example for every `lu` command: what it does, the command to run, a sample input and the output it printed.

New here? Start with [Getting started](getting-started.md): the command line, the Python API, MCP and configuring your environment. For CI pipelines, GitHub Actions and pre-commit hooks, see [Using Lucille in CI](ci.md).

Looking for a worked example of a whole question, such as what a change breaks or what a job touches? See the [use cases](use-cases/README.md).

## How to read the examples

- Run every command from `packages/lucille/`. The paths in the examples are relative to it. `lu` is the installed command; from a source checkout use `uv run lu`.
- Inputs are small sample files that live in the repository (`examples/` and `tests/cobol/samples/`). Each example links to its input and shows the lines that matter.
- Outputs were captured from a real run. Long outputs are cut with `...`. File paths in the output are the paths you pass in.
- Every output here comes from a real run (with GnuCOBOL in Docker for the `mock` commands that compile). Four commands are servers or protocol endpoints, so they were driven by a small client: `mcp` was sent JSON-RPC messages, `mock debug` a Debug Adapter `initialize` request, `mock dashboard` is shown by its first line, and `mock runner` ran once against a stub backend with an empty queue. Anything marked **Illustrative** was not captured from a run (nothing is, at the moment).
- Commands that write files (for example `-o NEW.cut`) write them next to where you run them; delete them afterwards.
- Every command also has `--help`, and most analyzers take `--json`.

## By language

| Language | Commands | Page |
| --- | --- | --- |
| COBOL | 53 | [docs/cobol/](./cobol/README.md) |
| JCL | 18 | [docs/jcl/](./jcl/README.md) |
| PL/I | 4 | [docs/pl1/](./pl1/README.md) |
| Assembler (HLASM) | 5 | [docs/asm/](./asm/README.md) |
| COBOL unit tests (`lu mock`) | 27 | [docs/mock/](./mock/README.md) |
| Top-level commands | 21 | [docs/general/](./general/README.md) |

Design notes, audits, plans and guides (MCP server, GitHub Action, CI lint, project config) are in [../design/](../design/).

## Coverage checklist

Every command path the `lu` controller routes (`tests/cli/golden_commands.tsv`) has an entry: 128 of 128.

- [x] [`lu cobol`](cobol/parse-and-lint.md#lu-cobol)
- [x] [`lu cobol parse`](cobol/parse-and-lint.md#lu-cobol-parse)
- [x] [`lu cobol preprocess`](cobol/parse-and-lint.md#lu-cobol-preprocess)
- [x] [`lu cobol tokenize`](cobol/parse-and-lint.md#lu-cobol-tokenize)
- [x] [`lu cobol lint`](cobol/parse-and-lint.md#lu-cobol-lint)
- [x] [`lu cobol deps`](cobol/parse-and-lint.md#lu-cobol-deps)
- [x] [`lu cobol convert`](cobol/generate.md#lu-cobol-convert)
- [x] [`lu cobol analyze`](cobol/analyze-program.md#lu-cobol-analyze)
- [x] [`lu cobol analyze dead-code`](cobol/analyze-program.md#lu-cobol-analyze-dead-code) (retired: use `lu cobol analyze unused FILE --inside`)
- [x] [`lu cobol analyze unused-variables`](cobol/analyze-program.md#lu-cobol-analyze-unused-variables) (retired: use `lu cobol analyze unused FILE --inside`)
- [x] [`lu cobol analyze program-flow`](cobol/analyze-program.md#lu-cobol-analyze-program-flow)
- [x] [`lu cobol analyze complexity`](cobol/analyze-program.md#lu-cobol-analyze-complexity)
- [x] [`lu cobol analyze redundancy`](cobol/analyze-program.md#lu-cobol-analyze-redundancy) (retired: use `lu cobol analyze unused FILE --inside`)
- [x] [`lu cobol analyze io-sequence`](cobol/analyze-program.md#lu-cobol-analyze-io-sequence)
- [x] [`lu cobol analyze dynamic-calls`](cobol/analyze-program.md#lu-cobol-analyze-dynamic-calls)
- [x] [`lu cobol analyze language-env`](cobol/analyze-program.md#lu-cobol-analyze-language-env)
- [x] [`lu cobol analyze ims-dli`](cobol/analyze-program.md#lu-cobol-analyze-ims-dli)
- [x] [`lu cobol analyze data-items`](cobol/analyze-program.md#lu-cobol-analyze-data-items)
- [x] [`lu cobol analyze signature`](cobol/analyze-program.md#lu-cobol-analyze-signature)
- [x] [`lu cobol analyze xref`](cobol/analyze-program.md#lu-cobol-analyze-xref)
- [x] [`lu cobol analyze business-rules`](cobol/analyze-program.md#lu-cobol-analyze-business-rules)
- [x] [`lu cobol analyze lineage`](cobol/analyze-program.md#lu-cobol-analyze-lineage)
- [x] [`lu cobol analyze diff`](cobol/analyze-program.md#lu-cobol-analyze-diff)
- [x] [`lu cobol analyze slice`](cobol/analyze-codebase.md#lu-cobol-analyze-slice) (retired: use `lu cobol analyze where-from FIELD FILE --statements`)
- [x] [`lu cobol analyze brief`](cobol/analyze-codebase.md#lu-cobol-analyze-brief)
- [x] [`lu cobol analyze callers-of`](cobol/analyze-codebase.md#lu-cobol-analyze-callers-of)
- [x] [`lu cobol analyze where-from`](cobol/analyze-codebase.md#lu-cobol-analyze-where-from)
- [x] [`lu cobol analyze find-statements`](cobol/analyze-codebase.md#lu-cobol-analyze-find-statements)
- [x] [`lu cobol analyze change-scope`](cobol/analyze-codebase.md#lu-cobol-analyze-change-scope)
- [x] [`lu cobol analyze dataset-users`](cobol/analyze-codebase.md#lu-cobol-analyze-dataset-users)
- [x] [`lu cobol analyze jobs-running`](cobol/analyze-codebase.md#lu-cobol-analyze-jobs-running)
- [x] [`lu cobol analyze codebase-graph`](cobol/analyze-codebase.md#lu-cobol-analyze-codebase-graph)
- [x] [`lu cobol analyze copybook-impact`](cobol/analyze-codebase.md#lu-cobol-analyze-copybook-impact)
- [x] [`lu cobol analyze unused`](cobol/analyze-codebase.md#lu-cobol-analyze-unused)
- [x] [`lu cobol analyze field-impact`](cobol/analyze-codebase.md#lu-cobol-analyze-field-impact) (retired: use `lu cobol analyze reach --all-paths`)
- [x] [`lu cobol analyze reach`](cobol/analyze-codebase.md#lu-cobol-analyze-reach)
- [x] [`lu cobol analyze le-info`](cobol/analyze-program.md#lu-cobol-analyze-le-info) (retired: use `lu cobol analyze language-env --lookup`)
- [x] [`lu cobol analyze pii`](cobol/analyze-program.md#lu-cobol-analyze-pii)
- [x] [`lu cobol check`](cobol/check.md#lu-cobol-check)
- [x] [`lu cobol check recursion`](cobol/check.md#lu-cobol-check-recursion) (retired: use `lu cobol lint FILE --rule recursion-check`)
- [x] [`lu cobol check move-types`](cobol/check.md#lu-cobol-check-move-types) (retired: use `lu cobol lint FILE --rule move-type-check`)
- [x] [`lu cobol check linkage`](cobol/check.md#lu-cobol-check-linkage) (retired: use `lu cobol lint FILE --rule linkage-check`)
- [x] [`lu cobol check sql-cics`](cobol/check.md#lu-cobol-check-sql-cics) (retired: use `lu cobol lint FILE --rule sql-cics-check`)
- [x] [`lu cobol check dclgen`](cobol/check.md#lu-cobol-check-dclgen)
- [x] [`lu cobol check calls`](cobol/check.md#lu-cobol-check-calls)
- [x] [`lu cobol check edits`](cobol/check.md#lu-cobol-check-edits)
- [x] [`lu cobol check widen`](cobol/check.md#lu-cobol-check-widen) (retired: use `lu cobol analyze change-scope FIELD --to PIC`)
- [x] [`lu cobol check records`](cobol/check.md#lu-cobol-check-records)
- [x] [`lu cobol generate`](cobol/generate.md)
- [x] [`lu cobol generate data`](cobol/generate.md#lu-cobol-generate-data)
- [x] [`lu cobol generate decode`](cobol/generate.md#lu-cobol-generate-decode)
- [x] [`lu cobol generate fixtures`](cobol/generate.md#lu-cobol-generate-fixtures)
- [x] [`lu cobol generate schema`](cobol/generate.md#lu-cobol-generate-schema)
- [x] [`lu jcl`](jcl/commands.md#lu-jcl)
- [x] [`lu jcl parse`](jcl/commands.md#lu-jcl-parse)
- [x] [`lu jcl analyze`](jcl/analyze.md#lu-jcl-analyze)
- [x] [`lu jcl analyze steps`](jcl/analyze.md#lu-jcl-analyze-steps)
- [x] [`lu jcl analyze procs`](jcl/analyze.md#lu-jcl-analyze-procs)
- [x] [`lu jcl analyze detect`](jcl/analyze.md#lu-jcl-analyze-detect)
- [x] [`lu jcl analyze metrics`](jcl/analyze.md#lu-jcl-analyze-metrics)
- [x] [`lu jcl analyze datasets`](jcl/analyze.md#lu-jcl-analyze-datasets)
- [x] [`lu jcl analyze sql`](jcl/analyze.md#lu-jcl-analyze-sql)
- [x] [`lu jcl analyze utilities`](jcl/analyze.md#lu-jcl-analyze-utilities)
- [x] [`lu jcl analyze paths`](jcl/analyze.md#lu-jcl-analyze-paths)
- [x] [`lu jcl analyze lineage`](jcl/analyze.md#lu-jcl-analyze-lineage)
- [x] [`lu jcl analyze programs`](jcl/analyze.md#lu-jcl-analyze-programs)
- [x] [`lu jcl show`](jcl/commands.md#lu-jcl-show) (retired: use `lu jcl analyze`)
- [x] [`lu jcl lint`](jcl/commands.md#lu-jcl-lint)
- [x] [`lu jcl check`](jcl/commands.md#lu-jcl-check-syntax) (retired: use `lu jcl analyze FILE --validate`)
- [x] [`lu jcl check syntax`](jcl/commands.md#lu-jcl-check-syntax) (retired: use `lu jcl analyze FILE --validate`)
- [x] [`lu jcl deps`](jcl/commands.md#lu-jcl-deps)
- [x] [`lu pl1`](pl1/commands.md#lu-pl1)
- [x] [`lu pl1 parse`](pl1/commands.md#lu-pl1-parse)
- [x] [`lu pl1 deps`](pl1/commands.md#lu-pl1-deps)
- [x] [`lu pl1 tokenize`](pl1/commands.md#lu-pl1-tokenize)
- [x] [`lu asm`](asm/commands.md#lu-asm)
- [x] [`lu asm parse`](asm/commands.md#lu-asm-parse)
- [x] [`lu asm deps`](asm/commands.md#lu-asm-deps)
- [x] [`lu asm lint`](asm/commands.md#lu-asm-lint) (not listed in the help)
- [x] [`lu asm analyze`](asm/commands.md#lu-asm-analyze) (not listed in the help)
- [x] [`lu mock`](mock/author-tests.md#lu-mock)
- [x] [`lu mock init`](mock/author-tests.md#lu-mock-init)
- [x] [`lu mock run`](mock/run-and-debug.md#lu-mock-run)
- [x] [`lu mock generate`](mock/author-tests.md#lu-mock-generate)
- [x] [`lu mock lint`](mock/author-tests.md#lu-mock-lint)
- [x] [`lu mock collect`](mock/author-tests.md#lu-mock-collect) (retired: use `lu mock suites --cases`)
- [x] [`lu mock dependencies`](mock/author-tests.md#lu-mock-dependencies)
- [x] [`lu mock suites`](mock/author-tests.md#lu-mock-suites)
- [x] [`lu mock affected`](mock/author-tests.md#lu-mock-affected)
- [x] [`lu mock doctor`](mock/project.md#lu-mock-doctor) (retired: use `lu mock setup --check`)
- [x] [`lu mock explain`](mock/run-and-debug.md#lu-mock-explain)
- [x] [`lu mock debug`](mock/run-and-debug.md#lu-mock-debug)
- [x] [`lu mock dashboard`](mock/run-and-debug.md#lu-mock-dashboard)
- [x] [`lu mock report`](mock/run-and-debug.md#lu-mock-report)
- [x] [`lu mock journal`](mock/project.md#lu-mock-journal)
- [x] [`lu mock clean`](mock/project.md#lu-mock-clean)
- [x] [`lu mock mutate`](mock/run-and-debug.md#lu-mock-mutate)
- [x] [`lu mock export`](mock/author-tests.md#lu-mock-export)
- [x] [`lu mock fixtures`](mock/author-tests.md#lu-mock-fixtures)
- [x] [`lu mock setup`](mock/project.md#lu-mock-setup)
- [x] [`lu mock runner`](mock/project.md#lu-mock-runner)
- [x] [`lu mock job`](mock/jobs-and-apps.md#lu-mock-job)
- [x] [`lu mock app`](mock/jobs-and-apps.md#lu-mock-app)
- [x] [`lu mock carve`](mock/jobs-and-apps.md#lu-mock-carve)
- [x] [`lu mock datasets`](mock/jobs-and-apps.md#lu-mock-datasets)
- [x] [`lu mock screens`](mock/screens.md#lu-mock-screens)
- [x] [`lu mock skills`](mock/project.md#lu-mock-skills)
- [x] [`lu mcp`](general/commands.md#lu-mcp)
- [x] [`lu config`](general/commands.md#lu-config)
- [x] [`lu config migrate`](general/commands.md#lu-config-migrate)
- [x] [`lu cache`](general/commands.md#lu-cache)
- [x] [`lu cache info`](general/commands.md#lu-cache)
- [x] [`lu cache clear`](general/commands.md#lu-cache)
- [x] [`lu ask`](general/commands.md#lu-ask)
- [x] [`lu init`](general/commands.md#lu-init)
- [x] [`lu defs`](general/commands.md#lu-defs)
- [x] [`lu scan`](general/commands.md#lu-scan)
- [x] [`lu floorplan`](general/commands.md#lu-floorplan)
- [x] [`lu floorplan build`](general/commands.md#lu-floorplan)
- [x] [`lu floorplan describe`](general/commands.md#lu-floorplan)
- [x] [`lu floorplan query`](general/commands.md#lu-floorplan)
- [x] [`lu floorplan serve`](general/commands.md#lu-floorplan)
- [x] [`lu entry-points`](general/commands.md#lu-entry-points)
- [x] [`lu call-tree`](general/commands.md#lu-call-tree)
- [x] [`lu metrics`](general/commands.md#lu-metrics)
- [x] [`lu docs`](general/commands.md#lu-docs)
- [x] [`lu testdata`](general/commands.md#lu-testdata)
- [x] [`lu bench`](general/commands.md#lu-bench)

