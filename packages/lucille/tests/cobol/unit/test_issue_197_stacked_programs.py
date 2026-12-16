"""#197: ``lu scan`` on templated JCL hung in the analysis commands while
their memory grew. Programs stacked in one file with no END PROGRAM are separate
programs, not a chain each nested in the one before (time and memory grew
as their number squared)."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.recursion_risk import RecursionRiskAnalyzer
from lucille.cobol.parser import ErrorRecoveryMode
from lucille.cobol.preprocess.path_resolver import sniff_member

OO_SAMPLE = (
    Path(__file__).resolve().parents[1] / "samples" / "enterprise" / "OOCOBOL.cbl"
)


def _stacked(count: int, end_program: bool = False) -> str:
    lines: list[str] = []
    for k in range(count):
        lines += [
            "       IDENTIFICATION DIVISION.",
            f"       PROGRAM-ID. P{k}.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            f"       01 F{k} PIC X(4).",
            "       PROCEDURE DIVISION.",
            f"           CALL 'P0' USING F{k}" if k else "           DISPLAY F0",
            "           GOBACK.",
        ]
        if end_program:
            lines.append(f"       END PROGRAM P{k}.")
    return "\n".join(lines) + "\n"


def test_stacked_programs_without_end_program_are_not_nested() -> None:
    ast = parse_cobol(_stacked(4)).ast
    units = ast.program_units()
    assert [u.program_name for u in units] == ["P0", "P1", "P2", "P3"]
    assert all(u.enclosing_program is None for u in units)


def test_a_closed_nested_program_keeps_its_container() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OUTER.\n"
        "       PROCEDURE DIVISION.\n"
        "           CALL 'INNER'.\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. INNER.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
        "       END PROGRAM INNER.\n"
        "       END PROGRAM OUTER.\n"
    )
    outer, inner = parse_cobol(source).ast.program_units()
    assert inner.enclosing_program is outer


def test_a_stacked_program_calling_the_first_is_no_container_call() -> None:
    ast = parse_cobol(_stacked(3)).ast
    for unit in ast.program_units()[1:]:
        risks = RecursionRiskAnalyzer().analyze(unit).risks
        assert not [r for r in risks if r.mechanism == "CALL"]


COMPILE_JOB = (
    "//@jobname@ JOB (@acct@),'COMPILE',CLASS=@class@\n"
    "//ST1 EXEC IGYWCL,PARM.COBOL='@opts@'\n"
    "//COBOL.SYSIN DD *\n"
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. INLINE1.\n"
    "       PROCEDURE DIVISION.\n"
    "           STOP RUN.\n"
    "/*\n"
    "//LKED.SYSLMOD DD DSN=@hlq@.LOAD(INLINE1),DISP=SHR\n"
)


def test_a_templated_job_member_is_jcl_not_a_program(tmp_path: Path) -> None:
    job = tmp_path / "COMPJOB"
    job.write_text(COMPILE_JOB)
    assert sniff_member(str(job)) == "jcl"
    proc = tmp_path / "PRC"
    proc.write_text("//@procname@ PROC ENV=@env@\n//S1 EXEC PGM=X\n")
    assert sniff_member(str(proc)) == "proc"


def test_a_fail_fast_stop_returns_the_units_unnested() -> None:
    # an error in a later unit ends the parse early: the units before it
    # are still separate programs, not a chain
    source = _stacked(3) + "       IDENTIFICATION DIVISION.\n       PROGRAM-ID.\n"
    result = parse_cobol(source, error_recovery=ErrorRecoveryMode.FAIL_FAST)
    assert result.errors
    units = result.ast.program_units()
    assert [u.program_name for u in units][:3] == ["P0", "P1", "P2"]
    assert all(u.enclosing_program is None for u in units)


def test_object_oriented_units_keep_their_owners() -> None:
    # END METHOD / END OBJECT close no PROGRAM-ID: a method still belongs
    # to its object (whose data it reads), the object to its class
    ast = parse_cobol(OO_SAMPLE.read_text()).ast
    owner = {
        u.program_name: getattr(u.enclosing_program, "program_name", None)
        for u in ast.program_units()
    }
    assert owner["deposit"] == "OBJECT"
    assert owner["create-account"] == "FACTORY"
    assert owner["OBJECT"] == "ACCOUNT"


def test_a_sequence_area_before_a_comment_is_no_jcl(tmp_path: Path) -> None:
    # ``//0001`` in columns 1-6, ``*`` in column 7: a COBOL comment line
    member = tmp_path / "PGMX"
    member.write_text(
        "//0001* JOB DESCRIPTION: NIGHTLY UPDATE\n"
        "//0002* PROC NOTES\n"
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PGMX.\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )
    assert sniff_member(str(member)) == "program"


def test_a_file_stamp_follows_its_preprocessors(tmp_path: Path) -> None:
    # the nearest config's hooks are part of what a parse of the file read:
    # editing them makes every cached result that read it stale, a nested
    # config's and a copybook's included
    from lucille.cobol._facts_cache import stamp
    from lucille.core import preprocessors

    preprocessors.clear_caches()
    try:
        (tmp_path / "sub").mkdir()
        book = tmp_path / "sub" / "BOOK.cpy"
        book.write_text("       01 X PIC X.\n")
        plain = stamp(str(book))
        (tmp_path / "sub" / "pp.py").write_text(
            "def preprocess(text, path):\n    return text\n"
        )
        (tmp_path / "sub" / "lucille.toml").write_text(
            '[preprocess]\nmodules = ["pp.py"]\n'
        )
        preprocessors.clear_caches()
        hooked = stamp(str(book))
        assert hooked is not None and hooked != plain
        (tmp_path / "sub" / "pp.py").write_text(
            "def preprocess(text, path):\n    return text + ''\n"
        )
        assert stamp(str(book)) not in (plain, hooked)
    finally:
        preprocessors.clear_caches()


def test_a_paragraph_after_a_sequence_area_is_no_jcl(tmp_path: Path) -> None:
    # ``//0001`` in columns 1-6, then the paragraph name ``PROC.``
    member = tmp_path / "PGMY"
    member.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PGMY.\n"
        "       PROCEDURE DIVISION.\n"
        "//0001 PROC.\n"
        "           GOBACK.\n"
    )
    assert sniff_member(str(member)) == "program"


def test_explicit_encoding_copybooks_are_preprocessed(tmp_path: Path) -> None:
    from lucille.cobol.preprocess.copybook_expander import read_file_with_encoding
    from lucille.core import preprocessors

    preprocessors.clear_caches()
    try:
        (tmp_path / "pp.py").write_text(
            "def preprocess(text, path):\n    return text.replace('@n@', '9')\n"
        )
        (tmp_path / "lucille.toml").write_text('[preprocess]\nmodules = ["pp.py"]\n')
        book = tmp_path / "BOOK.cpy"
        book.write_text("       01 X PIC X(@n@).\n")
        assert "X(9)" in read_file_with_encoding(str(book), "utf-8")
        assert "X(9)" in read_file_with_encoding(str(book))
    finally:
        preprocessors.clear_caches()


def test_cached_copybook_text_follows_a_hook_edit(tmp_path: Path) -> None:
    from lucille.cobol.preprocess.copybook_expander import _cached_read_file
    from lucille.core import preprocessors

    preprocessors.clear_caches()
    try:
        hook = tmp_path / "pp.py"
        hook.write_text("def preprocess(text, path):\n    return text + '*A'\n")
        (tmp_path / "lucille.toml").write_text('[preprocess]\nmodules = ["pp.py"]\n')
        book = tmp_path / "BOOK.cpy"
        book.write_text("       01 X PIC X.\n")
        assert _cached_read_file(str(book)).endswith("*A")
        hook.write_text("def preprocess(text, path):\n    return text + '*BB'\n")
        assert _cached_read_file(str(book)).endswith("*BB")
    finally:
        preprocessors.clear_caches()
