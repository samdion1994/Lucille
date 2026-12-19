# `lu cobol analyze`: one program

Analyzers that look at a single program.

[Back to the COBOL index](README.md) · [All commands](../README.md)

## `lu cobol analyze`

Runs every single-program analyzer and prints a short report with a grade.

```bash
lu cobol analyze tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 27-31:

```cobol
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           READ IN-FILE INTO WS-REC
           IF WS-AMT > 100
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "program_name": "WRITER",
  "score": 2.86,
  "grade": "A",
  "parse_error_count": 0,
  "caveats": [],
  "weights": {
    "complexity": 30.0,
    "redundancy": 30.0,
    "control_flow": 30.0,
    "size": 10.0
  },
  "components": [
    {
      "name": "complexity",
      "score": 0.0,
      "weight": 30.0,
      "findings": [
        "no procedures exceed the complexity thresholds"
      ]
    },
    {
      "name": "redundancy",
      "score": 9.52,
...
```

## `lu cobol analyze dead-code`

> Retired name: use `lu cobol analyze unused FILE --inside`. `lu cobol analyze dead-code` still runs, but no help lists it.

Finds paragraphs and sections that nothing can reach.

```bash
lu cobol analyze dead-code tests/cobol/eval/shop/orders/ORDPOST.cbl --copybook-path tests/cobol/eval/shop/orders/copy
```

**Input:** [`tests/cobol/eval/shop/orders/ORDPOST.cbl`](../../tests/cobol/eval/shop/orders/ORDPOST.cbl), lines 54-58:

```cobol
       9000-OLD-RECALC.
           COMPUTE WS-FEE = ORD-AMT * WS-OLD-RATE.
       9100-OLD-AUDIT.
           MOVE 'Y' TO WS-AUDIT-FLAG
           DISPLAY 'AUDIT ' ORD-ID.
```

**Output:**

```json
{
  "source_file": "tests/cobol/eval/shop/orders/ORDPOST.cbl",
  "program_id": "ORDPOST",
  "dead_code": [
    {
      "name": "9000-OLD-RECALC",
      "type": "PARAGRAPH",
      "location": {
        "line": 84,
        "column": 1,
        "length": 1
      },
      "origin": {
        "file": "tests/cobol/eval/shop/orders/ORDPOST.cbl",
        "line": 54
      },
      "location_basis": "expanded"
    },
    {
      "name": "9100-OLD-AUDIT",
      "type": "PARAGRAPH",
      "location": {
        "line": 86,
        "column": 1,
        "length": 1
      },
      "origin": {
        "file": "tests/cobol/eval/shop/orders/ORDPOST.cbl",
        "line": 56
      },
      "location_basis": "expanded"
    }
  ],
  "summary": {
    "total_procedures": 6,
    "referenced_procedures": 4,
    "dead_procedures": 2
  },
  "caveats": []
}
```

## `lu cobol analyze unused-variables`

> Retired name: use `lu cobol analyze unused FILE --inside`. `lu cobol analyze unused-variables` still runs, but no help lists it.

Finds data items that are declared but never used.

```bash
lu cobol analyze unused-variables tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 11-13:

```cobol
       01  IN-REC.
           05  IN-ACCT    PIC X(10).
           05  IN-AMT     PIC 9(7)V99.
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "unused_variables": [
    {
      "name": "IN-REC",
      "level": 1,
      "section": "FILE",
      "location": {
        "line": 11,
        "column": 1,
        "length": 1
      },
      "from_copybook": false
    },
    {
      "name": "IN-ACCT",
      "level": 5,
      "section": "FILE",
      "location": {
        "line": 12,
        "column": 5,
...
```

## `lu cobol analyze program-flow`

Shows the paragraphs of a program and which ones call (`PERFORM`) which.

```bash
lu cobol analyze program-flow tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 27-29:

```cobol
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "program_name": "WRITER",
  "nodes": [
    {
      "name": "MAIN-PARA",
      "type": "PARAGRAPH",
      "location": {
        "line": 28,
        "column": 1,
        "length": 1
      },
      "is_entry_point": true,
      "is_exit_point": true,
      "statement_count": 15,
      "has_stop_run": true,
      "exit_statement_kind": "STOP RUN",
      "exit_statement_location": {
        "line": 47,
        "column": 5,
        "length": 1
      },
      "branching": {
...
```

## `lu cobol analyze complexity`

Measures how complex each paragraph is (cyclomatic complexity and similar counts).

```bash
lu cobol analyze complexity tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 29-32:

```cobol
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           READ IN-FILE INTO WS-REC
           IF WS-AMT > 100
               COMPUTE WS-FEE = WS-AMT * WS-RATE
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "program_name": "WRITER",
  "procedures": [
    {
      "name": "MAIN-PARA",
      "type": "PARAGRAPH",
      "location": {
        "line": 28,
        "column": 1,
        "length": 1
      },
      "cyclomatic_complexity": 2,
      "extended_complexity": 2,
      "max_nesting_depth": 1,
      "statement_count": 15,
      "goto_count": 0,
      "fan_in": 0,
      "fan_out": 0,
      "rating": "LOW"
    }
  ],
  "thresholds": {
...
```

## `lu cobol analyze redundancy`

> Retired name: use `lu cobol analyze unused FILE --inside`. `lu cobol analyze redundancy` still runs, but no help lists it.

Combines the dead-code and unused-variable results into one cleanup list.

```bash
lu cobol analyze redundancy tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 11-13:

```cobol
       01  IN-REC.
           05  IN-ACCT    PIC X(10).
           05  IN-AMT     PIC 9(7)V99.
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "program_name": "WRITER",
  "dead_code": [],
  "unused_variables": [
    {
      "name": "IN-REC",
      "level": 1,
      "section": "FILE",
      "location": {
        "line": 11,
        "column": 1,
        "length": 1
      },
      "from_copybook": false
    },
    {
      "name": "IN-ACCT",
      "level": 5,
      "section": "FILE",
      "location": {
...
```

## `lu cobol analyze io-sequence`

Checks that files are opened before they are read or written, and closed afterwards.

```bash
lu cobol analyze io-sequence tests/cobol/samples/io/negative/test_invalid_io.cob
```

**Input:** [`tests/cobol/samples/io/negative/test_invalid_io.cob`](../../tests/cobol/samples/io/negative/test_invalid_io.cob), lines 20-29:

```cobol
           OPEN INPUT BAD-FILE.
...
           DELETE BAD-FILE
               INVALID KEY DISPLAY 'Sequential DELETE with INVALID KEY unsupported'
           END-DELETE.
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/io/negative/test_invalid_io.cob",
  "program_id": "TEST-NEGATIVE-IO",
  "has_violations": true,
  "violation_count": 1,
  "violations": [
    {
      "kind": "DELETE_WRONG_MODE",
      "file_name": "BAD-FILE",
      "location": {
        "line": 27,
        "column": 5
      },
      "message": "DELETE on file 'BAD-FILE' opened INPUT, which does not allow it (file status 49)"
    }
  ],
  "caveats": []
}
```

## `lu cobol analyze dynamic-calls`

Lists every `CALL` and says whether the target is a literal or a variable (with its possible values).

```bash
lu cobol analyze dynamic-calls examples/mock/raterte/RATERTE.cbl
```

**Input:** [`examples/mock/raterte/RATERTE.cbl`](../../examples/mock/raterte/RATERTE.cbl), lines 15-26:

```cobol
           CALL WS-PGM-NAME USING WS-BALANCE WS-RATE
...
           EVALUATE WS-ACCT-TIER
               WHEN "STD"
                   MOVE "STDRATE" TO WS-PGM-NAME
               WHEN "PRM"
                   MOVE "PRMRATE" TO WS-PGM-NAME
               WHEN "VIP"
                   MOVE "VIPRATE" TO WS-PGM-NAME
```

**Output:**

```json
{
  "source_file": "examples/mock/raterte/RATERTE.cbl",
  "program_id": "RATERTE",
  "calls": [
    {
      "called_program": "WS-PGM-NAME",
      "is_dynamic": true,
      "possible_values": [
        " ",
        "PRMRATE",
        "STDRATE",
        "VIPRATE"
      ]
    }
  ],
  "caveats": []
}
```

## `lu cobol analyze language-env`

Reports use of IBM Language Environment services (`CEE...` calls) and intrinsic functions.

```bash
lu cobol analyze language-env tests/cobol/samples/enterprise/LESERV.cbl
```

**Input:** [`tests/cobol/samples/enterprise/LESERV.cbl`](../../tests/cobol/samples/enterprise/LESERV.cbl), lines 52-61:

```cobol
           CALL 'CEEHDLR' USING HANDLER-ROUTINE HANDLER-TOKEN
                                FEEDBACK-CODE
...
           CALL 'CEEDAYS' USING CHAR-DATE PICTURE-STRING LILIAN-DATE
                                FEEDBACK-CODE
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/enterprise/LESERV.cbl",
  "program_id": "LESERV",
  "uses_intrinsic_functions": true,
  "uses_language_environment": true,
  "unique_functions": [
    "CURRENT-DATE",
    "INTEGER-OF-DATE",
    "LENGTH",
    "MOD",
    "TEST-DATE-YYYYMMDD",
    "TRIM",
    "UPPER-CASE"
  ],
  "unique_services": [
    "CEE3ABD",
    "CEEDATE",
    "CEEDAYS",
    "CEEFRST",
    "CEEGMT",
    "CEEGTST",
    "CEEHDLR",
    "CEEHDLU",
    "CEEMOUT"
  ],
  "service_categories": [
    "condition",
    "datetime",
    "runtime",
    "storage"
  ],
...
```

## `lu cobol analyze ims-dli`

Reports IMS DL/I database calls (`CBLTDLI`, `EXEC DLI`) in a program.

```bash
lu cobol analyze ims-dli tests/cobol/samples/enterprise/IMSMPP.cbl
```

**Input:** [`tests/cobol/samples/enterprise/IMSMPP.cbl`](../../tests/cobol/samples/enterprise/IMSMPP.cbl), lines 69-83:

```cobol
               CALL 'CBLTDLI' USING DLI-GU IO-PCB INPUT-MESSAGE
...
           CALL 'CBLTDLI' USING DLI-GU ACCT-PCB ACCT-SEGMENT ACCT-SSA
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/enterprise/IMSMPP.cbl",
  "program_id": "IMSMPP",
  "is_ims_program": true,
  "entry_points": [],
  "dli_call_count": 7,
  "all_segments": [
    "ACCTSEG"
  ],
  "dli_calls": [
    {
      "interface": "CBLTDLI",
      "function_code": "GU",
      "function_code_var": "DLI-GU",
      "pcb_name": "IO-PCB",
      "io_area_name": "INPUT-MESSAGE",
      "ssa_names": [],
      "segment_names": [],
...
```

## `lu cobol analyze data-items`

Lists the data items of a program with their level, picture and size.

```bash
lu cobol analyze data-items tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 11-13:

```cobol
       01  IN-REC.
           05  IN-ACCT    PIC X(10).
           05  IN-AMT     PIC 9(7)V99.
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "items": [
    {
      "name": "IN-REC",
      "qualified_name": "IN-REC",
      "level": 1,
      "is_group": true,
      "picture": null,
      "usage": "DISPLAY",
      "byte_offset": 0,
      "byte_length": 19,
      "offset_ambiguous": false,
      "redefines_chain": [],
      "occurs": null,
      "condition_values": [],
      "parent_qualified_name": null,
      "condition_ranges": []
    },
    {
      "name": "IN-ACCT",
      "qualified_name": "IN-REC.IN-ACCT",
      "level": 5,
      "is_group": false,
      "picture": "X(10)",
...
```

## `lu cobol analyze signature`

Shows how a program is called: its `USING` parameters and which ones it never touches.

```bash
lu cobol analyze signature tests/cobol/samples/lineage/SUBPGM.cbl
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
  "signatures": [
    {
      "program_id": "SUBPGM",
      "entry_points": [
        {
          "name": "SUBPGM",
          "kind": "procedure-division",
          "parameter_count": 2,
          "parameters": [
            {
              "name": "LK-REC",
              "position": 1,
              "declared": true,
              "level": 1,
              "picture": null,
              "usage": "DISPLAY",
              "byte_length": 19,
              "is_group": true,
              "occurs": null,
...
```

## `lu cobol analyze xref`

Builds a cross-reference of every name and where it is defined and used.

```bash
lu cobol analyze xref tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 24-26:

```cobol
       01  WS-FEE         PIC 9(5)V99.
       01  WS-TOTAL       PIC 9(9)V99.
       01  WS-RATE        PIC 9V99 VALUE 0.10.
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "entries": [
    {
      "name": "IN-ACCT",
      "kind": "data-item",
      "definition": {
        "line": 12,
        "column": 5,
        "length": 1
      },
      "level": 5,
      "section": "FILE",
      "reference_count": 0,
      "references": []
    },
    {
      "name": "IN-AMT",
      "kind": "data-item",
      "definition": {
        "line": 13,
        "column": 5,
        "length": 1
...
```

## `lu cobol analyze business-rules`

Extracts the business rules (conditions and calculations) as plain entries.

```bash
lu cobol analyze business-rules tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 31-33:

```cobol
           IF WS-AMT > 100
               COMPUTE WS-FEE = WS-AMT * WS-RATE
           END-IF
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "program_id": "WRITER",
  "program_name": "WRITER",
  "rules": [
    {
      "rule_id": "BR-001",
      "kind": "decision",
      "statement": "IF",
      "procedure": "MAIN-PARA",
      "section": null,
      "location": {
        "line": 31,
        "column": 5,
        "length": 1
      },
      "condition": "WS-AMT > 100",
      "formula": null,
      "branches": [
        {
          "label": "THEN",
          "condition": "WS-AMT > 100",
          "actions": [
            {
              "statement": "COMPUTE",
              "text": "COMPUTE WS-FEE = WS-AMT * WS-RATE",
...
```

## `lu cobol analyze lineage`

Traces where one field gets its value and where its value goes.

```bash
lu cobol analyze lineage tests/cobol/samples/lineage/WRITER.cbl --field WS-FEE
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 31-38:

```cobol
           IF WS-AMT > 100
               COMPUTE WS-FEE = WS-AMT * WS-RATE
           END-IF
           ADD WS-AMT TO WS-TOTAL
           MOVE CORRESPONDING WS-REC TO OUT-REC
           MOVE WS-ACCT TO OUT-ACCT
           MOVE WS-AMT TO OUT-AMT
           MOVE WS-FEE TO OUT-FEE
```

**Output:**

```json
{
  "start": [
    "WRITER:WS-FEE"
  ],
  "direction": "forward",
  "depth": null,
  "programs": [
    "WRITER"
  ],
  "tables": [
    "ACCOUNT.BALANCE"
  ],
  "datasets": [],
  "hits": [
    {
      "program": "WRITER",
      "field": "OUT-REC.OUT-FEE",
      "node_kind": "item",
      "derived": false,
      "confidence": "exact",
      "path": [
        {
          "program": "WRITER",
          "node": "OUT-REC.OUT-FEE",
          "kind": "move",
          "line": 38,
          "statement": "MOVE",
          "confidence": "exact"
        }
      ]
    },
...
```

## `lu cobol analyze diff`

Compares two versions of a program (here, `WRITER.cbl` and `READER.cbl`) by behaviour: what changed, not which lines moved.

```bash
lu cobol analyze diff tests/cobol/samples/lineage/WRITER.cbl tests/cobol/samples/lineage/READER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), line 2:

```cobol
       PROGRAM-ID. WRITER.
```

**Input:** [`tests/cobol/samples/lineage/READER.cbl`](../../tests/cobol/samples/lineage/READER.cbl), line 2:

```cobol
       PROGRAM-ID. READER.
```

**Output:**

```json
{
  "old_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "new_file": "tests/cobol/samples/lineage/READER.cbl",
  "old_program": "WRITER",
  "new_program": "READER",
  "changes": [
    {
      "kind": "data-item-added",
      "category": "data",
      "symbol": "FEE-REC",
      "detail": "data item FEE-REC added to FILE SECTION",
      "old": null,
      "new": "FEE-REC",
      "old_location": null,
      "new_location": {
        "line": 14,
        "column": 1,
        "length": 1
      }
    },
    {
      "kind": "data-item-added",
...
```

## `lu cobol analyze le-info`

> Retired name: use `lu cobol analyze language-env --lookup`. `lu cobol analyze le-info` still runs, but no help lists it.

Shows the call signature of an IBM Language Environment service or COBOL intrinsic function (a built-in reference, no file needed).

```bash
lu cobol analyze le-info CEEDAYS
```

**Output:**

```json
{
  "catalog_version": 1,
  "reference": "z/OS Language Environment Programming Reference (SA38-0683)",
  "entries": [
    {
      "name": "CEEDAYS",
      "kind": "service",
      "category": "datetime",
      "summary": "Convert a character date to a Lilian date",
      "parameters": [
        {
          "name": "input_char_date",
          "direction": "input",
          "optional": false,
          "repeats": false,
          "description": "The date to convert, matching picture_string.",
          "type": {
            "id": "vstring",
            "declaration": "halfword length + PIC X(n) text",
            "byte_length": null,
            "description": "A length-prefixed string: a PIC S9(4) COMP character count followed by the text itself. P...
            "snippet": "01  LE-STRING.\n    05  LE-STRING-LENGTH  PIC S9(4) COMP.\n    05  LE-STRING-TEXT    PIC X(80)."
...
```

## `lu cobol analyze pii`

Classifies PII / sensitive data items and flags unmasked `DISPLAY`, `WRITE`/`REWRITE` and `EXEC CICS` output exposures.

```bash
lu cobol analyze pii examples/mock/custprog/CUSTPROG.cbl --copybook-path examples/mock/custprog/copybooks
```

**Output:**

```json
{
  "source_file": "examples/mock/custprog/CUSTPROG.cbl",
  "program_id": "CUSTPROG",
  "program_name": "CUSTPROG",
  "classified_fields": [
    {
      "field_name": "CUST-NAME",
      "qualified_name": "CUSTREC.CUST-NAME",
      "category": "person_name",
      "confidence": "medium",
      "reason": "personal name field",
      "picture": "X(30)",
      "usage": "DISPLAY",
      "line": 13
    }
  ],
  "exposures": [],
  "summary": {
    "classified_count": 1,
    "exposure_count": 0,
    "by_category": {
      "person_name": 1
    }
  },
  "caveats": []
}
```


