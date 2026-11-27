"""
Tests for lucille.jcl.utils module.

Tests the runtime-critical utility functions for JCL syntax handling.
"""

import io
import tempfile
from pathlib import Path

import pytest

from lucille.jcl import parse_jcl, validate_jcl
from lucille.jcl.errors import JCLSyntaxError
from lucille.jcl.jcl_file_type import detect_file_type
from lucille.jcl.utils import (
    GlobPatternError,
    _read_file_with_fallback,
    glob_files,
    normalize_jcl_line,
    read_source,
)


class TestNormalizeJCLLine:
    """Test normalize_jcl_line function."""

    def test_removes_trailing_whitespace(self):
        """Test that trailing whitespace is removed."""
        line = "//MYJOB JOB   "
        result = normalize_jcl_line(line)
        assert result == "//MYJOB JOB"

    def test_preserves_leading_whitespace(self):
        """Test that leading whitespace is preserved."""
        line = "   //STEP EXEC PGM=TEST"
        result = normalize_jcl_line(line)
        assert result.startswith("   //")

    def test_converts_tabs_to_spaces(self):
        """Test that tabs are converted to spaces."""
        line = "//MYJOB\tJOB"
        result = normalize_jcl_line(line)
        assert "\t" not in result

    def test_empty_line(self):
        """Test empty line handling."""
        result = normalize_jcl_line("")
        assert result == ""


SECRET = "root:x:0:0:SECRET-FIRST-LINE"


@pytest.mark.unit
class TestStringIsNeverAPath:
    @pytest.fixture
    def secret_file(self, tmp_path: Path) -> Path:
        path = tmp_path / "passwd"
        path.write_text(SECRET + "\nsecond line\n")
        return path

    def test_absolute_path_string_is_not_read(self, secret_file: Path) -> None:
        assert read_source(str(secret_file)) == str(secret_file)

    def test_parse_error_does_not_echo_file_contents(self, secret_file: Path) -> None:
        try:
            parse_jcl(str(secret_file))
        except JCLSyntaxError as exc:
            assert "SECRET" not in str(exc)
        # (no error is fine too, as long as nothing was read)

    def test_relative_name_of_existing_file_is_not_read(
        self, secret_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(secret_file.parent)
        assert read_source("passwd") == "passwd"
        (secret_file.parent / "JOB.jcl").write_text("//J JOB\n")
        assert read_source("JOB.jcl") == "JOB.jcl"

    def test_detect_file_type_does_not_read_a_string(self, secret_file: Path) -> None:
        secret_file.write_text("//P PROC\n//S EXEC PGM=X\n// PEND\n")
        assert detect_file_type(secret_file) != detect_file_type(str(secret_file))

    def test_path_and_file_object_still_read(self, tmp_path: Path) -> None:
        path = tmp_path / "job.jcl"
        path.write_text("//J JOB\n//S EXEC PGM=X\n")
        assert parse_jcl(path).name == "J"
        with path.open() as fh:
            assert parse_jcl(fh).name == "J"
        assert parse_jcl(io.StringIO("//J JOB\n//S EXEC PGM=X\n")).name == "J"

    def test_missing_path_still_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            parse_jcl(tmp_path / "nope.jcl")


# ─────────────────────────────────────────────────────────────────────────────
# Binary fallback file reading (utils.py:96-97)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.unit
class TestBinaryFallbackFileReading:
    """Test _read_file_with_fallback when all text encodings fail."""

    def test_utf8_failure_falls_back_to_latin1(self):
        """File with bytes invalid in UTF-8 but valid in latin-1 is read via latin-1 fallback."""
        with tempfile.NamedTemporaryFile(suffix=".jcl", delete=False, mode="wb") as f:
            f.write(b"//MYJOB JOB\n")
            f.write(b"Hello \x80\x81\x82\n")  # invalid UTF-8, valid latin-1/cp1252
            path = Path(f.name)

        try:
            content = _read_file_with_fallback(path)
            assert "MYJOB" in content
        finally:
            path.unlink()


# ─────────────────────────────────────────────────────────────────────────────
# read_source with file-like object that supports seek (utils.py:133-134)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.unit
class TestReadSourceFileLike:
    """Test read_source with file-like objects."""

    def test_file_like_with_seek(self):
        """File-like objects with seek() get rewound after reading."""
        buf = io.StringIO("//MYJOB JOB\n//STEP1 EXEC PGM=IEFBR14\n")
        content = read_source(buf)
        assert "MYJOB" in content
        # seek(0) should have been called, so reading again returns same content
        assert buf.read() == "//MYJOB JOB\n//STEP1 EXEC PGM=IEFBR14\n"

    def test_file_like_without_seek(self):
        """File-like objects without seek() are read without error."""

        class NoSeekIO:
            def read(self):
                return "//MYJOB JOB\n"

        obj = NoSeekIO()
        content = read_source(obj)
        assert "MYJOB" in content


JOB = "//MYJOB    JOB (ACCT),'X'\n//S1       EXEC PGM=IEFBR14\n"


@pytest.fixture
def jobs(tmp_path: Path) -> Path:
    (tmp_path / "MYJOB.jcl").write_text(JOB)
    return tmp_path


@pytest.mark.unit
@pytest.mark.parametrize("pattern", ["", "/x/*.jcl"])
def test_glob_files_raises_a_clear_value_error_issue_147(
    jobs: Path, pattern: str
) -> None:
    with pytest.raises(GlobPatternError, match="--glob|pattern") as info:
        glob_files(jobs, [pattern])
    assert isinstance(info.value, ValueError)


# --- #125 -------------------------------------------------------------------

JCL = b"//J1 JOB\n//S1 EXEC PGM=A\n"


@pytest.mark.unit
def test_parse_binary_file_object():
    job = parse_jcl(io.BytesIO(JCL))
    assert job.name == "J1"
    assert [s.name for s in job.steps] == ["S1"]


@pytest.mark.unit
def test_validate_binary_file_object():
    assert validate_jcl(io.BytesIO(JCL)) == []


@pytest.mark.unit
def test_binary_source_decoding_fallbacks(tmp_path):
    bom_crlf = io.BytesIO(b"\xef\xbb\xbf//J1 JOB\r\n//S1 EXEC PGM=A\r\n")
    assert [s.name for s in parse_jcl(bom_crlf).steps] == ["S1"]
    cp1252 = io.BytesIO(b"//J1 JOB 'CAF\xc9'\n//S1 EXEC PGM=A\n")  # not UTF-8
    assert parse_jcl(cp1252).name == "J1"
    path = tmp_path / "x.jcl"
    path.write_bytes(JCL)
    with open(path, "rb") as fh:
        assert parse_jcl(fh).name == "J1"


class TestReadSourceSlashStarMisrouting:
    """A JCL string starting with a JES control card (/*JOBPARM, etc.) must
    not be misrouted through the file-path heuristic."""

    def test_slash_star_start_treated_as_content(self):
        jcl = "/*JOBPARM SYSAFF=SYS1\n//J JOB\n//S EXEC PGM=A\n"
        assert read_source(jcl) == jcl

    def test_single_line_slash_star_not_looked_up_as_file(self):
        # No newline at all -- must still not be treated as a filesystem path.
        assert read_source("/*JOBPARM SYSAFF=SYS1") == "/*JOBPARM SYSAFF=SYS1"

    def test_full_pipeline_no_longer_raises_file_not_found(self):
        jcl = "/*JOBPARM SYSAFF=SYS1\n//J JOB\n//S EXEC PGM=A\n"
        job = parse_jcl(jcl)
        assert job.name == "J"
