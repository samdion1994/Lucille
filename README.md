<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/lucille-banner-dark.svg">
    <img src="assets/logo/lucille-banner.svg" alt="Lucille, a black-and-white shaggy dog in a sage-green circle, beside the name Lucille" width="420">
  </picture>
</p>

# Lucille

Need to parse a COBOL program, maybe check if a variable is used, or need to see if your changes might break something? **Lucille will always be willing to help.**

Lucille is a command-line tool for COBOL, JCL, PL/I and Assembler. It can parse, lint, analyze and check programs, generate test data from copybooks, mock dependencies and run tests. Everything runs purely on your own system—no external servers, cloud services, or data leaving your machine.

**No AI inside.** Lucille reads your code with parsers, not a model, so the same code always gives the same answer. AI agents can use what it prints, but it never needs one. The only place a model can appear is the optional Ask bar of `lu floorplan serve`, which passes your question to the Claude Code or Copilot CLI if you have one.

But mostly, **it is a passion project**.

## Use cases

Each one is a real run on AWS CardDemo (31 programs, 38 jobs), shortened where you see `...`. Some you type yourself; some you ask your AI agent, and Lucille answers for it.

| Use case | Who asks |
| --- | --- |
| [If I change a shared routine, what do I impact?](#if-i-change-a-shared-routine-what-do-i-impact) | you |
| [What does this job touch?](#what-does-this-job-touch) | you |
| [Nobody remembers how this app works](#nobody-remembers-how-this-app-works) | you |
| [What actually runs when the whole batch runs?](#what-actually-runs-when-the-whole-batch-runs) | you |
| [How big and risky is this program?](#how-big-and-risky-is-this-program) | you |
| [What breaks if I widen this field?](#what-breaks-if-i-widen-this-field) | your agent |
| [Who writes and reads this dataset?](#who-writes-and-reads-this-dataset) | your agent |
| [If this input value changes, which outputs change?](#if-this-input-value-changes-which-outputs-change) | your agent |
| [Which paragraphs can never run?](#which-paragraphs-can-never-run) | your agent |
| [Where does each field sit in the record?](#where-does-each-field-sit-in-the-record) | your agent |
| [Did the agent's edit break something?](#did-the-agents-edit-break-something) | nobody: it runs after every edit |

For the agent ones, run `lu init` once ([AI agents](#ai-agents)), then type the question to the agent in plain words. When it names a field, dataset or program of the checkout, Lucille runs the right command before the agent starts and hands it the answer. `lu ask "..." --format text` prints what the agent receives, which is what the examples show.

### If I change a shared routine, what do I impact?

`CSUTLDTC` is the date check that CardDemo's screens share. Ask who calls it:

```console
$ lu cobol analyze callers-of CSUTLDTC --root . --format text
caller_count: 5
calling_programs: COACTUPC, CORPT00C, COTRN02C
callers:
  - copy/CSUTLDPY.cpy:293  COACTUPC
    via: CALL
    copied_at: src/COACTUPC.cbl:4232
    from: EDIT-DATE-LE
    runs_as: online (CICS)
  - src/CORPT00C.cbl:392  CORPT00C
    via: CALL
    from: PROCESS-ENTER-KEY
    runs_as: online (CICS)
  ...
```

Three programs and five call sites to retest, all online. Searching the programs for `CSUTLDTC` finds only two of them: `COACTUPC` never names it, because its call sits in a copybook it copies. Lucille follows the `COPY` and gives you both lines.

### What does this job touch?

`INTCALC` computes interest. One command lists the program it runs, what that program calls and copies, and every dataset read or written:

```console
$ lu call-tree INTCALC
batch_job INTCALC  (jcl/INTCALC.jcl)
|-- executes CBACT04C [program]  src/CBACT04C.cbl
|   |-- calls CEE3ABD [program] system
|   |-- reads_file TCATBAL-FILE [file] internal
|   ...
|   |-- includes CVACT01Y [copybook]  copy/CVACT01Y.cpy
|   ...
|   |-- COBOL_DATASET_WRITES AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS [dataset] external
|   ...
|   `-- COBOL_DATASET_WRITES AWS.M2.CARDDEMO.SYSTRAN(+1) [dataset] external
...
`-- creates_dataset AWS.M2.CARDDEMO.SYSTRAN(+1) [dataset] external
  copybooks (5): CVACT01Y, CVACT03Y, CVTRA01Y, CVTRA02Y, CVTRA05Y
  ...
  programs (1): CBACT04C
  system (1): CEE3ABD
```

### Nobody remembers how this app works

Two commands write the documentation, straight from the scan and without AI: a page for every program and job, with diagrams, saying what each one is for, what starts it, what it calls, the data it reads and writes, and its business rules.

```console
$ lu scan . && lu docs
...
entry points: 60 (batch_job 38, cics_transaction 5, cics_program 17)
metrics: 31 programs scored, 69 summaries (`lu metrics`)
results: 11201 data items, 18679 field flows
...
wrote 31 program pages and 38 job pages to lucille-docs (72 pages: 72 written, 0 unchanged, 0 removed)
start at lucille-docs/index.md
...
```

The page of `CBACT04C`, the interest program, opens like this:

```markdown
# CBACT04C

*COBOL program · `src/CBACT04C.cbl`*

> This is a interest calculator program

COBOL batch program, 652 lines, 23 paragraphs, complexity up to 7. Started by job INTCALC. Reads AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS, AWS.M2.CARDDEMO.DISCGRP.VSAM.KSDS, AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS; writes AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, AWS.M2.CARDDEMO.SYSTRAN(+1). 1 validation, 3 calculations. Uses 5 copybooks.
```

and this is the diagram on the page of its `INTCALC` job:

```mermaid
flowchart LR
    n0["STEP15<br/>CBACT04C"]
    n1[("AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS")]
    n2[("AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS")]
    n3[("AWS.M2.CARDDEMO.CARDXREF.VSAM.AIX.PATH")]
    n4[("AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS")]
    n5[("AWS.M2.CARDDEMO.DISCGRP.VSAM.KSDS")]
    n6[("AWS.M2.CARDDEMO.SYSTRAN(+1)")]
    n1 --> n0
    n2 --> n0
    n3 --> n0
    n0 <--> n4
    n5 --> n0
    n0 --> n6
```

See [every page it writes for CardDemo](packages/lucille/examples/docs/carddemo/README.md), add-on applications included. For a picture of the whole checkout to click through, build the map:

```console
$ lu floorplan build .
...
parts: 14 (Accounts, Customers, Cards, Users, Reports, Sign-on and menus, Posts, Batch jobs, Programs, Copybooks, Datasets, CICS files, IBM and vendor programs, Not in the repository), 83 smaller
files: 118, links: 539, transactions: 5, flows: 7
...
map: floorplan/index.html
```

### What actually runs when the whole batch runs?

Run CardDemo's whole daily cycle off the mainframe, on its own sample data, and keep the path it took. This one needs GnuCOBOL; the output is from the [full walk-through](packages/lucille/docs/mock/whole-app.md), which has every step.

```console
$ lu mock app run out/app.toml --record --json-report out/record.json --trace out/trace
APP app: recorded (20 jobs: 20 recorded)
  job CLOSEFIL  recorded   1/1 steps ran, 1 stubbed
  job ACCTFILE  recorded   3/3 steps ran
...
  job POSTTRAN  recorded   1/1 steps ran
  job INTCALC   recorded   1/1 steps ran
...
  execution path: out/trace/path.md (4 COBOL steps traced; steps: path.json beside it)
  lines that ran, on the source: out/trace/index.html
```

20 jobs and 67 steps in about 9 seconds. From 300 daily transactions the run posted 262 and rejected 38 as over the credit limit. The path file says which way each pass of the posting program went:

```text
| Passes | Route of one pass |
| 212 | 1000-DALYTRAN-GET-NEXT > 1500-VALIDATE-TRAN > 1500-A-LOOKUP-XREF > 1500-B-LOOKUP-ACCT > 2000-POST-TRANSACTION > Z-GET-DB2-FORMAT-TIMESTAMP > 2700-UPDATE-TCATBAL > 2700-B-UPDATE-TCATBAL-REC > 2800-UPDATE-ACCOUNT-REC > 2900-WRITE-TRANSACTION-FILE |
| 50 | 1000-DALYTRAN-GET-NEXT > ... > 2700-UPDATE-TCATBAL > 2700-A-CREATE-TCATBAL-REC > 2800-UPDATE-ACCOUNT-REC > 2900-WRITE-TRANSACTION-FILE |
| 38 | 1000-DALYTRAN-GET-NEXT > 1500-VALIDATE-TRAN > 1500-A-LOOKUP-XREF > 1500-B-LOOKUP-ACCT > 2500-WRITE-REJECT-REC |
| 1 | 1000-DALYTRAN-GET-NEXT |
```

and the source page shows the same run line by line, with how many times each line ran:

```text
 210  300x                PERFORM 1500-VALIDATE-TRAN
 211  300x                IF WS-VALIDATION-FAIL-REASON = 0   [IF: true 262, false 38]
 212  262x                  PERFORM 2000-POST-TRANSACTION
 213                      ELSE
 214   38x                  ADD 1 TO WS-REJECT-COUNT
 215   38x                  PERFORM 2500-WRITE-REJECT-REC
```

### How big and risky is this program?

A few lines from the scan database, to read before the source:

```console
$ lu metrics CBTRN02C
CBTRN02C  src/CBTRN02C.cbl  (cobol program)
CBTRN02C: COBOL batch program, 731 lines, 27 paragraphs, complexity up to 6. Started by job POSTTRAN. Reads AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS, AWS.M2.CARDDEMO.DALYTRAN.PS, AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS; writes AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS, AWS.M2.CARDDEMO.DALYREJS(+1), AWS.M2.CARDDEMO.TCATBALF.VSAM.KSDS, AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS. 3 validations, 3 calculations. Uses 5 copybooks.
size       731 lines (619 code), ~6,908 tokens to read whole; summary ~161, business rules ~114
complexity max 6 (PROCEDURE DIVISION), total 80, 27 paragraphs, 339 statements, nesting 4, 0 GO TO, 0 ALTER
dead code  0 paragraphs nothing reaches
unused     5 fields of its own nothing names: FD-TRAN-RECORD (67), FD-TRAN-ID (68), FD-CUST-DATA (69), FD-XREF-DATA (79), TWO-BYTES-LEFT (136); 0 more in its copybooks
reach      fan-in 1, fan-out 5; a change reaches 0 programs and 1 jobs (1 files), 1 entry points, 4 datasets written
to mock    call CEE3ABD; file ACCOUNT-FILE, DALYREJS-FILE, DALYTRAN-FILE, TCATBAL-FILE, TRANSACT-FILE (+1 more)
tests      none
risk       38 medium: reached by 1 entry point; no tests
```

`lu metrics` alone ranks every program by risk.

### What breaks if I widen this field?

Ask the agent: *"What breaks if I widen ACCT-ID to 12 digits?"* Lucille reads the new size from the question and answers before any edit:

```console
$ lu ask "What breaks if I widen ACCT-ID to 12 digits?" --format text
$ lu cobol analyze change-scope ACCT-ID --root . --to 9(12) --format text
ACCT-ID -> PIC 9(12)
  ACCOUNT-RECORD.ACCT-ID  PIC 9(11) (11 bytes) -> PIC 9(12) (12 bytes) in 11 programs
Summary:
  programs to change (8): CBACT01C, CBACT04C, CBEXPORT, CBIMPORT, CBSTM03A, CBTRN01C, CBTRN02C, COACTUPC
  programs to recompile (11): CBACT01C, CBACT04C, CBEXPORT, CBIMPORT, CBSTM03A, CBTRN01C, CBTRN02C, COACTUPC, COACTVWC, COBIL00C, COTRN02C
  record ACCOUNT-RECORD: 300 -> 301 bytes in 11 program(s)
  file CBEXPORT DD ACCTFILE: record length changes (AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS)
  file CBIMPORT DD ACCTOUT: record length changes (AWS.M2.CARDDEMO.ACCTDATA.IMPORT)
  jobs to rerun (6): CBEXPORT, CBIMPORT, CREASTMT, INTCALC, POSTTRAN, READACCT
  tests to rerun: none
...
ERROR   truncation   CBACT01C:OUT-ACCT-REC.OUT-ACCT-ID (line 216)
        the value reaches a field holding 11 digits; the new PICTURE carries 12 digits: loses high-order digits
...
```

### Who writes and reads this dataset?

Ask the agent: *"Who writes and reads AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS?"*

```console
$ lu ask "Who writes and reads AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS?" --format text
$ lu jcl analyze lineage jcl --proc-path proc
Dataset AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS:
  writer job COMBTRAN step STEP10 DD TRANVSAM DISP=IDCAMS
  ...
  writer job TRANFILE step STEP15 DD TRANVSAM DISP=IDCAMS
  reader job CBEXPORT step STEP02 DD TRANSACT DISP=SHR
  reader job CREASTMT step STEP010 DD SORTIN DISP=SHR
  reader job POSTTRAN step STEP15 DD TRANFILE DISP=SHR
  ...
Job dependencies (producer -> consumer: datasets):
  ...
  COMBTRAN -> POSTTRAN: AWS.M2.CARDDEMO.TRANSACT.VSAM.KSDS
  ...
```

### If this input value changes, which outputs change?

Ask the agent: *"If ACCT-CURR-BAL of AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS changes, which output fields change?"* Lucille follows the value through every job that reads the dataset, with the line of each step:

```console
$ lu ask "If ACCT-CURR-BAL of AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS changes, which output fields change?" --format text
$ lu cobol analyze reach ACCT-CURR-BAL src --jcl jcl --dataset AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS --format text
Value reach of ACCT-CURR-BAL of AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS
  Datasets reached:
    ...
    AWS.M2.CARDDEMO.ACCTDATA.PSCOMP  (final): OUT-ACCT-REC.OUT-ACCT-CURR-BAL  [CBACT01C (READACCT/STEP05)]
    ...
  How, program by program:
  ...
  CBACT01C (READACCT/STEP05) <- ACCTFILE (AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS)
    src/CBACT01C.cbl:243: WRITE OUT-ACCT-REC -> OUTFILE: OUT-ACCT-CURR-BAL
      because:
        src/CBACT01C.cbl:166: READ ACCTFILE bytes 12-23 -> FD-ACCT-DATA, ACCT-CURR-BAL
        src/CBACT01C.cbl:218: MOVE ACCT-CURR-BAL -> OUT-ACCT-CURR-BAL
    ...
```

### Which paragraphs can never run?

Ask the agent: *"Which paragraphs of COCRDUPC can never run?"*

```console
$ lu ask "Which paragraphs of COCRDUPC can never run?" --format text
$ lu cobol analyze dead-code src/COCRDUPC.cbl --format text
dead-code -- COCRDUPC (src/COCRDUPC.cbl)
========================================
dead_code:
  - src/COCRDUPC.cbl:1190  0000-MAIN-EXIT
    type: PARAGRAPH
    origin: src/COCRDUPC.cbl:560
    location_basis: expanded
summary:
  total_procedures: 47
  referenced_procedures: 46
  dead_procedures: 1
```

### Where does each field sit in the record?

Ask the agent: *"Byte offsets of the records in COBSWAIT"*

```console
$ lu ask "Byte offsets of the records in COBSWAIT" --format text
$ lu cobol analyze data-items src/COBSWAIT.cbl --format text
data-items -- COBSWAIT (src/COBSWAIT.cbl)
=========================================
items:
  - MVSWAIT-TIME
    qualified_name: MVSWAIT-TIME
    level: 1
    is_group: no
    picture: 9(8)
    usage: COMP
    byte_offset: 0
    byte_length: 4
    ...
```

### Did the agent's edit break something?

Nobody has to ask. Say the agent renames `ACCT-GROUP-ID` to `ACCT-GRP-ID` in the copybook `CVACT01Y` and stops there. After the edit, the hook runs this and hands the agent the six programs it just broke:

```console
$ lu cobol check edits --format text
src/CBACT01C.cbl:211: error [undefined-name] ACCT-GROUP-ID is not declared as a data item anywhere in the program (and 1 more use(s)); the compiler rejects the statement
src/CBACT04C.cbl:210: error [undefined-name] ACCT-GROUP-ID is not declared as a data item anywhere in the program; the compiler rejects the statement
...
6 broken reference(s): 6 error, 0 warning, 0 info; 11 program(s) and 0 JCL member(s) checked; only what is new since HEAD counts (3 older finding(s) left out)
```

## What you can ask it

| You are wondering | Run | You get |
| --- | --- | --- |
| **What breaks if I widen this field?** | `lu cobol analyze change-scope OUT-AMT --to "9(9)V99" --root .` | Before any edit: the programs to change and recompile, the records and files that change size, and the jobs and tests to rerun |
| **What does this job touch?** | `lu call-tree FEEJOB` | The programs it runs and calls, and the datasets, files and tables they use |
| **Nobody remembers how this app works.** | `lu docs` and `lu floorplan build .` | A page per program and job, and an interactive map of the checkout |
| **Is this code still used?** | `lu cobol analyze unused .` | Programs nothing calls and copybooks nothing copies |
| **Can I test this without a mainframe?** | `lu mock init PROG.cbl`, then `lu mock run` | Unit tests with calls, files and SQL replaced by test data, run under GnuCOBOL |
| **What actually runs when the whole batch runs?** | `lu mock app init`, then `lu mock app run --record --trace out` | Every job run off the mainframe, and the path it took: each step in order and each statement the COBOL programs executed ([CardDemo walk-through](packages/lucille/docs/mock/whole-app.md)) |
| **My AI agent keeps guessing.** | `lu init` | The agent runs Lucille for the facts instead of reading code by eye |

The [use cases](#use-cases) above show several of these on a real application, with the output.

## Install

Install the latest version of Lucille and run it:

```bash
uv tool install "lucille @ git+https://github.com/Landparty/lucille#subdirectory=packages/lucille"
lu --help
```

## Getting started

Lucille has a command-line interface, a Python API and can assist your favorite AI agent through MCP. Add a `lucille.toml` if your copybooks live elsewhere, or let your AI set it up via included skills.

```bash
lu cobol analyze tests/cobol/samples/lineage/WRITER.cbl
```

See [Getting started](packages/lucille/docs/getting-started.md) for the command line, the Python API, MCP setup and configuring your environment examples.

## Languages

Each page has every command with a short example, a sample input and its real output.

| Language | What you can do | Examples |
| --- | --- | --- |
| COBOL | parse, lint, analyze, check, generate test data | [docs/cobol](packages/lucille/docs/cobol/README.md) |
| JCL | parse, lint, analyze jobs and their run order | [docs/jcl](packages/lucille/docs/jcl/README.md) |
| PL/I | parse, list dependencies | [docs/pl1](packages/lucille/docs/pl1/README.md) |
| Assembler (HLASM) | parse, list dependencies | [docs/asm](packages/lucille/docs/asm/README.md) |
| COBOL unit tests | write and run tests with mocked calls, files and SQL | [docs/mock](packages/lucille/docs/mock/README.md) |
| A whole checkout | `scan` (connections into SQLite), `floorplan` (an interactive map), `entry-points`, `call-tree`, `metrics` (risk, blast radius, size, tests), `docs` (a Markdown page per program and job) | [docs/general](packages/lucille/docs/general/README.md) |
| Utilities | `init`, `config`, `defs`, `ask`, `mcp` | [docs/general](packages/lucille/docs/general/README.md) |

The full index is [packages/lucille/docs/README.md](packages/lucille/docs/README.md).

## Mocks

Lucille's most involved feature: write and run COBOL unit tests with calls, files and SQL replaced by test data. It has its own docs, commands and examples.

- [Write and inspect tests](packages/lucille/docs/mock/author-tests.md)
- [Run, debug and report](packages/lucille/docs/mock/run-and-debug.md)
- [Project setup and housekeeping](packages/lucille/docs/mock/project.md)
- [Jobs and applications](packages/lucille/docs/mock/jobs-and-apps.md)
- [Use case: run a whole application and record what executed](packages/lucille/docs/mock/whole-app.md)

## AI agents

Run this once in a COBOL checkout:

```bash
lu init
```

The agent then uses Lucille on its own:

- `AGENTS.md` and `CLAUDE.md` get a short table of which `lu` command answers which question.
- Claude Code gets hooks in `.claude/settings.json` that run Lucille before a prompt and after an edit.

Examples of what to ask, with what the agent gets back, are in the [use cases](#use-cases).

`lu init --dry-run` shows what it would write, and `--no-hooks` leaves the hooks out. For Copilot, Cursor and Codex, see [Using AI coding agents](packages/lucille/design/cobol/ai-agents.md).

### Benchmark

The same agent on the same questions, without Lucille and after `lu init`, in checkouts of 50, 500 and 5,000 programs:

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/bench/scale-benchmark-dark.svg">
    <img src="assets/bench/scale-benchmark-light.svg" alt="Three bar charts comparing the agent without Lucille and with Lucille at 6 to 50, about 530 and about 5,030 programs. Exact answers: 14 of 17, 15 of 19, 16 of 19 without; 17 of 17, 19 of 19, 18 of 19 with. Cost per question: $0.24, $0.30, $0.25 without; $0.06, $0.05, $0.05 with. Time per question: 72, 83, 72 seconds without; 19, 20, 30 seconds with. Model: Claude Sonnet 5.5, in Claude Code." width="900">
  </picture>
</p>

Setup was one `lu init` per checkout, run before the clock started: about 4 minutes the first time at 5,000 programs, about 5 seconds after that. Without Lucille there is no setup.

[Full results and method](packages/lucille/design/cobol/ai-agents.md#evidence-what-the-benchmarks-show). Parser benchmarks: [COBOL](packages/lucille/tools/cobol/corpus/BENCH.md), [JCL](packages/lucille/tools/jcl/corpus/BENCH.md).

## Plugins

Optional. The plugins add five skills and the MCP server.

- Claude Code: `/plugin marketplace add Landparty/lucille`, then `/plugin install cobol@lucille` or `cobol-testing@lucille`.
- GitHub Copilot: `copilot plugin marketplace add Landparty/lucille`, then `copilot plugin install lucille@lucille`. More in the [Copilot setup](packages/lucille/design/cobol/ai-agents.md#set-up-github-copilot).
- No plugin: `lu mock skills install --project --target claude` copies the skills into the checkout.

### Skills

| Skill | Ask the agent to | For example | Plugin |
| --- | --- | --- | --- |
| [`cobol-analysis`](ai/skills/cobol-analysis/SKILL.md) | explain a program, find what uses a field, see what a change breaks | "What does widening ACCT-ID touch?" | `cobol`, `cobol-testing` |
| [`lucille-floorplan`](ai/skills/lucille-floorplan/SKILL.md) | draw an interactive map of the codebase | "Draw a map of this codebase" | `cobol`, `cobol-testing` |
| [`cobol-test`](ai/skills/cobol-test/SKILL.md) | test a program end to end, or say whether a change is safe | "Test CBACT04C.cbl" | `cobol-testing` |
| [`lucille-mock`](ai/skills/lucille-mock/SKILL.md) | write or fix a `.cut` test file, or explain a failed run | "Why does this test case fail?" | `cobol-testing` |
| [`lucille-mock-setup`](ai/skills/lucille-mock-setup/SKILL.md) | set up a repository for COBOL unit tests | "Set up this repository for COBOL unit tests" | `cobol-testing` |

## Contributing

- [Design notes](packages/lucille/design/): why things work the way they do, audits, plans, changelogs and guides (MCP server, GitHub Action, CI lint, project config).
- [Repository layout and checks](CLAUDE.md): how the code is organised and which checks to run.

Licensed under the GNU AGPL v3.0 or later ([LICENSE](LICENSE)).

## See Lucille!

I probably like her a little too much...

<p align="center">
  <img src="assets/lucille/lucille-1-sitting.jpg" alt="Lucille sitting, a black-and-white curly-coated dog with a white chest and white socks" width="32%">
  <img src="assets/lucille/lucille-2-close-up.jpg" alt="Close-up of Lucille's face, with her white beard and black nose" width="32%">
  <img src="assets/lucille/lucille-3-lying-down.jpg" alt="Lucille lying down and looking at the camera" width="32%">
</p>
