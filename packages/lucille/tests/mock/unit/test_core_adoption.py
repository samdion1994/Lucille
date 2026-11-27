"""lucille mock uses lucille.core's shared helpers instead of its own copies."""

from __future__ import annotations

from pathlib import Path

import lucille.core.config
from lucille.mock.jobstream.runner import index_sources
from lucille.mock.project import config as mock_config


def _program(path: Path, program_id: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"       IDENTIFICATION DIVISION.\n       PROGRAM-ID. {program_id}.\n",
        encoding="utf-8",
    )
    return path


def test_config_error_and_resolve_are_core_s():
    assert mock_config.ConfigError is lucille.core.config.ConfigError
    assert mock_config.resolve is lucille.core.config.resolve


def test_index_sources_walks_cobol_sources_and_skips_hidden_folders(tmp_path):
    src = tmp_path / "src"
    first = _program(src / "PAYA.cbl", "PAYA")
    nested = _program(src / "batch" / "PAYB.CBL", "PAYBID")
    _program(src / ".cache" / "PAYC.cbl", "PAYC")
    (src / "notes.txt").write_text("PROGRAM-ID. NOTES.\n", encoding="utf-8")

    index = index_sources([src])

    assert index == {"PAYA": first, "PAYB": nested, "PAYBID": nested}


def test_index_sources_earlier_folder_wins_and_takes_a_single_file(tmp_path):
    early = _program(tmp_path / "a" / "PAY.cbl", "PAY")
    _program(tmp_path / "b" / "PAY.cbl", "PAY")
    single = _program(tmp_path / "c" / "ONE.cob", "ONE")
    not_cobol = tmp_path / "c" / "ONE.txt"
    not_cobol.write_text("x", encoding="utf-8")

    index = index_sources([tmp_path / "a", tmp_path / "b", single, not_cobol])

    assert index["PAY"] == early
    assert index["ONE"] == single
    assert set(index) == {"PAY", "ONE"}
