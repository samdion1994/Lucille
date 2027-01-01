"""The compact ``file_facts`` columns: ``scope`` for the fill's
``change_scope``, and ``core`` / ``heavy`` for the facts store, built from
the derivation itself instead of unpickling the whole facts."""

from __future__ import annotations

import json
import zlib

from lucille.cobol.analysis.file_facts import (
    DerivedFacts,
    LineageFacts,
    ScopeFacts,
    ScopeRow,
    StatementRow,
    UnitFacts,
    core_payload,
    heavy_payload,
    read_scope_payload,
    scope_payload,
)


def _facts() -> DerivedFacts:
    facts = DerivedFacts(display="src/PAYCALC.cbl")
    facts.units.append(UnitFacts(program_id="PAYCALC", file="src/PAYCALC.cbl", depth=0))
    facts.caveats.append(("unresolved-copybook", "COPY NOSUCH was not expanded", None))
    facts.expanded = True
    facts.health = [{"unit": "PAYCALC", "score": 9.0}]
    facts.fingerprints = [("PAYCALC", 0, {"reads": 1})]
    facts.scope = ScopeFacts(
        units=["PAYCALC"],
        declared=frozenset({"PAY-REC", "PAY-AMT"}),
        unresolved=[("COPY NOSUCH", None)],
    )
    facts.scope_rows = [
        (
            "PAYCALC",
            [
                ScopeRow(
                    name="PAY-AMT",
                    names=frozenset({"PAY-AMT"}),
                    ancestors=("PAY-REC",),
                    ancestor_names=(frozenset({"PAY-REC"}),),
                    where="copy/PAYREC.cpy",
                    notes=(),
                    references=(("src/PAYCALC.cbl", (8,)),),
                )
            ],
        )
    ]
    facts.statements = [
        StatementRow(
            program="PAYCALC",
            file="src/PAYCALC.cbl",
            line=8,
            verb="ADD",
            paragraph="MAIN-PARA",
            section=None,
            text="ADD 1 TO PAY-AMT",
            operands={"PAY-AMT": ["read", "write"]},
        )
    ]
    facts.uses = [{"program": "PAYCALC", "by_dd": {}, "opens": {}}]
    facts.lineage.append(
        LineageFacts(
            program="PAYCALC",
            report={"program_id": "PAYCALC"},
            edge_files=[(("PAYCALC", 8, "read", "ADD"), "src/PAYCALC.cbl")],
            start_names=["PAY-REC"],
        )
    )
    facts.lineage_problems = ["PAYCALC: no lineage report"]
    return facts


_STAMPS = {"C:/shop/src/PAYCALC.cbl": (123, 456), "C:/shop/copy": None}


def _json(blob: bytes) -> dict:
    return json.loads(zlib.decompress(blob))


def test_scope_payload_round_trips() -> None:
    facts = _facts()
    payload = read_scope_payload(scope_payload(facts, _STAMPS))
    assert payload is not None
    assert payload.stamps == _STAMPS
    assert payload.display == "src/PAYCALC.cbl"
    assert payload.caveats == facts.caveats
    assert payload.scope == facts.scope
    assert payload.scope_rows == facts.scope_rows
    assert payload.statements == facts.statements
    assert payload.uses == facts.uses


def test_scope_payload_of_an_older_row_reads_as_none() -> None:
    assert read_scope_payload(b"not a pickle at all") is None
    assert read_scope_payload(zlib.compress(b"{}")) is None


def test_core_payload_is_the_facts_json_shape() -> None:
    held = _json(core_payload(_facts(), _STAMPS, "C:/shop/src/PAYCALC.cbl"))
    assert held["path"] == "C:/shop/src/PAYCALC.cbl"
    assert held["display"] == "src/PAYCALC.cbl"
    assert held["failed"] is None
    assert held["stamps"] == {
        "C:/shop/src/PAYCALC.cbl": [123, 456],
        "C:/shop/copy": None,
    }
    assert held["caveats"] == [
        ["unresolved-copybook", "COPY NOSUCH was not expanded", None]
    ]
    assert held["units"][0]["program_id"] == "PAYCALC"
    assert held["graph_part"] is None
    assert held["expanded"] is True
    assert held["health"] == [{"unit": "PAYCALC", "score": 9.0}]
    assert held["fingerprints"] == [["PAYCALC", 0, {"reads": 1}]]
    assert held["scope"] == {
        "is_copybook": False,
        "units": ["PAYCALC"],
        "declared": ["PAY-AMT", "PAY-REC"],
        "unresolved": [["COPY NOSUCH", None]],
    }
    assert held["uses"] == [{"program": "PAYCALC", "by_dd": {}, "opens": {}}]


def test_heavy_payload_is_the_encode_heavy_shape() -> None:
    held = _json(heavy_payload(_facts()))
    assert held["lineage"] == [
        {
            "program": "PAYCALC",
            "report": {"program_id": "PAYCALC"},
            "edge_files": [[["PAYCALC", 8, "read", "ADD"], "src/PAYCALC.cbl"]],
            "start_names": ["PAY-REC"],
        }
    ]
    assert held["lineage_problems"] == ["PAYCALC: no lineage report"]
    assert held["statements"][0]["operands"] == {"PAY-AMT": ["read", "write"]}
    assert held["statements"][0]["text"] == "ADD 1 TO PAY-AMT"
