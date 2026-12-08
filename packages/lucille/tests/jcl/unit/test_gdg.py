"""GDG name parsing (``gdg_reference``, ``dataset_key``) and IDCAMS / IEHPROGM
GDG definitions (``idcams_gdg_definitions``, ``iehprogm_gdg_indexes``)."""

from __future__ import annotations

import pytest

from lucille.jcl import api

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("dsn", "expected"),
    [
        ("PROD.SALES.HIST(+1)", ("PROD.SALES.HIST", "+1")),
        ("prod.sales.hist(+01)", ("PROD.SALES.HIST", "+1")),
        ("PROD.SALES.HIST(0)", ("PROD.SALES.HIST", "0")),
        ("PROD.SALES.HIST(-0)", ("PROD.SALES.HIST", "0")),
        ("PROD.SALES.HIST(00)", ("PROD.SALES.HIST", "0")),
        ("PROD.SALES.HIST(-1)", ("PROD.SALES.HIST", "-1")),
        ("PROD.SALES.HIST(-02)", ("PROD.SALES.HIST", "-2")),
        ("PROD.SALES.HIST.G0001V00", ("PROD.SALES.HIST", "G0001V00")),
        ("prod.sales.hist.g0042v01", ("PROD.SALES.HIST", "G0042V01")),
        ("PROD.SALES.HIST", None),
        ("PROD.LIB(MEMBER)", None),
        ("&&TEMP", None),
        ("&&TEMP(+1)", None),
    ],
)
def test_gdg_reference_parses_relative_and_absolute_generations(
    dsn: str, expected: tuple[str, str] | None
) -> None:
    ref = api.gdg_reference(dsn)
    if expected is None:
        assert ref is None
    else:
        assert ref == api.GdgReference(*expected)


def test_dataset_key_folds_absolute_and_relative_generations() -> None:
    assert api.dataset_key("A.B.G0001V00") == "A.B"
    assert api.dataset_key("A.B(+1)") == "A.B"
    assert api.dataset_key("A.B(0)") == "A.B"
    assert api.dataset_key("A.B(-1)") == "A.B"
    assert api.dataset_key("A.B(MEM)") == "A.B(MEM)"
    assert api.dataset_key("A.B") == "A.B"


def test_idcams_gdg_definitions_parses_spellings_abbreviations_and_defaults() -> None:
    job = (
        "//J  JOB 1\n"
        "//S1 EXEC PGM=IDCAMS\n"
        "//SYSIN DD *\n"
        "  DEFINE GENERATIONDATAGROUP ( -\n"
        "    NAME(PROD.SALES.HIST) -\n"
        "    LIMIT(5) -\n"
        "    SCRATCH NOEMPTY )\n"
        "  DEF GDG (NAME('PROD.SALES.ARCH') LIMIT(30) EMPT NSCR)\n"
        "  DEF GDG (NAME(PROD.SCRATCH.EMPTY) LIMIT(10))\n"
        "  DEF GDG (NAME(PROD.LAST.WINS) LIMIT(4) SCRATCH NOSCRATCH NOEMPTY EMPTY)\n"
        "  DEFINE CLUSTER (NAME(PROD.VSAM.KSDS))\n"
        "/*\n"
    )
    (step,) = api.parse_jcl(job).steps
    assert api.idcams_gdg_definitions(step) == [
        api.GdgDefinition("PROD.SALES.HIST", "IDCAMS DEFINE GDG", 5, False, True),
        api.GdgDefinition("PROD.SALES.ARCH", "IDCAMS DEFINE GDG", 30, True, False),
        api.GdgDefinition("PROD.SCRATCH.EMPTY", "IDCAMS DEFINE GDG", 10, False, False),
        api.GdgDefinition("PROD.LAST.WINS", "IDCAMS DEFINE GDG", 4, True, False),
    ]


def test_iehprogm_gdg_indexes_parses_bldg_with_and_without_flags_and_continuation() -> (
    None
):
    job = (
        "//J  JOB 1\n"
        "//S1 EXEC PGM=IEHPROGM\n"
        "//SYSIN DD *\n"
        "  BLDG INDEX=PROD.AUDIT.LOG,ENTRIES=3,EMPTY,DELETE\n"
        "  BLDG INDEX=PROD.PLAIN.GDG,                                           X\n"
        "               ENTRIES=12\n"
        "  SCRATCH DSNAME=PROD.OTHER,VOL=3390=VOL001\n"
        "/*\n"
    )
    (step,) = api.parse_jcl(job).steps
    assert api.iehprogm_gdg_indexes(step) == [
        api.GdgDefinition("PROD.AUDIT.LOG", "IEHPROGM BLDG", 3, True, True),
        api.GdgDefinition("PROD.PLAIN.GDG", "IEHPROGM BLDG", 12, False, False),
    ]


def test_lineage_links_relative_writer_to_absolute_generation_reader() -> None:
    writer = api.parse_jcl(
        "//WRITEGEN JOB 1\n"
        "//S1 EXEC PGM=IEBGENER\n"
        "//SYSUT2 DD DSN=PROD.SALES.HIST(+1),DISP=(NEW,CATLG,DELETE)\n"
    )
    reader = api.parse_jcl(
        "//READABS JOB 1\n"
        "//S1 EXEC PGM=IEBGENER\n"
        "//SYSUT1 DD DSN=PROD.SALES.HIST.G0001V00,DISP=SHR\n"
    )
    report = api.build_lineage({"WRITEGEN": writer, "READABS": reader})
    assert any(
        d.producer == "WRITEGEN"
        and d.consumer == "READABS"
        and "PROD.SALES.HIST" in d.datasets
        for d in report.dependencies
    )
