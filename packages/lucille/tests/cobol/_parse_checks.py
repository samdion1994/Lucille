"""Assertions shared by the COBOL parser tests."""

from __future__ import annotations

from typing import Any


def parsed_cleanly(
    result: Any, errors: tuple[str, ...] = (), warnings: tuple[str, ...] = ()
) -> Any:
    """Assert the AST is built and the parse reports exactly *errors*
    (messages) and *warnings*, then return *result*.

    A clause the parser drops shows up as a warning, so a smoke test that
    only checked for an AST could not see it.
    """
    assert result.ast is not None
    assert [getattr(e, "message", str(e)) for e in result.errors] == list(errors)
    assert list(result.warnings) == list(warnings)
    return result
