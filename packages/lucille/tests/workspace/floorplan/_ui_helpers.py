"""Helpers for loading modular floorplan UI bundles and running them in Node."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import page

UI_DIR: Path = page.LUCILLE_UI
SHARED_UTILS: Path = UI_DIR / "00-shared" / "01-utils.js"


def bundle_js_paths(name: str, *, include_shared: bool = True) -> list[Path]:
    """Every ``*.js`` in ``ui/<name>/`` in ``page._lucille_ui_paths`` order."""
    prefix = f"{name}/"
    paths = [
        p
        for p in page._lucille_ui_paths("*.js")
        if p.relative_to(UI_DIR).as_posix().startswith(prefix)
    ]
    if include_shared and SHARED_UTILS.is_file() and SHARED_UTILS not in paths:
        paths = [SHARED_UTILS, *paths]
    return paths


def bundle_css_paths(name: str) -> list[Path]:
    """Every ``*.css`` in ``ui/<name>/`` in ``page._lucille_ui_paths`` order."""
    prefix = f"{name}/"
    return [
        p
        for p in page._lucille_ui_paths("*.css")
        if p.relative_to(UI_DIR).as_posix().startswith(prefix)
    ]


def load_ui_bundle(name: str, *, include_shared: bool = True) -> str:
    """Concatenated JS source for ``ui/<name>/`` in exact page load order."""
    return "\n".join(
        f"/* ui/{p.relative_to(UI_DIR).as_posix()} */\n{p.read_text('utf-8')}"
        for p in bundle_js_paths(name, include_shared=include_shared)
    )


def load_ui_css(name: str) -> str:
    """Concatenated CSS source for ``ui/<name>/`` in exact page load order."""
    return "\n".join(
        f"/* ui/{p.relative_to(UI_DIR).as_posix()} */\n{p.read_text('utf-8')}"
        for p in bundle_css_paths(name)
    )


def load_ui_files(
    name: str, filenames: Sequence[str], *, include_shared: bool = True
) -> str:
    """Concatenated JS source for selected files inside ``ui/<name>/``."""
    parts: list[str] = []
    if include_shared and SHARED_UTILS.is_file():
        parts.append(SHARED_UTILS.read_text("utf-8"))
    base = UI_DIR / name
    for fn in filenames:
        parts.append((base / fn).read_text("utf-8"))
    return "\n".join(parts)


def load_ui_text(rel_path: str) -> str:
    """Read a single modular UI file relative to ``page.LUCILLE_UI``."""
    return (UI_DIR / rel_path).read_text("utf-8")


def require_node() -> str:
    """Return path to ``node`` executable, or skip the test if absent."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node here")
    return node


def run_node(script: str) -> subprocess.CompletedProcess[str]:
    """Execute *script* via ``node -`` (stdin), asserting exit code 0."""
    node = require_node()
    done = subprocess.run(
        [node, "-"], input=script, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return done


def run_node_json(script: str) -> Any:
    """Execute *script* via ``node -`` and parse its stdout as JSON."""
    return json.loads(run_node(script).stdout)
