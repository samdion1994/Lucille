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
    "lucille.cobol.agent": "lucille.workspace.agent",
    "lucille.cobol.scan": "lucille.cobol.portfolio",
    "lucille.cobol.core": "lucille.cobol.frontend",
    "lucille.cobol.core.token_stream": "lucille.cobol.frontend.token_stream",
    "lucille.cobol.core.registry": "lucille.cobol.frontend.registry",
    "lucille.cobol.core.interfaces": "lucille.cobol.frontend.interfaces",
    "lucille.cobol.core.exceptions": "lucille.cobol.frontend.exceptions",
    "lucille.cobol.plugins.core": "lucille.cobol.plugins.options",
    "lucille.pl1.plugins.core": "lucille.pl1.plugins.options",
    "lucille.asm.plugins.core": "lucille.asm.plugins.options",
}


@pytest.mark.parametrize("old", sorted(_REMOVED))
def test_old_path_no_longer_imports(old: str) -> None:
    # A checkout that ran the tests before the removal may keep an untracked
    # __pycache__/ where lucille/cobol/core/ was, which Python imports as an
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
            "import lucille.cobol.plugins.errors, lucille.pl1.plugins.errors",
            "import lucille.asm.plugins.errors, lucille.asm.plugins.result",
            "import lucille.asm, lucille.cobol, lucille.cobol.api, lucille.pl1",
            "from lucille.cobol import ParseError, ScanOptions, scan_files",
            "from lucille.cobol.api import ErrorRecoveryMode",
            "from lucille.pl1 import MemoryConfiguration",
            "from lucille.asm import ParseResult",
            "assert ParseResult.__module__ == 'lucille.asm.plugins.result'",
            "assert scan_files.__module__ == 'lucille.cobol.portfolio'",
        ]
    )
    result = subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
