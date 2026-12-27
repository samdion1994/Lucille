// lucille: Catppuccin Frappé minimalist sidebar & multi-view shell (imported from Stitch).
// Adds the collapsible left sidebar and 6 focused views (Starting Page, Domains, Programs,
// Resources, Transaction, Batch, Metrics) on top of window.Floorplan, while keeping
// "Explore full map" linked to the interactive ELK map canvas.
(() => {
  const SC = window.Floorplan;
  if (!SC) return;
  const G = SC.graph || {};
  const { h, hk } = SC;
  const SERVER = window.FLOORPLAN_SERVER;
  const PAGE_SIZE = 10;

  // ---------- Inline SVG icons (CSP-safe, no external font CDN) ----------
  const ICONS = {
    chevron_left: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>',
    chevron_right: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>',
    domain: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>',
    terminal: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
    folder_open: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4.03 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4.03 3 9 3s9-1.34 9-3"/></svg>',
    swap_horiz: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16 3l4 4-4 4"/><path d="M20 7H4"/><path d="M8 21l-4-4 4-4"/><path d="M4 17h16"/></svg>',
    layers: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 12 12 17 22 12"/><polyline points="2 17 12 22 22 17"/></svg>',
    monitoring: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="m7 14 4-4 4 3 5-6"/></svg>',
    screens: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8"/><path d="M12 17v4"/></svg>',
    flask: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M9 3h6"/><path d="M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3"/><path d="M8.5 14h7"/></svg>',
    arrow_forward: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></svg>',
    arrow_upward: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5"/><path d="m5 12 7-7 7 7"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    export_ico: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
    sort: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/></svg>',
    map: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="3 6 9 3 15 6 21 3 21 18 15 21 9 18 3 21"/><line x1="9" y1="3" x2="9" y2="18"/><line x1="15" y1="6" x2="15" y2="21"/></svg>',
    code: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
    lineage: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="6" r="2.5"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="12" r="2.5"/><path d="M7.5 6h4a3 3 0 0 1 3 3v3h2"/><path d="M7.5 18h4a3 3 0 0 0 3-3v-3"/></svg>',
    table_grid: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="3" y1="15" x2="21" y2="15"/><line x1="9" y1="9" x2="9" y2="21"/><line x1="15" y1="9" x2="15" y2="21"/></svg>',
    impact: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none"/></svg>',
    refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>',
  };

  // ---------- Styles: Catppuccin Frappé theme + Stitch Shell ----------
  const style = document.createElement('style');
  style.textContent = `
:root {
  --zl-side-w: 240px;
}
html.zl-side-collapsed {
  --zl-side-w: 68px;
}
:root:not([data-theme="light"]),
:root[data-theme="dark"] {
  --bg: #303446;
  --bg-rgb: 48, 52, 70;
  --ink: 198, 208, 245;
  --grid: #3b3f54;
  --surface: #292c3c;
  --surface-hover: #363a4f;
  --raise: #414559;
  --raise-2: #51576d;
  --elev: rgba(41, 44, 60, .92);
  --dir-bg: rgba(41, 44, 60, .75);
  --well: rgba(35, 38, 52, .45);
  --hair: rgba(198, 208, 245, .10);
  --hair-2: rgba(198, 208, 245, .18);
  --text: #c6d0f5;
  --text-2: #b5bfe2;
  --text-3: #a5adce;
  --text-4: #737994;
  --accent: #babbf1;
  --accent-hover: #d8d8ff;
  --on: #babbf1;
  --on-hover: #d8d8ff;
  --on-text: #232634;
  --ok: #a6d189;
  --ok-bg: rgba(166, 209, 137, .14);
  --ok-text: #a6d189;
  --warn-bg: rgba(239, 159, 118, .14);
  --warn-text: #ef9f76;
  --warn-sheet: #36323c;
  --err-text: #e78284;
  --scrim: rgba(35, 38, 52, .55);
  --scrim-2: rgba(35, 38, 52, .75);
  --sev-high: #e78284;
  --sev-medium: #ef9f76;
  --sev-low: #a5adce;
  --menu-solid: rgba(41, 44, 60, .96);
  --palette-bg: rgba(35, 38, 52, .97);
  --modal-bg: rgba(35, 38, 52, .97);
  --n-entry: #a6d189;
  --n-core: #8caaee;
  --n-library: #ca9ee6;
  --n-data: #ef9f76;
  --n-external: #e5c890;
  --n-config: #81c8be;
  --n-test: #949cbb;
  --n-dir: #737994;
  --k-call: #8caaee;
  --k-import: #ca9ee6;
  --k-data: #ef9f76;
  --k-route: #a6d189;
  --k-event: #e5c890;
  --k-config: #81c8be;
}
:root {
  --frappe-base: var(--bg);
  --frappe-mantle: var(--surface);
  --frappe-crust: #232634;
  --frappe-surface0: var(--raise);
  --frappe-surface1: var(--raise-2);
  --frappe-text: var(--text);
  --frappe-subtext1: var(--text-2);
  --frappe-subtext0: var(--text-3);
  --frappe-lavender: #babbf1;
  --frappe-blue: #8caaee;
  --frappe-green: #a6d189;
  --frappe-red: #e78284;
  --frappe-peach: #ef9f76;
  --frappe-yellow: #e5c890;
  --frappe-mauve: #ca9ee6;
  --frappe-teal: #81c8be;
}
:root[data-theme="light"] {
  --frappe-crust: #dce0e8;
  --frappe-lavender: #585a8a;
  --frappe-blue: #244582;
  --frappe-green: #2e6f46;
  --frappe-red: #b91c1c;
  --frappe-peach: #b45309;
  --frappe-yellow: #a16207;
}

/* Shift floorplan canvas & header right of the sidebar */
body.zl-has-sidebar > header,
body.zl-has-sidebar #stage {
  left: var(--zl-side-w) !important;
  transition: left 200ms ease;
}

/* Hide duplicate brand in map header */
body.zl-has-sidebar > header .brand {
  display: none !important;
}

/* Fix tour card clipping under sidebar & hide on Stitch views */
body.zl-has-sidebar #tour {
  left: calc(var(--zl-side-w) + 16px) !important;
  transition: left 200ms ease;
}
body.zl-has-sidebar:not(.exported) #tour {
  bottom: 164px !important;
}
@media (max-width: 700px) {
  body.zl-has-sidebar #tour {
    left: calc(var(--zl-side-w) + 8px) !important;
    right: 8px !important;
    width: auto !important;
    bottom: 84px !important;
  }
}
body.zl-shell-active #tour {
  display: none !important;
}

/* Overlay z-index & toast centering with sidebar */
#zl-tip-layer {
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  left: var(--zl-side-w);
  pointer-events: none;
  z-index: 52;
  transition: left 200ms ease;
}
body.zl-shell-active #zl-tip-layer { display: none !important; }
#tooltip { z-index: 52 !important; }
#ctxmenu { z-index: 55 !important; }
#palette { z-index: 60 !important; }
#modal { z-index: 65 !important; }
#toast { z-index: 70 !important; }
body.zl-has-sidebar #toast {
  left: calc(var(--zl-side-w) + (100% - var(--zl-side-w) - var(--pw, 0px)) / 2) !important;
}

/* Keep #legend checkboxes keyboard-focusable (sr-only instead of display: none) */
#legend label {
  position: relative;
}
#legend input {
  display: block !important;
  position: absolute !important;
  width: 1px !important;
  height: 1px !important;
  padding: 0 !important;
  margin: -1px !important;
  overflow: hidden !important;
  clip: rect(0, 0, 0, 0) !important;
  clip-path: inset(50%) !important;
  white-space: nowrap !important;
  border: 0 !important;
  opacity: 0 !important;
}
#legend label:has(input:focus-visible) {
  outline: 2px solid var(--frappe-lavender);
  outline-offset: -2px;
  background: rgba(var(--ink), .09);
}

/* Flowbar text wrapping and compact controls container */
body.zl-has-sidebar #flowbar[hidden] {
  display: none !important;
}
body.zl-has-sidebar #flowbar .ft {
  overflow-wrap: anywhere;
}
body.zl-has-sidebar #flowbar .zl-flow-ctrls {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
}

/* Desktop Full Map: dock #zoom top-right of canvas so #ask never covers -, fit, + */
@media (min-width: 701px) {
  body.zl-has-sidebar #stage > #zoom {
    left: auto !important;
    right: calc(var(--pw, 0px) + 16px) !important;
    bottom: auto !important;
    top: calc(var(--hh, 64px) + 12px) !important;
    flex-direction: column;
    border-radius: 26px;
    z-index: 5;
  }
  body.zl-has-sidebar #context {
    max-width: min(520px, calc(100% - var(--pw, 0px) - 104px));
  }
  /* De-duplicate description when right #panel is open showing the same item */
  body.zl-has-sidebar:not(.no-panel) #context .cd,
  body.zl-has-sidebar:not(.no-panel) #context .cx,
  body.zl-has-sidebar:not(.no-panel) #context .ctx-more {
    display: none !important;
  }
  body.zl-has-sidebar #flowbar {
    width: min(640px, calc(100% - var(--pw, 0px) - 136px));
  }
  body.zl-has-sidebar #ask {
    width: min(720px, calc(100% - var(--pw, 0px) - 48px)) !important;
    min-width: 0 !important;
  }
}
/* Cap Full Map dropdown menu heights so they never clip past viewport bottom */
body.zl-has-sidebar #flowmenu {
  max-height: min(68vh, 540px);
  overflow-y: auto;
  padding-bottom: 10px;
}
/* Keep Full Map Ask bar single-row without wrapping submit button onto row 2 */
body.zl-has-sidebar #ask-form {
  flex-wrap: nowrap !important;
  min-width: 0;
}
body.zl-has-sidebar #ask-input {
  min-width: 0 !important;
  flex: 1 1 auto;
}
@media (max-width: 960px) {
  body.zl-has-sidebar #ask {
    width: calc(100% - var(--pw, 0px) - 24px) !important;
    min-width: 0 !important;
  }
}
@media (max-width: 700px) {
  body.zl-has-sidebar #panel {
    left: calc(var(--zl-side-w) + 8px) !important;
    right: 8px !important;
  }
  body.zl-has-sidebar #flowmenu,
  body.zl-has-sidebar #legend {
    left: calc(var(--zl-side-w) + 8px) !important;
    right: 8px !important;
  }
  body.zl-has-sidebar > header {
    padding: 6px 8px !important;
    gap: 2px 4px !important;
  }
  body.zl-has-sidebar > header .hr {
    justify-content: flex-end !important;
    gap: 4px !important;
  }
  body.zl-has-sidebar #ask-form {
    padding-left: 10px !important;
    gap: 6px !important;
  }
  body.zl-has-sidebar #ask-input {
    font-size: 13px !important;
    text-overflow: ellipsis;
  }
  body.zl-has-sidebar #ask-engine {
    padding: 3px 7px;
    font-size: 11px;
    flex-shrink: 0;
  }
}
@media (max-width: 640px) {
  body.zl-has-sidebar #flowbar:not([hidden]) {
    left: 50% !important;
    top: calc(var(--hh, 56px) + 6px) !important;
    width: calc(100% - 16px) !important;
    max-width: calc(100% - 16px) !important;
    padding: 10px 12px !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: stretch !important;
    gap: 8px !important;
    box-sizing: border-box;
  }
  body.zl-has-sidebar #flowbar .ft {
    flex: 0 1 auto !important;
    width: 100% !important;
    min-width: 0 !important;
    max-height: min(24vh, 132px);
    overflow-y: auto;
    overflow-wrap: anywhere;
    font-size: 12.5px;
    line-height: 1.4;
    padding-right: 2px;
  }
  body.zl-has-sidebar #flowbar .dots {
    flex-wrap: wrap;
    margin-top: 6px;
  }
  body.zl-has-sidebar #flowbar .dots i {
    width: 12px;
  }
  body.zl-has-sidebar #flowbar .zl-flow-ctrls {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 6px;
    padding-top: 6px;
    border-top: 1px solid var(--hair);
  }
  body.zl-has-sidebar #flowbar .zl-flow-ctrls button.btn.icon,
  body.zl-has-sidebar #flowbar > button.btn.icon {
    width: 32px;
    height: 32px;
    flex: 0 0 auto;
  }
}

/* WCAG AA (>=4.5:1) contrast overrides for Full Map chrome on dark Frappé */
:root:not([data-theme="light"]) #crumbs .sep { color: var(--text-3); }
:root:not([data-theme="light"]) .kbd {
  color: var(--text-2);
  background: rgba(35, 38, 52, 0.52);
}
:root:not([data-theme="light"]) .sec h3 .c,
:root:not([data-theme="light"]) #panel .c,
:root:not([data-theme="light"]) #panel .gd,
:root:not([data-theme="light"]) #panel .more,
:root:not([data-theme="light"]) .sec .more { color: var(--text-3); }
:root:not([data-theme="light"]) .card .meta,
:root:not([data-theme="light"]) #stage .meta { color: var(--text-2); }
:root:not([data-theme="light"]) #palette .rk,
:root:not([data-theme="light"]) .res .rk,
:root:not([data-theme="light"]) #palette .hint,
:root:not([data-theme="light"]) #palette .hint span,
:root:not([data-theme="light"]) #palette .pfoot,
:root:not([data-theme="light"]) #palette .pfoot span { color: var(--text-2); }
:root:not([data-theme="light"]) #legend label.off { color: var(--text-3); }
:root:not([data-theme="light"]) #search-btn,
:root:not([data-theme="light"]) #search-btn .st { color: var(--text-2); }
:root:not([data-theme="light"]) .zl-rules li .b.val,
:root:not([data-theme="light"]) .b.val { color: #b4c9fa; }

/* Single theme only + hide redundant header buttons (keep #filters-btn & panel toggle) */
#theme-toggle,
header .hr #hdr-ext {
  display: none !important;
}

/* Clickable engine / provider selector */
#ask-engine,
.zl-engine-btn {
  cursor: pointer;
  user-select: none;
  border-radius: 999px;
  padding: 4px 10px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--frappe-subtext1);
  background: var(--frappe-surface0);
  border: 1px solid var(--hair);
  transition: border-color 150ms ease, color 150ms ease;
}
#ask-engine:hover,
.zl-engine-btn:hover {
  border-color: var(--frappe-lavender);
  color: var(--frappe-text);
}
#ask-engine i,
.zl-engine-btn i {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: var(--frappe-green);
  display: inline-block;
}
#ask-engine.off i,
.zl-engine-btn.off i {
  background: var(--frappe-red) !important;
}
#zl-engine-menu {
  position: fixed;
  z-index: 90;
  min-width: 196px;
  background: var(--frappe-mantle);
  border: 1px solid var(--hair-2);
  border-radius: 10px;
  padding: 6px;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.45);
  font-family: var(--sans);
}
#zl-engine-menu[hidden] { display: none; }
.zl-eng-opt {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding: 8px 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--frappe-text);
  font-family: inherit;
  font-size: 12.5px;
  cursor: pointer;
  text-align: left;
}
.zl-eng-opt:hover:not(:disabled) { background: var(--frappe-surface0); }
.zl-eng-opt:disabled { opacity: 0.45; cursor: not-allowed; }
.zl-eng-opt.active { color: var(--frappe-lavender); font-weight: 600; }
.zl-eng-opt span.st { font-family: var(--mono); font-size: 10.5px; color: var(--frappe-subtext0); }

/* Focus-visible outlines across shell */
#zl-sidebar button:focus-visible,
#zl-shell-main button:focus-visible,
#zl-shell-main a:focus-visible,
#zl-shell-main summary:focus-visible,
#zl-shell-main select:focus-visible,
#zl-shell-main input:focus-visible,
#zl-shell-main [tabindex]:focus-visible,
#zl-engine-menu button:focus-visible,
#zl-cmd-palette *:focus-visible,
#zl-lin-overlay *:focus-visible,
#ask-engine:focus-visible {
  outline: 2px solid var(--frappe-lavender);
  outline-offset: 2px;
}

/* Hide map chrome when a Stitch view is active */
body.zl-shell-active > header,
body.zl-shell-active #stage,
body.zl-shell-active #panel,
body.zl-shell-active #panel-resize {
  display: none !important;
}

/* Sidebar */
#zl-sidebar {
  position: fixed;
  top: 0;
  left: 0;
  bottom: 0;
  width: var(--zl-side-w);
  background: var(--frappe-mantle);
  border-right: 1px solid var(--hair-2);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 12px 14px;
  z-index: 45;
  user-select: none;
  box-sizing: border-box;
  transition: width 200ms ease, padding 200ms ease;
  font-family: var(--sans);
}
html.zl-side-collapsed #zl-sidebar {
  padding: 12px 10px;
}
#zl-sidebar-toggle {
  position: absolute;
  top: 50%;
  right: -12px;
  transform: translateY(-50%);
  width: 24px;
  height: 24px;
  border-radius: 999px;
  background: var(--frappe-mantle);
  border: 1px solid var(--hair-2);
  color: var(--frappe-subtext1);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  padding: 0;
  z-index: 46;
  transition: color 150ms ease, border-color 150ms ease;
}
#zl-sidebar-toggle:hover {
  color: var(--frappe-lavender);
  border-color: var(--frappe-lavender);
}
#zl-sidebar-toggle svg { width: 14px; height: 14px; }

.zl-side-top {
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1;
  overflow: hidden;
}
.zl-side-brand {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 5px 8px;
  margin-bottom: 8px;
  border-radius: 8px;
  cursor: pointer;
  border: 0;
  background: none;
  color: inherit;
  text-align: left;
  width: 100%;
  flex-shrink: 0;
  transition: background-color 150ms ease, color 150ms ease;
}
.zl-side-brand:hover {
  background: var(--frappe-surface0);
}
.zl-side-brand.active {
  background: rgba(65, 69, 89, 0.72);
}
.zl-side-brand.active .zl-side-brand-text {
  color: var(--frappe-lavender);
}
html.zl-side-collapsed .zl-side-brand {
  justify-content: center;
  padding: 5px 0;
}
.zl-side-brand img {
  width: 30px;
  height: 30px;
  border-radius: 999px;
  object-fit: contain;
  flex-shrink: 0;
}
.zl-side-brand-text {
  font-size: 18px;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--frappe-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.zl-beta {
  flex-shrink: 0;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  line-height: 1;
  padding: 3px 6px;
  border-radius: 999px;
  color: var(--frappe-peach);
  border: 1px solid currentColor;
}
html.zl-side-collapsed .zl-side-brand-text,
html.zl-side-collapsed .zl-beta,
html.zl-side-collapsed .zl-nav-label,
html.zl-side-collapsed .zl-side-kbd {
  display: none;
}

.zl-side-search {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 6px 10px;
  margin-bottom: 8px;
  border-radius: 7px;
  border: 1px solid var(--hair);
  background: rgba(35, 38, 52, 0.42);
  color: var(--frappe-subtext1);
  font-family: inherit;
  font-size: 12.5px;
  cursor: pointer;
  flex-shrink: 0;
  box-sizing: border-box;
  transition: border-color 150ms ease, background-color 150ms ease, color 150ms ease;
}
.zl-side-search:hover {
  border-color: var(--frappe-lavender);
  background: var(--frappe-surface0);
  color: var(--frappe-text);
}
.zl-side-search svg {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
  color: var(--frappe-subtext0);
}
.zl-side-search:hover svg { color: var(--frappe-lavender); }
.zl-side-kbd {
  margin-left: auto;
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--frappe-subtext1);
  background: rgba(65, 69, 89, 0.72);
  border-radius: 4px;
  padding: 1px 5px;
  line-height: 1.3;
  flex-shrink: 0;
}
html.zl-side-collapsed .zl-side-search {
  justify-content: center;
  padding: 7px 0;
}

.zl-nav-wrap {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1;
  overflow: hidden;
}
.zl-nav-wrap::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 28px;
  pointer-events: none;
  background: linear-gradient(to bottom, rgba(41, 44, 60, 0), var(--frappe-mantle) 88%);
  opacity: 0;
  transition: opacity 150ms ease;
}
.zl-nav-wrap.has-more::after {
  opacity: 1;
}

.zl-nav {
  display: flex;
  flex-direction: column;
  gap: 2px;
  overflow-y: auto;
  min-height: 0;
  flex: 1;
  padding-right: 2px;
}
.zl-nav-item {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 0;
  background: transparent;
  color: var(--frappe-subtext1);
  cursor: pointer;
  text-align: left;
  width: 100%;
  font-family: inherit;
  transition: background-color 150ms ease, color 150ms ease;
}
html.zl-side-collapsed .zl-nav-item {
  justify-content: center;
  padding: 7px 8px;
}
.zl-nav-item:hover {
  background: var(--frappe-surface0);
  color: var(--frappe-text);
}
.zl-nav-item.active {
  background: rgba(65, 69, 89, 0.85);
  color: var(--frappe-lavender);
}
.zl-nav-ico {
  width: 18px;
  height: 18px;
  margin-top: 2px;
  flex-shrink: 0;
  color: var(--frappe-lavender);
  opacity: 0.85;
}
.zl-nav-item.active .zl-nav-ico,
.zl-nav-item:hover .zl-nav-ico {
  opacity: 1;
}
.zl-nav-item.zl-teaser {
  opacity: 0.55;
}
.zl-nav-item.zl-teaser:hover,
.zl-nav-item.zl-teaser.active {
  opacity: 0.85;
}
.zl-teaser-box {
  margin-top: 28px;
  border: 1px dashed var(--hair-2);
  border-radius: 12px;
  background: rgba(41, 44, 60, 0.55);
  padding: 36px 32px;
  text-align: center;
}
.zl-teaser-pill {
  display: inline-block;
  padding: 4px 12px;
  border-radius: 999px;
  background: var(--frappe-surface0);
  border: 1px solid var(--hair-2);
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--frappe-lavender);
  margin-bottom: 14px;
}
.zl-teaser-box h2 {
  margin: 0 0 8px;
  font-size: 18px;
  font-weight: 600;
  color: var(--frappe-text);
}
.zl-teaser-box p {
  margin: 0 auto;
  max-width: 520px;
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--frappe-subtext1);
}
.zl-teaser-stats {
  margin-top: 16px;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}
.zl-teaser-preview {
  margin-top: 24px;
  border-top: 1px solid var(--hair);
  text-align: left;
}
.zl-nav-label {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.zl-nav-title {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--frappe-text);
  line-height: 1.25;
}
.zl-nav-item.active .zl-nav-title {
  font-weight: 700;
  color: var(--frappe-lavender);
}
.zl-nav-sub {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--frappe-subtext0);
  line-height: 1.25;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.zl-side-footer {
  padding-top: 8px;
  margin-top: 6px;
  border-top: 1px solid var(--hair);
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex-shrink: 0;
}
.zl-side-map-btn {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  gap: 12px;
  width: 100%;
  padding: 7px 10px;
  border-radius: 8px;
  border: 0;
  background: transparent;
  color: var(--frappe-subtext1);
  font-family: var(--mono);
  font-size: 12px;
  cursor: pointer;
  transition: background-color 150ms ease, color 150ms ease;
}
html.zl-side-collapsed .zl-side-map-btn {
  justify-content: center;
  padding: 8px;
}
.zl-map-ico {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  flex-shrink: 0;
  color: var(--frappe-lavender);
  opacity: 0.85;
}
.zl-side-map-btn:hover .zl-map-ico,
.zl-side-map-btn.active .zl-map-ico {
  opacity: 1;
}
.zl-map-arrow {
  display: inline-flex;
  align-items: center;
  margin-left: auto;
}
html.zl-side-collapsed .zl-map-arrow {
  display: none;
}
.zl-side-map-btn:hover,
.zl-side-map-btn.active {
  background: var(--frappe-surface0);
  color: var(--frappe-lavender);
}
.zl-side-map-btn svg { width: 16px; height: 16px; flex-shrink: 0; }

/* Main content area for Stitch views */
#zl-shell-main {
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  left: var(--zl-side-w);
  background: var(--frappe-base);
  color: var(--frappe-text);
  overflow-y: auto;
  z-index: 40;
  font-family: var(--sans);
  transition: left 200ms ease;
  box-sizing: border-box;
}
#zl-shell-main[hidden] {
  display: none;
}

/* Home / Starting Page */
.zl-home {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 32px;
  box-sizing: border-box;
}
.zl-home-inner {
  width: 100%;
  max-width: 672px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  margin-top: -28px;
}
.zl-home-logo {
  width: 76px;
  height: 76px;
  border-radius: 999px;
  object-fit: contain;
  margin-bottom: 26px;
}
.zl-home h1 {
  font-size: 28px;
  font-weight: 600;
  letter-spacing: -0.025em;
  color: var(--frappe-text);
  margin: 0 0 10px;
}
.zl-home p {
  font-size: 14px;
  color: var(--frappe-subtext1);
  margin: 0 0 30px;
}
.zl-home-stats {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin: 0 0 22px;
}
.zl-stat-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid var(--hair);
  background: rgba(41, 44, 60, 0.72);
  color: var(--frappe-subtext1);
  font-family: var(--mono);
  font-size: 12px;
  cursor: pointer;
  transition: border-color 150ms ease, color 150ms ease, background-color 150ms ease;
}
.zl-stat-chip strong {
  color: var(--frappe-text);
  font-weight: 600;
}
.zl-stat-chip:hover {
  border-color: var(--frappe-lavender);
  background: var(--frappe-surface0);
  color: var(--frappe-text);
}
.zl-stat-chip:hover strong { color: var(--frappe-lavender); }
.zl-home-ask {
  width: 100%;
  background: var(--frappe-mantle);
  border: 1px solid var(--hair-2);
  border-radius: 10px;
  padding: 8px 8px 8px 16px;
  display: flex;
  align-items: center;
  gap: 12px;
  box-sizing: border-box;
  transition: border-color 150ms ease;
}
.zl-home-ask:focus-within {
  border-color: var(--frappe-lavender);
}
.zl-home-ask input {
  flex: 1;
  min-width: 0;
  background: transparent;
  border: 0;
  color: var(--frappe-text);
  font-family: inherit;
  font-size: 14px;
  outline: none;
}
.zl-home-ask input::placeholder {
  color: var(--frappe-subtext0);
}
.zl-home-ask button[type="submit"] {
  width: 36px;
  height: 36px;
  border-radius: 6px;
  border: 0;
  background: var(--frappe-lavender);
  color: var(--on-text);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 150ms ease;
}
.zl-home-ask button[type="submit"]:hover {
  background: var(--accent-hover);
}
.zl-home-ask button[type="submit"] svg { width: 18px; height: 18px; }
@media (max-width: 560px) {
  .zl-home-ask {
    flex-wrap: wrap;
    padding: 10px 10px 10px 14px;
    gap: 8px;
  }
  .zl-home-ask input {
    flex: 1 1 100%;
    padding: 4px 0;
  }
  .zl-home-ask .zl-engine-btn {
    margin-right: auto;
  }
  .zl-home-ask button[type="submit"] {
    margin-left: auto;
  }
}

.zl-pills-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 10px;
  margin-top: 20px;
}
.zl-sug-pill {
  padding: 6px 14px;
  border-radius: 999px;
  background: var(--frappe-mantle);
  border: 1px solid var(--hair-2);
  font-family: var(--mono);
  font-size: 12px;
  color: var(--frappe-subtext1);
  cursor: pointer;
  transition: color 150ms ease, border-color 150ms ease, background-color 150ms ease;
}
.zl-sug-pill:hover {
  color: var(--frappe-text);
  border-color: var(--frappe-lavender);
  background: var(--frappe-surface0);
}
.zl-home-note {
  margin-top: 16px;
  font-size: 12px;
  font-family: var(--mono);
  color: var(--frappe-subtext0);
  line-height: 1.6;
}
.zl-inline-kbd {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  border: 1px solid var(--hair-2);
  background: var(--frappe-surface0);
  color: var(--frappe-text);
  font-family: var(--mono);
  font-size: 11px;
  cursor: pointer;
  vertical-align: baseline;
  transition: border-color 150ms ease, color 150ms ease;
}
.zl-inline-kbd:hover {
  border-color: var(--frappe-lavender);
  color: var(--frappe-lavender);
}

/* Inner Page Container (Domains, Programs, Resources, Transactions, Batch, Metrics) */
.zl-page {
  max-width: 1080px;
  margin: 0 auto;
  padding: 40px 44px;
  box-sizing: border-box;
}
@media (max-width: 1024px) {
  .zl-page { padding: 24px 20px; }
  .zl-page-hdr { padding-bottom: 20px; gap: 14px; }
}
@media (max-width: 640px) {
  .zl-page { padding: 18px 14px; }
  .zl-page-hdr h1 { font-size: 22px; }
  .zl-home { padding: 20px 14px; }
  .zl-home-inner { margin-top: 0; }
  .zl-home h1 { font-size: 24px; }
  .zl-detail-actions { flex-wrap: wrap; }
  .zl-detail-actions-right { flex-wrap: wrap; }
  .zl-pager { padding: 0 4px; }
}
.zl-page-hdr {
  position: static;
  inset: auto;
  left: auto;
  height: auto;
  min-height: 0;
  z-index: auto;
  pointer-events: auto;
  background: transparent;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 20px;
  padding: 0 0 28px;
  border-bottom: 1px solid var(--hair);
}
.zl-page-hdr h1 {
  font-size: 26px;
  font-weight: 600;
  letter-spacing: -0.02em;
  color: var(--frappe-text);
  margin: 0;
}
.zl-page-hdr p {
  font-size: 14px;
  color: var(--frappe-subtext1);
  margin: 6px 0 0;
}
.zl-search-wrap {
  position: relative;
  width: min(340px, 100%);
  max-width: 100%;
}
.zl-search-wrap svg {
  position: absolute;
  left: 12px;
  top: 50%;
  transform: translateY(-50%);
  width: 16px;
  height: 16px;
  color: var(--frappe-subtext0);
  pointer-events: none;
}
.zl-search-input {
  width: 100%;
  box-sizing: border-box;
  background: var(--frappe-mantle);
  border: 1px solid var(--hair-2);
  border-radius: 6px;
  padding: 8px 30px 8px 36px;
  font-family: inherit;
  font-size: 13.5px;
  color: var(--frappe-text);
  outline: none;
  transition: border-color 150ms ease;
}
.zl-search-input::placeholder { color: var(--frappe-subtext0); }
.zl-search-input:focus { border-color: var(--frappe-lavender); }
.zl-search-input:focus-visible {
  outline: 2px solid var(--frappe-lavender);
  outline-offset: 2px;
}
.zl-search-kbd {
  position: absolute;
  right: 10px;
  top: 50%;
  transform: translateY(-50%);
  font-family: var(--mono);
  font-size: 11px;
  color: var(--frappe-subtext0);
  pointer-events: none;
}
.zl-search-clear {
  position: absolute;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  width: 20px;
  height: 20px;
  border-radius: 4px;
  border: 0;
  background: transparent;
  color: var(--frappe-subtext0);
  font-size: 14px;
  line-height: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  padding: 0;
}
.zl-search-clear:hover {
  color: var(--frappe-text);
  background: var(--frappe-surface0);
}
.zl-search-clear[hidden] { display: none; }

/* Filter Pills */
.zl-filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 22px 0;
}
.zl-filter-pill {
  padding: 6px 14px;
  border-radius: 999px;
  border: 0;
  font-family: inherit;
  font-size: 12px;
  font-weight: 500;
  background: var(--frappe-mantle);
  color: var(--frappe-subtext1);
  cursor: pointer;
  transition: background-color 150ms ease, color 150ms ease;
}
.zl-filter-pill:hover {
  color: var(--frappe-text);
  background: var(--frappe-surface0);
}
.zl-filter-pill.active {
  background: var(--frappe-lavender);
  color: var(--on-text);
  font-weight: 600;
}

/* Domains 3-Column Grid */
.zl-domain-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 20px;
  margin-top: 28px;
}
@media (max-width: 1024px) {
  .zl-domain-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .zl-domain-grid { grid-template-columns: 1fr; }
}
.zl-domain-card {
  background: var(--frappe-mantle);
  border: 1px solid var(--hair);
  border-radius: 10px;
  padding: 24px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 28px;
  text-align: left;
  cursor: pointer;
  font-family: inherit;
  transition: border-color 150ms ease, background-color 150ms ease;
}
.zl-domain-card:hover {
  border-color: var(--frappe-lavender);
  background: var(--frappe-surface0);
}
.zl-domain-card h2 {
  font-size: 17px;
  font-weight: 500;
  color: var(--frappe-text);
  margin: 0 0 8px;
}
.zl-domain-card:hover h2 { color: var(--frappe-lavender); }
.zl-domain-card p {
  font-size: 13.5px;
  color: var(--frappe-subtext1);
  line-height: 1.55;
  margin: 0;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.zl-domain-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 6px;
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--frappe-lavender);
}
.zl-meta-part {
  white-space: nowrap;
}

/* Tables */
.zl-table-scroll {
  width: 100%;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
}
.zl-table-scroll > .zl-table-hdr,
.zl-table-scroll > .zl-table-body {
  min-width: 760px;
}
.zl-table-scroll.zl-table-compact > .zl-table-hdr,
.zl-table-scroll.zl-table-compact > .zl-table-body {
  min-width: 540px;
}
.zl-table-hdr {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: 16px;
  align-items: center;
  padding: 10px 16px;
  border-bottom: 1px solid var(--hair);
  font-family: var(--mono);
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--frappe-subtext0);
}
.zl-sort-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: none;
  border: 0;
  padding: 0;
  color: inherit;
  font: inherit;
  text-transform: inherit;
  letter-spacing: inherit;
  cursor: pointer;
}
.zl-sort-btn:hover { color: var(--frappe-text); }
.zl-sort-btn.active { color: var(--frappe-lavender); }
.zl-sort-btn.right { justify-content: flex-end; width: 100%; }
.zl-sort-btn svg { width: 13px; height: 13px; opacity: 0.6; }
.zl-sort-arrow { font-size: 11px; line-height: 1; }

.zl-table-body {
  border-bottom: 1px solid var(--hair);
}
.zl-row {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: 16px;
  align-items: center;
  padding: 15px 16px;
  border-top: 1px solid var(--hair);
  cursor: pointer;
  transition: background-color 140ms ease;
}
.zl-row.zl-row-static {
  cursor: default;
}
.zl-row.zl-row-static:hover {
  background: transparent;
  box-shadow: none;
}
.zl-res-table > .zl-table-hdr,
.zl-res-table > .zl-table-body {
  min-width: 780px;
}
.zl-res-table .zl-table-hdr,
.zl-res-table .zl-row {
  grid-template-columns: minmax(220px, 2.4fr) minmax(110px, 1fr) minmax(120px, 1.15fr) minmax(175px, 1.25fr) 104px;
}
.zl-res-table .zl-table-hdr > *,
.zl-res-table .zl-row > * {
  grid-column: auto;
  min-width: 0;
}
.zl-row:first-child { border-top: 0; }
.zl-row:hover {
  background: rgba(65, 69, 89, 0.45);
  box-shadow: inset 2px 0 0 var(--frappe-lavender);
}
.zl-hover-hint {
  opacity: 0;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--frappe-lavender);
  transition: opacity 140ms ease;
  margin-left: 8px;
}
.zl-row:hover .zl-hover-hint,
.zl-domain-card:hover .zl-hover-hint,
.zl-metric-link:hover .zl-hover-hint {
  opacity: 1;
}
.zl-metric-link {
  padding: 4px 6px;
  border-radius: 5px;
  transition: background-color 140ms ease;
}
.zl-metric-link:hover {
  background: rgba(65, 69, 89, 0.45);
}

.zl-col-1 { grid-column: span 1; min-width: 0; }
.zl-col-2 { grid-column: span 2; min-width: 0; }
.zl-col-3 { grid-column: span 3; min-width: 0; }
.zl-col-4 { grid-column: span 4; min-width: 0; }
.zl-col-5 { grid-column: span 5; min-width: 0; }
.zl-col-6 { grid-column: span 6; min-width: 0; }
.zl-col-7 { grid-column: span 7; min-width: 0; }
.zl-col-8 { grid-column: span 8; min-width: 0; }
.zl-col-9 { grid-column: span 9; min-width: 0; }
.zl-col-10 { grid-column: span 10; min-width: 0; }
.zl-col-11 { grid-column: span 11; min-width: 0; }
.zl-col-12 { grid-column: span 12; min-width: 0; }
.zl-right { text-align: right; }
.zl-trunc { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.zl-row.zl-filler { opacity: 0.55; }
.zl-badge.zl-badge-trunc { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: middle; }
.zl-row { position: relative; }
@media (max-width: 640px) {
  .zl-tx-table {
    overflow-x: visible;
  }
  .zl-tx-table > .zl-table-hdr,
  .zl-tx-table > .zl-table-body {
    min-width: 0;
  }
  .zl-tx-table .zl-table-hdr {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 14px;
    padding: 8px 4px;
  }
  .zl-tx-table .zl-table-hdr > .zl-tx-hdr-hide {
    display: none;
  }
  .zl-tx-table .zl-table-hdr .zl-sort-btn {
    width: auto;
    justify-content: flex-start;
  }
  .zl-tx-table .zl-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 6px 10px;
    padding: 12px 10px;
    align-items: center;
  }
  .zl-tx-table .zl-row > * {
    grid-column: auto;
    min-width: 0;
  }
  .zl-tx-table .zl-tx-code {
    grid-column: 1;
    grid-row: 1;
  }
  .zl-tx-table .zl-tx-acts {
    grid-column: 2;
    grid-row: 1;
    text-align: right;
  }
  .zl-tx-table .zl-tx-desc {
    grid-column: 1 / -1;
    grid-row: 2;
  }
  .zl-tx-table .zl-tx-desc .zl-trunc {
    white-space: normal;
    overflow: visible;
    text-overflow: clip;
    overflow-wrap: anywhere;
  }
  .zl-tx-table .zl-tx-tags {
    grid-column: 1;
    grid-row: 3;
  }
  .zl-tx-table .zl-tx-progs {
    grid-column: 2;
    grid-row: 3;
    text-align: right;
    white-space: nowrap;
    font-size: 11.5px;
  }
  .zl-rule-row {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 6px;
    padding: 12px 10px;
  }
  .zl-rule-row > * {
    width: 100%;
    text-align: left;
  }
}
.zl-row-arrow {
  position: absolute;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  opacity: 0;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--frappe-lavender);
  pointer-events: none;
  transition: opacity 140ms ease;
}
.zl-row:hover .zl-row-arrow { opacity: 1; }
.zl-byte-bar {
  display: flex;
  height: 22px;
  border-radius: 6px;
  overflow: hidden;
  margin: 0 0 4px;
  background: var(--frappe-crust);
}
.zl-byte-bar span {
  min-width: 2px;
  border-right: 1px solid var(--frappe-base);
  font-family: var(--mono);
  font-size: 10px;
  line-height: 22px;
  color: #232634;
  font-weight: 600;
  overflow: hidden;
  white-space: nowrap;
  padding: 0 3px;
}
.zl-byte-scale {
  display: flex;
  justify-content: space-between;
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--frappe-subtext0);
  margin-bottom: 12px;
}
.zl-sw {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 2px;
  margin-right: 6px;
  vertical-align: middle;
}
.zl-code-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.zl-code-hdr h2 { margin: 0; }
.zl-copy-btn {
  padding: 4px 10px;
  border-radius: 5px;
  border: 1px solid var(--hair-2);
  background: var(--frappe-mantle);
  color: var(--frappe-subtext1);
  font-family: var(--mono);
  font-size: 11px;
  cursor: pointer;
}
.zl-copy-btn:hover { color: var(--frappe-lavender); border-color: var(--frappe-lavender); }
.zl-cell-sub {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--frappe-subtext0);
  margin-top: 2px;
}
.zl-back-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: 6px;
  border: 1px solid var(--hair-2);
  background: var(--frappe-mantle);
  color: var(--frappe-text);
  font-family: var(--mono);
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
}
.zl-detail-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: nowrap;
  margin-bottom: 20px;
}
.zl-detail-actions-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: nowrap;
}
.zl-back-btn:hover { border-color: var(--frappe-lavender); color: var(--frappe-lavender); }
/* 3270 BMS Screen Preview */
.zl-bms-bezel {
  margin-top: 16px;
  border-radius: 10px;
  background: #0d1117;
  border: 1px solid var(--hair-2);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
  overflow: hidden;
}
.zl-bms-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 14px;
  background: #161b22;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  font-family: var(--mono);
  font-size: 11px;
  color: var(--frappe-subtext0);
}
.zl-bms-viewport {
  padding: 16px 18px;
  overflow-x: auto;
}
.zl-bms-grid {
  position: relative;
  font-family: var(--mono);
  font-size: 13px;
  line-height: 1.38;
  color: #4ade80;
  user-select: text;
}
.zl-bms-cell {
  position: absolute;
  white-space: pre;
  overflow: hidden;
  height: 1.38em;
  box-sizing: border-box;
  border-radius: 2px;
}
.zl-bms-cell.is-named { cursor: pointer; }
.zl-bms-cell.is-named:hover,
.zl-bms-cell.is-named:focus-visible {
  outline: 1px solid var(--frappe-lavender);
  background: rgba(186, 187, 241, 0.12);
  z-index: 2;
}
.zl-bms-cell.k-input {
  background: rgba(96, 165, 250, 0.12);
  border-bottom: 1px solid rgba(96, 165, 250, 0.75);
  color: #93c5fd;
}
.zl-bms-cell.k-input.has-ic {
  box-shadow: inset 2px 0 0 #facc15;
}
.zl-bms-cell.k-output {
  border-bottom: 1px dashed rgba(148, 163, 184, 0.35);
  color: #cbd5e1;
}
.zl-bms-cell.is-brt {
  font-weight: 700;
  filter: brightness(1.18);
}
.zl-bms-cell.is-drk {
  opacity: 0.45;
  border-bottom-style: dotted;
}
.zl-bms-statusbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 14px;
  background: #161b22;
  border-top: 1px solid rgba(255, 255, 255, 0.08);
  font-family: var(--mono);
  font-size: 11px;
  color: var(--frappe-subtext0);
  min-height: 20px;
}
.zl-bms-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
}
.zl-bms-swatch {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.zl-bms-swatch i {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
}
.zl-bms-topbar-right {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.zl-bms-fit-btn {
  padding: 2px 8px;
  border-radius: 5px;
  border: 1px solid var(--hair-2);
  background: var(--frappe-surface0);
  color: var(--frappe-subtext1);
  font-family: var(--mono);
  font-size: 10.5px;
  cursor: pointer;
}
.zl-bms-fit-btn:hover,
.zl-bms-fit-btn[aria-pressed="true"] {
  border-color: var(--frappe-lavender);
  color: var(--frappe-lavender);
}
.zl-bms-scroll-hint {
  display: none;
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--frappe-lavender);
}
@media (max-width: 640px) {
  .zl-bms-scroll-hint { display: inline; }
}
.zl-home-search-ico {
  width: 17px;
  height: 17px;
  color: var(--frappe-subtext0);
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
}
.zl-home-search-ico svg { width: 17px; height: 17px; }
.zl-home-results {
  width: 100%;
  margin-top: 12px;
  background: var(--frappe-mantle);
  border: 1px solid var(--hair-2);
  border-radius: 10px;
  padding: 6px;
  text-align: left;
  box-sizing: border-box;
  max-height: 320px;
  overflow-y: auto;
}
.zl-icon-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}
.zl-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border-radius: 6px;
  border: 1px solid var(--hair-2);
  background: var(--frappe-mantle);
  color: var(--frappe-subtext1);
  text-decoration: none;
  cursor: pointer;
  transition: border-color 140ms ease, color 140ms ease, background-color 140ms ease;
}
.zl-icon-btn:hover:not(:disabled) {
  border-color: var(--frappe-lavender);
  color: var(--frappe-lavender);
  background: var(--frappe-surface0);
}
.zl-icon-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}
.zl-icon-btn svg {
  width: 14px;
  height: 14px;
}
.zl-code-block {
  margin: 0;
  padding: 14px 16px;
  border-radius: 8px;
  background: var(--frappe-mantle);
  border: 1px solid var(--hair);
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.55;
  color: var(--frappe-text);
  overflow: auto;
  max-height: 360px;
  white-space: pre;
}
.zl-detail-sec {
  margin-top: 26px;
}
.zl-detail-sec h2 {
  font-family: var(--mono);
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--frappe-subtext0);
  margin: 0 0 12px;
}

/* Home Inline Ask Answer */
.zl-home-answer {
  width: 100%;
  margin-top: 22px;
  background: var(--frappe-mantle);
  border: 1px solid var(--hair-2);
  border-radius: 10px;
  padding: 20px 22px;
  text-align: left;
  box-sizing: border-box;
}
.zl-home-answer-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.zl-home-answer-hdr h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--frappe-text);
}
.zl-home-answer-body {
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--frappe-subtext1);
}
.zl-home-answer-body p { margin: 0 0 10px; }
.zl-home-answer-body p:last-child { margin-bottom: 0; }
.zl-home-answer-body code {
  font-family: var(--mono);
  font-size: 12px;
  background: var(--frappe-base);
  padding: 1px 5px;
  border-radius: 4px;
}
.zl-home-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 14px;
}

/* Global Shell Command Palette (Ctrl/Cmd+K) */
#zl-cmd-palette {
  position: fixed;
  inset: 0;
  z-index: 85;
  background: var(--scrim);
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding-top: min(14vh, 110px);
}
#zl-cmd-palette[hidden] { display: none; }
.zl-cmd-box {
  width: min(620px, calc(100vw - 32px));
  background: var(--frappe-mantle);
  border: 1px solid var(--hair-2);
  border-radius: 12px;
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.55);
  overflow: hidden;
  font-family: var(--sans);
}
.zl-cmd-in {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--hair);
}
.zl-cmd-in svg { width: 17px; height: 17px; color: var(--frappe-subtext0); flex-shrink: 0; }
.zl-cmd-in input {
  flex: 1;
  min-width: 0;
  background: transparent;
  border: 0;
  color: var(--frappe-text);
  font-family: inherit;
  font-size: 14px;
  outline: none;
}
.zl-cmd-in input::placeholder { color: var(--frappe-subtext0); }
.zl-cmd-results {
  max-height: min(56vh, 420px);
  overflow-y: auto;
  padding: 6px;
}
.zl-cmd-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding: 9px 12px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--frappe-text);
  font-family: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.zl-cmd-item:hover,
.zl-cmd-item.active {
  background: var(--frappe-surface0);
}
.zl-cmd-sub {
  color: var(--frappe-subtext0);
  margin-left: 6px;
}
.zl-cmd-item:hover .zl-cmd-sub,
.zl-cmd-item.active .zl-cmd-sub {
  color: var(--frappe-subtext1);
}
.zl-cmd-item .zl-badge {
  white-space: nowrap;
  flex-shrink: 0;
}
.zl-cmd-item:hover .zl-badge.muted,
.zl-cmd-item.active .zl-badge.muted {
  color: var(--frappe-subtext1);
}
.zl-cmd-foot {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 14px;
  border-top: 1px solid var(--hair);
  font-family: var(--mono);
  font-size: 11px;
  color: var(--frappe-subtext0);
}

.zl-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 4px;
  font-family: var(--mono);
  font-size: 11px;
  background: var(--frappe-mantle);
  color: var(--frappe-lavender);
}
.zl-badge.blue { color: var(--frappe-blue); }
.zl-badge.green { color: var(--frappe-green); }
.zl-badge.peach { color: var(--frappe-peach); }
.zl-badge.yellow { color: var(--frappe-yellow); }
.zl-badge.muted { color: var(--frappe-subtext0); }

.zl-mono { font-family: var(--mono); }
.zl-cell-title { font-size: 13.5px; font-weight: 500; color: var(--frappe-text); }
.zl-cell-muted { font-size: 12.5px; color: var(--frappe-subtext0); }
.zl-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: none;
  border: 0;
  padding: 0;
  font-family: var(--mono);
  font-size: 12px;
  color: var(--frappe-lavender);
  cursor: pointer;
}
.zl-action-btn:hover { color: var(--frappe-text); }

/* Pagination */
.zl-pager {
  margin-top: 16px;
  padding: 0 16px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 12px;
  color: var(--frappe-subtext0);
}
.zl-pager-btns {
  display: flex;
  align-items: center;
  gap: 8px;
  font-family: var(--mono);
}
.zl-pager-btns button {
  padding: 5px 10px;
  border-radius: 5px;
  border: 0;
  background: var(--frappe-mantle);
  color: var(--frappe-subtext1);
  font-family: inherit;
  font-size: 12px;
  cursor: pointer;
}
.zl-pager-btns button:hover:not(:disabled) { color: var(--frappe-text); background: var(--frappe-surface0); }
.zl-pager-btns button:disabled { opacity: 0.4; pointer-events: none; }

.zl-empty {
  padding: 56px 16px;
  text-align: center;
  font-size: 14px;
  color: var(--frappe-subtext0);
}

/* Metrics 2x2 Grid */
.zl-metrics-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  align-items: start;
  gap: 20px;
  margin-top: 28px;
}
@media (max-width: 900px) {
  .zl-metrics-grid { grid-template-columns: 1fr; }
}
.zl-metric-card {
  background: rgba(41, 44, 60, 0.72);
  border: 1px solid var(--hair);
  border-radius: 10px;
  padding: 24px;
  display: flex;
  flex-direction: column;
  justify-content: flex-start;
  gap: 20px;
}
.zl-health-list {
  max-height: 320px;
  overflow-y: auto;
  padding-right: 4px;
  gap: 10px;
}
.zl-issue-detail {
  max-height: 220px;
  overflow-y: auto;
}
.zl-metric-hdr {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.zl-metric-hdr h2 {
  font-family: var(--mono);
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--frappe-subtext0);
  margin: 0;
}
.zl-metric-hdr p {
  font-size: 13.5px;
  color: var(--frappe-subtext1);
  margin: 4px 0 0;
}
.zl-bar-track {
  width: 100%;
  height: 10px;
  border-radius: 999px;
  background: var(--frappe-crust);
  overflow: hidden;
}
.zl-bar-fill {
  height: 100%;
  border-radius: 999px;
}
.zl-prog-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.zl-prog-row-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12.5px;
  margin-bottom: 6px;
}
.zl-metric-foot {
  margin-top: 18px;
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: var(--frappe-subtext0);
}
`;
  document.head.appendChild(style);

  // Enforce single Catppuccin Frappé dark theme
  try {
    if (window.floorplanTheme) window.floorplanTheme.set('dark');
    else document.documentElement.setAttribute('data-theme', 'dark');
  } catch { /* ignore */ }

  const projectName = G.project?.name || 'Codebase';
  const mobileMq = window.matchMedia('(max-width: 640px)');

  async function parseJsonResponse(res) {
    const text = await res.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch { /* non-JSON body */ }
    }
    return { ok: res.ok, status: res.status, data, text };
  }

  // Lift #tooltip out of #stage's stacking context so it is never clipped behind #panel
  const mapTooltip = document.getElementById('tooltip');
  if (mapTooltip && !document.getElementById('zl-tip-layer')) {
    const tipLayer = document.createElement('div');
    tipLayer.id = 'zl-tip-layer';
    document.body.appendChild(tipLayer);
    tipLayer.appendChild(mapTooltip);
  }

  // Group #flowbar buttons into a compact controls row for vertical mobile stacking
  const flowbarEl = document.getElementById('flowbar');
  if (flowbarEl) {
    const enhanceFlowbar = () => {
      const prev = flowbarEl.querySelector('#fl-prev');
      const next = flowbarEl.querySelector('#fl-next');
      const exit = flowbarEl.querySelector('#fl-x');
      if (prev && !prev.getAttribute('aria-label')) prev.setAttribute('aria-label', 'Previous step');
      if (next && !next.getAttribute('aria-label')) next.setAttribute('aria-label', 'Next step');
      if (exit && !exit.getAttribute('aria-label')) exit.setAttribute('aria-label', 'Exit flow');
      if (flowbarEl.querySelector(':scope > .zl-flow-ctrls')) return;
      const btns = [...flowbarEl.querySelectorAll(':scope > button')];
      if (!btns.length) return;
      const row = document.createElement('div');
      row.className = 'zl-flow-ctrls';
      for (const b of btns) row.appendChild(b);
      flowbarEl.appendChild(row);
    };
    new MutationObserver(enhanceFlowbar).observe(flowbarEl, { childList: true });
    enhanceFlowbar();
  }

  // Keep mobile #ask-input placeholder concise so it never truncates mid-word
  function syncAskPlaceholder() {
    const askInput = document.getElementById('ask-input');
    if (!askInput) return;
    if (mobileMq.matches) {
      askInput.placeholder = askInput.disabled ? 'Ask unavailable' : 'Ask codebase…';
    } else {
      askInput.placeholder = askInput.disabled ? 'Asking is unavailable' : `Ask anything about ${projectName}…`;
    }
  }
  mobileMq.addEventListener('change', syncAskPlaceholder);

  // Ensure Full Map icon-only controls and inputs have accessible names
  function syncMapA11y() {
    const labels = [
      ['#z-out', 'Zoom out'],
      ['#z-fit', 'Fit map to view'],
      ['#z-in', 'Zoom in'],
      ['#ask-send', 'Ask question'],
      ['#ask-input', 'Ask a question about the codebase'],
      ['#tour .tx', 'Close tour'],
    ];
    for (const [sel, label] of labels) {
      const el = document.querySelector(sel);
      if (el && !el.getAttribute('aria-label')) el.setAttribute('aria-label', label);
    }
    syncAskPlaceholder();
  }
  syncMapA11y();

  // ---------- Clickable Ask Engine / Provider Selector ----------
  const ENGINE_LABELS = { claude: 'Claude Code', copilot: 'GitHub Copilot' };
  const engineMenu = document.createElement('div');
  engineMenu.id = 'zl-engine-menu';
  engineMenu.setAttribute('role', 'menu');
  engineMenu.setAttribute('aria-label', 'AI provider');
  engineMenu.hidden = true;
  document.body.appendChild(engineMenu);
  let engineMenuAnchor = null;

  const currentEngineId = () => SERVER?.want || SERVER?.engine || 'claude';
  const currentEngineName = () => ENGINE_LABELS[currentEngineId()] || currentEngineId();
  const engineAvailable = (id) => (SERVER?.engines ? !!SERVER.engines[id] : SERVER?.engine === id);

  function closeEngineMenu(restoreFocus = false) {
    if (engineMenu.hidden) return;
    engineMenu.hidden = true;
    if (engineMenuAnchor) {
      engineMenuAnchor.setAttribute('aria-expanded', 'false');
      if (restoreFocus && engineMenuAnchor.isConnected) {
        try { engineMenuAnchor.focus(); } catch { /* ignore */ }
      }
      engineMenuAnchor = null;
    }
  }

  function syncEngineBadges() {
    const id = currentEngineId();
    const ok = !!(SERVER && SERVER.cli && SERVER.engine);
    const label = ENGINE_LABELS[id] || id;
    const mapBadge = document.getElementById('ask-engine');
    if (mapBadge) {
      mapBadge.innerHTML = `<i></i>${h(label)} ▾`;
      mapBadge.classList.toggle('off', !ok);
      mapBadge.classList.toggle('ok', ok);
      mapBadge.setAttribute('aria-haspopup', 'menu');
      mapBadge.setAttribute('aria-expanded', String(!engineMenu.hidden && engineMenuAnchor === mapBadge));
      if (!mapBadge.hasAttribute('tabindex')) mapBadge.setAttribute('tabindex', '0');
      if (!mapBadge.hasAttribute('role')) mapBadge.setAttribute('role', 'button');
      mapBadge.title = 'Click to choose AI provider / harness';
    }
    const homeBadge = document.getElementById('zl-home-engine');
    if (homeBadge) {
      homeBadge.innerHTML = `<i></i>${h(label)} ▾`;
      homeBadge.classList.toggle('off', !ok);
      homeBadge.setAttribute('aria-haspopup', 'menu');
      homeBadge.setAttribute('aria-expanded', String(!engineMenu.hidden && engineMenuAnchor === homeBadge));
    }
    if (SERVER) {
      const askInput = document.getElementById('ask-input');
      const askSend = document.getElementById('ask-send');
      if (askInput) askInput.disabled = !ok;
      if (askSend) askSend.disabled = !ok;
      const askWarn = document.getElementById('ask-warn');
      if (askWarn) askWarn.hidden = ok;
    }
    syncAskPlaceholder();
  }

  async function chooseEngine(id) {
    closeEngineMenu(true);
    if (!SERVER?.token) return;
    try {
      const resp = await fetch('/api/engine', {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'x-floorplan-token': SERVER.token },
        body: JSON.stringify({ engine: id }),
      });
      const { ok, status, data: res } = await parseJsonResponse(resp);
      if (ok && res && res.ok) {
        const changed = res.engine !== SERVER.engine;
        SERVER.engine = res.engine;
        SERVER.want = res.want;
        SERVER.cli = res.cli;
        SERVER.version = res.version;
        // the map's Ask bar reads its own state: start it over on the new
        // provider (and drop the old provider's conversation), then badge it
        SC.refreshEngine?.();
        // a failure line still open names the old provider: when the provider
        // changed, say so instead (the question, its diagnostic and any pins
        // stay as they were, and nothing is retried or copied into the Ask bar)
        if (changed) {
          document.querySelectorAll('#ask-sheet:not([hidden]) .err').forEach((err) => {
            err.textContent = 'This failed with the previous provider. Ask again to try the new one.';
          });
        }
        syncEngineBadges();
      } else {
        SC.toast?.(res?.error || (!ok ? `The provider could not be switched (HTTP ${status}).` : 'The provider could not be switched.'));
      }
    } catch {
      SC.toast?.('The provider could not be switched.');
    }
  }

  function openEngineMenu(anchor) {
    if (!SERVER?.token) return;
    if (!engineMenu.hidden && engineMenuAnchor === anchor) {
      closeEngineMenu(true);
      return;
    }
    closeEngineMenu(false);
    engineMenuAnchor = anchor;
    const active = currentEngineId();
    engineMenu.innerHTML = Object.entries(ENGINE_LABELS).map(([id, name]) => {
      const avail = engineAvailable(id);
      const isActive = id === active;
      const disabled = !avail && !isActive;
      return `<button type="button" role="menuitem" class="zl-eng-opt ${isActive ? 'active' : ''}" data-eng="${hk(id)}" ${disabled ? 'disabled title="CLI not found on PATH"' : ''}>
        <span>${h(name)}</span>
        <span class="st">${isActive ? 'Active' : avail ? 'Ready' : 'Not found'}</span>
      </button>`;
    }).join('');
    engineMenu.querySelectorAll('[data-eng]').forEach((b) => {
      if (b.disabled) return;
      b.addEventListener('click', (ev) => { ev.stopPropagation(); chooseEngine(b.dataset.eng); });
    });
    const rect = anchor.getBoundingClientRect();
    engineMenu.hidden = false;
    anchor.setAttribute('aria-expanded', 'true');
    const mh = engineMenu.offsetHeight || 90;
    const top = rect.top > mh + 12 ? rect.top - mh - 6 : rect.bottom + 6;
    engineMenu.style.top = Math.max(8, top) + 'px';
    engineMenu.style.left = Math.min(window.innerWidth - 210, Math.max(8, rect.left)) + 'px';
    const enabledOpts = [...engineMenu.querySelectorAll('[role="menuitem"]:not(:disabled)')];
    const focusTarget = enabledOpts.find((b) => b.classList.contains('active')) || enabledOpts[0];
    if (focusTarget) {
      try { focusTarget.focus(); } catch { /* ignore */ }
    }
  }

  engineMenu.addEventListener('keydown', (ev) => {
    if (engineMenu.hidden) return;
    const opts = [...engineMenu.querySelectorAll('[role="menuitem"]:not(:disabled)')];
    if (!opts.length) return;
    const cur = opts.indexOf(document.activeElement);
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      ev.stopPropagation();
      opts[(cur + 1) % opts.length].focus();
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      ev.stopPropagation();
      opts[(cur - 1 + opts.length) % opts.length].focus();
    } else if (ev.key === 'Home') {
      ev.preventDefault();
      ev.stopPropagation();
      opts[0].focus();
    } else if (ev.key === 'End') {
      ev.preventDefault();
      ev.stopPropagation();
      opts[opts.length - 1].focus();
    } else if (ev.key === 'Tab') {
      closeEngineMenu(false);
    }
  });

  document.addEventListener('click', (ev) => {
    if (!engineMenu.hidden && !engineMenu.contains(ev.target)) closeEngineMenu(false);
  });
  const mapAskEngine = document.getElementById('ask-engine');
  if (mapAskEngine) {
    mapAskEngine.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      openEngineMenu(mapAskEngine);
    });
    mapAskEngine.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'ArrowDown') {
        ev.preventDefault();
        ev.stopPropagation();
        openEngineMenu(mapAskEngine);
      }
    });
    new MutationObserver(() => {
      if (!mapAskEngine.textContent.includes('▾')) syncEngineBadges();
      else syncAskPlaceholder();
    }).observe(mapAskEngine, { childList: true });
    syncEngineBadges();
  }

  // ---------- Build Sidebar & Shell Main ----------
  const SIDEBAR_KEY = 'zl-sidebar-collapsed';
  let userCollapsed = false;
  try { userCollapsed = localStorage.getItem(SIDEBAR_KEY) === '1'; } catch { /* ignore */ }
  const narrowMq = window.matchMedia('(max-width: 1024px)');
  let collapsed = userCollapsed || narrowMq.matches;
  document.body.classList.add('zl-has-sidebar');
  if (collapsed) document.documentElement.classList.add('zl-side-collapsed');

  const logoSrc = document.querySelector('.brand .mark')?.getAttribute('src') || '';

  const sidebar = document.createElement('aside');
  sidebar.id = 'zl-sidebar';
  sidebar.innerHTML = `
    <button id="zl-sidebar-toggle" type="button" aria-label="Toggle sidebar" aria-expanded="${!collapsed}" title="${collapsed ? 'Expand sidebar' : 'Collapse sidebar'}">
      ${collapsed ? ICONS.chevron_right : ICONS.chevron_left}
    </button>
    <div class="zl-side-top">
      <button type="button" class="zl-side-brand" id="zl-home-btn" title="${h(projectName)} — Home">
        ${logoSrc ? `<img src="${logoSrc}" alt="Lucille logo">` : ''}
        <span class="zl-side-brand-text">Lucille</span>
        <span class="zl-beta" title="Lucille is in beta: expect rough edges and changes">Beta</span>
      </button>
      <button type="button" class="zl-side-search" id="zl-side-search-btn" title="Quick search (Ctrl+K)" aria-label="Quick search (Ctrl+K)">
        ${ICONS.search}
        <span class="zl-nav-label">Quick jump…</span>
        <span class="zl-side-kbd">Ctrl+K</span>
      </button>
      <div class="zl-nav-wrap" id="zl-nav-wrap">
        <nav class="zl-nav" aria-label="Primary Navigation">
          <button type="button" class="zl-nav-item" data-view="metrics" title="Metrics">
            <span class="zl-nav-ico">${ICONS.monitoring}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Metrics</span><span class="zl-nav-sub">Lint &amp; graph health</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="domains" title="Domains">
            <span class="zl-nav-ico">${ICONS.domain}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Domains</span><span class="zl-nav-sub">Business areas</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="programs" title="Programs">
            <span class="zl-nav-ico">${ICONS.terminal}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Programs</span><span class="zl-nav-sub">COBOL, JCL, Copybooks</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="resources" title="Resources">
            <span class="zl-nav-ico">${ICONS.folder_open}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Resources</span><span class="zl-nav-sub">IMS, DB2, DATA</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="lineage" title="Data Lineage">
            <span class="zl-nav-ico">${ICONS.lineage}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Data Lineage</span><span class="zl-nav-sub">Dataset &amp; DB flow</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="crud" title="CRUD Matrix">
            <span class="zl-nav-ico">${ICONS.table_grid}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">CRUD Matrix</span><span class="zl-nav-sub">Who changes which data</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="impact" title="Impact of a change">
            <span class="zl-nav-ico">${ICONS.impact}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Impact</span><span class="zl-nav-sub">What a change reaches</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="screens" title="Screens">
            <span class="zl-nav-ico">${ICONS.screens}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Screens</span><span class="zl-nav-sub">BMS maps &amp; UI</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="transaction" title="Transactions">
            <span class="zl-nav-ico">${ICONS.swap_horiz}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Transactions</span><span class="zl-nav-sub">CICS, IMS entry</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="batch" title="Batch">
            <span class="zl-nav-ico">${ICONS.layers}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Batch</span><span class="zl-nav-sub">JCL flows</span></span>
          </button>
          <button type="button" class="zl-nav-item" data-view="status" title="Status &amp; Options">
            <span class="zl-nav-ico">${ICONS.refresh}</span>
            <span class="zl-nav-label"><span class="zl-nav-title">Status &amp; Options <span class="zl-status-dot" id="zl-side-status-dot" aria-hidden="true"></span></span><span class="zl-nav-sub">Refresh &amp; auto-watch</span></span>
          </button>
        </nav>
      </div>
    </div>
    <div class="zl-side-footer">
      ${!SC.exported ? `<button type="button" class="zl-side-map-btn" id="zl-export-btn" title="Export shareable HTML">
        <span class="zl-map-ico">${ICONS.export_ico}</span>
        <span class="zl-nav-label">Export HTML</span>
      </button>` : ''}
      <button type="button" class="zl-side-map-btn" id="zl-map-btn" title="Explore full map">
        <span class="zl-map-ico">${ICONS.map}</span>
        <span class="zl-nav-label">Explore full map</span>
        <span class="zl-map-arrow">${ICONS.arrow_forward}</span>
      </button>
    </div>
  `;

  const main = document.createElement('main');
  main.id = 'zl-shell-main';
  document.body.appendChild(sidebar);
  document.body.appendChild(main);

  // Show bottom scroll-fade cue whenever .zl-nav overflows vertically
  const navWrapEl = sidebar.querySelector('#zl-nav-wrap');
  const navEl = sidebar.querySelector('.zl-nav');
  function syncNavFade() {
    if (!navWrapEl || !navEl) return;
    const more = navEl.scrollHeight > navEl.clientHeight + 2
      && navEl.scrollTop + navEl.clientHeight < navEl.scrollHeight - 2;
    navWrapEl.classList.toggle('has-more', more);
  }
  if (navEl) {
    navEl.addEventListener('scroll', syncNavFade, { passive: true });
    window.addEventListener('resize', syncNavFade);
    requestAnimationFrame(syncNavFade);
  }

  // ---------- Data Preparation from window.Floorplan.graph ----------
  const files = G.files || [];
  const nodes = G.nodes || [];
  const links = G.links || [];
  // links by their source id, built once (Transaction and Batch look up only
  // the sources each entry uses instead of scanning every link per entry)
  let linksBySource = null;
  const linksFrom = (id) => {
    if (!linksBySource) {
      linksBySource = new Map();
      for (const l of links) {
        if (!l.a) continue;
        const list = linksBySource.get(l.a);
        if (list) list.push(l); else linksBySource.set(l.a, [l]);
      }
    }
    return linksBySource.get(id) || [];
  };
  const routes = G.routes || [];
  const flows = [...(G.flows || []), ...(G.more_flows || [])];
  const datasets = G.datasets || [];
  const screens = G.screens || [];
  const codeMap = G.code || {};

  // Deduplicate flows by id
  const flowById = new Map();
  for (const f of flows) if (f && f.id && !flowById.has(f.id)) flowById.set(f.id, f);
  const uniqueFlows = [...flowById.values()];

  // Deduplicate batch flows by normalized job/chain name (preventing job.X + all.job.X duplicates)
  function getDeduplicatedBatchFlows() {
    const byKey = new Map();
    for (const f of uniqueFlows) {
      if (!/^(job\.|chain\.|all\.job\.)/.test(f.id)) continue;
      const isChain = f.id.startsWith('chain.');
      const norm = f.id.replace(/^(all\.)?(job|chain)\./, '');
      const key = (isChain ? 'chain:' : 'job:') + norm;
      const prev = byKey.get(key);
      if (!prev || (f.steps?.length || 0) > (prev.steps?.length || 0)) {
        byKey.set(key, f);
      }
    }
    return [...byKey.values()];
  }

  // Shared UI helpers
  function searchBoxHtml(id, placeholder, initialValue = '') {
    return `<div class="zl-search-wrap">
      ${ICONS.search}
      <input id="${hk(id)}" class="zl-search-input" type="text" placeholder="${hk(placeholder)}" value="${hk(initialValue)}" autocomplete="off" aria-label="${hk(placeholder)}">
      <span class="zl-search-kbd" id="${hk(id)}-kbd" ${initialValue ? 'hidden' : ''}>/</span>
      <button type="button" class="zl-search-clear" id="${hk(id)}-clear" aria-label="Clear search" title="Clear search" ${initialValue ? '' : 'hidden'}>×</button>
    </div>`;
  }

  const LANG_ACRONYMS = new Set(['COBOL', 'JCL', 'BMS', 'ASM', 'HLASM', 'REXX', 'PL/I', 'PLI', 'MFS', 'DDL', 'DBD', 'PSB', 'CSD', 'SQL', 'DB2', 'IMS', 'CICS', 'MQ', 'VSAM', 'PROC']);
  function formatLangLabel(code, plural = false) {
    const up = String(code || '').toUpperCase();
    if (!up) return 'Other';
    if (up === 'ALL') return 'All';
    if (up === 'COPYBOOK') return plural ? 'Copybooks' : 'Copybook';
    if (up === 'DEFINITION') return plural ? 'Definitions' : 'Definition';
    if (up === 'OTHER') return 'Other';
    if (LANG_ACRONYMS.has(up)) return up;
    return up.charAt(0) + up.slice(1).toLowerCase();
  }

  // One page of a long list (CRUD matrix, Data Lineage): which slice to draw.
  function pageOf(total, page, size) {
    const pages = Math.max(1, Math.ceil(total / size));
    const p = Math.min(Math.max(1, Math.floor(page) || 1), pages);
    return { page: p, pages, start: (p - 1) * size, end: Math.min(total, p * size) };
  }

  // The bar that moves through those pages; nothing when one page holds all.
  function pagerHtml(id, pg, total, noun) {
    if (pg.pages <= 1) return '';
    const btn = (to, label, aria, off) => `<button type="button" data-page-to="${to}" aria-label="${hk(aria)}" ${off ? 'disabled' : ''}>${label}</button>`;
    return `<div class="zl-pager" id="${hk(id)}">
      <span>${(pg.start + 1).toLocaleString()}–${pg.end.toLocaleString()} of ${total.toLocaleString()} ${h(noun)}</span>
      <div class="zl-pager-btns">
        ${btn(1, '«', 'First page', pg.page === 1)}${btn(pg.page - 1, '← Prev', 'Previous page', pg.page === 1)}
        <span>Page ${pg.page.toLocaleString()} of ${pg.pages.toLocaleString()}</span>
        ${btn(pg.page + 1, 'Next →', 'Next page', pg.page === pg.pages)}${btn(pg.pages, '»', 'Last page', pg.page === pg.pages)}
      </div>
    </div>`;
  }

  function bindPager(root, id, onPage) {
    root.querySelectorAll(`#${id} [data-page-to]`).forEach((b) => b.addEventListener('click', () => onPage(+b.dataset.pageTo)));
  }

  // *delay* (ms) waits for a pause in typing before filtering a long list
  function bindSearchBox(id, onChange, delay = 0) {
    const input = document.getElementById(id);
    const kbd = document.getElementById(id + '-kbd');
    const clearBtn = document.getElementById(id + '-clear');
    if (!input) return;
    const syncChrome = () => {
      const hasVal = input.value.length > 0;
      if (kbd) kbd.hidden = hasVal;
      if (clearBtn) clearBtn.hidden = !hasVal;
    };
    let timer = null;
    input.addEventListener('input', () => {
      syncChrome();
      clearTimeout(timer);
      // a view drawn again while the timer waits has a new box: this one is done
      if (delay > 0) timer = setTimeout(() => { if (input.isConnected) onChange(input.value); }, delay);
      else onChange(input.value);
    });
    if (clearBtn) {
      clearBtn.addEventListener('click', () => {
        clearTimeout(timer);
        input.value = '';
        syncChrome();
        onChange('');
        input.focus();
      });
    }
    syncChrome();
  }

  function updateSortHeaders(container, sortKey, sortDir) {
    container.querySelectorAll('.zl-sort-btn').forEach((b) => {
      const k = b.dataset.sort;
      const active = k === sortKey;
      b.classList.toggle('active', active);
      b.setAttribute('aria-sort', active ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none');
      const label = b.querySelector('span')?.textContent || b.textContent.trim();
      b.innerHTML = `<span>${h(label)}</span>${active ? `<span class="zl-sort-arrow">${sortDir === 'asc' ? '↑' : '↓'}</span>` : ICONS.sort}`;
    });
  }

  function bindRowActivation(container, selector, onActivate) {
    container.querySelectorAll(selector).forEach((el) => {
      el.addEventListener('click', (ev) => {
        const nested = ev.target.closest('button, a, input, select, [data-stop-row]');
        if (nested && nested !== el) return;
        onActivate(el, ev);
      });
      el.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') {
          const nested = ev.target.closest('button, a, input, select, [data-stop-row]');
          if (nested && nested !== el) return;
          ev.preventDefault();
          onActivate(el, ev);
        }
      });
    });
  }

  async function copyText(text, btn) {
    let ok = false;
    try {
      if (SC.copy) ok = await SC.copy(text);
      else if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); ok = true; }
    } catch { /* ignore */ }
    if (ok && btn) {
      const prev = btn.textContent;
      btn.textContent = 'Copied';
      setTimeout(() => { btn.textContent = prev; }, 1400);
    }
  }

  // Helper: open target in the full map (reveal leaf nodes in their parent
  // container so datasets and childless members never open an empty canvas)
  function openInMap(id) {
    const valid = !!(id && SC.exists(id));
    const kids = valid && SC.children ? SC.children(id) : [];
    const hasKids = !!(kids && kids.length > 0);
    const willReveal = valid && !hasKids && !!SC.reveal && id !== 'root';
    const changingContainer = valid && Boolean(SC.state && SC.state.container !== id);
    setView('map', valid ? { skipPush: true, skipFit: willReveal || changingContainer } : {});
    try { SC.stopFlow?.(); } catch { /* ignore */ }
    if (!valid) return;
    if (hasKids) SC.go(id);
    else if (SC.reveal) SC.reveal(id);
    else SC.go(id);
  }
  function editorHref(relPath, line = 1) {
    if (!relPath || !G.meta?.root) return '';
    const tmpl = window.FLOORPLAN_SERVER?.editor || G.meta?.editor || 'vscode://file/{path}:{line}';
    const root = String(G.meta.root).replace(/[\\]/g, '/').replace(/[/]+$/, '');
    const clean = String(relPath).replace(/^[\\/]+/, '');
    try {
      const full = encodeURI(root + '/' + clean).replace(/[#?&=+]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase());
      const at = { path: full, line: String(Math.max(1, Math.floor(Number(line)) || 1)), column: '1' };
      return tmpl.replace(/[{](path|line|column)[}]/g, (_, k) => at[k]);
    } catch {
      return '';
    }
  }
  function playInMap(flowId) {
    const hasFlow = !!(flowId && flowById.has(flowId));
    setView('map', hasFlow ? { skipPush: true } : {});
    if (flowId) SC.startFlow(flowId);
  }
  function showScreenBehind(s) {
    const raw = (s?.behind || []).filter((b) => SC.exists(b.id));
    if (!raw.length || !SC.showBoard) {
      if (s?.file) openInMap('f:' + s.file);
      return;
    }
    const rank = { part: 0, screen: 1, server: 2, data: 3 };
    const items = raw.slice().sort((a, b) => (rank[a.kind] ?? 9) - (rank[b.kind] ?? 9));
    const steps = items.map((b) => ({ id: b.id, note: b.note }));
    const prog = items.find((b) => b.kind === 'screen');
    const edges = prog ? items.filter((b) => b.kind === 'part').map((b) => ({ a: b.id, b: prog.id, k: 'call', w: 1 })) : [];
    setView('map', { skipFit: true });
    try { SC.stopFlow?.(); } catch { /* ignore */ }
    SC.showBoard({
      kind: 'Transaction flow',
      icon: 'tx',
      title: s.name || s.url || 'Screen',
      question: `${s.url || ''} — full flow from screen through programs to stored data`,
      items,
      steps,
      edges,
    });
  }

  // ---------- Home Ask SSE lifecycle (module-scoped so view switches abort cleanly) ----------
  let homeAskCtl = null;
  let homeAskSeq = 0;
  function cancelHomeAsk() {
    homeAskSeq++;
    if (!homeAskCtl) return;
    const ctl = homeAskCtl;
    homeAskCtl = null;
    try { ctl.abort(); } catch { /* ignore */ }
    if (SERVER?.token) {
      fetch('/api/cancel', {
        method: 'POST',
        headers: { 'x-floorplan-token': SERVER.token },
      }).catch(() => {});
    }
  }

  // ---------- View: Home / Starting Page ----------
  function renderHome() {
    cancelHomeAsk();
    // Pick busiest dataset (weighted by data links, fallback to reader+writer count)
    const dsWeights = new Map();
    for (const l of links) {
      if (l.k === 'data' && l.b && l.b.startsWith('n:ext.datasets.')) {
        dsWeights.set(l.b, (dsWeights.get(l.b) || 0) + (l.w || 1));
      }
    }
    const busiestDsNode = [...dsWeights.entries()].sort((a, b) => b[1] - a[1])[0];
    let busiestDsName = busiestDsNode ? (SC.info?.(busiestDsNode[0])?.name || '') : '';
    if (!busiestDsName && datasets.length) {
      const topDs = datasets.slice().sort((a, b) => ((b.readers?.length || 0) + (b.writers?.length || 0)) - ((a.readers?.length || 0) + (a.writers?.length || 0)))[0];
      busiestDsName = topDs?.name || '';
    }

    // Pick main sign-on / primary online transaction
    const screenByFile = new Map(screens.map((s) => [s.file, s]));
    const mainRoute = routes.find((r) => {
      const desc = ((screenByFile.get(r.f)?.name || '') + ' ' + (r.d || '')).toLowerCase();
      return /sign[- ]?on|login|main menu/.test(desc);
    }) || routes.find((r) => (r.p || '').toUpperCase() === 'CC00') || routes[0];

    // Pick richest batch flow
    const batchFlows = getDeduplicatedBatchFlows();
    const topBatch = batchFlows.slice().sort((a, b) => (b.steps?.length || 0) - (a.steps?.length || 0))[0];

    const areaNodes = nodes.filter((n) => n.id && n.id.startsWith('area.'));
    const domainCount = areaNodes.length || nodes.filter((n) => !n.parent && n.id && !n.id.startsWith('ext.')).length;
    const screenCount = screens.filter((s) => {
      const t = s.tags || [];
      return !t.includes('MQ') || t.includes('BMS') || t.includes('MFS');
    }).length;
    const jobCount = batchFlows.filter((f) => !f.id.startsWith('chain.')).length;
    const statChips = [
      { view: 'programs', count: files.length, label: files.length === 1 ? 'member' : 'members' },
      { view: 'domains', count: domainCount, label: domainCount === 1 ? 'domain' : 'domains' },
      { view: 'screens', count: screenCount, label: screenCount === 1 ? 'screen' : 'screens' },
      { view: 'batch', count: jobCount, label: jobCount === 1 ? 'batch job' : 'batch jobs' },
    ];

    const suggestions = [
      topBatch ? `How does ${topBatch.title || topBatch.id.replace(/^(all\.)?(job|chain)\./, '')} work?` : 'How does nightly batch processing work?',
      busiestDsName ? `Which programs update ${busiestDsName}?` : 'Which programs update the main datasets?',
      mainRoute ? `Trace transaction ${mainRoute.p}` : 'Trace the main online transaction flow',
    ];
    const canAsk = !!(SERVER && SERVER.token && !SC.exported);
    const engineOk = !!(SERVER && SERVER.cli && SERVER.engine);
    const kbdBtn = '<button type="button" class="zl-inline-kbd" id="zl-home-cmd">Ctrl+K</button>';
    const homeNoteHtml = canAsk
      ? (engineOk
          ? `Press ${kbdBtn} anytime to search across the codebase.`
          : `No AI CLI detected — click the provider pill above to switch, or press ${kbdBtn} to jump anywhere.`)
      : `Static map export — instant local search enabled (or run <code>lu floorplan serve</code> for live AI Q&amp;A). Press ${kbdBtn} anywhere.`;
    const busiestDsId = busiestDsNode?.[0] || '';
    const offlineQuickPicks = [
      areaNodes[0] ? { label: `Domain: ${areaNodes[0].label || areaNodes[0].id}`, run: () => openInMap('n:' + areaNodes[0].id) } : null,
      busiestDsName ? { label: `Dataset: ${busiestDsName}`, run: () => { const it = resourceItems().find((x) => (busiestDsId && x.id === busiestDsId) || x.name === busiestDsName || x.name.endsWith('.' + busiestDsName)); if (it) { setView('resources'); renderResourceDetail(it, renderResources); } else setView('resources'); } } : null,
      topBatch ? { label: `Job: ${topBatch.id.replace(/^(all\.)?(job|chain)\./, '')}`, run: () => playInMap(topBatch.id) } : null,
      mainRoute ? { label: `Transaction: ${mainRoute.p}`, run: () => { const fid = 'tran.' + mainRoute.p; if (flowById.has(fid)) playInMap(fid); else openInMap('f:' + mainRoute.f); } } : null,
    ].filter(Boolean);
    main.innerHTML = `
      <div class="zl-home">
        <div class="zl-home-inner">
          <h1>${h(projectName)}</h1>
          <div class="zl-home-stats" aria-label="Codebase summary">
            ${statChips.map((st) => `<button type="button" class="zl-stat-chip" data-home-view="${hk(st.view)}"><strong>${st.count.toLocaleString()}</strong> ${h(st.label)}</button>`).join('')}
          </div>
          ${canAsk ? `
            <form class="zl-home-ask" id="zl-home-ask-form" autocomplete="off">
              <input id="zl-home-ask-input" type="text" placeholder="Ask anything about ${h(projectName)}..." aria-label="Ask a question about ${hk(projectName)}" spellcheck="false">
              <button type="button" class="zl-engine-btn" id="zl-home-engine" aria-haspopup="menu" aria-expanded="false" title="Click to choose AI provider / harness"><i></i>${h(currentEngineName())} ▾</button>
              <button type="submit" aria-label="Submit question">${ICONS.arrow_upward}</button>
            </form>
            <div class="zl-pills-row">
              ${suggestions.map((s) => `<button type="button" class="zl-sug-pill">${h(s)}</button>`).join('')}
            </div>
          ` : `
            <form class="zl-home-ask" id="zl-home-ask-form" autocomplete="off">
              <span class="zl-home-search-ico" aria-hidden="true">${ICONS.search}</span>
              <input id="zl-home-ask-input" type="text" placeholder="Search ${h(projectName)} domains, programs, datasets, screens, jobs..." aria-label="Search ${hk(projectName)} codebase" spellcheck="false">
              <button type="submit" aria-label="Open first search match">${ICONS.arrow_forward}</button>
            </form>
            <div class="zl-home-results" id="zl-home-results" aria-live="polite" hidden></div>
            <div class="zl-pills-row">
              ${offlineQuickPicks.map((p, i) => `<button type="button" class="zl-sug-pill zl-offline-pick" data-opick="${i}">${h(p.label)}</button>`).join('')}
            </div>
          `}
          <div class="zl-home-note" id="zl-home-note">${homeNoteHtml}</div>
          <div class="zl-home-answer" id="zl-home-answer" aria-live="polite" hidden></div>
        </div>
      </div>
    `;
    const input = document.getElementById('zl-home-ask-input');
    const form = document.getElementById('zl-home-ask-form');
    const note = document.getElementById('zl-home-note');
    const answerBox = document.getElementById('zl-home-answer');
    const homeEng = document.getElementById('zl-home-engine');
    main.querySelectorAll('[data-home-view]').forEach((btn) => {
      btn.addEventListener('click', () => setView(btn.dataset.homeView));
    });
    document.getElementById('zl-home-cmd')?.addEventListener('click', () => openCmdPalette());
    if (!canAsk) {
      const resBox = document.getElementById('zl-home-results');
      let localMatches = [];
      const drawLocalSearch = () => {
        const q = input.value.trim().toLowerCase();
        if (!q) {
          localMatches = [];
          resBox.hidden = true;
          resBox.innerHTML = '';
          return;
        }
        const pool = getCmdIndex();
        const rank = (x) => { const l = String(x.label || '').toLowerCase(); return l === q ? 0 : l.startsWith(q) ? 1 : l.includes(q) ? 2 : 3; };
        localMatches = pool
          .filter((x) => String(x.label || '').toLowerCase().includes(q) || String(x.sub || '').toLowerCase().includes(q) || String(x.kind || '').toLowerCase().includes(q))
          .map((x, i) => [rank(x), i, x])
          .sort((a, b) => a[0] - b[0] || a[1] - b[1])
          .map((e) => e[2])
          .slice(0, 12);
        resBox.hidden = false;
        resBox.innerHTML = localMatches.map((m, i) => `
          <button type="button" class="zl-cmd-item" data-lidx="${i}">
            <span class="zl-trunc"><strong class="zl-mono">${h(m.label)}</strong> <span class="zl-cmd-sub">${h(m.sub)}</span></span>
            <span class="zl-badge muted">${h(m.kind)}</span>
          </button>
        `).join('') || '<div class="zl-empty" style="padding:18px;">No matching domains, programs, datasets, or jobs.</div>';
        resBox.querySelectorAll('[data-lidx]').forEach((b) => b.addEventListener('click', () => {
          const item = localMatches[+b.dataset.lidx];
          if (item) item.run();
        }));
      };
      input.addEventListener('input', drawLocalSearch);
      input.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape' && input.value) {
          ev.preventDefault();
          input.value = '';
          drawLocalSearch();
        }
      });
      form.addEventListener('submit', (ev) => {
        ev.preventDefault();
        if (localMatches[0]) localMatches[0].run();
        else openCmdPalette();
      });
      main.querySelectorAll('.zl-offline-pick').forEach((b) => {
        b.addEventListener('click', () => offlineQuickPicks[+b.dataset.opick]?.run());
      });
      return;
    }
    // A session resumes only with the provider that issued it.
    let homeSession = undefined;
    let homeSessionEngine = null;
    if (homeEng) {
      homeEng.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        openEngineMenu(homeEng);
      });
      homeEng.addEventListener('keydown', (ev) => {
        if (ev.key === 'ArrowDown') {
          ev.preventDefault();
          ev.stopPropagation();
          openEngineMenu(homeEng);
        }
      });
      syncEngineBadges();
    }
    const renderHomeAnswer = (ans) => {
      if (!answerBox.isConnected) return;
      const bodyHtml = SC.md ? SC.md(ans.answer || '') : `<p>${h(ans.answer || '')}</p>`;
      const ansItems = (ans.items || []).filter((it) => it && it.id);
      const followups = (ans.followups || []).filter(Boolean);
      answerBox.hidden = false;
      answerBox.innerHTML = `
        <div class="zl-home-answer-hdr">
          <h2>${h(ans.title || 'Answer')}</h2>
          <div style="display:flex;gap:8px;align-items:center;">
            <button type="button" class="zl-back-btn" id="zl-home-board">Show on map →</button>
          </div>
        </div>
        <div class="zl-home-answer-body">${bodyHtml}</div>
        ${ansItems.length ? `<div class="zl-home-chips">${ansItems.map((it) => {
          const info = SC.info?.(it.id);
          return `<button type="button" class="zl-sug-pill zl-ans-item" data-id="${hk(it.id)}">${h(info?.name || it.id)}</button>`;
        }).join('')}</div>` : ''}
        ${followups.length ? `<div class="zl-home-chips">${followups.map((f) => `<button type="button" class="zl-sug-pill zl-ans-follow">${h(f)}</button>`).join('')}</div>` : ''}
      `;
      document.getElementById('zl-home-board')?.addEventListener('click', () => {
        setView('map', { skipFit: true });
        try { SC.stopFlow?.(); } catch { /* ignore */ }
        SC.showBoard?.({ kind: 'Answer', icon: 'ask', title: ans.title || 'Answer', question: ans.question || '', answer: ans.answer || '', items: ans.items || [], steps: ans.steps || [], followups: ans.followups || [] });
      });
      answerBox.querySelectorAll('.zl-ans-item').forEach((b) => {
        b.addEventListener('click', () => openInMap(b.dataset.id));
      });
      answerBox.querySelectorAll('.zl-ans-follow').forEach((b) => {
        b.addEventListener('click', () => {
          const fq = b.textContent.trim();
          input.value = fq;
          submitQuestion(fq);
        });
      });
    };
    const submitQuestion = async (q) => {
      if (!q) { input.focus(); return; }
      if (!canAsk) {
        note.innerHTML = 'Live Ask requires the local server (<code>lu floorplan serve</code>). Pick a view from the sidebar or explore the full map.';
        return;
      }
      if (!(SERVER && SERVER.cli && SERVER.engine)) {
        note.textContent = 'No AI CLI is currently available. Switch provider or install the CLI to ask live questions.';
        return;
      }
      cancelHomeAsk();
      const ctl = new AbortController();
      homeAskCtl = ctl;
      const reqEpoch = ++homeAskSeq;
      const isCurrent = () => reqEpoch === homeAskSeq && answerBox.isConnected;
      const askEngine = SERVER.engine;
      const session = homeSessionEngine === askEngine ? homeSession : undefined;
      answerBox.hidden = false;
      answerBox.innerHTML = `
        <div class="zl-home-answer-hdr">
          <h2 id="zl-home-prog">Asking ${h(currentEngineName())}…</h2>
          <button type="button" class="zl-back-btn" id="zl-home-stop">Stop</button>
        </div>
        <div class="zl-home-answer-body"><p class="zl-mono" style="font-size:12px;color:var(--frappe-subtext0)">${h(q)}</p></div>
      `;
      document.getElementById('zl-home-stop')?.addEventListener('click', () => {
        cancelHomeAsk();
        if (answerBox.isConnected) answerBox.hidden = true;
      });
      try {
        const res = await fetch('/api/ask', {
          method: 'POST',
          signal: ctl.signal,
          headers: { 'content-type': 'application/json', 'x-floorplan-token': SERVER.token },
          body: JSON.stringify({ question: q, mode: 'ask', session, audience: window.ZL_MODE ? window.ZL_MODE() : undefined }),
        });
        if (!res.ok || !res.body) throw new Error(`Server returned ${res.status}`);
        const reader = res.body.getReader();
        const dec = new TextDecoder();
        let buf = '';
        let ans = null;
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          if (!isCurrent()) {
            try { await reader.cancel(); } catch { /* ignore */ }
            return;
          }
          buf += dec.decode(value, { stream: true });
          let idx;
          while ((idx = buf.indexOf('\n\n')) >= 0) {
            const block = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            const ev = /^event: (.*)$/m.exec(block)?.[1]?.trim();
            const rawData = /^data: (.*)$/m.exec(block)?.[1];
            if (!ev && rawData == null) continue;
            let data = null;
            if (rawData != null) {
              try { data = JSON.parse(rawData); } catch { continue; }
            }
            if (ev === 'progress') {
              if (!isCurrent()) return;
              const pEl = answerBox.querySelector('#zl-home-prog');
              if (pEl && data?.text) pEl.textContent = data.text;
            } else if (ev === 'answer') {
              ans = data;
              if (data?.session && askEngine === SERVER.engine) {
                homeSession = data.session;
                homeSessionEngine = askEngine;
              }
            } else if (ev === 'failure') {
              throw new Error(data?.message || 'Ask failed');
            }
          }
        }
        if (homeAskCtl === ctl) homeAskCtl = null;
        if (!isCurrent()) return;
        if (ans) renderHomeAnswer({ ...ans, question: q });
        else throw new Error('The answer stream closed before returning a response.');
      } catch (err) {
        if (homeAskCtl === ctl) homeAskCtl = null;
        if ((err && err.name === 'AbortError') || !isCurrent()) return;
        answerBox.innerHTML = `<div class="zl-home-answer-hdr"><h2>Unable to answer</h2></div><div class="zl-home-answer-body"><p style="color:var(--frappe-red)">${h(err?.message || 'Request failed')}</p></div>`;
      }
    };
    main.querySelectorAll('.zl-sug-pill').forEach((pill) => {
      pill.addEventListener('click', () => {
        const q = pill.textContent.trim();
        input.value = q;
        if (canAsk && SERVER && SERVER.cli && SERVER.engine) {
          submitQuestion(q);
        } else {
          input.focus();
          if (!canAsk) note.innerHTML = 'Live Ask requires the local server (<code>lu floorplan serve</code>).';
        }
      });
    });
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      submitQuestion(input.value.trim());
    });
  }

  // ---------- View: Domains ----------
  function renderDomains() {
    const areaNodes = nodes.filter((n) => n.id && n.id.startsWith('area.'));
    const domainNodes = areaNodes.length
      ? areaNodes
      : nodes.filter((n) => !n.parent && n.id && !n.id.startsWith('ext.'));

    // Map each domain id -> Set of member refs (`f:<path>` and `n:<childId>`)
    const domainMembers = new Map();
    const addMember = (domId, ref) => {
      if (!domId) return;
      if (!domainMembers.has(domId)) domainMembers.set(domId, new Set());
      domainMembers.get(domId).add(ref);
    };
    const nodeParent = new Map(nodes.map((n) => [n.id, n.parent || '']));
    const rootDomain = (id) => {
      let cur = id;
      let guard = 0;
      while (cur && nodeParent.get(cur) && guard++ < 8) cur = nodeParent.get(cur);
      return cur;
    };
    for (const n of nodes) {
      if (n.parent) addMember(rootDomain(n.id), 'n:' + n.id);
    }
    const childCount = new Map();
    for (const f of files) {
      const top = rootDomain(f.n || f.parent || '');
      childCount.set(top, (childCount.get(top) || 0) + 1);
      addMember(top, 'f:' + f.p);
    }

    const items = domainNodes.map((n) => {
      const memberSet = domainMembers.get(n.id) || new Set();
      const members = (n.stats && typeof n.stats.files === 'number')
        ? n.stats.files
        : nodes.filter((c) => c.parent === n.id).length + (childCount.get(n.id) || 0);
      const loc = (n.stats && typeof n.stats.loc === 'number') ? n.stats.loc : 0;
      const nFlows = uniqueFlows.filter((fl) => (fl.steps || []).some((s) => s.ref === 'n:' + n.id || memberSet.has(s.ref))).length;
      return {
        id: n.id,
        label: n.label || n.id,
        desc: n.summary || n.d || n.description || 'Business area in ' + projectName,
        members,
        loc,
        flows: nFlows,
      };
    });

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Domains</h1>
            <p id="zl-domain-sub">Business areas across ${h(projectName)} · Showing ${items.length} of ${items.length} domains</p>
          </div>
          ${searchBoxHtml('zl-domain-filter', 'Search domains or summaries...')}
        </header>
        <section class="zl-domain-grid" id="zl-domain-grid">
          ${items.map((it) => {
            const parts = [`${it.members} ${it.members === 1 ? 'member' : 'members'}`];
            if (it.loc) parts.push(`${it.loc.toLocaleString()} LOC`);
            if (it.flows) parts.push(`${it.flows} ${it.flows === 1 ? 'flow' : 'flows'}`);
            return `
            <button type="button" class="zl-domain-card" data-id="${hk(it.id)}" data-search="${hk((it.label + ' ' + it.desc).toLowerCase())}" title="Click to open ${hk(it.label)} in the map">
              <div>
                <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;">
                  <h2>${h(it.label)}</h2>
                  <span class="zl-hover-hint" style="flex-shrink:0;margin-left:0;">Map →</span>
                </div>
                <p title="${hk(it.desc)}">${h(it.desc)}</p>
              </div>
              <span class="zl-domain-meta">${parts.map((pt, idx) => `<span class="zl-meta-part">${idx ? '· ' : ''}${h(pt)}</span>`).join('')}</span>
            </button>
          `;
          }).join('')}
        </section>
        <div class="zl-empty" id="zl-domain-empty" hidden>
          <div>No domains match your filter.</div>
          <button type="button" class="zl-back-btn" id="zl-domain-reset" style="margin-top:12px;">Clear filter</button>
        </div>
      </div>
    `;
    const cards = Array.from(main.querySelectorAll('.zl-domain-card'));
    const empty = document.getElementById('zl-domain-empty');
    const sub = document.getElementById('zl-domain-sub');
    const apply = (q) => {
      const needle = q.trim().toLowerCase();
      let shown = 0;
      for (const c of cards) {
        const hit = !needle || (c.dataset.search || '').includes(needle);
        c.style.display = hit ? '' : 'none';
        if (hit) shown++;
      }
      empty.hidden = shown > 0;
      if (sub) sub.textContent = `Business areas across ${projectName} · Showing ${shown} of ${items.length} domains`;
    };
    bindSearchBox('zl-domain-filter', apply);
    document.getElementById('zl-domain-reset')?.addEventListener('click', () => {
      const inp = document.getElementById('zl-domain-filter');
      if (inp) { inp.value = ''; inp.dispatchEvent(new Event('input')); inp.focus(); }
    });
    cards.forEach((c) => c.addEventListener('click', () => openInMap('n:' + c.dataset.id)));
  }

  // ---------- View: Programs & Program Detail ----------
  const progState = { activeLang: 'ALL', query: '', page: 1, sortKey: null, sortDir: 'asc' };

  function renderProgramDetail(prog, returnFn, backLabel = 'Back to Programs') {
    const code = codeMap[prog.path] || {};
    const calls = code.calls || [];
    const copies = code.copies || [];
    const dataRefs = code.data || [];
    const rulesRaw = (G.rules || {})[prog.path];
    const rules = Array.isArray(rulesRaw) ? rulesRaw : (rulesRaw?.rules || []);
    const hot = (G.architect?.hot || []).find((x) => x.ref === 'f:' + prog.path);
    const fileByPath = new Map(files.map((f) => [f.p, f]));
    const inCrud = (G.crud?.members || []).some((m) => m.ref === 'f:' + prog.path || m.name === prog.name);
    const fmtLines = (arr) => (Array.isArray(arr) && arr.length ? `${arr.length === 1 ? 'Line' : 'Lines'} ${arr.join(', ')}` : '');
    const humanizeIdent = (s) => s
      .replace(/\b(?:WS|WK|LS|FD|IO|EIB|SQL|DFH|CICS)-([A-Z0-9-]+)\b/g, '$1')
      .replace(/\b([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)\b/g, (m) => m.split('-').map((w) => w.charAt(0) + w.slice(1).toLowerCase()).join(' '));
    const formatRule = (r) => {
      if (Array.isArray(r)) {
        let text = String(r[0] || '');
        const kind = String(r[1] || '').toLowerCase();
        const line = r[2];
        const origin = r[3];
        const para = r[4] ? String(r[4]) : '';
        const member = r[5] ? String(r[5]) : '';
        if (origin === 'code') {
          text = humanizeIdent(text.replace(/^(?:Checks|Calculates)\s+/i, ''));
        }
        const isCalc = kind === 'calculation';
        const locParts = [];
        if (member) locParts.push(member);
        if (para) locParts.push(para);
        if (line != null && line !== '') locParts.push('L' + line);
        return {
          badge: isCalc ? 'CALC' : 'CHECK',
          badgeCls: isCalc ? 'green' : 'blue',
          text: text || '—',
          loc: locParts.join(' · '),
        };
      }
      if (typeof r === 'string') {
        return { badge: 'RULE', badgeCls: 'muted', text: r, loc: '' };
      }
      if (r && typeof r === 'object') {
        const kind = String(r.kind || '').toLowerCase();
        const isCalc = kind === 'calculation' || kind === 'calc';
        const badge = kind ? (isCalc ? 'CALC' : 'CHECK') : 'RULE';
        const badgeCls = kind ? (isCalc ? 'green' : 'blue') : 'muted';
        const text = String(r.summary || r.rule || r.text || '');
        const locParts = [];
        if (r.member) locParts.push(String(r.member));
        if (r.paragraph) locParts.push(String(r.paragraph));
        if (r.line != null && r.line !== '') locParts.push('L' + r.line);
        return { badge, badgeCls, text: text || JSON.stringify(r), loc: locParts.join(' · ') };
      }
      return { badge: 'RULE', badgeCls: 'muted', text: String(r ?? ''), loc: '' };
    };

    main.innerHTML = `
      <div class="zl-page">
        <div class="zl-detail-actions">
          <button type="button" class="zl-back-btn" id="zl-prog-back">← ${h(backLabel)}</button>
          <div class="zl-detail-actions-right">
            <button type="button" class="zl-back-btn" id="zl-prog-impact">Impact →</button>
            ${inCrud ? '<button type="button" class="zl-back-btn" id="zl-prog-crud">CRUD →</button>' : ''}
            ${SC.exists('f:' + prog.path) ? `<button type="button" class="zl-back-btn" id="zl-prog-map">Open in map →</button>` : ''}
          </div>
        </div>
        <header class="zl-page-hdr">
          <div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px;">
              <h1 class="zl-mono">${h(prog.name)}</h1>
              <span class="zl-badge ${prog.lang === 'COBOL' ? '' : 'blue'}">${h(formatLangLabel(prog.lang))}</span>
              ${hot?.cc ? `<span class="zl-badge peach">CC ${h(hot.cc)}</span>` : ''}
            </div>
            <p>${h(prog.desc)}</p>
            <p class="zl-mono" style="font-size:12px;color:var(--frappe-subtext0);margin-top:4px;">${h(prog.path)} · ${prog.loc.toLocaleString()} LOC</p>
          </div>
        </header>

        ${calls.length ? `
          <div class="zl-detail-sec">
            <h2>Calls (${calls.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${calls.map((c) => {
                  const name = Array.isArray(c) ? c[0] : (c.name || c.target || '');
                  const lineTxt = Array.isArray(c) ? fmtLines(c[1]) : '';
                  const target = Array.isArray(c) ? (c[2] || '') : '';
                  const via = Array.isArray(c) ? (c[3] || '') : '';
                  const exists = !!(target && fileByPath.has(target));
                  return `<div class="zl-row ${exists ? 'zl-prog-call' : 'zl-row-static'}" ${exists ? `tabindex="0" role="button" data-target="${hk(target)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title">${h(name)}</div>
                    <div class="zl-col-3">${via ? `<span class="zl-badge blue">${h(via)}</span>` : '<span class="zl-badge muted">CALL</span>'}</div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${lineTxt ? h(lineTxt) : '—'}</div>
                    <div class="zl-col-2 zl-right zl-mono zl-cell-muted">${exists ? 'Inspect →' : 'External'}</div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${copies.length ? `
          <div class="zl-detail-sec">
            <h2>Copybooks (${copies.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${copies.map((c) => {
                  const name = Array.isArray(c) ? c[0] : (c.name || '');
                  const lineTxt = Array.isArray(c) ? fmtLines(c[1]) : '';
                  const target = Array.isArray(c) ? (c[2] || '') : '';
                  const exists = !!(target && fileByPath.has(target));
                  return `<div class="zl-row ${exists ? 'zl-prog-call' : 'zl-row-static'}" ${exists ? `tabindex="0" role="button" data-target="${hk(target)}"` : ''}>
                    <div class="zl-col-4 zl-mono zl-cell-title">${h(name)}</div>
                    <div class="zl-col-3"><span class="zl-badge blue">Copybook</span></div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${lineTxt ? h(lineTxt) : '—'}</div>
                    <div class="zl-col-2 zl-right zl-mono zl-cell-muted">${exists ? 'Inspect →' : 'IBM / External'}</div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${dataRefs.length ? `
          <div class="zl-detail-sec">
            <h2>Data Accessed (${dataRefs.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-body">
                ${dataRefs.map((d) => {
                  const name = Array.isArray(d) ? d[0] : (d.name || '');
                  const kind = Array.isArray(d) ? d[1] : '';
                  const access = Array.isArray(d) ? d[2] : '';
                  const lineTxt = Array.isArray(d) ? fmtLines(d[3]) : '';
                  return `<div class="zl-row zl-row-static">
                    <div class="zl-col-4 zl-mono zl-cell-title zl-trunc">${h(name)}</div>
                    <div class="zl-col-3"><span class="zl-badge ${access.includes('write') ? 'peach' : 'green'}">${h(access || kind)}</span></div>
                    <div class="zl-col-5 zl-right zl-mono zl-cell-muted">${lineTxt ? h(lineTxt) : h(kind)}</div>
                  </div>`;
                }).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${rules.length ? `
          <div class="zl-detail-sec">
            <h2>Extracted Business Rules (${rules.length})</h2>
            <div class="zl-table-body">
              ${rules.slice(0, 20).map((r) => {
                const it = formatRule(r);
                return `
                <div class="zl-row zl-row-static zl-rule-row">
                  <div class="zl-col-2"><span class="zl-badge ${it.badgeCls}">${h(it.badge)}</span></div>
                  <div class="${it.loc ? 'zl-col-7' : 'zl-col-10'} zl-cell-title" style="font-weight:400;line-height:1.45;overflow-wrap:anywhere;">${h(it.text)}</div>
                  ${it.loc ? `<div class="zl-col-3 zl-right zl-mono zl-cell-muted zl-trunc" title="${hk(it.loc)}">${h(it.loc)}</div>` : ''}
                </div>
              `;
              }).join('')}
            </div>
          </div>
        ` : ''}

        ${(!calls.length && !copies.length && !dataRefs.length && !rules.length) ? '<div class="zl-empty">No call, copybook, data, or business rule details recorded for this member.</div>' : ''}
      </div>
    `;

    document.getElementById('zl-prog-back').addEventListener('click', () => (returnFn || renderPrograms)());
    document.getElementById('zl-prog-impact')?.addEventListener('click', () => window.ZL_OPEN_IMPACT?.('f:' + prog.path));
    document.getElementById('zl-prog-crud')?.addEventListener('click', () => window.ZL_OPEN_CRUD?.(prog.name));
    document.getElementById('zl-prog-map')?.addEventListener('click', () => openInMap('f:' + prog.path));
    bindRowActivation(main, '.zl-prog-call[data-target]', (el) => {
      const t = el.dataset.target;
      const f = fileByPath.get(t);
      if (!f) return;
      renderProgramDetail({ path: f.p, name: f.name || f.p.split('/').pop(), lang: (f.l || f.kind || '').toUpperCase(), desc: f.d || '', loc: f.loc || 0 }, returnFn || renderPrograms, backLabel);
    });
  }

  function renderPrograms() {
    const langOf = (f) => {
      const k = (f.l || f.k || f.lang || '').toUpperCase();
      if (f.kind === 'copybook' || k === 'COPYBOOK' || /\.(cpy|copy)$/i.test(f.p || '')) return 'COPYBOOK';
      if (k === 'BMS' || /\.bms$/i.test(f.p || '')) return 'BMS';
      if (k === 'COBOL' || /\.(cbl|cob)$/i.test(f.p || '')) return 'COBOL';
      if (k === 'ASM' || k === 'HLASM' || /\.(asm|s)$/i.test(f.p || '')) return 'ASM';
      if (k === 'REXX' || /\.rexx?$/i.test(f.p || '')) return 'REXX';
      if (k === 'PLI' || k === 'PL/I' || /\.(pli|pl1)$/i.test(f.p || '')) return 'PL/I';
      if (k === 'JCL' || /\.(jcl|proc)$/i.test(f.p || '')) return 'JCL';
      return k || 'OTHER';
    };
    // Deduplicate outgoing call edges (l.k === 'call') against code.calls
    const callTargetsByFile = new Map();
    const normTarget = (raw) => {
      const s = String(raw || '').replace(/^f:/, '').split('/').pop().replace(/\.[^.]+$/, '');
      return s.toUpperCase();
    };
    for (const l of links) {
      if (l.k === 'call' && l.a && l.b) {
        if (!callTargetsByFile.has(l.a)) callTargetsByFile.set(l.a, new Set());
        if (Array.isArray(l.names) && l.names.length) {
          for (const nm of l.names) callTargetsByFile.get(l.a).add(normTarget(nm));
        } else {
          callTargetsByFile.get(l.a).add(normTarget(l.b));
        }
      }
    }
    const rows = files.map((f) => {
      const lang = langOf(f);
      const code = codeMap[f.p] || {};
      const callSet = new Set(callTargetsByFile.get('f:' + f.p) || []);
      for (const c of code.calls || []) {
        const nm = Array.isArray(c) ? c[0] : (typeof c === 'object' && c ? (c.name || c.target) : c);
        if (nm) callSet.add(normTarget(nm));
      }
      return {
        path: f.p,
        name: f.name || (f.p || '').split('/').pop(),
        lang,
        desc: f.d || `${formatLangLabel(lang)} member`,
        loc: f.loc || 0,
        calls: callSet.size,
      };
    });
    const counts = new Map([['ALL', rows.length]]);
    for (const r of rows) counts.set(r.lang, (counts.get(r.lang) || 0) + 1);
    const langs = ['ALL', ...[...counts.keys()].filter((k) => k !== 'ALL')];

    let { activeLang, query, page, sortKey, sortDir } = progState;
    if (!langs.includes(activeLang)) { activeLang = 'ALL'; progState.activeLang = 'ALL'; }

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Programs</h1>
            <p>COBOL, JCL, ASM, REXX, PL/I, BMS and Copybooks</p>
          </div>
          ${searchBoxHtml('zl-prog-search', 'Search program, path, or summary...')}
        </header>
        <div class="zl-filter-bar" id="zl-prog-pills">
          ${langs.map((l) => `<button type="button" class="zl-filter-pill ${l === activeLang ? 'active' : ''}" aria-pressed="${l === activeLang ? 'true' : 'false'}" data-lang="${hk(l)}">${h(formatLangLabel(l, true))} (${counts.get(l)})</button>`).join('')}
        </div>
        <div class="zl-table-scroll">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="name" aria-sort="none"><span>Program</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="lang" aria-sort="none"><span>Language</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-4" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-1 right" data-sort="loc" aria-sort="none"><span>LOC</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-1 right" data-sort="calls" aria-sort="none"><span>Calls</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-prog-body"></div>
        </div>
        <div class="zl-empty" id="zl-prog-empty" hidden>No programs match your current filter.</div>
        <div class="zl-pager" id="zl-prog-pager">
          <span id="zl-prog-count"></span>
          <div class="zl-pager-btns" id="zl-prog-pager-btns">
            <button type="button" id="zl-prog-prev">← Prev</button>
            <span id="zl-prog-page"></span>
            <button type="button" id="zl-prog-next">Next →</button>
          </div>
        </div>
      </div>
    `;

    const body = document.getElementById('zl-prog-body');
    const empty = document.getElementById('zl-prog-empty');
    const countEl = document.getElementById('zl-prog-count');
    const pageEl = document.getElementById('zl-prog-page');
    const pagerBtns = document.getElementById('zl-prog-pager-btns');
    const prevBtn = document.getElementById('zl-prog-prev');
    const nextBtn = document.getElementById('zl-prog-next');

    function draw() {
      const q = query.trim().toLowerCase();
      let list = rows.filter((r) => (activeLang === 'ALL' || r.lang === activeLang)
        && (!q || r.name.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.path.toLowerCase().includes(q)));
      if (sortKey) {
        list = list.slice().sort((a, b) => {
          const cmp = (sortKey === 'loc' || sortKey === 'calls')
            ? a[sortKey] - b[sortKey]
            : String(a[sortKey]).localeCompare(String(b[sortKey]));
          return sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, sortKey, sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (page > pages) page = pages;
      const start = (page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);

      empty.hidden = total > 0;
      body.innerHTML = slice.map((r, i) => {
        const vsUrl = editorHref(r.path);
        const vsBtn = vsUrl
          ? `<a class="zl-icon-btn" href="${hk(vsUrl)}" data-prog-vs="${i}" title="${hk('Open ' + r.path + ' in VS Code')}" aria-label="${hk('Open ' + r.path + ' in VS Code')}">${ICONS.code}</a>`
          : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`;
        const hasMap = SC.exists('f:' + r.path);
        const mapBtn = hasMap
          ? `<button type="button" class="zl-icon-btn" data-prog-map="${i}" title="View in map" aria-label="View in map">${ICONS.map}</button>`
          : `<button type="button" class="zl-icon-btn" disabled title="Not on map" aria-label="Not on map">${ICONS.map}</button>`;
        return `
        <div class="zl-row" tabindex="0" role="button" data-pidx="${i}" data-path="${hk(r.path)}" title="${hk(r.name)} (${hk(r.path)}) — Click to inspect details">
          <div class="zl-col-2 zl-mono zl-cell-title zl-trunc" title="${hk(r.path)}">${h(r.name)}</div>
          <div class="zl-col-2"><span class="zl-badge ${r.lang === 'COBOL' ? '' : r.lang === 'COPYBOOK' || r.lang === 'BMS' ? 'blue' : 'muted'}">${h(formatLangLabel(r.lang))}</span></div>
          <div class="zl-col-4 zl-cell-muted zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
          <div class="zl-col-1 zl-right zl-mono zl-cell-muted">${r.loc.toLocaleString()}</div>
          <div class="zl-col-1 zl-right zl-mono zl-cell-muted">${r.calls}</div>
          <div class="zl-col-2 zl-right">
            <div class="zl-icon-actions">
              ${mapBtn}
              <button type="button" class="zl-icon-btn" disabled data-prog-test="${i}" title="Coming soon" aria-label="Test (Coming soon)">${ICONS.flask}</button>
              ${vsBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => renderProgramDetail(slice[+el.dataset.pidx], renderPrograms));
      body.querySelectorAll('[data-prog-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.progMap];
          if (r) openInMap('f:' + r.path);
        });
      });
      body.querySelectorAll('[data-prog-vs]').forEach((lnk) => {
        lnk.addEventListener('click', (ev) => {
          ev.stopPropagation();
        });
      });
      body.querySelectorAll('[data-prog-test]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} programs` : '0 programs';
      pageEl.textContent = `Page ${page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = page <= 1;
      nextBtn.disabled = page >= pages;
    }

    const syncProgState = () => Object.assign(progState, { activeLang, query, page, sortKey, sortDir });
    const progSearchEl = document.getElementById('zl-prog-search');
    if (progSearchEl && query) progSearchEl.value = query;
    bindSearchBox('zl-prog-search', (val) => { query = val; page = 1; syncProgState(); draw(); });
    main.querySelectorAll('#zl-prog-pills .zl-filter-pill').forEach((b) => {
      const isAct = b.dataset.lang === activeLang;
      b.classList.toggle('active', isAct);
      b.setAttribute('aria-pressed', String(isAct));
      b.addEventListener('click', () => {
        activeLang = b.dataset.lang;
        page = 1;
        syncProgState();
        main.querySelectorAll('#zl-prog-pills .zl-filter-pill').forEach((x) => {
          const on = x === b;
          x.classList.toggle('active', on);
          x.setAttribute('aria-pressed', String(on));
        });
        draw();
      });
    });
    main.querySelectorAll('.zl-sort-btn').forEach((b) => {
      b.addEventListener('click', () => {
        const k = b.dataset.sort;
        sortDir = sortKey === k && sortDir === 'asc' ? 'desc' : 'asc';
        sortKey = k;
        page = 1;
        syncProgState();
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (page > 1) { page--; syncProgState(); draw(); } });
    nextBtn.addEventListener('click', () => { page++; syncProgState(); draw(); });
    draw();

  }

  // ---------- View: Resources & Resource Detail ----------
  const resourcesState = { activeType: 'all', query: '', page: 1, sortKey: null, sortDir: 'asc' };

  const FIELD_CAT_COLOR = {
    alphanumeric: '#8caaee',
    alphabetic: '#8caaee',
    numeric: '#a6d189',
    numeric_edited: '#81c8be',
    alphanumeric_edited: '#99d1db',
    national: '#ca9ee6',
    dbcs: '#ca9ee6',
    pointer: '#ef9f76',
    index: '#ef9f76',
    float: '#e78284',
    boolean: '#e5c890',
  };
  function fieldColor(f) {
    if (f.filler) return '#737994';
    if (f.use && /COMP|BINARY|PACKED/i.test(f.use)) return /3|PACKED/i.test(f.use) ? '#f4b8e4' : '#ef9f76';
    return FIELD_CAT_COLOR[f.cat] || '#babbf1';
  }

  function renderResourceDetail(item) {
    main.scrollTop = 0;
    const ds = item.dataset || null;
    const dev = item.devres || null;
    const schema = dev?.schema || null;
    const layouts = ds?.layouts || [];
    let layoutIdx = 0;
    let recIdx = 0;
    let viewIdx = 0;

    function draw() {
      let bodyHtml = '';
      if (layouts.length) {
        const l = layouts[layoutIdx] || layouts[0];
        const records = l.records || [];
        const rec = records[recIdx] || records[0];
        const v = rec?.views?.[viewIdx] || rec?.views?.[0];
        const fields = v?.fields || [];
        const recLen = rec?.length || v?.length || 0;
        const total = Math.max(v?.length || recLen, 1);
        const byteBar = fields.length ? `
          <div class="zl-byte-bar">
            ${fields.map((f) => {
              const len = Math.max(1, f.len || 1);
              const tip = `${f.q || f.n || 'FILLER'} ${f.pic ? 'PIC ' + f.pic : ''} bytes ${(f.off ?? 0) + 1}–${(f.off ?? 0) + len}`;
              return `<span style="flex:${len} 0 0;background:${fieldColor(f)}" title="${hk(tip)}">${(len * 600 / total) > 36 ? h(f.n || 'FILLER') : ''}</span>`;
            }).join('')}
          </div>
          <div class="zl-byte-scale"><span>Byte 1</span><span>${h(v?.length || recLen)} bytes</span></div>
        ` : '';
        bodyHtml += `
          <div class="zl-detail-sec">
            <h2>Copybook Layout (${h((l.source?.path || '').split('/').pop() || rec?.name || 'Record')}${recLen ? ` · ${h(recLen)} bytes` : ''})</h2>
            ${layouts.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 12px;">${layouts.map((x, i) => `<button type="button" class="zl-filter-pill ${i === layoutIdx ? 'active' : ''}" aria-pressed="${i === layoutIdx ? 'true' : 'false'}" data-lidx="${i}">${h((x.source?.path || '').split('/').pop() || 'Layout ' + (i + 1))}</button>`).join('')}</div>` : ''}
            ${records.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 12px;">${records.map((r, i) => `<button type="button" class="zl-filter-pill ${i === recIdx ? 'active' : ''}" aria-pressed="${i === recIdx ? 'true' : 'false'}" data-ridx="${i}" title="${hk((r.length || 0) + ' bytes')}">01 ${h(r.name || 'Record ' + (i + 1))}</button>`).join('')}</div>` : ''}
            ${rec?.views?.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 12px;">${rec.views.map((vw, i) => `<button type="button" class="zl-filter-pill ${i === viewIdx ? 'active' : ''}" aria-pressed="${i === viewIdx ? 'true' : 'false'}" data-vidx="${i}">${h(vw.redefines ? vw.name + ' REDEFINES ' + vw.redefines : 'As declared')}</button>`).join('')}</div>` : ''}
            ${byteBar}
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-hdr">
                <div class="zl-col-1">Off</div>
                <div class="zl-col-1">Len</div>
                <div class="zl-col-1">Lv</div>
                <div class="zl-col-5">Field Name</div>
                <div class="zl-col-4">PIC / Usage</div>
              </div>
              <div class="zl-table-body">
                ${fields.map((f) => {
                  const offNum = Number(f.off ?? 0);
                  const offTxt = Number.isFinite(offNum) ? offNum + 1 : (f.off ?? '—');
                  return `
                  <div class="zl-row zl-row-static ${f.filler ? 'zl-filler' : ''}">
                    <div class="zl-col-1 zl-mono zl-cell-muted">${h(offTxt)}</div>
                    <div class="zl-col-1 zl-mono zl-cell-muted">${h(f.len ?? '—')}</div>
                    <div class="zl-col-1 zl-mono zl-cell-muted">${h(f.lv ?? '—')}</div>
                    <div class="zl-col-5 zl-mono zl-cell-title zl-trunc" title="${hk(f.q || f.n || 'FILLER')}"><span class="zl-sw" style="background:${fieldColor(f)}"></span>${h(f.n || 'FILLER')}${f.sub ? h(`(${f.sub.join(',')})`) : ''}</div>
                    <div class="zl-col-4 zl-mono zl-cell-muted zl-trunc">${h([f.pic ? 'PIC ' + f.pic : '', f.use || '', f.cat || ''].filter(Boolean).join(' · '))}</div>
                  </div>
                `;
                }).join('')}
              </div>
            </div>
            ${l.source?.text ? `<div class="zl-detail-sec"><div class="zl-code-hdr"><h2>Copybook Source (${h(l.source.path || '')})</h2><button type="button" class="zl-copy-btn" data-copy-code>Copy</button></div><pre class="zl-code-block">${h(l.source.text)}</pre></div>` : ''}
          </div>
        `;
      } else if (schema && schema.kind === 'db2') {
        const cols = schema.columns || [];
        bodyHtml += `
          <div class="zl-detail-sec">
            <h2>DB2 Columns (${cols.length})</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-hdr">
                <div class="zl-col-1">#</div>
                <div class="zl-col-4">Column</div>
                <div class="zl-col-3">SQL Type</div>
                <div class="zl-col-2">Nullable</div>
                <div class="zl-col-2 zl-right">Key</div>
              </div>
              <div class="zl-table-body">
                ${cols.map((c) => `
                  <div class="zl-row zl-row-static">
                    <div class="zl-col-1 zl-mono zl-cell-muted">${h(c.pos ?? '—')}</div>
                    <div class="zl-col-4 zl-mono zl-cell-title">${h(c.n)}</div>
                    <div class="zl-col-3 zl-mono zl-cell-muted">${h(c.type)}</div>
                    <div class="zl-col-2 zl-mono zl-cell-muted">${c.nullable ? 'YES' : 'NOT NULL'}</div>
                    <div class="zl-col-2 zl-right">${c.pk ? '<span class="zl-badge blue">PK</span>' : '<span class="zl-cell-muted">—</span>'}</div>
                  </div>
                `).join('')}
              </div>
            </div>
          </div>
          ${schema.text ? `<div class="zl-detail-sec"><div class="zl-code-hdr"><h2>DDL (${h(schema.source || '')})</h2><button type="button" class="zl-copy-btn" data-copy-code>Copy</button></div><pre class="zl-code-block">${h(schema.text)}</pre></div>` : ''}
        `;
      } else if (schema && schema.kind === 'ims') {
        const fields = schema.fields || [];
        const psbs = schema.psbs || [];
        bodyHtml += `
          <div class="zl-detail-sec">
            <h2>IMS Segment Fields (${h(schema.database || '')}${schema.parent ? ` · parent ${h(schema.parent)}` : ''} · ${h(schema.bytes || 0)} bytes)</h2>
            <div class="zl-table-scroll zl-table-compact">
              <div class="zl-table-hdr">
                <div class="zl-col-2">Offset</div>
                <div class="zl-col-2">Length</div>
                <div class="zl-col-4">Field</div>
                <div class="zl-col-2">Type</div>
                <div class="zl-col-2 zl-right">Key</div>
              </div>
              <div class="zl-table-body">
                ${fields.map((f) => {
                  const offNum = Number(f.off ?? 0);
                  const offTxt = Number.isFinite(offNum) ? offNum + 1 : (f.off ?? '—');
                  return `
                  <div class="zl-row zl-row-static">
                    <div class="zl-col-2 zl-mono zl-cell-muted">${h(offTxt)}</div>
                    <div class="zl-col-2 zl-mono zl-cell-muted">${h(f.len ?? '—')}</div>
                    <div class="zl-col-4 zl-mono zl-cell-title">${h(f.n)}</div>
                    <div class="zl-col-2 zl-mono zl-cell-muted">${h(f.type || '')}</div>
                    <div class="zl-col-2 zl-right">${f.key ? `<span class="zl-badge green">${f.unique ? 'SEQ U' : 'KEY'}</span>` : '<span class="zl-cell-muted">—</span>'}</div>
                  </div>
                `;
                }).join('') || '<div class="zl-empty">No segment fields defined.</div>'}
              </div>
            </div>
          </div>
          ${psbs.length ? `
            <div class="zl-detail-sec">
              <h2>PSB Views (${psbs.length})</h2>
              <div class="zl-table-scroll zl-table-compact">
                <div class="zl-table-hdr">
                  <div class="zl-col-3">PSB</div>
                  <div class="zl-col-3">DBD</div>
                  <div class="zl-col-4">Sensitive Fields</div>
                  <div class="zl-col-2 zl-right">PROCOPT</div>
                </div>
                <div class="zl-table-body">
                  ${psbs.map((p) => `
                    <div class="zl-row zl-row-static">
                      <div class="zl-col-3 zl-mono zl-cell-title">${h(p.psb)}</div>
                      <div class="zl-col-3 zl-mono zl-cell-muted">${h(p.dbd)}</div>
                      <div class="zl-col-4 zl-mono zl-cell-muted zl-trunc" title="${hk((p.fields || []).join(', '))}">${h((p.fields || []).join(', ') || 'All')}</div>
                      <div class="zl-col-2 zl-right zl-mono"><span class="zl-badge">${h(p.procopt || '—')}</span></div>
                    </div>
                  `).join('')}
                </div>
              </div>
            </div>
          ` : ''}
          ${schema.text ? `<div class="zl-detail-sec"><div class="zl-code-hdr"><h2>DBD Source (${h(schema.source || '')})</h2><button type="button" class="zl-copy-btn" data-copy-code>Copy</button></div><pre class="zl-code-block">${h(schema.text)}</pre></div>` : ''}
        `;
      } else {
        bodyHtml += '<div class="zl-empty">No copybook layout, DDL, or DBD was recorded for this resource in the scan.</div>';
      }

      // Deduplicate readers/writers into a single row per program, and include DB2/IMS graph link users
      const fileByPath = new Map(files.map((f) => [f.p, f]));
      const userModes = new Map();
      const noteUser = (p, mode) => {
        if (!p) return;
        if (!userModes.has(p)) userModes.set(p, { read: false, write: false, ref: false });
        userModes.get(p)[mode] = true;
      };
      for (const p of ds?.writers || []) noteUser(p, 'write');
      for (const p of ds?.readers || []) noteUser(p, 'read');
      const targetIds = new Set([item.id].filter(Boolean));
      if (dev) {
        if (dev.kind === 'db2_table') targetIds.add('n:ext.db2.' + dev.name);
        if (dev.kind === 'ims_segment') {
          targetIds.add('n:ext.ims.' + dev.name);
          if (dev.schema?.database) targetIds.add('n:ext.ims.' + dev.schema.database);
        }
      }
      for (const l of links) {
        if (l.a && l.a.startsWith('f:') && targetIds.has(l.b)) {
          noteUser(l.a.slice(2), 'ref');
        }
      }
      const userRows = [...userModes.entries()].map(([p, m]) => {
        const badge = m.read && m.write
          ? { text: 'Read / Write', cls: 'peach' }
          : m.write
            ? { text: 'Writer', cls: 'peach' }
            : m.read
              ? { text: 'Reader', cls: 'blue' }
              : { text: 'Uses', cls: '' };
        const onMap = SC.exists('f:' + p);
        const canOpen = onMap || fileByPath.has(p);
        return { p, badge, onMap, canOpen };
      });
      const refsHtml = userRows.length ? `
        <div class="zl-detail-sec">
          <h2>Programs &amp; Jobs Using This Resource (${userRows.length})</h2>
          <div class="zl-table-scroll zl-table-compact">
            <div class="zl-table-hdr">
              <div class="zl-col-8">Program / Member</div>
              <div class="zl-col-4 zl-right">Access</div>
            </div>
            <div class="zl-table-body">
              ${userRows.map((u) => `
                <div class="zl-row ${u.canOpen ? 'zl-res-ref' : 'zl-row-static'}" ${u.canOpen ? `tabindex="0" role="button" data-ref="${hk('f:' + u.p)}" data-path="${hk(u.p)}" title="Click to open ${hk(u.p)} ${u.onMap ? 'in the map' : 'details'}"` : ''}>
                  <div class="zl-col-8 zl-mono zl-cell-title zl-trunc" title="${hk(u.p)}">${h(u.p)}</div>
                  <div class="zl-col-4 zl-right"><span class="zl-badge ${u.badge.cls}">${h(u.badge.text)}</span></div>
                  ${u.canOpen ? '<span class="zl-row-arrow">→</span>' : ''}
                </div>
              `).join('')}
            </div>
          </div>
        </div>
      ` : '';

      main.innerHTML = `
        <div class="zl-page">
          <div class="zl-detail-actions">
            <button type="button" class="zl-back-btn" id="zl-res-back">← Back to Resources</button>
            <div class="zl-detail-actions-right">
              <button type="button" class="zl-back-btn" id="zl-res-lineage">Data lineage →</button>
              ${item.id && SC.exists(item.id) ? `<button type="button" class="zl-back-btn" id="zl-res-map">Open in map →</button>` : ''}
            </div>
          </div>
          <header class="zl-page-hdr">
            <div>
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px;">
                <h1 class="zl-mono">${h(item.name)}</h1>
                <span class="zl-badge ${item.type === 'DB2' ? 'blue' : item.type === 'IMS' ? 'green' : ''}">${h(item.badge)}</span>
              </div>
              <p>${h(dev?.summary || item.usage || '')}</p>
            </div>
          </header>
          ${bodyHtml}
          ${refsHtml}
        </div>
      `;

      document.getElementById('zl-res-back').addEventListener('click', renderResources);
      document.getElementById('zl-res-lineage')?.addEventListener('click', () => window.ZL_OPEN_LINEAGE?.(lineageName(item), lineageKind(item)));
      document.getElementById('zl-res-map')?.addEventListener('click', () => openInMap(item.id));
      main.querySelectorAll('[data-lidx]').forEach((b) => b.addEventListener('click', () => { layoutIdx = +b.dataset.lidx; recIdx = 0; viewIdx = 0; draw(); }));
      main.querySelectorAll('[data-ridx]').forEach((b) => b.addEventListener('click', () => { recIdx = +b.dataset.ridx; viewIdx = 0; draw(); }));
      main.querySelectorAll('[data-vidx]').forEach((b) => b.addEventListener('click', () => { viewIdx = +b.dataset.vidx; draw(); }));
      main.querySelectorAll('[data-copy-code]').forEach((b) => b.addEventListener('click', () => {
        const pre = b.closest('.zl-detail-sec')?.querySelector('pre.zl-code-block');
        if (pre) copyText(pre.textContent, b);
      }));
      bindRowActivation(main, '.zl-res-ref', (el) => {
        const ref = el.dataset.ref;
        if (ref && SC.exists(ref)) openInMap(ref);
        else {
          const f = fileByPath.get(el.dataset.path);
          if (f) renderProgramDetail({ path: f.p, name: f.name || f.p.split('/').pop(), lang: (f.l || f.kind || '').toUpperCase(), desc: f.d || '', loc: f.loc || 0 }, () => renderResourceDetail(item), 'Back to Resource');
        }
      });
    }
    draw();

  }

  // The Data Lineage store kind of a Resources item, so two stores with one
  // name (a dataset and a DB2 table) open the lineage of the one clicked.
  // Every IMS item is a segment store: an outside ext.ims card (badge
  // 'IMS DB') comes from a uses_ims_segment link, and lineage keeps no
  // database-level IMS stores.
  function lineageKind(item) {
    if (item.dataset) return 'dataset';
    if (item.type === 'DB2') return 'db2_table';
    if (item.type === 'IMS') return 'ims_segment';
    return 'dataset';
  }

  // The Data Lineage store name of a Resources item: an IMS segment with
  // its database (DB1.SEG), so a segment two DBDs define opens the one shown.
  function lineageName(item) {
    const db = item.type === 'IMS' ? item.devres?.schema?.database : '';
    return db ? `${db}.${item.name}` : item.name;
  }

  // The resources the Resources view lists (datasets, DB2 tables and IMS
  // segments, outside data stores); the command palette indexes the same list.
  function resourceItems() {
    const items = [];
    const devres = G.devres || [];
    for (const d of datasets) {
      const kind = d.kind || 'DATASET';
      const firstL = d.layouts?.[0];
      const layout = (firstL?.source?.path || '').split('/').pop() || firstL?.records?.[0]?.name || '—';
      const rCount = (d.readers || []).length;
      const wCount = (d.writers || []).length;
      items.push({
        id: 'n:' + (nodes.find((n) => n.dataset === d.name)?.id || ''),
        name: d.name,
        type: kind.toUpperCase().includes('DB2') ? 'DB2' : kind.toUpperCase().includes('IMS') ? 'IMS' : (d.cics_files?.length || kind.toUpperCase().includes('CICS')) ? 'CICS' : 'VSAM',
        badge: d.cics_files?.length ? `CICS ${d.cics_files.join(', ')}` : kind,
        layout,
        usage: `${rCount} ${rCount === 1 ? 'reader' : 'readers'} · ${wCount} ${wCount === 1 ? 'writer' : 'writers'}`,
        score: rCount + wCount,
        dataset: d,
      });
    }
    for (const dr of devres) {
      const isDb2 = dr.kind === 'db2_table';
      const isIms = dr.kind === 'ims_segment';
      if (!isDb2 && !isIms) continue;
      const src = (dr.file || '').split('/').pop() || '—';
      const colCount = dr.schema?.columns?.length || dr.schema?.fields?.length || 0;
      items.push({
        id: `n:dr.${dr.kind}.${dr.name}`,
        name: dr.name,
        type: isDb2 ? 'DB2' : 'IMS',
        badge: isDb2 ? 'DB2 TABLE' : 'IMS SEGMENT',
        layout: src,
        usage: colCount ? `${colCount} fields` : (dr.summary || 'Schema'),
        score: colCount || 1,
        devres: dr,
      });
    }
    for (const n of nodes) {
      if (n.id?.startsWith('ext.db2.') || n.id?.startsWith('ext.ims.')) {
        const dup = items.some((x) => x.name === n.label
          || x.id === 'n:' + n.id
          || (x.devres && (x.devres.name === n.label || x.devres.schema?.database === n.label)));
        if (dup) continue;
        const isDb2 = n.id.startsWith('ext.db2.');
        items.push({
          id: 'n:' + n.id,
          name: n.label || n.id,
          type: isDb2 ? 'DB2' : 'IMS',
          badge: isDb2 ? 'DB2 TABLE' : 'IMS DB',
          layout: '—',
          usage: n.d || n.summary || 'External data store',
          score: 1,
        });
      }
    }
    return items;
  }

  function renderResources() {
    const items = resourceItems();
    const counts = {
      all: items.length,
      VSAM: items.filter((x) => x.type === 'VSAM').length,
      DB2: items.filter((x) => x.type === 'DB2').length,
      IMS: items.filter((x) => x.type === 'IMS').length,
      CICS: items.filter((x) => x.type === 'CICS').length,
    };

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Resources</h1>
            <p>IMS, DB2, VSAM datasets, and shared data</p>
          </div>
          ${searchBoxHtml('zl-res-search', 'Search resource, type, or layout...', resourcesState.query)}
        </header>
        <div class="zl-filter-bar" id="zl-res-pills">
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'all' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'all' ? 'true' : 'false'}" data-type="all">All (${counts.all})</button>
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'VSAM' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'VSAM' ? 'true' : 'false'}" data-type="VSAM">Datasets / VSAM (${counts.VSAM})</button>
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'DB2' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'DB2' ? 'true' : 'false'}" data-type="DB2">DB2 Tables (${counts.DB2})</button>
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'IMS' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'IMS' ? 'true' : 'false'}" data-type="IMS">IMS Databases (${counts.IMS})</button>
          <button type="button" class="zl-filter-pill ${resourcesState.activeType === 'CICS' ? 'active' : ''}" aria-pressed="${resourcesState.activeType === 'CICS' ? 'true' : 'false'}" data-type="CICS">CICS Files (${counts.CICS})</button>
        </div>
        <div class="zl-table-scroll zl-res-table">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn" data-sort="name" aria-sort="none"><span>Resource</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn" data-sort="type" aria-sort="none"><span>Type</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn" data-sort="layout" aria-sort="none"><span>Layout / Schema</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn right" data-sort="score" aria-sort="none"><span>Usage</span>${ICONS.sort}</button>
            <div class="zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-res-body"></div>
        </div>
        <div class="zl-empty" id="zl-res-empty" hidden>No resources match your current filter.</div>
        <div class="zl-pager">
          <span id="zl-res-count"></span>
          <div class="zl-pager-btns" id="zl-res-pager-btns">
            <button type="button" id="zl-res-prev">← Prev</button>
            <span id="zl-res-page"></span>
            <button type="button" id="zl-res-next">Next →</button>
          </div>
        </div>
      </div>
    `;

    const body = document.getElementById('zl-res-body');
    const empty = document.getElementById('zl-res-empty');
    const countEl = document.getElementById('zl-res-count');
    const pageEl = document.getElementById('zl-res-page');
    const pagerBtns = document.getElementById('zl-res-pager-btns');
    const prevBtn = document.getElementById('zl-res-prev');
    const nextBtn = document.getElementById('zl-res-next');
    function draw() {
      const q = resourcesState.query.trim().toLowerCase();
      let list = items.filter((r) => (resourcesState.activeType === 'all' || r.type === resourcesState.activeType)
        && (!q || String(r.name || '').toLowerCase().includes(q) || String(r.layout || '').toLowerCase().includes(q) || String(r.badge || '').toLowerCase().includes(q)));
      if (resourcesState.sortKey) {
        const k = resourcesState.sortKey;
        list = list.slice().sort((a, b) => {
          const cmp = k === 'score' ? a.score - b.score : String(a[k]).localeCompare(String(b[k]));
          return resourcesState.sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, resourcesState.sortKey, resourcesState.sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (resourcesState.page > pages) resourcesState.page = pages;
      const start = (resourcesState.page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      empty.hidden = total > 0;
      body.innerHTML = slice.map((r, i) => {
        const hasLayout = (r.dataset?.layouts || []).length > 0;
        const flaskTip = hasLayout
          ? 'Generate test data from layout'
          : 'No COBOL record layout for this resource';
        return `
        <div class="zl-row" tabindex="0" role="button" data-ridx="${i}" title="Click to inspect ${hk(r.name)} (${hk(r.badge)}) fields &amp; usage">
          <div class="zl-mono zl-cell-title zl-trunc" title="${hk(r.name)}">${h(r.name)}</div>
          <div><span class="zl-badge zl-badge-trunc ${r.type === 'DB2' ? 'blue' : r.type === 'IMS' ? 'green' : ''}" title="${hk(r.badge)}">${h(r.badge)}</span></div>
          <div class="zl-mono zl-cell-muted zl-trunc" title="${hk(r.layout)}">${h(r.layout)}</div>
          <div class="zl-right zl-mono zl-cell-muted zl-trunc" title="${hk(r.usage)}">${h(r.usage)}</div>
          <div class="zl-right">
            <div class="zl-icon-actions">
              <button type="button" class="zl-icon-btn" data-res-inspect="${i}" title="Inspect fields &amp; usage" aria-label="Inspect fields &amp; usage">${ICONS.search}</button>
              <button type="button" class="zl-icon-btn" data-res-lineage="${i}" title="View data lineage" aria-label="View data lineage">${ICONS.lineage}</button>
              <button type="button" class="zl-icon-btn" ${hasLayout ? '' : 'disabled'} data-res-data="${i}" title="${hk(flaskTip)}" aria-label="${hk(flaskTip)}">${ICONS.flask}</button>
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => renderResourceDetail(slice[+el.dataset.ridx]));
      body.querySelectorAll('[data-res-inspect]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const it = slice[+btn.dataset.resInspect];
          if (it) renderResourceDetail(it);
        });
      });
      body.querySelectorAll('[data-res-lineage]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const it = slice[+btn.dataset.resLineage];
          if (it) window.ZL_OPEN_LINEAGE?.(lineageName(it), lineageKind(it));
        });
      });
      body.querySelectorAll('[data-res-data]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const it = slice[+btn.dataset.resData];
          if (it && (it.dataset?.layouts || []).length) renderResourceTestData(it);
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} resources` : '0 resources';
      pageEl.textContent = `Page ${resourcesState.page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = resourcesState.page <= 1;
      nextBtn.disabled = resourcesState.page >= pages;
    }
    bindSearchBox('zl-res-search', (val) => { resourcesState.query = val; resourcesState.page = 1; draw(); });
    main.querySelectorAll('#zl-res-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        resourcesState.activeType = b.dataset.type;
        resourcesState.page = 1;
        main.querySelectorAll('#zl-res-pills .zl-filter-pill').forEach((x) => {
          const on = x === b;
          x.classList.toggle('active', on);
          x.setAttribute('aria-pressed', String(on));
        });
        draw();
      });
    });
    main.querySelectorAll('.zl-sort-btn').forEach((b) => {
      b.addEventListener('click', () => {
        const k = b.dataset.sort;
        resourcesState.sortDir = resourcesState.sortKey === k && resourcesState.sortDir === 'asc' ? 'desc' : 'asc';
        resourcesState.sortKey = k;
        resourcesState.page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (resourcesState.page > 1) { resourcesState.page--; draw(); } });
    nextBtn.addEventListener('click', () => { resourcesState.page++; draw(); });
    draw();

    function renderResourceTestData(item) {
      const d = item.dataset;
      const layouts = d?.layouts || [];
      let layIdx = 0, recIdx = 0, viewIdx = 0;
      let rows = 10, seed = '', fmt = 'csv', busy = false, out = null, reqSeq = 0;
      const canGenerate = !!(SERVER && SERVER.token && !SC.exported);
      const host = document.createElement('div');
      main.innerHTML = '';
      main.appendChild(host);

      function paint() {
        if (!host.isConnected) return;
        const l = layouts[layIdx] || layouts[0];
        const records = l?.records || [];
        const rec = records[recIdx] || records[0];
        const views = rec?.views || [];
        const v = views[viewIdx] || views[0];

        host.innerHTML = `
          <div class="zl-page">
            <div class="zl-detail-actions">
              <button type="button" class="zl-back-btn" id="zl-resd-back">← Back to Resources</button>
              <div class="zl-detail-actions-right">
                <button type="button" class="zl-back-btn" id="zl-resd-inspect">Inspect layout →</button>
                ${item.id && SC.exists(item.id) ? `<button type="button" class="zl-back-btn" id="zl-resd-map">Open in map →</button>` : ''}
              </div>
            </div>
            <header class="zl-page-hdr">
              <div>
                <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                  <h1>Generate Test Data — ${h(d.name)}</h1>
                  <span class="zl-badge">${h(item.badge)}</span>
                </div>
                <p>${h(item.usage)} · ${layouts.length} ${layouts.length === 1 ? 'COBOL record layout' : 'COBOL record layouts'}</p>
              </div>
            </header>

            ${l && rec ? `
              <section class="zl-detail-sec" style="margin-top:18px;">
                <h2>Layout: ${h(rec.name)} (${h(rec.length || v?.length || 0)} bytes)</h2>
                ${layouts.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 10px;">${layouts.map((x, i) => `<button type="button" class="zl-filter-pill ${i === layIdx ? 'active' : ''}" aria-pressed="${i === layIdx ? 'true' : 'false'}" data-lidx="${i}">${h((x.source?.path || '').split('/').pop() || 'Layout ' + (i + 1))}</button>`).join('')}</div>` : ''}
                ${records.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 10px;">${records.map((rc, i) => `<button type="button" class="zl-filter-pill ${i === recIdx ? 'active' : ''}" aria-pressed="${i === recIdx ? 'true' : 'false'}" data-ridx="${i}">${h(rc.name || 'Record ' + (i + 1))}</button>`).join('')}</div>` : ''}
                ${views.length > 1 ? `<div class="zl-filter-bar" style="padding:0 0 10px;">${views.map((vw, i) => `<button type="button" class="zl-filter-pill ${i === viewIdx ? 'active' : ''}" aria-pressed="${i === viewIdx ? 'true' : 'false'}" data-vidx="${i}">${h(vw.redefines ? vw.name + ' REDEFINES ' + vw.redefines : 'As declared')}</button>`).join('')}</div>` : ''}

                <div style="display:flex;flex-wrap:wrap;align-items:flex-end;gap:12px;margin:12px 0 16px;padding:14px 16px;border-radius:8px;background:var(--frappe-mantle);border:1px solid var(--hair);">
                  <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--frappe-subtext1);">
                    Rows
                    <input id="zl-resd-rows" type="number" min="1" max="10000" value="${hk(rows)}" style="width:90px;padding:6px 8px;border-radius:6px;border:1px solid var(--hair-2);background:var(--frappe-base);color:var(--frappe-text);font-family:var(--mono);font-size:12px;">
                  </label>
                  <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--frappe-subtext1);">
                    Seed
                    <input id="zl-resd-seed" type="text" placeholder="auto" value="${hk(seed)}" style="width:90px;padding:6px 8px;border-radius:6px;border:1px solid var(--hair-2);background:var(--frappe-base);color:var(--frappe-text);font-family:var(--mono);font-size:12px;">
                  </label>
                  <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--frappe-subtext1);">
                    Format
                    <select id="zl-resd-fmt" style="padding:6px 10px;border-radius:6px;border:1px solid var(--hair-2);background:var(--frappe-base);color:var(--frappe-text);font-family:var(--mono);font-size:12px;">
                      <option value="csv" ${fmt === 'csv' ? 'selected' : ''}>CSV (readable)</option>
                      <option value="records-ascii" ${fmt === 'records-ascii' ? 'selected' : ''}>Fixed-width ASCII</option>
                      <option value="records" ${fmt === 'records' ? 'selected' : ''}>EBCDIC binary (.bin)</option>
                      <option value="hex" ${fmt === 'hex' ? 'selected' : ''}>Hex dump</option>
                    </select>
                  </label>
                  <button type="button" class="zl-back-btn" id="zl-resd-gen" ${(!canGenerate || busy) ? 'disabled' : ''} style="border-color:var(--frappe-lavender);color:var(--frappe-lavender);">
                    ${busy ? 'Generating…' : 'Generate test data'}
                  </button>
                  ${out && !out.error ? `<button type="button" class="zl-back-btn" id="zl-resd-dl">Download</button>` : ''}
                </div>

                ${!canGenerate ? `<p style="font-size:12.5px;color:var(--frappe-subtext0);">Live generation requires <code>lu floorplan serve</code>. CLI equivalent: <code>lu testdata --rows ${h(rows)}</code></p>` : ''}
                ${out?.error ? `<p style="font-size:13px;color:var(--frappe-red);">${h(out.error)}</p>` : ''}
                ${out && out.text != null ? `<pre class="zl-code-block">${h(out.text)}</pre>` : ''}
                ${out && out.base64 ? `<p style="font-size:13px;color:var(--frappe-green);">Generated ${h(out.rows ?? rows)} EBCDIC records (${h(out.bytes ?? '?')} bytes). Click <strong>Download</strong> to save <code>.bin</code>.</p>` : ''}
              </section>
            ` : ''}
          </div>
        `;

        document.getElementById('zl-resd-back')?.addEventListener('click', () => { reqSeq++; renderResources(); });
        document.getElementById('zl-resd-inspect')?.addEventListener('click', () => { reqSeq++; renderResourceDetail(item); });
        document.getElementById('zl-resd-map')?.addEventListener('click', () => { reqSeq++; openInMap(item.id); });
        host.querySelectorAll('[data-lidx]').forEach((b) => b.addEventListener('click', () => { reqSeq++; layIdx = +b.dataset.lidx; recIdx = 0; viewIdx = 0; busy = false; out = null; paint(); }));
        host.querySelectorAll('[data-ridx]').forEach((b) => b.addEventListener('click', () => { reqSeq++; recIdx = +b.dataset.ridx; viewIdx = 0; busy = false; out = null; paint(); }));
        host.querySelectorAll('[data-vidx]').forEach((b) => b.addEventListener('click', () => { reqSeq++; viewIdx = +b.dataset.vidx; busy = false; out = null; paint(); }));

        const syncInputs = () => {
          const rEl = document.getElementById('zl-resd-rows');
          const sEl = document.getElementById('zl-resd-seed');
          const fEl = document.getElementById('zl-resd-fmt');
          if (rEl) rows = Math.max(1, Math.min(10000, parseInt(rEl.value, 10) || 10));
          if (sEl) seed = sEl.value.trim();
          if (fEl) fmt = fEl.value;
        };

        document.getElementById('zl-resd-gen')?.addEventListener('click', async () => {
          syncInputs();
          let parsedSeed = null;
          if (seed !== '') {
            const n = Number(seed);
            if (!Number.isFinite(n) || !Number.isInteger(n)) {
              out = { error: 'Seed must be a whole number (or leave blank for auto).' };
              paint();
              return;
            }
            parsedSeed = n;
          }
          const ascii = fmt === 'records-ascii';
          const body = {
            dataset: d.name,
            program: l.program,
            fd: l.fd,
            record: rec.name,
            view: v?.redefines ? v.name : null,
            rows,
            seed: parsedSeed,
            format: ascii ? 'records' : fmt,
            charset: ascii ? 'ascii' : 'ebcdic',
          };
          const myReq = ++reqSeq;
          const mySel = { layIdx, recIdx, viewIdx };
          busy = true; out = null; paint();
          let nextOut;
          try {
            const resp = await fetch('/api/mockdata', {
              method: 'POST',
              headers: { 'content-type': 'application/json', 'x-floorplan-token': SERVER.token },
              body: JSON.stringify(body),
            });
            const { ok, status, data: res } = await parseJsonResponse(resp);
            nextOut = ok && res && (res.text != null || res.base64)
              ? res
              : { error: (res && res.error) || (!ok ? `Generating failed (HTTP ${status}).` : 'Generating failed.') };
          } catch {
            nextOut = { error: 'Could not reach the map server.' };
          }
          if (!host.isConnected || myReq !== reqSeq || mySel.layIdx !== layIdx || mySel.recIdx !== recIdx || mySel.viewIdx !== viewIdx) {
            return;
          }
          out = nextOut;
          busy = false;
          paint();
        });

        document.getElementById('zl-resd-dl')?.addEventListener('click', () => {
          if (!out) return;
          const rawBase = `${d.name || 'dataset'}.${rec.name || 'records'}`;
          const base = rawBase.replace(/[^A-Za-z0-9_.-]+/g, '-').replace(/^-+|-+$/g, '') || 'records';
          let blob, name;
          if (out.base64) {
            const raw = atob(out.base64), bytes = new Uint8Array(raw.length);
            for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
            blob = new Blob([bytes], { type: 'application/octet-stream' }); name = base + '.bin';
          } else {
            blob = new Blob([out.text], { type: fmt === 'csv' ? 'text/csv' : 'text/plain' });
            name = base + (fmt === 'csv' ? '.csv' : '.txt');
          }
          const a = document.createElement('a');
          a.href = URL.createObjectURL(blob); a.download = name;
          document.body.appendChild(a); a.click(); a.remove();
          setTimeout(() => URL.revokeObjectURL(a.href), 4000);
        });
      }

      paint();
    }

  }

  // One shell argument, for a command the user pastes: a path with a space
  // (or another character a shell splits or expands on) goes in double
  // quotes, which cmd, PowerShell and sh all read as one argument.
  const shellArg = (p) => (/^[\w./:\\@+-]+$/.test(p) ? p : `"${String(p).replace(/(["$`])/g, '\\$1')}"`);

  // ---------- View: Transaction ----------
  function renderTransaction() {
    const screenByFile = new Map(screens.map((s) => [s.file, s]));
    // a route's method says what it is: TRAN is a CICS transaction (graph.py),
    // whatever else its program's screen is tagged with
    const routeKind = (r, sc) => (r.m === 'TRAN' ? 'cics'
      : (r.m || '').toUpperCase().includes('IMS') || (sc?.tags || []).includes('IMS') ? 'ims' : 'cics');
    const imsRouteFiles = new Set(routes.filter((r) => routeKind(r, screenByFile.get(r.f)) === 'ims').map((r) => r.f).filter(Boolean));

    const buildTxItem = (r, sc) => {
      const prog = (r.f || '').split('/').pop().replace(/\.[^.]+$/, '');
      const kind = routeKind(r, sc);
      const flowId = sc?.journey || ('tran.' + r.p);
      const flow = flowById.get(flowId);

      // Count unique programs behind this transaction
      const progRefs = new Set();
      if (r.f) progRefs.add(r.f);
      if (sc?.behind) {
        for (const b of sc.behind) {
          if (b.id?.startsWith('f:') && (b.kind === 'screen' || b.kind === 'server')) progRefs.add(b.id.slice(2));
        }
      }
      if (flow?.steps) {
        for (const s of flow.steps) {
          if (s.ref?.startsWith('f:')) progRefs.add(s.ref.slice(2));
        }
      }

      // Derive tags (CICS, IMS, BMS, DB2, MQ, DATA)
      const tagSet = new Set(Array.isArray(sc?.tags) && sc.tags.length ? sc.tags : [kind.toUpperCase()]);
      const checkNode = (id) => {
        if (!id) return;
        if (id.includes('ext.db2.')) tagSet.add('DB2');
        else if (id.includes('ext.ims.')) tagSet.add('IMS');
        else if (id.includes('ext.mq.')) tagSet.add('MQ');
        else if (id.includes('ext.datasets.')) tagSet.add('DATA');
      };
      for (const b of sc?.behind || []) checkNode(b.id);
      for (const p of progRefs) for (const l of linksFrom('f:' + p)) checkNode(l.b);

      return {
        code: r.p || sc?.url || '—',
        desc: sc?.name || r.d || prog,
        prog,
        tags: [...tagSet],
        programs: progRefs.size,
        file: r.f || sc?.file || '',
        kind,
        flowId: flow ? flowId : '',
      };
    };

    const items = routes.map((r) => buildTxItem(r, screenByFile.get(r.f)));
    // Include IMS screens not already listed as an IMS entry (matches Metrics
    // Card 10); a CICS route for the same program does not stand in for it
    for (const s of screens) {
      if ((s.tags || []).includes('IMS') && s.file && !imsRouteFiles.has(s.file)) {
        items.push(buildTxItem({ p: s.url || s.name || 'IMS', f: s.file, m: 'IMS', d: s.description || s.name }, s));
      }
    }

    let activeKind = 'all', query = '', page = 1, sortKey = null, sortDir = 'asc';
    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Transactions</h1>
            <p>CICS and IMS online entry points</p>
          </div>
          ${searchBoxHtml('zl-tx-search', 'Search transaction, program, or tag...')}
        </header>
        <div class="zl-filter-bar" id="zl-tx-pills">
          <button type="button" class="zl-filter-pill active" aria-pressed="true" data-kind="all">All (${items.length})</button>
          <button type="button" class="zl-filter-pill" aria-pressed="false" data-kind="cics">CICS Transactions (${items.filter((x) => x.kind === 'cics').length})</button>
          <button type="button" class="zl-filter-pill" aria-pressed="false" data-kind="ims">IMS Entry (${items.filter((x) => x.kind === 'ims').length})</button>
        </div>
        <div class="zl-table-scroll zl-tx-table">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="code" aria-sort="none"><span>Entry Name</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-4" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-tx-hdr-hide">Tags</div>
            <button type="button" class="zl-sort-btn zl-col-2 right" data-sort="programs" aria-sort="none"><span>Programs</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right zl-tx-hdr-hide">Action</div>
          </div>
          <div class="zl-table-body" id="zl-tx-body"></div>
        </div>
        <div class="zl-empty" id="zl-tx-empty" hidden>No transactions match your current filter.</div>
        <div class="zl-pager">
          <span id="zl-tx-count"></span>
          <div class="zl-pager-btns" id="zl-tx-pager-btns">
            <button type="button" id="zl-tx-prev">← Prev</button>
            <span id="zl-tx-page"></span>
            <button type="button" id="zl-tx-next">Next →</button>
          </div>
        </div>
      </div>
    `;
    const body = document.getElementById('zl-tx-body');
    const empty = document.getElementById('zl-tx-empty');
    const countEl = document.getElementById('zl-tx-count');
    const pageEl = document.getElementById('zl-tx-page');
    const pagerBtns = document.getElementById('zl-tx-pager-btns');
    const prevBtn = document.getElementById('zl-tx-prev');
    const nextBtn = document.getElementById('zl-tx-next');
    function draw() {
      const q = query.trim().toLowerCase();
      let list = items.filter((r) => (activeKind === 'all' || r.kind === activeKind)
        && (!q || r.code.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.prog.toLowerCase().includes(q) || r.tags.some((t) => t.toLowerCase().includes(q))));
      if (sortKey) {
        list = list.slice().sort((a, b) => {
          const cmp = sortKey === 'programs' ? a.programs - b.programs : String(a[sortKey]).localeCompare(String(b[sortKey]));
          return sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, sortKey, sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (page > pages) page = pages;
      const start = (page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      empty.hidden = total > 0;
      body.innerHTML = slice.map((r, i) => {
        const mapTip = r.flowId ? 'Trace flow in map' : 'Open in map';
        const fInfo = files.find((x) => x.p === r.file);
        const inspectBtn = fInfo
          ? `<button type="button" class="zl-icon-btn" data-tx-inspect="${i}" title="${hk('Inspect ' + (r.prog || r.file))}" aria-label="${hk('Inspect ' + (r.prog || r.file))}">${ICONS.search}</button>`
          : `<button type="button" class="zl-icon-btn" disabled title="Program details unavailable" aria-label="Program details unavailable">${ICONS.search}</button>`;
        return `
        <div class="zl-row" tabindex="0" role="button" data-flow="${hk(r.flowId)}" data-file="${hk(r.file)}" title="${hk(r.code)} (${hk(r.prog || r.file)}) — Click to ${r.flowId ? 'trace flow' : 'open in map'}">
          <div class="zl-col-2 zl-tx-code"><span class="zl-badge zl-badge-trunc" title="${hk(r.code)}">${h(r.code)}</span></div>
          <div class="zl-col-4 zl-tx-desc">
            <div class="zl-cell-title zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
            ${r.prog && r.prog !== r.desc ? `<div class="zl-cell-sub zl-trunc" title="${hk(r.file)}">${h(r.prog)}</div>` : ''}
          </div>
          <div class="zl-col-2 zl-tx-tags" style="display:flex;gap:4px;flex-wrap:wrap;">
            ${r.tags.map((t) => `<span class="zl-badge ${t === 'DB2' || t === 'BMS' ? 'blue' : t === 'IMS' ? 'green' : t === 'MQ' ? 'peach' : 'muted'}">${h(t)}</span>`).join('') || '<span class="zl-cell-muted">—</span>'}
          </div>
          <div class="zl-col-2 zl-right zl-mono zl-cell-muted zl-tx-progs">${r.programs} ${r.programs === 1 ? 'program' : 'programs'}</div>
          <div class="zl-col-2 zl-right zl-tx-acts">
            <div class="zl-icon-actions">
              <button type="button" class="zl-icon-btn" data-tx-map="${i}" title="${hk(mapTip)}" aria-label="${hk(mapTip)}">${ICONS.map}</button>
              ${inspectBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => {
        if (el.dataset.flow) playInMap(el.dataset.flow);
        else openInMap('f:' + el.dataset.file);
      });
      body.querySelectorAll('[data-tx-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txMap];
          if (!r) return;
          if (r.flowId) playInMap(r.flowId);
          else openInMap('f:' + r.file);
        });
      });
      body.querySelectorAll('[data-tx-inspect]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.txInspect];
          const f = r && files.find((x) => x.p === r.file);
          if (!f) return;
          renderProgramDetail(
            {
              path: f.p,
              name: f.name || f.p.split('/').pop(),
              lang: (f.l || f.kind || '').toUpperCase(),
              desc: f.d || '',
              loc: f.loc || 0,
            },
            renderTransaction,
            'Back to Transactions'
          );
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} transactions` : '0 transactions';
      pageEl.textContent = `Page ${page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = page <= 1;
      nextBtn.disabled = page >= pages;
    }
    bindSearchBox('zl-tx-search', (val) => { query = val; page = 1; draw(); });
    main.querySelectorAll('#zl-tx-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        activeKind = b.dataset.kind;
        page = 1;
        main.querySelectorAll('#zl-tx-pills .zl-filter-pill').forEach((x) => {
          const on = x === b;
          x.classList.toggle('active', on);
          x.setAttribute('aria-pressed', String(on));
        });
        draw();
      });
    });
    main.querySelectorAll('.zl-sort-btn').forEach((b) => {
      b.addEventListener('click', () => {
        const k = b.dataset.sort;
        sortDir = sortKey === k && sortDir === 'asc' ? 'desc' : 'asc';
        sortKey = k;
        page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (page > 1) { page--; draw(); } });
    nextBtn.addEventListener('click', () => { page++; draw(); });
    draw();

  }

  // ---------- View: Screens ----------
  function renderScreens() {
    // An MQ message program has a transaction but no screen (no BMS or MFS map)
    const shown = screens.filter((s) => {
      const t = s.tags || [];
      return !t.includes('MQ') || t.includes('BMS') || t.includes('MFS');
    });
    const cleanScreenDesc = (raw) => String(raw || '').replace(/^(?:CICS|IMS)\s+transaction\s+\S+\s+starts\s+program\s+\S+[:.\s—-]+/i, '').trim();
    const items = shown.map((s) => {
      const prog = (s.file || '').split('/').pop().replace(/\.[^.]+$/, '');
      const tags = Array.isArray(s.tags) && s.tags.length ? s.tags : (s.fw ? [s.fw] : []);
      const bmsCount = (s.behind || []).filter((b) => b.kind === 'part').length;
      const hasBehind = (s.behind || []).some((b) => SC.exists(b.id));
      const fallbackDesc = `${bmsCount ? bmsCount + ' BMS map' + (bmsCount > 1 ? 's' : '') : 'Screen program'}`;
      const rawDesc = s.description || fallbackDesc;
      const shortDesc = cleanScreenDesc(s.description) || rawDesc;
      return {
        id: s.id || s.file,
        name: s.name || s.url || prog,
        entry: s.url || '—',
        prog,
        file: s.file || '',
        desc: shortDesc,
        fullDesc: rawDesc,
        tags,
        journey: s.journey && flowById.has(s.journey) ? s.journey : '',
        hasBehind,
        raw: s,
      };
    });

    const tagCounts = new Map([['ALL', items.length]]);
    for (const it of items) {
      for (const t of it.tags) tagCounts.set(t, (tagCounts.get(t) || 0) + 1);
    }
    const tags = ['ALL', ...[...tagCounts.keys()].filter((k) => k !== 'ALL')];
    let activeTag = 'ALL', query = '', page = 1, sortKey = null, sortDir = 'asc';

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Screens</h1>
            <p>BMS maps and online screens across ${h(projectName)}</p>
          </div>
          ${searchBoxHtml('zl-scr-search', 'Search screen, mapset, or program...')}
        </header>
        <div class="zl-filter-bar" id="zl-scr-pills">
          ${tags.map((t) => `<button type="button" class="zl-filter-pill ${t === 'ALL' ? 'active' : ''}" aria-pressed="${t === 'ALL' ? 'true' : 'false'}" data-tag="${hk(t)}">${h(t === 'ALL' ? 'All' : t)} (${tagCounts.get(t)})</button>`).join('')}
        </div>
        <div class="zl-table-scroll">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-3" data-sort="name" aria-sort="none"><span>Screen</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="entry" aria-sort="none"><span>Entry / Mapset</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="prog" aria-sort="none"><span>Program</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-3" data-sort="desc" aria-sort="none"><span>Details</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-scr-body"></div>
        </div>
        <div class="zl-empty" id="zl-scr-empty" hidden>${items.length ? 'No screens match your current filter.' : 'No BMS maps or online screens were found in this scan.'}</div>
        <div class="zl-pager">
          <span id="zl-scr-count"></span>
          <div class="zl-pager-btns" id="zl-scr-pager-btns">
            <button type="button" id="zl-scr-prev">← Prev</button>
            <span id="zl-scr-page"></span>
            <button type="button" id="zl-scr-next">Next →</button>
          </div>
        </div>
      </div>
    `;

    const body = document.getElementById('zl-scr-body');
    const empty = document.getElementById('zl-scr-empty');
    const countEl = document.getElementById('zl-scr-count');
    const pageEl = document.getElementById('zl-scr-page');
    const pagerBtns = document.getElementById('zl-scr-pager-btns');
    const prevBtn = document.getElementById('zl-scr-prev');
    const nextBtn = document.getElementById('zl-scr-next');

    function draw() {
      const q = query.trim().toLowerCase();
      let list = items.filter((r) => (activeTag === 'ALL' || r.tags.includes(activeTag))
        && (!q || r.name.toLowerCase().includes(q) || r.entry.toLowerCase().includes(q) || r.prog.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.fullDesc.toLowerCase().includes(q)));
      if (sortKey) {
        list = list.slice().sort((a, b) => {
          const cmp = String(a[sortKey]).localeCompare(String(b[sortKey]));
          return sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, sortKey, sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (page > pages) page = pages;
      const start = (page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);

      empty.hidden = total > 0;
      body.innerHTML = slice.map((r, i) => {
        const mapTip = r.journey ? 'Follow journey in map' : r.hasBehind ? 'Inspect flow in map' : 'Open in map';
        const hasScreen = (r.raw?.bms_maps || []).length > 0;
        const scrBtn = hasScreen
          ? `<button type="button" class="zl-icon-btn" data-scr-view="${i}" title="Preview 3270 screen" aria-label="Preview 3270 screen">${ICONS.screens}</button>`
          : '';
        const vsUrl = editorHref(r.file);
        const vsBtn = vsUrl
          ? `<a class="zl-icon-btn" href="${hk(vsUrl)}" data-scr-vs="${i}" title="${hk('Open ' + r.file + ' in VS Code')}" aria-label="${hk('Open ' + r.file + ' in VS Code')}">${ICONS.code}</a>`
          : `<button type="button" class="zl-icon-btn" disabled title="Source path unavailable" aria-label="Source path unavailable">${ICONS.code}</button>`;
        return `
        <div class="zl-row" tabindex="0" role="button" data-sidx="${i}" title="${hk(r.name)} (${hk(r.prog || r.file)}) — Click to ${hasScreen ? 'preview screen' : r.journey ? 'follow journey' : r.hasBehind ? 'inspect flow' : 'open in map'}">
          <div class="zl-col-3">
            <div class="zl-cell-title zl-trunc" title="${hk(r.name)}">${h(r.name)}</div>
            ${r.tags.length ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px;">${r.tags.map((t) => `<span class="zl-badge ${t === 'BMS' ? 'blue' : t === 'IMS' ? 'green' : t === 'MQ' ? 'peach' : 'muted'}">${h(t)}</span>`).join('')}</div>` : ''}
          </div>
          <div class="zl-col-2"><span class="zl-badge zl-badge-trunc ${r.tags.includes('BMS') ? 'blue' : ''}" title="${hk(r.entry)}">${h(r.entry)}</span></div>
          <div class="zl-col-2 zl-mono zl-cell-muted zl-trunc" title="${hk(r.file)}">${h(r.prog)}</div>
          <div class="zl-col-3 zl-cell-muted zl-trunc" title="${hk(r.fullDesc)}">${h(r.desc)}</div>
          <div class="zl-col-2 zl-right">
            <div class="zl-icon-actions">
              <button type="button" class="zl-icon-btn" data-scr-map="${i}" title="${hk(mapTip)}" aria-label="${hk(mapTip)}">${ICONS.map}</button>
              ${scrBtn}
              ${vsBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => {
        const it = slice[+el.dataset.sidx];
        if (!it) return;
        if (it.raw?.bms_maps?.length) renderScreenDetail(it);
        else if (it.journey) playInMap(it.journey);
        else if (it.hasBehind) showScreenBehind(it.raw);
        else openInMap('f:' + it.file);
      });
      body.querySelectorAll('[data-scr-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const it = slice[+btn.dataset.scrMap];
          if (!it) return;
          if (it.journey) playInMap(it.journey);
          else if (it.hasBehind) showScreenBehind(it.raw);
          else openInMap('f:' + it.file);
        });
      });
      body.querySelectorAll('[data-scr-view]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const it = slice[+btn.dataset.scrView];
          if (!it) return;
          renderScreenDetail(it);
        });
      });
      body.querySelectorAll('[data-scr-vs]').forEach((lnk) => {
        lnk.addEventListener('click', (ev) => {
          ev.stopPropagation();
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} screens` : '0 screens';
      pageEl.textContent = `Page ${page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = page <= 1;
      nextBtn.disabled = page >= pages;
    }

    bindSearchBox('zl-scr-search', (val) => { query = val; page = 1; draw(); });
    main.querySelectorAll('#zl-scr-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        activeTag = b.dataset.tag;
        page = 1;
        main.querySelectorAll('#zl-scr-pills .zl-filter-pill').forEach((x) => {
          const on = x === b;
          x.classList.toggle('active', on);
          x.setAttribute('aria-pressed', String(on));
        });
        draw();
      });
    });
    main.querySelectorAll('.zl-sort-btn').forEach((b) => {
      b.addEventListener('click', () => {
        const k = b.dataset.sort;
        sortDir = sortKey === k && sortDir === 'asc' ? 'desc' : 'asc';
        sortKey = k;
        page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (page > 1) { page--; draw(); } });
    nextBtn.addEventListener('click', () => { page++; draw(); });
    draw();

    function renderScreenDetail(it) {
      const s = it.raw;
      const maps = s.bms_maps || [];
      let mapIdx = 0;

      const BMS_COLORS = {
        BLUE: '#60a5fa',
        RED: '#f87171',
        PINK: '#f472b6',
        GREEN: '#4ade80',
        TURQUOISE: '#2dd4bf',
        YELLOW: '#facc15',
        NEUTRAL: '#e2e8f0',
      };

      // An IMS MFS input field shows its DFLD name, as an output field does,
      // so the preview tells which field is which (issue 185); a BMS input
      // field stays blank, as the terminal shows it.
      function fieldName(f) {
        const name = f.n || 'OUT';
        const len = Math.max(1, f.l || name.length);
        return name.length <= len ? name : name.slice(0, len);
      }

      function fieldText(f) {
        if (f.i !== undefined && f.i !== null) return String(f.i);
        // a named input field shows its name, BMS and MFS alike (issue 185)
        if (f.k === 'input' && f.n) return fieldName(f);
        if (f.k === 'input') {
          const isDrk = (f.a || []).includes('DRK');
          const len = Math.max(1, f.l || 1);
          return isDrk ? '*'.repeat(Math.min(len, 8)) : '';
        }
        if (f.k === 'output') return fieldName(f);
        return '';
      }

      function paint() {
        const m = maps[mapIdx] || maps[0];
        const ol = (m && m.ol) || 1;
        const oc = (m && m.oc) || 1;
        // The terminal, not the map: a map placed with LINE=/COLUMN= draws its
        // fields at row + LINE - 1, so the grid must reach them (24x80 at least).
        const rows = Math.max(24, ol - 1 + (m ? (m.rows || 24) : 24));
        const cols = Math.max(80, oc - 1 + (m ? (m.cols || 80) : 80));

        // OCCURS=n repeats a field n times, each one attribute byte after the
        // last; a field past the right edge wraps onto the next row, as on a 3270.
        // A field never covers more than the screen: LENGTH, OCCURS and the
        // pieces drawn are all bounded by its cells, so a bad map cannot hang
        // the page.
        function pieces(f, txt, len, r0, c0) {
          const out = [];
          // the screen's cells, and never more than a fixed budget (a map
          // with SIZE=(1000000,80) is no reason to draw millions of spans)
          const cells = Math.min(rows * cols, 24 * 80 * 4);
          const size = Math.min(Math.max(1, Math.floor(Number(len) || 1)), cells);
          const occ = Math.min(Math.max(1, Math.floor(Number(f.occ) || 1)), cells);
          let pos = (r0 - 1) * cols + (c0 - 1);
          let drawn = 0;
          for (let o = 0; o < occ && drawn < cells; o++) {
            let left = size;
            let p = pos;
            let shown = txt;
            while (left > 0 && drawn < cells) {
              const r = Math.floor(p / cols) % rows;
              const c = p % cols;
              const n = Math.min(left, cols - c);
              out.push({ r: r + 1, c: c + 1, n, txt: shown.slice(0, n) });
              shown = shown.slice(n);
              left -= n;
              p += n;
              drawn += n;
            }
            pos += size + 1;
          }
          return out;
        }

        const cellsHtml = m ? (m.fields || []).flatMap((f, idx) => {
          const attrs = f.a || [];
          const isBrt = attrs.includes('BRT');
          const isDrk = attrs.includes('DRK');
          const isIc = attrs.includes('IC');
          const txt = fieldText(f);
          const len = Math.max(1, f.l || txt.length || 1);
          const r = Math.max(1, (f.r || 1) + ol - 1);
          const c = Math.max(1, (f.c || 1) + oc - 1);
          const clr = BMS_COLORS[(f.clr || '').toUpperCase()] || '';
          const kindCls = 'k-' + String(f.k || 'other').replace(/[^a-zA-Z0-9_-]/g, '');
          const cls = [
            'zl-bms-cell',
            kindCls,
            f.n ? 'is-named' : '',
            isBrt ? 'is-brt' : '',
            isDrk ? 'is-drk' : '',
            isIc ? 'has-ic' : '',
          ].filter(Boolean).join(' ');
          const tip = `${f.n ? f.n + ' · ' : ''}${f.k} · (${r},${c}) len=${len}${f.occ > 1 ? ' · OCCURS=' + f.occ : ''}${attrs.length ? ' · ' + attrs.join(',') : ''}${f.clr ? ' · ' + f.clr : ''}`;
          const namedAttrs = f.n ? ` tabindex="0" aria-label="${hk(tip)}"` : '';
          return pieces(f, txt, len, r, c).map((pc) => {
            const style = [
              `left:${pc.c - 1}ch`,
              `top:${((pc.r - 1) * 1.38).toFixed(2)}em`,
              `width:${pc.n}ch`,
              clr && f.k !== 'input' ? `color:${clr}` : '',
            ].filter(Boolean).join(';');
            return `<span class="${hk(cls)}" data-fidx="${idx}" style="${hk(style)}" title="${hk(tip)}"${namedAttrs}>${h(pc.txt)}</span>`;
          });
        }).join('') : '';

        const behind = (s.behind || []).filter((b) => b.kind !== 'screen');
        const nextList = s.next || [];

        main.innerHTML = `
          <div class="zl-page">
            <div class="zl-detail-actions">
              <button type="button" class="zl-back-btn" id="zl-scr-back">← Back to Screens</button>
              <div class="zl-detail-actions-right">
                ${it.journey ? `<button type="button" class="zl-back-btn" id="zl-scr-journey">Follow journey →</button>` : ''}
                ${it.hasBehind ? `<button type="button" class="zl-back-btn" id="zl-scr-behind">Inspect flow →</button>` : ''}
                <button type="button" class="zl-back-btn" id="zl-scr-map">Open in map →</button>
              </div>
            </div>
            <header class="zl-page-hdr">
              <div>
                <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                  <h1>${h(it.name)}</h1>
                  <span class="zl-badge blue">${h(it.entry)}</span>
                  <span class="zl-badge muted">${h(it.prog)}</span>
                </div>
                <p>${h(String(it.desc || '').replace(/\.\s*$/, ''))}${m ? ` · ${m.kind === 'mfs' ? 'MFS' : 'BMS'} source: <span class="zl-mono">${h(m.file)}</span>` : ''}</p>
              </div>
            </header>

            ${maps.length > 1 ? `
              <div class="zl-filter-bar" id="zl-bms-map-pills" style="padding-bottom:6px;">
                ${maps.map((mp, i) => `<button type="button" class="zl-filter-pill ${i === mapIdx ? 'active' : ''}" aria-pressed="${i === mapIdx ? 'true' : 'false'}" data-midx="${i}">${h(mp.mapset)}.${h(mp.map)} (${h(mp.rows)}×${h(mp.cols)})</button>`).join('')}
              </div>
            ` : ''}

            ${m ? `
              <section class="zl-detail-sec" style="margin-top:18px;">
                <h2>3270 ${m.kind === 'mfs' ? 'IMS MFS' : 'BMS'} Screen Preview — ${h(m.mapset)}.${h(m.map)} (${rows}×${cols})</h2>
                <div class="zl-bms-bezel">
                  <div class="zl-bms-topbar">
                    <span>3270 TERMINAL · ${h(m.mapset)} / ${h(m.map)}</span>
                    <span class="zl-bms-topbar-right">
                      <span>${(m.fields || []).length} fields (${(m.fields || []).filter((f) => f.k === 'input').length} input, ${(m.fields || []).filter((f) => f.k === 'output').length} output)</span>
                      <button type="button" class="zl-bms-fit-btn" id="zl-bms-fit-btn" aria-pressed="false" title="Scale 80-column screen to fit container width">Fit width</button>
                    </span>
                  </div>
                  <div class="zl-bms-viewport" id="zl-bms-viewport">
                    <div class="zl-bms-grid" id="zl-bms-grid" style="width:${cols}ch;height:${(rows * 1.38).toFixed(2)}em;">${cellsHtml}</div>
                  </div>
                  <div class="zl-bms-statusbar">
                    <span id="zl-bms-hover" aria-live="polite">Hover or focus a named field to inspect its COBOL name, position, and attributes. <span class="zl-bms-scroll-hint">Swipe horizontally or tap Fit width.</span></span>
                    <div class="zl-bms-legend">
                      <span class="zl-bms-swatch"><i style="background:rgba(96,165,250,0.45);border-bottom:1px solid #60a5fa"></i>Input</span>
                      <span class="zl-bms-swatch"><i style="background:rgba(203,213,225,0.25);border-bottom:1px dashed #94a3b8"></i>Output</span>
                      <span class="zl-bms-swatch"><i style="background:#4ade80"></i>Constant</span>
                    </div>
                  </div>
                </div>
                <p style="font-size:12px;color:var(--frappe-subtext0);margin-top:8px;">${m.kind === 'mfs' ? 'Static layout rendered from IMS MFS source (<code>FMT</code>/<code>DPAGE</code>/<code>DFLD</code>).' : 'Static layout rendered from BMS source (<code>DFHMSD</code>/<code>DFHMDI</code>/<code>DFHMDF</code>).'} Dynamic COBOL values and runtime attribute overrides require running the program.</p>
              </section>
            ` : ''}

            ${behind.length ? `
              <section class="zl-detail-sec">
                <h2>Behind this screen (${behind.length})</h2>
                <div class="zl-table-scroll zl-table-compact">
                  <div class="zl-table-body">
                    ${behind.map((b) => {
                      const cleanId = String(b.id || '')
                        .replace(/^[fn]:/, '')
                        .replace(/^ext\.(?:datasets|db2|ims|cics|mq)\./, '')
                        .replace(/^ext\./, '');
                      const canOpen = !!(b.id && SC.exists(b.id));
                      return `
                      <div class="zl-row ${canOpen ? 'zl-scr-behind-row' : 'zl-row-static'}" ${canOpen ? `tabindex="0" role="button" data-ref="${hk(b.id)}" title="Click to open ${hk(cleanId)} in the map"` : ''}>
                        <div class="zl-col-4 zl-mono zl-cell-title zl-trunc" title="${hk(cleanId)}">${h(cleanId)}</div>
                        <div class="zl-col-2"><span class="zl-badge muted">${h(b.kind)}</span></div>
                        <div class="zl-col-6 zl-cell-muted">${h(b.note || '')}</div>
                        ${canOpen ? '<span class="zl-row-arrow">→</span>' : ''}
                      </div>`;
                    }).join('')}
                  </div>
                </div>
              </section>
            ` : ''}

            ${nextList.length ? `
              <section class="zl-detail-sec">
                <h2>Next screens (${nextList.length})</h2>
                <div class="zl-table-scroll zl-table-compact">
                  <div class="zl-table-body">
                    ${nextList.map((nx, idx) => {
                      const matchItem = items.find((x) => x.file && nx.file && x.file === nx.file && (x.raw?.bms_maps || []).length);
                      const canOpen = !!(matchItem || (nx.file && SC.exists('f:' + nx.file)));
                      return `
                      <div class="zl-row ${canOpen ? 'zl-scr-next-row' : 'zl-row-static'}" ${canOpen ? `tabindex="0" role="button" data-nidx="${idx}" title="Click to open ${hk(nx.name)}"` : ''}>
                        <div class="zl-col-4 zl-cell-title">${h(nx.name)}</div>
                        <div class="zl-col-2"><span class="zl-badge blue">${h(nx.how)}</span></div>
                        <div class="zl-col-6 zl-mono zl-cell-muted zl-trunc" title="${hk(nx.file || '')}">${h(nx.file || '')}</div>
                        ${canOpen ? '<span class="zl-row-arrow">→</span>' : ''}
                      </div>`;
                    }).join('')}
                  </div>
                </div>
              </section>
            ` : ''}
          </div>
        `;

        document.getElementById('zl-scr-back')?.addEventListener('click', () => renderScreens());
        document.getElementById('zl-scr-journey')?.addEventListener('click', () => playInMap(it.journey));
        document.getElementById('zl-scr-behind')?.addEventListener('click', () => showScreenBehind(s));
        document.getElementById('zl-scr-map')?.addEventListener('click', () => openInMap('f:' + it.file));
        const fitBtn = document.getElementById('zl-bms-fit-btn');
        const bmsVp = document.getElementById('zl-bms-viewport');
        const bmsGrid = document.getElementById('zl-bms-grid');
        if (fitBtn && bmsVp && bmsGrid) {
          let fitted = false;
          let bmsRo = null;
          const stopBmsRo = () => { if (bmsRo) { bmsRo.disconnect(); bmsRo = null; } };
          const applyBmsFit = () => {
            if (!bmsVp.isConnected) { stopBmsRo(); return; }
            bmsGrid.style.transform = '';
            bmsGrid.style.transformOrigin = '';
            bmsGrid.style.marginBottom = '';
            bmsVp.style.overflowX = '';
            if (!fitted) {
              stopBmsRo();
              fitBtn.setAttribute('aria-pressed', 'false');
              fitBtn.textContent = 'Fit width';
              return;
            }
            const pad = parseFloat(getComputedStyle(bmsVp).paddingLeft) + parseFloat(getComputedStyle(bmsVp).paddingRight);
            const avail = Math.max(160, bmsVp.clientWidth - pad - 4);
            const natW = bmsGrid.offsetWidth || 1;
            const natH = bmsGrid.offsetHeight || 0;
            const scale = Math.min(1, avail / natW);
            if (scale < 0.995) {
              bmsGrid.style.transformOrigin = 'top left';
              bmsGrid.style.transform = `scale(${scale.toFixed(4)})`;
              bmsGrid.style.marginBottom = `${-Math.round(natH * (1 - scale))}px`;
              bmsVp.style.overflowX = 'hidden';
            }
            fitBtn.setAttribute('aria-pressed', 'true');
            fitBtn.textContent = '100%';
            if (!bmsRo && typeof ResizeObserver !== 'undefined') {
              bmsRo = new ResizeObserver(() => {
                if (!bmsVp.isConnected) stopBmsRo();
                else if (fitted) applyBmsFit();
              });
              bmsRo.observe(bmsVp);
            }
          };
          fitBtn.addEventListener('click', () => { fitted = !fitted; applyBmsFit(); });
        }
        bindRowActivation(main, '.zl-scr-behind-row', (el) => openInMap(el.dataset.ref));
        bindRowActivation(main, '.zl-scr-next-row', (el) => {
          const nx = nextList[+el.dataset.nidx];
          if (!nx) return;
          const matchItem = items.find((x) => x.file && nx.file && x.file === nx.file && (x.raw?.bms_maps || []).length);
          if (matchItem) renderScreenDetail(matchItem);
          else if (nx.file) openInMap('f:' + nx.file);
        });

        main.querySelectorAll('#zl-bms-map-pills .zl-filter-pill').forEach((b) => {
          b.addEventListener('click', () => {
            mapIdx = +b.dataset.midx;
            paint();
          });
        });

        const hoverEl = document.getElementById('zl-bms-hover');
        if (hoverEl && m) {
          const showFieldInfo = (cell) => {
            const f = (m.fields || [])[+cell.dataset.fidx];
            if (!f) return;
            const attrs = (f.a || []).length ? ` · ATTRB=(${f.a.join(',')})` : '';
            const clr = f.clr ? ` · COLOR=${f.clr}` : '';
            hoverEl.textContent = `${f.n} (${f.k}) · row ${f.r}, col ${f.c}, len ${f.l || 1}${attrs}${clr}`;
          };
          main.querySelectorAll('.zl-bms-cell.is-named').forEach((cell) => {
            cell.addEventListener('mouseenter', () => showFieldInfo(cell));
            cell.addEventListener('focus', () => showFieldInfo(cell));
          });
        }
      }

      paint();
    }
  }

  // ---------- View: Batch ----------
  function renderBatch() {
    const fileByPath = new Map(files.map((f) => [f.p, f]));
    const batchFlows = getDeduplicatedBatchFlows();
    const items = batchFlows.map((f) => {
      const steps = f.steps || [];
      const jclRef = f.about ? 'f:' + f.about : (steps[0]?.ref || '');
      const jclFile = jclRef.startsWith('f:') ? fileByPath.get(jclRef.slice(2)) : null;

      // Unique programs executed in this flow (non-JCL files in steps)
      const progRefs = new Set();
      for (const s of steps) {
        if (!s.ref || !s.ref.startsWith('f:')) continue;
        const p = s.ref.slice(2);
        const info = fileByPath.get(p);
        const isJcl = info ? (info.kind === 'job' || (info.l || '').toUpperCase() === 'JCL') : /\.(jcl|proc)$/i.test(p);
        if (!isJcl) progRefs.add(p);
      }

      // Derive subsystem/resource tags (DB2, IMS, MQ, CICS, DATA) from flow data & links
      const tagSet = new Set();
      const checkNode = (id) => {
        if (!id) return;
        if (id.includes('ext.db2.')) tagSet.add('DB2');
        else if (id.includes('ext.ims.')) tagSet.add('IMS');
        else if (id.includes('ext.mq.')) tagSet.add('MQ');
        else if (id.includes('ext.cics.')) tagSet.add('CICS');
        else if (id.includes('ext.datasets.')) tagSet.add('DATA');
      };
      for (const d of f.data || []) checkNode(d);
      const sources = new Set([jclRef, ...[...progRefs].map((p) => 'f:' + p)]);
      for (const src of sources) if (src) for (const l of linksFrom(src)) checkNode(l.b);

      const tags = [...tagSet];
      const desc = (jclFile && jclFile.d) || f.title || f.description || '';
      return {
        id: f.id,
        job: f.id.replace(/^(all\.)?(job|chain)\./, ''),
        desc,
        tags,
        steps: steps.length,
        programs: progRefs.size,
        kind: f.id.startsWith('chain.') ? 'chain' : 'job',
        file: jclFile?.p || '',
      };
    });
    let activeKind = 'all', query = '', page = 1, sortKey = null, sortDir = 'asc';

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Batch</h1>
            <p>JCL job flows and scheduled chains</p>
          </div>
          ${searchBoxHtml('zl-batch-search', 'Search job, tag, or description...')}
        </header>
        <div class="zl-filter-bar" id="zl-batch-pills">
          <button type="button" class="zl-filter-pill active" aria-pressed="true" data-kind="all">All (${items.length})</button>
          <button type="button" class="zl-filter-pill" aria-pressed="false" data-kind="job">Jobs (${items.filter((x) => x.kind === 'job').length})</button>
          <button type="button" class="zl-filter-pill" aria-pressed="false" data-kind="chain">Chains (${items.filter((x) => x.kind === 'chain').length})</button>
        </div>
        <div class="zl-table-scroll">
          <div class="zl-table-hdr">
            <button type="button" class="zl-sort-btn zl-col-2" data-sort="job" aria-sort="none"><span>Entry Name</span>${ICONS.sort}</button>
            <button type="button" class="zl-sort-btn zl-col-4" data-sort="desc" aria-sort="none"><span>Description</span>${ICONS.sort}</button>
            <div class="zl-col-2">Tags</div>
            <button type="button" class="zl-sort-btn zl-col-2 right" data-sort="programs" aria-sort="none"><span>Steps · Progs</span>${ICONS.sort}</button>
            <div class="zl-col-2 zl-right">Action</div>
          </div>
          <div class="zl-table-body" id="zl-batch-body"></div>
        </div>
        <div class="zl-empty" id="zl-batch-empty" hidden>No batch flows match your current filter.</div>
        <div class="zl-pager">
          <span id="zl-batch-count"></span>
          <div class="zl-pager-btns" id="zl-batch-pager-btns">
            <button type="button" id="zl-batch-prev">← Prev</button>
            <span id="zl-batch-page"></span>
            <button type="button" id="zl-batch-next">Next →</button>
          </div>
        </div>
      </div>
    `;
    const body = document.getElementById('zl-batch-body');
    const empty = document.getElementById('zl-batch-empty');
    const countEl = document.getElementById('zl-batch-count');
    const pageEl = document.getElementById('zl-batch-page');
    const pagerBtns = document.getElementById('zl-batch-pager-btns');
    const prevBtn = document.getElementById('zl-batch-prev');
    const nextBtn = document.getElementById('zl-batch-next');

    function draw() {
      const q = query.trim().toLowerCase();
      let list = items.filter((r) => (activeKind === 'all' || r.kind === activeKind)
        && (!q || r.job.toLowerCase().includes(q) || r.desc.toLowerCase().includes(q) || r.tags.some((t) => t.toLowerCase().includes(q))));
      if (sortKey) {
        list = list.slice().sort((a, b) => {
          const cmp = sortKey === 'programs'
            ? (a.programs - b.programs) || (a.steps - b.steps)
            : String(a[sortKey]).localeCompare(String(b[sortKey]));
          return sortDir === 'asc' ? cmp : -cmp;
        });
      }
      updateSortHeaders(main, sortKey, sortDir);
      const total = list.length;
      const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
      if (page > pages) page = pages;
      const start = (page - 1) * PAGE_SIZE;
      const slice = list.slice(start, start + PAGE_SIZE);
      empty.hidden = total > 0;
      body.innerHTML = slice.map((r, i) => {
        const fInfo = r.file ? fileByPath.get(r.file) : null;
        const inspectBtn = fInfo
          ? `<button type="button" class="zl-icon-btn" data-batch-inspect="${i}" title="${hk('Inspect ' + r.job)}" aria-label="${hk('Inspect ' + r.job)}">${ICONS.search}</button>`
          : `<button type="button" class="zl-icon-btn" disabled title="Job details unavailable" aria-label="Job details unavailable">${ICONS.search}</button>`;
        return `
        <div class="zl-row" tabindex="0" role="button" data-flow="${hk(r.id)}" title="${hk(r.job)} — ${r.steps} steps, ${r.programs} programs">
          <div class="zl-col-2"><span class="zl-badge zl-badge-trunc" title="${hk(r.job)}">${h(r.job)}</span></div>
          <div class="zl-col-4 zl-cell-title zl-trunc" title="${hk(r.desc)}">${h(r.desc)}</div>
          <div class="zl-col-2" style="display:flex;gap:4px;flex-wrap:wrap;">
            ${r.tags.map((t) => `<span class="zl-badge ${t === 'DB2' ? 'blue' : t === 'IMS' ? 'green' : t === 'MQ' ? 'peach' : 'muted'}">${h(t)}</span>`).join('') || '<span class="zl-cell-muted">—</span>'}
          </div>
          <div class="zl-col-2 zl-right zl-mono zl-cell-muted">${r.steps} ${r.steps === 1 ? 'step' : 'steps'} · ${r.programs} ${r.programs === 1 ? 'prog' : 'progs'}</div>
          <div class="zl-col-2 zl-right">
            <div class="zl-icon-actions">
              <button type="button" class="zl-icon-btn" data-batch-map="${i}" title="Trace flow in map" aria-label="Trace flow in map">${ICONS.map}</button>
              ${inspectBtn}
            </div>
          </div>
        </div>
      `;
      }).join('');
      bindRowActivation(body, '.zl-row', (el) => playInMap(el.dataset.flow));
      body.querySelectorAll('[data-batch-map]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchMap];
          if (r) playInMap(r.id);
        });
      });
      body.querySelectorAll('[data-batch-inspect]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const r = slice[+btn.dataset.batchInspect];
          const f = r && r.file ? fileByPath.get(r.file) : null;
          if (!f) return;
          renderProgramDetail(
            {
              path: f.p,
              name: f.name || f.p.split('/').pop(),
              lang: (f.l || f.kind || '').toUpperCase(),
              desc: f.d || '',
              loc: f.loc || 0,
            },
            renderBatch,
            'Back to Batch'
          );
        });
      });
      countEl.textContent = total ? `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, total)} of ${total} flows` : '0 flows';
      pageEl.textContent = `Page ${page} of ${pages}`;
      pagerBtns.hidden = pages <= 1;
      prevBtn.disabled = page <= 1;
      nextBtn.disabled = page >= pages;
    }
    bindSearchBox('zl-batch-search', (val) => { query = val; page = 1; draw(); });
    main.querySelectorAll('#zl-batch-pills .zl-filter-pill').forEach((b) => {
      b.addEventListener('click', () => {
        activeKind = b.dataset.kind;
        page = 1;
        main.querySelectorAll('#zl-batch-pills .zl-filter-pill').forEach((x) => {
          const on = x === b;
          x.classList.toggle('active', on);
          x.setAttribute('aria-pressed', String(on));
        });
        draw();
      });
    });
    main.querySelectorAll('.zl-sort-btn').forEach((b) => {
      b.addEventListener('click', () => {
        const k = b.dataset.sort;
        sortDir = sortKey === k && sortDir === 'asc' ? 'desc' : 'asc';
        sortKey = k;
        page = 1;
        draw();
      });
    });
    prevBtn.addEventListener('click', () => { if (page > 1) { page--; draw(); } });
    nextBtn.addEventListener('click', () => { page++; draw(); });
    draw();

  }

  // ---------- View: Metrics ----------
  function renderMetrics() {
    const totalFiles = files.length || 1;
    const described = files.filter((f) => f.d && !f.auto).length;
    const totalLoc = files.reduce((s, f) => s + (f.loc || 0), 0);
    const pct = (n, d) => ((n / (d || 1)) * 100).toFixed(1);

    // findings, not files: an issue lists at most 40 files, `count` is all of them;
    // a dismissed issue is left out, as in the Health view
    const healthLeftOut = !G.health;
    const findingsOf = (it) => it.count || (it.items && it.items.length) || 1;
    const healthItems = (G.health?.issues || G.health?.items || []).filter((it) => !(SC.healthDismissed && SC.healthDismissed(it)));
    const issueCount = healthItems.reduce((s, it) => s + findingsOf(it), 0);

    // Complexity & coupling hotspots (prefer G.architect.hot, fallback to LOC + links)
    const linkDeg = new Map();
    for (const l of links) {
      if (l.a) linkDeg.set(l.a, (linkDeg.get(l.a) || 0) + 1);
      if (l.b) linkDeg.set(l.b, (linkDeg.get(l.b) || 0) + 1);
    }
    const hotspots = (G.architect?.hot && G.architect.hot.length)
      ? G.architect.hot.slice(0, 5)
      : files
          .filter((f) => f.kind === 'program')
          .map((f) => ({
            ref: 'f:' + f.p,
            label: f.name || f.p,
            loc: f.loc || 0,
            links: linkDeg.get('f:' + f.p) || 0,
            cc: null,
          }))
          .sort((a, b) => (b.loc + b.links * 20) - (a.loc + a.links * 20))
          .slice(0, 5);

    // Shared online & batch data (count shared before slicing to top 5)
    const allSharedData = (G.architect?.data && G.architect.data.length)
      ? G.architect.data.map((d) => ({
          ref: d.ref,
          label: d.label,
          both: !!d.both,
          users: (d.users || []).length,
          // a member that both reads and writes counts once
          summary: `${new Set([...(d.readers?.online || []), ...(d.writers?.online || [])]).size} online · ${new Set([...(d.readers?.batch || []), ...(d.writers?.batch || [])]).size} batch`,
        }))
      : datasets.map((d) => {
          const rN = (d.readers || []).length;
          const wN = (d.writers || []).length;
          return {
            ref: 'n:' + (nodes.find((n) => n.dataset === d.name)?.id || ''),
            label: d.name,
            both: false,
            users: rN + wN,
            summary: `${rN} ${rN === 1 ? 'reader' : 'readers'} · ${wN} ${wN === 1 ? 'writer' : 'writers'}`,
          };
        });
    // the list is capped (modes.py MAX_SHARED); the count is not
    const sharedBothCount = G.architect?.counts?.shared ?? allSharedData.filter((d) => d.both).length;
    const sharedData = allSharedData.slice(0, 5);

    const linkData = links.filter((l) => l.k === 'data' || l.k === 'import').length;
    const linkCall = links.filter((l) => l.k === 'call').length;
    const linkOther = Math.max(0, links.length - linkData - linkCall);

    // Resource breakdown derived from resourceItems() so counts match the Resources view
    const allRes = resourceItems();
    const extraCicsMq = nodes.filter((n) => (n.id?.startsWith('ext.cics.') && !n.dataset) || n.id?.startsWith('ext.mq.')).length;
    const resCounts = {
      VSAM: allRes.filter((x) => x.type === 'VSAM').length,
      DB2: allRes.filter((x) => x.type === 'DB2').length,
      IMS: allRes.filter((x) => x.type === 'IMS').length,
      CICS_MQ: allRes.filter((x) => x.type === 'CICS').length + extraCicsMq,
    };
    const actualRes = resCounts.VSAM + resCounts.DB2 + resCounts.IMS + resCounts.CICS_MQ;
    const totalRes = Math.max(1, actualRes);

    // 1. Blast Radius: most-shared copybooks & datasets (do not fall back to arbitrary program for IBM copybooks)
    const blastItems = [];
    const copybookRefs = new Map();
    for (const [, c] of Object.entries(codeMap)) {
      for (const cp of c.copies || []) {
        const name = cp[0];
        const target = cp[2] || '';
        if (!copybookRefs.has(name)) {
          copybookRefs.set(name, { name, ref: target ? 'f:' + target : '', kind: target ? 'Copybook' : 'System Copybook', count: 0 });
        }
        const entry = copybookRefs.get(name);
        if (!entry.ref && target) { entry.ref = 'f:' + target; entry.kind = 'Copybook'; }
        entry.count += 1;
      }
    }
    for (const d of datasets) {
      const users = new Set([...(d.readers || []), ...(d.writers || [])]);
      const nodeId = nodes.find((n) => n.dataset === d.name)?.id || '';
      blastItems.push({ name: d.name, ref: nodeId ? 'n:' + nodeId : '', kind: 'Dataset', count: users.size });
    }
    for (const c of copybookRefs.values()) blastItems.push(c);
    blastItems.sort((a, b) => b.count - a.count);

    // 2. Orphan / Unreferenced Members (0 incoming links and not an entry point)
    const incoming = new Set(links.map((l) => l.b).filter(Boolean));
    const entryFiles = new Set([
      ...routes.map((r) => 'f:' + r.f),
      ...uniqueFlows.map((fl) => fl.steps?.[0]?.ref).filter(Boolean),
    ]);
    const orphans = files
      .filter((f) => (f.kind === 'program' || f.kind === 'copybook') && !incoming.has('f:' + f.p) && !entryFiles.has('f:' + f.p))
      .sort((a, b) => (b.loc || 0) - (a.loc || 0));

    // 3. IBM & Vendor Utilities (n:ext.system)
    const utilCounts = new Map();
    for (const l of links) {
      if (l.b === 'n:ext.system' && Array.isArray(l.names)) {
        for (const u of l.names) utilCounts.set(u, (utilCounts.get(u) || 0) + 1);
      }
    }
    const utilities = [...utilCounts.entries()].sort((a, b) => b[1] - a[1]);

    // 4. Extracted Business Rules (G.rules)
    const rulesObj = G.rules || {};
    const ruleRows = Object.entries(rulesObj)
      .map(([path, val]) => {
        const list = Array.isArray(val) ? val : (val?.rules || []);
        return { path, name: path.split('/').pop().replace(/\.[^.]+$/, ''), count: list.length };
      })
      .filter((r) => r.count > 0)
      .sort((a, b) => b.count - a.count);
    const totalRules = ruleRows.reduce((s, r) => s + r.count, 0);

    // 5. Online / IMS Transaction vs Batch Footprint (deduplicated jobs, consistent denominator)
    // the same rule as the Transaction view: a TRAN route is CICS, and an IMS
    // screen counts unless an IMS route already lists its program
    const imsRoutes = routes.filter((r) => r.m !== 'TRAN' && ((r.m || '').toUpperCase().includes('IMS')
      || screens.some((s) => s.file === r.f && (s.tags || []).includes('IMS'))));
    const imsRouteFiles = new Set(imsRoutes.map((r) => r.f).filter(Boolean));
    const imsTxCount = imsRoutes.length
      + screens.filter((s) => (s.tags || []).includes('IMS') && s.file && !imsRouteFiles.has(s.file)).length;
    const cicsTxCount = Math.max(0, routes.length - imsRoutes.length);
    const dedupBatch = getDeduplicatedBatchFlows();
    const batchJobCount = dedupBatch.filter((f) => !f.id.startsWith('chain.')).length;
    const onlineProgs = new Set(routes.map((r) => 'f:' + r.f));
    for (const s of screens) if (s.file) onlineProgs.add('f:' + s.file);
    const batchProgs = new Set();
    for (const fl of dedupBatch) {
      for (const st of fl.steps || []) if (st.ref?.startsWith('f:')) batchProgs.add(st.ref);
    }
    const totalWorkloads = Math.max(1, imsTxCount + cicsTxCount + batchJobCount);

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Metrics</h1>
            <p>Coverage, hotspots, resources &amp; unresolved dependencies across ${h(projectName)}</p>
          </div>
        </header>
        <div class="zl-metrics-grid">
          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Scan Coverage &amp; Composition</h2>
                <p>${files.length} members · ${totalLoc.toLocaleString()} LOC · ${links.length} edges</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-lavender)">${pct(described, totalFiles)}% described</span>
            </div>
            <div class="zl-prog-list">
              <div>
                <div class="zl-prog-row-top">
                  <span>Described Members</span>
                  <span class="zl-mono" style="color:var(--frappe-lavender)">${described} / ${files.length} <span style="color:var(--frappe-subtext0)">(${pct(described, totalFiles)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(described, totalFiles)}%;background:var(--frappe-lavender)"></div></div>
              </div>
              <div>
                <div class="zl-prog-row-top">
                  <span>Data &amp; Copybook Edges</span>
                  <span class="zl-mono" style="color:var(--frappe-blue)">${linkData} <span style="color:var(--frappe-subtext0)">(${pct(linkData, links.length)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(linkData, links.length)}%;background:var(--frappe-blue)"></div></div>
              </div>
              <div>
                <div class="zl-prog-row-top">
                  <span>Program Call Edges</span>
                  <span class="zl-mono" style="color:var(--frappe-green)">${linkCall} <span style="color:var(--frappe-subtext0)">(${pct(linkCall, links.length)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(linkCall, links.length)}%;background:var(--frappe-green)"></div></div>
              </div>
              ${linkOther ? `<div>
                <div class="zl-prog-row-top">
                  <span>Other Edges (routes, screens)</span>
                  <span class="zl-mono" style="color:var(--frappe-subtext0)">${linkOther} <span style="color:var(--frappe-subtext0)">(${pct(linkOther, links.length)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(linkOther, links.length)}%;background:var(--frappe-overlay1, var(--frappe-subtext0))"></div></div>
              </div>` : ''}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Health Findings</h2>
                <p>${healthLeftOut ? 'The health check was left out of this copy of the map' : `${issueCount} total findings across ${healthItems.length} categories`}</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:${healthLeftOut || healthItems.length ? 'var(--frappe-subtext0)' : 'var(--frappe-green)'}">${healthLeftOut ? 'Not included' : healthItems.length ? 'Click row to expand' : 'Clean'}</span>
            </div>
            <div class="zl-prog-list zl-health-list">
              ${healthItems.map((it, idx) => {
                const n = findingsOf(it);
                const sevColor = it.severity === 'high' ? 'var(--frappe-red)' : it.severity === 'medium' ? 'var(--frappe-peach)' : 'var(--frappe-yellow)';
                const notes = it.notes || {};
                const locsByRef = new Map();
                for (const loc of it.locations || []) {
                  const key = 'f:' + loc.file;
                  if (!locsByRef.has(key)) locsByRef.set(key, []);
                  if (loc.line != null && !locsByRef.get(key).includes(loc.line)) locsByRef.get(key).push(loc.line);
                }
                const refs = it.items || [];
                const rawTitle = it.title || it.kind || 'Finding';
                const cleanTitle = String(rawTitle).replace(/\s*\(\d+\s+findings?(?:\(s\))?\)\s*$/i, '').trim() || rawTitle;
                return `
                  <div class="zl-issue-item" style="border-bottom:1px solid var(--hair);padding-bottom:8px;">
                    <div class="zl-prog-row-top zl-issue-toggle" tabindex="0" role="button" aria-expanded="false" aria-controls="zl-issue-detail-${idx}" data-idx="${idx}" style="cursor:pointer;gap:8px;margin-bottom:0;">
                      <span class="zl-trunc" style="color:var(--frappe-text)" title="${hk(cleanTitle)}">${h(cleanTitle)}</span>
                      <span class="zl-mono" style="color:${sevColor};flex-shrink:0;">${n} <span class="zl-issue-chev">▾</span></span>
                    </div>
                    <div class="zl-issue-detail" id="zl-issue-detail-${idx}" hidden style="margin-top:8px;padding:10px;border-radius:6px;background:var(--frappe-base);font-size:12px;">
                      ${it.detail ? `<p style="margin:0 0 8px;color:var(--frappe-subtext1);line-height:1.45;">${h(it.detail)}</p>` : ''}
                      ${refs.map((ref) => {
                        const file = ref.replace(/^f:/, '');
                        const lines = locsByRef.get(ref) || [];
                        const lineSuffix = lines.length ? ':' + lines.join(', ') : '';
                        const missing = notes[ref] || '';
                        return `<div class="zl-metric-link" tabindex="0" role="button" data-ref="${hk(ref)}" title="Click to open ${hk(file)} on the map" style="display:flex;flex-direction:column;gap:2px;padding:5px 6px;border-radius:4px;cursor:pointer;font-family:var(--mono);font-size:11.5px;">
                          <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;min-width:0;">
                            <span class="zl-trunc" style="color:var(--frappe-lavender);min-width:0;">${h(file)}${h(lineSuffix)}</span>
                            <span style="color:var(--frappe-subtext0);flex-shrink:0;">→</span>
                          </div>
                          ${missing ? `<div style="color:var(--frappe-peach);white-space:normal;overflow-wrap:anywhere;line-height:1.4;">${h(missing)}</div>` : ''}
                        </div>`;
                      }).join('')}
                    </div>
                  </div>
                `;
              }).join('') || `<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">${healthLeftOut ? 'Export the map with the health check ticked to see its findings here.' : 'Nothing the health check looks for was found.'}</p>`}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Resource Breakdown</h2>
                <p>${actualRes} total data stores across ${h(projectName)}</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-blue)">${actualRes} resources</span>
            </div>
            <div class="zl-prog-list">
              ${[
                ['Datasets / VSAM', resCounts.VSAM, 'var(--frappe-lavender)'],
                ['DB2 Tables', resCounts.DB2, 'var(--frappe-blue)'],
                ['IMS Databases', resCounts.IMS, 'var(--frappe-green)'],
                ['CICS Files & MQ', resCounts.CICS_MQ, 'var(--frappe-yellow)'],
              ].map(([label, n, color]) => `
                <div>
                  <div class="zl-prog-row-top">
                    <span>${label}</span>
                    <span class="zl-mono" style="color:${color}">${n} <span style="color:var(--frappe-subtext0)">(${pct(n, totalRes)}%)</span></span>
                  </div>
                  <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(n, totalRes)}%;background:${color}"></div></div>
                </div>
              `).join('')}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Complexity &amp; Coupling Hotspots</h2>
                <p>Largest or most-connected programs</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-lavender)">Top ${hotspots.length}</span>
            </div>
            <div class="zl-prog-list">
              ${hotspots.map((hp) => `
                <div class="zl-prog-row-top zl-metric-link" tabindex="0" role="button" data-ref="${hk(hp.ref)}" title="Click to open ${hk(hp.label)} on the map" style="cursor:pointer;gap:8px;">
                  <span class="zl-mono" style="color:var(--frappe-text)">${h(hp.label)}</span>
                  <span class="zl-mono" style="color:var(--frappe-subtext0);flex-shrink:0;">
                    ${hp.loc} LOC${hp.cc ? ` · CC ${hp.cc}` : ''} · ${hp.links} links<span class="zl-hover-hint">→</span>
                  </span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No program hotspots recorded.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Shared Online &amp; Batch Data</h2>
                <p>${datasets.length} datasets · ${routes.length} txns · ${dedupBatch.length} batch flows</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-blue)">${sharedBothCount} shared</span>
            </div>
            <div class="zl-prog-list">
              ${sharedData.map((d) => `
                <div class="zl-prog-row-top zl-metric-link" ${d.ref ? `tabindex="0" role="button" data-ref="${hk(d.ref)}" title="Click to open ${hk(d.label)} on the map" style="cursor:pointer;gap:8px;"` : 'style="cursor:default;gap:8px;"'}>
                  <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(d.label)}</span>
                  <span class="zl-mono" style="color:${d.both ? 'var(--frappe-peach)' : 'var(--frappe-blue)'};flex-shrink:0;">${h(d.summary)}${d.ref ? '<span class="zl-hover-hint">→</span>' : ''}</span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No shared datasets or tables found.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Blast Radius (Shared Layouts &amp; Data)</h2>
                <p>Copybooks &amp; datasets with the most dependents</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-lavender)">Top ${Math.min(5, blastItems.length)}</span>
            </div>
            <div class="zl-prog-list">
              ${blastItems.slice(0, 5).map((b) => `
                <div class="zl-prog-row-top ${b.ref ? 'zl-metric-link' : ''}" ${b.ref ? `tabindex="0" role="button" data-ref="${hk(b.ref)}" title="Click to open ${hk(b.name)} on the map" style="cursor:pointer;gap:8px;"` : `title="${hk(b.name)} (external / IBM-supplied)" style="cursor:default;gap:8px;padding:4px 6px;"`}>
                  <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(b.name)}</span>
                  <span class="zl-mono" style="color:var(--frappe-blue);flex-shrink:0;">${h(b.kind)} · ${b.count} refs${b.ref ? '<span class="zl-hover-hint">→</span>' : ''}</span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No shared copybooks or datasets found.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Orphan / Unreferenced Members</h2>
                <p>${orphans.length} members with 0 incoming calls or copies</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:${orphans.length ? 'var(--frappe-yellow)' : 'var(--frappe-green)'}">${orphans.length ? orphans.length + ' found' : 'None'}</span>
            </div>
            <div class="zl-prog-list">
              ${orphans.slice(0, 5).map((f) => `
                <div class="zl-prog-row-top zl-metric-link" tabindex="0" role="button" data-ref="${hk('f:' + f.p)}" title="Click to open ${hk(f.name || f.p)} on the map" style="cursor:pointer;gap:8px;">
                  <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(f.name || f.p)}</span>
                  <span class="zl-mono" style="color:var(--frappe-yellow);flex-shrink:0;">${h((f.l || f.kind || '').toUpperCase())} · ${f.loc || 0} LOC<span class="zl-hover-hint">→</span></span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">Every program and copybook is referenced.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>IBM &amp; Vendor Utilities</h2>
                <p>${utilities.length} distinct system utilities invoked</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-peach)">${utilities.reduce((s, [, c]) => s + c, 0)} calls</span>
            </div>
            <div class="zl-prog-list">
              ${utilities.slice(0, 5).map(([name, count]) => `
                <div class="zl-prog-row-top zl-metric-link" tabindex="0" role="button" data-ref="n:ext.system" title="Click to open System Utilities on the map" style="cursor:pointer;gap:8px;">
                  <span class="zl-mono" style="color:var(--frappe-text)">${h(name)}</span>
                  <span class="zl-mono" style="color:var(--frappe-peach);flex-shrink:0;">${count} ${count === 1 ? 'member' : 'members'}<span class="zl-hover-hint">→</span></span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No IBM or vendor utilities detected.</p>'}
            </div>
          </section>

          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>Extracted Business Rules</h2>
                <p>${totalRules} rules extracted across ${ruleRows.length} programs</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-green)">${totalRules} rules</span>
            </div>
            <div class="zl-prog-list">
              ${ruleRows.slice(0, 5).map((r) => `
                <div class="zl-prog-row-top zl-metric-link" tabindex="0" role="button" data-ref="${hk('f:' + r.path)}" title="Click to open ${hk(r.name)} on the map" style="cursor:pointer;gap:8px;">
                  <span class="zl-mono zl-trunc" style="color:var(--frappe-text)">${h(r.name)}</span>
                  <span class="zl-mono" style="color:var(--frappe-green);flex-shrink:0;">${r.count} ${r.count === 1 ? 'rule' : 'rules'}<span class="zl-hover-hint">→</span></span>
                </div>
              `).join('') || '<p style="font-size:13px;color:var(--frappe-subtext0);margin:0;">No business rules extracted in this scan.</p>'}
            </div>
          </section>
          <section class="zl-metric-card">
            <div class="zl-metric-hdr">
              <div>
                <h2>IMS / Online vs. Batch Footprint</h2>
                <p>${cicsTxCount} CICS · ${imsTxCount} IMS txns vs. ${batchJobCount} batch jobs</p>
              </div>
              <span class="zl-mono" style="font-size:12px;color:var(--frappe-blue)">${onlineProgs.size} online progs · ${batchProgs.size} batch progs</span>
            </div>
            <div class="zl-prog-list">
              <div>
                <div class="zl-prog-row-top">
                  <span>IMS Transactions</span>
                  <span class="zl-mono" style="color:var(--frappe-green)">${imsTxCount} <span style="color:var(--frappe-subtext0)">(${pct(imsTxCount, totalWorkloads)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(imsTxCount, totalWorkloads)}%;background:var(--frappe-green)"></div></div>
              </div>
              <div>
                <div class="zl-prog-row-top">
                  <span>CICS Online Transactions</span>
                  <span class="zl-mono" style="color:var(--frappe-lavender)">${cicsTxCount} <span style="color:var(--frappe-subtext0)">(${pct(cicsTxCount, totalWorkloads)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(cicsTxCount, totalWorkloads)}%;background:var(--frappe-lavender)"></div></div>
              </div>
              <div>
                <div class="zl-prog-row-top">
                  <span>Batch JCL Jobs (${batchProgs.size} members)</span>
                  <span class="zl-mono" style="color:var(--frappe-peach)">${batchJobCount} <span style="color:var(--frappe-subtext0)">(${pct(batchJobCount, totalWorkloads)}%)</span></span>
                </div>
                <div class="zl-bar-track"><div class="zl-bar-fill" style="width:${pct(batchJobCount, totalWorkloads)}%;background:var(--frappe-peach)"></div></div>
              </div>
            </div>
          </section>
        </div>
        <div class="zl-metric-foot">
          <span>10 scan-backed metrics · ${h(projectName)}</span>
          <span class="zl-mono">Lucille Floorplan Metrics</span>
        </div>
      </div>
    `;
    const toggleIssue = (el) => {
      const box = document.getElementById('zl-issue-detail-' + el.dataset.idx);
      if (!box) return;
      box.hidden = !box.hidden;
      const expanded = !box.hidden;
      el.setAttribute('aria-expanded', String(expanded));
      const chev = el.querySelector('.zl-issue-chev');
      if (chev) chev.textContent = expanded ? '▴' : '▾';
    };
    bindRowActivation(main, '.zl-issue-toggle', toggleIssue);
    bindRowActivation(main, '.zl-metric-link[data-ref]', (el, ev) => {
      if (!el.dataset.ref) return;
      ev.stopPropagation();
      openInMap(el.dataset.ref);
    });
  }

  // ---------- View: Mock Tests (Coming Soon Teaser) ----------
  function renderMock() {
    const cobolProgs = files.filter((f) => ((f.l || f.k || '').toLowerCase() === 'cobol' || /\.(cbl|cob)$/i.test(f.p || '')) && f.kind !== 'copybook');
    const sampleProgs = cobolProgs.slice(0, 5);
    const hasCics = routes.length > 0 || screens.length > 0;
    const hasDb2 = nodes.some((n) => n.id?.startsWith('ext.db2.')) || (G.devres || []).some((r) => r.kind === 'db2_table');
    const hasIms = nodes.some((n) => n.id?.startsWith('ext.ims.')) || (G.devres || []).some((r) => r.kind === 'ims_segment');
    const hasData = datasets.length > 0;
    const boundaries = ['CALL', hasCics && 'CICS', hasDb2 && 'DB2 SQL', hasIms && 'IMS', hasData && 'VSAM / Datasets'].filter(Boolean);

    main.innerHTML = `
      <div class="zl-page">
        <header class="zl-page-hdr">
          <div>
            <h1>Mock Tests</h1>
            <p>COBOL unit tests with mocked boundaries across ${h(projectName)}</p>
          </div>
        </header>
        <div class="zl-teaser-box">
          <span class="zl-teaser-pill">Coming soon in UI · CLI ready</span>
          <h2>Automated .cut mock test suites</h2>
          <p>
            Generate, inspect, and run isolated COBOL unit tests with mocked CALL, CICS, SQL, and dataset
            boundaries directly from Floorplan.
          </p>
          <div class="zl-teaser-stats">
            <span class="zl-badge blue">${cobolProgs.length} COBOL ${cobolProgs.length === 1 ? 'program' : 'programs'} eligible</span>
            ${boundaries.map((b) => `<span class="zl-badge muted">${h(b)}</span>`).join('')}
          </div>
          ${sampleProgs.length ? `
            <div class="zl-teaser-preview">
              <div class="zl-table-scroll zl-table-compact">
                <div class="zl-table-hdr">
                  <div class="zl-col-3">Program</div>
                  <div class="zl-col-2">Suite</div>
                  <div class="zl-col-5">Description</div>
                  <div class="zl-col-2 zl-right">CLI / Map</div>
                </div>
                <div class="zl-table-body">
                  ${sampleProgs.map((f) => `
                    <div class="zl-row zl-mock-row" tabindex="0" role="button" data-path="${hk(f.p)}" title="Click to open ${hk(f.name || f.p)} in map">
                      <div class="zl-col-3 zl-mono zl-cell-title zl-trunc" title="${hk(f.p)}">${h(f.name || f.p)}</div>
                      <div class="zl-col-2"><span class="zl-badge">.cut suite</span></div>
                      <div class="zl-col-5 zl-cell-muted zl-trunc" title="${hk(f.d || 'Mocked boundaries preview')}">${h(f.d || 'Mocked boundaries preview')}</div>
                      <div class="zl-col-2 zl-right"><button type="button" class="zl-copy-btn" data-stop-row data-cmd="${hk('lu mock generate ' + shellArg(f.p))}" title="Copy CLI command">Copy CLI</button></div>
                    </div>
                  `).join('')}
                </div>
              </div>
            </div>
          ` : ''}
        </div>
      </div>
    `;
    bindRowActivation(main, '.zl-mock-row', (el) => openInMap('f:' + el.dataset.path));
    main.querySelectorAll('[data-cmd]').forEach((b) => {
      b.addEventListener('click', (ev) => {
        ev.stopPropagation();
        copyText(b.dataset.cmd, b);
      });
    });
  }

  // ---------- View Switching & URL Hash Sync ----------
  const VALID_VIEWS = new Set(['home', 'metrics', 'domains', 'programs', 'resources', 'lineage', 'crud', 'impact', 'transaction', 'screens', 'batch', 'status', 'mock', 'map']);
  let currentView = 'home';
  let mapFitTimer = null;

  function parseViewHash() {
    const m = location.hash.match(/^#view=([a-z]+)$/);
    return m && VALID_VIEWS.has(m[1]) ? m[1] : null;
  }

  function setView(view, opts = {}) {
    if (!VALID_VIEWS.has(view)) view = 'home';
    const prevView = currentView;
    currentView = view;
    clearTimeout(mapFitTimer);
    mapFitTimer = null;
    if (prevView === 'home' && view !== 'home') cancelHomeAsk();
    closeEngineMenu(false);
    // a view's full-screen layer sits over the page: the view being left
    // takes it down (a link, the sidebar, Back or Forward)
    window.ZL_DROP_FULL_SCREEN?.(view);
    const isMap = view === 'map';
    document.body.classList.toggle('zl-shell-active', !isMap);
    main.hidden = isMap;
    if (!isMap) main.scrollTop = 0;

    const homeBtn = document.getElementById('zl-home-btn');
    if (homeBtn) {
      homeBtn.classList.toggle('active', view === 'home');
      if (view === 'home') homeBtn.setAttribute('aria-current', 'page');
      else homeBtn.removeAttribute('aria-current');
    }
    sidebar.querySelectorAll('.zl-nav-item').forEach((b) => {
      const active = b.dataset.view === view;
      b.classList.toggle('active', active);
      if (active) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    const mapBtn = document.getElementById('zl-map-btn');
    if (mapBtn) {
      mapBtn.classList.toggle('active', isMap);
      if (isMap) mapBtn.setAttribute('aria-current', 'page');
      else mapBtn.removeAttribute('aria-current');
    }

    if (!opts.fromHash && !opts.skipPush) {
      const hasDeepMapHash = /[#&](v|s|c|f)=/.test(location.hash);
      if (!isMap || !hasDeepMapHash) {
        const targetHash = '#view=' + view;
        if (location.hash !== targetHash) {
          try {
            if (opts.replace) history.replaceState(null, '', targetHash);
            else history.pushState(null, '', targetHash);
          } catch { location.hash = targetHash; }
        }
      }
    }

    if (isMap) {
      if (window.matchMedia('(max-width: 960px)').matches && !userToggledMapPanel) {
        document.body.classList.add('no-panel');
        document.getElementById('btn-panel')?.setAttribute('aria-expanded', 'false');
      }
      syncMapA11y();
      if (!opts.skipFit) {
        mapFitTimer = setTimeout(() => {
          mapFitTimer = null;
          if (currentView !== 'map') return;
          syncMapA11y();
          try { SC.fit(); } catch { /* ignore */ }
        }, 220);
      }
      return;
    }
    if (view === 'home') renderHome();
    else if (view === 'domains') renderDomains();
    else if (view === 'programs') renderPrograms();
    else if (view === 'resources') renderResources();
    else if (view === 'transaction') renderTransaction();
    else if (view === 'screens') renderScreens();
    else if (view === 'batch') renderBatch();
    else if (view === 'metrics') renderMetrics();
    else if (view === 'mock') renderMock();
    else if (window.ZL_EXTRA_VIEWS?.[view]) {
      // the CRUD matrix and impact views (96-crud-impact.js)
      window.ZL_EXTRA_VIEWS[view](main, { setView, openInMap, searchBoxHtml, bindSearchBox, pageOf, pagerHtml, bindPager });
    }
  }
  window.ZL_SHOW_VIEW = (view) => setView(view);

  // Every entry the shell writes is #view=<name>; any other entry (a map
  // selection, or the map's root, which has no fragment) is the map's.
  const followHistory = () => {
    const target = parseViewHash() || 'map';
    if (target !== currentView) setView(target, { fromHash: true });
  };
  window.addEventListener('hashchange', followHistory);
  window.addEventListener('popstate', followHistory);

  // Wire sidebar events
  document.getElementById('zl-home-btn').addEventListener('click', () => setView('home'));
  document.getElementById('zl-map-btn').addEventListener('click', () => setView('map'));
  document.getElementById('zl-export-btn')?.addEventListener('click', () => {
    document.getElementById('btn-export')?.click();
  });

  // ---------- Global Shell Command Palette (Ctrl/Cmd+K) ----------
  const cmdPal = document.createElement('div');
  cmdPal.id = 'zl-cmd-palette';
  cmdPal.hidden = true;
  cmdPal.innerHTML = `
    <div class="zl-cmd-box" role="dialog" aria-modal="true" aria-label="Quick search">
      <div class="zl-cmd-in">
        ${ICONS.search}
        <input id="zl-cmd-input" type="text" role="combobox" aria-label="Quick search" aria-autocomplete="list" aria-expanded="false" aria-controls="zl-cmd-results" placeholder="Jump to domain, program, resource, transaction, screen, or batch…" autocomplete="off" spellcheck="false">
      </div>
      <div class="zl-cmd-results" id="zl-cmd-results" role="listbox" aria-label="Search results"></div>
      <div class="zl-cmd-foot">
        <span>↑↓ navigate · ↵ open · esc close</span>
        <span>Ctrl+K</span>
      </div>
    </div>
  `;
  document.body.appendChild(cmdPal);
  const cmdInput = document.getElementById('zl-cmd-input');
  const cmdResults = document.getElementById('zl-cmd-results');
  let cmdPrevFocus = null;
  var cmdIndexCache = null;
  function getCmdIndex() {
    if (!cmdIndexCache) {
      cmdIndexCache = [
        ...nodes.filter((n) => n.id?.startsWith('area.')).map((n) => ({ kind: 'Domain', label: String(n.label || n.id || ''), sub: String(n.summary || ''), run: () => openInMap('n:' + n.id) })),
        ...files.map((f) => ({ kind: String(formatLangLabel(f.l || f.kind || 'File') || 'File'), label: String(f.name || (f.p || '').split('/').pop() || ''), sub: String(f.p || ''), run: () => { setView('programs'); renderProgramDetail({ path: f.p, name: f.name || f.p.split('/').pop(), lang: (f.l || f.kind || '').toUpperCase(), desc: f.d || '', loc: f.loc || 0 }, renderPrograms); } })),
        ...resourceItems().map((it) => ({ kind: String(it.badge || it.type || 'Resource'), label: String(it.name || ''), sub: String(it.usage || ''), run: () => { setView('resources'); renderResourceDetail(it, renderResources); } })),
        ...routes.map((r) => ({ kind: 'Transaction', label: String(r.p || ''), sub: String(r.d || r.f || ''), run: () => { const fid = 'tran.' + r.p; if (flowById.has(fid)) playInMap(fid); else openInMap('f:' + r.f); } })),
        ...screens.map((s) => ({ kind: 'Screen', label: String(s.name || s.url || ''), sub: String(s.url || s.file || ''), run: () => { if (s.journey && flowById.has(s.journey)) playInMap(s.journey); else openInMap('f:' + s.file); } })),
        ...getDeduplicatedBatchFlows().map((fl) => ({ kind: 'Batch', label: String((fl.id || '').replace(/^(all\.)?(job|chain)\./, '')), sub: String(fl.title || fl.description || ''), run: () => playInMap(fl.id) })),
      ];
    }
    return cmdIndexCache;
  }
  let cmdMatches = [];
  let cmdActive = 0;
  function closeCmdPalette(restoreFocus = false) {
    if (cmdPal.hidden) return;
    cmdPal.hidden = true;
    cmdInput.setAttribute('aria-expanded', 'false');
    cmdInput.removeAttribute('aria-activedescendant');
    if (restoreFocus && cmdPrevFocus && cmdPrevFocus.isConnected) {
      try { cmdPrevFocus.focus(); } catch { /* ignore */ }
    }
    cmdPrevFocus = null;
  }
  function renderCmdList() {
    const q = cmdInput.value.trim().toLowerCase();
    // an exact name first, then names that start with the text, then the rest (stable within each)
    const cmdRank = (x) => { const l = String(x.label || '').toLowerCase(); return l === q ? 0 : l.startsWith(q) ? 1 : l.includes(q) ? 2 : 3; };
    const idx = getCmdIndex();
    const cmdFound = q ? idx.filter((x) => String(x.label || '').toLowerCase().includes(q) || String(x.sub || '').toLowerCase().includes(q) || String(x.kind || '').toLowerCase().includes(q)) : idx;
    cmdMatches = (q ? cmdFound.map((x, i) => [cmdRank(x), i, x]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((e) => e[2]) : cmdFound).slice(0, 24);
    if (cmdActive >= cmdMatches.length) cmdActive = 0;
    cmdResults.innerHTML = cmdMatches.map((m, i) => `
      <button type="button" id="zl-cmd-opt-${i}" role="option" aria-selected="${i === cmdActive ? 'true' : 'false'}" class="zl-cmd-item ${i === cmdActive ? 'active' : ''}" data-cidx="${i}">
        <span class="zl-trunc"><strong class="zl-mono">${h(m.label)}</strong> <span class="zl-cmd-sub">${h(m.sub)}</span></span>
        <span class="zl-badge muted">${h(m.kind)}</span>
      </button>
    `).join('') || '<div class="zl-empty" style="padding:24px;">No matching items.</div>';
    const activeEl = cmdResults.querySelector('.zl-cmd-item.active');
    if (activeEl) {
      cmdInput.setAttribute('aria-activedescendant', activeEl.id);
      activeEl.scrollIntoView({ block: 'nearest' });
    } else {
      cmdInput.removeAttribute('aria-activedescendant');
    }
    cmdResults.querySelectorAll('[data-cidx]').forEach((b) => b.addEventListener('click', () => {
      const item = cmdMatches[+b.dataset.cidx];
      closeCmdPalette(false);
      if (item) item.run();
    }));
  }
  function openCmdPalette() {
    cmdPrevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    cmdPal.hidden = false;
    cmdInput.setAttribute('aria-expanded', 'true');
    cmdInput.value = '';
    cmdActive = 0;
    renderCmdList();
    cmdInput.focus();
  }
  document.getElementById('zl-side-search-btn')?.addEventListener('click', () => openCmdPalette());
  cmdInput.addEventListener('input', () => { cmdActive = 0; renderCmdList(); });
  cmdInput.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return; // an IME is composing: its Enter confirms text
    if (e.key === 'ArrowDown') { e.preventDefault(); if (cmdMatches.length) { cmdActive = (cmdActive + 1) % cmdMatches.length; renderCmdList(); } }
    else if (e.key === 'ArrowUp') { e.preventDefault(); if (cmdMatches.length) { cmdActive = (cmdActive - 1 + cmdMatches.length) % cmdMatches.length; renderCmdList(); } }
    else if (e.key === 'Enter' && cmdMatches[cmdActive]) { e.preventDefault(); const it = cmdMatches[cmdActive]; closeCmdPalette(false); it.run(); }
    else if (e.key === 'Escape') { e.preventDefault(); closeCmdPalette(true); }
  });
  cmdPal.addEventListener('click', (e) => { if (e.target === cmdPal) closeCmdPalette(true); });
  cmdPal.addEventListener('keydown', (e) => { e.stopPropagation(); });
  sidebar.querySelectorAll('.zl-nav-item').forEach((b) => {
    b.addEventListener('click', () => setView(b.dataset.view));
  });
  const toggleBtn = document.getElementById('zl-sidebar-toggle');
  function applyCollapsed(next, persist) {
    document.documentElement.classList.toggle('zl-side-collapsed', next);
    toggleBtn.innerHTML = next ? ICONS.chevron_right : ICONS.chevron_left;
    toggleBtn.setAttribute('aria-expanded', String(!next));
    toggleBtn.setAttribute('title', next ? 'Expand sidebar' : 'Collapse sidebar');
    if (persist) {
      userCollapsed = next;
      try { localStorage.setItem(SIDEBAR_KEY, next ? '1' : '0'); } catch { /* ignore */ }
    }
    requestAnimationFrame(syncNavFade);
    if (currentView === 'map') {
      clearTimeout(mapFitTimer);
      mapFitTimer = setTimeout(() => {
        mapFitTimer = null;
        if (currentView !== 'map') return;
        try { SC.fit(); } catch { /* ignore */ }
      }, 220);
    }
  }
  toggleBtn.addEventListener('click', () => {
    const next = !document.documentElement.classList.contains('zl-side-collapsed');
    applyCollapsed(next, true);
  });
  narrowMq.addEventListener('change', (ev) => {
    applyCollapsed(ev.matches ? true : userCollapsed, false);
  });

  let userToggledMapPanel = false;
  document.getElementById('btn-panel')?.addEventListener('click', () => { userToggledMapPanel = true; });
  // Capture-phase keyboard guard: handle Stitch shortcuts & prevent map hotkeys from leaking when zl-shell-active
  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !engineMenu.hidden) {
      e.preventDefault();
      e.stopImmediatePropagation();
      closeEngineMenu(true);
      return;
    }
    // Ctrl/Cmd+K opens/closes the shell's palette from every view, the map included
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (cmdPal.hidden) openCmdPalette();
      else closeCmdPalette(true);
      return;
    }
    if (!cmdPal.hidden) {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopImmediatePropagation();
        closeCmdPalette(true);
        return;
      }
      if (e.key === 'Tab') {
        const focusables = [...cmdPal.querySelectorAll('input:not([disabled]), button:not([disabled]), [tabindex]:not([tabindex="-1"])')]
          .filter((el) => el.offsetParent !== null);
        if (focusables.length) {
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          if (e.shiftKey && (document.activeElement === first || !cmdPal.contains(document.activeElement))) {
            e.preventDefault();
            e.stopImmediatePropagation();
            last.focus();
            return;
          }
          if (!e.shiftKey && (document.activeElement === last || !cmdPal.contains(document.activeElement))) {
            e.preventDefault();
            e.stopImmediatePropagation();
            first.focus();
            return;
          }
        }
        return;
      }
      if (document.activeElement !== cmdInput && e.key !== 'Enter' && e.key !== ' ') {
        e.stopImmediatePropagation();
        e.stopPropagation();
      }
      return;
    }
    // Esc leaves a view's full-screen layer (the lineage diagram) before
    // anything else; the guard below would stop it reaching the view
    if (e.key === 'Escape' && window.ZL_LEAVE_FULL_SCREEN?.()) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    // Let viewer.html's #modal handle Escape (and avoid stealing focus with '/')
    if (document.getElementById('modal')?.classList.contains('open')) return;
    if (!document.body.classList.contains('zl-shell-active')) return;
    const tag = document.activeElement?.tagName || '';
    const inField = /INPUT|TEXTAREA|SELECT/.test(tag);
    const input = main.querySelector('.zl-search-input, #zl-lin-input, #zl-home-ask-input');

    if (e.key === '/' && !inField) {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (input) input.focus();
      return;
    }
    if (e.key === 'Escape' && inField && input && document.activeElement === input) {
      e.preventDefault();
      e.stopImmediatePropagation();
      input.value = '';
      input.dispatchEvent(new Event('input'));
      input.blur();
      return;
    }
    if (!inField) {
      const isMapHotkey = e.key === 'Escape'
        || e.key === 'Backspace'
        || e.key === '+'
        || e.key === '-'
        || e.key === '='
        || e.key === '0'
        || e.key === 'ArrowLeft'
        || e.key === 'ArrowRight'
        || (!e.ctrlKey && !e.metaKey && !e.altKey && /^[a-zA-Z]$/.test(e.key));
      if (isMapHotkey) {
        e.stopImmediatePropagation();
        e.stopPropagation();
      }
    }
  }, true);

  // Open deep links or #view=... hash; otherwise start on the Stitch Starting Page
  const initialHashView = parseViewHash();
  const hasMapHash = /[#&](v|s|c|f)=/.test(location.hash);
  // the first entry is replaced, not pushed: Back must not reach an entry
  // with no fragment, which reads as the map's root
  setView(initialHashView || (hasMapHash ? 'map' : 'home'), { fromHash: !!initialHashView || hasMapHash, replace: true, skipFit: hasMapHash });
})();
