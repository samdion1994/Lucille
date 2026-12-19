---
type: Module
title: Repository scan (connections database)
description: lucille.scan -- `lu scan <repo> [--db FILE] [--incremental] [--jobs N] [--suffix-only] [--no-progress] [-v|-vv|-vvv|--debug|--trace] [--heartbeat SECONDS] [--log-file FILE]` discovers COBOL, copybooks, JCL, PL/I, HLASM, REXX and definition members (CSD, BMS, DDL, DBD, PSB) in a repository, extensionless members by content, extracts the connections between them (calls, includes, executes, datasets, SQL tables and statements, files, CICS files, IMS databases and segments, MQ), resolves target names against the scanned files, joins COBOL files to JCL datasets, and writes one SQLite database, rebuilt or updated incrementally.
tags: [scan, connections, sqlite, calls, includes, executes, datasets, sql, files, ims, rexx, incremental, resolution, landparty]
timestamp: 2026-11-24T22:00:00Z
---

# Repository scan (connections database)

`src/lucille/scan/` answers "what connects to what" for a whole checkout and
stores the answer in SQLite (standard library `sqlite3`, no new
dependency). It replaces the LandParty backend's relationship extraction:
the `type` column holds the backend's `RelationshipType` values and the
confidences follow its extractors, so the backend can read the rows as they
are.

```text
lu scan <repo> [--db FILE]               # default ./.lucille/lucille-connections.db, rebuilt
lu scan <repo> [--db FILE] --incremental # re-extract only what changed
lu scan <repo> --jobs N                  # N extraction processes (default: CPUs, max 16)
lu scan <repo> --suffix-only             # skip extensionless members
lu scan <repo> --no-progress             # no percent-complete line on stderr
lu scan <repo> -v                        # log each phase's seconds + the slowest files
lu scan <repo> -vv | --debug             # also every file's time and every debug message
lu scan <repo> -vvv | --trace            # also each file as it starts, each preprocessor call, stacks
lu scan <repo> -v --heartbeat 10         # "still working" lines every 10 s (default 30, 0: none)
lu scan <repo> -v --log-file scan.log    # the log to a file (warnings still on stderr)
```

`-v` logs where a scan's time goes (issue 191, `timing.py`): each phase
(finding files, reading, loading the previous scan, extracting, resolving,
writing the database and each step of the write, storing results and each
results command) with its seconds, the extracted/reused/deleted counts and
the ten slowest files to extract with their share of the summed work.
`-vv`/`--debug` adds every file's time and every `lucille` logger's DEBUG
records (the parsers' too; a worker's own records reach stderr only where
it is forked, so add `--jobs 1` on Windows and macOS). Each line is
`lu scan: <seconds since start> <LEVEL> <logger>: <message>`; a line on a
terminal first clears the progress line. With no flag nothing is set up.
A file whose worker died or ran out of time is named `not timed` with why
(`ScannedFile.seconds` = `timing.UNTIMED`). `--log-file` never writes into
an existing file: `cli._open_log` makes a new, empty, owner-only (0600) file
beside the name and renames it over the name (`os.replace`), then opens it
again and checks it is that file. Only the name changes, so the target of a
link, another name of a hard-linked file, or a log a second scan still
writes keeps every byte. It refuses (exit 2) the scan database or its
`-journal`/`-wal`/`-shm`/`.lock` side files (also through a link, also of a
linked database's real name), any SQLite file by its header, a directory, any
`<db>.*` name, typed or linked to (the next scan sweeps its temporary files),
any name not ending in `.log`, typed or linked to (a new `lucille.toml` or
`MAIN.cbl` would be read by the next scan), any `lucille.toml` or
`pyproject.toml` name at or above the repository that is or leads to the log
(also a link that does not lead anywhere yet), a `.log` file in the
repository when `[cobol.project] extensions` names `.log`, and a log name a
symbolic link in the repository leads to, existing or not (that link would
read the new log as a source). A looping link matches nothing. On Windows a
log another program holds open cannot be replaced (exit 2). When the scan ends the logger levels are put back first; a log file that cannot be written or flushed is one warning on stderr naming no record (`timing._FileHandler`; a broken or closed stderr then is ignored), not a failed scan. While the log is set up the `lucille` logger does not propagate, so a host program's own handlers above it never receive the member names `-v`/`--debug` turn on, and a handler a host already put on `lucille` or `lucille.scan` (as `lucille.mcp` does) is gated to the levels those loggers had before (`timing._HostGate`). A control character in a logged name is written
escaped (one record, one line).

A scan that seems to hang says where it is (issue 203). While the log is
set up, `timing.Heartbeat` (a daemon thread) logs every `--heartbeat`
seconds (`timing.HEARTBEAT_SECONDS`, 30) `still working: <step> (<s>) >
<inner step> (<s>)` (the `timed` blocks open) and up to eight items in
progress, oldest first (`timing.working` / `begin` / `end`, which record
nothing while no heartbeat runs): the JCL member `_prepare` is decoding
(the preprocessors run there, in the scanning process, with no deadline),
each file handed to a worker (`iter_isolated(on_start=...)`) or extracted
here, and each results command with its pid and its own last log line.
Under `-v` the results commands get `LUCILLE_CHILD_LOG` (the scan's level,
`lucille.core.tracing`): each logs on its stderr with the `lucille-log: `
prefix; `results._last_logged` reads the last such line with `os.pread`
(or, on Windows where `os.pread` is absent, by opening an independent read
handle on the named stderr file created by `_open_err_file` and unlinked by
`_close_err_file`) without changing the position the child writes at, `tracing.split` keeps them apart from what the command wrote (so
change-scope's expected exit 1 still needs an empty stderr), `-vv` copies
them into the scan log as `results: <command> | <line>`, and a command
killed at `FILL_TIMEOUT` names its last line in the error; the timeout kills
the command's whole process group/tree (`results._kill_group`, its parser
workers too). `-vvv`/`--trace`
(`tracing.TRACE`, 5) logs each JCL member read, each file as it is
extracted or handed out, every preprocessor call with its seconds (after the line naming the file), and each
heartbeat adds every thread's stack but its own. After extraction `-v`
logs each preprocessor module's calls, seconds, slowest call and file, and
the reads answered from its memo (`timing.log_preprocessors`; this
process's counts only). A forked worker starts with a fresh activity record
(`os.register_at_fork`). `tests/scan/test_issue_203.py`.

While it runs, the command shows how far it has got on stderr
(`lu scan:  45% extracting (340/745 files)`), so a long scan does not
look stuck. Exit 0 when the database was written (files that failed to parse are
recorded, not fatal), 2 for a usage error or a database that cannot be
written. The command prints a short summary: files by kind, the mode
(`rebuild`, `rebuild (<why an incremental scan fell back>)` or
`incremental (N reused, N extracted, N deleted)`), connections by
resolution and by type, how many connections chose among several files
of one name (and how many of those were ties), the failed files, the
database path. Without `--db` the database is `./.lucille/lucille-connections.db`
(`lucille.core.workdir.default_db`: an older version's `./lucille-connections.db`
is moved in first); `scan_repository` makes a `.lucille/` parent and its
`.gitignore` (`workdir.ensure_dir`), also when `lu mock` made the folder first.

`lucille.scan` sits between `mock` and `cobol` in the layers
(`cli > mcp > mock > scan > cobol > (jcl | pl1 | asm | defs) > core` in
`.importlinter`): it reads each language through its `lucille.<lang>.api`
(and `lucille.cobol.ast` for `parse_exec_sql`). Other packages reach it
through `lucille.scan` or `lucille.scan.api` (`scan_repository`, `main`, `ProgressLine`,
`open_metrics_database` and `stale_files`, which `lu docs` reads the database with,
`Connection`, `ScannedFile`, `ScanSummary`, `CONNECTION_TYPES`,
`RESOLUTIONS`, and for entry points `load_graph`, `ScanGraph`,
`find_entry_points`, `EntryPoint`, `build_tree`, `CallTree`, `Node`,
`entry_points_main`, `call_tree_main`, `discover` and `Source` (for `lu init`), and `find_suites`, the `.cut` suites
under a folder, which `change-scope --to` names as the tests to rerun); the `scan-public` contract keeps the rest private.

## Modules

| Module | Role |
|---|---|
| `discover.py` | Files under the repository by suffix (hidden directories skipped): COBOL `.cbl/.cob/.cobol`, copybooks `.cpy/.copy` and DCLGEN `.dcl`, JCL `.jcl/.jc/.job/.proc/.prc`, PL/I `.pli/.pl1`, HLASM `.asm/.hlasm`, HLASM macro and COPY members `.mac/.macro` (language asm, kind `copybook`, named by the member, its rows too even when it holds a CSECT; indexed apart, so only assembler source resolves to them, and left out of COBOL's copybook directories), REXX `.rexx/.rex` (kind `exec`), definitions `.csd/.bms/.ddl/.sql/.dbd/.psb/.gen`. A file with no extension (a PDS member exported as is) is read by `sniff` from its first 16 KiB: JCL (a first line `//` and a JCL statement), REXX (`/* ... REXX`), a COBOL program (IDENTIFICATION / ID DIVISION), an IMS system definition (an `APPLCTN` macro: language `defs`), assembler (a CSECT/START/DSECT/AMODE/RMODE label, or three or more typical operations), PL/I (`name: PROC`), a copybook (mostly data description entries); anything else, or a file with a NUL byte, is skipped. `--suffix-only` (`sniff_extensionless=False`) turns this off. Bytes are decoded by `discover.decode`, which is `lucille.core.source_io.decode_source` (BOM, UTF-8, EBCDIC, cp1252, latin-1). `discover` and `Source` are exported through `lucille.scan.api` for `lu init`. |
| `cobol.py` | Programs: `parse_cobol_with_expansion` (copybook directories = every directory holding a scanned copybook, searched nearest the program first, `nearest.nearest_dirs`; falls back to `parse_cobol`; a program whose members did not all expand is `partial` with the reason in `error`: a member not found, an expansion that raised, or COPY statements with no copybook in the scan at all, precompiler members such as SQLCA excepted), CALL / CICS LINK/XCTL/LOAD / COPY / SQL INCLUDE, ENTRY, then the SQL, file, CICS file and IMS rows below, each attributed to the program unit holding it. Copybooks: their nested COPYs only. |
| `cobol_screens.py` | `screen_connections(nodes, unit_at, resolve)`: a CICS program's screens and next transactions. `EXEC CICS SEND MAP` / `RECEIVE MAP` -> `sends_map` / `receives_map` to the mapset (MAPSET, else the MAP name, as CICS defaults it; `maps` in the detail); `RETURN TRANSID` / `START TRANSID` -> `starts_transaction`. `SEND TEXT`, `SEND CONTROL` and a `RECEIVE INTO` with no MAP make no row. A data name is traced like a dynamic CALL (`_Units.resolve_ids`: `_resolve_variable` keeping all-digit values, since a transaction id may be one). One row per unit, type, command, target kind and target (a data name and a literal of one name stay two rows), `lines` listing every statement. |
| `cobol_sql.py` | EXEC SQL rows from `lucille.cobol.api.sql_fact` (verb, tables, written tables, cursor, prepared statement, host variables; shared with the CRUD matrix), plus its own DDL / CALL / CONNECT patterns, `parse_exec_sql` for PL/I and assembler statement text; the database (schema qualifier) rows. |
| `cobol_data.py` | SELECT/ASSIGN plus the OPEN/SORT/MERGE modes and file I/O operations of `lucille.cobol.api.file_io_facts`, `EXEC CICS READ/WRITE/...` FILE / DATASET names from `cics_file_fact`, `IMSSegmentAnalyzer` DL/I calls (given the wrapper programs `[wrappers.NAME]` of `lucille.toml` declares, `lucille.core.wrappers`: `runner._load_wrappers` reads the config at or above the scanned root into `_Inputs.wrappers`; a `calls` row to a wrapper carries `wraps`, `is_wrapper` and `system_type`, and is `system` when no scanned file answers to it; a config that cannot be read costs only the wrappers, `scan_runs` detail `wrappers_error`, and the closing report says so; `detail.wrappers` lists the ones read), MQ detail on MQ interface calls. CICS rows are one per unit, command (or direction) and target; when several statements make one row, its `lines` detail lists each statement's line (`merge_lines`), and its `records` (the `INTO` / `FROM` items) and `keys` (the `RIDFLD` items) every statement's, as the program spells them (`_cics_operands`; `lu testdata` links keys with them). |
| `pl1.py` | `lucille.pl1`: CALL, FETCH, %INCLUDE, ENTRY, PLITDLI segment arguments, EXEC SQL tables. The parser reads no EXEC CICS and no file I/O, so `text_rows` reads both from the text (comments and string contents blanked): `EXEC CICS LINK / XCTL / LOAD PROGRAM(...)` is a `calls` row (0.9 a literal, 0.3 `unresolved` a variable; `cics_command`), an `EXEC CICS` file command with a literal `FILE` / `DATASET` a `reads_file` / `writes_file` row on a `cics_file` (0.8), and `READ` / `GET` and `WRITE` / `REWRITE` / `DELETE` / `LOCATE` / `PUT` with `FILE(name)` one `reads_file` / `writes_file` row per file and direction (`file`, 0.85, `internal`; `ddname`, `pl1_file_name`, `operations`; SYSPRINT and SYSIN left out); the statement may follow `THEN`, `ELSE`, `DO`, a label or an `ON condition` (a one-statement ON-unit: `ON ENDFILE(IN) PUT FILE(OUT) ...`). These PL/I files are not joined to a job's DDs. |
| `asm.py` | `lucille.asm` dependencies (CALL/LINK/XCTL/LOAD, COPY, DSN), EXTRN/WXTRN/V-constants (a `DC V(X)` and the literal of `L 15,=V(X)`, the usual way assembler calls a program; the text of a quoted constant such as `=C'=V(X) Y'` is data, masked before the operand field is cut at its first blank; `=VL4(X)`, `=VD(X)` and a list `=V(X,Y)` are read too, an `MNOTE` operand is not; a symbol is up to 63 characters and may start with `_`), ENTRY, EXEC SQL tables. Its names are the program name (first CSECT) and the member name; its other CSECTs go to `defines["csect"]`, which a CALL resolves to only when no program, entry or member has the name. A call to one of its own CSECTs resolves to the file itself (`local_csect`). |
| `rexx.py` | REXX execs, read by its own tokenizer (strings, nested comments, continuation commas, clauses, labels): CALL and function calls that name no label and no built-in; host commands by environment (`ADDRESS env`, default TSO) from their literal text, a variable the exec assigns one string expression standing for that text: TSO CALL / EXEC / `%name` / SUBMIT / ALLOCATE, LINKMVS / LINKPGM / ATTCHMVS / ATTCHPGM / LINK / ATTACH, ISPEXEC SELECT PGM() / CMD(), DSNREXX EXECSQL and CONNECT (and, in an exec using DSNREXX, SQL strings assigned to variables). |
| `defs.py` | `lucille.defs`: CSD TRANSACTION -> program, CSD FILE -> dataset (`DEFINE` and `USERDEFINE` alike, #436), DDL VIEW/ALIAS -> table, PSB -> DBD and segments. Every definition member also *defines* names (tables, views, DBDs, maps, transactions) that `resolve.py` resolves to it. HLASM files that are BMS/DBD/PSB macros are read as definitions. An IMS system definition (an `APPLCTN` macro, `defs_api.looks_like_ims_system_definition`; file kind `imsgen`, from `.asm`, `.gen` or no suffix) gives `executes` from each `TRANSACT` code (source kind `ims_transaction`) to the program its `APPLCTN` names, and from an `APPLCTN` with no code (source kind `ims_application`) to its program; `detail.region` is `MPP`, `IFP` or `BMP` (`parse_ims_applications`). |
| `jcl.py` | Jobs and PROC members (`detect_file_type_from_content`; a DD-only fragment is a `member`). `lucille.jcl.api.parse_jcl_recovering` turns each statement the parser rejects into a comment (line numbers kept) and parses again, up to 50 times, so one bad card costs only itself; the member is then `partial` with the first error. PROCs expand with `explode_job` through a `lucille.jcl.api.ChainedProcLoader` (`missing=True`) that tries in-stream, then the scanned members (a name several members answer to: the one nearest the job, `runner.procs_for`), then `lucille.jcl`'s bundled IBM PROCs, and expands a PROC found nowhere to nothing so the rest of the job still expands. A PROC member is expanded inside a one-step wrapper job so its symbolic parameters take their defaults; a member without a PROC statement (optional in a cataloged procedure library) is given one, named after the member (or `ZLPROC` when the file name is no JCL name), and its lines keep their numbers. Steps inside IF/THEN/ELSE blocks count everywhere. A job step that runs DFHCSDUP with an in-stream `SYSIN` (CICS GenApp's `cdef12x.jcl`) is read as a CSD member too (`_instream_csd`, `defs.extract_definitions`): its `transaction` and `cics_file` rows, at their lines in the job and with the step in the detail, and their names in the job file's `defines` (a DFHCSDUP step a PROC brings is not read). Rows whose `source_kind` is not `job`/`proc` are no steps: the dataset pass (`datasets._index_jcl`) and a job's call tree (`call_tree`, also when another tree reaches the job file) leave them out. An unnamed step, or one repeating an earlier step's name, is named `@<line>` / `<name>@<line>`, so its rows, PROC expansion and dataset join stay its own. A PROC member is named by its member name (how a procedure library finds it); a different PROC statement label is a further name, and the member is expanded as `ZLPROC`, so a step calling the label (a statement copied from another member) reaches that member rather than itself; the scan's PROC map holds every member name before any label. Symbols nothing defines stay as written (`&SYSUID..LOAD`, not `TESTUSER.LOAD` or `.LOAD`): `explode_job` gets a system symbol provider answering each with itself, and a PROC's null defaults (`HLQ=`, `SYS2=`) stand as a marker during expansion (so the default still outranks a SET or the calling PROC's value) and are substituted after it: in a program, PARM or other parameter by the null string, in a dataset name only where the name stays valid (`IMS.&SYS2.PROCLIB` reads `IMS.PROCLIB`; `&HLQ..CBL` and `LIB(&MEM)` keep the symbol rather than become `.CBL` or `LIB()`). The JOBLIB concatenation's datasets are rows of the job (`job_level`). `EXEC PGM=*.STEP.DD` runs the module an earlier step's DD names: an `executes` of its member (`program_ref`, `ddname`, `dataset`), a `depends_on_dataset` on the library when the DD names no literal member, the reference itself (left `unresolved`) when no earlier step has that DD; a job's earlier steps include those its PROC calls expanded (`*.S1.LKED.SYSLMOD`). Inside an expanded PROC `STEP` is first a step of the same invocation; elsewhere the path names a step exactly (a job's `*.LKED.SYSLMOD` is its own LKED, never a PROC's `S1.LKED`). A library reached that way that is temporary (`&&GOSET`) has `temporary`. `extract_job` marks job-internal scratch DD rows (from `lucille.jcl.api.scratch_dds` on the exploded job plus any missing-PROC steps, keyed via `jcl_datasets.dd_labels`) with `detail["scratch"] = True`. |
| `jcl_datasets.py` | The dataset rows of a step's DDs, walking `lucille.jcl.api.dataset_dds(step)` via `dd_labels(step, step_name)` (shared with `jcl._mark_scratch`) so qualified `//PROCSTEP.DD` overrides and their concatenations on an unexpanded EXEC PROC step go through the same path (`detail["step"] = STEP.PROCSTEP`, bare `ddname`, control-card `reads_file` by bare `ddname`; `creates_dataset` / `depends_on_dataset` by DISP -- omitted DISP defaults to `NEW` as z/OS does, producing `creates_dataset` with `disp_defaulted: true`, except on an unexpanded EXEC PROC step whose DD overrides inherit the PROC DD's DISP and stay `depends_on_dataset` with `disp_inherited: true`; `DD DUMMY,DSN=...` produces no row via `DDStatement.is_dummy`; with `gdg_base` and `generation` from `lucille.jcl.api.gdg_reference` when the DSN codes a relative or absolute GDG generation, copied onto derived `COBOL_DATASET_*` rows in `datasets.py` along with truthy `disp` / `disp_defaulted` / `scratch`, structural DD dataset-type hints `dsorg`, `dsntype`, `recorg`, `amp`, and `dir_blocks` from `_dd_type_hints`, the SYSIN / SYSTSIN `reads_file`; `utility_output_dds`: the detail of a DD a utility writes whatever its DISP carries `written_by`: a sort's `SORTOUT` / `SORTOFnn`, IEBGENER / ICEGENER `SYSUT2`, the DD of an IDCAMS `REPRO OUTFILE(dd)` from `lucille.jcl.api.idcams_command_uses`; `idcams_named_rows`: a `names_dataset` row for each dataset an IDCAMS step names only in its control cards, `DEFINE` name, `DELETE` entry, `REPRO INDATASET` / `OUTDATASET`, `ALTER`, `LISTCAT ENTRIES`, `PRINT` / `VERIFY`, with `command`, `use` = `define` / `delete` / `update` / `read` / `write` and `step` in its detail; a `DEFINE AIX` row and a `DEFINE PATH` row, the path's own since lineage counts no path as a dataset, also carry `relate`, what it stands over, from `lucille.jcl.api.idcams_relations`, a `DEFINE AIX` row its `keys` `[length, offset]` and `unique`, from `idcams_aix_keys`, and a `DEFINE GDG` row its `gdg` dict `{limit, empty, scratch}` from `idcams_gdg_definitions`; `iehprogm_named_rows` emits `names_dataset` rows with `command = "IEHPROGM BLDG"`, `use = "define"` and `gdg` from `iehprogm_gdg_indexes`) and the backend's DD dataset-name heuristic (`creates_file` / `accesses_file`). The DISP status is read with `lucille.jcl.api.effective_disposition` (while `metrics._touch_mode` reads the stored `disp`). |
| `nearest.py` | Nearest-first order: when several files answer to a name, the file asking (`same_file`), then its directory (`same_directory`), then the most shared leading directories and the fewest directories below them (`nearest`), then the first by path (`tie`). Used by resolution, the copybook search order and PROC expansion. |
| `datasets.py` | The whole-scan pass `COBOL_DATASET_READS` / `COBOL_DATASET_WRITES` (below); `_lookup` copies `gdg_base`, `generation`, and truthy `disp` / `disp_defaulted` / `scratch` from each bound JCL DD row onto its derived row. |
| `resolve.py` | Target name to scanned file, by target kind (program -> COBOL PROGRAM-IDs, ENTRY names and member names, PL/I and HLASM members, the standard IMS / LE entry names `DLITCBL`, `DLITPLI`, `DLITASM`, `CEESTART`, `PLISTART` excepted; copybook -> copybooks (assembler source: its `.mac` members first, under the index kind `copybook:asm`; COBOL never reaches those), else the BMS source defining that mapset (the symbolic map BMS generates; `bms_symbolic_map`; a CSD's DEFINE MAPSET is no source); proc -> PROC member names, else PROC statement labels; include -> JCL members; exec -> REXX execs, else programs (a compiled external routine); job -> jobs; table/view/dbd/transaction -> the definition member defining it, by exact name or last qualifier; a `reads_table` whose target is a defined view becomes `uses_view`; a program name no file has may be an assembler CSECT). Several candidates: the one nearest the source file (`nearest.py`; a contained program is its own file), all listed nearest first in `detail.candidates`, with `detail.candidate_choice` saying how the first was chosen. A `mapset` target takes a BMS source before a CSD's `DEFINE MAPSET` (which only names the load module). A table, view, CICS file, DBD, IMS segment or transaction nothing scanned defines is `external` (it lives in the catalog, CSD or DBD library, as the backend counts it); a program, copybook, PROC, exec or job nothing answers to is `unresolved`, a gap. A row marked `speculative` (a possible value of a REXX SUBMIT) is dropped unless it resolves. |
| `systems.py` | Names that resolve to the system: the IMS, CICS, MQ and DB2 interface routines and the IBM and vendor utilities (both lists from the backend, plus the REXX and z/OS UNIX runners IRXJCL, IRXEXEC, BPXBATCH, BPXBATSL, BPXBATA2 and the catalog search IGGCSI00), any other name with a prefix IBM reserves for a product, when the repository does not define it (`SYSTEM_PREFIXES`: DFH and EYU are CICS, DSN DB2, DFS IMS, CSQ MQ; IEB, IEH, IEF, IDC, IKJ, IGY, IEW, IRX, BPX, ASMA, CEE, EQA, IGG, HEW, IKF utilities: DFHCSDUP, DFHSIP, EYU9XDUT, DSNTIAUL...) and z/OS FTP and the WSim programs (`SYSTEM_NAMED`); a row resolved by its prefix alone carries `detail.system_prefix`, the TSO/E external functions a REXX exec calls (OUTTRAP, LISTDSI, SYSDSN, ...), and the DB2 catalog tables (`SYSIBM.`, `SYSCAT.`, `SYSSTAT.`, `SYSTOOLS.`). Copybooks and PROCs too (`copybook_system_type`, `proc_system_type`: DFHAID, DFHBMSCA, CMQV, CEEDAYS), CMQ being MQ as CSQ is; SQLCA and SQLDA are DB2. Only a name no scanned file answers to gets there. |
| `rules.py` | Business rules and complexity of a COBOL program from the parse `cobol.extract_program` already did: `BusinessRuleExtractor` (lines stamped back to the files on disk with `stamp_report_origins`) and `ComplexityAnalyzer`. `plain_rules` words each validation as the message it shows (a `MOVE` or `STRING` of a literal of two words or more, a doubled quote read as one, or `SET` of a condition name, any of several targets, whose one value is such a literal, in its branches or the rules nested in them down to `MESSAGE_DEPTH`; a `STRING` that starts with a field reads "This field ..."; all capitals put in sentence case), else the condition or formula; dead code left out, the same sentence once. `program_rules(result, rel)` -> `{rules, counts, complexity}` on `ScannedFile.rules` (kept in `extract_json`, so an incremental scan reuses it), `{}` without an AST or when an analyzer fails (debug log). |
| `store.py` | The schema, the `connections_all` view, the previous scan's stored extraction (opened read-only through a percent-encoded `file:` URI, so `#`, `?` or `%` in the path are read as path), and the write: a fresh database in a temporary file beside it unique to the scan (`<db>.<random>.tmp`), renamed over `<db>` once complete (removed if the write fails). Two scans of one database never share the temporary file; one left by a killed scan is removed by the next scan of that database (`lock.py`). |
| `runner.py` | `scan_repository(repo, db, incremental=False, jobs=None, sniff_extensionless=True)`: discover, hash every file (only JCL text stays in memory; `_Inputs` is what workers receive, `_Context` adds the incremental state), extract or reuse each file (an exception marks the file `error`, the scan goes on), resolve, the dataset pass, store. |
| `context.py` | The incremental-scan `context` of a file: the fingerprint of every file its extraction could read (below). |
| `progress.py` | The percent-complete line: `scan_repository(progress=...)` calls back with `(phase, done, total)` (`discover`, `read`, `extract` once per file as each finishes, with reused files counted done at once, `resolve`, `write`); `ProgressLine` turns that into one overall percentage on stderr (phases weighted, extraction 84 % of it), rewritten in place on a terminal (at most every 0.1 s) and one line per ten percent elsewhere. |
| `cli.py` | The command line, the progress line (`--no-progress` turns it off), the `-v`/`--debug`/`--log-file` log and the summary. |
| `timing.py` | `lu scan -v`: `timed(logger, label)` logs a block's seconds (INFO; its start at DEBUG; a failure as `failed after`), `log_slowest(files)` the extraction times that come back on `ScannedFile.seconds` (measured in `scan_file`, in the worker; not stored; 0 when reused), `configure(level, ..., heartbeat=30)` the stderr or file handler on the `lucille` logger (at INFO only `lucille.scan` passes, the rest at WARNING) and the `Heartbeat`, `level_for(verbose, debug, trace)`, `working`/`begin`/`end`/`snapshot` (what the heartbeat names) and `log_preprocessors`. `ProgressLine.clear()` takes the in-place line away before a log line. `results._Fill` logs each results command as "done within" its seconds (they run side by side and are waited for in turn), keyed by the process object. |
| `traits.py` | How a COBOL program is started, recorded on its file (`files.traits_json`, kept in `extract_json`): `cics` (its EXEC CICS commands, the quoted 1-4 character `RETURN` / `START TRANSID` literals, `pseudo_conversational`), `ims` (an unqualified `GU` / `GN` and an unqualified `ISRT` / `PURG` on the first USING operand of an entry, the I/O PCB: it converses with IMS/TM; DL/I batch, whose first PCB is a database PCB, never sends an unqualified ISRT), `mq` (`MQGET`, `MQCB` + `MQCTL` or `MQSUB`: it consumes a queue). From the opening paragraph (`opening`: `PROCEDURE DIVISION` to the second paragraph, comments left out): `cics.startup` (CICS start-up code: an IF/WHEN/EVALUATE testing EIBCALEN or DFHCOMMAREA, `receive`, `return_transid`; a HANDLE ABEND or MOVE DFHCOMMAREA is none; DECLARATIVES skipped; free format read) and `entries` (its `ENTRY 'name'` statements). Only the traits a program has; a trait that raises costs only the traits. |
| `entry_points.py` | `load_graph(con)` reads a database into a `ScanGraph` (files with traits, connections by source; a database without `traits_json` reads without traits); `find_entry_points(graph)` lists the `EntryPoint`s (below). |
| `call_tree.py` | `build_tree(graph, entry, depth=50)` -> `CallTree` (`root` `Node`s, `summary()`, `to_dict()`): the walk below. A unit's own names and statements (`subroutine`, cursor and SQL statement rows, `file_io_manifest`) and its screens and next transactions (`sends_map`, `receives_map`, `starts_transaction`) are left out of a tree (`_SKIPPED`). Each node reads its rows through `ScanGraph.out_for_job(file_id, job, _JOB_DATASETS)`, which drops dataset rows bound to another job without walking them (quadratic in jobs before, #197). |
| `map_cli.py` | `lu entry-points` and `lu call-tree` (below); `_scan_first` passes `store_results=True` so fresh auto-scans populate `data_items` and `field_flows` for `lu testdata`, `lu docs` and `lu metrics`, and removes the new DB and reports the error if result-table storage fails. An existing directory named as `--db` is refused before any scan (exit 2: a usage error). |
| `measures.py` | What extraction measures of one file, kept on `ScannedFile.measures` (and in `extract_json`, so an incremental scan reuses it). `text_measures`: every file's `bytes`, `lines`, `code_lines`, `comment_lines` (told apart for COBOL, JCL, assembler) and `tokens`, an estimate (`estimate_tokens`: a token per four characters of a word, per two of punctuation, per line break; no tokenizer is bundled). `program_measures` (a COBOL program with an AST): `statements`, `max_nesting`, `gotos`, `alters`, `extended_complexity`, the dead paragraphs (`DeadCodeAnalyzer`) and the program's own unused fields (`UnusedVariableAnalyzer`, origins stamped; every one, `program_code` lists the first `NAMES_KEPT`), `unused_in_copybooks`, and per copybook member the fields it names (`copy_fields`) or only reaches through a group it names (`copy_groups`). `copybook_fields`: the data items a copybook's text declares (levels 01-49 and 77, no FILLER). |
| `metrics.py` | `write_metrics(con, files, repo_root)`, run by `store` after the flows, inside a savepoint (a failure stores no metric, keeps the rest; `ScanSummary.metrics_error`, the summary prints `metrics: not stored (...)`): the tables under "Metrics" below. Blast radius is a bit-set closure over the reversed `calls` / `includes` / `executes` rows (`closure`, cycles included), so it costs one pass, not a walk per file. Schema 11 adds `dataset_touches.generation` (relative or absolute GDG generation, `''` for whole dataset), `dataset_touches.mode = 'define'` for GDG base definitions (counted in `jobs` only, not read/write steps), and `dataset_metrics.gdg` / `gdg_limit` (first definition by `(path, line)` wins). `metrics_cli.py` prints `(dataset, GDG, LIMIT N)` and per-touch generations (`(0)`, `(all generations)`, `(G0001V00)`) and emits `gdg`, `gdg_limit` and `generation` in JSON. |
| `mock_results.py` | `test_status` rows: every `.cut` suite under the repository (hidden directories skipped), paired to its program by the name up to the first dot (the nearest among namesakes), its `TESTCASE` count, and the last run and mutation results `lu mock` left in `.lucille/<suite>.{run,mutation,inputs}.json`, read as plain JSON (the scan imports nothing of `lucille.mock`). Read on every scan. |
| `summaries.py` | `risk_rows` (the score, its level and plain reasons) and `summary_rows` (a few sentences per program, exec and job, with their token cost), both from the stored rows. A CICS program's summary names the mapsets it sends or receives (resolved rows only: "Shows mapset X.") and the transactions it starts next other than its own ("Starts transaction Y next."; its own is the pseudo-conversation). A job's step count is its `executes` rows' distinct steps (a step naming no dataset counts), and its reads and writes follow `dataset_touches.mode` (`update` is both). |
| `findings.py` | `lint_findings` and `unused_code` ("Lint findings and unused code" below): `cobol_lint(result, rel, abs_path, text)`, run by `cobol.extract_program` on the parse it already made (`measures["lint"]`), and `jcl_lint(job, text, rel, skipped, validate=)`, run by `jcl.extract_job` (validated) / `extract_proc` before step names are made unique (`JclExtract.lint`); `lint_rows` and `unused_rows`, written by `metrics.write_metrics` in its savepoint. |
| `metrics_cli.py` | `lu metrics` (below). |
| `reachability.py` | Which programs the stored entry points reach, read from `entry_points` and `entry_point_members` (no graph walk, so call cycles cost nothing): `has_flow_tables(con)` (the three flow objects exist) and `has_flows(con)` (they exist and hold at least one entry point; a pre-flows database is False, and so are empty tables: a scan that found no entry point and one whose flows write failed and rolled back look the same, since `flows_error` is not stored, so `lu metrics --unreachable` says the database holds no entry point instead of listing every program, and asks for a new scan only when the tables are missing), `unreachable(con)` (program files, `files.kind IN PROGRAM_KINDS` = `('program', 'exec')` as `program_overview`, that no entry point reaches and none is defined in, by path) and `reached_by(con, file_id)` (the entry points whose tree reaches the file or that the file defines, by kind, name, path); both answer `[]` without flows. `lu metrics` reads it. |
| `lock.py` | One scan of a database at a time (2026-12-14): `held(db)` takes an exclusive OS lock on `<db>.lock` (`fcntl.flock`, `msvcrt.locking` on Windows) around the whole of `runner.scan_repository`, so `lu scan`, the floorplan's live refresh and `lu mock`'s linked inputs take turns on one database (the second says once on stderr that it waits) and none throws away what another stored meanwhile. The OS drops the lock when its holder dies, however it dies: a child forked while it is held (a scan worker under fork) closes its copy (`os.register_at_fork`; the descriptor is tracked from the moment the lock file opens, so a fork while a scan still waits for the lock is covered too, and a fork in the instant between `os.open` and that tracking finds the copy by the file's identity under `/dev/fd` (where that cannot be listed, every descriptor below the descriptor limit, which `open` never reaches); no lock is taken around a fork), so a busy worker does not keep it after the parent's SIGKILL. While held, `leftovers(db)` (mkstemp's `<db>.<8 chars>.tmp` and its `-journal`/`-wal`/`-shm`, nothing else) are a dead scan's and are deleted. A nested scan of the same database in the thread holding its lock does not wait for itself, while another thread waits like another process; a file system with no locks scans unlocked and deletes nothing. The lock file stays. A scan waiting on a lock file that is renamed over or deleted opens the one now at that name (`_acquire`), and a database named `*.lock` is refused (`OSError`, `lu scan` exit 2), since its own write could replace another database's lock file. A scan stopped by Ctrl+C, SIGTERM or SIGHUP removes its own temporary on the way out (`lucille.core.interrupt`), and `results.fill` kills the `lu cobol analyze` commands still running (`_stop_all`: SIGTERM, which the command turns into a clean exit stopping its own parser workers, then SIGKILL to the command's whole process group after 5 s, its parser workers with it (each command starts in a session of its own on POSIX, inside `interrupt.deferred()` so a Ctrl+C cannot fall between its start and its record; on Windows, with no SIGTERM, the command's process tree is killed at once with `taskkill /F /T`); over `_Fill.running`, which each command joins as soon as it starts, so a stop during start-up finds it too) so nothing writes into the database after the scan is gone. `tests/scan/test_scan_interrupted.py`. |
| `results.py` | Each COBOL program's analysis results, stored by `lu scan` ("Stored results" below): `SCHEMA` (`file_results`, `data_items`, `field_flows`, and the scope tables `scope_files`, `scope_names`, `field_declarations`, `field_references`, `statements`, `statement_operands`, `program_dd_uses`), `carry(con, previous)`, `fill(root, db)`, `write_tables(db, root)`. The fill passes copybook folders as `--copybook-path=DIR` when they fit in `_COPYBOOK_ARGV_LIMIT` (8192 characters), else writes a temporary `lucille.toml` with the same settings and every folder as `copybook_path` and passes `--config=FILE`, removed when the fill ends; its timeout kills the command's whole process group/tree (`_kill_group`); `_last_logged` reads the stderr tail without changing the child's write offset. |
| `flows.py` | `write_flows(con)`, run by `store` after the connections are written: finds every entry point, walks its tree and stores both (`entry_points`, `flow_nodes`, view `entry_point_members`, below); returns the counts by kind, which `ScanSummary.entry_points` carries and the summary prints (`entry points: N (batch_job ...)`). A failure there (inside a savepoint) stores no flow, keeps the files and connections and prints `entry points: not stored (<error>)` (`ScanSummary.flows_error`). |
| `testdata/` | Cohesive key-linked test-data planning and generation (`plan.py`, `match.py`, `build.py`), promoted from `lucille.workspace.testdata` and re-exported through `lucille.scan.api` (`load_testdata_plan`, `build_testdata`, `match_testdata_keys`, `MockDataError`, `program_records`) so both `lu testdata` and `lu mock app init` share key-linked generation while keeping `mock` and `workspace` independent. `build_testdata` supports both `Charset.EBCDIC` (default for `lu testdata`) and `Charset.ASCII` (for `lu mock app`); its PII mask spares the fields of the links that were applied (`Result.links`), not of every planned one. A field moved to a numeric item gets digits (`use_digits`), keeps them through the mask, and loses the claim (a note instead) when a link gives it letters (`_check_digits`). `tests/scan/test_scan_testdata_cics.py` scans the same CICS checkout in UTF-8 and in cp037 and gets the same AIX relations and links. `plan.alternate_paths(con)` (2026-12-06; `Plan.paths`, `AlternatePath(dataset, base, offset, length, unique)`, exported as `TestdataAlternatePath`) joins each PATH's `relate` to its AIX's `keys`; `build.link(..., paths)` gives the field at a path's key (`_alternate_columns`) each value once while they last (`_distinct_first`), and `match.match_keys(..., kept)` / `_rebuild(..., kept)` never cut a feed holding such a column (`_copy(..., kept)` holds such a column like a settled one, so a whole key drawn from one file keeps each record's value): the other feeds share `budget / fixed`, and a key the kept feeds alone overfill is left as it was. A READ through a non-unique path that finds two records answers DUPKEY. The planner's IDCAMS loads (`plan._loads`) read a step's cards without its `//*` comment cards. A layout comes from a file its reader reads the dataset through, links join only datasets one job step binds together, a record shorter than its recorded key is skipped, and `match.py` never rewrites a column (nor does `build._share`) when that could give two records one key or undo an earlier match (detail in `.okf/workspace/index.md`, testdata). |

## Schema

`PRAGMA user_version = 12` (12 added `data_relations` for store-to-store dataflow lineage; 11 added `dataset_touches.generation` and `dataset_metrics.gdg` / `gdg_limit`, `EXTRACT_VERSION = 15` re-extracted JCL with GDG details, and `EXTRACT_VERSION = 16`/`17` re-extracted JCL so omitted-DISP DDs become `creates_dataset` with `disp_defaulted` and `DD DUMMY,DSN=...` produces no row, and `EXTRACT_VERSION = 18` re-extracts JCL so qualified overrides on unexpanded PROC calls emit dataset rows (`step = STEP.PROCSTEP`, `disp_inherited` when no DISP), and `EXTRACT_VERSION = 19` re-extracts JCL to mark job-internal scratch DDs (`scratch: true`, from `scratch_dds`), and `EXTRACT_VERSION = 20` re-extracts assembler (library macros, form-feed line numbers), COBOL `++INCLUDE` / `-INC` and inactive `>>IF` COPY, and PL/I `EXEC SQL INCLUDE`; 10 added `lint_findings` and `unused_code`,
"Lint findings and unused code" below; 9 added `data_items.picture`; 6 added
the stored results, below; 3 added `files.traits_json`, `entry_points`,
`flow_nodes` and `entry_point_members`; 4 added `business_rules` and
`program_metrics`; 5 added the metrics tables of "Metrics" below; a
database of another version makes `--incremental` rebuild).

* `scans(id, repo_root, mode, started_at, finished_at, lucille_version,
  detail_json)` -- `mode` is `rebuild` or `incremental`; `detail_json` holds
  `reused`, `extracted`, `deleted` and, for a requested incremental scan,
  `requested` and the `fallback` reason. A rebuild keeps one row; each
  incremental scan appends one.
* `files(id, path, language, kind, name, sha256, mtime, parse_status, error,
  names_json, defines_json, context, extract_json, traits_json)` -- `path` relative to the
  repository, `/`-separated; `language` cobol, jcl, pl1, asm, rexx, defs; `kind`
  program, copybook, job, proc, member, exec, or the definition kind (csd, bms,
  ddl, dbd, psb); `name` the PROGRAM-ID, job, PROC or definition name (else
  the member name); `parse_status` `ok`, `partial` (parsed with errors, or
  PROC expansion failed), `error` (nothing parsed; `error` says why),
  `not_parsed` (a definition file of no known kind). `names_json` /
  `defines_json` are the names resolution matches; `context` and
  `extract_json` are what an incremental scan reuses; `traits_json` is a
  COBOL program's `cics` / `ims` / `mq` traits (`traits.py`), `{}` else.
* `connections(id, source_file_id, source_name, source_kind, type,
  target_name, target_kind, target_file_id, resolution, confidence, line,
  detail_json, derived)` -- indexes on `source_file_id`, `target_name`,
  `type`. `target_file_id` is set exactly when `resolution` is `resolved`.
  `derived` = 1 for rows of a whole-scan pass. `target_file_id` is indexed
  too (the inverse half of `connections_all` filters on it).
* `entry_points(id, kind, name, file_id, programs_json, detail_json)` --
  every entry point (`flows.py`, kinds below); `file_id` the job, CSD or
  program file that defines it.
* `flow_nodes(id, entry_point_id, parent_id, depth, name, kind, via,
  file_id, resolution, seen, category, detail_json)` -- each entry point's
  call tree in depth-first order (root: depth 0, no parent, no category);
  `file_id` the scanned file a node stands for (None for a leaf), `seen` 1
  for a file walked earlier in the same tree, `category` its
  `CallTree.summary()` group. Indexed on `entry_point_id` and `file_id`.
* `copy_members(sha256, members_json)` -- for each copybook content the
  scan's COPY searches looked into, the members it names in turn: a cache
  for the next incremental scan (below), added within version 3.
* `business_rules(id, file_id, seq, kind, text, source, line, paragraph,
  copybook)` -- each COBOL program's validations and calculations
  (`rules.py`), in the order listed (`seq`: validations, then
  calculations, by line). `text` one plain sentence: the message a
  validation shows (`source` `message`), else "Checks <condition>" /
  "Calculates <formula>" (`source` `code`); `line` in the file on disk,
  `paragraph` the procedure, `copybook` the member it sits in (`''` in
  the program). Indexed on `file_id`.
* `program_metrics(file_id, validations, calculations, decisions,
  max_complexity, total_complexity, paragraphs, worst_paragraph)` -- one row
  per COBOL program the analyzers read: rule counts outside dead code
  (decisions counted, not listed) and cyclomatic complexity.
* view `entry_point_members` -- the distinct `(entry_point_id, category,
  name, file_id)` of each tree, the root and its mentions left out: what an
  entry point reaches, and by `file_id` / `name` which entry points reach a
  program, copybook, dataset or table.
* view `connections_all` -- every row of `connections` (`inverse = 0`) plus,
  for each `calls`, `includes`, `executes` and `subroutine` row, its inverse
  (`called_by`, `included_by`, `executed_by`, `main_program`; source and
  target swapped, `inverse = 1`). Inverse rows are never stored.

`resolution`: `resolved` (a scanned file), `internal` (inside the source
file: an ENTRY point, a COBOL file name), `system` (an interface routine,
a utility, SQLCA/SQLDA, a DB2 subsystem, a DB2 catalog table, a TSO/E
function, a name with an IBM product prefix), `builtin_proc` (a PROC
`lucille.jcl` bundles, e.g. IMSBATCH), `external` (a dataset, a database, a
table, view, CICS file, DBD, IMS segment or transaction: nothing scanned
defines it) or `unresolved` (a program, copybook, PROC, exec, job or
variable nothing answers to). Unresolved rows are kept.

## Connections

| Source | type | target_kind | confidence | detail |
|---|---|---|---|---|
| static `CALL 'X'` (COBOL, PL/I) | `calls` | program | 0.9 | `is_dynamic: false`; interface routines add `is_system_interface`, `system_type`; MQ calls add `mq_api`, `operation_category` |
| dynamic `CALL WS-X`, each value it can take | `calls` | program | 0.7 | `is_dynamic`, `variable_name`, `is_multi_target`, `possible_values_incomplete` |
| dynamic CALL with no value found | `calls` | variable (the data name) | 0.3 | `resolution_status: unresolved_dynamic` |
| `EXEC CICS LINK/XCTL/LOAD PROGRAM('X')` | `calls` | program | 0.85 (literal), 0.7 / 0.3 as dynamic CALL | `cics_command`, `interface: CICS`, `lines` (several statements) |
| HLASM CALL/LINK/XCTL/LOAD/ATTACH; CICS/IMS/MQ interface; z/OS service; EXTRN/WXTRN/V-con | `calls` | program | 0.9; 0.85; 0.75 (`system`); 0.6 | `dep_type`, `command`, `system_type`, `reference` |
| HLASM EXEC SQL | `accesses_database` | database (`DB2`) | 0.8 | |
| PL/I FETCH; an entry variable nothing resolves | `calls` | program | 0.9; 0.3 | `fetch` |
| `ENTRY 'X'` (COBOL, PL/I, HLASM) | `subroutine` | entry | 0.95 | `internal` |
| `COPY X`, `EXEC SQL INCLUDE X`, `%INCLUDE`, HLASM COPY | `includes` | copybook | 0.95 | `sql_include`, `library`, `precompiler_supplied` |
| EXEC SQL SELECT / INSERT, UPDATE, DELETE, MERGE, TRUNCATE / CREATE, ALTER / DROP (COBOL, PL/I, HLASM) | `reads_table` / `writes_table` / `creates_table` / `drops_table` (`uses_view` when a scanned DDL defines it as a view) | table | 0.85 | `operation`, `statement_type`, `schema`; a `writes_table` also `write_verb` (the verb that writes that table: the statement's own, or the nested one of `FROM FINAL TABLE (INSERT ...)`) |
| EXEC SQL CALL | `uses_procedure` | procedure | 0.8 | `procedure_name` |
| COMMIT, ROLLBACK, SET, LOCK, other statements | `executes_sql` | statement | 0.85 | `statement_type`, `operation` |
| DECLARE / FETCH cursor; PREPARE / EXECUTE | `declares_cursor`, `fetches_cursor`; `prepares_statement`, `executes_statement` | cursor; statement | 0.85 | `EXECUTE IMMEDIATE` is `executes_sql` |
| a table's schema qualifier | `reads_database` / `writes_database` / `modifies_database` / `creates_database` | database | 0.85 | `tables` |
| `EXEC SQL CONNECT TO X` | `connects_to` | database | 0.85 | |
| SELECT ... ASSIGN + OPEN INPUT / OUTPUT, EXTEND / I-O | `reads_file` / `writes_file` (I-O both) | file | 0.85 (`internal`) | `operations`, `cobol_file_name`, `assign_target`, `ddname`, `optional` |
| each SELECT'd file of a program unit: definition (ASSIGN, organization, access mode, DD name), keys, FILE STATUS, OPEN/READ/WRITE/REWRITE/DELETE/START/CLOSE with lines (a WRITE/REWRITE record mapped to its FD) | `file_io_manifest` (one row per unit) | manifest (target = the unit) | 1.0 (`internal`) | `manifest_version`, `meta`, `files`, `file_count`, `file_names`, `record_operations` (operations on no SELECT'd file), as the backend's `create_file_io_manifest` |
| JCL DD dataset, name heuristic | `creates_file` / `accesses_file` | dataset | 0.8 | `heuristic: true`, `extraction_method`, `dataset_name`, `dataset_type` |
| SORT / MERGE (the sort file) | `sorts_file` | file | 0.85 (`internal`) | `statement`, `using_files`, `giving_files` |
| `EXEC CICS SEND MAP(m) MAPSET(s)` / `RECEIVE MAP(m) MAPSET(s)` (MAPSET left out: the map's name) | `sends_map` / `receives_map` | mapset (resolves to the BMS source first, then a CSD `DEFINE MAPSET`) | 0.85 literal, 0.7 each traced value, 0.3 untraced variable (`variable`, `unresolved`) | `cics_command`, `interface: CICS`, `maps`, `is_dynamic`, `variable_name`, `possible_values_incomplete`, `lines` |
| `EXEC CICS RETURN TRANSID(t)` / `START TRANSID(t)` | `starts_transaction` | transaction (a CSD `DEFINE TRANSACTION`, else `external`) | as above | `cics_command` (`RETURN` / `START`), `is_dynamic`, `variable_name`, `lines` |
| `EXEC CICS READ/WRITE/REWRITE/DELETE/STARTBR... FILE(X)` | `reads_file` / `writes_file` | cics_file | 0.8 literal, 0.7 traced, 0.3 untraced variable | `cics_command`, `interface: CICS`, `lines` (several statements), `records` (INTO / FROM), `keys` (RIDFLD) |
| each segment a DL/I call (`CBLTDLI`, `AIBTDLI`, EXEC DLI, or a wrapper program declared in `lucille.toml`, `via_routine` then its name; only its SSA arguments, never its function code) names | `uses_ims_segment` | segment | 0.8 | `dli_function_code`, `dli_function_category` (`read`, `write`, `mixed`...), `pcb_name` |
| PL/I PLITDLI segment arguments | `uses_ims_segment` | segment | 0.8 | |
| `EXEC PGM=X` | `executes` | program | 0.95 | `step` |
| `EXEC PGM=*.STEP.DD` (an earlier step's DD; `lucille.jcl.api.resolve_backward_reference`, which follows a DD whose DSN is itself `*.STEP.DD` / `*.DD`, as `lu jcl deps` does; `ddname` is the DD the PGM names, `dataset` the one at the end of the chain) | `executes` (its member) / `depends_on_dataset` (no literal member) | program / dataset | 0.95 | `program_ref`, `ddname`, `dataset` |
| JOBLIB DD and its concatenation | `depends_on_dataset` | dataset | 0.8 | `job_level`, `ddname: JOBLIB`; the name with the job's SET symbols in, as a step's DD |
| `EXEC X` (a PROC) | `includes` | proc | 0.9 | `is_proc_target`, `step`, `instream` |
| programs inside an expanded PROC | `executes` | program | 0.9 | `step` (`STEP.PROCSTEP`), `proc`, `via` |
| `RUN PROGRAM(X)` or `CALL X` in SYSTSIN or PARM of IKJEFT01/1A/1B; 2nd PARM field of a DFSRRC00/02 BMP/DLI/DBB region (none for MSG/IFP); `PGM X` of BPXBATCH (PARM or STDPARM); all read by `lucille.jcl.api.step_launched_programs` | `executes` | program | 0.7 | `via` (`IKJEFT01 RUN PROGRAM`, `IKJEFT01 CALL`, `DFSRRC00 PARM`, `BPXBATCH PGM`), `region`, `psb` |
| `%X` / `EX lib(X)` in SYSTSIN or PARM of IKJEFT01/1A/1B; the first PARM word of IRXJCL | `executes` | exec | 0.7 | `via` (`IKJEFT01 EXEC`, `IRXJCL PARM`) |
| REXX `CALL X`; `X(...)` (X no label, no built-in) | `calls` | exec | 0.9; 0.8 | `call_type` (`CALL`, `function`), `dep_type: rexx_call`; TSO/E functions `system` |
| REXX TSO `CALL 'lib(X)'`; `EXEC 'lib(X)'` / `%X`; ISPEXEC `SELECT PGM(X)` / `SELECT CMD(X)`; `ADDRESS LINKMVS "X"` (LINKPGM, ATTCHMVS, ATTCHPGM, LINK, ATTACH) | `calls` | program / exec | 0.85 | `call_type` (`TSO CALL`, `TSO EXEC`, `ISPEXEC SELECT PGM`, `ISPEXEC SELECT CMD`, `ADDRESS LINKMVS`...) |
| REXX TSO `SUBMIT 'lib(X)'`; SUBMIT of a member a variable names, each member-like string literal of the exec | `executes` | job | 0.7; 0.5 | `command: SUBMIT`, `via`; `is_dynamic`, `submitted`, `speculative` (kept only when it resolves to a scanned job) |
| REXX TSO `ALLOC ... DA('X')`, NEW or MOD / other | `creates_dataset` / `depends_on_dataset` | dataset | 0.8 (`external`) | `via: TSO ALLOCATE`, `disp`, `ddname` |
| REXX `ADDRESS DSNREXX "EXECSQL ..."`; SQL strings assigned in an exec using DSNREXX; `CONNECT X` | the SQL rows above; `accesses_database` | table, cursor...; database | 0.85; 0.8 (`system`) | `via: DSNREXX CONNECT` |
| `DSN SYSTEM(X)` in SYSTSIN | `accesses_database` | database | 0.8 (`system`) | `subsystem` |
| `// INCLUDE MEMBER=X` | `includes` | include | 0.9 | `include_member` |
| DD with a DSN, DISP NEW or MOD, omitted (not on an unexpanded PROC override), or omitted with a comma | `creates_dataset` | dataset | 0.8 | `ddname`, `step`, `disp`, `disp_defaulted`, `scratch`, `temporary`, `coded_dataset_name` |
| any other DD with a DSN | `depends_on_dataset` | dataset | 0.8 | as above (`disp_inherited` when omitted on an unexpanded PROC call, no `disp_defaulted`; `scratch` on job-internal scratch reads/deletes) |
| dataset an IDCAMS step names only in SYSIN (`DEFINE`, `DELETE`, `REPRO INDATASET` / `OUTDATASET`) | `names_dataset` | dataset | 0.8 | `command`, `use`, `step` |
| SYSIN / SYSTSIN DD with a DSN | `reads_file` | dataset | 0.8 | `dd_name`, `dataset_name`, `step_name` |
| CSD TRANSACTION / FILE | `executes` / `depends_on_dataset` | program / dataset | 0.95 / 0.9 | |
| DDL VIEW, ALIAS | `reads_table` | table | 0.9 | |
| PSB PCB / SENSEG | `accesses_database` / `uses_ims_segment` | dbd / segment | 0.9 | `processing_options` |
| PSB PCB `PROCSEQ=` / `PROCSEQD=` | `accesses_database` | dbd (the secondary index) | 0.9 | `via` (`PROCSEQ` / `PROCSEQD`), `dbd` (the PCB's DBD) |
| DBD `SOURCE=`, logical parent, `LCHILD` naming another DBD | `accesses_database` (from the DBD) | dbd | 0.9 | `relationship` (`source`, `logical_parent`, `lchild`), `segment`, `access` |
| COBOL file read / written, joined to a JCL dataset | `COBOL_DATASET_READS` / `COBOL_DATASET_WRITES` | dataset | 0.85 literal DSN, 0.75 DD of a job executing the program, 0.6 through a call chain (depth 3) | `method`, `ddname`, `job`, `step`, `cobol_file`, `disp`, `disp_defaulted`, `scratch`; `derived = 1`; temporary datasets skipped |

`line` is always a line of the source file itself; every row of a step
expanded from a PROC in another member is at the EXEC that called it (a PROC
member's own steps keep their lines). COBOL is parsed after
copybook expansion, so its AST lines are mapped back through the parser's
`expansion_source_map`; a statement that a copybook brought in takes the
line of the COPY statement.

DDs without a dataset (SYSOUT, DUMMY, NULLFILE, in-stream `*`/DATA, `*.`
back references) give no row. The DDs coded on the EXEC of a PROC that could
not be expanded are still recorded. A PROC member lists the same rows with
its own name as source (`source_kind` proc).

`creates_file` and `accesses_file` port the backend's DD-name heuristic
(`determine_dataset_relationship_type` via `JCLResourceExtractor`): every
DD dataset of a job's or PROC member's coded steps is typed by substrings of
its name (input `INPUT`/`SYSIN`/`IN.`, then output
`OUTPUT`/`SYSOUT`/`OUT.`/`PRINT`, then temporary `TEMP`/`TMP`/`&&`,
else general access). lucille keeps the `creates_file` (temporary) and
`accesses_file` (no pattern) outcomes, 0.8, `external`, with the backend's
metadata (`extraction_method: DD_statement_analysis`, `dataset_name`,
`dataset_type: DATASET`) plus `heuristic: true`; its `reads_file` /
`writes_file` guesses are not stored, since the DISP rows and the SYSIN
rule already say the same with better evidence. The backend runs this only
for a job without `execution_details`; lucille runs it on every JCL file.

## Incremental scans

`--incremental` reads the existing database. A file whose sha256 and
`context` match its stored row keeps its stored extraction; a changed or new
file is extracted; a file no longer present is dropped (a rename is a
deletion plus a new file). Resolution and the dataset pass then run over the
whole scan exactly as in a rebuild, so the result is the database a rebuild
would write (`tests/scan/test_scan_incremental.py` compares the two). A
file's `context` (`context.py`) fingerprints every file its extraction
could read besides itself, found or not:

* a COBOL program: for each member its COPY and EXEC SQL INCLUDE
  statements name (kept in `extract_json` as `reads`), every file a COPY
  search could find for it in the copybook directories and their library
  subdirectories, whatever the extension (`.cpy`, `.cbl`, extensionless,
  scanned or not), in search order, with their hashes, followed through the
  members those files name; plus whether there are copybook directories at
  all. The directory list itself is not part of it, so a new or removed
  directory holding none of a program's members leaves the program alone.
  An edited, added (one that would now win the search, in any directory)
  or deleted member re-extracts exactly the programs that name it. A
  member the program names itself, with no library (`COPY X OF LIB` is
  marked in `reads` with `context.QUALIFIED`) and that no file of the
  closure names too, keeps only its files in the nearest folder holding
  one when the first of them certainly answers it
  (`lucille.cobol.api.shadows_namesakes`, `CopybookFiles._shadowed`): the
  farther namesakes the search never reaches stay out, so editing another
  application's copy of a member leaves the program alone
  (`tests/scan/test_scan_shadowed_members.py`). A member some file of the
  index was left out for (a link resolving outside its own directory,
  `CopybookFiles._escaping`) shadows nothing: the expander takes a link
  landing in any configured directory, so it may answer the member first. A
  nested COPY is searched
  with the files being expanded left out, so its member keeps every file.
  A COPY ... REPLACING, in the program or in any file of its closure, can
  rewrite a nested COPY into one of the program's own members before it is
  resolved (`COPY OTHER OF LIB` becoming `COPY X OF LIB`): the program's
  `reads` and each copybook's stored member list mark the words its BY
  texts write (`context.replacing_marks`, `context.REPLACING`), and a
  member so written keeps every file; a LEADING or TRAILING replacing, or a
  BY text writing COPY or INCLUDE, keeps every file for every member. The
  marks start with a NUL, which no file name holds, so a member spelled
  like one is still a member. Whether the nearest file answers a member is
  read from that file as checked just before (`CopybookFiles._checked`,
  as a read);
* a JCL job or PROC: for each PROC name its expansion looked up (kept in
  `extract_json` as `reads`), the scanned member it expanded (the nearest)
  and its hash, and the files under `$JCL_PROCLIB_PATH` (INCLUDE members
  and PROCs the parser reads there). Editing a PROC re-extracts only the
  JCL that runs it; a new namesake nearer a job re-extracts that job;
* an assembler program: the files in the `$HLASM_MACLIB_PATH` directories;
* PL/I, REXX, copybooks and definition members read nothing else
  (`%INCLUDE`, COPY and calls become rows; nothing is expanded).

A COBOL program's context also ends with the fingerprint of the wrapper
programs `lucille.toml` declares, when there are any (`_Context.wrappers_tag`):
declaring, changing or removing one extracts every program again.

A file's context ends with `|pp=` and the fingerprint of the preprocessors its
nearest config names (`_Context.preprocess`, by rel path or configured PROC
label, `lucille.core.preprocessors.fingerprint` of its folder, a nested
`lucille.toml` included) when there are any: editing one extracts the files
under it again. A PROC or INCLUDE member's entry in a job's context carries its
own `:pp=`, and a copybook's hash (`context.content_sha`) is folded with its
fingerprint and path, so its member list (`members_by_sha`) and the programs
that COPY it follow a hook edit too. `scan_file` keeps no hash for a file
extracted while `preprocessors.failures()` moved (a hook raised or could not
load): the next scan runs it again. A PROC or INCLUDE member read in `_prepare` (or a configured PROC library) while its hook failed gets `!failed` on its fingerprint (`_decode_noted`), so the jobs that expanded it are extracted again next time; a copybook member list read while a hook failed is not kept in `members_by_sha`. The scan reads each file through `discover.decode(data, path)`,
which runs them (sniffing a file's kind reads its bytes as they are); so do
the JCL text of `_prepare`, the configured PROC library members and the copybook
member lists (`context.py`). `tests/scan/test_issue_197.py` covers #197 (a
nested config's hook edit, a file read while its hook failed, a job whose PROC was read while its hook failed).

Every context starts with `runner.EXTRACT_VERSION` (30 since an IMS system definition is file kind `imsgen`, so an incremental scan re-reads `.asm` members that hold one; 24 when `reads` and the
copybook member lists mark the members a COPY ... REPLACING names; 23 when a
COBOL program's `reads` began to mark its library-qualified members; 14 when COBOL programs and JCL
files keep their lint findings and every dead paragraph and unused field; 13 when a
`writes_table` row began to carry `write_verb`; 12 when COBOL programs began to yield
`sends_map`, `receives_map` and `starts_transaction` rows; 11 when a `DEFINE AIX` row began
to carry its `keys` `[length, offset]` and `unique`, from `lucille.jcl.api.idcams_aix_keys`;
10 when COBOL CICS file rows began to list
their `INTO` / `FROM` and `RIDFLD` items; 9 added the IDCAMS SYSIN datasets,
assembler `=V()` literal calls and PL/I CICS and file rows). It is raised whenever an extractor yields different rows
for the same text, so the next incremental scan extracts every file again.

Two caches keep the check itself fast on a large repository: each program
directory works out its copybook search order once (`_Inputs.nearest`,
`runner._copybook_dirs`), and the members each copybook names in turn are
stored by content in `copy_members(sha256, members_json)` under the extractor and lucille version that read them (`runner._members_tag`; another version's lists are read again)
(`store.load_copy_members`, `CopybookFiles.members_by_sha` /
`used_members`), so a rescan parses only changed copybooks. While one
fingerprint is worked out, each path is canonicalized once
(`CopybookFiles._memo`; `Path.resolve` is a system call per path component,
slow on Windows); nothing is kept between lookups, so a file swapped for an
escaping symlink after the index was built is still refused, and a file and
its directory are resolved once more just before it is read
(`CopybookFiles._read`), so either swapped after the memoized check is
refused too
(`tests/scan/test_scan_context_memo.py`). Added within
schema version 3; a database without the table is still reused. On
CardDemo copied 50 times (10,000 files), an unchanged incremental scan went
from 25 s to 11 s. Tests: `tests/scan/test_scan_copy_members.py`.

With
no database, one of another schema version or an unreadable one, the scan
rebuilds and records why (`fallback`); a stored extraction that cannot be
read is extracted again.

## Parallel extraction

Extraction (`scan_file`) runs in `--jobs` worker processes (`runner._extract`,
default one per CPU, at most 16) once there are at least `PARALLEL_MIN` (64)
files to extract; fewer are extracted in the scanning process. A file a worker
still holds after `DEFAULT_WORKER_TIMEOUT` (600 s, unless the inputs set
`timeout_seconds`) fails instead of hanging the scan (#197). Each worker
gets only what extraction needs (copybook directories, PROC texts, JCL
kinds), once, in its warm-up, and keeps its copybook lookups from file to
file (`lucille.cobol.api.cached_copybook_lookups`, opened in the warm-up;
the in-process path opens one too, and pauses it around the progress
callback, `copybook_lookups_paused`, in the caller's context, so what the
callback parses reads the disk), and reads its own files; the largest files
are handed out first and the results are put back in discovery order. The
workers are `lucille.core.isolated`'s (`iter_isolated`), so a worker that dies
(segfault, OOM killer) costs only the file it was on: that file comes back
`failed` with the reason (`the worker process exited unexpectedly ...`) and
no hash, so the next incremental scan extracts it again; the others
complete. Progress still ticks once per file as each finishes. Contexts, resolution, the
dataset pass and the database write stay in the scanning process, so the
database does not depend on the number of workers
(`tests/scan/test_scan_parallel.py`). When no worker can start (or they keep
dying while starting up) the files not yet extracted are extracted in the
scanning process (an exception from the `progress` callback is not taken
for one: it propagates). On a 1.09 million line corpus (5,208
files, 8 cores / 16 threads) a rebuild takes about 40 s (157 s in one
process), an unchanged incremental scan about 4 s.

A COBOL program's extraction builds one `ProgramContext` (`cobol.extract_program`)
and hands it to its call rows (`_Units`: each unit's `dynamic_calls`), its
business rules and complexity (`rules.program_rules`), its measures
(`measures.program_measures`: each unit's `dead_code`) and its lint
(`findings.cobol_lint`), so the value tracker, dead-code analysis, flow graph
and xref run once per unit instead of once per reader.

`tools/scan_bench.py` times `lu scan` stage by stage over corpora in four
scenarios (`full` rebuild, `noop` incremental, `copybook`: a comment added
to the most-included copybook, `program`: one program edited) and compares
the database each writes with an earlier run's (`--out`, `--compare`:
`same`, `same rows` when only the `context` columns differ, else
`DIFFERENT`), so a speed-up is kept only when the output stays put. The
corpus is copied into a private `--work` (mode 700) without the links and
junctions leading outside it or resolving nowhere, its other symlinks
re-pointed at the copy of their targets. `--work` is emptied, so it may not
be a link or overlap a corpus, and two corpora may not share a path there (`<name>`,
`<name>.db`); an edit scenario with nothing to edit is skipped, not timed
as a no-op (`tests/tools/test_scan_bench.py`).

## Entry points and call trees

```text
lu entry-points [--db FILE] [--repo DIR] [--kind K]... [--format text|json]
lu call-tree NAME... | --all [--kind K]... [--db FILE] [--repo DIR] [--depth N] [--summary] [--format text|json]
```

With no `--db`, both read `./.lucille/lucille-connections.db`: when it does not
exist they scan `--repo` (default `.`) into it first (`map_cli._scan_first`,
a full `scan_repository`), saying so on stderr; when it does, they bring it
up to date first with an incremental scan of the repository it was last
scanned from (`map_cli._refresh`, the last `scans.repo_root`), so an answer
never predates an edit. When the database was written by this lucille and
every discovered file has the modification time it stores
(`map_cli._up_to_date`), nothing is scanned: the scan would rewrite the
whole database to say the same. Otherwise the refresh also stores the
changed programs' results (`store_results=True`). A database that
cannot be refreshed (its repository is gone, the write fails) is read as it
is, with a warning. A database named with `--db` is read as it is, never
rescanned. A `--db` that is an existing directory is refused before any
scan (exit 2: `map_cli._open` says it is a directory, not a database file).

`lu scan` stores the entry points and their trees itself (`entry_points`,
`flow_nodes`, `entry_point_members` above). The two commands print them,
computed again from the files and connections of the database `lu scan`
wrote (default `./.lucille/lucille-connections.db`) with the same functions; they never
scan. They port the LandParty backend's
`src/utils/entry_point_detector.py` (which programs are entry points) and
`src/services/load_modules/load_module_builder.py` (the transitive closure
of a load module). Exit 0, or 2 for a usage error, a missing or unreadable
database, a NAME that matches nothing (the others are still printed), or
NAMEs together with `--all` (with no tree to print, stdout stays empty;
`--all` says so on stderr). A transaction's tree keeps the rows of its own
program and group (an empty `GROUP()` matches no group). A database older than schema version 3 is read
with a warning on stderr: it has no traits, so only batch jobs and CSD
transactions are found.

Entry point kinds (`entry_points.KINDS`, in report order):

| kind | what | name | rule |
|---|---|---|---|
| `batch_job` | a JCL job (file kind `job`, one per job name) | job name | executes a program (`EXEC PGM=`, through its PROCs and the TSO / IMS / USS launchers). `programs` are the application programs and execs it runs (an `executes` that is not `system`); a utility-only job (IEFBR14, IDCAMS, SORT...) is one too, its `programs` then its utilities (the backend leaves it out). A TSO launcher step with a `SYSTSIN DD DSN=` and nothing else readable counts its TSO program (`detail.tso_commands_unread`). `detail.utilities` lists the utilities it runs. Only the job's own rows count, not an in-stream CSD deck's transactions. |
| `cics_transaction` | a CSD `TRANSACTION(t) PROGRAM(p)` | TRANSID | always, one per distinct definition (a repeated DEFINE is one) (a TRANSID defined in two groups is two entry points, each walking its own program); `detail.group` |
| `cics_program` / `ims_transaction` / `mq_listener` | a COBOL program with the `cics` / `ims` / `mq` trait (PL/I and assembler programs record none) | program | unless the tree of a job, a CSD transaction or another such entry point reaches it (a call, LINK, XCTL or EXEC; an `EXEC CICS LOAD` does not count: loading a program does not run it). The backend flags every CICS program; one reached otherwise is in that tree already. Programs that only start each other (MENU and SUB1 XCTL back and forth) count once: the first by path of the group (`_program_roots`). An IMS program a job runs is a BMP, its job's. A program with several traits is one entry point of its first trait's kind (cics, ims, mq), the others in `detail.also`; a dropped pick is one a later pick's tree reaches. A CICS program with `cics.startup` is a `cics_program` even when another program starts it, unless a CSD transaction runs it. |
| `ims_transaction` (defined) | an IMS system definition's `TRANSACT CODE=t` (file kind `imsgen`) | transaction code | always, one per code, member and program; `detail.defined_region` the region its `APPLCTN` gives. Its program is then no trait entry point of its own. Its tree starts at the `ims_transaction` rows (`call_tree.build_tree`). |
| `program_entry` | an `ENTRY 'name'` in a COBOL program's opening paragraph (`traits.entries`, read even when the parse fails) | program (`detail.entry` the ENTRY name) | always; `detail.dli_batch` for `DLITCBL` / `DLITPLI`, the entry IMS gives a DL/I batch program. |

Batch or online, for IMS (`entry_points.ims_regions`, exported with
`ImsRegion`, `IMS_ONLINE_REGIONS` and `IMS_BATCH_REGIONS`): every IMS entry
point (an `ims_transaction`, a DL/I batch `program_entry`) carries
`detail.ims_region` (`MPP` / `IFP` serve transactions; `BMP`, `DLI`, `DBB`
are batch), `ims_region_basis` (the strongest signal found) and
`ims_evidence` (every signal, strongest first). Signals, strongest first:
`jcl` (a job's `DFSRRC00` / `DFSRRC02` step, `PARM='DLI|DBB|BMP,program'`,
the `region` of its `executes` row), `sysgen` (the `APPLCTN`'s `PGMTYPE` /
`FPATH`), `code` (`ENTRY 'DLITCBL'` / `'DLITPLI'` is `DLI`; the `ims` trait,
messages read and answered on the I/O PCB, is `MPP`, which a BMP that reads
messages also does: only JCL or the system definition tells them apart). A
DL/I call alone is no signal: batch programs make them too. A job with
region-controller steps lists them in `detail.ims_steps` (`program`,
`region`, `step`). `lu entry-points` ends such a line with
`[IMS MPP, online: sysgen]` or `[IMS batch: BMP LOANPMT]`.

The call tree starts at the entry point (a job's rows of that job name, a
transaction's `executes` row, else the program file) and follows
`executes`, `calls` and `includes` rows `resolved` to a scanned file, each
file once (a later mention is `seen`, not walked: cycles end), to `--depth`
levels (default 50, the backend's `max_depth`; `--depth 0` is the root
alone). A row resolved to its own file (an in-stream PROC, a CSECT of the
same assembler member) is a leaf, and a target reached twice from one
parent by the same connection type is one node. A file the limit cut short is not marked visited, and a walk cut
below it is redone where the file is reached higher up. PROC and INCLUDE members are
listed, not walked: the job's own rows hold the expanded steps. Every other
row is a leaf; `subroutine`, cursor, prepared-statement, `executes_sql`,
`file_io_manifest` rows and `calls` to a contained program (`internal`) are
left out, an `accesses_file` / `creates_file` heuristic row is dropped when a DD row of the
same rows names the dataset, and a `COBOL_DATASET_*` row bound by a job
(`detail.job`, and `detail.jcl_file` when it has one: two members may hold jobs of one name) shows only in that job's tree (as the backend's
`_bound_by_other_job`). `CallTree.summary()` groups the distinct names:
`programs`, `copybooks`, `procs`, `execs`, `datasets`, `tables`, `files`,
`cics_files`, `ims_segments`, `utilities` (a `system` `executes`),
`system` (other `system` rows: DL/I, MQ, SQLCA), `unresolved` (programs,
copybooks, PROCs, execs not found), and other target kinds by name. A NAME
that is no entry point but names a program, exec or job file is walked from
that file (kind `program`); a job that is no entry point (it executes no program)
is walked as a `batch_job` from its job name's rows. `flows.py` writes each
tree's nodes in one `executemany` (ids numbered as the tree is flattened).

## Stored results

Schema 6 (7 since `scope_files.core`, 8 since `scope_files.heavy`), `lucille.scan.results`. `lu scan` (not `--no-results`;
`scan_repository(store_results=True)`) stores what `lucille.cobol`'s
analyzers find in each COBOL program, so the questions that read every
program parse nothing afterwards:

* `file_results(digest, namespace, path, stamps, facts)`: the per-file
  results exactly as the analyzers return them (JSON, zlib-compressed),
  each with the stamps of the files it was computed from. It is
  `lucille.cobol`'s `FactsCache` with the database as its store
  ([batch.md](../cobol/batch.md)): namespace `scan` holds each program's
  lineage report (`reach --all-paths`, `field-impact`, `widen-check`),
  `graph` its part of the codebase graph (`codebase-graph`,
  `copybook-impact`, `unused`). Those commands default their `--cache-dir`
  to `./.lucille/lucille-connections.db`, so their answers are the ones a parse
  gives.
* `data_items(file_id, program, qualified_name, name, level, is_group,
  record, offset, length, usage, picture)`: every data item of every
  program (`picture` since schema version 9).
* `field_flows(file_id, program, source_kind, source, source_field,
  target_kind, target, target_field, kind, statement, line, paragraph,
  guarded, exact)`: every flow of a value from one field, file, call
  argument or SQL column to another (`*_field` is the last name of the
  qualified one, indexed).

`fill` runs the commands themselves from the repository root (`python -P -m
lucille cobol analyze reach --all-paths LUCILLE-SCAN-FILL . --cache-dir DB`
and `change-scope` at the same time, then `copybook-impact` once
`change-scope` has ended), so the rows are stored under the
settings a later question uses (the `lucille.toml` copybook path and the
rest). The checkout's copybook folders go to each child as
`--copybook-path=DIR` words when they fit within `_COPYBOOK_ARGV_LIMIT`;
otherwise one temporary `lucille.toml` carries the effective config with
every folder as its `copybook_path` and the children get `--config=FILE`, so
a repository with hundreds of copybook folders stays within Windows'
command-line limit (the temporary file is removed when the fill ends). If a
fill command outlives `FILL_TIMEOUT`, the fill kills its whole process
group/tree (`results._kill_group`), its parser workers too, and records the
timeout (with its last log line) in `error`. `copybook-impact` comes last because `change-scope` keeps each
program's call-graph part as it stores the facts (`scope_store.synced`,
`CodebaseGraphBuilder.keep`): the part is the one `copybook-impact` would
work out from its own parse, so it parses only the programs that have none.
A part is kept only when `lucille.toml` sets nothing that changes the parse
but the copybook path (no `define`, `source_format`, `debug_lines` or
`abend_programs`); with no copybook path in `lucille.toml` the two commands
run under different settings and `copybook-impact` parses every program as
before. Then `write_tables` turns the stored lineage reports into
`data_items` and `field_flows` for the programs that have none.
The commands get the scan's own per-file deadline (`[cobol.limits]
timeout_seconds`, else `runner.DEFAULT_WORKER_TIMEOUT`, 600 s) as
`LUCILLE_ITEM_TIMEOUT` (`fill(file_timeout=)`, `core.isolated.ITEM_TIMEOUT_ENV`):
their parser workers stop a program past it, which fails alone, and
`portfolio.store_reports`, `batch.parse_files` / `parse_files_with_copybooks`
and `FactsStore._compute` take the worker pool under it even for one worker or
a few files. Before, one program the commands could not finish held the step
for `FILL_TIMEOUT` (one hour) while `--no-results` finished
(`tests/scan/test_results_step_hangs.py`). `copybook-impact` exiting 2 only
because some programs did not parse (`warning: N file(s) failed ...; the graph
is incomplete` as its last stderr line, no `error:` line) is an expected exit
(`_only_files_failed`), as `reach` exits 0 for the same programs: counting it
as a failed fill marked the scan incomplete, so every later reader scanned the
checkout again (`map_cli._up_to_date`) and a reader's first scan deleted the
database it wrote (`_scan_first`). The commands' parser workers also keep
their copybook lookups for their life (`cobol.api.keep_copybook_lookups`,
`tests/cobol/unit/test_copybook_lookup_cache.py`): without it `change-scope` at 5,000 programs ran 196 s, not
114 s, listing every copybook folder again per missed member.
`store.write_database` calls `carry` when it replaces the database: the two
newest `file_results` rows per file and namespace are copied (each proves
itself current by its stamps when read), and the `data_items` and
`field_flows` rows of the files whose `sha256` and `context` are unchanged.
`ScanSummary.results` holds the rows per table and `error`; the summary
prints `results: N data items, M field flows`. On CardDemo copied ten times
(310 programs) the scan takes 77 s with results and 17 s without, the
database is 78 MB, and `reach --all-paths` drops from 21 s to 2.5 s.

`change-scope`'s facts are stored too, by `lucille.workspace`
(`workspace/agent/scope_store.py`, which reads and writes these tables;
`lucille.scan` creates them, carries them over and has the fill run
`change-scope LUCILLE-SCAN-FILL --root .`):

* `scope_files(id, path, key, stamps, usable, is_copybook, units,
  unresolved, rows)`: one row per program file (`path` absolute), valid for
  the settings `key` while every stamp holds; `rows` is everything
  `change-scope` reports about each name the file declares (JSON,
  compressed); `usable = 0` marks a file to parse on demand.
* `scope_names(file, name)`: every name each file declares, under every
  spelling: the index a question goes through.
* `field_declarations(file, unit, program, seq, name, declared_in,
  parent)` and `field_references(file, program, field, referenced_in,
  line)`: the declarations and the line of every statement referring to a
  field, as plain rows.

* `statements(id, file, seq, program, source_file, line, verb, verb_words,
  paragraph, section, text, operands)` and `statement_operands(statement,
  name, leaf, roles)`: every PROCEDURE DIVISION statement and each operand
  it names with its roles (`read`, `write`, `condition`, ...), what
  `find-statements` searches. `scope_files` also holds `display`, `failed`,
  `caveats` and `has_statements`: what a root-wide answer says about each
  file.

* `program_dd_uses(file, unit, program, ddname, mode, file_name,
  opened_in, line)`: each OPEN of a file by a program unit, under the DD
  name its SELECT assigns. `scope_files.uses` holds the same per unit
  (JSON); `dataset-users` and `jobs-running` join a step's DDs to it, and
  `dataset-users` takes the EXEC SQL naming a table from `statements`.

* `scope_files.core`: the file's facts every root-wide index reads (its
  program units with their calls, ENTRY names, services and CICS files, its
  part of the call and COPY graph, health, redundancy fingerprints,
  caveats), as JSON, compressed (`workspace/agent/facts_json.py`). The
  facts store starts from these rows for every file its per-user cache does
  not hold (`FactsStore._load_scan`), so `callers-of`, `dataset-users`,
  `jobs-running`, `change-scope` and the other tools built on the programs
  index need no parse for a user, or on a machine, that never asked about
  the checkout. `scope_store.open_for` reads only a database that has the
  column.

* `scope_files.heavy`: the file's field-flow reports (one per program
  unit, with the file of each edge), the units that produced none, and its
  statements, as JSON, compressed (`facts_json.encode_heavy`): the facts
  store's heavy fields, which the lineage index behind `where-from` joins.
  The facts store reads them here when the per-user cache has none
  (`FactsStore._load_heavy_scan`) and then keeps them in that cache, whose
  pickles load faster.

`carry` keeps the scope rows and the statements of the files the new
database still has. With all of it stored, the same 310 programs scan in
about 115 s and the database is about 145 MB; `find-statements` over the
root then takes 0.6 to 1.1 s (2.6 s from the per-user store, 53 s parsing),
`dataset-users` 1.2 s (3.9 s), and with an empty per-user store
`callers-of` takes 1.1 s (55 s) and `where-from` 5 to 7 s once, then 3.9 s
(56 s).

Where the scan's time goes (310 programs, alone on 4 cores): the scan
itself 17 s, `reach --all-paths` 22 s, `copybook-impact` 52 s (one process),
`change-scope` 62 s. Parsing is about a tenth of the facts computation; the
analyses are the rest (the value tracker runs 4 to 5 times per program and
the cross-reference 6), so one shared parse would save little. Sharing the
results between the three commands is what does: with `copybook-impact`
reading the parts `change-scope` kept, the same scan takes about 97 s
instead of 108 (an empty per-user store both times). What is left is the
facts pass itself and `reach --all-paths`, which still works out field
flows the facts pass also has.

Speed on 5,000 programs (2026-12-14, the h5000 haystack, 4 cores): a clean
scan went from 868 s to about 500 s with the database unchanged, row for
row. What did it, and what must stay true:

* `reach` runs in the fill with `--store-only` (hidden): it stores each
  program's lineage report (`portfolio.store_reports`, only the files
  `FactsCache.holds` has no current row for) and builds no lineage graph
  and no answer, which the fill threw away.
* `change-scope` writes each file's scope rows and call-graph part while
  its workers still run (`scope_store._Streamed`, a writer thread fed by
  `FactsStore.on_computed`), not all at the end; only facts the listener
  missed are written afterwards.
* One `ProgramContext` per program unit feeds field lineage, lint's unused
  check and the layout index (`ProgramContext.layout`), so the value
  tracker, cross-reference and layout run once, not three times.
* SQLite: `FactsCache` keeps one read and one write connection per
  database per thread inside `reusing_connections()` (the `lu cobol` entry
  point holds it), reopens a database whose inode changed, and commits
  every 256 rows inside `batched_writes()`. Not on Windows (a held
  connection would stop `os.replace` of the database) unless
  `LUCILLE_SCAN_FILL=1`, which the fill sets for its children, whose
  database is not replaced while they run. Writes use `synchronous =
  NORMAL`; `write_database` builds the temporary database with
  `journal_mode = MEMORY`, `synchronous = OFF`, creates the results
  indexes after the rows are carried (`results.DEFERRED_INDEXES`) and
  fsyncs it before the replace. `write_tables` drops the `data_items` and
  `field_flows` indexes for a bulk insert (over 50 files) and always builds
  them again. WAL was left out: a stale `-wal` beside a replaced database
  is a corruption risk.
* `core.ast.ASTNode` is no longer an `ABC`: `isinstance` on AST nodes cost
  about a tenth of the analysis time. A class whose `to_dict` is still
  abstract refuses to be built (`TypeError`), as before.

Not stored yet: the JCL index (parsed again by the first JCL question of a
user, 1 s on 380 jobs) and `reach` without `--all-paths`: the
`lucille.workspace` tools keep those in their own per-user store.

## Metrics

Schema 5. Everything here is derived when the database is written, so a
reader gets a number without walking the graph or parsing again.

* `file_metrics(file_id, bytes, lines, code_lines, comment_lines, tokens,
  fan_in, fan_out, blast_files, blast_programs, blast_jobs,
  blast_entry_points, blast_datasets)` -- every file. `fan_in`: the files
  that call, include or execute it; `fan_out`: what it calls, includes or
  executes (system names left out). Blast radius: every file depending on
  it, directly or through others (`blast_files`; of those the programs and
  jobs), the entry points whose flow reaches it, and the datasets and CICS
  files it and the programs depending on it write.
* `program_code(file_id, statements, max_nesting, gotos, alters,
  extended_complexity, dead_paragraphs, unused_fields, unused_in_copybooks,
  dead_json, unused_json)` -- COBOL programs with an AST; the JSON columns
  are `[name, line]`, at most 50 each (`unused_code` holds every one).
* `field_metrics(id, file_id, copybook, field, level, line, programs,
  via_group, blast_programs, blast_jobs)` -- each field a scanned copybook
  declares: the programs naming it, those only reaching it through a group
  they name, and what a change reaches. A `READ ... INTO` or a parameter
  counts as naming every field of the record, as `UnusedVariableAnalyzer`
  reads it. A name `COPY ... REPLACING` rewrites matches no use.
* `dataset_metrics(name, reading_programs, writing_programs, jobs,
  read_steps, write_steps)` and `dataset_touches(id, dataset, file_id, job,
  step, seq, ddname, mode, program, line)` -- per dataset, the COBOL
  programs reading and writing it (`COBOL_DATASET_*`) and the job steps
  touching it; each touch in job order (`seq` numbers every step of the
  job from 1 in run order, seeded from `executes` and named job dataset rows
  sorted by line so both dataset-less steps and unexpanded PROC override steps
  keep source order while `JOBLIB`'s empty step does not shift step 1; `program`
  what the step runs). Dataset names are folded with
  `lucille.jcl.api.dataset_key`, so the generations of a GDG (`X(+1)`,
  `X(0)`) are one dataset. `mode` is `read`, `write`, `update` (both, counted
  in `read_steps` and `write_steps`) or `delete` (counted in neither): what the step's program does with
  the DD where the scan knows it (the OPEN modes of the COBOL program the
  step runs, from its `COBOL_DATASET_*` rows for that job, step and DD; a
  DD whose row carries `written_by`), else `write` for a created dataset
  (including an omitted-DISP DD, whose scan row is `creates_dataset`) or
  `DISP=MOD` and `read` otherwise. A `names_dataset` row (no DD:
  `ddname` is empty and `lu metrics` prints "in its control cards") is
  `write` for a define or a REPRO target, `read` for a REPRO source,
  `delete` for a DELETE. DISP alone is not enough: a VSAM
  file a program writes is nearly always coded SHR. Temporary datasets and
  `NULLFILE` are left out.
* `mock_needs(file_id, kind, name, uses)` -- what a test of a program
  stands in for: `call`, `cics` (LINK / XCTL / LOAD targets), `file`,
  `cics_file`, `sql`, `ims`, `cics_command` (from the traits).
* `test_status(file_id, suites, cases, result, passed, failed, ran_at,
  mutation_score, suites_json)` -- programs with a `.cut` suite; `result`
  `failed`, else `stale` (the saved run was of another version of the
  program or suite), else `not_run`, else `passed`. No row: no tests.
* `risk(file_id, score, level, reasons_json)` -- COBOL programs, 0 to 100:
  up to 40 for complexity (20 when not measured), up to 35 for the
  programs depending on it and entry points reaching it (log scale), up
  to 25 for missing, failed, stale or weak tests. `high` from 60, `medium`
  from 35. It ranks what to test first; it measures no defect rate.
* `summaries(file_id, text, tokens, rules_tokens)` -- programs, execs and
  jobs: a few sentences from the stored rows (a view a program selects
  from, `uses_view`, is among what it reads), what they cost to read, and
  what the program's stored business rules cost.
* view `program_overview` -- one row per program with the numbers above;
  `lint_issues` counts its `lint_findings` of severity error or warning.

## Lint findings and unused code

Schema 10, `lucille.scan.findings`, written with the metrics (same savepoint).

* `lint_findings(id, file_id, language, rule, severity, path, line, col,
  symbol, message)` -- every finding `lu cobol lint` reports for a COBOL
  program (every rule, default severities, read with its copybooks as the
  scan parsed it: parse errors, line-length and the source map applied; an
  inline `cobol-lint:` directive silences one, a copybook's read as the
  scan reads a program, EBCDIC included) and `lu jcl lint` for a job
  or PROC file (every rule, the default `[jcl.lint]` config, `jcl-lint:
  disable` comments applied; a job also gets the `JCL-VALID-000` errors of
  basic validation, as `lu jcl lint` adds them, and a PROC member, which it
  does not validate, a `JCL-PARSE-000` error per statement the recovering
  parser rejected, which a `jcl-lint: disable` comment silences too; a PROC member without a PROC statement keeps its own
  line numbers). `path` is the file the finding is in, relative to
  the checkout (a copybook's when the program brought it in; a path outside
  the checkout as given), `line` / `col` the place in it (`col` NULL for
  JCL and where lint knows none). `language` is the scanned file's. A
  project's own lint settings are not applied (the rows are the defaults),
  and `--callee-path` call checks are not run. Kept in each file's
  extraction, so an incremental scan reuses them. Linting roughly doubles
  the scan's extract time (CardDemo: 2.3 s to 4.3 s).
* `unused_code(id, file_id, kind, name, line, reason)` -- `kind`:
  `program` (a COBOL, PL/I or assembler program no `flow_nodes` tree of an
  entry point other than `program_entry` reaches, nor a `calls`, `executes`
  or `includes` row from what those trees reach: a tree stops `MAX_DEPTH`
  levels down, the walk does not; not written when the flows could not be
  stored), `copybook` (a COBOL copybook no resolved
  `includes` row from another file reaches), `paragraph` and `field` (from
  the measures: every dead paragraph and own unused field), `copybook_field`
  (`field_metrics` with no program naming or reaching it, in a copybook
  something COPYs). "No known caller" is no proof: a scheduler or another
  system can start a program no scanned file names.

Parse status and freshness were already stored (`files.parse_status`,
`error`, `sha256`, `mtime`); `lu metrics` reports both.

```text
lu metrics [--by risk|blast|complexity|tokens|fan-in|dead|lint] [--top N] [--min N]
lu metrics --unreachable          # every program no entry point reaches, NAME  PATH per line
lu metrics NAME... [--fields]      # program, job, copybook, dataset (any GDG generation: X(+1) is X), table, view, CICS file, COPYBOOK.FIELD or FIELD
           [--db FILE] [--repo DIR] [--format text|json]
```

With no name: what was scanned, the files not read whole, the files
changed or deleted since the scan (`stale_files`: hashed only when the
modification time moved), the risk levels, what nothing uses (`unused_code`
counts per kind; the programs and copybooks by path), the lint findings per
severity with the rules that have the most errors and warnings (both
left out when the tables are missing or a failed metrics write left them
empty, `_has_findings`), the programs no entry point reaches
(`unreachable: N programs ...`, the first eight named; JSON `unreachable`
`{count, programs: [{name, path}]}`, left out when `reachability.has_flows`
is False), and the programs ranked (`--min N`: only those whose `--by`
value is N or more; a NULL value is left out). `--unreachable` lists every
unreached program (JSON: the same object as the overview's key); with a
NAME it is a usage error, as is `--min` with a NAME; on a database without
entry points it exits 2, saying whether the tables are missing (scan again) or
hold no entry point.
With a
name: the stored summary, size and token cost, complexity, dead code,
reach, `reached by:` the entry points reaching a program or exec (`no
entry point` when none; eight listed unless `--fields`; JSON `reached_by`
`[{kind, name, path}]`, left out without flows and for other kinds), what
to mock, tests and risk, `UNUSED` when nothing uses it, and its
lint findings counted per severity with the errors and warnings listed
(`--fields`: all; JSON: `lint` and `unused` rows); a copybook lists its fields
(`--fields`: all), a dataset its touches in job order, then the CICS
files a CSD defines on it with the online programs using each
(`_cics_files`; a dataset only a CSD names is found too). A DB2 table or
view and a CICS file (`_data_items`, read from `connections`, which
`dataset_metrics` does not hold) list the programs reading and writing
them, with the first line of each use per program (`_use_mode`: a write
through a view is a write, from the row's `table_type`; `CREATE` / `DROP TABLE`
in a program is `create` / `drop`, neither a read nor a write). The database is
opened as `lu entry-points` opens it (the default one scanned or brought
up to date; a named one read as it is). Exit 2 for a name that matches
nothing or a database without the metrics tables (one without the
findings tables is read without them: `unused` and `lint` are null).


## Bug hunt fixes (2026-12-07)

- `EXTRACT_VERSION` 15. A COBOL program's context includes the `[cobol]`
  settings that change its stored results (`copybook_path`, source format,
  `define`, debugging lines; `runner._cobol_settings`), so a scan after
  `lu init` writes a copybook path reads every program again instead of
  carrying rows stored without their copybooks.
- Free-format `COPY` statements and COPY members without an extension are
  found; PL/I `%INCLUDE` members (`.inc` and the like) are scanned. A `.pli`
  is a program when its `name: PROC` header is found with comments removed,
  or when the header could lie past the bytes read; copybook fields after a
  `*>` inline comment or a `>>` compiler directive are kept (after
  `>>SOURCE FORMAT FREE` a line is read whole; lines are physical records,
  `split_source_lines`, so a form feed in a comment shifts nothing). The stored-results commands get
  `--copybook-path=DIR` (one word, so a folder named `-cpy` is no option).
- `unused_code` leaves out LINKAGE items a `USING` names (`in_using`),
  paragraphs that end a `THRU` range, and judges copybook fields by the
  spelling the copybook gives (COPY REPLACING); `1 THROUGH 12.` in a
  condition is no field named THROUGH.
- A program nested in a file (`defines["nested_program"]`, `NESTED_PROGRAM`)
  resolves only from that file.
- `summaries` name a GDG, not a generation (`P.HIST`, not `P.HIST(+1)`,
  through `jcl.api.dataset_key`). `dataset_touches.mode`: IEFBR14 with a
  normal disposition DELETE is `delete`, an IDCAMS `DEFINE GDG` is `define`
  (not a write). `lu testdata`'s plan does not count a DSNTIAUL / DSNUTILB
  unload as making a dataset.
- `lu scan` with no folder scans the current one; a checkout with no COBOL
  prints no `reach` error.

## Tests

`tests/scan/test_scan.py` (calls, includes, executes, datasets,
resolution, failures, rebuilds, the command line), `tests/scan/test_scan_data.py`
(SQL, files, CICS files, IMS, MQ, PL/I, HLASM, definitions, the dataset
pass, `connections_all`), `tests/scan/test_scan_incremental.py` (incremental
== rebuild after edits, additions, deletions and renames, including
`.cbl`, extensionless, nested and library-subdirectory copybook members and
the JCL and HLASM environment libraries; no database; an older schema;
interrupted runs; `#` / `%` in the database path; concurrent scans),
`tests/scan/test_scan_rexx.py` (REXX calls, host commands, SUBMIT,
ALLOCATE, DSNREXX, the JCL steps that run execs, incremental),
`tests/scan/test_scan_oss.py` (IBM-supplied names, external tables and
CICS files, JOBLIB, expanded PROC lines, kept symbols, backward
references, PROC labels that are not the member name, GSAM DBD members,
DCLGEN and macro members, BMS symbolic maps, CICS `lines`),
`tests/scan/test_scan_conditional.py` (IF/THEN/ELSE in jobs and PROC
members), `tests/scan/test_scan_parallel.py` (worker processes write the same
database, full and incremental; a dead worker costs only its file; the fallback; `--jobs`), `tests/scan/test_scan_progress.py` (the phase weights, the terminal and log renderings, a scan's callbacks, incremental and in worker processes, `--no-progress`), `tests/scan/test_scan_locality.py` (several applications sharing member
names: nearest-first resolution pinned edge by edge, contained programs,
per-program copybook search, nearest PROC expansion, ties, the summary;
incremental scans after a nearer namesake or a PROC edit; partial programs
whose copybooks did not expand; assembler CSECTs and dependency rows;
`sniff` and extensionless members; JCL statement recovery),
`tests/scan/test_scan_entry_points.py` (the traits, each entry point
kind and its exclusions, job / transaction trees, cycles, depth, the two
commands and their errors, an older database, incremental reuse of the
traits, the stored `entry_points` / `flow_nodes` / `entry_point_members`,
the summary line), `tests/scan/test_scan_review.py` (unnamed and repeated step
names, PROC members without a PROC statement, DB2 catalog tables, DLITCBL,
a raising COBOL parser), `tests/scan/test_scan_results.py` (the stored
data items and field flows, `reach` answering the same from them, no
worker when every result is held, incremental carry-over, the two newest
results kept, `--no-results`), `tests/scan/test_scan_metrics.py` (the measures,
each metrics table on a small job, test status from saved results, the
closure through cycles, a metrics failure, incremental == rebuild, `lu
metrics` and its errors), `tests/scan/test_scan_findings.py` (the stored
lint for COBOL, copybooks, JCL jobs and PROC members, inline directives,
incremental reuse, every unused kind, all dead paragraphs past 50, `lu
metrics` and the Health panel reading them), `tests/scan/test_scan_reachability.py`
(`unreachable` / `reached_by` over a scanned job and CSD, a call cycle,
an entry point's own file, databases without flow tables, with an empty
`entry_points` or a partial flow schema), `tests/scan/test_scan_metrics_reachability.py`
(the overview's `unreachable`, `--unreachable`, `reached by`, `--min`, the
degrade on a database without flows) and the `scan`, `entry-points`, `call-tree` and
`metrics` cases in `tests/cli/test_e2e_commands.py`, with
`test_metrics_unreachable_runs_end_to_end` there for `--unreachable`.
`tests/scan/test_scan_agrees_with_other_readers.py` runs the scan and the two
readers that parse on their own over `examples/mock` and fails when they
differ: the `calls` rows against `CodebaseGraphBuilder`'s call edges (a nested
program is `OUTER/INNER` in the graph and `INNER` in the scan), and each job's
`executes` rows against `lucille.cobol`'s `JclParser` (a step's `PGM=` plus
what a launcher step runs).

## Edge cases the scan handles

* Copybooks in the checkout root: the listing stamp leaves out the database
  file, so data items are stored (not 0) in a flat checkout.
* A folder holding a `.cpy` still keeps its programs (a member with a
  PROGRAM-ID is a program); a copybook saved as `.cbl` is filed as a
  copybook only with positive evidence: data entries and no division header.
* Duplicate copybook names: where the scan supplies the copybook folders,
  `data_items` come from the nearest copybook, the one `includes` resolves
  to. A configured `copybook_path` is searched in its listed order (a
  SYSLIB concatenation), so `data_items` take the first folder listed while
  `includes` still names the nearest file: the two can differ.
  `copybook_fields` reads past EJECT / SKIP1.
* HLASM gets the macro path, so a library macro gives an `includes` row;
  form feeds no longer shift assembler line numbers.
* `++INCLUDE` / `-INC` and PL/I `EXEC SQL INCLUDE` give `includes` rows; a
  COPY in an inactive `>>IF` branch of a program does not. A copybook read
  alone, and the fingerprint's nested members, keep every branch's COPY
  (the includer's symbols are not known there).
* Every file in a checkout macro folder is in the assembler context, a
  `.asm` or `.txt` member too, scanned or not
  (`context.directories_fingerprint`, paths relative to the checkout). A program's DD opened for input stays a read in the
  metrics when its DISP deletes the dataset afterwards.
* A nested program needs no mock of its own, keeps its unused fields, and
  `lu metrics INNER` finds it in its outer program's file.
* XCTL is not a dependency in `lu metrics` blast radius and risk; the call
  tree names XCTL edges.
* `lu testdata`: a composite key part draws from its target's keys
  (`build._draw_key_part`, `match.key_parts`, linear in the rows; a part
  that is also an alternate index key takes each value once), and datasets
  whose layouts have one record name and length inherit each other's links
  (`plan._same_record_links`) only when it is one record: both layouts
  come from the same program (whether it reads or writes them), or neither
  program declares the 01 itself and both take it from the same copybook
  file (`plan._record_book`, `Plan.copybooks`; commented lines skipped; a
  program whose copybooks hold two such 01s, one in an inactive branch
  say, shares with nobody).

`lu testdata`: `_declares_record` reads active source word by word (a fixed-format line from column 8 to 72, past its sequence number), so `01` with the name on the next line is the program's own record; an alternate-key part (`_draw_key_part(once=True)`) is drawn in one sample without replacement, records past the last value dropped (one `zip`, non-strict).

`_declares_record` honours `>>SOURCE FORMAT FREE|FIXED` and `$SET SOURCEFORMAT`: free-format lines are read whole; a directive inside a comment changes nothing.

A program's `includes` rows pick its `>>IF` branch with the `[cobol.project] define` symbols of `lucille.toml` (`runner._cobol_define`, `_Inputs.cobol_define`); a copybook read alone still keeps every branch. Tests: `tests/scan/test_bug_hunt_1208.py`.

2026-12-09 (bug hunt 1209): `entry_points._program_entries` drops a DL/I `ENTRY 'DLITCBL'` of a program a job runs (it is the job's). `metrics._blast_datasets` counts a job's own written datasets (`dataset_touches` write/update, `_job_writes`), so `lu metrics JOB` no longer says 0. `lu metrics`/`lu docs` with a named `--db` that does not exist refuse (exit 2) instead of scanning into it; `--top` must be 1 or more. `runner._worth_workers`: a few big files (`PARALLEL_MIN_BYTES`, 256 KiB) are extracted in workers too, so an incremental scan after a shared copybook edit is no slower than a rebuild. `lu testdata`: `plan.block` keeps small ordinary records, a full-length READ INTO record comes first and shorter ones are padded to the FD length; caveats for overlays and IEEE COMP-1/COMP-2. Tests: `tests/scan/test_bug_hunt_1209_install.py` (and the other `test_bug_hunt_1209` files there).

CodeRabbit on PR 140 (2026-12-09): Deck preamble PROCs reach every job of a deck (job-local PROCs win); deck DD bindings are keyed by job; a program's starters list only the job running its own copy; `>>IF` with lucille.toml defines is honoured without copybook folders; external copybook members in library subfolders are fingerprinted and matched by (library, stem); configured folders keep precedence (nearest order only when nothing is configured); `COPY X OF LIB` matches only the candidate's own parent; a bad `[wrappers]` table no longer leaves COBOL settings unloaded and `lu scan` exits 1; HLASM CICS rows need the EXEC opcode; PL/I INIT values are per declaration item and commented PACKAGE EXPORTS are ignored; testdata skips a subrecord READ INTO operand.

CodeRabbit on PR 140, second review (2026-12-09): External copybooks are looked up as the COPY expander does (`runner._ExternalMembers`: folders named like the library first, in each its library subfolder then the folder itself, so `COPY REC OF LIB` also finds a plain REC.cpy). With a configured copybook_path, `includes` edges take the member of the first configured folder that has one, then other folders by path (`resolve._configured_first`, choice `configured`), matching the stored fields. A deck preamble is read with COLLECT_ALL recovery, so jobs needing a skipped statement still expand it.

CodeRabbit on PR 140, third review (2026-12-09): External copybook members: `.cpy`, `.copy`, `.dcl` and no extension, chosen in that order when a member has several (`_ExternalMembers._SUFFIXES`, the expander's order). The configured copybook_path order applies to COBOL COPY only; PL/I and assembler includes keep the nearest member.

CodeRabbit on PR 140, fourth review (2026-12-09): External copybook members are looked up for COBOL `includes` rows only: a PL/I `%INCLUDE` stays unresolved rather than taking a member from a `[cobol.project]` folder.

Second 2026-12-09 bug hunt: `discover` leaves out a file whose link leads outside the scanned root, so the database
(and the agent tools reading it) never stores what lies outside.

Second 2026-12-09 install/CLI bug hunt (tests/scan/test_bug_hunt_1209b_install.py):
- `blast_entry_points` counts the entry points whose flow reaches a file without an EXEC CICS
  XCTL on the way (`metrics.entry_points_reaching`, also in `scan.api`; `lu docs` reads it).
- Job summaries leave library DDs (STEPLIB, JOBLIB, IMS libraries, PROCLIB) out of "Reads".
- `lu metrics --by complexity|fan-in|dead|lint` prints the key on each row.
- Stored results hold while a file's content does (content stamps), so a touch costs ~2 s,
  not a re-parse.

Second 2026-12-09 bug hunt follow-up: the overview reads `lint_issues` only when the database has the column (an older one still answers `--by risk`); test_scan_audit_fixes stamps with `facts_stamp`.

CodeRabbit on PR 142 (2026-12-09): The scan reads each job of a submitted DD (`split_deck`) and places it at its own DD's lines (`_submitted_start`), so two DDs with the same JOB card keep their own lines.

CodeRabbit on PR 142 (2026-12-09): Assembler `OPEN (DCB,OUTPUT)` takes an option without parentheses. A PL/I variable assigned from a non-literal has no one known value (`_OVERWRITTEN`); PACKAGE exports blank strings before counting DO/END. DL/I: before the SSA positions only an SSA-qualified literal (`SEG (..)`, `SEG *..`) counts when the function code is unknown, so an I/O area INIT is no segment. `[cobol.lint]` is cached per stamp of each lucille.toml at or above the folder. Nested copybooks resolve in rounds until nothing moves. A flow statement whose origin is a copybook gets no line (NULL), since the row is stored under the program. A link-edit SYSLMOD write still counts as a write. `entry_points_reaching` walks a file graph without XCTL edges. testdata: a READ INTO group must start where its first field does; a key in the padding past a short INTO record is filled only when the key is DISPLAY.

CodeRabbit round 3 on PR 142 (2026-12-10): DL/I: an uncounted call with an unknown function may have SSAs from index 3. A flow origin matches the program by full path (a bare name only when it has no folder). The `[cobol.lint]` cache stamps pyproject.toml too. testdata: a group key is text only when all its elementary items are DISPLAY.

2026-12-10 bug hunt (`tests/scan/test_bug_hunt_1210_scan.py`): `runner._reuse` checks discovered `language` (and `kind` for `cobol`/`pl1`); `cobol_sql.py` skips host-variable `CALL :var` procedure extraction and uses `write_verb` for `FROM FINAL TABLE (UPDATE/DELETE)` database rows; `cobol.py` and `cobol_data.py` include `target_kind` in CICS dedupe keys and skip empty CICS literals (`cobol_screens.py` and `cics_text.py` too); `defs.py` skips unnamed DDL views/aliases; `pl1.py` ignores `EXEC` in `PACKAGE` block depth; `asm.py` stops 72-column banner comments from swallowing the next statement and preserves word boundaries on continued non-comma lines; `rexx.py` reads `ALLOCATE` disposition outside quotes/parens; `rules.py` splits `SET ... TO TRUE` and `STRING ... INTO` case-insensitively (and spaces in `SET`); `traits.py` strips fixed-format `*>` comments and bounds `return_transid` before `END-EXEC`; `measures.py` slices fixed-format copybook lines past column 7 (handling `D` debug lines and `-` continuations); `metrics.py` keys multi-job deck step programs, open modes, and step order by `(file_id, job, step)`; `datasets.py` uppercases `ddname` in `_lookup`; `testdata/plan.py` and `testdata/build.py` decode source files via `discover.decode` (supporting cp037 and `IFILE`/`OFILE` with `@#$` DD names in `REPRO`), and `testdata/match.py` refuses `_rebuild` when any covering feed is empty.

CodeRabbit on PR 144 (2026-12-10): `runner.EXTRACT_VERSION` bumped to `22` so incremental scans re-extract files affected by the 2026-12-10 fixes; `asm._comment_continues` restricts banner rejection to actual banner records (`_is_banner`), preserving ordinary comment continuations with `*` in column 72; `rules._before_into` matches `INTO` case-insensitively only outside quoted literals and `rules._set_targets` skips `OF`/`IN` qualifier chains (and subscripts) on `SET ... TO TRUE`; `traits._strip_inline_comment` strips `*>` only outside single- or double-quoted COBOL literals (with doubled-quote escapes), `traits.opening_traits` masks quoted literals before `_STARTUP` (so `CHANNEL('END-EXEC')` does not truncate `return_transid`), and `traits._opening_entries` ignores `ENTRY` occurrences inside quoted literals.

2026-12-12 (bug hunt 1212, `EXTRACT_VERSION` 25): `runner._prepare` indexes the checkout's control members (`jcl_api.is_control_member`: a control suffix, or none / `.txt` in a `ctl/`-like folder) in `_Inputs.controls`; `jcl.extract_job(..., controls)` attaches them (`_attach_controls`) and records `ctl:NAME` reads, which `_jcl_context` fingerprints by the nearest member's text (`_control_context`). `jcl_datasets.command_named_rows` stores `names_dataset` rows for the datasets TSO, ADRDSSU, IEHPROGM, FTP and BPXBATCH commands name (`command`, `use` read/write/delete). A job copying a library member to INTRDR gets an `executes` row of that job (`_member_submissions`, `via: INTRDR`). `metrics._touch_mode` drops every `scratch` DD row from `dataset_touches` (a work dataset cataloged and deleted in the job, a `(NEW,PASS)` read next step). Steps an IF never runs touch nothing (`jcl_api.always_bypassed_steps`).

2026-12-12 (bug hunt 1212): `lu testdata`: `Plan.unique` (ALTERNATE RECORD KEY without DUPLICATES, IDCAMS AIX UNIQUEKEY) gives each such key one record per value (`build._distinct_alternates`); an ALTERNATE RECORD KEY is a key fields are linked to (READ KEY IS); MOVE CORRESPONDING is followed; a text key fed by a zoned numeric field holds digits and links to it; a value a program carries into a file it writes takes that field's links (`plan._carried_links`, CardDemo DALYTRAN to TRANTYPE); twins take a link to a file of another record. A default database in a copied checkout's .lucille is scanned again from the copy (`map_cli._refresh`).

2026-12-12 (bug hunt 1212, parsers and scan): config `proc_path` folders outside the checkout feed the PROC expansion (`runner._add_configured_procs`; rows to them are `external` with a path) and a CALL of a config `abend_programs` routine is `system` ("abend routine"). `discover._cobol_kind` ignores comment lines, so a banner saying PROGRAM-ID or "X DIVISION" no longer makes a `.cbl` copybook a program. `sniff` files an extensionless member of only EQU/DS/DC as an assembler COPY member and one opening with a PL/I `DCL` as a PL/I include member; `.dclgen` and `.cblcpy` are COBOL copybook suffixes. Assembler: a plain `OPEN (ACB)` takes the ACB's MACRF (OUT writes), `GET/PUT RPL=` names the RPL's ACB, and a DCB/ACB a COPY member defines gives the program a row with no DD that `asm.link_copy_blocks` completes from the member after resolution (every scan, so reused programs are linked again). Reachability: `reachability.reached_file_ids` is the one answer `unreachable` and the `unused_code` table read: an ENTRY statement is no root (and alone does not switch the unreachable list on), and a program sharing its name with a reached one counts as reached (which copy a step loads is unknown); `reached_by` leaves XCTL edges out (`metrics.entry_points_reaching`), so a menu XCTLing to every screen no longer gives every online program every transaction. The overview's unreachable line shows a path for a name two files share.

2026-12-12 (bug hunt 1212, floorplan side): a PROC's dataset rows whose DSN a symbol made (`&HLQ..X` at the PROC's default) are marked `symbol_default` (`jcl._mark_symbol_defaults`) and dropped when a job in the checkout runs the PROC (`runner._drop_proc_defaults`): `PROC HLQ=TEST` run with `HLQ=PROD` no longer makes `TEST.DAILY.OUT` appear in impact, CRUD, metrics and docs. `metrics_cli.open_database` takes a default database path (for `lu docs FOLDER`).

2026-12-13: `_drop_proc_defaults` keeps a symbol-default dataset that a job running the PROC also touches (its default kept); only one every running job overrides is dropped. `tools/scan_bench.py` resolves links strictly (a loop resolves to itself on Python 3.13). Tests reading another language's internals moved to `tests/jcl/` and `tests/cobol/unit/test_bug_hunt_1212.py`.

2026-12-13 (PR 152 review): control members linked outside the checkout are not read; an unreadable proc_path library is logged and skipped, and only its `.jcl`/`.prc`/`.proc`/extensionless files are members; `abend_programs` marks only CALLs of a program name, not of a variable; DFHCSDUP cards from a control member point at the SYSIN DD's line; `names_dataset` rows deduplicate on name, command and use. `reached_file_ids` walks the calls of every same-name copy of a reached program (one recursive term over `temp._lu_edges`, connections plus same-name pairs, so SQLite before 3.34 runs it). Assembler COPY members are followed through nested COPYs. `sniff` reads a PL/I include past leading comments. testdata: unique alternate keys are settled after links (`_settle_alternates` re-points links whose key record went, rounds until none goes), fresh unique values keep to a digits-only field, an edited numeric key does not link to digits, `WRITE ... FROM` keeps the FROM item's offset (`written_from` holds `(fd, offset, length)`), and carried links need the two files in one run (`together`).

2026-12-13 (PR 152 review, third round): `discover` keeps the one `_PLI_COMMENT` (an unclosed comment runs to the end of the bytes read). `reached_file_ids` uses `temp._lu_edges` and one recursive term. `_settle_alternates` runs until no record goes (cap `_SETTLE_ROUNDS`, noted if reached).

2026-12-13 (PR 152 review, fourth round): `_holds_scanned_files` wants most sampled files (up to 50) to be in the folder (content not compared: copies get edited); a copied checkout's database that cannot be scanned again is refused by `_refresh` (map and metrics), not read as the original's. `_repoint_links` repeats until a chain of links settles (`gone_from` per source).

2026-12-13 (PR 152 review): control members linked outside the checkout are not read; an unreadable proc_path library is logged and skipped, and only its `.jcl`/`.prc`/`.proc`/extensionless files are members; `abend_programs` marks only CALLs of a program name, not of a variable; DFHCSDUP cards from a control member point at the SYSIN DD's line; `names_dataset` rows deduplicate on name, command and use. `reached_file_ids` walks the calls of every same-name copy of a reached program (a second recursive term over `temp._lu_programs`). Assembler COPY members are followed through nested COPYs. `sniff` reads a PL/I include past leading comments. testdata: unique alternate keys are settled after links (`_settle_alternates` re-points links whose key record went, a few rounds), fresh unique values keep to a digits-only field, an edited numeric key does not link to digits, `WRITE ... FROM` keeps the FROM item's offset (`written_from` holds `(fd, offset, length)`), and carried links need the two files in one run (`together`).

2026-12-13 (bug hunt 1213): the scan reads JCL INCLUDE members (job level and inside a PROC; `jcl._ScanMembers`) and keeps their steps and DDs. REXX: `EXECIO DISKW` writes (and `DISKR` reads) its DD; ALLOC concatenations give a row per dataset; TSO DELETE/RENAME, a SUBMIT library from a variable (`?`), bare ADDRESS toggles; message strings no longer parse as DSNREXX SQL; XRANGE is a built-in, not a call; `discover` needs REXX as a word in the first comment. A copybook twin differing only by case or suffix resolves to one file for both the row and the data items (`resolve._expander_order`). `[cobol.limits]` file size and timeout apply to `lu scan` (an oversize file fails with a reason; a timeout runs files in workers). An exec nobody runs is in `unused_code`. `RETURN TRANSID(EIBTRNID)` gives a row per CSD transaction of the program. Testdata: a key MOVE between different sizes or usages links when the values fit (unless an intermediate field is changed by ADD/COMPUTE/...), a giver's 88 values win, FD `RECORD CONTAINS` sets the LRECL, a dataset read with two lengths gets a note, `_BLOCK_NAME` skips only records of two fields or fewer, and a GDG layout is marked `gdg`. `EXTRACT_VERSION` 26.

CodeRabbit on PR 154 (2026-12-13): `[cobol.limits]` max file size is applied before files are read (`_prepare`), and with no worker pool a timeout fails the files left (`_extract_left`); an EIBTRNID transaction resolves only to one its own program runs (`_drop_others_transactions`). REXX: SQL comes from the variables DSNREXX commands name (`:VAR`), EXECIO reads the last ALLOC of its DD at or before it, and an exec with a PL/I-shaped internal procedure is still REXX (`discover._PLI_MAIN_OPTIONS` needs `OPTIONS(`). A deck preamble's INCLUDE members are read (`inc:` reads). Dataset metadata looks up the name without the IDCAMS failure suffix. A copybook spelled exactly as the COPY name comes first in its folder (`resolve._expander_order`). Testdata: `_share` notes an empty pool, keeps the giver's values to the pool, `_fitting` checks integer digits and text length; `_moved_from` sees a change to the final target; an unchanged link wins over a changed one across programs. On a file system that ignores letter case (`runner._folds_case`: a scanned path answers to its swapped-case spelling as the same file), `resolve(fold_case=True)` ranks copybook case twins by folder, as the expander's probe opens either: the `includes` row and the stored fields name the same file on macOS and Windows.

CodeRabbit round 2 on PR 154 (2026-12-13): a COPY spelled with its suffix (`COPY 'CUSTREC.cpy'`) keeps that spelling in `detail['written']` and the resolver probes it first; SQL a DSNREXX command names is kept whatever its shape; a record field changed between its READ and the MOVE marks the link changed; `_fitting` drops values a P-scaled field cannot hold exactly; a giver that is its file's key leaves out records instead of repeating a key; a group no value fits is not a link (`_share` returns False) and its fields are masked.

CodeRabbit round 3 on PR 154 (2026-12-13): a REXX EXECIO takes the ALLOCATE of its DD in force by command order, not line (`_Reader.allocated` / `commands`), so two ALLOCs on one line `;` apart stay apart; `lu testdata` keeps a group no value fits out of `match_keys` too, so a composite key never copies its value.

CodeRabbit round 4 on PR 154 (2026-12-13): an EXECIO finds its DD's allocation by binary search over the allocations in source order (linear in commands, not quadratic); on a case-blind file system the resolver's first probe compares the whole COPY operand as written (`custrec.cpy` takes `CUSTREC.cpy` over a bare `CUSTREC`).

CodeRabbit round 4 on PR 154 (2026-12-13): `lu testdata` `link()` keeps the records a giver key leaves out (`_note_lost_rows`) and, after the groups, re-points every linked field holding one of their values (`_with_lost` + `_repoint_links`), so a value an earlier group shared does not point at a record that went.

CodeRabbit round 5 on PR 154 (2026-12-13): the left-out-record repair in `link()` runs after declined groups' links are dropped, so a declined group's fields keep their own values.

CodeRabbit round 6 on PR 154 (2026-12-13): `_repoint_once` re-points a source field that is its file's own key only to a value no other record of that file holds (`_repoint_key`); a record with none left goes, and the values it held count as gone from every link target in its file, so `finish` (one record per key) drops nothing a link still needs (the regression runs `finish`).

2026-12-13 (PR 152 review, fifth round): `_walked_edges` joins same-name programs through the lowest id both ways (edges linear in the copies). `_distinct_alternates` handles a group alternate key (`Table.fields_in`): the pair is made unique by varying its last unlinked field.

2026-12-13 (PR 155, CodeRabbit's last review of PR 152): `test_bug_hunt_1212_scan` covers an unsure deactivation outliving a later assignment.

- 2026-12-13 (PR 155 review): testdata unique alternate keys: every key repaired in passes until none changes (an overlapping key stays unique), a fresh value tried per group-key prefix.

- 2026-12-13 (PR 155 review, architecture items): EXTRACT_VERSION 26 (PL/I, cp redirection and IEBCOPY extraction changed, so stored facts are read again); a unique-key repair never varies a field in the record key, so `finish` drops no record a link uses.

- 2026-12-13 (PR 155, second review): testdata unique keys: each free field of a group key is tried (last first, fresh values made lazily); records whose key bytes repeat once encoded keep one; settlement prunes record-key repeats each round so the last `finish` drops no linked record. Scan: a file whose read or stat failed is stored with no hash, so the next incremental scan reads it again.

- 2026-12-13 (PR 155, third review): with --mask-pii, settlement leaves repeats out instead of giving raw generator values (`vary=False`).

- 2026-12-13 (PR 155, follow-up): testdata unique keys: a byte-level repeat (two texts, one encoding) first takes a fresh value in a field the key may vary (`_encoded_repair`), checked on the bytes, before the record is left out.

- 2026-12-14 (issue #160, dataset relations): `lucille.scan.relations` (schema version 12) stores derived directed `data_relations` rows (`source_name`, `source_kind`, `target_name`, `target_kind`, `program`, `program_file_id`, `job`, `job_file_id`, `step`, `via`, `confidence`, `detail_json`) across sequential/GDG datasets (`dataset`), VSAM clusters/AIXs (`vsam`), DB2 tables/views (`db2_table`), IMS segments/databases (`ims_segment` / `ims_db`), and unmapped CICS files (`cics_file`). Covers JCL utility steps (`SORT`, `ICETOOL`, `IDCAMS REPRO`/`DEFINE AIX`, `IEBGENER`, ...), batch program steps (including transitive non-XCTL callees, COBOL `SORT USING/GIVING`, and intra-job `&&TEMP` / scratch dataset forwarding), online CICS/IMS/standalone programs, DB2 DDL views/aliases, and optional `field_flows` evidence. `lucille.scan.api` exports `DataRelation`, `LineageNode`, `StoreLineage`, `RelationFile`, `RelationConn`, `derive_relations`, `load_relations`, `list_stores`, `lineage_from_relations`, and `query_lineage` (multi-hop upstream/downstream BFS with cycle protection).

- 2026-12-14 (CodeRabbit on PR 165): `data_relations` derivation: an IMS segment name two DBDs define is stored as `DBD.SEGMENT` when the call names its DBD and stays bare (no DBD) when it does not (`_segment_store`, `_build_segment_dbd` assigns a default DBD only when one DBD defines the name); a temporary DD takes its direction from how the step's programs open it (`READS_FILE`/`WRITES_FILE` `ddname`, `_build_program_dd_directions`; `OPEN EXTEND` and `DISP=MOD` append, keeping earlier origins); an ICETOOL output DD feeds only from its operator's `FROM` DDs (`written_from` on the DD row, from `lucille.jcl.api.utility_output_sources`); job DD rows of a step in an IF carry `branch` (`IF1.THEN/IF2.ELSE`, `scan.jcl._branch_paths`), and a temporary dataset written in one branch keeps the origins another branch wrote (`_forward_temp_origins`); relations dedupe on program and job file ids too (`relation_key`); lineage reports a cycle only for an edge inside a strongly connected component (`_components`), not for a DAG that joins again. `write_relations` replaces the stored rows (re-runnable) and records `relations_error` in the last `scans.detail_json` (`relations_failed`), which `map_cli._up_to_date` reads to scan again; `write_database` derives relations after `results.carry`, and the runner re-derives them (`rewrite_relations`) once `results.fill` stored field flows. `ScanSummary.data_relations`/`relations_error` come after `results` (positional order kept). `store.load_previous` keeps the `scans` history of a database of another schema version. `EXTRACT_VERSION` 28 (the new `branch` and `written_from` detail keys).
- 2026-12-14 (CodeRabbit's second review of PR 165): `scan.jcl._branch_paths` walks the expanded job, so an IF inside a PROC counts once per call, and a step whose own `COND=` may bypass it (anything but `COND=EVEN` alone, `_cond_optional`) ends its path with `<STEP>.COND`, so it never replaces a temporary dataset's earlier origins; a PROC call's expanded rows follow its call row (`_place_expanded`), so relations hand temporaries on in execution order. `_build_program_dd_directions` keeps `extend` and `replace` (OPEN OUTPUT, or a write of unknown mode) apart, so a step appends only when no program of it opens the DD OUTPUT. A segment two DBDs define and the call does not qualify is resolved through the program's PSBs (a JCL `psb` detail on its `executes` row, or the PSB named like the program; `_build_program_segment_dbds`) when they leave one DBD, else stored as `SEGMENT@PROGRAM`, so two programs' unresolved uses never join. `scans.detail_json` records `extract_version`, and `map_cli._up_to_date` (`_same_extractor`) scans again a database another extractor wrote. `rewrite_relations` commits a `REWRITE_PENDING` `relations_error` first and clears it in the transaction that replaces the rows (`BEGIN IMMEDIATE`; `_write_relations` runs the schema script only where the table is missing, since `executescript` commits); the runner passes its `started_at` (`scan_started`), and a database whose last scan is another's by then is left alone (`_owned`, returns None). `EXTRACT_VERSION` 29.
- 2026-12-14 (CodeRabbit's third review of PR 165): an unresolved shared segment is `SEGMENT@<program path>` when two program files share the name (`_Context.owner_of`); `segment_stores(files, conns)` (exported) names every DL/I use's store as the relations do. Each scan run records a fresh token, `scans.detail_json` `run_id` (`relations.RUN_ID`, `scanned_by`), not a whole-second start time. `results.fill(root, db, run_id)` / `write_tables` hold `BEGIN IMMEDIATE`, leave a database another run's scan owns by then alone (`{"superseded": True}`), and when they add field flows derive the relations again in the same transaction (`data_relations`, `relations_error` in their counts), so no reader sees flows without the relations they corroborate; the runner no longer calls `rewrite_relations` (kept, with its pending mark, for other callers; it now takes `run_id`).
- 2026-12-14 (CodeRabbit's replies on the third review of PR 165): `_resolve_store_key` matches store names without regard to case, so `lineage_from_relations` / `query_lineage` find an unresolved `SEG@app1/W.cbl` store (its path keeps its case) asked for as stored or in capitals, with or without a kind; a store spelled exactly as asked wins over one whose path differs only by case (`_case_hits`). A derive that fails inside `results.write_tables` rolls back the field flows with it (`test_a_failed_relation_derive_publishes_no_field_flows`).
- 2026-12-14 (CodeRabbit's fifth review of PR 165): `_Context.owner_of` writes a path owner with a `/` always (`./PAYROLL` for a root file), so an unresolved `SEG@<path>` never spells another program's `SEG@<name>` (`test_scan_relations_review5.py`).

## PostgreSQL backend (issue #158)

SQLite (`sqlite3`, zero core dependencies) remains the default scan database. PostgreSQL is supported via the optional `[postgres]` extra (`pip install 'lucille[postgres]'`, installing `psycopg[binary]>=3.1`).

* **Target resolution (`lucille.core.db.resolve_db`)**: `--db postgresql://...` (or `postgres://...`) overrides `LUCILLE_DB_URL`, which overrides `[scan] db` in `lucille.toml` (`[tool.lucille.scan]`), falling back to `.lucille/lucille-connections.db`. Passwords are masked by `redact_db_url` in summaries and error messages. Using a PostgreSQL URL without the optional extra raises `PostgresUnavailableError` (exit 2 from CLI commands) with the install hint. `lucille.scan.db._connect_postgres` calls `lucille.core.db.open_postgres` (lock waits bounded by the timeout; driver text scrubbed of the URL's secrets, its exception not chained). `map_cli._open` reads the graph inside `read_snapshot`, so entry points and call trees never mix two scans' tables.
* **Connection factory (`src/lucille/scan/db.py`, re-exported via `lucille.scan.api` as `connect_database` and `db_exists`)**: opens SQLite directly via `sqlite3.connect` (percent-encoded `?mode=ro` URI when `readonly=True`) and PostgreSQL lazily via `psycopg.connect` wrapped in `PostgresConnection` (`autocommit=True` plus `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY` when `readonly=True`).
* **Atomic write (`store._write_postgres`)**: populates a staging schema inside one transaction, carries `file_results` and scope tables via `results.carry_postgres`, and swaps objects into the target schema via `ALTER TABLE/VIEW ... SET SCHEMA` before `COMMIT`. When the role lacks `CREATE SCHEMA` privileges, falls back to an in-schema transaction snapshotting prior rows into `CREATE TEMP TABLE ... ON COMMIT DROP` tables.
* **CodeRabbit on PR 182**: `lu metrics` (and `lu testdata`, `lu docs` through `open_metrics_database`) read inside one `read_snapshot` (exported by `lucille.scan.api`), so a PostgreSQL scan landing between two SELECTs cannot pair one file's id with another's metrics; `relations._record_outcome` runs in `SAVEPOINT relation_outcome` and rolls back to it when the update fails (a failed statement aborts a PostgreSQL transaction); the fill's commands get a PostgreSQL URL without its password and the password as `PGPASSWORD` (`results._commands`, `fill`), never on a command line; a fill that fails records `results_error` in the last `scans.detail_json` (`results._mark_incomplete`, `RESULTS_ERROR`, `results_failed`), which `map_cli._up_to_date` and, for a PostgreSQL database `_scan_first` keeps, `map_cli._incomplete` treat as a reason to scan again. `_write_relations` creates `data_relations` inside `SAVEPOINT relation_schema` on PostgreSQL, so a failed CREATE leaves the scan's rows committable. The fake psycopg (`tests/scan/test_postgres.py`) refuses `PRAGMA` and `sqlite_master`, as a real server does, and its swap checks that every staged table and view was moved out of the staging schema. Pinned by `tests/scan/test_postgres_review182.py`.
* **Scan lock (merge of PR 179)**: `runner.scan_repository` takes `lucille.scan.lock.held` only for a database file; a PostgreSQL URL needs no lock file, since its write is one transaction that replaces the tables whole (two concurrent PostgreSQL scans are not serialised: the later commit wins).
* **Dataflow relations on PostgreSQL (merge of PR 165 into PR 166)**: `relations.py` takes any `DbConnection`: `table_columns` / `has_table` replace `PRAGMA table_info` and `sqlite_master`, `exec_script` creates `data_relations` (`id` becomes an identity column), errors are `DB_ERRORS`, and `rewrite_relations` / `results.write_tables` open the database through `scan.db.connect` and take SQLite's write lock (`BEGIN IMMEDIATE`, `_begin_write`) only on SQLite. Both `_write_sqlite` and `_write_postgres` derive the relations after the carried field flows (`store._add_relations`; in the staging schema before the swap, or in the in-schema fallback), and `data_relations` is among `_LUCILLE_TABLES`. Pinned by `tests/scan/test_postgres_relations.py` (both write modes: stored rows, `query_lineage`, an incremental rescan that replaces them, and `rewrite_relations` on a URL; the floorplan side is `tests/workspace/floorplan/test_scan_data_postgres.py`, kept out of the scan tests by `tests/test_public_imports.py`).
* **CodeRabbit round 3 on PR 182**: a PostgreSQL target whose last scan left `results_error` is scanned again from the repository it records (`map_cli._rescan_incomplete`, `_scanned_root`), never from the current folder, which would replace another repository's scan; with that repository gone the command fails and says to run `lu scan` there. A fill that is stopped (Ctrl+C, SIGTERM) while its commands run or its tables are written marks the already committed scan row `results_error` too (`results.fill`, `_STOPPED`), so the next command scans again; a hard kill still leaves it unmarked. The fill's probe logs the database through `redact_db_url`. The fake psycopg models an aborted transaction inside a read snapshot (every statement but a savepoint rollback fails, `info.transaction_status`). Pinned by `tests/scan/test_postgres_review182.py`.
* **Faster scans (merge of PR 181)**: `_fill` creates the results tables with `results.SCHEMA_FIRST` on both backends, and `results.create_deferred_indexes` builds the rest after the carry-over (in the staging schema before the swap, or in the in-schema fallback; it commits only on SQLite, leaving PostgreSQL's one transaction to `_write_postgres`). `write_tables` sets `PRAGMA synchronous` and `BEGIN IMMEDIATE` only on SQLite; its bulk path (`_insert_table_rows_indexed`) drops and rebuilds the `data_items` / `field_flows` indexes inside the transaction on either backend, rebuilding them after a failure only on SQLite (a failed PostgreSQL transaction takes no more statements and its rollback restores them), and `_insert_table_rows` orders by `_results_order_col`. The fill's commands get `SCAN_FILL_ENV` plus `PGPASSWORD` for a PostgreSQL URL. Pinned by `tests/scan/test_postgres_merge181.py`.
* **PostgreSQL foreign-schema guard (`store.check_postgres_target`)**: a target schema without the `schema_meta` **base table** that holds a Lucille-owned table or view name (`_LUCILLE_TABLES` or `_LUCILLE_VIEWS`, checked in the combined `list_tables`/`list_relations` set) is refused with `ForeignTablesError`, since replacing the scan drops both by name with `CASCADE`; the message names the clashing tables/views. A view named `schema_meta` does not establish Lucille ownership and is itself a clash.
* **Dialect parity**: schema version lives in `schema_meta` (`user_version`) on PostgreSQL; `data_items` quotes `"offset"`; `reachability.reached_file_ids` uses a pure read-only `WITH RECURSIVE ... AS MATERIALIZED` CTE (`_reached_file_ids_postgres`) on PostgreSQL; `file_results` adds an identity `seq` column on PostgreSQL for recency ordering. Pinned by `tests/core/test_db.py` and `tests/scan/test_postgres.py` (offline SQLite-backed parity for both write modes plus optional live test gated on `LUCILLE_TEST_PG_URL`).

2026-12-14 (bug hunt 1214): JCL rows for DB2 utility SQL (`_db2_table_rows`: reads_table/writes_table per step), IDCAMS/IEBCOPY pairs and abend-only steps (`_mark_failure_only`); IMS traits need a GU for a message program; `EXTRACT_VERSION` 31. `lu scan`: `--db ""` is a usage error, results/entry points/metrics not stored exit 1 (`cli._incomplete`), a fill another scan superseded says so (`results._SUPERSEDED`), a PostgreSQL schema holding Lucille-named tables but no `schema_meta` is refused (`store.check_postgres_target`, `ForeignTablesError`), PostgreSQL INTEGER columns are BIGINT, `[scan] db` is relative to lucille.toml. Metrics number only real steps (an INTRDR submit row takes none; NULL lines last on both backends) and GROUP BY reads are ordered. A PROC's `MBR=TEMPNAME` executes row is dropped. Testdata: keys passed to an I/O module through CALL USING are linked (`_call_links`, `_caller_links`), subscripted MOVEs link per occurrence (`occurrences`), SORT/MERGE USING/GIVING, RELEASE FROM and RETURN INTO carry keys (`_CARRIES`), a dataset a step creates counts as written. Tests: `test_bug_hunt_1214_{jcl,scan,testdata}.py`. 2026-12-17: fill timeout kills the whole process tree (`results._Fill.wait` via `_kill_group`), many copybook folders travel in a temporary `--config` file, the PostgreSQL guard checks Lucille's view names too (`list_relations`), `_open_err_file`/`_close_err_file` back fill stderr with a named temporary file on Windows so `_last_logged` opens an independent read handle without touching the child's offset, and a reader refuses an existing directory as `--db` before scanning. Tests: `tests/scan/test_bug_hunt_1217_scan.py`.

CodeRabbit on PR 192 (2026-12-15): fill commands are read after however many words start Lucille (`results._words`, the binary's three), store refs dedupe with `written_from` (two LOADs from different inputs stay two writes), and the testdata plan keeps CALL arguments per call site (`program.args[(callee, n)][line]`).

CodeRabbit on PR 192, second batch (2026-12-15): a CALL-derived testdata link carries the callee's change marker too (`_reached_changes`: `MOVE LK-KEY TO CUST-ID` then `ADD 1 TO CUST-ID` in the I/O module), so it is declined like a change in the caller.

CodeRabbit on PR 192, review body (2026-12-15): `lu scan` exits 1 when the data relations were not stored; a BMP application with no transaction and no job keeps its `DLITCBL` entry (only a job, a transaction or a message-region application replaces it); only a region controller's PARM `TEMPNAME` (`via`) is dropped from a PROC, never `EXEC PGM=TEMPNAME`; an IMS step keeps its DDs when a reachable program opens a file by `ASSIGN USING` (a `ddname` that is no DD name); the AIB IOPCB evidence needs the called AIB's own `AIBRSNM1`, not written by any statement; testdata offsets multiply over every repeated ancestor, and a table MOVE into a shorter target stays inexact (it may be a slice).

2026-12-15 (PR 192 review): a COBOL file with `ASSIGN USING` carries `assign_using` in its scan detail; relations then keys the program's DDs with `_RUNTIME_DD`, so an IMS step keeps every DD even when the data item is spelled like a DD name. `_dedupe_refs` merges the `pair_keys` of refs it folds (`T` and `APP.T` of one DSNTIAUL). Tests: the parametrised ASSIGN USING and INITIALIZE cases in test_bug_hunt_1214_jcl.py / test_bug_hunt_1214_testdata.py.

2026-12-15 (PR 192 review, round 3): the AIB I/O-PCB evidence (`traits._aib_io_pcb_read`) is dropped by any write that may reach the AIB's AIBRSNM1: STRING INTO / UNSTRING INTO receivers, a qualifier chain within the AIB, an unqualified AIBRSNM1 (a MOVE target keeps no qualifier), or a write of the AIB or a group above it. The PROC TEMPNAME default is dropped only for an IMS region PARM (detail `region`), so IRXJCL PARM='TEMPNAME' stays.

2026-12-15 (PR 195 review): EXTRACT_VERSION 32, so a scan made before IEBCOPY groups were composed in statement order (and before INITIALIZE in-place lineage) is redone, not carried forward.

2026-12-19 (failure-mode hardening): `entry_points._json` coerces non-dict JSON payloads in `files.traits_json` and `connections.detail_json` to `{}` so `lu entry-points` and `lu call-tree` do not raise `AttributeError` on corrupted rows. `metrics_cli` decodes JSON columns (`reasons_json`, `dead_json`, `unused_json`, `detail_json`, `defines_json`, `names_json`) through `_json_list` / `_json_dict` so malformed or wrong-type JSON falls back to `[]` / `{}` instead of raising `JSONDecodeError`. `runner._resolve_db_path` converts `--db` symlink loops to `OSError(ELOOP)` across Python 3.11–3.14 (caught as exit 2 by `cli.main` and `map_cli._scan_first`), `cli._log_file_problem` rejects symlink-loop `--log-file` targets, and sibling `Path.resolve()` calls in `runner.py` / `cli.py` guard against `(OSError, RuntimeError)` via `_safe_resolve`. Pinned by `tests/scan/test_scan_failure_modes.py`.
