"""lucille.core.preprocessors: a project's [preprocess] modules rewrite the
text of every source member as it is read, never the file (#197)."""

from __future__ import annotations

import importlib.util
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from lucille.core import preprocessors
from lucille.core.source_io import read_source

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "preprocess"

UPPER = "def preprocess(text, path):\n    return text.replace('@hlq@', 'PROD')\n"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(preprocessors.DISABLE_ENV, raising=False)
    preprocessors.clear_caches()
    yield
    preprocessors.clear_caches()


def _project(root: Path, modules: list[str], files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    listed = ", ".join(f'"{m}"' for m in modules)
    (root / "lucille.toml").write_text(f"[preprocess]\nmodules = [{listed}]\n")
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def test_read_source_applies_the_project_modules(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        ["tools/pp.py"],
        {"tools/pp.py": UPPER, "jcl/J.jcl": "//IN DD DSN=@hlq@.X\n"},
    )
    assert read_source(root / "jcl" / "J.jcl") == "//IN DD DSN=PROD.X\n"
    # the file itself is left alone
    assert (root / "jcl" / "J.jcl").read_text() == "//IN DD DSN=@hlq@.X\n"


def test_modules_run_in_order_and_none_keeps_the_text(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        ["a.py", "keep.py", "b.py"],
        {
            "a.py": "def preprocess(text, path):\n    return text + 'a'\n",
            "keep.py": "def preprocess(text, path):\n    return None\n",
            "b.py": "def preprocess(text, path):\n    return text + 'b'\n",
            "X.cbl": "x",
        },
    )
    assert read_source(root / "X.cbl") == "xab"


def test_the_path_given_is_absolute(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        ["pp.py"],
        {"pp.py": "def preprocess(text, path):\n    return path\n", "X.cbl": ""},
    )
    assert preprocessors.apply(root / "X.cbl", "") == os.path.abspath(root / "X.cbl")


@pytest.mark.parametrize(
    ("source", "warning"),
    [
        ("raise RuntimeError('boom')\n", "not loaded"),
        ("VALUE = 1\n", "defines no preprocess"),
        ("def preprocess(text, path):\n    raise ValueError('bad')\n", "raised"),
        ("def preprocess(text, path):\n    return 3\n", "neither text nor None"),
    ],
)
def test_a_broken_module_keeps_the_text_with_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, source: str, warning: str
) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": source, "X.cbl": "x\n"})
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessors"):
        assert read_source(root / "X.cbl") == "x\n"
        assert read_source(root / "X.cbl") == "x\n"
    found = [r for r in caplog.records if warning in r.getMessage()]
    assert len(found) == 1


def test_a_missing_module_is_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = _project(tmp_path / "p", ["gone.py"], {"X.cbl": "x\n"})
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessors"):
        assert read_source(root / "X.cbl") == "x\n"
    assert "file not found" in caplog.text


def test_the_environment_turns_them_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": UPPER, "J.jcl": "@hlq@\n"})
    monkeypatch.setenv(preprocessors.DISABLE_ENV, "1")
    assert read_source(root / "J.jcl") == "@hlq@\n"
    assert preprocessors.fingerprint(root) == ""


def test_no_config_or_no_table_changes_nothing(tmp_path: Path) -> None:
    (tmp_path / "X.cbl").write_text("x\n")
    assert read_source(tmp_path / "X.cbl") == "x\n"
    assert preprocessors.fingerprint(tmp_path) == ""
    (tmp_path / "lucille.toml").write_text("[cobol]\nversion = 1\n")
    preprocessors.clear_caches()
    assert read_source(tmp_path / "X.cbl") == "x\n"
    assert preprocessors.fingerprint(tmp_path) == ""


def test_fingerprint_follows_the_modules_bytes(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": UPPER})
    first = preprocessors.fingerprint(root)
    assert first
    (root / "pp.py").write_text(UPPER + "# edited\n")
    assert preprocessors.fingerprint(root) != first


def test_fingerprint_tracks_declared_hook_dependencies(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": UPPER, "input.data": "one"})
    assert not preprocessors.cache_safe(root)
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["pp.py"]\ndependencies = ["input.data"]\n'
    )
    assert preprocessors.cache_safe(root)
    first = preprocessors.fingerprint(root)
    dependency = root / "input.data"
    stamp = dependency.stat()
    dependency.write_text("two")
    os.utime(dependency, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert preprocessors.fingerprint(root) != first
    before_delete = preprocessors.fingerprint(root)
    dependency.unlink()
    assert preprocessors.fingerprint(root) != before_delete


def test_dependency_declarations_are_relative_and_affect_the_fingerprint(
    tmp_path: Path,
) -> None:
    root = _project(
        tmp_path / "p",
        ["pp.py"],
        {"pp.py": UPPER, "first.data": "same", "second.data": "same"},
    )
    config = root / "lucille.toml"
    config.write_text(
        '[preprocess]\nmodules = ["pp.py"]\ndependencies = ["first.data"]\n'
    )
    first = preprocessors.fingerprint(root)
    config.write_text(
        '[preprocess]\nmodules = ["pp.py"]\ndependencies = ["second.data"]\n'
    )
    assert preprocessors.fingerprint(root) != first


@pytest.mark.parametrize(
    ("declaration", "safe"),
    [
        ("", False),
        ("dependencies = []", True),
        ('dependencies = "input.data"', False),
        ('dependencies = [""]', False),
    ],
)
def test_cache_safety_requires_a_valid_dependency_declaration(
    tmp_path: Path, declaration: str, safe: bool
) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": UPPER})
    (root / "lucille.toml").write_text(
        f'[preprocess]\nmodules = ["pp.py"]\n{declaration}\n'
    )
    assert preprocessors.cache_safe(root) is safe


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
def test_fingerprint_does_not_read_nonregular_dependencies(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": UPPER})
    fifo = root / "input.pipe"
    os.mkfifo(fifo)
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["pp.py"]\ndependencies = ["input.pipe"]\n'
    )
    env = os.environ.copy()
    source = Path(__file__).resolve().parents[2] / "src"
    env["PYTHONPATH"] = os.pathsep.join(
        item for item in (str(source), env.get("PYTHONPATH", "")) if item
    )
    script = (
        "import sys; from lucille.core import preprocessors; "
        "print(preprocessors.cache_safe(sys.argv[1])); "
        "print(preprocessors.fingerprint(sys.argv[1]))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(root)],
        capture_output=True,
        check=True,
        cwd=source.parent,
        env=env,
        text=True,
        timeout=5,
    )
    safe, fingerprint = result.stdout.splitlines()
    assert safe == "False"
    assert fingerprint


def test_cache_safety_rejects_directory_dependencies(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": UPPER})
    (root / "input-dir").mkdir()
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["pp.py"]\ndependencies = ["input-dir"]\n'
    )
    assert not preprocessors.cache_safe(root)


def test_fileaid_card_dependency_invalidates_hook_and_card_caches(
    tmp_path: Path,
) -> None:
    card_path = tmp_path / "p" / "data" / "$MEPPROD.data"
    module = "from lucille.core.fileaid import preprocess\n"
    root = _project(
        tmp_path / "p",
        ["tools/lucille_preprocess.py"],
        {
            "tools/lucille_preprocess.py": module,
            "data/$MEPPROD.data": "EA=(1,0,C'OLD',C'ONE')\n",
            "jcl/J.jcl": "//J JOB OLD\n",
        },
    )
    (root / "lucille.toml").write_text(
        "[preprocess]\n"
        'modules = ["tools/lucille_preprocess.py"]\n'
        'dependencies = ["data/$MEPPROD.data"]\n'
    )
    source = root / "jcl" / "J.jcl"
    first = preprocessors.fingerprint(root)
    assert read_source(source) == "//J JOB ONE\n"
    stamp = card_path.stat()
    card_path.write_text("EA=(1,0,C'OLD',C'TWO')\n")
    os.utime(card_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert preprocessors.fingerprint(root) != first
    assert read_source(source) == "//J JOB TWO\n"


def test_an_edited_module_is_loaded_again(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        ["pp.py"],
        {"pp.py": "def preprocess(text, path):\n    return 'one'\n", "X.cbl": ""},
    )
    assert read_source(root / "X.cbl") == "one"
    module = root / "pp.py"
    module.write_text("def preprocess(text, path):\n    return 'second'\n")
    stamp = module.stat()
    os.utime(module, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 10**9))
    assert read_source(root / "X.cbl") == "second"


def _sample(name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(f"sample_{name}", EXAMPLES / name)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_shipped_samples_are_no_ops() -> None:
    text = "//@jobname@ JOB (A),'X'\n//IN DD DSN=@hlq@.X,DISP=SHR\n"
    assert _sample("noop.py").preprocess(text, "/x/J.jcl") is None
    assert _sample("placeholders.py").preprocess(text, "/x/J.jcl") is None


def test_the_placeholder_sample_fills_what_it_is_given() -> None:
    sample = _sample("placeholders.py")
    sample.VALUES.update({"hlq": "PROD", "jobname": "PAYJOB"})
    text = "//@jobname@ JOB (A),'X'\n//IN DD DSN=@hlq@.@env@.X,DISP=SHR\n"
    assert sample.preprocess(text, "/x/J.jcl") == (
        "//PAYJOB JOB (A),'X'\n//IN DD DSN=PROD.@env@.X,DISP=SHR\n"
    )


def test_a_module_with_a_dataclass_loads(tmp_path: Path) -> None:
    # a dataclass looks its module up in sys.modules while it is built
    hook = (
        "from __future__ import annotations\n"
        "from dataclasses import dataclass\n"
        "@dataclass\nclass Swap:\n    old: str\n    new: str\n"
        "SWAP = Swap('@hlq@', 'PROD')\n"
        "def preprocess(text, path):\n"
        "    return text.replace(SWAP.old, SWAP.new)\n"
    )
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": hook, "X.jcl": "@hlq@"})
    assert read_source(root / "X.jcl") == "PROD"


def test_an_edit_of_the_same_size_within_a_second_is_run(tmp_path: Path) -> None:
    v1 = "def preprocess(text, path):\n    return 'v1'\n"
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": v1, "X.cbl": "x"})
    module = root / "pp.py"
    assert read_source(root / "X.cbl") == "v1"
    before = module.stat()
    module.write_text(v1.replace("v1", "w1"))
    # same second, same size: only the nanoseconds tell the edit apart
    os.utime(module, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
    assert read_source(root / "X.cbl") == "w1"


def test_failures_are_counted(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        ["bad.py"],
        {"bad.py": "def preprocess(text, path):\n    raise ValueError\n", "X": "x"},
    )
    before = preprocessors.failures()
    assert read_source(root / "X") == "x"
    assert preprocessors.failures() == before + 1


def test_suppressed_turns_them_off_for_the_block(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": UPPER, "J.jcl": "DSN=@hlq@.X"})
    with preprocessors.suppressed():
        assert read_source(root / "J.jcl") == "DSN=@hlq@.X"
        assert preprocessors.fingerprint(root) == ""
    with preprocessors.suppressed(False):
        assert read_source(root / "J.jcl") == "DSN=PROD.X"


def test_a_nested_config_has_its_own_fingerprint(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", ["pp.py"], {"pp.py": UPPER})
    _project(root / "sub", ["sub.py"], {"sub.py": UPPER.replace("PROD", "TEST")})
    top, sub = preprocessors.fingerprint(root), preprocessors.fingerprint(root / "sub")
    assert top and sub and top != sub


def test_suppressed_reaches_child_processes(tmp_path: Path) -> None:
    # a spawned worker imports this module afresh: the environment carries it
    assert os.environ.get(preprocessors.DISABLE_ENV) is None
    with preprocessors.suppressed(), preprocessors.suppressed():
        assert os.environ.get(preprocessors.DISABLE_ENV) == "1"
    assert os.environ.get(preprocessors.DISABLE_ENV) is None


COUNTING = (
    "import os\n"
    "def preprocess(text, path):\n"
    "    with open(os.environ['PP_CALLS'], 'a') as f:\n"
    "        f.write(path + '\\n')\n"
    "    return text.replace('@hlq@', 'PROD')\n"
)


def _calls(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def test_the_same_text_from_the_same_path_runs_the_hook_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#203: a copybook read for every program that COPYs it ran the hooks
    every time (867 calls for 56 files); the answer is kept now."""
    log = tmp_path / "calls.txt"
    monkeypatch.setenv("PP_CALLS", str(log))
    root = _project(
        tmp_path / "p",
        ["tools/pp.py"],
        {"tools/pp.py": COUNTING, "cpy/R.cpy": "01 R PIC X. *> @hlq@\n"},
    )
    member = root / "cpy" / "R.cpy"
    for _ in range(5):
        assert read_source(member) == "01 R PIC X. *> PROD\n"
    assert len(_calls(log)) == 1
    held = preprocessors.stats()[root / "tools" / "pp.py"]
    assert (held.calls, held.reused) == (1, 4)
    assert held.slowest_path == str(member)
    # other text from the same path is new work
    assert preprocessors.apply(member, "@hlq@\n") == "PROD\n"
    assert len(_calls(log)) == 2
    # so is the same text once the module changes
    (root / "tools" / "pp.py").write_text(COUNTING + "# edited\n")
    assert read_source(member) == "01 R PIC X. *> PROD\n"
    assert len(_calls(log)) == 3


def test_an_unchanged_answer_is_kept_without_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "calls.txt"
    monkeypatch.setenv("PP_CALLS", str(log))
    root = _project(tmp_path / "p", ["tools/pp.py"], {"tools/pp.py": COUNTING})
    text = "no placeholder\n"
    assert preprocessors.apply(root / "a.cbl", text) is text
    assert preprocessors.apply(root / "a.cbl", text) is text
    assert len(_calls(log)) == 1


def test_a_failing_hook_is_tried_and_counted_every_time(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "p",
        ["tools/pp.py"],
        {"tools/pp.py": "def preprocess(text, path):\n    raise ValueError('no')\n"},
    )
    before = preprocessors.failures()
    for _ in range(3):
        assert preprocessors.apply(root / "a.cbl", "X\n") == "X\n"
    assert preprocessors.failures() == before + 3
    assert preprocessors.stats()[root / "tools" / "pp.py"].calls == 3


def test_the_oldest_answers_go_past_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "calls.txt"
    monkeypatch.setenv("PP_CALLS", str(log))
    monkeypatch.setattr(preprocessors, "MEMO_BYTES", 40)
    root = _project(tmp_path / "p", ["tools/pp.py"], {"tools/pp.py": COUNTING})
    preprocessors.apply(root / "a.cbl", "A" * 15)
    preprocessors.apply(root / "b.cbl", "B" * 15)
    preprocessors.apply(root / "c.cbl", "C" * 15)  # pushes a.cbl out
    preprocessors.apply(root / "c.cbl", "C" * 15)
    assert len(_calls(log)) == 3
    preprocessors.apply(root / "a.cbl", "A" * 15)
    assert len(_calls(log)) == 4
    # a text bigger than the whole budget is never kept
    preprocessors.apply(root / "d.cbl", "D" * 50)
    preprocessors.apply(root / "d.cbl", "D" * 50)
    assert len(_calls(log)) == 6


def test_a_slow_call_is_logged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(preprocessors, "SLOW_CALL_SECONDS", 0.0)
    root = _project(tmp_path / "p", ["tools/pp.py"], {"tools/pp.py": UPPER})
    with caplog.at_level(logging.INFO, logger="lucille.core.preprocessors"):
        preprocessors.apply(root / "j.jcl", "@hlq@\n")
    assert any("preprocessor call took" in r.getMessage() for r in caplog.records)
    # which file is kept in the stats, not written into the line
    assert preprocessors.stats()[root / "tools" / "pp.py"].slowest_path == str(
        root / "j.jcl"
    )


def test_a_hanging_hook_times_out_and_is_not_memoized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#203: a hanging preprocessor times out cleanly, counts a failure and
    timeout, leaves the text unchanged, and does not cache the failed read."""
    flag = tmp_path / "hang"
    flag.write_text("", encoding="utf-8")
    hook_code = (
        "import os, time\n"
        "def preprocess(text, path):\n"
        f"    if os.path.exists({str(flag)!r}):\n"
        "        for _ in range(1500):\n"
        "            time.sleep(0.02)\n"
        "    return text.replace('@hlq@', 'PROD')\n"
    )
    root = tmp_path / "p"
    root.mkdir()
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["pp.py"]\ntimeout_seconds = 0.15\n',
        encoding="utf-8",
    )
    (root / "pp.py").write_text(hook_code, encoding="utf-8")
    target = root / "J.jcl"
    target.write_text("DSN=@hlq@.X\n", encoding="utf-8")

    before = preprocessors.failures()
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessors"):
        assert preprocessors.apply(target, "DSN=@hlq@.X\n") == "DSN=@hlq@.X\n"
    assert preprocessors.failures() == before + 1
    held = preprocessors.stats()[root / "pp.py"]
    assert held.timeouts == 1
    assert any("timed out" in r.getMessage() for r in caplog.records)

    # Once the hang clears, the uncached file succeeds on the next read.
    flag.unlink()
    assert preprocessors.apply(target, "DSN=@hlq@.X\n") == "DSN=PROD.X\n"


def test_a_hanging_module_import_times_out(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import time

    root = tmp_path / "p"
    root.mkdir()
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["slow_load.py"]\ntimeout_seconds = 0.25\n',
        encoding="utf-8",
    )
    mod = root / "slow_load.py"
    mod.write_text(
        "import time\n"
        "for _ in range(1500):\n"
        "    time.sleep(0.02)\n"
        "def preprocess(text, path): return text\n",
        encoding="utf-8",
    )
    before = preprocessors.failures()
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessors"):
        assert preprocessors.apply(root / "a.jcl", "DATA\n") == "DATA\n"
    assert preprocessors.failures() == before + 1
    assert preprocessors.stats()[mod].timeouts == 1

    # Second file with the same unchanged module fails fast without waiting another timeout.
    t0 = time.monotonic()
    assert preprocessors.apply(root / "b.jcl", "DATA\n") == "DATA\n"
    elapsed = time.monotonic() - t0
    assert elapsed < 0.1
    assert preprocessors.failures() == before + 2

    # Editing the module changes its stamp so it reloads and succeeds.
    mod.write_text(UPPER, encoding="utf-8")
    assert preprocessors.apply(root / "b.jcl", "@hlq@\n") == "PROD\n"


def test_timeout_env_override_and_invalid_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "p"
    root.mkdir()
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["pp.py"]\ntimeout_seconds = -5\n',
        encoding="utf-8",
    )
    (root / "pp.py").write_text(UPPER, encoding="utf-8")
    target = root / "J.jcl"
    with caplog.at_level(logging.WARNING, logger="lucille.core.preprocessors"):
        assert (
            preprocessors.timeout_for(target) == preprocessors.DEFAULT_TIMEOUT_SECONDS
        )
    assert any("timeout_seconds must be" in r.getMessage() for r in caplog.records)

    monkeypatch.setenv(preprocessors.TIMEOUT_ENV, "2.5")
    assert preprocessors.timeout_for(target) == 2.5
    monkeypatch.setenv(preprocessors.TIMEOUT_ENV, "0.0")
    assert preprocessors.timeout_for(target) is None
    monkeypatch.setenv(preprocessors.TIMEOUT_ENV, "0.00")
    assert preprocessors.timeout_for(target) is None
    monkeypatch.setenv(preprocessors.TIMEOUT_ENV, "off")
    assert preprocessors.timeout_for(target) is None
    monkeypatch.setenv(preprocessors.TIMEOUT_ENV, "bad")
    assert preprocessors.timeout_for(target) == preprocessors.DEFAULT_TIMEOUT_SECONDS


def test_load_timeout_retries_with_larger_or_disabled_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    root = tmp_path / "repo"
    sub = root / "sub"
    sub.mkdir(parents=True)
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["slow_load.py"]\ntimeout_seconds = 5.0\n',
        encoding="utf-8",
    )
    (sub / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["../slow_load.py"]\ntimeout_seconds = 0.05\n',
        encoding="utf-8",
    )
    (root / "slow_load.py").write_text(
        "import time\n"
        "time.sleep(0.2)\n"
        "def preprocess(text, path):\n"
        "    return text.replace('@hlq@', 'PROD')\n",
        encoding="utf-8",
    )

    # Under sub/ (0.05s timeout), module load times out.
    assert preprocessors.apply(sub / "a.jcl", "@hlq@\n") == "@hlq@\n"
    # A second call at the same 0.05s limit fails fast.
    t0 = time.monotonic()
    assert preprocessors.apply(sub / "b.jcl", "@hlq@\n") == "@hlq@\n"
    assert time.monotonic() - t0 < 0.1

    # Under root/ (5.0s timeout), the same unchanged module retries and loads!
    assert preprocessors.apply(root / "c.jcl", "@hlq@\n") == "PROD\n"

    # Also verify LUCILLE_PREPROCESS_TIMEOUT=0.0 retries after a short timeout.
    preprocessors.clear_caches()
    assert preprocessors.apply(sub / "a.jcl", "@hlq@\n") == "@hlq@\n"
    monkeypatch.setenv(preprocessors.TIMEOUT_ENV, "0.0")
    assert preprocessors.apply(sub / "a.jcl", "@hlq@\n") == "PROD\n"


def test_abort_runner_skips_interrupt_when_done_or_exited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    called: list[threading.Thread] = []
    monkeypatch.setattr(preprocessors, "_interrupt_thread", lambda t: called.append(t))
    runner = preprocessors._Runner()
    try:
        done = threading.Event()
        done.set()
        call = preprocessors._Call(fn=lambda: None, done=done)
        preprocessors._abort_runner(runner, call)
        assert runner.abandoned is True
        assert called == []
    finally:
        runner.stop()

    # Stopped thread (not alive) is also not interrupted.
    runner2 = preprocessors._Runner()
    runner2.stop()
    call2 = preprocessors._Call(fn=lambda: None, done=threading.Event())
    preprocessors._abort_runner(runner2, call2)
    assert called == []


def test_keyboard_interrupt_during_wait_abandons_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    started = threading.Event()
    release = threading.Event()

    def slow() -> str:
        started.set()
        release.wait(timeout=2.0)
        return "ok"

    original_wait = threading.Event.wait

    def interrupt_once(self: threading.Event, timeout: float | None = None) -> bool:
        if timeout == 5.0:
            started.wait(timeout=2.0)
            raise KeyboardInterrupt
        return original_wait(self, timeout)

    monkeypatch.setattr(threading.Event, "wait", interrupt_once)
    try:
        with pytest.raises(KeyboardInterrupt):
            preprocessors._call_with_timeout(slow, 5.0)
        assert preprocessors._idle_runners == []
    finally:
        release.set()


def test_discard_active_runner_survives_late_timeout_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ident = 987654321
    runner = preprocessors._Runner()
    runner.abandon()
    runner.thread.join(timeout=1.0)
    with preprocessors._lock:
        preprocessors._active_runners.add(ident)

    real_lock = preprocessors._lock

    class _FlakyLock:
        def __init__(self) -> None:
            self.calls = 0

        def __enter__(self) -> None:
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("late async timeout")
            real_lock.acquire()

        def __exit__(self, *args: object) -> None:
            real_lock.release()

    flaky = _FlakyLock()
    monkeypatch.setattr(preprocessors, "_lock", flaky)
    try:
        preprocessors._discard_active_runner(ident, runner)
    finally:
        monkeypatch.setattr(preprocessors, "_lock", real_lock)
    assert flaky.calls == 2
    assert ident not in preprocessors._active_runners


def test_fork_hooks_acquire_release_and_reset_lock() -> None:
    # Reentrant acquisition while _lock is already held must not deadlock.
    with preprocessors._lock:
        preprocessors._before_fork()
        preprocessors._after_fork_in_parent()
    old_lock = preprocessors._lock
    preprocessors._reset_after_fork()
    assert preprocessors._lock is not old_lock
    assert preprocessors._idle_runners == []
    assert preprocessors._active_runners == set()


def test_trace_logs_started_and_cache_hit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from lucille.core.tracing import TRACE

    root = _project(tmp_path / "p", ["tools/pp.py"], {"tools/pp.py": UPPER})
    target = root / "J.jcl"
    with caplog.at_level(TRACE, logger="lucille.core.preprocessors"):
        assert preprocessors.apply(target, "@hlq@\n") == "PROD\n"
        assert preprocessors.apply(target, "@hlq@\n") == "PROD\n"
    msgs = [r.getMessage() for r in caplog.records]
    assert any("preprocessor call started (1/1)" in m for m in msgs)
    assert any("preprocessor cache hit (1 module(s))" in m for m in msgs)


def test_recursive_apply_inside_hook_does_not_deadlock(tmp_path: Path) -> None:
    code = (
        "from pathlib import Path\n"
        "from lucille.core.source_io import read_source\n"
        "def preprocess(text, path):\n"
        "    if path.endswith('A.jcl'):\n"
        "        helper = Path(path).with_name('B.jcl')\n"
        "        return text + read_source(helper)\n"
        "    return text.replace('@x@', 'OK')\n"
    )
    root = _project(
        tmp_path / "p",
        ["pp.py"],
        {"pp.py": code, "A.jcl": "A\n", "B.jcl": "@x@\n"},
    )
    assert read_source(root / "A.jcl") == "A\nOK\n"
def test_scan_speed_fileaid_sample() -> None:
    """The preprocess benchmark sample has 240 jobs and a valid fixed card."""
    root = EXAMPLES.parent / "jcl" / "scan-speed"
    jobs = sorted((root / "jcl").glob("*.jcl"))
    assert len(jobs) >= 200

    spec = importlib.util.spec_from_file_location(
        "scan_speed_fileaid", root / "tools" / "fileaid_sysin.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    text = jobs[0].read_text(encoding="utf-8")
    rewritten = module.preprocess(text, str(jobs[0]))
    assert rewritten is not None
    assert "@ENV@" not in rewritten
    assert "SET ENV=PROD" in rewritten
