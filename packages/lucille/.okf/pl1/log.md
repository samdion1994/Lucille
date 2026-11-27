# OKF Bundle Update Log

> **Archive, closed 2026-11-25.** Add no new entries: describe current behaviour
> on the topic page; the commit messages and `packages/lucille/CHANGELOG.md`
> (release-please) record what changed and when. The pre-commit hook no
> longer accepts a log entry in place of a page.

## 2026-11-25 (`_walk_tokens` split)

* `PL1Parser._walk_tokens` (McCabe 73) is now a `_TokenWalk` class with one method per statement kind, dispatched through `_KEYWORD_STEPS`, plus `PL1Parser._resolve_calls` for the passes after the walk. No behaviour change: the ASTs, errors and warnings of 310 test and sample sources are identical in both recovery modes. Updated [parser.md](parser.md) "Statement Dispatch".

## 2026-11-25 (#377: the staleness map covers cli/ and plugins/)

* `tools/okf_maps/pl1.py` maps `src/lucille/pl1/cli/` to [cli.md](cli.md), `plugins/`, `_margins.py` and `_source_manager.py` to [parser.md](parser.md), and `src/lucille/pl1/__init__.py` to [index.md](index.md), so edits there now ask for their page. `tests/tools/test_shared_tools.py` checks that every module of a mapped language is covered.

## 2026-11-24 (T3: tests by feature)

* The issue-numbered test files are gone: `test_issue_220_scope.py`, `test_issues_47_48.py` (#48) and the scope tests of `test_issues_33_42.py` / `test_issue_fixes.py` are in `test_call_scoping.py`; `test_issue_51.py`, `test_issue_54_55.py` (#54, #63, #65) and the literal/condition tests in `test_call_arguments.py`; margins in `test_margins.py`; the rest in `test_parser.py` (#7-#31 classes, #41, #42, #55), `test_lexer.py`, `test_aliases.py` (#47, #58), `test_cli.py` (#39, #57), `test_batch.py`, `test_include_regression.py` (#34) and `test_function_ref_scoping.py` (#36). Older entries below name the old files. 458 tests before and after.

## 2026-11-24 (R12: plugins/core.py split)

* `lucille.pl1.plugins.core` split into `plugins/options.py` (`ErrorRecoveryMode`, `MemoryConfiguration`, `SerializationConfig`, `ParseStatistics`) and `plugins/errors.py` (`ParseError`, `LexerError`): `core` collided with the top-level `lucille.core`. The old path is a deprecated alias for one release (warns, returns the same object). `lucille.pl1` and `lucille.pl1.plugins` export the same names. Updated [parser.md](parser.md), [lexer.md](lexer.md), [ast-models.md](ast-models.md).

## 2026-11-24 (R15: shared AST base)

* `models/ast_base.py`: `ASTNode` subclasses `lucille.core.ast.ASTNode` and keeps only its shallow `equals`; `ValidationResult` and `ASTValidator` are `lucille.core.ast`'s. `find_all_by_type` returns a copy of its cached list (it returned the cache itself, which a caller could corrupt). Updated `ast-models.md`.

## 2026-11-24 (R15)

* **Removed `PluginManager`** (`plugins/core.py`, exported from `lucille.pl1`) without a deprecation period: the parser never consulted it and it warned when built since #69. Its test in `tests/test_frontend_contract.py` is gone. Updated `parser.md`.

## 2026-11-23 (#220)

* **The internal call filter respects scope** (`parser.py`; [gotchas.md](gotchas.md) §6, [parser.md](parser.md)): a CALL was dropped when any procedure or ENTRY anywhere in the file had its name, so `CALL UTIL` in `A` vanished from `deps` when a sibling `B` nested its own `UTIL`. `is_internal` now requires a procedure or ENTRY declaration visible from the call (`proc_decls`, which now also records ENTRY labels in the block containing their procedure); the #40 EXTERNAL shadowing check is unchanged. `_entry_variable_candidates` takes the same check, at the assignment or declaration. Tests: `tests/pl1/test_issue_220_scope.py` (4).

## 2026-11-22 (shared front-end contract, #69)

* `ParseResult` and `BatchResult` subclass `lucille.core.frontend`'s; `ParseStatistics`, `MemoryConfiguration` and `SerializationConfig` are the shared classes, re-exported from `plugins/core.py`. `PluginManager` (no users) is deprecated: building one warns. The memory fields of `MemoryConfiguration` warn (`DeprecationWarning`) when set. Updated `parser.md`. Tests: `tests/test_frontend_contract.py`.

## 2026-11-23

* **P4 shared flags (BREAKING, ships with the P4 release)** ([cli.md](cli.md)): the CLI builds its flags with `lucille.core.cli_flags`. New: `--format json` / `--json`, `-o/--output` on `parse` and `deps` (was `batch` only), `--config` / `--no-config` with a `[pl1]` config table (`error_recovery`, `margins`, `extensions`), `batch`'s `--glob`, `--exclude` and `-j/--jobs`. Changed: `--error-recovery` defaults to `collect-all` (a file with a skipped statement now exits 1 with a partial AST instead of 2 with `{}`); `--indent` rejects negative numbers; every message is `lucille pl1 <verb>: error|warning: ...` (was `Error: ...` / `Warning: ...`); `--extensions` uses core's `extension_list` (`_normalise_extensions` removed). Recovered parse errors keep exit 1 (documented under "Exit Code Summary"). Tests: `tests/pl1/test_cli_flags.py`; `test_error_recovery.py` and `test_entry_point.py` updated.

## 2026-11-22

* **One entry point:** `lucille.pl1.api.main(argv, prog) -> int` (no `SystemExit`) and `command_help()`; `api` also exports `PL1Parser`, `parse_files`, `BatchResult`. The pl1 CLI now reads its global flags (`--no-raw`, `--indent`, `--margins`, `--error-recovery`) before or after the subcommand, and runs `parse DIR` as `batch`, so the `lucille` controller's argv rewriting is no longer needed (it still works until the controller drops it). Fixed `lucille pl1 <verb> --help` printing the verb twice in its usage line. Flag names and defaults unchanged. Updated `cli.md`, `parser.md`, `testing.md`. Tests: `tests/pl1/test_entry_point.py`; three lines of `tests/cli/golden_commands.tsv`.

## 2026-11-21 (unused core package removed; BREAKING)

* **Removed `lucille.pl1.core`** (`TokenStream`, `StatementParserRegistry`, `IStatementParser`, `ITokenStream`, `ParseContext`, `ParserHost`, `ASTNodeFactory`, `TokenMismatch` & co.) and the never-used `IfStatementParser`, `DoStatementParser` and `SelectStatementParser`. `PL1Parser` filled a registry it never consulted; `_walk_tokens` calls each statement parser's `parse_from_tokens()` directly. The four names `lucille.pl1` exported (`TokenStream`, `StatementParserRegistry`, `IStatementParser`, `ITokenStream`) are gone without a deprecation period (Samuel's choice). The five statement parsers lose their `matches()` and `parse()` (which raised `NotImplementedError`). Updated `parser.md`, `gotchas.md`.

## 2026-11-21

* **Adopted lucille.core:** `SourceLocation` (`models/ast_base.py`, `lexer.py`) and `ErrorRecoveryMode` (`plugins/core.py`) are now the `lucille.core` classes, re-exported at the old paths; the lexer's copy, which lacked `__str__`, is gone. The CLI prints JSON through `lucille.core.output.emit` (so `--indent 0` gives one line, and `batch -o` writes UTF-8), and `batch` finds files with `lucille.core.discovery.iter_sources`, which skips hidden files and directories and sorts by POSIX path. Default extensions unchanged; line splitting unchanged. Updated `ast-models.md`, `lexer.md`, `parser.md`, `cli.md`, `testing.md`. Tests: `tests/pl1/test_core_adoption.py`.

## 2026-11-20

* **Error recovery review fixes:** a failed walker step restores the block stack and pending labels and resumes from where the step began (bounds-checked); a failed DO / SELECT / BEGIN / PROC / PACKAGE header gets a stand-in frame so its END does not close the enclosing group; a failing classification or alias pass restores the calls; `parse(error_recovery=)` lasts one parse and strings name modes; the CLI exits `1` for a partial AST and `parse` exits `2` (with `Error: failed to parse:`) when it gets no AST. cobol's agent adds a `partial-parse` caveat for lexer problems. Updated `parser.md`, `cli.md`, `testing.md`. Tests: `tests/pl1/test_error_recovery.py`.

## 2026-11-19

* **Parser timing and statistics snapshot (ported from cobol):** `ParseStatistics.start_timing()`/`end_timing()` use `time.perf_counter()` instead of `time.time()`, which ticks every ~16 ms on Windows, so a fast parse no longer reports 0.0 seconds. `ParseStatistics.copy()` returns an independent snapshot, and `PL1Parser._create_result()` uses it instead of `copy.copy()`. Updated `parser.md`, `testing.md`. Tests: `tests/pl1/test_parser.py::TestParseResult::test_parse_time_uses_perf_counter`, `tests/pl1/test_parser.py::TestParseStatistics`.
* **Review fixes:** a failed parse now calls `end_timing()`, so its time is recorded; `ParseStatistics` declares real dataclass fields (instances compare by value) and `copy()` is `dataclasses.replace` without the live start time. Tests: `test_a_failed_parse_records_its_time`, `test_statistics_compare_by_value`, `test_end_timing_on_a_snapshot_keeps_its_time`.
* **Error recovery implemented:** `ErrorRecoveryMode.COLLECT_ALL` now works. The `_walk_tokens` loop body runs under `try`; in COLLECT_ALL a failing statement is recorded (`"Parser error: <exc>; statement skipped"`, at its line and column) and the walk resumes at its `;`, and each pass after the walk runs through `_resolution_pass`, which records a failure and keeps its input. FAIL_FAST is unchanged (`ast=None`, one error). Lexer problems go to `result.warnings` instead of `warnings.warn` (`Lexer(source, warn=False)` in the parser; `Lexer.get_errors()` now records them). The CLI honors `--error-recovery` (default still `fail-fast`), prints warnings and the errors of a partial AST to stderr, and `parse --errors` adds a `warnings` key. Updated `parser.md`, `gotchas.md` §8 and §14, `lexer.md`, `cli.md`, `index.md`, `integration.md`, `testing.md`. Tests: `tests/pl1/test_error_recovery.py`.
* **Hang fixed:** a labelled ENTRY whose label is a keyword (`OPTIONS: ENTRY(A);`, `RETURNS : ENTRY`) made the walker loop forever: `parse_labelled_from_tokens` rejected non-`IDENTIFIER` labels and handed back the label position. It now accepts keyword labels (PL/I has no reserved words), and the walker always steps past `ENTRY`. Updated `parser.md`. Tests: `tests/pl1/test_error_recovery.py::TestKeywordLabelledEntry`.

## 2026-11-18

* **#65:** the lexer reads a `.` followed by a digit as the start of a decimal constant (`.5`, `.01`, `.5E2`) unless it directly follows a name or number character, so CALL arguments and nesting conditions no longer render `. 5`. Updated `lexer.md`. Tests: `tests/pl1/test_issue_54_55.py`.

## 2026-11-16

* **#63:** nesting conditions and CALL arguments keep a binary or imaginary suffix on its number (`1011B`, `3I`, `1.5E3B`, `2E+3I`, `101BI`); `_is_number_suffix` in `parsers/statements/_utils.py` replaces the exponent-only check. Updated `gotchas.md` §11. Tests: `tests/pl1/test_issue_54_55.py`.

## 2026-11-12

* **#60:** `parse_files` reports a decode failure (`errors="strict"`) or an unknown `encoding` as that file's `read_error` instead of losing the whole batch. Updated `parser.md`. Tests: `tests/pl1/test_batch.py`.
* **CI:** added `repo-meta/pl1/.github/workflows/ci.yml` (ruff, black, mypy, pytest on 3.10 and 3.13); `main` was cleaned of its 14 ruff findings, black drift and 3 mypy errors (`to_json(indent: int | None)`, typed CLI `deps` entry). Updated `index.md`, `testing.md`.
* **Packaging:** `license` is the SPDX string `AGPL-3.0-or-later` with `license-files`, and the deprecated license classifier is gone (setuptools drops the table form on 2027-02-18).

## 2026-11-09

* **#57:** `tokenize` blanks `++INCLUDE` / `-INC` source-manager records before applying margins, as `parse` does, so the dump no longer shows tokens the parser never reads. Updated `cli.md`. Tests: `tests/pl1/test_issues_57_58.py`.
* **#58:** an unaliased `DCL X ENTRY;` / `DCL X ENTRY EXTERNAL;` in an inner block shadows an outer `EXT('REALX')` alias (`scan_entry_aliases` now records it as `X -> X`), so no phantom `REALX` dependency. Updated `gotchas.md`. Tests: `tests/pl1/test_issues_57_58.py`.

## 2026-11-06

* **#54:** nesting conditions and CALL arguments render every gap-free two-character operator whole (`<=`, `>=`, `^=`, `¬=`, `^<`, `¬<`, `^>`, `¬>`, `<>`, `->`, `**`, beside #51's `||`), and keep a float constant with an exponent as one piece (`1.5E-3`, `5E2`). `_joins_previous` in `parsers/statements/_utils.py`. Updated `gotchas.md` §11. Tests: `tests/pl1/test_issue_54_55.py`.
* **#55:** `E1: E2: ENTRY;` records one `EntryStatement` per label prefix (same parameters, each at its own label), so `CALL E1` is internal, as #12 made it for `PROCEDURE`. Updated `ast-models.md`. Tests: `tests/pl1/test_issue_54_55.py`.

## 2026-11-05

* **#51:** a CALL / function-reference argument that is not one plain string literal keeps its string, bit and hex constants as coded (`S || 'x'`, `'0F'X`, `'q' || V`), the rendering #35 gives nesting conditions; `||` written without a gap renders as `||` (not `| |`) in arguments and nesting conditions. `literal_arguments` is unchanged. Shared renderer `render_tokens` in `parsers/statements/_utils.py`. Updated `gotchas.md`, `ast-models.md`, `design/pl1/interface-contract.md`. Tests: `tests/pl1/test_issue_51.py`.

## 2026-11-02

* **#47:** each FETCH loads what its own statement names: its static `TITLE('x')`, else the entry itself. A FETCH with no TITLE or `TITLE(variable)` no longer borrows another FETCH's title, and a CALL takes the title of the nearest FETCH before it (none when that FETCH has no static title; the first FETCH after it only when no FETCH precedes). Updated `ast-models.md`, `gotchas.md`. Tests: `tests/pl1/test_issues_47_48.py`.
* **#48:** a CALL of a parameter of the enclosing PROCEDURE or of an `ENTRY` statement is an entry-variable call even without a `DCL P ENTRY` (PL/I gives it the ENTRY attribute from context), so it is not a dependency. Updated `gotchas.md`. Tests: `tests/pl1/test_issues_47_48.py`.
* **#45:** function references honour block scoping: an inner data item, array or parameter shadows an outer ENTRY, and PROCEDURE / ENTRY header parameter lists are skipped. Updated `gotchas.md`. Tests: `tests/pl1/test_function_ref_scoping.py`.

## 2026-11-01

* **Open-issue sweep** (#33-#37, #39-#42): auto margins accept any printable sequence field (#33); CA Librarian `++INCLUDE` / Panvalet `-INC` are `IncludeDirective`s with `kind` (#34, `_source_manager.py`); nesting conditions keep string literals quoted with their suffix (#35); function references to declared ENTRY constants are `statement_type == "FUNCTION"` calls (#36); plain-name entry variables (VARIABLE / BASED / ENTRY parameters) are not dependencies, their `INIT` and assigned entries are reported with `entry_variable` (#37); `tokenize` applies margins and the CLI has `--margins` (#39); a block-local `ENTRY EXTERNAL` shadows a same-named internal procedure (#40); `ATTACH` is a call with `statement_type == "ATTACH"` (#41); built-in subroutines carry `is_builtin` and are not dependencies (#42). `declare_scanner.scan_entry_declarations` reads ENTRY / BUILTIN declarations, factored lists included. Updated `gotchas.md`, `ast-models.md`, `cli.md`, `design/pl1/interface-contract.md`. Tests: `tests/pl1/test_issues_33_42.py`.

## 2026-10-30

* **Preprocessor statements inside IF/ELSE** (bug-hunt carry-over, was draft #28): a `%PAGE;` / `%SKIP;` / `%INCLUDE M;` / `%DCL ...;` between an IF's THEN unit and its ELSE no longer ends the IF. `_walk_tokens` skips `%`-statements (`_skip_preprocessor_statement`, stopping at `%INCLUDE`/`%COPY` so the include is still recorded) and `_peek_next_meaningful` looks past them. Updated `gotchas.md`, `testing.md`, `index.md`. Tests: `tests/test_nesting.py::TestPreprocessorStatementsInIf`.
* **Parser state leaking between results** (was #24): `_create_result()` handed every `ParseResult` the parser's own `ParseStatistics`, so reusing one parser rewrote earlier results' statistics, and `parse_file()` on an unreadable file kept the previous parse's errors. Each result now gets a copy and the unreadable-file path resets state (`_reset_state()`). Updated `parser.md`. Tests: `tests/test_parser.py::TestParseResult`.

## 2026-10-28

* **All open bug-hunt issues fixed** (#7, #8, #9, #10, #11, #12, #14, #15, #18, #21, #22, #23, #25, #29, #30, #31):
  - Lexer: `%XINCLUDE` is an include (#7); `--` is no longer a line comment (#11).
  - `_margins.py`: `margins="auto"` (default) applies MARGINS(2,72) to sequence-numbered source; explicit `(l, r)` or `None` override (#9, option b).
  - Walker (`parser.py`): `_Frame` stack with labels and block scopes; `CALL`/`FETCH`/`IF`/`ELSE`/`DO`/`SELECT`/`END`/`OTHERWISE` only where a statement begins, with `_unit_starts` for WHEN arms and ON-units (#10, #14, #29); BEGIN / PROC / PACKAGE frames; `END label` multiple closure (#10); `OTHER` abbreviation (#15); multiple label prefixes and `PACKAGE` (#12); GENERIC calls expand to members with `generic_name` (#30); EXTERNAL aliases are block-scoped (#22, option a).
  - Statement parsers: FETCH lists (#8); `CALL P->FN` / `X.Y` entry variables (#21, options c + a); `literal_arguments` and kept `''` argument (#25, option b); `ProcedureDecl.options_detail` (#18, option A) and `entry_names`.
  - CLI `batch`: relative `file_name`, stderr line and exit 1 per failed file, `-o` creates directories (#23); extensions without a dot (#31).
  - Docs: `gotchas.md` §2-§7, §9, §11, §12a-c, §14-§16; `lexer.md`; `cli.md`; `ast-models.md`; `testing.md` 207 -> 249; `index.md`; root `design/pl1/interface-contract.md`. Tests: `tests/pl1/test_issue_fixes.py`.

## 2026-10-13

* **`GENERIC ... WHEN` is not a SELECT arm**: `_walk_tokens` now opens a `WHEN` nesting context only where `_starts_statement` allows (the guard `ENTRY` already used; part of the fix proposed in issue #10). A `DCL G GENERIC (G1 WHEN (FIXED));` inside `DO ... END` no longer pushes a phantom arm that the `END` popped instead of the `DO`. Updated `gotchas.md` (§12a), `parser.md`, `testing.md`, `index.md`. Tests: `tests/test_nesting.py::TestSelectNesting::test_generic_when_is_not_a_select_arm`, `test_when_after_comment_still_opens_an_arm`.

## 2026-10-10

* **Repeated alias declarations**: `PL1Parser._resolve_aliases()` now resolves each CALL/FETCH against the nearest preceding EXTERNAL/TITLE declaration of its name (else the first following one) instead of a file-global map where the last declaration won and a real program was lost. Updated `ast-models.md`, `testing.md`, `index.md`. Tests: `tests/test_aliases.py::TestRepeatedDeclarations`.

## 2026-10-04

* **External-name aliases (#16)**: `DCL L ENTRY EXTERNAL('REALPGM')` and `FETCH L TITLE('DYNPGM')` now report the real program as well as the local alias. New `parsers/statements/declare_scanner.py`; `FetchStatement.title`; `external_name` / `local_name` on `CallStatement` and `FetchStatement`; `PL1Parser._resolve_aliases()` inserts a resolved twin after each aliased CALL/FETCH. Updated `ast-models.md`, `parser.md`, `integration.md`, `testing.md`, `index.md` and the root `design/pl1/interface-contract.md`. Tests: `tests/pl1/test_aliases.py`.

* **Audit against current code** (no code changes). Every claim re-checked against `src/lucille/pl1/`, `tests/pl1/` and `pyproject.toml`:
  - `index.md`: `BatchParser` does not exist → `parse_files()` / `BatchResult`; added License (AGPL-3.0-or-later), CI (none) and release rows; TokenType count 34.
  - `lexer.md`: `tokenize_pl1(source)` takes no filename; `Token` fields (`offset`, `line`, `column`); token values keep source case (the lexer does not upcase); `LexerError` is never raised (warnings instead); operators are `UNKNOWN`; `--` line comments; DECLARE is not parsed.
  - `parser.md`: `ParseResult` lives in `parser.py` (with `.warnings`, `.statistics`); `ParseError` has `.line_number`, not `.line`; `_errors.py` holds only `ParseError`; `PL1Program.procedures` is `list[ProcedureDecl]`; `ErrorRecoveryMode` is stored but never read; the registry is populated but `_walk_tokens` dispatches directly; DECLARE claim removed.
  - `ast-models.md`: wrong `MemoryConfiguration`/`SerializationConfig` keyword names (would raise `TypeError`); `PL1Procedure`/`IfStatement`/`DoStatement`/`SelectStatement` never instantiated; statements are not attached as children, so `get_all_statements()` returns `[]`; `to_json()` indent defaults.
  - `testing.md`: real layout (7 files, 178 tests incl. `test_include_regression.py`), per-file contents; markers declared but unused; no coverage floor (67%); no CI.
  - `cli.md`: `--stats` replaces the `statistics` key; `--no-raw` blanks rather than omits `raw_statement`; `--error-recovery` has no effect; `file_name` is the basename; real `tokenize` output format.
  - `integration.md`: broken `../../interface-contract.md` links; `PL1ErrorRecoveryMode` is a backend alias; `recovery_mode` value is `"collect_all"`.
  - `gotchas.md`: §1–§4 still true (EXEC SQL, ON, BEGIN, format detection); §10 was wrong (doubly-parenthesized WHEN conditions are not truncated); §8 now documents that error-recovery modes are a no-op; new: SQL `SELECT` leaks a nesting context (§1), BEGIN's `END` pops the enclosing context (§3), §13 never-built model classes, §14 lexer quirks.
  - Root `src/lucille/pl1/CLAUDE.md`, `src/lucille/pl1/README.md`, `design/pl1/interface-contract.md`: CLI examples, `BatchParser`, test layout, `PL1ErrorRecoveryMode` import corrected.

## 2026-09-26

* **`%INCLUDE` lists and quoted names**: `IncludeStatementParser.parse_all_from_tokens()` now returns one `IncludeDirective` per member of `%INCLUDE A, LIB(B), 'C';` (previously only the first member survived, and a quoted name produced nothing). Updated `ast-models.md`, `integration.md` and the root `design/pl1/interface-contract.md`. Tests: `tests/test_parser.py::TestIncludeExtraction`.

## 2026-06-28

* **Initialization**: Created `.okf/pl1/` bundle to replace `docs/okf/` as the conformant OKF knowledge base.
  - `index.md`: Bundle entry point with tech summary, pipeline, public API quick reference, and cross-cutting facts.
  - `lexer.md`: `Lexer`, `TokenType` (30+ types), fixed vs free format, EXEC SQL capture, gotchas.
  - `parser.md`: `PL1Parser`, `ParseResult`, `PL1Program` AST, nesting, error recovery, statement registry.
  - `ast-models.md`: `ASTNode` hierarchy, `PL1Program`/`PL1Procedure`/`PL1Block`, dependency extraction, `to_dict()` contract.
  - `testing.md`: 6 test suites, coverage floor, pytest markers, TDD workflow.
  - Content distilled from existing `docs/okf/` files.
