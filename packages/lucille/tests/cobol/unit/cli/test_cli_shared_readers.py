"""lucille cobol: strict bundles, shared readers, DD concatenations and warnings."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.cli import main
from lucille.cobol.preprocess import PreprocessingError
from lucille.cobol.preprocess.copybook_expander import read_program_source
from lucille.workspace.agent import CobolTools, Workspace

_EVALUATE_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EV4.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-CODE   PIC 9(2).
           05 IN-TYPE   PIC X.
           05 IN-AMT    PIC S9(5)V99.
       WORKING-STORAGE SECTION.
       01  WS-OUT       PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-F
           READ IN-F
"""


_TRAILER = """\
           DISPLAY WS-OUT
           CLOSE IN-F
           STOP RUN.
"""


# Control: every arm one equality on the same field -- WHEN OTHER negates to
# a single not_in_set and stays targeted.
EVALUATE_MODELED = (
    _EVALUATE_HEADER
    + """\
           EVALUATE IN-CODE
              WHEN 1
                 MOVE 'ONE' TO WS-OUT
              WHEN 2
                 MOVE 'TWO' TO WS-OUT
              WHEN OTHER
                 MOVE 'OTH' TO WS-OUT
           END-EVALUATE
"""
    + _TRAILER
)


SEARCH_AT_END = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SR1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC.
           05 IN-KEY    PIC X(2).
              88 KEY-ZZ VALUE 'ZZ'.
       WORKING-STORAGE SECTION.
       01  WS-TBL.
           05 WS-ENT OCCURS 3 TIMES INDEXED BY WS-IX.
              10 WS-CODE PIC X(2).
       01  WS-OUT       PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-F
           READ IN-F
           SET WS-IX TO 1
           SEARCH WS-ENT
              AT END MOVE 'NOTFOUND' TO WS-OUT
              WHEN KEY-ZZ
                 MOVE 'ZZ' TO WS-OUT
           END-SEARCH
           DISPLAY WS-OUT
           CLOSE IN-F
           STOP RUN.
"""


# A WHEN OTHER after a THRU range or after arms on different fields used to
# be unmodeled too; it is now the conjunction of one negated conjunct per
# earlier arm (see TestWhenOtherAfterRangesAndMixedFields).
UNMODELED = [
    pytest.param(SEARCH_AT_END, "/AT_END", "AT_END", id="search-at-end"),
]


class TestStrictRefusesTheBundleIssue509:
    @pytest.mark.parametrize(("source", "_suffix", "_label"), UNMODELED)
    def test_strict_exits_2(
        self, source, _suffix, _label, monkeypatch, capsys, tmp_path
    ):
        path = tmp_path / "prog.cbl"
        path.write_text(source)
        monkeypatch.setattr(
            "sys.argv",
            [
                "lucille cobol",
                "--no-config",
                "gen-fixtures",
                str(path),
                "--scenarios",
                "branches",
                "--seed",
                "1",
                "--strict",
                "--compact",
            ],
        )
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2
        assert "precondition not modeled" in capsys.readouterr().err

    def test_strict_passes_when_when_other_is_modeled(
        self, monkeypatch, capsys, tmp_path
    ):
        path = tmp_path / "prog.cbl"
        path.write_text(EVALUATE_MODELED)
        monkeypatch.setattr(
            "sys.argv",
            [
                "lucille cobol",
                "--no-config",
                "gen-fixtures",
                str(path),
                "--scenarios",
                "branches",
                "--seed",
                "1",
                "--strict",
                "--compact",
            ],
        )
        main()
        assert capsys.readouterr().out


SOURCE_2 = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. ENC1.\n"
    "      * Programme de facturation - révision 3\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  WS-A PIC X(5) VALUE 'CAFÉ'.\n"
    "       PROCEDURE DIVISION.\n"
    "           DISPLAY WS-A\n"
    "           STOP RUN.\n"
)


@pytest.fixture
def latin1(tmp_path: Path) -> Path:
    path = tmp_path / "ENC1.cbl"
    path.write_bytes(SOURCE_2.encode("cp1252"))
    return path


def _run_2(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    with patch("sys.argv", ["lucille cobol", *argv]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code in (0, None), capsys.readouterr().err
    captured = capsys.readouterr()
    return captured.out, captured.err


class TestSharedReaderIssue522:
    def test_detected_like_a_copybook(self, latin1: Path) -> None:
        warnings: list[str] = []
        assert read_program_source(str(latin1), warnings=warnings) == SOURCE_2
        assert warnings == []

    def test_a_lossy_decode_is_reported(self, latin1: Path) -> None:
        warnings: list[str] = []
        text = read_program_source(str(latin1), "ascii", warnings=warnings)
        assert "CAF�" in text
        (warning,) = warnings
        assert "Lossy decode" in warning and "--encoding" in warning

    def test_an_unknown_encoding_is_an_error_not_ascii(self, latin1: Path) -> None:
        with pytest.raises(PreprocessingError, match="unknown encoding"):
            read_program_source(str(latin1), "no-such-codec")

    def test_line_ends_read_as_text_mode_did(self, tmp_path: Path) -> None:
        # The readers this replaced opened the file in text mode: CR LF (and
        # a lone CR) came back as LF, so `expand` and the MCP parse never
        # saw a CR. Detection must not change that.
        path = tmp_path / "CRLF.cbl"
        path.write_bytes(SOURCE_2.encode("cp1252").replace(b"\n", b"\r\n"))
        assert read_program_source(str(path)) == SOURCE_2
        path.write_bytes(SOURCE_2.encode("utf-8").replace(b"\n", b"\r"))
        assert read_program_source(str(path)) == SOURCE_2


class TestCliIssue522:
    def test_parse_reads_the_program(
        self, latin1: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out, err = _run_2(["parse", str(latin1), "--compact"], capsys)
        assert "CAFÉ" in json.dumps(json.loads(out), ensure_ascii=False)
        assert "warning" not in err

    def test_encoding_can_be_named(
        self, latin1: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out, _ = _run_2(
            ["parse", str(latin1), "--compact", "--encoding", "latin-1"], capsys
        )
        assert "CAFÉ" in json.dumps(json.loads(out), ensure_ascii=False)

    def test_a_wrong_encoding_warns(
        self, latin1: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _, err = _run_2(
            ["parse", str(latin1), "--compact", "--encoding", "ascii"], capsys
        )
        assert "warning: Lossy decode" in err

    def test_lint_and_analyzers_no_longer_refuse_it(
        self, latin1: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out, _ = _run_2(["lint", str(latin1)], capsys)
        assert json.loads(out)
        out, _ = _run_2(["dead-code", str(latin1)], capsys)
        assert json.loads(out)["program_id"] == "ENC1"


class TestMcpIssue522:
    def test_the_program_is_parsed_and_its_lines_match(self, latin1: Path) -> None:
        tools = CobolTools(Workspace(latin1.parent))
        assert tools.workspace.program("ENC1.cbl").ast is not None
        lines = tools.read_source("ENC1.cbl", line=6, before=0, after=0)
        assert "CAFÉ" in lines["answer"]["lines"][0]["text"]


# #523: ``jcl --dd-map --program X`` filtered the DD names to X's steps but
# kept every other step's datasets under them, so PAYCALC appeared to read
# PAYRPT's input (its own output). Fixed by #493, which builds the map from the
# matching steps' DDs only; this pins the issue's plain ``PGM=`` deck.

DECK_2 = """\
//PAYJOB   JOB (ACCT),'PAY',CLASS=A
//STEP1    EXEC PGM=PAYCALC
//INFILE   DD DSN=PROD.PAY.INPUT,DISP=SHR
//OUTFILE  DD DSN=PROD.PAY.OUT(+1),DISP=(NEW,CATLG),
//            SPACE=(CYL,(1,1)),DCB=(RECFM=FB,LRECL=80)
//STEP2    EXEC PGM=PAYRPT,COND=(4,LT,STEP1)
//INFILE   DD DSN=PROD.PAY.OUT(+1),DISP=SHR
//         DD DSN=PROD.PAY.EXTRA,DISP=SHR
"""


def _dd_map(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    program: str,
) -> dict[str, list[str]]:
    path = tmp_path / "j1.jcl"
    path.write_text(DECK_2)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "lucille cobol",
            "--no-config",
            "jcl",
            str(path),
            "--dd-map",
            "--program",
            program,
        ],
    )
    try:
        main()
    except SystemExit as exc:
        assert not exc.code
    dd_map: dict[str, list[str]] = json.loads(capsys.readouterr().out)["dd_map"]
    return dd_map


def test_shared_ddname_keeps_only_this_programs_datasets_issue_523(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    assert _dd_map(monkeypatch, capsys, tmp_path, "PAYCALC") == {
        "INFILE": ["PROD.PAY.INPUT"],
        "OUTFILE": ["PROD.PAY.OUT(+1)"],
    }


def test_the_other_step_keeps_its_concatenation_issue_523(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    assert _dd_map(monkeypatch, capsys, tmp_path, "PAYRPT") == {
        "INFILE": ["PROD.PAY.OUT(+1)", "PROD.PAY.EXTRA"],
    }


COPYBOOK = """\
       01 UREC.
          05 STATUS-CD PIC X(3).
             88 ST-NEW VALUE 'NEW'.
             88 ST-OLD VALUE 'OLD'.
          05 CUST-KEY PIC 9(4).
          05 REGION PIC X(2) VALUE 'NE'.
          05 FLAG PIC 9 VALUE 1.
"""


def test_cli_warns_on_stderr_issue_526(tmp_path, capsys, monkeypatch) -> None:
    path = tmp_path / "u2.cpy"
    path.write_text(COPYBOOK)
    monkeypatch.setattr(
        "sys.argv",
        ["lucille cobol", "gen-data", str(path), "--rows", "3", "--unique", "NOPE"],
    )
    main()
    assert "warning: unique field NOPE matches no generated field" in (
        capsys.readouterr().err
    )
