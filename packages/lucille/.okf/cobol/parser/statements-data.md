---
type: Module
title: Data-manipulation statement parsers
description: Per-verb parsing rules for the data statements -- MOVE, ADD / SUBTRACT / MULTIPLY / DIVIDE, COMPUTE (expression precedence), SET, INITIALIZE, INSPECT, STRING, UNSTRING, DISPLAY, ACCEPT, XML / JSON GENERATE and PARSE, ALLOCATE / FREE.
tags: [parser, statement, move, arithmetic, compute, set, display, accept, string]
timestamp: 2026-12-23T00:00:00Z
---

# Data-manipulation statement parsers

Rules and gotchas for `move_parser.py`, `arithmetic_parsers.py`,
`set_parser.py`, `initialize_inspect_parsers.py`, `string_unstring_parsers.py`,
`display_parser.py`, `accept_parser.py`, `xml_json_parser.py` and
`allocate_free_parsers.py`. The invariants they all keep (boundaries, the H9
paragraph check, separators, layout, literal re-quoting) and the shared operand
helpers (`consume_optional_qualifiers`, `consume_signed_numeric`,
`consume_value_operand`, ...) are in [statements.md](statements.md); read that
first. Node fields are in [ast-models.md](../ast-models.md).

Each parser builds its node with the node's constructor (`MoveStatement(location)`, the
verb token's location first); there is no node factory (removed in R15).

## Contents

- [MOVE](#move)
- [ADD, SUBTRACT, MULTIPLY, DIVIDE](#add-subtract-multiply-divide)
- [COMPUTE](#compute)
- [SET](#set)
- [INITIALIZE and INSPECT](#initialize-and-inspect)
- [STRING and UNSTRING](#string-and-unstring)
- [DISPLAY](#display)
- [ACCEPT](#accept)
- [XML / JSON](#xml--json)
- [ALLOCATE and FREE](#allocate-and-free)
- [See also](#see-also)

## MOVE

- **Targets.** `_collect_targets` (using `_is_target_stop`) stops on the shared
  `STATEMENT_TOKEN_TYPES` / `STATEMENT_KEYWORDS` (`_utils.py`) unioned with its
  own clause-boundary extras (`GO`, `ELSE` / `WHEN` / `END-*`, and the IO-clause
  `NOT` / `INVALID` / `AT` tokens) -- never a hand-rolled local verb list (one
  that omitted `EXEC` let `MOVE X TO Y` swallow a following `EXEC SQL` block).
  It skips only `,` / `;` and stops on any other non-identifier token (skipping
  arbitrary tokens folded `WITH DATA` of a RECEIVE into the MOVE). Each target
  goes through `consume_optional_qualifiers` (`MOVE X TO QUAL OF GROUP-A` is one
  target, not two), and the H9 dedent check applies to every target position.
- **Source.** `_parse_source` collects every token and renders them with
  `join_source_parts` (`_utils.py`, shared with CALL's `FUNCTION` arguments): words space-separated, no space around parens or before
  commas (`TBL(1, 2)`), a leading unary `-` / `+` attached to its digits
  (`MOVE -5` -> `"-5"`, relied on by `analysis/const_fold.py`), and a
  reference-modification colon tight on both sides (`WS-X(2:3)`). A plain
  `"".join` corrupts every multi-token source (`WS-AOFWS-GRP`). A typed literal
  keeps its prefix (`raw_value`, `X"41"`); a plain literal is re-quoted. A
  separator `,` / `;` outside parentheses is skipped like a space (`MOVE 'ABC',
  TO X` -> `"ABC"`, #569); inside them it separates function arguments and is
  kept.
- **Missing source (#98).** `MOVE TO A` and `MOVE CORRESPONDING TO REC` report
  "MOVE statement requires a source before TO" and still collect the targets;
  `MOVE TO.` reports only that error, not the missing target too.
- **Malformed input.** `MOVE A TO.`, `MOVE A` (no `TO`) and a stream ending at
  `MOVE A TO` report an error via `report_parse_error` and keep the node (see
  [statements.md](statements.md#boundary-invariants), rule 8). Pinned by
  `tests/cobol/unit/test_move_malformed_diagnostics.py`,
  `tests/cobol/regression/test_move_qualifier_chain.py`.

## ADD, SUBTRACT, MULTIPLY, DIVIDE

- **Operands.** `parse_arithmetic_operands` (ADD/SUBTRACT addends before `TO` /
  `FROM`) folds qualifier chains (`ADD QUAL OF GROUP-A TO Y` has one addend,
  `"QUAL OF GROUP-A"` -- a spurious `"GROUP-A"` addend poisons
  `ConstantFolder`), composes signs via `consume_signed_numeric` (`-1` stays
  `-1`), and accepts figurative constants (`MULTIPLY A BY ZERO GIVING B`).
  MULTIPLY/DIVIDE's `BY` / `INTO` operand (`_consume_arithmetic_operand`) folds
  qualifiers and signs the same way. ADD/SUBTRACT record `source_operands` (the
  operand list before TO/FROM/GIVING, duplicates kept) so a consumer can tell an
  addend from a target of the same name (`.operands` dedups). MULTIPLY/DIVIDE
  record it for the GIVING form only, as `[first, second]` (both are sending
  items; `MULTIPLY A BY B GIVING B` left one operand once GIVING names were
  filtered from `.operands`, #495); format 1 leaves it `None`, since its BY/INTO
  operand is a receiver.
- **Targets.** `_consume_arithmetic_target` (ADD `TO`, SUBTRACT `FROM`, and
  MULTIPLY/DIVIDE format 1) folds `(subscript)` groups and `OF` / `IN` chains
  (`"Y OF Z"`, `"NAME ( SUB1 , SUB2 )"`). `ArithmeticStatement.target` is the
  first target (back-compat) and `.targets` the full ordered list (`ADD 1 TO a,
  b, c`); `set_target()` appends to both. `ROUNDED` is recorded per receiver
  (#517): `_consume_optional_rounded(stream, stmt, receiver)` calls
  `set_rounded(True, receiver, mode)` for the target / GIVING item it follows,
  with the `MODE IS` name `_consume_optional_rounded_mode` returns
  (`ROUNDING_MODES`, in `models/statements/arithmetic.py`). `CORRESPONDING` / `CORR` is a keyword
  (`is_corresponding`), not an operand. `_consume_additional_arithmetic_targets`
  continues the list across commas / spaces / ROUNDED and stops at
  `_ADDITIONAL_TARGET_STOP_KEYWORDS` (includes `REMAINDER` and `SIZE`), at a
  statement boundary and at the H9 paragraph check. When no identifier
  follows `TO` / `FROM`, `_consume_literal_target` takes a numeric literal
  (optionally signed) or figurative constant: SUBTRACT `FROM` always, ADD `TO`
  only when `GIVING` follows (`ADD 8 TO ZERO GIVING X`, AWS CardDemo's
  file-status idiom); without GIVING the TO operand is the receiver, so a
  literal there is still "ADD ... TO requires a target identifier".
- **GIVING.** `consume_keyword_and_operand` reads the first GIVING target
  (skipping layout before and after the keyword, so a GIVING on its own
  continuation line is found; folding subscripts and qualifiers);
  `_consume_additional_giving_targets` continues the list into
  `ArithmeticStatement.givings` (`.giving` keeps the first). SUBTRACT delegates
  `FROM` and `GIVING` handling to `_parse_from_clause` and `_parse_giving_clause`
  (checking for a trailing GIVING after `FROM`, mirroring ADD's `TO` branch).
- **MULTIPLY / DIVIDE format 1 vs 2.** In the shared `_parse_binary_arithmetic`,
  only the no-GIVING branch (format 1, which overwrites its second operand) calls
  `stmt.set_target(second_operand)` and continues the target list; format 2's
  second operand is a multiplicand / divisor and must not become a `.target`.
  `DivideStatement.division_mode` (`"BY"` / `"INTO"`) is set where the separator
  is consumed; `DIVIDE ... REMAINDER r` sets `.remainder`. The
  `_BinaryArithmeticNode` protocol types the helper against both node classes.
- **Ending.** All five arithmetic verbs end with `parse_size_error_clauses(...,
  end_keyword=...)` (`"END-ADD"`, `"END-SUBTRACT"`, `f"END-{verb}"`,
  `"END-COMPUTE"`): ON SIZE ERROR handling plus consumption of the statement's own
  terminator, which otherwise reads as a phantom `END-ADD` paragraph. `SIZE` is in
  every target / GIVING stop set because `ON` is optional (`ADD ... SIZE ERROR`).
  Pinned by `tests/cobol/unit/statement_drops/`,
  `tests/cobol/regression/test_arithmetic_qualifier_chain.py`,
  `tests/cobol/unit/test_initialize_sort_arithmetic_comma_gaps.py`.

## COMPUTE

- **Structure & expression collection.** `ComputeStatementParser.parse` splits
  into `_parse_targets`, `_collect_expression_tokens` (using
  `_is_zero_depth_boundary`), and `_attach_expression`. At `paren_depth == 0`
  the loop stops at a period, `ON` / `NOT` / `SIZE`, and any
  `STATEMENT_KEYWORDS` / `CONTROL_FLOW_BOUNDARIES` / `SCOPE_TERMINATORS` value
  (an enclosing `END-READ` must end the clause, not join the expression), or any
  `STATEMENT_TOKEN_TYPES` token (the legacy verbs CHAIN / NOTE / EXHIBIT /
  EXAMINE / TRANSFORM are boundaries by type only, #525). At non-zero depth it
  still breaks on `is_statement_boundary`, and an unclosed parenthesis is
  reported ("COMPUTE statement has unbalanced parentheses in expression") -- a
  depth that never returns to zero must not swallow the rest of the program.
  Bare separators outside parentheses are skipped; the H9 dedent check applies.
- **`expression` text.** `_format_compute_expr_token` drops NEWLINE tokens (a
  two-line COMPUTE serializes like the one-line form, which keeps clone
  detection exact) and re-quotes `STRING_LITERAL` tokens (doubling embedded
  `'`), so literals inside `COMPUTE` expressions stay quoted; `**`'s two lexed
  `*` tokens are re-merged (`2 ** 3`).
- **Targets.** `COMPUTE id-1 [ROUNDED], id-2 [ROUNDED] = expr`: commas between
  targets are skipped (stopping there left the comma for the `=` check and failed
  the whole statement). A ROUNDED belongs to the target just before it
  (`rounded_targets` / `rounding_modes`, #517).
- **`expression_tree`** is a precedence parse of the collected tokens (literals,
  subscripted identifiers, FUNCTION calls, parentheses); a failed build degrades
  to `None`, never an error, and marks the statement with the metadata caveat
  `expression_tree_unavailable = True` (`COMPUTE X = (1 + ) * 2`, #43; pinned by
  `tests/cobol/regression/test_expression_tree_caveat.py`). Grammar, tightest-binding first: `_parse_primary`
  → `_parse_unary` (leading `+` / `-`) → `_parse_power` (`**`,
  left-associative: `2 ** 3 ** 2` is `(2 ** 3) ** 2 == 64`) → `_parse_term`
  (`*` / `/`) → `_parse_expression` (`+` / `-`). This is IBM's hierarchy (unary,
  then exponentiation, ...), which differs from the mathematical convention: `- A
  ** 2` is `(-A) ** 2`, so `COMPUTE X = - 2 ** 2 + 10` folds to 14. Every `**`
  operand is a `_parse_unary` (`2 ** -3 ** 2` is `(2 ** -3) ** 2`). Pinned by
  `tests/cobol/regression/test_open_findings_m12_regression.py` and
  `tests/cobol/unit/analysis/const_fold/test_regressions.py::TestFinding9PowerAssociativity`;
  folding rules in [analysis.md](../analysis.md) (ConstantFolder).

## SET

- **Targets** (`_collect_targets`) fold qualifiers / subscripts
  (`consume_optional_qualifiers`), accept a comma list (`SET ix1, ix2 UP BY 1`),
  and recognize `ADDRESS OF x` (`OF` lexes as `TokenType.OF`, not IDENTIFIER):
  `SET ADDRESS OF x TO p` sets `targets_are_address_of`. A statement-boundary
  word the program declares as a data or condition name (`88 RESUME`, `SET
  RESUME TO TRUE`) is a target, not the next verb (`_is_verb_here`, CORPUS-C4).
- **Values** (`_parse_action` delegates `TO` to `_parse_to_action` and uses
  `_consume_optional_set_value` -> `_consume_set_value` wrapping
  `consume_value_operand`): signed (`DOWN BY -1`), subscripted (`TO
  TABLE-ITEM(5)`) and qualified (`TO WS-VAL OF WS-CTL`) values are one value in
  every branch (`TO`, `UP BY`, `DOWN BY`). `TO ADDRESS OF identifier` stores the
  identifier as `value` with `value_is_address_of`; a value introduced by
  `ENTRY` sets `value_is_entry`.
- **Multi-group SET** (`SET SW-1 TO ON SW-2 TO OFF`, `SET A; B TO 3`) records each
  group in `SetStatement.groups`. `_entry_form` is reset before *each* group's
  `_parse_action` and recorded per group via `add_group(..., is_entry=...)`
  (`"value_is_entry"` group key), so one group's `TO ENTRY` does not leak into
  the next. Pinned by `tests/cobol/regression/test_set_qualifier_chain.py`.
  `_starts_another_group` scans ahead for the group's `TO` / `UP` / `DOWN`
  with no length cap, stopping at a period, a verb or any token that cannot be
  in a target list (a 24-token cap dropped a later group of 30 targets, #35).

## INITIALIZE and INSPECT

- **INITIALIZE** delegates target collection and optional clauses to
  `_collect_targets`, `_parse_with_filler`, `_parse_to_value`, and
  `_parse_to_default`. Targets are a comma list; targets and the `REPLACING ...
  BY` value fold subscripts / qualifiers (`"TBL ( 1 )"`, `"B OF C"`). The target
  loop also stops at `ALL` / `THEN` / `TO` / a category word / `FILLER`
  (`_INITIALIZE_PHRASE_STARTS`; `_REPLACING_CATEGORIES` includes `UTF-8`).
  Enterprise COBOL 6 phrases: `[[WITH] FILLER]`
  (`with_filler`; WITH optional, #402), `[{ALL | category} [TO] VALUE]`
  (`to_value_category`; the TO-less form used to drop the phrase with a
  warning, `test_initialize_value_without_to.py`), `[THEN] REPLACING ...`, `[THEN] TO DEFAULT`
  (`to_default`); `THEN` is optional (`_match_then`). Every phrase lookahead
  uses `peek_past_noise`, so a line break inside `ALL TO VALUE` / `THEN
  REPLACING` / `THEN TO DEFAULT` keeps the phrase (a raw `peek(1)` saw the
  NEWLINE and dropped it, silently for `TO DEFAULT`; #575). Pinned by
  `tests/cobol/regression/test_level88_false_and_initialize_phrases.py` and
  `test_initialize_phrase_line_breaks.py` (every form split at every gap).
- **Separators (#569).** A `,` / `;` is a space in COBOL: every gap in
  INSPECT (target, TALLYING, REPLACING, CONVERTING, BEFORE/AFTER) and in
  INITIALIZE's REPLACING list is skipped with `skip_statement_separators`, and
  `_by_follows_value` looks past one. Stopping at it dropped every later
  counter / pair with no warning. Pinned by
  `tests/cobol/regression/test_separator_comma_operands.py`. The DISPLAY item list,
  ADD/SUBTRACT targets and GIVING lists, COMPUTE targets, UNSTRING INTO,
  INITIALIZE targets and ALLOCATE/FREE lists take `;` as well as `,`
  (`SEPARATOR_TOKEN_TYPES`, or both by value; META-C23,
  `tests/cobol/regression/test_harness_meta_c23_c24.py`).
- **INSPECT.** `_parse_tallying`'s counter-clause loop (`counter-1 FOR
  {CHARACTERS|ALL|LEADING} [value] ...`, delegating each `FOR` group to
  `_parse_tallying_for_phrases`) checks `is_statement_boundary` and the H9
  check before treating an IDENTIFIER as a new counter; a subscripted counter
  (`CNT(2) FOR ...`) is folded. One `FOR` takes any number of `CHARACTERS` /
  `ALL` / `LEADING` phrases, matched by value (`ALL` lexes as a figurative
  constant), each a clause of the same counter; `ALL` / `LEADING` take one or
  more operands, and a later identifier is the next counter only when `FOR`
  follows it (`_starts_further_operand`, `_keyword_follows_value`; #332 --
  `FOR ALL 'A' LEADING 'C'` had invented a counter named LEADING). `_parse_before_after` (shared by TALLYING and
  REPLACING) loops until neither qualifier matches, so `BEFORE` and `AFTER
  INITIAL` may both appear in either order (each at most once); its delimiter is
  read by `_consume_inspect_value`, so `BEFORE INITIAL SPACE` (figurative) and
  `AFTER INITIAL ENT(2)` are taken whole, and so is an intrinsic operand
  (`FUNCTION LOWER-CASE(A)` -> `"FUNCTION LOWER-CASE ( A )"`; read as an
  identifier it had become two TALLYING operands, a bare `FUNCTION` after BY,
  and a dropped CONVERTING clause, #506). `CONVERTING` takes subscripted /
  figurative operands and keeps its BEFORE/AFTER phrase as `converting_before` /
  `converting_after` (in `to_dict()` only when present). The outer "consume to
  period" trailer (`_consume_inspect_trailer`, called by `parse()`) breaks on a
  statement boundary and owns the H9 warning -- it is also the guard for
  REPLACING, whose clause loop stops safely on an unrecognized token.

## STRING and UNSTRING

- Both main loops share `_at_clause_loop_end` (period / `END-STRING` /
  `END-UNSTRING` / `is_statement_boundary` / H9 check without consuming unknown
  tokens), `_parse_pointer_clause` and `_parse_overflow_clause`, delegating
  per-verb clauses to `_parse_clause`. `BY` after `DELIMITED` is
  optional (`DELIMITED SIZE`, `DELIMITED "," OR ALL SPACE`); a delimiter is taken
  only when the next token is operand-shaped (`_next_is_delimiter`), so
  `DELIMITED INTO X` leaves INTO for its own clause. Operands and delimiters are
  re-quoted literals (`literal_operand_text`).
- **STRING groups** (#576). Besides the flat `operands` / `delimiters`,
  `StringStatement.groups` is `[{"sources": [...], "delimiter": d}]`: each
  `DELIMITED BY` closes the sources read since the previous one; trailing
  sources with no `DELIMITED BY` form a last group with `delimiter: None`.
  Built in the model's `add_operand` / `add_delimiter`.
- **UNSTRING.** `DELIMITED BY d1 OR d2 ...` collects every delimiter
  (`delimiters`), with `delimiter_all` a parallel bool list emitted by `to_dict()`
  only when some delimiter is `ALL`. `_parse_into_targets` accepts a comma list
  and stops at `POINTER`, `OVERFLOW` and statement boundaries (it only breaks; the
  outer clause loop records the H9 warning). `ON` (before `OVERFLOW`), `WITH`
  (before `POINTER`) and `IN` (after `TALLYING`) are optional, as in STRING; a
  bare `OVERFLOW` opens `on_overflow`; `TALLYING [IN] C` sets
  `tallying_variable`. Pinned by `tests/cobol/unit/test_unstring_gaps.py`.

## DISPLAY

- `DisplayStatementParser.parse` delegates clauses (`UPON`, `AT`, screen
  phrases, `[WITH] NO ADVANCING`) to `_try_parse_display_clause` /
  `_parse_with_or_no_advancing`, boundary checks to `_stops_display_items`, and
  item formatting to `_consume_display_item`.
- Items: `STRING_LITERAL` / `IDENTIFIER` / `NUMERIC_LITERAL` /
  `FIGURATIVE_CONSTANT` (`DISPLAY SPACE`), a signed numeric literal (`DISPLAY
  +123`, one item via `consume_signed_numeric`, CORPUS-C1), comma-separated, with
  `is_statement_boundary` and the H9 check before each identifier.
  `_consume_subscript` skips layout tokens inside the parentheses, so a line
  break there adds no space to the item text (META-C21), and folds a following `( ... )` -- found past a line break via
  `peek_past_noise` -- into the preceding item, keeping nested parens literally
  (`TAB(FUNCTION MOD(3 2))`); `ELEM OF GRP` folds too. A second group after
  the subscript (and after any qualifier) is the reference modification,
  folded the same way (`X(I)(1:N)`, colon joined tight as MOVE renders it);
  before 2026-11-11 it was left behind and the bare `(` ended the item list,
  losing `(1:N)` and every later item (`test_display_subscript_refmod.py`). `FUNCTION name[(args)][(refmod)]`
  is one item rendered as MOVE renders it (`"FUNCTION TRIM(A)"`). Literals are
  re-quoted; typed literals keep `raw_value`.
- `[WITH] NO ADVANCING` sets `with_no_advancing` (`WITH` / `NO` / `ADVANCING`
  lex as dedicated token types, so they need their own branch). `UPON device`
  continues the clause loop afterwards (`DISPLAY x UPON CONSOLE WITH NO
  ADVANCING`; breaking out left the period for a phantom `"."` paragraph). `AT`
  positioning (audit finding M3): the combined numeric form `AT 0330` (line 3, column 30, via
  `divmod(value, 100)`) and the keyword form `AT LINE n COLUMN m`
  (`_parse_at_clause`, which also takes `COL` and data-name operands and a
  bare `AT identifier`). Every screen phrase goes into `screen_phrases`
  (`"AT 0330"`, `"AT LINE 3"`, `"COLUMN WS-C"`, `"HIGHLIGHT"`, `"BLANK
  SCREEN"`, `"FOREGROUND-COLOR IS 2"`; `_parse_screen_phrase`), after `AT`,
  after `WITH`, or bare: an operand phrase (`LINE` / `COL` / `POSITION` /
  `SIZE` ...) once an item has been read, a lone attribute word only once
  another screen phrase has -- `DISPLAY BELL` shows the SYMBOLIC CHARACTER
  BELL. Without `WITH` / `AT`, a word the program declares as a data item
  (`ParseContext.known_data_names`) is always an item: `COLOR`, `POS`, `COL`
  are ordinary names in IBM Enterprise COBOL (#821). `is_screen_display` is true with any screen phrase or `UPON CRT`
  (lu mock splices such a DISPLAY out: GnuCOBOL's curses mode hides its
  run markers). `DISPLAY OMITTED` keeps `OMITTED` as its item.

## ACCEPT

- `AcceptStatementParser.parse` delegates `FROM` to `_parse_from_clause` and
  extended screen clauses to `_parse_extended_clauses` (via
  `_EXTENDED_FLAG_SETTERS`).
- Operand: qualified / subscripted (`ACCEPT X OF Y`, `ACCEPT T (2)`), guarded by
  `is_statement_boundary` so a missing operand does not eat the next verb;
  `ACCEPT cd [MESSAGE] COUNT` is accepted (MESSAGE optional, NIST CM101M). A
  separator after the operand is a
  space (`ACCEPT X, FROM DATE`, #569).
- `FROM DATE` / `TIME` / ... with a trailing format (`YYYYMMDD`, `YYYYDDD`) is
  folded into `from_source` (left in the stream it became a phantom paragraph).
  `FROM ENVIRONMENT "name"` stores the name via `set_environment_name()`.
- Extended clauses (shamrice corpus shapes): `AT nnnn` (numeric form only), `WITH`
  optional before `SECURE`, `NO-ECHO`, `TIMEOUT n`, `AUTO-SKIP`, `UPPER`.
  `SECURE` (masks with `*`) and `NO-ECHO` (shows nothing) are distinct flags
  (`secure` vs `with_no_echo`); `timeout_value`, `auto_skip`, `upper`. Not
  implemented: `CURSOR`, `BEEP` / `BELL`, `COLOR` / `FOREGROUND-COLOR` /
  `BACKGROUND-COLOR`, `UPDATE`.
- `[ON] EXCEPTION` / `NOT [ON] EXCEPTION` bodies go to
  `IOAcceptStatement.on_exception` / `.not_on_exception`; `END-ACCEPT` is consumed.

## XML / JSON

- `XmlJsonStatementParser` matches bare `XML` / `JSON` by value, with any
  number of layout tokens before the `GENERATE` / `PARSE` (`peek_past_noise`;
  a 5-token lookahead lost the statement behind a block of floating comment
  lines, #32). `parse` delegates `FROM` to `_parse_from_operand` and clause
  scanning to `_collect_clause_tokens`, which keeps its own clause words even
  where they are verbs elsewhere (`SUPPRESS`, `NOT`, `ON`, and `WHEN` once a
  SUPPRESS was seen -- `XML GENERATE ... SUPPRESS WHEN SPACES` is one
  statement), and keeps `JSON` when the next word is `BOOLEAN` / `DECIMAL`
  (`CONVERTING x [TO|FROM] JSON BOOLEAN|DECIMAL`, `_is_json_type_word`). Keyed
  on the word *after* JSON because TO / FROM are optional: keying on a
  preceding `TO` cut JSON PARSE's `FROM JSON BOOLEAN` and the bare forms at
  JSON, dropping `ON EXCEPTION` and hoisting its handler into the paragraph
  (#574). Clause data names are structured into `count_in` / `into_item` /
  `clause_items` (`_record_clause_items` via `_consume_clause_item_name` /
  `_consume_clause_paren_group`).
- `_consume_processing_procedure` reads `[PROCESSING] PROCEDURE [IS] p
  [THRU|THROUGH q]` starting at either word (`XML PARSE x PROCEDURE IS p` sets
  `processing_procedure`), looking past line breaks (`peek_past_noise`) for `IS`
  and `THRU` (#394, #405). PROCEDURE is the required keyword: `XML PARSE x
  PROCESSING p` reports `XML PARSE: PROCESSING must be followed by PROCEDURE`
  and still sets `processing_procedure` to `p` (it used to land in
  `clause_items` silently, #34). A missing procedure or THRU name is an error.
  An `OF` / `IN` section after either name is kept in
  `metadata["processing_qualifier"]` / `["processing_thru_qualifier"]`
  (2026-12-16, `tests/cobol/unit/test_procedure_name_qualifiers.py`).
- `_is_operand` is the operand test for the primary operand, the GENERATE
  FROM item and the PROCESSING PROCEDURE names: not a statement boundary and
  not the separator period. `is_statement_boundary('.')` is False, so the
  period used to be taken as the missing operand with no error, and the
  clause loop then swallowed the next paragraph header (#33). A missing
  primary operand reports `<verb> <action> requires an operand` and consumes
  the optional `END-XML` / `END-JSON` and period.
- `_parse_exception_clauses` accepts either handler alone: a `NOT [ON]
  EXCEPTION` with no `ON EXCEPTION` before it (IBM's JSON PARSE sample) used
  to be left unparsed, its body hoisted into the paragraph as unconditional
  statements. Nested in another statement's body and not closed by its own
  END-XML/END-JSON before the period, a lone `NOT ON EXCEPTION` is left to
  the enclosing statement (`CALL ... ON EXCEPTION JSON GENERATE ... NOT ON
  EXCEPTION ... END-CALL`): the PROCEDURE loop marks the statements it
  dispatches itself (`_utils.mark_top_level_statement` /
  `is_top_level_statement`). Pinned by
  `tests/cobol/regression/test_xml_json_not_on_exception_alone.py`.

## ALLOCATE and FREE

`allocate_free_parsers.py` -> `AllocateStatement` / `FreeStatement`, registered in
the minimal/rare group after `UseStatementParser`, matched by value (no
`TokenType`, see [statements.md](statements.md#registration-and-matching)).
`ALLOCATE {identifier-1 CHARACTERS | identifier-2} [INITIALIZED] [RETURNING
identifier-3]` -> `is_characters` / `size_expr` (the arithmetic expression up to
CHARACTERS, as source text: `LENGTH OF X`, `FUNCTION LENGTH(X)`, `10`; CORPUS-C3),
`data_item` (the BASED item form), `initialized`, `returning_target`; a missing
first operand is reported. `FREE identifier-1 [identifier-2] ...` ->
`pointer_names`; zero pointers is reported after the loop (`FREE.` errors, `FREE
WS-PTR.` does not).

**Fail-soft COMPUTE trees.** `build_compute_expression_tree` leaves `expression_tree` as `None` when the expression parser raises. Every such fallback logs at debug with the traceback (`logging.getLogger(module)`), so `logging.basicConfig(level=logging.DEBUG)` shows why an answer was left out (in the process doing the work: an `iter_isolated` worker started by spawn or forkserver has no handlers, so a parallel run drops these records); `tools/silent_except_ratchet.py` keeps new catch-alls from swallowing silently.

## See also

- [statements.md](statements.md) — table, boundary invariants, shared helpers, conditions, literal re-quoting
- [statements-control.md](statements-control.md) · [statements-io.md](statements-io.md) — the other verb groups
- [../ast-models.md](../ast-models.md) — `MoveStatement`, `ArithmeticStatement`, `SetStatement`, `IOAcceptStatement` fields
- [../analysis.md](../analysis.md) — ConstantFolder, MoveTypeChecker and other consumers
- [orchestration.md](orchestration.md#core-infrastructure) — `IStatementParser` / `ITokenStream` / `ParseContext`, which every parser here implements or takes (`lucille.cobol.frontend.interfaces`)
- [history](../history/parser.md) — archived dated notes behind these rules

CodeRabbit on PR 140 (2026-12-09): MOVE operand collection stops at a scope word that a surrounding legacy `ON` made a boundary (`is_scope_word`).

2026-12-10 (bug hunt 1210): `SetStatementParser._starts_another_group` looks past separator commas/semicolons and balanced parenthesized subscript expressions (`_peek_past_group_separators`, `_skip_paren_group`), so `SET A TO 1, B TO 2` and `SET A TO 1 TBL(I + 1) TO 2` keep every group; `_ExpressionTreeParser._parse_primary` loops over interleaved `OF`/`IN` qualifiers and multiple `(...)` groups so `COMPUTE` builds trees for `TBL(1)(2:3)` and `TBL(1) OF GRP`.
