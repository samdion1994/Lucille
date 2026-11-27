# lucille asm

Python library for parsing IBM High Level Assembler (HLASM) source code. Primary goal is dependency identification — detecting subprogram calls and service invocations (IMS, CICS, MQ, Db2) for dependency graph generation.

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](../../../LICENSE)

## Install

```bash
pip install "lucille @ git+https://github.com/Landparty/lucille#subdirectory=packages/lucille"   # the import name is lucille.asm
uv sync --all-packages          # from a checkout, for development
```

Requires Python 3.11+. No runtime dependencies.

## Quick Start

```python
from lucille.asm import parse_hlasm

result = parse_hlasm(source, filename="MYPGM.ASM")
if result.success:
    for dep in result.ast.get_dependencies():
        print(f"{dep.dep_type.value}: {dep.target} at line {dep.location.line}")
```

Macro calls are expanded the way the assembler expands them, so the calls a
macro generates are found too. Give the parser your macro library (SYSLIB) to
expand library macros and include `COPY` / `EXEC SQL INCLUDE` members:

```python
result = parse_hlasm(source, filename="MYPGM.ASM", macro_paths=["maclib/", "copylib/"])
# or macro_library=DictMacroLibrary({"GETREC": text, ...}), or $HLASM_MACLIB_PATH
for call in result.ast.macro_invocations:
    print(call.name, call.line, call.source, call.expanded, call.reason)
```

See [`.okf/asm/macros.md`](../../../.okf/asm/macros.md) for what is expanded and what is left as written.

## Commands

```bash
# Tests
python -m pytest tests/ -v
python -m pytest --cov=lucille.asm --cov-report=html

# Lint / format / type-check
ruff check .
black .
mypy src/lucille/asm/
```

## Documentation

Full reference: [`.okf/asm/index.md`](../../../.okf/asm/index.md)

## License

GNU Affero General Public License v3.0 or later — Copyright © 2026 Samuel Dion. See [LICENSE](../../../LICENSE).
