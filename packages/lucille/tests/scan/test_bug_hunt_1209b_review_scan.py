"""CodeRabbit on PR 142: the scan points (assembler OPEN, PL/I values, DL/I
arguments, lint policy cache, copybook-origin lines, INTO alignment)."""

from __future__ import annotations

from pathlib import Path

from lucille.scan import asm, findings, ims_args, pl1, results


def test_an_open_option_without_parentheses_is_read() -> None:
    assert asm._open_uses("(OUTDCB,OUTPUT)") == [("OUTDCB", ("W",))]
    assert asm._open_uses("(A,(INPUT),B,OUTPUT)") == [("A", ("R",)), ("B", ("W",))]


def test_an_io_area_init_is_no_segment() -> None:
    # PLITDLI: count, function (unknown here), PCB, I/O area, SSA
    assert ims_args.read_call(
        "PLITDLI", ["FOUR", None, "PCB", "CUSTOMER DATA", "CUSTSEG "]
    ) == (None, ["CUSTSEG"])
    # a qualified SSA is still found when the order is not certain
    assert ims_args.read_call("PLITDLI", ["3", None, None, "SEGA (K = 1)"]) == (
        None,
        ["SEGA"],
    )


def test_a_pl1_variable_assigned_from_another_has_no_known_value() -> None:
    values = pl1._initial_values("FC = 'GU'; FC = NEXTFC;")
    assert pl1._OVERWRITTEN in values["FC"]
    assert pl1._initial_values("FC = 'GU';")["FC"] == ["GU"]


def test_package_exports_ignore_do_and_end_in_strings() -> None:
    code = (
        "PK: PACKAGE;\n"
        " P1: PROC; X = 'END'; END P1;\n"
        " P2: PROC; Y = 'DO'; END P2;\n"
        "END PK;\n"
    )
    assert pl1._package_exports(code, None) == ["P1", "P2"]


def test_the_lint_policy_follows_an_edited_config(tmp_path: Path) -> None:
    config = tmp_path / "lucille.toml"
    config.write_text("[cobol.lint]\ndisable = []\n", "utf-8")
    first = findings._lint_policy(str(tmp_path))
    config.write_text('[cobol.lint]\ndisable = ["W001", "W002"]\n', "utf-8")
    assert findings._lint_policy(str(tmp_path)) != first


def test_a_copybook_statement_has_no_program_line() -> None:
    edge = {"line": 40, "origin": {"file": "copy/CPY.cpy", "line": 3}}
    assert results._origin_line(edge, "cbl/PROG.cbl") is None
    own = {"line": 40, "origin": {"file": "cbl/PROG.cbl", "line": 12}}
    assert results._origin_line(own, "cbl/PROG.cbl") == 12


def test_an_uncounted_call_with_an_unknown_function_keeps_its_ssa() -> None:
    # round 3: CALL ASMTDLI,(FC,PCB,AREA,SSA) with FC unknown
    assert ims_args.read_call("ASMTDLI", [None, None, None, "CUSTSEG"]) == (
        None,
        ["CUSTSEG"],
    )


def test_a_copybook_with_the_programs_file_name_is_another_file() -> None:
    edge = {"line": 40, "origin": {"file": "copy/COMMON.cbl", "line": 3}}
    assert results._origin_line(edge, "cbl/COMMON.cbl") is None
    bare = {"line": 40, "origin": {"file": "COMMON.cbl", "line": 7}}
    assert results._origin_line(bare, "cbl/COMMON.cbl") == 7


def test_the_lint_policy_follows_pyproject(tmp_path: Path) -> None:
    config = tmp_path / "pyproject.toml"
    config.write_text("[tool.lucille.cobol.lint]\ndisable = []\n", "utf-8")
    first = findings._config_stamp(str(tmp_path))
    config.write_text('[tool.lucille.cobol.lint]\ndisable = ["W001"]\n', "utf-8")
    assert findings._config_stamp(str(tmp_path)) != first
