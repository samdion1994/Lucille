"""lucille mock reading the shared ``lucille.toml`` project config.

Covers:
- ``[cobol.project]`` supplies the settings shared with every other
  language (copybook_path, seed); ``[mock]`` supplies and overrides this
  tool's own
- Paths anchored to the file that declared them, not to the cwd
- The nearest lucille.toml (or a pyproject.toml with ``[tool.lucille]``) wins
- The old cobol.yml and mockymock.toml are no longer read
- A malformed file, an unknown key or a bad ai_mode is an error naming it
- ``skills mode --set`` edits ``[mock]`` and keeps the other tables
"""

from __future__ import annotations

import pytest

from lucille.mock.project.ai_mode import resolve_mode, write_mode
from lucille.mock.project.config import (
    ConfigError,
    MockConfig,
    load_config,
)


def test_cobol_project_table_supplies_shared_settings(tmp_path):
    (tmp_path / "lucille.toml").write_text(
        """\
[cobol.project]
copybook_path = ["copybooks"]
seed = 7
"""
    )
    config = load_config(tmp_path)
    assert config.copybook_path == (str(tmp_path / "copybooks"),)
    assert config.seed == 7
    assert config.source == tmp_path / "lucille.toml"
    assert config.sources == (tmp_path / "lucille.toml",)


def test_mock_table_supplies_this_tools_own_settings(tmp_path):
    (tmp_path / "lucille.toml").write_text(
        """\
[mock]
test_root = "tests"
ai_mode = "hands-off"
"""
    )
    config = load_config(tmp_path)
    assert config.test_root == str(tmp_path / "tests")
    assert config.ai_mode == "hands-off"


def test_mock_table_overrides_the_project_section(tmp_path):
    # A project can share a seed for parsing and pin a different one for
    # test generation.
    (tmp_path / "lucille.toml").write_text(
        """\
[cobol.project]
seed = 1
copybook_path = ["shared"]

[mock]
seed = 2
"""
    )
    config = load_config(tmp_path)
    assert config.seed == 2
    # The key it did NOT override survives.
    assert config.copybook_path == (str(tmp_path / "shared"),)


def test_legacy_files_are_not_read(tmp_path):
    # cobol.yml and mockymock.toml were migrated, not read side by side:
    # `lucille config migrate` moves them into lucille.toml.
    (tmp_path / "cobol.yml").write_text("project:\n  seed: 1\n")
    (tmp_path / "mockymock.toml").write_text("seed = 2\n")
    assert load_config(tmp_path) == MockConfig()


def test_found_by_walking_up_and_anchored_to_the_file(tmp_path):
    (tmp_path / "lucille.toml").write_text(
        """\
[cobol.project]
copybook_path = ["copybooks"]

[mock]
test_root = "tests"
"""
    )
    nested = tmp_path / "src" / "deep"
    nested.mkdir(parents=True)
    config = load_config(nested)
    # Anchored to the config file, not to whatever cwd happens to be.
    assert config.copybook_path == (str(tmp_path / "copybooks"),)
    assert config.test_root == str(tmp_path / "tests")


def test_no_config_is_all_defaults(tmp_path):
    assert load_config(tmp_path) == MockConfig()


def test_pyproject_tool_lucille_table_is_read(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.lucille.cobol.project]\nseed = 1\n\n[tool.lucille.mock]\ntest_root = "t"\n'
    )
    config = load_config(tmp_path)
    assert config.seed == 1
    assert config.test_root == str(tmp_path / "t")
    assert config.source == tmp_path / "pyproject.toml"


def test_the_nearest_lucille_toml_wins_whole(tmp_path):
    # One file per project: a subproject's lucille.toml replaces the root one
    # rather than layering over it.
    (tmp_path / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["shared"]\n'
    )
    sub = tmp_path / "subproject"
    sub.mkdir()
    (sub / "lucille.toml").write_text("[mock]\nseed = 5\n")
    config = load_config(sub)
    assert config.copybook_path == ()
    assert config.seed == 5
    assert config.source == sub / "lucille.toml"


# -- rejections ---------------------------------------------------------------


def test_unknown_key_in_the_mockymock_section_is_rejected(tmp_path):
    (tmp_path / "lucille.toml").write_text("[mock]\ntimeout = 120\n")
    with pytest.raises(ConfigError, match="unknown key.*timeout"):
        load_config(tmp_path)


def test_bad_ai_mode_in_the_mockymock_section_is_rejected(tmp_path):
    (tmp_path / "lucille.toml").write_text('[mock]\nai_mode = "whatever"\n')
    with pytest.raises(ConfigError, match="ai_mode"):
        load_config(tmp_path)


def test_malformed_file_is_an_error_naming_it(tmp_path):
    (tmp_path / "lucille.toml").write_text("[cobol.project\nseed = 1\n")
    with pytest.raises(ConfigError) as exc_info:
        load_config(tmp_path)
    assert "lucille.toml" in str(exc_info.value)


def test_unknown_project_key_rejected_by_the_parsers_own_schema(tmp_path):
    # The `[cobol.project]` table is lucille.cobol's schema, validated there and
    # surfaced here rather than duplicated.
    (tmp_path / "lucille.toml").write_text('[cobol.project]\ncopybook-path = ["x"]\n')
    with pytest.raises(ConfigError, match="unknown key"):
        load_config(tmp_path)


# -- ai_mode round trip -------------------------------------------------------


def test_resolve_mode_reports_the_config_file_as_its_source(tmp_path):
    (tmp_path / "lucille.toml").write_text('[mock]\nai_mode = "hands-off"\n')
    resolved = resolve_mode(load_config(tmp_path))
    assert resolved.mode == "hands-off"
    assert resolved.source == tmp_path / "lucille.toml"


def test_write_mode_edits_the_mock_table_and_keeps_the_cobol_tables(tmp_path):
    (tmp_path / "lucille.toml").write_text(
        '[cobol.project]\nseed = 1\n\n[mock]\nai_mode = "guided"\n'
    )
    config = load_config(tmp_path)
    written = write_mode("hands-off", config, start_dir=tmp_path)
    assert written == tmp_path / "lucille.toml"
    text = written.read_text()
    assert 'ai_mode = "hands-off"' in text
    assert "[cobol.project]" in text
    assert load_config(tmp_path).seed == 1
