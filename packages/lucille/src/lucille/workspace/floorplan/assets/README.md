# Vendored viewer

The files in this folder, except this README, come from
[haydenschmitty/floorplan](https://github.com/haydenschmitty/floorplan)
`skills/floorplan/assets/` at commit `94f81b463b7617e06d873ac71323ce71644c8399`
(v0.11.0), under the MIT license in `LICENSE-floorplan`. The layout engine
(`vendor/elk.bundled.js`, elkjs, EPL-2.0) and fonts (Inter and JetBrains Mono,
SIL OFL 1.1) keep their own licenses beside them.

They are copied unchanged so a later update is a plain re-copy;
`lucille.workspace.floorplan.page` fills the page's placeholders, swaps the
few sentences written for web apps (`page.UI_TEXT`), and leaves out floorplan's
product waitlist (`50-cloud.js`) and web-page Screens menu (`30-screens.js`)
via `page.UI_SKIP`. Do not edit them here: adapt the map from the graph lucille
writes instead. Lucille's own viewer extensions (modes, architect view, screens
and jobs, datasets, ask, mock, CRUD/impact, lineage, and refresh) live in
`../ui/` and load after these.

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
