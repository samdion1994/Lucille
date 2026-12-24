"""Downloading the pinned GnuCOBOL tree (runtime/gnucobol_download.py).
Nothing here touches the network: `_fetch` is replaced by a copy of a
tarball built in the test, except where `_fetch` itself is under test,
which reads a `file://` URL."""

from __future__ import annotations

import errno
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from lucille.mock.runtime import gnucobol_download as dl

_EXE = ".exe" if sys.platform == "win32" else ""


def _tarball(
    path: Path,
    members: dict[str, bytes],
    links: dict[str, tuple[bytes, str]] | None = None,
) -> str:
    """A .tar.gz of `members` (name -> data) plus `links` (name ->
    (tarfile.SYMTYPE or LNKTYPE, target)); returns its sha256."""
    with tarfile.open(path, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
        for name, (kind, target) in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = kind
            info.linkname = target
            tar.addfile(info)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def release(monkeypatch, tmp_path):
    """A pinned asset for this machine whose download is a local tarball;
    returns a function (re)building that tarball and repinning it."""
    monkeypatch.setattr(dl, "toolchains_dir", lambda: tmp_path / "state")
    archive = tmp_path / "release.tar.gz"
    fetched: list[str] = []

    def build(
        members: dict[str, bytes] | None = None,
        sha256: str | None = None,
        links: dict[str, tuple[bytes, str]] | None = None,
    ):
        members = members or {f"gnucobol/bin/cobc{_EXE}": b"cobc"}
        actual = _tarball(archive, members, links)
        pinned = dl.Asset("test", "gnucobol-test.tar.gz", sha256 or actual)
        monkeypatch.setattr(dl, "asset", lambda: pinned)
        return pinned

    def fake_fetch(url: str, target: Path, timeout: int) -> None:
        fetched.append(url)
        shutil.copyfile(archive, target)

    monkeypatch.setattr(dl, "_fetch", fake_fetch)
    build.fetched = fetched  # type: ignore[attr-defined]
    return build


def test_platform_keys(monkeypatch):
    monkeypatch.setattr(dl.sys, "platform", "win32")
    assert dl.platform_key() == "win32-x64"
    monkeypatch.setattr(dl.sys, "platform", "linux")
    monkeypatch.setattr(dl.platform, "machine", lambda: "x86_64")
    assert dl.platform_key() == "linux-x64"
    monkeypatch.setattr(dl.platform, "machine", lambda: "aarch64")
    assert dl.platform_key() == "linux-arm64"
    monkeypatch.setattr(dl.platform, "machine", lambda: "riscv64")
    assert dl.platform_key() is None
    monkeypatch.setattr(dl.sys, "platform", "darwin")
    monkeypatch.setattr(dl.platform, "machine", lambda: "arm64")
    assert dl.platform_key() == "darwin-arm64"
    # No macOS tree yet: an asset() of None and the Homebrew hint.
    assert dl.asset() is None
    assert "brew install gnucobol" in dl.unsupported_reason()
    monkeypatch.setattr(dl.sys, "platform", "freebsd14")
    assert dl.platform_key() is None


def test_a_new_platform_is_one_manifest_entry(monkeypatch):
    monkeypatch.setattr(dl, "platform_key", lambda: "darwin-arm64")
    entry = dl.Asset("darwin-arm64", "gnucobol-3.2-darwin-arm64.tar.gz", "ab" * 32)
    monkeypatch.setitem(dl.ASSETS, "darwin-arm64", entry)
    assert dl.asset() is entry


def test_every_asset_is_named_after_its_platform():
    for key, asset in dl.ASSETS.items():
        assert asset.platform == key
        assert asset.filename == f"gnucobol-{dl.GNUCOBOL_VERSION}-{key}.tar.gz"
        assert asset.url.startswith(f"{dl.RELEASE_URL}/")
        assert dl.RELEASE_TAG in asset.url


def test_every_hash_is_pinned_once_the_release_is_published():
    hashes = [asset.sha256 for asset in dl.ASSETS.values()]
    for value in hashes:
        assert value == "" or re.fullmatch(r"[0-9a-f]{64}", value), value
    if dl.RELEASE_PUBLISHED:
        assert all(hashes), f"{dl.RELEASE_TAG} is published but a hash is empty"


def test_python_without_the_tar_data_filter_is_refused(release, monkeypatch):
    release()
    monkeypatch.delattr(tarfile, "data_filter")
    with pytest.raises(dl.DownloadError, match="3.11.4"):
        dl.install()
    assert dl.installed_home() is None


def test_an_unpinned_asset_is_never_downloaded(monkeypatch):
    monkeypatch.setattr(dl, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(
        dl, "ASSETS", {"linux-x64": dl.Asset("linux-x64", "x.tar.gz", sha256="")}
    )
    assert dl.asset() is None
    assert "no GnuCOBOL tree pinned" in dl.unsupported_reason()
    with pytest.raises(dl.DownloadError, match="pinned"):
        dl.install()


def test_install_verifies_unpacks_and_reports(release):
    release()
    lines: list[str] = []
    home = dl.install(log=lines.append)
    assert home == dl.install_root() / "gnucobol"
    assert dl.installed_home() == home
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert lines[0].startswith("downloading GnuCOBOL")
    assert str(home) in lines[-1]
    # Nothing but the tree, its completion marker and the lock file.
    assert sorted(p.name for p in dl.install_root().iterdir()) == [
        ".install.lock",
        "gnucobol",
        dl.MARKER,
    ]


def test_a_tree_in_place_is_kept_unless_forced(release):
    release()
    dl.install()
    dl.install()
    assert len(release.fetched) == 1
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    home = dl.install(force=True)
    assert len(release.fetched) == 2
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"newer"


def test_a_hash_mismatch_is_refused_and_installs_nothing(release):
    release(sha256="0" * 64)
    with pytest.raises(dl.DownloadError, match="refusing"):
        dl.install()
    assert dl.installed_home() is None


def test_an_archive_escaping_its_folder_is_refused(release, tmp_path):
    release({"../escaped": b"x", f"gnucobol/bin/cobc{_EXE}": b"cobc"})
    with pytest.raises(dl.DownloadError, match="could not unpack"):
        dl.install()
    assert not (dl.install_root() / "escaped").exists()
    assert dl.installed_home() is None


def test_an_archive_without_cobc_is_refused(release):
    release({"gnucobol/README.txt": b"empty"})
    with pytest.raises(dl.DownloadError, match="no gnucobol/bin/cobc"):
        dl.install()


def test_fetch_writes_the_url_body(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"payload")
    target = tmp_path / "target.bin"
    dl._fetch(source.as_uri(), target, timeout=5)
    assert target.read_bytes() == b"payload"


def test_fetch_refuses_a_body_over_the_limit(tmp_path):
    source = tmp_path / "big.tar.gz"
    source.write_bytes(b"x" * 1000)
    target = tmp_path / "out"
    with pytest.raises(dl.DownloadError, match="refusing it"):
        dl._fetch(source.as_uri(), target, timeout=5, limit=999)
    dl._fetch(source.as_uri(), target, timeout=5, limit=1000)
    assert target.stat().st_size == 1000


def test_fetch_refuses_a_long_content_length_before_reading(tmp_path):
    class Response:
        headers = {"Content-Length": "2000"}

        def read(self, _size):
            raise AssertionError("the body must not be read")

    with pytest.raises(dl.DownloadError, match="2000 bytes"):
        dl._copy_capped(Response(), io.BytesIO(), "https://example.invalid/x", 1000)


def test_fetch_failure_is_a_download_error(tmp_path):
    with pytest.raises(dl.DownloadError, match="could not download"):
        dl._fetch((tmp_path / "missing").as_uri(), tmp_path / "t", timeout=5)


# --- a locked, atomic install (review item 2)


def _plant_tree(root: Path, cobc: bytes, marker: str | None) -> Path:
    home = root / "gnucobol"
    (home / "bin").mkdir(parents=True, exist_ok=True)
    (home / "bin" / f"cobc{_EXE}").write_bytes(cobc)
    if marker is not None:
        (root / dl.MARKER).write_text(marker)
    return home


def test_a_tree_without_its_marker_is_not_installed(release):
    """A half-deleted or interrupted tree still has bin/cobc; without the
    marker written last it is not accepted, and install replaces it."""
    release()
    root = dl.install_root()
    _plant_tree(root, b"half", marker=None)
    assert dl.installed_home() is None
    home = dl.install()
    assert len(release.fetched) == 1
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert dl.installed_home() == home


def test_an_install_that_loses_the_race_reuses_the_winners_tree(release, monkeypatch):
    release()
    root = dl.install_root()
    root.mkdir(parents=True)
    waiting = threading.Event()
    real_try_lock = dl._try_lock

    def try_lock(fd: int) -> bool:
        got = real_try_lock(fd)
        if not got:
            waiting.set()
        return got

    monkeypatch.setattr(dl, "_try_lock", try_lock)
    monkeypatch.setattr(dl, "_LOCK_POLL_SECONDS", 0.01)
    outcome: dict[str, object] = {}

    def loser() -> None:
        try:
            outcome["home"] = dl.install()
        except BaseException as exc:  # surfaced by the asserts below
            outcome["error"] = exc

    with dl._install_lock(root, timeout=5):  # the winner holds the lock
        thread = threading.Thread(target=loser)
        thread.start()
        assert waiting.wait(5), "the second install never waited on the lock"
        # The winner finishes while the loser waits.
        _plant_tree(root, b"winner", marker="winner")
    thread.join(10)
    assert "error" not in outcome, outcome
    assert outcome["home"] == root / "gnucobol"
    assert release.fetched == []
    assert (root / "gnucobol" / "bin" / f"cobc{_EXE}").read_bytes() == b"winner"


def test_a_forced_install_reuses_a_rebuild_finished_while_it_waited(
    release, monkeypatch
):
    release()
    dl.install()
    real_lock = dl._install_lock

    @contextmanager
    def lock_after_a_rival_rebuild(lock_root: Path, timeout: float, log=None):
        with real_lock(lock_root, timeout, log):
            _plant_tree(lock_root, b"rival", marker="rival rebuild")
            yield

    monkeypatch.setattr(dl, "_install_lock", lock_after_a_rival_rebuild)
    home = dl.install(force=True)
    assert len(release.fetched) == 1
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"rival"


def test_waiting_too_long_for_the_lock_is_a_download_error(release):
    release()
    root = dl.install_root()
    root.mkdir(parents=True)
    with (
        dl._install_lock(root, timeout=5),
        pytest.raises(
            dl.DownloadError, match="timed out after 0s waiting for another install"
        ),
    ):
        dl.install(lock_timeout=0)
    assert release.fetched == []


def _failing_rename(monkeypatch, fails):
    real_rename = Path.rename

    def rename(self: Path, target):
        if fails(self, Path(target)):
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)


def test_an_old_tree_that_cannot_move_aside_is_kept(release, monkeypatch):
    """The rebuild-while-cobc.exe-runs case on Windows: the old tree cannot
    be renamed. That is a DownloadError (not a raw OSError) and the old,
    complete tree stays installed."""
    release()
    old = dl.install()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    _failing_rename(monkeypatch, lambda src, dst: src == old)
    with pytest.raises(dl.DownloadError, match="could not install GnuCOBOL"):
        dl.install(force=True)
    assert dl.installed_home() == old
    assert (old / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"


def test_a_new_tree_that_cannot_move_in_restores_the_old_one(release, monkeypatch):
    release()
    old = dl.install()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    _failing_rename(
        monkeypatch, lambda src, dst: dst == old and "unpacked" in src.parts
    )
    with pytest.raises(dl.DownloadError, match="Access is denied"):
        dl.install(force=True)
    assert dl.installed_home() == old
    assert (old / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert not list(dl.install_root().glob(".old-*"))


def test_leftovers_of_a_crashed_install_are_cleared(release):
    release()
    root = dl.install_root()
    for name in (".old-deadbeef", ".download-xyz"):
        (root / name / "bin").mkdir(parents=True)
    dl.install()
    assert not list(root.glob(".old-*"))
    assert not list(root.glob(".download-*"))


def test_native_install_turns_a_filesystem_error_into_a_toolchain_error(
    release, monkeypatch
):
    from lucille.mock.runtime import native_toolchain

    release()
    monkeypatch.delenv(native_toolchain.HOME_ENV, raising=False)
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: None)
    monkeypatch.setattr(native_toolchain, "_installer_home", lambda: None)
    monkeypatch.setattr(
        dl, "_swap_in", lambda *a: (_ for _ in ()).throw(OSError(39, "not empty"))
    )
    with pytest.raises(native_toolchain.ToolchainNotAvailableError, match="not empty"):
        native_toolchain.install()


# --- hostile archives (review item 7)


@pytest.mark.parametrize(
    "link",
    [
        (tarfile.SYMTYPE, "../../../outside"),
        (tarfile.SYMTYPE, "/etc/passwd"),
        (tarfile.LNKTYPE, "../outside"),
    ],
    ids=["symlink-escaping", "symlink-absolute", "hardlink-escaping"],
)
def test_an_archive_linking_outside_its_folder_is_refused(release, link):
    release(links={"gnucobol/lib/evil": link})
    with pytest.raises(dl.DownloadError, match="could not unpack"):
        dl.install()
    assert dl.installed_home() is None
    assert not (dl.install_root() / "outside").exists()


def test_an_absolute_member_never_lands_at_its_absolute_path(release, tmp_path):
    target = tmp_path / "abs-target"
    release(
        {
            target.as_posix(): b"planted",
            f"gnucobol/bin/cobc{_EXE}": b"cobc",
        }
    )
    try:
        dl.install()  # POSIX: the data filter strips the leading "/"
    except dl.DownloadError as exc:  # Windows: "C:/..." is refused outright
        assert "could not unpack" in str(exc)
    assert not target.exists()


def test_a_malicious_archive_with_a_bad_hash_is_never_unpacked(release, monkeypatch):
    """The sha256 check runs before extraction: a tampered archive never
    reaches tarfile at all."""
    release(
        {"../escaped": b"x", f"gnucobol/bin/cobc{_EXE}": b"cobc"},
        sha256="0" * 64,
        links={"gnucobol/lib/evil": (tarfile.SYMTYPE, "/etc/passwd")},
    )
    monkeypatch.setattr(
        dl, "_extract", lambda *a: pytest.fail("extracted before the hash check")
    )
    with pytest.raises(dl.DownloadError, match="refusing"):
        dl.install()
    assert not (dl.install_root() / "escaped").exists()
    assert dl.installed_home() is None


# --- review round 2: lock errors, waiting, crash recovery, hints


def test_contention_errnos_mean_busy_others_are_raised(monkeypatch):
    for busy in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
        monkeypatch.setattr(
            dl, "_lock_nb", lambda fd, e=busy: (_ for _ in ()).throw(OSError(e, "busy"))
        )
        assert dl._try_lock(0) is False
    monkeypatch.setattr(
        dl, "_lock_nb", lambda fd: (_ for _ in ()).throw(OSError(errno.ENOLCK, "nolck"))
    )
    with pytest.raises(OSError, match="nolck"):
        dl._try_lock(0)


def test_a_file_system_without_locks_fails_fast(release, monkeypatch):
    """Review S2: ENOLCK (NFS without lockd) is not contention: no
    30-minute wait, a DownloadError saying why and what to do."""
    release()
    monkeypatch.setattr(
        dl,
        "_lock_nb",
        lambda fd: (_ for _ in ()).throw(OSError(errno.ENOLCK, "No locks available")),
    )
    with pytest.raises(dl.DownloadError, match="does not support file locks") as exc:
        dl.install(lock_timeout=3600)
    assert "LUCILLE_MOCK_GNUCOBOL_HOME" in str(exc.value)
    assert release.fetched == []


def test_a_waiting_install_says_who_it_waits_for(release, monkeypatch):
    """Review S3: a waiter names the holder's pid and the lock, says how
    to clear it, then reports progress."""
    release()
    root = dl.install_root()
    root.mkdir(parents=True)
    monkeypatch.setattr(dl, "_LOCK_POLL_SECONDS", 0.01)
    monkeypatch.setattr(dl, "_LOCK_PROGRESS_SECONDS", 0.05)
    lines: list[str] = []
    with (
        dl._install_lock(root, timeout=5),
        pytest.raises(dl.DownloadError, match="timed out"),
    ):
        dl.install(lock_timeout=0.3, log=lines.append)
    assert f"pid {os.getpid()}" in lines[0]
    assert str(root / ".install.lock") in lines[0]
    # The holder is this very process: never tell the user to stop it
    # (review N-b).
    assert "in this process" in lines[0]
    assert "stop it" not in lines[0]
    assert any(line.startswith("still waiting") for line in lines[1:])
    # The owner file goes with the lock.
    assert not (root / ".install.owner").exists()


def test_a_failed_unlock_does_not_mask_the_install(release, monkeypatch):
    """Review N6."""
    release()
    monkeypatch.setattr(
        dl, "_unlock", lambda fd: (_ for _ in ()).throw(OSError(errno.EBADF, "bad fd"))
    )
    home = dl.install()
    assert dl.installed_home() == home


def test_a_crash_between_the_swap_renames_keeps_the_old_tree(release, monkeypatch):
    """Review N3: the complete old tree renamed aside is restored, not
    deleted, when no tree is in place -- offline too."""
    release()
    home = dl.install()
    root = dl.install_root()
    home.rename(root / ".old-0123456789ab")
    (root / dl.MARKER).unlink()
    assert dl.installed_home() is None
    monkeypatch.setattr(
        dl, "_fetch", lambda *a: (_ for _ in ()).throw(dl.DownloadError("offline"))
    )
    assert dl.install() == home
    assert dl.installed_home() == home
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert not list(root.glob(".old-*"))


def test_an_incomplete_tree_is_set_aside_as_stale_and_never_restored(release):
    release()
    root = dl.install_root()
    _plant_tree(root, b"half", marker=None)
    (root / ".stale-0123456789ab" / "bin").mkdir(parents=True)
    (root / ".stale-0123456789ab" / "bin" / f"cobc{_EXE}").write_bytes(b"stale")
    home = dl.install()
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert not list(root.glob(".stale-*"))
    assert not list(root.glob(".old-*"))


def test_access_denied_says_what_to_close(release, monkeypatch):
    """Review N5: WinError 5 on a rebuild while cobc.exe runs."""
    release()
    old = dl.install()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    _failing_rename(monkeypatch, lambda src, dst: src == old)
    with pytest.raises(dl.DownloadError, match="close it and retry"):
        dl.install(force=True)


def test_a_killed_lock_holder_releases_the_lock(tmp_path):
    """Review N7: the OS drops the lock when its holder dies, so no lock
    file can go stale."""
    root = tmp_path / "root"
    root.mkdir()
    import queue
    import threading as _threading

    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "from pathlib import Path\n"
            "from lucille.mock.runtime import gnucobol_download as dl\n"
            "with dl._install_lock(Path(sys.argv[1]), timeout=5):\n"
            "    print('locked', flush=True)\n"
            "    time.sleep(60)\n",
            str(root),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        lines: queue.Queue[str] = queue.Queue()
        _threading.Thread(
            target=lambda: lines.put(holder.stdout.readline()), daemon=True
        ).start()
        try:
            first = lines.get(timeout=60)
        except queue.Empty:
            holder.kill()
            pytest.fail("the lock holder never said it was locked")
        if first.strip() != "locked":
            holder.kill()
            pytest.fail(f"the lock holder failed: {holder.communicate()[1]}")
        with pytest.raises(dl.DownloadError, match="timed out"):
            with dl._install_lock(root, timeout=0.2):
                pass
        holder.kill()
        holder.wait(10)
        with dl._install_lock(root, timeout=10):
            pass
    finally:
        holder.kill()
        holder.wait(10)
        # Closed here, or -W error fails on the unclosed pipes' warning.
        for pipe in (holder.stdout, holder.stderr):
            if pipe is not None:
                pipe.close()


# --- review round 3


def test_another_process_holding_the_lock_is_named_with_how_to_free_it(tmp_path):
    (tmp_path / ".install.owner").write_text("4242")
    message = dl._waiting_message(tmp_path)
    assert "another lucille (pid 4242)" in message
    assert "stop it" in message


def test_a_half_deleted_aside_tree_is_never_restored(release, monkeypatch):
    """Review F1: deleting the tree set aside is interrupted after `lib/`
    went but `bin/cobc` stayed. It must never come back as a trusted
    install."""
    tree = {
        f"gnucobol/bin/cobc{_EXE}": b"cobc",
        "gnucobol/lib/libcob.so": b"lib",
    }
    release(tree)
    dl.install()
    release({**tree, f"gnucobol/bin/cobc{_EXE}": b"newer"})

    real_rmtree = shutil.rmtree

    def is_the_old_tree(path: Path) -> bool:
        try:
            return (path / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
        except OSError:
            return False

    def interrupted_rmtree(path, *args, **kwargs):
        # Keyed on the tree being deleted (the old one set aside), whatever
        # it is named at that point, so the pre-fix `.old-*` rmtree is hit.
        if not is_the_old_tree(Path(path)):
            return real_rmtree(path, *args, **kwargs)
        real_rmtree(Path(path) / "lib", ignore_errors=True)  # then stops
        return None

    monkeypatch.setattr(dl.shutil, "rmtree", interrupted_rmtree)
    home = dl.install(force=True)
    monkeypatch.setattr(dl.shutil, "rmtree", real_rmtree)
    root = dl.install_root()
    # The user deletes the tree to force a fresh install, offline.
    shutil.rmtree(home)
    monkeypatch.setattr(
        dl, "_fetch", lambda *a: (_ for _ in ()).throw(dl.DownloadError("offline"))
    )
    with pytest.raises(dl.DownloadError, match="offline"):
        dl.install()
    assert dl.installed_home() is None
    assert not list(root.glob(".old-*"))


def test_an_aside_tree_that_cannot_be_renamed_stale_stays_whole(release, monkeypatch):
    """`_discard` never deletes under the `.old-*` name: when renaming it
    `.stale-*` fails, the tree is left whole rather than half-deleted."""
    release({f"gnucobol/bin/cobc{_EXE}": b"cobc", "gnucobol/lib/x": b"lib"})
    home = dl.install()
    root = dl.install_root()
    aside = root / ".old-0123456789ab"
    home.rename(aside)
    _failing_rename(monkeypatch, lambda src, dst: src == aside)
    dl._discard(aside, root)
    assert (aside / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert (aside / "lib" / "x").read_bytes() == b"lib"
    assert not list(root.glob(".stale-*"))


class _Crash(BaseException):
    """A crash (power loss, kill -9) simulated mid-install."""


def _crash_before_the_marker(monkeypatch) -> None:
    """Make the next `_swap_in` stop right after the rename-in, as a crash
    between it and the marker write would. One shot."""
    real_write_text = Path.write_text
    crashed: list[bool] = []

    def write_text(self: Path, *args, **kwargs):
        if self.name == dl.MARKER and not crashed:
            crashed.append(True)
            raise _Crash
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)


def test_a_crash_before_the_marker_keeps_the_verified_tree(release, monkeypatch):
    """Review N-c: the new tree is in place, verified, but the crash came
    before the marker. It is adopted, not downloaded again (offline)."""
    release()
    _crash_before_the_marker(monkeypatch)
    with pytest.raises(_Crash):
        dl.install()
    root = dl.install_root()
    home = root / "gnucobol"
    assert (home / dl._VERIFIED).is_file()
    assert dl.installed_home() is None
    monkeypatch.setattr(
        dl, "_fetch", lambda *a: (_ for _ in ()).throw(dl.DownloadError("offline"))
    )
    assert dl.install() == home
    assert dl.installed_home() == home
    assert not (home / dl._VERIFIED).exists()  # adopted: back to a normal tree


def test_a_completed_install_drops_its_verified_sentinel(release):
    """Review F3: the sentinel only spans the rename-in to marker window."""
    release()
    home = dl.install()
    assert not (home / dl._VERIFIED).exists()
    assert dl.installed_home() == home


def test_a_half_deleted_tree_without_its_marker_is_not_adopted(release, monkeypatch):
    """Review F3: a completed install later half-deleted (marker gone first,
    then `lib/`, `bin/cobc` left) is never adopted, offline included."""
    release({f"gnucobol/bin/cobc{_EXE}": b"cobc", "gnucobol/lib/x": b"lib"})
    home = dl.install()
    root = dl.install_root()
    (root / dl.MARKER).unlink()
    shutil.rmtree(home / "lib")
    monkeypatch.setattr(
        dl, "_fetch", lambda *a: (_ for _ in ()).throw(dl.DownloadError("offline"))
    )
    with pytest.raises(dl.DownloadError, match="offline"):
        dl.install()
    assert dl.installed_home() is None


def test_a_failed_sentinel_write_keeps_the_old_tree(release, monkeypatch):
    """Review N-i: the sentinel is written before anything moves, so a
    failure there (a full disk) leaves the old tree installed."""
    release()
    old = dl.install()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    real_write_text = Path.write_text

    def write_text(self: Path, *args, **kwargs):
        if self.name == dl._VERIFIED:
            raise OSError(errno.ENOSPC, "No space left on device", str(self))
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)
    with pytest.raises(dl.DownloadError, match="No space left"):
        dl.install(force=True)
    assert dl.installed_home() == old
    assert (old / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert not list(dl.install_root().glob(".old-*"))


def test_a_tree_verified_for_another_asset_is_not_adopted(release):
    release()
    home = dl.install()
    root = dl.install_root()
    (root / dl.MARKER).unlink()
    (home / dl._VERIFIED).write_text("0" * 64)
    dl.install()
    assert len(release.fetched) == 2  # downloaded again


def test_a_forced_install_after_a_crashed_swap_still_rebuilds(release):
    """Review N-d: restoring the tree a crash left aside is recovery, not
    someone else's rebuild, so `setup --rebuild` still rebuilds."""
    release()
    home = dl.install()
    root = dl.install_root()
    home.rename(root / ".old-0123456789ab")
    (root / dl.MARKER).unlink()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    rebuilt = dl.install(force=True)
    assert len(release.fetched) == 2
    assert (rebuilt / "bin" / f"cobc{_EXE}").read_bytes() == b"newer"


# --- a stale sentinel next to a completed marker (review S1 of b717451)


def _offline(monkeypatch) -> None:
    monkeypatch.setattr(
        dl, "_fetch", lambda *a: (_ for _ in ()).throw(dl.DownloadError("offline"))
    )


def _half_delete_then_install_offline(home: Path, monkeypatch) -> None:
    """Review F3's route: the marker goes, then `lib/`, `bin/cobc` stays.
    An offline install must refuse the tree rather than adopt it."""
    (dl.install_root() / dl.MARKER).unlink()
    shutil.rmtree(home / "lib")
    _offline(monkeypatch)
    with pytest.raises(dl.DownloadError, match="offline"):
        dl.install()
    assert dl.installed_home() is None


def _crash_in_the_next_sentinel_drop(monkeypatch) -> None:
    real_drop = dl._drop_sentinel
    crashed: list[bool] = []

    def drop(home: Path) -> None:
        if not crashed:
            crashed.append(True)
            raise _Crash
        real_drop(home)

    monkeypatch.setattr(dl, "_drop_sentinel", drop)


_LIB_TREE = {f"gnucobol/bin/cobc{_EXE}": b"cobc", "gnucobol/lib/x": b"lib"}


def test_a_crash_between_the_marker_and_the_sentinel_drop_is_cleaned_up(
    release, monkeypatch
):
    """S1 (a): the marker is written, then a crash before the sentinel is
    dropped. The next look at the install drops it, so a later half-delete
    is never adopted."""
    release(_LIB_TREE)
    _crash_in_the_next_sentinel_drop(monkeypatch)
    with pytest.raises(_Crash):
        dl.install()
    home = dl.install_root() / "gnucobol"
    assert (home / dl._VERIFIED).is_file()
    assert dl.install() == home  # a normal run, the tree is in place
    assert not (home / dl._VERIFIED).exists()
    _half_delete_then_install_offline(home, monkeypatch)


def test_a_crash_after_adopting_a_tree_is_cleaned_up(release, monkeypatch):
    """S1 (a), adoption: the marker is written for a verified tree, then a
    crash before its sentinel is dropped."""
    release(_LIB_TREE)
    _crash_before_the_marker(monkeypatch)
    with pytest.raises(_Crash):
        dl.install()
    _crash_in_the_next_sentinel_drop(monkeypatch)
    with pytest.raises(_Crash):
        dl.install()  # adopts: marker written, then the crash
    home = dl.install_root() / "gnucobol"
    assert (home / dl._VERIFIED).is_file()
    assert dl.install() == home
    assert not (home / dl._VERIFIED).exists()
    assert len(release.fetched) == 1
    _half_delete_then_install_offline(home, monkeypatch)


def test_a_sentinel_whose_unlink_was_blocked_is_cleaned_up(release, monkeypatch):
    """S1 (b): an antivirus scan holds the fresh sentinel, so the unlink
    after the marker fails. It is never fatal, and a later run drops it."""
    release(_LIB_TREE)
    real_unlink = Path.unlink

    def unlink(self: Path, *args, **kwargs):
        if self.name == dl._VERIFIED:
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    home = dl.install()
    assert dl.installed_home() == home  # still never fatal
    assert (home / dl._VERIFIED).is_file()
    monkeypatch.setattr(Path, "unlink", real_unlink)  # the scan is over
    assert dl.install() == home
    assert not (home / dl._VERIFIED).exists()
    _half_delete_then_install_offline(home, monkeypatch)


def test_a_tree_installed_with_a_permanent_sentinel_is_cleaned_up(release, monkeypatch):
    """S1 (c): trees installed between 95b189e and b717451 kept their
    sentinel for good. The read-only `installed_home` leaves it; the
    no-op `install` of a tree in place drops it."""
    pinned = release(_LIB_TREE)
    home = dl.install()
    (home / dl._VERIFIED).write_text(pinned.sha256, encoding="utf-8")
    assert dl.installed_home() == home
    assert (home / dl._VERIFIED).is_file()  # the probe writes nothing
    assert dl.install() == home
    assert not (home / dl._VERIFIED).exists()
    _half_delete_then_install_offline(home, monkeypatch)


def _no_home_but_the_download(monkeypatch) -> None:
    from lucille.mock.runtime import native_toolchain

    monkeypatch.delenv(native_toolchain.HOME_ENV, raising=False)
    monkeypatch.setattr(native_toolchain, "_path_home", lambda: None)
    monkeypatch.setattr(native_toolchain, "_installer_home", lambda: None)


def test_setup_with_a_tree_in_place_drops_a_stale_sentinel(release, monkeypatch):
    """S1 (c) through `lu mock setup` / `ensure_toolchain`: the tree in
    place goes through `install`'s no-op return, which drops it."""
    from lucille.mock.runtime import native_toolchain

    pinned = release(_LIB_TREE)
    home = dl.install()
    (home / dl._VERIFIED).write_text(pinned.sha256, encoding="utf-8")
    _no_home_but_the_download(monkeypatch)
    assert native_toolchain.install() == home
    assert not (home / dl._VERIFIED).exists()
    assert len(release.fetched) == 1


def test_the_doctor_and_dashboard_probe_writes_nothing(release, monkeypatch):
    """Review S1 of 4c9400a: `gnucobol_home` and what `doctor` and the
    dashboard derive from it are read-only, a stale sentinel included."""
    from lucille.mock.runtime import native_toolchain

    pinned = release(_LIB_TREE)
    home = dl.install()
    (home / dl._VERIFIED).write_text(pinned.sha256, encoding="utf-8")
    _no_home_but_the_download(monkeypatch)

    def no_write(*args, **kwargs):
        raise AssertionError(f"the probe wrote: {args}")

    with pytest.MonkeyPatch.context() as writes:
        for owner, name in (
            (Path, "unlink"),
            (Path, "rename"),
            (Path, "replace"),
            (Path, "write_text"),
            (Path, "write_bytes"),
            (Path, "mkdir"),
            (Path, "touch"),
            (os, "remove"),
            (os, "unlink"),
            (os, "rename"),
            (os, "replace"),
            (os, "open"),
            (shutil, "rmtree"),
        ):
            writes.setattr(owner, name, no_write)
        assert native_toolchain.gnucobol_home() == home
        source = native_toolchain.home_source(home)
        assert source == "downloaded by lu mock setup"
        assert native_toolchain._relocated(home)
        assert dl.installed_home() == home
    assert (home / dl._VERIFIED).is_file()


def test_a_stale_sentinel_is_left_while_another_install_holds_the_lock(release):
    """The no-op `install` never waits for the lock to drop a sentinel, and
    never drops it without the lock (a forced install may be moving a new
    tree in): the holder deals with it, or the next run does."""
    pinned = release(_LIB_TREE)
    home = dl.install()
    root = dl.install_root()
    (home / dl._VERIFIED).write_text(pinned.sha256, encoding="utf-8")
    with dl._install_lock(root, timeout=5):
        assert dl.install(lock_timeout=0) == home
        assert (home / dl._VERIFIED).is_file()
    assert dl.install() == home
    assert not (home / dl._VERIFIED).exists()


def test_restore_never_trusts_a_sentinel_next_to_a_marker(release):
    """A marked tree whose cobc is gone, sentinel included: `_restore_aside`
    deletes the sentinel and adopts nothing."""
    pinned = release()
    home = dl.install()
    root = dl.install_root()
    (home / "bin" / f"cobc{_EXE}").unlink()
    (home / dl._VERIFIED).write_text(pinned.sha256, encoding="utf-8")
    assert dl._restore_aside(root) is False
    assert not (home / dl._VERIFIED).exists()


# --- a double fault while putting a tree back (review N1 of b717451)


def _aside_only(release) -> Path:
    """A complete tree renamed aside by a crashed swap, nothing in place."""
    release()
    home = dl.install()
    root = dl.install_root()
    home.rename(root / ".old-0123456789ab")
    (root / dl.MARKER).unlink()
    return home


def test_a_crash_while_restoring_an_aside_tree_keeps_it_usable(release, monkeypatch):
    """N1: the restore is itself interrupted. The marker goes before the
    rename, so the `.old-*` tree is still there to restore offline."""
    home = _aside_only(release)
    _crash_before_the_marker(monkeypatch)
    with pytest.raises(_Crash):
        dl.install()
    _offline(monkeypatch)
    assert dl.install() == home
    assert dl.installed_home() == home
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"


def test_a_crash_while_putting_back_the_old_tree_keeps_it_usable(release, monkeypatch):
    """N1: the new tree cannot move in, then a crash while the old one is
    put back. It is restored offline on the next run."""
    release()
    old = dl.install()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    _failing_rename(
        monkeypatch, lambda src, dst: dst == old and "unpacked" in src.parts
    )
    _crash_before_the_marker(monkeypatch)
    with pytest.raises(_Crash):
        dl.install(force=True)
    _offline(monkeypatch)
    assert dl.install() == old
    assert (old / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"


def test_a_failed_marker_rewrite_leaves_the_old_tree_restorable(release, monkeypatch):
    """N1: the old tree's marker cannot be rewritten after a failed swap.
    The tree stays `.old-*` (not in place without a marker) and the next
    run restores it offline."""
    release()
    old = dl.install()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    _failing_rename(
        monkeypatch, lambda src, dst: dst == old and "unpacked" in src.parts
    )
    real_write_text = Path.write_text

    def write_text(self: Path, *args, **kwargs):
        if self.name == dl.MARKER:
            raise OSError(errno.ENOSPC, "No space left on device", str(self))
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)
    with pytest.raises(dl.DownloadError, match="Access is denied"):
        dl.install(force=True)
    monkeypatch.setattr(Path, "write_text", real_write_text)
    _offline(monkeypatch)
    assert dl.install() == old
    assert (old / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"


def test_an_unreadable_marker_leaves_the_old_tree_aside(release, monkeypatch):
    """Review N1 of 4c9400a: the old marker could not be read before the
    swap, so `_put_back` has none to rewrite. The whole old tree stays
    `.old-*` (never in place without a marker) and is restored offline."""
    release()
    old = dl.install()
    root = dl.install_root()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    with pytest.MonkeyPatch.context() as faults:
        _failing_rename(faults, lambda src, dst: dst == old and "unpacked" in src.parts)
        faults.setattr(dl, "_marker_token", lambda _root: None)
        with pytest.raises(dl.DownloadError, match="Access is denied"):
            dl.install(force=True)
    assert not old.exists()
    assert len(list(root.glob(".old-*"))) == 1
    _offline(monkeypatch)
    assert dl.install() == old
    assert (old / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert not list(root.glob(".old-*"))


def _crash_moving_an_aside_tree_back(monkeypatch, also=None) -> None:
    """One crash in the rename of an `.old-*` back to `gnucobol` (after its
    marker was written); `also(src, dst)` names renames that fail."""
    real_rename = Path.rename
    crashed: list[bool] = []

    def rename(self: Path, target):
        dst = Path(target)
        if also is not None and also(self, dst):
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        if self.name.startswith(".old-") and dst.name == "gnucobol" and not crashed:
            crashed.append(True)
            raise _Crash
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)


def test_a_crash_after_the_restore_marker_keeps_the_aside_tree(release, monkeypatch):
    """Review N3 of 4c9400a: the restore writes its marker, then crashes
    before the rename. A marker with no tree and the `.old-*` remain, and
    the next run restores it offline."""
    home = _aside_only(release)
    root = dl.install_root()
    _crash_moving_an_aside_tree_back(monkeypatch)
    with pytest.raises(_Crash):
        dl.install()
    assert (root / dl.MARKER).is_file()
    assert not home.exists()
    assert len(list(root.glob(".old-*"))) == 1
    _offline(monkeypatch)
    assert dl.install() == home
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"


def test_a_crash_after_putting_back_the_marker_keeps_the_old_tree(release, monkeypatch):
    """Review N3 of 4c9400a: the new tree cannot move in, `_put_back`
    rewrites the old marker, then crashes before the rename back."""
    release()
    old = dl.install()
    root = dl.install_root()
    release({f"gnucobol/bin/cobc{_EXE}": b"newer"})
    _crash_moving_an_aside_tree_back(
        monkeypatch, also=lambda src, dst: dst == old and "unpacked" in src.parts
    )
    with pytest.raises(_Crash):
        dl.install(force=True)
    assert (root / dl.MARKER).is_file()
    assert not old.exists()
    assert len(list(root.glob(".old-*"))) == 1
    _offline(monkeypatch)
    assert dl.install() == old
    assert (old / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"


def test_an_unusable_tree_next_to_a_whole_aside_one_restores_it(release, monkeypatch):
    """Review P1/N2 of 4c9400a: a tree in place that is neither marked nor
    adoptable, next to a whole `.old-*`. The `.old-*` is restored rather
    than cleared before a download, so offline still has a tree, and the
    unusable tree set aside is deleted: `install` returns before
    `_clear_leftovers`, and every later run returns before the lock."""
    home = _aside_only(release)
    root = dl.install_root()
    _plant_tree(root, b"half", marker=None)
    _offline(monkeypatch)
    assert dl.install() == home
    assert (home / "bin" / f"cobc{_EXE}").read_bytes() == b"cobc"
    assert not list(root.glob(".old-*"))
    assert not list(root.glob(".stale-*"))


@pytest.mark.parametrize(
    ("system", "machine", "key"),
    [
        ("linux", "x86_64", "linux-x64"),
        ("linux", "aarch64", "linux-arm64"),
        ("win32", "AMD64", "win32-x64"),
        ("win32", "ARM64", "win32-x64"),
    ],
)
def test_linux_and_windows_machines_each_have_a_tree(monkeypatch, system, machine, key):
    monkeypatch.setattr(dl.sys, "platform", system)
    monkeypatch.setattr(dl.platform, "machine", lambda: machine)
    assert dl.platform_key() == key
    assert key in dl.ASSETS
    assert dl.asset() == dl.ASSETS[key]
