"""The public API of ``zlens.workspace``.

Outside ``zlens.workspace`` code reaches it through this module or the
package itself; every other module is internal (``.importlinter``,
``workspace-public``).

The workspace commands run inside ``zlens cobol``'s command line, which
reads ``zlens.toml``, the shared flags and the output formats for them: the
``zlens`` controller hands :func:`cobol_commands` to
``zlens.cobol.api.main``, which adds each builder in its slot.
"""

from __future__ import annotations

from zlens.cobol.api import CommandBuilder
from zlens.workspace.cli.questions import QUESTION_COMMANDS


def cobol_commands() -> dict[str, CommandBuilder]:
    """The subparser builders ``zlens cobol``'s parser adds, by slot
    (``zlens.cobol.api.COMMAND_SLOTS``): the question commands, ``jcl``
    (``zlens jcl analyze programs``), ``defs``, ``ask`` and ``init``."""
    from zlens.workspace.cli.ask import _build_ask_parser, _build_init_parser
    from zlens.workspace.cli.defs import _build_defs_parser
    from zlens.workspace.cli.jcl_programs import _build_jcl_parser
    from zlens.workspace.cli.questions import build_question_parsers

    return {
        "questions": build_question_parsers,
        "jcl": _build_jcl_parser,
        "defs": _build_defs_parser,
        "ask": _build_ask_parser,
        "init": _build_init_parser,
    }


def floorplan_main(argv: list[str], prog: str = "zlens floorplan") -> int:
    """Run ``zlens floorplan`` (:mod:`zlens.workspace.floorplan.cli`)."""
    from zlens.workspace.floorplan.cli import main

    return main(argv, prog=prog)


def bench_main(argv: list[str], prog: str = "zlens bench") -> int:
    """Run ``zlens bench`` (:mod:`zlens.workspace.bench.cli`)."""
    from zlens.workspace.bench.cli import main

    return main(argv, prog=prog)


__all__ = ["QUESTION_COMMANDS", "bench_main", "cobol_commands", "floorplan_main"]
