# HLASM commands

Every `lu asm` command.

[Back to the HLASM index](README.md) · [All commands](../README.md)

## `lu asm`

Shows the verbs of `lu asm`.

```bash
lu asm --help
```

**Output:**

```text
usage: lu asm <verb> [options]

HLASM: parse, deps

  parse    Parse HLASM to a JSON AST
  deps     Subprogram, CICS, IMS, MQ, Db2 and COPY dependencies
  lint     Not yet supported
  analyze  Not yet supported

Run `lu asm <verb> --help` for a verb's flags.
```

## `lu asm parse`

Parses an HLASM source file and prints its sections, macros and statements as JSON.

```bash
lu asm parse tests/cobol/samples/mixed/DATERTN.asm
```

**Input:** [`tests/cobol/samples/mixed/DATERTN.asm`](../../tests/cobol/samples/mixed/DATERTN.asm), lines 1-10:

```text
*        DATE CONVERSION ROUTINE, CALLED FROM PL/I AND COBOL
DATERTN  CSECT
         ENTRY DATECONV
         SAVE  (14,12)
         COPY  DATEREGS
DATECONV DS    0H
         LINK  EP=AUDITLOG
         CALL  'MQPUT',(HCONN,HOBJ)
         RETURN (14,12)
         END
```

**Output:**

```json
{
  "success": true,
  "ast": {
    "node_type": "HLASM_PROGRAM",
    "program_name": "DATERTN",
    "location": {
      "line": 1,
      "column": 1
    },
    "csects": [
      "DATERTN"
    ],
    "dsects": [],
    "dependencies": [
      {
        "node_type": "DEPENDENCY",
        "dep_type": "copybook",
        "target": "DATEREGS",
        "command": "COPY",
        "raw_operands": "DATEREGS",
        "location": {
          "line": 5,
          "column": 1
        }
...
```

## `lu asm deps`

Lists what an assembler program depends on: called programs, copy members and macros.

```bash
lu asm deps tests/cobol/samples/mixed/DATERTN.asm
```

**Output:**

```json
{
  "file": "tests/cobol/samples/mixed/DATERTN.asm",
  "program_name": "DATERTN",
  "dependencies": [
    {
      "node_type": "DEPENDENCY",
      "dep_type": "copybook",
      "target": "DATEREGS",
      "command": "COPY",
      "raw_operands": "DATEREGS",
      "location": {
        "line": 5,
        "column": 1
      }
    },
    {
      "node_type": "DEPENDENCY",
      "dep_type": "subprogram_call",
      "target": "AUDITLOG",
      "command": "LINK",
      "raw_operands": "EP=AUDITLOG",
      "location": {
        "line": 7,
        "column": 1
...
```

Each entry ends with `"warnings"`: what the parse could not take into account, such as a macro left unexpanded. Each warning is also printed to stderr as `lu asm deps: warning: <file>: <message>`, and any warning makes the command exit 1, because the list may miss dependencies those statements held.

## `lu asm lint`

> Not listed in `lu asm --help` any more: it only reports that it is not supported yet.

Reserved: HLASM has no linter yet, so this prints a usage error and exits with 2.

```bash
lu asm lint tests/cobol/samples/mixed/DATERTN.asm
```

**Output:**

```text
lu asm lint: error: not yet supported for HLASM
```

Exit code: 2.

## `lu asm analyze`

> Not listed in `lu asm --help` any more: it only reports that it is not supported yet.

Reserved: HLASM has no analyzers yet, so this prints a usage error and exits with 2.

```bash
lu asm analyze tests/cobol/samples/mixed/DATERTN.asm
```

**Output:**

```text
lu asm analyze: error: not yet supported for HLASM
```

Exit code: 2.

