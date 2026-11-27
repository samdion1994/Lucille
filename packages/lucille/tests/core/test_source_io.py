"""lucille.core.source_io: the one decoding policy for source members."""

from __future__ import annotations

import ast
import errno
import re
from pathlib import Path

import pytest

from lucille.core.source_io import (
    DETECT_PREFIX_BYTES,
    SourceDecodeError,
    decode_bytes,
    decode_source,
    detect_encoding,
    detect_file_encoding,
    is_ebcdic_codec,
    read_source,
)

COBOL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. HELLO.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-NAME PIC X(10) VALUE 'CAFE'.\n"
)


def _write(tmp_path: Path, data: bytes, name: str = "m.cbl") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


class TestDetectionOrder:
    def test_utf8(self, tmp_path: Path) -> None:
        text = COBOL.replace("CAFE", "CAFÉ")
        path = _write(tmp_path, text.encode("utf-8"))
        assert detect_encoding(path.read_bytes()) == "utf-8"
        assert read_source(path) == text

    def test_utf8_sig_drops_the_bom(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"\xef\xbb\xbf" + COBOL.encode())
        assert detect_encoding(path.read_bytes()) == "utf-8-sig"
        assert read_source(path) == COBOL

    def test_utf16_with_bom(self, tmp_path: Path) -> None:
        path = _write(tmp_path, COBOL.encode("utf-16"))
        assert detect_encoding(path.read_bytes()) == "utf-16"
        assert read_source(path) == COBOL

    def test_cp1252_ellipsis_is_not_nel(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"//J JOB\n//S1 EXEC PGM=X,PARM='WAIT\x85DONE'\n")
        assert detect_encoding(path.read_bytes()) == "cp1252"
        assert "WAIT…DONE" in read_source(path)

    def test_undefined_cp1252_byte_falls_back_to_latin1(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"//J JOB \x81\n")
        assert detect_encoding(path.read_bytes()) == "latin-1"
        assert read_source(path) == "//J JOB \x81\n"

    def test_ebcdic_cp037(self, tmp_path: Path) -> None:
        path = _write(tmp_path, COBOL.replace("\n", "\x85").encode("cp037"))
        assert detect_encoding(path.read_bytes()) == "cp037"
        assert read_source(path) == COBOL

    def test_empty_file_is_utf8(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"")
        assert detect_encoding(b"") == "utf-8"
        assert read_source(path) == ""


class TestPastTheSample:
    """The sample is the first 64 KB; a later byte still decides the codec."""

    def test_cp1252_byte_after_the_sample(self, tmp_path: Path) -> None:
        line = b"      * COMMENT LINE\n"
        body = line * (DETECT_PREFIX_BYTES // len(line) + 1) + b"      * CAF\xc9\n"
        path = _write(tmp_path, body)
        warnings: list[str] = []
        text = read_source(path, warnings=warnings)
        assert text.endswith("CAF\xc9\n")
        assert warnings == []

    def test_undefined_cp1252_byte_after_the_sample(self, tmp_path: Path) -> None:
        line = b"      * CAF\xc9\n"
        body = line * (DETECT_PREFIX_BYTES // len(line) + 1) + b"\x81\n"
        path = _write(tmp_path, body)
        assert read_source(path).endswith("\x81\n")


class TestDetectFileEncoding:
    """The streaming twin of decode_source's choice."""

    def test_sample_decides_a_clean_file(self, tmp_path: Path) -> None:
        assert detect_file_encoding(_write(tmp_path, COBOL.encode())) == "utf-8"

    def test_ebcdic(self, tmp_path: Path) -> None:
        data = COBOL.replace("\n", "\x85").encode("cp037")
        assert detect_file_encoding(_write(tmp_path, data)) == "cp037"

    def test_cp1252_byte_after_the_sample(self, tmp_path: Path) -> None:
        line = b"      * COMMENT LINE\n"
        body = line * (DETECT_PREFIX_BYTES // len(line) + 1) + b"      * CAF\xc9\n"
        assert detect_file_encoding(_write(tmp_path, body)) == "cp1252"

    def test_undefined_cp1252_byte_after_the_sample(self, tmp_path: Path) -> None:
        line = b"      * CAF\xc9\n"
        body = line * (DETECT_PREFIX_BYTES // len(line) + 1) + b"\x81\n"
        assert detect_file_encoding(_write(tmp_path, body)) == "latin-1"


class TestNormalisation:
    def test_crlf_and_lone_cr_become_lf(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"A\r\nB\rC\n")
        assert read_source(path) == "A\nB\nC\n"

    def test_unseparated_ebcdic_records_are_framed(self) -> None:
        records = ["       01 A PIC X.".ljust(80), "       01 B PIC X.".ljust(80)]
        text = decode_source("".join(records).encode("cp037"), encoding="cp037")
        assert text == "\n".join(records)

    def test_unframeable_ebcdic_warns(self) -> None:
        warnings: list[str] = []
        decode_bytes(("X" * 81).encode("cp037"), "cp037", warnings=warnings)
        assert "no record separators" in warnings[0]


class TestOptions:
    def test_explicit_encoding_skips_detection(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "ÄÖ\n".encode("cp500"))
        assert read_source(path, encoding="cp500") == "ÄÖ\n"

    def test_auto_detects(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"A\n")
        assert read_source(path, encoding="auto") == "A\n"

    def test_unknown_encoding_raises(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"A\n")
        with pytest.raises(SourceDecodeError, match="unknown encoding"):
            read_source(path, encoding="no-such-codec")

    def test_replace_warns_with_hint(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"A\xff\n")
        warnings: list[str] = []
        text = read_source(path, encoding="utf-8", warnings=warnings, hint="Use X")
        assert text == "A�\n"
        assert "1 byte(s)" in warnings[0]
        assert "Use X explicitly" in warnings[0]

    def test_strict_raises_with_offset(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"AB\xff\n")
        with pytest.raises(SourceDecodeError, match="offset 2") as info:
            read_source(path, encoding="utf-8", errors="strict")
        assert info.value.path == str(path)

    def test_strict_unknown_codec_in_decode_bytes(self) -> None:
        with pytest.raises(SourceDecodeError, match="Unknown encoding"):
            decode_bytes(b"A", "no-such-codec", errors="strict")

    def test_replace_unknown_codec_reads_ascii(self) -> None:
        assert decode_bytes(b"A", "no-such-codec") == "A"

    def test_unknown_errors_handler(self) -> None:
        with pytest.raises(ValueError, match="errors handler"):
            decode_bytes(b"A", "utf-8", errors="no-such-handler")

    def test_other_handlers_pass_through_without_a_warning(self) -> None:
        warnings: list[str] = []
        text = decode_bytes(b"A\xffB", "utf-8", errors="ignore", warnings=warnings)
        assert text == "AB"
        assert warnings == []

    def test_max_bytes_refuses_a_large_file(self, tmp_path: Path) -> None:
        path = _write(tmp_path, b"x" * 101)
        with pytest.raises(OSError) as info:
            read_source(path, max_bytes=100)
        assert info.value.errno == errno.EFBIG
        assert read_source(_write(tmp_path, b"x" * 100, "ok"), max_bytes=100)

    def test_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            read_source(tmp_path / "missing.cbl")

    def test_is_ebcdic_codec(self) -> None:
        assert is_ebcdic_codec("cp500")
        assert not is_ebcdic_codec("utf-8")
        assert not is_ebcdic_codec("no-such-codec")


#: A read_text() call that names no encoding: the platform's locale decides
#: what it reads (cp1252 on Windows, UTF-8 elsewhere).
_BARE_READ_TEXT = re.compile(r"\.read_text\(\s*(?:errors\s*=[^)]*)?\)")


def test_no_read_text_without_an_encoding() -> None:
    src = Path(__file__).resolve().parents[2] / "src" / "lucille"
    offenders = [
        f"{path.relative_to(src)}:{number}"
        for path in sorted(src.rglob("*.py"))
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        )
        if _BARE_READ_TEXT.search(line)
    ]
    assert offenders == [], (
        "read_text() without an encoding: use lucille.core.source_io.read_source "
        "for a source member, encoding='utf-8' for JSON / config / reports"
    )


#: A text-mode open() mode string (no "b").
_TEXT_MODE = re.compile(r"[rwax+t]+")


def _unencoded_text_io(tree: ast.AST) -> list[tuple[int, str]]:
    """``Path.read_text`` / ``Path.write_text`` / text-mode ``open`` calls
    that name no encoding, as (line, call). The AST catches what a line
    regex cannot: a call split over lines, or ``write_text`` with content."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        keywords = {k.arg for k in node.keywords}
        if "encoding" in keywords or None in keywords:  # **kwargs: can't tell
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ("read_text", "write_text"):
            # read_text(encoding, errors) / write_text(data, encoding, ...)
            if len(node.args) < (1 if func.attr == "read_text" else 2):
                found.append((node.lineno, func.attr))
        elif isinstance(func, ast.Name) and func.id == "open":
            mode: object = "r"
            if len(node.args) > 1:
                mode = getattr(node.args[1], "value", None)
            for k in node.keywords:
                if k.arg == "mode":
                    mode = getattr(k.value, "value", None)
            if isinstance(mode, str) and "b" not in mode and len(node.args) < 4:
                found.append((node.lineno, "open"))
        elif isinstance(func, ast.Attribute) and func.attr == "open":
            # Path.open(mode), io.open / codecs.open(file, mode): a mode-like
            # string constant among the arguments, or mode=
            modes = [getattr(a, "value", None) for a in node.args[:2]]
            modes += [
                getattr(k.value, "value", None)
                for k in node.keywords
                if k.arg == "mode"
            ]
            if any(isinstance(m, str) and _TEXT_MODE.fullmatch(m) for m in modes):
                found.append((node.lineno, "open"))
    return found


def test_no_text_file_io_without_an_encoding() -> None:
    """Issue #412: a file written in the locale encoding (cp1252 on Windows)
    and read back as UTF-8 crashed on a user name like ``José``."""
    src = Path(__file__).resolve().parents[2] / "src" / "lucille"
    offenders = [
        f"{path.relative_to(src)}:{line} {call}"
        for path in sorted(src.rglob("*.py"))
        for line, call in _unencoded_text_io(
            ast.parse(path.read_text(encoding="utf-8"))
        )
    ]
    assert offenders == [], (
        "text file I/O without an encoding: name one (encoding='utf-8' for "
        "files lucille writes and reads back)"
    )


def test_unencoded_text_io_finds_each_form() -> None:
    tree = ast.parse(
        "p.write_text(s)\n"
        "p.write_text(\n    s,\n)\n"
        "p.read_text()\n"
        "open(f, 'w')\n"
        "open(f)\n"
        "p.write_text(s, encoding='utf-8')\n"
        "p.write_text(s, 'utf-8')\n"
        "p.read_text('utf-8')\n"
        "open(f, 'rb')\n"
        "open(f, encoding='utf-8')\n"
        "p.write_text(s, **kw)\n"
        "path.open('w')\n"
        "io.open(f, 'r')\n"
        "path.open('rb')\n"
        "path.open('w', encoding='utf-8')\n"
        "webbrowser.open(url)\n"
    )
    assert _unencoded_text_io(tree) == [
        (1, "write_text"),
        (2, "write_text"),
        (5, "read_text"),
        (6, "open"),
        (7, "open"),
        (14, "open"),
        (15, "open"),
    ]
