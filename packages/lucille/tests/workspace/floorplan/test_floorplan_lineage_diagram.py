"""The Data Lineage diagram (issue 194): files and tables are boxes, the
program and job step that move data between them are boxes of their own, and
the diagram opens full screen."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import page

UI = Path(page.__file__).parent / "ui"


def _store(name: str) -> dict[str, Any]:
    return {"name": name, "kind": "dataset", "in": 0, "out": 0}


def _edge(s: int, t: int, p: str, j: str, st: str) -> dict[str, Any]:
    return {"s": s, "t": t, "p": p, "j": j, "st": st, "v": "batch_program"}


# a small DOM: elements keep their handlers, so a test can press a button
DOM = """
const els = new Map();
const makeEl = (id) => ({ id, innerHTML: '', dataset: {}, value: '', handlers: {},
  isConnected: true, scrollLeft: 0, scrollTop: 0, clientWidth: 800, clientHeight: 400,
  classList: { add() {}, remove() {} },
  addEventListener(ev, fn) { this.handlers[ev] = fn; },
  querySelectorAll() { return []; }, focus() {}, scrollIntoView() {}, remove() { this.removed = true; },
  querySelector(sel) { if (!els.has(sel)) els.set(sel, makeEl(sel)); return els.get(sel); } });
const appended = [];
globalThis.location = { hash: '' };
globalThis.document = { createElement: () => makeEl('new'), head: { appendChild() {} },
  body: { appendChild(el) { appended.push(el); } },
  getElementById: (id) => appended.find((el) => el.id === id && !el.removed) || null,
  addEventListener(ev, fn) { if (ev === 'keydown') globalThis.__keys = fn; } };
"""


def _run(graph: dict[str, Any], focus: str, script: str) -> Any:
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node here")
    source = (UI / "97-lineage.js").read_text("utf-8")
    shell = (UI / "95-stitch-shell.js").read_text("utf-8")
    pager = ""
    for name in ("pageOf", "pagerHtml"):
        start = shell.index(f"  function {name}(")
        pager += shell[start : shell.index("\n  }\n", start) + 4]
    program = (
        DOM + f"const fp = {{ graph: {json.dumps(graph)}, h: (s) => String(s), "
        "hk: (s) => String(s), exists: () => true };\n"
        "globalThis.window = { Floorplan: new Proxy(fp, "
        "{ get: (t, k) => (k in t ? t[k] : () => {}) }) };\n"
        "const h = (s) => String(s); const hk = (s) => String(s);\n"
        + pager
        + source
        + """
const main = makeEl('main');
const api = { pageOf, pagerHtml, bindPager() {}, openInMap() {} };
window.ZL_OPEN_LINEAGE(FOCUS);
window.ZL_EXTRA_VIEWS.lineage(main, api);
const body = () => main.querySelector('#zl-lin-body').innerHTML;
""".replace("FOCUS", json.dumps(focus))
        + script
    )
    done = subprocess.run(
        [node, "-"], input=program, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def test_each_job_step_between_stores_is_a_box_with_its_program_and_job() -> None:
    graph = {
        "lineage": {
            "stores": [
                _store("IN.A"),
                _store("OUT.B"),
                _store("OUT.C"),
                _store("OUT.D"),
            ],
            "edges": [
                # one step writes two files: one box, two wires out
                _edge(0, 1, "PGMONE", "JOBX", "STEP1"),
                _edge(0, 2, "PGMONE", "JOBX", "STEP1"),
                _edge(0, 3, "PGMTWO", "JOBY", "STEP9"),
            ],
        }
    }
    out = _run(
        graph,
        "IN.A",
        "process.stdout.write(JSON.stringify({ html: body(),"
        ' boxes: (body().match(/class="zl-lin-proc"/g) || []).length,'
        ' stores: (body().match(/class="zl-lin-node"/g) || []).length }));',
    )
    assert out["boxes"] == 2 and out["stores"] == 4
    assert ">PGMONE</text>" in out["html"] and "JOB JOBX · STEP1" in out["html"]
    assert ">PGMTWO</text>" in out["html"] and "JOB JOBY · STEP9" in out["html"]
    assert "JOB JOBX · STEP1 · 2 links" in out["html"]


def test_a_long_name_is_shown_whole_on_two_lines() -> None:
    name = "AWS.M2.CARDDEMO.CARDXREF.VSAM.KSDS"
    graph = {"lineage": {"stores": [_store(name)], "edges": []}}
    out = _run(graph, name, "process.stdout.write(JSON.stringify(body()));")
    assert ">AWS.M2.CARDDEMO.CARDXREF.VSAM.</text>" in out
    assert ">KSDS</text>" in out


def test_a_store_up_and_downstream_is_drawn_once() -> None:
    # X -> A -> Y -> X: X is a predecessor and a successor of A
    graph = {
        "lineage": {
            "stores": [_store("A"), _store("X"), _store("Y")],
            "edges": [
                _edge(1, 0, "P1", "J1", "S1"),
                _edge(0, 2, "P2", "J2", "S1"),
                _edge(2, 1, "P3", "J3", "S1"),
            ],
        }
    }
    out = _run(
        graph,
        "A",
        "process.stdout.write(JSON.stringify("
        '(body().match(/data-node-idx="1"/g) || []).length));',
    )
    assert out == 1


def test_the_diagram_opens_full_screen_over_the_page_and_esc_leaves() -> None:
    graph = {
        "lineage": {
            "stores": [_store("A"), _store("B")],
            "edges": [_edge(0, 1, "P1", "J1", "S1")],
        }
    }
    out = _run(
        graph,
        "A",
        """
const shots = [];
const overlay = () => document.getElementById('zl-lin-overlay');
shots.push([!!overlay(), body().includes('zl-lin-canvas-card')]);
main.querySelector('#zl-lin-full').handlers.click();
shots.push([!!overlay(), overlay() && overlay().innerHTML.includes('zl-lin-canvas-card full'),
  body().includes('shown full screen')]);
// Fit zooms out so the whole diagram fits the box
main.querySelector('#zl-lin-zwhole').handlers.click();
shots.push(overlay().innerHTML.match(/(\\d+)%<\\/span>/)[1]);
// Esc leaves full screen
globalThis.__keys({ key: 'Escape' });
shots.push([!!overlay(), body().includes('zl-lin-canvas-card"')]);
process.stdout.write(JSON.stringify(shots));
""",
    )
    assert out[0] == [False, True]
    assert out[1] == [True, True, True]
    assert int(out[2]) <= 100
    assert out[3] == [False, True]
