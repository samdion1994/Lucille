---
type: Module
title: JCL
description: The ddname -> dataset join a COBOL SELECT resolves through, read from z/OS JCL by the lu jcl package; lucille.cobol.jcl is the adapter that shapes its model for this toolchain.
tags: [jcl, zos, dd, dataset, job, step, proc, bindings, lu jcl]
timestamp: 2026-10-28T00:00:00Z
---

# JCL

`src/lucille/cobol/jcl/` exists for one join nothing in the COBOL source can make:

```cobol
SELECT INV-FILE ASSIGN TO INVFILE.
```

`INVFILE` is a *DD name*; which dataset it is, how it is disposed and what its
RECFM/LRECL are live in the JCL that runs the program.

**This package does not parse JCL.** The JCL is read by the sibling
**`lu jcl`** package (`lucille.jcl`), the same library the LegacyLens
backend uses. `lucille.cobol.jcl` converts its `Job` model into the
`JclParseResult` shape below and adds the bindings. JCL parsing fixes belong
in lu jcl; this package has no card scanner or statement parser of its
own, and must not grow one.

Modules: `jcl/parser.py` (the adapter: `JclParser`, `parse_jcl`),
`jcl/models.py` (the dataclasses), `jcl/bindings.py` (DD name -> dataset).
The program a launcher step runs (`JobStep.effective_programs`: the
programs IKJEFT01/1A/1B's PARM or in-stream SYSTSIN runs by `RUN
PROGRAM(x)` / `CALL x`, the second PARM field of a DFSRRC00/02
`DLI|DBB|BMP` region) comes from `lucille.jcl.api.launched_programs` (`JobStep.launched()` returns
its finds whole, REXX execs included), the one copy of those rules, which field lineage's `lineage_jcl`, `lu scan`
and the MCP `dataset_users` tool read too, so they agree about a deck
(#493, R1; `jcl/programs.py` was removed).
Entry points: `parse_jcl(text, *, filename="<jcl>", proc_paths=None)`,
`JclParser(proc_paths=None, member_suffixes=None, library=None).parse(text, *, filename=...)` / `.parse_file(path)`,
then `resolve_dd_bindings(result)`. CLI: `lu jcl analyze programs` (below).

`lucille.jcl` ships in the same distribution, so it is always there; nothing
here guards against its absence (2026-11-19: the `_require_lucille_jcl`
install-hint guard was removed). Every import of it -- in the adapter, in
`analysis/lineage_jcl.py` and `analysis/reference_check.py` -- goes through
its public API, `lucille.jcl.api` (the `jcl-public` import contract); never
import `lucille.jcl.model`, `.parser` or another internal module from here.
`jcl/parser.py`'s `library_members(proc_paths, suffixes)` (member name ->
file, first directory wins) is shared with the MCP `jcl` index
(`agent/tools/jcl_index.py`). A PROC member is read with
`lucille.core.source_io.read_source` (BOM, UTF-8, EBCDIC, cp1252, latin-1),
as `lineage_jcl.py` and `reference_check.py` read their JCL.

Two properties hold throughout:

* **A quiet result is never a complete one.** What lucille.jcl rejects lands in
  `JclParseResult.errors`; what it read but could not resolve lands in
  `unresolved` (see "What the adapter adds"). No dataset name is guessed.
* **Determinism.** The same input (and the same `proc_paths` contents) always
  produces a byte-identical `to_dict()`.

## Public API

```python
from lucille.cobol.jcl import parse_jcl, JclParser, resolve_dd_bindings, bindings_for_ddname

result = parse_jcl(text, filename="JOB.jcl", proc_paths=["proclib/"])
result = JclParser(proc_paths=["proclib/"]).parse_file("JOB.jcl")

result.jobs[0].steps[0].program          # 'INVUPDT'
result.dd_map()["INVFILE"]               # ['PROD.INVENTORY.MASTER']
result.steps_running("INVUPDT")          # includes steps expanded from PROCs
result.success                           # True when errors is empty (says nothing about unresolved)
result.errors                            # [{line, message}, ...]
result.unresolved                        # what was read but not resolved

for b in resolve_dd_bindings(result):
    b.ddname, b.dataset, b.step, b.job, b.disposition, b.record_format, b.record_length
bindings_for_ddname(result, "INVFILE")   # case-insensitive
```

Also exported: `unquote(text)` (strip JCL apostrophe quoting). Card-level
scanning (columns, continuations, top-level `=` splitting) is lucille jcl's job;
this package exposes none of it.

### Model (`jcl/models.py`)

| Class | Holds |
|-------|-------|
| `JclParseResult` | `jobs`, `procedures`, `symbols`, `errors`, `unresolved`, `filename`, `template_procedures` |
| `JclJob` | `name`, `steps`, `parameters`, job-level `dd_statements` (JOBLIB), `line` |
| `JobStep` | `name`, `program`, `procedure`, `parm`, `dd_statements`, `condition`, `if_condition`, `cond`, `parameters`, `line` |
| `DDStatement` | `name`, `dataset`, `disposition`, `sysout`, `is_dummy`, `is_instream`, `instream_lines`, `concatenated`, `record_format`, `record_length`, `parameters`, `procstep`, `line` |
| `JclParameter` | `keyword`, `value`, `subparameters`, `positional` |
| `DatasetBinding` | `ddname`, `dataset`, `step`, `job`, `disposition`, `record_format`, `record_length`, `program` (the step's `PGM=`; `None` for job-level DDs and `EXEC proc` steps) |

Every class has `to_dict()`. Lookup helpers: `JclParseResult.dd_map()` (DD
name -> every dataset bound to it, across steps), `.steps_running(program)`
(`PGM=`, or the program a launcher runs: `JobStep.effective_programs()` --
every `RUN PROGRAM` of an in-stream IKJEFT01 SYSTSIN, the DFSRRC00 `PARM`
program),
`.all_dd_statements()` (`(job, step | None, dd)` triples, `step=None` for
job-level DDs); `JclJob.step(name)`, `JobStep.dd(name)` (both
case-insensitive); `DDStatement.flatten()` (the DD then its concatenated
members) and `.parameter(keyword)`.

### Bindings (`jcl/bindings.py`)

`resolve_dd_bindings(result)` emits one `DatasetBinding` per DD card,
exhaustive and ordered: job order, step order, card order, each concatenated
member right after the card that owns it, job-level DDs (JOBLIB, ...) first
with `step=""`. Steps expanded from a procedure appear under their
`invocation.procstep` names. SYSOUT / DUMMY / in-stream DDs yield
`dataset=None` rows, kept rather than dropped (knowing `SYSPRINT` is SYSOUT is
an answer). Each row names its step's `program`, so `jcl --bindings` output
is directly a `field-impact --bindings` file (rows with no program or no
dataset bind nothing there and are skipped, #547).
`bindings_for_ddname(result, ddname)` filters it case-insensitively.

## Conversion (`jcl/parser.py`)

* **Steps.** `IF`/`ELSE` blocks are flattened; `JobStep.condition` is `COND=`
  when coded, else the enclosing conditions as lucille.jcl keeps them
  (`(S1.RC = 0)`; in the ELSE `NOT (...)` around the whole expression; nested
  ones each parenthesised and joined with ` AND `). lucille.jcl normalises
  unparenthesised expressions (`RC = 0` reads `RC=0`).
  `if_condition` is the enclosing-IF expression alone and `cond` the raw
  `COND=` alone, each `None` when absent: a step inside an `IF` that also
  codes `COND=` runs only when both allow it, and `condition` (kept as it
  was for existing readers) holds only the `COND=` then (#896). The MCP job
  rows (`jcl_common.add_condition()`) add `if_condition` beside such a
  `condition`, and `run_order` says `only if IF ... holds and ...`.
* **Procedure invocations** keep their own step (`program=None`,
  `procedure=NAME`, and only the override / added DDs that reached no
  expanded step, with `procstep` set: `_drop_applied_overrides` removes the
  ones the expansion applied, which would otherwise bind the same DD twice,
  #547),
  followed by one step per procedure step, named `invocation.procstep` (nested:
  `RUN.S2.S1`), with both `program` and `procedure` (the innermost procedure)
  set. Each invocation is exploded on its own (`explode_job` over a one-step
  job), so one missing procedure does not stop the others.
* **Concatenations.** lucille.jcl keeps unnamed DD cards as separate DDs named
  `""`; the adapter folds each into the `concatenated` list of the named DD
  ahead of it, repeating its name.
* **Parameters.** lucille.jcl's dict values are turned back into
  `JclParameter`s: a list value becomes `positional` (items with `=` go to
  `subparameters`), `True` (`*`) a bare keyword, `_pos_N` a bare word. `value`
  is reconstructed, not the exact coded text (lucille.jcl does not keep it).
  The JOB card's positionals (accounting information, programmer name) are
  the exception: lucille.jcl drops their quotes, so they are read back from the
  merged JOB statement as coded (`'S DION'`, `1`, `(1,'X,Y')`).
* **Line numbers** are the deck's (each job's are offset by where it starts).
  Steps expanded from a *library* procedure carry the member's own line
  numbers.
* **`procedures`** maps each in-stream PROC to its steps expanded with its own
  defaults (names without the invocation prefix).

## What the adapter adds

* **Several jobs per deck.** lucille.jcl's `parse_jcl` reads one job (a second JOB card is a
  hard error), so the deck is split with `lucille.jcl.api.split_deck` at each JOB card
  (`lucille.jcl.api.JOB_CARD`, named or not) that is not in-stream
  data, CNTL data or JES3 `//*DATASET` data. Each job is parsed on its own; SET symbols and
  in-stream PROCs do not cross jobs. A PROC coded before the first JOB card is
  visible to every job, with its own (file) line numbers.
* **Card-level recovery.** The adapter reads the deck with
  `lucille.jcl.api.parse_deck(..., error_recovery=COLLECT_ALL)`, which blanks
  each card the parser rejects and re-reads (up to `JclParser.MAX_RECOVERIES`
  = 50 reads per job); each skipped card, and the error that gave a job up,
  becomes `{line, message}`, so one bad card costs one card.
* **Procedure libraries, no guessing.** Lookup order: in-stream, then
  `proc_paths` (directories; one member per file named after it, any
  extension -- or only `JclParser(..., member_suffixes=(".prc", ...))`'s,
  so a same-named program source in a mixed
  directory is never read as a procedure --, first directory wins; or
  `library=` an explicit member name -> file mapping used instead, which
  is how the MCP JCL tools pass a job's `JCLLIB` libraries and the root's
  PROCLIB folders resolved per file; the member name is what `EXEC` resolves,
  whatever the member's PROC label says, and a member with no PROC statement
  is its own body; each member is read once per parse), then lucille.jcl's
  bundled templates of IBM-supplied procedures (`builtin_procs.BUILTIN_UTILITY_PROCS`:
  `DLIBATCH`, `IMSBATCH`, `DBBBATCH`, `DSNUPROC`, `IGYWCL`, ...; #744), else
  the invocation is kept unexpanded (one `lucille.jcl.api.ChainedProcLoader`
  per `EXEC`, labels `instream` / `library` / `template`, `missing=True`;
  its `origins` name the templates and the missing PROCs) and
  noted (`PROC NAME (line N): ... neither defined in this file nor found on the
  procedure path`). A template expansion is noted too (`PROC NAME (line N):
  expanded from lucille jcl's template ... not your PROCLIB`) and named in
  `JclParseResult.template_procedures`; its steps are cited at the invoking
  `EXEC` line and its own DD cards at line 0 (they are in no file of the
  caller's; the template's lines are shifted by `_TEMPLATE_LINE` before the
  expansion so an override coded in the job file keeps its line).
  `JclParser(..., ibm_templates=False)` turns the templates off.
  `INCLUDE MEMBER=` reads from the same directories. `JCLLIB ORDER` library
  lookup and the `JCL_PROCLIB_PATH` environment variable are **not** used.
* **Backward references (`DSN=*.step.dd`, `DSN=*.dd`).**
  `_resolve_backward_refs_in_steps` walks each job's (and in-stream PROC's)
  steps in execution order using `lucille.jcl.api.resolve_dataset_reference`
  and replaces resolvable `DSN=*.` references with the target DD's dataset
  (following chains and PROC-call scopes, including `dd.procstep` in `dd_key`
  for unexpanded PROC overrides and recording `step_dds_seen` even when
  `dd.dataset is None` so `DUMMY`-headed concatenations cannot hijack backward
  refs). Only a backward reference whose target step/DD does not exist stays as
  coded and is noted in `unresolved`.
* **Notes in `unresolved`:** every lucille.jcl warning (unmatched ELSE/ENDIF,
  missing PEND, unrecognised statements, override naming no step, a symbol
  substituted with nothing, ...); a DSN still holding `&SYM`; an unresolvable
  backward reference `DSN=*.step.dd`; a non-numeric LRECL; an IKJEFT01/1A/1B
  `SYSTSIN` that is a dataset (the programs it runs are unknown, so
  `steps_running` cannot see them); a PROC defined twice in one
  job (EXEC runs the last definition); a member with no JOB card. A JOB card
  with no name is an error.

### Known gaps

lu jcl does not report these at all: IF without THEN, a continuation card in the wrong
columns or missing, `DD DATA` / `DLM=` data never terminated, SET with no
operands, positional parameters on EXEC, a nameless DD with nothing to
concatenate to, nested PROC definitions and PEND without PROC. A quoted string
continued from a trailing-blank-stripped card loses the blanks up to column 71
(`PARM='ABC` + `DEF'` reads `ABCDEF`). These are lucille jcl's to fix.

## CLI

```bash
lu jcl analyze programs JOB.jcl                          # the whole job structure
lu jcl analyze programs JOB.jcl --dd-map                 # ddname -> datasets
lu jcl analyze programs JOB.jcl --bindings               # one row per binding
lu jcl analyze programs JOB.jcl --program INVUPDT        # only steps running it
lu jcl analyze programs JOB.jcl --proc-path proclib/     # expand cataloged PROCs
lu jcl analyze programs JOB.jcl --strict                 # exit 1 on any error
```

See [cli.md](cli.md).

## Other JCL consumers

* **Field lineage reads lu jcl directly, not through this package.**
  `analysis/lineage_jcl.py` (`load_jobs`, `jobs_from_sources`,
  `bindings_from_jobs`) is duck-typed over lucille.jcl's own `Job` model and
  produces `lineage_graph.DatasetBinding` / `Passthrough` objects — a
  *different* `DatasetBinding` class from `lucille.cobol.jcl.models.DatasetBinding`
  — plus utility pass-throughs (DFSORT/ICEMAN, IEBGENER, IDCAMS REPRO,
  IKJEFT01 `RUN PROGRAM`, DFSRRC00). Backs `field-impact --jcl`. See
  [analysis.md](analysis.md) (field lineage); tests in
  `tests/cobol/unit/analysis/test_lineage_jcl.py`.
* **Joined to `CodebaseGraph` via `analysis/_codebase_jcl.py`.**
  `codebase-graph --jcl PATH [--proc-path DIR]` attaches `JobNode`, `StepNode`,
  `DatasetNode`, and `JclEdge` (`executes`, `reads_dataset`, `writes_dataset`)
  using this adapter (see [analysis/codebase.md](analysis/codebase.md)).

## Tests

`tests/cobol/unit/test_jcl.py` (the shape and semantics through the adapter),
`tests/cobol/unit/cli/` / `tests/cobol/unit/test_jcl_adapter.py` / `tests/cobol/unit/parser/` (programs
under IKJEFT01 / DFSRRC00, `--program` matching nothing),
`tests/cobol/unit/test_jcl_adapter.py` (what the adapter adds),
`tests/cobol/unit/analysis/test_codebase_jcl.py` (backward ref resolution and
`CodebaseGraph` JCL nodes), the `lu jcl analyze programs` command in
`tests/workspace/cli/test_jcl_cli.py` (the command is `lucille.workspace`'s), and `tests/cobol/unit/test_path_resolver_gaps.py` / `tests/cobol/unit/test_jcl_adapter.py` / `tests/cobol/unit/test_portfolio.py`.
Sample decks: `tests/cobol/samples/jcl/` (`invupdt.jcl`, `payproc.jcl`).

## See also

* [cli.md](cli.md) — the `jcl` subcommand
* [analysis.md](analysis.md) — field lineage, which reads lu jcl analyze directly (`lineage_jcl.py`)
* [history](history/jcl.md) — archived dated notes (the in-repo JCL scanner that lu jcl replaced)
