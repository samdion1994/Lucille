---
type: Runbook
title: Publishing
description: lucille mock ships inside the one lucille distribution (AGPL-3.0-or-later, not on PyPI, one release-please version); the one Nuitka `lucille` binary for the VS Code extensions is built by packages/lucille/scripts/build_executable.sh.
tags: [release, publishing, nuitka]
timestamp: 2026-11-26T12:00:00Z
---

# Overview

`lucille mock` is free software under **AGPL-3.0-or-later** and ships inside
the one `lucille` distribution (`packages/lucille`, the `LICENSE` at the
repository root), with the same version as every other language.
release-please runs at the repository root (`release-please-config.json`,
Conventional Commits) and bumps `pyproject.toml`, `src/lucille/__init__.py`
(`lucille.mock.__version__` re-exports it) and the two plugin versions in
`.claude-plugin/marketplace.json`. lucille is not published to PyPI; install
it from the repository. CI (`.github/workflows/ci.yml`) lints on push and
PR and runs the tests only on manual dispatch; nothing in it publishes.

The old mocky-mock repository published its own sdist and wheel to PyPI as
`mockymock` (releases through 0.17.x). That pipeline, its Trusted Publisher
setup and its version-drift fixes are history now: see [log.md](log.md) and
`design/mock/PUBLISHING.md`.

The Nuitka executable is one `lucille` binary for every language, built by
`packages/lucille/scripts/build_executable.sh` from source (it does not
consume a wheel). The VS Code extensions' release workflows call that
script and bundle the binary into their `.vsix`.

Nuitka is pinned in the `build` dependency group of `packages/lucille/pyproject.toml`
and locked in `uv.lock` (#433); `uv sync --all-packages --locked --group build`
installs it, as `.github/workflows/binary.yml` does. A bare `pip install
nuitka` takes whatever release is newest that day, so the binary would change
with no lucille change. Moving the pin is a deliberate change: run the `binary`
workflow (build plus smoke test) on it.

The same group pins zstandard for Python before 3.14 (#484): `--onefile`
compresses the payload with it there (3.14 has `compression.zstd`), and
without it the payload is stored uncompressed. It is a direct entry rather
than `nuitka[onefile]`: Nuitka's sdist fills that extra from the Python that
builds its metadata, so a lock made with 3.14 recorded no zstandard and the
3.11 build in `binary.yml` would have stayed uncompressed.
`tests/tools/test_build_nuitka_pin.py` holds both pins to `uv.lock`.

# Python API

The supported Python surface is `lucille.mock.api` (its `__all__`, pinned by
`tests/mock/unit/test_public_api.py`), plus `lucille.mock.__version__` and the
`lucille mock` command line. Every other module is internal: `py.typed`
makes them type-check downstream, but they may move or change in any
release. Removing or renaming a name in `lucille.mock.api` is a breaking
change and goes through a deprecation first.

`main(argv, prog)` runs one `lucille mock` command line and returns its exit
code (it reads no `sys.argv` and raises no `SystemExit`); `command_help()`
is `{verb: one-line help}` of every command, what the `lucille` controller
lists under `lucille mock --help`. `prepare_process()` installs the runners'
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

- **`--onefile-tempdir-spec` trades a re-extraction hazard for a
  multi-second-per-launch tax.** Without it, Nuitka's onefile bootstrap
  unpacks the whole payload into a fresh temp dir on every single launch
  and deletes it on exit — a real cost for the VS Code extension, which
  fires several `lucille mock`/`lucille cobol analyze` invocations per editor
  switch. `scripts/build_executable.sh` pins the spec to
  `{CACHE_DIR}/lucille/{VERSION}` (with `--product-version` set from the
  installed `lucille` distribution's version) so repeated launches of the *same* build reuse
  the extraction — Nuitka's bootstrap re-extracts automatically if the
  payload at that path doesn't match what's expected, so a stale dir left
  by a different build is not silently reused. Caveat: `lucille mock`'s own
  version string does not change between two builds of the same release
  from different commits, so they share the same `{VERSION}` path. That's still safe (the hash check catches it), just
  worth knowing if you're ever debugging why a "same version" binary
  behaves differently than expected on a machine with a stale cache dir —
  `rm -rf` the platform cache dir's `lucille/` subfolder rules it out.

- **Nuitka ignores `[tool.setuptools.package-data]`.** A non-`.py` file
  resolved via `Path(__file__)` can be correctly listed there, appear in a
  built wheel, pass every unit test, and still be missing from the
  released executables the sibling `mocky-mock-vscode` repo now bundles
  into its `.vsix` — the primary artifact for users with no repo access.
  Each such file needs its own `--include-data-files` /
  `--include-data-dir` flag in `scripts/build_executable.sh`. The
  `Dockerfile`, `src/lucille/mock/web/static/`, and the skills and plugin
  hooks from the repository's `ai/` folder (shipped at `lucille/_data/`) are the current cases; both
  have a CI step in that sibling repo's `build-and-release.yml` that
  exercises them *through the built binary*, which is the only place this
  class of bug is visible.

- `release-please-config.json`'s `release-as` is a one-time
  version override, not a permanent pin. Left set after the bootstrap
  release it was written for, every subsequent `release-please` run keeps
  proposing that same fixed version forever — including re-proposing a
  release against a tag that already exists, which is a no-op/broken PR,
  not a new release. Remove the key once the version it names has shipped;
  a genuine one-off override (e.g. to skip a version) belongs in a commit's
  `Release-As: X.Y.Z` trailer instead, which `release-please` only applies
  once, to that commit's own version proposal.
- (Retired here: `build-executables.yml` was deleted with the old
  in-repo Nuitka release jobs -- see `design/mock/PUBLISHING.md`; the lesson applies to
  any Windows CI step, now chiefly mocky-mock-vscode's
  `build-and-release.yml`.) `build-executables.yml`'s `run:` steps defaulted to `pwsh` on
  `windows-latest`; only `bash`/`sh`-family shells expand `${TOKEN}`-style
  env vars the way Linux/macOS's default `bash` does. Any step that builds
  a shell string from a secret needs an explicit `shell: bash` on every OS,
  not just the ones where it happens to already default to bash — pwsh
  silently treats `${TOKEN}` as an unset variable rather than erroring,
  so the failure surfaces downstream (git auth) instead of at the
  substitution site.

# See Also

- [cli.md](cli.md) — the 17 subcommands (`setup`/`init`/`generate`/`fixtures`/
  `run`/`debug`/`lint`/`mutate`/`collect`/`explain`/`dashboard`/`doctor`/
  `export`/`analyze`/`skills`/`report`/`journal`) the `lucille` distribution exposes. All seventeen
  work from the Nuitka binary too: `analyze` delegates **in-process**
  in-process to lucille.cobol, and the same binary also answers `lucille cobol`,
  `lucille jcl`, `lucille pl1`, `lucille asm` and `lucille mcp`.
- [runtime.md](runtime.md) — the Docker toolchain the binary still depends on at
  runtime.
- [../PUBLISHING.md](../../design/mock/PUBLISHING.md) — the full narrative (why Nuitka, what "source-free"
  means concretely, local build instructions).
