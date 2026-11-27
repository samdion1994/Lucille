# Backend Integration Contract — lucille pl1

This document describes exactly what `backend/src/parsers/pl1/parser.py` (the `Pl1LegacyParser` adapter) calls into `lucille.pl1`, and what shapes it expects back.

**Adapter source:** `backend/src/parsers/pl1/parser.py`
**Import path in backend:** `from ..dependencies import parse_pl1, PL1ErrorRecoveryMode, PL1_PARSER_AVAILABLE`

---

## Entry Points Called by the Adapter

### 1. Parse
```python
from lucille.pl1 import parse_pl1

result = parse_pl1(
    content: str,
    filename: str,
    error_recovery=PL1ErrorRecoveryMode.COLLECT_ALL,
)
```
- `filename` is passed as a positional-or-keyword arg; adapter uses `filename or "<string>"` for string parsing.
- `error_recovery` must accept `PL1ErrorRecoveryMode.COLLECT_ALL`.

### 2. Version
```python
from lucille.pl1 import __version__
```
Used as `parser_version` in metadata.

### 3. Error recovery mode
```python
# backend/src/parsers/dependencies.py aliases the package's enum:
from lucille.pl1 import ErrorRecoveryMode as PL1ErrorRecoveryMode

PL1ErrorRecoveryMode.COLLECT_ALL   # must exist; .value ("collect_all") is used for metadata
```

---

## ParseResult Object Contract

Attributes the adapter accesses on the object returned by `parse_pl1()`:

| Attribute | Type | Notes |
|-----------|------|-------|
| `result.ast` | `PL1Program \| None` | None on parse failure |
| `result.errors` | `list` | Stringified with `str()` |
| `result.warnings` | `list` | Collected as-is |
| `result.statistics` | object \| None | Must have `.to_dict() -> dict` if not None |

---

## PL1Program AST Contract

Attributes the adapter accesses on `result.ast`:

| Attribute | Type | Notes |
|-----------|------|-------|
| `program.program_name` | `str \| None` | Main procedure name |
| `program.location` | location object \| None | See location contract |
| `program.procedures` | `list[Procedure]` | Internal procedure declarations |
| `program.entry_points` | `list[EntryPoint]` | ENTRY declarations |
| `program.calls` | `list[Call]` | CALL statements |
| `program.fetches` | `list[Fetch]` | FETCH statements (dynamic load) |
| `program.includes` | `list[Include]` | %INCLUDE statements |
| `program.get_statistics()` | `dict` | Program-level statistics |

## Location Object Contract

| Attribute | Type |
|-----------|------|
| `location.line` | `int \| None` |
| `location.column` | `int \| None` |

## Call Object Contract

| Attribute | Type | Notes |
|-----------|------|-------|
| `call.target` | `str` | Called program name |
| `call.is_dynamic` | `bool` | True when target is computed at runtime |
| `call.arguments` | `list` | Call argument list |
| `call.location` | location object \| None | Source position |
| `call.raw_statement` | `str` | Original source text |
| `call.nesting` | `list[NestingLevel]` | Enclosing block context |
| `call.external_name` | `str \| None` | Set when `target` is a local alias (`DCL target ENTRY EXTERNAL('x')`, or a FETCHed entry whose nearest preceding FETCH has `TITLE('x')`): the real program |
| `call.local_name` | `str \| None` | Set on the resolved twin of an aliased call: the alias the source used |
| `call.literal_arguments` | `list[bool]` | Parallel to `arguments`: True where the argument is one string literal (its quotes are not in the text). Added 2026-10-28. Any other argument keeps its string, bit and hex constants quoted as coded (`'q' \|\| V`, `'0F'X`, since 2026-11-05, #51) |
| `call.is_entry_variable` | `bool` | `CALL P->FN` / `CALL X.Y`: `target` is the whole reference, `is_dynamic` is True, and it is not in `dependencies`. Added 2026-10-28 |
| `call.generic_name` | `str \| None` | Set on each candidate member a `CALL` of a GENERIC name expands to: the generic name the source used. Added 2026-10-28 |
| `call.statement_type` | `str` | `"CALL"`; `"ATTACH"` for `ATTACH entry` (a thread); `"FUNCTION"` for a function reference to a declared ENTRY (`X = Q(1)`). Added 2026-11-01 |
| `call.is_builtin` | `bool` | A built-in subroutine (`PLIRETC`, a name declared `BUILTIN`): not in `dependencies`. Added 2026-11-01 |
| `call.entry_variable` | `str \| None` | Set on an entry an entry variable may hold (its `INIT`, `VAR = NAME;`): the variable's name. `is_dynamic` is True. Plain-name entry variables now have `is_entry_variable` True. Added 2026-11-01 |
| `include.kind` | `str` | `"preprocessor"` (`%INCLUDE`), `"librarian"` (`++INCLUDE`) or `"panvalet"` (`-INC`); in `to_dict()` only when not `preprocessor`. Added 2026-11-01 |

**Aliased calls appear twice.** A CALL of a local alias yields the statement as written (`target` = alias, `external_name` = real program) followed by a twin with `target` = real program and `local_name` = alias, sharing location, arguments, raw text and nesting. Consumers that build one edge per call therefore get edges to both names; to keep only the real program, skip calls whose `external_name` is set. The same applies to `program.fetches`.

## Fetch Object Contract

| Attribute | Type |
|-----------|------|
| `fetch.target` | `str` |
| `fetch.location` | location object \| None |
| `fetch.raw_statement` | `str` |
| `fetch.nesting` | `list[NestingLevel]` |
| `fetch.title` | `str \| None` (the `TITLE('x')` option) |
| `fetch.external_name` | `str \| None` (see Call) |
| `fetch.local_name` | `str \| None` (see Call) |

## Include Object Contract

| Attribute | Type | Notes |
|-----------|------|-------|
| `include.member_name` | `str` | Member/copybook name |
| `include.library` | `str \| None` | Library qualifier if present |
| `include.location` | location object \| None | Source position |
| `include.raw_statement` | `str` | Original `%INCLUDE` text |

One `Include` per member: `%INCLUDE A, LIB(B), 'C';` yields three objects sharing `location` and `raw_statement`; a quoted name (`'member'`) is upper-cased like an identifier.

## Procedure Object Contract

| Attribute | Type |
|-----------|------|
| `procedure.name` | `str` |
| `procedure.location` | location object \| None |
| `procedure.parameters` | `list` |
| `procedure.options` | `list` (keywords only) |
| `procedure.options_detail` | `dict[str, str \| None]` (keyword → argument text; added 2026-10-28) |
| `procedure.entry_names` | `list[str]` (extra label prefixes; added 2026-10-28) |
| `procedure.is_entry` | `bool` |
| `procedure.raw_statement` | `str` |

## NestingLevel Object Contract

| Attribute | Type | Notes |
|-----------|------|-------|
| `level.type` | `str` | Block type (e.g., `"IF"`, `"DO"`) |
| `level.keyword_line` | `int \| None` | Source line of the enclosing keyword |
| `level.condition` | `str` | Condition expression if applicable |

---

## Output: program_structure Shape

```python
{
    "program_info": {
        "name": str,                  # program.program_name or stem of filename
        "type": "PL1",
        "language_version": "Enterprise PL/I",
        "dialect": "Enterprise PL/I",
        "filename": str | None,
        "parser_version": str,
        "recovery_mode": str,         # PL1ErrorRecoveryMode.COLLECT_ALL.value
        "line_count": int,
        "line_number": int | None,
        "column_number": int | None,
    },
    "structure": {
        "sections": [
            {"name": str, "type": "program", "start_line": int, "start_column": int, "end_line": int},
            # plus one entry per procedure:
            {"name": str, "type": "procedure", "start_line": int, "start_column": int},
        ],
        "variables": [],              # always empty for PL1
        "procedures": [               # procedures + entry_points combined
            {
                "name": str,
                "type": "PROCEDURE" | "ENTRY",
                "line_number": int | None,
                "column_number": int | None,
                "parameters": list,
                "options": list,
                "is_entry": bool,
                "raw_statement": str,
            }
        ],
    },
    "dependencies": {
        "includes": [str],            # member_name from each Include
        "copy_statements": [          # full Include objects
            {
                "copybook_name": str,
                "library": str | None,
                "line_number": int | None,
                "column_number": int | None,
                "raw_statement": str,
            }
        ],
        "calls": [                    # CALL + FETCH statements combined
            {
                "called_program": str,
                "call_type": "CALL" | "FETCH",
                "is_dynamic": bool,
                "using_parameters": list,
                "line_number": int | None,
                "column_number": int | None,
                "raw_statement": str,
                "nesting": [{"type": str, "keyword_line": int | None, "condition": str}],
            }
        ],
        "databases": [],              # always empty for PL1
    },
    "analysis": {
        "metrics": {
            "total_calls": int,
            "total_fetches": int,
            "total_includes": int,
            "statistics": dict,       # merged program.get_statistics() + result.statistics.to_dict()
        },
        "warnings": list,
        "issues": [str],
        "modernization_hints": [],
    },
}
```

**Critical paths read by backend relationship extractors:**
- `dependencies.calls` — each dict's `"called_program"` → `CALLS` relationship; `"call_type"` distinguishes dynamic load (`FETCH`) from static call (`CALL`)
- `dependencies.includes` — list of `str` → `COPYBOOK` relationship

---

## Integration Method

`lucille pl1` is an **editable install** (`pip install -e ../pl1-parser`). Changes to `src/lucille/pl1/` propagate immediately to the backend — no copy step needed.

---

## File Extensions Handled

`.pl1`, `.pli`

## AST JSON schema (#63)

The root of `PL1Program.to_dict()` carries `"schema_version"`
(`lucille.pl1.api.AST_SCHEMA_VERSION`, now `"1"`), bumped on any change a
consumer of the JSON could notice. `lucille.pl1.api.AST_JSON_SCHEMA` is the
JSON Schema (draft 2020-12) of that document: the top-level keys, the root's
`node_type` and the shared `location` shape (`lucille.core.location.LOCATION_JSON_SCHEMA`);
deeper nodes need only a `node_type` so far. `tests/test_ast_schemas.py`
validates the test corpora against it.
