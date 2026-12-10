"""Tests for cross-job dataset lineage (lucille.jcl.lineage) and `lu jcl analyze DIR`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.jcl import (
    InlineProcedureLoader,
    build_lineage,
    explode_job,
    load_job_stream,
    parse_jcl,
    scratch_dds,
)
from lucille.jcl.cli import main
from lucille.jcl.lineage import _first_line, dataset_key, library_of
from lucille.jcl.program_profiles.idcams import idcams_dataset_uses

EXTRACT = """\
//EXTRACT  JOB (ACCT),'PGMR'
//S1       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=EXT.MASTER,DISP=SHR
//SYSUT2   DD DSN=PROD.RAW,DISP=(NEW,CATLG,DELETE),
//            SPACE=(TRK,(1,1))
//S2       EXEC PGM=IEBGENER
//SYSUT1   DD DSN=*.S1.SYSUT2,DISP=SHR
//SYSUT2   DD DSN=PROD.HIST(+1),DISP=(NEW,CATLG)
//TEMP     DD DSN=&&WORK,DISP=(NEW,PASS)
"""

SUMMARY = """\
//SUMMARY  JOB (ACCT),'PGMR'
//MYPROC   PROC HLQ=PROD
//PS1      EXEC PGM=SORT
//SORTIN   DD DSN=&HLQ..RAW,DISP=SHR
//SORTIN2  DD DSN=&HLQ..HIST(0),DISP=SHR
//SORTOUT  DD DSN=&HLQ..SUMMARY,DISP=(NEW,CATLG)
//         PEND
//S1       EXEC MYPROC
"""

REPORT = """\
//REPORT   JOB (ACCT),'PGMR'
//S1       EXEC PGM=REPORTER
//IN       DD DSN=PROD.SUMMARY,DISP=SHR
//LIB      DD DSN=PROD.PARMLIB(RPT),DISP=SHR
//OUT      DD SYSOUT=*
//NULL     DD DSN=NULLFILE
"""

PROC_MEMBER = """\
//LIBPROC  PROC
//P1       EXEC PGM=IEFBR14
"""

MISSING_PROC = """\
//BROKEN   JOB (ACCT),'PGMR'
//S1       EXEC NOSUCHPR
//S1.DD1   DD DSN=PROD.OVERRIDE,DISP=(NEW,CATLG)
"""


@pytest.fixture
def library(tmp_path: Path) -> Path:
    (tmp_path / "extract.jcl").write_text(EXTRACT)
    (tmp_path / "summary.jcl").write_text(SUMMARY)
    (tmp_path / "report.jcl").write_text(REPORT)
    (tmp_path / "libproc.jcl").write_text(PROC_MEMBER)
    (tmp_path / "readme.txt").write_text("not jcl at all\n")
    (tmp_path / ".hidden.jcl").write_text(EXTRACT)
    (tmp_path / "sub").mkdir()
    return tmp_path


@pytest.mark.unit
class TestDatasetKey:
    @pytest.mark.parametrize(
        ("coded", "key"),
        [
            ("prod.raw", "PROD.RAW"),
            ("PROD.LIB(MEM)", "PROD.LIB(MEM)"),
            ("prod.lib(mem)", "PROD.LIB(MEM)"),
            ("G.H(-1)", "G.H"),
            ("G.H(+1)", "G.H"),
            ("G.H(0)", "G.H"),
            (" A.B ", "A.B"),
        ],
    )
    def test_key(self, coded, key):
        assert dataset_key(coded) == key


@pytest.mark.unit
class TestLoadJobStream:
    def test_classifies_files(self, library):
        stream = load_job_stream(library)
        assert list(stream.jobs) == ["extract.jcl", "report.jcl", "summary.jcl"]
        assert stream.procedures == ["libproc.jcl"]
        assert list(stream.errors) == ["readme.txt"]
        assert "\n" not in stream.errors["readme.txt"]
        assert stream.warnings == {}

    def test_jobs_are_exploded(self, library):
        job = load_job_stream(library).jobs["summary.jcl"]
        assert [s.name for s in job.steps] == ["S1.PS1"]

    def test_explode_false_keeps_proc_calls(self, library):
        job = load_job_stream(library, explode=False).jobs["summary.jcl"]
        assert job.steps[0].procedure == "MYPROC"

    def test_glob_pattern_and_recursion(self, library):
        (library / "sub" / "deep.jcl").write_text(REPORT.replace("REPORT ", "DEEP   "))
        assert list(load_job_stream(library, "*.txt").jobs) == []
        assert "sub/deep.jcl" in load_job_stream(library, "**/*.jcl").jobs

    def test_failed_explosion_is_a_warning(self, tmp_path):
        (tmp_path / "broken.jcl").write_text(MISSING_PROC)
        stream = load_job_stream(tmp_path)
        assert "broken.jcl" in stream.jobs
        assert stream.warnings["broken.jcl"].startswith("not exploded: ")
        # the unexploded job's PROC-step override still counts
        lineage = stream.lineage()
        assert lineage.datasets["PROD.OVERRIDE"].writer_jobs == ["broken.jcl"]

    def test_not_a_directory(self, tmp_path):
        f = tmp_path / "x.jcl"
        f.write_text(REPORT)
        with pytest.raises(NotADirectoryError):
            load_job_stream(f)

    def test_error_message_is_one_bounded_line(self):
        assert _first_line("a\nb") == "a"
        assert _first_line("") == ""
        cut = _first_line("x" * 500)
        assert len(cut) == 200
        assert cut.endswith("...")


@pytest.mark.unit
class TestBuildLineage:
    @pytest.fixture
    def report(self, library):
        return load_job_stream(library).lineage()

    def test_dependencies(self, report):
        edges = {(d.producer, d.consumer): d.datasets for d in report.dependencies}
        assert edges == {
            ("extract.jcl", "summary.jcl"): ("PROD.HIST", "PROD.RAW"),
            ("summary.jcl", "report.jcl"): ("PROD.SUMMARY",),
        }

    def test_run_order(self, report):
        assert report.run_order == ["extract.jcl", "summary.jcl", "report.jcl"]
        assert report.cycles == []

    def test_external_inputs_and_final_outputs(self, report):
        assert report.external_inputs == ["EXT.MASTER", "PROD.PARMLIB(RPT)"]
        assert report.final_outputs == []

    def test_uses_record_where_and_how(self, report):
        raw = report.datasets["PROD.RAW"]
        assert raw.writer_jobs == ["extract.jcl"]
        # the backward reference DSN=*.S1.SYSUT2 is a read of PROD.RAW too
        assert [(u.job, u.step, u.dd) for u in raw.readers] == [
            ("extract.jcl", "S2", "SYSUT1"),
            ("summary.jcl", "S1.PS1", "SORTIN"),
        ]
        (writer,) = raw.writers
        assert writer.disp == "NEW"
        assert writer.line_number == 4
        hist = report.datasets["PROD.HIST"]
        assert [u.dataset for u in hist.writers + hist.readers] == [
            "PROD.HIST(+1)",
            "PROD.HIST(0)",
        ]

    def test_temporary_sysout_and_nullfile_are_left_out(self, report):
        assert not any(k.startswith("&&") for k in report.datasets)
        assert "NULLFILE" not in report.datasets

    def test_delete_is_a_read_and_scratch_is_ignored(self):
        creator = parse_jcl(
            "//A JOB\n//S EXEC PGM=X\n//O DD DSN=D.ONE,DISP=(NEW,CATLG)\n"
        )
        cleaner = parse_jcl(
            "//B JOB\n//S EXEC PGM=IEFBR14\n//D DD DSN=D.ONE,DISP=(MOD,DELETE)\n"
            "//W DD DSN=D.WORK,DISP=(NEW,DELETE)\n"
        )
        report = build_lineage({"B": cleaner, "A": creator})
        assert report.datasets["D.ONE"].writer_jobs == ["A"]
        assert report.datasets["D.ONE"].reader_jobs == ["B"]
        assert report.run_order == ["A", "B"]
        assert "D.WORK" not in report.datasets

    def test_job_internal_pass_then_delete_is_not_external_input_or_cycle(self):
        job_a = parse_jcl(
            "//A JOB\n"
            "//S1 EXEC PGM=X\n//O DD DSN=WORK.TMP,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=Y\n//I DD DSN=WORK.TMP,DISP=(OLD,DELETE)\n"
        )
        job_b = parse_jcl(
            "//B JOB\n"
            "//S1 EXEC PGM=X\n//O DD DSN=WORK.TMP,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=Y\n//I DD DSN=WORK.TMP,DISP=(OLD,DELETE)\n"
        )
        single = build_lineage({"A": job_a})
        assert single.external_inputs == []
        assert "WORK.TMP" not in single.datasets

        both = build_lineage({"A": job_a, "B": job_b})
        assert both.external_inputs == []
        assert both.dependencies == []
        assert both.cycles == []
        assert both.run_order == ["A", "B"]
        assert "WORK.TMP" not in both.datasets

    def test_job_internal_pass_then_shr_unkept_is_not_external_input(self):
        job = parse_jcl(
            "//A JOB\n"
            "//S1 EXEC PGM=X\n//O DD DSN=WORK.TMP,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=Y\n//I DD DSN=WORK.TMP,DISP=SHR\n"
        )
        report = build_lineage({"A": job})
        assert report.external_inputs == []
        assert "WORK.TMP" not in report.datasets

    def test_scratch_in_then_does_not_mask_else_reader(self):
        producer = parse_jcl(
            "//PROD JOB\n//S1 EXEC PGM=X\n//O DD DSN=APP.DATA,DISP=(NEW,CATLG)\n"
        )
        consumer = parse_jcl(
            "//CONS JOB\n"
            "//S0 EXEC PGM=CHK\n"
            "// IF (S0.RC = 0) THEN\n"
            "//S1 EXEC PGM=MK\n"
            "//O DD DSN=APP.DATA,DISP=(NEW,PASS)\n"
            "// ELSE\n"
            "//S2 EXEC PGM=RD\n"
            "//I DD DSN=APP.DATA,DISP=SHR\n"
            "// ENDIF\n"
        )
        solo = build_lineage({"CONS": consumer})
        assert solo.external_inputs == ["APP.DATA"]
        assert [(u.step, u.dd) for u in solo.datasets["APP.DATA"].readers] == [
            ("S2", "I")
        ]
        assert [(dd.name, dd.dataset_name) for dd in scratch_dds(consumer)] == [
            ("O", "APP.DATA")
        ]

        both = build_lineage({"CONS": consumer, "PROD": producer})
        assert [(d.producer, d.consumer, d.datasets) for d in both.dependencies] == [
            ("PROD", "CONS", ("APP.DATA",))
        ]
        assert both.run_order == ["PROD", "CONS"]

    def test_scratch_pass_then_delete_within_same_if_branch_stays_scratch(self):
        job = parse_jcl(
            "//A JOB\n"
            "//S0 EXEC PGM=CHK\n"
            "// IF (S0.RC = 0) THEN\n"
            "//S1 EXEC PGM=MK\n"
            "//O DD DSN=WORK.TMP,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=CLN\n"
            "//I DD DSN=WORK.TMP,DISP=(OLD,DELETE)\n"
            "// ENDIF\n"
        )
        report = build_lineage({"A": job})
        assert report.external_inputs == []
        assert "WORK.TMP" not in report.datasets
        assert [(dd.name, dd.dataset_name) for dd in scratch_dds(job)] == [
            ("O", "WORK.TMP"),
            ("I", "WORK.TMP"),
        ]

    def test_scratch_complete_if_else_join_covers_post_endif_delete(self):
        producer = parse_jcl(
            "//PROD JOB\n//S1 EXEC PGM=X\n//O DD DSN=WORK.TMP,DISP=(NEW,CATLG)\n"
        )
        consumer = parse_jcl(
            "//A JOB\n"
            "//S0 EXEC PGM=CHK\n"
            "// IF (S0.RC = 0) THEN\n"
            "//S1 EXEC PGM=MK1\n"
            "//O1 DD DSN=WORK.TMP,DISP=(NEW,PASS)\n"
            "// ELSE\n"
            "//S2 EXEC PGM=MK2\n"
            "//O2 DD DSN=WORK.TMP,DISP=(NEW,PASS)\n"
            "// ENDIF\n"
            "//S3 EXEC PGM=CLN\n"
            "//I DD DSN=WORK.TMP,DISP=(OLD,DELETE)\n"
        )
        report = build_lineage({"A": consumer})
        assert report.external_inputs == []
        assert "WORK.TMP" not in report.datasets
        assert [(dd.name, dd.dataset_name) for dd in scratch_dds(consumer)] == [
            ("O1", "WORK.TMP"),
            ("O2", "WORK.TMP"),
            ("I", "WORK.TMP"),
        ]

        both = build_lineage({"A": consumer, "PROD": producer})
        assert both.dependencies == []

    def test_scratch_partial_if_branch_does_not_cover_post_endif_delete(self):
        producer = parse_jcl(
            "//PROD JOB\n//S1 EXEC PGM=X\n//O DD DSN=WORK.TMP,DISP=(NEW,CATLG)\n"
        )
        consumer = parse_jcl(
            "//A JOB\n"
            "//S0 EXEC PGM=CHK\n"
            "// IF (S0.RC = 0) THEN\n"
            "//S1 EXEC PGM=MK1\n"
            "//O1 DD DSN=WORK.TMP,DISP=(NEW,PASS)\n"
            "// ELSE\n"
            "//S2 EXEC PGM=NOOP\n"
            "// ENDIF\n"
            "//S3 EXEC PGM=CLN\n"
            "//I DD DSN=WORK.TMP,DISP=(OLD,DELETE)\n"
        )
        report = build_lineage({"A": consumer})
        assert report.external_inputs == ["WORK.TMP"]
        assert [(u.step, u.dd) for u in report.datasets["WORK.TMP"].readers] == [
            ("S3", "I")
        ]
        assert [(dd.name, dd.dataset_name) for dd in scratch_dds(consumer)] == [
            ("O1", "WORK.TMP")
        ]

        both = build_lineage({"A": consumer, "PROD": producer})
        assert [(d.producer, d.consumer, d.datasets) for d in both.dependencies] == [
            ("PROD", "A", ("WORK.TMP",))
        ]

    @pytest.mark.parametrize(
        "disp",
        [
            "",
            ",DISP=NEW",
            ",DISP=(NEW,DELETE)",
            ",DISP=(NEW,,DELETE)",
            ",DISP=(NEW,,CATLG)",
            ",DISP=(NEW,PASS)",
            ",DISP=(NEW,PASS,CATLG)",
        ],
    )
    def test_scratch_new_is_not_a_write_issue_442(self, disp):
        # z/OS deletes a NEW dataset at step end unless its normal
        # disposition keeps it, and an unkept passed one at job end.
        writer = parse_jcl(
            f"//A JOB\n//S EXEC PGM=X\n//O DD DSN=WORK.F1{disp},SPACE=(TRK,1)\n"
        )
        reader = parse_jcl("//B JOB\n//S EXEC PGM=Y\n//I DD DSN=WORK.F1,DISP=SHR\n")
        report = build_lineage({"A": writer, "B": reader})
        assert report.dependencies == []
        assert report.external_inputs == ["WORK.F1"]
        assert report.datasets["WORK.F1"].writer_jobs == []

    @pytest.mark.parametrize("later", ["(OLD,CATLG)", "(OLD,KEEP)", "(MOD,CATLG)"])
    def test_passed_dataset_kept_later_is_a_write_issue_442(self, later):
        writer = parse_jcl(
            "//A JOB\n//S1 EXEC PGM=X\n//O DD DSN=WORK.F1,DISP=(NEW,PASS)\n"
            f"//S2 EXEC PGM=Z\n//K DD DSN=WORK.F1,DISP={later}\n"
        )
        reader = parse_jcl("//B JOB\n//S EXEC PGM=Y\n//I DD DSN=WORK.F1,DISP=SHR\n")
        report = build_lineage({"B": reader, "A": writer})
        assert [(d.producer, d.consumer) for d in report.dependencies] == [("A", "B")]
        assert report.run_order == ["A", "B"]
        assert report.external_inputs == []
        passed = report.datasets["WORK.F1"].writers[0]
        assert (passed.step, passed.dd, passed.disp) == ("S1", "O", "NEW")

    def test_passed_dataset_kept_through_a_pass_chain_issue_442(self):
        writer = parse_jcl(
            "//A JOB\n//S1 EXEC PGM=X\n//O DD DSN=WORK.F1,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=Y\n//P DD DSN=WORK.F1,DISP=(OLD,PASS)\n"
            "//S3 EXEC PGM=Z\n//K DD DSN=WORK.F1,DISP=(OLD,CATLG)\n"
        )
        reader = parse_jcl("//B JOB\n//S EXEC PGM=Y\n//I DD DSN=WORK.F1,DISP=SHR\n")
        report = build_lineage({"A": writer, "B": reader})
        assert [(d.producer, d.consumer) for d in report.dependencies] == [("A", "B")]

    @pytest.mark.parametrize(
        "later", ["(OLD,PASS)", "(OLD,DELETE)", "(OLD,PASS,CATLG)"]
    )
    def test_passed_dataset_not_kept_later_is_scratch_issue_442(self, later):
        # A later PASS hands it on again, a DELETE scratches it, and an
        # abnormal CATLG only applies if the step abends.
        writer = parse_jcl(
            "//A JOB\n//S1 EXEC PGM=X\n//O DD DSN=WORK.F1,DISP=(NEW,PASS)\n"
            f"//S2 EXEC PGM=Z\n//P DD DSN=WORK.F1,DISP={later}\n"
        )
        reader = parse_jcl("//B JOB\n//S EXEC PGM=Y\n//I DD DSN=WORK.F1,DISP=SHR\n")
        report = build_lineage({"A": writer, "B": reader})
        assert report.datasets["WORK.F1"].writer_jobs == []
        assert report.external_inputs == ["WORK.F1"]

    def test_keep_of_another_dataset_does_not_keep_a_passed_one_issue_442(self):
        writer = parse_jcl(
            "//A JOB\n//S1 EXEC PGM=X\n//O DD DSN=WORK.F1,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=Z\n//K DD DSN=WORK.F2,DISP=(OLD,KEEP)\n"
        )
        reader = parse_jcl("//B JOB\n//S EXEC PGM=Y\n//I DD DSN=WORK.F1,DISP=SHR\n")
        report = build_lineage({"A": writer, "B": reader})
        assert report.dependencies == []

    def test_mod_and_cataloged_new_still_write_issue_442(self):
        writer = parse_jcl(
            "//A JOB\n//S EXEC PGM=X\n//O1 DD DSN=D.ONE,DISP=(NEW,CATLG)\n"
            "//O2 DD DSN=D.TWO,DISP=(NEW,KEEP)\n//O3 DD DSN=D.THREE,DISP=MOD\n"
            "//O4 DD DSN=D.FOUR,DISP=(,CATLG)\n"
        )
        report = build_lineage({"A": writer})
        assert report.final_outputs == ["D.FOUR", "D.ONE", "D.THREE", "D.TWO"]

    def test_issue_442_repro(self, tmp_path):
        (tmp_path / "JOBA.jcl").write_text(
            "//JOBA JOB (ACCT),'X'\n//S1 EXEC PGM=WRITER\n"
            "//OUT1 DD DSN=WORK.F1,DISP=NEW,SPACE=(TRK,1)\n"
            "//OUT2 DD DSN=WORK.F2,DISP=(NEW,PASS),SPACE=(TRK,1)\n"
            "//OUT3 DD DSN=WORK.F3,SPACE=(TRK,1)\n"
            "//OUT4 DD DSN=WORK.F4,DISP=(NEW,,DELETE),SPACE=(TRK,1)\n"
        )
        (tmp_path / "JOBB.jcl").write_text(
            "//JOBB JOB (ACCT),'X'\n//S1 EXEC PGM=READER\n"
            "//IN1 DD DSN=WORK.F1,DISP=SHR\n//IN2 DD DSN=WORK.F2,DISP=SHR\n"
            "//IN3 DD DSN=WORK.F3,DISP=SHR\n//IN4 DD DSN=WORK.F4,DISP=SHR\n"
        )
        report = load_job_stream(tmp_path).lineage()
        assert report.dependencies == []
        assert report.external_inputs == ["WORK.F1", "WORK.F2", "WORK.F3", "WORK.F4"]
        assert report.run_order == ["JOBA.jcl", "JOBB.jcl"]

    def test_cycle(self):
        a = parse_jcl(
            "//A JOB\n//S EXEC PGM=X\n//I DD DSN=D.TWO,DISP=SHR\n"
            "//O DD DSN=D.ONE,DISP=(NEW,CATLG)\n"
        )
        b = parse_jcl(
            "//B JOB\n//S EXEC PGM=X\n//I DD DSN=D.ONE,DISP=SHR\n"
            "//O DD DSN=D.TWO,DISP=(MOD,CATLG)\n"
        )
        c = parse_jcl("//C JOB\n//S EXEC PGM=X\n//I DD DSN=D.TWO,DISP=OLD\n")
        report = build_lineage({"A": a, "B": b, "C": c})
        # C only waits behind the A/B cycle: ordered, and listed as blocked
        assert report.run_order == ["C"]
        assert report.cycles == ["A", "B"]
        assert report.blocked == ["C"]

    def test_to_dict_is_json(self, report):
        doc = report.to_dict()
        assert json.loads(json.dumps(doc)) == doc
        assert doc["run_order"] == report.run_order
        assert doc["dependencies"][0] == {
            "producer": "extract.jcl",
            "consumer": "summary.jcl",
            "datasets": ["PROD.HIST", "PROD.RAW"],
        }

    def test_to_dot(self, report):
        dot = report.to_dot()
        assert dot.startswith("digraph lineage {\n")
        assert '"extract.jcl" -> "summary.jcl" [label="PROD.HIST\\nPROD.RAW"];' in dot
        assert dot.endswith("}\n")

    def test_to_dot_escapes_quotes(self):
        job = parse_jcl("//A JOB\n//S EXEC PGM=X\n")
        assert '"a\\"b"' in build_lineage({'a"b': job}).to_dot()

    def test_to_mermaid(self, report):
        mermaid = report.to_mermaid()
        assert mermaid.startswith("flowchart LR\n")
        assert '  j0["extract.jcl"]' in mermaid
        assert '  j0 -->|"PROD.HIST<br>PROD.RAW"| j2' in mermaid


@pytest.mark.unit
class TestCLI:
    def test_text_report(self, library, capsys):
        # readme.txt does not parse: the lineage is printed, exit 1 (FINDINGS).
        assert main([str(library)]) == 1
        out = capsys.readouterr().out
        assert "Run order: extract.jcl -> summary.jcl -> report.jcl" in out
        assert "  summary.jcl -> report.jcl: PROD.SUMMARY" in out
        assert "PROC members (used to explode the jobs): libproc.jcl" in out
        assert "Not parsed: readme.txt:" in out
        assert "External inputs" in out

    def test_json(self, library, capsys):
        assert main([str(library), "lineage", "--json"]) == 1
        doc = json.loads(capsys.readouterr().out)
        assert doc["job_names"]["summary.jcl"] == "SUMMARY"
        assert doc["jobs"] == ["extract.jcl", "report.jcl", "summary.jcl"]
        assert doc["run_order"] == ["extract.jcl", "summary.jcl", "report.jcl"]

    @pytest.mark.parametrize("fmt", ["dot", "mermaid"])
    def test_graph_formats(self, library, capsys, fmt):
        assert main([str(library), "lineage", fmt]) == 1
        captured = capsys.readouterr()
        assert captured.out.startswith("digraph" if fmt == "dot" else "flowchart")
        assert "not parsed: readme.txt:" in captured.err

    def test_glob_flag(self, library, capsys):
        assert main([str(library), "--glob", "report.jcl"]) == 0
        assert "Jobs: 1" in capsys.readouterr().out

    def test_no_dependencies_and_cycle_text(self, tmp_path, capsys):
        (tmp_path / "a.jcl").write_text(
            "//A JOB\n//S EXEC PGM=X\n//I DD DSN=D.TWO,DISP=SHR\n"
            "//O DD DSN=D.ONE,DISP=(NEW,CATLG)\n"
        )
        (tmp_path / "b.jcl").write_text(
            "//B JOB\n//S EXEC PGM=X\n//I DD DSN=D.ONE,DISP=SHR\n"
            "//O DD DSN=D.TWO,DISP=(NEW,CATLG)\n"
        )
        (tmp_path / "c.jcl").write_text("//C JOB\n//S EXEC PGM=X\n")
        assert main([str(tmp_path), "--glob", "c.jcl"]) == 0
        out = capsys.readouterr().out
        assert "Run order: c.jcl" in out
        assert "  (none)" in out
        assert main([str(tmp_path)]) == 0
        out = capsys.readouterr().out
        assert "Not orderable (dependency cycle): a.jcl, b.jcl" in out

    def test_unknown_format(self, library, capsys):
        assert main([str(library), "lineage", "png"]) == 2
        assert "unknown lineage format" in capsys.readouterr().err

    def test_job_query_on_directory(self, library, capsys):
        assert main([str(library), "steps"]) == 2
        assert "only 'lineage'" in capsys.readouterr().err

    def test_directory_without_jobs(self, tmp_path, capsys):
        (tmp_path / "junk.txt").write_text("nope\n")
        assert main([str(tmp_path)]) == 2
        err = capsys.readouterr().err
        assert err.startswith("lu jcl: error: no JCL jobs found")
        assert "junk.txt" in err


# --- PDS members (issue #145) ----------------------------------------------

COMPILE = """\
//{name}  JOB (ACCT),'PGMR'
//PRECOMP  EXEC PGM=DSNHPC
//DBRMLIB  DD DSN=BANK.DBRMLIB({prog}),DISP=(NEW,CATLG)
//BIND     EXEC PGM=IKJEFT01
//DBRMLIB  DD DSN=BANK.DBRMLIB,DISP=SHR
"""


def _job(text: str):
    return parse_jcl(text)


@pytest.mark.unit
class TestPdsMembers:
    def test_library_of(self):
        assert library_of("P.L(M)") == "P.L"
        assert library_of("P.L") == "P.L"

    def test_compile_jobs_sharing_a_library_do_not_form_a_cycle(self):
        jobs = {
            f"{n}.jcl": _job(COMPILE.format(name=n.ljust(8), prog=p))
            for n, p in (("JOBA", "PROGA"), ("JOBB", "PROGB"))
        }
        report = build_lineage(jobs)
        assert report.dependencies == []
        assert report.cycles == []
        assert report.run_order == ["JOBA.jcl", "JOBB.jcl"]

    def test_library_reader_that_writes_no_member_still_depends(self):
        compile_job = _job(COMPILE.format(name="JOBA    ", prog="PROGA"))
        runner = _job(
            "//RUN JOB\n//S EXEC PGM=X\n//STEPLIB DD DSN=BANK.DBRMLIB,DISP=SHR\n"
        )
        report = build_lineage({"a": compile_job, "run": runner})
        assert [(d.producer, d.consumer, d.datasets) for d in report.dependencies] == [
            ("a", "run", ("BANK.DBRMLIB(PROGA)",))
        ]

    def test_member_write_feeds_only_that_member(self):
        writer = _job("//W JOB\n//S EXEC PGM=X\n//O DD DSN=P.L(M1),DISP=(NEW,CATLG)\n")
        reader1 = _job("//R1 JOB\n//S EXEC PGM=X\n//I DD DSN=P.L(M1),DISP=SHR\n")
        reader2 = _job("//R2 JOB\n//S EXEC PGM=X\n//I DD DSN=P.L(M2),DISP=SHR\n")
        report = build_lineage({"w": writer, "r1": reader1, "r2": reader2})
        assert [(d.producer, d.consumer, d.datasets) for d in report.dependencies] == [
            ("w", "r1", ("P.L(M1)",))
        ]
        assert report.external_inputs == ["P.L(M2)"]
        assert report.final_outputs == []
        assert report.cycles == []

    def test_whole_library_write_feeds_member_reads(self):
        writer = _job("//W JOB\n//S EXEC PGM=X\n//O DD DSN=P.L,DISP=(NEW,CATLG)\n")
        reader = _job("//R JOB\n//S EXEC PGM=X\n//I DD DSN=P.L(M2),DISP=SHR\n")
        report = build_lineage({"w": writer, "r": reader})
        assert [(d.producer, d.consumer, d.datasets) for d in report.dependencies] == [
            ("w", "r", ("P.L(M2)",))
        ]
        assert report.external_inputs == []
        assert report.final_outputs == []

    def test_member_write_feeds_whole_library_read(self):
        writer = _job("//W JOB\n//S EXEC PGM=X\n//O DD DSN=P.L(M1),DISP=(NEW,CATLG)\n")
        reader = _job("//R JOB\n//S EXEC PGM=X\n//STEPLIB DD DSN=P.L,DISP=SHR\n")
        report = build_lineage({"w": writer, "r": reader})
        assert [(d.producer, d.consumer) for d in report.dependencies] == [("w", "r")]
        assert report.run_order == ["w", "r"]

    def test_independent_member_compiles_are_ordered(self):
        # Each job writes and then reads back only its own member.
        text = (
            "//{n} JOB\n//S1 EXEC PGM=X\n"
            "//O DD DSN=BANK.LOAD({n}),DISP=(NEW,CATLG)\n"
            "//S2 EXEC PGM=Y\n//I DD DSN=BANK.LOAD({n}),DISP=SHR\n"
        )
        jobs = {n: _job(text.format(n=n)) for n in ("JA", "JB", "JC")}
        report = build_lineage(jobs)
        assert report.dependencies == []
        assert report.cycles == []
        assert report.run_order == ["JA", "JB", "JC"]


# --- PROC members in the directory (issue #144) ------------------------------

CALLER = """\
//CALLER   JOB (ACCT),'PGMR'
//S1       EXEC COMPILE,PROG=PAY
"""

COMPILE_PROC = """\
//COMPILE  PROC PROG=X
//C        EXEC PGM=IGYCRCTL
//SYSLIN   DD DSN=BANK.OBJ(&PROG),DISP=(NEW,CATLG)
"""

READER = """\
//READER   JOB (ACCT),'PGMR'
//S1       EXEC PGM=IEWL
//OBJ      DD DSN=BANK.OBJ(PAY),DISP=SHR
"""


@pytest.mark.unit
class TestDirectoryProcMembers:
    def test_member_without_a_proc_statement(self, tmp_path):
        # #147: the PROC statement is optional in a cataloged procedure.
        (tmp_path / "PB.prc").write_text(
            "//S1       EXEC PGM=W\n//O        DD DSN=OUT.Q,DISP=(NEW,CATLG)\n"
        )
        (tmp_path / "JE.jcl").write_text("//JE       JOB (A),'X'\n//R        EXEC PB\n")
        (tmp_path / "JF.jcl").write_text(
            "//JF       JOB (A),'X'\n//S        EXEC PGM=R\n"
            "//I        DD DSN=OUT.Q,DISP=SHR\n"
        )
        stream = load_job_stream(tmp_path)
        assert stream.errors == {}
        assert stream.warnings == {}
        assert stream.procedures == ["PB.prc"]
        assert [s.name for s in stream.jobs["JE.jcl"].steps] == ["R.S1"]
        lineage = build_lineage(stream.jobs)
        assert ("JE.jcl", "JF.jcl") in {
            (d.producer, d.consumer) for d in lineage.dependencies
        }

    def test_job_less_garbage_is_still_not_parsed(self, tmp_path):
        (tmp_path / "X.jcl").write_text("//O        DD DSN=OUT.Q,DISP=SHR\n")
        stream = load_job_stream(tmp_path)
        assert stream.procedures == []
        assert "X.jcl" in stream.errors

    @pytest.mark.parametrize("member", ["compile.prc", "COMPILE.proc", "COMPILE"])
    def test_jobs_are_exploded_with_directory_members(self, tmp_path, member):
        (tmp_path / "caller.jcl").write_text(CALLER)
        (tmp_path / "reader.jcl").write_text(READER)
        (tmp_path / member).write_text(COMPILE_PROC)
        stream = load_job_stream(tmp_path)
        assert stream.procedures == [member]
        assert stream.warnings == {}
        assert [s.name for s in stream.jobs["caller.jcl"].steps] == ["S1.C"]
        report = stream.lineage()
        assert [(d.producer, d.consumer) for d in report.dependencies] == [
            ("caller.jcl", "reader.jcl")
        ]

    def test_member_found_by_member_name_not_proc_label(self, tmp_path):
        (tmp_path / "caller.jcl").write_text(CALLER)
        (tmp_path / "compile.prc").write_text(
            COMPILE_PROC.replace("//COMPILE  PROC", "//OTHER    PROC")
        )
        stream = load_job_stream(tmp_path)
        assert stream.warnings == {}
        assert [s.name for s in stream.jobs["caller.jcl"].steps] == ["S1.C"]

    def test_in_stream_proc_wins_over_member(self, tmp_path):
        inline = (
            "//CALLER   JOB (ACCT),'PGMR'\n"
            "//COMPILE  PROC\n//INL      EXEC PGM=IEFBR14\n//         PEND\n"
            "//S1       EXEC COMPILE\n"
        )
        (tmp_path / "caller.jcl").write_text(inline)
        (tmp_path / "compile.prc").write_text(COMPILE_PROC)
        job = load_job_stream(tmp_path).jobs["caller.jcl"]
        assert [s.name for s in job.steps] == ["S1.INL"]


@pytest.mark.unit
class TestIdcamsLineage:
    _PRODUCER = (
        "//ACCTFILE JOB 1\n"
        "//DEF EXEC PGM=IDCAMS\n"
        "//SYSIN DD *\n"
        "  DEFINE CLUSTER (NAME(AWS.ACCT.KSDS) -\n"
        "         KEYS(11 0)) -\n"
        "         DATA (NAME(AWS.ACCT.KSDS.DATA))\n"
        "/*\n"
        "//LOAD EXEC PGM=IDCAMS\n"
        "//ACCTREC DD DSN=AWS.ACCT.PS,DISP=SHR\n"
        "//ACCTVSAM DD DSN=AWS.ACCT.KSDS2,DISP=SHR\n"
        "//SYSIN DD *\n"
        "  REPRO INFILE(ACCTREC) OUTFILE(ACCTVSAM)\n"
        "  REPRO INDATASET(AWS.OTHER.IN) OUTDATASET('AWS.OTHER.OUT')\n"
        "/*\n"
    )

    def _report(self, consumer_dsn: str):
        consumer = parse_jcl(
            f"//READ JOB 1\n//S1 EXEC PGM=X\n//F DD DSN={consumer_dsn},DISP=SHR\n"
        )
        return build_lineage({"ACCTFILE": parse_jcl(self._PRODUCER), "READ": consumer})

    @pytest.mark.parametrize(
        "dsn", ["AWS.ACCT.KSDS", "AWS.ACCT.KSDS2", "AWS.OTHER.OUT"]
    )
    def test_define_and_repro_targets_are_written(self, dsn):
        report = self._report(dsn)
        assert [(d.producer, d.consumer) for d in report.dependencies] == [
            ("ACCTFILE", "READ")
        ]
        assert dsn not in report.external_inputs

    def test_repro_sources_are_read(self):
        report = self._report("AWS.ACCT.KSDS")
        assert "AWS.ACCT.PS" in report.external_inputs
        assert "AWS.OTHER.IN" in report.external_inputs
        # The DISP=SHR DD REPRO loads is a write, not also a read.
        assert report.datasets["AWS.ACCT.KSDS2"].readers == []


@pytest.mark.unit
class TestLineageProcRecreate:
    """#189: a delete then a PROC-step recreate is not a deleter job."""

    def test_no_cycle_when_recreate_comes_from_inline_proc(self, tmp_path):
        from lucille.jcl.lineage import build_lineage, load_job_stream

        (tmp_path / "JOBA.jcl").write_text(
            "//JOBA     JOB 1,CLASS=A\n"
            "//MKFILE   PROC\n"
            "//CREATE   EXEC PGM=IEBGENER\n"
            "//SYSUT1   DD DSN=IN.DATA,DISP=SHR\n"
            "//SYSUT2   DD DSN=PROD.MASTER,DISP=(NEW,CATLG,DELETE),\n"
            "//            SPACE=(CYL,(1,1))\n"
            "//         PEND\n"
            "//DEL      EXEC PGM=IEFBR14\n"
            "//DD1      DD DSN=PROD.MASTER,DISP=(MOD,DELETE),SPACE=(TRK,0)\n"
            "//RUN      EXEC MKFILE\n"
        )
        (tmp_path / "JOBB.jcl").write_text(
            "//JOBB     JOB 1,CLASS=A\n"
            "//S1       EXEC PGM=REPORT\n"
            "//IN       DD DSN=PROD.MASTER,DISP=SHR\n"
        )
        lineage = build_lineage(load_job_stream(tmp_path).jobs).to_dict()
        assert lineage["cycles"] == []
        assert lineage["run_order"] == ["JOBA.jcl", "JOBB.jcl"]


def _job_2(name: str, dd: str) -> object:
    return parse_jcl(f"//{name} JOB 1\n//S1 EXEC PGM=X\n{dd}\n")


PRODUCER = "//OUT DD DSN=PROD.EXTRACT,DISP=(NEW,CATLG),UNIT=SYSDA"

DELETER = "//IN DD DSN=PROD.EXTRACT,DISP=(OLD,DELETE)"

READER_2 = "//IN DD DSN=PROD.EXTRACT,DISP=SHR"


@pytest.mark.unit
class TestDeleteAfterReadersIssues179_180:
    def test_deleter_follows_other_reader(self) -> None:
        report = build_lineage(
            {
                "JA": _job_2("JA", PRODUCER),
                "JB": _job_2("JB", DELETER),
                "JC": _job_2("JC", READER_2),
            }
        )
        assert report.run_order == ["JA", "JC", "JB"]
        edges = {(d.producer, d.consumer) for d in report.dependencies}
        assert ("JC", "JB") in edges
        assert report.datasets["PROD.EXTRACT"].readers[0].deletes is True
        assert report.to_dict()["datasets"][0]["readers"][0]["deletes"] is True

    def test_two_deleters_reading_each_other_are_a_cycle(self) -> None:
        report = build_lineage(
            {
                "JA": _job_2("JA", PRODUCER),
                "JB": _job_2("JB", DELETER),
                "JD": _job_2("JD", DELETER),
            }
        )
        assert report.run_order == ["JA"]
        assert report.cycles == ["JB", "JD"]

    def test_library_delete_follows_member_reader(self) -> None:
        report = build_lineage(
            {
                "JB": _job_2("JB", "//L DD DSN=P.LIB,DISP=(OLD,DELETE)"),
                "JC": _job_2("JC", "//M DD DSN=P.LIB(MEM),DISP=SHR"),
            }
        )
        assert report.run_order == ["JC", "JB"]
        assert [d.datasets for d in report.dependencies] == [("P.LIB(MEM)",)]

    def test_plain_reader_order_unchanged(self) -> None:
        report = build_lineage(
            {"JA": _job_2("JA", PRODUCER), "JC": _job_2("JC", READER_2)}
        )
        assert [(d.producer, d.consumer) for d in report.dependencies] == [("JA", "JC")]


RECREATE = (
    "//JA       JOB (1),'A'\n"
    "//DEL      EXEC PGM=IEFBR14\n"
    "//D        DD DSN=P.EXTRACT,DISP=(MOD,DELETE),SPACE=(TRK,1)\n"
    "//EXT      EXEC PGM=EXTRACT\n"
    "//O        DD DSN=P.EXTRACT,DISP=(NEW,CATLG),SPACE=(TRK,1)\n"
)

READER_3 = "//JB       JOB (1),'B'\n//S1       EXEC PGM=RPT\n//I        DD DSN=P.EXTRACT,DISP=SHR\n"


@pytest.mark.unit
class TestDeleteThenRecreateIssues183_186:
    def test_recreating_job_is_the_producer(self) -> None:
        report = build_lineage({"JA": parse_jcl(RECREATE), "JB": parse_jcl(READER_3)})
        assert report.run_order == ["JA", "JB"]
        assert report.cycles == []
        assert [(d.producer, d.consumer) for d in report.dependencies] == [("JA", "JB")]

    def test_delete_after_write_still_runs_last(self) -> None:
        # The #179 case: the deleting job's last use is the delete.
        writes = "//JW JOB 1\n//S1 EXEC PGM=X\n//O DD DSN=P.X,DISP=(NEW,CATLG)\n"
        deletes = (
            "//JD JOB 1\n//S1 EXEC PGM=IEFBR14\n//D DD DSN=P.X,DISP=(OLD,DELETE)\n"
        )
        reads = "//JR JOB 1\n//S1 EXEC PGM=X\n//I DD DSN=P.X,DISP=SHR\n"
        report = build_lineage(
            {"JW": parse_jcl(writes), "JD": parse_jcl(deletes), "JR": parse_jcl(reads)}
        )
        assert report.run_order == ["JW", "JR", "JD"]


READ = parse_jcl(
    "//JR JOB 1\n//S1 EXEC PGM=Y\n//I1 DD DSN=PROD.DAILY.EXTRACT,DISP=SHR\n"
)


def _idcams(sysin: str, dds: str = "") -> object:
    return parse_jcl(
        "//JC JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSPRINT DD SYSOUT=*\n"
        + dds
        + "//SYSIN DD *\n"
        + sysin
        + "/*\n"
    )


@pytest.mark.unit
def test_delete_then_define_in_one_step_is_a_producer_issue_210() -> None:
    redefine = _idcams(
        "  DELETE PROD.DAILY.EXTRACT CLUSTER\n"
        "  SET MAXCC = 0\n"
        "  DEFINE CLUSTER (NAME(PROD.DAILY.EXTRACT) INDEXED)\n"
    )
    report = build_lineage({"redef.jcl": redefine, "read.jcl": READ})
    assert report.run_order == ["redef.jcl", "read.jcl"]
    assert [(d.producer, d.consumer) for d in report.dependencies] == [
        ("redef.jcl", "read.jcl")
    ]


@pytest.mark.unit
def test_delete_list_abbreviation_and_then_branch_issue_210() -> None:
    step = _idcams(
        "  DEL (A.ONE 'B.TWO') PURGE\n"
        "  IF LASTCC = 0 THEN DELETE C.THREE\n"
        "  DELETE &HLQ..SKIP\n"
    ).steps[0]
    assert [u for u in idcams_dataset_uses(step) if u[0] == "delete"] == [
        ("delete", "A.ONE", "SYSIN"),
        ("delete", "B.TWO", "SYSIN"),
        ("delete", "C.THREE", "SYSIN"),
        ("delete", "&HLQ..SKIP", "SYSIN"),
    ]
    report = build_lineage({"j": _idcams("  DELETE &HLQ..SKIP\n")})
    assert report.datasets == {}


def _job_3(name: str, step: str) -> object:
    return parse_jcl(
        f"//{name} JOB 1\n"
        f"//{step} EXEC PGM=IDCAMS\n"
        "//OUT DD DSN=V.KSDS,DISP=SHR\n"
        f"//IN DD DSN=SEQ.{name},DISP=SHR\n"
        "//SYSIN DD *\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n"
        "/*\n"
    )


@pytest.mark.unit
def test_unnamed_step_infile_is_one_reader_issue_218() -> None:
    report = build_lineage({"a": _job_3("JA", "  ")})
    readers = report.datasets["SEQ.JA"].readers
    assert [(u.step, u.dd, u.disp) for u in readers] == [("(unnamed)", "IN", "SHR")]


@pytest.mark.unit
def test_two_unnamed_steps_keep_their_own_dds_and_order_issue_218() -> None:
    # The second unnamed step's REPRO must not take back the first one's
    # DISP read of the same DD name, and each keeps its own step position.
    job = parse_jcl(
        "//J JOB 1\n"
        "//   EXEC PGM=X\n"
        "//OUT DD DSN=V.KSDS,DISP=SHR\n"
        "//   EXEC PGM=IDCAMS\n"
        "//OUT DD DSN=V.KSDS,DISP=SHR\n"
        "//IN DD DSN=SEQ.IN,DISP=SHR\n"
        "//SYSIN DD *\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n"
        "/*\n"
        "//   EXEC PGM=Y\n"
        "//OUT DD DSN=V.KSDS,DISP=(OLD,DELETE)\n"
    )
    lineage = build_lineage({"j": job}).datasets["V.KSDS"]
    assert [(u.line_number, u.step_order) for u in lineage.readers] == [
        (3, 0),
        (11, 2),
    ]
    # The write is REPRO's; DISP stays what the DD codes, never "IDCAMS".
    assert [(u.disp, u.command, u.step_order) for u in lineage.writers] == [
        ("SHR", "REPRO OUTFILE", 1)
    ]


def _scratch(text: str) -> list[tuple[str | None, str | None]]:
    return [(dd.name, dd.dataset_name) for dd in scratch_dds(parse_jcl(text))]


@pytest.mark.parametrize(
    "disp",
    [
        "",
        ",DISP=NEW",
        ",DISP=(NEW,DELETE)",
        ",DISP=(NEW,,DELETE)",
        ",DISP=(NEW,,CATLG)",
        ",DISP=(NEW,PASS)",
    ],
)
def test_scratch_dds_name_the_dd_creating_a_scratch_dataset_issue_442(
    disp: str,
) -> None:
    assert _scratch(
        f"//A JOB\n//S EXEC PGM=X\n//O DD DSN=WORK.F1{disp}\n"
        "//I DD DSN=PROD.IN,DISP=SHR\n//T DD DSN=&&T,DISP=(NEW,PASS)\n"
        "//N DD DSN=NULLFILE\n//D DD DUMMY\n"
    ) == [("O", "WORK.F1")]


@pytest.mark.parametrize("disp", ["(NEW,CATLG)", "(NEW,KEEP)", "MOD", "(,CATLG)"])
def test_scratch_dds_leave_lasting_writes_out_issue_442(disp: str) -> None:
    assert _scratch(f"//A JOB\n//S EXEC PGM=X\n//O DD DSN=WORK.F1,DISP={disp}\n") == []


def test_scratch_dds_follow_a_passed_dataset_until_it_is_deleted_issue_442() -> None:
    # The referback and the DELETE are the job's own uses; a read after the
    # delete is of some other dataset of that name.
    assert _scratch(
        "//A JOB\n//S1 EXEC PGM=X\n//O DD DSN=WORK.F1,DISP=(NEW,PASS)\n"
        "//S2 EXEC PGM=Y\n//P DD DSN=*.S1.O,DISP=(OLD,PASS)\n"
        "//S3 EXEC PGM=Z\n//D DD DSN=WORK.F1,DISP=(OLD,DELETE)\n"
        "//S4 EXEC PGM=W\n//R DD DSN=WORK.F1,DISP=SHR\n"
    ) == [("O", "WORK.F1"), ("P", "*.S1.O"), ("D", "WORK.F1")]


def test_scratch_dds_leave_a_passed_dataset_kept_later_out_issue_442() -> None:
    assert (
        _scratch(
            "//A JOB\n//S1 EXEC PGM=X\n//O DD DSN=WORK.F1,DISP=(NEW,PASS)\n"
            "//S2 EXEC PGM=Y\n//K DD DSN=WORK.F1,DISP=(OLD,CATLG)\n"
        )
        == []
    )


@pytest.mark.parametrize(
    "dd", ["DUMMY,DSN=WORK.F1,DISP=(NEW,DELETE)", "DSN=NULLFILE,DISP=(NEW,DELETE)"]
)
def test_scratch_dds_leave_dummy_and_nullfile_out_issue_442(dd: str) -> None:
    assert _scratch(f"//A JOB\n//S EXEC PGM=X\n//O DD {dd}\n") == []


OVERRIDDEN = (
    "//A JOB\n"
    "//P PROC\n"
    "//PS EXEC PGM=X\n"
    "//O DD DSN=WORK.F1,DISP=(NEW,CATLG)\n"
    "// PEND\n"
    "//S1 EXEC P\n"
)


def test_scratch_dds_skip_an_override_that_inherits_its_disp_issue_442() -> None:
    # Unexploded, //PS.O keeps the PROC's (NEW,CATLG), which the job does
    # not show; exploded, the merged DD has it.
    text = OVERRIDDEN + "//PS.O DD DSN=WORK.F2\n"
    assert _scratch(text) == []
    job = parse_jcl(text)
    loader = InlineProcedureLoader(job.procedures)
    assert scratch_dds(explode_job(job, proc_loader=loader)) == []


def test_scratch_dds_judge_an_override_by_the_disp_it_codes_issue_442() -> None:
    text = OVERRIDDEN + "//PS.O DD DSN=WORK.F2,DISP=(NEW,DELETE)\n"
    assert [dd.dataset_name for dd in scratch_dds(parse_jcl(text))] == ["WORK.F2"]
    job = parse_jcl(text)
    loader = InlineProcedureLoader(job.procedures)
    exploded = scratch_dds(explode_job(job, proc_loader=loader))
    assert [dd.dataset_name for dd in exploded] == ["WORK.F2"]


def test_idcams_uses_never_report_a_made_up_disp() -> None:
    # DISP takes NEW / OLD / SHR / MOD: a use an IDCAMS command makes keeps
    # the DD's own status, or none when the command names the dataset.
    job = parse_jcl(
        "//J JOB\n"
        "//S1 EXEC PGM=IDCAMS\n"
        "//IN DD DSN=SEQ.IN,DISP=OLD\n"
        "//OUT DD DSN=V.KSDS,DISP=SHR\n"
        "//SYSIN DD *\n"
        "  DELETE V.OLD CLUSTER\n"
        "  DEF CL (NAME(V.KSDS))\n"
        "  REPRO IFILE(IN) OFILE(OUT)\n"
        "  REPRO IDS(V.KSDS) ODS(V.COPY)\n"
        "/*\n"
    )
    report = build_lineage({"j": job})
    uses = [
        (u.dataset, u.dd, u.disp, u.command)
        for lineage in report.datasets.values()
        for u in (*lineage.writers, *lineage.readers)
        if u.command
    ]
    assert sorted(uses) == [
        ("V.COPY", "SYSIN", "", "REPRO OUTDATASET"),
        ("V.KSDS", "OUT", "SHR", "REPRO OUTFILE"),
        ("V.KSDS", "SYSIN", "", "DEFINE CLUSTER"),
        ("V.KSDS", "SYSIN", "", "REPRO INDATASET"),
        ("V.OLD", "SYSIN", "", "DELETE"),
    ]
    every = [
        u for d in report.to_dict()["datasets"] for u in d["writers"] + d["readers"]
    ]
    assert {u["disp"] for u in every} <= {"", "NEW", "OLD", "SHR", "MOD"}
    assert {u["command"] for u in every if u["dd"] != "IN"} >= {"IDCAMS DELETE"}
