"""CodeRabbit's review of PR 142 (bug hunt 1209b fixes): the JCL points."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from lucille.cli import main as lu_main
from lucille.jcl.checks import deck_job_texts, validate_file
from lucille.jcl.lineage import load_job_stream
from lucille.jcl.program_profiles.adrdssu import _include_names
from lucille.jcl.program_profiles.ikjeft01 import _delete_operands


def _write(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    return root


_SUBMIT_TWO = """\
//SUBMIT JOB 1
//S2 EXEC PGM=IEBGENER
//SYSUT2 DD SYSOUT=(A,INTRDR)
//SYSUT1 DD DATA,DLM=@@
//C1 JOB 1
//A EXEC PGM=X
//C2 JOB 1
//INCLUDE MEMBER=BODY
@@
"""


def test_a_submitted_deck_gives_each_job_with_its_includes(tmp_path: Path) -> None:
    root = _write(
        tmp_path / "j",
        {
            "SUBMIT.jcl": _SUBMIT_TWO,
            "BODY": "//B EXEC PGM=Y\n//IN DD DSN=P.IN,DISP=SHR\n",
        },
    )
    stream = load_job_stream(root, "*.jcl")
    assert {"SUBMIT.jcl>C1", "SUBMIT.jcl>C2"} <= set(stream.jobs)
    report = stream.lineage()
    assert "P.IN" in report.datasets  # the INCLUDE member was read


def test_a_submission_inside_a_proc_is_found(tmp_path: Path) -> None:
    text = """\
//SUBMIT JOB 1
//SUBP PROC
//S2 EXEC PGM=IEBGENER
//SYSUT2 DD SYSOUT=(A,INTRDR)
//SYSUT1 DD DATA,DLM=@@
//CHILD JOB 1
//A EXEC PGM=X
@@
//  PEND
//RUN EXEC SUBP
"""
    stream = load_job_stream(_write(tmp_path / "j", {"SUBMIT.jcl": text}))
    assert "SUBMIT.jcl>CHILD" in stream.jobs


def test_a_step_that_never_runs_submits_nothing(tmp_path: Path) -> None:
    text = _SUBMIT_TWO.replace(
        "//S2 EXEC PGM=IEBGENER", "//S1 EXEC PGM=X\n//S2 EXEC PGM=IEBGENER,COND=(0,LE)"
    )
    stream = load_job_stream(_write(tmp_path / "j", {"SUBMIT.jcl": text}))
    assert not [j for j in stream.jobs if ">" in j]


def test_a_generic_delete_matches_a_generation_name(tmp_path: Path) -> None:
    root = _write(
        tmp_path / "j",
        {
            "R.jcl": "//R JOB 1\n//S EXEC PGM=R\n//IN DD DSN=PROD.HIST.G0001V00,DISP=SHR\n",
            "D.jcl": (
                "//D JOB 1\n//S EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
                "//SYSIN DD *\n  DELETE PROD.HIST.G000%V00\n/*\n"
            ),
        },
    )
    report = load_job_stream(root).lineage()
    assert "PROD.HIST.G000%V00" not in report.datasets
    uses = report.datasets["PROD.HIST"].readers
    assert any(u.job == "D.jcl" and not u.deletes for u in uses)
    # round 3: the delete names the generation it matched and deletes it,
    # so it is ordered after the generation's reader
    [delete] = [u for u in uses if u.job == "D.jcl"]
    assert (delete.dataset, delete.deletes_generation) == ("PROD.HIST.G0001V00", True)
    assert report.run_order.index("R.jcl") < report.run_order.index("D.jcl")


def test_mod_uncatlg_is_a_deleting_reader_not_a_writer(tmp_path: Path) -> None:
    root = _write(
        tmp_path / "j",
        {
            "C.jcl": (
                "//C JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
                "//SYSIN DD *\n  DELETE X.Y\n/*\n"
                "//S2 EXEC PGM=IEFBR14\n//DD1 DD DSN=X.Y,DISP=(MOD,UNCATLG)\n"
            ),
            "R.jcl": "//R JOB 1\n//S EXEC PGM=R\n//IN DD DSN=X.Y,DISP=SHR\n",
        },
    )
    report = load_job_stream(root).lineage()
    assert not report.cycles
    assert all(u.job != "C.jcl" for u in report.datasets["X.Y"].writers)


def test_dump_delete_keeps_its_exclusions() -> None:
    statement = "DUMP DATASET(INCLUDE(PROD.**, PROD.ONE) EXCLUDE(PROD.KEEP)) DELETE"
    assert _include_names(statement) == ["PROD.ONE"]
    excluded = "DUMP DATASET(INCLUDE(PROD.KEEP) EXCLUDE(PROD.K*)) DELETE"
    assert _include_names(excluded) == []
    assert _include_names("DUMP DATASET(INCLUDE(PROD.**)) DELETE") == ["PROD.**"]


def test_tso_delete_keeps_member_names_whole() -> None:
    assert _delete_operands("('PROD.LIB(M1)' 'PROD.LIB(M2)')") == [
        "PROD.LIB(M1)",
        "PROD.LIB(M2)",
    ]
    assert _delete_operands("PROD.LIB(M1)") == ["PROD.LIB(M1)"]
    assert _delete_operands("'A.B' PURGE") == ["A.B"]


def test_multi_folder_lineage_keeps_submissions_and_the_env_library(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lib = _write(tmp_path / "lib", {"INC": "//IN DD DSN=LIB.DATA,DISP=SHR\n"})
    one = _write(
        tmp_path / "one",
        {
            "SUBMIT.jcl": _SUBMIT_TWO,
            "U.jcl": "//U JOB 1\n//S EXEC PGM=U\n//INCLUDE MEMBER=INC\n",
        },
    )
    two = _write(tmp_path / "two", {"Z.jcl": "//Z JOB 1\n//S EXEC PGM=Z\n"})
    monkeypatch.setenv("JCL_PROCLIB_PATH", str(lib))
    lu_main(["jcl", "analyze", str(one), "lineage", str(two)])
    text = capsys.readouterr().out
    assert "LIB.DATA" in text
    assert "SUBMIT.jcl>C1" in text


_PREAMBLE = """\
//MYP     PROC
//S1      EXEC PGM=IEFBR14
//DD1     DD DSN=A.B,DISP=(BOGUS,KEEP)
//        PEND
//J1      JOB 1
//S       EXEC MYP
//J2      JOB 1
//S       EXEC MYP
"""


def test_a_shared_proc_body_is_validated(tmp_path: Path) -> None:
    deck = tmp_path / "deck.jcl"
    deck.write_text(_PREAMBLE)
    errors = validate_file(deck)
    assert [(e.line_number, "BOGUS" in e.message) for e in errors] == [(3, True)]


def test_a_job_card_in_preamble_data_is_data(tmp_path: Path) -> None:
    text = (
        "//MYP     PROC\n//S1      EXEC PGM=X\n//IN      DD DATA,DLM=@@\n"
        "//FAKE JOB 1\n@@\n//        PEND\n"
        "//J1      JOB 1\n//S       EXEC MYP\n//J2      JOB 1\n//S       EXEC MYP\n"
    )
    jobs = deck_job_texts(tmp_path / "x.jcl", text)
    assert jobs is not None
    _offset, _name, second, preamble = jobs[1]
    assert preamble == 6 and "PEND" in second


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_piped_job_is_read_once(tmp_path: Path) -> None:
    pipe = tmp_path / "in"
    os.mkfifo(pipe)
    writer = threading.Thread(
        target=lambda: pipe.write_text("//J1 JOB 1\n//S EXEC PGM=IEFBR14\n")
    )
    writer.start()
    errors = validate_file(pipe)
    writer.join()
    assert errors == []


def test_an_exclude_mask_is_matched_without_backtracking() -> None:
    # CodeRabbit round 3: '**A' * 11 + '**B' took seconds as a regex.
    import time

    from lucille.jcl.program_profiles.adrdssu import _mask, _matches

    name = "AAAAAAAA.AAAAAAAA.AAAAAAAA.AAAAAAAA.AAAAAAA"
    began = time.perf_counter()
    assert not _matches(_mask("**A" * 11 + "**B"), name)
    assert time.perf_counter() - began < 1
    assert _matches(_mask("PROD.**"), "PROD.A.B")
    assert not _matches(_mask("PROD.*"), "PROD.A.B")
    assert _matches(_mask("PROD.%B"), "PROD.AB")
    assert not _matches(_mask("PROD.%B"), "PROD..B")


def test_two_submitted_jobs_of_one_name_both_stay(tmp_path: Path) -> None:
    text = _SUBMIT_TWO.replace("//C2 JOB", "//C1 JOB")
    stream = load_job_stream(_write(tmp_path / "j", {"SUBMIT.jcl": text}))
    assert {"SUBMIT.jcl>C1", "SUBMIT.jcl>C1#2"} <= set(stream.jobs)


def test_a_proc_submitting_itself_again_stops(tmp_path: Path) -> None:
    root = _write(tmp_path / "j", {"P.jcl": "//P JOB 1\n//S1 EXEC LOOP\n"})
    _write(
        root / "proc",
        {
            "LOOP.jcl": (
                "//LOOP PROC\n//G EXEC PGM=IEBGENER\n"
                "//SYSUT2 DD SYSOUT=(A,INTRDR)\n//SYSUT1 DD DATA,DLM=@@\n"
                "//CHILD JOB 1\n//S EXEC LOOP\n@@\n//  PEND\n"
            )
        },
    )
    stream = load_job_stream(root, "*.jcl", proc_base_path=str(root / "proc"))
    assert max(key.count(">") for key in stream.jobs) <= 16
    assert any("16 deep" in w for w in stream.warnings.values())


def test_failure_only_generation_cleanup_makes_no_cycle(tmp_path: Path) -> None:
    root = _write(
        tmp_path / "j",
        {
            "D.jcl": (
                "//D JOB 1\n//S1 EXEC PGM=W\n"
                "//OUT DD DSN=PROD.HIST.G0001V00,DISP=(NEW,CATLG)\n"
                "// IF (S1.RC > 4) THEN\n//S2 EXEC PGM=IDCAMS\n"
                "//SYSPRINT DD SYSOUT=*\n//SYSIN DD *\n  DELETE PROD.HIST.G000%V00\n"
                "/*\n// ENDIF\n"
            ),
            "R.jcl": (
                "//R JOB 1\n//S EXEC PGM=R\n//IN DD DSN=PROD.HIST.G0001V00,DISP=SHR\n"
            ),
        },
    )
    report = load_job_stream(root).lineage()
    assert not report.cycles
    assert report.run_order.index("D.jcl") < report.run_order.index("R.jcl")
