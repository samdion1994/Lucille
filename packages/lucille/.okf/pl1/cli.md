---
type: CLI Reference
title: CLI Reference
description: Command-line interface for lu pl1 — flags, output format, and example invocations
tags: [cli, command-line, pl1, usage]
timestamp: 2026-11-26T00:00:00Z
---

# lu pl1 CLI Reference

Entry point: `lu pl1`. The library entry point is `lucille.pl1.api.main(argv, prog="lu pl1") -> int`, which returns the exit code (`--help` 0, a usage error 2) and never raises `SystemExit`; `lucille.pl1.api.command_help()` gives `{verb: help}` for the listed verbs (`parse`, `deps`). Implementation in `src/lucille/pl1/cli/parse.py` (`main(argv, prog)`; a trailing verb word in `prog`, as the `lucille` controller passes it, is dropped so usage lines read `lu pl1 parse`, not `lu pl1 parse parse`).

The CLI uses a **subcommand model**. Global flags may appear before or after the subcommand name; given in both places, the one after wins. The shared flags come from `lucille.core.cli_flags` (`add_output`, `add_error_recovery`, `add_config`, `add_discovery`, `add_jobs`), so they are spelled, checked and described as in every other language.

---

## Global Flags

These flags apply to every subcommand, before or after its name. The output flags (`--format`, `--json`, `-o`, `--indent`) apply to `parse`, `deps` and `batch`, not `tokenize`.

| Flag | Default | Description |
|------|---------|-------------|
| `--no-raw` | off | Parse with `keep_raw=False`: every `raw_statement` value becomes `""` (the key is still present) |
| `--format json` / `--json` | `json` | The only format is JSON; `--json` is the permanent short form. Other values are a usage error |
| `-o/--output FILE` | stdout | Write the JSON to FILE (UTF-8, parent directories created); `<prog>: error: cannot write FILE: ...` and exit 2 when it cannot |
| `--indent N` | `2` | JSON indentation level, at least 0; `0` prints each document on one line (output goes through `lucille.core.output.emit`) |
| `--margins auto\|none\|L,R` | `auto` | Passed to `PL1Parser(margins=...)` and applied by `tokenize` too: `auto` applies the `MARGINS` option of the leading `*PROCESS` statements, else detects sequence-numbered source (#561), `none` reads whole lines, `L,R` reads columns L to R (issue #39) |
| `--error-recovery {fail-fast,collect-all}` | `collect-all` | Passed to `PL1Parser(error_recovery=...)`. `collect-all` skips a statement the parser fails on, records the error and keeps a partial AST; `fail-fast` ends the file's parse there (no AST) ([parser.md](parser.md) "Error Recovery Modes"). Every subcommand except `tokenize` prints each warning (`<prog>: warning: <file>: <message>`, e.g. an unterminated string) and each error of a partial AST (`<prog>: error: <file>: <error>`) to stderr; a partial AST exits `1`. The default was `fail-fast` before P4 |
| `--config FILE` / `--no-config` | nearest config | Where the `[pl1]` settings come from (see "Configuration"); `--no-config` reads none. They cannot be combined |

Every subcommand, `tokenize` included, also prints what reading a file warned, as `<prog>: warning: <message>` before the parse's warnings (#445); the message names the file itself, so it has no `<file>: ` prefix (#485, before which the file appeared twice; `lu asm` prints it the same way, and `lu cobol` as `warning: <message>`): a lossy decode (bytes replaced with U+FFFD), and an EBCDIC file with no record separators whose length is not a multiple of 80 (`'<file>' has no record separators and is one line of N characters ...`; read as one line, so its line numbers and fixed-format columns are wrong). Unlike a parse warning, such a warning makes the exit code `1`: the output describes a misread file. In `parse` and `deps` the CLI reads each file itself (`_read_and_parse`: `read_source`, then `PL1Parser.parse` and `add_source_warnings`, as `PL1Parser.parse_file` does), so the warning is first in `result.warnings` and `parse --errors` lists it under `"warnings"`; `batch` reads each member with the warnings in `_parse_member`. Both return how many leading warnings came from the read, which is what `_report` prints without the prefix and what the exit code reads.

A file that exists but cannot be read (permission denied, an I/O error) is `<prog>: error: cannot read <file>: <reason>`, exit 2, in `parse`, `deps` and `tokenize`, with nothing on stdout, as for a missing file (`<prog>: error: file not found: <file>`); `batch` reports such a member as `cannot read <path>: <reason>` and goes on (#495: `parse` and `deps` used to say only `failed to parse: <file>`).

`<prog>` in messages is `lu pl1 <verb>` with the verb the user typed (`parse` for `parse DIR`). Every error after argument parsing uses `lucille.core.cli_flags.usage_error`: `lu pl1 <verb>: error: <message>`, exit 2.

## Configuration

Settings resolve command line, then the `[pl1]` table of the project config, then the default (`lucille.core.config.resolve`). The config is the nearest `lucille.toml` (or `pyproject.toml` with `[tool.lucille.pl1]`) walking up from the working directory, or the file `--config` names.

```toml
[pl1]
error_recovery = "fail-fast"   # or "collect-all"
margins = "2,72"               # auto | none | L,R
extensions = ["pli", "pl1"]    # batch; a list or a comma-separated string
```

An unknown key, a value of the wrong type or an invalid value is `lu pl1 <verb>: error: [pl1] ...` and exit 2, as is an unreadable or invalid config file.

---

## Subcommands

### `parse` — Full AST output

```
lu pl1 [global-flags] parse <file> [<file> ...]
```

Parse one or more PL/1 files and output their full AST as JSON. With a single file the output is one JSON object; with multiple files it is a JSON array.

| Flag | Description |
|------|-------------|
| `--errors` | Append an `"errors"` key listing the parse errors, and a `"warnings"` key listing the warnings, when there are any |
| `--stats` | **Replace** the `"statistics"` key (normally the program counts) with the parser's `ParseStatistics.to_dict()`: `lines_processed`, `lines_parsed`, `tokens_processed`, `memory_peak_mb`, `parse_time_seconds`, `total_time_ms`, `error_count`, `warning_count` |

**Exit codes:** `0` on success; `1` when a file's AST came back with errors (collect-all skipped statements) or reading a file warned (#445); `2` if an input file is not found or cannot be read (nothing goes to stdout, #495) or a parse fails completely (its entry is then `{}`, plus `"errors"` with `--errors`, and `lu pl1 parse: error: failed to parse: <file>` goes to stderr).

---

### `deps` — Dependencies only

```
lu pl1 [global-flags] deps <file> [<file> ...]
```

Parse and emit only the dependency information (lighter than `parse`). Single-file → object; multiple files → array.

| Flag | Description |
|------|-------------|
| `--calls-only` | Include only `call_targets` (CALL statement targets). Omits `dependencies` (which also covers FETCH and %INCLUDE). |

**Exit codes:** `0` on success; `1` when a file's AST came back with errors (collect-all) or reading a file warned (#445); `2` if a file is not found or cannot be read (#495) or the parse fails completely (AST is `None`; `lu pl1 deps: error: failed to parse: <file>`). Nothing goes to stdout then.

---

### `batch` — Directory scan (also `parse DIR`)

```
lu pl1 [global-flags] batch <directory> [--extensions EXTS] [--glob PATTERN ...] [--exclude PATTERN ...] [-j N] [--output/-o <file>]
```

`parse` with a directory among its arguments runs `batch` (so `lu pl1 parse DIR --extensions ... -o FILE` works). Recursively scan a directory for PL/1 files with `lucille.core.discovery.iter_sources` (hidden files and directories such as `.git/` skipped, sorted by POSIX path, extension match case-insensitive, a leading dot optional: `pli` = `.pli`) (plus any file `--glob` matches, minus any `--exclude` matches) and output a JSON array of full AST dicts. Each `file_name` is the path relative to the batch root (`a/DATAVAL.pli`), so same-named members in different directories can be told apart. A file that cannot be read or parsed is left out with a `lu pl1 <verb>: error: failed to parse <path>: ...` (or `cannot read <path>: ...`) line on stderr, and the exit code is then `2`; with no such file, a partial AST (collect-all) makes it `1`. `-o` creates missing parent directories and writes UTF-8. Runs in-process by default; `-j N` parses in N worker processes (`_parse_member`, module-level for Windows spawn); output and stderr lines keep the sorted order either way. It does not use `batch.parse_files`. Changed 2026-10-28 (issues #23, #31) and in P4 (shared flags).

| Flag | Default | Description |
|------|---------|-------------|
| `--extensions EXTS` | `.pl1,.pli,.plx,.pl1x,.pls` (or the config's `extensions`) | Comma-separated suffixes to take instead of the defaults (`lucille.core.cli_flags.extension_list`: leading dot optional, any case) |
| `--glob PATTERN` | none | Also take files whose name matches PATTERN (repeatable) |
| `--exclude PATTERN` | none | Skip files whose relative path or name matches PATTERN (repeatable) |
| `-j/--jobs N` | `1` | Parse N files at once (worker processes); at least 1 |
| `--output / -o <file>` | stdout | Write JSON to a file instead of stdout. `Wrote N program(s) to FILE` is printed to stderr. |

**Exit codes:** `0` on success; `1` if every file parsed but some AST came back with errors (collect-all) or reading some file warned (#445); `2` if the directory is not found, a file failed to read or parse, or the output file cannot be written.

---

### `tokenize` — Token stream

```
lu pl1 [global-flags] tokenize <file>
```

Tokenize a PL/1 file and print one token per line to stdout. Useful for debugging lexer behavior. It runs the parser's pre-lexing steps first: CA Librarian `++INCLUDE` / Panvalet `-INC` records are blanked, then margins are applied, so the dump matches what `parse` lexes (issues #39, #57).

A missing file is `lu pl1 tokenize: error: file not found: <file>` and a file that exists but cannot be read (permission denied, an I/O error) is `lu pl1 tokenize: error: cannot read <file>: <reason>`, both exit 2, as `parse` and `deps` report them (#149: an unreadable file used to raise a traceback and exit 1; #495: `parse` and `deps` now give the reason too).

Output format (plain text, not JSON), one line per token including the final `EOF`:

```
  IDENTIFIER               1:1    'MAINPROG'
  COLON                    1:9    ':'
  PROCEDURE                1:11   'PROCEDURE'
```

Columns: `TokenType` name (left-aligned, 20 chars), `line:column` (line right-aligned to 4), `repr()` of the value (source case preserved; string literals without their quotes). There is no generic `KEYWORD` type — each keyword has its own `TokenType`.

**Exit codes:** `0` on success; `1` if reading the file warned (#445; the warning is on stderr, the tokens are still printed); `2` if the file is not found or cannot be read.

---

## Output Format — `parse` subcommand

The JSON object produced by `parse` (one file) mirrors `PL1Program.to_dict()`:

```json
{
  "node_type": "Program",
  "file_name": "path/to/file.pl1",
  "program_name": "MAINPROG",
  "location": { "line": 1, "column": 1 },
  "calls": [
    { "target": "SUBPROG", "raw_statement": "CALL SUBPROG;", ... }
  ],
  "includes": [
    { "member_name": "COPYBOOK", "raw_statement": "%INCLUDE COPYBOOK;", ... }
  ],
  "fetches": [
    { "target": "DYNMOD", "raw_statement": "FETCH DYNMOD;", ... }
  ],
  "procedures": [ ... ],
  "entry_points": [ ... ],
  "dependencies": ["COPYBOOK", "DYNMOD", "SUBPROG"],
  "call_targets": ["SUBPROG"],
  "statistics": {
    "total_calls": 1,
    "total_includes": 1,
    "total_fetches": 1,
    "total_procedures": 0,
    "total_entry_points": 0,
    "total_dependencies": 3
  }
}
```

Key fields:

| Field | Type | Notes |
|-------|------|-------|
| `node_type` | `"Program"` | Always `"Program"` |
| `file_name` | string | **Basename** of the input (`parse_file()` passes `path.name`), not the path as typed |
| `program_name` | string \| null | Label of the first `name: PROC` in the file; null if none |
| `dependencies` | string[] | Deduplicated, sorted union of CALL targets, FETCH targets, and %INCLUDE members |
| `call_targets` | string[] | Deduplicated, sorted CALL targets only |
| `statistics` | object | Counts of parsed constructs |
| `raw_statement` | string | Present on each sub-object; `""` when `--no-raw` is passed |

When `--errors` is passed and errors exist, an `"errors"` key (`str(error)` for each) is appended to the top-level object.

When `--stats` is passed, the `"statistics"` key is overwritten with the parse-run statistics listed under `parse` above (timings and counters), so the program counts are no longer in the output.

---

## Output Format — `deps` subcommand

```json
{
  "file_name": "path/to/file.pl1",
  "program_name": "MAINPROG",
  "dependencies": ["COPYBOOK", "DYNMOD", "SUBPROG"]
}
```

With `--calls-only`:

```json
{
  "file_name": "path/to/file.pl1",
  "program_name": "MAINPROG",
  "call_targets": ["SUBPROG"]
}
```

---

## Exit Code Summary

| Code | Meaning |
|------|---------|
| `0` | Success |
| `1` | A partial AST: collect-all (the default) skipped statements (each named on stderr), so the output may miss what they held; or reading a file warned (a lossy decode, EBCDIC records with no separators; #445). Read as a finding (`lucille.core.exit_codes.FINDINGS`): the output is complete for what parsed |
| `2` | A usage or config error, file or directory not found, a parse failed completely (fail-fast), a `batch` file could not be read or parsed, or the output could not be written |

Why 1 and not 0 or 2 for recovered errors: 0 would let a CI step treat a file with skipped statements as clean (the errors were only on stderr); 2 means nothing usable came out (a usage, setup or failed parse), but a partial AST is usable output. asm uses the same rule.

---

## Example Invocations

```bash
# Parse a single file, pretty-printed with 4-space indent
lu pl1 --indent 4 parse prog.pl1

# Parse with error recovery, including errors in output
lu pl1 parse prog.pl1 --errors        # collect-all is the default
lu pl1 parse prog.pl1 --error-recovery fail-fast

# Dependency list only
lu pl1 deps prog.pl1

# CALL targets only (no includes or fetches)
lu pl1 deps --calls-only prog.pl1

# Scan a directory, write results to a file
lu pl1 parse ./src --output results.json

# Scan with a non-standard extension
lu pl1 parse ./src --extensions .pli,.pl1

# Four worker processes, skipping a directory
lu pl1 parse ./src -j 4 --exclude 'old/*'

# Tokenize for lexer debugging
lu pl1 tokenize prog.pl1

# Strip raw statements (smaller output)
lu pl1 --no-raw parse prog.pl1
```

---

## Legacy Invocation

The pre-2.0 single-command form (`lu pl1 <file.pli> --recover`, `--pretty`) no longer exists; argparse rejects it. A subcommand is required. `src/lucille/pl1/CLAUDE.md` and `src/lucille/pl1/README.md` were corrected to the subcommand form on 2026-10-04.

2026-12-09: `lu pl1 parse --help` says a folder given as the only FILE runs `batch` with its flags (--extensions, --glob, --exclude, -j N), and that parse's --errors and --stats then do not apply.
