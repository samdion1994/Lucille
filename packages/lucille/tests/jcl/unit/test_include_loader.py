"""INCLUDE members and JCLLIB libraries: loading, resolution and errors."""

import pickle
from pathlib import Path

import pytest

from lucille.jcl import JCLStructureError, explode_job, parse_jcl, validate_jcl
from lucille.jcl._include_origins import IncludeLineMap
from lucille.jcl.errors import JCLSyntaxError, Severity
from lucille.jcl.include_loader import (
    DictMemberLoader,
    JCLLIBMemberLoader,
    LineOrigin,
    resolve_includes,
    resolve_includes_with_origins,
)
from lucille.jcl.model import iter_execution_steps
from lucille.jcl.proc_loader import JCLLIBProcedureLoader
from lucille.jcl.program_profiles import analyze_step
from lucille.jcl.utils import library_dir_within, split_source_lines

PROC = "//EVIL     PROC\n//S1       EXEC PGM=STOLEN\n//         PEND\n"


@pytest.mark.unit
class TestJcllibOrderContainment:
    """C1: a JCLLIB library must stay inside the loader's base path."""

    @pytest.fixture
    def layout(self, tmp_path):
        base = tmp_path / "base"
        (base / "SYS1.PROCLIB").mkdir(parents=True)
        (base / "SYS1.PROCLIB" / "GOOD.jcl").write_text(
            "//GOOD     PROC\n//S1       EXEC PGM=OK\n//         PEND\n"
        )
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "EVIL.jcl").write_text(PROC)
        return base, outside

    def test_library_inside_base_loads(self, layout):
        base, _ = layout
        loader = JCLLIBProcedureLoader(base_path=base)
        assert loader.load_procedure("GOOD", ["SYS1.PROCLIB"]) is not None

    def test_relative_escape_rejected(self, layout):
        base, _ = layout
        loader = JCLLIBProcedureLoader(base_path=base)
        assert loader.load_procedure("EVIL", ["../outside"]) is None

    def test_absolute_library_rejected(self, layout):
        base, outside = layout
        loader = JCLLIBProcedureLoader(base_path=base)
        assert loader.load_procedure("EVIL", [str(outside)]) is None

    def test_symlinked_library_inside_base_still_loads(self, layout):
        base, outside = layout
        link = base / "LINKED.PROCLIB"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable")
        loader = JCLLIBProcedureLoader(base_path=base)
        assert loader.load_procedure("EVIL", ["LINKED.PROCLIB"]) is not None


def _link_directory(link: Path, target: Path) -> None:
    """Symlink *link* to *target*; a directory junction where Windows
    refuses symlinks; skip the test when neither is possible."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError:
        pass
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, OSError):
        pytest.skip("symlinks unavailable")


@pytest.mark.unit
class TestIncludeMemberSymlinkedLibrary:
    """#317: an INCLUDE member in a library symlinked into the base path is
    found, as a PROC in that library is; traversal is still refused."""

    @pytest.fixture
    def base(self, tmp_path: Path) -> Path:
        real = tmp_path / "real" / "MY.LIB"
        real.mkdir(parents=True)
        (real / "MYP.jcl").write_text("//MYP PROC\n//PS EXEC PGM=FROMPROC\n// PEND\n")
        (real / "MEMB.jcl").write_text("//INC1 DD DSN=FROM.INCLUDE,DISP=SHR\n")
        base = tmp_path / "base"
        base.mkdir()
        _link_directory(base / "MY.LIB", real)
        return base

    def test_member_loads_through_symlinked_library(self, base: Path) -> None:
        text = JCLLIBMemberLoader(base).load_member("MEMB", ["MY.LIB"])
        assert text is not None and "FROM.INCLUDE" in text

    def test_job_keeps_include_dd(self, base: Path) -> None:
        source = (
            "//J1 JOB 1\n//LIBS JCLLIB ORDER=MY.LIB\n//S1 EXEC PGM=X\n"
            "// INCLUDE MEMBER=MEMB\n//S2 EXEC MYP\n"
        )
        errors = validate_jcl(source, level="structure", proc_base_path=base)
        assert not [e for e in errors if "INCLUDE member" in e.message]
        job = explode_job(parse_jcl(source, proc_base_path=base))
        steps = {s.name: s for s in iter_execution_steps(job.steps)}
        assert [dd.name for dd in steps["S1"].dd_statements] == ["INC1"]

    def test_library_outside_base_refused(self, base: Path) -> None:
        loader = JCLLIBMemberLoader(base)
        assert loader.load_member("MEMB", ["../real/MY.LIB"]) is None
        outside = str(base.parent / "real" / "MY.LIB")
        assert loader.load_member("MEMB", [outside]) is None

    def test_member_symlink_escaping_library_refused(self, base: Path) -> None:
        (base.parent / "SECRET.jcl").write_text("//X DD DSN=SECRET\n")
        lib = base / "OWN.LIB"
        lib.mkdir()
        loader = JCLLIBMemberLoader(base)
        # OWN.LIB/../../SECRET.jcl is the file written above, outside base.
        assert loader.load_member("../../SECRET", ["OWN.LIB"]) is None
        try:
            (lib / "LEAK.jcl").symlink_to(base.parent / "SECRET.jcl")
        except OSError:
            pytest.skip("file symlinks unavailable")
        assert JCLLIBMemberLoader(base).load_member("LEAK", ["OWN.LIB"]) is None

    @pytest.mark.parametrize("library", ["MY.LIB/..", "MY.LIB/../MY.LIB/.."])
    def test_dotdot_after_a_symlinked_library_refused(
        self, base: Path, library: str
    ) -> None:
        # MY.LIB/.. cleans to base on paper, but the OS resolves it to the
        # parent of the link's target: real/, outside base.
        (base.parent / "real" / "SECRET.jcl").write_text("//X DD DSN=SECRET\n")
        (base.parent / "real" / "SECRETP.jcl").write_text(
            "//SECRETP PROC\n//PS EXEC PGM=SECRET\n// PEND\n"
        )
        assert JCLLIBMemberLoader(base).load_member("SECRET", [library]) is None
        procs = JCLLIBProcedureLoader(base)
        assert procs.load_procedure("SECRETP", [library]) is None


@pytest.mark.unit
class TestLibraryDirWithin:
    def test_plain_and_dotted_libraries_stay_in(self, tmp_path: Path) -> None:
        assert library_dir_within(tmp_path / "SYS1.PROCLIB", tmp_path)
        assert library_dir_within(tmp_path / "A" / "B", tmp_path)

    @pytest.mark.parametrize("library", ["..", "../x", "A/..", "A/../B", "/etc"])
    def test_absolute_or_dotdot_libraries_refused(
        self, tmp_path: Path, library: str
    ) -> None:
        assert not library_dir_within(tmp_path / library, tmp_path)

    def test_a_relative_base_with_dotdot_is_fine(self) -> None:
        base = Path("..") / "procs"
        assert library_dir_within(base / "SYS1.PROCLIB", base)


@pytest.mark.unit
class TestIncludeExpansionBounds:
    """C2: recursive INCLUDEs are not re-expanded; total output is capped."""

    def test_recursive_member_left_intact(self):
        loader = DictMemberLoader(
            {"SELF": "//X EXEC PGM=A\n// INCLUDE MEMBER=SELF\n// INCLUDE MEMBER=SELF\n"}
        )
        result = resolve_includes("// INCLUDE MEMBER=SELF\n", loader)
        assert result.count("//X EXEC PGM=A") == 1
        assert result.count("INCLUDE MEMBER=SELF") == 2

    def test_indirect_recursion_left_intact(self):
        loader = DictMemberLoader(
            {"A": "// INCLUDE MEMBER=B\n", "B": "//Y EXEC PGM=B\n// INCLUDE MEMBER=A\n"}
        )
        result = resolve_includes("// INCLUDE MEMBER=A\n", loader)
        assert result.count("//Y EXEC PGM=B") == 1

    def test_same_member_twice_is_not_recursion(self):
        loader = DictMemberLoader({"M": "//Z EXEC PGM=Z\n"})
        src = "// INCLUDE MEMBER=M\n// INCLUDE MEMBER=M\n"
        assert resolve_includes(src, loader).count("//Z EXEC PGM=Z") == 2

    def test_fan_out_over_distinct_members_is_capped(self):
        # M0 includes M1 four times, M1 includes M2 four times ... (no cycle).
        members = {f"M{i}": f"// INCLUDE MEMBER=M{i + 1}\n" * 4 for i in range(7)}
        members["M7"] = "//S EXEC PGM=X\n"
        loader = DictMemberLoader(members)
        with pytest.raises(JCLStructureError, match="INCLUDE expansion exceeds"):
            resolve_includes("// INCLUDE MEMBER=M0\n", loader, max_lines=10_000)


_JOB = "//J JOB (A),'X'\n"


@pytest.mark.unit
class TestRecursiveInclude:
    def test_self_include_reported_as_recursive(self):
        loader = DictMemberLoader({"A": "// INCLUDE MEMBER=A\n"})
        job = parse_jcl(
            _JOB + "// INCLUDE MEMBER=A\n//S EXEC PGM=X\n", include_loader=loader
        )
        assert len(job.warnings) == 1
        assert "INCLUDE member A includes itself" in job.warnings[0]
        assert "not found" not in job.warnings[0]

    def test_indirect_recursion(self):
        loader = DictMemberLoader(
            {"A": "// INCLUDE MEMBER=B\n", "B": "// INCLUDE MEMBER=A\n"}
        )
        job = parse_jcl(
            _JOB + "// INCLUDE MEMBER=A\n//S EXEC PGM=X\n", include_loader=loader
        )
        assert any("A includes itself" in w for w in job.warnings)

    def test_symbolic_member_name(self):
        loader = DictMemberLoader({"A": "// INCLUDE MEMBER=&M\n"})
        job = parse_jcl(
            _JOB + "// SET M=A\n// INCLUDE MEMBER=&M\n//S EXEC PGM=X\n",
            include_loader=loader,
        )
        assert any("A includes itself" in w for w in job.warnings)


def _messages(jcl: str, level: str = "semantic", **kwargs: object) -> list[str]:
    return [e.message for e in validate_jcl(jcl, level=level, **kwargs)]


def _has(messages: list[str], fragment: str) -> bool:
    return any(fragment in m for m in messages)


# ---------------------------------------------------------------------------
# Pass 9
# ---------------------------------------------------------------------------


def _include_chain(levels: int) -> dict[str, str]:
    members = {f"M{i}": f"// INCLUDE MEMBER=M{i + 1}\n" for i in range(levels - 1)}
    members[f"M{levels - 1}"] = "//S EXEC PGM=Z\n"
    return members


# ---------------------------------------------------------------------------
# Pass 5
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestJcllibPlacement:
    def test_after_exec(self):
        jcl = _JOB + "//R EXEC PGM=X\n//L JCLLIB ORDER=B.LIB\n"
        assert _messages(jcl, "basic") == [
            "JCLLIB statement comes after the first EXEC; it must come before it"
        ]

    def test_second_jcllib(self):
        jcl = _JOB + (
            "//L JCLLIB ORDER=A.LIB\n//L2 JCLLIB ORDER=B.LIB\n//R EXEC PGM=X\n"
        )
        assert _messages(jcl, "basic") == [
            "second JCLLIB statement (the first is on line 2); a job may have only one"
        ]

    def test_one_jcllib_before_exec_accepted(self):
        assert _messages(_JOB + "//L JCLLIB ORDER=A.LIB\n//R EXEC PGM=X\n") == []


@pytest.mark.unit
class TestNestingLimits:
    def test_include_nested_15_levels(self):
        from lucille.jcl.include_loader import DictMemberLoader

        job = parse_jcl(
            _JOB + "// INCLUDE MEMBER=M0\n",
            include_loader=DictMemberLoader(_include_chain(15)),
        )
        assert [s.name for s in job.steps] == ["S"]

    def test_include_nested_16_levels_reported_as_too_deep(self):
        from lucille.jcl.include_loader import DictMemberLoader

        job = parse_jcl(
            _JOB + "// INCLUDE MEMBER=M0\n",
            include_loader=DictMemberLoader(_include_chain(16)),
        )
        assert job.statement_findings == [
            (
                2,
                (
                    "INCLUDE member M15 is nested more than 15 levels deep (the z/OS "
                    "limit); it was not expanded"
                ),
                Severity.ERROR,
            )
        ]
        assert not _has(job.warnings, "not found")

    def test_proc_nested_15_levels_explodes(self):
        procs = "".join(
            f"//P{i} PROC\n//S{i} EXEC P{i + 1}\n// PEND\n" for i in range(14)
        )
        jcl = _JOB + procs + "//P14 PROC\n//SZ EXEC PGM=Z\n// PEND\n//R EXEC P0\n"
        steps = explode_job(parse_jcl(jcl)).steps
        assert [s.program for s in steps] == ["Z"]

    def test_if_nested_16_levels_is_an_error(self):
        jcl = (
            _JOB
            + "//S1 EXEC PGM=A\n"
            + "// IF RC=0 THEN\n" * 16
            + "//S2 EXEC PGM=B\n"
            + "// ENDIF\n" * 16
        )
        assert _messages(jcl, "basic") == [
            "IF statements are nested more than 15 levels deep (the z/OS limit)"
        ]

    def test_runaway_if_nesting_raises_cleanly(self):
        from lucille.jcl.errors import JCLSyntaxError

        jcl = (
            _JOB
            + "//S1 EXEC PGM=A\n"
            + "// IF RC=0 THEN\n" * 500
            + "//S2 EXEC PGM=B\n"
            + "// ENDIF\n" * 500
        )
        with pytest.raises(JCLSyntaxError, match="nested more than 100"):
            parse_jcl(jcl)


@pytest.mark.unit
class TestIncludeSecondLineNumber:
    """#194: the second line number of a warning is translated too."""

    def test_pend_and_null_statement_warnings(self):
        from lucille.jcl.include_loader import DictMemberLoader

        member = (
            "//STEP0   EXEC PGM=IEFBR14\n//DD1      DD DUMMY\n"
            "//DD2      DD DUMMY\n//DD3      DD DUMMY\n//DD4      DD DUMMY\n"
        )
        src = (
            "//MYJOB   JOB (ACCT),'TEST'\n"
            "// INCLUDE MEMBER=COMMON\n"
            "//MYPROC  PROC\n"
            "//S1      EXEC PGM=IEFBR14\n"
            "//        IF (S1.RC = 0) THEN\n"
            "//S2      EXEC PGM=IEFBR14\n"
            "//        PEND\n"
            "//RUN     EXEC MYPROC\n"
            "//\n"
            "//EXTRA   DD DUMMY\n"
        )
        job = parse_jcl(src, include_loader=DictMemberLoader({"COMMON": member}))
        text = "\n".join(job.warnings)
        assert "closed at PEND (line 7)" in text
        assert "(lines 10-10)" in text


@pytest.fixture
def base(tmp_path):
    lib = tmp_path / "SYS1.PROCLIB"
    lib.mkdir()
    (lib / "MYPROC.jcl").write_text("//MYPROC PROC\n//PS1 EXEC PGM=MYPGM\n// PEND\n")
    user = tmp_path / "USER.PROCLIB"
    user.mkdir()
    (user / "MYPROC.jcl").write_text("//MYPROC PROC\n//PS1 EXEC PGM=USERPGM\n")
    return tmp_path


@pytest.mark.unit
def test_builtin_proc_without_jcllib_validates_issue_116():
    jcl = "//J1 JOB (A),'X'\n//S2 EXEC IGYWCL\n"
    assert validate_jcl(jcl) == []
    job = parse_jcl(jcl, strict_mode=True)
    assert job.get_procedure("IGYWCL") is not None
    assert {s.name for s in explode_job(job).steps} >= {"S2.COBOL", "S2.LKED"}


@pytest.mark.unit
def test_system_proclib_searched_without_jcllib_issue_116(base):
    job = parse_jcl("//J JOB\n//R EXEC MYPROC\n", proc_base_path=base)
    (step,) = explode_job(job).steps
    assert step.program == "MYPGM"
    parse_jcl("//J JOB\n//R EXEC MYPROC\n", proc_base_path=base, strict_mode=True)


@pytest.mark.unit
def test_jcllib_searched_before_system_proclib_issue_116(base):
    jcl = "//J JOB\n// JCLLIB ORDER=USER.PROCLIB\n//R EXEC MYPROC\n"
    (step,) = explode_job(parse_jcl(jcl, proc_base_path=base)).steps
    assert step.program == "USERPGM"


@pytest.mark.unit
def test_system_proclib_searched_after_jcllib_issue_116(base):
    jcl = "//J JOB\n// JCLLIB ORDER=OTHER.PROCLIB\n//R EXEC MYPROC\n"
    (step,) = explode_job(parse_jcl(jcl, proc_base_path=base)).steps
    assert step.program == "MYPGM"


@pytest.mark.unit
def test_unknown_proc_without_jcllib_is_a_warning_issue_116():
    jcl = "//J JOB\n//R EXEC NOSUCH\n"
    job = parse_jcl(jcl, strict_mode=True)
    assert job.warnings == []
    assert validate_jcl(jcl) == []
    (finding,) = validate_jcl(jcl, level="structure")
    assert finding.severity == Severity.WARNING


@pytest.mark.unit
def test_unknown_proc_with_jcllib_is_still_an_error_issue_116(base):
    jcl = "//J JOB\n// JCLLIB ORDER=USER.PROCLIB\n//R EXEC NOSUCH\n"
    with pytest.raises(JCLSyntaxError, match="'NOSUCH' not found"):
        parse_jcl(jcl, strict_mode=True, proc_base_path=base)
    assert validate_jcl(jcl)


@pytest.mark.unit
def test_unknown_proc_reported_once_with_or_without_jcllib_issue_116(base):
    # Lenient parse: one WARNING from job.validate(), nothing in
    # job.warnings, whether or not the job names a JCLLIB (review of #137).
    for jcllib in ("", "// JCLLIB ORDER=USER.PROCLIB\n"):
        job = parse_jcl(f"//J JOB\n{jcllib}//R EXEC NOSUCH\n", proc_base_path=base)
        assert job.warnings == []
        (finding,) = job.validate()
        assert finding.severity == Severity.WARNING
        assert finding.message.startswith("Procedure 'NOSUCH' not found")


# --- #112 / #113 ------------------------------------------------------------


def _analyze(program: str, sysin: str):
    job = parse_jcl(f"//J JOB\n//S EXEC PGM={program}\n//SYSIN DD *\n{sysin}/*\n")
    return analyze_step(job.steps[0])


@pytest.mark.unit
def test_include_note_survives_pickle():
    error = JCLSyntaxError("bad", 7)
    error.include_note = "INCLUDE member M, line 2"
    clone = pickle.loads(pickle.dumps(error))
    assert clone.include_note == "INCLUDE member M, line 2"


@pytest.mark.unit
def test_binder_counts_include_members():
    result = _analyze("IEWL", " INCLUDE OBJLIB(PAYROLL,PAYCALC,PAYTAX)\n")
    assert result.summary == "IEWL: link-edits 3 object module(s)"
    assert result.notes == ["INCLUDE OBJLIB(PAYROLL,PAYCALC,PAYTAX)"]


@pytest.mark.unit
def test_binder_counts_mixed_includes():
    result = _analyze("IEWL", " INCLUDE SYSLIB(A),OBJ\n INCLUDE OBJ2\n")
    assert result.summary == "IEWL: link-edits 3 object module(s)"


# ---------------------------------------------------------------------------
# #118 -- INCLUDE expansion no longer shifts later line numbers
# ---------------------------------------------------------------------------

_COMMON = "//C1 EXEC PGM=A\n//C2 EXEC PGM=B\n//C3 EXEC PGM=C\n//C4 EXEC PGM=D\n"

_MEMBERS = {
    "COMMON": _COMMON,
    "BAD": "//B1 EXEC PGM=A\n//B2 EXEC\n",
    "OUTER": "//O1 EXEC PGM=A\n//O2 EXEC PGM=B\n// INCLUDE MEMBER=BAD\n",
    "WARN": "//W1 EXEC PGM=A\n//D1 DD DSN=X.Y,DISP=SHR,DISP=OLD\n",
    "EMPTY": "",
    "NOEOL": "//N1 EXEC PGM=A",
}

_ISSUE_118_JCL = (
    "//J1 JOB (A),'X'\n// INCLUDE MEMBER=COMMON\n//S5 EXEC PGM=MYPGM\n//S6 EXEC\n"
)


def _loader() -> DictMemberLoader:
    return DictMemberLoader(_MEMBERS)


@pytest.mark.unit
class TestIssue118IncludeLineNumbers:
    def test_issue_repro_error_line(self) -> None:
        with pytest.raises(JCLSyntaxError) as info:
            parse_jcl(_ISSUE_118_JCL, include_loader=_loader())
        assert info.value.line_number == 4
        assert str(info.value) == "Line 4: EXEC statement missing program or procedure"

    def test_steps_after_include_keep_their_lines(self) -> None:
        source = _ISSUE_118_JCL.replace("//S6 EXEC\n", "")
        job = parse_jcl(source, include_loader=_loader())
        lines = {s.name: s.line_number for s in iter_execution_steps(job.steps)}
        # Member steps are reported at the INCLUDE statement's line.
        assert lines == {"C1": 2, "C2": 2, "C3": 2, "C4": 2, "S5": 3}

    def test_member_error_names_member_and_member_line(self) -> None:
        source = "//J1 JOB (A)\n//S0 EXEC PGM=X\n// INCLUDE MEMBER=BAD\n"
        with pytest.raises(JCLSyntaxError) as info:
            parse_jcl(source, include_loader=_loader())
        assert info.value.line_number == 3
        assert info.value.include_note == "INCLUDE member BAD, line 2"
        assert str(info.value) == (
            "Line 3 (INCLUDE member BAD, line 2): "
            "EXEC statement missing program or procedure"
        )

    def test_nested_include_uses_outermost_line_and_innermost_member(self) -> None:
        source = (
            "//J1 JOB (A)\n//S0 EXEC PGM=X\n//S1 EXEC PGM=Y\n// INCLUDE MEMBER=OUTER\n"
        )
        with pytest.raises(JCLSyntaxError) as info:
            parse_jcl(source, include_loader=_loader())
        assert str(info.value).startswith("Line 4 (INCLUDE member BAD, line 2): ")

    def test_warnings_are_relabelled(self) -> None:
        source = (
            "//J1 JOB (A)\n"
            "// INCLUDE MEMBER=WARN\n"
            "//S9 EXEC PGM=Y\n"
            "//DD9 DD DSN=A.B,DISP=SHR,DISP=OLD\n"
        )
        job = parse_jcl(source, include_loader=_loader())
        dup = [w for w in job.warnings if "duplicate parameter 'DISP'" in w]
        assert [w.split(":")[0] for w in dup] == [
            "Line 2 (INCLUDE member WARN, line 2)",
            "Line 4",
        ]
        step = job.get_step("S9")
        assert step is not None
        assert step.dd_statements[0].line_number == 4
        member_step = job.get_step("W1")
        assert member_step is not None
        assert member_step.dd_statements[0].line_number == 2

    def test_unresolved_output_refs_are_relabelled(self) -> None:
        loader = DictMemberLoader(
            {"OUT": "//O1 EXEC PGM=A\n//D1 DD SYSOUT=A,OUTPUT=*.NOPE\n"}
        )
        source = "//J1 JOB (A)\n// INCLUDE MEMBER=OUT\n//S2 EXEC PGM=B\n"
        job = parse_jcl(source, include_loader=loader)
        assert [line for _, _, line in job.unresolved_output_refs] == [2]

    def test_validation_findings_use_main_source_lines(self) -> None:
        loader = DictMemberLoader({"DUP": "//S1 EXEC PGM=A\n"})
        source = (
            "//J1 JOB (A)\n//S1 EXEC PGM=X\n// INCLUDE MEMBER=DUP\n//S2 EXEC PGM=Y\n"
        )
        job = parse_jcl(source, include_loader=loader)
        [dup] = [e for e in job.validate() if "Duplicate step" in e.message]
        assert dup.line_number == 3
        step = job.get_step("S2")
        assert step is not None and step.line_number == 4

    def test_validate_jcl_reports_member_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("JCL_PROCLIB_PATH", raising=False)
        (tmp_path / "BAD.jcl").write_text(_MEMBERS["BAD"], encoding="utf-8")
        source = "//J1 JOB (A)\n//S0 EXEC PGM=X\n// INCLUDE MEMBER=BAD\n//S9 EXEC\n"
        findings = validate_jcl(source, proc_base_path=tmp_path)
        assert [(f.line_number, f.message) for f in findings] == [
            (
                3,
                (
                    "EXEC statement missing program or procedure "
                    "(INCLUDE member BAD, line 2)"
                ),
            ),
            (4, "EXEC statement missing program or procedure"),
        ]

    def test_external_proc_lines_are_not_relabelled(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("JCL_PROCLIB_PATH", raising=False)
        (tmp_path / "SYS1.PROCLIB").mkdir()
        (tmp_path / "SYS1.PROCLIB" / "EXTP.jcl").write_text(
            "//EXTP PROC\n//* ONE\n//* TWO\n//PS1 EXEC PGM=A\n//PS2 EXEC PGM=B\n",
            encoding="utf-8",
        )
        (tmp_path / "COMMON.jcl").write_text(_COMMON, encoding="utf-8")
        source = "//J1 JOB (A)\n// INCLUDE MEMBER=COMMON\n//S1 EXEC EXTP\n"
        job = parse_jcl(source, proc_base_path=tmp_path)
        proc = job.get_procedure("EXTP")
        assert proc is not None and proc.is_external
        # The PROC's lines are its own library member's (as without INCLUDE),
        # never translated through this source's INCLUDE map.
        plain = parse_jcl("//J1 JOB (A)\n//S1 EXEC EXTP\n", proc_base_path=tmp_path)
        plain_proc = plain.get_procedure("EXTP")
        assert plain_proc is not None
        expected = [s.line_number for s in iter_execution_steps(plain_proc.steps)]
        assert [s.line_number for s in iter_execution_steps(proc.steps)] == expected
        # The member's own lines (CMD-J3: not one higher for the loader's JOB
        # wrapper); relabelled, they would collapse to the INCLUDE line, 2.
        assert expected == [4, 5]
        step = job.get_step("S1")
        assert step is not None and step.line_number == 3

    def test_instream_proc_from_member_is_relabelled(self) -> None:
        loader = DictMemberLoader({"PROCS": "//P PROC\n//PS1 EXEC PGM=A\n// PEND\n"})
        source = "//J1 JOB (A)\n// INCLUDE MEMBER=PROCS\n//S1 EXEC P\n"
        job = parse_jcl(source, include_loader=loader)
        proc = job.get_procedure("P")
        assert proc is not None and proc.line_number == 2
        assert [s.line_number for s in proc.steps] == [2]
        step = job.get_step("S1")
        assert step is not None and step.line_number == 3

    def test_no_include_keeps_line_numbers(self) -> None:
        job = parse_jcl("//J1 JOB (A)\n//S1 EXEC PGM=A\n//S2 EXEC PGM=B\n")
        assert [s.line_number for s in iter_execution_steps(job.steps)] == [2, 3]


@pytest.mark.unit
class TestResolveIncludesWithOrigins:
    def test_origins_map_every_line(self) -> None:
        source = "//J1 JOB\n// INCLUDE MEMBER=OUTER\n//S9 EXEC PGM=Y\n"
        text, origins = resolve_includes_with_origins(source, _loader())
        assert text == resolve_includes(source, _loader())
        assert len(origins) == len(split_source_lines(text))
        assert origins == [
            LineOrigin(None, 1),
            LineOrigin("OUTER", 2, 1),
            LineOrigin("OUTER", 2, 2),
            LineOrigin("BAD", 2, 1),
            LineOrigin("BAD", 2, 2),
            LineOrigin(None, 3),
        ]

    def test_collected_members(self) -> None:
        collected: list[str] = []
        resolve_includes_with_origins(
            "// INCLUDE MEMBER=OUTER\n", _loader(), collected=collected
        )
        assert collected == ["OUTER", "BAD"]

    def test_empty_member_and_missing_newline(self) -> None:
        source = "// INCLUDE MEMBER=EMPTY\n// INCLUDE MEMBER=NOEOL\n//X EXEC PGM=Z"
        text, origins = resolve_includes_with_origins(source, _loader())
        assert text == "\n//N1 EXEC PGM=A\n//X EXEC PGM=Z"
        assert origins == [
            LineOrigin("EMPTY", 1, 1),
            LineOrigin("NOEOL", 2, 1),
            LineOrigin(None, 3),
        ]

    def test_unresolved_member_left_intact(self) -> None:
        source = "// INCLUDE MEMBER=MISSING\n"
        assert resolve_includes_with_origins(source, _loader()) == (
            source,
            [LineOrigin(None, 1)],
        )

    def test_depth_limit_keeps_include_line(self) -> None:
        text, origins = resolve_includes_with_origins(
            "// INCLUDE MEMBER=OUTER\n", _loader(), max_depth=1
        )
        assert "// INCLUDE MEMBER=BAD" in text
        assert origins[-1] == LineOrigin("OUTER", 1, 3)


@pytest.mark.unit
class TestIncludeLineMap:
    def test_out_of_range_lines_pass_through(self) -> None:
        line_map = IncludeLineMap([LineOrigin(None, 1), LineOrigin("M", 1, 1)])
        assert line_map.translate(0) == 0
        assert line_map.translate(9) == 9
        assert line_map.label(2) == "Line 1 (INCLUDE member M, line 1)"
        assert line_map.label(1) == "Line 1"
        assert line_map.relabel_text("ended on line 2") == "ended on line 1"

    def test_error_without_line_is_untouched(self) -> None:
        exc = JCLSyntaxError("no line")
        IncludeLineMap([LineOrigin("M", 1, 1)]).relabel_error(exc)
        assert str(exc) == "no line"
        assert exc.include_note == ""

    def test_error_with_column(self) -> None:
        exc = JCLSyntaxError("bad", line_number=2, column_number=5)
        IncludeLineMap([LineOrigin(None, 1), LineOrigin("M", 1, 1)]).relabel_error(exc)
        assert str(exc) == "Line 1 (INCLUDE member M, line 1), column 5: bad"
        assert str(JCLSyntaxError("bad", 3, column_number=4)) == (
            "Line 3, column 4: bad"
        )


def _findings(source: str, **kwargs: object) -> list[tuple[str, str]]:
    return [
        (e.severity.value, e.message)
        for e in validate_jcl(source, level="semantic", **kwargs)  # type: ignore[arg-type]
    ]


def _messages_2(source: str, **kwargs: object) -> list[str]:
    return [m for _, m in _findings(source, **kwargs)]


# ---------------------------------------------------------------------------
# Pass 26: missing INCLUDE member
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestMissingInclude:
    SOURCE = "//J  JOB 1\n// INCLUDE MEMBER=NONE\n//S  EXEC PGM=X\n"

    def test_reported_as_warning(self, tmp_path: Path) -> None:
        (tmp_path / "SYS1.PROCLIB").mkdir()
        errors = validate_jcl(self.SOURCE, level="structure", proc_base_path=tmp_path)
        assert [(e.severity, e.line_number) for e in errors] == [(Severity.WARNING, 2)]
        assert "INCLUDE member NONE not found" in errors[0].message

    def test_basic_level_reports_only_errors(self) -> None:
        assert validate_jcl(self.SOURCE, level="basic") == []

    def test_still_on_job_warnings(self) -> None:
        job = parse_jcl(self.SOURCE)
        assert any("INCLUDE member NONE" in w for w in job.warnings)

    def test_unresolved_symbol_member_reported(self) -> None:
        messages = _messages_2("//J  JOB 1\n// INCLUDE MEMBER=&M\n//S  EXEC PGM=X\n")
        assert any("uses a symbol with no SET value" in m for m in messages)


# ---------------------------------------------------------------------------
# #249: INCLUDE member file names follow the PROC loader's lookup
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestIncludeMemberFileNames:
    """#249: a member stored lowercase or as .prc / .proc is found, as a PROC is."""

    @pytest.fixture
    def base(self, tmp_path: Path) -> Path:
        lib = tmp_path / "MY.PROCLIB"
        lib.mkdir()
        (lib / "myproc.prc").write_text(
            "//MYPROC PROC\n//P1 EXEC PGM=FROMPROC\n// PEND\n"
        )
        (lib / "stdsteps.jcl").write_text("//INC1 EXEC PGM=FROMINC1\n")
        (lib / "STDUP.prc").write_text("//INC2 EXEC PGM=FROMINC2\n")
        (lib / "other.proc").write_text("//INC3 EXEC PGM=FROMINC3\n")
        return tmp_path

    @pytest.mark.parametrize(
        ("member", "program"),
        [("STDSTEPS", "FROMINC1"), ("STDUP", "FROMINC2"), ("OTHER", "FROMINC3")],
    )
    def test_loader_finds_member(self, base: Path, member: str, program: str) -> None:
        text = JCLLIBMemberLoader(base).load_member(member, ["MY.PROCLIB"])
        assert text is not None
        assert program in text

    def test_job_keeps_include_steps_next_to_proc(self, base: Path) -> None:
        source = (
            "//J        JOB (ACCT),'A',CLASS=A\n"
            "//LIBS     JCLLIB ORDER=MY.PROCLIB\n"
            "//         INCLUDE MEMBER=STDSTEPS\n"
            "//         INCLUDE MEMBER=STDUP\n"
            "//S2       EXEC MYPROC\n"
        )
        errors = validate_jcl(source, level="structure", proc_base_path=base)
        assert not [e for e in errors if "INCLUDE member" in e.message]
        job = explode_job(parse_jcl(source, proc_base_path=base))
        programs = [s.program for s in iter_execution_steps(job.steps)]
        assert programs == ["FROMINC1", "FROMINC2", "FROMPROC"]

    def test_member_name_cannot_escape_library(self, base: Path) -> None:
        (base / "SECRET.jcl").write_text("//X EXEC PGM=SECRET\n")
        loader = JCLLIBMemberLoader(base / "MY.PROCLIB")
        assert loader.load_member("../SECRET", ["."]) is None
