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
  getElementById: (id) => appended.find((el) => el.id === id && !el.removed) || null };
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
const first = window.ZL_LEAVE_FULL_SCREEN();
const again = window.ZL_LEAVE_FULL_SCREEN();
shots.push([!!overlay(), body().includes('zl-lin-canvas-card"'), first, again]);
process.stdout.write(JSON.stringify(shots));
""",
    )
    assert out[0] == [False, True]
    assert out[1] == [True, True, True]
    assert int(out[2]) <= 100
    # Esc closes it once; with nothing open the shell keeps Esc for itself
    assert out[3] == [False, True, True, False]


def test_the_shell_key_guard_hands_esc_to_full_screen_first() -> None:
    """CodeRabbit on PR 196: the shell's capture-phase guard stops Esc before
    a view's own listener, so the guard asks the view first."""
    shell = (UI / "95-stitch-shell.js").read_text("utf-8")
    guard = shell.index("window.addEventListener('keydown', (e) => {")
    ask = shell.index("window.ZL_LEAVE_FULL_SCREEN?.()", guard)
    assert ask < shell.index("const isMapHotkey", guard)


def test_one_step_name_in_two_job_files_is_two_boxes() -> None:
    """CodeRabbit on PR 196: the job files tell two steps of one name apart."""
    one = {**_edge(0, 1, "PGM", "JOB", "S1"), "jf": "f:a/JOB.jcl"}
    two = {**_edge(0, 2, "PGM", "JOB", "S1"), "jf": "f:b/JOB.jcl"}
    graph = {
        "lineage": {
            "stores": [_store("IN"), _store("OUT.B"), _store("OUT.C")],
            "edges": [one, two],
        }
    }
    out = _run(
        graph,
        "IN",
        "process.stdout.write(JSON.stringify("
        '(body().match(/class="zl-lin-proc"/g) || []).length));',
    )
    assert out == 2


def test_a_store_cut_from_a_full_column_is_drawn_in_another() -> None:
    """CodeRabbit on PR 196: 31 stores feed A; the 31st (S30) is left out of
    the full upstream column but A also writes it, so it is drawn downstream
    and counted nowhere as left out."""
    stores = [_store("A")] + [_store(f"S{i:02d}") for i in range(31)]
    edges = [_edge(i, 0, f"P{i}", "J", "S") for i in range(1, 32)]
    edges.append(_edge(0, 31, "PW", "JW", "S"))
    graph = {"lineage": {"stores": stores, "edges": edges}}
    out = _run(
        graph,
        "A",
        "process.stdout.write(JSON.stringify([body().includes('data-node-idx=\"31\"'),"
        " body().includes('more store')]));",
    )
    assert out == [True, False]


def test_opening_a_program_from_full_screen_leaves_full_screen() -> None:
    """CodeRabbit on PR 196: the map would open under the layer."""
    edge = {**_edge(0, 1, "P1", "J1", "S1"), "pf": "f:P1.cbl"}
    graph = {"lineage": {"stores": [_store("A"), _store("B")], "edges": [edge]}}
    out = _run(
        graph,
        "A",
        """
const opened = [];
api.openInMap = (ref) => opened.push([ref, !!document.getElementById('zl-lin-overlay')]);
main.querySelector('#zl-lin-full').handlers.click();
// the redrawn view hands out its links through querySelectorAll
const link = makeEl('link'); link.dataset.openRef = 'f:P1.cbl';
const overlay = document.getElementById('zl-lin-overlay');
overlay.querySelectorAll = (sel) => (sel === '[data-open-ref]' ? [link] : []);
main.querySelector('#zl-lin-zfit').handlers.click();
link.handlers.click();
process.stdout.write(JSON.stringify(opened));
""",
    )
    assert out == [["f:P1.cbl", False]]


def test_the_inline_diagram_keeps_its_scroll_when_drawn_again() -> None:
    """CodeRabbit on PR 196: a click or zoom redraw kept the scroll only in
    full screen."""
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
// the view hands its scroll box out under the body and under main alike
const scroll = main.querySelector('#zl-lin-body').querySelector('.zl-lin-scroll');
els.set('.zl-lin-scroll', scroll);
scroll.scrollLeft = 640; scroll.scrollTop = 120;
// drawing the page again puts a new scroll box in place of the old one
let html = '';
Object.defineProperty(main, 'innerHTML', { get: () => html,
  set(v) { html = v; els.set('.zl-lin-scroll', makeEl('.zl-lin-scroll')); } });
main.querySelector('#zl-lin-zin').handlers.click();
const now = els.get('.zl-lin-scroll');
process.stdout.write(JSON.stringify([now !== scroll, now.scrollLeft, now.scrollTop]));
""",
    )
    assert out == [True, 640, 120]


def test_leaving_the_view_takes_the_full_screen_layer_down() -> None:
    """CodeRabbit on PR 196: the shell's setView (a link, the sidebar, Back)
    must not leave the layer over the next view."""
    shell = (UI / "95-stitch-shell.js").read_text("utf-8")
    start = shell.index("  function setView(view, opts = {}) {")
    assert "window.ZL_DROP_FULL_SCREEN?.(view);" in shell[start : start + 600]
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
const layer = () => !!document.getElementById('zl-lin-overlay');
main.querySelector('#zl-lin-full').handlers.click();
const seen = [layer()];
window.ZL_DROP_FULL_SCREEN('lineage');  // drawn again in place: kept
seen.push(layer());
window.ZL_DROP_FULL_SCREEN('map');
seen.push(layer(), window.ZL_LEAVE_FULL_SCREEN());
process.stdout.write(JSON.stringify(seen));
""",
    )
    assert out == [True, True, False, False]


def test_going_back_to_the_store_list_from_full_screen_drops_the_layer() -> None:
    """CodeRabbit on PR 196: All stores, reached by keyboard behind the
    layer, drew the list and left the layer (and its stale buttons) up."""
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
const layer = () => !!document.getElementById('zl-lin-overlay');
main.querySelector('#zl-lin-full').handlers.click();
const seen = [layer()];
main.querySelector('#zl-lin-browse').handlers.click();
seen.push(layer(), body().includes('data-pick-store'), window.ZL_LEAVE_FULL_SCREEN());
process.stdout.write(JSON.stringify(seen));
""",
    )
    assert out == [True, False, True, False]
