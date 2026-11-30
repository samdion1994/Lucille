"""IDCAMS and VSAM in `lu mock job` / `lu mock app` (found on AWS
CardDemo, whose load jobs DELETE / DEFINE a KSDS and REPRO a sequential
file into it, and whose nightly batch reads those KSDS files): the
emulated commands, the catalog carrying each cluster from job to job,
SORT SYMNAMES / OUTREC, control-library members as SYSIN, and the run
order with a job run twice."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.mock.jobstream.idcams import Idcams, VsamCluster, join_commands
from lucille.mock.jobstream.utilities import (
    UtilityGap,
    apply_symnames,
    control_statements,
    outrec_plan,
    sort_data,
)


class FakeCatalog:
    def __init__(self, datasets: dict[str, list[bytes]] | None = None) -> None:
        self.data = dict(datasets or {})
        self.vsam: dict[str, VsamCluster] = {}
        self.dds: dict[str, str] = {}
        self.written: dict[str, list[bytes]] = {}

    def exists(self, dataset: str) -> bool:
        return dataset in self.data

    def names(self) -> list[str]:
        return list(self.data)

    def delete(self, dataset: str) -> None:
        self.data.pop(dataset, None)
        self.vsam.pop(dataset, None)

    def read_records(self, dataset: str) -> list[bytes]:
        return list(self.data[dataset])

    def store(self, dataset: str, records: list[bytes], cluster: VsamCluster) -> None:
        self.data[dataset] = list(records)
        self.vsam[dataset] = cluster

    def dd_records(self, ddname: str) -> tuple[str, list[bytes]]:
        return self.dds[ddname], self.read_records(self.dds[ddname])

    def dd_exists(self, ddname: str) -> bool:
        return self.dds[ddname] in self.data

    def dd_write(self, ddname: str, records: list[bytes], replace: bool) -> str:
        self.written[ddname] = list(records)
        return self.dds.get(ddname, ddname)

    def dd_dataset(self, ddname: str) -> str:
        return self.dds[ddname]


LOAD = """\
   DELETE PROD.KS -
          CLUSTER
   IF MAXCC LE 08 THEN SET MAXCC = 0
   DEFINE CLUSTER (NAME(PROD.KS) -
          KEYS(4 0) -
          RECORDSIZE(10 10) -
          INDEXED -
          ) -
          DATA (NAME(PROD.KS.DATA))
   REPRO INFILE(IN) OUTFILE(KS)
"""


def test_join_commands_drops_comments_and_joins_continuations():
    lines = ["/* a banner */", "  DEFINE CLUSTER (NAME(X) -", "     KEYS(4 0))"]
    assert join_commands(lines) == ["DEFINE CLUSTER (NAME(X) KEYS(4 0))"]


def test_delete_define_repro_loads_a_ksds_in_key_order():
    catalog = FakeCatalog({"PROD.PS": [b"0001AAA", b"0002BBB", b"0003CCC"]})
    catalog.dds = {"IN": "PROD.PS", "KS": "PROD.KS"}
    rc = Idcams(catalog).run(LOAD.splitlines())
    assert rc == 0  # the DELETE's 8 was reset by SET MAXCC = 0
    assert catalog.vsam["PROD.KS"].key_length == 4
    assert catalog.vsam["PROD.KS"].lrecl == 10
    assert catalog.data["PROD.KS"] == [
        b"0001AAA   ",
        b"0002BBB   ",
        b"0003CCC   ",
    ]


def test_a_duplicate_key_is_dropped_with_8_unless_replace():
    catalog = FakeCatalog({"PROD.PS": [b"0001NEW"]})
    catalog.store("PROD.KS", [b"0001OLD   "], VsamCluster("KSDS", 10, 0, 4))
    catalog.dds = {"IN": "PROD.PS", "KS": "PROD.KS"}
    assert Idcams(catalog).run(["REPRO INFILE(IN) OUTFILE(KS)"]) == 8
    assert catalog.data["PROD.KS"] == [b"0001OLD   "]
    assert Idcams(catalog).run(["REPRO INFILE(IN) OUTFILE(KS) REPLACE"]) == 0
    assert catalog.data["PROD.KS"] == [b"0001NEW   "]


def test_define_of_a_cataloged_name_is_12_and_delete_of_a_missing_one_8():
    catalog = FakeCatalog()
    assert Idcams(catalog).run(["DEFINE CLUSTER (NAME(A) KEYS(2 0) RECSZ(5 5))"]) == 0
    assert Idcams(catalog).run(["DEFINE CLUSTER (NAME(A) KEYS(2 0) RECSZ(5 5))"]) == 12
    assert Idcams(catalog).run(["DELETE NOPE CLUSTER"]) == 8
    # An alternate index or a GDG holds no records here.
    assert Idcams(catalog).run(["DELETE NOPE.AIX ALTERNATEINDEX"]) == 0
    assert Idcams(catalog).run(["DEFINE GDG (NAME(G) LIMIT(5))"]) == 0


def test_repro_to_a_sequential_dd_and_from_an_indataset():
    catalog = FakeCatalog()
    catalog.store("PROD.KS", [b"0001A", b"0002B"], VsamCluster("KSDS", 5, 0, 4))
    catalog.dds = {"OUT": "PROD.BKUP"}
    assert Idcams(catalog).run(["REPRO INDATASET(PROD.KS) OUTFILE(OUT)"]) == 0
    assert catalog.written["OUT"] == [b"0001A", b"0002B"]


def test_if_then_else_and_do_groups():
    catalog = FakeCatalog()
    lines = [
        "DELETE NOPE",
        "IF LASTCC = 8 THEN -",
        "  DO",
        "    SET MAXCC = 0",
        "    DEFINE CLUSTER (NAME(B) NONINDEXED RECSZ(5 5))",
        "  END",
        "ELSE SET MAXCC = 16",
    ]
    assert Idcams(catalog).run(lines) == 0
    assert catalog.vsam["B"].kind == "ESDS"


def test_what_is_not_emulated_is_a_gap():
    catalog = FakeCatalog({"PROD.PS": [b"1"]})
    catalog.dds = {"IN": "PROD.PS", "KS": "PROD.KS"}
    catalog.store("PROD.KS", [], VsamCluster("KSDS", 1, 0, 1))
    with pytest.raises(UtilityGap, match="COUNT"):
        Idcams(catalog).run(["REPRO INFILE(IN) OUTFILE(KS) COUNT(1)"])
    with pytest.raises(UtilityGap, match="ALTER"):
        Idcams(catalog).run(["ALTER X NEWNAME(Y)"])


def test_symnames_are_replaced_in_the_control_statements():
    lines = apply_symnames([" SORT FIELDS=(TRAN-ID,A)"], ["TRAN-ID,1,16,CH"])
    assert lines == [" SORT FIELDS=(1,16,CH,A)"]
    # A character constant is replaced too; any other kind is a gap.
    assert apply_symnames([" INCLUDE COND=(1,3,CH,EQ,K)"], ["K,C'A C'  remark"]) == [
        " INCLUDE COND=(1,3,CH,EQ,C'A C')"
    ]
    with pytest.raises(UtilityGap):
        apply_symnames([" SORT FIELDS=(K,A)"], ["K,X'01'"])


def test_outrec_rebuilds_each_record_and_fits_sortout():
    statements = control_statements(
        ["  SORT FIELDS=(5,2,CH,A,1,4,CH,A)", "  OUTREC FIELDS=(1:5,2,3:1,4,9:C'*')"]
    )
    build = outrec_plan(statements)
    assert build is not None
    assert build(b"0002BBzz") == b"BB0002  *"
    data = sort_data(b"0002BBzz0001AAzz", statements, 8, out_length=10)
    assert data == b"AA0001  * BB0002  * "


JOBS = {
    "jcl/LOADKS.jcl": """\
//LOADKS   JOB (ACCT),'LOAD',CLASS=A
//STEP05   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
   DELETE PROD.KS CLUSTER
   IF MAXCC LE 08 THEN SET MAXCC = 0
/*
//STEP10   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
   DEFINE CLUSTER (NAME(PROD.KS) KEYS(4 0) RECORDSIZE(10 10) INDEXED)
/*
//STEP15   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//IN       DD DISP=SHR,DSN=PROD.PS
//KS       DD DISP=SHR,DSN=PROD.KS
//SYSIN    DD *
   REPRO INFILE(IN) OUTFILE(KS)
/*
""",
    "jcl/BACKUP.jcl": """\
//BACKUP   JOB (ACCT),'BACKUP',CLASS=A
//STEP05   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//FILEIN   DD DISP=SHR,DSN=PROD.KS
//FILEOUT  DD DISP=(NEW,CATLG,DELETE),DSN=PROD.BKUP(+1),
//            DCB=(LRECL=10,RECFM=FB)
//SYSIN    DD DISP=SHR,DSN=PROD.CNTL(REPROCT)
//STEP10   EXEC PGM=SORT
//SORTIN   DD DISP=SHR,DSN=PROD.BKUP(+1)
//SORTOUT  DD DISP=(NEW,CATLG,DELETE),DSN=PROD.SORTED,
//            DCB=(LRECL=10,RECFM=FB)
//SYMNAMES DD *
KEY,1,4,CH
//SYSIN    DD *
 SORT FIELDS=(KEY,D)
/*
""",
    "ctl/REPROCT.ctl": "/* copy the cluster out */\n    REPRO INFILE(FILEIN) OUTFILE(FILEOUT)\n",
}


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    for rel, text in JOBS.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "PROD.PS").write_bytes(b"0001AAA\n0002BBB\n0003CCC\n")
    return tmp_path


def test_app_maps_idcams_and_runs_a_job_twice_in_the_given_order(shop: Path):
    from lucille.mock.jobstream.app import map_application, run_application

    app = map_application(
        shop, inputs_dir=Path("data"), order=["LOADKS", "BACKUP", "LOADKS"]
    )
    jobs = {job.name: job for job in app.jobs}
    # REPRO's OUTFILE through DISP=SHR is a write; the cluster orders the jobs.
    assert "PROD.KS" in jobs["LOADKS"].writes
    assert jobs["BACKUP"].after == ["LOADKS"]
    assert [job.name for job in app.jobs] == ["LOADKS", "BACKUP"]
    # IDCAMS and the SORT are emulated: no stub stands for them.
    assert not app.stubs
    # The control-library member is copied in from ctl/REPROCT.ctl.
    member = next(i for i in app.inputs if i.dataset == "PROD.CNTL(REPROCT)")
    assert member.generate == "member"
    assert (shop / "data" / "PROD.CNTL(REPROCT)").is_file()
    assert app.order == ["LOADKS", "BACKUP", "LOADKS"]

    report = run_application(app, record=True)
    assert report["verdict"] == "recorded", json.dumps(report, indent=1)[:3000]
    assert [job["name"] for job in report["jobs"]] == ["LOADKS", "BACKUP", "LOADKS.2"]
    expected = shop / "app" / "expected"
    assert (expected / "BACKUP" / "PROD.BKUP").read_bytes() == (
        b"0001AAA   0002BBB   0003CCC   "
    )
    assert (expected / "BACKUP" / "PROD.SORTED").read_bytes() == (
        b"0003CCC   0002BBB   0001AAA   "
    )
    assert (expected / "LOADKS.2" / "PROD.KS").is_file()
    # A changed input changes the cluster and everything after it.
    (shop / "data" / "PROD.PS").write_bytes(b"0001AAA\n0002BBB\n0003CCD\n")
    again = run_application(app)
    assert again["verdict"] == "failed"
    assert again["first_failure"] == "LOADKS"
    differs = {
        (job["name"], d["name"])
        for job in again["jobs"]
        for d in job["datasets"]
        if d["status"] == "differs"
    }
    assert ("BACKUP", "PROD.BKUP") in differs


def test_app_toml_keeps_the_order(shop: Path):
    from lucille.mock.jobstream.app import (
        load_app_toml,
        map_application,
        write_app_toml,
    )

    app = map_application(shop, inputs_dir=Path("data"), order=["BACKUP", "BACKUP"])
    write_app_toml(app, shop / "app.toml")
    assert load_app_toml(shop / "app.toml").order == ["BACKUP", "BACKUP"]
    with pytest.raises(ValueError, match="NOPE"):
        map_application(shop, inputs_dir=Path("data"), order=["NOPE"])


def test_a_text_input_read_as_fixed_records_is_reframed(tmp_path: Path):
    # CardDemo's DALYTRAN.PS comes as text lines, CBTRN02C reads it as
    # 350-byte RECORD SEQUENTIAL records: handed over as is, every record
    # after the first would shift a byte and no card number would match.
    from tests.mock.unit.test_job_runner import _dd_2 as _dd
    from tests.mock.unit.test_job_runner import _job

    run = _job(tmp_path, {"TRAN.PS": b"AAAA\nBB\nCCCC\n"})
    staged, why = run._input_file("S1", "IN", [_dd("IN", "TRAN.PS")], False, 4)
    assert why is None and staged is not None
    assert staged.read_bytes() == b"AAAABB  CCCC"
    line, _ = run._input_file("S2", "IN", [_dd("IN", "TRAN.PS")], True, 4)
    assert line is not None and line.read_bytes() == b"AAAA\nBB\nCCCC\n"


def test_fixed_records_that_happen_to_end_in_a_newline_stay_as_they_are(
    tmp_path: Path,
):
    from tests.mock.unit.test_job_runner import _dd_2 as _dd
    from tests.mock.unit.test_job_runner import _job

    run = _job(tmp_path, {"FIX.PS": b"AAA\nBBB\n"})
    staged, _ = run._input_file("S1", "IN", [_dd("IN", "FIX.PS")], False, 4)
    assert staged is not None and staged.read_bytes() == b"AAA\nBBB\n"


def test_redirected_linkage_items_start_each_case_as_low_values():
    # A pointer walk over storage nothing set (CardDemo's TIOT walk) reads
    # binary zeros, so it ends instead of looping on blank storage.
    from lucille.mock.analysis.linkage import LinkagePlan
    from lucille.mock.splicer.linkage import extra_reset_lines

    plan = LinkagePlan(entry_statements=[], linkage_items=[], header_line=1)
    plan.unbound = ["PSA-BLOCK", "TIOT-ENTRY"]
    assert extra_reset_lines(plan)[-2:] == [
        "MOVE LOW-VALUES TO PSA-BLOCK",
        "MOVE LOW-VALUES TO TIOT-ENTRY",
    ]


def test_an_empty_ksds_loads_in_input_order_rejecting_out_of_sequence():
    """#510: IDC3314I -- a key not above the last one loaded is rejected, RC 8."""
    catalog = FakeCatalog({"PROD.PS": [b"0003CCC", b"0001AAA", b"0004DDD"]})
    catalog.dds = {"IN": "PROD.PS", "KS": "PROD.KS"}
    assert Idcams(catalog).run(LOAD.splitlines()) == 8
    assert catalog.data["PROD.KS"] == [b"0003CCC   ", b"0004DDD   "]


def test_reaching_errorlimit_is_a_gap():
    catalog = FakeCatalog({"PROD.PS": [b"0009", b"0001", b"0002"]})
    catalog.store("PROD.KS", [], VsamCluster("KSDS", 4, 0, 4))
    catalog.dds = {"IN": "PROD.PS", "KS": "PROD.KS"}
    with pytest.raises(UtilityGap, match="ERRORLIMIT"):
        Idcams(catalog).run(["REPRO INFILE(IN) OUTFILE(KS) ERRORLIMIT(2)"])


def test_repro_reuse_resets_a_reusable_cluster():
    """#510: REUSE into a cluster defined REUSE replaces its contents."""
    catalog = FakeCatalog({"PROD.PS": [b"001ZZZ", b"004DDD"]})
    catalog.dds = {"IN": "PROD.PS", "KS": "PROD.KS"}
    define = "DEFINE CLUSTER (NAME(PROD.KS) INDEXED KEYS(3 0) RECORDSIZE(6 6) REUSE)"
    assert Idcams(catalog).run([define]) == 0
    assert catalog.vsam["PROD.KS"].reuse
    catalog.data["PROD.KS"] = [b"001AAA", b"002BBB", b"003CCC"]
    assert Idcams(catalog).run(["REPRO INFILE(IN) OUTFILE(KS) REUSE"]) == 0
    assert catalog.data["PROD.KS"] == [b"001ZZZ", b"004DDD"]
    # without REUSE a non-empty cluster is merged
    assert Idcams(catalog).run(["REPRO INFILE(IN) OUTFILE(KS)"]) == 8


def test_repro_reuse_into_a_non_reusable_cluster_is_a_gap():
    catalog = FakeCatalog({"PROD.PS": [b"001ZZZ"]})
    catalog.store("PROD.KS", [b"001AAA"], VsamCluster("KSDS", 6, 0, 3))
    catalog.dds = {"IN": "PROD.PS", "KS": "PROD.KS"}
    with pytest.raises(UtilityGap, match="REUSE"):
        Idcams(catalog).run(["REPRO INFILE(IN) OUTFILE(KS) REUSE"])


def test_a_comma_separates_operands_like_a_blank():
    """CardDemo's DUSRSECJ codes RECORDSIZE(80,80); the comma used to stay
    inside one word and crash the whole app run."""
    catalog = FakeCatalog({})
    define = "DEFINE CLUSTER (NAME(PROD.KS) INDEXED KEYS(8,0) RECORDSIZE(80,80))"
    assert Idcams(catalog).run([define]) == 0
    cluster = catalog.vsam["PROD.KS"]
    assert (cluster.lrecl, cluster.key_length, cluster.key_offset) == (80, 8, 0)


def test_an_operand_that_is_not_a_number_is_a_gap_not_a_crash():
    catalog = FakeCatalog({})
    with pytest.raises(UtilityGap, match="cannot read its operands"):
        Idcams(catalog).run(["DEFINE CLUSTER (NAME(PROD.KS) RECORDSIZE(X X))"])


# -- #325: generic DELETE ------------------------------------------------------


def _work_catalog() -> FakeCatalog:
    return FakeCatalog(
        {
            "HLQ.WORK.A": [b"a"],
            "HLQ.WORK.B": [b"b"],
            "HLQ.WORK.A.X": [b"x"],
            "HLQ.KEEP.A": [b"k"],
        }
    )


def test_a_generic_qualifier_deletes_every_match():
    catalog = _work_catalog()
    assert Idcams(catalog).run(["  DELETE HLQ.WORK.* NONVSAM"]) == 0
    assert set(catalog.data) == {"HLQ.WORK.A.X", "HLQ.KEEP.A"}


def test_a_generic_qualifier_in_the_middle():
    catalog = _work_catalog()
    assert Idcams(catalog).run(["  DELETE HLQ.*.A"]) == 0
    assert set(catalog.data) == {"HLQ.WORK.B", "HLQ.WORK.A.X"}


def test_a_percent_matches_one_character():
    catalog = FakeCatalog({"HLQ.T1": [b"1"], "HLQ.T2": [b"2"], "HLQ.T10": [b"3"]})
    assert Idcams(catalog).run(["  DELETE HLQ.T%"]) == 0
    assert set(catalog.data) == {"HLQ.T10"}


def test_a_generic_name_in_a_list_and_quoted():
    catalog = _work_catalog()
    assert Idcams(catalog).run(["  DELETE ('HLQ.WORK.*' HLQ.KEEP.A)"]) == 0
    assert set(catalog.data) == {"HLQ.WORK.A.X"}


def test_a_generic_name_matching_nothing_is_rc_8():
    catalog = _work_catalog()
    assert Idcams(catalog).run(["  DELETE HLQ.NONE.*"]) == 8
    assert len(catalog.data) == 4


def test_a_generic_name_does_not_match_a_pds_member():
    catalog = FakeCatalog({"HLQ.LIB": [b"p"], "HLQ.LIB(MEM)": [b"m"]})
    assert Idcams(catalog).run(["  DELETE HLQ.*"]) == 0
    assert set(catalog.data) == {"HLQ.LIB(MEM)"}


@pytest.mark.parametrize(
    "command",
    [
        "DELETE HLQ.WO*",
        "DELETE HLQ.**",
        "DELETE *.WORK.A",
        "DELETE HLQ.WORK.* MASK",
    ],
)
def test_a_generic_form_not_emulated_is_a_gap(command):
    catalog = _work_catalog()
    with pytest.raises(UtilityGap, match="generic"):
        Idcams(catalog).run([f"  {command}"])
    assert len(catalog.data) == 4


def test_a_generic_delete_in_a_job_uncatalogs_the_matches(tmp_path: Path):
    from lucille.mock.jobstream.runner import JobOptions, run_job_stream

    data = tmp_path / "data"
    data.mkdir()
    for name in ("HLQ.WORK.A", "HLQ.WORK.B", "HLQ.KEEP.A"):
        (data / name).write_bytes(b"x\n")
    jcl = tmp_path / "del.jcl"
    jcl.write_text(
        "//DELJOB   JOB (ACCT),'T',CLASS=A\n"
        "//STEP1    EXEC PGM=IDCAMS\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSIN    DD *\n"
        "  DELETE HLQ.WORK.* NONVSAM\n"
        "/*\n"
    )
    (tmp_path / "work").mkdir()
    report = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[],
            data=data,
            expected=None,
            work_dir=tmp_path / "work",
            carry=data,
        )
    )
    assert [step["rc"] for step in report["steps"]] == [0]
    assert not (data / "HLQ.WORK.A").exists()
    assert not (data / "HLQ.WORK.B").exists()
    assert (data / "HLQ.KEEP.A").exists()


# -- #326: SET values and condition code 16 ------------------------------------


@pytest.mark.parametrize("value", ["X", "O", "-1", "4.0", "17", "100"])
def test_a_set_value_idcams_does_not_take_is_a_gap(value):
    with pytest.raises(UtilityGap, match="SET MAXCC"):
        Idcams(FakeCatalog()).run([f"  SET MAXCC = {value}"])


def test_set_maxcc_16_flushes_the_remaining_commands():
    catalog = FakeCatalog({"KEEP.ME": [b"1"]})
    assert Idcams(catalog).run(["  SET MAXCC = 16", "  DELETE KEEP.ME"]) == 16
    assert "KEEP.ME" in catalog.data


def test_set_lastcc_16_flushes_too():
    catalog = FakeCatalog({"KEEP.ME": [b"1"]})
    assert Idcams(catalog).run(["  SET LASTCC = 16", "  DELETE KEEP.ME"]) == 16
    assert "KEEP.ME" in catalog.data


def test_the_if_lastcc_abort_pattern_stops_the_load():
    catalog = FakeCatalog({"KEEP.ME": [b"1"]})
    lines = [
        "  DELETE NOPE",
        "  IF LASTCC > 0 THEN SET MAXCC = 16",
        "  DELETE KEEP.ME",
        "  DEFINE CLUSTER (NAME(NEW.KS) KEYS(2 0) RECSZ(5 5))",
    ]
    assert Idcams(catalog).run(lines) == 16
    assert "KEEP.ME" in catalog.data
    assert "NEW.KS" not in catalog.data


def test_a_flush_inside_a_do_group_skips_the_rest_of_the_stream():
    catalog = FakeCatalog({"KEEP.ME": [b"1"], "ALSO.ME": [b"1"]})
    lines = [
        "  IF MAXCC = 0 THEN DO",
        "    SET MAXCC = 16",
        "    DELETE KEEP.ME",
        "  END",
        "  DELETE ALSO.ME",
    ]
    assert Idcams(catalog).run(lines) == 16
    assert set(catalog.data) == {"KEEP.ME", "ALSO.ME"}


def test_set_below_16_keeps_running():
    catalog = FakeCatalog({"GONE": [b"1"]})
    assert Idcams(catalog).run(["  SET MAXCC = 12", "  DELETE GONE"]) == 12
    assert "GONE" not in catalog.data


# -- #251: a `+` continues the value, not just the command -------------------


@pytest.mark.parametrize(
    ("lines", "command"),
    [
        (["  DELETE MY.DATA.SE+", "         T CLUSTER"], "DELETE MY.DATA.SET CLUSTER"),
        (
            ["  DEFINE CLUSTER (NAME(MY.DATA.SE+", "     T) KEYS(4 0))"],
            "DEFINE CLUSTER (NAME(MY.DATA.SET) KEYS(4 0))",
        ),
        (
            ["  REPRO INDATASET(PROD.IN+", "  PUT) OUTFILE(OUT)"],
            "REPRO INDATASET(PROD.INPUT) OUTFILE(OUT)",
        ),
        # A `-` still continues with a blank.
        (["  DELETE A -", "     CLUSTER"], "DELETE A CLUSTER"),
        (["  DELETE A.B+", "C -", "   CLUSTER"], "DELETE A.BC CLUSTER"),
    ],
)
def test_a_plus_continuation_joins_the_value(lines, command):
    assert join_commands(lines) == [command]


def test_a_plus_split_dataset_name_is_deleted():
    catalog = FakeCatalog({"MY.DATA.SET": [b"1"]})
    assert Idcams(catalog).run(["  DELETE MY.DATA.SE+", "         T CLUSTER"]) == 0
    assert "MY.DATA.SET" not in catalog.data


# -- #371: deleting a PDS deletes its members -----------------------------------


def _pds_catalog(tmp_path: Path):
    from lucille.mock.jobstream.runner import _StepCatalog
    from tests.mock.unit.test_job_runner import _job

    run = _job(
        tmp_path,
        {
            "HLQ.LIB(MEM1)": b"AAA\n",
            "HLQ.LIB(MEM2)": b"BBB\n",
            "HLQ.LIBX(MEM1)": b"XXX\n",
        },
    )
    return run, _StepCatalog(run, "S1", {})


def test_deleting_a_pds_deletes_its_members(tmp_path: Path):
    _, catalog = _pds_catalog(tmp_path)
    assert catalog.exists("HLQ.LIB")
    assert Idcams(catalog).run(["  DELETE HLQ.LIB"]) == 0
    assert not catalog.exists("HLQ.LIB")
    assert not catalog.exists("HLQ.LIB(MEM1)")
    assert not catalog.exists("HLQ.LIB(MEM2)")
    assert catalog.exists("HLQ.LIBX(MEM1)")
    assert Idcams(catalog).run(["  DELETE HLQ.LIB"]) == 8


def test_deleting_one_member_keeps_the_others(tmp_path: Path):
    _, catalog = _pds_catalog(tmp_path)
    assert Idcams(catalog).run(["  DELETE HLQ.LIB(MEM1)"]) == 0
    assert not catalog.exists("HLQ.LIB(MEM1)")
    assert catalog.exists("HLQ.LIB(MEM2)")
    assert catalog.exists("HLQ.LIB")


def test_a_generic_delete_matches_a_pds_by_its_members(tmp_path: Path):
    _, catalog = _pds_catalog(tmp_path)
    assert sorted(n for n in catalog.names() if "(" not in n) == [
        "HLQ.LIB",
        "HLQ.LIBX",
    ]
    assert Idcams(catalog).run(["  DELETE HLQ.*"]) == 0
    assert catalog.names() == []


def test_disp_delete_of_a_pds_deletes_its_members(tmp_path: Path):
    from lucille.mock.jobstream.runner import JobOptions, run_job_stream

    data = tmp_path / "data"
    data.mkdir()
    for name in ("HLQ.LIB(MEM1)", "HLQ.LIB(MEM2)", "HLQ.KEEP(MEM1)"):
        (data / name).write_bytes(b"x\n")
    jcl = tmp_path / "del.jcl"
    jcl.write_text(
        "//DELJOB   JOB (ACCT),'T',CLASS=A\n"
        "//STEP1    EXEC PGM=IEFBR14\n"
        "//LIB      DD DSN=HLQ.LIB,DISP=(OLD,DELETE)\n"
        "//STEP2    EXEC PGM=IDCAMS\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSIN    DD *\n"
        "  DELETE HLQ.LIB(MEM1)\n"
        "/*\n"
    )
    (tmp_path / "work").mkdir()
    report = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[],
            data=data,
            expected=None,
            work_dir=tmp_path / "work",
            carry=data,
        )
    )
    # The member went with the library: deleting it again finds nothing.
    assert [step["rc"] for step in report["steps"]] == [0, 8]
    assert not (data / "HLQ.LIB(MEM1)").exists()
    assert not (data / "HLQ.LIB(MEM2)").exists()
    assert (data / "HLQ.KEEP(MEM1)").exists()


def test_members_named_in_a_list_are_deleted_alone(tmp_path: Path):
    _, catalog = _pds_catalog(tmp_path)
    assert Idcams(catalog).run(["  DELETE (HLQ.LIB(MEM1) HLQ.LIBX(MEM1))"]) == 0
    assert catalog.names() == ["HLQ.LIB(MEM2)", "HLQ.LIB"]


# -- #387: DEFINE CLUSTER's DATA component and unknown operands --------------


def _load(define: list[str]) -> tuple[int, FakeCatalog]:
    catalog = FakeCatalog({"PROD.PS": [b"0001AAA", b"0001BBB"]})
    catalog.dds = {"IN": "PROD.PS", "KS": "PROD.KS"}
    code = Idcams(catalog).run([*define, "  REPRO INFILE(IN) OUTFILE(KS)"])
    return code, catalog


@pytest.mark.parametrize(
    "define",
    [
        [
            "  DEFINE CLUSTER (NAME(PROD.KS) INDEXED) -",
            "    DATA (NAME(PROD.KS.DATA) KEYS(4 0) RECORDSIZE(10 10))",
        ],
        [
            "  DEFINE CLUSTER (NAME(PROD.KS) INDEXED KEYS(8 2) RECSZ(5 5)) -",
            "    DATA (NAME(PROD.KS.DATA) KEYS(4 0) RECORDSIZE(10 10)) -",
            "    INDEX (NAME(PROD.KS.INDEX) TRACKS(1 1))",
        ],
        ["  DEFINE CLUSTER (NAME(PROD.KS) IXD KEYS(4 0) RECSZ(10 10))"],
    ],
    ids=["data", "data-wins", "abbreviations"],
)
def test_keys_and_recordsize_on_the_data_component_count(define):
    code, catalog = _load(define)
    assert catalog.vsam["PROD.KS"] == VsamCluster("KSDS", 10, 0, 4, False)
    assert code == 8
    assert catalog.data["PROD.KS"] == [b"0001AAA   "]


def test_reuse_on_the_data_component_counts():
    catalog = FakeCatalog()
    Idcams(catalog).run(
        [
            "  DEFINE CLUSTER (NAME(PROD.KS) INDEXED KEYS(4 0) RECORDSIZE(10 10)) -",
            "    DATA (NAME(PROD.KS.DATA) REUSE)",
        ]
    )
    assert catalog.vsam["PROD.KS"].reuse is True


def test_space_and_placement_operands_are_accepted():
    catalog = FakeCatalog()
    code = Idcams(catalog).run(
        [
            "  DEFINE CLUSTER (NAME(PROD.KS) INDEXED KEYS(4 0) RECORDSIZE(10 10) -",
            "    SHAREOPTIONS(2 3) FREESPACE(10 10) VOLUMES(VOL001) SPEED) -",
            "    DATA (NAME(PROD.KS.DATA) CYLINDERS(5 1) CISZ(4096)) -",
            "    INDEX (NAME(PROD.KS.INDEX) TRACKS(1 1))",
        ]
    )
    assert code == 0
    assert catalog.vsam["PROD.KS"] == VsamCluster("KSDS", 10, 0, 4, False)


@pytest.mark.parametrize(
    "define",
    [
        "  DEFINE CLUSTER (NAME(A) INDEXED BOGUSOPT(9) KEYS(2 0))",
        "  DEFINE CLUSTER (NAME(A) INDEXED KEYS(2 0)) DATA (NAME(A.D) SPANNED)",
        "  DEFINE CLUSTER (NAME(A) INDEXED KEYS(2 0)) INDEX (NAME(A.I) KEYS(4 0))",
        "  DEFINE CLUSTER (NAME(A) INDEXED KEYS(2 0)) BOGUS (X)",
    ],
    ids=["cluster", "data", "index", "component"],
)
def test_a_define_operand_not_emulated_is_a_gap(define):
    catalog = FakeCatalog()
    with pytest.raises(UtilityGap, match="DEFINE"):
        Idcams(catalog).run([define])
    assert "A" not in catalog.vsam


# -- #438: LISTCAT, PRINT and VERIFY of an entry that is not cataloged --------


def _probe_catalog() -> FakeCatalog:
    catalog = FakeCatalog({"HLQ.CUST.PS": [b"1"], "HLQ.LIB(MEM)": [b"m"]})
    catalog.store("HLQ.CUST.KSDS", [], VsamCluster("KSDS", 20, 0, 5))
    catalog.dds = {"IN": "HLQ.CUST.PS", "GONE": "HLQ.NOT.THERE"}
    return catalog


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("LISTCAT ENTRIES(HLQ.CUST.KSDS)", 0),
        ("LISTCAT ENTRIES(HLQ.NOT.THERE)", 4),
        ("LISTCAT ENT(HLQ.NOT.THERE) ALL", 4),
        ("LISTC ENT('HLQ.CUST.PS')", 0),
        ("LISTCAT ENTRIES(HLQ.CUST.KSDS HLQ.NOT.THERE)", 4),
        ("LISTCAT ENTRIES(HLQ.CUST.KSDS) CLUSTER", 0),
        ("LISTCAT ENTRIES(HLQ.CUST.PS) NVSAM NAME", 0),
        ("LISTCAT ENTRIES(HLQ.NOT.THERE) CL", 4),
        ("LISTCAT LEVEL(HLQ.CUST)", 0),
        ("LISTCAT LVL(HLQ)", 0),
        ("LISTCAT LEVEL(OTHER)", 4),
        # LEVEL lists what is under the level, not an entry of that name.
        ("LISTCAT LEVEL(HLQ.CUST.PS)", 4),
        ("LISTCAT LEVEL(HLQ.LIB)", 4),
        ("LISTCAT LEVEL(HLQ) CLUSTER", 0),
        ("LISTCAT", 0),
        ("LISTCAT ALL OUTFILE(LIST)", 0),
    ],
)
def test_listcat_gives_4_for_an_entry_that_is_not_cataloged(command, code):
    """#438: IDC3012I ENTRY ... NOT FOUND is condition code 4 for LISTCAT."""
    catalog = _probe_catalog()
    before = dict(catalog.data)
    assert Idcams(catalog).run([f"  {command}"]) == code
    assert catalog.data == before


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("PRINT INDATASET(HLQ.CUST.PS) CHARACTER", 0),
        ("PRINT INDATASET(HLQ.NOT.THERE) CHAR", 12),
        ("PRINT IDS('HLQ.NOT.THERE') COUNT(1)", 12),
        ("PRINT INFILE(IN) DUMP SKIP(2) COUNT(1)", 0),
        ("PRINT IFILE(IN) HEX FKEY(A) TKEY(B) OUTFILE(LIST)", 0),
        ("VERIFY DATASET(HLQ.CUST.KSDS)", 0),
        ("VERIFY DATASET(HLQ.NOT.THERE)", 12),
        ("VERIFY DS(HLQ.NOT.THERE) RECOVER", 12),
        ("VERIFY FILE(IN)", 0),
        ("PRINT INFILE(GONE) CHAR", 12),
        ("VERIFY FILE(GONE)", 12),
    ],
)
def test_print_and_verify_give_12_for_a_dataset_that_is_not_cataloged(command, code):
    """#438: the open fails (IDC3003I FUNCTION TERMINATED. CONDITION CODE IS 12)."""
    assert Idcams(_probe_catalog()).run([f"  {command}"]) == code


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("LISTCAT ENTRIES(A) LEVEL(B)", "both ENTRIES and LEVEL"),
        ("LISTCAT ENTRIES(HLQ.*)", "generic"),
        ("LISTCAT LEVEL(HLQ.C%ST)", "generic"),
        ("LISTCAT ENTRIES(HLQ.LIB(MEM))", "ENTRIES"),
        ("LISTCAT ENTRIES", "ENTRIES"),
        ("LISTCAT LEVEL(A B)", "more than one level"),
        ("LISTCAT ENTRIES(HLQ.CUST.PS) CLUSTER", "not of that type"),
        ("LISTCAT ENTRIES(HLQ.CUST.KSDS) DATA", "not of that type"),
        ("LISTCAT LEVEL(HLQ.CUST) GDG", "no cataloged entry of that type"),
        ("LISTCAT CREATION(30)", "CREATION"),
        ("LISTCAT ENT(HLQ.CUST.PS) BOGUS", "BOGUS"),
        ("PRINT CHAR", "INFILE or INDATASET"),
        ("PRINT INFILE(IN) INDATASET(HLQ.CUST.PS)", "INFILE or INDATASET"),
        ("PRINT INDATASET(A B)", "INDATASET"),
        ("PRINT INDATASET(HLQ.CUST.PS) BOGUS", "BOGUS"),
        ("VERIFY RECOVER", "FILE or DATASET"),
        ("VERIFY DATASET(A) NOSUCH", "NOSUCH"),
    ],
)
def test_what_listcat_print_and_verify_cannot_decide_is_a_gap(command, message):
    with pytest.raises(UtilityGap, match=message):
        Idcams(_probe_catalog()).run([f"  {command}"])


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("PRINT INFILE(IN) CHAR", 0),
        ("VERIFY FILE(IN)", 0),
        ("PRINT INDATASET(HLQ.GONE) CHAR", 12),
        ("VERIFY DATASET(HLQ.GONE)", 12),
        ("PRINT INFILE(GONE) DUMP", 12),
        ("VERIFY FILE(GONE)", 12),
    ],
)
def test_print_and_verify_on_the_job_runners_catalog(tmp_path: Path, command, code):
    from lucille.mock.jobstream.runner import _StepCatalog
    from tests.mock.unit.test_job_runner import _dd_2 as _dd
    from tests.mock.unit.test_job_runner import _job

    run = _job(tmp_path, {"HLQ.IN": b"AAA\n"})
    bindings = {"IN": [_dd("IN", "HLQ.IN")], "GONE": [_dd("GONE", "HLQ.GONE")]}
    assert Idcams(_StepCatalog(run, "S1", bindings)).run([f"  {command}"]) == code


def test_a_dummy_or_instream_dd_is_there_to_print(tmp_path: Path):
    from lucille.mock.jobstream.runner import _StepCatalog
    from tests.mock.unit.test_job_runner import _dd_2 as _dd
    from tests.mock.unit.test_job_runner import _job

    dummy = _dd("NUL", None)
    dummy.is_dummy = True
    cards = _dd("CARDS", None)
    cards.is_instream = True
    cards.instream_lines = ["A\n"]
    concat = [_dd("CAT", "HLQ.IN"), _dd("", "HLQ.GONE")]
    bindings = {"NUL": [dummy], "CARDS": [cards], "CAT": concat}
    catalog = _StepCatalog(_job(tmp_path, {"HLQ.IN": b"AAA\n"}), "S1", bindings)
    assert Idcams(catalog).run(["  PRINT INFILE(NUL)"]) == 0
    assert Idcams(catalog).run(["  VERIFY FILE(CARDS)"]) == 0
    # One missing dataset in a concatenation fails the open.
    assert Idcams(catalog).run(["  PRINT INFILE(CAT)"]) == 12
    assert catalog.reads == set()
    with pytest.raises(UtilityGap, match="does not code"):
        Idcams(catalog).run(["  PRINT INFILE(NONE)"])


def test_listcat_then_if_lastcc_ne_0_defines_the_cluster_once():
    """#438: the "define it if it is not there yet" idiom took the wrong branch."""
    lines = [
        "  LISTCAT ENTRIES(HLQ.NEW.KSDS)",
        "  IF LASTCC NE 0 THEN -",
        "    DEFINE CLUSTER (NAME(HLQ.NEW.KSDS) INDEXED -",
        "           KEYS(5 0) RECORDSIZE(20 20))",
    ]
    catalog = FakeCatalog()
    assert Idcams(catalog).run(lines) == 4  # MAXCC keeps LISTCAT's 4
    assert catalog.vsam["HLQ.NEW.KSDS"] == VsamCluster("KSDS", 20, 0, 5, False)
    # On the next run the cluster is there: no DEFINE, so no 12 either.
    assert Idcams(catalog).run(lines) == 0


def test_a_listcat_probe_step_drives_the_job(tmp_path: Path):
    """#438 end to end: a LISTCAT probe step's RC 4 runs a COND=(0,EQ,PROBE)
    step, and the in-step idiom defines its cluster."""
    from lucille.mock.jobstream.runner import JobOptions, run_job_stream

    data = tmp_path / "data"
    data.mkdir()
    jcl = tmp_path / "probe.jcl"
    jcl.write_text(
        "//PROBEJOB JOB (ACCT),'T',CLASS=A\n"
        "//PROBE    EXEC PGM=IDCAMS\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSIN    DD *\n"
        "  LISTCAT ENTRIES(HLQ.CUST.KSDS)\n"
        "/*\n"
        "//DEFINE   EXEC PGM=IDCAMS,COND=(0,EQ,PROBE)\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSIN    DD *\n"
        "  DEFINE CLUSTER (NAME(HLQ.CUST.KSDS) INDEXED -\n"
        "         KEYS(5 0) RECORDSIZE(20 20))\n"
        "/*\n"
        "//IDIOM    EXEC PGM=IDCAMS\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSIN    DD *\n"
        "  LISTCAT ENTRIES(HLQ.ACCT.KSDS)\n"
        "  IF LASTCC NE 0 THEN -\n"
        "    DEFINE CLUSTER (NAME(HLQ.ACCT.KSDS) INDEXED -\n"
        "           KEYS(5 0) RECORDSIZE(20 20))\n"
        "  SET MAXCC = 0\n"
        "/*\n"
        "//AGAIN    EXEC PGM=IDCAMS\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSIN    DD *\n"
        "  LISTCAT ENT(HLQ.CUST.KSDS HLQ.ACCT.KSDS)\n"
        "/*\n"
    )
    (tmp_path / "work").mkdir()
    report = run_job_stream(
        JobOptions(
            jcl=jcl,
            sources=[],
            data=data,
            expected=None,
            work_dir=tmp_path / "work",
            carry=data,
        )
    )
    steps = {step["name"]: step for step in report["steps"]}
    assert [step["status"] for step in report["steps"]] == ["ran"] * 4
    assert [step["rc"] for step in report["steps"]] == [4, 0, 0, 0]
    assert steps["DEFINE"]["writes"] == ["HLQ.CUST.KSDS"]
    assert steps["IDIOM"]["writes"] == ["HLQ.ACCT.KSDS"]
    assert (data / "HLQ.CUST.KSDS").exists()
    assert (data / "HLQ.ACCT.KSDS").exists()


READ_AFTER_WRITE = {
    "jcl/AREAD.jcl": """\
//AREAD    JOB (ACCT),'READ',CLASS=A
//S1       EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//IN2      DD DSN=PROD.FILE2,DISP=SHR
//SYSIN    DD *
  LISTCAT ENTRIES(PROD.FILE1) ALL
  PRINT INFILE(IN2) CHARACTER
  PRINT INDATASET(PROD.FILE3) CHARACTER
/*
""",
    "jcl/BWRITE.jcl": """\
//BWRITE   JOB (ACCT),'WRITE',CLASS=A
//S1       EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//IN       DD DSN=PROD.SRC,DISP=SHR
//O1       DD DSN=PROD.FILE1,DISP=OLD
//O2       DD DSN=PROD.FILE2,DISP=OLD
//O3       DD DSN=PROD.FILE3,DISP=OLD
//SYSIN    DD *
  REPRO INFILE(IN) OUTFILE(O1)
  REPRO INFILE(IN) OUTFILE(O2)
  REPRO INFILE(IN) OUTFILE(O3)
/*
""",
}


def _write_shop(root: Path, jobs: dict[str, str]) -> Path:
    for rel, text in jobs.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "PROD.SRC").write_bytes(b"AAAA\nBBBB\n")
    return root


def test_listcat_and_print_order_the_reader_after_the_writer(tmp_path: Path):
    from lucille.mock.jobstream.app import map_application, run_application

    shop = _write_shop(tmp_path, READ_AFTER_WRITE)
    app = map_application(shop, inputs_dir=Path("data"))
    jobs = {job.name: job for job in app.jobs}
    # LISTCAT ENTRIES, PRINT INFILE (through its DD) and PRINT INDATASET.
    assert jobs["AREAD"].reads == ["PROD.FILE1", "PROD.FILE2", "PROD.FILE3"]
    assert jobs["AREAD"].after == ["BWRITE"]
    assert [job.name for job in app.jobs] == ["BWRITE", "AREAD"]
    # Read by AREAD, the three files are no longer the module's results.
    assert app.outputs == []

    report = run_application(app, record=True)
    assert report["verdict"] == "recorded", json.dumps(report, indent=1)[:3000]
    aread = next(job for job in report["jobs"] if job["name"] == "AREAD")
    # Run after BWRITE, the entries exist: no condition code 12.
    assert aread["steps"][0]["rc"] == 0


def test_idcams_abbreviations_and_verify_are_reads(tmp_path: Path):
    from lucille.mock.jobstream.app import map_application

    reader = """\
//AREAD    JOB (ACCT),'READ',CLASS=A
//S1       EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//IN2      DD DSN=PROD.FILE2,DISP=SHR
//V1       DD DSN=PROD.FILE1,DISP=SHR
//SYSIN    DD *
  LISTC ENT(PROD.FILE1 PROD.*) ALL
  PRINT IFILE(IN2) CHAR
  PRINT IDS(PROD.FILE3) CHAR
  VERIFY FILE(V1)
  VERIFY DS(PROD.FILE2)
/*
"""
    shop = _write_shop(tmp_path, {**READ_AFTER_WRITE, "jcl/AREAD.jcl": reader})
    app = map_application(shop, inputs_dir=Path("data"))
    jobs = {job.name: job for job in app.jobs}
    # A generic LISTCAT name (PROD.*) names no one dataset and is skipped.
    assert sorted(jobs["AREAD"].reads) == ["PROD.FILE1", "PROD.FILE2", "PROD.FILE3"]
    assert [job.name for job in app.jobs] == ["BWRITE", "AREAD"]


def test_a_dataset_only_printed_is_an_input(tmp_path: Path):
    from lucille.mock.jobstream.app import map_application

    jobs = {"jcl/AREAD.jcl": READ_AFTER_WRITE["jcl/AREAD.jcl"]}
    app = map_application(_write_shop(tmp_path, jobs), inputs_dir=Path("data"))
    # No job writes them: the files AREAD reads come from outside the module.
    assert {i.dataset for i in app.inputs} >= {"PROD.FILE2", "PROD.FILE3"}


def _idiom_job(job: str) -> str:
    """Create PROD.X when LISTCAT does not find it, then load it."""
    return f"""\
//{job:<8} JOB (ACCT),'IDIOM',CLASS=A
//S1       EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//IN       DD DSN=PROD.SRC,DISP=SHR
//SYSIN    DD *
  LISTCAT ENT(PROD.X)
  IF LASTCC NE 0 THEN -
     DEFINE CLUSTER (NAME(PROD.X) KEYS(4 0) RECORDSIZE(10 10))
  REPRO INFILE(IN) ODS(PROD.X)
/*
"""


LOADER = """\
//JB       JOB (ACCT),'LOAD',CLASS=A
//S1       EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//IN       DD DSN=PROD.SRC,DISP=SHR
//OUT      DD DSN=PROD.X,DISP=OLD
//SYSIN    DD *
  REPRO INFILE(IN) OUTFILE(OUT)
/*
"""


def test_a_listcat_of_what_the_same_job_creates_is_no_read(tmp_path: Path):
    from lucille.mock.jobstream.app import map_application

    shop = _write_shop(tmp_path, {"jcl/JA.jcl": _idiom_job("JA")})
    (job,) = map_application(shop, inputs_dir=Path("data")).jobs
    assert job.reads == ["PROD.SRC"]
    assert job.writes == ["PROD.X"]


def test_two_jobs_with_the_create_if_missing_idiom_do_not_wait_on_each_other(
    tmp_path: Path,
):
    from lucille.mock.jobstream.app import map_application

    jobs = {"jcl/JA.jcl": _idiom_job("JA"), "jcl/JB.jcl": _idiom_job("JB")}
    app = map_application(_write_shop(tmp_path, jobs), inputs_dir=Path("data"))
    assert [(job.name, job.after) for job in app.jobs] == [("JA", []), ("JB", [])]
    assert not [note for note in app.notes if "wait on each other" in note]


def test_the_idiom_and_a_plain_loader_keep_file_order(tmp_path: Path):
    from lucille.mock.jobstream.app import map_application

    jobs = {"jcl/JA.jcl": _idiom_job("JA"), "jcl/JB.jcl": LOADER}
    app = map_application(_write_shop(tmp_path, jobs), inputs_dir=Path("data"))
    assert [(job.name, job.after) for job in app.jobs] == [("JA", []), ("JB", [])]
