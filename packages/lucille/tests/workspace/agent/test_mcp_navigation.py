"""read_procedure and find_statements (``lucille.workspace.agent.navigation``)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, ToolError, Workspace
from lucille.workspace.agent.navigation import statement_verb
from lucille.workspace.agent.tools.brief import compare_sources

SAMPLES = Path(__file__).resolve().parents[2] / "cobol" / "samples"
ENTERPRISE = SAMPLES / "enterprise"


def _tools(root: Path = ENTERPRISE) -> CobolTools:
    return CobolTools(
        Workspace(root, ProjectConfig(copybook_path=(str(root / "copybooks"),)))
    )


def _disk_line(root: Path, file: str, line: int) -> str:
    return (root / file).read_text(errors="replace").splitlines()[line - 1]


class TestReadProcedure:
    def test_a_paragraph_is_whole_and_cited(self) -> None:
        answer = _tools().read_procedure("BATCHSEQ.cbl", "1000-INIT")["answer"]
        assert answer["found"] is True and answer["kind"] == "paragraph"
        (segment,) = answer["segments"]
        assert segment["lines"][0].strip() == "1000-INIT."
        for offset, text in enumerate(segment["lines"]):
            assert (
                _disk_line(ENTERPRISE, segment["file"], segment["start_line"] + offset)
                == text
            )
        # Ends before the next paragraph header.
        next_line = _disk_line(
            ENTERPRISE, segment["file"], segment["start_line"] + len(segment["lines"])
        )
        assert next_line[7:11].strip()

    def test_the_last_paragraph_runs_to_its_end(self) -> None:
        tools = _tools()
        brief = tools.program_brief("BATCHSEQ.cbl")["answer"]
        flow_names = [
            line.strip().rstrip(".")
            for line in (ENTERPRISE / "BATCHSEQ.cbl").read_text().splitlines()
            if len(line) > 8
            and line[7:11].strip()
            and line.rstrip().endswith(".")
            and "DIVISION" not in line
            and "SECTION" not in line
        ]
        last = flow_names[-1]
        answer = tools.read_procedure("BATCHSEQ.cbl", last)["answer"]
        assert answer["found"], brief
        text = "\n".join(answer["segments"][-1]["lines"])
        assert text.rstrip().endswith(".")

    def test_copybook_lines_are_a_segment_in_the_member(self, tmp_path: Path) -> None:
        (tmp_path / "copybooks").mkdir()
        (tmp_path / "copybooks" / "LOGIT.cpy").write_text(
            "           DISPLAY 'ONE'\n           DISPLAY 'TWO'.\n"
        )
        (tmp_path / "MAIN.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MAIN.\n"
            "       PROCEDURE DIVISION.\n"
            "       0000-MAIN.\n"
            "           COPY LOGIT.\n"
            "           GOBACK.\n"
            "       9000-OTHER.\n"
            "           STOP RUN.\n"
        )
        answer = _tools(tmp_path).read_procedure("MAIN.cbl", "0000-MAIN")["answer"]
        assert [
            (s["file"], s["start_line"], len(s["lines"])) for s in answer["segments"]
        ] == [
            ("MAIN.cbl", 4, 1),
            ("copybooks/LOGIT.cpy", 1, 2),
            ("MAIN.cbl", 6, 1),
        ]

    def test_not_found_suggests(self) -> None:
        answer = _tools().read_procedure("BATCHSEQ.cbl", "1000-INTI")["answer"]
        assert answer["found"] is False
        assert "1000-INIT" in answer["suggestions"]

    def test_a_section_lists_its_paragraphs(self) -> None:
        answer = _tools().read_procedure("DECLARE.cbl", "MAIN-LOGIC")["answer"]
        assert answer["kind"] == "section"
        assert "0000-MAIN" in answer["paragraphs"]


class TestFindStatements:
    def test_verb_over_the_root(self) -> None:
        answer = _tools().find_statements(verb="write")["answer"]
        assert answer["scope"] == "workspace"
        assert answer["match_count"] == sum(answer["by_verb"].values())
        for row in answer["statements"]:
            assert row["verb"] == "WRITE"
            text = _disk_line(
                ENTERPRISE, row["location"]["file"], row["location"]["line"]
            )
            assert "WRITE" in text.upper()

    def test_verb_prefix_matches_exec_commands(self) -> None:
        answer = _tools().find_statements(verb="EXEC CICS")["answer"]
        assert answer["match_count"] > 0
        assert all(r["verb"].startswith("EXEC CICS ") for r in answer["statements"])
        assert _tools().find_statements(verb="WRIT")["answer"]["match_count"] == 0

    def test_operand_with_role_in_one_file(self) -> None:
        tools = _tools()
        anywhere = tools.find_statements(operand="WS-EOF", file="BATCHSEQ.cbl")
        answer = anywhere["answer"]
        assert answer["scope"] == "file"
        roles = {r for row in answer["statements"] for r in row["operand_roles"]}
        if "write" in roles:
            writes = tools.find_statements(
                operand="WS-EOF", role="write", file="BATCHSEQ.cbl"
            )["answer"]
            assert 0 < writes["match_count"] <= answer["match_count"]
            assert all("write" in r["operand_roles"] for r in writes["statements"])

    def test_literal_and_paragraph(self) -> None:
        answer = _tools().find_statements(paragraph="1000-INIT", file="BATCHSEQ.cbl")[
            "answer"
        ]
        assert answer["match_count"] > 0
        assert {r["paragraph"] for r in answer["statements"]} == {"1000-INIT"}
        literal = _tools().find_statements(literal="open", file="BATCHSEQ.cbl")
        assert all("OPEN" in r["text"].upper() for r in literal["answer"]["statements"])
        assert literal["caveats"][0]["kind"] == "incomplete-analysis"

    def test_needs_a_filter_and_suggests(self) -> None:
        with pytest.raises(ToolError):
            _tools().find_statements()
        answer = _tools().find_statements(verb="WRTE", file="BATCHSEQ.cbl")["answer"]
        assert "WRITE" in answer["suggestions"]

    def test_copybook_statements_are_found_in_the_member(self, tmp_path: Path) -> None:
        root = tmp_path / "ws"
        (root / "copybooks").mkdir(parents=True)
        (root / "copybooks" / "LOGIT.cpy").write_text(
            "           DISPLAY 'FROM-THE-COPYBOOK'.\n"
        )
        (root / "MAIN.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MAIN.\n"
            "       PROCEDURE DIVISION.\n"
            "       0000-MAIN.\n"
            "      * DISPLAY 'IN-A-COMMENT'\n"
            "           COPY LOGIT.\n"
            "           GOBACK.\n"
        )
        answer = _tools(root).find_statements(verb="DISPLAY")["answer"]
        assert [r["location"] for r in answer["statements"]] == [
            {"file": "copybooks/LOGIT.cpy", "line": 1}
        ]
        assert answer["statements"][0]["paragraph"] == "0000-MAIN"

    def test_index_is_rebuilt_when_a_program_changes(self, tmp_path: Path) -> None:
        root = tmp_path / "ent"
        shutil.copytree(ENTERPRISE, root)
        tools = _tools(root)
        before = tools.find_statements(verb="GOBACK")["answer"]["match_count"]
        (root / "EXTRA.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. EXTRA.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
        )
        after = tools.find_statements(verb="GOBACK")["answer"]["match_count"]
        assert after == before + 1


def test_statement_verb_names_exec_commands() -> None:
    class Fake:
        _cics_command = "link"
        statement_type = "EXEC CICS"

    assert statement_verb(Fake()) == "EXEC CICS LINK"


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def tools_for(root: Path) -> CobolTools:
    return CobolTools(Workspace(root, ProjectConfig()))


FALLS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FALLS.
      * one
      * two
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
           SELECT OUT-FILE ASSIGN TO OUTFILE.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC PIC X(10).
       FD  OUT-FILE.
       01  OUT-REC PIC X(10).
       PROCEDURE DIVISION.
       A-OPEN.
           OPEN INPUT IN-FILE.
       B-READ.
           READ IN-FILE.
       C-END.
           DISPLAY 'DONE'.
"""


class TestAlsoDeclared:
    def test_a_twin_that_differs_only_in_comments(self, tmp_path: Path) -> None:
        write(tmp_path, "a/FALLS.cbl", FALLS)
        write(tmp_path, "b/COPYOF.cbl", FALLS.replace("* two", "* 2026"))
        answer = tools_for(tmp_path).program_brief("a/FALLS.cbl")["answer"]
        (twin,) = answer["also_declared_in"]
        assert twin["file"] == "b/COPYOF.cbl"
        assert twin["comments_only"] is True
        assert twin["comparison"] == "only comment lines differ: 1 line(s), at 4"

    def test_identical_and_code_differences(self) -> None:
        assert compare_sources(FALLS, FALLS) == {
            "identical": True,
            "comparison": "identical, line for line",
        }
        changed = compare_sources(FALLS, FALLS.replace("'DONE'", "'OVER'"))
        assert changed["identical"] is False
        assert changed["comments_only"] is False
        assert changed["differing_lines"] == [22]


DEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DEAD.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           GOBACK.
       ORPHAN-PARA.
           GO TO LOST-PARA.
       LOST-PARA.
           DISPLAY 'X'.
       WORK-PARA.
           DISPLAY 'W'.
       AFTER-WORK.
           DISPLAY 'A'.
"""

USER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. USER.
       PROCEDURE DIVISION.
       MAIN-PARA.
           COPY CALLIT.
           GOBACK.
"""


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    write(root, "cbl/DEAD.cbl", DEAD)
    write(root, "cbl/USER.cbl", USER)
    write(root, "cpy/CALLIT.cpy", "           CALL 'TARGET'.\n")
    return root


def tools_for_2(root: Path) -> CobolTools:
    config = ProjectConfig(copybook_path=(str(root / "cpy"),))
    return CobolTools(Workspace(root, config))


class TestCopiedAt:
    def test_a_call_in_a_copybook_names_the_copy_line(self, shop: Path) -> None:
        answer = tools_for_2(shop).callers_of(None, name="TARGET")["answer"]
        (caller,) = answer["callers"]
        assert caller["location"]["file"] == "cpy/CALLIT.cpy"
        assert caller["copied_at"] == {"file": "cbl/USER.cbl", "line": 5}


EXTRACT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EXTRACT.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'GETACCT'
           GOBACK.
"""

VSAM_GETACCT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GETACCT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ACCT-FILE ASSIGN TO BNKACC.
           SELECT OPTIONAL LOG-FILE ASSIGN TO ACCTLOG.
       DATA DIVISION.
       FILE SECTION.
       FD  ACCT-FILE.
       01  ACCT-REC               PIC X(40).
       FD  LOG-FILE.
       01  LOG-REC                PIC X(80).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT ACCT-FILE
           READ ACCT-FILE
           CLOSE ACCT-FILE
           GOBACK.
"""

SQL_GETACCT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GETACCT.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL SELECT ID INTO :WS-ID FROM ACCOUNTS END-EXEC
           GOBACK.
"""

EXTJOB = """\
//EXTJOB   JOB (ACCT),'BANK',CLASS=A
//EXTRACT  EXEC PGM=EXTRACT
//BNKACC   DD DSN=PROD.VSAM.BNKACC,DISP=SHR
"""


class TestImplementations:
    @pytest.fixture
    def bank(self, tmp_path: Path) -> Path:
        root = tmp_path / "bank"
        write(root, "core/EXTRACT.cbl", EXTRACT)
        write(root, "data/sql/GETACCT.cbl", SQL_GETACCT)
        write(root, "data/vsam/GETACCT.cbl", VSAM_GETACCT)
        write(root, "jcl/EXTJOB.jcl", EXTJOB)
        return root

    def test_the_step_says_which_version_it_runs(self, bank: Path) -> None:
        answer = CobolTools(Workspace(bank)).program_brief(
            "core/EXTRACT.cbl", follow_calls=True
        )["answer"]
        (row,) = answer["call_tree"]
        impls = {i["file"]: i for i in row["implementations"]}
        assert set(impls) == {"data/sql/GETACCT.cbl", "data/vsam/GETACCT.cbl"}
        sql, vsam = impls["data/sql/GETACCT.cbl"], impls["data/vsam/GETACCT.cbl"]
        assert sql["sql_tables"] == [{"name": "ACCOUNTS", "access": "-R--"}]
        assert "dds" not in sql
        # The OPTIONAL file's DD is not needed.
        assert vsam["dds"] == ["BNKACC"]
        assert vsam["dds_coded_by"] == [
            {
                "step": "jcl/EXTJOB.jcl EXTJOB.EXTRACT",
                "datasets": {"BNKACC": "PROD.VSAM.BNKACC"},
            }
        ]
        assert "data/vsam/GETACCT.cbl" in row["implementation_note"]

    def test_no_step_coding_the_dds(self, bank: Path) -> None:
        write(bank, "jcl/EXTJOB.jcl", EXTJOB.replace("//BNKACC", "//OTHER "))
        answer = CobolTools(Workspace(bank)).program_brief(
            "core/EXTRACT.cbl", follow_calls=True
        )["answer"]
        (row,) = answer["call_tree"]
        assert row["implementation_note"].startswith("no JCL step")
        assert all(not i.get("dds_coded_by") for i in row["implementations"])

    def test_one_source_no_implementations(self, bank: Path) -> None:
        (bank / "data/sql/GETACCT.cbl").unlink()
        answer = CobolTools(Workspace(bank)).program_brief(
            "core/EXTRACT.cbl", follow_calls=True
        )["answer"]
        assert "implementations" not in answer["call_tree"][0]


def program(name: str, body: str, linkage: str = "") -> str:
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {name}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-PGM               PIC X(8).",
        *(["       LINKAGE SECTION.", f"       {linkage}"] if linkage else []),
        "       PROCEDURE DIVISION.",
        *[f"           {line}" for line in body.splitlines() if line],
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


@pytest.fixture
def shop_2(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    # SCREEN issues EXEC CICS and CALLs DATES through a data item; LOGIC has
    # no EXEC CICS but takes DFHCOMMAREA; REPORT is run by JCL and CALLs
    # DATES by literal; DATES is a subroutine of both.
    write(
        root,
        "cbl/SCREEN.cbl",
        program(
            "SCREEN",
            "MOVE 'DATES' TO WS-PGM\nCALL WS-PGM\nEXEC CICS RETURN END-EXEC",
        ),
    )
    write(
        root,
        "cbl/LOGIC.cbl",
        program("LOGIC", "CALL 'DATES'", "01  DFHCOMMAREA PIC X(100)."),
    )
    write(root, "cbl/REPORT.cbl", program("REPORT", "CALL 'DATES'"))
    write(root, "cbl/DATES.cbl", program("DATES", "CONTINUE"))
    write(root, "cbl/LONELY.cbl", program("LONELY", "CONTINUE"))
    return root


class TestCallType:
    def test_literal_and_dynamic_calls_say_how_they_link(self, shop_2: Path) -> None:
        answer = tools_for(shop_2).callers_of(None, name="DATES")["answer"]
        by = {c["program"]: c for c in answer["callers"]}
        assert by["SCREEN"]["call_type"].startswith("dynamic: CALL of a data item")
        assert by["LOGIC"]["call_type"].startswith("CALL literal: static, unless")


class TestCommentedOut:
    def test_a_commented_copy_is_named_and_not_counted(self, shop_2: Path) -> None:
        write(shop_2, "cpy/AREA.cpy", "       01  AREA-REC PIC X(10).\n")
        write(
            shop_2,
            "cbl/USER.cbl",
            program("USER", "CONTINUE").replace(
                "       PROCEDURE DIVISION.",
                "       COPY AREA.\n       PROCEDURE DIVISION.",
            ),
        )
        write(
            shop_2,
            "cbl/OLD.cbl",
            program("OLD", "CONTINUE").replace(
                "       PROCEDURE DIVISION.",
                "      *    COPY AREA.\n       PROCEDURE DIVISION.",
            ),
        )
        tools = CobolTools(
            Workspace(shop_2, ProjectConfig(copybook_path=(str(shop_2 / "cpy"),)))
        )
        answer = tools.impact_of_change("AREA")["answer"]
        assert [r["program"] for r in answer["copied_by"]] == ["USER"]
        assert answer["commented_out"] == [
            {"file": "cbl/OLD.cbl", "line": 6, "text": "*    COPY AREA."}
        ]
        assert answer["commented_out_note"]
