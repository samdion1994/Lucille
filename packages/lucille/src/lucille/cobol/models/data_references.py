"""Records for data-name references discovered while parsing a program unit."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .._literals import QUOTED_LITERAL_RE
from .ast_base import ASTNode
from .statements.base import NESTED_BODY_ATTRS, CobolStatement

if TYPE_CHECKING:
    from .program import CobolProgram

logger = logging.getLogger(__name__)

_NAME = r"[A-Za-z0-9][A-Za-z0-9-]*"
_WORD_RE = re.compile(rf"(?<![A-Za-z0-9-]){_NAME}(?![A-Za-z0-9-])")
_QUALIFIERS_RE = re.compile(rf"(?:\s+(?:OF|IN)\s+{_NAME})*", re.IGNORECASE)
_QUALIFIER_BEFORE_RE = re.compile(r"(?<![A-Za-z0-9-])(?:OF|IN)\s+$", re.IGNORECASE)
_UNSUBSCRIPTED_CONTEXT_RE = re.compile(
    r"(?:LENGTH|ADDRESS)\s+OF\s*$|FUNCTION\s+LENGTH\s*\(\s*$", re.IGNORECASE
)


@dataclass(frozen=True, slots=True, eq=False)
class DataReference:
    """A reference to a data item and its owning statement."""

    name: str
    statement: CobolStatement
    direct_subscript: str | None = None
    subscript: str | None = None
    reference_modification: str | None = None
    has_parenthesized_suffix: bool = False
    is_qualifier: bool = False
    is_unsubscripted_context: bool = False


def _walk_statement_value(
    value: Any, depth: int, error_logger: logging.Logger
) -> Iterator[str]:
    if depth > 6:
        return
    if isinstance(value, str):
        yield QUOTED_LITERAL_RE.sub('""', value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_statement_value(item, depth + 1, error_logger)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_statement_value(item, depth + 1, error_logger)
    elif isinstance(value, CobolStatement):
        return
    elif isinstance(value, ASTNode):
        for name, item in vars(value).items():
            if name in ("parent", "children", "location", "_metadata"):
                continue
            if (
                name in NESTED_BODY_ATTRS
                or name == "statements"
                or name.startswith("_")
            ):
                continue
            yield from _walk_statement_value(item, depth + 1, error_logger)
    elif hasattr(value, "to_dict"):
        try:
            serialized = value.to_dict()
        except Exception:
            error_logger.debug(
                "cannot serialize %s", type(value).__name__, exc_info=True
            )
            return
        yield from _walk_statement_value(serialized, depth + 1, error_logger)


def statement_strings(
    statement: CobolStatement, *, error_logger: logging.Logger = logger
) -> Iterator[str]:
    """Yield a statement's own operand text with literals blanked out."""
    for name, value in vars(statement).items():
        if name in ("parent", "children", "location", "_metadata") or name.startswith(
            "_"
        ):
            continue
        if name in NESTED_BODY_ATTRS:
            if name in ("when_clauses", "default_when"):
                yield from _walk_statement_value(value, 0, error_logger)
            continue
        yield from _walk_statement_value(value, 0, error_logger)


def _parenthesized_groups(after: str) -> list[str]:
    groups: list[str] = []
    position = 0
    while True:
        remaining = after[position:]
        stripped = remaining.lstrip()
        if not stripped.startswith("("):
            return groups
        start = position + len(remaining) - len(stripped)
        depth = 0
        for index in range(start, len(after)):
            if after[index] == "(":
                depth += 1
            elif after[index] == ")":
                depth -= 1
                if depth == 0:
                    groups.append(after[start + 1 : index])
                    position = index + 1
                    break
        else:
            return groups


def _subscript_and_refmod(after: str) -> tuple[str | None, str | None]:
    groups = _parenthesized_groups(after)
    subscript = next((group for group in groups if ":" not in group), None)
    refmod = next((group for group in groups if ":" in group), None)
    if groups and groups[0] is not subscript and subscript is not None:
        subscript = None
    if subscript is not None and groups and groups[0] != subscript:
        subscript = None
    return subscript, refmod


def _has_occurs(item: Any) -> bool:
    node = item
    while node is not None:
        if getattr(node, "occurs_clause", None) is not None:
            return True
        node = getattr(node, "parent", None)
    return False


class DataReferenceIndexBuilder:
    """Build a unit-scoped reference index as statements are parsed."""

    def __init__(self, program: CobolProgram) -> None:
        self.program = program
        units = [program]
        parent = program.enclosing_program
        while parent is not None:
            units.append(parent)
            parent = parent.enclosing_program

        data_items = [item for unit in units for item in unit.get_data_items()]
        self.data_names = {str(item.name).upper() for item in data_items}
        self.table_names = {
            str(item.name).upper() for item in data_items if _has_occurs(item)
        }
        self.references: list[DataReference] = []

    def record_statement(self, statement: CobolStatement) -> None:
        """Record this statement's own references, excluding nested statements."""
        for text in statement_strings(statement):
            self._record_text(statement, text)

    def _record_text(self, statement: CobolStatement, text: str) -> None:
        for match in _WORD_RE.finditer(text):
            name = match.group().upper()
            if name not in self.data_names:
                continue
            rest = text[match.end() :]
            direct_subscript, _ = _subscript_and_refmod(rest)
            qualifiers = _QUALIFIERS_RE.match(rest)
            after = rest[qualifiers.end() :] if qualifiers is not None else rest
            has_suffix = after.lstrip().startswith("(")
            if not has_suffix and name not in self.table_names:
                continue
            subscript, refmod = _subscript_and_refmod(after)
            self.references.append(
                DataReference(
                    name=name,
                    statement=statement,
                    direct_subscript=direct_subscript,
                    subscript=subscript,
                    reference_modification=refmod,
                    has_parenthesized_suffix=has_suffix,
                    is_qualifier=bool(
                        _QUALIFIER_BEFORE_RE.search(text[: match.start()])
                    ),
                    is_unsubscripted_context=bool(
                        _UNSUBSCRIPTED_CONTEXT_RE.search(text[: match.start()])
                    ),
                )
            )


def collect_data_references(program: CobolProgram) -> list[DataReference]:
    """Collect subscript-relevant data-name occurrences for one program unit."""
    from .walk import own_statements

    builder = DataReferenceIndexBuilder(program)
    for statement in own_statements(program):
        builder.record_statement(statement)
    return builder.references


__all__ = [
    "DataReference",
    "DataReferenceIndexBuilder",
    "collect_data_references",
    "statement_strings",
]
