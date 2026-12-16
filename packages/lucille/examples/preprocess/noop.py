"""A preprocessor that changes nothing: the smallest one Lucille accepts.

Name it in the checkout's ``lucille.toml`` (the path is relative to that
file's folder)::

    [preprocess]
    modules = ["tools/noop.py"]

Lucille calls ``preprocess`` with the decoded text of every source member it
reads under that folder (COBOL, copybooks, JCL, PROCs, INCLUDE members,
PL/I, assembler, control cards) and the file's absolute path. Return the
new text, or ``None`` to keep it. The files on disk are never changed.
"""

from __future__ import annotations


def preprocess(text: str, path: str) -> str | None:
    """Keep every file as it is."""
    return None
