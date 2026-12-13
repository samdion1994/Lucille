"""Regression tests found by the parser-harness command cases (2026-11-18).

1. CMD-J6: ``paths`` judged ``// IF`` conditions only; a ``COND=`` guard
   that bypasses its step whatever the return codes (``COND=(0,LE)``) was
   never reported in ``always_skipped``.
2. CMD-J7: IDCAMS ``analyze`` folded every ``REPRO`` into one note naming
   no dataset, dropped ``PRINT``, and counted notes as commands.
"""

from __future__ import annotations

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl.program_profiles import analyze_job
from lucille.jcl.rc_analysis import compute_feasible_paths

pytestmark = pytest.mark.unit


def _skipped(src: str) -> list[str]:
    return sorted(compute_feasible_paths(parse_jcl(src)).always_skipped)


class TestCondGuards:
    def test_cond_true_for_every_rc_is_always_skipped(self):
        src = (
            "//J  JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//S2 EXEC PGM=B,COND=(0,LE)\n"
            "//S3 EXEC PGM=C,COND=(4095,LT)\n"
            "//S4 EXEC PGM=D,COND=(0,GT)\n"
            "//S5 EXEC PGM=E,COND=((4,LT,S1),(4,GE,S1))\n"
            "//S6 EXEC PGM=F,COND=(4,LT)\n"
        )
        assert _skipped(src) == ["S2", "S5"]

    def test_first_step_is_never_bypassed_by_cond(self):
        # A COND test needs an earlier step's return code.
        assert _skipped("//J JOB 1\n//S1 EXEC PGM=A,COND=(0,LE)\n") == []

    def test_job_cond_applies_from_the_second_step(self):
        src = "//J JOB 1,COND=(0,LE)\n//A EXEC PGM=A\n//B EXEC PGM=B\n"
        assert _skipped(src) == ["B"]

    def test_even_and_only_are_not_judged(self):
        src = (
            "//J  JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//S2 EXEC PGM=B,COND=EVEN\n"
            "//S3 EXEC PGM=C,COND=((0,LE),ONLY)\n"
            "//S4 EXEC PGM=D,COND=((0,LE),EVEN)\n"
        )
        assert _skipped(src) == []

    def test_named_step_that_may_not_run_is_not_certain(self):
        # S2 sits in an IF that may be false: (0,LE,S2) tests nothing then.
        src = (
            "//J  JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//   IF (S1.RC = 4) THEN\n"
            "//S2 EXEC PGM=B\n"
            "//   ENDIF\n"
            "//S3 EXEC PGM=C,COND=(0,LE,S2)\n"
        )
        assert _skipped(src) == []

    def test_named_step_that_always_runs_bypasses(self):
        src = (
            "//J  JOB 1\n"
            "//S1 EXEC PGM=A\n"
            "//S2 EXEC PGM=B\n"
            "//S3 EXEC PGM=C,COND=(0,LE,S1)\n"
        )
        assert _skipped(src) == ["S3"]


def _idcams(sysin: str):
    src = (
        "//J     JOB 1\n"
        "//S     EXEC PGM=IDCAMS\n"
        "//IN1   DD DSN=A.SEQ1,DISP=SHR\n"
        "//OUT2  DD DSN=A.SEQ2,DISP=OLD\n"
        "//NODSN DD SYSOUT=*\n"
        "//SYSIN DD *\n" + sysin + "/*\n"
    )
    return analyze_job(parse_jcl(src))[0]


class TestIdcamsNotes:
    def test_each_repro_names_its_datasets(self):
        result = _idcams(
            "  REPRO INFILE(IN1) OUTDATASET(A.KSDS1)\n"
            "  REPRO INDATASET('A.KSDS1') OUTFILE(OUT2)\n"
            "  REPRO IFILE(NODSN) ODS(A.B)\n"
            "  REPRO OUTFILE(OUT2)\n"
        )
        assert result.notes == [
            "IDCAMS REPRO A.SEQ1 -> A.KSDS1",
            "IDCAMS REPRO A.KSDS1 -> A.SEQ2",
            "IDCAMS REPRO NODSN -> A.B",
            "IDCAMS REPRO (unknown) -> A.SEQ2",
        ]

    def test_print_is_noted(self):
        result = _idcams(
            "  PRINT INDATASET(A.KSDS1) CHARACTER COUNT(10)\n  PRINT INFILE(IN1)\n"
        )
        assert result.notes == ["IDCAMS PRINT A.KSDS1", "IDCAMS PRINT"]

    def test_summary_counts_commands_not_notes(self):
        result = _idcams(
            "  DEFINE GDG (NAME(A.GDG.BASE) LIMIT(5) SCRATCH)\n"
            "  REPRO INFILE(IN1) OUTDATASET(A.KSDS1)\n"
            "  REPRO INDATASET(A.KSDS1) OUTFILE(OUT2)\n"
            "  DELETE (A.X1 A.X2) NONVSAM\n"
            "  LISTCAT ENTRIES(A.KSDS1) ALL\n"
            "  PRINT INDATASET(A.KSDS1) CHARACTER COUNT(10)\n"
        )
        # each write and delete the lineage counts (REPRO's outputs too)
        assert result.summary == "IDCAMS: 5 dataset mutations, 6 commands"
        assert len(result.notes) == 7
