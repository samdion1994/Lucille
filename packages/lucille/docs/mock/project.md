# Project setup and housekeeping

Check the setup, keep a journal, clean up, install AI skills and run the worker.

[Back to the COBOL unit tests (`lu mock`) index](README.md) · [All commands](../README.md)

## `lu mock setup`

Checks the GnuCOBOL that the other commands compile with and, when none is installed, downloads a pinned GnuCOBOL 3.2 tree on Linux (x64/arm64, with `gcc` on PATH) and Windows or says what to install on macOS ([Install GnuCOBOL](install-gnucobol.md)). With Docker selected (`LUCILLE_MOCK_TOOLCHAIN=docker`, or under `auto` when Docker is on PATH and no usable GnuCOBOL can be found or downloaded) it builds the container. Pass `--rebuild` to re-download a pinned native tree or rebuild the Docker image. Safe to run again. Pass `--check` for a read-only readiness report (exits 0 when ready, 1 otherwise; accepts `--json` / `--format json`).

```bash
lu mock setup
lu mock setup --check
```

**Output (with Docker toolchain):**

```text
lu mock setup: container lucille-cobc-1a2b3c4d ready (cobc (GnuCOBOL) 3.2.0)
```

## `lu mock doctor`

> Retired name: use `lu mock setup --check`. `lu mock doctor` still runs, but no help lists it.

Checks that everything `lu mock` needs is in place (toolchain, config, optional Docker) and says what is missing.

```bash
cd examples/mock/custprog
lu mock doctor
```

**Output:**

```text
[  OK] Docker daemon        reachable
[  OK] Toolchain image      lucille-gnucobol:dfc0302b present
[  OK] Toolchain container  lucille-cobc-1a2b3c4d running
[  OK] GnuCOBOL compiler    cobc (GnuCOBOL) 3.2.0
[  OK] lu cobol             importable, 1.0.0
[  OK] config file          pyproject.toml
[  OK] AI assistant mode    guided -- narrate every step, stop at the checkpoints (built-in default)

lu mock doctor: ready.
```

## `lu mock journal`

Appends a note about a step to the project's journal (a log that an AI assistant or a person keeps).

```bash
cd examples/mock/custprog
lu mock journal --cut CUSTPROG.cut --step review --summary "Ran the suite, all green"
```

**Output:**

```text
lu mock journal: appended to .lucille/CUSTPROG.journal.jsonl
```

## `lu mock clean`

Removes the files `lu mock` wrote (journals, reports, build output). `--dry-run` only lists them; `--cache` also clears the compiled binary cache, and `--all` removes journals and the compiled binary cache too.

```bash
cd examples/mock/custprog
lu mock journal --cut CUSTPROG.cut --step review --summary "Ran the suite, all green"
lu mock clean --all --dry-run
```

**Output:**

```text
would remove examples/mock/custprog/.lucille/CUSTPROG.inputs.json
would remove examples/mock/custprog/.lucille/CUSTPROG.journal.jsonl
would remove examples/mock/custprog/.lucille/CUSTPROG.report.html
would remove examples/mock/custprog/.lucille/CUSTPROG.report.json
would remove examples/mock/custprog/.lucille/CUSTPROG.run.json
would remove examples/mock/custprog/.lucille/NEW.inputs.json
would remove examples/mock/custprog/.lucille/NEW.run.json
lu mock clean: would remove 7 file(s)
```

## `lu mock skills`

Installs the lucille AI skills (instructions for Claude Code and GitHub Copilot) into a project or your home folder (`install`), exports the local Claude Code plugin marketplace (`plugin`), or shows/sets the assistant autonomy mode (`mode`, persisted as `ai_mode` in `lucille.toml`: `hands-on`, `guided`, or `hands-off`).

```bash
cd examples/mock/custprog
lu mock skills install --project --target claude --skill lucille-mock --force
```

**Output:**

```text
lu mock skills install: installed -> examples/mock/custprog/.claude/skills/lucille-mock
lu mock skills install: start a new Claude Code session to pick up the skills; ask it to set up this repository for lu mock (lucille-mock-setup), or to test a COBOL program (cobol-test).
```

## `lu mock runner`

Runs as a worker that picks up test jobs from a LegacyLens backend and reports the results back.

```bash
export RUNNER_TOKEN=secret
lu mock runner --once --url http://localhost:8000 --work-dir work
```

**Output:**

```text
lu mock runner: ran 0 job(s)
2026-11-20T19:26:05+00:00 INFO    lu mock runner started  runner=lucille-mock@myhost backend=http://localhost:8000 z...
2026-11-20T19:26:05+00:00 INFO    runner finished  jobs=0
```

## Project configuration (`lucille.toml`)

Every `lu mock` command searches upward for the nearest `lucille.toml` (or `pyproject.toml` with `[tool.lucille.mock]`), unless `--config FILE` or `--no-config` is passed. Shared `copybook_path` and `seed` values from `[cobol.project]` are inherited and overridden key by key by `[mock]`; explicit CLI flags always win.

Recognized `[mock]` keys:

| Key | Type | Meaning |
| --- | --- | --- |
| `copybook_path` | string or list of strings | Copybook directories (relative to the config file). |
| `copybook_aliases` | table (`MEMBER = "path"`) | Explicit copybook member-name-to-file mappings within the project or copybook directories. |
| `copybook_extensions` | list of strings | File extensions matched automatically for copybook members (empty list disables automatic matching). |
| `seed` | integer | Default random seed for fixture/data generation. |
| `test_root` | string | Root directory for `.cut` discovery (default: `.`). |
| `source_root` | string | Root directory of COBOL sources (used when mirroring into `tests/`). |
| `ai_mode` | `"hands-on"` \| `"guided"` \| `"hands-off"` | Assistant autonomy mode (also managed by `lu mock skills mode --set`). |
| `ims_call_names` | list of strings | Additional `CALL` names treated as DL/I calls alongside `CBLTDLI`/`CEETDLI`. |
| `[mock.dialect]` | table | Shop compiler parity options: `trunc` (`STD`\|`OPT`\|`BIN`), `collating` (`ASCII`\|`EBCDIC`), `signs` (`native`\|`mainframe`), `codepage`, `arith` (`COMPAT`\|`EXTEND`). |
| `[mock.profiles.<name>]` | table | Named reusable mock profiles (`mocks`, `cut`, `description`). |

