---
type: Module
title: CLI
description: argparse entry point (setup, init, generate, fixtures, run, debug, lint, mutate, collect, dependencies, suites, affected, explain, dashboard, doctor, export, skills, report, journal, clean, runner, job, app, datasets, screens) that orchestrates the splicer, GnuCOBOL runtime, and report formatters.
tags: [cli, entrypoint]
timestamp: 2026-12-05T18:00:00Z
---

# Overview

`src/lucille/mock/cli/main.py` is the single argparse-based entry point (`prog="lu mock"`,
`--version` from `lucille.mock.__version__`). It registers 24 subcommands —
`setup`, `init`, `generate`, `fixtures`, `run`, `debug`, `lint`, `mutate`, `collect`, `dependencies`, `suites`, `affected`, `explain`, `dashboard`, `doctor`, `export`, `skills`, `report`, `journal`, `clean`, `runner`, `job`, `app`, `datasets`, `screens` (`cli/parser.py`) — each wired via `set_defaults(func=...)` and
dispatched from `main()`. All heavy imports (`lucille.cobol`, `lucille.mock.analysis`,
`lucille.mock.splicer`, `lucille.mock.runtime`, `lucille.mock.dsl`, `lucille.mock.report`,
`lucille.mock.debug`, `lucille.mock.web`) are
deferred into each `_cmd_*` function body rather than imported at module top —
so `lu mock --version` / `--help` stay fast and don't require Docker or a
parser install to resolve.

```
lu mock setup     -> runtime.docker_toolchain only (build image, start container)
lu mock init      -> _cmd_generate(--with-data) then _cmd_run(--record-expectations), reentrant  (records iff the Docker daemon is up; run builds a missing toolchain image -- vscode#103)
lu mock generate  -> parse -> analysis.mock_surface -> dsl.generator  (no Docker)
lu mock fixtures  -> parse -> lucille.cobol.ProgramFixtureGenerator -> JSON on stdout  (no Docker, no lu mock analysis at all)
lu mock run       -> engine.checks (static) -> splicer -> runtime -> report
lu mock debug     -> engine.checks (static) -> splicer -> runtime (debug=True) -> debug.adapter (DAP over stdio)
lu mock mutate    -> mutation.operators (no Docker with --list) -> mutation.runner (per-mutant: engine.checks -> splicer -> runtime) -> mutation.report
lu mock lint      -> engine.checks only  (no Docker, structural guarantee)
lu mock suites --cases -> dsl.parser only  (no Docker, no .cbl needed; every suite's cases)
lu mock collect   -> dsl.parser only  (hidden from help, still runs; a separate command, not a spelling of suites --cases: one suite by --cut, its own JSON, and --boundaries also parses program via analysis.mock_surface)
lu mock dependencies -> parse -> analysis.mock_surface -> analysis.dependencies  (no Docker; the served floorplan map runs it)
lu mock explain   -> analysis.refusal.REFUSAL_EXPLANATIONS only  (no Docker, no parsing at all)
lu mock dashboard -> web.server (loopback HTTP) -> runtime.status.probe()  (read-only Docker)
lu mock setup --check    -> cli.doctor -> runtime.status.probe() + cobol-parser/config/ai_mode checks  (no Docker mutation, no HTTP)
lu cobol analyze   -> sys.argv monkeypatch -> lucille.cobol.cli.parse.main() (no Docker, pure pass-through)
lu mock export    -> engine.checks (static) -> splicer -> engine.mainframe_export (no Docker)
lu mock skills    -> skills_cmd (install: no Docker, no parsing -- a copytree)
                       project.ai_mode (mode: reads/writes the config file's ai_mode key, replaced whole via lucille.core.atomic_write)
lu mock report    -> report.test_report.build_report (parse + lucille.cobol analyzers + engine.checks; --execute runs engine.run_suite and --mutate mutation.runner.run_mutation in process, into a scratch folder made only then and removed when the report is built) -> report.html_report
lu mock journal   -> report.journal.append_entry only  (no Docker, no parsing)
lu mock clean     -> report.artifacts (removes .lucille/ reports and saved results: in a .lucille/ only
                     files ending in a report.artifacts.KINDS suffix, and not its folders, so the
                     checkout root's scan database, floorplan, docs and test data stay)
lu mcp       -> lucille.mcp.mock (MCP SDK, stdio) -> each tool a child `lu mock <cmd>` run in --root; plus lucille.mcp.cobol's tools in-process
lu mock runner    -> runner.jobs.serve (claims LegacyLens oracle and integration-test jobs, runs `run --record-baseline/--baseline` or `--record-expectations` + `--json-report` per suite as child processes)
```

## Module layout (2026-11-09)

`cli/main.py` used to hold every subcommand (6,800 lines). It now keeps only
`main()` and its helpers (`_subcommand_names`, `_reject_unknown_command`,
`_parse_command_line`), plus re-exports tests import from
`lucille.mock.cli.main`.

* `cli/parser.py` -- `build_parser()` and the help polish
  (`_TopLevelParser`, `_polish_help`, `_tidy_metavar`,
  `MAIN_COMMANDS` / `MORE_COMMANDS` / `TOOL_COMMANDS` / `RETIRED_COMMANDS`,
  `_COMMAND_GROUPS_EPILOG` / `_GROUPED_COMMANDS`, `_COMMAND_EXAMPLES`). It
  creates the top-level parser and calls each command's
  `register_<name>(subparsers)` in help order.
* `cli/_args.py` -- the argparse `type=` helpers the commands share
  (`_timeout_seconds`, `_percent`, `_positive_seconds`, `_suite_name`).
* `cli/_common.py` -- re-exports, under their old names, the helpers in
  `engine/common.py` that more than one subcommand (and the engine
  services) calls:
  `_resolve_program_and_cut`, `_apply_config_to_args` / `_with_copybook_aliases`,
  `_check_input_files`, `_layout`, `_check_rows_non_negative`,
  `_write_report_file`, `_save_result`, `_default_output`, `_several_suites`,
  `_report_broken_claims`, and the console notes (`_print_linkage_neutralization`,
  `_print_cics_eib_synthesis`, `_report_unsupported_boundaries`,
  `_warn_asserting_nothing`, `_distinct_case_count`).
* `cli/commands/<name>.py` -- one module per subcommand or family, each
  with its `_cmd_*` handler and, beside it, the `register_<name>` that adds
  its subparser and flags: `environment` (setup, doctor, dashboard),
  `init`, `generate` (a driver over `_validated_placeholders`, the bundle
  loaders, `_expand_and_parse` (pre-expanding `DFHVALUE(...)` via
  `expand_dfhvalue_source` before parsing), `_checked_lines` — expanding both
  `DFHRESP(...)` and `DFHVALUE(...)` macros — and the `_Scaffold`
  dataclass since R5, 2026-11-24; with `_fill_cut_file` (split over
  `_plan_cut_fill`, `_apply_cut_inserts`, and `_report_fill_outcome`),
  `_main_line_or_bare`, `_refuse_unusable_scaffold`; since 2026-12-15 all of
  it is `engine/generate_suite.py` and the command only builds a
  `GenerateSuiteRequest`), `fixtures`, `suites`, `run` (`_cmd_run`: the `.cut`
  given as the program, directory mode `_run_directory` and `_run_one`; the
  run itself is `engine/run_suite.py` since 2026-12-15: `_run_with_reruns`,
  `_run_single_suite`, which runs `_imply_run_flags` and `_report_checks`,
  then hands a `_SuiteRun` the rest (since R5, 2026-11-24): `stage` calls
  `_stage_real_files`, then `build`, `execute`, and `report`, which calls
  `_report_coverage` and `_print_trace`; `_run_directory`,
  the crash-isolation reruns, baseline, branch coverage,
  `_compile_failure_diagnosis`, which reports a compiler killed for memory
  -- exit 137, or gcc's "Killed signal terminated program cc1" -- before it
  probes, since the probe compiling then proves nothing; with the native
  toolchain it names no container or Docker memory cap), `debug`, `lint`, `mutate`, `export`,
  `collect` (collect, explain, and `_print_command_error`, which compares
  `args.func` against `_cmd_collect` / `_cmd_fixtures`), `skills`, `report`,
  `journal`, `clean`, `runner`, `analyze`, `job`.

What used to live under `cli/` but is not CLI code moved down a layer
(see [index](index.md#layering)): the static checks to `engine/checks.py`,
the export's column rewrites to `engine/mainframe_export.py`, config,
discovery, copybook aliases and the assistant mode to `project/`, and the
driver insertion (`insert_driver`, `insert_driver_with_origins`,
`mark_recursive`, `comment_out_comment_entries`,
`_insert_end_of_program_trap`) to `splicer/insertion.py`. The old `cli.*`
module paths forward to the new ones with a `DeprecationWarning` for one
minor release. `run`, `debug`, `export` and `mutate` no longer assemble the
instrumented program themselves: they call `engine.build.build_instrumented`
with a `BuildOptions` (trace, behaviour, column offset, record targets).

Commands modules import from `_common`, `_args`, the engine and each other,
never from `main` or `parser` (since 2026-12-15 without exception: `init` and
`job` call the engine services instead of re-entering the command line, so
the CLI has no import cycle left). A test that monkeypatches a function a
command calls patches the module that calls it
(`lucille.mock.cli.commands.init._run`, `lucille.mock.engine.run_suite.
_run_single_suite`), not `main`.

If no argument at all is given, `main()` prints help and returns 2 (a usage
error, as `lu cobol` and `lu jcl` do).

**Help and first-run behaviour (2026-11-05, cut down 2026-12-16).**
`build_parser()` builds a `_TopLevelParser`: `--help` prints the commands
once (`_COMMAND_GROUPS_EPILOG`, then a quick start, the Docker / native
toolchain choice and where defaults come from), not a second time as
argparse's flat `{setup,init,...}` block. Only the six `MAIN_COMMANDS`
(setup, init, run, report, app, screens) get a description, written in that
dict and shorter than each command's own `help=`; `MORE_COMMANDS` are named
on one wrapped "More:" line; `TOOL_COMMANDS` (fixtures, debug, journal,
runner: editors, assistants, the LegacyLens backend call them) and
`RETIRED_COMMANDS` (doctor, collect) are not listed anywhere in the help but
register and run as before. `command_help()` (and `lucille.mock.api.command_help`,
which `lu mock --help` in `lucille.cli` prints) returns `MAIN_COMMANDS`;
`more_commands()` the More line. `_GROUPED_COMMANDS` is the four groups in
order and `tests/mock/unit/test_cli_friendliness.py` pins it against the
registered subcommands, so a new command must join one group. An unknown
command still gets a "did you mean" over every registered name, hidden ones
included. `_polish_help()` adds an
examples (and, for `run` / `lint`, exit codes) epilog to `init`, `run`,
`lint`, `generate` (`_COMMAND_EXAMPLES`, `_WrapDescriptionRawEpilog` keeps it
as written) and replaces argparse's upper-cased dest metavars with `FILE`,
`DIR` or `SECONDS` (`_tidy_metavar`). In `main()`:

* a first word that is not a command is `mockymock: unknown command 'rnu'
  (did you mean 'run'?)` on stderr, exit 2 (`_reject_unknown_command`);
* a stray `.cut` argument (`run PROG.cbl PROG.cut`) is the subcommand's own
  usage error with `(to name the test file, use --cut PROG.cut)`
  (`_parse_command_line`);
* a `ToolchainNotAvailableError` no command caught (`LUCILLE_MOCK_TOOLCHAIN=bogus`)
  is one `lu mock <command>: ...` line, exit 1, not a traceback.

The Docker-not-running message (`docker_toolchain._DAEMON_HINT`) also points
at the native backend with `gnucobol_download.setup_hint()`: `lu mock setup`
where a tree can be downloaded (Linux x64/arm64, Windows), else
`install_guide.install_hint()`, the one instruction for this platform
(macOS: Homebrew; elsewhere a 3.2 package or a build from source), and at
`lu mock setup --check`, whose `Docker daemon` line carries the same
instruction (`doctor._fix_for`). `lu mock setup` itself downloads the
pinned GnuCOBOL tree (release `gnucobol-3.2-1`) under the native backend
where `gnucobol_download.asset()` has a hash and no GnuCOBOL 3.2+ is
already there; elsewhere it checks what is there and `_missing_message()`
says what to install. It builds the image only with
`LUCILLE_MOCK_TOOLCHAIN=docker`; `--rebuild` re-downloads or rebuilds.

## The universal `lucille.toml` project config (2026-09-16)

`load_config()` now reads **two** files, layered. Design:
the 2026-09-16 universal-yaml-config design note (removed).

1. **`lucille.toml`** / **`lucille.toml`** -- the universal project config the
   whole tool family reads (this CLI, `lu cobol`, the COBOL Analyzer
   extension). Its `project:` section supplies the settings shared with every
   other tool (`copybook_path`, `seed`); its `mockymock:` section supplies
   this CLI's own (`test_root`, `ai_mode`, `copybook_aliases`,
   `copybook_extensions`) and overrides anything `project:` said. Schema reference: `design/cobol/project-config.md`.
2. **`lucille.toml`** / `pyproject.toml`'s `[tool.lucille.mock]` -- the
   tool-specific file, unchanged.

Each is found by its **own** upward walk (nearest wins per file), so a
`lucille.toml` at a repo root and a `lucille.toml` in a subproject both apply.
When both exist the tool-specific file **overrides the universal one key by
key** -- `_validated_values()` returns only the keys a file actually sets,
which is what makes that merge possible. First-match-wins across the two was
rejected: a `lucille.toml` setting only `seed` would silently discard a
`lucille.toml` that set the other three.

`MockConfig.sources` lists every contributing file, base first;
`.source` stays the one that had the last word (where `skills mode --set`
would write), and `doctor` reports the whole chain rather than just the
winner.

The YAML parsing and the `project:` schema are **lucille cobol's**
(`lucille.cobol.config.load_project_config`), soft-imported: that module lands
in lu cobol 1.10 (on its `main`; no tagged release through v1.9.0
carries it as of 2026-10-04), the dependency floor here is deliberately not raised
for it, and a project with a `lucille.toml` on an older parser gets a
`ConfigError` naming the version to install. The discovery walk itself is
implemented here (`find_universal_config()`) precisely so that case produces
that message instead of silently skipping the file.

`skills mode --set` **refuses** to rewrite a `lucille.toml`, printing the two
lines to paste under its `mockymock:` section -- unlike the `pyproject.toml`
refusal (where a new `lucille.toml` would shadow the whole table), a new
file here would layer correctly, but splitting a project's settings across
two files when the point of the universal one is a single place is not a
decision to make for the user.

User-facing text names no removed design note: the help of `init`, `generate`, `run`, `collect` and `explain` and the STOP RUN / GOBACK notice of `generate` say what they have to say without a `design/mock/...` path.

## Shared flags (2026-11-21)

The flags `lu mock` shares with the other languages come from
`lucille.core.cli_flags`, through `cli/_args.py`'s `add_format` and
`add_copybook_path` and `parser.py`'s `_add_config_flags`:

- `--format text|json` (default text) with `--json` as its permanent
  short form, mutually exclusive, on `suites`, `affected`, `generate`,
  `run`, `lint`, `collect`, `explain`, `doctor`, `app diff` and `skills
  mode`. `_TopLevelParser.parse_known_args` sets `args.json` from
  `args.format`, so the handlers (and `init`, which builds `generate` /
  `run` namespaces with `build_parser().parse_args`) still read `args.json`.
- `--config FILE` / `--no-config` on every leaf command (not on a group:
  a top-level value would be overwritten by the subcommand's default).
  `run_command_line` rejects a missing FILE with exit 2, then runs the
  command inside `project/config.py`'s `selected_config()` (and, with
  `--no-config`, `lucille.core.preprocessors.suppressed()`: no
  `[preprocess]` module runs, #197), a context
  variable every `load_config()` honours -- `doctor`, `skills mode` and
  the report's AI-mode detail reload the config themselves.
  `selected_config(None)` inherits, so `app run`'s in-process `run` keeps
  the outer choice; `config_argv()` passes it to the child processes
  (`affected`'s suite runs, `report --execute`/`--mutate`), always as an
  absolute path, since `affected`'s children run in the project root or a
  temp dir (#73; `run_command_line` also resolves FILE before selecting it).
- `affected --since REF` and `app diff --base REF` refuse a value that
  starts with `-` (`core.cli_flags.git_revision`, exit 2), and
  `git_changed_files` / `changed_tracked_files` / `change_fingerprint`
  return None for one: git would read it as an option (#25).
- `--copybook-path` is `append` with default `[]` everywhere (it was
  `None`); `resolve_copybook_paths` treats an empty list as "use the
  config's".
- `mutate -j/--jobs` is the shared builder (at least 1); `run` gained `-v`
  for `--verbose`.
- `report --json PATH` is now `--json-report PATH`; the hidden `--json`
  alias that warned was removed in 2.0.0; `report --json` is now a usage
  error naming `--json-report` (`add_removed_alias`).

Unchanged: the runner's `--log-format`, and the plugin hooks (`affected
--hook`, `app diff --hook`). `mock` has no findings gate today, so no
`--fail-on`.

## Exit codes and JSON writing (2026-11-24)

Every handler under `cli/` returns `lucille.core.exit_codes`' `OK` (0),
`FINDINGS` (1) or `USAGE` (2) by name, never a bare literal; the values did
not change, so mock still exits 1 for most setup errors (a missing file, no
toolchain) where other languages exit 2. Two mock-only codes live in
`cli/_common.py`: `INCOMPLETE` (3, `job` / `app run` when the verdict is
`incomplete`) and `HOOK_FEEDBACK` (2, `affected --hook` with new failures:
the Claude Code hook protocol shows stderr to the agent on exit 2). A
COBOL binary's own exit status (`executed.exit_code == 0` in `run`) and the
jobstream's simulated step RCs stay plain numbers. `init` imports the
toolchain status `OK` as `STATUS_OK` so it cannot shadow the exit code.

JSON documents go through `lucille.core.output`: `print(json.dumps(doc,
indent=2))` became `emit(doc)`, the compact hook / `affected` lines
`emit(doc, indent=0)`, and report files written as `json.dumps(doc,
indent=2) + "\n"` (here and in `report/`) `render(doc)`, byte for byte the
same text. Writers with other options (`ensure_ascii=False`, `sort_keys`,
`default=str`) keep `json.dumps`. `json_output.config_error_document`
returns the document and `main.py` emits it.

## Argument resolution (2026-09-15)

Before dispatch, `main()` loads the project config file
(`src/lucille/mock/project/config.py`'s `load_config()`: the `lucille.toml` and
`lucille.toml` / `[tool.lucille.mock]` layers above, searched from cwd upward)
and stashes it on `args._config`; a malformed file is `ConfigError`, caught in
`main()`. Only a subcommand that would read the config (one whose
subparser defines `copybook_path` or `seed`) fails on it -- printed as a
clean error, exit 1, as JSON for `collect --json` and on stderr for
`fixtures` so their machine-readable stdout contracts hold; `collect`
without `--json`, `setup`, `dashboard`, `explain`, `skills`, `analyze` run
on with `args._config = None`, and `doctor` reloads the file itself to
report the error as a `WARN` check. Unknown keys are a `ConfigError` too
(a typo'd `copybook-path`, or `timeout`, which is deliberately not
config-overridable); `seed = true` is rejected (bool is an int subclass),
and an `ai_mode` outside `ai_mode.MODES` is rejected naming the valid set
rather than falling back to the default.
`test_root` is resolved relative to the config file that declares it, like
`copybook_path`, so `lu mock run` from a subdirectory scans the same
suites as from the project root.

`run`/`debug`/`lint`/`mutate`/`export` no longer require both `program` and
`--cut`: `_resolve_program_and_cut()` (`cli/_common.py`) fills in whichever one
is missing from its same-stem sibling file via
`src/lucille/mock/project/discovery.py`'s `resolve_program_path`/`resolve_cut_path`
(mirrors mocky-mock-vscode's `resolveCblPath`/`resolveCutPath`). A `.cut`
passed as the program positional is taken as `--cut` (2026-10-26; `run`
alone did this from b96e91a). `run`/`lint`
with *neither* given fall into `_run_directory`/`_lint_directory`:
`discover_cut_files()` walks the test root (config's `test_root`, default
`.`; the exclude list applies to directories *below* the root only, so an
absolute test root under `build/` is still scanned) and each command's own
single-pair `_cmd_run`/`_cmd_lint` is called
once per discovered `(program, .cut)` pair via a shallow `copy.copy(args)`
(every output-file flag -- `--junit-xml`, `--json-report`,
`--coverage-json`, `--coverage-out`, `--trace-json` -- gets a per-pair name
from `_per_pair_report_path`, which folds the `.cut`'s path *relative to the
test root* into the file name so `svc1/PROG.cut` and `svc2/PROG.cut` never
share one report)
— not a parallel implementation, so an explicit single-pair invocation is
byte-for-byte unaffected. A `.cut` whose program cannot be resolved is
skipped and listed; the command exits 1 when nothing ran, or (issue #303,
option (b)) when a skipped `.cut` declares a `PROGRAM "..."` line, since
that explicit claim is now broken (`_report_broken_claims`). A `.cut`
whose program was only guessed is still just skipped. `run` also writes a
failing per-pair `--junit-xml` / `--json-report` entry for every skipped
suite (`_write_skipped_suite_reports`, via `_write_failure_reports`).

`_apply_config_to_args()` fills `args.copybook_path`/`args.seed` from the
loaded config when the CLI flag was left at its argparse default; an
explicit flag always wins. `--timeout` (run/mutate) is deliberately not
config-overridable — see the docstring on `_apply_config_to_args` for why.

See the 2026-09-15 cli-ergonomics design note (removed).

**Several suites per program, and `tests/mock/` (2026-10-14):** the sibling
rule above is now step 2 of `discovery.resolve_program()`'s lookup:
(1) the suite's `PROGRAM "<path>"` line, relative to the .cut -- an
explicit claim that never falls through to a guess when the file is
missing; (2) sibling `<base>.cbl`/`.cob`; (3) a suite under the tests
folder mirrors to the same relative folder under the source root; (4) the
only `<base>.cbl` under the source root (two is a `DiscoveryError` asking
for a PROGRAM line). `<base>` is the .cut name up to its first dot, so
`PROG.errors.cut` is a second suite of PROG. Rules (2)-(4) all try the
.cut's whole stem before `<base>` (issue #289: `generate` names a suite
after the program's full stem, and a user's tests/pay/PAY.V2.cut only paired
with a `PAY.cbl` under the mirror and unique rules). `ProjectLayout`
(`project_layout(config)`) supplies root (the deciding config file's
folder, else cwd), `tests_dir` (`test_root` if a file set it, else
`<root>/tests`) and `source_root` (new config key, default `<root>/src` when it exists, else root).
`find_suites(program)` is the reverse direction (scans the root, plus the
tests folder when `test_root` points outside the root -- `project_cut_files`,
shared with `lu mock suites`, issue #294: `generate` writes new suites
there -- plus the program's own folder when it lies outside the root); `resolve_cut_path` errors
naming the suites when there are several, except that `run`/`lint
PROG.cbl` hand several suites to `_run_directory`/`_lint_directory`
(`_several_suites`); their per-suite report files are named relative to
`_report_tag_root()` -- the test root when every suite lies under it,
else the deepest folder holding them all -- so a sibling `src/pay/PROG.cut`
and a mirrored tests/pay/PROG.cut get `report-src-pay-PROG.json` and
`report-tests-pay-PROG.json` instead of one shared `report-PROG.json`
the second suite overwrote. `generate`/`init` write to
`discovery.default_suite_path()` -- `<tests>/<folder>/PROG[.<name>].cut`,
or beside the program when it already has a `PROG.cut` there or lies
outside the source root -- and `--name` picks the topic. `--name`
(generate, init, suites) is validated by the argparse `type=`
`_suite_name` (#336): one word of `[A-Za-z0-9_-]+`, so a `/`, `\`, `..`,
`.` or empty NAME exits 2 before any path is built.
`lu mock suites [PROGRAM] [--name] [--json]` (`_cmd_suites`) prints the
pairing with the rule that matched, or for one program its suites and
`newSuitePath`; Docker-free and parse-free, it is what the VS Code
extension pairs files with. `_programs_by_stem` is `lru_cache`d per
process. Design: the 2026-10-14 multi-suite-layout design note (removed).

**Copybook member-name aliasing (2026-10-29):** a mainframe export
rarely lands as `GTTLBI0A.cpy`; it is `gttlbi0a.copy`, `DMTREN0A.dcl`,
`Gttlbi0a.txt`, which lucille cobol's search (member as written, upper
case first, `.cpy`/`.cbl`/`.cob` or none) never matches on a
case-sensitive filesystem. `_apply_config_to_args` ends by calling
`_with_copybook_aliases`, which appends one more directory, last, from
`cli/copybook_aliases.stage_copybook_aliases`: `MEMBER.cpy` for every file
in a searched directory (one level) whose extension is in
`copybook_extensions` in any case (default `.cpy .cbl .cob .copy .cblcpy
.dcl .dclgen .inc .txt` and none) but that the search would miss, plus
each explicit `copybook_aliases` entry (`GTTLBI0A = "export/m0042.txt"`,
relative to its config file after `~` and `$VAR`/`${VAR}` expansion, as
lu cobol does for `project.copybook_path`; must exist; wins over an
automatic match). A `copybook_path` in lucille mock's own config is expanded
the same way (`config._expanded`), and so are `test_root` and
`source_root`.
`copybook_extensions = []` turns the automatic part off. `ims_call_names`
(a list of program names, upper-cased) is read here too and handed to
`generate` only, as `ProgramContext.build(ims_call_names=...)`: see
[dsl](dsl.md). The staging
directory lives under `$TMPDIR/mockymock-copybook-aliases/<digest>`, keyed
by member, path, size and mtime, so an unchanged copylib is staged once;
files are hard-linked or copied, never symlinked (lucille cobol's
traversal check rejects a link that resolves outside its directory), and a
`<digest>.sources` manifest beside it lists the files it came from (UTF-8,
#412), which `lu mock clean` reads. Being
last, a real `GTTLBI0A.cpy` anywhere earlier still wins, and every
consumer of `args.copybook_path` sees the alias with no change of its own.
A staging failure (`OSError`) prints a warning and leaves the list as it
was. Both keys are read from `lucille.toml` / `[tool.lucille.mock]` or
`lucille.toml`'s `mockymock:` section; the near-miss hint now names them.

**Conventional copybook folders (2026-10-24):** `effective_copybook_paths`
now walks `_default_copybook_dirs(program)`: each of `copybooks`,
`copybook`, `copylib`, `copy`, `cpy` under the program's folder, then the
same names beside that folder (`cobol/` + `copybook/`, the usual mainframe
export and legacy-application's layout, where INTCALC was refused
UNRESOLVED_COPYBOOK until `--copybook-path ../copybook` was passed). Same
rules as below: additive, after everything explicit, only directories that
exist, never the program's folder or its parent themselves.

**Default copybook search directories (2026-09-15):** once a
single-pair `program`/`.cut` is resolved, `_apply_config_to_args(args,
source_path)` additionally runs `discovery.effective_copybook_paths()`,
which appends `source_path`'s own `copybooks/` subdirectory to
`args.copybook_path` when it exists and isn't already present — the
layout every `examples/mock/real-world/` program uses. This is additive
after the explicit-flag/config resolution, never a replacement, and a
program with no `copybooks/` subdirectory pays no cost. Deliberately
does **not** also default to the program's own directory (that always
exists trivially and would turn every COPY-bearing program into an
implicit copybook search even with nothing configured — see the
docstring on `effective_copybook_paths` for the regression this would
cause). A `CopybookNotFoundError` raised by `expand_copybooks` (in
`engine/checks.py`'s shared `run_static_checks`, and in `_cmd_generate`/
`_cmd_fixtures`'s own separate `expand_copybooks` calls) gets one
appended continuation line from `discovery.copybook_not_found_hint()`
naming both remedies (`--copybook-path`, and `[cobol.project]` / `[mock]`
in `lucille.toml` or `[tool.lucille.mock]`). See
the 2026-09-15 copybook-discovery-defaults design note (removed); the upstream
half (lucille cobol's `suggest_similar_copybooks` no longer suggesting a
non-copybook file) is `Landparty/cobol-parser`'s own change.

# Subcommands

## `lu mock setup [--rebuild] [--check [--json]]`

`--check` returns `_cmd_doctor(args)` before anything else: the read-only readiness report below, with `--json` / `--format json`. `lu mock doctor` is the older spelling of it, still routed, no longer listed in `lu mock --help` (`lucille.cli.RETIRED`).

Orchestrates only `lucille.mock.runtime.docker_toolchain`:

1. `docker_toolchain.ensure_toolchain(force_rebuild=args.rebuild)` — builds the
   GnuCOBOL image and starts the `lucille-cobc-<tag>` container (one per
   image tag, #523) if not already running.
2. `docker_toolchain.cobc_version()` — printed for confirmation.
3. `docker_toolchain.other_containers()` — other lucille versions'
   containers (`lucille-cobc`, `lucille-cobc-<tag>`) are named with the
   `docker rm -f <name>` to remove one; setup removes none, since another
   version's run may be using it. On a shared Docker daemon the message
   says they may belong to another user or checkout.

On `DockerNotAvailableError`, prints `lu mock setup: <exc>` and exits 1.
Optional in normal workflows: `lu mock run` calls `ensure_toolchain()` itself,
so `setup` exists mainly for a fast up-front check / CI warm-up.

`--rebuild` is the only way to force a fresh image build when the
content-hash tag hasn't changed (an edited base image, a poisoned layer
cache). It also recreates the container, because the rebuilt image re-uses
the same tag and the stale-container check compares tags — see
[runtime](runtime.md)'s **Forced rebuild** section for why skipping that
removal left every later compile in the old toolchain. To *inspect*
readiness without building or starting anything, use `doctor` instead.

## `lu mock init <program> [-o/--output PATH] [--seed N] [--scenarios happy|branches|all] [--copybook-path DIR ...] [--force]` (2026-09-15)

Composes `generate --with-data` + `run --record-expectations` into one
step, so a first scaffold has real generated data and recorded expected
values instead of empty mock bodies. `_cmd_init` (`cli/commands/init.py`):

1. `_check_input_files` on `program`; refuses if the resolved output
   `.cut` path already exists and `--force` wasn't given (a check `init`
   owns itself -- plain `generate` has no such guard at all, and adding
   one there was out of scope for this design).
2. Builds a `GenerateSuiteRequest(with_data=True, scenarios=..., seed=...,
   copybook_path=...)` and runs `engine.generate_suite` in process (since
   2026-12-15; it used to parse an argv with `build_parser()` and call
   `_cmd_generate`, the CLI's one import cycle). The request's defaults are
   the parser's (`tests/mock/unit/test_engine_requests.py`). Stops here,
   propagating the exit code, if `generate` itself failed (e.g. a
   zero-scenario bundle).
3. `--scenarios branches|all` prints the scenario branch-verification
   caveat (the 2026-09-04 scenario-branch-verification note (removed)) -- a
   scenario named for an arm is not yet verified to reach it.
4. `doctor.gather_full_status()` (read-only, mutates nothing) decides
   whether to attempt a run at all, from its Docker *daemon* check alone
   (vscode#103, 2026-10-21): a missing toolchain image/container is what
   `run`'s `ensure_toolchain()` builds, so init says it is building it and
   goes on. Daemon down: prints a fallback message
   naming the exact `run --cut ... --record-expectations` command to run
   later, and returns 0 (the scaffold with real data is still a
   strictly better outcome than plain `generate`, even unrecorded).
   Ready: builds a `RunSuiteRequest(cut=<output>, record_expectations=True,
   copybook_path=...)` and runs `engine.run_suite`, returning its exit code.

See the 2026-09-15 init-command design note (removed).

## `lu mock affected [FILE ...] [--since REF] [--hook] [--list] [--no-baseline] [--max-suites N] [--timeout S] [--copybook-path DIR ...] [--json]` (2026-11-17)

Runs the suites a change can break, so an edit gets a pass or fail the
moment it is made. Two halves:

- `project/affected.py` (engine, Docker-free): a suite's dependency set
  is its `.cut`, its program (`discovery.resolve_program`), every copybook
  the program COPYs as lucille.cobol's `expand_copybooks(...,
  skip_missing_copybooks=True).included_copybooks` lists them (paths from
  `--copybook-path`/config plus `effective_copybook_paths`), and each
  `USE REAL CALL ... FROM` program with its own copybooks (a raw-text
  regex mirroring `dsl.parser._USE_REAL_RE`, so a suite with a syntax
  error further down still pairs). `affected_suites` keeps every
  `project_cut_files` suite whose set holds a changed file, and names a
  changed program (PROCEDURE DIVISION present) no suite covers. A member
  the expansion could not find is kept in `SuiteDeps.missing_members`, and
  a changed path that no longer exists matches it by stem (#507: a deleted
  or renamed copybook runs every suite that COPYs it).
  `git_changed_files` is `git diff --name-only --no-renames REF` plus
  untracked files, filtered to `WATCHED_EXTENSIONS`, deleted files and
  both sides of a rename included; `hook_event_files` reads
  `tool_input.file_path` from a PostToolUse event (relative to `cwd`).
- `cli/commands/affected.py`: checks the toolchain once
  (`runtime.toolchain.active().ensure_toolchain()`; unavailable is exit 1,
  never a blocking hook), then runs each suite as a child
  `python -m lucille.mock run PROGRAM --cut CUT --json` from the project root
  and reads case statuses and failure messages out of its reports. A suite
  that is not clean is run again on a **baseline tree**
  (`baseline_tree`): its dependency files written as `git show REF:<path>`
  has them, REF being `--since` (default HEAD; #148: it used to be HEAD
  always, so with `--since main` on a branch whose change is committed a
  case the commit broke failed identically in both runs and counted as
  pre-existing). A file REF lacks is copied as it is on disk, so a suite
  written since REF runs against REF's program, at the same root-relative
  paths in a
  scratch folder, plus the root's `lucille.toml`/`lucille.toml`/
  `pyproject.toml`. The dependency set comes from the work tree, so
  `_add_revision_copybooks` then expands the copied program (and each
  `USE REAL CALL` program) again over the copy and fetches, from REF's
  copybook folders inside the root (`SuiteDeps.copybook_paths` plus the
  conventional ones; `git ls-tree` per folder, members by upper-cased stem),
  each member it COPYs that the copy lacks, repeating until none is added
  (#197: an edit that dropped or renamed a COPY, deleted a copybook, or
  dropped a nested COPY left REF's member out, the baseline compile failed,
  and every current failure was blamed on the edit). A member REF lacks too
  stays missing. A case whose failure messages are identical in both
  runs is pre-existing: counted, not reported. A suite that cannot run on
  either side is a note, not a failure. Outside git, or with a dependency
  outside the root, there is no baseline and every failure is reported.
  The baseline child gets the copybook folders the current run searches
  (`--copybook-path`, else the config's `copybook_path`) and a `--config`
  file moved into the scratch copy (`rebase_paths`, relative to the root,
  where the suites run; `_baseline_config`), so a path into the work tree
  no longer makes it compile the edited copybook (#82); a folder outside
  the root (a shared library) is passed unchanged.

Exit codes: 0 no new failures, 1 new failures (or not in git with no FILE,
or no toolchain), 2 new failures with `--hook` (stderr, which Claude Code
hands back to the model). A clean `--hook` run prints a PostToolUse
`additionalContext` summary ("ran N suite(s) ... all pass") and the
`lu mock init` hint for an uncovered program; any exception inside
`--hook` is exit 1, so the hook never blocks on its own bug.
`--max-suites` (default 8) caps the runs per invocation.

**Shell edits (2026-11-17).** Agents often edit with Bash (`sed`,
`python`): in a parser-eval screen Sonnet did in 28 of 32 runs, so an
Edit-only hook missed them. A Bash event (`hook_event_is_shell`) takes the
changed files from git (`git_changed_files`, since HEAD). For every hook
event inside git, `changes_fingerprint` hashes the watched changes (paths
and contents, plus the edited file) and `changes_already_checked` compares
it with the last run's, kept in `$(git rev-parse --git-path
lucille-mock-affected.state)`; the same changes are not run again, so a
read-only shell command costs one git call. Outside git a Bash event does
nothing (it cannot tell what changed) and an Edit still runs.

The cobol-testing plugin runs it after every Edit/Write/MultiEdit/Bash:
`ai/plugins/cobol-testing/hooks/hooks.json` (packaged in the wheel or sdist as `lucille/_data/plugin_hooks/hooks.json`, named by the repo
plugin.json's `hooks` key; `skills plugin` copies it to the export's
default `hooks/hooks.json`). The command line does nothing when
`LUCILLE_MOCK_AFFECTED_HOOK=off` or `lu mock` is not on PATH. The same
file's `UserPromptSubmit` entry runs `lu mock app diff --hook` (see
"lu mock app diff"), off with `LUCILLE_MOCK_APP_DIFF_HOOK=off`.

## `lu mock dependencies <program> [--copybook-path DIR ...] [--extra-copybook-path DIR ...] [--json]` (2026-11-26)

`cli/commands/dependencies.py`. What a program depends on, grouped per
thing rather than per statement, and whether `generate` can keep each real:
`collect._parse_program` (shared with `collect --boundaries`) parses and
surfaces the program, `analysis/dependencies.group_dependencies` groups the
sites (see [analysis](analysis.md); an MQ call already has its reason there),
and `_call_source` resolves a static CALL's source: a DL/I interface
(`dsl.generator.dli_interfaces`: CBLTDLI, CEETDLI and the config's
`ims_call_names`, the set `ProgramContext.build` uses) or a self-call stays
mocked, else the source beside the program (`project.discovery.sibling_source`,
the lookup `generate`'s real-calls case uses too), else anywhere under the
layout's source root. A sequential file is realable with `--real-file`, with
the files one OPEN or CLOSE names with it ("together with"). Each text line
is `{id:<24} {what} [{where}] -- {tail}`, the `--real` path in the tail
joined with the program's folder as in the command. Text ends with the
`generate` command that keeps every realable dependency real; it repeats
the `--copybook-path` / `--extra-copybook-path` flags given (captured
before `_apply_config_to_args`: `generate` reads the config itself).
`--json` (`dependencies_document`) carries `version`, `program`,
`programId`, `dependencies`, `unsupported` (`label`, `line`,
`paragraph`, `reason`), `command` (that argv after `lucille`, a list) and
`problems` (unresolved COPY: exit 1). Each dependency has `id`, `kind`,
`name`, `sites`, `lines`, `paragraphs` and `real`: `{}` (a realable
file), `{"source": path}` (a realable call; the path is relative to the
program's folder) or `{"reason": text}`; plus `mq` for a call or dynamic
call, `assign`, `dd`, `organization`, `operations`, `records`,
`partners` for a file, `operations` for a Report Writer entry, and
`statement`, `directive` (`tables` for SQL) for SQL / CICS / DLI.
`realable` is added by the floorplan server, not by this command. A
missing program or a parse failure is a JSON error with `--json`. The
served floorplan map runs it as a child (`lucille.workspace.floorplan.mocks`).
Design:
the 2026-11-26 floorplan-mock-picker design note (removed).
## `lu mock generate <program> [-o/--output PATH] [--copybook-path DIR ...] [--with-data | --per-paragraph] [--fixtures PATH] [--seed N] [--scenarios happy|branches|all] [--rows N] [--placeholder CATEGORY:KEY ...] [--real SUBPROGRAM.cbl ...] [--real-files | --real-file FILE ...] [--fill CUT_FILE] [--force]`

`--real SUBPROGRAM.cbl` (repeatable, 2026-11-01): a load-module suite.
`dsl/module_suite.py` rewrites the scaffold: each `MOCK CALL` of a real
program becomes one `USE REAL CALL ... FROM` in BEFORE-EACH (CAPTURE
targets of the dropped block go with it), and every boundary of the real
programs gets a `directive_snippet` placeholder there. `run`/`lint` link
the programs (`checked.real_programs`); `debug`, `export` and `mutate`
refuse such a suite (`checks.REAL_CALL_UNSUPPORTED`). `mutate` prints that
sentence as is: `run_mutation` returns it before the "baseline run is not
green ... fix the suite first" branch, which used to wrap it and sent people
to fix a green suite (2026-11-06). See
the 2026-11-01 real-call-integration design note (removed).

`--real-file FILE` (repeatable, 2026-11-26): `--real-files` for the named
files only. `_checked_real_files` checks the names right after the parse,
before the fixture bundle is built (`_cmd_generate` parses first:
`_parsed_program`, then `_scenario_bundle`). The rules are the
`dependencies` list's (`_chosen_real_files` -> `analysis.dependencies.real_file_refusal`
on `group_dependencies`), so what that list calls realable is what
`--real-file` accepts (`test_what_the_list_calls_real_able_is_what_generate_accepts`
runs every example program): an unknown file, one never used, one the list
keeps mocked (its reason, word for word) or one whose OPEN / CLOSE partner
was not named too is a usage error (exit 2); `--real-files` with
`--real-file` is refused in `_validated_placeholders` (exit 1). The plans
come from `plan_real_files`. A job pack's manifest `generate` command may
carry `--real-file` (`runner/jobs._generate_args`, see [runtime](runtime.md)).

Scaffolds a starter `.cut` test file from a COBOL program. Does **not** touch
Docker/GnuCOBOL — pure parse-and-analyze.

**Refuses an existing output file without `--force` (2026-10-16, issue
#201)**, checked right after the `--fill` dispatch and before any parsing,
explicit `-o` included -- the same contract as `init`, which passes
`--force` through to the `generate` it runs. Before, the default path (the
program's existing sibling `PROG.cut`) was silently replaced by a bare
scaffold.

**CALL arguments the layout index cannot hold (2026-10-29).**
`dsl/call_arguments.py`: `fill_call_arguments()` runs on the self-generated
bundle dict right after `add_entry_parameters()`. It reads lucille cobol's
per-argument notes (`<CALL|DYNCALL> <key>: argument <arg> not resolvable in
layout index`, and 3.1's `... is subscripted or reference-modified ...`),
looks each argument up in the DATA DIVISION (`_find_item`, qualifiers
honored, a name declared twice is not guessed) and lays it out with
`flatten_record`: a group below level 01 as its elementary fields, a
single-subscript table element as one occurrence whose `column` is the
argument's own reference (`WS-CODE(WS-I)`), so the mock MOVEs into exactly
the element the CALL passes. Values come from `ValueFactory`, seeded per
(scenario, boundary, argument). A missing fixture is created (the CALL used
to fall back to a placeholder with a key-mismatch warning); a BIDIRECTIONAL
argument also gets the generator's own `stub`, an OUT-only one only the
stub. Literal / figurative / `OMITTED` / `LENGTH OF` / `ADDRESS OF` /
`FUNCTION` arguments have their note dropped (nothing to generate, as in
lu cobol 3.1); reference modification, several subscripts, a table
nested in the element, or a column clash keep the note. Each fill prints a
`note:` line on stderr.

A group whose every field is FILLER (IDATE8's 12-byte `TPI-DATE`,
PDBRP16A's 9-byte `WSSSA-PDS205RU`) flattens to no field at all, so it
kept the misleading "not resolvable in layout index" note and a placeholder
mock. `_opaque_group_spec` now gives it one alphanumeric spec of the
group's own size, MOVEd by the group's name (never to FILLER); its value is
each FILLER's generated characters end to end, numeric FILLERs as zeros. A
group holding a binary or packed FILLER has no character image: its note
says so instead (`_reword_notes`).

**A subprogram's USING parameters are its interface (2026-10-21, issue
#275).** `dsl/entry_parameters.py`: `fixture_generator()` builds
`ProgramFixtureGenerator(entry_parameters=True)` when the installed
lu cobol knows the keyword (it then also targets branches on the
parameters); otherwise `add_entry_parameters()` gives every scenario of the
bundle dict the same `entry_parameters` fixture (category `ENTRY`, one
PICTURE-valid row over the USING items' elementary fields) plus a `stub`
expectation per LINKAGE field xref says the program writes (a level-88
xref files as written -- `SET LK-NEG TO TRUE` -- counts for its
conditional variable, resolved through the layout index), without the
branch targeting. It runs on a native bundle too, adding only the stubs it
lacks: lu cobol 3.1's own list misses a field written only through its
88s. A field under an OCCURS gets one stub per occurrence
(`LK-TAB.LK-ENT.LK-AMT(2)`, `_stub_ref`), and a native bundle's bare stub
on a table element is replaced by those (#474); `run --record-expectations`
also skips any bare `*> STUB EXPECT` on an item declared only inside a table
(`stub_expectations.skip_unsubscripted_table_stubs` over
`dsl.pictures.table_fields`) before the driver is built, since an
unsubscripted DISPLAY does not compile. A CICS program's DFHCOMMAREA and the EIB fields its branch paths test
are kept (since 2026-11-02; lu cobol makes them inputs of a CICS
program): `without_cics_parameters` is gone, and `add_entry_parameters`
still leaves both out of a USING list it builds itself. A byte no source
character spells (`X'F3'` for EIBAID) is written as a hex literal
(`_bundle_rendered_value`). The scaffold MOVEs the row
before the PERFORM (`generator._entry_parameter_lines`), so `run
--record-expectations` fills the stubs. After writing, `generate` warns on
every case with no EXPECT/VERIFY/STUB EXPECT
(`checks.cases_asserting_nothing`), refuses to write a `--per-paragraph`
suite with zero cases (exit 1), and `init` exits 1 when recording left no
case asserting anything. `run_static_checks` refuses a `.cut` with no
TESTCASE, so `lint` fails it and `run` says why instead of "0 run, 0
failed".

**Default unit is the scenario (2026-10-14).** With neither `--with-data`
nor `--per-paragraph`, `generate` takes the `--with-data` path (one TESTCASE
per scenario through the entry point; 17 cases for the 17
`examples/mock/real-world/` programs, against 112 per-paragraph ones). Implicit
mode degrades instead of failing: a generator exception (other than a
missing copybook), a zero-scenario bundle, or a scaffold with no TESTCASE
prints a `falling back to one test case per paragraph (--per-paragraph)`
line and writes the bundle-less scaffold. An explicit `--with-data` keeps
the hard failures. `--per-paragraph` selects the bundle-less scaffold
directly and is refused (exit 1, stderr) with `--with-data`/`--fixtures`.
In the steps below, "`--with-data`" means "scenario mode, explicit or
implicit" and "neither flag" means `--per-paragraph`.

**`--fill CUT_FILE` (2026-09-15)** is a separate mode, dispatched (after
`_apply_config_to_args`, so config-file copybook paths apply) before any
of the flags below: inserts only the `MOCK ... END-MOCK` blocks `CUT_FILE`'s
own test cases are missing (per `checks.run_static_checks`'s
`unmocked_reasons`, keyed by the case's index in `suite.test_cases` since
duplicate TESTCASE names are legal), writing back to `CUT_FILE` in place (replaced whole through `lucille.core.atomic_write`, so a killed run never cuts a hand-written suite short).
One block per distinct header per case (two reachable READs of one file
are one `MOCK READ`, never a duplicate the parser rejects); the anchor
PERFORM is the case's own, skipping any PERFORM inside a `MOCK ... END-MOCK`
body; `directive_snippet` declines the sites the scaffold itself skips (a
nested site with no span, an unspliceable top-level site). Every problem
`--fill` cannot fix (a flow-mock target that does not exist, an `UNMOCKED_*`
reason with no mechanical fix, a `BEFORE-EACH`/`BEFORE-ALL` hook PERFORM's
`UNMOCKED_*` refusal -- `--fill` inserts into TESTCASEs only, and only the
per-case reason lines it read from `unmocked_reasons` count as handled,
issue #208) is printed and exits 1, so `--fill` exiting 0
means the next `lint` exits 0. Reported `file:line` is where each block
landed in the written file. Every existing directive, `EXPECT`/`VERIFY`, and
comment is left byte-for-byte untouched — insertion happens at known line
numbers (found via `dsl.parser._PERFORM_RE` locating each case's own
`PERFORM` line), never by re-serializing the parsed model, and an existing
`MOCK` block is never edited even if empty or wrong. `_reindent_snippet`
re-renders `dsl.generator.directive_snippet`'s hardcoded-4-space output to
match the target file's own sniffed indentation. Mutually exclusive with
`-o`/`--output`, `--with-data`, `--fixtures` (checked at the top of
`_cmd_generate`, printed as a plain error). See
the 2026-09-15 actionable-refusals-and-fill design note (removed).

Flow (`_cmd_generate`):

1. Check `program` exists (`_check_input_files` -- clean `no such file`
   message, exit 1, no traceback).
2. Flag-only validation, before any file is read (unify-with-data Task 4):
   every `--placeholder` value must contain a `:` (`CATEGORY:KEY`) or exit
   1 with `lu mock generate: --placeholder must be CATEGORY:KEY, got
   <repr>` on stderr; the category half is uppercased, the key half kept
   exactly as given (`category.upper(), key` — matches a bundle fixture's
   own case-sensitive key, since the bundle's `category` string is always
   uppercase already). `--rows N` combined with `--fixtures PATH` exits 1
   with `lu mock generate: --rows is not valid together with
   --fixtures -- that bundle's row count is already baked in; use --rows
   with --with-data's self-generating path instead` on stderr — that
   bundle's row counts are already fixed by whoever generated the JSON.
3. Resolve the fixture bundle (Phase 8 of the gen-fixtures initiative;
   `bundle` stays `None` if neither flag is given, giving the original
   bundle-less scaffold below): `--fixtures PATH` loads a pre-generated
   bundle JSON via `load_fixture_bundle_file` (fails closed with a printed
   message on a `bundle_version` other than 1 or 2, or on malformed JSON);
   `--with-data` instead calls lucille cobol's
   `ProgramFixtureGenerator(DataGeneratorOptions(rows=args.rows))` when
   `args.rows is not None` (else the plain, default-options
   `ProgramFixtureGenerator()` — `is not None` deliberately, so `--rows 0`
   is honored rather than treated as falsy), then
   `.generate_with_scenarios_from_file(program, mode=args.scenarios,
   seed=args.seed, copybook_paths=...)` on it directly (no subprocess —
   lu mock calls the Python API) and loads its `.to_dict(bundle_version=1)`
   output the same way (avoiding a v2→v1 round-trip). A bundle with zero
   scenarios (possible for `--scenarios branches|all` on a program with no
   branch arms; `happy` always produces exactly one) refuses with a
   printed message and exit 1 — nothing to scaffold a TESTCASE from.
4. If any `--placeholder` pairs were given, warn (not refuse) on stderr
   for each one that matched no fixture anywhere in the resolved bundle's
   scenarios: `lu mock generate: warning: --placeholder CATEGORY:KEY
   matched no fixture` — command still exits 0 for this alone; a
   deliberate improvement over the parked `feature/generate-with-data`
   branch's own silent no-op on the same case.
5. Read `program`; if `--copybook-path` given (repeatable), run
   `expand_copybooks` first (wrapped in try/except since 2026-08-10, audit
   finding F6 — a genuinely circular/oversized/mis-encoded copybook chain
   raises `CircularReferenceError`/`NestingDepthError`/
   `TotalExpansionSizeExceededError`/`EncodingError` for realistic inputs,
   and this call site was the one of six sharing this pattern that still
   let it traceback instead of exiting 1 cleanly — `_cmd_fixtures` below
   already had the same guard). Each command prints the exception under
   its own prefix, not a shared one: `generate` prints
   `lu mock generate: {exc}` (this step); `fixtures` prints
   `lu mock fixtures: {exc}` to stderr (see below); `run`/`lint`/
   `debug`/`export`/`mutate`, sharing `run_static_checks`, print
   `copybook expansion failed: {exc}` (see that step under `run` below).
   Then use the expanded source from then on. `check_expansion_warnings(expansion)`
   refuses (EXPANSION_WARNING, exit 1) on a lossy copybook decode before the
   corrupted text is ever parsed.
6. `parse_cobol(raw_source, filename=...)` — on parse failure, print each error
   and exit 1 (never reaches analysis). On a successful parse,
   `check_whole_program(result)` still refuses (PARSE_WARNING, exit 1) if
   `ParseResult.warnings` reports dropped statements — a scaffold built from
   an incomplete AST would silently miss boundaries.
7. `check_unresolved_copybooks(raw_source)` — a **refusal** check run even
   though the program parsed; any reason printed as
   `lu mock generate: refused (<code>): <message>` and exit 1.
8. `analyze(result.ast)` -> `mock_surface` (the boundary-site inventory).
9. `normalize_fixed_format` the source, then `annotate_nested_sites` +
   `collect_scope_map` to mark which nested boundary statements are
   spliceable — this must run before `scaffold_cut` so the generated `.cut`
   only proposes cases that `run` will actually accept.
10. `scaffold_cut(program_name, surface, bundle, frozenset(placeholder_pairs))`
    builds the `.cut` text (`bundle=None` scaffolds one `TESTCASE` per
    paragraph as before; a real bundle scaffolds one `TESTCASE` per
    scenario with generated data and `EXPECT`/`VERIFY`/stub-comment
    expectations instead of placeholder bodies, with any `--placeholder`-named
    fixture's body downgraded and its tier-1 `call_count` VERIFY
    recomputed where the downgrade changed it — see `dsl.md`'s
    "Bundle-driven scaffold" and "`--rows`/`--placeholder`" sections);
    written to `--output` or `<program>.cut` (suffix-swapped) by default.
11. Prints a `wrote N test case(s) -> path` summary (plus a `data-driven
    from a fixture bundle (seed=N)` line when a bundle was used), then
    `_report_unsupported_boundaries(surface)`. If the bundle's own
    `(category, key)` set disagreed with `mock_surface`'s,
    `_warn_on_key_mismatch` already printed a loud stderr warning during
    step 10 — see `dsl.md`.
12. When a bundle drove the scaffold (`--with-data`, `--scenarios`, and
    plain `generate`, which builds a happy-path bundle by default),
    `_refuse_unusable_scaffold` runs `run_static_checks` on the file just
    written. Any refusal that is not `UNMOCKED_*` (e.g.
    `UNSUPPORTED_TERMINATOR_LAYOUT`, `UNSUPPORTED_NESTED_MOCK_TARGET`) is
    printed as `lu mock generate: .cut line N: TESTCASE "..." refused
    (<code>): <message>` (or the program-level `refused (<code>)` line),
    followed by a stderr note that the file was written but `lint` refuses
    it, and generate exits 1 (#231 — it used to exit 0 on a case its own
    lint rejects). The `.cut` is still written. `UNMOCKED_*` refusals are
    left alone, since a MOCK block fixes those -- except one with no
    `suggested_fix`: `check_test_case` gives none (and says why in the
    message) when the site cannot be spliced where it stands (nested, no
    span), because the MOCK would be refused in turn (#258). `--per-paragraph`
    (`bundle=None`) is exempt: one case per paragraph is a starting point
    to prune, and some of those cases are expected to be refused.

`_report_unsupported_boundaries` is the only non-trivial logic in this module:
it walks `surface.boundary_sites` and names every site that stays unmockable —
either `site.category is None` (uncategorized boundary, e.g. a SORT/MERGE
mixing a USING/GIVING file with an INPUT/OUTPUT PROCEDURE on the other
side, or an identifier-less dynamic CALL — a plain-file-form SORT/MERGE, a
pure-procedure-form SORT [never even recorded as a site], and RELEASE/
RETURN all have a category and never appear here, see `analysis.md`) or
`site.nested and site.span is
None` (a nested site the splicer couldn't isolate, printed with
`site.unspliceable_reason`). This list covers the program, not one case, so it is informational —
the scaffold is emitted regardless (step 12 is what judges the cases
generate wrote itself) — but it documents exactly which
test cases `run` will later refuse if a case's PERFORM reaches one of these
sites. Comment in the source explicitly frames this as "so the scaffold is
never mistaken for complete coverage of the program's outputs."

**Empty scaffold (2026-10-05, #150).** `generate --with-data` exits 1
when the bundle had scenarios but none became a TESTCASE. A plain
`generate` on a program with nothing to mock still writes an empty suite
and exits 0.

## `lu mock fixtures <program> [--scenarios happy|branches|all] [--seed N] [--rows N] [--copybook-path DIR ...]`

Prints a lu cobol `FixtureBundle` (scenarios, generated mock data,
expectations) as JSON on stdout, for editor integrations (the VS Code
tree view consumes this) rather than for scaffolding a `.cut` directly —
that is `generate --with-data`'s job. Unlike every other subcommand,
`_cmd_fixtures` does not follow the `_check_input_files` convention: it
has its own `Path.is_file()` gate, and **stdout must be EXACTLY the JSON
document** — every diagnostic, including the plain "no such file" message,
goes to stderr instead, so a caller can always safely `json.loads(stdout)`
on exit 0 without stripping any banner text.

Flow (`_cmd_fixtures`):

1. `program` must exist, or `lu mock fixtures: no such file: <path>` on
   stderr, exit 1.
2. If `--copybook-path` given (repeatable), `expand_copybooks` runs on the
   raw source first (any exception printed verbatim to stderr, exit 1) —
   deliberately mirrors `_cmd_generate`'s own ordering (expand before the
   parse gate below), so this gate sees the same source
   `generate_with_scenarios_from_file` will itself go on to parse
   internally: gating on the raw, unexpanded source would let an
   unresolvable `COPY` slide past as a no-op (lucille.cobol tolerates
   unexpanded `COPY` under `FAIL_FAST`) instead of being refused here.
   `generate_with_scenarios_from_file` still re-expands and re-parses
   internally — that duplicate work is the price of a correctness gate
   rather than one that merely happens to work.
3. `parse_cobol` the (possibly expanded) source; on failure, print
   `lu mock fixtures: N parse error(s):` plus each error to stderr, exit
   1. Needed because `ProgramFixtureGenerator` itself only raises when the
   AST comes back `None` entirely (missing file, an unresolved copybook
   under strict mode) — a source that merely fails to parse (bad syntax,
   no recognizable division) still yields a placeholder AST, and
   `generate_with_scenarios_from_file` would happily return an empty
   bundle for it instead of failing, which would look like a real (if
   boring) program to a caller.
4. `ProgramFixtureGenerator(DataGeneratorOptions(rows=args.rows))` when
   `args.rows is not None` (else the plain `ProgramFixtureGenerator()` —
   `is not None` deliberately, so `--rows 0` is honored), then
   `.generate_with_scenarios_from_file(program, copybook_paths=...,
   mode=args.scenarios, seed=args.seed)` — any exception printed verbatim
   to stderr as `lu mock fixtures: <exc>`, exit 1.
5. `print(bundle.to_json(bundle_version=1))` to stdout, exit 0: the version 1 shape (fixtures inline in each scenario) the VS Code tree view reads, although lu cobol 4.0 writes version 2 (a shared `fixtures` table) by default.

## `lu mock run <program> --cut PATH [--junit-xml PATH] [--json-report PATH] [--case NAME ...] [--tag TAG ...] [--copybook-path DIR ...] [--keep-sandbox] [--verbose] [--coverage] [--coverage-out PATH] [--coverage-json PATH] [--coverage-fail-under PERCENT] [--trace] [--trace-json PATH] [--timeout S] [--record-expectations] [--record-baseline FILE] [--baseline FILE] [--baseline-json FILE]`

The full pipeline: parse, analyze, refuse-or-splice, compile in Docker, run,
report. This is the only subcommand requiring the GnuCOBOL container.

`--record-baseline FILE` / `--baseline FILE` (2026-11-01) turn on behaviour
instrumentation (`behaviour` in `_cmd_run`; see [splicer](splicer.md) and
[report](report.md)): the hexdump helper is compiled in as an extra source,
`_finish_baseline` writes the baseline and/or prints the comparison
(`--baseline-json` writes it), and a differing case makes the run exit 1.
A baseline file that cannot be read exits 2 before anything compiles.

Since the lint extraction (the 2026-07-18 cut-lint-command design note (removed)), every
pre-toolchain check (steps 2-10 below) lives in
`src/lucille/mock/engine/checks.py::run_static_checks` and runs **before**
`ensure_toolchain()` — a bad `.cut`/`.cbl` fails fast with the real problem
even when Docker is down. `run` and `lint` share this function so they can
never disagree about what refuses.
Copybooks are expanded with `preserve_source_locations=True`
(`StaticCheckResult.source_location_map`), and every `refused (...)`
problem and note has its `line N` rewritten by
`checks.source_line_relabeler` to the line of the `.cbl` the user has
open, or `line M of CPY.CPY` for a statement a copybook brought in
(issue #241: a WORKING-STORAGE COPY shifted every refusal's line).
`.cut line N` is left alone. `generate`/`export`'s STOP RUN/GOBACK and
unmockable-site warnings (`_report_unsupported_boundaries`) are relabeled
the same way.

Flags beyond the pipeline inputs:

- Every output-file flag (`--junit-xml`, `--json-report`,
  `--coverage-json`, `--coverage-out`, `--trace-json`, and `export`/
  `generate`/`mutate`'s output) is written by `_write_report_file`, which
  creates missing parent directories first (issue #257: `--junit-xml
  reports/junit.xml` in a fresh checkout wrote nothing) and prints a write
  that still fails on stderr. The exit code still follows the test
  outcome, not the report write.
- `--junit-xml PATH` — write `format_junit_xml(...)` there after a run that
  reaches execution. Each `<testcase>` carries `classname="<suite name>"`.
  A refusal or a compile failure (steps 5b/10 and 15 below) also writes
  this file when the flag is given, via `_write_failure_reports`: one
  synthetic `<testcase>` standing in for the whole run, its `<failure>`
  text carrying the refusal reasons or the compiler's stderr. Before this
  (carried-over open item, 2026-08-10 framework audit), those two exit
  paths left the target untouched, so a CI pipeline that always publishes
  whatever the configured path holds saw "no test results found" instead
  of a visible failure.
- `--json-report PATH` — write `report.json_report`'s machine-readable run
  report: per-case status (`passed`/`failed`/`crashed`/`not_run`), `.cut`
  line numbers for cases and failing EXPECT/VERIFY directives,
  expected/actual split into fields, tags. Built for editor integrations
  (the VS Code extension). Same refusal/compile-failure synthesis as
  `--junit-xml` above applies here too.
- `--timeout S` (default 30) — `run_binary`'s execution timeout in
  seconds, mirroring `mutate`'s own `--timeout`; previously only `mutate`
  could shorten or lengthen the bound a hung mocked CALL is killed by. The
  help text now points at the fix for that hang: `MOCK CALL "X" ROWS (
  ... ) TERMINAL ( ... )`, so the calls after the last row end the loop.
  Values below 1 are refused on run / mutate / report (`_timeout_seconds`,
  issue #306): coreutils `timeout 0` turns the container-side kill off, so
  a hung binary outlived its `docker exec` as an orphan. `run_binary`
  also clamps to at least 1 second for any other caller.
- `--case NAME` (repeatable) / `--tag TAG` (repeatable) — run only the named
  or tagged TESTCASEs (union when both given). Selection happens in
  `run_static_checks` before any per-case refusal check, so a refused
  sibling case no longer blocks running a clean one. An unknown name is a
  static problem listing what is available; tags are a union, so a suite
  is refused for `--tag` only when it carries none of the requested tags
  (`--tag a --tag b` on a suite with only `a` runs its `a` cases). The
  suite still runs as ONE compile + binary — just with only the selected
  cases spliced in. In directory mode (no program/--cut, or a program with
  several suites) `_directory_selections` parses every suite first, like
  `pytest -m`: a suite with no selected case is skipped (`skipped: no
  selected TESTCASE`, no report file written, exit code untouched), each
  run suite is passed only the selectors it matches, and only a selector
  that matches nothing in ANY suite is an error (exit 1). A suite that
  does not parse is left in, so its run reports the parse error. Before
  (issue #254) every suite got the selectors unchanged, a suite without
  the tag was refused, the run exited 1 and its JUnit file got a
  synthetic failure.
- `--coverage` — the console report leads with the ORIGINAL `.cbl`'s own
  percentage and lists its own uncovered lines by their original line
  numbers; the instrumented sandbox copy's higher number (it counts
  lucille mock's injected dispatch/driver lines) follows on one labelled
  line. Before 2026-09-04 only the instrumented figure was printed and the
  meaningful one lived solely in `--coverage-json`, so the number most
  people read was the less useful one. See [coverage](coverage.md).
- `--coverage-json PATH` (implies `--coverage`) — write machine-readable
  coverage remapped onto the ORIGINAL `.cbl`'s line numbers via
  `report.coverage.map_coverage_to_original` (difflib alignment
  instrumented -> normalized -> original; splicer-inserted lines are
  excluded, so it answers "which of MY lines ran"). Both `original` and
  `instrumented` carry their own `percentage`.
- `--coverage-fail-under PERCENT` (implies `--coverage`) — exit 1 when the
  ORIGINAL program's coverage is below `PERCENT`: the `run` counterpart of
  `mutate --fail-under`, so coverage can be CI-gated the same way mutation
  score already could. Folded into the command's final exit-code decision
  (so `--trace` still prints), and a failed `gcov` pass fails the gate
  rather than silently satisfying it.
- `--trace` / `--trace-json PATH` — replay ONE test case's execution: the
  path it took through the original `.cbl` plus the mocks that fired in
  order. `--trace-json` implies `--trace` (the same relationship
  `--coverage-json` has to `--coverage`). **Refuses unless exactly one
  `--case` is selected and no `--tag`** — the suite runs as a single
  binary and the trace file is a separate stream from stdout carrying no
  case markers, so an unscoped trace cannot be attributed to one case.
  That refusal fires before `run_static_checks` and before
  `ensure_toolchain()`. Composes two channels: the executed path from
  GnuCOBOL's trace file, and the mock timeline from stdout — see
  [report](report.md) and the 2026-07-21 debug-trace design note (removed).
- `--record-expectations` — golden/characterization mode: run the suite,
  capture the real runtime value behind every `*> STUB EXPECT <name>`
  comment in the `.cut` file (see [dsl](dsl.md)), and rewrite the file in
  place with those stubs turned into real `EXPECT` lines. Best-effort and
  cumulative (a `recorded N, skipped M` summary prints, with a reason per
  skip); never touches a line that isn't a stub comment (a hand-written or
  previously-recorded `EXPECT` is never overwritten -- structurally, not by
  a tracked flag); never rewrites the file at all if nothing was recorded;
  does not change the run's exit code. Composes freely with
  `--case`/`--tag` (only stubs inside a selected case can record anything)
  and with every other flag above. See [analysis](analysis.md),
  [splicer](splicer.md), [report](report.md), and
  the 2026-08-04 record-expectations design note (removed) for the full design.
  Since 2026-12-04 it also records call counts: each
  `*> VERIFY <mock> WAS CALLED <count not exact ...>` comment becomes
  `VERIFY <mock> WAS CALLED n TIMES` with the count of the run
  (`_RunFlow._count_targets`, `record_rewrite.count_targets` /
  `recorded_counts`; one more summary line says how many). For an online
  program this, with the sent-field stubs of [dsl](dsl.md), is what makes
  `init` write checks at all.
  Value rendering is PICTURE-aware for plain numeric items (2026-09-27,
  `dsl.pictures.field_pictures` / `numeric_scale`): under
  `-std=mvs` GnuCOBOL DISPLAYs a signed item with a separate sign
  (`005+`, `00350-`, `+00007` for COMP/COMP-3) and drops an implied
  decimal point (`00350` for 2.50 in `9(3)V99`). Rendered by text shape
  alone those became `"005+"` or a bare, 100x-too-large `00350` -- goldens
  that failed the very next run, so `init`'s scaffold failed out of the box
  on `invupdt`/`ordrproc`/`raterte`. The PICTURE comes from the program's
  own data items (subscripts stripped) and, for a synthesized `UT-CAP-`
  target, from its capture source; anything without one (alphanumeric,
  numeric-edited, unresolved) keeps the old text-shape rule. A group item
  renders as alphanumeric and a stub on a `P`-scaled item is skipped
  (issue #194). The file is read without newline translation and written
  with `newline=""`, `rewrite_cut_text` joining with the file's own
  newline, so a CRLF `.cut` stays CRLF (issue #199, the same fix
  `generate --fill` already had).
- `--keep-sandbox` — never delete the sandbox directory; its path is
  printed at the start of the run for inspection.
- `--verbose` — on compile failure, print the path to the instrumented
  source. Implementation detail: this also forces sandbox retention through
  the context manager (the printed path must still exist when the user
  reads it — deliberately, and covered by an integration test), but the
  CLI explicitly removes the sandbox afterwards when the run got past
  compilation, so plain `--verbose` leaves no cruft on success. Since
  2026-08-10 (audit finding F10) that removal is a `try/finally` around
  just the `run_binary`/`run_gcov` phase, not the compile-failure branch
  above — an exception there prints no path pointing at the sandbox (unlike
  a compile failure), so it used to leak permanently instead of ever being
  found. A bare statement placed after the `with` block only ran on that
  phase's normal completion. See [runtime](runtime.md)'s Sandbox model
  section.

Flow (`_cmd_run`), in strict order (each step's ordering is load-bearing):

0. `_check_input_files("lu mock run", program, cut)` — both paths must
   exist; each missing one prints a clean `lu mock run: no such file:`
   line and the command exits 1 **before** `ensure_toolchain()` runs, so a
   typo'd path never pays for (or tracebacks after) a multi-minute image
   build.
1. `docker_toolchain.ensure_toolchain()` — brings the container up if needed
   (so `lu mock setup` is optional before `run`); also recreates the
   container when its image tag is stale (see [runtime](runtime.md)).
   `DockerNotAvailableError` -> print and exit 1.
2. Read `program`, apply `--copybook-path` expansion same as `generate`
   (`run_static_checks` wraps this in try/except too, since 2026-08-10,
   audit finding F6 — shared by `run`/`lint`/`debug`/`export`/`mutate`, so
   this one guard covers all five instead of each needing its own).
   `check_expansion_warnings(expansion)` refuses (EXPANSION_WARNING, exit 1)
   on a lossy copybook decode before the corrupted text is ever parsed.
   Under `SOURCE-COMPUTER ... [WITH] DEBUGGING MODE` (read only from that
   paragraph's entry, across lines, literals / D lines / columns 73-80
   ignored, #497),
   `debugging_lines.activate_debugging_lines` then turns every column-7
   `D` line into a code line (indicator -> space, no line moves), as the
   compiler reads them: the AST, the gates and the compiled sandbox all see
   them (issue #274; before it cobc compiled them as comments and a D-line
   boundary went ungated). `generate`/`fixtures`/`collect --boundaries`
   and `report` do the same before their own `parse_cobol`. lucille.toml's
   `project.debug_lines` is not read.
3. `parse_cobol` -> `check_whole_program_scoped(result)` refusals
   (PARSE_ERROR on a failed parse, PARSE_WARNING per `ParseResult.warnings`
   entry — dropped statements on an otherwise "clean" parse) are printed
   and any of them exits 1. A warning provably confined to one paragraph's
   own body is *held back* here and resolved in step 5b instead (see
   [analysis](analysis.md)).
4. `check_unresolved_copybooks_scoped(raw_source, ast)` — same refusal gate
   as `generate`, except a paragraph-local COPY with a verified own-lines
   span is held back for step 5b too.
5. Parse the `.cut` file: `parse_cut(cut_path.read_text())` -> `suite`.
   `CutParseError` is caught and printed as
   `lu mock run: invalid .cut file <path>: <line-numbered message>`,
   exit 1 — never a raw traceback.
5b. Held-back paragraph-scoped refusals resolve against
   `union_executed_paragraphs(ast, suite)` — the union of every SELECTED
   case's reachable set, GO TO fall-through closed; `None` (untrustable)
   refuses everything held back. Refused -> printed, exit 1. Waived -> one
   `StaticCheckResult.notes` transparency line each (printed with the
   command prefix), and a waived COPY's span is commented out of `lines`
   in step 6 so cobc never sees an unresolvable COPY.
6. `analyze(result.ast)` -> `surface`; normalize source to `lines`.
7. **`annotate_nested_sites` must run before any refusal check or splice looks
   at nested sites** (explicit comment in source) — unannotated nested sites
   are treated as refused by construction, so annotating late would produce
   false refusals.
8. `check_nested_exec(surface)` refusal gate.
9. `transform_data_division_exec(lines)` is called here **only to pre-check**
   refusal reasons (`SQLCA` synthesis issues) — the returned transformed lines
   are discarded (`_, data_exec_reasons = ...`). The actual transform is
   re-run *after* splicing, because it inserts/removes lines, which would
   otherwise shift the AST-derived statement spans the splicer depends on.
   This double-call-with-discard is the key non-obvious sequencing trap in
   this file.
10. `analyze_file_status_fields(result.ast)` -> `file_status_fields` (an
    ENVIRONMENT DIVISION FILE-CONTROL walk, separate from `analyze()`),
    then `check_test_case(surface, result.ast, case, file_status_fields)`
    for every case in the suite — any refusal sets `refused = True`; all
    cases are checked before exiting (so a user sees every problem in one
    run), then exit 1 if any fired. See [analysis](analysis.md). Every
    refusal exit in `_cmd_run` (this step and every earlier one) calls
    `_write_failure_reports(args, "run", <suite name or "">, <joined
    problems>, cut_suite=..., cut_file=..., program_file=...)` before
    returning 1 — see the `--junit-xml`/`--json-report` bullets above. The
    three keyword arguments (issue #204, 2026-10-16; also passed on the
    compile-failure exit) keep the JSON report's `cutFile`, `programFile`
    and `suite.line` populated, and list the suite's cases as `not_run`.
11. `collect_boundaries(result.ast)`, `TallyRegistry(suite)`,
    `find_terminator_plans(...)`, `find_flow_mock_plans(...)`,
    `splice_program(lines, boundaries, surface, suite, registry,
    terminator_plans, flow_plans, file_status_fields)` — the actual source
    rewrite (`file_status_fields` flows through to
    `injector.build_site_dispatch`'s default-success/override status MOVE,
    see [splicer](splicer.md)). Then `transform_data_division_exec(lines)`
    runs for real (its output is kept this time).
12. `reset_move_lines(result.ast)` + `build_driver(suite, reset_lines,
    registry, record_targets)` build the test-driver artifact
    (WORKING-STORAGE fields + PROCEDURE DIVISION statements for the
    harness). `--record-expectations` only: immediately before this call,
    `cut_path.read_text()` + `dsl.stub_expectations.scan_stub_expectations(cut_text,
    suite)` scan for `*> STUB EXPECT` comments against the POST-filter
    `suite` (`--case`/`--tag` already applied above), grouped into
    `record_targets: dict[case_index, list[data_name]]` and passed through
    here -- omitted (`{}`) entirely when the flag isn't set, so ordinary
    `run` is unaffected. See [analysis](analysis.md), [splicer](splicer.md),
    and the 2026-08-04 record-expectations design note (removed).
13. `insert_driver(lines, artifact)` splices the driver in: WORKING-STORAGE
    additions go immediately after the `WORKING-STORAGE SECTION` header line;
    procedure lines go after the `PROCEDURE DIVISION` header's period
    (the header's first line, or the later line a wrapped header ends on:
    `PROCEDURE DIVISION` / `USING LK-A.` once had the driver spliced into
    it, TPCTBIT1, 2026-10-27; first occurrence only — both insertions are
    one-shot via `inserted_ws`/`inserted_proc` flags).
    When the first code line after the PROCEDURE DIVISION header is a
    statement rather than a paragraph/SECTION header (an unnamed main
    line), `_starts_unnamed_code` has a `UT-ORIGINAL-ENTRY.` header
    inserted before it, so that code is a paragraph nothing performs
    instead of more sentences of the last `UT-TESTCASE-<n>` paragraph
    (issue #264: it ran after the last case and its STOP RUN hid
    SUMMARY). The check looks at the code after the header's period.
    The parsed program carries the same name (#385):
    `analysis/flow_targets.name_unnamed_main_line`, run by
    `normalize_flow_targets` after every parse, renames lucille cobol's
    leading `""` paragraph (outside any SECTION, holding more than ENTRY
    statements) to `ORIGINAL_ENTRY_PARAGRAPH`, so lint, reachability and
    `generate` / `init` treat it as an ordinary paragraph and a case can
    `PERFORM UT-ORIGINAL-ENTRY`.
14. Write the instrumented source into a fresh `sandbox_dir(root=docker_toolchain.WORK_ROOT)`
    as `<program-stem>.cbl` (LF newlines forced via `newline="\n"`).
15. `docker_toolchain.compile_source(...)` — on failure, print stderr,
    write `--junit-xml`/`--json-report` via `_write_failure_reports` (same
    as a static refusal, `reason=compiled.stderr`), and exit 1.
16. `docker_toolchain.run_binary(compiled.binary_path, timeout_seconds=args.timeout)`
    — executes inside the container.
17. `parse_stdout(executed.stdout)` -> `suite_result`. The binary's exit
    code is translated into `crash_detail` evidence for the formatters:
    exit 124 (TIMEOUT_EXIT_CODE) -> `"binary timed out (exit 124); see
    stderr below"`; any other nonzero exit -> `"binary exited with code
    <n>"`; exit 0 with a crashed case -> `CLEAN_EXIT_CRASH_DETAIL` (the
    STOP RUN hypothesis plus a GO TO out of the PERFORMed range, issue
    #238); exit 0 otherwise -> `None`.
    `format_console(suite_result, crash_detail=...)` is printed always;
    then, if `executed.stderr` is non-empty, it is printed under a
    `lu mock run: binary stderr:` header — this is how run_binary's
    exit-124 infinite-loop hint and libcob runtime aborts reach the user.
    `format_junit_xml(suite_result, crash_detail=...)` is written to
    `--junit-xml` if given. `--record-expectations` only: right after the
    stderr print, `record_rewrite.build_recording_report(stub_scan,
    suite_result)` then `rewrite_cut_text(cut_text, recording)` -- if the
    result isn't `None` (something was actually recorded), it's written
    back to `cut_path` and a `recorded N, skipped M` summary (with a
    reason per skip) is printed. See [report](report.md).
18. Exit 0 only if `suite_result.all_passed` **and** `executed.exit_code
    == 0` — a nonzero binary exit after the SUMMARY line still fails the
    run. When every case passed but no SUMMARY line was printed
    (`tests_run == 0`), `run` says so before exiting 1, rather than
    failing silently under an all-PASS report (issue #264). **Unaffected by `--record-expectations`** — recording outcomes
    never change this; see the design doc's "Best-effort, cumulative
    reporting" section for why.

## `lu mock debug <program> --cut PATH --case NAME --dap-stdio [--copybook-path DIR ...]`

Starts an interactive Debug Adapter Protocol (DAP) session for a single
test case — breakpoints, stepping, a synthesized COBOL call stack, and
read-only variable inspection. See
the 2026-07-22 dap-debugger design note (removed) and
design/mock/archive/plans/2026-07-22-dap-debugger-cli.md for the full design
and empirical basis (both were verified against a real container, not
just planned).

Unlike `run`'s trace/coverage flags, this is a real subcommand: a DAP
server is a fundamentally different, long-running mode, not "the same
pipeline plus an artifact." `--dap-stdio` is required — there is no
useful human-facing terminal mode for a DAP session, so `_cmd_debug`
refuses with a message pointing at the VS Code extension if it's absent.
Exactly one `--case` is required (same structural reason as `--trace`:
the suite compiles and runs as one binary, one execution stream).

`_cmd_debug` runs the same static-checks → splice pipeline as `_cmd_run`
(with `trace=False` always), then diverges: instead of `run_binary`, it
compiles with `compile_source(debug=True)` (`-g`) inside a `launch_session`
closure and hands that closure to a `DapAdapter`
(`src/lucille/mock/debug/adapter.py`) that speaks DAP JSON over stdio until the
client disconnects. The sandbox stays alive for the whole session (a
long-lived conversation), torn down only once `adapter.run()` returns.

`src/lucille/mock/debug/` modules, each independently unit-tested against real
captured MI transcripts and end-to-end tested against a live container
(`tests/mock/integration/test_debug.py`):

- `gdb_session.py` — owns the long-lived `docker exec -i gdb
  --interpreter=mi2` subprocess; parses MI records (including treating any
  untagged line as the debuggee's own stdout); breakpoints; run/continue/
  step with the coalescing loop one COBOL statement's marker/body `#line`
  pair requires; `resolve_address` (temporary breakpoint insert/delete) for
  resolving a raw code address. `step`'s coalescing predicate requires
  being back in the instrumented `.cbl` file AND (when an
  `is_visible_line` callable is given, as `adapter.py` always does) the
  stopped line having an original-source counterpart — otherwise it keeps
  coalescing through splicer-inserted mock/driver statements (MOCK DLI
  bodies, test-case dispatch, tally/VERIFY checks), which live in the same
  instrumented file but have no original-line mapping. Without this, `next`
  could stop on one of those, and since the DAP layer can't show a line for
  it, the position displayed in the client froze across repeated Step Over
  clicks — indistinguishable from an infinite loop even though the program
  was progressing normally (see `log.md`).
  `send`/`_read_until_stopped`'s `readline()` is bounded to 30s since
  2026-08-10 (audit finding F4) — a debuggee stuck in an infinite loop
  produces no further MI record and gdb itself never reports it, and an
  unbounded blocking read there used to wedge the whole DAP adapter
  forever with no way for the client to even send `disconnect`. Bounded
  with a one-shot daemon thread per read (Windows pipe handles support no
  portable non-blocking/`select()`-based timeout), raising the existing
  `GdbSessionClosedError` on expiry. `decode_c_escape` (shared with
  `variable_map.py` below) handles gdb's octal byte-escape (`\NNN`) as
  well as the named ones (`\n \t \\ \"`) since 2026-08-10 (audit finding
  F15) — a non-printable byte with no named form used to decode as the
  literal digit characters instead of the single byte gdb meant.
  `runtime.start_gdb_session`'s `subprocess.Popen` now sets
  `encoding="utf-8", errors="replace"` (audit finding F5) so a
  garbage/non-UTF-8 byte from the debuggee's own output degrades that one
  line instead of raising `UnicodeDecodeError` and crashing the whole
  session.
- `line_map.py` — bidirectional original ↔ instrumented line mapping,
  built on `report/coverage.py`'s existing (one-directional)
  `build_original_line_map`.
- `variable_map.py` — COBOL name ↔ gdb expression, from the compiler's own
  `<name>.c.l.h` comment table (not gdb symbols, which don't exist for
  COBOL names, and not a byte-offset decoder). Decodes packed-decimal
  (COMP-3) and binary (COMP) values via GnuCOBOL's own `cob_field_attr`
  type/digits/scale/flags, read live via MI. Round 6 (2026-09-28, checked
  against a real `-std=mvs` compile): an even-digit COMP-3 has its pad
  nibble in FRONT (`S9(4)` 1234 = `01 23 4C`, was shown `0123`); a signed
  DISPLAY item's sign is overpunched (`-123` = `12s`, was shown `12`) or
  separate (`SIGN ... SEPARATE`); COMP-5 is host (little-endian) order,
  told apart from big-endian COMP by `COB_FLAG_BINARY_SWAP` (was `-257`
  for `-2`). Issue #207: a numeric-edited item (type 0x24) shows its
  storage as text (`-  5.50`), like alphanumeric; COMP-1/COMP-2 (0x13/
  0x14, and a `b_NN`-only one through `BufferLayout`) unpack as host-order
  IEEE 754, a single at its shortest round-tripping precision (`0.1`, not
  `0.100000001`); any other type code shows `<unsupported type 0xNN>`
  instead of gdb's whole `cob_field` struct with its pointers. The table keeps the declaration's own spelling, so
  `evaluate` (hover/watch) falls back to a case-insensitive match. `_unquote_c_string` shares
  `gdb_session.py`'s `decode_c_escape` (see F15 above).
- `call_stack.py` — synthesizes the COBOL paragraph/section call stack
  from GnuCOBOL's internal `frame_stack`, since gdb's own backtrace is
  always exactly one frame (`PERFORM` is a computed-goto, not a real C
  call). `frame_stack[0]` is a sentinel, not a real caller — see the
  design doc's Empirical basis for why. `ParagraphIndex.build(ast,
  to_original)` maps each paragraph/section start from the AST's
  (copybook-expanded) lines to the original `.cbl`'s, the coordinates it is
  queried in; `_cmd_debug` passes `build_original_line_map(normalized,
  normalized, original)` (issue #256: a WORKING-STORAGE COPY shifted every
  frame's paragraph name). `synthesize_stack`'s per-frame
  walk over `frame_stack[1..depth]` catches `GdbCommandError` on any one
  frame and skips it (`continue`) since 2026-08-10 (audit finding F14) —
  previously one unresolvable frame (gdb refusing the evaluate/
  resolve_address for it) failed the entire `stackTrace` request instead
  of just omitting that frame.
- `adapter.py` — the DAP server: `Content-Length`-framed JSON over
  injectable streams, `initialize`/`launch`/`setBreakpoints`/
  `configurationDone`/`threads`/`stackTrace`/`scopes`/`variables`/
  `evaluate`/`continue`/`next`/`stepIn`/`stepOut`/`disconnect`. `evaluate`
  backs the client's Watch panel, hover-inspect, and Debug Console — all
  three send the same DAP request — but only resolves plain COBOL
  identifiers already in `variable_table` (the same lookup `variables`
  uses); arithmetic/member-access expressions fail cleanly, not silently.
  Data items the program declares but cobc gave no C local in the
  `.c.l.h` (`DebugSession.unavailable`, from `variable_map.
  declared_data_names` / `unavailable_names`) are listed after the
  readable ones with the value `<unavailable: not materialized by cobc>`,
  and `evaluate` answers the same for them (issue #156). Items cobc
  declared only as a `b_NN` buffer are still read (issue #168 covers how).
  An item gdb cannot read at this stop no longer fails the whole
  `variables`/`evaluate` response (issue #318, `_read_display_value`): it
  shows `UNREADABLE_VALUE` (`<unavailable: storage not bound at this
  point>`), which is also what a field with a NULL `.data` (a
  LOCAL-STORAGE item before cobc binds it) reads as. LOCAL-STORAGE is not
  yet read through `cob_local_ptr`. An EXTERNAL item's `b_NN` is a
  pointer; gdb's `0x... "text"` printing is reduced to the text.
  The numeric decoders place the decimal point through `_place_point`,
  which honours P scaling (issue #295): a negative cobc scale multiplies
  (`9(3)PPP` storing 637 is 637000), and a scale larger than the stored
  digits left-pads (`VPP99` storing 12 is 0.0012).
  `_handle_launch` closes any prior `self._session` and resets
  `self._breakpoint_numbers` before creating a new one (audit finding
  F16) — a second `launch` on one adapter (a client retry, or a bug) used
  to leak the first gdb session's process into the shared container and
  hand out breakpoint numbers that pointed at a session already gone.
  `read_dap_message`'s `Content-Length` header parse raises the new
  `DapFramingError` on a non-integer value instead of an unhandled
  `ValueError` (audit finding F17); `run()` catches it, fires
  `_on_output`, and shuts down cleanly, rather than crashing the whole
  adapter process on one malformed frame.
  `setBreakpoints` is matched by source path (2026-10-09):
  `DebugSession.original_file` (set by `_cmd_debug` to the program path)
  is the only file `line_map` covers, so a request for any other source —
  a copybook, a same-named file elsewhere — answers every breakpoint
  `verified: false` with a message and inserts nothing in gdb.
  `_is_same_source` compares resolved absolute paths, or a relative
  client path against the program path's trailing components. Before,
  line N of a copybook became a live breakpoint on line N of the
  program. `stackTrace` frames fall back to `original_file` when no
  breakpoint has been set in the program.
  A verified breakpoint reports the line gdb actually bound it to
  (2026-10-14, `_bound_original_line`): gdb moves a breakpoint on a line
  with no code of its own (`ELSE`, `END-IF`, a statement's second line)
  to the next line that has some, and the program stops there. The
  `bkpt` record's `line` is mapped back through `line_map`; the
  requested line is kept only when the bound line is splicer-inserted
  code with no original counterpart.

Not yet verified (flagged in the design doc, not blocking v1): group
items, `OCCURS` tables, `REDEFINES` in `variable_map.py`; deeper
`PERFORM`/`PERFORM THRU`/`GO TO` control flow in `call_stack.py`.

## `lu mock mutate <program> --cut PATH [--copybook-path DIR ...] [--list] [--timeout S] [--jobs N] [--no-coverage-gate] [--json-report PATH] [--fail-under PCT]`

Mutation testing (see the 2026-07-29 mutation-testing design note (removed)).
`--list` prints the generated mutants and exits — pure
`mutation.operators`, no Docker. `mutation.operators`' verb/scope/
condition/deletable-verb regexes match on COBOL-word boundaries via a
shared `_cobol_word()` helper (negative lookaround treating `-` as part
of the identifier, not a boundary) instead of plain `\b` (audit finding
F8, 2026-08-10) — `\bREAD\b` used to match inside `WS-READ-COUNT` and
generate mutants that were never real READ statements at all. **The same
helper now covers the arithmetic patterns too** (`_ADD_TO`,
`_SUBTRACT_FROM`, `_MULTIPLY_BY`, `_DIVIDE_INTO`, `_MOVE_INT`), which F8
missed: `\bADD\b` matched inside `GRP-FOR-ADD-CORR-R` and rewrote an
ordinary `MOVE` into `MOVE GRP-FOR-SUBTRACT-CORR-R FROM ...`.

`DIVIDE..INTO -> MULTIPLY..BY` is skipped when the statement (this line
or a later line of it, `_statement_tail`) has a `REMAINDER` phrase:
`MULTIPLY ... REMAINDER` is a cobc syntax error, so that mutant was a
stillborn every time (2026-09-28).

The swap also carries the statement's own scope terminator (#234):
`_scope_terminator` finds the `END-<verb>` that closes it (a nested
same-verb statement opens a level its own terminator closes; a period ends
the search). On the mutated line it is rewritten with the verb
(`SUBTRACT ... END-SUBTRACT`); on a later line the site is skipped, since a
single-line mutant cannot touch it and `SUBTRACT ... END-ADD` never compiles.

Three further stillborn classes closed on 2026-09-04, all in
`mutation.operators` ("Column discipline" in the removed 2026-07-29
mutation-testing design note):
**every rewrite goes through `_rewrite_code`**, which edits strictly
inside columns 1-72 and re-pins the identification area at column 73
rather than letting the edit carry it along — `normalize_fixed_format`
slices columns 8-72, so a growing swap (`ADD..TO` → `SUBTRACT..FROM`,
+7) used to lose its own tail and a shrinking one (−7, or `>=` → `>`)
used to drag `NC1014.2` back into the program text. It buys the columns
a longer verb needs from interior space runs (never the indent — that
decides Area A vs Area B — and never inside a literal) and drops the
mutant when it cannot. **`stmt-delete` now requires the statement to end
on its own line** (trailing period, or a next code line opening
something new; a line trailing off in `TO`/`FROM`/`=` is always
refused): replacing the head of a multi-line statement with `CONTINUE`
strands its own tail, or an `END-ADD` that binds to the deleted verb.
**Continuation lines (indicator `-`) are skipped** and **`PROCEDURE
DIVISION` state resets at `END PROGRAM`** so a second program's DATA
DIVISION is not mutated. Measured over a 542-file corpus: 12.2% of
generated mutants were defective before this (8.9% verified to compile
something other than what their report line described, by running each
through the pipeline's own `normalize_fixed_format`), none after. **`stmt-delete` reads columns 8-72**
(the verb check, the follower check, and the rewrite, which keeps
columns 1-7 verbatim): with a sequence number in columns 1-6 it used to
generate no deletion mutants at all. A bare `NAME.` follower counts as a
paragraph header only in Area A (columns 8-11): in Area B it is the
statement's last operand (`MOVE 1 TO WS-A` / `WS-B.`), and deleting the
head used to strand it -- a compile stillborn (2026-10-10). A compile
stillborn's detail is cobc's first `error:` message
(`runner._compile_error_detail`), not its `<path>: in paragraph 'X':`
context line. Still open: `stmt-delete` on a line holding two
statements deletes both (over-strong, not stillborn), and `stillborn`
still lumps refusal-gate rejections in with compile errors.

A real run baseline-checks the suite
(an empty baseline, one with no passing case, or one where a case crashed
aborts with exit 1: every verdict would be noise; since 2026-10-25 a
baseline whose failing cases only failed an EXPECT/VERIFY is scored
against its passing cases instead -- `SuiteRun.failing_cases`,
`runner._classify_without`, `MutationOutcome.excluded_cases` /
`excludedCases` in the JSON, and a sentence in `report`'s mutation step;
a mutant that cuts the run short of the baseline's cases is killed),
then for each mutant patches one original line and re-runs the exact
`run` pipeline (static checks → splice → compile → run) in its own
sandbox, classifying `killed` / `survived` / `timeout` (counts as a
kill; default 15 s) / `stillborn` (refusal or compile error — excluded
from the score) via `mutation.runner._classify_execution` (audit finding
F28, 2026-08-10) — this now checks `suite_result.duplicate_case_starts`,
orphan `CASE FAIL`s, and a zero-cases-run stdout before falling back to a
bare "binary exited N" message, instead of citing the exit code even when
it was 0 and the real cause was one of those three. Console output
streams one line per mutant, then lists
survivors with a `-`/`+` diff, then breaks the stillborn mutants down by
WHY they were stillborn -- `checks` (a lu mock static gate rejected the
mutated program before any compiler ran, often an equivalent mutant) vs
`compile` (GnuCOBOL rejected it, so that line was never probed at all) --
and finally the score (killed+timeouts over scored). That breakdown exists
because stillborns are excluded from the score entirely: without it, a line
whose every mutant failed to compile is indistinguishable from a line with
no mutants, and a real gap the engine could not probe hides behind a
clean-looking number. The two names are `SuiteRun.phase`'s own values,
carried straight onto `MutantResult.stillborn_reason` rather than
re-derived afterwards by pattern-matching the raw `detail` line.

**Toolchain failures are never scored (issue #347, 2026-10-22).** A
container that died mid-run used to leave its mutants classified by
whatever the dead `docker exec` happened to return (a compile failure read
as `stillborn`, an empty run as a kill or a survivor), so the score moved
by a number that was Docker's, not the suite's. `_run_suite_once` now
returns status `error` when a compile fails or a run ends in anything but
a green run or a case's own assertion failure
(`_verdict_is_the_programs`) AND the toolchain is at fault: docker CLI
error text on stderr (`docker_toolchain.docker_failure_line`), or a
read-only `docker inspect` saying the container is gone or stopped
(`docker_toolchain.toolchain_failure`). `_run_one_mutant` restarts the
toolchain (`ensure_toolchain`) and retries such a mutant once; a second
`error` becomes `MutantResult.status == "error"`: excluded from the score,
listed in the console, `totals.errors` and `complete: false` in the JSON,
and `mutate` exits 1 on an incomplete outcome whatever `--fail-under` says.
`report` never passes the threshold on an incomplete score and says so in
the step summary and the summary tile. A baseline `error` aborts with a
message blaming Docker, not the suite. Two faults leave the container up
afterwards, so the inspect alone missed them and scored a kill
(2026-10-25): `_run_suite_once` reads `docker_toolchain.container_identity()`
(ID + StartedAt) before the compile and `_run_fault` compares it after a
run with no verdict of its own -- a change means another `--jobs` worker
restarted the container mid-run; and exit 137 (`SIGKILL_EXIT_CODE`) before
the deadline is the out-of-memory killer in the shared `--memory 1g`
container, whose INCOMPLETE line then says to re-run with `--jobs 1`. A 137
after the deadline is `timeout -k` escalating, classified `timeout`.

**Equivalent mutants (issue #349, 2026-10-22).** `mutation/equivalence.py`'s
`equivalence_reason(mutant, original_lines, ast)` proves two shapes
cannot change the program, and `runner._equivalent_mutants` (one extra
`run_static_checks` pass, for the data-item facts) marks them
`status == "equivalent"`, `ran=False`, before anything is built: a
`stmt-delete` of a MOVE / `SET <88> TO TRUE` / INITIALIZE whose every
target (or an enclosing group) the next code line overwrites in full with
a literal MOVE or a `SET <88> TO TRUE` (88 owners resolved from the
parent's `ConditionNameItem` children), and an `arith-verb-swap` of
`ADD/SUBTRACT n` on an unsigned, non-edited zoned or packed numeric field
(not binary: GnuCOBOL wraps `0 - 5` in a `PIC 9(4) COMP` to 65531) the previous
code line zeroes (`MOVE ZERO/0 TO f`, `INITIALIZE f`). Both statements
must be single-line and complete, operands plain names or literals, and a
statement ending a sentence it did not start (its period may close an IF)
disqualifies. Excluded from the score like stillborns, listed in the
console with the reason, `totals.equivalent` in the JSON, and named in the
report's mutation step. This complements the zero-baseline hint below,
which covers the swap when the zero comes from the test data rather than
the program.

**Declared equivalent mutants (2026-10-25).** For what no static proof
covers, `mutation/declared.py` reads `<cut stem>.equivalent.json` beside
the `.cut` (committed with the suite, deliberately not under
`.lucille/`, which `clean` empties): entries name a mutant by `operator`
plus `original` statement text (columns 8-72, whitespace and case
collapsed, so a moved line keeps its entry) and/or `line`, optionally
`mutated`, and require a `reason`. `runner._declared_equivalents` marks
each match `equivalent` with detail `declared equivalent: <reason>`
before anything is built; ignored entries (no reason, no target, bad
JSON) and entries matching no mutant come back as `notes`. The file's
hash is part of `report/artifacts.fingerprint`, so a saved mutation
result is not reused across an edit to it. When survivors carry the
zero-baseline hint below, the console ends with a ready `equivalent.json`
body for them (`report._declaration_snippet`), every `reason` left empty:
it declares nothing until a reviewer says why the program never reaches
the field with a non-zero value (the first-reject counters of the
2026-10-25 field run). Not proven automatically: a case that seeds the
field, a second reject, or a second PERFORM in a multi-call case kills
such a mutant.

**Zero-baseline hints (2026-10-04).** An `ADD..TO <-> SUBTRACT..FROM`
swap on an unsigned numeric field that every case starts at zero is
indistinguishable from the original (0 + n and 0 - n both store n), so it
survives however good the assertions are. After the kill loop,
`runner._attach_zero_baseline_hints` re-runs `run_static_checks` once and
`mutation.zero_baseline.zero_baseline_hint` sets `MutantResult.hint` on
each *built* survivor where every receiving name on the mutated line is an
unsigned, non-edited, non-OCCURS, non-binary WORKING-STORAGE/LOCAL-STORAGE item whose
reset value is zero (VALUE zero, or no VALUE -- `splicer/reset.py`'s
default) and no test case writes it (setup MOVE, mock ROWS/TERMINAL, `TO
<name>` in a mock body). GIVING forms are skipped. Since 2026-10-09 at
least one receiving name must also be *observed* (`_is_observed`): an
EXPECT names it or a group holding it, or `lucille.cobol.analysis.xref`
finds it read by a statement other than its own ADD/SUBTRACT update and
DISPLAY (MOVE, condition, CALL argument, ...). A counter that is only
incremented and DISPLAYed is a missing assertion first -- seeding alone
would not kill it -- so it gets no hint and `lu mock report` files it as
`missing-assertion`; it used to be labelled untestable. On any xref error, the
field counts as observed and the hint stays. The statement must also run
at most once per case (`_may_run_more_than_once`, issue #203): an
ADD/SUBTRACT in a paragraph a looping PERFORM (UNTIL/VARYING/TIMES)
reaches, or in a looping inline PERFORM body (`analysis/loops.py`), gets
no hint -- a counter bumped n times ends at n while the swap alternates
1, 0, 1, ..., so a plain EXPECT kills it. The AST is copybook-expanded
and `mutant.line` is a line of the program itself, so the mutant's line
is first mapped through `StaticCheckResult.source_location_map` (issue
#342: a WORKING-STORAGE COPY shifted every PROCEDURE DIVISION line and
the loop check never matched). The verdict and score
are unchanged -- seeding the field is how the author kills it -- but the
console prints a `!` line under the diff plus a count, `--json-report`
carries a per-mutant `hint`, and `lu mock report` files it as
`untestable-mutant` instead of `missing-assertion`. Coverage-gated
survivors never get one (no test reaches them).

**Two cost levers, both added 2026-09-04, neither changing a verdict.**
`--jobs N` (default 1) spreads the per-mutant pipeline over N worker
*processes* -- processes, because the dominant Docker-free cost,
`run_static_checks`, is CPU-bound pure Python (measured 3.90x on 4 cores).
The workers are `lucille.core.isolated`'s (`map_isolated`; the source and
suite paths reach each worker once, through its warm-up), returned in
submission order, so the report, the progress stream and the notes union
are byte-identical to a serial run. A worker that dies (the OOM killer)
costs only its mutant: `error`, never scored, its detail ending in
`report.WORKER_DIED_ADVICE` (re-run with `--jobs 1`), and the console names
the worker death, not Docker. An exception escaping the pipeline still stops
the run ("mutant workers failed ... retry with --jobs 1"), as with one job. The
default is 1 because the ceiling is the shared container's `--memory 1g`,
not the core count: an OOM-killed `cobc` would be recorded as a
`stillborn`, a wrong verdict. The **coverage gate** (on by default,
`--no-coverage-gate` to disable) compiles the baseline with `--coverage`,
remaps gcov onto the original source via
`report.coverage.map_coverage_to_original`, and classifies any mutant on
a provably unexecuted line as `survived` without building it -- exact,
since a line no case reaches cannot change what any case observes. A line
*absent* from the remap is unknown and always built. A baseline that
fails at the *compile* step or times out is re-run plain before it is
believed (`SuiteRun.phase` distinguishes "checks"/"compile"/"run"); a red
suite or a refusal-gate stop is not, since gcov changes neither. A failed
gcov pass adds a note and the run builds everything. Gated survivors
score identically, carry `ran: false` (and `totals.not_compiled`) in the
JSON, and print as `uncovered`. `--json-report` writes the full
machine-readable outcome (with `stillbornByReason` totals and a per-mutant
`stillbornReason`); `--fail-under` exits 1 below the given
percentage, compared exactly (`MutationOutcome.score_below`, as fractions:
`score * 100` would put 29/50 at 57.99999999999999, printed `58.0%` yet
under `--fail-under 58`). Every baseline/mutant run's `StaticCheckResult.notes` (a
paragraph-scoped `PARSE_WARNING`/`UNRESOLVED_COPYBOOK` waived rather than
refused — [analysis](analysis.md)) is collected (union, first-seen order,
deduped) and printed as `lu mock mutate: <note>` lines before the
outcome — this path compiles doctored source (a waived COPY's line
commented out) exactly like `run` does, so it keeps the same
never-silent guarantee. Boundary statements (mocked) and terminators (rewritten by
terminator plans) are never mutated — mutating them would test the
harness, not the program. For a multi-line `EXEC ... END-EXEC` that covers
every line of the block, not just the `EXEC` line (`generate_mutants`
tracks the open block): an SQL `WHEN BALANCE > 1000` or a CICS
`SET(ADDRESS OF X)` inside it would otherwise be an unkillable survivor.

## `lu mock lint <program> --cut PATH [--copybook-path DIR ...]`

Runs `run_static_checks` and nothing else: every refusal `run` would print,
with zero Docker dependency. `_cmd_lint` never imports
`lucille.mock.runtime.docker_toolchain` (structural guarantee, tested by
`tests/mock/unit/test_checks.py`). Output: one `lu mock lint: <problem>` line
per problem plus a `N problem(s) found.` summary, exit 1; or
`lu mock lint: no problems found.`, exit 0. Built for editors (the VS Code
extension publishes these as diagnostics), pre-commit hooks, and CI lanes
without a daemon.

**Warnings (2026-10-14).** `checks.no_assertion_warnings(suite)` adds one
`lu mock lint: warning (NO_ASSERTION): .cut line N: TESTCASE "X" asserts
nothing ...` line per TESTCASE with no EXPECT/VERIFY
(`MockTestCase.assertion_count == 0`; PROVIDER rows sharing a header line
report once), then `N warning(s).`. `_cmd_lint` passes the `.cut` text too
(`no_assertion_warnings(suite, cut_text)`), so a case whose block holds
`*> STUB EXPECT` comments (`checks.stub_case_lines`) reads `asserts nothing
yet -- its N ... comment(s) become EXPECTs when you run lu mock run
--record-expectations`. `generate` leaves those cases out of its own
"assert nothing" warning (`stubs_count=True`) and names them in a second
line, `_note_pending_stubs` ("N test case(s) have no EXPECT yet, only
`*> STUB EXPECT` comments; lint reports them as NO_ASSERTION ..."), so the
two commands' counts add up (2026-11-06). Warnings never change the exit code.
They print even when a refusal stopped `run_static_checks` before it parsed
the `.cut` (`_cmd_lint` re-parses it quietly), since the check is
`.cut`-only. The `.cut line N` wording is what lets the extension place the
diagnostic on the TESTCASE header.

**Untestable omitted-argument branch (issue #288, 2026-10-16).**
`StaticCheckResult.warnings` carries program-side warnings, which lint
prints (and counts) ahead of the NO_ASSERTION ones and `run` prints with
its notes. The one producer so far: `warning (OMITTED_ARGUMENT_UNTESTABLE):
paragraph P, line N: ...` for each `ADDRESS OF <folded LINKAGE item>`
compared with `NULL`/`NULLS` (either side, `IS`/`NOT`/`EQUAL TO` allowed;
a receiving `SET ADDRESS OF X TO NULL` is not a test) and each
`NUMBER-OF-CALL-PARAMETERS`, in a paragraph the selected cases' reachability
union (`union_executed_paragraphs`; None reports every one) can execute.
The fold gives every parameter storage and the driver PERFORMs rather than
CALLs, so the omitted-argument branch can never run. Items the program
rebinds itself (BASED, issue #226) are skipped. Detection is
`analysis.linkage.omitted_argument_tests`, the text is
`omitted_argument_warnings`. A warning, not a refusal: the passed-argument
branch is still testable. Issue #288's option 2; its option 1 (an `OMIT
<item>` statement folding the item BASED and setting its address to NULL
per case) is not built and shares the BASED work with #226.

**Undeclared program names (2026-10-25).** Step 7c
(`cut_names.undeclared_program_names`) warns `UNDECLARED_NAME` at the
program line of a data item or procedure name the PROCEDURE DIVISION uses
and nothing declares (lucille cobol's `XrefAnalyzer.undefined`, minus any
word that appears before PROCEDURE DIVISION, AST data items, special
registers and harness words). It is the program's bug, not the `.cut`'s,
which cobc would otherwise report against a sandbox copy. It is a warning,
since the xref cannot see every declaration, and there are no findings at
all while an unexpanded COPY remains above PROCEDURE DIVISION.
`lu cobol analyze lint` is lucille cobol's own lint and still has no such
rule.

**Unknown data-names (issue #204, 2026-10-16).** `run_static_checks` step
7b (`dsl.cut_names.check_cut_data_names`, cumulative with step 8)
refuses `UNKNOWN_DATA_NAME` at the `.cut` line of every setup/hook MOVE
target, EXPECT data-name and non-`UT-CAP-` `CAPTURE ... INTO` target, and
every bare-word MOVE/EXPECT value (`TO BE Y`), that appears nowhere in the
transformed program text (literals and `*>` comments stripped; generated
SQLCA and `EXEC SQL INCLUDE` members count), is not a harness item this
suite's driver declares (its fixed `UT-` fields, every tally with its
`-BASE`/`-START` twin, every `UT-CAP-` target a CAPTURE line declares --
not any `UT-` word, issue #296), DFHEIBLK/DLIDIB field, special register
or figurative constant. The AST's own data-item and condition names
(`cut_names.data_item_levels`) are known too: a name built through
`REPLACE` pseudo-text appears in no word of the pre-REPLACE text the
splicer compiles (issue #273). Loose on
purpose: it only catches names cobc would certainly reject.
`MockTestCase.setup_move_lines` / `MockDirective.capture_lines` carry the
line numbers the model did not record before. ROWS rows and the `TERMINAL`
group are checked the same way, field and value (issue #299), at
`MockDirective.row_lines` / `terminal_line`. A MOCK body is otherwise
spliced unchecked, but each one-line `MOVE <value> TO <target>...` in it has
its targets and bare-word value checked the same way, at its own line
(`MockDirective.body_line_numbers`, issue #243 -- the lint half of that
issue; cobc errors are still reported against the sandbox copy, not
remapped to the `.cut`). The same step refuses
`CONDITION_NAME_MISMATCH` when an EXPECT's kind does not match its item's
level in the AST (issue #307): `TO BE TRUE|FALSE` on an item that is not a
level 88 (the driver would emit `IF NOT X`), or any other value on an 88
(`IF X NOT = v`, "condition-name not allowed here"). A name declared at both
kinds, or not in the AST, is left alone. The same code covers a setup/hook
MOVE or a ROWS/TERMINAL field assigned the wrong kind (issue #251, which
splices TRUE/FALSE as `SET`): TRUE/FALSE to a non-88, any other value to
an 88, FALSE to an 88 with no `WHEN SET TO FALSE`
(`cut_names.conditions_without_false`).
The same step refuses `AMBIGUOUS_DATA_NAME` for a setup/hook MOVE target,
an EXPECT data-name, or a bare-word MOVE/EXPECT value -- the names spliced
into the driver -- that cobc cannot resolve to one item: declared under more
than one group (one copybook COPYed twice with REPLACING, say) and not
qualified enough, or qualified (`OF`/`IN`) by a group it is not inside
(`cut_names.data_item_paths`, the enclosing group names per declaration).
Before it, lint passed and the compile failed with "ambiguous; needs
qualification", reported as a lu mock bug. Loose like the rest: skipped
for a source holding more than one PROGRAM-ID, for a qualifier that is not a
data item (an FD name), and for a word the harness or a special register
also defines.

## `lu mock collect [program] --cut PATH [--json] [--boundaries] [--copybook-path DIR ...]`

Not listed in `lu mock --help` any more (`lucille.cli.RETIRED`): `lu mock suites [PROGRAM] --cases` lists each suite's cases (name, line, tags; `commands/suites.py::_cases`, JSON `cases` per suite, `null` for a suite that does not parse). `collect` still runs, and editors keep calling it for `--boundaries`.

Parses the `.cut` file only (no `.cbl`, no Docker) and lists the suite and
test cases with 1-based line numbers and tags. `--json` emits the
machine-readable form (`{"version": 1, "cutFile", "suite": {name, line},
"cases": [{name, line, tags}]}`) the VS Code extension uses for
authoritative test discovery; a `CutParseError` yields `{"version": 1,
"error": "..."}` and exit 1. So does every other `--json` failure: a
missing `.cut` or program file, and `--boundaries` without a program, go
through `_print_command_error` too (issue #309; they printed plain text).

**`--boundaries` (2026-09-15)** additionally reports `boundaries: [{category,
key, keys, directive, label, paragraph, line, matchText}]` -- every site in
`analysis.mock_surface.analyze(ast).boundary_sites` with `category is not
None`, whole-program and **not** reachability-filtered by any one
TESTCASE's PERFORM target (that's what `lint`'s refusal gate is for; this
feeds editor completion for "every key this program could ever need
mocked"). `key` is `keys[0]` (a multi-key site such as `OPEN INV-FILE
RPT-FILE` lists every key in `keys`; consumers must read `keys`), and is
`null` for SQL/CICS/DLI, whose DSL key is a quoted text prefix: `directive`
is the exact `MOCK <category> <key>` header `dsl.generator.directive_snippet`
would scaffold for the site (quoted where the DSL requires it, the
shortest-unique prefix for SQL/CICS/DLI, `null` when the scaffold skips the
site), so a consumer inserts what the parser accepts instead of re-deriving
the quoting rules. `_collect_boundaries()` (`cli/commands/collect.py`) parses `program`
directly, expanding COPY through the same copybook lookup lint/run use
(`--copybook-path`, else the config file's `copybook_path`, plus the
program's `copybooks/` folder via `_apply_config_to_args`; issue #200 --
before, only an explicit flag expanded, so a site inside a copybook
vanished from the list with exit 0) -- it does not go
through `run_static_checks`, since it needs no `.cut`-specific analysis at
all. Requires both `--json` and `program` (checked before any parsing);
requesting it without either is a plain usage error, not a refusal. See
the 2026-09-15 cut-editor-intelligence design note (removed).

## `lu mock explain [CODE] [--list] [--json]` (2026-09-15)

One shared source of truth for what a refusal code means:
`analysis.refusal.REFUSAL_EXPLANATIONS` (`_explanations.py`) is a
hand-written `dict[code, prose]` covering every refusal code string
actually constructed anywhere in `src/lucille/mock/` --
`tests/mock/unit/test_refusal_explanations.py` cross-checks the dict against a
regex scan of the whole package in both directions (missing entry fails
CI; a stale entry for a code nothing emits anymore also fails, so the
table never drifts from what the codebase can actually produce). The scan
reads `code="X"`, flow_mocks.py's positional `_refusal("X", ...)` and a
printed `refused (X)` problem string; before 2026-10-10 it read only the
first, so `UNRESOLVED_FLOW_MOCK_TARGET`, `UNRESOLVED_CAPTURE_TARGET` and
`COLUMN_OVERFLOW` were emitted but `explain` called them uncatalogued. Bare
`explain` or `explain --list` prints every catalogued code; `explain
<CODE>` (case-insensitive) prints its explanation, or -- if uncatalogued
-- a `not catalogued` message naming every code that is (never a silent
empty result, same "partial and reported" posture lucille cobol's
`le_signatures.py` uses). Backs `mocky-mock-vscode`'s planned
refusal-code hover via `explain --json`. See
the 2026-09-15 cut-editor-intelligence design note (removed).

## `lu mock dashboard [--port N] [--no-browser] [--reports-dir DIR]`

Serves the static status page on `127.0.0.1` (host not configurable) until
Ctrl-C, opening a browser unless `--no-browser`. Unlike `setup`, it is
**read-only** — it calls `runtime.status.probe()`, never
`ensure_toolchain()`, so a polling page can't trigger image builds. A taken
port yields `lu mock dashboard: could not serve on ...` and exit 1.
`--reports-dir` (default: cwd) is where the test-results panel looks for
`*.report.html`; it is passed to `serve(reports_root=...)` as a `Path`, or
`None`. Full details in [dashboard](dashboard.md).

`--port`'s default is stored as `None` and resolved to
`web.server.DEFAULT_PORT` inside `_cmd_dashboard`, deliberately: reading
the constant at parser-build time would import `web.server` ->
`runtime.status` -> `runtime.docker_toolchain` (which reads the Dockerfile
at import to compute `IMAGE`) on every `lu mock --help`. See the Gotchas
below.

## `lint` / `generate` / `run --json` (2026-11-14)

One JSON document on stdout, on success and failure alike, and nothing
else -- an agent driving the CLI through a shell sees stdout and stderr
merged, so the human text is captured into the document's `messages`
instead of printed. Shape, field by field, in `cli/json_output.py`'s
docstring and design/mock/options-reference.md ("JSON output").

How it is wired, so a new command can join:

- `main()` decides with `_wants_json_output(args)` (command in
  `lint`/`generate`/`run` and `args.json is True`) and only then imports
  `cli/json_output.py`, whose `run_with_json_output(args, _dispatch)` runs
  the ordinary command with `sys.stdout`/`sys.stderr` redirected into a
  buffer and file descriptor 1 pointed at 2 (a child process that inherits
  stdout must not corrupt the document). The command code is unchanged
  except for optional fields it adds to `args._json_payload`: `lint`'s
  `_record_json_suite` (problems structured straight from
  `StaticCheckResult.problems`, not re-parsed from the printed text) and
  `generate`'s `_json_fields`. `copy.copy(args)` in directory mode shares
  the payload dict, so every suite lands in the same document.
- `problem_entries` turns the pre-formatted problem lines into
  `{code, message, detail, fix}`: `refused (CODE): msg` gives the code,
  an indented `Add to <target>:` line starts the fix (its lines lose the
  4-space prefix `engine/checks.py` adds), other indented lines are
  `detail`. With a `lu mock <cmd>: ` prefix (captured output) only
  refusal lines count; a failed exit with none falls back to the
  command's own lines, except a `run` that produced reports, whose
  failures are test results. The exception to that exception is the
  synthetic `"lu mock run"` case (`line: null`) that
  `_write_failure_reports` writes for a suite that never ran a case (an
  invalid `.cut`, a compile failure): `_setup_failure_problems` lists its
  failure as a problem too, keeping the report, and skips one that repeats
  a refusal already listed (#488).
- `run` gets `reports` by pointing `--json-report` at a scratch folder
  (`_RunReports`) and reading back every `report*.json` it holds --
  directory mode's per-suite names included -- then copying each to the
  user's own `--json-report` path when one was given.
- A malformed config file stops the command before dispatch;
  `config_error_document` keeps the one-document promise there too.

Not covered: `analyze` (already prints lucille cobol's JSON), and the
older `collect`/`suites`/`doctor`/`skills --json` shapes, left as they are
because the VS Code extension parses them.

## `lu mock setup --check [--json]` (2026-09-15)

The terminal-native counterpart to `dashboard`: one readiness report, no
browser, no HTTP server, no toolchain mutation. `_cmd_doctor` is a thin
shell over `cli/doctor.py`'s `gather_full_status()` ->
`format_doctor_text()` / `format_doctor_json()`.

Its checks are `runtime.status.probe()`'s (`daemon`, `image`,
`container`, `cobc`; native: `home`, `cc`, `cobc`; both end with an
always-`OK` `selection` check, "Toolchain", saying which backend
`LUCILLE_MOCK_TOOLCHAIN` resolved to and why, e.g. `docker (auto: no usable
GnuCOBOL and none to download; ignored cobc (GnuCOBOL) 3.1.2 at
/usr/bin/cobc, older than GnuCOBOL 3.2)`; the native `cobc` check shows the
version) plus three of its own: the lucille version (`cobol_parser`, always `OK`: lucille.cobol ships with lucille),
which project config file this invocation would load (reported `DOWN`,
shown `[FAIL]` with a fix line, when that file is malformed, rather than
taking the whole report down with it: run / lint / init refuse such a file,
so doctor no longer calls it ready, #389), and (2026-09-16) which AI assistant mode that config puts the
packaged skill in. The `ai_mode` check is always `OK` — every mode is a
valid way to work, so it reports rather than judges and `ready` can never
turn on it; it loads the config a second time rather than sharing
`_check_config_file`'s, whose signature its own tests call directly.

Exit code is `0 if report.ready else 1`, where doctor's `ready` means **no
check is `DOWN`** — a `WARN` such as a stopped container or a stale image
still exits 0, because `setup` or the next `run` resolves it. That is
deliberately looser than `probe()`'s own `ready`, which requires every
check to be `ok`. Full write-up, including the check-state table it shares
with the dashboard, lives in [dashboard](dashboard.md); the design doc is
the 2026-09-15 doctor-command design note (removed).

## `lu cobol analyze [lucille.cobol-args...]`

The only subcommand that's a pure pass-through: it forwards straight to
lucille cobol's own CLI (`dead-code`, `program-flow`, `io-sequence`,
`move-type-check`, `linkage-check`, `language-env`, `ims-dli`, `analyze`,
`gen-data`, `data-items`), not `lucille.mock.analysis`. `cobolparser_args` is declared with
`nargs=argparse.REMAINDER`, so every token after `lu cobol analyze` —
including anything that looks like a lu mock flag — belongs to
lu cobol, never to this parser. `_cmd_analyze` monkeypatches
`sys.argv` to `["lu cobol", *args.cobolparser_args]` (restored in a
`finally`) because `lucille.cobol.cli.parse.main()` takes no `argv`
parameter and reads `sys.argv[1:]` directly — the standard idiom for
delegating to an argparse CLI that doesn't accept one, safe here because
the CLI is single-threaded and sequential. Its `SystemExit.code` is
returned as-is when it's already an `int`, else 1. No Docker.

This is the route the VS Code extension's **"Generate Data from Copybook"**
action takes (`lu cobol analyze gen-data <file> --rows 10`, built in that
repo's `src/generateData/generateDataRunner.ts`). Because the passthrough is
unguarded, every `gen-data` flag is available without a lu mock change —
including lucille cobol's record-image formats added 2026-09-05:

```bash
lu cobol analyze gen-data CUSTOMER.cpy --format hex          # annotated bytes
lu cobol analyze gen-data CUSTOMER.cpy --format record \
    --charset ebcdic -o CUSTOMER.BIN                           # a z/OS-bound image
```

`--format hex` is the one worth knowing about here: it renders a copybook's
`COMP-3`/`COMP-5`/`COMP-1` fields as the bytes a program would really read,
annotated with each field's offset and length, as *text* — so unlike
`--format record` it survives being opened in an editor, which is what the
extension does with the CLI's stdout. See lucille cobol's `.okf/mock/cli.md` and
`.okf/generators.md`.

## `lu mock export <program> --cut PATH [-o/--output PATH] [--copybook-path DIR ...] [--case NAME ...] [--tag TAG ...]`

Writes the instrumented source to a file after running the same parse → static-checks → splice
pipeline as `run`, but without Docker or any GnuCOBOL step. The output is adjusted for compilation
under a real fixed-format (z/OS) COBOL compiler instead of GnuCOBOL-only: `PROCESS`/`CBL` directives
are preserved (where `run`/`lint` strip them), columns are restored to z/OS fixed-format discipline
(7-space prefix for Area A), and over-column-72 lines are fitted by `mainframe_export.fit_within_columns`.
The prefix is applied *before* splicing, so `splice_program(..., column_offset=SEQUENCE_AREA_WIDTH)`
tells the one column-sensitive step, the clause-body lift, about the shift (issue #325): without it
`lift_clause_bodies` found no word at its AST offsets and every mocked statement's AT END / NOT AT
END / INVALID KEY / ON EXCEPTION body (and the `UT-MOCK-STATUS` bookkeeping) was dropped from the
export while `run` kept them -- a read-until-EOF loop hung.
`export` also passes `run_static_checks(..., model_rebinds=False)` (issue #321): a folded LINKAGE
item `run` keeps as a real rebind (`mark_based`, #226) would put `BASED` and `SET ADDRESS OF` on a
WORKING-STORAGE item into the output, both GnuCOBOL / Micro Focus only. Export keeps the IBM-legal
`UT-ADDR-SINK` redirect instead, lists the items in `StaticCheckResult.unmodelled_rebinds`, prints a
warning, and names them in the provenance header (`build_provenance_header(..., unmodelled_rebinds)`):
a case that relies on the rebind may fail in the export although it passes under `run`.
A provenance/disclaimer header is inserted directly before `IDENTIFICATION DIVISION` (or the IBM
abbreviation `ID DIVISION`; with neither, after any leading `CBL`/`PROCESS` cards — IBM requires
those before any comment line, #276), documenting that this is a
mock-only build (every boundary is either mocked or fails loudly; no real I/O executes) and listing
known GnuCOBOL-vs-IBM-COBOL gaps that a clean compile here does not rule out. Output path defaults
to `<program-stem>.mainframe.cbl` next to the input `.cbl`, matching `generate`'s suffix-swap convention.

Every width in that module is measured in **UTF-8 bytes** (`_width()`), the unit a fixed-format
compiler counts columns in, not characters: measured with `len()`, a non-ASCII TESTCASE name, EXPECT
or MOVE literal (`é` is 2 bytes, `’` 3) shipped lines past column 72 that every check said fit (#298).
Splits still fall only between characters, so a multibyte character is never cut in half.

`fit_within_columns` is three passes, in this order:

1. `wrap_long_display_lines` — a generated `DISPLAY` becomes `DISPLAY "<chunk>" WITH NO ADVANCING`
   fragments. First because its byte-identical-stdout equivalence is empirically established and the
   `__LUCILLE__` protocol rides on that text.
2. `wrap_long_literal_lines` — anything still long that carries exactly one quoted literal is split
   across fixed-format continuation lines (`-` in the indicator area, the literal re-opened at column
   12), leaving the statement and the literal's content byte-for-byte unchanged. Two shapes reach this
   routinely and neither is under the `.cut` file's control: `splicer/reset.py` re-serializes every
   WORKING-STORAGE `VALUE` clause into `UT-RESET-WORKING-STORAGE` as a single-line `MOVE` (a program
   declaring a wide storage-dump marker — `DEBUT-WORKING-STORAGE` / `FIN-WORKING-STORAGE`, standard in
   IBM shops — overflows on its own declaration), and lucille.cobol's `normalize_fixed_format` collapses
   a literal the *original* source already continued onto one long free-form line. Both were flat
   refusals with no in-tool remedy before 2026-09-04.
   **Every continued line is filled to exactly column 72**, and that is not cosmetic: under
   fixed-format rules a continued line's trailing blanks through column 72 are part of the open
   literal, so a short one silently pads the value with spaces (both facts verified against a real
   fixed-format GnuCOBOL compile — see `tests/mock/integration/test_export_literal_continuation.py`).
   The fill padding goes before the opening delimiter, where extra spaces are only separators.

3. `_break_at_whitespace` — the one shape neither of the above covers: a line with *no* literal at
   all (`MOVE WS-A-LONG-SOURCE-NAME TO WS-A-LONG-TARGET-NAME`), which pass 2 can only report as
   "holds no single quoted literal to split". A COBOL statement may span as many fixed-format lines
   as it needs — only a *literal* broken across the boundary needs the column-7 `-` — so this needs
   no continuation machinery at all, just a break at a space with the remainder starting in Area B
   (column 12) so it cannot be read as a new paragraph header or an 01/77 level.

Each earlier pass's problems are discarded: every pass reports the lines it declined, and a later pass
re-examines exactly those. Only a line NO pass can fit is reported — a single word too long for Area B
(61 characters), a second literal on the line (ambiguous), or a `CBL`/`PROCESS` directive (read before
continuation rules apply). Then `export` refuses
(`lu mock export: refused (COLUMN_OVERFLOW): ...`) and writes nothing. A full-line `*>` comment is
exempt in every pass: columns 73+ are the identification field and are never compiled.

**The refusal names where the line came from** (`SourceAttribution`, 2026-09-04). It used to append a
hint asserting the line "typically comes from a `.cut` file's MOCK body text" — true for one of the
three real sources, and actively misleading for the other two, since the same overflow arises from
lucille mock's OWN generated driver/reset code, which exists in neither input file and which no `.cut`
edit can shorten. `SourceAttribution` is built from `insert_driver_with_origins`' inserted-line
indices plus exact stripped-text lookups in the `.cut` and `.cbl`, so an attribution is a fact ("this
text is on line 12 of PROG.cut"), never an inference — and text in neither file is reported as
lucille-mock-generated instrumentation rather than blamed on either.

Full design, including empirical validation of the wrapping algorithm and the three adjustments, lives in
the 2026-08-03 mainframe-export-command design note (removed).

## `lu mock skills install [--project] [--force] [--skill NAME ...] [--target claude|copilot|all]`

Copies the packaged agent skills (`SKILL_NAMES`: `lucille-mock`,
`cobol-analysis`, `cobol-test`, `lucille-mock-setup`, `lucille-floorplan`, each under the repository root's `ai/skills/<name>/`,
copied into the wheel at `lucille/_data/skills/` by `hatch_build.py`;
`cobol-analysis` here is that skill's one source, and
`tests/cobol/unit/test_cobol_analysis_skill.py` checks every command and flag
it names against the `lucille` CLI)
to `~/.claude/skills/<name>` (default) or `./.claude/skills/<name>`
(`--project`). `--skill` (repeatable) narrows the set; without it all
five are installed (the `--skill` help names all five). `--target` (2026-10-04) picks the assistant:
`claude` (default, paths above), `copilot` (`~/.copilot/skills/<name>`,
`--project`: `./.github/skills/<name>`, the directories GitHub Docs'
"About agent skills" lists for personal/project skills) or `all`. The
skills are standard Agent Skills, so the files are identical per target;
`tests/mock/unit/test_skill_commands.py` runs `--help` on every `lu` line in a `bash` block of every shipped skill (the command path has to be a command of its own, `lu cobol analyze lint` is not, and every flag has to be in its help);
`tests/mock/unit/test_agent_skills_format.py` pins the spec's frontmatter rules
(name = directory, lowercase-hyphen, <= 64; description <= 1024). Fail-closed as a set (2026-10-04): every target is
checked before anything is copied, so one existing directory without
`--force` installs none of them. Implementation lives in `src/lucille/mock/project/skills.py`,
imported lazily inside `_cmd_skills_install` for the same deferred-import
reason every other subcommand uses, even though nothing here is actually
heavy (`shutil`/`pathlib` only) -- consistency with the rest of this
module.

`resolve_target(project: bool, name="lucille-mock", target="claude") -> Path` picks the base directory
(`Path.cwd()` or `Path.home()`) and, via `skills_dir`, the assistant's directory; `install_skill(target, force=False, name="lucille-mock")`
refuses (`SkillTargetExistsError`, fail-closed) if `target` already
exists and `force` is `False`, so a user's local edits to a previously
installed copy are never silently clobbered. The skill content itself is
declared in `pyproject.toml`'s `[tool.setuptools.package-data]` under
`"lucille.mock.cli"` -- it has no `__init__.py` of its own, so it rides
along with the already-discovered `lucille.mock.cli` package the same way
`src/lucille/mock/runtime/docker/` and `src/lucille/mock/web/static/` ride along with
theirs.

`lucille-mock-setup` (2026-11-05) is the one skill that is not about writing
tests: it sets a repository / VS Code workspace up for the mocky-mock VS
Code extension (detect, ask, write `lucille.toml` and `.vscode/settings.json`,
verify with `fixtures` + `suites`). Its `reference/settings.md` is the
single list of every setting across `lucille.toml`, `lucille.toml`, the
extension's `mockymock.*` settings and the `LUCILLE_MOCK_*` environment
variables; `tests/mock/unit/test_mock_setup_skill.py` fails when a config
key, AI mode or environment variable is added without it.

The packaged skill is not just a copytree of static reference material:
its `SKILL.md` prescribes how an assistant works. Since 2026-08-16 it
teaches the agent to inventory boundaries and recommend a `--scenarios`
mode from a program's own `scenario_coverage` before generating
(`reference/scenario-generation.md`). Since 2026-09-16 it also prescribes
the *order* a suite is built in -- every paragraph green on its own
`PERFORM` first, driven one at a time with `run --case`, and only then
whole-program cases through the program's entry paragraph -- plus a
narration contract for keeping the developer oriented while that
happens (`reference/paragraph-first-workflow.md`). Since 2026-09-16 it
additionally carries the *mode* it operates under (`reference/modes.md`,
and the section `SKILL.md` opens the narration contract with) — the same
workflow, with `hands-on`/`guided`/`hands-off` deciding how much of it
comes back to the developer, and a floor that holds in every mode. All
three halves are
pinned by `tests/mock/unit/test_mock_skill_content.py`, which also
requires every `reference/` file to be linked from `SKILL.md`: an added
reference file that nothing points at is a test failure, not a silent
orphan.

## `lu mock report <program> [--cut PATH] [-o/--output PATH] [--json-report PATH] [--copybook-path DIR ...] [--execute] [--mutate] [--run-json PATH] [--coverage-json PATH] [--mutation-json PATH] [--journal PATH] [--scenarios happy|branches|all|none] [--seed N] [--timeout S] [--mutation-threshold PCT]` (2026-10-04)

One self-contained HTML page (default `.lucille/<cut stem>.report.html`
next to the `.cut`, one per suite -- issues #192, #353;
`--json-report`, formerly `--json`, says where the underlying dict also goes) of every step of testing a
program and what each test proves. Backs the `cobol-test` skill's final
step. Builder is `report/test_report.py` (`ReportOptions` ->
`build_report() -> dict`), renderer `report/html_report.py`; see
[report](report.md). Prints one line per step; exit 1 when a case failed
or the suite was refused, else 0.

`--execute` / `--mutate` re-invoke `python -m lucille.mock.cli.main run`
(`--json-report --coverage-json`) and `mutate --json-report` as
subprocesses into a temp dir rather than calling `_cmd_run` in-process,
so a toolchain failure is one step's `fail`, not a crashed report.
Passing `--run-json` / `--coverage-json` / `--mutation-json` reuses
reports from an earlier run instead. Without them, `--execute` / `--mutate`
first look for results `run` (whole suite, no `--case`/`--tag`) and
`mutate` (complete outcomes only) saved in `.lucille/` and reuse them
while `report.artifacts.fresh_result` says they were computed from the same
program, `.cut`, copybook directories (name/size/mtime of each file) and
lu mock version (issue #352); the step summary says it reused them.
`--rerun` (`ReportOptions.reuse=False`) always runs. A reused run with no
saved coverage leaves the coverage step `skipped` with that reason. Without any of them the report is
static: lint (`engine.checks.run_static_checks`), flow, rules, scenarios,
dialect risks, and a verification level no higher than L0.

`--cut` defaults to `<program stem>.cut`; `--journal` to
`.lucille/<cut stem>.journal.jsonl` (`report.journal.default_journal_path`
-> `report.artifacts.journal_path`, which keeps using a pre-#353
`<cut stem>.journal.jsonl` next to the `.cut` when one exists and the new
one does not). The JSON is always written, to `--json` or else beside
the HTML (`html_path.with_suffix(".json")`, so
`.lucille/<cut stem>.report.json` by default; 2026-10-25, the field run
found the two in different folders).
`--scenarios none` skips the lu cobol `ProgramFixtureGenerator`
step (slow on large programs).

## `lu mock journal --step NAME --summary TEXT [--cut PATH | --file PATH] [--status ok|warn|fail|skipped|info] [--command TEXT] [--decision TEXT]` (2026-10-04)

Appends one JSON line to the assistant's step journal
(`report/journal.py`): what the `cobol-test` skill did, why, and what came
of it -- the half of the story `report` cannot recompute. `--file` wins
over `--cut`'s default path. `--command` is stored as `command` (argparse
dest `command_text`, since `command` is the subparser dest). Unknown
status or empty step/summary -> exit 2 with a message, nothing written.
`read_journal` splits the file on `\n` only: entries are written with
`ensure_ascii=False`, which leaves U+2028/U+2029/NEL raw inside a string,
and `str.splitlines()` broke such an entry into unparseable pieces (#283).
`--from FILE|-` (issue #353) appends a batch in one process: a JSON array
or JSON lines, each object with `step`/`summary` and optional
`status`/`command`/`decision`, and the `time` every journal line carries
(kept, `YYYY-MM-DDTHH:MM:SSZ`, so a journal can be replayed or merged, #390;
`journal.entry_time`) (`journal.parse_batch` validates every entry
before any is written; unknown keys are refused); `--status` is the
default status of entries that carry none (#390); it cannot be combined
with the single-entry flags, which are no longer `required=True` so the
check is `_cmd_journal`'s own.
`--cut` goes through `main._journal_suite` (2026-10-25): an existing
`.cut` is used as is; a program path resolves to its one suite
(`discovery.find_suites`) or, before there is one, to
`discovery.default_suite_path`, where `generate` will write it; a `.cut`
that does not exist yet beside a same-stem program is redirected the same
way and the console says so. A journal written before `generate` used to
land beside the typed path while `report` read the one beside the suite.
Several suites, or a path that is neither, exits 1.

## `lu mock clean [PROGRAM.cbl | PROGRAM.cut | DIR] [--all] [--dry-run]` (2026-10-22)

Issue #353. Every artifact lu mock writes for a suite lives in one
folder, `.lucille/` next to the `.cut`, named `<cut stem>.<kind>`
(`report/artifacts.py`'s `KINDS`: `report.html`, `report.json`,
`run.json`, `coverage.json`, `mutation.json`, `journal.jsonl`, and
`inputs.json`, the fingerprints `fresh_result` checks; besides the
program, `.cut`, copybooks, version and `.equivalent.json`,
`fingerprint()` hashes every file the `.cut` reads -- `USE REAL CALL ...
FROM` sources, `USE REAL FILE ... FROM` data, `FROM CSV` rows and `EXPECT
FILE ... MATCHES` golden files, as `referenced` (#479)). Keyed by the
`.cut` stem, not the program's, since a program can have several suites.
`clean` removes them for one suite, every `PROG*.cut` suite of a program,
or everything under a directory (`os.walk`, entering `.mockymock` but no
other hidden or dependency folder), plus the pre-#353 files
(`<stem>.report.html` / `.report.json` / `.mutation.json` beside a
same-stem `.cbl`/`.cut`). Journals are kept unless `--all`; an emptied
`.lucille/` is removed. It also removes the copybook-alias staging
directories (`$TMPDIR/mockymock-copybook-aliases/<digest>`, see the
copybook search above) built from files under the target (a program's or
`.cut`'s folder) or under the config's `copybook_path` / `copybook_aliases`
(`_clean_staged_aliases`): each has a `<digest>.sources` manifest beside
it listing its source files (`copybook_aliases.staged_directories_for`).
A staging directory with no manifest, or one that is not UTF-8 (written in
the locale encoding before #412), is removed by any `clean`; one being
built (`.building-*`) never is (2026-10-29).

## `lu mock skills plugin [DIRECTORY] [--force]` (2026-10-04)

Writes the `cobol-testing` plugin as a self-contained **local
marketplace** (`project.skills.export_plugin`), default
`<plugins>/claude-plugin` (the per-user layout's `plugins/`, #66):
`.claude-plugin/marketplace.json` (name
`LOCAL_MARKETPLACE_NAME` = `lucille-local`, so it never collides with
the GitHub/clone marketplace `lucille`) plus `cobol-testing/` holding
`.claude-plugin/plugin.json`, `hooks/hooks.json` and `skills/<SKILL_NAMES>`.
Exists because a wheel carries only the skills and hooks (copied in at
build time), not the repository root's `.claude-plugin/marketplace.json`.
The exported manifest is `PLUGIN_MANIFEST` with
`version = lucille.mock.__version__` and no `skills` key (the default
`skills/` folder is used); `tests/mock/unit/test_cobol_testing_plugin.py`
pins `PLUGIN_MANIFEST` to the root marketplace's `cobol-testing` entry
(description, author, homepage, license, keywords).
Fail-closed: a non-empty directory is replaced only with `--force` AND
only when its marketplace.json names `lucille-local` -- a mistyped path
is never `rmtree`d. From a clone, `/plugin marketplace add <repo>` works
directly off the root marketplace, whose entries are the plugin manifests.

## `lu mock skills mode [--set MODE] [--json]` (2026-09-16)

Shows (or persists) the **AI assistant mode** — how much the packaged
skill checks in with the developer while it builds a suite. Three modes
on one axis, most-supervised first: `hands-on` (propose, wait for a yes
before each change), `guided` (the default — narrate every step, stop at
the checkpoints), `hands-off` (run the loop end to end, report once).
`src/lucille/mock/project/ai_mode.py` owns the vocabulary (`MODES`, `DEFAULT_MODE`,
a `ModeContract` per mode, `ALWAYS_ASK`), the `ResolvedMode`
value+provenance pair, both formatters, and the config-file write. Full
rationale in
the 2026-09-16 ai-assistant-modes design note (removed).

The mode lives in the project config file as `ai_mode` (validated in
`project/config.py`, which imports `MODES`/`CONFIG_KEY` from `ai_mode` — the
dependency may not point the other way, and `ai_mode` is stdlib-only for
that reason). `MockConfig.ai_mode is None` means *no key anywhere*,
deliberately distinct from a file spelling out the default: `skills mode`
and `doctor`'s `AI assistant mode` check both report provenance, and a
mode inherited from a monorepo root two levels up is otherwise a
surprise.

`--set` has three outcomes: an existing `lucille.toml` is edited
line-based (comments and key order survive; `tomllib` is read-only and
this repo takes no TOML-writing dependency for one key, which is sound
here only because the file's schema is a flat table); no config file at
all creates one in cwd; a `pyproject.toml`-sourced config is a
**refusal** printing the line to add, because a `lucille.toml` written
beside it wins the per-directory search and would shadow that project's
`copybook_path`/`seed`/`test_root` wholesale.

The floor (`ALWAYS_ASK`) is the load-bearing half: a mode changes how
often the assistant checks in, never what it may destroy or quietly
decide. Editing the `.cbl`, overwriting a `.cut` it didn't write, turning
a suspected program bug into a passing assertion, and acting outside the
lu mock loop stay asked-about in `hands-off` too. Pinned by
`tests/mock/unit/test_mock_skill_content.py` on the packaged skill's side
and `tests/mock/unit/test_ai_mode.py` on the CLI's.

# Gotchas

**Nothing in `build_parser()` may import a `_cmd_*` body's dependencies.**
The deferred-import rule above is about `main()`'s hot path, but
`build_parser` runs on *every* invocation including `--help`/`--version`,
so an import there is strictly worse than one at module top would be for a
single command. `lu mock dashboard` regressed this once by importing
`web.server` for a port default;
`tests/unit/test_cli_dashboard.py::test_building_the_parser_does_not_import_the_docker_toolchain`
now pins it in a subprocess.

**`lu mock skills mode --set` deliberately doesn't use `choices=MODES`.**
`argparse`'s `choices` would need `lucille.mock.project.ai_mode` imported inside
`build_parser()`, which the rule above forbids. The valid set is spelled
out in the flag's help text and validated inside `_cmd_skills_mode`
instead; `tests/mock/unit/test_cli_skills.py` pins the help text against
`MODES` and pins (in a subprocess, like the dashboard test above) that
building the parser doesn't import the module. Any future "cleanup" that
restores `choices=` also restores the import.

**Every `.cbl`/`.cut` read goes through `_lines.read_utf8_source` (2026-09-30, bug hunt round 12).** A non-UTF-8 source (cp1252 etc.) raises `SourceEncodingError` (a `ValueError` naming the file, the byte offset and an `iconv` fix) instead of a `UnicodeDecodeError` traceback; `run_static_checks` reports it as a problem and `main()` prints it in each command's own error convention (JSON for `collect --json`, stderr otherwise). Policy is refuse, never guess a code page: the spliced copy is compiled as UTF-8, so a guessed cp1252 `PIC X` literal would silently change length. `keep_newlines=True` (used by `generate --fill`, which writes back with `newline=""`) skips universal-newline translation so a CRLF `.cut` stays CRLF. A leading UTF-8 BOM is dropped (`utf-8-sig`) except under `keep_newlines`, whose rewriting callers keep it to round-trip it; `parse_cut` ignores a leading BOM itself (issue #198, 2026-10-16). New file reads should use it, not `Path.read_text()`.

**`transform_data_division_exec` is called twice, and the first call's return value is intentionally thrown away** (`_cmd_run`, step 9 vs 11). The first pass exists purely to surface `EXEC SQL INCLUDE SQLCA` refusal reasons *before* any splicing happens; running the real transform that early would shift line numbers/spans that `splice_program` and the boundary/nested-site analysis depend on. Any future edit that tries to "simplify" this into one call will silently break splice-target alignment.

**Refusal checks are cumulative, not fail-fast, within a single gate.** `check_test_case` loops over every test case and only returns/exits after checking all of them, so users get every refusal reason in one invocation. But *between* gates (`check_whole_program` -> parse success -> `check_unresolved_copybooks` -> `check_nested_exec` -> `transform_data_division_exec` precheck -> `check_test_case`), the command exits at the first gate that fires — later gates never run if an earlier one refuses.

**`annotate_nested_sites` ordering is load-bearing in both `generate` and `run`.** It must run before anything inspects `surface.boundary_sites` for nested spliceability (`_report_unsupported_boundaries` in `generate`; every refusal check and `splice_program` in `run`). An unannotated nested site is indistinguishable from an unspliceable one, so calling this late produces false-positive refusals.

**`insert_driver` finds section/division headers with `splicer/headers.py`** (`is_procedure_division`, `is_data_division`, `is_working_storage`: the two words on one line with any whitespace between them (#305), or the first word alone on its line and the second opening the next code line). The driver goes after the line holding the header's period, so NIST NC113M's `PROCEDURE` / `DIVISION` / `.` (three lines) gets it; before 2026-11-02 that header was missed, no driver was inserted, and the program ran its own main line outside every case (a real CLOSE failed with status 42). `splicer/real_programs.py` and `splicer/sqlca.py` use the same helpers.

# See Also

- [runtime](runtime.md)
- [report](report.md)
- [dsl](dsl.md)
- [coverage](coverage.md)
- [dashboard](dashboard.md)

## `lu mock runner` (LegacyLens change-impact oracle worker)

`_cmd_runner` -> `src/lucille/mock/runner/`:

* `runner/client.py` — `RunnerClient` (stdlib `urllib`): `claim(name)`
  (`POST /api/v1/runner/jobs/claim`, `None` on 204), `download_pack(job)`,
  `report(job_id, payload)`. Header `X-Runner-Token`; HTTP errors raise
  `RunnerClientError` with `.status`. A redirect is followed only within
  the base URL's scheme, host and port (or the same host upgraded from
  http to https), and never for a POST, whose body urllib would drop; any
  other, or a malformed `Location`, raises `RunnerRedirectRefused` (a
  `RunnerClientError`), so the token never leaves the backend (#288).
  `serve` stops on it rather than retrying: it means a wrong base URL.
* `runner/jobs.py` — `extract_pack` (refuses entries leaving the folder,
  symlinks, packs over 200 MB; returns the folder holding `oracle.json`),
  `load_manifest` (version 1, kind `baseline`/`compare`/`tests`), `run_suite`,
  `run_pack`, `run_job` (unpack in a temp folder, a broken pack becomes the
  job's `error`), `serve` (claim / run / report loop; retries an
  unreachable backend, stops on 401/503, `--once` returns when the queue
  is empty).
* Each suite: when the pack has no `.cut` (a first baseline), the
  manifest's `generate` command is run — only `lu mock generate PROGRAM
  [--scenarios happy|branches|all] [--real PATH]...`, every path checked to stay inside the pack — with
  `-o CUT --force --copybook-path`. Then `run PROGRAM --cut CUT
  --copybook-path` with `--record-baseline .oracle-results/E.json`
  (baseline) or `--baseline FILE --baseline-json .oracle-results/E.json`
  (compare). `E`, the suite's `entry` (a job's `name` likewise), must be a
  plain file name, or the suite is an `error` and does not run (#443;
  [runtime](runtime.md#oracle-runner-what-a-pack-may-name)). Both are child processes (`python -m lucille.mock`, new
  `src/lucille/mock/__main__.py`) with `--suite-timeout`. A compare suite without
  a baseline or without its frozen `.cut` is an `error`, not a run.
* A `tests` job (2026-11-02, LegacyLens "integration tests": generate, play
  with GnuCOBOL and record in the backend): a suite marked `"record": true`
  is first run with `--record-expectations` (fills its `STUB EXPECT`
  lines in place), then every suite runs with `--json-report
  .oracle-results/E.report.json`. The suite reports `report` (the JSON
  report, per-case `status`) and `recorded`; the `.cut` it reports is the
  filled one, which the backend keeps and replays on the next run. No
  report (compile failure, refusal) or a record step that times out is the
  suite's `error`.
* The result payload per suite: `entry`, `cut_path`, `cut_text` (the `.cut`
  it ran, which the backend freezes), `exit_code`, `log` (last 20,000
  chars), `duration_ms`, and `baseline` / `comparison` / `report` +
  `recorded` / `error`. The
  payload also carries `log`: the job's timeline.
* `runner/logs.py` (2026-11-02) — `JobLog(job_id)`: each step of a job
  (`job claimed`, `environment` — lu mock and Python versions, platform,
  `LUCILLE_MOCK_TOOLCHAIN`, `cobc --version` — `pack downloaded`, `pack
  unpacked`, `manifest read`, per suite `suite started` / `generate
  finished` / `run finished` / `suite finished` or `suite failed` with
  `exit_code`, `timed_out`, `duration_ms`, then `job finished`) is kept as
  timestamped text (`MAX_JOB_LOG_CHARS` 50,000, tail kept) and mirrored to
  the `lucille.mock.runner` logger with the fields as `extra` (a field named
  like a `LogRecord` attribute becomes `field_<name>`). `serve` posts the
  text as the payload's `log`, also when the download fails or the job
  crashes (an unexpected exception is reported as the job's `error`, not a
  dead runner). `configure_logging(level, fmt, file)`: `TextFormatter`
  (`time LEVEL message key=value`) or `JsonFormatter` (one object per line).
  CLI: `--log-file` (append), `--log-format text|json`, `--log-level`;
  without them the log goes to stderr as text. `serve(log=...)` still takes
  a line callback (tests); without one the loop's messages go to the logger.
* Container: `docker/mock/runner/Dockerfile` (debian trixie GnuCOBOL 3.2, native
  toolchain through a linked tree at `/opt/gnucobol`, non-root user,
  entrypoint `lu mock runner`). Design: the 2026-11-01 runner design note (removed).

## `lu mock job JCL --data DIR [--src DIR ...] [--expected DIR] [--record] [--generate-inputs] [--rows N] [--copybook-path DIR ...] [--proclib DIR ...] [--seed N] [--timeout S] [--json-report FILE] [--work-dir DIR] [--keep]` (2026-11-06)

`_cmd_job` -> `jobstream.runner.run_job_stream`. Integration tests level 3:
the job's steps run in order over one set of datasets. COBOL steps are
generated, reduced to one case with every DD-bound sequential file real
(`step_suite`), and run in process; IEFBR14 / IEBGENER / SORT are emulated
(`jobstream/utilities.py`); `COND=` / `IF` are evaluated on the real return
codes (`jobstream/conditions.py`: `((4,LT,S1),EVEN)` / `(EVEN,(...))` lists, a test on a step a condition bypassed is ignored as on z/OS (the runner keeps `bypassed`), `|` is OR and a lone `¬` NOT in IF, #436; `NG` / `¬>` / `^>` are LE and `NL` / `¬<` / `^<` GE, as in lucille.jcl, #263). SORT splits newline-terminated data on newlines whatever the DCB LRECL says (GnuCOBOL LINE SEQUENTIAL; a CRLF line end is a line end too, its CR dropped; a key past a short line reads blanks), uses LRECL chunks only for data with no newline framing, and refuses data that is neither (#441). Inside a PROC an unqualified step name in `COND=` / `IF` means the step of the same invocation (`B.PS2`'s `PS1` is `B.PS1`, not a job-level `PS1` or `A.PS1`; `step_runs(..., step=)`); a name matching several steps is a gap that says it is ambiguous. IF accepts `ABEND = TRUE` / `stepname.ABEND = FALSE` / `stepname.RUN = TRUE` (`EQ` too, and `¬=` / `NE` for the negation, #464); SORT and OPTION take `SKIPREC=n` / `STOPAFT=n`, applied to the input records before the sort or copy (#463; on MERGE a gap), `EQUALS` / `NOEQUALS` / `SIZE=En|Un` / `FILSZ=En|Un` / `CKPT` are ignored, an exact `SIZE=n` (records read: SKIPREC'd ones count, STOPAFT stops the read) or `FILSZ=n` (records sorted) that does not match ends the step with RC 16 and DFSORT's ICE047A text, nothing written to SORTOUT (`utilities.SortTerminated`) and any other operand after `FIELDS=(...)` is a gap; `ABENDCC` / `stepname.ABENDCC = Sxxx` counts as an abend test for the post-abend guard and is false when the step (bare: every step) did not abend, a gap otherwise, since the runner keeps no abend code. A step that codes `COND=` inside an IF/THEN/ELSE runs only when both allow it: lu cobol 4.0 keeps them apart (`JobStep.if_condition`, `JobStep.cond`; `condition` still holds only the `COND=`), and the runner decides the IF first, then the `COND=` (`runner._conditions`). IF ranks AND and OR equally, left to right, as the z/OS MVS JCL Reference and `lucille.jcl` do: `A | B & C` is `(A | B) & C` (#225). An IF operand that can no longer change the answer (the right of an AND already false, of an OR already true) is read but not evaluated, as on z/OS, so a step named there that never ran is no gap. A file the program opens EXTEND or I-O (`RealFilePlan.opens_existing`) is staged with the dataset's current records whatever its DISP, and DISP=MOD then does not prepend them again (`_write_output(holds_existing=)`). An omitted normal disposition is DELETE for NEW and KEEP for OLD/SHR/MOD, KEEP on a `&&` temporary being PASS, so a passed temporary survives a bare `DISP=SHR` reader. Exit 0 passed / recorded, 1 failed, 3
incomplete (a gap). Needs `lucille.cobol.jcl` (the `jcl` extra), which the
runner image installs.

`generate --real-files` (level-2 suite, not with `--per-paragraph`) and
`run --branch-coverage FILE` (coverage.md) landed the same day. The runner's
tests jobs pass `--branch-coverage` (suite `coverage`, the whole document: its
`traceCut` says the trace passed the cap and the counts stop there), generate suites
marked `"level": 2` with `--real-files` (suite `files`: the data and golden
files the `.cut` names, base64) and run the manifest's `jobs` with
`lu mock job --generate-inputs` (job `report` and `files`).

**`--trace DIR` on `lu mock job` and `lu mock app run` (2026-11-29).**
`JobOptions.trace_dir`: each COBOL step's `lu mock run` also gets
`--case "step <NAME>" --trace-json DIR/<STEP>.<PROGRAM>.trace.json
--branch-coverage DIR/<STEP>.<PROGRAM>.coverage.json` (`runner._trace_flags`;
the step's suite has exactly one case, which `--trace-json` requires), and
the step's result names the files it wrote (`StepResult.trace`, `.coverage`,
in the job report too). The trace `run` also prints is cut from the step's
log (`_without_trace`), which keeps its last 8,000 characters only.
`app run --trace DIR` gives each job `DIR/<JOB>/` (`<JOB>.<n>` for a job run
again, as `expected/` does) and writes `DIR/path.json`
(`runner.write_execution_path`, `PATH_VERSION = 1`): every step of every job
in the order it ran (`job`, `step`, `program`, `kind`, `status`, `rc`) with
`trace` and `coverage` relative to DIR for the COBOL steps; the report's
`execution_path` is that file. `write_execution_path` also writes the page to
read, `DIR/path.md` (`jobstream/path_report.py`), and the console names that
one (`runner.readable_path_of`): a table of the steps, then for each traced
program the paragraphs before its main loop, each distinct route of one pass
with the number of passes that took it, and the paragraphs after. The loop is
read from the trace alone: its head is the first paragraph entered more than
once, the end is the tail of paragraphs entered once; a paragraph of a program
called for real (an entry with a `file`) is prefixed `called program:`; a
trace file that cannot be read gets a "No trace was written" section. A
program whose outer paragraph repeats (CardDemo's CBSTM03A, driven by
`0000-START` and GO TOs) gets long, uneven routes: the page shows them as
they are. It also writes the source pages (`jobstream/source_view.py`):
`DIR/<JOB>/<STEP>.<PROGRAM>.html` is the program's source (`trace.programFile`,
split with `split_source_lines`) with each line marked from the step's two
files, the way a coverage report shows it: `ran` with its count (trace entries
on that line; an entry with a `program` ran on that line of a program called
for real and counts on that program's page; one with a `file` only is a
copybook's and is left out), `miss` (the coverage file's
`statements.uncovered`), `part` (a line that ran holding a decision with an
outcome not covered; each outcome's count is printed after the line), and
unmarked otherwise. The lines that continue a marked statement take its mark
(`_continued`: fixed format, up to the next marked line, a line starting with
a verb or a phrase word of `_STARTERS` or `END-`, area A, or a period); the
harness's `UT-ORIGINAL-ENTRY` paragraph is not listed; a program called for
real gets a page of its own, `DIR/<JOB>/<STEP>.<PROGRAM>.<CALLED>.html`, from
its entry in the coverage file (`programs[1:]`, `programFile`) and its trace
entries, named in `path.json` as the step's `called` list and linked from the
step's page, the index and `path.md`; a step whose source cannot be read gets
no page. The trace places a called program's statements itself:
`format_trace_json(called=)` (`run._called_line_maps`: PROGRAM-ID to its
source file name and its instrumented-to-source line map) writes such an entry
with `file`, `line` and `program`; before, those entries were read against the
program under test's own line map and named a copybook and a wrong line. Each
step with a page names it in `path.json` as `source`, `path.md` links it, and
`DIR/index.html` lists every step with the links (the console names it:
`runner.source_view_of`). The pages are self-contained (inline CSS, light and
dark) and every value goes through `html.escape`. `job --trace DIR`
writes the same files for its one job. Utilities and stubs have no trace. A
`--work-dir` that does not exist is now created (it was a traceback).
Walk-through on AWS CardDemo: `docs/mock/whole-app.md`,
`examples/mock/carddemo-whole-app/`.

The job runner also takes, from `JobOptions` (2026-11-17, for `app run`):
`carry` (a folder every surviving non-temporary dataset is written back to
when the job ends, a deleted one removed; per-dataset framing and LRECL kept
in `.lucille-mock-layouts.json`), `stubs` (program -> `StubSpec`: a step whose
program has no source ends with `rc` and writes each output DD as
`copy DD [DD ...]` / `empty` / `file PATH`; a stub with `steps` stands for
those `JOB.STEP`s only, even a SORT or IEBGENER the runner emulates) and
`mocks` (program -> MOCK header -> body, swapped into the step's suite by
`apply_mocks`; a header the suite lacks is a note). Same day, for every job
run: an EXEC of a PROC that was not found is a gap (it used to vanish and
the job passed with nothing run); a relative GDG generation is one dataset
(`dataset_key`: `X(+1)` and `X(0)` are `X`, a PDS member kept); an
IKJEFT01/1A/1B step whose in-stream SYSTSIN runs one program runs that
program (`launched_program`); a dataset written without a coded LRECL takes
the writing COBOL program's record length (measured from its FD layout) or a
copy's input LRECL, so a later SORT can split it.

Every file the runner writes or removes outside its work folder under a
dataset's name (the carry folder, `--expected` on `--record` and compare,
the data folder for a generated input) goes through `catalog_file` (#155):
a name holding `/`, `\`, `:` or NUL, `.`/`..`, or one that does not
resolve directly inside the folder (an absolute path) is refused, nothing is
written or unlinked for it, and the run reports one gap
`dataset '<name>' is not a dataset name: ...` (verdict `incomplete`).
A generated input refused this way is not listed in `generated_inputs`,
and `app run --record` copies a listed one from the catalog to the app's
inputs folder only through `catalog_file` on both sides (#212).
Before, `DSN=../X` was carried next to the catalog and `DSN=/abs` replaced
the folder outright, for writes and for the delete of a dataset the job
deleted.

## `lu mock app init [ROOT]` / `lu mock app run [APP.toml] [--record]` (2026-11-17)

`cli/commands/app.py` -> `jobstream/app.py`. A whole batch application
module, run as one. `map_application` walks ROOT (or `--jcl` / `--src` /
`--copybook-path` / `--proclib`): JCL files with a JOB card are jobs, JOB-less
JCL members make their folder a PROC library, `.cbl/.cob` folders are
sources, `.cpy/.copy/.cbk/.dcl` folders copybooks. Each job is read by
`lucille.cobol.jcl.parse_jcl` with those PROC libraries (the same reader the job
runner uses, so the datasets match what a run sees). Order: lucille jcl's
lineage rules (`lucille.jcl.lineage`), applied to those datasets -- a job runs
after every other job that writes a dataset it reads (anywhere in it), and a
job whose last DD on a dataset deletes it after every other job that uses it;
ties keep file order; a cycle is broken at its first job in file order, with a
note. On parser-eval's six jclstream decks (37-39 jobs) the order breaks no
`build_lineage` dependency, and the outside inputs equal its
`external_inputs`. A DD's role comes from its DISP (`app._role`; the parts
and their z/OS defaults from `lucille.jcl.api.effective_disposition`, which
`runner._disposition` wraps): NEW / MOD
write, OLD / SHR read, except a utility's output DD (SYSUT2, SORTOUT /
SORTOFnn, SYSLMOD, a compiler's SYSLIN / SYSPUNCH) and a file the program
only OPENs OUTPUT / EXTEND (`datasets.dd_open_modes`), which write in place;
SYSLIB is a library, no role; a library whose member some step writes is
made inside (#505). Outside inputs: read before written in a job, written by
no job; `generate = "layout"` when the first reader is a COBOL program with
source (the job runner's `--generate-inputs`), `"lines"` otherwise (numbered
placeholder lines, LRECL wide). Results: written, read by no other job.
Per program with source: steps, DB2 tables (`ExecSQLStatement.tables`) and
the resource MOCKs (SQL, CICS, DLI, CALL, MQ, ACCEPT; `resource_mocks`) of the
first case of `lu mock generate --seed N --real <subprograms>`, i.e. exactly
what the job runner's step suite would carry. Per step program with no source
and not emulated: a `[[stub]]` copying the step's input DDs to each output
dataset (or `empty`). A SORT / IEBGENER step `utility_gap` says the runner
cannot emulate (no SYSIN, control cards in a dataset, an IEBGENER statement
`sort_tasks.iebgener_plan` refuses) gets a `steps_only` stub. `write_app_toml` / `load_app_toml`: paths relative to the
file; a `[[program.mock]]` is `mock = 'SQL "SELECT A"'` plus a literal
multi-line `body`.

`run_application`: one work folder with a `catalog/` the outside inputs are
copied into; each job runs through `run_job_stream` with `data=catalog`,
`carry=catalog`, `expected=expected/<JOB>`, the stubs and mocks. `--record`
(`generate_inputs` on) first writes the `"lines"` inputs that are missing,
clears each `expected/<JOB>/`, and copies the inputs the job runner generated
back to the inputs folder, so the compare runs read the same records. A job
that gaps does not stop the next (a dataset it should have written then
gaps its reader). Report: each job's report plus `name` and `new_datasets`,
`generated_inputs`, `first_failure` (the first job not passed / recorded),
`verdict` (incomplete > failed > passed / recorded). Exit 0 / 1 / 3 as
`lu mock job`. The CLI hands `engine.suite_engine.ENGINE` to the runner
(`JobOptions.engine`, `map_application(engine=)`): each COBOL step calls
`engine.generate_suite` and `engine.run_suite` in process, its output going
to the step's log through `_console.capture` (no `redirect_stdout`). Until
2026-12-15 the CLI handed `cli.main.main` itself and a step re-entered the
command line.

Checked 2026-11-17 on all 18 parser-eval job streams (copied out of the
repo): the six jclstream decks (37-39 jobs each, no COBOL source: 11 stubbed
programs, 12 SORT steps with no SYSIN) and twelve COBOL shops (estate,
shop-large, shop-replacing, lineage-big: 8-10 jobs, 16-56 programs, up to 148
resource mocks) all `--record` and then pass a second run; an edited input
fails the first job that reads it and every job downstream. Not modelled:
the outside inputs' real contents (put the files in the inputs folder).

**Relative GDG generations and more utility statements (2026-12-15, M5 F29,
F30, F47).** `jobstream/gdg.py`: the base name still holds a GDG's newest
generation (what the end-of-job comparison checks), and `JobRun.gdg`
(`GdgGenerations`) keeps the others: every `(+n)` a step wrote
(`_keep_written_generation`, so `(+1)` still reads its own records after
`(+2)`), and the data folder's `BASE(0)` / `BASE(-n)` files (`BASE(0)` is
also read as the base when no `BASE` file was given; `(-n)` reads its file,
and without one still reads the job-start generation as before). A
generation whose records no LRECL fits is kept whole
(`Generation.unsplit`, `gdg_previous_unsplit`). With `carry`, a GDG the job
wrote a generation of is rolled: the folder gets `BASE(0)` = newest,
`BASE(-1)`, ... down to the oldest given (`_carry_generations`), and the
job-start `BASE(g)` files are not copied back over them.
`jobstream/utilities.py`: sort keys and INCLUDE fields in PD, FI, FL
(IEEE, 4 or 8 bytes), UFF and SFF besides CH/ZD/BI; `SortPlan` runs
SKIPREC/STOPAFT, INCLUDE/OMIT, INREC, SORT, SUM FIELDS=NONE (first record
of each key; any other SUM is a gap) in DFSORT's order; the CH order table
is `runtime._ebcdic.EBCDIC_TABLE`; `control_statements(lines, verbs)` reads
IEBGENER's verbs too. `jobstream/sort_tasks.py`: OUTFIL (FNAMES / FILES,
INCLUDE / OMIT, SAVE, BUILD / OUTREC; a SORTOUT no OUTFIL names still gets
the main task's records), JOINKEYS (FILE=F1/F2 or F1=dd, ascending keys,
REFORMAT with `?`, JOIN UNPAIRED[,F1][,F2][,ONLY]; the joined records are
what the main task reads), IEBGENER `GENERATE` + `RECORD FIELD=(len,
pos|'literal',,out)` (a conversion, IDENT, LABELS, EXITS or MEMBER is a
gap), and `check_sort` covering all of it (`app.utility_gap` calls it).
`runner._run_utility` is split into `_run_copy`, `_joined_input`,
`_run_outfil`. VSAM / IDCAMS
and SORT control cards in a control-library member are modelled since
2026-11-18 (below).

2026-11-18: an IMS batch region (`PGM=DFSRRC00,PARM='DLI|DBB|BMP,X,PSB'`)
runs program X, like a TSO launcher (`runner.LAUNCHERS`, built from
`lucille.jcl.api`'s `TSO_LAUNCHERS` / `IMS_LAUNCHERS`, through
`lucille.cobol.jcl`'s `effective_programs`); DDs in `app.SYSTEM_DDS` (STEPLIB,
JOBLIB, IMS, DFSRESLB, IMSACB, DFSVSAMP, IEFRDER, IMSLOGR, DBDLIB, PSBLIB) are
never a program's input or output. `map_application(scenario_inputs=True)`
(CLI: on unless `--random-inputs` or `--no-mocks`) then calls
`write_scenario_inputs`: each `layout` input with no file in the inputs
folder yet is written there from `datasets.program_files` for its first
reader (lucille cobol's `--scenarios all --real-files` records, every
scenario one after another) and becomes `generate = "scenarios"`. The
inputs folder's parent is excluded from the walk only when it is inside
ROOT and not ROOT itself.

Probes (2026-11-18): `map_application(probes=True)` (CLI: on unless
`--no-probes` or `--no-mocks`) then calls `write_probes`: each program with
source gets `datasets.program_files` records for every DD it reads that is
not an outside input (a dataset an earlier step or job writes, `&&` temps
included), written to `probes/<PROGRAM>.<DD>` beside the inputs folder and
listed as `[[program]] probes = { DD = "path" }`. `run_application` passes
them as `JobOptions.probes`; `JobRun._step_files` appends the file to the
step's staged input (`steps/<STEP>.<DD>.probed`), in record and compare runs
alike, so a guard in a later stage sees values on both sides of its test
even when earlier stages never hand it such records. The same records go
into both runs, so a dataset that differs differs because of the source.

VSAM and IDCAMS (2026-11-18, found on AWS CardDemo, whose load jobs
DELETE / DEFINE a KSDS and REPRO a sequential file into it): an `IDCAMS`
step runs `jobstream/idcams.py` (`Idcams` over `runner._StepCatalog`):
DELETE (8 when not cataloged; AIX / PATH / GDG names hold no records), DEFINE
CLUSTER (KSDS / ESDS / RRDS, KEYS, RECORDSIZE; 12 when cataloged), DEFINE
GDG / NONVSAM and BLDINDEX as no-ops, DEFINE ALTERNATEINDEX (NAME, RELATE)
and DEFINE PATH (NAME, PATHENTRY) recorded as names for the base cluster
(`Idcams._relate` -> `_StepCatalog.relate` -> `JobRun.paths`, carried job to
job as `path_of` in the layouts file; `JobRun.base_of` follows them when a
COBOL step reads or writes through the name, unless a file of that very name
exists; no index is built, the program's own keys order the records), REPRO INFILE / INDATASET to
OUTFILE / OUTDATASET (into an empty KSDS loaded in input order, a key not
above the last one rejected with 8 and ERRORLIMIT reached a gap; into a
non-empty KSDS merged in key order, a duplicate key dropped with 8 unless
REPLACE; REUSE resets a cluster defined REUSE, a gap on a non-empty one
defined without it, #510; to a sequential DD fitted to its LRECL, else
one record length or lines), LISTCAT / PRINT / VERIFY (no records change;
#438: `LISTCAT ENTRIES(n ...)` gives 4 when a named entry is not cataloged,
IDC3012I, `LISTCAT LEVEL(hlq)` 4 when no cataloged name is under the level,
a bare LISTCAT 0; `PRINT INDATASET(n)` / `VERIFY DATASET(n)` give 12 when
`n` is not cataloged, and `INFILE(dd)` / `FILE(dd)` when a dataset the DD
names does not exist (`_StepCatalog.dd_exists`; DUMMY and instream count as
there); a generic, member or generation name, an entry type other than
CLUSTER / NONVSAM that the catalog cannot tell, CREATION / EXPIRATION and
an operand these commands do not take are gaps), SET MAXCC / LASTCC
(0 to 16, else a gap; at 16 the rest of the SYSIN is flushed, #326)
and IF ... THEN ... ELSE with DO ... END, so `LISTCAT ENT(x)` then
`IF LASTCC NE 0 THEN DEFINE CLUSTER (...)` defines a missing cluster once;
anything else (REPRO's FROMKEY and COUNT, ALTER, ...) is a gap. A generic DELETE name deletes every cataloged match
(`*` one whole qualifier, not the first; `%` one character; RC 8 when none
matches); `HLQ.A*`, `**` and MASK are a gap (#325). Deleting a PDS, by
DELETE or `DISP=(...,DELETE)`, deletes its `NAME(member)` datasets, and a
library exists while a member does (`JobRun.delete_dataset`, #371). DEFINE
CLUSTER takes KEYS / RECORDSIZE / REUSE from `DATA (...)` over CLUSTER's;
an operand that is not read nor a space or placement one
(`_DEFINE_PLACEMENT`) is a gap (#387). The step's RC is MAXCC.
A trailing `-` continues a command on the next record after a blank, a `+`
continues the value too, so `MY.DATA.SE+` / `T` is `MY.DATA.SET` (#251). A
cluster is kept as
fixed-length records of its RECORDSIZE maximum, and the catalog remembers
it (`JobRun.vsam`, `VsamCluster`) in the carry folder's layouts file, which
`_load_inputs` now reads back (framing, LRECL, cluster) instead of copying
it in as a dataset. A COBOL step's INDEXED file on a DD
(`plan_real_files(keyed=True)`, `StepFile.keyed`) is real: the dataset's
records are staged as fixed records of the program's record length
(`_keyed_input`, `records_of`), loaded and saved through the program's keys
(dsl.md, `USE REAL FILE` of an INDEXED file), and the whole file written
back (`holds_existing`). A utility's SYSIN may be a dataset (a PDS member
such as `X.CNTL(REPROCT)`, `_control_lines`); SORT replaces SYMNAMES symbols
(`apply_symnames`: a field `NAME,p,l[,f]` and a character constant
`NAME,C'text'`) and does `OUTREC FIELDS=` / `BUILD=` (`outrec_plan`;
`sort_data(out_length=)` fits the built records to SORTOUT's LRECL; a field
may carry its format, `p,l,ZD`, as a symbol gives it, and a ZD field an
`EDIT=(pattern)` of `T`, `I` and literal characters, `_edited`; a sign `S` is
a gap). `INCLUDE COND=(...)` and `OMIT COND=(...)` (`include_plan`) select the
records before the sort: comparisons `p,l,f,OP,operand` (CH, ZD, BI; EQ NE GT
GE LT LE; a `C'...'` constant, a number or another field) joined by AND and
OR, AND first; a nested group, another format, COND=ALL, or a record limit
(SKIPREC, STOPAFT) beside it is a gap. `check_sort` is what `app init` asks
before it decides to stub a SORT step. A CH
key (SORT or MERGE) is compared by each byte's EBCDIC value (code page 037,
`_EBCDIC_ORDER`), as DFSORT on z/OS compares it: blank and specials, lower
case, upper case, then digits (#535); the records themselves are not
changed, and equal keys keep their input order. X'00' and X'FF' keep their
value, so LOW-VALUES and HIGH-VALUES headers and trailers still sort first
and last. A CH key holding any other byte that is not printable ASCII (a
COMP field, a tab, a non-ASCII character) is a gap naming the key, its
first 16 bytes and the hint to declare binary data as BI (`_ch_value`):
comparing some keys translated and the rest raw would give
an order neither code has. ZD and BI keys compare as numbers. The
control statements are read quote-aware (#211): a `C'...'` constant keeps
its case, `''` in it is one apostrophe, a blank, comma or parenthesis in it
is part of it, and a SYMNAMES symbol inside it is not replaced. Each line's
remark (after the operand field's first blank) is dropped before a
continuation is joined, so the operands on the next line count (#410). A
known verb alone on its line (DFSORT's `END`) starts a statement with no
operands rather than continuing the one before (#536); any other one-word
line still joins it, and so does any line after a trailing comma, semicolon
or colon, verb or not (DFSORT reads it as a continuation; the mark stays in the joined operands, so `60:` / `9,3)` is
the OUTREC column `60:9,3`, #538). A semicolon separates operands as a
comma does (`_split_top_level`); one inside a parenthesised list
(`FIELDS=(1,1;CH,A)`), which DFSORT does not document, is a gap, and so
is an OUTREC operand left with a trailing `;` (named as coded). A
nonblank, non-`*` column 1 is a label (DFSORT's Label Field, #541): it
ends at the first blank and is dropped, the rest starts a new statement
whatever its verb (an unknown one is then a gap as coded), and a label
alone on its line is skipped. A control verb coded from column 1
(`SORT FIELDS=...`) is that label, so the step is a gap saying so
(`SORT SORT FIELDS=...`, a label spelled like a verb, still runs). A
continuation line starting in column 1 is a gap: DFSORT requires it blank
and takes no label there. Column 72 is read (`_StatementReader`, #546):
nonblank after an operand that runs to column 71 (a constant's blanks up to
it included), the next line goes on in column 16, blank or not, when
columns 2-15 are blank, else at its first nonblank in columns 2-15 (IBM's
"Continuation lines"); nonblank after a statement that ended before
column 71, the next line is all remark. A constant left open at the end of
a line with no column-72 mark is a gap (DFSORT has no other way to
continue one), as are a comment line after the mark, a mark on the last
line, and a mark after an operand ending in `,` `;` `:` before column 71.
Outside a constant a blank in column 16 (or a blank line) ends the operand
and the rest of the line is a remark: fine after an operand complete at
column 71, an unreadable statement after a broken one. `apply_symnames`
replaces symbols in columns 1-71 only; a replaced line that takes part in
a column-72 continuation, or whose operand runs past column 71, is a gap (a
remark pushed past it is cut). Reading stops at `END`, as DFSORT's does: what follows it is exit
routines' object code, not statements (`MODS` belongs before `END`); a
`MODS` line there is still kept, so the step stays a gap. A
newline-framed dataset read by a RECORD SEQUENTIAL file is staged as fixed
records of the program's record length (`_input_file(record_length=)`,
`_newline_framed`: the recorded framing, else lines that are not a whole
number of records), so a text file given with `--inputs` (CardDemo's
DALYTRAN.PS) does not shift a byte per record.

`app init` (same day): an IDCAMS step's reads and writes come from its
commands (`_idcams_uses`, the opens in `_IDCAMS_OPENS`: REPRO INFILE /
INDATASET a read, OUTFILE / OUTDATASET a write whatever the DISP; PRINT
INFILE / INDATASET and VERIFY FILE / DATASET a read, abbreviations
IFILE / IDS / DS included, a FILE or INFILE through its DD; each name in
LISTCAT ENTRIES (ENT, `LISTC`) a read, so the job that makes the entry runs
first, a generic name skipped, and so is a name the same job writes
(`_without_own_listings`: the create-if-missing idiom LISTCAT, IF LASTCC NE
0 THEN DEFINE, REPRO makes the entry itself); DEFINE CLUSTER a write, DEFINE
ALTERNATEINDEX / PATH a write of its NAME (so it is no outside input),
BLDINDEX INDATASET a read, DELETE a deleting read (not of an alternate index
or a path),
a SYSIN dataset a read), not its DDs, and it is never stubbed; a SORT whose SYSIN or SYMNAMES
is a control-library member is not stubbed when the member is under the root.
An outside input `X(MEMBER)` with a file named MEMBER under the root that is
not a program, copybook or JCL (`ctl/REPROCT.ctl`) is copied into the inputs
folder (`_member_inputs`, `generate = "member"`); of several such files the
one nearest the root, when it is alone at that depth (CardDemo keeps a second
`REPROCT.ctl` in a sub-application). A folder given to `app init` (`--jcl`,
`--src`, `--copybook-path`, `--proclib`, `--data`) is taken from the current
folder when it exists there, else from under ROOT (`commands/app._given`;
`app init app --jcl app/jcl` used to map `app/app/jcl`).
`--order JOB,JOB,...` (repeatable) writes `[app] order`: `app run` runs those
jobs in that order, a job named twice running twice, its second run's
outputs under `expected/<JOB>.2/` and reported as `<JOB>.2` (the README
sequence of CardDemo runs TRANBKP before and after the nightly posting).
On CardDemo with the README order, every job but the first TRANBKP (its
TRANSACT.VSAM.KSDS does not exist yet on an empty system, a JCL error on
z/OS too) runs through on the sample data. A COBOL step's files include
those of the programs it CALLs that run for real (`_step_files(reals=)`:
CBSTM03A reads its four VSAM files through CBSTM03B; a file name two of
them declare stays with the first). parser-eval's 12 module tasks, the
runner alone: see log.md.

### Real data and mainframe signs (2026-11-29)

`run --signs native|mainframe` (default native) compiles the program with
`compile_source(mainframe_signs=True)` (`.okf/mock/runtime.md`): signed
DISPLAY fields are read and written with the mainframe's sign characters.
`job --signs` sets `JobOptions.signs`, and each COBOL step's `run` gets
`--signs mainframe` (`runner._sign_flags`); `app init --signs` writes
`[app] signs = "mainframe"` (absent when native; any other value is a
`ValueError`, which `app run` reports as a usage error), and `run_application`
hands it to every job. `jobstream/signs.py` holds the two forms: an input the
runner generates from a layout (`_generate_input`) is rewritten to the
mainframe's form (`to_mainframe`, the overpunched sign bytes of
`RealFilePlan.specs`: zoned, signed, not SIGN SEPARATE), and so are the
scenario inputs and probes `app init` writes (`datasets.program_files(signs=)`,
with the plans `plan_real_files` gives for the program). A SORT's ZD key
(`utilities._zoned`) reads both forms in either mode.

`app init --data DIR` (repeatable; `jobstream/real_data.py`, `app._real_inputs`):
each outside dataset with no file in the inputs folder and a file of its name
(without case) in a DIR is copied or converted into the inputs folder, `generate = "file"`;
it runs before the generated inputs, which skip a dataset that has a file. When a
reading COBOL program's 01 record layout is resolved (`jobstream/linked_inputs.py`,
`resolve_reader_record`), `convert_real_input` decodes EBCDIC files including
`COMP-3`/binary fields through `lucille.cobol.api.RecordDecoder`, flags PII fields
via `classify_view_fields` (warning when `--mask-pii` is off; masking non-key PII
when `--mask-pii` is on), and re-encodes to GnuCOBOL ASCII (`CONVERTED_LAYOUT`).
Decode errors, trailing bytes (`REFUSED_DECODE`), or ambiguous `REDEFINES` overlays
without an explicit `[[input]] view = "..."` (`REFUSED_VIEW`) fail honest and write
nothing. The view is read back by `app init --force`: `commands/app._replaced_inputs`
loads the app.toml being replaced and hands `map_application` its views
(`input_views`) and the datasets it brought in from `--data` (`reimport`). A dataset
with a file in the inputs folder is otherwise left alone; with `--mask-pii`, the
`reimport` ones are converted again, so the copy made before masking was asked for
does not keep its PII (a file the user put there is in no app.toml as `"file"` and
is never rewritten). The reader's `RECORD KEY` span (`resolve_reader_record`,
`real_files.key_range`) is kept out of the mask, so a masked file still matches the
files that look it up. An ASCII file of newline-ended records that does not decode
as fixed-length records (`utilities.line_framed`) is a text file: copied as it is (CRLF line ends as LF; the CR does not count toward the line's
width, `real_data._lines_fit`, and `line_framed`/`split_records`/`_records_of` drop the CR and keep LF)
without `--mask-pii` (as before layouts were used; the run hands it to a
fixed-length file record by record), decoded line by line and written back as lines
with it.

What `--mask-pii` guarantees: a dataset with no reader layout is refused, never
copied unmasked (`convert_real_input`, `record is None`). Besides the record key,
the mask leaves the bytes key links read (`linked_inputs.link_spans`, one scan of the
repository when the first file is masked; `keep_spans`), so a child's `CUST-SSN`
still finds its customer. Only a link whose two datasets both have a real file
(in `--data` or already in the inputs folder, `app._kept_spans`) keeps its bytes:
one with an end that is generated or absent joins nothing real, so its fields are
masked like any other. The mask covers the fields the import classified
(`classify_view_fields`, passed to `mask_rows` as `categories`), so a field the
selected `REDEFINES` view names innocently but another view names as PII is masked
too. A re-import that is refused removes the earlier unmasked
copy, whatever the case of its name, and says so (`app._after_real_input`); the
source in `--data` is untouched. `reimport` and `view_retry` only come from an
app.toml whose inputs folder is this run's, and only for a file that is still the one
init wrote: `app init` records the SHA-256 of each inputs file it writes on its
`[[input]]` (`sha256`, and `masked = true` when written with `--mask-pii`;
`app._stamp_inputs`), and `_replaced_inputs` keeps an entry (`_Replaced.kept`) only
while the file has that digest. A file changed since or put there by hand is named on
stderr and neither rewritten nor removed; one left as it was keeps its record and its
`generate = "file"`. Under `--mask-pii` an unmasked copy init made whose source is no
longer in `--data` is removed with a note, a refusal removes every file of that name
in any case, and a `--data` file that is the inputs file itself is skipped. With no
`--data` at all, `--mask-pii` stops (`app._refuse_unmasked_without_data`, a
`ValueError` naming the datasets and asking for `--data`) while an unmasked import
init made remains, before anything is written. When a file of the dataset's name in
another case is in the folder and is not init's (`app._foreign_variants`), the
dataset is not brought in again and neither file is touched, with a note. Recorded
views are put on the mapped entries before any of this (`_real_inputs`), so a view
survives an init with no `--data` or a skipped file. `_stamp_inputs` tells the files
this init wrote by size and modification time (`_file_marks`), hashes only those
(`file_digest`, in pieces), and keeps the recorded digest of a kept file without
reading it; a file only rewritten for its signs keeps the `generate` and `masked` of
its import with the new digest. `AppMap.written_now` (dataset to `generate`) is what
this init wrote, and `commands/app._report_init` counts from it, not from the
`generate` restored from the earlier app.toml. `view_retry` is the datasets with a
`view` that the earlier init generated records for (`linked`, `scenarios`): the real
file replaces them, where otherwise an existing file stops the import.
Without a COBOL reader layout, `convert_real_input` falls back to CP037 text
conversion (`CONVERTED`) and refuses binary bytes (`holds_binary` / `REFUSED`).
When `--signs` is omitted on `app init`, `signs.detect_mainframe_signs` and EBCDIC
conversions auto-select `signs = "mainframe"` with a note (passing `--signs native`
keeps native); the files copied earlier as they were, in GnuCOBOL's form, are then
rewritten in the mainframe's (`real_data.normalize_signs`, `app._signs_to_mainframe`),
since one mode holds for the whole module; that covers a file `--mask-pii` wrote
again in GnuCOBOL's form and one brought in through a `REDEFINES` view. `app init
--force` without `--signs` keeps `signs = "mainframe"` from the app.toml it replaces
when that one used the same inputs folder (`_replaced_inputs`), since the files kept
there were written in that form. When a later init switches a native app to
`mainframe`, the files an earlier init wrote and that are unchanged (`kept`) are
rewritten too (`app._kept_native`); a file init did not write is left and named in a
note. A file brought in in GnuCOBOL's form while the app already is `mainframe` is
normalized as well, mode change or not. `--subset N` (`real_data.subset_linked_inputs`,
`linked_inputs.apply_real_subset`) cuts every file a link looks up (and every file no
link touches) to `N` records and keeps of a file that looks others up only the records
every one of its targets still holds, each link checked until nothing more goes; only
the datasets this run brought in are cut. A file already in the folder is read but
never changed, and the records it looks up, and those these look up in turn down
every chain of links, are kept beyond `N` and through the checks (`real_data._pinned`). The files that shrink, and the key-linked files
`write_linked_inputs` generates, are written as a set (`real_data.publish_together`:
each staged beside its target under a name of its own, registered for cleanup before
it is written; the file being replaced is set aside by hard link (`_set_aside`),
and if a move fails the ones made are undone by renaming those back (`_put_back`),
never by writing the old bytes again; a backup that cannot be put back is kept as
`*.lucille-backup` and named in the error). A failed scan is not "no links":
`apply_real_subset` then cuts nothing and adds a note. A text file is cut by whole lines (the framing each
file was brought in with is passed on). When outside
datasets remain unpopulated and share cross-file keys in the scan (`linked_inputs.write_linked_inputs`
via `lucille.scan.api.build_testdata(charset=Charset.ASCII)`), `app init` writes
key-linked synthetic inputs (`generate = "linked"`) before falling back to per-program
scenarios. Only a link with both ends still to generate counts: against a dataset that
has its file already (in any case of its name), generated keys would not be the keys
it holds. The set is all or nothing: when no records could be built for one of its
datasets, none is written or marked `linked`, and a note names the one missing. The scan runs
in a scratch database, closed before its folder is removed (Windows). During `job` / `app run`, `jobstream/diagnostics.py` (`clock_filter_notes`)
flags RC=0 COBOL or `SORT` steps that read non-empty input and write 0 bytes while
referencing `CURRENT-DATE` / `ACCEPT FROM DATE` or date `INCLUDE`/`OMIT` cards when
`LUCILLE_MOCK_CURRENT_DATE` is unset. A date card is an `INCLUDE`/`OMIT` with a
constant that starts with a year (`C'2020...'`) or a DFSORT date operand (`DATE1`,
`&DATE1`); `DATE` inside another constant (`C'UPDATE'`) is text. A SORT's input is
counted as staged, `DD *` records included. A converted file has no newlines and no LRECL;
`JobRun.records_of(key, reader_lrecl)` reads a dataset with neither, that is a whole
number of the reader's records, in the reader's record length and keeps that length
for later readers: the reader is the program's INDEXED file (`_keyed_input`) or the
cluster a REPRO loads (`Idcams._target_lrecl` sets `Catalog.input_lrecl` while the
input is read). Anything else stays a gap ("record length unknown"); a fixed
sequential program file already took the bytes as they are.

### The step's PARM and its return code (2026-11-30)

A COBOL step's program gets the step's `PARM=` (`JobRun._parm`,
`runner.parm_moves`): when its PROCEDURE DIVISION USING names one record
whose first field is a halfword binary length (`entry_parameters.
entry_parameter_fields`), `step_suite(parm=)` drops the generated MOVEs to
that record's fields and sets the length to the text's length and the fields
after it to the text, in order; a step with no PARM passes length 0. A record
of any other shape keeps its generated values. Since 2026-12-15 the step's
suite asserts nothing about the return code: it is run with
`RunSuiteRequest(return_codes=True)`, its one case prints an `RC` marker, and
the step takes `TestResult.return_code` (`runner._return_code`); before, a
dummy `EXPECT RETURN-CODE TO BE 0` failed on any nonzero code and the runner
dug the value out of the failure text. Any failure the case reports is now
the program's own. The step's log shows the code in place of the pass line
(`_log_with_return_code`: `[RC 4] step NAME`, `1 run, return code 4`).

### `lu mock carve PROGRAM [--trace FILE | --trace-dir DIR] [--boundaries FILE]` (2026-12-03)

`cli/commands/carve.py` -> `jobstream/carve.py` (`carve_from_files`, `carve_suite`,
`extract_carved_routes`, `find_step_trace`). Groups a step trace's loop passes by
distinct paragraph route (reusing `path_report.routes`), pairs each route with
recorded broker boundary events (`runtime/broker.py`), emits inline `ROWS` blocks
or companion `FROM CSV` files above `--max-inline-rows` (default 10), labels every
carved assertion with `*> CHARACTERIZATION: carved from <JOB>.<STEP> (route N, K pass(es))`,
and emits `VERIFY PARAGRAPH <defining_para> WAS PERFORMED AT LEAST ONCE`. Supports
`--json` output and refuses to overwrite an existing `.cut` without `--force`.

A companion CSV is named `<suite stem>-route<N>-<category>-<key slug>-<sha8>.csv`,
so two suites in one folder, or two keys with one slug, never share a file. A
value is inlined unquoted only when the whole of it is a number (`" 123 "`
stays text). When a bare `PERFORM <entry>` does not reach the routes' defining
paragraphs (an initialization paragraph that falls through into the loop), the
case performs the entry `THRU` the program's last paragraph (`entry_thru`,
`CarveResult.entry_thru`); a paragraph neither form reaches is reported in
`CarveResult.notes`, which the command prints. Events several routes share are
attributed to each of them and marked with a `NOTE` comment
(`shared_event_paragraphs`): the trace does not say which pass made a call.
Since 2026-12-15 (M5, F31) an event that carries `RecordedEvent.pass_id`
(1 for the loop's first pass) goes to the route that pass took alone
(`path_report.pass_routes` lists each pass's route in order) and is not
counted as shared; a `pass_id` past the trace's passes falls back to the
paragraph. `--copybook-path` (and the config's list, through
`_apply_config_to_args`) reaches `entry_thru` / `carve_suite` /
`carve_from_files` as `copybook_paths`: the program is copybook-expanded
before its paragraphs are ordered, so a route paragraph a COPY brings in is
found instead of being reported as unreachable. A paragraph two SECTIONs
share is keyed `X OF S` once the program is normalized; the trace names it
`X`, so reachable names are compared by `flow_targets.bare_name`.

Also added in Phase 2: `lu mock clean --cache` (also active under `--all`) clears
compiled-binary cache slots via `runtime.binary_cache.clear_binary_cache`, and
`lu mock affected --run` / `--watch [--interval SEC]` (`watch_affected`) polls
watched COBOL/copybook/`.cut` files and re-runs affected suites on edit.
A watched file that is deleted counts as changed, like a new or modified one.
`clean --cache` names the cache slots it could not remove and exits with
findings. `lu mock run` gives a suite with `USE REAL SQL` a broker handler
(`_real_sql_broker`: one SQLite database per case) and closes it after the run.

Job-stream details from the same review (`jobstream/`): an alternate index
answers to every PATH defined over it (`VsamAlternateIndex.path_names`), a
BLDINDEX checks each output dataset, and a catalog change IDCAMS makes is
reported to the step's catalog (`metadata_changed`). A degraded copy-through
keeps the framing its inputs are known to have (`_framings`), so a later
fixed-length reader still gets padded records. The scheduler importers treat
Control-M condition names as case-sensitive, read a CA-7 job name whole, and
resolve TWS predecessors after every application is read, by operation number
inside the application that owns it. `real_data` compares link keys on the
record body (a line without its line ending, padded as the reader sees it), and
under `--mask-pii` a text field that groups key bytes with other bytes is
masked and gets only its key characters back (`_partly_protected`); a packed or
binary field on a key still stays whole.

## `lu mock app diff [ROOT] [--base REF] [--hook]` (2026-11-18)

`cli/commands/app.py` (`_cmd_app_diff`) -> `jobstream/app_diff.py`
(`app_diff`, `format_app_diff`). Copies the git top (with `.git`) to
`scratch/new`, maps the module there (`map_application`, inputs folder:
`--inputs`, else the first of `app/inputs`, `data`, `inputs`) unless the
checkout has an `app.toml`, copies `new` to `base` and runs
`restore_base`: `git checkout --no-overlay -q BASE -- .` there, so a file
the change added (a new program, the new name of a renamed one) is removed
from `base` too (#91; overlay mode left it to shadow the base's copy).
Untracked files stay, and `app.toml` and the inputs folder are put back
as the change has them (files added inside included), so both runs read
the same records; the checkout writes a private copy of the index
(`GIT_INDEX_FILE`), so in a `git worktree` checkout, whose copied `.git`
file points at the user's gitdir, the user's staged files stay staged; `run_application(record=True)` in `base`,
copies `base`'s expected folder into `new` and compares. `differs`
(`differing_datasets`) = the datasets whose last comparison in the compare
report is `differs`/`missing`/`new`: the run compares a dataset after every
job that writes it, and the last of those jobs decides, so a dataset one
job leaves different and a later job writes back the same is not in it
(CardDemo: POSTTRAN changes the account file's cycle debit, INTCALC zeroes
it). Those go in `restored` (`restored_datasets`, "differs after job A, the
same after job B"), which the text prints under "Not in that list". A GDG
generation (`A.B(+1)`) is a new dataset each time, so one that differs
keeps its base name in `differs` whatever a later generation does; `gaps`
= steps with status gap/abended/failed, tagged "in both runs" / "at BASE
only" / "with the change only".

Only the jobs the change can reach run (`jobstream/app_reach.py`,
`reached_jobs`), unless `--all-jobs`. Two closures, both wider than the
truth: by name (`reached_members`: a member is reached when it is a
changed file or its upper-cased text spells, as a whole word, the file
name, stem or PROGRAM-ID of a reached member, which covers COPY, CALL
'X', EXEC PGM=, EXEC PROC and a member named on a DD with no parse; a job
is reached when its JCL member is), then by dataset (`dataset_closure`:
down to every job that reads or writes a dataset a reached job writes,
`LIB(MEMBER)` as `LIB`; then up `AppJob.after`, so the kept jobs find
their inputs). With no `app.toml` the module is mapped three times
(`_reached_job_files`): a light map of every job
(`map_application(light=True)`: no program parsed, a DD's role from its
DISP alone, no run order) gives the jobs the change reaches by name
(`directly_reached`) and every job sharing a dataset with them whatever
the roles (`sharing_jobs`, wider than `dataset_closure`); an accurate map
without mocks of those near jobs only (`only_jobs=`) gives
`reached_jobs`; then the map with mocks of the kept jobs (the folders
still the whole checkout's). `map_application` lists the PROC libraries
once for all jobs (`JclParser(library=library_members(...))`). With an
`app.toml`, `run_application(only=)`. A given order is
kept among the reached jobs. A change to `app.toml` or a file of the
inputs folder reaches every job (`reached_jobs` returns None); a change
no job reaches runs nothing (`AppDiff.unreached`, the text says so and
names `--all-jobs`). What it cannot see: a program name built at run time
whose literal appears nowhere. `AppDiff.jobs_total` (JSON `jobs_total`)
is the module's job count, `order` the jobs that ran. Measured
(parser-eval, 2026-11-29, 4 CPUs): hard module under 500 programs 400 s
-> 22 s (1 of 168 jobs); at 5,000 programs 23 s (1 of 800 jobs; over
7 minutes before the light map); the 36 change questions at base size
give the same datasets with and without `--all-jobs`.

`_share_generated_inputs`: the recording run generates placeholder lines
for an outside dataset with no file; those files are copied into the
changed tree before the compare run. Without it the second run found the
dataset missing, its step gapped, and the job's outputs were reported as
different for any change (CardDemo: INTRDRJ1/2's FTP datasets).

`format_app_diff` prints the answer first (the datasets that differ),
then the restored ones, then one sentence on what ran ("Ran 3 of 290 jobs
... in this order"), then the steps that did not run; `list_lines=` (the
hook: `HOOK_LIST_LINES`, 15) cuts each list after the answer, never the
answer.

`--hook` (the cobol-testing plugin's `UserPromptSubmit` entry in
`plugin_hooks/hooks.json`, timeout 600): silent unless the prompt matches
`asks_about_datasets` (dataset / DSN), `git diff --name-only BASE` lists a
COBOL / copybook / JCL member (`changed_sources`) and the root has a JOB
member (`job_members`). `order_from_text`: the longest comma-separated
list (3+ names, capitals) of job names in the prompt is the order. Cache:
`$(git rev-parse --absolute-git-dir)/mockymock/app-diff.json`, keyed by
`change_fingerprint` (base commit, diff, order). Any exception exits 0 with
nothing printed. Budget (`_app_diff_hook`, `lucille.core.hook_budget`):
after `DIFF_HOOK_BUDGET` (120 s; `LUCILLE_HOOK_BUDGET` seconds, `0`/`off`
none) a timer thread prints `_out_of_time` as the hook's context ("not
finished after N s ... run it yourself and wait: `lu mock app diff
[--order ...]`"), removes the hook's scratch folder and ends the process
with 0, so the prompt is not held to the 600 s limit for nothing. On parser-eval's 12 CardDemo module tasks the hook alone,
fed the task prompt, is 12/12 exact at about 27 s a task; without the
prompt's job order (dependency order) it is 7/12.

## `lu mock datasets TARGET... [-o DIR]` (2026-11-18)

`cli/commands/datasets.py` -> `jobstream/datasets.py` (`program_files`,
`write_program_datasets`) and `jobstream/app.py` (`write_job_datasets`, which
needs `map_application`; it lives there so `datasets` does not import `app`).
`program_files(source, command, scenarios="all"|"branches"|"happy")` runs
`lu mock generate --scenarios S --rows N --real-files` in a temp folder and
joins each read file's `data/<PROG>/<n>-<FILE>.dat` in scenario order, keyed by
FD / SELECT name, with the DD each ASSIGN names (`ddname_of_assign`).
For COBOL targets: one file per read file, named by DD. For JCL files or
folders: `map_application(jcl=..., engine=None)` (PROC folders under
`--root` found too), then one file per outside input, named by DSN, from its
first reader's `program_files` (one generate per program) or
`placeholder_lines` when the first reader is a utility, has no source or has
no file for that DD (with a note). Existing files are kept unless `--force`.
`--random` is `scenarios="happy"`. Exit 0 written, 1 nothing written, 2 bad
arguments (missing target, COBOL and JCL mixed, no lu jcl for JCL).

## `lu mock screens FILE.screens` (2026-12-05)

`cli/commands/screens.py` -> `dsl/screen_script.py` (`parse_screens`) and
`engine/screen_chain.py` (`prepare_session`, `ProgramBuilder`, `run_screens`).
One user session at a CICS terminal against the real compiled programs; the
format of the file is in `dsl.md`, the session in `runtime.md`, the COBOL in
`splicer.md`. Order: read and parse the file (missing or unreadable: exit 2,
on stderr); `prepare_session` builds the `CicsSession` and reports what the
setup lines name wrongly (a missing CSD or FILE, no transaction, no program
for START, a PROGRAMS / COPYBOOKS / MAPS path that is not there, a FILE
that reads both as lines and as blocks with neither LINES nor FIXED, a
TESTDATA folder `engine/screen_testdata.served_files` cannot use: no
`testdata.json`, written as EBCDIC, read with `--signs mainframe`, a file
with no key, or no CICS file answered) before
any compiler is looked for; then `ensure_toolchain`, a
sandbox under the toolchain's `WORK_ROOT` (`--keep-sandbox` keeps it), a
`ProgramBuilder` and `run_screens`. Copybook paths: the file's COPYBOOKS, then
`--copybook-path`, the project config only when both are empty, the system
copybooks always (`_apply_config_to_args`). `--signs mainframe` compiles with
mainframe signs for FILE records that are transcoded z/OS data.

`engine/screen_chain.py`: `ProgramBuilder.build(program)` builds each program
once: a one-case suite that PERFORMs the program's main line, checked with
`run_static_checks(..., real_cics=True)` (every case becomes a session task,
`engine/real_cics.expand_real_cics` gives it a `MockDirective(real_cics=True)`
per reachable EXEC CICS site), `build_instrumented`, `compile_source`. A
program that is refused or does not compile is returned as its reasons.
`TaskExecutor` is the `CicsChainRunner` executor: one `run_binary` per hop
with a `CicsTask` as broker handler; a program that cannot run abends the task
with `AEI0` and its reasons go to the journal. `check_turns` pairs each TURN
with its transcript and checks the EXPECT lines against the last screen, the
programs that ran, the last RETURN's TRANSID and the abend code; an abend no
`EXPECT ABEND <code>` line of the turn expects adds a failed check
(`_unexpected_abend`: a RETURN TRANSID nothing runs gives ATNI with no program).
`ScreensResult.passed` needs every turn to have run and passed and no problem
in the journal (a command not emulated, a failure the program does not
handle, a file with no FILE line, a non-zero exit).

Report: text (`_text_report`: a PASS / FAIL / SKIP line per turn, each check
with its line, the screen of a failed turn, or of every turn with
`--show-screens`, then `problems:` and a count) or `--format json`
(`ScreensResult.to_dict`). Exit 0 passed, 1 failed or could not run, 2 bad
file. Known limits (2026-12-06, CardDemo: 17 of 17 online programs run):
HANDLE labels are never taken (an ABEND under a HANDLE ABEND is a problem);
LINK and backout are emulated (runtime.md), XCTL at a linked level with a
COMMAREA is a problem.

Static CALLs (2026-12-06): `ProgramBuilder._check` re-runs the check until
no refused CALL can be linked: `_unmocked_calls` reads the names from the
UNMOCKED_CALL fixes (the entry program's in `unmocked_reasons`, a linked
program's only in `problems`), `_link_calls` copies each callee's source (only one whose resolved path is under a PROGRAMS folder, `_own_source`: a link leading outside stays a refused CALL)
beside the `.cut` (USE REAL CALL reads only paths under the `.cut`'s folder
or the source's, relative) and `_suite_text` adds a `USE REAL CALL "X" FROM
"X.cbl"` per callee. A callee is a program under PROGRAMS (`source_of`) or a
Language Environment service in `LE_SERVICES` (today `CEEDAYS`,
`runtime/le/CEEDAYS.cbl`: COBOL, pictures YYYY/YY/MM/DD/DDD, Lilian day,
the z/OS condition token with "CEE" in EBCDIC bytes so CardDemo's hex 88s
match). `build_instrumented`'s `extra_sources` (real programs, the hexdump
helper) are written to `<work>/<program>/linked/` and passed to
`compile_source(extra_sources=...)`; before 2026-12-06 they were dropped.
CardDemo's COACTUPC, CORPT00C and COTRN02C build this way (CSUTLDTC ->
CEEDAYS). COACTVWC's two `0000-MAIN-EXIT. EXIT.` no longer refuse:
`duplicated_paragraph_names` leaves out a name every body of which is only
plain EXIT / CONTINUE (`_inert_body`). `_own_source` copies a callee only
when its resolved path is under a PROGRAMS folder, and returns that resolved
path, which `_link_calls` then reads (a link swapped after the check is not
followed; CodeRabbit round 2 on PR 119).

`TESTDATA "<folder>"` (2026-12-05): `prepare_session(script, base, *,
mainframe_signs, data)` passes the run's `--signs` and a list that takes one
line per CICS file the folder answered; `run_screens(..., data=)` puts them
in `ScreensResult.data` (`"data"` in the JSON, `  data  ...` lines before
`problems:` in the text report).

`--save-data DIR` (2026-12-06): with no TESTDATA line it is a problem before
anything is built; after `run_screens`, `_save_data` calls
`screen_testdata.save_files(base / TESTDATA, DIR, session.vsam_store,
session.data_sources)` and appends its `saved FILE: N records` lines to
`result.data`, or its refusal to `result.problems` (the scenario then
fails); an `OSError` while writing becomes such a problem too, so the
scenario's report still comes out. When the scenario failed
(`result.passed` false) nothing is written and a data line says so. CardDemo: eight scenarios, 73 turns, 115 checks, 17 of 17 online
programs (`accounts.screens` and `tranadd.screens` added; `billpay.screens`
now TESTDATA only, its `data/` folder removed).

## `lu mcp [--root DIR] [--cobol-tools SPEC] [--timeout S]` (2026-11-18)

An MCP server on stdin/stdout, so agents outside Claude Code (Cursor, GitHub
Copilot, Codex) can drive the runners. Needs the `[mcp]` extra
(`lucille[mcp]`, which pins the SDK below 2).

* `src/lucille/mock/agent.py` -- `MockyTools(root, timeout)`: one plain
  method per tool, no SDK import. Each runs `python -P -m lucille.mock <cmd>` in a
  child process with `cwd=root` and stdin closed (`-P` keeps the root off
  `sys.path`, so Python files planted there are never imported, #150; the
  other `-m lucille.mock` children, `affected`, `run --execute` and the
  runner's `DEFAULT_COMMAND`, pass it too), and returns `command`,
  `exit_code`, `outcome` (`EXIT_MEANINGS`, from each handler's docstring),
  `report` (the command's JSON: stdout for `run --json` / `affected --json`,
  a temp `--json-report` file for `app run` / `job`), and the last
  `OUTPUT_LINES` (120) of stdout as `output` and stderr as `messages`. A
  path outside `root`, or a missing input, is `MockyToolError`; so is a run
  past `timeout` (default 1800 s) and a cancelled one. The child starts in
  its own process group and `_wait()` polls it every `_POLL_SECONDS`
  (0.25 s): past the timeout, or once the call's cancel flag is set
  (`cancel_on(event)`, per thread), `runtime._proc.kill_tree` kills the whole
  tree (cobc, test binaries, a docker client) and reaps it (#244). A child
  process because a run compiles
  and runs COBOL for minutes and prints as it goes: a hung case or a crash
  costs the call, not the server.
* Tools (`MOCKY_TOOLS`, 18): `run_tests` (`run`), `affected_tests`
  (`affected`), `init_tests` (`init`), `run_job` (`job`), `app_init` /
  `app_run` (`app init|run`), `generate_datasets` (`datasets`),
  `lint_tests` (`lint`), `generate_tests` (`generate`), `test_dependencies`
  (`dependencies`), `list_suites` (`suites`), `mutate_tests` (`mutate`),
  `test_report` (`report`), `carve_tests` (`carve`), `explain_code`
  (`explain`), `check_setup` (`setup --check`), `app_diff` (`app diff`),
  `run_screens` (`screens`). Read-only (`readOnlyHint`): `lint_tests`,
  `test_dependencies`, `list_suites`, `explain_code`, `check_setup`.
  Idempotent: those, `run_tests`, `affected_tests`, `mutate_tests`,
  `app_diff`. Flags passed on: `run_tests` `coverage`, `branch_coverage`
  (the `--branch-coverage` file comes back under `branch_coverage`; `_run`'s
  `files` takes any number of `(flag, key)` JSON files), `trace`, `signs`;
  `app_init` `data`, `mask_pii`, `signs`; `run_job` `signs`,
  `allow_degraded`; `app_run` `allow_degraded`. `signs` is an enum
  (native, mainframe).
* Hardening (2026-12-15): every value passed on (case, tag, name, job,
  since, code, a path) that starts with `-` is `MockyToolError` before any
  child starts (`_value`), so a case named `--keep-sandbox` is never read as
  the flag; a root file named `-x.cbl` given by absolute path goes as
  `./-x.cbl`. The child's environment is `runtime._proc.scrubbed_env()`:
  names matching `SENSITIVE_ENV_RE` (`RUNNER_*`, `LEGACYLENS_*`, `TOKEN`,
  `SECRET`, `PASSWORD`, `PASSWD`, `API_KEY`, `PRIVATE_KEY`, `ACCESS_KEY`,
  `CREDENTIAL`) are dropped; the runner's suite children use the same
  function. Output is decoded as UTF-8 with `errors="replace"`, so a
  DISPLAY of EBCDIC or binary data cannot fail the call.
* `src/lucille/mcp/mock.py` -- the SDK side, in the shared `lucille.mcp`
  package. `build_server()` starts from the COBOL server
  (`lucille.mcp.cobol.build_server` over a `Workspace(root)` with the disk
  facts cache, `--cobol-tools` as its `--tools` spec, warm-up thread started)
  and adds the 18 tools, appending `INSTRUCTIONS` to the COBOL ones. The
  server is named `lucille`. `--cobol-tools none` serves the 18 alone.
  `add_mock_tools` registers the first seven, `_add_suite_tools` and
  `_add_app_tools` the rest; shared argument types (`Program`, `Cut`,
  `CopybookPaths`, `Signs`, `AllowDegraded`) keep the schemas alike.
  `run_stdio()` serves through `lucille.mcp.cobol._serve_stdio`, so a client
  that closes stdin still gets every answer it is owed. Its `off_loop`
  answers a cancelled request at once and sets that call's cancel flag, so
  the run stops within a poll instead of running on for up to `timeout`.
* Tested in `tests/mock/unit/test_mcp_server.py` (argv per tool, path guard,
  report files, an in-memory session with and without
  the COBOL tools, the command's own errors) and
  `tests/mcp/test_mock_server.py` (#244: a cancel, a timeout and a
  cancelled MCP request each kill the child and its grandchild). No Docker.

# Jobstream IDCAMS AIX & `USE REAL SQL` lint (2026-12-03)

* `lu mock lint` and `lu mock run` validate `USE REAL SQL` cases through
  `engine/real_sql.py` (refusing `UNTRANSLATABLE_SQL`, `REAL_SQL_DDL_NOT_FOUND`,
  `REAL_SQL_SEED_NOT_FOUND`, and `REAL_SQL_PATH_OUTSIDE_ROOT`) and allow
  targeted `MOCK SQL` overrides alongside real SQLite execution.
* `jobstream/idcams.py` tracks `VsamAlternateIndex` (`KEYS(len off)`,
  `UNIQUEKEY`/`NONUNIQUEKEY`, and `DEFINE PATH` links) on `VsamCluster`, and
  `BLDINDEX` validates `UNIQUEKEY` uniqueness against the base cluster's records
  (returning CC 4 on duplicate keys for a `UNIQUEKEY` AIX, CC 0 for
  `NONUNIQUEKEY`).

# Phase 4 CLI, config, fail-closed utilities & schedulers (2026-12-03)

* **`project/config.py`**: recognizes `[mock.dialect]` (`DialectConfig`) and
  `[mock.profiles.<name>]` (`MockProfile`) in `lucille.toml` (documented in
  `ai/skills/lucille-mock-setup/reference/settings.md`).
* **`lu mock run` (`engine/run_suite.py`)**: prints the assertion-quality
  summary line (`format_assertion_quality_line`) and embeds
  `summary.assertionQuality` in `--json-report`.
* **`lu mock job` & `lu mock app run` (`cli/commands/job.py`, `cli/commands/app.py`, `jobstream/runner.py`, `jobstream/app.py`)**:
  unsupported `SORT`/utility control statements now fail closed by default
  (`status="gap"`, `verdict="incomplete"`). Passing `--allow-degraded` opts
  into explicit copy-through (`status="degraded"`, `trust_verdict="degraded"`,
  populated `degraded_steps` / `degraded_jobs`).
* **`lu mock report --mainframe-output DIR` (`cli/commands/report.py`)**:
  passes offline z/OS JES spool and dataset dumps to `report/l4_oracle.py`.
  A spool downloaded in binary is read as CP037 EBCDIC (`runtime._ebcdic.
  DEFAULT_CODEPAGE`); one with no line ends is cut into 133/121/81/80-byte
  print records, and an ASA carriage-control column in front of a
  `__LUCILLE__` marker is dropped (2026-12-15, F32).
* **Config and number checks (2026-12-15, F52)**: `suites`, `clean` and
  `journal` read the project config without having `--copybook-path` or
  `--seed`, so `main._READS_CONFIG` names them: a malformed `lucille.toml`
  stops them with exit 1 (`--no-config` still runs them). `lu mock job`
  refuses `--timeout` or `--rows` below 1 as a usage error naming the flag
  (checked in `_cmd_job`, so the message is not argparse's usage line), and
  fills `--copybook-path` / `--seed` from the config through
  `_apply_config_to_args` like every other command (`--seed` defaults to
  None, then 0).
* **`lu mock app init --scheduler FILE [--scheduler-format auto|controlm|ca7|tws]` (`cli/commands/app.py`, `jobstream/schedulers.py`)**:
  imports read-only batch scheduler exports (Control-M XML, CA-7, TWS/IWS, plus
  custom parsers via `register_scheduler_importer`) into `app.order` when
  `--order` is not given.

`lu mock screens` dispatches to `engine.ims_chain` (`prepare_ims_session`,
`run_ims_screens`) when `script.is_ims` (2026-12-07): same exit codes and
report, `--save-data` still needs a TESTDATA line, so it is refused there.
Its `ProgramBuilder` gets `ims=script.is_ims`, so only an IMS scenario's
programs have their DL/I CALLs answered by the session.

2026-12-09 (bug hunt 1209): `lu mock run` passes `[mock.dialect]` to the compile; both the native and the Docker toolchain take it (a stand-in compile without the parameter gets none). `lu mock app` leaves out the folder holding the inputs and expected folders only when it holds nothing else (`jobstream.app._app_folders`), so a checkout keeping its code under `app/` (CardDemo) is mapped. `app diff` with no step run in either run reports a problem naming the toolchain (`app_diff._nothing_ran`, exit 2) instead of "No catalogued dataset comes out different"; an unknown `--order` job is a usage error (`OrderError`). `[wrappers.NAME] wraps = "dli"` programs count as IMS call names (`project.config`).

CodeRabbit on PR 140 (2026-12-09): `lu mock run`: SELECT OPTIONAL is looked for in the declaring USE REAL CALL program and matched to the whole COBOL name. `lu mock app`: the probes folder beside the inputs is left out of discovery. `app diff`: an unknown --order job is a usage error on the full-map path too; "nothing ran" says when every step was bypassed, names the toolchain only when a step could not run, and lists the gaps. `[wrappers.*]` with the no-SSA layout (1,2,3) is a DL/I wrapper for the mock.

CodeRabbit on PR 140, second review (2026-12-09): `app diff` "nothing ran" names the toolchain reason and still lists the gaps. `apply_real_subset` sizes records by `max(length, lrecl)`, so a short READ INTO record keeps its full LRECL.

## 2026-12-09 second bug hunt

- `lu mock run` stages a VB (RECORD VARYING) FROM file through
  `_stage_fixture` (GnuCOBOL record headers; [splicer](splicer.md)).
- `lu mock generate` passes `MockConfig.dli_orders` (DL/I wrappers with their
  own argument order, `project.config._dli_orders`) to `ProgramContext`.
- `lu mock job`: a step reading `G.H(0)` / `G.H(-n)` after a step of the
  same job wrote `G.H(+1)` reads the job-start generation
  (`JobRun.gdg_previous`, kept by `_keep_previous_generation`, read through
  `previous_generation`), as z/OS fixes relative numbers at job start.

Second 2026-12-09 install/CLI bug hunt:
- `app diff` reports a problem when no step running a changed program ran (an IEFBR14 or
  SORT step that ran no longer makes it "no difference").
- `app init`: a control member's file skips empty namesakes, prefers a ctl/cntl/parm folder or
  suffix at a tie, and names a remaining tie in the notes.
- `setup --check` shows the toolchain choice as `[ USE]`, not `[  OK]`.

CodeRabbit on PR 142 (2026-12-09): `lu mock app` picks a control member by the folders below the application root only (`_control_like(path, root)`). `app diff` checks that a changed program ran only when every changed file is a program source (`_changed_programs`; a copybook may reach any program). In a job, generation 0 of a GDG kept when (+1) is written keeps its layout (`gdg_previous_layout`), so a utility reading `(0)` gets its records framed; when there was none or it could not be read, a `(0)` read says so (`previous_generation_gap`) instead of reading the new generation.

CodeRabbit round 3 on PR 142 (2026-12-10): `app diff` keeps checking the changed programs when other files change too (only no program at all skips the check). A utility reading the job-start generation uses that generation's saved framing and LRECL (`_layout_of`).

2026-12-13 (bug hunt 1213): `USE REAL FILE` on an indexed file notes when GnuCOBOL's ASCII key order differs from a KSDS's EBCDIC order for the loaded keys (`run._key_order_note`); `[mock.dialect]` collating does not change it.

2026-12-14 (bug hunt 1214): stopping `lu mock affected` (the edit hook's time limit) or `lu mock run` stops the test program it started (`runtime._proc.stop_child` / `run_child`), the runner exits 130 on Ctrl+C, jobstream cut rewrites are atomic, and `affected` and the runner start Lucille through `core.selfexec.module_command`.

2026-12-17 (bug hunt 1217): `jobstream/utilities.py` treats CRLF as a line ending in `line_framed`/`split_records` (the CR is not record data, so a CH key no longer sees X'0D'), and `real_data._records_of` drops the CR the same way.
