---
type: Module
title: Control-flow statement parsers
description: Per-verb parsing rules for the control-flow statements -- IF, EVALUATE, PERFORM, GO TO, ALTER, SEARCH, CALL, ENTRY, INVOKE, STOP, EXIT, NEXT SENTENCE, CANCEL, USE, and the legacy / COBOL 2002 verbs (NOTE, TITLE, RAISE, RESUME, VALIDATE, ...).
tags: [parser, statement, if, evaluate, perform, call, go-to, search]
timestamp: 2026-12-23T00:00:00Z
---

# Control-flow statement parsers

Rules and gotchas for the statement parsers that branch, loop, call or end:
`if_parser.py`, `evaluate_parser.py`, `perform_parser.py`, `go_parser.py`,
`search_parser.py`, `call_parser.py`, `entry_parser.py`, `invoke_parser.py`,
`stop_parser.py`, `exception_parsers.py`, `legacy_verb_parsers.py` and the
control verbs of `simple_statement_parsers.py`. The invariants every parser keeps
(boundaries, separators, layout, literals) are in [statements.md](statements.md);
read that first. Condition trees are built by `_conditions.py`
([statements.md](statements.md#condition-trees-_conditionspy)); IF, PERFORM
UNTIL and SEARCH WHEN pass it `condition_symbols(context)` so a bare data-name
leg of an abbreviated relation expands (#562).

Each parser builds its node with the node's constructor (`IfStatement(location)`, the
verb token's location first); there is no node factory (removed in R15).

## Contents

- [IF](#if)
- [EVALUATE](#evaluate)
- [PERFORM](#perform)
- [Procedure names, GO TO and ALTER](#procedure-names-go-to-and-alter)
- [SEARCH](#search)
- [CALL](#call)
- [ENTRY and INVOKE](#entry-and-invoke)
- [STOP, EXIT, NEXT SENTENCE, CONTINUE](#stop-exit-next-sentence-continue)
- [USE, CANCEL and the legacy / COBOL 2002 verbs](#use-cancel-and-the-legacy--cobol-2002-verbs)
- [See also](#see-also)

## IF

- `IfStatementParser.parse` delegates condition collection to
  `_collect_condition_tokens` / `_is_condition_stop`, validation/attachment to
  `_attach_condition`, and both THEN/ELSE bodies to `_parse_branch`.
- The condition collector stops at any statement boundary (including value-only
  verbs such as `PURGE`) and reads `THEN` / `ELSE` / `END-IF` through
  `keyword_upper()`, so `IF X = "ELSE"` keeps its THEN body and `IF X =
  "END-IF"` keeps its full condition.
- An IF closed by its own `END-IF` gets `ended_by_end_if = True`, and
  `period_after_end_if` says whether a sentence period follows it (comments
  and blank lines skipped). Neither is serialized; lint's `next-sentence`
  rule reads them to find where NEXT SENTENCE really jumps.
- The THEN / ELSE statement lists skip statement separators (`... GO TO X;
  ELSE ...`) and stop when a nested parser has consumed the sentence period
  (`previous_meaningful_token`).
- Separators and layout are dropped from the condition (`IF X = 1,` ->
  `right_operand == "1"`; `IF X-ON;` stays a condition-name).
- A relation on a relational operator (`EQUAL` ... `LESS_OR_EQUAL`) with an
  operand missing (`IF X = THEN`, `IF X = 1 AND Y =`) reports `IF statement:
  relation condition is missing an operand` (`_has_incomplete_relation`
  walks the AND / OR / NOT tree; class, sign and condition-name tests have
  only a subject). The condition builder returns that COMPARISON with
  `right_operand None` rather than failing, so it used to pass silently
  (#38). Not reported when an unexpanded COPY was blanked between the IF and
  the end of the condition (`TokenStream.omitted_source_lines`): the operand
  may be the copybook's text (NIST SM103A, `IF WRK-DU-00001 =` / `COPY
  K3SML.`).
- A THEN / ELSE branch ends at ELSE, END-IF or the sentence's period. After
  a nested statement it ends right there if that statement took the period
  itself, or at the loop head if the period is next. There is no separate
  "period seen" state; the dead `period_found` flag that pretended otherwise
  was removed (#54).

## EVALUATE

**EVALUATE stacked WHENs (`evaluate_parser.py`, #314):** `parse` dispatches
`WHEN OTHER` to `_parse_when_other_clause` and selector arms to
`_parse_when_selector_clause` (`_parse_selectors` uses `_stops_selector_scan`,
`_selector_token_pair`, `_flush_selector`, and `_build_selector` splits range
and literal shapes into `_build_range_selector` / `_build_literal_selector`).
After a WHEN's selectors, `_at_stacked_when` sets `WhenClause.stacked` when the
next meaningful token is another WHEN (not WHEN OTHER) and no unexpanded COPY
was blanked on the lines between (`TokenStream.omitted_source_lines`, filled by
`CobolParser` from `strip_unexpanded_copy_statements`).
`EvaluateStatement.when_groups()` groups on that flag; the AST keeps one
`WhenClause` per phrase. Deciding it from an empty `statements` instead would
merge a WHEN whose body was dropped (unexpanded COPY, recovery) into the next
arm.

- **Blank literal selectors.** The lexer strips quotes, so `WHEN '  '` (the IMS
  DL/I status-code idiom) arrives whitespace-only; `_parse_selectors` re-quotes
  whitespace-only `STRING_LITERAL` tokens (selector value `"'  '"`) so
  `_build_selector` does not filter it out and report "WHEN clause must have at
  least one selector". Non-blank literals keep their unquoted form -- do not route
  selector tokens through `condition_token_text()`, which quotes every literal.
  Subjects (`_parse_subjects`) do use `condition_token_text()` (`EVALUATE 'X'` ->
  `'X'`); the flow scanner's `WHEN <value>` edge labels follow the unquoted
  selector shape. Pinned by `tests/cobol/regression/test_evaluate_space_literal_when.py`.
- **A leading sign is part of its number** (#747). `WHEN +100`, `WHEN -5
  THRU +5` and `IF A = -7` arrive as a sign token and a number;
  `_conditions.join_operand()` folds a `+`/`-` at the start of an operand (or
  after `(`) into the unsigned number that follows, so selector `value` /
  bounds, `selector_text`, condition text and comparison operands read `+100`,
  never `+ 100` (which business-rules rendered as the string `'+ 100'`).
  A binary minus (`A - 5`) keeps its spaces. `BusinessRuleExtractor._literal`
  also treats `^[+-]\s+\d` as numeric. Pinned by
  `tests/cobol/unit/test_lexer.py` / `tests/cobol/unit/analysis/test_business_rules.py`.
- **Classify on `(token, TokenType)` pairs, not joined text.** `ANY`,
  `THRU` / `THROUGH` and the condition words (`AND OR NOT = < > <= >= <>`) are
  keywords only when not a `STRING_LITERAL`, so `WHEN "ANY"` / `"THRU"` / `"AND"`
  stay literals. Pinned by `tests/cobol/regression/test_evaluate_keyword_literal_when.py`.
- **A Condition selector also has a tree.** `parse` builds each `Condition`
  selector's structural tree from its tokens (`_selector_tree`, through
  `build_condition_expression` with the parse context's symbols, as SEARCH
  WHEN does) into `WhenClause.condition_trees`, one entry per selector (None
  for any other). The tokens ride on the dict only between `_build_selector`
  and `parse` (`_TOKENS_KEY`), so the selector dict's shape is unchanged; the
  trees are not serialized. The constraint extractor reads a compound
  `EVALUATE TRUE` WHEN from it.
- **Single-token selectors say what they were** (#313): a one-token `Literal`
  carries `"identifier": True`, `"figurative": True` (`WHEN SPACES`) or
  `"quoted": True` (`WHEN 'SPACES'`); a `Range` carries `"start_quoted"` /
  `"end_quoted"` when that bound is one STRING_LITERAL (#391). A typed literal
  (`WHEN X'00'`, #331) keeps its source spelling as `value` / bound, prefix and
  quotes included, and carries `"typed": True` instead of `"quoted"` (no
  `start_quoted` / `end_quoted` on a typed bound). A multi-token
  value selector that is computed -- a `(` (subscript / reference modification /
  FUNCTION call), an arithmetic symbol after its first token (`WS-N + 1`), or no
  literal token at all -- carries `"expression": True` (#333,
  `_is_expression_selector`); a signed number (`- 5`) and `ALL 'X'` do not.
  Additive markers;
  `type` stays `"Literal"` / `"Range"`. Pinned by
  `tests/cobol/regression/test_evaluate_figurative_when.py`,
  `tests/unit/test_evaluate_variants.py::TestRangeQuotedMarkers`.
- **Word-form operators and class / sign tests are conditions** (#387): a WHEN
  phrase holding a relational word (`GREATER LESS EQUAL EQUALS`) or a class test
  (`NUMERIC ALPHABETIC ALPHABETIC-LOWER ALPHABETIC-UPPER DBCS KANJI`), or a sign
  test (`POSITIVE NEGATIVE ZERO`) after its first word, is a `Condition`; a lone
  `WHEN ZERO` stays the figurative `Literal`. `operator: "OR"` is set only for a
  logical OR, never the OR of `OR EQUAL` (`_has_logical_or`). Pinned by
  `tests/cobol/regression/test_evaluate_word_operator_when.py`. `IS` or `OMITTED`
  after the first word also makes a `Condition` (#539): `WHEN WS-C IS
  VALID-CODE` (a SPECIAL-NAMES class test) used to be the literal
  `'WS-C IS VALID-CODE'`.
- **Subjects reach `.operands`.** `_parse_subjects` calls
  `EvaluateStatement.add_subject()`, which also calls `add_operand()`, so
  intrinsic-function detection,
  `LanguageEnvironmentAnalyzer` and `BoundaryInventoryAnalyzer` see subject-only
  variables; `stmt.subjects` keeps its strings and order.
- **WHEN clauses are AST children.** Attach them with `add_when_clause` /
  `set_default_when` (both call `add_child`), never by mutating
  `when_clauses` / `default_when` directly -- the tree-walk APIs
  (`find_all_by_type`, `traverse_depth_first`) only follow `children`.
  `get_all_statements` dedupes by `id`, so nothing is double-counted;
  `to_dict()` serializes `when_clauses`. A second `WHEN OTHER` reuses the
  existing default clause (still reporting the error) so no orphaned clause is
  walked but not serialized. Pinned by
  `tests/cobol/regression/test_evaluate_traversal_regression.py`.
- **Both scan loops are boundary-guarded.** `_parse_subjects` and the outer
  clause-scan loop (between the subjects and the WHEN dispatch) break on
  `_is_statement_keyword()`, as `_parse_selectors` does; an unguarded outer loop
  lets a malformed EVALUATE annex a later EVALUATE's `WHEN` with no error.
  `WHEN` / `END-EVALUATE` / `ALSO` are read through `keyword_upper()`, and `WHEN
  OTHER` is detected past a line break.

## PERFORM

- **Structure.** `parse()` handles the missing-target error, then tries
  `_parse_inline_form` (`FOREVER` via `_try_parse_inline_forever`, VARYING,
  `[WITH TEST] UNTIL`, `n TIMES` via `_try_parse_inline_literal_times`) and
  `_parse_procedure_form` (`id TIMES` inline, else target ->
  `_parse_thru_phrase` -> `_parse_trailing_times` (including `FOREVER`) ->
  `[WITH TEST]` -> `_parse_out_of_line_loop` for VARYING / UNTIL), and ends with
  `_consume_perform_end` (period or END-PERFORM). `_is_times_word` is the one
  TIMES/TIME lookahead test.
- **Forms.** Inline (`PERFORM [FOREVER | [WITH TEST ...] [UNTIL ... | VARYING
  ... | n TIMES]] ... END-PERFORM`) and out-of-line (`PERFORM p [THRU q]
  [FOREVER | n TIMES | [WITH TEST ...] UNTIL ... | VARYING ...]`).
  `PERFORM FOREVER` sets `perform_type = "FOREVER"` (while still allowing a
  paragraph named `FOREVER` when followed by `.`, `THRU`, `OF`/`IN`, or loop
  modifiers). `PERFORM id TIMES` and `PERFORM P id (sub) TIMES` are accepted, as
  is `PERFORM P, 3 TIMES` (a separator comma before the count, META-C18);
  `PERFORM P OF SECTION` keeps the qualifier in `metadata["target_qualifier"]`
  (target stays the bare name).
- **Diagnostics (#99).** Only END-PERFORM closes an inline PERFORM:
  `_parse_inline_statements` reports "inline PERFORM requires END-PERFORM; a
  period does not close it" when a period comes first ("... before the end of
  the source" when the source ends), also after a body statement that raised,
  keeping the body read so far and marking the node
  `metadata["missing_end_perform"]`. An enclosing inline PERFORM stops at that
  same period (its own error too) instead of reading the next paragraphs as
  its body. An out-of-line `PERFORM p n TIMES` followed by UNTIL or VARYING
  (a separator comma after TIMES skipped) reports "PERFORM cannot combine
  TIMES with UNTIL" / "... VARYING" (`_parse_out_of_line_loop`; IBM takes one
  of the three), and TIMES with a WITH TEST phrase "... with WITH TEST". `WITH`
  not followed by `TEST`, or `TEST` by neither BEFORE nor AFTER, reports "PERFORM
  WITH requires TEST BEFORE or TEST AFTER" and skips a stray word in its place
  (`_malformed_test_phrase`, reported at the bad word's location, #108), so the inline body is kept and the word is
  not a target; a bare `PERFORM` at the end of the source (EOF) reports the same
  missing-target error as `PERFORM.`; the
  AST still records both.
- **VARYING.** `_parse_varying_header()` parses `id FROM x BY y [WITH TEST ...]
  UNTIL cond` and is shared by the inline form and the out-of-line form
  (`_parse_out_of_line_varying_clause`, hooked where the paragraph-name branch
  checks for `UNTIL`). `PerformStatement.mark_varying()` is called as soon as the
  `VARYING` keyword is consumed, so `perform_type == "VARYING"` reflects the
  keyword even when the sub-clause is malformed (flow analysis keys loop edges
  off `perform_type`); a degraded clause also gets
  `_warn_incomplete_varying_clause()`. Each `AFTER var FROM x BY y [UNTIL cond]`
  dimension goes to `PerformStatement.after_clauses` (`_parse_after_clauses`).
  The VARYING variable may be subscripted; `FROM` / `BY` values go through
  `consume_value_operand` (signed literals such as `BY -1`, which lex as two
  tokens, and subscripted / qualified references such as `FROM WS-TBL (2)`).
  `BY` is optional (COBOL 2002, GnuCOBOL; `_consume_by_phrase`): omitted, the
  value is `"1"` and that phrase's clause dict (`varying_clause` or its
  `after_clauses` entry) gets `"by_implied": True`.
- **UNTIL condition tree.** `_make_until_condition_expression` keeps the raw
  joined string in the `CONDITION` node's `operands` and attaches a
  `condition_tree` when the shared condition machinery can build one. When it
  cannot (`PERFORM P UNTIL ( )`), the node and the `PerformStatement` get the
  metadata caveat `expression_tree_unavailable = True` instead, never an error
  or warning (M12, #43; `tests/cobol/regression/test_expression_tree_caveat.py`).
- **UNTIL collection.** Both UNTIL loops (`_collect_until_condition_tokens` and
  `_parse_until_condition_only`) share `_is_until_condition_boundary` to stop
  (without consuming) at `AFTER` (only when `for_varying=True` -- a plain
  `PERFORM UNTIL` condition may contain an `AFTER` token), at
  `STATEMENT_TOKEN_TYPES` (which holds `GO` as well as `GOTO`: the last `AFTER
  ... UNTIL` used to swallow a following `GO TO X`) / `STATEMENT_KEYWORDS`, and
  at any `SCOPE_TERMINATORS` word (an out-of-line PERFORM owns none: in `IF c
  PERFORM p UNTIL d END-IF STOP RUN.` the `END-IF` belongs to the IF), reading
  `AFTER` and terminators through `keyword_upper()`, and dropping WHITESPACE /
  NEWLINE / CONTINUATION / COMMENT tokens (`_make_until_condition_expression`
  also drops whitespace-only strings). Pinned by
  `tests/cobol/unit/test_perform_until_scope_terminator.py`,
  `tests/cobol/unit/test_perform_until_newline.py`.
- **WITH TEST.** `WITH`, `TEST` and `BEFORE` / `AFTER` may sit on separate lines;
  all three call sites (inline form, out-of-line form, inside
  `_parse_varying_header`) share `_parse_test_phrase`, which `skip_whitespace`s
  before each peek. Bare `TEST
  BEFORE` (no WITH) and `WITH TEST AFTER VARYING ...` inline are accepted.
- **TIMES lookahead.** After a target paragraph, a following IDENTIFIER /
  NUMERIC_LITERAL is a TIMES count only if `TIMES` / `TIME` follows
  (`peek_past_noise`); otherwise `_warn_stray_trailing_token()` names it. In the
  inline `PERFORM n TIMES` branch the numeric is checked for TIMES *before* being
  consumed, so `PERFORM 1000 THRU 1999` takes `1000` as a procedure name.
- Suppressed `ParseError`s in VARYING / UNTIL / inline-body parsing are logged at
  DEBUG, never dropped silently.

## Procedure names, GO TO and ALTER

- **All-digit procedure names** (`PERFORM 1000 THRU 1999`) lex as
  `NUMERIC_LITERAL` / `LEVEL_NUMBER`. `_utils.is_procedure_name_token` (an
  identifier, or an all-digit numeric token) is the single predicate wherever a
  statement targets a paragraph: PERFORM targets and THRU ends, GO TO's
  computed-target scan, ALTER's from-paragraph. SORT/MERGE `THRU` procedure names
  remain IDENTIFIER-only. Pinned by `tests/cobol/unit/test_perform_thru_numeric.py`,
  `tests/cobol/regression/test_real_corpus_parse_failures.py`.
- **GO TO** skips layout after `GO` and after `TO` (target on the next line;
  `_parse_depending_on_clause` uses `_peek_after_layout`).
  Computed form `GO TO a, b, c DEPENDING [ON] x`: targets are a comma / space
  list, `ON` is optional (NIST NC102A) and consumed only when present, and the
  variable may be subscripted (`DEPENDING ON X (7)`). Losing the variable turns a
  jump table into an unconditional GO TO and misleads dead-code, program-flow,
  unused-variables and complexity. `GO TO P IN SECTION` keeps the qualifier in
  `metadata["target_qualifier"]`. A computed GO TO whose targets are qualified
  (`GO TO A OF S1 B C IN S3 DEPENDING ON X`) keeps every target and records one
  qualifier per target, `None` when bare, in `metadata["target_qualifiers"]`
  (2026-12-16: the lookahead used to stop at the first `OF`, dropping the rest
  of the targets and the DEPENDING clause). Pinned by
  `tests/cobol/regression/test_go_depending_without_on.py`,
  `tests/cobol/unit/test_procedure_name_qualifiers.py`.
- **ALTER** (`simple_statement_parsers.py::AlterStatementParser`): the
  from-paragraph may be all-digit (`ALTER 1000 TO PROCEED TO 2000`); several
  clauses separated by commas (`ALTER a TO ..., b TO ...`); a section qualifier
  on either name (`ALTER P IN S1 TO PROCEED TO T OF S2`) is kept on that
  alteration as `from_qualifier` / `to_qualifier`, present only when written.

## SEARCH

- `SearchStatementParser.parse` delegates header parsing to
  `_parse_search_header`, `AT END` / bare `END` to `_parse_at_clause` /
  `_parse_at_end_body`, and `WHEN` arms to `_parse_when_clause` /
  `_collect_when_condition`.
- The AT END / WHEN loop ends the SEARCH at any token other than AT / END / WHEN
  / END-SEARCH / a separator, so a SEARCH without END-SEARCH nested in an IF does
  not eat `ELSE ... END-IF`. `AT` is optional before `END` (a bare `END` that does
  not start `END PROGRAM` / `END DIVISION`). SEARCH has no `NOT AT END`; one is
  left for the procedure parser's unparsed-token warning rather than overwriting
  the AT END body.
- The WHEN condition collector reads `WHEN` / `END-SEARCH` / `AT` through
  `keyword_upper()` (`WHEN K = "WHEN"` is one WHEN) and skips bare separators.
  Each WHEN takes exactly one condition and gets a `condition_tree` next to its
  raw `condition` text (#348).

## CALL

- **FUNCTION arguments.** `_consume_function_argument` finds the argument
  list past a line break (`USING FUNCTION TRIM` / `(WS-A)`, META-C20).
- **Structure.** `parse()` reads the program name (`_parse_program_name`), then
  `_parse_call_phrases` loops until a period, a statement verb
  (`_starts_next_statement`) or a word with no handler: `_phrase_word(token)`
  is looked up in `_PHRASE_HANDLERS` (USING / RETURNING / GIVING / EXCEPTION /
  OVERFLOW / ON / NOT / END-CALL -> `_phrase_*`, each returning False to end
  the CALL). Every handler body goes through `_parse_handler_body`.
- **Handler bodies** (`ON EXCEPTION` / `NOT ON EXCEPTION` / `ON OVERFLOW`, `ON`
  optional; the `ON` lookahead crosses line breaks) are parsed by
  `_parse_nested_stmts` through the registry. Termination: a `NOT` / `END-CALL`
  value, the *next* `ON` / `NOT` clause (so `ON OVERFLOW ... ON EXCEPTION ...`
  yields both handlers), any `CONTROL_FLOW_BOUNDARIES` / `SCOPE_TERMINATORS`
  value (an enclosing `ELSE` / `END-IF` / `END-PERFORM`), a period between
  statements, or a nested parser having consumed the period
  (`previous_meaningful_token`). A verb with no parser inside a handler gets
  `_warn_and_skip_handler_statement` (one warning per dropped statement, tokens
  skipped to the next boundary), mirroring the top-level recovery. Pinned by
  `tests/cobol/regression/test_call_handler_body_termination.py`.
- **USING list** (`_parse_using_clause`, with `_ends_using_clause`,
  `_consume_passing_mode` and `_consume_using_argument`): stops at `SCOPE_TERMINATORS` (never
  captures `END-CALL`) and at the handler words; commas and semicolons are
  separators (`SEPARATOR_TOKEN_TYPES`, as in ENTRY USING, INVOKE and GO TO
  DEPENDING lists; META-C23);
  `OMITTED` is an argument; a figurative constant (`BY CONTENT ZERO`) or a signed
  literal (`BY VALUE -7`) is one argument named by its text; `BY VALUE 100`,
  `ADDRESS OF x`, `LENGTH OF x` and subscripted / qualified data names are one
  argument each. `FUNCTION name [(args)] [(refmod)]` is one argument, spelled
  as MOVE spells its source (`FUNCTION UPPER-CASE(WS-NAME)`, via the shared
  `join_source_parts`; #579) -- left to the identifier path, `FUNCTION` became
  an argument of its own and every later one moved a position right.
  lucille mock's `CAPTURE ARG n` counts depend on this list's arity.
- **Passing mode persists** across a comma / space separated group: it is set
  once before the loop and changes only on a `BY` keyword or a bare `REFERENCE` /
  `CONTENT` / `VALUE` (`BY` is optional in IBM; #388): `USING BY CONTENT a, b`
  passes both by content. Pinned by `tests/cobol/unit/test_call_using_mode_without_by.py`.
- A subscripted dynamic `CALL WS-PGM (IDX)` keeps the bare name as
  `called_program` and the full reference in
  `metadata["called_program_reference"]`.

## ENTRY and INVOKE

- **ENTRY** (`entry_parser.py`): the name may sit on the next line; the USING
  list (`_parse_using_clause` with `_peek_next_using_token`) skips commas
  (never records `","` as a parameter) and checks `is_statement_boundary()`
  before its catch-all branch.
- **INVOKE** (`invoke_parser.py` -> `InvokeStatement`): `INVOKE
  object-identifier-1 {identifier-2 | literal-1} [USING [BY
  REFERENCE|CONTENT|VALUE] {identifier-3 | literal-2} ...] [RETURNING
  identifier-4] [END-INVOKE]`. Fields: `object_name`, `method_name` +
  `method_is_literal`, `using_parameters` (`CallParameter`, same mode persistence
  as CALL), `returning_target`. No exception handlers (INVOKE's grammar has
  none). Registered right after `EntryStatementParser`. The USING loop
  (`_parse_using_clause` via `_consume_by_mode`, `_consume_using_argument`,
  `_consume_identifier_argument`) takes CALL's argument forms (qualifier /
  subscript folding, `LENGTH OF` / `ADDRESS OF`, `OMITTED`, figurative
  constants); RETURNING target and object reference fold qualifiers too. A
  missing object or method name is reported via `report_parse_error`;
  `set_method_name()` records the method name as an operand whether literal or
  identifier (as `CallStatement.set_called_program()` does). Pinned by
  `tests/cobol/regression/test_invoke_allocate_free_statements.py`.

## STOP, EXIT, NEXT SENTENCE, CONTINUE

- **STOP** consumes its sentence period (an unconsumed period becomes a phantom
  `"."` paragraph). `STOP RUN RETURNING x` -> `StopStatement.returning`
  (RETURNING and x may each start a line, META-C17); a bare
  numeric operand is `stop_type`; `STOP ZERO` / `STOP QUOTE` are accepted; a
  `STRING_LITERAL` operand records `metadata["stop_literal_kind"] = "string"`
  so formatters preserve quotes even for numeric-looking strings; the operand
  may be on the next line.
- **EXIT**: `EXIT SECTION.` is a statement, never a section header (see
  [divisions.md](divisions.md)).
- **NEXT SENTENCE** has its own parser (`NextSentenceStatementParser`, registered
  right after `ContinueStatementParser`, `matches()` requires `SENTENCE` via
  `peek_past_noise`) and its own node `NextSentenceStatement` (not
  `ContinueStatement`: it transfers control past the sentence). `NEXT` is in the
  boundary sets, so `IF A = "Y" NEXT SENTENCE` does not fold the words into the
  condition.
- **CONTINUE**, **EJECT**, **SKIP1/2/3** are no-op nodes (see
  [statements.md](statements.md#registration-and-matching)); `EjectStatementParser`
  and `SkipStatementParser` match strictly by dedicated `TokenType` so
  unreserved `ANSI_COBOL` `IDENTIFIER`s like `MOVE "A" TO EJECT(1).` parse as
  operands.
- **CONTINUE AFTER expr SECONDS** (Enterprise COBOL 6.4): the delay is kept as
  `ContinueStatement.delay_expression` (text) and `delay_expression_tree`
  (`build_compute_expression_tree`), so xref reads its operands and
  unused-variables sees them via `_STR_ATTR_EXTRAS`. A missing `SECONDS` is a
  parse error; the expression stops at a period or statement boundary. Flow
  analysis ignores it (no control transfer). Before #578 the phrase was dropped
  with an "Unparsed tokens" warning.

## USE, CANCEL and the legacy / COBOL 2002 verbs

- **USE** (`UseStatementParser`): `USE [GLOBAL] BEFORE REPORTING group...`
  (`use_type "REPORTING"`, `report_groups`, via `_record_use_token`); the word
  `FOR` is skipped.
- **CANCEL**: program-name list with commas, boundary and H9 checks.
  `CancelStatement.program_names_literal` (parallel to `program_names`, in
  `to_dict()` only when some name is a literal) tells `CANCEL 'X'` from
  `CANCEL X` (#479); diff compares it and quotes literal names in its text.
- **NOTE** (COBOL-74 comment statement) runs to the sentence period but stops
  early at a following line that starts with a verb, so a period-less NOTE cannot
  eat the rest of the program.
- **CHAIN / NOTE / EXHIBIT / EXAMINE / TRANSFORM** match by their dedicated
  TokenType only (`_matches_legacy_verb`), and are not in `STATEMENT_KEYWORDS`:
  where the program declares one as a data name the lexer retypes it to
  IDENTIFIER, and it is then an ordinary operand (`MOVE 'ACME' TO CHAIN`,
  #525). Pinned by `tests/cobol/regression/test_legacy_verb_data_names.py`.
- `TITLE`, `VALIDATE`, `READY` / `RESET TRACE`, `SERVICE LABEL` / `RELOAD`,
  `RAISE`, `RESUME`, `PURGE` are matched by value under the conditions in
  [statements.md](statements.md#registration-and-matching). Node classes are in
  [ast-models.md](../ast-models.md) (`legacy.py`, `control.py`).

**Fail-soft condition trees.** EVALUATE selectors, PERFORM UNTIL and SEARCH WHEN keep the raw condition text with no tree when `build_condition_expression` raises. Every such fallback logs at debug with the traceback (`logging.getLogger(module)`), so `logging.basicConfig(level=logging.DEBUG)` shows why an answer was left out (in the process doing the work: an `iter_isolated` worker started by spawn or forkserver has no handlers, so a parallel run drops these records); `tools/silent_except_ratchet.py` keeps new catch-alls from swallowing silently.

## See also

* [../index.md](../index.md) -- the layer order; imports go at module level
  (`tests/cobol/contracts/test_local_imports.py`)
- [statements.md](statements.md) — table, boundary invariants, shared helpers, conditions
- [statements-data.md](statements-data.md) · [statements-io.md](statements-io.md) — the other verb groups
- [divisions.md](divisions.md) — paragraph boundaries and the PROCEDURE DIVISION loop
- [../analysis.md](../analysis.md) — program-flow / dead-code consumers of these nodes
- [orchestration.md](orchestration.md#core-infrastructure) — `IStatementParser` / `ITokenStream` / `ParseContext`, which every parser here implements or takes (`lucille.cobol.frontend.interfaces`)
- [history](../history/parser.md) — archived dated notes behind these rules

CodeRabbit on PR 140 (2026-12-09): Legacy `ON` statement: the body skips statement separators (commas, semicolons) before dispatch, and while an ON scope is open `OTHERWISE` ends the THEN branch (`scope_boundary_words`), without reserving OTHERWISE elsewhere.

2026-12-10 (bug hunt 1210): `CallStatementParser` folds `ALL <literal|figurative>` into a single USING argument and accepts keyword-typed intrinsic function names (e.g. `FUNCTION RANDOM(...)`); `SearchStatementParser` guards `WHEN` condition boundaries with `is_parenthesized_name` (keeping `DFHVALUE(DELETE)` inside the condition) and checks `STATEMENT_TOKEN_TYPES`.
