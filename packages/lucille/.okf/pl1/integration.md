---
type: Integration Contract
title: Backend Integration Contract
description: Dict shape returned by the lu pl1 and consumed by the backend adapter
tags: [integration, backend, contract, lu pl1]
timestamp: 2026-10-04T00:00:00Z
resource: ../interface-contract.md
---
# Backend Integration Contract

This concept documents the exact API that `lucille.pl1` exposes and that the backend adapter (`backend/src/parsers/pl1/parser.py`) consumes.

> Full canonical contract: [interface-contract.md](../../design/pl1/interface-contract.md)

**Integration method:** the backend still installs the old `pl1-parser` repository (an editable install of it), so a change to `src/lucille/pl1/` does not reach the backend until the backend phase moves it onto lucille.

**Import path in backend:**
```python
from ..dependencies import parse_pl1, PL1ErrorRecoveryMode, PL1_PARSER_AVAILABLE
```

---

## Entry Points

### Parse
```python
from lucille.pl1 import parse_pl1, __version__
from lucille.pl1 import ErrorRecoveryMode as PL1ErrorRecoveryMode   # aliased in backend/src/parsers/dependencies.py

result = parse_pl1(
    content: str,
    filename: str,                           # adapter passes filename or "<string>"
    error_recovery=PL1ErrorRecoveryMode.COLLECT_ALL,
)
# __version__ → stored as parser_version in metadata
# PL1ErrorRecoveryMode.COLLECT_ALL.value ("collect_all") → stored as recovery_mode in metadata
# (a statement the parser fails on is skipped and recorded; partial AST, success=False — gotchas.md §8)
```

---

## ParseResult Attributes

| Attribute | Type | Notes |
|-----------|------|-------|
| `result.ast` | `PL1Program \| None` | `None` on parse failure; `ParseResult` does have `.success`, but the adapter does not use it — it infers success from `ast is not None` |
| `result.errors` | `list` | Items stringified with `str()` |
| `result.warnings` | `list` | Collected as-is |
| `result.statistics` | object \| None | Must have `.to_dict() -> dict` if not `None` |

## PL1Program Attributes

| Attribute | Type | Notes |
|-----------|------|-------|
| `program.program_name` | `str \| None` | Main procedure name |
| `program.location` | location \| None | `.line`, `.column` |
| `program.procedures` | `list[Procedure]` | Internal procedure declarations (`ProcedureDecl` objects) |
| `program.entry_points` | `list[EntryPoint]` | ENTRY declarations |
| `program.calls` | `list[Call]` | CALL statements |
| `program.fetches` | `list[Fetch]` | FETCH statements (dynamic load) |
| `program.includes` | `list[Include]` | %INCLUDE statements |
| `program.get_statistics()` | `dict` | Program-level statistics |

## Sub-Object Contracts

### Call
| Attribute | Type | Notes |
|-----------|------|-------|
| `call.target` | `str` | Called program name |
| `call.is_dynamic` | `bool` | `True` when target is computed at runtime |
| `call.arguments` | `list` | Call argument list (`call.literal_arguments`, `is_entry_variable`, `generic_name` added 2026-10-28: see root `design/pl1/interface-contract.md`) |
| `call.location` | location \| None | Source position |
| `call.raw_statement` | `str` | Original source text |
| `call.nesting` | `list[NestingLevel]` | Enclosing block context |

### Aliased calls (#16)

`CallStatement` and `FetchStatement` also carry `external_name` and `local_name`. A CALL/FETCH of a local alias (`DCL L ENTRY EXTERNAL('REALPGM')`, `FETCH L TITLE('DYNPGM')`) appears twice in `program.calls` / `program.fetches`: as written (`target` = alias, `external_name` set), then a twin (`target` = real program, `local_name` = alias). The backend adapter reads only `target`, so it gets a `CALLS` edge to both names with no adapter change.

### Fetch
| Attribute | Type |
|-----------|------|
| `fetch.target` | `str` |
| `fetch.location` | location \| None |
| `fetch.raw_statement` | `str` |
| `fetch.nesting` | `list[NestingLevel]` |
| `fetch.title` / `fetch.external_name` / `fetch.local_name` | `str \| None` — see "Aliased calls" below |

### Include
| Attribute | Type | Notes |
|-----------|------|-------|
| `include.member_name` | `str` | Member/copybook name |
| `include.library` | `str \| None` | Library qualifier |
| `include.location` | location \| None | |
| `include.raw_statement` | `str` | Original `%INCLUDE` text |

One `Include` per member: `%INCLUDE A, LIB(B), 'C';` yields three objects sharing `location` and `raw_statement`; a quoted name (`'member'`) is upper-cased like an identifier.

### Procedure
| Attribute | Type |
|-----------|------|
| `procedure.name` | `str` |
| `procedure.location` | location \| None |
| `procedure.parameters` | `list` |
| `procedure.options` | `list` (keywords; `options_detail` / `entry_names` added 2026-10-28) |
| `procedure.is_entry` | `bool` |
| `procedure.raw_statement` | `str` |

### NestingLevel
| Attribute | Type | Notes |
|-----------|------|-------|
| `level.type` | `str` | Block type (e.g., `"IF"`, `"DO"`) |
| `level.keyword_line` | `int \| None` | Source line of enclosing keyword |
| `level.condition` | `str` | Condition expression |

---

## Output: program_structure Dict

```json
{
  "program_info": {
    "name": "MYPROG",
    "type": "PL1",
    "language_version": "Enterprise PL/I",
    "dialect": "Enterprise PL/I",
    "filename": "MYPROG.PLI",
    "parser_version": "2.0.0",
    "recovery_mode": "collect_all",
    "line_count": 300,
    "line_number": 1,
    "column_number": null
  },
  "structure": {
    "sections": [
      {"name": "MYPROG", "type": "program", "start_line": 1, "start_column": 1, "end_line": 300},
      {"name": "INNER", "type": "procedure", "start_line": 50, "start_column": 1}
    ],
    "variables": [],
    "procedures": [
      {
        "name": "INNER",
        "type": "PROCEDURE",
        "line_number": 50,
        "column_number": 1,
        "parameters": [],
        "options": [],
        "is_entry": false,
        "raw_statement": "INNER: PROCEDURE;"
      }
    ]
  },
  "dependencies": {
    "includes": ["MYLIB"],
    "copy_statements": [
      {
        "copybook_name": "MYLIB",
        "library": "SYSLIB",
        "line_number": 5,
        "column_number": null,
        "raw_statement": "%INCLUDE SYSLIB(MYLIB);"
      }
    ],
    "calls": [
      {
        "called_program": "SUBPROG",
        "call_type": "CALL",
        "is_dynamic": false,
        "using_parameters": [],
        "line_number": 100,
        "column_number": null,
        "raw_statement": "CALL SUBPROG;",
        "nesting": [{"type": "IF", "keyword_line": 90, "condition": "RC = 0"}]
      },
      {
        "called_program": "DYNMOD",
        "call_type": "FETCH",
        "is_dynamic": false,
        "using_parameters": [],
        "line_number": 120,
        "column_number": null,
        "raw_statement": "FETCH DYNMOD;",
        "nesting": []
      }
    ],
    "databases": []
  },
  "analysis": {
    "metrics": {
      "total_calls": 1,
      "total_fetches": 1,
      "total_includes": 1,
      "statistics": {}
    },
    "warnings": [],
    "issues": [],
    "modernization_hints": []
  }
}
```

## Critical Paths for Relationship Extraction

| Path | Notes | Neo4j Relationship |
|------|-------|-------------------|
| `dependencies.calls[*].called_program` | all entries including FETCH | `CALLS` |
| `dependencies.calls[*].call_type` | `"CALL"` vs `"FETCH"` distinguishes dynamic load | — |
| `dependencies.includes` | list of `str` member names | `COPYBOOK` |

Note: `structure.variables` is always an empty array for PL/1. `dependencies.databases` is always empty (DB2 SQL not currently extracted).

## File Extensions Handled

`.pl1`, `.pli`

---

# Citations
- [interface-contract.md](../../design/pl1/interface-contract.md)
- the backend repository's `.okf/services/` (a sibling repository, not part of lucille)
