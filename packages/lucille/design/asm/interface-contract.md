# Backend Integration Contract — lucille asm

This document describes exactly what `backend/src/parsers/hlasm/parser.py` (the `HlasmLegacyParser` adapter) calls into `lucille.asm`, and what shapes it expects back.

**Adapter source:** `backend/src/parsers/hlasm/parser.py`
**Import path in backend:** `from ..dependencies import parse_hlasm, HlasmErrorRecoveryMode, HLASM_PARSER_AVAILABLE`

---

## Entry Points Called by the Adapter

### 1. Parse
```python
from lucille.asm import parse_hlasm

result = parse_hlasm(content: str, filename: str | None = None)
```
- Must return a result object. The adapter checks `result.success`.
- `filename` is passed as a keyword argument when available.

### 2. Version
```python
from lucille.asm import __version__
```
Used as `parser_version` in metadata. Must be importable.

### 3. Error recovery mode
```python
# backend/src/parsers/dependencies.py aliases the package's enum:
from lucille.asm import ErrorRecoveryMode as HlasmErrorRecoveryMode

HlasmErrorRecoveryMode.COLLECT_ALL   # must exist; .value ("collect_all") is used for metadata
```

---

## ParseResult Object Contract

Attributes the adapter accesses on the object returned by `parse_hlasm()`:

| Attribute | Type | Notes |
|-----------|------|-------|
| `result.success` | `bool` | True = parse succeeded |
| `result.ast` | `HlasmProgram \| None` | None on failure |
| `result.errors` | `list` | Items stringified with `str()` |
| `result.warnings` | `list` | Items collected as-is |
| `result.statistics` | object \| None | Must have `.to_dict() -> dict` if not None |

---

## HlasmProgram AST Contract

Attributes the adapter accesses on `result.ast`:

| Attribute | Type | Notes |
|-----------|------|-------|
| `program.program_name` | `str \| None` | Canonical program name, upper-cased: first CSECT / RSECT / START label, else the filename stem (no path, no extension), else `"UNKNOWN"` |
| `program.csects` | `list[str]` | CSECT / RSECT / START names, upper-cased, each once |
| `program.dsects` | `list[str]` | DSECT names, upper-cased |
| `program.dependencies` | `list[DependencyNode]` | All detected dependencies |
| `program.macro_invocations` | `list[MacroInvocation]` | Every macro call / included member: `name`, `line`, `source` (`inline` / `library` / `system` / `copy`), `expanded`, `statements_generated`, `reason`, `expanded_from` (added 2026-11-01) |
| `program.location` | location object \| None | See location contract below |

## DependencyNode Contract

Attributes the adapter accesses on each item in `program.dependencies`:

| Attribute | Type | Notes |
|-----------|------|-------|
| `dep.target` | `str` | Called program / resource name; for `copybook`, the COPY member name |
| `dep.dep_type` | enum \| str | Has `.value` when it's an enum; string fallback |
| `dep.command` | `str` | HLASM instruction or command (e.g., `CALL`, `EXEC CICS`) |
| `dep.raw_operands` | `str` | Raw operand string from source |
| `dep.location` | location object \| None | Source position |
| `dep.resolved_from` | `str \| None` | Field name when the target was resolved from an `EPLOC=` storage field (a bare `CALL` symbol is never resolved, since 2026-10-28) |
| `dep.expanded_from` | `str \| None` | Macro or `COPY` member whose expansion holds this dependency; None for open code (added 2026-11-01) |

**Dependency type values** (what `dep.dep_type.value` or `str(dep.dep_type)` must return):

| Value | Meaning | Maps to backend type |
|-------|---------|---------------------|
| `"subprogram_call"` | Direct CALL to a subprogram | `subprogram_call` |
| `"mq"` | IBM MQ API call (MQCONN, MQPUT, etc.) | `mq_call` |
| `"cics"` | EXEC CICS command | `cics_command` |
| `"ims"` | IMS DL/I call (CBLTDLI, ASMTDLI, etc.) or `EXEC DLI` (target `DLI`) | `ims_call` |
| `"db2_sql"` | EXEC SQL statement | `db2_sql` |
| `"zos_service"` | z/OS system service call | `zos_service_call` |
| `"copybook"` | `COPY member` directive, or `EXEC SQL INCLUDE member` other than `SQLCA`/`SQLDA` (SYSLIB member pulled into the assembly) | `copybook` (belongs in `dependencies.includes`, see below) |
| `"macro"` | Call of a macro found in the macro library (added 2026-11-01) | `macro` (belongs in `dependencies.includes`, with `type: "macro"`) |

> **Macro expansion (2026-11-01).** `parse_hlasm(source, filename, macro_library=DictMacroLibrary({...}))` expands macro calls and includes `COPY` / `EXEC SQL INCLUDE` members from the library; the backend adapter passes it the organization's library members through its `copybook_registry` keyword. Without a library only source-defined macros expand. `"macro"` is a new `dep_type`: adapters that do not know it must keep ignoring it.

> **Added `"copybook"` (issue #20).** Before it, `COPY` members were never reported. The backend adapter (`src/parsers/hlasm/parser.py` in Landparty/backend, checked 2026-10-13 at `d8ac73d`) does not route it yet: it puts every dependency into `dependencies.calls`, so a copybook entry lands there with `category: "unknown"`, and `HlasmExtractor` skips any `dep_type` missing from its `_DEP_TYPE_MAP` (debug log only). Merging this is therefore safe but has no effect in the graph until the adapter routes `copybook` to `dependencies.includes` as shown below. Adapters must keep treating unknown `dep_type` values as ignorable, not as errors.

## Location Object Contract

| Attribute | Type |
|-----------|------|
| `location.line` | `int \| None` |
| `location.column` | `int \| None` |

---

## Output: program_structure Shape

```python
{
    "program_info": {
        "name": str,                  # program.program_name or "UNKNOWN"
        "type": "HLASM" | "ASSEMBLER",  # determined by file extension
        "language_version": "IBM HLASM",
        "dialect": "IBM HLASM",
        "filename": str | None,       # basename only
        "parser_version": str,        # from __version__
        "recovery_mode": str,         # HlasmErrorRecoveryMode.COLLECT_ALL.value
        "encoding": "utf-8",
        "line_count": int,
        "line_number": int | None,    # program-level source location
        "column_number": int | None,
        "complexity_score": 0.0,      # HLASM adapter always emits 0.0
    },
    "structure": {
        "sections": [
            {"name": str, "type": "CSECT", "start_line": 1},  # per csect
            {"name": str, "type": "DSECT", "start_line": 1},  # per dsect
        ],
        "variables": [],              # always empty for HLASM
        "procedures": [],             # always empty for HLASM
    },
    "dependencies": {
        "includes": [                 # copybook dependencies only (COPY members); empty until the adapter routes them
            {
                "name": str,           # target (member name)
                "type": "copybook",    # raw dep_type value
                "line_number": int | None,
                "column_number": int | None,
            }
        ],
        "calls": [                    # all dependencies except copybook (db2_sql appears here and in databases)
            {
                "target": str,
                "type": str,           # normalized type (see mapping above)
                "dependency_type": str, # raw dep_type value
                "command": str,
                "line": int | None,
                "line_number": int | None,
                "column_number": int | None,
                "raw_operands": str,
                "resolved_from": str | None,
                "category": str,       # "program" | "middleware" | "transaction" | "database" | "system"
            }
        ],
        "databases": [                 # db2_sql dependencies only
            {
                "database": str,       # target
                "type": str,           # raw dep_type value
                "operation": str,      # command
                "line_number": int | None,
                "column_number": int | None,
                "sql_text": str,       # raw_operands
                "statement_type": str,
                "tables": [],
            }
        ],
    },
    "analysis": {
        "metrics": {
            "cyclomatic_complexity": 1.0,
            "maintainability_index": 100.0,
            "technical_debt_hours": 0.0,
            "statistics": dict,        # from result.statistics.to_dict()
        },
        "warnings": list,
        "issues": [str],               # stringified errors
        "modernization_hints": [],
    },
}
```

**Critical paths read by backend relationship extractors:**
- `dependencies.calls` — filtered by `category` for relationship type:
  - `category == "program"` → `CALLS` relationship
  - `category == "transaction"` → `USES_CICS` or `USES_IMS`
  - `category == "middleware"` → `USES_MQ`
- `dependencies.databases` → `USES_DB2` relationship
- `dependencies.includes` → the backend's copybook relationship (the same one COBOL copybooks and PL/I `%INCLUDE` produce)

---

## Integration Method

`lucille asm` is an **editable install** (`pip install -e ../hlasm-parser`). Changes to `src/lucille/asm/` propagate immediately to the backend — no copy step needed. Unlike `lucille cobol` and `lucille jcl`, there is no vendored copy.

---

## File Extensions Handled

`.asm`, `.hlasm`, `.s`

Extension determines `program_info.type`: `.hlasm` → `"HLASM"`, `.asm`/`.s` → `"ASSEMBLER"`.

## AST JSON schema (#63)

The root of `HlasmProgram.to_dict()` carries `"schema_version"`
(`lucille.asm.api.AST_SCHEMA_VERSION`, now `"1"`), bumped on any change a
consumer of the JSON could notice. `lucille.asm.api.AST_JSON_SCHEMA` is the
JSON Schema (draft 2020-12) of that document: the top-level keys, the root's
`node_type` and the shared `location` shape (`lucille.core.location.LOCATION_JSON_SCHEMA`);
deeper nodes need only a `node_type` so far. `tests/test_ast_schemas.py`
validates the test corpora against it.
