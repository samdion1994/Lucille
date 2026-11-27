"""lucille.core: SourceLocation, ErrorRecoveryMode, Severity, exit codes,
is_within_directory."""

from enum import Enum, StrEnum
from pathlib import Path

import pytest

from lucille.core import __version__
from lucille.core.exit_codes import (
    FAIL_ON_CHOICES,
    FINDINGS,
    NEVER,
    OK,
    USAGE,
    exit_for,
)
from lucille.core.location import SourceLocation
from lucille.core.paths import is_within_directory
from lucille.core.recovery import ErrorRecoveryMode
from lucille.core.severity import SEVERITIES, Severity


def test_version_is_the_package_version() -> None:
    import lucille

    assert __version__ == lucille.__version__


class TestSourceLocation:
    def test_dict_and_text(self) -> None:
        assert SourceLocation(3, 7).to_dict() == {"line": 3, "column": 7}
        assert str(SourceLocation(3, 7)) == "Line 3, Column 7"
        loc = SourceLocation(3, 7, 4)
        assert loc.to_dict() == {"line": 3, "column": 7, "length": 4}
        assert str(loc) == "Line 3, Column 7 (length 4)"

    def test_slots_and_equality(self) -> None:
        assert not hasattr(SourceLocation(1, 1), "__dict__")
        assert SourceLocation(1, 2) == SourceLocation(1, 2, None)


def test_error_recovery_values() -> None:
    assert ErrorRecoveryMode("fail_fast") is ErrorRecoveryMode.FAIL_FAST
    assert ErrorRecoveryMode.COLLECT_ALL.value == "collect_all"


class TestSeverity:
    def test_order_and_strings(self) -> None:
        assert SEVERITIES == ("error", "warning", "info")
        assert [s.rank for s in SEVERITIES] == [2, 1, 0]
        assert Severity.WARNING == "warning"

    @pytest.mark.parametrize(
        ("severity", "threshold", "expected"),
        [
            ("error", "warning", True),
            ("warning", "warning", True),
            ("info", "warning", False),
            ("info", "info", True),
            ("warning", "error", False),
        ],
    )
    def test_at_least(self, severity: str, threshold: str, expected: bool) -> None:
        assert Severity(severity).at_least(threshold) is expected

    def test_parse(self) -> None:
        assert Severity.parse("WARNING") is Severity.WARNING
        assert Severity.parse(Severity.INFO) is Severity.INFO
        with pytest.raises(ValueError, match=r"fail_on: expected .* got 'fatal'"):
            Severity.parse("fatal", "fail_on")
        with pytest.raises(ValueError, match="got 3"):
            Severity.parse(3)

    def test_parse_takes_str_valued_enum_members(self) -> None:
        class Level(str, Enum):  # noqa: UP042 (the mixin form is the case)
            WARN = "Warning"

        class Other(StrEnum):
            ERR = "error"

        assert Severity.parse(Level.WARN) is Severity.WARNING
        assert Severity.parse(Other.ERR) is Severity.ERROR

        class Number(Enum):
            ONE = 1

        with pytest.raises(ValueError, match="Number.ONE"):
            Severity.parse(Number.ONE)


class TestExitCodes:
    def test_contract(self) -> None:
        assert (OK, FINDINGS, USAGE) == (0, 1, 2)
        assert FAIL_ON_CHOICES == ("error", "warning", "info", "never")

    @pytest.mark.parametrize(
        ("severities", "fail_on", "expected"),
        [
            ([], "info", 0),
            (["info"], "warning", 0),
            (["info", "warning"], "warning", 1),
            (["error"], NEVER, 0),
            ([Severity.ERROR], Severity.ERROR, 1),
            (["WARNING"], "Error", 0),
            (["error"], "NEVER", 0),
            (["error"], "Never", 0),
        ],
    )
    def test_exit_for(self, severities: list[str], fail_on: str, expected: int) -> None:
        assert exit_for(severities, fail_on) == expected

    def test_bad_values(self) -> None:
        with pytest.raises(ValueError, match="fail_on"):
            exit_for(["error"], "always")
        with pytest.raises(ValueError, match="finding severity"):
            exit_for(["fatal"], "error")


class TestIsWithinDirectory:
    def test_inside_and_outside(self, tmp_path: Path) -> None:
        lib = tmp_path / "lib"
        lib.mkdir()
        assert is_within_directory(lib / "MEMBER", lib)
        assert is_within_directory(lib, lib)
        assert not is_within_directory(lib / ".." / "secret", lib)
        assert not is_within_directory(tmp_path / "other", lib)

    def test_symlink_out_is_outside(self, tmp_path: Path) -> None:
        lib = tmp_path / "lib"
        lib.mkdir()
        target = tmp_path / "secret"
        target.write_text("x")
        link = lib / "LINK"
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("symlinks not permitted here")
        assert not is_within_directory(link, lib)

    def test_resolution_failure_is_outside(self, monkeypatch, tmp_path) -> None:
        def broken(self: Path, strict: bool = False) -> Path:
            raise OSError("loop")

        monkeypatch.setattr(Path, "resolve", broken)
        assert not is_within_directory(tmp_path / "a", tmp_path)

    def test_symlink_loop_runtime_error_is_outside(self, monkeypatch, tmp_path) -> None:
        # Python 3.11 and 3.12 raise RuntimeError, not OSError, for a symlink loop.
        def looping(self: Path, strict: bool = False) -> Path:
            raise RuntimeError(f"Symlink loop from {self!r}")

        monkeypatch.setattr(Path, "resolve", looping)
        assert not is_within_directory(tmp_path / "a", tmp_path)

    def test_real_symlink_loop_is_outside(self, tmp_path: Path) -> None:
        lib = tmp_path / "lib"
        lib.mkdir()
        first, second = lib / "A", lib / "B"
        try:
            first.symlink_to(second)
            second.symlink_to(first)
        except OSError:
            pytest.skip("symlinks not permitted here")
        # Loop members resolve inside lib or fail; either way no exception escapes.
        is_within_directory(first / "MEMBER", tmp_path / "elsewhere")
