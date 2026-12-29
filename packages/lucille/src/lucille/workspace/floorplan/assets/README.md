# Vendored viewer

The files in this folder, except this README, originate from
[haydenschmitty/floorplan](https://github.com/haydenschmitty/floorplan)
`skills/floorplan/assets/` at commit `94f81b463b7617e06d873ac71323ce71644c8399`
(v0.11.0), under the MIT license in `LICENSE-floorplan`. The layout engine
(`vendor/elk.bundled.js`, elkjs, EPL-2.0) and fonts (Inter and JetBrains Mono,
SIL OFL 1.1) keep their own licenses beside them.

## Modular viewer layout

To keep the viewer maintainable, `viewer.html` is a slim HTML skeleton holding
the pre-paint theme and mobile-panel inline scripts plus build placeholders
(`/*__VIEWER_STYLES__*/` and `/*__VIEWER_SCRIPT__*/`). Its inline CSS and main
viewer IIFE are split into deterministic, numbered source modules under
`viewer/`:

- `viewer/styles/` — inlined into `<style>/*__VIEWER_STYLES__*/</style>` in
  sorted order:
  - `01-tokens.css` — dark & light theme CSS custom properties
  - `02-layout-chrome.css` — resets, header, crumbs, stage, floating chrome
  - `03-cards-edges.css` — card styles, LOD rules, edges, columns, flow links
  - `04-panel-palette-ask.css` — inspector panel, search palette, Ask bar/sheet,
    modal, toast
  - `05-responsive.css` — WebKit `<foreignObject>` workarounds, responsive
    breakpoints, `prefers-reduced-motion`
- `viewer/js/` — concatenated inside a single `'use strict'` IIFE into
  `<script>/*__VIEWER_SCRIPT__*/</script>` in sorted order (each partial passes
  `node --check` standalone):
  - `01-core.js` — init, escaping, resilient storage/copy/window helpers, SVG
    helpers, icon paths
  - `02-model.js` — graph model & mainframe classification (`rebuildModel`,
    `info`, icons, colors, stats)
  - `03-view-layout.js` — view projection, card/tooltip builders, ELK layout,
    SVG rendering
  - `04-interactions.js` — tooltips, context menus, pan/zoom/pinch, navigation,
    selection, header/crumbs/legend chrome
  - `05-inspector.js` — inspector panels and search command palette
  - `06-flows-sse.js` — flows, custom flow persistence, SSE live reload, flow
    playback
  - `07-ask.js` — Ask bar, Blueprint Change mode, `createGraphQuery`, markdown
    rendering, CLI/app ask
  - `08-boot-api.js` — export banner, panel resize, mobile sheet/focus, global
    keyboard shortcuts, frozen `window.Floorplan` API, initial boot

`lucille.workspace.floorplan.page` expands `viewer/styles/*.css` and
`viewer/js/*.js` via `_inline_viewer_parts()`, applies `viewer_patches.py`
(`VIEWER_TEXT`, `UI_TEXT`, `GLOSSARY`, `UI_SKIP`), fills the remaining page
placeholders, and attaches CSP hashes and third-party notices. Lucille's own
viewer extensions (modes, architect view, screens and jobs, datasets, ask, mock,
Stitch shell, CRUD/impact, lineage, and refresh) live in `../ui/` and load after
`assets/ui/`.

## Licences beside AGPL

lucille is AGPL-3.0-or-later; these files keep their own licences and none of
them is relicensed. elkjs (EPL-2.0) is a weak, file-level copyleft: it
covers `vendor/elk.bundled.js` itself, which is shipped unmodified as a
separate file and only inlined into the generated page as a script of its
own, so the EPL's terms apply to that file and the AGPL to lucille's code
(the EPL's "Derivative Works" leave out works that stay separable from the
program or only call its interfaces). Keep it unmodified and keep `vendor/elkjs-LICENSE.md`
beside it; a change to elkjs itself must be published under the EPL.
MIT (the floorplan viewer) and SIL OFL 1.1 (the fonts) are compatible with
the AGPL as shipped.
