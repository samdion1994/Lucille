---
name: lucille-floorplan
description: Draw an interactive map (a floorplan) of a mainframe checkout with lucille, with every part, program, copybook, job and CICS transaction given a plain name and a one-line description. Use when someone wants to see, map, diagram or get an overview of a COBOL/JCL/PL/I/assembler codebase, onboard onto one, or update that map after changes.
---

<!--
Maintainer note: this file is the one source of the `lucille-floorplan`
skill. lucille ships it in the `cobol` and `cobol-testing` plugins and
through `lu mock skills install`, so keep it free of anything true only
inside this repo. tests/workspace/floorplan/test_floorplan_skill.py checks
the commands and flags it names against the real `lu` CLI.
-->

# Mapping a checkout with lu floorplan

`lu floorplan` turns a checkout into `.lucille/floorplan/index.html`, a zoomable
map you open in a browser. lucille does the parsing: it scans every program,
copybook, job, PROC and definition member, and draws the calls, COPY
includes, job steps, DB2 tables, IMS segments and datasets between them.
Your job is the part only a reader can do: deciding what the parts of the
system *are* and naming them so someone new understands them.

You write two kinds of file in `.lucille/floorplan/` (the folder ignores itself in
git, so nothing is committed):

- `architecture.json`: the parts, their files, flows and a tour.
- `descriptions/<part>.json`: a name and one sentence for every member and
  transaction.

## First map

1. **Build the plain map.** From the checkout root:
   `lu floorplan build .`
   It scans (incrementally on later runs) and writes the map with parts
   grouped by kind (batch jobs, online, programs, copybooks, definitions)
   and generated names. Read its summary: parts, files, links,
   transactions, flows (each batch job and transaction down its call tree,
   and batch chains of jobs handing datasets on), how much is described, health issues and screens (CICS transactions
   and BMS mapsets, each with the programs and data behind it).
   The map opens in Analyst mode; `--mode developer` or `--mode architect`
   opens it on the code view or the architecture diagram instead (viewers can
   switch at the top of the page; the diagram's Cards view is the
   big-picture board, and the diagram exports as SVG or PNG). Analyst lists each program's business
   rules and Developer its complexity, from the scan's `business_rules`
   and `program_metrics` tables.

2. **Explore just enough.** Read READMEs and skim a few members per area
   (job comments, program headers, IDENTIFICATION DIVISION, CSD groups)
   until you can say in one sentence what each business area does. Mainframe
   shops often encode the application in the first letters of member names
   (AR*, GL*, PAY*); the default map already splits big folders by
   two-letter prefix, which is a good hint.

3. **Write `.lucille/floorplan/architecture.json`.** Aim for 3 to 9 top-level parts
   named after what the business sees ("Billing", "Nightly settlement"),
   each with 3 to 12 children where it helps, globs covering over 90% of
   the members, 1 to 3 flows and a tour of 3 to 8 stops:

   ```json
   {
     "project": {"name": "Card billing", "summary": "Nightly batch that rates card transactions and the CICS screens staff use to fix them."},
     "audience": "everyone",
     "nodes": [
       {"id": "rating", "label": "Rating", "kind": "worker", "summary": "Prices each day's card transactions.", "paths": ["jcl/RT*", "cobol/RT*"]},
       {"id": "rating.rules", "parent": "rating", "label": "Fee rules", "kind": "feature", "paths": ["cobol/RTFEE*"]},
       {"id": "screens", "label": "Correction screens", "kind": "ui", "paths": ["csd", "bms", "cobol/CX*"]},
       {"id": "layouts", "label": "Record layouts", "kind": "library", "paths": ["copy"]}
     ],
     "edges": [{"from": "screens", "to": "rating", "kind": "data", "label": "corrections file"}],
     "flows": [{"id": "nightly", "title": "Nightly rating", "steps": [
       {"node": "jcl/RTDAILY.jcl", "note": "The scheduler starts the nightly job"},
       {"node": "cobol/RTFEE01.cbl", "note": "Works out the fee for each transaction"}
     ]}],
     "tour": [{"node": "rating", "title": "Where the money is worked out", "note": "Every night this part prices the day's transactions."}]
   }
   ```

   - `kind` is one of `ui`, `service`, `worker`, `library`, `feature`,
     `data`, `config`, `test`, `script`, `infra`, `external`.
   - `paths` are globs from the checkout root: `**`, `*`, `?`, `{a,b}`; a
     pattern with no wildcard also matches a whole folder. `exclude` carves
     files back out, for the node and all its children.
   - Each member goes to the deepest node that matches it. Members no node
     claims land on an "Unassigned" part; the build warns about them.
   - A flow step, tour stop or edge end is a node id, a member path, or a
     transaction as `TRAN <id>`. The outside parts lucille adds (`ext.db2`,
     `ext.ims`, `ext.datasets`, `ext.cics`, `ext.system`, `ext.missing`) can
     be named too.
   - `edges` are only for what the scan cannot see (a scheduler dependency,
     a file sent to another system). Calls, includes, job steps and
     datasets are already drawn.
   - Leave `audience` as `everyone` (plain words for owners and new staff)
     unless asked for a map for developers.

4. **Build and fix.** `lu floorplan build .` reports each problem by
   field and stops; fix and rebuild until it is clean and the unassigned
   count is small.

5. **Describe every member.** `lu floorplan describe .` writes a
   worksheet per part in `.lucille/floorplan/.cache/worksheets/` (each member's
   kind, size, header comments, what it calls, copies, runs and reads, and
   who calls or runs it) and empty entries in
   `.lucille/floorplan/descriptions/<part>.json`. Fill each `"name"` (2 to 5 words)
   and `"d"` (one sentence on what it does today, from the worksheet; say
   so plainly when it is a stub or test program). Keep the keys as they
   are. With many members, split the worksheets across helpers if you have
   them, each editing only its own files. Run `describe` again: it lists
   only what is still missing.

6. **Build again and show it.** `lu floorplan build .` reports
   `descriptions: files X/Y, transactions X/Y`; get both to 100%. Then
   give the person the path to `.lucille/floorplan/index.html` with the shape of
   the system in 3 to 5 lines.

## Updating the map

After code changes, run `lu floorplan describe .`: it rescans and lists
new or undescribed members, and once, with their current description, the
described members whose source changed since (fix an entry only if it is no
longer right). Fill those in, adjust `architecture.json` globs if new
folders landed in Unassigned, and `lu floorplan build .`. The build
reports how many described members changed, and the map's Recent work shows
the members new or changed since the previous build.

When you changed the code yourself, write `.lucille/floorplan/recent-work.json` so
the map highlights what you did against what was asked:

```json
{"updatedAt": "2026-11-24T10:00:00Z", "tasks": [{
  "title": "Add the late fee", "request": "what the person asked",
  "summary": "One plain paragraph on what changed.",
  "items": [{"ref": "cbl/RTFEE.cbl", "change": "new", "note": "Works out the fee"},
            {"ref": "TRAN RT01", "change": "changed", "note": "Now shows the fee"}]}]}
```

A ref is a member path, a part id or `TRAN <id>`; an empty `tasks` list
clears the highlights.

## Asking questions on the map

`lu floorplan serve .` serves the built map on 127.0.0.1 (port 4378 or
the next free one) and opens it. Served, the map includes an Ask
bar that answers questions and draws requested flows through the Claude Code
CLI or the GitHub Copilot CLI on the person's own account, read-only (`--engine copilot` picks Copilot;
by default Claude Code answers when installed, else Copilot); flows saved there and Health issues marked "not a
problem" go into `.lucille/floorplan/custom-flows.json` and
`.lucille/floorplan/health-dismissed.json`, which the next build keeps. Open tabs
reload when the map is built again. Start it in the background (it runs
until stopped), give the person the URL it prints, and stop it with
`lu floorplan serve . --stop`. Answers lean on the scan: the names a
question spells are looked up in it first, each answer ends with how many of
its facts the scan confirms, and the same question on the same map gets its
saved answer (`--no-cache` asks again).

An integrated read-only code viewer (syntax highlighting, EBCDIC decoding,
symbol outlines, clickable cross-references, whole-file and workspace-wide
search, dual-pane split and contract views pairing caller↔callee, JCL
DD↔ASSIGN, writer↔reader, and COPY↔copybook anchors, a compact
ego/neighborhood strip with clickable navigation trail, bidirectional
diagram↔code sync, interactive execution sequence diagrams, inline
`COPY`/`INCLUDE` peek, COBOL data-item hover definitions (`PIC`, `88`-level
values, `REDEFINES`, and copybook origin), intra-program paragraph call trees,
field-level data-flow tracing, COBOL and JCL dynamic/runtime indirection
callouts, COBOL paragraph caller and complexity lenses, bidirectional JCL `DD`
↔ COBOL `ASSIGN TO` jumps, git diff gutter and inline removed lines, shareable
deep links, Ask and Mock workflow bridges, and live reload on edits) is
**opt-in** (off by default). Enable it by setting `[floorplan]`
`code_viewer = true` in `lucille.toml`, setting
`LUCILLE_FLOORPLAN_CODE_VIEWER=1`, or passing `--code-viewer` to
`lu floorplan build` / `lu floorplan serve` (pass `--no-code-viewer` to
override it off).

To answer a question about the codebase from the map yourself:
`lu floorplan query .lucille/floorplan overview`, `... find "<words>"`,
`... show <id>`, `... path <from> <to>`, `... impact <id>`, `... crud <id>`,
and `... lineage <store>` print JSON with ids (`n:<part>`,
`f:<path>`, `r:<n>`, or a bare path, part id or `TRAN <id>`).
`lu floorplan query .lucille/floorplan facts <NAME>...` prints what the scan
database says about a program, job, transaction, file, dataset or table: who
writes, reads, uses, calls, copies or runs it, and what it does, each with
member and line. Base lists of programs or jobs on it rather than on a grep.

## Datasets and mock data

The map's **Datasets** menu lists every dataset the programs and jobs read
or write. Picking one shows the copybook that lays out its records (or the
FD written in the program), the record's byte map with one tab per
REDEFINES, and mock data. On the served map, Generate writes records from
that layout (a table, an EBCDIC hex dump or the record file), through the
REDEFINES view picked above. The file copy shows the matching
`lu cobol generate data <program> --record <01> [--view <redefines>]`
command instead.

## Unit tests with mocks

On the served map, in Developer mode, a COBOL program's details have a
**Unit test with mocks** section. "Show its dependencies" lists every CALL, file, SQL,
CICS, DL/I, console ACCEPT and Report Writer statement the program uses,
each with a Mock / Real switch: a called program whose source is in the
checkout and a sequential file can be kept real; the rest stay mocked, with
the reason shown. Pick which to keep real, choose the scenarios and press
"Generate the .cut suite": it writes the suite to `tests/<folder>/<program>.cut`,
mirroring the program's folder under the source root (beside the program
only when a `<program>.cut` is already there or the program is outside the
source root), and the data files for real files to `data/<PROG>/` next to
the `.cut`, then shows the command it ran and the lint command to check it.
The file copy shows the commands instead. From a terminal,
`lu mock dependencies <program>` prints the same list and ends with the
matching `lu mock generate <program> --real <called>.cbl --real-file <FILE>`
command (with the copybook flags you gave); drop the ones to mock.

## Flags

- `--out DIR`: the map folder (default `.lucille/floorplan/` in the checkout).
- `--db FILE`: use an existing `lu scan` database instead of scanning.
- `--no-progress`: no progress line on stderr.
- `--code-viewer` / `--no-code-viewer` (build and serve): enable or disable
  the opt-in integrated read-only code viewer, workspace search, and sequence
  view (default: off; or `[floorplan] code_viewer = true` in `lucille.toml`,
  or `LUCILLE_FLOORPLAN_CODE_VIEWER=1`).
- `--mode analyst|developer|architect` (build only): which view the map opens in.
- `--lint` (build only): for an older scan database without stored lint findings,
  run lu cobol lint on every COBOL program and list its errors and warnings in
  the map's Health panel (newer scans include them automatically).
- `--port N`, `--engine auto|claude|copilot`, `--model MODEL`, `--no-cache`,
  `--auto-refresh`, `--no-open`, `--stop` (serve only): server port, Ask-bar
  engine/model/cache, automatic rebuild on file edits, browser open, and stop.

## Related skills

- `cobol-analysis` -- exact answers about one program, field or dataset.
- `cobol-test` -- test a program end to end, with a report.
- `lucille-mock` -- write and run `.cut` test files.
- `lucille-mock-setup` -- set a repository up for COBOL unit tests.
