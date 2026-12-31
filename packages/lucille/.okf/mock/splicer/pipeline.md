---
type: Module
title: Splicer Pipeline
description: Orchestration, span detection, statement splicing mechanics, driver insertion, program headers, tally naming, and DATA DIVISION EXEC/SQLCA transforms.
tags: [splicer, orchestrator, source-map, insertion, naming, headers, sqlca]
timestamp: 2026-12-19T00:00:00Z
---

# Splicer Pipeline

Core codegen plumbing in `src/lucille/mock/splicer/`: `orchestrator.py`, `insertion.py`, `naming.py`, `headers.py`, and `sqlca.py`, together with span detection in `src/lucille/mock/analysis/source_map.py` and low-level line edits in `src/lucille/mock/_source_edits.py`.

Everything edited here is **normalized free-form COBOL** (`lucille.cobol.preprocess.normalize_fixed_format` output), never the raw file: AST `SourceLocation.line` values index into that normalized text. Every split of COBOL text indexed by an AST line number MUST use `lucille.core.lines.split_source_lines` (`\n`, `\r\n`, `\r` only — never `str.splitlines()`, which splits on `\f`/VT/NEL/U+2028 and shifts subsequent splices). Inline `*>` comment stripping across `orchestrator.py`, `insertion.py`, `sqlca.py`, `real_files.py`, and `cics_wire.py` delegates to `lucille.mock._lines` (`find_inline_comment`, `strip_inline_comment`, `split_inline_comment`).

## Contents

- [Orchestration and pass order](#orchestration-and-pass-order)
- [Splice-point detection](#splice-point-detection)
- [Statement splicing mechanics](#statement-splicing-mechanics)
- [Driver insertion and headers](#driver-insertion-and-headers)
- [Tally-field naming](#tally-field-naming)
- [DATA DIVISION EXEC and SQLCA](#data-division-exec-and-sqlca)
- [See also](#see-also)

## Orchestration and pass order

`orchestrator.splice_program` and `orchestrator.splice_program_with_origins` drive the `_Splice` dataclass in a fixed pass sequence:

1. `classify_sites` — classifies each boundary statement as `"mock"`, `"exec"`, or `"trap"`.
2. `nest_sites` — links inner boundary sites residing inside another spliced site's lifted clause bodies (`boundary_parents`).
3. `splice_sites` — builds each site's replacement via `site_replacement` (dispatch, EXEC trap, or real-wire block), wraps EXEC CICS terminator plans, and applies `_with_use_procedures` (matching declarative sites by AST statement identity via `uses.declarative_statement_ids`, not paragraph name, so section-direct sites receive `PERFORM <section>` before mocked `GENERATE <detail-group>` for `USE BEFORE REPORTING` and `USE AFTER EXCEPTION/ERROR` dispatch for file I/O).
4. `splice_whenever` — replaces PROCEDURE DIVISION `EXEC SQL WHENEVER`, SQL declarations (`DECLARE`/`INCLUDE`/`BEGIN|END DECLARE SECTION`), and `EXEC CICS HANDLE/IGNORE CONDITION` sites with `CONTINUE`.
5. `splice_answered` — splices answered `STOP literal` and screen `DISPLAY` sites.
6. `splice_terminators` — replaces planned `STOP RUN` / `GOBACK` / `EXIT PROGRAM` sites.
7. `splice_gotos` — replaces planned `GO TO <exit-only-paragraph>` sites using precomputed `GotoExitPlan.span`.
8. `splice_flows` — replaces `MOCK PARAGRAPH` / `MOCK SECTION` header lines (leaving bodies physically unmoved).
9. `insert_probes` — inserts `FlowProbePlan` counters after paragraph headers (`sentence=True` appends a period) or before branch-arm statements (`sentence=False`). When a branch-arm statement shares its line with `IF`/`ELSE`/`WHEN` (`split_column`), `insert_probes` records a line split instead.
10. `insert_chain_checks` — inserts `IF UT-EARLY-EXIT = "Y" EXIT PARAGRAPH|SECTION END-IF` after intermediate chain `PERFORM` statements.
11. `extend_loops` — injects loop-limit `UNTIL` prefixes in place.
12. `apply_with_origins` / `apply` — applies `_apply_splits` first (splitting branch-probe lines into `[before, count_lines, rest_at_col]`, right-to-left for multiple probes on one line; if a site splice starts on that line, splits its first replacement line / `span_lead`), validates every operation via `_validate_ops` (raising `ValueError` on `start > end`, overlapping replacement spans, or mid-span insertions strictly inside `[start, end)`), and executes all replacements and insertions in one **bottom-up pass** ordered by `(end, 1 if kind == "insert" else 0)` descending.

`splice_program_with_origins` returns `(spliced_lines, origins)` with exact 1-based normalized source line origins (`int | None`) for every emitted line, paired downstream with `sqlca.transform_data_division_exec_with_origins` and `insertion.insert_driver_with_origins`. Both `splice_program` and `splice_program_with_origins` accept `decimal_comma: bool | None = None` (defaulting via `_has_decimal_point_is_comma` source scan) and pass it into `build_site_dispatch`.

### Load-bearing orchestration invariants

- **Bottom-up application**: every span is computed up front against pre-splice 1-based line numbers, then applied in descending end-line order so inserted lines never shift unapplied spans. Ordering inserts before replaces at the same `end` (in descending sort, `(end, 1)` runs before `(end, 0)`) guarantees post-line insertions at `line == end` land *after* the replacement body rather than between the commented-out original and its replacement.
- **Dedup by `id(statement)`**: multiple `BoundarySite` entries can reference one physical AST statement; `seen_statement_ids` guarantees exactly one splice per physical statement.
- **Nested-span invariant**: a nested site reaching the splicer without a validated `site.span`, or a top-level site with a non-empty `unspliceable_reason`, raises defensively (the refusal gate must catch both first).
- **Trailing-period propagation**: if the last non-blank code line of a replaced span ends with `.` (`_span_ends_sentence`), `_end_sentence` appends `.` to the replacement's last line so the sentence does not bleed into the next paragraph header. Flow-mock header splices bypass this because their replacement is already sentence-complete.
- **Unmocked non-EXEC sites** stay untouched (plain COBOL; reachability refusal gates already rejected any reachable unmocked site).
- **Post-splice SQLCA ordering**: `src/lucille/mock/engine/run_suite.py` (`_SuiteRun.build`) runs `sqlca.transform_data_division_exec` **after** `splice_program`. Expanding `EXEC SQL INCLUDE SQLCA` inserts lines in the DATA DIVISION; running it earlier would shift every PROCEDURE DIVISION `SourceLocation.line`. A read-only pre-pass collects `UNSUPPORTED_DATA_DIVISION_EXEC` refusals early and discards its transformed text.

## Splice-point detection

`lucille.cobol`'s `SourceLocation` gives only a statement's start line. `analysis/source_map.py` derives replacement end lines differently for top-level and nested sites:

- **Top-level sites** (`collect_boundaries` + `statement_span`): span runs from the statement's start line to one line before the next SECTION header (`procedure._sections.values()`), paragraph header, or statement start (or EOF).
  - **Compiler-directing lines**: `_trim_trailing_blank_lines` (shared by `statement_span`, `nested_statement_span`, and `_nested_site_span`) cuts every span before the first line after start beginning with `>>` (`>>IF`/`>>ELSE`/`>>END-IF`/`>>DEFINE`) or `REPLACE\b`, then trims blank lines.
  - **Listing-control lines**: `EJECT`, `SKIP1/2/3`, and `TITLE '...'` are walked back over like blank lines so the replaced statement's own last code line decides `_span_ends_sentence`.
  - **SECTION headers**: both `collect_boundaries` and `collect_scope_map` include every `X SECTION.` header as a `top_level=True` boundary so a paragraph's last statement never swallows the following section header.
  - **Phantom `"."` paragraphs**: `collect_boundaries` filters out paragraphs where `paragraph.paragraph_name.strip(".") == ""` (emitted by `lucille.cobol` for a sentence-terminating period after `EXEC ... END-EXEC`), preventing EXEC spans from cutting short of `END-EXEC`.

### Top-level own-line guard

Because top-level splices comment out whole lines, `annotate_nested_sites` inspects every top-level `BoundarySite` (`_top_level_site_problem`) and records `site.unspliceable_reason` (leaving `site.span = None`):

1. Non-blank text before the statement's column on its start line → `"does not start its own line"`.
   - **Closed-sentence exception**: when that leading text is code ending with a period (`source_map.closed_sentence_lead`, with no quoted literal, `*>` comment, or paragraph/SECTION header), the site owns its line after all; `site.span_lead` stores the leading sentence and `orchestrator._with_lead` re-emits it on its own line before the replacement.
2. Another `top_level=True` `ScopeBoundary` on the same line at a different column → `"shares its line with another statement or paragraph header"`.

`refusal.check_test_case` converts a matched site's reason into `UNSUPPORTED_MOCK_TARGET_LAYOUT`; `refusal.check_nested_exec` converts an EXEC site's reason into `UNSPLICEABLE_EXEC`.

### Nested sites

`collect_scope_map` re-lexes the normalized source with `CobolLexer` to locate block keywords (`ELSE`, `WHEN`, `END-IF`, ...), unions them with statement starts at all depths and clause-header positions (`clause_bodies.clause_header_positions`), and excludes tokens inside `EXEC ... END-EXEC` ranges (`_exec_range` / `_inside_exec_range`).

`annotate_nested_sites` (idempotent; must run before refusal gates and splicing) stamps each nested site with either a validated `.span` or `.unspliceable_reason`:

- Must own its start line (own-verb terminators in `_VERB_TERMINATORS` are exempt), the next boundary must own its line, and EXEC spans must contain `END-EXEC`.
- A nested site with its own clause bodies (`READ ... AT END ... END-READ`, `CALL ... ON EXCEPTION ... END-CALL`, `RETURN ... AT END ... END-RETURN`) is spanned by `_nested_clause_site_span` up to its matching explicit `_VERB_TERMINATORS` word (`END-RETURN` included). Inner statements of the same kind pair innermost-first; an unterminated inner steals the outer's terminator and refuses. Anything other than `.` after the terminator on its line also refuses.
- Sites nested inside another boundary's clause body (`nested_in_boundary`) are spanned when eligible under `_NESTABLE_BOUNDARY_TYPES`; see [dispatch-and-clauses.md](dispatch-and-clauses.md#boundaries-inside-clause-bodies).

## Statement splicing mechanics

`src/lucille/mock/_source_edits.py` provides the low-level primitives shared across the splicer:

- `comment_and_replace(lines, start_line, end_line, replacement)` — prefixes every non-blank line in `[start_line, end_line]` (1-indexed inclusive) with `      *> ` and inserts `replacement` immediately after. Commenting instead of deleting keeps original text visible as an audit trail.
- `replace_columns` — overwrites an exact column span space-padded to identical width, preserving both line numbers and column offsets (used for `SET ADDRESS OF`, `DFHRESP`, `PROCEDURE DIVISION USING` blanking, and waived CICS macros).
- `insert_lines_after` — inserts lines immediately after a target line while preserving the original statement (used for terminator chain checks and probes).

## Driver insertion and headers

`splicer/headers.py` and `splicer/insertion.py` handle structural placement and compiler-compatibility rewrites:

- **Multi-line headers (`headers.py`)**: `starts_header(lines, index, first, second)` (`is_procedure_division`, `is_data_division`, `is_working_storage`) matches division/section headers even when split across lines (e.g. `PROCEDURE` / `DIVISION` / `.`).
- **Unterminated `PROGRAM-ID` (`headers.terminate_program_id`)**: appends `.` after the `PROGRAM-ID` name (and any `IS COMMON/INITIAL/RECURSIVE PROGRAM` words on that line, before any `*>` comment) when omitted — IBM Enterprise COBOL warns, GnuCOBOL rejects. Handles standalone `.` after `PROGRAM-ID` and avoids `PROGRAM-ID-*` prefix collisions.
- **Driver insertion (`insertion.insert_driver` / `insert_driver_with_origins`, backed by `_DriverInserter`)**: injects `DriverArtifact.working_storage_lines` into `WORKING-STORAGE SECTION` (creating the section if needed) and prepends `DriverArtifact.procedure_lines` as the first paragraphs of `PROCEDURE DIVISION` (after any `DECLARATIVES`).
- **End-of-program trap (`_insert_end_of_program_trap`)**: appends `UT-PROGRAM-END. EXIT.` (when `program_end=True`) ahead of the `UT-END-OF-PROGRAM` safety trap, using `DriverArtifact.token` when framed protocol markers are active.
- **Recursive call-frame marking (`insertion.mark_recursive` / `has_initial_clause`)**: adds `IS RECURSIVE` to `PROGRAM-ID` (and rewrites `INITIAL` to `RECURSIVE`, since GnuCOBOL aborts with `attempt to CANCEL active program` when an `IS INITIAL` program returns from `CALL "LUCILLE-RUN-CASE"`, while `UT-RESET-WORKING-STORAGE` already resets per-case state). Matches `RECURSIVE`/`INITIAL` only as whole COBOL words (hyphens included) outside quoted literals (`_blank_literals`) and `*>` comments (`_split_comment`), skips fixed-format comments, and scans past blank/comment lines after `PROGRAM-ID.`. `has_initial_clause(lines)` lets `engine/checks.py` warn when `IS INITIAL` will be replaced.
- **Comment entries & redundant periods**: `comment_out_comment_entries` comments obsolete IDENTIFICATION DIVISION comment entries (`AUTHOR`, `INSTALLATION`, ...). `comment_out_redundant_periods` turns standalone redundant `.` lines in `PROCEDURE DIVISION` into `*>` comments in place so GnuCOBOL 3.2's `ignoring redundant .` warning does not shift `-ftraceall` line numbers; it finds `*>` outside literals, skips `COPY`/`REPLACE` directives without perturbing sentence tracking, and preserves every standalone `.` while a `REPLACE` rule is active (`_replacing_after`).

## Tally-field naming

`splicer/naming.py` owns deterministic harness identifiers and assignment helpers:

- **`TallyRegistry` & `naming.tally_name(category, key)`**: pure function of `(category, key)` so generated mock bodies never shift when cases are added, reordered, or filtered (`--case`/`--tag`):

| Category | Body format | Example |
|---|---|---|
| `CALL` (static, quoted) | key only | `MOCK CALL "PGMA"` → `UT-PGMA-TALLY` |
| `DYNCALL` (bare identifier) | `CALL <key>` (never collides with static `CALL`) | `MOCK CALL WS-PGM` → `UT-CALL-WS-PGM-TALLY` |
| All other categories | `<category.keyword> <key>` | `MOCK OPEN IN-FILE` → `UT-OPEN-IN-FILE-TALLY` |

- **Length cap & hashing**: body text collapses non-COBOL-word chars to `-` and caps at 21 chars so `"UT-" + body + "-TALLY"` stays within IBM's 30-char COBOL word limit. If truncated or sanitized beyond case/spaces, the body is trimmed to 16 chars plus a 4-hex-digit SHA-1 of `"<category>:<key>"` (e.g. `UT-READ-CUSTOMER-MA-66B4-TALLY`); numeric suffixes (`-2`, `-3`) are only a last resort for hash collisions or case/space-vs-hyphen pairs.
- **Suite paragraph name**: `driver.suite_paragraph_name` (`_SUITE_PARAGRAPH_NAME_RE`) applies the same collapse-and-strip rule and caps `UT-TESTSUITE-*` at 30 chars (IBM Enterprise COBOL limit; the DISPLAY marker still shows the full suite name).
- **Field widths**: `UT-FAIL-COUNT` and every `UT-*-TALLY` are `PIC 9(9)` (never wrap at 10,000); `UT-CURRENT-CASE` is `PIC X(9)` (supports suites past 999 cases, matching `f"{index:03d}"` and `WHEN "{index:03d}"` literals).
- **Ordering & site tallies**: `ORDER_SEQUENCE` (`UT-CALL-ORDER`) plus `-FIRST`/`-LAST` twins are declared only for keys referenced by ordering `VERIFY`s; `registry.count_lines(category, key)` updates them alongside the tally. `TallyRegistry.site_tally` allocates `UT-SITE-<line>-TALLY` / `UT-SITE-<line>-CASE` lazily when a mock body references `UT-SITE-TALLY`.
- **Level-88-safe assignment**: `naming.assign(value, target)` emits `SET <target> TO TRUE|FALSE` for `TRUE`/`FALSE` values and `MOVE <value> TO <target>` otherwise (used by `ROWS`, `TERMINAL`, setup, and hook moves).
- **Re-OPEN `ROWS` rewind**: `naming.rewinds_on_open` matches `READ` mocks and case-insensitive `SQL` `FETCH` prefixes (`key.upper().split()[:1] == ["FETCH"]`), and `orchestrator._open_rewind_lines` indexes `READ` mocks by bare file name (`key.split()[0].upper()`) so `OPEN` rewinds qualified `MOCK READ <file> NEXT|PREVIOUS ROWS` mocks as well as unqualified ones.

## DATA DIVISION EXEC and SQLCA

`splicer/sqlca.py`'s `transform_data_division_exec` (and `transform_data_division_exec_with_origins`) handles all DATA DIVISION `EXEC SQL` blocks **after** `splice_program`:

| DATA DIVISION construct | Transform |
|---|---|
| `EXEC SQL INCLUDE SQLCA END-EXEC` | Replaced by `SQLCA_FIELDS` (136 bytes matching `SQLCABC`: `SQLCAID`, `SQLCABC`, `SQLCODE`, `SQLERRM`/`SQLERRML`/`SQLERRMC`, `SQLERRP`, `SQLERRD OCCURS 6`, `SQLWARN0`–`7`, plus `SQLEXT` holding `SQLWARN8`/`9`/`A` and `SQLSTATE`). Binary fields (`SQLCABC`, `SQLCODE`, `SQLERRML`, `SQLERRD`) use IBM big-endian `COMP` (not native `COMP-5`). |
| `EXEC SQL BEGIN/END DECLARE SECTION END-EXEC` | Commented out; enclosed host variables remain plain COBOL. |
| `EXEC SQL DECLARE ... TABLE ... END-EXEC` | Commented out (declarative only). |
| `EXEC SQL DECLARE <cursor> CURSOR ... END-EXEC` | Commented out (`OPEN`/`FETCH`/`CLOSE` are PROCEDURE DIVISION boundary sites). |
| `EXEC SQL INCLUDE <member>` | Expanded via public `lucille.cobol.preprocess.expand_copybooks` on a synthetic `COPY <member>.` snippet (`--copybook-path`), spliced in, and re-scanned in place (commenting any embedded `DECLARE TABLE`); `_next_splice_end` adjusts `include_splice_end` by any line-count delta. Missing path/member → `UNRESOLVED_COPYBOOK`; nested `EXEC SQL INCLUDE` → `UNSUPPORTED_DATA_DIVISION_EXEC` (one level only). |
| Anything unrecognized | `UNSUPPORTED_DATA_DIVISION_EXEC` (fail closed). |

- **Post-parse reset invariant**: generated `SQLCA` and resolved `EXEC SQL INCLUDE <member>` fields are spliced after parsing and are invisible to `reset.py`'s AST walk. `sqlca.sqlca_reset_lines` adds `INITIALIZE SQLCA` plus `SQLCAID`/`SQLCABC` eye-catchers when lu mock generated the `SQLCA`; included non-SQLCA host structures must be populated by mock bodies or `ROWS`.
- **Literal, comment, and shared-line hardening**: `_search_outside_literals` (via `_in_literal`) ignores `EXEC SQL`/`END-EXEC` inside `'...'`/`"..."` literals, and inline `*>` comments are stripped via `lucille.mock._lines`. `_shared_line_problem` refuses `UNSUPPORTED_DATA_DIVISION_EXEC` if non-blank code precedes `EXEC SQL` on the start line or follows `END-EXEC[.]` on the end line.

## See also

- [splicer.md](../splicer.md) — routing page and pipeline overview
- [dispatch-and-clauses.md](dispatch-and-clauses.md) — site/flow dispatch, captures, CICS EIB/DFHRESP, clause lifting
- [control-and-linkage.md](control-and-linkage.md) — linkage neutralization, terminators, GO TO simplification, state reset
- [driver-and-recording.md](driver-and-recording.md) — test driver scaffold, snapshots, real programs, behaviour/recording
- [real-files-and-wire.md](real-files-and-wire.md) — real files, foreign keys, semantic diffs, broker/CICS/DL-I wire
- [analysis.md](../analysis.md) — `mock_surface` and refusal gates upstream of splicing
