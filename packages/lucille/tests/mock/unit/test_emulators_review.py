"""CICS session, VSAM store, IDCAMS alternate indexes and scheduler
importers: what the review of phases 2 to 4 found (PR 86, fourth round)."""

from __future__ import annotations

from lucille.mock.jobstream.idcams import Idcams, VsamAlternateIndex, VsamCluster
from lucille.mock.jobstream.schedulers import import_scheduler_order
from lucille.mock.runtime.broker import BrokerRequest
from lucille.mock.runtime.cics_session import (
    HOP_LIMIT_ABEND,
    RESP_ERROR,
    RESP_INVREQ,
    RESP_ITEMERR,
    RESP_NORMAL,
    RESP_PGMIDERR,
    RESP_QIDERR,
    CicsBrokerHandler,
    CicsChainRunner,
    CicsSession,
    CicsUserTurn,
)
from lucille.mock.runtime.vsam_store import VsamFileSpec, VsamKeySpec, VsamStore

# -- VSAM ---------------------------------------------------------------------


def _store(*records: bytes) -> VsamStore:
    store = VsamStore()
    store.define_file(
        VsamFileSpec(
            name="F",
            record_length=2,
            primary_key=VsamKeySpec("PK", 0, 1),
            alternate_keys=(VsamKeySpec("ALT", 1, 1, duplicates=True),),
        )
    )
    store.stage_records("F", list(records))
    return store


def test_loaded_duplicates_come_in_primary_key_order_and_later_ones_after():
    store = _store(b"2X", b"1X")
    assert store.unload_records("F", key_name="ALT") == [b"1X", b"2X"]
    store.open("F", "I-O")
    assert store.read_key("F", b"X", key_name="ALT").record == b"1X"
    # A record written later joins the end of its key's list.
    store.write("F", b"0X")
    assert store.unload_records("F", key_name="ALT") == [b"1X", b"2X", b"0X"]


def test_a_browse_meets_a_record_written_after_it_began():
    store = _store(b"AX", b"CX")
    store.open("F", "I-O")
    assert store.read_next("F").record == b"AX"
    assert store.write("F", b"BX").status in ("00", "02")
    assert store.read_next("F").record == b"BX"
    assert store.read_next("F").record == b"CX"
    assert store.read_next("F").status == "10"


def test_a_browse_skips_a_record_deleted_ahead_of_it():
    store = _store(b"AX", b"BX", b"CX")
    store.open("F", "I-O")
    assert store.read_next("F").record == b"AX"
    assert store.delete("F", b"B").status == "00"
    assert store.read_next("F").record == b"CX"
    # Backwards from C, the deleted B is not met either.
    assert store.read_previous("F").record == b"AX"


# -- CICS ---------------------------------------------------------------------


def _session_with_file() -> CicsSession:
    vsam = VsamStore()
    vsam.define_file(
        VsamFileSpec(name="ACCT", record_length=4, primary_key=VsamKeySpec("PK", 0, 2))
    )
    vsam.stage_records("ACCT", [b"01AA", b"02BB"])
    return CicsSession(vsam_store=vsam)


def test_endbr_ends_the_browse_and_leaves_the_file_open():
    session = _session_with_file()
    # No browse to end: invalid, and the file is not opened by the attempt.
    assert session.execute_command("ENDBR", {"FILE": "ACCT"})[0] == RESP_INVREQ
    assert "ACCT" not in session.vsam_store._open_modes
    assert (
        session.execute_command("STARTBR", {"FILE": "ACCT", "RIDFLD": "01"})[0]
        == RESP_NORMAL
    )
    assert session.execute_command("READNEXT", {"FILE": "ACCT"})[1]["INTO"] == "01AA"
    assert session.execute_command("ENDBR", {"FILE": "ACCT"})[0] == RESP_NORMAL
    assert "ACCT" in session.vsam_store._open_modes
    assert (
        session.execute_command("READ", {"FILE": "ACCT", "RIDFLD": "02"})[1]["INTO"]
        == "02BB"
    )
    assert session.execute_command("ENDBR", {"FILE": "ACCT"})[0] == RESP_INVREQ


def test_queue_items_that_are_no_numbers_are_item_errors():
    session = CicsSession()
    session.execute_command("WRITEQ TS", {"QUEUE": "Q", "FROM": "one"})
    assert (
        session.execute_command("READQ TS", {"QUEUE": "Q", "ITEM": "bad"})[0]
        == RESP_ITEMERR
    )
    assert (
        session.execute_command(
            "WRITEQ TS", {"QUEUE": "Q", "FROM": "x", "REWRITE": "1", "ITEM": "bad"}
        )[0]
        == RESP_ITEMERR
    )
    assert (
        session.execute_command("READQ TS", {"QUEUE": "Q", "ITEM": "1"})[1]["INTO"]
        == "one"
    )


def test_rewrite_of_a_missing_queue_does_not_create_it():
    session = CicsSession()
    resp, _ = session.execute_command(
        "WRITEQ TS", {"QUEUE": "Q", "FROM": "x", "REWRITE": "1", "ITEM": "1"}
    )
    assert resp == RESP_QIDERR
    assert session.execute_command("READQ TS", {"QUEUE": "Q"})[0] == RESP_QIDERR


def test_a_transfer_without_a_program_changes_nothing():
    session = CicsSession()
    session.commarea = "MINE"
    for command in ("XCTL", "LINK"):
        resp, _ = session.execute_command(command, {"COMMAREA": "NEW", "CHANNEL": "C"})
        assert resp == RESP_PGMIDERR
        assert session.commarea == "MINE"
        assert session.current_channel != "C"


def test_formattime_answers_a_bad_abstime_with_an_error():
    session = CicsSession(current_date="20260704")
    assert session.execute_command("FORMATTIME", {"ABSTIME": "bad"})[0] == RESP_ERROR
    assert session.execute_command("FORMATTIME", {"ABSTIME": "9" * 40})[0] == RESP_ERROR
    resp, out = session.execute_command("FORMATTIME", {})
    assert resp == RESP_NORMAL and out["YYYYMMDD"] == "20260704"


def _send(broker, command: str, **params: str):
    return broker.handle(
        BrokerRequest(seq=1, category="CICS", key=command, fields=params)
    )


def _chain(programs, **options) -> tuple[CicsChainRunner, list[str]]:
    session = CicsSession()
    session.load_csd("DEFINE TRANSACTION(T001) GROUP(G) PROGRAM(A)\n")
    ran: list[str] = []

    def executor(program: str, sess: CicsSession, broker) -> None:
        ran.append(program)
        programs[program](broker)

    return CicsChainRunner(session, executor, **options), ran


def test_hop_limit_that_stops_a_transfer_is_not_a_normal_return():
    runner, ran = _chain(
        {
            "A": lambda broker: _send(broker, "XCTL", PROGRAM="B"),
            "B": lambda broker: _send(broker, "RETURN"),
        },
        max_hops_per_turn=1,
    )
    result = runner.run("T001", [CicsUserTurn(aid="DFHENTER", inputs={})])
    assert ran == ["A"]
    assert result.abend_code == HOP_LIMIT_ABEND
    # With room for the hop, the same chain ends normally.
    runner, ran = _chain(
        {
            "A": lambda broker: _send(broker, "XCTL", PROGRAM="B"),
            "B": lambda broker: _send(broker, "RETURN"),
        },
        max_hops_per_turn=2,
    )
    result = runner.run("T001", [CicsUserTurn(aid="DFHENTER", inputs={})])
    assert ran == ["A", "B"] and result.abend_code is None


def test_a_linked_programs_xctl_runs_before_the_caller_resumes():
    order: list[str] = []

    def a(broker) -> None:
        _send(broker, "LINK", PROGRAM="B")
        order.append("A resumed")
        _send(broker, "RETURN", TRANSID="NEXT")

    def b(broker) -> None:
        _send(broker, "XCTL", PROGRAM="C")

    def c(broker) -> None:
        order.append("C ran")
        _send(broker, "RETURN")

    runner, ran = _chain({"A": a, "B": b, "C": c})
    result = runner.run("T001", [CicsUserTurn(aid="DFHENTER", inputs={})])
    assert ran == ["A", "B", "C"]
    assert order == ["C ran", "A resumed"]
    assert result.final_transid == "NEXT"
    assert result.abend_code is None


def test_cics_handler_reports_invreq_status():
    session = _session_with_file()
    response = _send(CicsBrokerHandler(session), "ENDBR", FILE="ACCT")
    assert response.fields["EIBRESP"] == str(RESP_INVREQ)


# -- IDCAMS -------------------------------------------------------------------


class _Catalog:
    def __init__(self) -> None:
        self.vsam: dict[str, VsamCluster] = {}
        self.data: dict[str, list[bytes]] = {}
        self.input_lrecl: int | None = None
        self.changed: list[str] = []

    def exists(self, dataset: str) -> bool:
        return dataset.upper() in self.data

    def names(self) -> list[str]:
        return list(self.data)

    def delete(self, dataset: str) -> None:
        self.data.pop(dataset.upper(), None)

    def read_records(self, dataset: str) -> list[bytes]:
        return list(self.data[dataset.upper()])

    def store(self, dataset: str, records: list[bytes], cluster: VsamCluster) -> None:
        self.data[dataset.upper()] = list(records)
        self.vsam[dataset.upper()] = cluster

    def metadata_changed(self, dataset: str) -> None:
        self.changed.append(dataset.upper())

    def dd_records(self, ddname: str) -> tuple[str, list[bytes]]:
        return ddname, []

    def dd_exists(self, ddname: str) -> bool:
        return False

    def dd_write(self, ddname: str, records: list[bytes], replace: bool) -> str:
        return ddname

    def dd_dataset(self, ddname: str) -> str:
        return ddname


def _defined() -> _Catalog:
    catalog = _Catalog()
    code = Idcams(catalog).run(
        [
            "DEFINE CLUSTER (NAME(BASE) INDEXED KEYS(1 0) RECORDSIZE(3 3))",
            "DEFINE ALTERNATEINDEX (NAME(GOOD) RELATE(BASE) KEYS(1 1) UNIQUEKEY)",
            "DEFINE ALTERNATEINDEX (NAME(BAD) RELATE(BASE) KEYS(1 2) UNIQUEKEY)",
            "DEFINE PATH (NAME(P1) PATHENTRY(BAD))",
            "DEFINE PATH (NAME(P2) PATHENTRY(BAD))",
        ]
    )
    assert code == 0
    catalog.data["BASE"] = [b"1AX", b"2BX"]
    return catalog


def test_two_paths_over_one_index_both_name_it():
    catalog = _defined()
    cluster = catalog.vsam["BASE"]
    for path in ("P1", "P2"):
        found = cluster.find_alternate_index(path)
        assert found is not None and found.name == "BAD"
        assert (
            Idcams(catalog).run([f"BLDINDEX INDATASET(BASE) OUTDATASET({path})"]) == 4
        )
    assert VsamCluster.from_dict(cluster.to_dict()) == cluster
    # A carry file written before paths were a list still loads.
    old = VsamAlternateIndex.from_dict(
        {"name": "X", "key_offset": 0, "key_length": 1, "path_name": "PX"}
    )
    assert old.path_names == ("PX",)


def test_bldindex_checks_every_output():
    catalog = _defined()
    idcams = Idcams(catalog)
    assert idcams.run(["BLDINDEX INDATASET(BASE) OUTDATASET(GOOD BAD)"]) == 4
    assert any("BAD" in note for note in idcams.notes)
    assert Idcams(catalog).run(["BLDINDEX INDATASET(BASE) OUTDATASET(GOOD)"]) == 0


def test_defining_an_index_or_path_marks_the_base_cluster_changed():
    catalog = _defined()
    # Two indexes and two paths, each a change to BASE's definition that
    # the carry to the next job has to write.
    assert catalog.changed == ["BASE"] * 4


def test_step_catalog_marks_the_base_dataset_for_the_carry():
    from types import SimpleNamespace

    from lucille.mock.jobstream.runner import _StepCatalog

    run = SimpleNamespace(_metadata_dirty=set(), base_of=lambda key: key)
    catalog = _StepCatalog.__new__(_StepCatalog)
    catalog.run = run
    catalog.metadata_changed("PROD.CUST")
    assert run._metadata_dirty == {"PROD.CUST"}


# -- schedulers ---------------------------------------------------------------


def test_controlm_condition_names_keep_their_case():
    xml = """<DEFTABLE>
      <JOB JOBNAME="REPORT"><OUTCOND NAME="ready"/><INCOND NAME="LOADED"/></JOB>
      <JOB JOBNAME="LOAD"><INCOND NAME="READY"/><OUTCOND NAME="LOADED"/></JOB>
    </DEFTABLE>"""
    graph = import_scheduler_order(xml)
    assert graph.order == ("LOAD", "REPORT")
    assert not graph.warnings


def test_ca7_job_names_keep_their_national_characters():
    graph = import_scheduler_order(
        "JOB=REPORT PRED=LOAD#\n", fmt="ca7", known_jobs=["REPORT", "LOAD#"]
    )
    assert graph.order == ("LOAD#", "REPORT")


def test_tws_predecessor_on_the_adop_itself():
    deck = (
        "ADSTART ADID(APP1)\n"
        "ADOP WSID(CPU1) OPNO(20) JOBN(REPORT) PREOPNO(10)\n"
        "ADOP WSID(CPU1) OPNO(10) JOBN(LOAD)\n"
    )
    assert import_scheduler_order(deck, fmt="tws").order == ("LOAD", "REPORT")


def test_tws_external_operation_is_looked_up_in_its_application():
    deck = (
        "ADSTART ADID(DOWN)\n"
        "ADOP WSID(CPU1) OPNO(10) JOBN(REPORT)\n"
        "ADDEP PREADID(UP) PREOPNO(20)\n"
        "ADOP WSID(CPU1) OPNO(20) JOBN(LOCAL)\n"
        "ADSTART ADID(UP)\n"
        "ADOP WSID(CPU1) OPNO(20) JOBN(LOAD)\n"
    )
    graph = import_scheduler_order(deck, fmt="tws")
    assert ("LOAD", "REPORT") in graph.edges
    assert ("LOCAL", "REPORT") not in graph.edges
    assert graph.order.index("LOAD") < graph.order.index("REPORT")


def test_tws_statement_over_several_records():
    deck = (
        "ADSTART ADID(APP1)\n"
        "ADOP WSID(CPU1) OPNO(10)\n"
        "     JOBN(LOAD)\n"
        "ADOP WSID(CPU1) OPNO(20)\n"
        "     JOBN(REPORT)\n"
        "ADDEP\n"
        "     PREOPNO(10)\n"
    )
    graph = import_scheduler_order(deck)
    assert graph.jobs == ("LOAD", "REPORT")
    assert graph.order == ("LOAD", "REPORT")
