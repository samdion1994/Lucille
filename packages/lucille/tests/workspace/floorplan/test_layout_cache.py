"""Focused tests for persistent dataset-layout cache validity and storage."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.core import preprocessors
from lucille.workspace.floorplan import layout_cache
from lucille.workspace.floorplan.scan_data import ScanData, ScanFile, ScanLink


def _layout_entry() -> dict[str, object]:
    return {
        "program": "MAIN",
        "fd": "FD",
        "dd": "DD",
        "dirs": ["cpy"],
        "source": {"path": "cpy/REC.cpy", "line": 1, "text": "01 REC.", "more": 0},
        "records": [
            {
                "name": "REC",
                "length": 1,
                "views": [
                    {
                        "name": "REC",
                        "redefines": None,
                        "offset": 0,
                        "length": 1,
                        "fields": [
                            {
                                "n": "ITEM",
                                "q": "REC.ITEM",
                                "lv": 5,
                                "off": 0,
                                "len": 1,
                                "cat": "alphanumeric",
                                "pic": "X",
                            }
                        ],
                        "more": 0,
                    }
                ],
                "redefines": 0,
                "moreViews": 0,
                "caveats": [],
            }
        ],
        "sample": {"record": "REC", "csv": "ITEM\nx\n"},
        "command": "lu cobol generate data",
        "notes": [],
    }


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, ScanData]:
    root = tmp_path / "checkout"
    (root / "cbl").mkdir(parents=True)
    (root / "cpy").mkdir()
    (root / "cbl" / "MAIN.cbl").write_text("       PROGRAM-ID. MAIN.\n")
    (root / "cpy" / "REC.cpy").write_text("       01 REC PIC X.\n")
    scan = ScanData(
        str(root),
        "",
        [
            ScanFile(1, "cbl/MAIN.cbl", "COBOL", "program", "MAIN", "ok"),
            ScanFile(2, "cpy/REC.cpy", "COBOL", "copybook", "REC", "ok"),
        ],
        [
            ScanLink(
                source_id=1,
                source_name="MAIN",
                type="includes",
                target_name="REC",
                target_kind="copybook",
                target_id=2,
                resolution="resolved",
                line=1,
            )
        ],
    )
    return root, scan


def test_fingerprint_changes_for_copybook_content_and_directory_membership(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    before = layout_cache.fingerprint(scan, root, {"cpy"})
    assert before is not None

    book = root / "cpy" / "REC.cpy"
    book.write_text("       01 REC PIC 9(5).\n")
    changed_copybook = layout_cache.fingerprint(scan, root, {"cpy"})
    assert changed_copybook is not None and changed_copybook != before

    (root / "cpy" / "EXTRA.cpy").write_text("       01 EXTRA PIC X.\n")
    changed_membership = layout_cache.fingerprint(scan, root, {"cpy"})
    assert changed_membership is not None
    assert changed_membership != changed_copybook


def test_fingerprint_changes_for_config_and_declared_preprocessor_dependency(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    hook = root / "tools" / "preprocess.py"
    hook.parent.mkdir()
    hook.write_text("def preprocess(text, path):\n    return text\n")
    dependency = root / "data" / "symbols.txt"
    dependency.parent.mkdir()
    dependency.write_text("A=1\n")
    config = root / "lucille.toml"
    config.write_text(
        '[preprocess]\nmodules = ["tools/preprocess.py"]\n'
        'dependencies = ["data/symbols.txt"]\n'
    )
    preprocessors.clear_caches()
    try:
        before = layout_cache.fingerprint(scan, root, {"cpy"})
        assert before is not None
        assert layout_cache.fingerprint(scan, root, {"cpy"}) == before

        config.write_text(
            '[preprocess]\nmodules = ["tools/preprocess.py"]\n'
            'dependencies = ["data/symbols.txt"]\n\n'
            '[cobol]\nstandard = "mf"\n'
        )
        changed_config = layout_cache.fingerprint(scan, root, {"cpy"})
        assert changed_config is not None and changed_config != before

        dependency.write_text("A=2\n")
        preprocessors.clear_caches()
        changed_dependency = layout_cache.fingerprint(scan, root, {"cpy"})
        assert changed_dependency is not None
        assert changed_dependency != changed_config
    finally:
        preprocessors.clear_caches()


def test_fingerprint_declines_undeclared_preprocessor_dependencies(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    hook = root / "preprocess.py"
    hook.write_text("def preprocess(text, path):\n    return text\n")
    (root / "lucille.toml").write_text('[preprocess]\nmodules = ["preprocess.py"]\n')
    preprocessors.clear_caches()
    try:
        assert layout_cache.fingerprint(scan, root, {"cpy"}) is None
    finally:
        preprocessors.clear_caches()


def test_fingerprint_declines_symlinked_preprocessor_dependencies(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    hook = root / "preprocess.py"
    hook.write_text("def preprocess(text, path):\n    return text\n")
    (root / "data").mkdir()
    target = root / "actual.txt"
    target.write_text("A=1\n")
    try:
        (root / "data" / "symbols.txt").symlink_to(target)
    except OSError:
        pytest.skip("symlinks are unavailable")
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["preprocess.py"]\n'
        'dependencies = ["data/symbols.txt"]\n'
    )
    preprocessors.clear_caches()
    try:
        assert layout_cache.fingerprint(scan, root, {"cpy"}) is None
    finally:
        preprocessors.clear_caches()


def test_fingerprint_checks_nested_configured_preprocessor_modules(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    nested = root / "cpy" / "nested"
    nested.mkdir()
    (nested / "REC2.cpy").write_text("       01 REC2 PIC X.\n")
    target = root / "preprocess.py"
    target.write_text("def preprocess(text, path):\n    return text\n")
    try:
        (nested / "hook.py").symlink_to(target)
    except OSError:
        pytest.skip("symlinks are unavailable")
    (nested / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["hook.py"]\ndependencies = []\n'
    )
    preprocessors.clear_caches()
    try:
        assert layout_cache.fingerprint(scan, root, {"cpy"}) is None
    finally:
        preprocessors.clear_caches()


def test_fingerprint_declines_symlinked_copybook_inputs(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    link = root / "cpy" / "ALIAS.cpy"
    try:
        link.symlink_to(root / "cpy" / "REC.cpy")
    except OSError:
        pytest.skip("symlinks are unavailable")
    assert layout_cache.fingerprint(scan, root, {"cpy"}) is None

    (root / "cpy" / "ALIAS.cpy").unlink()
    (root / "alias").symlink_to(root / "cpy", target_is_directory=True)
    assert layout_cache.fingerprint(scan, root, {"alias"}) is None


def test_fingerprint_disables_cache_for_lucille_subdirectories(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    before = layout_cache.fingerprint(scan, root, {"cpy"})
    assert before is not None

    generated = root / "cpy" / ".lucille" / "floorplan" / "graph.json"
    generated.parent.mkdir(parents=True)
    generated.write_text('{"cache":"first"}')
    assert layout_cache.fingerprint(scan, root, {"cpy"}) is None


def test_fingerprint_declines_missing_inputs(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    (root / "cpy" / "REC.cpy").unlink()
    assert layout_cache.fingerprint(scan, root, {"cpy"}) is None


def test_fingerprint_handles_unresolved_copybook_links(
    checkout: tuple[Path, ScanData],
) -> None:
    root, scan = checkout
    scan.links.append(
        ScanLink(
            source_id=1,
            source_name="MAIN",
            type="includes",
            target_name="MISSING",
            target_kind="copybook",
            target_id=None,
            resolution="unresolved",
            line=2,
        )
    )
    assert layout_cache.fingerprint(scan, root, {"cpy"}) is not None


def test_save_is_atomic_and_leaves_existing_cache_on_replace_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cache" / "layouts.json"
    entries = {'["MAIN","FD","DD"]': _layout_entry()}
    layout_cache.save(path, "old", entries)
    original = path.read_bytes()
    assert layout_cache.load(path, "old") == entries

    def fail_replace(_source: str, _target: Path) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(layout_cache.os, "replace", fail_replace)
    layout_cache.save(path, "new", entries)
    layout_cache.save(path, "bad", {"invalid": object()})
    assert path.read_bytes() == original
    assert not list(path.parent.glob(".layouts-*"))


def test_load_ignores_corrupt_cache_data(tmp_path: Path) -> None:
    path = tmp_path / "layouts.json"
    path.write_text("{broken")
    assert layout_cache.load(path, "key") == {}


@pytest.mark.parametrize(
    "corruption",
    [
        "entry_type",
        "identity",
        "source",
        "sample",
        "views",
        "field",
        "entry_key",
    ],
)
def test_load_rejects_malformed_layout_entries(tmp_path: Path, corruption: str) -> None:
    key = '["MAIN","FD","DD"]'
    entry = _layout_entry()
    bad_key = key
    if corruption == "entry_type":
        entry = []
    elif corruption == "identity":
        entry["dd"] = "OTHER"
    elif corruption == "source":
        entry["source"] = []
    elif corruption == "sample":
        entry["sample"] = {"record": "REC", "csv": []}
    elif corruption == "views":
        entry["records"][0]["views"] = {}
    elif corruption == "field":
        entry["records"][0]["views"][0]["fields"][0]["len"] = True
    elif corruption == "entry_key":
        bad_key = "not-json"

    path = tmp_path / "layouts.json"
    path.write_text(
        json.dumps(
            {
                "key": "fingerprint",
                "layouts": {key: _layout_entry(), bad_key: entry},
            }
        )
    )
    assert layout_cache.load(path, "fingerprint") == {}


def test_load_and_save_refuse_cache_file_symlinks(tmp_path: Path) -> None:
    victim = tmp_path / "victim.json"
    victim.write_text('{"key":"old","layouts":{"safe":true}}')
    link = tmp_path / "layouts.json"
    try:
        link.symlink_to(victim)
    except OSError:
        pytest.skip("symlinks are unavailable")

    assert layout_cache.load(link, "old") == {}
    layout_cache.save(link, "new", {"unsafe": True})
    assert victim.read_text() == '{"key":"old","layouts":{"safe":true}}'
