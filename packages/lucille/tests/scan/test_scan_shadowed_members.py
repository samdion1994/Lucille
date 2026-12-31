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

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.api import extract_copy_statements, shadows_namesakes
from lucille.scan import context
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


def _replacing_program(root: Path) -> None:
    """PROG1 copies FRAG itself, and OUTER with OTHER replaced by FRAG."""
    _write(
        root,
        "app1/cobol/PROG1.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG1.\n"
        "       PROCEDURE DIVISION.\n"
        "           COPY FRAG.\n"
        "           COPY OUTER REPLACING ==OTHER== BY ==FRAG==.\n"
        "           GOBACK.\n",
    )
    _write(root, "app1/copy/FRAG.cpy", "           CALL 'ONE'.\n")
    _write(root, "app2/APP2LIB/FRAG.cpy", "           CALL 'LIB'.\n")


def _edit_lib(root: Path) -> None:
    _write(root, "app2/APP2LIB/FRAG.cpy", "           CALL 'LIBNEW'.\n")


def test_a_replacing_program_keeps_every_namesake(tmp_path: Path) -> None:
    """``REPLACING`` rewrites OUTER's ``COPY OTHER OF APP2LIB`` into a
    qualified COPY of FRAG before it is resolved: no file names it so."""
    root = tmp_path / "repo"
    _replacing_program(root)
    _write(root, "app1/copy/OUTER.cpy", "           COPY OTHER OF APP2LIB.\n")
    inc, _detail = _rescan(root, tmp_path, lambda: _edit_lib(root))
    assert ("PROG1", "LIBNEW") in _calls(inc)


def test_a_replacing_copybook_keeps_every_namesake(tmp_path: Path) -> None:
    """The same rewrite, made by a copybook's own COPY ... REPLACING."""
    root = tmp_path / "repo"
    _replacing_program(root)
    _write(
        root,
        "app1/copy/OUTER.cpy",
        "           COPY MID REPLACING ==OTHER== BY ==FRAG==.\n",
    )
    _write(root, "app1/copy/MID.cpy", "           COPY OTHER OF APP2LIB.\n")
    inc, _detail = _rescan(root, tmp_path, lambda: _edit_lib(root))
    assert ("PROG1", "LIBNEW") in _calls(inc)


def test_a_replacing_of_other_words_still_shadows(tmp_path: Path) -> None:
    """A REPLACING whose BY texts write no member name leaves the
    narrowing alone: the edit of app2's FRAG still skips PROG1."""
    root = tmp_path / "repo"
    _two_apps(root)
    _write(
        root,
        "app1/cobol/PROG1.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG1.\n"
        "       PROCEDURE DIVISION.\n"
        "           COPY FRAG.\n"
        "           COPY SHOW REPLACING ==WS-A== BY ==WS-B==.\n"
        "           GOBACK.\n",
    )
    _write(root, "app1/copy/SHOW.cpy", "           DISPLAY WS-A.\n")
    inc, detail = _rescan(root, tmp_path, lambda: _edit_app2(root))
    assert ("PROG1", "ONE") in _calls(inc)
    assert detail["extracted"] == 2


def _linked_library(tmp_path: Path, link: bool) -> tuple[list[str], Path]:
    """Folders A, B, C in search order: B and C hold FRAG; A holds a link
    to C's FRAG (when *link*), which the expander takes first."""
    a, b, c = (tmp_path / name for name in "ABC")
    for folder in (a, b, c):
        folder.mkdir(parents=True)
    (b / "FRAG.cpy").write_text("           CALL 'B'.\n")
    (c / "FRAG.cpy").write_text("           CALL 'C'.\n")
    if link:
        try:
            (a / "FRAG.cpy").symlink_to(c / "FRAG.cpy")
        except OSError:
            pytest.skip("no symlink rights")
    return [str(a), str(b), str(c)], c / "FRAG.cpy"


def _edit_changes_fingerprint(tmp_path: Path, link: bool) -> bool:
    dirs, farther = _linked_library(tmp_path, link)
    before = context.CopybookFiles(dirs, {}).fingerprint(["FRAG"])
    farther.write_text("           CALL 'CNEW'.\n")
    return context.CopybookFiles(dirs, {}).fingerprint(["FRAG"]) != before


def test_a_link_the_index_leaves_out_shadows_nothing(tmp_path: Path) -> None:
    """A's link lands in C, another configured folder: the index leaves it
    out of A, but the expander reads C's FRAG through it, ahead of B's."""
    assert not _edit_changes_fingerprint(tmp_path / "plain", link=False)
    assert _edit_changes_fingerprint(tmp_path / "linked", link=True)


def _marks(text: str) -> list[str]:
    return context.replacing_marks(extract_copy_statements(text, "P.cbl"))


def test_replacing_marks() -> None:
    assert _marks("       COPY A.\n") == []
    assert _marks("       COPY A REPLACING ==X== BY ==Frag Y-1==.\n") == [
        context.REPLACING + "frag",
        context.REPLACING + "y-1",
    ]
    leading = "       COPY A REPLACING LEADING ==X== BY ==Y==.\n"
    assert _marks(leading) == [context.REPLACING + "*"]
    writes_copy = "       COPY A REPLACING ==X== BY ==COPY Z==.\n"
    assert _marks(writes_copy) == [context.REPLACING + "*"]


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


def test_a_member_named_like_a_mark_is_a_member(tmp_path: Path) -> None:
    """The marks start with a NUL, which no file name holds: a quoted
    ``COPY 'OF:X'`` is followed like any member."""
    if os.name != "posix":  # NTFS takes "OF:X.cpy" for a data stream of OF
        pytest.skip("no ':' in file names here")
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "OF:X.cpy").write_text("           CALL 'X'.\n")
    before = context.CopybookFiles([str(copy)], {}).fingerprint(["OF:X"])
    (copy / "OF:X.cpy").write_text("           CALL 'Y'.\n")
    assert context.CopybookFiles([str(copy)], {}).fingerprint(["OF:X"]) != before


def test_the_namesake_check_opens_only_a_checked_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whether the nearest FRAG shadows the farther one is read from the
    file just checked, as a read: one swapped for an escaping link after
    the memoized check is not opened."""
    dirs, _farther = _linked_library(tmp_path, link=False)
    near = Path(dirs[0]) / "FRAG.cpy"
    near.write_text("           CALL 'A'.\n")
    outside = tmp_path / "outside" / "FRAG.cpy"
    outside.parent.mkdir()
    outside.write_text("           CALL 'S'.\n")
    opened: list[str] = []
    monkeypatch.setattr(
        context.cobol_api,
        "shadows_namesakes",
        lambda member, path: opened.append(path) or True,
    )
    files = context.CopybookFiles(dirs, {})
    seen = [0]
    real = os.path.realpath

    def swapped_after_the_check(path: object, *, strict: bool = False) -> str:
        if Path(str(path)) == near:
            seen[0] += 1
            if seen[0] > 2:  # the index and the fingerprint checked it
                return real(outside, strict=strict)
        return real(path, strict=strict)

    with patch.object(os.path, "realpath", swapped_after_the_check):
        files.fingerprint(["FRAG"])
    assert seen[0] > 2 and opened == []
