---
type: Module
title: Codebase and Interface Analyzers
description: Cross-program and program-comparison analyzers -- CodebaseGraphBuilder / CopybookImpactAnalyzer (codebase.py, the CALL/COPY graph over a whole tree), ProgramSignatureExtractor (program_signature.py, what a callee expects from its callers), CallInterfaceChecker (call_interface.py, every CALL against that interface across files), and ProgramDiffer (ast_diff.py, behaviour-level diff of two ASTs); plus a pointer to the JCL adapter.
tags: [analysis, codebase-graph, copybook-impact, program-signature, call-check, ast-diff, call-graph]
timestamp: 2026-11-21T00:00:00Z
---

# Codebase and Interface Analyzers

The analyzers that look beyond one program's internals: the call and copy
graph of a whole source tree and the impact of changing a copybook
(`CodebaseGraphBuilder`, `CopybookImpactAnalyzer`), the calling interface a
program offers to *other* programs (`ProgramSignatureExtractor`), and what
changed in a program's behaviour between two versions (`ProgramDiffer`). Entry
points: `CodebaseGraphBuilder(...).build_from_directory(root)`,
`ProgramSignatureExtractor().analyze(ast)` / `extract_signatures(ast)`,
`ProgramDiffer().diff(old_ast, new_ast)`. Field-level cross-program impact is
in [lineage.md](lineage.md).

`CodebaseGraph.callers_of`, `callees_of` and `programs_using` read an edge
index built once (`_index()`, #55) and rebuilt when either edge list differs
from the copy it was built from (an unchanged list compares by element
identity, in C); the index is dropped when the graph is pickled.

## Contents

* [CodebaseGraphBuilder / CopybookImpactAnalyzer](#codebasegraphbuilder--copybookimpactanalyzer)
* [ProgramSignatureExtractor](#programsignatureextractor)
* [CallInterfaceChecker](#callinterfacechecker)
* [ProgramDiffer](#programdiffer)
* [ReferenceChecker / UnusedCodeAnalyzer](#referencechecker--unusedcodeanalyzer)
* [JCL](#jcl)
* [See also](#see-also)

## CodebaseGraphBuilder / CopybookImpactAnalyzer

The cross-program module. It walks a whole tree of COBOL source, parses every
file through `batch.py` (parallel, per-file fault isolation) and aggregates the
results into one graph with two kinds of edge:

* **Only PROGRAM and CLASS units are nodes (#500).** A FACTORY / OBJECT
  paragraph or a METHOD-ID (`unit_kind`, `_OO_MEMBER_KINDS`) cannot be the
  target of a CALL, so it is never a program id; what its statements CALL is
  attributed to its class (`_node_statements()`). `CALL 'AUDIT'` to an
  external program therefore no longer resolves to a method of that name,
  and two classes no longer raise "duplicate PROGRAM-ID FACTORY". INVOKE is
  still not an edge. Pinned by
  `tests/cobol/unit/analysis/codebase/`.
* **Diagram ids are unique per diagram (#494).** `to_dot()` / `to_mermaid()`
  take every node id from one `_NodeIds` allocator (`P_` programs, known and
  external alike, then `C_` members, pre-allocated in declaration order), so
  names `_sanitize_id` folds together (`PAY#01` / `PAY@01` / `PAY$01`,
  `PAY-RTN` / `PAY_RTN`) get `P_PAY_01`, `P_PAY_01_2`, ... instead of one
  merged node with false self-calls. A diagram without collisions is
  unchanged. The JSON output never had the problem. Pinned by
  `tests/cobol/unit/analysis/codebase/`.
* **Nested programs are not global (#532).** `program_graph_ids()` gives a
  nested PROGRAM unit (`CobolProgram.enclosing_program`, set by the parser)
  an id qualified by the programs it is nested in (`OUTER/INNER`); outermost
  and stacked units keep their PROGRAM-ID. A CALL's target goes through
  `CobolProgram.nested_program_called()` first -- a program nested directly
  in the caller, or a `COMMON` one nested in an enclosing unit, or a nested
  unit's own name -- and only otherwise names a separately compiled program,
  so `CALL 'INNER'` from another file is an edge to `INNER`, not to
  `OUTER/INNER`, and PGMA's and PGMB's nested `ERRHAND`s are `PGMA/ERRHAND`
  and `PGMB/ERRHAND`, never a duplicate PROGRAM-ID. CICS LINK/XCTL is not
  scoped (it goes through the CICS program definitions). Object-oriented
  units are not qualified. Pinned by
  `tests/cobol/unit/parser/` / `tests/cobol/unit/analysis/codebase/` / `tests/cobol/unit/test_portfolio.py`.
* **ENTRY names are call targets (#521).** Each `ProgramNode` records its
  unit's own `ENTRY 'name'` names (`entries`, uppercased; in `to_dict()` only
  when non-empty). After every file is absorbed, `_resolve_entry_names()`
  sends a `CALL` edge whose callee is an ENTRY name (and no PROGRAM-ID of that
  spelling) to the declaring program, keeping the name as `CallEdge.entry`
  (`to_dict()` only when set; DOT/Mermaid label `CALL ENTRY X`). An ENTRY two
  programs declare is left as written and, when CALLed, noted as
  `duplicate ENTRY X in ...`. CICS LINK/XCTL edges are not aliased. Pinned by
  `tests/cobol/unit/analysis/codebase/`.
* **Call edges** — `program A calls program B`, from static `CALL "B"` and from
  dynamic `CALL WS-TARGET` resolved through `DynamicCallAnalyzer`. A dynamic
  call whose value set that analyzer could not fully resolve still contributes
  its known targets, each marked `resolved=False`, so the edge set is never
  mistaken for an exhaustive one. `EXEC CICS LINK PROGRAM(...)` and `EXEC
  CICS XCTL PROGRAM(...)` are call edges too (#315), told apart by
  `CallEdge.kind` (`call` / `cics-link` / `cics-xctl` / `function`;
  `to_dict()` carries it). A `function` edge (`CALL_KIND_FUNCTION`, label
  `FUNCTION`) is a `FUNCTION name(...)` reference to a user-defined function
  the caller's REPOSITORY paragraph declares (`user_function_names()`, found
  by `language_env_analyzer.function_references`); an undeclared name is no
  edge, since IBM takes it for an intrinsic. The FUNCTION-ID unit is an
  ordinary graph node. `PROGRAM('X')` is static (read off `ExecCicsStatement.literal_options`,
  since `options` holds literals unquoted); `PROGRAM(WS-X)` takes
  `DynamicCallAnalyzer.resolve_variable("WS-X")`, the same values and
  incomplete flag `CALL WS-X` would get, or is reported in `unresolved`.
  Those values are every value the item takes in the unit. A dynamic site
  also gets `site_values` / `site_values_incomplete` metadata when a MOVE to
  its variable earlier in its own statement list decides the target, with
  only MOVEs / SETs leaving that storage alone, DISPLAY or CONTINUE between
  (`DynamicCallAnalyzer._reaching_move()`): `MOVE 'PGMB' TO WS-PGM` then
  `XCTL PROGRAM(WS-PGM)` in one WHEN branch reaches PGMB only. The MCP
  `callers_of` reads them per site; `possible_values` (the backend contract)
  is unchanged.
  `cycles()` skips XCTL edges: XCTL never returns, so a menu loop of XCTLs is
  not recursion; LINK cycles count. Chosen over a separate `transfer_edges`
  list so `callers_of` and impact questions see CICS callers with no change.
* **Copy edges** — `program A copies member X`, and `member X copies member Y`
  for nested copybooks. Collected by **re-scanning** each source with
  `extract_copy_statements()` rather than from an expanded parse, because
  expansion *consumes* the COPY statement and discards exactly the edge we are
  after. Members resolve to real files through the same `PathResolver` the
  expander uses, and with the member **as written** (`statement.member_name`,
  `_resolve_member(..., written=...)`), not the upper-cased basename that is
  the graph key -- `COPY ordrec.` on a case-sensitive filesystem and
  `COPY "sub/REC.cpy"` were unresolved here while the expander inlined them
  (#580). A nested chain is followed to its leaves and a circular pair
  (`A COPY B`, `B COPY A`) is reported, not looped on.
  A DB2 `EXEC SQL INCLUDE X END-EXEC` is a copy edge too (the scan passes
  `sql_include=True`), with the same `COPY` label and the same unresolved-member
  reporting as a COPY -- it is how SQLCA and DCLGEN members are normally pulled
  in, and `copybook-impact` on a DCLGEN returned nothing without it (#295).
  Nothing in the JSON/DOT/Mermaid output tells a COPY edge from an INCLUDE
  edge. An INCLUDE of `SQLCA` / `SQLDA` (`_PRECOMPILER_MEMBERS`) that is not on
  the path keeps its edge but adds no `unresolved` note. That is narrower than
  the expander, which skips *every* unresolvable INCLUDE silently: here a COPY
  of either, or an INCLUDE of any other missing member (a DCLGEN), is still
  reported -- once per member and referrer, even when one file both COPYs and
  INCLUDEs it. A COPY of `DFHAID` / `DFHBMSCA` (`_CICS_SUPPLIED_MEMBERS`, the
  bundled stand-ins) missing from the path is not reported either; the batch
  parse expands it from the stand-in (`skip_missing_copybooks=True`). The
  builder appends the stand-ins to whatever paths it is constructed with
  (`with_system_copybooks` in `__init__`), so those COPYs expand even for a
  caller that never heard of the stand-in folder.

```python
from lucille.cobol.analysis.codebase import CodebaseGraphBuilder, CopybookImpactAnalyzer

builder = CodebaseGraphBuilder(copybook_paths=["./copybooks"])   # also workers=, chunk_size=200,
                                                        # encoding=None (detected, #522), debug_lines=False
graph = builder.build_from_directory("./src", extensions=(".cbl", "cob"))
graph = builder.build(["a.cbl", "b.cbl"])       # or an explicit file list

graph.program_ids / graph.members
graph.callers_of("VALIDATE") / graph.callees_of("MAIN")
graph.programs_using("CUSTREC", transitive=True)   # through nested COPY chains
graph.cycles()                                     # CALL cycles
graph.to_dict() / graph.to_dot() / graph.to_mermaid()
graph.unresolved / graph.errors
graph.programs / graph.call_edges / graph.copy_edges   # the raw dataclass fields

report = CopybookImpactAnalyzer(graph).analyze("CUSTREC")   # ImpactReport
report.direct_programs / report.transitive_programs
report.chains          # the COPY nesting path to each affected program
report.fields          # data items the member contributes, when its file resolved
report.program_count
```

`ProgramNode` holds `program_id` (uppercased; the **file stem** when the file
would not parse, recorded as such in `unresolved`; a path that does not exist
is an input error -- `errors` entry `no such file or directory`, an
`unresolved` note, no node and no COPY scan, #325), `path`, `calls`, `copies`
(direct copybooks only) and `parse_failed` — with `parse_failed` true, `calls`
is "empty and unknown", not "empty and known". `CodebaseGraph.to_dict()` adds
`transitive_copies` (sorted list of all direct and transitively nested
copybooks, library-aware and cycle-safe) to each program entry. `CallEdge`
carries `is_dynamic` / `resolved` / `kind`; `CopyEdge` carries `member`, `path`
and `nested`, where for a nested edge `program` is the *outer member name*,
which is what makes a `PROG1 -> OUTER -> INNER` chain walkable in either
direction. `CopyEdge.to_dict()` also emits explicit `source` (same value as
`program`) and `source_kind` (`"program"` or `"copybook"`) fields alongside
`program` for backwards compatibility. A copybook member re-scanned for its nested COPY
statements is read with `lucille.core.source_io.read_source` (the shared
decoding policy), as `reference_check.py` reads the programs it scans.

**Library-qualified COPY (#351).** `COPY REC OF LIBA` and `COPY REC IN LIBB`
are two different files, so the builder's caches are keyed by more than the
member name: `_member_paths` / `_member_failures` on `(member as written,
library)`, and `_member_copies` on the resolved file path (its entries carry
the written spelling too, #580). A nested COPY is resolved with its
own `library_qualifier`, as the expander does. `CopyEdge` carries `library`
(the qualifier as written, case kept) and, for a nested edge, `parent_path` --
the outer member's file. `programs_using()` and `CopybookImpactAnalyzer` walk
up *edge by edge* (`CopyEdge._is_parent`: same name, and same file whenever the nested
edge has a `parent_path`), so `LIBB/REC -> INNER` reaches only the programs
whose `REC` resolved to `LIBB/REC.cpy` -- never a program whose `REC` did not
resolve at all. A hand-built nested edge with no `parent_path` matches by name
alone. `ImpactReport.paths`
lists every file the member name resolved to; with more than one, `fields` is
their union and `unresolved` says so. The DOT/Mermaid renderings still draw
one node per member *name*, and draw each `(program, member, nested)` edge once
(`_rendered_copy_edges`), however many files sit behind it.

Two rules hold throughout:

1. **A quiet report is never a complete one.** A file that would not parse lands
   in `errors` and still contributes its COPY edges (the COPY scan does not need
   a successful parse); a COPY whose member is off the search path, a dynamic
   CALL with no resolvable target, a duplicate `PROGRAM-ID`, a file holding
   several units — each lands in `unresolved` with a reason. So does a
   `copybook-impact` member whose data items are named by REPLACING
   placeholders, IBM `:TAG:` (`05 :Q:-AMT ...`, #356) or parenthesised
   (`05 (9999-)AMT ...`): their real names exist only once a
   `COPY ... REPLACING` fills the tag in, so they are left out of `fields`
   (the lexer reads them as one name spelled as written, and `_member_fields`
   drops every name `_PLACEHOLDER_DECLARATION` found, skipping comment lines by
   `is_fixed_comment_line`) and named in
   `unresolved` instead of vanishing.
2. **Determinism.** The same tree produces byte-identical `to_dict()`,
   `to_dot()` and `to_mermaid()`. Files are parsed in sorted order, every
   emitted list is sorted, and no `ProcessPoolExecutor` completion order reaches
   the output.

Paths are keyed by `str(Path(p))` — the spelling `BatchResult.path` returns — so
`./X.cbl` matches its parsed units instead of yielding a phantom program.
Extensions are accepted with or without a leading dot (`extensions` is
keyword-only, defaulting to `DEFAULT_PROGRAM_EXTENSIONS`). `_member_paths` /
`_member_copies` reset per build. `build_from_directory` raises
`NotADirectoryError` for a root that is not a directory — a mistyped root must
not read as "a codebase with no programs".

`build_from_results(paths, results)` is `build()` without the parse: the
caller hands one `BatchResult` per path (an iterable, consumed one at a time,
so a generator keeps one AST live). It is `begin_build()` (reset the
per-build caches), `absorb(batch_result)` per file -> a picklable
`GraphPart` (nodes, CALL edges, COPY edges from the raw text, unresolved,
errors, `unit_ids`, `declared` PROGRAM-IDs, `copy_sites`),
`absorb_missing(path)` for a path no result came back for, then
`assemble(parts)`: concatenation in order, the duplicate PROGRAM-ID check
across parts, `_resolve_entry_names()`, sorting. Parts are independent, so
the MCP server computes them per file in worker processes and keeps them
while the file is unchanged ([../mcp.md](../mcp.md)). `CodebaseGraph.copy_sites` (file
-> `(member, line)` of each COPY / EXEC SQL INCLUDE written in a program
file, source order) records the COPY scan's lines; it is not in `to_dict()`.

Backs the `codebase-graph` and `copybook-impact` CLI subcommands. Tests:
`tests/cobol/unit/analysis/codebase/`.

**Not yet joined to JCL.** The graph has `ProgramNode` / `CallEdge` / `CopyEdge`
and no job, step or dataset node, while `src/lucille/cobol/jcl/` already resolves
DD → dataset and step → program. The JCL joins live elsewhere: field lineage
(`analysis/lineage_jcl.py`, behind `field-impact --jcl` and `widen-check
--jcl`) and the MCP server's `jobs_running` / `dataset_users` / `jcl_job`
(`mcp/tools/jcl_*.py`), which answer "which job writes the dataset this program
reads". `codebase-graph` output has no JCL in it. See [jcl.md](../jcl.md).

### Parts kept between builds

`graph_part_to_json(part)` and `graph_part_from_json(held)` (on
`lucille.cobol.api`) give a `GraphPart` as a JSON value and back (None for a
value of another shape): the form the cache below keeps, and the one
`lucille.workspace` stores in the scan database.

`builder.keep(cache_dir, part, spelled=PATH, own=STAMP)` stores a part that
`absorb` gave for a file under another spelling of its path as the part of
`PATH` (the path in the part, in its nodes and quoted in its notes is
respelled), where a `build` with that `cache_dir` and the same settings
looks for it, with the stamps `build` would have stored; False (nothing
kept) for a part with errors or without the file's stamp from before the
parse. It is for a caller that parsed the file itself: `lucille.workspace`
keeps each program's part this way while it stores the facts in the scan
database, so the scan's `copybook-impact` run parses only what is left. The
caller answers for its parse being the one `build` makes.

`CodebaseGraphBuilder(cache_dir=DIR).build(...)` (and `build_from_directory`)
keeps each file's `GraphPart` in `DIR/graph/` through
`lucille.cobol._facts_cache.FactsCache` (imported at module level: it reads only `lucille.core`, so it is a leaf in the layer table), and the next build parses only the
files whose part is not current: the file itself, a copybook one of its COPY
edges resolved to (nested ones too), or a copybook directory changed
(`(mtime_ns, size)` stamps; the key holds the copybook paths, the encoding
and `debug_lines`, and the running code's fingerprint). A part with errors is
never kept, and one stored under another spelling of the path is not served
(its notes quote the spelling). With a cache each file is absorbed with its
own failure notes (`_reported_failures` cleared per file), so a stored part
does not depend on which files were parsed beside it; `assemble` drops the
repeats. The graph is the uncached one, byte for byte
(`tests/cobol/unit/analysis/test_codebase_graph_cache.py`; compared on 47
source trees when it was added).

The `codebase-graph`, `copybook-impact` and `unused` commands turn it on:
`--cache-dir DIR` (default: `lucille.core.state.area_dir("facts")`, the
per-user cache `lu cache info` shows) and `--no-disk-cache`. On AWS CardDemo
(31 programs) a second `copybook-impact` took 0.5 s against 5.0 s, and
14 s became 1 s on a 310-program copy of it (2026-11-28).

## ProgramSignatureExtractor

Every other program-scoped analyzer here answers a question about the program
it is given. This one answers a question about the program *someone else* is
calling: given `CALL "SUBPGM" USING ...`, what does SUBPGM actually expect —
how many operands, in what order, of what shape, and which of them it writes
back. `analyze()` takes a unit or its [`ProgramContext`](../analysis.md#calling-conventions), whose
cross-reference the direction pass reuses.

That is why `LinkageChecker` cannot cover it: that analyzer correlates CALL
statements against ENTRY statements *in the same source unit*, and on a real
mainframe a caller and its callee almost never share a file. The answer has to
be extracted from the callee and carried across, which is what this module
produces — a small, serializable, source-file-independent description.

Built from three sources that must agree and often do not:

1. `PROCEDURE DIVISION USING` — the primary (implicit) entry point, read from
   the division's `using_parameters` metadata (same place `LinkageChecker`
   reads).
2. `ENTRY "NAME" USING` statements — alternate entry points, each with its own
   operand list.
3. The LINKAGE SECTION — where those operands are declared, and therefore the
   only place a parameter's *shape* lives (PICTURE, USAGE, byte length, group).

```python
from lucille.cobol.analysis.program_signature import (
    ProgramSignatureExtractor, extract_signatures,
)

sig = ProgramSignatureExtractor().analyze(ast)      # ProgramSignature
sigs = extract_signatures(ast)                      # one per program_units()

sig.primary                     # the PROCEDURE DIVISION entry — what CALL "PROG"
                                # hits; None when it has no USING clause
sig.entry("ALTENTRY")           # look one up, case-insensitively
sig.entry_points[0].call_example()   # 'CALL "SUBPGM" USING WS-A, WS-B RETURNING WS-RC'
sig.entry_points[0].returning        # PROCEDURE DIVISION ... RETURNING operand
sig.undeclared_parameters       # named by USING, absent from LINKAGE
sig.unreferenced_linkage        # LINKAGE 01-items no USING clause names
sig.unchecked                   # what could not be determined exactly
```

`SignatureParameter` carries `name`, `position`, `declared`, `level`,
`picture`, `usage`, `byte_length`, `is_group`, `occurs`, `direction`,
`by_clause`, `location`, and a `declaration()` rendering the operand as a
caller would have to write it (a group item is described by level and length
rather than a fabricated picture). `EntryPoint.kind` is `"procedure-division"`
or `"entry-statement"`. On a FUNCTION-ID unit the primary entry has
`is_function=True` (serialized only when true) and `call_example()` is the
invoking reference, `FUNCTION DOUBLER(ARG-IN)`, not a CALL. `by_clause` is the callee's declared passing mode
(`"REFERENCE"` / `"VALUE"`, from the division's `using_parameter_modes`
metadata) on the primary entry, and from `EntryStatement.parameter_modes` on
an ENTRY statement's operands (see #402);
`call_example()` writes a `BY VALUE` / `BY REFERENCE` phrase only where the
mode changes (`CALL "E1" USING LK-A, BY VALUE LK-B RETURNING LK-R`). The
RETURNING item counts as named, so it is never `unreferenced_linkage`.

**Direction is graded, never guessed.** It comes from how the PROCEDURE
DIVISION uses each parameter, reusing xref's role vocabulary:

* `write` plus any read → `input-output`.
* A reference as a BY REFERENCE CALL argument or SQL host variable
  (`_AMBIGUOUS_ROLES`), with no write elsewhere → `unknown`, and listed in
  `unchecked`. A `BY CONTENT` / `BY VALUE` CALL argument is not ambiguous:
  the callee gets a copy, so xref records it `read` (as `call-argument` it
  would grade a parameter only passed on BY CONTENT `unknown`). A caller told
  "input-only" about a
  field the callee overwrites has been told something worse than nothing.
  xref files `ENTRY "X" USING p` itself under the CALL-argument role
  (`statement == "EntryStatement"`); those refs are dropped before grading,
  since naming an entry's own parameter neither reads nor writes it.
* A group whose fields xref reports as duplicated → `unknown`, rather than
  inferred from a same-named WORKING-STORAGE field.
* An operand the entry point takes `BY VALUE` is graded from the caller's
  side (`_as_passed`): `input-output` / `output` become `input`, since the
  callee writes only its own copy (#490); `unknown` stays. Per entry point:
  the same item BY REFERENCE on an ENTRY keeps `input-output` there.

Operand *order* is preserved verbatim from the USING clause and is sorted
nowhere in the module — it is the whole point of `call_example()`.

A parameter named in (1)/(2) but absent from (3) is `undeclared_parameters`
(a caller passing one is passing into nothing); a LINKAGE 01-item named by
neither is `unreferenced_linkage` (not an error on its own — `SET ADDRESS OF`
is legitimate — but the other half of the mismatch picture). ENTRY statements
belonging to *contained* programs are not the outer unit's.

The `program-signature` CLI subcommand reports **every** unit in the file by
default rather than the outermost: a caller may target a contained program as
readily as the outer one, and reporting only the outermost would hide the other
entry points from exactly the consumer that needs them. `--program` still
narrows. Tests: `tests/cobol/unit/analysis/test_program_signature.py`.

## CallInterfaceChecker

```python
report = CallInterfaceChecker(copybook_paths=[...]).check_files(paths)
# or .check_results(batch_results) / .check_programs([(path, ast), ...])
report.findings        # list[CallInterfaceFinding]: kind/severity/message/caller/
                       #   callee/path/line/callee_path/position/argument/parameter
report.checked_calls   # CALL sites matched to an entry among the files
report.external_calls  # target -> count: callee not among the files (not a finding)
report.unchecked       # what could not be compared, one line each
report.errors          # files that did not parse cleanly
```

**A group around an unexpanded `COPY` is never length-checked**
(`analysis/_copy_holes.items_with_copy_holes(unit)`, from the unit's
`omitted_copy_lines`): `01 WS-GMO. COPY CMQGMOV.` with the member missing
parsed as a zero-byte group and was a `length` error against any callee. A
group whose extent (its line to the line before the next item at its level
or above, at most to the PROCEDURE DIVISION) holds a blanked `COPY` is an
argument "whose layout holds a COPY that was not expanded", named in
`unchecked`; on the callee side `ProgramSignatureExtractor` leaves that
parameter's `byte_length` `None` and adds the same note to the signature's
`unchecked`.

Every CALL across a set of files against the entry it reaches
(`ProgramSignatureExtractor`'s entries: PROCEDURE DIVISION USING and every
ENTRY). `LinkageChecker` does count and mode only, and only within one file;
this is the cross-file one, and adds shape. Kinds: `argument-count` (error),
`passing-mode` (error: callee BY VALUE needs caller BY VALUE; callee BY
REFERENCE takes REFERENCE or CONTENT, or an address BY VALUE -- `ADDRESS OF x`
or a USAGE POINTER item -- whose length and usage are then not compared, only
noted, #294), `length` (shorter argument = error,
longer = info; shorter against a maximum-size buffer of at least
`MAX_BUFFER_BYTES` (32760: the `PIC X(32767)` idiom of a routine told the
real length another way) = info, sweep N2), `usage` (warning: storage class by `_USAGE_CLASS`, so COMP /
COMP-4 / BINARY agree; then numeric vs alphanumeric DISPLAY), `returning`
(warning, one side only). A callee with no USING has a zero-operand primary
entry. Targets: a static name, every `possible_values` target of a dynamic
CALL (an incomplete set is noted in `unchecked`; a set of more than one
name is flow-insensitive, so each finding against one of them gets
`possible_targets`, the message `dynamic CALL (possible target 'X', one of
N)` and severity capped at warning), and a nested program by
COBOL scope (`nested_program_called`, graph id `OUTER/INNER`). A target
declared in two files is not checked (noted).

Argument shapes (`_argument_shape`): a quoted literal is its unescaped length
(COBOL doubled quotes count as one byte), `X'..'` / `x'..'`
half its digits; numeric literals, figurative constants, `ADDRESS OF` /
`LENGTH OF`, `OMITTED`, a name declared twice, an OCCURS item without a
subscript and a reference modification without a literal length are compared
by count and mode only and named in `unchecked`. `(start:len)` with a literal
length is that many bytes; a subscripted element is one occurrence. Files are
parsed in chunks of `_CHUNK_SIZE` and reduced to `_Interface` / `_CallSite`
before the next chunk, so few ASTs are live at once. `check_results` puts each
CALL's line back on disk through `ParseResult.expansion_source_map`
(`_on_disk`): the program's own line, or, for a CALL COPYed in, the
copybook's line with `origin_file` set on the site and the finding
(`CallInterfaceFinding.file` is the file `line` counts; text and SARIF print
it, SARIF adds `program_file`). Without that, every line after an expanded
COPY was cited too low (sweep N1). `check_programs` and `CalleeResolver`
keep the parsed lines: `lint --callee-path` maps them itself. Backs the
`call-check` CLI subcommand. Over the 459 NIST programs: 121 checked calls, 0 findings.
Tests: `tests/cobol/unit/analysis/test_call_interface.py`.

`CalleeResolver(callee_paths, copybook_paths=...)` checks one program's CALLs
against callees found on disk (`find_callee_file`: `NAME` plus
`CALLEE_EXTENSIONS`, as written or lower case, first directory wins), parsing each
callee once per resolver. `check_program(path, ast)` returns a `CalleeCheck`
(`report`, `not_found`); a callee that fails to parse or has no PROCEDURE
DIVISION is noted in `unchecked`, never compared. It backs `lint
--callee-path` (the `call-check` lint rule, see
[lint.md](lint.md)). Tests: `tests/cobol/unit/analysis/test_bug_patterns.py`.

## ProgramDiffer

A line-based `diff` over COBOL answers "what lines moved", which is almost never
the question: COBOL is column-sensitive, so a reformat, a renumbered sequence
area or a re-indented Area B shifts every line without changing anything the
program does. This module answers the other question — *what changed in the
program's behavior* — by comparing two `CobolProgram` ASTs into a flat, sorted
`DiffChange` list.

```python
from lucille.cobol.analysis.ast_diff import ProgramDiffer

report = ProgramDiffer(rename_threshold=0.8).diff(old_ast, new_ast)
report.changes                  # sorted list[DiffChange]
report.changes_by_category()    # "program" | "file" | "data" | "procedure"
report.counts_by_kind()
report.to_text()                # the +/-/~ summary behind --format text
report.caveats                  # what could not be compared exactly
```

`DiffChange`: `kind`, `category`, `symbol`, `detail`, `old`, `new`,
`old_location`, `new_location`, and a `sign` property (`+` for `*-added`, `-`
for `*-removed`, `~` otherwise).

**What is compared.** Program level (`PROGRAM-ID`, which divisions exist, the
`PROCEDURE DIVISION USING` interface); files (per `SELECT`/`FD` name:
ORGANIZATION, ACCESS MODE, RECORD KEY, ALTERNATE keys, RELATIVE KEY, FILE
STATUS, ASSIGN, OPTIONAL, plus the FD's presence, record size, recording mode
and FD-vs-SD kind); data items keyed by section plus qualified path
(`WORKING-STORAGE:WS-TAB.WS-ENT` — PICTURE/USAGE/level/VALUE/OCCURS/REDEFINES
plus the SIGN / JUSTIFIED / SYNCHRONIZED / BLANK WHEN ZERO / EXTERNAL / GLOBAL
flags and level-88 names and values — an entry with no data-name, which the
parser names `ANONYMOUS-<level>-<line>`, is keyed as a positional `FILLER`,
so a line shift does not report it removed and re-added; and the **order of
each group's subordinates**, #545: a field reordered within its group is
`data-item-moved`, with its position and record-relative byte offset before
and after -- swapping two fields moves every offset after them, so it must
not diff clean. Same `SequenceMatcher` rule as procedures: an inserted or
removed field moves nothing, a swap reports one item; level-88 order is not
compared. Offsets come from `layout.offsets.compute_record_layout`, omitted
when ambiguous. Pinned by
`tests/cobol/unit/analysis/ast_diff/test_regressions.py`); procedures (the
unnamed paragraph holding statements before the first header, or a whole
header-less PROCEDURE DIVISION, is compared as `(PROCEDURE DIVISION)`
(`ast_diff.UNNAMED_PARAGRAPH`) -- skipped, every edit there diffed clean, #516;
adding a header to it reads as a rename; pinned by
`tests/cobol/unit/analysis/ast_diff/test_regressions.py`) (added,
removed, renamed,
**moved** — reordered without a body change, reported separately so a pure
reshuffle never reads as a rewrite — and body-changed); and statements within
matched paragraphs.

**Matching, in three stages**, each looking only at what the previous left over:

1. **By name**, case-insensitively (`Main-Para` *is* `MAIN-PARA`). Settles the
   overwhelming majority.
2. **By structural similarity.** Each leftover paragraph/section reduces to a
   *fingerprint* — the ordered sequence of statement kinds plus primary
   operands, nested branch bodies flattened in and tagged by branch (`IF/THEN`,
   `EVALUATE/WHEN2`, `READ/AT-END`). Pairs are scored with
   `difflib.SequenceMatcher`, considered best-score-first (ties broken by name,
   so the result never depends on dict or set ordering) and greedily paired at
   or above `rename_threshold` (default 0.8). An identical fingerprint under a
   different name is a **rename**, not an add plus a remove.
3. Whatever is still unmatched is a genuine add or remove.

Two deliberate refusals in stage 2: an **empty body never rename-matches**
(`SequenceMatcher` happily scores two empty sequences 1.0, and two paragraphs
that both contain nothing are evidence of nothing), and a **below-threshold pair
is reported as remove + add, never as a speculative rename** — an add+remove for
a rename is honest and easy to read past, a wrong rename actively misleads. The
near-miss is not discarded: it goes to `caveats` with its score, so a reader can
see the pair was considered and declined.

**Positions are relative order, not line numbers.** Matched procedures from both
sides run through `SequenceMatcher` and only those outside its matching blocks
are reported moved — so inserting one paragraph at the top does not report every
following paragraph as moved, and a pure reformat reports nothing at all. A
paragraph's owning section is compared *through the section match*
(`_report_moves`' `section_names`), so renaming a section moves none of its
paragraphs; one that leaves the renamed section for another is still moved
(#311).

**Spellings are not changes.** A PICTURE is compared by
its character positions, repeat factors written out (`_picture_positions`:
`X(2)` = `XX`, `S9(3)V9(2)` = `S999V99`), and a USAGE by its storage format
(`_canonical_usage`, the `_storage.py` synonym sets: `COMP` = `BINARY` =
`COMP-4` = `COMPUTATIONAL`, `COMP-3` = `PACKED-DECIMAL`). `COMP-5` stays
distinct from `COMP` (no truncation to the PICTURE). The change still reports
both strings as coded. A VALUE is compared by `_canonical_value` (#543):
figurative constants fold singular/plural (`ZERO` = `ZEROS` = `ZEROES`,
`HIGH-VALUE` = `HIGH-VALUES`, ...; `ALL` is kept and significant), a numeric
literal compares as a `Decimal` (`7` = `007`, `+5` = `5.0`), hex digits
case-insensitively, and a quoted literal's text case-sensitively (`'ab'` vs
`'AB'` is a change; before #543 it was not). Padding is still not modelled:
`'AB'` vs `'AB  '` on `PIC X(4)` reads as a change. Procedure-side
condition text is not canonicalized: `IF A = ZERO` -> `IF A = ZEROS` is a
`condition-changed`.

Statement comparison has dedicated signatures for MOVE, PERFORM, CALL, GO TO,
IF, EVALUATE, SEARCH, OPEN, EXEC SQL, EXEC CICS, COMPUTE,
INSPECT, STRING, UNSTRING, ACCEPT and DISPLAY. **Every other statement compares on its
operands, its rendered text *and* its own `to_dict()` fields** (locations and
nested statement bodies stripped — those are compared on their own), so an
unmodelled edit over-reports rather than reading as unchanged. The rendered
text alone is not enough: it is a truncated summary that omits STRING's INTO,
READ's INTO/KEY, WRITE's FROM, ..., so `STRING ... INTO A` → `INTO B` would
diff as no change.

COMPUTE's signature holds each target's rounding phrase (`rounding_of`), so
moving `ROUNDED` to another target or changing its `MODE` is a change (#517);
ADD / SUBTRACT / MULTIPLY / DIVIDE get the same through their `to_dict()`
(`rounded_targets`, `rounding_modes`).
The dedicated signatures carry the markers a value alone hides (#316): CALL
includes `is_dynamic` (`CALL 'X'` → `CALL X` is a `call-target-changed`, and
the detail text quotes a static target; CANCEL compares `program_names_literal` through its `to_dict()` and quotes literal names in the detail text, #479), and UNSTRING includes
`delimiter_all` (`DELIMITED BY ALL ','`) with a detail text spelling out
source, delimiters and INTO targets. STRING compares `groups` (which sources
each `DELIMITED BY` applies to, #576) and its detail text spells them out, so
moving a source between delimiter groups is a `statement-changed`. (WHEN selectors carry theirs via
`_selector_text`'s `FIG:` / `ID:` / quoted renderings, #313.)

Determinism: the same pair always produces byte-identical `to_dict()` — changes
sorted by category, symbol, kind then remaining fields (`_sort_key` is a total
order); caveats deduplicated and sorted; no set iterated without sorting.

Anything not compared exactly goes to `caveats`: a contained program unit, an
unrecognised nested clause, REPORT SECTION group clauses, level-66 RENAMES,
ENVIRONMENT/IDENTIFICATION content beyond the above, a duplicate procedure name,
a near-miss rename. Handler-body path segments come from
`HANDLER_CLAUSE_PHRASES` (`_SEGMENT_OVERRIDES`, keyed by `ClauseAttr`,
shortens AT END-OF-PAGE to `AT-EOP`). Tests:
`tests/cobol/unit/analysis/ast_diff/`.

A `WHEN` selector's text carries the parser's markers (see #313):
`FIG:SPACES` for a figurative constant, `ID:WS-B` for a data name,
`Literal:'SPACES'` for a quoted literal. The values alone are identical
once the lexer strips quotes, so without the markers `WHEN SPACES` ->
`WHEN 'SPACES'` would diff as "No structural changes".

**Known gaps**: statements outside any named paragraph are not compared, and
neither are contained programs (`diff` has no `--program` flag yet) — both are
recorded as caveats rather than silently skipped.

## ReferenceChecker / UnusedCodeAnalyzer

`reference_check.py`: `ReferenceChecker(copybook_paths=, callee_paths=,
proc_paths=, program_names=, debug_lines=).check(programs, jcl)` ->
`ReferenceCheckReport`. Each program is parsed once
(`parse_files_with_copybooks(..., skip_missing_copybooks=True)`, cached per
checker) and checked for:

| rule | severity | from |
|---|---|---|
| `parse-error` | error | `add_parse_errors` (kind `UNREADABLE` when there is no result) |
| `missing-copybook` | error (`EXEC SQL INCLUDE`: warning) | `CobolProgram.omitted_copy_lines` mapped through the expansion source map; the member read off that source line. Without a copybook path the message says no path is set |
| `undefined-name` | error | `LintAnalyzer(["undefined-name"])`; its "skipped: a COPY member was not expanded" caveat is dropped, the `missing-copybook` finding says it |
| `call-interface` | the call-check finding's | `CalleeResolver.check_program` (lines mapped through the source map) |
| `unresolved-call` | warning | a static CALL `CalleeResolver` found no file for, unless an LE service (`le_service_signature`), one of `SYSTEM_CALL_TARGETS` (DL/I, DB2, MQ, ...) or in `program_names` |

and each JCL member (`lucille.cobol.jcl.JclParser(proc_paths).parse_file`) for
`jcl-error` (`JclParseResult.errors`), `missing-proc` (the adapter's
`PROC X (line N): the procedure is neither ...` and lucille jcl's `INCLUDE
member X not found` unresolved notes), `unknown-program` (warning: a step's
`effective_programs()` with no file on the callee path, not in
`program_names`, and not `is_system_program` -- `SYSTEM_PROGRAM_PREFIXES`
or a lu jcl program profile, `lucille.jcl.api.get_profile`; lu jcl is always imported, so JCL is
always checked) and `missing-dd` (warning: the step runs
one of our programs, which OPENs a file whose static, non-OPTIONAL `ASSIGN`
-- `normalize_ddname` -- is a DD name the step does not code). No callee
path: no CALL / PGM lookups, a caveat. Findings sort by file, line, rule.

`ReferenceFinding.fingerprint()` is `(rule, kind, file, symbol, message with
"line N" normalised)`; `ReferenceCheckReport.new_since(base, label)` drops
the findings *base* has (multiset) and counts them in `preexisting`;
`relativized(root)` rewrites paths, with `/` on every OS. `at_or_above(severity)` is the gate.
**Invariant:** the fingerprint has no line number, so an edit that only
moves code does not resurface old findings; and *what* to check (copybook
users, callers, jobs) is the CLI's, from git (see [check](../cli.md#check)).

`unused_code.py`: `UnusedCodeAnalyzer(graph, copybook_dirs, jcl_runs,
jcl_files).analyze()` -> `UnusedCodeReport`. `unused_copybooks`: every file
under the copybook folders whose member name is not in `graph.members` and
whose path is no COPY edge's. `uncalled_programs`: programs whose id,
`ENTRY` names and file stem are no call edge's callee (a program's call to
itself or from one of its own contained programs does not count) and that no JCL step
runs (contained programs, ids with `/`, are skipped); programs a step runs
go to `jcl_entry_points` with `run_by` (`"FILE: JOB.STEP"`, from
`jcl_runs_from_files`). Caveats, always when they apply: programs that did
not parse, callers with an unresolved dynamic CALL, no JCL given, and that
CICS / scheduler / other-language starts are invisible.

## JCL

The `ddname -> dataset` binding a COBOL `SELECT ... ASSIGN TO` resolves
through, read from z/OS JCL by `lucille.jcl`; `lucille.cobol.jcl` is the adapter. It is not an analyzer
and shares no code with the COBOL pipeline; it has its own OKF file:
**[jcl.md](../jcl.md)**.
The codebase graph is not joined to it: see "Not yet joined to JCL" above.

## Caveats

`CodebaseGraph.to_dict()` and `ImpactReport.to_dict()` add `caveats` (their `unresolved` sentences, plus `error_caveats(errors)` for the graph); `CallInterfaceReport` adds `caveats` from `unchecked`, unreadable files and CALL targets outside the files. `ProgramSignature.to_dict()["caveats"]` is the shared gaps followed by `unchecked`; the `program-signature` CLI gathers every unit's at the top level (`PROG: ...` when there are several). `ProgramDiffer` adds each side's input caveats as `old: ` / `new: `, and the `diff` CLI each side's parse caveats (in `--format text` too). `DiffReport.to_text()` and `CallInterfaceReport.to_text()` end with the shared caveats block (`caveats_text`, [cli.md](../cli.md#output-format)); call-check's text no longer prints `unchecked:` lines, they are in that block. The shared shape: [analysis.md](../analysis.md#calling-conventions) ("Honest reports").

**Fail-soft lookups.** `ast_diff` (a statement that will not serialize for its clause key, a record layout for byte offsets) and `program_signature` (a parameter `compute_record_layout` cannot size) fall back to an empty key, no offsets or no length. Every such fallback logs at debug with the traceback (`logging.getLogger(module)`), so `logging.basicConfig(level=logging.DEBUG)` shows why an answer was left out (in the process doing the work: an `iter_isolated` worker started by spawn or forkserver has no handlers, so a parallel run drops these records); `tools/silent_except_ratchet.py` keeps new catch-alls from swallowing silently.

## See also

* `lucille.core.severity` -- the severity order `CallInterfaceChecker` and `ReferenceChecker` filter and gate on; `call-check --fail-on` uses `lucille.core.exit_codes`.
* [../analysis.md](../analysis.md) -- routing page, calling conventions (module-level imports only), module map
* [lineage.md](lineage.md) -- field-level impact across programs, datasets and tables
* [data-use.md](data-use.md) -- `LinkageChecker` (same-source CALL/ENTRY
  checks), `XrefAnalyzer` roles, `DynamicCallAnalyzer` and `_names.callee_names`
* [../batch.md](../batch.md) -- `parse_files`, which the graph builder uses
* [../preprocessing.md](../preprocessing.md) -- `extract_copy_statements`,
  `PathResolver`
* [../jcl.md](../jcl.md) -- DD → dataset bindings
* [../cli.md](../cli.md) -- `codebase-graph`, `copybook-impact`,
  `program-signature`, `diff`, `check`, `unused`
* [history](../history/analysis.md) -- archived dated notes

## Copybooks saved under a program suffix

`codebase` discovery keeps a member only when `may_be_program` (in
`preprocess/path_resolver.py`) says it can be a program: a member with data
entries and no division header or PROGRAM-ID is a copybook saved as `.cbl`
and is left out of the program list. A file that is neither (garbage, a
half-written member) still goes to the parse and is reported as an error.

Under `LUCILLE_COPYBOOK_ORDER=nearest` the graph resolves COPY edges per program (`origin`, nested members too) and keys `_member_paths` by it, so it picks the namesake expansion picks.

A nested `CopyEdge` carries `origin` (the program it was resolved for) under nearest order; `_is_parent` joins only edges of one origin, so `programs_using` and `transitive_copies` stay per program. `to_dict` writes `origin` only when set.
