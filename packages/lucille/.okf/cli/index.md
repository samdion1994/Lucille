---
type: Module
title: Top-level CLI router (lu)
description: lucille.cli -- the `lu` console-script entry point (`lu <language> <verb>` and shared top-level verbs), lazy per-language dispatch, retired-command aliases, and the golden command-line contract.
tags: [cli, router, lu, entry-point, retired-commands, golden-contract]
timestamp: 2026-12-31T00:00:00Z
---

# Top-level CLI router (`lu`)

`src/lucille/cli/__init__.py` implements the `lu` console script (`lu = "lucille.cli:run"` in `pyproject.toml`). It sits at the top of the layer stack (`cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`) and imports each target package lazily inside its dispatch branch so startup stays fast.

## Architecture and dispatch

```python
from lucille.cli import GROUPS, JCL_PROGRAMS, RETIRED, TOP, command_help, main, run
```

* **`run()`** — console-script wrapper:
  1. Calls `lucille.core.selfexec.run_module_if_asked` so a frozen binary re-invoked as a child module executes directly.
  2. Calls `lucille.core.tracing.from_env` to attach prefixed stderr tracing when `LUCILLE_CHILD_LOG` is set (used by `lu scan -v`).
  3. Invokes `main()` inside `lucille.core.interrupt.guard` (Ctrl+C -> exit 130; SIGTERM/SIGHUP -> 128 + signal) wrapping `lucille.core.closed_stdout.guard`.
* **`main(argv=None)`** — routes `argv` and returns an exit code (0 clean, 1 findings / gate / failed test, 2 usage or parse error):
  * Empty `argv` prints top-level help and returns `2`; `-h` / `--help` prints top-level help and returns `0`; `--version` prints `lucille <version>` and returns `0`.
  * **Language groups (`GROUPS`)**: `cobol`, `jcl`, `pl1`, `asm`, `mock`.
    * `lu <group>` with no verb prints group help and returns `2`; `lu <group> --help` prints group help and returns `0`.
    * `_run_group` dispatches to `lucille.<lang>.api.main(rest, prog=f"lu {group}")`, except:
      * `cobol` runs `_cobol_main`, which passes `lucille.workspace.api.cobol_commands()` and `lucille.workspace.api.stored_graph_parts` into `lucille.cobol.api.main`.
      * `jcl analyze programs` (and word-order alias `jcl analyze FILE programs`, normalized to `analyze programs FILE ...`) routes through `_cobol_main(["jcl", *rest], "lu")` because `lucille.jcl` cannot import `lucille.cobol`.
  * **Shared top-level verbs (`TOP`)**:
    * `mcp` -> `lucille.mcp.api.main(rest, "lu mcp", prepare_process=True)`
    * `scan` (including `--import-stats PATH` for production SMF/CICS/JCL/DB2 runtime stats), `entry-points`, `call-tree`, `metrics` -> `lucille.scan.api` (`main`, `entry_points_main`, `call_tree_main`, `metrics_main`)
    * `floorplan`, `docs`, `testdata`, `field-impact`, `pr-impact`, `slice`, `spec`, `bench`, `lsp` -> `_run_workspace` -> `lucille.workspace.api` (`floorplan_main`, `docs_main`, `testdata_main`, `field_impact_main`, `pr_impact_main`, `slice_main`, `spec_main`, `bench_main`, `lsp_main`; `TOP` uses plain-English one-line summaries for `field-impact`, `pr-impact`, `slice`, `spec`, and `lsp`)
    * `config migrate` -> `lucille.core.config.migrate_command`
    * `cache` (`info`, `clear`) -> `lucille.core.state.command`
    * `config`, `ask`, `init`, `defs` -> `_cobol_main([head, *rest], "lu")`
  * Unknown commands print `lu: unknown command ... (run \`lu --help\`)` to stderr and return `2`.
* **`command_help(group)`** — returns `{verb words: one-line help}` for `lu <group> --help`, injecting `JCL_PROGRAMS` (`analyze programs`) into `jcl` help and stripping `RETIRED` entries via `_listed`. For `mock`, `_print_group_help` also prints `lucille.mock.api.more_commands()`.

## Retired and deprecated aliases (`RETIRED`)

`lucille.cli.RETIRED` maps superseded command paths to their current replacement spelling (or `""` for hidden legacy commands with no replacement, such as `asm lint` / `asm analyze`):

* Retired commands remain executable (pinned in `tests/cli/golden_commands.tsv`) and are omitted from `--help` via `_listed` (and `lucille.cobol.cli.verbs.RETIRED` for COBOL's own help).
* `_say_retired(argv)` matches the longest 3- or 2-word prefix in `RETIRED` and prints one stderr notice: ``lu: `lu <old>` is now `<new>`; the old name still works.``
* Notices are suppressed when any quiet flag (`-h`, `--help`, `--hook`, `--boundaries`) or JSON output (`--json`, `--format json`, `--format=json`, including argparse-accepted long-option prefixes via `_wants_json` / `_is_flag_prefix`, stopping at `--`) is present, so programmatic callers and hooks never get polluted stderr.

## Golden CLI contract and tests

The command surface is an external contract consumed by plugin hooks, `.pre-commit-hooks.yaml`, GitHub Actions, and editor extensions:

* `tests/cli/golden_commands.tsv` pins every routed command path, its `--help` exit code, and its `usage: lu ...` program line. Regenerate only when intentionally adding a command (`python tests/cli/test_command_golden.py --write`); never remove or rename an entry without keeping a retired alias.
* `tests/cli/test_command_golden.py` checks every golden entry plus `EXTERNAL` flags required by external callers (`cobol lint`, `cobol check edits`, `jcl lint`, `mock affected`, `mock app diff`, `ask`) and `COBOL_ACTION_FLAGS`.
* `tests/cli/test_retired_commands.py` verifies every `RETIRED` entry stays in `golden_commands.tsv`, is hidden from help, names a real listed replacement, stays quiet under `--help`/`--json`, and produces equivalent output to its replacement.
* `tests/cli/test_controller.py`, `tests/cli/test_e2e_commands.py` (including `cobol format`, `cobol rename`, `cobol chunks`, `field-impact`, `pr-impact`, `slice`, `spec`, plus standalone end-to-end tests for `lu bench eval`, `lu cobol analyze ims-dli --dbd`, `lu cobol analyze codebase-graph --jcl`, `lu cobol analyze diff --expect`, `lu cobol lint --fix --dry-run`, `lu floorplan describe --fill --build`, `lu docs --enrich`, `lu mock improve`, and `lu testdata --ai`), `tests/cli/test_group_words.py`, `tests/cli/test_closed_stdout_e2e.py`, `tests/cli/test_bug_hunt_1210_cli.py`, and `tests/cli/test_issue_375_broken_parent_pyproject.py` cover dispatch, end-to-end execution, broken-pipe handling, and config edge cases.
