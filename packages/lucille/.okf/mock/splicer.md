---
type: Module
title: Splicer
description: Turns mock_surface boundary sites into spliced COBOL source — dispatch blocks, tally fields, WORKING-STORAGE reset, and the generated SQLCA.
tags: [splicer, injection, cobol-source]
timestamp: 2026-12-15T16:15:00Z
---

# Overview

The splicer is the codegen back-end: it takes a `MockSurface` (boundary
sites found by [analysis](analysis.md)'s `mock_surface`) plus a parsed
`MockTestSuite` ([dsl](dsl.md)) and produces the final COBOL text that
`lu mock run`/`lu mock generate` compiles with GnuCOBOL. Everything it
edits is **lucille.cobol's normalized free-form text**
(`lucille.cobol.preprocess.normalize_fixed_format` output), never the
original file — `SourceLocation.line` values from the AST are indexed into
that normalized text, so splicing the original would corrupt line offsets.
See [integration](integration.md).

**Line splitting (2026-09-27):** every split of COBOL source text that is
later indexed by an AST line number goes through
`lucille.core.lines.split_source_lines` (`\n` / `\r\n` / `\r` only, as
lucille.cobol counts records), never `str.splitlines()` -- that also breaks on
form feed / VT / `\x1c`-`\x1e` / NEL / U+2028, so a page-eject `\f` in a
comment line shifted every later splice one line early (the mock replaced
the statement before the CALL and the real CALL ran). The rule is agreement
with lucille.cobol, which (from 1.9 on, and so on every release the >= 4.0.0
floor allows) numbers records on `
` / `
` / `
` only.

```
MockSurface (boundary sites)  ─┐
MockTestSuite (parsed .cut)   ─┼─▶ orchestrator.splice_program ──▶ spliced lines
normalized COBOL lines        ─┘        │
                                         ├─ source_map: site → (start,end) span
                                         ├─ injector: span → EVALUATE dispatch / EXEC trap
                                         ├─ naming.TallyRegistry: (category,key) → UT-*-TALLY
                                         └─ stub_writer: comment span, insert replacement

driver.build_driver ──▶ UT-TESTSUITE-*/UT-TESTCASE-*/UT-RESET-WORKING-STORAGE
                        paragraphs, prepended as the new PROCEDURE DIVISION
                        entry point (original first paragraph never runs
                        automatically again)

reset.reset_move_lines ──▶ MOVE/INITIALIZE lines consumed by build_driver
                            as UT-RESET-WORKING-STORAGE's body

sqlca.transform_data_division_exec ──▶ runs on DATA DIVISION AFTER
                                        splice_program (see below), independently
```

**`splice_program`'s passes (R5, 2026-11-24; updated 2026-12-15).** `orchestrator.splice_program` (and `splice_program_with_origins`, F42) drives a `_Splice` dataclass, one method per pass, in this order: `classify_sites` (pass 1: "mock" / "exec" / "trap" per boundary statement), `nest_sites` (sites inside another spliced site's clause bodies), `splice_sites` (each site's dispatch from `site_replacement`, wrapped for an EXEC CICS terminator plan; `_with_use_procedures` matches declarative sites by AST statement identity via `uses.declarative_statement_ids` rather than paragraph name so section-direct sites still receive `PERFORM <section>` before mocked `GENERATE <detail-group>` for `USE BEFORE REPORTING` and `USE AFTER EXCEPTION/ERROR` dispatch for file I/O), `splice_whenever`, `splice_answered` (STOP literal / screen DISPLAY), `splice_terminators`, `splice_gotos`, `splice_flows`, `insert_probes`, `insert_chain_checks`, `extend_loops` (UNTIL prefixes, in place), then `apply_with_origins` / `apply` validates spans (`_validate_ops` raises `ValueError` on `start > end`, overlapping replacement spans, or mid-span insertions strictly inside `[start, end)`, F11) and runs every replace and insert in one bottom-up pass ordered by `(end, 1 if kind == "insert" else 0)` descending so post-line insertions at `line == end` always land after the replacement body rather than between the commented-out original and its replacement. `splice_program_with_origins` returns `(spliced_lines, origins)` with exact 1-based normalized source line origins (`int | None`) for every emitted line, paired with `sqlca.transform_data_division_exec_with_origins`.

**M3a Splicer Hardening (2026-12-15):**
- **Shared wire helpers (`splicer/_wire_common.py`, F45)**: centralizes `CASE_FIELD`, `GET_CHUNK`, `PUT_CHUNK`, `MAX_OPERAND`, `WIRE_*` names, and `escape_cobol_literal`, `string_literal_pieces`, `move_literal`, `wire_put_number_lines`, `wire_put_bytes_lines`, `wire_get_lines`, `wire_exec_lines`, `cobol_paragraph`, `wire_exchange_lines` across `cics_wire.py`, `dli_wire.py`, and `broker_splice.py`. `cics_wire.parse_cics_command` uses `split_source_lines` (F18) and `_lines.strip_inline_comment` (F46).
- **Broker >4096-byte transport (`splicer/broker_splice.py`, F17)**: widens `UT-BROKER-REQ`, `UT-BROKER-RES`, `UT-BROKER-VAL`, `UT-BROKER-PART` to `PIC X(65536)` (`BROKER_BUFFER_SIZE`), emits `|__RES_CHUNK=4000` as its own `STRING` operand line after `head` (preserving `__SHAPES` chunk alignment), and reassembles `__LUCILLE_RES_PART__|` / `__LUCILLE_RES_LAST__|` frames into `UT-BROKER-RES` via reference modification.
- **Free-form `rewrite_assigns` & framed-token case staging (`splicer/real_files.py`, F16 & F12)**: `_code_area` never truncates normalized free-form lines (including 73–80-char lines with period-terminated targets at col 73) while still trimming cols 73–80 identification-area tags on 80-col fixed-format NIST cards (both blank and 6-digit sequence-numbered, blanking cols 1–6 sequence digits while preserving offsets) and inline `*>` comments via `_lines.strip_inline_comment`. `insert_case_staging` matches both unframed and token-framed `CASE <id> END` markers via `_CASE_END_RE`.
- **Protocol framing & `RETURN-CODE` (`splicer/driver.py`, `splicer/insertion.py`, F12 & F48)**: `build_driver` accepts optional `token: str | None = None` (emits `__LUCILLE__[<token>] ` via `marker_prefix`, stored on `DriverArtifact.token` for `insertion.py`'s `UT-END-OF-PROGRAM` trap) and `emit_return_code: bool = False` (emits `<prefix>RC <case_id>: <RETURN-CODE>` before `CASE <id> END`). EXPECT/VERIFY negation tables delegate directly to `model.EXPECT_FAIL_CONDITIONS` and `model.verify_fail_condition`.
- **Inline `*>` comment stripping (F46)**: `cics_wire.py`, `sqlca.py`, `real_files.py`, `orchestrator.py`, and `insertion.py` all delegate to `lucille.mock._lines` (`find_inline_comment`, `strip_inline_comment`, `split_inline_comment`).

**Ordering correction (fixes audit finding 7.1 — this file previously said
SQLCA ran "before any of the above"):** `src/lucille/mock/engine/run_suite.py`'s `_SuiteRun.build`
calls `transform_data_division_exec` **after** `splice_program`, not before.
The reason is line-number safety, not codegen convenience: every
PROCEDURE DIVISION splice span in `splice_program` is computed from
`SourceLocation.line` values the AST assigned against the pre-SQLCA-transform
text. `transform_data_division_exec` inserts/removes lines in the DATA
DIVISION (the generated `SQLCA_FIELDS` block is longer than the one-line
`EXEC SQL INCLUDE SQLCA END-EXEC.` it replaces); running it first would
shift every PROCEDURE DIVISION line number the splicer's spans depend on,
corrupting every span in a program that uses `INCLUDE SQLCA`. The CLI does
call `transform_data_division_exec` once, read-only-style, **before**
`splice_program` too — but only to collect `UNSUPPORTED_DATA_DIVISION_EXEC`
refusal reasons up front (so a bad DATA DIVISION EXEC SQL block is reported
before any compile attempt); it discards that call's transformed lines and
re-runs the transform for real after splicing, on the post-splice `lines`.

One compiled binary serves an entire TESTSUITE (Global Constraint), which
drives most of the design here: all TESTCASEs share one physical copy of
each mocked statement, so dispatch must happen at runtime via
`UT-CURRENT-CASE`, and WORKING-STORAGE must be explicitly reset between
cases rather than relying on process restart.

# Splice-Point Detection (source_map.py)

lucille.cobol's `SourceLocation` gives only a statement's **start** line.
`source_map.py` derives the *end* of a replacement span two different ways
depending on whether the site is top-level or nested.

**Top-level sites** (`collect_boundaries` + `statement_span`): the span
runs from the statement's start line to one line before the next
SECTION-header/paragraph-header-or-statement-start, or EOF if it's the
program's last statement. `collect_boundaries` walks every SECTION header
(`procedure._sections.values()`, keyed by `.location.line`), every
paragraph (including nested `_sections`), and every statement's
`.location.line`.

**Compiler-directing lines end every span (#310):** `normalize_fixed_format`
keeps `>>IF`/`>>ELSE`/`>>END-IF`/`>>DEFINE` and `REPLACE ... .`/`REPLACE OFF.`
lines, but they are not AST statements, so no boundary list has them.
`_trim_trailing_blank_lines` (shared by `statement_span`, `nested_statement_span`
and `_nested_site_span`, so mock splices and GOBACK/STOP RUN neutralization
alike) first cuts the span before the first line after the start whose text
begins with `>>` or `REPLACE\b`, then trims blank lines. Before this a
directive directly after a mocked statement was commented out with it: a lost
`REPLACE OFF.` silently kept the REPLACE active over later code, a lost
`>>END-IF` failed cobc after a clean lint.

**Listing-control lines are walked back over (2026-11-13 benchmark):**
`EJECT`, `SKIP1/2/3` and `TITLE '...'` also survive normalization and are no
AST statement. The trim walks the span's end back past them like blank lines
(not a cut: IBM allows them anywhere, even mid-statement), so the replaced
statement's own last line decides `_span_ends_sentence`. Before this the span
ran through the `EJECT` between two paragraphs, its "last code line" had no
period, and the replacement left the sentence open before the next header
(46 of a real codebase's programs failed cobc).

**SECTION headers are boundaries (2026-07-07 fix, audit finding 2.2):**
before this fix `collect_boundaries` collected only paragraph headers and
statement starts, so a paragraph's last statement immediately followed by
an `X SECTION.` header (no intervening paragraph header) had no boundary
between them — its span extended over and commented out the following
section header. Verified concretely: span `(6, 7)` swallowing a
`NEXT-SEC SECTION.` line. If that previous section were itself PERFORMed
as a section (see [analysis](analysis.md)'s PERFORM-section reachability
fix), its extent would then silently include the following section's
paragraphs too. `collect_scope_map` gained the identical fix, as a
`top_level=True` `ScopeBoundary` — both maps must agree on where a
top-level span may legally end.

**Phantom `"."` paragraphs**: lucille.cobol emits a paragraph literally named
`"."` for the sentence-terminating period line after an `EXEC ... END-EXEC`
block (verified empirically — a program with two EXEC SQL paragraphs
yields two extra `"."` paragraphs anchored at the END-EXEC lines).
`collect_boundaries` filters these out by checking
`paragraph.paragraph_name.strip(".") == ""`: treating one as a real
boundary would cut an EXEC statement's span one line short of its
END-EXEC, leaving a dangling END-EXEC in the spliced output.

## Top-Level Own-Line Guard (2026-07-07 fix, audit finding 2.1)

Before this fix, only NESTED sites got a "does this statement own its
source line(s)" check — top-level sites had none. Because a top-level
splice comments out *whole lines* (`_source_edits.comment_and_replace`),
that meant sibling code sharing a top-level boundary statement's line was
silently deleted: `MOVE 1 TO WS-A CALL "X" USING WS-A.` on one line got
its entire line commented out, deleting the MOVE, and the program still
compiled — a silent correctness bug, not a loud refusal. Same class: a
one-line paragraph `P1. CALL "X".` lost its paragraph header; two mocked
statements sharing one line could corrupt each other's replacement.

`annotate_nested_sites` now also walks every **top-level** `BoundarySite`
(previously it skipped anything with `site.nested is False`) and computes
`_top_level_site_problem`: a `str | None` reason stored in
`site.unspliceable_reason` (the site's `.span` stays `None` for top-level
sites — their replacement span still comes from `statement_span`, not this
field). The check is deliberately narrower than the nested one, because a
top-level span already extends up to (but not including) the *next*
boundary line — the only way sibling code can be swallowed is by sharing
the **start** line:

1. Text before the statement's column on its start line (`lines[start-1][:col-1].strip()`)
   → `"does not start its own line"` (catches both mid-line siblings and
   one-line paragraph headers, since a paragraph header text before the
   statement fails the same check).
2. Another top-level `ScopeBoundary` (`b.top_level` — a different
   statement or a paragraph/SECTION header) on the same line, at a
   different column → `"shares its line with another statement or
   paragraph header"` (this is what makes two mocked statements on one
   line mutually refuse instead of corrupting each other: the first
   statement fails check 2, the second fails check 1).

Exception (2026-11-02, NIST CCVS85's `PERFORM END-ROUTINE THRU
END-ROUTINE-13. CLOSE PRINT-FILE.`): when the text before the statement is
code that ends with a period, it is a finished sentence of its own
(`source_map.closed_sentence_lead`; a quoted literal or `*>` comment in it
disqualifies it). The site then owns its line after all: `span_lead` holds
that text and every splice of the site (mock dispatch, terminator, WHENEVER)
emits it back unchanged on a line of its own ahead of the replacement
(`orchestrator._with_lead`), as for a nested site's clause header. A
paragraph or SECTION header in that text (`P1. CALL "X".`, a header line
MOCK PARAGRAPH splices) and anything after the statement on the line still
refuse.

`refusal.check_test_case` turns a matched top-level site's
`unspliceable_reason` into `UNSUPPORTED_MOCK_TARGET_LAYOUT`;
`refusal.check_nested_exec` turns an EXEC site's into `UNSPLICEABLE_EXEC`
(EXEC sites are stubbed program-wide regardless of mock/reachability, so
that check lives in the whole-program EXEC gate, not the per-case one).
`orchestrator.splice_program` raises defensively if a top-level site with
a nonempty `unspliceable_reason` reaches it anyway — the refusal gate is
supposed to have caught it first, mirroring the existing nested-span
invariant check.

**Nested sites** (inside IF/ELSE, EVALUATE WHEN, inline PERFORM) need a
richer map because the AST has no location data for block words (ELSE,
WHEN, END-IF, ...) — "whatever comes next" from the plain boundary list
could be a terminator the span must not swallow. `collect_scope_map`
re-lexes the normalized text with `CobolLexer` to recover every scope-word
token's line/column, unions it with statement starts *at every depth*
(not just top-level), and excludes tokens that fall inside an
`EXEC ... END-EXEC` range (embedded SQL/CICS text may legally contain
WHEN/ELSE words that are not COBOL block words — `_exec_range` /
`_inside_exec_range` handle this).

`annotate_nested_sites` then stamps every nested `BoundarySite` with either
a validated `.span` or a precise `.unspliceable_reason` string (fail
closed) — see the spliceability rules in
the 2026-07-05 nested-mock-targets design note (removed).
Key preconditions checked there: no ancestor is itself a boundary
statement, it owns its start
line (own-verb terminators like END-CALL/END-READ are exempt — they
belong to the statement per `_VERB_TERMINATORS`), the next boundary owns
its line too, and (EXEC only) the span's text actually contains
`END-EXEC`. This must run **before** the refusal gate and the splicer look
at nested sites — it is idempotent.

A nested site WITH clause bodies of its own (`READ ... AT END ... END-READ`
in an inline PERFORM, `CALL ... ON EXCEPTION ... END-CALL` in an IF; issue
#258) is spanned by `_nested_clause_site_span`: from its start line to the
line of its own explicit `_VERB_TERMINATORS` word, found by walking the
scope map past its own clause-body statement starts (every boundary in
between must be one of those, or a scope word) and taking the first
own-terminator after the last of them. Refused when there is no such
terminator before the next statement that is not its own (the clause would
run on to whatever closes the enclosing block -- not guessed), or when
anything but a period follows the terminator on its line. A statement of
its own kind in its clause bodies (`CALL ... ON EXCEPTION CALL "ERRLOG"
... END-CALL END-CALL`) is paired the COBOL way: a terminator closes the
nearest statement it has not closed yet, so each inner one takes the next
own-terminator first; one without a terminator of its own takes the
outer's, which is then refused (2026-10-29; before, any such nesting was). RETURN maps to `END-RETURN` (issue #340), so the SORT
OUTPUT PROCEDURE loop's nested `RETURN ... AT END ... END-RETURN` is
spliced like the nested READ. Before #258 every nested site with clause
bodies was refused, which made the standard inline read loop untestable.

# Flow-Mock Header Dispatch (2026-07-20, MOCK PARAGRAPH/SECTION)

`injector.build_flow_dispatch(plan, suite, registry)` handles the flow-
target categories: `orchestrator.splice_program`'s `flow_plans` parameter
(a `FlowMockPlan` list from `analysis.flow_mocks.find_flow_mock_plans`)
replaces ONLY the paragraph/section **header line** with: the re-emitted
header, an `EVALUATE UT-CURRENT-CASE` whose `WHEN` branches are the
mocking cases (tally increment + mock body) and whose `WHEN OTHER`
performs the relocated real body, then a `UT-REAL-<n>[-<KEY>]`
(`SECTION`) header that the original, physically-unmoved body lines now
belong to. Two invariants worth knowing:

- **Body lines never move**, so every other span-based splice inside the
  body (boundary dispatch, terminator neutralization, chain checks) stays
  valid; the bottom-up application order already guarantees the header
  splice (lower line number) is applied after any body-internal spans.
- **Flow spans bypass the trailing-period propagation** the other
  replacement spans get: a header line always ends with `.`, and the
  replacement is already sentence-complete -- propagation would emit a
  doubled period after the relocated header.

Unlike `build_site_dispatch`, `WHEN OTHER` is NOT an error trap here: a
case that doesn't mock the target must run the real code. Soundness
(target entered exclusively via PERFORM through its own header) is the
refusal gate's job -- see [analysis](analysis.md) and
the 2026-07-20 paragraph-section-mocks design note (removed).

# Dispatch and Trap Generation (injector.py)

The function is a short driver since R5 (2026-11-24): `_SiteDispatch` holds what
every branch needs and `_SiteDispatch.case_branch` builds one case's `WHEN`
branch from step helpers (`_trace_lines`, `_success_lines`,
`_file_status_lines`, `_capture_lines`, `_behaviour_lines`, `_answer_lines`
with `_file_rows` / `_sequenced_rows` / `_sql_rows` / `_body_lines`,
`_closing_lines`); `_when_other` builds the trap or passthrough branch.

`build_site_dispatch(site, suite, registry, file_status_fields=None)` builds
one `EVALUATE UT-CURRENT-CASE` block per **site** (not per mock key):
different test cases can match the same physical statement through
different keys (e.g. case 1 mocks `OPEN IN-FILE`, case 2 mocks `OPEN
OUT-FILE`, both matching one `OPEN INPUT IN-FILE OUTPUT OUT-FILE`
statement). Each matching case gets a `WHEN "NNN"` branch that increments
that case's own tally (crediting the directive that matched) then splices
in `directive.body_lines` verbatim. A `WHEN OTHER` branch is always
appended: if control reaches a mocked site under a test case that doesn't
mock it, that's a hard, loud failure (`__LUCILLE__ ERROR: ... reached
from unmocked test case`), never a silent fall-through.

**FILE-STATUS default-success/override injection.** For a directive whose
category is in `FILE_STATUS_CATEGORIES` (the 8 eligible file ops --
`OPEN`/`CLOSE`/`READ`/`DELETE`/`START`/`UNLOCK`/`WRITE`/`REWRITE`),
`build_site_dispatch` looks up `directive.key.upper()` in the
`file_status_fields` map (`mock_surface.analyze_file_status_fields`'s
uppercased-file-name -> declared `FILE STATUS IS <field>` result, plus
every FD record name -> its file's field so a WRITE/REWRITE keyed on the
record resolves too -- issue #221; before, a mocked WRITE left the status
at its reset value or the previous mock's code, computed
once per program and threaded down from `run_static_checks`/`_cmd_run`
through `splice_program`). If the file declares a status field, the `WHEN`
branch always starts with an implicit `MOVE "00" TO <field>` (default
success) *before* the directive's own `body_lines` -- whether or not the
`.cut` author used `FILE-STATUS IS` sugar. When the directive's body used
`FILE-STATUS IS` (`directive.file_status` holding the resolved two-digit
code, from the mnemonic table or a quoted literal — see [dsl](dsl.md)), a
second `MOVE "<code>" TO <field>` is emitted right after the default,
which therefore wins since it comes later in the same `WHEN` branch —
same as any hand-written `MOVE` to that field a mock author adds after it.
A statement naming several files (`OPEN INPUT A OUTPUT B`, `CLOSE A B`) is one site, so the default `MOVE "00"` is emitted for **every** file in `site.keys` that declares a status field, all before the `FILE-STATUS IS` overrides. Since issue #348 (2026-10-22) such a site may be matched by one directive **per file** (`refusal.per_file_matches`: OPEN/CLOSE/INITIATE/TERMINATE, distinct keys, each one of the site's): `build_site_dispatch` sorts them into the statement's file order and the case's WHEN branch adds 1 to every one's tally, applies every one's `FILE-STATUS IS` to its own file's status field, then every one's body lines -- so each file can be VERIFY'd. Two directives naming the same file stay AMBIGUOUS_MOCK. Earlier: one directive, override targeting only the directive's own file -- round 7: defaulting only the directive's file left the other file's status blank, and a program checking both took its failure branch. A file with no declared `FILE STATUS` field gets neither MOVE: there is no
WORKING-STORAGE target to write into (`refusal.check_test_case`'s
`UNRESOLVED_FILE_STATUS_TARGET` refuses fail-closed before splicing is
ever reached if the `.cut` file used `FILE-STATUS IS` sugar against such a
file, or -- see below -- a `MOCK READ ... ROWS` directive with no
`TERMINAL` group targets one). See
the 2026-07-20 before-blocks-and-file-status design note (removed).

**`CAPTURE ARG` resolution.** For a matched `CALL`/`DYNCALL` directive
with `directive.captures`, `build_site_dispatch` emits one `MOVE
<real-arg-name> TO <target>` line per `(n, target)` pair, resolved
against *this exact physical site's* own AST node
(`site.statement`, narrowed via `isinstance(..., CallStatement)` --
`BoundarySite.statement` already carries the original AST statement for
every site, so no new analysis-phase field was needed) --
`site.statement.using_parameters[n - 1].name` -- except that lucille.cobol
reports a *literal* argument by its quote-stripped value (`BY CONTENT
"ABC"` -> `ABC`), indistinguishable from a data-name, so
`_call_using_literals` re-scans the site's own spliced span
(`splice_program` now builds the dispatch after computing the span and
passes it as `statement_text`) and emits the literal token verbatim
(`MOVE "ABC" TO target`). It trusts the text only when its operand list
agrees with the parser's operand for operand; otherwise it falls back to
the name (2026-09-28 -- before, the MOVE silently copied an unrelated item
named ABC, or failed in cobc). A subscript or reference modification after
an operand (`WS-ENT(WS-I)`, `WS-A(1:2)`) is consumed as one balanced group
and compared with lucille.cobol's spaced-out name (`WS-ENT ( WS-I )`) with
whitespace and commas dropped (`_operand_key`); the scan used to give up
on any parenthesis, which put a literal next to a subscripted operand back
on the name fallback (#291). Only an unbalanced group still falls back. `plan_captures` (given `lines` by
`engine.checks`) applies the same recognition via `_site_argument`, so a
`UT-CAP-` target for a literal is declared from the literal itself
(`_literal_declaration`: `PIC X(len)` for a quoted literal, `PIC [S]9(i)[V9(d)]`
for a numeric one, refused for X/N/G-prefixed) -- before 2026-09-28 it
mirrored a same-named item's layout (`"ABC"` into `PIC 9(2)` read back
`BC`) or refused as "not a uniquely-named data item". Emitted before
`directive.body_lines`, in declared order. See [dsl](dsl.md)'s `CAPTURE
ARG` grammar section and the 2026-08-11 argument-capture design note (removed).

The *target* half of the same feature lives in its own module,
`splicer/captures.py` (2026-09-04), because it runs at static-check time
rather than splice time. A target whose name starts with
`CAPTURE_TARGET_PREFIX` (`UT-CAP-`) is lucille mock's to declare:
`plan_captures(program, suite, surface)` resolves each one against the
matching CALL site's own `using_parameters` — the identical resolution
`build_site_dispatch` does above, so the synthesized declaration always
mirrors the item the generated `MOVE` will read — and returns
`CapturePlan`s plus a reason per target it could not mirror.
`capture_working_storage_lines` / `capture_reset_lines` then feed
`driver.build_driver` through `engine.checks.extra_working_storage` /
`extra_reset_lines_for`, the same route `cics_eib` and `UT-ADDR-SINK`
take, so all four splice-and-compile pipelines (`run`, `debug`, `export`,
`mutate`) declare and reset them identically. The reset half is
load-bearing and was briefly lost in `mutate` (2026-09-04): one binary
serves the whole suite, so an unreset capture lets a case that never
reached its CALL assert against the previous case's value — and in
`mutate` that stale value can "kill" a mutant, inflating the score.
An alphanumeric-edited argument (`PIC XX/XX/XX`) is not mirrored: its
target is declared `PIC X(<byte length>)`, since a MOVE into the same
editing PICTURE edits the captured value again (#277). Likewise,
`_declaration_for` treats any picture containing `X`/`A`/`N`/`G` as
alphanumeric even when combined with `9` (e.g. `PIC X(2)9(4)`), resetting it
with `MOVE SPACES` rather than `MOVE ZERO`.
Anything unmirrorable (a table, a PICTURE-less `COMP-1`/`POINTER`, a group
holding non-DISPLAY bytes, or one directive matching two sites whose
argument `n` names different items of different layouts) fails closed as
`UNRESOLVED_CAPTURE_TARGET` rather than emitting a declaration that would
not compile or would compare against raw binary. Full grammar and
`generate` behavior in [dsl](dsl.md)'s "Synthesized targets" section.

**`ROWS` dispatch (`MOCK SQL/READ/RETURN/CALL/MQ/DLI ... ROWS`, see
[dsl](dsl.md)).** `build_rows_block(tally_name, rows, *, row_suffix_moves,
exhausted_moves)` is category-generic: it builds an `EVALUATE TRUE` /
`WHEN <tally> = N` chain where row N's field `MOVE`s are followed by
`row_suffix_moves` verbatim, and `WHEN OTHER` (rows exhausted) fires
`exhausted_moves` verbatim -- the caller decides what those two lists
contain, `build_rows_block` itself has no category knowledge. Both call
sites live in `build_site_dispatch`, one per `directive.rows is not None`
category:

Every `.cut` `value -> field` assignment (ROWS rows, TERMINAL groups,
setup and hook MOVEs) is spliced through `naming.assign(value, target)`:
`SET <target> TO TRUE|FALSE` when the value is TRUE/FALSE (COBOL cannot
MOVE to a level-88 condition-name, issue #251), `MOVE value TO target`
otherwise. Lint (`cut_names`, `CONDITION_NAME_MISMATCH`) refuses
TRUE/FALSE on a non-88 target, any other value on an 88, and FALSE on an
88 with no `WHEN SET TO FALSE`.

- **CALL / DYNCALL / DLI** (`SEQUENCED_CALL_CATEGORIES`, 2026-10-05):
  `row_suffix_moves=[]`, `exhausted_moves` = the directive's own
  (mandatory) `TERMINAL` group's MOVEs -- there is no implicit default for
  a CALL. A hand-built directive without one raises `ValueError`; the
  parser rejects it first. Row N fires on the key's Nth call in the case,
  counted across every site the key matches (one shared tally).
- **SQL**: `row_prefix_moves=["MOVE 0 TO SQLCODE"]`, ahead of the row's
  own MOVEs so a row that sets `SQLCODE` (an error mid-cursor) wins (as a
  suffix it overwrote it, until 2026-10-13); `row_suffix_moves=[]`;
  `exhausted_moves=["MOVE 100 TO SQLCODE"]` -- fixed in v1.
  When the program names `SQLSTATE` anywhere (`orchestrator._SQLSTATE_RE`
  over the normalized lines, passed as `build_site_dispatch(sqlstate=True)`),
  the prefix also carries `MOVE "00000" TO SQLSTATE` and the exhaustion
  `MOVE "02000" TO SQLSTATE` (issue #313: a cursor loop ended by
  `UNTIL SQLSTATE = '02000'` never ended); a program that never names it
  gets neither, since its own SQLCA copy may not declare one. `generate
  --placeholder`'s SQL downgrade adds the same `"02000"`. `TERMINAL` is
  still not accepted on SQL ROWS.
- **READ**: `row_suffix_moves=[]` (the ordinary FILE-STATUS
  default-success `MOVE "00"` above already covers every row when the
  file declares a status field, so there is nothing left to append per
  row). `exhausted_moves` is built additively, not as an either/or choice
  (fixed post-PR #46 review, Task 3 -- see log.md): when the file has a
  `file_status_fields` entry it ALWAYS starts with the implicit `MOVE
  "10" TO <status field>` (COBOL's real end-of-file status code), and the
  directive's own `TERMINAL ( FIELD = value, ... )` group's MOVEs (`[f"MOVE
  {value} TO {field}" for field, value in directive.terminal_row]`) --
  when present -- are appended right after, same "implicit default,
  explicit override" ordering as the FILE-STATUS default/override pair
  above: an author's own MOVE to that same field (if TERMINAL happens to
  include one) naturally wins by coming later in the same WHEN branch,
  and a TERMINAL group that never mentions the status field no longer
  leaves it stuck at whatever "00" the default-success MOVE set on the
  call that triggered this WHEN OTHER path -- it gets the correct "10"
  instead. When the file has no status field, `exhausted_moves` is just
  the TERMINAL group's own MOVEs (nothing to default). When **neither** a
  status field nor a TERMINAL group exists, and no lifted `AT END` clause
  either (whose `"10"` in `UT-MOCK-STATUS` ends the loop, issue #341),
  `build_site_dispatch` raises
  `ValueError` rather than emit a READ loop with no way to terminate --
  but every production call site gates on `refusal.check_test_case` first
  (same `UNRESOLVED_FILE_STATUS_TARGET` code as the `FILE-STATUS IS` case
  above, a second, structurally different trigger under that one code:
  `directive.category is MockCategory.READ and directive.rows is not None
  and directive.terminal_row is None and directive.key.upper() not in
  file_status_fields`), so this `ValueError` should be unreachable in
  practice -- a production invariant enforced by the refusal gate, not a
  normal control path this module expects to hit.

`build_exec_trap(kind, line)` is the replacement for an **unmocked** EXEC
SQL/CICS/DLI site: GnuCOBOL cannot compile a raw EXEC block regardless of
reachability, so every EXEC site must be spliced program-wide even when no
test case mocks it. The refusal gate is supposed to guarantee such a site
is unreachable from every test case; the trap exists so that if
reachability analysis and reality ever disagree, the mismatch fails loudly
at runtime instead of silently doing nothing.

**`EXEC CICS HANDLE/IGNORE CONDITION` emulation (issue #268, option 1).**
The CICS counterpart of WHENEVER, in `analysis.cics_handle`. A HANDLE or
IGNORE CONDITION is a label registration, not a boundary: `mock_surface`
puts it in `whenever_sites` (label `CICS HANDLE`), so it needs no mock and
is spliced to `CONTINUE`; an unreadable one refuses
`UNSUPPORTED_CICS_HANDLE`, a leftover `MOCK CICS "HANDLE"` is
UNMATCHED_MOCK with the reason, and generate's `_known_unmockable_keys`
drops the bundle's `CICS HANDLE`/`IGNORE` key. `handle_states` tracks the
condition -> label / IGNORE / default map in *physical source order* (the
approximation option 1 chose; HANDLE is really a runtime registration) and
`analyze` stamps it on every CICS boundary site
(`BoundarySite.cics_handle_state`). A mock with `CONDITION IS X` ends its
dispatch branch with `GO TO <label>` (`label_in_state`; X's own entry,
else ERROR's). `_reachable_paragraphs(cics_conditions=...)` and
`_go_to_targets(cics_conditions=...)` follow/count the labels for the
conditions the case's mocks raise (`raised_conditions(case.mocks)`, passed
by `check_test_case` and `find_terminator_plans`); the default `None`
(whole-program callers: warning waiving, exact counts, loops) follows every
label in force, fail closed; generate passes an empty set (its mocks raise
nothing). Not covered: HANDLE AID / HANDLE ABEND (still ordinary CICS
boundaries) and PUSH/POP HANDLE
refuses any raised condition.

**PROCEDURE DIVISION SQL declarations (issue #267).** `EXEC SQL DECLARE
... CURSOR/TABLE`, `INCLUDE` and `BEGIN/END DECLARE SECTION` in the
PROCEDURE DIVISION (`sql_whenever.is_sql_declaration`) are not boundaries
either: DB2 generates no call for them and never touches the SQLCA.
`mock_surface` puts them in `whenever_sites` too (label `SQL DECLARATION`,
`whenever` None), so they need no mock, get no VERIFY, never refuse
UNMOCKED_SQL, and are spliced to `CONTINUE` like WHENEVER (so a mock can no
longer clobber the SQLCODE the previous statement left). A leftover `MOCK
SQL "DECLARE ..."` refuses UNMATCHED_MOCK saying why; `generate`'s
`_known_unmockable_keys` drops the bundle's `SQL DECLARE` key.

**`EXEC SQL WHENEVER` emulation (2026-10-16, issue #195).** WHENEVER is a
precompiler declaration, so it is never a mockable site: `mock_surface`
keeps it in `MockSurface.whenever_sites` (not `boundary_sites`, so no
UNMOCKED_SQL, no scaffolded MOCK, no `collect --boundaries` entry), and
`splice_program` replaces each one with `CONTINUE`. What DB2's precompiler
would generate is put back instead: every mocked SQL dispatch is followed by
`analysis.sql_whenever.whenever_check_lines(site.whenever_checks)` --
`IF SQLCODE < 0 GO TO x END-IF` (SQLERROR), `IF SQLWARN0 = "W" OR (SQLCODE
> 0 AND SQLCODE NOT = 100) ...` (SQLWARNING), `IF SQLCODE = 100 ...` (NOT
FOUND), in that order -- for the WHENEVERs in force at that statement in
*physical source order* (`whenever_actions`; `CONTINUE` switches a
condition off; INCLUDE/DECLARE/BEGIN-END DECLARE get no checks). The trap
of an unmocked site gets none. The reachability walk follows each check's
GO TO like a written one, and `_go_to_targets` includes the handlers --
but only for a test case whose mocks can make a WHENEVER fire (issue
#244, option B). `sql_whenever.whenever_can_fire(program, case.mocks)` is
fail closed: it is False only when every SQL mock provably leaves SQLCODE
at a value no active condition fires on (a body with no IF/EVALUATE/
PERFORM/... whose every SQLCODE/SQLCA reference is `MOVE <integer> TO
SQLCODE`; a ROWS mock only while NOT FOUND is inactive and no row sets a
firing SQLCODE; never while a WHENEVER SQLWARNING GO TO is active). For
such a case `check_test_case` and `find_terminator_plans` walk with
`_reachable_paragraphs(follow_whenever=False)` and judge terminators
against `_go_to_targets(include_whenever=False)`, so the success path is
neither refused for the handler's GOBACK nor asked to mock its ROLLBACK.
A case that can fire it is still refused (UNSUPPORTED_TERMINATOR_LAYOUT),
naming the WHENEVER's line instead of a GO TO the program never wrote.
`generate` (bundle and `--per-paragraph`) asks the same question of the
mocks it is about to write (`ProgramContext.whenever_quiet`, the lines
read back through `parse_cut`) and narrows the reachable set to match.
`check_nested_exec` validates WHENEVER spans like any EXEC and refuses an
action it cannot read (`UNSUPPORTED_SQL_WHENEVER`); a leftover `MOCK SQL
"WHENEVER"` is UNMATCHED_MOCK with a message saying why. CICS `HANDLE
CONDITION`/`HANDLE ABEND` are not emulated.

## Clause bodies re-run after the mock (issue #209, 2026-10-16)

`build_site_dispatch(..., lifted_clauses=...)` takes the replaced
statement's own AT END / NOT AT END / INVALID KEY / NOT INVALID KEY / ON
EXCEPTION / NOT ON EXCEPTION (/ ON OVERFLOW) bodies, which
`orchestrator.splice_program` gets from
`analysis.clause_bodies.lift_clause_bodies(site.statement, lines)` for
every mocked site -- top-level, or nested with a span bounded by its own
scope terminator (#258; `dsl.generator._at_end_handling` mirrors this with
`not site.nested or site.span is not None`). Before #209 the whole span was
replaced and those bodies were deleted with it: a mocked READ fed rows the
program's own `NOT AT END` never processed, `FILE-STATUS IS
RECORD-NOT-FOUND` never reached `INVALID KEY`, and a mutant inside a
clause could never be killed.

The outcome lives in `UT-MOCK-STATUS` (`PIC XX`, declared by
`driver.build_driver` for every suite):

- `MOVE SPACES` before the `EVALUATE UT-CURRENT-CASE`, so the unmocked
  case's trap selects no clause.
- `MOVE "00"` at the top of each mocked case's branch (before the mock
  body, so the body may override it: `"10"`, `"23"`, `"EX"`).
- `MOVE "10"` first in a READ/RETURN `ROWS` exhaustion branch.
- `MOVE <file status field> TO UT-MOCK-STATUS` last in the branch when the
  directive is a FILE_STATUS category and the file declares one -- the
  status field wins, so the implicit `"00"`, `FILE-STATUS IS` and a
  hand-written `MOVE` to the field all select the right clause.

After `END-EVALUATE`, `clause_guard_lines` emits one `EVALUATE TRUE` (not a
chain of IFs: the selection is made once, before any body PERFORMs code
that may reach another mock and rewrite the field): `(1:1) = "1"` AT END,
`(1:1) = "2"` INVALID KEY, `(1:1) = "0"` every NOT-clause, `= "EX"` ON
EXCEPTION/ON OVERFLOW. A lifted body is the program's own text, sliced
positionally (AST start of its first statement up to the next clause's
header, or the verb's own `END-xxx` / the sentence period for the last).
The bodies are emitted **verbatim** (`LiftedClause.source_lines`: each
source line as it stands, the first keeping its indentation when the body
starts its line) -- only the EVALUATE / WHEN / END-EVALUATE lines take the
dispatch's indent (`clause_guard_lines(..., indent=...)`). Issue #332: the
stripped, re-indented copies never equalled their source lines, so the
text-equality `report.coverage.build_original_line_map` (behind `--trace`,
`--coverage` and the debugger's breakpoints) left the code those clauses
run unmapped. A body line that shares its source line with a header or a
terminator still does not map (fails safe: no coverage, no breakpoint).
The END-IF / END-EVALUATE / END-SEARCH closers #319 appends when the last
body ends at the sentence period exist in no source line: they ride in
`LiftedClause.closers` and are emitted after the verbatim lines.

`lift_clause_bodies` returns None when any body holds another boundary
statement, GOBACK, STOP RUN, EXIT PROGRAM, ALTER, NEXT SENTENCE or CANCEL;
when a body has a nested conditional phrase (SIZE ERROR, OVERFLOW, ON
EXCEPTION, a SEARCH's AT END, ...) whose owning verb is not closed by its
own `END-<verb>` after it, or an IF/EVALUATE/SEARCH left open before the
next clause's header (either would swallow the next guard `WHEN`); when
the statement has a clause outside the liftable set (`WRITE ... AT
END-OF-PAGE`); or when a header cannot be matched exactly. Phrases, not
words (#326): `_PHRASE_OWNERS` maps each opener to the verbs that may own
it, `SIZE` counts only before `ERROR` (so `DELIMITED BY SIZE` is fine),
and a terminated `COMPUTE ... ON SIZE ERROR ... END-COMPUTE` is lifted.

Since #319 that is **refused**, not silently dropped:
`clause_lift_problem(statement, lines)` says why, and
`refusal.check_clause_bodies` (run in `engine.checks` step 8, whole-program
like the splicer's own matching, skipping nested sites with no span)
emits `UNLIFTABLE_CLAUSE_BODY` for every mocked site that has one. Before,
every body of the statement -- the liftable ones too -- was deleted with
it, with lint clean. #319 also widened the lift: a GO TO body is lifted
(the dispatch sits in the same paragraph, so its target and PERFORM range
are unchanged; `find_goto_exit_plans` still declines a GO TO inside a
boundary body, which is the safe direction), and the last body, when it
ends at the sentence period, gets the END-IF / END-EVALUATE / END-SEARCH
the period closed appended, innermost first.

`dsl.generator` asks the same function, so the scaffold
stops copying an AT END clause the splice already re-runs (it reports end
of file through the status field, or `MOVE "10" TO UT-MOCK-STATUS`).

## Boundaries inside clause bodies (2026-10-29)

A boundary in another boundary's clause body (`READ ... NOT AT END CALL
"X"`, `CALL ... ON EXCEPTION WRITE ERR-REC`, any depth) is spliced:

- **Spans.** `collect_scope_map` records every clause header of a
  READ / RETURN / WRITE / REWRITE / DELETE / START / CALL as a boundary
  (`ScopeBoundary.clause_header`, located by
  `clause_bodies.clause_header_positions`; the AST has none). A
  `nested_in_boundary` site whose category is not None and not EXEC, of a
  `_NESTABLE_BOUNDARY_TYPES` type, under enclosing boundaries that are all
  liftable types (`_in_boundary_problem`), then gets an ordinary nested
  span that stops before the next header. When only its own clause header
  precedes it on its first line (`AT END CALL "X"`), the span still starts
  there and `BoundarySite.span_lead` holds the header text.
- **Lift.** `_NESTABLE_BOUNDARY_TYPES` are no longer forbidden in a lifted
  body (`_walk` does not descend into their own bodies; `_PHRASE_OWNERS`
  lets READ/RETURN own AT END and the file ops INVALID KEY /
  END-OF-PAGE). EXEC, SORT/MERGE, RECEIVE, INVOKE and report-writer verbs
  still are. A statement of the outer's own kind in its bodies is fine
  when each one is closed by its own END-xxx (the last body's end is found
  by pairing verbs with terminators); one without refuses the lift.
- **Splice.** `splice_program` decides every site's splice first, then
  `boundary_parents` finds each spliced site's nearest spliced ancestor.
  With none, it is spliced in place (the `span_lead` header re-emitted on
  its own line first). Under a mocked ancestor, its replacement is spliced
  into the ancestor's lifted copy (`_splice_into_lifted`, by
  `LiftedClause.source_line_numbers`), recursively; under a trap it goes
  with the ancestor. Its lines are never spliced twice.
- An unmocked inner site is copied with the body and runs for real, so the
  gate refuses any case reaching it (UNMOCKED_*), as anywhere else.

# Real programs in one binary (real_programs.py, 2026-11-01)

`build_site_dispatch(..., real_statement=)`: a case whose directive
`is_real` adds to the tally and runs the original statement (the
orchestrator always passes `_statement_lines(own, ...)`); it skips the
`MOVE "00" TO UT-MOCK-STATUS`, so the lifted-clause guard selects nothing
and the CALL's own ON EXCEPTION clauses run as part of it.
`splicer/real_programs.py`: `share_driver_state` turns `UT-CURRENT-CASE`,
`UT-FAIL-COUNT`, `UT-EARLY-EXIT` and every tally into `EXTERNAL` items
(VALUE clauses become MOVEs at the top of the suite paragraph) and returns
the declarations each real program gets, plus a **local**
`UT-MOCK-STATUS` (shared, a callee's mock would overwrite the caller's
outcome mid-dispatch); `instrument_real_program` splices a real program
with the full suite and registry; `cancel_lines` adds `CANCEL "X"` to
the WORKING-STORAGE reset. Design: the 2026-11-01 real-call-integration design note (removed).

A **dynamic** CALL site (2026-11-02): `real_dynamic_routes(site, suite)`
lists (program, case ids) of every USE REAL CALL in force, and
`_route_real_dynamic_calls` wraps the mock dispatch in `EVALUATE TRUE /
WHEN (cases) AND FUNCTION UPPER-CASE(<identifier>) = "X"` (tally, then the
statement as written) `/ WHEN OTHER <mock dispatch>`. `<identifier>` is
the reference as the CALL writes it (lucille cobol's
`called_program_reference` metadata: `WS-TAB ( WS-I )`, `WS-PGM OF
WS-GRP`), the bare key only when there is none (2026-11-05; the bare name
of a table tested its first entry). Design:
the 2026-11-02 real-dynamic-call design note (removed).

# Orchestration and Ordering Invariant (orchestrator.py)

`splice_program` computes every span **up front** against the original
(pre-splice) line numbers, then applies them to `lines` in **descending
start-line order**. This ordering is load-bearing: `comment_and_replace`
returns a list that has grown by `len(replacement)` lines, which would
silently shift every later (higher-line-number) not-yet-applied span if
splices were applied top-down instead. This was caught concretely during
review: a top-down splice landed one line short and commented out the
*next paragraph's header* instead of its CALL statement. Bottom-up
application keeps every unapplied span's line numbers valid throughout.

Other invariants enforced here:

- **Dedup by `id(statement)`**: several `BoundarySite` entries can
  reference one physical statement through distinct sites in the same
  paragraph list; each physical statement gets exactly one splice
  (`seen_statement_ids`).
- **Nested-span invariant**: a nested site reaching the splicer without a
  validated `site.span` raises — the refusal gate
  (`UNSUPPORTED_NESTED_MOCK_TARGET` / `NESTED_EXEC`) should have refused
  it first. This is a defensive check, not expected to fire in normal
  operation.
- **Trailing-period propagation**: if the last non-blank line of the
  replaced span ends with `.`, the replacement's last line gets that
  period appended. Otherwise, if the replaced statement was the final
  statement of its sentence/paragraph, the replacement leaves an
  unterminated sentence that runs into the next paragraph header and cobc
  rejects the whole program.
- **Unmocked non-EXEC sites are left untouched** — plain COBOL, no splice
  at all (if one were reachable, the refusal gate already fired before
  codegen).

# Tally-Field Naming (naming.py)

`TallyRegistry` assigns one `UT-*-TALLY` WORKING-STORAGE field per
`(category, key)` mocked anywhere in the suite. Each name is
`naming.tally_name(category, key)`, a pure function of that pair alone
(#314) -- `generate` writes these names into mock bodies, so they must not
move when a case is added, MOCK blocks are reordered, or `--case`/`--tag`
filters the suite.

| Category | Body format | Example |
|---|---|---|
| `CALL` (static, quoted) | key only, no category prefix | `MOCK CALL "PGMA"` → `UT-PGMA-TALLY` |
| `DYNCALL` (bare identifier) | `CALL <key>` — the `.cut` keyword, not the internal category name | `MOCK CALL WS-PGM-NAME` → `UT-CALL-WS-PGM-NAME-TALLY` |
| everything else | `<category.keyword> <key>` | `MOCK OPEN IN-FILE` → `UT-OPEN-IN-FILE-TALLY`; `MOCK SQL "UPDATE..."` → `UT-SQL-UPDATE...-TALLY` |

`CALL` keeps v1's un-prefixed shape so existing `.cut` files whose mock
bodies reference tally fields by name keep working. `DYNCALL` deliberately
prefixes with its surface keyword `CALL` (what a `.cut` author would guess
from writing `MOCK CALL WS-PGM-NAME`) specifically so it can **never
collide** with a static CALL's tally for the same spelling — the two
categories are always distinguishable by name.

Body text is sanitized (non-COBOL-word chars → `-`, collapsed, trimmed)
and capped at 21 chars so `"UT-" + body + "-TALLY"` stays a conservative
30-char COBOL word (well under GnuCOBOL's 63-char limit). When that would
lose information -- the body is over the cap, or sanitizing changed more
than case and spaces (`sub.pgm 01`) -- the body is cut to 16 chars and a
4-hex-digit SHA-1 of `"<category>:<key>"` appended:
`READ CUSTOMER-MASTER-OLD` → `UT-READ-CUSTOMER-MA-66B4-TALLY`. Before #314
such keys collided at the cap and took `-2`, `-3` suffixes in
first-appearance order over the *selected* cases, so adding a case above a
generated one swapped the two files' tallies and the happy path hung. A
suffix is now only a last resort, for a hash collision or two keys that
differ in nothing but letter case or a space vs. a hyphen.

`driver.py`'s `_SUITE_PARAGRAPH_NAME_RE` sanitization for the
`UT-TESTSUITE-*` paragraph name follows the identical collapse-and-strip
pattern (a title like `"X (via copybook)"` must not yield a
trailing-hyphen COBOL word — cobc rejects that outright). The name is then capped at **30
characters**, IBM Enterprise COBOL's user-defined-word limit (it was 60,
so `export` shipped words like `UT-TESTSUITE-RATERTE-DYNAMIC-RATE-PROGRAM-ROUTING`
that the IBM compiler rejects; #279). Nothing but its own header names the
paragraph, and the TESTSUITE marker DISPLAY still carries the full suite name.

**Field widths widened (2026-07-07 fix, audit findings 2.5, 2.7):**
`UT-FAIL-COUNT` and every `UT-*-TALLY` field were `PIC 9(4)` and wrapped
silently at 10,000 — `VERIFY ... 500 TIMES` would pass with 10,500 actual
calls, `VERIFY ... NEVER` would pass at exactly 10,000 calls, and the
`SUMMARY` fail count wrapped identically. Batch loops of that size are
realistic in the target domain, so both are now `PIC 9(9)`.
`UT-CURRENT-CASE` was `PIC X(3)` and unguarded — a suite with 1000+ test
cases would `MOVE "1000" TO UT-CURRENT-CASE` truncated to `"100"`, so
case 1000 would actually execute case 100's mock dispatch branches (a
silent misattribution, not a compile error). It is now `PIC X(9)`,
matching `_build_testcase_paragraph`'s `f"{index:03d}"` zero-padding
convention (still 3-digit-padded for small suites, but no longer
truncating past 999) and the injector's `WHEN "{index:03d}"` literals in
`injector.build_site_dispatch`, which must stay in sync with this field's
width.

# BEFORE-ALL state snapshot (snapshot.py)

2026-10-10, suite hooks (the 2026-10-10 suite-hooks design note (removed)). When
a `.cut` has `BEFORE-ALL` steps, every case must start from the state
they leave, not from the reset. `plan_snapshot(program, linkage_items)`
covers exactly the items `reset.py` covers (top-level WORKING-STORAGE /
LOCAL-STORAGE, each FD's longest record, neutralized LINKAGE items; no
top-level REDEFINES or elementary FILLER, and a top-level FILLER group's
named children in its place -- see #247 below) and returns `UT-SNAP-nnn` declarations
plus `UT-SAVE-STATE` / `UT-RESTORE-STATE` bodies, and one problem per
item it can't copy exactly (`engine.checks` step 10 turns them into
`UNSAVABLE_BEFORE_ALL_STATE`). The driver runs reset, BEFORE-ALL steps,
save once; each case runs reset then restore -- the reset still handles
harness fields and captures. The blocks lu mock synthesizes after
parsing -- `DFHEIBLK`, `DLIDIB` (`cics_eib`) and the generated `SQLCA`
(`sqlca`) -- are snapshotted too, as group byte copies sized from
`SYNTHESIZED_GROUP_BYTES` (`engine.checks._synthesized_groups` decides which
the program gets): the reset clears them before every case, so a
BEFORE-ALL that set `EIBCALEN` or `SQLCODE` was wiped before the first
case (issue #225).

| Item | Snapshot field | Copy |
|---|---|---|
| Group | `01 UT-SNAP-nnn.` + `05 FILLER PIC X(n)`, n an upper bound (`_max_bytes`: REDEFINES children summed, every elementary at least 16 bytes, national x4) | `MOVE` (group move = byte copy; restore copies back exactly the group's own bytes) |
| Elementary with an editing PICTURE (`XX/XX`, `XXXBXXXX`, `NNBNN`, `ZZ9.99`) | as for a group | `MOVE` through the group snapshot (byte copy). A same-PICTURE MOVE re-applied the editing mask to already-edited text, so `"AB/CD"` came back `"AB///"` (issue #224) |
| Other elementary with PICTURE / PICTURE-less usage (COMP-1/2, BINARY-x) | same PIC + USAGE + SIGN | `MOVE` |
| POINTER family, INDEX | same USAGE | `SET` |
| Group holding OCCURS ... DEPENDING ON, unreadable OCCURS bound, irreproducible description | -- | refused |

The size is an upper bound, not lucille cobol's `calculate_size`, on
purpose: releases before 2026-09-10 undercounted some usages (COMP-1 as
0, POINTER as 4), and an undercount would truncate the copy.
Not compiled in CI (the integration job is off); the shapes are pinned by
`tests/mock/unit/test_suite_hooks.py`.

# WORKING-STORAGE Reset (reset.py)

Because one binary serves the whole suite, case N's leftover state would
otherwise leak into case N+1. `reset_move_lines(program)` produces one
reset line per top-level (level `01` **or** `77`) WORKING-STORAGE item —
`77`s are standalone items just like `01`s and would leak state if
skipped.

**`DECIMAL-POINT IS COMMA` (issue #230).** lu cobol hands `VALUE 1,25`
back as `1.25`, which under that clause is the literal 1 and a sentence
period. `reset_move_lines` passes every line through
`lucille.mock._decimal.localize_move_line` when `decimal_point_is_comma(program)`
(the CONFIGURATION section's `special_names.decimal_point_is_comma`
metadata), so `MOVE 1,25 TO WS-RATE` is what the reset paragraph says. A
literal CALL argument captured with `CAPTURE ARG` keeps the program's own
comma spelling too (`injector`, read from the site's text).

| Item shape | Reset line | Why |
|---|---|---|
| Elementary, has `VALUE` clause | `MOVE <value> TO <name>` | restores the declared initial value (the clause first passes through `cobol_literal` -- see below) |
| Elementary, numeric or numeric-edited `DISPLAY` PIC, `VALUE` that is not a number or `ZERO` (`PIC ZZ,ZZ9.99 VALUE SPACES`, `VALUE ALL "*"`) | `MOVE <value> TO <name>(1:)` | cobc rejects a figurative SPACE / alphanumeric literal moved to a numeric item (`move-figurative-space-to-numeric: error`), which broke the driver's compile for every suite (issue #218); the reference-modified byte move stores what VALUE stored |
| Elementary, alphanumeric- or national-edited PIC with a `VALUE` (`PIC XX/XX/XX VALUE "12/31/99"`) | `MOVE <value> TO <name>(1:)` | VALUE stores the literal's bytes; a MOVE re-applies the editing mask (`12//3/1/`), so the reset is a byte copy (`reset.is_text_edited`, issue #277) |
| Elementary, `JUSTIFIED`, quoted-literal `VALUE` | `MOVE "<literal padded to the item's size>" TO <name>` | VALUE ignores JUSTIFIED (`PIC X(6) JUST RIGHT VALUE "AB"` starts as `"AB    "`), a MOVE right-justifies; padding to full length makes the two agree. Reference modification does not: GnuCOBOL 3.1 still justified `WS-J(1:)` (issue #218) |
| Elementary, no `VALUE`, numeric or numeric-edited PIC | `MOVE 0 TO <name>` | numeric-edited PICs (e.g. `PIC ZZZ9`) reject `MOVE SPACES` — `_is_numeric` checks `_ALPHA_CATEGORY_CHARS` (`X`/`A`/`N`/`G`) first (so mixed pictures like `PIC X(2)9(4)` or `PIC A999` stay alphanumeric and reset with `MOVE SPACES`), then treats any of `9 V P Z * $ + -` in the (repeat-group-stripped) picture as numeric, not just `9`/`V`/`P` |
| Elementary, no `VALUE`, alphanumeric PIC | `MOVE SPACES TO <name>` | COBOL's conventional type default, a deliberate divergence from "truly undefined" memory in exchange for deterministic tests |
| Elementary, no `PICTURE` (usage-typed), `USAGE POINTER`/`PROCEDURE-POINTER`/`FUNCTION-POINTER`/`PROGRAM-POINTER` | `SET <name> TO NULL` | pointers can only be assigned with `SET`; `NULL` is their only legal literal value — `MOVE SPACES` (the old picture-blind fallback) is rejected by cobc |
| Elementary, no `PICTURE`, `USAGE COMP-1`/`COMP-2` (or `COMPUTATIONAL-1`/`-2`), or (issue #333) `BINARY-CHAR`/`-SHORT`/`-LONG`/`-DOUBLE`/`BINARY-C-LONG`/`FLOAT-SHORT`/`-LONG`/`-EXTENDED` (`_PICLESS_NUMERIC_USAGES`) | `MOVE 0 TO <name>` | floats have no `PICTURE`, so the old numeric test (`item.picture_clause is None → False`) misclassified them alphanumeric and emitted an illegal `MOVE SPACES` |
| Elementary, no `PICTURE`, `USAGE INDEX` | *(no MOVE line)* -- saved and restored by `SET` with the INDEXED BY names below (issue #333) | INDEX items accept neither `MOVE SPACES` nor `MOVE 0`; one inside a table or with a duplicated name is still skipped and reported (`unreset_items`) |
| Elementary, no `PICTURE`, any other/unrecognized `USAGE` | *(skipped, fail-safe)* | unknown usage — skip rather than guess at a possibly-illegal MOVE; reported by `unreset_items` as a run/lint note, since its value carries between cases (issue #333) |
| Group, no `VALUE` clause | `INITIALIZE <name>` | a `MOVE SPACES` over a group would write spaces across numeric children, corrupting them for the next case's arithmetic; `INITIALIZE` zeros numeric children and space-fills alphanumeric ones |
| Any top-level item with a `REDEFINES` clause | *(skipped — no line emitted)* | it shares the redefined item's storage, which that item's own line already reset/restored; a second reset through the redefining view ran after it and overwrote it (2026-09-27 fix: `01 WS-CODE PIC X(4) VALUE "AB12".` + `01 WS-CODE-NUM REDEFINES WS-CODE PIC 9(4).` left `WS-CODE` = `"0000"` in every case, the first included). Skipping matches program start-up, where GnuCOBOL initializes the storage from the first description |

**Embedded double quotes in a VALUE clause (2026-08-28 fix).** lucille.cobol
hands an alphanumeric VALUE clause back double-quote-delimited around the
literal's DECODED content, and versions through 1.8.0 did not re-double an
embedded `"`. CICS's `DFHAID` copybook legitimately declares
`DFHTRIG PIC X VALUE IS '"'` -- content: one quote character -- which arrived
as three quote characters, an unterminated literal. Emitted verbatim it
produced `MOVE """ TO DFHTRIG`, desynchronizing `cobc`'s tokenizer for
the rest of the program: the error it eventually reports is a bogus
`invalid symbol '%'` two lines further on, nowhere near the cause. Fixed
upstream (`lucille.cobol._literals.quote_literal`), but as defence in depth
`_elementary_reset` routes every VALUE clause
through `reset.cobol_literal` regardless of which parser produced it. That
function grows each run of quote characters to the next EVEN length, which
both repairs the malformed shape and is idempotent against the fixed parser
(an already-doubled pair is left alone) -- so bumping the dependency floor
later cannot double anything a second time. It handles the `ALL <literal>`
repetition prefix and returns non-literal clauses (numerics, figurative
constants, identifiers) untouched. The one shape it cannot recover is a
literal whose real content is two adjacent quotes coming from an UNFIXED
parser: indistinguishable from one correctly-escaped quote, resolved in
favour of the well-formed reading.

`_elementary_reset(item)` is the single function these rules route
through (used both for top-level elementary items and, recursively, for
`_child_value_restores`'s per-child VALUE restoration below) — it returns
`str | None`, and callers append the line only when it isn't `None`, so
"skip rather than emit illegal COBOL" is enforced in one place.

**Correcting a stale claim (audit finding 7.2):** this file previously
said `INITIALIZE does not restore a group's children's own VALUE clauses`
was a "known v1 fidelity limit." That was **false even before this
revision** — `_child_value_restores` (added prior to this fix, covered by
`test_reset.py`'s existing `test_group_children_value_clauses_are_restored`
and `test_nested_group_child_value_clause_is_restored`) already walked
every child of a `VALUE`-less group recursively and emitted a `MOVE
<value> TO <child>` for each one that declared its own `VALUE` clause,
specifically because `INITIALIZE` does not restore them. The real,
still-current fidelity limit is narrower and is documented next.

**OCCURS-with-VALUE children (audit finding 2.4, issue #156).** An
unsubscripted `MOVE 7 TO WS-CELL` against an OCCURS child is illegal COBOL,
so `_child_value_restores` still skips OCCURS children. A VALUE-less group
with a VALUE anywhere inside a table (`_has_occurs_value`: an OCCURS item
with a VALUE, or a VALUE under an OCCURS group) is instead reset with
`INITIALIZE <group> ALL TO VALUE THEN TO DEFAULT`, which restores every
occurrence's VALUE and every other child's VALUE in one statement and
zero/space-fills the rest (checked against GnuCOBOL 3.1's cobc). Before
#156 those occurrences were left at INITIALIZE's zero/space default, so a
test saw different starting data from the real program. Groups with no
VALUE inside a table keep the plain INITIALIZE plus per-child restores.

**OCCURS DEPENDING ON tables are cleared at full size (issue #216).**
INITIALIZE of a variable-length group only covers the occurrences its ODO
object currently names. The counter's own reset line usually ran first
(declaration order) and left it at 0, so nothing in the table was cleared
and one case's entries leaked into the next. For a VALUE-less group holding
an ODO table, `_odo_counter_lines` brackets the group's reset: `MOVE <max>
TO <counter>` before, the counter's own VALUE/default reset after (both
qualified through every enclosing *named* group -- FILLER levels are left
out, since `WS-COUNT OF FILLER` is not COBOL and broke the driver, #246;
the counter is found anywhere in the program by name and DEPENDING ON
qualifiers). On the `ALL TO VALUE` path the group is first
reset with a plain `INITIALIZE`, the counter set to its maximum again, then
`INITIALIZE <group> ALL TO VALUE`: `ALL TO VALUE THEN TO DEFAULT` works item
by item, so a counter declared inside the group dropped to 0 before its
table was reached (checked on GnuCOBOL 3.1). A counter that cannot be
resolved, one inside a table, and unbounded tables keep the old reset.

**Child restores are fully qualified (issue #220).** Each per-child VALUE
restore names the child through its whole chain of enclosing groups,
intermediate levels included: `MOVE "N" TO REC-FLAG OF HDR OF OUT-REC`.
COBOL lets one child name repeat under different groups (IN-REC/OUT-REC
built from one copybook); the old unqualified `MOVE "N" TO REC-FLAG` was
ambiguous there, and cobc rejected the whole driver, so no suite for the
program could run. Full qualification is always legal, so nothing detects
the ambiguity first. `_elementary_reset(item, target)` takes the reference
to write to; top-level items still use their bare name. One case full
qualification cannot fix: the same name twice under one group (TTSIM26A's
`WS000-INDICE` under `WS000-CONSTANTES`). When a VALUE child would need such
a reference (`_has_ambiguous_value_child`, on the same `_name_index` /
`_unique_reference` as #281), the group is reset with `INITIALIZE <group>
ALL TO VALUE THEN TO DEFAULT` (WITH FILLER if it has a FILLER) instead of
INITIALIZE plus per-child MOVEs (2026-11-13 benchmark).

**FILLER groups are transparent (issue #247).** A FILLER group can still
hold named items. `reset_targets` replaces a top-level `01 FILLER.`
group with its named children (recursively through nested FILLER groups,
OCCURS children left out), so each is reset as if it were top-level and
saved by the BEFORE-ALL snapshot by its own name -- before, they were
never reset and leaked between cases. `_child_value_restores` recurses
into a `05 FILLER.` group inside a named record, qualifying each restore by
the named ancestors alone (`MOVE "ABC" TO WS-X OF WS-AREA`); their VALUEs
used to be lost to the record's INITIALIZE.

**Ambiguous top-level names are never referenced bare (issue #281).**
`reset_targets` pairs every item with the reference that names it, checked
against an index of every data item and condition name in the program
(`_name_index` / `_unique_reference`: the qualifiers must appear, in order,
among exactly one candidate's named ancestors). A 01/77 whose name is also
a subordinate item elsewhere cannot be qualified, and its bare name made
cobc reject `UT-RESET-WORKING-STORAGE`: an elementary one is skipped (no
program statement can reference it either), a group is reset through its
children qualified by it (`CNT OF HDR`), recursively, skipping any child
still not unique. The BEFORE-ALL snapshot saves the same (item, reference)
pairs.

**FILLER VALUEs are restored (issue #196).** A FILLER cannot be named in
a MOVE, and the old reset assumed its VALUE "survives INITIALIZE" -- true
only until a case overwrote the whole group (`MOVE SPACES TO <report
line>`, a group MOVE, READ INTO), after which every later case saw the
changed bytes. A VALUE-less group with a FILLER VALUE anywhere under it
(`_has_filler_value`) is now reset with `INITIALIZE <group> WITH FILLER ALL
TO VALUE THEN TO DEFAULT`, which restores the FILLER's VALUE and every
named child's in one statement (checked on GnuCOBOL 3.1). Combined with an
ODO table it takes the two-step form above, each step `WITH FILLER`.
A group whose FILLERs carry no VALUE (record padding) keeps the plain
`INITIALIZE` plus per-child restores, but `WITH FILLER` whenever any FILLER
sits under it (`_has_filler`, #278): INITIALIZE skips FILLERs otherwise, so
the bytes a group MOVE / READ INTO left in the padding leaked into every
later case.

**INDEXED BY index names are saved and restored (issue #189).** An index
name is not a data item, so the reset never saw it: a case that did `SET
IX UP BY 1` left the next case subscripting from 2. A fresh index's value
is compiler-defined (GnuCOBOL 3.1 starts at 1; 3.2 under `-std=mvs` was
seen at 0), so instead of picking a constant, `reset.index_names` lists
every `INDEXED BY` name in the DATA DIVISION, `index_working_storage_lines`
declares `UT-IDX-SAVED` plus one `UT-IDX-SAVE-NNN USAGE INDEX` per name,
and `index_reset_lines` makes the first reset (which runs before any
program code) save each index and every reset restore it. Both are wired
through `engine/checks.py`'s `extra_working_storage` / `extra_reset_lines_for`,
so all four splice pipelines get them. `index_names` returns one reference
per *declaration*: a name declared by two tables (one copybook under two
01s) is qualified through the table's named ancestors, FILLERs skipped
(`IX OF ENT OF IN-REC`) -- the bare `SET ... TO IX` was ambiguous and cobc
rejected the driver (#249). An index a BEFORE-ALL step SETs or SEARCHes
keeps that position in every case: `plan_snapshot` adds one `01
UT-SNAP-nnn USAGE INDEX.` per `index_names` entry, `SET`-saved in
`UT-SAVE-STATE` and `SET` back in `UT-RESTORE-STATE`, which runs after the
reset (#280; before, each case saw the start-up value).
Since issue #333 `index_names`
also lists every WORKING-STORAGE / LOCAL-STORAGE `USAGE INDEX` *data item*
outside any table whose name is declared once, so it gets the same save /
restore (SET between index data items is legal); before, `SET WS-IX UP BY
4` in one case left the next starting at 4. Whatever the reset still
cannot put back is listed by `reset.unreset_items` and reported by
`run_static_checks` as a note (printed by run/lint/debug/export).

`_is_group` must only count children that carry a `level` attribute:
lucille.cobol's `children` list on a data item mixes in clause nodes (e.g.
`PictureClause`) alongside subordinate data items.

These reset lines feed `driver.build_driver`, which wraps them into the
`UT-RESET-WORKING-STORAGE` paragraph — called at the top of every
`UT-TESTCASE-NNN` paragraph (only generated at all `if reset_lines`).

**Upstream dependency**: requires lucille.cobol's numeric-VALUE-clause fix
(`tests/cobol/regression/test_numeric_value_clause.py` upstream) — before it,
`VALUE 5`, `VALUE IS <n>`, and `VALUE -5` parsed as `value_clause=None`,
which made `reset.py` silently reset to the type default instead of the
declared value.

`reset_lines_for_items(items)` (2026-07-08) factors the item-loop out of
`reset_move_lines` so any WORKING-STORAGE-*shaped* item list gets the
identical treatment without duplicating the rules table above —
`splicer.linkage` is the other caller, for LINKAGE items it has neutralized
into WORKING-STORAGE (see next section).

# ENTRY/LINKAGE Neutralization (linkage.py)

Fixes a real crash class, not a hypothetical: a program with a named
`ENTRY '<name>' USING <linkage-group>` alongside a bare, no-`USING` default
entry (the IMS DL/I `ENTRY 'DLITCBL'` idiom — `ACCTPRG`, `DEPTBMP`,
`DEPTIMSM`, `FNDTXFR`, `LNRECOV` in the real-world corpus). lucille mock's
driver only ever `PERFORM`s the default entry directly, in the same
compilation unit; it never `CALL`s the program through the named `ENTRY`.
The LINKAGE SECTION storage that entry's `USING` would bind is therefore
never allocated, and any reference to it from code reachable off the
default entry dereferences unbound memory — verified against the real
GnuCOBOL toolchain: SIGSEGV, exit 139. See
the 2026-07-08 ims-linkage-support design note (removed).

`analysis.linkage.linkage_plan(program)` detects the shape (`None` for an
ordinary CALL-only program: an absent/empty LINKAGE SECTION -- `ENTRY`
statements are optional, generalized 2026-08-27 to cover the idiomatic CICS
`LINKAGE SECTION. 01 DFHCOMMAREA. ...` / `PROCEDURE DIVISION.` shape with no
`ENTRY` at all, since the IMS design's own finding 2 already proved the
storage is unbound regardless of `ENTRY`'s presence -- see
the 2026-08-27 cics-eib-linkage-support design note (removed) Part 1).
`refusal.check_linkage_layout(program, lines)` gates it
with three guardrails, refusing `UNSUPPORTED_LINKAGE_LAYOUT` rather than
guessing when any fails: the default entry's header must be delimitable
(`analysis.linkage.procedure_header_clause_spans`: no `CHAINING`, and a
closing period somewhere after a `USING`/`RETURNING` list -- a 50-line cap
refused one-parameter-per-line headers until 2026-11-16, and the refusal
now says which of the two it hit); LINKAGE
SECTION must be the last DATA DIVISION section (nothing after it that
would wrongly get absorbed too); and the computed header line must
textually verify as `LINKAGE SECTION` before ever being commented.

**Entry parameters (2026-10-10).** A default entry with its own
`PROCEDURE DIVISION USING ... [RETURNING ...]` -- the ordinary CALLed
subprogram, a translated CICS LINK server, an IMS MPP's PCB list, a DB2
stored procedure -- used to be refused (the "Milestone B" CALL-driving
case). The driver PERFORMs paragraphs and never CALLs the program, so
nothing would bind those parameters anyway: `neutralize` now also blanks
the clause (width-preserving `replace_columns`, every wrapped line up to
the closing period) and the parameters fold into WORKING-STORAGE with the
rest of the LINKAGE SECTION. A `.cut` sets entry values with `MOVE`
(TESTCASE, BEFORE-EACH, BEFORE-ALL) and asserts output parameters with
`EXPECT`; `extra_reset_lines` resets them before every case and
`splicer.snapshot` saves them after BEFORE-ALL. The enterprise corpus's
CICSLINK, IMSMPP and DB2SP now scaffold instead of refusing.

`neutralize(lines, program, plan)` — verified empirically to compile and
run clean — comments out every `ENTRY` statement's span (`statement_span`,
same helper other top-level splices use, unioned with each entry's own line
into the boundary set so multiple ENTRY statements can't swallow each
other) and the single `LINKAGE SECTION.` header line, via the same
`_source_edits.comment_and_replace` primitive everything else in this module
uses. No data is physically relocated: with no section header separating
them from WORKING-STORAGE, GnuCOBOL folds the LINKAGE items into it.
Because every call passes an empty `replacement`, no line is ever inserted
or removed — this transform cannot shift any other line-number-dependent
step in the pipeline, so it runs early, right after
`normalize_fixed_format`, unconditionally safe regardless of order.

The promoted items still belong to the LINKAGE section in `result.ast` —
the transform edits text, not the AST — so `reset.reset_move_lines`'s
WORKING-STORAGE walk never sees them. `extra_reset_lines(plan)` generates
their reset lines separately (via `reset.reset_lines_for_items`, reusing
the identical VALUE-restoring rules) and the CLI appends them to
`reset_move_lines`'s output before building the driver. Consequence: no new
mocking primitive was needed for these programs at all — their only IMS
access pattern, `CALL 'CBLTDLI' USING ...`, was already an ordinary
`MockCategory.CALL` boundary; a `.cut` author can `MOCK CALL "CBLTDLI"` and
`MOVE` a status value into what is now real, addressable WORKING-STORAGE
(e.g. `CUST-STATUS`) to simulate a DL/I outcome.

## `SET ADDRESS OF` on a folded item (2026-08-28 fix)

Since 2026-11-18 each folded 01/77 item whose `SET ADDRESS OF` is redirected
(`LinkagePlan.unbound`, filled by `engine.checks`) starts every case as
`MOVE LOW-VALUES` (`unbound_reset_lines`, after its ordinary reset): the
program meant to read storage it was handed (a z/OS control block, a
pointer a mocked CALL fills in), and binary zeros are what an ended chain
reads as, so a walk such as AWS CardDemo CBSTM03A's TIOT loop stops instead
of looping on blank storage until the timeout.

Folding the LINKAGE items into WORKING-STORAGE gives them real storage --
which is precisely what makes rebinding their address illegal afterwards.
GnuCOBOL only accepts `SET ADDRESS OF X TO <ptr>` when `X` is a LINKAGE or
`BASED` item, and rejects a folded one with `cannot change address of 'X',
which is not BASED or a LINKAGE item`. On the IMS DL/I PSB-scheduling idiom
(a `7000-SCHEDULE-PSB` paragraph doing this once per PCB/DIB mask -- 
`LK-DIB-LIST`, `HY7000-DIB`, `LKPCB-*`, ...) that is ~20 hard compile
errors per program, every one of them introduced by the fold itself.

Marking the folded items `BASED` is the obvious-looking fix and is wrong:
a `BASED` item has no storage until something gives it an address, which
puts the program straight back into the unbound-memory SIGSEGV this whole
transform exists to prevent (the pointer would come from a mocked
`CALL 'CBLTDLI'`, i.e. NULL). So the **statement** gives, not the storage.

`analysis.linkage.address_of_sites(lines, plan)` finds every
`ADDRESS OF <folded item>` occurrence on the RECEIVING side of a `SET` and
`splicer.linkage.redirect_address_of` overwrites each one with
`DISCARD_POINTER` (`UT-ADDR-SINK`), space-padded to the identical width via
`_source_edits.replace_columns`. Consequences worth knowing:

**Real rebinds where the address is the program's own (issue #226,
option 1 with the mocked-boundary exception).** The redirect made every
read through a re-addressed item see its blank folded storage
(`SET ADDRESS OF LK-VIEW TO ADDRESS OF WS-BUF` then `MOVE LK-VIEW ...`
read spaces). `analysis.linkage.rebindable_sites` now keeps the rebind for
a site whose sending operand is `ADDRESS OF <item>`, or a pointer the
PROCEDURE DIVISION only ever writes with `SET <ptr> TO ADDRESS OF ...`
(and otherwise only reads as another rebind's source). For those items
`splicer.linkage.mark_based` inserts `BASED` after the name on the 01/77
declaration line (widening that one DATA DIVISION line; no line moves),
records a `Rebinding` on `LinkagePlan.rebindings`, and the item gets
`UT-LKB-nnn PIC X(n)` backing storage (n from `snapshot._max_bytes`,
declared through `engine.checks.extra_working_storage`).
`extra_reset_lines` points it back at that storage *before* the folded
items' own resets, so a previous case's alias is never written through;
the BEFORE-ALL snapshot saves and restores its address (`SET`) ahead of
any data. Every other site -- a pointer a CALL or EXEC fills in (the IMS
`UIBPCBAL` idiom: NULL from a mocked `CBLTDLI`), one a MOVE touches,
`NULL`, a qualified or subscripted source, or an item whose declaration
line cannot be found -- keeps the redirect below, which can never
dereference an address the test run does not have. `run` prints which
items were kept as real rebinds.

- **Column- and line-preserving**, like `neutralize` above and unlike
  `cics_eib`'s insertion: nothing any `SourceLocation` indexes into moves,
  so this is safe at the point in the pipeline where it runs (step 5 of
  `engine.checks.run_static_checks`, right after `neutralize`).
- **The `SET` keeps executing** -- the rebind is discarded, control flow and
  sentence structure are unchanged, and (unlike commenting the statement
  out) a sibling statement sharing the line is untouched.
- **`UT-ADDR-SINK` is only declared when a site needed it**
  (`extra_working_storage_lines`), reaching the source through
  `driver.build_driver`'s `extra_working_storage_lines` -- the same route
  `cics_eib`'s synthesized block takes, merged with it by
  `engine.checks.extra_working_storage` so all four splice-and-compile
  pipelines stay in step. It needs no reset line: nothing ever reads it.
- **Value-side occurrences are deliberately left alone.**
  `SET <ptr> TO ADDRESS OF <folded item>` is legal COBOL and stays correct
  after the fold -- only *rebinding* the item becomes illegal. So are a
  `CALL ... USING ... ADDRESS OF <folded item>` argument (the CICS-DL/I
  `CALL 'CBLTDLI' USING PCB-FUNC PSB-NAME ADDRESS OF DLIUIB` idiom -- legal
  on a WORKING-STORAGE item, verified against GnuCOBOL 3.1.2) and anything
  inside `EXEC ... END-EXEC` (`EXEC CICS ADDRESS TCTUA(ADDRESS OF TCTUA)`),
  which the splicer replaces wholesale with a mock or a trap stub.
- **Classified per statement, not per line (2026-09-28 fix).** Sites used to
  be classified per line (nearest `SET` on the same line), which refused
  every multi-line shape above -- and even the bare `EXEC CICS ADDRESS`
  line, whose trailing `ADDRESS` keyword read as a dangling `ADDRESS OF`.
  `address_of_sites` now tokenizes the whole text (string literals and `*>`
  comments skipped) and walks back from each `ADDRESS OF <folded item>`:
  a SET receiving operand can only be preceded by `SET`, other receiving
  operands (names, `OF`/`IN`, subscripts, commas). The first token outside
  that vocabulary decides -- `SET` means receiving; `TO`/`BY` (every SET
  form reaches one before its sending side), `USING`, a verb, an unmatched
  `(`, `EXEC`, a sentence period mean it is left alone. A receiving operand
  on a later line than its `SET` is now rewritten, not refused.
- **Detection is textual, not AST-driven**, because lucille.cobol's
  `SetStatement` drops the target-side `ADDRESS OF` entirely -- `SET ADDRESS
  OF X TO Y` and `SET X TO Y` both arrive as `targets=["X"]`, so the AST
  cannot tell the two apart (verified against lucille.cobol 1.8.0). Only the
  *value* side carries a flag (`value_is_address_of`).
- **Anything unclassifiable refuses** rather than being guessed at:
  `refusal.check_linkage_layout` turns each problem `address_of_sites`
  reports into `UNSUPPORTED_LINKAGE_ADDRESSING`. Since 2026-11-16 a
  receiving `ADDRESS OF <item>` split across lines (`SET ADDRESS OF` /
  `LK-ITEM TO P`) is rewritten too: its words on earlier lines are blanked
  (`AddressOfSite.blanked`) and `UT-ADDR-SINK` is written on the item's
  line, over the item and the blanks before it (`anchor` keeps the
  `ADDRESS` word's position for `rebindable_sites`). Still refused: such a
  split whose item's line has less than 12 columns from the start of its
  words back over leading blanks.

Verified end to end against real GnuCOBOL 4.0: the rewritten program
compiles, runs and passes its test case; the un-rewritten one does not
compile at all.

# CICS mocks default to NORMAL (cics_resp.py, issue #320, 2026-10-16)

Every mocked EXEC CICS branch starts with `MOVE 0 TO <item>` for the
command's own `RESP(item)` / `RESP2(item)` operands
(`cics_resp.resp_operands`: single data names only, a subscripted operand
is left to the body) and for `EIBRESP` / `EIBRESP2` when the program's
text names them (declared, or synthesized by `cics_eib`; computed once per
splice in `orchestrator.splice_program` and passed as
`build_site_dispatch(..., eib_resp_names=...)`). Real CICS sets them on
every command; before, an empty mock left the previous mock's condition
(NOTFND = 13) in RESP and the next success check took its error branch.
The body's own MOVEs follow, so they win -- the same contract as a file
op's implicit `MOVE "00"` to its FILE STATUS. This is the splice-side
default for hand-written mocks; #253 is the separate
`generate` scaffold fix that stopped writing a random RESP value.

After the body (and after a ROWS block's row or TERMINAL MOVEs),
`cics_resp.cics_resp_mirror` (2026-11-05, round 2) keeps the RESP field and
EIBRESP equal (RESP2 and EIBRESP2 too) when the command has the option and
the program has the EIB field: `IF <resp> NOT = 0 MOVE <resp> TO EIBRESP
ELSE MOVE EIBRESP TO <resp>`. Both start at 0, so whichever one the body
set is the condition; the RESP field wins when the body set both. Real
CICS copies EIBRESP into the RESP field, and a program testing `EIBRESP`
after a command written with RESP(...) used to read NORMAL for a mocked
NOTFND.

`CONDITION IS X` (2026-11-05) then moves X's `DFHRESP_VALUES` number to
`EIBRESP` (when the program has one) before the `GO TO` of the HANDLE
CONDITION label, or with nothing after it for an IGNOREd condition: real
CICS reports the condition there either way, and a handler testing
`EIBRESP = DFHRESP(NOTFND)` used to read the NORMAL default.

# Success defaults for CALL, EXEC SQL and EXEC DLI mocks (injector.py, 2026-11-05)

The same rule for the other boundaries whose outcome lives in a shared
field (`injector._success_defaults`, emitted right after the CICS
defaults, before captures and the body):

- an MQI call (`BoundarySite.is_mq`, or `mq_target`: a dynamic CALL whose
  identifier lucille cobol's `DynamicCallAnalyzer` can only resolve to MQI
  entry points, `mock_surface._mark_dynamic_mq_calls`) also moves 0
  (MQCC_OK / MQRC_NONE) to its CompCode and Reason, its last two USING
  arguments (`injector._mq_reply_fields`; round 2, 2026-11-05). An empty
  `MOCK MQ "MQOPEN"` left the program's own initial CompCode, and MQGET
  ROWS that only set the buffer never counted a message. This is the
  splice-side twin of the generator's #205 reply.
- a static or dynamic CALL mock moves 0 to `RETURN-CODE`: a real CALL sets
  the caller's RETURN-CODE from the callee's (0 unless the callee sets
  one; verified under GnuCOBOL), and a mock left the caller's own earlier
  value -- `MOVE 8 TO RETURN-CODE`, `CALL "LOGIT"`, `IF RETURN-CODE = 0`
  took the wrong branch. A `USE REAL CALL` branch runs the CALL itself
  and gets no default.
- an EXEC SQL mock moves 0 to `SQLCODE` (and `"00000"` to `SQLSTATE` when
  the program names it) when the program has an SQLCA (`SQLCA` or
  `SQLCODE` among its words, `build_site_dispatch(sqlcode=...)`): an empty
  `MOCK SQL "CLOSE C1"` after a FETCH loop ended on 100 reported 100.
- an EXEC DLI mock moves SPACES to `DIBSTAT` when the program has a DIB
  (`DIBSTAT` among its words, declared or synthesized by `cics_eib`;
  `dibstat=...`): the GB a get-next loop ended on answered the next call.

ROWS prefixes, TERMINAL groups and the body come after and win.
`CALL "CBLTDLI"` / MQ calls report through their own arguments (PCB
status, CompCode), which no default can name; their mocks set them.

# DFHRESP Expansion (cics_resp.py, 2026-09-28)

`expand_dfhresp(lines)` does what the CICS translator does to
`DFHRESP(<condition>)`: replaces it with the condition's EIBRESP number
(`DFHRESP(NORMAL)` -> `0`, `DFHRESP(MAPFAIL)` -> `36`). Unlike DFHVALUE's
hundreds of CVDAs, the DFHRESP table is small and IBM only ever appends to
it, so `DFHRESP_VALUES` reproduces it exactly -- restricted to values two
independent sources agree on (IBM's "Response codes of EXEC CICS commands"
and the full EIBRESP list); a missing entry refuses, a wrong one would
silently flip a branch.

- **Width-preserving** via `_source_edits.replace_columns`, like
  `redirect_address_of`: no line or column moves, so it runs in step 5b of
  `run_static_checks` (and in `generate`) without disturbing any
  `SourceLocation`.
- **Runs before `check_cics_eib_layout[_scoped]`**, so the gate only ever
  sees what was not expanded: DFHVALUE, an unknown condition name, a call
  split across lines. A call inside a string literal is left alone (text).
- One note per run lists every condition expanded and its value.
- **`.cut` text too** (2026-10-13, #169): `expand_dfhresp_text(line)` is
  the parser-side counterpart (not width-preserving; skips strings and
  inline `*>` comments) and returns unknown condition names, which
  `parse_cut` refuses -- see [dsl](dsl.md).

# CICS EIB Field Synthesis (cics_eib.py)

Fixes a compile-time gap, not a runtime one: a real CICS translator inserts
`DFHEIBLK`'s LINKAGE SECTION layout ahead of `cobc` ever seeing the source,
so a program referencing `EIBCALEN`/`EIBAID`/etc. from ordinary COBOL
(outside any `EXEC CICS` block, which `injector.build_exec_trap` already
splices away whole) has no declaration for those names anywhere lucille mock's
pipeline ever sees -- an undeclared-data-name `cobc` compile error, not the
IMS case's runtime SIGSEGV. See
the 2026-08-27 cics-eib-linkage-support design note (removed).

`analysis.cics_eib.cics_eib_plan(program, lines, suite_lines=None)` detects
the shape (`None` when no EIB/DIB name is referenced anywhere in `lines` or
in `suite_lines` -- `run_static_checks` passes the `.cut` text minus
full-line comments, since a test that sets EIBCALEN or asserts EIBRESP of
a program that never names one splices that name into the same build,
issue #269 -- or every referenced name
is already declared somewhere in the program's own DATA DIVISION -- e.g. a
hand-declared or `COPY DFHEIBLK`-expanded copy). `refusal.check_cics_eib_
layout(program, lines)` guards the two situations this feature cannot
safely handle -- `UNSUPPORTED_CICS_MACRO` (`DFHRESP(...)`/`DFHVALUE(...)`
macro calls, which only a real CICS translator can expand) and
`UNSUPPORTED_CICS_DFHCOMMAREA` (`DFHCOMMAREA` referenced but never declared
anywhere -- unknowable size, refuse rather than guess one; a program that
*does* declare its own `LINKAGE SECTION. 01 DFHCOMMAREA. ...` is covered by
the generalized ENTRY/LINKAGE neutralization above instead) -- independent
of `cics_eib_plan`, additive to `check_linkage_layout`, not exclusive-or.

`UNSUPPORTED_CICS_MACRO` is reachability-scoped for `run`/`lint`/`export`/
`debug` (`check_cics_eib_layout_scoped`; `generate`/`fixtures` keep the
unscoped entry point). When a macro call is confined to a paragraph no
selected test case can execute, `engine.checks.run_static_checks` waives the
refusal and rewrites the call's own columns to `-1` with
`_source_edits.replace_columns` -- space-padded to the identical width, so
unlike `cics_eib`'s insertion below this edit moves neither a line nor a
column, and is safe at the point in the pipeline where it happens (step
5b, before `collect_scope_map`). See [analysis](analysis.md)'s
whole-program refusal table for the full classification rules.

Unlike `splicer.linkage.neutralize` (comment-only, line-count-preserving,
safe to run at any point in the pipeline), `splicer.cics_eib.working_
storage_lines(plan)` *inserts* new physical lines -- a synthesized `01
DFHEIBLK.` group with the standard IBM CICS EIB layout (29 named fields,
2 `FILLER` reserved slots for byte-alignment; see the design doc for the
full PICTURE clauses). Every `SourceLocation`-driven step downstream of
`normalize_fixed_format` would misalign if this ran early like `linkage.py`
does, so it never edits `lines` directly. Instead its output is merged into
`driver.DriverArtifact.working_storage_lines` via `build_driver`'s new
`extra_working_storage_lines` parameter, reaching `splicer.insertion.insert_driver`
the same way the driver's own bookkeeping fields (`UT-CURRENT-CASE` etc.)
already do -- the one insertion point already proven safe, no second splice
mechanism needed. `splicer.cics_eib.reset_lines(plan)` is a single
`INITIALIZE DFHEIBLK` line, appended to `reset_move_lines`'s output the same
way `linkage.extra_reset_lines` already is; `DFHEIBLK` carries no `VALUE`
clauses, so `reset.py`'s existing VALUE-less-group rule (zero COMP/COMP-3,
space-fill alphanumeric) applies, which happens to already be the realistic
"no COMMAREA passed, first invocation" default (`EIBCALEN = 0`).

Wired into all four splice-and-compile pipelines identically to `linkage`'s
own wiring: `_cmd_run`, `_cmd_debug`, `_cmd_export`, and `mutation.runner.
_run_suite_once`; `_cmd_generate` prints the same transparency preview
(`applied=False`) `linkage` does. **Not yet verified against real GnuCOBOL**
-- no working Docker daemon when this was built; see the design doc's "No
corpus evidence" section for the required follow-up.

# Terminator Neutralization (GOBACK/STOP RUN, Approach B)

`refusal.find_terminator_plans` finds every `StopStatement`(RUN-form)/
`GobackStatement`/`EXIT PROGRAM` (issue #212) reachable from at least one test case whose enclosing
paragraph -- and every intermediate paragraph between it and the test's
`perform_target` -- is reached exclusively via plain, unconditional,
single-shot, top-level `PERFORM` statements (`refusal._plain_perform_edges_from`,
which excludes `PERFORM ... UNTIL`/`VARYING`/`TIMES` edges --
`perform_type != "SIMPLE"` -- since `EXIT PARAGRAPH` only ends the
current loop iteration, not the loop itself, so a terminator reachable
only through a loop's target paragraph is not safely neutralizable.
Caveat found by the 2026-07-09 final branch review: the *out-of-line*
form of `PERFORM para VARYING ...` isn't parsed by lucille.cobol at all
-- the clause is silently dropped, leaving `perform_type` mistagged as
`"SIMPLE"`. What actually keeps this shape from reaching the terminator
logic today is the unrelated `PARSE_WARNING` gate in `check_whole_program`,
triggered by lucille.cobol's own dropped-clause warning -- pinned by
regression tests in `refusal/test_whole_program.py`/`test_terminator_support.py` so a
future lucille.cobol fix that silences the warning without also fixing
`perform_type` tagging fails loudly instead of reopening this silently),
never a `GO TO` target anywhere in the program
(`refusal._go_to_targets`), and, for a `SECTION` member, entered in
only one way (`refusal._section_member_modes`, 2026-10-27): inside a
`PERFORM <section-name>` range (the section's first paragraph, or a later
one reached from it by fall-through) it leaves with `EXIT SECTION`;
PERFORMed only by its own name it leaves with `EXIT PARAGRAPH`
(`TerminatorPlan.exit_kind`, and `chain_exit_kinds` for a chain PERFORM
held in a section-mode member). A member entered both ways, inside a
THRU range, or a GO TO target is refused — see
the 2026-10-27 section-member-terminators design note (removed) (which extends
the 2026-07-10 section-scoped-terminator-support design note (removed)). Safe
terminators
are replaced with `MOVE "Y" TO UT-EARLY-EXIT` + `EXIT PARAGRAPH`
(`injector.build_terminator_neutralization`); every intermediate
`PERFORM` statement on the chain gets `IF UT-EARLY-EXIT = "Y" EXIT
PARAGRAPH END-IF` inserted immediately after it
(`injector.build_chain_check`, via `_source_edits.insert_lines_after` --
the only splice primitive in this codebase that preserves the original
statement rather than replacing it). A chain `PERFORM` nested in an
IF/ELSE branch, an EVALUATE WHEN or an inline `PERFORM ... END-PERFORM`
body gets its check right after itself, inside that branch, at the end of
its `nested_statement_span` (`TerminatorPlan.chain_spans`, keyed by
`id(perform)`; issue #337) -- `statement_span` would end at the next
top-level statement, i.e. after the enclosing END-IF/END-PERFORM, so the
rest of the branch still ran and an inline loop kept iterating. Inside an
inline loop body the check's `EXIT PARAGRAPH` leaves the loop too. A
nested chain `PERFORM` with no safe nested span (it shares its line, or
the next scope word does) refuses every terminator the case reaches
(`UNSUPPORTED_TERMINATOR_LAYOUT`). A chain `PERFORM` held by a
SECTION's first paragraph -- the only section member the chain walk
enters, via `PERFORM <section-name>` -- gets `EXIT SECTION` in its check
instead (`TerminatorPlan.chain_exit_kinds`, the same rule as the
terminator's own `exit_kind`; issue #338): `EXIT PARAGRAPH` fell into the
section's next paragraph. `driver.py` needs only one addition:
`UT-EARLY-EXIT` declared once, reset to `"N"` per test case. No paragraph
restructuring -- `UT-TESTCASE-NNN`'s existing checks run automatically
once the flag has propagated back via ordinary, unmodified `PERFORM`
returns. An earlier design (`GO TO` redirect into a `PERFORM ... THRU
...` range) was proven unsound by a verification spike and replaced
before any of it shipped -- see
the 2026-07-08 goback-stop-run-support design note (removed).

**Terminators that end the main line (2026-11-02, `TerminatorPlan.exit_kind`
"PROGRAM").** A case PERFORMing THRU the program's last paragraph
(`refusal.program_last_paragraph`) runs the main line to the end of the
program. A STOP RUN/GOBACK/EXIT PROGRAM such a case reaches, that the chain
rules above refuse, ends it instead with `MOVE "Y" TO UT-EARLY-EXIT` + `GO
TO UT-PROGRAM-END` (`refusal.PROGRAM_END_PARAGRAPH`) -- provided no PERFORM,
THRU range, SECTION PERFORM or SORT/MERGE/XML procedure of the program can
reach its paragraph (`_plans._perform_frame_reach`, `_main_line_end_problem`).
That walk starts from each range, follows every GO TO out of it and the
paragraphs control then falls into, but not past the range's own end: a
PERFORM of a paragraph the main line also GO TOs returns at its end (NIST
NC105A's `PERFORM MOVE-WRITE-F1-32`), where `_reachable_paragraphs`' fall-
through closure would have it reach the rest of the program. With EXEC
SQL/CICS in the program (WHENEVER / HANDLE CONDITION jump without a GO TO
statement) or a range or target it cannot place, it uses
`_reachable_paragraphs` instead. Then the driver's own PERFORM is the only
one active when it runs, and the GO TO stays inside that PERFORM's range:
the driver PERFORMs `THRU UT-PROGRAM-END` wherever a case names the last
paragraph (`build_driver(program_end=refusal.program_end_thru(...))`), and
`cli._common._insert_end_of_program_trap` puts `UT-PROGRAM-END. EXIT.` right
after the program's last paragraph, ahead of the `UT-END-OF-PROGRAM` trap.
This is not Approach A: that jumped out of the program's own pending
PERFORM; here none is pending. A statement one case needs as EXIT
PARAGRAPH and another as the main-line end is refused (`cannot end both
ways`). The existing rules are tried first, so every terminator they
already planned is planned the same way. Tests:
`tests/mock/unit/test_main_line_cases.py`,
`tests/mock/integration/test_main_line_case.py`.

**Mixed-form SORT/MERGE (2026-11-03).** A SORT/MERGE site carrying
`BoundarySite.sort_procedure` (a USING/GIVING file on one side, a procedure
on the other) gets `PERFORM first [THRU thru]` before its dispatch for an
INPUT PROCEDURE and after it for an OUTPUT PROCEDURE
(`orchestrator.site_replacement`): the mock stands for the file side and
the procedure runs as the SORT would run it, with its RELEASE/RETURN
mocked. Tests: `tests/mock/unit/test_sort_merge_mocking.py`,
`tests/mock/integration/test_sort_procedures.py`.

**Terminators that GOBACK to the test (2026-11-03, `TerminatorPlan.exit_kind`
"RETURN").** The last resort when neither the chain rules nor the main-line
end fit: a GO TO target, a STOP RUN under a PERFORM ... THRU/TIMES/VARYING
or a section member with no mode, a statement two cases need to end
differently (NIST: the CCVS `GO TO` error exits, ST/SM programs). The
driver then runs every case's PERFORM inside `CALL "LUCILLE-RUN-CASE"`
(`driver.CALL_FRAME_ENTRY`): `call_frame_lines` appends a `UT-RUN-CASE`
paragraph holding `ENTRY "LUCILLE-RUN-CASE"`, an `EVALUATE UT-CURRENT-CASE`
of the cases' PERFORMs and `GOBACK`; each `UT-TESTCASE-NNN` CALLs it in
place of its PERFORM (`build_driver(call_frame=refusal.needs_call_frame(...))`),
and `cli._common.mark_recursive` adds `IS RECURSIVE` to the PROGRAM-ID (a
program may not CALL itself while it runs otherwise; an INITIAL or
RECURSIVE one is left alone). The terminator becomes `MOVE "Y" TO
UT-EARLY-EXIT` + `GOBACK` (`build_terminator_neutralization("RETURN")`),
which leaves every PERFORM the program has open, from any depth, as the
real STOP RUN does; GnuCOBOL keeps the PERFORM stack per CALL, so the next
case starts clean (verified on cobc 3.1 `-std=mvs`). One RETURN plan serves
every case and replaces a plan an earlier case made. An EXEC CICS
RETURN/XCTL/ABEND gets it too (round 2, 2026-11-05; it used to be refused,
which made every HANDLE CONDITION handler ending in RETURN or XCTL
untestable, since the handler is a GO TO target): its dispatch is wrapped by
`build_cics_terminator_exit("RETURN")` (`GOBACK`, inside `IF <resp> = 0`
with RESP/NOHANDLE), and a main-line "PROGRAM" plan by `GO TO
UT-PROGRAM-END` the same way. Refused (`_plans._return_problem`): a
terminator an XML
PARSE procedure can reach (the parser would be left inside the statement;
`_perform_frame_reach(procedures_only=True)`); one that cannot be spliced
(shares its line); and one a hook PERFORM step reaches, since hooks run
outside the frame. A SORT/MERGE procedure may be left: GnuCOBOL ends the
active sort when the CALL returns and the next case's SORT starts afresh
(`tests/mock/integration/test_sort_procedures.py`). Tests: `tests/mock/unit/test_call_frame.py`,
`tests/mock/unit/terminators/`,
`tests/mock/integration/test_call_frame_terminator.py` (fixture
`tests/mock/fixtures/terminators/DEEP.cbl`).

**EXEC CICS RETURN/XCTL/ABEND** (issue #215, option (a)): these never
give control back, so `mock_surface.is_terminator_site` counts a CICS site
whose command is one of `CICS_TERMINATOR_COMMANDS` as a terminator too.
It stays an ordinary mockable CICS site (the gates still demand its
MOCK), but `find_terminator_plans` plans or refuses it exactly like
GOBACK, and the orchestrator wraps the site's own dispatch block with
`injector.build_cics_terminator_exit`: the flag + `EXIT PARAGRAPH` after
`END-EVALUATE`, so the mock body runs first. With `RESP(field)`
(`TerminatorPlan.resp_field`) a failed command returns control, so the
field is preset to 0 before the dispatch (what a successful command
leaves there; the mock body may set a failure code) and the exit is taken
only `IF field = 0`. A RESP operand that is not one data name refuses.
`NOHANDLE` without RESP is the same contract with the condition in
EIBRESP, so `resp_field` is `EIBRESP` there (#301), and
`analysis.cics_eib.cics_eib_plan` counts such a command as a reference to
EIBRESP so DFHEIBLK is synthesized even when the program never names it.
`_falls_through` and `exact_counts` treat these commands as path ends.

**`RETURNING`/`GIVING` operands** (issue #219): `STOP RUN RETURNING n` /
`GOBACK RETURNING n` (lucille.cobol's `StopStatement.returning` /
`GobackStatement.returning_value`) set RETURN-CODE, so the replacement
starts with `MOVE n TO RETURN-CODE` (`TerminatorPlan.return_code`). An
operand that is not an integer literal or a single data name refuses
`UNSUPPORTED_TERMINATOR_LAYOUT` rather than being dropped.

**A test's (or hook step's) own `PERFORM X THRU Y`** (issue #211): the
neutralization only ends `X`, after which the driver's THRU range falls
through into the rest of the range. `_plans._thru_tail_problem` therefore
refuses `UNSUPPORTED_TERMINATOR_LAYOUT` for every terminator such a case
reaches unless every paragraph after `X` in the range is exit-only
(`X-EXIT. EXIT.`) or a phantom `"."` -- so the common `PERFORM X THRU
X-EXIT` idiom still plans, while a range covering real paragraphs refuses
instead of running them on the early-exit path.

# GO-TO-to-EXIT-PARAGRAPH Simplification

**STATUS: implemented, not yet verified against real GnuCOBOL** -- the
Docker-required integration fixture that would confirm it has not been run.

`refusal.find_goto_exit_plans(program, scope_map, lines)` is whole-program
and unconditional on any test case (like `NESTED_EXEC`'s reasoning, but
"plan or silently skip" rather than "plan or refusal" -- declining this
optimization is always safe). It targets the idiomatic mainframe
early-exit pattern `find_terminator_plans`'s own `UNSUPPORTED_TERMINATOR_
LAYOUT` message already names as a workaround: `IF cond GO TO MAIN-EXIT
END-IF ... MAIN-EXIT. EXIT.` -- a `GO TO` into a paragraph whose entire
body is one bare `EXIT.` (`refusal._is_exit_only_paragraph`). Rather than
trying to fix the *target* paragraph's return machinery the way the two
rejected candidates in
the 2026-07-10 goto-reachable-terminators design note (removed)
did, this splices the `GO TO` **itself**, at its own call site, into
`EXIT PARAGRAPH`/`EXIT SECTION` -- control never physically transfers to
the target at runtime, so the "was this paragraph ever entered via GO TO"
hazard never applies to it.

Safety preconditions mirror `find_terminator_plans`' own: the GO TO's
enclosing paragraph must not itself be in `_go_to_targets`/
`_go_to_fallthrough_targets`, and must be top-level -- `SECTION`-scoped
enclosing paragraphs are declined, not supported (see below). The
exit-only paragraph must also be the enclosing paragraph's immediate
successor in source order, with nothing else between them. And no
in-program `PERFORM` (any form) or SORT/MERGE/XML PARSE procedure range may
*end* at the enclosing paragraph (`_plans._in_program_range_ends`, issue
#213): under a plain `PERFORM 1000-A` (no `THRU 1000-EXIT`) the real GO TO
leaves the PERFORM range and never returns, which is the classic
forgotten-THRU bug, and rewriting it into a clean return would hide that
bug. A `.cut`/hook PERFORM of the enclosing paragraph without THRU is
deliberately not checked: that THRU elision is the intended convenience
(without the rewrite the GO TO would run off the end of the test driver).
All-or-nothing
per target paragraph -- `_go_to_targets` is a whole-program property, so
neutralizing some but not all `GO TO`s naming one exit-only paragraph
would leave it exactly as hazardous as before; a computed or multi-target
`GO TO` merely *naming* the target (even one `_go_statement_target` can't
resolve to a site) disqualifies it too (`_go_statement_raw_targets`).

**An independent code review (same day, pre-Docker-verification) found
three more soundness holes beyond the span bug, all fixed before the PR
left draft:**
1. Nothing enforced the immediate-successor adjacency requirement above
   -- it was described in the design doc but not checked in code. A
   `PERFORM ... THRU <exit-paragraph>` range (a `.cut` test's own, or one
   written in-program) covering a real intermediate paragraph got a
   clean plan and a silently changed early-exit path: the original
   `GO TO` skips the intermediate paragraph, `EXIT PARAGRAPH` doesn't.
2. `EXIT SECTION` support (the original `_safe_section_entry_points`
   first-paragraph shape) was unsound two ways -- a cleanup paragraph
   after the exit-only paragraph inside the same section was silently
   skipped, and the splice applied even in `find_terminator_plans`' own
   unverified "shape 3" (a `.cut` `perform_target` naming the section's
   first paragraph directly). Both need suite-case context this
   whole-program function doesn't have; SECTION support is removed for
   now rather than patched further (`GotoExitPlan.exit_kind` is always
   `"PARAGRAPH"`).
3. A computed or multi-target `GO TO` naming the exit-only paragraph was
   invisible to the all-or-nothing check (`_go_statement_target` returns
   `None` for it), so it never disqualified that target even though it's
   a real GO TO edge into it -- `find_terminator_plans` could narrow
   `_go_to_targets` by a paragraph that wasn't actually fully
   neutralized. Fixed with a separate scan
   (`_go_statement_raw_targets`) that disqualifies any target named by a
   GO TO the per-site loop can't resolve.

The same review also caught a fourth `find_terminator_plans` call site
(`mutation/runner.py`, backing `lu mock mutate`) that was never wired
up to compute or pass `goto_exit_plans` -- fixed the same way as
`run`/`debug`/`export`.

**Span computation is the load-bearing detail, and the first
implementation got it wrong** (caught by actually running `lucille
mock export` on the textbook idiom, not by any check): a `GO TO` nested inside
an `IF`/`EVALUATE` branch -- the idiom's own motivating shape -- cannot
use `statement_span` (correct only for top-level statements; it has no
location data for block words like `END-IF`, so it silently extended the
replacement span past the `GO TO` and commented out the enclosing
`END-IF` too, turning `EXIT PARAGRAPH` unconditional and permanently
dead-coding whatever followed the `IF`). Fixed with `source_map.
nested_statement_span` -- `_nested_site_span`'s "stop before the next
scope-map boundary" rule, factored out to operate on a raw statement
with no `MockCategory`/own-terminator concept -- and a
`refusal._go_statements_with_nesting` walker (mirrors
`_plain_perform_statements`' `nested`/`in_boundary` tagging) so
`find_goto_exit_plans` knows which span function applies. `GotoExitPlan`
carries the precomputed, validated `span` (never `None` on a returned
plan); `splicer.orchestrator.splice_program`'s `goto_exit_plans` loop
uses it as-is via `comment_and_replace`, never re-deriving it. Regression-
pinned by `tests/unit/test_goto_exit.py::test_nested_goto_replacement_
does_not_swallow_the_enclosing_end_if`.

No `UT-EARLY-EXIT` flag is involved -- unlike terminator neutralization,
this never propagates through an intermediate `PERFORM` chain (no
`chain_performs`, no `build_chain_check`), since it always ends the SAME
paragraph the `GO TO` already lived in
(`injector.build_goto_exit_replacement`).

`refusal.find_terminator_plans` narrows its own `_go_to_targets` by every
fully-neutralized `GotoExitPlan` target before deriving
`_go_to_fallthrough_targets` from it -- so a terminator chain whose only
obstacle was this exact idiom (the exit-only paragraph falling through,
per `_falls_through`, into whatever follows it in source order) now
qualifies for flag-propagation neutralization too, where before it
refused `UNSUPPORTED_TERMINATOR_LAYOUT`.

Also closes, for this one shape, an adjacent gap the design doc names but
does not otherwise fix: lucille mock's reachability BFS always follows a
`GO TO` edge regardless of whether the `.cut` test declared a matching
`PERFORM ... THRU`, but the compiled driver's own `PERFORM {target}
[THRU {thru}]` has no cross-check against what the program's control flow
needs for correct runtime return semantics -- a `.cut` author who forgot
`THRU MAIN-EXIT` could get a suite that compiles clean and runs silently
wrong. Once the `GO TO` is spliced away, a plain `PERFORM` (no `THRU`)
behaves correctly on both paths, provided the exit-only paragraph is the
immediate next paragraph after the perform target in source order (the
one THRU-elision shape this feature claims; a THRU range covering real
intermediate paragraphs is not touched).

# Generated SQLCA (sqlca.py)

GnuCOBOL cannot process any EXEC SQL block at all, including declarative
ones in the DATA DIVISION, so `transform_data_division_exec` handles them
on the normalized lines, independently of the PROCEDURE DIVISION splicing
above but run **after** it in the CLI (see the ordering correction under
Overview — this file previously and incorrectly said "before"):

| DATA DIVISION construct | Transform |
|---|---|
| `EXEC SQL INCLUDE SQLCA END-EXEC` | replaced by the literal `SQLCA_FIELDS` group item (standard SQLCA layout: SQLCAID, SQLCABC, SQLCODE, SQLERRM/SQLERRML/SQLERRMC, SQLERRP, SQLERRD OCCURS 6, SQLWARN0-7, and the `SQLEXT` group of SQLWARN8/9/A and SQLSTATE -- 136 bytes, matching `SQLCABC`; before issue #271 SQLEXT was missing, so the group was 133 bytes and a reference to SQLWARN8 did not compile) |
| `EXEC SQL BEGIN/END DECLARE SECTION END-EXEC` | commented out; host variables between the markers are plain COBOL and stay |
| `EXEC SQL DECLARE ... TABLE ... END-EXEC` | commented out (declarative only, no runtime effect) |
| `EXEC SQL DECLARE <cursor> CURSOR FOR SELECT ... END-EXEC` | commented out (declarative only; the standard `PERFORM ... UNTIL SQLCODE = 100` fetch-loop idiom's OPEN/FETCH/CLOSE are separate PROCEDURE DIVISION EXEC SQL statements the boundary-mocking machinery already handles) |
| `EXEC SQL INCLUDE <member>` (anything else) | resolved via `--copybook-path` — a synthetic `COPY <member>.` snippet is expanded through lucille.cobol's public `expand_copybooks` (not `path_resolver` internals, which aren't in `lucille.cobol.preprocess`'s `__all__`) and the normalized result is spliced in and re-scanned in place, so an embedded `DECLARE ... TABLE` stanza (DCLGEN-style) gets commented out by the branch above with no new recursion; `_next_splice_end` shifts the active `include_splice_end` boundary by any line-count delta (e.g. `INCLUDE SQLCA` expanding inside a copybook) so the splice boundary stays aligned. No `--copybook-path`, or member not found → `UNRESOLVED_COPYBOOK` (same code plain unresolved `COPY` uses). A second live `EXEC SQL INCLUDE` found while re-scanning already-spliced content → `UNSUPPORTED_DATA_DIVISION_EXEC` (only one level of resolution supported) |
| anything unrecognized | `UNSUPPORTED_DATA_DIVISION_EXEC`, fail closed |

**EXEC SQL INCLUDE member resolution**: unlike SQLCA (a hardcoded field
list), a non-SQLCA `INCLUDE <member>` has no fixed content -- it must be
read from disk. Resolution deliberately goes through the *public*
`lucille.cobol.preprocess.expand_copybooks` on a synthetic one-line
`COPY <member>.` snippet, not `lucille.cobol.preprocess.path_resolver`'s
`find_copybook_file`/`CopybookSearchPath` -- those live outside
`lucille.cobol.preprocess`'s `__all__` and are not pinned by
`design/mock/interface-contract.md`. This also means INCLUDE resolves exactly the way
plain COPY does (same extensions, same case rules, same path-traversal
protection) for free, rather than risking a second resolution
implementation that quietly diverges from the first.

**Important invariant**: the generated SQLCA is spliced in **after
parsing** and is therefore not part of the parsed AST at all. This means
`reset.py`'s WORKING-STORAGE reset never touches it — SQLCODE/SQLSTATE
are expected to survive across test cases unless a mock body explicitly
sets them, which is why the scaffold generator's placeholder EXEC SQL mock
bodies always set SQLCODE explicitly in every case. A resolved `EXEC SQL
INCLUDE <member>` (non-SQLCA) shares this exact property for the same
reason: `expand_copybooks` runs on a synthetic `COPY <member>.` snippet at
splice time, not on `raw_source` before `parse_cobol`, so these fields are
equally invisible to `reset.py` and equally expected to be set fresh by a
mock body on every run — the `ROWS` sugar (`build_rows_block`, "Dispatch
and Trap Generation" above) does this automatically via its per-row
`MOVE`s.

**Literal-text and shared-line hardening (2026-07-07 fix, audit finding
2.6):** the block scanner previously keyed off the literal substring
`EXEC SQL` anywhere in a DATA DIVISION line and `END-EXEC` anywhere in a
line to close the block. A `VALUE "EXEC SQL ERROR"` string literal in a
data item's `VALUE` clause would start a bogus block scan; if a real EXEC
block followed before a real `END-EXEC` line, every intervening *live*
data item would be swallowed and commented out as if it were part of the
(fictitious) block. `_search_outside_literals` fixes this: it scans a
line for the first `EXEC SQL` / `END-EXEC` match that is NOT inside a
`'...'`/`"..."` string literal, using `_in_literal` (a simple quote-parity
scan across the line up to the candidate match's column — a doubled quote
inside a literal toggles closed-then-open again, which correctly leaves
the scan "inside"). Both the block-start search and the block-end search
now route through this helper.

Whole-line replacement/commenting is also now guarded against **sharing a
line with other content**: `_shared_line_problem` checks the text before
the matched `EXEC SQL` on the start line and the text after the matched
`END-EXEC` (and its optional trailing period) on the end line. Either one
being non-blank refuses `UNSUPPORTED_DATA_DIVISION_EXEC` naming the
offending content, instead of silently deleting a data item declared on
the same line as `EXEC SQL INCLUDE SQLCA END-EXEC.` or after it on the
`END-EXEC.` line. A full general fix (splitting a shared line into a kept
part and a transformed part) was judged riskier than refusing the
ambiguous layout — this mirrors the splicer's own top-level own-line
guard (finding 2.1) in spirit: detect the unsafe layout and fail closed
rather than guess.

# Statement Splicing Mechanics (_source_edits.py)

`comment_and_replace(lines, start_line, end_line, replacement)` is the
single low-level primitive both PROCEDURE DIVISION splices go through: it
comments out every non-blank line in `[start_line, end_line]` (1-indexed
inclusive) by prefixing `      *> `, then inserts `replacement` immediately
after the (now-commented) span, returning a new list. It does not touch
input `lines`. Comments-out-rather-than-deletes is deliberate: it keeps
line numbers of the commented region stable for anyone diffing generated
output against the original, and preserves the original text as a visible
audit trail in the compiled artifact.

# Driver Scaffold (driver.py)

`build_driver` generates the new PROCEDURE DIVISION entry point:
`UT-TESTSUITE-<name>` performs `UT-TESTCASE-001`, `002`, ... in order, then
displays a `__LUCILLE__ SUMMARY` line and `STOP RUN`. Because these
paragraphs are **prepended** before the program's own paragraphs and
COBOL's PROCEDURE DIVISION execution starts at the first paragraph after
the header, the program's original first paragraph never runs
automatically — it can only run via an explicit `PERFORM` from a test
case's `perform_target` (with optional `perform_thru`).

Each `UT-TESTCASE-NNN` paragraph: optionally performs the reset paragraph,
moves the case ID into `UT-CURRENT-CASE` (this is what every injected
EVALUATE dispatch block switches on), starts every tally this case's mocks
touch (0, or a BEFORE-ALL mock's saved `-START` count) and its VERIFY
baseline `-BASE` (see dsl.md's "ROWS cursor across hooks"), displays a `CASE NNN START` marker, runs any `setup_moves`,
performs the target paragraph, then checks `expectations` (the
directive's own relation from `ExpectDirective.operator` — `=` for plain
`TO BE`, plus `NOT =`/`>`/`<`/`>=`/`<=` and their negations from the
`[NOT] TO BE [GREATER|LESS THAN [OR EQUAL TO]]` phrases, compiled to the
operator's *negation* via `_EXPECT_FAIL_CONDITIONS` since the generated
IF guards the failure branch; `>=`/`<=` negate to plain `<`/`>` so every
emitted condition stays a simple COBOL-85 relational — keep the map in
sync with `model.EXPECT_OPERATORS`; a value with an unquoted `AND`/`OR`
tail, i.e. an abbreviated combined condition such as `TO BE GREATER THAN 0 AND < 10`
or `TO BE 7 OR 8`, instead compiles to `IF NOT (<name> <op> <value>)`,
because swapping the operator would negate only the first relation, issue
#265 -- or, for a negated operator (`NOT =`, `NOT >`, ...), to the
un-negated `IF (<name> <positive-op> <value>)`, because COBOL carries a
NOT onto every abbreviated relation in the tail, issue #339) and `verifications` (tally-based
`VERIFY ... WAS CALLED` conditions from `_verify_condition`: `ONCE` →
`NOT = 1`, `NEVER` → `NOT = 0`, `AT LEAST ONCE` → `< 1`, `N TIMES` →
`NOT = N`), incrementing `UT-FAIL-COUNT` and displaying a `CASE NNN
FAIL` line on any mismatch.

**Ordering VERIFYs (2026-11-14).** `TallyRegistry` collects the keys an
ordering VERIFY reads (`ordered`/`ordered_keys`); only those get two more
fields, `-FIRST` and `-LAST` (twins of `-TALLY`, same length budget), plus
the suite-wide counter `naming.ORDER_SEQUENCE` (`UT-CALL-ORDER`). Every
dispatch site counts a call through `registry.count_lines(category, key)`
(boundary sites, dynamic-CALL routes to a real program, flow mocks): for an
ordered key that is the tally `ADD` plus `ADD 1 TO UT-CALL-ORDER`, `MOVE`
it to `-LAST`, and to `-FIRST` while that is still 0; for any other key it
is just the `ADD`, so a suite without ordering VERIFYs splices byte for
byte as before. `_order_start_lines` zeroes the counter and both fields at
case start and after a BEFORE-EACH PERFORM (where count VERIFYs re-take
their baseline), for the case's mocked keys and its probe keys
(`driver._case_order_keys`; a probed PARAGRAPH / BRANCH side kept the
previous case's positions before the 2026-11-14 bug-hunt sweep). `_order_check_lines` fails when either side is 0 or
`NOT first(a) < first(b)` (BEFORE) / `NOT last(a) > last(b)` (AFTER), and
reports `got first|last <a> at call N, first|last <b> at call M (0 = never
called)` through `UT-ORDER-EDITED-1/2`. A `USE REAL CALL` program counts
its calls with the same `count_lines`, so `real_programs.shared_names`
makes the counter and every ordered key's `-FIRST`/`-LAST` EXTERNAL
alongside the tallies (without it the real program did not compile). The JSON report's VERIFY
attribution needs nothing new: the head still splits on ` WAS CALLED `.

**Paragraph probes (2026-11-14).** `TallyRegistry` also names the probe
keys (`flow_probes.probe_keys`), so a probe has a tally and baseline like
a mock. `splice_program(probe_plans=...)` inserts, after each probed
header line, `registry.count_lines(...)` as one sentence (its last line
gets the period), counting every entry and leaving the body untouched. The
driver zeroes a probe's tally at case start (`_case_tally_start_lines`)
and re-takes its baseline after a BEFORE-EACH PERFORM
(`_probe_baseline_lines`); the VERIFY guard accepts probe keys. A
`FlowProbePlan` carries `insert_after` and `sentence`: a branch probe's
count goes after the line before the arm's first statement, without a
period, as one more statement of the arm. When that statement shares its
line with the ELSE / WHEN / IF before it (`split_column`, 2026-12-16),
`insert_probes` records a split instead and `_apply_splits` (first step
of `apply_with_origins`, after `extend_loops`) replaces the line with
[code before the column, counting lines, the rest at its own column]; when
a site's splice already starts on that line, the split is applied to its
first replacement line (the `span_lead`), and several probes on one line
split it right to left. A flow-mocked paragraph keyed `X OF S`
(`qualify_shared_paragraphs`) re-emits its header as `X.`
(`flow_targets.bare_name`), keeping it in its own section.

FAIL lines include the actual value alongside the expectation, mirroring
the format the MVP plan and `report` tests always assumed: an EXPECT
mismatch displays `expected <name> <operator> <value>, got ` (the
operator echoed verbatim, so the pre-operator `=` shape is unchanged for
plain `TO BE`) followed by the data
item itself (shown in the field's own PIC formatting, e.g. `00090.00`),
and a VERIFY mismatch appends `, got <n>` where `<n>` is the tally moved
through the shared `UT-TALLY-EDITED` scratch field (`PIC Z(8)9`, declared
only when the suite has verifications) and trimmed via `FUNCTION TRIM` so
the count prints as `3` rather than `000000003`.

`_display_text` doubles embedded `"` characters before embedding a value
in a generated `DISPLAY "..."` literal — without it, an EXPECT/VERIFY
value containing a quote (e.g. an expected string `OK"`) would split the
literal and cobc would read the remainder as undefined identifiers.

**Long names in DISPLAY markers (2026-11-05 bug hunt).** The TESTSUITE and
CASE START markers, the TRUE/FALSE and value FAIL lines and the VERIFY FAIL
line embed user text (a suite or case name, an expected value, a MOCK SQL
key) that has no length limit. They go through `_display_lines`, which writes
one quoted operand per `_LITERAL_CHUNK` characters once the text passes
`_LONG_LITERAL`, so the DISPLAY output is unchanged but no line passes 512
bytes; a TESTCASE name of ~450 characters used to fail the compile.

**Long literals (2026-10-16, found while fixing #188).** cobc compiles the
spliced copy `-free`, where a source line over 512 bytes is truncated. A
recorded golden can be far longer (DEPTMQC's 336-byte MQMD is a 675-character
`X"..."`), and one `IF MQMD NOT = X"..."` line was cut in half. A single
alphanumeric or hexadecimal literal over `_LONG_LITERAL` (120) characters,
in an EXPECT or a setup MOVE, is now emitted as `&`-concatenated pieces of
`_LITERAL_CHUNK` (60) characters, one per line (`_literal_pieces`: a hex
piece keeps whole bytes, and a quoted piece never splits a doubled quote).
Concatenated literals are one literal to cobc (verified with
`-free -std=mvs` on 3.1.2). The FAIL `DISPLAY` spells the expected value out
as several quoted operands (`_display_operands`), so the stdout text is
unchanged. Shorter values are emitted exactly as before.

The same split now covers every other place a `.cut` value lands on a
driver line (issue #322): hook `MOVE` steps (`_step_lines`), `ROWS` /
`TERMINAL` values and every other row / exhausted MOVE (`build_rows_block`),
and mock body lines -- boundary and flow-mock alike -- that are a
`MOVE <one long literal> TO <target>` (`driver.split_long_move`: the value
is whatever precedes the last ` TO ` and must be one whole literal, so a
` TO ` inside a literal never splits it). A body line that still exceeds
512 bytes once spliced at its 19-column indent is refused
`MOCK_LINE_TOO_LONG` (`refusal.check_mock_body_line_length`, run in
`engine.checks` step 8) instead of reaching cobc as a silent truncation.

**`suite.name` escaping (2026-07-07 fix, audit finding 2.8):** the
`__LUCILLE__ TESTSUITE: <name>` `DISPLAY` line interpolated `suite.name`
directly while `case.name` already went through `_display_text` — a
latent trap on the public `build_driver` API (not reachable via
`parse_cut` today, since the `.cut` grammar doesn't let a `TESTSUITE`
title contain an embedded quote, but real for any other caller). Fixed by
routing `suite.name` through `_display_text` too, matching `case.name`'s
existing treatment.

A `verifications` entry whose `(category, key)` isn't in the test case's
own declared mock set raises `ValueError` at codegen time — this is a
defensive check; the refusal gate is expected to have already refused
`VERIFY_WITHOUT_MOCK` before codegen is reached.

## Per-case state, implicit moves and DIB synthesis (2026-10-05 bug hunt)

- **RETURN-CODE (#140).** `build_driver` emits `MOVE 0 TO RETURN-CODE`
  at the start of every case and before the final `STOP RUN`: pass/fail
  travels in the markers, not the exit status.
- **Reset coverage (#147).** `reset.reset_move_lines` now covers FILE
  SECTION (the first record of each FD -- the others share its storage),
  WORKING-STORAGE and LOCAL-STORAGE.
- **SQLCA (#148).** `sqlca.sqlca_reset_lines` adds `INITIALIZE SQLCA` plus
  the SQLCAID/SQLCABC eye-catchers to the reset when lu mock generated
  the SQLCA, so one case's SQLCODE no longer leaks into the next.
- **READ ... INTO / WRITE ... FROM (#149).** `analysis/io_copy.py`: the
  dispatch block moves the FROM item to the record before the body, and
  the record to the INTO item after each `ROWS` row or after the body --
  skipped when the mock body or rows already name the INTO item or
  anything under it (how bodies written earlier set it). `MockSurface.
  data_layout` carries the FD-record and subtree map it needs.
- **DLIDIB (#145).** `analysis/cics_eib.py` also detects references to
  `DIBSTAT` and the other DIB fields in an `EXEC DLI` program that does not
  declare them; `splicer/cics_eib.py` then emits an `01 DLIDIB` layout
  (reset with `INITIALIZE DLIDIB`).

## Behaviour instrumentation — `run --record-baseline` / `--baseline` (2026-11-01)

`splicer/behaviour.py`. With `behaviour=True` (`splice_program`,
`build_site_dispatch`, `instrument_real_program`, `build_driver`), every
mocked branch of a dispatch prints `EVENT: <site.label> <directive.key>`
(`event_lines` wraps markers over 120 chars across 80-char `DISPLAY` operands
so lines stay under `cobc -free`'s 512-byte limit)
after the FROM copy and before the body, then one `DATA` marker per value
the statement sends (`payload_names`): CALL USING arguments (non-data
arguments print `DATA: -`), the WRITE/REWRITE/RELEASE record, EXEC SQL host
variables outside INTO lists (`sql_host_variables`, `GROUP.FIELD` ->
`FIELD OF GROUP`), EXEC CICS FROM/COMMAREA items. A USE REAL CALL branch
prints nothing. Each value is dumped as
`MOVE LENGTH OF x TO UT-BT-LEN` + `CALL "UTHEXDMP" USING x UT-BT-LEN`;
`hexdump_program()` is the free-form helper compiled into the binary (as an
extra source, like a real program), and every instrumented program declares
`UT-BT-LEN` (`LENGTH_DECLARATION`; local, not EXTERNAL). `build_driver`
prints `RC <id>: ` RETURN-CODE before each case's END marker.

Version 2 (2026-11-02): `splice_program` computes `cursor_host_variables(lines)`
(each `EXEC SQL DECLARE c CURSOR` -> its host variables) and passes it to
`build_site_dispatch(cursor_hosts=...)`; `site_lines` follows an `OPEN c`
event with an `EVENT: SQL CURSOR <c>` event dumping them. `build_driver`
takes `returned=` (`returned_items(ast)`: the default entry's PROCEDURE
DIVISION USING items, plus DFHCOMMAREA when LINKAGE declares it; `_cmd_run`
passes it in baseline mode) and prints `EVENT: RETURNED LINKAGE` with one
dump per item before the RC line. `V2_EVENT_PREFIXES` names both events for
the version-1 comparison in `report/baseline.py`.

Version 3 (2026-11-02, issue #400): `site_lines` follows an EXEC CICS event
with `cics_target_lines`: an `EVENT: CICS RIDFLD` dumping the RIDFLD
data-name (a literal key records nothing), then one `CICS RESOURCE <option>`
event per FILE / DATASET / PROGRAM / QUEUE / TRANSID / MAP / MAPSET operand,
in text order: a quoted literal is part of the label (`CICS RESOURCE DATASET
CUSTFILE`), a data-name is dumped. So a change of key or of target file
compares `differs`. `V3_EVENT_PREFIXES` names these events for the version-1
and version-2 comparisons. A batch keyed READ's RECORD KEY is still not
recorded.

## `record_targets` — `lu mock run --record-expectations` (2026-08-04)

`build_driver` takes an optional fourth parameter,
`record_targets: dict[int, list[str]] | None` (case index -> data-names),
defaulting to `None`/`{}` so ordinary `run` (the flag not passed) is
byte-for-byte unaffected — the same "opt-in, zero-cost when absent"
property `--trace`'s `MOCK:` markers already have. `_build_testcase_paragraph`
emits one additional line per name in that case's list, right after the
`EXPECT`/`VERIFY` checks and before the `CASE ... END` marker (the exact
point a real `EXPECT` for that field would run):

```cobol
DISPLAY "__LUCILLE__ RECORD 001 WS-NET-TOTAL: " WS-NET-TOTAL
```

This deliberately reuses the FAIL line's own proven-safe shape — a string
literal immediately followed by a bare identifier, letting GnuCOBOL's own
`DISPLAY` render the field in its native `PICTURE` formatting — rather
than inventing a new codegen primitive. Unlike the `--trace` `MOCK:`
marker (which has no case id in scope at its splice site and is therefore
attributed positionally, by `report.results.parse_stdout`, to "whichever
case's START printed most recently"), the `RECORD` marker carries a real
case id (`case_id` is already in scope inside `_build_testcase_paragraph`)
and is attributed by id, the same way `CASE ... FAIL`/`CASE ... END` are.

`lucille.mock.dsl.stub_expectations.scan_stub_expectations` is what
builds the `record_targets` dict the CLI passes in — see
[analysis](analysis.md) — and `lucille.mock.report.record_rewrite` is what
turns the recorded `__LUCILLE__ RECORD` lines back into a rewritten
`.cut` file after the run — see [report](report.md). Full design:
the 2026-08-04 record-expectations design note (removed).

# See Also

- [dsl](dsl.md) — `MockTestSuite`/`MockTestCase`/`MockDirective` model and
  `.cut` parsing that the splicer consumes.
- [analysis](analysis.md) — `mock_surface` boundary-site detection and the
  refusal gate that must run before `orchestrator.splice_program`.
- [runtime](runtime.md) — compiling and executing the spliced output
  through GnuCOBOL, and parsing the `__LUCILLE__` DISPLAY markers back
  into results.
- [report](report.md) — the `RECORD` marker in `parse_stdout`'s protocol
  table, and `record_rewrite.py`'s post-run `.cut` rewrite.

## Merged case branches

`build_site_dispatch` ends with `merge_identical_branches`: case branches of
one site whose statements are identical become one branch named by stacked
`WHEN`s, and a run of three or more consecutive case ids by one `WHEN "a"
THRU "b"` (`_case_selectors`; `SUITE` stays on its own). The range is an
alphanumeric compare on `UT-CURRENT-CASE PIC X(9)`, and ids are only
padded to three digits, so past case 999 `"1000"` sorts between `"100"` and
`"101"`: a run is cut wherever another case id of the dispatch (every case
has a branch in every dispatch) sorts between two of its neighbours (#411;
before, case 1000 silently ran the mocks of the `"001" THRU "999"` branch).
A generated suite mocks most sites alike in every case: HUGE01's 300
WRITE sites x 305 cases spliced 490k lines before, which gcc could not
compile.

`UT-PASSED-ARG-<n>` in a mock body (`passed_argument_names`) becomes the
quoted name of the site's n-th USING argument, so one MOCK answering several
CALL sites can tell them apart (the generator's DL/I row dispatch uses
`UT-PASSED-ARG-2 = "DB-PCB"`). `UT-CALLING-PARAGRAPH` likewise becomes the
quoted name of the site's paragraph. `UT-SITE-TALLY` becomes the site's own
call counter `UT-SITE-<line>-TALLY` (`TallyRegistry.site_tally`): a site
whose answering body uses it first runs `site_tally_lines` (restart the
count when `UT-SITE-<line>-CASE` names another case, then add 1), and the
driver declares every counter the injection asked for
(`TallyRegistry.site_tallies`), since it is built after the splice. Unlike
the key's tally it does not count the key's other sites.

## Real files: the organizations (2026-11-26)

`REAL_ORGANIZATIONS` (SEQUENTIAL, LINE SEQUENTIAL, LINE-SEQUENTIAL and
RECORD SEQUENTIAL: the files a test can read from and write to as plain
records) moved from `splicer/real_files.py` to `lucille.mock.model`, so
`analysis/dependencies.py` can read it without importing the splicer
(`analysis` sits below `splicer`). `real_files.py` no longer refers to it;
its readers are `model.py`, `analysis/dependencies.py` (which decides what
`generate --real-file` accepts), `dsl/real_file_suite.py` and
`engine/checks.py`. `KEYED_ORGANIZATIONS` and `SELF_BUILT_ORGANIZATIONS`
stay in `real_files.py`.

## Field-level semantic diffs (2026-12-03)

`FileLayout` (`splicer/real_files.py`) carries an optional `specs: tuple[Any, ...]`
of byte-complete `FieldSpec`s attached by `engine/checks.py._file_layout` (for
single-view FDs) and `jobstream/runner.py` (`StepFile.specs` / `JobRun.field_specs`;
a step that is rolled back gets its `field_specs` back with the bytes
(`_CatalogSnapshot`), and records IDCAMS stores (`_StepCatalog.store`) drop them, so
they are compared by bytes).
When a record differs in `compare_file`, `splicer/semantic_diff.py`
(`format_record_diff`; a field whose name marks it as personal data,
`lucille.cobol.api.classify_fields`, is named and said to differ without its values
unless `LUCILLE_MOCK_SHOW_PII=1`) decodes up to `MAX_SHOWN_FIELDS` (3) differing fields via
`lucille.cobol.api.decode_field` (reporting field name, `PIC`, non-`DISPLAY` usage
such as `COMP-3`/`COMP`, 1-based byte span, and decoded expected vs. actual values,
adding the bytes of both slices when they decode to the same value, such as a
trailing NUL against a space,
padding trimmed `LINE SEQUENTIAL` records and falling back to hex on decode errors
or to raw byte previews when no layout matches).

Both callers take the specs from `real_files.diff_specs(index, file, length)`: the
record's fields only when the FD has one 01 record with one view at fixed offsets
(no `REDEFINES` overlay, no `OCCURS ... DEPENDING ON`) that fills the record length;
otherwise empty, and the difference is shown as bytes. A job step's file is planned
on its largest record (`plan_real_files`), which is not used for naming fields.
`JobRun.field_specs[dataset]` is dropped whenever the dataset is written
(`_write_output`), recreated or deleted, and set again by a COBOL step after its
write: a SORT with `OUTREC` over a COBOL step's output leaves no layout behind.
A COBOL step that appends (DISP=MOD, or OPEN EXTEND / I-O on a dataset holding
records) sets its layout only when the records already there had the same one
(`JobRun._earlier_layout`).

## Broker dispatch codegen (2026-12-03)

`splicer/broker_splice.py` emits fixed-format `UT-BROKER-` WORKING-STORAGE fields
(`broker_working_storage_lines`) and PROCEDURE DIVISION request/response blocks
(`broker_dispatch_lines`) speaking `runtime/broker.py`'s `__LUCILLE_REQ__` /
`__LUCILLE_RES__` line protocol. `hybrid_broker_sites` partitions boundary sites
into `(static_mocked, brokered)` so explicit static `.cut` `MOCK` directives
always take precedence over live broker dispatch.

Fields travel by name, not position: a request field is `NAME=value`, a numeric
one `NAME#N=value` (`NUMERIC_MARK`; `io_copy.DataLayout.numeric` says which host
variables hold numbers, sent through `UT-BROKER-NUM`), and the response is read
back by name with `UNSTRING ... TALLYING`, so a missing or reordered field
cannot land in the wrong host variable. Values and the key are percent-encoded
both ways (`% | = CR LF`), the key literal is emitted in 60-character chunks,
and `__CASE` carries the case number. A response that is missing, out of
sequence or `ERR` sets `no_answer_status` instead of leaving the old value.

When `directive.real_sql` is set (`USE REAL SQL`), `splicer/injector.py`
(`_real_sql_lines`) translates the site via `runtime/db2_sqlite.translate_db2_sql`
and emits `broker_dispatch_lines("SQL", ...)` passing host inputs and unpacking
`SQLCODE` plus host outputs and null indicators; `engine/checks.extra_working_storage`
includes `broker_working_storage_lines()` whenever `StaticCheckResult.uses_broker`
is True.

`_real_sql_lines` sends the statement as written (`real_sql_text`), the host
variables of a cursor's DECLARE on its OPEN (`_SiteDispatch.real_cursors`,
collected by `orchestrator._Splice` when a directive is `real_sql`), and reads
`SQLSTATE` and `SQLERRD(3)` back beside `SQLCODE`; no answer is `-901`.
`engine/real_sql.RealSqlCaseRouter` keeps one database per case (`__CASE`), and
`engine/run_suite.py` (`_real_sql_broker`) hands it to the run: before this the
emitted requests had no handler in `lu mock run`. `mutate`, `debug` and `export`
still pass none, so a real-SQL site answers `-901` there.

## `count_targets` -- recorded call counts (2026-12-04)

`build_driver(count_targets=...)` (case index -> (category, key) list, from
`BuildOptions.count_targets`): after a case's VERIFY checks and RECORD
markers, `_count_record_lines` prints one
`__LUCILLE__ COUNT <id> <n>: <tally - baseline>` per entry, n being the
entry's position. `UT-TALLY-EDITED` is declared when there are count
targets too. See [report](report.md) for the reader.

## CICS session wire (`splicer/cics_wire.py`, 2026-12-05)

For a case with `real_cics` (set by `lu mock screens`, never by a `.cut`),
`_SiteDispatch._real_cics_lines` replaces each EXEC CICS site whose directive
has `real_cics` by `real_cics_site_lines`: `parse_cics_command` reads the verb
and options from the statement's own source (the parsed statement has lost
the quotes that tell a literal from a data name), then the lines PUT each
operand the command reads (`FUNCTION HEX-OF`, or a number for LENGTH-like
options and numeric items), send the command (`UT-CICS-CMD`, built with
STRING in 50-character pieces), move the RESP to EIBRESP and the RESP /
RESP2 items, and GET each operand the command writes (`_WRITTEN`; FORMATTIME
writes everything but ABSTIME, DATESEP and TIMESEP). A RIDFLD always travels
as bytes, so a numeric key keeps its leading zeros; an operand is a number
only when the whole of it is a numeric literal (`1-RECORD` is a data name);
the operands of HANDLE / IGNORE / PUSH / POP are paragraph labels and only
their names travel (`HEX-OF` a paragraph crashed cobc); UT-CICS-PUT tells the
session when an operand is over 32,767 bytes before sending it cut; a FROM
sends at most its FLENGTH / LENGTH and a COMMAREA at most its LENGTH
(`_area_length`). A SEND MAP / RECEIVE MAP
with a literal MAP and no FROM / INTO gets the implied `<map>O` / `<map>I`
area when the program declares it. `support_paragraphs(eib, commarea)` adds
UT-CICS-EXEC, -PUT, -PUT-PIECE, -PUTN, -GET, -GET-PIECE, -GETN and
`UT-CICS-TASK-START`, which the case PERFORMs before the program
(`driver._task_start_lines`) to set the EIB and DFHCOMMAREA from the session
(and, since 2026-12-06, GETN `LINKED` into `UT-CICS-LINKED`), and
`UT-CICS-RETURN-AREA`, which every RETURN site PERFORMs first: at a LINKed
level it PUTs the program's COMMAREA item as `LINKAREA` (`LINK_AREA`), no
longer than the COMMAREA it was given (`UT-CICS-CALEN`, GETN `EIBCALEN` at
task start, EIB or not), its
caller's storage under CICS (`CONTINUE` when the program declares none);
`working_storage_lines` adds the scratch fields (operands up to 32,767 bytes).
`build_driver(cics_session=(has EIB, COMMAREA name))` carries the paragraphs
(`engine.build._cics_session`). The session's side is `runtime/cics_wire.py`
(see `runtime.md`). An explicit `MOCK CICS` still wins over the synthesized
directive (`refusal._gates.matching_directives`).

## DL/I session wire (`splicer/dli_wire.py`, 2026-12-07)

For `lu mock screens` on an IMS scenario, `engine.real_cics` adds a
`real_cics` CALL directive for every reachable `CALL 'CBLTDLI'`,
`'CEETDLI'`, `'CEE3ABD'` and `'ILBOABN0'` (`SESSION_CALLS`), and
`injector._real_cics_lines` routes those CALL sites to `_real_dli_lines`,
which calls `real_dli_site_lines(interface, arguments, line, numeric=)`:
each data argument is PUT (`A1`..), a numeric item is PUTN, a literal is
sent as text in the command; the `DLI` command names each argument's data
name (`A{i}@=`); after `UT-CICS-EXEC`, response 99 is `STOP RUN`; every
BY REFERENCE argument after the first is read back with GET. The session
side is `runtime/ims_wire.ImsTask`.
Only the first argument (parmcount) and an abend call's arguments travel
as numbers; a numeric I/O area goes as bytes and is read back. An unquoted
numeric literal operand is sent as a literal, and `X'..'` literals as the
bytes they stand for. The CALL directives are added only when the case has
`real_ims` (`run_static_checks(real_ims=)`, `ProgramBuilder.ims`), so a CICS
scenario still refuses an unhandled CALL 'CBLTDLI' before it runs; an IMS
case gets no EXEC CICS directive, so an EXEC CICS in an IMS program is
refused (UNMOCKED_CICS) before it runs.

## VARCHAR host variables in the broker dispatch (2026-12-07)

`broker_dispatch_lines(..., varchars=)` (the injector passes
`self.layout.varchars`): for each VARCHAR group `_send_varchar_lines` sends
`TEXT(1:FUNCTION MIN(LEN, FUNCTION LENGTH(TEXT)))` and `_receive_varchar_lines`
moves the returned length (`NAME#L`, `VARCHAR_LENGTH_MARK`) and text into
the two level-49 items, the length cut to `FUNCTION LENGTH(TEXT)` as the
text was (inside the length's receive, so no row or a null leaves the length
as it was; `_receive_field_lines(then=)`); `VARCHAR_FIELD` (`__VARCHAR`) lists them for the
handler. `DataLayout.varchars` is keyed by the path from the 01 (`REC.V`):
`_varchar` takes a host variable's qualifiers as groups it must sit in, so
`:B.V` is never the VARCHAR `A.V` (and a name two VARCHARs share with no
qualifier to tell them apart is none). A request that sends a VARCHAR ends
with a `|` (an empty segment the handler skips), so the request's `TRIM
TRAILING` keeps the last VARCHAR's trailing blanks.

## Shapes and SQLWARN

`broker_splice` sends `__SHAPES` (`NAME:N:3:0,NAME2:X:5`) with each SQL call,
and the injector adds each SQL warning flag the program has (SQLWARN0,
SQLWARN1; an SQLCA has both) to the named outputs, and clears them (MOVE
SPACE) before a mocked SQL answer, so a real answer's warning does not
carry over. `splicer/cics_wire` passes NUMREC as
a numeric option written back by DELETE.

`broker_splice._shapes_text` sends a qualified host variable (`A.V`) under its qualified name when the layout has its shape, else the bare name's.

2026-12-09 (bug hunt 1209): a CICS site carries its ignored codes and HANDLE AID labels to the wire (`cics_wire._command_text`, `_aid_go_lines`, `INTOLEN` for GET CONTAINER); a non-OPTIONAL real file with no FROM starts as an empty file (`real_files.EMPTY_FIXTURE`), so OPEN EXTEND works.

CodeRabbit on PR 140 (2026-12-09): `real_cics_site_lines` sends a key cancelled under ANYKEY as `-KEY` in AIDS and writes no WHEN for it.

## Variable-length (VB) real files (2026-12-09)

GnuCOBOL keeps a `RECORD VARYING` sequential file with a 4-byte header per
record (COB_VARSEQ_FORMAT 0: 2-byte big-endian data length, two NULs).
`real_files.to_gnucobol_variable` writes a FROM file in that form (the run
command's `_stage_fixture`); the input may be RDW records (each length
counting its 4-byte RDW, as a VB dataset is transferred), one record per
line, or fixed records of the longest length (`variable_records`). A
snapshot is turned into RDW records (`from_gnucobol_variable`) before SAVE
FILE writes it or EXPECT FILE compares it record by record, the golden file
read the same three ways.

## EXEC CICS SET (2026-12-09)

`cics_wire._set_lines`: `SET(ptr)` on READ / READNEXT / READPREV / READQ /
RECEIVE / GET gets the data the session returns (as INTO) in storage
`ALLOCATE`d for it, through the BASED `UT-CICS-SETAREA`, and the pointer
set to it; with SET the LENGTH / FLENGTH is an output only. `SET(ADDRESS OF
item)` of a LINKAGE item the test folds into WORKING-STORAGE (it has
storage and cannot be re-addressed) gets the data moved into the item.
`analysis.linkage.rebindable_sites(cics_sets=True)` (when EXEC CICS runs
against the session) counts a pointer an EXEC CICS `SET(...)` fills, and
tested against NULL, as the program's own, so `SET ADDRESS OF item TO ptr`
keeps its meaning. RESP2 comes from the session (`_response_lines`).

CodeRabbit on PR 142 (2026-12-09): `broker_dispatch_lines(untrimmed=...)` sends the named text fields with their trailing blanks (LIKE patterns, from the statement or the cursor's DECLARE: `real_cursor_likes`). `variable_records` splits by line only when every line fits the longest record (a longer line means the LF bytes are data).

CodeRabbit round 3 on PR 142 (2026-12-10): Every STRING building a broker request notes ON OVERFLOW; an overflowing request stops the run (RC 16, message on SYSERR) instead of reaching the broker without its later inputs.

2026-12-10 (bug hunt 1210): `splicer/cics_wire.py` preserves spaces and unescapes doubled COBOL quotes inside quoted operand literals and accepts qualified names in `SET(ADDRESS OF ...)`; `splicer/sqlca.py` strips inline `*>` comments when inspecting DATA DIVISION `EXEC SQL` blocks and trailing content after `END-EXEC`; `splicer/captures.py` checks for existing program declarations before shared-layout capture synthesis; `splicer/driver.py` resolves qualified level-88 recording targets via `qualified_member` (against `pictures.condition_names`, which emits dotted qualified names when a non-88 shares the leaf name); `splicer/headers.py` avoids `PROGRAM-ID-*` prefix collisions and handles a standalone `.` after `PROGRAM-ID`; `splicer/insertion.py` skips fixed-format comment lines in `mark_recursive` and scans past arbitrary blank/comment lines after `PROGRAM-ID.`; `splicer/real_files.py` consumes optional `EXTERNAL`/`DYNAMIC`/`DISK`/`PRINTER`/`KEYBOARD`/`DISPLAY` qualifiers in `rewrite_assigns` without consuming following SELECT clause keywords as targets, and ignores inline `*>` comments on section headers in `insert_indexed_declarations`.

2026-12-13 (bug hunt 1213): `REQID` is a numeric option of the CICS wire (`NUMERIC_OPTIONS`), so a browse's REQID reaches the runtime.

CodeRabbit on PR 154 (2026-12-13): LINK `COMMAREA LENGTH(n)` writes back with a reference modification `target(1:UT-CICS-LEN)` when the target has none of its own, so bytes past n keep the caller's values.

CodeRabbit round 3 on PR 154 (2026-12-13): the LINK COMMAREA copy-back into a reference-modified or subscripted item (`COMMAREA(WS-AREA(2:8)) LENGTH(3)`) is a `STRING ... DELIMITED BY SIZE INTO` the item, which fills only the bytes that came back and leaves the rest as it was at any size (an item over 32,767 bytes too); a plain item still takes `(1:UT-CICS-LEN)`.

2026-12-14 (CardDemo exercise): `splicer/insertion.py::mark_recursive` rewrites `PROGRAM-ID ... INITIAL` to `RECURSIVE` for call-frame drivers (GnuCOBOL aborts with `attempt to CANCEL active program` when an `IS INITIAL` program returns from `CALL "LUCILLE-RUN-CASE"`, and `UT-RESET-WORKING-STORAGE` already resets state per case); `comment_out_redundant_periods` turns redundant standalone `.` lines in `PROCEDURE DIVISION` into `*>` comments in place so GnuCOBOL 3.2's `ignoring redundant .` warning does not shift subsequent `-ftraceall` line numbers.

2026-12-14 (PR 162 review): `mark_recursive` matches `RECURSIVE`/`INITIAL` only as whole COBOL words (a hyphen is part of a word), and outside quoted literals (`_blank_literals`), so `MY-INITIAL`, `INITIAL-LOAD` or `"INITIAL"` is not renamed and still gets `IS RECURSIVE`; its `*>` comment search also skips quoted literals (`_split_comment`), so `PROGRAM-ID. "A*>B" IS INITIAL.` still has its clause found; `comment_out_redundant_periods` finds the `*>` comment outside literals (`sqlca._comment_start`), so `DISPLAY "A.*>B"` does not make the next `.` look redundant.

2026-12-14 (PR 162 review, round 2): `comment_out_redundant_periods` skips a `REPLACE`/`COPY` directive (one line or several) without touching its sentence tracking: the directive's period ends the directive, so the `.` after it may be the only sentence end and is kept.

2026-12-14 (CodeRabbit): while a `REPLACE` rule is in effect (`_replacing_after`: a REPLACE turns it on, `REPLACE OFF` / `LAST OFF` ends it, COPY leaves it) every standalone `.` is kept: the rule's pseudo-text may take the period that ended the sentence before, so the raw text cannot say the `.` is redundant.

## Boilerplate fidelity fixes (2026-12-19)

* **`01 FILLER` / ambiguous-group `OCCURS` reset & `BEFORE-ALL` snapshot** (`splicer/reset.py`, `splicer/driver.py`, `splicer/snapshot.py`): `_nested_occurs_items` finds bounded named `OCCURS` tables directly under transparent `01 FILLER` or ambiguous top-level groups and `_table_loop_reset` emits a `PERFORM VARYING UT-RST-IDX` loop resetting every occurrence, bracketing `OCCURS ... DEPENDING ON` loops with ODO max/restore via `_odo_bracket_for_clauses` (`driver._reset_index_ws` declares `01 UT-RST-IDX PIC 9(9) VALUE 0.` when referenced; `needs_reset_index` and `driver.suite_paragraph_name` feed `engine/checks.py` collision detection); unresettable nested tables (`FILLER OCCURS`, unbounded, unresolvable ODO, `USAGE INDEX`) are surfaced by `_unreset_nested_tables` in `unreset_items`. `plan_snapshot` fails closed (`UNSAVABLE_BEFORE_ALL_STATE`) when a `01 FILLER` or ambiguous group holds an `OCCURS` table rather than silently dropping it.
* **Wider top-level `REDEFINES` reset & snapshot** (`splicer/reset.py`, `splicer/snapshot.py`): `_wider_redefines_by_base` identifies strictly wider top-level `REDEFINES` views (`len(B) > len(A)`) so both `reset_lines_for_items` and `_state_items` process the wider view before the base item, clearing/saving tail bytes while letting the base item's `VALUE`s win.
* **`READ ... INTO` EOF without `FILE STATUS`** (`splicer/injector.py`): in `_SiteDispatch._answer_lines`, when `status_field is None` and `lifted_clauses` is non-empty for a hand-coded mock (`directive.rows is None`), `into_move` is guarded by `OUTCOME_FIELD` (`UT-MOCK-STATUS`) so a hand-coded EOF (`MOVE "10" TO UT-MOCK-STATUS`) does not overwrite the `INTO` target.
* **`SQLCA` binary fields** (`splicer/sqlca.py`): `SQLCABC`, `SQLCODE`, `SQLERRML`, and `SQLERRD` in `SQLCA_FIELDS` use IBM-standard big-endian `COMP` rather than native-endian `COMP-5`.
* **`PROGRAM-ID ... IS INITIAL` detection** (`splicer/insertion.py`): `has_initial_clause(lines)` detects whether `mark_recursive` will replace an `IS INITIAL` clause so `engine/checks.py` can warn.

