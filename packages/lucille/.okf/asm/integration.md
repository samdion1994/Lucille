---
type: Integration Contract
title: Backend Integration Contract
description: Dict shape returned by the lu asm and consumed by the backend adapter
tags: [integration, backend, contract, lu asm]
timestamp: 2026-10-04T00:00:00Z
resource: ../interface-contract.md
---
# Backend Integration Contract

This concept documents the exact API that `lucille.asm` exposes and that the backend adapter (`backend/src/parsers/hlasm/parser.py`) consumes.

> Full canonical contract: [interface-contract.md](../../design/asm/interface-contract.md)

**Integration method:** the backend still installs the old `hlasm-parser` repository (an editable install of it), so a change to `src/lucille/asm/` does not reach the backend until the backend phase moves it onto lucille.

**Import path in backend:**
```python
from ..dependencies import parse_hlasm, HlasmErrorRecoveryMode, HLASM_PARSER_AVAILABLE
```

---

## Entry Points

### Parse
```python
from lucille.asm import parse_hlasm, __version__
from lucille.asm import ErrorRecoveryMode as HlasmErrorRecoveryMode   # aliased in backend/src/parsers/dependencies.py

result = parse_hlasm(content: str, filename: str | None = None)
# __version__ → stored as parser_version in metadata
# HlasmErrorRecoveryMode.COLLECT_ALL.value ("collect_all") → stored as recovery_mode in metadata
# (the mode is never passed to the parser, which ignores it anyway — limitations.md §1)
```

---

## ParseResult Attributes

| Attribute | Type | Notes |
|-----------|------|-------|
| `result.success` | `bool` | `True` = parse succeeded |
| `result.ast` | `HlasmProgram \| None` | `None` on failure |
| `result.errors` | `list` | Items stringified with `str()` |
| `result.warnings` | `list` | Collected as-is |
| `result.statistics` | object \| None | Must have `.to_dict() -> dict` if not `None` |

## HlasmProgram Attributes

| Attribute | Type | Notes |
|-----------|------|-------|
| `program.program_name` | `str` | First CSECT label, else the filename stem (no path, no extension), else `"UNKNOWN"` — upper-cased, never `None` |
| `program.csects` | `list[str]` | CSECT names, upper-cased |
| `program.dsects` | `list[str]` | DSECT names, upper-cased |
| `program.dependencies` | `list[DependencyNode]` | All detected dependencies |
| `program.location` | location | Always line 1, column 1 |

## DependencyNode Attributes

| Attribute | Type | Notes |
|-----------|------|-------|
| `dep.target` | `str` | Called program name (upper-cased); the literal `"CICS"` / `"SQL"` for EXEC dependencies |
| `dep.dep_type` | enum \| str | Has `.value` when enum; string fallback |
| `dep.command` | `str` | `CALL`, `LINK`/`LOAD`/`XCTL`/`ATTACH`, `COPY`, or `EXEC CICS <verb>` / `EXEC SQL <verb>` |
| `dep.raw_operands` | `str` | Raw operand string from source |
| `dep.location` | location | Source position: `.line` of the statement's first record; `.column` is always `1` |
| `dep.resolved_from` | `str \| None` | Symbol name when target was resolved from storage |

## Dependency Type → Backend Mapping

| `dep_type` value | Backend type | Relationship |
|-----------------|-------------|--------------|
| `"subprogram_call"` | `subprogram_call` | `CALLS` |
| `"mq"` | `mq_call` | `USES_MQ` |
| `"cics"` | `cics_command` | `USES_CICS` |
| `"ims"` | `ims_call` | `USES_IMS` |
| `"db2_sql"` | `db2_sql` | `USES_DB2` |
| `"zos_service"` | `zos_service_call` | (reserved) |
| `"copybook"` | `copybook` | copybook relationship, via `dependencies.includes` (added 2026-10-13, issue #20; `COPY` and, since 2026-11-01, `EXEC SQL INCLUDE` members) |
| `"macro"` | `macro` | copybook relationship to the macro library member, via `dependencies.includes` with `type: "macro"` (added 2026-11-01) |

Since 2026-11-01 the adapter passes the organization's library members (copybook rows) as a `DictMacroLibrary`, so macro calls and `COPY` members expand during upload and re-parse; see [macros.md](macros.md).

---

## Output: program_structure Dict

```json
{
  "program_info": {
    "name": "MYPGM",
    "type": "ASSEMBLER",
    "language_version": "IBM HLASM",
    "dialect": "IBM HLASM",
    "filename": "MYPGM.ASM",
    "parser_version": "0.1.0",
    "recovery_mode": "collect_all",
    "encoding": "utf-8",
    "line_count": 250,
    "line_number": 1,
    "column_number": 1,
    "complexity_score": 0.0
  },
  "structure": {
    "sections": [
      {"name": "MAINSECT", "type": "CSECT", "start_line": 1},
      {"name": "WRKAREA", "type": "DSECT", "start_line": 80}
    ],
    "variables": [],
    "procedures": []
  },
  "dependencies": {
    "includes": [],
    "calls": [
      {
        "target": "SUBPROG1",
        "type": "subprogram_call",
        "dependency_type": "subprogram_call",
        "command": "CALL",
        "line": 42,
        "line_number": 42,
        "column_number": 1,
        "raw_operands": "'SUBPROG1'",
        "resolved_from": null,
        "category": "program"
      }
    ],
    "databases": [
      {
        "database": "SQL",
        "type": "db2_sql",
        "operation": "EXEC SQL SELECT",
        "line_number": 100,
        "column_number": 1,
        "sql_text": "SQL SELECT * FROM ACCOUNTS",
        "statement_type": "EXEC SQL SELECT",
        "tables": []
      }
    ]
  },
  "analysis": {
    "metrics": {
      "cyclomatic_complexity": 1.0,
      "maintainability_index": 100.0,
      "technical_debt_hours": 0.0,
      "statistics": {}
    },
    "warnings": [],
    "issues": [],
    "modernization_hints": []
  }
}
```

## Critical Paths for Relationship Extraction

| Path | Condition | Neo4j Relationship |
|------|-----------|-------------------|
| `dependencies.calls[*]` where `category == "program"` | — | `CALLS` |
| `dependencies.calls[*]` where `category == "transaction"` | dep_type determines | `USES_CICS` or `USES_IMS` |
| `dependencies.calls[*]` where `category == "middleware"` | — | `USES_MQ` |
| `dependencies.databases` | — | `USES_DB2` |
| `dependencies.includes` | `dep_type == "copybook"` | copybook relationship |

Note: `structure.variables` and `structure.procedures` are always empty arrays for HLASM. Every `dependencies.databases[*].database` is the literal `"SQL"` (the parser's EXEC SQL target); `sql_text` is the raw operand text, which starts with `SQL `.

## File Extensions Handled

`.asm`, `.hlasm`, `.s`. Extension determines `program_info.type`: `.hlasm` → `"HLASM"`, `.asm`/`.s` → `"ASSEMBLER"`.

---

# Citations
- [interface-contract.md](../../design/asm/interface-contract.md)
- the backend repository's `.okf/services/` (a sibling repository, not part of lucille)
