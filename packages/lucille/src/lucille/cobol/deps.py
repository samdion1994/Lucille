"""The CALL and COPY dependencies of COBOL programs (``lu cobol deps``)."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from lucille.core.source_io import read_source

from ._suffixes import copy_member_key
from .parser import parse_cobol
from .plugins.options import ErrorRecoveryMode
from .preprocess.copy_statement_parser import extract_copy_statements


def program_deps(source: str, filename: str) -> dict[str, Any]:
    """Static CALL targets (user-defined functions included), dynamic CALLs
    and COPY members of one program."""

    copies = sorted(
        {
            copy_member_key(c.member_name)
            for c in extract_copy_statements(source, filename, active_only=True)
        }
    )
    result = parse_cobol(
        source, filename=filename, error_recovery=ErrorRecoveryMode.COLLECT_ALL
    )
    calls: set[str] = set()
    dynamic: set[str] = set()
    if result.ast is not None:
        for node in result.ast.find_all_by_type("CallStatement"):
            target = getattr(node, "called_program", None)
            if not target:
                continue
            # Upper case, as the scan stores it: a program name in a CALL
            # literal is matched without regard to case.
            if not getattr(node, "is_dynamic", False):
                target = str(target).upper()
            (dynamic if getattr(node, "is_dynamic", False) else calls).add(target)
        for unit in result.ast.program_units():
            # A user-defined function (FUNCTION-ID) is called like a program.
            calls.update(name for name, _line in unit.user_function_calls())
    return {
        "file": filename,
        "calls": sorted(calls),
        "dynamic_calls": sorted(dynamic),
        "copybooks": copies,
        "parsed": result.ast is not None,
    }


def deps(paths: Iterable[str | Path]) -> list[dict[str, Any]]:
    """:func:`program_deps` of each file in *paths*, read as UTF-8 (bad bytes
    replaced). Raises ``FileNotFoundError`` for a path that is not a file."""
    out = []
    for path in paths:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(str(path))
        out.append(program_deps(read_source(p), str(path)))
    return out
