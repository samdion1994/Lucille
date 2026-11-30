"""`lu mock app init --data DIR`: real data files for the outside datasets.

Each outside dataset with no file in the inputs folder yet, and a file of
its name in one of the `--data` folders, is copied into the inputs folder
(`generate = "file"`), so the run reads the real records instead of
generated ones. The name is the dataset's, compared without case
(`PROD.CUST.MASTER`, `PROD.CNTL(MEMBER)`).

A file in EBCDIC (`lucille.core.source_io.detect_encoding`) is written as
ASCII text, byte for byte through code page 037, the way a file transfer
does: its fixed-length records stay fixed-length, and a signed DISPLAY
field then ends in `{`, A to I, `}` or J to R (run with `signs =
"mainframe"`, `jobstream.signs`). Only characters convert that way: a
record with packed or binary fields would come out wrong. A file that
holds bytes no character has (`holds_binary`) is therefore not used: the
dataset keeps its generated records and the map names the file in a note.
A packed or binary field whose bytes all happen to be characters cannot
be told from text, so the map still names every converted file.
"""

from __future__ import annotations

from pathlib import Path

from lucille.core.source_io import detect_encoding, is_ebcdic_codec

#: `AppInput.generate` of an input copied from a `--data` folder.
FROM_FILE = "file"
_EBCDIC = "cp037"


#: What `copy_real_input` did with a file.
COPIED = "copied"
CONVERTED = "converted"
REFUSED = "refused"


def is_ebcdic(data: bytes) -> bool:
    return bool(data) and is_ebcdic_codec(detect_encoding(data))


def holds_binary(data: bytes) -> bool:
    """Whether EBCDIC `data` holds a byte that is no character: a control
    code other than X'00' (LOW-VALUES padding is common in text records).
    Packed and binary fields are made of such bytes (`X'012C'`, a
    halfword count), and converting them as characters changes them."""
    return any(
        0 < ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F
        for char in set(data.decode(_EBCDIC))
    )


def as_ascii(data: bytes) -> tuple[bytes, bool]:
    """(`data` as the run reads it, whether it was converted from EBCDIC)."""
    if not is_ebcdic(data):
        return data, False
    return data.decode(_EBCDIC).encode("latin-1", errors="replace"), True


def find_data_file(folders: list[Path], dataset: str) -> Path | None:
    """The file named `dataset` (without case) in the first folder that
    has one."""
    wanted = dataset.upper()
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.name.upper() == wanted:
                return path
    return None


def copy_real_input(source: Path, inputs: Path, dataset: str) -> str:
    """Write `source` into the inputs folder as `dataset`: `COPIED` as it
    is, `CONVERTED` from EBCDIC, or `REFUSED` (nothing written) when it is
    EBCDIC with packed or binary fields (`holds_binary`)."""
    raw = source.read_bytes()
    if is_ebcdic(raw) and holds_binary(raw):
        return REFUSED
    data, converted = as_ascii(raw)
    inputs.mkdir(parents=True, exist_ok=True)
    (inputs / dataset).write_bytes(data)
    return CONVERTED if converted else COPIED
