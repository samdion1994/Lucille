# `lucille.workspace`: the cross-language layer (refactor R11)

Status: plan, 2026-11-24. Measured on main `3639e2e` (after R1, R2, R3, R12).
Revised with slice 2 (see "Revisions" at the end).

## Why

`lucille.cobol` is the COBOL package, but it also holds the work that spans a
whole checkout and several languages: the agent tools behind `lucille mcp` and
the question commands (they read JCL, PL/I, HLASM and the definitions as well
as COBOL), and the shared verbs `ask`, `init`, `defs` and `config` that the
controller hands to the cobol CLI because nothing else could run them. Each
new cross-language feature lands in `lucille.cobol` for the same reason. R11
gives that work its own layer, so `lucille.cobol` keeps to COBOL and the list
of its imports of `jcl`, `defs`, `pl1` and `asm` is short and explained.

## The layer

New subpackage `lucille.workspace`: questions about a checkout, across
languages, and the shared verbs.

```
cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core
```

* **Below `mcp`:** the MCP server serves the agent tools.
* **Beside `mock`, not under it:** nothing in `lucille.mock` uses what moves.
  `mock.jobstream` reads JCL through `lucille.cobol.api.parse_jcl`, the COBOL
  view of a deck, which stays in cobol (below). Making the two independent is
  the stricter contract; it can be relaxed to `mock > workspace` the day mock
  needs a workspace feature.
* **Above `scan`:** nothing moving imports `lucille.scan` today, but a checkout
  question is the natural reader of the scan database, so the layer leaves
  room for it. `scan` keeps reading only cobol and the languages.

`.importlinter` gets the new layer and a `workspace-public` contract
(`lucille.workspace.*` private to `lucille.workspace`; reachable through
`lucille.workspace`, `lucille.workspace.api` and `lucille.workspace.agent`), with no
ignores and no baseline lines.

Public surface:

* `lucille.workspace.api`: `cobol_commands()` (the slot builders) and
  `QUESTION_COMMANDS`.
* `lucille.workspace.agent`: today's `lucille.cobol.agent` facade, unchanged
  (`CobolTools`, `Workspace`, `FactsStore`, `ToolError`, `select_tools`, ...).
  The class keeps its name `CobolTools`: it is in the MCP surface and the
  docs, and a rename is not part of R11.

## What moves

| Today | Moves to | Note |
|---|---|---|
| `cobol/agent/` (whole package, 31 modules) | `workspace/agent/` | Cross-language at its core: `languages.py` (PL/I, HLASM), `tools/jcl_*.py`, `sort_layout.py` (DFSORT), `link_decks.py`, and `codebase_index` / `brief` / `impact` / `overview`, which compose COBOL with the others. Splitting the package would need a plug-in seam in cobol for every composite tool; moving it whole needs none. |
| `cobol/cli/commands/questions.py` | `workspace/cli/` | `lucille cobol analyze slice`, `brief`, `callers-of`, `where-from`, `find-statements`, `change-scope`, `dataset-users`, `jobs-running` run agent tools. |
| `cobol/cli/commands/agent.py` | `workspace/cli/` | `lucille ask`, `lucille init`. |
| `cobol/cli/commands/definitions.py` | `workspace/cli/` | `lucille defs` (defs only). |
| `cobol/cli/commands/jcl.py` | `workspace/cli/` | `lucille jcl analyze programs` (`JCL_PROGRAMS` in `cli/__init__.py`). |

The moved commands keep running inside cobol's command line, which owns
`lucille.toml`, the shared flags and the output formats: cobol's parser holds a
slot for each, and `lucille.workspace.api.cobol_commands()` fills them. The
controller (`lucille.cli`) passes that to `lucille.cobol.api.main(...,
commands=...)` and `command_help`. Every command path, its options, its output
and its exit codes stay as they are: `tests/cli/golden_commands.tsv`,
`tests/cli/test_e2e_commands.py` and the `tools/mcp_surface.py` golden do not
change.

## What stays in cobol, and why

These are COBOL features that need another language's input; R11 lists them
instead of moving them.

| Module | Imports | Why it stays |
|---|---|---|
| `cobol/jcl/` (adapter, 1.4k lines after R1/R2) | `lucille.jcl.api` | The COBOL view of a deck: which COBOL program a step runs and how its DDs bind to the program's `SELECT`s. COBOL commands use it (`analyze unused --jcl`, `check edits` on the jobs an edit reaches) and so does `mock.jobstream` through `lucille.cobol.api.parse_jcl`. |
| `cobol/analysis/lineage_jcl.py` | `lucille.jcl.api` | DD bindings across job steps for `analyze lineage/field-impact --jcl`. |
| `cobol/analysis/reference_check.py` | `lucille.jcl.api.get_profile`, `cobol/jcl` | `check edits`: the JCL references an edit broke (missing PROCs, programs, DDs). |
| `cobol/analysis/unused_code.py` | `cobol/jcl` | Steps that run a program count as callers. |
| `cobol/analysis/dclgen_check.py` | `lucille.defs.api` | DCLGEN copybooks against the DB2 DDL. |
| `cobol/analysis/ims_psb_check.py` | `lucille.defs.api` | DL/I calls against the PSB. |

`tests/cobol/contracts/test_cross_language_imports.py` pins this list
(plus `cli/commands/definition_members.py`, the `--ddl` / `--psb` loaders
slice 2 kept in cobol): a new
`lucille.jcl` / `lucille.defs` / `lucille.pl1` / `lucille.asm` import in `lucille.cobol`
outside these modules fails.

## What the move needs from `lucille.cobol.api`

The agent reaches cobol internals by relative imports today. From
`lucille.workspace` it may use only `lucille.cobol`, `lucille.cobol.api` and
`lucille.cobol.ast`. The agent uses about 60 names that are not exported there
(measured): the codebase graph (`CodebaseGraphBuilder`, `CallEdge`,
`CopybookImpactAnalyzer`, `program_graph_ids`, the `CALL_KIND_*`
constants), field lineage (`FieldFlowAnalyzer`, `LineageGraph`,
`reach_across_jobs`), lint helpers (`SEVERITIES`, `filter_by_severity`, ...),
the JCL adapter types (`JclParser`, `JclJob`, `JobStep`, `DDStatement`,
`library_members`), `bindings_from_jobs` / `load_jobs`, `ProjectConfig`,
record decoding, copybook wrapping and the portfolio scan types. They join
`lucille.cobol.api`'s lazy table. The six private ones the agent reaches
(`_normalize_member`, `_normalize_program_name`, `_MEMBER_SUFFIXES`,
`_contained_node_ids`, `_stamp_body_origins`, `_looks_fixed_format`, plus
lineage_jcl's `_repro_commands` and its two regexes) get public names in
their own module first; the private name stays as an alias inside cobol
until nothing uses it.

## Deprecated aliases

`lucille.cobol.agent` is named public in `CLAUDE.md`; its internals are tier 3
(`design/cobol/public-api.md`). Neither repository outside lucille imports it
(Landparty/backend checked). For one release:

* `lucille.cobol.agent` stays as a module whose `__getattr__` resolves each name
  of the old facade from `lucille.workspace.agent`, with a
  `DeprecationWarning`. It cannot import `lucille.workspace` statically (cobol
  sits below workspace), so it uses `importlib.import_module`, listed in
  `DYNAMIC_IMPORT_ALLOWED` in `tests/test_public_imports.py`. Its submodules
  (`lucille.cobol.agent.tools`, ...) are not kept: they were tier 3.
* `lucille.cobol.api.main` and `python -m lucille.cobol` called without
  `commands` load `lucille.workspace.api.cobol_commands` by name, so the moved
  verbs keep working there. This is not deprecated: the agent tools and
  `lucille ask` run `python -m lucille.cobol` children with cobol's own command
  names.

R17-style retirement removes both in the next major.

## Slices

Each is a PR, green on its own, with goldens unchanged.

1. **This note.**
2. **The layer and the commands.** Create `lucille.workspace` (`__init__`,
   `api`, `cli/`), the layers and `workspace-public` contracts, cobol's
   command slots. Move `defs`, `jcl analyze programs`, the question
   commands, `ask` and `init`. The CLI helpers they share with the cobol
   commands come from `lucille.cobol.api`.
3. **The cobol.api names.** Export what the agent needs; give the private
   ones public names. No move yet, so the diff is reviewable on its own.
4. **The agent.** `git mv cobol/agent workspace/agent`; relative imports of
   cobol become `lucille.cobol.api` / `lucille.cobol.ast`; `lucille.mcp`,
   `tools/mcp_surface.py`, `tools/okf_check.py`, the OKF maps and the agent
   tests (`tests/cobol/unit/mcp_server`, `tests/cobol/regression`, ...) move
   to `tests/workspace/`; the deprecated `lucille.cobol.agent` alias.
5. **The pin.** The test of remaining cobol cross-language imports (below).

The `.okf` bundle gets `.okf/workspace/` (moved from `.okf/cobol/mcp.md`
and the questions part of `.okf/cobol/cli.md`), and `CLAUDE.md`'s table and
layer line gain the row.

## Acceptance (from the brief)

* CLI golden and `tests/cli/test_e2e_commands.py` unchanged.
* `tools/mcp_surface.py` golden unchanged.
* `lint-imports` passes with the new layer and `workspace-public`, no ignores.
* `lucille.cobol` imports `lucille.jcl` / `lucille.defs` / `lucille.pl1` /
  `lucille.asm` only in the modules listed under "What stays", pinned by a test.

## Revisions

Slice 2 (the first code PR) changed three things against the plan above:

* **`config` stays in cobol.** `lucille config` shows the `[cobol.*]`
  sections of `lucille.toml` through cobol's `ProjectConfig`: a COBOL
  command, not a cross-language one.
* **Slots, not a second command line.** Every moved command depends on cobol's
  CLI machinery (`lucille.toml` merge, `--config`, `--format`, the generic
  text renderer). Rebuilding it in workspace would duplicate 3k lines;
  instead cobol's parser takes the builders from its caller
  (`COMMAND_SLOTS`), and cobol keeps the command names in its own tables so
  help and outputs do not move.
* **No deprecation warning** on the by-name load (see "Deprecated aliases").
  The load is the one string import from cobol up to workspace; once the
  agent lives in workspace, its children and `lucille ask`'s can run a
  workspace entry point that passes the commands, and the load can go.
* The question commands, `ask` and `init` moved in slice 2 already; `ask`
  and `init` use only the agent facade.

Slice 3 (the agent move) did slices 3 and 4 of the plan in one PR: the
names were exported in the same change as the move, because the rewritten
imports are what show which names the agent needs. Two more changes:

* **The agent's OKF page stays `.okf/cobol/mcp.md`.** `tools/okf_check.py`
  verifies the claims of `.okf/cobol/`, and that page carries the most of
  them; the workspace staleness map points `agent/` at it.
* **Two generic names were renamed on the way into `lucille.cobol.api`:**
  `field_lineage.ITEM` is `FIELD_FLOW_ITEM` and `lint.SEVERITIES` is
  `LINT_SEVERITIES`.

The pin (plan slice 5) followed in its own PR. What R11 leaves: the
by-name load of the workspace commands in `lucille.cobol.cli.parse` (until
`lucille ask` and the agent's `python -m lucille.cobol` children run a workspace
entry point) and the deprecated `lucille.cobol.agent` alias (next major).
