def test_cobolparser_is_importable_and_parses():
    from lucille.cobol import parse_cobol

    result = parse_cobol("IDENTIFICATION DIVISION.\nPROGRAM-ID. X.\n", filename="x.cbl")
    assert result.ast is not None


def test_mockymock_has_a_version():
    import tomllib
    from pathlib import Path

    import lucille.mock

    pyproject = tomllib.loads(
        (Path(__file__).parents[3] / "pyproject.toml").read_text()
    )
    assert lucille.mock.__version__ == pyproject["project"]["version"]


def test_uv_lock_records_the_pyproject_version():
    # release-please bumps pyproject.toml; uv.lock must follow (its
    # extra-files entry), or `uv sync --locked` fails every CI job after
    # the release (0.17.0 shipped with uv.lock still at 0.16.1).
    import tomllib
    from pathlib import Path

    package = Path(__file__).parents[3]
    pyproject = tomllib.loads((package / "pyproject.toml").read_text())
    lock = tomllib.loads((package.parents[1] / "uv.lock").read_text(encoding="utf-8"))
    (locked,) = [p["version"] for p in lock["package"] if p["name"] == "lucille"]
    assert locked == pyproject["project"]["version"]
