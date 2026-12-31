---
type: Module
title: Preprocessing — Fixed-Format Normalization & Detection
description: Line-count invariant, split_source_lines, column helpers (_source_text/columns.py), normalize_fixed_format (comments, debug/version tags, continuations, >>SOURCE FORMAT, column-72 overflow), and fixed-format detection for programs and copybooks.
tags: [preprocessing, fixed-format, normalization, detection, columns]
timestamp: 2026-12-19T00:00:00Z
---

# Fixed-Format Normalization & Detection

Covers `src/lucille/cobol/_source_text/normalize.py` (alias
`preprocess/_normalize.py`), `src/lucille/cobol/_source_text/source_format.py`
(alias `preprocess/source_format.py`), `src/lucille/cobol/_source_text/columns.py`,
`src/lucille/cobol/_source_directive.py`, and `lucille.core.lines`.

## Contents

* [Line-count invariant and record boundaries](#line-count-invariant-and-record-boundaries)
* [Column helpers](#column-helpers)
* [Fixed-format normalization](#fixed-format-normalization)
* [Fixed-format detection](#fixed-format-detection)
* [See also](#see-also)

## Line-count invariant and record boundaries

Every pass emits exactly one output line per input record, so
`output.count("\n")` equals the input line count, and an expansion has
`len(source) - len(COPY lines) + len(member lines)` lines. Locations reported
against processed text are therefore true file locations:

* `normalize_fixed_format` emits an empty placeholder for every dropped record
  (blank/short, comment, debug, version-tag) and one placeholder per absorbed
  continuation record *after* the flushed logical line, so a logical line keeps
  its first record's number. Whether a logical line was started is tracked
  explicitly (`has_line`), not inferred from non-empty text (a full-width blank
  code area left by `remove_comment_lines` still produces its line).
* `preprocess_conditional_compilation` blanks directive lines and skipped
  blocks in place (enforcing `>>DEFINE ... OVERRIDE`; see
  [directives.md](directives.md#conditional-compilation)).
* The COPY splice strips exactly one trailing newline from the expanded member
  before counting its lines.
* Only width-fitting wraps and a COPY splice's trailing-text tail line may add
  lines; the source map accounts for both (see [copybook-expansion.md](copybook-expansion.md)).

Pinned by `tests/cobol/regression/test_normalize_line_number_preservation.py`.

**A line is a record, nothing else.** `split_source_lines(text, keepends=False)`
(`lucille.core.lines`) splits on `\n` / `\r\n` / `\r` only. `str.splitlines()`
also breaks on FF, VT, NEL (U+0085), U+2028/2029, and `\x1c`-`\x1e`, which
would shift every later line number on a `*\x0c` page eject or cp1252/latin-1
byte. Every preprocessing, lexing, and parsing splitter uses
`split_source_lines` (member passes in `copy_statement_parser.py` use
`_records()` so `"\n".join` round-trips, and `_eol_positions` uses it too). Do
not reintroduce `splitlines()` or `split("\n")` on source text.

## Column helpers

`src/lucille/cobol/_source_text/columns.py` is the single definition of
fixed-format margins (`DEFAULT_SEQ_COL_END`, `INDICATOR_COL`, `TEXT_START_COL`,
`TEXT_END_COL`, `IDENTIFICATION_END_COL`) and indicator sets
(`COMMENT_INDICATORS` (`*` `/`), `DEBUG_INDICATORS` (`D` `d`),
`VERSION_TAG_INDICATORS` (`V` `v`), `ALL_COMMENT_INDICATORS`), all re-exported
by `_source_text/normalize.py` and `lucille.cobol.preprocess`.

Helper functions (none raises on a short line): `sequence_area` (cols 1-6),
`indicator` (col 7, `""` on short lines), `code_area` (8-72),
`indicator_and_code_area` (7-72), `without_identification_area` (cut after 72),
`blank_sequence_area`, `has_plain_sequence_area` (cols 1-6 blank or numeric),
`is_fixed_comment_line` (`*` `/`), `is_fixed_debug_line` (`D` `d`), and
`is_fixed_continuation_line` (`-`).

`lucille.cobol.api` re-exports all except `blank_sequence_area` for `lu mock`.
`columns.py` imports nothing so `lu mock`'s `--hook` startup loads only
`_source_text` and `_source_text.columns` (`tests/mock/unit/test_suffixes.py`).
JCL's column-72 continuation is a different rule; JCL slicing does not use
these helpers.

## Fixed-format normalization

```python
from lucille.cobol import normalize_fixed_format
from lucille.cobol.preprocess.source_format import (
    detect_fixed_format, normalize_with_recovery, debug_line_numbers, free_format_flags,
)
from lucille.cobol._source_directive import source_format_directive
```

```python
def normalize_fixed_format(
    lines: Iterable[str] | str,   # str is split with split_source_lines
    *,
    merge_continued_literals: bool = True,
    debug_lines_as_comments: bool = True,
    version_tag_lines_as_comments: bool = True,
    warnings: list[str] | None = None,
) -> str: ...
```

Implemented by `_FixedFormatNormalizer` (one method per line kind plus
`_overflow_warning`); in the same module (`_source_text/normalize.py`),
`strip_compiler_directives` uses `_DirectiveStripper` and
`validate_copybook_content` delegates to `_check_control_bytes` and
`_check_unbalanced_quotes`. Each line is tab-expanded (`expand_source_tabs`:
`str.expandtabs(8)`) **before** column slicing; a tab-indented line whose code
would overflow column 72 shifts to Area B (column 12) when it fits (e.g.
CardDemo `CUSTREC.cpy`); `copy_statement_parser._expand_tabs` matches this.
Columns 8-72 are kept, comment lines dropped, continuation lines (`-`) merged,
and one output line emitted per input record.

### Comment, debug, version-tag, and unknown-indicator lines

Consumers of `ALL_COMMENT_INDICATORS` and subsets: `normalize_fixed_format`,
`copy_statement_parser.is_comment_line`, `source_format.detect_fixed_format`,
and `lexer._fixed_format_comment_tokens` (deferred import).

* `*` / `/` lines are always comments.
* `D` / `d` lines are comments when `debug_lines_as_comments=True` (default);
  pass `False` to compile them.
* `V` / `v` lines are comments when `version_tag_lines_as_comments=True`
  (default): shop change-control version tags (`V97`, `TFEC`) in column 7
  (`tests/cobol/regression/test_version_tag_line_handling.py`).
* Any other column-7 character outside `_CODE_INDICATORS` is still read as code
  (preserving parse compatibility), and `warnings` gets one diagnostic per
  distinct character naming its first line plus up to five more
  (`_unknown_indicator_warnings`, e.g. NIST CCVS85 `A`/`B`/`C` markers;
  `tests/cobol/regression/test_unknown_indicator_column_warning.py`).

### Micro Focus free-format `*` comments

`normalize.blank_free_form_star_comments` blanks lines with `*` in column 1
(not `*>`) in place when `CobolParser._preprocess_source` lexes a file as free
form without fixed-format normalization. One warning names the first line and
counts the rest (prevents comment prose from corrupting DATA DIVISION parsing;
`tests/cobol/regression/test_free_format_star_comments.py`).

### Debugging lines and `WITH DEBUGGING MODE`

IBM compiles `D` lines under `SOURCE-COMPUTER ... WITH DEBUGGING MODE`; by
default Lucille drops them and warns. The `debug_lines` switch is threaded
through `parse_cobol`, `CobolParser`, `_tokenize_source`, `ScanOptions`,
`parse_files`, `parse_files_with_copybooks`, `expand_copybooks`,
`parse_cobol_with_expansion`, `ProgramLayoutIndex.from_file`,
`ProgramFixtureGenerator.analyze_from_file` (not `generate*_from_file`,
which is `lu mock`'s contract), `CodebaseGraphBuilder`, CLI
`--debug-lines`/`--no-debug-lines`, and `lucille.toml` `project.debug_lines`.
`normalize_with_recovery(..., debug_lines_as_comments=...)` forwards it to both
normalization attempts.

* With `debug_lines=False`, `CobolParser._normalize_fixed_source` records
  `source_format.debug_line_numbers()` (skipping `>>SOURCE FREE` regions) and
  warns via `parser.dropped_debug_lines_warning()` if `source_computer` has
  `debugging_mode`.
* With `debug_lines=True`, `D` lines compile unconditionally (like GnuCOBOL
  `-fdebugging-line`) and `_fixed_format_comment_tokens` stops emitting them as
  `COMMENT` tokens.
* During expansion, `remove_comment_lines(..., keep_debug_lines=)` preserves
  `D` lines (restoring `D` in col 7 after re-pad) when
  `ExpansionContext.debug_lines` is True, while `_scan_copy_statements` blanks
  column-7 `D`/`d` on its scan copy so multi-line `COPY` statements on debug
  lines expand cleanly without dropping `D` from other debug lines; otherwise
  they are recorded in `CopybookExpansion.dropped_debug_lines` (only when
  `DEBUGGING` appears) and surfaced via
  `lucille.cobol.parser.warn_dropped_debug_lines()`. (`_source_text/normalize.py`
  also houses `option_card_defines` and `_ConditionParser`; see
  [directives.md](directives.md).)

### Continuation lines and unterminated literals

A continuation record (`-` in col 7) attaches its first non-blank character
directly to the continued line's last non-blank character **with no intervening
space** (`tests/cobol/regression/test_continued_literal_normalization.py`):

* **Open alphanumeric literal**: drop the continuation's leading quote and
  append directly (`pending_literal`). Trailing blanks of the open literal are
  preserved, and short records are padded to column 72 (`_literal_pad()`;
  expander's `normalize_continuation_lines` uses `tail_width` identically).
* **Other tokens** (numeric literal or split word): `strip()` and append with
  no space.
* **Intervening comment/blank records**: `_FixedFormatNormalizer.continuation_follows`
  (cached lookahead) defers placeholders when a `-` record follows so comments
  between continued pieces do not flush the logical line early.
* **Quote in col 72 + `''` continuation**: `closing_quote_at_72` re-opens the
  literal and keeps one doubled quote (`'AB''CD'`). `*>` inline comments are
  skipped during quote-state scanning.
* **Unterminated literals**: `merge_continued_literals=True` (default) raises
  `ValueError` if a literal is open at EOF; `merge_continued_literals=False` is
  the non-raising fallback. `source_format.normalize_with_recovery` packages
  the retry; in non-`FAIL_FAST` modes `CobolParser._normalize_fixed_source`
  records the error and retries with `merge_continued_literals=False`.

### `>>SOURCE FORMAT` inside fixed-format files

`normalize_fixed_format` recognizes `>>SOURCE [FORMAT] [IS] {FREE|FIXED}`
(`_source_directive.py`: `source_format_directive`, `free_format_flags`) in
cols 7-72 of a fixed record or anywhere on a free line. `free_format_flags`
accepts `initial_free: bool = False` so callers such as `lint_fixer` and
`rename` can also track `>>SOURCE FORMAT FIXED` switches inside files starting
in free format. The directive becomes
blank; free-format lines pass through whole (no continuation merge, no col-72
warnings) until `>>SOURCE FIXED`. Copybook expansion honors `free_format_flags`
so `remove_comment_lines` / `strip_sequence_area` keep free lines whole and
re-padding skips them; conditional compilation passes
`keep_source_format_directives=True` during expansion so the directive survives
to the final parse. Not handled: free-format literal continuation, or
`>>SOURCE FIXED` inside a file detected as free-form during initial normalization.

### Column-72 overflow warning

For a non-comment record longer than 72 columns whose cols 1-6 are *not* a
numeric sequence number (`dropped = line[72:].rstrip()`,
`content_len = len(line.rstrip())`):

* **Rule 1 (mid-token)**: warns when cols 72 and 73 are both non-blank, unless
  `dropped == "."`, or `dropped` is numeric-id-stamp text
  (`_is_numeric_id_stamp_text`: digits/blanks with at least one digit) and
  either `content_len == 80` or the file has at least
  `MIN_ID_STAMP_EVIDENCE_LINES` (3) stamp lines
  (`_has_identification_stamp_convention`) with `content_len <= 80`.
* **Rule 2 (word boundary)**: otherwise warns when `content_len > 80`.

Every gate is intentionally narrow because `lu mock` (`check_normalize_warnings`)
refuses on any `ParseResult.warnings` entry. Overflow warnings surface in
`ParseResult.warnings`, `_tokenize_source`, and `lu cobol preprocess` stderr
(never errors). Pinned by
`tests/cobol/regression/test_normalize_column_overflow_warning.py` and
`tests/cobol/regression/test_fixed_format_word_boundary_overflow.py`.

## Fixed-format detection

### Copybook members (`detect_member_fixed_format`)

`source_format.detect_member_fixed_format(text, *, default=True)` (used by
`copybook_expander._looks_fixed_format` and `layout.copybook._wrap_fragment`)
scores every non-blank line (`member_format_votes`):

* **Fixed vote**: valid col-7 indicator regardless of cols 1-6 (IBM ignores
  cols 1-6: change tags `TAGA01`, `CR 12`, banners).
* **Free vote**: `*>` before col 7; level number with data name in cols 1-7
  (`01 REC.`) or level ending at col 6 with data name at col 8
  (`_FREE_FORM_LEVEL_AT_COL6_RE`, excluding `_NOT_DATA_NAMES` like `EJECT`,
  `SKIPn`, `TITLE`, `COPY`, `FD`); line shorter than 7; or non-indicator in
  col 7.
* **Non-voting**: a line holding only a 6-char sequence tag that opens another
  line with a valid indicator (`_sequence_tags`).
* **Short-circuits**: a level number in cols 1-6 decides free-form unless any
  line is fixed-only (col-7 comment or numeric sequence area). Under a
  free-format parent (`default=False`) with no fixed-only line, a single
  free-only line (`_is_free_only_line`: `*>` before col 7 or word crossing from
  cols 1-6 into col 7, e.g. `PERFORM UNTIL`) decides free-form
  (`tests/cobol/regression/test_copybook_in_free_format_program.py`).
* **Ties & overrides**: ties go to `default` (parent program's format; lint's
  column mapping passes it too). A member with `>>SOURCE` defers to
  `detect_fixed_format`. `expand_copybooks(source_format="fixed")` (from
  `preprocess_fixed=True` / `--source-format fixed`) forces fixed; a member
  read as free under a fixed program adds a warning to `statistics.warnings`.
  Standalone fixed fragments have cols 1-6 blanked inside `_wrap_fragment`.

### Programs (`detect_fixed_format`)

`source_format.detect_fixed_format(source)` (alias
`lucille.cobol.parser._detect_fixed_format`) samples the first 10 non-blank
lines against a 60% threshold:

* **Rule 0 (opening directive)**: first non-blank line is
  `>>SOURCE [FORMAT] [IS] FREE` starting in cols 1-6 -> free-form (from col 7+
  the per-line flags already handle it). Only the opening line decides.
* **Rule 1 (strict)**: cols 1-6 blank or all digits, OR a numbered blank line
  (`_is_numbered_blank_line`, e.g. `000300` alone;
  `tests/cobol/regression/test_numbered_blank_copybook_lines.py`), OR a col-7
  `*`/`/` comment regardless of cols 1-6 (`_is_column7_comment`, excluding
  `*>` banners; `tests/cobol/regression/test_copybook_control_bytes_and_banners.py`).
* **Tabs** (`_as_fixed_reader_sees` / `expand_source_tabs`): a tab in cols 1-7
  lands at col 9+, so `000100<TAB>IDENTIFICATION DIVISION.` is fixed. A line
  whose first tab sits inside cols 1-6 (`<TAB>01 WS-A`, `01<TAB>WS-A`) votes
  for neither format (still counted in sample), preventing tab-indented
  free-form programs from flipping to fixed (`copybook_expander._looks_program_fixed`
  passes unexpanded text; `tests/cobol/regression/test_tab_after_sequence_numbers_issue_551.py`).
* **Rule 2 (change tags in cols 1-6)**: unbroken tag token
  (`_sequence_area_is_fixed_like`, `_CHANGE_TAG_RE`) counts only with an
  anchor: an Area-A division header (`IDENTIFICATION DIVISION`, `PROGRAM-ID`,
  ...) at a word boundary within `_HEADER_SCAN_LIMIT` = 100 code lines
  (comment/short lines do not consume budget), or for copybooks
  `_has_tagged_line_anchor()` (col-7 comment or `_TAGGED_DATA_ENTRY_RE`).
  Pinned by `tests/cobol/regression/test_tagged_sequence_area_detection.py` and
  `tests/cobol/regression/test_tagged_copybook_comment_hash.py`.

## See also

* [../preprocessing.md](../preprocessing.md) — pipeline overview and routing
* [directives.md](directives.md) — `PROCESS`/`CBL`, conditional compilation, `REPLACE`
* [copybook-expansion.md](copybook-expansion.md) — COPY expansion, REPLACING, source maps
* [../lexer.md](../lexer.md) — consumes `normalize_fixed_format` output
