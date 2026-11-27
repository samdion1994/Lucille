"""tools/complexity_ratchet.py: new, worse and removed complex functions."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE_ROOT / "tools"))

import complexity_ratchet as ratchet  # noqa: E402


def _branchy(name: str, branches: int, indent: str = "") -> str:
    """Source of a function with McCabe complexity ``branches + 1``."""
    body = "".join(
        f"{indent}    if x == {i}:\n{indent}        return {i}\n"
        for i in range(branches)
    )
    return f"{indent}def {name}(x):\n{body}{indent}    return -1\n"


def _package(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, source in files.items():
        path = tmp_path / "src" / "lucille" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return tmp_path


def _check(root: Path, baseline: Path) -> int:
    current = ratchet.run_ruff(12, root)
    new, worse, fixed = ratchet.compare(current, ratchet.read_baseline(baseline))
    return ratchet.report(new, worse, fixed, 12, baseline.name)


class TestRunRuff:
    def test_reports_functions_over_the_limit_by_qualified_name(
        self, tmp_path: Path
    ) -> None:
        source = (
            _branchy("simple", 3)
            + "class Parser:\n"
            + _branchy("parse", 12, "    ")
            + _branchy("outer", 0).replace(
                "    return -1\n", _branchy("inner", 13, "    ") + "    return -1\n"
            )
        )
        root = _package(tmp_path, {"cobol/x.py": source})
        assert ratchet.run_ruff(12, root) == [
            ("src/lucille/cobol/x.py::Parser.parse", 13),
            # ruff counts a nested function in its parent too.
            ("src/lucille/cobol/x.py::outer", 15),
            ("src/lucille/cobol/x.py::outer.<locals>.inner", 14),
        ]

    def test_a_noqa_marker_does_not_hide_a_function(self, tmp_path: Path) -> None:
        source = _branchy("f", 12).replace("def f(x):", "def f(x):  # noqa: C901")
        root = _package(tmp_path, {"mock/x.py": source})
        assert ratchet.run_ruff(12, root) == [("src/lucille/mock/x.py::f", 13)]

    def test_a_syntax_error_is_not_silently_skipped(self, tmp_path: Path) -> None:
        root = _package(tmp_path, {"cobol/x.py": "def broken(:\n"})
        with pytest.raises(RuntimeError):
            ratchet.run_ruff(12, root)


class TestRatchet:
    def test_a_new_13_branch_function_in_cobol_fails(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = _package(tmp_path, {"cobol/x.py": _branchy("old", 14)})
        baseline = tmp_path / "complexity-baseline.txt"
        baseline.write_text("src/lucille/cobol/x.py::old 15\n", encoding="utf-8")
        assert _check(root, baseline) == 0

        (root / "src/lucille/cobol/y.py").write_text(_branchy("added", 13))
        assert _check(root, baseline) == 1
        assert "src/lucille/cobol/y.py::added 14" in capsys.readouterr().out

    def test_a_baselined_function_that_got_worse_fails(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = _package(tmp_path, {"pl1/x.py": _branchy("f", 15)})
        baseline = tmp_path / "complexity-baseline.txt"
        baseline.write_text("src/lucille/pl1/x.py::f 14\n", encoding="utf-8")
        assert _check(root, baseline) == 1
        assert "src/lucille/pl1/x.py::f 14 -> 16" in capsys.readouterr().out

    def test_update_after_a_split_removes_the_line(self, tmp_path: Path) -> None:
        root = _package(
            tmp_path, {"asm/x.py": _branchy("big", 14) + _branchy("other", 13)}
        )
        baseline = tmp_path / "complexity-baseline.txt"
        baseline.write_text(ratchet.format_entries(ratchet.run_ruff(12, root)))
        assert "big" in baseline.read_text()

        # Split `big` into two simple halves.
        (root / "src/lucille/asm/x.py").write_text(
            _branchy("big", 6) + _branchy("big_rest", 6) + _branchy("other", 13)
        )
        assert _check(root, baseline) == 0  # simpler is never a failure
        baseline.write_text(ratchet.format_entries(ratchet.run_ruff(12, root)))
        assert baseline.read_text() == "src/lucille/asm/x.py::other 14\n"

    def test_main_update_and_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        current = [("src/lucille/cobol/x.py::f", 13)]
        monkeypatch.setattr(ratchet, "run_ruff", lambda limit: current)
        baseline = tmp_path / "b.txt"
        args = ["--baseline", str(baseline), "--update", "--allow-grow"]
        assert ratchet.main(args) == 0
        assert baseline.read_text() == "src/lucille/cobol/x.py::f 13\n"
        assert ratchet.main(["--baseline", str(baseline)]) == 0
        current.append(("src/lucille/cobol/x.py::g", 13))
        assert ratchet.main(["--baseline", str(baseline)]) == 1

    def test_update_never_grows_the_baseline_by_itself(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        current = [("src/lucille/cobol/x.py::f", 14), ("src/lucille/cobol/x.py::g", 13)]
        monkeypatch.setattr(ratchet, "run_ruff", lambda limit: current)
        baseline = tmp_path / "b.txt"
        baseline.write_text("src/lucille/cobol/x.py::f 13\n", encoding="utf-8")
        assert ratchet.main(["--baseline", str(baseline), "--update"]) == 1
        assert baseline.read_text() == "src/lucille/cobol/x.py::f 13\n"

        args = ["--baseline", str(baseline), "--update", "--allow-grow"]
        assert ratchet.main(args) == 0
        assert baseline.read_text() == ratchet.format_entries(current)


class TestCompare:
    def test_new_worse_and_fixed(self) -> None:
        current = [("a::f", 14), ("a::g", 20), ("b::h", 13)]
        baseline = [("a::f", 15), ("a::g", 18), ("c::gone", 30)]
        new, worse, fixed = ratchet.compare(current, baseline)
        assert new == [("b::h", 13)]
        assert worse == [("a::g", 18, 20)]
        assert fixed == [("a::f", 15), ("c::gone", 30)]

    def test_same_name_twice_in_a_file_pairs_highest_first(self) -> None:
        new, worse, fixed = ratchet.compare(
            [("a::f", 13), ("a::f", 20), ("a::f", 14)], [("a::f", 20), ("a::f", 14)]
        )
        assert (new, worse, fixed) == ([("a::f", 13)], [], [])


class TestRename:
    def test_rename_maps_path_prefixes(self) -> None:
        baseline = [
            ("src/lucille/cobol/jcl/a.py::f", 13),
            ("src/lucille/cobolx.py::g", 14),
        ]
        assert ratchet.rename(baseline, [("src/lucille/cobol/", "src/lucille/w")]) == [
            ("src/lucille/cobolx.py::g", 14),
            ("src/lucille/w/jcl/a.py::f", 13),
        ]


class TestFiles:
    def test_read_baseline_rejects_a_malformed_line(self, tmp_path: Path) -> None:
        path = tmp_path / "b.txt"
        path.write_text("src/a.py::f thirteen\n", encoding="utf-8")
        with pytest.raises(ValueError):
            ratchet.read_baseline(path)

    def test_limit_comes_from_pyproject(self, tmp_path: Path) -> None:
        assert ratchet.max_complexity() == 12
        cfg = tmp_path / "pyproject.toml"
        cfg.write_text("[tool.ruff.lint.mccabe]\nmax-complexity = 9\n")
        assert ratchet.max_complexity(cfg) == 9
        assert ratchet.max_complexity(tmp_path / "missing.toml") == 12

    def test_parse_ruff_rejects_a_file_outside_the_root(self, tmp_path: Path) -> None:
        out = json.dumps(
            [
                {
                    "code": "C901",
                    "message": "`f` is too complex (13 > 12)",
                    "filename": str(tmp_path / "elsewhere.py"),
                    "location": {"row": 1},
                }
            ]
        )
        with pytest.raises(RuntimeError):
            ratchet.parse_ruff(out, PACKAGE_ROOT)

    def test_parse_ruff_rejects_other_diagnostics(self) -> None:
        out = json.dumps([{"code": None, "message": "SyntaxError", "filename": "x"}])
        with pytest.raises(RuntimeError):
            ratchet.parse_ruff(out)

    def test_ruff_c901_is_left_to_the_ratchet(self) -> None:
        import tomllib

        cfg = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text())
        lint = cfg["tool"]["ruff"]["lint"]
        assert "C901" not in lint["select"]
        assert not any("C901" in v for v in lint["per-file-ignores"].values())


def test_the_committed_baseline_passes() -> None:
    assert ratchet.BASELINE == PACKAGE_ROOT / "complexity-baseline.txt"
    assert ratchet.main([]) == 0
