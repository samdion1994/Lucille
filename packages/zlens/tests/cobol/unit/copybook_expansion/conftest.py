"""Fixtures shared by the copybook expansion tests."""

from pathlib import Path

import pytest

# Import modules under test


@pytest.fixture
def cpy(tmp_path: Path) -> Path:
    folder = tmp_path / "cpy"
    folder.mkdir()
    (folder / "N.cpy").write_text("           05  N-:T: PIC X.\n")
    (folder / "Q.cpy").write_text(
        "       01  :T:-REC.\n           COPY N.\n           05  :T:-OWN PIC X.\n"
    )
    return folder
