---
type: Module
title: Division parsers
description: The IDENTIFICATION / ENVIRONMENT / DATA / PROCEDURE division parsers in src/lucille/cobol/parsers/divisions/ and their collaborators -- SELECT and SPECIAL-NAMES, data-item clauses (PICTURE/VALUE/USAGE/OCCURS/...), FD/SD/RD entries, level-88/66, and the PROCEDURE DIVISION dispatch loop, paragraph boundaries and unsupported-verb recovery.
tags: [parser, division, data-division, procedure-division, select, occurs, picture]
timestamp: 2026-11-24T00:00:00Z
---

# Division parsers

`src/lucille/cobol/parsers/divisions/` holds one parser per COBOL division, created by
`DivisionParserFactory` and driven by `CobolParser.parse_program()` (see
[orchestration.md](orchestration.md)). Each extends `BaseDivisionParser`; the big
ones delegate to collaborator modules (`environment_*.py`, `data_*.py`,
`procedure_*.py`). Start with the [file table](#files); data-item clause rules are
under [DATA DIVISION](#data-division), the paragraph/section loop and
unsupported-verb recovery under [PROCEDURE DIVISION](#procedure-division).
Individual statement parsers are in [statements.md](statements.md).

## Contents

- [Files](#files)
- [Shared division behaviour](#shared-division-behaviour)
- [IDENTIFICATION DIVISION](#identification-division)
- [ENVIRONMENT DIVISION](#environment-division)
- [DATA DIVISION](#data-division)
- [PROCEDURE DIVISION](#procedure-division)
- [See also](#see-also)

## Files

| File | Division |
|------|---------|
| `factory.py` | `DivisionParserFactory` (`register_parser` / `get_parser` / `find_parser` / `parse_division`), `DivisionType` enum (IDENTIFICATION, ENVIRONMENT, DATA, PROCEDURE) |
| `base.py` | Base division parser with error recovery |
| `identification.py` | IDENTIFICATION DIVISION |
| `environment.py` | ENVIRONMENT DIVISION — division scan + AST node; section/SELECT parsing delegated to the two `environment_*.py` collaborators below |
| `environment_sections.py` | `ConfigurationSectionParser` (CONFIGURATION SECTION + SPECIAL-NAMES) and `InputOutputSectionParser` (INPUT-OUTPUT SECTION + FILE-CONTROL) |
| `environment_select.py` | `SelectClauseParser` — SELECT statement + all clause parsers (ASSIGN/ORGANIZATION/ACCESS/KEY/STATUS/ALTERNATE/PADDING/RESERVE/SHARING/LOCK/PASSWORD) and `SelectStatement` node construction |
| `data.py` | DATA DIVISION — section scan (`_parse_section` keeps its state in `_SectionState`; `_section_boundary` says where a section ends, `_take_section_entry` hands FD/SD entries to `_take_file_description`, RD entries to `_take_report_description`, EXEC SQL blocks to `_parse_exec_sql_in_data` and level-number entries to `_take_level_entry`), level-number hierarchy, AST node; entry parsing delegated to the three `data_*.py` collaborators below. `_build_data_hierarchy` ends with `propagate_group_usage_and_sign()`: a group's USAGE / SIGN is pushed onto subordinates with none of their own (IBM rule). Explicitness is `CobolDataItem.usage_explicit`, set by `set_usage()`, which the clause loop calls |
| `data_clauses.py` | `DataItemClauseParser` — data-item entries + PICTURE/VALUE/USAGE/OCCURS/... clauses |
| `data_file_description.py` | `FileDescriptionClauseParser` — FD/SD file-description clause capture (BLOCK/RECORD/LABEL/...) |
| `data_report_description.py` | `ReportDescriptionClauseParser` — REPORT SECTION `RD` clause capture (CODE/CONTROLS/PAGE LIMIT/HEADING/FIRST-LAST DETAIL/FOOTING/GLOBAL) |
| `data_special_entries.py` | `SpecialEntryParser` — level-88 condition names (each value's literal kind in `ConditionNameItem.value_kinds`), level-66 RENAMES (a 66 entry without `RENAMES`, also one cut off by the end of the source, is skipped with the error "level-66 entry 'X' requires RENAMES; the entry is skipped" through `_error()` on the host; `66 .` reports "level-66 entry requires a data-name", #108), data-division EXEC SQL blocks |
| `procedure.py` | PROCEDURE DIVISION — paragraph/section dispatch loop (`parse_division` keeps its state in `_ProcedureState`; `_ends_procedure_unit`, `_take_declaratives_marker`, `_open_section`, `_parse_loose_statement` and `_parse_named_paragraph` are its steps), ParseContext attachment, AST node; hosts the shared `StatementParserRegistry` cache; supporting logic delegated to the three `procedure_*.py` collaborators below |
| `procedure_registry.py` | `create_statement_registry()` — registers all 72 statement parsers in first-match priority order (new statement parsers register here); order invariant pinned by `tests/cobol/unit/test_procedure_registry_dispatch_order.py`; every registered parser also needs a fixture in `tests/cobol/unit/statement_drops/` |
| `procedure_boundaries.py` | `is_paragraph_or_section_start` / `is_section_marker` / `is_statement_keyword` / `is_header_missing_period` lookahead predicates |
| `procedure_recovery.py` | `StatementRecoveryHandler` — unsupported-statement warnings, FAIL_FAST/COLLECT_ALL error recording, stream resynchronization; owns `STRAY_MARKERS` / `UNSUPPORTED_VERBS` (aliased as `ProcedureDivisionParser._STRAY_MARKERS` / `._UNSUPPORTED_VERBS`) |

## Shared division behaviour

- **Warnings.** `BaseDivisionParser.host` is set by the division loop
  (`parser.py`), so every division parser can reach the host warning channel.
  The DATA clause loop's fallback emits "Unparsed token ... in data item" for any
  meaningful token it drops (NEWLINE / WHITESPACE / COMMENT / CONTINUATION are
  skipped silently), symmetric with the ENVIRONMENT parser's
  `_warn_dropped_select_token`.
- **A header ends an entry whose period was left off** (IBM: "a period was
  assumed before ..."), with a "missing its terminating period: a period was
  assumed before '<header>'" warning and the header left unconsumed for the
  enclosing loop. The SELECT clause loop stops at another `SELECT`,
  `FILE-CONTROL` / `I-O-CONTROL`, any `<word> DIVISION` and any ENVIRONMENT /
  DATA `<word> SECTION` (`_entry_ending_header`); the data-item clause loop
  and the level-88 entry stop at any DIVISION token, a DATA DIVISION
  `<word> SECTION` (FILE / WORKING-STORAGE / LOCAL-STORAGE / LINKAGE / REPORT
  / SCREEN / COMMUNICATION) and `FD` / `SD` / `RD` (`data_entry_ending_header`
  in `data_clauses.py`). Section words need the following `SECTION`: `FILE`
  lexes as FILE_SECTION even in `FILE STATUS`. Issue #559: the SELECT loop
  stopped only at `.`, so a period-less SELECT ate `DATA DIVISION` (the whole
  DATA DIVISION lost) or the next `SELECT`; the data-item loop stopped only at
  DIVISION tokens, so `01 A PIC X` + `LINKAGE SECTION.` put every LINKAGE item
  in WORKING-STORAGE -- all with `success=True`.
- **Container locations.** Each `CobolSection` / `CobolParagraph` carries the
  location of its *own* header token, never the division's `start_location`:
  `environment.py`'s `_parse_configuration_section`,
  `_parse_input_output_section` and `_parse_file_control_paragraph` capture
  `token_stream.peek(0)` before consuming their keyword and return it as
  `"location"` (FILE-CONTROL's as `"file_control_location"` inside the
  INPUT-OUTPUT dict); `data.py`'s `_parse_section` does the same;
  `procedure.py` reads `section_info.get("location", start_location)`.
  `_create_ast_node` reads each per-section location. Pinned by
  `tests/cobol/regression/test_section_location_tracking.py`.
- **`I-O-CONTROL` entries** are the INPUT-OUTPUT section's `io_control`
  metadata, one `{clause, text, line}` per RERUN / SAME / MULTIPLE FILE /
  APPLY entry (`_parse_io_control_paragraph`). A `SAME` entry also carries
  `area` (`RECORD` / `SORT` / `SORT-MERGE`, `""` for plain `SAME AREA`) and
  `files` (upper-cased): `analysis/_files.same_record_area_groups()` reads
  them so constant folding and lineage alias the records of a `SAME RECORD
  AREA` group (#497). Pinned by
  `tests/cobol/unit/analysis/test_io_facts.py` / `tests/cobol/unit/analysis/const_fold/test_regressions.py` / `tests/cobol/unit/analysis/test_field_lineage.py`.
- **`PROCEDURE DIVISION USING` / `RETURNING`.** `BaseDivisionParser.parse()`
  walks the header clause tokens to the period: bare parameter names go to
  metadata `using_parameters` (what makes the entry interface visible to
  `LinkageChecker`), and `using_parameter_modes: dict[str, str]` (name upper ->
  `"VALUE"` / `"REFERENCE"`) tracks a mode that starts at `"REFERENCE"` and flips
  on each `VALUE` / `REFERENCE` keyword (`BY` is a pure connector), carrying
  forward: `USING BY REFERENCE LK-A BY VALUE LK-B LK-C` -> `{"LK-A":
  "REFERENCE", "LK-B": "VALUE", "LK-C": "VALUE"}` (backs `LinkageChecker`'s
  `PASSING_MODE_MISMATCH`, see [analysis.md](../analysis.md)). `RETURNING x` is
  recorded as metadata `returning_parameter`, not as a USING parameter.
- **OO unit markers.** Every division loop stops at the OO unit markers
  `CobolParser` handles (see [orchestration.md](orchestration.md)): the
  identification loop (`_at_oo_unit_start`), the ENVIRONMENT loop and
  `ConfigurationSectionParser._at_stop` (a class's REPOSITORY paragraph is the
  last thing before `FACTORY.`), and `ProcedureDivisionParser` (a factory's or
  object's PROCEDURE DIVISION is usually empty and followed by `METHOD-ID`;
  `END METHOD` etc. are in `_OO_UNIT_END_WORDS`).
- **REPOSITORY.** `ConfigurationSectionParser` reads the paragraph's entries
  (`_repository_paragraph`) into CONFIGURATION section metadata `repository`:
  `{"functions": [{"name", "external_name"}], "intrinsic": [...],
  "all_intrinsic": bool, "classes": [{"name", "external_name"}]}`.
  `FUNCTION name [AS literal]` is a user-defined function prototype;
  an entry ending in `INTRINSIC` (`FUNCTION ALL INTRINSIC`, `FUNCTION TRIM
  INTRINSIC`) lists intrinsics; `CLASS name IS 'java.X'` a class. Read with
  `CobolProgram.repository()` / `user_function_names()`. Pinned by
  `tests/cobol/unit/test_function_id.py`.
- **Layout between keywords.** A lookahead for the *next word* must step over
  NEWLINE tokens (`_skip_newlines`, `peek_past_noise`); a bare `peek(1)` sees the
  line break and silently changes the parse. Division-level sites that rely on
  this: 88/66 names, `VALUES ARE`, FD/SD/RD names, EXEC SQL in the DATA
  DIVISION, `END DECLARATIVES`, every SPECIAL-NAMES word lookahead
  (`_SpecialNamesReader.word(n)` counts meaningful tokens), `OBJECT REFERENCE`. Pinned by
  `tests/cobol/regression/test_keyword_line_breaks.py` (each case parsed joined and
  broken; ASTs must be identical).

## IDENTIFICATION DIVISION

- **Comment-entries verbatim.** `_parse_clause_value` first takes the
  consecutive `COMMENT_ENTRY` tokens the lexer emits (see
  [lexer.md](../lexer.md)), joins the lines with one space and drops only the
  entry's own closing period (`AUTHOR. J. SMITH, O'NEIL.` ->
  `"J. SMITH, O'NEIL"`). An unterminated entry from a paragraph name that is not
  in Area A falls through to the token-collection loop, so the loosely indented
  `AUTHOR. SOMEONE` / `DATA DIVISION.` shape still ends at the division header.
  Hand-built token lists (no `COMMENT_ENTRY`) use the token loop.
- **PROGRAM-ID.** `_parse_program_id` consumes `[IS] INITIAL | COMMON |
  RECURSIVE` (repeatable) and the optional trailing word `PROGRAM`; the period
  after the `PROGRAM-ID` keyword is optional (IBM). Attributes land in
  identification metadata `program_attributes` and on
  `CobolProgram.program_attributes` / `is_recursive`.
- **CLASS-ID / METHOD-ID.** `CLASS-ID[.] name [INHERITS [FROM] name]` and
  `METHOD-ID[.] name` are accepted in the PROGRAM-ID position (metadata
  `unit_kind` = `"CLASS"` / `"METHOD"`, `inherits`; `program_id` carries the
  class/method name so the "mandatory" check and the program-name plumbing are
  unchanged). `parse_class_id_clause` / `parse_method_id_clause` are static so
  `CobolParser._handle_oo_unit_marker` can reuse them for header-less units.
- **FUNCTION-ID.** `FUNCTION-ID[.] name [AS literal] [.]` (a user-defined
  function, Enterprise COBOL 6.4) is accepted in the same position:
  `unit_kind` = `"FUNCTION"`, metadata `external_name` (the `AS` literal,
  unquoted, or None; the key exists only on a FUNCTION unit). Before this the
  whole compilation unit failed with "PROGRAM-ID is mandatory". `END FUNCTION`
  ends the unit's PROCEDURE DIVISION wherever `END PROGRAM` does (the procedure
  loop, `bare_end_starts_at_end_clause`, READ's `NOT AT END` lookahead).
- **Header omitted.** `parse_headerless` parses the division from a bare
  `PROGRAM-ID` / `FUNCTION-ID` (metadata `header_omitted` = True); see
  "Header-less units" in [orchestration.md](orchestration.md). So that one is
  seen, the PROCEDURE statement loop breaks at `PROGRAM-ID` as it does at
  `FUNCTION-ID`, and the DATA DIVISION's item scanners and section loop stop at
  a unit boundary (`_at_unit_boundary`: `PROGRAM-ID`, `FUNCTION-ID`, or `END
  PROGRAM|FUNCTION`). The section loop used to consume `END PROGRAM` as an
  unknown section, so a data-only program swallowed the unit after it.
- **Stray division words.** `DATA` lexes with its own token type, and
  `_parse_section` used to end the section at any such `_SECTION_KEYWORDS`
  word. A stray `DATA` between entries (a line of prose read as words) then
  left `parse_division`'s unknown-token skip to drop every entry up to the next
  header, with no diagnostic (#164). Now a `DIVISION_KEYWORDS` word ends the
  section only at a real header (`at_division_boundary`). Otherwise it is
  warned about ("Unexpected word 'DATA' at line N in WORKING-STORAGE SECTION
  skipped") and skipped, and the entries after it are kept. As a safety net,
  the skip warns about any data entry it drops ("Data entry '01 A' at line N
  is not inside a section and was skipped"). Pinned by
  `tests/cobol/unit/test_data_division_stray_words.py`.

## ENVIRONMENT DIVISION

### SELECT (`environment_select.py`)

- Captures ALTERNATE RECORD KEY (repeatable, WITH DUPLICATES), PADDING
  CHARACTER, RESERVE n AREAS, SHARING WITH, LOCK MODE (LOCK ON / WITH ROLLBACK),
  PASSWORD, RECORD DELIMITER (disambiguated from RECORD KEY), and a second FILE
  STATUS (VSAM) variable, onto the existing `SelectStatement` fields.
  `assign_device_type` is populated for device words and IBM `UT-` / `UR-` /
  `DA-` prefixed names. An unknown SELECT clause token produces an
  "Unparsed token ... in SELECT" warning, never a silent `consume()`.
- **ASSIGN stops at `_SELECT_CLAUSE_KEYWORDS`.** Otherwise it swallows following
  clauses into `assign_to`. The set includes `STATUS` (the FILE of `FILE STATUS`
  is optional in IBM: a bare `STATUS [IS] x [y]` starts the same clause),
  `SEQUENTIAL` and `INDEXED` (`ORGANIZATION IS` is optional: a bare `INDEXED` /
  `SEQUENTIAL` is the organization, not more ASSIGN text); `LINE SEQUENTIAL`
  ends ASSIGN by lookahead, and `RELATIVE` is the key clause only when `KEY`
  follows (`_next_word`).
- `ASSIGN USING data-name` (dynamic file name) stores the data-name in
  `assign_to` *and* `SelectStatement.assign_using`, which
  `UnusedVariableAnalyzer._file_control_references` counts as a use.
- `RECORD KEY IS K6 OF R6` / `ALTERNATE RECORD KEY IS A6 IN R6`:
  `_consume_qualifiers` reads the `OF` / `IN` chain into
  `record_key_qualifiers` / the alternate key's `qualifiers` (innermost first);
  the key stays the bare name, and a following `WITH DUPLICATES` is still seen.
- The ORGANIZATION / ACCESS / RECORD KEY / RELATIVE KEY / FILE STATUS
  sub-parsers skip line breaks between their own words (`_try_consume_word`).
- **Separators.** A separator comma / semicolon is skipped (`_is_separator`)
  inside the ASSIGN collector, and `_skip_select_separators` skips one before
  the second (VSAM) FILE STATUS variable. Keeping it gave `assign_to ==
  "INDD ,"` (the lineage DD port read `file:,`) and took `,` as
  `file_status_vsam`.
- Tests: `tests/cobol/regression/test_select_optional_organization_word.py`,
  `tests/cobol/unit/test_environment_division_parser.py`.

### SPECIAL-NAMES (`environment_sections.py`)

- `ConfigurationSectionParser._parse_special_names_paragraph` hands the
  paragraph to `_SpecialNamesReader`: `read()` takes one clause per step,
  dispatching on its first word through `_CLAUSE_READERS` (CURRENCY,
  DECIMAL-POINT, CLASS, ALPHABET, SYMBOLIC), then the mnemonic-name clause,
  `.`, XML-SCHEMA, and skips any other word.
- IBM writes SPECIAL-NAMES as *one sentence* with a single closing period, so a
  clause ends where the next one starts: every operand collection stops at
  `at_clause_start()` (a clause word in `_SPECIAL_NAMES_CLAUSES`, a `name IS` /
  `name ON|OFF STATUS` mnemonic start, a period), and the paragraph ends at any
  CONFIGURATION SECTION paragraph header (`_CONFIGURATION_PARAGRAPHS`) -- a
  following `REPOSITORY.` paragraph's `CLASS X IS 'java.X'` entries are not
  SPECIAL-NAMES class conditions.
- A mnemonic-name, an `ON`/`OFF STATUS` condition and each XML-SCHEMA word
  (name, optional `IS`, environment-name or literal) are taken only when
  they are not the period, the next clause's keyword or a paragraph header
  (`_entry_operand`, `_xml_schema_word`); a mnemonic-name, STATUS condition
  or XML-SCHEMA value is never the start of the next mnemonic entry either
  (`_next_entry_start`: followed by `IS`, or an environment-name before
  `ON`/`OFF`). `C01 IS CLASS HEX ...` keeps the CLASS clause, and `C01 IS`
  before `C02 IS P2` keeps both entries; `C01` is recorded with no
  mnemonic-name.
- **Mnemonic names.** `implementor-name IS mnemonic-name [ON STATUS IS cond]
  [OFF STATUS IS cond]` is collected into `special_names["mnemonic_definitions"]`
  as `{"environment_name": "C01", "mnemonic_name": "TOP-OF-PAGE"}` (plus
  `on_status` / `off_status` for the UPSI switch form; the name-less
  `UPSI-0 ON STATUS IS x` form is accepted). `IS` may be omitted only after a
  known IBM environment-name (`_ENVIRONMENT_NAMES`: C01-C12, CSP, S01-S05,
  SYSIN/SYSIPT, SYSOUT/SYSLIST/SYSLST, SYSPUNCH/SYSPCH, CONSOLE, UPSI-0..7,
  AFP-5A) -- otherwise an entry's start cannot be told from an operand;
  `UPSI-0 ON x` without STATUS/IS likewise.
- Other metadata: `symbolic_characters` (`[{name, ordinal, alphabet}]`; IS/ARE
  optional -- the first integer ends a group's names), `currency_signs`
  (`[{sign, picture_symbol}]`, every CURRENCY clause; `currency_sign` keeps its
  last-wins value). `CLASS` / `ALPHABET ... FOR ALPHANUMERIC|NATIONAL` is
  accepted. Separator `,` / `;` (`TokenType.COMMA` / `SEMICOLON`) are in
  `_NOISE_TYPES` and skipped by `_skip_noise()`: `CLASS VOWEL IS 'A', 'E'` ->
  `ranges == ["A", "E"]`; `SYMBOLIC CHARACTERS NUL, SOH ARE 1, 2` keeps both names.
- `DataItemClauseParser._picture_clause` hands each `PictureClause` the
  currency symbols its pattern used and, from `host.currency_signs`, their
  currency strings (`currency_signs=`, #491). A letter symbol (`PICTURE
  SYMBOL 'F'`) is no CURRENCY token, so it is taken from the pattern itself,
  matched case-sensitively.
- `DECIMAL-POINT IS COMMA` is honoured (comma-decimal literals, `,`/`.`
  exchanged in PICTURE -- see [lexer.md](../lexer.md)); no warning.
- Tests: `tests/cobol/regression/test_special_names_clause_boundaries.py`,
  `tests/cobol/unit/test_special_names.py`,
  `tests/cobol/regression/test_optional_keyword_forms.py`.

## DATA DIVISION

### Sections

`DataDivisionParser` parses FILE, WORKING-STORAGE, LOCAL-STORAGE, LINKAGE and
REPORT as real sections. SCREEN SECTION and COMMUNICATION SECTION have grammars
that are not modeled; their headers are still section *boundaries*
(`_SECTION_BREAK_HEADERS` / `_UNSUPPORTED_SECTION_HEADERS` in `parse_division`'s
dispatch and `_parse_section`'s break check), so a WORKING-STORAGE scan stops
there instead of absorbing the header and misparsing the following content as
nested data items (a SCREEN `COLUMN 5` clause became a `CobolDataItem` named
`COLUMN`). `_skip_section()` consumes the header (`NAME [SECTION] [.]`), discards
the body up to the next section/division boundary, registers an empty
`CobolSection` (`SCREEN` / `COMMUNICATION`) plus a `has_screen` /
`has_communication` division-metadata flag, and records a warning naming the
section. Known tradeoff: a data item inside or directly after such a section
with no section header of its own (a CD's record, a bare `01`) is discarded with
the body -- the warning is what keeps that from being silent.

A SCREEN SECTION body is still read as it is discarded (#501): each named
entry (`01 MAIN-SCREEN.`, an identifier right after a level number that opens
an entry and is not a screen clause word, `_SCREEN_CLAUSE_WORDS`) lands in the
section's `screen_items` metadata (`name` / `level` / `line` / `column`), and
each `USING` / `FROM` / `TO` identifier operand, with its `OF`/`IN`
qualifiers and any subscript (`WS-E ( I )`), in `screen_references` (`clause`
/ `text` / `line` / `column`); so is an identifier value of `LINE` / `COLUMN`
/ `COL` / `*-COLOR` / `SIZE` / `CONTROL` (`_SCREEN_VALUE_CLAUSES`, clause
named as written). A literal operand is not kept. unused-variables and xref read them (see
[../analysis/data-use.md](../analysis/data-use.md)).

`REPORT`, `SCREEN` and `COMMUNICATION` double as ordinary clause words (an FD's
`REPORT IS report-name.`, `examples/cobol/cobol/shamrice/report_test.cbl`). The FD
clause itself is captured (`REPORT`/`REPORTS` in `_FD_CLAUSE_STARTS`,
`fd_clauses["report_names"]`); since a report file has no record description
to carry it, the FILE SECTION `CobolSection` gets `metadata["report_files"]`
= `{REPORT-NAME (upper): fd-name}` -- what `analysis/_files.report_to_file_map`
reads (#499).
`parse_division` routes to `_parse_section("REPORT")` / `_skip_section` only when
the *next* token is literally `SECTION` (`_next_is_section_keyword`); otherwise
the bare word falls through to the unknown-token skip, so it cannot discard the
source after it. Pinned by
`tests/cobol/regression/test_screen_report_communication_sections.py`.

### FD / SD entries

- While scanning under an `FD` / `SD` header, every level-01 item is tagged with
  `fd_file_name`, `fd_clauses` (the `FileDescriptionClauseParser` dict --
  `record`, `recording_mode`, `label_records`, `data_records`, ...) when present,
  and `fd_record_type` (`"FD"` or `"SD"`), which `ProgramLayoutIndex`
  ([generators.md](../generators.md)) uses to treat SORT/MERGE work files as
  non-mockable. Pinned by
  `tests/unit/test_program_layout_index.py::TestFdRecordTypeMetadata`.
- **The second RECORD word.** `RECORD` is both a clause start (RECORD CONTAINS /
  VARYING) and the second word of `LABEL RECORD(S)` / `DATA RECORD(S)`.
  `parse_fd_clauses` treats it as that second word only while the LABEL/DATA
  clause has captured nothing yet; any later `RECORD` starts its own clause, so
  `LABEL RECORDS ARE STANDARD RECORD CONTAINS 30` keeps the record length.
  Pinned by `tests/cobol/regression/test_fd_record_after_label_data.py` (#401).
- **Record-start guard (`_level_starts_record`).** Only level `01`/`1` followed
  by a data-name (or `FILLER`) that is not an FD clause keyword in
  `_FD_CLAUSE_STARTS` (e.g. `REPORT`/`REPORTS`) ends FD clauses and starts a
  record, so `RECORD CONTAINS 80 REPORT IS RPT` or `BLOCK CONTAINS 1 REPORT`
  is not mistaken for a record entry.

### REPORT SECTION

Parsed for real and warning-free (`data.py` + `data_report_description.py` +
`data_clauses.py`), so a Report Writer program is not refused by warning-gated
consumers. Inside `_parse_section("REPORT")`, an `RD report-name` entry is
consumed and `ReportDescriptionClauseParser.parse_rd_clauses` captures `CODE`,
`CONTROL(S) [ARE] {FINAL | name ...}`, `PAGE [LIMIT] n [LINES]`, `HEADING n`,
`FIRST DETAIL n`, `LAST DETAIL n`, `FOOTING n`, `GLOBAL` into
`{"code", "controls", "page_limit", "heading", "first_detail", "last_detail",
"footing", "is_global", "raw"}` (unclaimed tokens go to `raw`). Every following
01-level report group carries that mapping as `metadata["rd_clauses"]` and the
report name as `metadata["rd_report_name"]`. `parse_rd_clauses` stops at a
LEVEL_NUMBER that begins a group (`_level_starts_group`) so a missing RD period
cannot swallow the first group.

Report groups are ordinary `CobolDataItem` trees parsed by
`DataItemClauseParser.parse_data_item(..., report_group=True)`: an entry whose
level is followed by a clause word (`01 TYPE IS PAGE HEADING.`, `05 LINE NUMBER
IS 1.`, `10 COLUMN 1 PIC X(20)`) is anonymous (`ANONYMOUS-<level>-<line>`), and
the report-group clauses -- `TYPE [IS] ...`, `LINE [NUMBER] [IS] {n | PLUS n |
NEXT PAGE}...`, `NEXT GROUP [IS] ...`, `COLUMN|COL [NUMBER] [IS] n...`,
`SOURCE [IS] id`, `SUM id... [UPON id...] [RESET [ON] {id | FINAL}]`, `GROUP
[INDICATE]`, `PRESENT WHEN cond` -- land in `metadata["report_clauses"]`
(`type`, `line` (list), `next_group`, `column` (list), `source`, `sum` (list of
`{operands, upon?, reset_on?}`), `group_indicate`, `present_when`). PICTURE /
VALUE / JUSTIFIED / BLANK WHEN ZERO / USAGE use the ordinary clause branches.

- The report clause words are in `_PICTURE_TERMINATOR_KEYWORDS` so `PIC ZZ9
  SOURCE WS-X` stops the picture at `SOURCE` (none is a valid picture string).
  The fast path bails back to the pure-Python loop on every report clause word,
  so `_parse_report_clause` is the single implementation.
- `NEXT` is position-shaped only when followed by `PAGE` (`_report_position`):
  `LINE PLUS 1 NEXT GROUP NEXT PAGE` must not fold `NEXT GROUP` into the LINE
  list. COBOL-85 `LINE integer ON NEXT PAGE` is recorded as `"5 ON NEXT PAGE"`.
- `_report_operands` stops at a LEVEL_NUMBER token only outside parentheses and
  not after an operator word (`_REPORT_OPERATOR_WORDS`): a one-/two-digit integer
  lexes as LEVEL_NUMBER whatever it means, so `SUM WS-AMT (1)` and `PRESENT WHEN
  WS-I > 1` must not end the clause and open a phantom item. String literals in
  operands are re-quoted (`PRESENT WHEN WS-FLAG = 'Y'`), and SUM operands are
  grouped per operand (`_group_report_operands`: `WS-AMT OF WS-GRP ( 3 )` is one
  entry).
- Pinned by `tests/cobol/unit/test_report_section.py`,
  `tests/cobol/regression/test_oo_report_xml_operand_drops.py`; `tests/cobol/samples/report_writer.cbl`
  is in `test_sample_programs.py`'s list.

### Data-item clauses (`data_clauses.py`)

**LEVEL_NUMBER-as-literal gotcha (`data.py`):** the lexer types every 1-2
digit integer as `TokenType.LEVEL_NUMBER` regardless of context (even inside
`PIC 9(4)` or after `VALUE`). Any data-division clause that consumes a numeric
must therefore accept `LEVEL_NUMBER` alongside `NUMERIC_LITERAL` —
`_parse_value_clause`, the level-88 value collector, and the OCCURS handlers
all do. `_parse_value_clause` also consumes an optional `IS` and a
`MINUS`/`PLUS` sign token before the literal (`VALUE IS -5`). Regression
suite: `tests/cobol/regression/test_numeric_value_clause.py`.

**Multi-line clauses (`data_clauses.py`):** the lexer
emits NEWLINE tokens, so any clause reader that peeks for an operand after
consuming a keyword must skip NEWLINEs first or a line break between keyword
and operand silently drops the operand. REDEFINES does this via
`_skip_newlines` -- the same pattern the OCCURS sub-clauses
(TIMES/DEPENDING/KEY/INDEXED) use, and `BLANK` / `WHEN` / `ZERO` (each word
may start a new line; `WHEN ZERO` on the line after `BLANK` was dropped with
a warning, harness META-C2). Regression cases:
`tests/unit/test_data_division_branches.py::TestRedefinesClause`,
`tests/cobol/regression/test_line_break_metamorphic_findings.py`.

**PICTURE.**
- Structure: `parse_picture_clause` keeps its scan state in a `_PictureScan`
  and loops `_picture_ends_before` (outside parentheses: the gap rule, the
  terminating period, terminator keywords, COMP types) then
  `_collect_picture_token` (pattern tokens, edit symbols, an interior decimal
  point, parentheses, comma, semicolon; a NEWLINE goes to `_picture_line_break`).
- The pattern loop collects symbol tokens including `DIVIDE_OP` / `MULTIPLY_OP`
  (what `/` and `*` lex to) -- not the `DIVIDE` / `MULTIPLY` *statement* token
  types, which would stop `PIC 99/99/99` at `"99"` and `PIC $***,**9.99` at `"$"`
  and spawn phantom level-99 items (audit finding M16).
- It stops at `_PICTURE_TERMINATOR_KEYWORDS` (report clause words, `VOLATILE`,
  `BYTE-LENGTH`, `DYNAMIC`, `OBJECT`, `NATIONAL`, `UTF-8`, ...) and at a word that sits on the pattern's line
  *after a gap* (`_follows_gap`, column arithmetic on the previous pattern
  token): a character-string has no embedded spaces, so `PIC X(3) VALUES ARE
  'ABC'` / `PIC X(3) FOO` must not become `X(3)VALUES` / `X(3)FOO`. The stray
  word then surfaces as the clause loop's "Unparsed token" warning.
- **A line break ends the pattern** (outside parentheses), like a space:
  a character-string is split across lines only by a `-` continuation line,
  which normalization has already joined (`_picture_line_break`). Crossing it
  read `PIC X(3)` / `VALUES ...` as `X(3)VALUES` (harness META-C3).
- **A comma or period is a separator only when a space follows it.** One that
  abuts the entry's terminating period (or a comma) is the picture's last
  character: `PIC 9,9,9,.` is `9,9,9,` (6 bytes, NIST NC125A) and `PIC 999..`
  is `999.` (`_comma_ends_picture`, `_period_is_picture_decimal` via
  `_abuts`; harness ORACLE-C1). `PIC X, VALUE` and `PIC 9,9,9, .` still drop
  the separator. Pinned by `tests/cobol/regression/test_oracle_layout_c1_c2.py`.
- **Missing terminating period.** At that line break the loop also looks past
  the newline for a LEVEL_NUMBER that cannot be PICTURE content: (a) its value has a
  digit other than `0` / `9` (the only digit-shaped PICTURE symbols -- the `5` of
  `05`), or (b) it is immediately followed by an `IDENTIFIER` (a named or
  `FILLER` item). Either signal stops the clause there and records a warning via
  `host.add_warning`. Signal (a) is what catches an anonymous next item (`05
  REDEFINES ...`). Without the guard the next item (and its children) silently
  merged into the previous pattern (`"9(08)05bariable"`). The common trigger is
  a period in column 73+ cut off by fixed-format extraction -- a hard compile
  error in GnuCOBOL too, so the column-8-72 extraction is right and the warning
  is the fix. Pinned by
  `tests/cobol/regression/test_picture_clause_missing_terminator.py`.
- Sizing (`models/data_items.py::PictureClause`): `N` / `N(n)` counts one
  position per `N` (no DBCS byte-doubling); `U` (`_PIC_UTF8_RE`) is one byte per
  symbol. See [ast-models.md](../ast-models.md).

**VALUE.**

**VALUE ALL (`data_clauses.py`):** `ALL` lexes as a `FIGURATIVE_CONSTANT`, so
`parse_value_clause` special-cases it before the plain-literal branch:
`VALUE ALL '='` → `value_clause='ALL "="'`, `VALUE ALL ZEROS` →
`'ALL ZEROS'` (a bare trailing `ALL` still returns `"ALL"`). The returned
string round-trips as legal COBOL — downstream consumers (lucille mock's
working-storage reset) splice it into `MOVE <value> TO <item>`. Regression
suite: `tests/cobol/regression/test_value_all_clause.py`.

- Both the plain and the `VALUE ALL` branch render a STRING_LITERAL through
  `data_clauses.literal_source()`: `raw_value` for a typed literal (`X"..."`,
  `Z"..."`, `N"..."`, ...; `VALUE X"4142"` stays `X"4142"`) and
  `_literals.quote_literal(value)` otherwise (doubling an embedded delimiter, see
  [statements.md](statements.md)).

**USAGE.**
- `parse_usage_clause` warns `Unsupported USAGE 'X' ...` for an IDENTIFIER
  usage word outside `_storage.KNOWN_USAGES` (#524; the word is still
  stored), and consumes `SIGNED` / `UNSIGNED` after `BINARY-CHAR` /
  `-SHORT` / `-LONG` / `-DOUBLE`. The COBOL 2002 words are also in
  `_COMP_KEYWORDS`, so the bare form (`05 X BINARY-LONG [SIGNED].`, no
  USAGE keyword) is the same usage in both clause loops; the bare
  `SIGNED` / `UNSIGNED` is consumed by the pure-Python loop, which the fast
  loop hands it back to.
- A word in clause position shaped like a vendor usage (`COMP-X`, `COMP-6`,
  `BINARY-C-LONG`, `FLOAT-DECIMAL-16`, `PROGRAM-POINTER`; `_USAGE_SHAPED_RE`),
  with no USAGE given yet, is read as the usage instead of being dropped as an
  unparsed token, and gets the same unsupported-USAGE warning (ORACLE-C3).
  Before, the item was sized as DISPLAY or as 0 bytes with no flag.
- `USAGE` consumes an optional `IS` before the usage word (`USAGE IS NATIONAL`
  / `INDEX` / `DISPLAY-1`); `DISPLAY-1` lexes as its own `TokenType`, which the
  keyword set must include.
- USAGE and IS are both optional: bare `INDEX` (`05 X INDEX.`; INDEX is
  reserved, so it can never be a data-name) and the bare words in
  `_BARE_USAGE_WORDS` (`NATIONAL` / `DISPLAY-1` / `UTF-8`, with or without a
  leading `IS`) are the item's usage. `NATIONAL` / `UTF-8` lex as IDENTIFIERs,
  hence their place in `_PICTURE_TERMINATOR_KEYWORDS` (`PIC N(5) NATIONAL`).
- `GROUP-USAGE [IS] NATIONAL | UTF-8` sets `CobolDataItem.group_usage`;
  `propagate_group_usage_and_sign` relabels the group and pushes the usage onto
  subordinates without a USAGE of their own.
- `[USAGE] [IS] OBJECT REFERENCE [[FACTORY OF] class]` (`_at_object_reference`,
  `_parse_object_reference`).

**OCCURS (`_parse_occurs_clause`).**
- Structure: `_parse_occurs_clause` reads the counts (`_read_occurs_minimum`,
  `_read_occurs_maximum` for `TO max` / `TO UNBOUNDED`), the optional `TIMES`,
  `_read_occurs_depending_on`, then the KEY / INDEXED BY loop
  (`_parse_occurs_phrases`), and attaches the clause.
- A count on the line after OCCURS (or after TO) lexes as LEVEL_NUMBER;
  `_peek_count_token` takes it as the count when TIMES/TO/DEPENDING/KEY/
  INDEXED/PIC, a clause word in `_COUNT_FOLLOW_CLAUSES` (VALUE, USAGE, the
  COMP words, SYNC, JUSTIFIED, BLANK, SIGN, report writer STEP) or a period
  follows it, looking past separator commas and semicolons (META-C16). The
  OCCURS KEY and INDEXED BY lists skip a separator semicolon as they skip a
  comma (META-C23). An FD's `block_contains.unit` is `"CHARACTERS"` when
  neither CHARACTERS nor RECORDS is written, the unit the standard implies
  (META-C24).
  `EXTERNAL AS literal` and a level-88 `VALUE ALL literal` also read past a
  line break (META-C15, C14).
- Parses `{ASCENDING|DESCENDING} KEY [IS] k1 [k2 ...]` (repeatable) and
  `INDEXED BY` in one loop, in either order and interleaved (IBM accepts
  `INDEXED BY IX ASCENDING KEY K`); both name lists stop at `ASCENDING` /
  `DESCENDING` / `INDEXED` / `KEY` (`_OCCURS_PHRASE_WORDS`) -- before #542 the
  index loop took `ASCENDING` as an index name and dropped the key
  (`OccursClause.key_clauses` / `index_names`, see
  [ast-models.md](../ast-models.md)). Commas in both name lists are separators;
  the COMMA token *type* is compared, never the value `","`, which a `','`
  literal would match. Qualified KEY names (`KEY IS K1
  OF T`) keep the bare name.
- Line splits: NEWLINEs are skipped before the count, before `TO`, before the
  max, between `INDEXED` and `BY`, and before `ON` and the variable of
  `DEPENDING ON` (the variable must be an IDENTIFIER, so crossing a line can
  never swallow a level number).
- **Count guard** (`_peek_count_token`): a
  NUMERIC_LITERAL is always the count; a LEVEL_NUMBER on the same line is the
  count; a LEVEL_NUMBER reached only by crossing a line break counts only when
  the token after it continues the OCCURS clause
  (TIMES/TO/DEPENDING/INDEXED/ASCENDING/DESCENDING/KEY/PIC) or ends the
  entry (a period, end of input: `OCCURS` / `60.`, NIST EXEC85, harness
  META-C1, had made a phantom item `60` and a table size of 0). Otherwise a malformed
  `OCCURS` with no count would take the next item's level number as the table
  size and delete that item. Applies to the first count and the `TO` max.
- `DEPENDING ON CNT OF CTL [IN ...]`: `_consume_qualifiers`
  reads the chain into `OccursClause.depending_on_qualifiers`; `depending_on`
  stays the bare name (generators match counters by bare name).
- `OCCURS UNBOUNDED DEPENDING ON` (peeked with `_peek_next_meaningful(offset=0)`
  so the count guard keeps working; `min_times` 1, `max_times` None,
  `OccursClause.is_unbounded`) and `OCCURS n TO UNBOUNDED [TIMES] DEPENDING ON`
  (Enterprise COBOL 6.x, #402: `UNBOUNDED` is the maximum, `min_times` n).

**Clause dispatch.** `parse_data_item` reads the level and name
(`_parse_entry_name`), runs the optional fast path, then `_parse_clauses`: the
loop stops at `.`, a level number, or (`_entry_ends_before`) a header / EXEC
SQL, and dispatches every other token through `_CLAUSE_HANDLERS` (upper-cased
word -> `_clause_*` handler method), then `_CLAUSE_TYPE_HANDLERS` (COMP-n /
DISPLAY / DISPLAY-1 token types), else `_clause_unknown` (the "Unparsed token"
warning). `_clause_table` builds the word table in priority order and keeps
the first handler for a word in more than one set, as the old `elif` chain
did. Handlers whose word is conditional (`OBJECT` without `REFERENCE`,
`SIGNED`/`UNSIGNED` after a non-`BINARY-*` usage, report-clause words outside
a REPORT SECTION) fall back to `_clause_unknown` themselves. A new clause is a
handler method plus one table row.

**Other clauses.**
- `[IS] EXTERNAL` / `[IS] GLOBAL`: the `IS` comes *before* the keyword, so the
  dispatch table has a peek-ahead handler for `IS` (`_clause_is`) that consumes it when
  `EXTERNAL` / `GLOBAL` (or `INDEX`, a bare usage word) follows.
  `SYNCHRONIZED IS LEFT` / `JUSTIFIED IS RIGHT` consume the `IS` after the
  keyword, like `SIGN`, and skip line breaks before `IS` and the direction
  (`SYNCHRONIZED` / `RIGHT` on the next line lost RIGHT, META-C11). Pinned by `tests/cobol/regression/test_parser_completeness.py`.
- `SIGN [IS] LEADING|TRAILING [SEPARATE]`: the direction must be LEADING or
  TRAILING, with newline skips between the clause's words (a bare truthiness
  check recorded `"\n"` as the sign).
- `VOLATILE`, `BYTE-LENGTH n`, `DYNAMIC LENGTH [LIMIT [IS] n]`
  (`_consume_integer`), `BASED` (`metadata["based"]`).

### Level-88 and level-66 (`data_special_entries.py`)

- Level-88 values are stored undelimited (`item.add_value(t.value)`) -- not
  COBOL source text, unlike VALUE clauses. `VALUE ALL 'X'` is one value spelled
  `'ALL "X"'` (`ALL SPACES` for a figurative operand), not `['ALL', 'X']`;
  consumers that know the field's width expand it (`expand_condition_values(raw,
  width)` in [generators.md](../generators.md)). Pinned by
  `tests/cobol/regression/test_level88_value_all.py`.
- A semicolon separates values exactly as a comma does (`VALUES 'A', 'B'; 'C'`
  -> `['A', 'B', 'C']`; ranges survive). Pinned by
  `tests/cobol/regression/test_level_88_semicolon_separator.py`.
- A `THRU` / `THROUGH` range end is marked `THROUGH:<end>` when it is a
  literal, a signed numeric or a figurative constant other than `ALL`
  (`LOW-VALUE THRU HIGH-VALUE`, #468; pinned by
  `tests/cobol/unit/test_if_parser_comprehensive.py` / `tests/cobol/unit/generators/data/layout/`).
- `88 name VALUE ... WHEN SET TO FALSE [IS] literal` (IBM):
  `_parse_when_set_to_false` accepts `WHEN [SET] [TO] FALSE [IS]` + a (signed)
  literal or figurative constant into `ConditionNameItem.false_value`; anything
  else after `WHEN` is skipped to the period. Pinned by
  `tests/cobol/regression/test_level88_false_and_initialize_phrases.py`.
- Content nothing parses is warned about ("Unparsed token 'X' at line N in
  condition-name 'C' skipped ...") and skipped to the end of the entry
  (`_skip_to_entry_end`): before VALUE (`88 A1 VALU 'Y'.`, #36; `,` / `;`
  are separators and pass silently) and after the value list
  (`88 X VALUE 1 WHEN SET TO TRUE 2.`, #37: the `2` left in the stream opened
  a phantom level-02 item). The entry ends at its period, end of input, a
  header no entry can contain (`data_entry_ending_header`), or a
  line-start level number that opens the next entry.
- A one- or two-digit value lexes as LEVEL_NUMBER, so the value list tells a
  value from the next entry's level number with `_opens_next_entry`: at the
  start of a line, a LEVEL_NUMBER followed by a word other than `THRU` /
  `THROUGH` / `WHEN` / `FALSE` (a data-name, `FILLER`, a clause keyword)
  is the next entry, so a value list with its period left off no longer
  swallows the next entry (#36). Values continued on the next line still
  read as values. No value list is read without a VALUE keyword. Pinned by
  `tests/cobol/unit/test_data_special_entry_branches.py`.
- A level-88 entry with no data item before it in its section has no
  conditional variable to belong to. `data.py::_build_data_hierarchy` warns
  ("Level-88 condition-name 'FLAG' at line N has no data item before it; it
  is not in the AST", #158), and the section keeps only data items and
  RENAMES, so the name is not in the AST. Pinned by
  `tests/cobol/unit/test_data_division_section_branches.py`.
### EXEC SQL in the DATA DIVISION

`data.py::_parse_exec_sql_in_data` reads the block with `collect_exec_sql_text`
but attaches no parse context, so a missing `END-EXEC` there is not reported (the
PROCEDURE DIVISION caller reports it -- see [statements-io.md](statements-io.md)).
`EXEC SQLIMS` blocks are taken the same way (`exec_sql_interface`), tagged
with metadata `interface` = `"SQLIMS"`.

## Delegating wrappers

`DataDivisionParser` keeps `_parse_data_item` as a delegating wrapper with its
historical name and signature; new clause logic goes in
`DataItemClauseParser`.

## PROCEDURE DIVISION

### Dispatch loop (`procedure.py`)

- Each token is either a paragraph/section header
  (`procedure_boundaries.is_paragraph_or_section_start`), a statement (the
  registry finds a parser), or recovery (`procedure_recovery.py`).
- Before dispatching a statement the loop calls
  `mark_top_level_statement` (see [statements.md](statements.md#clause-and-handler-bodies)).
- An EOF token ends the loop explicitly. The "unknown token -> new paragraph
  name" fallback must never see EOF (its value is `""`), or every program gains a
  phantom empty trailing paragraph.
- **Phantom-paragraph fingerprint.** A bogus zero-statement paragraph named `.`
  or `""` at the end of the AST (`procedure_count` one too high) means some
  parser left a period or EOF unconsumed; `STOP`, `DISPLAY ... UPON` and the EOF
  check above have each been a cause.
- **A bare period is a sentence end in the top loop too** (#503). Statements
  before the first paragraph header (top of the division, or the start of a
  SECTION) are dispatched one at a time from the top loop, not from
  `_parse_paragraph_statements`. EXEC SQL/CICS, EVALUATE and CALL leave the
  period after `END-EXEC` / `END-EVALUATE` / `END-CALL` in the stream (so does
  a doubled `..`); the top loop now consumes it, where it used to open a
  paragraph named `.` holding the rest of the code -- mid-AST, so the analyzers
  lost its PERFORMs/terminators. Pinned by
  `tests/cobol/regression/test_implicit_paragraph_trailing_period.py`.
- **Duplicate section names.** A second `NAME SECTION.` with a name already
  used (invalid COBOL) used to replace the first section's dict, losing its
  statements silently. It now continues the first section (its paragraphs
  follow the earlier ones), sets `CobolSection` metadata
  `duplicate_header_lines`, and warns "Section 'NAME' is defined again".
  Pinned by `tests/cobol/regression/test_duplicate_section_name.py`.
- **DECLARATIVES.** `DECLARATIVES.` and `END DECLARATIVES.` are consumed as
  markers (no pseudo-paragraphs), and every section opened in between is flagged:
  section dict key `declarative` -> `CobolSection` metadata `declarative` /
  property `is_declarative`.
- `_collect_known_data_names` computes the DATA DIVISION name set once per
  parse and threads it to statement parsers via `ParseContext.known_data_names`
  (used by the H9 paragraph-boundary check in [statements.md](statements.md)),
  and `_collect_condition_names` the level-88 names (`ParseContext.condition_names`);
  `_collect_known_file_names` the `SELECT` file names (`ParseContext.known_file_names`,
  H9 only: a file name ending a free-format sentence is an operand, GEN-C1);
  together they let the condition builder expand a bare data-name leg of an
  abbreviated relation (#562).

### Paragraph and section boundaries (`procedure_boundaries.py`)

- `is_paragraph_or_section_start` accepts all-digit procedure names (`1000.`),
  which lex as `NUMERIC_LITERAL` / `LEVEL_NUMBER`, via its own
  `_is_procedure_name_token` (works on `token.type.name` strings, unlike the
  statement-level `_utils.is_procedure_name_token`).
- The name's separator period may be on a later line (`2000-SEND-MAP` /
  `.`, AWS CardDemo): `is_paragraph_or_section_start` looks past NEWLINE
  tokens for the period or `SECTION`. It used to check only the next token,
  dropping the name and merging its statements into the previous paragraph.
  Pinned by `tests/cobol/regression/test_header_period_on_next_line.py`.
- `is_section_marker` treats a token followed by `SECTION` as a section header
  -- except `EXIT` (reserved), so `EXIT SECTION.` right after a section header is
  a statement, not an empty section that swallows the paragraphs after it (#382).
- An unreserved verb word with no `TokenType` followed by a period
  (`FREE.` / `ALLOCATE.`) is resolved in favour of the statement reading
  (`is_statement_keyword` consults `STATEMENT_KEYWORDS`); the statement parser
  then reports the missing operand, so the parse is flagged rather than silent.
  Verbs with a dedicated `TokenType` (`EJECT`, `SKIP1-3`) can never be read as
  paragraph names.
- **Leftover words.** `is_leftover_word` is True for a name that follows
  statement content on the same line with no period between (`STOP RUN 33.`,
  `START F FIRST.`, `ACCEPT X UPDATE.`): a header starts a sentence. Both the
  paragraph statement loop and the top loop's "unknown token -> paragraph
  name" fallback call `ProcedureDivisionParser._drop_leftover_word`, which
  warns ("Unparsed tokens") and consumes the word, so the statements after it
  stay in their paragraph. It used to open a phantom paragraph that took the
  rest of the code, silently. A name followed by `SECTION` is never a
  leftover. In fixed format (`fixed_format=True`), the first word on a line
  is a leftover too when it starts in Area B and the last word before it is
  not a period: `STOP` / `ERROR.` continues the STOP sentence (META-C10).
  Either condition alone keeps the lenient reading, and free format has no
  areas. A scope terminator (`END-DISPLAY` / `.`) is always a leftover
  (META-C12). Pinned by `tests/cobol/regression/test_leftover_word_not_a_paragraph.py`
  and `test_harness_split_lines_findings.py`.
- **Not a header.** `is_not_a_header` is True for a word whose next word (past
  line breaks and comments) is neither the period nor `SECTION`: `GIVING 2.`
  opening a line after `GOBACK`, `$DISPLAY 'X'`, a GnuCOBOL `DELETE` / `FILE F`
  split over two lines. `_drop_leftover_word` warns once and resynchronizes at
  the next statement. A header with its period on the next line still counts.
  Before any paragraph header, a statement verb is recognized by token type as
  well as by value, so the legacy verbs (`EXAMINE`, absent from
  `STATEMENT_KEYWORDS`) are statements there too, not paragraph names (harness
  META-C6).
- **Header with no period.** `is_header_missing_period` is True for a
  procedure name alone on its line (in Area A in fixed format), not a declared
  data / condition / file name, with a statement verb (`STATEMENT_KEYWORDS`)
  starting the next line: `P2` / `DISPLAY "A"`. COBOL requires the period and
  a compiler rejects the program, so the paragraph statement loop records the
  error `Paragraph name 'P2' has no period; ...` (in both recovery modes;
  nothing is raised), consumes the name and keeps going. The name opens no
  paragraph and the statements after it stay in the paragraph before it. The
  period is not guessed, by decision (#31, CORPUS-C5). It used to give only the
  generic "Unparsed tokens starting at 'P2'" warning. Any other shape (more
  words on the line, an Area B word, a data name) keeps that warning. Pinned by
  `tests/cobol/regression/test_paragraph_missing_period.py`.

### Unsupported verbs and recovery (`procedure_recovery.py`)

- Every COBOL verb has a registered parser. `UNSUPPORTED_VERBS` (the
  warn-and-discard path) holds only `EXECUTE`, `GOTO`, `RECOVER` -- verb-shaped
  words with no statement behind them in any dialect -- and produces the
  specific "Unsupported statement 'X'" warning; any other unparsed token gets the
  generic "Unparsed tokens starting at 'X' ... content dropped from the AST up to
  the next statement boundary" warning. Either way the tokens are skipped up to
  the next statement boundary in one pass, with one warning per dropped statement.
- GOTO is not reserved in IBM Enterprise COBOL (`UNRESERVED_KEYWORD_TYPES` in
  `statements/_utils.py`): the data division accepts it as a data-name, and
  `ProcedureDivisionParser._retype_declared_keywords` retypes a declared GOTO
  to IDENTIFIER for the procedure division (only when the program declares
  one of those words, `_UNRESERVED_WORDS`: the walk to the end of the token
  stream ran once per program unit, N squared for N stacked programs, #197). An undeclared GOTO keeps
  `TokenType.GOTO`, a boundary by type only (it is not in the value-based
  `STATEMENT_KEYWORDS`), and gets the unsupported-statement warning
  (CORPUS-C2). The data-name may sit on the line after its level number
  (`77` / `GOTO PIC X`, META-C8).
- `wrap_unexpected` turns an unexpected exception from a statement parser into
  a `ParseError`; a `RecursionError` (nesting past Python's limit, re-raised by
  `try_parse_nested_statement`, #375) reads "Statement nested too deeply to
  parse ... the statement starting here was dropped".
- `STRAY_MARKERS` lists the control-flow words and scope terminators (`ELSE`,
  `WHEN`, `THEN`, `END-IF`, `END-PERFORM`, ..., `END-RECEIVE`) that may be left
  over at statement level; they are skipped without a warning.
- A verb word must also be in `_utils.STATEMENT_TOKEN_TYPES` /
  `STATEMENT_KEYWORDS`, or a period-less predecessor's operand loop swallows it
  before recovery ever sees it -- see [statements.md](statements.md).

## See also

- [../parser.md](../parser.md) — routing page for the parser files
- [orchestration.md](orchestration.md) — `CobolParser`, the pipeline, multi-unit programs
- [statements.md](statements.md) — statement dispatch, shared helpers, boundary invariants
- [../ast-models.md](../ast-models.md) — `CobolDataItem`, `OccursClause`, `SelectStatement` fields
- [../lexer.md](../lexer.md) — `LEVEL_NUMBER`, `COMMENT_ENTRY`
- [history](../history/parser.md) — archived dated notes behind these rules

2026-12-09 (bug hunt 1209): EXECUTE, RECOVER, COMMIT and ROLLBACK declared as data names stay names (the statement registry takes them as verbs only where no such item is declared); the OS/VS `ON n` statement guards its statements.

2026-12-10 (bug hunt 1210): `procedure_boundaries.is_section_marker` requires a valid procedure name followed (past noise) by a non-literal `SECTION` keyword (`is_paragraph_or_section_start` and `is_not_a_header` likewise reject string literals spelled `"SECTION"`), preventing `DISPLAY "SECTION".` / `MOVE "SECTION" TO X.` from opening bogus sections. `DataItemClauseParser._picture_clause` passes non-default `CURRENCY SIGN` definitions on `$` (e.g. `CURRENCY SIGN IS 'USD ' WITH PICTURE SYMBOL '$'`) to `PictureClause` so byte length is widened properly.
