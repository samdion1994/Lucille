"""Static CALLs of abend services that never return to the caller."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from ..models.statements.base import ClauseAttr, iter_clause_bodies
from ..models.statements.call import CallStatement
from ..models.statements.control import (
    EvaluateStatement,
    GoStatement,
    IfStatement,
    RaiseStatement,
    ResumeStatement,
)
from ..models.statements.misc import ExitStatement, NextSentenceStatement
from ._procedures import _exhaustive_arms

#: IBM abend services that end the run unit and never return: Language
#: Environment's CEE3ABD ("CEE3ABD does not return", ``le_signatures``) and
#: the COBOL library's ILBOABN0. Site-specific abend modules (``ABEND``,
#: ``CKRABEND``) are left out: whether they return is not known here. A
#: site names its own with :func:`set_site_abend_programs` (the CLI's
#: ``--abend-program`` / ``project.abend_programs`` in ``lucille.toml``).
NON_RETURNING_ABEND_PROGRAMS = frozenset({"CEE3ABD", "ILBOABN0"})

#: The site's own non-returning abend routines (``CBLTWRAP1``, ``CSDABEND``
#: ...), upper-cased. Process-wide: set it in the process that analyzes,
#: as the CLI does for each file it parses.
_site_abend_programs: frozenset[str] = frozenset()

#: :func:`using_site_abend_programs`' list, for the thread that entered the
#: block only. Thread-local, so two threads of one process (the MCP server's
#: tool call and its index warm-up) each see their own list: a process-wide
#: swap restored by one thread would cut the list from under the other.
_scoped = threading.local()


def _normalize(names: Iterable[str]) -> frozenset[str]:
    return frozenset(
        n.strip().strip("'\"").upper() for n in names if n and n.strip().strip("'\"")
    )


def set_site_abend_programs(names: Iterable[str] | None) -> None:
    """Treat a static ``CALL`` of any of *names* as never returning, like
    ``CALL 'CEE3ABD'``; ``None`` or empty clears the list."""
    global _site_abend_programs
    _site_abend_programs = _normalize(names or ())


def site_abend_programs() -> frozenset[str]:
    """The site's abend routines in effect (upper-cased): the innermost
    :func:`using_site_abend_programs` block of this thread, else what
    :func:`set_site_abend_programs` set."""
    scoped: frozenset[str] | None = getattr(_scoped, "names", None)
    return _site_abend_programs if scoped is None else scoped


@contextmanager
def using_site_abend_programs(names: Iterable[str] | None) -> Iterator[None]:
    """:func:`set_site_abend_programs` for the ``with`` block only, and only
    in the thread that entered it."""
    saved = getattr(_scoped, "names", None)
    _scoped.names = _normalize(names or ())
    try:
        yield
    finally:
        _scoped.names = saved


def is_abend_program(name: str | None) -> bool:
    """Whether a CALL of program *name* never returns: an IBM abend service
    or one of the site's own (:func:`set_site_abend_programs`)."""
    target = (name or "").strip().strip("'\"").upper()
    return target in NON_RETURNING_ABEND_PROGRAMS or target in site_abend_programs()


def abend_call_target(stmt: Any) -> str | None:
    """The abend service *stmt* CALLs statically, or None.

    Only a literal ``CALL 'CEE3ABD'`` counts: a dynamic CALL through a data
    name may name any program at run time.
    """
    if not isinstance(stmt, CallStatement) or stmt.is_dynamic:
        return None
    target = (stmt.called_program or "").strip().strip("'\"").upper()
    return target if is_abend_program(target) else None


def _is_escaping_stmt(
    node: Any,
    is_terminator: Callable[[Any], bool],
    in_inline_perform: bool,
) -> bool:
    """Whether *node* itself can jump past following statements without
    satisfying *is_terminator*."""
    if isinstance(node, (NextSentenceStatement, RaiseStatement, ResumeStatement)):
        return True
    if isinstance(node, GoStatement):
        return not is_terminator(node)
    if isinstance(node, ExitStatement):
        exit_type = (node.exit_type or "").upper()
        if exit_type in ("PARAGRAPH", "SECTION"):
            return True
        if exit_type in ("PERFORM", "PERFORM CYCLE") and not in_inline_perform:
            return True
    return False


def _stmt_may_escape(stmt: Any, is_terminator: Callable[[Any], bool]) -> bool:
    """Whether *stmt* (or a statement nested in it) may skip statements after
    it in the enclosing sequence without satisfying *is_terminator*."""
    stack: list[tuple[Any, bool]] = [(stmt, False)]
    seen: set[int] = set()
    while stack:
        node, in_inline_perform = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if _is_escaping_stmt(node, is_terminator, in_inline_perform):
            return True
        for body in iter_clause_bodies(node):
            child_in_perform = in_inline_perform or body.attr == ClauseAttr.INLINE
            stack.extend((child, child_in_perform) for child in body.statements)
    return False


def _arm_terminates(
    arm: list[Any],
    branch_results: dict[int, bool],
    is_terminator: Callable[[Any], bool],
) -> bool:
    """Whether *arm* unconditionally reaches a terminator in execution order."""
    for s in arm:
        terminates = (
            branch_results[id(s)]
            if isinstance(s, (IfStatement, EvaluateStatement))
            else is_terminator(s)
        )
        if terminates:
            return True
        if _stmt_may_escape(s, is_terminator):
            return False
    return False


def branch_terminates_in_order(stmt: Any, is_terminator: Callable[[Any], bool]) -> bool:
    """Whether *stmt* is an exhaustive IF / EVALUATE whose every arm reaches a
    terminator when evaluated in execution order.

    Unlike :func:`._procedures.branch_terminates`, an arm is rejected if an
    earlier statement can transfer control past a later terminator (e.g.
    ``IF B = 1 EXIT PARAGRAPH END-IF STOP RUN`` or ``NEXT SENTENCE``).
    """
    if _exhaustive_arms(stmt) is None:
        return False
    result: dict[int, bool] = {}
    stack: list[tuple[Any, bool]] = [(stmt, False)]
    while stack:
        node, expanded = stack.pop()
        if id(node) in result:
            continue
        arms = _exhaustive_arms(node)
        if arms is None:
            result[id(node)] = False
            continue
        nested = [
            s
            for arm in arms
            for s in arm
            if isinstance(s, (IfStatement, EvaluateStatement))
        ]
        if not expanded:
            stack.append((node, True))
            stack.extend((s, False) for s in nested if id(s) not in result)
            continue
        result[id(node)] = all(
            _arm_terminates(arm, result, is_terminator) for arm in arms
        )
    return result[id(stmt)]


def sequence_terminates(
    statements: Iterable[Any], is_terminator: Callable[[Any], bool]
) -> bool:
    """Whether *statements* unconditionally reaches a terminator in execution
    order, without an earlier transfer being able to skip past it."""
    for s in statements:
        terminates = (
            branch_terminates_in_order(s, is_terminator)
            if isinstance(s, (IfStatement, EvaluateStatement))
            else is_terminator(s)
        )
        if terminates:
            return True
        if _stmt_may_escape(s, is_terminator):
            return False
    return False


def abend_call_terminates(stmt: Any, is_terminator: Callable[[Any], bool]) -> bool:
    """Whether *stmt* is a static abend CALL that never falls through.

    A bare ``CALL 'CEE3ABD'`` ends the run unconditionally. When an
    ``ON EXCEPTION`` or ``ON OVERFLOW`` recovery handler is present (reachable
    under ``DYNAM`` if the service cannot be loaded), control can fall through
    unless every present handler also terminates in execution order.
    """
    if abend_call_target(stmt) is None:
        return False
    for handler in (stmt.on_exception, stmt.on_overflow):
        if handler is not None and not sequence_terminates(handler, is_terminator):
            return False
    return True
