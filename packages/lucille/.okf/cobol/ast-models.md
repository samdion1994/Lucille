---
type: Module
title: AST Models
description: Routing page for the ASTNode hierarchy (src/lucille/cobol/models/) and _storage.py — program units & traversal, data items & byte sizing, SQL/EXEC and PROCEDURE DIVISION statement nodes.
tags: [ast, models, cobol-program, data-items, statements]
timestamp: 2026-12-19T00:00:00Z
---

# AST Models

`src/lucille/cobol/models/` holds every AST node class the parser builds. Every
node extends `ASTNode` (`models/ast_base.py`) and implements `to_dict()`;
`to_json()` serializes `to_dict()`. The root of a parse is a `CobolProgram`
(`ParseResult.ast`), structured as divisions -> sections -> paragraphs ->
statements (PROCEDURE DIVISION) or sections -> data items (DATA DIVISION). The
reference is split under [ast-models/](ast-models/) — load only the page the
table below names.

## Which file?

| Task / module | Load |
|---|---|
| `models/ast_base.py` (`SourceLocation`, `ASTNode`, `ASTValidator`, `ValidationResult`, `equals`) | [ast-models/program.md](ast-models/program.md) |
| `models/program.py` (`CobolProgram`, `CobolDivision`, `CobolSection`, `CobolParagraph`, program units, `enclosing_program`, `unit_kind`, `user_function_calls`) | [ast-models/program.md](ast-models/program.md) |
| `to_json()`, `models/schema.py` (`AST_SCHEMA_VERSION`, `AST_JSON_SCHEMA`), `find_all_by_type`, dialect helpers, `models/walk.py` | [ast-models/program.md](ast-models/program.md) |
| `models/data_items.py` (`CobolDataItem`, `PictureClause`, `OccursClause`, `ConditionNameItem`, `RenamesItem`) | [ast-models/data-items.md](ast-models/data-items.md) |
| `calculate_size()`, `src/lucille/cobol/_storage.py`, `models/sync_slack.py` (`plan_sync_slack` / `SyncSlackPlan`), REPORT SECTION, implicit FILLER | [ast-models/data-items.md](ast-models/data-items.md) |
| `models/sql_statements.py` (`ExecSQLStatement`, `parse_exec_sql`) & `models/exec_statements.py` (`ExecCicsStatement`, `ExecImsStatement`) | [ast-models/statements.md](ast-models/statements.md) |
| `models/statements/*.py` — nested statement bodies (`ClauseAttr`, `NESTED_BODY_ATTRS`, `iter_clause_bodies`), stacked WHENs, expression trees, statement field reference | [ast-models/statements.md](ast-models/statements.md) |
| Archived dated notes & history | [history/ast-models.md](history/ast-models.md) |

## Quick start

```python
from lucille.cobol import parse_cobol

result = parse_cobol(source)
ast = result.ast
units = ast.program_units()                  # [self, *contained, recursively]
moves = ast.find_all_by_type("MoveStatement")
items = ast.get_data_items()
payload = ast.to_json()
```

`lucille.cobol.models` re-exports the core classes (`__all__`); everything else
imports from its own module, and code outside `lucille.cobol` imports through
`lucille.cobol.ast`. To construct a node by hand, call its constructor directly
(statement nodes take `SourceLocation` first: `MoveStatement(loc)`).

### Nested statement bodies

`models/statements/base.py` owns the single canonical list of attributes that
hold nested statement bodies (`ClauseAttr`, `BRANCH_BODY_ATTRS`,
`LOOP_BODY_ATTRS`, `HANDLER_CLAUSE_PAIRS`, `WHEN_ARM_ATTRS`,
`STATEMENT_LIST_ATTRS`, `NESTED_BODY_ATTRS`) and the walkers
`iter_clause_bodies()` / `walk_statements()`. Code outside `models/` and
`parsers/` must never spell a clause attribute name as a string literal
(enforced by `tests/cobol/unit/test_statement_bodies.py`). Full table and
semantics: [ast-models/statements.md](ast-models/statements.md#nested-statement-bodies).

## See also

* [index.md](index.md) — layer order; module-level imports
  (`tests/cobol/contracts/test_local_imports.py`)
* [parser.md](parser.md) — produces AST nodes
* [analysis.md](analysis.md) — consumes AST via analyzer interfaces
* [generators.md](generators.md) — record layouts and byte images built on `CobolDataItem` / `_storage.py`
* [dialects.md](dialects.md) — EXEC SQL / CICS / IMS detail
* [history/ast-models.md](history/ast-models.md) — archived dated notes
