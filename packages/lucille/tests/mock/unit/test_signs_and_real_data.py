"""Mainframe sign characters (`--signs mainframe`, jobstream.signs) and real
data files for the outside datasets (`app init --data`, jobstream.real_data)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.jobstream.app import load_app_toml, map_application, write_app_toml
from lucille.mock.jobstream.idcams import Idcams, VsamCluster
from lucille.mock.jobstream.real_data import as_ascii, find_data_file
from lucille.mock.jobstream.runner import JobOptions, JobRun, _step_run_request
from lucille.mock.jobstream.signs import sign_offsets, to_mainframe
from lucille.mock.jobstream.utilities import control_statements, sort_data


def _spec(size: int, *, signed: bool = False, numeric: bool = True, **more):
    return SimpleNamespace(
        storage_size=size,
        usage=more.get("usage", "DISPLAY"),
        category="numeric" if numeric else "alphanumeric",
        is_signed=signed,
        sign_clause=more.get("sign_clause"),
    )


# KEY X(2) | AMT S9(3) | QTY S9(2) leading | SEP S9(2) separate | PACKED | TEXT
LAYOUT = [
    _spec(2, numeric=False),
    _spec(3, signed=True),
    _spec(2, signed=True, sign_clause="LEADING"),
    _spec(3, signed=True, sign_clause="TRAILING SEPARATE"),
    _spec(2, signed=True, usage="COMP-3"),
    _spec(2, numeric=False),
]


def test_sign_offsets_are_the_overpunched_bytes_only():
    # AMT's last byte, QTY's first; not the separate sign, the packed field
    # or text.
    assert sign_offsets(LAYOUT) == ([4, 5], 14)


def test_to_mainframe_rewrites_fixed_records():
    #          KEY AMT  QTY SEP   PK    TXT
    native = b"AA12sp507-\x01\x2dp3" + (b"BB1204507+\x01\x2c00")
    assert to_mainframe(native, LAYOUT, line_sequential=False) == (
        b"AA12L}507-\x01\x2dp3BB12{D507+\x01\x2c00"
    )


def test_to_mainframe_rewrites_lines_and_leaves_a_short_one():
    lines = b"AA12sp507-\nBB1\n"
    assert to_mainframe(lines, LAYOUT, line_sequential=True) == b"AA12L}507-\nBB1\n"


def test_to_mainframe_with_no_signed_field_is_the_same_bytes():
    assert to_mainframe(b"abc", [_spec(3, numeric=False)], False) == b"abc"


def test_a_zoned_sort_key_reads_both_sign_forms():
    # -2 native, +3 mainframe, -1 mainframe, +0 mainframe
    data = b"0r" + b"0C" + b"0J" + b"0{"
    statements = control_statements(["  SORT FIELDS=(1,2,ZD,A)"])
    assert sort_data(data, statements, 2) == b"0r" + b"0J" + b"0{" + b"0C"


def test_sign_flags_reach_the_step_only_when_asked(tmp_path):
    def signs(mode: str) -> str:
        options = JobOptions(jcl=tmp_path / "J.jcl", sources=[], data=tmp_path)
        options.signs = mode
        request = _step_run_request(
            tmp_path / "P.cbl", tmp_path / "P.cut", options, "S1", (None, None)
        )
        return request.signs

    assert signs("native") == "native"
    assert signs("mainframe") == "mainframe"


# -- real data files -----------------------------------------------------------


def test_an_ebcdic_file_becomes_ascii_text_and_an_ascii_one_is_kept():
    record = "00001ALICE     0005{"
    data, converted = as_ascii((record * 3).encode("cp037"))
    assert converted and data == (record * 3).encode("ascii")
    assert as_ascii(b"00001ALICE     00050\n") == (b"00001ALICE     00050\n", False)
    assert as_ascii(b"") == (b"", False)


def test_find_data_file_takes_the_first_folder_and_ignores_case(tmp_path: Path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    (second / "prod.feed").write_text("b")
    assert find_data_file([tmp_path / "none", first, second], "PROD.FEED") == (
        second / "prod.feed"
    )
    (first / "PROD.FEED").write_text("a")
    assert find_data_file([first, second], "PROD.FEED") == first / "PROD.FEED"
    assert find_data_file([first], "PROD.OTHER") is None


_JCL = """\
//LOAD JOB 1
//SORT EXEC PGM=SORT
//SORTIN DD DSN=PROD.FEED,DISP=SHR
//SORTOUT DD DSN=PROD.SORTED,DISP=(NEW,CATLG)
//SYSIN DD *
  SORT FIELDS=(1,5,CH,A)
/*
"""


@pytest.fixture
def module(tmp_path: Path) -> Path:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "LOAD.jcl").write_text(_JCL)
    return tmp_path


def test_app_init_copies_real_data_and_says_what_it_converted(module: Path):
    data = module.parent / (module.name + "-data")
    data.mkdir()
    (data / "PROD.FEED").write_bytes("00002BOB       0001J".encode("cp037"))
    app = map_application(module, data=[data], signs="mainframe")
    feed = app.inputs[0]
    assert (feed.dataset, feed.generate) == ("PROD.FEED", "file")
    copied = module / "app" / "inputs" / "PROD.FEED"
    assert copied.read_bytes() == b"00002BOB       0001J"
    assert any("converted from EBCDIC" in n and "PROD.FEED" in n for n in app.notes)
    text = write_app_toml(app, module / "app.toml")
    assert 'signs = "mainframe"' in text and 'generate = "file"' in text
    assert load_app_toml(module / "app.toml").signs == "mainframe"


def test_a_file_already_in_the_inputs_folder_is_kept(module: Path):
    inputs = module / "app" / "inputs"
    inputs.mkdir(parents=True)
    (inputs / "PROD.FEED").write_text("mine\n")
    data = module.parent / (module.name + "-data")
    data.mkdir()
    (data / "PROD.FEED").write_text("theirs\n")
    app = map_application(module, data=[data])
    assert (inputs / "PROD.FEED").read_text() == "mine\n"
    assert app.inputs[0].generate != "file"
    assert not app.notes


def test_signs_default_to_native_and_a_wrong_value_is_refused(module: Path):
    text = write_app_toml(map_application(module), module / "app.toml")
    assert "signs =" not in text
    assert load_app_toml(module / "app.toml").signs == "native"
    (module / "app.toml").write_text(text.replace("[app]", '[app]\nsigns = "ibm"'))
    with pytest.raises(ValueError, match="signs must be one of"):
        load_app_toml(module / "app.toml")


# -- an unframed real file takes its reader's record length ---------------------


def _job_run(tmp_path: Path, data: bytes) -> JobRun:
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / "PROD.FEED").write_bytes(data)
    (tmp_path / "job.jcl").write_text("//J JOB 1\n//S EXEC PGM=IEFBR14\n")
    run = JobRun(
        JobOptions(jcl=tmp_path / "job.jcl", sources=[], data=catalog, keep=True)
    )
    run._load_inputs()
    return run


def test_an_unframed_dataset_is_read_in_its_readers_record_length(tmp_path: Path):
    run = _job_run(tmp_path, b"AAAA" + b"BBBB" + b"CCCC")
    assert run.records_of("PROD.FEED", 4) == [b"AAAA", b"BBBB", b"CCCC"]
    # It keeps that length for the next reader.
    assert run.records_of("PROD.FEED") == [b"AAAA", b"BBBB", b"CCCC"]


def test_a_length_that_does_not_divide_the_data_is_still_a_gap(tmp_path: Path):
    from lucille.mock.jobstream.utilities import UtilityGap

    run = _job_run(tmp_path, b"AAAA" + b"BBBB" + b"CC")
    with pytest.raises(UtilityGap):
        run.records_of("PROD.FEED", 4)


def test_lines_stay_lines_whatever_the_reader(tmp_path: Path):
    run = _job_run(tmp_path, b"AAAA\nBB\n")
    assert run.records_of("PROD.FEED", 4) == [b"AAAA", b"BB"]


class _Catalog:
    """A catalog that notes the length IDCAMS asks its input to be read in."""

    def __init__(self) -> None:
        self.vsam = {"PROD.KSDS": VsamCluster("KSDS", 4, 0, 2)}
        self.input_lrecl: int | None = None
        self.asked: list[int | None] = []
        self.stored: list[bytes] = []

    def exists(self, dataset: str) -> bool:
        return True

    def read_records(self, dataset: str) -> list[bytes]:
        if dataset == "PROD.KSDS":
            return []
        self.asked.append(self.input_lrecl)
        return [b"01AA", b"02BB"]

    def dd_records(self, ddname: str) -> tuple[str, list[bytes]]:
        return "PROD.FEED", self.read_records("PROD.FEED")

    def dd_dataset(self, ddname: str) -> str:
        return "PROD.KSDS"

    def store(self, dataset: str, records: list[bytes], cluster: VsamCluster) -> None:
        self.stored = list(records)


def test_repro_reads_its_input_in_the_target_clusters_record_length():
    catalog = _Catalog()
    code = Idcams(catalog).run(["  REPRO INFILE(IN) OUTFILE(OUT)"])  # type: ignore[arg-type]
    assert code == 0
    assert catalog.asked == [4]
    assert catalog.input_lrecl is None  # only while the input is read
    assert catalog.stored == [b"01AA", b"02BB"]
