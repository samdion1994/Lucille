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
