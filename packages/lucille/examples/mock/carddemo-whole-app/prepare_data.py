"""Turn CardDemo's shipped sample data into the inputs `lu mock app run` reads.

Usage: python prepare_data.py CARDDEMO_APP_DIR INPUTS_DIR

Writes one file per dataset name into INPUTS_DIR, one record per line:

* the ASCII sample files (app/data/ASCII), padded to the record length;
* two files that ship in EBCDIC only (app/data/EBCDIC), decoded as cp037;
* the IDCAMS control card CNTL(REPROCT) from app/ctl;
* DATEPARM, the date range the transaction report reads.

CardDemo's ASCII files keep mainframe sign characters in their signed fields
(`{` and A to I for a positive last digit, `}` and J to R for a negative one).
GnuCOBOL on an ASCII machine does not read those, so the last byte of each
signed field is rewritten to GnuCOBOL's own form.
"""

from __future__ import annotations

import sys
from pathlib import Path

PREFIX = "AWS.M2.CARDDEMO."

# dataset suffix -> (ASCII sample file, record length, offsets of sign bytes)
ASCII_FILES: dict[str, tuple[str, int, tuple[int, ...]]] = {
    "ACCTDATA.PS": ("acctdata.txt", 300, (23, 35, 47, 89, 101)),
    "CARDDATA.PS": ("carddata.txt", 150, ()),
    "CARDXREF.PS": ("cardxref.txt", 50, ()),
    "CARDXREF.VSAM.AIX.PATH": ("cardxref.txt", 50, ()),
    "CUSTDATA.PS": ("custdata.txt", 500, ()),
    "DALYTRAN.PS": ("dailytran.txt", 350, (142,)),
    "DISCGRP.PS": ("discgrp.txt", 50, (21,)),
    "TCATBALF.PS": ("tcatbal.txt", 50, (27,)),
    "TRANCATG.PS": ("trancatg.txt", 60, ()),
    "TRANTYPE.PS": ("trantype.txt", 60, ()),
}
# dataset suffix -> (record length, offsets of sign bytes)
EBCDIC_FILES: dict[str, tuple[int, tuple[int, ...]]] = {
    "DALYTRAN.PS.INIT": (350, (142,)),
    "USRSEC.PS": (80, ()),
}
DATE_RANGE = "2022-01-01 2099-12-31"

POSITIVE = {"{": "0", **{chr(ord("A") + i): str(i + 1) for i in range(9)}}
NEGATIVE = {"}": "p", **{chr(ord("J") + i): chr(ord("q") + i) for i in range(9)}}


def _fix_signs(record: str, offsets: tuple[int, ...]) -> str:
    chars = list(record)
    for at in offsets:
        chars[at] = POSITIVE.get(chars[at], NEGATIVE.get(chars[at], chars[at]))
    return "".join(chars)


def _records(text: str, length: int, offsets: tuple[int, ...]) -> str:
    lines = (line for line in text.splitlines() if line.strip())
    return "".join(
        _fix_signs(line[:length].ljust(length), offsets) + "\n" for line in lines
    )


def main(app: Path, inputs: Path) -> None:
    inputs.mkdir(parents=True, exist_ok=True)
    for suffix, (name, length, offsets) in ASCII_FILES.items():
        text = (app / "data" / "ASCII" / name).read_text(encoding="latin-1")
        (inputs / (PREFIX + suffix)).write_text(_records(text, length, offsets))
    for suffix, (length, offsets) in EBCDIC_FILES.items():
        raw = (app / "data" / "EBCDIC" / (PREFIX + suffix)).read_bytes()
        text = raw.decode("cp037")
        lines = "\n".join(
            text[at : at + length] for at in range(0, len(text), length)
        )
        (inputs / (PREFIX + suffix)).write_text(_records(lines, length, offsets))
    card = (app / "ctl" / "REPROCT.ctl").read_text()
    (inputs / (PREFIX + "CNTL(REPROCT)")).write_text(_records(card, 80, ()))
    (inputs / (PREFIX + "DATEPARM")).write_text(DATE_RANGE.ljust(80) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]))
