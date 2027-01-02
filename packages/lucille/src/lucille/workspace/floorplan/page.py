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

from lucille.workspace.floorplan.viewer_patches import (
    GLOSSARY as GLOSSARY,
)
from lucille.workspace.floorplan.viewer_patches import (
    UI_SKIP as UI_SKIP,
)
from lucille.workspace.floorplan.viewer_patches import (
    UI_TEXT as UI_TEXT,
)
from lucille.workspace.floorplan.viewer_patches import (
    VIEWER_TEXT as VIEWER_TEXT,
)

ASSETS = Path(__file__).parent / "assets"
BRAND = Path(__file__).parent / "brand"
#: lucille' own viewer extensions, after floorplan's (the Datasets view).
LUCILLE_UI = Path(__file__).parent / "ui"

_JSON_ESCAPES = {
    "<": "\\u003c",
    ">": "\\u003e",
    "&": "\\u0026",
    "\u2028": "\\u2028",
    "\u2029": "\\u2029",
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
_GLOSSARY = re.compile(r"(  const TERMS = \[\n).*?(\n  \];\n)", re.DOTALL)


def script_json(value: Any) -> str:
    """JSON for inside a ``<script>`` block: the same value, with no
    character the HTML parser acts on."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return re.sub("[<>&\u2028\u2029]", lambda m: _JSON_ESCAPES[m.group(0)], text)


def script_code(source: str) -> str:
    """JavaScript for inside a ``<script>`` block: ``</script`` and ``<!--``
    rewritten the way JavaScript reads them the same."""
    source = re.sub(r"</(script)", r"<\\/\1", source, flags=re.IGNORECASE)
    return source.replace("<!--", "\\x3C!--")


def style_code(source: str) -> str:
    """CSS for inside a ``<style>`` block: ``</style`` rewritten so it cannot
    close the enclosing tag."""
    return re.sub(r"</(style)", r"<\\/\1", source, flags=re.IGNORECASE)


_VIEWER_PREFLIGHT = (
    '  if (!window.FLOORPLAN) { document.body.innerHTML = \'<p style="padding:2rem">'
    "No data. Run build.mjs.</p>'; return; }\n"
    "  if (typeof ELK === 'undefined') { document.body.innerHTML = "
    '\'<p style="padding:2rem">Could not load the ELK layout engine. '
    "Rebuild the map with build.mjs.</p>'; return; }\n"
)


def _inline_viewer_parts(template: str) -> str:
    """Expand modular viewer CSS/JS placeholders when present in viewer.html."""
    if "/*__VIEWER_STYLES__*/" in template:
        styles_dir = ASSETS / "viewer" / "styles"
        css_parts = [
            f"/* viewer/styles/{p.name} */\n{style_code(p.read_text('utf-8'))}"
            for p in sorted(styles_dir.glob("*.css"))
        ]
        template = template.replace("/*__VIEWER_STYLES__*/", "\n".join(css_parts))
    if "/*__VIEWER_SCRIPT__*/" in template:
        js_dir = ASSETS / "viewer" / "js"
        js_parts = [
            f"// viewer/js/{p.name}\n{p.read_text('utf-8')}"
            for p in sorted(js_dir.glob("*.js"))
        ]
        wrapped = (
            "(() => {\n  'use strict';\n"
            + _VIEWER_PREFLIGHT
            + "\n".join(js_parts)
            + "\n})();"
        )
        template = template.replace("/*__VIEWER_SCRIPT__*/", wrapped)
    return template


def viewer_template() -> str:
    """floorplan's viewer page with modular parts inlined and
    :data:`VIEWER_TEXT` applied."""
    template = _inline_viewer_parts((ASSETS / "viewer.html").read_text("utf-8"))
    for old, new in VIEWER_TEXT:
        if template.count(old) != 1:
            raise ValueError(f"the viewer changed: no single {old[:40]!r}...")
        template = template.replace(old, new)
    return _SCRIPT.sub(
        lambda m: f"<script{m.group(1) or ''}>{script_code(m.group(2))}</script>",
        template,
    )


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


def _vendored_ui_source(path: Path) -> str:
    source = path.read_text("utf-8")
    for old, new in UI_TEXT.get(path.name, []):
        source = source.replace(old, new)
    if path.name == "10-glossary.js":
        terms = ",\n".join("    " + json.dumps(t, ensure_ascii=False) for t in GLOSSARY)
        source = _GLOSSARY.sub(lambda m: m.group(1) + terms + "," + m.group(2), source)
    return source


def _ui_source(path: Path) -> str:
    if path.parent == ASSETS / "ui":
        return _vendored_ui_source(path)
    return path.read_text("utf-8")


#: Opt-in code-viewer UI modules omitted from the HTML bundle when
#: ``[floorplan] code_viewer`` is ``False``.
CODE_VIEWER_UI_PATHS: frozenset[str] = frozenset(
    {
        "98-code-viewer.js",
        "99b-sequence-view.js",
        "99b-sequence-view.css",
        "99c-cobol-intel.js",
        "99c-cobol-intel.css",
    }
)


def _lucille_ui_paths(pattern: str, *, code_viewer: bool = False) -> list[Path]:
    paths = sorted(
        LUCILLE_UI.rglob(pattern),
        key=lambda p: p.relative_to(LUCILLE_UI).as_posix(),
    )
    if code_viewer:
        return paths
    return [
        path
        for path in paths
        if path.relative_to(LUCILLE_UI).as_posix() not in CODE_VIEWER_UI_PATHS
    ]


def _ui_styles(*, code_viewer: bool = False) -> str:
    return "\n".join(
        f"<style>/* ui/{path.relative_to(LUCILLE_UI).as_posix()} */\n"
        f"{style_code(path.read_text('utf-8'))}</style>"
        for path in _lucille_ui_paths("*.css", code_viewer=code_viewer)
    )


def _ui_scripts(*, code_viewer: bool = False) -> str:
    blocks = [
        f"<script>/* ui/{path.name} */\n"
        f"{script_code(_vendored_ui_source(path))}</script>"
        for path in sorted((ASSETS / "ui").glob("*.js"))
        if path.name not in UI_SKIP
    ]
    blocks.extend(
        f"<script>/* ui/{path.relative_to(LUCILLE_UI).as_posix()} */\n"
        f"{script_code(path.read_text('utf-8'))}</script>"
        for path in _lucille_ui_paths("*.js", code_viewer=code_viewer)
    )
    return "\n".join(blocks)


def _code_viewer_enabled(
    server: dict[str, Any] | None, code_viewer: bool | None
) -> bool:
    if code_viewer is not None:
        return bool(code_viewer)
    if server is not None:
        if "codeViewer" in server:
            return bool(server["codeViewer"])
        if "source" in server:
            return bool(server["source"])
    return False


def render_page(
    graph: dict[str, Any],
    server: dict[str, Any] | None = None,
    *,
    code_viewer: bool | None = None,
) -> str:
    """The self-contained map page for *graph*; *server* (the settings
    ``lu floorplan serve`` hands the page as ``window.FLOORPLAN_SERVER``)
    turns on the Ask bar, saved flows and dismissals, Export and reload.
    *code_viewer* toggles bundling of the opt-in code viewer, sequence diagram,
    and source intelligence UI modules (defaults to ``False``, or ``server``'s
    ``codeViewer`` / ``source`` setting when omitted); workspace search
    (``99-code-search.js``) is always bundled."""
    enabled = _code_viewer_enabled(server, code_viewer)
    template = viewer_template()
    elk = (ASSETS / "vendor" / "elk.bundled.js").read_text("utf-8")
    query = (ASSETS / "graph-query.js").read_text("utf-8")
    title = html.escape(f"{graph['project']['name']} map", quote=True)
    scripts = _ui_scripts(code_viewer=True) if enabled else _ui_scripts()
    replacements: dict[str, str] = {
        "/*__GRAPH_QUERY__*/": script_code(query),
        "<!--__ELK_SCRIPT__-->": f"<script>{ELK_NOTICE}{script_code(elk)}</script>",
        "/*__FONTS__*/": _font_css(),
        "__FLOORPLAN_TITLE__": title,
        "__LUCILLE_LOGO__": _data_uri(BRAND / "logo.png"),
        "__FLOORPLAN_LOGO__": _data_uri(ASSETS / "logo.png"),
        "__FLOORPLAN_FAVICON__": _data_uri(BRAND / "favicon.png"),
        "<!--__UI_EXTENSIONS__-->": scripts,
        "/*__FLOORPLAN_DATA__*/null": script_json(graph),
    }
    head_inject = _ui_styles(code_viewer=True) if enabled else _ui_styles()
    head_inject += (
        f"<script>window.FLOORPLAN_FEATURES="
        f"{script_json({'codeViewer': enabled})};</script>"
    )
    if server is not None:
        head_inject += (
            f"<script>window.FLOORPLAN_SERVER={script_json(server)};</script>"
        )
    # In the same single pass over the template, so neither inlined scripts
    # nor server JSON can match or re-expand another placeholder.
    replacements["</head>"] = head_inject + "</head>"
    pattern = re.compile("|".join(re.escape(key) for key in replacements))
    page = pattern.sub(lambda match: replacements[match.group(0)], template)
    return with_policy(with_notices(page))
