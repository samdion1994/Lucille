---
type: concept
title: PL/1 Parser
description: PL1Parser consumes tokens and produces a ParseResult containing a PL1Program AST; single-pass token walker with IF/DO/SELECT nesting context; FAIL_FAST or COLLECT_ALL (partial AST) error recovery
tags: [parser, ast, pl1program, parseresult, nesting, error-recovery]
timestamp: 2026-11-27T21:00:00Z
---
# Parser

Consumes a `List[Token]` from the lexer and produces a `ParseResult` containing a `PL1Program` AST.

## Files

| File | Purpose |
|------|---------|
| `src/lucille/pl1/parser.py` | `PL1Parser`, `ParseResult`, `parse_pl1()` — top-level parse entry points, the `_walk_tokens` walker (`_TokenWalk`) and the passes after it (`_resolve_calls`) |
| `src/lucille/pl1/parsers/statements/` | `CallStatementParser`, `FetchStatementParser`, `IncludeStatementParser`, `EntryStatementParser`, `ProcedureStatementParser`, each called through `parse_from_tokens()`; `_utils.py` holds `parse_paren_list`, `collect_condition`, `raw_between` |
| `src/lucille/pl1/plugins/` | `options.py`: `ErrorRecoveryMode`; `ParseStatistics`, `MemoryConfiguration`, `SerializationConfig` (the shared `lucille.core.frontend` classes, #69). `errors.py`: a `LexerError(ParseError)`; re-exports `ParseError`. The old `core.py` alias was removed in 2.0.0. `PluginManager` was removed (R15). `ParseResult` (`parser.py`) and `BatchResult` (`batch.py`) subclass `lucille.core.frontend.ParseResult` / `BatchResult` |
| `src/lucille/pl1/_errors.py` | `ParseError` only (canonical definition): a subclass of `lucille.core.errors.ParseError`, shared with cobol |
| `src/lucille/pl1/batch.py` | `parse_files()`, `BatchResult` — parallel multi-file parsing |
| `src/lucille/pl1/api.py` | The surface other subpackages import: `main(argv, prog) -> int` and `command_help()` (the CLI, see [cli.md](cli.md)), `parse_pl1`, `PL1Parser`, `parse_files`, `BatchResult`, `ParseResult`, `PL1Program`, `ErrorRecoveryMode`, plus `SOURCE_SUFFIXES` (`.pli`, `.pl1`), `MEMBER_SUFFIXES` (include members) and `LIMITS` (what the parser does not read), used by `lucille.workspace.agent.languages` |

## Key Classes

| Name | Location | Description |
|------|----------|-------------|
| `PL1Parser` | `parser.py` | Main parser. `PL1Parser(*, keep_raw=True, error_recovery=FAIL_FAST, memory_config=None, serialization_config=None)`; `.parse(source, filename="<string>", error_recovery=None) -> ParseResult`; `.parse_file(path, error_recovery=None)` (reads with `lucille.core.source_io.read_source`: detected encoding, `errors="replace"`; uses `path.name` as `file_name`; what reading warned, a lossy decode or EBCDIC records with no separators and a length that is not a multiple of 80, comes first in `result.warnings` and `statistics.warning_count`, and is kept in `parser.source_warnings` until the next `parse()` / `parse_file()`; #445). `add_source_warnings(result, warnings)` (module-level) does that merge for the batch readers |
| `ParseResult` | `parser.py` | Dataclass: `.ast`, `.errors`, `.warnings`, `.statistics`, `.notes` (the warnings that lose nothing, also in `.warnings`); properties `.success`, `.has_warnings` |
| `ErrorRecoveryMode` | `plugins/options.py` | `lucille.core.recovery.ErrorRecoveryMode`, re-exported. Enum: `FAIL_FAST = "fail_fast"` (default), `COLLECT_ALL = "collect_all"` — skip a failing statement and keep a partial AST (see below) |
| `ParseError` | `_errors.py` | Error with `.message`, `.line_number`, `.column`, `.file_path`, `.code` (no `.line`) |
| `BatchResult` / `parse_files` | `batch.py` | `parse_files(paths, workers=None, error_recovery=COLLECT_ALL, keep_raw=True, encoding=None, errors="replace") -> list[BatchResult]`; `BatchResult(path, result, read_error)`, input order preserved. Files are read with `lucille.core.source_io.read_source(path, encoding=, errors=)` (`encoding=None` detects, as `parse_file` and the CLI do; `errors` is `"replace"`, `"strict"` or any registered handler). A file that cannot be read or decoded (`OSError`, a `SourceDecodeError` with `errors="strict"` or an unknown `encoding`, a `ValueError` for an unknown `errors` handler) comes back with `read_error` set; the rest of the batch still parses (#60). What reading a file warned comes first in its `result.warnings` (#445), as in `parse_file`. More than one worker runs on `lucille.core.isolated.map_isolated`: a worker that dies costs its file (`read_error` starting `the worker process exited unexpectedly`), never the run (#58). A `parse_pl1` exception is the file's `read_error` (`parse error: ExcType: msg`) at any worker count; when reading the file warned, the warnings follow as `; reading the file warned: <w1>; <w2>`, since a misread file is the likeliest cause (#486: they used to be dropped). The old `executor` parameter, ignored since R9, was removed in 2.0.0. There is **no `BatchParser` class** |

## ParseResult

```python
result = parse_pl1(source, filename="prog.pli")
result.success      # bool: ast is not None and not errors
result.ast          # PL1Program or None
result.errors       # list[ParseError]
result.warnings     # list[str]: lexer problems (an unterminated string or
                    #   comment), then stray-character notes; parse_file() and
                    #   parse_files() put source decode warnings first (#445)
result.notes        # list[str]: the warnings that lose nothing (stray
                    #   characters skipped between statements, #539);
                    #   lucille.workspace.agent.languages makes a partial-parse
                    #   caveat only of the other warnings
result.statistics   # ParseStatistics: .to_dict() -> lines_processed, lines_parsed,
                    #   tokens_processed, memory_peak_mb, parse_time_seconds,
                    #   total_time_ms, error_count, warning_count
```

`lines_processed` is the number of source lines handed to `parse()` (set before
lexing, so a parse that fails still reports it); `lines_parsed` is set only after
a successful walk. `lines_processed` uses `str.splitlines()`; `lines_parsed` counts `\n`-ended lines only, as the lexer numbers lines (#539). Both are reset on every `parse()`, and on a `parse_file()` that cannot read its file (whose
result then carries only that file's error). Each `ParseResult` gets its own
snapshot of the statistics (`ParseStatistics.copy()`), so reusing one parser across
files does not rewrite an earlier result's numbers. `parse_time_seconds` and
`total_time_ms` are measured with `time.perf_counter()` (`time.time()` ticks every
~16 ms on Windows); a failed parse records the time up to the failure. The
snapshot drops the live start time, so `end_timing()` on a result cannot change it.

## Error Recovery Modes

```python
from lucille.pl1 import PL1Parser, ErrorRecoveryMode

# Default: a statement the parser cannot handle ends the parse (ast=None)
parser = PL1Parser()

# Skip that statement, record the error, keep parsing: a partial AST
parser = PL1Parser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
result = parser.parse(source, filename="prog.pli")
result.ast      # PL1Program without the skipped statements
result.errors   # one ParseError per skipped statement or pass
```

The walker is a tolerant scanner: malformed PL/I does not raise, so an error means the walker itself failed on a statement (a parser bug). The two modes differ only then:

- **`FAIL_FAST`** (default for `PL1Parser`, `parse_pl1` and the CLI): `parse()`'s blanket `except Exception` appends one `"Parser error: <exc>"` `ParseError` at line 1, column 1 and returns `ast=None`. Unchanged behavior.
- **`COLLECT_ALL`** (default for `parse_files`): each step of the walk (`_TokenWalk._guarded_step`) runs under `try`. A failure records `"Parser error: <exc>; statement skipped"` at the failing token's line and column (`_recover_statement`) and resumes at the `;` that ends the statement (after it, when the `;` itself failed), so that `;` still closes an enclosing single-statement IF/ELSE. The passes after the walk (generic expansion, function references, call classification, internal call filter, alias resolution, entry variable candidates) run through `_resolution_pass`: a failing pass records `"Parser error in <pass>: <exc>; pass skipped"` (no line) and the calls are kept as they were before that pass.

Recovery details: each walker step snapshots the block stack and pending labels and restores them on failure, so a statement that pops a SELECT arm or pushes a frame before failing leaves the stack as it was; a failed group-opening statement (DO, SELECT, BEGIN, PROC, PACKAGE) gets a stand-in frame, so its later `END` closes the stand-in and not the enclosing group. The call-classification and alias passes change calls in place, so a failure there restores the calls as they were before the pass. The mode passed to `parse(..., error_recovery=)` lasts for that parse only (the parser keeps its constructor mode); a string such as `"collect-all"` / `"COLLECT_ALL"` names a mode, any other raises `ValueError`. The CLI exits `1` for a partial AST ([cli.md](cli.md)).

`result.success` is `False` whenever there are errors, so a partial AST comes with `success=False`; check `result.ast is not None` ([gotchas.md](gotchas.md) §8). Failures before the walk (source-manager records, margins, lexer) still give `ast=None` in both modes. `MemoryConfiguration.max_error_count` (default 1000) caps `add_error()`; the next error is replaced by one "Error limit reached" error.

Margins (`_margins.py`, [gotchas.md](gotchas.md) §4): with `margins="auto"`, `parse()` adds the notes from `margins_notes` before applying them (an invalid `MARGINS` option on a leading `*PROCESS` statement: `m`, `n` or the carriage-control column `c` out of range, #561; and the following), when columns 73-80 may hold change tags that were not clearly tags and so are read as code (issue #501). The note gives the reason, such as `the code before 'ERR1' on line 2 does not end with ';' but with 'CALL'`; a token longer than 20 characters (a string literal may run over many lines) is cut there (`_shown`).

Lexer problems (an unterminated string or block comment) are not errors: `parse()` reports them in `result.warnings` (and `statistics.warning_count`) in both modes, as `"Unterminated string literal starting at line N"`, instead of a Python warning. The parser builds its `Lexer(source, warn=False)`; a `Lexer` built directly still warns ([lexer.md](lexer.md)).

## AST Root — `PL1Program`

| Attribute | Type | Description |
|-----------|------|-------------|
| `file_name` | `str` | As passed to `parse()` (`parse_file()` passes the basename) |
| `program_name` | `str \| None` | Label of the **first** `name: PROC` encountered (not necessarily `OPTIONS(MAIN)`; see [gotchas.md](gotchas.md) §7) |
| `procedures` | `list[ProcedureDecl]` | Every `name: PROC/PROCEDURE` header, flat (inner procedures included, no bodies) |
| `entry_points` | `list[EntryStatement]` | `name: ENTRY` (the label may be a keyword: `OPTIONS: ENTRY(A);`) and statement-position `ENTRY name` |
| `calls` / `fetches` / `includes` | `list[CallStatement]` / `list[FetchStatement]` / `list[IncludeDirective]` | Calls to internal procedures/entries known at the call (declared in an enclosing block, #220) are filtered out post-walk |
| `dependencies` | `list[str]` (property) | Sorted, de-duplicated, upper-cased CALL + FETCH targets and %INCLUDE members; an aliased CALL/FETCH contributes both the local name and the real program (see [ast-models.md](ast-models.md) "External-name aliases") |
| `call_targets` | `list[str]` (property) | CALL targets only |
| `to_json(indent=2)` | method | Full AST as JSON string |

## Nesting

The parser tracks control-flow nesting so that every extracted `CALL` and `FETCH` carries the context it appears in (`NestingContext` list in `.nesting`):
- PROCEDURE headers are recorded as `ProcedureDecl` entries, **not** as scopes — `PL1Procedure` is never instantiated and a call's nesting does not name its procedure
- IF/THEN/ELSE, DO, SELECT/WHEN/OTHERWISE — control-flow context (tracked for dependency attribution on calls/fetches)
- **`BEGIN` blocks are not parsed** — `BEGIN` is not in the lexer's `_KEYWORDS` dict; it tokenizes as `IDENTIFIER`. `PL1Block` exists in `models/program.py` but is never instantiated by the parser. See [gotchas.md](gotchas.md).
- `test_nesting.py` is the authoritative correctness test for nesting behavior (covers IF/ELSE/DO/SELECT context, not BEGIN structural scoping).

## Statement Dispatch

`_walk_tokens` runs one `_TokenWalk` (in `parser.py`) over the token list and then the passes after the walk (`PL1Parser._resolve_calls`). `_TokenWalk` holds the walk's state (block stack, declarations, assignments, checkpoints); `run()` loops `_guarded_step` (the COLLECT_ALL `try`) over `_step`, which handles `%`-statements, `;` and `%INCLUDE`/`%COPY` anywhere, then, where a statement may begin, dispatches a statement keyword through `_KEYWORD_STEPS` (IF, ELSE, SELECT, WHEN, OTHERWISE, DO, END, CALL, FETCH, ENTRY) or an identifier to `_identifier` (OTHER, BEGIN, DECLARE, ATTACH, `name = name;`, ON), and finally tries `_labelled` (`name: PROC` / `ENTRY` / `PACKAGE`, other label prefixes). Each handler calls the statement parser's `parse_from_tokens(tokens, pos, source, ...)` directly and returns where the next step begins. There is no registry or token-stream layer (the unused lucille.pl1.core package was removed on 2026-11-21). To add a new statement type: add a parser in `parsers/statements/` with a `parse_from_tokens()` method, instantiate it in `PL1Parser.__init__`, and add a `_TokenWalk` handler (a `_KEYWORD_STEPS` entry for a keyword).

`ENTRY` is only read as an entry point where a statement may begin (`_starts_statement`: previous token is `;`, `:`, `THEN`, `ELSE`, `DO`, `OTHERWISE`, or start of file; or stray `UNKNOWN` characters, such as a `?` or `.` on a line of its own, after `;`, `THEN`, `ELSE`, `OTHERWISE` or the start of the file, #539, or after a label's `:` (`L: ?`, `_stray_may_follow`: the name before the colon is where a statement may begin, so not a colon between bounds such as `A(L:-1)`, #543; a chain `L1: ? L2: ? ...` is followed in a loop with each name's answer kept in `_label_starts`, cleared when `_unit_starts` grows, so 2000 pairs parse in about 0.05 s with no recursion), not after `DO` (a variable named DO)), so a DECLARE's `ENTRY` attribute is not mistaken for one — [gotchas.md](gotchas.md) §12. An assignment to a variable named `END`, `DO` or `SELECT` is not a control word either (`_is_assignment_target`, #83; [gotchas.md](gotchas.md) §12b). The same guard applies to `WHEN`: only a statement-initial `WHEN` opens a SELECT arm, so the `GENERIC` attribute's `WHEN` pushes no nesting context — [gotchas.md](gotchas.md) §12a. `%INCLUDE`/`%COPY` yields one `IncludeDirective` per list member (`IncludeStatementParser.parse_all_from_tokens`; `_member_name` accepts `KEYWORD_TYPES` alongside `IDENTIFIER` so keyword-named members such as `%INCLUDE SYSLIB(SELECT);` parse, and malformed items such as empty `LIB()`, `LIB(123)`, or stray non-identifiers are skipped via `_skip_to_separator` to the next top-level `,`/`;`/`EOF` rather than emitting a bogus `LIB(LIB)` include or dropping subsequent valid members).

Stray characters at such a place that end their line get one warning per run, `Stray '?' between statements at line N ignored` (non-printing characters as `U+XXXX`, at most 8 listed, then `... (N characters)`; `_TokenWalk._note_stray`). It is a note (`PL1Parser.add_note`, in `result.notes` as well as `result.warnings`): the statements around the run are read, so nothing is missing and the workspace questions do not report a partial parse for it. Strays followed on their line by more text get none, such as the `*` of a `*PROCESS` line, nor a run of operator characters (`_OPERATOR_CHARACTERS`) after `THEN`, `ELSE` or `OTHERWISE`, which may be a variable (`X = ELSE +` at a line end). Only the token after a run looks back over it, so NUL padding costs one scan. After `L: ?` the label goes to the statement after the run (`_labelled` sets `pending_labels` there), so `L: ? DO; ... END L;` closes that group; a `PROC`, `ENTRY` or `PACKAGE` header after such a run is not recognised.

## Gotchas / Invariants

- `parse_pl1(source, filename)` is the top-level public entry (functional form) — prefer it over `PL1Parser()` unless you need non-default config.
- `result.ast` may be `None` when `result.success` is `False` in `FAIL_FAST` mode.
- `ON` conditions (e.g., `ON ERROR`, `ON ENDFILE`) are **not implemented** — `ON` is not a recognized keyword (it tokenizes as `IDENTIFIER`), so `ON` blocks are silently consumed. They produce no dependencies and create no AST nodes. There is no `OnStatement` model class. See [gotchas.md](gotchas.md).
- DECLARE statements are **not parsed** — `DECLARE`/`DCL` tokenize as `IDENTIFIER` and the walker skips them. No DECLARE model exists.
- `EXEC SQL SELECT ...;` pushes a bogus `SELECT` nesting context — see [gotchas.md](gotchas.md) §1.

# Citations

- `src/lucille/pl1/parser.py`, `src/lucille/pl1/batch.py`, `src/lucille/pl1/plugins/` (`options.py`, `errors.py`), `src/lucille/pl1/parsers/statements/`
- `tests/pl1/test_parser.py`, `tests/pl1/test_nesting.py`, `tests/pl1/test_edge_cases.py`

## AST JSON schema (#63)

`lucille.pl1.api` also exports `AST_SCHEMA_VERSION` and `AST_JSON_SCHEMA` (#63).

## Preprocessor (2026-12-09, bug hunt 1209b)

`lucille.pl1._preprocess.apply_preprocessor` (exported from `lucille.pl1.api`; the parser calls it first) evaluates the simple `%` forms: `%DCL name [CHAR|FIXED];`, `%name = value;`, and `%IF name =|^=|<> value %THEN %DO; ... %END; [%ELSE ...]` or the one-statement form. Statements in a branch not taken are blanked (line numbers kept), assigned names are substituted in the text taken, and a condition it cannot read keeps both branches.

CodeRabbit on PR 142 (2026-12-09): Each statement taken is substituted with the values in force at that statement (a later `%name =` does not reach back); both quote kinds are literals; a standalone `%DO; ... %END;` nests; an assignment under a condition it cannot read makes the name unknown. A one-statement body under a known condition loses its `%IF ... %THEN` / `%ELSE` prefix (a directive body is processed); under an unknown one a program statement keeps its prefix, so a runtime ELSE in either branch still attaches to its IF. Comments are removed in one forward pass.

CodeRabbit round 3 on PR 142 (2026-12-10): Statements split on `;` outside both quote kinds; substitutions saved at a statement apply even when the names became unknown later.

Bug hunt (2026-12-10):
- `_preprocess.py`: `_clean` preserves `/*` inside string literals; `%IF ... %THEN` and `%ELSE` scan outside strings/comments and recursively handle chained `%ELSE %IF ...` and nested `%IF ... %THEN %IF ...` (including untaken `%DO` blocks); `%DO <clause>`, `%SELECT`, `%LABEL: DO` and `%NAME: PROC` push group frames so their `%END` never closes an enclosing `%IF`, and `branch()` matches `_GROUP_OPEN` directly so labelled groups and `%SELECT` inside `%THEN`/`%ELSE` retain their owning conditional frame until `%END`; factored `%DCL (A, B)` is supported.
- `parser.py`: `_TokenWalk._push` invalidates `checkpoint_depth` so in-place `ELSE`/`WHEN`/`OTHERWISE` replacements record fresh checkpoints for function references; `_function_references` excludes `%INCLUDE`/`%COPY`, `FETCH` entry targets, `RELEASE`, `PACKAGE` headers, `END label`, RHS `.`/`->` qualifiers, and simple unqualified `FN = FOO;` entry-variable assignments (requiring a statement-starting unqualified LHS declared with both `entry` and `variable`, not undeclared parameters or qualified targets like `S.FN`); `_skip_preprocessor_proc` and `_preprocessor` track `%SELECT` and labelled `%L: DO`/`%L: SELECT` nesting.
- `_utils.py`: `_literal_suffix` uses `Token.location.length` for exact adjacency, preventing false suffix gluing after strings containing the other quote kind and preserving suffixes on multi-line literals.

2026-12-12 (bug hunt 1212): the preprocessor (`_preprocess.py`) reads `%DEACTIVATE name;` (the name is no longer replaced until `%ACTIVATE name;`) and blanks a preprocessor procedure (`%NAME: PROC ...; ... %END;`): its statements run at compile time and were passed to the parser as program text.

2026-12-13 (PR 152 review): preprocessor procedures: `%PROC = ...` is an assignment, not a procedure; `THEN DO` / `ELSE DO` open a group; `%END LABEL;` naming the procedure closes it and its groups. `%DEACTIVATE` no longer drops the value: an assignment while inactive still sets it, and `%ACTIVATE` substitutes the current value.

2026-12-13 (PR 152 review, third round): `_preprocess`: the skipped preprocessor procedure keeps a stack of open groups by label (`proc_groups`); a nested `NAME: PROC` pushes its label, `END NAME` closes it and what it holds; a `THEN DO` inside a string opens nothing; `NAME: PROC(...) = v` is an assignment. An `%ACTIVATE`/`%DEACTIVATE` under an unread condition makes the name unknown (no substitution).

2026-12-13 (PR 152 review, fifth round): A skipped preprocessor procedure keeps each open group's labels (`proc_groups` of label sets, `_labels`), so `END LOOP;` closes `LOOP: DO` and the groups inside it.

2026-12-13 (PR 155, CodeRabbit's last review of PR 152): An `%ACTIVATE`/`%DEACTIVATE` under an unread condition makes the name inactive (not replaced) until an `%ACTIVATE` that surely runs; a later assignment does not bring it back.

2026-12-23 (bug hunt):
- `_preprocess.py`: `_DCL_HEAD` + `_extract_dcl_names` declare all comma-separated and factored items in `%DCL A CHAR, B CHAR;`; `_ASSIGN`/`_CONDITION`/`_value` accept double-quoted strings (`"..."`, including `""` escapes); `_replace_words` uses a single token scanner (`_REPLACE_TOKEN`) that skips quoted literal suffixes (`'1'B`, `'1'B4`, `'01'BX`) and numeric constants with float exponents (`1.5E-3`, `1E5`, `1.5D+2`).
- `declare_scanner.py`: `scan_entry_aliases` delegates to `scan_entry_declarations`, preserving factored `EXTERNAL('...')` aliases (`DCL (A EXT('REAL_A'), B EXT('REAL_B')) ENTRY;`); `_read_entry_item` records level-numbered structure items (`DCL 1 REC, 2 FOO FIXED;`) as local non-entry data declarations when `include_data=True` so they shadow outer `ENTRY RETURNS(...)` declarations.
- `parser.py`: `_resolve_calls` runs `_function_references` (now recognizing visible `GENERIC` function references such as `X = G(1)` unless shadowed) before `_expand_generics`, and runs `_entry_variable_candidates` (recording each candidate's declaration/assignment scope) before `_resolve_aliases` (which resolves `EXTERNAL('...')` aliases and `FETCH TITLE`s on entry-variable candidates).
- `entry_parser.py`: `parse_labelled_from_tokens` and `parse_from_tokens` advance past `ENTRY` options (`RETURNS(...)`, `OPTIONS(...)`) to `;` or `EOF` so `declare_spans` excludes them from `_function_references`.
- `call_parser.py`: `_qualified_tail` consumes balanced subscripts preceding `.name`/`->name` qualifiers (`CALL ARR(1).FN(X)`) so subscripted qualified entry variables are marked dynamic rather than emitting a phantom static dependency on the base array.

2026-12-23 (complexity burndown): `parsers/statements/_utils.py` extracts `_append_rendered_token()` from `collect_condition()` for string-literal suffix and adjacent-token rendering with unchanged behavior.

2026-12-23 (wave-2 bug hunt):
- `_preprocess.py`: `_match_percent_kw` skips whitespace and `/*...*/` comments between `%` and `IF`/`THEN`/`ELSE`; `_body_group_labels` tracks `WHEN(...) DO`, `OTHERWISE`/`OTHER DO`, and `THEN`/`ELSE DO` inside `%PROC` including inner labels (e.g. `WHEN('A') L1: DO; ... END L1;`); `pending_elses` stack (keyed by open group depth) pairs nested `%IF/%THEN %IF/%ELSE/%ELSE` correctly; one-statement `%IF <unknown> %THEN stmt;` applies `substitute()` consistently with `%DO ... %END`; labeled `%END OUTER;` performs multiple closure through matching `_Frame.labels`; `_CONDITION` recognizes ASCII `~=` alongside `^=`/`¬=`/`<>`.
- `_utils.py`: `_TWO_CHAR_OPERATORS` includes ASCII `~=`, `~<`, `~>` (and `parser.py` `_OPERATOR_CHARACTERS` includes `~`).
- `_margins.py`: `_strip_process_seq` strips fixed-80 cols 73-80 sequence/change tags from `*PROCESS` records before scanning so trailing-comma continuations are preserved.
- `declare_scanner.py`: `_find_generic_lparen` allows preceding attributes before `GENERIC (...)` (e.g. `DCL G INTERNAL GENERIC (...)`); `_apply_entry_attributes` detects implicit `ENTRY VARIABLE` from dimensions (`ARR(5)` / `DIM`, also recorded as `EntryDecl.dimensioned`), storage classes (`AUTOMATIC`, `STATIC`, `CONTROLLED`, `DEFINED`, `PARAMETER`, `ASSIGNABLE`), any `INIT`/`INITIAL` (including `INIT(NULL())`, `INIT(SYSNULL())`, `INIT((1)SUB1)`), and subordinate structure membership (level > 1, e.g. `DCL 1 S, 2 FN ENTRY ...`, while level-1 scalar `DCL 1 DATES EXTERNAL ENTRY` remains an entry constant), parsing attributes on structure members too.
- `parser.py`: `COLON` is no longer an unconditional `_STATEMENT_OPENERS` member — `_is_label_colon` / `_step_before_colon` verifies label, subscripted label (`L(1): CALL FOO;`, `L(2): DO;`), and condition-prefix colons so `EXEC SQL` `:END`/`:CALL` and `DCL A(1:DO)` never open statements; `_identifier` skips `DCL` bodies cleanly via `_skip_declare` and excludes `DEFINE STRUCTURE`/`ALIAS`/`ORDINAL` and `EXEC SQL`/`CICS`/`DLI` spans via `_skip_statement_with_includes` (preserving inline `%INCLUDE`/`%COPY` directives while continuing to exclude trailing structure items from `_function_references`); `_expand_generics` checks inner `DCL` and `PROC` shadowing via `_visible_generic_members`; `is_internal` treats inner `ENTRY VARIABLE`, parameter, and `BUILTIN` declarations as shadowing outer procedures; `_call_args_pos` distinguishes dimensioned entry-variable element reads (`FP = ARR(1);`, `CALL CB(ARR(1));`) from invocations (`X = ARR(1)(42);`, `Y = ARR(1)();`) while `_is_callable_reference` allows scalar entry-variable calls with arguments (`X = FP(1)`, `X = FP()`) and `_is_non_call_next` excludes subscripted LHS assignments (`ARR(1) = SUB;`).

2026-12-29 (wave-3 bug hunt):
- `_preprocess.py`: `%SELECT [(expr)];` tracks selection state on `_Frame` (`select_expr`, `select_matched`), `_select_arm` handles `%WHEN (...)` (`_split_when`, `_eval_when`) and `%OTHERWISE`/`%OTHER` (`_split_otherwise`), stripping arm prefixes on single-statement and `%DO` bodies and blanking dead arms; `_ACTIVATION` / `_ACTIVATION_ITEM` accept `RESCAN`/`NORESCAN`/`SCAN`/`NOSCAN` options on comma-separated `%ACTIVATE` items without stealing `%ACT = ...`; `condition()` strips balanced outer parentheses via `_strip_outer_parens` so `%IF (A = 'X')` evaluates and blanks dead `%ELSE`; `_REPLACE` / `_record_replace` support Enterprise PL/I `%REPLACE name BY literal;` (strings and numeric literals) for both substitution and `%IF`/`%SELECT` evaluation.
- `parser.py`: `_skip_preprocessor_statement` and `_preprocessor` handle `%WHEN (...)` (`_skip_preprocessor_when` + `_unit_starts` mark) and `%OTHERWISE`/`%OTHER` (`_is_percent_opener`) so single statements after preprocessor select arms are parsed even when left unexpanded.

2026-12-31 (wave-4 bug hunt):
- `declare_scanner.py` & `parser.py`: `_NAME_TYPES` (`KEYWORD_TYPES | {TokenType.IDENTIFIER}`) is accepted for `ENTRY`, `GENERIC`, `INIT(...)` target names, and `_function_references` (while `_is_non_call_context` still excludes statement-opening keywords such as `SELECT (X);`).
- `_preprocess.py`: `_values_equal` compares numeric literals numerically (`+1 == 1`, `00 == 0`) in `condition()` and `_match_when_value()`; `_extract_dcl_items` / `_record_dcl` honor `NOSCAN` on `%DCL`/`%DECLARE` (simple and factored) by marking variables inactive until `%ACTIVATE`; `_record_replace` keeps raw quoted string constants in `replace_values` for source substitution while preserving unquoted values in `values` for `%IF`/`%WHEN`.


