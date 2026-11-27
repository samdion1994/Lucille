"""Integration tests covering batch.py paths not reached by existing tests.

Targets:
- parse_files_with_copybooks() happy path, OSError per file, expansion failure
- _parse_one() OSError path (lines 78-79)
- parse_files() with workers > 1 (isolated worker processes)
"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.batch import (
    _parse_one,
    _parse_one_reuse,
    parse_files,
    parse_files_with_copybooks,
)
from lucille.cobol.plugins.options import DialectType, ErrorRecoveryMode

pytestmark = pytest.mark.integration

SAMPLES_DIR = Path(__file__).parent.parent / "samples"

_MINIMAL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TEST.
       PROCEDURE DIVISION.
           STOP RUN.
"""


# ---------------------------------------------------------------------------
# _parse_one() OSError path
# ---------------------------------------------------------------------------


class TestParseOneOSError:
    def test_oserror_returns_batch_result_with_read_error(self, tmp_path):
        p = tmp_path / "no.cbl"
        # File does not exist — read_text raises OSError / FileNotFoundError
        result = _parse_one(
            str(p),
            "utf-8",
            "replace",
            ErrorRecoveryMode.COLLECT_ALL,
            DialectType.IBM_ENTERPRISE,
            False,
            10,
            None,
        )
        assert result.read_error is not None
        assert result.result is None

    def test_oserror_path_is_preserved(self, tmp_path):
        p = tmp_path / "ghost.cbl"
        result = _parse_one(
            str(p),
            "utf-8",
            "replace",
            ErrorRecoveryMode.COLLECT_ALL,
            DialectType.IBM_ENTERPRISE,
            False,
            10,
            None,
        )
        assert result.path == p


# ---------------------------------------------------------------------------
# parse_files_with_copybooks() — happy path
# ---------------------------------------------------------------------------


class TestParseFilesWithCopybooksHappy:
    def test_empty_list_returns_empty(self):
        results = parse_files_with_copybooks([], copybook_paths=[])
        assert results == []

    def test_single_file_no_copy(self, tmp_path):
        f = tmp_path / "prog.cbl"
        f.write_text(_MINIMAL)
        results = parse_files_with_copybooks([f], copybook_paths=[])
        assert len(results) == 1
        assert results[0].read_error is None
        assert results[0].result is not None

    def test_multiple_files_all_parsed(self, tmp_path):
        files = []
        for i in range(3):
            p = tmp_path / f"prog{i}.cbl"
            p.write_text(_MINIMAL)
            files.append(p)

        results = parse_files_with_copybooks(files, copybook_paths=[str(tmp_path)])
        assert len(results) == 3
        for r in results:
            assert r.read_error is None

    def test_results_in_input_order(self, tmp_path):
        files = []
        for i in range(4):
            p = tmp_path / f"x{i}.cbl"
            p.write_text(_MINIMAL)
            files.append(p)

        results = parse_files_with_copybooks(files, copybook_paths=[])
        for i, r in enumerate(results):
            assert r.path == Path(files[i])


# ---------------------------------------------------------------------------
# parse_files_with_copybooks() — OSError per-file recovery
# ---------------------------------------------------------------------------


class TestParseFilesWithCopybooksOSError:
    def test_missing_file_recorded_as_read_error(self, tmp_path):
        missing = tmp_path / "absent.cbl"
        results = parse_files_with_copybooks([missing], copybook_paths=[])
        assert len(results) == 1
        assert results[0].read_error is not None
        assert results[0].result is None

    def test_partial_failure_continues(self, tmp_path):
        good = tmp_path / "good.cbl"
        good.write_text(_MINIMAL)
        missing = tmp_path / "gone.cbl"

        results = parse_files_with_copybooks([good, missing], copybook_paths=[])
        assert len(results) == 2
        assert results[0].read_error is None
        assert results[1].read_error is not None


# ---------------------------------------------------------------------------
# parse_files_with_copybooks() — expansion failure falls back to raw source
# ---------------------------------------------------------------------------


class TestParseFilesWithCopybooksExpansionFallback:
    def test_expansion_exception_falls_back_to_raw(self, tmp_path, caplog):
        f = tmp_path / "prog.cbl"
        f.write_text(_MINIMAL)

        # Patch expand_copybooks to raise so the except branch fires
        with (
            patch(
                "lucille.cobol.batch.expand_copybooks",
                side_effect=RuntimeError("boom"),
            ),
            caplog.at_level(logging.WARNING, logger="lucille.cobol.batch"),
        ):
            results = parse_files_with_copybooks([f], copybook_paths=[])

        # Should still get a result (parsed from raw source)
        assert len(results) == 1
        assert results[0].read_error is None
        # AST may or may not be None depending on the raw source — just confirm no crash

        # The silent fallback must now be observable via a warning log.
        assert any(
            "Copybook expansion failed" in rec.message and "boom" in rec.message
            for rec in caplog.records
        )
        # ... and on the result itself, not only in the log (#255).
        assert results[0].copybook_error == "RuntimeError: boom"
        assert any("boom" in w for w in results[0].result.warnings)


# ---------------------------------------------------------------------------
# parse_files_with_copybooks() — a poisoned file must not abort the batch
# ---------------------------------------------------------------------------


class TestParseFilesWithCopybooksParseException:
    def test_parse_exception_recorded_per_file_not_raised(self, tmp_path):
        """Audit finding: unlike parse_files()/_parse_one(), the copybook-aware
        path called parser.parse() with no exception guard, so one file
        raising during parse aborted the whole batch and lost every other
        file's already-computed result."""
        good = tmp_path / "good.cbl"
        bad = tmp_path / "bad.cbl"
        good.write_text(_MINIMAL)
        bad.write_text(_MINIMAL)

        real_parse = None
        calls = {"n": 0}

        def flaky_parse(self, source, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom")
            return real_parse(self, source, **kwargs)

        from lucille.cobol.parser import CobolParser

        real_parse = CobolParser.parse
        with patch.object(CobolParser, "parse", flaky_parse):
            results = parse_files_with_copybooks([good, bad], copybook_paths=[])

        assert len(results) == 2
        assert results[0].read_error is None
        assert results[0].result is not None
        assert results[1].read_error is not None
        assert "boom" in results[1].read_error


# ---------------------------------------------------------------------------
# parse_files_with_copybooks() — non-OSError read failures (strict decoding)
# ---------------------------------------------------------------------------


class TestParseFilesWithCopybooksDecodeError:
    def test_invalid_utf8_with_strict_errors_recorded_not_raised(self, tmp_path):
        """Audit finding: the file-read except clause only caught OSError, so
        a UnicodeDecodeError under errors='strict' (a documented use of the
        errors= parameter) propagated out of the function instead of being
        recorded as a per-file read_error."""
        bad = tmp_path / "bad_encoding.cbl"
        bad.write_bytes(b"\xff\xfe not valid utf-8 \x80\x81")

        # Named explicitly: left to detection it reads as cp1252 (#522).
        results = parse_files_with_copybooks(
            [bad], copybook_paths=[], encoding="utf-8", errors="strict"
        )

        assert len(results) == 1
        assert results[0].read_error is not None
        assert results[0].result is None


# ---------------------------------------------------------------------------
# parse_files_with_copybooks() — with actual sample files
# ---------------------------------------------------------------------------


class TestParseFilesWithCopybooks_Samples:
    def test_sample_files_parse_successfully(self):
        files = sorted(SAMPLES_DIR.glob("*.cbl"))[:5]
        if not files:
            pytest.skip("No sample COBOL files found")

        results = parse_files_with_copybooks(
            files,
            copybook_paths=[str(SAMPLES_DIR)],
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        assert len(results) == len(files)
        for r in results:
            assert r.read_error is None


# ---------------------------------------------------------------------------
# parse_files_with_copybooks() agrees with parse_cobol_with_expansion (#255)
# ---------------------------------------------------------------------------

_THREE_CPY = """\
       01 T1 PIC X(5) VALUE 'A'.
       01 T2 PIC X(5).
       01 T3 PIC X(5).
"""

_PROG_WITH_COPY = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY THREE.
{extra}       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY T1.
           STOP RUN.
"""


class TestParseFilesWithCopybooksMatchesSingleFile:
    """Issue #255: the batch path dropped the source map and the expansion
    warnings, and one missing member silently un-expanded every COPY."""

    @pytest.fixture
    def cpy_dir(self, tmp_path):
        d = tmp_path / "vcb"
        d.mkdir()
        (d / "THREE.cpy").write_text(_THREE_CPY)
        return d

    def test_source_map_translates_expanded_line_back_to_file(self, tmp_path, cpy_dir):
        from lucille.cobol import parse_cobol_with_expansion

        prog = tmp_path / "prog.cbl"
        source = _PROG_WITH_COPY.format(extra="")
        prog.write_text(source)

        [br] = parse_files_with_copybooks([prog], copybook_paths=[str(cpy_dir)])
        result = br.result
        assert br.read_error is None and result is not None

        display = result.ast.find_all_by_type("DisplayStatement")[0]
        line = display.location.line
        assert result.expansion_source_map is not None
        file_name, orig_line = result.expansion_source_map[line]
        assert Path(file_name).name == "prog.cbl"
        assert orig_line == 8

        single = parse_cobol_with_expansion(source, str(prog), [str(cpy_dir)])
        assert single.expansion_source_map == result.expansion_source_map

    def test_expansion_warnings_are_kept(self, tmp_path, cpy_dir):
        from lucille.cobol.preprocess.models import ExpansionStatistics

        prog = tmp_path / "prog.cbl"
        prog.write_text(_PROG_WITH_COPY.format(extra=""))

        from lucille.cobol.preprocess import copybook_expander

        real_expand = copybook_expander.expand_copybooks

        def expand_with_warning(*args, **kwargs):
            expansion = real_expand(*args, **kwargs)
            stats = expansion.statistics or ExpansionStatistics()
            stats.warnings.append("lossy decode in THREE")
            expansion.statistics = stats
            return expansion

        with patch(
            "lucille.cobol.batch.expand_copybooks",
            side_effect=expand_with_warning,
        ):
            [br] = parse_files_with_copybooks([prog], copybook_paths=[str(cpy_dir)])

        assert br.result is not None
        assert "lossy decode in THREE" in br.result.warnings

    def test_missing_member_reason_reaches_the_result(self, tmp_path, cpy_dir):
        good = tmp_path / "good.cbl"
        good.write_text(_PROG_WITH_COPY.format(extra=""))
        prog = tmp_path / "prog.cbl"
        prog.write_text(_PROG_WITH_COPY.format(extra="       COPY MISSING.\n"))

        results = parse_files_with_copybooks(
            [prog, good], copybook_paths=[str(cpy_dir)]
        )

        # The file still parses (unexpanded, for codebase-graph's sake), but
        # the real exception is no longer only on the logger.
        bad = results[0]
        assert bad.result is not None
        assert bad.copybook_error is not None
        assert bad.copybook_error.startswith("CopybookNotFoundError:")
        assert "MISSING" in bad.copybook_error
        assert any(
            "CopybookNotFoundError" in w and "MISSING" in w for w in bad.result.warnings
        )
        assert bad.result.expansion_source_map is None
        # ... and the rest of the batch is unaffected.
        assert results[1].copybook_error is None
        assert results[1].result is not None
        assert results[1].result.expansion_source_map is not None


class TestExecutorRemoved:
    def test_the_executor_parameter_is_gone(self):
        """Removed in 2.0.0 (it was ignored since #58): workers= sizes the pool."""
        with pytest.raises(TypeError, match="executor"):
            parse_files([], executor=object())  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# #507: a parse that raises keeps what reading the file warned
# ---------------------------------------------------------------------------

_EBCDIC_RECORDS = (
    "       IDENTIFICATION DIVISION.",
    "       PROGRAM-ID. EBC.",
    "       PROCEDURE DIVISION.",
)
_PARSE_ERROR = "parse error: RecursionError: maximum recursion depth exceeded"
_READ_WARNED = "; reading the file warned: "


@pytest.fixture
def unframed_ebcdic(tmp_path):
    """230 bytes of cp037 with no record separators: not a multiple of 80,
    so reading it warns."""
    path = tmp_path / "ebc.cbl"
    first, second, third = _EBCDIC_RECORDS
    text = first.ljust(79) + second.ljust(79) + third.ljust(72)
    path.write_bytes(text.encode("cp037"))
    return path


class TestParseExceptionKeepsReadWarnings:
    """A misread file is the likeliest reason the parser raised, so its read
    warnings stay in ``read_error`` on every path (#507)."""

    @pytest.fixture(autouse=True)
    def failing_parse(self, monkeypatch):
        from lucille.cobol import batch
        from lucille.cobol.parser import CobolParser

        def boom(*args, **kwargs):
            raise RecursionError("maximum recursion depth exceeded")

        monkeypatch.setattr(CobolParser, "parse", boom)
        monkeypatch.setattr(batch, "parse_cobol", boom)

    @staticmethod
    def _assert_kept(row, path):
        assert row.result is None
        head, sep, tail = row.read_error.partition(_READ_WARNED)
        assert head == _PARSE_ERROR
        assert sep
        assert tail.startswith(f"'{path}' has no record separators")

    @pytest.mark.parametrize("worker", [_parse_one, _parse_one_reuse])
    @pytest.mark.parametrize("profiling", [False, True])
    def test_parse_one_workers(self, unframed_ebcdic, worker, profiling):
        row = worker(
            str(unframed_ebcdic),
            None,
            "replace",
            ErrorRecoveryMode.COLLECT_ALL,
            DialectType.IBM_ENTERPRISE,
            profiling,
            10,
            None,
        )
        self._assert_kept(row, unframed_ebcdic)

    @pytest.mark.parametrize("profiling", [False, True])
    def test_parse_files(self, unframed_ebcdic, profiling):
        (row,) = parse_files([unframed_ebcdic], workers=1, enable_profiling=profiling)
        self._assert_kept(row, unframed_ebcdic)

    @pytest.mark.parametrize("profiling", [False, True])
    def test_parse_files_with_copybooks(self, unframed_ebcdic, profiling):
        (row,) = parse_files_with_copybooks(
            [unframed_ebcdic], copybook_paths=[], enable_profiling=profiling
        )
        self._assert_kept(row, unframed_ebcdic)
        assert row.copybook_error is None

    def test_copybook_error_is_kept_too(self, unframed_ebcdic):
        with patch(
            "lucille.cobol.batch.expand_copybooks", side_effect=RuntimeError("bad COPY")
        ):
            (row,) = parse_files_with_copybooks([unframed_ebcdic], copybook_paths=[])
        self._assert_kept(row, unframed_ebcdic)
        assert row.copybook_error == "RuntimeError: bad COPY"

    def test_a_clean_read_leaves_the_message_as_it_was(self, tmp_path):
        good = tmp_path / "good.cbl"
        good.write_text(_MINIMAL)
        (row,) = parse_files([good], workers=1)
        assert row.read_error == _PARSE_ERROR
