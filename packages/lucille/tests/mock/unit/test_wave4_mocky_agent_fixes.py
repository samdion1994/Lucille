"""Regression tests for Wave-4 MockyTools config containment and NUL-byte guards."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.mock.agent import MockyToolError, MockyTools

_SIMPLE_COBOL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. DEMOPRG.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  CUST-BAL PIC 9(7)V99 VALUE 0.\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           MOVE 100 TO CUST-BAL.\n"
    "           STOP RUN.\n"
)


class TestMockyToolsWave4Guards:
    """Validate workspace config paths and NUL bytes before spawning lu mock."""

    @pytest.mark.parametrize(
        "toml_body",
        [
            '[mock]\ntest_root = "{outside}"\n',
            '[mock]\nsource_root = "{outside}"\n',
            '[mock]\ncopybook_path = ["{outside}"]\n',
            '[mock.copybook_aliases]\nSECRET = "{outside}/SECRET.cpy"\n',
            '[mock.profiles.p1]\ncut = "{outside}/p1.cut"\n',
            '[cobol.project]\ncopybook_path = ["{outside}"]\n',
            '[preprocess]\nmodules = ["{outside}/evil.py"]\n',
        ],
    )
    def test_root_config_outside_paths_rejected(
        self, tmp_path: Path, toml_body: str
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "DEMOPRG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")
        (ws / "lucille.toml").write_text(
            toml_body.format(outside=outside.as_posix()),
            encoding="utf-8",
        )
        mt = MockyTools(ws)
        with pytest.raises(MockyToolError, match="outside"):
            mt.generate_tests("DEMOPRG.cbl")

    def test_subdir_config_outside_test_root_rejected(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        outside_tests = outside / "escaped_tests"
        ws = tmp_path / "ws"
        sub = ws / "sub"
        sub.mkdir(parents=True)
        (sub / "DEMOPRG.cbl").write_text(_SIMPLE_COBOL, encoding="utf-8")
        (sub / "lucille.toml").write_text(
            f'[mock]\ntest_root = "{outside_tests.as_posix()}"\n',
            encoding="utf-8",
        )
        mt = MockyTools(ws)
        with pytest.raises(MockyToolError, match="outside"):
            mt.generate_tests("sub/DEMOPRG.cbl")
        assert not outside_tests.exists()

    def test_nul_byte_in_path_raises_mocky_tool_error(self, tmp_path: Path) -> None:
        mt = MockyTools(tmp_path)
        with pytest.raises(MockyToolError, match="cannot resolve"):
            mt._path("bad\x00name.cbl")
