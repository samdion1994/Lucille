"""#60: the Nuitka binary carries every package data file, from one
generated list rather than a hand-kept one."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

PACKAGE = Path(__file__).resolve().parents[2]
SRC = PACKAGE / "src"


def _module():
    spec = importlib.util.spec_from_file_location(
        "data_files", PACKAGE / "packaging" / "data_files.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_data_file_has_a_flag() -> None:
    flags = _module().flags(SRC)
    covered = {flag.split("=", 1)[1].rsplit("=", 1)[0] for flag in flags}
    expected = {
        p.relative_to(PACKAGE).as_posix()
        for p in SRC.joinpath("lucille").rglob("*")
        if p.is_file()
        and "__pycache__" not in p.parts
        and (
            "LICENSE" in p.name.upper()
            or (p.suffix not in {".py", ".pyc", ".pyi", ".md"} and p.name != "py.typed")
        )
    }
    assert covered == expected
    # Every vendored license ships with the code it covers (#338).
    licenses = {
        p.relative_to(PACKAGE).as_posix()
        for p in SRC.joinpath("lucille").rglob("*LICENSE*")
        if p.is_file()
    }
    assert licenses <= covered
    assert any(p.endswith("vendor/elkjs-LICENSE.md") for p in licenses)
    # The two folders the hand-kept list missed.
    assert any("cobol/preprocess/system_copybooks/DFHAID.cpy" in f for f in flags)
    assert any("mock/copybooks/system/DFHAID.cpy" in f for f in flags)


def test_targets_are_the_package_paths() -> None:
    for flag in _module().flags(SRC):
        source, target = flag.removeprefix("--include-data-files=").split("=")
        assert source == "src/" + target


def test_the_build_script_takes_the_generated_flags() -> None:
    script = (PACKAGE / "scripts" / "build_executable.sh").read_text("utf-8")
    assert "python packaging/data_files.py" in script
    assert '"${DATA_FLAGS[@]}"' in script
    # No hand-kept src/lucille data flags left to go stale.
    assert "--include-data-files=src/" not in script
    assert "--include-data-dir=src/" not in script


def test_main_prints_the_flags(capsys, monkeypatch) -> None:
    monkeypatch.chdir(PACKAGE)
    assert _module().main() == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == _module().flags(Path("src"))
