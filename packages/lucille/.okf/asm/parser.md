---
type: concept
title: HLASM Parser
description: HlasmParser consumes a List[Token] and produces a ParseResult containing an HlasmProgram AST with CSECT/DSECT detection
tags: [parser, ast, hlasmprogram, parseresult, csect, dsect, error-recovery]
timestamp: 2026-11-30
---
# Parser

Consumes a `List[Token]` and produces a `ParseResult` containing an `HlasmProgram` AST.

## Files

| File | Purpose |
|------|---------|
| `src/lucille/asm/parser.py` | `HlasmParser` — AST construction, CSECT/DSECT detection, program-name detection |
| `src/lucille/asm/plugins/` | `options.py`: `ErrorRecoveryMode`, `MemoryConfiguration`, `SerializationConfig`, `ParseStatistics`; `errors.py`: `ParseError`; `result.py`: `ParseResult` (the old `core.py` alias was removed in 2.0.0) (the last two, and the `ParseStatistics` base, from `lucille.core.frontend`, #69) |
| `src/lucille/asm/api.py` | The surface other subpackages import: `main(argv, prog) -> int` (0 clean, 1 output with recovered errors, 2 usage error or no AST) and `command_help()` (the CLI, see [cli.md](cli.md)), `parse_hlasm`, `ParseResult`, `HlasmProgram`, `ErrorRecoveryMode`, `MacroLibrary`, plus `SOURCE_SUFFIXES`, `MEMBER_SUFFIXES` (macro / copy members) and `LIMITS` (what the parser does not read: macros are expanded only from the source and `$HLASM_MACLIB_PATH`, open-code conditional assembly is not run; #74), used by `lucille.workspace.agent.languages`, which parses with COLLECT_ALL |

## Key Classes

| Name | Location | Description |
|------|----------|-------------|
| `HlasmParser` | `parser.py` | Main parser. `HlasmParser(recovery_mode=ErrorRecoveryMode.FAIL_FAST).parse(source, filename=None) → ParseResult`; `parse_hlasm(source, filename=None, *, ..., recovery_mode=FAIL_FAST)` wraps it |
| `ParseResult` | `plugins/result.py` | Subclasses `lucille.core.frontend.ParseResult` (R15): `.ast`, `.errors`, `.warnings`, `.statistics` (all defaulted), `.source_filename`; `.success` is computed (an AST and no errors) and is no longer a constructor argument; the fields are keyword-only. `to_dict()` still has `success` |
| `ParseError` | `plugins/errors.py` | Subclass of `lucille.core.errors.ParseError` (#69; so the shared base catches it; `.line_number` is `None` when unknown, and `.line_number` / `.column` are settable) with `.message` and read-only `.line` / `.column` properties (constructible from a `SourceLocation` via `location=`) |
| `ParseStatistics` | `plugins/options.py` | `.lines_processed` (physical lines), `.lines_parsed` (statements built), `.tokens_processed`, `.parse_time_seconds`, `.total_time_ms`, `.error_count`, `.warning_count`, `.memory_peak_mb` (always 0.0, not in `to_dict()`), `.macros_expanded`, `.statements_generated`; a subclass of `lucille.core.frontend.ParseStatistics` (#69) whose `to_dict()` leaves `memory_peak_mb` out, as before. No asm entry point takes a `MemoryConfiguration` (advisory only here) |
| `ErrorRecoveryMode` | `plugins/options.py` | `lucille.core.recovery.ErrorRecoveryMode`, re-exported. Enum: `FAIL_FAST` (default), `COLLECT_ALL` |
| `ASTNode` | `models/ast_base.py` | Subclasses `lucille.core.ast.ASTNode` (R15), shared with cobol and pl1: it gains `traverse_breadth_first`, `find_first_by_type`, `get_child_at`, `get_root`, `get_path_from_root`, `has_metadata` and a cached `find_all_by_type` |
| `SourceLocation` | `models/ast_base.py` | `lucille.core.location.SourceLocation`, re-exported (a slotted dataclass: `line`, `column`, optional `length`) |

> **Correction (2026-06-30):** The constructor parameter is `recovery_mode`, not `error_recovery` (see Error Recovery Modes example below — the prior version of this doc used the wrong keyword). `ParseStatistics` field names were also wrong in earlier revisions (`tokens_generated`/`parse_time_ms` do not exist on the dataclass).

## AST Root — `HlasmProgram`

| Attribute | Type | Description |
|-----------|------|-------------|
| `program_name` | `str` | Label of the first `CSECT`, `RSECT` or `START` outside a macro definition, upper-cased; else the upper-cased `filename` basename without its extension (`/src/noname.asm` → `NONAME`); else `"UNKNOWN"` |
| `csects` | `list[str]` | Labels of `CSECT` / `RSECT` / `START` directives, upper-cased, each listed once (a repeated name resumes the section); unlabelled ones are not listed |
| `dsects` | `list[str]` | DSECT labels found in the source, upper-cased |
| `dependencies` | `list[DependencyNode]` | Populated by `DependencyExtractor` during `parse()` |
| `children` | `list[ASTNode]` | All parsed `HlasmStatement` nodes (inherited from `ASTNode`; there is no separate `.statements` attribute) |
| `get_dependencies()` | method | Returns `list(self.dependencies)` |
| `add_dependency(dep)` | method | Appends a `DependencyNode`; called internally by the parser |
| `to_dict()` | method | Full AST serialized as `dict` (program_name, location, csects, dsects, dependencies, `children_count`) |

## Statement Hierarchy

```
HlasmStatement (base — opcode, operands, label, location)
├── MacroStatement      — node_type MACRO_STATEMENT; built ONLY for `EXEC` (CICS/SQL)
├── MachineInstruction  — node_type MACHINE_INSTRUCTION; every other alphabetic opcode:
│                         real instructions (BALR, LR, ST, …) AND macro calls (CALL, LINK, GETMAIN, site macros)
└── AssemblerDirective  — node_type ASSEMBLER_DIRECTIVE; opcodes in HLASM_ASSEMBLER_DIRECTIVES (CSECT, DSECT, DC, DS, END, USING, MACRO, MEND, …)
```

`_build_statements()` groups tokens by line and builds one node per line that has an `OPCODE`; a line whose opcode does not start with a letter is dropped. Every statement's `location` is `(line, column=1)` — the column is not the opcode's real column, and dependencies inherit it.

## Error Recovery Modes

```python
from lucille.asm import parse_hlasm
from lucille.asm.plugins.options import ErrorRecoveryMode

# Default: stop at first error
result = parse_hlasm(source)

# Recover per statement: partial AST plus every error
from lucille.asm.parser import HlasmParser
parser = HlasmParser(recovery_mode=ErrorRecoveryMode.COLLECT_ALL)
result = parser.parse(source, filename="MYPGM.ASM")
result = parse_hlasm(source, recovery_mode=ErrorRecoveryMode.COLLECT_ALL)  # same
```

`COLLECT_ALL` recovers per statement (2026-11-19): a statement that fails to tokenize (`Tokenizer error`) or to build (`Parser error`) is skipped; a macro call, `COPY` or `EXEC SQL INCLUDE` whose expansion fails is kept as written, whatever it had generated rolled back, and a failing `MACRO` definition stays a template (`Macro expansion error ... statement kept unexpanded`); a statement whose dependency extraction (or `DC` symbol-table entry) fails yields none (`Dependency extraction error`). Each failure is a `ParseError` with the statement's line (the outermost call's line for generated code) in `result.errors`; the result keeps the partial AST and its dependencies, with `success=False` and `statistics.error_count` = the number of errors. A clean source gives the same result in both modes. `FAIL_FAST` (the default) is unchanged: the first failure returns `success=False`, `ast=None` and one error. The hooks are `on_error` callbacks: `HlasmLexer.tokenize(source, on_error)`, `MacroExpander(..., on_error=)` and `DependencyExtractor.extract(program, on_error)`; without one, exceptions propagate. `parse_hlasm(..., recovery_mode=)` passes the mode through. The CLI does not expose it yet. Tests: `tests/asm/unit/test_error_recovery.py`.

> **History:** until 2026-11-19 `COLLECT_ALL` was stored but never read, so both modes behaved like `FAIL_FAST`.

## CSECT / DSECT Detection

- `CSECT`, `RSECT` (read-only CSECT) or `START` (first section) with a label → label appended to `program.csects` once (executable code; issue #16, 2026-10-28)
- `DSECT` directive with a label → label appended to `program.dsects` once (data layout descriptor)
- Names are upper-cased (HLASM symbols are not case-sensitive), so a lowercase `main csect` is `MAIN` and matches a caller's upper-cased `CALL main` target (issue #18)
- Sections declared inside a `MACRO`…`MEND` definition are not collected

## Statement building (2026-10-28)

- Tokens are grouped into statements by the lexer's contiguous runs (a statement starts at a `LABEL`, `OPCODE` or `BLANK_COMMENT`), so a continuation record's comment stays with its statement. `HlasmStatement.comment` is the comment field of every record of the statement, joined with one space (issue #21; it was always `""`).
- `HlasmStatement.in_macro_definition` is `True` for `MACRO` … `MEND` (inclusive; nesting counted; `_track_macro_def()` honors `ExpandedStatement.in_macro_def` from `MacroExpander` so a macro closed by a `COPY` member supplying `MEND` ends cleanly, falling back to `MACRO`/`MEND` depth when `expand_macros=False`). Not in `to_dict()`.
- The first `END` outside a `MACRO`…`MEND` definition — whether in open code, generated by a macro expansion, or included from a `COPY` member — ends the module: later statements are not built and `result.warnings` gets `"N statement(s) after END were ignored"` (issue #19; comments and blank records do not count).
- After expansion, `parse` drains the macro library's `take_warnings()` into `result.warnings`: a member that decoded lossily is reported once per parse (#333 review).
- `statistics.lines_processed` counts records split on `\n`/`\r\n`/`\r` only (`lexer.split_source_lines`, issue #15).
- Sections are only listed, not scoped: statements stay a flat list of `program.children`, and dependencies are not attributed to a section

## JSON Serialization

```python
import json
json_output = json.dumps(result.to_dict(), indent=2)
```

## Gotchas / Invariants

- `parse_hlasm(source, filename)` is the top-level public entry point — prefer it over instantiating `HlasmParser` directly unless you need non-default config.
- Under `FAIL_FAST`, `result.ast` is `None` whenever `result.success` is `False`; under `COLLECT_ALL` it is the partial AST (see above). A non-string `source` (e.g. `None`) is caught the same way and returns `success=False` (fixed 2026-09-20, commit `54dfa23`).
- `ParseStatistics.total_time_ms` is wall-clock time (including lexing) — not CPU time. There is no `parse_time_ms` field; it's `total_time_ms`.
- `program_name` falls back to the upper-cased `filename` stem (path and extension dropped; `/` and `\` both split paths) and then to the literal string `"UNKNOWN"` if no CSECT label is found — callers should not assume a meaningful name. `result.source_filename` still carries the filename exactly as given (issue #24).
- `BALR`/`BASR`/`BAL`/`BAS` register-based linkage is NOT auto-detected as a dependency (no extractable module name) — explicitly skipped in `DependencyExtractor._check_node()`.
- Macro calls are expanded before dependency extraction (`HlasmParser(macro_library=..., macro_paths=..., expand_macros=True)`); a `MACRO`…`MEND` definition body itself is kept as statements marked `in_macro_definition` (no dependencies), and the statements a call generates follow the call with a `macro_origin`. See [macros.md](macros.md).

# Citations

- [deps.md](deps.md) — dependency extraction consumes this AST
- [lexer.md](lexer.md) — token stream this parser consumes
- Source of truth: `src/lucille/asm/parser.py`, `src/lucille/asm/plugins/` (`options.py`, `errors.py`, `result.py`), `src/lucille/asm/models/program.py`. Originally distilled from the pre-merge docs/okf/parser.md (since superseded by this file).

## AST JSON schema (#63)

`HlasmProgram.to_dict()` starts with `schema_version` (`models/schema.py` `AST_SCHEMA_VERSION`, "1"); `AST_JSON_SCHEMA` there (re-exported by `lucille.asm.api`) is the JSON Schema of the document (here `location` is required), checked over the test corpora by `tests/test_ast_schemas.py`.
