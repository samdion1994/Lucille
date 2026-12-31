// lucille: Data Lineage SVG layered flow diagram builder.
// Stores are boxes in columns by hop. Between two columns sits a lane of
// step boxes: one per program, job step and way (a forward relation goes
// store -> step box -> store), so who moves the data has a box of its own
// instead of a label on a wire. A relation back to the same or an earlier
// column (a cycle) keeps an arched wire with a label.
(() => {
  'use strict';

  const L = window.ZL_LINEAGE;
  if (!L) return;
  const { h, hk, stores, VIA_LABELS, kindMeta } = L;

  const trunc = (text, maxLen) => {
    const fn = window.ZL_UTIL?.trunc;
    if (fn) return fn(text, maxLen);
    const s = String(text ?? '');
    return s.length > maxLen ? s.slice(0, maxLen - 1) + '…' : s;
  };
  const getPairLabel = (list) => {
    if (typeof L.pairLabel === 'function') return L.pairLabel(list);
    const first = list[0];
    const base = [first.p, first.j].filter(Boolean).join(' · ') || VIA_LABELS[first.v] || first.v;
    return list.length > 1 ? `${base} +${list.length - 1}` : base;
  };

  const NAME_LINE = 30; // characters of a store name on one line of its box

  // a dataset name broken at its dots into at most two lines
  function nameLines(name, perLine) {
    if (name.length <= perLine) return [name];
    let cut = name.lastIndexOf('.', perLine);
    if (cut < perLine / 2) cut = perLine - 1;
    const first = name.slice(0, cut + 1);
    return [first, trunc(name.slice(cut + 1), perLine)];
  }

  const STEP_TAG = {
    batch_program: 'PGM',
    jcl_utility: 'UTIL',
    program: 'ONLINE',
    cobol_sort: 'SORT',
    ddl_view: 'VIEW',
    idcams_aix: 'AIX',
  };
  // the files too: two job files may hold a job and step of one name
  function stepKey(e) {
    return [e.p || '', e.pf || '', e.j || '', e.jf || '', e.st || '', e.v || ''].join('|');
  }
  function stepTitle(e) {
    return e.p || VIA_LABELS[e.v] || e.v || '?';
  }
  function stepSub(e) {
    if (e.j) return `JOB ${e.j}${e.st ? ' · ' + e.st : ''}`;
    if (e.v === 'program') return 'online / CICS';
    return VIA_LABELS[e.v] || e.v || '';
  }

  function buildSvgDiagram(res) {
    const { centerIdx, up, down } = res;
    const maxPerCol = L.MAX_PER_COLUMN || 30;
    const viewState = L.state || {};
    const cols = new Map(); // signedCol -> storeIdx[]
    const placed = new Set();
    const more = new Map(); // signedCol -> stores the diagram leaves out
    const place = (col, idx) => {
      // a store both up- and downstream (a cycle) is drawn once, where it
      // is first met, so no column is left empty
      // (a store left out of a full column may still be drawn in another)
      if (placed.has(idx)) return;
      if (!cols.has(col)) cols.set(col, []);
      // a long column is cut: the tables below page through every store
      if (cols.get(col).length >= maxPerCol) left.push([col, idx]);
      else {
        cols.get(col).push(idx);
        placed.add(idx);
      }
    };
    const left = [];
    for (const n of up.nodes) place(-n.depth, n.idx);
    place(0, centerIdx);
    for (const n of down.nodes) place(n.depth, n.idx);
    // a store drawn nowhere counts once, in the first column it was left out of
    const counted = new Set();
    for (const [col, idx] of left) {
      if (placed.has(idx) || counted.has(idx)) continue;
      counted.add(idx);
      more.set(col, (more.get(col) || 0) + 1);
    }

    const colKeys = [...cols.keys()].sort((a, b) => a - b);
    const NODE_W = 236;
    const NODE_H = 64;
    const STEP_W = 188;
    const STEP_H = 48;
    const WIRE = 46; // between a store box and a step box
    const ROW_GAP = 18;
    const STEP_GAP = 12;
    const PAD_X = 28;
    const PAD_Y = 34;
    const HEADER_Y = 20;
    const BACK_LANE_H = 26;
    const PITCH = NODE_W + WIRE + STEP_W + WIRE;

    // column grid coordinates first (y depends on how many back-edge lanes sit above row 0)
    const colOf = new Map(); // storeIdx -> { col, ci, ri }
    const colX = new Map();
    colKeys.forEach((col, ci) => {
      colX.set(col, PAD_X + ci * PITCH);
      cols.get(col).forEach((idx, ri) => {
        colOf.set(idx, { col, ci, ri });
      });
    });

    // forward relations become step boxes in the lane before the target's
    // column; backward ones (cycles) are grouped by store pair and routed
    // through dedicated top lanes clear of the column headers
    const steps = new Map(); // key -> { lane, key, first, list, ins:Set, outs:Set, side }
    const backs = new Map(); // "s->t" -> { s, t, side, list }
    const addAll = (items, side) => {
      for (const { edge } of items) {
        const a = colOf.get(edge.s);
        const b = colOf.get(edge.t);
        if (!a || !b) continue;
        if (a.ci >= b.ci) {
          const key = `${edge.s}->${edge.t}`;
          if (!backs.has(key)) backs.set(key, { s: edge.s, t: edge.t, side, list: [] });
          const g = backs.get(key);
          if (!g.list.includes(edge)) g.list.push(edge);
          continue;
        }
        const key = `${b.ci}|${stepKey(edge)}`;
        if (!steps.has(key)) steps.set(key, { lane: b.ci, key, first: edge, list: [], ins: new Set(), outs: new Set(), side });
        const st = steps.get(key);
        if (!st.list.includes(edge)) st.list.push(edge);
        st.ins.add(edge.s);
        st.outs.add(edge.t);
      }
    };
    addAll(up.edges, 'up');
    addAll(down.edges, 'down');

    // pack back-edges into non-overlapping horizontal lanes above row 0
    const backOutOf = new Map();
    const backInOf = new Map();
    for (const g of backs.values()) {
      if (!backOutOf.has(g.s)) backOutOf.set(g.s, []);
      backOutOf.get(g.s).push(g);
      if (!backInOf.has(g.t)) backInOf.set(g.t, []);
      backInOf.get(g.t).push(g);
    }
    const anchorX = (nodeIdx, g, isOut) => {
      const base = colX.get(colOf.get(nodeIdx).col) + NODE_W / 2;
      const sameCol = colOf.get(g.s).ci === colOf.get(g.t).ci;
      const outs = backOutOf.get(nodeIdx) || [];
      const ins = backInOf.get(nodeIdx) || [];
      const list = isOut ? outs : ins;
      const i = list.indexOf(g);
      const hasBoth = outs.length > 0 && ins.length > 0;
      const shift = (sameCol || hasBoth) ? (isOut ? 22 : -22) : 0;
      const step = list.length > 1 ? Math.min(16, 64 / (list.length - 1)) : 0;
      const spread = (i - (list.length - 1) / 2) * step;
      return Math.round(base + shift + spread);
    };
    const backItems = [...backs.entries()].map(([key, g]) => {
      const x1 = anchorX(g.s, g, true);
      const x2 = anchorX(g.t, g, false);
      const lbl = trunc(getPairLabel(g.list), 22);
      const pillW = Math.max(54, lbl.length * 6.5 + 14);
      const lx = (x1 + x2) / 2;
      const lo = Math.min(x1, x2, lx - pillW / 2) - 10;
      const hi = Math.max(x1, x2, lx + pillW / 2) + 10;
      return { key, g, x1, x2, lbl, pillW, lx, lo, hi, span: Math.abs(x1 - x2) };
    });
    // shortest arches sit in lower (inner) lanes so longer arches span cleanly over them
    backItems.sort((a, b) => a.span - b.span || a.lo - b.lo);
    const backLaneSpans = [];
    for (const item of backItems) {
      let laneIdx = -1;
      for (let l = 0; l < backLaneSpans.length; l += 1) {
        if (backLaneSpans[l].every(([lo, hi]) => item.hi <= lo || item.lo >= hi)) {
          laneIdx = l;
          backLaneSpans[l].push([item.lo, item.hi]);
          break;
        }
      }
      if (laneIdx < 0) {
        laneIdx = backLaneSpans.length;
        backLaneSpans.push([[item.lo, item.hi]]);
      }
      item.innerLane = laneIdx;
    }
    const backLaneCount = backLaneSpans.length;
    // keep column headers (y=20) strictly above the topmost cycle pill (y>=42.5)
    // and keep row 0 cards strictly below the lowest cycle pill
    const TOP = backLaneCount ? (36 + backLaneCount * BACK_LANE_H + 14) : (PAD_Y + 18);

    // stores: top-aligned columns, so a short column is seen without scrolling
    const pos = new Map();
    colKeys.forEach((col, ci) => {
      const x = colX.get(col);
      cols.get(col).forEach((idx, ri) => {
        pos.set(idx, { x, y: TOP + ri * (NODE_H + ROW_GAP), col, ci });
      });
    });

    // each lane: steps in the order of the stores they join, kept apart
    const lanes = new Map();
    for (const st of steps.values()) {
      if (!lanes.has(st.lane)) lanes.set(st.lane, []);
      const ys = [...st.ins, ...st.outs].map((i) => pos.get(i).y + NODE_H / 2);
      st.want = ys.reduce((a, b) => a + b, 0) / ys.length - STEP_H / 2;
      lanes.get(st.lane).push(st);
    }
    const shown = new Map(); // key -> step placed in the diagram
    const laneMore = new Map(); // lane -> steps left out
    let bottom = TOP;
    for (const [lane, list] of lanes) {
      list.sort((a, b) => a.want - b.want || stepTitle(a.first).localeCompare(stepTitle(b.first)));
      if (list.length > maxPerCol) laneMore.set(lane, list.length - maxPerCol);
      let y = TOP;
      const x = PAD_X + (lane - 1) * PITCH + NODE_W + WIRE;
      for (const st of list.slice(0, maxPerCol)) {
        y = Math.max(y, st.want);
        st.x = x;
        st.y = y;
        shown.set(st.key, st);
        y += STEP_H + STEP_GAP;
      }
      bottom = Math.max(bottom, y);
    }
    const maxRows = Math.max(1, ...colKeys.map((k) => cols.get(k).length + (more.has(k) ? 1 : 0)));
    const totalW = PAD_X * 2 + colKeys.length * NODE_W + Math.max(0, colKeys.length - 1) * (PITCH - NODE_W);
    const totalH = Math.max(TOP + maxRows * (NODE_H + ROW_GAP), bottom + (laneMore.size ? 24 : 0)) + PAD_Y;

    const sel = viewState.selectedPair ?? null;
    const zoom = viewState.zoom ?? 1;
    const wire = (x1, y1, x2, y2) => {
      const dx = Math.max(24, (x2 - x1) * 0.5);
      return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
    };

    // Column headers (dedicated top strip, always clear of cycle lanes below)
    const headersSvg = colKeys.map((col) => {
      const x = colX.get(col) + NODE_W / 2;
      const label = col === 0 ? 'SELECTED STORE' : (col < 0 ? `UPSTREAM (${Math.abs(col)} hop${Math.abs(col) > 1 ? 's' : ''})` : `DOWNSTREAM (${col} hop${col > 1 ? 's' : ''})`);
      return `<text x="${x}" y="${HEADER_Y}" text-anchor="middle" fill="var(--text-3, #a5adce)" font-size="10" font-weight="600" letter-spacing="0.06em">${h(label)}</text>`;
    }).join('');
    const laneHeadersSvg = [...lanes.keys()].map((lane) => {
      const x = PAD_X + (lane - 1) * PITCH + NODE_W + WIRE + STEP_W / 2;
      return `<text x="${x}" y="${HEADER_Y}" text-anchor="middle" fill="var(--text-3, #a5adce)" font-size="10" font-weight="600" letter-spacing="0.06em">PROGRAM · JOB STEP</text>`;
    }).join('');
    const moreSvg = colKeys.filter((col) => more.has(col)).map((col) => {
      const list = cols.get(col);
      const last = pos.get(list[list.length - 1]);
      const n = more.get(col);
      return `<text x="${last.x + NODE_W / 2}" y="${last.y + NODE_H + ROW_GAP + 14}" text-anchor="middle" fill="var(--text-3, #a5adce)" font-size="11">+${n.toLocaleString()} more ${n === 1 ? 'store' : 'stores'}: see the table below</text>`;
    }).join('') + [...laneMore.entries()].map(([lane, n]) => {
      const x = PAD_X + (lane - 1) * PITCH + NODE_W + WIRE + STEP_W / 2;
      const laneSteps = lanes.get(lane).slice(0, maxPerCol);
      const y = laneSteps[laneSteps.length - 1].y + STEP_H + 18;
      return `<text x="${x}" y="${y}" text-anchor="middle" fill="var(--text-3, #a5adce)" font-size="11">+${n.toLocaleString()} more ${n === 1 ? 'step' : 'steps'}: see the table below</text>`;
    }).join('');

    // wires through the step boxes
    const stepWires = [...shown.values()].map((st) => {
      const isSel = sel === st.key;
      const cls = `zl-lin-edge-g ${st.side}${isSel ? ' selected' : ''}`;
      const midY = st.y + STEP_H / 2;
      const e = st.first;
      const stepAria = `${stepTitle(e)}${e.j ? ` in job ${e.j}${e.st ? ' step ' + e.st : ''}` : ''}, ${st.list.length} ${st.list.length === 1 ? 'link' : 'links'}, show evidence`;
      const ins = [...st.ins].map((i) => {
        const a = pos.get(i);
        return `<path class="wire" d="${wire(a.x + NODE_W, a.y + NODE_H / 2, st.x, midY)}"/>`;
      }).join('');
      const outs = [...st.outs].map((i) => {
        const b = pos.get(i);
        return `<path class="wire" d="${wire(st.x + STEP_W, midY, b.x - 4, b.y + NODE_H / 2)}" marker-end="url(#zl-lin-arrow${isSel ? '-sel' : ''})"/>`;
      }).join('');
      const cleanRef = (r) => (r ? String(r).replace(/^f:/, '') : '');
      const touchedStores = [...new Set([...st.ins, ...st.outs])].map((i) => stores[i].name).join('|');
      return `<g class="${cls}" data-edge-pair="${hk(st.key)}" data-prog="${hk(e.p || '')}" data-prog-path="${hk(cleanRef(e.pf))}" data-job="${hk(e.j || '')}" data-job-path="${hk(cleanRef(e.jf))}" data-stores="${hk(touchedStores)}" tabindex="0" role="button" aria-label="${hk(stepAria)}" aria-expanded="${isSel ? 'true' : 'false'}">${ins}${outs}${stepBox(st)}</g>`;
    }).join('');

    function hasCodeViewer() {
      if (window.FLOORPLAN_FEATURES && typeof window.FLOORPLAN_FEATURES.codeViewer === 'boolean') {
        return window.FLOORPLAN_FEATURES.codeViewer;
      }
      return typeof window.ZL_OPEN_CODE === 'function';
    }

    // step boxes: the program (or utility) and its job step
    function stepBox(st) {
      const e = st.first;
      const tag = STEP_TAG[e.v] || 'STEP';
      const tagW = Math.max(30, tag.length * 6.6 + 10);
      const tip = st.list.map((x) => `${stores[x.s].name} → ${stores[x.t].name}`).join('\n');
      const extra = st.list.length > 1 ? ` · ${st.list.length} links` : '';
      const clickHint = hasCodeViewer()
        ? 'Click for the evidence (Shift+Click for Contract Split)'
        : 'Click for the evidence';
      return `<g class="zl-lin-proc" transform="translate(${st.x},${st.y})">
        <title>${h(stepTitle(e))}${e.j ? ` in job ${h(e.j)}${e.st ? ' step ' + h(e.st) : ''}` : ''} (${h(VIA_LABELS[e.v] || e.v)})\nThe wires show the files this step reads and writes; the pairs it links:\n${h(tip)}\n${clickHint}</title>
        <rect class="box" width="${STEP_W}" height="${STEP_H}" rx="6"/>
        <rect x="8" y="8" width="${tagW}" height="14" rx="4" fill="rgba(239, 159, 118, .18)"/>
        <text x="${8 + tagW / 2}" y="18.5" text-anchor="middle" fill="#ef9f76" font-size="8.5" font-weight="700" letter-spacing="0.04em">${h(tag)}</text>
        <text x="${14 + tagW}" y="19" fill="var(--text, #c6d0f5)" font-family="var(--mono)" font-size="12" font-weight="700">${h(trunc(stepTitle(e), Math.floor((STEP_W - tagW - 22) / 7.2)))}</text>
        <text x="8" y="38" fill="var(--text-3, #a5adce)" font-family="var(--mono)" font-size="10.5">${h(trunc(stepSub(e) + extra, 27))}</text>
      </g>`;
    }

    // backward (cycle) relations: rounded arches in dedicated top lanes below column headers.
    // Rendered in two passes (all wires in a lower <g>, then all pills above) so higher-lane
    // vertical wires never slice across lower-lane pill labels.
    const backMeta = backItems.map((item) => {
      const { key, g, x1, x2, lbl, pillW, lx, innerLane } = item;
      const a = pos.get(g.s);
      const b = pos.get(g.t);
      const y1 = a.y;
      const y2 = b.y;
      const apexY = TOP - 24 - innerLane * BACK_LANE_H;
      const dir = x2 < x1 ? -1 : 1;
      const r = Math.min(18, Math.abs(x1 - x2) / 2, Math.max(6, (Math.min(y1, y2) - apexY) / 2));
      const d = `M ${x1} ${y1} L ${x1} ${apexY + r} Q ${x1} ${apexY} ${x1 + dir * r} ${apexY} L ${x2 - dir * r} ${apexY} Q ${x2} ${apexY} ${x2} ${apexY + r} L ${x2} ${y2 - 3}`;
      const isSel = sel === key;
      const tip = g.list.map((e) => `${stores[e.s].name} → ${stores[e.t].name} via ${e.p || e.v}${e.j ? ` (${e.j}${e.st ? '.' + e.st : ''})` : ''}`).join('\n');
      const aria = `Cycle ${stores[g.s].name} to ${stores[g.t].name} via ${getPairLabel(g.list)}, show evidence`;
      const first = g.list[0] || {};
      const cleanRef = (ref) => (ref ? String(ref).replace(/^f:/, '') : '');
      const syncAttrs = `data-prog="${hk(first.p || '')}" data-prog-path="${hk(cleanRef(first.pf))}" data-job="${hk(first.j || '')}" data-job-path="${hk(cleanRef(first.jf))}" data-stores="${hk(`${stores[g.s].name}|${stores[g.t].name}`)}"`;
      return { key, g, lbl, pillW, lx, apexY, d, isSel, tip, aria, syncAttrs };
    });
    const backWiresSvg = backMeta.length
      ? `<g class="zl-lin-back-wires">${backMeta.map(({ key, g, d, isSel, tip, syncAttrs }) => `<g class="zl-lin-edge-g back ${g.side}${isSel ? ' selected' : ''}" data-edge-pair="${hk(key)}" ${syncAttrs}>
        <title>${h(tip)}</title>
        <path class="wire" d="${d}" marker-end="url(#zl-lin-arrow${isSel ? '-sel' : ''})"/>
      </g>`).join('')}</g>`
      : '';
    const backPillsSvg = backMeta.length
      ? `<g class="zl-lin-back-pills">${backMeta.map(({ key, g, lbl, pillW, lx, apexY, isSel, tip, aria, syncAttrs }) => `<g class="zl-lin-edge-g back ${g.side}${isSel ? ' selected' : ''}" data-edge-pair="${hk(key)}" ${syncAttrs} tabindex="0" role="button" aria-label="${hk(aria)}" aria-expanded="${isSel ? 'true' : 'false'}">
        <title>${h(tip)}</title>
        <rect class="pill" x="${lx - pillW / 2}" y="${apexY - 9.5}" width="${pillW}" height="19" rx="9"/>
        <text x="${lx}" y="${apexY + 3.5}" text-anchor="middle" fill="var(--text-2, #b5bfe2)" font-family="var(--mono)" font-size="10">${h(lbl)}</text>
      </g>`).join('')}</g>`
      : '';

    // store boxes: kind, the whole name on up to two lines, counts
    const nodesSvg = [...pos.entries()].map(([idx, p]) => {
      const s = stores[idx];
      const m = kindMeta(s.kind);
      const isCenter = idx === centerIdx;
      const stroke = isCenter ? m.color : 'rgba(198,208,245,0.22)';
      const strokeW = isCenter ? 2.4 : 1.1;
      const fill = isCenter ? 'var(--bg, #303446)' : 'var(--surface, #292c3c)';
      const sub = s.dbd ? `DBD ${s.dbd}` : (s.cics_files?.length ? `CICS ${s.cics_files[0]}` : `${s.in || 0} in · ${s.out || 0} out`);
      const tagW = Math.max(32, m.short.length * 7 + 12);
      const lines = nameLines(s.name, NAME_LINE);
      const nameSvg = lines.map((ln, i) => `<text x="14" y="${lines.length === 1 ? 46 : 40 + i * 15}" fill="var(--text, #c6d0f5)" font-family="var(--mono)" font-size="11.5" font-weight="${isCenter ? '700' : '500'}">${h(ln)}</text>`).join('');
      const nodeAria = isCenter
        ? `${s.name} (${m.label}), selected store`
        : `${s.name} (${m.label}), center lineage here`;
      return `<g class="zl-lin-node" data-node-idx="${idx}" data-store-name="${hk(s.name)}" data-store-kind="${hk(s.kind)}" tabindex="0" role="button" aria-label="${hk(nodeAria)}" transform="translate(${p.x},${p.y})">
        <title>${h(s.name)} (${h(m.label)})${isCenter ? ' — selected store' : ' — click to center lineage here'}</title>
        <rect class="zl-lin-card" width="${NODE_W}" height="${NODE_H}" rx="10" fill="${fill}" stroke="${stroke}" stroke-width="${strokeW}"/>
        <rect x="0" y="0" width="5" height="${NODE_H}" rx="2.5" fill="${m.color}"/>
        <rect x="14" y="8" width="${tagW}" height="16" rx="8" fill="${m.bg}"/>
        <text x="${14 + tagW / 2}" y="19.5" text-anchor="middle" fill="${m.color}" font-size="9.5" font-weight="700">${h(m.short)}</text>
        <text x="${NODE_W - 10}" y="19.5" text-anchor="end" fill="var(--text-3, #a5adce)" font-size="10">${h(trunc(sub, 22))}</text>
        ${nameSvg}
      </g>`;
    }).join('');

    const w = Math.round(totalW * zoom);
    const ht = Math.round(totalH * zoom);
    const centerP = pos.get(centerIdx);
    // the detail panel reads a step box's relations like a store pair's
    const grouped = new Map([...backs]);
    for (const st of steps.values()) {
      const first = st.list[0];
      grouped.set(st.key, { s: first.s, t: first.t, list: st.list, step: st });
    }
    return {
      grouped,
      width: totalW,
      height: totalH,
      centerPos: centerP ? { x: centerP.x, y: centerP.y, w: NODE_W, h: NODE_H } : null,
      hidden: [...more.values()].reduce((a, b) => a + b, 0),
      svg: `<svg id="zl-lin-svg" class="zl-lin-svg" width="${w}" height="${ht}" viewBox="0 0 ${totalW} ${totalH}" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <marker id="zl-lin-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="rgba(140, 170, 238, .75)"/>
          </marker>
          <marker id="zl-lin-arrow-sel" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#ef9f76"/>
          </marker>
        </defs>
        ${headersSvg}
        ${laneHeadersSvg}
        ${backWiresSvg}
        ${backPillsSvg}
        ${stepWires}
        ${nodesSvg}
        ${moreSvg}
      </svg>`,
    };
  }

  Object.assign(L, {
    NAME_LINE,
    STEP_TAG,
    nameLines,
    stepKey,
    stepTitle,
    stepSub,
    buildSvgDiagram,
  });
})();
