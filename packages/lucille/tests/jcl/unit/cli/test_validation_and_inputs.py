"""lucille jcl: display, exit codes, globs, stdin, OS errors and control statements."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

import lucille.jcl as jp
from lucille.cli import main as cli_main
from lucille.jcl import Severity, parse_jcl, validate_jcl
from lucille.jcl.cli import main
from lucille.jcl.program_profiles import analyze_job

_JOB = "//J JOB (A),'X'\n"


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    rc = main(argv)
    return rc, capsys.readouterr().out


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


# ---------------------------------------------------------------------------
# 6. Step / DD display
# ---------------------------------------------------------------------------

_DISPLAY_JCL = (
    _JOB + "//G EXEC PGM=IEBGENER\n//SYSPRINT DD DUMMY\n//SYSUT1 DD *\nX\n/*\n"
    "//SYSUT2 DD SYSOUT=(A,INTRDR)\n"
)


# ---------------------------------------------------------------------------
# 8. --validate exit code: --fail-on, default warning
# ---------------------------------------------------------------------------

_WARN_ONLY = _JOB + "//A EXEC PGM=X\n//A EXEC PGM=Y\n"


_WITH_ERROR = _JOB + "//A EXEC PGM=X\n//D DD DSN=X,DISP=BOGUS\n"


@pytest.mark.unit
class TestDisplay:
    def test_step_detail_shows_dummy_and_sysout_sublist(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        jcl = _write(tmp_path, "g.jcl", _DISPLAY_JCL)
        rc, out = _run([str(jcl), "G"], capsys)
        assert rc == 0
        lines = [line.strip() for line in out.splitlines()]
        assert "SYSPRINT     DUMMY" in lines
        assert "SYSUT2       SYSOUT=(A,INTRDR)" in lines
        assert "['A', 'INTRDR']" not in out

    def test_dd_detail_shows_sysout_sublist(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        jcl = _write(tmp_path, "g.jcl", _DISPLAY_JCL)
        rc, out = _run([str(jcl), "G.SYSUT2"], capsys)
        assert rc == 0
        assert "SYSOUT=(A,INTRDR)" in out


@pytest.mark.unit
class TestValidateExitCode:
    @pytest.mark.parametrize("fmt", [[], ["--json"], ["--format", "sarif"]])
    def test_warning_alone_fails_by_default(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], fmt: list[str]
    ) -> None:
        jcl = _write(tmp_path, "w.jcl", _WARN_ONLY)
        assert _run([str(jcl), "--validate", *fmt], capsys)[0] == 1
        rc, _ = _run([str(jcl), "--validate", "--fail-on", "error", *fmt], capsys)
        assert rc == 0

    def test_fail_on_warning_fails_on_warning(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        jcl = _write(tmp_path, "w.jcl", _WARN_ONLY)
        rc, _ = _run([str(jcl), "--validate", "--fail-on", "warning"], capsys)
        assert rc == 1

    def test_json_valid_ignores_warnings(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        jcl = _write(tmp_path, "w.jcl", _WARN_ONLY)
        _, out = _run([str(jcl), "--validate", "--json"], capsys)
        doc = json.loads(out)
        assert doc["valid"] is True
        assert doc["errors"][0]["severity"] == "WARNING"

    def test_error_exits_one(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        jcl = _write(tmp_path, "e.jcl", _WITH_ERROR)
        rc, out = _run([str(jcl), "--validate", "--json"], capsys)
        assert rc == 1
        assert json.loads(out)["valid"] is False

    def test_directory_validate_follows_fail_on(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _write(tmp_path, "w.jcl", _WARN_ONLY)
        assert _run([str(tmp_path), "--validate"], capsys)[0] == 1
        assert _run([str(tmp_path), "--validate", "--fail-on", "error"], capsys)[0] == 0
        _write(tmp_path, "e.jcl", _WITH_ERROR)
        assert _run([str(tmp_path), "--validate"], capsys)[0] == 1


JOB = "//MYJOB    JOB (ACCT),'X'\n//S1       EXEC PGM=IEFBR14\n"


VERBS = [
    ["jcl", "lint"],
    ["jcl", "check", "syntax"],
    ["jcl", "analyze", "lineage"],
]


@pytest.fixture
def jobs(tmp_path: Path) -> Path:
    (tmp_path / "MYJOB.jcl").write_text(JOB)
    return tmp_path


def _bad_patterns(jobs: Path) -> list[str]:
    return [str(jobs / "*.jcl"), "/tmp/*.jcl", ""]


@pytest.mark.unit
@pytest.mark.parametrize("verb", VERBS, ids=lambda v: " ".join(v[1:]))
@pytest.mark.parametrize("which", [0, 1, 2], ids=["absolute", "rooted", "empty"])
def test_bad_glob_is_a_usage_error_issue_147(
    verb: list[str], which: int, jobs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pattern = _bad_patterns(jobs)[which]
    code = cli_main([*verb, str(jobs), "--glob", pattern])
    err = capsys.readouterr().err
    assert code == 2
    assert "Traceback" not in err
    assert "--glob" in err and repr(pattern) in err


@pytest.mark.unit
def test_a_good_glob_beside_a_bad_one_is_still_refused_issue_147(
    jobs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli_main(["jcl", "lint", str(jobs), "--glob", "*.jcl", "--glob", ""])
    assert code == 2
    assert "empty" in capsys.readouterr().err


@pytest.mark.unit
def test_relative_globs_still_work_issue_147(
    jobs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["jcl", "check", "syntax", str(jobs), "--glob", "*.jcl"]) == 0
    capsys.readouterr()


# --- #132 -------------------------------------------------------------------

BAD = "//J1 JOB (A),'X'\nJUNK ONE\nJUNK TWO\n"


class _Stdin:
    def __init__(self, data: bytes) -> None:
        self.buffer = io.BytesIO(data)


# --- #131 -------------------------------------------------------------------


@pytest.fixture
def job_file(tmp_path: Path) -> str:
    path = tmp_path / "a.jcl"
    path.write_text("//J1 JOB\n//S1 EXEC PGM=A\n//DD1 DD DSN=A.B,DISP=SHR\n")
    return str(path)


# --- #133 -------------------------------------------------------------------

NAMES = """\
//J JOB (A),B
//SQL EXEC PGM=X
//LINT DD DSN=A.B,DISP=SHR
//STEPS EXEC PGM=Y
//DETECT DD DSN=C.D,DISP=SHR
"""


@pytest.fixture
def names_file(tmp_path: Path) -> str:
    path = tmp_path / "e.jcl"
    path.write_text(NAMES)
    return str(path)


@pytest.mark.unit
def test_cli_reads_stdin_dash(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _Stdin(b"//J1 JOB\n//S1 EXEC PGM=A\n"))
    assert main(["-", "steps"]) == 0
    assert "S1" in capsys.readouterr().out


@pytest.mark.unit
def test_cli_validate_stdin_reports_every_error(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _Stdin(BAD.encode()))
    assert main(["-", "--validate", "--json"]) == 1
    lines = {e["line"] for e in json.loads(capsys.readouterr().out)["errors"]}
    assert {2, 3} <= lines


@pytest.mark.unit
def test_cli_detect_stdin(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _Stdin(b"//P PROC\n//S EXEC PGM=A\n"))
    assert main(["-", "detect", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"file_type": "PROC", "path": "-"}


@pytest.mark.unit
def test_uppercase_step_name_wins_over_query_word(names_file, capsys):
    assert main([names_file, "SQL", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "SQL"


@pytest.mark.unit
def test_steps_step_name(names_file, capsys):
    assert main([names_file, "STEPS", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["program"] == "Y"


@pytest.mark.unit
def test_lowercase_words_stay_queries(names_file, capsys):
    assert main([names_file, "steps"]) == 0
    out = capsys.readouterr().out
    assert "SQL" in out and "STEPS" in out
    assert main([names_file, "detect"]) == 0
    assert capsys.readouterr().out.strip() == "JCL"


@pytest.mark.unit
def test_uppercase_word_with_no_such_name_is_a_query(job_file, capsys):
    assert main([job_file, "STEPS"]) == 0
    assert "S1" in capsys.readouterr().out
    assert main([job_file, "DETECT"]) == 0
    assert capsys.readouterr().out.strip() == "JCL"


@pytest.mark.unit
def test_uppercase_detect_on_unparseable_file(tmp_path, capsys):
    path = tmp_path / "junk.txt"
    path.write_text("not jcl\n")
    assert main([str(path), "DETECT"]) == 0
    assert capsys.readouterr().out.strip() == "UNKNOWN"


@pytest.mark.unit
class TestCliOsErrors:
    """Issue #65 item 4."""

    @pytest.mark.parametrize(
        "extra", [[], ["steps"], ["--validate"], ["detect"], ["--json"]]
    )
    def test_directory_argument_is_a_clean_error(self, tmp_path, capsys, extra):
        from lucille.jcl.cli import main

        assert main([str(tmp_path), *extra]) == 2
        err = capsys.readouterr().err
        assert err.startswith("lucille jcl: error: ")
        assert "Traceback" not in err

    def test_unreadable_file_is_a_clean_error(self, tmp_path, capsys, monkeypatch):
        from lucille.jcl import cli

        path = tmp_path / "job.jcl"
        path.write_text("//J JOB\n")

        def _denied(*args, **kwargs):
            raise PermissionError(13, "Permission denied", str(path))

        monkeypatch.setattr(cli, "parse_jcl", _denied)
        assert cli.main([str(path)]) == 2
        assert "Permission denied" in capsys.readouterr().err


def _step(src: str):  # type: ignore[no-untyped-def]
    (result,) = analyze_job(jp.parse_jcl(src))
    return result


@pytest.mark.unit
class TestFtpPasswords:
    """#209: raw_control masks every password the notes already hide."""

    def test_login_reply_password_is_masked(
        self, tmp_path: object, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pathlib import Path

        from lucille.jcl.cli import main

        src = (
            "//FTPJOB JOB (ACCT),'FTP',CLASS=A\n"
            "//STEP1 EXEC PGM=FTP,PARM='remote.example.com (EXIT'\n"
            "//INPUT DD *\nbatchusr S3cretPw\nBINARY\n"
            "PUT 'PROD.DATA' data.bin\nQUIT\n/*\n"
        )
        jcl = Path(str(tmp_path)) / "ftp.jcl"
        jcl.write_text(src)
        main([str(jcl), "analyze", "--json"])
        out = capsys.readouterr().out
        assert "S3cretPw" not in out
        assert "batchusr" in out
        result = _step(src)
        assert result.raw_control.splitlines()[0] == "batchusr ********"
        assert "PUT 'PROD.DATA' data.bin" in result.raw_control

    def test_user_and_pass_subcommands_are_masked(self) -> None:
        src = (
            "//J JOB 1\n//S1 EXEC PGM=FTP\n//INPUT DD *\n"
            "OPEN host1\nUSER u1 pw1\nPASS pw2\nGET a b\n/*\n"
        )
        result = _step(src)
        assert result.raw_control.splitlines() == [
            "OPEN host1",
            "USER u1 ********",
            "PASS ********",
            "GET a b",
        ]
        assert "pw1" not in " ".join(result.notes)


@pytest.mark.unit
def test_ikjeft01_sysin_data_is_not_tso_commands():
    """#224: under IKJEFT01, SYSIN is the run program's input; a data record
    with ``CALL x`` is not an invoked program."""
    src = (
        "//DB2J     JOB (ACCT),'DB2',CLASS=A\n"
        "//STEP1    EXEC PGM=IKJEFT01\n"
        "//SYSTSPRT DD SYSOUT=*\n"
        "//SYSTSIN  DD *\n"
        "  DSN SYSTEM(DB2P)\n"
        "  RUN PROGRAM(CUSTRPT) PLAN(CUSTPLAN)\n"
        "  END\n"
        "/*\n"
        "//SYSIN    DD *\n"
        "REGION=EAST  CALL CENTER SUMMARY\n"
        "INCLUDE CALL LOGS FROM 20261101\n"
        "/*\n"
    )
    (result,) = analyze_job(jp.parse_jcl(src))
    assert result.invoked_programs == ["CUSTRPT"]
    assert not any("CENTER" in n or "LOGS" in n for n in result.notes)
    assert "CALL CENTER" not in (result.raw_control or "")
    assert result.summary.startswith("IKJEFT01: 2 ")


class TestControlStatementsRecorded:
    """COMMAND/SCHEDULE/CNTL had empty ``pass`` branches: real statements in
    the job stream with no trace at all in the parsed model."""

    def test_command_and_schedule_are_recorded(self):
        jcl = (
            "//J JOB (A)\n"
            "// SCHEDULE HOLDUNTL=('2024-01-01')\n"
            "// COMMAND 'START XYZ'\n"
            "//S1 EXEC PGM=X\n"
        )
        job = parse_jcl(jcl)
        assert [c.type for c in job.control_statements] == ["SCHEDULE", "COMMAND"]

    def test_cntl_block_records_are_kept_not_merged_into_the_statement(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "//CTL CNTL\n"
            "//  PRINTDEV BUFNO=20\n"
            "//  ENDCNTL\n"
            "//D1 DD SYSOUT=*\n"
        )
        job = parse_jcl(jcl)
        cntl = job.control_statements[0]
        assert cntl.type == "CNTL" and cntl.name == "CTL"
        assert cntl.parameters["_records"] == ["//  PRINTDEV BUFNO=20"]
        # The block must not have swallowed the DD that follows it.
        assert job.steps[0].get_dd("D1") is not None

    def test_unterminated_cntl_block_ends_at_the_next_statement_and_warns(self):
        jcl = "//J JOB (A)\n//CTL CNTL\n//S1 EXEC PGM=IEFBR14\n"
        job = parse_jcl(jcl)
        assert [s.name for s in job.steps] == ["S1"]
        assert any("no matching ENDCNTL" in w for w in job.warnings)


DUP_STEP_JCL = "//J JOB\n//S1 EXEC PGM=A\n//S1 EXEC PGM=B\n"


@pytest.mark.unit
class TestValidateJclReportsStructuralErrors:
    """#57: validate_jcl() must not swallow job.validate() ERROR findings."""

    @pytest.mark.parametrize("level", ["basic", "structure", "semantic"])
    def test_duplicate_step_name_reported_at_every_level(self, level):
        errors = validate_jcl(DUP_STEP_JCL, level=level)
        dup = [e for e in errors if "Duplicate step name: S1" in e.message]
        if level == "basic":
            # A WARNING: z/OS runs the job (JCL Reference, "Rules for names"),
            # and the basic level reports only what fails a strict parse.
            assert dup == []
            return
        assert len(dup) == 1
        assert dup[0].severity == Severity.WARNING

    def test_structure_level_matches_job_validate(self):
        expected = [e.message for e in parse_jcl(DUP_STEP_JCL).validate()]
        got = [e.message for e in validate_jcl(DUP_STEP_JCL, level="structure")]
        assert got == expected

    def test_basic_level_omits_warnings(self):
        # Duplicate DD names are a WARNING finding: only the structure and
        # semantic levels report it; basic reports what fails a strict parse.
        src = "//J JOB\n//S1 EXEC PGM=A\n//D DD DUMMY\n//D DD DUMMY\n"
        structure = validate_jcl(src, level="structure")
        assert any(e.severity == Severity.WARNING for e in structure)
        assert validate_jcl(src, level="basic") == []

    def test_cli_validate_exits_nonzero(self, tmp_path, capsys):
        jcl = tmp_path / "dup.jcl"
        jcl.write_text(DUP_STEP_JCL)
        # A WARNING fails at the default --fail-on (warning); error lets it pass.
        rc = main([str(jcl), "--validate"])
        out = capsys.readouterr().out
        assert rc == 1
        assert "Duplicate step name: S1" in out
        assert "OK - no errors found." not in out
        assert main([str(jcl), "--validate", "--fail-on", "error"]) == 0
