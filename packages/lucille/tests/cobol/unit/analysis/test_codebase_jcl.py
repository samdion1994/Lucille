"""Tests for JCL backward reference resolution and JCL nodes in CodebaseGraph."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lu_main
from lucille.cobol.analysis._codebase_jcl import (
    JCL_EDGE_EXECUTES,
    JCL_EDGE_READS_DATASET,
    JCL_EDGE_WRITES_DATASET,
    collect_jcl_graph,
)
from lucille.cobol.analysis.codebase import CodebaseGraphBuilder
from lucille.cobol.jcl import parse_jcl

COBOL_PROG_A = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYCALC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "PAYSUB"
           STOP RUN.
"""

COBOL_PROG_B = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYSUB.
       PROCEDURE DIVISION.
       MAIN-PARA.
           GOBACK.
"""


class TestBackwardRefResolution:
    """DSN=*.step.ddname resolution in lucille.cobol.jcl."""

    def test_resolves_prior_step_backward_ref(self) -> None:
        jcl = """\
//PAYJOB JOB 1
//S1 EXEC PGM=PAYCALC
//OUTDD DD DSN=PROD.PAY.WORK,DISP=(NEW,PASS)
//S2 EXEC PGM=PAYSUB
//INDD DD DSN=*.S1.OUTDD,DISP=(OLD,DELETE)
//
"""
        result = parse_jcl(jcl)
        assert result.errors == []
        s2 = result.jobs[0].step("S2")
        assert s2 is not None
        dd = s2.dd("INDD")
        assert dd is not None
        assert dd.dataset == "PROD.PAY.WORK"
        assert not any("backward reference" in note for note in result.unresolved)

    def test_resolves_same_step_and_chained_backward_refs(self) -> None:
        jcl = """\
//CHAIN JOB 1
//S1 EXEC PGM=P1
//D1 DD DSN=PROD.BASE.DATA,DISP=(NEW,PASS)
//D2 DD DSN=*.D1,DISP=SHR
//S2 EXEC PGM=P2
//D3 DD DSN=*.S1.D2,DISP=SHR
//S3 EXEC PGM=P3
//D4 DD DSN=*.S2.D3,DISP=SHR
//
"""
        result = parse_jcl(jcl)
        assert result.jobs[0].step("S1").dd("D2").dataset == "PROD.BASE.DATA"  # type: ignore[union-attr]
        assert result.jobs[0].step("S2").dd("D3").dataset == "PROD.BASE.DATA"  # type: ignore[union-attr]
        assert result.jobs[0].step("S3").dd("D4").dataset == "PROD.BASE.DATA"  # type: ignore[union-attr]
        assert not any("backward reference" in note for note in result.unresolved)

    def test_resolves_backward_ref_across_proc_expansion(self) -> None:
        jcl = """\
//PROCJOB JOB 1
//MYPROC PROC
//PS1 EXEC PGM=PAYCALC
//WORK DD DSN=&&STAGE,DISP=(NEW,PASS)
//PS2 EXEC PGM=PAYSUB
//IN DD DSN=*.PS1.WORK,DISP=(OLD,PASS)
// PEND
//RUN EXEC MYPROC
//FINAL EXEC PGM=REPORT
//RPTIN DD DSN=*.RUN.PS2.IN,DISP=(OLD,DELETE)
//
"""
        result = parse_jcl(jcl)
        assert result.errors == []
        assert result.jobs[0].step("RUN.PS2").dd("IN").dataset == "&&STAGE"  # type: ignore[union-attr]
        assert result.jobs[0].step("FINAL").dd("RPTIN").dataset == "&&STAGE"  # type: ignore[union-attr]
        assert not any("backward reference" in note for note in result.unresolved)

    def test_keeps_unresolved_note_when_target_missing(self) -> None:
        jcl = """\
//MISSJOB JOB 1
//S1 EXEC PGM=PAYCALC
//IN DD DSN=*.NOSUCH.OUT,DISP=SHR
//
"""
        result = parse_jcl(jcl)
        assert result.jobs[0].step("S1").dd("IN").dataset == "*.NOSUCH.OUT"  # type: ignore[union-attr]
        assert any("backward reference" in note for note in result.unresolved)


class TestCollectJclGraph:
    """Unit tests for collect_jcl_graph()."""

    def test_extracts_jobs_steps_datasets_and_disp_edges(self, tmp_path: Path) -> None:
        jcl_file = tmp_path / "nightly.jcl"
        jcl_file.write_text(
            """\
//NIGHTLY JOB (ACCT),'PAYROLL'
//STEP1 EXEC PGM=PAYCALC
//CUSTIN DD DSN=PROD.CUST.MASTER,DISP=SHR
//WORKOUT DD DSN=&&WORK,DISP=(NEW,PASS)
//LOGDD DD DSN=PROD.PAY.LOG,DISP=(MOD,CATLG)
//DUMMYDD DD DUMMY
//SYSPRINT DD SYSOUT=*
//STEP2 EXEC PGM=PAYSUB
//WORKIN DD DSN=*.STEP1.WORKOUT,DISP=(OLD,DELETE)
//OUTFILE DD DSN=PROD.PAY.OUT,DISP=(,CATLG,DELETE)
//
""",
            encoding="utf-8",
        )

        data = collect_jcl_graph([jcl_file])
        assert data.errors == []
        assert [j.job_name for j in data.jobs] == ["NIGHTLY"]
        assert [s.step_id for s in data.steps] == ["NIGHTLY.STEP1", "NIGHTLY.STEP2"]

        by_ds = {d.name: d for d in data.datasets}
        assert set(by_ds) == {
            "&&WORK",
            "PROD.CUST.MASTER",
            "PROD.PAY.LOG",
            "PROD.PAY.OUT",
        }
        assert by_ds["&&WORK"].is_temporary is True
        assert by_ds["&&WORK"].writers == ["NIGHTLY.STEP1"]
        assert by_ds["&&WORK"].readers == ["NIGHTLY.STEP2"]
        assert by_ds["PROD.CUST.MASTER"].readers == ["NIGHTLY.STEP1"]
        assert by_ds["PROD.PAY.LOG"].writers == ["NIGHTLY.STEP1"]
        assert by_ds["PROD.PAY.OUT"].writers == ["NIGHTLY.STEP2"]

        exec_edges = [
            (e.source, e.target) for e in data.edges if e.kind == JCL_EDGE_EXECUTES
        ]
        assert exec_edges == [
            ("NIGHTLY.STEP1", "PAYCALC"),
            ("NIGHTLY.STEP2", "PAYSUB"),
        ]
        read_edges = {
            (e.source, e.target, e.ddname)
            for e in data.edges
            if e.kind == JCL_EDGE_READS_DATASET
        }
        assert read_edges == {
            ("NIGHTLY.STEP1", "PROD.CUST.MASTER", "CUSTIN"),
            ("NIGHTLY.STEP2", "&&WORK", "WORKIN"),
        }
        write_edges = {
            (e.source, e.target, e.ddname)
            for e in data.edges
            if e.kind == JCL_EDGE_WRITES_DATASET
        }
        assert write_edges == {
            ("NIGHTLY.STEP1", "&&WORK", "WORKOUT"),
            ("NIGHTLY.STEP1", "PROD.PAY.LOG", "LOGDD"),
            ("NIGHTLY.STEP2", "PROD.PAY.OUT", "OUTFILE"),
        }

    def test_extracts_launched_programs_for_ikjeft01_and_dfsrrc00(
        self, tmp_path: Path
    ) -> None:
        jcl_file = tmp_path / "launchers.jcl"
        jcl_file.write_text(
            """\
//LNCHJOB JOB 1
//DB2STEP EXEC PGM=IKJEFT01
//SYSTSIN DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(DB2PROG) PLAN(PAYPLAN)
  END
/*
//IMSSTEP EXEC PGM=DFSRRC00,PARM='DLI,IMSPROG,PAYPSB'
//SYSPRINT DD SYSOUT=*
//
""",
            encoding="utf-8",
        )

        data = collect_jcl_graph([jcl_file])
        assert data.errors == []
        exec_edges = [e for e in data.edges if e.kind == JCL_EDGE_EXECUTES]
        assert {(e.source, e.target, e.launcher) for e in exec_edges} == {
            ("LNCHJOB.DB2STEP", "DB2PROG", "IKJEFT01"),
            ("LNCHJOB.IMSSTEP", "IMSPROG", "DFSRRC00"),
        }

    def test_expands_external_proc_from_proc_paths(self, tmp_path: Path) -> None:
        proclib = tmp_path / "proclib"
        proclib.mkdir()
        (proclib / "PAYPROC.prc").write_text(
            """\
//PAYPROC PROC
//PS1 EXEC PGM=PAYCALC
//INFILE DD DSN=PROD.PROC.IN,DISP=SHR
// PEND
""",
            encoding="utf-8",
        )
        jcl_dir = tmp_path / "jcl"
        jcl_dir.mkdir()
        (jcl_dir / "run.jcl").write_text(
            """\
//RUNJOB JOB 1
//CALLP EXEC PAYPROC
//
""",
            encoding="utf-8",
        )

        data = collect_jcl_graph([jcl_dir], proc_paths=[proclib])
        assert data.errors == []
        # Wrapper CALLP is skipped because RUNJOB.CALLP.PS1 expanded.
        assert [s.step_id for s in data.steps] == ["RUNJOB.CALLP.PS1"]
        assert data.steps[0].procedure == "PAYPROC"
        assert data.steps[0].programs == ["PAYCALC"]
        assert [d.name for d in data.datasets] == ["PROD.PROC.IN"]

    def test_missing_jcl_path_and_unexpanded_proc_are_reported(
        self, tmp_path: Path
    ) -> None:
        jcl_file = tmp_path / "missing_proc.jcl"
        jcl_file.write_text(
            """\
//BADJOB JOB 1
//S1 EXEC NOPROC
//S2 EXEC PGM=PAYCALC
//IN DD DSN=*.NOSTEP.OUT,DISP=SHR
//
""",
            encoding="utf-8",
        )
        missing = tmp_path / "does_not_exist.jcl"

        data = collect_jcl_graph([jcl_file, missing])
        assert any(e["path"] == str(missing) for e in data.errors)
        assert any("NOPROC" in note for note in data.unresolved)
        assert any("backward reference" in note for note in data.unresolved)
        # Unresolved backward ref must not become a phantom dataset node.
        assert data.datasets == []
        # Unexpanded proc step stays visible.
        assert "BADJOB.S1" in [s.step_id for s in data.steps]

    def test_unnamed_step_omitted_and_unknown_disp_and_jcl_errors(
        self, tmp_path: Path
    ) -> None:
        jcl_dir = tmp_path / "decks"
        jcl_dir.mkdir()
        (jcl_dir / ".hidden.jcl").write_text(
            "//H JOB 1\n//S1 EXEC PGM=A\n", encoding="utf-8"
        )
        (jcl_dir / "notes.txt").write_text("not jcl", encoding="utf-8")
        deck = jcl_dir / "edge.jcl"
        deck.write_text(
            """\
//EDGEJOB JOB 1
// EXEC PGM=PAYCALC
//NODISP DD DSN=PROD.DEFAULT.OUT
//BADDISP DD DSN=PROD.WEIRD.IN,DISP=BOGUS
//
""",
            encoding="utf-8",
        )
        broken = jcl_dir / "broken.jcl"
        broken.write_text("// JOB 1\n//S1 EXEC PGM=A\n", encoding="utf-8")

        data = collect_jcl_graph([jcl_dir, deck])  # duplicate path deduplicated
        assert any(s.step_id == "EDGEJOB.STEP_1" for s in data.steps)
        assert any(
            e.target == "PROD.DEFAULT.OUT" and e.kind == JCL_EDGE_WRITES_DATASET
            for e in data.edges
        )
        assert any(
            e.target == "PROD.WEIRD.IN" and e.kind == JCL_EDGE_READS_DATASET
            for e in data.edges
        )
        assert any("unrecognized DISP" in n for n in data.unresolved)
        assert any(e["path"] == str(broken) for e in data.errors)


class TestCodebaseGraphWithJcl:
    """Integration of JCL nodes into CodebaseGraph, DOT/Mermaid, and CLI."""

    def _make_tree(self, tmp_path: Path) -> tuple[Path, Path]:
        src = tmp_path / "src"
        src.mkdir()
        (src / "PAYCALC.cbl").write_text(COBOL_PROG_A, encoding="utf-8")
        (src / "PAYSUB.cbl").write_text(COBOL_PROG_B, encoding="utf-8")

        jcl = tmp_path / "job.jcl"
        jcl.write_text(
            """\
//PAYJOB JOB 1
//STEP1 EXEC PGM=PAYCALC
//INDD DD DSN=PROD.IN.DATA,DISP=SHR
//OUTDD DD DSN=PROD.OUT.DATA,DISP=(NEW,CATLG,DELETE)
//STEP2 EXEC PGM=EXTUTIL
//INDD DD DSN=*.STEP1.OUTDD,DISP=SHR
//
""",
            encoding="utf-8",
        )
        return src, jcl

    def test_without_jcl_serialization_is_unchanged(self, tmp_path: Path) -> None:
        src, _ = self._make_tree(tmp_path)
        graph = CodebaseGraphBuilder().build_from_directory(str(src))
        payload = graph.to_dict()
        assert "jobs" not in payload
        assert "steps" not in payload
        assert "datasets" not in payload
        assert "jcl_edges" not in payload
        assert "job_count" not in payload["summary"]

    def test_builder_jcl_paths_and_attach_jcl_agree(self, tmp_path: Path) -> None:
        src, jcl = self._make_tree(tmp_path)
        from_builder = CodebaseGraphBuilder(jcl_paths=[jcl]).build_from_directory(
            str(src)
        )
        plain = CodebaseGraphBuilder().build_from_directory(str(src))
        plain.attach_jcl([jcl])

        assert from_builder.to_dict() == plain.to_dict()
        assert from_builder.to_dot() == plain.to_dot()
        assert from_builder.to_mermaid() == plain.to_mermaid()

        payload = from_builder.to_dict()
        assert payload["summary"]["job_count"] == 1
        assert payload["summary"]["step_count"] == 2
        assert payload["summary"]["dataset_count"] == 2
        assert payload["summary"]["jcl_edge_count"] == 5
        assert from_builder.jobs_running("PAYCALC") == ["PAYJOB"]
        assert from_builder.steps_for_dataset("PROD.OUT.DATA") == {
            "readers": ["PAYJOB.STEP2"],
            "writers": ["PAYJOB.STEP1"],
        }
        assert from_builder.steps_for_dataset("NO.SUCH.DS") == {
            "readers": [],
            "writers": [],
        }

    def test_dot_and_mermaid_render_jobs_steps_datasets_and_edges(
        self, tmp_path: Path
    ) -> None:
        src, jcl = self._make_tree(tmp_path)
        graph = CodebaseGraphBuilder(jcl_paths=[jcl]).build_from_directory(str(src))

        dot = graph.to_dot()
        assert 'label="PAYJOB"' in dot
        assert "shape=folder" in dot
        assert 'label="PAYJOB.STEP1"' in dot
        assert 'label="PROD.OUT.DATA"' in dot
        assert "shape=cylinder" in dot
        assert 'label="EXTUTIL"' in dot
        assert 'label="executes"' in dot
        assert 'label="reads_dataset (INDD)"' in dot
        assert 'label="writes_dataset (OUTDD)"' in dot

        mermaid = graph.to_mermaid()
        assert mermaid.startswith("flowchart LR")
        assert '{{"PAYJOB"}}' in mermaid
        assert '("PAYJOB.STEP1")' in mermaid
        assert '[("PROD.OUT.DATA")]' in mermaid
        assert '(["EXTUTIL (external)"])' in mermaid
        assert '-->|"executes"|' in mermaid
        assert '-.->|"reads_dataset (INDD)"|' in mermaid
        assert '-->|"writes_dataset (OUTDD)"|' in mermaid

    def test_cli_codebase_graph_jcl_and_proc_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        src, jcl = self._make_tree(tmp_path)
        proclib = tmp_path / "procs"
        proclib.mkdir()
        (proclib / "RUNP.prc").write_text(
            "//RUNP PROC\n//PS1 EXEC PGM=PAYSUB\n//PD DD DSN=PROD.PROC.DS,DISP=SHR\n// PEND\n",
            encoding="utf-8",
        )
        proc_jcl = tmp_path / "proc_job.jcl"
        proc_jcl.write_text("//PJOB JOB 1\n//CALL1 EXEC RUNP\n//\n", encoding="utf-8")

        # JSON output with --jcl and --proc-path
        rc = lu_main(
            [
                "cobol",
                "analyze",
                "codebase-graph",
                str(src),
                "--jcl",
                str(jcl),
                "--jcl",
                str(proc_jcl),
                "--proc-path",
                str(proclib),
                "--compact",
            ]
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["summary"]["job_count"] == 2
        assert out["summary"]["dataset_count"] == 3
        assert any(
            e["kind"] == "executes" and e["target"] == "PAYCALC"
            for e in out["jcl_edges"]
        )
        assert any(d["name"] == "PROD.PROC.DS" for d in out["datasets"])

        # Mermaid output
        rc_mmd = lu_main(
            [
                "cobol",
                "analyze",
                "codebase-graph",
                str(src),
                "--jcl",
                str(jcl),
                "--format",
                "mermaid",
            ]
        )
        assert rc_mmd == 0
        mmd = capsys.readouterr().out
        assert "PAYJOB" in mmd
        assert "writes_dataset" in mmd

        # DOT output
        rc_dot = lu_main(
            [
                "cobol",
                "analyze",
                "codebase-graph",
                str(src),
                "--jcl",
                str(jcl),
                "--format",
                "dot",
            ]
        )
        assert rc_dot == 0
        dot = capsys.readouterr().out
        assert "digraph codebase {" in dot
        assert "reads_dataset" in dot

    def test_cli_codebase_graph_missing_jcl_exits_two(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        src, _ = self._make_tree(tmp_path)
        missing = tmp_path / "missing.jcl"
        rc = lu_main(
            [
                "cobol",
                "analyze",
                "codebase-graph",
                str(src),
                "--jcl",
                str(missing),
            ]
        )
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert any(e["path"] == str(missing) for e in payload["errors"])

    def test_duplicate_job_step_ids_deduplicated_in_mermaid_and_dot(
        self, tmp_path: Path
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "PAYCALC.cbl").write_text(COBOL_PROG_A, encoding="utf-8")

        jcl_a = tmp_path / "a.jcl"
        jcl_a.write_text(
            "//SAMEJOB JOB 1\n//STEP1 EXEC PGM=PAYCALC\n//\n", encoding="utf-8"
        )
        jcl_b = tmp_path / "b.jcl"
        jcl_b.write_text(
            "//SAMEJOB JOB 1\n//STEP1 EXEC PGM=PAYCALC\n//\n", encoding="utf-8"
        )

        graph = CodebaseGraphBuilder(jcl_paths=[jcl_a, jcl_b]).build_from_directory(
            str(src)
        )
        mermaid = graph.to_mermaid()
        dot = graph.to_dot()
        assert mermaid.count('("SAMEJOB.STEP1")') == 1
        assert dot.count('label="SAMEJOB.STEP1"') == 1

    def test_directory_walk_sniffs_extensionless_files_skipping_non_jcl(
        self, tmp_path: Path
    ) -> None:
        jcl_dir = tmp_path / "jcl_tree"
        jcl_dir.mkdir()
        (jcl_dir / "README").write_text("# Not JCL\nJust docs.\n", encoding="utf-8")
        (jcl_dir / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")
        (jcl_dir / "BINFILE").write_bytes(b"\x00\x01//FAKE JOB 1\n")
        (jcl_dir / "PAYJOB").write_text(
            "/*ROUTE PRINT LOCAL\n//PAYJOB JOB 1\n//STEP1 EXEC PGM=PAYCALC\n//\n",
            encoding="utf-8",
        )

        data = collect_jcl_graph([jcl_dir])
        assert data.errors == []
        assert [j.job_name for j in data.jobs] == ["PAYJOB"]
        assert [s.step_id for s in data.steps] == ["PAYJOB.STEP1"]
