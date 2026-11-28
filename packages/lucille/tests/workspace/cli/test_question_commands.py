"""The MCP server's question tools as CLI subcommands (``lucille.workspace``'s
``cli/questions.py``): ``slice``, ``brief``, ``callers-of``, ``where-from``,
``find-statements``, ``dataset-users`` and ``jobs-running``.

The tools themselves are pinned in ``tests/workspace/agent``. What is pinned
here is the wiring: each subcommand's ``--json`` is the tool's own answer
for the same arguments, the text form carries the same facts, file paths
typed from the current directory reach the tool relative to ``--root``, and
the CLI's exit codes and ``lucille.toml`` handling hold.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, Workspace

SAMPLES = Path(__file__).resolve().parents[2] / "cobol" / "samples"
ENTERPRISE = SAMPLES / "enterprise"

#: Every run: no config from the test's cwd, no facts cache under $HOME,
#: parsed in this process.
QUIET = ["--no-disk-cache", "--workers", "1"]


def _question(argv: list[str], *flags: str) -> int:
    """``lu cobol analyze <question>`` for *argv* (``[question, *args]``)."""
    return lucille_main(["cobol", "analyze", argv[0], *flags, *argv[1:]])


def _run(argv: list[str], capsys) -> tuple[int, str, str]:
    code = _question(argv, "--no-config")
    out, err = capsys.readouterr()
    return code, out, err


def _json(argv: list[str], capsys) -> dict:
    code, out, err = _run([*argv, "--json", *QUIET], capsys)
    assert code == 0, err
    return json.loads(out)


def _enterprise_tools() -> CobolTools:
    return CobolTools(
        Workspace(
            ENTERPRISE,
            ProjectConfig(copybook_path=(str(ENTERPRISE / "copybooks"),)),
        )
    )


@pytest.fixture
def jcl_root(tmp_path: Path) -> Path:
    """The lineage programs beside the sample JCL (FEEJOB runs READER)."""
    target = tmp_path / "src"
    shutil.copytree(SAMPLES / "lineage", target)
    for jcl in (SAMPLES / "jcl").glob("*.jcl"):
        shutil.copy(jcl, target / jcl.name)
    return target


class TestSlice:
    ARGS = [
        "slice",
        "BATCHSEQ.cbl",
        "WS-DEBIT-TOTAL",
        "--root",
        str(ENTERPRISE),
        "--copybook-path",
        str(ENTERPRISE / "copybooks"),
    ]

    def test_json_is_the_tool_answer(self, capsys) -> None:
        got = _json(self.ARGS, capsys)
        assert got == _enterprise_tools().slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL")
        assert got["answer"]["found"] is True

    def test_text_lists_each_statement_at_its_line(self, capsys) -> None:
        code, out, _ = _run([*self.ARGS, *QUIET], capsys)
        assert code == 0
        assert out.startswith("slice WS-DEBIT-TOTAL (backward) -- BATCHSEQ")
        assert "2000-SELECT-INPUT:" in out
        assert "BATCHSEQ.cbl:142  [data]  WHEN 'D' ADD SORT-AMOUNT" in out
        assert "SORT-REC.SORT-AMOUNT -> WS-COUNTERS.WS-DEBIT-TOTAL" in out

    def test_forward_and_aliases_reach_the_tool(self, capsys) -> None:
        got = _json([*self.ARGS, "--forward", "--aliases", "--limit", "2"], capsys)
        want = _enterprise_tools().slice(
            "BATCHSEQ.cbl", "WS-DEBIT-TOTAL", "forward", None, 2, True
        )
        assert got == want
        assert got["answer"]["direction"] == "forward"

    def test_a_path_typed_from_the_cwd_is_made_relative_to_root(
        self, capsys, monkeypatch
    ) -> None:
        monkeypatch.chdir(ENTERPRISE.parent)
        args = [
            "slice",
            "enterprise/BATCHSEQ.cbl",
            "WS-DEBIT-TOTAL",
            "--root",
            "enterprise",
        ]
        got = _json(args, capsys)
        assert got["program"]["file"] == "BATCHSEQ.cbl"

    def test_an_unknown_file_exits_1(self, capsys) -> None:
        code, out, err = _run(
            ["slice", "NOPE.cbl", "X", "--root", str(ENTERPRISE), *QUIET], capsys
        )
        assert code == 2
        assert out == ""
        assert "NOPE.cbl" in err

    @pytest.mark.parametrize("fmt", [["--json"], []])
    def test_an_unknown_field_prints_the_answer_and_exits_1(self, capsys, fmt) -> None:
        args = [*self.ARGS[:2], "WS-DEBT-TOTAL", *self.ARGS[3:]]
        code, out, _ = _run([*args, *fmt, *QUIET], capsys)
        assert code == 1  # #924
        assert out
        if fmt:
            assert json.loads(out)["answer"]["found"] is False

    def test_output_file(self, capsys, tmp_path) -> None:
        target = tmp_path / "slice.json"
        code, out, _ = _run(
            [*self.ARGS, "--json", "--compact", "-o", str(target), *QUIET], capsys
        )
        assert code == 0 and out == ""
        assert json.loads(target.read_text())["answer"]["found"] is True


class TestBrief:
    def test_json_is_the_tool_answer(self, capsys) -> None:
        got = _json(["brief", "BATCHSEQ.cbl", "--root", str(ENTERPRISE)], capsys)
        tools = CobolTools(Workspace(ENTERPRISE, ProjectConfig()))
        assert got == tools.program_brief("BATCHSEQ.cbl")
        assert got["answer"]["program_id"] == "BATCHSEQ"

    def test_text_names_files_and_lint_locations(self, capsys) -> None:
        code, out, _ = _run(
            ["brief", "BATCHSEQ.cbl", "--root", str(ENTERPRISE), *QUIET], capsys
        )
        assert code == 0
        assert out.startswith("brief -- BATCHSEQ (BATCHSEQ.cbl)")
        assert "  - REPORT-FILE" in out
        assert "access_legend: C=create R=read U=update D=delete" in out
        assert "BATCHSEQ.cbl:24  file REPORT-FILE declares FILE STATUS" in out

    def test_follow_calls(self, capsys, jcl_root) -> None:
        got = _json(
            ["brief", "WRITER.cbl", "--root", str(jcl_root), "--follow-calls"],
            capsys,
        )
        tools = CobolTools(Workspace(jcl_root, ProjectConfig()))
        assert got == tools.program_brief("WRITER.cbl", follow_calls=True)


class TestCallersOf:
    def test_paragraph(self, capsys) -> None:
        got = _json(
            [
                "callers-of",
                "2000-SELECT-INPUT",
                "BATCHSEQ.cbl",
                "--root",
                str(ENTERPRISE),
            ],
            capsys,
        )
        callers = got["answer"]["procedures"][0]["callers"]
        assert [c["location"]["line"] for c in callers] == [98]

    def test_program_across_the_root(self, capsys, jcl_root) -> None:
        got = _json(["callers-of", "SUBPGM", "--root", str(jcl_root)], capsys)
        tools = CobolTools(Workspace(jcl_root, ProjectConfig()))
        assert got == tools.callers_of(None, "SUBPGM")
        assert got["answer"]["kind"] == "program"
        assert got["answer"]["caller_count"] >= 1

    def test_text(self, capsys) -> None:
        code, out, _ = _run(
            [
                "callers-of",
                "2000-SELECT-INPUT",
                "BATCHSEQ.cbl",
                "--root",
                str(ENTERPRISE),
                *QUIET,
            ],
            capsys,
        )
        assert code == 0
        assert "- BATCHSEQ.cbl:98" in out
        assert "from: 0000-MAIN" in out

    def test_a_stray_character_in_a_pli_member_is_no_partial_parse(
        self, capsys, tmp_path
    ) -> None:
        # #539: the walker skips the stray '?' and reads every statement, so
        # the answer is whole and the question exits 0, not 2.
        (tmp_path / "DRV.pli").write_text(
            "DRV: PROC OPTIONS(MAIN);\n  CALL SUBX;\n?\n  CALL SUBY;\nEND DRV;\n"
        )
        code, out, err = _run(
            ["callers-of", "SUBY", "--root", str(tmp_path), "--json", *QUIET], capsys
        )
        assert code == 0, err
        got = json.loads(out)
        assert got["answer"]["caller_count"] == 1
        assert not got.get("caveats"), got["caveats"]

    def test_an_unterminated_pli_string_is_still_a_partial_parse(
        self, capsys, tmp_path
    ) -> None:
        (tmp_path / "DRV.pli").write_text(
            "DRV: PROC;\n  CALL SUBX;\n  X = 'never closed;\n  CALL SUBY;\nEND DRV;\n"
        )
        code, out, _ = _run(
            ["callers-of", "SUBX", "--root", str(tmp_path), "--json", *QUIET], capsys
        )
        assert code == 2
        kinds = [c["kind"] for c in json.loads(out)["caveats"]]
        assert "partial-parse" in kinds


class TestUnknownNamesExit1:
    """#924: ``found: false`` is a request the tool cannot answer."""

    def test_unknown_paragraph(self, capsys) -> None:
        code, out, _ = _run(
            ["callers-of", "NO-PARA", "BATCHSEQ.cbl", "--root", str(ENTERPRISE)]
            + ["--json", *QUIET],
            capsys,
        )
        assert code == 1
        assert json.loads(out)["answer"]["found"] is False

    def test_unknown_program(self, capsys, jcl_root) -> None:
        code, out, _ = _run(
            ["callers-of", "NOSUCHPG", "--root", str(jcl_root), "--json", *QUIET],
            capsys,
        )
        assert code == 1
        assert json.loads(out)["answer"]["found"] is False

    def test_unknown_where_from_field(self, capsys, jcl_root) -> None:
        code, out, _ = _run(
            ["where-from", "NO-SUCH", "--root", str(jcl_root), "--json", *QUIET],
            capsys,
        )
        assert code == 1
        assert json.loads(out)["answer"]["found"] is False

    def test_jobs_running_nothing_is_an_answer(self, capsys, jcl_root) -> None:
        code, _, err = _run(
            ["jobs-running", "NOSUCHPG", "--root", str(jcl_root), "--json", *QUIET],
            capsys,
        )
        assert code == 0, err


class TestWhereFrom:
    def test_json_is_the_tool_answer(self, capsys, jcl_root) -> None:
        got = _json(
            ["where-from", "WS-FEE", "READER.cbl", "--root", str(jcl_root)], capsys
        )
        tools = CobolTools(Workspace(jcl_root, ProjectConfig()))
        assert got == tools.where_from("WS-FEE", "READER.cbl")
        assert "WRITER" in got["answer"]["programs"]

    def test_depth_and_full_paths_reach_the_tool(self, capsys, jcl_root) -> None:
        got = _json(
            [
                "where-from",
                "WS-FEE",
                "READER.cbl",
                "--root",
                str(jcl_root),
                "--depth",
                "0",
                "--full-paths",
            ],
            capsys,
        )
        tools = CobolTools(Workspace(jcl_root, ProjectConfig()))
        assert got == tools.where_from("WS-FEE", "READER.cbl", None, 0, None, True)
        assert got["answer"]["programs"] == ["READER"]

    def test_negative_depth_is_rejected(self, capsys, jcl_root) -> None:
        code, _, err = _run(
            ["where-from", "WS-FEE", "--root", str(jcl_root), "--depth", "-1"],
            capsys,
        )
        assert code == 2
        assert "--depth" in err


class TestFindStatements:
    def test_verb_across_the_root(self, capsys) -> None:
        got = _json(
            ["find-statements", "--verb", "WRITE", "--root", str(ENTERPRISE)], capsys
        )
        tools = CobolTools(Workspace(ENTERPRISE, ProjectConfig()))
        assert got == tools.find_statements(verb="WRITE")
        assert got["answer"]["by_verb"] == {"WRITE": got["answer"]["match_count"]}

    def test_one_file_and_paragraph(self, capsys) -> None:
        got = _json(
            [
                "find-statements",
                "BATCHSEQ.cbl",
                "--verb",
                "WRITE",
                "--paragraph",
                "3100-PRINT-LINE",
                "--root",
                str(ENTERPRISE),
            ],
            capsys,
        )
        lines = [s["location"]["line"] for s in got["answer"]["statements"]]
        assert lines == [145]

    def test_operand_and_role(self, capsys) -> None:
        got = _json(
            [
                "find-statements",
                "--operand",
                "WS-DEBIT-TOTAL",
                "--role",
                "write",
                "--root",
                str(ENTERPRISE),
            ],
            capsys,
        )
        tools = CobolTools(Workspace(ENTERPRISE, ProjectConfig()))
        assert got == tools.find_statements(operand="WS-DEBIT-TOTAL", role="write")

    def test_text_cites_and_names_the_cut(self, capsys) -> None:
        code, out, _ = _run(
            [
                "find-statements",
                "--verb",
                "WRITE",
                "--limit",
                "1",
                "--root",
                str(ENTERPRISE),
                *QUIET,
            ],
            capsys,
        )
        assert code == 0
        assert "- BATCHSEQ.cbl:117  WRITE REPORT-REC" in out
        assert "Lists cut (raise --limit for more): statements (1 of" in out

    def test_bad_limit(self, capsys) -> None:
        code, _, err = _run(
            ["find-statements", "--verb", "WRITE", "--limit", "0"], capsys
        )
        assert code == 2
        assert "--limit" in err


class TestJcl:
    def test_jobs_running(self, capsys, jcl_root) -> None:
        got = _json(["jobs-running", "READER", "--root", str(jcl_root)], capsys)
        tools = CobolTools(Workspace(jcl_root, ProjectConfig()))
        assert got == tools.jobs_running("READER")
        assert [s["name"] for s in got["answer"]["steps"]] == ["STEP030"]

    def test_jobs_running_follow_calls(self, capsys, jcl_root) -> None:
        got = _json(
            ["jobs-running", "WRITER", "--root", str(jcl_root), "--follow-calls"],
            capsys,
        )
        tools = CobolTools(Workspace(jcl_root, ProjectConfig()))
        assert got == tools.jobs_running("WRITER", follow_calls=True)

    def test_jobs_running_text(self, capsys, jcl_root) -> None:
        code, out, _ = _run(
            ["jobs-running", "READER", "--root", str(jcl_root), *QUIET], capsys
        )
        assert code == 0
        assert "- FEEJOB.jcl:12  STEP030" in out
        assert "dataset: PROD.ACCT.MASTER" in out

    def test_dataset_users(self, capsys, jcl_root) -> None:
        got = _json(
            ["dataset-users", "PROD.FEE.SUMMARY", "--root", str(jcl_root)], capsys
        )
        tools = CobolTools(Workspace(jcl_root, ProjectConfig()))
        assert got == tools.dataset_users("PROD.FEE.SUMMARY")
        assert got["answer"]["by_access"] == {"create": ["SORT"], "read": ["READER"]}

    def test_dataset_users_text(self, capsys, jcl_root) -> None:
        code, out, _ = _run(
            ["dataset-users", "PROD.FEE.*", "--root", str(jcl_root), *QUIET], capsys
        )
        assert code == 0
        assert out.startswith("dataset-users PROD.FEE.*")
        assert "- FEEJOB.jcl:13  FEEJOB" in out


class TestConfig:
    def test_root_cobol_yml_supplies_copybook_path(
        self, capsys, tmp_path, monkeypatch
    ) -> None:
        root = tmp_path / "root"
        shutil.copytree(ENTERPRISE, root)
        (root / "lucille.toml").write_text(
            """\
[cobol]
version = 1

[cobol.project]
copybook_path = ["copybooks"]
"""
        )
        monkeypatch.chdir(tmp_path)
        code, out, err = _run_with_config(
            ["slice", "root/BATCHSEQ.cbl", "WS-DEBIT-TOTAL", "--root", "root"],
            capsys,
        )
        assert code == 0, err
        want = _enterprise_tools().slice("BATCHSEQ.cbl", "WS-DEBIT-TOTAL")
        assert json.loads(out)["answer"] == want["answer"]
        # The workspace applies every parse setting: nothing goes unapplied.
        assert "has no flag" not in err

    def test_partial_parse_exits_2_with_the_answer(self, capsys, tmp_path) -> None:
        (tmp_path / "BAD.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. BAD.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-A PIC 9.\n"
            "       PROCEDURE DIVISION.\n"
            "           MOVE 1 TO WS-A.\n"
            "           IF IF IF ) ( WS-A.\n"
            "           GOBACK.\n"
        )
        code, out, _ = _run(
            ["brief", "BAD.cbl", "--root", str(tmp_path), "--json", *QUIET], capsys
        )
        result = json.loads(out)
        assert any(c["kind"] == "partial-parse" for c in result["caveats"])
        assert code == 2

    def test_auto_discovers_copybooks_when_no_lucille_toml(
        self, capsys, tmp_path, monkeypatch
    ) -> None:
        # P1 #6: conventional copybook directories (copy/, cpy/, copybooks/,
        # case-insensitive, including nested app/cpy/ and extensionless members)
        # are auto-discovered when neither lucille.toml nor --copybook-path is set.
        root = tmp_path / "ws"
        (root / "app" / "cbl").mkdir(parents=True)
        (root / "app" / "CPY").mkdir(parents=True)
        (root / "app" / "CPY" / "ACCTREC").write_text(
            "       01  ACCT-REC.\n           05  ACCT-BAL PIC S9(7)V99.\n"
        )
        (root / "app" / "cbl" / "UPD.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. UPD.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY ACCTREC.\n"
            "       PROCEDURE DIVISION.\n"
            "           ADD 1 TO ACCT-BAL.\n"
            "           GOBACK.\n"
        )
        monkeypatch.chdir(tmp_path)
        code, out, err = _run_with_config(
            ["change-scope", "ACCT-BAL", "--root", str(root)],
            capsys,
        )
        assert code == 0, err
        result = json.loads(out)
        assert result["answer"]["found"] is True
        assert result["answer"]["recompile"] == ["UPD"]
        assert result["answer"]["declared_in"] == ["app/CPY/ACCTREC"]

    def test_auto_discovery_does_not_hide_mixed_program_dir(
        self, capsys, tmp_path, monkeypatch
    ) -> None:
        # A non-conventional directory holding both .cbl and .cpy must not be
        # added to copybook_path (Workspace._walk skips copybook roots).
        root = tmp_path / "mixed"
        (root / "src").mkdir(parents=True)
        (root / "src" / "EXTRA.cpy").write_text("       01  EX-X PIC X.\n")
        (root / "src" / "PROG.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PROG.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-LOCAL PIC 9(3).\n"
            "       PROCEDURE DIVISION.\n"
            "           MOVE 1 TO WS-LOCAL.\n"
            "           GOBACK.\n"
        )
        monkeypatch.chdir(tmp_path)
        code, out, err = _run_with_config(
            ["change-scope", "WS-LOCAL", "--root", str(root)],
            capsys,
        )
        assert code == 0, err
        result = json.loads(out)
        assert result["answer"]["found"] is True
        assert result["answer"]["recompile"] == ["PROG"]

    def test_explicit_copybook_path_overrides_auto_discovery(
        self, capsys, tmp_path, monkeypatch
    ) -> None:
        root = tmp_path / "override"
        (root / "copy").mkdir(parents=True)
        (root / "alt").mkdir(parents=True)
        (root / "copy" / "REC.cpy").write_text("       01  FROM-COPY PIC X.\n")
        (root / "alt" / "REC.cpy").write_text("       01  FROM-ALT PIC X.\n")
        (root / "P.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. P.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY REC.\n"
            "       PROCEDURE DIVISION.\n"
            "           DISPLAY FROM-ALT.\n"
            "           GOBACK.\n"
        )
        monkeypatch.chdir(tmp_path)
        code, out, err = _run_with_config(
            [
                "change-scope",
                "FROM-ALT",
                "--root",
                str(root),
                "--copybook-path",
                str(root / "alt"),
            ],
            capsys,
        )
        assert code == 0, err
        result = json.loads(out)
        assert result["answer"]["found"] is True
        assert result["answer"]["declared_in"] == ["alt/REC.cpy"]


def _run_with_config(argv: list[str], capsys) -> tuple[int, str, str]:
    """Like :func:`_run`, but lucille.toml discovery left on."""
    code = _question([*argv, "--json", *QUIET])
    out, err = capsys.readouterr()
    return code, out, err
