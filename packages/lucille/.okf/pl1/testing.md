---
type: concept
title: PL/1 Parser Testing
description: Test suites, coverage floor, pytest markers, and TDD workflow for the lucille.pl1 library
tags: [testing, pytest, coverage, unit, integration, nesting, enterprise, tdd]
timestamp: 2026-11-27
---
# Testing

508 tests (`pytest tests/pl1 --collect-only -q`, 2026-11-27) covering lexer, parser, nesting, edge cases, enterprise programs, `%INCLUDE` regressions, and CLI. All pass.

## Test Layout

```
tests/
├── test_lexer.py               — 35 tests: token types, strings, comments, preprocessor directives
├── test_parser.py              — 77 tests: CALL/FETCH/%INCLUDE/PROC/ENTRY extraction, ParseResult (incl. statistics; `parse_file` puts a source decode warning in `warnings`, #445), ParseStatistics timing and copy(); the bug-hunt regressions #7-#31 (END/BEGIN/labels, keyword-named fields, GENERIC, FETCH lists, ...), #41 ATTACH, #42 builtins, #55 ENTRY labels, each naming its issue
├── test_nesting.py             — 34 tests: IF/ELSE/DO/SELECT nesting context (authoritative)
├── test_edge_cases.py          — 34 tests: dangling ELSE, DO variants, SELECT, malformed input
├── test_enterprise.py          — 27 tests: samples/enterprise_*.pl1 programs
├── test_include_regression.py  — 16 tests: %INCLUDE lists / quoted names, end-to-end + CLI, source-manager includes (#34)
├── test_aliases.py             — 36 tests: EXTERNAL('x') / FETCH TITLE('x') aliases (#16), alias scopes, per-statement FETCH titles (#47), inner ENTRY shadowing an outer alias (#58)
├── test_batch.py               — parse_files: a read or decode failure is that file's read_error (#60), as is a parser exception at any worker count (#58); a worker killed with `os._exit` costs only its file; the removed `executor` parameter is refused (TypeError); the encoding detected by default, another error handler passed through (R8); a source decode warning lands in `result.warnings` (#445), or in `read_error` when the parse raises (#486)
├── test_cli.py                 — 32 tests: `lu pl1` parse/deps/batch subcommands, lexer warnings, tokenize margins and --margins (#39), tokenize blanks source-manager records (#57), an unframed EBCDIC member of odd length warns on stderr, naming the file once (#485), and exits 1 in parse/deps/tokenize/batch (#445)
├── test_cli_flags.py           — 46 tests: P4 shared flags: --format/--json/-o/--indent, message format (#149: tokenize on an unreadable file exits 2, and #495: parse/deps say `cannot read <file>: <reason>` with nothing on stdout, simulated by patching `builtins.open` under `lucille.core.source_io.read_source`; the chmod variant skips on Windows and as root), batch --extensions/--glob/--exclude/-j, --config/--no-config and the [pl1] table
├── test_error_recovery.py      — 44 tests: FAIL_FAST / COLLECT_ALL (stack restored, stand-in frames, passes restored, per-parse mode), lexer warnings in the result, CLI --error-recovery and exit codes
├── test_parser_fuzz.py         — 5 tests: seeded random statement soup returns a program with no errors (only an unterminated-comment or a stray-character warning, #539), never raises
├── test_whitespace_issue_539.py — 26 tests: a form feed, \v, NBSP, NEL, \x1a, U+2028 or \x1e before a CALL or an END hides nothing and moves no line number; a stray `?` / `.` line is skipped with a warning that is also a note (a lexer problem is not); `\f` in a literal or comment is kept; `*PROCESS`, bounds, a variable named DO, variables named ELSE / THEN before an operator at a line end and operators give no warning; `lines_parsed` counts `\n` lines; a long NUL run is one short warning (#539). The workspace side (no partial-parse caveat, `callers-of` exits 0) is in `tests/workspace/agent/test_mcp_languages.py` and `tests/workspace/cli/test_question_commands.py`
├── test_label_stray_issue_543.py — 13 tests: a stray `?` / NUL line after a label (`L:`, `A: B:`) hides no CALL and is noted, nor one on the statement's line (no note); an END after `L: ?` closes its group; `IF X THEN L: ?`; the label reaches the DO after the run (`END L` closes the inner group); colons between bounds (`T(-5:-1)`, `Y(L:-` / `Y(L:` at a line end, after a comma, a DCL over lines) are no labels; 2000 `Ln: ?` pairs parse with every call and note, quickly (#543)
├── test_call_scoping.py        — 10 tests: CALL targets and block scope: internal call filter (#220), entry variables (#21, #37, #48), block-local EXTERNAL (#40)
├── test_call_arguments.py      — 12 tests: CALL arguments and conditions render as coded (#35, #51, #54, #63, #65, literal arguments)
└── test_margins.py             — 67 tests: sequence fields, columns 73-80 (#9), automatic margins and free-form lines (#33), change tags on only some lines detected, unclear ones a note naming the lines, a word after `CALL` / `=` / `,` or before `=` / `(` / `:` / `.` kept as code, a long string before a tag cut to 20 characters in the note, a `*/` in column 73 kept, the margins worked out once per parse, explicit margins / `--margins` / `[pl1] margins` win (#501); `MARGINS` / `MAR` on the leading `*PROCESS` statements read (spellings, continuation, last valid wins), `NOMARGINS` / strings / comments / `MARGINI` / a later `*PROCESS` not, an invalid one (also `c` inside `m..n` or over 200) a note, `*PROCESS` margins over detection and applied as given, source-manager includes use them, explicit / CLI / config margins win over them (#561)
```

Sample programs live in `examples/pl1/` (`sample1-3.pl1`, `enterprise_banking/insurance/payroll.pl1`). There is no `conftest.py`.

## Running Tests

```bash
# From packages/lucille. --no-cov: a one-language run fails the global floor
pytest tests/pl1 --no-cov
pytest tests/pl1/test_lexer.py -v --no-cov
pytest tests/pl1/test_enterprise.py -v --tb=short --no-cov

# Everything, with the coverage floors
pytest -n auto && python tools/coverage_floors.py
```

## Coverage

Coverage is measured over the whole `lucille` package (branch coverage, from `addopts`). The old pl1-parser repository had no floor; the pl1 floor in `[tool.lucille.coverage-floors]` is 80%, the figure measured when the repositories merged. `python tools/coverage_floors.py` checks it after a full run.

## CI

`.github/workflows/ci.yml` runs its lint job and the tests on every push to `main` and pull request (and by hand: Actions > CI > Run workflow, or `gh workflow run ci.yml --ref <branch>`). To check locally before pushing, from `packages/lucille`, run `ruff check . && ruff format --check .`, `python tools/mypy_ratchet.py` and `pytest tests/pl1 --no-cov` (or the full suite).

## Pytest Markers

`pyproject.toml` declares `slow`, `integration` and `contract`, but **no test uses any of them** (the only `pytest.mark` in the suite is a `parametrize`), so `pytest -m "not slow"` deselects nothing. The whole suite runs in ~2 s.

## What Each Suite Covers

| File | Tests for |
|------|-----------|
| `test_lexer.py` | Basic tokens, string literals (both quote styles, doubled quotes), comments, `%INCLUDE`/`%COPY`/other directives, whitespace, line numbers, special identifier chars, full-statement tokenization. No EXEC SQL tests (not supported) |
| `test_parser.py` | CALL extraction (static/dynamic/args), `%INCLUDE` forms and lists (`TestIncludeExtraction`), FETCH, PROCEDURE extraction, `TestEntryStatementVsEntryAttribute`, dependencies/JSON, sample files, `ParseResult`, `TestParseStatistics` (`copy()` snapshot, `perf_counter` timing) |
| `test_nesting.py` | **Control-flow nesting** on CALL/FETCH — top-level, IF/ELSE, SELECT/WHEN, DO, deep nesting, JSON, an assignment to a variable named END/DO/SELECT (#83), SQL words inside EXEC SQL (`SELECT`, `CASE ... END`, a `;` in a string) leaving it alone (#565). Not BEGIN blocks, not ON conditions (neither is implemented) |
| `test_edge_cases.py` | Dangling ELSE, sequential IFs, DO variants, nested DO, SELECT edge cases, complex conditions, `END label`, empty blocks, malformed input, multiple procedures, formatting variants, JSON round-trip. Error-recovery modes are tested in `test_error_recovery.py` |
| `test_enterprise.py` | `examples/pl1/enterprise_banking.pl1`, `enterprise_insurance.pl1`, `enterprise_payroll.pl1` and an ELSE-IF chain pattern |
| `test_include_regression.py` | `%INCLUDE A, LIB(B), 'C';` end-to-end through `parse_pl1` and the CLI; parametrized include forms, keyword-named members, and malformed list items (`LIB()`, `LIB(123)`, numeric/empty items) skipped without dropping subsequent members |
| `test_aliases.py` | External-name aliases: written statement + resolved twin, EXTERNAL without argument, attribute order / `EXT`, FETCH TITLE, CALL of a FETCHed entry, TITLE vs EXTERNAL precedence, unaliased output unchanged |
| `test_entry_point.py` | `api.main` (exit codes, no `SystemExit`, `--help`), `command_help`, the program name without a repeated verb, global flags after the subcommand (after wins), `parse DIR` as `batch` (with `--extensions`/`-o`), `deps DIR` not batch |
| `test_cli_flags.py` | The P4 shared flags from `lucille.core.cli_flags`: output flags on parse/deps/batch (not tokenize), `lu pl1 <verb>: error:` messages, batch discovery and `-j` (same output as serial), config precedence (command line > `[pl1]` > default), `--no-config`, `--config FILE`, `[tool.lucille.pl1]`, bad config values |
| `test_api.py` | `lucille.pl1.api`, the surface other subpackages import: `parse_pl1`, the suffix tuples, `LIMITS` |
| `test_cli.py` | `parse` (`--no-raw`, `--indent`, missing file), `deps` (`--calls-only`), `batch`; unterminated string/comment `warnings.warn` from a directly built `Lexer` |
| `test_core_adoption.py` | `SourceLocation` and `ErrorRecoveryMode` are the `lucille.core` objects at every old import path; `batch` discovery (hidden paths skipped, POSIX sort, default extensions); `emit` (`-o` UTF-8 with parents, unwritable `-o`, `--indent 0` one line) |
| `test_error_recovery.py` | FAIL_FAST vs COLLECT_ALL with a patched failing statement parser and failing post-walk passes (partial AST, error lines, IF/DO context after a skipped statement, error limit, `parse_files`), lexer problems in `result.warnings`, keyword-labelled `ENTRY` (was a hang), and the CLI `--error-recovery` flag; the lexer-problem tests check only `UserWarning`s, since a `ResourceWarning` from another test can be collected mid-test |

## TDD Workflow

Write a failing test in the appropriate file first, then implement. If a new statement type is added:
1. Add a test in `test_parser.py` for the happy path.
2. Add edge case in `test_edge_cases.py` if it has unusual syntax.
3. Add an enterprise-level program test in `test_enterprise.py` if it appears in real PL/1 code.

# Citations

- `tests/pl1/`, `pyproject.toml` (`[tool.pytest.ini_options]`, `[tool.coverage.run]`)

## AST JSON schema (#63)

`test_parser.py::test_to_dict_structure` expects `schema_version` among the root keys (#63); the schema check over the corpora is `tests/test_ast_schemas.py`.

2026-12-09: `tests/pl1/test_bug_hunt_1209.py` checks that `lu pl1 parse --help` names the folder flags a folder argument takes (bug hunt 1209, mcp-ask-agent #10).

CodeRabbit on PR 140 (2026-12-09): tests/pl1/test_bug_hunt_1209.py normalizes whitespace in the help text check.

CodeRabbit on PR 142 (2026-12-09): tests/pl1/test_bug_hunt_1209b_review.py covers the preprocessor review points.

CodeRabbit round 3 on PR 142 (2026-12-10): tests/pl1/test_bug_hunt_1209b_review.py adds the double-quote split and saved-substitution cases.

2026-12-10 (bug hunt): `tests/pl1/test_bug_hunt_1210_pl1.py` (25 tests) covers preprocessor comment-in-string cleaning, `%ELSE %IF` / nested `%IF` chains, `%IF ... %THEN %END`, iterative comment skipping, `%DO`/`%SELECT`/`%PROC` nesting inside untaken `%IF`, factored `%DCL`, function-reference nesting under `ELSE`/`WHEN`/`OTHERWISE`, phantom function-reference filtering (`%INCLUDE`, `FETCH`, `RELEASE`, `END`, `.`/`->`, `PACKAGE EXPORTS`, entry-variable assignment), `%SELECT` in `%PROC`, and `_literal_suffix` adjacency.

2026-12-23 (bug hunt): `tests/pl1/test_bug_hunt_1223_pl1.py` (11 tests) covers preprocessor bit-suffix/float-exponent preservation, unfactored multi-variable `%DCL`, double-quoted `%ASSIGN`/`%IF`, factored `EXTERNAL('...')` aliases (also updated in `tests/pl1/test_aliases.py`), structure-field shadowing of outer `ENTRY RETURNS(...)`, alias resolution on entry-variable candidates, `GENERIC` function references (and shadowing), secondary `ENTRY ... RETURNS(...)` span exclusion, and subscripted qualified entry-variable calls (`ARR(1).FN(X)`).

2026-12-23 (wave-2 bug hunt): `tests/pl1/test_bug_hunt_w2_pl1.py` (26 tests) covers `%PROC` `WHEN(...) DO`/`OTHERWISE DO` (including inner labels `WHEN('A') L1: DO; ... END L1;`), `% /* c */ IF/THEN/ELSE`, nested `%IF/%THEN %IF/%ELSE/%ELSE`, one-statement unknown `%IF` substitution, labeled `%END` multiple closure, ASCII `~=`/`~<`/`~>` operators, subscripted labels (`L(1): CALL`, `L(2): DO`), non-label colons in `EXEC SQL`/`:END` and `DCL` bounds, `GENERIC` with preceding attributes, `_expand_generics` inner shadowing, inner `ENTRY VARIABLE` shadowing outer `PROC`, `DEFINE STRUCTURE`/`DEFINE ORDINAL` (including inline `%INCLUDE`/`%COPY`) and `EXEC SQL`/`EXEC CICS` span exclusion, multiline `*PROCESS` with cols 73-80 sequence numbers, implicit `ENTRY VARIABLE` (dimensioned/`AUTOMATIC`/`STATIC`/structure members/`INIT(NULL())`/`INIT(SYSNULL())`/`INIT((1)SUB1)`), and entry-variable function references vs dimensioned array element reads (`FP = ARR(1)` vs `X = ARR(1)(42)`). `tests/pl1/test_pl1_audit_fixes.py` updated to use `EXTERNAL` instead of `STATIC` as the non-variable entry constant in factored-DECLARE tests.

2026-12-29 (wave-3 bug hunt): `tests/pl1/test_wave3_regressions.py` covers `%SELECT`/`%WHEN`/`%OTHERWISE` single-statement and `%DO` arms (known, unknown, and condition-form `%SELECT`), `%ACTIVATE` with `RESCAN`/`NORESCAN`/`NOSCAN` options, parenthesized `%IF` conditions, and `%REPLACE name BY literal;` (including dead-branch scoping).

2026-12-31 (wave-4 bug hunt): `tests/pl1/test_wave4_regressions.py` covers keyword-named `ENTRY` declarations/aliases/function calls (alongside real `SELECT` statements), numeric comparison in `%IF`/`%WHEN` (`+1 == 1`, `00 == 0`), `%DCL ... NOSCAN` inactivity until `%ACTIVATE` (simple and factored), and quote preservation in `%REPLACE` string constants.


