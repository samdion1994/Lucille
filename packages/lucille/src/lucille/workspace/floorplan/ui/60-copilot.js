// lucille: when `lu floorplan serve --engine copilot` answers the Ask bar, name GitHub Copilot
// where floorplan's viewer (which knows Claude Code and Codex) says Claude Code: the engine tag,
// its tooltip, the sign-in and install hints, the failure line and the flow form. Answers and map
// text are left alone, even where they mention Claude. The provider can change while the page is
// open (the Stitch shell's menu updates FLOORPLAN_SERVER in place), so each pass reads it again:
// nothing is swapped while Claude Code answers.
(() => {
  const SERVER = window.FLOORPLAN_SERVER;
  if (!SERVER) return;
  const isCopilot = () => SERVER.engine === 'copilot' || (!SERVER.engine && SERVER.want === 'copilot');
  const DOCS = 'https://docs.github.com/copilot/how-tos/copilot-cli';
  const SWAPS = [
    [/Claude Code/g, 'GitHub Copilot'],
    [/\bClaude\b/g, 'Copilot'],
  ];
  const swap = (text) => SWAPS.reduce((t, [from, to]) => t.replace(from, to), text);
  const fixText = (root) => {
    if (!isCopilot()) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (/Claude|claude/.test(n.nodeValue)) {
        // the sign-in hint's <code>claude</code> is a text node of its own
        const next = swap(n.nodeValue.replace(/^(\s*)claude(\s*)$/, '$1copilot login$2'));
        if (next !== n.nodeValue) n.nodeValue = next;
      }
    }
    for (const el of [root, ...root.querySelectorAll('[title],[aria-label],a[href*="claude"]')]) {
      for (const attr of ['title', 'aria-label']) {
        const v = el.getAttribute && el.getAttribute(attr);
        if (v && /Claude/.test(v)) el.setAttribute(attr, swap(v));
      }
      if (el.tagName === 'A' && /claude\.com|anthropic/.test(el.getAttribute('href') || '')) el.setAttribute('href', DOCS);
    }
  };
  const watch = (el) => {
    if (!el) return;
    fixText(el);
    new MutationObserver(() => fixText(el)).observe(el, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['title'] });
  };
  const start = () => {
    for (const sel of ['#ask-engine', '#ask-warn']) watch(document.querySelector(sel));
    // in the answer sheet, only the failure line (`.err`), never the answer
    const sheet = document.querySelector('#ask-sheet');
    if (sheet) {
      const fixErrors = () => sheet.querySelectorAll('.err').forEach(fixText);
      fixErrors();
      new MutationObserver(fixErrors).observe(sheet, { childList: true, subtree: true });
    }
    // the flow form is built when it opens: watch the document for it
    new MutationObserver((records) => {
      for (const r of records) for (const n of r.addedNodes) if (n.nodeType === 1 && n.querySelector && (n.matches('.ff') || n.querySelector('.ff'))) fixText(n);
    }).observe(document.body, { childList: true, subtree: true });
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
