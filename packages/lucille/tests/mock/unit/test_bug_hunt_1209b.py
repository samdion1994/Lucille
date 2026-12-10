"""Second 2026-12-09 bug hunt, `lu mock` batch: what needs no compiler
(the compiled repros are tests/mock/integration/test_bug_hunt_1209b.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.mock.dsl.generator.scaffold import _uncounted_output_lines
from lucille.mock.jobstream.runner import gdg_generation
from lucille.mock.model import MockCategory
from lucille.mock.runtime.db2_sqlite import (
    _db2_like,
    _ebcdic_collation,
    expand_host_structures,
    translate_db2_sql,
)
from lucille.mock.splicer.real_files import (
    FileLayout,
    compare_file,
    from_gnucobol_variable,
    to_gnucobol_variable,
    variable_records,
)
from tests.mock.unit._generate import _generate


def test_like_matches_case_as_written() -> None:
    assert _db2_like("A%", "A001") == 1
    assert _db2_like("A%", "a001") == 0
    assert _db2_like("A_0%", "AB01") == 1
    assert _db2_like("A!%%", "A%B", "!") == 1
    assert _db2_like("A!%%", "AXB", "!") == 0
    assert _db2_like("A%", None) is None


def test_character_compares_are_blank_padded() -> None:
    assert _ebcdic_collation("0001  ", "0001") == 0
    # EBCDIC: lower case before upper case before digits
    assert _ebcdic_collation("a", "A") < 0
    assert _ebcdic_collation("Z", "0") < 0


def test_expressions_compare_and_order_in_ebcdic() -> None:
    where = translate_db2_sql("SELECT A FROM T WHERE SUBSTR(ID, 1, 1) > '9'").sql
    assert "'9' COLLATE EBCDIC" in where
    ordered = translate_db2_sql("SELECT A FROM T ORDER BY UPPER(ID) DESC").sql
    assert "ORDER BY UPPER(ID) COLLATE EBCDIC DESC" in ordered
    # an UPDATE's SET is an assignment, not a compare
    update = translate_db2_sql("UPDATE T SET N = 'X' WHERE K = 'Y'").sql
    assert update == "UPDATE T SET N = 'X' WHERE K = 'Y' COLLATE EBCDIC"


def test_insert_values_host_structure_is_written_out() -> None:
    groups = {"DCLCUST": ("CUST-ID", "CUST-NAME")}
    assert expand_host_structures("INSERT INTO CUST VALUES (:DCLCUST)", groups, {}) == (
        "INSERT INTO CUST VALUES (:DCLCUST.CUST-ID, :DCLCUST.CUST-NAME)"
    )
    assert expand_host_structures(
        "INSERT INTO CUST (ID, NAME) VALUES (:DCLCUST)", groups, {}
    ) == ("INSERT INTO CUST (ID, NAME) VALUES (:DCLCUST.CUST-ID, :DCLCUST.CUST-NAME)")


def test_variable_records_read_rdw_lines_or_fixed() -> None:
    assert variable_records(b"\x00\x09\x00\x00HELLO\x00\x06\x00\x00AB", 20) == [
        b"HELLO",
        b"AB",
    ]
    assert variable_records(b"HELLO\nAB\n", 20) == [b"HELLO", b"AB"]
    assert variable_records(b"A" * 20 + b"B" * 20, 20) == [b"A" * 20, b"B" * 20]
    gnu = to_gnucobol_variable(b"HELLO\nAB\n", 20)
    assert gnu == b"\x00\x05\x00\x00HELLO\x00\x02\x00\x00AB"
    assert from_gnucobol_variable(gnu) == b"\x00\x09\x00\x00HELLO\x00\x06\x00\x00AB"


def test_a_variable_golden_file_compares_record_by_record() -> None:
    layout = FileLayout("SEQUENTIAL", 20, variable=True)
    rdw = b"\x00\x09\x00\x00HELLO"
    assert compare_file(rdw, b"HELLO\n", layout) is None
    assert compare_file(rdw, b"HELLX\n", layout) is not None


def test_gdg_generation_numbers() -> None:
    assert gdg_generation("MY.HIST(+1)") == 1
    assert gdg_generation("my.hist(0)") == 0
    assert gdg_generation("MY.HIST(-2)") == -2
    assert gdg_generation("MY.HIST") is None


def test_an_uncounted_write_gets_a_count_placeholder() -> None:
    lines = _uncounted_output_lines({(MockCategory.WRITE, "OUT-REC")}, set())
    assert lines and lines[0].startswith("*> VERIFY WRITE OUT-REC WAS CALLED <")
    counted = {"VERIFY WRITE OUT-REC WAS CALLED 3 TIMES"}
    assert _uncounted_output_lines({(MockCategory.WRITE, "OUT-REC")}, counted) == []


BATCH = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TOT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N      PIC 9(3) VALUE 0.
       01  WS-T      PIC 9(5) VALUE 0.
       01  WS-ERR    PIC X VALUE 'N'.
       01  WS-TAB.
           05 WS-ROW PIC X OCCURS 3 TIMES.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUB1' USING WS-N
           ADD 1 TO WS-N
           COMPUTE WS-T = WS-N * 2
           MOVE 'Y' TO WS-ERR
           MOVE 'A' TO WS-ROW(1)
           MOVE 4 TO RETURN-CODE
           GOBACK.
"""


def test_generated_case_stubs_what_the_program_computes(tmp_path: Path) -> None:
    cut = _generate(tmp_path, "TOT", BATCH, "--seed", "1")
    for name in ("WS-N", "WS-T", "WS-ERR", "RETURN-CODE"):
        assert f"*> STUB EXPECT {name} " in cut
    assert "STUB EXPECT WS-ROW" not in cut


DLI_GNP = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DLG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FN-GN    PIC X(4) VALUE 'GN  '.
       01  FN-GNP   PIC X(4) VALUE 'GNP '.
       01  SEG      PIC X(20).
       01  WS-ERR   PIC X VALUE 'N'.
       LINKAGE SECTION.
       01  DB-PCB.
           05 FILLER    PIC X(10).
           05 DB-STATUS PIC XX.
       PROCEDURE DIVISION USING DB-PCB.
       MAIN-PARA.
           CALL 'CBLTDLI' USING FN-GN DB-PCB SEG
           PERFORM UNTIL DB-STATUS NOT = SPACES
              CALL 'CBLTDLI' USING FN-GNP DB-PCB SEG
              PERFORM UNTIL DB-STATUS NOT = SPACES
                 CALL 'CBLTDLI' USING FN-GNP DB-PCB SEG
              END-PERFORM
              IF DB-STATUS NOT = 'GE'
                 MOVE 'Y' TO WS-ERR
              END-IF
              CALL 'CBLTDLI' USING FN-GN DB-PCB SEG
           END-PERFORM
           GOBACK.
"""


def test_gnp_end_reply_is_ge_after_its_own_first_call(tmp_path: Path) -> None:
    cut = _generate(tmp_path, "DLG", DLI_GNP, "--seed", "1")
    assert '= "GNP"' in cut
    gnp = next(
        line for line in cut.splitlines() if "IF UT-" in line and '"GNP"' in line
    )
    assert "> 2" in gnp
    end = cut[cut.index(gnp) :].splitlines()[1]
    assert 'MOVE "GE"' in end


WRAPPED = DLI_GNP.replace(
    "CALL 'CBLTDLI' USING FN-GN DB-PCB SEG", "CALL 'DBIO' USING DB-PCB FN-GN SEG"
).replace(
    "CALL 'CBLTDLI' USING FN-GNP DB-PCB SEG", "CALL 'DBIO' USING DB-PCB FN-GNP SEG"
)


def test_wrapper_with_its_own_argument_order_is_a_dli_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "lucille.toml").write_text(
        '[wrappers.DBIO]\nwraps = "dli"\nfunction_arg = 2\npcb_arg = 1\n'
        "io_area_arg = 3\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    cut = _generate(tmp_path, "DLG", WRAPPED, "--seed", "1")
    assert 'UT-CAP-DBIO-2 = "GNP"' in cut
    assert "MOVE SPACES TO DB-PCB(11:2)" in cut
    assert 'MOVE "GE" TO DB-PCB(11:2)' in cut


# -- lu mock screens (second 2026-12-09 hunt) ---------------------------------

SIGN_BMS = """\
SIGN     DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
SIGNA    DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,1),LENGTH=9,ATTRB=ASKIP,INITIAL='PASSWORD:'
USERID   DFHMDF POS=(2,1),LENGTH=8,ATTRB=(UNPROT,NORM)
AMT      DFHMDF POS=(3,1),LENGTH=7,ATTRB=(UNPROT,NUM),JUSTIFY=(RIGHT,ZERO)
MSG      DFHMDF POS=(4,1),LENGTH=20,ATTRB=(ASKIP,NORM)
MENUA    DFHMDI SIZE=(24,80)
TITLE    DFHMDF POS=(10,1),LENGTH=5,ATTRB=ASKIP,INITIAL='MENU '
         DFHMSD TYPE=FINAL
"""


def _sign_session() -> object:
    from lucille.mock.runtime.cics_session import CicsSession

    session = CicsSession()
    session.load_bms(SIGN_BMS)
    session.execute_command(
        "SEND MAP", {"MAP": "SIGNA", "MAPSET": "SIGN", "ERASE": "1"}
    )
    return session


def _receive(session: object, inputs: dict[str, str]) -> dict[str, str]:
    from lucille.mock.runtime.cics_session import CicsUserTurn

    session.set_turn_input(CicsUserTurn(inputs=inputs))  # type: ignore[attr-defined]
    _, out = session.execute_command(  # type: ignore[attr-defined]
        "RECEIVE MAP", {"MAP": "SIGNA", "MAPSET": "SIGN"}
    )
    return out


def test_bms_justify_is_parsed_and_applied() -> None:
    from lucille.defs.api import parse_bms

    fields = {f.name: f for f in parse_bms(SIGN_BMS).mapsets[0].maps[0].fields}
    assert fields["AMT"].justify == ("RIGHT", "ZERO")
    assert _receive(_sign_session(), {"AMT": "125"})["AMTI"] == "0000125"


def test_typed_field_keeps_its_modified_tag_after_dataonly() -> None:
    session = _sign_session()
    assert _receive(session, {"USERID": "ALICE"})["USERIDI"] == "ALICE"
    session.execute_command(  # type: ignore[attr-defined]
        "SEND MAP", {"MAP": "SIGNA", "MAPSET": "SIGN", "DATAONLY": "1", "MSGO": "X"}
    )
    assert _receive(session, {})["USERIDI"] == "ALICE"
    # ERASE resets the tags
    session.execute_command(  # type: ignore[attr-defined]
        "SEND MAP", {"MAP": "SIGNA", "MAPSET": "SIGN", "ERASE": "1"}
    )
    assert _receive(session, {}).get("USERIDI", "") == ""


def test_send_map_without_erase_keeps_the_other_maps_text() -> None:
    session = _sign_session()
    session.execute_command("SEND MAP", {"MAP": "MENUA", "MAPSET": "SIGN"})  # type: ignore[attr-defined]
    grid = "\n".join(session.screens[-1].grid)  # type: ignore[attr-defined]
    assert "PASSWORD:" in grid and "MENU" in grid


def test_impossible_typing_is_noted() -> None:
    session = _sign_session()
    _receive(session, {"MSG": "HACK", "USERID": "ABCDEFGHIJKL"})
    warnings = " ".join(session.scenario_warnings)  # type: ignore[attr-defined]
    assert "MSG, a protected field" in warnings
    assert "12 characters into USERID, which holds 8" in warnings


def test_channels_end_with_their_task_and_resp2_is_known() -> None:
    from lucille.mock.runtime.cics_session import CicsSession

    session = CicsSession()
    put = {"CONTAINER": "C1", "CHANNEL": "CH", "FROM": "HELLO"}
    assert session.execute_command("PUT CONTAINER", put)[0] == 0
    session.execute_command("RETURN", {"TRANSID": "ZBST"})
    get = {"CONTAINER": "C1", "CHANNEL": "CH"}
    assert session.execute_command("GET CONTAINER", get)[0] == 122  # CHANNELERR
    assert session.execute_command("GET CONTAINER", {"CONTAINER": "C1"})[0] == 16
    assert session.last_resp2 == 4
    # a channel RETURN passes on survives as the next task's current one
    session.execute_command("PUT CONTAINER", put)
    session.execute_command("RETURN", {"TRANSID": "ZBST", "CHANNEL": "CH"})
    assert session.execute_command("GET CONTAINER", {"CONTAINER": "C1"})[0] == 0


def test_set_operand_gets_storage_of_its_own() -> None:
    from lucille.mock.splicer.cics_wire import real_cics_site_lines

    lines = real_cics_site_lines(
        "EXEC CICS READ FILE('USERS') SET(WS-PTR) RIDFLD(WS-KEY) "
        "LENGTH(WS-LEN) END-EXEC",
        10,
    )
    text = "\n".join(lines)
    assert "ALLOCATE UT-CICS-MAX CHARACTERS RETURNING UT-CICS-PTR" in text
    assert "SET WS-PTR TO UT-CICS-PTR" in text
    assert "HEX-OF(WS-PTR)" not in text and "HEX-OF(WS-LEN)" not in text
    folded = real_cics_site_lines(
        "EXEC CICS READ FILE('USERS') SET(ADDRESS OF LK-REC) RIDFLD(K) END-EXEC", 11
    )
    assert "ADDRESS OF LK-REC" not in "\n".join(folded)
    assert "MOVE UT-CICS-BUF(1:UT-CICS-LEN) TO LK-REC" in "\n".join(folded)


# -- install/CLI hunt 1: app diff when the changed program's steps never ran --


def test_app_diff_says_the_changed_program_never_ran() -> None:
    from lucille.mock.jobstream import app_diff

    report = {
        "jobs": [
            {
                "name": "PAYJOB",
                "steps": [
                    {"name": "CLEAN", "program": "IEFBR14", "status": "ran"},
                    {"name": "RUN", "program": "PAY", "status": "gap"},
                ],
            }
        ]
    }
    assert app_diff._step_statuses(report) == ["ran", "gap"]
    assert app_diff._step_statuses(report, {"PAY"}) == ["gap"]
    said = app_diff._changed_never_ran(["PAY"], ["gap", "gap"], ["a gap"])
    assert said.startswith("no step running the changed program (PAY) ran")


# -- install/CLI hunt 2: a control member's namesake at the same depth -------


def test_a_control_member_skips_empty_namesakes_and_prefers_ctl(
    tmp_path: Path,
) -> None:
    from lucille.mock.jobstream.app import _member_file

    (tmp_path / "ctl").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "ctl" / "REPROCT.ctl").write_text(" REPRO INFILE(A) OUTFILE(B)\n")
    (tmp_path / "scripts" / "REPROCT").write_text("")
    assert _member_file(tmp_path, "MY.CNTL(REPROCT)") == tmp_path / "ctl/REPROCT.ctl"
    (tmp_path / "scripts" / "REPROCT").write_text("x\n")
    assert _member_file(tmp_path, "MY.CNTL(REPROCT)") == tmp_path / "ctl/REPROCT.ctl"
    (tmp_path / "other").mkdir()
    (tmp_path / "ctl" / "REPROCT.ctl").unlink()
    (tmp_path / "other" / "REPROCT.txt").write_text("y\n")
    notes: list[str] = []
    assert _member_file(tmp_path, "MY.CNTL(REPROCT)", notes) is None
    assert "several files could hold the member" in notes[0]
