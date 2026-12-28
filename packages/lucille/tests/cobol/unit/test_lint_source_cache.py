"""Scan-scoped reuse of lint source reads, layouts, and suppression directives."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.analysis import lint
from lucille.cobol.api import cached_copybook_lookups
from lucille.cobol.preprocess import copybook_expander
from lucille.cobol.preprocess.copybook_expander import read_program_source

CLEAN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       PROCEDURE DIVISION.
           GOBACK.
"""


def _fixed(line: str, tail: str) -> str:
    return line.ljust(72) + tail


def test_program_source_is_reused_and_invalidates_on_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "P.cbl"
    path.write_text(CLEAN)
    calls: list[str] = []
    original = copybook_expander._read_program_source_uncached

    def counting(file_path: str, encoding: str | None, errors: str):
        calls.append(file_path)
        return original(file_path, encoding, errors)

    monkeypatch.setattr(copybook_expander, "_read_program_source_uncached", counting)
    with cached_copybook_lookups():
        assert read_program_source(str(path)) == CLEAN
        assert read_program_source(str(path)) == CLEAN
        path.write_text(CLEAN + "      * changed\n")
        assert read_program_source(str(path)).endswith("changed\n")
    assert len(calls) == 2


def test_program_source_warnings_replay_from_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "P.cbl"
    path.write_text(CLEAN)
    calls = 0

    def fake(file_path: str, encoding: str | None, errors: str):
        nonlocal calls
        calls += 1
        return CLEAN, ("Lossy decode",), True

    monkeypatch.setattr(copybook_expander, "_read_program_source_uncached", fake)
    with cached_copybook_lookups():
        first: list[str] = []
        second: list[str] = []
        assert read_program_source(str(path), warnings=first) == CLEAN
        assert read_program_source(str(path), warnings=second) == CLEAN
    assert calls == 1
    assert first == second == ["Lossy decode"]


def test_program_source_preprocessor_failure_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "P.cbl"
    path.write_text(CLEAN)
    calls = 0

    def fake(file_path: str, encoding: str | None, errors: str):
        nonlocal calls
        calls += 1
        return CLEAN, (), False

    monkeypatch.setattr(copybook_expander, "_read_program_source_uncached", fake)
    with cached_copybook_lookups():
        read_program_source(str(path))
        read_program_source(str(path))
    assert calls == 2


def test_suppression_directives_are_reused_within_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "P.cbl"
    path.write_text("      *> cobol-lint: disable-next-line=dead-code\n" + CLEAN)
    calls = 0
    original = lint.parse_suppressions

    def counting(text: str):
        nonlocal calls
        calls += 1
        return original(text)

    monkeypatch.setattr(lint, "parse_suppressions", counting)
    finding = lint.LintFinding(
        rule="dead-code",
        severity="warning",
        message="unreachable",
        location=lint.SourceLocation(2, 1),
    )
    with cached_copybook_lookups():
        for _ in range(2):
            report = lint.LintReport(findings=[finding])
            lint.apply_suppressions(report, str(path))
            assert report.findings == []
    assert calls == 1


def test_line_length_findings_are_reused_and_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "P.cbl"
    main.write_text(CLEAN)
    copybook = tmp_path / "C.cpy"
    copybook.write_text(_fixed("       01  A PIC X.", "SEQ00001EXTRA") + "\n")
    calls = 0
    original = lint.line_length_findings

    def counting(path: str, text: str, flags: list[bool] | None = None):
        nonlocal calls
        calls += 1
        return original(path, text, flags)

    monkeypatch.setattr(lint, "line_length_findings", counting)
    source_map = {1: (str(main), 1), 5: (str(copybook), 1)}
    with cached_copybook_lookups():
        first = lint.add_line_length_findings(
            lint.LintReport(), str(main), source_map, True
        )
        second = lint.add_line_length_findings(
            lint.LintReport(), str(main), source_map, True
        )
    assert calls == 2
    assert len(first.findings) == len(second.findings) == 1
    first.findings[0].severity = "info"
    assert second.findings[0].severity == "error"


def test_file_layout_is_reused_across_programs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "P.cbl"
    main.write_text(CLEAN)
    copybook = tmp_path / "C.cpy"
    copybook.write_text("       01  A PIC X.\n")
    calls = 0
    original = lint._looks_fixed_format

    def counting(text: str, default: bool = True) -> bool:
        nonlocal calls
        calls += 1
        return original(text, default)

    monkeypatch.setattr(lint, "_looks_fixed_format", counting)
    with cached_copybook_lookups():
        first = lint.source_column_offsets(str(main), preprocess_fixed=True)
        assert first(str(copybook), 1) == 7
        second = lint.source_column_offsets(str(main), preprocess_fixed=True)
        assert second(str(copybook), 1) == 7
    assert calls == 1


def test_fs_memo_cache_predicate_controls_storage() -> None:
    from lucille.cobol.preprocess import _fs_memo

    calls = 0
    with cached_copybook_lookups():

        def compute() -> str:
            nonlocal calls
            calls += 1
            return "value"

        assert _fs_memo.memo("k", compute, cache=lambda _: False) == "value"
        assert _fs_memo.memo("k", compute, cache=lambda _: False) == "value"
        assert _fs_memo.memo("kept", compute, cache=lambda _: True) == "value"
        assert _fs_memo.memo("kept", compute, cache=lambda _: True) == "value"
    assert calls == 3
