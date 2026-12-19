# lu cobol

A COBOL parser for Python with an IBM Enterprise COBOL focus. It turns COBOL
source into a traversable AST (JSON export, error recovery, copybook
expansion with a source map back to the original lines), and builds static
analyzers, test-data generators, a z/OS JCL front end and an MCP server for AI
agents on top of it.

458 of the 459 NIST COBOL-85 programs in `examples/cobol/cobol/` parse cleanly (the
one that does not, SM101A, needs its copybooks expanded first).

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Coverage](https://img.shields.io/badge/coverage-90%25%20enforced-green.svg)](../../../.okf/cobol/tests.md)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](../../../LICENSE)

## Contents

- [Install](#install)
- [Quick start](#quick-start)
- [Every command, with an example](#every-command-with-an-example)
  - [Parse and preprocess](#parse-and-preprocess)
  - [Lint and CI](#lint-and-ci)
  - [Analyze one program](#analyze-one-program)
  - [Analyze a codebase](#analyze-a-codebase)
  - [Test data](#test-data)
  - [Ask about a program or codebase](#ask-about-a-program-or-codebase)
  - [Reference and integrations](#reference-and-integrations)
  - [Exit codes](#exit-codes)
- [The Python API, with examples](#the-python-api-with-examples)
- [Language coverage](#language-coverage)
- [Documentation](#documentation)
- [Development](#development)

## Install

```bash
pip install "lucille @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"       # the library and the lucille CLI
pip install "lucille[mcp] @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"  # plus the MCP server
uv sync --all-packages     # from a checkout of the repository
```

Requires Python 3.11 or later. The core library has no runtime
dependencies. Optional extras:

| Extra | Adds |
|---|---|
| `mcp` | `lu mcp`, the MCP server ([design/cobol/mcp-server.md](../../../design/cobol/mcp-server.md)) |
| `profiling` | timing and memory metrics for `--profile` |
| `postgres` | PostgreSQL backend for `lu scan` (`psycopg[binary]`) |

JCL, PL/I and assembler support are part of the core install. Standalone
single-file binaries for Linux, macOS, and Windows are also attached to
[GitHub Releases](https://github.com/samdion1994/Lucille/releases).

To get the CLI on your `PATH` without a project virtualenv:

```bash
uv tool install "lucille[mcp] @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"
uv tool install --editable packages/lucille   # from a clone, picking up code changes
```

The package is pure Python: one `py3-none-any` wheel serves every platform,
and nothing is compiled on install.

### For AI agents (Claude Code plugin)

The repository is also a Claude Code plugin marketplace. The plugin brings
the `cobol-analysis` skill (which command answers which question, and how
to read caveats and evidence), the MCP server, and a hook that runs
`lu cobol check edits` after every edit to a program, copybook or JCL member
and hands the agent back any reference the edit broke, there or in the
programs and jobs it reaches. Both run through `uvx`, so nothing but
[uv](https://docs.astral.sh/uv/) needs installing:

```text
/plugin marketplace add samdion1994/Lucille
/plugin install cobol@lucille
```

The server answers about the directory Claude Code runs in. Other MCP
clients: see [design/cobol/mcp-server.md](../../../design/cobol/mcp-server.md). The
`cobol` plugin is listed in the repository root's `.claude-plugin/marketplace.json`.

[design/cobol/ai-agents.md](../../../design/cobol/ai-agents.md) is the full guide to using AI agents
with lu cobol, lu jcl and lu mock: setup for Claude Code (both
plugins and their hooks) and for Cursor, Copilot and Codex (MCP), which
command answers which question, the recommended workflows, and what the
benchmarks show.


## Quick start

```bash
lu cobol parse src/ORDPOST.cbl --copybook-path copybooks -o ordpost.json
lu cobol lint src/*.cbl --format text --fail-on error
lu cobol --help                  # every command, grouped by task
lu cobol lint --help             # every flag of one command, with examples
```

```python
from lucille.cobol import parse_cobol

result = parse_cobol("src/ORDPOST.cbl")      # a path, or the source text itself
if result.success:
    print(result.ast.program_name)           # ORDPOST
for error in result.errors:
    print(error)
```

## Every command, with an example

`lu cobol` has <!-- okf:gen cli-subcommand-count -->57<!-- /okf:gen -->
subcommands, one per analyzer or generator. Every one picks its output the
same way: `--format json` (or just `--json`) for JSON, `--format text` for a
readable rendering, plus any format of its own (`sarif`, `mermaid`, `csv`,
...). Most default to JSON; the question subcommands, `check records` and
`config` default to text. `-o FILE` writes a file and `--compact` drops the
JSON indentation. Every JSON result carries a top-level `caveats` list (what
could not be checked), and every text result ends with the same `Caveats (what
could not be checked):` block. Commands that print source, records or an AST
(`parse`, `tokenize`, `preprocess`, `generate data`, `generate decode`,
`generate fixtures`, `generate schema`, `convert`) have no text format.
`lu cobol <command> --help` lists all its flags with more examples. The full
flag reference is the generated table in
[.okf/cli.md](../../../.okf/cobol/cli.md#subcommand-reference).

The examples below are run from the root of a project laid out like this.
The `lucille.toml` saves passing `--copybook-path copybooks` and
`--proc-path proclib` to every command (a flag on the command line always
wins over it):

```text
lucille.toml         copybook_path = ["copybooks"], proc_path = ["proclib"]
src/               ORDEDIT.cbl ORDVAL.cbl ORDPOST.cbl POSTDOM.cbl POSTINTL.cbl ...
copybooks/         ORDREC.cpy HISTREC.cpy ADDRREC.cpy ...
jcl/               ORDNIGHT.jcl ORDMONTH.jcl
proclib/           ORDEDITP ORDRPTP          (cataloged PROCs)
defs/              BANKDDL.ddl CUSTPSB.psb BANKCSD.csd ACCTSET.bms ...
```

```toml
# lucille.toml
[cobol]
version = 1

[cobol.project]
copybook_path = ["copybooks"]
proc_path = ["proclib"]
```

The order programs come from [tests/eval/shop/](../../../tests/cobol/eval/shop/), and the
SQL, CICS, IMS and LE examples use the programs in
[tests/samples/enterprise/](../../../tests/cobol/samples/enterprise/).
[tests/test_readme_examples.py](../../../tests/cobol/test_readme_examples.py) builds this
project from them and runs every example in this section and the next.

Flags most commands share: `--copybook-path DIR` (repeatable),
`--define SYMBOL[=VALUE]` for `>>DEFINE`, `--source-format auto|fixed|free`,
`--encoding ENC`, `--program NAME` (pick one unit of a nested program),
`--error-recovery fail-fast|collect-all` (the CLI defaults to `collect-all`)
and, on any command, `--config FILE` / `--no-config`.

### Parse and preprocess

| Command | What it gives you |
|---|---|
| `parse` | The whole program as AST JSON (`--find-type` to keep one node type, `--errors`, `--stats`; several files, `--glob` or a directory parse in parallel) |
| `preprocess` | Fixed-format source turned into free-form text (columns 8-72, continuations merged); `--expand` also expands every `COPY` / `REPLACE`, with optional `--source-map` back to the original lines |
| `tokenize` | The lexer's token stream |

```bash
lu cobol parse src/ORDPOST.cbl -o ordpost.json
lu cobol parse src/ORDPOST.cbl --find-type CallStatement
lu cobol parse --glob 'src/*.cbl' --workers 4 -o asts.json
lu cobol preprocess --expand src/ORDPOST.cbl --source-map
lu cobol preprocess src/ORDPOST.cbl --define DEBUG
lu cobol tokenize src/ORDPOST.cbl
```

### Lint and CI

| Command | What it gives you |
|---|---|
| `lint` | Every checker in one pass, one severity-graded finding list (`json`, `text`, `sarif`, `github`) |
| `check edits` | After an edit: the references it broke, in the changed files and in every program and job they reach (missing copybooks, undefined names, CALL mismatches, missing PROCs, programs and DDs); only what is new since `HEAD` or `--since REF` |
| `analyze --tree` | Analyzers over a whole source tree, with per-file fault isolation, cross-file duplicate paragraphs and an on-disk cache |
| `lu config` | The `lucille.toml` in effect, and where it came from |

```bash
lu cobol lint src/ORDPOST.cbl --format text
lu cobol lint src/*.cbl --format text --min-severity warning --fail-on error
lu cobol lint --glob 'src/**/*.cbl' --rule dead-code --rule move-type-check
lu cobol lint src/ORDRPT.cbl src/ORDEDIT.cbl --rule truncation --rule file-status --format text
lu cobol lint src/ORDPOST.cbl --callee-path src --format text   # also checks each CALL against its callee
lu cobol lint --changed-since origin/main --format github --fail-on error
lu cobol check edits --format text                    # what the uncommitted edits broke
lu cobol check edits --since origin/main --format github
lu cobol lint --new-code-since origin/main --scope call-check=all --format github --fail-on error
lu cobol lint src/*.cbl --format sarif -o lint.sarif
lu cobol lint --glob 'src/**/*.cbl' --write-baseline lint-baseline.json
lu cobol lint --glob 'src/**/*.cbl' --baseline lint-baseline.json --fail-on warning
lu cobol analyze --tree --glob 'src/*.cbl' --analyzer health --clones --cache-dir .cache
lu cobol analyze --tree src/*.cbl --format sarif -o scan.sarif
lu config
```

```text
$ lu cobol lint src/ORDPOST.cbl --format text
src/ORDPOST.cbl:54:8: warning [dead-code] paragraph 9000-OLD-RECALC can never be reached
src/ORDPOST.cbl:56:8: warning [dead-code] paragraph 9100-OLD-AUDIT can never be reached
2 finding(s): 0 error, 2 warning, 0 info (36 rule(s) ran)
```

```text
$ lu cobol lint src/ORDRPT.cbl src/ORDEDIT.cbl --rule truncation --rule file-status --format text
src/ORDRPT.cbl:35:12: warning [truncation] MOVE WS-TOTAL (signed 11 integer + 2 decimal digits) TO RPT-TOTAL (signed 10 integer + 2 decimal digits) loses high-order digits
src/ORDRPT.cbl:36:12: warning [truncation] MOVE WS-FEES (signed 7 integer + 2 decimal digits) TO RPT-FEES (signed 6 integer + 2 decimal digits) loses high-order digits
src/ORDEDIT.cbl:7:12: warning [file-status] file ORDER-IN declares FILE STATUS WS-IN-STAT, but the program never tests it: a failed OPEN, READ or WRITE goes unnoticed
...
5 finding(s) in 2 file(s): 0 error, 5 warning, 0 info
```

`lint` runs ten analyzers over one parse: dead code, unused variables, MOVE
type checks, I/O sequencing, LINKAGE checks, recursion risk, complexity,
DCLGEN, SQL/CICS checks and PII exposure (`pii-exposure`), plus `line-length`
(fixed-format text past column 80, or a word cut at column 72, in the program
and its copybooks).
Seven bug-pattern rules look for classic production bugs that compile
cleanly:

| Rule | Finds |
|---|---|
| `truncation` | A MOVE, ADD, SUBTRACT or COMPUTE that cuts digits or characters (`9(9)` into `9(3)`; a literal longer than its receiver) |
| `subscript-range` | A literal subscript outside the OCCURS bounds (`WS-ENT(11)` on `OCCURS 10`) |
| `next-sentence` | NEXT SENTENCE inside an IF closed by END-IF, which skips the statements after the END-IF |
| `perform-range` | `PERFORM B THRU A` backwards, a GO TO out of a PERFORM range, a main line that falls into a PERFORMed paragraph |
| `file-status` | A FILE STATUS the program never tests |
| `uninitialized` | A numeric item read but never set, with no VALUE |
| `obsolete-verb` | ALTER |

Ten more catch what IBM's compiler would reject or warn about, before the
mainframe compile does (an `error` is what the compiler rejects):

| Rule | Finds |
|---|---|
| `undefined-name` | A data name, paragraph or file nothing declares (quiet, with a caveat, when a COPY member could not be expanded) |
| `value-clause` | A VALUE that does not fit its PICTURE (`PIC X(3) VALUE 'ABCDE'`, `PIC 9(3) VALUE 12345`, `PIC 9 VALUE SPACES`), a level-88 value its item can never hold, a VALUE in the LINKAGE or FILE SECTION |
| `data-layout` | A REDEFINES larger than the item it redefines, a `RECORD CONTAINS` that disagrees with the record |
| `comparison` | A comparison that can never be true: `PIC 9(3)` against 5000, an unsigned item `< 0`, `PIC X(3) = 'ABCDE'` |
| `search-table` | SEARCH on a table without INDEXED BY, SEARCH ALL without a KEY |
| `divide-by-zero` | DIVIDE by the literal zero |
| `subscript-usage` | A wrong number of subscripts, a table element with none, a subscript on a non-table, `(start:length)` outside the item |
| `procedure-structure` | A duplicated paragraph name; an empty paragraph (info) |
| `corresponding` | MOVE CORRESPONDING between groups with no names in common |
| `arithmetic-operand` | ADD, COMPUTE ... on a PIC X or group item |

Eight more rules check what other COBOL linters (SonarQube, IBM Developer for
z/OS code review) check:

| Rule | Finds |
|---|---|
| `constant-condition` | A condition that is always true or false: `IF WS-A = WS-A`, `WS-A = 'X' AND WS-A = 'Y'` |
| `duplicate-branch` | An EVALUATE WHEN or an ELSE IF that repeats an earlier test, so its statements never run |
| `self-assignment` | `MOVE X TO X` |
| `stop-run-in-subprogram` | STOP RUN in a CALLed program (PROCEDURE DIVISION USING, or nested), which ends the whole run unit |
| `string-pointer` | A STRING/UNSTRING pointer set to 0 just before, or whose PICTURE cannot reach the field's length + 1 |
| `loop-variable` | A PERFORM VARYING body that changes its own control variable |
| `evaluate-other` | EVALUATE without WHEN OTHER (info) |
| `nesting-depth` | IF/EVALUATE/PERFORM nested more than 5 deep (info) |

With `--callee-path DIR` (or `callee_path` in `lucille.toml`), the `call-check`
rule also compares every CALL with the program it calls (argument count,
passing mode, byte length, usage), so a caller passing 8 bytes to a 10-byte
LINKAGE item fails the lint gate.

`--rule` and `--disable` narrow the run, `--severity RULE=LEVEL` re-grades a
rule, `--min-severity` trims the output (by default `text` and `github` show
warnings and errors, `json` and `sarif` everything), and `--fail-on error`
exits 1 when a finding at that severity was reported, so it can gate a build.
A comment silences one finding where it is (`*> cobol-lint:
disable-next-line=dead-code`), and `--write-baseline` / `--baseline` record
today's findings so a gate on a legacy codebase fails only on new ones.
IBM's CICS copybooks `DFHAID` and `DFHBMSCA` are built in, and a copybook
that cannot be found is named in the report's caveats instead of failing the
file (`--strict-copybooks` restores the failure).
It takes many files at once (`FILE...`, `--glob`, `--files-from`),
`--changed-since REF` lints only the programs a git change touched (and those
that `COPY` a changed copybook), and `--format github` annotates the pull
request. `--new-code-since REF` keeps only the findings on lines a change
added or edited, like a Sonar new-code gate, and `--scope RULE=all` judges
chosen rules on the whole codebase instead. `lint`, `analyze --tree` and
`check calls` write SARIF 2.1.0 with `--format sarif`, which GitHub code
scanning and IDE problem panes read directly. CI recipe and pre-commit hooks:
[design/cobol/ci-lint.md](../../../design/cobol/ci-lint.md). This repository is also a GitHub Action
(`uses: samdion1994/Lucille/actions/cobol-lint@main`, or a release tag) that runs the gate in a few lines:
[design/cobol/github-action.md](../../../design/cobol/github-action.md).

`analyze --tree` runs `health` and `redundancy` by default; `--analyzer` picks
others (`dead-code`, `complexity`, `lint`, ...). With `--cache-dir`, a file
whose source, copybooks and copybook directories are unchanged reuses its
report from the last run.

### Analyze one program

Each command reads one program (or, for `analyze data-items`, a bare copybook)
and writes one report.

| Command | What it gives you |
|---|---|
| `analyze` | A composite technical-debt score with its worst offenders |
| `analyze unused --inside` | Dead paragraphs, unused data items and duplicated paragraphs together (retired names `analyze dead-code`, `analyze unused-variables`, `analyze redundancy` still work) |
| `analyze program-flow` | The control-flow graph (PERFORM, GO TO, CALL, fall-through) as JSON, Mermaid or DOT |
| `analyze complexity` | Cyclomatic complexity per paragraph and section |
| `analyze io-sequence` | OPEN / READ / WRITE / CLOSE ordering mistakes |
| `analyze dynamic-calls` | The targets a dynamic `CALL identifier` can reach |
| `analyze language-env` | Intrinsic functions and LE callable services the program uses |
| `analyze ims-dli` | IMS DL/I calls and the segments they reference; with `--psb`, each call's database and the calls the PSB does not allow |
| `analyze data-items` | Every data item's byte offset, length, USAGE, REDEFINES and level-88 values |
| `analyze signature` | The program's calling interface, with a ready-made `CALL` |
| `analyze xref` | A cross-reference of every symbol: where it is defined, read and written |
| `analyze business-rules` | The decisions, validations and calculations, as rules |
| `analyze lineage` | Where one field's value flows inside the program |
| `analyze diff` | What changed in behavior between two versions (reformatting is no change) |
| `analyze pii` | PII / sensitive data item classification and unmasked output exposures (`DISPLAY`, `WRITE`/`REWRITE`, `EXEC CICS`) |
| `check dclgen` | SQL host variables against their DCLGEN columns, or against the real DB2 DDL with `--ddl` |
| `lint --rule <rule>` | Single-rule runs for `recursion-check`, `move-type-check`, `linkage-check`, `sql-cics-check`, `pii-exposure` and the other lint rules |

```bash
lu cobol analyze unused --inside src/ORDPOST.cbl
lu cobol analyze unused-variables src/ORDPOST.cbl --exclude-copybook-variables   # older name, for this flag
lu cobol analyze program-flow src/ORDPOST.cbl --format mermaid -o flow.mmd
lu cobol lint --rule recursion-check src/ORDPOST.cbl
lu cobol analyze complexity src/ORDPOST.cbl
lu cobol analyze src/ORDPOST.cbl
lu cobol analyze unused --inside src/ORDPOST.cbl --min-clone-statements 5
lu cobol analyze io-sequence src/ORDPOST.cbl
lu cobol lint --rule move-type-check src/ORDPOST.cbl
lu cobol lint --rule linkage-check src/POSTDOM.cbl
lu cobol lint --rule sql-cics-check src/DB2BATCH.cbl
lu cobol check dclgen src/DB2BATCH.cbl
lu cobol check dclgen src/ACCTUPD.cbl --ddl defs/BANKDDL.ddl
lu cobol analyze dynamic-calls src/ORDPOST.cbl
lu cobol analyze language-env src/LESERV.cbl
lu cobol analyze ims-dli src/IMSMPP.cbl
lu cobol analyze ims-dli src/CUSTUPD.cbl --psb defs/CUSTPSB.psb
lu cobol analyze data-items copybooks/ORDREC.cpy
lu cobol analyze signature src/POSTDOM.cbl
lu cobol analyze xref src/ORDPOST.cbl
lu cobol analyze business-rules src/ORDVAL.cbl --format text
lu cobol analyze lineage src/ORDPOST.cbl --field ORD-AMT --format text
lu cobol analyze diff old/ORDPOST.cbl src/ORDPOST.cbl --format text
lu cobol analyze pii src/ORDPOST.cbl
```

```text
$ lu cobol analyze diff old/ORDPOST.cbl src/ORDPOST.cbl --format text
PROGRAM ORDPOST -> ORDPOST
3 changes

data:
  ~ [value-changed] WS-OLD-RATE: WS-OLD-RATE VALUE changed from 0.0150 to 0.0125

procedure:
  ~ [condition-changed] 2000-POST: IF condition changed: IF ORD-HELD OR ORD-REJECTED -> IF ORD-HELD
  ~ [paragraph-body-changed] 2000-POST: paragraph 2000-POST body changed
...
```

### Analyze a codebase

| Command | What it gives you |
|---|---|
| `analyze codebase-graph` | The CALL / LINK / XCTL and COPY graph of a source tree (JSON, DOT, Mermaid) |
| `analyze copybook-impact` | Every program a copybook change reaches, through nested `COPY` chains |
| `analyze unused` | Copybooks no program COPYs, and programs no program calls and no JCL step runs |
| `check calls` | Every `CALL` against the callee's `USING`: argument count, BY VALUE / BY REFERENCE, byte length, USAGE, `RETURNING` |
| `analyze reach` | Where a field's value flows across programs, files, DB2 columns and JCL datasets (`--all-paths` for every path) |
| `analyze change-scope --to PIC` | What breaks if a field's PICTURE changes |
| `lu jcl analyze programs` | Which program each JCL step runs, and each DD's dataset (needs `lucille.jcl`) |
| `lu defs` | A CICS CSD, BMS map, DB2 DDL, IMS DBD or PSB member as JSON (kind detected, or `--kind`) |

```bash
lu cobol analyze codebase-graph src/ --format mermaid -o graph.mmd
lu cobol analyze copybook-impact ORDREC src/
lu cobol analyze unused src/ --copybook-path copybooks --jcl jcl/ --format text
lu cobol check calls src/ --format text --fail-on error
lu cobol analyze reach --all-paths ORD-AMT src/ --jcl jcl/ --format text
lu cobol analyze reach --all-paths --dataset PROD.ORD.HISTORY src/ --jcl jcl/ --format text
lu cobol analyze change-scope ORD-CUST-ID --to '9(10)' --root src/ --jcl jcl/ --format text
lu jcl analyze programs jcl/ORDNIGHT.jcl --bindings
lu jcl analyze programs jcl/ORDNIGHT.jcl --dd-map
lu defs defs/BANKCSD.csd
lu defs defs/CUSTPSB.psb --strict
lu defs defs/BANKDDL.ddl --kind ddl
```

```text
$ lu cobol analyze change-scope ORD-CUST-ID --to '9(10)' --root src/ --jcl jcl/ --format text
ORD-CUST-ID -> PIC 9(10)
  ORDEDIT:ORD-REC.ORD-CUST-ID  PIC 9(8) (8 bytes) -> PIC 9(10) (10 bytes)
  ...
ERROR   truncation   ORDPOST:HIST-REC.HIST-CUST-ID (line 48)
        the value reaches a field holding 8 digits; the new PICTURE carries 10 digits: loses high-order digits
...
```

A dynamic `CALL` is followed to every target its variable can hold. When the
byte length changes, `change-scope --to` also lists the records whose later
fields shift, the `REDEFINES` that overlay the field, the files whose LRECL
changes (and the other programs reading the same dataset), and the CALL /
LINKAGE records on both sides.

### Test data

| Command | What it gives you |
|---|---|
| `generate data` | Synthetic records that fit each field's PICTURE, USAGE and level-88 values, as CSV, JSON, record bytes or hex |
| `generate decode` | A record file (ASCII or EBCDIC, fixed or variable) read back through a copybook |
| `convert` | Bidirectional conversion between record files and CSV, JSON or JSONL, with optional `--mask` PII masking |
| `check records` | Two record files compared field by field, matched on a key |
| `generate fixtures` | A test bundle for a whole program: one scenario per branch, the data each file, CALL, SQL or CICS boundary supplies, and what to assert |
| `generate schema` | A schema (`json-schema`, `avro`, `protobuf`, `sql`) or typed record codec (`python`, `java`) from a copybook |

```bash
lu cobol generate data copybooks/ORDREC.cpy --rows 100 --seed 7 -o orders.csv
lu cobol generate data copybooks/ORDREC.cpy --rows 100 --seed 7 --format record --charset ebcdic -o expected.dat
lu cobol generate data copybooks/ORDREC.cpy --rows 99 --seed 7 --format record --charset ebcdic -o actual.dat
lu cobol generate decode expected.dat --copybook copybooks/ORDREC.cpy --charset ebcdic --max-records 5
lu cobol convert expected.dat --copybook copybooks/ORDREC.cpy --charset ebcdic --to jsonl -o orders.jsonl
lu cobol check records expected.dat actual.dat --copybook copybooks/ORDREC.cpy --charset ebcdic --key ORD-ID
lu cobol generate fixtures src/ORDPOST.cbl --list-boundaries
lu cobol generate fixtures src/ORDPOST.cbl --scenarios all --seed 7 -o bundle.json
lu cobol generate fixtures src/ORDPOST.cbl --scenarios branches --format csv-dir -o fixtures/
lu cobol generate schema copybooks/ORDREC.cpy --to json-schema -o ordrec.schema.json
```

```text
$ lu cobol check records expected.dat actual.dat --copybook copybooks/ORDREC.cpy --charset ebcdic --key ORD-ID
compare ORD-REC (view ORD-REC), key ORD-ID, comparing values
expected: 100 records, actual: 99 records
matched 99, changed 0, missing 1, extra 0
...
```

A `--seed` makes `generate data` and `generate fixtures` output byte-identical
across runs. `check records` exits like `cmp`: 0 when the files match, 1 when
they differ, 2 when the run failed. The bundle format is in
[design/cobol/fixture-bundle-schema.md](../../../design/cobol/fixture-bundle-schema.md).

### Ask about a program or codebase

The MCP server's question tools, as plain subcommands: each prints a text
answer (or, with `--json`, exactly what the MCP tool of the same name
returns), every fact cited at a file and line under `--root` (default: the
current directory), and what could not be checked listed under caveats.

| Command | What it gives you |
|---|---|
| `analyze where-from --statements` | Only the statements that can change one field (replaces retired `analyze slice`), with the IFs they run under |
| `analyze brief` | A program on one screen: interface, files and their C/R/U/D use, SQL tables, calls, health, worst lint findings, the JCL that runs it |
| `analyze callers-of` | Every PERFORM / GO TO into a paragraph, or every CALL / LINK / XCTL to a program |
| `analyze where-from` | Where a field's value comes from, across programs, files, DB2 tables and CALLs |
| `analyze find-statements` | Parsed statements by verb, operand (and its role), text or paragraph, in one file or all of them |
| `analyze change-scope` | Everything a change to one field touches: lines, records, recompiles (and with `--to PIC`, truncation and layout impact) |
| `analyze dataset-users` | Every job, step and program that reads or writes a dataset or DB2 table (needs `lucille.jcl`) |
| `analyze jobs-running` | Every JCL step that runs a program, with its DD -> dataset bindings (needs `lucille.jcl`) |

```bash
lu cobol analyze where-from BALANCE src/ACCTUPD.cbl --statements --copybook-path copybooks
lu cobol analyze brief src/ACCTUPD.cbl --follow-calls
lu cobol analyze callers-of ACCTUPD
lu cobol analyze find-statements --verb 'EXEC CICS LINK'
lu cobol analyze jobs-running ACCTUPD --json
```

### Reference and integrations

| Command | What it gives you |
|---|---|
| `analyze language-env --lookup` | The signature of an LE callable service or intrinsic function, from the built-in catalogue (replaces retired `analyze le-info`) |

The MCP server that gives AI agents these analyzers (plus the `lu mock`
runners unless `--no-mock`, and scan-database tools) is the top-level `lu mcp`
command (needs the `[mcp]` extra), not a `lu cobol` subcommand.

```bash
lu cobol analyze language-env --lookup CEEDAYS
lu cobol analyze language-env --lookup NUMVAL-C
lu cobol analyze language-env --lookup --kind service
claude mcp add cobol -- lu mcp --root /path/to/checkout
copilot mcp add cobol -- lu mcp --root /path/to/checkout
```

The MCP server's tools answer "what is this program", "what is this field and
where is it used", "who calls this", "what does a change to this copybook
reach" and "show me this paragraph", with a `file:line` for every fact and a
list of what they could not check. See [design/cobol/mcp-server.md](../../../design/cobol/mcp-server.md).
The repo also ships a `cobol-analysis` agent skill
([ai/skills/cobol-analysis/SKILL.md](../../../../../ai/skills/cobol-analysis/SKILL.md))
that teaches an agent which subcommand answers which question.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. Analyzer findings alone never fail a run |
| 1 | A gate tripped: `--fail-on` (`lint`, `check calls`, `check edits`, `analyze change-scope --to`), `--strict` (`convert`, `lu jcl analyze programs`, `lu defs`), or files differ (`check records`) |
| 2 | The command line was rejected, a file could not be read, parsed or written, or some input only partly parsed (the output is still written; see stderr) |

## The Python API, with examples

Everything the CLI does is a library call. Each block below runs on its own
from the project root shown above.

### Parse

```python
from lucille.cobol import CobolParser, ErrorRecoveryMode, parse_cobol

result = parse_cobol("src/ORDVAL.cbl")             # FAIL_FAST: stops at the first error
print(result.success, result.errors, result.warnings)
print(result.ast.program_name)                     # ORDVAL
print(len(result.ast.find_all_by_type("CallStatement")))
json_text = result.ast.to_json()

parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
result = parser.parse("       IDENTIFICATION DIVISION.\n       PROGRAM-ID. HELLO.\n")
print(result.ast.program_name)                     # HELLO
```

`parse_cobol` takes a path or the source text. `ParseResult` also carries
`statistics` and, after copybook expansion, `expansion_source_map`.

### Copybooks, preprocessing and tokens

```python
from pathlib import Path

from lucille.cobol import (
    expand_copybooks,
    normalize_fixed_format,
    parse_cobol_with_expansion,
    tokenize_cobol,
)

source = Path("src/ORDPOST.cbl").read_text()

result = parse_cobol_with_expansion(source, "src/ORDPOST.cbl", copybook_paths=["copybooks"])
print(result.success)

expansion = expand_copybooks(source, ["copybooks"])
print(expansion.included_copybooks)                # the copybook files it read

free_form = normalize_fixed_format(source)         # columns 8-72, comments dropped
tokens = tokenize_cobol(source)
print(tokens[0].type.name, tokens[0].value)        # IDENTIFICATION_DIVISION IDENTIFICATION
```

### Many files

```python
from glob import glob

from lucille.cobol import ScanOptions, cross_file_clone_groups, parse_files, scan_files

for item in parse_files(glob("src/*.cbl"), workers=4):
    print(item.path, item.result.success if item.result else item.read_error)

report = scan_files(
    glob("src/*.cbl"),
    ScanOptions(analyzers=("health", "dead-code"), copybook_paths=("copybooks",)),
)
print(len(report.ok_files), len(report.failed_files))
print(cross_file_clone_groups(report))
```

`lucille.cobol.batch.parse_files_with_copybooks(paths, copybook_paths=[...])`
parses many files with their copybooks expanded.

### Analyze one program

Every analyzer takes a parsed `CobolProgram` and returns a report with
`to_dict()`. Most are `<Analyzer>().analyze(ast)`; the checkers are
`.check(ast)`.

```python
from lucille.cobol import (
    BusinessRuleExtractor,
    ComplexityAnalyzer,
    CRUDMatrixGenerator,
    DclgenChecker,
    DeadCodeAnalyzer,
    DynamicCallAnalyzer,
    IOLogger,
    LanguageEnvironmentAnalyzer,
    LintAnalyzer,
    ProgramFlowAnalyzer,
    RecursionRiskAnalyzer,
    RedundancyAnalyzer,
    TechnicalDebtAnalyzer,
    UnusedVariableAnalyzer,
    parse_cobol_with_expansion,
)
from lucille.cobol.analysis import (
    HostVariableResolver,
    IMSSegmentAnalyzer,
    IOSequenceAnalyzer,
    LinkageChecker,
    MoveTypeChecker,
)
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.program_signature import extract_signatures
from lucille.cobol.analysis.sql_cics_lint import SqlCicsAnalyzer
from lucille.cobol.analysis.xref import XrefAnalyzer
from lucille.cobol.layout.offsets import compute_program_data_items


def load(path):
    with open(path) as f:
        return parse_cobol_with_expansion(f.read(), path, copybook_paths=["copybooks"]).ast


ast = load("src/ORDPOST.cbl")

lint = LintAnalyzer().analyze(ast)                  # every checker below, in one pass
for finding in lint.findings:
    print(finding.rule, finding.severity, finding.location, finding.message)

DeadCodeAnalyzer().analyze(ast)                     # dead-code
UnusedVariableAnalyzer().analyze(ast)               # unused-variables
flow = ProgramFlowAnalyzer().analyze(ast)           # program-flow
RecursionRiskAnalyzer().analyze(ast)                # recursion-check
ComplexityAnalyzer().analyze(ast)                   # complexity
TechnicalDebtAnalyzer().analyze(ast)                # health
RedundancyAnalyzer().analyze(ast)                   # redundancy
IOSequenceAnalyzer().analyze(ast)                   # io-sequence
MoveTypeChecker().check(ast)                        # move-type-check
XrefAnalyzer().analyze(ast)                         # xref
FieldFlowAnalyzer().analyze(ast)                    # lineage
compute_program_data_items(ast)                     # data-items
IOLogger().analyze(ast)                             # every file operation, in order
CRUDMatrixGenerator().analyze(ast)                  # which file or table each program creates/reads/updates/deletes
DynamicCallAnalyzer().analyze(ast)                  # analyze: annotates each CALL with its possible targets

LinkageChecker().check(load("src/POSTDOM.cbl"))                  # linkage-check
print(extract_signatures(load("src/POSTDOM.cbl"))[0].to_dict())  # program-signature
BusinessRuleExtractor().analyze(load("src/ORDVAL.cbl"))          # business-rules

db2 = load("src/DB2BATCH.cbl")
SqlCicsAnalyzer().analyze(db2)                      # sql-cics-check
DclgenChecker().check(db2)                          # dclgen-check
HostVariableResolver().resolve(db2)                 # each SQL host variable -> its data item
LanguageEnvironmentAnalyzer().analyze(load("src/LESERV.cbl"))  # language-env
IMSSegmentAnalyzer().analyze(load("src/IMSMPP.cbl"))           # ims-dli
```

Flowcharts and diffs:

```python
from lucille.cobol import ProgramFlowAnalyzer, parse_cobol
from lucille.cobol.analysis.ast_diff import ProgramDiffer
from lucille.cobol.generators import DotFlowchartGenerator, MermaidFlowchartGenerator

ast = parse_cobol("src/ORDPOST.cbl").ast
flow = ProgramFlowAnalyzer().analyze(ast)
print(MermaidFlowchartGenerator().generate(flow))
dot = DotFlowchartGenerator().generate(flow)

diff = ProgramDiffer().diff(parse_cobol("old/ORDPOST.cbl").ast, ast)
print(diff.to_text())
```

### Analyze a codebase

```python
from glob import glob

from lucille.cobol.analysis.call_interface import CallInterfaceChecker
from lucille.cobol.analysis.codebase import CodebaseGraphBuilder, CopybookImpactAnalyzer
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.field_widening import FieldWideningAnalyzer
from lucille.cobol.analysis.lineage_graph import LineageGraph
from lucille.cobol.analysis.lineage_jcl import bindings_from_jobs, load_jobs
from lucille.cobol import parse_cobol_with_expansion

programs = sorted(glob("src/*.cbl"))

graph = CodebaseGraphBuilder(copybook_paths=["copybooks"]).build(programs)
print(graph.callers_of("ORDVAL"))                   # codebase-graph
print(graph.to_mermaid())

impact = CopybookImpactAnalyzer(graph).analyze("ORDREC")      # copybook-impact
print(impact.direct_programs)

calls = CallInterfaceChecker(copybook_paths=["copybooks"]).check_files(programs)
print(calls.to_text())                              # call-check

# field-impact and widen-check: one lineage graph over every program and the JCL
flows = []
for path in programs:
    with open(path) as f:
        ast = parse_cobol_with_expansion(f.read(), path, copybook_paths=["copybooks"]).ast
    flows.append(FieldFlowAnalyzer().analyze(ast))
jobs, errors = load_jobs(glob("jcl/*.jcl"), proc_path="proclib")
bindings, passthroughs = bindings_from_jobs(jobs)
lineage = LineageGraph(flows, bindings, passthroughs)

print(lineage.impact("ORD-AMT", direction="forward"))         # field-impact
widen = FieldWideningAnalyzer(lineage).analyze("ORD-CUST-ID", "9(10)")
for finding in widen.findings:                                # widen-check
    print(finding.severity, finding.kind, finding.program, finding.message)
```

### Test data

```python
from lucille.cobol.generators import (
    Charset,
    CopybookDataGenerator,
    DataGeneratorOptions,
    EncodingOptions,
    ProgramFixtureGenerator,
    RecordDecoder,
    compare_files,
)

options = DataGeneratorOptions(rows=100, seed=7)
generator = CopybookDataGenerator(options)
dataset = generator.generate_from_file("copybooks/ORDREC.cpy", copybook_paths=["copybooks"])
dataset.write_csv("orders.csv")                                # gen-data

# A record image needs every byte (FILLER too): use the record-image options.
ebcdic = EncodingOptions(charset=Charset.EBCDIC)
image = CopybookDataGenerator(options.for_record_image()).generate_from_file(
    "copybooks/ORDREC.cpy", copybook_paths=["copybooks"]
)
image.write_records("expected.dat", ebcdic)                    # gen-data --format record

decoder = RecordDecoder.from_copybook_file(
    "copybooks/ORDREC.cpy", opts=ebcdic, copybook_paths=["copybooks"]
)
decoded = decoder.decode_file("expected.dat", max_records=5)   # decode
print(decoded.to_csv())

result = compare_files(decoder, "expected.dat", "expected.dat", key=["ORD-ID"])
print(result.equal)                                            # compare: True

bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
    "src/ORDPOST.cbl", copybook_paths=["copybooks"], mode="all", seed=7
)                                                              # gen-fixtures
print([scenario.name for scenario in bundle.scenarios])
bundle.write_csv_dir("fixtures/")
```

### JCL, CICS, DB2 and IMS definitions

```python
from pathlib import Path

from lucille.defs import parse_definitions
from lucille.cobol.jcl import parse_jcl, resolve_dd_bindings

jcl = parse_jcl(Path("jcl/ORDNIGHT.jcl").read_text(), filename="ORDNIGHT.jcl", proc_paths=["proclib"])
for binding in resolve_dd_bindings(jcl):                       # jcl --bindings
    print(binding.step, binding.ddname, binding.dataset)
print(jcl.steps_running("ORDPOST"))

ddl = parse_definitions(Path("defs/BANKDDL.ddl").read_text())  # DB2 DDL
print([table.name for table in ddl.tables])

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.dclgen_check import DclgenChecker
from lucille.cobol.analysis.ims_psb_check import check_against_psb
from lucille.defs import parse_psb

acctupd = parse_cobol(Path("src/ACCTUPD.cbl").read_text()).ast
print(DclgenChecker(ddl=ddl).check(acctupd).ddl["drift"])     # check dclgen --ddl
psb = parse_psb(Path("defs/CUSTPSB.psb").read_text()).psbs[0]
custupd = parse_cobol(Path("src/CUSTUPD.cbl").read_text()).ast
print([f.message for f in check_against_psb(custupd, psb).findings])  # analyze ims-dli --psb
```

`parse_definitions` detects the kind itself and also reads CICS CSD
(`DEFINE PROGRAM/TRANSACTION/FILE ...`), BMS maps, and IMS DBD, PSB, ACBGEN
and MFS sources (`parse_csd`, `parse_bms`, `parse_ddl`, `parse_dbd`,
`parse_psb`, `parse_acb`, `parse_mfs` for one kind). `lu defs FILE` prints the
same reports as JSON, and `lu cobol check dclgen --ddl` / `lu cobol analyze
ims-dli --psb` check a program against them. Sample sources are in
[tests/defs/samples/](../../../tests/defs/samples/).

### LE catalogue, SARIF and project config

```python
from pathlib import Path

from lucille.cobol import LintAnalyzer, parse_cobol
from lucille.cobol.analysis.sarif import lint_results, sarif_log
from lucille.cobol.config.project import load_project_config
from lucille.cobol.dialects.le_signatures import intrinsic_signature, le_service_signature

print(le_service_signature("CEEDAYS").to_dict())               # le-info CEEDAYS
print(intrinsic_signature("NUMVAL-C").to_dict())

report = LintAnalyzer().analyze(parse_cobol("src/ORDPOST.cbl").ast)
log = sarif_log(lint_results(report.to_dict(), "src/ORDPOST.cbl"))  # lint --format sarif

config = load_project_config(Path.cwd())                       # config: the lucille.toml in effect
print(config.source, config.copybook_path)
```

The per-module reference, with every report field, is in the OKF topic
files ([.okf/analysis.md](../../../.okf/cobol/analysis.md),
[.okf/generators.md](../../../.okf/cobol/generators.md), [.okf/batch.md](../../../.okf/cobol/batch.md),
[.okf/jcl.md](../../../.okf/cobol/jcl.md), [.okf/defs/index.md](../../../.okf/defs/index.md)).

## Language coverage

IBM Enterprise COBOL through 6.4: fixed and free format, `COPY ... REPLACING`
and `REPLACE`, conditional compilation (`>>DEFINE`, `>>IF`, `>>EVALUATE`),
nested and contained programs, object-oriented `CLASS-ID` / `METHOD-ID`,
user-defined functions (`FUNCTION-ID`), DECLARATIVES, Report Writer, XML and
JSON statements, and `EXEC SQL`, `EXEC CICS` and `EXEC DLI` blocks. One
program per IBM program type (batch, VSAM, CICS, IMS, DB2, MQ, ...) runs
through the whole stack in the test suite; the matrix is in
[design/cobol/enterprise-program-types.md](../../../design/cobol/enterprise-program-types.md).

## Documentation

| For | Read |
|---|---|
| Using AI agents with these tools (setup, workflows, benchmarks) | [design/cobol/ai-agents.md](../../../design/cobol/ai-agents.md) |
| Using the MCP server | [design/cobol/mcp-server.md](../../../design/cobol/mcp-server.md) |
| The `lucille.toml` project config | [design/cobol/project-config.md](../../../design/cobol/project-config.md) |
| Linting COBOL in CI | [design/cobol/ci-lint.md](../../../design/cobol/ci-lint.md) |
| The GitHub Action (new code or whole codebase, per rule) | [design/cobol/github-action.md](../../../design/cobol/github-action.md) |
| The `gen-fixtures` bundle format | [design/cobol/fixture-bundle-schema.md](../../../design/cobol/fixture-bundle-schema.md) |
| Every subcommand and flag | [.okf/cli.md](../../../.okf/cobol/cli.md) |
| How the library works, area by area | [.okf/index.md](../../../.okf/cobol/index.md) |
| What the backend and lu mock rely on | [interface-contract.md](../../../design/cobol/interface-contract.md) |
| Everything under `design/cobol/`, including design plans | [design/cobol/README.md](../../../design/cobol/README.md) |

The `.okf/cobol/` folder is the reference documentation: one topic file per area
(lexer, parser, analyzers, generators, CLI, MCP, tests), written so that a
person or an AI agent loads only the file for the task at hand.
`tools/okf_check.py` checks what those files claim against the code.

## Development

```bash
uv sync --all-packages                           # at the repository root
git config core.hooksPath .githooks              # the OKF pre-commit check

# from packages/lucille
pytest tests/cobol -q -n 4 --no-cov              # fast run of this language
pytest -n auto                                   # everything, with the coverage floors
COBOLPARSER_PERF=1 pytest tests/cobol/performance/test_large_program.py --no-cov   # 40k-line perf lane

ruff check . && ruff format .
python tools/mypy_ratchet.py
```

`.github/workflows/ci.yml` runs lint, ratchets, import contracts, OKF checks,
the test suite and coverage floors on every push to `main` and pull request;
run the commands above locally before pushing. Test layout and markers:
[.okf/tests.md](../../../.okf/cobol/tests.md).

## License

GNU Affero General Public License v3.0 or later. Copyright © 2026 Samuel Dion.
See [LICENSE](../../../LICENSE).
