"""Tests for floorplan data lineage (``lineage.py``, ``graph.lineage``,
``lu floorplan query ... lineage``, ``GET /api/lineage``, and
``ui/97-lineage.js``)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from lucille.scan.api import (
    STORE_DATASET,
    STORE_DB2,
    STORE_IMS_SEGMENT,
    STORE_VSAM,
    scan_repository,
)
from lucille.workspace.floorplan import page, serve
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.lineage import build_lineage, lineage_of
from lucille.workspace.floorplan.query import GraphQuery
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    load_scan,
)

PROG_A = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROGA.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F  ASSIGN TO INDD.
           SELECT OUT-F ASSIGN TO OUTDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS OUT-K.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC PIC X(80).
       FD  OUT-F.
       01  OUT-REC.
           05 OUT-K PIC X(10).
           05 OUT-V PIC X(70).
       WORKING-STORAGE SECTION.
       01  GU-FUNC  PIC X(4) VALUE 'GU  '.
       01  SSA-CUST PIC X(9) VALUE 'CUSTSEG '.
       01  PCB-1    PIC X(10).
       01  IO-1     PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT IN-F
           OPEN OUTPUT OUT-F
           READ IN-F
           CALL 'CBLTDLI' USING GU-FUNC PCB-1 IO-1 SSA-CUST
           WRITE OUT-REC
           EXEC SQL
             INSERT INTO APP.SUMMARY (K) VALUES (:WS-K)
           END-EXEC
           CLOSE IN-F OUT-F
           GOBACK.
"""

JOB_A = """\
//JOBA     JOB (A),'FLOW'
//S1       EXEC PGM=SORT
//SORTIN   DD DSN=APP.RAW.DATA,DISP=SHR
//SORTOUT  DD DSN=APP.STAGE.DATA,DISP=(NEW,CATLG,DELETE)
//S2       EXEC PGM=PROGA
//INDD     DD DSN=APP.STAGE.DATA,DISP=SHR
//OUTDD    DD DSN=APP.MASTER.VSAM.KSDS,DISP=SHR
"""

DBD_A = """\
         DBD   NAME=CUSTDBD,ACCESS=HDAM
         SEGM  NAME=CUSTSEG,BYTES=80
         DBDGEN
         END
"""


def _build_map(tmp_path: Path) -> tuple[Path, dict[str, object]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "PROGA.cbl").write_text(PROG_A, encoding="utf-8")
    (repo / "JOBA.jcl").write_text(JOB_A, encoding="utf-8")
    (repo / "CUSTDBD.dbd").write_text(DBD_A, encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_repository(repo, db)
    scan = load_scan(db)
    assert scan.version == 13
    assert len(scan.data_relations) > 0
    graph = build_graph(scan, repo)
    out_dir = tmp_path / "map"
    out_dir.mkdir()
    (out_dir / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    return out_dir, graph


def test_graph_lineage_and_query(tmp_path: Path) -> None:
    out_dir, graph = _build_map(tmp_path)
    lin = graph["lineage"]
    assert isinstance(lin, dict)
    stores = {s["name"]: s for s in lin["stores"]}
    assert stores["APP.RAW.DATA"]["kind"] == STORE_DATASET
    assert stores["APP.STAGE.DATA"]["kind"] == STORE_DATASET
    assert stores["APP.MASTER.VSAM.KSDS"]["kind"] == STORE_VSAM
    assert stores["APP.SUMMARY"]["kind"] == STORE_DB2
    assert stores["CUSTSEG"]["kind"] == STORE_IMS_SEGMENT
    assert stores["CUSTSEG"].get("dbd") == "CUSTDBD"

    # Multi-hop lineage_of
    res = lineage_of(graph, "APP.MASTER.VSAM.KSDS")
    assert res["store"]["name"] == "APP.MASTER.VSAM.KSDS"
    preds = {p["name"]: p["depth"] for p in res["predecessors"]}
    assert preds["APP.STAGE.DATA"] == 1
    assert preds["CUSTSEG"] == 1
    assert preds["APP.RAW.DATA"] == 2
    assert "PROGA" in res["programs"]
    assert "SORT" in res["programs"]
    assert "JOBA" in res["jobs"]

    # Direction filter
    down_only = lineage_of(graph, "APP.RAW.DATA", direction="downstream", max_depth=1)
    assert down_only["predecessors"] == []
    assert [s["name"] for s in down_only["successors"]] == ["APP.STAGE.DATA"]

    # Lookup by s:<index> and error on unknown
    idx = next(i for i, s in enumerate(lin["stores"]) if s["name"] == "APP.SUMMARY")
    assert lineage_of(graph, f"s:{idx}")["store"]["name"] == "APP.SUMMARY"
    assert "error" in lineage_of(graph, "DOES.NOT.EXIST")
    assert "error" in lineage_of(graph, "   ")

    # GraphQuery and CLI `lu floorplan query <map> lineage <store>`
    q_res = GraphQuery(graph).run("lineage", ["APP.MASTER.VSAM.KSDS"])
    assert q_res["store"]["name"] == "APP.MASTER.VSAM.KSDS"

    assert main(["query", str(out_dir), "lineage", "APP.MASTER.VSAM.KSDS"]) == 0


def test_lineage_fallback_on_synthetic_scan_without_stored_relations() -> None:
    files = [
        ScanFile(1, "j/J1.jcl", "jcl", "job", "J1", "ok"),
        ScanFile(2, "c/P1.cbl", "cobol", "program", "P1", "ok"),
    ]
    links = [
        ScanLink(
            1,
            "J1",
            "executes",
            "P1",
            "program",
            2,
            "resolved",
            2,
            {"step": "S1"},
            "job",
        ),
        ScanLink(
            1,
            "J1",
            "depends_on_dataset",
            "IN.FILE",
            "dataset",
            None,
            "external",
            3,
            {"step": "S1", "ddname": "INDD", "disp": "SHR"},
            "job",
        ),
        ScanLink(
            1,
            "J1",
            "creates_dataset",
            "OUT.FILE",
            "dataset",
            None,
            "external",
            4,
            {"step": "S1", "ddname": "OUTDD", "disp": "NEW,CATLG"},
            "job",
        ),
    ]
    scan = ScanData("", "", files, links, version=11)
    built = build_lineage({"nodes": [], "files": [], "crud": {"stores": []}}, scan)
    assert len(built["edges"]) == 1
    s = built["stores"][built["edges"][0]["s"]]
    t = built["stores"][built["edges"][0]["t"]]
    assert (s["name"], t["name"]) == ("IN.FILE", "OUT.FILE")


def test_rendered_page_includes_lineage_ui_and_nav(tmp_path: Path) -> None:
    _, graph = _build_map(tmp_path)
    html = page.render_page(graph)
    assert "ui/97-lineage/10-graph.js" in html
    assert "ui/97-lineage/40-view.js" in html
    assert 'data-view="lineage"' in html
    assert "ZL_OPEN_LINEAGE" in html
    assert "APP.MASTER.VSAM.KSDS" in html


def test_server_api_lineage_endpoint(tmp_path: Path) -> None:
    out_dir, _ = _build_map(tmp_path)
    repo = tmp_path / "repo"
    state = serve.MapServer(repo, out_dir, None)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        headers = {"x-floorplan-token": state.token}
        # All stores
        req = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/api/lineage", headers=headers
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            all_data = json.loads(resp.read().decode())
        assert len(all_data["stores"]) >= 4
        assert len(all_data["edges"]) >= 3

        # Specific store
        req2 = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/api/lineage?store=APP.MASTER.VSAM.KSDS&direction=upstream&depth=2",
            headers=headers,
        )
        with urllib.request.urlopen(req2, timeout=5) as resp2:
            one = json.loads(resp2.read().decode())
        assert one["store"]["name"] == "APP.MASTER.VSAM.KSDS"
        assert one["successors"] == []
        assert any(p["name"] == "APP.RAW.DATA" for p in one["predecessors"])

        # Unknown store returns 404
        req3 = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/api/lineage?store=NO.SUCH.STORE",
            headers=headers,
        )
        try:
            urllib.request.urlopen(req3, timeout=5)
            raise AssertionError("expected 404 for unknown store")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


def test_lineage_ambiguous_store_and_standalone_dataset_crud_stores() -> None:
    graph = {
        "nodes": [
            {"id": "ext.datasets.shared", "dataset": "SHARED.NAME"},
        ],
        "files": [],
        "datasets": [
            {"name": "STANDALONE.VSAM.FILE", "cics_files": ["STFILE"]},
            {"name": "STANDALONE.SEQ.FILE"},
        ],
        "crud": {
            "stores": [
                {
                    "name": "SHARED.NAME",
                    "kind": "dataset",
                    "ref": "n:ext.datasets.shared",
                },
                {"name": "SHARED.NAME", "kind": "table", "ref": "n:ext.db2.shared"},
                {
                    "name": "STANDALONE.SEG",
                    "kind": "ims_segment",
                    "ref": "n:ext.ims.seg",
                },
            ]
        },
    }
    scan = ScanData("", "", [], [], version=12)
    built = build_lineage(graph, scan)
    graph["lineage"] = built
    by_key = {(s["name"], s["kind"]): s for s in built["stores"]}
    assert ("STANDALONE.VSAM.FILE", STORE_VSAM) in by_key
    assert by_key[("STANDALONE.VSAM.FILE", STORE_VSAM)]["cics_files"] == ["STFILE"]
    assert ("STANDALONE.SEQ.FILE", STORE_DATASET) in by_key
    assert ("STANDALONE.SEG", STORE_IMS_SEGMENT) in by_key
    assert ("SHARED.NAME", STORE_DATASET) in by_key
    assert ("SHARED.NAME", STORE_DB2) in by_key

    # Ambiguous name returns a helpful error naming s:<index>
    ambig = lineage_of(graph, "SHARED.NAME")
    assert "error" in ambig
    assert "more than one store" in ambig["error"]
    # Picking by map ref disambiguates
    picked = lineage_of(graph, "n:ext.db2.shared")
    assert picked["store"]["kind"] == STORE_DB2


def test_lineage_ui_round3_cycle_escape_and_overlay_focus() -> None:
    """Verify Round 3 & P1-3 lineage UI fixes: two-pass cycle wires before pills,
    Escape/empty-input browse restore, and #zl-lin-overlay dialog ARIA, Tab trap,
    and focus restore on SVG node/edge/table-link activation."""
    import shutil
    import subprocess

    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    node = shutil.which("node")
    if node is None:
        return
    source = load_ui_bundle("97-lineage")
    script = (
        """
const assert = require('assert');
const graph = {
  lineage: {
    stores: [
      { name: 'ALPHA.DS', kind: 'dataset', in: 1, out: 1 },
      { name: 'BETA.DS', kind: 'dataset', in: 1, out: 1 },
      { name: 'GAMMA.DS', kind: 'dataset', in: 1, out: 1 },
    ],
    edges: [
      { s: 1, t: 0, p: 'P1', j: 'J1', st: 'S1', v: 'batch_program' },
      { s: 0, t: 2, p: 'P2', j: 'J2', st: 'S2', v: 'batch_program' },
      { s: 2, t: 1, p: 'P3', j: 'J3', st: 'S3', v: 'batch_program' },
    ],
  },
};
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

function makeNode(tag, attrs = {}, owner = null) {
  const listeners = {};
  const classes = new Set(String(attrs.class || '').split(/\\s+/).filter(Boolean));
  const dataset = {};
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith('data-')) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      dataset[camel] = v;
    }
  }
  const el = {
    tagName: tag.toUpperCase(),
    id: attrs.id || '',
    attrs: { ...attrs },
    dataset,
    owner,
    value: attrs.value || '',
    hidden: 'hidden' in attrs,
    disabled: 'disabled' in attrs,
    isConnected: true,
    scrollLeft: 0,
    scrollTop: 0,
    clientWidth: 800,
    clientHeight: 400,
    _children: [],
    _innerHTML: '',
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
      toggle(c, on) { if (on) classes.add(c); else classes.delete(c); },
    },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === 'id') this.id = String(v);
    },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    removeEventListener(ev, fn) { listeners[ev] = (listeners[ev] || []).filter((x) => x !== fn); },
    fire(ev, e = {}) { (listeners[ev] || []).forEach((fn) => fn(e)); },
    focus() { document.activeElement = this; },
    scrollIntoView() {},
    remove() { this.removed = true; this.isConnected = false; },
    contains(target) { return !!target && (target === this || this._children.includes(target) || target.owner === this); },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const matchOne = (n, part) => {
        if (part.startsWith('#')) return n.id === part.slice(1);
        if (part === '.zl-lin-scroll') return n.classList.contains('zl-lin-scroll');
        if (part === '.zl-lin-edge-g.back[data-edge-pair]') return n.classList.contains('zl-lin-edge-g') && n.classList.contains('back') && 'edgePair' in n.dataset;
        if (part === '[data-node-idx]') return 'nodeIdx' in n.dataset;
        if (part === '[data-edge-pair]') return 'edgePair' in n.dataset;
        if (part === '[data-center-idx]') return 'centerIdx' in n.dataset;
        if (part === '[data-pick-store]') return 'pickStore' in n.dataset;
        if (part === '[data-lin-kind]') return 'linKind' in n.dataset;
        if (part === '[data-lin-dir]') return 'linDir' in n.dataset;
        if (part === '[data-chip-toggle]') return 'chipToggle' in n.dataset;
        if (part === '[data-trail-i]') return 'trailI' in n.dataset;
        if (part === '[data-open-ref]') return 'openRef' in n.dataset;
        if (part.startsWith('[data-edge-pair="')) {
          const wantTab = part.endsWith('[tabindex="0"]');
          const raw = part.slice('[data-edge-pair="'.length, wantTab ? -'"][tabindex="0"]'.length : -'"]'.length).replace(/\\\\(.)/g, '$1');
          return n.dataset.edgePair === raw && (!wantTab || n.getAttribute('tabindex') === '0');
        }
        if (part.startsWith('[data-node-idx="')) {
          const raw = part.slice('[data-node-idx="'.length, -'"]'.length);
          return n.dataset.nodeIdx === raw;
        }
        if (part.includes('button:not([disabled])')) {
          return (n.tagName === 'BUTTON' || n.getAttribute('tabindex') === '0') && !n.hidden && !n.disabled;
        }
        return false;
      };
      return this._children.filter((n) => sel.split(',').map((s) => s.trim()).some((p) => matchOne(n, p)));
    },
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return this._innerHTML; },
    set(html) {
      if (this.contains(document.activeElement)) document.activeElement = document.body;
      this._innerHTML = String(html);
      this._children = [];
      const tagRe = /<(div|button|input|select|g|tr|span|section)\\b([^>]*)>/g;
      let m;
      while ((m = tagRe.exec(this._innerHTML)) !== null) {
        const attrs = {};
        const attrRe = /([\\w-]+)(?:="([^"]*)")?/g;
        let am;
        while ((am = attrRe.exec(m[2])) !== null) {
          attrs[am[1]] = (am[2] || '').replace(/&quot;/g, '"').replace(/&gt;/g, '>').replace(/&lt;/g, '<').replace(/&amp;/g, '&');
        }
        if (attrs.id || attrs['data-node-idx'] || attrs['data-edge-pair'] || attrs['data-center-idx']
            || attrs['data-pick-store'] || attrs['data-lin-kind'] || attrs['data-lin-dir']
            || (attrs.class || '').includes('zl-lin-scroll') || m[1] === 'button') {
          this._children.push(makeNode(m[1], attrs, this));
        }
      }
    },
  });
  return el;
}

const appended = [];
const bodyEl = { tagName: 'BODY', appendChild(el) { appended.push(el); } };
globalThis.location = { hash: '' };
globalThis.document = {
  body: bodyEl,
  activeElement: bodyEl,
  head: { appendChild() {} },
  createElement: (tag) => makeNode(tag),
  getElementById: (id) => appended.find((el) => el.id === id && !el.removed) || null,
};
globalThis.window = {
  Floorplan: { graph, h: esc, hk: esc, exists: () => true },
};
"""
        + source
        + """
const main = makeNode('main');
const api = {
  pageOf: (total, page, size) => ({ page: 1, pages: Math.max(1, Math.ceil(total / size)), start: 0, end: Math.min(total, size) }),
  pagerHtml: () => '',
  bindPager: () => {},
  openInMap: () => {},
};
// 1. Escape / empty-input browse restore (inputType undefined clears filter immediately).
window.ZL_EXTRA_VIEWS.lineage(main, api);
const linInput = main.querySelector('#zl-lin-input');
const linBody = main.querySelector('#zl-lin-body');
linInput.value = 'BETA';
linInput.fire('input', { inputType: undefined });
assert(linBody.innerHTML.includes('BETA.DS') && !linBody.innerHTML.includes('ALPHA.DS'));
linInput.value = '';
linInput.fire('input', { inputType: undefined });
assert(linBody.innerHTML.includes('ALPHA.DS') && linBody.innerHTML.includes('BETA.DS'));

// 2. Two-pass cycle SVG: wires strictly precede pills, wire has no tabindex, pill has tabindex="0", hover syncs.
window.ZL_OPEN_LINEAGE('ALPHA.DS');
window.ZL_EXTRA_VIEWS.lineage(main, api);
const svgHtml = main.querySelector('#zl-lin-body').innerHTML;
const wirePos = svgHtml.indexOf('<g class="zl-lin-back-wires">');
const pillPos = svgHtml.indexOf('<g class="zl-lin-back-pills">');
assert(wirePos > 0 && pillPos > wirePos, 'cycle wires must render before pills');
const backEls = main.querySelector('#zl-lin-body').querySelectorAll('.zl-lin-edge-g.back[data-edge-pair]');
assert.strictEqual(backEls.length, 2);
assert.strictEqual(backEls[0].getAttribute('tabindex'), null);
assert.strictEqual(backEls[1].getAttribute('tabindex'), '0');
backEls[0].fire('mouseenter');
assert(backEls[0].classList.contains('hovered') && backEls[1].classList.contains('hovered'));
backEls[0].fire('mouseleave');
assert(!backEls[0].classList.contains('hovered') && !backEls[1].classList.contains('hovered'));

// 3. Full-screen #zl-lin-overlay dialog ARIA, Tab trap, and P1-3 focus restore.
main.querySelector('#zl-lin-body').querySelector('#zl-lin-full').fire('click');
const overlay = document.getElementById('zl-lin-overlay');
assert(overlay, 'overlay created');
assert.strictEqual(overlay.getAttribute('role'), 'dialog');
assert.strictEqual(overlay.getAttribute('aria-modal'), 'true');
assert.strictEqual(overlay.getAttribute('aria-label'), 'Data Lineage Diagram');
assert.strictEqual(document.activeElement.id, 'zl-lin-full');

// 3a. Tab trap wraps last -> first and Shift+Tab wraps first -> last.
const focusables = overlay.querySelectorAll('button:not([disabled])');
assert(focusables.length >= 2);
document.activeElement = focusables[focusables.length - 1];
let prevented = false;
overlay.fire('keydown', { key: 'Tab', shiftKey: false, preventDefault() { prevented = true; } });
assert(prevented && document.activeElement === focusables[0]);
prevented = false;
overlay.fire('keydown', { key: 'Tab', shiftKey: true, preventDefault() { prevented = true; } });
assert(prevented && document.activeElement === focusables[focusables.length - 1]);

// 3b. Activating a cycle edge pill inside overlay restores focus to the focusable pill (not body or wire).
const cyclePill = overlay.querySelectorAll('.zl-lin-edge-g.back[data-edge-pair]').find((e) => e.getAttribute('tabindex') === '0');
assert(cyclePill);
const cyclePair = cyclePill.dataset.edgePair;
cyclePill.focus();
cyclePill.fire('click');
assert(overlay.contains(document.activeElement), 'focus stayed in overlay after edge activation');
assert.strictEqual(document.activeElement.dataset.edgePair, cyclePair);
assert.strictEqual(document.activeElement.getAttribute('tabindex'), '0');

// 3c. Activating a step edge opens the edge-detail table; activating a [data-center-idx] link restores focus to #zl-lin-full.
const stepEdge = overlay.querySelectorAll('[data-edge-pair]').find((e) => !e.classList.contains('back'));
assert(stepEdge);
stepEdge.focus();
stepEdge.fire('click');
const centerLink = overlay.querySelectorAll('[data-center-idx]')[0];
assert(centerLink, 'edge detail table center link rendered');
centerLink.focus();
centerLink.fire('click');
assert(overlay.contains(document.activeElement), 'focus stayed in overlay after table link activation');
assert.strictEqual(document.activeElement.id, 'zl-lin-full');

// 3d. Activating an SVG node inside overlay re-centers and restores focus to matching [data-node-idx].
const otherNode = overlay.querySelectorAll('[data-node-idx]').find((n) => n.dataset.nodeIdx !== '0');
assert(otherNode);
const targetIdx = otherNode.dataset.nodeIdx;
otherNode.focus();
otherNode.fire('click');
assert(overlay.contains(document.activeElement), 'focus stayed in overlay after SVG node activation');
assert.strictEqual(document.activeElement.dataset.nodeIdx, targetIdx);
"""
    )
    subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
