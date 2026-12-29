// ======================= model =======================
const nodes = new Map(G.nodes.map((n) => [n.id, n]));
const mappedDatasets = new Set((G.datasets || []).filter((d) => d && d.layouts && d.layouts.length).map((d) => d.name));
const isMappedDataset = (n) => (n.dataset && mappedDatasets.has(n.dataset)) || (n.id === 'ext.datasets' && mappedDatasets.size > 0);
const files = new Map(G.files.map((f) => [f.p, f]));
// A program's link to its BMS map is an `import` (it copies the symbolic
// map), but it is the screen-to-program line: shown even where copies are off.
const screenLink = (l) => l.k === 'import' && ((files.get(String(l.b).slice(2)) || {}).kind === 'bms');
const linkShown = (l, kind) => state.kinds[kind] || screenLink(l);
const routes = G.routes || [];
const parentOf = new Map();
const kids = new Map();
const addChild = (p, item) => { parentOf.set(item, p); if (!kids.has(p)) kids.set(p, []); kids.get(p).push(item); };
const dirs = new Map();
const routesByFile = new Map();
routes.forEach((r, i) => { if (!routesByFile.has(r.f)) routesByFile.set(r.f, []); routesByFile.get(r.f).push(i); });
const chainCache = new Map();
let useTechTree = false;

const langNodes = new Set();
const devresUsers = new Map();
function rebuildModel(tech) {
  useTechTree = !!tech;
  parentOf.clear();
  kids.clear();
  dirs.clear();
  chainCache.clear();
  devresUsers.clear();
  for (const id of langNodes) nodes.delete(id);
  langNodes.clear();
  const devExtParent = { 'ext.ims': 'ims_databases', 'ext.db2': 'db2_databases' };
  const langIdOf = (l) => 'lang.' + (l || 'other').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');
  const langLabelOf = (l) => (!l ? 'Other programs' : l === 'assembler' ? 'Assembler' : l);
  const filesByNode = new Map();
  const langStats = new Map();
  const bmsFiles = [];
  for (const f of G.files) {
    let nid = (useTechTree && f.tn && nodes.has(f.tn)) ? f.tn : f.n;
    if (useTechTree && nid.startsWith('batch.')) nid = 'batch';
    if (useTechTree && f.kind === 'bms') {
      nid = 'screens_bms';
      bmsFiles.push(f);
    } else if (useTechTree && (nid === 'programs' || f.kind === 'program') && nid !== 'scripts') {
      nid = langIdOf(f.l);
      if (!langStats.has(nid)) langStats.set(nid, { label: langLabelOf(f.l), lang: f.l || 'Other', files: 0, loc: 0 });
      const st = langStats.get(nid);
      st.files += 1;
      st.loc += f.loc || 0;
    }
    if (!filesByNode.has(nid)) filesByNode.set(nid, []);
    filesByNode.get(nid).push(f);
  }
  if (useTechTree && bmsFiles.length) {
    const bmsLoc = bmsFiles.reduce((s, f) => s + (f.loc || 0), 0);
    nodes.set('screens_bms', { id: 'screens_bms', parent: null, label: 'Screens', kind: 'ui', summary: `BMS screen definitions (${bmsFiles.length} maps).`, stats: { files: bmsFiles.length, loc: bmsLoc, langs: { BMS: bmsLoc }, repos: ['.'] } });
    langNodes.add('screens_bms');
  }
  for (const [id, st] of langStats) {
    nodes.set(id, { id, parent: null, label: st.label, kind: 'service', summary: `${st.label} programs.`, stats: { files: st.files, loc: st.loc, langs: { [st.lang]: st.loc }, repos: ['.'] } });
    langNodes.add(id);
  }
  const dbParts = new Set(['ims_databases', 'db2_databases']);
  const dbRoot = (id) => { const r = String(id).split('.')[0]; return dbParts.has(r) ? r : null; };
  const hasDevres = (G.devres || []).length > 0;
  for (const n of G.nodes) {
    if (useTechTree && n.parent === 'online' && (G.screens || []).length) continue;
    if (useTechTree && n.id.startsWith('batch.')) { parentOf.set('n:' + n.id, 'n:batch'); continue; }
    if ((useTechTree || hasDevres) && dbRoot(n.id) && n.parent) { parentOf.set('n:' + n.id, 'n:' + dbRoot(n.id)); continue; }
    if (!n.parent && devExtParent[n.id] && nodes.has(devExtParent[n.id])) { parentOf.set('n:' + n.id, 'n:' + devExtParent[n.id]); continue; }
    const devP = n.parent;
    addChild(devP ? 'n:' + devP : 'root', 'n:' + n.id);
    if (useTechTree && n.id === 'online' && nodes.has('screens_bms')) addChild('root', 'n:screens_bms');
    if (useTechTree && n.id === 'programs') {
      for (const id of [...langNodes].sort()) if (id.startsWith('lang.')) addChild('root', 'n:' + id);
    }
  }
  if (hasDevres) {
    const byFull = new Map(), byShort = new Map(), shortDup = new Set();
    for (const r of G.devres || []) {
      if (!nodes.has(r.parent)) continue;
      const rid = `dr.${r.kind}.${r.name}`;
      if (nodes.has(rid)) continue;
      nodes.set(rid, { id: rid, parent: r.parent, label: r.name, kind: 'data', summary: r.summary, file: r.file, stats: { files: 1, loc: 0, langs: {}, repos: ['.'] } });
      langNodes.add(rid);
      addChild('n:' + r.parent, 'n:' + rid);
      const nid = 'n:' + rid;
      const full = String(r.name).toUpperCase();
      byFull.set(full, nid);
      const short = full.includes('.') ? full.split('.').pop() : '';
      if (short) {
        if (byShort.has(short)) { shortDup.add(short); byShort.delete(short); }
        else if (!shortDup.has(short)) byShort.set(short, nid);
      }
    }
    const seenUse = new Set();
    for (const l of G.links) {
      if (l.k !== 'data' || !l.a.startsWith('f:') || !(l.names || []).length) continue;
      const sf = files.get(l.a.slice(2));
      if (sf && (sf.kind === 'dbd' || sf.kind === 'psb' || sf.kind === 'ddl')) continue;
      for (const nm of l.names) {
        const key = String(nm).toUpperCase();
        const rid = byFull.get(key) || byShort.get(key);
        if (!rid) continue;
        const uk = `${rid}|${l.a}`;
        if (seenUse.has(uk)) continue;
        seenUse.add(uk);
        if (!devresUsers.has(rid)) devresUsers.set(rid, []);
        devresUsers.get(rid).push({ a: l.a, l });
      }
    }
  }
  if (useTechTree && !nodes.has('programs')) {
    for (const id of [...langNodes].sort()) if (id.startsWith('lang.')) addChild('root', 'n:' + id);
  }
  if (useTechTree && !nodes.has('online') && nodes.has('screens_bms')) addChild('root', 'n:screens_bms');
  if (useTechTree && nodes.has('online') && (G.screens || []).length) {
    const techDefs = [
      ['CICS', 'tx.cics', 'CICS transactions'],
      ['IMS', 'tx.ims', 'IMS transactions'],
      ['MQ', 'tx.mq', 'MQ message transactions'],
    ];
    for (const [tag, tid, desc] of techDefs) {
      const items = (G.screens || []).filter((s) => s && (s.tags || []).includes(tag));
      if (!items.length) continue;
      nodes.set(tid, { id: tid, parent: 'online', label: tag, kind: 'ui', summary: `${desc} (${items.length}).`, stats: { files: items.length, loc: 0, langs: {}, repos: ['.'] } });
      langNodes.add(tid);
      addChild('n:online', 'n:' + tid);
      items.forEach((s, idx) => {
        const lid = `${tid}.${idx}`;
        nodes.set(lid, { id: lid, parent: tid, label: s.name || s.url, kind: 'ui', summary: `${s.url} · ${s.file}`, stats: { files: 1, loc: 0, langs: {}, repos: ['.'] } });
        langNodes.add(lid);
        addChild('n:' + tid, 'n:' + lid);
      });
    }
  }
  const GROUP_AT = 24;
  function groupByNamePattern(list) {
    let rem = list.slice().sort((a, b) => (a.name || '').localeCompare(b.name || ''));
    const groups = [];
    const keyOf = (f) => (f.name || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
    const validPrefix = (p, len) => {
      if (p.length !== len) return false;
      if (len >= 4) return /^[A-Z]+$/.test(p);
      if (len === 3) return /^[A-Z][A-Z0-9]{2}$/.test(p) && !/^[A-Z]{2}0$/.test(p);
      return /^[A-Z][A-Z0-9]$/.test(p);
    };
    for (const len of [5, 4, 3, 2]) {
      const buckets = new Map();
      for (const f of rem) {
        const p = keyOf(f).slice(0, len);
        if (!validPrefix(p, len)) continue;
        if (!buckets.has(p)) buckets.set(p, []);
        buckets.get(p).push(f);
      }
      const taken = new Set();
      for (const [p, fs] of buckets) {
        if (fs.length < 2) continue;
        groups.push([p, fs]);
        fs.forEach((f) => taken.add(f));
      }
      if (taken.size) rem = rem.filter((f) => !taken.has(f));
    }
    groups.sort((a, b) => a[0].localeCompare(b[0]));
    return { groups, rest: rem };
  }
  for (const [nid, list] of filesByNode) {
    if (useTechTree && (nid === 'online' || nodes.get(nid)?.parent === 'online') && (G.screens || []).length) { list.forEach((f) => parentOf.set('f:' + f.p, 'n:online')); continue; }
    const parent = 'n:' + nid;
    if ((useTechTree || hasDevres) && dbRoot(nid)) { list.forEach((f) => parentOf.set('f:' + f.p, 'n:' + dbRoot(nid))); continue; }
    if (useTechTree && nid.startsWith('lang.') && list.length >= 6) {
      const { groups, rest } = groupByNamePattern(list);
      if (groups.length >= 2) {
        const langName = nodes.get(nid)?.label || 'Program';
        for (const [prefix, fs] of groups) {
          const gid = `${nid}.p_${prefix.toLowerCase()}`;
          const loc = fs.reduce((s, f) => s + (f.loc || 0), 0);
          const sample = fs.slice(0, 4).map((f) => f.name).join(', ') + (fs.length > 4 ? ', …' : '');
          nodes.set(gid, { id: gid, parent: nid, label: `${prefix}*`, kind: 'service', summary: `${fs.length} ${langName} programs: ${sample}.`, stats: { files: fs.length, loc, langs: { [langName]: loc }, repos: ['.'] } });
          langNodes.add(gid);
          addChild(parent, 'n:' + gid);
          fs.forEach((f) => addChild('n:' + gid, 'f:' + f.p));
        }
        rest.forEach((f) => addChild(parent, 'f:' + f.p));
        continue;
      }
    }
    if (list.length <= GROUP_AT || nid.startsWith('lang.') || (useTechTree && nid === 'batch')) { list.forEach((f) => addChild(parent, 'f:' + f.p)); continue; }
    const dirsOf = list.map((f) => dirname(f.p).split('/'));
    let common = dirsOf[0].slice();
    for (const d of dirsOf) { let i = 0; while (i < common.length && d[i] === common[i]) i++; common = common.slice(0, i); }
    const groups = new Map();
    list.forEach((f, i) => {
      const seg = dirsOf[i][common.length];
      const key = seg === undefined ? '' : [...common, seg].join('/');
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(f);
    });
    for (const [key, fs] of groups) {
      if (!key || fs.length < 2) { fs.forEach((f) => addChild(parent, 'f:' + f.p)); continue; }
      const did = `d:${nid}|${key}`;
      dirs.set(did, { node: nid, path: key, files: fs });
      addChild(parent, did);
      fs.forEach((f) => addChild(did, 'f:' + f.p));
    }
  }
  for (const f of G.files) {
    const rs = routesByFile.get(f.p) || [];
    const handlers = new Set(rs.map((i) => routes[i].h));
    rs.forEach((i) => addChild('f:' + f.p, 'r:' + i));
    (f.s || []).forEach((s, i) => { if (!handlers.has(s[0])) addChild('f:' + f.p, `s:${f.p}#${i}`); });
  }
}
rebuildModel(false);
function chain(item) {
  if (chainCache.has(item)) return chainCache.get(item);
  const out = [item];
  let p = parentOf.get(item);
  while (p && p !== 'root') { out.push(p); p = parentOf.get(p); }
  if (item !== 'root') out.push('root');
  chainCache.set(item, out);
  return out;
}
// Recent work (G.recent): the cards Claude just changed, and how many changes sit inside each part
const recentTasks = G.recent?.tasks || [];
const recentBy = new Map();
for (const it of G.recent?.items || []) { if (!parentOf.has(it.id)) continue; if (!recentBy.has(it.id)) recentBy.set(it.id, []); recentBy.get(it.id).push(it); }
const recentIn = new Map();
for (const id of recentBy.keys()) for (const a of chain(id).slice(1)) if (a !== 'root') { if (!recentIn.has(a)) recentIn.set(a, []); recentIn.get(a).push(id); }
const recentOf = (item) => recentBy.get(item.startsWith('m:') ? 'f:' + item.slice(2) : item);
const recentLabel = (list) => (list.some((x) => x.change === 'new') ? 'New' : 'Changed');
let recentShown = !!store.get('recent-hl', true);
const setRecentShown = (on) => { recentShown = on; store.set('recent-hl', on); document.body.classList.toggle('no-recent', !on); };
document.body.classList.toggle('no-recent', !recentShown);
const symOf = (item) => { const m = /^s:(.*)#(\d+)$/.exec(item); const f = files.get(m[1]); return { f, s: f.s[+m[2]] }; };
function humanize(s) { s = s.replace(/[_\-.]+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2').trim(); return s.charAt(0).toUpperCase() + s.slice(1); }

function info(item) {
  if (item === 'root') return { type: 'root', name: G.project.name, desc: G.project.summary || '', kind: 'root' };
  if (item === 'q:answer') return { type: 'answer', name: state.answer?.title || 'Answer', desc: state.answer?.question || '', kind: 'answer' };
  const t = item.slice(0, 2);
  if (t === 'n:') { const n = nodes.get(item.slice(2)); return { type: 'node', name: n.label, desc: n.summary, kind: n.kind, n }; }
  if (t === 'd:') { const d = dirs.get(item); return { type: 'dir', name: humanize(d.path.split('/').pop()), desc: `${plural(d.files.length, 'file')} in ${d.path}/`, kind: 'dir', d, path: d.path + '/' }; }
  if (t === 'f:') { const f = files.get(item.slice(2)); return { type: 'file', name: f.name, desc: f.d, kind: 'file', f, path: f.p }; }
  if (t === 'm:') { const f = files.get(item.slice(2)); return { type: 'module', name: f.name, desc: f.d, kind: 'module', f, path: f.p }; }
  if (t === 'r:') { const r = routes[+item.slice(2)]; return { type: 'route', name: r.name, desc: r.d, kind: 'route', r, f: files.get(r.f), path: `${r.m} ${r.p}` }; }
  if (t === 's:') { const { f, s } = symOf(item); return { type: 'symbol', name: s[0], desc: s[4] || '', kind: symIcon(s[1]), symKind: s[1], f, s, path: `${f.p}:${s[2]}` }; }
  return { type: 'unknown', name: item, desc: '', kind: 'misc' };
}
const connEntity = (id) => id.replace(/^x:(in|out):/, '');
const nameOf = (item) => info(item.startsWith('x:') ? connEntity(item) : item).name;
// in plain mode a file opens only when it has endpoints to show (its exports are developer detail)
const visibleKids = (item) => (kids.get(item) || []).filter((k) => technical() || !k.startsWith('s:'));
const drillable = (item) => /^(n:|d:|f:)/.test(item) && visibleKids(item).length > 0;
const methodVar = (m) => `var(--m-${m in METHODS ? m : 'ANY'})`;
function programTypeLabel(f) {
  if (!f) return 'Program';
  if (f.kind === 'exec' || f.l === 'REXX') return 'REXX';
  const l = (f.l || '').toLowerCase();
  if (l === 'cobol') return 'COBOL';
  if (l === 'pl/i' || l === 'pl1' || l === 'pli') return 'PL/I';
  if (l === 'assembler' || l === 'asm' || l === 'hlasm') return 'Assembler';
  if (l === 'sql') return 'SQL';
  if (l === 'definition') return 'Definition';
  return f.l || 'Program';
}
function businessRole(f) {
  if (!f) return 'Component';
  if (f.kind === 'bms') return 'Screen';
  if (f.kind === 'job' || f.kind === 'proc' || f.kind === 'member') return 'Batch job';
  if (f.kind === 'ddl' || f.kind === 'dbd' || f.kind === 'psb') return 'Data definition';
  if (f.kind === 'csd') return 'Configuration';
  if (f.kind === 'program' || f.kind === 'exec') return programTypeLabel(f);
  return 'Component';
}
function businessDesc(t) {
  if (!t || technical()) return t || '';
  let s = String(t)
    .replace(/^(?:COBOL|PL\/I|Assembler|REXX)\s+program\s+behind\s+the\s+/i, 'Behind the ')
    .replace(/^(?:COBOL|PL\/I|Assembler|REXX)\s+program:\s*/i, '')
    .replace(/^BMS\s+map\s+of\s+the\s+/i, 'Screen layout of the ')
    .replace(/^BMS\s+map\.\s*Connections out:.*$/i, 'Screen layout.')
    .replace(/^(?:Job|Procedure):\s*/i, '')
    .replace(/\s*Connections out:.*$/i, '')
    .trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : t;
}
function fileKindLabel(f) {
  if (!technical()) return businessRole(f);
  if (!f) return 'File';
  if (f.kind === 'bms') return 'BMS map';
  if (f.kind === 'copybook') return 'Copybook';
  if (f.kind === 'csd') return 'CICS CSD';
  if (f.kind === 'ddl') return 'DB2 DDL';
  if (f.kind === 'dbd') return 'IMS DBD';
  if (f.kind === 'psb') return 'IMS PSB';
  if (f.kind === 'proc') return 'JCL PROC';
  if (f.kind === 'job' || f.kind === 'member' || f.l === 'JCL') return 'JCL';
  return programTypeLabel(f);
}
function fileIconOf(f) {
  if (!f) return 'file';
  if (f.kind === 'bms') return 'bms';
  if (f.kind === 'copybook') return 'copybook';
  if (f.kind === 'csd') return 'csd';
  if (f.kind === 'ddl') return 'sql';
  if (f.kind === 'dbd') return 'ims';
  if (f.kind === 'psb') return 'psb';
  if (f.kind === 'proc') return 'proc';
  if (f.kind === 'job' || f.kind === 'member' || f.l === 'JCL') return 'jcl';
  if (f.kind === 'exec' || f.l === 'REXX') return 'rexx';
  const l = (f.l || '').toLowerCase();
  if (l === 'cobol') return 'cobol';
  if (l === 'pl/i' || l === 'pl1' || l === 'pli') return 'pl1';
  if (l === 'assembler' || l === 'asm' || l === 'hlasm') return 'asm';
  if (l === 'sql') return 'sql';
  if (l === 'definition' || f.kind === 'other') return 'config';
  if (l || f.kind === 'program') return 'code';
  return 'file';
}
function nodeIconOf(n) {
  if (!n) return 'misc';
  const id = n.id || '';
  if (id === 'online' || id.startsWith('tx.')) return 'tx';
  if (id === 'screens_bms') return 'bms';
  if (id === 'copybooks' || id.startsWith('copybooks.')) return 'copybook';
  if (id === 'scripts' || id.startsWith('scripts.') || id === 'lang.rexx' || id.startsWith('lang.rexx.')) return 'rexx';
  if (id === 'lang.cobol' || id.startsWith('lang.cobol.')) return 'cobol';
  if (id === 'lang.pl_i' || id.startsWith('lang.pl_i.') || id === 'lang.pl1' || id.startsWith('lang.pl1.') || id === 'lang.pli' || id.startsWith('lang.pli.')) return 'pl1';
  if (id === 'lang.assembler' || id.startsWith('lang.assembler.') || id === 'lang.asm' || id.startsWith('lang.asm.') || id === 'lang.hlasm' || id.startsWith('lang.hlasm.')) return 'asm';
  if (id === 'lang.jcl' || id.startsWith('lang.jcl.')) return 'jcl';
  if (id === 'lang.sql' || id.startsWith('lang.sql.')) return 'sql';
  if (id.startsWith('lang.')) return 'code';
  if (id === 'db2_databases' || id.startsWith('db2_databases.') || id === 'ext.db2' || id.startsWith('ext.db2.') || id.startsWith('dr.db2_table.')) return 'sql';
  if (id === 'ims_databases' || id.startsWith('ims_databases.') || id === 'ext.ims' || id.startsWith('ext.ims.') || id.startsWith('dr.ims_segment.')) return 'ims';
  if (id === 'ext.datasets' || id.startsWith('ext.datasets.') || id === 'ext.cics' || id.startsWith('ext.cics.')) return 'data';
  if (id === 'ext.missing') return 'misc';
  return n.kind;
}
const iconKey = (i) => i.type === 'node' ? nodeIconOf(i.n) : (i.type === 'file' || i.type === 'module') ? fileIconOf(i.f) : (i.type === 'symbol' || i.type === 'unknown') ? i.kind : i.type;
const colorOf = (i) => i.type === 'route' ? methodVar(i.r.m) : `var(--n-${i.type === 'symbol' ? 'symbol' : iconKey(i)})`;

function statsOf(item) {
  const i = info(item);
  if (i.type === 'node') return (useTechTree && i.n.techStats) ? i.n.techStats : i.n.stats;
  if (i.type === 'dir') return { files: i.d.files.length, loc: i.d.files.reduce((s, f) => s + f.loc, 0) };
  if (i.type === 'file' || i.type === 'module') return { files: 1, loc: i.f.loc };
  return null;
}
const nodePaths = (n) => n.paths?.length ? n.paths[0].replace(/\/\*\*$/, '') + (n.paths.length > 1 ? `  +${n.paths.length - 1}` : '') : n.hosts?.[0] || n.packages?.[0] || '';
