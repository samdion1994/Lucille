---
name: cobol-analysis
description: Answer questions about COBOL, JCL or copybook source by running the lu cobol CLI instead of reading the source by eye. Use when a task involves a .cbl/.cob/.cpy/.jcl file or a mainframe checkout -- "what does this program do", "is this paragraph used", "what breaks if I change this field", "decode this record image", "grade this codebase", "what are the byte offsets", or any edit to COBOL source that needs checking afterwards.
---

<!--
Maintainer note: this file is the one source of the `cobol-analysis`
skill. lucille ships it in the `cobol` and `cobol-testing` plugins and
through `lu mock skills install`, so keep it free of anything true only
inside this repo. tests/cobol/unit/test_cobol_analysis_skill.py checks every
command and flag of the question table against the real `lu` CLI, and
tests/mock/unit/test_skill_commands.py every `lu` line of a bash block.
-->

# Analyzing COBOL with lu cobol

COBOL defeats the usual read-the-file approach in three specific ways, and
each has a subcommand that answers it exactly:

* **A program does not fit in context.** 20,000 lines is ordinary. Reading the
  first 500 tells you nothing about the branch that matters.
* **The facts are not local.** A paragraph's meaning lives in a DATA DIVISION
  entry 4,000 lines above it, in a copybook that is not in the file, and in a
  JCL DD card in another directory.
* **Byte math is exact and unforgiving.** `PIC S9(7)V99 COMP-3` occupies 5
  bytes, packed, with the sign in the low nibble. Do not derive this by hand;
  `data-items` and `decode` already know.

So: **run the tool, cite its output, and read its caveats.** Prefer a
subcommand over reading source whenever one covers the question.

## Setup

When the `lucille` MCP server is connected (`lu mcp`), prefer its
tools for those questions (`program_brief` first, then `explain_symbol`,
`callers_of`, `record_layout`, `lint` and `read_source`; across programs,
`codebase_overview`, `callers_of` with a program name, `impact_of_change`,
`change_scope`,
`value_reach` and `where_from`): they answer from cached parses, cite every fact as
`file:line` on disk, and list what they could not check under `caveats`.

The CLI is `lu` (`uv tool install "lucille @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"`; from a checkout, `uv sync
--all-packages`). Check with `lu --version`. Every subcommand below is a
`lu cobol` subcommand, and the same install also gives `lu mock`.

Copybooks are the usual reason a run is incomplete. Pass `--copybook-path DIR`
(repeatable), or rely on a `lucille.toml` at the project root, which every
subcommand reads; `lu config` reports which file is in effect and
what it changed. In a file holding several `PROGRAM-ID`s, analyzers are
program-scoped: `--program NAME` picks one (default: the outermost).

## Which subcommand answers which question

| Question | Command |
|---|---|
| Not sure which command? Run the one a plain question needs | `lu ask "QUESTION"` (names the fields and datasets it spells; prints the command it ran) |
| Make every agent in this checkout run lu cobol first | `lu init` (AGENTS.md / CLAUDE.md block, `lucille.toml`, and the Claude Code hooks in `.claude/settings.json`) |
| What is in this program, structurally? | `lu cobol parse FILE -o ast.json` (the whole AST as JSON, hundreds of KB for a real program: write it to a file and query that; `--stats` adds counts) |
| What does this program do and touch, on one screen? | `lu cobol analyze brief FILE [--follow-calls]` |
| Which statements can change this field? | `lu cobol analyze where-from FIELD FILE --statements` |
| Who PERFORMs this paragraph / CALLs this program? | `lu cobol analyze callers-of NAME [FILE]` |
| Every statement with this verb / operand / text | `lu cobol analyze find-statements [FILE] --verb V --operand X` |
| Where does this field's value come from, across programs? | `lu cobol analyze where-from FIELD [FILE]` |
| Which jobs run this program; who uses this dataset? | `lu cobol analyze jobs-running PGM`, `lu cobol analyze dataset-users DSN` |
| Everything wrong with it, one pass | `lu cobol lint FILE [--format text]` |
| Where is this symbol declared and used? | `lu cobol analyze xref FILE` |
| What calls what, across the checkout? | `lu cobol analyze codebase-graph PATH... [--format mermaid]` |
| Who copies this copybook? | `lu cobol analyze copybook-impact MEMBER PATH...` |
| Control flow, PERFORM/GO TO/CALL | `lu cobol analyze program-flow FILE` |
| Is this paragraph reachable? | `lu cobol analyze unused --inside FILE` |
| Which copybooks does nothing COPY; which programs does nothing call or run? | `lu cobol analyze unused PATH... --copybook-path DIR [--jcl DIR]` |
| Did my edit break a reference here or in a program / job it reaches? | `lu cobol check edits [FILE...] --format text` (vs `HEAD`), `lu cobol check edits --since origin/main` |
| Is this field ever used? | `lu cobol analyze unused --inside FILE` |
| What business rules does it implement? | `lu cobol analyze business-rules FILE [--format text]` |
| Where does this field's value come from / go? | `lu cobol analyze lineage FILE --field NAME` |
| This field is being widened: which lines refer to it, which records change length, which programs to recompile? | `lu cobol analyze change-scope FIELD [--root DIR]` (one call answers all three) |
| What breaks if I change this field, across programs and JCL? | `lu cobol analyze reach --all-paths FIELD PATH... [--jcl JOB.jcl]` (run `lu scan .` once first: it stores every program's field flows in `.lucille/lucille-connections.db`, and this then reads them instead of parsing every program) |
| If this input field changes, which output fields and datasets change, step after step of the job? | `lu cobol analyze reach FIELD PATH... --program PGM [--jcl DIR]` |
| ...across every job that reads this dataset? | `lu cobol analyze reach FIELD PATH... --dataset DSN --jcl DIR` |
| How bad is this program / this estate? | `lu cobol analyze FILE`, `lu cobol analyze --tree --glob 'src/**/*.cbl'` |
| Duplicate code across programs | `lu cobol analyze --tree --glob '**/*.cbl' --clones` |
| Byte offsets, lengths, REDEFINES, level-88s | `lu cobol analyze data-items FILE --record RECORD-NAME` (without `--record`: every item of the program, which is large) |
| What does this record image say? | `lu cobol generate decode DATA --copybook X.cpy [--redact]` |
| Convert EBCDIC/ASCII record files to/from CSV/JSON/JSONL | `lu cobol convert DATA --copybook X.cpy --to csv [--mask]` |
| Export a copybook as JSON Schema, Avro, Protobuf, SQL DDL, or Python/Java codec | `lu cobol generate schema X.cpy --to json-schema` |
| Do two output files match, field by field? | `lu cobol check records EXPECTED ACTUAL --copybook X.cpy [--key FIELD]` |
| Synthetic test rows from a layout | `lu cobol generate data X.cpy --rows N --seed N [--mask]` |
| Test fixtures for a whole program | `lu cobol generate fixtures FILE --scenarios all [--emit-test]` |
| Where is sensitive/PII data declared or exposed? | `lu cobol analyze pii FILE`, `lu cobol lint --rule pii-exposure FILE` |
| What interface does this callee expose? | `lu cobol analyze signature FILE` |
| Do the CALLs match their callees' USING lists? | `lu cobol check calls PATH... [--format text]` |
| What breaks if this field gets a bigger PICTURE, before editing anything? | `lu cobol analyze change-scope FIELD --to '9(9)' --root DIR` (starts with a summary: programs to change and recompile, records and files that resize, jobs and tests to rerun) |
| Do host variables match the DCLGEN, or the real tables? | `lu cobol check dclgen FILE [--ddl TABLES.ddl]` |
| Which IMS database does each DL/I call use, and will the PSB allow it? | `lu cobol analyze ims-dli FILE --psb PROG.psb` |
| SQLCODE/RESP unchecked, dynamic SQL | `lu cobol lint --rule sql-cics-check FILE` |
| What changed between two versions? | `lu cobol analyze diff OLD.cbl NEW.cbl` |
| What does this JCL run, on what data? | `lu jcl analyze programs JOB.jcl --bindings` |
| What is in this CSD / BMS map / MFS / DDL / DBD / PSB / ACBGEN? | `lu defs FILE [--kind KIND]` (csd, bms, mfs, ddl, dbd, psb, acb) |
| What does `CALL "CEEDAYS"` need? | `lu cobol analyze language-env --lookup CEEDAYS` |

`lint` runs 35 rules over **one** parse -- prefer it to running the rules
`dead-code`, `unused-variables`, `move-type-check`, `io-sequence`,
`linkage-check`, `recursion-check`, `complexity`, `dclgen-check`,
`sql-cics-check` and `pii-exposure` as separate `analyze` and `check` commands. Its seven bug-pattern rules have no subcommand of their own:
`truncation`, `subscript-range`, `next-sentence`, `perform-range`,
`file-status`, `uninitialized` and `obsolete-verb`; nor do its ten checks for
what IBM's compiler rejects or warns about: `undefined-name`, `value-clause`,
`data-layout`, `comparison`, `search-table`, `divide-by-zero`,
`subscript-usage`, `procedure-structure`, `corresponding` and
`arithmetic-operand`; nor do its eight code-pattern rules, taken from other
COBOL linters: `constant-condition`, `duplicate-branch`, `self-assignment`,
`stop-run-in-subprogram`, `string-pointer`, `loop-variable`, `evaluate-other`
and `nesting-depth` (the last two are info). Beside those
rules `lint` checks the source text itself with `line-length` (code past
column 72 in fixed format). `lint --callee-path DIR`
adds `check calls` (each CALL against the callee's USING). `analyze --tree` runs
analyzers over many files **in one process**, with per-file fault isolation —
prefer it to looping the CLI over a directory. It takes file paths, a
`--glob PATTERN` (repeatable) or `--files-from LIST`, not a bare directory.
With `--cache-dir DIR`, a rerun reuses the report of every file whose source
and copybooks are unchanged.

Every subcommand emits JSON by default (`--compact` to shrink, `-o FILE` to
write); the question subcommands (`analyze brief`, `analyze callers-of`, ...) default to
text. Any subcommand takes `--json` for JSON and, unless it prints source,
records or an AST, `--format text` for a shorter rendering that ends with the
same caveats block. `lint --format text` emits `file:line:column: severity [rule] message`.
`lint`, `check calls` and `analyze --tree` also take `--format sarif` (SARIF 2.1.0, for
code-scanning tools), and `lint` also takes `--format github` (GitHub Actions annotations).

## Reading the output honestly

These reports are built to distinguish "this is false" from "I could not check
this," and that distinction is the point. Before asserting anything:

* Read **`caveats`**, **`unresolved`** and **`failed_rules`**. An unresolved
  `COPY` means "unused variable" findings are incomplete, not that the program
  is clean. Say so rather than silently reporting a partial answer as whole.
* Check **`warnings`** and **`errors`** on a parse. A program that parsed with
  errors yields analysis worth less than its confidence suggests.
* **`analyze reach` / `value_reach` show their work.** Each reached WRITE carries
  `evidence`, the chain of statements that carries the value there, start
  first, as `file:line`; check those lines instead of re-deriving the flow.
  An empty answer comes with an `explanation` (where the value went, where
  it was overwritten): it is a result. `analyze reach --all-paths` lists every
  place a value could ever flow, so it will name fields `analyze reach`
  correctly leaves out; do not use it to overrule `analyze reach`.
* **Cite `file:line`** for every claim. Every finding carries a location, and
  with copybook expansion `lint` reports the file and line the finding *really*
  came from, not the expanded offset.

Every lucille command shares one exit-code contract: `0` clean, `1` findings
(a `--fail-on` gate fired, `check records` found a difference, a question
found nothing), `2` the tool could not do its job (bad arguments, a file
missing, unreadable or that failed to parse; the report is still written
when it can be, but incomplete). Never read a non-zero exit as "no
findings".

## After editing COBOL

Column layout is load-bearing in fixed format: code lives in columns 8-72,
column 7 is the indicator, 73-80 are ignored. A statement pushed past column 72
silently loses its tail.

Run `lu cobol check edits --format text` (no files: every change since `HEAD`). It finds what the
edit broke *elsewhere* as well as in the file: a field removed from a
copybook that another program still MOVEs, a renamed paragraph still
PERFORMed, a CALL whose arguments no longer match the callee, a renamed
PROGRAM-ID a JCL step still runs, a new SELECT whose DD the job does not
code. It reports only what is new since the baseline, so an old codebase's
existing problems do not bury yours; `--all` shows them too. Exit 1 means it
found something: fix it or say why it is intended. (The `cobol` plugin, and
a checkout where `lu init` ran, run it after every edit as a hook.)

Then re-run `lint` on the file you changed, and use `analyze diff OLD NEW` to confirm
the change is the one intended -- it compares structure, so it will not drown
you in reformatting noise the way `git diff` does on column-sensitive source.

## Do not

* Do not compute PICTURE arithmetic, byte offsets, COMP-3 sizes or EBCDIC
  encodings by hand. Use `analyze data-items` and `generate decode`.
* Do not answer "is this used" by grepping the name -- a reference can arrive
  through a copybook, a qualified `OF` name, a level-88 condition or a
  `THRU` range. Use `analyze xref` or `analyze unused --inside`.
* Do not summarize a program you have only partly read. Ask a subcommand.

## Related skills

- `lucille-floorplan` -- an interactive map of the whole checkout.
- `cobol-test` -- test a program end to end, with a report.
- `lucille-mock` -- write and run `.cut` test files.
- `lucille-mock-setup` -- set a repository up for COBOL unit tests.
