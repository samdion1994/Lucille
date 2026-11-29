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
record with packed or binary fields comes out wrong, and the map says so
in a note for every converted file so it is not taken on trust.
"""

from __future__ import annotations

from pathlib import Path

from lucille.core.source_io import detect_encoding, is_ebcdic_codec

#: `AppInput.generate` of an input copied from a `--data` folder.
FROM_FILE = "file"
_EBCDIC = "cp037"


def as_ascii(data: bytes) -> tuple[bytes, bool]:
    """(`data` as the run reads it, whether it was converted from EBCDIC)."""
    if not data or not is_ebcdic_codec(detect_encoding(data)):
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


def copy_real_input(source: Path, inputs: Path, dataset: str) -> bool:
    """Write `source` into the inputs folder as `dataset`; whether it was
    converted from EBCDIC."""
    data, converted = as_ascii(source.read_bytes())
    inputs.mkdir(parents=True, exist_ok=True)
    (inputs / dataset).write_bytes(data)
    return converted
