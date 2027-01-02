"""JSON-RPC 2.0 / Language Server Protocol stdio transport and URI helpers.

Speaks the standard LSP wire format (``Content-Length: N\\r\\n\\r\\n<json>``)
over binary input/output streams using only the Python standard library.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import IO, Any
from urllib.parse import unquote, urlparse

JSONRPC_VERSION = "2.0"

# Supported LSP position encodings.
ENC_UTF16 = "utf-16"
ENC_UTF8 = "utf-8"
ENC_UTF32 = "utf-32"

# Standard JSON-RPC / LSP error codes.
ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603
ERR_SERVER_NOT_INITIALIZED = -32002
ERR_REQUEST_FAILED = -32803

# LSP DiagnosticSeverity enum values.
DIAG_ERROR = 1
DIAG_WARNING = 2
DIAG_INFO = 3
DIAG_HINT = 4

# LSP SymbolKind enum values.
SYM_FILE = 1
SYM_MODULE = 2
SYM_NAMESPACE = 3
SYM_CLASS = 5
SYM_METHOD = 6
SYM_PROPERTY = 7
SYM_FIELD = 8
SYM_FUNCTION = 12
SYM_VARIABLE = 13
SYM_CONSTANT = 14
SYM_STRUCT = 23

# LSP CompletionItemKind enum values.
COMP_FUNCTION = 3
COMP_FIELD = 5
COMP_VARIABLE = 6
COMP_KEYWORD = 14
COMP_ENUM_MEMBER = 20


class LspFramingError(RuntimeError):
    """Unrecoverable ``Content-Length`` framing error on the stdio stream."""


class LspJsonError(LspFramingError):
    """Recoverable JSON-RPC parse or envelope error after valid framing."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def read_lsp_message(stream: IO[bytes]) -> dict[str, Any] | None:
    """Read one ``Content-Length``-framed JSON-RPC message from *stream*.

    Returns ``None`` on clean EOF before any headers. Raises
    :class:`LspFramingError` on unrecoverable stream framing issues (mid-header
    EOF, non-ASCII headers, missing/malformed ``Content-Length``, truncated
    body), and :class:`LspJsonError` when framing succeeded but the JSON body
    cannot be parsed or is not a JSON object.
    """
    headers: dict[str, str] = {}
    while True:
        raw_line = stream.readline()
        if raw_line == b"":
            if headers:
                raise LspFramingError("unexpected EOF in LSP headers")
            return None
        try:
            line = raw_line.decode("ascii").rstrip("\r\n")
        except UnicodeDecodeError as exc:
            raise LspFramingError(f"non-ASCII header line: {raw_line!r}") from exc
        if line == "":
            break
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()

    raw_length = headers.get("content-length")
    length = _parse_content_length(raw_length)
    body = stream.read(length)
    if len(body) < length:
        raise LspFramingError(
            f"truncated LSP body: expected {length} bytes, got {len(body)}"
        )
    try:
        parsed: Any = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LspJsonError(ERR_PARSE, f"unparseable JSON-RPC body: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LspJsonError(
            ERR_INVALID_REQUEST, "JSON-RPC message must be a JSON object"
        )
    return parsed


def _parse_content_length(raw_length: str | None) -> int:
    if raw_length is None:
        raise LspFramingError("missing Content-Length header")
    try:
        length = int(raw_length)
    except ValueError as exc:
        raise LspFramingError(
            f"malformed Content-Length header: {raw_length!r}"
        ) from exc
    if length <= 0:
        raise LspFramingError(f"non-positive Content-Length header: {raw_length!r}")
    return length


def write_lsp_message(stream: IO[bytes], message: dict[str, Any]) -> None:
    """Write one ``Content-Length``-framed JSON-RPC message to *stream*."""
    body = json.dumps(message, ensure_ascii=False).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    stream.write(header)
    stream.write(body)
    stream.flush()


def make_response(request_id: int | str | None, result: Any) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 success response."""
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "result": result}


def make_error(
    request_id: int | str | None,
    code: int,
    message: str,
    data: Any = None,
) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 error response."""
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "error": err}


def make_notification(method: str, params: Any) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 notification."""
    return {"jsonrpc": JSONRPC_VERSION, "method": method, "params": params}


def lsp_range(
    start_line: int,
    start_char: int,
    end_line: int,
    end_char: int,
) -> dict[str, Any]:
    """Create a 0-based LSP ``Range`` object, clamping negative values to 0."""
    return {
        "start": {"line": max(0, start_line), "character": max(0, start_char)},
        "end": {"line": max(0, end_line), "character": max(0, end_char)},
    }


def lsp_location(uri: str, rng: dict[str, Any]) -> dict[str, Any]:
    """Create an LSP ``Location`` object."""
    return {"uri": uri, "range": rng}


def lsp_char_to_col(line: str, character: int, encoding: str = ENC_UTF16) -> int:
    """Convert an LSP *character* offset in *encoding* to a Python ``str`` index.

    Always clamps the result to ``[0, len(line)]``.
    """
    if character <= 0 or not line:
        return 0
    if encoding == ENC_UTF32 or line.isascii():
        return min(character, len(line))
    if encoding == ENC_UTF8:
        units = 0
        for idx, ch in enumerate(line):
            units += len(ch.encode("utf-8"))
            if units > character:
                return idx
            if units == character:
                return idx + 1
        return len(line)
    # Default: UTF-16 code units (BMP = 1, supplementary plane = 2).
    units = 0
    for idx, ch in enumerate(line):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > character:
            return idx
        if units == character:
            return idx + 1
    return len(line)


def col_to_lsp_char(line: str, col: int, encoding: str = ENC_UTF16) -> int:
    """Convert a Python ``str`` index on *line* to an LSP character offset."""
    clamped = max(0, min(col, len(line)))
    if clamped == 0 or encoding == ENC_UTF32 or line.isascii():
        return clamped
    prefix = line[:clamped]
    if encoding == ENC_UTF8:
        return len(prefix.encode("utf-8"))
    return len(prefix.encode("utf-16-le")) // 2


def uri_to_path(uri: str) -> Path | None:
    """Convert a ``file://`` URI to a local :class:`Path`, or ``None``."""
    parsed = urlparse(uri)
    if parsed.scheme.lower() != "file":
        return None
    netloc = unquote(parsed.netloc)
    raw = unquote(parsed.path)
    if len(netloc) == 2 and netloc[0].isalpha() and netloc[1] == ":":
        # Two-slash Windows drive URI: file://C:/repo/A.cbl
        raw = f"{netloc}{raw}"
    elif netloc and netloc.lower() != "localhost":
        # UNC path: file://server/share/file.cbl
        raw = f"//{netloc}{raw}"
    elif len(raw) >= 3 and raw[0] == "/" and raw[2] == ":" and raw[1].isalpha():
        # Three-slash Windows drive URI: file:///C:/repo/A.cbl
        raw = raw[1:]
    if not raw:
        return None
    return Path(raw)


def path_to_uri(path: Path) -> str:
    """Convert a local :class:`Path` to a ``file://`` URI."""
    return path.resolve().as_uri()
