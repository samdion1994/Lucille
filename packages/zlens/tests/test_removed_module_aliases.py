"""The aliases kept for one release after R11 and R12 are gone in 2.0.0.

Each old path fails to import, and the new homes (and the public API) import
without a ``DeprecationWarning``.
"""

from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys

import pytest

#: Old module path -> where its names live now.
_REMOVED = {
    "zlens.cobol.agent": "zlens.workspace.agent",
    "zlens.cobol.scan": "zlens.cobol.portfolio",
    "zlens.cobol.core": "zlens.cobol.frontend",
    "zlens.cobol.core.token_stream": "zlens.cobol.frontend.token_stream",
    "zlens.cobol.core.registry": "zlens.cobol.frontend.registry",
    "zlens.cobol.core.interfaces": "zlens.cobol.frontend.interfaces",
    "zlens.cobol.core.exceptions": "zlens.cobol.frontend.exceptions",
    "zlens.cobol.plugins.core": "zlens.cobol.plugins.options",
    "zlens.pl1.plugins.core": "zlens.pl1.plugins.options",
    "zlens.asm.plugins.core": "zlens.asm.plugins.options",
}


@pytest.mark.parametrize("old", sorted(_REMOVED))
def test_old_path_no_longer_imports(old: str) -> None:
    # A checkout that ran the tests before the removal may keep an untracked
    # __pycache__/ where zlens/cobol/core/ was, which Python imports as an
    # empty namespace package: no source file either way.
    try:
        spec = importlib.util.find_spec(old)
    except ModuleNotFoundError:
        spec = None
    assert spec is None or spec.origin is None, spec


def test_new_homes_and_public_api_import_without_warning() -> None:
    # A fresh interpreter: modules this process already imported would not
    # warn again.
    code = "\n".join(
        [
            "import importlib",
            *(
                f"importlib.import_module({new!r})"
                for new in sorted(set(_REMOVED.values()))
            ),
            "import zlens.cobol.plugins.errors, zlens.pl1.plugins.errors",
            "import zlens.asm.plugins.errors, zlens.asm.plugins.result",
            "import zlens.asm, zlens.cobol, zlens.cobol.api, zlens.pl1",
            "from zlens.cobol import ParseError, ScanOptions, scan_files",
            "from zlens.cobol.api import ErrorRecoveryMode",
            "from zlens.pl1 import MemoryConfiguration",
            "from zlens.asm import ParseResult",
            "assert ParseResult.__module__ == 'zlens.asm.plugins.result'",
            "assert scan_files.__module__ == 'zlens.cobol.portfolio'",
        ]
    )
    result = subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
