"""lucille mock's CICS system copybook stand-ins, derived from lucille cobol's.

lucille cobol ships one stand-in per IBM member a CICS program COPYs but an
application export never holds (DFHAID, DFHBMSCA; see
``lucille.cobol.api.SYSTEM_COPYBOOK_DIR``): IBM's field names and PICTUREs,
with each VALUE the member's EBCDIC code as a hex literal. Static analysis
reads those as they stand.

A suite runs under GnuCOBOL, whose runtime is ASCII: there a program that
compares EIBAID to DFHPF3 must see the byte an ASCII ``'3'`` is, the same
character the EBCDIC X'F3' spells on the mainframe. So the copies under
``mock/copybooks/system/`` are cobol's with every ``X'..'`` VALUE moved
from code page 037 to ASCII when it spells a printable character, a
binary flag byte left as it is (:func:`ascii_stand_in`): one source of field
names and codes, two encodings (#67). The files are generated, not edited:
``python -m lucille.mock.project.system_copybooks`` rewrites them, and
``tests/mock/unit/test_system_copybooks.py`` fails when they drift.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from lucille.cobol.api import SYSTEM_COPYBOOK_DIR as COBOL_SYSTEM_COPYBOOK_DIR

#: Where the generated stand-ins live (searched by
#: :func:`lucille.mock.project.discovery.with_system_copybooks`).
MOCK_SYSTEM_COPYBOOK_DIR = (
    Path(__file__).resolve().parent.parent / "copybooks" / "system"
)

_HEX_VALUE = re.compile(r"(VALUE\s+)X'([0-9A-Fa-f]+)'")

_HEADER = (
    "      * {name}: generated from lucille cobol's stand-in by\n"
    "      * lucille.mock.project.system_copybooks; do not edit. The same\n"
    "      * fields, with each EBCDIC character code moved to the ASCII byte\n"
    "      * of the same character, for GnuCOBOL's ASCII runtime.\n"
)


#: Fields whose ASCII value is not derived from the EBCDIC code. DFHNULL
#: stays a space, as mock has always shipped it: the spliced EIBAID is
#: INITIALIZEd to SPACE, so a case that sets no AID must still compare
#: equal to DFHNULL.
_OVERRIDES = {"DFHNULL": "40"}
#: Binary flag bytes whose EBCDIC code happens to spell a printable
#: character: a program tests their bits, so they keep their byte.
_RAW = frozenset({"DFH3270", "DFHBMEC"})

_FIELD = re.compile(r"\b(DFH\w+)\s+PIC")


def _ascii_code(ebcdic_hex: str) -> str:
    """The ASCII hex for an EBCDIC code that spells a printable ASCII
    character (an AID key, an attribute letter); any other code is a
    binary flag or order byte and stays as it is."""
    text = bytes.fromhex(ebcdic_hex).decode("cp037")
    if all(" " <= c <= "~" for c in text):
        return text.encode("ascii").hex().upper()
    return ebcdic_hex.upper()


def _convert_line(line: str) -> str:
    field = _FIELD.search(line)
    name = field.group(1) if field else ""
    override = _OVERRIDES.get(name)

    def repl(match: re.Match[str]) -> str:
        if name in _RAW:
            return match.group(0)
        code = override if override is not None else match.group(2)
        return f"{match.group(1)}X'{_ascii_code(code)}'"

    return _HEX_VALUE.sub(repl, line)


def ascii_stand_in(name: str, cobol_text: str) -> str:
    """lucille cobol's stand-in *cobol_text* for member *name* with its
    header comment replaced and every ``VALUE X'..'`` re-encoded."""
    lines = cobol_text.splitlines(keepends=True)
    body = "".join(line for line in lines if not line.startswith("      *"))
    converted = "".join(_convert_line(line) for line in body.splitlines(True))
    return _HEADER.format(name=name) + converted


def expected_files() -> dict[str, str]:
    """File name -> the generated text, for every cobol stand-in."""
    return {
        path.name: ascii_stand_in(path.stem.upper(), path.read_text("utf-8"))
        for path in sorted(COBOL_SYSTEM_COPYBOOK_DIR.glob("*.cpy"))
    }


def main() -> int:
    """Rewrite the generated stand-ins; 0."""
    MOCK_SYSTEM_COPYBOOK_DIR.mkdir(parents=True, exist_ok=True)
    for name, text in expected_files().items():
        (MOCK_SYSTEM_COPYBOOK_DIR / name).write_text(text, encoding="utf-8")
        print(f"wrote {MOCK_SYSTEM_COPYBOOK_DIR / name}", file=sys.stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
