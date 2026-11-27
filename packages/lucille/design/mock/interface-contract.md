# Interface Contract: lucille mock ↔ lucille.cobol

lucille mock depends on lucille.cobol; lucille.cobol has no knowledge of mockymock.
This documents exactly which lucille.cobol exports lucille mock relies on, so a
lucille.cobol change that breaks one of these is a breaking change for
lucille mock too.

- `lucille.cobol.parse_cobol(source: str, filename: str) -> ParseResult`
  - `.ast: CobolProgram | None`, `.success: bool`, `.errors: list[ParseError]`,
    `.warnings: list[str]` — since lucille.cobol's 2026-07-07 silent-drop
    remediation (upstream PR #77), a warning on an otherwise clean parse
    (`success=True, errors=0`) is the only signal that content was dropped
    from the AST (unsupported verbs like INVOKE/EXHIBIT, unparsed clause
    leftovers, multi-program compilation units whose extra programs land in
    `ast.contained_programs` — a place lucille mock's splicer and reachability
    BFS never look). `refusal.check_whole_program` refuses per warning
    (PARSE_WARNING), fail-closed.
- `lucille.cobol.expand_copybooks` / `lucille.cobol.parse_cobol_with_expansion`
- `lucille.cobol.preprocess.models.ExpansionStatistics.warnings: list[str]`
  (via `CopybookExpansion.statistics`) — entries containing
  `"Lossy decode of"` mean U+FFFD replacement characters were substituted
  into the expanded source; `refusal.check_expansion_warnings` refuses those
  (EXPANSION_WARNING). The same list carries advisory lint heuristics
  ("may be missing terminating period", "contains only comments") that
  false-positive on valid copybooks and are deliberately not refused.
- `lucille.cobol.generators.data.bundle.FieldSpec.to_dict()` keys.
  `lucille.mock.dsl.fixture_bundle.FieldSpec` declares a **subset** of them as
  dataclass fields — the 15 from `name` through `redefines` — and
  `_load_field_spec` drops every serialized key it does not declare. So the
  contract here is "these keys keep their name and meaning", not "lucille mock
  has a field for each one".

  As of lucille cobol 2026-09-05 the serialized shape also carries
  `storage_size` (the item's real byte width, as opposed to `size`, which
  counts PICTURE character positions and differs for every non-DISPLAY
  `USAGE`), `sign_clause`, `synchronized`, and `occurs_depending_on`. All
  four are **additive** and none is mirrored locally: `bundle_version` stayed
  `1`, the loader ignores them, and nothing here had to change. lucille mock has
  no use for them today — it splices `MOVE <literal> TO <field>` and lets
  GnuCOBOL do the packing, so it never needs byte widths. A future consumer
  that writes record images would have to add `storage_size` to that
  dataclass first, and should read it rather than `size`.
- `lucille.cobol.preprocess.normalize_fixed_format(lines: list[str]) -> str`
  — lucille mock splices THIS output, not the original file. See Global
  Constraints in the implementation plan for why.
- `lucille.cobol.CobolProgram.get_division(name: str) -> CobolDivision | None`
- `lucille.cobol.models.program.CobolDivision.paragraphs: list[CobolParagraph]`
  and `._sections: dict[str, CobolSection]` (each section has `.paragraphs`,
  `.section_name`, and `.location.line` — the header line the flow-mock
  splice (`MOCK SECTION`) replaces and `collect_boundaries` treats as a span
  boundary; like paragraph locations it indexes the NORMALIZED text)
- `lucille.cobol.models.program.CobolParagraph.paragraph_name: str`,
  `.statements: list[CobolStatement]`, `.location: SourceLocation`
- `lucille.cobol.models.ast_base.SourceLocation.line: int` — refers to lines
  in the NORMALIZED free-form text, not the original file.
- `lucille.cobol.models.statements.call.CallStatement.called_program: str | None`,
  `.is_dynamic: bool` (property), `.on_exception`/`.not_on_exception`/`.on_overflow: list[CobolStatement] | None`
  — when `.is_dynamic` is True, `.called_program` holds the *identifier
  name* the CALL goes through (verified empirically: `CALL WS-PGM-NAME`
  yields `called_program == "WS-PGM-NAME"`); dynamic-CALL mocking keys on
  this.
- `lucille.cobol.models.statements.call.CallStatement.using_parameters:
  list[CallParameter]`, `CallParameter.name: str` — the `USING` clause's
  data-names in source order, for both static and dynamic CALLs.
  `CAPTURE ARG <n> INTO <target>` resolves `<n>` against this list (1-based)
  at splice time (see `.okf/mock/splicer.md`).
- `lucille.cobol.models.statements.control.PerformStatement.target_paragraph: str | None`,
  `.inline_statements: list[CobolStatement]` (populated for inline `PERFORM ... END-PERFORM`)
- `lucille.cobol.models.statements.control.IfStatement.then_statements`/`.else_statements: list[CobolStatement]`
- `lucille.cobol.models.statements.control.EvaluateStatement.when_clauses: list[WhenClause]`,
  `.default_when: WhenClause | None`; `WhenClause.statements: list[CobolStatement]`
- `lucille.cobol.models.statements.io.*` IO statement clause bodies: `.at_end_clause`,
  `.not_at_end_clause`, `.invalid_key_clause`, `.not_invalid_key_clause`,
  `.at_eop_clause: list[CobolStatement] | None`
- `lucille.cobol.models.statements.io.{IOOpenStatement,IOCloseStatement,IOReadStatement,
  IOWriteStatement,IORewriteStatement,IODeleteStatement,IOStartStatement,
  IOUnlockStatement}` — `mock_surface.py` uses
  direct `isinstance` checks against these, not `lucille.cobol.IOLogger`
  (verified `IOLogger` doesn't detect EXEC CICS/DLI at all, so it couldn't have
  satisfied this module's requirements regardless of preference).
- `lucille.cobol.models.statements.misc.{SortStatement,MergeStatement,
  ReleaseStatement,ReturnStatement}` — SORT/MERGE read and write real files
  (USING/GIVING and the SD sort file); RELEASE/RETURN are the sort-file
  write/read verbs. All four are classified as file I/O by `mock_surface.py`.
  A `SortStatement`/`MergeStatement` is further classified as *mockable*
  (`MockCategory.SORT`/`MERGE`, keyed by `.file_name`) exactly when both
  `.input_procedure is None` and `.output_procedure is None` (the plain
  `USING ... GIVING ...` file form) — `MergeStatement` has no
  `input_procedure` attribute at all (MERGE has no INPUT PROCEDURE clause
  in COBOL), read via `getattr(..., None)`. A `SortStatement` with BOTH
  `.input_procedure is not None` and `.output_procedure is not None`, AND
  empty `.using_files`/`.giving_files` (defensive: lucille.cobol's grammar
  does not itself enforce COBOL's "exactly one of USING/INPUT PROCEDURE"
  mutual exclusivity), touches no physical file at all and is left real/
  unspliced -- not recorded as a `BoundarySite` (`_is_pure_procedure_sort`,
  MERGE can never satisfy this shape). Any OTHER procedure-clause
  combination (a USING/GIVING file paired with a procedure clause on the
  other side) stays unmockable (`category=None`, `UNSUPPORTED_SORT_MERGE`).
  `ReleaseStatement`/`ReturnStatement` are independently mockable
  (`MockCategory.RELEASE` keyed by `.record_name`, `MockCategory.RETURN`
  keyed by `.file_name`) regardless of which of the three SORT/MERGE
  shapes above encloses them. `.input_procedure_thru`/`.output_procedure_
  thru` (both `str | None`, mirroring `PerformStatement.thru_paragraph`)
  are consumed by `refusal.py`'s `_reachable_paragraphs`, which must model
  a SORT/MERGE's INPUT/OUTPUT PROCEDURE names as an implicit PERFORM edge
  (no `PerformStatement` AST node represents it) or a RELEASE/RETURN
  reachable only through one is invisible to the fail-closed gate. See
  `docs/mock/2026-08-17-sort-merge-using-giving-mocking-design.md`.
- `lucille.cobol.models.statements.io.IOAcceptStatement.from_source: str | None`
  — `None` (plain `ACCEPT x`) or any source outside the known
  non-interactive set (DATE/DAY/DAY-OF-WEEK/TIME/COMMAND-LINE/ENVIRONMENT/
  ENVIRONMENT-VALUE/ARGUMENT-NUMBER/ARGUMENT-VALUE) is treated as console
  input and gates the UNMOCKED_CONSOLE_ACCEPT refusal, fail-closed.
- `lucille.cobol.ast.ExecSQLStatement` — **not** detectable via
  `node_type` (that's hardcoded to `"Statement"` on the `CobolStatement` base
  class; the `"EXEC-SQL"` string lands in `.statement_type` instead). Detect via
  `isinstance(statement, ExecSQLStatement)`.
- `lucille.cobol.ast.ExecCicsStatement` (`node_type == "EXEC_CICS"`) and
  `lucille.cobol.ast.ExecImsStatement` (`node_type == "EXEC_IMS"`, covers both
  EXEC IMS and EXEC DLI syntax — there is no separate `"EXEC_DLI"` node type),
  defined in `models/exec_statements.py`. Both extend `CobolStatement` but set
  their own `node_type`, so a `node_type` check works for them, unlike
  `ExecSQLStatement`'s. Import them from `lucille.cobol.ast` (the old
  `parsers.statements.ibm_exec_statements` path is internal).
- `lucille.cobol.ast.PerformStatement.thru_paragraph: str | None`
  — a set value triggers the UNSUPPORTED_PERFORM_THRU refusal.
- `lucille.cobol.models.data_items.CobolDataItem.name`, `.level` (top-level
  reset targets are level 1 AND level 77), `.picture_clause: PictureClause | None`,
  `.value_clause: str | None`, `.usage`, `.children: list` — NOTE: `children`
  mixes clause nodes (e.g. `PictureClause`) with subordinate data items;
  `reset.py` treats only children carrying a `level` attribute as data items
  when deciding group vs elementary.
- `lucille.cobol.models.data_items.PictureClause.pattern: str`
- Requires lucille.cobol >= the numeric-VALUE-clause fix (upstream
  `tests/regression/test_numeric_value_clause.py`): before it, `VALUE 5`,
  `VALUE IS <n>`, and `VALUE -5` parsed as `value_clause=None`, which made
  `reset.py` silently reset to the type default instead of the declared value.
- Requires lucille.cobol >= the VALUE-ALL fix (upstream
  `tests/regression/test_value_all_clause.py`): before it, `VALUE ALL '='`
  parsed as `value_clause="ALL"` and dropped the literal with a content-drop
  warning, so any program using the report-separator idiom refused
  PARSE_WARNING. Now `value_clause='ALL "="'`, which `reset.py` splices as
  legal COBOL (`MOVE ALL "=" TO <item>`).
- `lucille.cobol.lexer.CobolLexer(text, free_form=True)` + `TokenType.COPY` —
  `refusal.py` re-lexes the raw source to detect unresolved COPY statements
  (they leave zero trace in the AST). The paragraph-scoped COPY narrowing
  only uses the COPY token's line; the statement's extent is verified
  textually (`_copy_own_line_span`, single-line `COPY MEMBER.` only) with
  no reliance on the lexer's period/terminator token inventory (verified:
  the lexer exposes no `PERIOD` token type).
- **Soft dependency (degrades safely):** dropped-content entries in
  `ParseResult.warnings` carry the affected line as `line <N>` in the
  warning text, with `<N>` indexing the NORMALIZED free-form text (the same
  space as `SourceLocation.line`). `refusal._WARNING_LINE_RE` parses this to
  scope a warning to one paragraph's body; a warning with no recognizable
  line reference simply stays a whole-program PARSE_WARNING refusal.
  `tests/mock/unit/test_scoped_refusals.py` pins the format so an upstream change
  fails loudly instead of silently disabling the narrowing.
- `lucille.cobol.analysis.value_tracker.DynamicCallAnalyzer().analyze(program)`
  fills `CallStatement.possible_values` (and the `possible_values_incomplete`
  metadata flag); `generate` reads them to branch a dynamic CALL's mock body
  per target program (`dsl/generator._dynamic_call_targets`). Matching
  still keys on `CallStatement.called_program` / `.is_dynamic` alone.
- `ProgramLayoutIndex.from_file`, `BoundaryInventoryAnalyzer().analyze(ast,
  index)` (each `Boundary.call_args` entry's `.name`, `.direction`,
  `.provenance`), `generators.data.layout.flatten_record` and
  `generators.data.values.ValueFactory`: `dsl/call_arguments.py` lays out a
  CALL argument the fixture bundle reported as unresolvable, reading the
  bundle note texts `<CALL|DYNCALL> <key>: argument <arg> not resolvable in
  layout index` and `... is subscripted or reference-modified ...`.
- Other imports, outside the AST walk: `lucille.cobol.preprocess.strip_compiler_directives`
  and `CopybookNotFoundError`; `lucille.cobol.analysis.unused_variables.collect_declared_items`
  (CICS EIB declared-name check); `lucille.cobol.generators.data.layout_offsets.compute_program_data_items`
  (`CAPTURE` layout facts, `UT-CAP-` sizing); `lucille.cobol.generators.DataGeneratorOptions`;
  `lucille.cobol.config.load_project_config` / `ConfigError` (soft-imported, `lucille.toml`);
  `lucille.cobol.cli.parse.main` (`lucille cobol analyze`, in-process).
- `lucille.cobol.models.program.CobolProgram.get_entry_statements() -> list[EntryStatement]`
  — every `ENTRY` statement in the program; each has `.entry_name: str | None`
  and `.location.line`. Used by `analysis.linkage.linkage_plan` to detect the
  ENTRY/LINKAGE-SECTION shape `splicer.linkage` neutralizes (see
  docs/2026-07-08-ims-linkage-support-design.md).
- `lucille.cobol.models.program.CobolDivision._sections: dict[str, CobolSection]`
  for the **DATA** division too, not just PROCEDURE (already pinned above):
  keys observed are `"FILE"`, `"WORKING-STORAGE"`, `"LINKAGE"`; each
  `CobolSection.data_items: list[CobolDataItem]` holds that section's
  top-level (01/77) items directly (not mixed with clause nodes the way
  `.children` is). **`CobolSection.location.line` for a DATA DIVISION
  section is NOT reliable** — verified empirically it reports the enclosing
  DATA DIVISION's own line for every section, not each section's own header
  line; `analysis.linkage.linkage_plan` derives the LINKAGE SECTION header
  line as `(first LINKAGE item).location.line - 1` instead, and
  `refusal.check_linkage_layout` verifies that line textually before ever
  commenting it out.

## v2 (mock-all-boundaries) additions

- `lucille.cobol.models.statements.io.IOOpenStatement.file_names: list[str]`
  and `IOCloseStatement.file_names: list[str]` — OPEN/CLOSE mock keys match
  against any listed file. **Requires lucille cobol at or after PR #68**
  (`fix/open-multi-mode-file-capture`, merged to `main` 2026-07-05): before
  it, `OPEN INPUT A OUTPUT B` silently dropped every file after the second
  mode keyword, so `MOCK OPEN B` could never match.
- `IOReadStatement.file_name`, `IODeleteStatement.file_name`,
  `IOStartStatement.file_name`, `IOUnlockStatement.file_name` — file-keyed
  mock matching.
- `IOWriteStatement.record_name`, `IORewriteStatement.record_name` —
  WRITE/REWRITE mock keys name the record (matching COBOL's own syntax).
- `IOAcceptStatement.target: str | None` — `MOCK ACCEPT <target>` matching.
- `lucille.cobol.models.sql_statements.ExecSQLStatement.sql_text: str` —
  `MOCK SQL "<prefix>"` prefix-matches its normalized (uppercased,
  whitespace-collapsed) form.
- `ExecCicsStatement.cics_command: str` / `.cics_text: str` and
  `ExecImsStatement.ims_command: str` / `.ims_text: str` — CICS/DLI prefix
  matching runs against `f"{command} {text}"` normalized (the parser
  consumes the command token before collecting the rest, so the command is
  not repeated inside the text).
- **Phantom "." paragraphs**: lucille.cobol emits a paragraph literally named
  `"."` for the sentence-terminating period line after an
  `EXEC ... END-EXEC` block. `source_map.collect_boundaries` filters them
  (a boundary there would cut the EXEC statement's splice span one line
  short of its END-EXEC).
- `PerformStatement.target_paragraph` is also populated for
  `PERFORM <para> UNTIL <cond>` — the reachability BFS and the INVUPDT
  example's read loop rely on this.
