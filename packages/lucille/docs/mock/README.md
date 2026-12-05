# COBOL unit tests (`lu mock`)

Write and run COBOL unit tests with the calls, files and SQL replaced by test data.

Run every example from `packages/lucille/` (the `mock` examples change into a sample folder first, as shown).

## Pages

- [Write and inspect tests](author-tests.md)
- [Run, debug and report](run-and-debug.md)
- [Install GnuCOBOL](install-gnucobol.md)
- [Project setup and housekeeping](project.md)
- [Jobs and applications](jobs-and-apps.md)
- [Test CICS screens end to end](screens.md)
- [Use case: run a whole application and record what executed](whole-app.md)

## Commands

| Command | What it does |
| --- | --- |
| [`lu mock`](author-tests.md#lucille-mock) | Shows the verbs of `lu mock`. Every verb has its own `--help`. |
| [`lu mock init`](author-tests.md#lucille-mock-init) | Writes a starter test file (`.cut`) for a program, with one test case per branch it can reach. |
| [`lu mock generate`](author-tests.md#lucille-mock-generate) | Generates a full test file for a program, with mocks for its calls, files and SQL. |
| [`lu mock lint`](author-tests.md#lucille-mock-lint) | Checks a test file against the program: unknown names, unmocked calls, bad mock syntax. |
| [`lu mock collect`](author-tests.md#lucille-mock-collect) | Lists the test cases of a suite without running them. Retired: use `lu mock suites --cases`. |
| [`lu mock dependencies`](author-tests.md#lucille-mock-dependencies) | Lists what a program depends on and which of those a generated test can keep real. |
| [`lu mock suites`](author-tests.md#lucille-mock-suites) | Lists the test suites (`.cut` files) found in the project and the program each one tests. |
| [`lu mock affected`](author-tests.md#lucille-mock-affected) | Lists which suites to re-run after a source change: the suites whose program or copybooks changed. |
| [`lu mock fixtures`](author-tests.md#lucille-mock-fixtures) | Prints the generated fixture bundle (test inputs) for a program as JSON. |
| [`lu mock export`](author-tests.md#lucille-mock-export) | Writes a copy of the program that compiles on the mainframe, with the test harness taken out. |
| [`lu mock run`](run-and-debug.md#lucille-mock-run) | Compiles a program with its mocks and runs every test case. Needs GnuCOBOL ([Install GnuCOBOL](install-gnucobol.md)). |
| [`lu mock debug`](run-and-debug.md#lucille-mock-debug) | Starts a debugger session (Debug Adapter Protocol) on one test case, for an editor such as VS Code. |
| [`lu mock report`](run-and-debug.md#lucille-mock-report) | Builds an HTML report (results, coverage, mutation score) for a suite. |
| [`lu mock mutate`](run-and-debug.md#lucille-mock-mutate) | Mutation testing: changes the program in small ways and checks that the tests notice. `--list` shows the planned mutants. |
| [`lu mock explain`](run-and-debug.md#lucille-mock-explain) | Explains a refusal code in plain words, with the fix. `--list` shows every code. |
| [`lu mock dashboard`](run-and-debug.md#lucille-mock-dashboard) | Starts a local web page that shows the suites of the project and their latest results. |
| [`lu mock doctor`](project.md#lucille-mock-doctor) | Checks that everything `lu mock` needs is in place (toolchain, config, optional Docker) and says what is missing. Retired: use `lu mock setup --check`. |
| [`lu mock setup`](project.md#lucille-mock-setup) | Checks the GnuCOBOL that the other commands compile with and, when there is none, says what to install. With Docker selected it builds the container. Safe to run again. |
| [`lu mock journal`](project.md#lucille-mock-journal) | Appends a note about a step to the project's journal (a log that an AI assistant or a person keeps). |
| [`lu mock clean`](project.md#lucille-mock-clean) | Removes the files `lu mock` wrote (journals, reports, build output). `--dry-run` only lists them. |
| [`lu mock skills`](project.md#lucille-mock-skills) | Installs the lucille AI skills (instructions for Claude Code, Codex and others) into a project or your home folder. |
| [`lu mock runner`](project.md#lucille-mock-runner) | Runs as a worker that picks up test jobs from a LegacyLens backend and reports the results back. |
| [`lu mock job`](jobs-and-apps.md#lucille-mock-job) | Runs a whole JCL job against sample data: utilities run for real, COBOL steps run with their mocks. |
| [`lu mock app`](jobs-and-apps.md#lucille-mock-app) | Describes an application as an ordered list of jobs (`app.toml`) and runs it end to end. `init` writes the file. |
| [`lu mock datasets`](jobs-and-apps.md#lucille-mock-datasets) | Generates the input datasets a program needs, one file per DD name, from its copybooks. |
| [`lu mock screens`](screens.md#lucille-mock-screens) | Runs a user session at a CICS terminal, screen by screen, against the real compiled programs. Needs GnuCOBOL. |

