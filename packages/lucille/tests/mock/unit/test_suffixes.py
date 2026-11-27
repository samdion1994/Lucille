"""The `--help` and `--hook` paths stay cheap to start.

lucille mock reads its COBOL suffixes from `lucille.cobol.api`, which loads only
the package facade and the suffix module for them. The test fails if a
module on those paths starts importing more of lucille cobol (the parser,
the analyzers) at import time.
"""

from __future__ import annotations

import subprocess
import sys

from lucille.cobol.api import SOURCE_SUFFIXES
from lucille.mock.project.discovery import COBOL_SOURCE_EXTENSIONS

#: Modules loaded by `lucille mock --help`, `lucille mock affected --hook` and
#: `lucille mock app diff --hook` before they do any COBOL work.
START_UP_MODULES = (
    "lucille.mock.cli.main",
    "lucille.mock.cli.parser",
    "lucille.mock.cli.commands.affected",
    "lucille.mock.cli.commands.app",
    "lucille.mock.cli.commands.datasets",
    "lucille.mock.cli.commands.generate",
    "lucille.mock.project.discovery",
    "lucille.mock.project.affected",
    "lucille.mock.jobstream.app",
    "lucille.mock.jobstream.app_diff",
    "lucille.mock.jobstream.runner",
)

#: All of lucille cobol those modules may load.
ALLOWED_COBOL_MODULES = {
    "lucille.cobol",
    "lucille.cobol._suffixes",
    "lucille.cobol._version",
    "lucille.cobol.api",
    # The fixed-format column helpers: a leaf that imports nothing.
    "lucille.cobol._source_text",
    "lucille.cobol._source_text.columns",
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
        "print('\\n'.join(sorted(m for m in sys.modules if m.startswith('lucille.cobol'))))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    loaded = set(out.stdout.split())
    assert loaded <= ALLOWED_COBOL_MODULES, sorted(loaded - ALLOWED_COBOL_MODULES)
