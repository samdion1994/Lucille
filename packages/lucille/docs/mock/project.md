# Project setup and housekeeping

Check the setup, keep a journal, clean up, install AI skills and run the worker.

[Back to the COBOL unit tests (`lucille mock`) index](README.md) · [All commands](../README.md)

## `lucille mock doctor`

Checks that everything `lucille mock` needs is in place (toolchain, config, optional Docker) and says what is missing.

```bash
cd examples/mock/custprog
lucille mock doctor
```

**Output:**

```json
[  OK] Docker daemon        reachable
[  OK] Toolchain image      lucille-gnucobol:dfc0302b present
[  OK] Toolchain container  lucille-cobc-1a2b3c4d running
[  OK] GnuCOBOL compiler    cobc (GnuCOBOL) 3.2.0
[  OK] lucille cobol          importable, 1.0.0
[  OK] config file          pyproject.toml
[  OK] AI assistant mode    guided -- narrate every step, stop at the checkpoints (built-in default)

lucille mock doctor: ready.
```

## `lucille mock setup`

Installs or checks the GnuCOBOL that the other commands compile with. Safe to run again.

```bash
lucille mock setup
```

**Output:**

```text
lucille mock setup: container lucille-cobc-1a2b3c4d ready (cobc (GnuCOBOL) 3.2.0)
```

## `lucille mock journal`

Appends a note about a step to the project's journal (a log that an AI assistant or a person keeps).

```bash
cd examples/mock/custprog
lucille mock journal --cut CUSTPROG.cut --step review --summary "Ran the suite, all green"
```

**Output:**

```text
lucille mock journal: appended to .lucille/CUSTPROG.journal.jsonl
```

## `lucille mock clean`

Removes the files `lucille mock` wrote (journals, reports, build output). `--dry-run` only lists them.

```bash
cd examples/mock/custprog
lucille mock journal --cut CUSTPROG.cut --step review --summary "Ran the suite, all green"
lucille mock clean --all --dry-run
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
lucille mock clean: would remove 7 file(s)
```

## `lucille mock skills`

Installs the lucille AI skills (instructions for Claude Code, Codex and others) into a project or your home folder.

```bash
cd examples/mock/custprog
lucille mock skills install --project --target claude --skill lucille-mock
```

**Output:**

```text
lucille mock skills install: examples/mock/custprog/.claude/skills/lucille-mock already exists; use --force to overwrite
```

Exit code: 1.

## `lucille mock runner`

Runs as a worker that picks up test jobs from a LegacyLens backend and reports the results back.

```bash
export RUNNER_TOKEN=secret
lucille mock runner --once --url http://localhost:8000 --work-dir work
```

**Output:**

```text
lucille mock runner: ran 0 job(s)
2026-11-20T19:26:05+00:00 INFO    lucille mock runner started  runner=lucille-mock@myhost backend=http://localhost:8000 z...
2026-11-20T19:26:05+00:00 INFO    runner finished  jobs=0
```

