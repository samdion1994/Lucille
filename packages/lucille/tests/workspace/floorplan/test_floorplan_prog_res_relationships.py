"""Tests for Program Detail & Resource Detail bidirectional relationships:
- 32-view-programs.js: Domain badge, Neighborhood/Find Path actions, Entry Points
  reaching this member, 1-hop visual mini-neighborhood SVG, Called By, Included By
  (copybooks), clickable Data Accessed -> Resource Detail & Lineage, empty state.
- 33-view-resources.js: Impact / CRUD / Neighborhood cross-links, custom back
  navigation, Programs & Jobs rows drilling into Program Detail + inline Map button.
- Isolated fallback behavior (without 05-relationships.js) AND full integration
  with 05-relationships.js.
- Strict CSP compliance and syntax validity.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any

import pytest

from lucille.workspace.floorplan.page import LUCILLE_UI
from tests.workspace.floorplan.test_floorplan_platform_ui import _MINI_DOM_JS

SHELL_DIR = LUCILLE_UI / "95-shell"
TARGET_JS_FILES = [
    SHELL_DIR / "32-view-programs.js",
    SHELL_DIR / "33-view-resources.js",
]

_INLINE_HANDLER_RE = re.compile(
    r"\bon(?:click|change|input|submit|keydown|keyup|keypress|mouseover|mouseout|focus|blur|load|error)\s*=",
    re.IGNORECASE,
)


def _node_run(script: str) -> dict[str, Any]:
    """Execute *script* under Node.js via stdin and parse JSON stdout."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "-"],
        input=script,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=25,
    )
    assert proc.returncode == 0, (
        f"node failed ({proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    result: dict[str, Any] = json.loads(proc.stdout)
    return result


def test_prog_and_res_js_syntax_and_strict_csp() -> None:
    """Both edited shell JS modules pass node --check and have zero inline handlers."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for path in TARGET_JS_FILES:
        proc = subprocess.run(
            [node, "--check", str(path)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert proc.returncode == 0, f"node --check failed for {path}:\n{proc.stderr}"
        src = path.read_text(encoding="utf-8")
        hits = _INLINE_HANDLER_RE.findall(src)
        assert not hits, f"Inline event handler(s) found in {path.name}: {hits}"


def test_program_detail_inbound_relationships_and_cross_links_isolated() -> None:
    """32-view-programs.js works cleanly even without 05-relationships.js loaded."""
    ctx_js = (SHELL_DIR / "00-context.js").read_text(encoding="utf-8")
    progs_js = (SHELL_DIR / "32-view-programs.js").read_text(encoding="utf-8")
    res_js = (SHELL_DIR / "33-view-resources.js").read_text(encoding="utf-8")

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_js)};
const PROGS_SRC = {json.dumps(progs_js)};
const RES_SRC = {json.dumps(res_js)};

const {{ win, doc, main }} = createDomEnv();
const calls = {{
  openCode: [],
  openImpact: [],
  openCrud: [],
  openLineage: [],
  openNeighborhood: [],
  openConnections: [],
  openDomain: [],
  openTx: [],
  openBatch: [],
  mapRevealed: [],
  mapGone: [],
}};

win.FLOORPLAN_FEATURES = {{ codeViewer: true }};
win.FLOORPLAN_SERVER = {{ token: 'tok-rel', source: true }};
win.ZL_OPEN_CODE = (path, opts) => calls.openCode.push({{ path, line: opts?.line || 1, label: opts?.label || '' }});
win.ZL_OPEN_IMPACT = (t) => calls.openImpact.push(t);
win.ZL_OPEN_CRUD = (q) => calls.openCrud.push(q);
win.ZL_OPEN_LINEAGE = (n, k) => calls.openLineage.push({{ n, k: k || '' }});
win.ZL_OPEN_NEIGHBORHOOD = (id) => calls.openNeighborhood.push(id);
win.ZL_OPEN_CONNECTIONS = (id) => calls.openConnections.push(id);

win.Floorplan = {{
  h: escHtml,
  hk: escAttr,
  exists: (id) => id !== 'f:cbl/ORPHAN.cbl',
  reveal: (id) => calls.mapRevealed.push(id),
  go: (id) => calls.mapGone.push(id),
  graph: {{
    project: {{ name: 'OrderDemo' }},
    nodes: [
      {{ id: 'area.orders', label: 'Order <Processing>', summary: 'Order subsystem' }},
      {{ id: 'ext.datasets.ORDFILE', label: 'ORDFILE', dataset: 'ORDFILE' }},
    ],
    files: [
      {{ p: 'cbl/ORDMAIN.cbl', name: 'ORDMAIN', l: 'cobol', kind: 'program', d: 'Order entry screen driver', loc: 300, n: 'area.orders' }},
      {{ p: 'cbl/ORDSUB.cbl', name: 'ORDSUB', l: 'cobol', kind: 'program', d: 'Order validation subprogram', loc: 180, n: 'area.orders' }},
      {{ p: 'jcl/NIGHTLY.jcl', name: 'NIGHTLY', l: 'jcl', kind: 'job', d: 'Nightly order batch job', loc: 45, n: 'area.orders' }},
      {{ p: 'cpy/ORDREC.cpy', name: 'ORDREC', l: 'cobol', kind: 'copybook', d: 'Order record layout', loc: 60, n: 'area.orders' }},
      {{ p: 'cbl/ORPHAN.cbl', name: 'ORPHAN', l: 'cobol', kind: 'program', d: 'Standalone module', loc: 20 }},
    ],
    links: [
      {{ a: 'f:jcl/NIGHTLY.jcl', b: 'f:cbl/ORDSUB.cbl', k: 'call', lines: [18] }},
      {{ a: 'f:cbl/ORDMAIN.cbl', b: 'f:cbl/ORDSUB.cbl', k: 'call', via: 'LINK', lines: [42] }},
      {{ a: 'f:cbl/ORDMAIN.cbl', b: 'f:cpy/ORDREC.cpy', k: 'include', lines: [12] }},
      {{ a: 'f:cbl/ORDSUB.cbl', b: 'f:cpy/ORDREC.cpy', k: 'include', lines: [9] }},
    ],
    routes: [
      {{ m: 'TRAN', p: 'CC00', f: 'cbl/ORDMAIN.cbl', d: 'Order entry transaction' }},
    ],
    screens: [
      {{ id: 'scr.ord', name: 'Order Screen', url: 'CC00', file: 'cbl/ORDMAIN.cbl', description: 'Main order screen', tags: ['CICS', 'BMS'] }},
    ],
    flows: [
      {{
        id: 'job.NIGHTLY',
        title: 'Nightly Order Batch',
        about: 'jcl/NIGHTLY.jcl',
        steps: [{{ ref: 'f:jcl/NIGHTLY.jcl' }}, {{ ref: 'f:cbl/ORDSUB.cbl' }}],
      }},
    ],
    datasets: [
      {{
        name: 'ORDFILE',
        kind: 'VSAM',
        readers: ['cbl/ORDSUB.cbl'],
        writers: ['cbl/ORDMAIN.cbl'],
        layouts: [],
      }},
    ],
    devres: [],
    code: {{
      'cbl/ORDMAIN.cbl': {{
        calls: [['ORDSUB', [42], 'cbl/ORDSUB.cbl', 'LINK']],
        copies: [['ORDREC', [12], 'cpy/ORDREC.cpy']],
        data: [['ORDFILE', 'VSAM', 'write', [77]]],
      }},
      'cbl/ORDSUB.cbl': {{
        calls: [],
        copies: [['ORDREC', [9], 'cpy/ORDREC.cpy']],
        data: [['ORDFILE', 'VSAM', 'read', [31]], ['UNMATCHED_DS', 'VSAM', 'read', []]],
      }},
    }},
    crud: {{ members: [{{ ref: 'f:cbl/ORDSUB.cbl', name: 'ORDSUB' }}] }},
  }},
}};

eval(CTX_SRC);
win.ZL_SHELL.main = main;
win.ZL_SHELL.renderDomainDetail = (domId, ret, lbl) => calls.openDomain.push({{ domId, lbl }});
win.ZL_SHELL.renderTransactionDetail = (tx, ret, lbl) => calls.openTx.push({{ tx, lbl }});
win.ZL_SHELL.renderBatchDetail = (b, ret, lbl) => calls.openBatch.push({{ b, lbl }});
eval(PROGS_SRC);
eval(RES_SRC);

// 1. Render ORDSUB Program Detail (has Domain, Entry Points, Called By, Data Accessed, Copybooks)
win.ZL_SHELL.renderProgramDetail({{
  path: 'cbl/ORDSUB.cbl',
  name: 'ORDSUB',
  lang: 'COBOL',
  desc: 'Order validation subprogram',
  loc: 180,
}});

const subRawHtml = main._rawHtml;
const domainBtn = doc.getElementById('zl-prog-domain-badge');
const domainText = domainBtn ? domainBtn.textContent.trim() : '';
const domainEscapedSafe = !subRawHtml.includes('<Processing>') && subRawHtml.includes('Order &lt;Processing&gt;') && domainBtn.querySelectorAll('processing').length === 0;
domainBtn?.click();

doc.getElementById('zl-prog-neighborhood')?.click();
doc.getElementById('zl-prog-path')?.click();
doc.getElementById('zl-prog-impact')?.click();
doc.getElementById('zl-prog-crud')?.click();

// Entry points strip
const entriesEl = doc.getElementById('zl-prog-entries');
const entryChips = entriesEl ? entriesEl.querySelectorAll('.zl-prog-entry-chip').map((b) => b.textContent.trim()) : [];
entriesEl?.querySelector('[data-entry-kind="transaction"]')?.click();
entriesEl?.querySelector('[data-entry-kind="batch"]')?.click();

// Called By section
const callersEl = doc.getElementById('zl-prog-callers');
const callerRows = callersEl ? callersEl.querySelectorAll('.zl-prog-caller') : [];
const callerTargets = callerRows.map((r) => r.dataset.target);
const callerHtml = callersEl ? callersEl.innerHTML : '';
// Click line chip in Called By -> opens caller source at line 42
callersEl?.querySelector('[data-prog-line="42"]')?.click();

// Click Lineage button in Data Accessed (should NOT navigate to Resource Detail)
const dataLineageBtn = main.querySelector('[data-prog-data-lineage="ORDFILE"]');
dataLineageBtn?.click();
const stillOnProgAfterLineage = Boolean(doc.getElementById('zl-prog-callers'));

// Click Data Accessed row -> opens Resource Detail for ORDFILE, then Back returns to ORDSUB
const dataLinkRow = main.querySelector('.zl-prog-data-link');
dataLinkRow?.click();
const openedResourceTitle = main.querySelector('h1')?.textContent?.trim() || '';
const resBackLabel = doc.getElementById('zl-res-back')?.textContent?.trim() || '';
doc.getElementById('zl-res-back')?.click();
const returnedToSub = main.querySelector('h1')?.textContent?.trim() || '';

// Click a Called By row -> navigates to caller's Program Detail, then Back returns to ORDSUB
doc.getElementById('zl-prog-callers')?.querySelector('.zl-prog-caller[data-target="cbl/ORDMAIN.cbl"]')?.click();
const drilledCallerTitle = main.querySelector('h1')?.textContent?.trim() || '';
doc.getElementById('zl-prog-back')?.click();
const returnedAfterCaller = main.querySelector('h1')?.textContent?.trim() || '';

// 2. Render Copybook ORDREC.cpy -> verify Included By (2) and NO empty message!
win.ZL_SHELL.renderProgramDetail({{
  path: 'cpy/ORDREC.cpy',
  name: 'ORDREC',
  lang: 'COPYBOOK',
  desc: 'Order record layout',
  loc: 60,
}});
const cpyHtml = main.innerHTML;
const incEl = doc.getElementById('zl-prog-includers');
const incTargets = incEl ? incEl.querySelectorAll('.zl-prog-includer').map((r) => r.dataset.target) : [];
const cpyHasEmptyMsg = cpyHtml.includes('zl-empty');
// Click includer row -> drills to includer Program Detail
incEl?.querySelector('.zl-prog-includer[data-target="cbl/ORDMAIN.cbl"]')?.click();
const drilledIncluderTitle = main.querySelector('h1')?.textContent?.trim() || '';

// 3. Render true orphan member -> empty state IS shown
win.ZL_SHELL.renderProgramDetail({{
  path: 'cbl/ORPHAN.cbl',
  name: 'ORPHAN',
  lang: 'COBOL',
  desc: 'Standalone module',
  loc: 20,
}});
const orphanHasEmpty = main.innerHTML.includes('zl-empty');

console.log(JSON.stringify({{
  domainText,
  domainEscapedSafe,
  entryChips,
  callerTargets,
  callerHasLinkBadge: callerHtml.includes('LINK'),
  callerHasJclBadge: callerHtml.includes('JCL EXEC'),
  stillOnProgAfterLineage,
  openedResourceTitle,
  resBackLabel,
  returnedToSub,
  drilledCallerTitle,
  returnedAfterCaller,
  incTargets,
  cpyHasEmptyMsg,
  drilledIncluderTitle,
  orphanHasEmpty,
  calls,
}}));
"""
    )

    out = _node_run(script)
    assert out["domainText"] == "Order <Processing>"
    assert out["domainEscapedSafe"] is True
    assert out["calls"]["openDomain"] == [
        {"domId": "area.orders", "lbl": "Back to ORDSUB"}
    ]
    assert out["calls"]["openNeighborhood"] == ["f:cbl/ORDSUB.cbl"]
    assert out["calls"]["openConnections"] == ["f:cbl/ORDSUB.cbl"]
    assert out["calls"]["openImpact"] == ["f:cbl/ORDSUB.cbl"]
    assert out["calls"]["openCrud"] == ["ORDSUB"]

    # Entry points reaching ORDSUB: CC00 (1 hop), NIGHTLY (0 or 1 hop)
    assert any("CC00" in c and "1 hop" in c for c in out["entryChips"])
    assert any("NIGHTLY" in c for c in out["entryChips"])
    assert out["calls"]["openTx"] == [{"tx": "CC00", "lbl": "Back to ORDSUB"}]
    assert out["calls"]["openBatch"] == [{"b": "job.NIGHTLY", "lbl": "Back to ORDSUB"}]

    # Called By
    assert sorted(out["callerTargets"]) == ["cbl/ORDMAIN.cbl", "jcl/NIGHTLY.jcl"]
    assert out["callerHasLinkBadge"] is True
    assert out["callerHasJclBadge"] is True
    assert out["calls"]["openCode"][0]["path"] == "cbl/ORDMAIN.cbl"
    assert out["calls"]["openCode"][0]["line"] == 42

    # Clickable Data Accessed -> Lineage + Resource Detail + Back
    assert out["stillOnProgAfterLineage"] is True
    assert out["calls"]["openLineage"] == [{"n": "ORDFILE", "k": ""}]
    assert out["openedResourceTitle"] == "ORDFILE"
    assert out["resBackLabel"] == "← Back to ORDSUB"
    assert out["returnedToSub"] == "ORDSUB"

    # Called By drilldown + Back
    assert out["drilledCallerTitle"] == "ORDMAIN"
    assert out["returnedAfterCaller"] == "ORDSUB"

    # Copybook Included By + no empty message
    assert sorted(out["incTargets"]) == ["cbl/ORDMAIN.cbl", "cbl/ORDSUB.cbl"]
    assert out["cpyHasEmptyMsg"] is False
    assert out["drilledIncluderTitle"] == "ORDMAIN"

    # Orphan empty state still renders
    assert out["orphanHasEmpty"] is True


def test_program_detail_mini_neighborhood_svg_and_domain_fallback() -> None:
    """1-hop mini-neighborhood SVG renders with S.rel and neighbor clicks navigate cleanly."""
    ctx_js = (SHELL_DIR / "00-context.js").read_text(encoding="utf-8")
    progs_js = (SHELL_DIR / "32-view-programs.js").read_text(encoding="utf-8")
    res_js = (SHELL_DIR / "33-view-resources.js").read_text(encoding="utf-8")
    rel_path = SHELL_DIR / "05-relationships.js"
    rel_js = rel_path.read_text(encoding="utf-8") if rel_path.is_file() else ""

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_js)};
const REL_SRC = {json.dumps(rel_js)};
const PROGS_SRC = {json.dumps(progs_js)};
const RES_SRC = {json.dumps(res_js)};

const {{ win, doc, main }} = createDomEnv();
const openedNb = [];
const openedMap = [];

win.FLOORPLAN_FEATURES = {{ codeViewer: true }};
win.ZL_OPEN_NEIGHBORHOOD = (id) => openedNb.push(id);
win.Floorplan = {{
  h: escHtml,
  hk: escAttr,
  exists: () => true,
  reveal: (id) => openedMap.push(id),
  go: (id) => openedMap.push(id),
  graph: {{
    project: {{ name: 'RelApp' }},
    nodes: [
      {{ id: 'area.billing', label: 'Billing', summary: 'Billing area' }},
      {{ id: 'ext.db2.INVOICES', label: 'INVOICES' }},
    ],
    files: [
      {{ p: 'cbl/CALLER1.cbl', name: 'CALLER1', l: 'cobol', kind: 'program', d: 'Billing caller', loc: 120, n: 'area.billing' }},
      {{ p: 'cbl/BILL01.cbl', name: 'BILL01', l: 'cobol', kind: 'program', d: 'Billing core', loc: 240, n: 'area.billing' }},
      {{ p: 'cbl/TAXCALC.cbl', name: 'TAXCALC', l: 'cobol', kind: 'program', d: 'Tax calculator', loc: 90, n: 'area.billing' }},
    ],
    links: [
      {{ a: 'f:cbl/CALLER1.cbl', b: 'f:cbl/BILL01.cbl', k: 'call' }},
      {{ a: 'f:cbl/BILL01.cbl', b: 'f:cbl/TAXCALC.cbl', k: 'call' }},
      {{ a: 'f:cbl/BILL01.cbl', b: 'n:ext.db2.INVOICES', k: 'db' }},
    ],
    routes: [{{ m: 'TRAN', p: 'BL01', f: 'cbl/CALLER1.cbl', d: 'Billing entry' }}],
    screens: [],
    flows: [],
    datasets: [],
    devres: [
      {{ kind: 'db2_table', name: 'INVOICES', file: 'ddl/INVOICES.sql', summary: 'Invoices table', schema: {{ kind: 'db2', columns: [{{ pos: 1, n: 'INV_ID', type: 'INT', nullable: false, pk: true }}] }} }},
    ],
    code: {{
      'cbl/CALLER1.cbl': {{ calls: [['BILL01', [25], 'cbl/BILL01.cbl', 'CALL']], copies: [], data: [] }},
      'cbl/BILL01.cbl': {{ calls: [['TAXCALC', [60], 'cbl/TAXCALC.cbl', 'CALL']], copies: [], data: [['INVOICES', 'DB2', 'write', [88]]] }},
    }},
  }},
}};

eval(CTX_SRC);
win.ZL_SHELL.main = main;
if (REL_SRC) {{
  eval(REL_SRC);
}} else {{
  // Minimal S.rel stub if 05-relationships.js is not present
  win.ZL_SHELL.rel = {{
    domainOf: () => ({{ id: 'area.billing', label: 'Billing', summary: 'Billing area' }}),
    callersOf: () => [{{ path: 'cbl/CALLER1.cbl', name: 'CALLER1', lang: 'COBOL', via: 'CALL', lines: [25], ref: 'f:cbl/CALLER1.cbl' }}],
    includersOf: () => [],
    entryPointsFor: () => [{{ kind: 'transaction', id: 'tran:BL01', label: 'BL01', desc: 'Billing entry', file: 'cbl/CALLER1.cbl', hops: 1 }}],
    findResourceItem: (name) => win.ZL_SHELL.resourceItems().find((x) => x.name === name) || null,
    neighborhoodOf: () => ({{
      center: {{ id: 'f:cbl/BILL01.cbl', label: 'BILL01', kind: 'program', path: 'cbl/BILL01.cbl' }},
      upstream: [{{ entity: {{ id: 'f:cbl/CALLER1.cbl', label: 'CALLER1', kind: 'program', path: 'cbl/CALLER1.cbl' }}, hop: 1, kind: 'call', label: 'CALL' }}],
      downstream: [
        {{ entity: {{ id: 'f:cbl/TAXCALC.cbl', label: 'TAXCALC', kind: 'program', path: 'cbl/TAXCALC.cbl' }}, hop: 1, kind: 'call', label: 'CALL' }},
        {{ entity: {{ id: 'n:dr.db2_table.INVOICES', label: 'INVOICES', kind: 'resource', resourceItem: win.ZL_SHELL.resourceItems()[0] }}, hop: 1, kind: 'db', label: 'DB2' }},
      ],
      edges: [],
    }}),
    renderNeighborhoodSvg: (nb) => (
      '<svg class="zl-nb-svg">'
      + '<g role="button" tabindex="0" data-nb-id="f:cbl/CALLER1.cbl">CALLER1</g>'
      + '<g role="button" tabindex="0" data-nb-id="f:cbl/BILL01.cbl">BILL01</g>'
      + '<g role="button" tabindex="0" data-nb-id="f:cbl/TAXCALC.cbl">TAXCALC</g>'
      + '<g role="button" tabindex="0" data-nb-id="n:dr.db2_table.INVOICES">INVOICES</g>'
      + '</svg>'
    ),
  }};
}}
eval(PROGS_SRC);
eval(RES_SRC);

win.ZL_SHELL.renderProgramDetail({{
  path: 'cbl/BILL01.cbl',
  name: 'BILL01',
  lang: 'COBOL',
  desc: 'Billing core',
  loc: 240,
}});

// Domain badge without S.renderDomainDetail falls back to openInMap('n:area.billing')
doc.getElementById('zl-prog-domain-badge')?.click();

// Mini neighborhood SVG presence + Explore 2 hops button
const miniNb = doc.getElementById('zl-prog-mini-nb');
const hasMiniNb = Boolean(miniNb);
const hasSvg = Boolean(miniNb && miniNb.innerHTML.includes('zl-nb-svg'));
doc.getElementById('zl-prog-mini-nb-expand')?.click();

// Click downstream program node in SVG -> opens TAXCALC Program Detail
const taxNode = miniNb?.querySelector('[data-nb-id="f:cbl/TAXCALC.cbl"]');
taxNode?.click();
const jumpedToTax = main.querySelector('h1')?.textContent?.trim() || '';
doc.getElementById('zl-prog-back')?.click();

// Click downstream DB2 resource node in SVG -> opens INVOICES Resource Detail
const resNode = doc.getElementById('zl-prog-mini-nb')?.querySelectorAll('[data-nb-id]').find((el) => {{
  const id = el.getAttribute('data-nb-id') || '';
  return id.includes('INVOICES');
}});
resNode?.click();
const jumpedToRes = main.querySelector('h1')?.textContent?.trim() || '';

console.log(JSON.stringify({{
  usedRealRelEngine: Boolean(REL_SRC),
  hasMiniNb,
  hasSvg,
  openedNb,
  openedMap,
  jumpedToTax,
  jumpedToRes,
}}));
"""
    )

    out = _node_run(script)
    assert out["hasMiniNb"] is True
    assert out["hasSvg"] is True
    assert out["openedNb"] == ["f:cbl/BILL01.cbl"]
    assert out["openedMap"] == ["n:area.billing"]
    assert out["jumpedToTax"] == "TAXCALC"
    assert out["jumpedToRes"] == "INVOICES"


def test_resource_detail_cross_links_and_program_drilldown() -> None:
    """33-view-resources.js wires Impact/CRUD/Neighborhood, custom back, and Program Detail drilldown."""
    ctx_js = (SHELL_DIR / "00-context.js").read_text(encoding="utf-8")
    progs_js = (SHELL_DIR / "32-view-programs.js").read_text(encoding="utf-8")
    res_js = (SHELL_DIR / "33-view-resources.js").read_text(encoding="utf-8")

    script = (
        _MINI_DOM_JS
        + "\n"
        + f"""
const CTX_SRC = {json.dumps(ctx_js)};
const PROGS_SRC = {json.dumps(progs_js)};
const RES_SRC = {json.dumps(res_js)};

const {{ win, doc, main }} = createDomEnv();
const events = {{
  impact: [],
  crud: [],
  neighborhood: [],
  lineage: [],
  map: [],
  code: [],
  customBackCalled: 0,
}};

win.FLOORPLAN_FEATURES = {{ codeViewer: true }};
win.ZL_OPEN_IMPACT = (t) => events.impact.push(t);
win.ZL_OPEN_CRUD = (q) => events.crud.push(q);
win.ZL_OPEN_NEIGHBORHOOD = (id) => events.neighborhood.push(id);
win.ZL_OPEN_LINEAGE = (n, k) => events.lineage.push({{ n, k }});
win.ZL_OPEN_CODE = (p, opts) => events.code.push({{ p, ctx: opts?.context || '' }});

win.Floorplan = {{
  h: escHtml,
  hk: escAttr,
  exists: (id) => Boolean(id && id !== 'n:'),
  reveal: (id) => events.map.push(id),
  go: (id) => events.map.push(id),
  graph: {{
    project: {{ name: 'ResApp' }},
    nodes: [
      {{ id: 'ext.datasets.ACCTFILE', label: 'ACCTFILE', dataset: 'ACCTFILE' }},
    ],
    files: [
      {{ p: 'cbl/ACCTRD.cbl', name: 'ACCTRD', l: 'cobol', kind: 'program', d: 'Account reader', loc: 150 }},
      {{ p: 'cbl/ACCTWR.cbl', name: 'ACCTWR', l: 'cobol', kind: 'program', d: 'Account writer', loc: 210 }},
    ],
    links: [],
    routes: [],
    screens: [],
    flows: [],
    datasets: [
      {{
        name: 'ACCTFILE',
        kind: 'VSAM',
        readers: ['cbl/ACCTRD.cbl'],
        writers: ['cbl/ACCTWR.cbl'],
        layouts: [],
      }},
      {{
        name: 'TEMPWORK',
        kind: 'DATASET',
        readers: ['cbl/ACCTRD.cbl'],
        writers: [],
        layouts: [],
      }},
    ],
    devres: [],
    code: {{}},
  }},
}};

eval(CTX_SRC);
win.ZL_SHELL.main = main;
eval(PROGS_SRC);
eval(RES_SRC);

const items = win.ZL_SHELL.resourceItems();
const acctItem = items.find((x) => x.name === 'ACCTFILE');
const tempItem = items.find((x) => x.name === 'TEMPWORK');

// Render with custom returnFn & backLabel
win.ZL_SHELL.renderResourceDetail(acctItem, () => {{ events.customBackCalled += 1; }}, 'Back to Billing');

const customBackText = doc.getElementById('zl-res-back')?.textContent?.trim() || '';
doc.getElementById('zl-res-lineage')?.click();
doc.getElementById('zl-res-impact')?.click();
doc.getElementById('zl-res-crud')?.click();
doc.getElementById('zl-res-neighborhood')?.click();
doc.getElementById('zl-res-map')?.click();

// Inline Map icon button & View Source button should stopPropagation (stay on Resource Detail)
const mapIconBtn = main.querySelector('[data-res-user-map="f:cbl/ACCTRD.cbl"]');
mapIconBtn?.click();
const codeIconBtn = main.querySelector('[data-res-user-code="cbl/ACCTRD.cbl"]');
codeIconBtn?.click();
const stayedOnResourceAfterInlineBtns = main.querySelector('h1')?.textContent?.trim() === 'ACCTFILE';

// Clicking .zl-res-ref row navigates directly to Program Detail (NOT openInMap!)
const mapCountBeforeRowClick = events.map.length;
const refRow = main.querySelector('.zl-res-ref[data-path="cbl/ACCTWR.cbl"]');
refRow?.click();
const mapCountAfterRowClick = events.map.length;
const progTitle = main.querySelector('h1')?.textContent?.trim() || '';
const progBackText = doc.getElementById('zl-prog-back')?.textContent?.trim() || '';

// Clicking Back to Resource returns to Resource Detail, preserving original customBack
doc.getElementById('zl-prog-back')?.click();
const backOnResTitle = main.querySelector('h1')?.textContent?.trim() || '';
const preservedBackText = doc.getElementById('zl-res-back')?.textContent?.trim() || '';
doc.getElementById('zl-res-back')?.click();

// Render item without a graph node (item.id === 'n:') -> Impact uses item.name, Neighborhood uses 'res:' + item.name
win.ZL_SHELL.renderResourceDetail(tempItem);
const defaultBackText = doc.getElementById('zl-res-back')?.textContent?.trim() || '';
doc.getElementById('zl-res-impact')?.click();
doc.getElementById('zl-res-neighborhood')?.click();
const hasMapBtnForNoNode = Boolean(doc.getElementById('zl-res-map'));

console.log(JSON.stringify({{
  customBackText,
  stayedOnResourceAfterInlineBtns,
  mapCountBeforeRowClick,
  mapCountAfterRowClick,
  progTitle,
  progBackText,
  backOnResTitle,
  preservedBackText,
  defaultBackText,
  hasMapBtnForNoNode,
  events,
}}));
"""
    )

    out = _node_run(script)
    assert out["customBackText"] == "← Back to Billing"
    assert out["events"]["lineage"] == [{"n": "ACCTFILE", "k": "dataset"}]
    assert out["events"]["impact"] == ["n:ext.datasets.ACCTFILE", "TEMPWORK"]
    assert out["events"]["crud"] == ["ACCTFILE"]
    assert out["events"]["neighborhood"] == [
        "n:ext.datasets.ACCTFILE",
        "res:TEMPWORK",
    ]
    assert out["events"]["map"] == ["n:ext.datasets.ACCTFILE", "f:cbl/ACCTRD.cbl"]
    assert out["events"]["code"][0]["p"] == "cbl/ACCTRD.cbl"
    assert out["stayedOnResourceAfterInlineBtns"] is True
    # Row click did NOT kick user to full map!
    assert out["mapCountBeforeRowClick"] == out["mapCountAfterRowClick"]
    assert out["progTitle"] == "ACCTWR"
    assert out["progBackText"] == "← Back to Resource"
    assert out["backOnResTitle"] == "ACCTFILE"
    assert out["preservedBackText"] == "← Back to Billing"
    assert out["events"]["customBackCalled"] == 1
    assert out["defaultBackText"] == "← Back to Resources"
    assert out["hasMapBtnForNoNode"] is False
