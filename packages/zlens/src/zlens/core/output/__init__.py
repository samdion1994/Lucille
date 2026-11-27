"""Writing a command's result: JSON, text or SARIF, to stdout or a file."""

from __future__ import annotations

import json
import sys
from enum import StrEnum
from pathlib import Path
from typing import Any

__all__ = ["Format", "emit", "render"]


class Format(StrEnum):
    JSON = "json"
    TEXT = "text"
    SARIF = "sarif"


def render(document: Any, fmt: Format | str = Format.JSON, indent: int = 2) -> str:
    """*document* as the text :func:`emit` writes, ending in a newline.

    JSON and SARIF dump *document* (``indent=0``: one line); text expects
    *document* to be the text already.
    """
    fmt = Format(fmt)
    if fmt is Format.TEXT:
        if not isinstance(document, str):
            raise TypeError(f"text output needs a str, got {type(document).__name__}")
        text = document
    else:
        text = json.dumps(document, indent=indent or None)
    return text if text.endswith("\n") else text + "\n"


def emit(
    document: Any,
    fmt: Format | str = Format.JSON,
    output: str | Path | None = None,
    indent: int = 2,
) -> None:
    """Write *document* (see :func:`render`) to stdout, or to the file
    *output* as UTF-8, creating its parent directories."""
    text = render(document, fmt, indent)
    if output is None:
        sys.stdout.write(text)
        return
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
