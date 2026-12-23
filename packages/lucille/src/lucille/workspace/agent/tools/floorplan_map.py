"""``floorplan_map``: look things up in the map ``lu floorplan build``
wrote (``<root>/.lucille/floorplan/graph.json``), as the map's own Ask bar does."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.core import workdir
from lucille.workspace.floorplan.query import GraphQuery, QueryError, load_graph

from ..envelope import Response, ToolError, clamp_limit
from .common import BaseTools

#: The map folder under the root, as ``lu floorplan build`` writes it.
MAP_DIR = f"{workdir.DIR}/{workdir.FLOORPLAN}"


def map_path(root: Path) -> Path:
    """The map's graph.json (an older version's ``<root>/floorplan`` is
    read where it is: a lookup moves nothing)."""
    return workdir.floorplan_dir(root, migrate=False) / "graph.json"


class MapTools(BaseTools):
    def floorplan_map(
        self,
        command: str,
        query: str | None = None,
        id: str | None = None,  # noqa: A002 - the map's word for it
        to: str | None = None,
        kind: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """The map's parts, members and transactions: overview (the parts
        and flows), find (by name and description: *query*), show (one item
        by *id*: what it uses, what uses it), path (the shortest chain of
        calls, copies and data from *id* to *to*), impact (what a change to
        *id* reaches), crud (its row or column of the CRUD matrix), lineage
        (dataflow predecessors and successors of store *id*), or facts (what
        the map's scan database records about *id*, or the names in *query*)."""
        file = map_path(self.workspace.root)
        if not file.is_file():
            raise ToolError(
                f"no map at {MAP_DIR}/graph.json: run lu floorplan build on the root"
            )
        if not self.workspace.under_root(file.resolve()):
            # a linked .lucille or map folder: its graph is not this root's
            raise ToolError(
                f"the map {file} leads outside the root: remove the link and "
                "run lu floorplan build on the root"
            )
        args = {
            "find": [query or ""],
            "show": [id or ""],
            "path": [id or "", to or ""],
            "impact": [id or ""],
            "crud": [id or ""],
            "lineage": [id or ""],
        }
        response = Response()
        if command == "facts":
            # imported here: the floorplan CLI loads the scan, and with it
            # every language's parser, which the other commands do not need
            from lucille.workspace.floorplan.cli import query_facts
            from lucille.workspace.floorplan.scan_data import map_scan_db

            # the map's scan database, links resolved, must be under the root
            # resolved once: the path checked is the path opened; a
            # PostgreSQL database the checkout configures is not a path
            found = map_scan_db(file.parent)
            db = found.resolve() if isinstance(found, Path) else found
            if isinstance(db, Path) and not self.workspace.under_root(db):
                raise ToolError(
                    f"the map's scan database {db} is outside the root: "
                    "rebuild the map with lu floorplan build on the root"
                )
            names = [n for n in ((query or "").split() or [id or ""]) if n]
            try:
                facts = query_facts(load_graph(file), file, str(db), names)
            except QueryError as exc:
                raise ToolError(str(exc)) from exc
            return response.build(
                {"items": response.cap(facts, clamp_limit(limit), "items")}
            )
        try:
            graph = GraphQuery(load_graph(file))
            result = graph.run(command, args.get(command, []), kind, clamp_limit(limit))
        except QueryError as exc:
            raise ToolError(str(exc)) from exc
        answer = result if isinstance(result, dict) else {"items": result}
        if command == "crud":
            # one row or column of the matrix: its cells are the list *limit* caps
            for field in ("stores", "members"):
                if isinstance(answer.get(field), list):
                    answer[field] = response.cap(
                        answer[field], clamp_limit(limit), field
                    )
        # members changed since that scan are not on the map
        answer["map_scanned_at"] = graph.g.get("meta", {}).get("scanAt")
        return response.build(answer)
