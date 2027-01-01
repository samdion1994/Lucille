---
type: Module
title: Preprocessing — Copybook Expansion & Source Maps
description: expand_copybooks, parse_cobol_with_expansion, CopyStatementLexer, EXEC SQL INCLUDE, Panvalet/Librarian includes, REPLACING, LRU cache & size limits, content validation, encoding/EBCDIC framing, COPY splice, width fitting, source map, and comment restoration.
tags: [preprocessing, copybook, expansion, replacing, source-map, encoding]
timestamp: 2026-12-19T00:00:00Z
---

# Copybook Expansion & Source Maps

Covers `src/lucille/cobol/preprocess/copybook_expander.py`,
`src/lucille/cobol/preprocess/copy_statement_parser.py`,
`src/lucille/cobol/preprocess/models.py`, and
`src/lucille/cobol/preprocess/_system_copybooks.py`.

## Contents

* [Public API and models](#public-api-and-models)
* [Member sub-pipeline order](#member-sub-pipeline-order)
* [COPY statement scanner and system copybooks](#copy-statement-scanner-and-system-copybooks)
* [REPLACING](#replacing)
* [Size limits, caching, and content validation](#size-limits-caching-and-content-validation)
* [Encoding detection and EBCDIC framing](#encoding-detection-and-ebcdic-framing)
* [The COPY splice and width fitting](#the-copy-splice-and-width-fitting)
* [Source map and comment preservation](#source-map-and-comment-preservation)
* [Conditional compilation during expansion](#conditional-compilation-during-expansion)
* [See also](#see-also)

## Public API and models

```python
from lucille.cobol import (
    expand_copybooks,
    parse_cobol_with_expansion,
    clear_file_cache,
    set_file_cache_size,
    get_file_cache_stats,
    CopybookExpansion,
    CopybookSearchPath,
    CopyStatement,
    ExpansionStatistics,
)
from lucille.cobol.preprocess.copy_statement_parser import (
    CopyStatementLexer,
    extract_copy_statements,
)
from lucille.cobol.preprocess.copybook_expander import detect_encoding
from lucille.cobol.parser import warn_dropped_debug_lines
```

```python
expand_copybooks(source_code, copybook_paths, max_nesting_depth=100,
    preserve_source_locations=False, validate_content=True, validate_levels=False,
    process_conditionals=False, defined_symbols=None, max_file_size=10 MiB,
    max_total_size=100 MiB, path_resolver=None, encoding=None,
    encoding_errors="replace", source_file="<main>", preserve_comments=False,
    debug_lines=False) -> CopybookExpansion
parse_cobol_with_expansion(source_code, filename, copybook_paths,
    max_nesting_depth=100, process_conditionals=True, defined_symbols=None,
    **parser_kwargs) -> ParseResult
```

* `CopybookExpansion`: `expanded_source`, `included_copybooks`,
  `max_depth_reached`, `source_location_map` (`{expanded line: (file, line)}`,
  populated only when `preserve_source_locations=True`), `statistics`
  (`ExpansionStatistics`: `parse_time_ms`, `file_count`, `total_lines`,
  `peak_memory_bytes`, `warnings`, `total_bytes_processed`),
  `dropped_debug_lines`, `replaced_names`, `conditional_warnings`.
* `preprocess/models.py` also defines `ExpansionContext` (per-expansion stack,
  byte budget, content/origin cache, `debug_lines`, `skip_missing`),
  `ReplacingClause`, `SuppressClause`, and `SourceLocationMap`.
* Recursive expansion in `_expand_source_recursive` delegates each step to
  `_normalize_for_copy_scan`, `_resolve_or_skip`, `_member_cache_key`,
  `_cached_member` / `_expand_member` (`_read_member`, `_validate_member`,
  `_replacing_chain`), and `_splice_member`, sharing `_ExpandOptions`.
* `parse_cobol_with_expansion` copies `expansion.statistics.warnings` onto
  `ParseResult.warnings`, exposes `ParseResult.expansion_source_map` and
  `ParseResult.expansion_copybooks` (all opened members, including
  transitive-only ones that own no line in the map), and maps strip-pass COPY
  warnings via `_locate_strip_pass_warning`.

## Member sub-pipeline order

Immediately after reading a member, `strip_sequence_area` and
`remove_comment_lines` strip cols 1-6 and 73-80 and blank comment lines
**before** `REPLACING`, conditional compilation, and validation: a
length-changing `REPLACING` on raw 80-column lines would shift col 72, and
`>>IF` behind numeric sequence digits would be missed
(`tests/cobol/regression/test_copybook_sequence_area_before_replacing.py`).
`apply_replacing_clauses` and `validate_copybook_content` take
`indicator_position` (`6` raw, `0` after `strip_sequence_area`, `None`
free-form); `_expand_source_recursive(already_stripped=True)` avoids double
stripping.

**Short change-tag lines** (`< 7` chars, e.g. `P2P`, `M1005`): in fixed-format
files `strip_sequence_area` blanks every sub-7-char line (all sequence area,
preventing tags like `AT`/`IF`/`TO` from entering col 7+ as code); in non-fixed
files it blanks a sub-7-char line only if it is one blank-free token not ending
in `.` and not in `_cobol_reserved_words()` (lazily imported from
`CobolLexer.KEYWORDS`). Pinned by
`tests/cobol/regression/test_expansion_width_and_tags.py` and
`tests/cobol/regression/test_diff_scan_findings.py`.

## COPY statement scanner and system copybooks

`CopyStatementLexer` (`copy_statement_parser.py`) is a linear hand-written
scanner (no backtracking monolithic regex); operand reading delegates to
`_read_colon_pseudo_text`, `_read_string_operand`, and
`_read_identifier_operand`, while statement scanning delegates to
`_has_word_left_boundary`, `_match_copy_or_include`,
`_parse_sql_include_statement`, and `_parse_copy_clauses`:

* **Candidate prefilter**: jumps via `_SCAN_CANDIDATE_RE` (quotes, `*>`,
  word-bounded `COPY`, plus `INCLUDE` when `sql_include=True`;
  `tests/cobol/unit/copybook_expansion/test_replace.py::TestCopyScannerLinear`,
  `tests/cobol/regression/test_copy_scan_prefilter.py`). Word boundaries on
  both sides (`GOODCOPY.` is ignored). `_skip_to_candidate` first searches
  the cheap `_CANDIDATE_FIRST_CHAR_RE` (every character a candidate can
  start with, `Ii` included for the SQL variant) and only tries the full
  candidate pattern at a hit, so its lookbehind/lookahead checks run at
  candidate positions rather than at every character.
* **Comments and literals**: `_skip_separators` skips `*>` comments to EOL
  inside `COPY` statements (`tests/cobol/regression/test_copy_inline_comment_in_statement.py`).
  Literals end at EOL (continuations merged first; `_open_literal_quote` tracks
  open quotes). Scans `lexer.mask_comment_entries(source)` (`_comment_entry_starts`)
  so `AUTHOR. JOHN O'BRIEN.` cannot flip quote parity or hide a `COPY`
  (`tests/cobol/regression/test_comment_entry_copy_replace_scan.py`).
* **Panvalet / Librarian and `active_only`**: also recognizes Panvalet
  `++INCLUDE member` and Librarian `-INC member` when first word on a line
  (CRLF-safe). `extract_copy_statements(active_only=True, defined_symbols=...)`
  omits `COPY` inside inactive `>>IF`/`>>EVALUATE` branches.
* **Diagnostics**: missing period or unterminated `==pseudo-text==` warns via
  `lexer.warnings` -> `ExpansionStatistics.warnings`, with original line
  numbers via `CopyStatementLexer(line_origins=...)` (`_report_line`;
  `tests/cobol/regression/test_copy_diagnostic_line_numbers.py`).
* **`EXEC SQL INCLUDE member END-EXEC [.]`**: enabled by `sql_include=True`
  (`_exec_sql_start` walks back over whitespace in linear time) as
  `CopyStatement(sql_include=True)`. Unresolved members stay as written; any
  outside `models.PRECOMPILER_MEMBERS` (`SQLCA`/`SQLDA`) warn in
  `statistics.warnings` and CLI stderr (`_hint_unexpanded_sql_includes`;
  `tests/cobol/regression/test_missing_sql_include_warns.py`).
* **`skip_missing_copybooks=True`**: leaves unfound `COPY` statements as
  written with a warning instead of raising `CopybookNotFoundError`. Default
  `False`; enabled by MCP workspace, `scan`, `parse_files_with_copybooks`, and
  CLI `_do_parse` (unless `--strict-copybooks`).
* **Bundled IBM CICS & MQ stand-ins** (`preprocess/_system_copybooks.py`):
  `system_copybooks/` ships `DFHAID.cpy`, `DFHBMSCA.cpy`, `CMQV.cpy`,
  `CMQODV.cpy`, `CMQMDV.cpy`, `CMQGMOV.cpy`, `CMQPMOV.cpy`, `CMQTML.cpy` (with
  IBM's named level-10 groups `MQGMO`, `MQMD`, `MQOD`, `MQPMO`, `MQTM`).
  `with_system_copybooks(paths)` appends this directory last (leaving empty
  paths empty). Real project folders always outrank `_BUNDLED_COPYBOOK_ROOT`,
  including under `LUCILLE_COPYBOOK_ORDER=nearest` (`PathResolver._nearness`)
  and case-variant fallback (`_search_filesystem` probes real folders first
  with `diagnose=False`).

## REPLACING

`apply_replacing_clauses` (`copy_statement_parser.py`) scans a member in one
pass across `\n`-joined lines (compiling clauses into `_CompiledReplacing` via
`_compile_replacing_clauses`, computing protected spans via `_build_text_spans`
/ `_in_spans`, and applying matches via `_select_replacing_match` and
`_copy_unchanged_text`):

* **Nested inheritance**: a `COPY`'s `REPLACING` applies to its member AND all
  members nested under it (`_expand_source_recursive(inherited_replacing=...)`,
  innermost first via `_replace_member_text`; inner + inherited warns per IBM's
  one-REPLACING-per-chain rule before cache lookup, and both apply).
  `_protected_statements` / `_replace_around` shields a nested `COPY`'s
  `REPLACING` phrase (`_replacing_keyword_at`; member/library names still take
  clauses) and whole `EXEC SQL INCLUDE` statements (DCLGENs take no REPLACING).
  Cache keys include inherited clauses in written order.
* **Name tracking**: `record_replaced_names` pairs 1:1 original vs post-REPLACING
  words into `ExpansionContext.replaced_names` ->
  `ParseResult.expansion_replaced_names` (`:P:-AMT` -> `["CURR-AMT"]`); skipped
  when word counts differ.
* **Operands**: `_read_replacing_operand` reads pseudo-text (`==...==`, single
  `=` allowed inside; `:ABC:` delimiters stripped), quoted literals
  (`keep_literal_quotes=True` for `REPLACING`, stripped for `COPY 'MEM'`), and
  qualified/subscripted words (`OF`/`IN` inside `REPLACING` is qualification,
  not library; `tests/cobol/regression/test_copy_replacing_identifier_operand.py`,
  `tests/cobol/regression/test_copy_replacing_literal_operand.py`).
* **Matching & priority**: `_PSEUDO_TEXT_WORD_RE` + `_build_clause_pattern`
  with `_SEPARATOR_GAP` treats spaces, `,`/`;` before whitespace, and `\n`
  equivalently (`_pseudo_text_words`), and treats `(`/`)` as optional-space
  words. All clauses compile into one left-to-right alternation (longest first,
  each word replaced at most once). A `LEADING`/`TRAILING` match settles its
  whole word in written clause order (known gap: whole-word clauses still beat
  partial ones by length).
* **Boundaries, context, prefixes, origins**: hyphen-aware boundaries with `_`
  as word char and decimal-point binding (`(?<![0-9]\.)` / `(?!\.[0-9])`).
  Comment lines and string literals (unless search text contains a quote) are
  protected. Literal prefixes (`X`/`N`/`G`/`Z`/`B`/`U`/`NX`/`UX`/`BX`) bind
  into the literal span (`_split_literal_segments`); literal words match
  case-sensitively. `line_origins=` tracks original lines across multi-line
  `BY` expansions and feeds nested recursion as `initial_origins`.

Pinned by `tests/cobol/regression/test_open_findings_m13_regression.py` and
`tests/cobol/unit/copybook_expansion/`.

## Size limits, caching, and content validation

* **Size limits**: `context.total_bytes` checks `max_total_size`
  (`TotalExpansionSizeExceededError`) on both cache misses (raw member + any
  positive `REPLACING` growth) and `context.content_cache` hits (keyed by path
  + `REPLACING` clauses + active conditional symbols).
* **File and expanded-member caches**: `_cached_read_file` / `_store_cached_file`
  key entries on the file stamp and preprocessors' fingerprint, never cache
  reads during a failed hook, and guard `_FILE_CONTENT_CACHE`,
  `_FILE_CONTENT_CACHE_MAX`, and hit/miss/eviction counters with
  `_FILE_CONTENT_CACHE_LOCK`. Inside `cached_copybook_lookups()` / a worker's
  kept lookup scope, `_shared_member` also reuses fully expanded members across
  programs. Its key includes replacements, symbols, format and validation
  settings, resolver configuration, and the member stamp; transitive member
  stamps invalidate changed results. Warnings, replacement names, source origins,
  included paths, nesting depth, and byte-budget charges are replayed on hits.
  The scan-scoped LRU is bounded to 512 entries / 32 MiB; without an active
  lookup scope, this cross-program cache is bypassed.
* **Caller-supplied resolver**: `expand_copybooks(path_resolver=...)` uses the
  resolver's warm caches and `search_config` limits as-is
  (`tests/cobol/unit/test_path_resolver_gaps.py::TestPD1CallerSuppliedPathResolver`).
* **Program source reads**: `read_program_source` reuses decoded text inside a
  scan/batch `_fs_memo` scope, keyed by path, encoding/errors, file stamp, and
  preprocessor fingerprint. Lossy-decode warnings are replayed on hits, and a
  preprocessor failure is never cached.
* **Content validation** (`validate_copybook_content(content, ..., raw_content=None, indicator_position=6)`):
  raises `CopybookSyntaxError` only for binary content (>50% non-blank chars
  matching `_CONTROL_BYTE_RE` NUL/C0 excluding tab/LF/CR/FF); fewer warn
  (`_control_byte_lines`, first 10 lines;
  `tests/cobol/regression/test_copybook_control_bytes_and_banners.py`). Missing
  periods are checked per multi-line entry (`_unterminated_data_entries`,
  `_DATA_ENTRY_START_RE` / `_DATA_DEF_RE` sharing `_ENTRY_HEAD`, stopping at
  next entry / `EXEC` / `_NON_ENTRY_LINE_RE` / EOF; decimal PICs like
  `PIC 9(5).99` require a trailing period). Comment-only members warn "contains
  only comments". Quote balance discounts continuations at `indicator_position`.

## Encoding detection and EBCDIC framing

Policy lives in `lucille.core.source_io` (see [../../core/modules.md](../../core/modules.md)).
`detect_encoding(path)` reads the first 64 KiB and delegates to
`lucille.core.source_io.detect_encoding(bytes)` (BOM -> strict UTF-8 ->
ASCII-vs-EBCDIC plausibility `_score_plausibility` -> `cp1252` / `latin-1`
`_single_byte_codec`, with whole-file fallback if a byte past 64 KiB fails).
`convert_to_utf8`, `read_file_with_encoding`, and `read_program_source` wrap
`source_io` (translating `lucille.core.source_io.SourceDecodeError` to
`EncodingError`, enforcing `_check_errors_policy` `"replace"`/`"strict"`,
running preprocessors even for explicit encodings, and normalizing CRLF/CR to
LF). CLI `_read_source`, `batch`, `scan`, `CodebaseGraphBuilder`, and MCP
workspace all read programs via `read_program_source`.

* **EBCDIC NL & unseparated FB-80 records**: for EBCDIC codecs
  (`source_io.is_ebcdic_codec` / `_is_ebcdic_codec`), `source_io.decode_bytes`
  runs `_normalize_record_separators` (`\r\x85` / `\x85` -> `\n`) and
  `_frame_unseparated_records` (splits separator-free EBCDIC text longer than
  80 and divisible by 80 into 80-column records; other lengths warn;
  `tests/cobol/regression/test_ebcdic_fixed_records.py`).

## The COPY splice and width fitting

* **Splice**: strips one trailing `\n` from the member; starts at `head_start`
  when `head_has_text` is False (so `COPY`'s indentation never shifts a
  member's `01` out of Area A;
  `tests/cobol/regression/test_copy_splice_keeps_member_columns.py`). Trailing
  program text after the `COPY`'s period (`tail_has_text`) moves onto its own
  line credited to the parent line (known limit: `COPY A. COPY B.` on one line
  credits `B`'s first line to the parent).
* **Re-pad & width fitting** (`_fit_fixed_format_width`): each expanded line is
  6-space re-padded; lines exceeding `_CODE_AREA_WIDTH` (72) are fitted in
  order: (1) squeeze interior multi-blank runs outside literals right-to-left
  (`_blank_runs_outside_literals`, preserves line count); (2) continue an open
  literal at col 72 via `_split_open_literal` onto `      -    '...` (shifts
  left 1 col if col 72 splits a `''` escape); (3) wrap at
  `_rightmost_safe_blank` onto an Area-B line (anchored past first non-blank,
  guarded against no-progress loops); (4) leave unbreakable giant tokens so the
  parse's col-72 warning reports them.

## Source map and comment preservation

With `preserve_source_locations=True`, `LineOrigin` (`(file, 1-based line)`) is
tracked through every line-moving step:

| Step | How the map survives it |
|---|---|
| `remove_comment_lines`, `strip_sequence_area` | Line-preserving by construction |
| `normalize_continuation_lines` | `line_origins` out-parameter records starting line |
| `apply_replacing_clauses` | `line_origins` passed to recursion as `initial_origins` |
| COPY splice | `origins[:start] + copybook_origins + origins[end+1:]`; `tail_has_text` line credited to parent |
| `_fit_fixed_format_width` wrap | Pieces inherit origin; merged continuation pieces map via `_wrapped_origins` |

`ExpansionContext.content_origins` and `content_dependencies` cache source origins
and transitive COPY paths alongside content (`cache_put`/`cache_get_origins` /
`cache_get_dependencies`, evicted together); `_fit_origins` clamps defensively.
`analysis.lint.apply_source_map` stamps `origin_file`/`origin_line`.

`preserve_comments=True` (`expand --keep-comments`) runs `_restore_comment_lines`
after substitution: replaces only lines that are blank in the expansion AND
were comment lines in their origin file (re-read via `_origin_sources` /
`_cached_read_file` and split with `split_source_lines`, so CR-only/CRLF files
map cleanly and `COPY` inside comments stays comment text). Pinned by
`tests/cobol/regression/test_expansion_source_map_and_comments.py` and
`tests/cobol/unit/cli/test_expand_source_map_cli.py`.

## Conditional compilation during expansion

* `parse_cobol_with_expansion(process_conditionals=True)` is default (also used
  by `parse_files_with_copybooks` and CLI `--copybook-path`), so `COPY` inside
  a false `>>IF` branch is never resolved; `expand_copybooks` defaults to
  `False` (`expand` enables it only with `--define`).
* **`>>DEFINE` reaches nested members**: `preprocess_conditional_compilation(..., define_log=[...])`
  records `(line, symbols)` after each `>>DEFINE`; `_expand_source_recursive`
  looks up the `COPY`'s origin line (`_symbols_at_line`) and includes those
  symbols in the cache key. A `>>DEFINE` inside a member does not leak back to
  the parent.
* **Warnings**: `CopybookExpansion.conditional_warnings` (via
  `ExpansionContext.conditional_warnings`) -> `ParseResult.expansion_conditional_warnings`
  holds program + path-prefixed member directive warnings so CLI `_do_parse`
  prints them (de-duplicated) when `--define` is given
  (`tests/cobol/regression/test_define_warnings_with_copybooks_issue_492.py`).

## See also

* [../preprocessing.md](../preprocessing.md) — pipeline overview and routing
* [path-resolution.md](path-resolution.md) — `PathResolver`, lookup cache, and errors
* [normalization.md](normalization.md) — fixed-format normalization and detection
* [directives.md](directives.md) — conditional compilation and `REPLACE`
