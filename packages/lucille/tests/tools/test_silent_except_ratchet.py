"""tools/silent_except_ratchet.py: catch-all handlers that swallow the error."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE_ROOT / "tools"))

import silent_except_ratchet as ratchet  # noqa: E402


def _package(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, source in files.items():
        path = tmp_path / "src" / "lucille" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return tmp_path


def _handler(body: str, catch: str = "Exception") -> ast.ExceptHandler:
    source = f"try:\n    pass\nexcept {catch}:\n" + "".join(
        f"    {line}\n" for line in body.splitlines()
    )
    node = ast.parse(source).body[0]
    assert isinstance(node, ast.Try)
    return node.handlers[0]


def _check(root: Path, baseline: Path) -> int:
    handlers = ratchet.run_ruff(root)
    current = ratchet.count(handlers)
    new, worse, fixed = ratchet.compare(current, ratchet.read_baseline(baseline))
    return ratchet.report(handlers, new, worse, fixed, baseline.name)


SILENT = "def f():\n    try:\n        g()\n    except Exception:\n        return None\n"


class TestIsSilent:
    @pytest.mark.parametrize(
        "body",
        ["pass", "return None", "x = {}\ncontinue_ = 1", "failed.add(path)"],
    )
    def test_a_handler_leaving_no_trace_is_silent(self, body: str) -> None:
        assert ratchet.is_silent(_handler(body))

    @pytest.mark.parametrize(
        ("body", "catch"),
        [
            ("raise", "Exception"),
            ("raise ValueError('x') from None", "Exception"),
            ("logger.debug('cannot read', exc_info=True)", "Exception"),
            ("log.warning('x')\nreturn None", "Exception"),
            ("warnings.warn('x')", "Exception"),
            ("print('x', file=sys.stderr)", "Exception"),
            ("caveats.append(str(exc))", "Exception as exc"),
            ("return {'error': exc}", "Exception as exc"),
        ],
    )
    def test_a_handler_that_surfaces_the_error_is_not(
        self, body: str, catch: str
    ) -> None:
        assert not ratchet.is_silent(_handler(body, catch))

    @pytest.mark.parametrize(
        ("body", "catch"),
        [
            ("return None", "Exception as exc"),
            ("exc = None\nreturn None", "Exception as exc"),
            ("del exc", "Exception as exc"),
            ("return math.log(x)", "Exception"),
            ("self.error = True", "Exception"),
            ("return result.warn()", "Exception"),
            ("def cb():\n    raise ValueError\nreturn cb", "Exception"),
            ("return lambda: logger.debug('x')", "Exception"),
        ],
    )
    def test_lookalikes_of_surfacing_are_still_silent(
        self, body: str, catch: str
    ) -> None:
        assert ratchet.is_silent(_handler(body, catch))

    @pytest.mark.parametrize(
        "body",
        [
            "self._logger.info('x')",
            "LOGGER.error('x')",
            "logging.debug('x')",
            "_log.log(10, 'x')",
        ],
    )
    def test_any_logger_name_counts(self, body: str) -> None:
        assert not ratchet.is_silent(_handler(body))


class TestRunRuff:
    def test_reports_silent_handlers_by_enclosing_function(
        self, tmp_path: Path
    ) -> None:
        source = (
            SILENT
            + "class Parser:\n"
            + "    def parse(self):\n"
            + "        def inner():\n"
            + "            try:\n                g()\n"
            + "            except BaseException:\n                pass\n"
            + "        try:\n            g()\n"
            + "        except (ValueError, Exception):\n            return 1\n"
            + "try:\n    import h\nexcept Exception:\n    h = None\n"
        )
        root = _package(tmp_path, {"cobol/x.py": source})
        found = ratchet.run_ruff(root)
        assert [key for key, _ in found] == [
            "src/lucille/cobol/x.py::<module>",
            "src/lucille/cobol/x.py::Parser.parse",
            "src/lucille/cobol/x.py::Parser.parse.<locals>.inner",
            "src/lucille/cobol/x.py::f",
        ]
        assert ratchet.count(found)[0] == ("src/lucille/cobol/x.py::<module>", 1)

    def test_a_handler_in_a_class_body_belongs_to_the_class(
        self, tmp_path: Path
    ) -> None:
        body = "    try:\n        import h\n    except Exception:\n        h = None\n"
        source = f"class A:\n{body}class B:\n{body}"
        root = _package(tmp_path, {"cobol/x.py": source})
        assert ratchet.count(ratchet.run_ruff(root)) == [
            ("src/lucille/cobol/x.py::A", 1),
            ("src/lucille/cobol/x.py::B", 1),
        ]

    def test_narrow_logged_and_reraised_handlers_are_not_reported(
        self, tmp_path: Path
    ) -> None:
        source = (
            "import logging\nlogger = logging.getLogger(__name__)\n"
            "def f():\n"
            "    try:\n        g()\n    except ValueError:\n        return 0\n"
            "    try:\n        g()\n    except Exception:\n"
            "        logger.debug('g failed', exc_info=True)\n"
            "    try:\n        g()\n    except Exception:\n        raise\n"
            "    try:\n        g()\n    except Exception as exc:\n"
            "        return str(exc)\n"
        )
        root = _package(tmp_path, {"mock/x.py": source})
        assert ratchet.run_ruff(root) == []

    def test_a_noqa_marker_does_not_hide_a_handler(self, tmp_path: Path) -> None:
        source = SILENT.replace(
            "except Exception:", "except Exception:  # noqa: BLE001"
        )
        root = _package(tmp_path, {"mock/x.py": source})
        assert [key for key, _ in ratchet.run_ruff(root)] == [
            "src/lucille/mock/x.py::f"
        ]

    def test_a_syntax_error_is_not_silently_skipped(self, tmp_path: Path) -> None:
        root = _package(tmp_path, {"cobol/x.py": "def broken(:\n"})
        with pytest.raises(RuntimeError):
            ratchet.run_ruff(root)


class TestRatchet:
    def test_a_new_silent_handler_fails_and_names_its_line(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = _package(tmp_path, {"scan/x.py": SILENT})
        baseline = tmp_path / "silent-except-baseline.txt"
        baseline.write_text("src/lucille/scan/x.py::f 1\n", encoding="utf-8")
        assert _check(root, baseline) == 0

        (root / "src/lucille/scan/y.py").write_text(SILENT.replace("f()", "h()"))
        capsys.readouterr()
        assert _check(root, baseline) == 1
        out = capsys.readouterr().out
        assert "src/lucille/scan/y.py:4 in h" in out
        assert "scan/x.py" not in out

    def test_a_second_silent_handler_in_a_baselined_function_fails(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        twice = SILENT + "    try:\n        g()\n    except Exception:\n        pass\n"
        root = _package(tmp_path, {"scan/x.py": twice})
        baseline = tmp_path / "silent-except-baseline.txt"
        baseline.write_text("src/lucille/scan/x.py::f 1\n", encoding="utf-8")
        assert _check(root, baseline) == 1
        out = capsys.readouterr().out
        assert "src/lucille/scan/x.py in f: 1 -> 2 (lines 4, 8)" in out
        assert "not in" not in out

    def test_a_fixed_handler_passes_and_asks_for_an_update(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fixed = SILENT.replace("return None", "logger.debug('x')\n        return None")
        root = _package(tmp_path, {"workspace/x.py": fixed})
        baseline = tmp_path / "silent-except-baseline.txt"
        baseline.write_text("src/lucille/workspace/x.py::f 1\n", encoding="utf-8")
        assert _check(root, baseline) == 0
        assert "--update" in capsys.readouterr().out


class TestMain:
    def test_update_shrinks_but_never_grows_without_allow_grow(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _package(tmp_path, {"mock/x.py": SILENT})
        monkeypatch.setattr(
            ratchet, "run_ruff", lambda: ratchet.parse_ruff(_ruff_json(root), root)
        )
        baseline = tmp_path / "base.txt"
        baseline.write_text("", encoding="utf-8")
        assert ratchet.main(["--update", "--baseline", str(baseline)]) == 1
        assert baseline.read_text(encoding="utf-8") == ""
        assert (
            ratchet.main(["--update", "--allow-grow", "--baseline", str(baseline)]) == 0
        )
        assert baseline.read_text(encoding="utf-8") == "src/lucille/mock/x.py::f 1\n"
        assert ratchet.main(["--baseline", str(baseline)]) == 0

    def test_the_repository_baseline_holds(self) -> None:
        assert ratchet.main([]) == 0


def _ruff_json(root: Path) -> str:
    path = root / "src/lucille/mock/x.py"
    return json.dumps(
        [{"code": "BLE001", "filename": str(path), "location": {"row": 4}}]
    )
