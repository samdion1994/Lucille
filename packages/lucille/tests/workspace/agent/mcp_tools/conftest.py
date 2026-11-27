"""Fixtures shared by the MCP tool tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.cobol.api import (
    ProjectConfig,
)
from lucille.workspace.agent import (
    CobolTools,
    Workspace,
)
from tests.workspace.agent.mcp_tools._helpers import (
    CSD,
    ENTERPRISE,
    ONLINE,
    POSTER,
    POSTJOB,
    PROGRAM,
    SECRET,
    VIEWER,
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A private copy of the enterprise samples, safe to edit."""
    target = tmp_path / "src"
    shutil.copytree(ENTERPRISE, target)
    return target


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    root.mkdir()
    hidden = tmp_path / ".hidden"
    hidden.mkdir()
    (hidden / "SECRET.cpy").write_text(SECRET)
    (root / "P.cbl").write_text(PROGRAM)
    (root / "lucille.toml").write_text(
        f'[cobol.project]\ncopybook_path = ["{hidden.as_posix()}"]\n'
    )
    return root


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "P.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
        "       PROCEDURE DIVISION.\n           STOP RUN.\n"
    )
    return Workspace(tmp_path)


@pytest.fixture
def shop(tmp_path: Path) -> CobolTools:
    root = tmp_path / "shop"
    root.mkdir()
    (root / "POSTER.cbl").write_text(POSTER)
    (root / "POSTJOB.jcl").write_text(POSTJOB)
    (root / "ONLINE1.cbl").write_text(ONLINE)
    (root / "VIEWER1.cbl").write_text(VIEWER)
    (root / "SHOP.csd").write_text(CSD)
    return CobolTools(Workspace(root, ProjectConfig()))
