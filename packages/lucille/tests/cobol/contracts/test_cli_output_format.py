"""Every subcommand chooses its output the same way and ends it the same way.

* ``--format`` and ``--json`` on every subcommand that prints a result
  (``cli/_format.py``): ``--json`` is ``--format json``; ``text`` is offered
  everywhere except where the output is source, records or an AST.
* Every JSON document carries a top-level ``caveats`` list.
* Every text output ends with the one caveats block
  (``analysis.caveats.caveats_text``), holding the same sentences as the
  JSON's ``caveats``.
"""

from __future__ import annotations

import argparse
import json
import re
from unittest.mock import patch

import pytest

from lucille.cobol.analysis.caveats import CAVEATS_HEADING, caveats_text
from lucille.cobol.cli._format import NO_FORMAT, NO_TEXT, TEXT_DEFAULT
from lucille.cobol.cli.parse import _build_parser, main
from tests.cobol.contracts.test_cli_report_caveats import _commands, tree  # noqa: F401  (fixture)

pytestmark = pytest.mark.contract


def _subparsers() -> dict[str, argparse.ArgumentParser]:
    parser = _build_parser()
    action = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    return dict(action.choices)


def _format_action(sub: argparse.ArgumentParser) -> argparse.Action | None:
    return next((a for a in sub._actions if "--format" in a.option_strings), None)


def _run(argv: list[str], capsys) -> tuple[str, str, int]:
    code = 0
    with patch("sys.argv", ["lu cobol", "--no-config", *argv]):
        try:
            main()
        except SystemExit as exit_:
            code = exit_.code if isinstance(exit_.code, int) else 0
    captured = capsys.readouterr()
    return captured.out, captured.err, code


@pytest.mark.parametrize("name", sorted(_subparsers()), ids=lambda n: n)
def test_every_subcommand_has_format_and_json(name):
    sub = _subparsers()[name]
    action = _format_action(sub)
    flags = {o for a in sub._actions for o in a.option_strings}
    if name in NO_FORMAT:
        assert action is None and "--json" not in flags
        return
    assert action is not None and "--json" in flags
    choices = list(action.choices or ())
    assert "json" in choices
    assert ("text" in choices) == (name not in NO_TEXT), choices
    expected_default = "text" if name in TEXT_DEFAULT else None
    if expected_default:
        assert action.default == "text"


def test_json_contradicting_format_is_a_usage_error(tmp_path, capsys):
    src = tmp_path / "P.cbl"
    src.write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
        "       PROCEDURE DIVISION.\n           STOP RUN.\n"
    )
    _out, err, code = _run(
        ["dead-code", str(src), "--json", "--format", "text"], capsys
    )
    assert code == 2
    assert "--json contradicts --format text" in err


def test_json_flag_equals_format_json(tree, capsys):  # noqa: F811
    src = tree[0]
    by_flag, _, _ = _run(["complexity", src, "--json"], capsys)
    by_format, _, _ = _run(["complexity", src, "--format", "json"], capsys)
    assert json.loads(by_flag) == json.loads(by_format)


def _words(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _caveat_block(text: str) -> str:
    assert CAVEATS_HEADING in text, text[-400:]
    return _words(text.split(CAVEATS_HEADING, 1)[1])


@pytest.mark.parametrize(
    "name",
    sorted(set(_commands("F", "O", "R")) - {"lint"} - NO_TEXT),
    ids=lambda name: name,
)
def test_text_output_ends_with_the_json_caveats(name, tree, capsys):  # noqa: F811
    """lint is left out: its text is compiler diagnostics, one ``file:
    note:`` line per caveat, which editors and problem matchers read."""
    argv = _commands(*tree)[name]
    if "--format" in argv:
        argv = argv[: argv.index("--format")]
    out, _, _ = _run(argv, capsys)
    caveats = json.loads(out)["caveats"]
    assert caveats, name
    text, _, _ = _run([*argv, "--format", "text"], capsys)
    block = _caveat_block(text)
    for caveat in caveats:
        assert _words(caveat) in block, (caveat, block)


@pytest.mark.parametrize(
    "argv",
    [
        ["parse", "{src}"],
        ["parse", "{src}", "--errors"],
        ["parse", "{src}", "--find-type", "MoveStatement"],
        ["tokenize", "{src}"],
        ["expand", "{src}"],
        ["le-info", "CEEDAYS"],
        ["config", "--json"],
    ],
    ids=lambda argv: " ".join(a for a in argv if a != "{src}"),
)
def test_non_report_documents_carry_caveats(argv, tree, capsys):  # noqa: F811
    argv = [a.replace("{src}", tree[0]) for a in argv]
    out, _, _ = _run(argv, capsys)
    data = json.loads(out)
    assert isinstance(data.get("caveats"), list), sorted(data)
    assert all(isinstance(c, str) for c in data["caveats"])


def test_parse_caveats_name_what_the_parse_lost(tree, capsys):  # noqa: F811
    out, _, _ = _run(["parse", tree[0]], capsys)
    joined = "\n".join(json.loads(out)["caveats"])
    assert "not expanded" in joined and "not parsed" in joined


def test_batch_entries_carry_caveats(tree, capsys):  # noqa: F811
    out, _, _ = _run(["batch", tree[0]], capsys)
    (entry,) = json.loads(out)
    assert "not expanded" in "\n".join(entry["caveats"])


def test_generic_text_layout(tree, capsys):  # noqa: F811
    out, _, _ = _run(["xref", tree[0], "--format", "text"], capsys)
    lines = out.splitlines()
    assert lines[0] == f"xref -- GAPS ({tree[0]})"
    assert set(lines[1]) == {"="}
    # Locations print as file:line, like the question subcommands.
    assert f"definition: {tree[0]}:" in out
    assert out.rstrip().splitlines()[-1].startswith(("  - ", "    "))


def test_caveats_text_renders_strings_and_tool_caveats():
    assert caveats_text([]) == []
    lines = caveats_text(
        ["plain sentence", {"kind": "partial-parse", "detail": "d", "effect": "e"}]
    )
    assert lines == [
        "",
        CAVEATS_HEADING,
        "  - plain sentence",
        "  - [partial-parse] d -- e",
    ]
    long = caveats_text(["word " * 40])
    assert all(len(line) <= 100 for line in long)
    assert all(line.startswith("    ") for line in long[3:])
