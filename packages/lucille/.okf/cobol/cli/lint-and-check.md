---
type: Module
title: CLI — lint and check Subcommands
description: Detailed CLI behavior for lint (commands/lint.py, _changed_files.py, _new_code.py, config/_lint_scope.py) and check / lu cobol check edits (commands/check.py, git baseline, Claude Code PostToolUse hook).
tags: [cli, lint, check, sarif, new-code, git, hook]
timestamp: 2026-12-19T00:00:00Z
---

# `lint` and `check` Subcommands

Covers `src/lucille/cobol/cli/commands/lint.py`,
`src/lucille/cobol/cli/commands/check.py`,
`src/lucille/cobol/cli/_changed_files.py`,
`src/lucille/cobol/cli/_new_code.py`, and
`src/lucille/cobol/config/_lint_scope.py`. For flags see
[../cli.md#subcommand-reference](../cli.md#subcommand-reference).

## Contents

* [`lint`](#lint)
* [`check` (`lu cobol check edits`)](#check-lu-cobol-check-edits)
* [See also](#see-also)

## `lint`

Runs `LintAnalyzer` ([../analysis/lint.md](../analysis/lint.md)): multiple
analyzers over one parse into one severity-graded finding list. Covers every
program unit by default (`--program` narrows).

### Rules, policy pipeline, and exit codes

* **Rule selection**: `--rule` choices include analyzer rules (`dead-code`,
  `unused-variables`, `move-type-check`, `io-sequence`, `linkage-check`,
  `recursion-check`, `complexity`, `dclgen-check`, `sql-cics-check`),
  bug-pattern rules (`truncation`, `subscript-range`, `next-sentence`,
  `perform-range`, `file-status`, `uninitialized`, `obsolete-verb`),
  compiler-check rules (`undefined-name`, `value-clause`, `data-layout`,
  `comparison`, `search-table`, `divide-by-zero`, `subscript-usage`,
  `procedure-structure`, `corresponding`, `arithmetic-operand`), code-pattern
  rules (`constant-condition`, `duplicate-branch`, `self-assignment`,
  `stop-run-in-subprogram`, `string-pointer`, `loop-variable`,
  `evaluate-other`, `nesting-depth`), `line-length`, and `call-check` (only
  active with `--callee-path` / `project.callee_path`, sharing a process-wide
  `CalleeResolver` cache `_LINT_CALLEE_RESOLVERS` and running
  `add_call_check_findings` before `apply_source_map`). Unknown rule IDs are
  rejected by argparse (exit 2). `--disable RULE` (`lint.disable`) subtracts
  rules.
* **Policy order in `_lint_one`** (after `add_parse_errors()`, source map, and
  `line-length`):
  1. `apply_severity_overrides` (`--severity RULE[/KIND]=LEVEL` / `lint.severity`,
     `_lint_severity_overrides`; bad value exits 2)
  2. `apply_suppressions` (inline `cobol-lint:` comments from each finding's
     origin file)
  3. `apply_baseline` (`--baseline` / `lint.baseline`, loaded once per process
     via `_load_lint_baseline`; missing file exits 1)
  4. `apply_new_code` (when `--new-code-since` is given)
  5. `--min-severity` (`_lint_min_severity`: default `warning` for text/github,
     `info` for json/sarif)
* **Parse errors as findings**: `_cmd_lint` runs `add_parse_errors()` over
  `result.errors` (`rule: "parse"`, `severity: "error"`); not in `RULES`, so
  `--rule` neither selects nor drops it.
* **`--write-baseline FILE`**: `_lint_one` skips baseline and severity filters,
  `_write_lint_baseline` writes `baseline_document` (paths relative to `FILE`'s
  folder), then trims for display; always exits 0 regardless of `--fail-on`.
* **Exit codes**: 0 completed, 1 `--fail-on` threshold hit, 2 unreadable / no
  AST / unwritable output / missing inputs / any multi-file failure (or single
  file exceeding `--max-file-bytes`).

### Copybook discovery, origins, and columns

* **Auto copybook discovery** (`lint._discover_copybook_path`): when no
  `--copybook-path` is given or configured, looks for conventional folders
  (`cpy`, `copy`, `copybook`, `copybooks`, `copylib`, `cpy-bms`) beside each
  named program's folder and under cwd (one level down, no tree walk), ordered
  nearest-first without repeats. Multi-file runs mark discovery automatic
  (`args.copybook_discovered`, even if empty up front for `--glob`) and
  re-order per file via `_own_copybook_order` so one file never changes
  another's copybooks. Explicit/configured paths keep their exact order.
* **Lenient expansion & copybook provenance**: `_do_parse` appends IBM
  stand-ins (`DFHAID`, `DFHBMSCA`) and uses `skip_missing_copybooks=True`
  unless `--strict-copybooks`. `_lint_copybook_item_names` derives copybook
  provenance across `program_units()` directly from `expansion_source_map` (no
  second unexpanded parse; `TestCopybookProvenanceCoversEveryUnit`) so unused
  copybook items grade `info` vs `warning` for program items.
* **On-disk columns & `origin`**: `lint` always stamps `origin` (`origin.file`,
  `origin.line`, on-disk `origin.column` via `_lint_column_offset` and
  `analysis.lint.fixed_format_column_offset`: fixed+fixed -> 7, fixed+free ->
  0, free+fixed -> 6, free+free -> 0, with `free_format_flags` for
  `>>SOURCE FREE`). `LintFinding.column_known=False` omits column in text.

### Multi-file runs, `--changed-since`, `--new-code-since`, and formats

* **Multi-file (`_lint_many`)**: triggered by >1 `FILE`, `--glob`,
  `--files-from`, `--changed-since`, or `--new-code-since`. Delegates input
  selection and `--exclude`/`lint.exclude` (`_lint_excluded`, fnmatch)
  filtering to `_select_lint_many_files()`. Runs `_lint_one_isolated` across
  `--workers` `lucille.core.isolated` processes (`_lint_files_parallel`; 1 =
  in-process), emitting output via `_emit_lint_many_text()`,
  `_emit_lint_many_sarif()`, or `_emit_lint_many_json()` (`{files, failures,
  summary}` in JSON, or a single SARIF log with failure notifications).
  `--profile` is ignored with a warning.
* **`--changed-since REF`** (`cli/_changed_files.py`): diffs
  `git merge-base REF HEAD` against working tree plus untracked non-ignored
  files (in an unborn-HEAD repo with no commits yet, diffs against the empty
  tree via `_changed_files.unborn_head_base`, sha1/sha256). Includes programs
  that transitively `COPY` or `EXEC SQL INCLUDE` any changed copybook; programs
  whose COPY scan fails log at debug and are treated as naming no members.
* **Revision flag guard**: `--changed-since`, `--new-code-since`, and
  `check --since`/`--baseline` reject values starting with `-`
  (`core.cli_flags.git_revision`, exit 2; also enforced inside
  `_changed_files.changed_files`, `_new_code.new_code_since`,
  `check.merge_base`, and `check.tree_listing`).
* **`--new-code-since REF` & `--scope`** (`cli/_new_code.py`,
  `config/_lint_scope.py`): `new_code_since()` parses `git diff -U0 -M` (+
  untracked files) into `NewCode`. `apply_new_code` drops findings for
  `new`-scoped rules outside changed lines (`LintReport.outside_new_code`).
  `--scope` (`parse_scopes`, `_lint_prepare_scopes`, `scope_of`: `RULE/KIND` >
  `RULE` > default `new`); `_lint_selection` scans only changed files when
  `every_rule_new`, else all candidates.
* **Output formats & CI**:
  * `--format text`: `file:line:column: severity [rule] message`, `note:` for
    caveats/failed rules.
  * `--format github`: `::error`/`::warning`/`::notice` (`_github_path`
    relative to `$GITHUB_WORKSPACE`, `_github_escape`).
  * `--summary-file FILE` (`_write_lint_summary`): delegates row aggregation and
    Markdown table rendering to `_collect_summary_rows()` and
    `_format_summary_tables()`, appending a Markdown summary (up to
    `_SUMMARY_FINDING_LIMIT` = 200 findings) e.g. `$GITHUB_STEP_SUMMARY`.
  * GitHub Action: `actions/cobol-lint/action.yml` +
    `scripts/cobol/github-action/lint.sh` (`design/cobol/github-action.md`).
    Pre-commit hooks in `.pre-commit-hooks.yaml`: `cobol-lint` and
    `cobol-lint-changed`.

  * `--fix` / `--dry-run`: runs `analysis.lint_fixer.fix_lint_report` on
    single-file (`_apply_lint_fix_single`) and multi-file (`_lint_one_with_fix`)
    runs for safe rules (`line-length`, `stop-run-in-subprogram`,
    `evaluate-other`, `self-assignment`; `next-sentence` is skipped as
    behavior-changing). `--dry-run` requires `--fix` (exit 2 otherwise) and
    previews unified diff + `fix` summary without modifying files. Reads raw
    bytes (`_read_raw_source`) to preserve original encoding (UTF-8/BOM,
    UTF-16, cp1252, EBCDIC) and line endings (`\r\n`/`\n`/`0x15`), refuses
    `--fix` (exit 2) when `lucille.toml` preprocessors transformed the source
    buffer, and writes changed files atomically via
    `lucille.core.atomic_write.write_bytes` before re-linting so `--fail-on`
    reflects remaining findings.

## `rename` (`commands/rename.py`)

`src/lucille/cobol/cli/commands/rename.py` (`_build_rename_parser`,
`_cmd_rename`) backs `lu cobol rename FILE OLD NEW [--kind auto|data-item|paragraph|section|file] [--dry-run] [--in-place|-i] [--format diff|source|json]`
over `analysis.rename.plan_rename` / `apply_rename` ([../analysis/xref.md#symbol-rename-analysisrenamepy](../analysis/xref.md#symbol-rename-analysisrenamepy)).
Reads raw bytes (`_read_raw_source`) to preserve original encoding, BOM, and
line endings (`\r\n`/`\n`/EBCDIC `0x15`), refuses `--in-place` (exit 2) when
`lucille.toml` preprocessors transformed the source buffer, and writes
atomically via `lucille.core.atomic_write.write_bytes` when `--in-place` is set
without `--dry-run`; exits 2 on invalid flags (`--in-place` with `--output`) or
any refusal error (emitting JSON when `--format json`).

## `check` (`lu cobol check edits`)

Post-edit safety net: finds broken references in touched files AND every
program/job they reach (`cli/commands/check.py` + `ReferenceChecker` in
[../analysis/codebase.md#referencechecker--unusedcodeanalyzer](../analysis/codebase.md#referencechecker--unusedcodeanalyzer)).
Paths are emitted relative to `--root` with `/` on every OS; `Rerun:` paths are
shell-quoted with `shlex.quote`. `_run()` coordinates root/baseline/git-change
resolution and output emission via `_resolve_check_root()`,
`_resolve_check_baseline()`, `_discover_git_changes()`, `_emit_hook_result()`,
and `_emit_check_output()`.

1. **Change set**: explicit `FILE` args, else `git diff --name-status -M` (+
   untracked files via `changes_since`; uses empty tree on unborn HEAD).
   `--hook` reads `tool_input.file_path` from Claude Code `PostToolUse` stdin
   and exits 0 silently for non-mainframe files.
2. **Layout (`discover_layout`)**: single walk of `--root` (skipping dot dirs,
   `node_modules`, `venv`, `build`, ...). Classifies COBOL programs, copybooks
   (`.cpy .copy .cpyb .cbk .inc .dcl`), JCL (`.jcl .job .jcljob`), PROCs
   (`.proc .prc`), plus non-COBOL callees: `.asm`/`.hlasm`/`.mlc` (non-`MACRO`,
   split with `split_source_lines`) and `.pli`/`.pl1` (holding `NAME: PROC`
   after stripping PL/I comments and string literals, `_is_program`) so calls
   to ASM/PL/I members are not `unresolved-call`.
   * Suffix-less PDS members (`COBOL/PAYROLL`) are classified via
     `path_resolver.sniff_member` (`PROGRAM-ID` -> program, data-only ->
     copybook); `may_be_program` keeps a program under a copybook folder as a
     program (and a `.jcl` job beside copybooks stays a job).
   * `Layout.kind_of` / `_kind_of` recognizes discovered programs anywhere,
     and uses baseline text (`old_names` / `program_ids`, which splits via
     `split_source_lines` and skips `*`/`/`/`*>` comments and quoted literals)
     so deleting or stripping `PROGRAM-ID` from a suffix-less member still
     checks its callers (`test_deleting_a_suffix_less_program_in_a_copybook_folder_checks_callers`).
3. **Plan (`plan_check`)**: delegates path classification and dependent lookups
   to `_classify_changed_paths()`, `_add_program_dependents()`, and
   `_add_proc_dependents()`: changed programs; programs transitively `COPY`ing
   changed/deleted copybooks (`select_changed_programs`); programs quoting a
   changed/deleted program's stem or `PROGRAM-ID`; JCL/PROCs naming it; JCL
   `EXEC`ing changed PROCs; changed JCL/PROCs — each tagged with its reason.
4. **Baseline (`run_check`)**: unless `--all` or `--baseline none`, collects
   baseline `PROGRAM-ID`s via `_baseline_program_names()` and checks the
   same files via `_check_baseline_tree()` (renamed files under old names;
   deleted programs restored to the baseline program list and discovered callee
   path) extracted via `git cat-file --batch`, returning only new findings via
   `ReferenceCheckReport.new_since` (multiset of line-free fingerprints;
   `summary.preexisting` counts suppressed baseline hits).

* **Formats & hook**: `--format text` / `github` / `json`; `--hook` prints
  findings >= `--fail-on` to stderr headed `lu cobol check edits:` and exits
  **2** (blocking Claude Code edit feedback; 0 silent; 1 on internal failure).
  Wired in `ai/plugins/cobol/hooks/check-edit.sh` (`COBOL_CHECK_HOOK=off`
  disables; uses `$CLAUDE_PLUGIN_ROOT` / `[tool.uv] cache-keys`) and root
  `.pre-commit-hooks.yaml` (`cobol-check`).

## See also

* [../cli.md](../cli.md) — subcommand reference table
* [core.md](core.md) — exit codes, config, shared flags
* [../analysis/lint.md](../analysis/lint.md) — `LintAnalyzer` rules and policy details
* [../analysis/codebase.md](../analysis/codebase.md) — `ReferenceChecker` details
