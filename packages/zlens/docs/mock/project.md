# Project setup and housekeeping

Check the setup, keep a journal, clean up, install AI skills and run the worker.

[Back to the COBOL unit tests (`zlens mock`) index](README.md) · [All commands](../README.md)

## `zlens mock doctor`

Checks that everything `zlens mock` needs is in place (toolchain, config, optional Docker) and says what is missing.

```bash
cd examples/mock/custprog
zlens mock doctor
```

**Output:**

```json
[  OK] Docker daemon        reachable
[  OK] Toolchain image      zlens-gnucobol:dfc0302b present
[  OK] Toolchain container  zlens-cobc-1a2b3c4d running
[  OK] GnuCOBOL compiler    cobc (GnuCOBOL) 3.2.0
[  OK] zlens cobol          importable, 1.0.0
[  OK] config file          pyproject.toml
[  OK] AI assistant mode    guided -- narrate every step, stop at the checkpoints (built-in default)

zlens mock doctor: ready.
```

## `zlens mock setup`

Installs or checks the GnuCOBOL that the other commands compile with. Safe to run again.

```bash
zlens mock setup
```

**Output:**

```text
zlens mock setup: container zlens-cobc-1a2b3c4d ready (cobc (GnuCOBOL) 3.2.0)
```

## `zlens mock journal`

Appends a note about a step to the project's journal (a log that an AI assistant or a person keeps).

```bash
cd examples/mock/custprog
zlens mock journal --cut CUSTPROG.cut --step review --summary "Ran the suite, all green"
```

**Output:**

```text
zlens mock journal: appended to .zlens/CUSTPROG.journal.jsonl
```

## `zlens mock clean`

Removes the files `zlens mock` wrote (journals, reports, build output). `--dry-run` only lists them.

```bash
cd examples/mock/custprog
zlens mock journal --cut CUSTPROG.cut --step review --summary "Ran the suite, all green"
zlens mock clean --all --dry-run
```

**Output:**

```text
would remove examples/mock/custprog/.zlens/CUSTPROG.inputs.json
would remove examples/mock/custprog/.zlens/CUSTPROG.journal.jsonl
would remove examples/mock/custprog/.zlens/CUSTPROG.report.html
would remove examples/mock/custprog/.zlens/CUSTPROG.report.json
would remove examples/mock/custprog/.zlens/CUSTPROG.run.json
would remove examples/mock/custprog/.zlens/NEW.inputs.json
would remove examples/mock/custprog/.zlens/NEW.run.json
zlens mock clean: would remove 7 file(s)
```

## `zlens mock skills`

Installs the zlens AI skills (instructions for Claude Code, Codex and others) into a project or your home folder.

```bash
cd examples/mock/custprog
zlens mock skills install --project --target claude --skill zlens-mock
```

**Output:**

```text
zlens mock skills install: examples/mock/custprog/.claude/skills/zlens-mock already exists; use --force to overwrite
```

Exit code: 1.

## `zlens mock runner`

Runs as a worker that picks up test jobs from a LegacyLens backend and reports the results back.

```bash
export RUNNER_TOKEN=secret
zlens mock runner --once --url http://localhost:8000 --work-dir work
```

**Output:**

```text
zlens mock runner: ran 0 job(s)
2026-11-20T19:26:05+00:00 INFO    zlens mock runner started  runner=zlens-mock@myhost backend=http://localhost:8000 z...
2026-11-20T19:26:05+00:00 INFO    runner finished  jobs=0
```

