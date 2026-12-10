"""A small PL/I preprocessor: ``%IF`` branches and ``%name`` substitution.

The parser skips ``%`` statements without evaluating them, so a CALL or
``%INCLUDE`` inside ``%IF DEBUG = 'YES' %THEN %DO; ... %END;`` was stored
with ``%DEBUG = 'NO'``, and ``%DCL TGT CHAR; %TGT = 'REALTGT'; CALL TGT;``
called TGT. :func:`apply_preprocessor` reads the simple, common forms:

- ``%DCL name [CHAR|CHARACTER|FIXED];`` and ``%name = 'text' | number;``
- ``%IF name = | ^= | ¬= | <> value %THEN %DO; ... [%END; %ELSE %DO; ... ]
  %END;`` and the one-statement ``%IF ... %THEN stmt;`` / ``%ELSE stmt;``

A statement in a branch not taken is blanked (line numbers do not move);
a declared and assigned name is replaced by the value it holds at that
statement in the program text taken (string literals, either quote, kept).
A condition it cannot read keeps both branches, as before; a name assigned
inside such a branch is unknown from then on. A one-statement ``%THEN``
or ``%ELSE`` body taken loses its ``%IF ... %THEN`` prefix, so the parser
reads the statement; a standalone ``%DO; ... %END;`` group nests.
"""

from __future__ import annotations

import re

_NAME = r"[A-Z@#$_][A-Z0-9@#$_]*"
_DCL = re.compile(rf"^%\s*(?:DCL|DECLARE)\s+({_NAME}(?:\s*,\s*{_NAME})*)\b", re.I)
_ASSIGN = re.compile(rf"^%\s*({_NAME})\s*=\s*('(?:[^']|'')*'|[+-]?\d+)\s*$", re.I)
_IF = re.compile(r"^%\s*IF\b(.*?)%\s*THEN\b(.*)$", re.IGNORECASE | re.DOTALL)
_ELSE = re.compile(r"^%\s*ELSE\b(.*)$", re.IGNORECASE | re.DOTALL)
_DO = re.compile(r"^\s*%\s*DO\s*$", re.IGNORECASE)
_END = re.compile(r"^%\s*END\b", re.IGNORECASE)
_CONDITION = re.compile(
    rf"^\s*({_NAME})\s*(=|\^=|¬=|<>)\s*('(?:[^']|'')*'|[+-]?\d+)\s*$", re.I
)
_WORD = re.compile(_NAME, re.IGNORECASE)


def _statements(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each statement, ``;`` included; strings and
    comments may hold a ``;``."""
    spans, start, index, length = [], 0, 0, len(text)
    while index < length:
        char = text[index]
        if char == "'":
            close = text.find("'", index + 1)
            index = length if close < 0 else close + 1
            continue
        if text.startswith("/*", index):
            close = text.find("*/", index + 2)
            index = length if close < 0 else close + 2
            continue
        if char == ";":
            spans.append((start, index + 1))
            start = index + 1
        index += 1
    if start < length:
        spans.append((start, length))
    return spans


def _value(literal: str) -> str:
    if literal.startswith("'"):
        return literal[1:-1].replace("''", "'")
    return literal


def _clean(statement: str) -> str:
    """The statement without comments and its ``;``, stripped. One forward
    pass: an unclosed ``/*`` runs to the end (no rescan from each opener)."""
    parts: list[str] = []
    index = 0
    while True:
        opener = statement.find("/*", index)
        if opener < 0:
            parts.append(statement[index:])
            break
        parts.append(statement[index:opener] + " ")
        close = statement.find("*/", opener + 2)
        if close < 0:
            break
        index = close + 2
    return "".join(parts).strip().rstrip(";")


_PREFIX = re.compile(r"%\s*(?:THEN|ELSE)\b", re.IGNORECASE)
_QUOTED = re.compile(r"('(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|/\*.*?\*/)", re.DOTALL)


class _Frame:
    def __init__(self, taken: bool | None, outer: bool, group: bool = False) -> None:
        self.taken = taken  # None: the condition could not be read
        self.outer = outer
        self.in_else = False
        self.group = group  # a standalone %DO; group, no %IF of its own

    @property
    def active(self) -> bool:
        if not self.outer:
            return False
        if self.taken is None:
            return True
        return self.taken != self.in_else


class _Preprocessor:
    def __init__(self, text: str) -> None:
        self.text = text
        self.out = list(text)
        self.declared: set[str] = set()
        self.values: dict[str, str] = {}
        self.frames: list[_Frame] = []
        self.pending_else: _Frame | None = None
        #: (start, end, the values in force there) of each statement taken
        self.substitutions: list[tuple[int, int, dict[str, str]]] = []

    @property
    def active(self) -> bool:
        return all(frame.active for frame in self.frames)

    @property
    def certain(self) -> bool:
        """No open branch rests on a condition that could not be read."""
        return all(frame.taken is not None for frame in self.frames)

    def substitute(self, start: int, end: int) -> None:
        if self.values:
            self.substitutions.append((start, end, dict(self.values)))

    def blank(self, start: int, end: int) -> None:
        for index in range(start, end):
            if self.out[index] != "\n":
                self.out[index] = " "

    def condition(self, text: str) -> bool | None:
        match = _CONDITION.match(text)
        if match is None or match.group(1).upper() not in self.values:
            return None
        equal = self.values[match.group(1).upper()] == _value(match.group(3))
        return equal if match.group(2) == "=" else not equal

    def run(self) -> str:
        for start, end in _statements(self.text):
            self.statement(start, end)
        return self.substituted()

    def statement(self, start: int, end: int) -> None:
        clean = _clean(self.text[start:end])
        if not clean.startswith("%"):
            if not self.active:
                self.blank(start, end)
            else:
                self.substitute(start, end)
            self.pending_else = None
            return
        self.directive(clean, start, end)

    def directive(self, clean: str, start: int, end: int) -> None:
        if_match, else_match = _IF.match(clean), _ELSE.match(clean)
        if if_match is not None:
            frame = _Frame(self.condition(if_match.group(1)), self.active)
            self.branch(frame, if_match.group(2), start, end)
        elif else_match is not None and self.pending_else is not None:
            frame = self.pending_else
            frame.in_else = True
            self.branch(frame, else_match.group(1), start, end, reopen=True)
        elif _DO.match(clean):
            self.frames.append(_Frame(True, self.active, group=True))
            self.pending_else = None
        elif _END.match(clean):
            if self.frames:
                done = self.frames.pop()
                self.pending_else = None if done.in_else or done.group else done
        else:
            self.declaration(clean, start, end)

    def branch(
        self, frame: _Frame, rest: str, start: int, end: int, reopen: bool = False
    ) -> None:
        if _DO.match(rest):
            self.frames.append(frame)
            self.pending_else = None
            return
        # one statement: taken (read as if coded alone) or blanked
        body = rest.strip()
        if not frame.active:
            self.blank(start, end)
        elif frame.taken is not None or body.startswith("%"):
            # a program statement under a condition it could not read keeps
            # its prefix, so the parser sees both alternatives (a runtime
            # ELSE in either one still attaches to its IF); an assignment
            # there makes the name unknown
            self.frames.append(frame)  # the body runs under this condition
            self.one_statement(body, start, end)
            self.frames.pop()
        self.pending_else = None if reopen else frame

    def one_statement(self, body: str, start: int, end: int) -> None:
        """The body of a one-statement ``%THEN`` / ``%ELSE`` taken: a
        directive is processed; a program statement keeps its text with the
        ``%IF ... %THEN`` prefix blanked, its names substituted."""
        if body.startswith("%"):
            self.declaration(body, start, end)
            return
        prefix = _PREFIX.search(self.text, start, end)
        if prefix is None:
            return
        self.blank(start, prefix.end())
        self.substitute(prefix.end(), end)

    def declaration(self, clean: str, start: int, end: int) -> None:
        if not self.active:
            self.blank(start, end)
            return
        dcl, assign = _DCL.match(clean), _ASSIGN.match(clean)
        if dcl is not None:
            for name in dcl.group(1).split(","):
                self.declared.add(name.strip().upper())
        elif assign is not None and assign.group(1).upper() in self.declared:
            name = assign.group(1).upper()
            if self.certain:
                self.values[name] = _value(assign.group(2))
            else:
                # assigned in a branch that may not run: unknown from here
                self.values.pop(name, None)
        self.pending_else = None

    def substituted(self) -> str:
        text = "".join(self.out)
        if not self.values or not self.substitutions:
            return text
        parts: list[str] = []
        last = 0
        for start, end, values in self.substitutions:
            parts.append(text[last:start])
            parts.append(_replace_words(text[start:end], values))
            last = end
        parts.append(text[last:])
        return "".join(parts)


def _replace_words(statement: str, values: dict[str, str]) -> str:
    """*statement* with each name in *values* replaced, outside string
    literals (either quote) and comments."""
    pieces = _QUOTED.split(statement)
    for index in range(0, len(pieces), 2):
        pieces[index] = _WORD.sub(
            lambda m: values.get(m.group(0).upper(), m.group(0)), pieces[index]
        )
    return "".join(pieces)


def apply_preprocessor(text: str) -> str:
    """*text* with the ``%IF`` branches not taken blanked and the assigned
    preprocessor names replaced (module doc). Text with no ``%`` comes back
    unchanged."""
    if "%" not in text:
        return text
    return _Preprocessor(text).run()
