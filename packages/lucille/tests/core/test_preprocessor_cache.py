"""Persistent result caching for explicitly registered preprocessors."""

from __future__ import annotations

import importlib
import logging
import os
import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lucille.core import preprocessor_cache, preprocessors
from lucille.core.preprocessor_cache import CacheStore


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(preprocessors.DISABLE_ENV, raising=False)
    if os.name == "nt":
        monkeypatch.setattr(
            preprocessor_cache, "_private_cache_supported", lambda: True
        )
    preprocessors.clear_caches()
    yield
    preprocessors.clear_caches()


def _project(root: Path, hook: str, *, dependencies: str = "dependencies = []") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "lucille.toml").write_text(
        f'[preprocess]\nmodules = ["hook.py"]\n{dependencies}\n'
    )
    (root / "hook.py").write_text(hook)
    return root / "source.cbl"


def _counter_hook() -> str:
    return (
        "calls = 0\n"
        "def preprocess(text, path):\n"
        "    global calls\n"
        "    calls += 1\n"
        "    return text + str(calls)\n"
    )


def test_cold_and_warm_results_and_changed_input(tmp_path: Path) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "a") == "a1"
        assert preprocessors.apply(source, "a") == "a1"
        assert preprocessors.apply(source, "b") == "b2"
        assert preprocessors.apply(source, "b") == "b2"
    with sqlite3.connect(tmp_path / "cache.sqlite") as database:
        assert database.execute(
            "SELECT count(*) FROM preprocessor_results"
        ).fetchone() == (1,)


def test_dependency_and_hook_changes_invalidate_results(tmp_path: Path) -> None:
    root = tmp_path / "project"
    source = _project(
        root,
        "from pathlib import Path\n"
        "def preprocess(text, path):\n"
        "    return text + Path(path).with_name('input.txt').read_text()\n",
        dependencies='dependencies = ["input.txt"]',
    )
    dependency = root / "input.txt"
    dependency.write_text("one")
    cache = tmp_path / "cache.sqlite"
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "xone"
        assert preprocessors.apply(source, "x") == "xone"
        dependency.write_text("two")
        assert preprocessors.apply(source, "x") == "xtwo"
        (root / "hook.py").write_text(
            "from pathlib import Path\n"
            "def preprocess(text, path):\n"
            "    return text + Path(path).with_name('input.txt').read_text() + '!'\n"
        )
        assert preprocessors.apply(source, "x") == "xtwo!"
        assert preprocessors.apply(source, "x") == "xtwo!"


def test_missing_dependency_differs_from_literal_sentinel(tmp_path: Path) -> None:
    root = tmp_path / "project"
    source = _project(
        root,
        "from pathlib import Path\n"
        "def preprocess(text, path):\n"
        "    dep = Path(path).with_name('input.txt')\n"
        "    return text + (dep.read_text() if dep.exists() else 'absent')\n",
        dependencies='dependencies = ["input.txt"]',
    )
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "xabsent"
        (root / "input.txt").write_text("<missing>")
        assert preprocessors.apply(source, "x") == "x<missing>"


def test_dependency_read_at_import_is_reloaded(tmp_path: Path) -> None:
    root = tmp_path / "project"
    source = _project(
        root,
        "from pathlib import Path\n"
        "value = Path(__file__).with_name('input.txt').read_text()\n"
        "def preprocess(text, path):\n"
        "    return text + value\n",
        dependencies='dependencies = ["input.txt"]',
    )
    dependency = root / "input.txt"
    dependency.write_text("one")
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "xone"
        dependency.write_text("two")
        assert preprocessors.apply(source, "x") == "xtwo"
    dependency.write_text("three")
    assert preprocessors.apply(source, "x") == "xthree"


def test_dependency_content_change_with_unchanged_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    source = _project(
        root,
        "from pathlib import Path\n"
        "value = Path(__file__).with_name('input.txt').read_text()\n"
        "def preprocess(text, path):\n"
        "    return text + value\n",
        dependencies='dependencies = ["input.txt"]',
    )
    dependency = root / "input.txt"
    dependency.write_text("one")
    saved_stat = dependency.stat()
    real_stat = Path.stat

    def fixed_stat(path: Path, *args: object, **kwargs: object) -> os.stat_result:
        if path == dependency:
            return saved_stat
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(preprocessors, "_content_stamp_required", lambda: True)
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "xone"
        dependency.write_text("two")
        with monkeypatch.context() as patch:
            patch.setattr(Path, "stat", fixed_stat)
            assert preprocessors.apply(source, "x") == "xtwo"


def test_cache_is_disabled_when_privacy_cannot_be_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    cache = tmp_path / "cache.sqlite"
    monkeypatch.setattr(preprocessor_cache, "_private_cache_supported", lambda: False)
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessor_cache"):
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
            assert preprocessors.apply(source, "x") == "x2"
    assert "private cache permissions cannot be verified" in caplog.text
    assert not cache.exists()


def test_module_and_dependency_boundaries_are_in_the_cache_key(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    source = _project(
        root,
        "def preprocess(text, path):\n    return text + 'A'\n",
        dependencies='dependencies = ["b.py"]',
    )
    (root / "b.py").write_text("def preprocess(text, path):\n    return text + 'B'\n")
    config = root / "lucille.toml"
    cache = tmp_path / "cache.sqlite"
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        first = preprocessors.fingerprint(root)
        assert preprocessors.apply(source, "x") == "xA"
    config.write_text(
        '[preprocess]\nmodules = ["hook.py", "b.py"]\ndependencies = []\n'
    )
    preprocessors.clear_caches()
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        assert preprocessors.fingerprint(root) != first
        assert preprocessors.apply(source, "x") == "xAB"


def test_cache_hit_is_revalidated_after_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    source = _project(
        root,
        "from pathlib import Path\n"
        "def preprocess(text, path):\n"
        "    return text + Path(path).with_name('input.txt').read_text()\n",
        dependencies='dependencies = ["input.txt"]',
    )
    dependency = root / "input.txt"
    dependency.write_text("one")
    cache = tmp_path / "cache.sqlite"
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "xone"

    original_get = CacheStore.get

    def update_dependency(store: CacheStore, path: str, key: str) -> str | None:
        result = original_get(store, path, key)
        dependency.write_text("two")
        return result

    monkeypatch.setattr(CacheStore, "get", update_dependency)
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "xtwo"


def test_module_list_changes_during_hook_are_not_persisted(tmp_path: Path) -> None:
    root = tmp_path / "project"
    source = _project(
        root,
        "from pathlib import Path\n"
        "def preprocess(text, path):\n"
        "    Path(path).with_name('lucille.toml').write_text("
        "\"[preprocess]\\nmodules = ['hook.py', 'b.py']\\n"
        'dependencies = []\\n")\n'
        "    return text + 'A'\n",
    )
    (root / "b.py").write_text("def preprocess(text, path):\n    return text + 'B'\n")
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "xA"
        assert preprocessors.apply(source, "x") == "xAB"


def test_build_fingerprint_is_part_of_the_cache_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    module = importlib.import_module("lucille.core.build_fingerprint")
    fingerprint = "build-a"
    monkeypatch.setattr(module, "build_fingerprint", lambda: fingerprint)
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x1"
    fingerprint = "build-b"
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x2"
        assert preprocessors.apply(source, "x") == "x2"


def test_runtime_version_is_part_of_the_cache_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    runtime = "runtime-a"
    monkeypatch.setattr(preprocessors, "_runtime_identity", lambda: runtime)
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x1"
    runtime = "runtime-b"
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x2"
        assert preprocessors.apply(source, "x") == "x2"


def test_build_fingerprint_is_computed_once_per_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    first = _project(root, _counter_hook())
    second = root / "other.cbl"
    second.write_text("y")
    module = importlib.import_module("lucille.core.build_fingerprint")
    calls = 0

    def fingerprint() -> str:
        nonlocal calls
        calls += 1
        return "build"

    monkeypatch.setattr(module, "build_fingerprint", fingerprint)
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(first)
        preprocessors.register_cached(second)
        assert preprocessors.apply(first, "x") == "x1"
        assert preprocessors.apply(second, "y") == "y2"
        assert calls == 1


def test_only_registered_paths_are_cached(tmp_path: Path) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        assert preprocessors.apply(source, "x") == "x1"
        assert preprocessors.apply(source, "x") == "x2"
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x3"
        assert preprocessors.apply(source, "x") == "x3"


def test_undeclared_hooks_are_not_cached(tmp_path: Path) -> None:
    source = _project(tmp_path / "project", _counter_hook(), dependencies="")
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x1"
        assert preprocessors.apply(source, "x") == "x2"


def test_importable_python_dependencies_disable_persistent_reuse(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "project"
    source = _project(
        root, _counter_hook(), dependencies='dependencies = ["helper.py"]'
    )
    (root / "helper.py").write_text("value = 1\n")
    cache = tmp_path / "cache.sqlite"
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessors"):
        assert not preprocessors.cache_safe(root)
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
            assert preprocessors.apply(source, "x") == "x2"
    assert "persistent reuse is disabled" in caplog.text
    assert not cache.exists()


def test_regular_file_reads_use_binary_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input.txt"
    source.write_bytes(b"\x1a\r\n")
    real_open = os.open
    actual_binary = getattr(os, "O_BINARY", 0)
    binary_flag = 1 << 29
    seen: list[int] = []

    def open_file(path: Path, flags: int) -> int:
        seen.append(flags)
        return real_open(path, (flags & ~binary_flag) | actual_binary)

    monkeypatch.setattr(os, "O_BINARY", binary_flag, raising=False)
    monkeypatch.setattr(os, "open", open_file)
    assert preprocessors._read_regular(source) == b"\x1a\r\n"
    assert seen and seen[0] & binary_flag


def test_nonregular_dependencies_make_the_hook_unsafe(tmp_path: Path) -> None:
    source = _project(
        tmp_path / "project",
        _counter_hook(),
        dependencies='dependencies = ["input-dir"]',
    )
    (source.parent / "input-dir").mkdir()
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x1"
        assert preprocessors.apply(source, "x") == "x2"


def test_disabled_and_failed_hooks_do_not_create_cached_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    cache = tmp_path / "cache.sqlite"
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        monkeypatch.setenv(preprocessors.DISABLE_ENV, "1")
        assert preprocessors.apply(source, "x") == "x"
        monkeypatch.delenv(preprocessors.DISABLE_ENV)
        assert preprocessors.apply(source, "x") == "x1"
        with preprocessors.suppressed():
            assert preprocessors.apply(source, "y") == "y"
        assert preprocessors.apply(source, "y") == "y2"
        assert preprocessors.apply(source, "y") == "y2"
        (source.parent / "hook.py").write_text(
            "def preprocess(text, path):\n    raise RuntimeError('broken')\n"
        )
        assert preprocessors.apply(source, "x") == "x"
        assert preprocessors.apply(source, "x") == "x"


def test_unwritable_cache_is_logged_and_does_not_break_processing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    source = _project(tmp_path / "project", _counter_hook())

    def fail_connect(*_args: object, **_kwargs: object) -> sqlite3.Connection:
        raise PermissionError("cache is read-only")

    monkeypatch.setattr(sqlite3, "connect", fail_connect)
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessor_cache"):
        with preprocessors.cached_results(tmp_path / "cache.sqlite"):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
            assert preprocessors.apply(source, "x") == "x2"
            assert preprocessors.apply(source, "x") == "x3"
    assert caplog.text.count("cache disabled") == 1


def test_failed_new_cache_setup_can_be_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    cache = tmp_path / "cache.sqlite"

    def fail_connect(*_args: object, **_kwargs: object) -> sqlite3.Connection:
        raise sqlite3.OperationalError("cannot open cache")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", fail_connect)
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
    assert not cache.exists()
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x2"
        assert preprocessors.apply(source, "x") == "x2"


@pytest.mark.parametrize("replace", [False, True])
def test_failed_cache_setup_preserves_changed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replace: bool
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    cache = tmp_path / "cache.sqlite"

    def fail_connect(*_args: object, **_kwargs: object) -> sqlite3.Connection:
        if replace:
            cache.unlink()
        cache.write_bytes(b"keep")
        raise sqlite3.OperationalError("cannot open cache")

    monkeypatch.setattr(sqlite3, "connect", fail_connect)
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x1"
    assert cache.read_bytes() == b"keep"


def test_corrupt_cache_is_logged_and_does_not_break_processing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    cache = tmp_path / "corrupt.sqlite"
    cache.write_bytes(b"not a sqlite database")
    cache.chmod(0o600)
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessor_cache"):
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
            assert preprocessors.apply(source, "x") == "x2"
    assert caplog.text.count("cache disabled") == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_cache_is_owner_only_even_with_a_permissive_umask(tmp_path: Path) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    cache = tmp_path / "cache.sqlite"
    previous_umask = os.umask(0)
    try:
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
    finally:
        os.umask(previous_umask)
    assert cache.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("target_kind", ["symlink", "hardlink"])
def test_unsafe_cache_links_are_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, target_kind: str
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    target = tmp_path / "unrelated.sqlite"
    with sqlite3.connect(target) as database:
        database.execute("CREATE TABLE unrelated (value TEXT)")
        database.execute("INSERT INTO unrelated VALUES ('kept')")
    target.chmod(0o600)
    cache = tmp_path / "cache.sqlite"
    try:
        if target_kind == "symlink":
            cache.symlink_to(target)
        else:
            os.link(target, cache)
    except OSError as exc:
        pytest.skip(f"link creation is unavailable: {exc}")
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessor_cache"):
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
            assert preprocessors.apply(source, "x") == "x2"
    assert caplog.text.count("cache disabled") == 1
    with sqlite3.connect(target) as database:
        assert database.execute("SELECT value FROM unrelated").fetchall() == [("kept",)]


def test_existing_unrelated_sqlite_database_is_not_modified(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    cache = tmp_path / "unrelated.sqlite"
    with sqlite3.connect(cache) as database:
        database.execute("CREATE TABLE unrelated (value TEXT)")
        database.execute("INSERT INTO unrelated VALUES ('kept')")
    cache.chmod(0o600)
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessor_cache"):
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
            assert preprocessors.apply(source, "x") == "x2"
    assert caplog.text.count("cache disabled") == 1
    with sqlite3.connect(cache) as database:
        assert database.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall() == [("unrelated",)]
        assert database.execute("SELECT value FROM unrelated").fetchall() == [("kept",)]


def test_existing_empty_sqlite_database_is_not_modified(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    cache = tmp_path / "unrelated.sqlite"
    with sqlite3.connect(cache) as database:
        database.execute("PRAGMA user_version = 7")
    cache.chmod(0o600)
    original = cache.read_bytes()
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessor_cache"):
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x1"
            assert preprocessors.apply(source, "x") == "x2"
    assert "cache disabled" in caplog.text
    assert cache.read_bytes() == original


def test_concurrent_scopes_share_the_cache_safely(tmp_path: Path) -> None:
    source = _project(
        tmp_path / "project",
        "def preprocess(text, path):\n    return text + '!'\n",
    )
    cache = tmp_path / "cache.sqlite"

    def run() -> str:
        with preprocessors.cached_results(cache):
            preprocessors.register_cached(source)
            return preprocessors.apply(source, "x")

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(lambda _item: run(), range(2))) == ["x!", "x!"]
    with preprocessors.cached_results(cache):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x!"


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires fork")
def test_cache_connection_is_reopened_after_fork(tmp_path: Path) -> None:
    if threading.active_count() != 1:
        pytest.skip("forking a multithreaded test process is unsafe")
    source = _project(
        tmp_path / "project",
        "def preprocess(text, path):\n    return text + '!'\n",
    )
    with preprocessors.cached_results(tmp_path / "cache.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x!"
        scope = preprocessors._cache_scope.get()
        assert scope is not None and scope.store.connection is not None
        read_fd, write_fd = os.pipe()
        child = os.fork()
        if child == 0:
            os.close(read_fd)
            inherited = scope.store.connection
            try:
                preprocessors.apply(source, "x")
                reopened = scope.store.connection is not inherited
                os.write(write_fd, b"reopened" if reopened else b"inherited")
            except BaseException:
                os.write(write_fd, b"failed")
            os._exit(0)
        os.close(write_fd)
        try:
            assert os.read(read_fd, 16) == b"reopened"
        finally:
            os.close(read_fd)
        _, status = os.waitpid(child, 0)
        assert os.waitstatus_to_exitcode(status) == 0


def test_nested_contexts_isolate_cache_files_and_registrations(tmp_path: Path) -> None:
    source = _project(tmp_path / "project", _counter_hook())
    with preprocessors.cached_results(tmp_path / "outer.sqlite"):
        preprocessors.register_cached(source)
        assert preprocessors.apply(source, "x") == "x1"
        with preprocessors.cached_results(tmp_path / "inner.sqlite"):
            assert preprocessors.apply(source, "x") == "x2"
            preprocessors.register_cached(source)
            assert preprocessors.apply(source, "x") == "x3"
            assert preprocessors.apply(source, "x") == "x3"
        assert preprocessors.apply(source, "x") == "x1"
