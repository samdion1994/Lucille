---
type: Module
title: Control Flow and Code Quality Analyzers
description: ProgramFlowAnalyzer (the program_flow/ package CFG), DeadCodeAnalyzer, RecursionRiskAnalyzer, ComplexityAnalyzer, RedundancyAnalyzer (clones, paragraph fingerprints), TechnicalDebtAnalyzer and InputDependenceAnalyzer (decisions no input can change, unreachable code for coverage), plus the shared procedure-name index (_procedures.py), CICS terminators (_cics.py) and SQL WHENEVER handlers (_sql_whenever.py).
tags: [analysis, program-flow, dead-code, recursion-risk, complexity, redundancy, technical-debt, cfg]
timestamp: 2026-10-16T00:00:00Z
---

# Control Flow and Code Quality Analyzers

The analyzers that reason about *procedures* (paragraphs and sections) and how
control moves between them: the control-flow graph (`program_flow/`), dead
code, recursion risk, per-paragraph complexity, duplicate paragraphs and the
composite technical-debt score built from all of them. Entry points:
`ProgramFlowAnalyzer().analyze(ast)` and `DeadCodeAnalyzer().analyze(ast)`;
the others reuse their reports. Start with [Procedure roots and
terminators](#procedure-roots-and-terminators), which every analyzer here
shares, then the analyzer you need. Calling conventions shared by every
analyzer are in [../analysis.md](../analysis.md).

## Contents

* [Same-named procedures](#same-named-procedures)
* [Procedure roots and terminators](#procedure-roots-and-terminators)
* [DeadCodeAnalyzer](#deadcodeanalyzer)
* [ProgramFlowAnalyzer](#programflowanalyzer)
* [RecursionRiskAnalyzer](#recursionriskanalyzer)
* [ComplexityAnalyzer](#complexityanalyzer)
* [RedundancyAnalyzer](#redundancyanalyzer)
* [TechnicalDebtAnalyzer](#technicaldebtanalyzer)
* [InputDependenceAnalyzer](#inputdependenceanalyzer)
* [See also](#see-also)

## Same-named procedures

Two paragraphs may share a name when they sit in different sections
(`X1` in `S1` and `S2`). Analyzers must not key them by bare name (see #258;
the data-item half of the rule is in [data-use.md](data-use.md)).

- **Procedures** — `analysis/_procedures.py`: `ProcedureIndex.build(proc_div)`
  gives every section/paragraph a unique *key*: the bare name when unique,
  `"X1 OF S2"` when the name is shared. `resolve(name, qualifier,
  from_section)` applies the COBOL rule: the `OF`/`IN` qualifier (parser
  metadata `target_qualifier` / `thru_qualifier` on PERFORM and GO TO),
  else the paragraph of that name in the referencing statement's own
  section (`enclosing_section(stmt)` walks `.parent`), else the unique
  name; an ambiguous reference resolves to *every* candidate (keeps code
  alive, never hides it). Ranges, on keys: `span(key)` is what `PERFORM
  key` runs (a section: its header and every paragraph), `thru_range(start,
  end)` what `PERFORM start THRU end` runs (a section end through its last
  paragraph, #577; `None` for an unknown end or a backwards range),
  `section_paragraphs(key)`, `position(key)`. Every analyzer that resolves
  PERFORM / GO TO / THRU targets goes through it (R10): `program_flow`
  (scanner + `EdgeCollector.range_members`; a collector built without an index slices `ordered_procedures`), `DeadCodeAnalyzer`,
  `ComplexityAnalyzer`, `IOSequenceAnalyzer`, `RecursionRiskAnalyzer`
  (`_FlowIndex.perform_range` = `span`), the `perform-range` lint rules
  (`thru_range`), `BusinessRuleExtractor` and the constant folder /
  invocation counts (`const_fold._Procedures`). `tests/cobol/unit/analysis/
  test_procedure_ranges.py` pins one program (`X1` in two sections, `PERFORM
  X1 OF S2`, `PERFORM A THRU B` across them) to the same ranges in each.
- **Flow output contract** — `FlowNode.name` stays the bare name;
  `FlowNode.qualified_name` is set (and emitted by `to_dict`) only for a
  shared name; `FlowNode.key` is the one every edge `source`/`target`,
  `thru_target`, `range_members`, entry/exit point, cycle,
  `unreachable_nodes` entry and branch `parent_proc` uses. Consumers that
  join edges to nodes must join on `qualified_name ?? name`. Same
  `qualified_name` field on `DeadCodeItem` and `ProcedureComplexity`.

## Procedure roots and terminators

Both `DeadCodeAnalyzer` and `ProgramFlowAnalyzer` (and `IOSequenceAnalyzer`,
`ConstantFolder`) need the same answers to "where does control enter" and
"which statement ends a paragraph". Each has its own `_is_terminator`, kept in
step deliberately.

* **Source order.** Sections and top-level paragraphs are interleaved by
  `location.line` before they are walked: COBOL allows paragraphs before the
  first `SECTION`, and walking all section-owned paragraphs first made a
  section the entry point and reported the real first paragraph dead. With
  interleaving, every registration branch (SECTION header, section-owned
  paragraph, top-level paragraph) needs the `_procedure_names` dedup guard;
  a SECTION header registered over a same-named top-level paragraph keeps the
  `PARAGRAPH` entry, and `_section_paragraphs[name]` is still ensured via
  `.setdefault()`.
* **Entry point.** The first procedure that is *not* in a declarative section
  (control enters after `END DECLARATIVES`), or the leading sentences
  (`LEADING_SENTENCES_NODE`). Every declarative section and paragraph is
  referenced (`_collect_declaratives`); the flow analyzer registers each
  declarative *section* as an entry point after the real one
  (`FlowNode.is_declarative`, serialized when True) so it is never
  "unreachable". `IOSequenceAnalyzer._collect_procedures` skips declarative
  sections entirely: a USE procedure is not on the fall-through path and
  cannot be PERFORMed.
* **Runtime-invoked handlers.** `XML PARSE ... PROCESSING PROCEDURE p [THRU
  q]` is a reference in `DeadCodeAnalyzer._collect_xml_refs` and a
  PERFORM-shaped edge (`FlowEdgeType.XML_PROCESSING_PROCEDURE[_THRU]`,
  `EdgeCollector.process_xml_parse`); `EXEC CICS HANDLE AID|CONDITION|ABEND
  option(paragraph)` is a GO TO-shaped reference (`_collect_cics_handle_refs`,
  `FlowEdgeType.CICS_HANDLE`, `process_cics_handle` -- only option values
  naming a known procedure). Both are in `INTERNAL_EDGE_TYPES` and the
  PERFORM/GOTO sets the cycle classifier, complexity and the flowcharts read
  (`flowchart.py`'s label/verbose/perform/goto tables).
* **SQL WHENEVER handlers** (`_sql_whenever.py`, #349). `EXEC SQL WHENEVER
  SQLERROR|SQLWARNING|NOT FOUND GO TO p` (also `GOTO`, `:p`; the EXEC text
  collector leaves `GOTO:P`) is a precompiler directive, not a statement: it
  puts a `GO TO p` after every *executable* SQL statement that follows it in
  source order (line, column) until a later WHENEVER for the same condition
  replaces it (`CONTINUE` switches it off; DECLARE / INCLUDE / BEGIN|END
  DECLARE SECTION are not covered, but `DECLARE GLOBAL TEMPORARY TABLE` is:
  it is executable and sets SQLCODE, although the parser files it as a
  `DECLARE TABLE`). `whenever_coverage()` maps each covered
  SQL statement (by `id`) to its targets, once per analysis, and both
  consumers read it so they cannot disagree:
  `DeadCodeAnalyzer._collect_sql_whenever_refs` adds a GO TO-shaped reference
  **from the covered statement** (so it counts only once that statement's
  procedure is reached; WHENEVER is deliberately *not* in `_always_counts`),
  and `EdgeCollector.process_sql_whenever` draws a `FlowEdgeType.SQL_WHENEVER`
  edge from each procedure holding covered SQL (one per procedure/target).
  Drawing the edge from the directive's own paragraph is wrong: a
  never-performed "SQL setup" paragraph would make program flow call the
  handler unreachable while dead-code called it live. Pinned by
  `tests/cobol/unit/analysis/test_sql_whenever_references.py`.
* **Terminators.** A paragraph terminates (no fall-through into the next) when
  *any* of its **top-level** statements is a hard terminator -- not just the
  last one, since code after `STOP RUN.` is itself unreachable: `STOP RUN`
  (not `STOP 'literal'`, which only pauses for the operator), `GOBACK`, `EXIT
  PROGRAM`, a CICS terminator (below), any non-`DEPENDING` `GoStatement`
  (including the operand-less alterable `GO TO.`, which always jumps wherever
  an ALTER last pointed it), or `EXIT SECTION`. A terminator nested in one
  IF/EVALUATE arm does not count: a conditional GO TO or STOP RUN still lets
  the paragraph fall through when the condition is false. An **exhaustive**
  branch whose every arm terminates does (`_procedures.branch_terminates`,
  used by both `_is_terminator` copies, recursively): an IF with an ELSE, or
  an EVALUATE with a WHEN OTHER, every arm reaching a terminator -- the
  legacy `IF c GO TO A ELSE GO TO B END-IF` dispatch (#586). An empty WHEN
  shares the next WHEN's statements (`WHEN 1 WHEN 2 STOP RUN`); a trailing
  empty one counts as falling through. Pinned in
  `tests/cobol/unit/analysis/program_flow/`. A bare `SECTION` header
  has no statements of its own, so it never terminates. Known boundary: a
  terminator inside an unconditional inline `PERFORM ... END-PERFORM` is not a
  top-level statement and is not seen.
* **`EXIT SECTION`** passes control to the end of its section (outside a
  section the compiler rejects it). What happens after that is what happens
  off the section's last paragraph: dead-code's `_collect_exit_section_ref`
  credits the procedure after the section's last member only when the section
  keeps running (in `_fallthrough_sources` or `_sections_entered_by_jump`), so
  a PERFORMed section returns and credits nothing. In program-flow the scanner
  records the procedure in `exit_section_procedures` and
  `build_fall_through_edges` draws a `FALL_THROUGH` edge to the section's
  successor only when the section is fallen into (an incoming fall-through
  edge, tracked in the same pass) or in `ProgramFlowAnalyzer._sections_entered`
  (entry point / ENTRY, a written GO TO from another section, or the target of
  any other `GOTO_EDGE_TYPES` edge -- ALTER, CICS HANDLE, and any handler
  branch added to that set later -- wherever it is written). That gate is
  stricter than the plain last-paragraph fall-through. Pinned by
  `tests/cobol/unit/analysis/test_exit_section_and_alterable_goto.py`.
* **PERFORM-only procedures do not fall through.** `graph._sequential_procedures`
  (given `entry_points`, which the analyzer always passes) decides which
  procedures' ends run on via a reachability fixpoint matching
  `DeadCodeAnalyzer`: the reachable, non-terminating interior of every
  reachable performed range (walking source order via `_walk_performed_range`
  and stopping at unconditional terminators so bypassed intermediate paragraphs
  inside `PERFORM ... THRU` ranges stay unreachable, just as `find_unreachable_nodes`
  traverses runtime edges rather than blindly adding `range_members`), plus every
  procedure control reaches otherwise --
  the entry point and ENTRYs, declarative sections (wholesale), declarative
  procedures, and any target of a non-PERFORM edge (`GO TO`, `ALTER`,
  `CICS HANDLE`, `SQL WHENEVER`) from a reachable procedure that is not merely
  an in-range jump inside a `PERFORM THRU` (such as the `GO TO 1000-EXIT`
  idiom) or performed section, plus the successor of any such `free` procedure
  that does not terminate. A paragraph only ever PERFORMed, as its range's last
  procedure, gets no `FALL_THROUGH` edge (even if a dead paragraph sits before
  it or a `GO TO` inside its THRU range lands on its exit), so `program-flow`
  `unreachable_nodes` reconciles with `dead-code` on PERFORM-only paragraphs
  and the priming-read pattern (`PERFORM 1000-READ` then `PERFORM 2000-PROCESS
  UNTIL ...`, each performing 1000-READ) no longer shows a MIXED cycle.
  A section entered through one of its paragraphs (PERFORM or PERFORM THRU
  into its middle) does not free the rest of its members: only the range
  performed runs on, so `PERFORM 1000-READ` in `IO-SEC` leaves a later
  `3000-WRITE` unreachable and `PERFORM P-A THRU P-C` draws no `P-C -> P-D`
  (#842). Pinned by `tests/cobol/unit/program_fixtures/test_bundles.py` / `tests/cobol/unit/analysis/program_flow/` / `tests/cobol/unit/generators/data/layout/`,
  `tests/cobol/unit/analysis/program_flow/` and
  `TestFinding1RecursionPrimingRead`.
* **Own statements only.** Procedure names are local to a program unit, and
  `get_all_statements()` also returns every contained program's statements,
  so references (and `ProcedureScanner.collect_entry_points`) read only the
  unit's own statements; otherwise a nested `PERFORM HELPER` keeps the
  container's unrelated `HELPER` alive. Pinned by `TestContainedProgramScope`.

### CICS terminators (`_cics.py`, see #392)

Two rules. `cics_exit_kind(stmt)`: the command is `RETURN`, `XCTL` or
`ABEND`, which leave the program whenever they succeed. `cics_terminator_kind
(stmt)`: the same, minus a `RETURN` / `XCTL` carrying `RESP`, `RESP2` or
`NOHANDLE` (decision (a) on the issue: a failed command then continues at
the next statement); `ABEND` always is one. A static `CALL 'CEE3ABD'` or
`CALL 'ILBOABN0'` (`_abend.abend_call_target`, the non-returning IBM abend
services; site modules such as `ABEND` / `CKRABEND` are not assumed, #817,
unless the site names them: `_abend.set_site_abend_programs()` /
`using_site_abend_programs()`, set per file by the CLI from `--abend-program`
/ `project.abend_programs`, by `scan_one` from `ScanOptions.abend_programs`
and by the MCP `Workspace.site_settings()`; `set_*` is process-wide, the
`using_*` block thread-local and wins over it in its own thread)
is a terminator in both `DeadCodeAnalyzer._is_terminator` and the scanner's `_is_terminator` via `_abend.abend_call_terminates` (preserving fall-through when an `ON EXCEPTION` or `ON OVERFLOW` handler is present and does not itself terminate), sets
`FlowNode.has_abend_call`, adds an exit point with `exit_statement_kind`
`"CALL 'CEE3ABD'"`, and counts as a way out in
`RecursionRiskAnalyzer._has_escape`: a validation loop that abends on bad
data is `MEDIUM`, like its STOP RUN equivalent, not `HIGH`. Both `_is_terminator` copies
(`dead_code.py`, `program_flow/scanner.py`) use `cics_terminator_kind` and `abend_call_terminates`, so
neither draws fall-through past such a paragraph unless a recovery handler can continue. The scanner uses
`cics_exit_kind` for `FlowNode.has_cics_exit`, `exit_points` and
`exit_statement_kind` (`"EXEC CICS RETURN"`, ...), and
`RecursionRiskAnalyzer._has_escape` counts `has_cics_exit` as a way out --
so a retry loop ending in `RETURN TRANSID(...) RESP(...)`, the usual shop
form, is `MEDIUM` like the GOBACK equivalent, not a `HIGH` lint error
(review of PR #453: applying the RESP exemption to the escape flag too left
that loop HIGH). Pinned in `tests/cobol/unit/analysis/test_cics_terminators.py`.
`_cics.py` also holds `cics_identifier_options()` (the non-literal options
the data-use sweeps read, #588; see [data-use.md](data-use.md)).

## DeadCodeAnalyzer

```python
report: DeadCodeReport = DeadCodeAnalyzer().analyze(ast)
# report.dead_items: list[DeadCodeItem]   (name/procedure_type/location/qualified_name)
# report.total_procedures / .referenced_procedures
# report.fall_through_edges: set[(from, to)]  -- not in to_dict()
```

`fall_through_edges` holds the procedure-key pairs along which control can
actually run off one procedure into the next: recorded where the analysis
credits a fall-through (`_collect_fallthrough_refs`,
`_collect_exit_section_ref`, the in-section walk of
`_propagate_section_downward`, the in-range walk of `_mark_thru_ranges`).
The MCP `callers_of` keeps a flow-graph `FALL_THROUGH` caller only when its
pair is here (or its source is the flow graph's first entry point, e.g. the
`PROCEDURE DIVISION` leading-sentences node), issue #486.

**What "dead" means: unreachable from a root.** `analyze()` runs a
worklist from the roots -- the entry procedure (the first non-declarative
procedure, or the leading sentences), every DECLARATIVES section and
paragraph, ENTRY paragraphs and CICS HANDLE labels -- and a procedure's
statements count only once the procedure itself is reached, so a paragraph
PERFORMed only from dead code is dead too. A reached procedure references:

* **returning transfers** (`_referenced_names` only): PERFORM / `PERFORM ...
  THRU` targets, SORT/MERGE INPUT/OUTPUT PROCEDUREs, XML PARSE PROCESSING
  PROCEDURE -- control comes back, so they never license a fall-through out
  of their own end;
* **landing transfers** (also `_fallthrough_sources`): GO TO targets
  (incl. `DEPENDING ON`, read from `GoStatement.target_paragraphs`), ALTER
  `TO PROCEED TO` targets (not the ALTER's subject), ENTRY paragraphs, CICS
  HANDLE labels, and SQL `WHENEVER ... GO TO` targets of each covered SQL
  statement (`_sql_whenever.py`);
* **fall-through**: the next procedure in source order after a reached
  fall-through source that does not `_terminate` (any top-level STOP RUN,
  GOBACK, EXIT PROGRAM, `EXEC CICS RETURN/XCTL/ABEND` per `_cics.py`,
  non-DEPENDING GO TO incl. the alterable `GO TO.`, or a top-level EXIT
  SECTION);
* **section and range walks**: a referenced section's paragraphs are walked
  in order up to the first terminator (`_propagate_section_downward`); a
  `p THRU q` range is walked the same way (`_mark_thru_ranges`); a GO TO onto
  a THRU range end or a PERFORMed section's last paragraph (`_section_exits`)
  is a reference, not a fall-through source -- unless the jump can run
  outside a PERFORM of that range (#734, below).

`_ordered_procedures` matches source order (see [Procedure roots and
terminators](#procedure-roots-and-terminators)). Each rule below is pinned in
`tests/cobol/unit/analysis/dead_code/`; the dated write-ups behind them are in
the [history](../history/analysis.md).

### Rules and their reasons

* **Returning transfers never license a fall-through.** `_fallthrough_sources`
  (procedures control can land in *and keep running from*: the entry point,
  GO TO / ALTER `TO PROCEED TO` / ENTRY / CICS HANDLE / WHENEVER targets, and
  whatever is fallen into from one of those) is strictly smaller than
  `_referenced_names`. A PERFORM returns to its caller at the end of its
  range, so crediting a PERFORM target with a fall-through edge invents a
  path that cannot run and hides all dead code in the most common program
  shape (a `MAIN` of PERFORMs followed by the paragraphs it performs and an
  orphan). Pinned by `TestFallThroughOnlyEscapesReachableRuns`.
* **Fall-through needs a reached predecessor.** `_collect_fallthrough_refs`
  credits a procedure only when the one before it is itself a reached
  fall-through source that does not `_terminate`; without that gate a chain
  of unreached stubs after a `STOP RUN` would credit each other for standing
  next to one another. Pinned by `TestFallThroughReferences`.
* **Reachability is transitive** (#384): a worklist admits a procedure's
  statements to `_collect_references` only once the procedure is reached, so
  a paragraph PERFORMed only from dead code is dead (lint says "can never be
  reached"). THRU range ends and section exits are collected from *every*
  statement up front, which keeps each round monotone. Pinned by
  `TestTransitiveDeadCode`. Each round first admits the plain reference
  closure (`_fresh_refs`: names `_add_ref` added for the first time, so an
  inner round never rescans every procedure), and only then runs the
  fall-through pass, THRU walk and section propagation: one round per
  PERFORM link made a 300-paragraph chain cost 302 whole fall-through
  passes, quadratic (3.8 s at 40,000 lines, 0.38 s now, every report on
  the NIST and sample programs byte-identical).
  `regression/test_dead_code_perform_chain_rounds.py`.
* **THRU ranges are walked, not blanket-marked** (#381). Ranges are recorded
  during collection (`_thru_ranges`) and walked by `_mark_thru_ranges` right
  after `_collect_fallthrough_refs`, inside the worklist, in source order: a
  member is reached when the one before it was reached and does not
  `_terminate`, or when control lands in it -- any member in `_jump_targets`
  (every GO TO / ALTER / CICS HANDLE target, *including* range ends and
  section exits), so `GO TO P1-EXIT` inside a `PERFORM P0 THRU P2-EXIT` that
  nests `PERFORM P1 THRU P1-EXIT` still runs on into P2. An `EXIT SECTION`
  member (`_exits_section`) resumes the walk at the next section header in the
  range. Both ends stay referenced unconditionally; an obsolete stub every
  path jumps over is reported. Pinned by `TestThruRangeSkippedMembers` and
  `TestThruRangeNestedAndSectionExits`.
* **A GO TO onto a range end returns only inside a PERFORM of the range**
  (#734). Every plain GO TO onto a range end is recorded with the procedure
  it is written in (`_range_end_jumps`), and `_collect_fallthrough_refs`
  makes the range end a fall-through source when that procedure lies outside
  every THRU range closing on it (`_inside_range_to`, from `_range_starts`),
  sits in a PERFORMed range that closes before the range end, so the jump
  leaves that PERFORM (`_jumps_out_of_a_range`, from `_performed_ranges`:
  every PERFORM / SORT / MERGE / XML PARSE phrase, THRU or not), or is itself
  a fall-through source (fallen into, or gone to): on that path there is no
  PERFORM of the range to return to and the range end runs on. The two
  position tests are settled once, before the passes, against a
  procedure -> position dict and the sorted spans of `_performed_spans` (a
  `list.index` per test made 1,500 EXIT ranges take ~95 s); the forward
  pass then repeats until no jump from a fall-through source adds another. Only the #381 shape -- the
  jumping paragraph reached solely through the PERFORM -- keeps the paragraph
  after the range end dead. Found by running random programs under GnuCOBOL
  and checking no executed paragraph is reported dead. Pinned by
  `tests/cobol/unit/analysis/dead_code/test_regressions.py`.
* **A GO TO onto a middle member of a range runs on only to the range end**
  (DEAD-C1). A plain GO TO onto a procedure that is neither a range end nor a
  section exit is recorded with the procedure it is written in
  (`_inner_jumps`) instead of making its target a fall-through source at
  once. `_collect_fallthrough_refs` makes the target one only when no THRU
  range holds both the jumping procedure and the target, the jump leaves a
  PERFORMed range on the way (both in `_stays_in_a_range`, from
  `_range_ends`/`_range_starts` and `_performed_spans`), or the jumping
  procedure is itself a fall-through source. Otherwise the target is a jump
  target only, and `_mark_thru_ranges` walks from it to the range end, which
  returns. Before, `GO TO A3` inside `PERFORM A1 THRU A-EXIT` let control run
  on past A-EXIT and every paragraph after the range looked live (11 of 29
  dead paragraphs reported in one parser-eval program). Pinned by
  `tests/cobol/regression/test_goto_inside_thru_range_dead_c1.py`.
* **Section exits** (#312, the SECTION form of `GO TO nnnn-EXIT`). The last
  paragraph of every section a PERFORM / SORT / MERGE / XML PARSE runs
  (`_section_exits`) is treated like a THRU range end: a GO TO onto it is a
  reference, not a fall-through source, so it does not keep every later
  section alive. Exception: when the section is itself a fall-through source
  (fallen into, or a GO TO target) `_collect_fallthrough_refs` restores the
  exit as a fall-through source, and likewise when the section is entered by a
  jump from outside it (`_sections_entered_by_jump`: a GO TO written in
  another section, an ALTER, a CICS HANDLE, an ENTRY). Pinned by
  `TestSectionExitGoTo`.
* **Section propagation runs downward first.** `_propagate_section_downward`
  first walks each *directly* referenced section's paragraphs in order up to
  the first one that `_terminates` (a later paragraph is live only as a
  fall-through source of its own), and only then marks the parent section of
  a referenced paragraph. In the other order, `PERFORM child-paragraph` would
  bootstrap the section into "referenced" and resurrect every sibling.
  Pinned by `TestSectionPropagationDoesNotResurrectSiblings`.
* **ENTRY paragraphs are always referenced.** `_collect_entry_refs` marks the
  ENTRY statement's `section_name` (`CobolParagraph` overrides it to return
  its own paragraph name, so the `.parent` walk lands on the paragraph at any
  nesting depth), skipping a blank/whitespace-only literal exactly as
  `program_flow/scanner.py`'s `collect_entry_points` does. Pinned by
  `TestEntryReferences`.
* **ALTER references only its target.** `ALTER p TO PROCEED TO t` modifies a
  GO TO inside `p`; only `t` is an incoming jump (matching
  `edges.py::process_alter`). Pinned by
  `TestAlterReferences.test_alter_never_called_paragraph_is_dead`. A section
  qualifier on either name (`ALTER P IN S1 TO PROCEED TO T OF S2`) is kept on
  the alteration as `from_qualifier` / `to_qualifier` (present only when
  written) and both analyzers resolve through it, so a paragraph name two
  sections share lands on the named one (NIST OBNC2M).
* **Clone digests ignore call-target annotations.** `RedundancyAnalyzer`
  skips `possible_values`, `possible_values_incomplete` and
  `possible_values_tracked` (#46), which
  `DynamicCallAnalyzer` writes onto CALL and EXEC CICS LINK / XCTL / LOAD
  nodes, so a digest does not depend on what ran first on the same AST.
* **Computed GO TO targets come from `GoStatement.target_paragraphs`**, never
  from `operands` minus the DEPENDING ON variable: operands are deduplicated,
  so a target sharing its name with the variable would vanish. Same rule in
  `ProgramFlowAnalyzer.process_goto`; pinned by
  `test_goto_depending_target_sharing_name_with_variable` in both test files.
* **A self-referencing GO TO counts as an incoming edge** (there is no
  self-reference special case), so a paragraph whose only reference is a GO TO
  to itself is not dead code; `TechnicalDebtAnalyzer` surfaces it as
  unreachable instead.

**Reachability differs from `ProgramFlowAnalyzer` by design.**
`graph.build_fall_through_edges` emits a `FALL_THROUGH` edge between *any* two
adjacent non-terminating procedures, PERFORM targets included (except out of
a DECLARATIVES section: its last member, and an EXIT SECTION in it, get no
edge, since a USE procedure returns to the runtime -- `declarative_sections`,
#533; the edge into the next declarative section or past END DECLARATIVES
made MCP `callers_of("MAIN")` report the last USE paragraph), so
`flow_report.unreachable_nodes` under-reports the same way. Changing that is a
CFG-shape question with a much wider blast radius (flowcharts,
`ScenarioPlanner` arm reachability, `TechnicalDebtAnalyzer`'s
unreachable-node smell), so the two modules are allowed to disagree. A
consumer answering "can this paragraph run?" must ask `DeadCodeAnalyzer`:
the MCP tools do (`_reachability()` in `mcp/tools/common.py`, issue #486).

## ProgramFlowAnalyzer

```python
report: ProgramFlowReport = ProgramFlowAnalyzer().analyze(ast)
# report.nodes: list[FlowNode]   report.edges: list[FlowEdge]
# report.entry_points / .exit_points / .external_calls / .program_cancellations
# report.cycles / .cycle_details / .unreachable_nodes / .branch_nodes
```

Produces a control-flow graph between procedures (paragraphs/sections),
plus synthetic IF/EVALUATE branch nodes. `FlowEdgeType` members:
`PERFORM` / `PERFORM_THRU`, `GOTO` / `GOTO_DEPENDING`, `CALL` /
`CALL_DYNAMIC`, the SORT/MERGE/XML procedure edges
(`SORT_INPUT_PROCEDURE[_THRU]`, `SORT_OUTPUT_PROCEDURE[_THRU]`,
`MERGE_OUTPUT_PROCEDURE[_THRU]`, `XML_PROCESSING_PROCEDURE[_THRU]`),
`CICS_HANDLE`, `SQL_WHENEVER`, `ALTER`, `FALL_THROUGH`, and the branch-node
edges `IF_BRANCH` / `IF_THEN` / `IF_ELSE` / `EVALUATE_BRANCH` /
`EVALUATE_WHEN` / `EVALUATE_WHEN_OTHER`. `edges.py` groups them as
`INTERNAL_EDGE_TYPES` / `PERFORM_EDGE_TYPES` / `GOTO_EDGE_TYPES`.

THRU ranges expand to `FlowEdge.range_members`; cycles are classified in
`cycle_details`. Sentences written before the first paragraph/section
header become the node `LEADING_SENTENCES_NODE` (`"PROCEDURE DIVISION"`,
the program's entry; `scanner.leading_sentences()`, also used by
`ComplexityAnalyzer`).

### Package layout

`src/lucille/cobol/analysis/program_flow/` is a package of collaborators --
`models.py` (`FlowNode`/`FlowEdge`/`FlowEdgeType`/`BranchArm`/`BranchNode`/
`ProgramFlowReport`), `condition_text.py` / `statement_text.py` (text
rendering, below), `scanner.py` (`ProcedureScanner`: procedure collection; each
paragraph's statement walk is a `_ParagraphScan`, an explicit thunk stack
whose `visit` dispatches a statement through the ordered `_VISITORS` table
to one `_visit_*` method per statement kind, and `_mark_terminating` then
records top-level terminators and EXIT SECTION), `edges.py`
(`EdgeCollector`: PERFORM/GO TO/CALL/SORT/MERGE/CANCEL/ALTER edge
construction, `INTERNAL_EDGE_TYPES`/`PERFORM_EDGE_TYPES`/`GOTO_EDGE_TYPES`),
`cycles.py` (`detect_cycles`/`classify_cycles`, an explicit-stack DFS
reporting one cycle per back edge, deduplicated by canonical rotation so
parallel edges collapse but two orderings of one node set do not -- #47;
`tests/cobol/unit/analysis/test_program_flow_cycles.py`; the DFS runs over
every internal edge, then over the PERFORM edges alone and the GO TO edges
alone, so a PERFORM recursion or GO TO loop through a paragraph the merged
pass first finished by another path still surfaces with its own kind,
whatever order the PERFORMs are written in -- #203,
`tests/cobol/unit/analysis/program_flow/` / `tests/cobol/unit/analysis/test_recursion_risk.py`),
`graph.py` (`build_fall_through_edges`/`compute_convergence_nodes`/
`find_unreachable_nodes`), and `analyzer.py` (`ProgramFlowAnalyzer`
orchestrator). All public names import from `lucille.cobol.analysis.program_flow`.

### Graph rules

* **THRU range members are reachable.** `PERFORM A THRU C` (and SORT/MERGE
  procedure ranges) runs every paragraph the range spans, but the graph has
  explicit edges only to the endpoints; the intermediates ride in
  `FlowEdge.range_members`, and `find_unreachable_nodes` adds each member as a
  neighbor of the edge's source in its BFS adjacency. Cycle detection
  deliberately uses explicit edges only -- member hops have no
  `(source, target)` edge record and would misclassify cycles as `MIXED`.
  Pinned by `tests/cobol/unit/analysis/test_program_flow_thru_reachability.py`.
  When the THRU end is a SECTION, `range_members` runs through that
  section's last paragraph (`_section_last_member`), not just its header:
  stopping at the header left the section's paragraphs out of reachability,
  `recursion_risk`, the flowchart's `[THRU n]` and MCP `callers_of` (#577;
  `const_fold._range_statements` already did this).
* **Fall-through suppression reads `terminating_paragraphs` only.**
  `ProcedureScanner._scan_paragraph_statements` fills it with every paragraph
  holding a top-level terminator (`ProcedureScanner._is_terminator`, mirroring
  `DeadCodeAnalyzer._is_terminator`); `build_fall_through_edges` suppresses
  the edge for exactly those. `FlowNode.has_stop_run` / `has_goback` /
  `has_exit_program` mean "anywhere in the paragraph, nested arms included"
  and are used for flowchart terminal nodes and `is_exit_point`, never for
  suppression. A PERFORM earlier in the paragraph does not matter either:
  `MAIN. PERFORM HELPER. GO TO MAIN.` has no `MAIN -> HELPER` fall-through.
  Pinned by `TestProgramFlowFallThrough` and
  `test_terminator_earlier_in_paragraph_still_suppresses_fall_through` /
  `test_conditional_stop_run_inside_if_does_not_suppress_fall_through`.
* **`RETURN` is not an exit.** It reads the next SORT/MERGE record; the scanner
  never adds its paragraph to `_exit_points` nor records it as an exit
  statement (`node.has_return` is a separate flag).
* **Every clause body is scanned.** Unlike most analyzers (which walk
  `get_all_statements()`), the graph is built by a hand-rolled `scan()` that
  special-cases PERFORM inline blocks, CALL handlers and
  IF/EVALUATE/SEARCH/RETURN, then iterates the statement models'
  `HANDLER_CLAUSE_ATTRS` (AT END / INVALID KEY / AT EOP, ON SIZE ERROR, ON
  OVERFLOW, ON EXCEPTION, RECEIVE's NO DATA / WITH DATA, ...) in a final
  `else`; the XML/JSON PARSE/GENERATE
  branch queues its exception bodies too. An `id`-based `visited` set prevents
  double counting. A PERFORM / GO TO / CALL in a body the scan misses draws no
  edge and its target reads as unreachable. Pinned by
  `tests/cobol/unit/statement_drops/` / `tests/cobol/unit/data_items/` / `tests/cobol/unit/analysis/program_flow/` and
  `TestProgramFlowExceptionBodies`.

### Condition and statement text

`program_flow/condition_text.py`'s `render_condition_text(expr: CobolExpression
| None) -> str` walks a `ConditionalExpression`/`LogicalExpression` tree back
into readable COBOL (`"WS-EOF-SW = 'Y'"`, nested `AND`/`OR`/`NOT`
parenthesized), falling back through the node's raw `operands[0]`,
`metadata["raw_condition"]`, then its bare `expression_type` tag, so every
caller gets *something*. `BranchNode.condition_text` and the PERFORM UNTIL
guard carry it; both flowchart generators render it on IF/EVALUATE diamonds
and loop-test nodes.

`FlowNode.exit_statement_kind` / `exit_statement_location` are set by
`scanner.py` when a paragraph reaches `STOP RUN`, `GOBACK`, `EXIT PROGRAM` or a
CICS exit (`"EXEC CICS RETURN"`, ...). `to_dict()` emits them only when both are
set; the flowcharts draw a terminal node per exit (`shape=doublecircle` in DOT,
`(((...)))` + the `terminal` classDef in Mermaid) labeled `"{kind} @ {line}"`
(see generators.md's "Label fidelity"). First write wins
(`_record_exit_statement`).

`program_flow/statement_text.py`'s `summarize_statement(stmt) -> str` is a
compact COBOL-like one-liner (`"MOVE 8 TO RETURN-CODE"`, `"PERFORM
4000-CLEANUP"`, `"IF <rendered condition>"`) with type-specific branches for
MOVE/PERFORM/GO TO/CALL/SET/COMPUTE/ADD/SUBTRACT/MULTIPLY/DIVIDE/DISPLAY/IF/
EVALUATE/STOP/GOBACK/EXIT and a `statement_type + operands` fallback that
never raises, truncated to 48 chars; `summarize_arm(statements)` gives the
first statement's summary (`None` for an empty arm). `BranchArm.summary` holds
it for THEN/ELSE/WHEN/WHEN OTHER (`to_dict()` only when non-None); the
flowcharts render it instead of the bare keyword (see generators.md).
Clause fidelity matters because `lu cobol analyze diff` compares this text: `SET x
UP BY v` / `DOWN BY v` / `TO FALSE` are rendered as written, ADD/SUBTRACT take
their sources from `source_operands` and append ` GIVING ...`, MULTIPLY /
DIVIDE ... GIVING render `MULTIPLY x BY y GIVING z` / `DIVIDE x {INTO|BY} y
GIVING z [REMAINDER r]` from `division_mode` (the generic fallback dropped
INTO/BY, so `diff` showed `DIVIDE A B C -> DIVIDE A B C`; #495), PERFORM renders
` VARYING v FROM x BY y` / ` n TIMES` (the UNTIL guard is the diff renderer's
job, `ast_diff._statement_text`) and COMPUTE / ADD / SUBTRACT render each
receiver with its own `ROUNDED [MODE IS m]` (`rounding_of`; #274, #517).
An EVALUATE subject is narrowed with `isinstance(s, CobolExpression)` (not
`hasattr`, which mypy cannot narrow on).

## RecursionRiskAnalyzer

```python
report: RecursionRiskReport = RecursionRiskAnalyzer().analyze(ast)
# report.risks: list[RecursionRisk]
# RecursionRisk.mechanism: "PERFORM" | "GOTO" | "MIXED" | "CALL"
# RecursionRisk.severity: "HIGH" | "MEDIUM" | "LOW" (LOW: CALL into an IS RECURSIVE program)
# RecursionRisk: mechanism/severity/explanation/procedures/program/is_dynamic/has_escape
```

The units a program is written inside (`_enclosing_units`) are its
`enclosing_program` chain plus the object-oriented units above it, not every
`CobolProgram` parent: the tree keeps PROGRAM-ID units flat under the first,
so a stacked program was read as nested in it (a false container CALL risk,
and one walk of the first unit's statements per unit, #197).

Finds recursion-driven infinite-loop risks. Two mechanisms, both surfaced as
`RecursionRisk` entries with a `severity` and a plain-English `explanation`:

- **PERFORM/GO TO cycles** — reuses `ProgramFlowAnalyzer`'s `cycle_details`
  (an optional precomputed `ProgramFlowReport` can be passed via
  `analyze(ast, flow_report=...)`, or a [`ProgramContext`](../analysis.md#calling-conventions) in place of
  `ast`, to avoid a second pass). A
  `PERFORM_RECURSION` cycle (out-of-line paragraphs performing each other in
  a loop — invalid re-entrant PERFORM in standard COBOL) is always `HIGH`,
  independent of any UNTIL/TIMES/VARYING clause on the individual PERFORMs.
  A `GOTO_LOOP`/`MIXED` cycle is graded by `_has_escape` over the cycle's
  **strongly connected component** (`_components`, Tarjan over
  `_ESCAPE_EDGE_TYPES`), not the cycle alone: `HIGH` if no paragraph in the
  component has an edge leaving it or a program-terminating statement
  (`has_stop_run`/`has_goback`/`has_exit_program`/`has_cics_exit` on the
  `FlowNode`),
  `MEDIUM` otherwise. Grading per SCC rather than per cycle matters: two
  cycles sharing a paragraph would each "escape" into the other, so an
  inescapable `P1 -> P2 -> P1` / `P1 -> P3 -> P1` pair would read MEDIUM
  (see #393). `_has_escape` counts only edges that carry control to another
  paragraph (`_ESCAPE_EDGE_TYPES` = `INTERNAL_EDGE_TYPES` minus `IF_BRANCH` /
  `EVALUATE_BRANCH`): the synthetic branch edges target a branch node
  (`L1__IF_1`) that is never a cycle member, and counting them would make every
  GO TO loop holding an IF look escapable. `has_return` is a SORT/MERGE
  `RETURN sd-file`, **not** a terminator (otherwise every SORT
  output-procedure loop reads MEDIUM). Fall-through-only cycles are never
  reported (fall-through can't actually form a cycle).
  A `MIXED` cycle that is a PERFORM of a multi-procedure range (a SECTION
  with its paragraphs, or a THRU span) made from *inside* that range, every
  other hop a fall-through between its members, is reported as
  `mechanism="PERFORM"`, `HIGH` (`_reenters_own_perform_range`, #350): the
  range-level twin of `P. PERFORM P.`. `_closed_by_perform_range_end` (which
  drops the priming-read false positive) ends a SECTION's range at its last
  paragraph (`_perform_range`), not at the header node -- the header's
  fall-through into its first paragraph is not "leaving the range", so
  `S. S1. PERFORM S.` is reported. A hop that is both a PERFORM and the
  fall-through into the next paragraph (`21500. PERFORM 21510.` just above
  21510) is tried both ways: the cycle is dropped only when no choice of
  ways can run it (at most `_MAX_EITHER_HOPS` such hops; beyond that they
  are left out, as before). Taken by PERFORM, 21510 returns at its end, so
  its fall-through into 22203 (which PERFORMs 21500) cannot follow; on NIST
  this dropped ~2,950 of 3,543 reported cycles, the `WRITE-LINE. PERFORM
  WRT-LN.` support code among them (root-cause table 2026-11-13, O2).
- **Cost is linear per cycle** (#373). `cycle_details` holds one cycle per
  back edge with its full path, so the "GO TO restart" idiom (every
  paragraph may `GO TO 0000-START`) yields N cycles of length ~N. The edge
  maps, node map and PERFORM ranges are built once per report
  (`_FlowIndex`); `_closed_by_perform_range_end` collects the PERFORM-only
  hops' range ends then tests each fall-through-only hop by set lookup (each
  PERFORM-and-fall-through hop doubles the ways tried, capped);
  `_reenters_own_perform_range` needs exactly one non-fall-through hop; the
  escape test is cached per strongly connected component. 800 paragraphs:
  17 s -> 0.4 s, output unchanged. One risk per cycle is still reported (N
  near-identical risks for that idiom). Pinned by
  `tests/cobol/unit/analysis/test_recursion_risk.py` / `tests/cobol/unit/analysis/program_flow/`.
- **Self-recursive CALL** — a CALL (static, or dynamic and resolved via
  `DynamicCallAnalyzer`, read from the context's `dynamic_calls`, so one
  run serves the recursion check and `lu scan`'s call rows) whose target
  is a name the program answers to (`_names_answered_to`: its `PROGRAM-ID`
  plus every `ENTRY 'name'` in its own code -- a CALL to an alternate entry
  re-enters the same load module, #515; the container check below uses the
  same set). `HIGH`, or `LOW` when the
  `PROGRAM-ID` is declared `IS RECURSIVE` (re-entry legal; base case
  unverifiable). Only the unit's *own* statements are walked
  (`models.walk.own_statements`: `get_all_statements()` minus every
  contained program's own `get_all_statements()`), so a contained program's `CALL 'OUTER'` is not
  reported as the outer unit calling itself (see #274).
- **CALL to an enclosing program** (#274) — a contained program CALLing a
  program it is nested in (any `CobolProgram` up its `.parent` chain). The
  container is necessarily active while the contained program runs, so this
  is indirect recursion: `HIGH`, or `LOW` when that container is `IS
  RECURSIVE`. Reported on the *inner* unit, `program` = the container's name.

Exported from both `lucille.cobol.analysis` and the top-level `lucille.cobol`
package, same as `DeadCodeAnalyzer`/`ProgramFlowAnalyzer`. CLI:
`lu cobol lint --rule recursion-check <file.cbl>` (see cli.md).

## ComplexityAnalyzer

```python
report: ComplexityReport = ComplexityAnalyzer().analyze(ast, flow_report=None)
# report.procedures: list[ProcedureComplexity]
# report.total_complexity / .max_complexity / .mean_complexity / .goto_density (properties)
```

Per-paragraph/section McCabe-style cyclomatic complexity, computed by
walking each paragraph's own statement tree -- not the inter-paragraph CFG
`ProgramFlowAnalyzer` builds, since most COBOL complexity lives *inside* a
paragraph (IF/EVALUATE/SEARCH/loop-PERFORM, exception-handling clauses),
not in how paragraphs call each other. An optional precomputed
`ProgramFlowReport` can be passed via `flow_report=` (same convention as
`RecursionRiskAnalyzer`) to avoid a second pass, or a [`ProgramContext`](../analysis.md#calling-conventions)
in place of `ast`; `TechnicalDebtAnalyzer` below hands both its context.

**Two numbers per procedure**: `cyclomatic_complexity` (1 plus one decision
point per IF, per WHEN arm on EVALUATE/SEARCH excluding WHEN OTHER/default,
per loop-form PERFORM -- TIMES/UNTIL/VARYING, a bare `PERFORM target` is not
a decision point since it always runs exactly once; each AFTER phrase of a
PERFORM VARYING adds one more decision *and* one more nesting level, being a
nested loop with its own UNTIL, so the AFTER form scores what the nested
inline-PERFORM form does (#514) -- per target of a
computed `GO TO ... DEPENDING ON` (an N-way branch plus the out-of-range
fall-through, scored like an N-arm EVALUATE; a plain GO TO adds nothing and
neither changes nesting depth) -- and per *present* exception-handling
clause **pair** (the statement models' `HANDLER_CLAUSE_PAIRS`): AT END / NOT
AT END, INVALID KEY / NOT INVALID KEY, AT EOP / NOT AT EOP, ON SIZE ERROR /
NOT ON SIZE ERROR, ON OVERFLOW / NOT ON OVERFLOW, ON EXCEPTION / NOT ON
EXCEPTION, NO DATA / WITH DATA (RECEIVE) add 1 whether
one or both bodies are written -- they are the two outcomes of one test,
as IF ... ELSE is one decision; counting each body scored the recommended
explicit-both-outcomes style worse (#553). SEARCH's AT END adds nothing: a
SEARCH already has its not-found path and is scored one per WHEN);
`extended_complexity` adds one per boolean AND/OR operator in every
condition tree on top of that (`IF A AND B OR C` has more distinct paths
than a bare `IF A`, even though both are "one IF" for classic McCabe). Also
reports `max_nesting_depth` (only IF/EVALUATE/SEARCH/loop-PERFORM increase
it -- an exception clause's own body does not, a deliberate choice: nesting
depth here tracks control-flow block nesting, not exception-handling
depth), `fan_in`/`fan_out` (distinct PERFORM/GO TO neighbors, from
`flow_report.edges` filtered to `PERFORM_EDGE_TYPES | GOTO_EDGE_TYPES` --
excludes the synthetic IF/EVALUATE branch-node edges and CALL's
external-program targets, neither of which belong in an in-program fan
count), and a LOW/MODERATE/HIGH `rating` from `ComplexityThresholds`
(defaults `moderate=10`/`high=20`, overridable per analysis run).

**Walk mechanics.** Both bodies of each present pair are walked, from
`HANDLER_CLAUSE_PAIRS` (see [ast-models.md](../ast-models.md#nested-statement-bodies)),
on top of the generic `.children` walk; the `id()`-based visited set
prevents double counting where a body is also a child.

**A bare SECTION reports the trivial complexity of 1** -- a bare `SECTION`
header holds no statements of its own (same observation `dead_code.py` and
`program_flow/scanner.py` make), so there is nothing to walk.

**Same-named paragraphs are measured separately.** Flow nodes are keyed by
`ProcedureIndex` (`"DO-WORK OF SEC-TWO"`), so `_collect_paragraph_map` maps
each key to its own body and each row carries `qualified_name` (see #258).
Pinned by
`tests/cobol/unit/analysis/test_complexity.py::TestA8SameNamedParagraphs`.

`_BOOL_WORD_RE` (the AND/OR count behind `extended_complexity`) skips the OR
of a word operator's `OR EQUAL`.

CLI: `lu cobol analyze complexity <file.cbl>` (see cli.md).

## RedundancyAnalyzer

```python
report: RedundancyReport = RedundancyAnalyzer().analyze(
    ast, min_clone_statements=3, copybook_item_names=None
)
# report.dead_items / .unused_items: delegated straight from DeadCodeAnalyzer / UnusedVariableAnalyzer
# report.dead_ratio / .unused_ratio (properties)
# report.clone_groups: list[CloneGroup]
```

Two kinds of "redundant weight, not real work": unreferenced code/data
(delegates directly to `DeadCodeAnalyzer` and `UnusedVariableAnalyzer`,
reporting their items plus ratios) and duplicate (cloned) paragraphs, new in
this module. `copybook_item_names` goes straight to `UnusedVariableAnalyzer`,
so an unused field from a COPY carries `from_copybook: true`; the
`redundancy` subcommand works it out with `unused-variables`' helper
(`_copybook_item_names` in `cli/commands/analyze.py`) and `scan` from the
source map. Without it every such field said `false` (CMD-C5). The
comparison details it skips name clause bodies through `ClauseAttr`.

**Whole-paragraph structural clones only** -- no sub-paragraph sliding
window, no near-miss/type-3 similarity scoring, matching the design goal of
"exact, no similarity-threshold tuning, no false-positive debate." Two
kinds:

- **Type-1 (exact)**: identical statement types, operands, and condition
  text -- and everything else each statement does (#262, below). "Identical"
  is up to what COBOL itself ignores (#391): `_normalize_text` collapses
  every whitespace run outside a literal to one space and upper-cases all
  text outside a literal, for *both* types, so a line break inside a
  COMPUTE or condition, or a paragraph written in lowercase, does not hide a
  Type-1 clone. Literal text stays exactly as written:
  `DISPLAY "Done"` vs `display "DONE"` is not a clone.
- **Type-2 (renamed)**: identical statement-type/control-flow shape with
  identifier-shaped tokens (data-names, paragraph-names) consistently
  substituted with per-paragraph positional placeholders (`ID1`, `ID2`,
  ...) -- `MOVE WS-A TO WS-B` and `MOVE WS-X TO WS-Y` match. A changed
  *literal* never matches (even for Type-2): a literal is behavior, not a
  name, so quoted substrings are protected from substitution before the
  identifier regex runs. Keywords stored as plain values are kept verbatim
  too: the ACCEPT ... FROM source (DATE / TIME / a mnemonic), each CALL
  argument's passing mode (BY REFERENCE / CONTENT / VALUE), and SEARCH vs
  SEARCH ALL (#823); the intrinsic function name after `FUNCTION`, and an
  EXEC CICS statement's option keywords, each in source order, with a
  quoted option value re-quoted from `literal_options` (#938; the CICS
  options replace `cics_text`/`options` in the details).

`_Fingerprinter` builds a hashable nested-tuple fingerprint per paragraph
(not a flat token stream -- a flat sequence could conflate two differently-
nested trees that happen to serialize the same way; the nested-tuple shape
encodes tree structure unambiguously). Paragraphs are grouped by exact
fingerprint equality; Type-1 grouping runs first, and any paragraph already
in a Type-1 group of size >= 2 is excluded from the Type-2 pass, so a
paragraph is only ever reported in one clone group. That exclusion is by
paragraph *identity*, not by name: a paragraph name may repeat across
sections, and keying on the bare name lets one `P1` in a Type-1 group drop
another section's `P1` -- and with it a whole Type-2 group -- from the Type-2
pass (see #353). `CloneMember.name` is still the
bare uppercased paragraph name; a member whose name is shared with a
paragraph in another section also carries `qualified_name` (`"CALC OF
S1"`, the same `ProcedureIndex` key the flow graph and dead-code items use,
in `to_dict()` only when set). Join on `qualified_name or name`: matching
the bare name made every section's `CALC` a clone offender in `health`
when only one of them was a clone (#555). Groups below
`min_clone_statements` (default 3 -- two bare `EXIT.` paragraphs matching
each other isn't meaningful redundancy) are dropped.

**A leaf statement's fingerprint is its whole behaviour, not its operand
list** (see #262). `operands` is often just the identifier list (COMPUTE's is
`['A']`; the formula lives in `expression`), so `(type, operands)` alone would
call paragraphs differing only in a COMPUTE formula, ROUNDED (which receiver,
and its mode -- rounding modes are `_DETAIL_KEYWORDS`, never renamed; #517), an AT END /
INVALID KEY / ON SIZE ERROR / ON EXCEPTION body, `UPON`, `CORRESPONDING`, a
STRING delimiter or the INSPECT phrase Type-1 clones. A leaf is `(type,
operands, clauses, details)`: `clauses` fingerprints every present clause body
(`HANDLER_CLAUSE_ATTRS`, recursively through `_fp`, so
their statements also count towards `statement_count`), and `details` is the
statement's `to_dict()` minus `_DETAIL_SKIP_KEYS` (position, node
bookkeeping, what the tuple already holds, and `possible_values` -- a
`DynamicCallAnalyzer` annotation that would make a digest depend on analyzer
order). SEARCH adds its details (table, VARYING) and an inline PERFORM its
TIMES count / VARYING / TEST phrase the same way. Under Type-2, detail
strings are renamed like operands **except reserved words** (`_DETAIL_KEYWORDS`:
`_NON_IDENTIFIER_WORDS` + the lexer's keyword table + enum-like values the
models store, e.g. `LEADING`, `SIZE`, `TIMES`, `INPUT`), so `FOR ALL` vs
`FOR LEADING` is never a "consistent rename"; a dict keyed by data-names
(OPEN's file -> mode map) has its keys renamed too. **Digests are not
versioned**: when the fingerprint definition changes, digests stored by
earlier scans simply stop matching new ones. Known residual: the
parser stores some literals unquoted (an INSPECT `'X'`, a STRING
`DELIMITED BY 'X'`), so under Type-2 only, two such literals still read as a
consistent rename. Because case is folded outside quotes (#391),
`_unquoted_literals` and `_selector_text` re-quote the unquoted literals the
AST *marks* as literals (static CALL target, INVOKE method literal, STOP
literal, EVALUATE `WHEN` Literal with `quoted` and Range bounds with
`start_quoted` / `end_quoted`), so a case-only difference there still breaks
Type-1. Where the AST does not mark them -- CANCEL targets (marked since
#479 by `CancelStatement.program_names_literal`, not yet read here), ACCEPT ... FROM
ENVIRONMENT names, EXEC CICS option values, literal arguments inside a COMPUTE
`expression`, XML/JSON `clause_text` -- a case-only literal difference reads as
the same text, so Type-1 can group them.

**Reuses `unused_variables.py`'s `_NON_IDENTIFIER_WORDS`/quoted-text
handling verbatim** rather than re-deriving a second reserved-word list --
unlike the walking-discipline tuples other analysis modules duplicate
(those differ per module's own traversal needs), "is this token a real
data-name" is a single well-defined question both modules ask, and a second
list would just drift out of sync with the first for no benefit.

`_names.IDENTIFIER_TOKEN_RE` (the Type-2 renaming token) accepts a digit-led
user word (`1ST-NAME`); see [data-use.md](data-use.md).

### Paragraph fingerprints (cross-file clones)

`report.paragraph_fingerprints: list[ParagraphFingerprint]` -- per paragraph:
`name`, `location`, `statement_count`, and both digests (`type1`, `type2`) as
16-hex-character blake2b over a canonical serialization of the same
`_Fingerprinter` tuple the grouping uses; plus `body_lines` `[first, last]`,
the source lines the paragraph's statements span (header excluded, nested
statements included), which `scan` maps through a copybook source map into
`body_origin` (#470).

The reason it exists: `clone_groups` can only answer "which paragraphs in
*this* program duplicate each other". The commoner shape of COBOL
copy-paste is a paragraph cloned into a *different* program, where neither
copy is duplicated inside its own file and no clone group is reported at
all. Answering that needs the fingerprints, not the groups derived from
them, so the digests are reported and the grouping across programs is left
to whoever holds more than one report (`scan.cross_file_clone_groups`).

Computed by `_paragraph_fingerprints`, a pass of its own rather than a
restructuring of `_find_clone_groups` -- that would save one fingerprinting
sweep but rewrite the Type-1/Type-2 precedence logic this module's tests pin
precisely, and fingerprinting is immaterial next to the parse that produced
the AST. Both build through the same `_Fingerprinter` over the same
`_collect_paragraphs` order, so they cannot disagree (pinned by
`test_digests_agree_with_the_within_program_grouping`).

`_canonical` is written out rather than leaning on `repr()`: the digest
travels between processes and between programs, so identical structure must
serialize byte-identically on any interpreter forever, and `repr()` is a
debugging representation with no such guarantee. Strings are
length-prefixed so content cannot forge structure -- without it `("A,B",)`
and `("A", "B")` would collide.

`min_clone_statements` filters the emitted fingerprints as well as the
groups: a paragraph too small to be meaningful redundancy inside one program
is no more meaningful across two, and emitting every three-line paragraph in
a 5,000-file shop would dominate a scan's output.

CLI: `lu cobol analyze unused --inside <file.cbl> [--min-clone-statements N]` for the
full report (the only surface that exposes the fingerprints), and embedded in
`lu cobol analyze <file.cbl>`'s `redundancy_summary` as before. Across
files: `lu cobol analyze --tree --clones` (see cli.md and batch.md).

## TechnicalDebtAnalyzer

```python
report: TechnicalDebtReport = TechnicalDebtAnalyzer(weights=None, size_threshold=50).analyze(ast)
# report.score: float (0-100, higher = more debt); report.grade: "A".."F", or None (see below)
# report.parse_error_count / report.caveats  -- set from analyze(..., parse_error_count=N)
# report.components: list[ComponentBreakdown]  -- one per weighted component, each with its own findings
# report.top_offenders: list[OffenderProcedure]  -- worst procedures, with reasons
# report.complexity_summary / .redundancy_summary / .weights  -- echoed into to_dict()
```

Composite, explainable debt score combining `ComplexityAnalyzer`,
`RedundancyAnalyzer`, and control-flow smells from `ProgramFlowAnalyzer`/
`RecursionRiskAnalyzer` (all four sub-reports can be passed in precomputed
via keyword args to skip redundant passes). Every point on the score traces
to a named finding in some component's `findings` list -- never a bare,
unexplained number.

**Four weighted components** (`DebtWeights`, defaults `complexity=30`,
`redundancy=30`, `control_flow=30`, `size=10` -- sum 100 -- but any
positive weights work -- the composite normalizes by the weights' actual
sum): `complexity` (share of procedures rated MODERATE/HIGH, weighted units
`moderate*1 + high*3` over `3*total`), `redundancy` (mean of
`dead_ratio`/`unused_ratio`/cloned-statement ratio), `control_flow` (capped
penalties: GO TO density, `ALTER` usage via `find_all_by_type` on the
unit's own PROCEDURE division -- `ASTNode.find_all_by_type` is a *deep*,
cached subtree search via `traverse_depth_first()`, so called on the program
node it would also count every contained program's ALTERs against the
container (a contained program hangs off the `CobolProgram` node, never off
its divisions) -- HIGH-severity `RecursionRiskAnalyzer` risks, unreachable-node
ratio), `size` (share of procedures over `size_threshold`, default 50
statements). Final score is the weighted average of the four 0-100
component scores, clamped to `[0, 100]` and **rounded to the 2 decimals
`to_dict()` serializes before grading** (grading the raw float lets
accumulated noise like 10.000000000000002 push a score the JSON prints as
10.0 across the A/B band edge); grade bands are A <=
10, B <= 25, C <= 45, D <= 70, else F. The complexity/size components
carry a `"no procedures to rate"` finding (rather than an empty findings
list) on a program with no procedures, per the every-point-explained
contract. Pinned by
`tests/cobol/unit/analysis/test_technical_debt.py::TestA7GradeMatchesSerializedScore`.

**Parse errors withhold the grade** (see #397). A file that mostly failed to
parse hands over a near-empty AST, which would score 0.0 and grade "A".
`analyze(ast, parse_error_count=len(result.errors))` keeps the
score (computed over what was recovered) but sets `grade` to `None` and adds
a `caveats` entry; `to_dict()` always carries `parse_error_count` and
`caveats`. `copybook_error=` (why expansion failed when the caller fell
back to an unexpanded parse) withholds the grade the same way, with its own
caveat. `unexpanded_copybooks=` (members the parse left as written, not
found) keeps the grade but adds one caveat naming them, unless
`copybook_error` already withheld it (#897, Samuel's option 2: the
other analyzers report an unexpanded COPY as a caveat too). The `health`
subcommand passes the count and the members (`scan.unexpanded_members()`
over the parse warnings); since 2026-11-11 `scan` passes all three (it used to pass neither, so a file that failed to parse or to
expand still graded A/B in the portfolio). Pinned by `test_technical_debt.py::
TestParseErrorsWithholdTheGrade` and `test_complexity_health_subcommands.py::
TestHealthWithParseErrors`.

**`top_offenders`** ranks procedures by a severity score built from the
same underlying findings (HIGH complexity +30, MODERATE +10, each GO TO +3,
dead code +20, clone-group membership +15, unreachable +20, no-escape
recursion-cycle membership +25), truncated to `top_n` (default 5). A
paragraph whose only "offense" is a GOTO-to-itself is *not* reported as
dead code -- `DeadCodeAnalyzer` counts a self-referencing GO TO as an
incoming edge (it has no self-reference special case), so such a paragraph
surfaces via its `unreachable`/`no-escape recursion cycle` reasons instead;
confirmed empirically, not assumed, while writing this module's own tests.

CLI: `lu cobol analyze <file.cbl>` (see cli.md).

## InputDependenceAnalyzer

`src/lucille/cobol/analysis/input_dependence.py` (added 2026-11-07 for
lucille mock's `run --branch-coverage`). `InputDependenceAnalyzer().analyze(ast,
extra_inputs=())` answers, for every IF and EVALUATE, whether anything from
outside the program can change which way it goes. A decision no input can
change is evaluated the same way by every run from the program's entry point,
so an outcome a measured run never took is unreachable: the self-checking
FAIL branch of a NIST CCVS85 program, a flag nobody sets.
Its clause-outcome bodies are the statement models' `HANDLER_CLAUSE_ATTRS`
(see [ast-models.md](../ast-models.md)), not a private list.

* **Taint** per 01/77 storage root (REDEFINES / RENAMES share their record).
  Seeds: FILE SECTION and LINKAGE records, EXTERNAL items, FILE STATUS /
  RELATIVE KEY items, the RECORD VARYING DEPENDING ON item a READ sets,
  in a contained program every data name an enclosing program declares and
  the unit does not (its GLOBAL items and files, #857),
  runtime-set special registers, and whatever CALL,
  ACCEPT, READ INTO, RETURN, EXEC SQL / CICS / DLI, INVOKE and XML / JSON
  write, plus `extra_inputs` (a test case's setup MOVE targets).
* **Implicit flow** through a statement-level CFG: a decision's region is
  what it reaches before its immediate post-dominator; writes in the region
  of an input-dependent decision are tainted. Clause handlers (AT END,
  INVALID KEY, ON SIZE ERROR, ...), DECLARATIVES, SORT INPUT / OUTPUT
  PROCEDUREs and ALTERed GO TOs are event decisions. An IF / EVALUATE
  whose own operands name an environment function (`FUNCTION CURRENT-DATE`,
  `RANDOM`, ...) is input-dependent, reason "reads the clock (...)" or
  "reads the environment (...)" (#857). Iterated to a fixpoint.
* **The CFG** has one copy of each procedure per PERFORM-return context;
  reachability matches calls to returns (valid paths), so the FAIL paragraph
  right after PASS is not reached by falling out of a PERFORMed PASS.
* **`report.unreachable(taken, executed_lines=None)`** prunes the untaken
  outcomes of input-independent decisions (`taken` maps `(kind, line)` to
  the outcome indexes measured; two decisions on one line are never pruned)
  and, with `executed_lines`, the never-run bodies of input-independent
  clause decisions. It returns `UnreachableResult`: `paragraphs`,
  `outcomes` and `statements` with a reason, `REASON_DEAD` (nothing reaches
  it at all) or `REASON_FIXED` / "reached only through decision outcomes no
  input can take".
* **Value pass** (`src/lucille/cobol/analysis/_values.py`, added 2026-11-07): a
  forward pass over the same graph carrying WORKING-STORAGE / LOCAL-STORAGE
  bytes as far as they are known (VALUE clauses, MOVE, ADD / SUBTRACT; any
  other write forgets whole 01 records). It keeps a stack of PERFORM return
  points, so a shared paragraph (CCVS `PRINT-DETAIL`, `BAIL-OUT`,
  `FAIL-ROUTINE`) is judged with each caller's values, and an IF it can
  decide sends a state down one branch only. Bytes are known, unknown, or
  "a digit" (a numeric-edited `9` position, digits merged). Not tracked:
  FILE / LINKAGE / COMMUNICATION / SCREEN records, EXTERNAL / GLOBAL items,
  the taint seeds (FILE STATUS, RECORD VARYING DEPENDING ON, registers),
  `extra_inputs`, anything an `ADDRESS OF` names or DECLARATIVES write,
  records it cannot lay out exactly (SYNC, OCCURS DEPENDING ON), and
  records no condition reads (so line counters do not multiply states).
  `_Layout(ast, records, sections)` lays out WORKING-STORAGE / LOCAL-STORAGE
  by default; `value_reach` passes FILE and LINKAGE too (see
  [lineage](lineage.md#value-reach-in-statement-order)).
  FILLER VALUEs are trusted only while no write can change them (lucille mock's
  between-case reset skips FILLER). Comparisons are decided only when the
  collating sequence cannot matter; abbreviated combined relations (any
  condition naming one subject twice) and literals longer than their item
  never are. A state already covered by a kept one (every byte the kept
  state knows, it knows the same: `_covers`) is dropped. Up to 16 states
  per (node, return stack), then the new state merges into the nearest one,
  a byte some condition reads weighing 1000x.
  Gives up (claims nothing) past 400,000 steps (`MAX_STEPS`) or 200M state
  comparisons where paths meet (`MAX_COMPARISONS`, which bounds the time a
  large WORKING-STORAGE takes: an 8,000-line program now stops in ~4 s, not
  40), on a recursive PERFORM, or
  when the program has ENTRY points. `report.unreachable(...)` with
  `executed_lines` (a run from the entry point) also prunes these
  outcomes, reason `REASON_VALUES`.
* **Live copies only**: decisions and regions use the context copies the
  valid-path walk reaches; a fall-through copy of a PERFORMed paragraph that
  nothing runs no longer spreads "runs only under an input-dependent
  decision" over the whole program.
* **Entry point**: `report.entry_names` (the first procedure after
  DECLARATIVES, and a section's first paragraph). The pruning claim holds
  only for runs that start there; callers check that (mocky-mock falls back
  to dead code only).
* Exact by construction, or absent: `report.incomplete` (graph over
  `max_nodes`, nesting too deep) means nothing is claimed.

Tests: `tests/cobol/unit/analysis/test_input_dependence.py`,
`tests/cobol/unit/analysis/test_input_dependence_values.py`.

## Caveats

Every report here has `caveats`. `ProgramFlowReport.caveats` is computed once per graph (input, missing procedures from `flow_caveats`, unresolved dynamic CALLs) and complexity, recursion and health reuse it; `DeadCodeReport` names referenced-but-undefined procedures itself (`_referenced_names` minus the procedures); `RedundancyReport` merges dead-code and unused-variable caveats; `InputDependenceReport` states an `incomplete` analysis as a caveat; `TechnicalDebtReport` keeps its caller-worded copybook caveat and drops the shared copybook sentence when it has one. The shared shape: [analysis.md](../analysis.md#calling-conventions) ("Honest reports").

**Unit scope (#87).** The WHENEVER coverage pass (`ProgramFlowAnalyzer`) and the ENTRY pass (`scanner`) read `models.walk.own_statements(ast)` instead of subtracting the contained programs' statements by hand.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions (module-level imports only), module map
* [data-use.md](data-use.md) -- same-named data items, IO sequencing (which
  shares the execution-order walk ideas)
* [lint.md](lint.md) -- `dead-code`, `recursion-check` and `complexity` as lint rules
* [fixtures-support.md](fixtures-support.md) -- `ConstantFolder` and
  invocation counts, which reuse the paragraph ordering rules
* [../generators.md](../generators.md) -- flowcharts and `ScenarioPlanner`,
  which consume `ProgramFlowReport`
* [../cli.md](../cli.md) -- `dead-code`, `program-flow`, `recursion-check`,
  `complexity`, `redundancy`, `health`
* [../batch.md](../batch.md) -- `scan --clones` (`cross_file_clone_groups`)
* [history](../history/analysis.md) -- dated fix write-ups behind these rules
