---
type: Module
title: Lexer
description: Tokenizes COBOL source into Token objects (CobolLexer, tokenize_cobol), the TokenType enum, literal helpers (_literals.py), COBOL word lists (_vocabulary.py), and line splitting (lucille.core.lines). Pure Python.
tags: [lexer, tokenizer, token-type]
timestamp: 2026-12-19T00:00:00Z
---

# Lexer

`src/lucille/cobol/lexer.py` — pure-Python `CobolLexer` converts COBOL text into
`list[Token]`. The parser always lexes **normalized free-form** text
(`free_form=True`): `normalize_fixed_format` (see
[preprocessing.md](preprocessing.md)) strips fixed-format comment lines
(column 7 `*`/`/`) and sequence/identification areas before lexing.
`tokenize_cobol()` (and `lu cobol tokenize`) runs the same normalize-then-lex
pipeline. Supporting modules: `_literals.py` (literal round-tripping),
`_vocabulary.py` (shared COBOL word lists), and `lucille.core.lines`
(`split_source_lines`).

## Public API

```python
from lucille.cobol import CobolLexer, Token, TokenType, tokenize_cobol, LexerError

lexer = CobolLexer(source, filename="<string>",
                   dialect=DialectType.IBM_ENTERPRISE, free_form=False)
tokens: list[Token] = lexer.tokenize()
lexer.get_errors() / lexer.has_errors()      # list[LexerError]
lexer.get_warnings() / lexer.has_warnings()  # list[str]
lexer.decimal_point_is_comma                 # bool, from SPECIAL-NAMES
lexer.currency_signs                         # dict[str, str], symbol -> string

tokens = tokenize_cobol(source, filename="<string>", dialect=...,
                        free_form=False, keep_comments=True)
# raises the first LexerError; discards warnings
```

`Token` (`@dataclass(slots=True)`): `type: TokenType`, `value: str`,
`location: SourceLocation`, `raw_value: str | None = None` (source spelling when
it differs from `value`: typed literals, `DECIMAL-POINT IS COMMA` numbers,
merged `&` literals), `quote: str | None = None` (`'` or `"` delimiter of a
`STRING_LITERAL`; excluded from equality/repr; `None` for continued or merged
`&` literals; used by embedded SQL where `"X"` is a delimited identifier).
`STRING_LITERAL` `value`s arrive **decoded** (delimiters stripped, doubled
delimiter collapsed).

Module-level helpers used outside the lexer: `mask_comment_entries(source)`
(blanks IDENTIFICATION comment-entry text preserving length/line breaks for
COPY/REPLACE scanners) and `declares_decimal_point_comma(source,
fixed_format=False)`.

Before tokenizing, comments inside `EXEC SQL` are blanked the precompiler's way
(`lucille.cobol._sql_comments.blank_sql_comments`): an apostrophe or `END-EXEC`
in a `--` or `/* */` comment is comment text with columns unchanged; an
`END-EXEC` inside a comment still ends the block when no later one does.

## TokenType enum

`TokenType(IntEnum)` — <!-- okf:gen tokentype-count -->220<!-- /okf:gen --> members (`COMMENT_ENTRY` is last); `IntEnum` makes hot-path membership and hash lookups cheap.

| Group | Examples |
|-------|----------|
| Literals | `STRING_LITERAL`, `NUMERIC_LITERAL`, `FIGURATIVE_CONSTANT`, `LEVEL_NUMBER` |
| Identifiers | `IDENTIFIER` |
| Division keywords | `IDENTIFICATION_DIVISION`, `ENVIRONMENT_DIVISION`, `DATA_DIVISION`, `PROCEDURE_DIVISION` (`check_division_header` requires a word boundary after `DIVISION` — not alphanumeric, `-`, or `_` — so `DATA DIVISION-FLAG` stays `IDENTIFIER`) |
| Paragraph / section | `PROGRAM_ID`, `AUTHOR`, `CONFIGURATION_SECTION`, `FILE_SECTION`, `WORKING_STORAGE_SECTION`, `LOCAL_STORAGE_SECTION`, `LINKAGE_SECTION`, … |
| File description / control | `FD`, `SD`, `ASSIGN_TO`, `ORGANIZATION`, `ACCESS`, `RECORD`, `KEY`, `ALTERNATE`, `DUPLICATES`, … |
| Statement verbs | `MOVE`, `PERFORM`, `CALL`, `IF`, `EVALUATE`, `COMPUTE`, `ADD`, `SUBTRACT`, … |
| Operators & punctuation | `EQUAL`, `LESS`, `GREATER`, `PLUS`, `MINUS`, `MULTIPLY_OP`, `DIVIDE_OP`, `AND`, `OR`, `NOT`, `PERIOD`, `COMMA`, `SEMICOLON`, `COLON`, `LEFT_PAREN`, `RIGHT_PAREN` |
| Embedded EXEC | `EXEC`, `SQL`, `CICS`, `END_EXEC` (no fused `EXEC_*` tokens; EXEC parsers read the word after `EXEC`) |
| EXEC-only characters | `BANG`, `PIPE`, `NOT_SIGN`, `SQL_NAME_CHAR` (`#`/`@`), `STRAY_CHAR`; kept inside `EXEC ... END-EXEC`, handled/dropped with warning outside |
| Layout / other | `NEWLINE`, `EOF`, `COMMENT`, `COMMENT_ENTRY`, `CURRENCY` |

## Fixed-format layout & line splitting

Fixed-format columns: `1–6` sequence (ignored), `7` indicator (` ` code,
`*`/`/` comment, `-` continuation), `8–11` Area A, `12–72` Area B, `73–80`
identification (ignored). `normalize_fixed_format`
([preprocessing.md](preprocessing.md)) handles column extraction and
continuations before tokenization.

`is_line_start_quote` (detecting whether an unterminated string continues a
preceding `VALUE` clause) checks only `" \t"` before the quote — never
`str.strip()`/`isspace()`, which accept `\v`/`\f`/NBSP. Pinned by
`tests/regression/test_normalize_line_number_preservation.py::TestLexerLineStartQuoteWhitespaceParity`.

**Line splitting (`lucille.core.lines`):** `split_source_lines(text,
keepends=False) -> list[str]` splits on `\n` / `\r\n` / `\r` only (otherwise
`str.splitlines()`-shaped: no trailing empty line, `[]` for `""`).
`CobolLexer.__init__` (`self.lines`), fixed-format placeholder walks,
`_code_text`, `mask_comment_entries`, and `_tokenize_source` all use it — never
`str.splitlines()`, which splits on `\f`/NEL/U+2028 and shifts line numbers.

## Literal round trip (`_literals.py`)

`src/lucille/cobol/_literals.py` (zero internal imports) is the single place
literal text is re-emitted and decoded:

| Symbol | Role |
|--------|------|
| `quote_literal(value)` | Decoded content -> `"..."`, doubling embedded `"` |
| `unquote_literal(text)` | Inverse: strips delimiters and collapses doubled delimiters (`"A""B"` -> `A"B`); matches a single literal (never spans across concatenated literals) |
| `typed_literal_content(text)` | Decodes typed literal (`X` -> Latin-1 bytes as code points, `NX` -> UTF-16BE, `UX` -> UTF-8, `Z` adds NUL, `N`/`G`/`U` content; undecodable hex returns digits); `None` if untyped |
| `is_quoted_literal(text)` | True iff *text* is a single quoted or typed literal (never spans across multiple literals, fixing 3-part mixed `&` concatenation) |
| `QUOTED_LITERAL_RE` | Quoted literal inside operand/condition text, typed prefix included only when not preceded by a word char (so `WS-X"..."` keeps `X`) |

Consumers reading re-emitted literals (`layout/fields.py`,
`analysis/constraints.py`, `analysis/const_fold.py`) must use `unquote_literal`,
not strip delimiters. Pinned by
`tests/cobol/regression/test_doubled_quote_literal_values.py`.

**Typed literals:** `raw_value` holds the prefixed source (`X"4142"`); `value`
is the undecoded inner text (`4142`). Re-emitters (MOVE/DISPLAY,
`data_clauses.literal_source()`) use `raw_value` so hex literals don't become
plain text. Level-88 `values` keep the prefixed spelling (`values == ['X"41"']`).

## DECIMAL-POINT IS COMMA

`declares_decimal_point_comma(source, fixed_format)` scans `_code_text()`
(comments and literals blanked) up front, setting
`CobolLexer.decimal_point_is_comma` and `_decimal_char` (`","` or `"."`). In
`read_number_from_text`:

* `,` between digits is the decimal point: `2,75` -> one `NUMERIC_LITERAL` with
  canonical `value="2.75"` and `raw_value="2,75"`.
* `.` is not a decimal point (`1.5` -> `1` `PERIOD` `5`).
* Leading-decimal `,5` is recognized only after space/tab or at line start
  (`A,5` keeps `,` as separator; `MOVE A, B` is always a separator).

Scoped to the whole compilation unit; `CobolParser` copies
`decimal_point_is_comma` (reset per `parse()`) and passes it to `PictureClause`
([ast-models.md](ast-models.md)). Pinned by
`tests/cobol/regression/test_decimal_point_is_comma.py`.

## Errors & warnings

`LexerError` extends `ParseError` (`src/lucille/cobol/_errors.py`). The only
remaining hard lexer error is an unterminated literal on the fixed-format path;
stray characters never fail a file.

`CobolLexer.warnings: list[str]` resets at the start of every `tokenize()` call
(`tests/cobol/unit/test_call_edge_cases.py::TestPB5LexerWarningsReset`).
`CobolParser.parse()` forwards warnings into `ParseResult.warnings` prefixed
`"Lexer warning: "`. `tokenize_cobol()` and CLI `tokenize` discard warnings;
only `_tokenize_source()` returns them as its third tuple element.

Warning producers:

* **Unterminated string literal (free-form):** closed at EOL instead of raising
  `LexerError` (so lone quotes in free-form comments don't break parses),
  emitting `"Unterminated string literal at line N, column C: closed at end of
  line instead of a matching quote"` (`TestH7UnterminatedStringWarns`).
* **Typed-literal hex validation:** `read_prefixed_literal_from_text` warns on
  odd-length or non-hex `X'..'`/`NX'..'` literals; `G'..'`/`N'..'` are not
  validated (`TestM7TypedLiteralHexValidation`).
* **Stray characters:** see [Post-tokenization passes](#post-tokenization-passes).

## Vocabulary & `KEYWORDS`

**`src/lucille/cobol/_vocabulary.py`** (layer-1 leaf) is the single source of
COBOL word lists: `FIGURATIVE_CANONICAL`, `FIGURATIVE_CONSTANTS` (13 words, no
`ALL`), `FIGURATIVE_CONSTANTS_WITH_ALL`, `ZERO_WORDS`, `SPACE_WORDS`,
`HIGH_VALUE_WORDS`, `LOW_VALUE_WORDS`, `QUOTE_WORDS`, `NULL_WORDS`,
`SIGN_CONDITION_WORDS`. `CobolLexer.FIGURATIVE_CONSTANTS` is a mutable copy of
`FIGURATIVE_CONSTANTS_WITH_ALL` (`read_word_from_text` checks `self.`).
`NULL`/`NULLS` lex as `FIGURATIVE_CONSTANT` (pointers);
`analysis/move_type_checker.py`, `analysis/constraints.py`, and
`layout/values.py` keep matching `NULL`/`NULLS` handling
(`tests/cobol/regression/test_null_pointer_value_clause.py`).

**`CobolLexer.KEYWORDS`** (186 entries) follows two strict rules:

* **No keyword without a consumer:** unconsumed keywords steal valid data/paragraph
  names into `ANONYMOUS-N` or empty paragraphs. `FILE-STATUS`,
  `RECORD-DELIMITER`, `READ-ONLY`, `END-SET`, `OTHERWISE`, `EOF`, `END-OF-FILE`
  stay `IDENTIFIER` (`tests/cobol/regression/test_dead_keyword_removal.py`).
* **No multi-word keys:** `read_word_from_text` looks up single words only, so
  spaced keys (`"KEY IS"`, `"WITH LOCK"`, `"NO REWIND"`, `"NO ADVANCING"`) can
  never match; parsers match phrases word by word.

**Dialect keyword adjustment:** `CobolLexer.__init__` resolves
`get_dialect(dialect)` and builds `self._keywords` via `_build_keywords()`. For
default `DialectType.IBM_ENTERPRISE` (`extra_reserved_words` and
`unreserved_words` both empty), `self._keywords` aliases `CobolLexer.KEYWORDS`
with zero copy and zero behavior change. Other dialects remove
`unreserved_words` (e.g. `ANSI_COBOL` unreserves `SERVICE`, `EJECT`, `SKIP1`-`SKIP3`)
and map `extra_reserved_words` to `TokenType` members (e.g. `GNU_COBOL` maps
`BINARY-CHAR`/`SHORT`/`LONG`/`DOUBLE` to `COMP`, `COMP-X` to `COMP_5`).
`read_word_from_text` consults `self._keywords`. See [dialects.md](dialects.md).

## Inline comments & tokenize pipeline

**Free-form `*>` inline comments:** `tokenize_program_text` delegates string
literals to `_handle_string_literal` (`_should_start_string_continuation`) and
non-word characters to `_handle_symbol_or_stray` (which checks `char == "*" and
text[pos+1] == ">"` before single-char dispatch via
`_handle_single_char_or_decimal`, leaving `"A *> B"` and `**` intact), emitting
the rest of the line as `COMMENT` (skipped by `skip_whitespace()`). Fixed-format
line handling in `handle_cobol_line_format` delegates multi-line string state to
`_next_line_is_continuation`, `_try_start_value_multiline_string`,
`_try_start_leading_quote_string`, `_try_late_continuation_quote`, and
`_handle_open_multiline_string`, while `_continue_multiline_string` splits line
scanning and unclosed-continuation recovery into `_scan_multiline_string_line`
and `_close_missing_continuation_string`. Pinned by
`tests/cobol/regression/test_inline_comment_stripping.py`.

**`_tokenize_source()` pipeline:** `tokenize_cobol()` and CLI `tokenize` route
fixed-format text through `normalize_fixed_format` + `free_form=True` (detected
by `preprocess.source_format.detect_fixed_format`), matching `parse_cobol()` on
every non-`COMMENT` token (`test_open_findings_m6_regression.py`).
`_fixed_format_comment_tokens()` (delegating per-line text extraction and
placeholder pairing to `_fixed_format_comment_text` and
`_fallback_fixed_format_comments`) and `_merge_comment_tokens()` re-emit
stripped comment lines at their original line numbers.

* **Normalization warnings:** prepended to `_tokenize_source`'s third tuple
  element ahead of `lexer.get_warnings()`; unterminated-literal retry uses
  `preprocess.source_format.normalize_with_recovery`.
* **`preprocess_fixed`:** guard is `if not free_form or preprocess_fixed:`
  (explicit `True` wins; explicit `False` skips normalization;
  `test_tagged_sequence_area_detection.py`).
* **`debug_lines`:** passes `debug_lines_as_comments=False` to both
  `normalize_fixed_format` and `_fixed_format_comment_tokens` so `D`/`d` lines
  lex as code.
* **Indicator parity:** `_fixed_format_comment_tokens` must recognize every
  indicator `normalize_fixed_format` blanks (`*`, `/`, `D`/`d`, and `V`/`v`
  under `version_tag_lines_as_comments`) to keep 1:1 line alignment
  (`TestVersionTagCommentTokenPreservation`).

## Digit-led names & comment-entries

**Digit-led hyphenated names:** Words like `43E00-PROD`, `22310-01-TRAITE`,
`25COUNT` lex as `IDENTIFIER`. `tokenize_program_text`'s digit branch skips any
E-exponent shape, then scans further hyphen-joined segments for any letter (ORed
with the one-hop check for `25COUNT`). Plain scientific literals (`5E10`,
`1.5E10`) stay numeric (`TestDigitLedHyphenatedProcedureNames`). Accepted
trade-off: space-free `COMPUTE X = 5E10-Y.` lexes `5E10-Y` as one `IDENTIFIER`.

**IDENTIFICATION DIVISION comment-entries:** `AUTHOR.`, `INSTALLATION.`,
`DATE-WRITTEN.`, `DATE-COMPILED.`, `SECURITY.`, `REMARKS.` take verbatim free
text. On the free-form path, `_comment_entry_starts(source, lines)` (backed by
`_CommentEntryScanner`, skipped unless a multiline regex finds a comment-entry
name at line start) maps each line to its comment-entry offset, and
`_comment_entry_line_tokens()` emits one `COMMENT_ENTRY` token. A unit omitting
`IDENTIFICATION DIVISION` uses `PROGRAM-ID`/`FUNCTION-ID`/`CLASS-ID`/`METHOD-ID`
to establish Area A (`_UNIT_ID_RE`). Area A entries claim following Area B lines
up to the next Area A line or an Area B `COPY`/`EJECT`/`SKIP1-3`/`TITLE
<literal>` (`_COMMENT_ENTRY_END_RE`; bare `TITLE` prose stays in the entry).
Deeper-indented entries claim their own line, or continue past an empty period
up to the closing period (`_continues_loose_entry`). `CobolParser` warns via
`_warn_data_without_data_division` if a comment-entry contains DATA DIVISION
text when the unit has none (`test_comment_entry_verbatim.py`).

## Declared currency symbols

`declared_currency_signs(source)` collects `CURRENCY SIGN IS ... [WITH PICTURE
SYMBOL '...']` (excluding digits, spaces, and reserved PICTURE letters `A B C D E
G N P R S U V X Z`), exposing `lexer.currency_signs` (`{"#": "EUR"}`, copied to
`parser.currency_signs`) and keeping non-letter symbols in
`self._currency_symbols`. In `tokenize_program_text`, declared non-letter
symbols that would otherwise be stray emit `CURRENCY`; letter symbols stay in
the PICTURE word and are matched case-sensitively by
`DataItemClauseParser._picture_clause`. Operator-shaped symbols (`<`, `>`, `=`)
are handled in `_post_tokenize` (below). Pinned by
`tests/cobol/regression/test_currency_sign_picture_symbol.py`.

## Post-tokenization passes

`tokenize()` finishes with `CobolLexer._post_tokenize()`, rewriting `self.tokens`
in place through these passes:

1. **`_merge_exec_name_chars()`:** Inside `EXEC ... END-EXEC`, glues abutting
   same-line `SQL_NAME_CHAR` (`#`/`@`) and `CURRENCY` (`$`) tokens to adjacent
   words into one `IDENTIFIER` (`SELECT ACCT#`, `X$Y`; `test_sql_name_chars.py`).
2. **`_merge_numeric_procedure_names()`:** Outside EXEC, joins abutting
   hyphen-glued digit runs (`1000-0`, `0100-0200`) into one `IDENTIFIER` when
   bounded by `.`, `,`, `;`, or EOL (`1000-0.5` and SQL `10-5` untouched;
   space-free `10-1` is the same accepted trade-off;
   `test_all_digit_procedure_names.py`).
3. **`_merge_concatenated_literals()`:** `&` is skipped as a separator; when
   two consecutive `STRING_LITERAL`s (with optional `NEWLINE`/`COMMENT` tokens
   between them) are separated in source by whitespace + one `&` + whitespace
   (`_ampersand_joins`, reading up to `_code_end()` and cols 8–72 in fixed
   format, so `*>` comments between parts are allowed and `&` inside comments is
   ignored), merges them keeping the first location. Joins same-kind literals
   (plain or same `X`/`N`/`NX`/`G`/`U`, never `Z`/`B`) and mixed
   alphanumeric+`X` (`_mixed_alphanumeric`: `value` holds Latin-1 hex bytes,
   `raw_value` joins parts with ` & `). Fast path: skips when no line has `&`
   (`test_literal_concatenation.py`).
4. **`_merge_template_placeholders()`:** Outside EXEC (and outside `PIC`),
   merges abutting runs matching `_TEMPLATE_NAME_RE` (`(9999-)MOD-DTTX0F`,
   `:PFX:-CODE`, `WS-(SFX)`) into one `IDENTIFIER`. `_template_name_span` peels
   enclosing condition parens fewest-first, and `_is_reserved_word` (instance
   method checking dialect-specific `self._keywords`) peels abutting leading
   reserved words (`NOT(`, `AND(`, `OR(`, `UNTIL(`). Leaves `PIC -(5)9`,
   `TAB(I)`, `B(1:2)`, `A-(4)` untouched (`test_copybook_template_placeholders.py`).
5. **`_drop_stray_chars()`:** Outside EXEC (delegating `#`/`@` handling to
   `_handle_sql_name_char` and summary warnings to `_emit_stray_char_warnings`):
   * Declared currency `#`/`@` inside a PICTURE string -> `CURRENCY`.
   * `#`/`@` abutting a word (even if declared currency, e.g. `WS-#N`) -> glued
     into one `IDENTIFIER` with warning `Non-standard character '#' read as part
     of a data name (...)`; unglued declared currency outside PIC -> `CURRENCY`.
   * Any other `BANG`/`PIPE`/`NOT_SIGN`/`SQL_NAME_CHAR`/`STRAY_CHAR` -> dropped
     with one warning per distinct character (first 10 lines).
   Pinned by `tests/cobol/regression/test_stray_characters_never_fail_the_file.py`
   and `tests/cobol/regression/test_stray_sql_chars.py`.
6. **`_retype_operator_currency_symbols()`:** Retypes declared `<`/`>`/`=`
   (`LESS`/`GREATER`/`ASSIGN`) to `CURRENCY` only inside a PICTURE string
   (`PIC <(3),<<<.99`), keeping operators in conditions intact.
7. **`_retype_legacy_verb_data_names()`:** Retypes legacy verbs (`CHAIN`,
   `NOTE`, `EXHIBIT`, `EXAMINE`, `TRANSFORM`) and verb-shaped data names (e.g.
   `COMMIT`) to `IDENTIFIER` when declared directly after a level number at an
   entry start outside PROCEDURE DIVISION. Scoped per program unit: the stream
   splits at `IDENTIFICATION DIVISION` or a headerless `PROGRAM-ID`/`FUNCTION-ID`
   (`_unit_starts`) and runs `_retype_declared_in(begin, end)` per unit. Names
   declared in a `GLOBAL` record (01/77 coded `GLOBAL` or an `FD`/`SD` coded
   `GLOBAL` tracked by `_GlobalRecords`, cleared at next FD/SD/section) stay
   data names in contained programs (`_declared_in` returns GLOBAL names; units
   close at two-IDENTIFIER `END PROGRAM` via `_ends_in`, ignoring literals like
   `DISPLAY 'END' 'PROGRAM'`); siblings and non-GLOBAL names stay isolated.

## See also

* [index.md](index.md) — layer order; module-level imports
  (`tests/cobol/contracts/test_local_imports.py`)
* [preprocessing.md](preprocessing.md) — upstream fixed-format normalization
* [parser.md](parser.md) — consumes `list[Token]` via `TokenStream`
* [ast-models.md](ast-models.md) — `PictureClause` (currency symbols, `DECIMAL-POINT IS COMMA`)
* [history](history/lexer.md) — archived dated notes
