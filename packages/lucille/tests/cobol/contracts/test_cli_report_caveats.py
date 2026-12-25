"""Every CLI command that prints an analyzer report prints its caveats.

The library half of this contract is ``test_report_caveats.py``: every
report's ``to_dict()`` has a ``"caveats"`` list. Here, every subcommand that
prints a report as JSON is run on a program with known blind spots, and its
document must carry a top-level ``"caveats"`` list naming them -- including
the ones only the parse knows about (a statement the parser dropped), which
no AST-level analyzer can see.

Every registered subcommand is either in ``REPORT_COMMANDS`` (run here) or
in ``NOT_REPORTS`` with the reason; ``test_every_subcommand_is_classified``
fails on a new subcommand until it is placed.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from lucille.cobol.cli.parse import _SUBCOMMANDS, main
from lucille.workspace.api import QUESTION_COMMANDS

pytestmark = pytest.mark.contract

#: A COPY that cannot be expanded, a statement the parser cannot read, a
#: PERFORM of a paragraph that does not exist and a CALL through a variable
#: nothing sets.
GAPS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GAPS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC.
          COPY MISSING.
       01 WS-A PIC 9(4) VALUE 0.
       01 WS-B PIC 9(4) VALUE 0.
       01 WS-P PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-P.
           FROBNICATE WS-A WITH GUSTO.
           PERFORM NOWHERE.
           MOVE WS-A TO WS-B.
           CALL WS-P USING WS-A.
           STOP RUN.
"""

#: Subcommands that print no analyzer report, and why.
NOT_REPORTS = {
    "parse": "prints the AST (parse warnings are in it)",
    "batch": "prints ASTs per file (parse warnings are in them)",
    "tokenize": "prints tokens",
    "preprocess": "prints source text",
    "expand": "prints expanded source and its expansion log",
    "format": "formats COBOL source text, not an analysis report",
    "rename": "renames a symbol and prints a diff/source/plan, not an analysis report",
    "gen-data": "generates test data, not an analysis",
    "gen-schema": "generates schemas and typed codecs, not an analysis",
    "decode": "decodes records, not an analysis",
    "convert": "converts record data between formats, not an analysis",
    "compare": "compares records, not an analysis",
    "gen-fixtures": "a versioned fixture bundle (bundle_version), not an analysis",
    "jcl": "prints the JCL model (needs the [jcl] extra)",
    "defs": "reads a definition member, not a COBOL program; its own caveats "
    "(from the parser's warnings) are pinned in unit/cli/test_defs_cli.py",
    "le-info": "prints a static catalogue",
    "config": "prints the effective lucille.toml",
    "ask": "prints other subcommands' text output, which carries their caveats",
    "init": "writes instruction files, analyzes nothing",
    **dict.fromkeys(
        QUESTION_COMMANDS,
        "prints an MCP tool's envelope, which carries its own caveats "
        "(pinned in unit/cli/test_question_commands.py)",
    ),
}


def _commands(src: str, other: str, root: str) -> dict[str, list[str]]:
    """Subcommand -> argv printing its JSON report."""
    single = [
        "analyze",
        "dead-code",
        "unused-variables",
        "program-flow",
        "recursion-check",
        "complexity",
        "health",
        "redundancy",
        "io-sequence",
        "move-type-check",
        "linkage-check",
        "language-env",
        "ims-dli",
        "dclgen-check",
        "data-items",
        "program-signature",
        "xref",
        "chunks",
        "sql-cics-check",
        "business-rules",
        "lineage",
        "pii",
    ]
    commands = {name: [name, src] for name in single}
    commands.update(
        {
            "lint": ["lint", src, "--format", "json"],
            "scan": ["scan", src],
            "diff": ["diff", other, src],
            "codebase-graph": ["codebase-graph", root],
            "copybook-impact": ["copybook-impact", "MISSING", root],
            "call-check": ["call-check", root],
            "unused": ["unused", root],
            "check": ["check", src, "--format", "json", "--fail-on", "never"],
            "field-impact": ["field-impact", "WS-A", root],
            "reach": ["reach", "WS-A", root],
            "widen-check": ["widen-check", "WS-A", root, "--to", "9(9)"],
        }
    )
    return commands


#: Commands that see a whole tree, not one parse: they say what they could
#: not read, but not the per-program blind spots.
#: ``check`` reports a missing copybook and a parse error as findings.
MULTI_FILE = {"codebase-graph", "copybook-impact", "call-check", "unused", "check"}


@pytest.fixture(scope="module")
def tree(tmp_path_factory) -> tuple[str, str, str]:
    root = tmp_path_factory.mktemp("gaps")
    src = root / "GAPS.cbl"
    src.write_text(GAPS)
    other = tmp_path_factory.mktemp("old") / "GAPS.cbl"
    other.write_text(GAPS.replace("MOVE WS-A TO WS-B.", "ADD 1 TO WS-B."))
    return str(src), str(other), str(root)


def _run_json(argv: list[str], capsys) -> dict:
    with patch("sys.argv", ["lu cobol", "--no-config", *argv]):
        try:
            main()
        except SystemExit as exit_:  # a report with findings may exit nonzero
            assert exit_.code in (0, 1, 2, None), capsys.readouterr().err
    out = capsys.readouterr().out
    return json.loads(out)


def test_every_subcommand_is_classified(tree):
    commands = set(_commands(*tree))
    assert not commands & set(NOT_REPORTS)
    assert commands | set(NOT_REPORTS) == set(_SUBCOMMANDS)


@pytest.mark.parametrize(
    "name", sorted(_commands("F", "O", "R")), ids=lambda name: name
)
def test_report_command_prints_caveats(name, tree, capsys):
    argv = _commands(*tree)[name]
    data = _run_json(argv, capsys)
    assert "caveats" in data, sorted(data)
    caveats = data["caveats"]
    assert isinstance(caveats, list) and all(isinstance(c, str) for c in caveats)
    if name in MULTI_FILE:
        return
    joined = "\n".join(caveats)
    assert "not expanded" in joined, caveats
    assert "line 13" in joined and "not parsed" in joined, caveats
