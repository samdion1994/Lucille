"""Failure-mode and fault-injection tests for ``lucille.core`` and public parsers.

Covers malformed/corrupted config files, adversarial inputs (binary garbage,
NUL bytes, invalid UTF-8/EBCDIC/Latin-1 sequences, extremely long lines, empty
files), broken filesystem conditions (missing paths, broken symlinks, symlink
loops, unreadable files, simulated ``ENOSPC`` and ``PermissionError``),
preprocessor faults, output/atomic-write error paths, and public parser entry
points.
"""

from __future__ import annotations

import errno
import io
import os
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.asm import ParseError as AsmParseError
from lucille.asm import parse_hlasm
from lucille.cobol import (
    CobolParser,
    ErrorRecoveryMode,
    expand_copybooks,
    parse_cobol,
)
from lucille.cobol import ParseError as CobolParseError
from lucille.core import atomic_write, config, preprocessors, source_io, wrappers
from lucille.core.discovery import iter_sources
from lucille.core.output import Format, emit, render
from lucille.core.output.sarif import SarifNotification, SarifResult, sarif_log
from lucille.defs import (
    detect_definition_kind,
    parse_acb,
    parse_bms,
    parse_csd,
    parse_dbd,
    parse_ddl,
    parse_definitions,
    parse_mfs,
    parse_psb,
)
from lucille.jcl import (
    JCLParseError,
    parse_deck,
    parse_jcl,
    parse_jcl_recovering,
)
from lucille.pl1 import ParseError as Pl1ParseError
from lucille.pl1 import parse_pl1

_POSIX_NON_ROOT = sys.platform != "win32" and os.geteuid() != 0


def _make_symlink(
    link: Path, target: Path, *, target_is_directory: bool = False
) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")


@pytest.fixture(autouse=True)
def _clean_preprocessor_caches(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(preprocessors.DISABLE_ENV, raising=False)
    preprocessors.clear_caches()
    yield
    preprocessors.clear_caches()


# ---------------------------------------------------------------------------
# 1. Config loading, migration, and wrapper validation
# ---------------------------------------------------------------------------


class TestConfigFailureModes:
    @pytest.mark.parametrize(
        "payload",
        [
            b"[cobol.project\n",
            b'[cobol.project]\ncopybook_path = ["unterminated\n',
            b"[cobol]\na = 1\na = 2\n",
            b"not valid toml = = =\n",
            b"\x00\x01\x02\x03\xfe\xff\x00",
            b"[cobol]\nname = '\xff\xfe'\n",
            b"[cobol]\nkey = 'a\x00b'\n",
        ],
        ids=[
            "truncated-header",
            "truncated-array",
            "duplicate-key",
            "syntax-error",
            "binary-garbage",
            "invalid-utf8",
            "embedded-nul",
        ],
    )
    def test_malformed_lucille_toml_raises_config_error(
        self, tmp_path: Path, payload: bytes
    ) -> None:
        cfg = tmp_path / "lucille.toml"
        cfg.write_bytes(payload)
        assert config.find_config(tmp_path) == cfg
        with pytest.raises(config.ConfigError, match="lucille.toml"):
            config.load_config(tmp_path)

    def test_missing_directory_and_broken_symlink_config_handling(
        self, tmp_path: Path
    ) -> None:
        # A directory named lucille.toml is not a file: find_config skips it
        # and finds a valid config in the parent directory.
        parent_cfg = tmp_path / "lucille.toml"
        parent_cfg.write_text("[mock]\nseed = 9\n", encoding="utf-8")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "lucille.toml").mkdir()
        assert config.find_config(sub) == parent_cfg

        # A broken symlink named lucille.toml is skipped by find_config, and
        # read_config raises ConfigError on missing / directory / broken link.
        sub2 = tmp_path / "sub2"
        sub2.mkdir()
        broken = sub2 / "lucille.toml"
        _make_symlink(broken, sub2 / "missing.toml")
        assert config.find_config(sub2) == parent_cfg

        for bad in (tmp_path / "absent.toml", sub / "lucille.toml", broken):
            with pytest.raises(config.ConfigError):
                config.read_config(bad)

    @pytest.mark.skipif(not _POSIX_NON_ROOT, reason="requires POSIX non-root modes")
    def test_unreadable_lucille_toml_raises_config_error(self, tmp_path: Path) -> None:
        cfg = tmp_path / "lucille.toml"
        cfg.write_text("[mock]\nseed = 1\n", encoding="utf-8")
        cfg.chmod(0)
        try:
            assert config.find_config(tmp_path) == cfg
            with pytest.raises(config.ConfigError, match="lucille.toml"):
                config.load_config(tmp_path)
        finally:
            cfg.chmod(0o644)

    @pytest.mark.parametrize(
        "bad_value",
        ['"not-a-table"', "42", "true", "[1, 2, 3]"],
        ids=["str", "int", "bool", "list"],
    )
    def test_invalid_table_types_raise_config_error(
        self, tmp_path: Path, bad_value: str
    ) -> None:
        cfg = tmp_path / "lucille.toml"
        cfg.write_text(f"cobol = {bad_value}\n", encoding="utf-8")
        pf = config.read_config(cfg)
        with pytest.raises(config.ConfigError, match=r"\[cobol\] must be a table"):
            pf.table("cobol")
        with pytest.raises(config.ConfigError, match=r"\[cobol\] must be a table"):
            pf.table("cobol", "project")

        pyp = tmp_path / "pyproject.toml"
        pyp.write_text(f"[tool]\nlucille = {bad_value}\n", encoding="utf-8")
        with pytest.raises(
            config.ConfigError, match=r"\[tool\.lucille\] must be a table"
        ):
            config.read_config(pyp)

    def test_pyproject_binary_garbage_walked_past_unless_lucille_present(
        self, tmp_path: Path
    ) -> None:
        pyp = tmp_path / "pyproject.toml"
        pyp.write_bytes(b"\x00\x01\x02\xff\xfeRANDOM_BINARY_GARBAGE")
        assert config.find_config(tmp_path) is None

        pyp.write_bytes(b"[tool.lucille]\n\x00\xffbad")
        with pytest.raises(config.ConfigError):
            config.find_config(tmp_path)

    @pytest.mark.parametrize(
        "toml_text",
        [
            'wrappers = "nope"\n',
            '[wrappers]\nDBIO = "not-a-table"\n',
            '[wrappers.DBIO]\nwraps = "unknown"\n',
            '[wrappers.DBIO]\nwraps = "dli"\nextra_key = 1\n',
            '[wrappers.DBIO]\nwraps = "dli"\nfunction_arg = true\n',
            '[wrappers.DBIO]\nwraps = "dli"\nfunction_arg = 0\n',
            '[wrappers.DBIO]\nwraps = "dli"\nfunction_arg = 1\npcb_arg = 1\n',
            '[wrappers.DBIO]\nwraps = "dli"\nfunction = "GU"\nfunction_arg = 1\n',
            '[wrappers.DBIO]\nwraps = "dli"\nsegments = ["CUST"]\nssa_arg = 4\n',
            '[wrappers.DBIO]\nwraps = "dli"\nsegments = ["TOOLONGSEGMENT"]\n',
            '[wrappers.DBIO]\nwraps = "dli"\n[wrappers.dbio]\nwraps = "dli"\n',
        ],
        ids=[
            "wrappers-not-table",
            "entry-not-table",
            "unknown-kind",
            "unknown-key",
            "bool-arg-pos",
            "zero-arg-pos",
            "colliding-args",
            "both-function-and-arg",
            "both-segments-and-ssa",
            "segment-too-long",
            "duplicate-case-insensitive",
        ],
    )
    def test_invalid_wrapper_configs_raise_config_error(
        self, tmp_path: Path, toml_text: str
    ) -> None:
        (tmp_path / "lucille.toml").write_text(toml_text, encoding="utf-8")
        with pytest.raises(config.ConfigError):
            wrappers.load_wrappers(tmp_path)

    @pytest.mark.parametrize(
        "yaml_bytes",
        [
            b"- item1\n- item2\n",
            b"project: 123\n",
            b"mockymock: [1, 2]\n",
            b"project:\n\tbad_tab: 1\n",
            b"project: {unterminated\n",
            b"a: 1\na: 2\n",
            b"\xff\xfe\x00\x01",
        ],
        ids=[
            "top-level-list",
            "project-not-mapping",
            "mockymock-not-mapping",
            "tab-indent",
            "truncated-flow",
            "duplicate-key",
            "binary-invalid-utf8",
        ],
    )
    def test_migrate_command_rejects_corrupted_legacy_yaml(
        self,
        tmp_path: Path,
        yaml_bytes: bytes,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (tmp_path / "cobol.yml").write_bytes(yaml_bytes)
        rc = config.migrate_command([str(tmp_path), "--dry-run"])
        assert rc == 2
        assert capsys.readouterr().err

    def test_migrate_command_handles_enospc_and_permission_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (tmp_path / "mockymock.toml").write_text("seed = 7\n", encoding="utf-8")

        def disk_full(self: Path, *_args: Any, **_kwargs: Any) -> int:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        monkeypatch.setattr(Path, "write_text", disk_full)
        assert config.migrate_command([str(tmp_path)]) == 2
        assert "error:" in capsys.readouterr().err

        def denied(self: Path, *_args: Any, **_kwargs: Any) -> int:
            raise PermissionError(errno.EACCES, "Permission denied")

        monkeypatch.setattr(Path, "write_text", denied)
        assert config.migrate_command([str(tmp_path)]) == 2
        assert "Permission denied" in capsys.readouterr().err

    def test_migrate_command_refuses_dangling_lucille_toml_symlink(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (tmp_path / "mockymock.toml").write_text("seed = 7\n", encoding="utf-8")
        _make_symlink(tmp_path / "lucille.toml", tmp_path / "target_missing.toml")
        assert config.migrate_command([str(tmp_path)]) == 2
        assert "already exists" in capsys.readouterr().err

    def test_dump_toml_control_chars_and_special_floats_roundtrip(self) -> None:
        data = {"": 1, "ctrl": "a\rb\n\t\x00\x1f\x7f", "inf": float("inf")}
        dumped = config.dump_toml(data)
        assert tomllib.loads(dumped) == data

    def test_find_config_symlink_loop_does_not_crash(self, tmp_path: Path) -> None:
        loop_a = tmp_path / "loop_a"
        loop_b = tmp_path / "loop_b"
        _make_symlink(loop_a, loop_b)
        _make_symlink(loop_b, loop_a)
        assert config.find_config(loop_a) is None


# ---------------------------------------------------------------------------
# 2. File discovery under broken filesystem conditions
# ---------------------------------------------------------------------------


class TestDiscoveryFailureModes:
    def test_broken_symlinks_and_missing_paths_do_not_crash_discovery(
        self, tmp_path: Path
    ) -> None:
        good = tmp_path / "good.cbl"
        good.write_text("x", encoding="utf-8")
        broken = tmp_path / "broken.cbl"
        _make_symlink(broken, tmp_path / "does_not_exist.cbl")
        dir_a = tmp_path / "dir_a"
        dir_b = tmp_path / "dir_b"
        _make_symlink(dir_a, dir_b, target_is_directory=True)
        _make_symlink(dir_b, dir_a, target_is_directory=True)

        missing = tmp_path / "no_such_file.cbl"
        found = iter_sources([tmp_path, missing], suffixes=[".cbl"])
        names = [p.name for p in found]
        assert "good.cbl" in names
        assert "no_such_file.cbl" in names

    @pytest.mark.skipif(not _POSIX_NON_ROOT, reason="requires POSIX non-root modes")
    def test_unreadable_subdirectory_does_not_abort_discovery(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "ok").mkdir()
        (tmp_path / "ok" / "a.cbl").write_text("x", encoding="utf-8")
        locked = tmp_path / "locked"
        locked.mkdir()
        (locked / "secret.cbl").write_text("x", encoding="utf-8")
        locked.chmod(0)
        try:
            found = iter_sources([tmp_path], suffixes=[".cbl"])
            assert [p.relative_to(tmp_path).as_posix() for p in found] == ["ok/a.cbl"]
        finally:
            locked.chmod(0o755)

    def test_resolve_permission_error_falls_back_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "a.cbl").write_text("x", encoding="utf-8")
        (tmp_path / "b.cbl").write_text("y", encoding="utf-8")
        real_resolve = Path.resolve

        def flaky_resolve(self: Path, strict: bool = False) -> Path:
            if self.name == "a.cbl":
                raise PermissionError(errno.EACCES, "Permission denied")
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", flaky_resolve)
        found = iter_sources([tmp_path], suffixes=[".cbl"])
        assert [p.name for p in found] == ["a.cbl", "b.cbl"]


# ---------------------------------------------------------------------------
# 3. Encoding / decoding & source I/O fault injection
# ---------------------------------------------------------------------------


class TestSourceIOFailureModes:
    @pytest.mark.parametrize(
        "raw",
        [
            b"",
            b"\x00" * 128,
            b"       IDENTIFICATION DIVISION.\x00\n",
            bytes(range(256)),
            b"\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\xff\xfe\xfd",
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
            b"\xef\xbb\xbf",
            b"\xef\xbb\xbf\xff\xfe\x80",
            b"\xff\xfe",
            b"\xfe\xff",
            b"\xff\xfeA\x00B",
            b"\xc0\xaf\xe0\x80\xaf\xed\xa0\x80",
            b"\x81\x8d\x8f\x90\x9d\n",
            b"A" * 100_000,
        ],
        ids=[
            "empty",
            "all-nuls",
            "embedded-nul",
            "all-256-bytes",
            "elf-header",
            "png-header",
            "utf8-bom-only",
            "utf8-bom-plus-invalid",
            "utf16le-bom-only",
            "utf16be-bom-only",
            "utf16le-odd-tail",
            "invalid-utf8-overlong-surrogate",
            "cp1252-undefined-bytes",
            "long-line-100kb",
        ],
    )
    def test_corrupted_bytes_decode_deterministically_without_crash(
        self, tmp_path: Path, raw: bytes
    ) -> None:
        path = tmp_path / "sample.cbl"
        path.write_bytes(raw)
        enc1 = source_io.detect_encoding(raw)
        enc2 = source_io.detect_encoding(raw)
        assert enc1 == enc2

        file_enc = source_io.detect_file_encoding(path)
        assert isinstance(file_enc, str) and file_enc

        text1 = source_io.decode_source(raw)
        text2 = source_io.read_source(path)
        assert text1 == text2
        assert "\r" not in text1

    @pytest.mark.parametrize(
        ("raw", "codec"),
        [
            (b"\xc3", "utf-8"),
            (b"abc\x80def", "utf-8"),
            (b"\xed\xa0\x80", "utf-8"),
            (b"\xef\xbb\xbf\xff\xfe", "utf-8-sig"),
            (b"\xff\xfeA\x00B", "utf-16"),
            (b"\x81", "cp1252"),
        ],
        ids=[
            "truncated-utf8",
            "lone-continuation",
            "utf8-surrogate",
            "utf8-bom-bad-tail",
            "utf16-odd-byte",
            "cp1252-undefined",
        ],
    )
    def test_strict_decode_raises_source_decode_error(
        self, raw: bytes, codec: str
    ) -> None:
        with pytest.raises(source_io.SourceDecodeError):
            source_io.decode_source(raw, encoding=codec, errors="strict")

        warnings: list[str] = []
        replaced = source_io.decode_source(
            raw, encoding=codec, errors="replace", warnings=warnings
        )
        assert "\ufffd" in replaced
        assert len(warnings) == 1

    def test_unframeable_ebcdic_emits_warning_and_framed_splits_80_cols(self) -> None:
        warnings: list[str] = []
        raw = ("X" * 161).encode("cp037")
        text = source_io.decode_source(raw, encoding="cp037", warnings=warnings)
        assert len(text) == 161
        assert any("not a multiple of 80" in w for w in warnings)

        framed_raw = ("A" * 80 + "B" * 80).encode("cp037")
        assert source_io.decode_source(framed_raw, encoding="cp037") == (
            "A" * 80 + "\n" + "B" * 80
        )

    def test_read_source_broken_filesystem_conditions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Missing file
        with pytest.raises(FileNotFoundError):
            source_io.read_source(tmp_path / "missing.cbl")

        # Broken symlink
        broken = tmp_path / "broken.cbl"
        _make_symlink(broken, tmp_path / "absent.cbl")
        with pytest.raises(FileNotFoundError):
            source_io.read_source(broken)

        # Directory
        subdir = tmp_path / "adir"
        subdir.mkdir()
        with pytest.raises(IsADirectoryError):
            source_io.read_source(subdir)

        # Oversize file cap
        big = tmp_path / "big.cbl"
        big.write_bytes(b"X" * 512)
        with pytest.raises(OSError) as exc_info:
            source_io.read_source(big, max_bytes=256)
        assert exc_info.value.errno == errno.EFBIG

        # Simulated EIO during read
        def io_err(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError(errno.EIO, os.strerror(errno.EIO))

        monkeypatch.setattr("builtins.open", io_err)
        with pytest.raises(OSError) as io_info:
            source_io.read_source(big)
        assert io_info.value.errno == errno.EIO

    @pytest.mark.skipif(not _POSIX_NON_ROOT, reason="requires POSIX non-root modes")
    def test_read_source_unreadable_file_raises_permission_error(
        self, tmp_path: Path
    ) -> None:
        target = tmp_path / "secret.cbl"
        target.write_text("       IDENTIFICATION DIVISION.\n", encoding="utf-8")
        target.chmod(0)
        try:
            with pytest.raises(PermissionError):
                source_io.read_source(target)
        finally:
            target.chmod(0o644)


# ---------------------------------------------------------------------------
# 4. Output / SARIF / atomic write fault injection
# ---------------------------------------------------------------------------


class TestOutputAndAtomicWriteFailureModes:
    def test_render_invalid_inputs(self) -> None:
        with pytest.raises(ValueError):
            render({}, "yaml")
        with pytest.raises(TypeError, match="needs a str"):
            render(123, Format.TEXT)
        with pytest.raises(TypeError):
            render({"bad": object()}, Format.JSON)
        circular: dict[str, Any] = {}
        circular["self"] = circular
        with pytest.raises(ValueError):
            render(circular, Format.JSON)

    def test_emit_filesystem_and_stdout_failures(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Target is a directory
        out_dir = tmp_path / "dir_target"
        out_dir.mkdir()
        with pytest.raises(IsADirectoryError):
            emit({"a": 1}, Format.JSON, output=out_dir)

        # Parent component is a regular file
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("x", encoding="utf-8")
        with pytest.raises(OSError):
            emit({"a": 1}, Format.JSON, output=blocker / "out.json")

        # Simulated ENOSPC on Path.write_text
        def disk_full(self: Path, *_args: Any, **_kwargs: Any) -> int:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        monkeypatch.setattr(Path, "write_text", disk_full)
        with pytest.raises(OSError) as exc_info:
            emit({"a": 1}, Format.JSON, output=tmp_path / "r.json")
        assert exc_info.value.errno == errno.ENOSPC

        # Simulated BrokenPipeError on stdout
        class _BrokenStdout(io.StringIO):
            def write(self, s: str) -> int:
                raise BrokenPipeError(errno.EPIPE, "Broken pipe")

        monkeypatch.setattr(sys, "stdout", _BrokenStdout())
        with pytest.raises(BrokenPipeError):
            emit({"a": 1}, Format.JSON)

    def test_sarif_symlink_loops_and_invalid_levels(self, tmp_path: Path) -> None:
        loop_a = tmp_path / "loop_a.cbl"
        loop_b = tmp_path / "loop_b.cbl"
        _make_symlink(loop_a, loop_b)
        _make_symlink(loop_b, loop_a)

        log = sarif_log(
            [SarifResult("R1", "error", "msg", file=str(loop_a), line=1)],
            [SarifNotification("note", level="warning", file=str(loop_a))],
            tool_name="lucille-test",
            base=tmp_path,
        )
        assert len(log["runs"][0]["results"]) == 1

        with pytest.raises(ValueError, match="SARIF result severity"):
            sarif_log([SarifResult("R1", "bogus", "msg")], tool_name="t")
        with pytest.raises(ValueError, match="SARIF notification level"):
            sarif_log([], [SarifNotification("n", level="bogus")], tool_name="t")

    def test_atomic_write_enospc_preserves_old_file_and_cleans_temp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "important.toml"
        target.write_bytes(b"original-content\n")

        # Fault 1: ENOSPC during write()
        real_fdopen = os.fdopen

        class _FullFile:
            def __init__(self, inner: io.BufferedWriter) -> None:
                self._inner = inner

            def __enter__(self) -> _FullFile:
                return self

            def __exit__(self, *exc: object) -> None:
                self._inner.close()

            def write(self, _data: bytes) -> int:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        monkeypatch.setattr(
            os, "fdopen", lambda fd, mode="rb": _FullFile(real_fdopen(fd, mode))
        )
        with pytest.raises(OSError) as exc_info:
            atomic_write.write_bytes(target, b"partial-new-content\n")
        assert exc_info.value.errno == errno.ENOSPC
        assert target.read_bytes() == b"original-content\n"
        assert [p.name for p in tmp_path.iterdir()] == ["important.toml"]
        monkeypatch.undo()

        # Fault 2: ENOSPC during os.fsync()
        def fsync_enospc(_fd: int) -> None:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        monkeypatch.setattr(os, "fsync", fsync_enospc)
        with pytest.raises(OSError) as exc_info2:
            atomic_write.write_text(target, "new-content\n", newline="")
        assert exc_info2.value.errno == errno.ENOSPC
        assert target.read_bytes() == b"original-content\n"
        assert [p.name for p in tmp_path.iterdir()] == ["important.toml"]

    def test_atomic_write_target_is_directory_cleans_temp(self, tmp_path: Path) -> None:
        subdir = tmp_path / "adir"
        subdir.mkdir()
        with pytest.raises(IsADirectoryError):
            atomic_write.write_bytes(subdir, b"data")
        assert [p.name for p in tmp_path.iterdir()] == ["adir"]

    @pytest.mark.skipif(not _POSIX_NON_ROOT, reason="requires POSIX non-root modes")
    def test_atomic_write_readonly_directory_raises_permission_error(
        self, tmp_path: Path
    ) -> None:
        ro = tmp_path / "ro"
        ro.mkdir()
        target = ro / "file.txt"
        target.write_text("keep", encoding="utf-8")
        ro.chmod(0o555)
        try:
            with pytest.raises(PermissionError):
                atomic_write.write_text(target, "overwrite")
            assert target.read_text(encoding="utf-8") == "keep"
        finally:
            ro.chmod(0o755)


# ---------------------------------------------------------------------------
# 5. Preprocessor fault injection
# ---------------------------------------------------------------------------


class TestPreprocessorFailureModes:
    @pytest.mark.parametrize(
        "module_bytes",
        [
            b"def preprocess(text, path):\n    syntax error here !!!\n",
            b"def preprocess(text, path):\n    return text\n\x00",
            b"raise RuntimeError('import boom')\n",
            b"X = 1\n",
            b"def preprocess(text, path):\n    raise OSError('disk vanished')\n",
            b"def preprocess(text, path):\n    return 12345\n",
            b"def preprocess(text, path):\n    return b'bytes-not-str'\n",
        ],
        ids=[
            "syntax-error",
            "nul-byte-module",
            "import-crash",
            "missing-callable",
            "hook-raises-oserror",
            "returns-int",
            "returns-bytes",
        ],
    )
    def test_broken_preprocessor_leaves_text_unchanged_and_counts_failures(
        self, tmp_path: Path, module_bytes: bytes
    ) -> None:
        (tmp_path / "lucille.toml").write_text(
            '[preprocess]\nmodules = ["pp.py"]\n', encoding="utf-8"
        )
        (tmp_path / "pp.py").write_bytes(module_bytes)
        src = tmp_path / "A.cbl"
        src.write_text("ORIGINAL\n", encoding="utf-8")

        before = preprocessors.failures()
        assert source_io.read_source(src) == "ORIGINAL\n"
        after_first = preprocessors.failures()
        assert after_first > before

        # Failed reads must NOT be memoized: a second read tries again and
        # increments failures() again.
        assert source_io.read_source(src) == "ORIGINAL\n"
        assert preprocessors.failures() > after_first

    @pytest.mark.skipif(not _POSIX_NON_ROOT, reason="requires POSIX non-root modes")
    def test_unreadable_preprocessor_module_fails_softly(self, tmp_path: Path) -> None:
        (tmp_path / "lucille.toml").write_text(
            '[preprocess]\nmodules = ["pp.py"]\n', encoding="utf-8"
        )
        pp = tmp_path / "pp.py"
        pp.write_text("def preprocess(t, p):\n    return t\n", encoding="utf-8")
        src = tmp_path / "A.cbl"
        src.write_text("RAW\n", encoding="utf-8")
        pp.chmod(0)
        try:
            before = preprocessors.failures()
            assert source_io.read_source(src) == "RAW\n"
            assert preprocessors.failures() > before
            assert isinstance(preprocessors.fingerprint(tmp_path), str)
        finally:
            pp.chmod(0o644)

    @pytest.mark.parametrize(
        "toml_text",
        [
            'preprocess = "not-a-table"\n',
            "[preprocess]\nmodules = 42\n",
            "[preprocess\ntruncated",
        ],
        ids=["table-wrong-type", "modules-wrong-type", "broken-toml"],
    )
    def test_malformed_preprocess_config_does_not_break_read_source(
        self, tmp_path: Path, toml_text: str
    ) -> None:
        (tmp_path / "lucille.toml").write_text(toml_text, encoding="utf-8")
        src = tmp_path / "A.cbl"
        src.write_text("RAW\n", encoding="utf-8")
        assert source_io.read_source(src) == "RAW\n"


# ---------------------------------------------------------------------------
# 6. Public parser entry points under corrupted / adversarial inputs
# ---------------------------------------------------------------------------

_ADVERSARIAL_INPUTS = [
    pytest.param("", id="empty"),
    pytest.param("   \n\t\n  ", id="whitespace"),
    pytest.param("\x00" * 200, id="nul-bytes"),
    pytest.param(source_io.decode_source(bytes(range(256))), id="all-bytes-decoded"),
    pytest.param("\ufffd" * 512, id="replacement-chars"),
    pytest.param("A" * 50_000, id="long-single-line"),
    pytest.param("       " + "(" * 200 + ")" * 200, id="deep-parens"),
    pytest.param('       "' + "X" * 5000, id="unclosed-double-quote"),
    pytest.param("       '" + "Y" * 5000, id="unclosed-single-quote"),
    pytest.param("/* unclosed comment\x00\x01\x02", id="unclosed-comment-ctl"),
    pytest.param(
        "       IDENTIFICATION DIVISION.\x00\n       PROGRAM-ID. BAD.\n",
        id="cobol-with-nul",
    ),
    pytest.param("//JOB1 JOB\x00\n//S1 EXEC PGM=A,PARM='UNCLOSED", id="jcl-corrupt"),
]


class TestPublicParserFailureModes:
    @pytest.mark.parametrize("text", _ADVERSARIAL_INPUTS)
    def test_cobol_parser_handles_adversarial_input_deterministically(
        self, text: str
    ) -> None:
        def run() -> tuple[str, Any]:
            try:
                res = parse_cobol(text)
                return ("ok", res.success)
            except CobolParseError as exc:
                return ("err", str(exc))

        assert run() == run()

        collector = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
        res = collector.parse(text)
        assert isinstance(res.success, bool)

    @pytest.mark.parametrize("text", _ADVERSARIAL_INPUTS)
    def test_jcl_parsers_handle_adversarial_input_deterministically(
        self, text: str
    ) -> None:
        for fn in (parse_jcl, parse_jcl_recovering, parse_deck):

            def run(parser_fn: Any = fn) -> tuple[str, Any]:
                try:
                    return ("ok", type(parser_fn(text)).__name__)
                except JCLParseError as exc:
                    return ("err", type(exc).__name__)

            assert run() == run()

    @pytest.mark.parametrize("text", _ADVERSARIAL_INPUTS)
    def test_pl1_and_hlasm_parsers_handle_adversarial_input(self, text: str) -> None:
        for parser_fn, expected_err in (
            (parse_pl1, Pl1ParseError),
            (parse_hlasm, AsmParseError),
        ):
            try:
                res1 = parser_fn(text)
                res2 = parser_fn(text)
                assert res1.success == res2.success
            except expected_err as exc:
                assert str(exc)

    @pytest.mark.parametrize("text", _ADVERSARIAL_INPUTS)
    def test_defs_parsers_handle_adversarial_input_without_crashing(
        self, text: str
    ) -> None:
        kind = detect_definition_kind(text)
        assert kind == detect_definition_kind(text)
        parse_definitions(text)
        for fn in (
            parse_bms,
            parse_csd,
            parse_ddl,
            parse_dbd,
            parse_psb,
            parse_acb,
            parse_mfs,
        ):
            result = fn(text)
            assert result is not None

    def test_expand_copybooks_ignores_unrelated_symlink_loop_in_search_dir(
        self, tmp_path: Path
    ) -> None:
        bad = tmp_path / "bad"
        bad.mkdir()
        _make_symlink(bad / "LOOPA.cbl", bad / "LOOPB.cbl")
        _make_symlink(bad / "LOOPB.cbl", bad / "LOOPA.cbl")

        cpy = tmp_path / "cpy"
        cpy.mkdir()
        (cpy / "CUST.cpy").write_text("       01  CUST-REC PIC X.\n", encoding="utf-8")

        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PROGA.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY CUST.\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        expanded = expand_copybooks(src, [str(bad), str(cpy)])
        assert "CUST-REC" in expanded.expanded_source
