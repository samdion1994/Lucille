"""The public API of ``lucille.workspace``.

Outside ``lucille.workspace`` code reaches it through this module or the
package itself; every other module is internal (``.importlinter``,
``workspace-public``).

The workspace commands run inside ``lu cobol``'s command line, which
reads ``lucille.toml``, the shared flags and the output formats for them: the
``lucille`` controller hands :func:`cobol_commands` to
``lucille.cobol.api.main``, which adds each builder in its slot.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from lucille.cobol.api import CommandBuilder
from lucille.workspace.cli.questions import QUESTION_COMMANDS


def cobol_commands() -> dict[str, CommandBuilder]:
    """The subparser builders ``lu cobol``'s parser adds, by slot
    (``lucille.cobol.api.COMMAND_SLOTS``): the question commands, ``jcl``
    (``lu jcl analyze programs``), ``defs``, ``ask`` and ``init``."""
    from lucille.workspace.cli.ask import _build_ask_parser, _build_init_parser
    from lucille.workspace.cli.defs import _build_defs_parser
    from lucille.workspace.cli.jcl_programs import _build_jcl_parser
    from lucille.workspace.cli.questions import build_question_parsers

    return {
        "questions": build_question_parsers,
        "jcl": _build_jcl_parser,
        "defs": _build_defs_parser,
        "ask": _build_ask_parser,
        "init": _build_init_parser,
    }


def floorplan_main(argv: list[str], prog: str = "lu floorplan") -> int:
    """Run ``lu floorplan`` (:mod:`lucille.workspace.floorplan.cli`)."""
    from lucille.workspace.floorplan.cli import main

    return main(argv, prog=prog)


def bench_main(argv: list[str], prog: str = "lu bench") -> int:
    """Run ``lu bench`` (:mod:`lucille.workspace.bench.cli`)."""
    from lucille.workspace.bench.cli import main

    return main(argv, prog=prog)


def docs_main(argv: list[str], prog: str = "lu docs") -> int:
    """Run ``lu docs`` (:mod:`lucille.workspace.docs.cli`)."""
    from lucille.workspace.docs.cli import main

    return main(argv, prog=prog)


def testdata_main(argv: list[str], prog: str = "lu testdata") -> int:
    """Run ``lu testdata`` (:mod:`lucille.workspace.testdata.cli`)."""
    from lucille.workspace.testdata.cli import main

    return main(argv, prog=prog)


def field_impact_main(argv: list[str], prog: str = "lu field-impact") -> int:
    """Run ``lu field-impact`` (:mod:`lucille.workspace.field_impact.cli`)."""
    from lucille.workspace.field_impact.cli import main

    return main(argv, prog=prog)


def pr_impact_main(argv: list[str], prog: str = "lu pr-impact") -> int:
    """Run ``lu pr-impact`` (:mod:`lucille.workspace.pr_impact.cli`)."""
    from lucille.workspace.pr_impact.cli import main

    return main(argv, prog=prog)


def slice_main(argv: list[str], prog: str = "lu slice") -> int:
    """Run ``lu slice`` (:mod:`lucille.workspace.slice.cli`)."""
    from lucille.workspace.slice.cli import main

    return main(argv, prog=prog)


def spec_main(argv: list[str], prog: str = "lu spec") -> int:
    """Run ``lu spec`` (:mod:`lucille.workspace.spec.cli`)."""
    from lucille.workspace.spec.cli import main

    try:
        return main(argv, prog=prog)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2


def lsp_main(argv: list[str], prog: str = "lu lsp") -> int:
    """Run ``lu lsp`` (:mod:`lucille.workspace.lsp.cli`)."""
    from lucille.workspace.lsp.cli import main

    return main(argv, prog=prog)


def stored_graph_parts(
    root: Path,
    copybook_paths: Iterable[str],
    *,
    cache_dir: Path | None = None,
    config: Any | None = None,
    config_explicit: bool = False,
) -> dict[str, Any]:
    """Current ``GraphPart``s already stored in the ``lu init`` facts cache
    or scan database for *root*, keyed by resolved path, without parsing."""
    from lucille.workspace.agent.scope_store import stored_graph_parts as _impl

    return _impl(
        root,
        copybook_paths,
        cache_dir=cache_dir,
        config=config,
        config_explicit=config_explicit,
    )


__all__ = [
    "QUESTION_COMMANDS",
    "bench_main",
    "cobol_commands",
    "docs_main",
    "field_impact_main",
    "floorplan_main",
    "lsp_main",
    "pr_impact_main",
    "slice_main",
    "spec_main",
    "stored_graph_parts",
    "testdata_main",
]
