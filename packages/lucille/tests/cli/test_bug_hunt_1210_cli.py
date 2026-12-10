"""Regression tests for 2026-12-10 bug hunt in ``lucille.cli``."""

from __future__ import annotations

import pytest

from lucille.cli import _say_retired, main


@pytest.mark.parametrize("bad", ["config migrate", "cache info", "cache clear"])
def test_multiword_top_help_keys_are_rejected_as_unknown_commands(
    bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Multi-word entries in ``TOP`` exist for help formatting; passing one as
    a single argv token must report ``unknown command``, not route to COBOL."""
    assert main([bad]) == 2
    err = capsys.readouterr().err
    assert f"lu: unknown command {bad!r}" in err


def test_say_retired_respects_file_named_json_and_uppercase_format_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A positional file literally named ``json`` must not suppress the retired
    command notice, while ``--format=JSON`` / ``--format JSON`` must."""
    _say_retired(["jcl", "show", "json"])
    assert "is now" in capsys.readouterr().err

    for argv in (
        ["jcl", "show", "a.jcl", "--format=JSON"],
        ["jcl", "show", "a.jcl", "--format", "JSON"],
        ["jcl", "show", "a.jcl", "--format", "json"],
        ["mock", "doctor", "--form", "json"],
        ["mock", "doctor", "--form=json"],
        ["mock", "doctor", "--fo", "JSON"],
    ):
        _say_retired(argv)
        assert capsys.readouterr().err == ""

    for argv in (
        ["jcl", "show", "--format=text", "json"],
        ["jcl", "show", "--file", "json"],
        ["jcl", "show", "--", "--format", "json"],
    ):
        _say_retired(argv)
        assert "is now" in capsys.readouterr().err
