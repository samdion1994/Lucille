"""``CodebaseGraphBuilder(cache_dir=...)``: a file's part of the graph is
kept between builds and parsed again only when the file, a copybook it
reaches or a copybook directory changed. The graph is the uncached one."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.analysis import codebase
from lucille.cobol.analysis.codebase import CodebaseGraphBuilder


def _program(name: str, body: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{body}"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    copy = tmp_path / "copy"
    src.mkdir()
    copy.mkdir()
    (copy / "OUTER.cpy").write_text("       COPY INNER.\n")
    (copy / "INNER.cpy").write_text("       01 WS-INNER PIC X.\n")
    (src / "PGMA.cbl").write_text(_program("PGMA", "       COPY OUTER.\n"))
    (src / "PGMB.cbl").write_text(_program("PGMB", "       COPY MISSING.\n"))
    (src / "PGMC.cbl").write_text(
        _program("PGMC", "       01 WS-X PIC X.\n").replace(
            "           GOBACK.", "           CALL 'PGMA'.\n           GOBACK."
        )
    )
    return tmp_path


def _build(tree: Path, cache: Path | None) -> dict[str, object]:
    builder = CodebaseGraphBuilder(
        copybook_paths=[str(tree / "copy")],
        cache_dir=None if cache is None else str(cache),
    )
    return builder.build_from_directory(str(tree / "src")).to_dict()


def _parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the files each later build parses."""
    seen: list[str] = []
    real = codebase.parse_files_with_copybooks

    def recording(files: list[str], **kwargs: object) -> object:
        seen.extend(Path(f).name for f in files)
        return real(files, **kwargs)

    monkeypatch.setattr(codebase, "parse_files_with_copybooks", recording)
    return seen


def _touch(path: Path, text: str) -> None:
    path.write_text(text)
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))


def test_cached_graph_equals_uncached(tree: Path, tmp_path: Path) -> None:
    plain = _build(tree, None)
    cache = tmp_path / "cache"
    assert _build(tree, cache) == plain
    assert _build(tree, cache) == plain
    assert plain["summary"]["program_count"] == 3  # type: ignore[index]
    assert any("MISSING" in note for note in plain["unresolved"])  # type: ignore[attr-defined]


def test_second_build_parses_nothing(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    _build(tree, cache)
    seen = _parsed(monkeypatch)
    _build(tree, cache)
    assert seen == []


def test_edited_program_alone_is_parsed_again(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    _build(tree, cache)
    _touch(
        tree / "src" / "PGMC.cbl",
        _program("PGMC", "       01 WS-X PIC X.\n").replace(
            "           GOBACK.", "           CALL 'PGMB'.\n           GOBACK."
        ),
    )
    seen = _parsed(monkeypatch)
    graph = _build(tree, cache)
    assert seen == ["PGMC.cbl"]
    assert graph == _build(tree, None)
    calls = {(e["caller"], e["callee"]) for e in graph["call_edges"]}  # type: ignore[attr-defined]
    assert ("PGMC", "PGMB") in calls and ("PGMC", "PGMA") not in calls


def test_edited_nested_copybook_reparses_its_programs(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    _build(tree, cache)
    _touch(tree / "copy" / "INNER.cpy", "       COPY DEEPER.\n")
    seen = _parsed(monkeypatch)
    graph = _build(tree, cache)
    assert "PGMA.cbl" in seen and "PGMC.cbl" not in seen
    assert graph == _build(tree, None)


def test_copybook_that_appears_resolves(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    before = _build(tree, cache)
    assert any("MISSING" in note for note in before["unresolved"])  # type: ignore[attr-defined]
    (tree / "copy" / "MISSING.cpy").write_text("       01 WS-M PIC X.\n")
    info = (tree / "copy").stat()
    os.utime(tree / "copy", ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    after = _build(tree, cache)
    assert after == _build(tree, None)
    assert not any("MISSING" in note for note in after["unresolved"])  # type: ignore[attr-defined]


def test_removed_program_leaves_the_graph(tree: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _build(tree, cache)
    (tree / "src" / "PGMB.cbl").unlink()
    graph = _build(tree, cache)
    assert graph == _build(tree, None)
    assert [p["program_id"] for p in graph["programs"]] == ["PGMA", "PGMC"]  # type: ignore[attr-defined]


def test_other_spelling_of_a_path_is_not_served(tree: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _build(tree, cache)
    builder = CodebaseGraphBuilder(
        copybook_paths=[str(tree / "copy")], cache_dir=str(cache)
    )
    spelled = str(tree / "src" / ".." / "src" / "PGMA.cbl")
    graph = builder.build([spelled]).to_dict()
    plain = CodebaseGraphBuilder(copybook_paths=[str(tree / "copy")]).build([spelled])
    assert graph == plain.to_dict()


def test_unreadable_entry_is_a_miss(tree: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    plain = _build(tree, cache)
    for entry in (cache / "graph").rglob("*.json"):
        entry.write_text('{"stamps": {}, "facts": {"path": 1}}')
    assert _build(tree, cache) == plain
    assert codebase._part_from_cache({"path": "x"}, "x") is None


# -- keep(): a part absorbed under another spelling of the path --------------


def _absorbed(tree: Path, name: str) -> tuple[CodebaseGraphBuilder, Any, Any]:
    """*name*'s part as a caller with its own parse gets it, under the
    absolute path, and the file's stamp from before the parse."""
    from lucille.cobol.batch import parse_files_with_copybooks

    builder = CodebaseGraphBuilder(copybook_paths=[str(tree / "copy")])
    builder.begin_build()
    path = str((tree / "src" / name).resolve())
    own = codebase.stamp(path)
    (result,) = parse_files_with_copybooks(
        [path], copybook_paths=builder.copybook_paths, skip_missing_copybooks=True
    )
    return builder, builder.absorb(result), own


def test_a_kept_part_is_read_under_the_other_spelling(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tree)
    cache = tmp_path / "cache"
    for name in ("PGMA.cbl", "PGMB.cbl", "PGMC.cbl"):
        builder, part, own = _absorbed(tree, name)
        spelled = str(Path("src") / name)
        assert builder.keep(str(cache), part, spelled=spelled, own=own)
    seen = _parsed(monkeypatch)
    builder = CodebaseGraphBuilder(
        copybook_paths=[str(tree / "copy")], cache_dir=str(cache)
    )
    kept = builder.build_from_directory("src").to_dict()
    assert seen == []
    plain = CodebaseGraphBuilder(copybook_paths=[str(tree / "copy")])
    assert kept == plain.build_from_directory("src").to_dict()


def test_keep_leaves_out_what_a_build_would_not_store(
    tree: Path, tmp_path: Path
) -> None:
    builder, part, own = _absorbed(tree, "PGMA.cbl")
    assert not builder.keep(str(tmp_path / "c"), part, spelled="src/PGMA.cbl", own=None)
    part.errors.append({"path": "x", "message": "bad"})
    assert not builder.keep(str(tmp_path / "c"), part, spelled="src/PGMA.cbl", own=own)
    assert not (tmp_path / "c").exists()
