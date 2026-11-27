"""Helpers shared by the lucille cobol command-line tests."""

import json
import os
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.cli import main

SAMPLE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "..", "samples")


SAMPLE_FILE = os.path.join(SAMPLE_DIR, "simple_calculation.cbl")


CONTROL_FLOW_FILE = os.path.join(SAMPLE_DIR, "control_flow.cbl")


COPYBOOK_PROGRAM_FILE = os.path.abspath(
    os.path.join(SAMPLE_DIR, "copybook_programs", "basic_copy.cbl")
)


COPYBOOK_DIR = os.path.abspath(os.path.join(SAMPLE_DIR, "copybooks"))


def _run_cli(*args: str) -> str:
    """Run CLI with given args and return stdout."""
    with patch("sys.argv", ["lucille cobol", *args]):
        buf = StringIO()
        with patch("sys.stdout", buf):
            main()
    return buf.getvalue()


def _run_cli_json(*args: str) -> dict | list:
    """Run CLI and parse JSON output."""
    return json.loads(_run_cli(*args))


def _run_cli_expect_fail(*args: str) -> int:
    """Run CLI expecting SystemExit, return exit code."""
    with patch("sys.argv", ["lucille cobol", *args]):
        with pytest.raises(SystemExit) as exc_info:
            main()
    return exc_info.value.code


DATA = b"H20261014       D123456000012345D654321000000100"


SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "lineage"
