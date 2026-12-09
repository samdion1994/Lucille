"""`lu pl1 parse --help` names the folder flags (bug hunt 2026-12-09,
mcp-ask-agent #10)."""

from __future__ import annotations

import pytest


def test_pl1_parse_help_names_the_folder_flags(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.pl1.cli.parse import main as pl1_main

    with pytest.raises(SystemExit):
        pl1_main(["parse", "--help"])
    # the help wraps at the terminal width: compare with spaces collapsed
    out = " ".join(capsys.readouterr().out.split())
    assert "--extensions" in out and "lu pl1 batch --help" in out
    assert "only FILE" in out and "--errors and --stats do not" in out
