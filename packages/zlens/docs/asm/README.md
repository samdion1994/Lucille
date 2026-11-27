# Assembler (HLASM)

Parse IBM High Level Assembler source and list what it depends on.

Run every example from `packages/zlens/` (the `mock` examples change into a sample folder first, as shown).

## Commands

| Command | What it does |
| --- | --- |
| [`zlens asm`](commands.md#zlens-asm) | Shows the verbs of `zlens asm`. |
| [`zlens asm parse`](commands.md#zlens-asm-parse) | Parses an HLASM source file and prints its sections, macros and statements as JSON. |
| [`zlens asm deps`](commands.md#zlens-asm-deps) | Lists what an assembler program depends on: called programs, copy members and macros. |
| [`zlens asm lint`](commands.md#zlens-asm-lint) | Reserved: HLASM has no linter yet, so this prints a usage error and exits with 2. |
| [`zlens asm analyze`](commands.md#zlens-asm-analyze) | Reserved: HLASM has no analyzers yet, so this prints a usage error and exits with 2. |

