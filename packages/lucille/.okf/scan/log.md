# OKF Bundle Update Log

> **Archive, closed 2026-11-25.** Add no new entries: describe current behaviour
> on the topic page; the commit messages and `packages/lucille/CHANGELOG.md`
> (release-please) record what changed and when. The pre-commit hook no
> longer accepts a log entry in place of a page.

## 2026-11-25 -- swallowed errors are logged

* [index.md](index.md) unchanged in behaviour: the extraction fallbacks that swallowed an error with no trace (`cobol._resolve_variable`, `_dli_calls`, `_ast_connections`' traits, `extract_program`'s opening traits, `cobol_sql.text_sql_connections`, `context.members`, `jcl.proc_name`, `traits._io_pcbs`) now log it at debug with the traceback, so `logging.basicConfig(level=logging.DEBUG)` shows why rows or traits are missing in a `--jobs 1` scan (an `iter_isolated` worker started by spawn or forkserver has no handlers and drops them). Gated by `tools/silent_except_ratchet.py`.

## 2026-11-25 -- a faster incremental check

* [index.md](index.md): the copybook search order is worked out once per program directory, and `copy_members` (new table, within schema 3) keeps the members each copybook content names, so an unchanged rescan of 10,000 files takes 11 s instead of 25 s. `store.write_database(..., copy_members=)`, `store.load_copy_members`. Tests: `tests/scan/test_scan_copy_members.py`.

## 2026-11-25 -- what public samples showed

* [index.md](index.md): names IBM ships resolve to `system` when no scanned file answers to them: copybooks and PROCs with an IBM product prefix (`systems.SYSTEM_PREFIXES`, now also `CMQ` MQ: DFHAID, DFHBMSCA, CMQV, CEEDAYS) and the WSim programs ITPCMP and ITPLSGEN, with `system_type` and `system_prefix`, as programs already were. Undefined tables, views, CICS files, DBDs, IMS segments and transactions are `external`, as the backend counts them; programs, copybooks, PROCs, execs and jobs stay `unresolved`. A COPY of a BMS symbolic map resolves to the mapset (`bms_symbolic_map`). A PROC is looked up by member name first, its PROC statement label only where no member has the name.
* [index.md](index.md): JCL. JOBLIB datasets are job rows (`job_level`); rows of a step expanded from another member's PROC are all at the calling EXEC (they carried PROC lines when the step's line matched); undefined symbols (`&SYSUID`) stay as written instead of `TESTUSER`; a null PROC default is substituted only where the dataset name stays valid (`IMS.&SYS2.PROCLIB` → `IMS.PROCLIB`), else the symbol is kept (not `.CARDDEMO.CBL`); `EXEC PGM=*.STEP.DD` (also `*.STEP.PROCSTEP.DD` into a job's expanded PROC call) executes the member the earlier DD names (else depends on its library, or stays an unresolved reference when no step has that DD) instead of a program `*.LKED.SYSLMOD`; a PROC member is named by its member name and expanded as `ZLPROC`, so a PROC label copied from another member no longer recurses.
* [index.md](index.md): `.dcl` (DCLGEN copybooks) and `.mac`/`.macro` (HLASM macro and COPY members, kind `copybook`) are discovered. CICS rows merged per target keep each statement's line in `lines`. The MQ detail keys in the table are `mq_api` and `operation_category`, as the code writes them. `runner.EXTRACT_VERSION` is 3, so an incremental scan re-extracts what lucille stored before. Tests: `tests/scan/test_scan_oss.py`.
* Review follow-ups: a null PROC default no longer loses to a SET or a calling PROC's value (it stays in the PROC as a marker, `jcl._marked_null_defaults`, rather than being dropped) and still applies to `PGM=` and PARM; a COPY falls back only to a BMS source of the mapset (index kind `bms_mapset`), not a CSD's DEFINE MAPSET, and no longer to a map name; `bms_symbolic_map` is decided without scanning every copybook path; `.mac` members are indexed under `copybook:asm` and stay out of `copybook_dirs`, and their rows carry the member name; a job's `*.LKED.SYSLMOD` names the job step exactly; a temporary library reached by a backward reference is `temporary`. Tests: `tests/scan/test_scan_oss.py` (+9).

## 2026-11-25 -- entry points checked on CardDemo, GenApp and BankDemo

* [index.md](index.md): `systems.SYSTEM_PREFIXES` / `SYSTEM_NAMED`: a program the repository does not define with an IBM product prefix (DFHCSDUP, DFHSIP, DFHECP1$, EYU9XDUT, DSNTIAUL, ...), FTP or a WSim program is `system`, so a job that runs only those is no `batch_job` (#342). `jcl._instream_csd`: a DFHCSDUP step's in-stream SYSIN yields the CSD rows and defines, so GenApp's transactions are found (#344); `entry_points._jobs`, `call_tree` and `datasets._index_jcl` keep only the job's own rows; the deck's rows take the line of its first record (an implicit or continued SYSIN DD too). `runner.EXTRACT_VERSION` (2) prefixes every reuse context, so an incremental scan re-extracts what an older lucille stored. Tests: `tests/scan/test_scan_entry_points.py`.

## 2026-11-24 -- IMS links between definition members

* [index.md](index.md): `defs._psb_rows` adds an `accesses_database` row from the PSB to a PCB's `PROCSEQ=` / `PROCSEQD=` secondary index (`via` in the detail); new `_dbd_rows` adds `accesses_database` rows from a DBD to every other DBD it names (a logical or index DBD's `SOURCE=`, a logical parent in `PARENT=`, an `LCHILD` target; `relationship` in the detail). ACBGEN members (`lucille.defs` kind `ACB`) are not scanned yet. Tests: `tests/scan/test_scan_ims_defs.py`.

## 2026-11-24 -- ProgressLine on the API

* [index.md](index.md): `lucille.scan.api` exports `ProgressLine`, so `lucille floorplan build` shows the scan's progress line.

## 2026-11-24 -- entry points and call trees from the backend

* [index.md](index.md): `lucille entry-points` and `lucille call-tree` port the LandParty backend's entry point detector (batch jobs running application code, CSD transactions, CICS programs, IMS message programs, MQ listeners) and its load module walk over the scan database (`entry_points.py`, `call_tree.py`, `map_cli.py`). The scan records each COBOL program's `cics` / `ims` / `mq` traits (`traits.py`, `files.traits_json`) and stores every entry point and its flow (`flows.py`: `entry_points`, `flow_nodes`, view `entry_point_members`; the summary prints the counts); schema version 3.

## 2026-11-24 -- the PROC loader chain from lucille.jcl (R2c)

* [index.md](index.md): `jcl._ScanLoader` is a `lucille.jcl.api.ChainedProcLoader` (labels `instream`, `resolved`, `builtin`, `missing=True`) instead of its own loop; `origins` and `reads()` are unchanged. It now caches each lookup (as `CompositeProcedureLoader` does) and its stand-in for a missing PROC is marked external; the examples tree scans to the same database.

## 2026-11-24 -- statement recovery from lucille.jcl (R2b)

* [index.md](index.md): `jcl.parse_recovering` and its `_MAX_SKIPPED` / `_SKIPPED` are gone; the job and PROC extraction call `lucille.jcl.api.parse_jcl_recovering` (same rule: each rejected statement becomes a comment, up to 50, an error with no line or on a skipped line is raised), and the warning reads the first `SkippedStatement.error`. The examples tree scans to the same database. Its tests moved to `tests/jcl/unit/test_recovering.py`.

## 2026-11-24 -- launcher programs through lucille.jcl (R1)

* [index.md](index.md): `jcl._inner_programs` reads what a TSO batch, IMS region or BPXBATCH step runs from `lucille.jcl.api.step_launched_programs` (the launcher sets are `jcl_api.LAUNCHERS` / `TSO_LAUNCHERS`; `TSO_BATCH`, `IMS_REGION`, `USS_BATCH`, `_ims_program` and `_tso_programs` are gone). An IMS connection's `via` names the launcher (`DFSRRC02 PARM`). Changes: an IMS message region (`PARM=(MSG,001002003004)`, IFP) no longer yields its transaction classes as a program; DFSRRC02 counts; BPXBATSL / BPXBATA2 still yield nothing (no profile read them before either).

## 2026-11-24 -- extraction on lucille.core.isolated (R9)

* [index.md](index.md): `runner._extract` runs on `lucille.core.isolated.iter_isolated` (the scan-wide `_Inputs` go to each worker through its warm-up) instead of a raw `ProcessPoolExecutor` with an initializer. A worker that dies costs its file (a `failed` row with the reason, no hash), not the whole extraction re-run serially; when no worker can start, only the files not yet extracted run in the scanning process.

## 2026-11-24 -- SQL, file and CICS file rows from lucille.cobol's I/O facts (R3)

* [index.md](index.md): `cobol_sql.py` and `cobol_data.py` read a statement's verb, tables, written tables, OPEN modes, file operations and CICS `FILE(...)` from `lucille.cobol.api` (`sql_fact`, `file_io_facts`, `cics_file_facts`), the facts the CRUD matrix reads too; the row shapes and confidences are scan's own and the database on `examples/` is unchanged. A write's target is now the parser's first table (what the CRUD matrix used): the text pattern stopped at a hyphen, so `DELETE FROM OLD-TAB` wrote `OLD`, and a subquery's `S.T` sharing the target `T`'s name was written too; now `OLD-TAB` is written and `S.T` read (`tests/scan/test_scan_io_facts.py`). One change on input no compiler accepts: a CICS file command's `DSNAME(...)` (an INQUIRE / SET FILE option, not one of READ / WRITE) no longer names its file.

## 2026-11-24 -- one source-file reading policy (R8)

* [index.md](index.md): `discover.decode` (the extraction and sniffing decode) is `lucille.core.source_io.decode_source`: a BOM, UTF-8, EBCDIC, cp1252, then latin-1, CR LF to LF, instead of UTF-8 else latin-1. A cp1252 member's `\x85` is now an ellipsis, not NEL, and an EBCDIC member reads as text.

## 2026-11-24 -- progress line

* [index.md](index.md): `lucille scan` shows a percent-complete line on stderr while it runs (`progress.py`, `scan_repository(progress=...)`), so a long scan does not look stuck; `--no-progress` turns it off. Worker results are collected as they finish (`as_completed`) so the count moves steadily. A closed stderr disables the line instead of stopping the scan, and a pool that breaks part way never counts past the total.

## 2026-11-24 -- review fixes: locality, extensionless members, recovery

* [index.md](index.md): resolution picks the candidate nearest the source file (`nearest.py`: the file itself, its directory, the longest shared directory prefix, then the first by path) instead of the first by path, records `detail.candidate_choice`, and lists `detail.candidates` nearest first; a call to a contained program resolves to its own file. Each COBOL program searches the copybook directories nearest first, and a name several PROC members answer to expands to the one nearest the job. The summary counts ambiguous names.
* [index.md](index.md): a COBOL program whose members did not all expand is `partial`. A JCL member with a statement the parser rejects keeps its other statements (`parse_recovering`) and is `partial`. Assembler CSECTs other than the first resolve a CALL only when nothing else has the name.
* [index.md](index.md): extensionless members are discovered by content (`discover.sniff`; `--suffix-only` turns it off). A JCL file's incremental context covers only the PROCs it expands. `connections.target_file_id` is indexed. `jcl_datasets.py` holds the DD dataset rows split out of `jcl.py`; `resolve._candidates` no longer changes the row; the extraction inputs sent to workers are their own type (`runner._Inputs`).
* Review fix: a statement skipped by `parse_recovering` no longer counts as a failed PROC expansion, which had recorded the DD overrides of every PROC step a second time.

## 2026-11-24 -- quoted TSO CALL (#255)

* No scan code change: a TSO step's `CALLS` rows (and REXX `ADDRESS TSO` commands) come from `lucille.jcl.api.extract_invoked_programs`, which no longer reads a `CALL` or `RUN ... PROGRAM(x)` inside a quoted parameter string as a program (see `.okf/jcl/log.md`). `tests/scan/test_scan.py::test_call_inside_a_quoted_tso_parameter_is_no_calls_edge` pins it through `extract_job`.

## 2026-11-22 -- REXX, review fixes

* [index.md](index.md): REXX execs (`.rexx`, `.rex`; language `rexx`, kind `exec`) are scanned by the new `rexx.py`: CALL and function calls, host commands by environment (TSO CALL / EXEC / `%x` / SUBMIT / ALLOCATE, LINKMVS and friends, ISPEXEC SELECT PGM / CMD, DSNREXX EXECSQL / CONNECT). JCL: TSO batch steps add `CALL x` (program) and `%x` / `EX lib(x)` (exec) from SYSTSIN or PARM, IRXJCL its PARM exec, BPXBATCH its `PGM`. Resolution: target kinds `exec` (execs, else programs) and `job`; `speculative` rows (possible SUBMIT values) are dropped unless they resolve; DB2 catalog tables and TSO/E functions are `system`; IRXJCL, BPXBATCH and IGGCSI00 are utilities.
* [index.md](index.md): `--jobs N` and parallel extraction (`runner._extract`, worker processes once 64 or more files need extracting; the database does not depend on the worker count).
* [index.md](index.md): a COBOL program's context no longer includes the copybook directory list, only the files its own members could resolve to (in search order), so adding or removing a copybook directory re-extracts only the programs naming a member found there. A DB2 catalog schema (`SYSIBM`...) as a `*_database` target is `system`.
* Review fixes: IF/THEN/ELSE steps in the DD-name heuristic (jobs and PROC members); unnamed or repeated step names made unique (`@<line>`, `<name>@<line>`) so PROC expansions and dataset joins do not merge; a PROC member without a PROC statement; the read-only database URI percent-encoded; a unique temporary file per scan; the standard entry names (`DLITCBL`...) are no program names; a COBOL parser that raises keeps the COPY rows and the incremental context.

## 2026-11-22 -- incremental context covers every file read

* [index.md](index.md): a COBOL program's `context` now fingerprints every file its COPY members could resolve to (any extension, scanned or not, nested, library subdirectories), per program, instead of the scanned `.cpy`/`.copy` files only, which left stale rows when a `.cbl` or extensionless member changed. JCL contexts add `$JCL_PROCLIB_PATH`, HLASM contexts `$HLASM_MACLIB_PATH` (`context.py`).

## 2026-11-22 -- the last three backend types

* [index.md](index.md): `creates_file` / `accesses_file` port the backend's DD dataset-name heuristic (`heuristic: true` in the detail); `file_io_manifest` is one row per COBOL program unit with its files' definitions, keys and operations, as the backend's `create_file_io_manifest` shapes it.

## 2026-11-22 -- phases 2 and 3

* [index.md](index.md): parity with the backend's relationship types. COBOL EXEC SQL (tables, views, procedures, statements, cursors, databases, CONNECT), file I/O (SELECT/OPEN/SORT), CICS FILE commands, IMS DL/I calls and segments, MQ detail, ENTRY (`subroutine`); PL/I and HLASM parsed (`pl1.py`, `asm.py`); definition members (`defs.py`: CSD, BMS, DDL, DBD, PSB) define names and resolve tables, views, DBDs and transactions; JCL SYSIN/SYSTSIN `reads_file` and DSN SYSTEM `accesses_database`; the `COBOL_DATASET_READS/WRITES` whole-scan pass (`datasets.py`); resolution `internal`; the `connections_all` view with the inverse types. Schema version 2 (`scans.detail_json`, `files.names_json/defines_json/context/extract_json`, `connections.derived`).
* `--incremental`: reuse unchanged files' extraction (sha256 + context), re-extract the rest, drop deleted files, rerun resolution and the dataset pass; rebuild with a recorded reason when there is no usable database. The summary prints the mode.

## 2026-11-22

* **New bundle** ([index.md](index.md)): `lucille.scan` and `lucille scan <repo> [--db FILE]`, phase 1 of moving the LandParty backend's relationship extraction into lucille. Discovery, COBOL (CALL, CICS LINK/XCTL/LOAD, COPY, EXEC SQL INCLUDE) and JCL (EXEC PGM, EXEC PROC with in-stream / scanned / bundled PROC expansion, INCLUDE MEMBER, DD datasets, IKJEFT01 RUN PROGRAM, DFSRRC00 PARM) extraction, name resolution, a SQLite database rebuilt per run. `.importlinter`: a `scan` layer between `mock` and `cobol` and a `scan-public` contract. Coverage floor 90.
