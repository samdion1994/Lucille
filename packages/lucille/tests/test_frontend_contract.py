"""The shared language front-end contract (#69).

Each language's result, error, statistics and option classes come from
``lucille.core.frontend`` (or subclass it), so one reader handles all of them
and one ``except`` catches every language's parse error.
"""

from __future__ import annotations

import dataclasses
import warnings
from pathlib import Path

import pytest

import lucille.asm
import lucille.cobol
import lucille.pl1
from lucille.core import errors as core_errors
from lucille.core import frontend

COBOL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. P69.\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)
PLI = "P69: PROC OPTIONS(MAIN);\n  CALL SUB;\nEND P69;\n"
HLASM = "P69      CSECT\n         BR    14\n         END\n"


def _results() -> dict[str, object]:
    return {
        "cobol": lucille.cobol.parse_cobol(COBOL, filename="p69.cbl"),
        "pl1": lucille.pl1.parse_pl1(PLI, filename="p69.pli"),
        "asm": lucille.asm.parse_hlasm(HLASM, filename="p69.asm"),
    }


def test_every_language_result_satisfies_the_shared_protocol() -> None:
    for language, result in _results().items():
        assert isinstance(result, frontend.ParseOutcome), language
        assert result.success, language  # type: ignore[attr-defined]


def test_every_language_result_subclasses_the_shared_result() -> None:
    assert issubclass(lucille.cobol.ParseResult, frontend.ParseResult)
    assert issubclass(lucille.pl1.ParseResult, frontend.ParseResult)
    assert issubclass(lucille.asm.ParseResult, frontend.ParseResult)
    assert issubclass(lucille.cobol.BatchResult, frontend.BatchResult)
    assert issubclass(lucille.pl1.BatchResult, frontend.BatchResult)


def test_asm_success_is_computed_from_the_ast_and_the_errors() -> None:
    assert not lucille.asm.ParseResult().success
    with pytest.raises(TypeError):
        lucille.asm.ParseResult(False)  # type: ignore[misc]  # old order: success first
    assert not lucille.asm.ParseResult(errors=[lucille.asm.ParseError("x")]).success
    result = _results()["asm"]
    assert result.success  # type: ignore[attr-defined]
    assert result.to_dict()["success"] is True  # type: ignore[attr-defined]


def test_every_language_ast_node_subclasses_the_shared_base() -> None:
    from lucille.core import ast as core_ast

    for language, result in _results().items():
        root = result.ast  # type: ignore[attr-defined]
        assert isinstance(root, core_ast.ASTNode), language
        assert root.get_root() is root, language
        assert root in list(root.traverse_depth_first()), language
        assert root.find_all_by_type(root.node_type)[0] is root, language


def test_the_shared_base_catches_every_language_parse_error() -> None:
    for error in (
        lucille.cobol.ParseError("x"),
        lucille.pl1.ParseError("x"),
        lucille.asm.ParseError("x", 3, 7),
    ):
        with pytest.raises(core_errors.ParseError):
            raise error


def test_the_asm_error_keeps_its_own_text_and_the_shared_names() -> None:
    error = lucille.asm.ParseError("bad operand", 3, 7)
    assert str(error) == "Line 3, Column 7: bad operand"
    assert (error.line, error.line_number, error.column) == (3, 3, 7)
    assert error.code is None and error.file_path is None
    unknown = lucille.asm.ParseError("no place")
    assert (unknown.line, unknown.line_number) == (0, None)
    unknown.line_number = 12
    unknown.column = 4
    assert (unknown.line, unknown.column) == (12, 4)


def test_statistics_and_options_are_one_class() -> None:
    assert lucille.cobol.ParseStatistics is frontend.ParseStatistics
    assert lucille.pl1.ParseStatistics is frontend.ParseStatistics
    assert issubclass(lucille.asm.ParseStatistics, frontend.ParseStatistics)
    assert lucille.cobol.MemoryConfiguration is frontend.MemoryConfiguration
    assert lucille.pl1.MemoryConfiguration is frontend.MemoryConfiguration


def test_a_language_counter_is_in_to_dict_and_reset() -> None:
    stats = lucille.asm.ParseStatistics(lines_processed=4, macros_expanded=2)
    assert stats.to_dict()["macros_expanded"] == 2
    assert "_start_time" not in stats.to_dict()
    # asm's output never had the unmeasured memory figure.
    assert "memory_peak_mb" not in stats.to_dict()
    assert "memory_peak_mb" in frontend.ParseStatistics().to_dict()
    stats.reset()
    assert stats == lucille.asm.ParseStatistics()


def test_a_statistics_copy_is_finished_and_independent() -> None:
    stats = frontend.ParseStatistics(lines_processed=1)
    stats.start_timing()
    snapshot = stats.copy()
    stats.lines_processed = 9
    assert snapshot.lines_processed == 1
    snapshot.end_timing()
    assert snapshot.parse_time_seconds == 0.0


@pytest.mark.parametrize(
    "field", ["max_memory_mb", "enable_streaming", "chunk_size_kb"]
)
def test_the_unenforced_memory_fields_are_gone(field: str) -> None:
    """Removed in 2.0.0: only max_error_count bounds a parse."""
    with pytest.raises(TypeError, match=field):
        frontend.MemoryConfiguration(**{field: 1})  # type: ignore[arg-type]


def test_the_defaults_and_the_error_cap_do_not_warn() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        frontend.MemoryConfiguration()
        frontend.MemoryConfiguration(max_error_count=5)


def test_a_bad_value_is_still_refused() -> None:
    with pytest.raises(ValueError):
        frontend.MemoryConfiguration(max_error_count=0)


def test_a_batch_result_carries_its_file(tmp_path: Path) -> None:
    source = tmp_path / "p69.pli"
    source.write_text(PLI)
    [row] = lucille.pl1.parse_files([str(source)])
    assert isinstance(row, frontend.BatchResult)
    assert row.path == source and row.read_error is None
    assert dataclasses.is_dataclass(row)
