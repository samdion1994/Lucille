"""``idcams_relations``: what an alternate index or path an IDCAMS step
defines stands over, one command at a time."""

from __future__ import annotations

import pytest

from lucille.jcl import api

pytestmark = pytest.mark.unit

_JOB = """\
//J        JOB 1
//S1       EXEC PGM=IDCAMS
//SYSIN    DD *
   DEFINE ALTERNATEINDEX (NAME(APP.X.AIX) -
   RELATE(APP.X) KEYS(4,14)) -
   DATA (NAME(APP.X.AIX.DATA))
   /* DEFINE PATH (NAME(APP.X.PATH) PATHENTRY(APP.OTHER)) */
   DEF PATH (NAME('APP.X.PATH') -   /* the path */
    PATHENTRY(APP.X.AIX))
   DEFINE ALIAS (NAME(APP) RELATE(UCAT1))
   DEFINE CLUSTER (NAME(APP.Y) INDEXED)
/*
"""


def test_each_aix_and_path_names_what_it_stands_over() -> None:
    (step,) = api.parse_jcl(_JOB).steps
    assert api.idcams_relations(step) == [
        ("AIX", "APP.X.AIX", "APP.X"),
        ("PATH", "APP.X.PATH", "APP.X.AIX"),
    ]


def test_the_abbreviated_operands_are_read() -> None:
    job = (
        "//J  JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSIN DD *\n"
        "  DEF AIX (NAME(APP.AIX) REL(APP.BASE))\n"
        "  DEF PATH (NAME(APP.PATH) PENT(APP.AIX))\n/*\n"
    )
    (step,) = api.parse_jcl(job).steps
    assert api.idcams_relations(step) == [
        ("AIX", "APP.AIX", "APP.BASE"),
        ("PATH", "APP.PATH", "APP.AIX"),
    ]


def test_a_step_with_no_control_cards_has_none() -> None:
    (step,) = api.parse_jcl("//J JOB 1\n//S1 EXEC PGM=IDCAMS\n").steps
    assert api.idcams_relations(step) == []


def test_each_aix_names_its_alternate_key() -> None:
    job = (
        "//J  JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSIN DD *\n"
        "  DEFINE AIX (NAME(APP.A.AIX) RELATE(APP.A) KEYS(11 25) UNIQUEKEY)\n"
        "  DEF AIX (NAME('APP.B.AIX') REL(APP.B) KEYS(8,0) NUNQK)\n"
        "  DEF AIX (NAME(APP.C.AIX) REL(APP.C))\n"
        "  DEF PATH (NAME(APP.A.PATH) PENT(APP.A.AIX))\n/*\n"
    )
    (step,) = api.parse_jcl(job).steps
    assert api.idcams_aix_keys(step) == [
        ("APP.A.AIX", 11, 25, True),
        ("APP.B.AIX", 8, 0, False),
        ("APP.C.AIX", 64, 0, False),
    ]


def test_a_step_with_no_aix_has_no_alternate_keys() -> None:
    (step,) = api.parse_jcl("//J JOB 1\n//S1 EXEC PGM=IDCAMS\n").steps
    assert api.idcams_aix_keys(step) == []


def test_a_dataset_name_never_sets_uniqueness() -> None:
    # A qualifier spelled like the operand is a name, not the operand.
    job = (
        "//J  JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSIN DD *\n"
        "  DEFINE AIX (NAME(APP.NUNQK.AIX) RELATE(APP.BASE) KEYS(4 8) UNQK)\n"
        "  DEFINE AIX (NAME(APP.UNQK.AIX) RELATE(APP.UNIQUEKEY) KEYS(4 8))\n"
        "  DEFINE AIX (NAME(APP.C.AIX) RELATE(APP.C) NONUNIQUEKEY -\n"
        "    DATA (NAME(APP.UNQK.DATA)))\n/*\n"
    )
    (step,) = api.parse_jcl(job).steps
    assert api.idcams_aix_keys(step) == [
        ("APP.NUNQK.AIX", 4, 8, True),
        ("APP.UNQK.AIX", 4, 8, False),
        ("APP.C.AIX", 64, 0, False),
    ]
