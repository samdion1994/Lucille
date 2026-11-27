"""PROC and INCLUDE libraries stored as one folder per qualifier (#474).

A JCLLIB library ``MY.PROCLIB`` may be kept as ``<base>/MY.PROCLIB/`` or as
``<base>/MY/PROCLIB/``; the PROC loader and the INCLUDE loader accept both,
the same way.
"""

from __future__ import annotations

import os
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pytest

from lucille.jcl import api
from lucille.jcl.include_loader import JCLLIBMemberLoader
from lucille.jcl.proc_loader import JCLLIBProcedureLoader

_JOB = (
    "//J        JOB (A),'J'\n"
    "//         JCLLIB ORDER=(MY.PROCLIB)\n"
    "//S0       INCLUDE MEMBER=MEM1\n"
    "//S1       EXEC MYPROC\n"
)


def _nested_library(tmp_path: Path) -> tuple[Path, Path]:
    """The issue's repro: ``procs/MY/PROCLIB`` holding a PROC and an INCLUDE
    member, and the job calling both. Returns (job file, base)."""
    procs = tmp_path / "procs"
    lib = procs / "MY" / "PROCLIB"
    lib.mkdir(parents=True)
    (lib / "MYPROC.jcl").write_text(
        "//MYPROC   PROC\n//PS1      EXEC PGM=INPROC\n", encoding="utf-8"
    )
    (lib / "MEM1.jcl").write_text("//MEM1     EXEC PGM=FROMINC\n", encoding="utf-8")
    job = tmp_path / "j.jcl"
    job.write_text(_JOB, encoding="utf-8")
    return job, procs


@pytest.mark.unit
class TestNestedLibraryFolders:
    def test_deps_resolves_proc_and_include(self, tmp_path: Path) -> None:
        job, procs = _nested_library(tmp_path)
        (entry,) = api.deps([job], proc_base_path=procs)
        assert entry["programs"] == ["FROMINC", "INPROC"]
        assert entry["unresolved_procedures"] == []

    def test_proc_loader_finds_nested_library(self, tmp_path: Path) -> None:
        _, procs = _nested_library(tmp_path)
        proc = JCLLIBProcedureLoader(procs).load_procedure("MYPROC", ["MY.PROCLIB"])
        assert proc is not None
        assert [s.program for s in proc.steps] == ["INPROC"]

    def test_include_loader_finds_nested_library(self, tmp_path: Path) -> None:
        _, procs = _nested_library(tmp_path)
        member = JCLLIBMemberLoader(procs).load_member("MEM1", ["MY.PROCLIB"])
        assert member is not None
        assert "PGM=FROMINC" in member

    def test_parse_and_explode(self, tmp_path: Path) -> None:
        job, procs = _nested_library(tmp_path)
        parsed = api.parse_jcl(job.read_text(), proc_base_path=procs, strict_mode=True)
        assert [p.name for p in parsed.procedures] == ["MYPROC"]
        exploded = api.explode_job(parsed)
        assert [s.program for s in exploded.steps] == ["FROMINC", "INPROC"]

    def test_list_all_procedures_names_nested_library(self, tmp_path: Path) -> None:
        _, procs = _nested_library(tmp_path)
        assert JCLLIBProcedureLoader(procs).list_all_procedures() == {
            "MY.PROCLIB": ["MEM1", "MYPROC"]
        }

    def test_list_all_procedures_merges_both_layouts(self, tmp_path: Path) -> None:
        _, procs = _nested_library(tmp_path)
        dotted = procs / "MY.PROCLIB"
        dotted.mkdir()
        (dotted / "OTHER.jcl").write_text("//OTHER PROC\n//S EXEC PGM=X\n")
        deep = procs / "A" / "B" / "C"
        deep.mkdir(parents=True)
        (deep / "DEEP.jcl").write_text("//DEEP PROC\n//S EXEC PGM=X\n")
        # Not a library name either loader would look up: a dotted folder's
        # subfolders are not searched (A.B.C is A.B.C/ or A/B/C/).
        mixed = procs / "X.Y" / "Z"
        mixed.mkdir(parents=True)
        (mixed / "NOPE.jcl").write_text("//NOPE PROC\n//S EXEC PGM=X\n")
        assert JCLLIBProcedureLoader(procs).list_all_procedures() == {
            "A.B.C": ["DEEP"],
            "MY.PROCLIB": ["MEM1", "MYPROC", "OTHER"],
        }

    def test_list_all_procedures_walks_only_qualifier_names(
        self, tmp_path: Path
    ) -> None:
        def proc(folder: Path, name: str) -> None:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{name}.jcl").write_text(f"//{name} PROC\n//S EXEC PGM=X\n")

        proc(tmp_path / "my" / "proclib", "LOWER")
        proc(tmp_path / "A#1" / "B-2" / "@C", "NATNL")
        # Not qualifiers: too long, underscore, leading digit, leading hyphen.
        proc(tmp_path / "MY" / "TOOLONGNAME", "NOPE1")
        proc(tmp_path / "MY" / "__pycache__", "NOPE2")
        proc(tmp_path / "MY" / "9LIB", "NOPE3")
        proc(tmp_path / "MY" / "-LIB", "NOPE4")
        # Nothing below a folder that is no qualifier is walked.
        proc(tmp_path / "my_lib" / "PROCLIB", "NOPE5")
        proc(tmp_path / "NOTAQUALIFIER" / "PROCLIB", "NOPE6")
        assert JCLLIBProcedureLoader(tmp_path).list_all_procedures() == {
            "A#1.B-2.@C": ["NATNL"],
            "my.proclib": ["LOWER"],
        }

    def test_list_all_procedures_stops_at_44_characters(self, tmp_path: Path) -> None:
        names = ["AAAAAAAA", "BBBBBBBB", "CCCCCCCC", "DDDDDDDD", "EEEEEEEE"]
        deepest = tmp_path.joinpath(*names)
        (deepest / "F").mkdir(parents=True)
        (deepest / "OK.jcl").write_text("//OK PROC\n//S EXEC PGM=X\n")
        (deepest / "F" / "NOPE.jcl").write_text("//NOPE PROC\n//S EXEC PGM=X\n")
        # 5 x 8 characters and 4 dots is 44; one more qualifier is too long.
        assert JCLLIBProcedureLoader(tmp_path).list_all_procedures() == {
            ".".join(names): ["OK"]
        }

    def test_dotted_folder_wins_for_proc_and_include(self, tmp_path: Path) -> None:
        _, procs = _nested_library(tmp_path)
        dotted = procs / "MY.PROCLIB"
        dotted.mkdir()
        (dotted / "MYPROC.jcl").write_text("//MYPROC PROC\n//PS1 EXEC PGM=DOTTED\n")
        (dotted / "MEM1.jcl").write_text("//MEM1 EXEC PGM=DOTINC\n")
        proc = JCLLIBProcedureLoader(procs).load_procedure("MYPROC", ["MY.PROCLIB"])
        assert proc is not None
        assert [s.program for s in proc.steps] == ["DOTTED"]
        member = JCLLIBMemberLoader(procs).load_member("MEM1", ["MY.PROCLIB"])
        assert member is not None
        assert "PGM=DOTINC" in member

    def test_single_qualifier_library_unchanged(self, tmp_path: Path) -> None:
        lib = tmp_path / "PROCLIB"
        lib.mkdir()
        (lib / "P.jcl").write_text("//P PROC\n//S EXEC PGM=SINGLE\n")
        proc = JCLLIBProcedureLoader(tmp_path).load_procedure("P", ["PROCLIB"])
        assert proc is not None
        assert [s.program for s in proc.steps] == ["SINGLE"]


@pytest.mark.unit
class TestLibraryDirs:
    def test_dotted_then_nested(self, tmp_path: Path) -> None:
        from lucille.jcl.utils import library_dirs

        assert library_dirs(tmp_path, "MY.PROCLIB") == [
            tmp_path / "MY.PROCLIB",
            tmp_path / "MY" / "PROCLIB",
        ]

    def test_single_qualifier_once(self, tmp_path: Path) -> None:
        from lucille.jcl.utils import library_dirs

        assert library_dirs(tmp_path, "PROCLIB") == [tmp_path / "PROCLIB"]

    @pytest.mark.parametrize(
        "library", ["..OUT", "...OUT", "A/../../OUT", "../OUT", "MY..", ".."]
    )
    def test_never_leaves_base(self, tmp_path: Path, library: str) -> None:
        from lucille.jcl.utils import library_dir_within, library_dirs

        base = tmp_path / "base"
        base.mkdir()
        for directory in library_dirs(base, library):
            assert library_dir_within(directory, base)

    def test_escaping_library_reads_nothing(self, tmp_path: Path) -> None:
        base = tmp_path / "base"
        base.mkdir()
        outside = tmp_path / "OUT"
        outside.mkdir()
        (outside / "P.jcl").write_text("//P PROC\n//S EXEC PGM=SECRET\n")
        (outside / "M.jcl").write_text("//M EXEC PGM=SECRET\n")
        for library in ("..OUT", "../OUT", "A/../../OUT"):
            assert JCLLIBProcedureLoader(base).load_procedure("P", [library]) is None
            assert JCLLIBMemberLoader(base).load_member("M", [library]) is None


# -- #530: library folders in lower or mixed case ------------------------------


def _write(folder: Path, member: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{member}.jcl").write_text(text, encoding="utf-8")


def _case_sensitive(tmp_path: Path) -> bool:
    probe = tmp_path / "CaseProbe"
    probe.mkdir()
    return not (tmp_path / "caseprobe").exists()


_LOWER_JOB = (
    "//J        JOB (A),'J'\n"
    "//LIBS     JCLLIB ORDER=MY.PROCLIB\n"
    "//S0       INCLUDE MEMBER=INC1\n"
    "//A        EXEC MYPROC\n"
    "//B        EXEC OTHER\n"
)


def _lower_tree(tmp_path: Path, layout: str = "my/proclib") -> tuple[Path, Path]:
    """The issue's repro: ``MY.PROCLIB`` kept as *layout* (a PROC and an
    INCLUDE member), the default ``SYS1.PROCLIB`` as ``sys1.proclib/``.
    Returns (job file, base)."""
    base = tmp_path / "base"
    lib = base.joinpath(*layout.split("/"))
    _write(lib, "MYPROC", "//MYPROC   PROC\n//S1       EXEC PGM=MYPGM\n")
    _write(lib, "INC1", "//INC1     EXEC PGM=INCPGM\n")
    _write(base / "sys1.proclib", "OTHER", "//OTHER    PROC\n//S1 EXEC PGM=OTHERPGM\n")
    job = tmp_path / "job.jcl"
    job.write_text(_LOWER_JOB, encoding="utf-8")
    return job, base


_LAYOUTS = ["my.proclib", "my/proclib", "My.Proclib", "My/PROCLIB", "mY/pRoClIb"]


@pytest.mark.unit
class TestLowerCaseLibraryFolders:
    def test_deps_resolves_the_issue_repro(self, tmp_path: Path) -> None:
        job, base = _lower_tree(tmp_path)
        (entry,) = api.deps([job], proc_base_path=base)
        assert entry["programs"] == ["INCPGM", "MYPGM", "OTHERPGM"]
        assert entry["unresolved_procedures"] == []

    @pytest.mark.parametrize("layout", _LAYOUTS)
    def test_proc_loader_finds_the_library(self, tmp_path: Path, layout: str) -> None:
        _, base = _lower_tree(tmp_path, layout)
        proc = JCLLIBProcedureLoader(base).load_procedure("MYPROC", ["MY.PROCLIB"])
        assert proc is not None
        assert [s.program for s in proc.steps] == ["MYPGM"]

    @pytest.mark.parametrize("layout", _LAYOUTS)
    def test_include_loader_finds_the_library(
        self, tmp_path: Path, layout: str
    ) -> None:
        _, base = _lower_tree(tmp_path, layout)
        member = JCLLIBMemberLoader(base).load_member("INC1", ["MY.PROCLIB"])
        assert member is not None
        assert "PGM=INCPGM" in member

    @pytest.mark.parametrize("layout", ["sys1.proclib", "sys1/proclib", "Sys1/Proclib"])
    def test_default_system_proclib_in_any_case(
        self, tmp_path: Path, layout: str
    ) -> None:
        _write(
            tmp_path.joinpath(*layout.split("/")),
            "OTHER",
            "//OTHER PROC\n//S1 EXEC PGM=SYS\n",
        )
        proc = JCLLIBProcedureLoader(tmp_path).load_procedure("OTHER")
        assert proc is not None
        assert [s.program for s in proc.steps] == ["SYS"]

    def test_parse_and_explode_without_include_warning(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        job, base = _lower_tree(tmp_path)
        parsed = api.parse_jcl(job.read_text(), proc_base_path=base, strict_mode=True)
        exploded = api.explode_job(parsed)
        assert [s.program for s in exploded.steps] == ["INCPGM", "MYPGM", "OTHERPGM"]
        assert "not found" not in caplog.text

    def test_every_listed_library_loads(self, tmp_path: Path) -> None:
        # list_all_procedures walks folders in any case; whatever it lists, a
        # lookup by the upper-case name JCL would code must find.
        _write(tmp_path / "my.proclib", "DOTLOW", "//DOTLOW PROC\n//S EXEC PGM=A\n")
        _write(tmp_path / "Ab" / "Cd", "MIXED", "//MIXED PROC\n//S EXEC PGM=B\n")
        _write(tmp_path / "x" / "y" / "z", "DEEP", "//DEEP PROC\n//S EXEC PGM=C\n")
        _write(tmp_path / "sys1.proclib", "DFLT", "//DFLT PROC\n//S EXEC PGM=D\n")
        procs = JCLLIBProcedureLoader(tmp_path)
        members = JCLLIBMemberLoader(tmp_path)
        listed = procs.list_all_procedures()
        assert sorted(n for names in listed.values() for n in names) == [
            "DEEP",
            "DFLT",
            "DOTLOW",
            "MIXED",
        ]
        for library, names in listed.items():
            for name in names:
                assert procs.load_procedure(name, [library.upper()]) is not None
                assert members.load_member(name, [library.upper()]) is not None

    @pytest.mark.parametrize("layout", ["my.proclib", "my/proclib", "My/PROCLIB"])
    def test_library_dirs_names_the_folder(self, tmp_path: Path, layout: str) -> None:
        from lucille.jcl.utils import library_dirs

        _write(tmp_path.joinpath(*layout.split("/")), "P", "//P PROC\n")
        found = [
            d for d in library_dirs(tmp_path, "MY.PROCLIB") if (d / "P.jcl").is_file()
        ]
        assert len(found) == 1

    def test_upper_then_lower_then_nested_when_coded_name_missing(
        self, tmp_path: Path
    ) -> None:
        from lucille.jcl.utils import library_dirs

        if not _case_sensitive(tmp_path):
            pytest.skip("needs a case-sensitive file system")
        for name in ("my.proclib", "MY.PROCLIB", "My.ProcLib"):
            (tmp_path / name).mkdir()
        (tmp_path / "my" / "proclib").mkdir(parents=True)
        assert library_dirs(tmp_path, "my.PROCLIB") == [
            tmp_path / "MY.PROCLIB",
            tmp_path / "my.proclib",
            tmp_path / "My.ProcLib",
            tmp_path / "my" / "proclib",  # "my" as coded, "PROCLIB" any case
        ]

    def test_folder_named_as_coded_hides_other_spellings(self, tmp_path: Path) -> None:
        from lucille.jcl.utils import library_dirs

        if not _case_sensitive(tmp_path):
            pytest.skip("needs a case-sensitive file system")
        _write(tmp_path / "my.proclib", "P", "//P PROC\n//S EXEC PGM=LOWER\n")
        _write(tmp_path / "MY.PROCLIB", "P", "//P PROC\n//S EXEC PGM=UPPER\n")
        _write(tmp_path / "my.proclib", "Q", "//Q PROC\n//S EXEC PGM=ONLYLOW\n")
        assert library_dirs(tmp_path, "MY.PROCLIB") == [
            tmp_path / "MY.PROCLIB",
            tmp_path / "MY" / "PROCLIB",
        ]
        loader = JCLLIBProcedureLoader(tmp_path)
        p = loader.load_procedure("P", ["MY.PROCLIB"])
        assert p is not None and [s.program for s in p.steps] == ["UPPER"]
        assert loader.load_procedure("Q", ["MY.PROCLIB"]) is None

    def test_lower_case_lookup_never_leaves_base(self, tmp_path: Path) -> None:
        base = tmp_path / "base"
        base.mkdir()
        _write(tmp_path / "out", "P", "//P PROC\n//S EXEC PGM=SECRET\n")
        for library in ("..OUT", "../out", "A/../../OUT", "..", "MY.."):
            assert JCLLIBProcedureLoader(base).load_procedure("P", [library]) is None
            assert JCLLIBMemberLoader(base).load_member("P", [library]) is None


# -- #530 review: folder listings are read rarely and once ---------------------


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every folder ``lucille.jcl.utils`` lists, with names matched by case as
    on Linux (so the counts hold on Windows too), an empty listing cache, and
    every listing kept however recently its folder changed."""
    from lucille.jcl import utils

    listed: list[Path] = []
    real = os.scandir

    def counting(path: Any) -> Any:
        listed.append(Path(path))
        return real(path)

    monkeypatch.setattr(utils, "_CASE_SENSITIVE_NAMES", True)
    monkeypatch.setattr(utils, "_LISTINGS", OrderedDict())
    monkeypatch.setattr(utils, "_RACY_SECONDS", float("-inf"))
    monkeypatch.setattr(utils.os, "scandir", counting)
    return listed


def _lookups(base: Path, names: list[str], library: str = "MY.PROCLIB") -> None:
    procs, members = JCLLIBProcedureLoader(base), JCLLIBMemberLoader(base)
    for _ in range(3):
        for name in names:
            procs.load_procedure(name, [library])
            members.load_member(name, [library])


def _age(folder: Path, seconds: float) -> None:
    """Set *folder*'s mtime to *seconds* ago."""
    stamp = time.time_ns() - int(seconds * 1e9)
    os.utime(folder, ns=(stamp, stamp))


@pytest.mark.unit
class TestLibraryFolderListings:
    @pytest.mark.parametrize("layout", ["MY.PROCLIB", "MY/PROCLIB"])
    def test_no_listing_when_the_coded_folder_exists(
        self, tmp_path: Path, scans: list[Path], layout: str
    ) -> None:
        for name in ("P1", "P2", "P3"):
            _write(tmp_path.joinpath(*layout.split("/")), name, f"//{name} PROC\n")
        (tmp_path / "noise").mkdir()
        _lookups(tmp_path, ["P1", "P2", "P3"])
        assert scans == []

    def test_missing_library_lists_the_base_once_for_every_loader(
        self, tmp_path: Path, scans: list[Path]
    ) -> None:
        for i in range(20):
            (tmp_path / f"OTHER{i}").mkdir()
        # The dotted and nested lookups, the default SYS1.PROCLIB, and both
        # loaders (twice over) share the one listing.
        _lookups(tmp_path, ["A", "B", "C", "D"], library="NOPE.LIB")
        _lookups(tmp_path, ["A", "E"], library="NOPE.LIB")
        assert scans == [tmp_path]

    def test_lower_case_library_lists_each_folder_once(
        self, tmp_path: Path, scans: list[Path]
    ) -> None:
        _, base = _lower_tree(tmp_path)
        for _ in range(2):
            procs = JCLLIBProcedureLoader(base)
            assert procs.load_procedure("MYPROC", ["MY.PROCLIB"]) is not None
            assert procs.load_procedure("OTHER", ["MY.PROCLIB"]) is not None
            assert procs.load_procedure("NONE", ["MY.PROCLIB", "OTHER.LIB"]) is None
            assert JCLLIBMemberLoader(base).load_member("INC1", ["MY.PROCLIB"])
        assert len(scans) == len(set(scans))

    def test_deps_over_many_jobs_lists_each_folder_once(
        self, tmp_path: Path, scans: list[Path]
    ) -> None:
        # api.deps makes a PROC and an INCLUDE loader per job; a lower-case
        # library, a missing library and the default SYS1.PROCLIB are looked
        # up in every job.
        job, base = _lower_tree(tmp_path, "my.proclib")
        text = job.read_text().replace(
            "ORDER=MY.PROCLIB", "ORDER=(NOPE.LIB,MY.PROCLIB)"
        )
        jobs = []
        for i in range(25):
            path = tmp_path / f"J{i:02d}.jcl"
            path.write_text(text + "//C        EXEC GONE\n", encoding="utf-8")
            jobs.append(path)
        entries = api.deps(jobs, proc_base_path=base)
        assert {tuple(e["programs"]) for e in entries} == {
            ("INCPGM", "MYPGM", "OTHERPGM")
        }
        assert {tuple(e["unresolved_procedures"]) for e in entries} == {("GONE",)}
        assert scans == [base]

    def test_changed_folder_is_listed_again(
        self, tmp_path: Path, scans: list[Path]
    ) -> None:
        from lucille.jcl.utils import _kept_subfolders

        (tmp_path / "Old").mkdir()
        assert _kept_subfolders(tmp_path) == {"old": ["Old"]}
        assert _kept_subfolders(tmp_path) == {"old": ["Old"]}
        (tmp_path / "my.lib").mkdir()
        _age(tmp_path, 60)  # a changed mtime, whatever the clock's granularity
        assert _kept_subfolders(tmp_path) == {"old": ["Old"], "my.lib": ["my.lib"]}
        assert scans == [tmp_path, tmp_path]

    def test_failed_listing_is_not_kept(
        self, tmp_path: Path, scans: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.jcl import utils

        (tmp_path / "Lib").mkdir()
        counting = utils.os.scandir
        failures = [PermissionError(13, "denied")]

        def failing_once(path: Any) -> Any:
            if failures:
                scans.append(Path(path))
                raise failures.pop()
            return counting(path)

        monkeypatch.setattr(utils.os, "scandir", failing_once)
        assert utils._kept_subfolders(tmp_path) == {}
        assert utils._kept_subfolders(tmp_path) == {"lib": ["Lib"]}
        assert utils._kept_subfolders(tmp_path) == {"lib": ["Lib"]}
        assert scans == [tmp_path, tmp_path]

    def test_replaced_folder_with_the_same_mtime_is_listed_again(
        self, tmp_path: Path, scans: list[Path]
    ) -> None:
        from lucille.jcl.utils import _kept_subfolders

        base = tmp_path / "base"
        (base / "Old").mkdir(parents=True)
        _age(base, 60)
        mtime = base.stat().st_mtime_ns
        assert _kept_subfolders(base) == {"old": ["Old"]}
        base.rename(tmp_path / "gone")
        (base / "New").mkdir(parents=True)
        os.utime(base, ns=(mtime, mtime))
        assert base.stat().st_mtime_ns == mtime
        assert _kept_subfolders(base) == {"new": ["New"]}
        assert scans == [base, base]

    def test_recently_changed_folder_is_not_kept(
        self, tmp_path: Path, scans: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.jcl import utils

        monkeypatch.setattr(utils, "_RACY_SECONDS", 2.0)
        _age(tmp_path, 0)
        _lookups(tmp_path, ["A"], library="NOPE.LIB")
        assert len(scans) > 1 and set(scans) == {tmp_path}
        scans.clear()
        _age(tmp_path, 10)
        _lookups(tmp_path, ["A"], library="NOPE.LIB")
        assert scans == [tmp_path]

    def test_listings_kept_are_bounded(
        self, tmp_path: Path, scans: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.jcl import utils

        monkeypatch.setattr(utils, "_LISTINGS_MAX", 2)
        bases = [tmp_path / f"b{i}" for i in range(3)]
        for base in bases:
            base.mkdir()
            JCLLIBProcedureLoader(base).load_procedure("P", ["NOPE"])
        assert list(utils._LISTINGS) == bases[1:]

    def test_case_insensitive_file_system_never_lists(
        self, tmp_path: Path, scans: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.jcl import utils

        monkeypatch.setattr(utils, "_CASE_SENSITIVE_NAMES", False)
        _lookups(tmp_path, ["A", "B"], library="NOPE.LIB")
        assert scans == []
