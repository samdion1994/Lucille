"""A preprocessor that fills ``@name@`` template placeholders in.

As shipped it changes nothing: ``VALUES`` is empty. Add the values your
build tool would substitute, and the scan reads real names
(``//@jobname@ JOB`` becomes ``//PAYDAILY JOB``) instead of placeholders
that are not valid JCL. A placeholder with no value is left as it is, and
``lu jcl lint`` reports it as a warning.

Name it in the checkout's ``lucille.toml``::

    [preprocess]
    modules = ["tools/placeholders.py"]

Keep each line where it is: Lucille reports line numbers from the text the
preprocessor returns. Keep JCL inside its columns too: a value longer than
its placeholder can push operands past column 71, and the JCL reader drops
what lies beyond it (columns 72-80 are the continuation and sequence
areas), so pick values no longer than the placeholders or continue the
statement on a new line.
"""

from __future__ import annotations

import re
from pathlib import PurePath

#: placeholder name (without the @ signs) -> value
VALUES: dict[str, str] = {
    # "hlq": "PROD",
    # "env": "P1",
    # "jobname": "PAYDAILY",
}

#: Which files to touch, by suffix (lowercase). An empty set means every file.
SUFFIXES: set[str] = set()
# SUFFIXES = {".jcl", ".prc", ".proc", ".cbl", ".cpy", ""}  # "" = no suffix

_PLACEHOLDER = re.compile(r"@([A-Za-z0-9_#$-]+)@")


def preprocess(text: str, path: str) -> str | None:
    """*text* with each ``@name@`` that ``VALUES`` names replaced."""
    if not VALUES:
        return None
    if SUFFIXES and PurePath(path).suffix.lower() not in SUFFIXES:
        return None

    def fill(match: re.Match[str]) -> str:
        return VALUES.get(match.group(1), match.group(0))

    return _PLACEHOLDER.sub(fill, text)
