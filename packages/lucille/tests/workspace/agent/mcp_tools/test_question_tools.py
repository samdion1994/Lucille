"""MCP tools: control-flow notes, table users and the impact questions."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol.api import (
    ProjectConfig,
)
from lucille.workspace.agent import (
    CobolTools,
    Workspace,
)
from tests.workspace.agent.mcp_tools._helpers import (
    REPORT,
    program,
    tools_for_2,
    write,
)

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


SQL_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT CODE FROM APP.TYPES
           END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           {sql}
           GOBACK.
"""


DLI_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FUNC PIC X(4) VALUE 'ISRT'.
       01  SEG  PIC X(10).
       LINKAGE SECTION.
       01  PCB  PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           {dli}
           GOBACK.
"""


class TestControlFlowNotes:
    def test_falling_off_the_end_and_through_every_paragraph(
        self, tmp_path: Path
    ) -> None:
        write(tmp_path, "FALLS.cbl", FALLS)
        notes = tools_for_2(tmp_path).program_brief("FALLS.cbl")["answer"][
            "control_flow_notes"
        ]
        assert notes == [
            "no GOBACK, STOP RUN, EXIT PROGRAM or EXEC CICS RETURN: control "
            "falls off the end of the last procedure, C-END",
            "nothing is PERFORMed or GONE TO: the paragraphs run once each, "
            "in order, by falling through: A-OPEN -> B-READ -> C-END",
            "declared but never OPENed: OUT-FILE",
            "OPENed but never CLOSEd: IN-FILE",
        ]

    def test_absent_for_a_program_that_performs_and_ends(self, tmp_path: Path) -> None:
        text = (
            FALLS.replace(
                "       A-OPEN.\n", "       A-OPEN.\n           PERFORM B-READ.\n"
            )
            .replace("DISPLAY 'DONE'.", "CLOSE IN-FILE.\n           GOBACK.")
            .replace("OPEN INPUT IN-FILE.", "OPEN INPUT IN-FILE OUTPUT OUT-FILE.")
            .replace("CLOSE IN-FILE.", "CLOSE IN-FILE OUT-FILE.")
        )
        write(tmp_path, "FALLS.cbl", text)
        answer = tools_for_2(tmp_path).program_brief("FALLS.cbl")["answer"]
        assert "control_flow_notes" not in answer

    def test_a_sort_work_file_is_never_said_unopened(self, tmp_path: Path) -> None:
        text = FALLS.replace("       FD  OUT-FILE.", "       SD  OUT-FILE.")
        write(tmp_path, "FALLS.cbl", text)
        notes = tools_for_2(tmp_path).program_brief("FALLS.cbl")["answer"][
            "control_flow_notes"
        ]
        assert not any("never OPENed" in n for n in notes)


class TestTableUsers:
    def test_programs_that_change_and_only_read_a_table(self, tmp_path: Path) -> None:
        write(
            tmp_path,
            "cbl/WRITER.cbl",
            SQL_PROGRAM.format(
                name="WRITER",
                sql="EXEC SQL DELETE FROM APP.TYPES WHERE CODE = 1 END-EXEC.",
            ),
        )
        write(
            tmp_path,
            "cbl/READER.cbl",
            SQL_PROGRAM.format(name="READER", sql="EXEC SQL OPEN C1 END-EXEC."),
        )
        tools = tools_for_2(tmp_path)
        found = tools.find_statements(operand="APP.TYPES")["answer"]
        assert found["programs_by_role"]["changed_by"]["programs"] == {
            "WRITER": ["EXEC SQL DELETE at cbl/WRITER.cbl:10"]
        }
        assert found["programs_by_role"]["only_read_by"]["programs"] == ["READER"]
        # The unqualified name finds the same statements.
        assert tools.find_statements(operand="TYPES")["answer"]["match_count"] == 2
        sql = tools.dataset_users("TYPES")["answer"]["sql_programs"]
        assert sql["change_it"]["programs"] == {
            "WRITER": ["DELETE in MAIN-PARA at cbl/WRITER.cbl:10"]
        }
        assert sql["only_read_it"]["programs"] == {
            "READER": ["OPEN cursor C1 in MAIN-PARA at cbl/READER.cbl:10"]
        }


class TestOtherForms:
    def test_an_exec_dli_search_counts_the_call_form(self, tmp_path: Path) -> None:
        write(
            tmp_path,
            "cbl/ONLINE.cbl",
            DLI_PROGRAM.format(
                name="ONLINE",
                dli="EXEC DLI GU USING PCB(1) SEGMENT(ROOTSEG) INTO(SEG) END-EXEC.",
            ),
        )
        write(
            tmp_path,
            "cbl/BATCH.cbl",
            DLI_PROGRAM.format(name="BATCH", dli="CALL 'CBLTDLI' USING FUNC PCB SEG."),
        )
        tools = tools_for_2(tmp_path)
        answer = tools.find_statements(verb="EXEC DLI")["answer"]
        assert answer["match_count"] == 1
        assert answer["other_forms"]["programs"] == {"BATCH": 1}
        back = tools.find_statements(verb="CALL", literal="CBLTDLI")["answer"]
        assert back["other_forms"]["programs"] == {"ONLINE": 1}
        assert back["other_forms"]["form"] == "EXEC DLI"

    def test_counted_with_no_exec_dli_and_absent_for_a_plain_search(
        self, tmp_path: Path
    ) -> None:
        write(
            tmp_path,
            "cbl/BATCH.cbl",
            DLI_PROGRAM.format(name="BATCH", dli="CALL 'CBLTDLI' USING FUNC PCB SEG."),
        )
        answer = tools_for_2(tmp_path).find_statements(verb="EXEC DLI")["answer"]
        assert "other_forms" in answer
        answer = tools_for_2(tmp_path).find_statements(verb="CALL")["answer"]
        assert "other_forms" not in answer


JOB = """\
//NIGHTLY  JOB (A),'X'
//FIRST    EXEC PGM=IEFBR14
//SECOND   EXEC PGM=REPORT,COND=(0,NE)
"""


ACCOUNTS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  BAL      PIC 9(5).
       01  OUT      PIC 9(5).
       PROCEDURE DIVISION.
           {body}
           GOBACK.
"""


LOAD = """\
//LOAD     JOB (A),'X'
//DEL      EXEC PGM=IDCAMS
//SYSIN    DD  *
  DELETE PROD.MASTER CLUSTER
/*
//COPY     EXEC PGM=IEBGENER
//SYSUT1   DD  DSN=PROD.IN,DISP=SHR
//SYSUT2   DD  DSN=PROD.MASTER,DISP=OLD
"""


class TestNotAffected:
    def test_the_neighbours_that_do_not_copy_it_are_named(self, tmp_path: Path) -> None:
        write(tmp_path, "cpy/AREA.cpy", "       01  AREA-REC PIC X(10).\n")
        write(tmp_path, "app/USER.cbl", program("USER", "AREA"))
        write(tmp_path, "app/OTHER.cbl", program("OTHER"))
        write(tmp_path, "far/AWAY.cbl", program("AWAY"))
        tools = CobolTools(
            Workspace(tmp_path, ProjectConfig(copybook_path=(str(tmp_path / "cpy"),)))
        )
        answer = tools.impact_of_change("AREA")["answer"]
        assert [r["program"] for r in answer["copied_by"]] == ["USER"]
        assert answer["not_affected"]["programs"] == ["OTHER"]
        assert answer["not_affected"]["count"] == 1
        assert answer["not_affected"]["folders"] == ["app"]

    def test_absent_when_every_neighbour_copies_it(self, tmp_path: Path) -> None:
        write(tmp_path, "cpy/AREA.cpy", "       01  AREA-REC PIC X(10).\n")
        write(tmp_path, "app/USER.cbl", program("USER", "AREA"))
        tools = CobolTools(
            Workspace(tmp_path, ProjectConfig(copybook_path=(str(tmp_path / "cpy"),)))
        )
        assert "not_affected" not in tools.impact_of_change("AREA")["answer"]


class TestProgramsByRole:
    def test_writers_and_readers_counted(self, tmp_path: Path) -> None:
        write(tmp_path, "POST.cbl", ACCOUNTS.format(name="POST", body="ADD 1 TO BAL"))
        write(
            tmp_path, "SHOW.cbl", ACCOUNTS.format(name="SHOW", body="MOVE BAL TO OUT")
        )
        tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
        roles = tools.find_statements(operand="BAL")["answer"]["programs_by_role"]
        assert roles["changed_by"] == {
            "count": 1,
            "programs": {"POST": ["ADD at POST.cbl:8"]},
        }
        assert roles["only_read_by"] == {"count": 1, "programs": ["SHOW"]}


class TestJobsByEffect:
    def test_changing_and_reading_jobs_counted(self, tmp_path: Path) -> None:
        write(tmp_path, "LOAD.jcl", LOAD)
        write(tmp_path, "REPORT.jcl", REPORT)
        tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
        effect = tools.dataset_users("PROD.MASTER")["answer"]["jobs_by_effect"]
        assert effect == {
            "change_it": {
                "count": 1,
                "jobs": {
                    "LOAD": ["DEL: DELETE", "COPY: write by IEBGENER from PROD.IN"]
                },
            },
            "only_read_it": {"count": 1, "jobs": ["REPORT"]},
        }
        uses = tools.dataset_users("PROD.**")["answer"]["uses"]
        (copy,) = [u for u in uses if u["dataset"] == "PROD.IN"]
        assert copy["copied_to"] == ["PROD.MASTER"]


class TestMemberFilesToChange:
    def test_a_copybook_and_a_pli_include_of_one_member(self, tmp_path: Path) -> None:
        write(tmp_path, "cpy/PAYREC.cpy", "       01  PAYREC PIC X(10).\n")
        write(tmp_path, "include/PAYREC.inc", " DCL 1 PAYREC CHAR(10);\n")
        write(tmp_path, "cbl/PAYCBL.cbl", program("PAYCBL", "PAYREC"))
        write(
            tmp_path,
            "pli/PAYPLI.pli",
            " PAYPLI: PROC OPTIONS(MAIN);\n   %INCLUDE PAYREC;\n END PAYPLI;\n",
        )
        tools = CobolTools(
            Workspace(tmp_path, ProjectConfig(copybook_path=(str(tmp_path / "cpy"),)))
        )
        answer = tools.impact_of_change("PAYREC")["answer"]
        assert answer["member_files_to_change"]["files"] == [
            "cpy/PAYREC.cpy",
            "include/PAYREC.inc",
        ]
