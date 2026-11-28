"""Procedure loaders: inline, JCLLIB, composite and the default."""

import tempfile
from pathlib import Path

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl.model import Procedure, Step
from lucille.jcl.proc_loader import (
    CompositeProcedureLoader,
    InlineProcedureLoader,
    JCLLIBProcedureLoader,
    ProcedureLoader,
    create_default_loader,
)


class TestInlineProcedureLoader:
    """Test inline procedure loader"""

    def test_load_existing_procedure(self):
        """Test loading an existing inline procedure"""
        proc = Procedure(
            name="TESTPROC",
            parameters={"DSN": "TEST.DATA"},
            steps=[Step(name="STEP1", program="IEFBR14")],
            line_number=1,
        )

        loader = InlineProcedureLoader([proc])
        loaded = loader.load_procedure("TESTPROC")

        assert loaded is not None
        assert loaded.name == "TESTPROC"
        assert len(loaded.steps) == 1

    def test_case_insensitive_lookup(self):
        """Test case-insensitive procedure name lookup"""
        proc = Procedure(name="MyProc", parameters={}, steps=[], line_number=1)
        loader = InlineProcedureLoader([proc])

        assert loader.load_procedure("MYPROC") is not None
        assert loader.load_procedure("myproc") is not None

    def test_load_nonexistent_procedure(self):
        """Test loading a nonexistent procedure"""
        loader = InlineProcedureLoader([])

        assert loader.load_procedure("NOTFOUND") is None

    def test_has_procedure(self):
        """Test has_procedure method"""
        proc = Procedure(name="EXISTS", parameters={}, steps=[], line_number=1)
        loader = InlineProcedureLoader([proc])

        assert loader.has_procedure("EXISTS")
        assert not loader.has_procedure("NOTEXIST")


class TestJCLLIBProcedureLoader:
    """Test JCLLIB procedure loader"""

    def test_load_from_file(self):
        """Test loading procedure from file"""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create procedure library
            lib_dir = Path(tmpdir) / "PROCLIB"
            lib_dir.mkdir()

            # Create procedure file
            proc_file = lib_dir / "TESTPROC.jcl"
            proc_file.write_text("""//TESTPROC PROC DSN=DEFAULT.DATA
//STEP1    EXEC PGM=IEFBR14
//DD1      DD DSN=&DSN,DISP=SHR
//         PEND
//""")

            loader = JCLLIBProcedureLoader(base_path=Path(tmpdir))
            proc = loader.load_procedure("TESTPROC", ["PROCLIB"])

            assert proc is not None
            assert proc.name == "TESTPROC"
            assert len(proc.steps) == 1

    def test_env_variable_base_path(self, monkeypatch):
        """Test using JCL_PROCLIB_PATH environment variable"""
        with tempfile.TemporaryDirectory() as tmpdir:
            monkeypatch.setenv("JCL_PROCLIB_PATH", tmpdir)

            loader = JCLLIBProcedureLoader()
            assert loader.base_path == Path(tmpdir)

    def test_load_nonexistent_library(self):
        """Test loading from nonexistent library"""
        loader = JCLLIBProcedureLoader(base_path=Path("/nonexistent"))

        assert loader.load_procedure("TEST", ["BADLIB"]) is None

    def test_load_nonexistent_procedure(self):
        """Test loading nonexistent procedure"""
        with tempfile.TemporaryDirectory() as tmpdir:
            lib_dir = Path(tmpdir) / "PROCLIB"
            lib_dir.mkdir()

            loader = JCLLIBProcedureLoader(base_path=Path(tmpdir))
            assert loader.load_procedure("NOTFOUND", ["PROCLIB"]) is None

    def test_caching(self):
        """Test that loader caches results"""
        with tempfile.TemporaryDirectory() as tmpdir:
            lib_dir = Path(tmpdir) / "PROCLIB"
            lib_dir.mkdir()

            proc_file = lib_dir / "CACHED.jcl"
            proc_file.write_text("""//CACHED   PROC
//STEP1    EXEC PGM=IEFBR14
//         PEND
//""")

            loader = JCLLIBProcedureLoader(base_path=Path(tmpdir))

            # Load twice - second should be cached
            proc1 = loader.load_procedure("CACHED", ["PROCLIB"])
            proc2 = loader.load_procedure("CACHED", ["PROCLIB"])

            assert proc1 is proc2  # Same object due to caching


class TestCompositeProcedureLoader:
    """Test composite procedure loader"""

    def test_fallback_chain(self):
        """Test loader fallback chain"""
        inline_proc = Procedure(name="INLINE", parameters={}, steps=[], line_number=1)
        inline_loader = InlineProcedureLoader([inline_proc])

        with tempfile.TemporaryDirectory() as tmpdir:
            lib_dir = Path(tmpdir) / "PROCLIB"
            lib_dir.mkdir()

            proc_file = lib_dir / "EXTERNAL.jcl"
            proc_file.write_text("""//EXTERNAL PROC
//STEP1    EXEC PGM=IEFBR14
//         PEND
//""")

            jcllib_loader = JCLLIBProcedureLoader(base_path=Path(tmpdir))

            composite = CompositeProcedureLoader([inline_loader, jcllib_loader])

            # Should find inline first
            assert composite.load_procedure("INLINE") is not None

            # Should fall through to JCLLIB
            assert composite.load_procedure("EXTERNAL", ("PROCLIB",)) is not None

            # Should not find
            assert composite.load_procedure("NOTFOUND") is None

    def test_has_procedure(self):
        """Test has_procedure with composite loader"""
        proc = Procedure(name="TEST", parameters={}, steps=[], line_number=1)
        loader = CompositeProcedureLoader([InlineProcedureLoader([proc])])

        assert loader.has_procedure("TEST")
        assert not loader.has_procedure("NOTFOUND")

    def test_caching(self):
        """Test composite loader caching"""
        proc = Procedure(name="CACHED", parameters={}, steps=[], line_number=1)
        loader = CompositeProcedureLoader([InlineProcedureLoader([proc])])

        # Load twice
        proc1 = loader.load_procedure("CACHED")
        proc2 = loader.load_procedure("CACHED")

        assert proc1 is proc2


class TestCreateDefaultLoader:
    """Test default loader creation"""

    def test_create_with_inline_only(self):
        """Test creating loader with inline procedures only"""
        proc = Procedure(name="TEST", parameters={}, steps=[], line_number=1)
        loader = create_default_loader([proc], include_jcllib=False)

        assert isinstance(loader, CompositeProcedureLoader)
        assert loader.load_procedure("TEST") is not None

    def test_create_with_jcllib(self):
        """Test creating loader with JCLLIB support"""
        loader = create_default_loader([], include_jcllib=True)

        assert isinstance(loader, CompositeProcedureLoader)
        # Inline + JCLLIB + bundled IBM utility procs (default)
        assert len(loader.loaders) == 3

    def test_create_without_builtins(self):
        """Builtins can be excluded from the default chain"""
        loader = create_default_loader([], include_jcllib=True, include_builtins=False)

        assert isinstance(loader, CompositeProcedureLoader)
        assert len(loader.loaders) == 2  # Inline + JCLLIB only

    def test_builtins_included_by_default(self):
        """Bundled IBM utility procs resolve through the default loader"""
        loader = create_default_loader([], include_jcllib=False)

        assert loader.load_procedure("IMSBATCH") is not None


SECRET = "root:x:0:0:SECRET-FIRST-LINE"


INCLUDE_JOB = (
    "//J JOB\n//LIB JCLLIB ORDER=(MY.LIB)\n//S EXEC PGM=X\n//I INCLUDE MEMBER=SECRET\n"
)


@pytest.mark.unit
class TestNoImplicitWorkingDirectory:
    """Library members are named by the JCL, so only a configured base is searched."""

    @pytest.fixture
    def cwd_with_libraries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Path:
        monkeypatch.delenv("JCL_PROCLIB_PATH", raising=False)
        (tmp_path / "MY" / "LIB").mkdir(parents=True)
        (tmp_path / "MY" / "LIB" / "SECRET.jcl").write_text("//LEAKED DD DSN=SECRET\n")
        (tmp_path / "MYLIB").mkdir()
        (tmp_path / "MYLIB" / "MYPROC.jcl").write_text(
            "//MYPROC PROC\n//PS EXEC PGM=FROMCWD\n// PEND\n"
        )
        monkeypatch.chdir(tmp_path)
        return tmp_path

    def test_include_member_not_read_from_cwd(self, cwd_with_libraries: Path) -> None:
        from lucille.jcl.include_loader import JCLLIBMemberLoader

        assert JCLLIBMemberLoader().load_member("SECRET", ["MY.LIB"]) is None
        try:
            job = parse_jcl(INCLUDE_JOB)
        except Exception as exc:  # an unresolved INCLUDE may be reported
            assert "LEAKED" not in str(exc)
        else:
            assert all(dd.name != "LEAKED" for s in job.steps for dd in s.dd_statements)

    def test_proc_not_read_from_cwd(self, cwd_with_libraries: Path) -> None:
        from lucille.jcl.proc_loader import JCLLIBProcedureLoader, create_default_loader

        assert JCLLIBProcedureLoader().load_procedure("MYPROC", ["MYLIB"]) is None
        assert JCLLIBProcedureLoader().list_all_procedures() == {}
        loader = create_default_loader([])
        assert loader.load_procedure("MYPROC", ["MYLIB"]) is None

    def test_explicit_base_and_env_var_still_work(
        self, cwd_with_libraries: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.jcl.include_loader import JCLLIBMemberLoader
        from lucille.jcl.proc_loader import JCLLIBProcedureLoader

        base = cwd_with_libraries
        assert JCLLIBProcedureLoader(base).load_procedure("MYPROC", ["MYLIB"])
        assert JCLLIBMemberLoader(base).load_member("SECRET", ["MY.LIB"])
        monkeypatch.setenv("JCL_PROCLIB_PATH", str(base))
        assert JCLLIBProcedureLoader().load_procedure("MYPROC", ["MYLIB"])
        assert JCLLIBMemberLoader().load_member("SECRET", ["MY.LIB"])


@pytest.mark.unit
class TestLibraryMemberSizeCap:
    def test_oversized_members_are_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from lucille.jcl import include_loader, proc_loader
        from lucille.jcl.include_loader import JCLLIBMemberLoader
        from lucille.jcl.proc_loader import JCLLIBProcedureLoader

        (tmp_path / "LIB").mkdir()
        proc = "//BIG PROC\n//PS EXEC PGM=X\n// PEND\n" + "//* pad\n" * 50
        (tmp_path / "LIB" / "BIG.jcl").write_text(proc)
        monkeypatch.setattr(proc_loader, "MAX_LIBRARY_MEMBER_BYTES", 64)
        monkeypatch.setattr(include_loader, "MAX_LIBRARY_MEMBER_BYTES", 64)
        assert JCLLIBProcedureLoader(tmp_path).load_procedure("BIG", ["LIB"]) is None
        assert JCLLIBMemberLoader(tmp_path).load_member("BIG", ["LIB"]) is None

    def test_read_refuses_before_reading(self, tmp_path: Path) -> None:
        import errno

        from lucille.jcl.utils import _read_file_with_fallback

        path = tmp_path / "f"
        path.write_text("x" * 100)
        with pytest.raises(OSError) as info:
            _read_file_with_fallback(path, max_bytes=10)
        assert info.value.errno == errno.EFBIG
        assert _read_file_with_fallback(path, max_bytes=100) == "x" * 100


@pytest.mark.unit
class TestOkfStalenessHook:
    """The pre-commit hook pointed every path at a docs/OKF.md that never existed."""

    @pytest.fixture
    def hook(self):  # type: ignore[no-untyped-def]
        import importlib.util
        import types

        root = Path(__file__).resolve().parents[4]
        spec = importlib.util.spec_from_file_location(
            "okf_staleness_check", root / "tools" / "okf_staleness_check.py"
        )
        assert spec and spec.loader
        checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checker)
        jcl_map = checker.load_map("jcl")
        module = types.SimpleNamespace(
            OKF_MAP=jcl_map.OKF_MAP,
            OKF_LOG=jcl_map.OKF_LOG,
            _get_okf_files=checker.get_okf_files,
        )
        return module, root

    def test_every_mapped_page_exists(self, hook) -> None:  # type: ignore[no-untyped-def]
        module, root = hook
        pages = {page for _, pages in module.OKF_MAP for page in pages}
        assert all((root / page).is_file() for page in pages), pages

    def test_specific_page_before_directory_fallback(self, hook) -> None:  # type: ignore[no-untyped-def]
        module, _ = hook
        assert module._get_okf_files("src/lucille/jcl/explosion.py")[0].endswith(
            "proc-expansion.md"
        )
        assert module._get_okf_files("tests/jcl/unit/x.py")
        assert module._get_okf_files("README.md") == []

    def test_no_archive_stands_in_for_a_page(self, hook) -> None:  # type: ignore[no-untyped-def]
        # #428: log.md and history/ are closed archives, never a page to touch.
        module, _ = hook
        assert module.OKF_LOG is None
        pages = {page for _, pages in module.OKF_MAP for page in pages}
        pages |= set(module._get_okf_files("tests/jcl/unit/x.py"))
        assert not [p for p in pages if p.endswith("log.md") or "/history/" in p]


# ---------------------------------------------------------------------------
# 5. CompositeProcedureLoader does not cache None
# ---------------------------------------------------------------------------


class _ToggleLoader(ProcedureLoader):
    """A loader that is initially empty, then has a proc added."""

    def __init__(self):
        self._procs = {}

    def add(self, name: str, proc: Procedure):
        self._procs[name.upper()] = proc

    def load_procedure(self, name, libraries=None):
        return self._procs.get(name.upper())


class TestCompositeProcedureLoaderNoCacheNone:
    def test_none_not_cached(self):
        toggle = _ToggleLoader()
        loader = CompositeProcedureLoader([toggle])

        # First call — proc not yet available
        result1 = loader.load_procedure("MYPROC", ())
        assert result1 is None

        # Add the proc
        proc = Procedure(name="MYPROC", parameters={}, steps=[])
        toggle.add("MYPROC", proc)

        # Second call — should now find the proc (not return cached None)
        result2 = loader.load_procedure("MYPROC", ())
        assert result2 is not None
        assert result2.name == "MYPROC"

    def test_found_proc_is_cached(self):
        toggle = _ToggleLoader()
        proc = Procedure(name="CACHED", parameters={}, steps=[])
        toggle.add("CACHED", proc)
        loader = CompositeProcedureLoader([toggle])

        r1 = loader.load_procedure("CACHED", ())
        # Remove from toggle — cached result should still be returned
        toggle._procs.clear()
        r2 = loader.load_procedure("CACHED", ())
        assert r1 is r2


@pytest.mark.unit
class TestDirectBaseFallback:
    """Fallback to base directly when --proc-path already points at the library dir."""

    def test_proc_path_ending_in_jcllib_library_name(self, tmp_path: Path) -> None:
        from lucille.jcl import explode_job

        proclib = tmp_path / "proclib" / "SYS1.PROCLIB"
        proclib.mkdir(parents=True)
        (proclib / "ORDEXT.jcl").write_text(
            "//ORDEXT   PROC\n//STEP1    EXEC PGM=ORDPGM\n//         PEND\n",
            encoding="utf-8",
        )

        # Direct loader lookup
        loader = JCLLIBProcedureLoader(base_path=proclib)
        proc = loader.load_procedure("ORDEXT", ["SYS1.PROCLIB"])
        assert proc is not None
        assert [s.program for s in proc.steps] == ["ORDPGM"]

        # End-to-end parse + explode with JCLLIB ORDER=(SYS1.PROCLIB)
        jcl = (
            "//ORDNITE  JOB (ACCT),'TEST'\n"
            "//         JCLLIB ORDER=(SYS1.PROCLIB)\n"
            "//S1       EXEC ORDEXT\n"
        )
        job = parse_jcl(jcl, proc_base_path=proclib, strict_mode=True)
        exploded = explode_job(job)
        assert [s.program for s in exploded.steps] == ["ORDPGM"]

    def test_flat_base_dir_fallback_when_no_library_subdir_exists(
        self, tmp_path: Path
    ) -> None:
        flat_dir = tmp_path / "flat_procs"
        flat_dir.mkdir()
        (flat_dir / "MYPROC.jcl").write_text(
            "//MYPROC   PROC\n//S1       EXEC PGM=FLATPGM\n//         PEND\n",
            encoding="utf-8",
        )

        loader = JCLLIBProcedureLoader(base_path=flat_dir)
        proc = loader.load_procedure("MYPROC", ["APP.PROCLIB"])
        assert proc is not None
        assert [s.program for s in proc.steps] == ["FLATPGM"]

    def test_no_fallback_when_library_subdir_exists(self, tmp_path: Path) -> None:
        (tmp_path / "APP.PROCLIB").mkdir()
        (tmp_path / "STRAY.jcl").write_text(
            "//STRAY    PROC\n//S1       EXEC PGM=STRAY\n//         PEND\n",
            encoding="utf-8",
        )

        loader = JCLLIBProcedureLoader(base_path=tmp_path)
        assert loader.load_procedure("STRAY", ["APP.PROCLIB"]) is None

    def test_escaping_library_never_falls_back_to_base(self, tmp_path: Path) -> None:
        base = tmp_path / "base"
        base.mkdir()
        (base / "P.jcl").write_text(
            "//P        PROC\n//S1       EXEC PGM=BASE\n//         PEND\n",
            encoding="utf-8",
        )
        loader = JCLLIBProcedureLoader(base_path=base)
        assert loader._load_from_base(base, "P", "../OUT") is None


@pytest.mark.unit
class TestProcedureNotFoundDiagnostics:
    """ProcedureNotFoundError reports searched JCLLIB ORDER libraries and directories."""

    def test_explosion_error_includes_libraries_and_searched_dirs(
        self, tmp_path: Path
    ) -> None:
        from lucille.jcl import ProcedureNotFoundError, explode_job

        proclib = tmp_path / "proclib" / "SYS1.PROCLIB"
        proclib.mkdir(parents=True)
        jcl = (
            "//ORDNITE  JOB (ACCT),'TEST'\n"
            "//         JCLLIB ORDER=(APP.PROCLIB,SYS1.PROCLIB)\n"
            "//S1       EXEC MISSINGP\n"
        )
        job = parse_jcl(
            jcl,
            proc_base_path=proclib,
            strict_mode=False,
            enable_external_procs=True,
        )
        with pytest.raises(ProcedureNotFoundError) as exc_info:
            explode_job(job)

        err = exc_info.value
        msg = str(err)
        assert "MISSINGP" in msg
        assert "APP.PROCLIB" in msg
        assert "SYS1.PROCLIB" in msg
        assert str(proclib) in msg
        assert "APP.PROCLIB" in err.libraries
        assert "SYS1.PROCLIB" in err.libraries
        assert str(proclib) in err.searched_dirs

    def test_error_without_search_context_preserves_compact_message(self) -> None:
        import pickle

        from lucille.jcl import ProcedureNotFoundError

        err = ProcedureNotFoundError("NOPROC", line_number=4)
        assert str(err) == "Line 4: Procedure not found: NOPROC"
        assert err.libraries == ()
        assert err.searched_dirs == ()

        err_with_ctx = ProcedureNotFoundError(
            "NOPROC",
            line_number=4,
            libraries=["APP.PROCLIB"],
            searched_dirs=[Path("/tmp/proclib/APP.PROCLIB")],
        )
        assert "APP.PROCLIB" in str(err_with_ctx)
        assert "proclib" in str(err_with_ctx)
        clone = pickle.loads(pickle.dumps(err_with_ctx))
        assert str(clone) == str(err_with_ctx)
        assert clone.libraries == err_with_ctx.libraries
        assert clone.searched_dirs == err_with_ctx.searched_dirs
