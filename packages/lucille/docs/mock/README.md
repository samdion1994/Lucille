# COBOL unit tests (`lu mock`)

Write and run COBOL unit tests with the calls, files and SQL replaced by test data.

Run every example from `packages/lucille/` (the `mock` examples change into a sample folder first, as shown).

## Pages

- [Write and inspect tests](author-tests.md)
- [Run, debug and report](run-and-debug.md)
- [Install GnuCOBOL](install-gnucobol.md)
- [Project setup and housekeeping](project.md)
- [Jobs and applications](jobs-and-apps.md)
- [Test CICS and IMS screens end to end](screens.md)
- [Use case: run a whole application and record what executed](whole-app.md)

## Commands

`lu mock --help` describes six commands, the path from a program to tests that run:

| Command | What it does |
| --- | --- |
| [`lu mock`](author-tests.md#lu-mock) | Shows the six main verbs of `lu mock` and names the others. Every verb has its own `--help`. |
| [`lu mock setup`](project.md#lu-mock-setup) | Checks the GnuCOBOL that the other commands compile with and, when none is installed, downloads a pinned GnuCOBOL 3.2 tree on Linux (x64/arm64) and Windows or says what to install on macOS. With Docker selected it builds the container. `--check` only reports. Safe to run again. |
| [`lu mock init`](author-tests.md#lu-mock-init) | Writes a starter test file (`.cut`) for a program with generated data and recorded expected values (default `--scenarios happy`; `--scenarios branches` for one case per reachable branch). |
| [`lu mock run`](run-and-debug.md#lu-mock-run) | Compiles a program with its mocks and runs every test case. Needs GnuCOBOL ([Install GnuCOBOL](install-gnucobol.md)). |
| [`lu mock report`](run-and-debug.md#lu-mock-report) | Builds an HTML report (results, coverage, mutation score) for a suite. |
| [`lu mock app`](jobs-and-apps.md#lu-mock-app) | Describes an application as an ordered list of jobs (`app.toml`) and runs it end to end (`init` writes the file, `run` executes it, `diff` compares working-tree changes against a git base). |
| [`lu mock screens`](screens.md#lu-mock-screens) | Runs a user session at a CICS or IMS terminal, screen by screen, against the real compiled programs. Needs GnuCOBOL. |

## More commands

`lu mock --help` names these on one line. Each has its own `--help`.

| Command | What it does |
| --- | --- |
| [`lu mock generate`](author-tests.md#lu-mock-generate) | Generates a full test file for a program, with mocks for its calls, files and SQL. |
| [`lu mock lint`](author-tests.md#lu-mock-lint) | Checks a test file against the program: unknown names, unmocked calls, bad mock syntax. |
| [`lu mock suites`](author-tests.md#lu-mock-suites) | Lists the test suites (`.cut` files) found in the project and the program each one tests. |
| [`lu mock affected`](author-tests.md#lu-mock-affected) | Lists which suites to re-run after a source change: the suites whose program or copybooks changed. |
| [`lu mock mutate`](run-and-debug.md#lu-mock-mutate) | Mutation testing: changes the program in small ways and checks that the tests notice. `--list` shows the planned mutants. |
| [`lu mock job`](jobs-and-apps.md#lu-mock-job) | Runs a whole JCL job against sample data: utilities run for real, COBOL steps run with their mocks. |
| [`lu mock datasets`](jobs-and-apps.md#lu-mock-datasets) | Generates the input datasets a program needs, one file per DD name, from its copybooks. |
| [`lu mock carve`](jobs-and-apps.md#lu-mock-carve) | Cuts small standalone `.cut` tests out of a recorded job or app run (`--trace`). |
| [`lu mock dependencies`](author-tests.md#lu-mock-dependencies) | Lists what a program depends on and which of those a generated test can keep real. |
| [`lu mock explain`](run-and-debug.md#lu-mock-explain) | Explains a refusal code in plain words, with the fix. `--list` shows every code. |
| [`lu mock export`](author-tests.md#lu-mock-export) | Writes the instrumented program (with its test harness and mocks spliced in), adjusted for a fixed-format mainframe (z/OS) compile. |
| [`lu mock clean`](project.md#lu-mock-clean) | Removes the files `lu mock` wrote (journals, reports, build output). `--dry-run` only lists them. |
| [`lu mock skills`](project.md#lu-mock-skills) | Installs the lucille AI skills (instructions for Claude Code, Copilot and others) into a project or your home folder. |
| [`lu mock dashboard`](run-and-debug.md#lu-mock-dashboard) | Starts a local web page that shows the suites of the project and their latest results. |

## Commands for editors and tools

An editor, an assistant or a backend calls these. They run as before, but no help lists them.

| Command | What it does |
| --- | --- |
| [`lu mock fixtures`](author-tests.md#lu-mock-fixtures) | Prints the generated fixture bundle (test inputs) for a program as JSON. |
| [`lu mock debug`](run-and-debug.md#lu-mock-debug) | Starts a debugger session (Debug Adapter Protocol) on one test case, for an editor such as VS Code. |
| [`lu mock journal`](project.md#lu-mock-journal) | Appends a note about a step to the project's journal (a log that an AI assistant or a person keeps). |
| [`lu mock runner`](project.md#lu-mock-runner) | Runs as a worker that picks up test jobs from a LegacyLens backend and reports the results back. |

## Retired

These still run and say on stderr what replaced them.

| Command | What it does |
| --- | --- |
| [`lu mock collect`](author-tests.md#lu-mock-collect) | Lists the test cases of a suite without running them. Retired: use `lu mock suites --cases`. |
| [`lu mock doctor`](project.md#lu-mock-doctor) | Checks that everything `lu mock` needs is in place (toolchain, config, optional Docker) and says what is missing. Retired: use `lu mock setup --check`. |
