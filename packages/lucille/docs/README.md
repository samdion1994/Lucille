# lucille command examples

One example for every `lucille` command: what it does, the command to run, a sample input and the output it printed.

## How to read the examples

- Run every command from `packages/lucille/`. The paths in the examples are relative to it. `lucille` is the installed command; from a source checkout use `uv run lucille`.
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
| COBOL unit tests (`lucille mock`) | 25 | [docs/mock/](./mock/README.md) |
| Top-level commands | 8 | [docs/general/](./general/README.md) |

Design notes, audits, plans and guides (MCP server, GitHub Action, CI lint, project config) are in [../design/](../design/).

## Coverage checklist

Every command path the `lucille` controller routes (`tests/cli/golden_commands.tsv`) has an entry: 107 of 107.

- [x] [`lucille cobol`](cobol/parse-and-lint.md#lucille-cobol)
- [x] [`lucille cobol parse`](cobol/parse-and-lint.md#lucille-cobol-parse)
- [x] [`lucille cobol preprocess`](cobol/parse-and-lint.md#lucille-cobol-preprocess)
- [x] [`lucille cobol tokenize`](cobol/parse-and-lint.md#lucille-cobol-tokenize)
- [x] [`lucille cobol lint`](cobol/parse-and-lint.md#lucille-cobol-lint)
- [x] [`lucille cobol deps`](cobol/parse-and-lint.md#lucille-cobol-deps)
- [x] [`lucille cobol analyze`](cobol/analyze-program.md#lucille-cobol-analyze)
- [x] [`lucille cobol analyze dead-code`](cobol/analyze-program.md#lucille-cobol-analyze-dead-code)
- [x] [`lucille cobol analyze unused-variables`](cobol/analyze-program.md#lucille-cobol-analyze-unused-variables)
- [x] [`lucille cobol analyze program-flow`](cobol/analyze-program.md#lucille-cobol-analyze-program-flow)
- [x] [`lucille cobol analyze complexity`](cobol/analyze-program.md#lucille-cobol-analyze-complexity)
- [x] [`lucille cobol analyze redundancy`](cobol/analyze-program.md#lucille-cobol-analyze-redundancy)
- [x] [`lucille cobol analyze io-sequence`](cobol/analyze-program.md#lucille-cobol-analyze-io-sequence)
- [x] [`lucille cobol analyze dynamic-calls`](cobol/analyze-program.md#lucille-cobol-analyze-dynamic-calls)
- [x] [`lucille cobol analyze language-env`](cobol/analyze-program.md#lucille-cobol-analyze-language-env)
- [x] [`lucille cobol analyze ims-dli`](cobol/analyze-program.md#lucille-cobol-analyze-ims-dli)
- [x] [`lucille cobol analyze data-items`](cobol/analyze-program.md#lucille-cobol-analyze-data-items)
- [x] [`lucille cobol analyze signature`](cobol/analyze-program.md#lucille-cobol-analyze-signature)
- [x] [`lucille cobol analyze xref`](cobol/analyze-program.md#lucille-cobol-analyze-xref)
- [x] [`lucille cobol analyze business-rules`](cobol/analyze-program.md#lucille-cobol-analyze-business-rules)
- [x] [`lucille cobol analyze lineage`](cobol/analyze-program.md#lucille-cobol-analyze-lineage)
- [x] [`lucille cobol analyze diff`](cobol/analyze-program.md#lucille-cobol-analyze-diff)
- [x] [`lucille cobol analyze slice`](cobol/analyze-codebase.md#lucille-cobol-analyze-slice)
- [x] [`lucille cobol analyze brief`](cobol/analyze-codebase.md#lucille-cobol-analyze-brief)
- [x] [`lucille cobol analyze callers-of`](cobol/analyze-codebase.md#lucille-cobol-analyze-callers-of)
- [x] [`lucille cobol analyze where-from`](cobol/analyze-codebase.md#lucille-cobol-analyze-where-from)
- [x] [`lucille cobol analyze find-statements`](cobol/analyze-codebase.md#lucille-cobol-analyze-find-statements)
- [x] [`lucille cobol analyze change-scope`](cobol/analyze-codebase.md#lucille-cobol-analyze-change-scope)
- [x] [`lucille cobol analyze dataset-users`](cobol/analyze-codebase.md#lucille-cobol-analyze-dataset-users)
- [x] [`lucille cobol analyze jobs-running`](cobol/analyze-codebase.md#lucille-cobol-analyze-jobs-running)
- [x] [`lucille cobol analyze codebase-graph`](cobol/analyze-codebase.md#lucille-cobol-analyze-codebase-graph)
- [x] [`lucille cobol analyze copybook-impact`](cobol/analyze-codebase.md#lucille-cobol-analyze-copybook-impact)
- [x] [`lucille cobol analyze unused`](cobol/analyze-codebase.md#lucille-cobol-analyze-unused)
- [x] [`lucille cobol analyze field-impact`](cobol/analyze-codebase.md#lucille-cobol-analyze-field-impact)
- [x] [`lucille cobol analyze reach`](cobol/analyze-codebase.md#lucille-cobol-analyze-reach)
- [x] [`lucille cobol analyze le-info`](cobol/analyze-program.md#lucille-cobol-analyze-le-info)
- [x] [`lucille cobol check recursion`](cobol/check.md#lucille-cobol-check-recursion)
- [x] [`lucille cobol check move-types`](cobol/check.md#lucille-cobol-check-move-types)
- [x] [`lucille cobol check linkage`](cobol/check.md#lucille-cobol-check-linkage)
- [x] [`lucille cobol check sql-cics`](cobol/check.md#lucille-cobol-check-sql-cics)
- [x] [`lucille cobol check dclgen`](cobol/check.md#lucille-cobol-check-dclgen)
- [x] [`lucille cobol check calls`](cobol/check.md#lucille-cobol-check-calls)
- [x] [`lucille cobol check edits`](cobol/check.md#lucille-cobol-check-edits)
- [x] [`lucille cobol check widen`](cobol/check.md#lucille-cobol-check-widen)
- [x] [`lucille cobol check records`](cobol/check.md#lucille-cobol-check-records)
- [x] [`lucille cobol generate data`](cobol/generate.md#lucille-cobol-generate-data)
- [x] [`lucille cobol generate decode`](cobol/generate.md#lucille-cobol-generate-decode)
- [x] [`lucille cobol generate fixtures`](cobol/generate.md#lucille-cobol-generate-fixtures)
- [x] [`lucille jcl`](jcl/commands.md#lucille-jcl)
- [x] [`lucille jcl parse`](jcl/commands.md#lucille-jcl-parse)
- [x] [`lucille jcl analyze`](jcl/analyze.md#lucille-jcl-analyze)
- [x] [`lucille jcl analyze steps`](jcl/analyze.md#lucille-jcl-analyze-steps)
- [x] [`lucille jcl analyze procs`](jcl/analyze.md#lucille-jcl-analyze-procs)
- [x] [`lucille jcl analyze detect`](jcl/analyze.md#lucille-jcl-analyze-detect)
- [x] [`lucille jcl analyze metrics`](jcl/analyze.md#lucille-jcl-analyze-metrics)
- [x] [`lucille jcl analyze datasets`](jcl/analyze.md#lucille-jcl-analyze-datasets)
- [x] [`lucille jcl analyze sql`](jcl/analyze.md#lucille-jcl-analyze-sql)
- [x] [`lucille jcl analyze utilities`](jcl/analyze.md#lucille-jcl-analyze-utilities)
- [x] [`lucille jcl analyze paths`](jcl/analyze.md#lucille-jcl-analyze-paths)
- [x] [`lucille jcl analyze lineage`](jcl/analyze.md#lucille-jcl-analyze-lineage)
- [x] [`lucille jcl analyze programs`](jcl/analyze.md#lucille-jcl-analyze-programs)
- [x] [`lucille jcl show`](jcl/commands.md#lucille-jcl-show)
- [x] [`lucille jcl lint`](jcl/commands.md#lucille-jcl-lint)
- [x] [`lucille jcl check syntax`](jcl/commands.md#lucille-jcl-check-syntax)
- [x] [`lucille jcl deps`](jcl/commands.md#lucille-jcl-deps)
- [x] [`lucille pl1`](pl1/commands.md#lucille-pl1)
- [x] [`lucille pl1 parse`](pl1/commands.md#lucille-pl1-parse)
- [x] [`lucille pl1 deps`](pl1/commands.md#lucille-pl1-deps)
- [x] [`lucille pl1 tokenize`](pl1/commands.md#lucille-pl1-tokenize)
- [x] [`lucille asm`](asm/commands.md#lucille-asm)
- [x] [`lucille asm parse`](asm/commands.md#lucille-asm-parse)
- [x] [`lucille asm deps`](asm/commands.md#lucille-asm-deps)
- [x] [`lucille asm lint`](asm/commands.md#lucille-asm-lint)
- [x] [`lucille asm analyze`](asm/commands.md#lucille-asm-analyze)
- [x] [`lucille mock`](mock/author-tests.md#lucille-mock)
- [x] [`lucille mock init`](mock/author-tests.md#lucille-mock-init)
- [x] [`lucille mock run`](mock/run-and-debug.md#lucille-mock-run)
- [x] [`lucille mock generate`](mock/author-tests.md#lucille-mock-generate)
- [x] [`lucille mock lint`](mock/author-tests.md#lucille-mock-lint)
- [x] [`lucille mock collect`](mock/author-tests.md#lucille-mock-collect)
- [x] [`lucille mock dependencies`](mock/author-tests.md#lucille-mock-dependencies)
- [x] [`lucille mock suites`](mock/author-tests.md#lucille-mock-suites)
- [x] [`lucille mock affected`](mock/author-tests.md#lucille-mock-affected)
- [x] [`lucille mock doctor`](mock/project.md#lucille-mock-doctor)
- [x] [`lucille mock explain`](mock/run-and-debug.md#lucille-mock-explain)
- [x] [`lucille mock debug`](mock/run-and-debug.md#lucille-mock-debug)
- [x] [`lucille mock dashboard`](mock/run-and-debug.md#lucille-mock-dashboard)
- [x] [`lucille mock report`](mock/run-and-debug.md#lucille-mock-report)
- [x] [`lucille mock journal`](mock/project.md#lucille-mock-journal)
- [x] [`lucille mock clean`](mock/project.md#lucille-mock-clean)
- [x] [`lucille mock mutate`](mock/run-and-debug.md#lucille-mock-mutate)
- [x] [`lucille mock export`](mock/author-tests.md#lucille-mock-export)
- [x] [`lucille mock fixtures`](mock/author-tests.md#lucille-mock-fixtures)
- [x] [`lucille mock setup`](mock/project.md#lucille-mock-setup)
- [x] [`lucille mock runner`](mock/project.md#lucille-mock-runner)
- [x] [`lucille mock job`](mock/jobs-and-apps.md#lucille-mock-job)
- [x] [`lucille mock app`](mock/jobs-and-apps.md#lucille-mock-app)
- [x] [`lucille mock datasets`](mock/jobs-and-apps.md#lucille-mock-datasets)
- [x] [`lucille mock skills`](mock/project.md#lucille-mock-skills)
- [x] [`lucille mcp`](general/commands.md#lucille-mcp)
- [x] [`lucille config`](general/commands.md#lucille-config)
- [x] [`lucille config migrate`](general/commands.md#lucille-config-migrate)
- [x] [`lucille cache`](general/commands.md#lucille-cache)
- [x] [`lucille ask`](general/commands.md#lucille-ask)
- [x] [`lucille init`](general/commands.md#lucille-init)
- [x] [`lucille defs`](general/commands.md#lucille-defs)
- [x] [`lucille entry-points`](general/commands.md#lucille-entry-points)
- [x] [`lucille call-tree`](general/commands.md#lucille-call-tree)
- [x] [`lucille bench`](general/commands.md#lucille-bench)

