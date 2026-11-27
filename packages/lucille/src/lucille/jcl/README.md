# lucille jcl

Python library for parsing IBM z/OS JCL (Job Control Language) into structured `Job`, `Step`, and `DD` objects. Supports PROC expansion, validation, lint rules, SQL detection, and dataset lifecycle analysis.

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Coverage](https://img.shields.io/badge/coverage-90%25%2B%20enforced-green.svg)](#commands)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](../../../LICENSE)

## Install

```bash
pip install "lucille @ git+https://github.com/Landparty/lucille#subdirectory=packages/lucille"
uv sync --all-packages        # from a checkout, with the dev tools
```

Requires Python 3.11+. No runtime dependencies.

## Quick Start

```python
from pathlib import Path

import lucille.jcl

job = lucille.jcl.parse_jcl(Path("PAYROLL.jcl"))  # a str is always JCL text, never a path
print(job.name)
for step in lucille.jcl.iter_execution_steps(job.steps):  # also walks IF/THEN/ELSE blocks
    print(step.name, step.program or step.procedure)

exploded = lucille.jcl.explode_job(job)  # PROC expansion is a separate call
errors = lucille.jcl.validate_jcl(
    Path("PAYROLL.jcl"), level="structure"
)  # list[ParseError]
print(job.to_json(indent=2))  # schema: lucille.jcl.JOB_JSON_SCHEMA
```

CLI:

```bash
lucille jcl analyze steps FILE          # list all steps
lucille jcl check syntax FILE     # validate JCL
lucille jcl lint FILE           # run lint rules
lucille jcl parse FILE         # full parse result as JSON (job.to_dict())
lucille jcl parse --json-schema       # JSON Schema of that document
lucille jcl analyze DIR                 # cross-job dataset lineage of a directory of jobs
lucille jcl analyze lineage DIR mermaid # ... as a Mermaid graph (or `dot`)
lucille jcl lint DIR --format sarif    # lint every job of a directory, as SARIF
lucille jcl lint jobs/ --fail-on warning --format sarif -o jcl.sarif   # CI / pre-commit
```

### Lint in CI

Configure the rules in `lucille.toml` (or under `[tool.lucille.jcl.lint]` in
`pyproject.toml`), and switch one off for one statement with a comment:

```toml
[jcl.lint]
ignore = ["JCL-LINT-002"]
fail-on = "warning"

[jcl.lint.severity]
"JCL-LINT-004" = "warning"
```

```jcl
//* jcl-lint: disable=JCL-LINT-001
//MASTER   DD DSN=PROD.MASTER.FILE,DISP=SHR
```

pre-commit (`.pre-commit-config.yaml`):

```yaml
- repo: https://github.com/Landparty/lucille
  rev: v1.0.0
  hooks:
    - id: jcl-lint
```

GitHub Actions (findings appear in code scanning):

```yaml
permissions:
  security-events: write
steps:
  - uses: actions/checkout@v4
  - uses: Landparty/lucille/actions/jcl-lint@main
    with:
      paths: jcl
      glob: "**/*.jcl"
      # python-version: "3.12"  # the default; "" uses the runner's python3 (3.11+)
```

## Commands

```bash
# Tests
pytest
pytest -m unit

# Lint / format / type-check
ruff check . && ruff format .
python tools/mypy_ratchet.py   # mypy strict against the known-error baseline, as CI runs it

# Vendor sync (after changes to src/lucille/jcl/) — rm first: plain `cp -r` nests
# into dest/lucille.jcl/lucille.jcl/ and leaves stale files when dest exists
rm -rf ../backend/_vendor/jcl-parser/lucille.jcl && cp -r src/lucille/jcl/ ../backend/_vendor/jcl-parser/lucille.jcl
```

## Documentation

Full reference: [`.okf/jcl/index.md`](../../../.okf/jcl/index.md). Contributors: start with [`src/lucille/jcl/CLAUDE.md`](CLAUDE.md)
(commands, architecture, invariants) and [`.okf/jcl/development/invariants.md`](../../../.okf/jcl/development/invariants.md).
Changes are listed in `packages/lucille/CHANGELOG.md` (release-please), [`design/jcl/CHANGELOG.md`](../../../design/jcl/CHANGELOG.md) (the old jcl-parser releases) and, until 2026-11-25, [`.okf/jcl/log.md`](../../../.okf/jcl/log.md).

Using an AI coding agent on a COBOL and JCL checkout: the guide [Using AI coding agents with
lucille cobol, lucille jcl and mocky-mock](https://github.com/Landparty/lucille/blob/main/docs/ai-agents.md)
covers setup (Claude Code plugins and hooks, MCP for Cursor, Copilot and Codex), when an agent should
run `lucille jcl analyze lineage DIR` and the other commands, and what the benchmarks show.

## License

GNU Affero General Public License v3.0 or later — Copyright © 2026 Samuel Dion. See [LICENSE](../../../LICENSE).
