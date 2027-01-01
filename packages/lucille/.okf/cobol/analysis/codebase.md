---
type: Module
title: Codebase Graph, Reference Checks and Unused Code
description: Tree-level cross-program analyzers -- CodebaseGraphBuilder / CopybookImpactAnalyzer (codebase.py, the CALL/COPY graph and disk cache), ReferenceChecker (reference_check.py), UnusedCodeAnalyzer (unused_code.py), and pointer to the JCL adapter.
tags: [analysis, codebase-graph, copybook-impact, reference-check, unused-code, call-graph]
timestamp: 2026-12-19T00:00:00Z
---

# Codebase Graph, Reference Checks and Unused Code

Whole-tree cross-program analyzers: building the CALL/COPY graph and computing
copybook change impact (`CodebaseGraphBuilder`, `CopybookImpactAnalyzer`),
verifying cross-file references (`ReferenceChecker`), and finding unused
copybooks and uncalled programs (`UnusedCodeAnalyzer`). Per-callee signatures,
CALL interface checks, and semantic AST diff live in
[interfaces-diff.md](interfaces-diff.md); field-level cross-program impact
lives in [lineage.md](lineage.md). Calling conventions:
[../analysis.md](../analysis.md#calling-conventions).

## Contents

* [CodebaseGraphBuilder / CopybookImpactAnalyzer](#codebasegraphbuilder--copybookimpactanalyzer)
* [Parts kept between builds](#parts-kept-between-builds)
* [ReferenceChecker / UnusedCodeAnalyzer](#referencechecker--unusedcodeanalyzer)
* [JCL](#jcl)
* [Caveats](#caveats)
* [See also](#see-also)

## CodebaseGraphBuilder / CopybookImpactAnalyzer

Walks a COBOL source tree via `batch.py` (parallel, fault-isolated) and builds
one deterministic graph of CALL and COPY edges. `CodebaseGraph.callers_of`,
`callees_of`, and `programs_using` read a lazy edge index (`_index()`, #55),
rebuilt if either edge list changes and dropped on pickle.

```python
from lucille.cobol.analysis.codebase import CodebaseGraphBuilder, CopybookImpactAnalyzer

builder = CodebaseGraphBuilder(copybook_paths=["./copybooks"])   # workers=, chunk_size=200,
                                                                 # encoding=None (#522), debug_lines=False
graph = builder.build_from_directory("./src", extensions=(".cbl", "cob"))
graph = builder.build(["a.cbl", "b.cbl"])       # explicit file list

graph.program_ids / graph.members
graph.callers_of("VALIDATE") / graph.callees_of("MAIN")
graph.programs_using("CUSTREC", transitive=True)   # through nested COPY chains
graph.cycles()                                     # CALL / CICS-LINK cycles
graph.to_dict() / graph.to_dot() / graph.to_mermaid()
graph.unresolved / graph.errors
graph.programs / graph.call_edges / graph.copy_edges

report = CopybookImpactAnalyzer(graph).analyze("CUSTREC")   # ImpactReport
report.direct_programs / report.transitive_programs / report.chains / report.fields / report.program_count
```

**Nodes, IDs, and scoping:**

* **Only PROGRAM and CLASS units are nodes (#500).** `FACTORY`/`OBJECT`/
  `METHOD-ID` (`_OO_MEMBER_KINDS`) are never CALL targets; their CALLs attach
  to the owning class (`_node_statements()`). `INVOKE` is not an edge.
* **Nested programs are scoped (#532).** `program_graph_ids()` qualifies
  nested units (`enclosing_program`) as `OUTER/INNER`; stacked/outer units
  keep `PROGRAM-ID`. CALL targets check `CobolProgram.nested_program_called()`
  first; CICS LINK/XCTL are global.
* **ENTRY names (#521).** `ProgramNode.entries` records each unit's `ENTRY`
  names; `_resolve_entry_names()` redirects matching CALL edges (when no
  PROGRAM-ID has that spelling) with `CallEdge.entry` set (duplicate ENTRYs
  across programs stay as written + `duplicate ENTRY X in ...` note; CICS
  LINK/XCTL not aliased).
* **Copybooks saved under a program suffix.** Discovery keeps a file only when
  `may_be_program` (`preprocess/path_resolver.py`) accepts it, excluding data-
  only copybooks saved as `.cbl` (malformed files still parse as errors).
* **Unique diagram IDs (#494).** `to_dot()` / `to_mermaid()` allocate IDs via
  `_NodeIds` (`P_` programs, `C_` members) so `_sanitize_id` collisions
  (`PAY#01`/`PAY@01`) never merge nodes.

**Call edges:** static `CALL "B"`, dynamic `CALL WS-TARGET` (via
`DynamicCallAnalyzer`; incomplete sets keep known targets with
`resolved=False`), `EXEC CICS LINK` / `XCTL` (`CallEdge.kind`: `call` /
`cics-link` / `cics-xctl` / `function`, #315; `PROGRAM('X')` read from
`literal_options`, `PROGRAM(WS-X)` via `resolve_variable`), and REPOSITORY-
declared user-defined `FUNCTION` calls (`CALL_KIND_FUNCTION`, via
`user_function_names()` + `language_env_analyzer.function_references`).
Dynamic sites also carry `site_values` / `site_values_incomplete` from
`DynamicCallAnalyzer._reaching_move()` (read by MCP `callers_of`). `cycles()`
skips `cics-xctl` (never returns) but includes `cics-link`.

**Copy edges:** collected by re-scanning raw source with
`extract_copy_statements(sql_include=True)` (expansion discards COPYs; DB2
`EXEC SQL INCLUDE` shares the `COPY` label, #295). Members resolve via
`PathResolver` using the written spelling (`statement.member_name`, #580) with
system stand-ins appended (`with_system_copybooks` in `__init__`). Nested
chains follow to leaves and report cycles rather than looping. Missing
`EXEC SQL INCLUDE SQLCA`/`SQLDA` (`_PRECOMPILER_MEMBERS`) and CICS
`DFHAID`/`DFHBMSCA` (`_CICS_SUPPLIED_MEMBERS`) keep their edge without an
`unresolved` note; missing COPY of SQLCA/SQLDA or missing DCLGEN INCLUDEs are
reported once per `(member, referrer)`. Copybooks are read via
`lucille.core.source_io.read_source`.

**Library-qualified COPY (#351) and nearest order:** caches key on `(written,
library)` (`_member_paths`/`_member_failures`) and resolved file path
(`_member_copies`). `CopyEdge` carries `library`, `parent_path` (for nested
edges), `source`, and `source_kind` (`"program"` / `"copybook"`).
`programs_using()` and `CopybookImpactAnalyzer` match edges via
`CopyEdge._is_parent` (same name and `parent_path` when present). Under
`LUCILLE_COPYBOOK_ORDER=nearest`, COPY edges resolve per program (`origin`
carried on nested `CopyEdge`s and keyed in `_member_paths`, serialized when
set; `_is_parent` joins only matching origins). `ImpactReport.paths` lists all
resolved files (union of `fields` + `unresolved` note if > 1). DOT/Mermaid
deduplicate rendered edges via `_rendered_copy_edges`.

**Data structures, determinism, and honesty:**

* `ProgramNode` holds `program_id` (file stem on parse failure + `unresolved`;
  non-existent paths emit `errors` + `unresolved` with no node, #325), `path`,
  `calls`, `copies` (direct), `parse_failed`; `to_dict()` adds
  `transitive_copies`.
* Parse failures still contribute COPY edges. Missing copybooks, unresolved
  dynamic CALLs, duplicate PROGRAM-IDs, multi-unit files, and REPLACING
  placeholder declarations (`05 :Q:-AMT`, `05 (9999-)AMT`, #356; filtered by
  `_PLACEHOLDER_DECLARATION` skipping `is_fixed_comment_line`) land in
  `unresolved`.
* Paths key by `str(Path(p))`; `extensions` is keyword-only (default
  `DEFAULT_PROGRAM_EXTENSIONS`); `build_from_directory` raises
  `NotADirectoryError` on non-directories. Output is byte-identical regardless
  of worker completion order.
* Incremental API: `build_from_results(paths, results)` wraps `begin_build()`,
  `absorb(batch_result, *, context=None) -> GraphPart` (a parse's
  `ProgramContext`, when given, is reused for the pre-pass and per-unit CICS
  value-tracker runs instead of building fresh trackers per unit),
  `absorb_missing(path)`, and
  `assemble(parts)` (duplicate PROGRAM-ID check, `_resolve_entry_names()`,
  sorting). `_absorb_parse` delegates missing/failed parses to
  `_absorb_missing_ast`, warnings/errors to `_record_parse_diagnostics`, and
  per-unit statement collection to `_absorb_unit` / `_absorb_unit_statement`;
  `CodebaseGraph.cycles()` splits adjacency and SCC popping into
  `_call_adjacency` / `_pop_cycle_component`. `CodebaseGraph.copy_sites` maps
  `file -> [(member, line)]` (not in `to_dict()`).

Backs `codebase-graph` and `copybook-impact`. Optional JCL attachment (`--jcl`,
`--proc-path`) joins jobs, steps, and datasets into the same graph (below).
Tests: `tests/cobol/unit/analysis/codebase/`,
`tests/cobol/unit/analysis/test_codebase_jcl.py`.

### JCL nodes in `CodebaseGraph` (`_codebase_jcl.py`)

`analysis/_codebase_jcl.py` reads JCL strictly through `lucille.cobol.jcl`
(never importing `lucille.jcl` directly, keeping `test_cross_language_imports.py`
clean):

* **Models:** `JobNode(job_name, path, steps, line)`, `StepNode(step_id, job_name,
  step_name, path, program, programs, procedure, line)`, `DatasetNode(name,
  is_temporary, readers, writers)`, `JclEdge(source, target, kind, ddname,
  disposition, launcher)` (`JCL_EDGE_EXECUTES = "executes"`,
  `JCL_EDGE_READS_DATASET = "reads_dataset"`,
  `JCL_EDGE_WRITES_DATASET = "writes_dataset"`).
* **`collect_jcl_graph(jcl_paths, *, proc_paths=())` -> `JclGraphData`:**
  walks files and directories (`DEFAULT_JCL_EXTENSIONS`, sniffing extensionless
  files during directory walks for a leading `//` card via
  `_looks_like_jcl_file` so `README`/`Makefile` are skipped), parses via
  `JclParser(proc_paths)`, classifies `DISP` (`NEW`/`MOD`/omitted ->
  `writes_dataset`, `SHR`/`OLD` -> `reads_dataset`), extracts launched programs
  via `JobStep.effective_programs()` (`IKJEFT01` `RUN PROGRAM`, `DFSRRC00`
  `PARM`), skips expanded procedure invocation wrappers while retaining
  unexpanded ones, and forwards parse errors / unresolved notes (including
  missing paths). Unresolved `*.step.dd` refs do not create dataset nodes.
* **Attachment & queries:** `CodebaseGraphBuilder(jcl_paths=..., proc_paths=...)`
  attaches JCL in `assemble()`, or call `builder.attach_jcl(graph, jcl_paths,
  proc_paths=...)` / `graph.attach_jcl(...)`. Query helpers:
  `graph.jobs_running(program_id)` and `graph.steps_for_dataset(dataset)`.
* **Serialization & rendering:** `CodebaseGraph.to_dict()` emits `jobs`,
  `steps`, `datasets`, `jcl_edges`, and their summary counts **only** when JCL
  is attached (preserving exact legacy keys otherwise). `to_dot()` /
  `to_mermaid()` render deduplicated job (`J_`), step (`S_`), and dataset
  (`D_`) node declarations plus `step`, `executes`, `reads_dataset`, and
  `writes_dataset` edges (declaring JCL-executed external programs as external
  nodes).

### Parts kept between builds

* `graph_part_to_json(part)` / `graph_part_from_json(held)` (on
  `lucille.cobol.api`) serialize `GraphPart` for the cache and scan DB.
* `builder.keep(cache_dir, part, spelled=PATH, own=STAMP)` stores a part
  computed externally (respelling its path/notes) for reuse by later `build()`
  calls; returns `False` for parts with errors or missing stamp.
* `CodebaseGraphBuilder(cache_dir=DIR)` caches per-file `GraphPart`s in
  `DIR/graph/` via `lucille.cobol._facts_cache.FactsCache`, keyed on copybook
  paths, encoding, `debug_lines`, code fingerprint, and `(mtime_ns, size)`
  stamps of the file, all resolved copybooks (nested incl.), and copybook
  dirs. Parts with errors are never cached; `_reported_failures` clears per
  file so cached parts are context-independent (`assemble` deduplicates).
  The copybook folders' stamps are worked out once per build
  (`_copybook_stamps`, reset by `begin_build`), not once per stored part.
  Byte-identical to uncached builds
  (`tests/cobol/unit/analysis/test_codebase_graph_cache.py`). Enabled via
  `--cache-dir` (default `lucille.core.state.area_dir("facts")`) /
  `--no-disk-cache` on `codebase-graph`, `copybook-impact`, and `unused`.

## ReferenceChecker / UnusedCodeAnalyzer

**`reference_check.py`**: `ReferenceChecker(copybook_paths=, callee_paths=,
proc_paths=, program_names=, debug_lines=).check(programs, jcl)` ->
`ReferenceCheckReport`. Parses each program once
(`parse_files_with_copybooks(..., skip_missing_copybooks=True)`, cached per
checker):

| rule | severity | source |
|---|---|---|
| `parse-error` | error | `add_parse_errors` (`UNREADABLE` if no result) |
| `missing-copybook` | error (`EXEC SQL INCLUDE`: warning) | `CobolProgram.omitted_copy_lines` mapped via expansion source map; notes when no copybook path is set |
| `undefined-name` | error | `LintAnalyzer(["undefined-name"])` (drops its skipped-COPY caveat since `missing-copybook` reports it) |
| `call-interface` | call-check's | `CalleeResolver.check_program` (lines mapped via source map) |
| `unresolved-call` | warning | static CALL not found by `CalleeResolver`, unless LE service (`le_service_signature`), `SYSTEM_CALL_TARGETS`, or in `program_names` |

Also checks each JCL member (`lucille.cobol.jcl.JclParser(proc_paths).parse_file`)
for `jcl-error` (`JclParseResult.errors`), `missing-proc` (missing PROC /
`INCLUDE` notes), `unknown-program` (warning: `effective_programs()` not on
callee path, not in `program_names`, and not `is_system_program` via
`SYSTEM_PROGRAM_PREFIXES` or `lucille.jcl.api.get_profile`), and `missing-dd`
(warning: step runs our program which OPENs a static non-OPTIONAL `ASSIGN` via
`normalize_ddname` missing from step DDs). Missing callee path skips CALL/PGM
lookups with a caveat. Findings sort by `(file, line, rule)`.

`ReferenceFinding.fingerprint()` is `(rule, kind, file, symbol, message with
"line N" normalised)` (line-free so moving code never resurfaces old
findings). `ReferenceCheckReport.new_since(base, label)` subtracts baseline
multiset into `preexisting`; `relativized(root)` normalizes to `/`;
`at_or_above(severity)` gates exit codes. Scope selection lives in the CLI
([../cli.md](../cli.md#check)).

**`unused_code.py`**: `UnusedCodeAnalyzer(graph, copybook_dirs, jcl_runs,
jcl_files).analyze()` -> `UnusedCodeReport` (delegating to `_analyze_copybooks`,
`_analyze_programs`, and `_append_caveats`):

* `unused_copybooks`: files under `copybook_dirs` whose member name is not in
  `graph.members` and path is no COPY edge's.
* `uncalled_programs`: non-contained programs (no `/` in id) whose id, `ENTRY`
  names, and stem are no external CALL target (self-calls and contained-unit
  calls excluded) and not run by any JCL step; JCL-started programs go to
  `jcl_entry_points` with `run_by` (`"FILE: JOB.STEP"`, from
  `jcl_runs_from_files`).
* Always emits caveats when applicable: unparsed programs, callers with
  unresolved dynamic CALLs, no JCL given, and invisible CICS/scheduler/other-
  language entry points.

## JCL

DD -> dataset bindings are parsed by `lucille.jcl` via the `lucille.cobol.jcl`
adapter (see [../jcl.md](../jcl.md)); `CodebaseGraph` attaches JCL job, step,
and dataset nodes through `analysis/_codebase_jcl.py` (`--jcl`, `--proc-path`).

## Caveats

`CodebaseGraph.to_dict()` and `ImpactReport.to_dict()` emit `caveats` from
`unresolved` (plus `error_caveats(errors)` on the graph). Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [interfaces-diff.md](interfaces-diff.md) -- `ProgramSignatureExtractor`, `CallInterfaceChecker`, `ProgramDiffer`
* [lineage.md](lineage.md) -- field-level cross-program impact and JCL bindings
* [dynamic-calls.md](dynamic-calls.md) -- `DynamicCallAnalyzer` and `_names.callee_names`
* [../batch.md](../batch.md) · [../preprocessing.md](../preprocessing.md) · [../jcl.md](../jcl.md) · [../cli.md](../cli.md#check) · [history](../history/analysis.md)
