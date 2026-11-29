"""A file's facts as a JSON value, for the scan database.

The per-user facts store keeps :class:`~.facts.FileFacts` as pickles. The
scan database sits in the checkout and may be shared, so it holds only
JSON: :func:`encode` writes the facts every root-wide index reads (not the
:data:`~.facts.HEAVY_FIELDS` and not the scope rows, which have their own
tables), and :func:`decode` gives back an equal ``FileFacts`` with those
left out (``heavy`` False). :func:`encode_heavy` and :func:`decode_heavy`
do the same for the heavy fields: the field-flow reports and the statements.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from .envelope import Caveat


def _caveats(held: list[Any]) -> list[Caveat]:
    return [Caveat(kind, detail, effect) for kind, detail, effect in held]


def encode(facts: Any) -> dict[str, Any]:
    """*facts* (a ``FileFacts``) without its heavy fields, as a JSON value."""
    from lucille.cobol.api import graph_part_to_json

    scope = facts.scope
    return {
        "path": facts.path,
        "display": facts.display,
        "stamps": {
            name: None if stamp is None else list(stamp)
            for name, stamp in facts.stamps.items()
        },
        "failed": facts.failed,
        "caveats": [[c.kind, c.detail, c.effect] for c in facts.caveats],
        "units": [dataclasses.asdict(unit) for unit in facts.units],
        "graph_part": None
        if facts.graph_part is None
        else graph_part_to_json(facts.graph_part),
        "expanded": facts.expanded,
        "health": facts.health,
        "fingerprints": [list(entry) for entry in facts.fingerprints],
        "scope": None
        if scope is None
        else {
            "is_copybook": scope.is_copybook,
            "units": scope.units,
            "declared": sorted(scope.declared),
            "unresolved": [list(pair) for pair in scope.unresolved],
        },
        "uses": facts.uses,
    }


def decode(held: dict[str, Any]) -> Any:
    """The ``FileFacts`` :func:`encode` wrote; raises (``KeyError``,
    ``TypeError``, ``ValueError``) on a value of another shape."""
    from lucille.cobol.api import graph_part_from_json

    from .codebase_index import UnitFacts
    from .facts import FileFacts, ScopeFacts

    part = None
    if held["graph_part"] is not None:
        part = graph_part_from_json(held["graph_part"])
        if part is None:
            raise ValueError("graph part of another shape")
    scope = held["scope"]
    return FileFacts(
        path=held["path"],
        display=held["display"],
        stamps={
            name: None if stamp is None else (stamp[0], stamp[1])
            for name, stamp in held["stamps"].items()
        },
        failed=held["failed"],
        caveats=_caveats(held["caveats"]),
        units=[UnitFacts(**unit) for unit in held["units"]],
        graph_part=part,
        expanded=held["expanded"],
        health=held["health"],
        fingerprints=[
            (name, depth, prints) for name, depth, prints in held["fingerprints"]
        ],
        scope=None
        if scope is None
        else ScopeFacts(
            is_copybook=scope["is_copybook"],
            units=scope["units"],
            declared=frozenset(scope["declared"]),
            unresolved=[(detail, effect) for detail, effect in scope["unresolved"]],
        ),
        uses=held["uses"],
        heavy=False,
    )


def encode_heavy(facts: Any) -> dict[str, Any]:
    """The :data:`~.facts.HEAVY_FIELDS` of *facts* as a JSON value."""
    return {
        "lineage": [
            {
                "program": entry.program,
                "report": entry.report,
                "edge_files": [[list(key), file] for key, file in entry.edge_files],
                "start_names": entry.start_names,
            }
            for entry in facts.lineage
        ],
        "lineage_problems": facts.lineage_problems,
        "statements": [dataclasses.asdict(row) for row in facts.statements],
    }


def decode_heavy(held: dict[str, Any]) -> dict[str, Any]:
    """Field name -> value of the heavy fields :func:`encode_heavy` wrote;
    raises on a value of another shape."""
    from .facts import LineageFacts
    from .navigation import StatementRow

    return {
        "lineage": [
            LineageFacts(
                program=entry["program"],
                report=entry["report"],
                edge_files=[
                    ((program, line, kind, statement), file)
                    for (program, line, kind, statement), file in entry["edge_files"]
                ],
                start_names=entry["start_names"],
            )
            for entry in held["lineage"]
        ],
        "lineage_problems": list(held["lineage_problems"]),
        "statements": [StatementRow(**row) for row in held["statements"]],
    }
