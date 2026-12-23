---
type: Module
title: Splicer Real Files and Wire Protocols
description: Real file staging, variable-length (VB) and indexed files, foreign SELECT key rewrites, field-level semantic diffs, shared wire helpers, broker SQL dispatch, and CICS/DL-I session wire codegen.
tags: [splicer, real-files, file-keys, semantic-diff, broker, cics-wire, dli-wire]
timestamp: 2026-12-19T00:00:00Z
---

# Splicer Real Files and Wire Protocols

Real-I/O and live-session codegen in `src/lucille/mock/splicer/`: `real_files.py`, `file_keys.py`, `semantic_diff.py`, `_wire_common.py`, `broker_splice.py`, `cics_wire.py`, and `dli_wire.py`.

## Contents

- [Real files and VB/indexed staging](#real-files-and-vbindexed-staging)
- [Foreign SELECT record keys](#foreign-select-record-keys)
- [Field-level semantic diffs](#field-level-semantic-diffs)
- [Shared wire helpers](#shared-wire-helpers)
- [Broker dispatch and USE REAL SQL](#broker-dispatch-and-use-real-sql)
- [CICS session wire and EXEC CICS SET](#cics-session-wire-and-exec-cics-set)
- [DL/I session wire](#dli-session-wire)
- [See also](#see-also)

## Real files and VB/indexed staging

`splicer/real_files.py` wires real disk files into compiled test binaries:

- **Organizations**: `REAL_ORGANIZATIONS` (`SEQUENTIAL`, `LINE SEQUENTIAL`, `LINE-SEQUENTIAL`, `RECORD SEQUENTIAL`) lives in `lucille.mock.model` (so `analysis/dependencies.py`, `dsl/real_file_suite.py`, and `engine/checks.py` read it without importing `splicer`); `KEYED_ORGANIZATIONS` and `SELF_BUILT_ORGANIZATIONS` remain in `real_files.py`.
- **`rewrite_assigns`**: redirects `ASSIGN TO` targets to sandbox paths (`sandbox_name`). Consumes optional `EXTERNAL`/`DYNAMIC`/`DISK`/`PRINTER`/`KEYBOARD`/`DISPLAY` qualifiers without eating subsequent `SELECT` clause keywords. `_code_area` preserves normalized free-form lines completely (including 73–80-char lines with period-terminated targets at col 73), while trimming cols 73–80 ID tags and blanking cols 1–6 sequence digits on 80-col fixed-format NIST cards, and stripping inline `*>` comments via `lucille.mock._lines.strip_inline_comment`.
- **Case staging (`insert_case_staging`)**: injects per-case fixture loading and output snapshotting (`snapshot_name`), matching both unframed and token-framed `CASE <id> END` markers via `_CASE_END_RE`. A non-`OPTIONAL` real file with no `FROM` fixture starts from `real_files.EMPTY_FIXTURE` so `OPEN EXTEND` succeeds.
- **Indexed files**: `indexed_layout`, `insert_indexed_declarations` (ignoring inline `*>` comments on section headers), `_load_lines`, and `_unload_lines` stage and snapshot keyed files inside the binary.
- **Variable-length (VB) sequential files**: GnuCOBOL stores `RECORD VARYING` sequential files with a 4-byte header per record (`COB_VARSEQ_FORMAT 0`: 2-byte big-endian data length + two NULs). `to_gnucobol_variable` converts `FROM` fixtures (`variable_records` accepts 4-byte RDW records where length includes the RDW, newline-delimited lines *only* when every line fits the max record length so embedded LF bytes are not mis-split, or fixed-width chunks). `from_gnucobol_variable` converts snapshots back to RDW records before `SAVE FILE` or record-by-record `EXPECT FILE` comparison (golden files are read the same three ways).

## Foreign SELECT record keys

`splicer/file_keys.py` (`rewrite_foreign_record_keys(lines, surface)`) handles programs whose `SELECT F ... RECORD KEY IS K` names a key declared outside `F`'s own FD (e.g. a `WORKING-STORAGE` copybook used with `READ ... INTO`/`WRITE ... FROM`), which GnuCOBOL rejects at compile time:

- Because every reachable file operation on a mocked file is replaced, the `SELECT` only needs to compile: a foreign primary `RECORD KEY` is repointed to the FD's longest record, and any foreign `ALTERNATE RECORD KEY` is dropped.
- Split keys (`RECORD KEY IS K = A B` or `SOURCE IS A B`, `_NOT_SPLIT`) and shared-line `SELECT`s are left untouched.
- Every edit stays within the original line count so all precomputed splicer spans remain valid.

## Field-level semantic diffs

When `real_files.compare_file` detects a differing record and `FileLayout.specs` holds byte-complete `FieldSpec`s, `splicer/semantic_diff.py` (`format_record_diff`) explains the mismatch by field instead of raw bytes:

- **Spec eligibility (`real_files.diff_specs(index, file, length)`)**: attaches `FieldSpec`s only when the FD has one `01` record with a single fixed-offset view (no `REDEFINES` overlay, no `OCCURS ... DEPENDING ON`) filling the record length; otherwise returns `()` and falls back to raw byte previews. (Job-step file planning uses the largest record in `plan_real_files`, separate from `diff_specs`.)
- **Formatting**: decodes up to `MAX_SHOWN_FIELDS` (3) differing fields via `lucille.cobol.api.decode_field`, reporting field name, `PIC`, non-`DISPLAY` usage (`COMP-3`/`COMP`), 1-based byte span, and decoded expected vs. actual values (appending raw bytes when both slices decode identically, e.g. trailing NUL vs. space; padding trimmed `LINE SEQUENTIAL` records; falling back to hex on decode errors).
- **PII masking**: fields flagged as personal data by `lucille.cobol.api.classify_fields` are named as differing without printing values unless `LUCILLE_MOCK_SHOW_PII=1`.
- **Jobstream catalog integration**: `jobstream/runner.py` tracks `StepFile.specs` / `JobRun.field_specs` (restored on rollback via `_CatalogSnapshot`, dropped by IDCAMS `store`, dataset rewrite `_write_output`, delete, or `SORT OUTREC`, and preserved on append `DISP=MOD`/`EXTEND`/`I-O` only when the existing layout matches via `JobRun._earlier_layout`).

## Shared wire helpers

`splicer/_wire_common.py` centralizes protocol constants and COBOL codegen helpers shared by `broker_splice.py`, `cics_wire.py`, and `dli_wire.py`:

- Constants: `CASE_FIELD`, `GET_CHUNK`, `PUT_CHUNK`, `MAX_OPERAND`, and `WIRE_*` names.
- Helpers: `escape_cobol_literal`, `string_literal_pieces`, `move_literal`, `wire_put_number_lines`, `wire_put_bytes_lines`, `wire_get_lines`, `wire_exec_lines`, `cobol_paragraph`, and `wire_exchange_lines`.

## Broker dispatch and USE REAL SQL

`splicer/broker_splice.py` generates fixed-format `UT-BROKER-*` WORKING-STORAGE (`broker_working_storage_lines`) and PROCEDURE DIVISION request/response blocks (`broker_dispatch_lines`) for `runtime/broker.py`'s `__LUCILLE_REQ__` / `__LUCILLE_RES__` line protocol. `hybrid_broker_sites` partitions sites into `(static_mocked, brokered)` so explicit static `.cut` `MOCK` directives always override live broker dispatch.

- **Buffer & chunked responses**: `UT-BROKER-REQ`, `UT-BROKER-RES`, `UT-BROKER-VAL`, and `UT-BROKER-PART` are `PIC X(65536)` (`BROKER_BUFFER_SIZE`). Requests append `|__RES_CHUNK=4000` as a standalone `STRING` operand after `head` (preserving `__SHAPES` chunk alignment) and reassemble `__LUCILLE_RES_PART__|` / `__LUCILLE_RES_LAST__|` frames into `UT-BROKER-RES` via reference modification. Every `STRING` building a request checks `ON OVERFLOW` and aborts (`RC 16`, message on `SYSERR`) rather than sending truncated inputs.
- **Named percent-encoded fields**: request fields travel as `NAME=value` or `NAME#N=value` (`NUMERIC_MARK`, via `UT-BROKER-NUM` for `io_copy.DataLayout.numeric` host variables), percent-encoding `%`, `|`, `=`, CR, LF both ways; key literals emit in 60-char chunks and `__CASE` carries the case ID. `_is_numeric` and `_resolve_shape` resolve qualified host variables (`GROUP.FIELD`, including skipped intermediate levels via `_path_matches`) against dotted layout paths before falling back to unambiguous bare leaf names so a qualified `PIC X` field never collides with a numeric leaf. Responses unpack by name via `UNSTRING ... TALLYING`; missing, out-of-sequence, or `ERR` responses set `no_answer_status` (e.g. `-901` for SQL).
- **`DECIMAL-POINT IS COMMA`**: `broker_working_storage_lines(decimal_comma=True)` declares `UT-BROKER-NUM PIC -(18)9,9(9).`, and `broker_dispatch_lines(..., decimal_comma=True)` normalizes `,` ↔ `.` via `FUNCTION SUBSTITUTE` around `UT-BROKER-NUM` sends and `FUNCTION NUMVAL` receives so canonical dot-decimal numbers travel on the wire.
- **`USE REAL SQL`**: when `directive.real_sql` is set, `injector._real_sql_lines` translates via `runtime/db2_sqlite.translate_db2_sql` and emits `broker_dispatch_lines("SQL", ...)`, sending the statement text (`real_sql_text`), cursor `DECLARE` host variables on `OPEN` (`_SiteDispatch.real_cursors`), `__SHAPES` (`NAME:N:3:0,NAME2:X:5`, qualified when present in layout via `_shapes_text`), `untrimmed` text fields for `LIKE` patterns (`real_cursor_likes`), and `decimal_comma`. Unpacks `SQLCODE`, `SQLSTATE`, `SQLERRD(3)`, `SQLWARN0`/`SQLWARN1` (when present), host outputs, and null indicators. `engine/checks.extra_working_storage` includes `broker_working_storage_lines(decimal_comma=...)` when `StaticCheckResult.uses_broker` is true; `engine/real_sql.RealSqlCaseRouter` isolates one SQLite DB per `__CASE` in `lu mock run` (`mutate`/`debug`/`export` have no live broker and receive `-901`).
- **VARCHAR host variables**: `broker_dispatch_lines(..., varchars=layout.varchars)` sends `TEXT(1:FUNCTION MIN(LEN, FUNCTION LENGTH(TEXT)))` (`_send_varchar_lines`, ending the request with a trailing `|` so `TRIM TRAILING` preserves trailing spaces in the last VARCHAR) and receives `NAME#L` (`VARCHAR_LENGTH_MARK`) + clamped text (`_receive_varchar_lines`, via `_receive_field_lines(then=)` so no-row/null leaves length untouched), listing names in `VARCHAR_FIELD` (`__VARCHAR`). `DataLayout.varchars` is keyed by path from 01 (`REC.V`); qualifiers match enclosing groups and ambiguous unqualified names are excluded.

## CICS session wire and EXEC CICS SET

For `lu mock screens` cases with `real_cics`, `injector._real_cics_lines` dispatches `EXEC CICS` sites to `splicer/cics_wire.py` (`real_cics_site_lines`; explicit `MOCK CICS` still takes precedence):

- **Command parsing (`parse_cics_command`)**: parses verb and options from the statement's source text using `split_source_lines` and `strip_inline_comment`, preserving spaces and unescaping doubled quotes inside quoted literals.
- **Operand transport**:
  - PUTs read operands (`FUNCTION HEX-OF` for bytes, `PUTN` for `NUMERIC_OPTIONS` such as `LENGTH`/`FLENGTH`/`NUMREC`/`REQID` and numeric items), sends `UT-CICS-CMD` (50-char `STRING` pieces), copies `RESP` and `RESP2` (`_response_lines`) to `EIBRESP`/`EIBRESP2` and command `RESP`/`RESP2` targets, and GETs written operands (`_WRITTEN`, including `INTOLEN` on `GET CONTAINER`, `NUMREC` on `DELETE`, and all `FORMATTIME` outputs except `ABSTIME`/`DATESEP`/`TIMESEP`).
  - `RIDFLD` always travels as bytes (preserving leading zeros on numeric keys); only whole-token numeric literals are treated as numbers (`1-RECORD` is a data-name); `HANDLE`/`IGNORE`/`PUSH`/`POP` operands travel as label names only.
  - `UT-CICS-PUT` notifies the session before truncating operands over 32,767 bytes; `FROM` sends at most `FLENGTH`/`LENGTH` and `COMMAREA` at most `LENGTH` (`_area_length`).
  - `SEND MAP` / `RECEIVE MAP` with a literal `MAP` and no `FROM`/`INTO` infers `<map>O` / `<map>I` when declared.
  - Carries ignored condition codes and `HANDLE AID` labels to the wire (`_command_text`, `_aid_go_lines`); a key cancelled under `ANYKEY` is sent as `-KEY` in `AIDS` with no `WHEN` branch.
- **Support paragraphs (`support_paragraphs(eib, commarea)`)**: attached via `build_driver(cics_session=(has_eib, commarea))`, adding `UT-CICS-EXEC`, `-PUT`, `-PUT-PIECE`, `-PUTN`, `-GET`, `-GET-PIECE`, `-GETN`, `UT-CICS-TASK-START` (performed at case start to load EIB, `DFHCOMMAREA`, `UT-CICS-LINKED`, and `UT-CICS-CALEN`), and `UT-CICS-RETURN-AREA` (performed before every `RETURN` to PUT `LINKAREA` up to `UT-CICS-CALEN` at LINKed levels). On `LINK`, `COMMAREA` copy-back uses `target(1:UT-CICS-LEN)` for plain targets and `STRING ... DELIMITED BY SIZE INTO target` for subscripted or reference-modified targets so trailing caller bytes stay intact at any size.
- **`EXEC CICS SET` (`_set_lines`)**: `SET(ptr)` on `READ`/`READNEXT`/`READPREV`/`READQ`/`RECEIVE`/`GET` allocates storage via `ALLOCATE` through `BASED UT-CICS-SETAREA` and points `ptr` at it (`LENGTH`/`FLENGTH` becomes output-only). `SET(ADDRESS OF item)` (including qualified names) on a LINKAGE item folded into WORKING-STORAGE moves data directly into `item`. `analysis.linkage.rebindable_sites(cics_sets=True)` treats pointers populated by `EXEC CICS SET(...)` and tested against `NULL` as program-owned so subsequent `SET ADDRESS OF item TO ptr` remains a real rebind.

## DL/I session wire

For `lu mock screens` on IMS scenarios (`real_ims=True`), `engine/real_cics.py` synthesizes `real_cics` `CALL` directives for reachable `SESSION_CALLS` (`CBLTDLI`, `CEETDLI`, `CEE3ABD`, `ILBOABN0`), routed by `injector._real_cics_lines` to `splicer/dli_wire.py` (`real_dli_site_lines`):

- Each data argument is PUT as `A1`.. (`PUTN` for numeric parmcount or abend call arguments; numeric I/O areas travel as bytes and are read back; unquoted numeric literals travel as literals and `X'...'` literals as their raw bytes).
- The `DLI` command carries argument data names (`A{i}@=`). After `UT-CICS-EXEC`, response `99` executes `STOP RUN`; every `BY REFERENCE` argument after the first is read back via `GET`.
- Strictly isolated by mode: CICS scenarios still refuse unhandled `CALL 'CBLTDLI'`, and IMS scenarios receive no synthesized `EXEC CICS` directives (`UNMOCKED_CICS`).

## See also

- [dispatch-and-clauses.md](dispatch-and-clauses.md) — `injector.py` dispatch and `cics_eib.py`
- [control-and-linkage.md](control-and-linkage.md) — `rebindable_sites(cics_sets=True)` and folded LINKAGE items
- [runtime.md](../runtime.md) — `runtime/broker.py`, `runtime/cics_wire.py`, and `runtime/ims_wire.py`
- [cli.md](../cli.md) — `lu mock run`, `lu mock screens`, and jobstream real-file execution
