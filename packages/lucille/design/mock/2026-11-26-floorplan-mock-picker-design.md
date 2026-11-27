# Pick-and-choose mocks from the floorplan (2026-11-26)

## Problem

Writing a `.cut` suite for a program starts with knowing what leaves it:
the subprograms it CALLs, the files it reads and writes, its DB2, CICS and
IMS statements, its console ACCEPTs. `lucille mock generate` mocks all of
them; `--real SUB.cbl` keeps one subprogram real and `--real-files` makes
every sequential file real, but nothing lists the choices first, there is
no way to keep *one* file real, and the floorplan, where a user already
looks at the program and its datasets, offers nothing. This note adds the
list, the per-file choice, and a panel on the served map that writes the
suite from a selection.

## The dependency list

`lucille mock dependencies PROGRAM [--json] [--copybook-path DIR ...]` prints
what the program depends on, one entry per thing a `.cut` can decide about,
not one per statement. The authority is `analysis.mock_surface` (the same
sites `collect --boundaries` lists, COPY expanded the same way); a new
`analysis/dependencies.py` groups the sites:

| kind | one entry per | shown | can be real |
|---|---|---|---|
| `call` | called program name (static CALL; MQ calls flagged `mq`) | sites, lines, paragraphs | when its source is found: the program's own folder first, then the project `source_root` (`project.discovery._programs_by_stem`, the rule `suites` uses); else the reason |
| `dyncall` | CALL identifier | the identifier (`mq` when it can only reach MQ) | no (the target is only known at run time; say so; an MQ-only one says MQ) |
| `file` | FD (a WRITE keyed by its record is filed under the FD, `ProgramLayoutIndex`) | DD / ASSIGN name, organization, operations (OPEN INPUT, READ, WRITE, ...), record names, partner files (`OPEN A B`: real together or not at all) | sequential and line-sequential files only (`dsl.real_file_suite.plan_real_files`); INDEXED / RELATIVE / SD give the reason |
| `sql`, `cics`, `dli` | statement (id `sql:<line>`) | the verb and tables (`ExecSQLStatement.tables`) or command, the `MOCK ...` header | no: the test run has no DB2, CICS or IMS |
| `accept` | target data name | the target | no: console input would hang the run |
| `initiate`, `generate`, `terminate` | report (or, for GENERATE, detail group) a Report Writer statement names: `INITIATE RPT-A RPT-B` is two entries | the verb (`operations`) | no: its `MOCK INITIATE` / `GENERATE` / `TERMINATE` stands in for the report file |

A statement id's line (`sql:<line>`) is the program file's own line, as in
`lines`, not the COPY-expanded one, so it does not change with the copybook
search path; a second statement mapped to the same line (two on one line,
or several from one copybook, which all map to the COPY statement) is
`sql:<line>.2`, `sql:<line>.3`, ... Partners are the files one OPEN or
CLOSE names together; a SORT / MERGE is keyed on its SD file alone, so its
USING / GIVING files are never partners.

Sites with `category None` (an unmockable SORT/MERGE shape, INVOKE, ...)
go in `unsupported` with their line and label, so the list never hides a
dependency the suite cannot cover. JSON (`version: 1`):

```json
{"version": 1, "program": "src/CUSTEXT.cbl", "programId": "CUSTEXT",
 "dependencies": [
  {"id": "call:CUSTFMT", "kind": "call", "name": "CUSTFMT", "sites": 2, "lines": [45, 61],
   "paragraphs": ["FORMAT-LINE"], "mq": false, "real": {"source": "CUSTFMT.cbl"}},
  {"id": "file:CUST-IN", "kind": "file", "name": "CUST-IN", "dd": "CUSTIN",
   "organization": "SEQUENTIAL", "operations": ["OPEN INPUT", "READ", "CLOSE"],
   "records": ["CUST-REC"], "partners": ["CUST-OUT"], "sites": 3, "lines": [33, 41, 58], "real": {}},
  {"id": "sql:50", "kind": "sql", "name": "UPDATE INVENTORY", "tables": ["INVENTORY"],
   "directive": "MOCK SQL \"UPDATE\"", "sites": 1, "lines": [50],
   "real": {"reason": "EXEC SQL is always mocked: the test run has no DB2"}}],
 "unsupported": [],
 "command": ["mock", "generate", "src/CUSTEXT.cbl", "--copybook-path", "src",
             "--real", "src/CUSTFMT.cbl", "--real-file", "CUST-IN", "--real-file", "CUST-OUT"],
 "problems": []}
```

`real` is `{}` when the entry may be kept real, `{"source": path}` for a
call (relative to the program's folder: the command joins it with that
folder), `{"reason": ...}` otherwise. `command` is the `generate` argv
(after `lucille`) that keeps every real-able entry real, with the
`--copybook-path` / `--extra-copybook-path` flags given to `dependencies`.
The text form is one line per entry, `{id:<24} {what} [{where}] -- {tail}`:

```
call:CUSTFMT             CALL CUSTFMT [line 50] -- real with --real src/CUSTFMT.cbl
```

and ends with that command, so a user can edit it down. Exit 0; 1 when the
program does not parse or a copybook is missing (the same messages
`generate` prints).

Where each fact comes from: the program's own text gives everything above.
The scan is not read by this command, so the CLI and the floorplan print
the same list; on the map, the panel adds what the scan knows and the
program cannot: the dataset name behind a DD (`graph.datasets` layouts,
keyed by program path and FD) and a link to the callee's card when its
source is on the map.

## The selection

The default is today's: everything mocked. A selection names what stays
real; nothing else changes.

* Command line: `--real SUB.cbl` (exists) for a call, and the new
  `--real-file FD` (repeatable) for one file. `--real-file` is
  `--real-files` restricted to the named files: `make_real_file_suite` gets
  only their plans, so each scenario's generated records for those files
  become `data/<PROG>/<n>-<FD>.dat` and `USE REAL FILE ... FROM`, and an
  output file gets its `EXPECT FILE`. The names are checked right after
  the parse, before the fixture bundle, by the list's own rules
  (`analysis.dependencies.real_file_refusal`): what `dependencies` shows as
  real-able is exactly what `--real-file` accepts. Refused with exit 2
  (usage), plain message: a name that is no file of the program, a file it
  never uses, a file the list keeps mocked (its reason), a file named
  without its partner, and `--per-paragraph` (as `--real-files` already
  is). `--real-file` with `--real-files` is refused before any parse, exit 1.
* JSON: a list of dependency ids kept real, `["call:CUSTFMT", "file:CUST-IN"]`.
  That is the request body the map sends; the server turns each id into the
  flags above, so there is one place that knows the flags.

Mock-only entries cannot be selected; the panel shows them checked and
locked with the reason.

## CLI surface

* New command path `mock dependencies` in `tests/cli/golden_commands.tsv`,
  an e2e case in `tests/cli/test_e2e_commands.py` (on `jobflow/src/CUSTEXT.cbl`),
  a line in `cli/parser.py`'s grouped epilog (Everyday), `cli/commands/dependencies.py`.
* `generate --real-file FD` (repeatable). No renames, no removed flags.

## The floorplan

Served map (`lucille floorplan serve`): a COBOL program's card gets a section
"Unit test with mocks" (`floorplan/ui/90-mock.js`, registered in
`page.LUCILLE_UI`). It loads the list on demand (one child process per click,
not at build time: parsing every program would slow `build` for nothing),
then shows the entries grouped as Calls, Files, DB2, CICS, IMS, Console,
each with its line and paragraph, the dataset name and callee card when the
map knows them, and a Mock / Real toggle (Real disabled with the reason
where it cannot be). A Scenarios select (happy, branches, all), a Generate
button, and the `lucille mock generate ...` command the selection stands for.
After generating: the `.cut` path written (as `generate` chose it:
`tests/<folder>/PROG.cut`, or beside the program), the test case count and
`generate`'s messages. "already exists" shows an Overwrite button
(`force: true`). The exported, offline map shows the two commands with
Copy buttons instead, as the Datasets panel does for mock data.

Endpoints, after `/api/mockdata`'s pattern (token and origin checks,
127.0.0.1, `_LIMITS`): `POST /api/mock/dependencies` `{program}` (5,000
bytes) and `POST /api/mock/generate` `{program, real: [ids], scenarios,
force}` (20,000 bytes). `program` must be a COBOL program on the map
(`graph.files`), else `{error}`; `scenarios` one of the three; every id
must come from a fresh `dependencies` run the server does first, so the
argv is built only from what it listed; a `.cut` is written only where
`generate` would write it. One mock child at a time per server (a lock), a
timeout of 120 s for the list and 600 s for generate (`--scenarios all`
builds fixtures), the child's last lines returned as `messages`, any
failure as `{error}`. The list's answer is the child's document (its
`command` argv) plus `realable`; the generate answer's `command` is the
command line that ran, shown on the page after the run. The page builds the
live command for the current picks itself, from the same entries.

## Layering

`lucille.workspace` must not import `lucille.mock`. The server runs
`lucille mock dependencies --json` and `lucille mock generate --json` as child
processes in the repository through `agents.lucille_command()` (the PATH's
`lucille`, the binary itself, or `python -P -m lucille`), in a new
`floorplan/mocks.py` that builds the argv, runs the child and shapes the
answer. Inside `lucille.mock`: `analysis/dependencies.py` only reads the
surface and the AST (the `analysis` layer); the CLI command resolves call
sources through `project.discovery` and file plans through
`dsl.real_file_suite`, which `cli` may import. No `.importlinter` baseline
line, no new runtime dependency.

## Tests

* `tests/mock/unit/test_dependencies.py`: grouping on a program with a
  static CALL, an MQ CALL, a dynamic CALL, two files sharing an OPEN, an
  INDEXED file, EXEC SQL and a console ACCEPT; source found beside the
  program, under `source_root`, or not at all; JSON and text output; the
  `--real-file` suite (one real file, its partner refused, an unknown name,
  with `--real-files`, with `--per-paragraph`), the written data files.
* `tests/cli/golden_commands.tsv` + `test_e2e_commands.py`: `mock dependencies`.
  `test_cli_friendliness.py` pins the epilog line.
* `tests/workspace/floorplan/test_floorplan_mock.py`: on the conftest repo
  plus a file-reading program: `MapServer.mock_dependencies` lists the
  calls and the file, refuses a path not on the map; `mock_generate`
  writes the `.cut` where `generate` would, refuses an unknown id and a bad
  `scenarios`, reports "already exists" then overwrites with `force`; the
  two endpoints over HTTP with the token and 403 without; the page carries
  `90-mock.js` and its CSP hash; the exported map shows commands only.
* OKF: `.okf/mock/cli.md` (`dependencies`, `--real-file`),
  `.okf/mock/analysis.md` (the grouping), `.okf/workspace/index.md` (the
  panel, `mocks.py`, the endpoints); `ai/skills/lucille-floorplan/SKILL.md`
  gets the panel in its walkthrough.

## Checked by hand

`examples/mock/oraclemix/src` (a JCL job whose CUSTEXT CALLs CUSTFMT and
reads and writes sequential files; PRTINQ with DL/I, SQL and a file through
its callees) and `examples/mock/invupdt` (files, SQL, MQ, ACCEPT): the list,
a generate keeping CUSTFMT and CUST-IN real, `lucille mock lint` on the result,
`lucille mock run` where GnuCOBOL is installed, and the panel in a browser.

## Out of scope

Keeping a dynamically CALLed program real from the list (it needs the
target's name; `USE REAL CALL` by hand still works); mocking some SQL /
CICS / DLI statements and not others; running the suite from the map
(needs GnuCOBOL; the panel shows the `lucille mock run` line); editing mock
bodies in the browser; an MCP tool for the list; the exported map doing
anything but showing the commands; computing the list at build time.
