"""What a machine with no GnuCOBOL is told to install
(runtime/install_guide.py) and where that instruction is said: the native
backend's error, the Docker-not-running message, `lu mock setup --check`,
and the `auto` choice with neither GnuCOBOL nor Docker. Also the Windows
installer's folder, looked in when cobc is not on PATH."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lucille.mock.cli import doctor
from lucille.mock.runtime import (
    docker_toolchain,
    gnucobol_download,
    install_guide,
    native_toolchain,
    status,
    toolchain,
)


@pytest.fixture(autouse=True)
def _no_gnucobol(monkeypatch):
    monkeypatch.delenv(toolchain.TOOLCHAIN_ENV, raising=False)
    monkeypatch.delenv(native_toolchain.HOME_ENV, raising=False)
    monkeypatch.setattr(gnucobol_download, "installed_home", lambda: None)
    monkeypatch.setattr(gnucobol_download, "asset", lambda: None)
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: None)
    monkeypatch.setattr(native_toolchain, "_installer_home", lambda: None)
    native_toolchain._VERSION_CACHE.clear()
    native_toolchain._VERSION_FAILURES.clear()


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("win32", "https://superbol.eu/en/resources/windows-aio-40/"),
        ("win32", "GnuCOBOL 4.0 All-in-One for Windows"),
        ("darwin", "brew install gnucobol"),
        ("linux", "sudo apt install gnucobol3 gcc"),
        ("linux", "sudo dnf install gnucobol gcc"),
        ("linux", "docs/mock/install-gnucobol.md"),
        ("freebsd14", "GnuCOBOL 3.2 or later"),
    ],
)
def test_each_platform_gets_its_own_instruction(platform, expected):
    assert expected in install_guide.install_hint(platform)


def test_the_guide_page_named_in_the_hint_is_in_the_repository():
    relative = install_guide.GUIDE_URL.split("/blob/main/packages/lucille/")[1]
    page = Path(__file__).resolve().parents[3] / relative
    text = page.read_text(encoding="utf-8")
    assert install_guide.WINDOWS_AIO_URL in text
    assert "brew install gnucobol" in text


def test_no_instruction_promises_a_download():
    for platform in ("win32", "darwin", "linux"):
        assert "lu mock setup` to download" not in install_guide.missing_help(platform)


def test_missing_gnucobol_error_says_what_to_install():
    message = native_toolchain._missing_message()
    assert install_guide.install_hint() in message
    assert "lu mock setup --check" in message
    assert "downloaded tree" not in message


def test_an_old_cobc_is_named_before_the_instruction(monkeypatch, tmp_path):
    exe = ".exe" if sys.platform == "win32" else ""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / f"cobc{exe}").write_text("")
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: tmp_path)
    monkeypatch.setattr(
        native_toolchain, "_path_cobc_version", lambda _h: "cobc (GnuCOBOL) 3.1.2"
    )
    message = native_toolchain._missing_message()
    assert "3.1.2" in message
    assert message.index("3.1.2") < message.index(install_guide.install_hint())


def test_docker_not_running_message_carries_the_instruction():
    hint = docker_toolchain._daemon_hint()
    assert install_guide.install_hint() in hint
    assert "can download" not in hint


def test_download_reason_ends_with_the_instruction(monkeypatch):
    for platform in ("win32", "darwin", "linux"):
        monkeypatch.setattr(sys, "platform", platform)
        reason = gnucobol_download.unsupported_reason()
        assert reason.endswith(install_guide.install_hint(platform))


def test_auto_without_gnucobol_or_docker_is_native(monkeypatch):
    monkeypatch.setattr(toolchain, "_docker_on_path", lambda: False)
    chosen = toolchain.decision()
    assert chosen == toolchain.Selection(
        "native", "auto: no GnuCOBOL found and no Docker"
    )
    with pytest.raises(toolchain.ToolchainNotAvailableError) as exc:
        native_toolchain.ensure_toolchain()
    assert install_guide.install_hint() in str(exc.value)


def test_auto_without_gnucobol_keeps_docker_when_it_is_installed(monkeypatch):
    monkeypatch.setattr(toolchain, "_docker_on_path", lambda: True)
    assert toolchain.decision() == toolchain.Selection(
        "docker", "auto: no usable GnuCOBOL found"
    )


def test_docker_on_path_looks_for_the_program(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert toolchain._docker_on_path() is False


def test_check_gives_both_ways_out_when_docker_is_down():
    check = status.Check("daemon", "Docker daemon", status.DOWN, "not running")
    fix = doctor._fix_for(check)
    assert fix is not None
    assert fix.startswith("Start Docker, or ")
    assert install_guide.install_hint() in fix
    report = doctor.DoctorReport(
        status.ToolchainStatus(False, "now", "image", "container", None, (check,)),
        (),
        False,
    )
    assert f"       -> {fix}" in doctor.format_doctor_text(report)
    other = status.Check("image", "Toolchain image", status.DOWN, "missing")
    assert doctor._fix_for(other) is None


# --- the Windows installer's folder ----------------------------------------


@pytest.fixture
def real_installer_home(monkeypatch):
    """Undo the autouse stub: these tests exercise `_installer_home`."""
    monkeypatch.undo()
    monkeypatch.delenv(toolchain.TOOLCHAIN_ENV, raising=False)
    monkeypatch.delenv(native_toolchain.HOME_ENV, raising=False)
    monkeypatch.setattr(gnucobol_download, "installed_home", lambda: None)
    monkeypatch.setattr(gnucobol_download, "asset", lambda: None)
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: None)
    monkeypatch.setattr(sys, "platform", "win32")
    for name in ("LOCALAPPDATA", "ProgramW6432", "ProgramFiles"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _installed(parent: Path, name: str) -> Path:
    home = parent / name
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "cobc.exe").write_text("")
    return home


def test_installer_folder_is_only_looked_in_on_windows(monkeypatch, tmp_path):
    monkeypatch.undo()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    _installed(tmp_path / "Programs", "GnuCOBOL 4.0")
    assert native_toolchain._installer_home() is None


def test_user_install_is_found_without_path(real_installer_home, tmp_path):
    real_installer_home.setenv("LOCALAPPDATA", str(tmp_path))
    home = _installed(tmp_path / "Programs", "GnuCOBOL 4.0")
    assert native_toolchain._installer_home() == home
    assert native_toolchain._found_home() == home
    assert (
        native_toolchain.home_source(home) == "installed, not on PATH in this terminal"
    )


def test_highest_version_folder_wins_and_empty_ones_are_skipped(
    real_installer_home, tmp_path
):
    real_installer_home.setenv("LOCALAPPDATA", str(tmp_path))
    programs = tmp_path / "Programs"
    _installed(programs, "GnuCOBOL 3.2")
    newest = _installed(programs, "GnuCOBOL 4.0")
    (programs / "GnuCOBOL 9.9").mkdir()
    assert native_toolchain._installer_home() == newest


def test_machine_install_is_found_after_the_user_one(real_installer_home, tmp_path):
    real_installer_home.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    real_installer_home.setenv("ProgramFiles", str(tmp_path / "pf"))
    machine = _installed(tmp_path / "pf", "GnuCOBOL 4.0")
    assert native_toolchain._installer_home() == machine


def test_no_install_folder_is_none(real_installer_home, tmp_path):
    real_installer_home.setenv("LOCALAPPDATA", str(tmp_path))
    assert native_toolchain._installer_home() is None


def test_cobc_on_path_wins_over_the_installer_folder(real_installer_home, tmp_path):
    real_installer_home.setenv("LOCALAPPDATA", str(tmp_path))
    _installed(tmp_path / "Programs", "GnuCOBOL 4.0")
    on_path = tmp_path / "on-path"
    real_installer_home.setattr(native_toolchain, "_path_home", lambda: on_path)
    assert native_toolchain._found_home() == on_path
    assert native_toolchain.home_source(on_path) == "cobc on PATH"


def test_installed_snapshot_qualifies_and_is_used(real_installer_home, tmp_path):
    """The all-in-one installer's cobc says `4.0+svn`: no `-` suffix, so it
    is a GnuCOBOL 3.2 or later and `auto` runs it natively."""
    real_installer_home.setenv("LOCALAPPDATA", str(tmp_path))
    home = _installed(tmp_path / "Programs", "GnuCOBOL 4.0")
    real_installer_home.setattr(
        native_toolchain,
        "_path_cobc_version",
        lambda _h: "cobc (GnuCOBOL) 4.0+svn.0",
    )
    found = native_toolchain.path_cobc()
    assert found is not None and found.qualifies
    assert native_toolchain.gnucobol_home() == home
    assert toolchain.decision().backend == "native"


def test_folder_version_sorting_is_numeric(real_installer_home, tmp_path):
    real_installer_home.setenv("LOCALAPPDATA", str(tmp_path))
    programs = tmp_path / "Programs"
    _installed(programs, "GnuCOBOL 9.0")
    newest = _installed(programs, "GnuCOBOL 10.0")
    assert native_toolchain._installer_home() == newest


def test_qualifying_installer_wins_over_old_cobc_on_path(real_installer_home, tmp_path):
    real_installer_home.setenv("LOCALAPPDATA", str(tmp_path))
    installer = _installed(tmp_path / "Programs", "GnuCOBOL 4.0")
    old_on_path = _installed(tmp_path, "old-cobc")
    real_installer_home.setattr(native_toolchain, "_path_home", lambda: old_on_path)
    real_installer_home.setattr(
        native_toolchain,
        "_path_cobc_version",
        lambda h: (
            "cobc (GnuCOBOL) 4.0+svn.0" if h == installer else "cobc (GnuCOBOL) 3.1.2"
        ),
    )
    found = native_toolchain.path_cobc()
    assert found is not None and found.qualifies and found.home == installer
    assert native_toolchain.gnucobol_home() == installer
    assert (
        native_toolchain.home_source(installer)
        == "installed, not on PATH in this terminal"
    )


def test_rejected_cobc_message_does_not_repeat_env_vars(monkeypatch, tmp_path):
    exe = ".exe" if sys.platform == "win32" else ""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / f"cobc{exe}").write_text("")
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: tmp_path)
    monkeypatch.setattr(
        native_toolchain, "_path_cobc_version", lambda _h: "cobc (GnuCOBOL) 3.1.2"
    )
    message = native_toolchain._missing_message()
    assert message.count("LUCILLE_MOCK_TOOLCHAIN=docker") == 1
    assert message.count(native_toolchain.HOME_ENV) == 1


def _downloadable(monkeypatch, key):
    pinned = gnucobol_download.Asset(key, f"gnucobol-3.2-{key}.tar.gz", "0" * 64)
    monkeypatch.setattr(gnucobol_download, "asset", lambda: pinned)


@pytest.mark.parametrize("key", ["linux-x64", "linux-arm64", "win32-x64"])
def test_a_downloadable_machine_is_told_to_run_setup(monkeypatch, key):
    _downloadable(monkeypatch, key)
    hint = gnucobol_download.setup_hint()
    assert hint == gnucobol_download.download_hint()
    assert hint.startswith("run `lu mock setup`")
    assert "GnuCOBOL 3.2" in hint
    assert ("gcc" in hint) is key.startswith("linux")
    message = native_toolchain._missing_message()
    assert hint in message
    assert "sudo apt" not in message
    daemon_hint = docker_toolchain._daemon_hint()
    assert hint in daemon_hint
    assert "can download" not in daemon_hint
    check = status.Check("daemon", "Docker daemon", status.DOWN, "not running")
    fix = doctor._fix_for(check)
    assert fix is not None
    assert fix.startswith("Start Docker, or ")
    assert hint in fix


def test_a_named_platform_still_gets_its_own_instruction(monkeypatch):
    _downloadable(monkeypatch, "linux-x64")
    assert "brew install gnucobol" in install_guide.install_hint("darwin")
    assert "sudo apt install gnucobol3" in install_guide.install_hint("linux")


def test_nothing_downloadable_means_no_download_hint():
    assert gnucobol_download.download_hint() is None
    assert gnucobol_download.setup_hint() == install_guide.install_hint()
