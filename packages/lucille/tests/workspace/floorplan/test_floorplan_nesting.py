"""Big folders become nested boxes (``floorplan.nesting``), and flows play
on a board of their own steps (``page.VIEWER_TEXT``)."""

from __future__ import annotations

from collections import Counter

import pytest

from lucille.workspace.floorplan import graph as graph_mod
from lucille.workspace.floorplan import page
from lucille.workspace.floorplan.nesting import MAX_CARDS, Box, cap_boxes
from lucille.workspace.floorplan.scan_data import ScanFile


def _cards(
    nodes: list[tuple[str, str | None, str, str, str, list[str]]], owner: dict[str, str]
) -> Counter[str]:
    cards: Counter[str] = Counter()
    for node in nodes:
        if node[1] is not None:
            cards[node[1]] += 1
    cards.update(owner.values())
    return cards


def _files(names: list[str], folder: str = "cbl") -> list[ScanFile]:
    return [
        ScanFile(i, f"{folder}/{n}.cbl", "cobol", "program", n, "ok")
        for i, n in enumerate(names)
    ]


def test_a_big_folder_is_split_into_boxes_of_at_most_forty() -> None:
    names = [f"P{i:04}" for i in range(1500)]
    owner, nodes = graph_mod._assign(_files(names))
    assert max(_cards(nodes, owner).values()) <= MAX_CARDS
    assert sorted(owner) == sorted(f"cbl/{n}.cbl" for n in names)
    ids = [n[0] for n in nodes]
    assert len(ids) == len(set(ids))
    seen: set[str] = set()
    for node_id, parent, *_rest in nodes:  # parents come first
        assert parent is None or parent in seen
        seen.add(node_id)
    by_id = {n[0]: n for n in nodes}
    assert len(by_id["programs"][5]) == 1500
    for path, box in owner.items():  # a box's paths hold its files
        assert path in by_id[box][5]


def test_cuts_fall_where_the_prefix_changes() -> None:
    names = [f"ABC{i:02}" for i in range(28)] + [f"ABD{i:02}" for i in range(32)]
    owner, nodes = graph_mod._assign(_files(names))
    labels = {n[2] for n in nodes if n[1] == "programs"}
    assert labels == {"ABC*", "ABD*"}
    boxes = Counter(owner.values())
    assert sorted(boxes.values()) == [28, 32]


def test_runs_without_a_shared_prefix_are_named_first_to_last() -> None:
    names = [f"{c}{i}" for c in "ABCDEFGHIJ" for i in range(5)]
    _owner, nodes = graph_mod._assign(_files(names))
    labels = sorted(n[2] for n in nodes if n[1] == "programs")
    assert labels == ["A0 – E4", "F0 – J4"]
    summaries = [n[4] for n in nodes if n[1] == "programs"]
    assert summaries[0] == "25 members named A0 – E4."


def test_a_part_with_many_folders_groups_them() -> None:
    files = [
        ScanFile(i, f"app{i // 3:03}/cbl/P{i}.cbl", "cobol", "program", f"P{i}", "ok")
        for i in range(3 * 90)
    ]
    owner, nodes = graph_mod._assign(files)
    cards = _cards(nodes, owner)
    assert max(cards.values()) <= MAX_CARDS
    assert cards["programs"] < 10  # 90 folders under a few boxes
    groups = [n for n in nodes if n[1] == "programs"]
    assert groups[0][2] == "app000/cbl – app029/cbl"  # folder names as written
    assert groups[0][4] == "90 members in 30 groups, app000/cbl – app029/cbl."


def test_small_boxes_are_left_alone() -> None:
    boxes = [Box("p", None, "P", "service", "", ["a", "b"])]
    owner = {"a": "p", "b": "p"}
    assert cap_boxes(boxes, owner) == boxes
    assert owner == {"a": "p", "b": "p"}


def test_a_new_box_id_never_takes_an_existing_one() -> None:
    names = [f"AB{i:02}" for i in range(50)]
    boxes = [
        Box("p", None, "P", "service", "", [f"x/{n}" for n in names]),
        Box("p.AB", None, "Taken", "service", "", []),
    ]
    owner = {f"x/{n}": "p" for n in names}
    out = cap_boxes(boxes, owner)
    ids = [b.id for b in out]
    assert len(ids) == len(set(ids))
    assert "p.AB" in ids and any(i.startswith("p.AB") and i != "p.AB" for i in ids)
    taken = next(b for b in out if b.id == "p.AB")
    assert (taken.summary, taken.paths) == ("", [])  # not ours to fill in


def test_flows_play_on_a_board_of_their_steps() -> None:
    template = page.viewer_template()
    assert "kind: 'Flow'" in template
    assert "state.flow = { f, i: 0, inPlace: true }" in template
    assert "state.answer = askState.last; go('q:answer', { force: true })" in template
    graph_page = page.render_page(
        {
            "project": {"name": "x"},
            "meta": {},
            "nodes": [],
            "files": [],
            "routes": [],
            "links": [],
            "flows": [],
        }
    )
    assert "kind: 'Flow'" in graph_page


def test_a_changed_viewer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page, "VIEWER_TEXT", [("no such code", "x")])
    with pytest.raises(ValueError, match="the viewer changed"):
        page.viewer_template()
