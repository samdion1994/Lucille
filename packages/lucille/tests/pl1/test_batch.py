"""Batch parsing fault isolation (parse_files)."""

import json
import os
from pathlib import Path

import pytest

from lucille.core.isolated import WORKER_EXITED
from lucille.pl1 import batch, parse_files
from lucille.pl1.cli.parse import main

_REAL_PARSE_ONE = batch._parse_one


def _write(tmp_path: Path, name: str, data: bytes) -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


GOOD = b" MAIN: PROC OPTIONS(MAIN);\n   CALL SUBA;\n END MAIN;\n"


def test_strict_decode_failure_is_a_read_error_not_a_lost_batch(tmp_path):
    """#60: an undecodable file must not take the good files down with it."""
    good = _write(tmp_path, "good.pli", GOOD)
    latin = _write(tmp_path, "latin.pli", b" /* caf\xe9 */\n" + GOOD)
    missing = str(tmp_path / "missing.pli")

    results = parse_files(
        [missing, good, latin], workers=1, encoding="utf-8", errors="strict"
    )

    by_name = {Path(r.path).name: r for r in results}
    assert by_name["missing.pli"].read_error
    assert by_name["latin.pli"].result is None
    assert "decode" in by_name["latin.pli"].read_error
    assert by_name["good.pli"].read_error is None
    assert by_name["good.pli"].result is not None


def test_encoding_is_detected_by_default(tmp_path):
    latin = _write(tmp_path, "latin.pli", b" /* caf\xe9 */\n" + GOOD)
    (result,) = parse_files([latin], workers=1, errors="strict")
    assert result.read_error is None
    assert result.result is not None


def test_another_error_handler_is_passed_through(tmp_path):
    bad = _write(tmp_path, "bad.pli", b" /* \xff */\n" + GOOD)
    (result,) = parse_files([bad], workers=1, encoding="utf-8", errors="ignore")
    assert result.read_error is None
    assert result.result is not None


def test_unknown_encoding_is_a_read_error(tmp_path):
    good = _write(tmp_path, "good.pli", GOOD)
    (result,) = parse_files([good], workers=1, encoding="no-such-codec")
    assert result.result is None
    assert "no-such-codec" in result.read_error


def test_a_parser_exception_is_the_files_failure_at_any_worker_count(
    tmp_path, monkeypatch
):
    # Review of #58: one worker used to raise where several (the isolated
    # pool) reported the file's failure; both now report it.
    from lucille.pl1 import batch

    bad = tmp_path / "BAD.pli"
    bad.write_text("X: PROC; END X;\n")

    def boom(*args, **kwargs):
        raise ValueError("parser bug")

    monkeypatch.setattr(batch, "parse_pl1", boom)
    [result] = parse_files([str(bad)], workers=1)
    assert result.result is None
    assert result.read_error == "parse error: ValueError: parser bug"


def _parse_or_die(path_str, *args):
    """``batch._parse_one``, except that the worker given ``FATAL.pli`` dies
    outright. Module-level, so it pickles under spawn."""
    if Path(path_str).name == "FATAL.pli":
        os._exit(3)
    return _REAL_PARSE_ONE(path_str, *args)


@pytest.mark.slow
def test_a_dead_worker_costs_only_its_file(tmp_path, monkeypatch):
    paths = [_write(tmp_path, f"{n}.pli", GOOD) for n in ("A", "FATAL", "B")]
    monkeypatch.setattr(batch, "_parse_one", _parse_or_die)
    results = parse_files(paths, workers=2)
    assert [r.read_error is None for r in results] == [True, False, True]
    assert results[1].read_error.startswith(WORKER_EXITED)
    assert results[0].result is not None and results[2].result is not None


def test_the_executor_parameter_is_gone():
    """Removed in 2.0.0 (it was ignored since #58): workers= sizes the pool."""
    with pytest.raises(TypeError, match="executor"):
        parse_files([], executor=object())  # type: ignore[call-arg]


class TestBatchCli:
    """#23 and #31: batch file names, failures, -o, extensions."""

    @pytest.fixture
    def tree(self, tmp_path):
        for sub in ("a", "b"):
            (tmp_path / sub).mkdir()
            (tmp_path / sub / "DATAVAL.pli").write_text(" M: PROC; CALL X; END M;\n")
        return tmp_path

    def test_relative_names(self, tree, capsys):
        assert main(["batch", str(tree)]) == 0
        out = json.loads(capsys.readouterr().out)
        assert [p["file_name"] for p in out] == ["a/DATAVAL.pli", "b/DATAVAL.pli"]

    def test_output_into_missing_directory(self, tree, tmp_path, capsys):
        out = tmp_path / "nodir" / "out.json"
        assert main(["batch", str(tree), "-o", str(out)]) == 0
        assert len(json.loads(out.read_text())) == 2

    def test_failed_file_is_reported(self, tree, capsys, monkeypatch):
        from lucille.pl1 import PL1Parser

        real = PL1Parser.parse

        def flaky(self, source, filename="<string>", error_recovery=None):
            result = real(self, source, filename, error_recovery)
            if filename.startswith("b/"):
                result.ast = None
            return result

        monkeypatch.setattr(PL1Parser, "parse", flaky)
        assert main(["batch", str(tree)]) == 2
        captured = capsys.readouterr()
        assert len(json.loads(captured.out)) == 1
        assert "failed to parse b/DATAVAL.pli" in captured.err

    @pytest.mark.parametrize("spec", ["pli", ".pli", "PLI", " pli , pl1"])
    def test_extensions_without_dot(self, tree, capsys, spec):
        assert main(["batch", str(tree), "--extensions", spec]) == 0
        assert len(json.loads(capsys.readouterr().out)) == 2


def test_a_source_decode_warning_is_in_the_result(tmp_path):
    """#445: an unframed EBCDIC member of odd length warns, as read_source
    says, instead of parsing as if clean."""
    records = (" MAIN: PROC OPTIONS(MAIN);", "   CALL SUBA;", " END MAIN;")
    ebc = _write(
        tmp_path, "ebc.pli", "".join(r.ljust(79) for r in records).encode("cp037")
    )
    (row,) = parse_files([ebc], workers=1)
    assert row.read_error is None
    (message,) = row.result.warnings
    assert message.startswith(f"'{ebc}' has no record separators")
    assert row.result.statistics.warning_count == 1


def test_a_parse_exception_keeps_the_read_warnings_issue_486(tmp_path, monkeypatch):
    """#486: a misread file is the likeliest reason the parser raised, so
    what reading it warned stays in its read_error."""
    records = (" MAIN: PROC OPTIONS(MAIN);", "   CALL SUBA;", " END MAIN;")
    ebc = _write(
        tmp_path, "ebc.pli", "".join(r.ljust(79) for r in records).encode("cp037")
    )

    def boom(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(batch, "parse_pl1", boom)
    (row,) = parse_files([ebc], workers=1)
    assert row.result is None
    head, sep, tail = row.read_error.partition("; reading the file warned: ")
    assert head == "parse error: RecursionError: maximum recursion depth exceeded"
    assert sep
    assert tail.startswith(f"'{ebc}' has no record separators")
