# OKF Bundle Update Log

> **Archive, closed 2026-11-25.** Add no new entries: describe current behaviour
> on the topic page; the commit messages and `packages/lucille/CHANGELOG.md`
> (release-please) record what changed and when. The pre-commit hook no
> longer accepts a log entry in place of a page.

## 2026-11-25 -- swallowed errors are logged

* `floorplan/datasets.py` (`_sample`, `_Layouts.program`, `_Layouts.get`) and `floorplan/health.py` (`cobol_lint`), and the agent's `tools/common.py`, `tools/jcl_programs.py` and `workspace.py` best-effort paths log the swallowed error at debug with the traceback; behaviour is unchanged (the floorplan still names unreadable layouts in its caveats). Gated by `tools/silent_except_ratchet.py`.

## 2026-11-25 -- floorplan find checks its kind (#392)

* `floorplan/query.py`: `KINDS` and `GraphQuery.find_kind`: `find`'s kind is `module`, `file`, `endpoint`, `symbol`, or the item types `find` answers with, `function` (= symbol) and `external` (only parts outside the codebase), in any case; blank is none; anything else is a `QueryError`, never an empty answer. Only `find` reads it. `cli.py`: `lucille floorplan query --kind` takes the same (lower-cased). The Ask bar's lookup hint lists every kind. [index.md](index.md) row `query.py`. Tests: `test_floorplan_phase4.py` (+2).

## 2026-11-25 -- floorplan an analyst can follow

* `floorplan/purpose.py` and `areas.py` (new): header comments name members, and the online programs are grouped into business areas that open the map. `graph.py`: store cards per dataset/table/IMS database/CICS file, CSD file definitions joined to their datasets, DFHCSDUP defines as config, jobs by JCL member, flow `data`, `more_flows`, a tour and summary in an analyst's words. `screens.py`, `online.py`, `flows.py`, `batch.py`, `health.py` (IBM-supplied copybooks), `datasets.py` (online readers and writers through CICS files), `page.py` (web words, glossary, search over headings and record fields, Ask progress), `ui/30-screens.js` (Screens and Jobs menus) and `ui/80-ask.js` (starter questions, kept answers). [index.md](index.md) "floorplan" section. Tests: `tests/workspace/floorplan/test_floorplan_analyst.py`.
* Review fixes: the code start is found under COBOL sequence numbers (`purpose.py`); store boxes are capped at 40 cards (`graph._store_groups`); store ids kept in one set (`_Builder.taken`); a CSD member's `DEFINE FILE` links no job (`dataset_links`); the step note counts the program taken (`online._onward`); the starter question asks who uses the busiest dataset.

## 2026-11-25 -- floorplan Ask bar guardrails

* New `floorplan/scan_facts.py` and `floorplan/answers.py`: the Ask bar puts the scan facts of the names a question spells in the agent's instructions, offers `lucille floorplan query <map> facts NAME...`, fixes or drops ids the map does not have, checks the answer's `facts` against the scan, saves answers (`serve --no-cache`, `--db`), and caps Claude Code at 30 turns. Review fixes: saved answers drop `session` and must have cards or steps, `fresh: true` re-asks, scans missing columns are refused, names are read once per scan, utility names only count typed in capitals. [index.md](index.md) rows `query.py`, `scan_facts.py`, `answers.py`, `serve.py`, `agents.py`.

## 2026-11-25 -- floorplan flows fast on big repositories

* `page.py`: `VIEWER_TEXT` / `viewer_template()`; a flow plays on a board of its own steps. `nesting.py` (new): boxes over 40 cards are split into nested boxes, called from `graph._assign`. [index.md](index.md) "floorplan" section. Tests: `tests/workspace/floorplan/test_floorplan_nesting.py`.

## 2026-11-25 -- floorplan flows an analyst can trust

* `floorplan/flows.py`, `batch.py`, `schedules.py`, `online.py` (new) replace the batch chains and entry-point walks of `graph.py`: journeys through the screens (sign-on, menu, screen, back; fallbacks under `IF EIBCALEN = 0` never walked), CA-7 / Control-M chains, every job step with what it does to which dataset (writes in place, GDG generations read back, IDCAMS and CEMT input, the delete idiom), jobs joined by datasets only where no schedule says more. `graph.py` draws a job-to-job dataset link only for those handoffs; `screens.mapsets` is public. [index.md](index.md) "floorplan" section.
* Review fixes: DISP defaults (omitted status is NEW; OLD/SHR,DELETE is a read plus a delete, the delete idiom under IEFBR14), DDs of a step whose PROC is missing kept, DDs ordered by step position, CA-7 jobs named by their JCL member, XCTL conditions closed at a period, IDCAMS continuations read.

## 2026-11-25 -- floorplan on AWS CardDemo

* `graph.py`: transactions a job's in-stream DFHCSDUP input defines are routes and screens too (`ScanLink.source_kind`); entry-point flows take turns by kind so batch jobs keep places; the summary says "CICS CSD members". `datasets.py`: a dataset shows a copybook's layout first, then the fullest. `cli.py`: the build line counts Health as the badge does ("N to look at", minor apart). [index.md](index.md) "floorplan" section.

## 2026-11-25 -- floorplan Ask bar on GitHub Copilot

* `floorplan/agents.py` (new): the Ask bar's engines, Claude Code (moved from `serve.py`) and GitHub Copilot (`lucille floorplan serve --engine copilot`, `--copilot PATH`; `auto` falls back to Copilot when Claude Code is missing), with the same read-only limits; `ui/60-copilot.js` names Copilot on the page. [index.md](index.md) "floorplan" section.

## 2026-11-25 -- floorplan page licenses (#338)

* `page.py`: every map page carries the viewer's MIT notice and elkjs' and the fonts' licenses; `packaging/data_files.py` ships license files whatever their suffix. [index.md](index.md) "floorplan" section.

## 2026-11-24 -- lucille floorplan (Datasets view)

* `floorplan/datasets.py` and `floorplan/ui/70-datasets.js`: each dataset's copybook, record layout (one view per REDEFINES) and mock records; `/api/mockdata` in `serve.py`; lucille' own `ui/` extensions in `page.py`; exports leave `datasets` out unless asked. [index.md](index.md) "floorplan" section.

## 2026-11-24 -- defs JCL blanking shared

* `cli/defs.py` blanks a member's JCL records with `lucille.core.lines.blank_jcl_records` (the copy `ims_acb` used too), not its own `_without_jcl`.

## 2026-11-24 -- defs --link and ACBGEN

* `cli/defs.py`: `file` takes several paths, but only with the new `--link`, which reads each as an IMS member (DBD, PSB, ACBGEN; without `--kind` each file is read by all three parsers after its JCL records are blanked, keeping each that finds something, so mixed members and gen jobs work) and prints `lucille.defs.link_ims`'s cross-check with per-file parser warnings; `--strict` then exits 1 on any warning or finding. `--kind acb` is new. Tests: `tests/workspace/cli/test_defs_cli.py`. See [../defs/index.md](../defs/index.md#ims-cross-check-link_ims).

## 2026-11-24 -- lucille floorplan (flows from entry points)

* `scan_data.EntryPoint` / `FlowNode` read from a schema 3 scan, and `graph.py` flows per batch job and transaction down their call trees (job flows from steps stay for schema 2). [index.md](index.md) "floorplan" section.

## 2026-11-24 -- lucille floorplan (review fixes)

* Glob character classes, reserved node ids, unique generated node and flow ids, `sym:` steps in custom flows, BOM-tolerant JSON, and in `serve.py` per-tab cancel, drained stderr, 413/400 bodies and a checked `--stop`. [index.md](index.md) "floorplan" section.

## 2026-11-24 -- lucille floorplan (phase 4: query, serve, kept files)

* `floorplan/query.py` (`lucille floorplan query`, the MCP `floorplan_map` tool), `floorplan/serve.py` (`lucille floorplan serve`: the Ask bar on the Claude Code CLI), `floorplan/saved.py` (custom flows, dismissals, recent work, changes since the last build, stale descriptions), `ScanFile.sha256`, `page.UI_SKIP` and `render_page(graph, server)`. [index.md](index.md) "floorplan" section.

## 2026-11-24 -- lucille floorplan (phase 3: chains, screens, health)

* `floorplan/health.py` (Health panel, `--lint`), `floorplan/screens.py` (Screens menu), batch chain flows in `graph.py`, `scan_data.ScanFile.error`, `page.UI_TEXT`. [index.md](index.md) "floorplan" section.

## 2026-11-24 -- lucille floorplan (phase 2: naming)

* `floorplan/architecture.py` and `floorplan/describe.py`: architecture.json, descriptions files and `lucille floorplan describe`; the `lucille-floorplan` skill. [index.md](index.md) "floorplan" section.

## 2026-11-24 -- lucille floorplan (phase 1)

* New `src/lucille/workspace/floorplan/`: `lucille floorplan build` maps a checkout from a `lucille scan` database into floorplan's vendored viewer. [index.md](index.md) has a "floorplan" section; `lucille.workspace.api.floorplan_main` is the entry point the `lucille` controller calls; `lucille.scan.api` now exports `ProgressLine`.

## 2026-11-24 -- issue-numbered agent tests folded into feature files (T3)

* The 20 issue-numbered, round, `*_fixes` and dated files in `tests/workspace/` are gone: `agent/test_issue_*.py`, `agent/test_issues_790_796.py`, `agent/test_mcp_round5..12.py`, `agent/test_mcp_benchmark_fixes.py`, `agent/test_mcp_heldout_fixes.py`, and all of `regression/` (the package is removed). Each test moved into the agent file for what it exercises: `test_mcp_facts.py` (caches, file limits, warm-up, state layout), `test_mcp_jcl_tools.py` (sort control, JOINKEYS / SUM, link decks, job flow, IDCAMS, JCLLIB), `test_mcp_slice.py`, `test_mcp_navigation.py`, `test_mcp_languages.py`, and `test_mcp_tools.py` for the rest. Tests from the issue-numbered files carry `_issue_<n>` in their name; tests from the round, benchmark, held-out and review files keep their names. Same test count.

## 2026-11-24 -- the agent moves (R11, slice 3)

* `src/lucille/cobol/agent/` moved whole to `src/lucille/workspace/agent/` (`lucille.workspace.agent`, public beside `lucille.workspace` and `lucille.workspace.api`); it reaches cobol only through `lucille.cobol.api`, `lucille.cobol.ast` and `lucille.cobol`. Its page stays `.okf/cobol/mcp.md` (checked by `tools/okf_check.py`), which this bundle's map points at for `agent/`. Tests moved to `tests/workspace/agent/` and `tests/workspace/regression/`. [index.md](index.md) names the facade.
* Review follow-up: `tests/workspace/regression/test_review_2026_11_11_mcp.py`'s help test asserts the exit code `lucille.cobol.api.main` returns; `tests/workspace/cli/test_question_commands.py` names `tests/workspace/agent` as where the tools are pinned.

## 2026-11-24 -- the workspace layer (R11, slice 2)

* New bundle. [index.md](index.md): `lucille.workspace` and the commands that moved from `lucille.cobol`'s `cli/commands/` (`questions.py`, `agent.py` -> `cli/ask.py`, `definitions.py` -> `cli/defs.py` without its `--ddl`/`--psb` loaders, `jcl.py` -> `cli/jcl_programs.py`); the "ask and init" and "Question subcommands" sections moved here from `.okf/cobol/cli.md`.
