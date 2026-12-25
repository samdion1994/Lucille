"""Commands another command now covers (``lucille.cli.RETIRED``): each still
runs, no help lists it, a use names the spelling that replaced it, and that
spelling prints what the old command prints."""

from __future__ import annotations

import contextlib
import io
import re
from pathlib import Path

import pytest

from lucille import cli as controller
from lucille.cli import RETIRED, main

SAMPLES = Path(__file__).parents[1] / "cobol" / "samples" / "lineage"
WRITER = SAMPLES / "WRITER.cbl"
GOLDEN = Path(__file__).with_name("golden_commands.tsv")


def _run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


def test_every_retired_command_is_still_a_golden_command() -> None:
    golden = {
        line.split("\t")[0]
        for line in GOLDEN.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    }
    assert set(RETIRED) <= golden


@pytest.mark.parametrize("path", sorted(RETIRED))
def test_no_help_lists_a_retired_command(path: str) -> None:
    group, _, words = path.partition(" ")
    assert words not in controller.command_help(group)
    _, out, _ = _run(group, "--help")
    assert f"  {words} " not in out
    first = words.split()[0]
    if first in ("analyze", "check") and group == "cobol":
        _, out, _ = _run(group, first, "--help")
        assert f"  {words} " not in out


def test_the_replacement_of_a_retired_command_is_a_listed_one() -> None:
    for path, new in RETIRED.items():
        if not new:
            continue
        words = new.removeprefix("lu ").split(" (")[0].split()
        group = words[0]
        listed = list(controller.command_help(group))
        if group == "mock":
            from lucille.mock import api as mock_api

            listed += mock_api.more_commands()
        assert any(" ".join(words[1 : 1 + n]) in listed for n in (2, 1)), (
            f"{path}: {new} is not a listed command"
        )


def test_a_retired_command_runs_and_names_its_replacement() -> None:
    code, out, err = _run("cobol", "analyze", "dead-code", str(WRITER))
    assert code == 0
    assert '"dead_code"' in out
    assert err == (
        "lu: `lu cobol analyze dead-code` is now "
        "`lu cobol analyze unused FILE --inside`; the old name still works.\n"
    )


@pytest.mark.parametrize("flag", ["--help", "--json"])
def test_a_retired_command_is_quiet_for_help_and_json(flag: str) -> None:
    _, _, err = _run("mock", "doctor", flag)
    assert "is now" not in err


def test_a_command_that_is_not_retired_says_nothing() -> None:
    _, _, err = _run("cobol", "analyze", "data-items", str(WRITER))
    assert "is now" not in err


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            ["cobol", "analyze", "redundancy", str(WRITER)],
            ["cobol", "analyze", "unused", str(WRITER), "--inside"],
        ),
        (
            ["cobol", "analyze", "field-impact", "WS-FEE", str(SAMPLES)],
            ["cobol", "analyze", "reach", "WS-FEE", str(SAMPLES), "--all-paths"],
        ),
        (
            ["cobol", "analyze", "le-info", "CEEDAYS"],
            ["cobol", "analyze", "language-env", "--lookup", "CEEDAYS"],
        ),
        (
            ["cobol", "analyze", "slice", str(WRITER), "WS-FEE", "--root", str(SAMPLES)]
            + ["--no-disk-cache", "--json"],
            ["cobol", "analyze", "where-from", "WS-FEE", str(WRITER), "--statements"]
            + ["--root", str(SAMPLES), "--no-disk-cache", "--json"],
        ),
        (["mock", "doctor"], ["mock", "setup", "--check"]),
        (["mock", "doctor", "--json"], ["mock", "setup", "--check", "--json"]),
        (
            ["jcl", "show", "examples/jcl/DIVIDE.jcl"],
            ["jcl", "analyze", "examples/jcl/DIVIDE.jcl"],
        ),
        (
            ["jcl", "check", "syntax", "examples/jcl/DIVIDE.jcl"],
            ["jcl", "analyze", "examples/jcl/DIVIDE.jcl", "--validate"],
        ),
    ],
    ids=lambda argv: " ".join(argv[:3]),
)
def test_the_new_spelling_prints_what_the_old_one_prints(
    old: list[str], new: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(Path(__file__).parents[2])
    old_code, old_out, _ = _run(*old)
    new_code, new_out, new_err = _run(*new)
    assert (new_code, _undated(new_out)) == (old_code, _undated(old_out))
    assert old_out
    assert "is now" not in new_err


def _undated(out: str) -> str:
    """*out* without the time a report was made (`mock setup --check
    --json` stamps `checked_at` to the second): the two runs compared may
    fall either side of a second."""
    return re.sub(r'"checked_at": "[^"]*"', '"checked_at": ""', out)


def test_change_scope_to_prints_the_widen_check_with_jobs_and_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`change-scope --to` is `check widen --fail-on warning` over the same
    files, with the job folders found under --root and the tests to rerun
    added."""
    import json

    monkeypatch.chdir(Path(__file__).parents[2])
    old_code, old_out, _ = _run(
        *["cobol", "check", "widen", "WS-FEE", str(SAMPLES), "--to", "9(7)V99"],
        *["--jcl", str(SAMPLES), "--fail-on", "warning"],
    )
    new_code, new_out, new_err = _run(
        *["cobol", "analyze", "change-scope", "WS-FEE", "--root", str(SAMPLES)],
        *["--to", "9(7)V99", "--json", "--no-disk-cache"],
    )
    old, new = json.loads(old_out), json.loads(new_out)
    assert new["impact"].pop("tests") == []
    assert (new_code, new) == (old_code, old)
    assert old["impact"]["jobs"]
    assert "is now" not in new_err


def test_where_from_statements_needs_the_file() -> None:
    code, _, err = _run("cobol", "analyze", "where-from", "WS-FEE", "--statements")
    assert code != 0
    assert "--statements needs the FILE" in err
    code, _, err = _run("cobol", "analyze", "where-from", "WS-FEE", "--aliases")
    assert code != 0
    assert "--aliases goes with --statements" in err


def test_change_scope_flags_of_to_need_to() -> None:
    code, _, err = _run("cobol", "analyze", "change-scope", "WS-FEE", "--usage", "COMP")
    assert code != 0
    assert "go with --to" in err
    code, _, err = _run(
        "cobol", "analyze", "change-scope", "WS-FEE", "--to", "9(9)", "--copybook", "X"
    )
    assert code != 0
    assert "--copybook does not go with --to" in err


def test_mock_suites_lists_cases(tmp_path: Path) -> None:
    program = Path(__file__).parents[2] / "examples" / "mock" / "paymod" / "PAYMAIN.cbl"
    code, out, _ = _run("mock", "suites", str(program), "--cases")
    assert code == 0
    assert "TESTCASE 'prices two employees through the real PAYCALC'" in out
    code, plain, _ = _run("mock", "suites", str(program))
    assert code == 0
    assert "TESTCASE" not in plain
    code, out, _ = _run("mock", "suites", str(program), "--cases", "--json")
    assert code == 0
    assert '"cases"' in out
    assert '"prices two employees through the real PAYCALC"' in out
