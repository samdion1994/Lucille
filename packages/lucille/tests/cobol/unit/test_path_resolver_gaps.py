"""Additional coverage for preprocess/path_resolver.py.

Targets branches not exercised by test_path_resolver_coverage.py:
  - find_copybook_file() size-limit enforcement
  - PathResolver._build_directory_index() non-file entries skipped
  - case-insensitive directory index construction
  - resolve() tier-2 size enforcement
  - resolve() tier-3 fallback via library qualifier
"""

import os
import sys
from pathlib import Path

import pytest

from lucille.cobol.preprocess import CopybookNotFoundError, CopybookSizeExceededError
from lucille.cobol.preprocess.copybook_expander import expand_copybooks
from lucille.cobol.preprocess.models import CopybookSearchPath
from lucille.cobol.preprocess.path_resolver import PathResolver, find_copybook_file


class TestFindCopybookSizeLimit:
    def test_oversized_file_rejected(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        (d / "BIG.cpy").write_text("X" * 500)

        config = CopybookSearchPath(directories=[str(d)], max_file_size=10)
        with pytest.raises(CopybookSizeExceededError):
            find_copybook_file("BIG", config)


class TestDirectoryIndex:
    def test_subdirectories_skipped_in_index(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        (d / "REAL.cpy").write_text("01 R.")
        # A nested directory must not be indexed as a copybook file.
        (d / "NESTED").mkdir()

        # Pin case_sensitive so the exact-filename branch is exercised on
        # every platform (the default auto-detects False on Windows/macOS,
        # which upper-cases the index keys instead).
        config = CopybookSearchPath(directories=[str(d)], case_sensitive=True)
        resolver = PathResolver(config)
        index = resolver._build_directory_index()
        # The index records the full filename only; a bare stem key would
        # let `COPY REAL` hit a file of any extension (REAL.bak, ...).
        assert "REAL.cpy" in index
        assert "REAL" not in index
        assert "NESTED" not in index

    def test_case_insensitive_index(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        (d / "Employee.cpy").write_text("01 E.")

        config = CopybookSearchPath(directories=[str(d)], case_sensitive=False)
        resolver = PathResolver(config)
        # Lower-case lookup succeeds against the upper-cased index keys.
        path = resolver.resolve("employee")
        assert path.lower().endswith("employee.cpy")

    def test_missing_directory_skipped(self, tmp_path):
        config = CopybookSearchPath(directories=[str(tmp_path / "does-not-exist")])
        resolver = PathResolver(config)
        assert resolver._build_directory_index() == {}


class TestOnDiskCasing:
    """find_copybook_file() must report the on-disk basename casing, not the
    probe casing, on case-insensitive filesystems (Windows/macOS)."""

    def test_extension_probe_reports_on_disk_casing(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        (d / "MEM.CPY").write_text("01 M.")

        # Default extension order probes ".cpy" before ".CPY"; on a
        # case-insensitive filesystem the first probe already hits the file.
        config = CopybookSearchPath(directories=[str(d)])
        path = find_copybook_file("MEM", config)
        assert os.path.basename(path) == "MEM.CPY"
        assert path == str(d / "MEM.CPY")

    def test_member_case_variant_reports_on_disk_casing(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        (d / "Member.cpy").write_text("01 M.")

        config = CopybookSearchPath(directories=[str(d)], case_sensitive=False)
        path = find_copybook_file("MEMBER", config)
        assert os.path.basename(path) == "Member.cpy"

    def test_library_qualifier_reports_on_disk_casing(self, tmp_path):
        d = tmp_path / "copy"
        lib = d / "MYLIB"
        lib.mkdir(parents=True)
        (lib / "MEM.CPY").write_text("01 M.")

        config = CopybookSearchPath(directories=[str(d)])
        path = find_copybook_file("MEM", config, library_qualifier="MYLIB")
        assert os.path.basename(path) == "MEM.CPY"
        assert path == str(lib / "MEM.CPY")


class TestResolveTiers:
    def test_resolution_cache_hit(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        (d / "CACHED.cpy").write_text("01 C.")

        config = CopybookSearchPath(directories=[str(d)])
        resolver = PathResolver(config)
        first = resolver.resolve("CACHED.cpy")
        second = resolver.resolve("CACHED.cpy")  # tier-1 cache hit
        assert first == second

    def test_tier2_size_enforcement(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        (d / "HUGE.cpy").write_text("Z" * 1000)

        config = CopybookSearchPath(directories=[str(d)], max_file_size=5)
        resolver = PathResolver(config)
        with pytest.raises(CopybookSizeExceededError):
            resolver.resolve("HUGE.cpy")

    def test_tier3_fallback_with_library_qualifier(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        lib = d / "MYLIB"
        lib.mkdir()
        (lib / "MEMBER.cpy").write_text("01 M.")

        config = CopybookSearchPath(directories=[str(d)])
        resolver = PathResolver(config)
        # library_qualifier forces the tier-3 full filesystem search.
        path = resolver.resolve("MEMBER", library_qualifier="MYLIB")
        assert path.endswith("MEMBER.cpy")


class TestExcludedFirstHit:
    """#86: an excluded first hit falls through to the next directory's
    same-named file, as Tier 3 (``find_copybook_file``) does."""

    def test_tiers_agree_with_and_without_exclude(self, tmp_path):
        dirs = [tmp_path / d for d in ("a", "b", "c")]
        for d in dirs:
            d.mkdir()
        (dirs[0] / "MEM.cpy").write_text("01 A.\n")
        (dirs[1] / "MEM.cpy").write_text("01 B.\n")
        (dirs[2] / "MEM.cbl").write_text("01 C.\n")
        cfg = CopybookSearchPath(directories=[str(d) for d in dirs])
        first = os.path.abspath(dirs[0] / "MEM.cpy")
        for exclude in ([], [first]):
            tier3 = find_copybook_file("MEM", cfg, None, exclude)
            assert PathResolver(cfg).resolve("MEM", None, exclude) == tier3
        assert PathResolver(cfg).resolve("MEM", None, [first]) == os.path.abspath(
            dirs[1] / "MEM.cpy"
        )


# -- copybook path resolution -----------------------------------------------


def _layout(tmp_path: Path) -> Path:
    root = tmp_path / "copy"
    (root / "mylib").mkdir(parents=True)
    (root / "mylib" / "MEM.cpy").write_text("       01 X PIC X.\n", encoding="utf-8")
    (root / "LIB2").mkdir()
    (root / "LIB2" / "M2.cpy").write_text("       01 Y PIC X.\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    return root


def test_relative_search_directory_with_dotdot_is_not_a_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `--copybook-path ../copy` (or a lucille.toml entry resolved against the
    # config file's directory) made every Tier-3 hit -- any `COPY m OF lib`
    # -- raise PathTraversalError: the ".." check judged the configured
    # directory, not what the COPY statement contributed.
    root = _layout(tmp_path)
    monkeypatch.chdir(tmp_path / "src")
    resolver = PathResolver(CopybookSearchPath(directories=["../copy"]))
    assert resolver.resolve("M2", "LIB2") == str(root / "LIB2" / "M2.cpy")


def test_dotdot_in_the_member_name_is_still_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.preprocess import PathTraversalError

    _layout(tmp_path)
    monkeypatch.chdir(tmp_path / "src")
    config = CopybookSearchPath(directories=["../copy"])
    with pytest.raises(PathTraversalError):
        find_copybook_file("../copy/LIB2/M2", config)


def test_library_directory_matches_case_insensitively_when_search_does(
    tmp_path: Path,
) -> None:
    # With case_sensitive=False the member name was tried in several
    # casings but the library subdirectory only as written, so
    # `COPY MEM OF MYLIB` missed `mylib/MEM.cpy`.
    root = _layout(tmp_path)
    insensitive = CopybookSearchPath(directories=[str(root)], case_sensitive=False)
    assert find_copybook_file("MEM", insensitive, "MYLIB") == str(
        root / "mylib" / "MEM.cpy"
    )
    from lucille.cobol.preprocess import CopybookNotFoundError

    strict = CopybookSearchPath(
        directories=[str(root)], case_sensitive=True, case_fallback=False
    )
    with pytest.raises(CopybookNotFoundError):
        find_copybook_file("MEM", strict, "MYLIB")
    # The default case fallback finds it on a case-sensitive search too.
    sensitive = CopybookSearchPath(directories=[str(root)], case_sensitive=True)
    assert find_copybook_file("MEM", sensitive, "MYLIB") == str(
        root / "mylib" / "MEM.cpy"
    )


case_sensitive_fs = pytest.mark.skipif(
    sys.platform in ("win32", "darwin"),
    reason="needs a case-sensitive filesystem",
)


@case_sensitive_fs
def test_not_found_never_suggests_the_name_it_looked_up_issue_580(
    tmp_path: Path,
) -> None:
    (tmp_path / "ordrec.cpy").write_text("       01 ORD-REC PIC X.\n")
    resolver = PathResolver(
        CopybookSearchPath(directories=[str(tmp_path)], case_fallback=False)
    )
    with pytest.raises(CopybookNotFoundError) as caught:
        resolver.resolve("ORDREC")
    assert "ORDREC" not in caught.value.suggestions
    assert "Did you mean: ORDREC" not in str(caught.value)
    assert caught.value.case_variant_exists
    assert "different letter case" in str(caught.value)


class TestPB6FirstDirectoryWins:
    """P-B6: the first configured search directory wins in every tier."""

    @pytest.fixture()
    def two_dirs(self, tmp_path):
        first = tmp_path / "first"
        second = tmp_path / "second"
        first.mkdir()
        second.mkdir()
        (first / "SHARED.cpy").write_text("       01 FROM-FIRST PIC X.\n")
        (second / "SHARED.cpy").write_text("       01 FROM-SECOND PIC X.\n")
        return first, second

    def test_indexed_lookup_prefers_first_directory(self, two_dirs):
        first, second = two_dirs
        resolver = PathResolver(
            CopybookSearchPath(directories=[str(first), str(second)])
        )
        # Stem-keyed Tier-2 lookup.
        assert resolver.resolve("SHARED") == str(first / "SHARED.cpy")
        # Full-filename-keyed Tier-2 lookup (was last-directory-wins).
        resolver2 = PathResolver(
            CopybookSearchPath(directories=[str(first), str(second)])
        )
        assert resolver2.resolve("SHARED.cpy") == str(first / "SHARED.cpy")

    def test_non_indexed_lookup_prefers_first_directory(self, two_dirs):
        first, second = two_dirs
        config = CopybookSearchPath(directories=[str(first), str(second)])
        assert find_copybook_file("SHARED", config) == str(first / "SHARED.cpy")
        assert find_copybook_file("SHARED.cpy", config) == str(first / "SHARED.cpy")

    def test_reversed_order_flips_the_winner(self, two_dirs):
        first, second = two_dirs
        resolver = PathResolver(
            CopybookSearchPath(directories=[str(second), str(first)])
        )
        assert resolver.resolve("SHARED") == str(second / "SHARED.cpy")


class TestPD1CallerSuppliedPathResolver:
    """P-D1: expand_copybooks must honor a caller-supplied path_resolver."""

    def test_sentinel_resolver_is_used(self, tmp_path):
        (tmp_path / "CUSTREC.cpy").write_text("       01 CUST-REC PIC X(10).\n")

        calls: list[str] = []

        class SentinelResolver(PathResolver):
            def resolve(self, member_name, library_qualifier=None):
                calls.append(member_name)
                return super().resolve(member_name, library_qualifier)

        sentinel = SentinelResolver(CopybookSearchPath(directories=[str(tmp_path)]))
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. EXPPROG.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY CUSTREC.\n"
        )
        result = expand_copybooks(
            source, copybook_paths=[str(tmp_path)], path_resolver=sentinel
        )
        assert calls == ["CUSTREC"]
        assert "CUST-REC" in result.expanded_source


class TestIndexedLookupHonoursConfiguredExtensions:
    """The Tier-2 directory index used to key every file by its bare stem, so
    ``COPY MEM`` resolved to ``MEM.bak`` / ``MEM.txt`` / ``ZZ.exe`` -- any
    extension at all, picked by ``os.scandir()`` order -- instead of walking
    ``CopybookSearchPath.extensions`` in order as Tier 3 does."""

    def _dir(self, tmp_path, names):
        d = tmp_path / "copy"
        d.mkdir()
        for n in names:
            (d / n).write_text(f"       01  {n.split('.')[0]}-REC PIC X.\n")
        return d

    def test_unconfigured_extension_never_resolves(self, tmp_path):
        d = self._dir(tmp_path, ["ZZ.exe", "OTHER.cpy.orig", "NOTES.txt"])
        config = CopybookSearchPath(directories=[str(d)], case_sensitive=True)
        resolver = PathResolver(config)
        for member in ("ZZ", "OTHER.cpy", "NOTES"):
            try:
                got = resolver.resolve(member)
            except Exception as exc:  # noqa: BLE001
                assert type(exc).__name__ == "CopybookNotFoundError"
            else:
                raise AssertionError(f"{member} resolved to {got}")

    def test_configured_extension_beats_stray_backup(self, tmp_path):
        # A backup file sitting beside the member must never shadow it,
        # whatever order the directory lists them in.
        d = self._dir(tmp_path, ["MEM.bak", "MEM.cpy", "MEM.old"])
        for case_sensitive in (True, False):
            config = CopybookSearchPath(
                directories=[str(d)], case_sensitive=case_sensitive
            )
            got = PathResolver(config).resolve("MEM")
            assert got == str(d / "MEM.cpy")
            assert got == find_copybook_file("MEM", config)

    def test_extension_order_matches_tier_3(self, tmp_path):
        # .cpy is probed before .cbl: the program source must not win.
        d = self._dir(tmp_path, ["SUB.cbl", "SUB.cpy"])
        config = CopybookSearchPath(directories=[str(d)], case_sensitive=True)
        assert PathResolver(config).resolve("SUB") == str(d / "SUB.cpy")
        assert find_copybook_file("SUB", config) == str(d / "SUB.cpy")

    def test_first_directory_still_wins_across_extensions(self, tmp_path):
        first = tmp_path / "first"
        second = tmp_path / "second"
        first.mkdir()
        second.mkdir()
        (first / "SHARED.cbl").write_text("       01  A PIC X.\n")
        (second / "SHARED.cpy").write_text("       01  B PIC X.\n")
        config = CopybookSearchPath(
            directories=[str(first), str(second)], case_sensitive=True
        )
        # SYSLIB concatenation order: the first directory holding the
        # member wins, as in Tier 3.
        assert PathResolver(config).resolve("SHARED") == str(first / "SHARED.cbl")
        assert find_copybook_file("SHARED", config) == str(first / "SHARED.cbl")

    def test_expansion_uses_the_real_member(self, tmp_path):
        d = tmp_path / "copy"
        d.mkdir()
        (d / "MEM.bak").write_text("       01  STALE-REC PIC X.\n")
        (d / "MEM.cpy").write_text("       01  LIVE-REC PIC X.\n")
        out = expand_copybooks("       COPY MEM.\n", copybook_paths=[str(d)])
        assert "LIVE-REC" in out.expanded_source
        assert "STALE-REC" not in out.expanded_source
