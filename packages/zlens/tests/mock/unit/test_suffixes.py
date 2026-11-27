"""The `--help` and `--hook` paths stay cheap to start.

zlens mock reads its COBOL suffixes from `zlens.cobol.api`, which loads only
the package facade and the suffix module for them. The test fails if a
module on those paths starts importing more of zlens cobol (the parser,
the analyzers) at import time.
"""

from __future__ import annotations

import subprocess
import sys

from zlens.cobol.api import SOURCE_SUFFIXES
from zlens.mock.project.discovery import COBOL_SOURCE_EXTENSIONS

#: Modules loaded by `zlens mock --help`, `zlens mock affected --hook` and
#: `zlens mock app diff --hook` before they do any COBOL work.
START_UP_MODULES = (
    "zlens.mock.cli.main",
    "zlens.mock.cli.parser",
    "zlens.mock.cli.commands.affected",
    "zlens.mock.cli.commands.app",
    "zlens.mock.cli.commands.datasets",
    "zlens.mock.cli.commands.generate",
    "zlens.mock.project.discovery",
    "zlens.mock.project.affected",
    "zlens.mock.jobstream.app",
    "zlens.mock.jobstream.app_diff",
    "zlens.mock.jobstream.runner",
)

#: All of zlens cobol those modules may load.
ALLOWED_COBOL_MODULES = {
    "zlens.cobol",
    "zlens.cobol._suffixes",
    "zlens.cobol._version",
    "zlens.cobol.api",
    # The fixed-format column helpers: a leaf that imports nothing.
    "zlens.cobol._source_text",
    "zlens.cobol._source_text.columns",
}


def test_source_extensions_try_each_suffix_then_its_upper_case() -> None:
    assert {s.lower() for s in COBOL_SOURCE_EXTENSIONS} == set(SOURCE_SUFFIXES)
    # X.CBL wins over X.cob.
    assert COBOL_SOURCE_EXTENSIONS == (
        ".cbl",
        ".CBL",
        ".cob",
        ".COB",
        ".cobol",
        ".COBOL",
    )


def test_start_up_modules_load_only_the_cobol_facade_and_suffixes() -> None:
    code = (
        "import importlib, sys\n"
        f"for name in {START_UP_MODULES!r}:\n"
        "    importlib.import_module(name)\n"
        "print('\\n'.join(sorted(m for m in sys.modules if m.startswith('zlens.cobol'))))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    loaded = set(out.stdout.split())
    assert loaded <= ALLOWED_COBOL_MODULES, sorted(loaded - ALLOWED_COBOL_MODULES)
