"""The first test of a ``PERFORM`` loop that tests before each pass (#534).

A ``PERFORM ... UNTIL`` / ``VARYING`` / ``TIMES`` loop without ``WITH TEST
AFTER`` may run its body zero times. When each field its first test reads
can hold only a few values the program writes as constants -- its VALUE
clause and the fixed values written to it outside the loop's body (the
caller says which) -- that test is decided here for every combination of
them: the body runs at least once, or never. Anything else is left
undecided, as in :mod:`.const_fold`, whose operand and condition evaluation
this reuses.
"""

from __future__ import annotations

import itertools
import re
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from .._vocabulary import SPACE_WORDS, ZERO_WORDS
from ..layout.fields import FieldCategory
from ..models.statements.base import LogicalExpression
from ..models.statements.control import PerformStatement
from ..models.statements.data import InitializeStatement, MoveStatement, SetStatement
from .const_fold import (
    _TEXT_CATEGORIES,
    _apply_move_target,
    _condition_operand,
    _condition_value,
    _decide,
    _fold_move,
    _poison_names,
    _resolve_move_source,
    _safe_resolve,
)

if TYPE_CHECKING:
    from ..layout.fields import FieldSpec
    from ..layout.program import ProgramLayoutIndex

_Value = Decimal | str
_Env = dict[str, _Value]

_QUALIFIER = re.compile(r"\s+(?:OF|IN)\s+", re.IGNORECASE)

#: Most combinations of candidate values `first_test` tries.
_MAX_COMBINATIONS = 64


def loop_tests(loop: PerformStatement) -> list[tuple[str | None, str | None, Any]]:
    """``(variable, FROM value, condition tree)`` of each test *loop* makes
    before its first pass, in order: the UNTIL, or each VARYING / AFTER
    with the value it starts from. Empty for TIMES and SIMPLE."""
    if loop.perform_type == "UNTIL":
        return [(None, None, _tree(loop.until_condition))]
    if loop.perform_type != "VARYING" or not loop.varying_clause:
        return []
    # The VARYING phrase's own UNTIL is the statement's `until_condition`.
    first = {"until_condition": loop.until_condition, **loop.varying_clause}
    return [
        (
            str(clause.get("variable") or "") or None,
            str(clause.get("from_value") or "") or None,
            _tree(clause.get("until_condition")),
        )
        for clause in (first, *loop.after_clauses)
    ]


def _tree(condition: Any) -> Any:
    return getattr(condition, "condition_tree", None) or condition


def first_test(
    loop: PerformStatement,
    index: ProgramLayoutIndex,
    candidates: dict[str, list[_Value]],
) -> bool | None:
    """True when *loop*'s body runs at least once, False when it never runs,
    None when that does not follow.

    *candidates* maps the qualified name of each field the tests read
    whose value before the loop is one of a few constants to those values;
    every other field is unknown. The VARYING / AFTER variables start from
    their FROM value."""
    envs = _envs(candidates)
    if envs is None:
        return None
    verdicts = {_first_test_with(loop, index, env) for env in envs}
    if len(verdicts) != 1:
        return None
    return verdicts.pop()


def residual_test(
    loop: PerformStatement,
    index: ProgramLayoutIndex,
    candidates: dict[str, list[_Value]],
) -> Any:
    """The one test *loop* makes before its first pass, with each part
    that every combination of *candidates* decides the same way folded
    away (`first_test`'s fields and starting values). None when the loop
    makes no single test or there are too many combinations; True or False
    when the whole test is decided."""
    tests = loop_tests(loop)
    envs = _envs(candidates)
    if len(tests) != 1 or envs is None:
        return None
    variable, start, tree = tests[0]
    if variable is not None:
        for env in envs:
            source = _resolve_move_source(start, index, env) if start else None
            _apply_move_target(variable, source, index, env)
    return _fold(tree, index, envs)


def _envs(candidates: dict[str, list[_Value]]) -> list[_Env] | None:
    """Every combination of *candidates*, or None when one has no value or
    there are more than `_MAX_COMBINATIONS`."""
    names = sorted(candidates)
    pools = [sorted(set(candidates[name]), key=str) for name in names]
    if any(not pool for pool in pools):
        return None
    total = 1
    for pool in pools:
        total *= len(pool)
    if total > _MAX_COMBINATIONS:
        return None
    return [
        dict(zip(names, values, strict=True)) for values in itertools.product(*pools)
    ]


def _fold(tree: Any, index: ProgramLayoutIndex, envs: list[_Env]) -> Any:
    verdicts = {_decide(tree, index, env) for env in envs}
    if len(verdicts) == 1 and None not in verdicts:
        return verdicts.pop()
    if not isinstance(tree, LogicalExpression) or tree.left_condition is None:
        return tree
    operator = (tree.operator or "").upper()
    left = _fold(tree.left_condition, index, envs)
    if operator == "NOT":
        if isinstance(left, bool):
            return not left
        return tree if left is tree.left_condition else _logical(tree, left, None)
    if operator not in ("AND", "OR") or tree.right_condition is None:
        return tree
    right = _fold(tree.right_condition, index, envs)
    absorbing = operator == "OR"
    if left is absorbing or right is absorbing:
        return absorbing
    if left is (not absorbing):
        return right
    if right is (not absorbing):
        return left
    if left is tree.left_condition and right is tree.right_condition:
        return tree
    return _logical(tree, left, right)


def _logical(like: LogicalExpression, left: Any, right: Any) -> LogicalExpression:
    node = LogicalExpression(like.operator, like.location)
    node.set_left_condition(left)
    if right is not None:
        node.set_right_condition(right)
    return node


def _first_test_with(
    loop: PerformStatement, index: ProgramLayoutIndex, env: _Env
) -> bool | None:
    if loop.perform_type == "TIMES":
        count = _condition_operand(_times_text(loop), index, env)
        if count is None or count[0] != "num" or not isinstance(count[1], Decimal):
            return None
        return count[1] > 0
    tests = loop_tests(loop)
    if not tests:
        return None
    for variable, start, tree in tests:
        if variable is not None:
            source = _resolve_move_source(start, index, env) if start else None
            _apply_move_target(variable, source, index, env)
        verdict = _decide(tree, index, env)
        if verdict is None:
            return None
        if verdict:
            return False
    return True


def _times_text(loop: PerformStatement) -> str:
    return "" if loop.times_count is None else str(loop.times_count)


def times_operand(loop: PerformStatement) -> str | None:
    """The count of a ``PERFORM n TIMES`` as written, else None."""
    return _times_text(loop) if loop.perform_type == "TIMES" else None


def initial_value(name: str, index: ProgramLayoutIndex) -> _Value | None:
    """The VALUE clause of the field *name* as the env holds it: a number
    for a numeric field, unpadded text for an alphanumeric one; None when
    there is none, or it is neither a plain literal nor ZERO / SPACE."""
    resolved = _safe_resolve(index, name)
    if resolved is None:
        return None
    spec: FieldSpec = resolved.spec
    raw = spec.value_clause
    if raw is None:
        return None
    known = _condition_operand(raw, index, {})
    if known is None:
        return None
    kind, value = known
    if spec.category is FieldCategory.NUMERIC:
        return value if kind == "num" and isinstance(value, Decimal) else None
    if spec.category not in _TEXT_CATEGORIES:
        return None
    if kind == "text":
        return str(value)
    if raw.strip().upper() in ZERO_WORDS and spec.size > 0:
        return "0" * spec.size
    return None


def written_value(
    statement: Any, qualified: str, index: ProgramLayoutIndex
) -> _Value | None:
    """The value the fixed write *statement* leaves in the field
    *qualified*, or None when it is not one this module can tell."""
    env: _Env = {}
    if isinstance(statement, MoveStatement):
        _fold_move(statement, index, env)
    elif isinstance(statement, SetStatement):
        _apply_set(statement, index, env)
    elif isinstance(statement, InitializeStatement):
        _apply_initialize(statement, index, env)
    if qualified in env:
        return env[qualified]
    return _group_write(statement, qualified, index)


def _group_write(
    statement: Any, qualified: str, index: ProgramLayoutIndex
) -> _Value | None:
    """What a ``MOVE SPACES`` or a plain ``INITIALIZE`` of a group above the
    field *qualified* leaves in it: spaces in a text field, and zero in a
    numeric one after the INITIALIZE. None for anything else, a FILLER or
    a REDEFINES item."""
    resolved = _safe_resolve(index, qualified)
    if resolved is None or resolved.spec.is_filler or resolved.spec.redefines:
        return None
    numeric: _Value | None = None
    if isinstance(statement, MoveStatement):
        source = str(statement.source or "").strip().upper()
        if statement.is_corresponding or source not in SPACE_WORDS:
            return None
    elif isinstance(statement, InitializeStatement) and not (
        statement.replacing_clauses
        or statement.to_value_category
        or statement.to_default
    ):
        numeric = Decimal(0)
    else:
        return None
    path = resolved.spec.path
    if not any(_above(str(target), path) for target in statement.targets):
        return None
    if resolved.spec.category is FieldCategory.NUMERIC:
        return numeric
    return "" if resolved.spec.category in _TEXT_CATEGORIES else None


def _above(name: str, path: tuple[str, ...]) -> bool:
    """Whether the item *name* (``G`` or ``G OF H``) is a group above the
    field whose data-name *path* (level 01 first) is given."""
    parts = [part.upper() for part in _QUALIFIER.split(name.strip()) if part]
    groups = [segment.upper() for segment in path[:-1]]
    if not parts or parts[0] not in groups:
        return False
    outer = groups[: groups.index(parts[0])]
    return all(qualifier in outer for qualifier in parts[1:])


def _apply_set(statement: SetStatement, index: ProgramLayoutIndex, env: _Env) -> None:
    groups = [
        (statement.targets, statement.set_type),
        *((g.get("targets") or [], g.get("set_type")) for g in statement.groups),
    ]
    for targets, set_type in groups:
        for target in targets:
            name = str(target)
            if str(set_type or "").upper() == "TRUE" and _set_true(name, index, env):
                continue
            _poison_names([name], index, env)


def _set_true(name: str, index: ProgramLayoutIndex, env: _Env) -> bool:
    """``SET name TO TRUE`` of a level-88 *name*: its field gets the 88's
    first VALUE. False when that is not a plain literal of the field's
    class."""
    raw_values = index.condition_raw_values(name)
    resolved = _safe_resolve(index, name)
    if not raw_values or resolved is None:
        return False
    spec = resolved.spec
    numeric = spec.category is FieldCategory.NUMERIC
    if not numeric and spec.category not in _TEXT_CATEGORIES:
        return False
    if len(raw_values) > 1 and raw_values[1].upper().startswith("THROUGH:"):
        return False
    known = _condition_value(raw_values[0], "num" if numeric else "text")
    if known is None:
        return False
    env[spec.qualified_name] = known[1]
    return True


def _apply_initialize(
    statement: InitializeStatement, index: ProgramLayoutIndex, env: _Env
) -> None:
    """A plain ``INITIALIZE`` of an elementary field: zero or spaces. Any
    other form is not told."""
    if (
        statement.replacing_clauses
        or statement.to_value_category
        or statement.to_default
    ):
        return
    for target in statement.targets:
        resolved = _safe_resolve(index, str(target))
        if resolved is None:
            continue
        if resolved.spec.category is FieldCategory.NUMERIC:
            env[resolved.spec.qualified_name] = Decimal(0)
        elif resolved.spec.category in _TEXT_CATEGORIES:
            env[resolved.spec.qualified_name] = ""
