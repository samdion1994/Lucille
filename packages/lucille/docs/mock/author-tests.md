# Write and inspect tests

Create, lint and list test files. Run these from `examples/mock/custprog`, which holds a program (`CUSTPROG.cbl`) and its test file (`CUSTPROG.cut`).

[Back to the COBOL unit tests (`lu mock`) index](README.md) · [All commands](../README.md)

## `lu mock`

Shows the verbs of `lu mock`. Every verb has its own `--help`.

```bash
lu mock --help
```

**Output:**

```text
usage: lu mock <verb> [options]

COBOL unit tests with mocked boundaries

  setup      Check that GnuCOBOL is installed and say what to install when it is not (or, with Docker selected, bui...
  init       One command from a COBOL program to a .cut file with real, golden-recorded assertions
  suites     List which program each .cut suite tests (no Docker)
  affected   Run the suites a change to programs or copybooks can break
  generate   Scaffold a starter .cut file from a COBOL program
  fixtures   Print a FixtureBundle (scenarios, mock data, expectations) as JSON for editor integrations
  run        Splice, compile, run, and assert a COBOL program against a .cut file
  debug      Start an interactive Debug Adapter Protocol session for a single test case (breakpoints, stepping, varia...
  lint       Run every static refusal check on a program + .cut pair without Docker (fast, editor/CI friendly)
  mutate     Mutation-test a program against its .cut suite: mutate statements one at a time and report which mutants...
  collect    List a .cut file's suite and test cases (names, line numbers, tags) without running anything
  explain    Print the catalogued explanation for a refusal code
  dashboard  Serve a local web page showing whether Docker and the GnuCOBOL toolchain are up (read-only; does not bui...
  doctor     Terminal-native readiness report (Docker/GnuCOBOL toolchain, lu cobol, config file) -- read-only, nev...
  report     Write one HTML (and optional JSON) report for a program and its .cut suite: every analysis step, a verif...
  journal    Append one assistant step to a suite's journal for 'lu mock report'
  clean      Remove the reports and saved run/mutation results lu mock wrote (the .lucille/ folders); journals are k...
  runner     Claim LegacyLens change-impact oracle jobs, run each load module's suites with --record-baseline / --bas...
  job        Run a whole JCL job end to end: COBOL steps on real files, IEFBR14/IEBGENER/SORT emulated, COND/IF on th...
  app        Map a whole batch application (every job, program and outside dataset, in run order, with every mock in ...
  datasets   Write every dataset a COBOL program or JCL job reads, records built from the copybooks that map each file
  screens    Run a .screens scenario: a user session at a CICS terminal, turn by turn, against the real compiled programs
  export     Write the instrumented COBOL source to a file, adjusted for a real fixed-format COBOL compile (e.g. z/OS...
  skills     Manage the packaged agent skills (Claude Code, GitHub Copilot)

Run `lu mock <verb> --help` for a verb's flags.
```

## `lu mock init`

Writes a starter test file (`.cut`) for a program, with one test case per branch it can reach.

```bash
cd examples/mock/raterte
lu mock init RATERTE.cbl -o NEW.cut --seed 1
```

**Input:** [`examples/mock/raterte/RATERTE.cbl`](../../examples/mock/raterte/RATERTE.cbl), lines 13-29:

```cobol
       0000-MAIN.
           PERFORM 1000-SELECT-RATE-PROGRAM
           CALL WS-PGM-NAME USING WS-BALANCE WS-RATE
           COMPUTE WS-INTEREST = WS-BALANCE * WS-RATE
           .

       1000-SELECT-RATE-PROGRAM.
           EVALUATE WS-ACCT-TIER
               WHEN "STD"
                   MOVE "STDRATE" TO WS-PGM-NAME
               WHEN "PRM"
                   MOVE "PRMRATE" TO WS-PGM-NAME
               WHEN "VIP"
                   MOVE "VIPRATE" TO WS-PGM-NAME
               WHEN OTHER
                   MOVE "STDRATE" TO WS-PGM-NAME
           END-EVALUATE
           .
```

**Output:**

```text
lu mock init: scaffolding NEW.cut from RATERTE.cbl (--with-data)
lu mock generate: wrote 1 test case(s) -> NEW.cut
lu mock generate: data-driven from a fixture bundle (seed=1)
lu mock init: running NEW.cut to record expected values
TESTSUITE: RATERTE
  [PASS] happy path
1 run, 0 failed
lu mock run: --record-expectations: recorded 2, skipped 0
  recorded UT-CAP-WS-PGM-NAME-1 (line 24) = 000000000
  recorded UT-CAP-WS-PGM-NAME-2 (line 25) = 00000
lu mock run: rewrote NEW.cut
lu mock init: next, run 'lu mock run RATERTE.cbl --cut NEW.cut'
```

### Online (CICS) programs

For a program with `EXEC CICS`, the generated test checks what the screen
turn hands back: how many times each CICS command ran (`VERIFY CICS "SEND
MAP" WAS CALLED 1 TIMES`, `VERIFY CICS "XCTL ..." WAS CALLED 0 TIMES`), the
map fields the program fills, the text of a `SEND TEXT`, the COMMAREA it
passes on, and the next transaction or program when a data item names it.
The values are the ones the first run left in the program's storage after
the turn, labelled `CHARACTERIZATION`: they pin what the program does, not
what it should do. A map field the program left empty is checked as
`EXPECT CRDSEL2O TO BE LOW-VALUES`. The mocked `RECEIVE MAP` types only into
the fields the program reads and leaves the rest LOW-VALUES, as CICS does
for a field the user did not change. Each test is one program for one turn;
following a chain of screens (XCTL, RETURN TRANSID) is `lu mock screens`.

With `--scenarios branches`, a case whose generated data does not reach the
arm it is named for gets its reach check turned into a `*> NOTE:` while
recording, and `init` still finishes: the recorded suite passes.

## `lu mock generate`

Generates a full test file for a program, with mocks for its calls, files and SQL.

```bash
cd examples/mock/custprog
lu mock generate CUSTPROG.cbl -o GEN.cut --seed 1 --copybook-path copybooks
```

**Output:**

```text
lu mock generate: wrote 1 test case(s) -> GEN.cut
lu mock generate: data-driven from a fixture bundle (seed=1)
```

`--real FILE.cbl` keeps a called program real and `--real-file FILE` keeps one sequential file real (repeat either); everything else stays mocked. `lu mock dependencies` lists what can be kept real:

```bash
cd examples/mock/invupdt
lu mock generate INVUPDT.cbl -o GEN.cut --real-file INV-FILE --real-file RPT-FILE
```

**Output:**

```text
lu mock generate: --real-file: real files: INV-FILE, RPT-FILE (1 data file(s) written)
lu mock generate: wrote 1 test case(s) -> GEN.cut
lu mock generate: data-driven from a fixture bundle (seed=179851362)
```

## `lu mock lint`

Checks a test file against the program: unknown names, unmocked calls, bad mock syntax.

```bash
cd examples/mock/custprog
lu mock lint CUSTPROG.cbl --copybook-path copybooks
```

**Input:** [`examples/mock/custprog/CUSTPROG.cut`](../../examples/mock/custprog/CUSTPROG.cut), lines 1-12:

```text
TESTSUITE "CUSTPROG cursor via ROWS"

TESTCASE "fetches two customers then exhausts"
    MOCK SQL "OPEN CUST_CURSOR"
    END-MOCK
    MOCK SQL "FETCH CUST_CURSOR" ROWS
        ( CUST-ID = 100, CUST-NAME = "SMITH" )
        ( CUST-ID = 101, CUST-NAME = "JONES" )
    END-MOCK
    MOCK SQL "CLOSE CUST_CURSOR"
    END-MOCK
    PERFORM MAIN-PROCESS
```

**Output:**

```text
lu mock lint: no problems found.
```

## `lu mock collect`

> Retired name: use `lu mock suites --cases`. `lu mock collect` still runs, but no help lists it.

Lists the test cases of a suite without running them.

```bash
cd examples/mock/custprog
lu mock collect CUSTPROG.cbl --cut CUSTPROG.cut --json --copybook-path copybooks
```

**Input:** [`examples/mock/custprog/CUSTPROG.cut`](../../examples/mock/custprog/CUSTPROG.cut), lines 1-12:

```text
TESTSUITE "CUSTPROG cursor via ROWS"

TESTCASE "fetches two customers then exhausts"
    MOCK SQL "OPEN CUST_CURSOR"
    END-MOCK
    MOCK SQL "FETCH CUST_CURSOR" ROWS
        ( CUST-ID = 100, CUST-NAME = "SMITH" )
        ( CUST-ID = 101, CUST-NAME = "JONES" )
    END-MOCK
    MOCK SQL "CLOSE CUST_CURSOR"
    END-MOCK
    PERFORM MAIN-PROCESS
```

**Output:**

```json
{
  "version": 1,
  "cutFile": "CUSTPROG.cut",
  "suite": {
    "name": "CUSTPROG cursor via ROWS",
    "line": 1
  },
  "cases": [
    {
      "name": "fetches two customers then exhausts",
      "line": 3,
      "tags": []
    }
  ]
}
```

## `lu mock dependencies`

Lists what a program depends on (each CALL, file, SQL, CICS, DL/I and console ACCEPT) and says, for each, whether a generated test can keep it real or must mock it, and why. The last line is the `lu mock generate` command that keeps everything real that can be. Pick from the list and drop the ones you want mocked. `--json` prints the same as one JSON document.

```bash
cd examples/mock/invupdt
lu mock dependencies INVUPDT.cbl
```

**Input:** [`examples/mock/invupdt/INVUPDT.cbl`](../../examples/mock/invupdt/INVUPDT.cbl).

**Output:**

```text
INVUPDT (INVUPDT.cbl): 5 dependencies
  call:MQPUT               CALL MQPUT (MQ) [line 67] -- mocked: MQPUT is an MQ entry point: the test run has no queue manager
  file:INV-FILE            FILE INV-FILE LINE SEQUENTIAL: OPEN INPUT, CLOSE, READ [lines 36, 41, 44] -- real with --real-file INV-FILE (together with RPT-FILE)
  file:RPT-FILE            FILE RPT-FILE LINE SEQUENTIAL: OPEN OUTPUT, CLOSE, WRITE [lines 36, 41, 54] -- real with --real-file RPT-FILE (together with INV-FILE)
  sql:57                   SQL UPDATE INVENTORY [line 57] -- mocked: EXEC SQL is always mocked: the test run has no DB2
  accept:WS-CONFIRM        ACCEPT WS-CONFIRM [line 70] -- mocked: a console ACCEPT is always mocked: waiting on input would hang the run
generate with every dependency that can be real kept real
  lu mock generate INVUPDT.cbl --real-file INV-FILE --real-file RPT-FILE
```

On a map served by `lu floorplan serve`, in Developer mode, a COBOL program's details have a "Unit test with mocks" section that shows the same list with a Mock / Real switch per dependency and writes the suite.
## `lu mock suites`

Lists the test suites (`.cut` files) found in the project and the program each one tests.

```bash
lu mock suites examples/mock/custprog/CUSTPROG.cbl
```

**Output:**

```text
examples/mock/custprog/CUSTPROG.cut
lu mock suites: a new suite would go to examples/mock/custprog/CUSTPROG.cut
```

## `lu mock affected`

Lists which suites to re-run after a source change: the suites whose program or copybooks changed.

```bash
cd examples/mock/custprog
lu mock affected CUSTPROG.cbl --list
```

**Output:**

```text
examples/mock/custprog/CUSTPROG.cut -> examples/mock/custprog/CUSTPROG.cbl
```

## `lu mock fixtures`

Prints the generated fixture bundle (test inputs) for a program as JSON.

```bash
cd examples/mock/custprog
lu mock fixtures CUSTPROG.cbl --seed 1 --copybook-path copybooks
```

**Output:**

```json
{
  "bundle_version": 1,
  "program_name": "CUSTPROG",
  "seed": 1,
  "scenarios": [
    {
      "name": "happy path",
      "intent": "layout-valid values for every boundary, no branch targeting",
      "entry": "MAIN-PROCESS",
      "fixtures": [
        {
          "category": "SQL",
          "key": "DECLARE",
          "paragraph": "MAIN-PROCESS",
          "line": 19,
          "direction": "STATUS_ONLY",
          "layout": [],
          "sequence": [],
          "terminal": null,
          "status": {
            "SQLCODE": "0"
          },
...
```

## `lu mock export`

Writes a copy of the program that compiles on the mainframe, with the test harness taken out.

```bash
cd examples/mock/custprog
lu mock export CUSTPROG.cbl -o CUSTPROG.mainframe.cbl --copybook-path copybooks
```

**Output:**

```text
lu mock export: wrote mainframe-compilable source (1 test case(s)) -> CUSTPROG.mainframe.cbl
```

