"""Division and section headers whose words a program splits over lines.

COBOL lets a header's words sit on separate lines: NIST CCVS85 NC113M
writes its PROCEDURE DIVISION header as

    PROCEDURE
      DIVISION
               .

A splicer stage that looked for `PROCEDURE DIVISION` on one line missed
that header: the test driver was never placed after it, so the program ran
its own main line, outside every test case, with real file I/O (2026-11-02,
"file not open (status = 42)"). Every stage that places code relative to a
header asks `starts_header` instead of matching one line.
"""

from __future__ import annotations


def _code_words(line: str) -> list[str]:
    """The words of `line`'s code, before a `*>` comment."""
    return line.split("*>", 1)[0].split()


def starts_header(lines: list[str], index: int, first: str, second: str) -> bool:
    """Whether a `FIRST SECOND` header (`PROCEDURE DIVISION`,
    `WORKING-STORAGE SECTION`, ...) starts on `lines[index]`: both words on
    that line, or `FIRST` alone on it and `SECOND` opening the next line
    that holds code."""
    words = _code_words(lines[index])
    if not words or words[0].upper() != first:
        return False
    if len(words) > 1:
        return words[1].upper().rstrip(".") == second
    for later in lines[index + 1 :]:
        following = _code_words(later)
        if following:
            return following[0].upper().rstrip(".") == second
    return False


def is_procedure_division(lines: list[str], index: int) -> bool:
    return starts_header(lines, index, "PROCEDURE", "DIVISION")


def is_data_division(lines: list[str], index: int) -> bool:
    return starts_header(lines, index, "DATA", "DIVISION")


def is_working_storage(lines: list[str], index: int) -> bool:
    return starts_header(lines, index, "WORKING-STORAGE", "SECTION")


_PROGRAM_ID_OPTIONS = {"IS", "COMMON", "INITIAL", "RECURSIVE", "PROGRAM"}


def terminate_program_id(lines: list[str]) -> list[str]:
    """`lines` with a period added after the PROGRAM-ID name when the
    program left it out.

    IBM Enterprise COBOL accepts `PROGRAM-ID. NAME` with no closing period
    (a warning) and lu cobol tolerates it, but GnuCOBOL rejects the
    whole program ("syntax error, unexpected DATA"), so three programs of a
    2026-11-16 batch were refused although nothing was lost. The period
    goes at the end of the name's line (after any `IS INITIAL PROGRAM`
    words on it, before a `*>` comment), so no column the AST points at
    moves. The lines come back unchanged when the header already ends in a
    period or its layout is not the plain one (the name and every option
    word on one line, nothing else after them)."""
    for index, line in enumerate(lines):
        words = _code_words(line)
        if not words:
            continue
        head = words[0].upper()
        if head != "PROGRAM-ID" and not head.startswith("PROGRAM-ID."):
            continue
        rest = words[0][len("PROGRAM-ID") :].lstrip(".")
        name_index = index
        tail = ([rest] if rest else []) + words[1:]
        if tail and tail[0] == ".":
            tail = tail[1:]
        if not tail:
            name_index = next(
                (i for i in range(index + 1, len(lines)) if _code_words(lines[i])),
                -1,
            )
            if name_index < 0:
                return lines
            tail = _code_words(lines[name_index])
        if any(word.endswith(".") for word in tail):
            return lines
        if any(word.upper() not in _PROGRAM_ID_OPTIONS for word in tail[1:]):
            return lines
        following = next(
            (
                _code_words(later)
                for later in lines[name_index + 1 :]
                if _code_words(later)
            ),
            [],
        )
        if following and following[0].upper() in _PROGRAM_ID_OPTIONS:
            return lines
        code, sep, comment = lines[name_index].partition("*>")
        fixed = list(lines)
        stripped = code.rstrip()
        fixed[name_index] = stripped + "." + code[len(stripped) :] + sep + comment
        return fixed
    return lines
