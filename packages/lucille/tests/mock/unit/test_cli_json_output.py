"""`lint` / `generate` / `run --json`: one JSON document on stdout
(src/lucille/mock/cli/json_output.py)."""

import json
from pathlib import Path
from unittest import mock

from lucille.mock.cli.json_output import (
    JSON_OUTPUT_VERSION,
    _plain_problems,
    problem_entries,
)
from lucille.mock.cli.main import main
from lucille.mock.runtime.executor import ExecutionResult
from tests.mock.unit.test_cli_docker import (
    CLEAN_STDOUT,
    RUN_CUT,
    RUN_PROGRAM,
    _run_cli_with_cut,
)

UNMOCKED_CUT = """\
TESTSUITE "ORDRPROC"

TESTCASE "forgets the mock"
    PERFORM PROCESS-ORDER
"""


def _document(capsys) -> dict:
    """stdout must be the document and nothing else."""
    return json.loads(capsys.readouterr().out)


def _write_pair(tmp_path, cut_text=RUN_CUT):
    program = tmp_path / "ORDRPROC.cbl"
    program.write_text(RUN_PROGRAM)
    cut = tmp_path / "ORDRPROC.cut"
    cut.write_text(cut_text)
    return program, cut


# --- problem_entries -------------------------------------------------------


def test_problem_entries_splits_code_message_and_fix():
    entries = problem_entries(
        [
            "refused (UNMOCKED_CALL): CALL boundary at line 9 is reachable",
            "    Add to this TESTCASE:",
            '    MOCK CALL "DISCRATE"',
            "        MOVE 0 TO RETURN-CODE",
            "    END-MOCK",
            "refused (PARSE_WARNING): something was dropped",
            "  line 3: unexpected token",
            "invalid .cut file X.cut: line 2: bad",
        ]
    )
    assert entries == [
        {
            "code": "UNMOCKED_CALL",
            "message": "CALL boundary at line 9 is reachable",
            "detail": [],
            "fix": {
                "target": "this TESTCASE",
                "text": 'MOCK CALL "DISCRATE"\n    MOVE 0 TO RETURN-CODE\nEND-MOCK',
            },
        },
        {
            "code": "PARSE_WARNING",
            "message": "something was dropped",
            "detail": ["line 3: unexpected token"],
            "fix": None,
        },
        {
            "code": None,
            "message": "invalid .cut file X.cut: line 2: bad",
            "detail": [],
            "fix": None,
        },
    ]


def test_problem_entries_with_a_prefix_keeps_only_refusals():
    entries = problem_entries(
        [
            "TESTSUITE: ORDRPROC",
            "lucille mock run: refused (UNMOCKED_CALL): no mock",
            "lucille mock run: 1 problem(s) found.",
        ],
        prefix="lucille mock run: ",
    )
    assert [(e["code"], e["message"]) for e in entries] == [
        ("UNMOCKED_CALL", "no mock")
    ]


def test_plain_problems_skip_the_suite_banner():
    entries = _plain_problems(
        ["== tests/ORDRPROC.cut ==", "Docker is required: start it"],
        "lucille mock run: ",
    )
    assert [e["message"] for e in entries] == ["Docker is required: start it"]


# --- lint ------------------------------------------------------------------


def test_lint_json_clean_suite(tmp_path, capsys):
    program, cut = _write_pair(tmp_path)
    assert main(["lint", str(program), "--cut", str(cut), "--json"]) == 0
    document = _document(capsys)
    assert document["version"] == JSON_OUTPUT_VERSION
    assert document["command"] == "lint"
    assert document["ok"] is True
    assert document["exitCode"] == 0
    assert document["problems"] == []
    assert document["messages"] == ["lucille mock lint: no problems found."]
    assert document["suites"] == [
        {
            "programFile": str(program),
            "cutFile": str(cut),
            "problems": [],
            "warnings": [],
            "notes": [],
        }
    ]


def test_lint_json_refusal_carries_code_and_fix(tmp_path, capsys):
    program, cut = _write_pair(tmp_path, UNMOCKED_CUT)
    assert main(["lint", str(program), "--cut", str(cut), "--json"]) == 1
    document = _document(capsys)
    assert document["ok"] is False
    (problem,) = [p for p in document["problems"] if p["code"] == "UNMOCKED_CALL"]
    assert problem["cutFile"] == str(cut)
    assert problem["fix"]["target"] == "this TESTCASE"
    assert 'MOCK CALL "DISCRATE"' in problem["fix"]["text"]
    assert document["suites"][0]["problems"][0]["code"] == "UNMOCKED_CALL"


def test_lint_json_directory_mode_lists_every_suite(tmp_path, capsys, monkeypatch):
    _write_pair(tmp_path)
    sub = tmp_path / "b"
    sub.mkdir()
    _write_pair(sub, UNMOCKED_CUT)
    monkeypatch.chdir(tmp_path)
    assert main(["lint", "--json"]) == 1
    document = _document(capsys)
    # Path() in a set, not sorted strings: Windows prints backslashes, and
    # WindowsPath sorts "b/..." before "ORDRPROC.cut".
    assert {Path(s["cutFile"]) for s in document["suites"]} == {
        Path("ORDRPROC.cut"),
        Path("b/ORDRPROC.cut"),
    }
    assert {Path(p["cutFile"]) for p in document["problems"]} == {
        Path("b/ORDRPROC.cut")
    }


def test_lint_without_json_prints_text_as_before(tmp_path, capsys):
    program, cut = _write_pair(tmp_path)
    assert main(["lint", str(program), "--cut", str(cut)]) == 0
    assert capsys.readouterr().out == "lucille mock lint: no problems found.\n"


# --- generate --------------------------------------------------------------


def test_generate_json_reports_the_file_and_case_count(tmp_path, capsys):
    program, _ = _write_pair(tmp_path)
    output = tmp_path / "NEW.cut"
    assert main(["generate", str(program), "-o", str(output), "--json"]) == 0
    document = _document(capsys)
    assert document["command"] == "generate"
    assert document["ok"] is True
    assert document["cutFile"] == str(output)
    assert document["testCases"] >= 1
    assert output.is_file()


def test_generate_json_failure_without_a_refusal_still_names_a_problem(
    tmp_path, capsys
):
    program, cut = _write_pair(tmp_path)
    assert main(["generate", str(program), "-o", str(cut), "--json"]) == 1
    document = _document(capsys)
    assert document["ok"] is False
    assert "already exists" in document["problems"][0]["message"]
    assert document["problems"][0]["code"] is None


# --- run (toolchain mocked) --------------------------------------------------


def test_run_json_embeds_the_run_report(tmp_path, capsys):
    executed = ExecutionResult(exit_code=0, stdout=CLEAN_STDOUT, stderr="")
    assert _run_cli_with_cut(tmp_path, RUN_CUT, executed, ["--json"]) == 0
    document = _document(capsys)
    assert document["command"] == "run"
    assert document["ok"] is True
    assert document["problems"] == []
    (report,) = document["reports"]
    assert report["cases"][0]["name"] == "calls discrate"
    assert report["cases"][0]["status"] == "passed"
    assert any("[PASS]" in line for line in document["messages"])


def test_run_json_with_json_report_still_writes_the_users_file(tmp_path, capsys):
    executed = ExecutionResult(exit_code=0, stdout=CLEAN_STDOUT, stderr="")
    target = tmp_path / "out" / "report.json"
    assert (
        _run_cli_with_cut(
            tmp_path, RUN_CUT, executed, ["--json", "--json-report", str(target)]
        )
        == 0
    )
    document = _document(capsys)
    assert json.loads(target.read_text()) == document["reports"][0]


def test_run_json_refusal_is_a_problem_and_a_failed_report(tmp_path, capsys):
    program, cut = _write_pair(tmp_path, UNMOCKED_CUT)
    with mock.patch("lucille.mock.runtime.docker_toolchain.ensure_toolchain") as ensure:
        exit_code = main(["run", str(program), "--cut", str(cut), "--json"])
    assert exit_code == 1
    ensure.assert_not_called()
    document = _document(capsys)
    assert document["ok"] is False
    assert "UNMOCKED_CALL" in [p["code"] for p in document["problems"]]
    # The synthetic report case repeats the refusal: not a second problem.
    assert len(document["problems"]) == 1, document["problems"]
    assert document["reports"][0]["summary"]["casesFailed"] == 1


def test_run_json_invalid_cut_is_a_problem(tmp_path, capsys):
    """#488: a .cut that does not parse ran no case; the error is a problem,
    and the synthetic report stays."""
    program, cut = _write_pair(tmp_path, RUN_CUT.replace("MOCK CALL", "MOCK CALLX"))
    assert "MOCK CALLX" in cut.read_text()
    assert main(["run", str(program), "--cut", str(cut), "--json"]) == 1
    document = _document(capsys)
    assert document["ok"] is False
    assert any("invalid .cut file" in p["message"] for p in document["problems"]), (
        document["problems"]
    )
    assert document["reports"][0]["cases"][0]["name"] == "lucille mock run"


def test_run_json_compile_failure_is_a_problem(tmp_path, capsys):
    """#488: a compile failure ran no case either."""
    from lucille.mock.runtime.compiler import CompileResult

    program, cut = _write_pair(tmp_path)

    def failing_compile(source_path, coverage=False, trace=False):
        return CompileResult(
            success=False,
            binary_path=None,
            stdout="",
            stderr="cobc: error: syntax error, unexpected DISCRATE\n",
        )

    with (
        mock.patch("lucille.mock.runtime.docker_toolchain.ensure_toolchain"),
        mock.patch(
            "lucille.mock.runtime.docker_toolchain.WORK_ROOT", tmp_path / "work"
        ),
        mock.patch(
            "lucille.mock.runtime.docker_toolchain.compile_source",
            side_effect=failing_compile,
        ),
    ):
        assert main(["run", str(program), "--cut", str(cut), "--json"]) == 1
    document = _document(capsys)
    text = json.dumps(document["problems"])
    assert "syntax error" in text, document["problems"]
    assert document["reports"][0]["cases"][0]["name"] == "lucille mock run"


# --- config errors ---------------------------------------------------------


def test_json_document_on_a_malformed_config(tmp_path, capsys, monkeypatch):
    program, cut = _write_pair(tmp_path)
    (tmp_path / "lucille.toml").write_text("[mock]\n" + "[[[ not toml\n")
    monkeypatch.chdir(tmp_path)
    assert main(["lint", str(program), "--cut", str(cut), "--json"]) == 1
    document = _document(capsys)
    assert document["ok"] is False
    assert document["command"] == "lint"
    assert document["problems"][0]["code"] is None
