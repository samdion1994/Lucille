---
type: Pipeline
title: JCL Parsing Pipeline
description: Seven-stage pipeline that transforms raw JCL text into a structured Job object; stages 1, 3, 4, and 5 always run.
tags: [parsing, pipeline, core]
timestamp: 2026-11-30T17:45:00Z
---

# Overview

`parse_jcl(source)` drives the pipeline. Stages 1, 3, 4, and 5 always run (stage 5 inside stage 4). Stage 2 runs only when the source has an `// INCLUDE`; stages 6 and 7 are separate calls.

```
Input (string / file / IO)
  → [1] read_source()                     utils.py          — a str is always content, a Path is read, a file-like is read(); file reads try utf-8 (BOM dropped) → cp1252 → latin-1
  → [2] resolve_includes_with_origins()   include_loader.py [optional] — expands // INCLUDE (parser._expand_includes), before continuation merging so member records are merged too
  → [3] ContinuationLineHandler.merge_continuation_lines() continuation_handler.py — merges col-71 continuations (called from _source_scanner.merge_source_lines)
  → [4] parse_jcl() core loop             parser.py         — orchestrates; the source pre-scan lives in _source_scanner.py, statement-line parsing lives in _statement_parser.py, model assembly in _job_builder.py (JobBuilder) + _model_factories.py, post-parse passes in _post_parse.py
  → [5] ParameterParser                   parameter_ast.py  — splits each statement's operands (from _statement_parser, during stage 4); typed DCB/SPACE ASTs are built lazily by dd.dcb / dd.space
  → [6] validate_jcl()                    parser.py → validators.py [optional] — structural checks (CLI: `lu jcl analyze FILE --validate`; `lu jcl check syntax` is the older spelling, still routed); `validate_jcl_levels(source, levels)` answers several levels from one strict parse (lint asks basic + structure, #197); `parse_jcl_recovering` (`_recovering.py`) finds the in-stream data records once per source, not once per rejected statement
  → [7] explode_job()                     explosion.py      [optional] — PROC + symbol expansion
  → Job object
```

# Key Behaviors

- `parse_jcl()` **never** expands PROCs — call `explode_job()` separately.
- **A `str` source is always JCL text, never a file name** (`utils._read_source_raw`). `parse_jcl("job.jcl")` parses the five characters `job.jcl`; to read a file pass `pathlib.Path("job.jcl")` (a missing `Path` raises `FileNotFoundError`) or an open file object. Guessing (a one-line string that names an existing file) would let uploaded text such as `/etc/passwd` read a server file. Applies to everything that calls `read_source`: `parse_jcl`, `validate_jcl`, `detect_file_type`. A leading UTF-8 BOM is stripped from the content.
- **JES3 continuations** (#185): a JES3 control statement whose operand field ends with a comma is continued by the next `//*` record (operand from column 4, leading blanks dropped); `JobBuilder._continue_jes3` re-parses the merged text (`jes_statements.jes3_continuation_text`, `jes3_continued`) into `jes_statements` / `jes_typed_statements`, so `//*FORMAT ...,` + `//*COPIES=3` keeps `COPIES`. `//*OPERATOR` (free text) and JES2 `/*` statements are never continued.
- **JES3 `//*DATASET` data** (#162): under `standard` and `jes3`, `merge_source_lines(content, dialect)` marks the records after a `//*DATASET` that codes `DDNAME=` (one without it is an ordinary comment such as `//*DATASET DEFINITIONS FOR ...`, #164) up to `//*ENDDATASET` (or the record starting with its `END=` terminator) as `ScannedSource.jes3_data_indices`; the parse loop hands them to `JobBuilder.handle_jes3_data`, which appends them to that statement's `Jes3ControlStatement.data` (the `END=` terminator record is not kept). They never open an implicit SYSIN and are never parsed or validated as JCL; `resolve_includes` leaves an INCLUDE among them alone. With no terminator the data runs to the end of the source and `Line N: //*DATASET has no matching //*ENDDATASET; ...` is warned. Under `jes2` `//*` is only a comment, as before.
- In-stream data opens only on `DD *` / `DD DATA`: `utils.instream_delimiter(parameters)` is the one rule both the source pre-scan (`merge_source_lines`) and `JobBuilder` use, so a `DLM=` on any other DD (or inside a quoted `PATH=`) never opens data.
- **XMIT data is skipped, not parsed** (#117). The records after `//name XMIT` and JES2 `/*XMIT node` are a job stream for another node: they end at `/*` or the statement's `DLM=` value, never at a `//` record. The pre-scan (`_source_scanner._RecordClassifier`, `utils.is_jes_xmit`) and `JobBuilder._start_transmitted_data` share the rule (`utils.xmit_delimiter`, `utils.jes_xmit_delimiter`), so transmitted records are neither continuation-merged nor parsed (a remote `JOB` card is not a second JOB statement).
- A `//*` comment (or blank) record between the records of a continued statement is handed to the parse loop *before* that merged statement (`merge_source_lines`), so a continued `DD *,` / `DD DATA,` … `DLM=` never reads it as its first data record or ends its data at it (#58).
- **Records break on `\n`, `\r\n` and `\r` only** — `split_source_lines()` (`lucille.core.lines`, re-exported by `utils` and `lucille.jcl.api`) is the one splitter for source text and in-stream data (parser pre-scan, `validate_jcl`, JCLLIB/strict-DD pre-scans, `resolve_includes` via `keepends=True`, file-type detection, SQL-in-SYSIN scan, CLI data dump). Never use `str.splitlines()` on source: it also breaks on form feed, VT, `\x1c`-`\x1e`, NEL and U+2028/9, which would split a data record and shift every later line number (#62). File decoding tries cp1252 before latin-1 because latin-1 never fails (a Windows-1252 `\x85` ellipsis was read as NEL).
- Unterminated blocks are reported, not silent (#59): an in-stream `PROC` with no `PEND` in a job that has a JOB card adds `Line N: PROC <name> has no PEND; the statements after it were read as part of the procedure` to `job.warnings` (a JOB-less cataloged PROC member needs no PEND and stays silent). End of input still closes in-stream data, silently — unless the unclosed block's records include a `//name EXEC` record, which gets a "was never closed by its delimiter … swallowed JCL statements such as …" warning (`JobBuilder._unclosed_data_warning`).
- **`PEND` closes the PROC scope** (#102): an `IF` opened inside an in-stream `PROC`…`PEND` body and never closed by `ENDIF` stays attached to the procedure, is closed at `PEND`, and adds `Line N: IF block in PROC <name> has no matching ENDIF; closed at PEND (line M)` to `job.warnings` (instead of the end-of-job "no matching ENDIF" warning), so later job steps are not read into that IF. Conversely an `IF` the job opened *before* the `PROC` statement is not visible inside the body: the PROC's steps go to the procedure, and a `THEN`/`ELSE`/`ENDIF` in the body with no IF of its own is warned and ignored (`JobBuilder._innermost_if`).
- **Job-level DDs before the first step** (`SYSCHK`, `JOBCAT`, any DD other than `JOBLIB` and its concatenation, which go to `job.joblib_dds`) are attached to the first *job-level* `EXEC` — never to a step of an in-stream `PROC`…`PEND` defined in between, which would copy them into every expansion of that PROC (#103). A DD inside a PROC body before the procedure's first `EXEC` attaches to that procedure step; with no step before `PEND` it is discarded with a `PROC <name> has DD statement(s) but no EXEC step …` warning.
- External PROC and INCLUDE libraries are read only from `proc_base_path` or `JCL_PROCLIB_PATH`; with neither, the JCLLIB loaders read nothing (the cwd is never searched), and a member over `utils.MAX_LIBRARY_MEMBER_BYTES` (4 MiB) is refused with a warning. Both loaders find a library `MY.PROCLIB` in the folder `MY.PROCLIB/`, then `MY/PROCLIB/`, each also with its names in any case (`my.proclib/`, `my/proclib/`; `utils.library_dirs`, #474, #530; see [advanced/proc-expansion](../advanced/proc-expansion.md)).
- Comment lines (`//*`) are **dropped** — there is no `job.statements` field and no
  `Statement(type="COMMENT")` in the model. The one exception is a JES3 `//*COMMAND`
  control card (`//*MAIN`, `//*ROUTE XEQ`, …), recorded in `job.jes_typed_statements` / `job.jes_statements`. See
  [development/invariants.md](../development/invariants.md) #8.
- JES control statements (`/*JOBPARM`, `/*ROUTE`) are handled in `jes_statements.py`, not in `job.steps`.
- `validate_jcl(source, level=None, config=None, *, proc_base_path=None, enable_external_procs=True)`
  returns a **flat `list[ParseError]`** (empty when
  valid) — not a boolean and not a `(Job, errors)` tuple. It parses with
  `strict_mode=True` internally (minus the strict `job.validate()` raise; it reports
  those findings itself) and discards the `Job`; parse the source separately if
  you need both. `level` is a `ValidationLevel` or its string — `"basic"` (syntax only), `"structure"`,
  or `"semantic"` — defaulting to `config.validation_level`, else `"basic"`.
- SET symbols resolve left-to-right: a SET that redefines a symbol affects only the statements after it (`Step.set_symbols`; `JobBuilder` clears a procedure step's snapshot to `None` only when `(step.set_symbols or {}) == procedure.set_statements`, preserving an empty snapshot taken before a later `SET` inside the PROC body). A reference to a symbol whose *first* SET comes later still resolves against the job's final SET table in the post-parse pass (`SET A=&B.X` then `SET B=1` gives `PARM='&A'` → `1X`), while `job.set_statements` keeps `A` as coded. `_post_parse._scope_for_step` caches resolved SET scopes by snapshot value (`_StepScopeKey`) rather than per step ID, and `_preresolve_set_table` uses a single shared `SymbolScope` with `_resolving` to avoid O(K²) dict copies on SET-heavy jobs (#203). See [development/invariants](../development/invariants.md) #10.
- The post-parse SET pass resolves `DD DSN=`/`DISP=`, EXEC parameters (`PARM=`), and `Step.program` / `Step.procedure` (`EXEC PGM=&NAME`, `EXEC &PROC`), including steps nested in `IF`/`ELSE`; a symbol it cannot resolve is left as written in `program`/`procedure`. Exported in-stream symbol substitution (`_instream_symbols.substitute_instream_symbols(..., at_each_step=True)`, run by both `parse_jcl` and `explode_job`) checks `job.exported_symbols` up front and skips steps whose per-step exported table is empty, so symbols bound per step during PROC expansion substitute even when the job has no top-level `SET`.
- `resolve_includes()` never expands an `// INCLUDE` record that sits inside in-stream data (`DD DATA` / `DLM=`) or a CNTL block — it locates those records with `merge_source_lines`, the parser's own scan. The JCLLIB pre-scan (`jcllib_order`, public through `lucille.jcl.api`; the old name `_extract_jcllib_order` stays an alias) drops quotes around a library name (`ORDER=('MY.PROCLIB')`), as the main parse does, follows a parenthesised list over continuation records (skipping `//*` cards) and takes only each record's operand field, up to the first blank, so the comment after a continued list's comma and the sequence field (columns 73-80) of a numbered card are never names. The agent JCL tools read a job's procedure libraries through it (#547).
- **Line numbers are reported against the main source, not the INCLUDE-expanded text** (#118). `parser._expand_includes` uses `resolve_includes_with_origins` and keeps an `_include_origins.IncludeLineMap`; the scan and the parse loop still run on the expanded text (in-stream / CNTL indices stay consistent), and the translation is applied in one place at the end of `_parse_jcl_core`: `IncludeLineMap.relabel_job()` rewrites `line_number` on every model object of the job (steps, DDs, overrides, IF blocks, in-stream PROCs, OUTPUT / CNTL statements; external and built-in PROCs keep their own member's numbers), `job.unresolved_output_refs` and the `Line N` prefix of `job.warnings`; `relabel_error()` does the same for the `JCLParseError` that ends a parse. A line from the main source keeps its own number; a line read from a member gets the line of the outermost `// INCLUDE` in the main source, and its message names the innermost member and the line within it: `Line 2 (INCLUDE member COMMON, line 3): ...` (`JCLParseError.include_note`; `validate_jcl` appends `(INCLUDE member COMMON, line 3)` to the `ParseError.message`). `job.validate()` findings carry the translated line but no member note.
- In-stream data records are not normalized: `inline_data` keeps columns 72-80 and tabs; an 80-column card image is kept whole, any other record loses its trailing blanks (issue #115). Control-statement readers use `utils.control_card_text()`, which cuts card images to columns 1-71.
- Column 71 is the continuation column. Never pass pre-stripped lines. A quoted string continued from an 80-column record (column 72 blank or not) keeps its blanks through column 71 and resumes in column 16 (see [development/invariants](../development/invariants.md) #1).
- **JCL has no backslash escape.** Inside a quoted string the only escape is a doubled apostrophe (`''`); `ContinuationLineHandler._analyze_line_context` treats `\` as ordinary text, so `// SET DIR='C:\'` closes its string and the next `// SET` stays a statement of its own (#122).
- Stage 4 is split across six modules: `parser.py` holds the public API (`parse_jcl`, `validate_jcl`, `parse_statement` re-export) and the core loop; `_source_scanner.py` holds the pre-scan (`merge_source_lines`: in-stream / CNTL record classification, continuation merge); `_statement_parser.py` holds single-line statement/parameter parsing; `_job_builder.py` holds `JobBuilder` (the per-statement-type dispatch state machine); `_model_factories.py` holds the `Statement -> Job/Step/DDStatement` factories and SET-value helpers; `_post_parse.py` holds the post-parse passes (external PROC loading, `OUTPUT=*.name` refs, SET substitution, strict DD structure). All historical `lucille.jcl.parser` and `lucille.jcl._job_builder` imports still work via re-exports. Downstream dataset lifecycle analysis (`dataset_lifecycle.py`) records each `DatasetEvent`'s enclosing `IF` branch path (`DatasetEvent.path: _Path`, outermost first, `()` at job top level) for branch-aware lifecycle and lineage checks.
- After parsing, every reader of a `DISP=` goes through `disposition.py` (`parse_disposition`, `effective_disposition`, `disposition_role`): the semantic checks (`_semantic_checks._disp_status`), `dataset_lifecycle.py`, the program profiles and `lineage.py` no longer split the value themselves. `parse_disposition` strips whitespace around a string value before its parentheses, so `" (NEW,CATLG) "` reads as `(NEW,CATLG)`. `DDStatement._disp_tokens` keeps its own cached split for `is_input()` / `is_output()`.
- The IDCAMS profile's readers (`idcams_command_uses`, `idcams_relations`, `idcams_aix_keys`) normalize SYSIN the same way first: continuations joined, `/* */` comments dropped, one command per line, so a commented-out `DEFINE` or the next command's operands never reach the one being read; `idcams_relations` takes the abbreviations `REL` and `PENT` too. `idcams_command_uses` also records `ALTER` without `NEWNAME` as `update`, `LISTCAT`/`LISTC ENTRIES`/`ENT(...)` as `read` (the `ENTRIES(` operand read up to its `)` with no overlapping blank matches, so a long record missing the `)` does not backtrack: `test_listcat_entries_without_a_closing_paren_is_fast`), and `VFY` as `VERIFY`. `idcams_aix_keys` looks for UNIQUEKEY / NUNQK only outside the dataset-name operands (`NAME`, `RELATE`, `DATA`, `INDEX`, `CATALOG`; `_RE_DATASET_VALUE`), so a qualifier such as `APP.UNQK.AIX` never sets it (CodeRabbit on PR 120). `utility_output_dds` (`utility_outputs.py`) takes the DDs a copy utility, the binder, a compiler or DB2's precompiler (`DSNHPC`/`DSNHPSM`: `DBRMLIB`, `SYSCIN`) always writes from one table, `_FIXED_OUTPUTS`, so a `DISP=SHR` DBRMLIB is a write (deltatager on PR 164).


- **Lint agrees with `--validate` (2026-12-07).** `lu jcl lint` reports
  what `--validate` finds that z/OS would reject: a backward reference to no
  DD coded before it, a COND naming no step coded before it, a circular PROC,
  and (only with `--proc-path`) a PROC it cannot find.
- **Dataset lifecycle reads IDCAMS and skips DUMMY.** `analyze datasets` and
  `--validate` add the events of an IDCAMS step's commands after its DDs
  (`DEFINE` creates, `DELETE` deletes, `REPRO OUTFILE` loads, reads read), so
  IEFBR14 `(MOD,DELETE)`, then `DEFINE CLUSTER`, then a REPRO into a `SHR` DD
  is no "opened after being deleted". An IDCAMS command takes effect at once
  (a `DELETE` then a `DEFINE` of one name in one step is no duplicate), the
  step's DD dispositions at step end; an IDCAMS read or load of a dataset an
  earlier step deleted is reported ("used by IDCAMS ..."). A `DD DUMMY`
  allocates nothing, whatever its `DSN` and `DISP`
  (`dataset_lifecycle._is_dummy` delegates to `DDStatement.is_dummy`, the one
  DUMMY rule lineage and the scan also use), so a `REPRO INFILE(dd)`
  of one reads nothing; a command reading through a DD that names its
  volume keeps the DD's exemption from use-after-uncatalog.
- **Lineage.** A read of a new generation (`G(+1)`) the same job wrote is
  that job's own write; utility output DDs coded `SHR`/`OLD` are writes (a
  `SORTOFnn` DD a `JOINKEYS` names stays an input); `EXPORT` deletes its
  entry unless a bare `TEMPORARY` operand follows it;
  INCLUDE members are found in the directory as PROC members are (and a
  missing one is warned about); IDCAMS `DEFINE PATH`, `BLDINDEX`, `EXPORT`,
  `IMPORT` and `ALTER NEWNAME` are recorded; a member name wins over another
  member's PROC label.
- **Paths & failure-only steps (`rc_analysis.py`).** `analyze paths` explores a step bypassed every time (`COND=` or an IF never true) as not run only, so `IF S.RUN` after it is judged, and `_FeasibilityWalker._judge_step_cond` combines enclosing `IF` guards (including unqualified guards when no step ran in between) with step and `JOB` `COND=` tests so contradictory combinations such as `IF (S1.RC > 4)` with `COND=(4,LT,S1)` are flagged in `always_skipped` and `never_run`. `failure_only_steps()` recognises `RC NE 0` / `¬= 0` / `!= 0` / `^= 0` / `~= 0` / `<> 0` and `RC = N` / `EQ N` (`N > 0`) in `_FAILURE_TERM`, and tracks only preceding clean-run steps in execution order so step-1 `COND=(0,EQ)` and forward-reference `COND=(0,EQ,S2)` are not misclassified as failure-only.
- **Duplicate keyword/symbolic parameters (`_statement_parser.py`).** Per IBM z/OS JCL rules, `_parse_parameters(..., first_wins=True)` keeps the first value for repeated parameters on `PROC` and `EXEC` statements (while `SET`, `DD`, `JOB`, and direct calls keep last-wins), still emitting a `duplicate parameter` warning on every repeat.

# Quick Start

`python -m lucille.jcl` runs the CLI under `lucille.core.interrupt.guard` (outside `closed_stdout.guard`): Ctrl+C exits 130 and SIGTERM 143 with one line instead of a traceback.

```python
import lucille.jcl

job = lucille.jcl.parse_jcl(source)  # stages 1–5 (no validation, no PROC expansion)
errors = lucille.jcl.validate_jcl(source, level="structure")  # stage 6, list[ParseError]
exploded = lucille.jcl.explode_job(job)  # stage 7 (call separately)
```

# Citations

[1] [core/data-model.md](data-model.md) — the Job object this pipeline produces
[2] [advanced/proc-expansion.md](../advanced/proc-expansion.md) — stage 7 detail
[3] [advanced/validation.md](../advanced/validation.md) — stage 6 detail

## Utility outputs coded OLD or SHR

`utility_outputs.py` reads IEBCOPY OUTDD, ICETOOL/SYNCTOOL `TO()`, IEBUPDTE
SYSUT2 and ADRDSSU OUTDDNAME as writes whatever their DISP (OLD and SHR
included); comment statements and quoted literals (`HEADER('TO(X)')`) are
removed before it looks. `program_profiles/idcams.py` keeps each control-card use of a
dataset apart, and PRINT / VERIFY INFILE/INDATASET are reads.

`utility_outputs` blanks quoted literals and comments in one pass (`_LITERAL_OR_COMMENT`), so `HEADER('/*')` opens no comment and the statements after it still count.

`step_paths(job)` gives every step's IF/COND branch path by execution position, the same path its events carry, also for a step that records no event.

2026-12-09 (bug hunt 1209): an undefined symbol in a DSN stays as written in lineage (`system_symbols.KeepSymbolProvider`), and `--validate` warns about it, an ERROR when blanking it leaves an empty qualifier (`parser._undefined_symbol_findings`, `_blank_symbols`). `_semantic_checks.check_time_region` flags TIME= past 1440 minutes / 59 seconds and REGION= past 2047M; `G(0)` coded `DISP=(NEW,...)` is flagged. ICETOOL `USING(xxxx)` reads `xxxxCNTL`'s OUTFIL FNAMES / FILES as outputs (`utility_outputs._tool_using_outputs`). `dataset_lifecycle._execution_orders` gives positions in execution order.

CodeRabbit on PR 140 (2026-12-09): TIME= accepts up to 357912 minutes. Undefined-symbol checks read the coded DSN (before SET substitution). Failure-only COND classification: only RC=0, RC<=N and RC<N (N>=1) count as clean-run success, a NOT over a group is left unclassified, and a 3-part test naming a step that may not run is not failure-only. DFSORT OUTFIL FNAMES are read from parsed OUTFIL operands only (not remarks).

CodeRabbit on PR 140, second review (2026-12-09): COND/IF RUN tests accept an exploded `STEP.PROCSTEP.RUN` name (clean when the full name or its first part is clean); OUTFIL operands are read from the raw continued text before literals are blanked (column-72 continuation kept); a kept symbol (`&SYSUID..&MISSING.X`) is replaced before the empty-qualifier check, so it warns instead of erroring.

CodeRabbit on PR 140, third review (2026-12-09): Control statements: a comment card (`*` in column 1) between the cards of a continued statement is skipped without ending the continuation (OUTFIL ... `* remark` ... FNAMES=OUT keeps OUT).

CodeRabbit on PR 142 (2026-12-09): `deck.job_card_lines` gives the JOB card lines outside in-stream data (`split_deck` uses it); `deck_parts_of(text)` splits source already read. ADRDSSU `DUMP ... DELETE` with an EXCLUDE keeps only the exact INCLUDE names no EXCLUDE mask covers. A TSO `DELETE` operand is read quote- and parenthesis-aware, so `('PROD.LIB(M1)' 'PROD.LIB(M2)')` gives both members.

CodeRabbit round 3 on PR 142 (2026-12-10): ADRDSSU EXCLUDE masks are matched by a position-set walk (`_matches`), not a regex: tokens x characters, no backtracking.

2026-12-10 (bug hunt 1210): positional symbolic `EXEC &P.` / `EXEC &PFX.PROC` is classified as a procedure call (`_model_factories`). `_statement_parser` verifies full-span quotes (`_is_quoted`) and balanced outer parentheses (`_is_enclosing_parens`) before stripping, and `jcllib_order` skips `PROC ... PEND` bodies. `_source_scanner._complete_data_operands` tracks unclosed parentheses/quotes across continued `DD *` / `DD DATA` cards, and `ContinuationLineHandler._card_image_pad` pads all-blank fixed-format continuation cards inside quoted strings from column 16 (56 blanks). `JobBuilder` preserves active-only `_active_set_symbols` snapshots when later `SET`s add new symbols so `SYMBOLS=JCLONLY` never sees future `SET`s while keeping `Step.set_symbols=None` without redefinition. `condition_parser._split_step_ref` and `_semantic_checks._RE_CONDITION_STEP_REF` support arbitrary-depth nested PROC step references (`O1.M1.S1.RC`). `jcl_file_type._extract_statement_type` recognises nameless `EXEC` (including `EXEC JOB...`) and keyword-named `JOB` statements (`//SET JOB`). `dataset_lifecycle._library_key` normalises unsigned relative GDG generations (`(1)` → `(+1)`). `rc_analysis` propagates always-skipped `ELSE` steps to `never_run` and handles unnamed certain predecessors in `always_bypassed_steps`. `sql_detector._systsin_commands` treats empty in-stream `//SYSTSIN DD *` (`inline_data == ""`) as readable empty input.

2026-12-12 (bug hunt 1212): control cards in a library member are attached as in-stream data after parsing (`control_members.attach_control_members`), so the profiles, `utility_output_dds` and lineage read them as coded in-stream. Lifecycle events now come from `command_uses.command_dataset_uses` for IDCAMS, TSO batch, ADRDSSU, IEHPROGM, FTP and BPXBATCH steps (`dataset_lifecycle._COMMAND_PROGRAMS`); a rename's new name and a `NEW` allocation are DEFINE events. IKJEFT01's notes list its TSO dataset commands. `rc_analysis.always_bypassed_steps` adds IF-branch steps the feasibility walk never runs; `condition_parser` reads `ABENDCC`.

2026-12-13 (PR 152 review): `ABENDCC` conditions are `AbendCodeCondition(negated=...)`: unknown when the step abended or that is unknown, false for a step not run. `ControlMemberIndex` skips members linked outside its roots and keeps every member of one name; `near(job)` picks the one sharing most of the job's path (`load_job_stream` uses it). `command_uses`: `COMMAND_PROGRAMS` is the one program set (the lifecycle reads BPXBATSL/A2/A8 too); IEHPROGM UNCATLG has role `uncatalog` (lifecycle `UNCATLG`, lineage a removal, scan `delete`); a DD DUMMY names no dataset; REPRO operands keep a member's parentheses only; FTP keeps quoted member names and stops at options; ADRDSSU COPY reads what it includes and RENAMEU writes only selected sources; `cp` counts only as a command (after SH, `;`, `&`, `|`) and STDPARM replaces PARM. `utility_outputs`: labelled Db2 utility statements, UNLDDN/PUNCHDDN without parentheses, and an IEBCOPY whose SYSIN member was not found is no SYSUT2 writer. Lineage leaves out the command uses of a job's own work dataset in the steps where every DD use of it is internal.

2026-12-13 (PR 152 review): an ADRDSSU RESTORE keeps a generic INCLUDE mask beside an EXCLUDE as what it writes (`_include_names(keep_generic=True)`), as it does with no EXCLUDE; a DUMP DELETE still leaves such a mask out.

2026-12-13 (PR 152 review): ADRDSSU RESTORE's command label carries the statement's excludes (`ADRDSSU RESTORE EXCLUDE(PROD.KEEP)`); `excluded_by(command, name)` reads them back for lineage expansion.

2026-12-13 (PR 152 review, third round): ADRDSSU: an EXCLUDE is matched against dataset names, never against a generic INCLUDE's text (`_include_names(keep_generic=True)` keeps the mask); RENAMEU sources are selected from the generic INCLUDE less the excludes, with the non-backtracking `_mask`/`_matches` both ways (`_selected`, `_exclude_masks`). USS `cp` is found by `_shell_commands` (split at unquoted `;`/`&`/`|`, shlex words), and a STDPARM DD (empty, DUMMY or unread) replaces PARM. `utility_outputs._sysin_known`: a loaded empty member is known-empty.

2026-12-13 (PR 152 review, fourth round): `control_roots` keeps a sibling control folder only when it resolves inside the checkout's resolved parent (a linked `ctl` pointing elsewhere is not read).

2026-12-13 (bug hunt 1213): `utility_outputs` adds ICETOOL LIST/DISCARD/WRITE outputs; `program_profiles/idcams` reads IF/THEN/ELSE on LASTCC/MAXCC; `rc_analysis` treats a `TYPRUN=SCAN` job as running no step; `_launched._implicit_exec` reads an implicit exec in an IKJEFT01/1A/1B PARM.

CodeRabbit on PR 154 (2026-12-13): IDCAMS `_branch_lines` keeps a stack of IF blocks, so a nested IF's END restores the outer ELSE's failure branch; EXPORT's source may be a delete role (stored as read). A DSNTIAUL step's unload outputs are added to what its other commands write instead of replacing them.

CodeRabbit round 2 on PR 154 (2026-12-13): two EXPORTs in a row give two notes (the delete role is normalised to read before the repeat check); DSNTIAUL outputs need a TSO launcher (`TSO_BATCH_PROGRAMS`): an IEFBR14 step's stray SYSTSIN is no unload.

2026-12-13 (PR 152 review, fourth round): `control_roots` keeps a sibling control folder only when it resolves inside the resolved parent of the jobs' folder (for `/work/repo/jcl/J.jcl`, inside `/work/repo`; a linked `ctl` pointing elsewhere is not read).

- 2026-12-13 (PR 155 review): BPXBATCH/cp command reading: a quote-aware scan finds unquoted redirections (fd digits, >>, >&N, &>), and the word after a redirection is never a source or target.

- 2026-12-13 (PR 155, second review): cp redirections: a backslash-escaped `>` stays in its word; a redirection with no target means the command runs nothing (no use).

- 2026-12-13 (PR 155, third review): cp: `>&` with no descriptor takes the next word as target; an operator where a target must be (`> >`, a bare `2>&`) means no command.

- 2026-12-13 (PR 155, fourth review): cp: digits right after an operator are a descriptor (`>2>&1` leaves `>` without a target: no command); after `>&` a number or `-` duplicates, another word is the file for `>&`/`1>&` (`>&1log`) and refused otherwise (`2>&1"x"`, `<&name`).

- 2026-12-13 (PR 155, fifth review): cp: a word after `>&` takes the shell's escapes (`2>&\1` duplicates); an unclosed quote there means no command.

2026-12-14 (CodeRabbit on PR 165): `utility_outputs.utility_output_sources` pairs each ICETOOL operator's outputs with its `FROM` DDs (statements continued with a trailing `-`), so the scan's dataflow relations keep independent COPY operators apart.

2026-12-14 (CodeRabbit's second review of PR 165): a continuation hyphen may be followed by a remark (`_TOOL_CONTINUED`: a `-` after a blank or `)` and before a blank or the line end; the rest of the line is dropped), and operators run in order: one whose `FROM` names a DD an earlier operator of the step wrote is fed by that operator's inputs too (`COPY FROM(A) TO(T)` then `COPY FROM(T) TO(B)` gives `B` `[A, T]`); an output whose `FROM` an operator with no `FROM` wrote stays unknown.

2026-12-14 (bug hunt 1214): `jcl/db2_tables.py` reads DB2 utility SQL per step; `utility_outputs` pairs IDCAMS REPRO and IEBCOPY inputs with their own outputs (`idcams_repro_pairs`) and DB2 unloads with their tables; `rc_analysis.abend_only_steps` finds steps gated on an abend only.

CodeRabbit on PR 192 (2026-12-15): `db2_step_tables` reads `RUN PROGRAM(...)` from the step PARM as well as SYSTSIN, and DSNTIAUL without `PARMS('SQL')` unloads one table per SYSIN record. `idcams_repro_links` composes a REPRO that reads an earlier REPRO's target with that target's own sources.

CodeRabbit on PR 192, second batch (2026-12-15): an output another IDCAMS command writes too (`PRINT ... OUTFILE(O)`, `idcams_other_targets`) gets no REPRO source restriction, since that writer's sources are unknown.

CodeRabbit on PR 192, review body (2026-12-15): `db2_tables` reads SQL in one quote-aware pass (`_without_comments`: a `'/*'` literal starts no comment), takes every table of a FROM list (an alias never swallows the next keyword), MERGE's `USING` table, subquery sources of a DELETE, and CTE names with a column list; `FROM` inside `EXTRACT(...)`/`TRIM(...)` is no table. Records split only on `\n`, `\r\n`, `\r` (`split_source_lines`, also in the IDCAMS profile). IEBCOPY copy groups are read from whole statements (`parse_control_statements`), and `INDD=(A,R)` names a DD R while `INDD=((B,R))` is B with replace.

2026-12-15 (PR 192 review): IEBCOPY groups compose (`_composed_copy_sources`: `OUTDD=T,INDD=A` then `OUTDD=B,INDD=T` feeds B from A and T; a group with no INDD, or fed by one, is left out). IDCAMS REPRO targets fed by a target of unknown sources (`PRINT C->T`, then `REPRO T->B`) are left out too (`_unknown_repro_targets`).

2026-12-15 (PR 192 review, round 3): the DB2 SQL scanner in `db2_tables` keeps delimited names whole (`"A/*"` opens no comment, `"EXTRACT("` no function: `_quote_end`, `_blank_names`).

2026-12-15 (PR 192 review, round 4): IEBCOPY copy groups compose in statement order: an OUTDD written again unions its groups, and a later write to an input does not reach an output copied from it earlier (`_composed_copy_sources` takes the groups as a list).

2026-12-23 (Wave 2): `EXPORT SYMLIST=` applies positionally to following steps and replaces any prior `EXPORT` list (`JobBuilder.active_exported`, untouched while inside an in-stream `PROC`; per-step `_active_exported_symbols`, `_instream_symbols._exported_table`). `condition_parser.ReturnCodeCondition.evaluate` returns `False` for abended steps (which have no RC) and `AbendCodeCondition` accepts ordering operators (`>=`, `GT`, `LE`, etc.). `rc_analysis._step_states` includes `(0, True)` for RC-referenced steps whenever `True in abend_values`, `_judge` and `_judge_step_cond` evaluate `COND=EVEN`/`ONLY` steps with abend states while preserving IBM z/OS abend-flush for non-`EVEN`/`ONLY` steps, `_step_cond_tests` keeps `JOB COND=` active when a step codes `EXEC COND=EVEN`/`ONLY`, and `failure_only_steps`/`abend_only_steps` recognise `^`/`~` NOT symbols, value-first RC comparisons (`0 < S1.RC`), and `ABENDCC` ordering comparisons. `program_profiles/base._concatenated_inline_data` and `utility_outputs._sysin_known` resolve `DDNAME=` forward references (with cycle guard), shared by `_invoked.collect_control_text`, `_launched.step_launched_programs`, `_sysin_text`, and `icetool._toolin_text`. `icetool._normalize_toolin` and `utility_outputs._tool_statements` skip `*` comment lines and strip remarks after continuation `-` outside quoted literals. `idcams` preserves PDS member suffixes and parenthesised entry names (with or without a space after `ALTER`) on `ALTER`/`NEWNAME`, splits `ELSE` onto its own line so `END ELSE DO` pops the prior `DO` block cleanly, and pairs `ALTER ... NEWNAME(...)` via `idcams_transfer_pairs` / `utility_outputs.idcams_repro_links` (`#ALTERn` keys).

2026-12-29 (Wave 3): `program_profiles/_launched.IMS_UTILITY_REGIONS` (`ULU`, `UDR`, `UPB`) is included in `IMS_BATCH_REGIONS` so `DFSRRC00` utility steps extract their invoked program and label the third `PARM` field as `DBD` in `dfsrrc00.DFSRRC00Profile`. `JobBuilder._snapshot_instream_dd_symbols` snapshots DD-position `_active_set_symbols`, `_active_exported_symbols`, and PROC `_proc_set_symbols` on in-stream DDs, and `_instream_symbols._dd_exported_table` resolves each `SYMBOLS=` DD against its own DD-position snapshot (falling back to the step snapshot) so `// SET` or `// EXPORT` coded between `// EXEC` and `// DD *,SYMBOLS=` (directly or via `// INCLUDE`) takes effect. `condition_parser._Parser._value_first_abend_code` parses value-first `ABENDCC` comparisons (`S0C7 = S1.ABENDCC`, `U0100 EQ S1.ABENDCC`, ordering operators mirrored). `_semantic_checks._check_unwrapped_cond` flags unwrapped trailing positional operands after `COND=` (e.g. `COND=(4,LT),(8,EQ,S1)`, `COND=(4,LT),EVEN`) on both `EXEC` and `JOB` statements.

2026-12-31 (Wave 4): `program_profiles/iebgener.IEBCOPYProfile.analyze` reads SYSIN via `_sysin_text(step, card_images=True)` so `DDNAME=` forward references and concatenated in-stream SYSIN cards resolve like `utility_output_dds`. `program_profiles/dsnutilb._RE_TARGET` accepts `_` in DB2 schema/table/index identifiers (`PROD_OWN.CUST_MASTER`). `db2_tables._utility_starts` ignores utility option lines such as `REPORT NO`/`REPORT YES` and `REORG`'s `UNLOAD CONTINUE`/`PAUSE`/`ONLY`/`EXTERNAL`/`NONE` so subsequent `INTO TABLE` targets stay attached to their `LOAD`. `utility_outputs._db2_unload_verbs` skips `REORG` `UNLOAD CONTINUE|PAUSE|ONLY|EXTERNAL|NONE` options so `REORG` output DDs stay labelled `DSNUTILB REORG`.



