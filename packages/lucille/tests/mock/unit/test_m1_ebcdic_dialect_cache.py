"""Unit tests for M1 EBCDIC table, dialect config, and binary cache (F47, F07, F37)."""

from __future__ import annotations

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lucille.mock.project.config import ConfigError, load_config
from lucille.mock.runtime import (
    _ebcdic,
    binary_cache,
    docker_toolchain,
    native_toolchain,
    vsam_store,
)
from lucille.mock.runtime.dialect import DialectConfig

# ---------------------------------------------------------------------------
# F47: Shared runtime/_ebcdic.py
# ---------------------------------------------------------------------------


def test_ebcdic_cp037_table_invariants_and_vsam_parity() -> None:
    table = _ebcdic.ebcdic_table("cp037")
    assert len(table) == 256
    assert len(set(table)) == 256
    assert table[0x00] == 0x00
    assert table[0xFF] == 0xFF
    assert table[ord("A")] == 0xC1
    assert table[ord("0")] == 0xF0
    assert table[ord(" ")] == 0x40
    assert table == _ebcdic.EBCDIC_TABLE
    assert table == vsam_store.EBCDIC_TABLE


@pytest.mark.parametrize(
    "codepage", ["cp037", "cp500", "cp1140", "cp273", "cp1026", "cp424", "cp875"]
)
def test_ebcdic_table_all_stdlib_ebcdic_codecs_are_256_byte_permutations(
    codepage: str,
) -> None:
    table = _ebcdic.ebcdic_table(codepage)
    assert len(table) == 256
    assert len(set(table)) == 256
    assert table[0x00] == 0x00
    assert table[0xFF] == 0xFF
    assert table[ord("A")] == 0xC1
    assert table[ord("0")] == 0xF0
    assert table[ord(" ")] == 0x40


def test_ebcdic_table_distinguishes_cp500_from_cp037_and_is_lru_cached() -> None:
    assert _ebcdic.ebcdic_order(b"A0", "cp037") == b"\xc1\xf0"
    assert _ebcdic.ebcdic_order(b"[", "cp037") == b"\xba"
    assert _ebcdic.ebcdic_order(b"[", "cp500") == b"\x4a"
    assert _ebcdic.ebcdic_order(b"!", "cp037") == b"\x5a"
    assert _ebcdic.ebcdic_order(b"!", "cp500") == b"\x4f"

    before = _ebcdic.ebcdic_table.cache_info().hits
    first = _ebcdic.ebcdic_table("cp500")
    second = _ebcdic.ebcdic_table("cp500")
    assert first is second
    assert _ebcdic.ebcdic_table.cache_info().hits >= before + 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("cp037", "cp037"),
        ("CP037", "cp037"),
        ("ibm037", "cp037"),
        ("CP500", "cp500"),
        ("cp1140", "cp1140"),
    ],
)
def test_validate_codepage_normalizes_valid_ebcdic_codecs(
    raw: str, expected: str
) -> None:
    assert _ebcdic.validate_codepage(raw) == expected


@pytest.mark.parametrize(
    "bad", ["", "   ", "utf-8", "ascii", "latin-1", "cp1252", "not-a-codec"]
)
def test_validate_codepage_rejects_invalid_or_non_ebcdic_codecs(bad: str) -> None:
    with pytest.raises(ValueError):
        _ebcdic.validate_codepage(bad)


@pytest.mark.parametrize(
    "codec_name", ["hex", "base64", "rot_13", "zlib", "bz2", "quopri", "uu"]
)
def test_validate_codepage_and_dialect_reject_non_text_stdlib_codecs(
    codec_name: str,
) -> None:
    with pytest.raises(ValueError, match="not an EBCDIC"):
        _ebcdic.validate_codepage(codec_name)
    with pytest.raises(ValueError, match="not an EBCDIC"):
        DialectConfig(codepage=codec_name)
    with pytest.raises(ValueError, match="not an EBCDIC"):
        DialectConfig.from_mapping({"codepage": codec_name})


# ---------------------------------------------------------------------------
# F07: DialectConfig arith=COMPAT and codepage wiring
# ---------------------------------------------------------------------------


def test_dialect_config_validates_codepage_and_maps_gnucobol_table(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="not an EBCDIC"):
        DialectConfig(codepage="utf-8")

    (tmp_path / "lucille.toml").write_text(
        '[mock.dialect]\ncodepage = "utf-8"\n', encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="codepage"):
        load_config(tmp_path)

    d_037 = DialectConfig.from_mapping({"collating": "EBCDIC", "codepage": "CP037"})
    assert d_037.codepage == "cp037"
    assert "-febcdic-table=default" in d_037.cobc_flags()

    d_500 = DialectConfig.from_mapping({"collating": "EBCDIC", "codepage": "cp500"})
    assert "-febcdic-table=ebcdic500_latin1" in d_500.cobc_flags()
    assert d_500.ebcdic_order(b"[") == b"\x4a"
    assert d_500.ebcdic_table() == _ebcdic.ebcdic_table("cp500")

    d_1140 = DialectConfig.from_mapping({"collating": "EBCDIC", "codepage": "cp1140"})
    assert "-febcdic-table=default" in d_1140.cobc_flags()

    d_ascii = DialectConfig.from_mapping({"collating": "ASCII", "codepage": "cp500"})
    assert not any(f.startswith("-febcdic-table=") for f in d_ascii.cobc_flags())


def test_dialect_arith_compat_never_emits_arithmetic_osvs(tmp_path: Path) -> None:
    src = tmp_path / "P.cbl"
    src.write_text("IDENTIFICATION DIVISION.\nPROGRAM-ID. P.\n", encoding="utf-8")
    for arith in ("COMPAT", "EXTEND"):
        cfg = DialectConfig.from_mapping({"arith": arith})
        assert "-farithmetic-osvs" not in cfg.cobc_flags()
        native_flags = native_toolchain._compile_flags(
            src,
            [],
            coverage=False,
            trace=False,
            debug=False,
            mainframe_signs=False,
            dialect=cfg,
        )
        docker_flags = docker_toolchain._compile_flags(
            src,
            [],
            coverage=False,
            trace=False,
            debug=False,
            mainframe_signs=False,
            dialect=cfg,
        )
        assert "-fno-arithmetic-osvs" in native_flags
        assert "-farithmetic-osvs" not in native_flags
        assert "-fno-arithmetic-osvs" in docker_flags
        assert "-farithmetic-osvs" not in docker_flags


# ---------------------------------------------------------------------------
# F37: Binary cache v2, reads_copybooks, locked eviction, cobc_version & Docker
# ---------------------------------------------------------------------------


def test_compute_cache_key_v2_folds_machine_target_and_cob_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert binary_cache.CACHE_SCHEMA_VERSION == "2"
    src = tmp_path / "A.cbl"
    src.write_text("IDENTIFICATION DIVISION.\n", encoding="utf-8")

    base = binary_cache.compute_cache_key(
        src, [], compiler_version="3.2", flags=["-free"], target="native", env={}
    )
    monkeypatch.setattr(binary_cache.platform, "machine", lambda: "arm64-fake")
    diff_arch = binary_cache.compute_cache_key(
        src, [], compiler_version="3.2", flags=["-free"], target="native", env={}
    )
    assert diff_arch != base

    diff_target = binary_cache.compute_cache_key(
        src,
        [],
        compiler_version="3.2",
        flags=["-free"],
        target="docker:img",
        env={},
    )
    assert diff_target != diff_arch

    for var in ("COB_CC", "COB_CFLAGS", "COB_LDFLAGS", "COB_LIBS"):
        diff_env = binary_cache.compute_cache_key(
            src,
            [],
            compiler_version="3.2",
            flags=["-free"],
            target="native",
            env={var: "custom"},
        )
        assert diff_env != diff_arch


@pytest.mark.parametrize(
    ("source_text", "expected"),
    [
        ("       COPY BOOK.\n", True),
        ("       01 X PIC X. COPY BOOK.\n", True),
        ('       COPY "BOOK.cpy".\n', True),
        ("       COPY 'BOOK.cpy'.\n", True),
        ('       COPY"MY-BOOK.cpy".\n', True),
        ("       COPY'MY-BOOK'.\n", True),
        ("       COPY\n         BOOK.\n", True),
        ('       DISPLAY "*>" COPY BOOK.\n', True),
        ("    A * B. COPY FOO.\n", True),
        ("   10 / 2. COPY FOO.\n", True),
        ("A     * B. COPY FOO.\n", True),
        ("      * COPY OLD.\n", False),
        ("000100* COPY OLD.\n", False),
        ("      / COPY OLD.\n", False),
        ("ABCDEF* COPY OLD.\n", False),
        ("       *> COPY OLD.\n", False),
        ("       DISPLAY 'HI' *> COPY OLD.\n", False),
        ('       DISPLAY "COPY BOOK.".\n', False),
        ("       DISPLAY 'COPY BOOK.'.\n", False),
        ("       DISPLAY 'IT''S A COPY BOOK.'.\n", False),
        ("       MOVE WS-COPY TO OUT.\n", False),
        ("       MOVE COPY-FLAG TO OUT.\n", False),
    ],
)
def test_reads_copybooks_matrix(
    tmp_path: Path, source_text: str, expected: bool
) -> None:
    src = tmp_path / "PROG.cbl"
    src.write_text(source_text, encoding="utf-8")
    assert binary_cache.reads_copybooks([src]) is expected


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b'DISPLAY "a\x0cb" COPY BOOK.\n',
        b'DISPLAY "a\x0bb" COPY BOOK.\n',
        b'DISPLAY "a\x85b" COPY BOOK.\n',
    ],
)
def test_reads_copybooks_does_not_split_on_non_crlf_linebreaks_in_literals(
    tmp_path: Path, raw_bytes: bytes
) -> None:
    src = tmp_path / "NL.cbl"
    src.write_bytes(raw_bytes)
    assert binary_cache.reads_copybooks([src]) is True


def test_store_binary_rejects_empty_and_keep_key_survives_equal_mtime(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    assert binary_cache.store_binary("k0", empty, cache_dir=cache_dir) is None

    b1 = tmp_path / "b1"
    b2 = tmp_path / "b2"
    b1.write_bytes(b"bin1")
    b2.write_bytes(b"bin2")

    p1 = binary_cache.store_binary("k1", b1, cache_dir=cache_dir, max_entries=1)
    assert p1 is not None
    # Force identical mtime on k1 and k2 while keeping k2
    p2 = binary_cache.store_binary("k2", b2, cache_dir=cache_dir, max_entries=2)
    assert p2 is not None
    os.utime(p1, (1000.0, 1000.0))
    os.utime(p2, (1000.0, 1000.0))
    binary_cache._evict_oldest(cache_dir, 1, keep_key="k2")
    assert (cache_dir / "k2").exists()
    assert not (cache_dir / "k1").exists()


def test_store_binary_concurrent_eviction_stays_bounded(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    src_bin = tmp_path / "prog"
    src_bin.write_bytes(b"ELF-PAYLOAD-12345")

    def worker(idx: int) -> None:
        for sub in range(4):
            binary_cache.store_binary(
                f"key-{idx}-{sub}",
                src_bin,
                cache_dir=cache_dir,
                max_entries=4,
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))

    slots = [
        p for p in cache_dir.iterdir() if p.is_dir() and not p.name.startswith(".")
    ]
    assert len(slots) <= 4
    for slot in slots:
        bin_file = slot / binary_cache._BIN_NAME
        assert bin_file.read_bytes() == b"ELF-PAYLOAD-12345"


def test_native_cobc_version_uses_and_invalidates_version_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "gc"
    cobc = home / "bin" / f"cobc{native_toolchain._EXE}"
    cobc.parent.mkdir(parents=True)
    cobc.write_bytes(b"cobc-v1")

    monkeypatch.setattr(native_toolchain, "_require_home", lambda: home)
    monkeypatch.setattr(native_toolchain, "_env", lambda _h: dict(os.environ))
    native_toolchain._VERSION_CACHE.clear()
    native_toolchain._VERSION_FAILURES.clear()

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "cobc (GnuCOBOL) 3.2.0\n", "")

    monkeypatch.setattr(native_toolchain.subprocess, "run", fake_run)
    assert native_toolchain.cobc_version() == "cobc (GnuCOBOL) 3.2.0"
    assert native_toolchain.cobc_version() == "cobc (GnuCOBOL) 3.2.0"
    assert len(calls) == 1

    # Reinstall / modify cobc -> different size invalidates cache
    cobc.write_bytes(b"cobc-v2-longer")
    assert native_toolchain.cobc_version() == "cobc (GnuCOBOL) 3.2.0"
    assert len(calls) == 2

    # Failure does not pollute _VERSION_CACHE
    cobc.write_bytes(b"cobc-v3-even-longer")
    monkeypatch.setattr(
        native_toolchain.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, "", "boom"),
    )
    with pytest.raises(native_toolchain.ToolchainNotAvailableError):
        native_toolchain.cobc_version()
    assert native_toolchain._cobc_cache_key(cobc) not in native_toolchain._VERSION_CACHE

    # Whitespace-only stdout on exit 0 returns "unknown" without poisoning cache
    cobc.write_bytes(b"cobc-v4-whitespace-test")
    monkeypatch.setattr(
        native_toolchain.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, "   \n\t\n", ""),
    )
    assert native_toolchain.cobc_version() == "unknown"
    assert native_toolchain._cobc_cache_key(cobc) not in native_toolchain._VERSION_CACHE


def test_docker_compile_source_uses_binary_cache_and_isolates_from_native(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    sb1 = work / "lucille-mock-1"
    sb2 = work / "lucille-mock-2"
    sb1.mkdir(parents=True)
    sb2.mkdir(parents=True)
    code = "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PROG.\n"
    src1 = sb1 / "PROG.cbl"
    src2 = sb2 / "PROG.cbl"
    src1.write_text(code, encoding="utf-8")
    src2.write_text(code, encoding="utf-8")

    cache_dir = tmp_path / "cache"
    monkeypatch.setenv(binary_cache.CACHE_DIR_ENV, str(cache_dir))
    monkeypatch.delenv(binary_cache.NO_CACHE_ENV, raising=False)
    monkeypatch.setattr(docker_toolchain, "WORK_ROOT", work)
    monkeypatch.setattr(docker_toolchain, "_docker_program", lambda: "docker")

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        target_name = cmd[-1].rsplit("/", 1)[-1]
        sandbox_name = cmd[cmd.index("-w") + 1].rsplit("/", 1)[-1]
        (work / sandbox_name / target_name).write_bytes(b"DOCKER-ELF")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(docker_toolchain.subprocess, "run", fake_run)

    # Miss then hit
    r1 = docker_toolchain.compile_source(src1)
    assert r1.success and not r1.cached
    assert len(calls) == 1

    # Host COB_CFLAGS change must NOT bust Docker cache
    monkeypatch.setenv("COB_CFLAGS", "-O3 -custom")
    r2 = docker_toolchain.compile_source(src2)
    assert r2.success and r2.cached
    assert len(calls) == 1
    assert (sb2 / "PROG").read_bytes() == b"DOCKER-ELF"

    # Changing IMAGE busts Docker cache
    monkeypatch.setattr(docker_toolchain, "IMAGE", "lucille-gnucobol:deadbeef")
    r3 = docker_toolchain.compile_source(src2)
    assert r3.success and not r3.cached
    assert len(calls) == 2

    # Bypass on coverage, debug, NO_CACHE, and COPY
    assert not docker_toolchain.compile_source(src2, coverage=True).cached
    assert not docker_toolchain.compile_source(src2, debug=True).cached
    monkeypatch.setenv(binary_cache.NO_CACHE_ENV, "1")
    assert not docker_toolchain.compile_source(src2).cached
    monkeypatch.delenv(binary_cache.NO_CACHE_ENV)
    copy_src = sb2 / "COPYP.cbl"
    copy_src.write_text(code + "       01 X PIC X. COPY FOO.\n", encoding="utf-8")
    assert not docker_toolchain.compile_source(copy_src).cached
    assert not docker_toolchain.compile_source(copy_src).cached
