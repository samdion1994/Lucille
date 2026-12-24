# lu mock options reference

Every `lu mock` command and its main flags, and every directive of the
`.cut` test file. Each command's `--help` is the full, current list of its
flags; this page names the ones most runs need. For internals see the
[OKF bundle](../../.okf/mock/index.md), in particular
[`.okf/mock/cli.md`](../../.okf/mock/cli.md) and
[`.okf/mock/dsl.md`](../../.okf/mock/dsl.md).

## Contents

- [The commands](#the-commands)
- [Main commands](#main-commands): `setup`, `init`, `run`, `report`, `app`, `screens`
- [More commands](#more-commands)
- [Commands for editors and tools](#commands-for-editors-and-tools)
- [Flags most commands share](#flags-most-commands-share)
- [Project config file](#project-config-file)
- [The `.cut` file: directives and options](#the-cut-file-directives-and-options)
- [Environment variables](#environment-variables)

## The commands

```bash
lu mock <command> [options]
lu mock <command> --help
```

`lu mock --help` describes the six main commands and names the others on
one line. Every command still runs, listed or not; the ones not listed are
for editors and tools, or retired in favour of a flag of another command.
With no command, `lu mock` prints the help and exits with status 2.

| Kind | Commands |
|---|---|
| Main (described in `--help`) | `setup`, `init`, `run`, `report`, `app`, `screens` |
| More (named in `--help`) | `generate`, `lint`, `suites`, `affected`, `mutate`, `job`, `datasets`, `carve`, `dependencies`, `explain`, `export`, `clean`, `skills`, `dashboard` |
| Editors and tools (not listed) | `fixtures`, `debug`, `journal`, `runner` |
| Retired (not listed, still run) | `doctor` (use `setup --check`), `collect` (use `suites --cases`) |

Commands that compile (`run`, `report --execute`, `mutate`, `debug`, `job`,
`app run`, `screens`) need GnuCOBOL: see [Install GnuCOBOL](../../docs/mock/install-gnucobol.md)
and [Environment variables](#environment-variables). The others only read
source.

## Main commands

### `lu mock setup`

Checks the GnuCOBOL the other commands compile with and, when none is
installed, downloads a pinned GnuCOBOL 3.2 tree on Linux (x64/arm64,
with `gcc` on `PATH`) and Windows or says what to install on macOS;
with Docker selected it builds the container.

| Flag | Effect |
|---|---|
| `--check` | Report readiness only (toolchain, config file); changes nothing. Replaces `lu mock doctor` |
| `--json` | With `--check`: one JSON document |
| `--rebuild` | Re-download a pinned native tree (when no system `cobc` is used) or rebuild the Docker image |

### `lu mock init PROGRAM`

Writes a first `.cut` suite for a program, with mocks for its calls, files,
SQL and CICS, and recorded assertions.

| Flag | Effect |
|---|---|
| `-o, --output FILE` | Where to write (default `tests/<folder>/<program>.cut`) |
| `--name NAME` | A second suite for the program: `<program>.<NAME>.cut` |
| `--scenarios {happy,branches,all}` | How many cases to generate (default `happy`) |
| `--seed SEED` | Reproducible generated data |
| `--force` | Overwrite an existing `.cut` |

### `lu mock run [PROGRAM]`

Splices the mocks into the program, compiles it and runs every case. With
no program it runs every `.cut` under the folder (or the config's
`test_root`). Exit 0: every selected case passed; 1: a case failed or the
suite could not run; 2: a bad command line or `--baseline` file.

| Flag | Effect |
|---|---|
| `--cut FILE` | The suite (default: the `.cut` beside the program) |
| `--case NAME`, `--tag TAG` | Run only these cases (repeatable) |
| `--junit-xml FILE`, `--json-report FILE`, `--json` | Reports for CI and tools |
| `--coverage`, `--coverage-json FILE`, `--coverage-out FILE`, `--coverage-fail-under PCT` | Line coverage (`--coverage-out` and `--coverage-json` imply `--coverage`) |
| `--branch-coverage FILE`, `--boundary-coverage FILE`, `--boundary-coverage-fail-under PCT` | Branch and boundary coverage |
| `--trace`, `--trace-json FILE` | The executed path |
| `--record-expectations` | Turn each `*> STUB EXPECT` into a real `EXPECT` with the value the run produced |
| `--record-baseline FILE`, `--baseline FILE`, `--baseline-json FILE` | Record behaviour, then compare a changed program with it |
| `--signs {native,mainframe}` | How signed zoned data in mock records is encoded |
| `--timeout SECONDS` | Per-run limit (default 30) |
| `--keep-sandbox`, `-v` | Keep the build folder; say where the instrumented source is |

### `lu mock report PROGRAM`

One HTML page (and JSON) for a program and its suite: every analysis step,
a proof level per case, and the findings. It reads saved results unless
asked to run.

| Flag | Effect |
|---|---|
| `--cut FILE`, `-o FILE`, `--json-report FILE` | Suite and output paths (default under `.lucille/`) |
| `--execute` | Run the suite with coverage now |
| `--mutate` | Run mutation testing now (slower) |
| `--rerun` | With `--execute`/`--mutate`: ignore saved results |
| `--run-json`, `--coverage-json`, `--mutation-json FILE` | Read earlier `run` / `mutate` reports |
| `--mainframe-output DIR` | z/OS outputs of an exported run: matching cases reach "Mainframe-confirmed" |
| `--journal FILE` | Assistant journal to include |
| `--mutation-threshold PCT` | Mutation score a suite needs (default 80) |

### `lu mock app <action>`

A batch application as an ordered list of jobs in `app.toml`, run end to
end with real files.

| Action | Effect and main flags |
|---|---|
| `app init [ROOT]` | Write `app.toml` and the outside inputs. `--order JOB,...` or `--scheduler FILE` sets the run order; `--data DIR` copies real data in (`--mask-pii`, `--subset N`); `--ddl`, `--db-seed`, `--dbd`, `--psb`, `--ims-data` configure real persistent DB2/IMS databases; `--rows`, `--seed`, `--signs` |
| `app run [APP]` | Run every job. `--record` writes the expected datasets (and `DB2.<TABLE>.json` / `IMS.<DBD>.seg` snapshots); `--job JOB` runs only some; `--trace DIR` records what executed (for `carve`); `--json-report FILE` |
| `app diff` | Run the jobs a change can reach at `--base` (default `HEAD`) and now, and compare their datasets. `--all-jobs`, `--json`, `--hook` |

### `lu mock screens FILE.screens`

A user session at a CICS or IMS terminal, turn by turn, against the real
compiled programs.

| Flag | Effect |
|---|---|
| `--copybook-path DIR` | Added to the file's `COPYBOOKS` |
| `--show-screens` | Print the screen after every turn |
| `--save-data DIR` | Write the test data as the session left it |
| `--signs {native,mainframe}`, `--timeout SECONDS`, `--keep-sandbox`, `--json` | As for `run` |

## More commands

`lu mock --help` names these without a description; each has its own
`--help`.

| Command | What it does | Compiles? |
|---|---|---|
| `generate PROGRAM` | A starter `.cut` without running it: `--per-paragraph`, `--with-data` (default), `--fill CUT` adds missing MOCK blocks, `--real SUB.cbl`, `--real-files`, `--rows`, `--placeholder`, `--json` | no |
| `lint [PROGRAM\|CUT]` | Every static refusal check on a program and its suite; exit 1 on a refusal | no |
| `suites [PROGRAM]` | Which program each suite tests; `--cases` lists their cases (replaces `collect`) | no |
| `affected` | Run the suites a change to programs or copybooks can break; `--hook` for Claude Code | yes |
| `mutate PROGRAM` | Mutation testing; `--list` plans only, `--fail-under PCT`, `--jobs N`, `--json-report FILE` | yes |
| `job JCL` | Run one JCL job on real files (and optional real DB2/IMS via `--ddl`, `--db-seed`, `--dbd`, `--psb`, `--ims-data`) and compare its datasets/snapshots with `--expected`; `--record`, `--generate-inputs`, `--trace DIR` | yes |
| `datasets TARGET...` | Write every dataset a program or job reads, from its copybooks | no |
| `carve PROGRAM` | Cut standalone `.cut` tests from a `--trace` / `--trace-dir` of a job or app run | no |
| `dependencies PROGRAM` | What a program depends on and what `generate` can keep real | no |
| `explain CODE` | What a refusal code means and how to fix it; `--list` | no |
| `export PROGRAM` | The instrumented source, adjusted for a z/OS compile | no |
| `clean` | Remove the reports and saved results under `.lucille/`; `--all` journals too, `--dry-run` | no |
| `skills <action>` | Install the packaged agent skills (`install`, `plugin`, `mode`) | no |
| `dashboard` | A local page: toolchain readiness, report results, skills installed | no |

## Commands for editors and tools

They run as before; no help lists them.

| Command | Caller |
|---|---|
| `fixtures PROGRAM` | Editors: the fixture bundle (scenarios, mock data) as JSON |
| `debug PROGRAM --case NAME` | Editors: a Debug Adapter Protocol session on one case |
| `journal` | Assistants: append a step to a suite's journal for `report` |
| `runner` | A LegacyLens backend: claim change-impact jobs and report back |
| `collect` | Retired for people (`suites --cases`); editors still call `collect --json --boundaries` |

## Flags most commands share

- `--copybook-path DIR` (repeatable) replaces the config's `copybook_path`
  list; `--extra-copybook-path DIR` is searched after it, so a tool can add
  folders without dropping the project's own.
- `--config FILE` reads that config file; `--no-config` reads none.
- `--format {text,json}` / `--json` where a command has JSON output. The
  JSON of `lint`, `generate` and `run --json` is one document on stdout,
  also on failure.

## Project config file

State the usual flags once in `lucille.toml` at the project root (or under
`[tool.lucille]` in `pyproject.toml`). `[cobol.project]` holds what every
command shares; `[mock]` holds `lu mock`'s own keys and overrides it key by
key.

```toml
[cobol.project]
copybook_path = ["copybooks", "shared/copybooks"]
seed = 42

[mock]
test_root = "tests"
ai_mode = "guided"
```

| Key | Effect |
|-----|--------|
| `copybook_path` | Default for `--copybook-path` |
| `seed` | Default for `--seed` |
| `test_root` | Where `run` and `lint` with no arguments look for `.cut` files |
| `ai_mode` (`hands-on`, `guided`, `hands-off`) | How much the packaged AI skill checks in |

The nearest file, searched from the current folder up, wins; its paths
resolve against the file itself. A flag always beats the file, and the file
beats the built-in default. An unknown key is an error naming the file.
`lu mock setup --check` lists every file that contributed. The old
`mockymock.toml`, `[tool.mockymock]` and `cobol.yml` are no longer read:
`lu config migrate` moves them into `lucille.toml`.

## The `.cut` file: directives and options

The `.cut` file is a small DSL, not YAML/JSON/TOML — it's the other place
you "configure" lu mock: which boundaries to mock, what data to move in
first, which paragraph to run, and what to assert afterward. Full grammar
in [`.okf/mock/dsl.md`](../../.okf/mock/dsl.md); this section is the practical
cheat-sheet.

### Top-level shape

```
TESTSUITE "<name>"

[ PROVIDER <name>
      HEADER <col>, ...
      ROW <value>, ... ]*

[ BEFORE-ALL
      MOCK ... END-MOCK
  END-BEFORE ]

[ BEFORE-EACH
      MOCK ... END-MOCK
  END-BEFORE ]

TESTCASE "<name>" [ TAGS "<tag>" ... ] [ USING PROVIDER <name> ]
    [ MOCK <category> <key> ... END-MOCK ]*
    [ MOVE <value> TO <target> ]*
    PERFORM <paragraph> [ THRU|THROUGH <paragraph> ]
    [ EXPECT <data-name> TO BE <value> ]*
    [ VERIFY [<category>] <key> WAS CALLED|PERFORMED <expectation> ]*
```

Rules that matter in practice:

- Exactly one `TESTSUITE` per file, at most one `BEFORE-ALL` and one
  `BEFORE-EACH`, exactly one `PERFORM` per `TESTCASE`.
- Every keyword is case-sensitive uppercase, **except** `END-MOCK`/
  `END-BEFORE` (case-insensitive, optional trailing period — `end-mock.`
  is fine).
- Paragraph, section and bare key names are not keywords: as in COBOL, any
  case works (`PERFORM read-one` finds `READ-ONE`). Quoted keys
  (`MOCK CALL "X"`, SQL/CICS/DLI text) are matched exactly as written.
- Lines starting with `*>` are comments outside a `MOCK` body; inside a
  body they pass through as ordinary COBOL comments.

### `TESTSUITE "<name>"`

One per file. The suite's display name.

### `TESTCASE "<name>" [TAGS "<tag>" ...] [USING PROVIDER <name>]`

One test case. Options:

- `TAGS "<tag>" ["<tag>" ...]` — attaches selection tags, used by
  `run --tag` and shown in `collect`'s output. Purely for selection; no
  runtime effect. It may also follow `USING PROVIDER <name>`; give it once.
- `USING PROVIDER <name>` — binds this case as a template that gets
  expanded once per row of the named `PROVIDER` block (see below).

### `MOCK <category> <key> ... END-MOCK`

Declares what happens when the program reaches one boundary. Two key
syntaxes, split by category:

| Category | Key syntax | Example |
|---|---|---|
| `CALL` (static) | quoted literal | `MOCK CALL "DISCRATE"` |
| `CALL` (dynamic, called through a variable) | bare identifier | `MOCK CALL WS-PGM-NAME` |
| `MQ` (sugar for `CALL`) | quoted literal | `MOCK MQ "MQPUT"` |
| `SQL`, `CICS`, `DLI` | quoted literal (prefix of the statement text) | `MOCK SQL "UPDATE INVENTORY"` |
| `OPEN`, `CLOSE`, `READ`, `WRITE`, `REWRITE`, `DELETE`, `START`, `UNLOCK` | bare file/record name | `MOCK OPEN INV-FILE`, `MOCK WRITE RPT-REC` |
| `ACCEPT` | bare data-name | `MOCK ACCEPT WS-CONFIRM` |
| `PARAGRAPH`, `SECTION` | bare paragraph/section name | `MOCK PARAGRAPH CALC-TOTALS` |

The body between `MOCK` and `END-MOCK` is free-form COBOL, spliced in
verbatim when that boundary is reached (typically `MOVE` statements
setting return codes, SQLCODE, or output fields):

```
MOCK CALL "DISCRATE"
    MOVE 0.15 TO WS-DISCOUNT-RATE
END-MOCK
```

`PARAGRAPH`/`SECTION` mocks replace the whole body of that paragraph or
section, letting you isolate a caller from its own collaborators.

#### `ROWS` — multi-row cursor sugar (`SQL` and `READ` only)

For a `SQL` cursor `FETCH` loop or a sequential `READ` loop that should
return a fixed sequence of rows and then signal exhaustion:

```
MOCK SQL "FETCH CUST_CURSOR" ROWS
    ( CUST-NAME = "ALICE", CUST-BAL = 100.00 )
    ( CUST-NAME = "BOB",   CUST-BAL = 250.50 )
END-MOCK
```

```
MOCK READ INV-FILE ROWS
    ( INV-QTY = 5 )
    ( INV-QTY = 12 )
    TERMINAL ( WS-EOF = "Y" )
END-MOCK
```

- Each `( FIELD = value, ... )` group is one row, returned in order on
  successive calls.
- `TERMINAL ( FIELD = value, ... )` (`READ` only, optional, at most one)
  sets the fields for the rows-exhausted branch. If your loop guard is a
  flag set by the program's own `AT END` clause (not the file status), put
  that flag's `MOVE` here too, or the loop will never terminate.
- `SQL`'s exhausted branch is fixed (`SQLCODE = 100`, DB2's "not found"
  code) and needs no `TERMINAL` group.
- `ROWS` is valid on `SQL`, `READ`, `RETURN`, `CALL` (static or dynamic),
  `MQ`, `DLI`, `CICS` and `ACCEPT`; using it elsewhere is a parse error.

##### Rows from a CSV file: `FROM CSV "<file.csv>"`

A `ROWS` block can read its rows from a CSV file instead of, or as well
as, inline `( ... )` rows. The CSV's first row names the fields; every
later row is one call's row. The path is relative to the `.cut` file.

```
MOCK READ CUST-FILE ROWS
    FROM CSV "data/customers.csv"
END-MOCK
```
```
CUST-ID,CUST-NAME,CUST-BAL
1001,SMITH,100.50
1002,"O'BRIEN, JR",-20.25
```

Cells are plain data, not COBOL literals: lu mock writes each one the
way its field's PICTURE needs it (text is quoted, numbers are not, an
empty cell is `SPACES` or `0`, a level-88 takes `TRUE`/`FALSE`, and
`SPACES`, `ZEROS`, `HIGH-VALUES`, `LOW-VALUES` pass as they are).
Inline rows and `FROM CSV` lines can be mixed in one block, and the rows
keep the order they are written in. `TERMINAL` stays inline.

A cell its field cannot hold is refused (`CSV_ROWS_INVALID`) instead of
being cut by a `MOVE`: text longer than the field, a number with too many
integer or decimal digits, a negative number for an unsigned field. So is
a missing file, a header naming a field the program does not declare, and
a row with more or fewer cells than the header. The message names the
`.cut` line and the CSV line.

A `MOCK READ` can also take a CSV **without** a header, `FROM CSV
"<file.csv>" BY POSITION`: column 1 sets the record's first elementary
field, column 2 the second, and so on through any groups, the way a dump of
the file lays them out. FILLER is not a column. It is refused for a file
with several record layouts, a record holding a table (OCCURS) or a
REDEFINES, and a field whose name the program declares more than once.

```
MOCK READ CUST-FILE ROWS
    FROM CSV "data/customers-dump.csv" BY POSITION
END-MOCK
```
```
1001,SMITH,100.50
1002,"O'BRIEN, JR",-20.25
```

### `USE REAL CALL "<program>" FROM "<path>"`

Runs the real subprogram instead of mocking the CALL. The program is
compiled from `<path>` (relative to the `.cut` file) into the same test
binary, and the suite's `MOCK`s answer its own boundaries too: a
`MOCK SQL` whose text matches an `EXEC SQL` inside the subprogram answers
it there, and its body names the subprogram's data. Allowed in a
`TESTCASE`, `BEFORE-EACH` or `BEFORE-ALL`; a `MOCK CALL` of the same
program in a `TESTCASE` overrides a shared `USE REAL CALL`.

```
BEFORE-EACH
    USE REAL CALL "PAYCALC" FROM "PAYCALC.cbl"
END-BEFORE
TESTCASE "prices one employee"
    MOCK SQL "SELECT HOURLY_RATE"
        MOVE 20.00 TO WS-RATE
    END-MOCK
    PERFORM 0000-MAIN
    VERIFY CALL "PAYCALC" WAS CALLED ONCE
```

- Every boundary of the subprogram must be mocked in every case that
  makes it real, or `run`/`lint` refuse with the `MOCK` to add.
- Its PROGRAM-ID must be the CALL's literal (`REAL_PROGRAM_ID_MISMATCH`).
- Each case starts the subprogram fresh (`CANCEL` between cases).
- `VERIFY CALL` counts the real calls.
- Static `CALL "literal"` only. `debug`, `export` and `mutate` do not
  support these suites yet.

### `MOVE <value> TO <target>`

Sets up working-storage before the test runs, evaluated in file order (a
later `MOVE` to the same target wins, same as COBOL):

```
MOVE 100 TO WS-ORDER-QTY
MOVE "ACTIVE" TO WS-STATUS
```

### `PERFORM <paragraph> [THRU|THROUGH <paragraph>]`

The entry point for the test case — exactly one per `TESTCASE`:

```
PERFORM MAIN-PROCESS
PERFORM VALIDATE-INPUT THRU VALIDATE-INPUT-EXIT
```

### `EXPECT <data-name> TO BE <value>`

An assertion checked after `PERFORM` returns:

```
EXPECT WS-TOTAL-QTY TO BE 10
EXPECT WS-TABLE(1, 2) TO BE "Y"
```

Subscripts (`FIELD(1, 2)` or `FIELD(1:5)` reference modification) are
supported for both the data-name and the `MOVE` target above; qualified
names (`FIELD OF RECORD`) are not.

### `VERIFY [<category>] <key> WAS CALLED|PERFORMED <expectation>`

Asserts how many times a boundary was reached, or (see Ordering below)
the order two boundaries ran in. `CALLED` and `PERFORMED`
are interchangeable. `<expectation>` is one of:

| Expectation | Meaning |
|---|---|
| `ONCE` | Exactly one call. |
| `NEVER` | Zero calls. |
| `AT LEAST ONCE` | One or more calls. |
| `<n> TIMES` | Exactly `n` calls. |

```
VERIFY READ INV-FILE WAS PERFORMED 3 TIMES
VERIFY WRITE RPT-REC WAS PERFORMED NEVER
VERIFY CALL "DISCRATE" WAS CALLED ONCE
```

A bare `VERIFY "X" WAS CALLED ...` with no category keyword defaults to
`CALL` (kept for backward compatibility).

#### Counting a real paragraph: `VERIFY PARAGRAPH|SECTION <name>` without a MOCK

A `VERIFY PARAGRAPH` or `VERIFY SECTION` in a test case that does not mock
it counts how often the real paragraph or section was entered: a PERFORM,
a fall-through or a GO TO. Its body runs as written. Use it to prove a case
took the branch it is about:

```
TESTCASE "a rejected order takes the reject path"
    MOVE "X" TO ORD-STATUS
    PERFORM 2000-VALIDATE
    VERIFY PARAGRAPH 2100-REJECT WAS PERFORMED ONCE
    VERIFY PARAGRAPH 2200-ACCEPT WAS PERFORMED NEVER
```

Every count and ordering form works (`ONCE`, `NEVER`, `AT LEAST ONCE`,
`<n> TIMES`, `BEFORE` / `AFTER`). Refused: a name the program does not
declare or declares twice (`UNRESOLVED_PROBE_TARGET`), a header that shares
its line with code (`PROBE_HEADER_LAYOUT`), a paragraph another case of
the suite mocks (`PROBE_ON_MOCKED_TARGET`), and a paragraph the program
ALTERs (`PROBE_ON_ALTERED_PARAGRAPH`: it must stay one GO TO sentence).


To count entries into one IF / EVALUATE arm, name it with `VERIFY BRANCH
"<PARAGRAPH>@<line>[:<column>]/<arm>" WAS TAKEN <expectation>`, the arm
being `THEN`, `ELSE`, `WHEN <n>` (the nth WHEN, stacked WHENs counting as
one) or `WHEN OTHER`. The line (and column) is the IF's or EVALUATE's own,
as lu cobol numbers it, which is how generated branch cases are named:

```
VERIFY BRANCH "2000-VALIDATE@60/ELSE" WAS TAKEN ONCE
VERIFY BRANCH "2100-ROUTE@82:5/WHEN 2" WAS TAKEN NEVER
```

The count goes on a line in front of the arm's first statement, so that
statement must start a line of its own (not `ELSE MOVE ...` or `WHEN 1
PERFORM ...`), and an arm with no statement cannot be counted. A branch
that cannot be counted, or is no longer there because the program changed
since the suite was written, does not stop the run: `lint` and `run` print
a note, and that VERIFY fails with `got no such branch: <reason>`.

`lu mock generate --scenarios branches|all` writes `VERIFY BRANCH "<arm>"
WAS TAKEN AT LEAST ONCE` in each branch case lu cobol verified (or, when
the arm's first statement shares a line, `VERIFY PARAGRAPH <target> WAS
PERFORMED AT LEAST ONCE` for each paragraph the arm PERFORMs), so a case
whose data does not reach its arm fails instead of passing. Each such line
ends in `*> reach check`. `run --record-expectations`, which fills and greens
a generated suite, turns a reach check that failed into a `*> NOTE: this case
never reached the arm it is named for ...` line, so the recorded suite plays
green and the finding stays in the file; a hand-written VERIFY is never
demoted.

#### Ordering: `VERIFY <a> WAS CALLED BEFORE|AFTER <b>`

Asserts the order two mocked boundaries ran in. `<b>` is named the way a
`VERIFY` names its own key (`READ INV-FILE`, `CALL "AUDIT"`, `SQL
"UPDATE"`, a bare `"X"` for a static `CALL`), and both sides need a
`MOCK` in the test case.

| Phrase | Passes when |
|---|---|
| `<a> WAS CALLED BEFORE <b>` | the first `<a>` ran before the first `<b>` |
| `<a> WAS CALLED AFTER <b>` | the last `<a>` ran after the last `<b>` |

Either side never called fails. Like a count `VERIFY`, only the calls of
the test case's own `PERFORM`s count, not a `BEFORE-EACH` hook's.

```
VERIFY OPEN INV-FILE WAS CALLED BEFORE READ INV-FILE   *> no READ before the OPEN
VERIFY CLOSE INV-FILE WAS CALLED AFTER WRITE INV-REC   *> no WRITE after the CLOSE
VERIFY SQL "COMMIT" WAS CALLED AFTER SQL "UPDATE"      *> commit the last update
```

A failure reports each side's place in the case's call order (`0` =
never called):

```
VERIFY OPEN INV-FILE WAS CALLED BEFORE READ INV-FILE, got first OPEN INV-FILE at call 2, first READ INV-FILE at call 1 (0 = never called)
```

### `FILE-STATUS IS <mnemonic-or-"code">`

Usable once, inside a `MOCK OPEN|CLOSE|READ|DELETE|START|UNLOCK` body
(not `WRITE`/`REWRITE`). Sets the file-status field lu mock generates
for that file.

| Mnemonic | File status code |
|---|---|
| `SUCCESS` | `00` |
| `END-OF-FILE` | `10` |
| `DUPLICATE-KEY` | `22` |
| `RECORD-NOT-FOUND` | `23` |
| `FILE-NOT-FOUND` | `35` |
| `ALREADY-OPEN` | `41` |
| `NOT-OPEN` | `42` |
| `NO-CURRENT-RECORD` | `43` |

A quoted two-character code also always works, e.g. `FILE-STATUS IS "92"`.
Every eligible category gets an implicit `MOVE "00"` (success) before its
own body automatically, whether or not `FILE-STATUS IS` is used — you
only need this directive to signal something *other* than success.

The status also picks which of the program's own clause bodies run after
the mock: `END-OF-FILE` runs `AT END`, `RECORD-NOT-FOUND` (any `2x`) runs
`INVALID KEY`, and success runs `NOT AT END` / `NOT INVALID KEY`. A mocked
`CALL` runs `NOT ON EXCEPTION` unless its body does `MOVE "EX" TO
UT-MOCK-STATUS`. See "A mock replaces the statement, not its clauses" in
the `.cut` DSL reference for the full rules and the cases where a clause
body cannot run and is left out.

```
MOCK OPEN INV-FILE
    FILE-STATUS IS FILE-NOT-FOUND
END-MOCK
```

### `BEFORE-ALL` / `BEFORE-EACH ... END-BEFORE`

Shared `MOCK` directives, declared once and applied to every `TESTCASE` in
the suite — useful when most cases need the same boundary mocked the same
way, with only a few needing to override it. Precedence on a collision is
`TESTCASE`'s own mock > `BEFORE-EACH` > `BEFORE-ALL`. The two blocks
differ *only* in that precedence — there's no timing difference despite
the xUnit-style names.

```
BEFORE-EACH
    MOCK OPEN INV-FILE
    END-MOCK
END-BEFORE

TESTCASE "override for one case"
    MOCK OPEN INV-FILE
        FILE-STATUS IS FILE-NOT-FOUND
    END-MOCK
    ...
```

### `PROVIDER <name>` / `HEADER` / `ROW` — parameterized test cases

Runs the same `TESTCASE` body once per row of a data table, substituting
`{ColumnName}` placeholders into that case's `MOVE` and `EXPECT` values
only (mock bodies, `PERFORM` target, and `VERIFY` stay identical across
every row):

```
PROVIDER StateCodes
    HEADER State, ExpectedRegion
    ROW "NY", "NORTHEAST"
    ROW "CA", "WEST"
    ROW "TX", "SOUTH"

TESTCASE "region lookup" USING PROVIDER StateCodes
    MOVE "{State}" TO WS-STATE-CODE
    PERFORM LOOKUP-REGION
    EXPECT WS-REGION TO BE "{ExpectedRegion}"
```

This expands into three ordinary test cases, named
`"region lookup [row 1: NY]"`, etc.

A placeholder inside a quoted literal gets the row value's text without
its quotes, so `"{State}"` is `"NY"` whether the row says `"NY"` or `NY`,
and a value can be embedded in a longer literal: `EXPECT WS-MSG TO BE
"Region: {ExpectedRegion}"`. A placeholder outside quotes gets the row
value exactly as written (`MOVE {State}` needs `ROW "NY"`, or a number or
data-name).

A comma between two digits is read as a decimal comma, not a separator,
for programs with `DECIMAL-POINT IS COMMA`: `ROW 100,5, 125,62` has two
values. Separate values with a comma and a space. `PROVIDER` must be declared before any
`TESTCASE` that references it.

### `*> STUB EXPECT <data-name> [-- <note>]`

Not new grammar — an ordinary `*>` comment convention. Write it where a
real `EXPECT` would go, for a field whose correct value you don't know
yet:

```
TESTCASE "computes total"
    MOCK READ INV-FILE
        MOVE 5 TO INV-QTY
    END-MOCK
    PERFORM MAIN-PROCESS
    *> STUB EXPECT WS-TOTAL-QTY -- computed in CALC-TOTALS
```

Run `lu mock run ... --record-expectations` to turn every such stub into
a real `EXPECT <name> TO BE <value>` line, filled in with the value the
program actually produced.

## Environment variables

| Variable | Effect |
|---|---|
| `LUCILLE_MOCK_GNUCOBOL_HOME` | A GnuCOBOL install to compile with, before any `cobc` on `PATH` |
| `LUCILLE_MOCK_TOOLCHAIN` | `auto` (default): native GnuCOBOL when one is found or can be downloaded (with a C compiler on `PATH` for non-Windows trees), else Docker; `native` or `docker` forces one (`docker`: the `lucille-cobc` container) |

`lu mock --help` states the full search order.
