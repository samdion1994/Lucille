# zlens command examples

One example for every `zlens` command: what it does, the command to run, a sample input and the output it printed.

## How to read the examples

- Run every command from `packages/zlens/`. The paths in the examples are relative to it. `zlens` is the installed command; from a source checkout use `uv run zlens`.
- Inputs are small sample files that live in the repository (`examples/` and `tests/cobol/samples/`). Each example links to its input and shows the lines that matter.
- Outputs were captured from a real run. Long outputs are cut with `...`. File paths in the output are the paths you pass in.
- Every output here comes from a real run (with GnuCOBOL in Docker for the `mock` commands that compile). Four commands are servers or protocol endpoints, so they were driven by a small client: `mcp` was sent JSON-RPC messages, `mock debug` a Debug Adapter `initialize` request, `mock dashboard` is shown by its first line, and `mock runner` ran once against a stub backend with an empty queue. Anything marked **Illustrative** was not captured from a run (nothing is, at the moment).
- Commands that write files (for example `-o NEW.cut`) write them next to where you run them; delete them afterwards.
- Every command also has `--help`, and most analyzers take `--json`.

## By language

| Language | Commands | Page |
| --- | --- | --- |
| COBOL | 48 | [docs/cobol/](./cobol/README.md) |
| JCL | 17 | [docs/jcl/](./jcl/README.md) |
| PL/I | 4 | [docs/pl1/](./pl1/README.md) |
| Assembler (HLASM) | 5 | [docs/asm/](./asm/README.md) |
| COBOL unit tests (`zlens mock`) | 25 | [docs/mock/](./mock/README.md) |
| Top-level commands | 8 | [docs/general/](./general/README.md) |

Design notes, audits, plans and guides (MCP server, GitHub Action, CI lint, project config) are in [../design/](../design/).

## Coverage checklist

Every command path the `zlens` controller routes (`tests/cli/golden_commands.tsv`) has an entry: 107 of 107.

- [x] [`zlens cobol`](cobol/parse-and-lint.md#zlens-cobol)
- [x] [`zlens cobol parse`](cobol/parse-and-lint.md#zlens-cobol-parse)
- [x] [`zlens cobol preprocess`](cobol/parse-and-lint.md#zlens-cobol-preprocess)
- [x] [`zlens cobol tokenize`](cobol/parse-and-lint.md#zlens-cobol-tokenize)
- [x] [`zlens cobol lint`](cobol/parse-and-lint.md#zlens-cobol-lint)
- [x] [`zlens cobol deps`](cobol/parse-and-lint.md#zlens-cobol-deps)
- [x] [`zlens cobol analyze`](cobol/analyze-program.md#zlens-cobol-analyze)
- [x] [`zlens cobol analyze dead-code`](cobol/analyze-program.md#zlens-cobol-analyze-dead-code)
- [x] [`zlens cobol analyze unused-variables`](cobol/analyze-program.md#zlens-cobol-analyze-unused-variables)
- [x] [`zlens cobol analyze program-flow`](cobol/analyze-program.md#zlens-cobol-analyze-program-flow)
- [x] [`zlens cobol analyze complexity`](cobol/analyze-program.md#zlens-cobol-analyze-complexity)
- [x] [`zlens cobol analyze redundancy`](cobol/analyze-program.md#zlens-cobol-analyze-redundancy)
- [x] [`zlens cobol analyze io-sequence`](cobol/analyze-program.md#zlens-cobol-analyze-io-sequence)
- [x] [`zlens cobol analyze dynamic-calls`](cobol/analyze-program.md#zlens-cobol-analyze-dynamic-calls)
- [x] [`zlens cobol analyze language-env`](cobol/analyze-program.md#zlens-cobol-analyze-language-env)
- [x] [`zlens cobol analyze ims-dli`](cobol/analyze-program.md#zlens-cobol-analyze-ims-dli)
- [x] [`zlens cobol analyze data-items`](cobol/analyze-program.md#zlens-cobol-analyze-data-items)
- [x] [`zlens cobol analyze signature`](cobol/analyze-program.md#zlens-cobol-analyze-signature)
- [x] [`zlens cobol analyze xref`](cobol/analyze-program.md#zlens-cobol-analyze-xref)
- [x] [`zlens cobol analyze business-rules`](cobol/analyze-program.md#zlens-cobol-analyze-business-rules)
- [x] [`zlens cobol analyze lineage`](cobol/analyze-program.md#zlens-cobol-analyze-lineage)
- [x] [`zlens cobol analyze diff`](cobol/analyze-program.md#zlens-cobol-analyze-diff)
- [x] [`zlens cobol analyze slice`](cobol/analyze-codebase.md#zlens-cobol-analyze-slice)
- [x] [`zlens cobol analyze brief`](cobol/analyze-codebase.md#zlens-cobol-analyze-brief)
- [x] [`zlens cobol analyze callers-of`](cobol/analyze-codebase.md#zlens-cobol-analyze-callers-of)
- [x] [`zlens cobol analyze where-from`](cobol/analyze-codebase.md#zlens-cobol-analyze-where-from)
- [x] [`zlens cobol analyze find-statements`](cobol/analyze-codebase.md#zlens-cobol-analyze-find-statements)
- [x] [`zlens cobol analyze change-scope`](cobol/analyze-codebase.md#zlens-cobol-analyze-change-scope)
- [x] [`zlens cobol analyze dataset-users`](cobol/analyze-codebase.md#zlens-cobol-analyze-dataset-users)
- [x] [`zlens cobol analyze jobs-running`](cobol/analyze-codebase.md#zlens-cobol-analyze-jobs-running)
- [x] [`zlens cobol analyze codebase-graph`](cobol/analyze-codebase.md#zlens-cobol-analyze-codebase-graph)
- [x] [`zlens cobol analyze copybook-impact`](cobol/analyze-codebase.md#zlens-cobol-analyze-copybook-impact)
- [x] [`zlens cobol analyze unused`](cobol/analyze-codebase.md#zlens-cobol-analyze-unused)
- [x] [`zlens cobol analyze field-impact`](cobol/analyze-codebase.md#zlens-cobol-analyze-field-impact)
- [x] [`zlens cobol analyze reach`](cobol/analyze-codebase.md#zlens-cobol-analyze-reach)
- [x] [`zlens cobol analyze le-info`](cobol/analyze-program.md#zlens-cobol-analyze-le-info)
- [x] [`zlens cobol check recursion`](cobol/check.md#zlens-cobol-check-recursion)
- [x] [`zlens cobol check move-types`](cobol/check.md#zlens-cobol-check-move-types)
- [x] [`zlens cobol check linkage`](cobol/check.md#zlens-cobol-check-linkage)
- [x] [`zlens cobol check sql-cics`](cobol/check.md#zlens-cobol-check-sql-cics)
- [x] [`zlens cobol check dclgen`](cobol/check.md#zlens-cobol-check-dclgen)
- [x] [`zlens cobol check calls`](cobol/check.md#zlens-cobol-check-calls)
- [x] [`zlens cobol check edits`](cobol/check.md#zlens-cobol-check-edits)
- [x] [`zlens cobol check widen`](cobol/check.md#zlens-cobol-check-widen)
- [x] [`zlens cobol check records`](cobol/check.md#zlens-cobol-check-records)
- [x] [`zlens cobol generate data`](cobol/generate.md#zlens-cobol-generate-data)
- [x] [`zlens cobol generate decode`](cobol/generate.md#zlens-cobol-generate-decode)
- [x] [`zlens cobol generate fixtures`](cobol/generate.md#zlens-cobol-generate-fixtures)
- [x] [`zlens jcl`](jcl/commands.md#zlens-jcl)
- [x] [`zlens jcl parse`](jcl/commands.md#zlens-jcl-parse)
- [x] [`zlens jcl analyze`](jcl/analyze.md#zlens-jcl-analyze)
- [x] [`zlens jcl analyze steps`](jcl/analyze.md#zlens-jcl-analyze-steps)
- [x] [`zlens jcl analyze procs`](jcl/analyze.md#zlens-jcl-analyze-procs)
- [x] [`zlens jcl analyze detect`](jcl/analyze.md#zlens-jcl-analyze-detect)
- [x] [`zlens jcl analyze metrics`](jcl/analyze.md#zlens-jcl-analyze-metrics)
- [x] [`zlens jcl analyze datasets`](jcl/analyze.md#zlens-jcl-analyze-datasets)
- [x] [`zlens jcl analyze sql`](jcl/analyze.md#zlens-jcl-analyze-sql)
- [x] [`zlens jcl analyze utilities`](jcl/analyze.md#zlens-jcl-analyze-utilities)
- [x] [`zlens jcl analyze paths`](jcl/analyze.md#zlens-jcl-analyze-paths)
- [x] [`zlens jcl analyze lineage`](jcl/analyze.md#zlens-jcl-analyze-lineage)
- [x] [`zlens jcl analyze programs`](jcl/analyze.md#zlens-jcl-analyze-programs)
- [x] [`zlens jcl show`](jcl/commands.md#zlens-jcl-show)
- [x] [`zlens jcl lint`](jcl/commands.md#zlens-jcl-lint)
- [x] [`zlens jcl check syntax`](jcl/commands.md#zlens-jcl-check-syntax)
- [x] [`zlens jcl deps`](jcl/commands.md#zlens-jcl-deps)
- [x] [`zlens pl1`](pl1/commands.md#zlens-pl1)
- [x] [`zlens pl1 parse`](pl1/commands.md#zlens-pl1-parse)
- [x] [`zlens pl1 deps`](pl1/commands.md#zlens-pl1-deps)
- [x] [`zlens pl1 tokenize`](pl1/commands.md#zlens-pl1-tokenize)
- [x] [`zlens asm`](asm/commands.md#zlens-asm)
- [x] [`zlens asm parse`](asm/commands.md#zlens-asm-parse)
- [x] [`zlens asm deps`](asm/commands.md#zlens-asm-deps)
- [x] [`zlens asm lint`](asm/commands.md#zlens-asm-lint)
- [x] [`zlens asm analyze`](asm/commands.md#zlens-asm-analyze)
- [x] [`zlens mock`](mock/author-tests.md#zlens-mock)
- [x] [`zlens mock init`](mock/author-tests.md#zlens-mock-init)
- [x] [`zlens mock run`](mock/run-and-debug.md#zlens-mock-run)
- [x] [`zlens mock generate`](mock/author-tests.md#zlens-mock-generate)
- [x] [`zlens mock lint`](mock/author-tests.md#zlens-mock-lint)
- [x] [`zlens mock collect`](mock/author-tests.md#zlens-mock-collect)
- [x] [`zlens mock dependencies`](mock/author-tests.md#zlens-mock-dependencies)
- [x] [`zlens mock suites`](mock/author-tests.md#zlens-mock-suites)
- [x] [`zlens mock affected`](mock/author-tests.md#zlens-mock-affected)
- [x] [`zlens mock doctor`](mock/project.md#zlens-mock-doctor)
- [x] [`zlens mock explain`](mock/run-and-debug.md#zlens-mock-explain)
- [x] [`zlens mock debug`](mock/run-and-debug.md#zlens-mock-debug)
- [x] [`zlens mock dashboard`](mock/run-and-debug.md#zlens-mock-dashboard)
- [x] [`zlens mock report`](mock/run-and-debug.md#zlens-mock-report)
- [x] [`zlens mock journal`](mock/project.md#zlens-mock-journal)
- [x] [`zlens mock clean`](mock/project.md#zlens-mock-clean)
- [x] [`zlens mock mutate`](mock/run-and-debug.md#zlens-mock-mutate)
- [x] [`zlens mock export`](mock/author-tests.md#zlens-mock-export)
- [x] [`zlens mock fixtures`](mock/author-tests.md#zlens-mock-fixtures)
- [x] [`zlens mock setup`](mock/project.md#zlens-mock-setup)
- [x] [`zlens mock runner`](mock/project.md#zlens-mock-runner)
- [x] [`zlens mock job`](mock/jobs-and-apps.md#zlens-mock-job)
- [x] [`zlens mock app`](mock/jobs-and-apps.md#zlens-mock-app)
- [x] [`zlens mock datasets`](mock/jobs-and-apps.md#zlens-mock-datasets)
- [x] [`zlens mock skills`](mock/project.md#zlens-mock-skills)
- [x] [`zlens mcp`](general/commands.md#zlens-mcp)
- [x] [`zlens config`](general/commands.md#zlens-config)
- [x] [`zlens config migrate`](general/commands.md#zlens-config-migrate)
- [x] [`zlens cache`](general/commands.md#zlens-cache)
- [x] [`zlens ask`](general/commands.md#zlens-ask)
- [x] [`zlens init`](general/commands.md#zlens-init)
- [x] [`zlens defs`](general/commands.md#zlens-defs)
- [x] [`zlens entry-points`](general/commands.md#zlens-entry-points)
- [x] [`zlens call-tree`](general/commands.md#zlens-call-tree)
- [x] [`zlens bench`](general/commands.md#zlens-bench)

