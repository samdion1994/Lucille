---
type: Module
title: DATA DIVISION parser
description: DATA DIVISION parsing in src/lucille/cobol/parsers/divisions/data*.py -- section scanning (FILE, WORKING-STORAGE, LOCAL-STORAGE, LINKAGE, REPORT, SCREEN/COMMUNICATION skips), FD/SD/RD entries, REPORT SECTION groups, data-item clauses (PICTURE, VALUE, USAGE, OCCURS, SIGN, SYNC), level-88/66 special entries, and DATA DIVISION EXEC SQL.
tags: [parser, division, data-division, picture, value, usage, occurs, report-section, level-88]
timestamp: 2026-12-23T00:00:00Z
---

# DATA DIVISION parser

`DataDivisionParser` (`src/lucille/cobol/parsers/divisions/data.py`) and its four
collaborator modules parse the DATA DIVISION sections, level-number hierarchy,
file/report descriptions, data-item clauses, and level-88/66 entries. For the
other divisions and shared division-loop rules (warnings, missing-period header
recovery, container locations, OO unit markers, keyword line breaks), see
[divisions.md](divisions.md).

## Contents

- [Files](#files)
- [Sections](#sections)
- [FD / SD entries](#fd--sd-entries)
- [REPORT SECTION](#report-section)
- [Data-item clauses (`data_clauses.py`)](#data-item-clauses-data_clausespy)
- [Level-88 and level-66 (`data_special_entries.py`)](#level-88-and-level-66-data_special_entriespy)
- [EXEC SQL and delegating wrappers](#exec-sql-and-delegating-wrappers)
- [See also](#see-also)

## Files

| File | Role |
|------|------|
| `data.py` | Section scan (`_parse_section` / `_SectionState`; `_section_boundary`, `_take_section_entry` dispatching FD/SD to `_take_file_description`, RD to `_take_report_description`, EXEC SQL to `_parse_exec_sql_in_data`, level entries to `_take_level_entry`), SCREEN/COMMUNICATION skipping (`_skip_section` + `_ScreenSkipState`), level-number hierarchy (level-78 constants stay top-level without nesting under preceding items or closing an enclosing 01 group, like level-66 RENAMES), AST node. `_build_data_hierarchy` ends with `propagate_group_usage_and_sign()`: a group's USAGE / SIGN is pushed onto subordinates with none of their own (IBM rule; explicitness is `CobolDataItem.usage_explicit`, set by `set_usage()`). |
| `data_clauses.py` | `DataItemClauseParser` — data-item entries and PICTURE / VALUE / USAGE / OCCURS / SIGN / SYNC / REPORT clauses (`_collect_report_positions`, `_parse_report_sum_clause`). |
| `data_file_description.py` | `FileDescriptionClauseParser` — FD / SD clause capture (`_structure_fd_clauses` via `_structure_block` / `_structure_record` / `_structure_record_varying` / `_structure_label` / `_structure_simple_clause`). |
| `data_report_description.py` | `ReportDescriptionClauseParser` — REPORT SECTION `RD` clause capture (`_dispatch_rd_clause` -> `_parse_code_clause` / `_parse_controls_clause` / `_parse_page_clause` / `_parse_page_subclause`). |
| `data_special_entries.py` | `SpecialEntryParser` — level-88 condition names (`parse_condition_name_item` via `_advance_to_value_clause` and `_collect_condition_values`, literal kinds in `ConditionNameItem.value_kinds`; `_parse_when_set_to_false` via `_peek_signed_literal`, recording `false_value_kind` metadata), level-66 RENAMES (`66 X` without `RENAMES`, or cut off by EOF, is skipped with error `"level-66 entry 'X' requires RENAMES; the entry is skipped"` via `_error()` on host; `66 .` reports `"level-66 entry requires a data-name"`, #108), data-division EXEC SQL blocks. |

## Sections

- `DataDivisionParser` parses `FILE`, `WORKING-STORAGE`, `LOCAL-STORAGE`,
  `LINKAGE`, and `REPORT` as real sections. `SCREEN SECTION` and
  `COMMUNICATION SECTION` grammars are not modeled, but their headers are
  section boundaries (`_SECTION_BREAK_HEADERS` / `_UNSUPPORTED_SECTION_HEADERS`
  in `parse_division` and `_parse_section`), preventing a preceding section from
  absorbing them as nested data items (e.g. `COLUMN 5` becoming a `CobolDataItem`
  named `COLUMN`). `_skip_section()` consumes the header (`NAME [SECTION] [.]`),
  discards the body up to `_at_skip_section_boundary`, registers an empty
  `CobolSection` (`SCREEN` / `COMMUNICATION`) plus `has_screen` /
  `has_communication` metadata, and warns naming the section. Tradeoff: a bare
  `01` or CD record directly after such a section without its own header is
  discarded with the warning.
- **SCREEN SECTION references** (#501): while discarding a SCREEN body,
  `_ScreenSkipState.process_token` tracks each named entry (`01 MAIN-SCREEN.`,
  identifier right after an entry-opening level number not in
  `_SCREEN_CLAUSE_WORDS`) into section metadata `screen_items` (`name` / `level`
  / `line` / `column`), and each identifier operand of `USING` / `FROM` / `TO`
  (with `OF`/`IN` qualifiers and subscripts) or `_SCREEN_VALUE_CLAUSES` (`LINE`
  / `COLUMN` / `COL` / `*-COLOR` / `SIZE` / `CONTROL`) into `screen_references`
  (`clause` / `text` / `line` / `column`); literals are ignored. Consumed by
  unused-variables and xref ([../analysis/data-use.md](../analysis/data-use.md)).
- **`REPORT` / `SCREEN` / `COMMUNICATION` as clause words.** An FD's `REPORT IS
  report-name.` is captured (`REPORT`/`REPORTS` in `_FD_CLAUSE_STARTS`,
  `fd_clauses["report_names"]`), and FILE SECTION metadata `report_files` maps
  `{REPORT-NAME (upper): fd-name}` for `analysis._files.report_to_file_map`
  (#499). `parse_division` routes to `_parse_section("REPORT")` / `_skip_section`
  only when the next token is literally `SECTION` (`_next_is_section_keyword`),
  so a bare clause word cannot discard following source. Pinned by
  `tests/cobol/regression/test_screen_report_communication_sections.py`.
- **Stray division words & unit boundaries.** `DATA` lexes with its own token
  type; `_parse_section` ends on a `DIVISION_KEYWORDS` word only at a real header
  (`at_division_boundary`), otherwise warns (`"Unexpected word 'DATA' at line N
  in WORKING-STORAGE SECTION skipped"`) and skips it (#164). As a safety net,
  top-level unknown-token skipping warns about any dropped data entry (`"Data
  entry '01 A' at line N is not inside a section and was skipped"`). Item
  scanners and the section loop also stop at `_at_unit_boundary` (`PROGRAM-ID`,
  `FUNCTION-ID`, `END PROGRAM|FUNCTION`) so a data-only program never swallows
  the next unit. Pinned by `tests/cobol/unit/test_data_division_stray_words.py`.

## FD / SD entries

- Under an `FD` / `SD` header, every level-01 item is tagged with `fd_file_name`,
  `fd_clauses` (`FileDescriptionClauseParser` dict: `record`, `recording_mode`,
  `label_records`, `data_records`, ...) when present, and `fd_record_type`
  (`"FD"` or `"SD"`), which `ProgramLayoutIndex`
  ([../generators/program-layout.md](../generators/program-layout.md)) uses to
  treat SORT/MERGE work files as non-mockable. Pinned by
  `tests/unit/test_program_layout_index.py::TestFdRecordTypeMetadata`.
- **Second `RECORD` word.** `RECORD` starts both `RECORD CONTAINS / VARYING` and
  the second word of `LABEL RECORD(S)` / `DATA RECORD(S)`. `parse_fd_clauses`
  treats it as that second word only while the LABEL/DATA clause has captured
  nothing yet; any later `RECORD` opens its own clause (`LABEL RECORDS ARE
  STANDARD RECORD CONTAINS 30` keeps the length, #401). Pinned by
  `tests/cobol/regression/test_fd_record_after_label_data.py`.
- **Default BLOCK unit.** An FD's `block_contains.unit` defaults to
  `"CHARACTERS"` when neither `CHARACTERS` nor `RECORDS` is written (META-C24).
- **Record-start guard (`_level_starts_record`).** Only level `01`/`1` followed
  by a data-name (or `FILLER`) not in `_FD_CLAUSE_STARTS` (e.g.
  `REPORT`/`REPORTS`) ends FD clauses and starts a record, so `RECORD CONTAINS
  80 REPORT IS RPT` or `BLOCK CONTAINS 1 REPORT` is not misread as a record.

## REPORT SECTION

Parsed cleanly and warning-free (`data.py` + `data_report_description.py` +
`data_clauses.py`):

- Inside `_parse_section("REPORT")`, `RD report-name` calls
  `ReportDescriptionClauseParser.parse_rd_clauses` for `CODE`, `CONTROL(S) [ARE]
  {FINAL | name ...}`, `PAGE [LIMIT] n [LINES]`, `HEADING n`, `FIRST DETAIL n`,
  `LAST DETAIL n`, `FOOTING n`, `GLOBAL` into `{"code", "controls",
  "page_limit", "heading", "first_detail", "last_detail", "footing",
  "is_global", "raw"}`. Each subsequent 01-level report group gets
  `metadata["rd_clauses"]` and `metadata["rd_report_name"]`. `parse_rd_clauses`
  stops at `_level_starts_group` so a missing RD period cannot swallow the first
  group.
- Report groups are `CobolDataItem` trees parsed via
  `DataItemClauseParser.parse_data_item(..., report_group=True)`. An entry whose
  level is followed by a clause word (`01 TYPE IS PAGE HEADING.`) becomes
  `ANONYMOUS-<level>-<line>`. Report clauses (`TYPE`, `LINE [NUMBER]`, `NEXT
  GROUP`, `COLUMN|COL [NUMBER]`, `SOURCE`, `SUM ... [UPON ...] [RESET [ON] ...]`,
  `GROUP [INDICATE]`, `PRESENT WHEN cond`) land in `metadata["report_clauses"]`
  (`type`, `line`, `next_group`, `column`, `source`, `sum` list of `{operands,
  upon?, reset_on?}`, `group_indicate`, `present_when`); PICTURE / VALUE /
  JUSTIFIED / BLANK WHEN ZERO / USAGE take the normal branches.
- Report clause words live in `_PICTURE_TERMINATOR_KEYWORDS` (so `PIC ZZ9 SOURCE
  WS-X` stops the picture) and force the fast path back to the pure-Python loop
  (`_parse_report_clause`).
- `NEXT` is position-shaped only before `PAGE` (`_report_position`), so `LINE
  PLUS 1 NEXT GROUP NEXT PAGE` never folds `NEXT GROUP` into `LINE`; COBOL-85
  `LINE integer ON NEXT PAGE` stores `"5 ON NEXT PAGE"`.
- `_report_operands` stops at a `LEVEL_NUMBER` only outside parentheses and not
  after `_REPORT_OPERATOR_WORDS` (preventing `SUM WS-AMT (1)` or `PRESENT WHEN
  WS-I > 1` from opening phantom items). String literals are re-quoted, and SUM
  operands are grouped (`_group_report_operands`: `WS-AMT OF WS-GRP ( 3 )` is
  one entry). Pinned by `tests/cobol/unit/test_report_section.py`,
  `tests/cobol/regression/test_oo_report_xml_operand_drops.py`, and
  `tests/cobol/samples/report_writer.cbl`.

## Data-item clauses (`data_clauses.py`)

**`LEVEL_NUMBER`-as-literal gotcha (`data.py`):** the lexer types every 1-2 digit
integer as `TokenType.LEVEL_NUMBER` regardless of context. `_parse_value_clause`,
the level-88 collector, and OCCURS handlers all accept `LEVEL_NUMBER` alongside
`NUMERIC_LITERAL`. `_parse_value_clause` also consumes optional `IS` and leading
`MINUS`/`PLUS` (`VALUE IS -5`). Pinned by
`tests/cobol/regression/test_numeric_value_clause.py`.

**Multi-line clauses:** every clause reader peeking after a keyword skips
NEWLINEs first (`_skip_newlines`): `REDEFINES`, OCCURS sub-clauses
(`TIMES`/`DEPENDING`/`KEY`/`INDEXED`), `BLANK WHEN ZERO` (META-C2), `EXTERNAL
AS literal` (META-C15), level-88 `VALUE ALL literal` (META-C14), `SYNCHRONIZED
[IS] LEFT|RIGHT`, `JUSTIFIED [IS] RIGHT` (META-C11), and `SIGN [IS]
LEADING|TRAILING [SEPARATE]`. Pinned by
`tests/unit/test_data_division_branches.py::TestRedefinesClause` and
`tests/cobol/regression/test_line_break_metamorphic_findings.py`.

**Clause dispatch:** `parse_data_item` reads level and name (`_parse_entry_name`),
tries the fast path, then loops `_parse_clauses` until `.`, a level number, or
`_entry_ends_before` (header / EXEC SQL), dispatching through `_CLAUSE_HANDLERS`
(priority-built by `_clause_table`), then `_CLAUSE_TYPE_HANDLERS` (`COMP-n` /
`DISPLAY` / `DISPLAY-1`), else `_clause_unknown` (`"Unparsed token ... in data
item"` warning). Conditional handlers (`OBJECT` without `REFERENCE`,
`SIGNED`/`UNSIGNED` after non-`BINARY-*`, report words outside REPORT SECTION)
delegate back to `_clause_unknown`.

**PICTURE (`parse_picture_clause`):**
- Uses `_PictureScan` with `_picture_ends_before` (gap rule, terminating period,
  `_PICTURE_TERMINATOR_KEYWORDS`, COMP types) and `_collect_picture_token`
  (pattern tokens, edit symbols, interior `.`, parens, `,`, `;`; NEWLINE ->
  `_picture_line_break`).
- Collects `DIVIDE_OP` / `MULTIPLY_OP` (`/` and `*`), never `DIVIDE` / `MULTIPLY`
  statement tokens (prevents `PIC 99/99/99` or `PIC $***,**9.99` truncating and
  spawning phantom items, M16).
- Stops at `_PICTURE_TERMINATOR_KEYWORDS` (report words, `VOLATILE`,
  `BYTE-LENGTH`, `DYNAMIC`, `OBJECT`, `NATIONAL`, `UTF-8`, ...), at a same-line
  word after a space gap (`_follows_gap`, so `PIC X(3) FOO` warns instead of
  becoming `X(3)FOO`), and at a line break outside parentheses
  (`_picture_line_break`, META-C3).
- **Trailing comma/period rule:** `,` or `.` is a separator only when followed by
  whitespace; abutting the terminating `.` or `,` makes it the picture's last
  char (`PIC 9,9,9,.` -> `9,9,9,`, `PIC 999..` -> `999.`, via
  `_comma_ends_picture` / `_period_is_picture_decimal` / `_abuts`, ORACLE-C1).
  Pinned by `tests/cobol/regression/test_oracle_layout_c1_c2.py`.
- **Missing terminating period:** across a line break, a `LEVEL_NUMBER` with a
  digit other than `0`/`9` (catches anonymous `05 REDEFINES ...`) or followed by
  an `IDENTIFIER` stops the clause with a `host.add_warning` instead of merging
  the next item into the picture (common when column 73+ strips a period). Pinned
  by `tests/cobol/regression/test_picture_clause_missing_terminator.py`.
- **Currency signs & sizing:** `_picture_clause` passes the pattern's currency
  symbols and `host.currency_signs` (including non-default `CURRENCY SIGN IS
  'USD ' WITH PICTURE SYMBOL '$'` and case-sensitive letter symbols like `F`,
  #491) to `PictureClause` so byte length widens accurately. `N`/`N(n)` counts
  one position per `N`; `U` (`_PIC_UTF8_RE`) counts one byte per symbol (see
  [../ast-models.md](../ast-models.md)).

**VALUE & `VALUE ALL`:**
- `parse_value_clause` special-cases `ALL` (which lexes as
  `FIGURATIVE_CONSTANT`) before the plain branch: `VALUE ALL '='` -> `'ALL "="'`,
  `VALUE ALL ZEROS` -> `'ALL ZEROS'` (bare trailing `ALL` -> `"ALL"`), so
  downstream `MOVE <value> TO <item>` splices round-trip. Pinned by
  `tests/cobol/regression/test_value_all_clause.py`.
- Both branches render `STRING_LITERAL` via `data_clauses.literal_source()`:
  `raw_value` for typed literals (`X"4142"`, `Z"..."`, `N"..."`), else
  `_literals.quote_literal(value)` (see [statements.md](statements.md)).

**USAGE:**
- `parse_usage_clause` warns `Unsupported USAGE 'X' ...` for an identifier
  outside `_storage.KNOWN_USAGES` (#524, still stored), consumes
  `SIGNED`/`UNSIGNED` after `BINARY-CHAR|SHORT|LONG|DOUBLE` (also in
  `_COMP_KEYWORDS` for bare form; fast path hands bare `SIGNED`/`UNSIGNED` back
  to the pure-Python loop).
- A vendor-usage-shaped word (`COMP-X`, `COMP-6`, `BINARY-C-LONG`,
  `FLOAT-DECIMAL-16`, `PROGRAM-POINTER`; `_USAGE_SHAPED_RE`) in clause position
  with no prior USAGE is captured as the usage with the unsupported-USAGE warning
  instead of dropped (ORACLE-C3).
- `USAGE` and `IS` are optional: bare `INDEX` and `_BARE_USAGE_WORDS`
  (`NATIONAL` / `DISPLAY-1` / `UTF-8`, with or without `IS`) set the usage.
  `GROUP-USAGE [IS] NATIONAL | UTF-8` sets `CobolDataItem.group_usage`
  (propagated by `propagate_group_usage_and_sign`). `[USAGE] [IS] OBJECT
  REFERENCE [[FACTORY OF] class]` handled by `_at_object_reference` /
  `_parse_object_reference`.

**OCCURS (`_parse_occurs_clause`):**
- Reads counts (`_read_occurs_minimum`, `_read_occurs_maximum` for `TO max` /
  `TO UNBOUNDED`), optional `TIMES`, `_read_occurs_depending_on`, and interleaved
  `{ASCENDING|DESCENDING} KEY [IS] k1 ...` / `INDEXED BY ...` in one loop
  (`_parse_occurs_phrases`, stopping at `_OCCURS_PHRASE_WORDS` so `INDEXED BY IX
  ASCENDING KEY K` keeps the key, #542; skips COMMA/SEMICOLON token types,
  META-C23; qualified KEY keeps bare name).
- **Count guard (`_peek_count_token`):** `NUMERIC_LITERAL` or same-line
  `LEVEL_NUMBER` is always the count; a `LEVEL_NUMBER` after a line break counts
  only when followed (past `,`/`;`) by `TIMES`/`TO`/`DEPENDING`/`KEY`/`INDEXED`/
  `PIC`, `_COUNT_FOLLOW_CLAUSES` (`VALUE`, `USAGE`, COMP words, `SYNC`,
  `JUSTIFIED`, `BLANK`, `SIGN`, `STEP`), `.`, or EOF (META-C1, META-C16).
  Prevents a count-less `OCCURS` from swallowing the next item's level number.
- `DEPENDING ON CNT OF CTL [IN ...]`: `_consume_qualifiers` fills
  `OccursClause.depending_on_qualifiers`; `depending_on` keeps the bare name.
- Supports `OCCURS UNBOUNDED DEPENDING ON` (`min_times=1`, `max_times=None`,
  `is_unbounded=True`) and `OCCURS n TO UNBOUNDED [TIMES] DEPENDING ON` (#402).

**Other clauses:** `[IS] EXTERNAL` / `[IS] GLOBAL` (peek-ahead `_clause_is`),
`SYNCHRONIZED [IS] LEFT|RIGHT`, `JUSTIFIED [IS] RIGHT`, `SIGN [IS]
LEADING|TRAILING [SEPARATE]`, `VOLATILE`, `BYTE-LENGTH n`, `DYNAMIC LENGTH
[LIMIT [IS] n]` (`_consume_integer`), `BASED` (`metadata["based"]`). Pinned by
`tests/cobol/regression/test_parser_completeness.py`.

## Level-88 and level-66 (`data_special_entries.py`)

- Level-88 values are stored **undelimited** (`item.add_value(t.value)`), with
  literal kinds recorded in `ConditionNameItem.value_kinds`. `VALUE ALL 'X'`
  stores one value `'ALL "X"'` (`ALL SPACES` for a figurative; expanded with
  width by `expand_condition_values`, see [../generators/layout.md](../generators/layout.md)).
  Pinned by `tests/cobol/regression/test_level88_value_all.py`.
- Semicolons separate values like commas (`VALUES 'A', 'B'; 'C'`). Pinned by
  `tests/cobol/regression/test_level_88_semicolon_separator.py`.
- `THRU` / `THROUGH` marks its end `THROUGH:<end>` for literals, signed numerics,
  and figurative constants other than `ALL` (#468; pinned by
  `tests/cobol/unit/test_if_parser_comprehensive.py` and
  `tests/cobol/unit/generators/data/layout/`).
- `WHEN [SET] [TO] FALSE [IS]` + (signed) literal/figurative populates
  `ConditionNameItem.false_value` (`_parse_when_set_to_false`). Pinned by
  `tests/cobol/regression/test_level88_false_and_initialize_phrases.py`.
- Unparsed tokens before `VALUE` (#36; `,`/`;` pass silently) or after the value
  list (#37) warn and skip to entry end (`_skip_to_entry_end`: `.`, EOF,
  `data_entry_ending_header`, or a line-start next entry).
- **Value vs next entry (`_opens_next_entry`):** a line-start `LEVEL_NUMBER`
  followed by anything other than `THRU`/`THROUGH`/`WHEN`/`FALSE` ends a
  period-less 88 list so it cannot swallow the next data item (#36); no values
  are read without `VALUE`. Pinned by
  `tests/cobol/unit/test_data_special_entry_branches.py`.
- A level-88 with no preceding data item in its section warns in
  `data.py::_build_data_hierarchy` (#158) and is omitted from the AST. Pinned by
  `tests/cobol/unit/test_data_division_section_branches.py`.

## EXEC SQL and delegating wrappers

- `data.py::_parse_exec_sql_in_data` collects blocks via `collect_exec_sql_text`
  without attaching a `ParseContext` (so missing `END-EXEC` is only reported in
  the PROCEDURE DIVISION; see [statements-io.md](statements-io.md)). `EXEC
  SQLIMS` blocks (`exec_sql_interface`) are tagged `interface = "SQLIMS"`.
- `DataDivisionParser._parse_data_item` remains a delegating wrapper with its
  historical name and signature; all new clause logic belongs in
  `DataItemClauseParser`.

## See also

- [divisions.md](divisions.md) — IDENTIFICATION / ENVIRONMENT / PROCEDURE
  divisions and shared division behaviour
- [../parser.md](../parser.md) — parser routing page
- [statements.md](statements.md) — literal re-quoting, statement boundaries
- [../ast-models.md](../ast-models.md) — `CobolDataItem`, `PictureClause`,
  `OccursClause`, `ConditionNameItem`
- [../generators/layout.md](../generators/layout.md) — consumers of DATA DIVISION
  metadata (`storage_size`, `compute_record_layout`, `expand_condition_values`)
- [../lexer.md](../lexer.md) — `LEVEL_NUMBER`, `DECIMAL-POINT IS COMMA`
