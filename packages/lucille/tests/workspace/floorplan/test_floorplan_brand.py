"""The map page carries Lucille's logo and tab icon (``page.BRAND``), and
floorplan's own logo only on the "Made with Floorplan" credit."""

from __future__ import annotations

import base64
from pathlib import Path

from lucille.workspace.floorplan import page

GRAPH = {
    "project": {"name": "x"},
    "meta": {},
    "nodes": [],
    "files": [],
    "routes": [],
    "links": [],
    "flows": [],
}


def _uri(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


def test_header_and_tab_show_lucille() -> None:
    html = page.render_page(GRAPH)
    lucille_logo = _uri(page.BRAND / "logo.png")
    assert f'<img class="mark" src="{lucille_logo}" alt="Lucille"' in html
    assert (
        f'<link rel="icon" type="image/png" href="{_uri(page.BRAND / "favicon.png")}"'
        in html
    )
    assert "__LUCILLE_LOGO__" not in html
    assert "__FLOORPLAN_LOGO__" not in html


def test_floorplan_keeps_its_logo_on_the_credit() -> None:
    html = page.render_page(GRAPH)
    credit = f"logo.src = '{_uri(page.ASSETS / 'logo.png')}';"
    assert credit in html
    # floorplan's logo is white and inverted on the light theme; Lucille's is not
    assert ':root[data-theme="light"] #madewith .mark { filter: invert(1); }' in html
    assert ':root[data-theme="light"] .mark {' not in html


def test_sidebar_brand_says_beta() -> None:
    html = page.render_page(GRAPH)
    assert '<span class="zl-side-brand-text">Lucille</span>' in html
    assert '<span class="zl-beta" title="' in html
    assert ">Beta</span>" in html
    # hidden with the name when the sidebar is collapsed
    assert "html.zl-side-collapsed .zl-beta," in html


def test_render_page_does_not_reexpand_placeholders_from_project_name_or_server() -> (
    None
):
    import re

    payload = "/*__FLOORPLAN_DATA__*/null __LUCILLE_LOGO__"
    graph = {**GRAPH, "project": {"name": payload}}
    rendered = page.render_page(graph, server={"mode": "live", "note": payload})
    title_match = re.search(r"<title>(.*?)</title>", rendered, re.DOTALL)
    assert title_match is not None
    assert title_match.group(1) == f"{payload} map"
    assert f'"note":{page.script_json(payload)}' in rendered
