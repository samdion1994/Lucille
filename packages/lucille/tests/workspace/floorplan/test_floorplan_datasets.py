"""The map's Datasets view: record layouts of datasets and mock records."""

from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import datasets, layout_workers, serve
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.page import render_page
from lucille.workspace.floorplan.scan_data import ScanData, load_scan

CUSTREC = """       01  CUST-REC.
           05  CUST-ID            PIC 9(6).
           05  CUST-TYPE          PIC X.
               88  CUST-PERSON-T  VALUE 'P'.
               88  CUST-COMPANY-T VALUE 'C'.
           05  CUST-DATA          PIC X(20).
           05  CUST-PERSON REDEFINES CUST-DATA.
               10  CP-NAME        PIC X(15).
               10  CP-AGE         PIC 9(3).
               10  FILLER         PIC X(2).
           05  CUST-BAL           PIC S9(7)V99 COMP-3.
       01  CUST-TRAILER.
           05  CT-COUNT           PIC 9(6).
           05  FILLER             PIC X(26).
"""
CUSTUPD = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTUPD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-IN ASSIGN TO CUSTIN.
           SELECT RPT-OUT ASSIGN TO RPTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-IN
           RECORDING MODE IS F.
       COPY CUSTREC.
       FD  RPT-OUT.
       01  RPT-LINE.
           05  RPT-ID             PIC 9(6).
           05  RPT-TEXT           PIC X(30).
       WORKING-STORAGE SECTION.
       01  WS-EOF                 PIC X.
       PROCEDURE DIVISION.
           OPEN INPUT CUST-IN OUTPUT RPT-OUT.
           READ CUST-IN.
           WRITE RPT-LINE.
           CLOSE CUST-IN RPT-OUT.
           GOBACK.
"""
CUSTJOB = """//CUSTJOB  JOB (ACCT),'CUST',CLASS=A
//STEP010  EXEC PGM=CUSTUPD
//CUSTIN   DD  DSN=PROD.CUST.MASTER,DISP=SHR
//RPTOUT   DD  DSN=PROD.CUST.REPORT,DISP=(NEW,CATLG)
"""


@pytest.fixture
def bank(tmp_path: Path) -> Path:
    """A job running a program that reads a dataset laid out by a copybook
    (two 01s, one REDEFINES) and writes one laid out in the program."""
    root = tmp_path / "bank"
    for folder, name, text in (
        ("cpy", "CUSTREC.cpy", CUSTREC),
        ("cbl", "CUSTUPD.cbl", CUSTUPD),
        ("jcl", "CUSTJOB.jcl", CUSTJOB),
    ):
        (root / folder).mkdir(parents=True, exist_ok=True)
        (root / folder / name).write_text(text)
    return root


@pytest.fixture
def graph(bank: Path, tmp_path: Path) -> dict:
    db = tmp_path / "scan.db"
    scan_repository(bank, db, jobs=1)
    return build_graph(load_scan(db), bank)


def _named(graph: dict, name: str) -> dict:
    return next(d for d in graph["datasets"] if d["name"] == name)


def test_layout_progress_counts_members_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(datasets, "program_records", lambda *args: [])
    messages: list[str] = []
    layouts = datasets._Layouts(
        ScanData(str(tmp_path), "", [], []), tmp_path, messages.append
    )
    for i in range(10):
        layouts.program(f"P{i}.cbl")
    layouts.program("P0.cbl")
    assert messages == ["dataset layouts: processed 10 members"]


def test_a_dataset_gets_the_copybook_and_layout_of_its_fd(graph: dict) -> None:
    master = _named(graph, "PROD.CUST.MASTER")
    # the job's step runs CUSTUPD, whose own read is already listed
    assert master["readers"] == ["cbl/CUSTUPD.cbl"]
    (layout,) = master["layouts"]
    assert (layout["program"], layout["fd"], layout["dd"]) == (
        "cbl/CUSTUPD.cbl",
        "CUST-IN",
        "CUSTIN",
    )
    assert layout["dirs"] == ["cpy"]
    assert layout["source"]["path"] == "cpy/CUSTREC.cpy"
    assert layout["source"]["member"] == "CUSTREC"
    assert "CUST-PERSON REDEFINES CUST-DATA" in layout["source"]["text"]
    rec, trailer = layout["records"]
    assert (rec["name"], rec["length"], rec["redefines"]) == ("CUST-REC", 32, 1)
    assert trailer["name"] == "CUST-TRAILER"
    base, person = rec["views"]
    assert [(f["n"], f["off"], f["len"]) for f in base["fields"]] == [
        ("CUST-ID", 0, 6),
        ("CUST-TYPE", 6, 1),
        ("CUST-DATA", 7, 20),
        ("CUST-BAL", 27, 5),
    ]
    assert base["fields"][3]["use"] == "COMP-3"
    assert person["redefines"] == "CUST-DATA"
    assert [f["n"] for f in person["fields"]][2:5] == ["CP-NAME", "CP-AGE", "FILLER"]
    assert person["fields"][4]["filler"] is True
    # generated through CUST-PERSON, whose CP-AGE is a number over the text
    # CUST-DATA (bug hunt 2026-12-09)
    assert layout["sample"]["csv"].startswith(
        "CUST-ID,CUST-TYPE,CP-NAME,CP-AGE,CUST-BAL\n"
    )
    assert layout["command"] == (
        "lu cobol generate data cbl/CUSTUPD.cbl --record CUST-REC -n 100 "
        "--copybook-path cpy"
    )


def test_a_record_written_in_the_program_shows_its_fd(graph: dict) -> None:
    (layout,) = _named(graph, "PROD.CUST.REPORT")["layouts"]
    assert layout["source"]["path"] == "cbl/CUSTUPD.cbl"
    assert "member" not in layout["source"]
    assert layout["source"]["text"].lstrip().startswith("FD  RPT-OUT")
    assert layout["source"]["line"] == 13
    assert [r["name"] for r in layout["records"]] == ["RPT-LINE"]


def test_datasets_with_no_layout_come_last_and_the_page_carries_the_view(
    bank: Path, graph: dict
) -> None:
    assert all(d["layouts"] for d in graph["datasets"])
    page = render_page(graph)
    assert "/* ui/70-datasets.js */" in page
    assert "PROD.CUST.MASTER" in page


def test_fd_text_helpers() -> None:
    text = (
        "000100 FD  IN-FILE.                                                     X\n"
        "000200*    COPY NOPE.\n"
        "000300     COPY INREC.\n"
        "000400 FD  OUT-FILE.\n"
        "       01  O PIC X.\n"
        "       WORKING-STORAGE SECTION.\n"
    )
    line, block = datasets.fd_block(text, "in-file")
    assert line == 1 and len(block) == 3
    assert datasets.fd_copies(block) == ["INREC"]
    assert datasets.fd_block(text, "OUT-FILE")[1][1].strip() == "01  O PIC X."
    assert datasets.fd_block(text, "NONE") == (0, [])
    # change tags in columns 1-6 are a sequence area too
    tagged = "CHG001 FD  CUST-IN.\nCHG001     COPY CUSTREC.\n"
    line, block = datasets.fd_block(tagged, "CUST-IN")
    assert line == 1 and datasets.fd_copies(block) == ["CUSTREC"]


def test_generate_through_a_view_in_each_format(bank: Path) -> None:
    dirs = [str(bank / "cpy")]
    ask = datasets.MockRequest
    csv = datasets.generate(
        bank, ask("cbl/CUSTUPD.cbl", "CUST-IN", "CUST-REC", rows=4, seed=3), dirs
    )
    assert csv["seed"] == 3 and len(csv["text"].splitlines()) == 5
    view = datasets.generate(
        bank,
        ask("cbl/CUSTUPD.cbl", "cust-in", "cust-rec", rows=2, view="CUST-PERSON"),
        dirs,
    )
    assert view["text"].splitlines()[0] == "CUST-ID,CUST-TYPE,CP-NAME,CP-AGE,CUST-BAL"
    hexed = datasets.generate(
        bank, ask("cbl/CUSTUPD.cbl", "CUST-IN", "CUST-REC", rows=1, format="hex"), dirs
    )
    assert "charset: ebcdic" in hexed["text"]
    raw = datasets.generate(
        bank,
        ask(
            "cbl/CUSTUPD.cbl",
            "CUST-IN",
            "CUST-TRAILER",
            rows=3,
            format="records",
            charset="ascii",
        ),
        dirs,
    )
    assert raw["length"] == 96
    assert base64.b64decode(raw["base64"])[:6].isdigit()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"format": "xml"}, "format is one of"),
        ({"rows": 0}, "rows is 1 to"),
        ({"charset": "utf8"}, "charset is"),
        ({"program": "../outside.cbl"}, "not a member"),
        ({"program": "cbl/NONE.cbl"}, "not a member"),
        ({"record": "NOPE"}, "has no record NOPE"),
        ({"view": "NOPE"}, "no REDEFINES view"),
    ],
)
def test_generate_refuses(bank: Path, change: dict, message: str) -> None:
    fields = {"program": "cbl/CUSTUPD.cbl", "fd": "CUST-IN", "record": "CUST-REC"}
    fields.update(change)
    with pytest.raises(datasets.MockDataError, match=message):
        datasets.generate(bank, datasets.MockRequest(**fields), [str(bank / "cpy")])


def test_the_server_generates_only_for_layouts_on_the_map(bank: Path) -> None:
    assert main(["build", str(bank), "--no-progress"]) == 0
    state = serve.MapServer(bank, bank / ".lucille" / "floorplan", None)
    ok = state.mockdata(
        {
            "program": "cbl/CUSTUPD.cbl",
            "fd": "CUST-IN",
            "record": "CUST-REC",
            "view": "CUST-PERSON",
            "rows": 3,
            "seed": 2,
        }
    )
    assert ok["text"].startswith("CUST-ID,CUST-TYPE,CP-NAME")
    assert "error" in state.mockdata({"program": "cbl/CUSTUPD.cbl", "fd": "OTHER"})
    bad = state.mockdata(
        {
            "program": "cbl/CUSTUPD.cbl",
            "fd": "CUST-IN",
            "record": "CUST-REC",
            "rows": "many",
            "format": "pdf",
        }
    )
    assert bad["error"].startswith("format")
    # an exported copy leaves the source text out unless asked for
    _, page = state.export({})
    assert "CUST-PERSON REDEFINES" not in page
    _, page = state.export({"include": ["datasets"]})
    assert "CUST-PERSON REDEFINES" in page


def test_build_can_skip_datasets(bank: Path, tmp_path: Path) -> None:
    db = tmp_path / "scan.db"
    scan_repository(bank, db, jobs=1)
    assert "datasets" not in build_graph(load_scan(db), bank, datasets=False)


def test_empty_bindings_do_not_fingerprint_layout_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object) -> str:
        raise AssertionError("no layout inputs need fingerprinting")

    monkeypatch.setattr(datasets.layout_cache, "fingerprint", forbidden)
    scan = ScanData(str(tmp_path), "", [], [])
    assert (
        datasets.build_datasets(
            scan,
            tmp_path,
            {},
            lambda name: name,
            [],
            cache_path=tmp_path / "cache.json",
        )
        == []
    )


def test_layouts_are_cached_and_invalidated_by_copybook_changes(
    bank: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "scan.db"
    scan_repository(bank, db, jobs=1)
    scan = load_scan(db)
    cache = tmp_path / "cache" / "layouts.json"
    first = build_graph(scan, bank, layout_cache_path=cache)["datasets"]
    assert cache.is_file()
    original = layout_workers._parse_job
    calls: list[str] = []

    def tracking(job: layout_workers.Job) -> layout_workers.Result:
        calls.append(job[0])
        return original(job)

    monkeypatch.setattr(layout_workers, "_parse_job", tracking)
    assert build_graph(scan, bank, layout_cache_path=cache)["datasets"] == first
    assert not calls
    book = bank / "cpy" / "CUSTREC.cpy"
    book.write_text(CUSTREC.replace("PIC 9(6)", "PIC 9(7)", 1))
    changed = build_graph(scan, bank, layout_cache_path=cache)["datasets"]
    assert calls
    assert changed != first


def test_parallel_parsing_matches_sequential(bank: Path, tmp_path: Path) -> None:
    (bank / "cbl" / "OTHER.cbl").write_text(CUSTUPD.replace("CUSTUPD", "OTHER"))
    db = tmp_path / "scan.db"
    scan_repository(bank, db, jobs=1)
    scan = load_scan(db)
    layouts = datasets._Layouts(scan, bank)
    paths = ["cbl/CUSTUPD.cbl", "cbl/OTHER.cbl"]
    expected = {
        path: datasets.program_records(bank / path, layouts.dirs_of(path), [])
        for path in paths
    }
    layouts.prefetch({(path, "CUST-IN", "CUSTIN") for path in paths})
    for path in paths:
        actual = layouts.records[path]
        assert actual is not None
        assert [r.to_dict() for r in actual[0]] == [r.to_dict() for r in expected[path]]


def test_layouts_include_all_fields_and_datasets(tmp_path: Path) -> None:
    from lucille.cobol import api as cobol_api

    text = "       01 REC.\n" + "".join(
        f"          05 ITEM-{i:03d} PIC X.\n" for i in range(405)
    )
    (record,) = cobol_api.parse_copybook_records(text)
    assert len(datasets.record_json(record)["views"][0]["fields"]) == 405
    scan = ScanData(str(tmp_path), "", [], [])
    layouts = datasets._Layouts(scan, tmp_path)
    all_datasets = {str(i): datasets._Dataset(str(i)) for i in range(505)}
    assert len(datasets._dataset_entries(all_datasets, layouts, {}, None, {})) == 505


def test_distinct_layouts_from_same_copybook_are_not_merged() -> None:
    class Layouts:
        def get(self, program: str, fd: str, dd: str) -> dict:
            return {
                "source": {"path": "cpy/REC.cpy"},
                "records": [{"name": "REC", "views": [{"fields": [program]}]}],
                "notes": [],
            }

    item = datasets._Dataset("DSN", files=[("A", "FD", "DD"), ("B", "FD", "DD")])
    assert len(datasets._unique(item, Layouts())) == 2  # type: ignore[arg-type]


def test_layouts_include_all_records_and_views(tmp_path: Path) -> None:
    source = (
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD CUSTOMER-FILE.\n"
        "       01 REC-0.\n"
        "          05 BASE-FIELD PIC X.\n"
        + "".join(
            f"          05 ALT-{i} REDEFINES BASE-FIELD PIC X.\n" for i in range(13)
        )
        + "".join(
            f"       01 REC-{i}.\n          05 FIELD-{i} PIC X.\n" for i in range(1, 9)
        )
    )
    (tmp_path / "CUSTOMER.cbl").write_text(source)
    layouts = datasets._Layouts(ScanData(str(tmp_path), "", [], []), tmp_path)
    layout = layouts.get("CUSTOMER.cbl", "CUSTOMER-FILE", "CUSTOMER")
    assert layout is not None
    assert len(layout["records"]) == 9
    assert len(layout["records"][0]["views"]) == 14


def test_mockdata_over_http(bank: Path) -> None:
    assert main(["build", str(bank), "--no-progress"]) == 0
    state = serve.MapServer(bank, bank / ".lucille" / "floorplan", None)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        body = json.dumps(
            {"program": "cbl/CUSTUPD.cbl", "fd": "CUST-IN", "record": "CUST-REC"}
        ).encode()
        url = f"http://127.0.0.1:{state.port}/api/mockdata"
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "x-floorplan-token": state.token,
                "content-type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as reply:
            assert json.loads(reply.read())["text"].startswith("CUST-ID,")
        anonymous = urllib.request.Request(url, data=body)
        with pytest.raises(urllib.error.HTTPError, match="403"):
            urllib.request.urlopen(anonymous, timeout=30)
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


def test_one_unreadable_layout_never_stops_the_build(
    bank: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(record: object) -> dict:
        raise ValueError("odd FD")

    monkeypatch.setattr(datasets, "record_json", boom)
    db = tmp_path / "scan.db"
    scan_repository(bank, db, jobs=1)
    warnings: list[str] = []
    graph = build_graph(load_scan(db), bank, warnings=warnings)
    assert not any(d["layouts"] for d in graph["datasets"])
    assert any("could not be read: cbl/CUSTUPD.cbl" in w for w in warnings)


def test_missing_record_layout_is_reported_on_cached_builds(
    bank: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(datasets, "of_fd", lambda records, fd: [])
    db = tmp_path / "scan.db"
    scan_repository(bank, db, jobs=1)
    scan = load_scan(db)
    cache = tmp_path / "layouts.json"
    for _ in range(2):
        warnings: list[str] = []
        graph = build_graph(scan, bank, warnings=warnings, layout_cache_path=cache)
        assert not any(d["layouts"] for d in graph["datasets"])
        assert any(
            "file binding(s) have no record layout: cbl/CUSTUPD.cbl" in w
            for w in warnings
        )


def test_generation_errors_come_back_as_errors(
    bank: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> object:
        raise UnicodeEncodeError("cp037", "x", 0, 1, "no")

    monkeypatch.setattr(
        datasets.cobol_api.CopybookDataGenerator, "generate_from_record", boom
    )
    request = datasets.MockRequest("cbl/CUSTUPD.cbl", "CUST-IN", "CUST-REC")
    with pytest.raises(datasets.MockDataError, match="UnicodeEncodeError"):
        datasets.generate(bank, request, [str(bank / "cpy")])
    assert serve._whole(3) and not serve._whole(True) and not serve._whole("3")
