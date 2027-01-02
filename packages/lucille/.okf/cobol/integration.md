---
type: Integration Contract
title: Backend Integration Contract
description: Summary of interface-contract.md — what the LegacyLens backend adapter (parser, DynamicCallAnalyzer, ProgramFlowAnalyzer, field lineage, program_structure dict) and lucille.mock (ProgramFixtureGenerator / FixtureBundle, bundle_version gate) call into lucille.cobol and expect back.
tags: [integration, backend, contract, lu cobol, lucille.mock, fixtures, lineage]
timestamp: 2026-11-24T00:00:00Z
resource: ../interface-contract.md
---
# Backend Integration Contract

<!-- okf:external CobolLegacyParser ParserResult CopybookResolver parse_content UnsupportedBundleVersionError -- backend adapter and lucille.mock names, not this package's -->

Two external consumers call into `lucille.cobol`; changing what they call, or
the shapes they get back, breaks them:

1. **The LegacyLens backend adapter** — `CobolLegacyParser` in
   `backend/src/parsers/cobol/parser.py`. Sections "Entry Points" through
   "File Extensions Handled" below.
2. **`lucille.mock`** — `lu mock generate --with-data` /
   `lu mock fixtures` call the generators package directly, and `splicer/semantic_diff.py`
   plus `jobstream/real_data.py` import `PlacedField`, `decode_field`, `classify_fields`,
   `classify_view_fields`, `mask_record_dicts`, and `mask_rows` from `lucille.cobol.api`
   (`mask_rows(..., categories=)` masks the fields a caller already classified, such as
   `classify_view_fields`' cross-view result, instead of classifying by name again;
   pinned by `tests/cobol/contracts/test_public_api_snapshot.py`). Section
   "Generators Surface (lucille.mock)".
3. **`lucille.workspace`** — imports only `lucille.cobol.api` (including `mask_rows`
   for `lu testdata --mask`, plus `FormatOptions`, `format_program`, `plan_rename`,
   `apply_rename`, `RenameEdit`, `RenamePlan`, `fixed_format_column_offset`, and
   `free_format_flags` for `lu lsp`, pinned by
   `tests/cobol/contracts/test_public_api_snapshot.py`).

> Canonical, authoritative text: [`design/cobol/interface-contract.md`](../../design/cobol/interface-contract.md)
> (repo root, the `resource` field above). This file is a summary; when they
> disagree the contract wins. Read it before changing any public API shape —
> a breaking change means bumping the relevant version field
> (`lineage_version`, `bundle_version`).

## Contents

* [Integration method](#integration-method)
* [Entry Points (backend adapter)](#entry-points-backend-adapter)
* [`CobolProgram` attributes the adapter reads](#cobolprogram-attributes-the-adapter-reads)
* [`parse_content()` keyword arguments](#parse_content-keyword-arguments)
* [Output: `program_structure` dict (built by the adapter)](#output-program_structure-dict-built-by-the-adapter)
* [`ParserResult` container (backend, `backend/src/parsers/base.py`)](#parserresult-container-backend-backendsrcparsersbasepy)
* [File Extensions Handled](#file-extensions-handled)
* [Generators Surface (lucille.mock)](#generators-surface-lucillemock)
* [See also](#see-also)

## Integration method

The backend **vendors** `lucille.cobol` into
`backend/_vendor/cobol-parser/` (it does not install from PyPI). Changes reach
it only by a manual sync:
```bash
cp -r src/lucille/cobol/ ../backend/_vendor/cobol-parser/lucille.cobol/
```

Import path in backend:
```python
from ..dependencies import CobolParser, CobolProgram, DialectType, ErrorRecoveryMode, \
    DynamicCallAnalyzer, ProgramFlowAnalyzer, CobolParseError
```

## Entry Points (backend adapter)

### 1. Parser construction + parse
```python
from lucille.cobol import CobolParser, DialectType, ErrorRecoveryMode

parser = CobolParser(
    dialect=DialectType.IBM_ENTERPRISE,       # must exist
    error_recovery=ErrorRecoveryMode.COLLECT_ALL,  # must exist
)                                              # must not raise on these values
parse_result = parser.parse(cleaned_content)           # no filename
parse_result = parser.parse(cleaned_content, filename) # with filename str
```

### 2. `ParseResult` attributes the adapter reads

| Attribute | Type | Notes |
|-----------|------|-------|
| `result.success` | `bool` | `True` = AST built **and** `errors` empty (`ast is not None and not errors`) |
| `result.ast` | `CobolProgram \| None` | May be **non-None when `success` is False**: `COLLECT_ALL` (and a partial `FAIL_FAST` parse) returns a partial AST alongside populated `errors`. `None` only on a lexer/preprocessing/I/O/internal failure or a `FAIL_FAST` stop. No division recognised (`"hello world"`, `""`) gives an empty `CobolProgram("UNKNOWN")` with no divisions plus a "No recognizable COBOL division found" error (#368, contract option (b)). `success` = "complete and error-free"; `ast is not None and ast.divisions` = "something usable exists" |
| `result.errors` | `list` | Each item has `.line_number` (`int \| None`) and `.message` (`str`) |
| `result.warnings` | `list` | Items stringified with `str()` |
| `result.statistics` | object \| None | Must have `.to_dict() -> dict` if not `None` |

### 3. `DynamicCallAnalyzer` (optional, fault-isolated)
```python
from lucille.cobol import DynamicCallAnalyzer
DynamicCallAnalyzer().analyze(parse_result.ast)   # mutates AST nodes in place
```
Absent -> the adapter falls back silently; wrapped in try/except.

### 4. `ProgramFlowAnalyzer` (optional, fault-isolated)
```python
from lucille.cobol import ProgramFlowAnalyzer
flow_dict = ProgramFlowAnalyzer().analyze(parse_result.ast).to_dict()  # must be a dict
```
Stored in `metadata["program_flow_data"]`; failure returns `None` without
blocking. Node `name` is the bare procedure name; when two paragraphs share a
name (different sections) each such node also has `qualified_name`
(`"X1 OF S2"`), and edges, `entry_points`, `exit_points`, `cycles`,
`unreachable_nodes` and branch `parent_proc` refer to it by that. Join edges
to nodes on `qualified_name ?? name`. The key is absent for unique names, so
such programs serialize unchanged (#258).

### 4b. Field lineage (optional, fault-isolated)
```python
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.lineage_graph import LineageGraph
from lucille.cobol.analysis.lineage_jcl import bindings_from_jobs, jobs_from_sources

report = FieldFlowAnalyzer().analyze(parse_result.ast).to_dict()   # per program
jobs, problems = jobs_from_sources({name: jcl_text}, {proc: proc_text})  # needs lu jcl
graph = LineageGraph(reports, *bindings_from_jobs(jobs))           # per organization
stored = graph.join_edges()                                         # list[dict]
graph = LineageGraph(reports, join_edges=stored)                    # query time
graph.impact(field, program=..., direction="forward"|"backward", depth=N).to_dict()

# Optional: keep the joins' caveats and unjoined DDs too
state = graph.join_state()      # {"edges": [...], "caveats": [str], "unjoined": [str]}
graph = LineageGraph(reports, join_edges=state["edges"],
                     join_caveats=state["caveats"], unjoined=state["unjoined"])
```
* The report dict carries **`lineage_version`** (currently `"2"`); any shape
  change (ports, edges, node keys) bumps it, and a stored report of another
  version must be recomputed, not read. `"2"` added literal-subscript
  occurrence nodes (`"R.AMT(3)"`, joined to `"R.AMT"` by inexact
  `kind="occurrence"` edges), `PROGRAM#RETURNING` linkage ports, `#n`
  suffixes on `qualified_name`s shared by several items (`"FILLER#2"`), an
  optional `occurs` key on `items`, and table fields mapped to every
  occurrence's bytes (inexact).
* `join_edges()` entries: `{source, target, kind, line, statement,
  confidence, cross}`, node keys as lists (`["P", program, kind, name,
  offset, length]`, `["D", dataset, offset, length]`, `["T", "TABLE.COLUMN"]`).
  Kinds: `dataset`, `copy`, `aggregate`, `call`, `table`, `opaque-call`,
  `table-alias` (`SCHEMA.T.C` <-> `T.C`, `confidence="candidate"`).
* `join_caveats=` / `unjoined=` are optional; without them a rebuilt graph
  re-derives only the opaque-callee caveat and has an empty `unjoined`. A
  rebuilt graph's `join_edges()` / `join_state()` return the edges it was
  built from.
* `ImpactResult.to_dict()` has `start_found` (False when nothing matched the
  start field / table / dataset).

### 5. Exception type
```python
from lucille.cobol import ParseError   # canonical base, src/lucille/cobol/_errors.py
```
The adapter catches `ParseError` and maps it to a structured error result.
`CobolParseError` (what the backend's import line names) is a
backward-compatible alias — the same class.

## `CobolProgram` attributes the adapter reads

| Attribute | Expected |
|-----------|----------|
| `program.program_name` | `str \| None` |
| `program.get_statistics()` | `dict` with at least `"total_lines": int` |

Everything else in the AST is read by the backend's own extractors
(`backend/src/parsers/cobol/extractors/`), which are updated there when AST
shapes change; they are the real documentation of the full-AST surface.

## `parse_content()` keyword arguments

```python
adapter.parse_content(content, filename=filename, copybook_registry=registry)
```
`copybook_registry` is **not** passed to `lucille.cobol`: the adapter injects
COPY members itself before `parser.parse()`, via any object with
`resolve(copybook_name: str) -> str | None` (the adapter's `CopybookResolver`
Protocol).

## Output: `program_structure` dict (built by the adapter)

```json
{
  "program_info": {
    "name": "<str>", "type": "COBOL",
    "language_version": "IBM Enterprise COBOL", "encoding": "utf-8",
    "line_count": 1200, "complexity_score": 12.5,
    "uses_cics": true, "uses_ims": false, "uses_mq": false,
    "is_transactional_likely": true, "is_batch_likely": false,
    "is_bmp_program": false,
    "is_copybook": true, "source_kind": "copybook", "copybook_name": "<str>"
  },
  "structure": {
    "sections": [{"name": "MAIN", "type": "section", "start_line": 10, "end_line": 50}],
    "variables": [{"name": "WS-COUNTER", "type": "PIC 9(4)", "definition_line": 20}],
    "procedures": [{"name": "MAIN-PARA", "start_line": 100, "end_line": 150, "calls": [], "called_by": []}]
  },
  "dependencies": {
    "includes": ["COPYBOOK-A"], "calls": ["SUBPROG1"],
    "databases": [{"name": "MYDB", "type": "DB2", "tables": ["ACCOUNTS"]}],
    "copy_statements": [], "file_io": [], "cics_commands": [], "mq_operations": []
  },
  "analysis": {
    "metrics": {}, "issues": [], "modernization_hints": [],
    "classification_hints": {}, "cics_indicators": {}, "ims_indicators": {},
    "mq_indicators": {}
  }
}
```
`is_copybook`, `source_kind` (`"copybook"` | `"procedure_copybook"` |
`"program"`) and `copybook_name` are present only for copybooks.
`variables` / `procedures` entries may carry further keys.

### Paths read by the backend relationship extractors (`backend/src/services/relationships/`)

| Path | Neo4j relationship |
|------|--------------------|
| `dependencies.calls` (list of `str`) | `CALLS` |
| `dependencies.includes` (list of `str`) | `COPYBOOK` |
| `dependencies.databases` (`{name, type, tables}`) | `USES_DB2` |
| `dependencies.cics_commands` | `USES_CICS` |
| `dependencies.mq_operations` | `USES_MQ` |
| `program_info.name` | the program's canonical name in the DB |

## `ParserResult` container (backend, `backend/src/parsers/base.py`)

```python
@dataclass
class ParserResult:
    success: bool
    program_structure: dict | None
    error_message: str | None   # prefixed, e.g. "COBOL_PARSE_ERROR: ..."
    metadata: dict              # parse timing, dialect, version, injection stats, program_flow_data
```
Error prefixes: `EMPTY_CONTENT`, `VALIDATION_FAILED`, `COBOL_PARSE_ERROR`,
`SYNTAX_ERROR`, `PARSE_FAILED`, `PERMISSION_ERROR`, `PARSER_INTERNAL_ERROR`,
`INTERNAL_ERROR`.

## File Extensions Handled

`.cbl`, `.cob`, `.cobol`, `.cpy`, `.copy` (and uppercase variants).
`.cpy`/`.copy` files are copybooks: the adapter wraps them in a synthetic
COBOL program shell before parsing and shifts line numbers back afterwards.

## Public modules for the other languages

Outside `lucille.cobol`, code imports cobol only through the package root,
`lucille.cobol.api` (the command line: `main(argv, prog) -> int` and
`command_help()`, see [cli.md](cli.md#entry-points-and-main); `deps(paths)`;
parsing, preprocessing, record layout and generated data,
the analyzers mock and `lucille.scan` run (`IMSSegmentAnalyzer` included; `DeadCodeAnalyzer` and `UnusedVariableAnalyzer` for the scan's stored metrics), the per-statement I/O facts `lucille.scan` formats (`file_io_facts`, `sql_fact`, `cics_file_fact`, `cics_file_facts`, `FileIOFact`, `SqlFact`, `CicsFileFact`, `sql_table_name`; see [analysis/data-use.md](analysis/data-use.md)), `parse_jcl` / `JclParseResult` for decks with their
COBOL DD bindings, project config (`load_project_config` / `ConfigError`; since 2.0.0 not the old cobol.yml reader), `SOURCE_SUFFIXES` / `COPYBOOK_SUFFIXES` (`_suffixes.py`, which also holds `head_names_program_id` and `head_starts_program`, the resolver's two program-source tests, internal; both read LF, CRLF and CR-only records; `head_starts_program` looks `PROGRAM_HEAD_CHARS` characters in, line ends counted as one),
`SYSTEM_COPYBOOK_DIR`: the CICS stand-ins, which mock's GnuCOBOL copies are
generated from, #67), `with_system_copybooks(paths)` (the paths with the
stand-in folder appended once; empty stays empty, as before),
`cached_copybook_lookups()` (a block inside which copybook probes, folder
listings and folder indexes are kept: `lu scan`'s workers, see
[preprocessing.md](preprocessing.md#copybook-path-resolution)),
`copybook_lookups_paused()` (the disk read again inside one, around
`lu scan`'s progress callback), `keep_copybook_lookups()` (one kept for the
rest of a worker process's thread: the facts store's workers),
`shadows_namesakes(member, path)` (whether a program's nearest file for an
unqualified COPY certainly answers it, so `lu scan` leaves the farther
namesakes out of its incremental context),
`lucille.cobol.ast` (every AST node class, the EXEC CICS / IMS nodes included,
the statement-body walkers with `ClauseAttr`, the attribute-name
constants, and `parse_exec_sql`, which `lucille.scan` uses for
the EXEC SQL statements the AST does not split). `.importlinter`
(`cobol-public`) enforces it for `src/`, `tests/test_public_imports.py` for
tests. Both modules only re-export; `api` does it lazily (PEP 562
`__getattr__` from `lucille.core.lazy.lazy_exports`, imported as `_lazy_exports`), so importing one name loads only that name's module. No cobol
module may import them back (that would cycle through the package root;
the test resolves relative imports and plain `import` statements too).
`COPYBOOK_SUFFIXES` is the base list every reader accepts; some readers
accept more members (`check`'s `.cpyb`/`.cbk`/`.inc`). `lucille.cobol.ast`'s
`CopyStatement` is the AST node, while the package root's `CopyStatement`
is the preprocessor's COPY record, a different class. Their `__all__` lists are pinned
by `tests/cobol/contracts/test_public_api_snapshot.py`, so adding or removing a
name is a deliberate, reviewed API change. lu mock imports nothing else
from cobol.

`lucille.scan` and `lucille.workspace` reach the facts cache's connection
handling through `api`: `SCAN_FILL_ENV` (the variable the scan's fill sets
for its children), `reusing_cache_connections` and `batched_cache_writes`
([batch.md](batch.md), incremental cache).

## Generators Surface (lucille.mock)

`lu mock generate --with-data` and `lu mock fixtures` call the
generators package, not the parser/analyzer entry points above. The full
`FixtureBundle` key-by-key schema, versioning policy and worked example live
in [`design/cobol/fixture-bundle-schema.md`](../../design/cobol/fixture-bundle-schema.md); see
also [generators.md](generators.md).

```python
from lucille.cobol.api import DataGeneratorOptions, ProgramFixtureGenerator

generator = ProgramFixtureGenerator(DataGeneratorOptions(rows=10))  # options optional
bundle = generator.generate_with_scenarios_from_file(
    "PROGRAM.cbl",
    copybook_paths=["path/to/copybooks"],   # optional
    mode="happy",                            # "happy" | "branches" | "all"
    seed=7,                                  # optional; a drawn seed is reported on bundle.seed
)
bundle.to_dict()   # input to lucille mock's bundle -> mock-surface join (--with-data)
bundle.to_json()   # `lu mock fixtures`'s entire stdout
```

| Symbol / key | lucille.mock use |
|---|---|
| `ProgramFixtureGenerator(options: DataGeneratorOptions \| None = None)` | constructor |
| `DataGeneratorOptions` | only `rows=` is ever overridden (from lucille mock's `--rows`, passed only when given) |
| `generate_with_scenarios_from_file(path, *, copybook_paths=None, callee_paths=None, mode="happy", seed=None) -> FixtureBundle` | the single entry point; lucille.mock passes only `copybook_paths`, `mode`, `seed` |
| `dict["bundle_version"]` | **the gate**: lucille.mock refuses the bundle (`UnsupportedBundleVersionError`, exit 1) unless it is `1` (`BUNDLE_VERSION`) |
| `BoundaryFixture` keys `category`, `key`, `direction`, `layout`, `sequence`, `terminal`, `status` (also `line`, `paragraph`, `provenance`, `unresolved`, read but not joined on) | joined to lucille mock's `mock_surface.BoundarySite`s by `(category, key)`; for SQL/CICS/DLI, `key` is a normalized shortest-unique-prefix of the EXEC text, computed by the same rule on both sides |
| `FieldSpec` keys `odo_controls`, `odo_counter_bounds` (additive, in every `layout`) | not read by lucille.mock; let a record-image writer pick which `OCCURS ... DEPENDING ON` occurrences a record holds |
| `Scenario` key `verification` (additive, `branches`/`all` only) | lucille cobol's verdict on whether the scenario's data satisfies its branch; lucille.mock renders an unverified one as a `*> UNVERIFIED:` comment |

**Versioning contract:** a change to `generate_with_scenarios_from_file`'s
signature, a key removed or retyped from `FixtureBundle` / `Scenario` /
`BoundaryFixture` / `Expectation`, or a key's meaning changed under an
unchanged name, is breaking — bump `bundle_version` so lucille mock's gate
fires. Additive keys and corrected *values* under unchanged meanings are not
bumps; the contract records two such cases and why:

* **Scenario targeting** — an arm whose only witness would rest on a
  fabricated constraint (comparisons against subscripted table elements,
  `IF <PIC X> IS NUMERIC`, ordering comparisons on alphanumeric fields) is
  not reported targeted, so such programs get fewer scenarios / lower
  `targeted` counts. Same keys, same meanings; truer values.
* **`PIC N` / `PIC G` width** — such fields are 2 bytes per character (IBM
  national/DBCS), so their `layout` length doubles and later fields' offsets
  shift. Same `int` byte-count keys; corrected values.

## See also

* [`design/cobol/interface-contract.md`](../../design/cobol/interface-contract.md) (repo root, canonical)
* [`design/cobol/fixture-bundle-schema.md`](../../design/cobol/fixture-bundle-schema.md)
* [generators.md](generators.md) — `ProgramFixtureGenerator`, `FixtureBundle`
* [analysis.md](analysis.md) — `ProgramFlowAnalyzer`, field lineage
* The backend's own OKF lives in the backend repo, under `.okf/services/` (sibling repo until it joins this one)
* [history](history/integration.md) — archived dated notes

## AST JSON schema (#63)

`lucille.cobol.api` also exports the fixed-format column helpers (`code_area`, `indicator`, `is_fixed_comment_line`, ...; see [preprocessing.md](preprocessing.md#column-helpers)) that lu mock reads a source line's margins with.

`lucille.cobol.api` also exports what `lucille.workspace`'s commands, built into cobol's command line, need (R11): `COMMAND_SLOTS` / `CommandBuilder` (`main(argv, prog, commands=...)`, `command_help(commands)`), the CLI helpers (`Subparsers`, `add_compact_arg`, `add_output_arg`, `widening_text` (the text of a widen report, for `change-scope --to`), `json_out`, `text_out`, `cli_fail`, `read_cli_source`, `render_envelope_text`, `QUESTIONS_HELP`, `Layout`, `discover_layout`), `ProjectConfig` and `resolve_dd_bindings`; see [../workspace/index.md](../workspace/index.md).

`RESULTS_TABLE` (the `file_results` DDL of `_facts_cache.py`) is exported for `lucille.scan.results`, which creates the table in the scan database. `graph_part_to_json` / `graph_part_from_json` (`analysis/codebase.py`) give one file's `GraphPart` as a JSON value and back, for `lucille.workspace`'s facts kept in the scan database. Since R11 slice 3 it also exports what the agent tools (`lucille.workspace.agent`, documented in [mcp.md](mcp.md)) read from cobol: the codebase graph (`CodebaseGraphBuilder`, `CallEdge`, `CopybookImpactAnalyzer`, `program_graph_ids`, the `CALL_KIND_*` constants), field lineage (`FieldFlowAnalyzer`, `LineageGraph`, `FIELD_FLOW_ITEM`, `reach_across_jobs`), lint (`LINT_SEVERITIES`, `filter_by_severity`, ...; `add_line_length_findings`, `apply_suppressions`, `apply_lint_source_map` (lint's `apply_source_map`, renamed beside field lineage's) and `copybook_item_names`, with which `lucille.scan.findings` lints each program on the parse the scan made, as `lu cobol lint` does), the JCL adapter (`JclParser`, `JclJob`, `JobStep`, `DDStatement`, `library_members`, `bindings_from_jobs`, `load_jobs`), `ProgramContext`, and former private helpers under public names (`normalize_member`, `normalize_program_name`, `MEMBER_SUFFIXES`, `contained_node_ids`, `stamp_body_origins`, `looks_fixed_format`, `repro_commands`, `REPRO_IN_RE`, `REPRO_OUT_RE`). The full list is the `API` snapshot in `tests/cobol/contracts/test_public_api_snapshot.py`.

`lucille.cobol.api` also exports `group_fragment_records` (a wrapped copybook's level 02-49 items with no 01 grouped under the made-up `<STEM>-RECORD`, in place; the MCP workspace runs it, #555) and `parse_copybook_records` (a copybook or a whole program's record roots, `COPY` expanded, each FILE SECTION record carrying its FD as `fd_file_name`), which the floorplan's Datasets view reads FD layouts with (`lucille.workspace.floorplan.datasets`).

`lucille.cobol.api` also exports `start_names` and `may_start` (the names a `reach` start can be found under in one program, and whether a start may be one of them): the MCP `value_reach` tool keeps the names per program and parses only the programs that may declare the start.

`lucille.cobol.api` also exports `ProcedureIndex`, `enclosing_section` and `statement_qualifier` (PERFORM / GO TO target resolution, read by lucille mock's reachability BFS, R10). It exports `AST_SCHEMA_VERSION` and `AST_JSON_SCHEMA`: the backend can check a program dict's `schema_version` before reading it (see `design/cobol/interface-contract.md`, "AST JSON schema").

## Masking key

`lucille.cobol.api.set_mask_key` sets the key masked values are hashed with;
the environment's `LUCILLE_MASK_KEY` wins over it.

Second 2026-12-09 install/CLI bug hunt: `lucille.cobol.api.facts_stamp_holds` (whether a stored facts-cache stamp still holds),
read by `lucille.scan.results`.
