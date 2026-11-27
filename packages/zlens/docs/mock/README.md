# COBOL unit tests (`zlens mock`)

Write and run COBOL unit tests with the calls, files and SQL replaced by test data.

Run every example from `packages/zlens/` (the `mock` examples change into a sample folder first, as shown).

## Pages

- [Write and inspect tests](author-tests.md)
- [Run, debug and report](run-and-debug.md)
- [Project setup and housekeeping](project.md)
- [Jobs and applications](jobs-and-apps.md)

## Commands

| Command | What it does |
| --- | --- |
| [`zlens mock`](author-tests.md#zlens-mock) | Shows the verbs of `zlens mock`. Every verb has its own `--help`. |
| [`zlens mock init`](author-tests.md#zlens-mock-init) | Writes a starter test file (`.cut`) for a program, with one test case per branch it can reach. |
| [`zlens mock generate`](author-tests.md#zlens-mock-generate) | Generates a full test file for a program, with mocks for its calls, files and SQL. |
| [`zlens mock lint`](author-tests.md#zlens-mock-lint) | Checks a test file against the program: unknown names, unmocked calls, bad mock syntax. |
| [`zlens mock collect`](author-tests.md#zlens-mock-collect) | Lists the test cases of a suite without running them. |
| [`zlens mock dependencies`](author-tests.md#zlens-mock-dependencies) | Lists what a program depends on and which of those a generated test can keep real. |
| [`zlens mock suites`](author-tests.md#zlens-mock-suites) | Lists the test suites (`.cut` files) found in the project and the program each one tests. |
| [`zlens mock affected`](author-tests.md#zlens-mock-affected) | Lists which suites to re-run after a source change: the suites whose program or copybooks changed. |
| [`zlens mock fixtures`](author-tests.md#zlens-mock-fixtures) | Prints the generated fixture bundle (test inputs) for a program as JSON. |
| [`zlens mock export`](author-tests.md#zlens-mock-export) | Writes a copy of the program that compiles on the mainframe, with the test harness taken out. |
| [`zlens mock run`](run-and-debug.md#zlens-mock-run) | Compiles a program with its mocks and runs every test case. Needs GnuCOBOL (see `mock setup`). |
| [`zlens mock debug`](run-and-debug.md#zlens-mock-debug) | Starts a debugger session (Debug Adapter Protocol) on one test case, for an editor such as VS Code. |
| [`zlens mock report`](run-and-debug.md#zlens-mock-report) | Builds an HTML report (results, coverage, mutation score) for a suite. |
| [`zlens mock mutate`](run-and-debug.md#zlens-mock-mutate) | Mutation testing: changes the program in small ways and checks that the tests notice. `--list` shows the planned mutants. |
| [`zlens mock explain`](run-and-debug.md#zlens-mock-explain) | Explains a refusal code in plain words, with the fix. `--list` shows every code. |
| [`zlens mock dashboard`](run-and-debug.md#zlens-mock-dashboard) | Starts a local web page that shows the suites of the project and their latest results. |
| [`zlens mock doctor`](project.md#zlens-mock-doctor) | Checks that everything `zlens mock` needs is in place (toolchain, config, optional Docker) and says what is missing. |
| [`zlens mock setup`](project.md#zlens-mock-setup) | Installs or checks the GnuCOBOL that the other commands compile with. Safe to run again. |
| [`zlens mock journal`](project.md#zlens-mock-journal) | Appends a note about a step to the project's journal (a log that an AI assistant or a person keeps). |
| [`zlens mock clean`](project.md#zlens-mock-clean) | Removes the files `zlens mock` wrote (journals, reports, build output). `--dry-run` only lists them. |
| [`zlens mock skills`](project.md#zlens-mock-skills) | Installs the zlens AI skills (instructions for Claude Code, Codex and others) into a project or your home folder. |
| [`zlens mock runner`](project.md#zlens-mock-runner) | Runs as a worker that picks up test jobs from a LegacyLens backend and reports the results back. |
| [`zlens mock job`](jobs-and-apps.md#zlens-mock-job) | Runs a whole JCL job against sample data: utilities run for real, COBOL steps run with their mocks. |
| [`zlens mock app`](jobs-and-apps.md#zlens-mock-app) | Describes an application as an ordered list of jobs (`app.toml`) and runs it end to end. `init` writes the file. |
| [`zlens mock datasets`](jobs-and-apps.md#zlens-mock-datasets) | Generates the input datasets a program needs, one file per DD name, from its copybooks. |

