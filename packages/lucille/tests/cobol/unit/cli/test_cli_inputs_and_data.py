"""lucille cobol: error hints, directory arguments, DD map filters and generated data."""

import csv
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from lucille.cobol.cli import main
from lucille.cobol.cli.parse import main as cli_main

# #745: ``parse --errors`` still told the user to re-run with ``--errors``.
#
# A partial parse exits 2 and warns on stderr. With ``--errors`` the errors
# are already in the JSON, so the warning says so instead of the re-run hint.

BAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BAD1.
       PROCEDURE DIVISION.
           MOVE TO .
           DISPLAY "X".
           STOP RUN.
"""


def _run_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *flags: str
) -> tuple[int, str]:
    src = tmp_path / "bad.cbl"
    src.write_text(BAD)
    out = tmp_path / "out.json"
    monkeypatch.setattr(
        sys, "argv", ["lucille cobol", "parse", str(src), *flags, "-o", str(out)]
    )
    with pytest.raises(SystemExit) as exc:
        main()
    return int(exc.value.code or 0), out.read_text()


def test_with_errors_the_warning_points_at_the_json_issue_745(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    code, out = _run_3(tmp_path, monkeypatch, "--errors")
    err = capsys.readouterr().err
    assert code == 2
    assert "re-run with --errors" not in err
    assert "they are in the JSON output's errors" in err
    assert json.loads(out)["errors"]


def test_without_errors_the_rerun_hint_stays_issue_745(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    code, out = _run_3(tmp_path, monkeypatch)
    assert code == 2
    assert "re-run with --errors" in capsys.readouterr().err
    assert "errors" not in json.loads(out)


# Regression tests for issue #737: ``scan`` given a directory.
#
# A directory argument failed as "Encoding error ... Is a directory"; it now
# stops with a message that names the directory and the ``--glob`` to use,
# and a ``**`` glob no longer offers the directories it walks through as
# files.

_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONE.
       PROCEDURE DIVISION.
       MAIN.
           STOP RUN.
"""


def _run_4(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "lucille.cobol.cli.parse", "scan", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
    )


def test_directory_argument_is_rejected_plainly_issue_737(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "one.cbl").write_text(_PROGRAM)
    proc = _run_4("src", cwd=tmp_path)
    assert proc.returncode == 2
    assert "src is a directory" in proc.stderr
    assert "--glob" in proc.stderr
    assert "Encoding error" not in proc.stderr


def test_double_star_glob_skips_directories_issue_737(tmp_path: Path) -> None:
    (tmp_path / "src" / "sub").mkdir(parents=True)
    (tmp_path / "src" / "sub" / "one.cbl").write_text(_PROGRAM)
    proc = _run_4("--glob", "src/**", "--analyzer", "complexity", cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout)["summary"]
    assert summary["file_count"] == 1
    assert summary["failed_file_count"] == 0


class TestJclDdMapProgramFilter:
    """8. ``lucille jcl analyze programs --dd-map --program NAME`` ignored ``--program``
    and listed every step's DDs; 9. an omitted positional sub-parameter
    (``DISP=(OLD,,DELETE)``) was dropped from ``positional``, shifting the
    abnormal disposition into the normal slot (pinned in test_jcl.py)."""

    JCL = (
        "//J JOB A\n//S1 EXEC PGM=P\n//D1 DD DSN=X,DISP=SHR\n"
        "//S2 EXEC PGM=Q\n//D2 DD DSN=Y,DISP=SHR\n//\n"
    )

    def _dd_map(self, tmp_path, capsys, monkeypatch, *extra):
        import json

        from lucille.cobol.cli.parse import main

        path = tmp_path / "j.jcl"
        path.write_text(self.JCL)
        monkeypatch.setattr(
            "sys.argv", ["lucille cobol", "jcl", str(path), "--dd-map", *extra]
        )
        try:
            main()
        except SystemExit as exc:
            assert exc.code in (0, None)
        return json.loads(capsys.readouterr().out)["dd_map"]

    def test_dd_map_is_filtered_by_program(self, tmp_path, capsys, monkeypatch):
        assert self._dd_map(tmp_path, capsys, monkeypatch, "--program", "Q") == {
            "D2": ["Y"]
        }

    def test_dd_map_without_program_is_unfiltered(self, tmp_path, capsys, monkeypatch):
        assert self._dd_map(tmp_path, capsys, monkeypatch) == {
            "D1": ["X"],
            "D2": ["Y"],
        }

    def test_module_is_runnable(self):
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "-m", "lucille.cobol.cli.parse", "le-info", "CEEDAYS"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0
        assert "CEEDAYS" in proc.stdout


HEADER_FIRST = """\
       01  CKN-PROP-HDR.
           05  FILLER              PIC X(2).
       01  CKN-PROP-REC.
           05  CKN-ID              PIC 9(8).
           05  CKN-NAME            PIC X(20).
"""


FD_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CKNPROP.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT PFILE ASSIGN TO PFILE.
       DATA DIVISION.
       FILE SECTION.
       FD  PFILE
           RECORD CONTAINS 28 CHARACTERS.
       01  P-REC-SHORT             PIC X(2).
       01  P-REC-LONG.
           05  P-ID                PIC 9(8).
           05  P-NAME              PIC X(20).
       PROCEDURE DIVISION.
           STOP RUN.
"""


SKIPPED_FIELDS = """\
       01  MES-REC.
           05  MES-ID              PIC 9(6).
           05  FILLER              PIC X(4).
           05  MES-TAB OCCURS 15 TIMES.
               10 MES-V            PIC 9(3).
           05  MES-CODE            PIC X(3).
           05  MES-ALT REDEFINES MES-CODE PIC 9(3).
           05  MES-AMT             PIC S9(5)V99 COMP-3.
           05  MES-LAST            PIC X(5).
"""


def _run_5(argv: list[str]) -> None:
    import sys

    saved = sys.argv
    sys.argv = ["lucille cobol", *argv]
    try:
        cli_main()
    except SystemExit as exc:
        assert exc.code in (0, None), argv
    finally:
        sys.argv = saved


def _decoded_rows(image_path, copybook_path, capsys) -> list[dict[str, str]]:
    capsys.readouterr()
    _run_5(["decode", str(image_path), "--copybook", str(copybook_path)])
    return list(csv.DictReader(io.StringIO(capsys.readouterr().out)))


class TestRoundTripPicksOneRecord:
    def test_record_image_skips_an_all_filler_header_like_decode(
        self, tmp_path, capsys
    ):
        copybook = tmp_path / "CKN.cpy"
        copybook.write_text(HEADER_FIRST)
        image = tmp_path / "ckn.bin"
        _run_5(
            ["gen-data", str(copybook), "--rows", "5", "--seed", "1"]
            + ["--format", "record", "-o", str(image)]
        )
        assert image.stat().st_size == 5 * 28
        rows = _decoded_rows(image, copybook, capsys)
        assert len(rows) == 5
        assert list(rows[0]) == ["CKN-ID", "CKN-NAME"]

    def test_list_views_reports_the_fd_lrecl_it_frames_at(self, tmp_path, capsys):
        program = tmp_path / "CKNPROP.cbl"
        program.write_text(FD_PROGRAM)
        capsys.readouterr()
        _run_5(["decode", "--copybook", str(program), "--list-views"])
        views = json.loads(capsys.readouterr().out)
        assert views["record_name"] == "P-REC-SHORT"
        assert views["record_length"] == 2
        assert views["framing_length"] == 28
        assert views["lrecl"] == 28

    def test_list_views_without_an_lrecl_has_no_lrecl_key(self, tmp_path, capsys):
        copybook = tmp_path / "CKN.cpy"
        copybook.write_text(HEADER_FIRST)
        capsys.readouterr()
        _run_5(["decode", "--copybook", str(copybook), "--list-views"])
        views = json.loads(capsys.readouterr().out)
        assert views["framing_length"] == 28
        assert "lrecl" not in views


class TestSameSeedSameValues:
    def _csv_and_decoded(self, tmp_path, capsys, extra: list[str]):
        copybook = tmp_path / "MES.cpy"
        copybook.write_text(SKIPPED_FIELDS)
        base = ["gen-data", str(copybook), "--rows", "5", "--seed", "7"]
        capsys.readouterr()
        _run_5(base + extra)
        generated = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
        image = tmp_path / "mes.bin"
        _run_5(base + extra + ["--format", "record", "-o", str(image)])
        return generated, _decoded_rows(image, copybook, capsys)

    def _assert_shared_columns_agree(self, generated, decoded):
        assert len(generated) == len(decoded) == 5
        shared = [c for c in generated[0] if c in decoded[0]]
        assert "MES-LAST" in shared and "MES-AMT" in shared
        for left, right in zip(generated, decoded, strict=True):
            for column in shared:
                assert left[column].strip() == right[column].strip(), column

    def test_capped_occurs_does_not_shift_later_fields(self, tmp_path, capsys):
        generated, decoded = self._csv_and_decoded(
            tmp_path, capsys, ["--max-occurs", "3"]
        )
        self._assert_shared_columns_agree(generated, decoded)

    def test_included_redefines_does_not_shift_later_fields(self, tmp_path, capsys):
        generated, decoded = self._csv_and_decoded(
            tmp_path, capsys, ["--include-redefines"]
        )
        self._assert_shared_columns_agree(generated, decoded)


def _run_6(argv: list[str]) -> int:
    saved = sys.argv
    sys.argv = ["lucille cobol", *argv]
    try:
        cli_main()
    except SystemExit as exc:
        return int(exc.code or 0)
    finally:
        sys.argv = saved
    return 0


class TestLeInfoUnknownNames:
    def test_known_names_answered_beside_an_unknown_one(self, capsys):
        assert _run_6(["le-info", "CEEDAYS", "PIC", "--compact"]) == 0
        captured = capsys.readouterr()
        answer = json.loads(captured.out)
        assert [e["name"] for e in answer["entries"]] == ["CEEDAYS"]
        assert answer["unknown"] == ["PIC"]
        assert "reserved word" in captured.err

    def test_only_unknown_names_still_fail(self, capsys):
        assert _run_6(["le-info", "PIC"]) == 2
        assert "a COBOL reserved word" in capsys.readouterr().err
