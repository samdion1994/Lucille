"""The map page: floorplan's viewer filled with a graph.

Follows floorplan's ``build.mjs`` and ``page-safety.mjs``: code goes into a
``<script>`` block through :func:`script_code` and the graph through
:func:`script_json`, last, so nothing in the data can be taken for one of
the page's placeholders; the page then gets a Content-Security-Policy that
runs only its own inline scripts (by hash) and lets it talk to nothing but
the server that serves it.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from pathlib import Path
from typing import Any

ASSETS = Path(__file__).parent / "assets"

_JSON_ESCAPES = {
    "<": "\\u003c",
    ">": "\\u003e",
    "&": "\\u0026",
    " ": "\\u2028",
    " ": "\\u2029",
}
_FONT_RANGES = {
    "latin": "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,"
    "U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,"
    "U+FEFF,U+FFFD",
    "latin-ext": "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,"
    "U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,"
    "U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF",
}
_FONTS = (("Inter", "inter"), ("JetBrains Mono", "jetbrains-mono"))
#: Kept on the inlined elkjs bundle (EPL-2.0 asks that recipients learn its
#: license and where its source is).
ELK_NOTICE = (
    "/*! elkjs (Eclipse Layout Kernel for JavaScript), Copyright (c) Kiel "
    "University and others. Licensed under the Eclipse Public License 2.0 "
    "(https://www.eclipse.org/legal/epl-2.0/); source: "
    "https://github.com/kieler/elkjs */\n"
)
_SCRIPT = re.compile(r"<script(\s[^>]*)?>(.*?)</script\s*>", re.DOTALL | re.IGNORECASE)
_CHARSET = re.compile(r'<meta charset="utf-8">\n?', re.IGNORECASE)
#: Viewer extensions left out: floorplan's own product waitlist, which would
#: send an email address to floorplan's service, and its Screens menu (web
#: pages), which lucille' ui/30-screens.js replaces with Screens and Jobs.
UI_SKIP = frozenset({"50-cloud.js", "30-screens.js"})
#: Viewer wording written for web apps, replaced as the page is built (the
#: vendored files stay unchanged): ui file -> [(floorplan's text, lucille')].
UI_TEXT = {
    "20-health.js": [
        (
            "We looked for keys left in the code or sent to the browser, data "
            "and parts of your app anyone on the internet can reach (Supabase "
            "tables, Firebase rules, Stripe webhooks, endpoints), leftover files "
            "and files too big to edit safely. It’s a quick check, not a "
            "security audit.",
            "We looked for members lucille could not read in full, copybooks and "
            "programs named in the code but not in the repository, CALLs "
            "through a variable, programs and copybooks nothing uses, and what "
            "lu cobol lint and lu jcl lint report. It’s a quick check, not a "
            "code review.",
        )
    ],
    "40-tour.js": [
        # lucille' tour (graph.tour) names each step's kicker and the flow it plays
        (
            "note: s.note || SC.info(s.ref).desc || '', kicker: '' }))",
            "note: s.note || SC.info(s.ref).desc || '', kicker: s.kicker || '', "
            "flow: s.flow && SC.graph.flows.some((f) => f.id === s.flow) "
            "? s.flow : undefined }))",
        ),
        ("kicker: 'Behind the scenes'", "kicker: 'Programs and batch'"),
        ("kicker: 'Outside services'", "kicker: 'Outside the programs'"),
        ("outside services`", "outside parts`"),
        (
            "<b>Screens</b> shows everything behind any page.",
            "<b>Screens</b> and <b>Jobs</b> follow any screen or job step by step.",
        ),
        (
            '<button class="btn icon tx" data-x title="Close (Esc)">',
            '<button class="btn icon tx" data-x title="Close (Esc)" '
            'aria-label="Close tour">',
        ),
        (
            '<button class="btn icon soft" data-back title="Back (←)">',
            '<button class="btn icon soft" data-back title="Back (←)" '
            'aria-label="Previous step">',
        ),
    ],
    "60-export.js": [
        (
            "const CMD = 'node floorplan/serve.mjs --export';",
            "const CMD = 'lu floorplan build';",
        ),
    ],
}

#: The glossary's terms (``10-glossary.js``), in place of floorplan's web
#: words (where "authorization" meant sign-in permissions): [display name,
#: plain explanation, aliases...], aliases whole words, a leading "="
#: matched exactly.
GLOSSARY = [
    [
        "CICS",
        "IBM's system that runs the online screens: it starts a program when someone types a transaction code and shows the screen it sends.",
        "=CICS",
    ],
    [
        "Transaction",
        "A four-character code that starts an online program in CICS, typed on a terminal or picked from a menu.",
        "transaction code",
        "transaction codes",
        "TRAN",
    ],
    [
        "BMS map",
        "The layout of one screen: its fields, headings and where each sits.",
        "BMS map",
        "BMS maps",
        "=BMS",
        "mapset",
        "mapsets",
    ],
    [
        "Batch job",
        "Work that runs on its own, often overnight, step by step, without anyone at a screen.",
        "batch job",
        "batch jobs",
        "job",
        "jobs",
    ],
    [
        "JCL",
        "The job control language that says which programs a batch job runs, in what order, and which datasets each reads and writes.",
        "=JCL",
    ],
    [
        "Step",
        "One program a batch job runs, with the datasets it is given.",
        "step",
        "steps",
    ],
    [
        "Dataset",
        "A file on the mainframe, named like ACCT.DATA.FILE: records the programs read and write.",
        "dataset",
        "datasets",
    ],
    [
        "VSAM",
        "A kind of dataset that finds a record by its key (an account number) without reading the whole file.",
        "=VSAM",
        "=KSDS",
        "=ESDS",
    ],
    [
        "GDG",
        "A dataset kept in numbered versions, one per run (today's, yesterday's...).",
        "=GDG",
        "generation",
    ],
    [
        "Copybook",
        "A shared piece of code, usually a record layout, that programs COPY in so they all read a record the same way.",
        "copybook",
        "copybooks",
    ],
    [
        "Record layout",
        "The list of fields in one record of a dataset or table, with their sizes and types.",
        "record layout",
        "record layouts",
    ],
    [
        "COBOL",
        "The programming language most mainframe business programs are written in.",
        "=COBOL",
    ],
    [
        "DB2",
        "IBM's relational database on the mainframe: data in tables, read with SQL.",
        "=DB2",
        "DB2 table",
        "DB2 tables",
    ],
    [
        "IMS",
        "IBM's older hierarchical database (and transaction manager): records kept as segments under a parent.",
        "=IMS",
        "segment",
        "segments",
    ],
    [
        "XCTL",
        "A CICS command that hands control to another program for good: the user moves to another screen.",
        "=XCTL",
    ],
    [
        "LINK",
        "A CICS command that calls another program and comes back when it is done.",
        "=LINK",
    ],
    [
        "CALL",
        "A program running another program and getting control back when it is done.",
        "=CALL",
    ],
    [
        "CSD",
        "The CICS definitions: which transaction starts which program, and which files CICS opens.",
        "=CSD",
        "DFHCSDUP",
    ],
    [
        "Scheduler",
        "The tool (CA-7, Control-M) that starts batch jobs at set times and in order.",
        "scheduler",
        "=CA-7",
        "Control-M",
    ],
    [
        "Utility",
        "A program IBM or a vendor ships (SORT, IDCAMS, IEBGENER) that batch jobs use to copy, sort or define datasets.",
        "utility",
        "utilities",
        "=IDCAMS",
        "=SORT",
        "=IEBGENER",
    ],
]
_GLOSSARY = re.compile(r"(  const TERMS = \[\n).*?(\n  \];\n)", re.DOTALL)


#: lucille' changes to the viewer page itself, made as the page is built (the
#: vendored viewer.html stays unchanged): [(floorplan's code, lucille')], each
#: old text found exactly once.
#:
#: A flow plays on a board of its own steps (the board an Ask answer's
#: walkthrough plays on), laid out once, instead of opening the part that
#: holds each step: a part of a big repository holds hundreds of members,
#: which the layout takes minutes to place, for every step. The board also
#: shows the data the steps use (a flow's ``data``), and a flow can be one
#: of ``more_flows`` (a screen's journey, a job's steps) the Flows menu does
#: not list.
VIEWER_TEXT = [
    (
        "function startFlow(id) { const f = G.flows.find((x) => x.id === id); "
        "if (!f) return; state.flow = { f, i: 0 }; flowStep(); }",
        "function startFlow(id) { const f = G.flows.find((x) => x.id === id) "
        "|| (G.more_flows || []).find((x) => x.id === id); "
        "if (!f) return; "
        "const ids = [...new Set([...f.steps.map((s) => s.ref), ...(f.data || [])])]"
        ".filter((x) => Q.exists(x)); "
        "if (!ids.length) { state.flow = { f, i: 0 }; flowStep(); return; } "
        "state.answer = { title: f.title, question: f.description || '', answer: '', "
        "items: ids.map((x) => ({ id: x, note: '' })), "
        "steps: f.steps.map((s) => ({ id: s.ref, note: s.note || '' })), "
        "followups: [], kind: 'Flow' }; "
        "state.container = 'q:flow'; "  # not the board: the new board is drawn
        "state.flow = { f, i: 0, inPlace: true }; flowStep(); }",
    ),
    (
        # the flow took the board over: "Show answer board" shows the answer
        "sheet.querySelector('[data-act=\"board\"]')?.addEventListener("
        "'click', () => go('q:answer'));",
        "sheet.querySelector('[data-act=\"board\"]')?.addEventListener("
        "'click', () => { state.answer = askState.last; "
        "go('q:answer', { force: true }); });",
    ),
    (
        # web words: what a box of the map is, in mainframe words
        "const KIND_LABEL = new Proxy(",
        "const ZL_KIND = { ui: 'Online', worker: 'Batch', service: 'Programs', "
        "library: 'Copybooks', data: 'Data definitions', external: 'Outside the "
        "programs', feature: 'Group', config: 'Other members', script: 'Execs' };\n"
        "const KIND_LABEL = new Proxy(",
    ),
    (
        "i.type === 'node' ? i.kind.charAt(0).toUpperCase() + i.kind.slice(1) :",
        "i.type === 'node' ? (ZL_KIND[i.kind] || i.kind.charAt(0).toUpperCase() "
        "+ i.kind.slice(1)) :",
    ),
    (
        "const kind = i.type === 'node' ? i.kind : i.type === 'symbol' ? "
        "i.symKind : i.type === 'route' ? 'Endpoint' :",
        "const kind = i.type === 'node' ? ZL_KIND[i.kind] || i.kind : i.type === "
        "'symbol' ? i.symKind : i.type === 'route' ? 'Transaction' :",
    ),
    (
        # search also finds screens by their heading and the fields of each
        # dataset's record layout (found on the dataset's card)
        "  ...routes.map((r, i) => ({ id: 'r:' + i, name: r.name,",
        "  ...(G.screens || []).map((s) => ({ id: 'f:' + s.file, name: s.name, "
        "desc: s.description || '', path: s.url, kind: 'screen', w: 4 })),\n"
        "  ...(() => { const out = [], seen = new Set(); "
        "const card = new Map(G.nodes.filter((n) => n.dataset)"
        ".map((n) => [n.dataset, 'n:' + n.id])); "
        "for (const d of G.datasets || []) { const id = card.get(d.name); "
        "if (!id) continue; "
        "for (const l of d.layouts || []) for (const r of l.records || []) "
        "for (const v of r.views || []) for (const f of v.fields || []) { "
        "const k = f.n + ' ' + d.name; if (seen.has(k)) continue; seen.add(k); "
        "out.push({ id, name: f.n, desc: `A field of ${d.name}${f.pic ? "
        "' (PIC ' + f.pic + ')' : ''}`, path: d.name, kind: 'field', w: 1 }); } } "
        "return out; })(),\n"
        "  ...routes.map((r, i) => ({ id: 'r:' + i, name: r.name,",
    ),
    (
        # an answer is announced, so ui/80-ask.js can keep it
        "followups: (raw.followups || []).map(String), question };\n"
        "  askState.last = a;",
        "followups: (raw.followups || []).map(String), question };\n"
        "  askState.last = a; window.dispatchEvent(new CustomEvent('zl-answer', "
        "{ detail: a }));",
    ),
    (
        # progress in words: the member, not its path; no commands
        "function showProgress(question, lines) {",
        "function showProgress(question, lines) { lines = lines.map((l) => "
        "String(l).replace(/^Reading (\\S+)$/, (m, p) => { const f = G.files.find("
        "(x) => x.p === p || p.endsWith('/' + x.p)); return 'Reading ' + (f ? f.name "
        "+ (f.d ? ' (' + f.d.split(':')[0] + ')' : '') : p.split('/').pop()); })"
        '.replace(/^Searching code for "(.*)"$/, \'Looking for "$1" in the code\')'
        ".replace(/^Listing .*/, 'Finding the members to read')"
        ".replace(/^Running a command$/, 'Checking the code')); ",
    ),
    (
        "<span class=\"rk\">${h(it.kind === 'route' ? ii.r.p : it.kind)}</span>",
        "<span class=\"rk\">${h(it.kind === 'route' ? ii.r.p : it.kind === 'file' "
        "? fileKindLabel(ii.f) : ZL_KIND[it.kind] || it.kind)}</span>",
    ),
    (
        'aria-label="Search files, routes, modules"',
        'aria-label="Search screens, programs, jobs, datasets"',
    ),
    (
        '<span class="st">Search files, routes, modules</span>',
        '<span class="st">Search screens, programs, jobs, datasets</span>',
    ),
    ("size = sub ? plural(sub, 'module') :", "size = sub ? plural(sub, 'group') :"),
    (
        "size = nr ? plural(nr, 'endpoint') : ''",
        "size = nr ? plural(nr, 'transaction') : ''",
    ),
    (
        "${eps.length ? ` · ${plural(eps.length, 'endpoint')}` : ''}",
        "${eps.length ? ` · ${plural(eps.length, 'transaction')}` : ''}",
    ),
    (
        "` across ${plural(eps.length, 'endpoint')}`",
        "` across ${plural(eps.length, 'transaction')}`",
    ),
    ("i.type === 'route' ? 'endpoint'", "i.type === 'route' ? 'transaction'"),
    (
        "label: i.type === 'route' ? 'Copy endpoint' : 'Copy path'",
        "label: i.type === 'route' ? 'Copy transaction' : 'Copy path'",
    ),
    (
        "{ label: 'Apps people use', hint: 'what users and staff open', "
        "kinds: ['ui'] },",
        "{ label: 'Business areas', hint: 'what people do on the screens', "
        "kinds: ['ui'] },",
    ),
    (
        "{ label: 'Behind the scenes', hint: 'servers, background work, shared code',",
        "{ label: 'Batch and shared code', hint: 'jobs, programs, copybooks and "
        "definitions',",
    ),
    (
        "{ label: 'Outside services', hint: 'other companies your app relies on', "
        "kinds: ['external'] },",
        "{ label: 'Data and outside programs', hint: 'datasets, tables and IBM "
        "or vendor programs', kinds: ['external'] },",
    ),
    ("<h3>Systems <span", "<h3>Parts <span"),
    (
        "<span class=\"kind\">${PLAN ? 'Blueprint' : 'Codebase'}</span>",
        "<span class=\"kind\">${PLAN ? 'Blueprint' : 'Application'}</span>",
    ),
    (
        "<div><b>${fmt(routes.length)}</b><span>endpoints</span></div>",
        "<div><b>${fmt((G.screens || []).length || routes.length)}</b>"
        "<span>screens</span></div>",
    ),
    (
        # members without a header comment are many and normal: no warning
        '${undescribed ? `<div class="callout">${undescribed} files and '
        "endpoints still use generated names. Run the skill again to describe "
        "them.</div>` : ''}",
        "",
    ),
    ("listSec('Endpoints', (routesByFile", "listSec('Transactions', (routesByFile"),
    ("listSec('Endpoints', eps.map", "listSec('Transactions', eps.map"),
    ("rowFor('n:' + owner.id, 'module')", "rowFor('n:' + owner.id, 'part')"),
    (
        "<div><b>${nr}</b><span>endpoints</span></div>",
        "<div><b>${nr}</b><span>transactions</span></div>",
    ),
    (
        "<div><b>${(routesByFile.get(f.p) || []).length}</b><span>endpoints</span>",
        "<div><b>${(routesByFile.get(f.p) || []).length}</b><span>transactions</span>",
    ),
]


#: Hooks for the map's modes (``ui/10-modes.js``), which stand in for
#: floorplan's "Show technical detail" switch: whether the viewer shows
#: technical detail, which top-level parts it hides, and the mode an Ask-bar
#: question is asked in (``serve.py`` words the answer for that reader).
VIEWER_TEXT += [
    (
        "const technical = () => technicalFlag;",
        "const technical = () => (window.ZL_TECHNICAL ? window.ZL_TECHNICAL() "
        ": technicalFlag);",
    ),
    (
        "const visibleKids = (item) => (kids.get(item) || []).filter((k) => "
        "technical() || !k.startsWith('s:'));",
        "const visibleKids = (item) => (kids.get(item) || []).filter((k) => "
        "(technical() || !k.startsWith('s:')) && !(item === 'root' && "
        "window.ZL_HIDDEN && window.ZL_HIDDEN(k)));",
    ),
    ("  L.appendChild(techRow());\n", ""),
    (
        "body: JSON.stringify({ question, mode, session: mode === 'ask' ? "
        "askState.session : undefined }),",
        "body: JSON.stringify({ question, mode, session: mode === 'ask' ? "
        "askState.session : undefined, audience: window.ZL_MODE ? "
        "window.ZL_MODE() : undefined }),",
    ),
]

#: Two members that only meet through a dataset (one writes what the other
#: reads) are linked ``data`` file to file with ``handoff`` set (a program's
#: link to a table's DDL member is not one). They do not use each other, so a
#: member's panel lists them under "Shares data with", saying which side
#: writes, rather than under "Used by" / "Depends on".
VIEWER_TEXT += [
    (
        "    html += listSec('Used by', inL.map((l) => rowL(l, l.a)));\n"
        "    html += listSec('Depends on', outL.map((l) => rowL(l, l.b)));\n",
        "    const shared = (l) => l.k === 'data' && l.handoff;\n"
        "    const via = (l) => h((l.names || []).slice(0, 2).join(', '));\n"
        "    const shareRow = (other, note) => rowFor(other, note, 'var(--k-data)');\n"
        "    html += listSec('Used by', inL.filter((l) => !shared(l))"
        ".map((l) => rowL(l, l.a)));\n"
        "    html += listSec('Depends on', outL.filter((l) => !shared(l))"
        ".map((l) => rowL(l, l.b)));\n"
        "    html += listSec('Shares data with', ["
        "...inL.filter(shared).map((l) => shareRow(l.a, 'Writes ' + via(l))),"
        " ...outL.filter(shared).map((l) => shareRow(l.b, 'Reads ' + via(l)))]);\n",
    ),
]

#: lucille' own logo (Lucille, the maintainer's dog, ``brand/``) in the header
#: and the browser tab. floorplan's white logo stays on the "Made with
#: Floorplan" credit of an exported map, the only mark the viewer still inverts
#: on the light theme.
BRAND = Path(__file__).parent / "brand"
VIEWER_TEXT += [
    (
        ':root[data-theme="light"] .mark { filter: invert(1); }',
        ':root[data-theme="light"] #madewith .mark { filter: invert(1); }',
    ),
    (
        '<img class="mark" src="__FLOORPLAN_LOGO__" alt="Floorplan" title="Floorplan">',
        '<img class="mark" src="__LUCILLE_LOGO__" alt="Lucille" title="Lucille">',
    ),
    (
        "const logo = $('.brand .mark').cloneNode();",
        "const logo = $('.brand .mark').cloneNode(); logo.src = '__FLOORPLAN_LOGO__';",
    ),
    (
        # Ignore map keyboard shortcuts while a Stitch shell view or command
        # palette covers the canvas, or focus is inside a form control; close
        # #modal on Escape
        "window.addEventListener('keydown', (ev) => {\n"
        "  if (pal.classList.contains('open') || ev.target.tagName === 'INPUT') return;",
        "window.addEventListener('keydown', (ev) => {\n"
        "  if (ev.defaultPrevented) return;\n"
        "  if ($('#modal').classList.contains('open')) {\n"
        "    if (ev.key === 'Escape') { ev.preventDefault(); "
        "$('#modal [data-close]')?.click(); }\n"
        "    return;\n"
        "  }\n"
        "  const t = ev.target;\n"
        "  if (document.body.classList.contains('zl-shell-active') || "
        "document.getElementById('zl-cmd-palette')?.hidden === false || "
        "pal.classList.contains('open') || (t && (/^(INPUT|TEXTAREA|SELECT)$/"
        ".test(t.tagName || '') || t.isContentEditable))) return;",
    ),
    (
        # Avoid duplicate X button on final flow step and label prev/next buttons
        "    <button class=\"btn icon\" id=\"fl-prev\" ${i === 0 ? 'disabled' : ''}>"
        "${iconI('left')}</button>"
        '<button class="btn icon" id="fl-next">'
        "${iconI(i >= f.steps.length - 1 ? 'x' : 'right')}</button>"
        '<button class="btn icon" id="fl-x" title="Exit">${iconI(\'x\')}</button>`;',
        '    <button class="btn icon" id="fl-prev" title="Previous step" '
        "aria-label=\"Previous step\" ${i === 0 ? 'disabled' : ''}>"
        "${iconI('left')}</button>"
        '${i >= f.steps.length - 1 ? \'<button class="btn soft" id="fl-next" '
        'title="Finish walkthrough" aria-label="Finish walkthrough">Done</button>\' '
        ': `<button class="btn icon" id="fl-next" title="Next step" '
        "aria-label=\"Next step\">${iconI('right')}</button>`}"
        '<button class="btn icon" id="fl-x" title="Exit" aria-label="Exit">'
        "${iconI('x')}</button>`;",
    ),
    (
        # Allow flow progress dots to shrink on 15+ step flows
        "#flowbar .dots i { width: 18px; height: 3px; border-radius: 2px; "
        "background: rgba(var(--ink), .12); transition: background .3s var(--ease); }",
        "#flowbar .dots i { flex: 1; max-width: 18px; min-width: 4px; height: 3px; "
        "border-radius: 2px; background: rgba(var(--ink), .12); "
        "transition: background .3s var(--ease); }",
    ),
    (
        # Mainframe wording in the search palette input
        'placeholder="Search by name, description, path or route…"',
        'placeholder="Search programs, transactions, copybooks, datasets…"',
    ),
    (
        # Subtract left sidebar width when clamping right inspector resize width
        "const setPanelWidth = (w) => { document.documentElement.style.setProperty("
        "'--panel-w', `${clamp(Math.round(w), 300, Math.min(720, innerWidth - 360))}px`"
        "); };",
        "const setPanelWidth = (w) => { "
        "const sideW = document.body.classList.contains('zl-has-sidebar') "
        "? (parseFloat(getComputedStyle(document.documentElement)"
        ".getPropertyValue('--zl-side-w')) || 0) : 0; "
        "const maxW = Math.max(300, Math.min(720, innerWidth - sideW - 360)); "
        "document.documentElement.style.setProperty("
        "'--panel-w', `${clamp(Math.round(w), 300, maxW)}px`); };",
    ),
    (
        # Clamp the inspector again when the room for it changes: the window
        # resizes, or the Stitch sidebar collapses or expands (a class on
        # <html> or <body>); the stored width comes back once there is room
        "setPanelWidth(store.get('panelWidth', 360));",
        "setPanelWidth(store.get('panelWidth', 360));\n"
        "const reclampPanel = () => setPanelWidth(store.get('panelWidth', 360));\n"
        "addEventListener('resize', reclampPanel);\n"
        "{ const mo = new MutationObserver(reclampPanel); "
        "for (const el of [document.documentElement, document.body]) "
        "mo.observe(el, { attributes: true, attributeFilter: ['class'] }); }",
    ),
    (
        # the Stitch shell switched the Ask provider: the map's Ask bar starts
        # over on it, and drops the old provider's conversation
        "askEngine: () => askState.engine,",
        "askEngine: () => askState.engine, refreshEngine: () => { "
        "askState.epoch = (askState.epoch || 0) + 1; askState.session = null; "
        "if (askState.busy) cancelAsk(); detectEngine(); },",
    ),
    (
        "async function askViaCli(question, progress, mode = 'ask') {\n",
        "async function askViaCli(question, progress, mode = 'ask') {\n"
        "  const epoch = askState.epoch;\n",
    ),
    (
        # an answer from the provider in use before a switch starts no
        # conversation with the new one
        "if (mode === 'ask') askState.session = data.session || askState.session;",
        "if (mode === 'ask' && epoch === askState.epoch) askState.session = "
        "data.session || askState.session;",
    ),
    (
        # forward live refresh status updates from the single SSE stream to ui/97-status-refresh.js
        "  es.addEventListener('reload', reload);",
        "  es.addEventListener('reload', reload);\n"
        "  es.addEventListener('refresh', (ev) => { try { "
        "window.dispatchEvent(new CustomEvent('zl-refresh', "
        "{ detail: JSON.parse(ev.data) })); } catch {} });\n"
        # sent on every (re)connect: a reload missed while the stream was
        # down leaves this page on an older graph
        "  es.addEventListener('graph', (ev) => { try { "
        "const sha = JSON.parse(ev.data).sha; "
        "if (S.graphSha && sha && sha !== S.graphSha) reload(); } catch {} });",
    ),
    (
        # Replace leaked upstream serve.mjs commands with Lucille CLI commands
        "(run node floorplan/serve.mjs)",
        "(run lu floorplan serve)",
    ),
    (
        "From the codebase root run <code>node floorplan/serve.mjs</code>",
        "From the codebase root run <code>lu floorplan serve</code>",
    ),
    (
        "then restart <code>serve.mjs</code>.",
        "then restart <code>lu floorplan serve</code>.",
    ),
    (
        "then run <code>node floorplan/serve.mjs</code> in the codebase.",
        "then run <code>lu floorplan serve</code> in the codebase.",
    ),
    (
        "copy('node floorplan/serve.mjs',",
        "copy('lu floorplan serve',",
    ),
    (
        # Missing ARIA labels on vendored zoom and Ask controls
        '<button id="z-out" title="Zoom out (−)">',
        '<button id="z-out" title="Zoom out (−)" aria-label="Zoom out">',
    ),
    (
        '<button id="z-fit" title="Fit to screen (F)">',
        '<button id="z-fit" title="Fit to screen (F)" aria-label="Fit map to view">',
    ),
    (
        '<button id="z-in" title="Zoom in (+)">',
        '<button id="z-in" title="Zoom in (+)" aria-label="Zoom in">',
    ),
    (
        '<input id="ask-input" placeholder="Ask anything about this codebase…" '
        'spellcheck="false">',
        '<input id="ask-input" aria-label="Ask a question about this codebase" '
        'placeholder="Ask anything about this codebase…" spellcheck="false">',
    ),
    (
        '<button id="ask-send" type="submit" title="Ask" disabled>',
        '<button id="ask-send" type="submit" title="Ask" '
        'aria-label="Send question" disabled>',
    ),
    (
        "  askSend.title = b ? 'Stop' : 'Ask';",
        "  askSend.title = b ? 'Stop' : 'Ask';\n"
        "  askSend.setAttribute('aria-label', b ? 'Stop' : 'Send question');",
    ),
    (
        '<input id="search" placeholder="Search programs, transactions, '
        'copybooks, datasets…" autocomplete="off" spellcheck="false">',
        '<input id="search" aria-label="Search programs, transactions, copybooks, '
        'and datasets" placeholder="Search programs, transactions, '
        'copybooks, datasets…" autocomplete="off" spellcheck="false">',
    ),
    (
        # Do not trigger hidden ELK re-layout on Stitch shell Back/Forward navigation
        "window.addEventListener('popstate', () => { const { v, s } = readHash(); "
        "go(v, { select: s, push: false }); });",
        "window.addEventListener('popstate', () => { "
        "if (/^#view=(?!map$)/.test(location.hash)) return; "
        "const { v, s } = readHash(); go(v, { select: s, push: false }); });",
    ),
    (
        # Landmark roles for flowbar, toast, modal, palette, and header menus
        '<div id="flowbar" class="glass" hidden></div>',
        '<div id="flowbar" class="glass" role="region" '
        'aria-label="Flow walkthrough" hidden></div>',
    ),
    (
        '<div id="modal"><div class="box glass"></div></div>',
        '<div id="modal" role="dialog" aria-modal="true" '
        'aria-labelledby="modal-title"><div class="box glass"></div></div>',
    ),
    (
        '<div id="toast" class="glass"></div>',
        '<div id="toast" class="glass" role="status" aria-live="polite"></div>',
    ),
    (
        '<div id="palette"><div class="box glass">',
        '<div id="palette" role="dialog" aria-modal="true" '
        'aria-label="Search map"><div class="box glass">',
    ),
    (
        '<button class="btn" id="flows-btn" aria-label="Flows">',
        '<button class="btn" id="flows-btn" aria-label="Flows" '
        'aria-haspopup="true" aria-expanded="false">',
    ),
    (
        '<button class="btn icon" id="filters-btn" title="Connection types" '
        'aria-label="Connection types">',
        '<button class="btn icon" id="filters-btn" title="Connection types" '
        'aria-label="Connection types" aria-haspopup="true" aria-expanded="false">',
    ),
    (
        # Sync aria-expanded on Flows and Connection types menu triggers
        "const legendEl = $('#legend');\n"
        "$('#flows-btn').onclick = (ev) => { ev.stopPropagation(); "
        "legendEl.classList.remove('open'); fm.classList.toggle('open'); };\n"
        "$('#filters-btn').onclick = (ev) => { ev.stopPropagation(); "
        "fm.classList.remove('open'); legendEl.classList.toggle('open'); };\n"
        "legendEl.addEventListener('click', (ev) => ev.stopPropagation());\n"
        "window.addEventListener('click', () => { fm.classList.remove('open'); "
        "legendEl.classList.remove('open'); });",
        "const legendEl = $('#legend');\n"
        "const syncMenuAria = () => {\n"
        "  $('#flows-btn')?.setAttribute('aria-expanded', "
        "String(fm.classList.contains('open')));\n"
        "  $('#filters-btn')?.setAttribute('aria-expanded', "
        "String(legendEl.classList.contains('open')));\n"
        "};\n"
        "{ const mo = new MutationObserver(syncMenuAria); "
        "mo.observe(fm, { attributes: true, attributeFilter: ['class'] }); "
        "mo.observe(legendEl, { attributes: true, attributeFilter: ['class'] }); }\n"
        "$('#flows-btn').onclick = (ev) => { ev.stopPropagation(); "
        "legendEl.classList.remove('open'); fm.classList.toggle('open'); "
        "syncMenuAria(); };\n"
        "$('#filters-btn').onclick = (ev) => { ev.stopPropagation(); "
        "fm.classList.remove('open'); legendEl.classList.toggle('open'); "
        "syncMenuAria(); };\n"
        "legendEl.addEventListener('click', (ev) => ev.stopPropagation());\n"
        "window.addEventListener('click', () => { fm.classList.remove('open'); "
        "legendEl.classList.remove('open'); syncMenuAria(); });",
    ),
    (
        # Restore focus and sync menu aria-expanded when Escape closes open menus
        "if (!ctxEl.hidden || fm.classList.contains('open') || "
        "legendEl.classList.contains('open')) { closeMenu(); "
        "fm.classList.remove('open'); legendEl.classList.remove('open'); }",
        "if (!ctxEl.hidden || fm.classList.contains('open') || "
        "legendEl.classList.contains('open')) { "
        "const ret = fm.contains(document.activeElement) ? $('#flows-btn') : "
        "legendEl.contains(document.activeElement) ? $('#filters-btn') : null; "
        "closeMenu(); fm.classList.remove('open'); legendEl.classList.remove('open'); "
        "syncMenuAria(); ret?.focus({ preventScroll: true }); }",
    ),
    (
        # Restore focus when closing #palette
        "function openPalette() { pal.classList.add('open'); sInput.value = ''; "
        "runSearch(); setTimeout(() => sInput.focus(), 0); }\n"
        "function closePalette() { pal.classList.remove('open'); }",
        "let palReturn = null;\n"
        "function openPalette() { palReturn = document.activeElement; "
        "pal.classList.add('open'); sInput.value = ''; runSearch(); "
        "setTimeout(() => sInput.focus(), 0); }\n"
        "function closePalette() { pal.classList.remove('open'); "
        "const r = palReturn; palReturn = null; "
        "if (r && r.isConnected && typeof r.focus === 'function') "
        "r.focus({ preventScroll: true }); }",
    ),
    (
        # Move focus into #modal on open and restore it on close
        "function showModal({ title = '', html = '', actions = [] } = {}) {\n"
        "  const m = $('#modal'), box = m.querySelector('.box');\n"
        '  box.innerHTML = `<h2>${h(title)}</h2><div class="mb">${html}</div>'
        '<div class="ma">${actions.map((a, i) => `<button class="btn '
        "${a.primary ? 'primary' : 'soft'}\" data-mi=\"${i}\">"
        "${a.icon ? iconI(a.icon) : ''}${h(a.label)}</button>`).join('')}"
        '<button class="btn" data-close>Close</button></div>`;\n'
        "  const close = () => m.classList.remove('open');\n"
        "  box.querySelectorAll('[data-mi]').forEach((b) => b.onclick = () => { "
        "const a = actions[+b.dataset.mi]; if (a.onClick?.(close) !== false && "
        "!a.keepOpen) close(); });\n"
        "  box.querySelector('[data-close]').onclick = close;\n"
        "  m.onmousedown = (ev) => { if (ev.target === m) close(); };\n"
        "  m.classList.add('open');\n"
        "  return { close, el: box };\n"
        "}",
        "function showModal({ title = '', html = '', actions = [] } = {}) {\n"
        "  const m = $('#modal'), box = m.querySelector('.box');\n"
        "  const prevFocus = document.activeElement;\n"
        '  box.innerHTML = `<h2 id="modal-title">${h(title)}</h2>'
        '<div class="mb">${html}</div>'
        '<div class="ma">${actions.map((a, i) => `<button type="button" '
        "class=\"btn ${a.primary ? 'primary' : 'soft'}\" data-mi=\"${i}\">"
        "${a.icon ? iconI(a.icon) : ''}${h(a.label)}</button>`).join('')}"
        '<button type="button" class="btn" data-close>Close</button></div>`;\n'
        "  const close = () => { if (!m.classList.contains('open')) return; "
        "m.classList.remove('open'); "
        "if (prevFocus && prevFocus.isConnected && "
        "typeof prevFocus.focus === 'function') "
        "prevFocus.focus({ preventScroll: true }); };\n"
        "  box.querySelectorAll('[data-mi]').forEach((b) => b.onclick = () => { "
        "const a = actions[+b.dataset.mi]; if (a.onClick?.(close) !== false && "
        "!a.keepOpen) close(); });\n"
        "  box.querySelector('[data-close]').onclick = close;\n"
        "  m.onmousedown = (ev) => { if (ev.target === m) close(); };\n"
        "  m.classList.add('open');\n"
        "  box.tabIndex = -1;\n"
        "  setTimeout(() => { (box.querySelector('button, [href], input, select, "
        'textarea, [tabindex]:not([tabindex="-1"])\') || box)'
        ".focus({ preventScroll: true }); }, 0);\n"
        "  return { close, el: box };\n"
        "}",
    ),
    (
        # Keyboard activation and ARIA labels for #flowmenu items and delete button
        "  fm.innerHTML = G.flows.map((f) => f.custom && !EXPORTED\n"
        '    ? `<div class="r custom" data-flow="${hk(f.id)}"><div class="rt">'
        '<b>${h(f.title)}<span class="yours">yours</span></b>'
        "<span>${f.steps.length} steps${f.description ? ' · ' + "
        "h(f.description) : ''}</span></div><button class=\"del\" "
        'data-del="${hk(f.id)}" title="Delete flow">${iconI(\'x\')}</button>'
        "</div>`\n"
        '    : `<div class="r" data-flow="${hk(f.id)}"><b>${h(f.title)}</b>'
        "<span>${f.steps.length} steps${f.description ? ' · ' + "
        "h(f.description) : ''}</span></div>`).join('')\n"
        "    + (EXPORTED ? (G.flows.length ? '' : '<div class=\"r\" "
        'style="cursor:default"><span>No flows in this copy.</span></div>\') : '
        "(G.flows.length ? '<div class=\"mi-sep\"></div>' : '')\n"
        "    + `<div class=\"r new\" data-new>${iconI('spark')}"
        "<b>Request a new flow…</b></div>`);\n"
        "  fm.querySelectorAll('[data-flow]').forEach((r) => r.onclick = () => { "
        "fm.classList.remove('open'); startFlow(r.dataset.flow); });\n"
        "  fm.querySelectorAll('[data-del]').forEach((b) => b.onclick = (ev) => { "
        "ev.stopPropagation(); deleteCustomFlow(b.dataset.del); });\n"
        "  const nf = fm.querySelector('[data-new]'); if (nf) nf.onclick = "
        "showFlowForm;",
        "  fm.innerHTML = G.flows.map((f) => f.custom && !EXPORTED\n"
        '    ? `<div class="r custom" data-flow="${hk(f.id)}" tabindex="0" '
        'role="button"><div class="rt"><b>${h(f.title)}<span class="yours">'
        "yours</span></b><span>${f.steps.length} steps${f.description ? ' · ' + "
        'h(f.description) : \'\'}</span></div><button type="button" class="del" '
        'data-del="${hk(f.id)}" title="Delete flow" aria-label="Delete flow">'
        "${iconI('x')}</button></div>`\n"
        '    : `<div class="r" data-flow="${hk(f.id)}" tabindex="0" '
        'role="button"><b>${h(f.title)}</b><span>${f.steps.length} steps'
        "${f.description ? ' · ' + h(f.description) : ''}</span></div>`).join('')\n"
        "    + (EXPORTED ? (G.flows.length ? '' : '<div class=\"r\" "
        'style="cursor:default"><span>No flows in this copy.</span></div>\') : '
        "(G.flows.length ? '<div class=\"mi-sep\"></div>' : '')\n"
        '    + `<div class="r new" data-new tabindex="0" role="button">'
        "${iconI('spark')}<b>Request a new flow…</b></div>`);\n"
        "  const onKey = (el, fn) => el.addEventListener('keydown', (ev) => { "
        "if (ev.target.closest('button')) { "
        "if (ev.key === 'Enter' || ev.key === ' ') ev.stopPropagation(); return; } "
        "if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); "
        "ev.stopPropagation(); fn(); } });\n"
        "  fm.querySelectorAll('[data-flow]').forEach((r) => { "
        "const run = () => { fm.classList.remove('open'); "
        "startFlow(r.dataset.flow); }; r.onclick = run; onKey(r, run); });\n"
        "  fm.querySelectorAll('[data-del]').forEach((b) => b.onclick = (ev) => { "
        "ev.stopPropagation(); deleteCustomFlow(b.dataset.del); });\n"
        "  const nf = fm.querySelector('[data-new]'); "
        "if (nf) { nf.onclick = showFlowForm; onKey(nf, showFlowForm); }",
    ),
    (
        # Keyboard focus styles for #flowmenu items, custom delete button, and #panel rows
        "#flowmenu .r:hover { background: rgba(var(--ink), .07); }",
        "#flowmenu .r:hover, #flowmenu .r:focus-visible { "
        "background: rgba(var(--ink), .07); } "
        "#flowmenu .r:focus-visible { outline: 2px solid var(--ring); "
        "outline-offset: -2px; }",
    ),
    (
        "#flowmenu .r:hover .del { opacity: 1; }",
        "#flowmenu .r:hover .del, #flowmenu .r:focus-within .del { opacity: 1; }",
    ),
    (
        ".row:hover { background: rgba(var(--ink), .06); }",
        ".row:hover, .row:focus-visible { background: rgba(var(--ink), .06); } "
        ".row:focus-visible { outline: 2px solid var(--ring); outline-offset: -2px; }",
    ),
    (
        # Keyboard activation for #panel clickable rows and stopFlow() on "Back to map"
        "  panel.querySelectorAll('[data-go]').forEach((a) => "
        "a.addEventListener('click', (ev) => { ev.preventDefault(); "
        "reveal(a.dataset.go); }));\n"
        "  panel.querySelectorAll('[data-open]').forEach((a) => "
        "a.addEventListener('click', (ev) => { ev.preventDefault(); "
        "open(a.dataset.open); }));\n"
        "  panel.querySelectorAll('[data-flow]').forEach((a) => "
        "a.addEventListener('click', (ev) => { ev.preventDefault(); "
        "startFlow(a.dataset.flow); }));\n"
        "  panel.querySelectorAll('[data-sel]').forEach((a) => "
        "a.addEventListener('click', (ev) => { ev.preventDefault(); "
        "select(a.dataset.sel); centerOn(a.dataset.sel); }));\n"
        "  panel.querySelector('[data-goroot]')?.addEventListener('click', "
        "() => go('root'));",
        "  const wirePanelRow = (a, fn) => {\n"
        "    a.addEventListener('click', (ev) => { ev.preventDefault(); fn(); });\n"
        "    if (a.tagName === 'A' && !a.hasAttribute('href')) {\n"
        "      if (!a.hasAttribute('tabindex')) a.setAttribute('tabindex', '0');\n"
        "      if (!a.hasAttribute('role')) a.setAttribute('role', 'button');\n"
        "      a.addEventListener('keydown', (ev) => {\n"
        "        if (ev.defaultPrevented) return;\n"
        "        if (ev.key === 'Enter' || ev.key === ' ') { "
        "ev.preventDefault(); ev.stopPropagation(); fn(); }\n"
        "      });\n"
        "    }\n"
        "  };\n"
        "  panel.querySelectorAll('[data-go]').forEach((a) => "
        "wirePanelRow(a, () => reveal(a.dataset.go)));\n"
        "  panel.querySelectorAll('[data-open]').forEach((a) => "
        "wirePanelRow(a, () => open(a.dataset.open)));\n"
        "  panel.querySelectorAll('[data-flow]').forEach((a) => "
        "wirePanelRow(a, () => startFlow(a.dataset.flow)));\n"
        "  panel.querySelectorAll('[data-sel]').forEach((a) => "
        "wirePanelRow(a, () => { select(a.dataset.sel); "
        "centerOn(a.dataset.sel); }));\n"
        "  panel.querySelector('[data-goroot]')?.addEventListener('click', "
        "() => { if (state.flow) stopFlow(); go('root'); });",
    ),
    (
        "  sheet.querySelector('[data-act=\"map\"]')?.addEventListener("
        "'click', () => go('root'));",
        "  sheet.querySelector('[data-act=\"map\"]')?.addEventListener("
        "'click', () => { if (state.flow) stopFlow(); go('root'); });",
    ),
    (
        # Missing ARIA labels on pathBox copy button and #ask-sheet close button
        'const pathBox = (p) => `<div class="pp"><span>${h(p)}</span>'
        '<button data-copy="${hk(p)}" title="Copy">${iconI(\'copy\')}'
        "</button></div>`;",
        'const pathBox = (p) => `<div class="pp"><span>${h(p)}</span>'
        '<button type="button" data-copy="${hk(p)}" title="Copy" '
        "aria-label=\"Copy path\">${iconI('copy')}</button></div>`;",
    ),
    (
        '<button class="btn icon" data-act="close" title="Close">'
        "${iconI('x')}</button>",
        '<button type="button" class="btn icon" data-act="close" title="Close" '
        "aria-label=\"Close answer\">${iconI('x')}</button>",
    ),
    (
        # Tighten #ask-warn code padding to avoid an awkward visual gap before punctuation
        "#ask-warn code { font-family: var(--mono); font-size: 12px; "
        "background: var(--well); padding: 1px 7px; border-radius: 7px; "
        "color: var(--text); }",
        "#ask-warn code { font-family: var(--mono); font-size: 12px; "
        "background: var(--well); padding: 1px 4px; border-radius: 5px; "
        "color: var(--text); }",
    ),
]


def viewer_template() -> str:
    """floorplan's viewer page with :data:`VIEWER_TEXT` applied."""
    template = (ASSETS / "viewer.html").read_text("utf-8")
    for old, new in VIEWER_TEXT:
        if template.count(old) != 1:
            raise ValueError(f"the viewer changed: no single {old[:40]!r}...")
        template = template.replace(old, new)
    return template


def script_json(value: Any) -> str:
    """JSON for inside a ``<script>`` block: the same value, with no
    character the HTML parser acts on."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return re.sub("[<>&  ]", lambda m: _JSON_ESCAPES[m.group(0)], text)


def script_code(source: str) -> str:
    """JavaScript for inside a ``<script>`` block: ``</script`` and ``<!--``
    rewritten the way JavaScript reads them the same."""
    source = re.sub(r"</(script)", r"<\\/\1", source, flags=re.IGNORECASE)
    return source.replace("<!--", "\\x3C!--")


def _script_hash(body: str) -> str:
    digest = hashlib.sha256(body.replace("\r\n", "\n").replace("\r", "\n").encode())
    return f"'sha256-{base64.b64encode(digest.digest()).decode()}'"


def policy_for(page: str) -> str:
    """The Content-Security-Policy for *page*: its inline scripts by hash,
    inline styles, images and fonts from data: URLs, and connections only
    to its own server."""
    hashes = dict.fromkeys(
        _script_hash(m.group(2))
        for m in _SCRIPT.finditer(page)
        if not re.search(r"\ssrc\s*=", m.group(1) or "", re.IGNORECASE)
    )
    return "; ".join(
        [
            "default-src 'none'",
            f"script-src {' '.join(hashes) or chr(39) + 'none' + chr(39)}",
            "style-src 'unsafe-inline'",
            "img-src data:",
            "font-src data:",
            "connect-src 'self'",
            "base-uri 'none'",
            "form-action 'none'",
        ]
    )


def with_policy(page: str) -> str:
    """*page* with its Content-Security-Policy right after the charset."""
    tag = (
        '<meta http-equiv="Content-Security-Policy" data-floorplan-policy="local" '
        f'content="{policy_for(page)}">\n'
    )
    found = _CHARSET.search(page)
    if found is None:
        raise ValueError("the viewer page has no <meta charset> to follow")
    return page[: found.end()] + tag + page[found.end() :]


def notices() -> str:
    """The third-party notices every page carries, as an HTML comment: the
    viewer's MIT license in full (it asks to travel with every copy), and
    elkjs' and the fonts' licenses with where to get their texts."""
    mit = (ASSETS / "LICENSE-floorplan").read_text("utf-8").strip()
    text = f"""
Third-party notices

This page holds the map viewer of floorplan
(https://github.com/haydenschmitty/floorplan), under the MIT license:

{mit}

It also holds elkjs (https://github.com/kieler/elkjs), Copyright (c) Kiel
University and others, under the Eclipse Public License 2.0
(https://www.eclipse.org/legal/epl-2.0/); its source is at the link above.

Fonts: Inter, Copyright 2016 The Inter Project Authors
(https://github.com/rsms/inter), and JetBrains Mono, Copyright 2020 The
JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono),
both under the SIL Open Font License 1.1 (https://openfontlicense.org).
"""
    return "<!--" + text.replace("--", "- -") + "-->\n"


def with_notices(page: str) -> str:
    """*page* with :func:`notices` right after its charset."""
    found = _CHARSET.search(page)
    if found is None:
        raise ValueError("the viewer page has no <meta charset> to follow")
    return page[: found.end()] + notices() + page[found.end() :]


def _data_uri(path: Path) -> str:
    data = base64.b64encode(path.read_bytes()).decode()
    return f"data:image/png;base64,{data}"


def _font_css() -> str:
    fonts = ASSETS / "vendor" / "fonts"
    rules = []
    for family, file in _FONTS:
        for subset, ranges in _FONT_RANGES.items():
            data = (fonts / f"{file}-{subset}-wght-normal.woff2").read_bytes()
            rules.append(
                f'@font-face{{font-family:"{family}";font-style:normal;'
                f"font-display:swap;font-weight:100 900;unicode-range:{ranges};"
                f"src:url(data:font/woff2;base64,{base64.b64encode(data).decode()})"
                ' format("woff2")}'
            )
    return "\n".join(rules)


def _ui_source(path: Path) -> str:
    source = path.read_text("utf-8")
    for old, new in UI_TEXT.get(path.name, []):
        source = source.replace(old, new)
    if path.parent == ASSETS / "ui" and path.name == "10-glossary.js":
        terms = ",\n".join("    " + json.dumps(t, ensure_ascii=False) for t in GLOSSARY)
        source = _GLOSSARY.sub(lambda m: m.group(1) + terms + "," + m.group(2), source)
    return source


#: lucille' own viewer extensions, after floorplan's (the Datasets view).
LUCILLE_UI = Path(__file__).parent / "ui"


def _ui_scripts() -> str:
    paths = [p for p in sorted((ASSETS / "ui").glob("*.js")) if p.name not in UI_SKIP]
    paths += sorted(LUCILLE_UI.glob("*.js"))
    return "\n".join(
        f"<script>/* {path.parent.name}/{path.name} */\n"
        f"{script_code(_ui_source(path))}</script>"
        for path in paths
    )


def render_page(graph: dict[str, Any], server: dict[str, Any] | None = None) -> str:
    """The self-contained map page for *graph*; *server* (the settings
    ``lu floorplan serve`` hands the page as ``window.FLOORPLAN_SERVER``)
    turns on the Ask bar, saved flows and dismissals, Export and reload."""
    template = viewer_template()
    elk = (ASSETS / "vendor" / "elk.bundled.js").read_text("utf-8")
    query = (ASSETS / "graph-query.js").read_text("utf-8")
    title = html.escape(f"{graph['project']['name']} map", quote=True)
    replacements: dict[str, str] = {
        "/*__GRAPH_QUERY__*/": script_code(query),
        "<!--__ELK_SCRIPT__-->": f"<script>{ELK_NOTICE}{script_code(elk)}</script>",
        "/*__FONTS__*/": _font_css(),
        "__FLOORPLAN_TITLE__": title,
        "__LUCILLE_LOGO__": _data_uri(BRAND / "logo.png"),
        "__FLOORPLAN_LOGO__": _data_uri(ASSETS / "logo.png"),
        "__FLOORPLAN_FAVICON__": _data_uri(BRAND / "favicon.png"),
        "<!--__UI_EXTENSIONS__-->": _ui_scripts(),
        "/*__FLOORPLAN_DATA__*/null": script_json(graph),
    }
    if server is not None:
        # In the same single pass over the template, so neither inlined scripts
        # nor server JSON can match or re-expand another placeholder.
        inject = f"<script>window.FLOORPLAN_SERVER={script_json(server)};</script>"
        replacements["</head>"] = inject + "</head>"
    pattern = re.compile("|".join(re.escape(key) for key in replacements))
    page = pattern.sub(lambda match: replacements[match.group(0)], template)
    return with_policy(with_notices(page))
