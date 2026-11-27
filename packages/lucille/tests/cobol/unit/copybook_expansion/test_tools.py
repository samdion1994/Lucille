"""Copybook expansion as other commands see it: impact, data items, MCP and field impact."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.cli.parse import main
from lucille.cobol.config.project import ProjectConfig

# Import modules under test
from lucille.workspace.agent import CobolTools, Workspace


def _run(argv: list[str], capsys) -> tuple[int, str, str]:
    with patch.object(sys, "argv", ["lucille cobol", "--no-config", *argv]):
        try:
            main()
            code = 0
        except SystemExit as exc:
            code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_copybook_impact_with_a_missing_file_exits_2_issue_325(
    tmp_path: Path, capsys
) -> None:
    code, out, _ = _run(
        ["copybook-impact", "X", str(tmp_path / "nope.cbl"), "--workers", "1"], capsys
    )
    assert code == 2
    assert json.loads(out)["member"] == "X"


# Issue #536: ``data-items`` and MCP ``record_layout`` parsed a bare
# copybook as a program with no divisions, so ``data-items`` printed
# ``"items": []`` and exited 0 and ``record_layout`` answered ``found: false``
# -- though gen-data / decode take the same file.  Both now wrap a fragment
# the way gen-data does, and cite the copybook's own lines.

COPYBOOK = (
    "       01  REC.\n"
    "           05  HDR       PIC X(2).\n"
    "           05  BODY      PIC X(10).\n"
    "           05  BODY-N    REDEFINES BODY.\n"
    "               10 BN-A   PIC 9(4).\n"
    "               10 BN-B   PIC 9(6).\n"
    "           05  TAIL      PIC X(3).\n"
)


EXPECTED = {
    "REC": (0, 15),
    "HDR": (0, 2),
    "BODY": (2, 10),
    "BODY-N": (2, 10),
    "BN-A": (2, 4),
    "BN-B": (6, 6),
    "TAIL": (12, 3),
}


def _run_2(argv: list[str]) -> int:
    saved = sys.argv
    sys.argv = ["lucille cobol", *argv]
    try:
        main()
    except SystemExit as exc:
        return int(exc.code or 0)
    finally:
        sys.argv = saved
    return 0


def test_data_items_lays_out_a_bare_copybook_issue_536(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "rd.cpy"
    path.write_text(COPYBOOK)
    assert _run_2(["--no-config", "data-items", str(path)]) == 0
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    got = {
        item["name"]: (item["byte_offset"], item["byte_length"])
        for item in output["items"]
    }
    assert got == EXPECTED
    assert "error" not in captured.err


def test_data_items_without_a_data_division_fails_issue_536(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "nodata.cbl"
    path.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. NODATA.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n"
    )
    assert _run_2(["--no-config", "data-items", str(path)]) != 0
    assert "no DATA DIVISION" in capsys.readouterr().err


def test_mcp_record_layout_answers_for_a_copybook_issue_536(tmp_path: Path) -> None:
    (tmp_path / "rd.cpy").write_text(COPYBOOK)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    result = tools.record_layout("rd.cpy", "REC")
    answer = result["answer"]
    assert answer["found"] is True
    (record,) = answer["records"]
    assert (record["byte_offset"], record["byte_length"]) == (0, 15)
    fields = {field["name"]: field for field in record["fields"]}
    assert (fields["BN-B"]["byte_offset"], fields["BN-B"]["byte_length"]) == (6, 6)
    # Locations are the copybook's own lines, not the skeleton's.
    assert fields["TAIL"]["declared_at"]["file"].endswith("rd.cpy")
    assert fields["TAIL"]["declared_at"]["line"] == 7
    assert "partial-parse" not in [c["kind"] for c in result["caveats"]]


def test_mcp_says_a_wrapped_copybook_is_not_a_program_issue_536(tmp_path: Path) -> None:
    # The skeleton's PROGRAM-ID, empty PROCEDURE DIVISION and "every field
    # unused" are not facts about any program: every answer says so.
    (tmp_path / "rd.cpy").write_text(COPYBOOK)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    for result in (
        tools.lint("rd.cpy"),
        tools.program_brief("rd.cpy"),
        tools.record_layout("rd.cpy", "REC"),
    ):
        kinds = [c["kind"] for c in result["caveats"]]
        assert "incomplete-analysis" in kinds
        assert any("is a copybook" in c["detail"] for c in result["caveats"])


def test_mcp_does_not_wrap_a_program_file_issue_536(tmp_path: Path) -> None:
    # A .cbl with no division header is a broken program, not a copybook:
    # the codebase indexes must not list a made-up COPYBOOK-LAYOUT program.
    (tmp_path / "frag.cbl").write_text(COPYBOOK)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    programs = tools.codebase_overview()["answer"]["programs"]
    assert "COPYBOOK-LAYOUT" not in [p["program"] for p in programs]


SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "lineage"


def test_field_impact_follows_an_icetool_copy_issue_566(
    monkeypatch, capsys, tmp_path
) -> None:
    jcl = tmp_path / "j4.jcl"
    jcl.write_text(
        "//J4       JOB (ACCT),'X',CLASS=A\n"
        "//S1       EXEC PGM=WRITER\n"
        "//INFILE   DD DSN=PROD.TRAN.DAILY,DISP=SHR\n"
        "//OUTFILE  DD DSN=PROD.D.FILE,DISP=(NEW,CATLG)\n"
        "//COPY     EXEC PGM=ICETOOL\n"
        "//TOOLMSG  DD SYSOUT=*\n"
        "//DFSMSG   DD SYSOUT=*\n"
        "//INDD     DD DSN=PROD.D.FILE,DISP=SHR\n"
        "//OUTDD    DD DSN=PROD.E.FILE,DISP=(NEW,CATLG)\n"
        "//TOOLIN   DD *\n"
        "  COPY FROM(INDD) TO(OUTDD)\n"
        "/*\n"
        "//S2       EXEC PGM=READER\n"
        "//FEEIN    DD DSN=PROD.E.FILE,DISP=SHR\n"
        "//MASTER   DD DSN=PROD.MASTER,DISP=SHR\n"
        "//S3       EXEC PGM=IKJEFT01\n"
        "//IN       DD DSN=PROD.H.FILE,DISP=SHR\n"
        "//SYSTSIN  DD DSN=PROD.CNTL(RUNRDR),DISP=SHR\n"
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "lucille cobol",
            "--no-config",
            "field-impact",
            "WS-AMT",
            str(SAMPLES / "WRITER.cbl"),
            str(SAMPLES / "READER.cbl"),
            "--program",
            "WRITER",
            "--jcl",
            str(jcl),
            "--workers",
            "1",
        ],
    )
    main()
    out = json.loads(capsys.readouterr().out)
    assert "PROD.E.FILE" in out["datasets"]
    assert any("READER" == p for p in out["programs"])
    assert any("SYSTSIN is not in-stream" in c for c in out["caveats"]), out["caveats"]
