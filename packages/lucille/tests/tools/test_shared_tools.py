"""The shared scripts in ``tools/``: OKF staleness, mypy ratchet, coverage floors.

Each language used to carry its own copy of these; the monorepo keeps one
copy of each, so these tests pin the behaviour every language relies on.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE_ROOT / "tools"))

import coverage_floors  # noqa: E402
import mypy_ratchet  # noqa: E402
import okf_staleness_check as okf  # noqa: E402

LANGS_WITH_MAPS = okf.LANGUAGES


class TestOkfMaps:
    @pytest.mark.parametrize("lang", LANGS_WITH_MAPS)
    def test_every_mapped_page_exists(self, lang: str) -> None:
        okf_map = okf.load_map(lang)
        pages = {page for _, pages in okf_map.OKF_MAP for page in pages}
        if okf_map.OKF_LOG:
            pages.add(okf_map.OKF_LOG)
        missing = sorted(p for p in pages if not (PACKAGE_ROOT / p).is_file())
        assert not missing, f"{lang} map names missing pages: {missing}"

    @pytest.mark.parametrize("lang", LANGS_WITH_MAPS)
    def test_map_stays_inside_its_language(self, lang: str) -> None:
        okf_map = okf.load_map(lang)
        assert okf_map.MATCH in ("first", "all")
        allowed = (
            f"src/lucille/{lang}/",
            f"tests/{lang}/",
            f"src/lucille/mcp/{lang}.py",
        )
        if lang == "cobol":
            # The server's page, .okf/cobol/mcp.md, covers its command too.
            allowed += ("src/lucille/mcp/", "tests/mcp/")
        pages_allowed: tuple[str, ...] = (f".okf/{lang}/",)
        if lang == "workspace":
            # The agent tools moved out of lucille.cobol (R11) keep their page,
            # .okf/cobol/mcp.md, which tools/okf_check.py verifies.
            pages_allowed += (".okf/cobol/mcp.md",)
        for prefix, pages in okf_map.OKF_MAP:
            assert prefix.startswith(allowed), prefix
            assert all(p.startswith(pages_allowed) for p in pages), pages

    @pytest.mark.parametrize("lang", LANGS_WITH_MAPS)
    def test_tests_tree_is_covered(self, lang: str) -> None:
        assert okf.get_okf_files(f"tests/{lang}/test_x.py")

    def test_paths_outside_a_language_are_not_covered(self) -> None:
        assert okf.get_okf_files("README.md") == []
        assert okf.get_okf_files("tools/okf_check.py") == []
        assert okf.get_okf_files("design/mock/index.md") == []
        assert okf.get_okf_files("src/lucille/jcl/AGENTS.md") == []
        assert okf.get_okf_files("src/lucille/jcl/CLAUDE.md") == []
        assert okf.get_okf_files("src/lucille/cobol/README.md") == []

    @pytest.mark.parametrize("lang", LANGS_WITH_MAPS)
    def test_every_module_of_the_language_is_covered(self, lang: str) -> None:
        # #377: a package left out of a map (asm/macros/, pl1/cli/) never
        # asked for its page, and nothing noticed.
        src = PACKAGE_ROOT / "src" / "lucille" / lang
        modules = sorted(
            p.relative_to(PACKAGE_ROOT).as_posix()
            for p in src.rglob("*.py")
            if "__pycache__" not in p.parts
        )
        assert modules
        uncovered = [m for m in modules if not okf.get_okf_files(m)]
        assert not uncovered, f"{lang} map covers none of: {uncovered}"

    @pytest.mark.parametrize(
        ("source", "page"),
        [
            ("src/lucille/asm/macros/expander.py", ".okf/asm/macros.md"),
            ("src/lucille/asm/macros/expressions.py", ".okf/asm/macros.md"),
            ("src/lucille/asm/macros/library.py", ".okf/asm/macros.md"),
            ("src/lucille/pl1/cli/parse.py", ".okf/pl1/cli.md"),
            ("src/lucille/pl1/plugins/options.py", ".okf/pl1/parser.md"),
            ("src/lucille/pl1/_margins.py", ".okf/pl1/parser.md"),
            ("src/lucille/pl1/_source_manager.py", ".okf/pl1/parser.md"),
        ],
    )
    def test_asm_macros_and_pl1_cli_ask_for_their_pages(
        self, source: str, page: str
    ) -> None:
        assert page in okf.missing_updates(source, set())
        assert okf.missing_updates(source, {page}) == []

    def test_mock_is_mapped_by_package_without_the_log(self) -> None:
        # #70: mock changes ask for their page; the log no longer stands in.
        pages = okf.get_okf_files("src/lucille/mock/cli/main.py")
        assert pages
        assert all(p.startswith(".okf/mock/cli") for p in pages)
        assert ".okf/mock/log.md" not in pages
        assert (
            okf.get_okf_files("src/lucille/mock/_state.py")[0] == ".okf/mock/index.md"
        )

    def test_cli_is_mapped_and_covers_source_and_tests(self) -> None:
        assert "cli" in okf.LANGUAGES
        assert okf.get_okf_files("src/lucille/cli/__init__.py") == [".okf/cli/index.md"]
        assert okf.get_okf_files("tests/cli/test_controller.py") == [
            ".okf/cli/index.md"
        ]
        assert okf.missing_updates("src/lucille/cli/__init__.py", set()) == [
            ".okf/cli/index.md"
        ]
        assert (
            okf.missing_updates("src/lucille/cli/__init__.py", {".okf/cli/index.md"})
            == []
        )

    @pytest.mark.parametrize(
        ("source", "expected_first"),
        [
            ("src/lucille/scan/discover.py", ".okf/scan/extraction.md"),
            ("src/lucille/scan/store.py", ".okf/scan/storage-and-incremental.md"),
            ("src/lucille/scan/relations.py", ".okf/scan/flows-metrics-relations.md"),
            ("src/lucille/workspace/cli/ask.py", ".okf/workspace/cli.md"),
            (
                "src/lucille/workspace/floorplan/graph.py",
                ".okf/workspace/floorplan.md",
            ),
            (
                "src/lucille/workspace/docs/cli.py",
                ".okf/workspace/docs-testdata-bench.md",
            ),
        ],
    )
    def test_scan_and_workspace_split_pages_are_mapped(
        self, source: str, expected_first: str
    ) -> None:
        assert okf.get_okf_files(source)[0] == expected_first
        assert okf.missing_updates(source, set()) == [expected_first]
        assert okf.missing_updates(source, {expected_first}) == []


class TestMissingUpdates:
    def test_all_mode_needs_every_page(self) -> None:
        pages = okf.get_okf_files("src/lucille/cobol/_literals.py")
        assert len(pages) == 2
        assert okf.missing_updates("src/lucille/cobol/_literals.py", {pages[0]}) == [
            pages[1]
        ]
        assert okf.missing_updates("src/lucille/cobol/_literals.py", set(pages)) == []

    def test_first_mode_is_covered_by_any_page_not_the_log(self) -> None:
        src = "src/lucille/jcl/explosion.py"
        pages = okf.get_okf_files(src)
        assert pages[0].endswith("proc-expansion.md")
        assert okf.missing_updates(src, set()) == [pages[0]]
        assert okf.missing_updates(src, {pages[-1]}) == []
        assert okf.missing_updates(src, {".okf/jcl/log.md"}) == [pages[0]]

    @pytest.mark.parametrize("lang", LANGS_WITH_MAPS)
    def test_no_bundle_log_stands_in_for_a_page(self, lang: str) -> None:
        assert okf.load_map(lang).OKF_LOG is None

    def test_okf_pages_never_owe_an_update(self) -> None:
        assert okf.missing_updates(".okf/asm/lexer.md", set()) == []


class TestOkfGitMode:
    """The hook runs from the git root, two levels above the package."""

    def test_an_unknown_ref_fails_instead_of_passing(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # CodeRabbit on PR 142: `--mode=diff HEAD^1` in a shallow clone listed
        # no files and passed.
        git_root = PACKAGE_ROOT.parents[1]
        assert okf._git_mode(git_root, "no-such-ref-for-okf-check") == 2
        assert "could not list the changed files" in capsys.readouterr().out

    def test_git_paths_are_translated_to_package_paths(self) -> None:
        assert okf._package_prefix(PACKAGE_ROOT.parents[1]) == "packages/lucille/"
        assert okf._package_prefix(PACKAGE_ROOT) == ""
        staged = okf._to_package_paths(
            ["packages/lucille/src/lucille/asm/lexer.py", "README.md"],
            "packages/lucille/",
        )
        assert staged == {"src/lucille/asm/lexer.py"}
        assert okf.missing_updates("src/lucille/asm/lexer.py", staged) == [
            ".okf/asm/lexer.md"
        ]


class TestMypyRatchet:
    def test_normalize_drops_line_numbers(self) -> None:
        out = (
            "src/lucille/a.py:12:5: error: Bad thing  [misc]\n"
            "src/lucille/a.py:40: note: ignored\n"
        )
        assert mypy_ratchet.normalize(out) == [
            "src/lucille/a.py: error: Bad thing  [misc]"
        ]

    def test_compare_counts_duplicates(self) -> None:
        new, fixed = mypy_ratchet.compare(["a", "a", "b"], ["a", "c"])
        assert new == ["a", "b"]
        assert fixed == ["c"]

    def test_baseline_sits_beside_pyproject(self) -> None:
        assert mypy_ratchet.BASELINE == PACKAGE_ROOT / "mypy-baseline.txt"
        assert mypy_ratchet.BASELINE.is_file()

    def test_errors_of_a_moved_file_are_not_new(self) -> None:
        new = ["src/b/a.py: error: X  [misc]", "src/c.py: error: Y  [misc]"]
        fixed = ["src/a.py: error: X  [misc]"]
        moved = mypy_ratchet.match_moves(new, fixed, lambda path: False)
        assert moved == (["src/c.py: error: Y  [misc]"], [])

    def test_a_deleted_file_does_not_excuse_errors_in_other_files(self) -> None:
        new = ["src/lucille/jcl/x.py: error: X  [no-untyped-def]"]
        fixed = ["src/lucille/old.py: error: X  [no-untyped-def]"]
        assert mypy_ratchet.match_moves(new, fixed, lambda path: False) == (
            new,
            fixed,
        )

    def test_a_fixed_error_in_a_file_that_still_exists_excuses_nothing(self) -> None:
        new = ["src/b/a.py: error: X  [misc]"]
        fixed = ["src/a.py: error: X  [misc]"]
        assert mypy_ratchet.match_moves(new, fixed, lambda path: True) == (new, fixed)

    def test_each_gone_error_excuses_one_new_error(self) -> None:
        new = ["src/b/a.py: error: X  [misc]"] * 2
        fixed = ["src/a.py: error: X  [misc]"]
        assert mypy_ratchet.match_moves(new, fixed, lambda path: False) == (
            ["src/b/a.py: error: X  [misc]"],
            [],
        )

    def test_rename_maps_path_prefixes(self) -> None:
        baseline = [
            "src/lucille/config.py: error: X  [misc]",
            "src/lucille/configs/a.py: error: Y  [misc]",
            "src/lucille/cobol/jcl/a.py: error: Z  [misc]",
        ]
        renames = [
            ("src/lucille/config.py", "src/lucille/core/config.py"),
            ("src/lucille/cobol/jcl", "src/lucille/jcl/adapter"),
        ]
        assert mypy_ratchet.rename(baseline, renames) == [
            "src/lucille/core/config.py: error: X  [misc]",
            "src/lucille/configs/a.py: error: Y  [misc]",
            "src/lucille/jcl/adapter/a.py: error: Z  [misc]",
        ]

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ("src/lucille/cobol/jcl/", "src/lucille/jcl/adapter"),
            ("src/lucille/cobol/jcl", "src/lucille/jcl/adapter/"),
            ("src/lucille/cobol/jcl/", "src/lucille/jcl/adapter/"),
        ],
    )
    def test_rename_ignores_trailing_slashes(self, old: str, new: str) -> None:
        baseline = ["src/lucille/cobol/jcl/a.py: error: Z  [misc]"]
        assert mypy_ratchet.rename(baseline, [(old, new)]) == [
            "src/lucille/jcl/adapter/a.py: error: Z  [misc]"
        ]

    def test_rename_saves_the_baseline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        baseline = tmp_path / "baseline.txt"
        baseline.write_text(
            "src/lucille/old/a.py: error: Z  [misc]\n", encoding="utf-8"
        )
        monkeypatch.setattr(
            mypy_ratchet,
            "run_mypy",
            lambda targets: ["src/lucille/new/a.py: error: Z  [misc]"],
        )
        argv = [
            "--baseline",
            str(baseline),
            "--rename",
            "src/lucille/old",
            "src/lucille/new",
        ]
        assert mypy_ratchet.main(argv) == 0
        assert baseline.read_text(encoding="utf-8") == (
            "src/lucille/new/a.py: error: Z  [misc]\n"
        )


class TestCoverageFloors:
    def test_every_language_has_a_floor(self) -> None:
        floors = coverage_floors.read_floors()
        assert set(floors) == {
            "jcl",
            "cobol",
            "pl1",
            "asm",
            "defs",
            "mock",
            "core",
            "mcp",
            "scan",
            "workspace",
        }

    def test_global_floor_is_set(self) -> None:
        data = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text())
        addopts = data["tool"]["pytest"]["ini_options"]["addopts"]
        assert any(opt.startswith("--cov-fail-under=") for opt in addopts)

    def test_language_of(self) -> None:
        assert coverage_floors.language_of("src/lucille/jcl/parser.py") == "jcl"
        assert coverage_floors.language_of("/x/src/lucille/mock/cli/main.py") == "mock"
        assert coverage_floors.language_of("src/lucille/__init__.py") is None
        assert coverage_floors.language_of("tools/x.py") is None

    def test_per_language_is_branch_aware(self) -> None:
        def entry(lines: int, hit: int, br: int, br_hit: int) -> dict[str, object]:
            return {
                "summary": {
                    "num_statements": lines,
                    "covered_lines": hit,
                    "num_branches": br,
                    "covered_branches": br_hit,
                }
            }

        report = {
            "files": {
                "src/lucille/jcl/a.py": entry(10, 9, 0, 0),
                "src/lucille/jcl/b.py": entry(6, 3, 4, 3),
                "src/lucille/__init__.py": entry(1, 0, 0, 0),
            }
        }
        assert coverage_floors.per_language(report) == {"jcl": 75.0}

    def test_check_reports_low_and_missing(self) -> None:
        problems = coverage_floors.check({"jcl": 89.0}, {"jcl": 90.0, "asm": 80.0})
        assert len(problems) == 2
        assert problems[0].startswith("asm: no coverage data")
        assert "under its floor" in problems[1]
