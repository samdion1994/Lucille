"""The shared flags on ``lucille jcl`` (lucille.core.cli_flags): output, fail-on,
rule selection, config, discovery, PROC path and the error format."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.jcl import api
from lucille.jcl.checks import lint_main
from lucille.jcl.cli import main

pytestmark = pytest.mark.unit

# Four INFO findings (JCL-LINT-001/004/005/006); WARN_CFG makes JCL-LINT-004
# a WARNING.
JOB = """\
//MYJOB    JOB (ACCT),'X'
//S1       EXEC PGM=IEFBR14
//DD1      DD DSN=PROD.DATA.ONE,DISP=(NEW,CATLG),SPACE=(CYL,(1,1))
"""
WARN_CFG = '[jcl.lint.severity]\n"JCL-LINT-004" = "warning"\n'


@pytest.fixture
def job(tmp_path: Path) -> Path:
    path = tmp_path / "MYJOB.jcl"
    path.write_text(JOB)
    return path


@pytest.fixture
def warn_cfg(tmp_path: Path) -> Path:
    path = tmp_path / "lucille.toml"
    path.write_text(WARN_CFG)
    return path


# -- --fail-on ----------------------------------------------------------------


def test_fail_on_defaults_to_warning(
    job: Path, warn_cfg: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Only INFO findings without the config: they no longer fail.
    assert main([str(job), "lint", "--no-config"]) == 0
    assert main([str(job), "lint", "--no-config", "--fail-on", "info"]) == 1
    # The config raises JCL-LINT-004 to WARNING, which fails by default.
    assert main([str(job), "lint", "--config", str(warn_cfg)]) == 1
    assert (
        main([str(job), "lint", "--config", str(warn_cfg), "--fail-on", "never"]) == 0
    )
    assert lint_main([str(job), "--config", str(warn_cfg)]) == 1
    assert lint_main([str(job), "--config", str(warn_cfg), "--fail-on", "error"]) == 0
    capsys.readouterr()


def test_config_fail_on_never_and_cli_wins(
    job: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "lucille.toml"
    cfg.write_text(
        WARN_CFG.replace(
            "[jcl.lint.severity]",
            '[jcl.lint]\nfail-on = "never"\n\n[jcl.lint.severity]',
        )
    )
    assert lint_main([str(job), "--config", str(cfg)]) == 0
    assert lint_main([str(job), "--config", str(cfg), "--fail-on", "warning"]) == 1
    capsys.readouterr()


def test_bad_fail_on_is_a_usage_error(
    job: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert api.main(["lint", str(job), "--fail-on", "loud"]) == 2
    assert "--fail-on" in capsys.readouterr().err


# -- rule selection ------------------------------------------------------------


def test_select_ignore_min_severity_on_file_lint(
    job: Path, warn_cfg: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = ["--config", str(warn_cfg), "--json"]
    main([str(job), "lint", *cfg])
    codes = {f["code"] for f in json.loads(capsys.readouterr().out)["findings"]}
    assert {"JCL-LINT-001", "JCL-LINT-004", "JCL-LINT-005"} <= codes
    assert main([str(job), "lint", *cfg, "--ignore", "JCL-LINT-004"]) == 0
    capsys.readouterr()
    main([str(job), "lint", *cfg, "--select", "jcl-lint-001,JCL-LINT-005"])
    codes = {f["code"] for f in json.loads(capsys.readouterr().out)["findings"]}
    assert codes == {"JCL-LINT-001", "JCL-LINT-005"}
    main([str(job), "lint", *cfg, "--min-severity", "warning"])
    codes = {f["code"] for f in json.loads(capsys.readouterr().out)["findings"]}
    assert codes == {"JCL-LINT-004"}


def test_min_severity_on_lint_command(
    job: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lint_main([str(job), "--no-config", "--min-severity", "warning"]) == 0
    assert capsys.readouterr().out == "OK - no lint findings.\n"


# -- config --------------------------------------------------------------------


def test_no_config_ignores_the_project_config(
    job: Path, warn_cfg: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(job.parent)
    assert lint_main([str(job)]) == 1  # finds lucille.toml next to the job
    assert lint_main([str(job), "--no-config"]) == 0
    assert api.main(["lint", str(job), "--no-config", "--config", str(warn_cfg)]) == 2
    capsys.readouterr()


def test_config_help_names_lucille_toml(capsys: pytest.CaptureFixture[str]) -> None:
    assert api.main(["lint", "--help"]) == 0
    out = capsys.readouterr().out
    assert "lucille.toml" in out and "--no-config" in out
    assert api.main(["analyze", "--help"]) == 0
    assert "nearest pyproject.toml)" not in capsys.readouterr().out


# -- output --------------------------------------------------------------------


def test_sarif_alias_is_gone(job: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The deprecated --sarif spelling was removed in 2.0.0: --format sarif."""
    with pytest.raises(SystemExit) as exc:
        main([str(job), "lint", "--sarif", "--no-config"])
    assert exc.value.code == 2
    assert "--sarif was removed; use --format sarif" in capsys.readouterr().err


def test_json_and_format_cannot_be_combined(
    job: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert api.main(["analyze", str(job), "--json", "--format", "text"]) == 2
    assert "not allowed with" in capsys.readouterr().err


def test_output_file_and_indent(
    job: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "sub" / "steps.json"
    assert api.main(["analyze", "steps", str(job), "--json", "-o", str(out)]) == 0
    assert capsys.readouterr().out == ""
    assert json.loads(out.read_text())[0]["name"] == "S1"
    text = tmp_path / "steps.txt"
    assert api.main(["analyze", "steps", str(job), "--output", str(text)]) == 0
    assert "S1" in text.read_text()
    assert api.main(["parse", str(job), "--indent", "0"]) == 0
    printed = capsys.readouterr().out
    assert printed.count("\n") == 1 and json.loads(printed)["name"] == "MYJOB"


def test_lint_json_alias_and_indent(
    job: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lint_main([str(job), "--no-config", "--json", "--indent", "0"]) == 0
    printed = capsys.readouterr().out
    assert printed.count("\n") == 1 and json.loads(printed)["count"] == 4


def test_deps_output_and_format(
    job: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "deps.json"
    assert api.main(["deps", str(job), "--format", "json", "-o", str(out)]) == 0
    assert json.loads(out.read_text())["programs"] == ["IEFBR14"]
    assert api.main(["deps", str(job), "--format", "text"]) == 2
    capsys.readouterr()


# -- discovery and --proc-path ------------------------------------------------------


@pytest.fixture
def jobs(tmp_path: Path) -> Path:
    root = tmp_path / "jobs"
    (root / "sub").mkdir(parents=True)
    for name in ("A.jcl", "B.job", "sub/C.jcl", "skip.jcl"):
        (root / name).write_text(JOB.replace("MYJOB", Path(name).stem.upper()))
    return root


def _files(capsys: pytest.CaptureFixture[str]) -> set[str]:
    return {Path(u).name for u in json.loads(capsys.readouterr().out)["files"]}


def test_glob_is_repeatable_and_narrowed(
    jobs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = [str(jobs), "--no-config", "--json"]
    lint_main([*base, "--glob", "*.jcl", "--glob", "*.job"])
    assert _files(capsys) == {"A.jcl", "B.job", "skip.jcl"}
    lint_main([*base, "--glob", "**/*", "--exclude", "skip*"])
    assert _files(capsys) == {"A.jcl", "B.job", "C.jcl"}
    lint_main([*base, "--glob", "**/*", "--extensions", "job"])
    assert _files(capsys) == {"B.job"}
    assert main([str(jobs), "--validate", "--json", "--glob", "*.job"]) == 0
    assert _files(capsys) == {"B.job"}
    assert main([str(jobs), "--json", "--glob", "A*", "--glob", "B*"]) == 0
    assert set(json.loads(capsys.readouterr().out)["jobs"]) == {"A.jcl", "B.job"}


def _proclib(base: Path, procs: dict[str, str]) -> Path:
    lib = base / "SYS1.PROCLIB"
    lib.mkdir(parents=True)
    for name, program in procs.items():
        (lib / f"{name}.jcl").write_text(
            f"//{name} PROC\n//PS       EXEC PGM={program}\n//         PEND\n"
        )
    return base


CALLER = """\
//CALLER   JOB (ACCT),'X'
//S1       EXEC ONE
//S2       EXEC TWO
//S3       EXEC BOTH
"""


def test_proc_path_is_repeatable_first_match_wins(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _proclib(tmp_path / "first", {"ONE": "PGMONE", "BOTH": "FROM1"})
    second = _proclib(tmp_path / "second", {"TWO": "PGMTWO", "BOTH": "FROM2"})
    job = tmp_path / "CALLER.jcl"
    job.write_text(CALLER)
    two = ["--proc-path", str(first), "--proc-path", str(second)]

    argv = ["analyze", "steps", str(job), "--explode", "--json", *two]
    assert api.main(argv) == 0
    programs = {s["program"] for s in json.loads(capsys.readouterr().out)}
    assert programs == {"PGMONE", "PGMTWO", "FROM1"}

    # The order of the flags is the search order.
    swapped = ["--proc-path", str(second), "--proc-path", str(first)]
    assert api.main([*argv[:-4], *swapped]) == 0
    programs = {s["program"] for s in json.loads(capsys.readouterr().out)}
    assert programs == {"PGMONE", "PGMTWO", "FROM2"}

    # One value still works: TWO is then not found.
    assert api.main([*argv[:-4], "--proc-path", str(first)]) == 2
    capsys.readouterr()

    assert lint_main([str(job), "--no-config", *two]) == 0
    assert api.main(["deps", str(job), *two]) == 0
    assert api.main(["check", "syntax", str(job), *two]) == 0
    capsys.readouterr()

    assert main([str(job), "procs", "--list-available", *two]) == 0
    out = capsys.readouterr().out
    assert "SYS1.PROCLIB:" in out
    for name in ("ONE", "TWO", "BOTH"):
        assert f"  {name} *" in out


def test_include_members_are_found_under_any_proc_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = tmp_path / "first"
    first.mkdir()
    second = tmp_path / "second"
    (second / "MY.JCLLIB").mkdir(parents=True)
    (second / "MY.JCLLIB" / "STEPS.jcl").write_text("//INC1     EXEC PGM=FROMINC\n")
    job = tmp_path / "INC.jcl"
    job.write_text(
        "//INC      JOB (ACCT),'X'\n"
        "//         JCLLIB ORDER=MY.JCLLIB\n"
        "//         INCLUDE MEMBER=STEPS\n"
    )
    argv = ["analyze", "steps", str(job), "--json"]
    assert api.main([*argv, "--proc-path", str(first), "--proc-path", str(second)]) == 0
    steps = json.loads(capsys.readouterr().out)
    assert [s["program"] for s in steps] == ["FROMINC"]


# -- one error format --------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "prog"),
    [
        (["analyze", "steps"], "lucille jcl analyze steps"),
        (["lint"], "lucille jcl lint"),
        (["deps"], "lucille jcl deps"),
        (["check", "syntax"], "lucille jcl check syntax"),
    ],
)
def test_missing_file_error_format(
    argv: list[str], prog: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = str(tmp_path / "nope.jcl")
    assert api.main([*argv, missing]) == 2
    assert capsys.readouterr().err.startswith(f"{prog}: error: ")


# -- exit codes (lucille.core.exit_codes) ----------------------------------------


@pytest.mark.parametrize(
    "query", ["NOSTEP", "S1.NODD", "NOSTEP.DD1", "procs NOPROC", "analyze NOSTEP"]
)
def test_unknown_name_is_a_usage_error(
    job: Path, capsys: pytest.CaptureFixture[str], query: str
) -> None:
    assert main([str(job), *query.split()]) == 2
    assert "error: " in capsys.readouterr().err


def test_unwritable_output_is_a_usage_error(
    job: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A directory cannot be opened as the output file.
    target = str(tmp_path)
    assert main([str(job), "-o", target]) == 2
    assert lint_main([str(job), "-o", target]) == 2
    assert api.main(["deps", str(job), "-o", target]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert err.count("error: ") == 3


def test_lineage_with_an_unparsed_file_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "MYJOB.jcl").write_text(JOB)
    assert main([str(tmp_path)]) == 0
    (tmp_path / "BAD.jcl").write_text("//BAD JOB\n//S1 EXEC\n")
    assert main([str(tmp_path)]) == 1
    assert "Not parsed: BAD.jcl" in capsys.readouterr().out
