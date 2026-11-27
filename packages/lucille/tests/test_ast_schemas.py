"""#63: every language's AST JSON carries a schema_version and matches its
checked-in JSON Schema, over the test corpora."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

jsonschema = pytest.importorskip("jsonschema")

import lucille.asm.api as asm_api  # noqa: E402
import lucille.cobol.api as cobol_api  # noqa: E402
import lucille.pl1.api as pl1_api  # noqa: E402

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "tests" / "cobol" / "samples"

COBOL_FILES = sorted(SAMPLES.glob("*.cbl")) + sorted(
    (SAMPLES / "enterprise").glob("*.cbl")
)
PL1_FILES = sorted((ROOT / "examples" / "pl1").glob("*.pl1")) + sorted(
    SAMPLES.rglob("*.pli")
)
ASM_FILES = sorted(SAMPLES.rglob("*.asm"))


def _check(schema: dict[str, Any], document: dict[str, Any]) -> None:
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(document)


def test_the_corpora_are_not_empty() -> None:
    assert len(COBOL_FILES) > 20 and PL1_FILES and ASM_FILES


@pytest.mark.parametrize("path", COBOL_FILES, ids=lambda p: p.name)
def test_cobol_asts_match_their_schema(path: Path) -> None:
    result = cobol_api.parse_cobol(
        path.read_text(encoding="utf-8", errors="replace"),
        filename=path.name,
        error_recovery=cobol_api.ErrorRecoveryMode.COLLECT_ALL,
    )
    if result.ast is None:
        pytest.skip("no AST")
    document = result.ast.to_dict()
    assert document["schema_version"] == cobol_api.AST_SCHEMA_VERSION
    _check(cobol_api.AST_JSON_SCHEMA, document)
    # Only the document's root carries the version, not each nested unit.
    for unit in document.get("contained_programs", []):
        assert "schema_version" not in unit


@pytest.mark.parametrize("path", PL1_FILES, ids=lambda p: p.name)
def test_pl1_asts_match_their_schema(path: Path) -> None:
    result = pl1_api.parse_pl1(path.read_text(encoding="utf-8"), filename=path.name)
    assert result.ast is not None
    document = result.ast.to_dict()
    assert document["schema_version"] == pl1_api.AST_SCHEMA_VERSION
    _check(pl1_api.AST_JSON_SCHEMA, document)


@pytest.mark.parametrize("path", ASM_FILES, ids=lambda p: p.name)
def test_asm_asts_match_their_schema(path: Path) -> None:
    result = asm_api.parse_hlasm(path.read_text(encoding="utf-8"), filename=path.name)
    assert result.ast is not None
    document = result.ast.to_dict()
    assert document["schema_version"] == asm_api.AST_SCHEMA_VERSION
    _check(asm_api.AST_JSON_SCHEMA, document)


def test_a_wrong_version_or_root_type_fails_the_schema() -> None:
    document = asm_api.parse_hlasm("TEST     CSECT\n         END\n").ast.to_dict()
    for bad in ({"schema_version": "0"}, {"node_type": "Program"}):
        with pytest.raises(jsonschema.ValidationError):
            _check(asm_api.AST_JSON_SCHEMA, {**document, **bad})
