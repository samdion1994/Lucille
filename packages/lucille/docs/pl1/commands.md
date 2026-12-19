# PL/I commands

Every `lu pl1` command.

[Back to the PL/I index](README.md) · [All commands](../README.md)

## `lu pl1`

Shows the verbs of `lu pl1`.

```bash
lu pl1 --help
```

**Output:**

```text
usage: lu pl1 <verb> [options]

PL/I: parse, deps

  parse  Parse PL/I to a JSON AST (a DIR: every file)
  deps   CALL, FETCH and %INCLUDE dependencies

Run `lu pl1 <verb> --help` for a verb's flags.
```

## `lu pl1 parse`

Parses a PL/I program and prints its structure (procedures, declarations) as JSON. Passing a directory instead of a file parses every PL/I file in it in batch mode (`--extensions`, `--glob`, `--exclude`, `-j N`; see `lu pl1 batch --help`).

```bash
lu pl1 parse examples/pl1/sample1.pl1
```

**Input:** [`examples/pl1/sample1.pl1`](../../examples/pl1/sample1.pl1), lines 1-12:

```text
 /* ---------------------------------------------------------------
    SAMPLE PL/1 PROGRAM: ORDER PROCESSING
    This program demonstrates various CALL patterns,
    %INCLUDE directives, and FETCH statements.
    --------------------------------------------------------------- */

 ORDER_PROC: PROCEDURE OPTIONS(MAIN);

   %INCLUDE SYSLIB(ORDERCPY);
   %INCLUDE ERRCODES;

   DCL ORDER_ID    CHAR(10);
```

**Output:**

```json
{
  "schema_version": "1",
  "node_type": "Program",
  "file_name": "sample1.pl1",
  "program_name": "ORDER_PROC",
  "location": {
    "line": 1,
    "column": 1
  },
  "calls": [
    {
      "node_type": "Statement",
      "statement_type": "CALL",
      "location": {
        "line": 18,
        "column": 4
      },
      "raw_statement": "CALL VALIDATE_ORDER(ORDER_ID, RC)",
      "nesting": [],
      "target": "VALIDATE_ORDER",
      "arguments": [
        "ORDER_ID",
        "RC"
      ],
      "literal_arguments": [
...
```

## `lu pl1 deps`

Lists what a PL/I program depends on: called procedures, `%INCLUDE` members and files.

```bash
lu pl1 deps examples/pl1/sample1.pl1
```

**Output:**

```json
{
  "file_name": "sample1.pl1",
  "program_name": "ORDER_PROC",
  "dependencies": [
    "CALC_PRICE",
    "CLEANUP",
    "CUSTLKUP",
    "DB2_UPDATE",
    "ERRCODES",
    "ERROR_HANDLER",
    "ORDERCPY",
    "RPTGEN",
    "VALIDATE_ORDER"
  ]
}
```

## `lu pl1 tokenize`

Splits a PL/I program into tokens and prints them.

```bash
lu pl1 tokenize examples/pl1/sample1.pl1
```

**Input:** [`examples/pl1/sample1.pl1`](../../examples/pl1/sample1.pl1), lines 1-3:

```text
 /* ---------------------------------------------------------------
    SAMPLE PL/1 PROGRAM: ORDER PROCESSING
    This program demonstrates various CALL patterns,
```

**Output:**

```text
  IDENTIFIER               7:2    'ORDER_PROC'
  COLON                    7:12   ':'
  PROCEDURE                7:14   'PROCEDURE'
  OPTIONS                  7:24   'OPTIONS'
  LPAREN                   7:31   '('
  IDENTIFIER               7:32   'MAIN'
  RPAREN                   7:36   ')'
  SEMICOLON                7:37   ';'
  INCLUDE                  9:4    '%INCLUDE'
  IDENTIFIER               9:13   'SYSLIB'
  LPAREN                   9:19   '('
  IDENTIFIER               9:20   'ORDERCPY'
  RPAREN                   9:28   ')'
  SEMICOLON                9:29   ';'
  INCLUDE                 10:4    '%INCLUDE'
  IDENTIFIER              10:13   'ERRCODES'
...
```

