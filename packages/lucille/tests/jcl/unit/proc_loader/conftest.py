"""Fixtures shared by the procedure loader tests."""

import pytest


@pytest.fixture
def base(tmp_path):
    lib = tmp_path / "SYS1.PROCLIB"
    lib.mkdir()
    (lib / "MYPROC.jcl").write_text("//MYPROC PROC\n//PS1 EXEC PGM=MYPGM\n// PEND\n")
    user = tmp_path / "USER.PROCLIB"
    user.mkdir()
    (user / "MYPROC.jcl").write_text("//MYPROC PROC\n//PS1 EXEC PGM=USERPGM\n")
    return tmp_path
