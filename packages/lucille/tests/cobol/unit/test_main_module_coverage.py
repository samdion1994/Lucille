"""Coverage for the ``python -m lucille.cobol`` entry point.

Targets src/lucille/cobol/__main__.py which simply imports and invokes the
CLI ``main`` function.
"""

import runpy
import subprocess
import sys
from unittest.mock import patch


def test_main_module_invokes_cli_in_process():
    """Importing/executing __main__ in-process calls cli.main exactly once.

    Uses runpy so the module body (the ``main()`` call) is executed under the
    coverage tracer, which a subprocess invocation would not be.
    """
    with patch("lucille.cobol.cli.main") as mock_main:
        runpy.run_module("lucille.cobol", run_name="__main__", alter_sys=True)
    mock_main.assert_called_once()


def test_run_as_module_shows_usage():
    """``python -m lucille.cobol`` with no args runs the CLI and exits non-zero."""
    result = subprocess.run(
        [sys.executable, "-m", "lucille.cobol"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    # argparse prints usage to stderr/stdout and exits with a non-zero code
    # when no subcommand is supplied.
    combined = result.stdout + result.stderr
    assert "usage" in combined.lower()
    assert result.returncode != 0


def test_run_as_module_help():
    """``python -m lucille.cobol parse -h`` reaches the CLI help path."""
    result = subprocess.run(
        [sys.executable, "-m", "lucille.cobol", "parse", "-h"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0
    assert "usage" in (result.stdout + result.stderr).lower()
