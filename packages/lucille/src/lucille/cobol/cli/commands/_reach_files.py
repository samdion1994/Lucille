"""What ``reach`` needs of each program file, kept between runs.

``reach`` follows a value in statement order, so it reads the programs'
syntax trees. Most programs of a checkout have nothing to do with one
question: the start is not a name of theirs and no dataset leads to them.
What the command says about such a program all the same (its PROGRAM-ID,
what its parse lost) and the names a start can be found under are kept per
file, so the next run parses only the programs the flow gets to.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from typing import Any

from .. import _common
from .._common import _UNEXPANDED_COPY, _cache_dir, _source_format_kwargs

Origin = Callable[[int], tuple[str, int] | None]


def _lost(path: str, result: Any) -> list[str]:
    """What the parse of *path* lost (a dropped statement, a COPY not
    expanded): it hides flows no analysis of the tree can see."""
    from ...analysis.caveats import parse_caveats

    lost = [
        f"{os.path.basename(path)}: {caveat}"
        for caveat in parse_caveats(
            len(result.errors), getattr(result, "warnings", None)
        )
    ]
    members = [
        m.group(1)
        for m in map(_UNEXPANDED_COPY.match, map(str, result.warnings or []))
        if m
    ]
    if members:
        lost.append(
            f"{os.path.basename(path)}: copybooks not expanded "
            f"({', '.join(dict.fromkeys(members))}); flows through their "
            "fields are missing -- pass --copybook-path DIR"
        )
    return lost


def _settings(args: argparse.Namespace) -> tuple[Any, ...]:
    """Every option that changes a file's parse."""
    return (
        tuple(getattr(args, "copybook_path", None) or ()),
        getattr(args, "dialect", None),
        getattr(args, "error_recovery", None),
        tuple(sorted(_source_format_kwargs(args).items())),
        tuple(getattr(args, "define", None) or ()),
        tuple(getattr(args, "abend_programs", None) or ()),
        getattr(args, "encoding", None),
        bool(getattr(args, "strict_copybooks", False)),
    )


class ReachFiles:
    """The program files of one ``reach`` run."""

    def __init__(self, args: argparse.Namespace) -> None:
        from ..._facts_cache import FactsCache

        self.args = args
        directory = _cache_dir(args)
        self._cache = (
            FactsCache(directory, "reach", _settings(args)) if directory else None
        )
        #: path -> (tree, origin) of the files parsed in this run.
        self._parsed: dict[str, tuple[Any, Origin]] = {}

    def read(self, path: str) -> dict[str, Any] | None:
        """``{"name", "lost", "names"}`` of *path*: its PROGRAM-ID (upper
        case), what its parse lost and the names a start can be found under
        (:func:`~lucille.cobol.analysis.value_reach.start_names`); None when
        the file gives no tree. From the kept row while the file, the
        copybooks it expanded and the copybook folders are as they were."""
        held = self._cache.get(path) if self._cache is not None else None
        if isinstance(held, dict) and _is_row(held):
            return dict(held)
        return self._parse(path)

    def tree(self, path: str) -> tuple[Any, Origin] | None:
        """The syntax tree of *path* and its line map, parsed now unless
        :meth:`read` already had to."""
        if path not in self._parsed and self._parse(path, keep=False) is None:
            return None
        return self._parsed[path]

    def _parse(self, path: str, *, keep: bool = True) -> dict[str, Any] | None:
        from ..._facts_cache import directory_stamps, stamp
        from ...analysis.value_reach import start_names
        from ...preprocess._system_copybooks import with_system_copybooks

        own = stamp(path)
        one = argparse.Namespace(**vars(self.args))
        one.file = path
        result, _profile = _common._do_parse(one)
        if result.ast is None:
            return None
        source_map = getattr(result, "expansion_source_map", None)
        from .lineage import _origin_of

        self._parsed[path] = (result.ast, _origin_of(path, source_map))
        row = {
            "name": (result.ast.program_name or os.path.basename(path)).upper(),
            "lost": _lost(path, result),
            "names": sorted(start_names(result.ast)),
        }
        if keep and self._cache is not None and own is not None:
            stamps: dict[str, Any] = {path: own}
            for file, _line in (source_map or {}).values():
                if file not in stamps:
                    stamps[file] = stamp(file)
            paths = list(getattr(self.args, "copybook_path", None) or [])
            stamps.update(directory_stamps(with_system_copybooks(paths)))
            self._cache.put(path, row, stamps)
        return row


def _is_row(held: dict[str, Any]) -> bool:
    return (
        isinstance(held.get("name"), str)
        and isinstance(held.get("lost"), list)
        and isinstance(held.get("names"), list)
    )
