// lucille: Architect diagram SVG markup rendering and SVG/PNG export.
(() => {
  'use strict';
  const M = window.ZL_ARCH_DIA;
  if (!M) return;
  const { SC, D, h, fmt, plural, nodes, byId, edges, groups, TONE, MARK, DIA_CSS } = M;
  const U = window.ZL_UTIL || {};

  function hasCodeViewer() {
    if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
      return window.FLOORPLAN_FEATURES.codeViewer;
    }
    return typeof window.ZL_OPEN_CODE === 'function';
  }

  // ---------- drawing ----------
  const SOFT = new Set(['reads', 'writes', 'uses']);
  function edgeSvg(e) {
    const pts = e.kind === 'copy' ? null : M.route(e);
    const d = pts ? M.rounded(pts) : M.copyPath(e);
    const mk = MARK[e.kind] ? ` marker-end="url(#zd-m-${e.kind})"` : '';
    const interactive = hasCodeViewer();
    let s;
    let tipText = '';
    if (interactive) {
      const aLbl = byId.get(e.from)?.label || e.from;
      const bLbl = byId.get(e.to)?.label || e.to;
      const edgeAria = `${aLbl} to ${bLbl}${e.label ? ' (' + e.label + ')' : ''}, click to open contract split`;
      tipText = [e.note || `${aLbl} → ${bLbl}${e.label ? ' · ' + e.label : ''}`, 'Click to open contract split'].filter(Boolean).join('\n');
      s = `<g class="edge e-${e.kind}" data-e="${e.i}" data-from="${h(e.from)}" data-to="${h(e.to)}" data-kind="${h(e.kind)}" tabindex="0" role="button" aria-label="${h(edgeAria)}"><path class="hit" d="${d}"/><path class="p" d="${d}"${mk}/>`;
    } else {
      s = `<g class="edge e-${e.kind}" data-e="${e.i}"><path class="hit" d="${d}"/><path class="p" d="${d}"${mk}/>`;
    }
    if (e.label && pts) {
      let best = -1, bi = 0;
      for (let i = 0; i < pts.length - 1; i++) { const L = Math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]); if (L > best) { best = L; bi = i; } }
      const at = [(pts[bi][0] + pts[bi + 1][0]) / 2, (pts[bi][1] + pts[bi + 1][1]) / 2];
      const label = String(e.label).toUpperCase();
      const w = M.tw(label, 8.5, 700) + 10;
      s += `<g${SOFT.has(e.kind) ? ' class="soft"' : ''}><rect class="lbm" x="${at[0] - w / 2}" y="${at[1] - 8}" width="${w}" height="16" rx="7"/><text x="${at[0]}" y="${at[1] + 3}" text-anchor="middle">${h(label)}</text></g>`;
    }
    if (interactive) s += `<title>${h(tipText)}</title>`;
    else if (e.note) s += `<title>${h(e.note)}</title>`;
    return s + '</g>';
  }
  function nodeSvg(n) {
    const tone = `var(--${TONE[n.type] || 'external'})`;
    const fill = `color-mix(in srgb, ${tone} var(--fillmix), var(--mask))`;
    const stroke = `color-mix(in srgb, ${tone} 75%, var(--mask))`;
    const tip = [n.label, n.sub].filter(Boolean).join(' · ');
    let s = `<g class="node t-${n.type}" data-id="${h(n.id)}" tabindex="0" role="button" aria-label="${h(tip)}"><title>${h(tip)}</title>`;
    s += `<rect class="nb" x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="var(--rx)" style="fill:${fill};stroke:${stroke}"/>`;
    s += `<rect x="${n.x}" y="${n.y + 6}" width="3" height="${n.h - 12}" rx="1.5" style="fill:${tone}"/>`;
    let pill = '';
    if (M.compact(n)) {
      pill = n.tag || '';
      s += `<text class="lb" x="${n.x + 12}" y="${n.y + n.h / 2 + 4}" font-size="11.5">${h(M.fitText(n.label, n.w - 24 - (pill ? M.tw(pill.toUpperCase(), 8.5, 700) + 18 : 0), 11.5, 650))}</text>`;
    } else if (n.type === 'job') {
      const sig = (n.tag || 'Job').toUpperCase();
      const sw = M.tw(sig, 8.5, 700);
      s += `<text class="sig" x="${n.x + 12}" y="${n.y + 20}" style="fill:${tone}">${h(sig)}</text>`;
      s += `<text class="lb" x="${n.x + 22 + sw}" y="${n.y + 21}" font-size="13">${h(n.label)}</text>`;
      const subX = n.x + 32 + sw + M.tw(n.label, 13, 650);
      if (n.sub) s += `<text class="sb" x="${subX}" y="${n.y + 21}">${h(M.fitText(n.sub, n.x + n.w - 10 - subX, 10))}</text>`;
      let cx = n.x + 12;
      for (const c of n.chips || []) {
        const w = M.chipW(c);
        s += `<g class="cp"><rect x="${cx}" y="${n.y + 30}" width="${w}" height="17" rx="5" style="fill:color-mix(in srgb, var(--backend) 14%, var(--mask));stroke:color-mix(in srgb, var(--backend) 60%, var(--mask))"/><text x="${cx + 8}" y="${n.y + 42}">${h(M.chipText(c))}</text></g>`;
        cx += w + 6;
      }
      if (n.more) s += `<text class="sb" x="${cx + 2}" y="${n.y + 42}">+${n.more}</text>`;
    } else {
      const big = n.h >= 56;
      const [y1, y2, y3] = big ? [17, 34, 49] : [15, 31, 45];
      const sig = String(n.tag || n.type).toUpperCase();
      pill = n.loc ? `${fmt(n.loc)} LOC` : (n.type === 'copybook' ? n.tag : '');
      const sigShown = n.type === 'copybook' ? 'COPYBOOK' : sig;
      s += `<text class="sig" x="${n.x + 12}" y="${n.y + y1}" style="fill:${tone}">${h(sigShown)}</text>`;
      s += `<text class="lb" x="${n.x + 12}" y="${n.y + y2}" font-size="13">${h(M.fitText(n.label, n.w - 22, 13, 650))}</text>`;
      if (n.sub) s += `<text class="sb" x="${n.x + 12}" y="${n.y + y3}">${h(M.fitText(n.sub, n.w - 22, 10))}</text>`;
    }
    if (pill) {
      const label = String(pill).toUpperCase();
      const w = M.tw(label, 8.5, 700) + 10, ty = M.compact(n) ? n.y + (n.h - 15) / 2 : n.y + 6;
      s += `<g class="pill"><rect x="${n.x + n.w - w - 7}" y="${ty}" width="${w}" height="15" rx="4" style="stroke:${stroke}"/><text x="${n.x + n.w - w / 2 - 7}" y="${ty + 10.5}" text-anchor="middle" style="fill:${tone}">${h(label)}</text></g>`;
    }
    return s + '</g>';
  }
  function svgMarkup(preset) {
    const { W, H, laid } = M.layoutState;
    const { colX, laneBoxes, right } = laid;
    let s = `<defs>${Object.entries(MARK).map(([k, c]) => `<marker id="zd-m-${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,1 L10,5 L0,9 z" style="fill:${c}"/></marker>`).join('')}
      <pattern id="zd-dots" width="18" height="18" patternUnits="userSpaceOnUse" class="dots"><circle cx="1" cy="1" r="1"/></pattern>
      <pattern id="zd-grid" width="24" height="24" patternUnits="userSpaceOnUse" class="dots"><path d="M24 0H0V24"/></pattern></defs>`;
    s += `<rect class="bg" x="0" y="0" width="${W}" height="${H}"/><rect x="0" y="0" width="${W}" height="${H}" fill="url(#${preset === 'blueprint' ? 'zd-grid' : 'zd-dots'})"/>`;
    D.columns.forEach((t, col) => {
      const a = colX[col], b = colX[col + 1] - (colX[col + 1] > a ? M.COL_GAP : 0);
      if (b > a) s += `<text class="colh" x="${(a + b) / 2}" y="${M.TOP - 12}" text-anchor="middle">${h(t.toUpperCase())}</text>`;
    });
    for (const { lane, y, h: lh } of laneBoxes) {
      const title = lane.title.toUpperCase();
      s += `<g class="lane"><rect class="band" x="16" y="${y}" width="${right + 8}" height="${lh}" rx="12"/>`;
      s += `<rect class="num" x="28" y="${y + 9}" width="24" height="16" rx="4"/><text class="ln" x="40" y="${y + 21}" text-anchor="middle">${String(lane.n).padStart(2, '0')}</text>`;
      s += `<text class="lh" x="60" y="${y + 21}">${h(title)}</text><text class="note" x="${60 + M.tw(title, 10, 700) + title.length * 1.2 + 12}" y="${y + 21}">${h(lane.sub)} · ${h(plural(lane.count, 'part'))}</text></g>`;
    }
    for (const g of groups) if (!g.hidden) s += `<g class="grp" data-g="${h(g.id)}"><rect x="${g.x}" y="${g.y}" width="${g.w}" height="${g.h}" rx="8"/><text x="${g.x + 10}" y="${g.y + 12}">${h(g.label.toUpperCase())}</text></g>`;
    s += edges.map(edgeSvg).join('');
    s += nodes.map(nodeSvg).join('');
    return s;
  }

  // ---------- export ----------
  function fontFaces() {
    const out = [];
    for (const sheet of document.styleSheets || []) {
      let rules = [];
      try { rules = sheet.cssRules || []; } catch { continue; }
      for (const r of rules) if (typeof CSSRule !== 'undefined' && r.type === CSSRule.FONT_FACE_RULE && /JetBrains Mono/i.test(r.style.getPropertyValue('font-family'))) out.push(r.cssText);
    }
    return out.join('\n');
  }
  function exportSvg(svg) {
    const { W, H } = M.layoutState;
    const clone = svg.cloneNode(true);
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('width', W); clone.setAttribute('height', H);
    clone.querySelectorAll('.off').forEach((x) => x.remove());
    const st = document.createElementNS('http://www.w3.org/2000/svg', 'style');
    st.textContent = fontFaces() + DIA_CSS;
    clone.insertBefore(st, clone.firstChild);
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(clone);
  }
  const fileBase = () => String(SC.graph.project?.name || 'map').replace(/[^\w.-]+/g, '_') + '-architecture';
  function download(href, name) {
    if (typeof U.downloadDataUrl === 'function') {
      U.downloadDataUrl(href, name);
      return;
    }
    const a = document.createElement('a');
    a.href = href; a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
  }
  function exportPng(svg) {
    const { W, H } = M.layoutState;
    const url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(exportSvg(svg));
    const img = new Image();
    img.onload = () => {
      const k = 2, c = document.createElement('canvas');
      c.width = W * k; c.height = H * k;
      const g = c.getContext('2d');
      g.scale(k, k); g.drawImage(img, 0, 0, W, H);
      try { download(c.toDataURL('image/png'), fileBase() + '.png'); } catch { SC.toast('This browser would not turn the diagram into a PNG; try Export SVG.'); }
    };
    img.onerror = () => SC.toast('This browser would not turn the diagram into a PNG; try Export SVG.');
    img.src = url;
  }

  Object.assign(M, {
    edgeSvg,
    nodeSvg,
    svgMarkup,
    fontFaces,
    exportSvg,
    fileBase,
    download,
    exportPng,
  });
})();
