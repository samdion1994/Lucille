---
type: CLI Reference
title: CLI Reference
description: The lucille asm command line (parse, deps; lint and analyze not yet supported) and its library entry point
tags: [cli, command-line, asm, hlasm, usage]
timestamp: 2026-11-26T00:00:00Z
---

# lucille asm CLI Reference

Implementation: `src/lucille/asm/cli.py`. Library entry point: `lucille.asm.api.main(argv, prog="lucille asm") -> int`, which returns the exit code and never raises `SystemExit` (`--help` returns 0, a usage error 2). `lucille.asm.api.command_help()` returns `{verb: help}` for `parse`, `deps`, `lint` and `analyze`.

The `lucille` controller runs `lucille asm ...` through `api.main(argv, prog="lucille asm")`.

## Verbs

```
lucille asm parse FILE [FILE ...] [--format json | --json] [-o FILE] [--indent N] [--macro-path DIR ...] [--error-recovery MODE]
lucille asm deps  FILE [FILE ...] (the same flags)
lucille asm lint ...      # not yet supported: exit 2
lucille asm analyze ...   # not yet supported: exit 2
```

Each FILE is read with `lucille.core.source_io.read_source` (BOM, UTF-8, EBCDIC, cp1252, latin-1), as `DirectoryMacroLibrary` reads a macro or COPY member (its `encoding` is `None` by default, i.e. detected; #333). What reading it warns goes ahead of the parse's warnings in `ParseResult.warnings` (and `statistics.warning_count`), so it is printed, listed and counted like them (#445): a lossy decode (bytes replaced with U+FFFD), and an EBCDIC file with no record separators whose length is not a multiple of 80 (`'<file>' has no record separators and is one line of N characters ...`; read as one line, so every statement after the first record is lost). Before #445 the CLI dropped both, and such a file gave an empty `dependencies` list that exited 0.

The flags come from `lucille.core.cli_flags` (`add_output`, `add_search_path`, `add_error_recovery`).

| Flag | Default | Description |
|------|---------|-------------|
| `--format json` / `--json` | `json` | The only format; `--json` is the permanent short form. Other values are a usage error |
| `-o/--output FILE` | stdout | Write the JSON to FILE (UTF-8, parent directories created) |
| `--indent N` | `2` | JSON indentation, at least 0; `0` prints one line (`lucille.core.output.emit`) |
| `--macro-path DIR` | none | Macro library directory, repeatable, searched in order (passed to `parse_hlasm(macro_paths=)`) |
| `--error-recovery {fail-fast,collect-all}` | `collect-all` | Passed to `parse_hlasm(recovery_mode=)`: collect-all skips (or keeps unexpanded) a statement that fails and returns a partial AST ([parser.md](parser.md)); fail-fast returns no AST at the first failure |

- `parse` prints `ParseResult.to_dict()` per file.
- `deps` prints `{"file", "program_name", "dependencies": [DependencyNode.to_dict(), ...], "warnings": [str, ...]}` per file (`warnings` is `ParseResult.warnings`, the source decode warnings first, empty for a clean parse; #156, #445).
- One file gives a JSON object; several give an array.
- Every parse warning is printed as `lucille asm <verb>: warning: <file>: <message>` on stderr, as pl1 does, before the file's errors; a source decode warning names the file itself, so it is printed as `lucille asm <verb>: warning: <message>` (#485, before which the file appeared twice). The warnings are the source decode warnings above, a macro or COPY left unexpanded (an unsupported conditional-assembly construct, the expansion budget), a macro definition with no MEND or that cannot be read, a `COPY` member a configured library does not hold (#373; not an `EXEC SQL INCLUDE` member, which is a DCLGEN), and statements after END ([macros.md](macros.md)). A macro that is simply not in the library warns nothing (its name cannot be told apart from a machine instruction); a COPY operand can, so a missing member warns and exits 1. Before #156 `deps` dropped them, so an unexpanded macro's `CALL` vanished from a list that exited 0.
- A `--macro-path` entry that is not a directory (missing, or a file) is printed once per run, before any file, as `lucille asm <verb>: warning: --macro-path DIR is not an existing directory`; with no `--macro-path`, each such `$HLASM_MACLIB_PATH` entry gives `... warning: $HLASM_MACLIB_PATH entry DIR is not an existing directory`. The library skips those entries silently, so a typo dropped every library macro and COPY member from a run that exited 0 (#226). It counts as a warning for the exit code; it is not in the per-file `warnings` list.
- Every parse error is printed as `lucille asm <verb>: error: <file>: <error>` on stderr.
- `lint` and `analyze` ignore their arguments (even `--help`) and print `lucille asm <verb>: error: not yet supported for HLASM` to stderr.

## Exit codes

- `0`: every file parsed cleanly.
- `1`: every file gave output, but in at least one collect-all skipped statements, the parse warned or reading it warned (#445), or a macro library entry is not a directory (#226) (`lucille.core.exit_codes.FINDINGS`): the output may miss what those statements held. Skipped statements follow the same rule as pl1 (see [../pl1/cli.md](../pl1/cli.md) "Exit Code Summary"); warnings are stricter than pl1, where they leave the exit code at 0 (#156, the user's decision: every asm warning means statements the output does not reflect).
- `2`: a usage error, a missing file (`lucille asm <verb>: error: file not found: <file>`), a file that cannot be read (`lucille asm <verb>: error: cannot read <file>: <reason>`; #149, it used to raise a traceback and exit 1; nothing goes to stdout, as for a missing file), an output file that cannot be written, a parse that returns no AST (fail-fast; nothing goes to stdout), and `lint` / `analyze`.

# Citations

- `src/lucille/asm/cli.py`, `src/lucille/asm/api.py`, `tests/asm/unit/test_cli.py`
