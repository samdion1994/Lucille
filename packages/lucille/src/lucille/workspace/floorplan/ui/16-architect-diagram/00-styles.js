// lucille: Architect diagram styles, visual tables, and shared namespace
// (graph.architect.diagram, from architect_diagram.py). DIA_CSS stays as a JS
// string so exportSvg() can embed it into standalone exported SVGs.
(() => {
  'use strict';
  const SC = window.Floorplan;
  const A = SC && SC.graph.architect;
  const D = A && A.diagram;
  if (!D || !(D.nodes || []).length || typeof window.ELK !== 'function') return;
  const { h, fmt, plural } = SC;
  const nodes = D.nodes.map((n) => ({ ...n }));
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const edges = (D.edges || []).filter((e) => byId.has(e.from) && byId.has(e.to)).map((e, i) => ({ ...e, i }));
  const lanes = D.lanes || [];
  const groups = (D.groups || []).map((g) => ({ ...g }));

  const TONE = { channel: 'frontend', program: 'backend', job: 'cloud', store: 'database', queue: 'messagebus', copybook: 'security', outside: 'external' };
  const TYPES = [['channel', 'channel'], ['program', 'program'], ['job', 'batch job'], ['store', 'data store'], ['queue', 'queue'], ['copybook', 'copybook'], ['outside', 'outside']];
  const LINKS = [
    ['starts', 'starts', 'var(--arrow-emphasis)', 'solid'], ['control', 'CALL / XCTL / LINK', 'var(--arrow)', 'solid'], ['dynamic', 'dynamic call', 'var(--arrow)', 'dotted'],
    ['reads', 'reads', 'var(--database)', 'dashed'], ['writes', 'writes', 'var(--database)', 'solid'], ['messages', 'messages', 'var(--messagebus)', 'solid'],
    ['unproven', 'not proven', 'var(--security)', 'dashed'], ['copy', 'copybook uses', 'var(--security)', 'dotted'],
  ];
  const MARK = { starts: 'var(--arrow-emphasis)', control: 'var(--arrow)', dynamic: 'var(--arrow)', reads: 'var(--database)', writes: 'var(--database)', uses: 'var(--arrow)', messages: 'var(--messagebus)', same: 'var(--arrow)', unproven: 'var(--security)' };
  const MONO = '"JetBrains Mono", ui-monospace, Consolas, monospace';

  // Every diagram rule is scoped to .zdv / .zd so an exported SVG carries the same look.
  const DIA_CSS = `
.zdv { --bg: #020617; --dot: rgba(148,163,184,.16); --text: #f8fafc; --muted: #94a3b8; --dim: #64748b; --panel: rgba(15,23,42,.82); --line: #1e293b;
  --lane-fill: rgba(15,23,42,.42); --lane-stroke: #334155; --arrow: #94a3b8; --arrow-emphasis: #34d399; --mask: #0f172a; --fillmix: 13%; --rx: 8px;
  --frontend: #22d3ee; --backend: #34d399; --database: #a78bfa; --cloud: #fbbf24; --security: #fb7185; --messagebus: #fb923c; --external: #94a3b8; }
.zdv[data-theme="light"] { --bg: #f4f5f7; --dot: #dfe4ea; --text: #111827; --muted: #5b6474; --dim: #8b94a3; --panel: rgba(255,255,255,.94); --line: #e5e7eb;
  --lane-fill: rgba(255,255,255,.72); --lane-stroke: #cbd5e1; --arrow: #64748b; --arrow-emphasis: #059669; --mask: #ffffff; --fillmix: 9%;
  --frontend: #0891b2; --backend: #059669; --database: #7c3aed; --cloud: #d97706; --security: #e11d48; --messagebus: #ea580c; --external: #64748b; }
.zdv[data-preset="blueprint"] { --bg: #06131f; --dot: #17425a; --text: #e3f6ff; --muted: #91b8ca; --dim: #557e92; --panel: rgba(7,27,43,.92); --line: #27627f;
  --lane-fill: rgba(10,43,66,.36); --lane-stroke: #34799a; --mask: #0a2031; --arrow: #78a3b7; --arrow-emphasis: #64dfc1; --rx: 2px;
  --frontend: #66d9ef; --backend: #69dfbd; --database: #b4a8ff; --cloud: #ffd166; --security: #ff8da1; --messagebus: #ffad66; --external: #a7cad9; }
.zdv[data-preset="blueprint"][data-theme="light"] { --bg: #edf7fa; --dot: #b5d5e1; --text: #123344; --muted: #4e7486; --dim: #86a6b4; --panel: rgba(249,253,255,.94); --line: #78aabd;
  --lane-fill: rgba(210,232,240,.42); --lane-stroke: #83b2c4; --mask: #f9fdff; --arrow: #6d93a5; --arrow-emphasis: #087f69; --fillmix: 9%;
  --frontend: #087f9c; --backend: #08755f; --database: #6757a8; --cloud: #a86609; --security: #b32f50; --messagebus: #b65120; --external: #506f7e; }
.zd { font-family: ${MONO}; }
.zd text { font-family: ${MONO}; }
.zd .bg { fill: var(--bg); }
.zd .dots circle { fill: var(--dot); }
.zd .dots path { stroke: var(--dot); stroke-width: 1; fill: none; }
.zd .band { fill: var(--lane-fill); stroke: var(--lane-stroke); stroke-width: 1; }
.zd[data-preset="blueprint"] .band { stroke-dasharray: 5 4; }
.zd .num { fill: var(--mask); stroke: var(--lane-stroke); }
.zd .ln { fill: var(--text); font-size: 10px; font-weight: 700; }
.zd .lh { fill: var(--muted); font-size: 10px; font-weight: 700; letter-spacing: .12em; }
.zd .note { fill: var(--dim); font-size: 9.5px; }
.zd .colh { fill: var(--dim); font-size: 9.5px; font-weight: 700; letter-spacing: .2em; }
.zd .grp rect { fill: color-mix(in srgb, var(--database) 4%, transparent); stroke: color-mix(in srgb, var(--database) 45%, var(--lane-stroke)); stroke-dasharray: 4 3; }
.zd .grp text { fill: var(--database); font-size: 9px; font-weight: 700; letter-spacing: .14em; }
.zd .node { cursor: pointer; transition: opacity .16s; }
.zd .node .nb { stroke-width: 1.25; }
.zd .node:hover .nb { stroke-width: 2; }
.zd .node .lb { fill: var(--text); font-weight: 650; }
.zd .node .sb { fill: var(--muted); font-size: 10px; }
.zd .node .sig { font-size: 8.5px; font-weight: 700; letter-spacing: .14em; }
.zd .node .pill rect { fill: var(--mask); stroke-width: .8; }
.zd .node .pill text { font-size: 8.5px; font-weight: 700; letter-spacing: .06em; }
.zd .node .cp rect { stroke-width: .9; }
.zd .node .cp text { fill: var(--text); font-size: 9.5px; font-weight: 600; }
.zd .edge { transition: opacity .16s; }
.zd .edge[role="button"] { cursor: pointer; }
.zd .edge .p { fill: none; stroke-width: 1.4; transition: stroke-width .15s, stroke .15s; }
.zd .edge .hit { fill: none; stroke: transparent; stroke-width: 10; }
.zd .edge[role="button"] .hit { stroke-width: 14; pointer-events: stroke; cursor: pointer; }
.zd .edge[role="button"]:hover .p, .zd .edge[role="button"]:focus-visible .p { stroke-width: 2.4; filter: drop-shadow(0 0 4px rgba(186, 187, 241, .5)); }
.zd .edge:focus-visible { outline: none; }
.zd .edge .lbm { fill: var(--mask); stroke: var(--lane-stroke); stroke-width: .7; }
.zd .edge text { font-size: 8.5px; font-weight: 700; letter-spacing: .06em; }
.zd .edge .soft { display: none; }
.zd.focus .edge.on .soft { display: inline; }
.zd .e-starts .p { stroke: var(--arrow-emphasis); stroke-width: 1.8; } .zd .e-starts text { fill: var(--arrow-emphasis); }
.zd .e-control .p, .zd .e-same .p { stroke: var(--arrow); } .zd .e-control text, .zd .e-same text { fill: var(--arrow); }
.zd .e-dynamic .p { stroke: var(--arrow); stroke-dasharray: 2 3; } .zd .e-dynamic text { fill: var(--arrow); }
.zd .e-uses .p { stroke: var(--arrow); stroke-dasharray: 3 3; }
.zd .e-reads .p { stroke: var(--database); stroke-dasharray: 5 4; opacity: .85; } .zd .e-reads text { fill: var(--database); }
.zd .e-writes .p { stroke: var(--database); stroke-width: 1.7; } .zd .e-writes text { fill: var(--database); }
.zd .e-messages .p { stroke: var(--messagebus); stroke-width: 1.7; } .zd .e-messages text { fill: var(--messagebus); }
.zd .e-unproven .p { stroke: var(--security); stroke-dasharray: 6 4; stroke-width: 1.5; } .zd .e-unproven text { fill: var(--security); }
.zd .e-copy .p { stroke: var(--security); stroke-dasharray: 1.5 3; stroke-width: 1.3; }
.zd .e-copy { display: none; }
.zd.copies .e-copy { display: inline; }
.zd.focus .node:not(.on):not(.rel), .zd.focus .edge:not(.on), .zd.focus .grp { opacity: .14; }
.zd.focus .node.on .nb { stroke-width: 2.6; }
.zd.focus .edge.on .p { stroke-width: 2.4; }
.zd .node.zl-sync-hi { opacity: 1 !important; }
.zd .node.zl-sync-hi .nb { stroke: #babbf1 !important; stroke-width: 2.8 !important; filter: drop-shadow(0 0 8px rgba(186, 187, 241, .72)); }
.zd .edge.zl-sync-hi { opacity: 1 !important; }
.zd .edge.zl-sync-hi .p { stroke: #babbf1 !important; stroke-width: 2.8 !important; opacity: 1 !important; filter: drop-shadow(0 0 6px rgba(186, 187, 241, .72)); }
.zd .edge.zl-sync-hi .lbm { stroke: #babbf1 !important; stroke-width: 1.4 !important; }
.zd .off { display: none !important; }
`;
  const style = document.createElement('style');
  style.textContent = DIA_CSS + `
#zl-arch.dia { overflow: hidden; display: flex; flex-direction: column; gap: 10px; padding-bottom: 8px; }
#zl-arch.dia > .cards { display: none; }
#zl-arch .dia-host { flex: 1; min-height: 0; display: flex; flex-direction: column; }
#zl-arch .dia-host[hidden] { display: none; }
#zl-dia { flex: 1; min-height: 0; display: flex; flex-direction: column; border: 1px solid var(--line); border-radius: 14px; overflow: hidden; background: var(--bg); color: var(--text); font-family: ${MONO}; opacity: 0; transform: scale(0.985); transition: opacity 160ms ease, transform 180ms cubic-bezier(.22, 1, .36, 1); }
#zl-dia.is-open { opacity: 1; transform: scale(1); }
#zl-dia[data-preset="blueprint"] { border-radius: 4px; }
#zl-dia .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 8px 10px; border-bottom: 1px solid var(--line); background: var(--panel); }
#zl-dia .tools .grow { flex: 1; }
#zl-dia .tools .msg { font-size: 11px; color: var(--muted); }
#zl-dia button { font: 500 11.5px/1 ${MONO}; color: var(--text); padding: 7px 10px; border-radius: var(--rx); border: 1px solid var(--lane-stroke); background: var(--mask); cursor: pointer; }
#zl-dia button:hover { border-color: var(--muted); }
#zl-dia button:focus-visible { outline: 2px solid var(--frontend); outline-offset: 1px; }
#zl-dia .scroll { flex: 1; min-height: 0; overflow: auto; cursor: grab; }
#zl-dia .scroll.panning { cursor: grabbing; }
#zl-dia .scroll svg { display: block; margin: 0 auto; }
#zl-dia .legend { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; padding: 8px 12px; border-top: 1px solid var(--line); background: var(--panel); font: 500 10.5px/1.2 ${MONO}; color: var(--muted); }
#zl-dia .legend b { font-weight: 700; letter-spacing: .12em; color: var(--text); font-size: 9.5px; }
#zl-dia .legend button { display: inline-flex; align-items: center; gap: 6px; border: 0; background: transparent; padding: 2px 0; color: var(--muted); font-size: 10.5px; }
#zl-dia .legend button[aria-pressed="false"] { opacity: .4; text-decoration: line-through; }
#zl-dia .sw { width: 13px; height: 10px; border-radius: 3px; border: 1.5px solid; }
#zl-dia .lk { width: 22px; height: 0; border-top: 2px solid; }
#zl-dia .wait { padding: 40px; color: var(--muted); font-size: 12px; }
.zl-pass .stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.zl-pass .stats div { border: 1px solid rgba(var(--ink), .1); border-radius: 9px; padding: 7px 8px; }
.zl-pass .stats b { display: block; font: 700 16px/1.1 var(--mono); }
.zl-pass .stats span { font-size: 11px; color: var(--text-2); }
.zl-pass .chips { display: flex; flex-wrap: wrap; gap: 4px; }
.zl-pass .chip { font-family: var(--mono); font-size: 11px; padding: 2px 7px; border-radius: 5px; background: rgba(var(--ink), .06); }
.zl-pass .acts { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.zl-pass .acts button { border: 0; border-radius: 8px; padding: 6px 10px; font: inherit; font-size: 12px; background: rgba(var(--ink), .07); color: var(--text); cursor: pointer; }
.zl-pass .acts button[aria-pressed="true"] { outline: 2px solid var(--accent); }
.zl-pass .why { font-size: 12px; color: var(--text-2); margin: 6px 0 0; }
.zl-pass .step-row { display: flex; align-items: center; gap: 4px; }
.zl-pass .step-row > a.row { flex: 1 1 auto; min-width: 0; }
.zl-pass .step-code-btn { display: inline-flex; align-items: center; justify-content: center; width: 24px; height: 24px; padding: 0; border: 1px solid transparent; border-radius: 6px; background: transparent; color: var(--text-2); cursor: pointer; flex: none; }
.zl-pass .step-code-btn:hover, .zl-pass .step-code-btn:focus-visible { color: var(--accent); background: rgba(var(--ink), .09); border-color: rgba(var(--ink), .16); }
.zl-pass .step-code-btn:focus-visible { outline: 2px solid var(--ring, var(--accent)); outline-offset: 1px; }
.zl-pass .step-code-btn svg { width: 13px; height: 13px; }
@media (prefers-reduced-motion: reduce) {
  #zl-dia, .zd .node, .zd .edge, .zd .edge .p { transition: none !important; animation: none !important; }
  #zl-dia, #zl-dia.is-open { transform: none !important; }
}
`;
  document.head.appendChild(style);

  window.ZL_ARCH_DIA = {
    SC,
    A,
    D,
    h,
    fmt,
    plural,
    nodes,
    byId,
    edges,
    lanes,
    groups,
    TONE,
    TYPES,
    LINKS,
    MARK,
    MONO,
    DIA_CSS,
    layoutState: { W: 0, H: 0, laid: null },
  };
})();
