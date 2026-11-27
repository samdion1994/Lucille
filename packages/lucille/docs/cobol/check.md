# `lucille cobol check`

Checks that report problems a compiler would not catch.

[Back to the COBOL index](README.md) · [All commands](../README.md)

## `lucille cobol check recursion`

Finds `PERFORM`/`GO TO` cycles and self-calling `CALL`s that could loop forever.

```bash
lucille cobol check recursion tests/cobol/samples/lineage/WRITER.cbl
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "risks": [],
  "summary": {
    "risk_count": 0,
    "high_severity_count": 0
  },
  "caveats": []
}
```

## `lucille cobol check move-types`

Checks that the source and target of each `MOVE` are compatible kinds of data (for example, text moved into a number).

```bash
lucille cobol check move-types tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 35-38:

```cobol
           MOVE CORRESPONDING WS-REC TO OUT-REC
           MOVE WS-ACCT TO OUT-ACCT
           MOVE WS-AMT TO OUT-AMT
           MOVE WS-FEE TO OUT-FEE
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "error_count": 0,
  "warning_count": 0,
  "unresolved_count": 0,
  "unresolved_function_count": 0,
  "violations": [],
  "caveats": []
}
```

## `lucille cobol check linkage`

Checks the `LINKAGE SECTION` items against the `USING` lists of `CALL` and `ENTRY`.

```bash
lucille cobol check linkage tests/cobol/samples/lineage/SUBPGM.cbl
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

## `lucille cobol check sql-cics`

Lints embedded SQL and CICS: unchecked `SQLCODE`, SQL built by joining strings, hard-coded credentials, CICS commands with no `RESP`.

```bash
lucille cobol check sql-cics examples/mock/custprog/CUSTPROG.cbl --copybook-path examples/mock/custprog/copybooks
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

## `lucille cobol check dclgen`

Cross-checks SQL host variables against the DCLGEN table columns they bind to (type, length, sign, null indicator).

```bash
lucille cobol check dclgen examples/mock/custprog/CUSTPROG.cbl --copybook-path examples/mock/custprog/copybooks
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

## `lucille cobol check calls`

Checks every `CALL` against the program it reaches, across files: argument count, `BY VALUE`/`BY REFERENCE`, lengths and `RETURNING`.

```bash
lucille cobol check calls tests/cobol/samples/lineage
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

## `lucille cobol check edits`

After an edit, finds the references it broke: missing copybooks, undefined names, `CALL` mismatches, missing PROCs and DDs.

```bash
lucille cobol check edits tests/cobol/samples/lineage/WRITER.cbl --all --root tests/cobol/samples/lineage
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

## `lucille cobol check widen`

Shows what changing one field's `PICTURE` breaks: receivers that would truncate, and records, files and calls whose layout changes.

```bash
lucille cobol check widen WS-FEE tests/cobol/samples/lineage --to 9(7)V99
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
```

## `lucille cobol check records`

Compares two record files field by field through a copybook (expected against actual output of a batch run).

```bash
lucille cobol generate data tests/cobol/samples/copybooks/CUSTOMER.cpy --format record --rows 2 --seed 1 -o CUSTOMER.bin
lucille cobol check records CUSTOMER.bin CUSTOMER.bin --copybook tests/cobol/samples/copybooks/CUSTOMER.cpy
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
files are equal
```

