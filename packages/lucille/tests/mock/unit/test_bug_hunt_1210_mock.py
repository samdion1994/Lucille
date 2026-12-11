"""Regression tests for real bugs found during the 2026-12-10 lucille.mock bug hunt."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.api import parse_cobol
from lucille.mock.analysis.cics_resp import (
    expand_dfhresp,
    expand_dfhvalue,
    expand_dfhvalue_source,
)
from lucille.mock.analysis.mock_contracts import (
    _directive_writes_field,
    _item_info,
    check_sql_contracts,
)
from lucille.mock.analysis.mock_surface import analyze as analyze_mock_surface
from lucille.mock.dsl.fixture_bundle import MalformedBundleError, load_fixture_bundle
from lucille.mock.dsl.generator.branch_reach import REACH_CHECK_MARK
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.dsl.pictures import condition_names
from lucille.mock.dsl.screen_script import parse_screens
from lucille.mock.dsl.stub_expectations import scan_stub_expectations
from lucille.mock.model import (
    MockCategory,
    MockDirective,
    MockTestCase,
    MockTestSuite,
)
from lucille.mock.report.record_rewrite import (
    build_recording_report,
    demote_reach_checks,
    rewrite_cut_text,
)
from lucille.mock.report.results import (
    TestResult as _TestResult,
)
from lucille.mock.report.results import (
    TestSuiteResult as _TestSuiteResult,
)
from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.cics_session import (
    RESP_INVREQ,
    RESP_LENGERR,
    RESP_NORMAL,
    CicsBrokerHandler,
    CicsSession,
)
from lucille.mock.runtime.db2_functions import add_duration, decimal, take_range_error
from lucille.mock.runtime.db2_sqlite import (
    SQLCODE_NUMERIC_RANGE,
    SQLCODE_OK,
    Db2SqliteBrokerHandler,
    Db2SqliteEngine,
    _host_value,
    translate_db2_sql,
)
from lucille.mock.runtime.dli_store import (
    OK,
    DliDatabase,
    DliPcb,
    DliSegment,
    DliSegmentType,
    _number,
)
from lucille.mock.splicer.captures import plan_captures
from lucille.mock.splicer.cics_wire import parse_cics_command, real_cics_site_lines
from lucille.mock.splicer.driver import build_driver
from lucille.mock.splicer.headers import terminate_program_id
from lucille.mock.splicer.insertion import mark_recursive
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.real_files import (
    IndexedFile,
    IndexedKey,
    insert_indexed_declarations,
    rewrite_assigns,
)
from lucille.mock.splicer.sqlca import transform_data_division_exec

# ---------------------------------------------------------------------------
# 1. runtime/db2_sqlite.py: VALUES <expr> INTO :hv paren stripping
# ---------------------------------------------------------------------------


def test_db2_values_into_function_call_preserves_closing_paren() -> None:
    translated = translate_db2_sql("VALUES UPPER(:WS-IN) INTO :WS-OUT")
    assert translated.kind == "SELECT_INTO"
    assert translated.sql == "SELECT UPPER(?)"

    engine = Db2SqliteEngine()
    try:
        res = engine.execute_sql(
            "VALUES UPPER(:WS-IN) INTO :WS-OUT", {"WS-IN": "hello"}
        )
        assert res.sqlcode == SQLCODE_OK
        assert res.outputs["WS-OUT"] == "HELLO"
    finally:
        engine.close()


def test_db2_values_into_parenthesized_subexpression_preserves_parens() -> None:
    engine = Db2SqliteEngine()
    try:
        res = engine.execute_sql("VALUES (1 + 2) * 3 INTO :WS-OUT")
        assert res.sqlcode == SQLCODE_OK
        assert res.outputs["WS-OUT"] == "9"

        res2 = engine.execute_sql("VALUES (10, 20) INTO :A, :B")
        assert res2.sqlcode == SQLCODE_OK
        assert res2.outputs["A"] == "10"
        assert res2.outputs["B"] == "20"
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# 2. runtime/db2_sqlite.py: _host_value signed zero & >int64 integers
# ---------------------------------------------------------------------------


def test_db2_host_value_signed_zero_and_oversized_int() -> None:
    assert _host_value("AMT#N", "-.00") == ("AMT", 0)
    assert _host_value("AMT#N", "+.00") == ("AMT", 0)
    assert _host_value("BIG#N", "12345678901234567890") == (
        "BIG",
        12345678901234567890,
    )

    engine = Db2SqliteEngine()
    try:
        handler = Db2SqliteBrokerHandler(engine)
        # In-range 64-bit integer binds exactly without rounding.
        ok = handler.handle(
            BrokerRequest(
                seq=1,
                category="SQL",
                key="SELECT :BIG INTO :OUT FROM SYSIBM.SYSDUMMY1",
                fields={"BIG#N": "9223372036854775807"},
            )
        )
        assert ok.status == str(SQLCODE_OK)
        assert ok.fields["SQLCODE"] == "0"
        assert ok.fields["OUT"] == "9223372036854775807"

        # Oversized integer (>64-bit) returns structured numeric-range error (-406),
        # never silently rounding to an imprecise float.
        err = handler.handle(
            BrokerRequest(
                seq=2,
                category="SQL",
                key="SELECT :BIG INTO :OUT FROM SYSIBM.SYSDUMMY1",
                fields={"BIG#N": "12345678901234567890"},
            )
        )
        assert err.status == str(SQLCODE_NUMERIC_RANGE)
        assert err.fields["SQLCODE"] == "-406"
        assert err.fields["SQLSTATE"] == "22003"
        assert "OUT" not in err.fields

        # DML and cursor OPEN paths also surface structured -406 on oversized ints.
        engine.load_ddl("CREATE TABLE NUMS (ID BIGINT);")
        dml_err = engine.execute_sql(
            "INSERT INTO NUMS (ID) VALUES (:BIG)", {"BIG": 12345678901234567890}
        )
        assert dml_err.sqlcode == SQLCODE_NUMERIC_RANGE
        engine.execute_sql("DECLARE C1 CURSOR FOR SELECT ID FROM NUMS WHERE ID = :BIG")
        open_err = engine.execute_sql("OPEN C1", {"BIG": 12345678901234567890})
        assert open_err.sqlcode == SQLCODE_NUMERIC_RANGE
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# 3. runtime/db2_sqlite.py: seed_csv UTF-8 BOM handling
# ---------------------------------------------------------------------------


def test_db2_seed_csv_strips_utf8_bom(tmp_path: Path) -> None:
    csv_file = tmp_path / "acct.csv"
    csv_file.write_bytes(b"\xef\xbb\xbfID,NAME\n1,ALICE\n")
    engine = Db2SqliteEngine()
    try:
        engine.load_ddl("CREATE TABLE ACCT (ID INT, NAME VARCHAR(20));")
        assert engine.seed_csv("ACCT", csv_file) == 1
        rows = engine.dump_table("ACCT")
        assert rows == [{"ID": 1, "NAME": "ALICE"}]
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# 4. runtime/db2_functions.py: TIME subtraction across midnight & DECIMAL range error
# ---------------------------------------------------------------------------


def test_db2_time_duration_subtraction_wraps_midnight() -> None:
    assert add_duration("00.30.00", -1, "HOUR") == "23.30.00"
    assert add_duration("00.00.00", -1, "SECOND") == "23.59.59"


def test_db2_decimal_huge_or_inf_sets_range_error_406() -> None:
    take_range_error()
    with pytest.raises(ValueError):
        decimal("1e30", 5, 2)
    assert take_range_error() is True

    engine = Db2SqliteEngine()
    try:
        res = engine.execute_sql(
            "SELECT DECIMAL(:V, 5, 2) INTO :OUT FROM SYSIBM.SYSDUMMY1",
            {"V": "1e30"},
        )
        assert res.sqlcode == SQLCODE_NUMERIC_RANGE
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# 5. runtime/dli_store.py: zoned/packed _number & SSA AND-before-OR precedence
# ---------------------------------------------------------------------------


def test_dli_number_zoned_trailing_sign_spaces_and_empty_packed() -> None:
    assert _number(b"123-", "Z") == -123
    assert _number(b"123+", "Z") == 123
    assert _number(b"123 ", "Z") == 123
    assert _number(b"", "P") is None


def test_dli_ssa_and_binds_tighter_than_or() -> None:
    seg_type = DliSegmentType(
        name="CUST",
        parent=None,
        length=12,
        level=1,
        key=(0, 4, True),
        fields={
            "F1": (0, 4, "C"),
            "F2": (4, 4, "C"),
            "F3": (8, 4, "C"),
        },
    )
    db = DliDatabase("CUSTDB", [seg_type])
    db.insert(DliSegment("CUST", bytearray(b"AAAABBBBCCCC")), None)
    pcb = DliPcb(db)
    # F1='AAAA' is True; F2='XXXX' is False; F3='YYYY' is False.
    # Under IMS DL/I precedence (AND tighter than OR): True | (False & False) == True.
    ssa = b"CUST    (F1      = AAAA|F2      = XXXX&F3      = YYYY)"
    res = pcb.call("GU", b"", [ssa])
    assert res.status == OK
    assert res.io_area == b"AAAABBBBCCCC"


# ---------------------------------------------------------------------------
# 6. runtime/cics_session.py: CicsBrokerHandler exposes session.last_resp2
# ---------------------------------------------------------------------------


def test_cics_broker_handler_reports_last_resp2() -> None:
    session = CicsSession()
    handler = CicsBrokerHandler(session)
    # GET CONTAINER with no CHANNEL and no current channel sets INVREQ with RESP2=4.
    resp = handler.handle(
        BrokerRequest(
            seq=1,
            category="CICS",
            key="GET CONTAINER",
            fields={"CONTAINER": "MYCONT"},
        )
    )
    assert resp.status == str(RESP_INVREQ)
    assert resp.fields["EIBRESP2"] == "4"

    # PUT CONTAINER then GET CONTAINER with shorter INTOLEN sets LENGERR with RESP2=11.
    session.execute_command(
        "PUT CONTAINER", {"CHANNEL": "CH1", "CONTAINER": "C1", "FROM": "ABCDEF"}
    )
    resp2 = handler.handle(
        BrokerRequest(
            seq=2,
            category="CICS",
            key="GET CONTAINER",
            fields={"CHANNEL": "CH1", "CONTAINER": "C1", "INTOLEN": "3"},
        )
    )
    assert resp2.status == str(RESP_LENGERR)
    assert resp2.fields["EIBRESP2"] == "11"


def test_cics_broker_handler_clears_resp2_on_normal_link() -> None:
    session = CicsSession()

    def linked_callee(_prog: str) -> None:
        # Callee issues a failing GET CONTAINER (sets last_resp2=4) and returns.
        session.execute_command("GET CONTAINER", {"CONTAINER": "MISSING"})

    session._link_runner = linked_callee
    handler = CicsBrokerHandler(session)
    resp = handler.handle(
        BrokerRequest(
            seq=1,
            category="CICS",
            key="LINK",
            fields={"PROGRAM": "SUBPGM"},
        )
    )
    assert resp.status == str(RESP_NORMAL)
    assert resp.fields["EIBRESP"] == "0"
    assert resp.fields["EIBRESP2"] == "0"


# ---------------------------------------------------------------------------
# 7. splicer/cics_wire.py: quoted spaces, doubled quotes, qualified ADDRESS OF
# ---------------------------------------------------------------------------


def test_cics_wire_preserves_spaces_and_unescapes_quotes_in_literals() -> None:
    verb, operands = parse_cics_command(
        "EXEC CICS SEND TEXT FROM('HELLO   WORLD') QUEUE('IT''S  OK') END-EXEC"
    )
    assert verb == "SEND"
    by_opt = {op.option: op for op in operands}
    assert by_opt["FROM"].literal == "HELLO   WORLD"
    assert by_opt["QUEUE"].literal == "IT'S  OK"


def test_cics_wire_set_address_of_qualified_name() -> None:
    lines = real_cics_site_lines(
        "EXEC CICS READ FILE('CUST') SET(ADDRESS OF WS-REC OF WS-GRP) RIDFLD(WS-K) END-EXEC",
        line=10,
    )
    joined = "\n".join(lines)
    assert "MOVE LENGTH OF WS-REC OF WS-GRP TO UT-CICS-MAX" in joined
    assert "ALLOCATE" not in joined


# ---------------------------------------------------------------------------
# 8. splicer/sqlca.py: inline *> comments after END-EXEC and inside EXEC SQL
# ---------------------------------------------------------------------------


def test_sqlca_allows_inline_comment_after_end_exec() -> None:
    lines = [
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       EXEC SQL INCLUDE SQLCA END-EXEC. *> standard sqlca",
        "       PROCEDURE DIVISION.",
    ]
    out, reasons = transform_data_division_exec(lines)
    assert reasons == []
    assert any("01  SQLCA." in line for line in out)


def test_sqlca_ignores_inline_comment_keywords_inside_exec_block() -> None:
    lines = [
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       EXEC SQL",
        "           DECLARE T1 TABLE (A INT) *> INCLUDE SQLCA",
        "       END-EXEC.",
        "       PROCEDURE DIVISION.",
    ]
    out, reasons = transform_data_division_exec(lines)
    assert reasons == []
    assert not any("01  SQLCA." in line for line in out)


# ---------------------------------------------------------------------------
# 9. splicer/captures.py: shared-layout capture checks target collision
# ---------------------------------------------------------------------------


def test_plan_captures_refuses_existing_target_on_shared_layout() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CAPCOLL.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  DLI-GU          PIC X(4) VALUE 'GU  '.\n"
        "       01  DLI-ISRT        PIC X(4) VALUE 'ISRT'.\n"
        "       01  UT-CAP-CBLTDLI-1 PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           CALL 'CBLTDLI' USING DLI-GU.\n"
        "           CALL 'CBLTDLI' USING DLI-ISRT.\n"
        "           STOP RUN.\n"
    )
    parsed = parse_cobol(source)
    assert parsed.ast is not None
    surface = analyze_mock_surface(parsed.ast)
    suite = MockTestSuite(
        name="CAP",
        test_cases=[
            MockTestCase(
                name="t1",
                perform_target="MAIN-PARA",
                mocks=[
                    MockDirective(
                        category=MockCategory.CALL,
                        key="CBLTDLI",
                        captures=[(1, "UT-CAP-CBLTDLI-1")],
                    )
                ],
            )
        ],
    )
    plans, unresolved = plan_captures(parsed.ast, suite, surface)
    assert plans == []
    assert any("already declared by the program itself" in msg for msg in unresolved)


# ---------------------------------------------------------------------------
# 10. splicer/driver.py: qualified level-88 condition name in record_targets
# ---------------------------------------------------------------------------


def test_driver_records_qualified_condition_name_with_if() -> None:
    suite = MockTestSuite(
        name="QUAL88",
        test_cases=[MockTestCase(name="t1", perform_target="MAIN-PARA")],
    )
    artifact = build_driver(
        suite,
        reset_lines=[],
        registry=TallyRegistry(suite),
        record_targets={1: ["FLAG-ON OF WS-REC"]},
        condition_names={"FLAG-ON"},
    )
    proc = "\n".join(artifact.procedure_lines)
    assert "IF FLAG-ON OF WS-REC" in proc
    assert 'DISPLAY "__LUCILLE__ RECORD 001 FLAG-ON OF WS-REC: " FLAG-ON' not in proc


def test_driver_and_report_distinguish_qualified_88_from_same_named_field() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. QUAL88B.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  REC-A.\n"
        "           05  WS-STAT PIC X VALUE 'N'.\n"
        "               88  FLAG VALUE 'Y'.\n"
        "       01  REC-B.\n"
        "           05  FLAG PIC X(5) VALUE 'TRUE '.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           STOP RUN.\n"
    )
    parsed = parse_cobol(source)
    assert parsed.ast is not None
    conds = condition_names(parsed.ast)
    assert conds == {"REC-A.WS-STAT.FLAG"}

    cut = (
        'TESTSUITE "QUAL88B"\n'
        'TESTCASE "t1"\n'
        "    PERFORM MAIN-PARA\n"
        "    *> STUB EXPECT FLAG OF REC-A\n"
        "    *> STUB EXPECT FLAG OF REC-B\n"
    )
    suite = parse_cut(cut)
    artifact = build_driver(
        suite,
        reset_lines=[],
        registry=TallyRegistry(suite),
        record_targets={1: ["FLAG OF REC-A", "FLAG OF REC-B"]},
        condition_names=conds,
    )
    proc = "\n".join(artifact.procedure_lines)
    assert "IF FLAG OF REC-A" in proc
    assert "IF FLAG OF REC-B" not in proc
    assert 'DISPLAY "__LUCILLE__ RECORD 001 FLAG OF REC-B: " FLAG OF REC-B' in proc

    scan = scan_stub_expectations(cut, suite)
    suite_result = _TestSuiteResult(
        suite_name="QUAL88B",
        results=[
            _TestResult(
                case_id="001",
                case_name="t1",
                recorded=[("FLAG OF REC-A", "TRUE"), ("FLAG OF REC-B", "TRUE ")],
            )
        ],
    )
    report = build_recording_report(scan, suite_result, condition_names=conds)
    rewritten = rewrite_cut_text(cut, report, label=False)
    assert rewritten is not None
    assert "EXPECT FLAG OF REC-A TO BE TRUE" in rewritten
    assert 'EXPECT FLAG OF REC-B TO BE "TRUE"' in rewritten


# ---------------------------------------------------------------------------
# 11. splicer/headers.py: terminate_program_id with spaced period & prefix collision
# ---------------------------------------------------------------------------


def test_terminate_program_id_space_before_period_and_identifier_prefix() -> None:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID . MYPROG",
        "       DATA DIVISION.",
    ]
    fixed = terminate_program_id(lines)
    assert fixed[1].rstrip().endswith("MYPROG.")

    snippet = [
        "       01 PROGRAM-ID-FLAG PIC X",
        "       PROGRAM-ID. REALPROG",
    ]
    fixed2 = terminate_program_id(snippet)
    assert fixed2[0] == snippet[0]
    assert fixed2[1].rstrip().endswith("REALPROG.")


# ---------------------------------------------------------------------------
# 12. splicer/insertion.py: mark_recursive skips fixed-format comments & >2 blanks
# ---------------------------------------------------------------------------


def test_mark_recursive_skips_fixed_comment_and_many_blank_lines() -> None:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "      * PROGRAM-ID. OLDNAME.",
        "       PROGRAM-ID. REALPROG.",
        "       PROCEDURE DIVISION.",
    ]
    out = mark_recursive(lines)
    assert out[1] == "      * PROGRAM-ID. OLDNAME."
    assert "REALPROG IS RECURSIVE." in out[2]

    lines_split = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID.",
        "",
        "      *> comment 1",
        "      *> comment 2",
        "       REALPROG.",
        "       PROCEDURE DIVISION.",
    ]
    out_split = mark_recursive(lines_split)
    assert "REALPROG IS RECURSIVE." in out_split[5]


# ---------------------------------------------------------------------------
# 13. splicer/real_files.py: ASSIGN EXTERNAL/DYNAMIC/DISK & header inline comments
# ---------------------------------------------------------------------------


def test_rewrite_assigns_handles_external_dynamic_and_disk_qualifiers() -> None:
    lines = [
        "       SELECT IN-FILE ASSIGN TO EXTERNAL CUSTFILE.",
        "       SELECT DYN-FILE ASSIGN TO DYNAMIC WS-FNAME.",
        '       SELECT DSK-FILE ASSIGN TO DISK "data.dat".',
    ]
    out, problems = rewrite_assigns(
        lines,
        {"IN-FILE": 1, "DYN-FILE": 2, "DSK-FILE": 3},
        {"IN-FILE", "DYN-FILE", "DSK-FILE"},
    )
    assert problems == []
    assert out[0] == '       SELECT IN-FILE ASSIGN TO "ut-files/IN-FILE".'
    assert out[1] == '       SELECT DYN-FILE ASSIGN TO "ut-files/DYN-FILE".'
    assert out[2] == '       SELECT DSK-FILE ASSIGN TO "ut-files/DSK-FILE".'


def test_rewrite_assigns_preserves_following_select_clause_on_device_only_assign() -> (
    None
):
    lines = [
        "       SELECT OUTFILE ASSIGN TO PRINTER ORGANIZATION IS LINE SEQUENTIAL.",
        "       SELECT RPTFILE ASSIGN TO PRINTER FILE STATUS IS WS-FS.",
        "       SELECT LINFILE ASSIGN TO PRINTER LINE SEQUENTIAL.",
        '       SELECT DSKFILE ASSIGN TO DISK "data.dat" ORGANIZATION IS SEQUENTIAL.',
        "       SELECT SPLITF ASSIGN TO",
        "           PRINTER ORGANIZATION IS LINE SEQUENTIAL.",
        "       SELECT BADFILE ASSIGN TO ORGANIZATION IS SEQUENTIAL.",
    ]
    select_lines = {
        "OUTFILE": 1,
        "RPTFILE": 2,
        "LINFILE": 3,
        "DSKFILE": 4,
        "SPLITF": 5,
        "BADFILE": 7,
    }
    out, problems = rewrite_assigns(
        lines,
        select_lines,
        {"OUTFILE", "RPTFILE", "LINFILE", "DSKFILE", "SPLITF"},
    )
    assert problems == []
    assert (
        out[0]
        == '       SELECT OUTFILE ASSIGN TO "ut-files/OUTFILE" ORGANIZATION IS LINE SEQUENTIAL.'
    )
    assert (
        out[1]
        == '       SELECT RPTFILE ASSIGN TO "ut-files/RPTFILE" FILE STATUS IS WS-FS.'
    )
    assert (
        out[2] == '       SELECT LINFILE ASSIGN TO "ut-files/LINFILE" LINE SEQUENTIAL.'
    )
    assert (
        out[3]
        == '       SELECT DSKFILE ASSIGN TO "ut-files/DSKFILE" ORGANIZATION IS SEQUENTIAL.'
    )
    assert out[5] == '           "ut-files/SPLITF" ORGANIZATION IS LINE SEQUENTIAL.'

    _, bad_problems = rewrite_assigns(lines, select_lines, {"BADFILE"})
    assert len(bad_problems) == 1
    assert "BADFILE" in bad_problems[0]


def test_insert_indexed_declarations_allows_inline_comments_on_headers() -> None:
    lines = [
        "       ENVIRONMENT DIVISION.",
        "       INPUT-OUTPUT SECTION.",
        "       FILE-CONTROL. *> files",
        "       DATA DIVISION.",
        "       FILE SECTION. *> fds",
        "       WORKING-STORAGE SECTION. *> ws",
        "       PROCEDURE DIVISION.",
    ]
    indexed = {
        "CUST": IndexedFile("CUST", 80, (IndexedKey(0, 8),)),
    }
    out, problems = insert_indexed_declarations(lines, indexed)
    assert problems == []
    assert any("SELECT UT-IX1" in line for line in out)


# ---------------------------------------------------------------------------
# 14. analysis/cics_resp.py: ignore inline *> comments during macro expansion
# ---------------------------------------------------------------------------


def test_cics_resp_ignores_inline_comments() -> None:
    lines = ["       IF WS-RESP = 0 *> DFHRESP(NORMAL)"]
    out, expanded = expand_dfhresp(lines)
    assert out == lines
    assert expanded == []

    lines2 = ["       05 WS-ST PIC S9(8) COMP VALUE 18. *> DFHVALUE(OPEN)"]
    out2, expanded2 = expand_dfhvalue(lines2)
    assert out2 == lines2
    assert expanded2 == []

    src = "       05 WS-ST PIC S9(8) COMP VALUE 18. *> DFHVALUE(OPEN)\n"
    assert expand_dfhvalue_source(src) == src


# ---------------------------------------------------------------------------
# 15. analysis/mock_contracts.py: SQL special registers, PIC N/G, hyphen boundary
# ---------------------------------------------------------------------------


def test_mock_contracts_allows_sql_special_registers() -> None:
    ddl = "CREATE TABLE ACCOUNT (ID INT);"
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SQLREG.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-D PIC X(10).\n"
        "       01  WS-T PIC X(26).\n"
        "       PROCEDURE DIVISION.\n"
        "       P1.\n"
        "           EXEC SQL\n"
        "               SELECT CURRENT_DATE, CURRENT_TIMESTAMP\n"
        "                 INTO :WS-D, :WS-T\n"
        "                 FROM SYSIBM.SYSDUMMY1\n"
        "           END-EXEC.\n"
        "           STOP RUN.\n"
    )
    parsed = parse_cobol(source)
    assert parsed.ast is not None
    surface = analyze_mock_surface(parsed.ast)
    suite = MockTestSuite(
        name="S",
        test_cases=[
            MockTestCase(
                name="t1",
                perform_target="P1",
                mocks=[
                    MockDirective(
                        category=MockCategory.SQL,
                        key="SELECT",
                    )
                ],
            )
        ],
    )
    issues = check_sql_contracts(surface, suite, ddl)
    assert issues == []


def test_mock_contracts_national_pic_and_hyphen_word_boundary() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. NATTEST.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-NAT PIC N(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       STOP RUN.\n"
    )
    parsed = parse_cobol(source)
    assert parsed.ast is not None
    info = _item_info(parsed.ast, "WS-NAT")
    assert info.category == "alphanumeric"

    directive = MockDirective(
        category=MockCategory.CALL,
        key="SUB",
        body_lines=["MOVE 1 TO WS-OUT-FLAG"],
    )
    assert _directive_writes_field(directive, "WS-OUT") is False


# ---------------------------------------------------------------------------
# 16. dsl/fixture_bundle.py: MalformedBundleError for bad coverage / v2 shapes
# ---------------------------------------------------------------------------


def test_fixture_bundle_rejects_bad_coverage_and_v2_nonlist_with_typed_error() -> None:
    with pytest.raises(MalformedBundleError):
        load_fixture_bundle({"bundle_version": 1, "seed": 1, "coverage": "bad"})
    with pytest.raises(MalformedBundleError):
        load_fixture_bundle(
            {"bundle_version": 2, "seed": 1, "fixtures": {}, "scenarios": 42}
        )
    with pytest.raises(MalformedBundleError):
        load_fixture_bundle(
            {
                "bundle_version": 2,
                "seed": 1,
                "fixtures": {},
                "scenarios": [{"name": "s1", "fixtures": 42}],
            }
        )


# ---------------------------------------------------------------------------
# 17. dsl/screen_script.py: inline *> comments with apostrophes or no space
# ---------------------------------------------------------------------------


def test_screen_script_handles_inline_comments_with_apostrophe_or_adjacent() -> None:
    script = parse_screens(
        'SCREENS "demo"\n'
        'PROGRAMS O\'Brien "dir/*>kept" *> note\n'
        "START CC00 *>doesn't fail\n"
        'TURN "t1"\n'
        '    TYPE "OK" INTO FLD1*>inline comment\n'
        '    TYPE "A\'B" INTO FLD2 *> another\n'
        "    EXPECT NO ABEND\n"
    )
    assert script.programs == ["O'Brien", "dir/*>kept"]
    assert script.transaction == "CC00"
    assert script.turns[0].inputs == {"FLD1": "OK", "FLD2": "A'B"}


# ---------------------------------------------------------------------------
# 18. report/record_rewrite.py: demote_reach_checks on mixed CRLF/LF lines
# ---------------------------------------------------------------------------


def test_demote_reach_checks_handles_mixed_line_endings() -> None:
    cut = (
        'TESTSUITE "T"\r\n'
        'TESTCASE "c1"\n'
        "    PERFORM P1\n"
        f'    VERIFY BRANCH "P1@10/THEN" WAS TAKEN ONCE {REACH_CHECK_MARK}\n'
    )
    rewritten = demote_reach_checks(cut, {4})
    assert rewritten is not None
    assert "NOTE: this case never reached the arm" in rewritten
    # Line 1 preserves its CRLF while lines 2-4 preserve their LF endings.
    assert rewritten.startswith('TESTSUITE "T"\r\nTESTCASE "c1"\n    PERFORM P1\n')
    assert rewritten.endswith(")\n")
    assert rewritten.count("\r\n") == 1

    # Demoting a CRLF line in a mixed file keeps that line's CRLF and others' LF.
    cut2 = (
        'TESTSUITE "T"\n'
        'TESTCASE "c1"\n'
        "    PERFORM P1\n"
        f'    VERIFY BRANCH "P1@10/THEN" WAS TAKEN ONCE {REACH_CHECK_MARK}\r\n'
        '    VERIFY BRANCH "P1@10/ELSE" WAS TAKEN ONCE\n'
    )
    rewritten2 = demote_reach_checks(cut2, {4})
    assert rewritten2 is not None
    assert rewritten2.startswith('TESTSUITE "T"\nTESTCASE "c1"\n    PERFORM P1\n')
    assert rewritten2.count("\r\n") == 1
    assert rewritten2.endswith('    VERIFY BRANCH "P1@10/ELSE" WAS TAKEN ONCE\n')
