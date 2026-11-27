"""``lucille.jcl.api.main``: the verb words, FILE anywhere, ``lint`` and ``deps``."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.jcl import api

pytestmark = pytest.mark.unit

JOB = """\
//MYJOB    JOB (ACCT),'TEST'
//STEP1    EXEC PGM=MAINPGM
//IN       DD DSN=MY.INPUT,DISP=SHR
//STEP2    EXEC MYPROC
"""

IF_JOB = """\
//IFJOB    JOB (ACCT),'X'
//STEP1    EXEC PGM=FIRST
//CHK      IF (STEP1.RC = 0) THEN
//STEP2    EXEC PGM=SECOND
//         ENDIF
"""


@pytest.fixture(autouse=True)
def _no_proclib_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A JCL_PROCLIB_PATH of the machine must not resolve the tests' PROCs."""
    monkeypatch.delenv("JCL_PROCLIB_PATH", raising=False)


@pytest.fixture
def job(tmp_path: Path) -> str:
    path = tmp_path / "MYJOB.jcl"
    path.write_text(JOB)
    return str(path)


def _usage(text: str) -> str:
    """``usage: lucille jcl analyze steps`` from a usage line, without flags."""
    for line in text.splitlines():
        if line.startswith("usage:"):
            words = []
            for word in line.split():
                if word.startswith(("[", "<", "{", "-")) or word.isupper():
                    break
                words.append(word)
            return " ".join(words)
    return ""


# The jcl rows of tests/cli/golden_commands.tsv, minus ``analyze programs``
# (a cobol command the controller routes there).
GOLDEN = [
    "",
    "parse",
    "analyze",
    "analyze steps",
    "analyze procs",
    "analyze detect",
    "analyze metrics",
    "analyze datasets",
    "analyze sql",
    "analyze utilities",
    "analyze paths",
    "analyze lineage",
    "show",
    "lint",
    "check syntax",
    "deps",
]


@pytest.mark.parametrize("words", GOLDEN)
def test_help_matches_the_golden_usage(
    words: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert api.main([*words.split(), "--help"]) == 0
    assert _usage(capsys.readouterr().out) == f"usage: lucille jcl {words}".rstrip()


def test_command_help_lists_every_verb() -> None:
    assert list(api.command_help()) == [w for w in GOLDEN if w]
    assert all(api.command_help().values())


def test_prog_names_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert api.main(["lint", "--help"], prog="tool jcl") == 0
    assert _usage(capsys.readouterr().out) == "usage: tool jcl lint"
    assert api.main(["deps", "--help"], prog="tool jcl") == 0
    assert _usage(capsys.readouterr().out) == "usage: tool jcl deps"


def test_no_verb_unknown_verb_and_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert api.main([]) == 2
    assert "analyze steps" in capsys.readouterr().out
    assert api.main(["frobnicate"]) == 2
    assert "unknown verb 'frobnicate'" in capsys.readouterr().err
    assert api.main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("lucille jcl ")


def test_usage_errors_return_2_instead_of_exiting(
    job: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert api.main(["analyze", "steps", "--profile-top-n", "x", job]) == 2
    assert api.main(["analyze", "steps", "--no-such-flag", job]) == 2
    assert api.main(["lint"]) == 2
    assert api.main(["deps"]) == 2
    capsys.readouterr()


def test_profile_top_n_before_file(
    job: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # The controller's argv rewriting did not know --profile-top-n takes a
    # value and passed FILE as N (exit 2).
    argv = ["analyze", "steps", "--profile", "--profile-top-n", "5", job]
    assert api.main(argv) == 0
    out = capsys.readouterr().out
    assert "STEP1" in out and "Profiling:" in out
    assert api.main([*argv, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["profiling"]["top_functions"]) <= 5


@pytest.mark.parametrize(
    "argv",
    [
        ["analyze", "steps", "{job}"],
        ["analyze", "steps", "--format", "json", "{job}"],
        ["analyze", "--json", "{job}", "steps"],
        ["analyze", "{job}", "steps"],
        ["analyze", "steps", "{job}", "--json"],
    ],
)
def test_file_anywhere(job: str, argv: list[str], capsys) -> None:
    assert api.main([a.format(job=job) for a in argv]) == 0
    assert "STEP1" in capsys.readouterr().out


def test_show_parse_and_schema(job: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert api.main(["show", "--json", job, "STEP1.IN"]) == 0
    assert "MY.INPUT" in capsys.readouterr().out
    assert api.main(["parse", job]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "MYJOB"
    assert api.main(["parse", "--json-schema"]) == 0
    assert "$schema" in json.loads(capsys.readouterr().out)


def test_analyze_utilities_and_detect(job: str, capsys) -> None:
    assert api.main(["analyze", "detect", job]) == 0
    assert capsys.readouterr().out.strip() == "JCL"
    assert api.main(["analyze", "utilities", job, "--json"]) == 0
    json.loads(capsys.readouterr().out)


def test_check_syntax(job: str, tmp_path: Path, capsys) -> None:
    # MYPROC is not found: a WARNING, which fails at the default --fail-on.
    assert api.main(["check", "syntax", job, "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["valid"] is True
    assert api.main(["check", "syntax", job, "--fail-on", "error"]) == 0
    capsys.readouterr()
    bad = tmp_path / "BAD.jcl"
    bad.write_text("//BAD JOB\n//S1 EXEC\n")
    assert api.main(["check", "syntax", str(bad)]) == 1
    capsys.readouterr()


def test_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert api.main(["analyze", "steps", str(tmp_path / "nope.jcl")]) == 2
    assert "file not found" in capsys.readouterr().err


def test_lint(job: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert api.main(["lint", job, "--fail-on", "error"]) == 0
    assert "3 finding(s)" in capsys.readouterr().out
    # INFO findings pass the default --fail-on (warning).
    assert api.main(["lint", "--format", "json", job]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), dict)
    assert api.main(["lint", "--list-rules"]) == 0
    assert "JCL-LINT-001" in capsys.readouterr().out


def test_deps_one_and_several(job: str, tmp_path: Path, capsys) -> None:
    assert api.main(["deps", job]) == 0
    one = json.loads(capsys.readouterr().out)
    assert one["job"] == "MYJOB"
    assert one["programs"] == ["MAINPGM"]
    assert one["procedures"] == ["MYPROC"]
    other = tmp_path / "IFJOB.jcl"
    other.write_text(IF_JOB)
    assert api.main(["deps", "--indent", "0", job, str(other)]) == 0
    both = json.loads(capsys.readouterr().out)
    assert [d["job"] for d in both] == ["MYJOB", "IFJOB"]
    assert both[1]["programs"] == ["FIRST", "SECOND"]


def test_deps_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert api.main(["deps", str(tmp_path / "nope.jcl")]) == 2
    assert "file not found" in capsys.readouterr().err
    with pytest.raises(FileNotFoundError):
        api.deps([tmp_path / "nope.jcl"])


def test_deps_library_call(job: str) -> None:
    (entry,) = api.deps([job])
    assert entry["file"] == job
    assert [s["step"] for s in entry["steps"]] == ["STEP1", "STEP2"]
    assert entry["unresolved_procedures"] == ["MYPROC"]
    assert entry["warnings"] == []
    assert entry["program_references"] == []


PROC_JOB = """\
//PAYJOB   JOB 1
//MYPROC   PROC
//P1       EXEC PGM=INLPGM
//         PEND
//S0       EXEC MYPROC
//S1       EXEC EXTPROC
//S2       EXEC PGM=DIRECT
//S3       EXEC NOSUCH
"""


def _proc_job(tmp_path: Path) -> tuple[Path, Path]:
    """PROC_JOB and a --proc-path library holding EXTPROC, which calls the
    in-library PROC NESTED and the missing PROC GONE."""
    lib = tmp_path / "procs" / "SYS1.PROCLIB"
    lib.mkdir(parents=True)
    (lib / "EXTPROC.jcl").write_text(
        "//EXTPROC  PROC\n"
        "//X1       EXEC PGM=PAYROLL\n"
        "//X2       EXEC NESTED\n"
        "//X3       EXEC GONE\n"
    )
    (lib / "NESTED.jcl").write_text("//NESTED   PROC\n//N1       EXEC PGM=DEEPPGM\n")
    job = tmp_path / "PAYJOB.jcl"
    job.write_text(PROC_JOB)
    return job, tmp_path / "procs"


def test_deps_lists_programs_run_inside_procs_406(tmp_path: Path) -> None:
    job, procs = _proc_job(tmp_path)
    (entry,) = api.deps([job], proc_base_path=procs)
    assert entry["programs"] == ["DEEPPGM", "DIRECT", "INLPGM", "PAYROLL"]
    assert entry["procedures"] == ["EXTPROC", "MYPROC", "NOSUCH"]
    assert [s["step"] for s in entry["steps"]] == ["S0", "S1", "S2", "S3"]
    assert entry["unresolved_procedures"] == ["GONE", "NOSUCH"]
    assert entry["warnings"] == []


def test_deps_in_stream_proc_needs_no_proc_path_406(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    job, _ = _proc_job(tmp_path)
    assert api.main(["deps", str(job)]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["programs"] == ["DIRECT", "INLPGM"]
    assert entry["unresolved_procedures"] == ["EXTPROC", "NOSUCH"]


def test_deps_proc_path_flag_406(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    job, procs = _proc_job(tmp_path)
    assert api.main(["deps", str(job), "--proc-path", str(procs)]) == 0
    assert "PAYROLL" in json.loads(capsys.readouterr().out)["programs"]


def test_deps_keeps_direct_programs_when_explosion_fails_406(tmp_path: Path) -> None:
    job = tmp_path / "LOOP.jcl"
    job.write_text(
        "//LOOP     JOB 1\n"
        "//PA       PROC\n"
        "//A1       EXEC PB\n"
        "//         PEND\n"
        "//PB       PROC\n"
        "//B1       EXEC PA\n"
        "//         PEND\n"
        "//S1       EXEC PGM=DIRECT\n"
        "//S2       EXEC NOSUCH\n"
        "//S3       EXEC PA\n"
    )
    (entry,) = api.deps([job])
    assert entry["programs"] == ["DIRECT"]
    assert entry["unresolved_procedures"] == ["NOSUCH"]
    assert len(entry["warnings"]) == 1
    assert entry["warnings"][0].startswith("not exploded: ")


def test_deps_reports_explosion_warnings_406(tmp_path: Path) -> None:
    job = tmp_path / "SYM.jcl"
    job.write_text(
        "//SYM      JOB 1\n"
        "//PX       PROC\n"
        "//X1       EXEC PGM=&PGMNAME\n"
        "//X2       EXEC PGM=KEPT\n"
        "//         PEND\n"
        "//S1       EXEC PX\n"
    )
    (entry,) = api.deps([job])
    assert "KEPT" in entry["programs"]
    assert any("PGMNAME" in w for w in entry["warnings"])


def test_deps_large_fan_out_keeps_proc_programs_406(tmp_path: Path) -> None:
    body = "".join(f"//X{i:<7}EXEC PGM=P{i}\n" for i in range(60))
    calls = "".join(f"//S{i:<7}EXEC BIG\n" for i in range(200))
    job = tmp_path / "FAN.jcl"
    job.write_text("//FAN      JOB 1\n//BIG      PROC\n" + body + "//  PEND\n" + calls)
    (entry,) = api.deps([job])
    assert len(entry["programs"]) == 60
    assert entry["warnings"] == []


CLG_JOB = """\
//MYJOB    JOB (ACCT),'X',CLASS=A
//CLG      EXEC IGYWCLG
//COBOL.SYSIN DD *
       IDENTIFICATION DIVISION.
/*
//LINK     EXEC PGM=IEWL
//SYSLMOD  DD DSN=&&GOSET(GO),DISP=(NEW,PASS),UNIT=SYSDA,SPACE=(TRK,(1,1,1))
//GO       EXEC PGM=*.LINK.SYSLMOD
"""


def _deps_of(tmp_path: Path, text: str) -> dict[str, Any]:
    job = tmp_path / "JOB.jcl"
    job.write_text(text)
    (entry,) = api.deps([job])
    return entry


def test_deps_resolves_backward_reference_programs_437(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    job = tmp_path / "CLG.jcl"
    job.write_text(CLG_JOB)
    assert api.main(["deps", str(job)]) == 0
    entry = json.loads(capsys.readouterr().out)
    # IGYWCLG's GO step and the job's own GO step both run member GO.
    assert entry["programs"] == ["GO", "IEWBLINK", "IEWL", "IGYCRCTL"]
    assert entry["program_references"] == [
        {
            "step": "CLG.GO",
            "reference": "*.LKED.SYSLMOD",
            "dataset": "&&GOSET(GO)",
            "program": "GO",
        },
        {
            "step": "GO",
            "reference": "*.LINK.SYSLMOD",
            "dataset": "&&GOSET(GO)",
            "program": "GO",
        },
    ]
    assert entry["warnings"] == []
    # steps still say what the job codes.
    assert entry["steps"][-1] == {
        "step": "GO",
        "program": "*.LINK.SYSLMOD",
        "procedure": None,
    }


def test_deps_backward_reference_follows_proc_symbols_437(tmp_path: Path) -> None:
    entry = _deps_of(tmp_path, "//J JOB 1\n//CLG EXEC IGYWCLG,GOPGM=PAYROLL\n")
    assert "PAYROLL" in entry["programs"]
    assert "GO" not in entry["programs"]


def test_deps_backward_reference_scope_437(tmp_path: Path) -> None:
    # In a PROC step, *.LKED.SYSLMOD is the same call's LKED first; in a
    # job step, it is the job's own LKED, never a PROC's CLG.LKED.
    entry = _deps_of(
        tmp_path,
        "//J JOB 1\n"
        "//LKED EXEC PGM=IEWL\n//SYSLMOD DD DSN=JOB.LOADLIB(JOBMOD),DISP=SHR\n"
        "//CLG EXEC IGYWCLG\n"
        "//RUN EXEC PGM=*.LKED.SYSLMOD\n",
    )
    refs = {r["step"]: r["program"] for r in entry["program_references"]}
    assert refs == {"CLG.GO": "GO", "RUN": "JOBMOD"}
    assert {"GO", "JOBMOD"} <= set(entry["programs"])


@pytest.mark.parametrize(
    ("steps", "dataset", "reason"),
    [
        (
            "//LINK EXEC PGM=IEWL\n//SYSLMOD DD DSN=MY.LOADLIB,DISP=SHR\n",
            "MY.LOADLIB",
            "names MY.LOADLIB, which has no member",
        ),
        ("//LINK EXEC PGM=IEWL\n", None, "names no earlier DD"),
        ("", None, "names no earlier DD"),
    ],
)
def test_deps_unresolved_backward_reference_is_reported_437(
    tmp_path: Path, steps: str, dataset: str | None, reason: str
) -> None:
    entry = _deps_of(tmp_path, f"//J JOB 1\n{steps}//GO EXEC PGM=*.LINK.SYSLMOD\n")
    assert not any(p.startswith("*.") for p in entry["programs"])
    (ref,) = entry["program_references"]
    assert (ref["step"], ref["dataset"], ref["program"]) == ("GO", dataset, None)
    (warning,) = entry["warnings"]
    assert warning.startswith("step GO: PGM=*.LINK.SYSLMOD ")
    assert reason in warning


def test_deps_backward_reference_resolved_when_not_exploded_437(
    tmp_path: Path,
) -> None:
    entry = _deps_of(
        tmp_path,
        "//LOOP JOB 1\n//PA PROC\n//A1 EXEC PA\n// PEND\n"
        "//LINK EXEC PGM=IEWL\n//SYSLMOD DD DSN=A.LOAD(MOD1),DISP=SHR\n"
        "//GO EXEC PGM=*.LINK.SYSLMOD\n//S3 EXEC PA\n",
    )
    assert entry["programs"] == ["IEWL", "MOD1"]
    assert entry["warnings"][0].startswith("not exploded: ")


CHAIN_JOB = """\
//J        JOB 1
//LINK     EXEC PGM=IEWL
//SYSLMOD  DD DSN=&&GOSET(GO),DISP=(NEW,PASS)
//COPY     EXEC PGM=IEFBR14
//OUT      DD DSN=*.LINK.SYSLMOD,DISP=(OLD,PASS)
//GO       EXEC PGM=*.COPY.OUT
"""


def test_deps_follows_a_chained_backward_reference(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    job = tmp_path / "CHAIN.jcl"
    job.write_text(CHAIN_JOB)
    assert api.main(["deps", str(job)]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["programs"] == ["GO", "IEFBR14", "IEWL"]
    assert entry["program_references"] == [
        {
            "step": "GO",
            "reference": "*.COPY.OUT",
            "dataset": "&&GOSET(GO)",
            "program": "GO",
        }
    ]
    assert entry["warnings"] == []


def test_deps_follows_a_chain_inside_a_proc_call(tmp_path: Path) -> None:
    entry = _deps_of(
        tmp_path,
        "//J JOB 1\n"
        "//CL PROC MEM=\n"
        "//LKED EXEC PGM=HEWL\n//SYSLMOD DD DSN=MY.LOAD(&MEM),DISP=SHR\n"
        "//COPY EXEC PGM=IEFBR14\n//OUT DD DSN=*.LKED.SYSLMOD,DISP=SHR\n"
        "//RUN EXEC PGM=*.COPY.OUT\n"
        "// PEND\n"
        "//LKED EXEC PGM=HEWL\n//SYSLMOD DD DSN=JOB.LOAD(JOBMOD),DISP=SHR\n"
        "//S1 EXEC CL,MEM=APPX\n"
        "//GO EXEC PGM=*.S1.COPY.OUT\n",
    )
    refs = {r["step"]: r["program"] for r in entry["program_references"]}
    assert refs == {"S1.RUN": "APPX", "GO": "APPX"}
    assert "JOBMOD" not in entry["programs"]


def test_deps_reference_with_an_empty_dd_name_is_unknown(tmp_path: Path) -> None:
    # An empty DD name used to match the unnamed DD concatenated to SYSLMOD.
    entry = _deps_of(
        tmp_path,
        "//J JOB 1\n//LKED EXEC PGM=HEWL\n"
        "//SYSLMOD DD DSN=A.LOAD(P1),DISP=SHR\n//  DD DSN=B.LOAD(P2),DISP=SHR\n"
        "//GO EXEC PGM=*.LKED.\n",
    )
    (ref,) = entry["program_references"]
    assert (ref["dataset"], ref["program"]) == (None, None)
    assert entry["programs"] == ["HEWL"]
    assert "names no earlier DD" in entry["warnings"][0]


def test_deps_broken_chain_keeps_its_reference_as_the_dataset(tmp_path: Path) -> None:
    entry = _deps_of(tmp_path, CHAIN_JOB.replace("*.LINK.SYSLMOD", "*.NOSTEP.SYSLMOD"))
    (ref,) = entry["program_references"]
    assert (ref["dataset"], ref["program"]) == ("*.NOSTEP.SYSLMOD", None)
    assert entry["warnings"] == [
        "step GO: PGM=*.COPY.OUT names *.NOSTEP.SYSLMOD, which has no member; "
        "its program is unknown"
    ]


# ─────────────────────────────────────────────────────────────────────────────
# __main__.py entry point
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.unit
class TestMainModule:
    """Test that python -m lucille.jcl works."""

    def test_main_module_runs(self):
        """Running python -m lucille.jcl --help should exit with 0."""
        result = subprocess.run(
            [sys.executable, "-m", "lucille.jcl", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0
        assert (
            "usage" in result.stdout.lower() or "lucille.jcl" in result.stdout.lower()
        )

    def test_main_module_nonexistent_file(self):
        """Running python -m lucille.jcl with a nonexistent file exits with error."""
        result = subprocess.run(
            [sys.executable, "-m", "lucille.jcl", "/nonexistent/path.jcl"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode != 0
        assert "not found" in result.stderr.lower() or "error" in result.stderr.lower()
