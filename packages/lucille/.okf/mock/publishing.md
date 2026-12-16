---
type: Runbook
title: Publishing
description: lu mock ships inside the one lucille distribution (AGPL-3.0-or-later, not on PyPI, one release-please version); there is no standalone binary.
tags: [release, publishing]
timestamp: 2026-11-26T12:00:00Z
---

# Overview

`lu mock` is free software under **AGPL-3.0-or-later** and ships inside
the one `lucille` distribution (`packages/lucille`, the `LICENSE` at the
repository root), with the same version as every other language.
release-please runs at the repository root (`release-please-config.json`,
Conventional Commits) and bumps `pyproject.toml`, `src/lucille/__init__.py`
(`lucille.mock.__version__` re-exports it) and the two plugin versions in
`.claude-plugin/marketplace.json`. A release publishes lucille to PyPI (Trusted Publishing, the `publish-pypi`
job of `.github/workflows/release-please.yml`). CI (`.github/workflows/ci.yml`)
lints and runs the tests on push and PR; nothing in it publishes.

The old mocky-mock repository published its own sdist and wheel to PyPI as
`mockymock` (releases through 0.17.x). That pipeline, its Trusted Publisher
setup and its version-drift fixes are history now: see [log.md](log.md).

There is no standalone executable. The one-file Nuitka `lu` binary (the
`binary` workflow, its build script and the `packaging` folder) was
removed: lucille is installed from the repository with `uv tool install` or
`pip`, and the plugins run it through `uvx`. A package data file read
through `Path(__file__)` only has to reach the wheel (`hatch_build.py` and
the hatch `packages` setting).

# Python API

The supported Python surface is `lucille.mock.api` (its `__all__`, pinned by
`tests/mock/unit/test_public_api.py`), plus `lucille.mock.__version__` and the
`lu mock` command line. Every other module is internal: `py.typed`
makes them type-check downstream, but they may move or change in any
release. Removing or renaming a name in `lucille.mock.api` is a breaking
change and goes through a deprecation first.

`main(argv, prog)` runs one `lu mock` command line and returns its exit
code (it reads no `sys.argv` and raises no `SystemExit`); `command_help()`
is `{verb: one-line help}` of the six commands the `lucille` controller
describes under `lu mock --help` (since 2026-12-16; it was every command
before), and `more_commands()` names the ones it lists on its "More:" line.
Neither names `fixtures`, `debug`, `journal`, `runner`, `doctor` or
`collect`, which still run. `prepare_process()` installs the runners'
termination handler and *arms* the move of the old state directory
(`~/.lucille/mock`, else `~/.mockymock`) into the per-user layout (#66:
`gnucobol/` and `work/` to `toolchains/`, `claude-plugin/` to `plugins/`,
each only where its new place is free, then the emptied folders removed),
which `_state.ensure_migrated` performs the first time a command needs the
state (`runtime.toolchain.selected`, `project.skills.default_plugin_dir`).

Modules that moved out of `cli/` in the engine refactor (`cli.checks`,
`cli.mainframe_export` → `engine/`; `cli.config`, `cli.discovery`,
`cli.copybook_aliases`, `cli.ai_mode` → `project/`) keep a forwarding
alias at the old path that warns with `DeprecationWarning`; drop the
aliases in the next minor release after the one that ships the move.

# Gotchas

- `release-please-config.json`'s `release-as` is a one-time
  version override, not a permanent pin. Left set after the bootstrap
  release it was written for, every subsequent `release-please` run keeps
  proposing that same fixed version forever — including re-proposing a
  release against a tag that already exists, which is a no-op/broken PR,
  not a new release. Remove the key once the version it names has shipped;
  a genuine one-off override (e.g. to skip a version) belongs in a commit's
  `Release-As: X.Y.Z` trailer instead, which `release-please` only applies
  once, to that commit's own version proposal.

# See Also

- [cli.md](cli.md) — the 17 subcommands (`setup`/`init`/`generate`/`fixtures`/
  `run`/`debug`/`lint`/`mutate`/`collect`/`explain`/`dashboard`/`doctor`/
  `export`/`analyze`/`skills`/`report`/`journal`) the `lucille` distribution exposes.
  `analyze` delegates in-process to lucille.cobol.
- [runtime.md](runtime.md) — the GnuCOBOL toolchains (native or Docker) `lu mock`
  runs programs with.
