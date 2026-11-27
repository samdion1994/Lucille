"""Fixtures shared by the codebase graph tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.cobol.analysis.codebase import (
    CodebaseGraph,
    CodebaseGraphBuilder,
)
from tests.cobol.unit.analysis.codebase._helpers import (
    COPYBOOK_MEMBERS,
    DYNAMIC_PROGRAM,
    MAIN_PROGRAM,
    SUB_PROGRAM,
)


@pytest.fixture
def copybooks(tmp_path, samples_dir) -> Path:
    """A copybook directory holding the shared sample members.

    Uses the repository's own fixtures: LEVEL1 -> LEVEL2 -> LEVEL3 is a real
    nested chain and CIRCULARA <-> CIRCULARB a real circular pair.
    """
    target = tmp_path / "copybooks"
    target.mkdir()
    for name in COPYBOOK_MEMBERS:
        shutil.copy(samples_dir / "copybooks" / name, target / name)
    return target


@pytest.fixture
def source_tree(tmp_path) -> Path:
    """A small program tree: two mutually calling programs plus a dynamic one."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "MAIN.cbl").write_text(MAIN_PROGRAM)
    (src / "SUB.cob").write_text(SUB_PROGRAM)
    (src / "DYN.cbl").write_text(DYNAMIC_PROGRAM)
    return src


@pytest.fixture
def graph(source_tree, copybooks) -> CodebaseGraph:
    builder = CodebaseGraphBuilder(copybook_paths=[str(copybooks)])
    return builder.build_from_directory(str(source_tree))
