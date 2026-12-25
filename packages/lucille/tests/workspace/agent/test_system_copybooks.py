"""The bundled CICS stand-ins (DFHAID, DFHBMSCA) apply on the agent path.

The single-file CLI and the batch parser append the stand-in folder to any
copybook path; the agent's single-file parse and the workspace graph build
must do the same, so `COPY DFHAID.` expands the same way everywhere. Without
a copybook path at all the stand-in has nothing to complete: the COPY stays
unresolved, as the caveat says.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.core.discovery import SCAN_EXCLUDES_ENV
from lucille.workspace.agent import CobolTools, Workspace

PROGRAM = """      IDENTIFICATION DIVISION.
      PROGRAM-ID. CICSPROG.
      DATA DIVISION.
      WORKING-STORAGE SECTION.
      COPY DFHAID.
      01 WS-COMM.
         05 WS-INPUT PIC X(4).
      PROCEDURE DIVISION.
      MAINLINE.
          IF EIBAID = DFHENTER
             MOVE 'OKAY' TO WS-INPUT
          END-IF
          GOBACK.
"""


def test_workspace_program_files_honor_scan_exclusions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    keep = tmp_path / "keep.cbl"
    keep.write_text(PROGRAM, encoding="utf-8")
    (archive / "old.cbl").write_text(PROGRAM, encoding="utf-8")
    (tmp_path / "skip.cbl").write_text(PROGRAM, encoding="utf-8")
    monkeypatch.setenv(
        SCAN_EXCLUDES_ENV, json.dumps([str(archive), str(tmp_path / "skip.cbl")])
    )
    assert Workspace(tmp_path).program_files() == [keep]


def _program_with(tools: CobolTools) -> list[str]:
    brief = tools.program_brief("CICSPROG.cbl")
    return [caveat["detail"] for caveat in brief["caveats"]]


def test_a_cics_copybook_expands_on_the_agent_path(tmp_path: Path) -> None:
    (tmp_path / "CICSPROG.cbl").write_text(PROGRAM, encoding="utf-8")
    (tmp_path / "copybooks").mkdir()
    config = ProjectConfig(copybook_path=(str(tmp_path / "copybooks"),))
    tools = CobolTools(Workspace(tmp_path, config))
    details = _program_with(tools)
    assert not any("DFHAID" in detail for detail in details)


def test_without_any_path_the_copy_stays_unresolved(tmp_path: Path) -> None:
    (tmp_path / "CICSPROG.cbl").write_text(PROGRAM, encoding="utf-8")
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    details = _program_with(tools)
    assert any("DFHAID" in detail for detail in details)


def test_a_fifo_with_a_program_suffix_in_a_copybook_folder_is_not_opened(
    tmp_path: Path,
) -> None:
    # CodeRabbit on PR 154: X.cbl as a FIFO blocked the PROGRAM-ID sniff
    import os

    import pytest

    if not hasattr(os, "mkfifo"):
        pytest.skip("needs FIFOs")
    (tmp_path / "CICSPROG.cbl").write_text(PROGRAM, encoding="utf-8")
    (tmp_path / "copybooks").mkdir()
    os.mkfifo(tmp_path / "copybooks" / "X.cbl")
    config = ProjectConfig(copybook_path=(str(tmp_path / "copybooks"),))
    names = [p.name for p in Workspace(tmp_path, config).program_files()]
    assert names == ["CICSPROG.cbl"]
