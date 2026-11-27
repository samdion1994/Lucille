# Run, debug and report

Run suites and look at the results. These need GnuCOBOL: run `lucille mock setup` once (or see `lucille mock doctor`).

[Back to the COBOL unit tests (`lucille mock`) index](README.md) · [All commands](../README.md)

## `lucille mock run`

Compiles a program with its mocks and runs every test case. Needs GnuCOBOL (see `mock setup`).

```bash
cd examples/mock/custprog
lucille mock run CUSTPROG.cbl --cut CUSTPROG.cut --copybook-path copybooks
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

## `lucille mock debug`

Starts a debugger session (Debug Adapter Protocol) on one test case, for an editor such as VS Code.

```bash
cd examples/mock/custprog
lucille mock debug CUSTPROG.cbl --case "fetches two customers then exhausts" --dap-stdio   # an editor sends DAP messages on stdin; the first one is `initialize`
```

**Output:**

```text
Content-Length: 142

{"seq": 1, "type": "response", "request_seq": 1, "success": true, "command": "initialize", "body": {"supportsConfigur...

{"seq": 2, "type": "event", "event": "initialized"}
```

## `lucille mock report`

Builds an HTML report (results, coverage, mutation score) for a suite.

```bash
cd examples/mock/custprog
lucille mock report CUSTPROG.cbl --execute --copybook-path copybooks
```

**Output:**

```text
lucille mock report: [     ok] Check the environment: GnuCOBOL toolchain ready (cobc (GnuCOBOL) 3.2.0); lucille 1.0.0.
lucille mock report: [     ok] Understand the program: 2 paragraph(s), entry point MAIN-PROCESS, 0 unreachable.
lucille mock report: [     ok] Extract business rules: 0 business rule(s) found.
lucille mock report: [     ok] Analyze the program: 9 of 9 analyzers ran: health grade A (debt 0/100), max complexity 2...
lucille mock report: [   warn] Inventory the test suite: 1 test case(s), 2 assertion(s): 0 intent, 0 characterization, ...
lucille mock report: [     ok] Check the suite statically: No problems: every reachable boundary is mocked.
lucille mock report: [     ok] Check which branch arms the automatic generator alone can reach: The automatic generator...
lucille mock report: [     ok] Run the suite under GnuCOBOL: 1 passed, 0 failed or crashed, 0 not run. Reused the saved...
lucille mock report: [skipped] Measure line coverage: Not measured: the saved `lucille mock run` result was not a --cover...
lucille mock report: [skipped] Test the tests with mutation: Not run: pass --mutate (needs Docker) or --mutation-json.
...
```

## `lucille mock mutate`

Mutation testing: changes the program in small ways and checks that the tests notice. `--list` shows the planned mutants.

```bash
cd examples/mock/custprog
lucille mock mutate CUSTPROG.cbl --list --copybook-path copybooks
```

**Output:**

```text
line 29 [boundary-literal] = 100 -> = 101
line 30 [stmt-delete] delete MOVE statement
line 32 [arith-verb-swap] ADD..TO -> SUBTRACT..FROM
line 32 [stmt-delete] delete ADD statement
4 mutant(s)
```

## `lucille mock explain`

Explains a refusal code in plain words, with the fix. `--list` shows every code.

```bash
lucille mock explain --list
```

**Output:**

```text
75 catalogued refusal code(s):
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
  MOCK_LINE_TOO_LONG
...
```

## `lucille mock dashboard`

Starts a local web page that shows the suites of the project and their latest results.

```bash
cd examples/mock/custprog
lucille mock dashboard --no-browser --port 8765
```

**Output:**

```text
lucille mock dashboard: serving http://127.0.0.1:8765/ (Ctrl-C to stop)
```

