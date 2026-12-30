"""``_copybook_directories`` lists each base's subdirectories once per
search order, not once per program.

Programs in one directory search the same order, so the listing is
identical for all of them; re-listing it per program cost ~21ms each on
``examples`` (24.6s serial). The result is frozen for the process, as
the search order itself is; the directories' stamps are still re-read
by mtime in ``facts_stamp``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.scan import cobol


@pytest.fixture(autouse=True)
def _cold_cache() -> None:
    cobol._COPYBOOK_DIRECTORIES.clear()


def test_bases_and_their_subdirectories_only(tmp_path: Path) -> None:
    base = tmp_path / "copy"
    (base / "nested").mkdir(parents=True)
    (base / "MEMBER.cpy").write_text("       01  M PIC X.\n")

    found = cobol._copybook_directories([str(base), str(tmp_path / "missing")])

    assert found == [str(base), str(base / "nested"), str(tmp_path / "missing")]


def test_same_order_is_listed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "copy"
    base.mkdir()
    listings: list[Path] = []
    real_iterdir = Path.iterdir

    def counting(self: Path, *args: object, **kwargs: object) -> object:
        listings.append(self)
        return real_iterdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "iterdir", counting)
    cobol._copybook_directories([str(base)])
    cobol._copybook_directories([str(base)])

    assert listings == [base]


def test_new_subdirectory_is_not_picked_up_mid_process(tmp_path: Path) -> None:
    base = tmp_path / "copy"
    base.mkdir()
    first = cobol._copybook_directories([str(base)])
    (base / "late").mkdir()

    assert cobol._copybook_directories([str(base)]) == first
