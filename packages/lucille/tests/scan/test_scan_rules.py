"""Business rules and complexity the scan stores (``lucille.scan.rules``,
the ``business_rules`` and ``program_metrics`` tables)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from lucille.scan.api import scan_repository
from lucille.scan.rules import (
    _condition_values,
    _literal_message,
    _where,
    complexity_summary,
    plain_rules,
)


def _rule(i: str, kind: str, actions: list[Any], **more: Any) -> dict[str, Any]:
    return {
        "rule_id": i,
        "kind": kind,
        "branches": [{"actions": actions}],
        "location": {"line": 10},
        **more,
    }


def _act(text: str, rule_id: str | None = None) -> dict[str, Any]:
    return {"text": text, "rule_id": rule_id}


def test_a_validation_reads_as_the_message_it_shows() -> None:
    report = {
        "rules": [
            _rule(
                "r1",
                "validation",
                [_act("MOVE 'Account number not provided.' TO M")],
                procedure="EDIT-ACCT",
                condition="ACCT = SPACES",
            ),
            _rule(
                "r2", "validation", [_act("PERFORM X", rule_id="r3")], condition="A > 1"
            ),
            _rule("r3", "decision", [_act("SET ERR-ZIP TO TRUE")]),
            _rule(
                "r4",
                "validation",
                [_act("STRING WS-FIELD ' must be supplied' DELIMITED BY SIZE INTO M")],
            ),
            _rule(
                "r5",
                "validation",
                [_act("STRING WS-FIELD ': not a valid date' DELIMITED BY SIZE INTO M")],
            ),
            _rule(
                "r6",
                "validation",
                [_act("MOVE 'Y' TO FLAG")],
                condition="B = 2",
                origin={"file": "/x/cpy/EDITS.cpy", "line": 7},
            ),
            _rule("r7", "validation", [_act("MOVE 'OVERLIMIT TRANSACTION' TO M")]),
            _rule(
                "r8", "validation", [_act("MOVE 'Account number not provided' TO M")]
            ),
            _rule(
                "r9",
                "validation",
                [_act("MOVE 'Dead code here' TO M")],
                in_dead_code=True,
            ),
            _rule(
                "c1",
                "calculation",
                [],
                formula="TOTAL = A + B",
                origin={"file": "/x/cbl/PGM.cbl", "line": 40},
            ),
        ],
        "condition_names": [
            {"name": "ERR-ZIP", "values": ["'Zip code is not valid'"]},
            {"name": "ERR-TWO", "values": ["'A'", "'B'"]},
        ],
        "summary": {"validation_count": 9, "calculation_count": 1, "decision_count": 4},
    }
    out = plain_rules(report, "cbl/PGM.cbl")
    texts = [r[0] for r in out["rules"]]
    assert texts == [
        "Account number not provided",
        "Zip code is not valid",  # through the nested rule's condition name
        "This field must be supplied",
        "Not a valid date",
        "Checks B = 2",
        "Overlimit transaction",  # shouted messages in sentence case
        "Calculates TOTAL = A + B",
    ]  # the same sentence once, dead code left out
    first = out["rules"][0]
    assert first == [
        "Account number not provided",
        "validation",
        10,
        "message",
        "EDIT-ACCT",
        "",
    ]
    assert out["rules"][4][3:] == ["code", "", "EDITS"]  # in a copybook
    assert out["rules"][6][1:4] == ["calculation", 40, "code"]
    # counted as listed: the repeated sentence once, dead code left out
    assert out["counts"] == {"validation": 6, "calculation": 1, "decision": 1}


def test_messages_read_like_a_person_wrote_them() -> None:
    names = {"ERR-A": "", "ERR-B": "BAD INPUT DATA"}
    assert _literal_message("MOVE 'CAN''T FIND THE ACCOUNT' TO M", {}) == (
        "Can't find the account"
    )
    assert _literal_message('MOVE "Say ""yes"" or no" TO M', {}) == 'Say "yes" or no'
    assert _literal_message("SET ERR-A, ERR-B TO TRUE", names) == "Bad input data"
    assert (
        _literal_message("STRING WS-ID ' IS NOT VALID' DELIMITED BY SIZE INTO M", {})
        == "This field is not valid"
    )
    assert _literal_message("MOVE 'Y' TO FLAG", {}) == ""
    report = {"condition_names": [{"name": "X", "values": ["'DON''T DO IT'"]}]}
    assert _condition_values(report) == {"X": "DON'T DO IT"}


def test_a_copybook_is_named_only_when_the_rule_is_in_one() -> None:
    def at(file: str) -> dict[str, Any]:
        return {"origin": {"file": file, "line": 3}}

    assert _where(at("/repo/PAY.cbl"), "PAY.cbl") == (3, "")
    assert _where(at("/repo/copy/CPYPAY.cbl"), "PAY.cbl") == (3, "CPYPAY")
    assert _where(at("C:\\repo\\cbl\\PAY.cbl"), "cbl/PAY.cbl") == (3, "")


def test_complexity_names_the_worst_paragraph() -> None:
    report = {
        "procedures": [
            {"name": "A", "cyclomatic_complexity": 3},
            {"name": "B", "cyclomatic_complexity": 9},
        ],
        "summary": {"max_complexity": 9, "total_complexity": 12, "procedure_count": 2},
    }
    assert complexity_summary(report) == {
        "max": 9,
        "total": 12,
        "procedures": 2,
        "worst": "B",
    }
    assert complexity_summary({})["worst"] == ""


PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EDITS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-ACCT PIC X(11).
       01  WS-ERR-MSG PIC X(40).
       01  WS-AMT  PIC 9(5).
       01  WS-TOT  PIC 9(5).
       PROCEDURE DIVISION.
       EDIT-ACCOUNT.
           IF WS-ACCT = SPACES
              MOVE 'Account number not provided' TO WS-ERR-MSG
           END-IF
           COMPUTE WS-TOT = WS-AMT * 2
           GOBACK.
"""


def _scan(tmp_path: Path, incremental: bool = False) -> sqlite3.Connection:
    repo = tmp_path / "repo"
    (repo / "cbl").mkdir(parents=True, exist_ok=True)
    (repo / "cbl" / "EDITS.cbl").write_text(PROGRAM)
    db = tmp_path / "scan.db"
    scan_repository(repo, db, jobs=1, incremental=incremental)
    return sqlite3.connect(db)


def test_a_scan_stores_rules_and_complexity(tmp_path: Path) -> None:
    con = _scan(tmp_path)
    rows = con.execute(
        "SELECT r.text, r.kind, r.source, r.line, r.paragraph, r.copybook"
        " FROM business_rules r JOIN files f ON f.id = r.file_id"
        " WHERE f.path = 'cbl/EDITS.cbl' ORDER BY r.seq"
    ).fetchall()
    assert rows[0] == (
        "Account number not provided",
        "validation",
        "message",
        11,
        "EDIT-ACCOUNT",
        "",
    )  # the line in the file on disk
    assert ("Calculates WS-TOT = WS-AMT * 2", "calculation", "code") in [
        r[:3] for r in rows
    ]
    metrics = con.execute(
        "SELECT validations, calculations, decisions, max_complexity, paragraphs,"
        " worst_paragraph FROM program_metrics"
    ).fetchone()
    assert metrics[:2] == (1, 1) and metrics[3] >= 2
    assert metrics[5] == "EDIT-ACCOUNT"


def test_an_incremental_scan_keeps_the_rules_of_unchanged_programs(
    tmp_path: Path,
) -> None:
    # Closed before the next scan: Windows cannot replace a database file
    # that a connection still holds open.
    with closing(_scan(tmp_path)) as con:
        first = con.execute("SELECT count(*) FROM business_rules").fetchone()
    with closing(_scan(tmp_path, incremental=True)) as con:
        detail = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC"
        ).fetchone()
        assert '"reused": 1' in detail[0]
        assert con.execute("SELECT count(*) FROM business_rules").fetchone() == first


def test_a_program_that_does_not_parse_stores_no_rules(tmp_path: Path) -> None:
    from lucille.scan.rules import program_rules

    class NoAst:
        ast = None

    assert program_rules(NoAst(), "x.cbl") == {}


def test_a_wording_failure_costs_only_the_rules(monkeypatch: Any) -> None:
    from lucille.cobol import api as cobol_api
    from lucille.scan import rules

    def boom(report: dict[str, Any], path: str) -> dict[str, Any]:
        raise KeyError("rule_id")

    monkeypatch.setattr(rules, "plain_rules", boom)
    parsed = cobol_api.parse_cobol(PROGRAM, filename="EDITS.cbl")
    assert rules.program_rules(parsed, "EDITS.cbl") == {}
