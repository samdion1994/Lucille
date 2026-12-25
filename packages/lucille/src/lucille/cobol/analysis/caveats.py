"""The ``caveats`` every analyzer report carries.

The analyzers follow one rule: a finding is *exact by construction, or
absent*. The other half of that rule is that what an analyzer could not
check is said, never dropped -- otherwise a quiet report reads as a clean
one. Every report's ``to_dict()`` therefore has a ``"caveats"`` key: a list
of plain-English sentences, one per blind spot, empty only when the analyzer
saw everything it needed. Reports with a more specific field
(``unresolved``, ``unchecked``, ``unresolved_count``) keep it, and also name
it in ``caveats``, so a consumer that reads one key reads them all.

Most blind spots come from the program, not from the analyzer, and several
analyzers share them. This module computes those once, with one wording, so
two reports never describe the same gap differently:

* :func:`input_caveats` -- a ``COPY`` member that was not expanded. Every
  analyzer is blind to what the member held, so every report carries it.
* :func:`call_caveats` -- a ``CALL identifier`` whose value no analysis
  found. Analyzers that report on called programs carry it.
* :func:`flow_caveats` -- a ``PERFORM`` / ``GO TO`` / ``THRU`` / SORT or
  MERGE procedure that names no paragraph or section of the unit. Analyzers
  that read the control flow graph carry it.
* :func:`parse_caveats` -- what the *parse* lost (errors recovered from,
  statements dropped, ``EXEC SQL INCLUDE`` members not found). The tree
  cannot show it, so the CLI and ``scan``, which hold the parse result, add
  it to the reports they print.
* :func:`error_caveats` -- files a multi-file report could not read.

:func:`merge_caveats` joins lists without repeating a sentence. The
contract test ``tests/contracts/test_report_caveats.py`` pins which analyzer
carries which family, and that every report and every CLI report command
has the key.
"""

from __future__ import annotations

import re
import textwrap
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from lucille.core.caveats import (
    CAVEAT_ENVELOPE_KEY,
    CAVEAT_KINDS,
    CaveatEnvelope,
    StructuredCaveat,
    build_caveat_envelope,
    classify_caveat,
)

from ..models.program import CobolProgram

if TYPE_CHECKING:
    from .program_flow.models import ProgramFlowReport

#: The key every report's ``to_dict()`` carries.
CAVEATS_KEY = "caveats"

#: ``PERFORM FOREVER`` (a GnuCOBOL / Micro Focus inline loop) reaches the
#: flow graph as a PERFORM of a procedure named FOREVER; one that is not
#: declared is the loop, not a missing paragraph.
_LOOP_WORDS = frozenset({"FOREVER"})

#: Flow edge types whose target must be a procedure of the unit.
_PROCEDURE_EDGE_TYPES = frozenset(
    {
        "PERFORM",
        "PERFORM_THRU",
        "GOTO",
        "GOTO_DEPENDING",
        "SORT_INPUT_PROCEDURE",
        "SORT_INPUT_PROCEDURE_THRU",
        "SORT_OUTPUT_PROCEDURE",
        "SORT_OUTPUT_PROCEDURE_THRU",
        "MERGE_OUTPUT_PROCEDURE",
        "MERGE_OUTPUT_PROCEDURE_THRU",
        "XML_PROCESSING_PROCEDURE",
        "XML_PROCESSING_PROCEDURE_THRU",
        "CICS_HANDLE",
        "SQL_WHENEVER",
        "ALTER",
    }
)


def merge_caveats(*sources: Iterable[str] | None) -> list[str]:
    """Join caveat lists in order, keeping the first copy of each sentence."""
    merged: list[str] = []
    seen: set[str] = set()
    for source in sources:
        for caveat in source or ():
            if caveat not in seen:
                seen.add(caveat)
                merged.append(caveat)
    return merged


def input_caveats(ast: CobolProgram | None) -> list[str]:
    """What every analyzer of *ast* is blind to: COPY members not expanded.

    The parser blanks a ``COPY`` it cannot resolve and records the line
    range on :attr:`CobolProgram.omitted_copy_lines`; whatever the member
    declared or did is not in the tree.
    """
    holes = getattr(ast, "omitted_copy_lines", ()) or ()
    if not holes:
        return []
    lines = ", ".join(_line_range(first, last) for first, last in holes)
    count = len(holes)
    noun = "COPY statement" if count == 1 else "COPY statements"
    return [
        f"{count} {noun} not expanded (line {lines}): the member was not on "
        "the copybook path, so the data items and statements it holds are "
        "not in this report"
    ]


def call_caveats(ast: CobolProgram | None) -> list[str]:
    """Dynamic ``CALL identifier`` statements of *ast* whose possible program
    names no analysis found. The called program is unknown, so nothing about
    it can be in a report."""
    if ast is None or ast.procedure_division is None:
        return []
    unknown: list[str] = []
    for call in ast.procedure_division.find_all_by_type("CallStatement"):
        if not getattr(call, "is_dynamic", False):
            continue
        if getattr(call, "possible_values", None):
            continue
        name = getattr(call, "called_program", None) or "?"
        unknown.append(f"{name} (line {_line(call)})")
    if not unknown:
        return []
    # "Not resolved", not "unknowable": DynamicCallAnalyzer (the `analyze`
    # command) may still find candidates when it has run on another tree.
    return [
        f"{len(unknown)} dynamic CALL(s) whose target program is not resolved "
        f"here: {', '.join(unknown)}; the program(s) called there are not in "
        "this report"
    ]


def flow_caveats(flow: ProgramFlowReport | None) -> list[str]:
    """Procedure references in *flow* that name no paragraph or section of
    the unit (often one that lives in a copybook that was not expanded).

    The flow graph keeps such an edge, but its target has no node: what
    runs there, and whatever it PERFORMs in turn, is missing from every
    answer built on the graph.
    """
    if flow is None:
        return []
    known = {node.key for node in flow.nodes}
    missing: dict[str, list[int]] = {}
    for edge in flow.edges:
        edge_type = getattr(edge.edge_type, "value", edge.edge_type)
        if edge_type not in _PROCEDURE_EDGE_TYPES:
            continue
        for target in (edge.target, getattr(edge, "thru_target", None)):
            if target and target not in known and target not in _LOOP_WORDS:
                line = getattr(edge.location, "line", 0) or 0
                lines = missing.setdefault(target, [])
                if line and line not in lines:
                    lines.append(line)
    return missing_procedure_caveats(missing)


def missing_procedure_caveats(missing: Mapping[str, Iterable[int]]) -> list[str]:
    """The one sentence naming procedures referenced but not defined, from
    ``{name: lines referenced on}`` (lines may be empty)."""
    missing = {n: v for n, v in missing.items() if n.upper() not in _LOOP_WORDS}
    if not missing:
        return []
    parts = []
    for name, lines in sorted(missing.items()):
        numbers = sorted(set(lines))
        parts.append(
            f"{name} (line {', '.join(str(n) for n in numbers)})" if numbers else name
        )
    return [
        f"{len(parts)} procedure name(s) referenced but not defined in this "
        f"program: {', '.join(parts)}; control flow through them is not in "
        "this report"
    ]


def with_caveats(
    data: dict[str, Any], *sources: Iterable[str] | None
) -> dict[str, Any]:
    """*data* with its ``caveats`` key present, the sources merged after
    whatever it already had. Returns *data* itself, updated."""
    data[CAVEATS_KEY] = merge_caveats(data.get(CAVEATS_KEY), *sources)
    return data


def with_caveat_envelope(
    data: dict[str, Any], *, key: str = CAVEAT_ENVELOPE_KEY
) -> dict[str, Any]:
    """Attach a structured :class:`CaveatEnvelope` to *data* alongside
    ``data["caveats"]``.

    Leaves ``data["caveats"]`` (``list[str]``) completely untouched so existing
    report consumers and contract tests see no schema change. Returns *data*
    itself, updated.
    """
    data[key] = build_caveat_envelope(data.get(CAVEATS_KEY)).to_dict()
    return data


_DROPPED = re.compile(
    r"^(?:Unparsed tokens starting at|Unsupported statement|Unparsed token) "
    r"'(?P<token>[^']*)'(?: at line (?P<line>\d+))?.* skipped"
)
_SQL_INCLUDE = re.compile(r"^EXEC SQL INCLUDE (\S+) was not expanded")


def parse_caveats(error_count: int, warnings: Iterable[object] | None) -> list[str]:
    """What the *parse* lost, which no analyzer of the tree can see: errors
    recovered from, statements the parser dropped, ``EXEC SQL INCLUDE``
    members not found.

    Takes ``len(ParseResult.errors)`` and ``ParseResult.warnings``. A COPY
    member not found is not repeated here: the tree records it, and
    :func:`input_caveats` says it.
    """
    caveats: list[str] = []
    if error_count > 0:
        caveats.append(
            f"the program parsed with {error_count} error(s): this report covers "
            "only what the parser recovered"
        )
    dropped: list[str] = []
    includes: list[str] = []
    for warning in warnings or ():
        text = str(warning)
        match = _DROPPED.match(text)
        if match:
            line = match.group("line")
            token = match.group("token")
            dropped.append(f"'{token}' (line {line})" if line else f"'{token}'")
            continue
        include = _SQL_INCLUDE.match(text)
        if include and include.group(1) not in includes:
            includes.append(include.group(1))
    if dropped:
        caveats.append(
            f"{len(dropped)} statement(s) or clause(s) not parsed and dropped "
            f"from the tree: {', '.join(dropped)}; what they do is not in this "
            "report"
        )
    if includes:
        caveats.append(
            f"{len(includes)} EXEC SQL INCLUDE member(s) not found: "
            f"{', '.join(includes)}; their declarations are not in this report"
        )
    return caveats


def error_caveats(errors: Iterable[Mapping[str, Any]] | None) -> list[str]:
    """One sentence per file a multi-file report could not read, from its
    ``errors`` entries (``{"path": ..., "error": ...}``)."""
    caveats: list[str] = []
    for entry in errors or ():
        path = entry.get("path") or entry.get("file") or "?"
        reason = entry.get("error") or entry.get("message") or "error"
        caveats.append(f"{path}: not analyzed ({reason})")
    return caveats


def _line(node: Any) -> int:
    location = getattr(node, "location", None)
    return int(getattr(location, "line", 0) or 0)


def _line_range(first: int, last: int) -> str:
    return str(first) if first == last else f"{first}-{last}"


__all__ = [
    "CAVEATS_KEY",
    "CAVEAT_ENVELOPE_KEY",
    "CAVEAT_KINDS",
    "CaveatEnvelope",
    "StructuredCaveat",
    "build_caveat_envelope",
    "call_caveats",
    "classify_caveat",
    "error_caveats",
    "flow_caveats",
    "input_caveats",
    "merge_caveats",
    "missing_procedure_caveats",
    "parse_caveats",
    "with_caveat_envelope",
    "with_caveats",
]


#: The heading of the caveats block every text report ends with.
CAVEATS_HEADING = "Caveats (what could not be checked):"

#: Width the caveats block wraps at.
_TEXT_WIDTH = 100


def caveat_sentence(caveat: object) -> str:
    """One caveat as a sentence: a report's caveats are strings, an MCP
    tool's are ``{"kind", "detail", "effect"}`` dicts (``[kind] detail --
    effect``)."""
    if isinstance(caveat, Mapping):
        text = str(caveat.get("detail", ""))
        if caveat.get("kind"):
            text = f"[{caveat['kind']}] {text}"
        if caveat.get("effect"):
            text += f" -- {caveat['effect']}"
        return text
    return str(caveat)


def caveats_text(caveats: Iterable[object] | None) -> list[str]:
    """The caveats block a text report ends with: a blank line, the
    :data:`CAVEATS_HEADING`, then one wrapped ``  - sentence`` per caveat.
    Empty when there are none, so a clean report ends with its body.

    Every text output (each report's ``to_text()``, the CLI's text
    rendering of any report, the question subcommands) ends with this
    block, so a reader finds what was not checked in one place, worded one
    way."""

    sentences = [caveat_sentence(c) for c in caveats or ()]
    if not sentences:
        return []
    lines = ["", CAVEATS_HEADING]
    for sentence in sentences:
        lines.extend(
            textwrap.wrap(
                sentence,
                _TEXT_WIDTH,
                initial_indent="  - ",
                subsequent_indent="    ",
                break_long_words=False,
                break_on_hyphens=False,
            )
            or ["  - "]
        )
    return lines
