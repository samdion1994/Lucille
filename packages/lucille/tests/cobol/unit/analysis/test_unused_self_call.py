"""#951: a program's call to itself is not a caller for ``unused``."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol.analysis.codebase import CodebaseGraphBuilder
from lucille.cobol.analysis.unused_code import UnusedCodeAnalyzer


def _prog(name: str, body: str, extra: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       PROCEDURE DIVISION.\n"
        f"{extra}"
        f"{body}"
        "           GOBACK.\n"
    )


def _uncalled(tmp_path: Path, files: dict[str, str]) -> list[str]:
    paths = []
    for name, text in files.items():
        path = tmp_path / f"{name}.cbl"
        path.write_text(text)
        paths.append(str(path))
    graph = CodebaseGraphBuilder().build(paths)
    report = UnusedCodeAnalyzer(graph).analyze()
    return sorted(p["program_id"] for p in report.uncalled_programs)


def test_a_recursive_program_with_no_other_caller_is_uncalled(tmp_path: Path) -> None:
    files = {
        "MAINP": _prog("MAINP", '           CALL "SUBP"\n'),
        "SUBP": _prog("SUBP", "           CONTINUE\n"),
        "ORPHAN": _prog("ORPHAN", '           CALL "ORPHAN"\n'),
    }
    assert _uncalled(tmp_path, files) == ["MAINP", "ORPHAN"]


def test_a_self_call_through_an_entry_name_does_not_count(tmp_path: Path) -> None:
    files = {
        "ORPHAN": _prog(
            "ORPHAN",
            '           CALL "ORPHENT"\n',
            extra='           ENTRY "ORPHENT".\n',
        ),
    }
    assert _uncalled(tmp_path, files) == ["ORPHAN"]


def test_a_call_from_another_program_still_counts(tmp_path: Path) -> None:
    files = {
        "MAINP": _prog("MAINP", '           CALL "ORPHAN"\n'),
        "ORPHAN": _prog("ORPHAN", '           CALL "ORPHAN"\n'),
    }
    assert _uncalled(tmp_path, files) == ["MAINP"]
