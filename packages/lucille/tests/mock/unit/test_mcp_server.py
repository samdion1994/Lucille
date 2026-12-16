"""The `lu mcp` mock tools (src/lucille/mock/agent.py) as plain methods, each
a child `lu mock` run rooted at the served folder; the SDK server over an
in-memory session is in tests/mcp/test_mock_server.py. No Docker: the runs
used here never compile."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from lucille.mock.agent import MockyToolError, MockyTools, _tail

EXAMPLES = Path(__file__).resolve().parents[3] / "examples/mock"


def _completed(code: int = 0, out: str = "", err: str = "") -> Any:
    return subprocess.CompletedProcess([], code, out, err)


class _FakeProc:
    """What `MockyTools._wait` reads from a Popen: the run *fake* answers."""

    def __init__(self, done: subprocess.CompletedProcess[str], args: list[str]):
        self.args, self.pid, self.returncode = args, 0, done.returncode
        self._out = (done.stdout, done.stderr)

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        return self._out

    def __enter__(self) -> _FakeProc:
        return self

    def __exit__(self, *exc: object) -> None:
        pass


def _popen(fake: Any = None, *, return_value: Any = None, side_effect: Any = None):
    """Patch `subprocess.Popen` so each child run is answered by *fake*
    (``fake(cmd, **kwargs) -> CompletedProcess``) or *return_value*."""

    def popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        if side_effect is not None:
            raise side_effect
        done = fake(cmd, **kwargs) if fake else return_value
        return _FakeProc(done, cmd)

    return patch("subprocess.Popen", side_effect=popen)


@pytest.fixture
def custprog(tmp_path: Path) -> Path:
    shutil.copytree(EXAMPLES / "custprog", tmp_path / "custprog")
    return tmp_path / "custprog"


class TestPaths:
    def test_paths_outside_the_root_are_refused(self, custprog: Path) -> None:
        tools = MockyTools(custprog)
        with pytest.raises(MockyToolError, match="outside the root"):
            tools.run_tests("../x.cbl")
        with pytest.raises(MockyToolError, match="not found"):
            tools.run_tests("NOPE.cbl")
        with pytest.raises(MockyToolError, match="no such folder"):
            MockyTools(custprog / "nope")
        with pytest.raises(MockyToolError, match="at least one"):
            tools.generate_datasets([])

    def test_argv_for_each_tool(self, custprog: Path) -> None:
        tools = MockyTools(custprog)
        seen: list[list[str]] = []

        def fake(cmd: list[str], **kwargs: Any) -> Any:
            # -P: the root is not put on sys.path (#150).
            assert cmd[1:4] == ["-P", "-m", "lucille.mock"]
            seen.append(cmd[4:])
            assert kwargs["cwd"] == custprog.resolve()
            return _completed(0, "{}")

        with _popen(fake):
            tools.run_tests(
                "CUSTPROG.cbl", "CUSTPROG.cut", cases=["a"], tags=["t"], timeout=5
            )
            tools.affected_tests(["CUSTPROG.cbl"], since="main", list_only=True)
            tools.init_tests("CUSTPROG.cbl", "all", "two", force=True)
            tools.app_init(rows=3, seed=7, mocks=False, force=True)
            tools.generate_datasets(
                ["CUSTPROG.cbl"], "out", rows=2, seed=1, random=True, force=True
            )
        assert seen[0] == [
            "run", "CUSTPROG.cbl", "--cut", "CUSTPROG.cut", "--case", "a",
            "--tag", "t", "--timeout", "5", "--json",
        ]  # fmt: skip
        assert seen[1] == [
            "affected", "CUSTPROG.cbl", "--since", "main", "--list", "--json",
        ]  # fmt: skip
        assert seen[2] == [
            "init", "CUSTPROG.cbl", "--scenarios", "all", "--name", "two", "--force",
        ]  # fmt: skip
        assert seen[3] == [
            "app", "init", ".", "--rows", "3", "--seed", "7", "--no-mocks", "--force",
        ]  # fmt: skip
        assert seen[4] == [
            "datasets", "CUSTPROG.cbl", "--output", "out", "--rows", "2",
            "--seed", "1", "--random", "--force",
        ]  # fmt: skip

    def test_report_flag_commands_read_the_report_file(self, custprog: Path) -> None:
        (custprog / "app.toml").write_text("")
        (custprog / "jcl").mkdir()
        (custprog / "jcl" / "RUN.jcl").write_text("//RUN JOB\n")
        tools = MockyTools(custprog)

        def fake(cmd: list[str], **kwargs: Any) -> Any:
            report = Path(cmd[cmd.index("--json-report") + 1])
            report.write_text(json.dumps({"verdict": "failed", "argv": cmd[4:]}))
            return _completed(1, "job RUN failed\n", "progress\n")

        with _popen(fake):
            app = tools.app_run(record=True, jobs=["RUN"])
            job = tools.run_job(
                "jcl/RUN.jcl", "data", "expected", True, True, src=["."]
            )
        assert app["report"]["verdict"] == "failed"
        assert app["exit_code"] == 1 and app["outcome"] == "failed"
        assert app["command"] == "lu mock app run app.toml -q --record --job RUN"
        assert app["output"] == "job RUN failed" and app["messages"] == "progress"
        assert job["report"]["argv"][:6] == [
            "job", "jcl/RUN.jcl", "--data", "data", "--expected", "expected",
        ]  # fmt: skip
        assert "--record" in job["command"] and "--generate-inputs" in job["command"]

    def test_unreadable_reports_and_failures(self, custprog: Path) -> None:
        tools = MockyTools(custprog, timeout=1)
        (custprog / "app.toml").write_text("")

        def bad_report(cmd: list[str], **kwargs: Any) -> Any:
            Path(cmd[cmd.index("--json-report") + 1]).write_text("{nope")
            return _completed(3)

        with _popen(bad_report):
            result = tools.app_run()
        assert "report" not in result and result["outcome"] == "incomplete"
        with _popen(return_value=_completed(7, "not json")):
            result = tools.run_tests()
        assert result["output"] == "not json" and result["outcome"] == "see output"
        # A run past the timeout, and a cancelled one, kill the child's whole
        # tree: tests/mcp/test_mock_server.py (#244), with real ones.
        with (
            _popen(side_effect=OSError("gone")),
            pytest.raises(MockyToolError, match="could not start"),
        ):
            tools.run_tests()

    def test_tail_keeps_the_end(self) -> None:
        text = "\n".join(str(i) for i in range(10))
        assert _tail(text, 3) == "... (7 earlier lines cut)\n7\n8\n9"


class TestMoreTools:
    """The subcommands and flags the tools gained (F34), the argument guard
    and the child's environment (F23)."""

    def _seen(self, custprog: Path, calls: Any) -> list[list[str]]:
        seen: list[list[str]] = []

        def fake(cmd: list[str], **kwargs: Any) -> Any:
            seen.append(cmd[4:])
            for flag in ("--json-report", "--branch-coverage"):
                if flag in cmd:
                    Path(cmd[cmd.index(flag) + 1]).write_text(
                        json.dumps({"from": flag})
                    )
            return _completed(0, '{"ok": true}')

        with _popen(fake):
            calls(MockyTools(custprog))
        return seen

    def test_argv_of_the_new_tools(self, custprog: Path) -> None:
        (custprog / "app.toml").write_text("")
        (custprog / "S.screens").write_text("")
        (custprog / "trace.json").write_text("{}")

        def calls(tools: MockyTools) -> None:
            tools.lint_tests("CUSTPROG.cbl", copybook_paths=["copybooks"], tags=["t"])
            tools.generate_tests(
                "CUSTPROG.cbl", "G.cut", "two", "all", with_data=True, force=True
            )
            tools.test_dependencies("CUSTPROG.cbl", ["copybooks"])
            tools.list_suites(cases=True)
            tools.mutate_tests("CUSTPROG.cbl", list_only=True, timeout=9)
            tools.test_report("CUSTPROG.cbl", output="r.html", execute=True)
            tools.carve_tests("CUSTPROG.cbl", trace="trace.json", force=True)
            tools.explain_code("SQL-RANGE")
            tools.explain_code()
            tools.check_setup()
            tools.app_diff(base="main", all_jobs=True)
            tools.run_screens("S.screens", timeout=4, signs="mainframe")

        seen = self._seen(custprog, calls)
        assert seen[0] == [
            "lint", "CUSTPROG.cbl", "--copybook-path", "copybooks", "--tag", "t",
            "--json",
        ]  # fmt: skip
        assert seen[1] == [
            "generate", "CUSTPROG.cbl", "-o", "G.cut", "--name", "two",
            "--scenarios", "all", "--with-data", "--force", "--json",
        ]  # fmt: skip
        assert seen[2] == [
            "dependencies", "CUSTPROG.cbl", "--copybook-path", "copybooks", "--json",
        ]  # fmt: skip
        assert seen[3] == ["suites", "--cases", "--json"]
        assert seen[4][:5] == ["mutate", "CUSTPROG.cbl", "--list", "--timeout", "9"]
        assert seen[5][:5] == ["report", "CUSTPROG.cbl", "-o", "r.html", "--execute"]
        assert seen[6] == [
            "carve", "CUSTPROG.cbl", "--trace", "trace.json", "--force", "--json",
        ]  # fmt: skip
        assert seen[7] == ["explain", "SQL-RANGE", "--json"]
        assert seen[8] == ["explain", "--list", "--json"]
        assert seen[9] == ["setup", "--check", "--json"]
        assert seen[10] == [
            "app", "diff", ".", "--base", "main", "--all-jobs", "--json",
        ]  # fmt: skip
        assert seen[11] == [
            "screens", "S.screens", "--timeout", "4", "--signs", "mainframe",
            "--json",
        ]  # fmt: skip

    def test_new_flags_of_the_runners(self, custprog: Path) -> None:
        (custprog / "app.toml").write_text("")
        (custprog / "real").mkdir()
        results: list[dict[str, Any]] = []

        def calls(tools: MockyTools) -> None:
            results.append(
                tools.run_tests(
                    "CUSTPROG.cbl",
                    coverage=True,
                    branch_coverage=True,
                    trace=True,
                    signs="native",
                )
            )
            tools.app_init(data=["real"], mask_pii=True, signs="mainframe")
            tools.app_run(allow_degraded=True)
            tools.run_job("CUSTPROG.cbl", "data", allow_degraded=True, signs="native")

        seen = self._seen(custprog, calls)
        assert seen[0][:6] == [
            "run", "CUSTPROG.cbl", "--coverage", "--trace", "--signs", "native",
        ]  # fmt: skip
        assert results[0]["report"] == {"ok": True}
        assert results[0]["branch_coverage"] == {"from": "--branch-coverage"}
        assert seen[1] == [
            "app", "init", ".", "--data", "real", "--mask-pii", "--signs",
            "mainframe",
        ]  # fmt: skip
        assert "--allow-degraded" in seen[2]
        assert seen[3][4:8] == [
            "--signs",
            "native",
            "--allow-degraded",
            "--json-report",
        ]

    def test_values_that_look_like_flags_are_refused(self, custprog: Path) -> None:
        tools = MockyTools(custprog)
        with _popen(return_value=_completed(0)) as popen:
            for call in (
                lambda: tools.run_tests("CUSTPROG.cbl", cases=["--keep-sandbox"]),
                lambda: tools.init_tests("CUSTPROG.cbl", name="-x"),
                lambda: tools.affected_tests(since="--all"),
                lambda: tools.explain_code("--list"),
                lambda: tools.run_tests("-CUSTPROG.cbl"),
                lambda: tools.run_screens("CUSTPROG.cut", signs="ebcdic"),
            ):
                with pytest.raises(MockyToolError, match="'-'|signs must be"):
                    call()
            assert popen.call_count == 0

    def test_a_file_named_like_a_flag_is_passed_as_a_path(self, custprog: Path) -> None:
        (custprog / "-odd.cbl").write_text("")
        seen = self._seen(
            custprog, lambda t: t.test_dependencies(str(custprog / "-odd.cbl"))
        )
        assert seen[0][1] == "./-odd.cbl"

    def test_the_child_gets_no_secrets_and_bad_utf8_is_replaced(
        self, custprog: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SOME_API_KEY", "x")
        monkeypatch.setenv("CI_JOB_TOKEN", "x")
        monkeypatch.setenv("LUCILLE_MOCK_KEEP", "y")
        seen: dict[str, Any] = {}

        def fake(cmd: list[str], **kwargs: Any) -> Any:
            seen.update(kwargs)
            return _completed(0, "ok")

        with _popen(fake):
            MockyTools(custprog).check_setup()
        env = seen["env"]
        assert "SOME_API_KEY" not in env and "CI_JOB_TOKEN" not in env
        assert env["LUCILLE_MOCK_KEEP"] == "y" and env["PYTHONIOENCODING"] == "utf-8"
        assert seen["errors"] == "replace" and seen["encoding"] == "utf-8"


class TestRealRuns:
    def test_generate_datasets_writes_a_program_s_inputs(self, custprog: Path) -> None:
        result = MockyTools(custprog).generate_datasets(["CUSTPROG.cbl"], rows=2)
        assert result["exit_code"] in (0, 1), result
        assert result["command"].startswith("lu mock datasets CUSTPROG.cbl")

    def test_affected_lists_nothing_outside_git(self, custprog: Path) -> None:
        result = MockyTools(custprog).affected_tests(["CUSTPROG.cbl"], list_only=True)
        assert result["exit_code"] == 0, result
        assert "report" in result
