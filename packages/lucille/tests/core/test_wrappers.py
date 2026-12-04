"""``[wrappers]`` in lucille.toml: the shape, its defaults and its errors."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.core.config import ConfigError
from lucille.core.wrappers import Wrapper, load_wrappers


def _load(tmp_path: Path, text: str) -> dict[str, Wrapper]:
    (tmp_path / "lucille.toml").write_text(text, encoding="utf-8")
    return load_wrappers(tmp_path)


def test_no_config_and_no_table_declare_nothing(tmp_path: Path) -> None:
    assert load_wrappers(tmp_path) == {}
    assert _load(tmp_path, "[cobol.project]\n") == {}


def test_wraps_alone_reads_cbltdli_order(tmp_path: Path) -> None:
    found = _load(tmp_path, '[wrappers.dbio]\nwraps = "dli"\n')
    assert found == {"DBIO": Wrapper("DBIO", "dli", 1, 2, 3, 4)}
    assert found["DBIO"].system_type == "IMS"


def test_stated_positions_are_the_only_ones_read(tmp_path: Path) -> None:
    found = _load(
        tmp_path,
        '[wrappers.DBACCESS]\nwraps = "dli"\nfunction_arg = 2\npcb_arg = 1\n'
        "ssa_arg = 4\n",
    )
    assert found["DBACCESS"] == Wrapper("DBACCESS", "dli", 2, 1, None, 4)


def test_fixed_function_and_segments(tmp_path: Path) -> None:
    found = _load(
        tmp_path,
        '[wrappers.GETCUST]\nwraps = "dli"\nfunction = "gu"\nsegments = ["customer"]\n',
    )
    assert found["GETCUST"] == Wrapper("GETCUST", function="GU", segments=("CUSTOMER",))


def test_pyproject_table(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.lucille.wrappers.DBIO]\nwraps = "dli"\n', encoding="utf-8"
    )
    assert set(load_wrappers(tmp_path)) == {"DBIO"}


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("", "wraps must be one of 'dli'"),
        ('wraps = "vsam"', "wraps must be one of 'dli'"),
        ('wraps = "dli"\nfuncton_arg = 1', "unknown key 'functon_arg'"),
        ('wraps = "dli"\nfunction_arg = 0', "function_arg must be a CALL argument"),
        ('wraps = "dli"\npcb_arg = true', "pcb_arg must be a CALL argument"),
        ('wraps = "dli"\nfunction_arg = 1\npcb_arg = 1', "same argument"),
        ('wraps = "dli"\nfunction_arg = 2\nssa_arg = 2', "same argument"),
        ('wraps = "dli"\nfunction = "GU"\nfunction_arg = 1', "not both"),
        ('wraps = "dli"\nsegments = ["A"]\nssa_arg = 2', "not both"),
        ('wraps = "dli"\nsegments = ["TOOLONGNAME"]', "is not a segment name"),
        ('wraps = "dli"\nsegments = 3', "list of segment names"),
        ('wraps = "dli"\nfunction = 7', "function must be a function code"),
    ],
)
def test_bad_tables_name_the_file_and_table(
    tmp_path: Path, body: str, message: str
) -> None:
    with pytest.raises(ConfigError) as caught:
        _load(tmp_path, f"[wrappers.DBIO]\n{body}\n")
    assert "[wrappers.DBIO]" in str(caught.value)
    assert "lucille.toml" in str(caught.value)
    assert message in str(caught.value)


def test_a_wrapper_that_is_not_a_table(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="must be a table"):
        _load(tmp_path, '[wrappers]\nDBIO = "dli"\n')


def test_a_name_that_is_no_program(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="is not a program name"):
        _load(tmp_path, '[wrappers."DB IO"]\nwraps = "dli"\n')


def test_one_program_declared_in_two_cases(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="declared twice"):
        _load(
            tmp_path,
            '[wrappers.dbio]\nwraps = "dli"\n[wrappers.DBIO]\nwraps = "dli"\n',
        )


def test_ssa_arguments_skip_the_other_arguments() -> None:
    """`ssa_arg` is "this argument and every later one", less the ones
    another key names (issue 90)."""
    first = Wrapper("READSEG", function_arg=2, pcb_arg=3, io_area_arg=4, ssa_arg=1)
    assert first.ssa_arguments(["CUST-SSA", "WS-GU", "DB-PCB", "IO-AREA"]) == [
        "CUST-SSA"
    ]
    assert first.ssa_arguments(["A-SSA", "WS-GU", "DB-PCB", "IO-AREA", "B-SSA"]) == [
        "A-SSA",
        "B-SSA",
    ]
    last = Wrapper("DBIO", function_arg=1, pcb_arg=2, io_area_arg=3, ssa_arg=4)
    assert last.ssa_arguments(["F", "P", "IO", "S1", "S2"]) == ["S1", "S2"]
    assert Wrapper("X", function_arg=1).ssa_arguments(["F", "P"]) == []
