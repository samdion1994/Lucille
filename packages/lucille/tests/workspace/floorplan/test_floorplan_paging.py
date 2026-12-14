"""Paging in the floorplan's CRUD matrix and Data Lineage views: a large map
draws one page of rows and columns at a time, so the page stays quick."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import page

UI = Path(page.__file__).parent / "ui"


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node here")
    return node


def _shell_function(name: str) -> str:
    shell = (UI / "95-stitch-shell.js").read_text("utf-8")
    start = shell.index(f"  function {name}(")
    return shell[start : shell.index("\n  }\n", start) + 4]


# the shell's own pager helpers, with h/hk as the shell has them
PAGER = (
    "const h = (s) => String(s); const hk = (s) => String(s);\n"
    + _shell_function("pageOf")
    + _shell_function("pagerHtml")
)

FAKE_DOM = """
const els = new Map();
const makeEl = () => ({ innerHTML: '', textContent: '', hidden: false, dataset: {}, value: '',
  addEventListener() {}, querySelectorAll() { return []; }, focus() {}, scrollIntoView() {},
  querySelector(sel) { if (!els.has(sel)) els.set(sel, makeEl()); return els.get(sel); } });
const main = makeEl();
const pagers = {};
const api = { pageOf, pagerHtml, bindPager: (root, id, fn) => { pagers[id] = fn; },
  searchBoxHtml: () => '', bindSearchBox: () => {}, setView: () => {}, openInMap: () => {} };
"""


def _run(script: str) -> Any:
    done = subprocess.run(
        [_node(), "-"], input=script, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def _page_globals(graph: dict[str, Any]) -> str:
    return (
        "globalThis.location = { hash: '' };\n"
        "globalThis.document = { createElement: () => ({}), "
        "head: { appendChild() {} }, getElementById: () => null };\n"
        f"const fp = {{ graph: {json.dumps(graph)}, h: (s) => String(s), "
        "hk: (s) => String(s), exists: () => true };\n"
        "globalThis.window = { Floorplan: new Proxy(fp, "
        "{ get: (t, k) => (k in t ? t[k] : () => {}) }) };\n"
    )


def test_page_of_clamps_and_slices() -> None:
    out = _run(
        PAGER + "process.stdout.write(JSON.stringify(["
        "pageOf(250, 3, 100), pageOf(250, 9, 100), pageOf(0, 1, 100), "
        "pageOf(10, -2, 100)]));"
    )
    assert out == [
        {"page": 3, "pages": 3, "start": 200, "end": 250},
        {"page": 3, "pages": 3, "start": 200, "end": 250},
        {"page": 1, "pages": 1, "start": 0, "end": 0},
        {"page": 1, "pages": 1, "start": 0, "end": 10},
    ]


def test_pager_shows_where_you_are_and_nothing_for_one_page() -> None:
    out = _run(
        PAGER + "process.stdout.write(JSON.stringify(["
        "pagerHtml('p', pageOf(250, 3, 100), 250, 'rows'), "
        "pagerHtml('p', pageOf(40, 1, 100), 40, 'rows')]));"
    )
    last, single = out
    assert "201–250 of 250 rows" in last
    assert "Page 3 of 3" in last
    assert re.search(r'data-page-to="4"[^>]*disabled', last)  # no next page
    assert 'data-page-to="2"' in last  # back one page
    assert single == ""


def _crud_graph(jobs: int, stores: int) -> dict[str, Any]:
    """*jobs* jobs of one step each; job j's DD uses store j % *stores*."""
    members = [
        {"name": f"J{j}", "kind": "job", "ref": f"f:j/J{j}.jcl"} for j in range(jobs)
    ]
    steps = []
    cells = []
    for j in range(jobs):
        s = j % stores
        cells.append([j, s, "R", [1]])
        dd = {"dd": "IN", "disp": "SHR", "coded": "SHR", "letters": "R", "line": 1}
        steps.append(
            {
                "member": j,
                "job": f"J{j}",
                "step": "S1",
                "proc": "",
                "program": "P",
                "program_ref": "",
                "cells": [{"store": s, "letters": "R", "dds": [dd]}],
            }
        )
    crud = {
        "stores": [
            {"name": f"A.DS{i}", "kind": "dataset", "dataset_type": "PS"}
            for i in range(stores)
        ],
        "members": members,
        "cells": cells,
        "steps": steps,
    }
    return {"files": [], "links": [], "nodes": [], "routes": [], "crud": crud}


def _crud_pages(graph: dict[str, Any], moves: list[list[Any]]) -> Any:
    """The matrix after each move: [pager id, page] or ['axis', 'dataset']."""
    source = (UI / "96-crud-impact.js").read_text("utf-8")
    script = (
        _page_globals(graph)
        + PAGER
        + source
        + FAKE_DOM
        + """
const shot = () => {
  const html = main.querySelector('#zl-crud-wrap').innerHTML;
  return { rows: (html.match(/<tr/g) || []).length,
    cols: (html.match(/class="zl-crud-col[" ]/g) || []).length,
    rowPager: main.querySelector('#zl-crud-rowpager').innerHTML.replace(/\\s+/g, ' '),
    colPager: main.querySelector('#zl-crud-colpager').innerHTML.replace(/\\s+/g, ' ') };
};
const draw = () => window.ZL_EXTRA_VIEWS.crud(main, api);
draw();
const out = [shot()];
for (const [id, n] of MOVES) {
  if (id === 'axis') {
    let click = null;
    main.querySelectorAll = (sel) => (sel === '[data-axis]' ? [{ dataset: { axis: n },
      addEventListener: (ev, fn) => { click = fn; } }] : []);
    draw();
    main.querySelectorAll = () => [];
    click();
  } else pagers[id](n);
  out.push(shot());
}
process.stdout.write(JSON.stringify(out));
""".replace("MOVES", json.dumps(moves))
    )
    return _run(script)


def test_crud_rows_come_a_page_at_a_time() -> None:
    first, second, third = _crud_pages(
        _crud_graph(250, 50), [["zl-crud-rows", 2], ["zl-crud-rows", 3]]
    )
    # two header rows, then 100 job rows a page
    assert first["rows"] == 102 and first["cols"] == 50
    assert "1–100 of 250 rows" in first["rowPager"]
    assert first["colPager"] == ""  # 50 stores fit one page
    assert second["rows"] == 102 and "101–200 of 250 rows" in second["rowPager"]
    assert third["rows"] == 52 and "201–250 of 250 rows" in third["rowPager"]


def test_crud_store_columns_come_80_at_a_time() -> None:
    first, second = _crud_pages(_crud_graph(120, 120), [["zl-crud-cols", 2]])
    assert first["cols"] == 80 and "1–80 of 120 stores (columns)" in first["colPager"]
    # only the jobs that touch a shown store have a row
    assert first["rows"] == 82
    assert second["cols"] == 40 and second["rows"] == 42
    assert "81–120 of 120 stores (columns)" in second["colPager"]


def test_crud_dataset_axis_pages_steps_and_stores() -> None:
    _, flipped, moved = _crud_pages(
        _crud_graph(250, 200), [["axis", "dataset"], ["zl-crud-cols", 2]]
    )
    assert (
        flipped["cols"] == 80 and "1–80 of 250 steps (columns)" in flipped["colPager"]
    )
    # the 80 shown steps use 80 stores: one page of rows
    assert flipped["rowPager"] == "" and flipped["rows"] == 2 + 80
    assert "81–160 of 250 steps (columns)" in moved["colPager"]


def _lineage_graph(fan: int) -> dict[str, Any]:
    """Store 0 feeds stores 1..*fan* directly."""
    stores = [
        {"name": f"A.DS{i:03d}", "kind": "dataset", "in": 0, "out": 0}
        for i in range(fan + 1)
    ]
    edges = []
    for i in range(1, fan + 1):
        edges.append({"s": 0, "t": i, "p": f"P{i}", "j": f"J{i}", "v": "batch_program"})
        stores[0]["out"] += 1
        stores[i]["in"] += 1
    return {
        "files": [],
        "links": [],
        "nodes": [],
        "routes": [],
        "lineage": {"stores": stores, "edges": edges},
    }


def _lineage(graph: dict[str, Any], focus: str | None, moves: list[list[Any]]) -> Any:
    source = (UI / "97-lineage.js").read_text("utf-8")
    script = (
        _page_globals(graph)
        + PAGER
        + source
        + FAKE_DOM
        + """
const shot = () => {
  const html = main.querySelector('#zl-lin-body').innerHTML;
  return { picks: (html.match(/<tr style="cursor:pointer" data-pick-store/g) || []).length,
    centers: (html.match(/<span class="zl-lin-hop">/g) || []).length,
    cards: (html.match(/class="zl-lin-node"/g) || []).length,
    chips: (html.match(/class="zl-lin-chip[" ]/g) || []).length,
    options: (main.innerHTML.match(/<option value="A\\./g) || []).length,
    text: html.replace(/\\s+/g, ' ') };
};
if (FOCUS) window.ZL_OPEN_LINEAGE(FOCUS);
window.ZL_EXTRA_VIEWS.lineage(main, api);
const out = [shot()];
for (const [id, n] of MOVES) { pagers[id](n); out.push(shot()); }
process.stdout.write(JSON.stringify(out));
""".replace("FOCUS", json.dumps(focus)).replace("MOVES", json.dumps(moves))
    )
    return _run(script)


def test_lineage_store_list_comes_a_page_at_a_time() -> None:
    first, last = _lineage(_lineage_graph(120), None, [["zl-lin-browse-pager", 3]])
    assert first["picks"] == 50 and "1–50 of 121 stores" in first["text"]
    assert last["picks"] == 21 and "101–121 of 121 stores" in last["text"]
    # the picker offers the best matches, not every store
    assert first["options"] == 100


def test_lineage_tables_diagram_and_chips_stay_small() -> None:
    first, second = _lineage(_lineage_graph(120), "A.DS000", [["zl-lin-down-pager", 2]])
    assert first["centers"] == 50
    assert "1–50 of 120 relations" in first["text"]
    # 30 cards in the downstream column, the selected store, and a note
    assert first["cards"] == 31
    assert "+90 more stores: see the table below" in first["text"]
    assert "90 stores left out of the diagram" in first["text"]
    # 40 program chips and 40 job chips, then a count
    assert first["chips"] == 80 and "+80 more in the tables below" in first["text"]
    assert second["centers"] == 50 and "51–100 of 120 relations" in second["text"]


def test_a_delayed_search_is_dropped_once_its_box_is_gone() -> None:
    """A view drawn again while the typing timer waits has a new search box;
    the old box's timer must not filter (CodeRabbit on PR 186)."""
    out = _run(
        "const boxes = {};\n"
        "const box = (id) => (boxes[id] = boxes[id] || { value: '', isConnected: "
        "true, hidden: false, handlers: {}, addEventListener(ev, fn) "
        "{ this.handlers[ev] = fn; }, focus() {} });\n"
        "globalThis.document = { getElementById: box };\n"
        + _shell_function("bindSearchBox")
        + """
const seen = [];
bindSearchBox('q', (v) => seen.push(v), 20);
const input = boxes.q;
input.value = 'AB'; input.handlers.input();
input.value = 'ABC'; input.handlers.input();
setTimeout(() => {
  input.value = 'X'; input.handlers.input();
  input.isConnected = false;  // the view is drawn again
  setTimeout(() => process.stdout.write(JSON.stringify(seen)), 60);
}, 60);
"""
    )
    assert out == ["ABC"]
