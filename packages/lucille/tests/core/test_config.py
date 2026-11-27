"""lucille.core.config, and the lucille.config name it used to have."""

import os
import sys
from pathlib import Path

import pytest

import lucille.config as old
from lucille.core import config


def test_old_name_reexports_core() -> None:
    for name in old.__all__:
        assert getattr(old, name) is getattr(config, name)
    # The old name is frozen: what core gained after the move is not added.
    added_since = {"migrate_command"}
    assert set(old.__all__) == (set(config.__all__) - added_since) | {"YamlReader"}


class TestResolve:
    @pytest.mark.parametrize(
        ("cli", "conf", "default", "expected"),
        [
            ("cli", "conf", "d", "cli"),
            (None, "conf", "d", "conf"),
            (None, None, "d", "d"),
            (0, 5, 9, 0),
            (None, "", "d", ""),
            (False, True, True, False),
        ],
    )
    def test_precedence(self, cli, conf, default, expected) -> None:
        assert config.resolve(cli, conf, default) == expected


class TestDiscovery:
    def test_nearest_wins_and_lucille_toml_beats_pyproject(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "lucille.toml").write_text("[jcl.lint]\nselect = ['A']\n")
        sub = tmp_path / "a" / "b"
        sub.mkdir(parents=True)
        (sub / "pyproject.toml").write_text("[tool.lucille.mock]\nseed = 1\n")
        (sub / "lucille.toml").write_text("[mock]\nseed = 2\n")
        found = config.load_config(sub)
        assert found is not None and found.path == sub / "lucille.toml"
        assert found.table("mock") == {"seed": 2}
        assert config.find_config(tmp_path / "a") == tmp_path / "lucille.toml"

    @pytest.mark.parametrize(
        "broken",
        [b"[project\nname='x'\n", b"[project]\nname = '\xff'\n"],
        ids=["not-toml", "not-utf8"],
    )
    def test_a_broken_pyproject_without_tool_lucille_is_walked_past(
        self, tmp_path: Path, broken: bytes
    ) -> None:
        # #375: someone else's broken pyproject.toml above the checkout is
        # not a config, so it must not fail discovery.
        (tmp_path / "pyproject.toml").write_bytes(broken)
        sub = tmp_path / "repo"
        sub.mkdir()
        assert config.find_config(sub) is None
        assert config.load_config(sub) is None

    def test_a_broken_pyproject_above_still_finds_the_config_further_up(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "lucille.toml").write_text("[mock]\nseed = 3\n")
        middle = tmp_path / "ws"
        (middle / "repo").mkdir(parents=True)
        (middle / "pyproject.toml").write_text("[project\n")
        assert config.find_config(middle / "repo") == tmp_path / "lucille.toml"

    @pytest.mark.parametrize(
        "text",
        [
            "[tool.lucille.cobol\nx = 1\n",
            '[ tool . "lucille" ]\nx = \n',
            "[tool]\nlucille.cobol.lint = {}\n[oops\n",
            "tool = { lucille = {} }\n[oops\n",
            "tool.lucille.seed = 1\n[oops\n",
        ],
        ids=["header", "spaced-quoted", "under-tool", "inline", "dotted"],
    )
    def test_a_broken_pyproject_meant_as_the_config_still_fails(
        self, tmp_path: Path, text: str
    ) -> None:
        (tmp_path / "pyproject.toml").write_text(text)
        with pytest.raises(config.ConfigError, match="not valid TOML"):
            config.find_config(tmp_path)

    def test_a_utf16_pyproject_meant_as_the_config_still_fails(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "pyproject.toml").write_bytes(
            "[tool.lucille]\nx = 1\n".encode("utf-16")
        )
        with pytest.raises(config.ConfigError):
            config.find_config(tmp_path)

    @pytest.mark.parametrize(
        "text",
        [
            "# configure via [tool.lucille] in each repo\n[project\n",
            "[tool.lucille-plugin]\nx = \n",
            'url = "https://x/tool.lucille"\n[oops\n',
            "[tool.black]\nlucille = 1\n[oops\n",
        ],
        ids=["comment", "longer-name", "string", "other-table"],
    )
    def test_a_mention_that_is_no_table_is_walked_past(
        self, tmp_path: Path, text: str
    ) -> None:
        (tmp_path / "pyproject.toml").write_text(text)
        assert config.find_config(tmp_path) is None

    @pytest.mark.skipif(
        sys.platform == "win32" or os.geteuid() == 0,
        reason="file modes do not stop root or Windows",
    )
    def test_an_unreadable_pyproject_still_fails(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("[tool.lucille.jcl.lint]\n")
        pyproject.chmod(0)
        try:
            with pytest.raises(config.ConfigError):
                config.find_config(tmp_path)
        finally:
            pyproject.chmod(0o644)

    def test_an_unreadable_pyproject_still_fails_when_open_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("[tool.lucille.jcl.lint]\n")

        def denied(self: Path) -> bytes:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(Path, "read_bytes", denied)
        with pytest.raises(config.ConfigError, match="Permission denied"):
            config.find_config(tmp_path)

    def test_pyproject_needs_the_tool_lucille_table(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text("[tool.other]\nx = 1\n")
        sub = tmp_path / "s"
        sub.mkdir()
        (sub / "pyproject.toml").write_text(
            "[tool.lucille.cobol.lint]\nfail_on = 'x'\n"
        )
        found = config.load_config(sub)
        assert found is not None
        assert found.table("cobol", "lint") == {"fail_on": "x"}
        assert found.table("jcl") is None

    def test_bad_shapes_name_the_file(self, tmp_path: Path) -> None:
        (tmp_path / "lucille.toml").write_text("jcl = 3\n")
        found = config.read_config(tmp_path / "lucille.toml")
        with pytest.raises(config.ConfigError, match=r"\[jcl\] must be a table"):
            found.table("jcl", "lint")
        (tmp_path / "pyproject.toml").write_text("[tool]\nlucille = 1\n")
        with pytest.raises(config.ConfigError, match=r"\[tool.lucille\]"):
            config.read_config(tmp_path / "pyproject.toml")
        (tmp_path / "bad.toml").write_text("= nope")
        with pytest.raises(config.ConfigError, match="not valid TOML"):
            config.read_config(tmp_path / "bad.toml")

    def test_legacy_hint(self, tmp_path: Path) -> None:
        (tmp_path / "cobol.yml").write_text("project: {}\n")
        assert "lucille config migrate" in (config.legacy_config_hint(tmp_path) or "")
        (tmp_path / "lucille.toml").write_text("")
        assert config.legacy_config_hint(tmp_path) is None


def test_dump_toml_round_trips() -> None:
    import tomllib

    data = {"a": 1, "b": {"c": ["x", True, 1.5], "d": {"e": 'q"\n\t\x01'}}}
    assert tomllib.loads(config.dump_toml(data)) == data
    with pytest.raises(config.ConfigError, match="cannot write"):
        config.dump_toml({"a": object()})


def test_dump_toml_quotes_non_ascii_keys_and_drops_none() -> None:
    import tomllib

    # #75: "é" is not a TOML bare key; TOML has no null.
    text = config.dump_toml({"é": 1, "a": None, "t": {"x": None, "l": [1, None]}})
    assert tomllib.loads(text) == {"é": 1, "t": {"l": [1]}}
    assert config.dump_toml({"t": {"i": {"k": None, "j": 2}}}) == "[t.i]\nj = 2\n"


def test_migrate_command_unwritable_value_is_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "cobol.yml").write_text("stub", encoding="utf-8")

    def read_yaml(text: str, where: str) -> dict:
        return {"project": {"when": object()}}

    argv = [str(tmp_path), "--dry-run"]
    assert (
        config.migrate_command(argv, "lucille config migrate", read_yaml=read_yaml) == 2
    )
    assert "cannot write" in capsys.readouterr().err


def test_migrate(tmp_path: Path) -> None:
    (tmp_path / "cobol.yml").write_text("ignored by the stub reader")
    (tmp_path / "pyproject.toml").write_text("[tool.jcl-parser.lint]\nselect = ['J']\n")
    (tmp_path / "mockymock.toml").write_text("seed = 7\n")

    def read_yaml(text: str, where: str) -> dict:
        return {"project": {"dialect": "x"}, "mockymock": {"seed": 1, "jobs": 2}}

    tables, sources = config.migrate(tmp_path, read_yaml)
    assert tables == {
        "cobol": {"project": {"dialect": "x"}},
        "mock": {"seed": 7, "jobs": 2},
        "jcl": {"lint": {"select": ["J"]}},
    }
    assert [s.name for s in sources] == [
        "cobol.yml",
        "pyproject.toml",
        "mockymock.toml",
    ]
