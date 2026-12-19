# Using Lucille in CI

How to run Lucille as a CI gate in GitHub Actions, generic CI pipelines, and pre-commit hooks.

[Back to the command index](README.md) · [Getting started](getting-started.md)

---

## Choosing the right command for CI

Single-file analyzers such as `lu cobol analyze` or `lu cobol check dclgen` are built for inspection and exit `0` even when findings are reported (and legacy checks like `recursion` and `move-types` are retired in favor of `lu cobol lint --rule ...`).

For CI gating, use commands that support `--fail-on`:

| Goal | Command |
| --- | --- |
| Lint COBOL (includes `recursion-check`, `dead-code`, `move-type-check`, `dclgen-check`, `call-check`, etc.) | `lu cobol lint` |
| Check cross-program `CALL` / `USING` mismatches | `lu cobol check calls` |
| Catch broken cross-file references after an edit (COBOL + JCL) | `lu cobol check edits` |
| Lint z/OS JCL | `lu jcl lint` |

---

## Shared configuration (`lucille.toml`)

Put project-wide settings in `lucille.toml` at the repository root so local terminals, pre-commit hooks, and CI pipelines use the same rules and copybook paths:

```toml
[cobol]
version = 1

[cobol.project]
copybook_path = ["copybooks"]

[cobol.lint]
min_severity = "warning"
fail_on = "error"
```

---

## GitHub Actions

Lucille ships composite GitHub Actions under [`actions/`](../../../actions/):

- [`actions/cobol-lint`](../../../actions/cobol-lint/action.yml)
- [`actions/jcl-lint`](../../../actions/jcl-lint/action.yml)

### COBOL lint workflow

`.github/workflows/cobol-lint.yml`:

```yaml
name: COBOL lint
on:
  pull_request:
  push:
    branches: [main]

jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0 # needed for new-code / changed-since diffing
      - uses: samdion1994/Lucille/actions/cobol-lint@main
        with:
          copybook-path: copybooks
          fail-on: error
```

By default (`scope: auto`), pull requests are gated on **new code only** (lines added or edited in the PR, plus programs that `COPY` a changed copybook). To gate specific rules or upload SARIF to GitHub code scanning:

```yaml
      - uses: samdion1994/Lucille/actions/cobol-lint@main
        with:
          rules: recursion-check, dead-code, move-type-check, call-check
          scope: new
          all-code-rules: recursion-check, call-check
          callee-path: src
          fail-on: error
          sarif-file: cobol-lint.sarif
```

Pin a release tag (e.g. `@v2.6.0`) instead of `@main` if you want upgrades to be explicit.

### JCL lint workflow

`.github/workflows/jcl-lint.yml`:

```yaml
name: JCL lint
on:
  pull_request:
  push:
    branches: [main]

permissions:
  security-events: write # needed when upload-sarif is true

jobs:
  jcl-lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: samdion1994/Lucille/actions/jcl-lint@main
        with:
          paths: jcl
          glob: "**/*.jcl"
          fail-on: warning
          upload-sarif: "true"
```

---

## Generic CI pipelines (GitLab CI, Jenkins, Azure Pipelines, etc.)

Install `lucille` in a Python 3.11+ environment (`pip install lucille`), or download a standalone single-file `lu` binary from [GitHub Releases](https://github.com/samdion1994/Lucille/releases), and invoke `lu` directly.

### Gate all COBOL files or specific rules

```bash
# Run all lint rules across src/
lu cobol lint --glob 'src/**/*.cbl' --format text --fail-on error

# Run only the recursion check as a CI gate
lu cobol lint --rule recursion-check --fail-on error --format text --glob 'src/**/*.cbl'
```

### Gate only changed files or new lines in a PR

```bash
# Lint programs changed since origin/main (and programs COPYing changed copybooks)
lu cobol lint --changed-since origin/main --format text --fail-on error

# Gate only findings on added/edited lines (Sonar-style new-code gate)
lu cobol lint --new-code-since origin/main --format text --fail-on warning
```

### Output formats for CI tools

- `--format text`: grep-friendly `file:line:column: severity [rule] message` lines
- `--format json`: machine-readable report
- `--format github`: GitHub Actions `::error` / `::warning` / `::notice` annotations
- `--format sarif -o lint.sarif`: SARIF 2.1.0 for code scanning
- `--summary-file "$GITHUB_STEP_SUMMARY"`: appends a Markdown summary table

### Exit codes (`lu cobol lint`)

| Exit code | Meaning |
| --- | --- |
| `0` | Ran to completion (no finding reached `--fail-on`) |
| `1` | `--fail-on` was set and a finding at or above that severity was reported |
| `2` | Bad arguments, or a file/git command could not be read or parsed |

### Adopting on an existing codebase

Use a baseline so CI only fails on **new** findings:

```bash
# Generate and commit the baseline once
lu cobol lint --glob 'src/**/*.cbl' --write-baseline lint-baseline.json

# Gate CI against the baseline
lu cobol lint --glob 'src/**/*.cbl' --baseline lint-baseline.json --fail-on warning
```

Individual findings can also be suppressed inline with `*> cobol-lint: disable=RULE` (or `*> cobol-lint: disable-next-line=RULE`).

### Broken-reference and JCL checks

```bash
# Fail on broken COBOL/JCL references introduced by recent edits
lu cobol check edits --format text --fail-on error

# Lint JCL files
lu jcl lint . --glob '**/*.jcl' --fail-on warning
```

---

## Pre-commit hooks

Lucille provides pre-commit hooks in [`.pre-commit-hooks.yaml`](../../../.pre-commit-hooks.yaml). Add to your repository's `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/samdion1994/Lucille
    rev: v2.6.0 # replace with the release tag you want
    hooks:
      - id: cobol-lint          # lints staged COBOL programs
      - id: cobol-lint-changed  # lints programs affected by changed copybooks
      - id: cobol-check         # runs `lu cobol check edits --fail-on error --format text`
      - id: jcl-lint            # lints staged JCL files
```
