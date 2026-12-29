---
type: Module
title: Division parsers
description: The IDENTIFICATION / ENVIRONMENT / PROCEDURE division parsers in src/lucille/cobol/parsers/divisions/ (with DATA DIVISION split into data-division.md) -- factory/base, shared division rules, SELECT and SPECIAL-NAMES, PROCEDURE DIVISION dispatch loop, paragraph boundaries, and unsupported-verb recovery.
tags: [parser, division, procedure-division, select, special-names, identification, environment]
timestamp: 2026-12-23T00:00:00Z
---

# Division parsers

`src/lucille/cobol/parsers/divisions/` holds one parser per COBOL division,
created by `DivisionParserFactory` and driven by `CobolParser.parse_program()`
(see [orchestration.md](orchestration.md)). Each extends `BaseDivisionParser`;
the big ones delegate to collaborator modules (`environment_*.py`, `data_*.py`,
`procedure_*.py`). DATA DIVISION details live in
[data-division.md](data-division.md); individual statement parsers live in
[statements.md](statements.md).

## Contents

- [Files](#files)
- [Shared division behaviour](#shared-division-behaviour)
- [IDENTIFICATION DIVISION](#identification-division)
- [ENVIRONMENT DIVISION](#environment-division)
- [DATA DIVISION](#data-division)
- [PROCEDURE DIVISION](#procedure-division)
- [See also](#see-also)

## Files

| File | Division / role |
|------|-----------------|
| `factory.py` | `DivisionParserFactory` (`register_parser` / `get_parser` / `find_parser` / `parse_division`), `DivisionType` enum (IDENTIFICATION, ENVIRONMENT, DATA, PROCEDURE) |
| `base.py` | Base division parser with error recovery and `PROCEDURE DIVISION USING`/`RETURNING` header parsing (`_parse_procedure_header_clauses`, `_consume_division_period`) |
| `identification.py` | IDENTIFICATION DIVISION (`PROGRAM-ID`, `CLASS-ID`, `METHOD-ID`, `FUNCTION-ID`, comment-entries via `_consume_comment_entry_lines`) |
| `environment.py` | ENVIRONMENT DIVISION — division scan + AST node; delegates sections/SELECT to `environment_*.py` |
| `environment_sections.py` | `ConfigurationSectionParser` (`CONFIGURATION SECTION` via `_at_stop` / `_collect_config_paragraph_tokens` / `_build_configuration_result`, `SPECIAL-NAMES` with `_peek_symbolic_names` / `_peek_symbolic_ordinals` / `_apply_symbolic_alphabet`, `REPOSITORY`) and `InputOutputSectionParser` (`INPUT-OUTPUT SECTION`, `FILE-CONTROL`, `I-O-CONTROL`) |
| `environment_select.py` | `SelectClauseParser` — SELECT statement (`_parse_select_header`, `_dispatch_select_clause`) and `create_select_statement_node` (`_apply_select_keys_and_status`, `_apply_select_attributes`) -> `SelectStatement` |
| `data.py`, `data_clauses.py`, `data_file_description.py`, `data_report_description.py`, `data_special_entries.py` | DATA DIVISION — see [data-division.md](data-division.md) |
| `procedure.py` | PROCEDURE DIVISION — paragraph/section dispatch loop (`_ProcedureState`; `_ends_procedure_unit`, `_take_declaratives_marker`, `_open_section`, `_parse_loose_statement`, `_parse_named_paragraph` via `_parse_matched_statement` / `_handle_unmatched_paragraph_token`), `ParseContext` attachment, AST node, shared `StatementParserRegistry` cache; delegates to `procedure_*.py` |
| `procedure_registry.py` | `create_statement_registry()` — registers all 72 statement parsers in first-match priority order (pinned by `tests/cobol/unit/test_procedure_registry_dispatch_order.py`; every parser needs a fixture in `tests/cobol/unit/statement_drops/`) |
| `procedure_boundaries.py` | `is_paragraph_or_section_start` (using `_follows_header_terminator` / `_paragraph_starts_after_period`) / `is_section_marker` / `is_statement_keyword` / `is_leftover_word` / `is_not_a_header` / `is_header_missing_period` lookahead predicates |
| `procedure_recovery.py` | `StatementRecoveryHandler` — unsupported-statement warnings, `FAIL_FAST`/`COLLECT_ALL` error recording, stream resynchronization; owns `STRAY_MARKERS` / `UNSUPPORTED_VERBS` (aliased on `ProcedureDivisionParser`) |

## Shared division behaviour

- **Warnings.** `BaseDivisionParser.host` is set by the division loop
  (`parser.py`) so every division parser reaches the host warning channel. The
  DATA clause loop's fallback emits `"Unparsed token ... in data item"` for any
  dropped meaningful token (skipping NEWLINE / WHITESPACE / COMMENT /
  CONTINUATION), symmetric with ENVIRONMENT's `_warn_dropped_select_token`.
- **A header ends an entry whose period was left off** (IBM: `"a period was
  assumed before ..."`), emitting a `"missing its terminating period: a period
  was assumed before '<header>'"` warning and leaving the header unconsumed. The
  SELECT loop stops at another `SELECT`, `FILE-CONTROL` / `I-O-CONTROL`, any
  `<word> DIVISION`, and any ENVIRONMENT / DATA `<word> SECTION`
  (`_entry_ending_header`); data-item and level-88 loops stop at any DIVISION
  token, a DATA DIVISION `<word> SECTION`, and `FD` / `SD` / `RD`
  (`data_entry_ending_header` in `data_clauses.py`). Section words require the
  following `SECTION` (`FILE` lexes as `FILE_SECTION` even in `FILE STATUS`).
  Fixes #559 (period-less SELECT eating `DATA DIVISION`, or period-less data item
  swallowing `LINKAGE SECTION.`).
- **Container locations.** Each `CobolSection` / `CobolParagraph` stores its
  *own* header token location, never the division's `start_location`:
  `environment.py` (`_parse_configuration_section`, `_parse_input_output_section`,
  `_parse_file_control_paragraph`), `data.py` (`_parse_section`), and
  `procedure.py` (`section_info.get("location", start_location)`). Pinned by
  `tests/cobol/regression/test_section_location_tracking.py`.
- **`I-O-CONTROL` entries** land in INPUT-OUTPUT section metadata `io_control`,
  one `{clause, text, line}` per `RERUN` / `SAME` / `MULTIPLE FILE` / `APPLY`
  entry (`_parse_io_control_paragraph`). `SAME` entries also carry `area`
  (`RECORD` / `SORT` / `SORT-MERGE`, or `""` for plain `SAME AREA`) and
  upper-cased `files`, read by `analysis._files.same_record_area_groups()` so
  constant folding and lineage alias `SAME RECORD AREA` records (#497). Pinned by
  `tests/cobol/unit/analysis/test_io_facts.py`,
  `tests/cobol/unit/analysis/const_fold/test_regressions.py`, and
  `tests/cobol/unit/analysis/test_field_lineage.py`.
- **`PROCEDURE DIVISION USING` / `RETURNING`.** `BaseDivisionParser.parse()`
  reads header tokens to `.`: bare parameter names populate `using_parameters`
  (entry interface for `LinkageChecker`), and `using_parameter_modes: dict[str,
  str]` tracks `"REFERENCE"` (default) / `"VALUE"` carrying forward across
  subsequent names (`BY` is a connector; backs `PASSING_MODE_MISMATCH` in
  [../analysis.md](../analysis.md)). `RETURNING x` lands in
  `returning_parameter`, not `using_parameters`.
- **OO unit markers.** Every division loop stops at OO unit boundaries handled by
  `CobolParser` ([orchestration.md](orchestration.md)): identification
  (`_at_oo_unit_start`), ENVIRONMENT / `ConfigurationSectionParser._at_stop`
  (class `REPOSITORY` before `FACTORY.`), and `ProcedureDivisionParser`
  (`METHOD-ID` / `_OO_UNIT_END_WORDS`).
- **`REPOSITORY`.** `ConfigurationSectionParser._repository_paragraph` stores
  CONFIGURATION metadata `repository`: `{"functions": [{"name",
  "external_name"}], "intrinsic": [...], "all_intrinsic": bool, "classes":
  [{"name", "external_name"}]}` (`FUNCTION name [AS literal]`, `FUNCTION ...
  INTRINSIC`, `CLASS name IS 'java.X'`). Read via `CobolProgram.repository()` /
  `user_function_names()`. Pinned by `tests/cobol/unit/test_function_id.py`.
- **Layout between keywords.** Every lookahead for the next word steps past
  NEWLINEs (`_skip_newlines`, `peek_past_noise`); bare `peek(1)` breaks on line
  breaks. Sites: 88/66 names, `VALUES ARE`, FD/SD/RD names, DATA EXEC SQL, `END
  DECLARATIVES`, `_SpecialNamesReader.word(n)`, `OBJECT REFERENCE`. Pinned by
  `tests/cobol/regression/test_keyword_line_breaks.py`.

## IDENTIFICATION DIVISION

- **Comment-entries verbatim.** `_parse_clause_value` joins consecutive
  `COMMENT_ENTRY` tokens ([../lexer.md](../lexer.md)) with one space, dropping
  only the entry's closing period (`AUTHOR. J. SMITH, O'NEIL.` -> `"J. SMITH,
  O'NEIL"`). An unterminated entry not in Area A falls through to the
  token-collection loop so loosely indented entries still stop at the next
  division header.
- **`PROGRAM-ID`.** `_parse_program_id` consumes optional `.`, repeatable `[IS]
  INITIAL | COMMON | RECURSIVE`, and optional `PROGRAM`; attributes land in
  `program_attributes` and `CobolProgram.program_attributes` / `.is_recursive`.
- **`CLASS-ID` / `METHOD-ID`.** `CLASS-ID[.] name [INHERITS [FROM] name]` and
  `METHOD-ID[.] name` are accepted in the `PROGRAM-ID` slot (`unit_kind` =
  `"CLASS"` / `"METHOD"`, `inherits`, `program_id` set to the class/method name).
  `parse_class_id_clause` / `parse_method_id_clause` are static for reuse by
  `CobolParser._handle_oo_unit_marker`.
- **`FUNCTION-ID`.** `FUNCTION-ID[.] name [AS literal] [.]` (Enterprise COBOL
  6.4) sets `unit_kind = "FUNCTION"` and `external_name` (unquoted `AS` literal
  or `None`, key present only on FUNCTION units). `END FUNCTION` ends a unit
  everywhere `END PROGRAM` does (procedure loop, `bare_end_starts_at_end_clause`,
  READ's `NOT AT END`).
- **Header omitted.** `parse_headerless` parses from a bare `PROGRAM-ID` /
  `FUNCTION-ID` (`header_omitted = True`; see [orchestration.md](orchestration.md)).
  Both the PROCEDURE statement loop and DATA DIVISION's `_at_unit_boundary` break
  at `PROGRAM-ID` / `FUNCTION-ID` / `END PROGRAM|FUNCTION`.

## ENVIRONMENT DIVISION

### SELECT (`environment_select.py`)

- Captures `ALTERNATE RECORD KEY` (repeatable, `WITH DUPLICATES`), `PADDING
  CHARACTER`, `RESERVE n AREAS`, `SHARING WITH`, `LOCK MODE` (`LOCK ON` / `WITH
  ROLLBACK`), `PASSWORD`, `RECORD DELIMITER` (disambiguated from `RECORD KEY`),
  and second VSAM `FILE STATUS` onto `SelectStatement`. `assign_device_type`
  captures device words and IBM `UT-` / `UR-` / `DA-` prefixes. Unknown tokens
  warn `"Unparsed token ... in SELECT"` instead of silently consuming.
- **`ASSIGN` stops at `_SELECT_CLAUSE_KEYWORDS`**, including `STATUS` (bare
  `STATUS [IS] x [y]` without `FILE`), `SEQUENTIAL`, `INDEXED` (optional
  `ORGANIZATION IS`), `LINE SEQUENTIAL` (lookahead), and `RELATIVE` only before
  `KEY` (`_next_word`).
- `ASSIGN USING data-name` records both `assign_to` and
  `SelectStatement.assign_using` (counted as a use by
  `UnusedVariableAnalyzer._file_control_references`).
- `RECORD KEY` / `ALTERNATE RECORD KEY` with `OF`/`IN` qualifiers:
  `_consume_qualifiers` fills `record_key_qualifiers` / alternate key
  `qualifiers` (innermost first), keeps the bare key name, and preserves
  `WITH DUPLICATES`.
- Sub-parsers (`ORGANIZATION` / `ACCESS` / `RECORD KEY` / `RELATIVE KEY` /
  `FILE STATUS`) skip line breaks (`_try_consume_word`). Separator `,` / `;`
  (`_is_separator`, `_skip_select_separators`) are skipped inside `ASSIGN` and
  before the second `FILE STATUS` variable.
- Tests: `tests/cobol/regression/test_select_optional_organization_word.py`,
  `tests/cobol/unit/test_environment_division_parser.py`.

### SPECIAL-NAMES (`environment_sections.py`)

- `ConfigurationSectionParser._parse_special_names_paragraph` delegates to
  `_SpecialNamesReader`: `read()` dispatches one clause per step via
  `_CLAUSE_READERS` (`CURRENCY`, `DECIMAL-POINT`, `CLASS`, `ALPHABET`,
  `SYMBOLIC`), then mnemonic-name clauses, `.`, `XML-SCHEMA`, skipping unknown
  words.
- IBM writes `SPECIAL-NAMES` as one sentence, so operand collection stops at
  `at_clause_start()` (`_SPECIAL_NAMES_CLAUSES`, `name IS` / `name ON|OFF
  STATUS`, `.`) and the paragraph ends at `_CONFIGURATION_PARAGRAPHS` (so a
  following `REPOSITORY.` `CLASS` entry is not read as a SPECIAL-NAMES class).
- `_entry_operand` / `_xml_schema_word` refuse `.`, clause keywords, paragraph
  headers, and `_next_entry_start` (a token before `IS`, or an environment-name
  before `ON`/`OFF`), so `C01 IS CLASS HEX ...` and `C01 IS C02 IS P2` keep both
  entries.
- **Mnemonic names** (`implementor-name [IS] mnemonic-name [ON|OFF STATUS IS
  cond]`) land in `special_names["mnemonic_definitions"]` (`environment_name`,
  `mnemonic_name`, optional `on_status`/`off_status`; name-less `UPSI-0 ON
  STATUS IS x` accepted). `IS` is optional only after `_ENVIRONMENT_NAMES`
  (`C01-C12`, `CSP`, `S01-S05`, `SYSIN`/`SYSIPT`, `SYSOUT`/`SYSLIST`/`SYSLST`,
  `SYSPUNCH`/`SYSPCH`, `CONSOLE`, `UPSI-0..7`, `AFP-5A`).
- Other metadata: `symbolic_characters` (`[{name, ordinal, alphabet}]`, IS/ARE
  optional), `currency_signs` (`[{sign, picture_symbol}]`, every clause;
  `currency_sign` keeps last-wins), `CLASS` / `ALPHABET ... FOR
  ALPHANUMERIC|NATIONAL` (with parallel token kinds in CONFIGURATION section
  metadata `special_names_operand_kinds` via `_SpecialNamesReader.operand_kinds()`
  so formatters distinguish integer ordinals from quoted digit literals without
  changing the `special_names` dict shape). Separator `,` / `;` are in
  `_NOISE_TYPES` and skipped.
  `DECIMAL-POINT IS COMMA` is honoured with no warning ([../lexer.md](../lexer.md)).
- Tests: `tests/cobol/regression/test_special_names_clause_boundaries.py`,
  `tests/cobol/unit/test_special_names.py`,
  `tests/cobol/regression/test_optional_keyword_forms.py`.

## DATA DIVISION

Full reference for `data.py`, `data_clauses.py`, `data_file_description.py`,
`data_report_description.py`, and `data_special_entries.py` lives in
[data-division.md](data-division.md).

### FD / SD entries

Level-01 items under an `FD` / `SD` carry `fd_file_name`, `fd_clauses`, and
`fd_record_type` (`"FD"` or `"SD"`); see
[data-division.md#fd--sd-entries](data-division.md#fd--sd-entries) for the
`RECORD`-word disambiguation and `_level_starts_record` guard.

## PROCEDURE DIVISION

### Dispatch loop (`procedure.py`)

- Each token is a paragraph/section header (`is_paragraph_or_section_start`), a
  statement (registry first-match), or recovery (`procedure_recovery.py`).
- Calls `mark_top_level_statement` before each top-level dispatch (see
  [statements.md](statements.md#clause-and-handler-bodies)).
- EOF exits explicitly so the `"unknown token -> new paragraph"` fallback never
  creates a phantom `""` paragraph. A zero-statement paragraph named `.` or `""`
  at AST end is the fingerprint of an unconsumed `.` or EOF.
- **Bare period in top loop** (#503): statements before the first paragraph
  header (or at section start) are dispatched from the top loop; a trailing `.`
  left by `EXEC` / `EVALUATE` / `CALL` (or doubled `..`) is consumed rather than
  opening a paragraph named `.`. Pinned by
  `tests/cobol/regression/test_implicit_paragraph_trailing_period.py`.
- **Duplicate section names:** a second `NAME SECTION.` continues the existing
  section, records `CobolSection` metadata `duplicate_header_lines`, and warns
  `"Section 'NAME' is defined again"`. Pinned by
  `tests/cobol/regression/test_duplicate_section_name.py`.
- **`DECLARATIVES.` / `END DECLARATIVES.`** are consumed as markers (no
  pseudo-paragraphs); sections between them get `declarative=True`
  (`CobolSection.is_declarative`).
- `_collect_known_data_names` (`ParseContext.known_data_names`),
  `_collect_condition_names` (`ParseContext.condition_names`), and
  `_collect_known_file_names` (`ParseContext.known_file_names`, GEN-C1) are
  computed once per parse and threaded to statement parsers for H9 paragraph
  boundary detection ([statements.md](statements.md)) and bare data-name
  abbreviated relations (#562).

### Paragraph and section boundaries (`procedure_boundaries.py`)

- `is_paragraph_or_section_start` accepts all-digit procedure names (`1000.`) via
  `_is_procedure_name_token` and looks past NEWLINEs for `.` or `SECTION`
  (`2000-SEND-MAP\n.`, pinned by
  `tests/cobol/regression/test_header_period_on_next_line.py`).
- `is_section_marker` requires a valid procedure name followed (past noise) by a
  non-literal `SECTION` keyword (`is_paragraph_or_section_start` and
  `is_not_a_header` likewise reject string literals spelled `"SECTION"`, so
  `DISPLAY "SECTION".` / `MOVE "SECTION" TO X.` never open bogus sections) and
  exempts `EXIT` so `EXIT SECTION.` is a statement (#382).
- Unreserved verb words without a `TokenType` followed by `.` (`FREE.` /
  `ALLOCATE.`) resolve as statements (`is_statement_keyword` checks
  `STATEMENT_KEYWORDS`), so the parser reports the missing operand. Before any
  paragraph header, statement verbs match by token type as well as value so
  legacy verbs (`EXAMINE`) are statements there too (META-C6).
- **Leftover words (`is_leftover_word`).** True for a name following statement
  content on the same line with no period (`STOP RUN 33.`), for an Area B word
  opening a line after a non-period in fixed format (`STOP\n ERROR.`, META-C10),
  or for any scope terminator (`END-DISPLAY\n.`, META-C12). Never true before
  `SECTION`. `_drop_leftover_word` warns `"Unparsed tokens"` and consumes it so
  subsequent statements stay in the current paragraph. Pinned by
  `tests/cobol/regression/test_leftover_word_not_a_paragraph.py` and
  `tests/cobol/regression/test_harness_split_lines_findings.py`.
- **Not a header (`is_not_a_header`).** True when the next meaningful word is
  neither `.` nor `SECTION` (`GIVING 2.`, `$DISPLAY 'X'`); `_drop_leftover_word`
  warns once and resynchronizes at the next statement.
- **Header with no period (`is_header_missing_period`).** True for a procedure
  name alone on its line (Area A in fixed format), not a declared data/condition/
  file name, followed on the next line by a `STATEMENT_KEYWORDS` verb (`P2\n
  DISPLAY "A"`). Records error `"Paragraph name 'P2' has no period; ..."` (both
  recovery modes, never raised), consumes the name without opening a paragraph
  (#31, CORPUS-C5). Pinned by
  `tests/cobol/regression/test_paragraph_missing_period.py`.

### Unsupported verbs and recovery (`procedure_recovery.py`)

- Every real COBOL verb has a registered parser. `UNSUPPORTED_VERBS` holds only
  `EXECUTE`, `GOTO`, `RECOVER` — producing `"Unsupported statement 'X'"` — while
  other unparsed tokens emit `"Unparsed tokens starting at 'X' ... content
  dropped from the AST up to the next statement boundary"`, skipping to the next
  boundary in one pass.
- **Declared unreserved verbs:** `GOTO` (`UNRESERVED_KEYWORD_TYPES` in
  `statements/_utils.py`) is accepted as a data-name (even on the line after its
  level number, META-C8); `ProcedureDivisionParser._retype_declared_keywords`
  retypes declared words (`_UNRESERVED_WORDS`) to `IDENTIFIER` only when the
  program actually declares one (avoiding O(N^2) scans across stacked programs,
  #197). Undeclared `GOTO` keeps `TokenType.GOTO` (boundary by type only,
  CORPUS-C2). Likewise `EXECUTE`, `RECOVER`, `COMMIT`, and `ROLLBACK` declared as
  data-names stay names (the statement registry matches them as verbs only when
  no such item is declared), and OS/VS `ON n` guards its statements.
- `wrap_unexpected` converts unexpected parser exceptions to `ParseError`;
  `RecursionError` (re-raised by `try_parse_nested_statement`, #375) reports
  `"Statement nested too deeply to parse ... the statement starting here was
  dropped"`.
- `STRAY_MARKERS` (`ELSE`, `WHEN`, `THEN`, `END-IF`, `END-PERFORM`, ...,
  `END-RECEIVE`) are skipped silently at statement level.
- Every verb word must also be in `_utils.STATEMENT_TOKEN_TYPES` /
  `STATEMENT_KEYWORDS` so period-less predecessors do not swallow it before
  recovery sees it ([statements.md](statements.md)).

## See also

- [data-division.md](data-division.md) — DATA DIVISION sections, FD/SD/RD,
  REPORT SECTION, data-item clauses, level-88/66
- [../parser.md](../parser.md) — routing page for the parser files
- [orchestration.md](orchestration.md) — `CobolParser`, the pipeline, multi-unit
  programs
- [statements.md](statements.md) — statement dispatch, shared helpers, boundary
  invariants
- [../ast-models.md](../ast-models.md) — `CobolDataItem`, `OccursClause`,
  `SelectStatement` fields
- [../lexer.md](../lexer.md) — `LEVEL_NUMBER`, `COMMENT_ENTRY`
- [../history/parser.md](../history/parser.md) — archived dated notes behind
  these rules
