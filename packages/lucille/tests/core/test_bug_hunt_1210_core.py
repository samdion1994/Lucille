"""Regression tests for 2026-12-10 bug hunt in ``lucille.core``."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.core import cli_flags, config, hook_budget, isolated, paths, state, workdir
from lucille.core._legacy_yaml import YamlError, parse_yaml
from lucille.core.output.sarif import SarifResult, sarif_log
from lucille.core.source_io import DETECT_PREFIX_BYTES, detect_encoding


def _make_symlink_loop(tmp_path: Path) -> Path:
    a = tmp_path / "loop_a"
    b = tmp_path / "loop_b"
    try:
        a.symlink_to(b)
        b.symlink_to(a)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    return a


class TestConfigFixes:
    @pytest.mark.parametrize(
        "yaml_text",
        [
            "project: bad\n",
            "project: 123\n",
            "project: [a, b]\n",
            "mockymock: bad\n",
        ],
    )
    def test_migrate_rejects_non_mapping_sections_as_config_error(
        self,
        tmp_path: Path,
        yaml_text: str,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (tmp_path / "cobol.yml").write_text(yaml_text, encoding="utf-8")
        with pytest.raises(config.ConfigError):
            config.migrate(tmp_path)
        assert config.migrate_command([str(tmp_path), "--dry-run"]) == 2
        assert "error:" in capsys.readouterr().err

    def test_migrate_command_refuses_dangling_symlink_target(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (tmp_path / "cobol.yml").write_text(
            "lint:\n  fail_on: error\n", encoding="utf-8"
        )
        outside = tmp_path / "outside.toml"
        target = tmp_path / "lucille.toml"
        try:
            target.symlink_to(outside)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not permitted here")
        assert config.migrate_command([str(tmp_path)]) == 2
        assert "already exists" in capsys.readouterr().err
        assert not outside.exists()

    def test_migrate_command_handles_write_oserror(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (tmp_path / "cobol.yml").write_text(
            "lint:\n  fail_on: error\n", encoding="utf-8"
        )

        def fail_write(self: Path, *args: Any, **kwargs: Any) -> int:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(Path, "write_text", fail_write)
        assert config.migrate_command([str(tmp_path)]) == 2
        assert "error:" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "text",
        [
            "[tool.'lucille']\nx = \n",
            "['tool'.'lucille']\nx = \n",
            "[[tool.lucille.wrappers]]\nx = \n",
            "tool.'lucille'.seed = 1\n[oops\n",
            "['tool']\n'lucille' = {}\n[oops\n",
        ],
        ids=[
            "single-quoted",
            "both-single-quoted",
            "array-table",
            "dotted-sq",
            "under-sq-tool",
        ],
    )
    def test_meant_as_lucille_recognizes_single_quoted_keys_and_array_of_tables(
        self, tmp_path: Path, text: str
    ) -> None:
        (tmp_path / "pyproject.toml").write_text(text, encoding="utf-8")
        with pytest.raises(config.ConfigError, match="not valid TOML"):
            config.find_config(tmp_path)

    @pytest.mark.parametrize(
        "text",
        [
            "description = '''\n[tool.'lucille']\n'''\n[oops\n",
            'description = """\n[tool.lucille]\n"""\n[oops\n',
            'description = """\n[tool.lucille]\n\\"""\n[tool.lucille.mock]\n"""\n[oops\n',
            "[tool]\ndesc = '''\nlucille = 1\n'''\n[oops\n",
            "description = '''\n[tool.lucille]\n",
        ],
        ids=[
            "ml-literal-header",
            "ml-basic-header",
            "ml-basic-escaped-quotes",
            "ml-literal-under-tool",
            "ml-unclosed",
        ],
    )
    def test_meant_as_lucille_ignores_headers_inside_multiline_strings(
        self, tmp_path: Path, text: str
    ) -> None:
        (tmp_path / "pyproject.toml").write_text(text, encoding="utf-8")
        assert config.find_config(tmp_path) is None

    @pytest.mark.parametrize(
        "text",
        [
            "# comment mentioning '''\n[tool.'lucille']\nx = \n",
            "note = \"contains '''\"\n[tool.lucille]\nx = \n",
            'note = \'contains """\'\n[[tool.lucille.wrappers]]\nx = \n',
        ],
        ids=["comment-quotes", "dq-string-quotes", "sq-string-quotes"],
    )
    def test_meant_as_lucille_ignores_triple_quotes_in_comments_and_single_line_strings(
        self, tmp_path: Path, text: str
    ) -> None:
        (tmp_path / "pyproject.toml").write_text(text, encoding="utf-8")
        with pytest.raises(config.ConfigError, match="not valid TOML"):
            config.find_config(tmp_path)


class TestLegacyYamlFixes:
    @pytest.mark.parametrize("escape", [r"\uD800", r"\uDFFF", r"\U0000DC00"])
    def test_rejects_utf16_surrogate_escapes(self, escape: str) -> None:
        with pytest.raises(YamlError, match="invalid"):
            parse_yaml(f'x: "{escape}"\n')


class TestSourceIoFixes:
    def test_detect_encoding_utf16_with_surrogate_pair_split_at_sample_boundary(
        self,
    ) -> None:
        # BOM (2 bytes) + 32766 ASCII chars (65532 bytes) + 4-byte surrogate pair
        # places the high surrogate at bytes 65534..65535 and low surrogate at 65536..65537.
        prefix_chars = (DETECT_PREFIX_BYTES - 2) // 2 - 1
        text = "A" * prefix_chars + "\U0001f600" + "B" * 100
        raw = text.encode("utf-16")
        assert detect_encoding(raw) == "utf-16"


class TestHookBudgetFixes:
    @pytest.mark.parametrize("raw", ["inf", "-inf", "nan", "NaN", "+Infinity"])
    def test_budget_seconds_rejects_non_finite_values(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        monkeypatch.setenv(hook_budget.BUDGET_ENV, raw)
        assert hook_budget.budget_seconds(60.0) == 60.0


class TestSarifFixes:
    def test_sarif_handles_symlink_loop(self, tmp_path: Path) -> None:
        loop = _make_symlink_loop(tmp_path)
        log = sarif_log(
            [SarifResult("r1", "error", "msg", str(loop), 1)],
            tool_name="t",
            base=tmp_path,
        )
        loc = log["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
        assert loc["artifactLocation"] == {
            "uri": "loop_a",
            "uriBaseId": "%SRCROOT%",
        }

    def test_sarif_handles_symlink_loop_base(self, tmp_path: Path) -> None:
        loop = _make_symlink_loop(tmp_path)
        log = sarif_log(
            [SarifResult("r1", "error", "msg", str(loop / "A.cbl"), 1)],
            tool_name="t",
            base=loop,
        )
        run = log["runs"][0]
        assert run["originalUriBaseIds"]["%SRCROOT%"]["uri"].endswith("/loop_a/")
        loc = run["results"][0]["locations"][0]["physicalLocation"]
        assert loc["artifactLocation"] == {
            "uri": "A.cbl",
            "uriBaseId": "%SRCROOT%",
        }

    def test_sarif_omits_non_positive_line_or_column(self, tmp_path: Path) -> None:
        src = tmp_path / "A.cbl"
        log = sarif_log(
            [
                SarifResult("r1", "error", "neg line", str(src), -1, 5),
                SarifResult("r1", "error", "neg col", str(src), 3, -2),
            ],
            tool_name="t",
            base=tmp_path,
            file_locations=True,
        )
        neg_line, neg_col = log["runs"][0]["results"]
        assert "region" not in neg_line["locations"][0]["physicalLocation"]
        assert neg_col["locations"][0]["physicalLocation"]["region"] == {"startLine": 3}


class TestStateFixes:
    def test_state_root_skips_path_home_when_xdg_or_localappdata_is_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def no_home() -> Path:
            raise RuntimeError("Could not determine home directory")

        monkeypatch.setattr(Path, "home", staticmethod(no_home))
        assert state.state_root(
            platform="linux", environ={"XDG_CACHE_HOME": "/tmp/xdg"}
        ) == Path("/tmp/xdg/lucille")
        assert state.state_root(
            platform="win32", environ={"LOCALAPPDATA": "C:/Local"}
        ) == Path("C:/Local/lucille")

    def test_evict_survives_symlink_loop_in_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "state"
        monkeypatch.setenv(state.STATE_ENV, str(root))
        facts = root / "cache" / "facts"
        facts.mkdir(parents=True)
        loop = _make_symlink_loop(facts)
        old = facts / "facts-old.sqlite"
        old.write_bytes(b"x" * 100)
        os.utime(old, (1e9 - 300, 1e9 - 300))
        removed = state.evict(max_bytes=0, protect=[loop])
        assert [e.name for e in removed] == ["facts-old"]

    def test_clear_deduplicates_repeated_areas(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "state"
        monkeypatch.setenv(state.STATE_ENV, str(root))
        work = root / "toolchains" / "work"
        work.mkdir(parents=True)
        (work / "item").write_bytes(b"abc")
        count, freed = state.clear(["toolchains", "toolchains"])
        assert (count, freed) == (1, 3)


class TestWorkdirFixes:
    def test_floorplan_dir_does_not_overwrite_dangling_symlink(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        old = tmp_path / "floorplan"
        old.mkdir()
        (old / ".gitignore").write_text(f"{workdir.FLOORPLAN_MARK}\n", encoding="utf-8")
        lucille_dir = tmp_path / workdir.DIR
        lucille_dir.mkdir()
        link = lucille_dir / workdir.FLOORPLAN
        try:
            link.symlink_to(tmp_path / "missing-target")
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not permitted here")
        assert workdir.floorplan_dir(tmp_path, migrate=False) == old
        assert workdir.floorplan_dir(tmp_path) == old
        assert capsys.readouterr().err == ""
        assert link.is_symlink() and not link.exists()
        assert old.is_dir()


class TestCliFlagsFixes:
    def test_deprecated_alias_forwards_const_for_optional_value_flag(self) -> None:
        p = argparse.ArgumentParser(prog="lu x")
        target = p.add_argument("--color", nargs="?", const="always", default="auto")
        cli_flags.add_deprecated_alias(p, "--colour", target)
        with pytest.warns(DeprecationWarning):
            ns = p.parse_args(["--colour"])
        assert ns.color == "always"


class _ValueErrorOnPickle:
    def __reduce__(self) -> Any:
        raise ValueError("cannot pickle this task")


def _identity(x: Any) -> Any:
    return x


class TestIsolatedFixes:
    def test_worker_main_exits_quietly_on_broken_pipe(self) -> None:
        class _BrokenConn:
            def __init__(self) -> None:
                self.sent: list[Any] = []
                self._recvs = [(1,)]

            def recv(self) -> Any:
                return self._recvs.pop(0) if self._recvs else None

            def send(self, obj: Any) -> None:
                self.sent.append(obj)
                if obj != ("ready",):
                    raise BrokenPipeError("parent gone")

        conn = _BrokenConn()
        isolated._worker_main(conn, _identity, None, ())  # type: ignore[arg-type]
        assert conn.sent == [("ready",), ("ok", 1)]

    def test_hand_out_does_not_loop_on_task_pickle_value_error(self) -> None:
        with pytest.raises(ValueError, match="cannot pickle this task"):
            isolated.map_isolated(
                _identity,
                [(_ValueErrorOnPickle(),)],
                workers=1,
                failure=lambda i, r: r,
                timeout_seconds=5.0,
            )


class TestPathsFixes:
    def test_find_executable_survives_symlink_loop_in_exclude(
        self, tmp_path: Path
    ) -> None:
        loop = _make_symlink_loop(tmp_path)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        name = "lucille_bh1210"
        if sys.platform == "win32":
            prog = bin_dir / f"{name}.cmd"
            prog.write_text("@exit /b 0\r\n", encoding="ascii")
        else:
            prog = bin_dir / name
            prog.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
            prog.chmod(prog.stat().st_mode | stat.S_IEXEC)
        found = paths.find_executable(name, str(bin_dir), exclude=[loop])
        assert found is not None and Path(found).resolve() == prog.resolve()

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX executable symlink")
    def test_find_executable_skips_symlink_pointing_into_excluded_dir(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        name = "lucille_bh1210_sym"
        evil = repo / name
        evil.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
        evil.chmod(evil.stat().st_mode | stat.S_IEXEC)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        try:
            (bin_dir / name).symlink_to(evil)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not permitted here")
        assert paths.find_executable(name, str(bin_dir), exclude=[repo]) is None
