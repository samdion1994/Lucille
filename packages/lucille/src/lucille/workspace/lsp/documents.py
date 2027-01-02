"""In-memory open document store and language identification for ``lu lsp``."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.asm import api as asm_api
from lucille.cobol import api as cobol_api
from lucille.core.lines import split_source_lines
from lucille.pl1 import api as pl1_api
from lucille.workspace.lsp.protocol import (
    ENC_UTF16,
    col_to_lsp_char,
    lsp_char_to_col,
    lsp_range,
    uri_to_path,
)

LANG_COBOL = "cobol"
LANG_JCL = "jcl"
LANG_PL1 = "pl1"
LANG_HLASM = "hlasm"
LANG_UNKNOWN = "unknown"

_JCL_SUFFIXES: frozenset[str] = frozenset(
    {".jcl", ".proc", ".prc", ".cntl", ".job", ".jes"}
)
_COBOL_SUFFIXES: frozenset[str] = frozenset(
    {s.lower() for s in cobol_api.SOURCE_SUFFIXES}
    | {s.lower() for s in cobol_api.COPYBOOK_SUFFIXES}
)
_PL1_SUFFIXES: frozenset[str] = frozenset(
    {s.lower() for s in pl1_api.SOURCE_SUFFIXES}
    | {s.lower() for s in pl1_api.MEMBER_SUFFIXES}
)
_ASM_SUFFIXES: frozenset[str] = frozenset(
    {s.lower() for s in asm_api.SOURCE_SUFFIXES}
    | {s.lower() for s in asm_api.MEMBER_SUFFIXES}
)

_LANG_ID_MAP: dict[str, str] = {
    "cobol": LANG_COBOL,
    "cobol-fixed": LANG_COBOL,
    "cobol-free": LANG_COBOL,
    "copybook": LANG_COBOL,
    "jcl": LANG_JCL,
    "pl1": LANG_PL1,
    "pli": LANG_PL1,
    "hlasm": LANG_HLASM,
    "asm": LANG_HLASM,
    "assembler": LANG_HLASM,
}

_WORD_CHARS_RE = re.compile(r"[A-Za-z0-9_$-]")


def detect_language(language_id: str, path: Path | None) -> str:
    """Resolve an LSP ``languageId`` or file suffix to a canonical Lucille language."""
    mapped = _LANG_ID_MAP.get(language_id.lower().strip())
    if mapped is not None:
        return mapped
    if path is None:
        return LANG_UNKNOWN
    suffix = path.suffix.lower()
    if suffix in _COBOL_SUFFIXES:
        return LANG_COBOL
    if suffix in _JCL_SUFFIXES:
        return LANG_JCL
    if suffix in _PL1_SUFFIXES:
        return LANG_PL1
    if suffix in _ASM_SUFFIXES:
        return LANG_HLASM
    return LANG_UNKNOWN


def is_copybook_path(path: Path | None) -> bool:
    """Return True if *path* has a COBOL copybook suffix."""
    if path is None:
        return False
    return path.suffix.lower() in {s.lower() for s in cobol_api.COPYBOOK_SUFFIXES}


@dataclass
class OpenDocument:
    """Live editor buffer tracked by the LSP server."""

    uri: str
    path: Path | None
    language: str
    language_id: str
    version: int
    text: str
    position_encoding: str = ENC_UTF16
    lines: list[str] = field(default_factory=list)
    cache: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.lines = split_source_lines(self.text)

    def update(self, text: str, version: int) -> None:
        """Replace full document text and invalidate cached analysis."""
        self.text = text
        self.version = version
        self.lines = split_source_lines(text)
        self.cache.clear()

    def lsp_to_py_col(self, line: int, character: int) -> int:
        """Convert an LSP *character* on *line* to a Python ``str`` index."""
        if line < 0 or line >= len(self.lines):
            return max(0, character)
        return lsp_char_to_col(self.lines[line], character, self.position_encoding)

    def py_to_lsp_col(self, line: int, col: int) -> int:
        """Convert a Python ``str`` index on *line* to an LSP character offset."""
        if line < 0 or line >= len(self.lines):
            return max(0, col)
        return col_to_lsp_char(self.lines[line], col, self.position_encoding)

    def to_lsp_range(
        self,
        start_line: int,
        start_col: int,
        end_line: int,
        end_col: int,
    ) -> dict[str, Any]:
        """Build an LSP ``Range`` converting Python columns to ``position_encoding``."""
        return lsp_range(
            start_line,
            self.py_to_lsp_col(start_line, start_col),
            end_line,
            self.py_to_lsp_col(end_line, end_col),
        )

    def word_at(self, line: int, character: int) -> tuple[str, int, int] | None:
        """Extract identifier at 0-based LSP *(line, character)* as ``(word, py_start, py_end)``."""
        if line < 0 or line >= len(self.lines):
            return None
        row = self.lines[line]
        if not row:
            return None
        py_col = self.lsp_to_py_col(line, character)
        if py_col < len(row) and _WORD_CHARS_RE.match(row[py_col]):
            idx = py_col
        elif 0 < py_col <= len(row) and _WORD_CHARS_RE.match(row[py_col - 1]):
            idx = py_col - 1
        else:
            return None
        start = idx
        while start > 0 and _WORD_CHARS_RE.match(row[start - 1]):
            start -= 1
        end = idx + 1
        while end < len(row) and _WORD_CHARS_RE.match(row[end]):
            end += 1
        return row[start:end], start, end


class DocumentStore:
    """Registry of currently open LSP text documents keyed by URI."""

    def __init__(self, position_encoding: str = ENC_UTF16) -> None:
        self._docs: dict[str, OpenDocument] = {}
        self.position_encoding = position_encoding

    def set_position_encoding(self, encoding: str) -> None:
        self.position_encoding = encoding
        for doc in self._docs.values():
            doc.position_encoding = encoding

    def open(self, uri: str, language_id: str, version: int, text: str) -> OpenDocument:
        path = uri_to_path(uri)
        lang = detect_language(language_id, path)
        doc = OpenDocument(
            uri=uri,
            path=path,
            language=lang,
            language_id=language_id,
            version=version,
            text=text,
            position_encoding=self.position_encoding,
        )
        self._docs[uri] = doc
        return doc

    def change(
        self,
        uri: str,
        version: int,
        content_changes: list[dict[str, Any]],
    ) -> OpenDocument | None:
        doc = self._docs.get(uri)
        if doc is None or not content_changes:
            return doc
        # Full sync: take the last change with full text (or apply incremental range).
        text = doc.text
        for change in content_changes:
            if "range" not in change:
                text = str(change.get("text", ""))
            else:
                text = _apply_incremental_change(
                    text,
                    change["range"],
                    str(change.get("text", "")),
                    encoding=doc.position_encoding,
                )
        doc.update(text, version)
        return doc

    def close(self, uri: str) -> None:
        self._docs.pop(uri, None)

    def get(self, uri: str) -> OpenDocument | None:
        return self._docs.get(uri)

    def all_documents(self) -> list[OpenDocument]:
        return list(self._docs.values())


def _apply_incremental_change(
    text: str,
    rng: dict[str, Any],
    replacement: str,
    *,
    encoding: str = ENC_UTF16,
) -> str:
    """Apply an incremental LSP text change range to *text*."""
    start = rng["start"]
    end = rng["end"]
    lines = split_source_lines(text, keepends=True)
    start_offset = _line_char_to_offset(
        lines, int(start["line"]), int(start["character"]), encoding
    )
    end_offset = _line_char_to_offset(
        lines, int(end["line"]), int(end["character"]), encoding
    )
    if end_offset < start_offset:
        end_offset = start_offset
    return text[:start_offset] + replacement + text[end_offset:]


def _line_char_to_offset(
    lines: list[str],
    line: int,
    character: int,
    encoding: str = ENC_UTF16,
) -> int:
    if line < 0 or not lines:
        return 0
    if line >= len(lines):
        return sum(len(ln) for ln in lines)
    body = lines[line].rstrip("\r\n")
    py_col = lsp_char_to_col(body, character, encoding)
    return sum(len(lines[i]) for i in range(line)) + py_col
