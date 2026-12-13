"""Regression tests for the COBOL discovery and COPY findings of the
2026-12-08 bug hunt (scan thread): a stray copybook hides no programs,
Panvalet and Librarian includes count, and a COPY in an inactive >>IF does
not."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.cli.commands.check import discover_layout
from lucille.cobol.deps import program_deps

T1 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A.
           COPY CPYA.
       01  WS-OUT PIC X(10).
       PROCEDURE DIVISION.
           MOVE A-NAME TO WS-OUT
           DISPLAY WS-OUT
           GOBACK.
"""

CPYA = "           05  A-ID    PIC 9(4).\n           05  A-NAME  PIC X(10).\n"


def test_stray_copybook_does_not_hide_programs(tmp_path: Path) -> None:
    # 2: a folder holding a .cpy dropped every program in it and below it.

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "T1.cbl").write_text(T1)
    (tmp_path / "src" / "CPYA.cpy").write_text(CPYA)
    (tmp_path / "src" / "CUSTREC.cbl").write_text("       01  CUST-REC PIC X.\n")
    layout = discover_layout(str(tmp_path))
    names = sorted(Path(p).name for p in layout.programs)
    assert names == ["T1.cbl"]


def test_librarian_and_panvalet_includes() -> None:
    # 8: ++INCLUDE and -INC were dropped silently.

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PO.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       ++INCLUDE PANV1\n       -INC LIBR1\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    assert sorted(program_deps(source, "PO.cbl")["copybooks"]) == ["LIBR1", "PANV1"]


def test_copy_in_inactive_branch_is_not_included() -> None:
    # 10

    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PM.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       COPY C1.\n       >>IF FOO DEFINED\n       COPY C4.\n"
        "       >>END-IF\n       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    assert program_deps(source, "PM.cbl")["copybooks"] == ["C1"]


def test_a_program_beside_a_copybook_is_checked_when_it_changes(
    tmp_path: Path,
) -> None:
    # review of PR 138: T1 was kept as a program, but kind_of still called it
    # a copybook, so a change to T1 alone checked nothing.
    from lucille.cobol.cli.commands.check import plan_check

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "T1.cbl").write_text(T1)
    (tmp_path / "src" / "CPYA.cpy").write_text(CPYA)
    layout = discover_layout(str(tmp_path))
    t1 = str(tmp_path / "src" / "T1.cbl")
    assert layout.kind_of(t1) == "program"
    assert plan_check(layout, [t1]).programs == [t1]


HEADERLESS = (
    "       COPY HDR.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  WS-A PIC X.\n"
    "       PROCEDURE DIVISION.\n"
    "           GOBACK.\n"
)


def test_a_program_whose_header_comes_from_copy_stays_a_program(
    tmp_path: Path,
) -> None:
    # review of PR 138: a program that COPYs its IDENTIFICATION DIVISION and
    # PROGRAM-ID still names its own divisions.
    from lucille.cobol.preprocess.path_resolver import may_be_program

    main = tmp_path / "MAIN.cbl"
    main.write_text(HEADERLESS)
    data_only = tmp_path / "REC.cbl"
    data_only.write_text("       01  REC.\n           05  F PIC X.\n")
    assert may_be_program(str(main))
    assert not may_be_program(str(data_only))
    # a commented header is no header
    commented = tmp_path / "CREC.cbl"
    commented.write_text(
        "      *DATA DIVISION.\n       01  REC.\n           05  F PIC X.\n"
    )
    assert not may_be_program(str(commented))
    free = tmp_path / "FREC.cbl"
    free.write_text("*> DATA DIVISION.\n01  REC.\n    05  F PIC X.\n")
    assert not may_be_program(str(free))


def test_check_keeps_a_copy_headed_program_beside_copybooks(tmp_path: Path) -> None:
    # review of PR 138: check's discovery asked only for a PROGRAM-ID.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "MAIN.cbl").write_text(HEADERLESS)
    (tmp_path / "src" / "REC.cbl").write_text(
        "       01  REC.\n           05  F PIC X.\n"
    )
    (tmp_path / "src" / "CPYA.cpy").write_text(CPYA)
    layout = discover_layout(str(tmp_path))
    assert [Path(p).name for p in layout.programs] == ["MAIN.cbl"]


def test_the_copybook_order_is_part_of_the_facts_cache_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol._facts_cache import FactsCache

    monkeypatch.delenv("LUCILLE_COPYBOOK_ORDER", raising=False)
    plain = FactsCache(tmp_path, "ns", ("x",))._digest("P.cbl")
    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "nearest")
    nearest = FactsCache(tmp_path, "ns", ("x",))._digest("P.cbl")
    assert plain != nearest


def test_librarian_directives_end_at_a_crlf() -> None:
    from lucille.cobol.preprocess.copy_statement_parser import (
        extract_copy_statements,
    )

    found = extract_copy_statements("       ++INCLUDE REC\r\n       -INC R2\r\n")
    assert [(c.member_name, c.original_text) for c in found] == [
        ("REC", "++INCLUDE REC"),
        ("R2", "-INC R2"),
    ]


def test_nearest_order_also_rules_the_filesystem_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # review of PR 138: the case-variant and COPY ... OF LIB searches took
    # the configured order, not the nearest folder.
    from lucille.cobol.preprocess.models import CopybookSearchPath
    from lucille.cobol.preprocess.path_resolver import PathResolver

    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "nearest")
    dirs = []
    for top in ("A", "B"):
        copy = tmp_path / top / "copy"
        (copy / "LIB").mkdir(parents=True)
        (copy / "rec.cpy").write_text(CPYA)
        (copy / "LIB" / "LREC.cpy").write_text(CPYA)
        dirs.append(str(copy))
    program = tmp_path / "B" / "src" / "P.cbl"
    program.parent.mkdir()
    program.write_text(T1)
    resolver = PathResolver(CopybookSearchPath(directories=dirs))
    near = tmp_path / "B" / "copy"
    assert Path(resolver.resolve("REC", exclude=[str(program)])).parent == near
    found = resolver.resolve("LREC", "LIB", exclude=[str(program)])
    assert Path(found).parent == near / "LIB"


def test_a_listing_stamp_counts_any_member_name_but_the_scan_database(
    tmp_path: Path,
) -> None:
    # review of PR 138: COPY "R.tmp" is a valid member, so adding one must
    # change the folder's stamp; the scan database written there must not.
    from lucille.cobol._facts_cache import _listing_stamp

    (tmp_path / "A.cpy").write_text(CPYA)
    before = _listing_stamp(str(tmp_path))
    for name in (
        "lucille-connections.db",
        "lucille-connections.db-journal",
        "lucille-connections.db.k3j2.tmp",
        ".lucille-x1y2.tmp",
    ):
        (tmp_path / name).write_text("")
    assert _listing_stamp(str(tmp_path)) == before
    (tmp_path / "R.tmp").write_text(CPYA)
    assert _listing_stamp(str(tmp_path)) != before


@pytest.mark.parametrize("member", ["tmp1.tmp", "R.db", "R.db-journal"])
def test_a_tmp_named_member_in_a_nearer_folder_changes_the_stamps(
    tmp_path: Path, member: str
) -> None:
    # review of PR 138: tmp*.tmp was left out as a facts-cache temporary,
    # so COPY "tmp1.tmp" added to the first folder kept a result that had
    # resolved it from the second; the same held for any name ending .db.
    from lucille.cobol._facts_cache import directory_stamps

    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    (second / member).write_text(CPYA)
    dirs = [str(first), str(second)]
    before = directory_stamps(dirs)
    (first / member).write_text(CPYA)
    assert directory_stamps(dirs)[str(first)] != before[str(first)]


def test_the_graph_resolves_copy_edges_nearest_to_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # review of PR 138: under nearest order expansion took B/copy/CPYA.cpy for
    # B/src/P.cbl, but the graph resolved without the program and kept A's.
    from lucille.cobol.analysis.codebase import CodebaseGraphBuilder

    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "nearest")
    dirs = []
    for top in ("A", "B"):
        copy = tmp_path / top / "copy"
        copy.mkdir(parents=True)
        (copy / "CPYA.cpy").write_text(CPYA)
        dirs.append(str(copy))
    program = tmp_path / "B" / "src" / "P.cbl"
    program.parent.mkdir()
    program.write_text(T1)
    graph = CodebaseGraphBuilder(copybook_paths=dirs).build([str(program)])
    edge = next(e for e in graph.copy_edges if e.member == "CPYA" and not e.nested)
    assert Path(edge.path or "").parent == tmp_path / "B" / "copy"


def _copying(program_id: str, member: str) -> str:
    return T1.replace("PROGRAM-ID. T1.", f"PROGRAM-ID. {program_id}.").replace(
        "COPY CPYA.", f"COPY {member}."
    )


def test_nested_copy_edges_stay_with_the_program_they_were_resolved_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # review of PR 138: P and Q share OUTER.cpy, whose COPY INNER resolves
    # to A/copy for P and B/copy for Q; only Q's INNER copies ONLYB, yet P
    # was joined to Q's chain through the shared outer file.
    from lucille.cobol.analysis.codebase import CodebaseGraphBuilder

    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "nearest")
    common = tmp_path / "common"
    common.mkdir()
    (common / "OUTER.cpy").write_text("           COPY INNER.\n")
    (common / "ONLYB.cpy").write_text(CPYA)
    dirs = [str(common)]
    for top, inner in (("A", CPYA), ("B", "           COPY ONLYB.\n")):
        (tmp_path / top / "copy").mkdir(parents=True)
        (tmp_path / top / "copy" / "INNER.cpy").write_text(inner)
        (tmp_path / top / "src").mkdir()
        dirs.append(str(tmp_path / top / "copy"))
    p = tmp_path / "A" / "src" / "P.cbl"
    q = tmp_path / "B" / "src" / "Q.cbl"
    p.write_text(_copying("P", "OUTER"))
    q.write_text(_copying("Q", "OUTER"))
    graph = CodebaseGraphBuilder(copybook_paths=dirs).build([str(p), str(q)])
    assert graph.programs_using("ONLYB") == ["Q"]
    by_id = {e["program_id"]: e for e in graph.to_dict()["programs"]}
    assert "ONLYB" not in by_id["P"]["transitive_copies"]
    assert "ONLYB" in by_id["Q"]["transitive_copies"]


def test_a_suffix_less_member_is_checked_when_it_changes(tmp_path: Path) -> None:
    # review of PR 154: src/PAY was found as a program, but kind_of called
    # it nothing outside a copybook folder, so `check edits` skipped it.
    from lucille.cobol.cli.commands.check import plan_check

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "T1").write_text(T1)
    layout = discover_layout(str(tmp_path))
    t1 = str(tmp_path / "src" / "T1")
    assert layout.kind_of(t1) == "program"
    assert plan_check(layout, [t1]).programs == [t1]


def test_deleting_a_suffix_less_member_checks_its_callers(tmp_path: Path) -> None:
    # review of PR 154: a deleted src/T1 was no program, so CALL 'T1' was
    # never checked; its baseline PROGRAM-ID (old_names) says it was one
    from lucille.cobol.cli.commands.check import plan_check

    (tmp_path / "src").mkdir()
    caller = tmp_path / "src" / "CALLER.cbl"
    caller.write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. CALLER.\n"
        "       PROCEDURE DIVISION.\n           CALL 'T1'\n           GOBACK.\n"
    )
    layout = discover_layout(str(tmp_path))
    t1 = str(tmp_path / "src" / "T1")
    plan = plan_check(layout, [], [t1], old_names={t1: {"T1"}})
    assert str(caller) in plan.programs
