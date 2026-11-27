---
type: concept
title: PL/1 AST Models
description: ASTNode hierarchy, PL1Program/PL1Procedure/PL1Block structure, dependency extraction, and to_dict() contract for the lucille.pl1 library
tags: [ast, models, pl1program, pl1procedure, dependency, to-dict, json]
timestamp: 2026-10-04T00:00:00Z
---
# AST Models

The typed node hierarchy produced by parsing. Every node extends `ASTNode` and implements `to_dict()`.

## Files

| File | Purpose |
|------|---------|
| `src/lucille/pl1/models/ast_base.py` | `ASTNode` base (subclasses `lucille.core.ast.ASTNode`, adds a shallow `equals`; the module no longer defines a `T` TypeVar), `SourceLocation`, `ASTValidator`, `ValidationResult` (re-exported from `lucille.core.ast`) |
| `src/lucille/pl1/models/program.py` | `PL1Program`, `PL1Procedure`, `PL1Block` — program structure |
| `src/lucille/pl1/models/statements/` | `base.py` (`PL1Statement`, `NestingContext`), `call.py` (`CallStatement`, `FetchStatement`), `control.py` (`IfStatement`, `DoStatement`, `SelectStatement`), `misc.py` (`IncludeDirective`, `ProcedureDecl`, `EntryStatement`) |

## Base Classes

| Name | Location | Description |
|------|----------|-------------|
| `ASTNode` | `ast_base.py` | Abstract base (`node_type`, `location`, children, metadata); requires `to_dict() -> dict`; provides `to_json(indent=None)`, `traverse_depth_first()`, `find_all_by_type()` (cached; now returns a fresh copy, as cobol's does) — all from the shared `lucille.core.ast.ASTNode` |
| `SourceLocation` | `ast_base.py` | `lucille.core.location.SourceLocation`, re-exported (also as `lexer.SourceLocation`). Dataclass: `line: int`, `column: int`, optional `length: int` |
| `ValidationResult` | `ast_base.py` | `errors: list[str]`, `warnings: list[str]`, `is_valid` property |
| `ASTValidator` | `ast_base.py` | `.validate(node) -> ValidationResult` |

## Program Structure

| Name | Location | Description |
|------|----------|-------------|
| `PL1Program` | `program.py` | Root node: `file_name`, `program_name`, `calls`, `fetches`, `includes`, `procedures` (`list[ProcedureDecl]`), `entry_points`; properties `dependencies`, `call_targets`; `get_statistics()`, `to_json(indent=2)` |
| `PL1Procedure` | `program.py` | `procedure_name`, `parameters`, `options`, `statements`, `entry_points` — **class exists but is never instantiated by the parser**; `PL1Program.procedures` holds `ProcedureDecl`s instead; see [gotchas.md](gotchas.md) §13 |
| `PL1Block` | `program.py` | Unnamed `BEGIN`/`END` block — **class exists but is never instantiated by the parser** (`BEGIN` tokenizes as `IDENTIFIER`); see [gotchas.md](gotchas.md) |

## Key Statement Types

| Statement | Description |
|-----------|-------------|
| `CallStatement` | `CALL <target> [(args)]` — primary dependency producer: `target` (upper-cased), `arguments` (token text: one plain string literal unquoted, any other argument with its string/bit/hex constants as coded, e.g. `'q' || V`, `'0F'X`), `literal_arguments` (parallel `list[bool]`, True for a single string literal; always in `to_dict()`), `is_dynamic` (True when the target is a quoted literal or an entry variable), `is_entry_variable` (`CALL P->FN` / `X.Y`: not a dependency; key only when True), `generic_name` (set on each member call a `CALL` of a GENERIC expands to; key only when set), `is_builtin` (built-in subroutine, not a dependency; key only when True), `entry_variable` (on a candidate an entry variable may hold; key only when set), `statement_type` (`CALL`, `ATTACH`, or `FUNCTION` for a function reference), `nesting` |
| `FetchStatement` | `FETCH <target>` — dynamic program load (dependency producer); one per entry of `FETCH A, B ...` |
| `IncludeDirective` | `%INCLUDE`/`%COPY` — copybook/member reference (dependency producer); one per member of a comma-separated list, identifier or quoted name |
| `ProcedureDecl` | Named `PROCEDURE`/`PROC` declaration: `name` (the last label), `parameters`, `options` (keywords only, unchanged), `options_detail` (`{keyword: argument text or None}`, e.g. `{"OPTIONS": "MAIN, LINKAGE(SYSTEM)"}`; always in `to_dict()`), `entry_names` (earlier label prefixes; key only when non-empty), `is_entry`. This is what `PL1Program.procedures` holds |
| `EntryStatement` | Secondary `ENTRY` point. Built from `NAME: ENTRY [(params)];` (the label prefix names it, as with `PROCEDURE`; `E1: E2: ENTRY;` gives one `EntryStatement` per label, each with the same parameters, so a call to any of them is internal, issue #55) or from the non-standard keyword-first `ENTRY NAME [(params)];` when that opens a statement. The `ENTRY` *attribute* of a DECLARE never produces one — see `gotchas.md` §12 |
| `IfStatement` | `IF ... THEN ... ELSE` — **never instantiated**; IF context is recorded only as a `NestingContext` on calls/fetches |
| `DoStatement` | `DO ... END` — **never instantiated**; nesting context only |
| `SelectStatement` | `SELECT/WHEN/OTHERWISE` — **never instantiated**; nesting context only |
| `DeclareStatement` | **Not implemented** — no such class exists in `models/` |
| `AssignStatement` | **Not implemented** — no such class exists in `models/` |
| `ReturnStatement` | **Not implemented** — no such class exists in `models/` |
| `OnStatement` | **Not implemented** — no such class exists; `ON` tokenizes as `IDENTIFIER`; see [gotchas.md](gotchas.md) |
| `ExecSqlStatement` | **Not implemented** — no such class exists; no `EXEC_SQL` token type; see [gotchas.md](gotchas.md) |

## Dependencies

`PL1Program.dependencies` is a property returning a sorted, de-duplicated `list[str]` of upper-cased names extracted from:
- `CALL <target>` statements — calls to external PL/1 procedures, COBOL programs, or Assembler routines.
- `FETCH <target>` statements — dynamic program loads.
- `%INCLUDE`/`%COPY` directives — copybook/member references (`member_name` only; the library qualifier is dropped).

Calls whose target names a procedure or entry point of the same file are removed (§6 in [gotchas.md](gotchas.md)).

**External-name aliases (both names are reported).** A local entry name can stand for another program: `DCL L ENTRY EXTERNAL('REALPGM')` (or `EXT(...)`, attributes in any order, one alias per comma-separated item) binds it at link time, and `FETCH L TITLE('DYNPGM')` at run time. After the walk, `PL1Parser._resolve_aliases()` resolves each CALL/FETCH target (TITLE first, then EXTERNAL): the statement as written keeps its local `target` and gains `external_name`, and a **twin** statement with `target` = the real program and `local_name` = the alias is inserted right after it (same location, raw text, arguments and nesting). So `dependencies` / `call_targets` contain both `L` and `REALPGM`, and `calls` / `fetches` hold one extra entry per aliased statement. A FETCH resolves through its own `TITLE('x')` only (else through `EXTERNAL`); a FETCH with no TITLE or `TITLE(variable)` never borrows another FETCH's title (#47). A `CALL` of a FETCHed entry resolves to the title of the nearest FETCH before it, to none when that FETCH has no static title, and to the first FETCH after it only when no FETCH precedes. When the same local name is declared more than once (two procedures each with `DCL L ENTRY EXTERNAL(...)`), each use resolves against the nearest declaration **before** it, falling back to the first one after it (PL/I allows a declaration after its use), so every real program is reported. Not resolved: `EXTERNAL` with no argument, an alias equal to the declared name, factored `DCL (A, B) ...` lists, non-ENTRY data, quoted `CALL 'L'`, and `TITLE(variable)`. The DECLARE scan lives in `parsers/statements/declare_scanner.py`; `FetchStatement.title` holds the TITLE string. `to_dict()` emits `external_name` / `local_name` / `title` only when set. Issue #16.
- **`ON` conditions are not dependency producers** — `ON` is not a recognized keyword; `ON` blocks are silently skipped. See [gotchas.md](gotchas.md).
- **`EXEC SQL` is not supported** — no `EXEC_SQL` token type and no `ExecSqlStatement` class exist. See [gotchas.md](gotchas.md).

```python
result = parse_pl1(source)
if result.success:
    for dep in result.ast.dependencies:
        print(dep)
```

## `to_dict()` Contract

Every `ASTNode` subclass must implement `to_dict() -> dict`. Rules:
- Keys are snake_case strings.
- `SourceLocation` serializes to `{"line": n, "column": n}` (or with optional `"length": n`).
- Child nodes recursively call their own `to_dict()`.
- `to_json()` on the `ASTNode` base is `json.dumps(self.to_dict(), indent=indent)` with `indent=None` by default (compact); `PL1Program.to_json()` overrides it with `indent=2`.
- Every `PL1Statement.to_dict()` emits `node_type` (`"Statement"`), `statement_type` (`"CALL"`, `"FETCH"`, `"INCLUDE"`, `"PROCEDURE"`, `"ENTRY"`), `location`, `raw_statement` (empty string with `keep_raw=False`, key still present) and `nesting`.

## Memory / Serialization Configuration

```python
from lucille.pl1.plugins.options import MemoryConfiguration, SerializationConfig

mem_cfg = MemoryConfiguration(max_error_count=1000)
ser_cfg = SerializationConfig(include_metadata=True,
                              include_source_locations=True, compact_format=False)
```

`MemoryConfiguration` holds only a positive `max_error_count` (the unenforced memory fields were removed in 2.0.0). Of `SerializationConfig`, only `include_metadata` is read (by `PL1Program.to_dict(config)`).

## Public API

```python
from lucille.pl1 import parse_pl1

result = parse_pl1(source, filename="prog.pli")
if result.success:
    json_str = result.ast.to_json()
    deps = result.ast.dependencies
```

## Gotchas / Invariants

- `ASTNode.to_dict()` is abstract — a new node class missing it fails at runtime, not at type-check time.
- The parser never attaches statements as AST **children**: `calls`/`fetches`/`includes`/`procedures`/`entry_points` are plain lists, so `PL1Program.get_all_statements()`, `find_statements()` and `find_all_by_type()` return `[]` on a parsed program. Read the lists directly.
- Nesting is recorded per call/fetch (`nesting`), not as a tree; `tests/pl1/test_nesting.py` is the correctness test for it.
- DECLARE statements are not parsed and produce no node.
- `EXEC SQL ... END-EXEC` is **not supported** — there is no `ExecSqlStatement` class and no `EXEC_SQL` token type. `EXEC` and its surrounding tokens are silently walked past as `IDENTIFIER` tokens. See [gotchas.md](gotchas.md).

# Citations

- `src/lucille/pl1/models/ast_base.py`, `src/lucille/pl1/models/program.py`, `src/lucille/pl1/models/statements/`
- `src/lucille/pl1/plugins/options.py`

## AST JSON schema (#63)

`PL1Program.to_dict()` starts with `schema_version` (`models/schema.py` `AST_SCHEMA_VERSION`, "1"); `AST_JSON_SCHEMA` there is the JSON Schema of the document, checked over `examples/pl1/` and the mixed sample by `tests/test_ast_schemas.py`.
