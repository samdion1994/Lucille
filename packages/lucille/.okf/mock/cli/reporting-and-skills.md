---
type: Module
title: CLI report, journal, dashboard, skills, and runner
description: Reference for lu mock report, journal, dashboard, skills (install, plugin, mode), and the LegacyLens oracle runner worker.
tags: [cli, report, journal, dashboard, skills, runner]
timestamp: 2026-12-19T00:00:00Z
---

# CLI `report`, `journal`, `dashboard`, `skills`, and `runner`

Reporting, assistant step journals, local status dashboard, Agent Skills / AI mode
management, and the LegacyLens change-impact oracle worker. See [../cli.md](../cli.md)
for the routing table.

## Contents

- [`report`](#report)
- [`journal`](#journal)
- [`dashboard`](#dashboard)
- [`skills` (`install`, `plugin`, `mode`)](#skills-install-plugin-mode)
- [`runner` (LegacyLens oracle worker)](#runner-legacylens-oracle-worker)

## `report`

```
lu mock report <program> [--cut PATH] [-o/--output PATH] [--json-report PATH]
  [--copybook-path DIR ...] [--execute] [--mutate] [--rerun]
  [--run-json PATH] [--coverage-json PATH] [--mutation-json PATH]
  [--mainframe-output DIR] [--journal PATH]
  [--scenarios happy|branches|all|none] [--seed N] [--timeout S]
  [--mutation-threshold PCT]
```

`cli/commands/report.py` -> `src/lucille/mock/report/test_report.py` (`ReportOptions` ->
`build_report() -> dict`) and `src/lucille/mock/report/html_report.py` (see
[../report.md](../report.md)). Produces a self-contained HTML report (default
`.lucille/<cut stem>.report.html` next to `.cut`) and always writes the underlying JSON
(to `--json-report`, else `html_path.with_suffix(".json")`). Passing the removed `--json`
flag is a usage error naming `--json-report` (`add_removed_alias`). Prints one line per
step; exits `1` when a case failed or the suite was refused, else `0`.

- **Static vs executed modes:** without `--execute`, `--mutate`, or pre-recorded JSON
  inputs, produces a static report (lint via `engine.checks.run_static_checks`, flow,
  rules, scenarios, dialect risks; verification level <= L0). `--scenarios none` skips
  `ProgramFixtureGenerator` (useful on large programs).
- **Execution and artifact reuse:** `--execute` / `--mutate` invoke `engine.run_suite` /
  `mutation.runner.run_mutation` (in scratch directories cleaned up after build; passing
  `config_argv()` when child processes are used). Before running, they check `.lucille/`
  for whole-suite saved `run.json` / `coverage.json` / complete `mutation.json` validated
  by `report.artifacts.fresh_result` (fingerprinting program, `.cut`, copybooks,
  `.equivalent.json`, referenced `USE REAL CALL`/`USE REAL FILE`/`FROM CSV`/`EXPECT FILE`
  files, and version). `--rerun` (`ReportOptions.reuse=False`) bypasses reuse. Passing
  `--run-json` / `--coverage-json` / `--mutation-json` consumes those files directly.
  A reused run with no saved coverage marks the coverage step `skipped`; an incomplete
  mutation outcome (`complete: false`) never passes `--mutation-threshold`.
- **L4 mainframe oracle (`--mainframe-output DIR`):** passes offline z/OS JES spool and
  dataset dumps to `src/lucille/mock/report/l4_oracle.py`. Binary spools decode as CP037
  EBCDIC (`runtime._ebcdic.DEFAULT_CODEPAGE`); spools without line ends split into
  133/121/81/80-byte print records, stripping leading ASA carriage-control columns before
  `__LUCILLE__` markers.
- **Journal path:** `--journal` defaults to `.lucille/<cut stem>.journal.jsonl` via
  `report.journal.default_journal_path` -> `report.artifacts.journal_path` (falling back
  to a legacy `<cut stem>.journal.jsonl` next to `.cut` if present).

## `journal`

```
lu mock journal --step NAME --summary TEXT [--cut PATH | --file PATH]
  [--status ok|warn|fail|skipped|info] [--command TEXT] [--decision TEXT]
lu mock journal --from FILE|- [--cut PATH | --file PATH] [--status ...]
```

`cli/commands/journal.py` -> `src/lucille/mock/report/journal.py` (hidden `TOOL_COMMANDS`).
Appends structured JSONL step entries documenting assistant decisions that `report` cannot
recompute.

- `--file` overrides `--cut`'s default path. `--cut` resolves via `_journal_suite`: an
  existing `.cut` is used directly; a program path resolves to its single suite
  (`discovery.find_suites`) or `discovery.default_suite_path` before generation; a
  non-existent `.cut` beside a same-stem program redirects to `default_suite_path` with a
  console note; multiple suites or unrecognized paths exit `1`.
- `--command` stores to dest `command_text` (avoiding collision with subparser dest
  `command`). Empty step/summary or unknown status exits `2` without writing.
- `--from FILE|-` appends a batch (JSON array or JSONL, mutually exclusive with single-entry
  flags). `journal.parse_batch` validates every entry (rejecting unknown keys) before
  writing; `--status` supplies the default status for entries omitting it, and existing
  `time` stamps (`YYYY-MM-DDTHH:MM:SSZ`, `journal.entry_time`) are preserved for replay/merge.
- Entries are written with `ensure_ascii=False`; `read_journal` splits strictly on `\n`
  (never `str.splitlines()`, which breaks raw U+2028/U+2029/NEL inside strings).

## `dashboard`

```
lu mock dashboard [--port N] [--no-browser] [--reports-dir DIR]
```

`cli/commands/environment.py` -> `src/lucille/mock/web/server.py`. Serves the local status
page on loopback `127.0.0.1` (host not configurable) until Ctrl-C, opening a browser unless
`--no-browser`. Strictly **read-only**: calls `runtime.status.probe()`, never
`ensure_toolchain()`. Exits `1` if the port is already bound. `--reports-dir` (default cwd)
controls where `*.report.html` files are discovered (`serve(reports_root=...)`). `--port`
defaults to `None` in argparse and resolves `web.server.DEFAULT_PORT` inside
`_cmd_dashboard` to avoid importing `runtime.docker_toolchain` at parser-build time. See
[../dashboard.md](../dashboard.md).

## `skills` (`install`, `plugin`, `mode`)

`cli/commands/skills.py` delegates to `src/lucille/mock/project/skills.py` and
`src/lucille/mock/project/ai_mode.py` (both imported lazily inside handlers).

### `lu mock skills install [--project] [--force] [--skill NAME ...] [--target claude|copilot|all]`

Copies the five packaged Agent Skills (`SKILL_NAMES`: `lucille-mock`, `cobol-analysis`,
`cobol-test`, `lucille-mock-setup`, `lucille-floorplan` — sourced from repo-root
`ai/skills/<name>/`, packaged into wheels at `lucille/_data/skills/` by `hatch_build.py`):

- Target directories (`resolve_target`):
  - `claude` (default): `~/.claude/skills/<name>` or `./.claude/skills/<name>` (`--project`).
  - `copilot`: `~/.copilot/skills/<name>` or `./.github/skills/<name>` (`--project`).
  - `all`: installs to both targets.
- **Fail-closed as a set:** checks all target directories before copying; if any exists
  without `--force`, raises `SkillTargetExistsError` and installs none.
- Skill integrity tests:
  - `tests/mock/unit/test_skill_commands.py` runs `--help` on every `lu` command/flag in
    shipped skill bash blocks.
  - `tests/mock/unit/test_agent_skills_format.py` pins frontmatter format rules.
  - `tests/cobol/unit/test_cobol_analysis_skill.py` checks `cobol-analysis` commands.
  - `tests/mock/unit/test_mock_setup_skill.py` pins `lucille-mock-setup/reference/settings.md`
    against all `lucille.toml` keys, AI modes, and `LUCILLE_MOCK_*` env vars.
  - `tests/mock/unit/test_mock_skill_content.py` pins `lucille-mock` workflow, modes, and
    requires every `reference/` file to be linked from `SKILL.md`.

### `lu mock skills plugin [DIRECTORY] [--force]`

Exports the `cobol-testing` Claude Code plugin as a self-contained **local marketplace**
(`project.skills.export_plugin`, default `<plugins>/claude-plugin`):
`.claude-plugin/marketplace.json` (`LOCAL_MARKETPLACE_NAME = "lucille-local"`, never
colliding with the repo marketplace `lucille`) plus `cobol-testing/` containing
`.claude-plugin/plugin.json` (`PLUGIN_MANIFEST`, pinned by
`tests/mock/unit/test_cobol_testing_plugin.py`, version = `lucille.mock.__version__`),
`hooks/hooks.json`, and `skills/<SKILL_NAMES>`. Fail-closed: `--force` replaces a non-empty
directory only when its existing `marketplace.json` names `lucille-local`.

### `lu mock skills mode [--set MODE] [--json]`

Reads or persists `ai_mode` in project config (`project/ai_mode.py`, stdlib-only so
`project/config.py` imports `MODES`/`CONFIG_KEY` without cycles):

- **Modes (`MODES`):** `hands-on` (propose and confirm each change), `guided` (default:
  narrate steps, pause at checkpoints), `hands-off` (run loop end-to-end, report once).
  `MockConfig.ai_mode is None` distinguishes unset from an explicit default for provenance.
- **Inviolable floor (`ALWAYS_ASK`):** even in `hands-off`, an assistant must always ask
  before editing `.cbl`, overwriting a `.cut` it did not write, turning a suspected program
  bug into a passing assertion, or acting outside the `lu mock` loop (pinned by
  `tests/mock/unit/test_ai_mode.py` and `tests/mock/unit/test_mock_skill_content.py`).
- **`--set` persistence:** `_rewrite_config` (locating the `[mock]` table and existing key
  via `_find_mock_mode_slot`) edits an existing `lucille.toml` in place (line-based via
  `lucille.core.atomic_write`, preserving comments/order), creates `lucille.toml` in cwd
  if none exists, and **refuses** beside a `pyproject.toml` defining `[tool.lucille]` (prints
  the TOML line to add rather than creating a shadowing `lucille.toml`).
- **Gotcha:** `--set` deliberately omits argparse `choices=MODES` and validates inside
  `_cmd_skills_mode` so `build_parser()` does not import `project.ai_mode` (pinned in
  `tests/mock/unit/test_cli_skills.py`).

## `runner` (LegacyLens oracle worker)

```
lu mock runner [--once] [--suite-timeout S] [--log-file FILE]
  [--log-format text|json] [--log-level LEVEL] ...
```

`cli/commands/runner.py` (hidden `TOOL_COMMANDS`) runs `src/lucille/mock/runner/jobs.py::serve`
to claim and execute LegacyLens oracle and integration-test packs (exits `130` on Ctrl-C;
container image in `docker/mock/runner/Dockerfile`, non-root Debian Trixie with native
GnuCOBOL 3.2 at `/opt/gnucobol`). See also [../runtime.md](../runtime.md).

- **`runner/client.py` (`RunnerClient`, stdlib `urllib`):** `claim(name)`
  (`POST /api/v1/runner/jobs/claim`, `None` on `204`), `download_pack(job)`,
  `report(job_id, payload)` with `X-Runner-Token`. HTTP errors raise `RunnerClientError`
  (`.status`). Redirects are followed only within the same scheme/host/port (or same-host
  `http` -> `https`), never on `POST`; any other redirect or malformed `Location` raises
  `RunnerRedirectRefused` (stopping `serve` immediately so the token never leaks).
- **`runner/jobs.py`:**
  - `extract_pack` refuses path traversal, symlinks, and packs > 200 MB; returns the folder
    holding `oracle.json`. `load_manifest` reads version 1 manifests (`kind`: `baseline`,
    `compare`, `tests`). Every suite `entry` and job `name` must be a plain filename.
  - Runs `lu mock` child processes via `lucille.core.selfexec.module_command` (`-P`) with
    `runtime._proc.scrubbed_env()` and `--suite-timeout`.
  - `baseline`/`compare`: optionally runs allowlisted `lu mock generate PROGRAM [--scenarios ...]
    [--real ...] [--real-file ...]` (all paths verified inside pack), then `run` with
    `--record-baseline` or `--baseline` + `--baseline-json`. Missing baseline or frozen
    `.cut` on `compare` records suite `error`.
  - `tests`: runs `--record-expectations` first when `"record": true`, then `run --json-report`
    and `--branch-coverage` (`traceCut` notes cap). Suites marked `"level": 2` generate with
    `--real-files` (returning base64 `files`); manifest `jobs` run `lu mock job --generate-inputs`.
  - Per-suite payload: `entry`, `cut_path`, `cut_text`, `exit_code`, `log` (tail 20,000
    chars), `duration_ms`, and `baseline`/`comparison`/`report` + `recorded`/`error`.
  - `serve` (delegating each claimed job's download/run/report cycle to `_execute_claimed_job`)
    retries unreachable backends, stops on `401`/`503`/`RunnerRedirectRefused`, and exits when
    the queue empties under `--once`.
- **`runner/logs.py`:** `JobLog(job_id)` records timestamped timeline events (tail-capped
  at `MAX_JOB_LOG_CHARS = 50,000`, posted as payload `log` even on download failure or crash)
  and mirrors them to the `lucille.mock.runner` logger (`extra`, prefixing `LogRecord`
  collisions with `field_`). `configure_logging` selects `TextFormatter` or `JsonFormatter`
  (stderr by default, or appending to `--log-file`).
