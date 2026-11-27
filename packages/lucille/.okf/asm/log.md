# OKF Bundle Update Log

> **Archive, closed 2026-11-25.** Add no new entries: describe current behaviour
> on the topic page; the commit messages and `packages/lucille/CHANGELOG.md`
> (release-please) record what changed and when. The pre-commit hook no
> longer accepts a log entry in place of a page.

## 2026-11-25 (#373)

* **A COPY member missing from the library warns** (`macros/expander.py`; [macros.md](macros.md), [cli.md](cli.md)): `_include` only set the invocation's reason, so `ParseResult.warnings` stayed empty and `lucille asm parse|deps` exited 0 with the member's statements absent. It now warns `COPY X at line N not expanded: member not found in the library` (`EXEC SQL INCLUDE X ...` for that form), so the CLI prints it and exits 1 (#156). No library configured: still quiet. Tests: `tests/asm/integration/test_macro_expansion.py` (+2, one extended), `tests/asm/unit/test_cli.py` (+1; three #226 tests now match the library warning as the first stderr line).
* Review follow-ups: a missing `EXEC SQL INCLUDE` member no longer warns (a DCLGEN library is separate from the macro library, so every DB2 program would have exited 1); a nested missing COPY names the member it sits in (`COPY INNER (in OUTER) at line 2`); the recursion and budget warnings name `EXEC SQL INCLUDE` for that form; `tests/asm/conftest.py` (new) and the e2e `ws` fixture clear `$HLASM_MACLIB_PATH`, so a developer's library cannot flip exit codes; the #226 CLI tests compare all of stderr again. Tests: `test_macro_expansion.py` (+2, one rewritten).

## 2026-11-25 (#377: the staleness map covers macros/)

* `tools/okf_maps/asm.py` maps `src/lucille/asm/macros/` to [macros.md](macros.md) and `src/lucille/asm/__init__.py` to [index.md](index.md), so an edit to the macro expander now asks for its page. `tests/tools/test_shared_tools.py` checks that every module of a mapped language is covered.

## 2026-11-24 (#333)

* **Macro library members get their code page detected** (`macros/library.py`; [macros.md](macros.md), [cli.md](cli.md)): `DirectoryMacroLibrary` defaulted to `encoding="utf-8"`, the one reader left forcing a codec after R8 (#281). An EBCDIC macro or COPY member decoded to replacement characters, which the expander took as found: nothing generated, no warning, exit 0. The default is now `None` (detect); `encoding` still forces one (constructor only). Review follow-up: decode warnings from a member now reach `ParseResult.warnings` via `MacroLibrary.take_warnings()` ([parser.md](parser.md)). Tests: `tests/asm/unit/test_macro_library.py` (+9).

## 2026-11-24 (R12: plugins/core.py split)

* `lucille.asm.plugins.core` split into `plugins/options.py` (`ErrorRecoveryMode`, `MemoryConfiguration`, `SerializationConfig`, `ParseStatistics`), `plugins/errors.py` (`ParseError`) and `plugins/result.py` (`ParseResult`): `core` collided with the top-level `lucille.core`. The old path is a deprecated alias for one release (warns, returns the same object). `lucille.asm` and `lucille.asm.plugins` export the same names. Updated [parser.md](parser.md).

## 2026-11-24 (R15)

* **Shared AST base and parse result** (`models/ast_base.py`, `plugins/core.py`, `parser.py`; [parser.md](parser.md)): `ASTNode` subclasses `lucille.core.ast.ASTNode` and `ParseResult` subclasses `lucille.core.frontend.ParseResult`. **Breaking**: `ParseResult(success=...)` is gone; `success` is computed (an AST and no errors), which is what the parser stored. The fields are keyword-only, so a positional call written for the old order fails instead of reading `success` as `ast`. `tests/asm/unit/test_cli.py` builds a result without it; `tests/test_frontend_contract.py` checks the subclass and the computed `success`. Updated [testing.md](testing.md).

## 2026-11-23 (#226)

* **A macro library path that is not a directory warns** (`cli.py`; [cli.md](cli.md)): `parse` / `deps` print `lucille asm <verb>: warning: --macro-path DIR is not an existing directory` for each such `--macro-path` entry (or, without `--macro-path`, `$HLASM_MACLIB_PATH entry DIR ...`), once per run, and exit 1 like any asm warning. `DirectoryMacroLibrary` skips an unlistable entry silently, so a mistyped path dropped every library macro and COPY member from a clean-looking run. Tests: `tests/asm/unit/test_cli.py` (+4).

## 2026-11-23 (#213)

* **A nested macro definition keeps its own sequence symbols** (`macros/expander.py`; [macros.md](macros.md)): `MacroDefinition` indexed the sequence symbols of every body statement, including those of an inner `MACRO` ... `MEND`. An outer `AGO .SKIP` could then jump to the inner `.SKIP`, reach the inner `MEND` and end the outer macro early, silently dropping the `CALL` it would have generated. The map now skips nested definitions, so the outer jump finds its own symbol, and a jump to an inner-only symbol leaves the call unexpanded ("undefined sequence symbol"). Tests: `tests/asm/integration/test_macro_expansion.py` (+2).

## 2026-11-22 (#200)

* **A non-ASCII letter in a conditional-assembly expression is an `ExpressionError`** (`macros/expressions.py`; [macros.md](macros.md)): the tokenizer took any Unicode letter (`str.isalpha()`) as a name start, then hit `assert` on the ASCII-only name pattern. The `AssertionError` escaped the expander's "leave unexpanded" handler, so fail-fast lost the whole AST with an empty message and collect-all reported an error. Now only ASCII letters and `@#$_` start a name, and anything else is `unexpected 'Ä' in ...`: the call is left unexpanded with a warning in both modes. Tests: `tests/asm/unit/test_macro_expressions.py` (+4), `tests/asm/integration/test_macro_expansion.py` (+2).

## 2026-11-22 (#149)

* **An unreadable file is a usage error** (`cli.py`; [cli.md](cli.md)): `parse` / `deps` catch `OSError` around the read and exit 2 with `lucille asm <verb>: error: cannot read <file>: <reason>`, instead of a `PermissionError` traceback with exit 1 (the code for "partial output"). `lucille pl1 tokenize` got the same fix. Tests: `tests/asm/unit/test_cli.py` (37 -> 40).

## 2026-11-22 (#156)

* **`lucille asm` reports parse warnings** (`cli.py`; [cli.md](cli.md)): `parse` and `deps` print each `ParseResult.warnings` entry as `lucille asm <verb>: warning: <file>: <message>` on stderr, `deps` adds `"warnings"` to each entry, and a warning makes the run exit 1 (FINDINGS). Before, `deps` dropped them: a macro left unexpanded hid the `CALL` it would have generated behind a clean-looking list and exit 0. Tests: `tests/asm/unit/test_cli.py` (33 -> 37).

## 2026-11-21

* **Bounded macro expansion work (issue #93)** ([macros.md](macros.md)): `ACTR` is clamped to `MAX_ACTR`, one parse runs at most `MAX_EXECUTED_STATEMENTS` body statements, and `SETC` / duplication results longer than `MAX_SETC_LENGTH` refuse the macro. Once the run budget is spent, later calls are left unexpanded with one warning (as for the generated-statement budget), and the ACTR overrun reason names the cap. Tests: `tests/asm/integration/test_macro_expansion.py` (4 new).

## 2026-11-23

* **P4 shared flags (BREAKING, ships with the P4 release)** ([cli.md](cli.md)): `parse` / `deps` build their flags with `lucille.core.cli_flags`: `--format json` (was rejected) and `--json`, `-o/--output`, `--indent` (now at least 0), `--macro-path` via `add_search_path`, and `--error-recovery` (default `collect-all`): a file with a statement that fails now gives a partial AST and exit 1 instead of no output and exit 2. Messages are `lucille asm <verb>: error: ...` (was `error: ...`, and `lucille asm <verb>: not yet supported for HLASM`). Tests: `tests/asm/unit/test_cli.py` (21 -> 33).

## 2026-11-22

* **asm has its own CLI** (`cli.py`, `api.py`; new [cli.md](cli.md), [parser.md](parser.md)): `lucille.asm.api.main(argv, prog) -> int` (no `SystemExit`) and `command_help()`, built from `lucille.cli.thin`'s asm verbs: `parse`, `deps` (same flags, output, messages and exit codes; checked against `thin` on 56 command lines), `lint` / `analyze` exit 2 as not yet supported. `api` also exports `MacroLibrary`. The controller still routes through `thin` until it calls `api.main`. Tests: `tests/asm/unit/test_cli.py`.
* **Adopted lucille.core** (`lexer.py`, `models/ast_base.py`, `plugins/core.py`; [lexer.md](lexer.md), [parser.md](parser.md)): `split_source_lines`, `SourceLocation` and `ErrorRecoveryMode` are now the `lucille.core` objects, re-exported at the old paths. Same behavior; `SourceLocation` is now a slotted dataclass. Tests: `tests/asm/unit/test_core_adoption.py`.

## 2026-11-19

* **`COLLECT_ALL` error recovery** (`parser.py`, `lexer.py`, `macros/expander.py`, `analysis/dependency_extractor.py`; [parser.md](parser.md), [lexer.md](lexer.md), [macros.md](macros.md), [deps.md](deps.md), [limitations.md](limitations.md) §1): the mode is now read. Per statement, a tokenize or build failure skips the statement, an expansion failure keeps it unexpanded, an extraction failure yields no dependency; each is a `ParseError` with its line and the result keeps the partial AST (`success=False`). `FAIL_FAST` unchanged. `parse_hlasm(recovery_mode=)`. Tests: `tests/asm/unit/test_error_recovery.py` (456 -> 479).

## 2026-11-12

* **`EXEC CICS LINK/XCTL/LOAD PROGRAM(...)` is a subprogram call** (issue #48, `analysis/dependency_extractor.py`, [deps.md](deps.md)): next to the unchanged `CICS` dependency, a `SUBPROGRAM_CALL` names the program (quoted literal, or a symbol resolved through a `DC` character constant with `resolved_from`).
* **Packaging**: `license` is the SPDX string `AGPL-3.0-or-later` with `license-files`; the deprecated license classifier is gone (setuptools drops the table form on 2027-02-18).

## 2026-11-09

* **SETA bitwise operators** (issue #45, `macros/expressions.py`, [macros.md](macros.md)): `evaluate(..., arithmetic=True)` / `evaluate_arithmetic()` make `NOT` a 32-bit complement and `AND`/`OR`/`XOR` bitwise, and read `SLA SLL SRA SRL`; used for `SETA`, subscripts, `ACTR` and computed `AGO`. `SETB`/`AIF` stay logical. `(NOT 0)` was 1, now -1. A negative SETA value is substituted without its sign, as HLASM does. Tests in `tests/asm/unit/test_macro_expressions.py` and `tests/integration/test_macro_expansion.py::TestSetaBitwise` (423 -> 454).

## 2026-11-01

* **Expansion budget** (`macros/expander.py`, [macros.md](macros.md)): `MAX_GENERATED_STATEMENTS` (100,000) now bounds a whole parse, not one call, so a macro that calls itself twice per level no longer hangs the parser (it ran 2**50 expansions). Duplicate expansion warnings are reported once. 3 tests in `tests/asm/integration/test_macro_expansion.py` (413 -> 416).
* **Macro expansion** (new `src/lucille/asm/macros/` package, new page [macros.md](macros.md)): macro calls are expanded before dependency extraction, from source definitions and a `MacroLibrary` (`macro_library=`, `macro_paths=`, `$HLASM_MACLIB_PATH`), with `SETx`/`AIF`/`AGO`/`ACTR`/`MEXIT`/`GBLx`/`LCLx`, sublists, `&SYSLIST`, `&SYSNDX`; `COPY` and `EXEC SQL INCLUDE` members are included from the same library. New `DependencyType.MACRO`, `DependencyNode.expanded_from`, `HlasmStatement.macro_origin`, `MacroStatement.invocation`, `HlasmProgram.macro_invocations`, `ParseStatistics.macros_expanded` / `statements_generated`; `lines_parsed` counts open code only. Dialect: `HLASM_CONDITIONAL_ASSEMBLY_OPS`, `IBM_SYSTEM_MACROS`, `IBM_SQL_PRECOMPILER_INCLUDES`. `limitations.md` §4 rewritten. `test_open_issue_fixes.py::TestMacroDefinitions`: a call of a source-defined macro now yields its body's dependencies. 296 -> 413 tests (`tests/asm/unit/test_macro_expressions.py`, `tests/asm/unit/test_macro_library.py`, `tests/asm/integration/test_macro_expansion.py`).
* **`EXEC SQL INCLUDE member` is a copybook dependency** (issue #40): `COPYBOOK` with `command="EXEC SQL INCLUDE"`, quotes stripped, `SQLCA`/`SQLDA` skipped; the `DB2_SQL` dependency stays. A quoted `COPY 'X'` member is unquoted too.

## 2026-10-31

* **PyPI distribution renamed `lucille.asm` -> `hlasm-parser`** (`pyproject.toml` `[project].name`, `release-please-config.json` `package-name`, the `publish-pypi` environment URL). The import package is still `lucille.asm`. The v0.2.0 and v0.2.1 uploads failed because the pypi.org pending trusted publisher is registered for `hlasm-parser`.

## 2026-10-28

* **All open bug-hunt issues fixed** (#12, #13, #14, #15, #16, #19, #21, #26, #33, #34, #35):
  - `lexer.py`: `split_source_lines()` splits on `\n`/`\r\n`/`\r` only (#15; `parser.py` uses it for `lines_processed`); `is_attribute_reference()` keeps `L'X`/`T'&P` from opening a literal (#14); conditional-assembly operands (`AIF`, `SETx`, `AGO`, `ACTR`) keep blanks inside parentheses (#21.4).
  - `parser.py`: statements grouped by contiguous token runs, `comment` filled from every record (#21.1, option b); `MACRO`…`MEND` bodies marked `in_macro_definition` (#13); first `END` ends the module, with a warning for statements after it (#19, option a); `RSECT`/`START` are sections and names are listed once (#16).
  - `dependency_extractor.py`: operands split outside parens/quotes and a keyword-only list (`SF=(E,L)`) names nothing (#12); `&` targets name nothing (#13); a bare `CALL` symbol is the entry name, the `DC` table serves only `EPLOC=` (#26/#33, option a); `DC` length truncation, `CA`/`CE`/`CU`, `L(n)`, zero duplication (#21.2, supersedes the 2026-10-15 carry-over patch); EXEC keyword is a whole word (#21.3) and `EXEC DLI` is `IMS` (#34).
  - `ibm_hlasm.py`: `LINKX`/`XCTLX`/`ATTACHX` (#35), `DLI_KEYWORD`.
  - Tests: `tests/asm/integration/test_open_issue_fixes.py`; `test_variable_resolution.py`, `test_exec_blocks.py`, `test_entry_points.py` updated for the changed behaviour. 258 -> 295 tests.

## 2026-10-13

* **Kept the uncovered paths from PR #3** (May edge-case suite): merged onto main, its 7 files added only three code paths main's suite missed: a label-only record, an empty continuation record (`lexer._parse_line()`), and an unlabelled `DC` skipped by the symbol table. Those became `tests/unit/test_lexer.py::TestSparseRecords` (2) and `test_variable_resolution.py::test_unlabelled_dc_is_not_a_symbol`. Coverage 98.31% -> 98.80%. `testing.md`, `index.md` and `src/lucille/asm/CLAUDE.md` 255 -> 258 tests.
* **`"copybook"` contract note checked against the backend** (PR #28 review): Landparty/backend `d8ac73d` does not route copybooks to `includes` yet; its adapter puts every dependency in `calls` and `HlasmExtractor` skips unknown `dep_type`s, so COPY members are dropped silently rather than mis-wired. `design/asm/interface-contract.md` and `integration.md` now say so. `testing.md` count for `test_parser.py` corrected to 21.
* **Section and program names upper-cased** (issue #18, `parser.py`): `csects`, `dsects` and a CSECT-derived `program_name` are upper-cased, so lowercase source (`main csect`) gives `MAIN`, matching the upper-cased dependency targets callers produce. They used to keep source case and never match a `CALL` edge.
* **Filename fallback is the stem** (issue #24, `parser._program_name_from_filename()`): with no labelled CSECT, `program_name` is the upper-cased basename without its extension (`/tmp/x/NONAME.asm` → `NONAME`) instead of the filename verbatim, which put absolute server paths into the backend's `program_info.name`. `parser.md`, `integration.md`, root `design/asm/interface-contract.md` updated; `testing.md` 236 -> 242 tests. Regression tests: `tests/asm/unit/test_parser.py`.
* **Merged main into the continued-comment fix** (PR #23): both branches counted from 206; combined suite is 242 tests (236 + 6). `testing.md`, `index.md` and `src/lucille/asm/CLAUDE.md` counts updated; `testing.md` per-file counts for `test_lexer.py` (28) and `test_parse_hlasm.py` (8) corrected.
* **COPY members reported as dependencies** (issue #20): new `DependencyType.COPYBOOK` (`"copybook"`); `DependencyExtractor._extract_copy_dep()` turns `COPY member` into a `DependencyNode` with `command="COPY"`, skipping `&variable` members. `design/asm/interface-contract.md` and `integration.md` gain the type and route it to `dependencies.includes`; `deps.md` detection flow updated; `testing.md` -> 255 tests (the merged suite collects 255; main's docs said 242). Tests: `tests/asm/integration/test_copy_members.py`.

## 2026-10-12

* **MQI / IMS entry-point tables completed** (`dialects/ibm_hlasm.py`): `IBM_MQI_CALLS` gains `MQSTAT` and the message-handle / message-property verbs (`MQCRTMH`, `MQDLTMH`, `MQSETMP`, `MQINQMP`, `MQDLTMP`, `MQBUFMH`, `MQMHBUF`), 17 -> 25; `IBM_IMS_ENTRY_POINTS` gains `AIBTDLI` (AIB interface) and `AERTDLI` (ODBA), 5 -> 7. A `CALL` to any of them used to be a `SUBPROGRAM_CALL` to a program of that name. `deps.md` updated; `testing.md` 206 -> 236 tests. Regression tests: `tests/asm/unit/test_entry_points.py` (`test_status_and_message_handle_verbs_are_mq`, `test_aib_and_odba_interfaces_are_ims`).

## 2026-10-11

* **Continued comment field glued onto operands**: once a record's operand field has ended at a blank (no trailing comma, not at column 71, not inside a literal), its continuation records are comment only; `_parse_line()` used to append their column-16 text to the operands, so `CALL PGMA` with a continued comment became a dependency on `PGMAAND`. New `lexer._operands_continue()`. `lexer.md` updated; `testing.md` 206 -> 212 tests. Regression tests: `tests/unit/test_lexer.py::TestContinuedCommentField` (5), `tests/integration/test_parse_hlasm.py::TestContinuedCommentDependency`.

## 2026-10-10

* **EXEC word split at column 71**: an `EXEC CICS` / `EXEC SQL` word or literal that runs into column 71 and resumes in column 16 of the continuation record is rejoined without a blank (`lexer._parse_line()`). It used to gain a phantom blank: `LENGT H(100)`, `'ABCDEFG HI'`, and a verb split at the boundary gave `command` `EXEC CICS RETU`. `lexer.md` updated; `testing.md` 203 -> 206 tests. Regression tests: three new `tests/asm/unit/test_exec_operands.py` cases.

## 2026-10-04

* **Audit against current code** (no code changes). Re-checked every concept file against `src/lucille/asm/`, `tests/asm/`, `pyproject.toml` and `repo-meta/asm/.github/workflows/ci.yml`:
  - `index.md`: lexer bullet still said "per-line tokenization (no continuation merging)" — continuation records have been merged since 2026-09-20 (`ea94e95`); 7 → 8 emitted token types; 169 → 203 tests; added License (AGPL-3.0-or-later), CI and release rows.
  - `lexer.md`: 8 token types are emitted (only `SEQUENCE_NUMBER` is not); `BLANK_COMMENT` covers `.*` too.
  - `parser.md`: `RSECT` is **not** treated as a CSECT (not collected, does not name the program); `MacroStatement` is built only for `EXEC`, every other macro is a `MachineInstruction`; statement/dependency `location.column` is always 1; `parse(None)` now returns `success=False` (fixed `54dfa23`).
  - `deps.md`: `get_dependencies()` returns the list stored by `parse()`, it does not call the extractor; EXEC dependencies have `target` `"CICS"` / `"SQL"`; JSON example column 10 → 1; assembler `EXEC SQL` has no `END-EXEC`; directive count 29 → 30; stale `MQSTAT` note; `V`-con / `EXTRN` not read; macro-definition bodies scanned inline; `.*` fix cross-referenced.
  - `limitations.md`: all four limitations still real. §4 described the opposite of the code — `MACRO`…`MEND` bodies **are** scanned as inline code (a `CALL &PGM` in a body yields a phantom `&PGM` dependency), invocations are not expanded; rewritten with a workaround. §3: BALR has no explicit skip branch, it falls through; added V-con/EXTRN.
  - `testing.md`: 203 tests in 13 files (new `test_exec_operands.py`, `test_phantom_dependencies.py`, `integration/test_exec_blocks.py`), the "1 failing test" note is obsolete (fixed 2026-09-20), coverage 97.83%, `slow`/`contract` markers declared but unused, CI section added.
  - `integration.md`: `HlasmErrorRecoveryMode` is a backend alias of `ErrorRecoveryMode`; `recovery_mode` is `"collect_all"`; `program_name` is never `None`; example columns, program type and the DB2 `databases` entry corrected to what the adapter produces.
  - Root `src/lucille/asm/CLAUDE.md`: 55 → 203 tests, coverage, token-type list (no `REGISTER`/`BLANK`/`EOF`), `ParseStatistics` field names, detection flow, limitations. Root `design/asm/interface-contract.md`: `HlasmErrorRecoveryMode` import.

## 2026-09-27

* **Phantom dependencies**: `.*` internal (macro) comment lines are comments (`lexer._is_comment_record()`, used by both `_parse_line()` and the continuation gatherer) -- `.* CALL OLDPGM` used to lex as label `.*` plus a real `CALL`. `EPLOC=` resolves only through a `DC` character constant or an inline literal (`EPLOC==CL8'PGM'`, new); an unresolvable field (`DS`, hex constant, undefined) yields no dependency instead of reporting the field's own name as a program (`DependencyExtractor._resolve_eploc()`). `lexer.md` and `deps.md` updated. Regression tests: `tests/asm/unit/test_phantom_dependencies.py`.

## 2026-09-26

* **`lexer.md`**: documented the `EXEC` exception to the first-blank operand rule — `EXEC CICS` / `EXEC SQL` operands run to column 71 and continuation records join with a blank, so `DependencyExtractor` sees the command verb (`EXEC CICS LINK`, `EXEC SQL SELECT`). Regression tests: `tests/asm/unit/test_exec_operands.py`.

## 2026-06-30

* **Maintain pass — corrected drift the 06-28 init carried over verbatim from `docs/okf/` without re-verifying against source, plus logged the 06-29 `integration.md`/`limitations.md` addition that was never entered here.**
  - `log.md`: backfilled the missing entry for commit `969d6d0` (2026-06-29, "add integration contract and known limitations documentation") which added `.okf/asm/integration.md` and `.okf/asm/limitations.md` and updated `.okf/asm/deps.md` (MQ list `MQSTAT`→`MQSUBRQ` fix, new "Dialect Data" appendix) and `.okf/asm/index.md` (added the two new concept links) — none of that had a log entry until now.
  - `lexer.md`: rewrote against `src/lucille/asm/lexer.py` as it actually stands post-commit `659a8f3` (2026-06-26 lexer/parser/dependency-extractor rewrite). `TokenType` has 9 declared members, only 7 actually emitted by `_parse_line()` — no `REGISTER`, `BLANK`, or `EOF` member exists (doc claimed 11 types including those). `Token` carries flat `line`/`column` ints, not a `.location: SourceLocation`. `HlasmLexer()` takes no constructor argument — `HlasmLexer(source).tokenize()` from the old doc doesn't match the real signature (`HlasmLexer().tokenize(source)`). Also corrected: the lexer does NOT join continuation-line operand text across physical lines (col 72 only produces a `CONTINUATION` token marker); comment lines emit `BLANK_COMMENT` not `COMMENT`; there is no `BLANK` token for separator columns.
  - `parser.md`: fixed `HlasmParser.__init__` keyword — it's `recovery_mode`, not `error_recovery` (the doc's own example code was passing an invalid kwarg). Fixed `ParseStatistics` field names to match `plugins/core.py` (`lines_processed`, `lines_parsed`, `tokens_processed`, `parse_time_seconds`, `total_time_ms`, `error_count`, `warning_count` — not `tokens_generated`/`parse_time_ms`). Removed the claimed `HlasmProgram.statements` attribute — it doesn't exist; parsed statements live in the inherited `ASTNode.children` list, accessed via `traverse_depth_first()`/`find_all_by_type()`. Documented the `program_name` fallback chain (CSECT label → filename → `"UNKNOWN"`).
  - `deps.md`: added the symbol-table / variable-resolution detection flow (commit `0d77035`, 2026-06-25) that predates the 06-28 OKF init but was never captured — `DependencyExtractor._build_symbol_table()` maps `DC` character-constant labels to values, and `_resolve_target()`/`_resolve_name_expr()` resolve `CALL`/`LINK`/`LOAD`/`XCTL`/`ATTACH` targets supplied via a storage field, recording the original symbol in the new `DependencyNode.resolved_from` field (added with the same commit; `to_dict()` omits it when `None`). Corrected the "Dialect Data" appendix added in `969d6d0`, which itself claimed `HLASM_DYNAMIC_CALL_MACROS` is "not yet wired into `DependencyExtractor`" — that was stale even at the moment it was written, since `0d77035` (four days earlier) had already wired `LINK`/`LOAD`/`XCTL`/`ATTACH` into `_check_node()`. Updated the "How to Extend" section accordingly and fixed the dead `docs/okf/deps.md` citation link.
  - `limitations.md`: fixed the `ZOS_SERVICE` workaround's reference to a nonexistent `result.ast.statements` attribute — corrected to `result.ast.children` / `traverse_depth_first()` / `find_all_by_type()`.
  - `testing.md`: corrected the test count from the carried-over "55 tests" to the actual 169 (`python -m pytest tests/ --collect-only -q`), and added the two unit files (`test_entry_points.py` — 75 tests, `test_statements.py` — 6 tests, both from commit `b6bf65f`, 2026-06-17) and one integration file (`test_variable_resolution.py` — 7 tests, from `0d77035`, 2026-06-25) that the old doc's layout omitted entirely. Updated coverage from "~83%" to the current ~96% full-suite figure. Flagged a real (non-doc) bug found while verifying: `tests/unit/test_parser.py::TestHlasmParser::test_parse_failure_returns_unsuccessful_result` currently fails — `HlasmParser.parse(None)` raises an unhandled `TypeError` from the `logger.debug(..., len(source))` call on `parser.py` line 61, which executes before the surrounding `try/except Exception` guard. Not fixed as part of this OKF pass (code change, out of scope); left as a documented fact so "all passing" isn't asserted incorrectly.
  - `index.md`: updated the `TokenType` count, `COLLECT_ALL` wording, and dependency-extraction bullet to match the corrected concept files; added a cross-cutting fact about variable-resolution.
  - `integration.md`: fixed a broken relative path introduced in `969d6d0` — `design/asm/interface-contract.md` lives at the repo root (`hlasm-parser/interface-contract.md`), one level up from `.okf/asm/`, but the doc linked `../../interface-contract.md` (two levels up, resolving outside the repo entirely). Corrected the `resource:` frontmatter field and both inline citations to `../interface-contract.md`; also corrected `timestamp` from `2026-06-28` to `2026-06-30` (the file was actually created `2026-06-29` in `969d6d0` and is now further revised today). Caught by `okf_validate.py --strict`.

## 2026-06-28

* **Initialization**: Created `.okf/asm/` bundle to replace `docs/okf/` as the conformant OKF knowledge base.
  - `index.md`: Bundle entry point with tech summary, pipeline, public API quick reference, and cross-cutting facts.
  - `lexer.md`: `HlasmLexer`, `TokenType` (11 types), fixed-column format, continuation handling, literal types.
  - `parser.md`: `HlasmParser`, `ParseResult`, `HlasmProgram` AST, CSECT/DSECT detection, error recovery modes.
  - `deps.md`: `DependencyExtractor`, `DependencyType` (6 values), IMS/MQ/CICS/DB2 detection flow, known limitations.
  - `testing.md`: Test layout (55 tests), coverage floor (80%), pytest markers, per-suite coverage guide.
  - Content distilled from existing `docs/okf/` files.
