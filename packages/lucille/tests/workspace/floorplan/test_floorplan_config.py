"""Tests for ``[floorplan] code_viewer`` feature flag config, bundling, CLI, and HTTP gating."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from lucille.core.config import ConfigError
from lucille.workspace.floorplan import cli, page, serve
from lucille.workspace.floorplan.config import (
    ENV_CODE_VIEWER,
    FloorplanConfig,
    resolve_floorplan_config,
)

_MINIMAL_GRAPH: dict[str, Any] = {
    "schema": "floorplan/graph@1",
    "project": {"name": "FlagTest", "summary": "Test graph"},
    "meta": {},
    "nodes": [],
    "files": [],
    "links": [],
    "routes": [],
    "flows": [],
    "tour": [],
    "screens": [],
    "datasets": [],
    "health": {"issues": []},
}


def _http_get(
    state: serve.MapServer,
    url_path: str,
    *,
    token: str | None | bool = None,
) -> tuple[int, dict[str, Any] | str]:
    headers: dict[str, str] = {}
    if token is not False:
        headers["X-Floorplan-Token"] = token if isinstance(token, str) else state.token
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{url_path}",
        headers=headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            body = res.read().decode("utf-8")
            ct = res.headers.get("Content-Type", "")
            return res.status, (json.loads(body) if "json" in ct else body)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed: dict[str, Any] | str = json.loads(body) if body else ""
        except ValueError:
            parsed = body
        return exc.code, parsed


# ---- Config file, env var, and CLI precedence ----


def test_default_is_false_without_config_or_table_or_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)
    assert resolve_floorplan_config(tmp_path) == FloorplanConfig(code_viewer=False)

    (tmp_path / "lucille.toml").write_text("[scan]\n", encoding="utf-8")
    assert resolve_floorplan_config(tmp_path) == FloorplanConfig(code_viewer=False)

    (tmp_path / "lucille.toml").write_text("[floorplan]\n", encoding="utf-8")
    assert resolve_floorplan_config(tmp_path) == FloorplanConfig(code_viewer=False)


def test_lucille_toml_and_pyproject_toml_boolean_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)
    sub_a = tmp_path / "a"
    sub_a.mkdir()
    (sub_a / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    assert resolve_floorplan_config(sub_a).code_viewer is True

    (sub_a / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = false\n", encoding="utf-8"
    )
    assert resolve_floorplan_config(sub_a).code_viewer is False

    sub_b = tmp_path / "b"
    sub_b.mkdir()
    (sub_b / "pyproject.toml").write_text(
        "[tool.lucille.floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    assert resolve_floorplan_config(sub_b).code_viewer is True

    (sub_b / "pyproject.toml").write_text(
        "[tool.lucille.floorplan]\ncode_viewer = false\n", encoding="utf-8"
    )
    assert resolve_floorplan_config(sub_b).code_viewer is False


def test_explicit_config_path_and_no_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)
    (tmp_path / "lucille.toml").write_text(
        '[floorplan]\ncode_viewer = "broken"\n', encoding="utf-8"
    )
    custom = tmp_path / "other.toml"
    custom.write_text("[floorplan]\ncode_viewer = true\n", encoding="utf-8")

    assert resolve_floorplan_config(tmp_path, config_path=custom).code_viewer is True
    assert resolve_floorplan_config(tmp_path, no_config=True).code_viewer is False
    assert (
        resolve_floorplan_config(
            tmp_path, cli_code_viewer=True, no_config=True
        ).code_viewer
        is True
    )


@pytest.mark.parametrize(
    ("filename", "content", "match"),
    [
        ("lucille.toml", 'floorplan = "yes"\n', r"\[floorplan\] must be a table"),
        (
            "lucille.toml",
            '[floorplan]\ncode_viewer = "true"\n',
            r"\[floorplan\]\.code_viewer must be a boolean",
        ),
        (
            "lucille.toml",
            "[floorplan]\ncode_viewer = 1\n",
            r"\[floorplan\]\.code_viewer must be a boolean",
        ),
        (
            "pyproject.toml",
            '[tool.lucille.floorplan]\ncode_viewer = "yes"\n',
            r"\[tool\.lucille\.floorplan\]\.code_viewer must be a boolean",
        ),
    ],
)
def test_invalid_config_types_raise_config_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    content: str,
    match: str,
) -> None:
    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)
    (tmp_path / filename).write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=match):
        resolve_floorplan_config(tmp_path)


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "Yes", "on", "  On  "])
def test_env_var_truthy_overrides_false_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    (tmp_path / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = false\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_CODE_VIEWER, raw)
    assert resolve_floorplan_config(tmp_path).code_viewer is True


@pytest.mark.parametrize("raw", ["0", "false", "FALSE", "No", "off", "  0 "])
def test_env_var_falsy_overrides_true_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    (tmp_path / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_CODE_VIEWER, raw)
    assert resolve_floorplan_config(tmp_path).code_viewer is False


def test_env_var_blank_and_invalid_logs_warning_and_falls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_CODE_VIEWER, "   ")
    assert resolve_floorplan_config(tmp_path).code_viewer is True

    monkeypatch.setenv(ENV_CODE_VIEWER, "maybe")
    with caplog.at_level(logging.WARNING, logger="lucille.workspace.floorplan.config"):
        cfg = resolve_floorplan_config(tmp_path)
    assert cfg.code_viewer is True
    assert any(ENV_CODE_VIEWER in rec.message for rec in caplog.records)


def test_cli_flag_precedence_over_env_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_CODE_VIEWER, "1")
    assert (
        resolve_floorplan_config(tmp_path, cli_code_viewer=False).code_viewer is False
    )

    (tmp_path / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = false\n", encoding="utf-8"
    )
    monkeypatch.setenv(ENV_CODE_VIEWER, "0")
    assert resolve_floorplan_config(tmp_path, cli_code_viewer=True).code_viewer is True


# ---- HTML bundling and window.FLOORPLAN_FEATURES ----


def test_render_page_excludes_or_includes_code_viewer_assets_and_csp_hashes() -> None:
    off_html = page.render_page(_MINIMAL_GRAPH)
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in off_html
    assert off_html.index("window.FLOORPLAN_FEATURES=") < off_html.index("</head>")
    for asset in page.CODE_VIEWER_UI_PATHS:
        assert f"/* ui/{asset} */" not in off_html

    on_html = page.render_page(_MINIMAL_GRAPH, code_viewer=True)
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in on_html
    assert on_html.index("window.FLOORPLAN_FEATURES=") < on_html.index("</head>")
    for asset in page.CODE_VIEWER_UI_PATHS:
        assert f"/* ui/{asset} */" in on_html

    # Every inline script (including FLOORPLAN_FEATURES) is CSP-hashed
    for html_doc in (off_html, on_html):
        csp_match = re.search(
            r'<meta http-equiv="Content-Security-Policy"[^>]*content="([^"]+)"',
            html_doc,
        )
        assert csp_match is not None
        csp = csp_match.group(1)
        for m in page._SCRIPT.finditer(html_doc):
            assert page._script_hash(m.group(2)) in csp

    # Server dict fallback precedence: explicit code_viewer > server.codeViewer > server.source
    srv_cv = page.render_page(_MINIMAL_GRAPH, {"codeViewer": True})
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in srv_cv
    assert "/* ui/98-code-viewer.js */" in srv_cv

    srv_cv_off = page.render_page(_MINIMAL_GRAPH, {"codeViewer": False, "source": True})
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in srv_cv_off
    assert "/* ui/98-code-viewer.js */" not in srv_cv_off

    srv_src = page.render_page(_MINIMAL_GRAPH, {"source": True})
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in srv_src
    assert "/* ui/98-code-viewer.js */" in srv_src

    srv_override = page.render_page(
        _MINIMAL_GRAPH, {"codeViewer": True}, code_viewer=False
    )
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in srv_override
    assert "/* ui/98-code-viewer.js */" not in srv_override


# ---- CLI build & serve flags ----


def test_cli_build_and_serve_help_and_flag_wiring(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)

    for verb in ("build", "serve"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert cli.main([verb, "--help"]) == 0
        help_text = buf.getvalue()
        assert "--code-viewer" in help_text
        assert "--no-code-viewer" in help_text
        assert ENV_CODE_VIEWER in help_text

    # Default build omits code-viewer bundle
    assert cli.main(["build", str(repo), "--no-progress"]) == 0
    out_dir = repo / ".lucille" / "floorplan"
    html_off = (out_dir / "index.html").read_text("utf-8")
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in html_off
    for asset in page.CODE_VIEWER_UI_PATHS:
        assert f"/* ui/{asset} */" not in html_off

    # CLI --code-viewer enables code-viewer bundle
    assert cli.main(["build", str(repo), "--no-progress", "--code-viewer"]) == 0
    html_on = (out_dir / "index.html").read_text("utf-8")
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in html_on
    for asset in page.CODE_VIEWER_UI_PATHS:
        assert f"/* ui/{asset} */" in html_on

    # lucille.toml true enabled by default, --no-code-viewer overrides it
    (repo / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    assert cli.main(["build", str(repo), "--no-progress"]) == 0
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in (
        out_dir / "index.html"
    ).read_text("utf-8")

    assert cli.main(["build", str(repo), "--no-progress", "--no-code-viewer"]) == 0
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in (
        out_dir / "index.html"
    ).read_text("utf-8")

    # serve passes resolved code_viewer into MapServer
    captured: list[bool] = []

    def fake_serve(
        state: serve.MapServer, port: int, open_browser: bool, ready: Any
    ) -> None:
        captured.append(state.code_viewer)
        state.close()

    monkeypatch.setattr(serve, "serve", fake_serve)
    assert cli.main(["serve", str(repo), "--no-open"]) == 0
    assert cli.main(["serve", str(repo), "--no-open", "--no-code-viewer"]) == 0
    (repo / "lucille.toml").unlink()
    assert cli.main(["serve", str(repo), "--no-open"]) == 0
    assert cli.main(["serve", str(repo), "--no-open", "--code-viewer"]) == 0
    assert captured == [True, False, False, True]

    # Invalid lucille.toml fails cleanly with exit code 2
    (repo / "lucille.toml").write_text(
        '[floorplan]\ncode_viewer = "yes"\n', encoding="utf-8"
    )
    assert cli.main(["build", str(repo), "--no-progress"]) == 2


# ---- HTTP server gating on all 5 /api/source* endpoints & export ----


def test_map_server_blocks_all_source_endpoints_when_disabled(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)
    assert cli.main(["build", str(repo), "--no-progress"]) == 0
    out_dir = repo / ".lucille" / "floorplan"

    state = serve.MapServer(repo, out_dir, cli=None)
    assert state.code_viewer is False
    settings = state.settings()
    assert settings["codeViewer"] is False
    assert settings["source"] is False
    assert settings["sourceGrep"] is False
    assert settings["sourceGit"] is False
    assert settings["sourceContract"] is False

    # Exported HTML reflects code_viewer=False
    _, exported_off = state.export({})
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in exported_off
    for asset in page.CODE_VIEWER_UI_PATHS:
        assert f"/* ui/{asset} */" not in exported_off

    # Ensure filesystem / git helpers are never even called when disabled
    def _must_not_run(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("source backend called while code_viewer is disabled")

    monkeypatch.setattr(state, "source", _must_not_run)
    monkeypatch.setattr(state, "source_raw", _must_not_run)
    monkeypatch.setattr(state, "source_search", _must_not_run)
    monkeypatch.setattr(state, "source_grep", _must_not_run)
    monkeypatch.setattr(state, "source_git", _must_not_run)
    monkeypatch.setattr(state, "source_contract", _must_not_run)

    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        st_page, html_page = _http_get(state, "/")
        assert st_page == 200 and isinstance(html_page, str)
        assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in html_page
        for asset in page.CODE_VIEWER_UI_PATHS:
            assert f"/* ui/{asset} */" not in html_page

        # Missing token is still 403
        st_unauth, _ = _http_get(state, "/api/source?path=cbl/ORDMAIN.cbl", token=False)
        assert st_unauth == 403

        for endpoint in (
            "/api/source?path=cbl/ORDMAIN.cbl",
            "/api/source?path=cbl/ORDMAIN.cbl&format=raw",
            "/api/source/search?path=cbl/ORDMAIN.cbl&q=ORD",
            "/api/source/grep?q=ORD",
            "/api/source/git?path=cbl/ORDMAIN.cbl",
            "/api/source/contract?left=cbl/ORDMAIN.cbl&right=cbl/ORDCALC.cbl",
        ):
            st, payload = _http_get(state, endpoint)
            assert st == 404, f"{endpoint} returned {st}"
            assert isinstance(payload, dict)
            assert payload["code"] == "disabled"
            assert "lucille.toml" in payload["error"]
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()

    # Enabling via lucille.toml is picked up automatically by MapServer(code_viewer=None)
    (repo / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    enabled_state = serve.MapServer(repo, out_dir, cli=None)
    try:
        assert enabled_state.code_viewer is True
        _, exported_on = enabled_state.export({})
        assert 'window.FLOORPLAN_FEATURES={"codeViewer":true};' in exported_on
        for asset in page.CODE_VIEWER_UI_PATHS:
            assert f"/* ui/{asset} */" in exported_on
    finally:
        enabled_state.close()


# ---- Refresh & MapServer preservation of code_viewer on disk ----


def _assert_index_code_viewer(out_dir: Path, *, enabled: bool) -> None:
    html_doc = (out_dir / "index.html").read_text("utf-8")
    expected_flag = "true" if enabled else "false"
    assert f'window.FLOORPLAN_FEATURES={{"codeViewer":{expected_flag}}};' in html_doc
    for asset in page.CODE_VIEWER_UI_PATHS:
        if enabled:
            assert f"/* ui/{asset} */" in html_doc
        else:
            assert f"/* ui/{asset} */" not in html_doc


def test_refresh_and_map_server_preserve_code_viewer_on_disk(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.floorplan import refresh

    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)
    out_dir = repo / ".lucille" / "floorplan"
    db_path = out_dir / refresh.CACHE_DB

    # 1. build_map_artifacts default off, explicit True, explicit False
    refresh.build_map_artifacts(repo, out_dir, db_path)
    _assert_index_code_viewer(out_dir, enabled=False)

    refresh.build_map_artifacts(repo, out_dir, db_path, code_viewer=True)
    _assert_index_code_viewer(out_dir, enabled=True)

    refresh.build_map_artifacts(repo, out_dir, db_path, code_viewer=False)
    _assert_index_code_viewer(out_dir, enabled=False)

    # 2. build_map_artifacts with code_viewer=None honors lucille.toml & env var
    (repo / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    refresh.build_map_artifacts(repo, out_dir, db_path)
    _assert_index_code_viewer(out_dir, enabled=True)

    monkeypatch.setenv(ENV_CODE_VIEWER, "0")
    refresh.build_map_artifacts(repo, out_dir, db_path)
    _assert_index_code_viewer(out_dir, enabled=False)

    (repo / "lucille.toml").unlink()
    monkeypatch.setenv(ENV_CODE_VIEWER, "1")
    refresh.build_map_artifacts(repo, out_dir, db_path)
    _assert_index_code_viewer(out_dir, enabled=True)
    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)

    # 3. Standalone RefreshManager honors explicit param and lucille.toml
    mgr_explicit = refresh.RefreshManager(repo, out_dir, code_viewer=True)
    try:
        assert mgr_explicit.trigger("manual")["ok"] is True
        assert mgr_explicit.wait_idle(timeout=30.0)
        _assert_index_code_viewer(out_dir, enabled=True)
    finally:
        mgr_explicit.close()

    (repo / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    mgr_toml = refresh.RefreshManager(repo, out_dir)
    try:
        assert mgr_toml.trigger("manual")["ok"] is True
        assert mgr_toml.wait_idle(timeout=30.0)
        _assert_index_code_viewer(out_dir, enabled=True)
    finally:
        mgr_toml.close()

    # 4. MapServer manual refresh preserves code_viewer=True on <out>/index.html
    (repo / "lucille.toml").unlink()
    state_on = serve.MapServer(repo, out_dir, cli=None, code_viewer=True)
    try:
        assert state_on.trigger_refresh()["ok"] is True
        assert state_on.refresher.wait_idle(timeout=30.0)
        _assert_index_code_viewer(out_dir, enabled=True)
    finally:
        state_on.close()

    # And MapServer with code_viewer=False keeps it disabled even if lucille.toml is true
    (repo / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    state_off = serve.MapServer(repo, out_dir, cli=None, code_viewer=False)
    try:
        assert state_off.trigger_refresh()["ok"] is True
        assert state_off.refresher.wait_idle(timeout=30.0)
        _assert_index_code_viewer(out_dir, enabled=False)
    finally:
        state_off.close()


# ---- describe --fill --build & _rebuild_after_fill --code-viewer flag ----


def test_describe_fill_build_and_rebuild_after_fill_code_viewer(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.floorplan import saved
    from lucille.workspace.floorplan.scan_data import load_scan

    monkeypatch.delenv(ENV_CODE_VIEWER, raising=False)

    # describe --help documents --code-viewer / --no-code-viewer
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert cli.main(["describe", "--help"]) == 0
    help_text = buf.getvalue()
    assert "--code-viewer" in help_text
    assert "--no-code-viewer" in help_text
    assert ENV_CODE_VIEWER in help_text

    # Initial build to create scan DB and map folder
    assert cli.main(["build", str(repo), "--no-progress"]) == 0
    out_dir = repo / ".lucille" / "floorplan"
    scan = load_scan(out_dir / cli.CACHE_DB)
    now = saved.snapshot(scan)

    # Direct _rebuild_after_fill honors default False, lucille.toml, and cli overrides
    cli._rebuild_after_fill(repo, out_dir, scan, now)
    _assert_index_code_viewer(out_dir, enabled=False)

    (repo / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    cli._rebuild_after_fill(repo, out_dir, scan, now)
    _assert_index_code_viewer(out_dir, enabled=True)

    cli._rebuild_after_fill(repo, out_dir, scan, now, cli_code_viewer=False)
    _assert_index_code_viewer(out_dir, enabled=False)

    (repo / "lucille.toml").unlink()
    cli._rebuild_after_fill(repo, out_dir, scan, now, cli_code_viewer=True)
    _assert_index_code_viewer(out_dir, enabled=True)

    # End-to-end `lu floorplan describe --fill --build` when already described
    monkeypatch.setattr(cli, "write_worksheets", lambda *_a, **_k: [])
    (repo / "lucille.toml").write_text(
        "[floorplan]\ncode_viewer = true\n", encoding="utf-8"
    )
    assert cli.main(["describe", str(repo), "--fill", "--build", "--no-progress"]) == 0
    _assert_index_code_viewer(out_dir, enabled=True)

    assert (
        cli.main(
            [
                "describe",
                str(repo),
                "--fill",
                "--build",
                "--no-progress",
                "--no-code-viewer",
            ]
        )
        == 0
    )
    _assert_index_code_viewer(out_dir, enabled=False)

    (repo / "lucille.toml").unlink()
    assert (
        cli.main(
            [
                "describe",
                str(repo),
                "--fill",
                "--build",
                "--no-progress",
                "--code-viewer",
            ]
        )
        == 0
    )
    _assert_index_code_viewer(out_dir, enabled=True)
