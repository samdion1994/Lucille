# `lu cobol check`

Checks that report problems a compiler would not catch.

[Back to the COBOL index](README.md) · [All commands](../README.md)

## `lu cobol check recursion`

> Retired name: use `lu cobol lint FILE --rule recursion-check`. `lu cobol check recursion` still runs, but no help lists it.

Finds `PERFORM`/`GO TO` cycles and self-calling `CALL`s that could loop forever.

```bash
lu cobol check recursion examples/cobol/cobol/CM101M.CBL
```

**Output:**

```json
{
  "source_file": "examples/cobol/cobol/CM101M.CBL",
  "program_id": "CM101M",
  "risks": [
    {
      "mechanism": "GOTO",
      "severity": "MEDIUM",
      "explanation": "LOG-MSG -> LOG-MSG forms a GO TO cycle, but at least one paragraph in the loop (or in a loop it shares paragraphs with) also has another way out (a branch to a paragraph outside them, or a program-terminating statement) -- confirm that path is actually reachable before ruling out an infinite loop.",
      "procedures": [
        "LOG-MSG"
      ],
      "has_escape": true
    },
    {
      "mechanism": "MIXED",
      "severity": "MEDIUM",
      "explanation": "LOG-INIT -> LOG-MSG -> LOG-MSG-01 -> LOG-INIT forms a PERFORM/GO TO cycle...",
      "procedures": [
        "LOG-INIT",
        "LOG-MSG",
        "LOG-MSG-01"
      ],
      "has_escape": true
    },
...
  ],
  "summary": {
    "risk_count": 5,
    "high_severity_count": 0
  },
  "caveats": []
}
```

## `lu cobol check move-types`

> Retired name: use `lu cobol lint FILE --rule move-type-check`. `lu cobol check move-types` still runs, but no help lists it.

Checks that the source and target of each `MOVE` are compatible kinds of data (for example, text moved into a number).

```bash
lu cobol check move-types examples/mock/real-world/INTCALC/INTCALC.cbl
```

**Input:** [`examples/mock/real-world/INTCALC/INTCALC.cbl`](../../examples/mock/real-world/INTCALC/INTCALC.cbl), line 239:

```cobol
           MOVE HV-STMT-CYCLE TO WS-STMT-DAY
```

**Output:**

```json
{
  "source_file": "examples/mock/real-world/INTCALC/INTCALC.cbl",
  "program_id": "INTCALC",
  "error_count": 0,
  "warning_count": 1,
  "unresolved_count": 5,
  "unresolved_function_count": 0,
  "violations": [
    {
      "kind": "WARNING",
      "source": "HV-STMT-CYCLE",
      "target": "WS-STMT-DAY",
      "source_category": "ALPHANUMERIC",
      "target_category": "NUMERIC",
      "location": {
        "line": 239,
        "column": 5
      },
      "message": "Suspicious MOVE: moving ALPHANUMERIC item 'HV-STMT-CYCLE' to NUMERIC item 'WS-STMT-DAY' may lose data or cause runtime error"
    }
  ],
...
```

## `lu cobol check linkage`

> Retired name: use `lu cobol lint FILE --rule linkage-check`. `lu cobol check linkage` still runs, but no help lists it.

Checks the `LINKAGE SECTION` items against the `USING` lists of `CALL` and `ENTRY`.

```bash
lu cobol check linkage tests/cobol/samples/lineage/SUBPGM.cbl
```

**Input:** [`tests/cobol/samples/lineage/SUBPGM.cbl`](../../tests/cobol/samples/lineage/SUBPGM.cbl), lines 6-11:

```cobol
       LINKAGE SECTION.
       01  LK-REC.
           05  LK-ACCT    PIC X(10).
           05  LK-AMT     PIC 9(7)V99.
       01  LK-FEE         PIC 9(5)V99.
       PROCEDURE DIVISION USING LK-REC LK-FEE.
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/SUBPGM.cbl",
  "program_id": "SUBPGM",
  "has_violations": false,
  "violation_count": 0,
  "entry_interfaces": {
    "SUBPGM": [
      "LK-REC",
      "LK-FEE"
    ]
  },
  "linkage_items": [
    "LK-FEE",
    "LK-REC"
  ],
  "violations": [],
  "caveats": []
}
```

## `lu cobol check sql-cics`

> Retired name: use `lu cobol lint FILE --rule sql-cics-check`. `lu cobol check sql-cics` still runs, but no help lists it.

Lints embedded SQL and CICS: unchecked `SQLCODE`, SQL built by joining strings, hard-coded credentials, CICS commands with no `RESP`.

```bash
lu cobol check sql-cics examples/mock/custprog/CUSTPROG.cbl --copybook-path examples/mock/custprog/copybooks
```

**Output:**

```json
{
  "source_file": "examples/mock/custprog/CUSTPROG.cbl",
  "program_id": "CUSTPROG",
  "violation_count": 2,
  "unchecked_count": 0,
  "worst_severity": "warning",
  "sql_statements": 4,
  "cics_statements": 0,
  "violations": [
    {
      "kind": "SQL_NO_SQLCODE_CHECK",
      "severity": "warning",
      "message": "EXEC SQL OPEN result is never checked: nothing after it in this paragraph (or in a paragraph it PER...
      "location": {
        "line": 23,
        "column": 5
      },
      "symbol": "OPEN",
...
```

## `lu cobol check dclgen`

Cross-checks SQL host variables against the DCLGEN table columns they bind to (type, length, sign, null indicator).

```bash
lu cobol check dclgen examples/mock/custprog/CUSTPROG.cbl --copybook-path examples/mock/custprog/copybooks
```

**Output:**

```json
{
  "source_file": "examples/mock/custprog/CUSTPROG.cbl",
  "program_id": "CUSTPROG",
  "violation_count": 1,
  "checked_count": 2,
  "unchecked_count": 0,
  "worst_severity": "warning",
  "tables": {
    "CUSTOMERS": 2
  },
  "violations": [
    {
      "kind": "null-indicator",
      "severity": "warning",
      "host_variable": "CUST-NAME",
      "column": "CUST_NAME",
      "table": "CUSTOMERS",
      "message": "column CUST_NAME is nullable but :CUST-NAME is used with no indicator variable; DB2 raises SQLCODE ...
...
```

## `lu cobol check calls`

Checks every `CALL` against the program it reaches, across files: argument count, `BY VALUE`/`BY REFERENCE`, lengths and `RETURNING`.

```bash
lu cobol check calls tests/cobol/samples/lineage
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), line 40:

```cobol
           CALL 'SUBPGM' USING WS-REC WS-FEE
```

**Input:** [`tests/cobol/samples/lineage/SUBPGM.cbl`](../../tests/cobol/samples/lineage/SUBPGM.cbl), line 11:

```cobol
       PROCEDURE DIVISION USING LK-REC LK-FEE.
```

**Output:**

```json
{
  "findings": [],
  "summary": {
    "total": 0,
    "error": 0,
    "warning": 0,
    "info": 0,
    "checked_calls": 1,
    "external_calls": 1
  },
  "external_calls": {
    "SUBA": 1
  },
  "unchecked": [],
  "errors": [],
  "caveats": [
    "1 CALL target(s) not among the files, so their arguments are not checked: SUBA"
  ]
...
```

## `lu cobol check edits`

After an edit, finds the references it broke: missing copybooks, undefined names, `CALL` mismatches, missing PROCs and DDs.

```bash
lu cobol check edits tests/cobol/samples/lineage/WRITER.cbl --all --root tests/cobol/samples/lineage
```

**Output:**

```json
{
  "findings": [],
  "summary": {
    "error": 0,
    "warning": 0,
    "info": 0,
    "programs_checked": 1,
    "jcl_checked": 1,
    "preexisting": 0
  },
  "checked": {
    "programs": [
      {
        "file": "WRITER.cbl",
        "reason": "changed"
      }
    ],
    "jcl": [
...
```

## `lu cobol check widen`

> Retired name: use `lu cobol analyze change-scope FIELD --to PIC`. `lu cobol check widen` still runs, but no help lists it.

Shows what changing one field's `PICTURE` breaks: receivers that would truncate, and records, files and calls whose layout changes.

```bash
lu cobol check widen WS-FEE tests/cobol/samples/lineage --to '9(7)V99'
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), line 24:

```cobol
       01  WS-FEE         PIC 9(5)V99.
```

**Output:**

```json
{
  "widening_version": "1",
  "field": "WS-FEE",
  "new_picture": "9(7)V99",
  "new_usage": null,
  "start_found": true,
  "starts": [
    {
      "program": "READER",
      "qualified_name": "WS-FEE",
      "old_picture": "9(5)V99",
      "old_usage": "DISPLAY",
      "new_picture": "9(7)V99",
      "new_usage": "DISPLAY",
      "old_capacity": "5 integer + 2 decimal digits",
      "new_capacity": "7 integer + 2 decimal digits",
      "old_bytes": 7,
      "new_bytes": 9
    },
    {
      "program": "WRITER",
      "qualified_name": "WS-FEE",
...
    }
  ],
  "programs": ["READER", "SUBPGM", "WRITER"],
  "summary": {"findings": 6, "error": 2, "warning": 2, "info": 2},
  "impact": {"change": ["SUBPGM", "WRITER"], "recompile": ["READER", "SUBPGM", "WRITER"], ...},
  "findings": [
    {
      "kind": "truncation",
      "severity": "error",
      "program": "SUBPGM",
      "field": "LK-FEE",
      "message": "the value reaches a field holding 5 integer + 2 decimal digits; the new PICTURE carries 7 integer + 2 decimal digits: loses high-order digits",
      "line": 11,
      "statement": "PROCEDURE DIVISION USING"
    },
    {
      "kind": "truncation",
      "severity": "error",
      "program": "WRITER",
      "field": "OUT-REC.OUT-FEE",
      "message": "the value reaches a field holding 5 integer + 2 decimal digits; the new PICTURE carries 7 integer + 2 decimal digits: loses high-order digits",
      "line": 38,
      "statement": "MOVE"
    },
    {
      "kind": "layout",
      "severity": "warning",
      "program": "SUBPGM",
      "field": "LK-FEE",
      "message": "LINKAGE parameter 2, passed WS-FEE by WRITER: WS-FEE grows from 7 to 9 bytes, and LK-FEE still describes the old layout"
    },
...
  ]
}
```

## `lu cobol check records`

Compares two record files field by field through a copybook (expected against actual output of a batch run).

```bash
lu cobol generate data tests/cobol/samples/copybooks/CUSTOMER.cpy --format record --rows 2 --seed 1 -o expected.bin
lu cobol generate data tests/cobol/samples/copybooks/CUSTOMER.cpy --format record --rows 2 --seed 2 -o actual.bin
lu cobol check records expected.bin actual.bin --copybook tests/cobol/samples/copybooks/CUSTOMER.cpy
```

**Input:** [`tests/cobol/samples/copybooks/CUSTOMER.cpy`](../../tests/cobol/samples/copybooks/CUSTOMER.cpy), lines 1-8:

```cobol
       01 CUSTOMER-RECORD.
           05 CUSTOMER-ID           PIC 9(8).
           05 CUSTOMER-NAME         PIC X(40).
           05 CUSTOMER-ADDRESS.
              10 STREET             PIC X(30).
              10 CITY               PIC X(20).
              10 STATE              PIC X(2).
              10 ZIP                PIC 9(5).
```

**Output:**

```text
compare CUSTOMER-RECORD (view CUSTOMER-RECORD), by position, comparing values
expected: 2 records, actual: 2 records
matched 0, changed 2, missing 0, extra 0

CHANGED  expected record 1; actual record 1
  CUSTOMER-ID    @0+8  expected '380941'  actual '132386'
  CUSTOMER-NAME  @8+40  expected 'THOMAS BROWN'  actual 'DAVID ANDERSON'
  STREET         @48+30  expected '6521 LAKE VIEW DR'  actual '6993 MAPLE DR'
  CITY           @78+20  expected 'DENVER'  actual 'PHILADELPHIA'
  STATE          @98+2  expected 'OH'  actual 'PA'
  ZIP            @100+5  expected '71089'  actual '46900'
...
```

