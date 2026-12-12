"""A copybook a program cannot reach does not make it extracted again.

Every file a member could resolve to used to count in a program's context,
so with the same member in several applications' folders an edit of one
copy extracted every program of every application. A program's nearest
namesake shadows the farther ones when the expander is certain to take it
(an unqualified COPY of the program itself, a copybook spelled as the
search probes it, not a program): the farther ones leave its context.
Each case is checked against a full rebuild (``_rescan``).
"""

from __future__ import annotations

from pathlib import Path

from lucille.cobol.api import shadows_namesakes
from tests.scan.test_scan_incremental import _calls, _rescan, _write


def _program(name: str, copy: str) -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        f"       PROGRAM-ID. {name}.\n"
        "       PROCEDURE DIVISION.\n"
        f"           COPY {copy}.\n"
        "           GOBACK.\n"
    )


def _two_apps(root: Path, copy: str = "FRAG", near: str = "FRAG.cpy") -> None:
    """``app1`` and ``app2`` each hold a program copying FRAG and their own
    FRAG; each program's own folder comes first in its search."""
    _write(root, "app1/cobol/PROG1.cbl", _program("PROG1", copy))
    _write(root, f"app1/copy/{near}", "           CALL 'ONE'.\n")
    _write(root, "app2/cobol/PROG2.cbl", _program("PROG2", "FRAG"))
    _write(root, "app2/copy/FRAG.cpy", "           CALL 'TWO'.\n")


def _edit_app2(root: Path) -> None:
    _write(root, "app2/copy/FRAG.cpy", "           CALL 'TWONEW'.\n")


def test_an_edit_of_a_farther_namesake_extracts_only_its_own_programs(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    _two_apps(root)
    inc, detail = _rescan(root, tmp_path, lambda: _edit_app2(root))
    assert ("PROG2", "TWONEW") in _calls(inc)
    assert ("PROG1", "ONE") in _calls(inc)
    assert detail["extracted"] == 2  # app2's FRAG.cpy and PROG2, not PROG1


def test_a_new_nearer_namesake_still_reaches_the_program(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _two_apps(root)
    (root / "app1/copy/FRAG.cpy").unlink()
    inc, _detail = _rescan(
        root,
        tmp_path,
        lambda: _write(root, "app1/copy/FRAG.cpy", "           CALL 'BACK'.\n"),
    )
    assert ("PROG1", "BACK") in _calls(inc)


def test_a_qualified_copy_keeps_every_namesake(tmp_path: Path) -> None:
    """``COPY FRAG OF APP2LIB`` searches the folder named APP2LIB first,
    however far it is: its FRAG is not shadowed by the nearest one."""
    root = tmp_path / "repo"
    _two_apps(root, copy="FRAG OF APP2LIB")
    _write(root, "app2/APP2LIB/FRAG.cpy", "           CALL 'LIB'.\n")
    inc, _detail = _rescan(
        root,
        tmp_path,
        lambda: _write(root, "app2/APP2LIB/FRAG.cpy", "           CALL 'LIBNEW'.\n"),
    )
    assert ("PROG1", "LIBNEW") in _calls(inc)


def test_a_nearest_file_the_search_does_not_take_shadows_nothing(
    tmp_path: Path,
) -> None:
    """``FRAG.bak`` is no copybook spelling: the search goes on to app2."""
    root = tmp_path / "repo"
    _two_apps(root, near="FRAG.bak")
    inc, _detail = _rescan(root, tmp_path, lambda: _edit_app2(root))
    assert ("PROG1", "TWONEW") in _calls(inc)


def test_a_nested_member_keeps_every_namesake(tmp_path: Path) -> None:
    """A copybook's own COPY is searched with the files being expanded left
    out, so its nearest namesake may not be the one taken."""
    root = tmp_path / "repo"
    _write(root, "app1/cobol/PROG1.cbl", _program("PROG1", "OUTER"))
    _write(root, "app1/copy/OUTER.cpy", "           COPY FRAG.\n")
    _write(root, "app1/copy/FRAG.cpy", "           COPY FRAG.\n")
    _write(root, "app2/copy/FRAG.cpy", "           CALL 'TWO'.\n")
    inc, _detail = _rescan(root, tmp_path, lambda: _edit_app2(root))
    assert ("PROG1", "TWONEW") in _calls(inc)


def test_shadows_namesakes(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    copy = tmp_path / "copy"
    copy.mkdir()
    for name, text in {
        "FRAG.cpy": "           CALL 'X'.\n",
        "Lower.cpy": "           CALL 'X'.\n",
        "FRAG.bak": "           CALL 'X'.\n",
        "PROG.cbl": "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PROG.\n",
        "MAIN.cpy": "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. MAIN.\n",
        "DATA.cbl": "       01  WS-A PIC X.\n",
        "BARE": "           CALL 'X'.\n",
    }.items():
        (copy / name).write_text(text)
    assert shadows_namesakes("FRAG", str(copy / "FRAG.cpy"))
    assert shadows_namesakes("frag", str(copy / "FRAG.cpy"))  # folded
    assert shadows_namesakes("BARE", str(copy / "BARE"))
    assert shadows_namesakes("Lower", str(copy / "Lower.cpy"))  # as written
    assert not shadows_namesakes("FRAG", str(copy / "FRAG.bak"))
    assert not shadows_namesakes("PROG", str(copy / "PROG.cbl"))
    assert not shadows_namesakes("MAIN", str(copy / "MAIN.cpy"))  # a program
    assert not shadows_namesakes("DATA", str(copy / "DATA.cbl"))
    assert not shadows_namesakes("'sub/FRAG.cpy'", str(copy / "FRAG.cpy"))
    assert not shadows_namesakes("FRAG", str(copy / "MISSING.cpy"))
    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "nearest")
    assert not shadows_namesakes("FRAG", str(copy / "FRAG.cpy"))
