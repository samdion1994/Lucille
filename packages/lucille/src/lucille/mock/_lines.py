"""Reading COBOL sources and `.cut` files as UTF-8.

Every split of COBOL or `.cut` text that is later indexed by a line number
goes through `lucille.core.lines.split_source_lines` (records end at `\\n`,
`\\r\\n` or `\\r` only, the way lucille.cobol numbers them), never
`str.splitlines()`, which also breaks at a form feed, NEL or U+2028 and
shifts every later line number by one.
"""

from __future__ import annotations

from pathlib import Path


class SourceEncodingError(ValueError):
    """A `.cbl` / `.cut` input that is not valid UTF-8.

    lu mock refuses rather than guessing a legacy code page: the spliced
    copy is written back as UTF-8 and compiled, so a cp1252 `é` inside a
    `PIC X` literal would silently become two bytes and change the field's
    length (the copybook path refuses a lossy decode the same way, as
    EXPANSION_WARNING). The message names the file, the byte offset and
    the conversion to run, so the CLI can print it instead of a traceback.
    """

    def __init__(self, path: object, exc: UnicodeDecodeError) -> None:
        self.path = path
        self.offset = exc.start
        super().__init__(
            f"{path} is not valid UTF-8 (byte 0x{exc.object[exc.start]:02x} at "
            f"offset {exc.start}); lu mock reads COBOL sources and .cut "
            f"files as UTF-8 -- convert the file first, e.g. "
            f"`iconv -f cp1252 -t utf-8 {path}` for a Windows code-page source"
        )


def read_utf8_source(path: Path, *, keep_newlines: bool = False) -> str:
    """`path.read_text(encoding="utf-8")`, raising `SourceEncodingError`
    (not a bare UnicodeDecodeError) when the file is not UTF-8.
    `keep_newlines=True` skips universal-newline translation, so a caller
    that rewrites the file in place can see (and keep) its CRLFs.

    A leading UTF-8 byte-order mark (Windows tools such as PowerShell 5's
    `Out-File -Encoding utf8` write one) is dropped, so a `.cut` saved that
    way parses (issue #198) -- except under `keep_newlines`, whose callers
    rewrite the file and so keep the BOM to round-trip it; `parse_cut`
    ignores a leading BOM itself."""
    try:
        if keep_newlines:
            return path.read_bytes().decode("utf-8")
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SourceEncodingError(path, exc) from exc


def find_inline_comment(line: str, *, token_start_quotes: bool = False) -> int | None:
    """Index of the first `*>` inline comment marker in `line` outside a
    quoted literal, or None.

    Doubled COBOL quotes (`""` / `''`) close and immediately re-open the
    literal so `*>` inside them is never mistaken for a comment. When
    `token_start_quotes` is True, a quote only opens a literal at the start
    of a whitespace-delimited token (so unquoted apostrophes such as
    `O'Brien` or `IT'S` do not swallow a trailing `*>` comment).
    """
    quote: str | None = None
    at_token_start = True
    for index, char in enumerate(line):
        if quote is not None:
            if char == quote:
                quote = None
                at_token_start = True
            continue
        if line.startswith("*>", index):
            return index
        if char in "'\"":
            if not token_start_quotes or at_token_start:
                quote = char
            at_token_start = False
        elif token_start_quotes:
            at_token_start = char in " \t\r\n"
    return None


def strip_inline_comment(
    line: str, *, token_start_quotes: bool = False, rstrip: bool = False
) -> str:
    """`line` up to any `*>` inline comment outside a quoted literal."""
    at = find_inline_comment(line, token_start_quotes=token_start_quotes)
    if at is None:
        return line
    code = line[:at]
    return code.rstrip() if rstrip else code


def split_inline_comment(line: str) -> tuple[str, str, str]:
    """`line` split at its first `*>` inline comment outside a quoted
    literal, like `str.partition`: returns `(code, "*>", comment)` or
    `(line, "", "")`."""
    at = find_inline_comment(line)
    if at is None:
        return line, "", ""
    return line[:at], "*>", line[at + 2 :]
