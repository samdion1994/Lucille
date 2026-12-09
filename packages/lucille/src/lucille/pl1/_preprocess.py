"""A small PL/I preprocessor: ``%IF`` branches and ``%name`` substitution.

The parser skips ``%`` statements without evaluating them, so a CALL or
``%INCLUDE`` inside ``%IF DEBUG = 'YES' %THEN %DO; ... %END;`` was stored
with ``%DEBUG = 'NO'``, and ``%DCL TGT CHAR; %TGT = 'REALTGT'; CALL TGT;``
called TGT. :func:`apply_preprocessor` reads the simple, common forms:

- ``%DCL name [CHAR|CHARACTER|FIXED];`` and ``%name = 'text' | number;``
- ``%IF name = | ^= | ¬= | <> value %THEN %DO; ... [%END; %ELSE %DO; ... ]
  %END;`` and the one-statement ``%IF ... %THEN stmt;`` / ``%ELSE stmt;``

A statement in a branch not taken is blanked (line numbers do not move);
a declared and assigned name is replaced by its value in the program text
taken. A condition it cannot read keeps both branches, as before.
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
    """The statement without comments and its ``;``, stripped."""
    return re.sub(r"/\*.*?\*/", " ", statement, flags=re.DOTALL).strip().rstrip(";")


class _Frame:
    def __init__(self, taken: bool | None, outer: bool) -> None:
        self.taken = taken  # None: the condition could not be read
        self.outer = outer
        self.in_else = False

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
        self.substitutions: list[tuple[int, int]] = []

    @property
    def active(self) -> bool:
        return all(frame.active for frame in self.frames)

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
            elif self.values:
                self.substitutions.append((start, end))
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
        elif _END.match(clean):
            if self.frames:
                done = self.frames.pop()
                self.pending_else = done if not done.in_else else None
        else:
            self.declaration(clean, start, end)

    def branch(
        self, frame: _Frame, rest: str, start: int, end: int, reopen: bool = False
    ) -> None:
        if _DO.match(rest):
            self.frames.append(frame)
            self.pending_else = None
            return
        # one statement: kept (its %IF/%ELSE prefix left) or blanked
        if not frame.active:
            self.blank(start, end)
        self.pending_else = None if reopen else frame

    def declaration(self, clean: str, start: int, end: int) -> None:
        if not self.active:
            self.blank(start, end)
            return
        dcl, assign = _DCL.match(clean), _ASSIGN.match(clean)
        if dcl is not None:
            for name in dcl.group(1).split(","):
                self.declared.add(name.strip().upper())
        elif assign is not None and assign.group(1).upper() in self.declared:
            self.values[assign.group(1).upper()] = _value(assign.group(2))
        self.pending_else = None

    def substituted(self) -> str:
        text = "".join(self.out)
        if not self.values or not self.substitutions:
            return text
        parts: list[str] = []
        last = 0
        for start, end in self.substitutions:
            parts.append(text[last:start])
            parts.append(self.replace_words(text[start:end]))
            last = end
        parts.append(text[last:])
        return "".join(parts)

    def replace_words(self, statement: str) -> str:
        pieces = re.split(r"('(?:[^']|'')*'|/\*.*?\*/)", statement, flags=re.DOTALL)
        for index in range(0, len(pieces), 2):
            pieces[index] = _WORD.sub(
                lambda m: self.values.get(m.group(0).upper(), m.group(0)),
                pieces[index],
            )
        return "".join(pieces)


def apply_preprocessor(text: str) -> str:
    """*text* with the ``%IF`` branches not taken blanked and the assigned
    preprocessor names replaced (module doc). Text with no ``%`` comes back
    unchanged."""
    if "%" not in text:
        return text
    return _Preprocessor(text).run()
