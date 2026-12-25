"""The ``lucille`` controller: it picks the language and hands the rest of the
command line to ``lucille.<lang>.api.main``. Each language's own tests cover its
verbs; ``test_command_golden.py`` pins every command path's usage line."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import lucille.cli as controller
from lucille import __version__
from lucille.cli import main

COBOL_SRC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PGM PIC X(8) VALUE 'DYNPGM'.
       COPY CUSTREC.
       PROCEDURE DIVISION.
           CALL 'SUBPGM'.
           CALL WS-PGM.
           STOP RUN.
"""

JCL_SRC = """\
//MYJOB    JOB (ACCT),'TEST'
//STEP1    EXEC PGM=MAINPGM
//IN       DD DSN=MY.INPUT,DISP=SHR
//STEP2    EXEC MYPROC
"""

ASM_SRC = """\
MYPGM    CSECT
         CALL  SUBPGM
         EXEC  CICS LINK PROGRAM('CICSPGM')
         END
"""


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


class _Recorder:
    """Stands in for a language's ``main`` and records how it was called."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, argv: list[str], prog: str = "", **_: object) -> int:
        self.calls.append((list(argv), prog))
        return 7


@pytest.mark.parametrize(
    ("argv", "module", "expected"),
    [
        (
            ["cobol", "parse", "a.cbl"],
            "lucille.cobol.api",
            (["parse", "a.cbl"], "lu cobol"),
        ),
        (
            ["jcl", "analyze", "steps", "j"],
            "lucille.jcl.api",
            (["analyze", "steps", "j"], "lu jcl"),
        ),
        (
            ["jcl", "analyze", "steps", "-o", "out.json", "j.jcl"],
            "lucille.jcl.api",
            (["analyze", "steps", "-o", "out.json", "j.jcl"], "lu jcl"),
        ),
        (
            ["jcl", "deps", "--json", "-o", "o", "j.jcl"],
            "lucille.jcl.api",
            (["deps", "--json", "-o", "o", "j.jcl"], "lu jcl"),
        ),
        (
            ["jcl", "lint", "--proc-path", "p", "j.jcl"],
            "lucille.jcl.api",
            (["lint", "--proc-path", "p", "j.jcl"], "lu jcl"),
        ),
        (
            ["asm", "deps", "a.asm"],
            "lucille.asm.api",
            (["deps", "a.asm"], "lu asm"),
        ),
        (
            ["pl1", "deps", "p.pli"],
            "lucille.pl1.api",
            (["deps", "p.pli"], "lu pl1"),
        ),
        (["mock", "run", "x"], "lucille.mock.api", (["run", "x"], "lu mock")),
        (
            ["jcl", "analyze", "programs", "j.jcl"],
            "lucille.cobol.api",
            (["jcl", "analyze", "programs", "j.jcl"], "lu"),
        ),
        (["config", "x"], "lucille.cobol.api", (["config", "x"], "lu")),
        (["ask", "x"], "lucille.cobol.api", (["ask", "x"], "lu")),
        (["init", "x"], "lucille.cobol.api", (["init", "x"], "lu")),
        (["defs", "x"], "lucille.cobol.api", (["defs", "x"], "lu")),
        (["mcp", "--root", "x"], "lucille.mcp.api", (["--root", "x"], "lu mcp")),
        (
            ["bench", "repo", "--quick"],
            "lucille.workspace.api",
            (["repo", "--quick"], "lu bench"),
        ),
    ],
)
def test_each_command_goes_to_its_language(
    argv: list[str],
    module: str,
    expected: tuple[list[str], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    attr = "bench_main" if argv[0] == "bench" else "main"
    monkeypatch.setattr(f"{module}.{attr}", recorder)
    assert main(argv) == 7
    assert recorder.calls == [expected]


def test_the_language_exit_code_is_returned_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("lucille.pl1.api.main", lambda argv, prog: 1)
    assert main(["pl1", "parse", "p.pli"]) == 1


# -- help, version, errors ---------------------------------------------------


def test_top_help_and_bare_invocation(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "usage: lu <command>" in out
    for name in [*controller.GROUPS, *controller.TOP]:
        assert name in out
    assert main([]) == 2


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"lucille {__version__}"


@pytest.mark.parametrize("group", list(controller.GROUPS))
def test_group_help_lists_the_language_verbs(
    group: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([group, "--help"]) == 0
    out = capsys.readouterr().out
    assert f"usage: lu {group} <verb>" in out
    verbs = controller.command_help(group)
    assert verbs
    for words, text in verbs.items():
        assert words in out
        assert text in out
    assert main([group]) == 2


def test_jcl_help_lists_the_cobol_run_programs_verb() -> None:
    helps = list(controller.command_help("jcl"))
    assert helps.index("analyze programs") == helps.index("lint") - 1
    assert "show" not in helps


def test_mock_help_is_mock_s_own_list() -> None:
    from lucille.mock import api as mock_api

    listed = controller.command_help("mock")
    assert listed == mock_api.command_help()
    assert list(listed) == ["setup", "init", "run", "report", "app", "screens"]


def test_mock_help_names_the_other_commands_on_one_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lucille.mock import api as mock_api

    assert main(["mock", "--help"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "More: " + ", ".join(mock_api.more_commands()) + "." in out
    for hidden in ("fixtures", "debug", "journal", "runner", "doctor", "collect"):
        assert hidden not in out


def test_unknown_command_and_verb(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["cobolx"]) == 2
    assert "unknown command 'cobolx'" in capsys.readouterr().err
    assert main(["jcl", "frobnicate"]) == 2
    assert "unknown verb 'frobnicate'" in capsys.readouterr().err
    assert main(["asm", "frobnicate"]) == 2
    assert "invalid choice: 'frobnicate'" in capsys.readouterr().err


@pytest.mark.parametrize("old", ["analyze", "mcp"])
def test_mock_analyze_and_mcp_are_gone(old: str) -> None:
    assert main(["mock", old]) == 2


def test_old_commands_are_not_installed() -> None:
    import tomllib

    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text())["project"]["scripts"]
    assert scripts == {"lu": "lucille.cli:run"}


def test_run_exits_with_main_s_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["lu", "--version"])
    with pytest.raises(SystemExit) as exc:
        controller.run()
    assert exc.value.code == 0


# -- end to end: each language runs through the controller ----------------------


@pytest.fixture
def sources(tmp_path: Path) -> dict[str, Path]:
    files = {
        "cobol": tmp_path / "MAINPGM.cbl",
        "jcl": tmp_path / "MYJOB.jcl",
        "asm": tmp_path / "MYPGM.asm",
        "pl1": tmp_path / "P.pli",
    }
    files["cobol"].write_text(COBOL_SRC)
    files["jcl"].write_text(JCL_SRC)
    files["asm"].write_text(ASM_SRC)
    files["pl1"].write_text("P: PROC OPTIONS(MAIN);\n  CALL SUB1;\nEND P;\n")
    return files


def test_cobol_deps(
    sources: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["cobol", "deps", str(sources["cobol"])]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["calls"] == ["SUBPGM"]
    assert out["dynamic_calls"] == ["WS-PGM"]
    assert out["copybooks"] == ["CUSTREC"]


def test_cobol_parse_runs(
    sources: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["cobol", "parse", str(sources["cobol"]), "--no-config"]) in (0, 2)
    assert '"program_id": "MAINPGM"' in capsys.readouterr().out


def test_jcl_deps(sources: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["jcl", "deps", str(sources["jcl"])]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["job"] == "MYJOB"
    assert out["programs"] == ["MAINPGM"]
    assert out["procedures"] == ["MYPROC"]


def test_jcl_analyze_steps(
    sources: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["jcl", "analyze", "steps", str(sources["jcl"])]) == 0
    assert "STEP1" in capsys.readouterr().out


def test_jcl_profile_top_n_before_file(
    sources: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """The old controller mistook ``--profile-top-n``'s value for FILE."""
    argv = ["jcl", "analyze", "steps", "--profile", "--profile-top-n", "5"]
    assert main([*argv, str(sources["jcl"])]) == 0
    assert "STEP1" in capsys.readouterr().out


def test_jcl_analyze_programs_runs_through_cobol(
    sources: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["jcl", "analyze", "programs", "--help"]) == 0
    assert "usage: lu jcl analyze programs" in capsys.readouterr().out
    assert main(["jcl", "analyze", "programs", str(sources["jcl"])]) == 0
    assert "MAINPGM" in capsys.readouterr().out


def test_asm_parse_and_deps(
    sources: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["asm", "parse", str(sources["asm"])]) == 0
    assert json.loads(capsys.readouterr().out)["success"] is True
    assert main(["asm", "deps", str(sources["asm"])]) == 0
    targets = {d["target"] for d in json.loads(capsys.readouterr().out)["dependencies"]}
    assert {"SUBPGM", "CICSPGM"} <= targets


@pytest.mark.parametrize("verb", ["lint", "analyze"])
def test_asm_unsupported_verbs_exit_2(
    verb: str, sources: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["asm", verb, str(sources["asm"])]) == 2
    assert "not yet supported" in capsys.readouterr().err


def test_deps_verbs_exit_2_on_a_missing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = str(tmp_path / "nope")
    for argv in (["cobol", "deps"], ["jcl", "deps"], ["asm", "parse"]):
        assert main([*argv, missing]) == 2
    assert "file not found" in capsys.readouterr().err


def test_pl1_deps(sources: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["pl1", "deps", str(sources["pl1"])]) == 0
    assert "SUB1" in capsys.readouterr().out


def test_pl1_flags_after_the_verb(
    sources: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["pl1", "parse", str(sources["pl1"]), "--indent", "0"]) in (0, 1)
    assert "\n" not in capsys.readouterr().out.strip()


def test_mock_help_runs(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["mock", "doctor", "--help"]) == 0
    assert "lu mock doctor" in capsys.readouterr().out


def test_prog_names_in_usage(capsys: pytest.CaptureFixture[str]) -> None:
    main(["jcl", "lint", "--help"])
    assert "lu jcl lint" in capsys.readouterr().out
    main(["cobol", "analyze", "dead-code", "--help"])
    assert "lu cobol analyze dead-code" in capsys.readouterr().out


def test_jcl_deps_walks_if_blocks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    job = tmp_path / "IFJOB.jcl"
    job.write_text(
        "//IFJOB    JOB (ACCT),'X'\n"
        "//STEP1    EXEC PGM=FIRST\n"
        "//CHK      IF (STEP1.RC = 0) THEN\n"
        "//STEP2    EXEC PGM=SECOND\n"
        "//         ENDIF\n"
    )
    assert main(["jcl", "deps", str(job)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["programs"] == ["FIRST", "SECOND"]


def test_help_moves_no_mock_state(tmp_path: Path) -> None:
    old = tmp_path / ".mockymock"
    old.mkdir()
    for argv in (["mock", "--help"], ["mock", "run", "--help"], ["mcp", "--help"]):
        main(argv)
    assert old.is_dir()
    assert not (tmp_path / ".lucille" / "mock").exists()


# -- lu config migrate (lucille.core.config.migrate_command) -------------------


def test_config_migrate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "cobol.yml").write_text("lint:\n  fail_on: error\n", encoding="utf-8")
    assert main(["config", "migrate", str(tmp_path), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "[cobol.lint]" in out
    assert not (tmp_path / "lucille.toml").exists()
    assert main(["config", "migrate", str(tmp_path)]) == 0
    assert "[cobol.lint]" in (tmp_path / "lucille.toml").read_text(encoding="utf-8")
    assert main(["config", "migrate", str(tmp_path)]) == 2
    assert "already exists" in capsys.readouterr().err


def test_config_migrate_drops_empty_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # #75: an empty YAML key (null) is left out instead of a traceback.
    import tomllib

    (tmp_path / "cobol.yml").write_text(
        "project:\n  copybook_path:\n    - copybooks\nlint:\n  fail_on: error\n"
        "  select:\n",
        encoding="utf-8",
    )
    assert main(["config", "migrate", str(tmp_path), "--dry-run"]) == 0
    tables = tomllib.loads(capsys.readouterr().out)
    assert tables["cobol"]["lint"] == {"fail_on": "error"}


def test_config_migrate_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["config", "migrate", str(tmp_path)]) == 2
    assert "no old config file" in capsys.readouterr().err
    (tmp_path / "cobol.yml").write_text("lint: [unclosed\n", encoding="utf-8")
    assert main(["config", "migrate", str(tmp_path)]) == 2
    assert "error:" in capsys.readouterr().err
    assert main(["config", "migrate", "--bogus"]) == 2
