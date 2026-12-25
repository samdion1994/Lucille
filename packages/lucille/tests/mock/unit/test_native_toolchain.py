"""The native GnuCOBOL backend and the switch that selects it
(runtime/toolchain.py, runtime/native_toolchain.py). Nothing here runs a
real cobc: the backend's real compile/run/coverage/debug paths are covered
by tests/integration with LUCILLE_MOCK_GNUCOBOL_HOME set."""

from __future__ import annotations

import contextlib
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lucille.mock.runtime import (
    _proc,
    docker_toolchain,
    gnucobol_download,
    native_toolchain,
    status,
    toolchain,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(toolchain.TOOLCHAIN_ENV, raising=False)
    monkeypatch.delenv(native_toolchain.HOME_ENV, raising=False)
    # Neither a tree this machine downloaded nor a cobc on its PATH.
    monkeypatch.setattr(gnucobol_download, "installed_home", lambda: None)
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: None)
    # Nor one the Windows installer left in its folder, and a docker program
    # on PATH whatever this machine has.
    monkeypatch.setattr(native_toolchain, "_installer_home", lambda: None)
    monkeypatch.setattr(toolchain, "_docker_on_path", lambda: True)
    monkeypatch.setattr(toolchain, "_c_compiler_on_path", lambda: True)
    monkeypatch.setattr(gnucobol_download, "asset", lambda: None)
    # An installed GnuCOBOL sets these for the whole machine (the Windows
    # installers do), and `_env` lets a variable already set win.
    for name in (
        "COB_CFLAGS",
        "COB_LIBS",
        "COB_LDFLAGS",
        "COB_CONFIG_DIR",
        "COB_COPY_DIR",
        "COB_LIBRARY_PATH",
        "COB_CC",
    ):
        monkeypatch.delenv(name, raising=False)
    native_toolchain._cobc_info.cache_clear()
    native_toolchain._VERSION_CACHE.clear()
    native_toolchain._VERSION_FAILURES.clear()


_EXE = ".exe" if sys.platform == "win32" else ""


def _on_path(monkeypatch, home: Path, version: str) -> Path:
    """A cobc on PATH under `home` whose `--version` prints `version`."""
    (home / "bin").mkdir(parents=True, exist_ok=True)
    (home / "bin" / f"cobc{_EXE}").write_text("")
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: home)
    monkeypatch.setattr(native_toolchain, "_path_cobc_version", lambda _home: version)
    return home


def _fake_home(tmp_path: Path, monkeypatch, info: str = "COB_CC : gcc\n") -> Path:
    """A GnuCOBOL tree whose cobc is a script answering --info/--version."""
    home = tmp_path / "gnucobol"
    (home / "bin").mkdir(parents=True)
    (home / "share" / "gnucobol" / "config").mkdir(parents=True)
    (home / "share" / "gnucobol" / "config" / "default.conf").write_text("")
    cobc = home / "bin" / "cobc"
    cobc.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--info" ]; then printf "%s" "$INFO"; exit 0; fi\n'
        'if [ "$1" = "--version" ]; then echo "cobc (GnuCOBOL) 3.2.0"; exit 0; fi\n'
        "exit 1\n"
    )
    cobc.chmod(cobc.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("INFO", info)
    return home


def test_auto_is_docker_with_no_gnucobol_and_nothing_to_download():
    # The fixture leaves no home, no PATH cobc and no pinned asset: the
    # pre-2026-11-20 default, not a download that cannot succeed.
    assert toolchain.selected() == "docker"
    assert toolchain.active() is docker_toolchain


def test_auto_is_native_where_a_tree_can_be_downloaded(monkeypatch):
    monkeypatch.setattr(
        gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
    )
    assert toolchain.selected() == "native"


def test_auto_is_native_with_a_cobc_on_path(monkeypatch, tmp_path):
    _on_path(monkeypatch, tmp_path, "cobc (GnuCOBOL) 3.2.0")
    assert toolchain.selected() == "native"


def test_auto_is_native_with_a_gnucobol_home(monkeypatch, tmp_path):
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(tmp_path))
    assert toolchain.selected() == "native"
    assert toolchain.active() is native_toolchain


def test_explicit_docker_wins_over_a_gnucobol_home(monkeypatch, tmp_path):
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(tmp_path))
    monkeypatch.setenv(toolchain.TOOLCHAIN_ENV, "docker")
    assert toolchain.active() is docker_toolchain


def test_unknown_choice_is_refused(monkeypatch):
    monkeypatch.setenv(toolchain.TOOLCHAIN_ENV, "podman")
    with pytest.raises(toolchain.ToolchainNotAvailableError, match="podman"):
        toolchain.selected()


def test_both_backends_raise_the_same_class():
    assert native_toolchain.ToolchainNotAvailableError is (
        docker_toolchain.ToolchainNotAvailableError
    )


def test_env_points_every_baked_path_into_the_tree(tmp_path):
    env = native_toolchain._env(tmp_path)
    assert env["COB_CONFIG_DIR"] == str(tmp_path / "share" / "gnucobol" / "config")
    assert env["COB_COPY_DIR"] == str(tmp_path / "share" / "gnucobol" / "copy")
    assert str(tmp_path / "include") in env["COB_CFLAGS"]
    assert str(tmp_path / "lib") in env["COB_LIBS"]
    assert env["PATH"].split(os.pathsep)[0] == str(tmp_path / "bin")
    if sys.platform.startswith("linux"):
        assert env["LD_LIBRARY_PATH"].split(os.pathsep)[0] == str(tmp_path / "lib")


def test_env_keeps_a_value_the_user_set(monkeypatch, tmp_path):
    monkeypatch.setenv("COB_CFLAGS", "-I/mine")
    assert native_toolchain._env(tmp_path)["COB_CFLAGS"] == "-I/mine"


def test_missing_home_is_a_toolchain_error():
    with pytest.raises(native_toolchain.ToolchainNotAvailableError) as exc:
        native_toolchain.ensure_toolchain()
    assert "LUCILLE_MOCK_TOOLCHAIN=docker" in str(exc.value)


def test_missing_home_says_to_run_setup_where_a_tree_is_pinned(monkeypatch):
    monkeypatch.setattr(
        gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
    )
    assert "run `lu mock setup`" in native_toolchain._missing_message()


def test_home_order_is_env_then_qualifying_path_then_downloaded(monkeypatch, tmp_path):
    env_home, downloaded, on_path = (tmp_path / n for n in ("env", "dl", "path"))
    monkeypatch.setattr(gnucobol_download, "installed_home", lambda: downloaded)
    assert native_toolchain.gnucobol_home() == downloaded
    assert native_toolchain.home_source(downloaded) == "downloaded by lu mock setup"
    # The user's own GnuCOBOL 3.2+ wins over the downloaded tree...
    _on_path(monkeypatch, on_path, "cobc (GnuCOBOL) 3.2.0")
    assert native_toolchain.gnucobol_home() == on_path
    assert native_toolchain.home_source(on_path) == "cobc on PATH"
    # ...an older one does not.
    monkeypatch.setattr(
        native_toolchain, "_path_cobc_version", lambda _h: "cobc (GnuCOBOL) 3.1.2"
    )
    assert native_toolchain.gnucobol_home() == downloaded
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(env_home))
    assert native_toolchain.gnucobol_home() == env_home
    assert native_toolchain.home_source(env_home) == native_toolchain.HOME_ENV


# --- the PATH cobc: version gate (review item 4), no forced download (item 1)


@pytest.mark.parametrize(
    ("line", "parsed"),
    [
        ("cobc (GnuCOBOL) 3.2.0", (3, 2, 0)),
        ("cobc (GnuCOBOL) 3.2", (3, 2)),
        ("cobc (GnuCOBOL) 3.1.2", (3, 1, 2)),
        ("cobc (OpenCOBOL) 1.1.0", (1, 1, 0)),
        ("cobc (GnuCOBOL) 3.1.2.0", (3, 1, 2, 0)),
        ("cobc (GnuCOBOL) 4.0-early-dev.0", (4, 0)),
        ("cobc (GnuCOBOL) development build", None),
        # Anchored on the product name: no other X.Y on the line counts.
        ("gcc 12.2 says cobc 3.2", None),
        ("", None),
    ],
)
def test_parse_version(line, parsed):
    assert native_toolchain._parse_version(line) == parsed


@pytest.mark.parametrize(
    ("line", "pre"),
    [
        ("cobc (GnuCOBOL) 3.2.0", False),
        ("cobc (GnuCOBOL) 3.1.2.0", False),
        ("cobc (GnuCOBOL) 3.2-dev.0", True),
        ("cobc (GnuCOBOL) 3.2-rc1", True),
        ("cobc (GnuCOBOL) 3.2.0-dev", True),
        ("cobc (GnuCOBOL) 4.0-early-dev.0", True),
        # Build metadata or punctuation is not a pre-release (review N-a).
        ("cobc (GnuCOBOL) 3.2.0+build.7", False),
        ("cobc (GnuCOBOL) 3.2.0,", False),
        ("nonsense", False),
    ],
)
def test_is_prerelease(line, pre):
    assert native_toolchain._is_prerelease(line) is pre


@pytest.mark.parametrize(
    ("line", "backend"),
    [
        ("cobc (GnuCOBOL) 2.2.0", "docker"),
        ("cobc (GnuCOBOL) 3.1.2", "docker"),
        ("cobc (GnuCOBOL) 3.2.0", "native"),
        ("cobc (GnuCOBOL) 3.2", "native"),
        ("cobc (GnuCOBOL) 3.2.2", "native"),
        ("cobc (GnuCOBOL) 3.2.0+build.7", "native"),
        ("cobc (GnuCOBOL) 3.1.2.0", "docker"),
        # Pre-releases never qualify (review S4 / N1).
        ("cobc (GnuCOBOL) 3.2-dev.0", "docker"),
        ("cobc (GnuCOBOL) 3.2-rc1", "docker"),
        ("cobc (GnuCOBOL) 3.2.0-dev", "docker"),
        ("cobc (GnuCOBOL) 4.0-early-dev.0", "docker"),
        ("cobc: garbage", "docker"),
        ("", "docker"),
    ],
)
def test_auto_needs_gnucobol_3_2_on_path(monkeypatch, tmp_path, line, backend):
    _on_path(monkeypatch, tmp_path, line)
    chosen = toolchain.decision()
    assert chosen.backend == backend
    assert chosen.reason.startswith("auto: ")
    if backend == "docker":
        assert "ignored" in chosen.reason
        assert native_toolchain.gnucobol_home() is None


def test_auto_downloads_rather_than_use_an_old_cobc(monkeypatch, tmp_path):
    _on_path(monkeypatch, tmp_path, "cobc (GnuCOBOL) 3.1.2")
    monkeypatch.setattr(
        gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
    )
    chosen = toolchain.decision()
    assert chosen.backend == "native"
    assert "can be downloaded" in chosen.reason
    assert "3.1.2" in chosen.reason


@pytest.mark.parametrize("installed", [True, False])
def test_auto_keeps_docker_when_the_tree_could_not_compile(
    monkeypatch, tmp_path, installed
):
    # A Linux tree carries no gcc: with none on PATH, Docker would compile
    # where the tree could not, so `auto` must not switch a Docker user to it.
    monkeypatch.setattr(toolchain, "_c_compiler_on_path", lambda: False)
    if installed:
        monkeypatch.setattr(gnucobol_download, "installed_home", lambda: tmp_path)
    else:
        monkeypatch.setattr(
            gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
        )
    chosen = toolchain.decision()
    assert chosen.backend == "docker"
    assert "no C compiler" in chosen.reason
    # Without Docker the tree is still the way: its error names gcc.
    monkeypatch.setattr(toolchain, "_docker_on_path", lambda: False)
    assert toolchain.decision().backend == "native"


def test_c_compiler_on_path_reads_cob_cc(monkeypatch, tmp_path):
    monkeypatch.undo()
    monkeypatch.setattr(toolchain.sys, "platform", "linux")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("COB_CC", raising=False)
    assert toolchain._c_compiler_on_path() is False
    cc = tmp_path / "mycc"
    cc.write_text("#!/bin/sh\n")
    cc.chmod(0o755)
    monkeypatch.setenv("COB_CC", "mycc -m64")
    assert toolchain._c_compiler_name() == "mycc"
    assert toolchain._c_compiler_on_path() is (sys.platform != "win32")
    monkeypatch.setattr(toolchain.sys, "platform", "win32")
    monkeypatch.delenv("COB_CC")
    assert toolchain._c_compiler_on_path() is True


def test_auto_reasons_name_their_source(monkeypatch, tmp_path):
    monkeypatch.setattr(gnucobol_download, "installed_home", lambda: tmp_path)
    assert "downloaded by lu mock setup" in toolchain.decision().reason
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(tmp_path))
    assert native_toolchain.HOME_ENV in toolchain.decision().reason
    monkeypatch.setenv(toolchain.TOOLCHAIN_ENV, "docker")
    assert toolchain.decision() == toolchain.Selection(
        "docker", "LUCILLE_MOCK_TOOLCHAIN=docker"
    )


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("cobc (GnuCOBOL) 3.1.2", "3.1.2"),
        ("cobc (GnuCOBOL) 2.2.0", "2.2.0"),
        ("weird", "unrecognized version 'weird'"),
        ("", "could not be read"),
    ],
)
def test_explicit_native_with_an_old_cobc_says_which_and_how_to_fix(
    monkeypatch, tmp_path, line, shown
):
    _on_path(monkeypatch, tmp_path, line)
    monkeypatch.setenv(toolchain.TOOLCHAIN_ENV, "native")
    assert toolchain.selected() == "native"
    with pytest.raises(native_toolchain.ToolchainNotAvailableError) as exc:
        native_toolchain.install()
    message = str(exc.value)
    assert shown in message
    assert "GnuCOBOL 3.2 or later" in message
    assert "LUCILLE_MOCK_TOOLCHAIN=docker" in message
    assert native_toolchain.HOME_ENV in message
    # doctor/status show the same message on the GnuCOBOL check.
    report = status.probe()
    assert report.checks[0].state == status.DOWN
    assert shown in report.checks[0].detail
    assert report.checks[-1].detail == "native (LUCILLE_MOCK_TOOLCHAIN=native)"


def test_status_shows_why_auto_stayed_on_docker(monkeypatch, tmp_path):
    _on_path(monkeypatch, tmp_path, "cobc (GnuCOBOL) 3.1.2")
    monkeypatch.setattr(
        status,
        "_probe_daemon",
        lambda: status.Check("daemon", "Docker daemon", status.DOWN, "no docker"),
    )
    report = status.probe()
    selection = report.checks[-1]
    assert selection.id == "selection"
    assert selection.state == status.OK
    assert selection.detail.startswith("docker (auto: ")
    assert "3.1.2" in selection.detail
    assert "older than GnuCOBOL 3.2" in selection.detail


def test_a_qualifying_cobc_on_path_is_used_and_nothing_is_downloaded(
    monkeypatch, tmp_path, capsys
):
    """Review item 1: cobc on PATH + a pinned asset + a download that would
    fail. Neither the first use nor `setup --rebuild` may download or fail."""
    home = _on_path(monkeypatch, tmp_path / "usr", "cobc (GnuCOBOL) 3.2.0")
    monkeypatch.setattr(
        gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
    )
    calls = []

    def failing_install(**kwargs):
        calls.append(kwargs)
        raise gnucobol_download.DownloadError("could not download x: offline")

    monkeypatch.setattr(gnucobol_download, "install", failing_install)
    assert toolchain.selected() == "native"
    assert native_toolchain.install() == home
    assert native_toolchain.install(force=True) == home
    assert calls == []
    assert "nothing to download" in capsys.readouterr().err


def test_a_failed_download_names_the_old_cobc_it_could_not_use(monkeypatch, tmp_path):
    _on_path(monkeypatch, tmp_path, "cobc (GnuCOBOL) 3.1.2")
    monkeypatch.setattr(
        gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
    )

    def failing_install(**_):
        raise gnucobol_download.DownloadError("could not download x: offline")

    monkeypatch.setattr(gnucobol_download, "install", failing_install)
    with pytest.raises(native_toolchain.ToolchainNotAvailableError) as exc:
        native_toolchain.install()
    assert "offline" in str(exc.value)
    assert "3.1.2" in str(exc.value)


def test_path_cobc_version_without_a_binary_is_empty(tmp_path):
    assert native_toolchain._path_cobc_version(tmp_path) == ""
    assert native_toolchain._version_line(str(tmp_path / "nope"), (0, 0)) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell fake cobc")
def test_path_cobc_version_runs_cobc_once(monkeypatch, tmp_path):
    home = _fake_home(tmp_path, monkeypatch)
    log = tmp_path / "calls"
    cobc = home / "bin" / "cobc"
    cobc.write_text(f'#!/bin/sh\necho x >> "{log}"\necho "cobc (GnuCOBOL) 3.2.0"\n')
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: home)
    first = native_toolchain.path_cobc()
    assert first is not None and first.qualifies
    assert first.version == "cobc (GnuCOBOL) 3.2.0"
    assert native_toolchain.path_cobc() == first
    assert log.read_text().count("x") == 1
    # A cobc that fails --version is unreadable, not a crash.
    cobc.write_text("#!/bin/sh\nexit 3\n")
    found = native_toolchain.path_cobc()
    assert found is not None and not found.qualifies
    assert "could not be read" in found.describe()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows trees are relocated")
def test_cobc_on_path_keeps_its_own_baked_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: tmp_path)
    env = native_toolchain._env(tmp_path, {"TMPDIR": "/x"})
    assert "COB_CONFIG_DIR" not in env
    assert "COB_CFLAGS" not in env
    assert env["TMPDIR"] == "/x"
    # A tree named explicitly is relocated even when it is also on PATH.
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(tmp_path))
    assert "COB_CONFIG_DIR" in native_toolchain._env(tmp_path)


def test_ensure_downloads_when_nothing_is_there(monkeypatch, tmp_path):
    tree = tmp_path / "tree"
    calls = []
    monkeypatch.setattr(
        gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
    )

    def fake_install(force=False, log=None, **_):
        calls.append(force)
        monkeypatch.setattr(gnucobol_download, "installed_home", lambda: tree)
        return tree

    monkeypatch.setattr(gnucobol_download, "install", fake_install)
    with pytest.raises(native_toolchain.ToolchainNotAvailableError, match="no "):
        native_toolchain.ensure_toolchain()  # the fake tree has no cobc
    assert calls == [False]


def test_download_failure_is_a_toolchain_error(monkeypatch):
    monkeypatch.setattr(
        gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
    )

    def failing_install(**_):
        raise gnucobol_download.DownloadError("could not download x: offline")

    monkeypatch.setattr(gnucobol_download, "install", failing_install)
    with pytest.raises(native_toolchain.ToolchainNotAvailableError, match="offline"):
        native_toolchain.ensure_toolchain()


def test_probe_never_downloads(monkeypatch):
    monkeypatch.setattr(
        gnucobol_download, "asset", lambda: gnucobol_download.ASSETS["linux-x64"]
    )
    monkeypatch.setattr(
        gnucobol_download, "install", lambda **_: pytest.fail("probe downloaded")
    )
    report = status.probe()
    assert not report.ready
    assert "lu mock setup" in report.checks[0].detail


def test_home_without_cobc_is_a_toolchain_error(monkeypatch, tmp_path):
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(tmp_path))
    with pytest.raises(native_toolchain.ToolchainNotAvailableError, match="no "):
        native_toolchain.ensure_toolchain()
    assert native_toolchain.toolchain_failure() is not None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell fake cobc")
def test_missing_c_compiler_says_what_to_install(monkeypatch, tmp_path):
    home = _fake_home(tmp_path, monkeypatch, "COB_CC : no-such-cc-mockymock\n")
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(home))
    with pytest.raises(native_toolchain.ToolchainNotAvailableError) as exc:
        native_toolchain.ensure_toolchain()
    assert "no-such-cc-mockymock" in str(exc.value)
    assert "C compiler" in str(exc.value)


def _gcc_in_folder_with_a_space(tmp_path: Path) -> Path:
    folder = tmp_path / "GnuCOBOL 4.0" / "mingw64" / "bin"
    folder.mkdir(parents=True)
    gcc = folder / f"gcc{_EXE}"
    gcc.write_text("")
    gcc.chmod(gcc.stat().st_mode | stat.S_IEXEC)
    return gcc


@pytest.mark.parametrize("form", ["{gcc}", "{gcc} -m64 -pipe", '"{gcc}" -m64'])
def test_c_compiler_path_with_a_space_is_found(monkeypatch, tmp_path, form):
    # The Windows GnuCOBOL installers set COB_CC to an unquoted path under
    # "GnuCOBOL 4.0"; cobc runs it, so the check must not cut it at the space.
    gcc = _gcc_in_folder_with_a_space(tmp_path)
    monkeypatch.setenv("COB_CC", form.format(gcc=gcc))
    monkeypatch.setattr(native_toolchain, "_cobc_info", lambda _home: {})
    native_toolchain._check_c_compiler(tmp_path)


def test_c_compiler_flags_are_not_part_of_the_program(monkeypatch, tmp_path):
    monkeypatch.setenv("COB_CC", "no-such-cc-mockymock -m64")
    monkeypatch.setattr(native_toolchain, "_cobc_info", lambda _home: {})
    with pytest.raises(native_toolchain.ToolchainNotAvailableError) as exc:
        native_toolchain._check_c_compiler(tmp_path)
    assert "`no-such-cc-mockymock`" in str(exc.value)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell fake cobc")
def test_ready_tree_probes_ready(monkeypatch, tmp_path):
    home = _fake_home(tmp_path, monkeypatch, "COB_CC : sh\n")
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(home))
    native_toolchain.ensure_toolchain()
    assert native_toolchain.cobc_version() == "cobc (GnuCOBOL) 3.2.0"
    assert native_toolchain.toolchain_failure() is None
    assert native_toolchain.container_identity() is None
    report = status.probe()
    assert report.ready
    assert report.container == "native"
    assert [check.id for check in report.checks] == [
        "home",
        "cc",
        "cobc",
        "selection",
    ]
    assert report.checks[-1].detail == (
        f"native (auto: {native_toolchain.HOME_ENV} is set)"
    )


def test_probe_reports_a_missing_tree_without_touching_docker(monkeypatch, tmp_path):
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(tmp_path / "nowhere"))
    monkeypatch.setattr(
        docker_toolchain, "_docker", lambda *a, **k: pytest.fail("docker called")
    )
    report = status.probe()
    assert not report.ready
    assert report.checks[0].state == status.DOWN


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_run_binary_kills_the_process_group_on_timeout(monkeypatch, tmp_path):
    monkeypatch.setenv(
        native_toolchain.HOME_ENV, str(_fake_home(tmp_path, monkeypatch))
    )
    binary = tmp_path / "HANG"
    marker = tmp_path / "child-alive"
    # The child outlives the parent's own kill unless the whole group goes.
    binary.write_text(f"#!/bin/sh\n(sleep 3; touch {marker}) &\nsleep 30\n")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    result = native_toolchain.run_binary(binary, timeout_seconds=1)
    assert result.exit_code == 124
    assert "timed out" in result.stderr
    import time

    time.sleep(3.5)
    assert not marker.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_signal_exit_reads_like_a_shell_exit_code(monkeypatch, tmp_path):
    monkeypatch.setenv(
        native_toolchain.HOME_ENV, str(_fake_home(tmp_path, monkeypatch))
    )
    binary = tmp_path / "ABEND"
    binary.write_text("#!/bin/sh\nkill -9 $$\n")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    assert native_toolchain.run_binary(binary).exit_code == 137


def test_failure_line_reads_native_markers():
    stderr = "noise\nlu mock: could not run cobc: [Errno 2]\n"
    assert native_toolchain.docker_failure_line(stderr) == (
        "lu mock: could not run cobc: [Errno 2]"
    )
    assert native_toolchain.docker_failure_line("RNF.cbl:3: error: x") is None


def test_flat_windows_layout_is_found(tmp_path):
    """Arnold Trembley's MinGW trees keep config/, copy/ and extras/ at the
    root rather than under share/gnucobol/."""
    for name in ("config", "copy", "extras"):
        (tmp_path / name).mkdir()
    env = native_toolchain._env(tmp_path)
    assert env["COB_CONFIG_DIR"] == str(tmp_path / "config")
    assert env["COB_COPY_DIR"] == str(tmp_path / "copy")
    assert env["COB_LIBRARY_PATH"] == str(tmp_path / "extras")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell fake cobc")
def test_missing_dialect_files_are_reported(monkeypatch, tmp_path):
    home = _fake_home(tmp_path, monkeypatch, "COB_CC : sh\n")
    (home / "share" / "gnucobol" / "config" / "default.conf").unlink()
    monkeypatch.setenv(native_toolchain.HOME_ENV, str(home))
    with pytest.raises(
        native_toolchain.ToolchainNotAvailableError, match="default.conf"
    ):
        native_toolchain.ensure_toolchain()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell fake gcov")
def test_gcov_is_resolved_on_the_trees_path(monkeypatch, tmp_path):
    """Windows looks a bare program name up on the parent's PATH, not the
    child's `env=`, so gcov/gdb are resolved to a full path first."""
    home = _fake_home(tmp_path, monkeypatch)
    gcov = home / "bin" / "gcov"
    gcov.write_text("#!/bin/sh\nexit 0\n")
    gcov.chmod(gcov.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", "/nonexistent")
    assert native_toolchain._gcov_program(native_toolchain._env(home)) == str(gcov)


# Regression: bug hunt of 2026-11-05 (running suites). A case looping over a
# DISPLAY is read in bounded memory.


def test_capped_stdout_keeps_only_marker_lines_past_the_limit() -> None:
    capped = native_toolchain._CappedStdout(limit=10, marker_limit=1000)
    capped.feed(b"0123456789")
    capped.feed(b"noise\n__LUCILLE__ CASE 001 E")
    capped.feed(b"ND\nmore noise\n__LUCILLE__ SUMMARY: RUN=1 FAILURES=0")
    out = capped.result()
    assert out == (
        b"0123456789__LUCILLE__ CASE 001 END\n__LUCILLE__ SUMMARY: RUN=1 FAILURES=0"
    )
    assert capped.dropped == len(b"noise\nmore noise\n")


def test_capped_stdout_bounds_marker_lines_too() -> None:
    capped = native_toolchain._CappedStdout(limit=0, marker_limit=30)
    capped.feed(b"__LUCILLE__ MOCK: CALL X\n" * 5)
    assert capped.result() == b"__LUCILLE__ MOCK: CALL X\n"
    assert capped.dropped == 4 * len(b"__LUCILLE__ MOCK: CALL X\n")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_run_capped_keeps_memory_bounded_and_the_markers(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(_proc, "STDOUT_CAPTURE_BYTES", 1000)
    script = (
        "import sys\n"
        "sys.stdout.write('x' * 100 + '\\n')\n"
        "sys.stdout.write(('noise' * 20 + '\\n') * 20000)\n"
        "sys.stdout.write('__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\\n')\n"
    )
    code, stdout, _, dropped = native_toolchain._run_capped(
        [sys.executable, "-c", script], cwd=tmp_path, env={}, timeout=30
    )
    assert code == 0
    assert len(stdout) < 1200
    assert stdout.endswith(b"__LUCILLE__ SUMMARY: RUN=1 FAILURES=0\n")
    assert dropped > 1_000_000
    assert "more bytes of output" in native_toolchain._not_kept_note(dropped)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_run_capped_times_out_with_what_was_printed(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(_proc, "STDOUT_CAPTURE_BYTES", 100)
    script = (
        "import sys\n"
        "sys.stdout.write('__LUCILLE__ CASE 001 START: loop\\n')\n"
        "while True: sys.stdout.write('spam\\n')\n"
    )
    with pytest.raises(Exception) as caught:
        native_toolchain._run_capped(
            [sys.executable, "-c", script], cwd=tmp_path, env={}, timeout=1
        )
    exc = caught.value
    assert exc.__class__.__name__ == "TimeoutExpired"
    assert exc.stdout.startswith(b"__LUCILLE__ CASE 001 START: loop\n")
    assert len(exc.stdout) <= 100 + 4096
    assert exc.not_kept > 0


def test_run_capped_times_out_when_a_child_outlives_the_binary(
    tmp_path: Path,
) -> None:
    """A background child that keeps the binary's stdout open must not
    outlast the case timeout (issue #219): the binary exits at once, and
    reading its pipes to EOF used to wait for the child."""
    pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys\n"
        "child = subprocess.Popen(\n"
        "    [sys.executable, '-c', 'import time; time.sleep(60)'],\n"
        "    stdout=sys.stdout, stderr=sys.stderr)\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "print('done', flush=True)\n"
    )
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            native_toolchain._run_capped(
                [sys.executable, "-c", script],
                cwd=tmp_path,
                env=dict(os.environ),
                timeout=3,
            )
        elapsed = time.monotonic() - started
        assert elapsed < 30
        assert b"done" in caught.value.stdout
        if sys.platform != "win32":
            # The child was still in the binary's process group: killed.
            child = int(pid_file.read_text())
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    os.kill(child, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                pytest.fail("the background child is still running")
    finally:
        if pid_file.exists():
            with contextlib.suppress(OSError):
                os.kill(int(pid_file.read_text()), signal.SIGTERM)


def test_a_prerelease_cobc_is_rejected_as_one(monkeypatch, tmp_path):
    _on_path(monkeypatch, tmp_path, "cobc (GnuCOBOL) 3.2-dev.0")
    assert "a pre-release" in toolchain.decision().reason
    monkeypatch.setenv(toolchain.TOOLCHAIN_ENV, "native")
    with pytest.raises(native_toolchain.ToolchainNotAvailableError, match="3.2-dev.0"):
        native_toolchain.install()


def test_a_failed_version_probe_is_retried_after_a_minute(monkeypatch, tmp_path):
    """A first `cobc --version` that times out (an antivirus scanning a
    fresh cobc.exe) must not reject cobc for the life of a long-running
    process (review N2), nor be re-run on every compile and run (review
    F2): a failure is reused for `_VERSION_FAILURE_TTL`, a success for
    good."""
    import subprocess

    cobc = tmp_path / "bin" / f"cobc{_EXE}"
    cobc.parent.mkdir(parents=True)
    cobc.write_text("")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, "cobc (GnuCOBOL) 3.2.0\n", "")

    clock = [1000.0]
    monkeypatch.setattr(native_toolchain.subprocess, "run", fake_run)
    monkeypatch.setattr(native_toolchain.time, "monotonic", lambda: clock[0])
    assert native_toolchain._path_cobc_version(tmp_path) == ""
    clock[0] += native_toolchain._VERSION_FAILURE_TTL - 1
    assert native_toolchain._path_cobc_version(tmp_path) == ""
    assert len(calls) == 1  # the failure was reused, not re-run
    clock[0] += 2
    assert native_toolchain._path_cobc_version(tmp_path) == "cobc (GnuCOBOL) 3.2.0"
    assert native_toolchain._path_cobc_version(tmp_path) == "cobc (GnuCOBOL) 3.2.0"
    assert len(calls) == 2


def test_a_new_cobc_binary_is_probed_despite_a_recent_failure(monkeypatch, tmp_path):
    import subprocess

    cobc = tmp_path / "bin" / f"cobc{_EXE}"
    cobc.parent.mkdir(parents=True)
    cobc.write_text("")
    outputs = iter(["", "cobc (GnuCOBOL) 3.2.0\n"])
    monkeypatch.setattr(
        native_toolchain.subprocess,
        "run",
        lambda argv, **_: subprocess.CompletedProcess(argv, 0, next(outputs), ""),
    )
    assert native_toolchain._path_cobc_version(tmp_path) == ""
    cobc.write_text("upgraded")  # another size: another binary
    assert native_toolchain._path_cobc_version(tmp_path) == "cobc (GnuCOBOL) 3.2.0"


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_every_doc_states_the_new_precedence():
    """Review S1: the help and the shipped skills state HOME, then a 3.2+
    cobc on PATH, then the downloaded tree -- never the old order."""
    from lucille.mock.cli import parser

    repo = Path(__file__).resolve().parents[5]
    docs = {
        "lu mock --help": parser._COMMAND_GROUPS_EPILOG,
        "setup skill": (repo / "ai/skills/lucille-mock-setup/SKILL.md").read_text(
            encoding="utf-8"
        ),
        "cli-flags": (repo / "ai/skills/lucille-mock/reference/cli-flags.md").read_text(
            encoding="utf-8"
        ),
        "settings": (
            repo / "ai/skills/lucille-mock-setup/reference/settings.md"
        ).read_text(encoding="utf-8"),
    }
    for name, text in docs.items():
        flat = _flat(text)
        assert "3.2 or later" in flat or "3.2+" in flat, name
        assert "else a `cobc` on PATH" not in flat, name
        assert "else a cobc on PATH" not in flat, name
        assert "else `cobc` on PATH" not in flat, name
