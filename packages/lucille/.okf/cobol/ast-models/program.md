---
type: Module
title: AST Base, Program Structure & Traversal
description: models/ast_base.py, models/program.py, models/walk.py, and models/schema.py — ASTNode, SourceLocation, CobolProgram units & nesting, serialization, JSON schema, and tree queries.
tags: [ast, models, program, traversal, schema]
timestamp: 2026-12-19T00:00:00Z
---

# AST Base, Program Structure & Traversal

Covers `src/lucille/cobol/models/ast_base.py`, `program.py`, `walk.py`, and
`schema.py`. See [../ast-models.md](../ast-models.md) for the full models map.

## Base classes (`models/ast_base.py`)

```python
@dataclass
class SourceLocation:
    line: int
    column: int
    length: int | None = None   # no filename field — file identity travels on ParseResult
    # column counts analyzed text: 7 left of file on fixed-format lines,
    # file's own column in free format (design/cobol/interface-contract.md)

class ASTNode(lucille.core.ast.ASTNode["ASTNode"]):
    def __init__(self, node_type: str, location: SourceLocation): ...
    node_type: str              # "Program", "Division", "Statement", "DataItem", ...
    location: SourceLocation
    parent: ASTNode | None
    children: list[ASTNode]
    metadata: dict              # property; get_metadata()/set_metadata()/has_metadata()
    division_name / section_name
    def to_dict(self) -> dict: ...
    def to_json(self, indent: int | None = None) -> str: ...
    def find_all_by_type(self, node_type: str) -> list[ASTNode]: ...
    def find_first_by_type(self, node_type: str) -> ASTNode | None: ...
    def traverse_depth_first(...) / traverse_breadth_first(...)
    def add_child / remove_child / get_child_at / get_children_by_type / get_root / get_path_from_root
    def equals(self, other: object) -> bool: ...

class ASTValidator:
    def validate(self, node: ASTNode) -> ValidationResult   # .errors / .warnings / .is_valid
```

`SourceLocation`, `ASTValidator`, and `ValidationResult` are re-exported from
`lucille.core.location` / `lucille.core.ast`. Everything on `ASTNode` except
division/section context, class-name matching in `find_*_by_type`
(`_matches_type`), and `equals()` comes from `lucille.core.ast.ASTNode`.
`_clear_caches()` drops `find_all_by_type` caches on the node and its ancestors
(`CobolDataItem` overrides it to drop its SYNCHRONIZED slack plan).

**`ASTNode.equals(other)`:** true iff both nodes share `node_type`, the same
child-type tree (`_shape()`), and the same `to_dict()` with every nested
`location` stripped (`_comparable_dict()`). Source position never matters;
content always does. `CobolProgram._comparable_dict()` serializes with
`include_metadata=False` and restores only `_metadata` so location-derived
statistics do not participate.

## Program structure (`models/program.py`)

```python
class CobolProgram(ASTNode):             # CobolProgram(program_name, location); node_type "Program"
    program_name: str                    # PROGRAM-ID (CLI/JSON reports call it program_id)
    divisions: list[CobolDivision]       # property, backed by name -> division dict
    identification_division / environment_division / data_division / procedure_division
    contained_programs: list[CobolProgram]
    unit_kind: str                       # "PROGRAM" | "CLASS" | "FACTORY" | "OBJECT" | "METHOD" | "FUNCTION"
    program_attributes: list[str]        # INITIAL / COMMON / RECURSIVE subset (source order)
    is_recursive: bool
    omitted_copy_lines: tuple[tuple[int, int], ...]  # (first, last) lines of unexpanded COPYs; not serialized
    data_references: list[DataReference] | None  # parse-built subscript/refmod index; not serialized

class CobolDivision(ASTNode):            # CobolDivision(division_name, location)
    division_name: str
    sections: list[CobolSection | CobolParagraph]  # PROCEDURE DIVISION without sections returns paragraphs here
    paragraphs: list[CobolParagraph]

class CobolSection(ASTNode):             # CobolSection(section_name, location)
    section_name: str
    paragraphs: list[CobolParagraph]
    data_items: list[CobolDataItem]
    is_declarative: bool                 # metadata "declarative" (between DECLARATIVES / END DECLARATIVES)

class CobolParagraph(ASTNode):           # CobolParagraph(paragraph_name, location)
    paragraph_name: str
    statements: list[CobolStatement]
```

Method groups on `CobolProgram`:

* **Structure:** `get_division`, `has_division`, `get_procedures`,
  `get_data_items`, `get_all_statements`, `find_statements`,
  `get_entry_statements`, `repository`, `user_function_names`,
  `user_function_calls`.
* **Units:** `program_units`, `find_program_unit`, `add_contained_program`,
  `enclosing_program`, `is_nested`, `nesting_depth`, `is_common`,
  `nested_program_called`.
* **Dialect queries:** `has_sql`, `has_ims`, `get_sql_statements`,
  `get_cics_statements`, `get_ims_statements`, `get_ims_interface_calls`,
  `uses_ims_interface`, `is_ims_dlitcbl_program`.
* **Stats / export:** `get_statistics`, `validate`, `to_dict(config=None)`,
  `to_json(config_or_indent=None)`.

`get_all_statements()` walks contained programs too, delegating cycle-safe
traversal to module-level `_collect_statements()` and
`_collect_nested_statements()` (reaching handler bodies through `.children`,
paragraph `.statements`, and `NESTED_BODY_ATTRS`,
[statements.md](statements.md#nested-statement-bodies)); results are cached
and invalidated by `add_division`.

FD/SD entries have no node class of their own: each level-01 record carries
`fd_file_name`, `fd_clauses`, and `fd_record_type` metadata (see
[../parser.md](../parser.md)).

### Program-unit attributes & nesting

* **`unit_kind`:** `"PROGRAM"` (default, omitted from JSON) or OO COBOL
  `"CLASS"` / `"FACTORY"` / `"OBJECT"` / `"METHOD"` (serialized as `unit_kind`;
  class -> factory/object -> methods via `contained_programs`) or `"FUNCTION"`
  (`FUNCTION-ID`, Enterprise COBOL 6.4, separately compiled like a stacked
  program). Identification metadata holds `unit_kind`, `inherits`,
  `program_attributes`, and `external_name` (on `FUNCTION`). PROCEDURE DIVISION
  metadata holds `returning_parameter`.
* **`repository()` / `user_function_names()` / `user_function_calls()`:**
  `repository()` returns CONFIGURATION SECTION `REPOSITORY` (`functions`,
  `intrinsic`, `all_intrinsic`, `classes`) or `None`; `user_function_names()`
  returns uppercased user-defined function names. `user_function_calls()` reads
  only *this* unit's statements (contained and stacked units report their own),
  only each statement's own expressions (`_own_expression_text`, so nested
  statements report at their own line), and ignores quoted literals (`DISPLAY
  'FUNCTION F(A)'` calls nothing).
* **Multi-program units & scope:**
  ```python
  ast.program_units()               # [self, *contained, recursively], source order
  ast.find_program_unit("INNERP")   # CobolProgram | None, case-insensitive
  ```
  Every analyzer is program-scoped, so multi-program files run once per unit
  (backing `LintAnalyzer` and CLI `--program NAME`; pinned by
  `tests/cobol/regression/test_nested_program_units.py`).
  All PROGRAM units hang off the first in `contained_programs`;
  `enclosing_program` distinguishes nesting from stacking (`None` for outermost
  or stacked; `add_contained_program` defaults it to the container and the
  parser corrects it). `is_nested`, `nesting_depth`, `is_common`, and
  `nested_program_called(name)` (COBOL scope: directly nested, `COMMON` nested
  in an enclosing unit, or a nested unit's own name; `None` = separately
  compiled) build on it. `to_dict()` emits `enclosing_program` (name or `null`
  for stacked) only on a contained unit whose nesting differs from the tree.

Each parsed unit builds a transient `data_references` list as procedure
statements are parsed. Its
`DataReference` records keep the data name, owning statement, direct and
qualified subscript text, reference-modification text, and qualifier/context
flags used by lint. The index is not serialized. Hand-built ASTs leave it as
`None`, which lets subscript analyzers retain their statement-text fallback.

## Serialization & JSON schema (`models/schema.py`)

`CobolProgram.to_json()` exports the full tree (`schema_version`, `node_type`,
`program_name`, `divisions`, `contained_programs`, `location`, `metadata`, plus
`unit_kind` when not `"PROGRAM"`). Optional keys are mostly emitted only when
non-empty. There is no JSON reader (removed 2026-11-24; reparse source instead).

* **AST JSON schema:** Root `CobolProgram.to_dict()` starts with
  `schema_version` (`models/schema.py` `AST_SCHEMA_VERSION`, `"1"`); contained
  units omit it. `AST_JSON_SCHEMA` (exported in `lucille.cobol.api`) pins the
  top level, root `node_type`, and optional `location` shape; validated by
  `tests/test_ast_schemas.py`.
* **Determinism:** `to_dict()["metadata"]["parser_version"]` is
  `lucille.cobol.__version__`, and there is no `created_at` — JSON for one
  input is byte-identical across runs.
* **Notable serialized keys:** `CobolDataItem.to_dict()` emits level-88
  children as `condition_names`; `CobolSection.to_dict()` emits level-66
  children as `renames_items`; `CallStatement.to_dict()` emits
  `not_on_exception` (and CALL handler statements are AST children so
  `find_all_by_type()` matches `get_all_statements()`);
  `CobolExpression.to_dict()` emits `operands`.

## Traversal & query helpers (`models/walk.py`)

* **`find_all_by_type()` / `find_first_by_type()`:** match either `node_type`
  (`"Statement"`, `"DataItem"`) or concrete class name (`"MoveStatement"`,
  `"CallStatement"`, `"ExecSQLStatement"`, `"IOReadStatement"`). All statement
  subclasses share `node_type == "Statement"` (distinguished in `to_dict()` by
  `statement_type`), so class names select specific verbs. Cached per
  `node_type`, returning a fresh copy on every call.
* **Dialect helpers:** `has_sql()` / `has_ims()` and `get_{sql,cics,ims}_statements()`
  classify via `program._exec_kind()`: any `sql_statements.ExecSQLStatement`
  subclass is SQL; `statement_type` `"EXEC CICS"` or `"EXEC-CICS"` is CICS
  (likewise IMS — both spaced and hyphenated forms must be accepted).
  `get_statistics()["statement_count"]` counts all `CobolStatement` instances
  including `EXEC_CICS`/`EXEC_IMS`; `procedure_count` counts only PROCEDURE
  DIVISION sections and paragraphs (excluding DATA DIVISION sections).
  Intrinsic-function / LE usage belongs to `LanguageEnvironmentAnalyzer` (keeps
  `models` below `analysis`).
* **`models/walk.py`:** shared traversal API used by analyzers, generators, and
  MCP tools:
  * `all_paragraphs(division)` — every PROCEDURE DIVISION paragraph (top-level
    and in sections, including unnamed leading paragraph), once each in source
    order (`None` -> `[]`).
  * `section_paragraphs(division)` — same, paired with upper-cased owning
    section name or `None`.
  * `own_statements(unit)` — a unit's own statements without contained
    programs'.
  * Re-exports `walk_statements` and `iter_clause_bodies`.
  (`RedundancyAnalyzer._collect_paragraphs` intentionally keeps its own
  sections-first order for pinned clone-group ordering.)

## See also

* [../ast-models.md](../ast-models.md) — routing page
* [data-items.md](data-items.md) — data items, `PictureClause`, `_storage.py`
* [statements.md](statements.md) — SQL/EXEC and PROCEDURE DIVISION statement nodes
* [../../../design/cobol/interface-contract.md](../../../design/cobol/interface-contract.md) — source location coordinates & public contracts
