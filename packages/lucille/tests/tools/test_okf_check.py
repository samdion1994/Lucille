"""Unit tests for ``tools/okf_check.py`` multi-language validation and page-size budget."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT / "tools"))

import okf_check  # noqa: E402


class TestMultiLanguageImports:
    @pytest.mark.parametrize(
        "snippet",
        [
            "from lucille import __version__",
            "from lucille.cli import GROUPS, RETIRED, TOP, main, run",
            "from lucille.core.config import resolve, migrate_command",
            "from lucille.jcl.api import has_job_card, dataset_key",
            "from lucille.defs import detect_definition_kind, parse_definitions",
            "from lucille.scan.api import scan_repository, query_lineage",
            "from lucille.workspace.api import cobol_commands, floorplan_main",
            "from lucille.mock.dsl.generator import scaffold_cut",
        ],
    )
    def test_valid_imports_across_subpackages_pass(
        self, tmp_path: Path, snippet: str
    ) -> None:
        doc = tmp_path / "page.md"
        assert okf_check.check_imports(doc, f"```python\n{snippet}\n```\n") == []

    @pytest.mark.parametrize(
        ("snippet", "expected_fragment"),
        [
            ("from lucille.cli import NotARealExport", "lucille.cli"),
            ("from lucille.jcl.api import missing_jcl_fn", "lucille.jcl.api"),
            ("from lucille.scan.no_such_mod import foo", "cannot import"),
            ("from lucille.mock.dsl.generator import X", "no name 'X'"),
            ("from lucille.core import does_not_exist", "lucille.core"),
        ],
    )
    def test_broken_imports_across_subpackages_fail(
        self, tmp_path: Path, snippet: str, expected_fragment: str
    ) -> None:
        doc = tmp_path / "page.md"
        problems = okf_check.check_imports(doc, snippet)
        assert [p.kind for p in problems] == ["import"]
        assert expected_fragment in problems[0].message


class TestMultiLanguageDottedNames:
    @pytest.mark.parametrize(
        "dotted",
        [
            "lucille.cli.main",
            "lucille.cli.RETIRED",
            "lucille.core.config.resolve",
            "lucille.config.resolve",
            "lucille.jcl.api.dataset_key",
            "lucille.scan.api.scan_repository",
            "lucille.workspace.agent.Workspace",
            "lucille.mock.api.command_help",
            "lucille.cobol.generators.ProgramFixtureGenerator",
        ],
    )
    def test_valid_dotted_names_resolve(self, dotted: str) -> None:
        assert okf_check.resolve_dotted(dotted) is None

    @pytest.mark.parametrize(
        "dotted",
        [
            "lucille.cli.no_such_fn",
            "lucille.jcl.api.missing_helper",
            "lucille.pl1.core",
            "lucille.defs.no_such_parser",
            "lucille.scan.api.nonexistent",
            "lucille.cobol.ProgramFixtureGenerator",
        ],
    )
    def test_broken_dotted_names_fail(self, tmp_path: Path, dotted: str) -> None:
        doc = tmp_path / "page.md"
        problems = okf_check.check_dotted_names(doc, f"See `{dotted}`.\n")
        assert [p.kind for p in problems] == ["name"]
        assert dotted in problems[0].message

    def test_non_subpackage_filenames_are_ignored(self, tmp_path: Path) -> None:
        doc = tmp_path / "page.md"
        text = "Reads `lucille.toml`, `lucille.cmd`, and `lucille.db`.\n"
        assert okf_check.check_dotted_names(doc, text) == []

    def test_missing_third_party_dependency_reports_import_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real_import = importlib.import_module

        def fake_import(name: str, package: str | None = None) -> object:
            if name == "lucille.mcp.cobol":
                raise ModuleNotFoundError("No module named 'mcp'", name="mcp")
            return real_import(name, package)

        monkeypatch.setattr(importlib, "import_module", fake_import)
        reason = okf_check.resolve_dotted("lucille.mcp.cobol.build_server")
        assert reason is not None
        assert "importing lucille.mcp.cobol raised" in reason
        assert "mcp" in reason


class TestPageSizeBudget:
    def test_under_and_at_limit_pass(self, tmp_path: Path) -> None:
        doc = tmp_path / "page.md"
        assert (
            okf_check.check_page_size(doc, "x\n" * 10, max_lines=10, baseline={}) == []
        )

    def test_over_limit_without_baseline_fails(self, tmp_path: Path) -> None:
        doc = tmp_path / "page.md"
        problems = okf_check.check_page_size(doc, "x\n" * 11, max_lines=10, baseline={})
        assert [p.kind for p in problems] == ["size"]
        assert problems[0].line == 11
        assert "11 lines exceeds topic-page budget of 10" in problems[0].message

    def test_baselined_page_allows_up_to_baseline_and_blocks_growth(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(okf_check, "REPO_ROOT", tmp_path)
        doc = tmp_path / ".okf" / "scan" / "big.md"
        baseline = {".okf/scan/big.md": 15}
        assert (
            okf_check.check_page_size(doc, "x\n" * 15, max_lines=10, baseline=baseline)
            == []
        )
        problems = okf_check.check_page_size(
            doc, "x\n" * 16, max_lines=10, baseline=baseline
        )
        assert [p.kind for p in problems] == ["size"]
        assert "baselined budget of 15" in problems[0].message

    def test_read_and_write_size_baseline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        okf_root = tmp_path / ".okf"
        (okf_root / "scan").mkdir(parents=True)
        (okf_root / "scan" / "history").mkdir()
        small = okf_root / "scan" / "small.md"
        big = okf_root / "scan" / "big.md"
        log = okf_root / "scan" / "log.md"
        hist = okf_root / "scan" / "history" / "old.md"
        small.write_text("a\n" * 5, encoding="utf-8")
        big.write_text("b\n" * 12, encoding="utf-8")
        log.write_text("c\n" * 50, encoding="utf-8")
        hist.write_text("d\n" * 50, encoding="utf-8")

        monkeypatch.setattr(okf_check, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(okf_check, "OKF_ROOT", okf_root)
        baseline_file = tmp_path / "okf-size-baseline.txt"

        written = okf_check.write_size_baseline(baseline_file, max_lines=10)
        assert written == {".okf/scan/big.md": 12}
        assert okf_check.read_size_baseline(baseline_file) == {".okf/scan/big.md": 12}

        # Shrinking below cap empties the baseline cleanly.
        big.write_text("b\n" * 8, encoding="utf-8")
        written_after = okf_check.write_size_baseline(baseline_file, max_lines=10)
        assert written_after == {}
        assert baseline_file.read_text(encoding="utf-8") == ""
        assert okf_check.read_size_baseline(baseline_file) == {}


class TestCheckFileRouting:
    def test_non_cobol_bundle_checks_imports_names_paths_links_and_size(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / ".okf"
        (root / "cobol").mkdir(parents=True)
        (root / "cli").mkdir()
        (root / "cli" / "history").mkdir()
        monkeypatch.setattr(okf_check, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(okf_check, "OKF_ROOT", root)
        monkeypatch.setattr(okf_check, "OKF_DIR", root / "cobol")
        monkeypatch.setattr(okf_check, "MAX_PAGE_LINES", 5)

        page = root / "cli" / "index.md"
        page.write_text(
            "from lucille.cli import MissingThing\n"
            "`lucille.cli.no_such_attr`\n"
            "`src/lucille/cli/missing.py`\n"
            "[broken](missing.md)\n"
            "`MadeUpCamelCase`\n"
            "extra line\n",
            encoding="utf-8",
        )
        kinds = sorted(p.kind for p in okf_check.check_file(page, size_baseline={}))
        # No cobol-only `symbol` check; catches link, import, name, path, size.
        assert kinds == ["import", "link", "name", "path", "size"]

        # Closed archives skip everything except links.
        log = root / "cli" / "log.md"
        log.write_text(
            "from lucille.cli import MissingThing\n"
            "`lucille.cli.no_such_attr`\n" + "line\n" * 20,
            encoding="utf-8",
        )
        assert okf_check.check_file(log, size_baseline={}) == []

        hist = root / "cli" / "history" / "old.md"
        hist.write_text(
            "`lucille.cli.no_such_attr`\n" + "line\n" * 20, encoding="utf-8"
        )
        assert okf_check.check_file(hist, size_baseline={}) == []

    def test_agent_docs_discovered_and_exempt_from_okf_size_cap(self) -> None:
        assert (PACKAGE_ROOT / "src/lucille/cobol/AGENTS.md") in okf_check.EXTRA_FILES
        agent_docs = okf_check.agent_doc_files()
        assert (PACKAGE_ROOT / "src/lucille/cli/AGENTS.md") in agent_docs
        assert (PACKAGE_ROOT / "src/lucille/cobol/AGENTS.md") not in agent_docs
