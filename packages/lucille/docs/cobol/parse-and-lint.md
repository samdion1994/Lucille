# Parse, preprocess, tokenize, lint, deps

The commands that read one COBOL file.

[Back to the COBOL index](README.md) · [All commands](../README.md)

## `lucille cobol`

Shows the verbs of `lucille cobol`. Every verb has its own `--help`.

```bash
lucille cobol --help
```

**Output:**

```text
usage: lucille cobol <verb> [options]

COBOL: parse, lint, analyze, check, generate

  parse                     Parse COBOL to a JSON AST (several files or a DIR: in parallel)
  preprocess                Normalize fixed format; --expand also expands copybooks
  lint                      Lint rules, text/JSON/SARIF/GitHub output
  deps                      The program's CALL and COPY dependencies
  analyze                   Health report; analyze NAME runs one analyzer, --tree DIR a whole tree
  analyze dead-code         Detect unreachable paragraphs/sections (dead code)
  analyze unused-variables  Detect DATA DIVISION items never referenced in PROCEDURE DIVISION
  analyze program-flow      Display program control flow graph (paragraphs, PERFORM, GO TO, CALL)
  analyze complexity        Compute per-paragraph cyclomatic complexity and maintainability metrics
  analyze redundancy        Report dead code, unused variables and duplicate-paragraph clone groups, with a structura...
  analyze io-sequence       Validate file I/O operation ordering (OPEN/READ/WRITE/CLOSE lifecycle)
  analyze dynamic-calls     Analyze dynamic CALL targets in COBOL source
  analyze language-env      Detect COBOL intrinsic functions and IBM Language Environment service calls
  analyze ims-dli           Extract IMS DLI segment references from CBLTDLI/AIBTDLI/CEETDLI calls
  analyze data-items        Compute byte offset, byte length, REDEFINES chains, and level-88 condition values for eve...
  analyze signature         Report a program's calling interface: every entry point's USING operands joined to their ...
  analyze xref              Cross-reference listing: every symbol's definition and every reference to it, with the ro...
  analyze business-rules    Extract the program's business rules: decisions (IF / EVALUATE / SEARCH as decision table...
  analyze lineage           Field-level data lineage inside one program: every MOVE, computation, READ INTO / WRITE F...
  analyze diff              Structurally diff two versions of a COBOL program (what changed in behavior, not which li...
  analyze slice             The statements that can affect one field (or that it affects)
  analyze brief             A one-screen summary of a program
  analyze callers-of        Who PERFORMs a paragraph, or CALLs / LINKs / XCTLs a program
  analyze where-from        Where a field's value comes from, across programs
  analyze find-statements   Parsed statements by verb, operand, text or paragraph
  analyze change-scope      Everything a change to one field touches: lines, records, recompiles
...
```

## `lucille cobol parse`

Parses a COBOL program and prints its syntax tree as JSON.

```bash
lucille cobol parse tests/cobol/samples/lineage/WRITER.cbl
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
  "node_type": "Program",
  "program_name": "WRITER",
  "divisions": {
    "IDENTIFICATION": {
      "node_type": "Division",
      "division_name": "IDENTIFICATION",
      "location": {
        "line": 1,
        "column": 1,
        "length": 1
      },
      "sections": {},
      "paragraphs": [],
      "metadata": {
        "program_id": "WRITER",
        "unit_kind": "PROGRAM",
        "program_attributes": [],
        "inherits": null,
        "author": null,
        "installation": null,
        "date_written": null,
        "date_compiled": null,
...
```

## `lucille cobol preprocess`

Expands `COPY` and `REPLACE` statements and prints the source the parser sees.

```bash
lucille cobol preprocess tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 1-6:

```cobol
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WRITER.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
```

**Output:**

```text
IDENTIFICATION DIVISION.
PROGRAM-ID. WRITER.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-FILE ASSIGN TO INFILE.
    SELECT OUT-FILE ASSIGN TO OUTFILE.
DATA DIVISION.
FILE SECTION.
FD  IN-FILE.
01  IN-REC.
    05  IN-ACCT    PIC X(10).
    05  IN-AMT     PIC 9(7)V99.
FD  OUT-FILE.
...
```

## `lucille cobol tokenize`

Splits a program into tokens (keywords, names, literals) and prints them as JSON.

```bash
lucille cobol tokenize tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), lines 1-3:

```cobol
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WRITER.
       ENVIRONMENT DIVISION.
```

**Output:**

```json
{
  "source_file": "tests/cobol/samples/lineage/WRITER.cbl",
  "tokens": [
    {
      "type": "IDENTIFICATION_DIVISION",
      "value": "IDENTIFICATION",
      "line": 1,
      "column": 1
    },
    {
      "type": "IDENTIFIER",
      "value": "DIVISION",
      "line": 1,
      "column": 16
    },
    {
      "type": "PERIOD",
      "value": ".",
      "line": 1,
      "column": 24
    },
    {
...
```

## `lucille cobol lint`

Checks a program against the lint rules and lists the findings.

```bash
lucille cobol lint tests/cobol/samples/lineage/WRITER.cbl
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
  "findings": [
    {
      "rule": "unused-variables",
      "severity": "info",
      "message": "FILE item IN-REC (level 01) is never referenced in the PROCEDURE DIVISION",
      "location": {
        "line": 11,
        "column": 1,
        "length": 1
      },
      "symbol": "IN-REC",
      "kind": "FILE",
      "origin": {
        "file": "tests/cobol/samples/lineage/WRITER.cbl",
        "line": 11,
        "column": 8
      },
      "location_basis": "expanded"
    },
    {
      "rule": "unused-variables",
      "severity": "info",
      "message": "FILE item IN-ACCT (level 05) is never referenced in the PROCEDURE DIVISION",
...
```

## `lucille cobol deps`

Lists what a program depends on: called programs, copybooks and files.

```bash
lucille cobol deps tests/cobol/samples/lineage/WRITER.cbl
```

**Input:** [`tests/cobol/samples/lineage/WRITER.cbl`](../../tests/cobol/samples/lineage/WRITER.cbl), line 40:

```cobol
           CALL 'SUBPGM' USING WS-REC WS-FEE
```

**Output:**

```json
{
  "file": "tests/cobol/samples/lineage/WRITER.cbl",
  "calls": [
    "SUBPGM"
  ],
  "dynamic_calls": [],
  "copybooks": [],
  "parsed": true
}
```

