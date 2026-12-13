"""The edit-time MCP tools (``lucille.workspace.agent.tools.maintenance``):
``check_changes``, ``unused_code`` and ``ask``, each a child ``lu cobol``
run rooted at the workspace."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, ToolError, Workspace

ENTERPRISE = Path(__file__).resolve().parents[2] / "cobol" / "samples" / "enterprise"
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

CUSTREC = """       01  CUST-REC.
           05  CUST-ID     PIC 9(6).
           05  CUST-NAME   PIC X(30).
"""

UNUSEDREC = """       01  OLD-REC PIC X(10).
"""


def _prog(body: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG1.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       COPY CUSTREC.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        f"{body}"
        "           STOP RUN.\n"
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "HOME": str(root),
            "PATH": "/usr/bin:/bin:/usr/local/bin",
        },
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "copybooks").mkdir()
    (tmp_path / "copybooks" / "CUSTREC.cpy").write_text(CUSTREC)
    (tmp_path / "copybooks" / "UNUSEDREC.cpy").write_text(UNUSEDREC)
    (tmp_path / "src" / "PROG1.cbl").write_text(
        _prog("           MOVE 1 TO CUST-ID\n           MOVE 2 TO OLD-BROKEN\n")
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def _tools(root: Path, copybooks: Path | None = None) -> CobolTools:
    paths = (str(copybooks),) if copybooks else ()
    return CobolTools(Workspace(root, ProjectConfig(copybook_path=paths)))


@needs_git
class TestCheckChanges:
    def test_only_what_the_edit_broke(self, repo: Path) -> None:
        tools = _tools(repo)
        # Unchanged: nothing to check.
        clean = tools.check_changes()["answer"]
        assert clean["findings"] == []
        (repo / "src" / "PROG1.cbl").write_text(
            _prog(
                "           MOVE 1 TO CUST-IDX\n"
                "           MOVE 2 TO OLD-BROKEN\n"
                "           CALL 'NOSUCH'\n"
            )
        )
        result = tools.check_changes()
        found = result["answer"]["findings"]
        symbols = {f.get("symbol") for f in found}
        assert "CUST-IDX" in symbols
        assert "OLD-BROKEN" not in symbols  # already broken at HEAD
        assert all(f["file"] == "src/PROG1.cbl" for f in found)
        assert result["answer"]["baseline"] == "HEAD"
        every = tools.check_changes(["src/PROG1.cbl"], report_all=True)["answer"]
        assert "OLD-BROKEN" in {f.get("symbol") for f in every["findings"]}

    def test_a_copybook_edit_checks_its_readers(self, repo: Path) -> None:
        (repo / "copybooks" / "CUSTREC.cpy").write_text(
            CUSTREC.replace("CUST-ID ", "CUST-NO ")
        )
        result = _tools(repo).check_changes(["copybooks/CUSTREC.cpy"])["answer"]
        assert {f.get("symbol") for f in result["findings"]} == {"CUST-ID"}
        assert {p["file"] for p in result["checked"]["programs"]} == {"src/PROG1.cbl"}

    def test_limit_cuts_findings_with_the_total(self, repo: Path) -> None:
        (repo / "src" / "PROG1.cbl").write_text(
            _prog("".join(f"           MOVE 1 TO NEW-{i}\n" for i in range(4)))
        )
        result = _tools(repo).check_changes(limit=2)
        assert len(result["answer"]["findings"]) == 2
        assert result["truncated"][0]["total"] >= 4

    def test_a_file_outside_the_root_is_refused(self, repo: Path) -> None:
        with pytest.raises(ToolError):
            _tools(repo / "src").check_changes(["../copybooks/CUSTREC.cpy"])


class TestUnusedCode:
    def test_unused_copybooks_and_uncalled_programs(self, repo: Path) -> None:
        answer = _tools(repo, repo / "copybooks").unused_code()["answer"]
        assert [c["member"] for c in answer["unused_copybooks"]] == ["UNUSEDREC"]
        assert answer["summary"]["copybooks"] == 2

    def test_caveats_and_limit(self) -> None:
        result = _tools(ENTERPRISE, ENTERPRISE / "copybooks").unused_code(limit=2)
        assert len(result["answer"]["uncalled_programs"]) == 2
        assert result["truncated"][0]["field"] == "uncalled_programs"
        assert any("JCL" in c["detail"] for c in result["caveats"])

    def test_jcl_folders_are_passed(self, repo: Path) -> None:
        (repo / "jcl").mkdir()
        (repo / "jcl" / "RUN.jcl").write_text(
            "//RUN      JOB (ACCT),'T',CLASS=A\n//S1       EXEC PGM=PROG1\n"
        )
        answer = _tools(repo, repo / "copybooks").unused_code()["answer"]
        assert answer["summary"]["jcl_files"] == 1
        assert answer["uncalled_programs"] == []

    def test_a_program_a_csd_transaction_starts_is_not_uncalled(
        self, repo: Path
    ) -> None:
        # bug hunt 1212: CSD-started CardDemo programs were listed as uncalled
        (repo / "csd").mkdir()
        (repo / "csd" / "APP.csd").write_text(
            " DEFINE TRANSACTION(TR01) GROUP(APP) PROGRAM(PROG1)\n"
        )
        answer = _tools(repo, repo / "copybooks").unused_code()["answer"]
        assert answer["uncalled_programs"] == []
        assert answer["started_by_transaction"][0]["transactions"] == ["TR01"]
        assert answer["summary"]["uncalled_programs"] == 0

    def test_a_csd_program_names_the_source_member_and_warnings_show(
        self, repo: Path
    ) -> None:
        # CodeRabbit on PR 152: PROGRAM(member) of a PROGRAM-ID that differs,
        # and a deck the parser reads only in part
        (repo / "src" / "PROG1.cbl").rename(repo / "src" / "LOADMOD.cbl")
        (repo / "csd").mkdir()
        (repo / "csd" / "APP.csd").write_text(
            " DEFINE TRANSACTION(TR01) GROUP(APP) PROGRAM(LOADMOD)\n"
            " ALTER TRANSACTION(TR09) GROUP(APP) PROGRAM(OTHER)\n"
        )
        result = _tools(repo, repo / "copybooks").unused_code()
        answer = result["answer"]
        assert answer["uncalled_programs"] == []
        assert answer["started_by_transaction"][0]["transactions"] == ["TR01"]
        assert any("APP.csd" in c["detail"] for c in result["caveats"])

    def test_a_path_that_is_no_folder(self, repo: Path) -> None:
        with pytest.raises(ToolError, match="not a folder"):
            _tools(repo).unused_code("src/PROG1.cbl")

    def test_a_subfolder_under_root_succeeds(self, repo: Path) -> None:
        assert (
            _tools(repo, repo / "copybooks").unused_code("src")["answer"]["summary"][
                "programs"
            ]
            == 1
        )
        assert (
            _tools(repo, repo / "copybooks").unused_code(".")["answer"]["summary"][
                "programs"
            ]
            == 1
        )
        assert (
            _tools(repo, repo / "copybooks").unused_code(str(repo / "src"))["answer"][
                "summary"
            ]["programs"]
            == 1
        )

    def test_a_folder_outside_root_or_missing_is_refused(self, repo: Path) -> None:
        with pytest.raises(ToolError, match="outside the workspace"):
            _tools(repo).unused_code("..")
        with pytest.raises(ToolError, match="not a folder"):
            _tools(repo).unused_code("does_not_exist")


class TestAsk:
    def test_routes_a_widening_question_to_change_scope(self) -> None:
        tools = _tools(ENTERPRISE, ENTERPRISE / "copybooks")
        answer = tools.ask("What does widening CUST-ID touch?", max_lines=0)["answer"]
        assert len(answer["ran"]) == 1
        assert answer["ran"][0]["command"].startswith("lu cobol analyze change-scope")
        assert "found: yes" in answer["ran"][0]["output"]

    def test_a_question_naming_nothing(self) -> None:
        answer = _tools(ENTERPRISE).ask("how are you today?")["answer"]
        assert answer["ran"] == [] and "no command was run" in answer["note"]

    def test_an_empty_question(self) -> None:
        with pytest.raises(ToolError, match="no question"):
            _tools(ENTERPRISE).ask("  ")


class TestChildProcess:
    def test_a_failing_command_is_a_tool_error(self) -> None:
        tools = _tools(ENTERPRISE)
        with patch.object(type(tools), "_run_cli", return_value=(2, "", "boom")):
            with pytest.raises(ToolError, match="boom"):
                tools.unused_code()

    def test_output_that_is_no_json(self) -> None:
        tools = _tools(ENTERPRISE)
        with patch.object(type(tools), "_run_cli", return_value=(0, "nope", "")):
            with pytest.raises(ToolError, match="JSON"):
                tools.unused_code()
        with patch.object(type(tools), "_run_cli", return_value=(0, "[]", "")):
            with pytest.raises(ToolError, match="list"):
                tools.unused_code()

    def test_a_failed_start(self) -> None:
        # The overall timeout: mcp_tools/test_server_config.py (..._issue_160).
        tools = _tools(ENTERPRISE)
        with (
            patch("subprocess.Popen", side_effect=OSError("gone")),
            pytest.raises(ToolError, match="could not start"),
        ):
            tools.ask("CUST-ID")
        with patch.object(type(tools), "_run_cli", return_value=(1, "", "bad")):
            with pytest.raises(ToolError, match="ask failed"):
                tools.ask("CUST-ID")

    def test_run_child_uses_utf8_encoding_with_replace(self, repo: Path) -> None:
        seen: dict[str, object] = {}

        class _FakeProc:
            returncode = 0

            def __enter__(self) -> _FakeProc:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def communicate(self, timeout: float | None = None) -> tuple[str, str]:
                return "{}", ""

        def fake_popen(*args: object, **kwargs: object) -> _FakeProc:
            seen.update(kwargs)
            return _FakeProc()

        with patch("subprocess.Popen", side_effect=fake_popen):
            _tools(repo)._run_child(["unused"], [])
        assert seen["encoding"] == "utf-8"
        assert seen["errors"] == "replace"
        assert isinstance(seen["env"], dict)
        assert seen["env"]["PYTHONIOENCODING"] == "utf-8"
