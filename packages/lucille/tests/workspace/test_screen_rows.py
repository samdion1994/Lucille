"""The floorplan and ``lu docs`` read the scan's screen rows
(``sends_map``, ``receives_map``, ``starts_transaction``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.scan import api
from lucille.workspace.docs import cli as docs_cli
from lucille.workspace.floorplan import online, scan_data, screens
from tests.scan.test_scan_screens import REPO, SCREEN_TYPES


@pytest.fixture(scope="module")
def scanned(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("screens")
    for rel, text in REPO.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    path = root.parent / "screens.db"
    api.scan_repository(root, path)
    return root, path


def test_floorplan_reads_the_mapsets_from_the_rows(
    scanned: tuple[Path, Path], tmp_path: Path
) -> None:
    root, path = scanned
    scan = scan_data.load_scan(path)
    defined, sends = screens.mapsets(scan, tmp_path)  # no source to read
    assert defined == {"LISTSET": "bms/LISTSET.bms", "SIGNSET": "bms/SIGNSET.bms"}
    # PL/I has screen rows too (bug hunt 2026-12-09, PL/I + HLASM #7)
    assert sends == {
        "cobol/ONLINE.cbl": ["ALONE", "LISTSET", "SIGNSET"],
        "pli/PLISCR.pli": ["LISTSET"],
    }
    pli = screens.mapsets(scan, root)[1]["pli/PLISCR.pli"]
    assert pli == ["LISTSET"]
    # a scan from before the rows: the source is read, and MAPSET(WS-MAPSET)
    # is followed to the data name's VALUE 'LISTSET', as the rows are
    older = scan_data.ScanData(
        scan.repo_root,
        scan.scanned_at,
        scan.files,
        [link for link in scan.links if link.type not in SCREEN_TYPES],
    )
    assert screens.mapsets(older, root)[1]["cobol/ONLINE.cbl"] == ["LISTSET", "SIGNSET"]


def test_docs_page_lists_screens_and_next_transactions(
    scanned: tuple[Path, Path], tmp_path: Path
) -> None:
    out = tmp_path / "docs"
    assert docs_cli.main(["--db", str(scanned[1]), "--out", str(out)]) == 0
    page = (out / "programs" / "ONLINE.md").read_text(encoding="utf-8")
    screens_part = page.split("## Screens", 1)[1].split("## ", 1)[0]
    assert "`SIGNMAP` | sends | 14, 16 |" in screens_part
    assert "`SIGNMAP` | receives | 13 |" in screens_part
    assert "`LISTMAP` | sends | 17 |" in screens_part
    nxt = page.split("## Next transaction", 1)[1].split("## ", 1)[0]
    assert "| CICS START TRANSID | 21 |" in nxt
    assert "CICS RETURN TRANSID (name in a variable) | 23 |" in nxt


def test_a_return_to_another_transaction_is_no_pseudo_conversation(
    scanned: tuple[Path, Path],
) -> None:
    scan = scan_data.load_scan(scanned[1])
    by_id = {f.id: f for f in scan.files}
    other = next(f for f in scan.files if f.name == "OTHER")
    screen = online.Screen(other)
    for link in scan.links:
        if link.source_id == other.id:
            online._add_link(screen, link, by_id)
    # RETURN TRANSID(WS-DIGITS), (TXID) untraced, ('TXID')
    assert screen.returns == {"1234", "TXID", ""}
    screen.returns = {"1234"}
    screen.tran = "SELF"
    assert not online.returns_to_itself(screen)  # RETURN TRANSID another one
    screen.tran = "1234"
    assert online.returns_to_itself(screen)
