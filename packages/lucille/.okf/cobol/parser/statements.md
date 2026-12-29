---
type: Module
title: Statement parsers
description: The PROCEDURE DIVISION statement layer -- the verb-to-parser table, first-match registration, the statement-boundary invariants every parser must keep (no silent swallowing), the shared helpers in parsers/statements/_utils.py, literal re-quoting (_literals.py), condition trees (_conditions.py), handler/clause bodies, and how to add a new statement parser.
tags: [parser, statement, registry, boundary, conditions, utils]
timestamp: 2026-12-23T00:00:00Z
---

# Statement parsers

`src/lucille/cobol/parsers/statements/` holds 33 verb-parser files plus two
shared helpers (`_utils.py`, `_conditions.py`); every class implements
`IStatementParser` (`matches()` + `parse()`), and all 72 are registered in
`create_statement_registry()` (`parsers/divisions/procedure_registry.py`) and
dispatched first-match by `StatementParserRegistry`. This file holds the
cross-verb contract: [boundary invariants](#boundary-invariants),
[shared helpers](#shared-helpers-_utilspy),
[conditions](#condition-trees-_conditionspy), and
[adding a parser](#adding-a-new-statement-parser). Per-verb rules live in
[statements-control.md](statements-control.md),
[statements-data.md](statements-data.md), and
[statements-io.md](statements-io.md).

## Contents

- [Statement parser table](#statement-parser-table)
- [Registration and matching](#registration-and-matching)
- [Boundary invariants](#boundary-invariants)
- [Shared helpers (`_utils.py`)](#shared-helpers-_utilspy)
- [Clause and handler bodies](#clause-and-handler-bodies)
- [Literal re-quoting (`_literals.py`)](#literal-re-quoting-_literalspy)
- [Condition trees (`_conditions.py`)](#condition-trees-_conditionspy)
- [Adding a new statement parser](#adding-a-new-statement-parser)
- [Swallow-sweep regression harness](#swallow-sweep-regression-harness)
- [See also](#see-also)

## Statement parser table

| File | COBOL Verbs | Rules in |
|------|------------|----------|
| `accept_parser.py` | ACCEPT | data |
| `allocate_free_parsers.py` | ALLOCATE, FREE (`AllocateStatementParser` / `FreeStatementParser`) | data |
| `arithmetic_parsers.py` | ADD, SUBTRACT, MULTIPLY, DIVIDE, COMPUTE | data |
| `call_parser.py` | CALL | control |
| `close_parser.py` | CLOSE | io |
| `communication_parsers.py` | SEND, RECEIVE, ENABLE, DISABLE, PURGE (COBOL-85 Communication Module) | io |
| `delete_parser.py` | DELETE | io |
| `display_parser.py` | DISPLAY | data |
| `entry_parser.py` | ENTRY | control |
| `evaluate_parser.py` | EVALUATE | control |
| `exception_parsers.py` | RAISE, RESUME, VALIDATE (COBOL 2002) | control |
| `go_parser.py` | GO TO | control |
| `ibm_exec_statements.py` | EXEC SQL / SQLIMS, EXEC CICS, EXEC IMS DLI | io |
| `if_parser.py` | IF | control |
| `initialize_inspect_parsers.py` | INITIALIZE, INSPECT | data |
| `invoke_parser.py` | INVOKE (OO method invocation) | control |
| `legacy_verb_parsers.py` | EXHIBIT, EXAMINE, TRANSFORM, ENTER, NOTE, CHAIN, READY/RESET TRACE, SERVICE LABEL/RELOAD, TITLE | control |
| `move_parser.py` | MOVE | data |
| `open_parser.py` | OPEN | io |
| `perform_parser.py` | PERFORM | control |
| `read_parser.py` | READ | io |
| `report_writer_parsers.py` | INITIATE, TERMINATE, SUPPRESS (GENERATE is in `simple_statement_parsers.py`) | io |
| `rewrite_parser.py` | REWRITE | io |
| `search_parser.py` | SEARCH | control |
| `set_parser.py` | SET | data |
| `simple_statement_parsers.py` | ALTER, CANCEL, COMMIT, CONTINUE, NEXT SENTENCE (`NextSentenceStatementParser`), EJECT, SKIP1/2/3 (`SkipStatementParser`; inline directives only, see [orchestration.md](orchestration.md#pipeline)), EXIT, GENERATE, GOBACK, RELEASE, RETURN, ROLLBACK, USE | control / io |
| `sort_merge_parsers.py` | SORT, MERGE | io |
| `start_parser.py` | START | io |
| `stop_parser.py` | STOP | control |
| `string_unstring_parsers.py` | STRING, UNSTRING | data |
| `unlock_parser.py` | UNLOCK | io |
| `xml_json_parser.py` | XML GENERATE / PARSE, JSON GENERATE / PARSE | data |
| `write_parser.py` | WRITE | io |
| `_utils.py` | Shared clause-collection, boundary, and operand helpers | this file |
| `_conditions.py` | `build_condition_expression` — structured condition trees for IF, PERFORM UNTIL, EVALUATE, SEARCH WHEN | this file |

AST node classes live in [../ast-models.md](../ast-models.md).
`ExecCicsStatement` / `ExecImsStatement` subclass `CobolStatement`, so
`get_all_statements()` returns them like every other statement.

## Registration and matching

- `create_statement_registry()` registers parsers in first-match priority order
  (more specific before general), pinned by
  `tests/cobol/unit/test_procedure_registry_dispatch_order.py` (`EXPECTED_ORDER`,
  `DISPATCH_CASES`).
- **Words with no `TokenType` match by value, never by type.** `PURGE` / `RAISE`
  / `RESUME` / `VALIDATE` / `TITLE` lex as `IDENTIFIER` and match via
  `_utils.matches_word`; `ALLOCATE` / `FREE` via
  `allocate_free_parsers._matches_bare_verb` (like `XmlJsonStatementParser` for
  `XML` / `JSON`). Never use `matches_keyword(stream, TokenType.IDENTIFIER, ...)`
  (it claims every identifier). Keeping them out of `KEYWORDS` lets data items
  named `FREE` work everywhere except a statement start.
- **Context-gated matches:** `TITLE` only before a string literal; `VALIDATE`
  only before a data-name (`VALIDATE.` stays a paragraph); `READY` / `RESET` only
  before `TRACE`; `SERVICE` only before `LABEL` / `RELOAD`; `NEXT` only before
  `SENTENCE` (via `peek_past_noise`).
- Compiler-directing no-ops (`EJECT`, `SKIP1/2/3`) have dedicated `TokenType` /
  `KEYWORDS` entries (so `EJECT.` never opens a paragraph) and a no-op parser (so
  period-less `EJECT` never warns). Copybooks behave identically after expansion.

## Boundary invariants

The recurring defect here is a period-less statement **swallowing what follows**
(next statement, enclosing `ELSE`/`END-IF`, or paragraph header) into its operand
list with `success == True` and no warning. Every open-ended collection loop must
stop at a boundary *without consuming it*:

1. **Every verb is a boundary.** Each verb belongs in `_utils.STATEMENT_TOKEN_TYPES`
   (when it has a `TokenType`; `GO` alongside `GOTO`) **and** `STATEMENT_KEYWORDS`
   (including value-only verbs like `PURGE`/`RAISE`/`RESUME` and no-ops
   `COMMIT`/`ROLLBACK`/`NEXT`). Exceptions (type only, because declared
   data-names or `ANSI_COBOL` unreserved words of that spelling lex as
   `IDENTIFIER` and must not stop loops): legacy verbs
   `CHAIN`/`NOTE`/`EXHIBIT`/`EXAMINE`/`TRANSFORM` (#525), IBM listing/service
   verbs `EJECT`/`SKIP1-3`/`READY`/`RESET`/`SERVICE`, and unreserved `GOTO`
   (retyped by `UNRESERVED_KEYWORD_TYPES`, CORPUS-C2). Pure
   clause words (`ON`, `OTHERWISE`, `THEN`, `END-*`) stay out; a construct that
   needs a temporary boundary word (`ON ... OTHERWISE`) uses
   `_utils.scope_boundary_words(words)` (`ContextVar` manager) + `is_scope_word`.
2. **Every list loop calls `is_statement_boundary(token)`** (checks
   `STATEMENT_TOKEN_TYPES` / `STATEMENT_KEYWORDS` / `SCOPE_TERMINATORS` /
   `CONTROL_FLOW_BOUNDARIES`) before taking an `IDENTIFIER` — including nested
   helpers (UNSTRING `INTO`, SORT/MERGE keys/files, INSPECT TALLYING). Never
   silently skip keyword-typed tokens as noise or re-derive local stop lists.
3. **Literals are never keywords.** `IF X = "IF"`, `WHEN "ELSE"`, `UNTIL X =
   "END-IF"` must never end a statement: `is_statement_boundary`,
   `_looks_like_statement_boundary`, `parse_arithmetic_operands`, and the
   condition/operand loops exempt `LITERAL_TOKEN_TYPES` and compare clause words
   with `_utils.keyword_upper()` (`""` for literals). Pinned by
   `tests/cobol/regression/test_keyword_spelled_literal_conditions.py`.
4. **Enclosing scope terminators are boundaries.** `END-ADD` / `END-SUBTRACT` /
   `END-MULTIPLY` / `END-DIVIDE` / `END-COMPUTE` lex as `IDENTIFIER`s
   (`SCOPE_TERMINATORS`). Stop at any unowned terminator and consume your own
   (e.g. `parse_size_error_clauses(end_keyword=)`): an unconsumed own terminator
   followed by `.` spawns a phantom paragraph.
5. **Paragraph headers are boundaries (H9).** `looks_like_paragraph_boundary()`
   fires when an identifier (a) opens a new line (`previous_meaningful_token`'s
   line), (b) is followed by `.` or `SECTION`, (c) is not in
   `ParseContext.known_data_names`, `ParseContext.known_file_names` (GEN-C1),
   `SPECIAL_REGISTERS`, or `NON_PARAGRAPH_RESERVED_WORDS` (`DECLARATIVES`/
   `FACTORY`/`OBJECT` deliberately excluded), and (d) in fixed format
   (`CobolParser.source_is_fixed_format`), is not in Area B (normalized column
   `< NORMALIZED_AREA_B_COLUMN` = 5, original col < 12). Operand loops AND it
   with `looks_dedented_relative_to(token_column(tok), reference_column)` (column
   `<=` the verb's is a boundary; only strictly deeper tokens are operands) and
   call `warn_paragraph_boundary_swallowed()` before breaking (MOVE, DISPLAY,
   COMPUTE, STRING, UNSTRING, INSPECT, OPEN, CLOSE, SET, CANCEL, SORT/MERGE,
   INITIALIZE, and arithmetic target/GIVING lists). Condition, argument-list, and
   clause-body loops call `ends_at_paragraph_header(stream, reference_column=None)`
   (IF condition, PERFORM UNTIL, CALL USING, INITIALIZE, EVALUATE WHEN body,
   `collect_clause_stmts`, size-error bodies). `is_statement_boundary()` itself
   excludes H9. Known residual: an undeclared identifier (unexpanded COPY) alone on
   a line at/left of the verb column reads as a paragraph with a warning.
6. **Separators are skipped, not stopped at.** `_utils.skip_statement_separators`
   (whitespace + `SEPARATOR_TOKEN_TYPES`) runs at the top of every statement-list
   loop and before handler clauses (CALL, READ, WRITE, `parse_invalid_key_clauses`);
   comma-separated operand lists consume `,`/`;` and continue. Condition and
   expression loops skip bare separators only outside parens via
   `_utils.is_bare_separator(token, paren_depth)` / `paren_depth_after()` (keeping
   `,` in `FUNCTION MAX(A, B)`). Pinned by
   `tests/cobol/regression/test_condition_expression_separators.py`.
7. **Look past layout before reading the next word.** Use `peek_past_noise` /
   `skip_whitespace` (over WHITESPACE, NEWLINE, CONTINUATION, COMMENT); bare
   `peek()` breaks across line splits and continuations. Pinned by
   `tests/cobol/regression/test_keyword_line_breaks.py`.
8. **Report malformed input instead of guessing.** Missing required parts record a
   non-fatal error via `get_parse_context(stream)` + `report_parse_error` (lands
   in `ParseResult.errors` in both modes without dropping the node): MOVE without
   `TO`, source (#98), or targets; INVOKE without object/method; ALLOCATE without
   operand; FREE without pointer; COMPUTE with unbalanced parens; EXEC without
   `END-EXEC`; inline PERFORM without `END-PERFORM`, or `TIMES` combined with
   `UNTIL`/`VARYING`/`WITH TEST` (#99).
9. **Never consume speculatively and discard.** Peek first (PERFORM `TIMES`,
   ACCEPT `FROM DATE`, `OF`/`IN` qualifiers); leave unexpected tokens in the
   stream or warn via `_warn_stray_trailing_token`.

## Shared helpers (`_utils.py`)

| Helper | Contract |
|--------|----------|
| `is_statement_boundary(token)` | Four-way boundary check; literals are never boundaries. |
| `scope_boundary_words(words)` / `is_scope_word` | `ContextVar` context manager adding construct-local boundary words (e.g. `ON ... OTHERWISE`). |
| `looks_like_paragraph_boundary` / `warn_paragraph_boundary_swallowed` / `looks_dedented_relative_to` / `token_column` / `ends_at_paragraph_header` | H9 paragraph-boundary detection and single-shot warning. |
| `keyword_upper(token)` | Upper-cased keyword string, `""` for a literal. |
| `skip_whitespace` / `peek_past_noise` / `_NOISE_TOKEN_TYPES` | Skip/peek past WHITESPACE, COMMENT, NEWLINE, CONTINUATION. |
| `skip_statement_separators` / `is_bare_separator` / `paren_depth_after` | Separator handling (rule 6). |
| `previous_meaningful_token` | Last consumed non-layout token (detects nested `.` consumption and H9 line changes). |
| `consume_optional_subscript(stream, parts)` | Folds nested `( ... )`; at depth > 0 stops without consuming at `.`, arithmetic scope terminators, or statement/control-flow keywords so an unbalanced `(` cannot eat the program. |
| `consume_optional_qualifiers(stream, value)` | Folds `(subscript)` groups and `OF`/`IN` hops (peeking for an identifier before consuming `OF`/`IN`). |
| `join_source_parts(parts)` | Renders operand tokens cleanly (tight parens/ref-mod `:`, glued leading sign: `FUNCTION UPPER-CASE(WS-X)`, `TBL(1, 2)`). |
| `consume_signed_numeric` / `consume_value_operand` / `consume_keyword_and_operand` | Signed literals across layout, value operands with qualifiers, optional keyword + operand (`GIVING`, `REMAINDER`). |
| `parse_arithmetic_operands` / `ARITHMETIC_OPERAND_TOKEN_TYPES` / `collect_operands` | Operand-list collectors (`collect_operands` delegates boundary checks and formatting to `_is_operand_boundary` / `_consume_operand_value`; figuratives, qualifiers, re-quoted literals, separator/boundary/H9 aware). |
| `literal_operand_text` / `is_procedure_name_token` / `bare_end_starts_at_end_clause` / `matches_word` | Typed/quoted literal text, all-digit procedure names, bare `END` vs `END PROGRAM|FUNCTION|DIVISION`, value-only verb matching. |
| `collect_clause_stmts` / `parse_invalid_key_clauses` / `parse_size_error_clauses` | Registry-dispatched handler bodies (`parse_size_error_clauses` delegates to `_consume_on_size_error` / `_consume_not_on_size_error`; see below). |
| `try_parse_nested_statement` | Parses one nested statement; unrecorded exceptions (`_already_recorded` unset) warn and skip, except `RecursionError`, which re-raises so the outer loop records an **error** (`success=False`, #375). |
| `get_parse_context` / `report_parse_error` | Record-and-continue non-fatal error reporting. |
| `collect_exec_sql_text(stream, sql=...)` | EXEC block text ([statements-io.md](statements-io.md)) via `_append_exec_sql_token`: skips `TokenType.COMMENT` tokens, preserves original quote delimiters (`Token.quote`) when `sql=True` (#597) or `quoted_text` is passed (including empty `STRING_LITERAL`s), preserves space before `:host` (`_spaced_colon`: `INTO :WS-A` vs `A:B`), and ignores `END-EXEC` inside SQL `--` / block comments (`_skip_sql_line_comment`, `_skip_sql_block_comment`) when a later `END-EXEC` closes the block. |

**Folded references reach analyzers.** Operands retain qualifiers/subscripts
(`"WS-NUM OF GRP-1"`, `"WS-TAB ( 3 )"`). Analyzers keying items by bare name must
normalize via `analysis._names` (`base_data_name`, `bare_item_name`; pinned by
`tests/cobol/regression/test_folded_reference_analyzers.py`).

## Clause and handler bodies

- **IO clause bodies** (`AT END` / `NOT AT END` / `INVALID KEY` / `NOT INVALID
  KEY` / `AT END-OF-PAGE`): `collect_clause_stmts` dispatches through the
  attached registry, storing statements on both the clause attribute and AST
  children (so `find_all_by_type` and `to_dict()` see inner `CALL`s). Stops at
  `.`, `NOT`/`INVALID`, caller stop word (`END-READ`), `SCOPE_TERMINATORS` /
  `CONTROL_FLOW_BOUNDARIES`, or a period consumed by a nested parser. Pinned by
  `tests/cobol/unit/io_statements/test_clause_bodies.py`.
- **`ON SIZE ERROR` / `NOT ON SIZE ERROR`** (`parse_size_error_clauses` /
  `_parse_size_error_stmts`): `ON` optional; `NOT` consumed only when opening
  `NOT [ON] SIZE ERROR` (leaving an enclosing `CALL`'s `NOT ON EXCEPTION` intact).
  `end_keyword` consumes the statement's own terminator (and trailing `.`). Never
  replace with a skip-to-period loop (EXEC SQL has no period and `BANK.ACCOUNT`
  does).
- **Paragraph-level vs nested:** `ProcedureDivisionParser` calls
  `mark_top_level_statement(stream)` before each top-level dispatch; parsers ask
  `is_top_level_statement(stream, start)` (used by XML/JSON to decide ownership
  of a lone `NOT ON EXCEPTION`).

## Literal re-quoting (`_literals.py`)

The lexer delivers `STRING_LITERAL` decoded (delimiters stripped, doubled quotes
collapsed). Any site emitting COBOL text must re-escape with
`_literals.quote_literal(value)` (`"` + `"` doubled + `"`); zero internal
dependencies so both `divisions/` and `statements/` can call it.

| Site | Clause |
|------|--------|
| `divisions/data_clauses.py::parse_value_clause` | `VALUE` / `VALUE ALL` (`literal_source()` keeps `raw_value` for typed literals) |
| `divisions/environment_select.py` | `SELECT ... ASSIGN TO <literal>` |
| `statements/move_parser.py` / `display_parser.py` / `write_parser.py` | MOVE source, DISPLAY items/functions, WRITE `FROM` (`raw_value` preferred for typed literals) |
| `statements/_utils.py::literal_operand_text` | STRING / UNSTRING, CALL `USING`, INSPECT, SET, PERFORM VARYING `FROM`/`BY` (via `consume_value_operand`), INITIALIZE `REPLACING ... BY` |

Quoted operands (`"A"` vs `A`, `X'00'` keeping prefix) let analyzers distinguish
literals from data names without an `is_literal` flag (#330). Condition tokens
preserve typed prefixes via `_conditions.condition_token_text` (`X'0000'`,
`typed_literal_prefix`, #331). Level-88 values are the sole undelimited exception
([data-division.md](data-division.md)). Pinned by
`tests/cobol/regression/test_embedded_quote_literals.py` and
`tests/cobol/regression/test_literal_operand_quotes.py`.

## Condition trees (`_conditions.py`)

`build_condition_expression` builds structured condition trees for IF, PERFORM
UNTIL, EVALUATE, and SEARCH WHEN (#348) via `_normalize_condition_tokens`,
`_split_logical_condition`, and `_build_comparison_condition`. Class / sign /
condition-name nodes retain `metadata.raw_condition`. `_IDENTIFIER_RE` accepts
digit-leading condition-names (`IF 88-EXP-TXN-AVANCE`). `AND`/`OR` chains split
in one pass (`find_top_level_operators`) and fold via `_fold_logical`: left-deep
up to `_MAX_LEFT_DEEP_LEGS` (64), balanced pairwise above that so depth stays
O(log n) (avoiding stack overflow at ~1,000 terms, #375). Token-cleaning and
expansion:

- Recombines `>=` / `<=` / `<>` (`_COMPOUND_SYMBOL_OPS`; `_match_symbol_operator`
  also handles `NOT <>`).
- `join_operand()` glues unary `+`/`-` onto numbers (`-7`, not `- 7`); reused by
  `evaluate_parser.py` (#747).
- Drops `TO`/`THAN` after relational words and folds `GREATER [THAN] OR EQUAL
  [TO]` into `GREATER_OR_EQUAL` / `LESS_OR_EQUAL`.
- After `NOT`, resolves the whole operator (`_match_relational_operator`) before
  negating via `_NEGATED_RELATIONAL` (`NOT >=` -> `LESS`).
- **Abbreviated combined conditions:** threads `subject=` to leaves (`A = 1 OR 2
  AND NOT 3`, `A > 1 AND < 5 OR = 9`, optional leading `IS` dropped by
  `_expand_abbreviated_condition`, #403). `_is_literal_leg` accepts typed
  literals (#331) and `ALL <literal|figurative>` (`IF A = ALL '*' OR ALL '-'`).
  A **leading `NOT`** (`NOT A = 1 OR 2`) negates only its own relation (#329:
  `_negate_condition` records `_abbreviation_operator` so the unnegated operator
  repeats; `A NOT = 1 OR 2` still carries `NOT`).
- **Bare data-name legs** (`IF A = 'X' OR WS-B`, `NOT WS-B`, #562): expand as
  abbreviated relations when `ConditionSymbols` (`condition_symbols(context)` from
  `known_data_names` / `condition_names`) confirms the name is a declared data
  item and not an 88. Unknown names or real 88s keep `CONDITION_NAME`.
- **User class & `OMITTED` tests** (#539): `operand IS [NOT] word` (requires
  `IS`) and `operand [IS] [NOT] OMITTED` build `IS [NOT] <word>` nodes via
  `_build_user_class_or_omitted`.
- Condition collectors strip layout tokens and bare separators (rule 6) so a
  trailing `"\n"` cannot degrade a condition into a raw `COMPARISON`.
- Tests: `tests/cobol/unit/parser/`, `tests/cobol/unit/data_items/`,
  `tests/cobol/unit/test_unstring_gaps.py` (`TestFinding08ConditionTrees`),
  `tests/cobol/unit/test_if_parser_comprehensive.py`,
  `tests/cobol/unit/test_perform_edge_cases.py`,
  `tests/cobol/unit/test_evaluate_variants.py`.

## Adding a new statement parser

1. Create `src/lucille/cobol/parsers/statements/foo_parser.py` implementing
   `IStatementParser` (`lucille.cobol.frontend.interfaces`; registry example uses
   `lucille.cobol.frontend.registry`).
2. Register it in `create_statement_registry()` (`parsers/divisions/procedure_registry.py`)
   in first-match priority order.
3. Add a `TokenType` in `lexer.py` if needed, AST node(s) in
   `src/lucille/cobol/models/statements/<category>.py` (`to_dict()`), and exports
   in `parsers/statements/__init__.py` and `models/statements/__init__.py`.
4. Add the verb to `STATEMENT_TOKEN_TYPES` / `STATEMENT_KEYWORDS` (rule 1), call
   `is_statement_boundary` + H9 in every list loop, and report missing required
   operands (rule 8).
5. Update `EXPECTED_ORDER` / `DISPATCH_CASES` in
   `tests/cobol/unit/test_procedure_registry_dispatch_order.py` and add a real
   fixture to `FIXTURES` in `tests/cobol/unit/statement_drops/` (both fail
   automatically if omitted).

## Swallow-sweep regression harness

`tests/cobol/unit/statement_drops/` tests every registered parser with a
period-less snippet followed by a marker statement:

- One `Fixture(node_type, snippet, needs_file)` per class in
  `create_statement_registry()` (`test_fixture_table_covers_every_registered_parser`
  diffs against `get_all_parsers()`).
- `test_marker_survives_after` checks **`CobolParagraph.statements`** (flat
  source order), never `CobolProgram.get_all_statements()` (which recurses into
  children and false-passes on a swallowed marker; pinned by
  `TestHarnessDetectsSwallowing`).
- Fixtures must exercise a real loop/boundary check (e.g. subscripted `GIVING`
  targets exercising `consume_optional_subscript`), verified by mutating the
  boundary check.

## See also

- [../index.md](../index.md) — layer order; imports at module level
  (`tests/cobol/contracts/test_local_imports.py`)
- [../parser.md](../parser.md) — parser routing page
- [statements-control.md](statements-control.md) · [statements-data.md](statements-data.md) · [statements-io.md](statements-io.md) — per-verb rules
- [divisions.md](divisions.md) · [data-division.md](data-division.md) — division parsers
- [orchestration.md](orchestration.md) — `TokenStream`, registry, `ParseContext`
- [../ast-models.md](../ast-models.md) — statement AST node classes
- [../history/parser.md](../history/parser.md) — archived dated notes
