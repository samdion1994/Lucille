"""A small PL/I preprocessor: ``%IF`` branches and ``%name`` substitution.

The parser skips ``%`` statements without evaluating them, so a CALL or
``%INCLUDE`` inside ``%IF DEBUG = 'YES' %THEN %DO; ... %END;`` was stored
with ``%DEBUG = 'NO'``, and ``%DCL TGT CHAR; %TGT = 'REALTGT'; CALL TGT;``
called TGT. :func:`apply_preprocessor` reads the simple, common forms:

- ``%DCL name [CHAR|CHARACTER|FIXED];`` (including factored ``%DCL (A, B) ...;``)
  and ``%name = 'text' | number;``
- ``%IF name = | ^= | ¬= | <> value %THEN %DO; ... [%END; %ELSE %DO; ... ]
  %END;`` and the one-statement ``%IF ... %THEN stmt;`` / ``%ELSE stmt;``
  (including chained ``%ELSE %IF ...`` and nested ``%IF ... %THEN %IF ...``)
- ``%DEACTIVATE name;`` stops replacing *name* until ``%ACTIVATE name;``
- a preprocessor procedure (``%NAME: PROC ...; ... %END;``) is blanked: its
  statements run at compile time and are no program text

A statement in a branch not taken is blanked (line numbers do not move);
a declared and assigned name is replaced by the value it holds at that
statement in the program text taken (string literals, either quote, kept).
A condition it cannot read keeps both branches, as before; a name assigned
inside such a branch is unknown from then on. A one-statement ``%THEN``
or ``%ELSE`` body taken loses its ``%IF ... %THEN`` prefix, so the parser
reads the statement; standalone ``%DO``, ``%SELECT`` and ``%NAME: PROC``
groups nest cleanly with ``%END``.
"""

from __future__ import annotations

import re
from decimal import Decimal

_NAME = r"[A-Z@#$_][A-Z0-9@#$_]*"
_NAME_LIST = rf"{_NAME}(?:\s*,\s*{_NAME})*"
_LITERAL = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|[+-]?\d+"
_REPLACE_LITERAL = rf"{_LITERAL}|[+-]?\d+\.\d+"
_LITERAL_FULL = re.compile(rf"^(?:{_REPLACE_LITERAL})$")
_NUMERIC_VALUE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_NOSCAN_ATTR = re.compile(r"\bNOSCAN\b", re.IGNORECASE)
_SCAN_ATTR = re.compile(r"\b(?:SCAN|RESCAN|NORESCAN)\b", re.IGNORECASE)
_DCL_HEAD = re.compile(
    r"^%\s*(?:DCL|DECLARE)(?:\s+(?!\s*=)|(?=\())",
    re.IGNORECASE,
)
_ASSIGN = re.compile(rf"^%\s*({_NAME})\s*=\s*({_LITERAL})\s*$", re.I)
_REPLACE = re.compile(
    rf"^%\s*REPLACE\s+({_NAME})\s+BY\s+({_REPLACE_LITERAL})\s*$",
    re.IGNORECASE,
)
_SELECT_HEAD = re.compile(
    rf"^%\s*(?:{_NAME}\s*:\s*)*SELECT\b(?!\s*=)\s*(?:\((.*)\))?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_GROUP_OPEN = re.compile(
    rf"^%\s*(?:(?:{_NAME}\s*:\s*)*(?:DO|PROC|PROCEDURE|SELECT)|DO|SELECT)\b(?!\s*=)",
    re.IGNORECASE,
)
_END = re.compile(rf"^%\s*END\b(?!\s*=)(?:\s+({_NAME}))?", re.IGNORECASE)
#: ``%NAME: PROC`` / ``%PROC``: a preprocessor procedure, whose body is
#: preprocessor code, not program text.
_PROC_OPEN = re.compile(
    rf"^%\s*(?:({_NAME})\s*:\s*)+(?:PROC|PROCEDURE)\b(?!\s*(?:\([^)]*\))?\s*=)"
    r"|^%\s*(?:PROC|PROCEDURE)\b(?!\s*(?:\([^)]*\))?\s*=)",
    re.IGNORECASE,
)
#: A group opening or closing inside a preprocessor procedure (the ``%`` is
#: optional there).
_BODY_OPEN = re.compile(
    rf"^%?\s*(?:{_NAME}\s*:\s*)*(?:DO|SELECT|BEGIN)\b(?!\s*=)"
    rf"|\b(?:THEN|ELSE|OTHERWISE|OTHER)\s+%?\s*(?P<inner>(?:{_NAME}\s*:\s*)*)(?:DO|SELECT|BEGIN)\b(?!\s*=)",
    re.IGNORECASE,
)
_WHEN_OPEN = re.compile(r"\bWHEN\s*\(", re.IGNORECASE)
_AFTER_WHEN_GROUP = re.compile(
    rf"\s*%?\s*(?P<inner>(?:{_NAME}\s*:\s*)*)(?:DO|SELECT|BEGIN)\b(?!\s*=)",
    re.IGNORECASE,
)
#: ``NAME: PROC`` inside a preprocessor procedure (the ``%`` optional): a
#: nested procedure, closed by its own ``END``.
_BODY_PROC = re.compile(
    rf"^%?\s*(?:({_NAME})\s*:\s*)+(?:PROC|PROCEDURE)\b(?!\s*(?:\([^)]*\))?\s*=)",
    re.IGNORECASE,
)
#: The labels in front of a statement (``A: B: DO;``).
_LEADING_LABELS = re.compile(rf"^%?\s*((?:{_NAME}\s*:\s*)+)", re.IGNORECASE)
_BODY_END = re.compile(rf"^%?\s*END\b(?!\s*=)\s*({_NAME})?", re.IGNORECASE)
#: ``%DEACTIVATE A, B;`` / ``%ACTIVATE A NORESCAN, B RESCAN;`` (``DEACT`` / ``ACT``).
_ACTIVATION = re.compile(
    r"^%\s*(DEACTIVATE|DEACT|ACTIVATE|ACT)\b(?!\s*=)\s+(.+)$", re.IGNORECASE
)
_ACTIVATION_ITEM = re.compile(
    rf"^({_NAME})(?:\s+(?:RESCAN|NORESCAN|SCAN|NOSCAN))?$", re.IGNORECASE
)
_CONDITION = re.compile(rf"^\s*({_NAME})\s*(=|\^=|¬=|~=|<>)\s*({_LITERAL})\s*$", re.I)
_WORD_START = re.compile(_NAME, re.IGNORECASE)
_QUOTED = re.compile(r"('(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|/\*.*?\*/)", re.DOTALL)
_REPLACE_TOKEN = re.compile(
    rf"'(?:[^']|'')*'(?:[A-Z][A-Z0-9]*)?"
    rf'|"(?:[^"]|"")*"(?:[A-Z][A-Z0-9]*)?'
    rf"|/\*.*?\*/"
    rf"|(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[EDQSF][+-]?\d[\d_]*)?(?:B?I|B)?"
    rf"|(?P<word>{_NAME})",
    re.IGNORECASE | re.DOTALL,
)


def _parse_label_prefix(prefix: str) -> frozenset[str]:
    """Split a colon-terminated label prefix (``A: B:``) into upper-cased names."""
    return frozenset(name.strip().upper() for name in prefix.split(":") if name.strip())


def _labels(statement: str) -> frozenset[str]:
    """The labels in front of *statement*, upper-cased."""
    found = _LEADING_LABELS.match(statement)
    if found is None:
        return frozenset()
    return _parse_label_prefix(found.group(1))


def _scan_string(text: str, start: int) -> int:
    """Return index right after the quoted string starting at *start*."""
    quote = text[start]
    index, length = start + 1, len(text)
    while index < length:
        if text[index] == quote:
            if index + 1 < length and text[index + 1] == quote:
                index += 2
                continue
            return index + 1
        index += 1
    return length


def _statements(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each statement, ``;`` included; strings and
    comments may hold a ``;``."""
    spans, start, index, length = [], 0, 0, len(text)
    while index < length:
        char = text[index]
        if char in "'\"":
            index = _scan_string(text, index)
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
    if literal.startswith('"'):
        return literal[1:-1].replace('""', '"')
    return literal


def _values_equal(left: str, right: str) -> bool:
    """Compare preprocessor values, evaluating numeric literals numerically."""
    if left == right:
        return True
    if _NUMERIC_VALUE.match(left) and _NUMERIC_VALUE.match(right):
        return Decimal(left) == Decimal(right)
    return False


def _clean(statement: str) -> str:
    """The statement without comments and its ``;``, stripped. One forward
    pass: string literals are preserved verbatim; an unclosed ``/*`` runs
    to the end."""
    parts: list[str] = []
    index, length = 0, len(statement)
    while index < length:
        char = statement[index]
        if char in "'\"":
            end = _scan_string(statement, index)
            parts.append(statement[index:end])
            index = end
            continue
        if statement.startswith("/*", index):
            parts.append(" ")
            close = statement.find("*/", index + 2)
            if close < 0:
                break
            index = close + 2
            continue
        parts.append(char)
        index += 1
    return "".join(parts).strip().rstrip(";")


def _skip_trivia(text: str, index: int, end: int) -> int:
    """Advance past whitespace and ``/* ... */`` comments within ``text[index:end]``."""
    while index < end:
        if text[index].isspace():
            index += 1
            continue
        if text.startswith("/*", index):
            close = text.find("*/", index + 2, end)
            if close < 0:
                return end
            index = close + 2
            continue
        break
    return index


def _match_percent_kw(text: str, pos: int, end: int, keyword: str) -> int | None:
    """If ``text[pos:end]`` starts with ``% <trivia> <keyword>\\b``, return end offset."""
    if pos >= end or text[pos] != "%":
        return None
    kw_pos = _skip_trivia(text, pos + 1, end)
    kw_end = kw_pos + len(keyword)
    if kw_end > end or text[kw_pos:kw_end].upper() != keyword:
        return None
    if kw_end < end and (text[kw_end].isalnum() or text[kw_end] in "_@#$"):
        return None
    return kw_end


def _body_group_labels(code: str) -> frozenset[str] | None:
    """Return labels for the DO/SELECT/BEGIN group opened by *code*, or None."""
    found = _BODY_OPEN.search(code)
    if found is not None:
        return _labels(code) | _parse_label_prefix(found.group("inner") or "")
    for match in _WHEN_OPEN.finditer(code):
        close = _matching_paren(code, match.end() - 1)
        if close is not None:
            after = _AFTER_WHEN_GROUP.match(code, close + 1)
            if after is not None:
                return _labels(code) | _parse_label_prefix(after.group("inner") or "")
    return None


def _split_if_then(text: str, start: int, end: int) -> tuple[str, int] | None:
    """If ``text[start:end]`` is ``%IF cond %THEN body``, return ``(clean_cond, body_start)``.

    Scans outside string literals and comments so ``%THEN`` inside a comment or
    string literal never terminates the condition prematurely.
    """
    pos = _skip_trivia(text, start, end)
    cond_start = _match_percent_kw(text, pos, end, "IF")
    if cond_start is None:
        return None
    index = cond_start
    while index < end:
        char = text[index]
        if char in "'\"":
            index = min(_scan_string(text, index), end)
            continue
        if text.startswith("/*", index):
            close = text.find("*/", index + 2, end)
            index = end if close < 0 else close + 2
            continue
        if char == "%":
            then_end = _match_percent_kw(text, index, end, "THEN")
            if then_end is not None:
                return _clean(text[cond_start:index]), then_end
        index += 1
    return None


def _split_else(text: str, start: int, end: int) -> int | None:
    """If ``text[start:end]`` starts with ``%ELSE``, return offset right after ``%ELSE``."""
    pos = _skip_trivia(text, start, end)
    return _match_percent_kw(text, pos, end, "ELSE")


def _split_when(text: str, start: int, end: int) -> tuple[str, int] | None:
    """If ``text[start:end]`` is ``%WHEN (...) body``, return ``(clean_inner, body_start)``."""
    pos = _skip_trivia(text, start, end)
    after_kw = _match_percent_kw(text, pos, end, "WHEN")
    if after_kw is None:
        return None
    lp = _skip_trivia(text, after_kw, end)
    if lp >= end or text[lp] != "(":
        return None
    rp = _matching_paren(text[:end], lp)
    if rp is None:
        return None
    return _clean(text[lp + 1 : rp]), rp + 1


def _split_otherwise(text: str, start: int, end: int) -> int | None:
    """If ``text[start:end]`` starts with ``%OTHERWISE``/``%OTHER``, return offset after it."""
    pos = _skip_trivia(text, start, end)
    return _match_percent_kw(text, pos, end, "OTHERWISE") or _match_percent_kw(
        text, pos, end, "OTHER"
    )


def _strip_outer_parens(text: str) -> str:
    """Strip balanced outer parentheses: ``((A = 'X'))`` -> ``A = 'X'``."""
    text = text.strip()
    while (
        len(text) >= 2 and text[0] == "(" and _matching_paren(text, 0) == len(text) - 1
    ):
        text = text[1:-1].strip()
    return text


class _Frame:
    def __init__(
        self,
        taken: bool | None,
        outer: bool,
        group: bool = False,
        labels: frozenset[str] = frozenset(),
        transient: bool = False,
        select_expr: str | None = None,
    ) -> None:
        self.taken = taken  # None: the condition could not be read
        self.outer = outer
        self.in_else = False
        self.group = group  # a standalone %DO/%SELECT/%PROC group, no %IF of its own
        self.labels = labels
        self.transient = transient
        self.select_expr = select_expr  # None unless this frame is a %SELECT group
        self.select_matched: bool | None = False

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
        #: Source replacement text (differs from ``self.values`` for ``%REPLACE``
        #: string constants, which keep their quotes when substituted).
        self.replace_values: dict[str, str] = {}
        self.frames: list[_Frame] = []
        #: Stack of ``(group_depth, frame)`` awaiting an optional ``%ELSE``.
        self.pending_elses: list[tuple[int, _Frame]] = []
        #: (start, end, the values in force there) of each statement taken
        self.substitutions: list[tuple[int, int, dict[str, str]]] = []
        #: values of names ``%DEACTIVATE``d, back on ``%ACTIVATE``
        #: names %DEACTIVATEd: they keep their value (an assignment still
        #: sets it) but are not replaced in the text until %ACTIVATEd
        self.inactive: set[str] = set()
        #: the open groups of the preprocessor procedure being skipped,
        #: outermost (the procedure) first, each by its label (``""`` for a
        #: DO, SELECT or BEGIN); None outside one. ``END LABEL;`` closes
        #: the group so labelled and every group opened inside it.
        #: The groups open in a skipped preprocessor procedure, each by its
        #: labels (none for an unlabelled group).
        self.proc_groups: list[frozenset[str]] | None = None

    @property
    def active(self) -> bool:
        return all(frame.active for frame in self.frames)

    @property
    def certain(self) -> bool:
        """No open branch rests on a condition that could not be read."""
        return all(frame.taken is not None for frame in self.frames)

    def _group_depth(self) -> int:
        return sum(1 for frame in self.frames if not frame.transient)

    def _current_select(self) -> _Frame | None:
        for frame in reversed(self.frames):
            if not frame.transient:
                return frame if frame.select_expr is not None else None
        return None

    def _clear_pending_elses(self, min_depth: int | None = None) -> None:
        cutoff = self._group_depth() if min_depth is None else min_depth
        while self.pending_elses and self.pending_elses[-1][0] >= cutoff:
            self.pending_elses.pop()

    def _pop_pending_else(self) -> _Frame | None:
        depth = self._group_depth()
        if self.pending_elses and self.pending_elses[-1][0] == depth:
            return self.pending_elses.pop()[1]
        return None

    def _pop_end_frame(self, label: str) -> _Frame | None:
        if label:
            for idx in range(len(self.frames) - 1, -1, -1):
                if label in self.frames[idx].labels:
                    done = self.frames[idx]
                    del self.frames[idx:]
                    self._clear_pending_elses(self._group_depth() + 1)
                    return done
        if not self.frames:
            return None
        done = self.frames.pop()
        self._clear_pending_elses(self._group_depth() + 1)
        return done

    def substitute(self, start: int, end: int) -> None:
        active = {
            k: v for k, v in self.replace_values.items() if k not in self.inactive
        }
        if active:
            self.substitutions.append((start, end, active))

    def blank(self, start: int, end: int) -> None:
        for index in range(start, end):
            if self.out[index] != "\n":
                self.out[index] = " "

    def condition(self, text: str) -> bool | None:
        match = _CONDITION.match(_strip_outer_parens(text))
        if match is None or match.group(1).upper() not in self.values:
            return None
        equal = _values_equal(
            self.values[match.group(1).upper()], _value(match.group(3))
        )
        return equal if match.group(2) == "=" else not equal

    def run(self) -> str:
        for start, end in _statements(self.text):
            self.statement(start, end)
        return self.substituted()

    def statement(self, start: int, end: int) -> None:
        clean = _clean(self.text[start:end])
        if self.proc_groups is not None or _PROC_OPEN.match(clean):
            self.procedure_body(clean, start, end)
            return
        if not clean.startswith("%"):
            if not self.active:
                self.blank(start, end)
            else:
                self.substitute(start, end)
            self._clear_pending_elses()
            return
        if _split_else(self.text, start, end) is None:
            self._clear_pending_elses()
        self.directive(clean, start, end)

    def directive(self, clean: str, start: int, end: int) -> None:
        if_parts = _split_if_then(self.text, start, end)
        if if_parts is not None:
            cond_text, body_start = if_parts
            frame = _Frame(self.condition(cond_text), self.active)
            self.branch(frame, start, body_start, end)
            return
        else_body = _split_else(self.text, start, end)
        if else_body is not None:
            pending = self._pop_pending_else()
            if pending is not None:
                pending.in_else = True
                self.branch(pending, start, else_body, end, reopen=True)
                return
        if self._select_arm(start, end):
            return
        select_match = _SELECT_HEAD.match(clean)
        if select_match is not None:
            expr = _clean(select_match.group(1) or "")
            self.frames.append(
                _Frame(
                    True,
                    self.active,
                    group=True,
                    labels=_labels(clean),
                    select_expr=expr,
                )
            )
            if not self.active:
                self.blank(start, end)
            return
        if _GROUP_OPEN.match(clean):
            self.frames.append(
                _Frame(True, self.active, group=True, labels=_labels(clean))
            )
            if not self.active:
                self.blank(start, end)
            return
        end_match = _END.match(clean)
        if end_match is not None:
            if not self.active:
                self.blank(start, end)
            done = self._pop_end_frame((end_match.group(1) or "").upper())
            if done is not None and not done.in_else and not done.group:
                self.pending_elses.append((self._group_depth(), done))
            return
        self.declaration(clean, start, end)

    def _select_arm(self, start: int, end: int) -> bool:
        """Handle ``%WHEN (...) body`` and ``%OTHERWISE body`` inside ``%SELECT``."""
        when_parts = _split_when(self.text, start, end)
        if when_parts is not None:
            when_list, body_start = when_parts
            taken = self._when_taken(when_list)
            self.branch(
                _Frame(taken, self.active, group=True),
                start,
                body_start,
                end,
                reopen=True,
            )
            return True
        other_body = _split_otherwise(self.text, start, end)
        if other_body is not None:
            taken = self._otherwise_taken()
            self.branch(
                _Frame(taken, self.active, group=True),
                start,
                other_body,
                end,
                reopen=True,
            )
            return True
        return False

    def _when_taken(self, when_list: str) -> bool | None:
        select = self._current_select()
        if not self.active:
            return False
        if select is None:
            return None
        if select.select_matched is True:
            return False
        matched = self._eval_when(select.select_expr or "", when_list)
        if matched is True:
            taken: bool | None = True if select.select_matched is False else None
            select.select_matched = True
            return taken
        if matched is None:
            select.select_matched = None
            return None
        return False

    def _otherwise_taken(self) -> bool | None:
        select = self._current_select()
        if not self.active:
            return False
        if select is None:
            return None
        if select.select_matched is True:
            return False
        return True if select.select_matched is False else None

    def _eval_when(self, select_expr: str, when_list: str) -> bool | None:
        items = [i for i in _split_top_level_commas(when_list) if i]
        if not items:
            return None
        if not select_expr:
            return self._eval_when_conditions(items)
        key = _strip_outer_parens(select_expr).upper()
        if key not in self.values:
            return None
        target = self.values[key]
        unknown = False
        for item in items:
            matched = self._match_when_value(target, item)
            if matched is True:
                return True
            if matched is None:
                unknown = True
        return None if unknown else False

    def _eval_when_conditions(self, items: list[str]) -> bool | None:
        unknown = False
        for item in items:
            res = self.condition(item)
            if res is True:
                return True
            if res is None:
                unknown = True
        return None if unknown else False

    def _match_when_value(self, target: str, item: str) -> bool | None:
        text = _strip_outer_parens(item)
        if _LITERAL_FULL.match(text):
            return _values_equal(target, _value(text))
        upper = text.upper()
        if upper in self.values:
            return _values_equal(target, self.values[upper])
        return None

    def branch(
        self,
        frame: _Frame,
        start: int,
        body_start: int,
        end: int,
        reopen: bool = False,
    ) -> None:
        body_clean = _clean(self.text[body_start:end])
        if _GROUP_OPEN.match(body_clean):
            frame.labels = _labels(body_clean)
            self.frames.append(frame)
            if not frame.active:
                self.blank(start, end)
            elif frame.group:
                self.blank(start, body_start)
            return
        if body_clean.startswith("%"):
            # Nested/chained directive (e.g. ``%ELSE %IF ...``, ``%IF ... %THEN %IF``
            # or ``%IF ... %THEN %DCL ...``): evaluate under *frame* so both taken
            # branches and untaken ``%DO`` groups keep nesting balanced.
            self._nested_directive(frame, body_clean, start, body_start, end, reopen)
            return
        if not frame.active:
            self.blank(start, end)
        else:
            if frame.taken is not None or frame.group:
                self.blank(start, body_start)
            self.substitute(body_start, end)
        if not reopen:
            self.pending_elses.append((self._group_depth(), frame))

    def _nested_directive(
        self,
        frame: _Frame,
        body_clean: str,
        start: int,
        body_start: int,
        end: int,
        reopen: bool,
    ) -> None:
        end_match = _END.match(body_clean)
        if end_match is not None:
            if not frame.active:
                self.blank(start, end)
            elif frame.taken is not None or frame.group:
                self.blank(start, body_start)
                self._pop_end_frame((end_match.group(1) or "").upper())
            if not reopen:
                self.pending_elses.append((self._group_depth(), frame))
            return
        if not frame.active or frame.taken is not None or frame.group:
            self.blank(start, body_start)
        insert_depth = self._group_depth()
        insert_idx = len(self.pending_elses)
        frame.transient = True
        self.frames.append(frame)
        self.directive(body_clean, body_start, end)
        frame.transient = False
        if frame in self.frames:
            self.frames.remove(frame)
        # Keep outer *frame* below any inner %IF's pending_else so nested
        # %IF/%THEN %IF/%ELSE/%ELSE pairs each %ELSE with its matching %IF.
        if not reopen:
            self.pending_elses.insert(insert_idx, (insert_depth, frame))

    def procedure_body(self, clean: str, start: int, end: int) -> None:
        """A preprocessor procedure runs at compile time: its statements
        (``DCL``, ``RETURN``, without ``%``) are no program text."""
        self.blank(start, end)
        self._clear_pending_elses()
        if self.proc_groups is None:
            self.proc_groups = [_labels(clean)]
            return
        ended = _BODY_END.match(clean)
        # a keyword inside a string (``S = 'THEN DO';``) opens nothing
        code = _QUOTED.sub("''", clean)
        if ended is not None:
            label = (ended.group(1) or "").upper()
            groups = self.proc_groups
            named = [i for i, g in enumerate(groups) if label and label in g]
            if named:
                # ``END L;`` closes group L and every group opened inside it
                del groups[named[-1] :]
            else:
                groups.pop()
            if not self.proc_groups:
                self.proc_groups = None
        elif _BODY_PROC.match(clean) is not None:
            self.proc_groups.append(_labels(clean))
        elif (opened := _body_group_labels(code)) is not None:
            self.proc_groups.append(opened)

    def activation(self, verb: str, body: str) -> bool:
        names: list[str] = []
        for raw_item in body.split(","):
            match = _ACTIVATION_ITEM.match(raw_item.strip())
            if match is None:
                return False
            names.append(match.group(1).upper())
        for name in names:
            if not self.certain:
                # in a branch that may not run: whether the name is replaced
                # from here is unknown, so it is not replaced, even after a
                # later assignment, until an %ACTIVATE that surely runs
                self.inactive.add(name)
            elif verb.upper().startswith("DEACT"):
                self.inactive.add(name)
            else:
                self.inactive.discard(name)
        return True

    def declaration(self, clean: str, start: int, end: int) -> None:
        if not self.active:
            self.blank(start, end)
            return
        activation = _ACTIVATION.match(clean)
        if activation is not None and self.activation(
            activation.group(1), activation.group(2)
        ):
            return
        replace = _REPLACE.match(clean)
        if replace is not None:
            self._record_replace(replace.group(1).upper(), replace.group(2))
            return
        dcl, assign = _DCL_HEAD.match(clean), _ASSIGN.match(clean)
        if dcl is not None:
            self._record_dcl(clean[dcl.end() :])
        elif assign is not None and assign.group(1).upper() in self.declared:
            self._record_assign(assign.group(1).upper(), assign.group(2))

    def _record_dcl(self, body: str) -> None:
        for name, noscan in _extract_dcl_items(body):
            self.declared.add(name)
            if noscan:
                self.inactive.add(name)

    def _record_assign(self, name: str, literal: str) -> None:
        if self.certain:
            value = _value(literal)
            self.values[name] = value
            self.replace_values[name] = value
        else:
            # assigned in a branch that may not run: unknown from here
            self.values.pop(name, None)
            self.replace_values.pop(name, None)

    def _record_replace(self, name: str, literal: str) -> None:
        self.declared.add(name)
        if self.certain:
            self.values[name] = _value(literal)
            self.replace_values[name] = literal
            self.inactive.discard(name)
        else:
            self.values.pop(name, None)
            self.replace_values.pop(name, None)

    def substituted(self) -> str:
        text = "".join(self.out)
        if not self.substitutions:
            return text
        parts: list[str] = []
        last = 0
        for start, end, values in self.substitutions:
            parts.append(text[last:start])
            parts.append(_replace_words(text[start:end], values))
            last = end
        parts.append(text[last:])
        return "".join(parts)


def _split_top_level_commas(text: str) -> list[str]:
    """Split *text* on commas at parenthesis depth 0, ignoring quoted strings."""
    items: list[str] = []
    start = 0
    depth = 0
    index, length = 0, len(text)
    while index < length:
        char = text[index]
        if char in "'\"":
            index = _scan_string(text, index)
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            items.append(text[start:index].strip())
            start = index + 1
        index += 1
    items.append(text[start:].strip())
    return items


def _matching_paren(text: str, start: int) -> int | None:
    """Return index of the ``)`` matching ``text[start] == '('``, or None."""
    depth = 0
    index, length = start, len(text)
    while index < length:
        char = text[index]
        if char in "'\"":
            index = _scan_string(text, index)
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _apply_scan_attr(attrs: str, inherited_noscan: bool) -> bool:
    """Resolve ``NOSCAN`` vs ``SCAN``/``RESCAN``/``NORESCAN`` on a ``%DCL`` item."""
    if _NOSCAN_ATTR.search(attrs):
        return True
    if _SCAN_ATTR.search(attrs):
        return False
    return inherited_noscan


def _extract_dcl_items(
    body: str, inherited_noscan: bool = False, _depth: int = 0
) -> list[tuple[str, bool]]:
    """Return ``(name, noscan)`` pairs from the body of a ``%DCL`` statement."""
    if _depth > 16:
        return []
    items: list[tuple[str, bool]] = []
    for item in _split_top_level_commas(body):
        if not item:
            continue
        if item.startswith("("):
            close = _matching_paren(item, 0)
            if close is not None:
                outer_noscan = _apply_scan_attr(item[close + 1 :], inherited_noscan)
                items.extend(
                    _extract_dcl_items(item[1:close], outer_noscan, _depth + 1)
                )
            continue
        match = _WORD_START.match(item)
        if match is not None:
            noscan = _apply_scan_attr(item[match.end() :], inherited_noscan)
            items.append((match.group(0).upper(), noscan))
    return items


def _replace_words(statement: str, values: dict[str, str]) -> str:
    """*statement* with each name in *values* replaced, outside string
    literals (with any suffix), numeric constants, and comments."""

    def _sub(match: re.Match[str]) -> str:
        word = match.group("word")
        if word is None:
            return match.group(0)
        return values.get(word.upper(), word)

    return _REPLACE_TOKEN.sub(_sub, statement)


def apply_preprocessor(text: str) -> str:
    """*text* with the ``%IF`` branches not taken blanked and the assigned
    preprocessor names replaced (module doc). Text with no ``%`` comes back
    unchanged."""
    if "%" not in text:
        return text
    return _Preprocessor(text).run()
