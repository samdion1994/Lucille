---
type: Module
title: Preprocessing — Directives, Conditionals, SQL Comments & REPLACE
description: PROCESS/CBL compiler directives and option_card_defines, SQL comment blanking (_sql_comments.py), conditional compilation (>>IF/>>EVALUATE/>>DEFINE), REPLACE / REPLACE ALSO, and strip_unexpanded_copy_statements.
tags: [preprocessing, directives, conditional-compilation, replace, sql-comments]
timestamp: 2026-12-19T00:00:00Z
---

# Directives, Conditionals, SQL Comments & REPLACE

Covers compiler option cards (`strip_compiler_directives`, `option_card_defines`)
and conditional compilation (`preprocess_conditional_compilation`) in
`src/lucille/cobol/_source_text/normalize.py`, SQL comment blanking in
`src/lucille/cobol/_sql_comments.py`, and `REPLACE` / unexpanded `COPY`
stripping in `src/lucille/cobol/preprocess/replace_statement.py`. All passes
preserve the physical line count.

## Contents

* [Compiler directives: PROCESS / CBL](#compiler-directives-process--cbl)
* [SQL comments (`_sql_comments.py`)](#sql-comments-_sql_commentspy)
* [Conditional compilation](#conditional-compilation)
* [REPLACE and un-expanded COPY](#replace-and-un-expanded-copy)
* [See also](#see-also)

## Compiler directives: PROCESS / CBL

```python
from lucille.cobol.preprocess import (
    strip_compiler_directives,
    option_card_defines,
    preprocess_conditional_compilation,
)
```

`strip_compiler_directives` (implemented by `_DirectiveStripper` using
`_directive_line_layout`, `_is_id_division_header`, and `_is_option_card`)
blanks `PROCESS` / `CBL` option cards ahead of the
program. Sequence-area presence is decided from cols 1-6 (blank or digits), and
the directive section closes at `ID_DIVISION_HEADER_RE` (any 6 chars + blank
col 7, shared with `CobolParser._skip_to_identification_division`), so a tagged
header `CHG001 IDENTIFICATION DIVISION.` ends the section and a later
`PROCESS SECTION.` is never blanked
(`tests/cobol/regression/test_sequence_area_tag_header.py`).

* **Batch compiles**: an `END PROGRAM` marker (ending at its period in cols
  8-72, including `END` ending one line and `PROGRAM` starting the next, or the
  program name on the next line) reopens the directive section so subsequent
  programs in a batch can carry their own `PROCESS`/`CBL` cards. A reopened
  section closes at the first non-card, non-comment line; a `PROCESS`/`CBL`
  line ending in `.` (`PROCESS SECTION.`) is code, not a card
  (`tests/cobol/regression/test_process_card_between_programs.py`).
* **`option_card_defines(source)`** (`_source_text/normalize.py`, exported
  from `preprocess`): extracts symbols set by `DEFINE(name[=value])` on
  `PROCESS`/`CBL` cards before the first program (including sequence-numbered
  cards with digits/spaces in cols 1-6; cards after `END PROGRAM` belong to the
  next unit), splits arguments respecting single/double-quoted literals
  (`_iter_define_option_items` / `_split_define_arg_list`), and joins `-`
  continuations across option cards.
* **Flush-left cards in copybook expansion**: `strip_sequence_area` passes a
  full-width line untouched when cols 1-6 are not a plain sequence area AND the
  line matches `_COMPILER_DIRECTIVE_RE` (`^(?:PROCESS|CBL)(?:[ \t].*)?$`), so
  column-1 `PROCESS &CICS-31& ...` is not sliced to `S &CICS-31& ...` while
  numbered `PROCESS-FLAG` stays protected (`TestFlushLeftCompilerDirective` in
  `tests/cobol/regression/test_expansion_width_and_tags.py`). Multi-line
  PROCESS/CBL continuation is out of scope there.

## SQL comments (`_sql_comments.py`)

`lucille.cobol._sql_comments` blanks SQL comments (`--` line comments) inside
`EXEC SQL ... END-EXEC` blocks before lexing (preserving line count). It skips
`*>` floating comments and looks past string literals and comments when
checking for a closing `END-EXEC`. See also [../lexer.md](../lexer.md).

## Conditional compilation

```python
preprocess_conditional_compilation(
    source, defined_symbols, warnings=None, define_log=None,
    keep_source_format_directives=False, fixed_format=None,
)
```

Implemented by `_ConditionalCompiler` (`_DIRECTIVES` handler dispatch +
`_ConditionParser` / `_evaluate_condition`; `_ConditionParser._parse_primary`
delegates parenthesized conditions and `DEFINED(...)` calls to
`_try_parse_paren_condition` and `_parse_defined_call`). `CobolParser.parse` runs it on any
source containing `>>` (after normalization, before COPY strip and `REPLACE`);
`_skip_to_identification_division` preserves `>>` lines ahead of the header.
Directive lines and skipped branches are blanked in place.

* **`>>IF` evaluation**: supports `=`, `<>`, `>`, `<`, `>=`, `<=` and word
  forms (`[IS] [NOT] GREATER [THAN]`, `LESS [THAN]`, `EQUAL [TO]`,
  `... OR EQUAL [TO]`; `OR` joins the operator only when `EQUAL` follows),
  `DEFINED(sym)` / `sym [IS] [NOT] DEFINED` (`IS` optional; dangling `IS`/`NOT`
  is a syntax error), and short-circuiting `AND`/`OR`/`NOT` with parentheses
  (`_parse_or`/`_parse_and` parse and validate RHS syntax while skipping
  evaluation of undefined symbols and arithmetic when LHS decides the outcome).
  A `(` that opens an arithmetic operand (`(X + 1) * 2 = 16`) is re-read as
  arithmetic; if neither succeeds, the group's own error is reported
  (`tests/cobol/regression/test_conditional_compilation_word_operators.py`).
* **`>>EVALUATE`**: supports `>>EVALUATE sym` (literal `>>WHEN`s),
  `>>EVALUATE TRUE` (condition `>>WHEN`s), `>>WHEN OTHER`, `>>END-EVALUATE`.
  Stacked `>>WHEN`s (no intervening code; blank/comment lines ignored) share
  their following branch via `_CondFrame.when_pending`
  (`tests/cobol/regression/test_conditional_compilation_stacked_when.py`).
* **`defined_symbols`**: name set/list or `dict[str, str | int | float | bool]`
  (from CLI `--define NAME=VALUE`). Quoted values keep case and stay
  alphanumeric (`{"CODE": "'1'"}` != `01`); unquoted words are upper-cased
  (`{"ENV": "prod"}` matches `'PROD'`), or parsed as numbers.
* **Boolean literals**: `>>DEFINE X AS B'1'` (`B"0"`, any case;
  `_define_literal_value`) and caller `{"X": "B'1'"}` (`_coerce_symbol_value`)
  normalize through `_boolean_literal_value` to `TRUE` / `FALSE`, matching
  `_ConditionParser._resolve`. `AS TRUE` / `AS FALSE` store without warning
  (`tests/cobol/regression/test_define_boolean_literal_compare.py`).
* **`>>DEFINE` expressions and `OVERRIDE`**: hyphenated names allowed
  (`_DEFINE_RE`, which also captures optional `OVERRIDE`). Redefining an
  already-defined symbol without `OVERRIDE` emits a warning and keeps its prior
  value (`_define_symbol`); `AS OFF` undefines it and `AS PARAMETER` keeps the
  caller's supplied value. `>>DEFINE name AS arithmetic-expression` over ASCII
  integers (`_ASCII_INTEGER_RE` — rejects Unicode `²` and `--5`;
  `tests/cobol/regression/test_define_arithmetic_odd_operands.py`) and defined
  integer vars (`+ - * /`, parentheses) is evaluated via
  `_eval_define_arithmetic` (backed by `_DefineArithParser`, also shared with
  `>>IF`/`>>WHEN` arithmetic operands; inexact/non-integer warns and evaluates
  FALSE). A lone word
  (`_DEFINE_WORD_RE`, `AS A`) copies `A`'s value of any type (`AS (A)` is
  integer arithmetic); an undefined word warns and stores the word.
  `_COND_TOKEN_RE` reads `X -1` as `X`, `-1` and treats the sign between two
  operands as binary subtraction.
* **Operand kinds and literal case**: only text outside quotes is upper-cased
  (`_upper_outside_literals`); `_strip_quotes` un-doubles quotes (`'O''BRIEN'`
  -> `O'BRIEN`). `_ConditionParser._resolve` returns `_Operand` (text + numeric
  flag); `_compare_operands` (serving `_compare`, `_values_equal`, and
  `>>WHEN ... THRU`) compares via `Decimal` when both are numeric, else as
  space-padded exact text (`'1' = '01'` and `'10' > '9'` are FALSE; `'A' = 'A  '`
  and `2.50 = 2.5` are TRUE; 20-digit integers stay distinct). Alphanumeric
  values are stored quoted (`_alphanumeric_value`) so `define_log` preserves
  case and kind into copybooks (`tests/cobol/regression/test_conditional_compilation_literals.py`,
  `tests/cobol/regression/test_directive_compare_operand_kind.py`).
* **Inline comments and fixed-format cols 7-72**: `*>` outside literals is
  stripped first (`_strip_directive_comment`). On raw source (ahead of
  normalization), `_fixed_format_lines` uses caller `fixed_format` (True/False)
  or `detect_fixed_format(strip_compiler_directives(...))` minus `>>SOURCE FREE`
  regions (`free_format_flags`), then `_directive_parts(line, fixed=True)`
  slices cols 7-72 so cols 73-80 card IDs never pollute `>>IF` conditions; files
  with no directive past col 72 skip detection
  (`tests/cobol/regression/test_define_stamped_identification_area_issue_467.py`).

Warnings (undefined symbol in comparison -> FALSE, unparseable `>>IF`,
malformed `>>DEFINE`, stray `>>ELSE`/`>>END-IF`, unclosed block, unrecognized
`>>` directive) flow to `ExpansionStatistics.warnings` / stderr; pinned by
`tests/cobol/unit/parser/test_compile_warnings.py::TestH7ConditionalCompilationWarnings`
and `tests/cobol/regression/test_open_findings_m10_regression.py`. For
interaction with copybooks, see
[copybook-expansion.md#conditional-compilation-during-expansion](copybook-expansion.md#conditional-compilation-during-expansion).

## REPLACE and un-expanded COPY

```python
from lucille.cobol.preprocess.replace_statement import (
    apply_replace_statements,
    strip_unexpanded_copy_statements,
    find_replace_statement_spans,
)
```

Both passes run in `CobolParser._preprocess_source` on normalized free-form
text just before lexing, preserve line count, and short-circuit when their
keyword is absent.

### `apply_replace_statements(source, warnings=None)`

Applies `REPLACE ==pseudo-text-1== BY ==pseudo-text-2== [ ... ] .`, cancels at
`REPLACE OFF.`, stacks on active sets with `REPLACE ALSO`, and pops the top
stacked set with `REPLACE LAST OFF.` (`_ReplaceScanner._off_statement`,
`_read_pair`); a plain `REPLACE` replaces the active set.

Matching runs on a COBOL **text-word** stream (`_tokenize_text_words`):
* Space, comma, and semicolon are equivalent separators, not words.
* A separator period is its own word unless followed by a digit (`.5` starts a
  numeric literal).
* `(`, `)`, and `:` are standalone words (so `==WS-A==` reaches `WS-A(1)` and
  `==POS==` reaches `X(POS:LEN)`; `tests/cobol/regression/test_replace_colon_separator.py`),
  except inside IBM `:TAG:` partial-word tags (`_colon_tag_end`), which stay
  attached (`:PFX:-NAME`). `_ReplacePair` preserves original token adjacency
  from `_tokenize_text_words` spans so PICTURE strings like `S9(7)V99` and
  `Z(5).99` stay intact and `IF (A = 1)` keeps its space before `(`.
* Literals compare case-sensitively with any `X`/`N`/`G`/`Z`/`B`/`U`/`NX`/`UX`/`BX`
  prefix bound into the word (`==X==` leaves `X'FF'` untouched); other words
  compare case-insensitively; unclosed literals end at EOL.
* `*>` inline comments are skipped as separators both in target text and inside
  `REPLACE` statements (`_ReplaceScanner._skip_separators`, and
  `_read_pseudo_text` skips `*>` to EOL so `==` inside a comment never closes a
  multi-line pseudo-text operand;
  `tests/cobol/regression/test_replace_inline_comment_in_statement.py`).
* Supports `LEADING`/`TRAILING` (1 non-literal search word, <= 1 replacement
  word) and IBM `==:TAG:==` partial words (`_ReplacePair.partial_word`,
  replacing every occurrence inside non-literal words).
* **EXEC masking**: `_ReplaceScanner` masks `EXEC ... END-EXEC` blocks
  (`_mask_exec_blocks`, skipping literals, `*>` comments, and `==...==`
  pseudo-text via `_skip_pseudo_text`) before scanning for `REPLACE`, so SQL
  `SELECT REPLACE('a', ',', '.')` is not mistaken for a COBOL `REPLACE`
  statement; active substitutions still apply inside EXEC blocks.
* Shares comment-entry masking and EOL-literal rules with `CopyStatementLexer`.
  Warns on active set at EOF or malformed `REPLACE`.

`find_replace_statement_spans(source)` returns `(start, end)` spans from
`_ReplaceScanner` so `_skip_to_identification_division` preserves a `REPLACE`
ahead of `IDENTIFICATION DIVISION`.

### `strip_unexpanded_copy_statements(source, warnings=None)`

Blanks `COPY` statements when no copybook expansion ran (no-op after
expansion). Reuses `CopyStatementLexer` so multi-line `REPLACING ==...==`
holding keywords/periods never leaks into statements; skips the lexer when no
word-bounded `COPY` (`_COPY_WORD_RE`) exists. Appends one warning per stripped
`COPY` plus lexer warnings, and records 1-based `(first, last)` spans in
`omitted_lines` -> `TokenStream.omitted_source_lines` so `EVALUATE` can
distinguish a `WHEN` whose body was an unexpanded `COPY` from a stacked `WHEN`.

Pinned by `tests/cobol/regression/test_replace_and_copy_pseudo_text.py`.

## See also

* [../preprocessing.md](../preprocessing.md) — pipeline overview and routing
* [normalization.md](normalization.md) — fixed-format normalization and `>>SOURCE FORMAT`
* [copybook-expansion.md](copybook-expansion.md) — `COPY ... REPLACING` and conditional compilation during expansion
