# Assembler (HLASM)

Parse IBM High Level Assembler source and list what it depends on.

Run every example from `packages/lucille/` (the `mock` examples change into a sample folder first, as shown).

## Commands

| Command | What it does |
| --- | --- |
| [`lu asm`](commands.md#lucille-asm) | Shows the verbs of `lu asm`. |
| [`lu asm parse`](commands.md#lucille-asm-parse) | Parses an HLASM source file and prints its sections, macros and statements as JSON. |
| [`lu asm deps`](commands.md#lucille-asm-deps) | Lists what an assembler program depends on: called programs, copy members and macros. |
| [`lu asm lint`](commands.md#lucille-asm-lint) | Reserved: HLASM has no linter yet, so this prints a usage error and exits with 2. Not listed in the help. |
| [`lu asm analyze`](commands.md#lucille-asm-analyze) | Reserved: HLASM has no analyzers yet, so this prints a usage error and exits with 2. Not listed in the help. |

