"""Shared pytest fixtures for the lucille cobol test suite."""

from collections.abc import Callable
from pathlib import Path

import pytest

from lucille.cobol.parser import CobolParser, ParseResult
from tests.cobol._builders import parse, program

_THIS_DIR = Path(__file__).parent
_IO_DIRS = frozenset({"io", "io_statements"})


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test under an ``io`` or ``io_statements`` directory with ``io``.

    Structural, so new files in those directories cannot drift out of
    ``-m io`` selection.
    """
    for item in items:
        if _THIS_DIR not in item.path.parents:
            continue
        if _IO_DIRS.intersection(item.path.relative_to(_THIS_DIR).parts[:-1]):
            item.add_marker(pytest.mark.io)


@pytest.fixture
def parser() -> CobolParser:
    """Create a fresh COBOL parser instance."""
    return CobolParser()


@pytest.fixture
def samples_dir() -> Path:
    """Return the path to the shared test samples directory."""
    return Path(__file__).parent / "samples"


@pytest.fixture
def cobol_program() -> Callable[..., str]:
    """Return ``tests.cobol._builders.program``: build a test program."""
    return program


@pytest.fixture
def parse_source() -> Callable[..., ParseResult]:
    """Return ``tests.cobol._builders.parse``: parse source under COLLECT_ALL."""
    return parse
