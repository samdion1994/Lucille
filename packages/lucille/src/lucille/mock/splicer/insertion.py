"""Driver insertion: put the generated test driver into a copy of the
program under test.

`insert_driver` adds the driver's WORKING-STORAGE fields and its
PROCEDURE DIVISION paragraphs to spliced source lines; the helpers below
it are the small COBOL rewrites that insertion needs (marking the program
RECURSIVE for a call-frame driver, commenting out obsolete comment
entries, the end-of-program trap). Every pipeline that builds an
instrumented program goes through here, via `engine.build`."""

from __future__ import annotations

import re
from typing import Any

from lucille.cobol.api import is_fixed_comment_line, sequence_area
from lucille.mock._lines import split_inline_comment, strip_inline_comment
from lucille.mock.analysis.flow_targets import ORIGINAL_ENTRY_PARAGRAPH
from lucille.mock.splicer.headers import (
    is_data_division,
    is_procedure_division,
    is_working_storage,
)


def insert_driver(lines: list[str], artifact: Any) -> list[str]:
    """Insert WORKING-STORAGE additions after that section's header, and
    procedure_lines right after the PROCEDURE DIVISION header."""
    return insert_driver_with_origins(lines, artifact)[0]


class _DriverInserter:
    """State machine for inserting driver WORKING-STORAGE and PROCEDURE lines."""

    def __init__(self, lines: list[str], artifact: Any) -> None:
        self.lines = lines
        self.artifact = artifact
        self.result: list[str] = []
        self.inserted: set[int] = set()
        self.ws_lines = [
            f"       {ws_line}" for ws_line in artifact.working_storage_lines
        ]
        # A program with no WORKING-STORAGE SECTION of its own (a subprogram
        # with only a LINKAGE or LOCAL-STORAGE SECTION, or no DATA DIVISION at
        # all) still needs the driver's fields declared -- without them every
        # UT-CURRENT-CASE / UT-FAIL-COUNT / tally reference is undefined and
        # the instrumented program cannot compile. Such a section is then
        # synthesized where WORKING-STORAGE belongs: before the first section
        # that must follow it, or before the PROCEDURE DIVISION.
        self.has_ws = any(
            is_working_storage(lines, index)
            for index in range(_first_procedure_index(lines))
        )
        self.inserted_ws = False
        self.inserted_proc = False
        self.seen_data_division = False
        self.entry_check_at: int | None = None
        self.after_declaratives: bool | None = None
        self.header_open = False
        self.header_ws = False

    def _extend(self, new_lines: Any) -> None:
        for new_line in new_lines:
            self.inserted.add(len(self.result))
            self.result.append(new_line)

    def _insert_missing_ws_before(self, index: int, line: str) -> None:
        if self.inserted_ws or self.has_ws:
            return
        if is_data_division(self.lines, index):
            self.seen_data_division = True
        elif (
            self.seen_data_division and _AFTER_WS_SECTION_RE.match(line)
        ) or is_procedure_division(self.lines, index):
            if not self.seen_data_division:
                self._extend(["       DATA DIVISION."])
            self._extend(["       WORKING-STORAGE SECTION."])
            self._extend(self.ws_lines)
            self.inserted_ws = True

    def _handle_post_line_ws(self, index: int, line: str) -> None:
        if not self.inserted_ws and is_working_storage(self.lines, index):
            self.header_ws = True
        if self.header_ws and not self.inserted_ws and _ends_sentence(line):
            # After the header's period: `WORKING-STORAGE` / `SECTION.`
            # split over lines (see splicer.headers).
            self._extend(self.ws_lines)
            self.inserted_ws = True

    def _handle_post_line_proc(self, index: int, line: str) -> None:
        if not self.inserted_proc and is_procedure_division(self.lines, index):
            # Also a header whose words sit on separate lines
            # (`PROCEDURE` / `DIVISION` / `.`, NIST NC113M): missing it left
            # the program running its own main line outside every case.
            self.header_open = True
        if not (self.header_open and not self.inserted_proc and _ends_sentence(line)):
            return
        if self.after_declaratives is None:
            self.after_declaratives = _opens_declaratives(self.lines, index + 1)
        if self.after_declaratives and not _END_DECLARATIVES_RE.search(
            line.split("*>", 1)[0]
        ):
            # DECLARATIVES must open the PROCEDURE DIVISION: the driver
            # goes after `END DECLARATIVES.` (2026-11-03).
            return
        # After the header's period, not its first line: a header
        # wrapped onto later lines (`PROCEDURE DIVISION` / `USING
        # LK-A.`) had the driver spliced into it (cobc: syntax error).
        self._extend([""])
        self._extend(self.artifact.procedure_lines)
        self.inserted_proc = True
        self.entry_check_at = index + 1

    def run(self) -> tuple[list[str], set[int]]:
        for index, line in enumerate(self.lines):
            if index == self.entry_check_at and _starts_unnamed_code(self.lines, index):
                # Statements straight after the PROCEDURE DIVISION header, with
                # no paragraph name of their own, would otherwise read as more
                # sentences of the last UT-TESTCASE paragraph -- the main line
                # (and its STOP RUN) ran after the last case and SUMMARY never
                # printed (issue #264). A header makes them a paragraph nothing
                # performs.
                self._extend([f"       {_ORIGINAL_ENTRY_PARAGRAPH}."])
            self._insert_missing_ws_before(index, line)
            self.result.append(line)
            self._handle_post_line_ws(index, line)
            self._handle_post_line_proc(index, line)
        if self.inserted_proc:
            _insert_end_of_program_trap(
                self.result,
                self.inserted,
                program_end=getattr(self.artifact, "program_end", False),
                token=getattr(self.artifact, "token", None),
            )
        return self.result, self.inserted


def insert_driver_with_origins(
    lines: list[str], artifact: Any
) -> tuple[list[str], set[int]]:
    """`insert_driver`, plus the 0-based indices of the lines it inserted.

    `export` needs those indices to say truthfully where an over-long line
    came from: lucille mock's own generated driver (notably the
    WORKING-STORAGE reset, which re-serializes a long VALUE clause onto one
    line) is a routine overflow source, and it is not something any `.cut`
    edit can fix. Knowing the exact inserted range is what keeps that
    attribution a fact rather than a guess."""
    lines = comment_out_comment_entries(lines)
    lines = comment_out_redundant_periods(lines)
    if getattr(artifact, "call_frame", False):
        lines = mark_recursive(lines)
    return _DriverInserter(lines, artifact).run()


_PROGRAM_ID_HEADER_RE = re.compile(r"^\s*PROGRAM-ID\s*\.?\s*$", re.IGNORECASE)

_PROGRAM_ID_RE = re.compile(
    r'(PROGRAM-ID(?:\s*\.\s*|\s+))("[^"]*"|\'[^\']*\'|[A-Z0-9][A-Z0-9_-]*)'
    r"((?:\s+IS)?(?:\s+COMMON)?)"
    r"(\s+PROGRAM)?"
    r"(\s*\.?)",
    re.IGNORECASE,
)

_PROGRAM_ID_NAME_LINE_RE = re.compile(
    r'^(\s*)("[^"]*"|\'[^\']*\'|[A-Z0-9][A-Z0-9_-]*)'
    r"((?:\s+IS)?(?:\s+COMMON)?)"
    r"(\s+PROGRAM)?"
    r"(\s*\.?)",
    re.IGNORECASE,
)

_NON_PROGRAM_NAME_RE = re.compile(
    r"^\s*(?:AUTHOR|INSTALLATION|DATE-WRITTEN|DATE-COMPILED|SECURITY|REMARKS"
    r"|ENVIRONMENT|DATA|PROCEDURE|IDENTIFICATION|ID)\b"
    r"|\b(?:DIVISION|SECTION)\b",
    re.IGNORECASE,
)

# A hyphen is part of a COBOL word, so `MY-INITIAL` (a program name) holds
# no INITIAL clause: `\b` alone would match it and rename the program.
_RECURSIVE_OR_INITIAL_RE = re.compile(
    r"(?<![\w-])(RECURSIVE|INITIAL)(?![\w-])", re.IGNORECASE
)
_INITIAL_RE = re.compile(r"(?<![\w-])INITIAL(?![\w-])", re.IGNORECASE)


def _insert_recursive_clause(match: re.Match[str]) -> str:
    prefix, name, modifier, program_kw, trailing = (
        match.group(1),
        match.group(2),
        match.group(3),
        match.group(4) or "",
        match.group(5),
    )
    clause = " RECURSIVE" if modifier else " IS RECURSIVE"
    return f"{prefix}{name}{modifier}{clause}{program_kw}{trailing}"


def _next_code_line(lines: list[str], start: int) -> tuple[int, str] | None:
    for after in range(start, len(lines)):
        line = lines[after]
        if is_fixed_comment_line(line) and not sequence_area(line).strip():
            continue
        following = _code_part(line)
        if following.strip():
            return after, following
    return None


def _rewrite_code_part(line: str, pattern: re.Pattern[str]) -> str | None:
    code, sep, comment = _split_comment(line)
    if not pattern.search(code):
        return None
    rewritten = pattern.sub(_insert_recursive_clause, code, count=1)
    return f"{rewritten}{sep}{comment}"


def _blank_literals(code: str) -> str:
    """`code` with every quoted literal (quotes included) blanked, column
    for column, so a quoted program name (`PROGRAM-ID. "INITIAL" IS
    RECURSIVE.`) holds no clause keyword."""
    out: list[str] = []
    quote: str | None = None
    for char in code:
        if quote is None and char in "'\"":
            quote = char
            out.append(" ")
        elif quote is not None:
            if char == quote:
                quote = None
            out.append(" ")
        else:
            out.append(char)
    return "".join(out)


def _split_comment(line: str) -> tuple[str, str, str]:
    """`line` split at its first `*>` inline comment marker outside a quoted
    literal, like `str.partition`: a quoted name such as `"A*>B"` holds no
    comment."""
    return split_inline_comment(line)


def _code_part(line: str) -> str:
    return _split_comment(line)[0]


def _replace_initial_with_recursive(line: str) -> str:
    code, sep, comment = _split_comment(line)
    match = _INITIAL_RE.search(_blank_literals(code))
    if match is None:
        return line
    rewritten = f"{code[: match.start()]}RECURSIVE{code[match.end() :]}"
    return f"{rewritten}{sep}{comment}"


def _find_recursive_or_initial(
    lines: list[str], start: int, first_code: str
) -> tuple[int, str] | None:
    """Locate `RECURSIVE` or `INITIAL` inside the PROGRAM-ID declaration
    starting on `start`, before its terminating period or the next
    division/section/identification header."""
    if match := _RECURSIVE_OR_INITIAL_RE.search(_blank_literals(first_code)):
        return start, match.group(1).upper()
    if first_code.rstrip().endswith("."):
        return None
    for offset, line in enumerate(lines[start + 1 :], start=start + 1):
        code = _code_part(line)
        if not code.strip() or (
            is_fixed_comment_line(line) and not sequence_area(line).strip()
        ):
            continue
        if _NON_PROGRAM_NAME_RE.search(code):
            return None
        if match := _RECURSIVE_OR_INITIAL_RE.search(_blank_literals(code)):
            return offset, match.group(1).upper()
        if code.rstrip().endswith("."):
            return None
    return None


def _apply_recursive_clause(
    result: list[str],
    lines: list[str],
    start: int,
    code: str,
    pattern: re.Pattern[str],
) -> list[str]:
    existing = _find_recursive_or_initial(lines, start, code)
    if existing is not None:
        idx, keyword = existing
        if keyword == "INITIAL":
            result[idx] = _replace_initial_with_recursive(result[idx])
        return result
    rewritten = _rewrite_code_part(lines[start], pattern)
    if rewritten is not None:
        result[start] = rewritten
    return result


def _first_program_id_location(lines: list[str]) -> tuple[int, str] | None:
    """(0-based line index, code) where the first PROGRAM-ID's name lives."""
    for index, line in enumerate(lines):
        if is_fixed_comment_line(line) and not sequence_area(line).strip():
            continue
        code = _code_part(line)
        if "PROGRAM-ID" not in code.upper():
            continue
        if _PROGRAM_ID_HEADER_RE.match(code):
            nxt = _next_code_line(lines, index + 1)
            if nxt is None or _NON_PROGRAM_NAME_RE.search(nxt[1]):
                return None
            return nxt
        return index, code
    return None


def has_initial_clause(lines: list[str]) -> bool:
    """True when the first PROGRAM-ID declares `IS INITIAL`."""
    loc = _first_program_id_location(lines)
    if loc is None:
        return False
    existing = _find_recursive_or_initial(lines, loc[0], loc[1])
    return existing is not None and existing[1] == "INITIAL"


def mark_recursive(lines: list[str]) -> list[str]:
    """`lines` with the first PROGRAM-ID marked `IS RECURSIVE`: a
    call-frame driver CALLs the program's own entry for every case
    (`driver.call_frame_lines`), and a program that is not RECURSIVE may
    not be CALLed while it runs. An already-RECURSIVE program is left as
    it is; an `INITIAL` clause is rewritten to `RECURSIVE` because
    GnuCOBOL aborts with `attempt to CANCEL active program` when an
    `IS INITIAL` program returns from a nested CALL to its own ENTRY
    (and `UT-RESET-WORKING-STORAGE` already resets state per case)."""
    result = list(lines)
    loc = _first_program_id_location(lines)
    if loc is None:
        return result
    idx, code = loc
    pattern = (
        _PROGRAM_ID_RE if "PROGRAM-ID" in code.upper() else _PROGRAM_ID_NAME_LINE_RE
    )
    return _apply_recursive_clause(result, lines, idx, code, pattern)


_DECLARATIVES_RE = re.compile(r"^\s*DECLARATIVES\s*\.", re.IGNORECASE)


_END_DECLARATIVES_RE = re.compile(r"\bEND\s+DECLARATIVES\s*\.", re.IGNORECASE)


def _opens_declaratives(lines: list[str], start: int) -> bool:
    """Whether the first code line at or after `start` is `DECLARATIVES.`."""
    for line in lines[start:]:
        code = line.split("*>", 1)[0]
        if not code.strip() or (
            is_fixed_comment_line(line) and not sequence_area(line).strip()
        ):
            continue
        return _DECLARATIVES_RE.match(code) is not None
    return False


#: An IDENTIFICATION DIVISION paragraph whose body is a comment-entry.
_COMMENT_ENTRY_RE = re.compile(
    r"^(\s*)(AUTHOR|INSTALLATION|DATE-WRITTEN|DATE-COMPILED|SECURITY|REMARKS)" r"\s*\.",
    re.IGNORECASE,
)


def comment_out_comment_entries(lines: list[str]) -> list[str]:
    """`lines` with the continuation lines of every comment-entry (`AUTHOR.`
    / `INSTALLATION.` / ... followed by free text in Area B, NIST SG101A's
    `FEDERAL COMPILER TESTING CENTER.`) turned into `*>` comments, line for
    line. A fixed-format compiler ends a comment-entry at the next Area A
    word; in the free-form source lu mock compiles, cobc read the text
    as code. A continuation line is one indented deeper than its header,
    up to the first that is not; only the IDENTIFICATION DIVISION (before
    the first other DIVISION header) is looked at."""
    result = list(lines)
    header_indent: int | None = None
    for index, line in enumerate(lines):
        code = line.split("*>", 1)[0]
        if not code.strip():
            continue
        indent = len(code) - len(code.lstrip())
        if header_indent is not None and indent > header_indent:
            # Division headers too: NIST OBNC1M writes a whole program in
            # Area B of its SECURITY paragraph.
            if is_fixed_comment_line(line) and not sequence_area(line).strip():
                continue  # a fixed-format comment line already
            result[index] = "      *> " + line.strip()
            continue
        if re.search(r"\b(ENVIRONMENT|DATA|PROCEDURE)\s+DIVISION\b", code, re.I):
            break
        header_indent = None
        match = _COMMENT_ENTRY_RE.match(code)
        if match is not None:
            header_indent = len(match.group(1))
    return result


_NON_PROC_SECTION_RE = re.compile(
    r"^\s*(?:(?:IDENTIFICATION|ID|ENVIRONMENT|DATA)\s+DIVISION|END\s+PROGRAM)\b",
    re.IGNORECASE,
)


_DIRECTIVE_RE = re.compile(r"^\s*(?:REPLACE|COPY)(?![\w-])", re.IGNORECASE)
_REPLACE_RE = re.compile(r"^\s*REPLACE(?![\w-])\s*(OFF\b)?", re.IGNORECASE)


def _replacing_after(code: str, active: bool) -> bool:
    """Whether a REPLACE rule is in effect after the directive starting on
    *code*: a REPLACE turns one on, ``REPLACE OFF`` (and ``LAST OFF``) ends
    it, a COPY leaves it as it was."""
    match = _REPLACE_RE.match(code)
    if match is None:
        return active
    return match.group(1) is None and not re.search(
        r"\bLAST\s+OFF\b", code, re.IGNORECASE
    )


def comment_out_redundant_periods(lines: list[str]) -> list[str]:
    """`lines` with redundant standalone `.` lines in PROCEDURE DIVISION
    turned into `*>` comments, line for line.

    GnuCOBOL 3.2 emits `warning: ignoring redundant .` when a standalone
    `.` follows a sentence that already ended with `.` (common in IBM
    Enterprise COBOL), and its lexer forgets to advance the source line
    counter across the gap — shifting every subsequent `-ftraceall`
    trace line number by -1 or -2 and breaking `--trace`, `--branch-coverage`,
    and `VERIFY BRANCH` attribution. Commenting out the redundant `.` in
    place preserves exact line count and prevents the lexer drift.

    While a REPLACE rule is in effect every standalone `.` is kept: its
    pseudo-text may take the period that ended the sentence before, so the
    raw text cannot say the `.` is redundant (`REPLACE OFF.` ends that)."""
    result = list(lines)
    in_procedure = False
    in_directive = False
    replacing = False
    prev_ended_with_period = False
    for index, line in enumerate(lines):
        if is_fixed_comment_line(line) and not sequence_area(line).strip():
            continue
        code = strip_inline_comment(line).rstrip()
        if not code.strip():
            continue
        if is_procedure_division(lines, index):
            in_procedure = True
            prev_ended_with_period = code.endswith(".")
            continue
        if _NON_PROC_SECTION_RE.match(code):
            in_procedure = False
            prev_ended_with_period = False
            continue
        if in_directive or _DIRECTIVE_RE.match(code):
            # A REPLACE/COPY directive's period ends the directive, not a
            # sentence: the `.` after it may be the only sentence end.
            if not in_directive:
                replacing = _replacing_after(code, replacing)
            in_directive = not code.endswith(".")
            continue
        if (
            in_procedure
            and code.strip() == "."
            and prev_ended_with_period
            and not replacing
        ):
            result[index] = "      *> redundant ."
            continue
        prev_ended_with_period = code.endswith(".")
    return result


def _ends_sentence(line: str) -> bool:
    """Whether `line`'s code (before a `*>` comment) holds a period that
    ends a sentence."""
    return re.search(r"\.(?=\s|$)", line.split("*>", 1)[0]) is not None


def _insert_end_of_program_trap(
    result: list[str],
    inserted: set[int],
    program_end: bool = False,
    token: str | None = None,
) -> None:
    """Put `driver.end_of_program_trap_lines()` after the program's last
    line of code: before its `END PROGRAM`, or at the end of the source.
    `inserted` is renumbered for the lines it pushes down. With
    `program_end` (`DriverArtifact.program_end`), the `UT-PROGRAM-END`
    paragraph a main-line case runs THRU goes first, so it ends the
    program's own last SECTION rather than the trap's."""
    from lucille.mock.splicer.driver import end_of_program_lines_for

    start = _first_procedure_index(result)
    at = len(result)
    for index in range(start, len(result)):
        # The end of this program's PROCEDURE DIVISION: its END PROGRAM, or
        # the first program nested in it (2026-11-03, NIST IC2xx).
        if _END_PROGRAM_RE.match(result[index]) or _ID_DIVISION_RE.match(result[index]):
            at = index
            break
    trap = end_of_program_lines_for(program_end, token=token)
    # A program may end on a sentence with no period (cobc accepts that at
    # the end of the source); the trap's header would then read as more of
    # that statement. Close it -- only then, as a redundant period warns.
    for line in reversed(result[start + 1 : at]):
        code = line.split("*>", 1)[0].rstrip()
        fixed_comment = is_fixed_comment_line(line)
        if code.strip() and not fixed_comment and not code.lstrip().startswith("*"):
            if not code.endswith("."):
                trap = ["           ."] + trap
            break
    shifted = {i + len(trap) if i >= at else i for i in inserted}
    inserted.clear()
    inserted.update(shifted)
    inserted.update(range(at, at + len(trap)))
    result[at:at] = trap


#: The paragraph header `_insert_driver_with_origins` gives a PROCEDURE
#: DIVISION main line that has no paragraph name of its own; the parsed
#: program carries the same name (`name_unnamed_main_line`, #385).
_ORIGINAL_ENTRY_PARAGRAPH = ORIGINAL_ENTRY_PARAGRAPH


#: A paragraph or SECTION header: one word (or `<word> SECTION`) and a
#: period, optionally followed by the paragraph's first sentence.
_PROCEDURE_HEADER_RE = re.compile(
    r"^\s*(?P<name>[A-Z0-9][A-Z0-9-]*)(?:\s+SECTION(?:\s+\d+)?)?\s*\.(?:\s|$)",
    re.IGNORECASE,
)


#: One-word statements that look like a header: `EXIT.`, `GOBACK.`, ...
_HEADER_LOOKALIKE_VERBS = frozenset(
    {"CONTINUE", "EJECT", "EXIT", "GOBACK", "SKIP1", "SKIP2", "SKIP3"}
)


def _starts_unnamed_code(lines: list[str], index: int) -> bool:
    """Whether the first code line from `index` on (the line after the
    PROCEDURE DIVISION header) is a statement rather than a paragraph or
    SECTION header, DECLARATIVES, or END PROGRAM. A header missed here
    only costs an empty extra paragraph; a statement missed would run
    inside the last test case, so the check leans towards inserting.
    False when the header line itself had no period (a USING list still
    running onto the next lines: inserting there would split it)."""
    header = lines[index - 1].split("*>", 1)[0]
    if "." not in header:
        return False
    for line in lines[index:]:
        text = line.split("*>", 1)[0].strip()
        if not text:
            continue
        upper = text.upper()
        if upper.startswith(("DECLARATIVES", "END PROGRAM")):
            return False
        m = _PROCEDURE_HEADER_RE.match(text)
        return m is None or m.group("name").upper() in _HEADER_LOOKALIKE_VERBS
    return False


# Any whitespace may separate a header's two words (`PROCEDURE  DIVISION`,
# a tab): literal single-space checks missed them while cobc, lucille.cobol
# and the `has_ws` check accepted them, so the driver's fields or
# paragraphs were never inserted (issue #305).
_END_PROGRAM_RE = re.compile(r"^\s*END\s+PROGRAM\b", re.IGNORECASE)


_ID_DIVISION_RE = re.compile(r"^\s*(IDENTIFICATION|ID)\s+DIVISION\b", re.IGNORECASE)


#: DATA DIVISION sections that must come AFTER WORKING-STORAGE -- including a
#: LINKAGE SECTION header `splicer.linkage.neutralize` commented out, whose
#: items then belong to whatever section precedes them.
_AFTER_WS_SECTION_RE = re.compile(
    r"^\s*(?:\*>\s*)?(?:LOCAL-STORAGE|LINKAGE|COMMUNICATION|REPORT|SCREEN)"
    r"\s+SECTION\b",
    re.IGNORECASE,
)


def _first_procedure_index(lines: list[str]) -> int:
    for index in range(len(lines)):
        if is_procedure_division(lines, index):
            return index
    return len(lines)
