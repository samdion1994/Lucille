"""Tests for `lucille.cobol.config.project`: the lucille.toml schema and discovery.

Covers:
- Upward discovery from a subdirectory, `lucille.toml` beating a
  `pyproject.toml` in the same directory, and "found nothing" being an
  all-default config rather than an error
- Paths resolved against the config file's own directory, not the cwd -- a
  run from a subdirectory must search the same copybook libraries as one
  from the project root
- Every recognized key, in both the shapes it accepts (`define` as a mapping
  or as a SYMBOL=VALUE list; a single string where a list is allowed)
- Unknown keys, bad types and out-of-range enum values are REJECTED naming
  the file and the key, never silently ignored
- The `[cobol.analyzer]` section passes through unvalidated, so this package
  never has to know the VS Code extension's schema; `[mock]` is not read here
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.config import (
    ConfigError,
    ProjectConfig,
    find_config_file,
    load_project_config,
    resolve,
)

FULL = """\
[cobol]
version = 1

[cobol.project]
copybook_path = ["copybooks", "shared/copybooks"]
callee_path = "src/subprograms"
source_format = "fixed"
dialect = "ibm-enterprise"
error_recovery = "fail-fast"
seed = 42
extensions = [".cbl", ".cob"]
define = { DEBUG = "TRUE" }

[cobol.data]
charset = "ebcdic"
endian = "big"
record_format = "variable"
record_separator = "newline"
rows = 25

[cobol.lint]
rules = ["dead-code", "unused-variables"]
min_severity = "warning"
fail_on = "error"

[cobol.analyzer]
anything_at_all = 1

[mock]
test_root = "tests"
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "lucille.toml").write_text(FULL)
    (tmp_path / "src" / "deep").mkdir(parents=True)
    return tmp_path


# -- discovery ----------------------------------------------------------------


def test_no_config_anywhere_is_all_defaults_not_an_error(tmp_path):
    config = load_project_config(tmp_path)
    assert config == ProjectConfig()
    assert config.source is None
    assert config.copybook_path == ()


def test_found_by_walking_up_from_a_subdirectory(project):
    config = load_project_config(project / "src" / "deep")
    assert config.source == project / "lucille.toml"


def test_lucille_toml_beats_pyproject_in_the_same_directory(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.lucille.cobol.project]\nseed = 1\n")
    (tmp_path / "lucille.toml").write_text("[cobol.project]\nseed = 2\n")
    assert load_project_config(tmp_path).seed == 2


def test_pyproject_tool_lucille_table_is_found(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.lucille.cobol.project]\nseed = 1\n")
    config = load_project_config(tmp_path)
    assert config.seed == 1
    assert config.source == tmp_path / "pyproject.toml"


def test_pyproject_without_the_table_is_passed_over(tmp_path):
    (tmp_path / "lucille.toml").write_text("[cobol.project]\nseed = 3\n")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "pyproject.toml").write_text('[project]\nname = "x"\n')
    assert load_project_config(sub).seed == 3


def test_an_old_cobol_yml_is_not_read(tmp_path):
    (tmp_path / "cobol.yml").write_text("project:\n  seed: 1\n")
    assert load_project_config(tmp_path) == ProjectConfig()
    with pytest.raises(ConfigError, match="lucille config migrate"):
        load_project_config(path=tmp_path / "cobol.yml")


def test_find_config_file_returns_none_when_nothing_found(tmp_path):
    assert find_config_file(tmp_path) is None


def test_explicit_path_skips_the_search(tmp_path):
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    (elsewhere / "lucille.toml").write_text("[cobol.project]\nseed = 9\n")
    (tmp_path / "lucille.toml").write_text("[cobol.project]\nseed = 1\n")
    config = load_project_config(tmp_path, path=elsewhere / "lucille.toml")
    assert config.seed == 9


def test_explicit_path_that_does_not_exist_is_an_error(tmp_path):
    # A search finding nothing is fine; a file the user named and that is
    # not there is a typo they need told about.
    with pytest.raises(ConfigError, match="config file not found"):
        load_project_config(path=tmp_path / "nope.yml")


# -- the schema ---------------------------------------------------------------


def test_every_recognized_key_is_read(project):
    config = load_project_config(project)
    assert config.version == 1
    assert config.copybook_path == (
        str(project / "copybooks"),
        str(project / "shared" / "copybooks"),
    )
    assert config.callee_path == (str(project / "src" / "subprograms"),)
    assert config.source_format == "fixed"
    assert config.dialect == "ibm-enterprise"
    assert config.error_recovery == "fail-fast"
    assert config.seed == 42
    assert config.extensions == (".cbl", ".cob")
    assert config.data.charset == "ebcdic"
    assert config.data.endian == "big"
    assert config.data.record_format == "variable"
    assert config.data.record_separator == "newline"
    assert config.data.rows == 25
    assert config.lint.rules == ("dead-code", "unused-variables")
    assert config.lint.min_severity == "warning"
    assert config.lint.fail_on == "error"


def test_copybook_paths_anchored_to_the_config_file_not_the_cwd(project):
    # Loaded from two different directories, the same absolute paths.
    from_root = load_project_config(project)
    from_deep = load_project_config(project / "src" / "deep")
    assert from_root.copybook_path == from_deep.copybook_path


def test_absolute_copybook_path_passes_through(tmp_path):
    absolute = tmp_path / "elsewhere"
    (tmp_path / "lucille.toml").write_text(
        f'[cobol.project]\ncopybook_path = "{absolute.as_posix()}"\n'
    )
    assert load_project_config(tmp_path).copybook_path == (str(absolute),)


def test_single_string_accepted_where_a_list_is(tmp_path):
    (tmp_path / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = "copybooks"\n'
    )
    assert load_project_config(tmp_path).copybook_path == (str(tmp_path / "copybooks"),)


def test_define_mapping_normalized_to_symbol_equals_value(project):
    assert load_project_config(project).define == ("DEBUG=TRUE",)


def test_define_accepts_the_flag_spelling_as_a_list(tmp_path):
    (tmp_path / "lucille.toml").write_text(
        '[cobol.project]\ndefine = ["DEBUG=TRUE", "TRACE"]\n'
    )
    assert load_project_config(tmp_path).define == ("DEBUG=TRUE", "TRACE")


def test_define_boolean_value_rendered_as_cobol_truth(tmp_path):
    (tmp_path / "lucille.toml").write_text("[cobol.project.define]\nDEBUG = true\n")
    assert load_project_config(tmp_path).define == ("DEBUG=TRUE",)


@pytest.mark.parametrize(
    ("value", "shape"),
    [('["a", "b"]', "list"), ("{ x = 1 }", "mapping")],
)
def test_define_collection_value_rejected_not_stringified(tmp_path, value, shape):
    # Used to become `--define "DEBUG=['a', 'b']"` -- Python's repr of the
    # list, handed to the preprocessor as the symbol's value.
    (tmp_path / "lucille.toml").write_text(f"[cobol.project.define]\nDEBUG = {value}\n")
    with pytest.raises(ConfigError, match=f"project.define.DEBUG.*not a {shape}"):
        load_project_config(tmp_path)


def test_empty_file_is_a_config_with_a_source_and_no_settings(tmp_path):
    (tmp_path / "lucille.toml").write_text("[cobol]\n")
    config = load_project_config(tmp_path)
    assert config.source == tmp_path / "lucille.toml"
    assert config.copybook_path == ()


def test_tool_sections_pass_through_unvalidated(project):
    config = load_project_config(project)
    assert config.tool_section("analyzer") == {"anything_at_all": 1}
    # An absent section reads as empty rather than raising, so a tool can
    # ask for its own section unconditionally.
    assert config.tool_section("other") == {}


# -- rejections ---------------------------------------------------------------


def test_unknown_top_level_key_rejected(tmp_path):
    (tmp_path / "lucille.toml").write_text("[cobol.projects]\nseed = 1\n")
    with pytest.raises(ConfigError, match="unknown key.*projects"):
        load_project_config(tmp_path)


def test_unknown_project_key_rejected_naming_the_section(tmp_path):
    # The hyphenated spelling is the likely typo, since every CLI flag uses
    # one; silently ignoring it would leave the user with a config they
    # believe is in effect and isn't.
    (tmp_path / "lucille.toml").write_text('[cobol.project]\ncopybook-path = ["x"]\n')
    with pytest.raises(ConfigError, match="unknown key.*'project'.*copybook-path"):
        load_project_config(tmp_path)


def test_unknown_data_key_rejected(tmp_path):
    (tmp_path / "lucille.toml").write_text('[cobol.data]\ncharsets = "ascii"\n')
    with pytest.raises(ConfigError, match="unknown key.*'data'"):
        load_project_config(tmp_path)


@pytest.mark.parametrize(
    "text,message",
    [
        ('[cobol.project]\nsource_format = "fixed-ish"\n', "source_format"),
        ('[cobol.project]\ndialect = "micro-focus"\n', "dialect"),
        ('[cobol.project]\nerror_recovery = "keep-going"\n', "error_recovery"),
        ('[cobol.data]\ncharset = "utf8"\n', "charset"),
        ('[cobol.data]\nendian = "middle"\n', "endian"),
        ('[cobol.data]\nrecord_format = "spanned"\n', "record_format"),
        ('[cobol.data]\nrecord_separator = "crlf"\n', "record_separator"),
        ('[cobol.lint]\nmin_severity = "critical"\n', "min_severity"),
        ('[cobol.lint]\nfail_on = "sometimes"\n', "fail_on"),
    ],
)
def test_out_of_range_enum_values_rejected(tmp_path, text, message):
    (tmp_path / "lucille.toml").write_text(text)
    with pytest.raises(ConfigError, match=message):
        load_project_config(tmp_path)


def test_unknown_lint_rule_rejected_listing_the_real_ones(tmp_path):
    (tmp_path / "lucille.toml").write_text('[cobol.lint]\nrules = ["dead-cod"]\n')
    with pytest.raises(ConfigError, match="unknown lint rule.*dead-cod"):
        load_project_config(tmp_path)


def test_boolean_seed_rejected(tmp_path):
    # bool is an int subclass; `seed: true` is a mistake, not seed 1.
    (tmp_path / "lucille.toml").write_text("[cobol.project]\nseed = true\n")
    with pytest.raises(ConfigError, match="seed.*must be an integer"):
        load_project_config(tmp_path)


def test_non_integer_rows_rejected(tmp_path):
    (tmp_path / "lucille.toml").write_text('[cobol.data]\nrows = "many"\n')
    with pytest.raises(ConfigError, match="rows.*must be an integer"):
        load_project_config(tmp_path)


def test_copybook_path_of_wrong_type_rejected(tmp_path):
    (tmp_path / "lucille.toml").write_text("[cobol.project]\ncopybook_path = 7\n")
    with pytest.raises(ConfigError, match="copybook_path.*string or a list"):
        load_project_config(tmp_path)


def test_section_that_is_not_a_mapping_rejected(tmp_path):
    (tmp_path / "lucille.toml").write_text('[cobol]\nproject = ["a", "b"]\n')
    with pytest.raises(ConfigError, match="'project' must be a mapping"):
        load_project_config(tmp_path)


def test_future_schema_version_rejected_with_an_upgrade_hint(tmp_path):
    # Better to refuse than to read a v2 file under v1 rules and act on a
    # partial understanding of it.
    (tmp_path / "lucille.toml").write_text("[cobol]\nversion = 99\n")
    with pytest.raises(ConfigError, match="unsupported config version 99"):
        load_project_config(tmp_path)


def test_malformed_toml_reported_as_a_config_error_naming_the_file(tmp_path):
    (tmp_path / "lucille.toml").write_text("[cobol.project]\nseed = \n")
    with pytest.raises(ConfigError, match=r"lucille\.toml: not valid TOML"):
        load_project_config(tmp_path)


def test_non_utf8_file_rejected(tmp_path):
    (tmp_path / "lucille.toml").write_bytes(b'[cobol.project]\nseed = "\xff\xfe"\n')
    with pytest.raises(ConfigError, match="not (valid TOML|UTF-8)"):
        load_project_config(tmp_path)


# -- the precedence helper ----------------------------------------------------


def test_resolve_prefers_cli_then_config_then_default():
    assert resolve("cli", "config", "default") == "cli"
    assert resolve(None, "config", "default") == "config"
    assert resolve(None, None, "default") == "default"
    assert resolve(None, None) is None


# -- ~ / $VAR expansion and missing directories (#550) -------------------------


def test_tilde_in_a_path_entry_is_the_home_directory(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "cpy").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # what Windows' expanduser reads
    (tmp_path / "lucille.toml").write_text('[cobol.project]\ncopybook_path = "~/cpy"\n')

    config = load_project_config(tmp_path)

    assert config.copybook_path == (str(home / "cpy"),)
    assert config.missing_directories() == []


def test_environment_variables_in_a_path_entry_are_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOP_CPY", str(tmp_path / "shop"))
    (tmp_path / "lucille.toml").write_text(
        """\
[cobol.project]
copybook_path = ["$SHOP_CPY/a", "${SHOP_CPY}/b"]
callee_path = "$SHOP_CPY/calls"
"""
    )

    config = load_project_config(tmp_path)

    assert config.copybook_path == (
        str(tmp_path / "shop" / "a"),
        str(tmp_path / "shop" / "b"),
    )
    assert config.callee_path == (str(tmp_path / "shop" / "calls"),)


def test_missing_directories_names_each_entry_that_is_not_one(tmp_path):
    (tmp_path / "there").mkdir()
    (tmp_path / "lucille.toml").write_text(
        """\
[cobol.project]
copybook_path = ["there", "nowhere"]
callee_path = "gone"
"""
    )

    config = load_project_config(tmp_path)

    assert config.missing_directories() == [
        ("project.copybook_path", str(tmp_path / "nowhere")),
        ("project.callee_path", str(tmp_path / "gone")),
    ]
