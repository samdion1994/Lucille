"""The Ask bar's guardrails: scan facts first, the ``facts`` lookup, answer
checks (ids and facts against the scan), saved answers, the turn cap."""

from __future__ import annotations

import json
import shlex
import shutil
import sqlite3
import sys
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import agents, serve
from lucille.workspace.floorplan.answers import (
    AnswerCache,
    check_note,
    fix_ids,
    normalize,
    review,
)
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.query import GraphQuery, load_graph
from lucille.workspace.floorplan.scan_facts import (
    ScanError,
    ScanFacts,
    add_ids,
    describe,
    map_ids,
    prompt_block,
)

from .conftest import _program

#: A Claude Code stand-in that answers with facts and counts its runs.
FAKE_CLAUDE = """\
import json, sys, pathlib
if "--version" in sys.argv:
    print("9.9.9 (Claude Code)")
    sys.exit(0)
question = sys.stdin.read()
count = pathlib.Path(__file__).with_suffix(".count")
count.write_text(str(int(count.read_text() if count.exists() else 0) + 1))
answer = {
    "title": "T",
    "answer": "[[f:cbl/CUSTUPD.cbl]] writes CUSTF; see [[r:CUS1]] and [[f:GONE]].",
    "items": [{"id": "CUSTUPD", "note": "n"}, {"id": "f:nowhere", "note": "n"}],
    "facts": [
        {"subject": "CUSTUPD", "relation": "writes", "object": "CUSTF"},
        {"subject": "ORDMAIN", "relation": "writes", "object": "CUSTF"},
    ],
}
print(json.dumps({"type": "result", "session_id": "s1", "structured_output": answer}))
"""


@pytest.fixture
def shop(repo: Path) -> Path:
    """The shared checkout plus a CICS program writing a CSD-defined file."""
    (repo / "cbl" / "CUSTUPD.cbl").write_text(
        _program(
            "CUSTUPD",
            "           EXEC CICS WRITE FILE('CUSTF') FROM(WS-X) RIDFLD(WS-X) END-EXEC",
        )
    )
    (repo / "csd" / "SHOP.csd").write_text(
        "DEFINE TRANSACTION(ORD1) GROUP(SHOP) PROGRAM(ORDMAIN)\n"
        "DEFINE FILE(CUSTF) GROUP(SHOP) DSNAME(PROD.CUSTOMER)\n"
        "DEFINE TRANSACTION(CUS1) GROUP(SHOP) PROGRAM(CUSTUPD)\n"
    )
    assert main(["build", str(repo), "--no-progress"]) == 0
    return repo / ".lucille" / "floorplan"


@pytest.fixture
def scan(shop: Path) -> Iterator[ScanFacts]:
    facts = ScanFacts(shop / ".cache" / "scan.db")
    yield facts
    facts.close()


def test_about_a_program(scan: ScanFacts) -> None:
    facts = scan.about("ordmain")
    assert facts["found"] and facts["members"][0]["file"] == "cbl/ORDMAIN.cbl"
    runs = {f["subject"] for f in facts["used_by"]["runs"]}
    assert runs == {"ORD1", "ORDJOB"}
    assert [f["object"] for f in facts["uses"]["calls"]] == ["ORDCALC", "NOWHERE"]
    assert facts["uses"]["copies"][0]["line"] == 6
    assert {e["name"] for e in facts["reached_from"]} >= {"ORD1"}


def test_about_a_file_its_dataset_and_a_gdg(scan: ScanFacts) -> None:
    facts = scan.about("CUSTF")
    assert facts["also"] == ["PROD.CUSTOMER"]
    writes = facts["used_by"]["writes"]
    assert writes == [
        {
            "subject": "CUSTUPD",
            "role": "writes",
            "object": "CUSTF",
            "file": "cbl/CUSTUPD.cbl",
            "line": 7,
            "note": "CICS WRITE",
        }
    ]
    assert facts["used_by"]["defines"][0]["file"] == "csd/SHOP.csd"
    assert "uses" in facts and not facts["uses"]  # the CSD row is listed once
    assert scan.about("PROD.CUSTOMER")["also"] == ["CUSTF"]
    orders = scan.about("PROD.ORDERS")  # written as PROD.ORDERS(+1)
    assert {f["subject"] for f in orders["used_by"]["writes"]} == {"ORDJOB"}
    assert {f["subject"] for f in orders["used_by"]["uses"]} == {"ORDJOB", "RPTJOB"}
    missing = scan.about("ORD")
    assert missing["found"] is False and "ORDMAIN" in missing["close"]


def test_names_in_a_question(scan: ScanFacts) -> None:
    assert scan.names_in("Who writes custf? And what runs ORDMAIN, PROD.ORDERS.") == [
        "ORDMAIN",
        "PROD.ORDERS",
        "CUSTF",
    ]
    assert scan.names_in("what does the program do with the file") == []


def test_checks(scan: ScanFacts) -> None:
    found = scan.check("CUSTUPD", "writes", "PROD.CUSTOMER")
    assert found["verdict"] == "found" and found["row"]["line"] == 7
    assert scan.check("ordjob", "runs", "ordmain")["verdict"] == "found"
    assert scan.check("CUSTUPD", "uses", "CUSTF")["verdict"] == "found"
    linked = scan.check("CUSTUPD", "reads", "CUSTF")
    assert linked["verdict"] == "linked" and linked["row"]["role"] == "writes"
    assert scan.check("ORDMAIN", "writes", "CUSTF")["verdict"] == "not_in_scan"
    assert scan.check("cbl/CUSTUPD.cbl", "writes", "CUSTF")["verdict"] == "found"


def test_prompt_block_and_ids(shop: Path, scan: ScanFacts) -> None:
    ids = map_ids(load_graph(shop))
    assert ids["TRAN CUS1"] == "r:1" and ids["cbl/ORDMAIN.cbl"] == "f:cbl/ORDMAIN.cbl"
    names, text = prompt_block(scan, "Who writes CUSTF?", ids)
    assert names == ["CUSTF"]
    assert "written by: CUSTUPD [[f:cbl/CUSTUPD.cbl]] line 7 (CICS WRITE)" in text
    assert "also called PROD.CUSTOMER" in text
    assert "reached from: cics transaction CUS1 [[r:1]]" in text
    assert prompt_block(scan, "hello", ids) == ([], "")
    ordmain = describe(scan.about("ORDMAIN"), ids)
    assert "run by: ORD1 [[r:0]] line 1 (CSD definition)" in ordmain
    assert "calls: ORDCALC line 8; NOWHERE line 9" in ordmain
    assert (
        describe(scan.about("NOPE"), ids) == "NOPE: not in the scan (close names: none)"
    )
    facts = scan.about("ORDMAIN")
    add_ids(facts, ids)
    assert facts["members"][0]["id"] == "f:cbl/ORDMAIN.cbl"
    assert facts["used_by"]["runs"][0]["id"] in ("f:csd/SHOP.csd", "f:jcl/ORDJOB.jcl")
    assert any(e.get("id") == "r:0" for e in facts["reached_from"])


def test_reached_from_many_is_counted(scan: ScanFacts) -> None:
    facts = {
        "name": "X",
        "found": True,
        "reached_from": [
            {"kind": "batch_job", "name": f"J{i}", "file": "j"} for i in range(9)
        ],
    }
    assert "from 9 entry points (9 jobs)" in describe(facts, {})


def test_no_scan(tmp_path: Path) -> None:
    assert ScanFacts.open(tmp_path / "none.db") is None
    bad = tmp_path / "bad.db"
    bad.write_text("not a database")
    with pytest.raises(ScanError):
        ScanFacts(bad)


def test_fix_ids_and_review(shop: Path, scan: ScanFacts) -> None:
    query = GraphQuery(load_graph(shop))
    answer: dict[str, Any] = {
        "answer": "See [[r:CUS1]], [[CUSTUPD]] and [[f:made/up.cbl]].",
        "items": [
            {"id": "r:CUS1", "note": "a"},
            {"id": "TRAN CUS1", "note": "same card"},
            {"id": "n:nope", "note": "b"},
            "junk",
        ],
        "steps": [{"id": "cbl/ORDMAIN.cbl", "note": "c"}],
    }
    assert fix_ids(answer, query) == ["n:nope", "f:made/up.cbl"]
    assert answer["answer"] == (
        "See [[r:1]], [[f:cbl/CUSTUPD.cbl]] and `f:made/up.cbl`."
    )
    assert [i["id"] for i in answer["items"]] == ["r:1"]
    assert answer["steps"] == [{"id": "f:cbl/ORDMAIN.cbl", "note": "c"}]
    reviewed = review(
        {
            "answer": "x",
            "items": [],
            "facts": [
                {"subject": "CUSTUPD", "relation": "writes", "object": "CUSTF"},
                {"subject": "CUSTUPD", "relation": "reads", "object": "CUSTF"},
                {"subject": "ORDMAIN", "relation": "writes", "object": "CUSTF"},
                {"subject": "A", "relation": "eats", "object": "B"},
                "junk",
            ],
        },
        query,
        scan,
    )
    assert len(reviewed["checked"]) == 3
    assert reviewed["answer"] == (
        "x\n\n**Checked against the scan:** 1 of 3 facts found. The scan links "
        "these another way: CUSTUPD reads CUSTF (scan: writes). Not in the scan: "
        "ORDMAIN writes CUSTF."
    )
    plain = review({"answer": "y", "items": []}, query, None)
    assert plain == {"answer": "y", "items": []}
    assert check_note([]) == ""


def test_answer_cache(tmp_path: Path) -> None:
    assert normalize("  Who writes   CUSTF? ") == "who writes custf"
    cache = AnswerCache(tmp_path)
    key = cache.key({"question": "q", "map": "1"})
    assert key != cache.key({"question": "q", "map": "2"})
    assert cache.get(key) is None
    cache.put(key, "q", {"title": "T"}, "now")
    assert cache.get(key) == {"title": "T"}
    (tmp_path / ".cache" / "answers" / f"{key}.json").write_text("[]")
    assert cache.get(key) is None


def test_query_facts_command(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["query", str(shop), "facts", "CUSTF", "nope"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found[0]["used_by"]["writes"][0]["id"] == "f:cbl/CUSTUPD.cbl"
    assert found[1] == {"name": "NOPE", "found": False, "close": []}
    db = shop / ".cache" / "scan.db"
    assert main(["query", str(shop / "graph.json"), "--db", str(db), "facts", "X"]) == 0
    capsys.readouterr()
    assert main(["query", str(shop), "facts"]) == 1
    assert "needs one or more names" in capsys.readouterr().out
    assert main(["query", str(shop), "--db", str(shop / "x.db"), "facts", "A"]) == 1
    assert "no scan database" in capsys.readouterr().out


def test_query_commands_with_a_db(shop: Path, tmp_path: Path) -> None:
    repo = shop.parent
    db = tmp_path / "other.db"
    command = agents.query_command(repo, shop, db)
    # Quoted for the agent's shell (bash, Git Bash on Windows), which would
    # drop the backslashes of an unquoted Windows path.
    assert f"floorplan query --db {shlex.quote(str(db))} floorplan" in command
    assert agents.describe_tool(
        "Bash", {"command": command + " facts CUSTF"}, repo
    ) == ("Looking up CUSTF in the scan")
    own = agents.make_agent(
        "claude", ["claude"], repo, shop, None, shop / serve.SCAN_DB
    )
    assert own.db is None
    copilot = agents.make_agent("copilot", ["copilot"], repo, shop, None, db)
    copilot.prepare()
    if sys.platform != "win32":
        assert f"--db {db}" in copilot.wrapper().read_text()


# ---- the served map ----


@pytest.fixture
def server(shop: Path, tmp_path: Path) -> Iterator[serve.MapServer]:
    if sys.platform == "win32":
        pytest.skip("the stand-in CLI is a Python script run by path")
    fake = tmp_path / "claude.py"
    fake.write_text(FAKE_CLAUDE)
    state = serve.MapServer(shop.parent, shop, agents.find_claude(str(fake)), "m1")
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield state
    http.stopping.set()
    http.shutdown()
    http.server_close()


def _ask(state: serve.MapServer, body: dict[str, Any]) -> list[tuple[str, Any]]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}/api/ask",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"content-type": "application/json", "x-floorplan-token": state.token},
    )
    with urllib.request.urlopen(req, timeout=20) as res:
        text = res.read().decode()
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        out.append((lines.get("event", ""), json.loads(lines.get("data", "null"))))
    return out


def test_served_answers_are_checked_and_saved(
    server: serve.MapServer, tmp_path: Path
) -> None:
    args = server.ask_args({"question": "Who writes CUSTF?"})
    assert args[args.index("--max-turns") + 1] == str(agents.MAX_TURNS)
    prompt = args[args.index("--append-system-prompt") + 1]
    assert "written by: CUSTUPD [[f:cbl/CUSTUPD.cbl]] line 7" in prompt
    assert "facts <NAME>" in prompt
    schema = json.loads(args[args.index("--json-schema") + 1])
    assert "facts" in schema["properties"]
    events = _ask(server, {"question": "Who writes CUSTF?"})
    assert [e for e, _ in events] == ["start", "answer"]
    answer = events[-1][1]
    assert [i["id"] for i in answer["items"]] == ["f:cbl/CUSTUPD.cbl"]
    assert answer["droppedIds"] == ["f:nowhere", "f:GONE"]
    assert "[[r:1]]" in answer["answer"] and "`f:GONE`" in answer["answer"]
    assert answer["answer"].endswith("Not in the scan: ORDMAIN writes CUSTF.")
    again = _ask(server, {"question": "who writes custf"})
    assert again[1] == ("progress", {"text": "Using the saved answer to this question"})
    kept = {k: v for k, v in answer.items() if k != "session"}
    assert answer["session"] == "s1" and again[-1][1] == {**kept, "saved": True}
    count = tmp_path / "claude.count"
    assert count.read_text() == "1"
    _ask(server, {"question": "who writes custf", "session": "s1"})  # a follow-up
    _ask(server, {"question": "who writes custf", "mode": "flow"})
    assert count.read_text() == "3"
    _ask(server, {"question": "who writes custf", "fresh": True})
    assert count.read_text() == "4"
    server.cache = None
    _ask(server, {"question": "Who writes CUSTF?"})
    assert count.read_text() == "5"


def test_serve_options(shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_serve(state: serve.MapServer, *a: Any) -> None:
        seen["db"], seen["cache"] = state.db, state.cache

    monkeypatch.setattr(serve, "serve", fake_serve)
    db = shop / "elsewhere.db"
    args = ["serve", str(shop.parent), "--db", str(db), "--no-cache", "--no-open"]
    assert main(args) == 0
    assert seen == {"db": db, "cache": None}


def test_saving_skips_plain_answers_and_survives_errors(
    server: serve.MapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert server.cache is not None
    server._save("k1", "q", {"title": "Answer", "answer": "text", "items": []})
    assert server.cache.get("k1") is None

    def broken(*a: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(server.cache, "put", broken)
    server._save("k2", "q", {"title": "T", "items": [{"id": "x"}]})  # no raise


def test_scan_names_are_read_once(server: serve.MapServer) -> None:
    first = server.open_scan()
    second = server.open_scan()
    assert first is not None and second is not None
    assert second.names() is first.names()
    first.close()
    second.close()
    # a --db that is gone answers nothing (the map's own is looked up again)
    server.db, server._db_explicit = server.db.with_name("missing.db"), True
    assert server.open_scan() is None


def test_odd_answers_and_scans(shop: Path, scan: ScanFacts, tmp_path: Path) -> None:
    query = GraphQuery(load_graph(shop))
    odd = review({"answer": "a", "items": [], "facts": {"subject": "A"}}, query, scan)
    assert "checked" not in odd
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.execute("CREATE TABLE connections (id INTEGER)")
    con.commit()
    con.close()
    with pytest.raises(ScanError, match="missing files.id"):
        ScanFacts(old)
    trimmed = tmp_path / "noflows.db"
    shutil.copy(shop / ".cache" / "scan.db", trimmed)
    con = sqlite3.connect(trimmed)
    con.execute("DROP VIEW entry_point_members")
    con.commit()
    con.close()
    facts = ScanFacts(trimmed)
    assert "reached_from" not in facts.about("ORDMAIN")
    facts.close()


def test_utility_names_only_when_typed_as_names(scan: ScanFacts) -> None:
    assert "SORT" in scan.names().system
    assert scan.names_in("how do we sort the orders in ORDJOB") == ["ORDJOB"]
    assert scan.names_in("what does SORT do in ORDJOB") == ["SORT", "ORDJOB"]


def test_facts_takes_every_name(shop: Path, capsys: pytest.CaptureFixture[str]) -> None:
    names = [f"N{i}" for i in range(8)]
    assert main(["query", str(shop), "facts", *names]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 8


def test_progress_for_a_quoted_db(shop: Path) -> None:
    command = "lu floorplan query --db '/a b/scan.db' floorplan facts CUSTF"
    assert agents.describe_tool("Bash", {"command": command}, shop.parent) == (
        "Looking up CUSTF in the scan"
    )


def test_corrupt_db_closes_sqlite_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a sqlite database")
    closed: list[bool] = []
    real_connect = sqlite3.connect

    class _TrackedConnection(sqlite3.Connection):
        def close(self) -> None:
            closed.append(True)
            super().close()

    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda *args, **kwargs: real_connect(
            *args, factory=_TrackedConnection, **kwargs
        ),
    )
    with pytest.raises(ScanError, match="cannot read the scan database"):
        ScanFacts(corrupt)
    assert closed == [True]
