"""Regressions for the `lu mock` findings of the 2026-12-07 bug hunt.

Driven without a compiler: the CICS session and its wire, the USE REAL SQL
engine and splice lines, and the --record-expectations rewrite."""

import pytest

from lucille.mock.analysis.io_copy import data_layout
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.stub_expectations import scan_stub_expectations
from lucille.mock.report.record_rewrite import build_recording_report, rewrite_cut_text
from lucille.mock.report.results import TestResult as _TestResult
from lucille.mock.report.results import TestSuiteResult as _TestSuiteResult
from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.cics_session import CicsSession, CicsUserTurn
from lucille.mock.runtime.db2_sqlite import Db2SqliteBrokerHandler, Db2SqliteEngine
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore
from lucille.mock.splicer.broker_splice import broker_dispatch_lines
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.unit.test_cics_wire_task import EXAMPLE, Wire

DDL = """\
CREATE TABLE ACCOUNT (
    ACCT_ID CHAR(4) NOT NULL,
    CUST_NAME VARCHAR(20) NOT NULL,
    PRIMARY KEY (ACCT_ID)
);
"""


def _accounts() -> CicsSession:
    store = VsamStore()
    store.define_file(VsamFileSpec("ACCTS", 10, VsamKeySpec("PRIMARY", 0, 6)))
    store.stage_records(
        "ACCTS", [b"AB0001xxxx", b"AB0002yyyy", b"CD0001zzzz", b"CD0005wwww"]
    )
    session = CicsSession()
    session.vsam_store = store
    return session


def _read(session: CicsSession, key: str, **flags: str):
    return session.execute_command("READ", {"FILE": "ACCTS", "RIDFLD": key, **flags})


def test_read_honours_gteq_and_generic_keylength():
    # M1: GTEQ and GENERIC KEYLENGTH were ignored (NOTFND, no problem).
    session = _accounts()
    assert _read(session, "CD0002")[0] == 13
    resp, out = _read(session, "CD0002", GTEQ="1")
    assert resp == 0 and out["INTO"].startswith("CD0005")
    resp, out = _read(session, "CD", GENERIC="1", KEYLENGTH="2")
    assert resp == 0 and out["INTO"].startswith("CD0001")
    assert _read(session, "EF", GENERIC="1", KEYLENGTH="2")[0] == 13
    resp, out = _read(session, "B", GENERIC="1", KEYLENGTH="1", GTEQ="1")
    assert resp == 0 and out["INTO"].startswith("CD0001")


def test_startbr_generic_keylength_compares_the_key_prefix():
    session = _accounts()
    args = {"FILE": "ACCTS", "RIDFLD": "CD", "GENERIC": "1", "KEYLENGTH": "2"}
    assert session.execute_command("STARTBR", {**args, "EQUAL": "1"})[0] == 0
    resp, out = session.execute_command("READNEXT", {"FILE": "ACCTS"})
    assert resp == 0 and out["INTO"].startswith("CD0001")


def test_rewrite_needs_a_read_update_and_keeps_the_key():
    # M2: REWRITE without READ UPDATE answered NORMAL; a REWRITE with a
    # changed key overwrote the other record.
    session = _accounts()
    rewrite = {"FILE": "ACCTS", "FROM": "AB0001NEW!"}
    assert session.execute_command("REWRITE", rewrite)[0] == 16
    assert _read(session, "AB0001", UPDATE="1")[0] == 0
    changed = {"FILE": "ACCTS", "FROM": "AB0002OOPS"}
    assert session.execute_command("REWRITE", changed)[0] == 16
    assert _read(session, "AB0002")[1]["INTO"] == "AB0002yyyy"
    assert session.execute_command("REWRITE", rewrite)[0] == 0
    assert _read(session, "AB0001")[1]["INTO"] == "AB0001NEW!"
    # The hold went with the REWRITE.
    assert session.execute_command("REWRITE", rewrite)[0] == 16


def test_unlock_and_the_end_of_the_task_let_a_held_record_go():
    session = _accounts()
    assert _read(session, "AB0001", UPDATE="1")[0] == 0
    assert session.execute_command("UNLOCK", {"FILE": "ACCTS"})[0] == 0
    assert (
        session.execute_command("REWRITE", {"FILE": "ACCTS", "FROM": "AB0001"})[0] == 16
    )
    assert _read(session, "AB0001", UPDATE="1")[0] == 0
    session.commit()
    assert session.execute_command("DELETE", {"FILE": "ACCTS"})[0] == 16


def test_readprev_after_readnext_returns_the_same_record():
    # M7: READPREV right after READNEXT returned the record before it.
    session = _accounts()
    session.execute_command("STARTBR", {"FILE": "ACCTS", "RIDFLD": "AB0001"})
    browse = {"FILE": "ACCTS"}
    assert session.execute_command("READNEXT", browse)[1]["INTO"].startswith("AB0001")
    assert session.execute_command("READNEXT", browse)[1]["INTO"].startswith("AB0002")
    assert session.execute_command("READPREV", browse)[1]["INTO"].startswith("AB0002")
    assert session.execute_command("READPREV", browse)[1]["INTO"].startswith("AB0001")
    assert session.execute_command("READNEXT", browse)[1]["INTO"].startswith("AB0001")


def _bank() -> Wire:
    session = CicsSession()
    session.load_bms(EXAMPLE / "bms" / "BANKSET.bms")
    store = VsamStore()
    store.define_file(VsamFileSpec("USERS", 36, VsamKeySpec("PRIMARY", 0, 8)))
    store.stage_records("USERS", [b"ALICE   SESAME  Alice Martin        "])
    session.vsam_store = store
    return Wire(session)


def test_read_into_a_short_length_is_lengerr():
    # M6: a record longer than LENGTH was cut with no LENGERR.
    wire = _bank()
    wire.put("RIDFLD", b"ALICE   ")
    resp = wire.command("READ", FILE="USERS", LENGTH="10", INTO="1", HANDLED="1")
    assert resp == 22
    assert wire.get("INTO") == b"ALICE   SE"
    assert wire.number("LENGTH") == 36


def test_enter_with_nothing_typed_is_mapfail():
    # M5: RECEIVE MAP answered NORMAL when the terminal sent no data.
    session = CicsSession()
    session.load_bms(EXAMPLE / "bms" / "BANKSET.bms")
    session.set_turn_input(CicsUserTurn("DFHENTER", {}))
    args = {"MAP": "SIGNMAP", "MAPSET": "BANKSET"}
    assert session.execute_command("RECEIVE MAP", args)[0] == 36
    session.set_turn_input(CicsUserTurn("DFHENTER", {"USERID": "ALICE"}))
    assert session.execute_command("RECEIVE MAP", args)[0] == 0


def test_nothing_after_a_return_changes_the_task():
    # M4: a RETURN TRANSID with no COMMAREA that the splice did not stop was
    # followed by the program's next RETURN COMMAREA, so the next task kept
    # a COMMAREA (EIBCALEN 4, should be 0).
    wire = Wire()
    wire.session.commarea = "ABCD"
    assert wire.command("RETURN", TRANSID="CTST") == 0
    wire.put("COMMAREA", b"ABCD")
    assert wire.command("RETURN", TRANSID="CTST", COMMAREA="1") == 0
    assert wire.session.commarea == ""
    assert "ran after the RETURN at line 7" in wire.journal.problems[0]


def _engine() -> Db2SqliteEngine:
    engine = Db2SqliteEngine()
    engine.load_ddl(DDL)
    engine.seed_rows("ACCOUNT", [{"ACCT_ID": "0001", "CUST_NAME": "BOB"}])
    return engine


def test_insert_select_of_no_rows_is_sqlcode_100():
    # M8: DB2 answers +100 when INSERT ... SELECT inserts nothing.
    engine = _engine()
    result = engine.execute_sql(
        "INSERT INTO ACCOUNT (ACCT_ID, CUST_NAME) "
        "SELECT '9' || ACCT_ID, CUST_NAME FROM ACCOUNT WHERE ACCT_ID = 'ZZZZ'"
    )
    assert result.sqlcode == 100 and result.sqlerrd3 == 0


VARCHAR_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-VNAME.
           49 WS-VNAME-LEN  PIC S9(4) COMP VALUE 0.
           49 WS-VNAME-TEXT PIC X(20) VALUE SPACES.
       01  WS-PAIR.
           05 WS-A          PIC S9(4) COMP.
           05 WS-B          PIC X(20).
       PROCEDURE DIVISION.
           GOBACK.
"""


def test_varchar_host_variables_send_and_receive_their_text():
    # M3: a VARCHAR host variable (49 LEN / TEXT) went over the wire as its
    # bytes: the binary length was sent, and SELECT INTO wrote text over
    # the length.
    layout = data_layout(parse(VARCHAR_CBL, recovery=FAIL_FAST).ast)
    assert layout.varchars == {"WS-VNAME": ("WS-VNAME-LEN", "WS-VNAME-TEXT")}
    lines = "\n".join(
        broker_dispatch_lines(
            "SQL",
            "SELECT CUST_NAME INTO :WS-VNAME FROM ACCOUNT WHERE CUST_NAME = :WS-VNAME",
            in_fields=["WS-VNAME"],
            out_fields=["WS-VNAME"],
            numeric=layout.numeric,
            varchars=layout.varchars,
        )
    )
    assert "WS-VNAME-TEXT OF WS-VNAME(1:FUNCTION MIN(" in lines
    assert "FUNCTION TRIM(WS-VNAME TRAILING)" not in lines
    assert "|__VARCHAR=WS-VNAME" in lines
    assert "TO WS-VNAME-LEN OF WS-VNAME" in lines

    handler = Db2SqliteBrokerHandler(_engine())
    answer = handler.handle(
        BrokerRequest(
            1,
            "SQL",
            "SELECT CUST_NAME INTO :WS-VNAME FROM ACCOUNT WHERE CUST_NAME = :WS-VNAME",
            {"WS-VNAME": "BOB", "__VARCHAR": "WS-VNAME"},
        )
    )
    assert answer.fields["WS-VNAME"] == "BOB"
    assert answer.fields["WS-VNAME#L"] == "3"


CUT = """\
TESTSUITE "S"

TESTCASE "export"
    PERFORM EXPORT-PARA
    *> STUB EXPECT WS-PACKED -- computed in EXPORT-PARA
"""


def test_a_stub_that_can_never_be_recorded_stops_asking():
    # M9: --record-expectations skipped a packed value and left the stub,
    # so every later run asked for --record-expectations again.
    scan = scan_stub_expectations(CUT, parse_cut(CUT))
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="export", recorded=[("WS-PACKED", "�\x0c")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    assert report.skipped and report.skipped[0].final
    rewritten = rewrite_cut_text(CUT, report)
    assert rewritten is not None
    assert "*> NOT RECORDABLE WS-PACKED -- " in rewritten
    assert "STUB EXPECT" not in rewritten
    assert scan_stub_expectations(rewritten, parse_cut(rewritten)).stubs == []


# -- CodeRabbit review on PR 133 ---------------------------------------------


def test_a_keyless_delete_takes_the_held_record_after_a_plain_read():
    session = _accounts()
    assert _read(session, "AB0001", UPDATE="1")[0] == 0
    assert _read(session, "CD0001")[0] == 0  # moves the current record
    assert session.execute_command("DELETE", {"FILE": "ACCTS"})[0] == 0
    assert _read(session, "AB0001")[0] == 13
    assert _read(session, "CD0001")[0] == 0


QUALIFIED_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VQ.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  A.
           05  V.
               49 VL   PIC S9(4) COMP.
               49 VT   PIC X(20).
       01  B.
           05  V       PIC X(20).
       PROCEDURE DIVISION.
           GOBACK.
"""


def test_a_qualified_host_variable_finds_only_its_own_varchar():
    layout = data_layout(parse(QUALIFIED_CBL, recovery=FAIL_FAST).ast)
    assert layout.varchars == {"A.V": ("VL", "VT")}

    def sent(name: str) -> str:
        return "\n".join(
            broker_dispatch_lines(
                "SQL",
                f"INSERT INTO T (C) VALUES (:{name})",
                in_fields=[name],
                out_fields=[],
                numeric=layout.numeric,
                varchars=layout.varchars,
            )
        )

    assert "VT OF V OF A(1:FUNCTION MIN(" in sent("A.V")
    plain = sent("B.V")
    assert "VT OF" not in plain and "FUNCTION TRIM(V OF B TRAILING)" in plain


def test_a_varchar_sent_last_keeps_its_trailing_blanks():
    layout = data_layout(parse(VARCHAR_CBL, recovery=FAIL_FAST).ast)
    lines = broker_dispatch_lines(
        "SQL",
        "INSERT INTO ACCOUNT (CUST_NAME) VALUES (:WS-VNAME)",
        in_fields=["WS-VNAME"],
        out_fields=[],
        numeric=layout.numeric,
        varchars=layout.varchars,
    )
    display = next(
        i for i, line in enumerate(lines) if "DISPLAY FUNCTION TRIM(UT-BROKER" in line
    )
    # a closing "|" after the text, before the request is trimmed
    closing = [line for line in lines[:display] if "DELIMITED BY SIZE" in line][-1]
    assert closing == '               "|" DELIMITED BY SIZE'
    from lucille.mock.runtime.broker import parse_request

    request = parse_request("__LUCILLE_REQ__|1|SQL|K|WS-VNAME=BOB |")
    assert request is not None and request.fields == {"WS-VNAME": "BOB "}


def test_low_values_leave_the_stub_to_record_next_time():
    scan = scan_stub_expectations(CUT, parse_cut(CUT))
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="export", recorded=[("WS-PACKED", "\x00\x00")]
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    assert report.skipped and not report.skipped[0].final
    assert rewrite_cut_text(CUT, report) is None


def test_lengerr_on_a_browse_still_moves_ridfld():
    wire = _bank()
    wire.put("RIDFLD", b"ALICE   ")
    assert wire.command("STARTBR", FILE="USERS", HANDLED="1") == 0
    wire.put("RIDFLD", b"        ")
    resp = wire.command("READNEXT", FILE="USERS", LENGTH="10", INTO="1", HANDLED="1")
    assert resp == 22
    assert wire.get("RIDFLD") == b"ALICE   "


# -- CodeRabbit review round 2 on PR 133 -------------------------------------


@pytest.mark.parametrize(
    ("verb", "args"),
    [("DELETE", {}), ("REWRITE", {"FROM": "AB0001XXXX"})],
)
def test_a_hold_on_a_record_another_file_deleted_takes_no_replacement(
    verb: str, args: dict[str, str]
):
    session = _accounts()
    session.file_to_dsname["OTHER"] = "ACCTS"
    run = session.execute_command
    assert _read(session, "AB0001", UPDATE="1")[0] == 0
    assert run("DELETE", {"FILE": "OTHER", "RIDFLD": "AB0001"})[0] == 0
    replacement = {"FILE": "OTHER", "RIDFLD": "AB0001", "FROM": "AB0001NEW!"}
    assert run("WRITE", replacement)[0] == 0
    assert _read(session, "CD0001")[0] == 0  # moves the current record
    # each command meets the stale hold itself
    assert run(verb, {"FILE": "ACCTS", **args})[0] != 0
    assert _read(session, "AB0001")[1]["INTO"].startswith("AB0001NEW!")


def test_a_failed_plain_read_keeps_the_hold_for_a_keyless_delete():
    session = _accounts()
    assert _read(session, "AB0001", UPDATE="1")[0] == 0
    assert _read(session, "ZZ9999")[0] == 13  # NOTFND clears the current record
    assert session.execute_command("DELETE", {"FILE": "ACCTS"})[0] == 0
    assert _read(session, "AB0001")[0] == 13


def test_a_record_returned_with_dupkey_is_cut_to_length(
    monkeypatch: pytest.MonkeyPatch,
):
    from lucille.mock.runtime.cics_session import RESP_DUPKEY

    wire = _bank()
    record = "ALICE   SESAME  Alice Martin        "
    # a non-unique alternate key: the first record of the key, and DUPKEY
    monkeypatch.setattr(
        wire.session,
        "execute_command",
        lambda verb, args: (RESP_DUPKEY, {"INTO": record}),
    )
    wire.put("RIDFLD", b"ALICE   ")
    resp = wire.command("READ", FILE="USERS", LENGTH="10", INTO="1", HANDLED="1")
    assert resp == RESP_DUPKEY
    assert wire.get("INTO") == b"ALICE   SE"
    assert wire.number("LENGTH") == 36


def test_a_received_varchar_length_is_cut_to_its_text():
    layout = data_layout(parse(VARCHAR_CBL, recovery=FAIL_FAST).ast)
    lines = "\n".join(
        broker_dispatch_lines(
            "SQL",
            "SELECT CUST_NAME INTO :WS-VNAME FROM ACCOUNT",
            in_fields=[],
            out_fields=["WS-VNAME"],
            numeric=layout.numeric,
            varchars=layout.varchars,
        )
    )
    assert "IF WS-VNAME-LEN OF WS-VNAME > FUNCTION LENGTH(" in lines


def test_control_bytes_beside_bytes_lost_give_the_reason_that_is_final():
    scan = scan_stub_expectations(CUT, parse_cut(CUT))
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001",
                case_name="export",
                recorded=[("WS-PACKED", "\x00�")],
            )
        ],
    )
    report = build_recording_report(scan, suite_result)
    # packed data holds control bytes too: the reason and finality agree
    skipped = report.skipped[0]
    assert skipped.final and "bytes that are not text" in skipped.reason


# -- CodeRabbit review round 3 on PR 133 -------------------------------------


def test_the_varchar_length_cap_runs_only_when_a_length_came_back():
    layout = data_layout(parse(VARCHAR_CBL, recovery=FAIL_FAST).ast)
    lines = broker_dispatch_lines(
        "SQL",
        "SELECT CUST_NAME INTO :WS-VNAME FROM ACCOUNT",
        in_fields=[],
        out_fields=["WS-VNAME"],
        numeric=layout.numeric,
        varchars=layout.varchars,
    )
    cap = next(i for i, line in enumerate(lines) if "> FUNCTION LENGTH(" in line)
    # inside the `IF UT-BROKER-CNT > 1` of the length's receive, before its END-IF
    assert lines[cap].startswith("               IF ")
    assert lines[cap + 3] == "           END-IF"


def test_keylength_zero_gteq_finds_the_first_record():
    store = VsamStore()
    store.define_file(VsamFileSpec("KEYS", 4, VsamKeySpec("PRIMARY", 0, 2)))
    store.stage_records("KEYS", [b"\x00\x01xx", b"AAyy"])
    session = CicsSession()
    session.vsam_store = store
    resp, out = session.execute_command(
        "READ",
        {"FILE": "KEYS", "RIDFLD": "", "GENERIC": "1", "GTEQ": "1", "KEYLENGTH": "0"},
    )
    assert resp == 0 and out["INTO"].startswith("\x00\x01")


def test_high_values_alone_in_a_text_field_leave_the_stub():
    scan = scan_stub_expectations(CUT, parse_cut(CUT))
    suite_result = _TestSuiteResult(
        suite_name="S",
        results=[
            _TestResult(
                case_id="001", case_name="export", recorded=[("WS-PACKED", "�" * 4)]
            )
        ],
    )
    text = build_recording_report(scan, suite_result, pictures={"WS-PACKED": "X(4)"})
    assert text.skipped and not text.skipped[0].final
    packed = build_recording_report(scan, suite_result, pictures={"WS-PACKED": "S9(7)"})
    assert packed.skipped[0].final
