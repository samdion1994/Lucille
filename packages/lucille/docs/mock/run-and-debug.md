# Run, debug and report

Run suites and look at the results. These need GnuCOBOL 3.2 or later on your machine: [Install GnuCOBOL](install-gnucobol.md) says what to install on Windows, macOS and Linux, and `lu mock setup --check` says whether it was found.

[Back to the COBOL unit tests (`lu mock`) index](README.md) · [All commands](../README.md)

## `lu mock run`

Compiles a program with its mocks and runs every test case. Needs GnuCOBOL ([Install GnuCOBOL](install-gnucobol.md)).

```bash
cd examples/mock/custprog
lu mock run CUSTPROG.cbl --cut CUSTPROG.cut --copybook-path copybooks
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
TESTSUITE: CUSTPROG cursor via ROWS
  [PASS] fetches two customers then exhausts
1 run, 0 failed
```

## `lu mock debug`

Starts a debugger session (Debug Adapter Protocol) on one test case, for an editor such as VS Code.

```bash
cd examples/mock/custprog
lu mock debug CUSTPROG.cbl --case "fetches two customers then exhausts" --dap-stdio   # an editor sends DAP messages on stdin; the first one is `initialize`
```

**Output:**

```text
Content-Length: 142

{"seq": 1, "type": "response", "request_seq": 1, "success": true, "command": "initialize", "body": {"supportsConfigur...

{"seq": 2, "type": "event", "event": "initialized"}
```

## `lu mock report`

Builds an HTML report (results, coverage, mutation score) for a suite.

```bash
cd examples/mock/custprog
lu mock report CUSTPROG.cbl --execute --copybook-path copybooks
```

**Output:**

```text
lu mock report: [     ok] Check the environment: GnuCOBOL toolchain ready (cobc (GnuCOBOL) 3.2.0); lucille 1.0.0.
lu mock report: [     ok] Understand the program: 2 paragraph(s), entry point MAIN-PROCESS, 0 unreachable.
lu mock report: [     ok] Extract business rules: 0 business rule(s) found.
lu mock report: [     ok] Analyze the program: 9 of 9 analyzers ran: health grade A (debt 0/100), max complexity 2...
lu mock report: [   warn] Inventory the test suite: 1 test case(s), 2 assertion(s): 0 intent, 0 characterization, ...
lu mock report: [     ok] Check the suite statically: No problems: every reachable boundary is mocked.
lu mock report: [     ok] Check which branch arms the automatic generator alone can reach: The automatic generator...
lu mock report: [     ok] Run the suite under GnuCOBOL: 1 passed, 0 failed or crashed, 0 not run. Reused the saved...
lu mock report: [skipped] Measure line coverage: Not measured: the saved `lu mock run` result was not a --cover...
lu mock report: [skipped] Test the tests with mutation: Not run: pass --mutate (needs Docker) or --mutation-json.
...
```

## `lu mock mutate`

Mutation testing: changes the program in small ways and checks that the tests notice. `--list` shows the planned mutants.

```bash
cd examples/mock/custprog
lu mock mutate CUSTPROG.cbl --list --copybook-path copybooks
```

**Output:**

```text
line 29 [boundary-literal] = 100 -> = 101
line 30 [stmt-delete] delete MOVE statement
line 32 [arith-verb-swap] ADD..TO -> SUBTRACT..FROM
line 32 [stmt-delete] delete ADD statement
4 mutant(s)
```

Run without `--list` to build and run every mutant against the suite. The
score is killed mutants over scored ones: a mutant that times out counts as
killed, a mutant on a line no case runs counts as survived, and a mutant that
does not compile is left out. A suite fresh from `lu mock generate` has no
EXPECT lines yet, so it scores close to zero: record what the program does
first with `lu mock run --record-expectations`, and use `--scenarios
branches` to reach more of it. Measured on all 31 AWS CardDemo programs
(Lucille main at f8eabe8, the commit after 2.6.0, with GnuCOBOL 3.2):

| Suite | Killed / scored | Score |
| --- | --- | --- |
| as generated | 20 / 3,745 | 0.5% |
| generated, then `--record-expectations` | 407 / 3,745 | 10.9% |
| `--scenarios branches`, then recorded | 1,014 / 3,745 | 27.1% |

`lu mock mutate` counts every mutant it makes, including ones that change
nothing the program writes. As a second check, parser-eval made its own
mutants and kept only those that change what CardDemo's nightly batch
writes. A recorded happy-path suite catches 82% of them for CBACT04C (75 of
91) and 92% for CBTRN02C (91 of 99), but 5% for CBSTM03A (13 of 239): there,
118 of the 177 `lu mock mutate` mutants sit on lines the generated case never
runs. Method, per-program numbers and a first agent screen are in
[parser-eval's 2026-12-16 report](https://github.com/samdion1994/parser-eval/blob/main/reports/2026-12-16-unittest-screen.md).

## `lu mock explain`

Explains a refusal code in plain words, with the fix. `--list` shows every code.

```bash
lu mock explain --list
```

**Output:**

```text
88 catalogued refusal code(s):
  AMBIGUOUS_DATA_NAME
  AMBIGUOUS_MOCK
  AMBIGUOUS_PARAGRAPH
  CAPTURE_ARG_OUT_OF_RANGE
  COLUMN_OVERFLOW
  CONDITION_NAME_MISMATCH
  CONFLICTING_REAL_SOURCE
  CSV_ROWS_INVALID
  DYNAMIC_CALL
  EXPANSION_WARNING
  FALLTHROUGH_BOUNDARY
  FILE_CHECK_NOT_REAL
  INVALID_MOCK_PROFILE
  MOCK_CONTRACT_ARG_COUNT
  MOCK_CONTRACT_TYPE_MISMATCH
  MOCK_CONTRACT_UNKNOWN_COLUMN
  MOCK_CONTRACT_UNKNOWN_TABLE
  MOCK_LINE_TOO_LONG
...
```

## `lu mock dashboard`

Starts a local web page that shows the suites of the project and their latest results.

```bash
cd examples/mock/custprog
lu mock dashboard --no-browser --port 8765
```

**Output:**

```text
lu mock dashboard: serving http://127.0.0.1:8765/ (Ctrl-C to stop)
```

