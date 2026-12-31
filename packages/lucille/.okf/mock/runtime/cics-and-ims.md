---
type: Module
title: CICS, VSAM, and IMS/DL/I emulators
description: Shared wire task (wire_task.py), stateful CICS session, wire protocol, DFHRESP codes, 3270/BMS rules, and unit-of-work recovery (cics_session.py, cics_wire.py, cics_resp_codes.py, cics_recovery.py), SQLite-backed VSAM KSDS/AIX store (vsam_store.py), and IMS/DL/I session, wire, and hierarchical store (ims_wire.py, ims_session.py, dli_store.py).
tags: [runtime, cics, vsam, ims, dli, bms, mfs, recovery, wire]
timestamp: 2026-12-19T00:00:00Z
---

# CICS, VSAM, and IMS/DL/I emulators

Stateful terminal-session and file/database emulators for `lu mock screens` and
brokered `.cut` runs, all plugged into `runtime/broker.py` via a shared wire
base class.

## Shared wire base (`wire_task.py`)

`src/lucille/mock/runtime/wire_task.py` defines `WireTask(program, journal)`
(shared by `CicsTask` and `ImsTask`; `cics_wire.py` re-exports `CicsJournal`,
`GET_CHUNK`, `MAX_OPERAND`, `TASK_KEY`):

- Handles `PUT`, `PUTN`, `GET`, `GETN`, and command requests; subclasses implement `_start`, `_execute`, `_finish`, and `_taken`.
- **Bounds & validation:** `_get` clamps negative offsets to `0`; `_put` records a journal problem and returns status `"1"` on invalid hexadecimal payloads or operand overflow past `MAX_OPERAND` (32,767 bytes — triggered by `PUT ... L=1` from the spliced program or accumulated chunks exceeding `MAX_OPERAND`).

## CICS emulator (`cics_session.py`, `cics_wire.py`, `cics_resp_codes.py`, `cics_recovery.py`)

### Response codes (`cics_resp_codes.py`)

`DFHRESP_VALUES` maps IBM CICS TS 6.x condition names to `EIBRESP` integers
(including `DSIDERR = 12` alongside `FILENOTFOUND = 12`). Shared by
`cics_session.py` (`HANDLE`/`IGNORE CONDITION`) and `analysis/cics_resp.py`;
unverified codes are deliberately omitted so an unconfirmed code refuses rather
than taking the wrong branch.

### Wire protocol (`cics_wire.py`)

`CicsTask(session, program, journal, layout=, program_known=)` handles one
compiled program running as a task of `CicsSession` (spliced by
`splicer/cics_wire.py`, broker category `CICS`):

- `TASK`: initializes task; program reads `EIBCALEN`/`EIBDATE`/`EIBTIME`/`EIBTASKN`/`LINKED` via `GETN` and `EIBAID`/`EIBTRNID`/`EIBTRMID`/`COMMAREA` via `GET`.
- `PUT N=<option> X=<hex>` (chunked, appended) or `V=<number>`: stages operands for the next command. Raw bytes travel as hex so storage layout (COMMAREA, records) is preserved verbatim.
- Command request: key = verb, `LINE=<line>` (distinguishes `EXEC CICS PUT/GET CONTAINER` from wire `PUT`/`GET`), `HANDLED=1` (when `RESP`/`NOHANDLE` present), `IGNORED` (active `IGNORE CONDITION` codes), `AIDS` (active `HANDLE AID` labels, with cancelled keys marked `-PF10` suppressing `ANYKEY`), literal operands/flags, and `OPTION@=<dataname>`. Response carries status = `EIBRESP` and `RESP2` (reset before each command; `CicsBrokerHandler` forwards `session.last_resp2` as `EIBRESP2` on non-normal responses and `"0"` on `RESP_NORMAL`).
- `GET N=<option> O=<offset> M=<item length>` -> `T=<total>` and `X=` (up to 1,000 bytes of hex); `GETN N=<option>` -> `V=`. Status `"1"` when the command produced no such operand. `CicsTask._container` clamps negative `INTOLEN` to `0`.

`CicsJournal` records every command + `RESP` and fails the scenario on any
**problem**: unemulated command (answered `INVREQ`), map area missing a layout,
file command on an unknown/unconfigured file (`FILENOTFOUND`), unhandled failing
command (no `RESP`/`NOHANDLE`), `ABEND` while `HANDLE ABEND LABEL/PROGRAM` is
active (`PUSH HANDLE` suspends it, `POP HANDLE` restores it), task started with
a COMMAREA the program never declared (`DFHCOMMAREA`, checked before each
command and in `CicsTask.ended()`), operand > 32,767 bytes, unknown map on
`SEND MAP`/`RECEIVE MAP`, terminal validation warnings (`scenario_warnings`),
commands executed after a terminating `RETURN`/`XCTL`/`ABEND` (`CicsTask._end`),
or a linked program with COMMAREA that `XCTL`s or ends without `EXEC CICS RETURN`.

### Session state & command semantics (`cics_session.py`)

`CicsSession` loads CSD (`parse_csd`) and BMS (`parse_bms`) definitions,
accepts `termid=` (default `"T001"`, reflected in `EIBTRMID` and `ASSIGN
FACILITY`), allocates monotonic `EIBTASKN` via `next_task_number()` (preserved
across `LINK` levels), and reads the pinned clock (`clock()` -> `executor.fixed_now`).

- **Emulated commands:** `SEND MAP`, `SEND TEXT` (`send_text`), `RECEIVE MAP`, `RETURN` (incl. `TRANSID`), `XCTL`, `LINK`, `ABEND`, `SYNCPOINT` (`ROLLBACK`), `ASSIGN` (`INVOKINGPROG` set on `XCTL`), `ASKTIME`, `FORMATTIME` (`MMDDYYYY`, `DDMMYYYY`, `YYMMDD`, plus `ABSTIME`/`DATESEP`/`TIMESEP`), `PUT`/`GET`/`DELETE CONTAINER`, file control (`READ`, `READ UPDATE`, `WRITE`, `REWRITE`, `DELETE`, `UNLOCK`, `STARTBR`, `RESETBR`, `READNEXT`, `READPREV`, `ENDBR`), `WRITEQ`/`READQ`/`DELETEQ` `TS` and `TD`, `INQUIRE PROGRAM`, `HANDLE AID`, `HANDLE CONDITION`, `IGNORE CONDITION`, `HANDLE ABEND`, `PUSH`/`POP HANDLE`.
- **Control transfer (`XCTL`, `LINK`, `RETURN`, `CicsChainRunner`):**
  - Unknown program on `XCTL` or `LINK` answers `PGMIDERR` (`cics_wire._control`) before modifying COMMAREA/channel.
  - `LINK` (`CicsTask._link`, requires `session.can_link` / `CicsChainRunner._run_linked`): runs the callee (including its full `XCTL` chain up to `max_link_hops`; exceeding the limit abends `AICA`) at `link_depth + 1` with `LINKED=1`, saving/restoring caller `commarea`, `current_channel`, and `link_return` (containers added to the passed channel persist). Callee's `RETURN` sends its `DFHCOMMAREA` via `LINKAREA` (`UT-CICS-RETURN-AREA`, `splicer.cics_wire.LINK_AREA`); `RETURN TRANSID` or `COMMAREA` at a linked level answers `INVREQ`. Caller receives back `min(len(passed), COMMAREA LENGTH(n))` bytes (remainder unchanged if shorter). A linked abend raises `TaskAbended` in the caller's broker handler, killing the caller binary and ending the turn.
  - `RETURN TRANSID` without `COMMAREA` starts the next task with `EIBCALEN = 0`.
- **Channels, TSQ, TDQ, error hygiene:**
  - Channels are task-scoped: top-level `RETURN` retains only the passed channel (`_end_task_channels`). `GET`/`DELETE CONTAINER` with no `CHANNEL` and no current channel answers `INVREQ` (`RESP2 = 4`); `PUT` defaults to `DFHDEFAULT`. `GET CONTAINER INTO` shorter than data answers `LENGERR` (`RESP2 = 11`).
  - `READQ TS`/`TD` into a shorter `LENGTH` fills what fits, updates `LENGTH` to full item length, and answers `LENGERR`. `REWRITE` on a missing TS queue answers `QIDERR`; bad `ITEM` -> `ITEMERR`; bad `ABSTIME` -> `ERROR`; non-integer browse `REQID` -> `INVREQ` (never Python exceptions).
  - Container, channel, and TS queue names are currently upper-cased.

### 3270 & BMS map semantics

- **Field layout (`_map_area`):** `layout(name)` supplies `(field, offset, length)` triples (`engine.screen_chain._group_layouts`). `SEND MAP` emits non-`LOW-VALUES` `...O` fields (painting full field length, wrapping characters past column `cols` onto column 1 of row `r + 1` in `_render_bms_grid` up to row `rows - 1` per 3270 buffer semantics): `DATAONLY` passes `data_only=True` to `_render_bms_grid` (omitting physical map constants and unsent `INITIAL` values even with `ERASE` or no prior screen; without `ERASE` over another map, keeps that map's constants and identity; without `ERASE` over the same map, renders over `previous.grid` so existing constants stay). Without `ERASE` and without `MAPONLY`, sending over the same mapset+map overlays `previous.fields` via `_overlay` (letting `NAME` or `NAMEO` replace typed text via `_owner`); `MAPONLY` ignores any passed symbolic fields (`fields = {}`) and skips `_overlay` so physical map `INITIAL` values overwrite stale application data.
- **Attributes & MDT:** attribute bytes written to `<field>A` (`CicsTask._attributes`) override map attributes (CP037 low bit `0x01` = MDT; space `DFHBMUNP` unprotects; intensity `0x0C` / `DFHBMDAR` or BMS `DRK` renders blank via `_dark` so `EXPECT SCREEN` never exposes passwords while the value still travels). `CicsSession._typed_mdt` retains user-typed fields across subsequent `RECEIVE MAP`s until `ERASE`, `MAPONLY`, `FRSET` (all checked unconditionally before cross-map `DATAONLY`), non-`DATAONLY` map replacement, or a field attribute byte resets them (`_reset_typed_mdt`). `FSET` fields return screen text (or `INITIAL` only if that map is currently on screen).
- **RECEIVE MAP rules:** applies `JUSTIFY` (`_justified`); records typing into protected fields or overflowing field lengths in `scenario_warnings` (failing the wire task); returns `MAPFAIL` on `CLEAR`/`PA` keys or untouched `ENTER` (`_sends_data`); `CLEAR` forgets the screen. Explicit `MAPSET` must match exactly (unknown `OTHER(LISTA)` is `INVREQ` `UNKNOWN MAP`, never falling back by map name); omitted `MAPSET` falls back by map name.

### Recovery & unit-of-work backout (`cics_recovery.py`)

`Recoverable.read_csd` (called by `load_csd`, later definitions replacing
earlier ones; CICS defaults recover nothing) tracks:
- `FILE` with `RECOVERY(BACKOUTONLY|ALL)` (a VSAM data set is recoverable if *any* CICS file over it is),
- `TSMODEL` by name with `PREFIX` (or cp037-hex `XPREFIX`; `ascii_upper` folds only `a`–`z` so `ß` never becomes `SS`) and `RECOVERY` (`+` wildcard, trailing `+` ignored; `ts_queue` picks most exact characters, then longest match),
- `TDQUEUE` with `RECOVSTATUS(LOGICAL)`.

`CicsSession.execute_command` snapshots recoverable resources into `UnitOfWork`
on first mutation (`_before_change` on `WRITE`/`REWRITE`/`DELETE`/`WRITEQ`/
`DELETEQ`/`READQ TD`; refused commands with `RESP` other than `NORMAL`/`DUPKEY`
drop their snapshot via `forget_since`). `backout()` (on `SYNCPOINT ROLLBACK`,
`ABEND`, `AICA`, and abended `CicsChainRunner` turns) restores files atomically
via `VsamStore.restore_rows`, restores TS/TD queues and `ts_positions`, ends all
browses (including `REQID` browses via `_browse_dataset`) over restored data
sets so `ENDBR` answers `INVREQ`, releases `READ UPDATE` holds, and fires
`_on_rollback`. `commit()` (on `SYNCPOINT`, top-level `RETURN`, or normal exit)
drops snapshots and fires `_on_syncpoint`. Both hooks are guarded by
`_task_ended` so they never double-fire.

## VSAM KSDS & AIX store (`vsam_store.py`)

`src/lucille/mock/runtime/vsam_store.py` (`VsamStore`, context manager, plus
`VsamBrokerHandler`) provides SQLite-backed KSDS + unique/non-unique AIX
storage (`stage_from_file`, `stage_records`, `unload_to_file`, `open`, `close`,
`write`, `read_key`, `start`, `start_at_end`, `read_next`, `read_previous`,
`rewrite`, `delete`, `delete_generic`, `end_browse`, `save_rows`,
`restore_rows`, `turn`, `has_records`, `key_of`):

- **EBCDIC indexed ordering:** `vsam_records` and `vsam_aix` persist indexed `order_key BLOB NOT NULL` (`idx_vsam_records_order`, `idx_vsam_aix_order`, `idx_vsam_aix_pk`), computed by `_order_key` (`ebcdic_order(key, text=False)` using `runtime._ebcdic.EBCDIC_TABLE` so `X'FF'` sorts last, tie-breaking on raw bytes so text `"A"` and staged `X'C1'` remain distinct keys). `ebcdic_order(..., text=False)` treats a key as text only when printable bytes are followed by at most one trailing run of `LOW-VALUES` or `HIGH-VALUES` (binary keys with interior `X'00'` keep raw bytes). `stage_records` loads in primary-key order; later writes with the same non-unique AIX key sort after staged rows. Unload and generic prefix compares use `_order_key`.
- **File status codes:** returns authentic two-character `FILE STATUS` including `"02"` (duplicate non-unique AIX / CICS `DUPKEY`), `"10"` (AT END), and `"22"` (duplicate primary or unique AIX).
- **Logical browse cursors (`_CursorPos`):** keyed per `(file, browse)` (CICS passes `(cics_file, reqid)`, keeping base cluster, AIX path, and distinct `REQID` browses independent). Logical `(key, value, inclusive)` positions survive concurrent writes/deletes without row-number drift.
  - `STARTBR` with all-`X'FF'` (`HIGH-VALUES`) and `GTEQ` positions at end-of-file (`start_at_end`) on non-empty files (staying `NOTFND` on empty files or with `EQUAL`).
  - `READNEXT` <-> `READPREV` direction change calls `VsamStore.turn` so the current record is re-read. `READ PREVIOUS` before any record read (or before the first record) returns AT END (`"10"`).
  - Second `STARTBR` on an active browse, `RESETBR`/`READNEXT`/`READPREV`/`ENDBR` with no active browse -> `INVREQ` (`RESP2` `33`/`34`/`35`; browses end at task end).
  - Skip-sequential: `READNEXT` after the program modifies `RIDFLD` repositions at or after the new `RIDFLD` (`cics_session._browse_read`; `ENDFILE` if past end). `RIDFLD` is compared blank-padded (NUL bytes are part of the key).
- **Generic, holds, and lengths:**
  - `READ`/`STARTBR` support `GTEQ` and `GENERIC KEYLENGTH(n)` (prefix compare of `n` bytes; `KEYLENGTH(0)` + `GTEQ` finds first record).
  - `READ UPDATE` stores `(key, VsamStore.generation)` in `CicsSession._held`: `REWRITE` without a hold or changing the key is `INVREQ`; keyless `DELETE` deletes the held record (even after an intervening plain `READ`, `INVREQ` if none); if *any* CICS file deletes that key, `generation` bumps so stale `REWRITE` is `INVREQ` and keyless `DELETE` is `NOTFND` even if the key is reinserted. `UNLOCK`, `SYNCPOINT`, and backout release holds.
  - `DELETE ... GENERIC KEYLENGTH(n)` runs `VsamStore.delete_generic` in one indexed query/transaction (returning `NUMREC` or error status like `NOTOPEN`) without disturbing active browse cursors.
  - `READ INTO` with `LENGTH` shorter than record returns `LENGERR` (filling what fits, updating `LENGTH`, still setting `RIDFLD` on `READNEXT`/`READPREV`; `DUPKEY` takes precedence over `LENGERR`). `WRITE`/`REWRITE` past record length returns `LENGERR`.

## IMS & DL/I emulator (`ims_wire.py`, `ims_session.py`, `dli_store.py`)

### Wire task (`ims_wire.py`)

`ImsTask(run, program, journal, using=)` answers one compiled IMS program
scheduled by `ImsSession` (spliced by `splicer/dli_wire.py`):

- Sends `DLI|LINE=|IFACE=|ARGS=|A1..An` (`A{i}@=<dataname>` staged via `PUT`/`PUTN`; literals as text) and `GET`s args `2..n` back. I/O area bytes write over the front of the original buffer, leaving the tail intact.
- `using` (`engine.screen_chain.ims_entry_using`: `ENTRY 'DLITCBL' USING`, else `PROCEDURE DIVISION USING`; when `expected_count` is supplied and both exist with different arities — e.g. BMP/`CMPAT=YES` `PROCEDURE DIVISION USING IO-PCB DB-PCB` alongside a legacy 1-arg `ENTRY 'DLITCBL' USING DB-PCB` — prefers the list matching `expected_count`) binds arg 1 to the I/O PCB and remaining names in PSB order to `AltPcb` (TP PCB) or `dli_store.DliPcb` (DB PCB). Because `LINKAGE` folds into `WORKING-STORAGE`, PCB masks are written back in storage: DB PCB (`dbd`, `level`, `status`, `procopt`, `segname`, `keyfb_len`, `nsenseg`, `keyfb`), I/O PCB (`LTERM`, `status`, packed `0CYYDDDF` date/time, sequence, `MID`), ALT PCB (`destination`, `status`).
- Status `99` (`ENDED`) terminates the program (abend, `ROLL`). `CEE3ABD`/`ILBOABN0` decode numeric wire args, ASCII `DISPLAY` numeric bytes (`b"0100"` -> `U0100`), or big-endian binary `COMP` integers (distinguishing NUL-prefixed binary values like `b"\x00\x00\x000"` -> `U0048`) into `U<code>`.
- Resets all DB PCBs on I/O `GU` (sync point) and `ROLB`; `PURG`/`CHNG` on an alternate PCB clear its SPA marker. `DliCall.problem` entries log to `journal.problems`; only `DliCall.emulation_gap=True` (unemulated calls/command codes, not handled runtime statuses `AM`/`AC`/`AJ`/`AK`) fails and rolls back `ImsRun` in `ImsTask.ended()`. A DB PCB with no `SENSEG` logs a problem and stays an `AD` placeholder.

- **Batch DL/I (`ImsBatchTask`):** `ImsBatchTask(program, psb, databases, *, region_type="DLI", using=(), journal=None, clock=None)` (subclass of `WireTask`) runs `DFSRRC00` `DLI`/`DBB`/`BMP` batch COBOL steps against externally owned shared `DliDatabase` maps (keeping online `ImsTask` unchanged). Prepends a batch `IoPcb` at index 0 only when `region_type == "BMP"` or `psb.cmpat` is True (`CMPAT=YES`); for `DLI`/`DBB` with `CMPAT=NO`, arg 1 binds directly to the first listed DB PCB. Supports batch I/O PCB `CHKP`/`SYNC` (commits copy-on-write snapshots, resets DB PCBs, records checkpoint IDs in `checkpoints`), `XRST` (normal cold-start -> spaces + `"  "`), `ROLB` (reverts uncommitted snapshots), `ROLL` (reverts uncommitted snapshots, sets `abend_code = "U0778"`, returns `ENDED`), `CEE3ABD`/`ILBOABN0` (reverts + abends + returns `ENDED`), and `BMP` `GU`/`GN` (`"QC"`/`"QD"`). Exposes `set_using()`, `commit()`, `rollback()`, `ended()`, `close()`, `abend_code`, `abend_detail`, `failed`, `checkpoints`, `problems`, `databases_read`, and `databases_written`.

### Session & MFS (`ims_session.py`)

`ImsSession` loads Stage-1 transactions (`load_stage1` via
`lucille.defs.api.parse_ims_transactions`), MFS formats/messages, PSBs, DBDs,
`DliDatabase`s, terminal screen, message/terminal queues, and conversation
`(code, spa)`, clocked by `executor.fixed_now`:

- **MFS formatting:** `run_turn` builds input from the screen's MID (`_formatted_input`: MFLD literal, PFK literal, `(dfld,'default')`, system literals, `JUST=R` fill; `FILL=NULL` fields are compressed out; fields transmit when typed, `ATTR=MOD`, or dynamic MDT `0x01`; `0x0C` is dark). Output MFLDs with system literals (`DATE2`, `TIME`, ...) or literals consume no program message bytes.
- **Scheduling & units of work (`ImsRun`):** `_schedule` runs queued transactions up to `MAX_SCHEDULES = 50`. Database snapshots are lazy copy-on-write (`snapshot_before_write` on first `ISRT`/`REPL`/`DLET` per DB per unit of work). `next_message` is a sync point (commits pending `PURG`ed outputs before in-progress outputs, clears `snapshots`); `backout` restores deep-copied snapshots.
- **SPA & abends:** SPA layout is `LL(2)` + 4 reserved + `trancode(8)` + data (new SPA = binary zeros); first `ISRT` in a conversational cycle is the SPA (blank trancode ends conversation; different trancode triggers deferred switch). Abends (`S806` not loaded, `U4038` runtime error, `U0778` `ROLL`) back out, consume unread input messages, end the terminal conversation only if the abended transaction owns it and took a terminal-typed message (`ImsMessage.from_terminal`), and render `DFS555I` in `SYSMSG` (preserving dark/modified fields). `_deliver` displays the first committed output before any abend message; `PA1` pages subsequent outputs; `CLEAR`/`PA1` preserve conversation state.

### Hierarchical DL/I store (`dli_store.py`)

`DliDatabase.from_dbd` models segment hierarchy (parent, length, fields with
offset/length/type, sequence field); `load_segments` reads `<segname 8><data>`
in preorder; `restore` installs a deep copy so snapshots survive repeated backout.

- **`DliPcb.call`:** supports `GU`/`GN`/`GNP`/`GH*`, `ISRT` (path or positional; `II`/`AM`/`AJ`), `REPL`/`DLET` (require hold -> `DJ`; `REPL` enforces key immutability -> `DA`).
- **Per-SENSEG `PROCOPT`:** `segment_options` enforces `G`/`R`/`D`/`A` for reads (`_may_read`, else `AM`), `I`/`A` for `ISRT`, `R`/`A` for `REPL`, `D`/`A` for `DLET`, and `AM` for unqualified gets with no readable sensitive segment.
- **SSA parsing & command codes (`parse_ssa`):** 8-char name, `*codes`, `(field op value)` with `*`/`&`/`#` AND binding tighter than `+`/`|` OR. Command codes checked before dispatch (`_refused_codes`): get calls accept `*F` (rewinds `GN`/`GNP`/`GHN`/`GHNP` to first occurrence under current parent, preserving `GU *F` and leaf parentage) and `*L` (applied at its SSA's level in `_search` and respected in `GE` feedback); `ISRT`/`REPL`/`DLET` accept none; `*D` and other unsupported codes return `AJ` with `emulation_gap=True`. A multi-SSA `GU` ending `GE` sets PCB level, segment, and key feedback to the lowest satisfied level.
- **Field comparisons & multi-PCB safety:** `P`/`Z`/`F`/`H` fields compare numerically (handling empty packed bytes, native zoned negatives `p`–`y`, and trailing signs/spaces in `_zoned_number`); character sequence keys insert and compare by `(ebcdic_order(key, text=True), raw)` via `_ebcdic.py`, while binary/packed keys compare by raw bytes. `DliDatabase.pcbs` (`WeakSet`) lets `DLET` invalidate other PCBs' positions and holds (`_move_others_past`), so another PCB's subsequent `REPL`/`DLET` returns `DJ`.
- **Unload snapshots & structured diffs:** `DliDatabase.dump_bytes()` and `dump_segments_bytes(db)` emit deterministic preorder `<segname 8><data>\n` bytes (`b""` when empty); `SegmentChange`, `SegmentDiff`, `diff_segments(actual, expected)`, `diff_segment_dumps(actual, expected, *, dbd_name="")`, and `diff_databases(actual, expected)` produce structured and concise human-readable segment diffs for batch job comparisons (centering previews around the first differing byte when segments diverge past byte 70).

## See also

- [db2-emulator.md](db2-emulator.md) — `broker.py` framing and process runner shared by all wire tasks.
- [sandbox-and-runner.md](sandbox-and-runner.md) — `runtime/_ebcdic.py` and `runtime/le/CEEDAYS.cbl`.
- [../splicer.md](../splicer.md) — `splicer/cics_wire.py` and `splicer/dli_wire.py`.
- [../cli.md](../cli.md) — `lu mock screens` execution and scenario reporting.
