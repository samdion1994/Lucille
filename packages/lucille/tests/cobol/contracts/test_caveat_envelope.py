"""Contract tests for the uniform structured caveat envelope (Track 4b).

Pins:
* ``lucille.core.caveats.CAVEAT_KINDS`` aligns with
  ``lucille.workspace.agent.envelope.CAVEAT_KINDS`` and includes every
  report-level caveat kind.
* Real caveats from ``input_caveats``, ``call_caveats``, ``flow_caveats``,
  ``parse_caveats``, ``error_caveats``, and every ``CONFORMING`` COBOL analyzer
  classify into specific (non-generic) kinds.
* ``CaveatEnvelope.to_dict()`` is deterministic and JSON-serializable.
* ``with_caveat_envelope(data)`` adds ``caveat_envelope`` while leaving
  ``data["caveats"]: list[str]`` completely untouched.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path

import pytest

from lucille.cobol.analysis import caveats as cobol_caveats
from lucille.cobol.analysis.caveats import (
    CAVEAT_ENVELOPE_KEY,
    CAVEAT_KINDS,
    CaveatEnvelope,
    StructuredCaveat,
    build_caveat_envelope,
    call_caveats,
    classify_caveat,
    error_caveats,
    flow_caveats,
    input_caveats,
    parse_caveats,
    with_caveat_envelope,
)
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.core import caveats as core_caveats
from lucille.workspace.agent import CAVEAT_KINDS as MCP_CAVEAT_KINDS
from tests.cobol._builders import FAIL_FAST, parse

pytestmark = pytest.mark.contract


def _load_sibling(filename: str):
    path = Path(__file__).with_name(filename)
    spec = importlib.util.spec_from_file_location(f"_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_PROTOCOL = _load_sibling("test_analyzer_protocol.py")
_REPORT_CAVEATS = _load_sibling("test_report_caveats.py")

CONFORMING: dict[str, str] = _PROTOCOL.CONFORMING
CLEAN_SOURCE: str = _PROTOCOL.SOURCE
GAPS_SOURCE: str = _REPORT_CAVEATS.GAPS_SOURCE

REQUIRED_REPORT_KINDS = frozenset(
    {
        "unresolved-copybook",
        "partial-parse",
        "dropped-statement",
        "unresolved-dynamic-call",
        "undefined-procedure",
        "missing-definition",
        "unresolved-reference",
        "incomplete-analysis",
        "analyzer-failed",
        "io-error",
        "heuristic",
    }
)


@pytest.fixture(scope="module")
def clean_ast():
    result = parse(CLEAN_SOURCE, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


@pytest.fixture(scope="module")
def gaps_ast():
    result = parse(GAPS_SOURCE, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


def test_caveat_kinds_align_with_mcp_and_required_vocabulary():
    kinds = set(CAVEAT_KINDS)
    assert REQUIRED_REPORT_KINDS <= kinds
    assert set(MCP_CAVEAT_KINDS) <= kinds
    assert CAVEAT_KINDS == core_caveats.CAVEAT_KINDS


def test_cobol_caveats_reexports_core_primitives():
    assert cobol_caveats.StructuredCaveat is core_caveats.StructuredCaveat
    assert cobol_caveats.CaveatEnvelope is core_caveats.CaveatEnvelope
    assert cobol_caveats.classify_caveat is core_caveats.classify_caveat
    assert cobol_caveats.build_caveat_envelope is core_caveats.build_caveat_envelope
    assert cobol_caveats.CAVEAT_ENVELOPE_KEY == "caveat_envelope"


def test_structured_caveat_validates_kind_and_serialization():
    sc = StructuredCaveat("unresolved-copybook", "COPY MISSING not expanded")
    assert sc.to_dict() == {
        "kind": "unresolved-copybook",
        "detail": "COPY MISSING not expanded",
    }
    with_effect = StructuredCaveat(
        "partial-parse", "2 errors recovered", effect="some statements absent"
    )
    assert with_effect.to_dict() == {
        "kind": "partial-parse",
        "detail": "2 errors recovered",
        "effect": "some statements absent",
    }
    with pytest.raises(ValueError, match="unknown caveat kind"):
        StructuredCaveat("not-a-real-kind", "detail")


def test_classify_shared_helper_caveats(gaps_ast):
    (copy_msg,) = input_caveats(gaps_ast)
    assert classify_caveat(copy_msg).kind == "unresolved-copybook"

    (call_msg,) = call_caveats(gaps_ast)
    assert classify_caveat(call_msg).kind == "unresolved-dynamic-call"

    (flow_msg,) = flow_caveats(ProgramFlowAnalyzer().analyze(gaps_ast))
    assert classify_caveat(flow_msg).kind == "undefined-procedure"

    p_caveats = parse_caveats(
        2,
        [
            "Unparsed tokens starting at 'FROBNICATE' at line 13 skipped",
            "EXEC SQL INCLUDE SQLCA was not expanded",
        ],
    )
    assert [classify_caveat(c).kind for c in p_caveats] == [
        "partial-parse",
        "dropped-statement",
        "unresolved-copybook",
    ]

    (err_msg,) = error_caveats([{"path": "BAD.cbl", "error": "permission denied"}])
    assert classify_caveat(err_msg).kind == "io-error"


@pytest.mark.parametrize(
    "sentence,expected_kind",
    [
        (
            "[unresolved-copybook] COPY FOO missing -- declarations absent",
            "unresolved-copybook",
        ),
        (
            "rule kinds and the technical/business split are heuristics; each rule's 'classification' says which signal decided it",
            "heuristic",
        ),
        (
            "EVALUATE TRUE and SEARCH WHEN conditions are raw text in the AST; the data names read from them were extracted best-effort",
            "heuristic",
        ),
        (
            "no PROCEDURE DIVISION USING clause and no ENTRY statement: this program declares no calling interface",
            "missing-definition",
        ),
        (
            "2 table(s) the program uses are not in the DDL given (see ddl.not_in_ddl): ORDERS",
            "missing-definition",
        ),
        (
            "1 host variable(s) not compared (see unchecked): HV-1",
            "missing-definition",
        ),
        (
            "2 MOVE operand(s) not checked: the name has no known category",
            "unresolved-reference",
        ),
        (
            "1 DL/I call(s) whose function code is not known statically (line 15)",
            "unresolved-reference",
        ),
        (
            "1 column name(s) declared by more than one table were compared against the first: ID",
            "duplicate-declaration",
        ),
        (
            "Qualified operand 'A OF B' (line 10) matched 2 classified items; exposure skipped rather than guessing",
            "ambiguous-name",
        ),
        (
            "analyzer failed while building xref",
            "analyzer-failed",
        ),
        (
            "source map could not place line 42",
            "unmapped-location",
        ),
        (
            "file holds several program units; one program unit selected",
            "program-unit-selected",
        ),
        (
            "some custom analyzer note with no specific pattern",
            "incomplete-analysis",
        ),
    ],
)
def test_classify_caveat_specific_patterns(sentence, expected_kind):
    structured = classify_caveat(sentence)
    assert structured.kind == expected_kind
    assert structured.detail


def test_classify_tagged_caveat_preserves_effect():
    sc = classify_caveat("[partial-parse] 1 error recovered -- body truncated")
    assert sc == StructuredCaveat(
        kind="partial-parse",
        detail="1 error recovered",
        effect="body truncated",
    )


def test_build_caveat_envelope_dedup_and_coercion():
    env = build_caveat_envelope(
        [
            "",
            "   ",
            "1 COPY statement not expanded (line 6): missing",
            "1 COPY statement not expanded (line 6): missing",
            {"kind": "partial-parse", "detail": "2 errors", "effect": "partial AST"},
            {"kind": "unknown-kind", "detail": "file not found"},
            StructuredCaveat("io-error", "BAD.cbl: not analyzed (EACCES)"),
        ]
    )
    assert isinstance(env, CaveatEnvelope)
    assert env.complete is False
    assert env.count == 4
    assert [item.kind for item in env.items] == [
        "unresolved-copybook",
        "partial-parse",
        "io-error",
        "io-error",
    ]
    serialized = env.to_dict()
    assert serialized == build_caveat_envelope(env.items).to_dict()
    json.dumps(serialized)


def test_build_caveat_envelope_empty_is_complete():
    env = build_caveat_envelope(None)
    assert env == CaveatEnvelope(complete=True, count=0, items=())
    assert env.to_dict() == {"complete": True, "count": 0, "items": []}


def test_with_caveat_envelope_preserves_list_of_strings():
    original_caveats = [
        "1 COPY statement not expanded (line 6): missing",
        "1 dynamic CALL(s) whose target program is not resolved here: WS-P (line 13)",
    ]
    data = {"program_id": "GAPS", "caveats": list(original_caveats)}
    returned = with_caveat_envelope(data)
    assert returned is data
    # Original list[str] is strictly untouched.
    assert data["caveats"] == original_caveats
    assert all(isinstance(c, str) for c in data["caveats"])
    assert CAVEAT_ENVELOPE_KEY in data
    envelope = data[CAVEAT_ENVELOPE_KEY]
    assert envelope["complete"] is False
    assert envelope["count"] == 2
    assert [item["kind"] for item in envelope["items"]] == [
        "unresolved-copybook",
        "unresolved-dynamic-call",
    ]


def test_with_caveat_envelope_handles_missing_caveats_key():
    data: dict[str, object] = {"program_id": "CLEAN"}
    with_caveat_envelope(data)
    assert "caveats" not in data
    assert data[CAVEAT_ENVELOPE_KEY] == {"complete": True, "count": 0, "items": []}


def _run_analyzer(module: str, name: str, ast) -> dict:
    cls = getattr(importlib.import_module(f"lucille.cobol.analysis.{module}"), name)
    return cls().analyze(ast).to_dict()


@pytest.mark.parametrize("module,name", sorted(CONFORMING.items()))
def test_every_conforming_analyzer_caveats_classify_cleanly(
    module, name, clean_ast, gaps_ast
):
    clean_report = _run_analyzer(module, name, clean_ast)
    clean_env = build_caveat_envelope(clean_report["caveats"])
    assert clean_env.count == len(clean_report["caveats"])
    assert clean_env.complete == (len(clean_report["caveats"]) == 0)
    for item in clean_env.items:
        assert item.kind != "incomplete-analysis", (name, item)

    gaps_report = _run_analyzer(module, name, gaps_ast)
    gaps_env = build_caveat_envelope(gaps_report["caveats"])
    assert gaps_env.complete is False
    assert gaps_env.count >= 1
    assert any(item.kind == "unresolved-copybook" for item in gaps_env.items)
    for item in gaps_env.items:
        assert item.kind != "incomplete-analysis", (name, item)

    # Deterministic JSON serialization.
    first = json.dumps(gaps_env.to_dict(), sort_keys=True)
    second = json.dumps(
        build_caveat_envelope(gaps_report["caveats"]).to_dict(), sort_keys=True
    )
    assert first == second


def _run_cobol_cli(argv: list[str], capsys) -> tuple[int, str, str]:
    from unittest.mock import patch

    from lucille.cobol.cli.parse import main

    code = 0
    with patch("sys.argv", ["lu cobol", "--no-config", *argv]):
        try:
            main()
        except SystemExit as exit_:
            code = exit_.code if isinstance(exit_.code, int) else 0
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.mark.parametrize(
    "argv",
    [
        ["complexity", "{src}"],
        ["chunks", "{src}"],
        ["lineage", "{src}"],
        ["lint", "{src}", "--format", "json"],
    ],
    ids=["complexity", "chunks", "lineage", "lint"],
)
def test_cli_caveat_envelope_is_opt_in_and_preserves_caveats(
    argv: list[str], tmp_path: Path, capsys
):
    src = tmp_path / "GAPS.cbl"
    src.write_text(GAPS_SOURCE, encoding="utf-8")
    resolved = [a.replace("{src}", str(src)) for a in argv]

    # Without --caveat-envelope: strictly backwards-compatible.
    code_default, out_default, _ = _run_cobol_cli(resolved, capsys)
    assert code_default in (0, 1)
    default_doc = json.loads(out_default)
    assert CAVEAT_ENVELOPE_KEY not in default_doc
    assert isinstance(default_doc["caveats"], list)
    assert default_doc["caveats"]

    # With --caveat-envelope: structured envelope attached alongside unchanged caveats.
    code_env, out_env, _ = _run_cobol_cli([*resolved, "--caveat-envelope"], capsys)
    assert code_env == code_default
    env_doc = json.loads(out_env)
    assert env_doc["caveats"] == default_doc["caveats"]
    assert CAVEAT_ENVELOPE_KEY in env_doc
    envelope = env_doc[CAVEAT_ENVELOPE_KEY]
    assert envelope["complete"] is False
    assert envelope["count"] == len(env_doc["caveats"])
    assert any(item["kind"] == "unresolved-copybook" for item in envelope["items"])


def test_cli_caveat_envelope_does_not_leak_into_text_output(tmp_path: Path, capsys):
    src = tmp_path / "GAPS.cbl"
    src.write_text(GAPS_SOURCE, encoding="utf-8")
    code_plain, out_plain, _ = _run_cobol_cli(
        ["complexity", str(src), "--format", "text"], capsys
    )
    code_env, out_env, _ = _run_cobol_cli(
        ["complexity", str(src), "--format", "text", "--caveat-envelope"], capsys
    )
    assert code_plain == 0 and code_env == 0
    assert out_env == out_plain
    assert "Caveats (what could not be checked):" in out_env


def test_cli_format_and_caveat_envelope_contextvars_reset_after_runs(
    tmp_path: Path, capsys
):
    from lucille.cobol.cli._common import _json_out
    from lucille.cobol.cli._format import CAVEAT_ENVELOPE, GENERIC_TEXT

    src = tmp_path / "GAPS.cbl"
    src.write_text(GAPS_SOURCE, encoding="utf-8")

    # 1. --format text + --caveat-envelope (exit 0)
    code, _, _ = _run_cobol_cli(
        ["complexity", str(src), "--format", "text", "--caveat-envelope"], capsys
    )
    assert code == 0
    assert GENERIC_TEXT.get() is None
    assert CAVEAT_ENVELOPE.get() is False

    # 2. --caveat-envelope on a missing file (exit 2)
    missing = tmp_path / "NO_SUCH_FILE.cbl"
    code_err, _, _ = _run_cobol_cli(
        ["data-items", str(missing), "--caveat-envelope"], capsys
    )
    assert code_err == 2
    assert GENERIC_TEXT.get() is None
    assert CAVEAT_ENVELOPE.get() is False

    # 3. Format conflict error (exit 2)
    code_bad, _, _ = _run_cobol_cli(
        ["complexity", str(src), "--format", "text", "--json", "--caveat-envelope"],
        capsys,
    )
    assert code_bad == 2
    assert GENERIC_TEXT.get() is None
    assert CAVEAT_ENVELOPE.get() is False

    # 4. Subsequent direct _json_out emits JSON without caveat_envelope
    _json_out({"program_id": "CLEAN", "caveats": []}, compact=True)
    emitted = json.loads(capsys.readouterr().out)
    assert emitted == {"program_id": "CLEAN", "caveats": []}
