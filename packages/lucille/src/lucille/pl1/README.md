# lu pl1

Python library for parsing IBM PL/1 mainframe source into an AST. Extracts CALL, FETCH and %INCLUDE/%COPY dependencies, PROCEDURE and ENTRY declarations, and the IF/DO/SELECT nesting context of every call. (`DECLARE` is scanned narrowly for `ENTRY ... EXTERNAL('alias')` mappings; full data `DECLARE` statements, `BEGIN` blocks, `ON` conditions and embedded SQL are not modeled as AST nodes yet — see [`.okf/pl1/gotchas.md`](../../../.okf/pl1/gotchas.md).)

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](../../../LICENSE)

## Install

```bash
pip install "lucille @ git+https://github.com/samdion1994/Lucille#subdirectory=packages/lucille"   # the import name is lucille.pl1
uv sync --all-packages          # from a checkout, for development
```

Requires Python 3.11+. No runtime dependencies.

## Quick Start

```python
from lucille.pl1 import parse_pl1

result = parse_pl1(source, filename="prog.pli")
if result.success:
    print(result.ast.to_json())
    for dep in result.ast.dependencies:
        print(dep)
```

CLI:

```bash
lu pl1 parse prog.pli              # parse and output JSON
lu pl1 deps prog.pli               # dependency list only
lu pl1 --indent 4 parse prog.pli   # JSON indentation
```

## Commands

```bash
# From packages/lucille
pytest tests/pl1 -n auto --no-cov

# Lint / format / type-check
ruff check . && ruff format --check .
python tools/mypy_ratchet.py
```

## Documentation

Full reference: [`.okf/pl1/index.md`](../../../.okf/pl1/index.md)

## License

GNU Affero General Public License v3.0 or later — Copyright © 2026 Samuel Dion. See [LICENSE](../../../LICENSE).
