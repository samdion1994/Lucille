# PL/I

Parse PL/I programs and list what they depend on.

Run every example from `packages/lucille/` (the `mock` examples change into a sample folder first, as shown).

## Commands

| Command | What it does |
| --- | --- |
| [`lu pl1`](commands.md#lucille-pl1) | Shows the verbs of `lu pl1`. |
| [`lu pl1 parse`](commands.md#lucille-pl1-parse) | Parses a PL/I program and prints its structure (procedures, declarations) as JSON. |
| [`lu pl1 deps`](commands.md#lucille-pl1-deps) | Lists what a PL/I program depends on: called procedures, `%INCLUDE` members and files. |
| [`lu pl1 tokenize`](commands.md#lucille-pl1-tokenize) | Splits a PL/I program into tokens and prints them. |

