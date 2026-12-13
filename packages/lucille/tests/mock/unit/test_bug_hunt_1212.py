"""Regression tests for the `lu mock` findings of the 2026-12-12 bug hunt:
USE REAL SQL column limits, CHAR padding, NULL order, seed errors and
integer AVG; EBCDIC key order in the CICS file store and the DL/I store;
the PCB mask after GE; RESETBR; and `lu mock generate` counts."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.defs.api import parse_dbd
from lucille.mock.cli.main import main
from lucille.mock.runtime.cics_session import CicsSession
from lucille.mock.runtime.db2_sqlite import Db2SqliteEngine, SeedError
from lucille.mock.runtime.dli_store import DliDatabase, DliPcb
from lucille.mock.runtime.vsam_store import (
    VsamFileSpec,
    VsamKeySpec,
    VsamStore,
    ebcdic_order,
)

DDL = """
CREATE TABLE CUST (
  ID CHAR(4) NOT NULL,
  NAME CHAR(10),
  QTY SMALLINT,
  CNT INTEGER,
  OPENED DATE,
  NOTE VARCHAR(8),
  PRIMARY KEY (ID)
);
"""


@pytest.fixture
def engine() -> Db2SqliteEngine:
    db = Db2SqliteEngine(current_date="2026-01-15")
    db.load_ddl(DDL)
    db.seed_rows(
        "CUST",
        [
            {"ID": "0001", "NAME": "ALICE", "QTY": 7},
            {"ID": "0002", "NAME": None, "QTY": 7},
            {"ID": "0003", "NAME": "CY", "QTY": 2},
        ],
    )
    return db


def _run(engine: Db2SqliteEngine, sql: str, **host: object):
    return engine.execute_sql(sql, host)


# -- 1: column limits ---------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "host", "sqlcode"),
    [
        ("UPDATE CUST SET NAME = :N WHERE ID = '0001'", {"N": "X" * 15}, -302),
        ("UPDATE CUST SET NAME = 'XXXXXXXXXXXXXXX' WHERE ID = '0001'", {}, -404),
        ("UPDATE CUST SET QTY = :Q WHERE ID = '0001'", {"Q": "99999"}, -302),
        ("UPDATE CUST SET QTY = 99999 WHERE ID = '0001'", {}, -406),
        ("UPDATE CUST SET CNT = 3000000000 WHERE ID = '0001'", {}, -406),
        ("UPDATE CUST SET OPENED = '2026-02-30' WHERE ID = '0001'", {}, -181),
        ("UPDATE CUST SET OPENED = '2026-02-28' WHERE ID = '0001'", {}, 0),
        ("UPDATE CUST SET NAME = :N WHERE ID = '0001'", {"N": "BOB" + " " * 12}, 0),
    ],
)
def test_column_limits_are_enforced(
    engine: Db2SqliteEngine, sql: str, host: dict[str, str], sqlcode: int
) -> None:
    assert _run(engine, sql, **host).sqlcode == sqlcode


# -- 2: CHAR(n) keeps its blanks ------------------------------------------------


def test_a_char_column_is_blank_padded(engine: Db2SqliteEngine) -> None:
    got = _run(engine, "SELECT LENGTH(NAME) INTO :L FROM CUST WHERE ID = '0003'")
    assert got.outputs == {"L": "10"}
    got = _run(engine, "SELECT NAME || '*' INTO :S FROM CUST WHERE ID = '0003'")
    assert got.outputs == {"S": "CY        *"}


def test_like_with_a_fixed_length_pattern_follows_db2(engine: Db2SqliteEngine) -> None:
    # Db2: the pattern's trailing blanks are significant, so 'CY%' and
    # seven blanks matches the CHAR(10) 'CY' (eight blanks), not 'ALICE'.
    sql = "SELECT COUNT(*) INTO :N FROM CUST WHERE NAME LIKE :P"
    assert _run(engine, sql, P="CY%".ljust(10)).outputs == {"N": "1"}
    assert _run(engine, sql, P="AL%".ljust(10)).outputs == {"N": "0"}


# -- 3: NULLs sort last ascending ---------------------------------------------


def test_nulls_sort_last_ascending_and_first_descending(
    engine: Db2SqliteEngine,
) -> None:
    _run(engine, "DECLARE C1 CURSOR FOR SELECT ID FROM CUST ORDER BY NAME")
    _run(engine, "OPEN C1")
    assert _run(engine, "FETCH C1 INTO :X").outputs == {"X": "0001"}
    _run(engine, "DECLARE C2 CURSOR FOR SELECT ID FROM CUST ORDER BY NAME DESC")
    _run(engine, "OPEN C2")
    assert _run(engine, "FETCH C2 INTO :X").outputs == {"X": "0002"}


# -- 5: seed rows the table refuses --------------------------------------------


def test_a_bad_seed_row_names_the_row_and_the_sqlcode(engine: Db2SqliteEngine) -> None:
    with pytest.raises(SeedError, match="-803"):
        engine.seed_rows("CUST", [{"ID": "0001", "NAME": "DUP"}])
    with pytest.raises(SeedError):
        engine.seed_rows("CUST", [{"ID": "0009", "NAME": "X" * 15}])


# -- 6: AVG of an integer column is an integer ---------------------------------


def test_avg_of_a_smallint_drops_the_fraction(engine: Db2SqliteEngine) -> None:
    assert _run(engine, "SELECT AVG(QTY) INTO :A FROM CUST").outputs == {"A": "5"}


# -- 4: EBCDIC key order -------------------------------------------------------


def test_ebcdic_order_puts_letters_before_digits() -> None:
    assert ebcdic_order(b"ALICE") < ebcdic_order(b"1USER")
    packed = b"\x00\x12\x3c"
    assert ebcdic_order(packed) == packed


def _users() -> CicsSession:
    store = VsamStore()
    store.define_file(VsamFileSpec("USERS", 8, VsamKeySpec("PRIMARY", 0, 5)))
    store.stage_records("USERS", [b"1USERxxx", b"ALICEyyy", b"BOB  zzz"])
    session = CicsSession()
    session.vsam_store = store
    return session


def test_a_cics_browse_reads_keys_in_ebcdic_order() -> None:
    session = _users()
    assert (
        session.execute_command("STARTBR", {"FILE": "USERS", "RIDFLD": "     "})[0] == 0
    )
    order = [
        session.execute_command("READNEXT", {"FILE": "USERS"})[1]["INTO"][:5]
        for _ in range(3)
    ]
    assert order == ["ALICE", "BOB  ", "1USER"]


# -- 8: RESETBR -----------------------------------------------------------------


def test_resetbr_starts_the_browse_again_at_a_new_key() -> None:
    session = _users()
    assert (
        session.execute_command("RESETBR", {"FILE": "USERS", "RIDFLD": "BOB"})[0] == 16
    )
    session.execute_command("STARTBR", {"FILE": "USERS", "RIDFLD": "     "})
    session.execute_command("READNEXT", {"FILE": "USERS"})
    resp, _ = session.execute_command(
        "RESETBR", {"FILE": "USERS", "RIDFLD": "BOB  ", "GTEQ": "1"}
    )
    assert resp == 0
    _, out = session.execute_command("READNEXT", {"FILE": "USERS"})
    assert out["INTO"].startswith("BOB")
    assert session.execute_command("ENDBR", {"FILE": "USERS"})[0] == 0


# -- 4 and 9: the DL/I store ---------------------------------------------------

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "ims-screens"


def _database(extra: bytes = b"") -> DliDatabase:
    report = parse_dbd((EXAMPLE / "dbd" / "ACCTDB.dbd").read_text())
    database = DliDatabase.from_dbd(report.databases[0])
    lines = (EXAMPLE / "data" / "acctdb.txt").read_bytes() + extra
    assert database.load_segments(lines.split(b"\n")) == []
    return database


def test_dli_roots_and_qualifications_follow_ebcdic_order() -> None:
    extra = b"ACCOUNT A00001ZED" + b" " * 28 + b"555-0199    000000000\n"
    pcb = DliPcb(_database(extra), "A")
    first = pcb.call("GN", b"", [b"ACCOUNT "])
    assert first.io_area[:6] == b"A00001"
    found = pcb.call("GU", b"", [b"ACCOUNT (ACCTNO  >=200000)"])
    assert found.status == "GE"


def test_the_mask_names_the_lowest_level_satisfied_after_ge() -> None:
    pcb = DliPcb(_database(), "A")
    result = pcb.call(
        "GU", b"", [b"ACCOUNT (ACCTNO  = 100002)", b"TRANS   (TRANSEQ = 0009)"]
    )
    assert result.status == "GE"
    mask = pcb.mask(46)
    assert mask[8:10] == b"01"
    assert mask[20:28] == b"ACCOUNT "
    assert mask[36:42] == b"100002"


def test_the_ge_mask_follows_command_code_l() -> None:
    # CodeRabbit on PR 152: ACCOUNT *L picks the last account, 100003
    pcb = DliPcb(_database(), "A")
    result = pcb.call("GU", b"", [b"ACCOUNT *L ", b"TRANS    "])
    assert result.status == "GE"
    assert pcb.mask(46)[36:42] == b"100003"


# -- 7: lu mock generate -------------------------------------------------------

FALL_THROUGH = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. V5.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CNT             PIC S9(9) COMP.
       PROCEDURE DIVISION.
       P1.
           CALL 'A' USING WS-CNT.
       P2.
           CALL 'B' USING WS-CNT.
       P3.
           CALL 'C' USING WS-CNT.
"""

SQL_RANGE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQ2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-CNT             PIC S9(9) COMP.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       P1.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST END-EXEC.
       P2.
           EXEC SQL DELETE FROM CUST END-EXEC.
"""


def test_generate_counts_every_paragraph_of_a_fall_through_range(
    tmp_path: Path,
) -> None:
    source = tmp_path / "V5.cbl"
    source.write_text(FALL_THROUGH)
    out = tmp_path / "V5.cut"
    assert main(["generate", str(source), "-o", str(out), "--seed", "1"]) == 0
    cut = out.read_text()
    assert "PERFORM P1 THRU P3" in cut
    for verify in (
        'VERIFY CALL "A" WAS CALLED 1 TIMES',
        'VERIFY CALL "B" WAS CALLED 1 TIMES',
        'VERIFY CALL "C" WAS CALLED 1 TIMES',
    ):
        assert verify in cut


def test_generate_counts_sql_delete_statements(tmp_path: Path) -> None:
    source = tmp_path / "SQ2.cbl"
    source.write_text(SQL_RANGE)
    out = tmp_path / "SQ2.cut"
    assert main(["generate", str(source), "-o", str(out), "--seed", "1"]) == 0
    assert 'VERIFY SQL "DELETE" WAS CALLED 1 TIMES' in out.read_text()


def test_generate_empty_input_never_answers_100_to_select_count(
    tmp_path: Path,
) -> None:
    source = tmp_path / "SQ2.cbl"
    source.write_text(SQL_RANGE)
    out = tmp_path / "SQ2.cut"
    assert (
        main(
            [
                "generate",
                str(source),
                "-o",
                str(out),
                "--seed",
                "1",
                "--scenarios",
                "all",
            ]
        )
        == 0
    )
    cut = out.read_text()
    # The aggregate answers one row even on an empty table, so there is
    # no "empty input" case for it and nothing answers +100.
    assert "MOVE 100 TO SQLCODE" not in cut


# -- CodeRabbit review of the fixes --------------------------------------------


def test_a_text_key_and_a_staged_binary_key_stay_two_keys() -> None:
    """'A' and hex C1 sort alike in EBCDIC order; a READ finds its own."""
    store = VsamStore()
    store.define_file(VsamFileSpec("K", 4, VsamKeySpec("PRIMARY", 0, 1)))
    store.stage_records("K", [b"\xc1bin", b"Atxt"])
    store.open("K", "INPUT")
    assert store.read_key("K", b"A").record == b"Atxt"
    assert store.read_key("K", b"\xc1").record == b"\xc1bin"


def test_avg_leaves_a_string_literal_alone(engine: Db2SqliteEngine) -> None:
    result = _run(engine, "SELECT 'AVG(QTY)', AVG(QTY) INTO :T, :A FROM CUST")
    assert result.outputs == {"T": "AVG(QTY)", "A": "5"}


def test_avg_of_a_name_another_table_holds_as_decimal_keeps_the_fraction() -> None:
    db = Db2SqliteEngine()
    db.load_ddl("CREATE TABLE A1 (V SMALLINT);\nCREATE TABLE B1 (V DECIMAL(5,2));\n")
    db.seed_rows("B1", [{"V": "1.00"}, {"V": "2.00"}])
    db.seed_rows("A1", [{"V": 1}, {"V": 2}])
    assert db.execute_sql("SELECT AVG(V) INTO :X FROM B1", {}).outputs["X"] != "1"
    assert db.execute_sql("SELECT AVG(A1.V) INTO :X FROM A1", {}).outputs == {"X": "1"}


def test_a_generic_read_finds_a_key_kept_raw() -> None:
    store = VsamStore()
    store.define_file(VsamFileSpec("G", 4, VsamKeySpec("PRIMARY", 0, 2)))
    store.stage_records("G", [b"A\x00xy", b"B\x00zz"])
    store.open("G", "INPUT")
    assert store.read_key("G", b"A", generic=1).record == b"A\x00xy"
    assert store.read_key("G", b"", generic=0).record == b"A\x00xy"


def test_usa_times_check_their_minutes() -> None:
    from lucille.mock.runtime.db2_functions import _valid

    assert _valid("time", "01:59 PM") == 1
    assert _valid("time", "01:99 PM") == 0


def test_a_seed_row_that_is_no_object_is_refused() -> None:
    db = Db2SqliteEngine()
    db.load_ddl(DDL)
    with pytest.raises(SeedError):
        db.seed_rows("CUST", [1])  # type: ignore[list-item]
    with pytest.raises(SeedError):
        db.seed_rows("CUST", 1)  # type: ignore[arg-type]


def test_new_sqlcodes_have_their_sqlstates() -> None:
    from lucille.mock.runtime.db2_sqlite import SQLSTATE_BY_SQLCODE

    assert SQLSTATE_BY_SQLCODE[-181] == "22007"
    assert SQLSTATE_BY_SQLCODE[-302] == "22001"
    assert SQLSTATE_BY_SQLCODE[-404] == "22001"


def test_a_binary_sequence_key_keeps_its_numeric_order() -> None:
    from lucille.mock.runtime.dli_store import DliSegment, DliSegmentType

    root = DliSegmentType("ROOT", None, 2, 1, (0, 2, True), {"K": (0, 2, "H")})
    db = DliDatabase("DB", [root])
    for key in (b"\x20\xc1", b"\x20\x41"):
        assert db.insert(DliSegment("ROOT", bytearray(key)), None)
    assert [bytes(s.data) for s in db.roots] == [b"\x20\x41", b"\x20\xc1"]


def test_an_exit_paragraph_keeps_the_range_counts_inexact(tmp_path: Path) -> None:
    source = tmp_path / "V6.cbl"
    source.write_text(
        FALL_THROUGH.replace("V5", "V6").replace(
            "       P2.\n",
            "       P2.\n           IF WS-CNT > 0 EXIT PARAGRAPH END-IF.\n",
        )
    )
    out = tmp_path / "V6.cut"
    assert main(["generate", str(source), "-o", str(out), "--seed", "1"]) == 0
    assert 'VERIFY CALL "B" WAS CALLED 1 TIMES' not in out.read_text()


def test_having_or_over_may_answer_no_row(tmp_path: Path) -> None:
    for name, clause in (("SQ3", "HAVING COUNT(*) > 0"), ("SQ4", "")):
        text = SQL_RANGE.replace("SQ2", name).replace(
            "FROM CUST END-EXEC.\n       P2.",
            f"FROM CUST\n               {clause} END-EXEC.\n       P2.",
        )
        if not clause:
            text = text.replace("COUNT(*) INTO", "COUNT(*) OVER () INTO")
        source = tmp_path / f"{name}.cbl"
        source.write_text(text)
        out = tmp_path / f"{name}.cut"
        args = ["generate", str(source), "-o", str(out), "--seed", "1"]
        assert main([*args, "--scenarios", "all"]) == 0
        assert "MOVE 100 TO SQLCODE" in out.read_text(), name


def test_a_sql_count_matches_whole_table_names_only() -> None:
    from lucille.mock.dsl.generator.normalize import _starts_with_name

    assert _starts_with_name("DELETE FROM CUST WHERE X = 1", "DELETE FROM CUST")
    assert not _starts_with_name("DELETE FROM CUSTOMER_X", "DELETE FROM CUST")


def test_a_host_number_too_big_is_sqlstate_22003_and_a_string_22001() -> None:
    from lucille.mock.runtime.broker import BrokerRequest
    from lucille.mock.runtime.db2_sqlite import Db2SqliteBrokerHandler

    db = Db2SqliteEngine()
    db.load_ddl("CREATE TABLE T (V SMALLINT, C CHAR(2));\n")
    handler = Db2SqliteBrokerHandler(db)
    number = handler.handle(
        BrokerRequest(1, "SQL", "INSERT INTO T (V) VALUES (:N)", {"N": "32768"})
    )
    assert number.fields["SQLCODE"] == "-302"
    assert number.fields["SQLSTATE"] == "22003"
    text = handler.handle(
        BrokerRequest(2, "SQL", "INSERT INTO T (C) VALUES (:S)", {"S": "ABC"})
    )
    assert text.fields["SQLCODE"] == "-302"
    assert text.fields["SQLSTATE"] == "22001"


def test_a_dli_character_qualification_keeps_raw_identity() -> None:
    from lucille.mock.runtime.dli_store import _compare

    assert _compare(b"A", b"\xc1", "C") != 0
    assert _compare(b"A", b"A", "C") == 0
    assert _compare(b"A", b"1", "C") < 0  # EBCDIC: letters before digits


def test_an_aix_unload_orders_like_a_browse() -> None:
    store = VsamStore()
    store.define_file(
        VsamFileSpec(
            "U",
            2,
            VsamKeySpec("PRIMARY", 0, 1),
            (VsamKeySpec("ALT", 1, 1, duplicates=True),),
        )
    )
    store.stage_records("U", [b"1\xc1", b"2A"])
    assert store.unload_records("U", key_name="ALT") == [b"2A", b"1\xc1"]


def test_a_generic_read_keeps_the_raw_prefix() -> None:
    store = VsamStore()
    store.define_file(VsamFileSpec("G2", 4, VsamKeySpec("PRIMARY", 0, 2)))
    store.stage_records("G2", [b"A\x00tx", b"\xc1\x00bn"])
    store.open("G2", "INPUT")
    assert store.read_key("G2", b"\xc1", generic=1).record == b"\xc1\x00bn"
    assert store.read_key("G2", b"A", generic=1).record == b"A\x00tx"


def test_staging_orders_a_shared_aix_key_by_ebcdic_primary_key() -> None:
    store = VsamStore()
    store.define_file(
        VsamFileSpec(
            "S2",
            2,
            VsamKeySpec("PRIMARY", 0, 1),
            (VsamKeySpec("ALT", 1, 1, duplicates=True),),
        )
    )
    store.stage_records("S2", [b"1x", b"Ax"])
    store.open("S2", "INPUT")
    assert store.read_key("S2", b"x", key_name="ALT").record == b"Ax"


def test_a_json_seed_of_null_or_an_object_is_refused(tmp_path: Path) -> None:
    db = Db2SqliteEngine()
    db.load_ddl(DDL)
    for payload in ('{"CUST": null}', '{"CUST": {}}'):
        seed = tmp_path / "seed.json"
        seed.write_text(payload)
        with pytest.raises(SeedError):
            db.seed_json(seed)
    seed.write_text('{"CUST": []}')
    assert db.seed_json(seed) == {"CUST": 0}


def test_a_refused_seed_row_names_no_values() -> None:
    db = Db2SqliteEngine()
    db.load_ddl("CREATE TABLE P (ID INTEGER NOT NULL, SSN CHAR(9));\n")
    with pytest.raises(SeedError) as refused:
        db.seed_rows("P", [{"ID": None, "SSN": "123456789"}])
    assert "123456789" not in str(refused.value)


def test_avg_resolves_its_column_through_the_tables_and_aliases_read() -> None:
    db = Db2SqliteEngine()
    db.load_ddl("CREATE TABLE A1 (V SMALLINT);\nCREATE TABLE B1 (V DECIMAL(5,2));\n")
    db.seed_rows("A1", [{"V": 1}, {"V": 2}])
    db.seed_rows("B1", [{"V": "1.00"}, {"V": "2.00"}])
    # the bare V of A1 is A1's SMALLINT, whatever B1 holds
    assert db.execute_sql("SELECT AVG(V) INTO :X FROM A1", {}).outputs == {"X": "1"}
    # A1 here is an alias of B1: a decimal average
    out = db.execute_sql("SELECT AVG(A1.V) INTO :X FROM B1 A1", {}).outputs
    assert out["X"] == "1.5"


def test_dli_siblings_tied_in_ebcdic_order_are_stored_as_compared() -> None:
    """Insertion orders siblings as a qualification compares them
    (CodeRabbit on PR 152). The key field is character (TYPE=C), so the
    record's X'C1' is the ASCII text ``\xc1`` (Á, X'65' in EBCDIC) and
    sorts before ``A`` (X'C1'), as on z/OS (bug hunt 1213: a character key
    is always text)."""
    tail = b" " * 31 + b"555-0199    000000000\n"
    ebcdic = "A9999Z".encode("cp037")
    database = _database(b"ACCOUNT A9999Z" + tail + b"ACCOUNT " + ebcdic + tail)
    keys = [database.key_of(root) for root in database.roots]
    assert keys.index(ebcdic) < keys.index(b"A9999Z")


def test_avg_keeps_apart_tables_of_one_name_in_two_schemas() -> None:
    """S1.T(V SMALLINT) and S2.T(V DECIMAL): loading S2.T does not make
    S1.T's average a decimal one (CodeRabbit on PR 152)."""
    db = Db2SqliteEngine()
    db.load_ddl(
        "CREATE TABLE S1.T (V SMALLINT);\nCREATE TABLE S2.T (V DECIMAL(9,2));\n"
    )
    db.seed_rows("S1.T", [{"V": 1}, {"V": 2}])
    db.seed_rows("S2.T", [{"V": "1.00"}, {"V": "2.00"}])
    assert db.execute_sql("SELECT AVG(V) INTO :X FROM S1.T", {}).outputs == {"X": "1"}
    assert db.execute_sql("SELECT AVG(T.V) INTO :X FROM S1.T", {}).outputs == {"X": "1"}
    assert db.execute_sql("SELECT AVG(V) INTO :X FROM S2.T", {}).outputs["X"] == "1.5"
