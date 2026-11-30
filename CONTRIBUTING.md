# Contributing to Lucille

Thank you for your interest in contributing to Lucille! Bug reports, real-world COBOL/JCL/PL/I/Assembler edge cases, documentation improvements, and code pull requests are all welcome.

## Development setup

Lucille requires **Python 3.11+** and uses [`uv`](https://docs.astral.sh/uv/) for workspace management.

```bash
git clone https://github.com/samdion1994/Lucille.git
cd Lucille
uv sync --all-packages
git config core.hooksPath .githooks
```

All commands below are run from `packages/lucille/` using the workspace virtual environment (`.venv`). See [CLAUDE.md](CLAUDE.md) for the full architecture, subpackage import rules, and `.okf/` knowledge bundle conventions.

## Running checks locally

Before opening a pull request, run the same gates CI checks:

```bash
cd packages/lucille

# Formatting & linting
ruff check .
ruff format --check .

# Type checking, complexity & silent-except ratchets
python tools/mypy_ratchet.py
python tools/complexity_ratchet.py
python tools/silent_except_ratchet.py

# Subpackage import boundaries & OKF checks
lint-imports --no-cache
python tools/okf_check.py

# Tests
pytest -n auto -q
```

For targeted runs during development (disabling the global coverage floor):

```bash
pytest --no-cov tests/cobol/unit
pytest --no-cov tests/jcl
```

If you change source code covered by `.okf/<lang>/`, update the corresponding `.okf/` topic page as well—the pre-commit hook runs `tools/okf_staleness_check.py` to enforce this.

## Commit messages and pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`). `release-please` derives version bumps and `packages/lucille/CHANGELOG.md` from commit titles.
- Keep pull requests focused on one change and include tests for new behavior or parser edge cases.
- Do not add runtime dependencies to the core `lucille` package (optional extras are `mcp` and `profiling`).
- Do not grow `mypy-baseline.txt`, `complexity-baseline.txt`, `silent-except-baseline.txt`, or the `# baseline` blocks in `.importlinter`.

## Reporting parser or dialect edge cases

When reporting a parsing or analysis bug, a minimal anonymized snippet (10–30 lines of COBOL, JCL, PL/I, or HLASM) plus the exact `lu ...` command and output is the fastest way to get it fixed. Please never upload proprietary or confidential customer code to public issues.

## Licensing of contributions

By submitting a contribution to Lucille, you agree that your contribution is licensed under the GNU Affero General Public License v3.0 or later ([LICENSE](LICENSE)) and may also be included in commercially licensed distributions of Lucille by the project maintainer. Please ensure you have the right to submit the code you contribute.

## Community

Participation in this project is governed by our [Code of Conduct](CODE_OF_CONDUCT.md). For security vulnerabilities, see [SECURITY.md](SECURITY.md).
