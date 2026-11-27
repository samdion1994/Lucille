# PL/I

Parse PL/I programs and list what they depend on.

Run every example from `packages/lucille/` (the `mock` examples change into a sample folder first, as shown).

## Commands

| Command | What it does |
| --- | --- |
| [`lucille pl1`](commands.md#lucille-pl1) | Shows the verbs of `lucille pl1`. |
| [`lucille pl1 parse`](commands.md#lucille-pl1-parse) | Parses a PL/I program and prints its structure (procedures, declarations) as JSON. |
| [`lucille pl1 deps`](commands.md#lucille-pl1-deps) | Lists what a PL/I program depends on: called procedures, `%INCLUDE` members and files. |
| [`lucille pl1 tokenize`](commands.md#lucille-pl1-tokenize) | Splits a PL/I program into tokens and prints them. |

