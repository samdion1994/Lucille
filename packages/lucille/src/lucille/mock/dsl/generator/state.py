"""What a batch program computes for itself, as `*> STUB EXPECT` lines.

A generated case checks what the program hands its boundaries (records
written, call arguments). A program's own results (a count it ADDs, a total
it COMPUTEs, an error flag it MOVEs a literal to, its RETURN-CODE) are often
the point of the test, and without a stub line `run --record-expectations`
never records them: a case taking the error path passed under the name
"happy path" (bug hunt 2026-12-09b, DL/I GNP loop)."""

from __future__ import annotations

import re
from typing import Any

from lucille.mock.analysis.loops import walk_statements
from lucille.mock.analysis.mock_surface import _all_paragraphs
from lucille.mock.dsl.generator._context import ProgramContext

#: At most this many results get a stub line (a NIST main line sets dozens).
MAX_RESULTS = 12
_LITERAL = re.compile(
    r"""^(?:"[^"]*"|'[^']*'|[+-]?\d+(?:\.\d+)?|ZEROS?|ZEROES|SPACES?)$""", re.I
)
_NAME = re.compile(r"^[A-Z0-9][A-Z0-9-]*$", re.I)


def _working_storage(program: Any) -> set[str]:
    """Names of WORKING-STORAGE elementary items."""
    data = program.get_division("DATA") if program is not None else None
    section = data.get_section_by_name("WORKING-STORAGE") if data else None
    names: set[str] = set()

    def walk(items: list[Any]) -> None:
        for item in items:
            if getattr(item, "occurs_clause", None) is not None:
                continue  # a table element needs a subscript a stub cannot guess
            children = [c for c in getattr(item, "children", []) if hasattr(c, "level")]
            name = str(getattr(item, "name", "") or "").upper()
            if children:
                walk(children)
            elif name and name != "FILLER" and getattr(item, "level", 0) != 88:
                names.add(name)

    walk(list(getattr(section, "data_items", []) or []))
    return names


_QUALIFIED = re.compile(r"\s(?:OF|IN)\s", re.IGNORECASE)


def _written(statement: Any) -> list[str]:
    """The items *statement* stores a result in: an arithmetic target or
    GIVING, a COMPUTE target, a MOVE of a literal (a flag, a code)."""
    kind = type(statement).__name__
    if kind in ("AddStatement", "SubtractStatement", "MultiplyStatement",
                "DivideStatement"):  # fmt: skip
        # every receiver: the GIVING ones when there are any, else each
        # TO/FROM/BY/INTO target (`ADD 1 TO WS-A WS-B` stores in both)
        givings = list(getattr(statement, "givings", None) or [])
        if not givings and getattr(statement, "giving", None):
            givings = [statement.giving]
        targets = list(getattr(statement, "targets", None) or [])
        if not targets and getattr(statement, "target", None):
            targets = [statement.target]
        return [str(n) for n in (givings or targets) if n]
    if kind == "ComputeStatement":
        return [str(t) for t in getattr(statement, "targets", []) or []]
    if kind == "MoveStatement":
        source = str(getattr(statement, "source", "") or "").strip()
        if _LITERAL.match(source):
            return [str(t) for t in getattr(statement, "targets", []) or []]
    return []


def state_stub_lines(context: ProgramContext | None, rendered: set[str]) -> list[str]:
    """`*> STUB EXPECT <item> -- ...` for each WORKING-STORAGE item the
    PROCEDURE DIVISION stores a result in (in source order, at most
    :data:`MAX_RESULTS`), and for RETURN-CODE when the program sets it;
    none already *rendered*."""
    program = context.program if context is not None else None
    procedure = program.get_division("PROCEDURE") if program is not None else None
    if procedure is None:
        return []
    storage = _working_storage(program) | {"RETURN-CODE"}
    seen: list[str] = []
    for paragraph in _all_paragraphs(procedure):
        for statement in walk_statements(list(paragraph.statements)):
            for raw in _written(statement):
                name = raw.split()[0].upper()
                if "(" in raw:
                    continue  # subscripted or reference-modified
                if _QUALIFIED.search(raw):
                    # `CNT OF A`: an unqualified EXPECT would name no one
                    # declaration (the recorded DISPLAY would not compile)
                    continue
                if _NAME.match(name) and name in storage and name not in seen:
                    seen.append(name)
    lines: list[str] = []
    for name in seen[:MAX_RESULTS]:
        if any(
            f"EXPECT {name} " in line or line.endswith(f"EXPECT {name}")
            for line in rendered
        ):
            continue
        lines.append(f"*> STUB EXPECT {name} -- a result the program computes itself")
    return lines
