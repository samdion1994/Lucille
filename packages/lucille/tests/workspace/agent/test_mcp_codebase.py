"""The cross-program MCP tools and the root-wide indexes behind them."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, ToolError, Workspace
from lucille.workspace.agent.codebase_index import (
    health_index,
    lineage_index,
    programs_index,
)
from tests._platform import symlink

SAMPLES = Path(__file__).resolve().parents[2] / "cobol" / "samples"
ENTERPRISE = SAMPLES / "enterprise"
LINEAGE = SAMPLES / "lineage"

DYNAMIC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DYNCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PGM               PIC X(8).
       01  WS-ANY               PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'SUBPROG' TO WS-PGM
           CALL WS-PGM
           ACCEPT WS-ANY
           CALL WS-ANY
           STOP RUN.
"""

CLONE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A                 PIC 9(3).
       01  WS-B                 PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM 2000-TOTALS
           STOP RUN.
       2000-TOTALS.
           MOVE 1 TO WS-A
           ADD WS-A TO WS-B
           MULTIPLY 2 BY WS-B
           DISPLAY WS-B.
"""

FIELDREC = """\
      * A record copied into one program.
       01  CPY-REC.
           05  CPY-A            PIC 9(3).
           05  CPY-B            PIC 9(3).
           05  CPY-C            PIC 9(3).
"""

USESREC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. USESREC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           COPY FIELDREC.
       01  WS-OUT               PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE CPY-A TO WS-OUT
           DISPLAY WS-OUT
           STOP RUN.
"""

CICSDYN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSDYN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PGM               PIC X(8) VALUE 'SUBPROG'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS LINK PROGRAM(WS-PGM) END-EXEC
           EXEC CICS RETURN END-EXEC.
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A private copy of the enterprise samples, safe to edit."""
    target = tmp_path / "src"
    shutil.copytree(ENTERPRISE, target)
    return target


@pytest.fixture
def lineage_root(tmp_path: Path) -> Path:
    target = tmp_path / "lineage"
    shutil.copytree(LINEAGE, target)
    return target


def workspace(root: Path, **config: object) -> Workspace:
    return Workspace(root, ProjectConfig(**config))  # type: ignore[arg-type]


def with_copybooks(root: Path) -> CobolTools:
    return CobolTools(workspace(root, copybook_path=(str(root / "copybooks"),)))


def line_of(root: Path, location: dict) -> str:
    lines = (root / location["file"]).read_text().splitlines()
    return lines[location["line"] - 1]


def kinds(result: dict) -> list[str]:
    return [c["kind"] for c in result["caveats"]]


def touch_later(path: Path, text: str) -> None:
    """Write *text* and move the mtime on, so a stamp sees the change even on
    a filesystem with a coarse clock."""
    before = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(text)
    os.utime(path, ns=(before + 10**9, before + 10**9))


# -- the indexes ---------------------------------------------------------------


def _unreadable(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Make *name* a program under *root* that cannot be read."""
    (root / name).write_text("       PROGRAM-ID. X.\n")
    original = Workspace.read_text

    def read_text(path: Path, warnings: list[str] | None = None) -> str:
        if path.name == name:
            raise ToolError(f"cannot read {name}: unreadable")
        return original(path, warnings)

    monkeypatch.setattr(Workspace, "read_text", staticmethod(read_text))


class TestIndexes:
    def test_program_files_follow_cobol_yml(self, root: Path) -> None:
        (root / ".hidden").mkdir()
        (root / ".hidden" / "SKIPPED.cbl").write_text(DYNAMIC)
        (root / "copybooks" / "MEMBER.cbl").write_text(FIELDREC)
        ws = workspace(root, copybook_path=(str(root / "copybooks"),))
        names = {p.name for p in ws.program_files()}
        assert "BATCHSEQ.cbl" in names
        assert "SKIPPED.cbl" not in names  # hidden directory
        assert "MEMBER.cbl" not in names  # a copybook directory holds members
        only = workspace(root, extensions=(".txt",))
        assert only.program_files() == []

    def test_built_once_and_kept_out_of_the_parse_cache(self, root: Path) -> None:
        ws = workspace(root)
        first = programs_index(ws)
        assert programs_index(ws) is first
        assert len(first.files) == 22
        # A walk over the root must not evict what a client asked about.
        assert ws._cache == {}

    def test_rebuilt_when_a_program_is_added_or_edited(self, root: Path) -> None:
        ws = workspace(root)
        first = programs_index(ws)
        (root / "DYNCALL.cbl").write_text(DYNAMIC)
        second = programs_index(ws)
        assert second is not first
        assert "DYNCALL.cbl" in second.files
        touch_later(root / "DYNCALL.cbl", DYNAMIC.replace("DYNCALL", "DYNCAL2"))
        third = programs_index(ws)
        assert third is not second
        assert third.units_named("DYNCAL2")

    def test_a_current_cached_parse_is_reused(self, root: Path) -> None:
        ws = workspace(root)
        parsed = ws.program("BATCHSEQ.cbl")
        assert ws.cached_or_parse(parsed.path) is parsed

    def test_a_config_change_drops_the_indexes(self, root: Path) -> None:
        ws = workspace(root)
        first = programs_index(ws)
        ws._use_config(ProjectConfig(copybook_path=(str(root / "copybooks"),)))
        assert programs_index(ws) is not first

    def test_an_unreadable_program_is_named(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A Latin-1 program is decoded, not refused, since #522: an
        # unreadable one is simulated instead.
        _unreadable(root, monkeypatch, "LATIN1.cbl")
        index = programs_index(workspace(root))
        assert "cannot read LATIN1.cbl" in index.failed["LATIN1.cbl"]
        assert index.graph.programs  # the rest still answered

    def test_lineage_and_health_are_separate_builds(self, root: Path) -> None:
        ws = workspace(root)
        assert "lineage" not in ws._indexes
        health_index(ws)
        assert set(ws._indexes) == {"health"}
        lineage_index(ws)
        assert set(ws._indexes) == {"health", "lineage"}

    # -- callers_of at program level -------------------------------------------------

    def test_a_symlink_out_of_the_root_is_not_indexed(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "SECRET.cbl").write_text(DYNAMIC.replace("DYNCALL", "SECRET"))
        (outside / "SECRET.jcl").write_text("//SECRET JOB\n")
        inside = tmp_path / "root"
        inside.mkdir()
        (inside / "DYNCALL.cbl").write_text(DYNAMIC)
        symlink(inside / "LINKED.cbl", outside / "SECRET.cbl")
        symlink(inside / "LINKED.jcl", outside / "SECRET.jcl")
        ws = workspace(inside)
        assert [p.name for p in ws.program_files()] == ["DYNCALL.cbl"]
        assert ws.files_named((".jcl",)) == []
        answer = CobolTools(ws).codebase_overview()["answer"]
        assert [r["program"] for r in answer["programs"]] == ["DYNCALL"]

    def test_a_symlink_inside_the_root_is_indexed(self, tmp_path: Path) -> None:
        (tmp_path / "real").mkdir()
        (tmp_path / "real" / "DYNCALL.cbl").write_text(DYNAMIC)
        symlink(tmp_path / "ALIAS.cbl", tmp_path / "real" / "DYNCALL.cbl")
        files = workspace(tmp_path).program_files()
        assert {p.name for p in files} == {"DYNCALL.cbl"}

    def test_progress_is_reported_while_indexing(self, root: Path) -> None:
        ws = workspace(root)
        seen: list[tuple[float, float | None, str]] = []
        ws.progress = lambda done, total, message: seen.append((done, total, message))
        programs_index(ws)
        assert len(seen) == 22
        assert seen[0][:2] == (0, 22)
        assert seen[0][2].startswith("reading ")

    def test_a_failing_progress_listener_is_dropped(self, root: Path) -> None:
        def broken(done: float, total: float | None, message: str) -> None:
            raise RuntimeError("client gone")

        ws = workspace(root)
        ws.progress = broken
        assert programs_index(ws).units
        assert ws.progress is None


class TestProgramCallers:
    def test_contained_program_called_from_two_siblings(self, root: Path) -> None:
        answer = CobolTools(workspace(root)).callers_of(None, "logger")["answer"]
        assert answer["kind"] == "program"
        assert answer["scope"] == "workspace"
        assert answer["declared_in"] == [{"file": "NESTED.cbl", "contained": True}]
        assert answer["calling_programs"] == ["POSTER", "VALIDATE"]
        for caller in answer["callers"]:
            assert "LOGGER" in line_of(root, caller["location"])
            assert caller["from"]

    def test_a_name_that_is_no_paragraph_falls_through_to_programs(
        self, root: Path
    ) -> None:
        answer = CobolTools(workspace(root)).callers_of("MQBATCH.cbl", "MQPUT1")
        assert answer["program"]["file"] == "MQBATCH.cbl"
        found = answer["answer"]
        assert found["calling_programs"] == ["MQBATCH"]
        assert found["declared_in"] == []
        assert "external" in found["note"]

    def test_a_program_nobody_calls(self, root: Path) -> None:
        answer = CobolTools(workspace(root)).callers_of(None, "BATCHSEQ")["answer"]
        assert answer["found"] is True
        assert answer["callers"] == []
        assert "started some other way" in answer["note"]

    def test_unknown_program_suggests(self, root: Path) -> None:
        answer = CobolTools(workspace(root)).callers_of(None, "BATCHSQ")["answer"]
        assert answer["found"] is False
        assert "BATCHSEQ" in answer["suggestions"]

    def test_dynamic_calls(self, root: Path) -> None:
        (root / "DYNCALL.cbl").write_text(DYNAMIC)
        result = CobolTools(workspace(root)).callers_of(None, "SUBPROG")
        (caller,) = result["answer"]["callers"]
        assert caller["program"] == "DYNCALL"
        assert caller["dynamic"] is True
        assert caller["target_from"] == "WS-PGM"
        assert "CALL WS-PGM" in line_of(root, caller["location"])
        (unknown,) = result["answer"]["unresolved_dynamic_calls"]
        assert unknown["target_from"] == "WS-ANY"
        assert "incomplete-analysis" in kinds(result)

    def test_a_dynamic_cics_link_is_resolved(self, root: Path) -> None:
        (root / "CICSDYN.cbl").write_text(CICSDYN)
        tools = CobolTools(workspace(root))
        result = tools.callers_of(None, "SUBPROG")
        (caller,) = [
            c for c in result["answer"]["callers"] if c["program"] == "CICSDYN"
        ]
        assert caller["via"] == "EXEC CICS LINK"
        assert caller["dynamic"] is True
        assert caller["target_from"] == "WS-PGM"
        assert not [
            u
            for u in result["answer"].get("unresolved_dynamic_calls", [])
            if u["program"] == "CICSDYN"
        ]
        brief = tools.program_brief("CICSDYN.cbl")["answer"]
        (link,) = brief["calls"]
        assert link["candidates"] == ["SUBPROG"]
        assert link["candidates_complete"] is True

    def test_a_program_id_declared_twice(self, root: Path) -> None:
        (root / "COPY2.cbl").write_text(DYNAMIC.replace("DYNCALL", "BATCHSEQ"))
        result = CobolTools(workspace(root)).callers_of(None, "BATCHSEQ")
        assert len(result["answer"]["declared_in"]) == 2
        assert "duplicate-declaration" in kinds(result)

    def test_unparsed_files_are_a_caveat(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _unreadable(root, monkeypatch, "LATIN1.cbl")
        result = CobolTools(workspace(root)).callers_of(None, "LOGGER")
        (caveat,) = [c for c in result["caveats"] if "LATIN1.cbl" in c["detail"]]
        assert caveat["kind"] == "incomplete-analysis"


# -- impact_of_change: copybook members ------------------------------------------


class TestCopybookImpact:
    def test_a_member_with_its_copy_lines(self, root: Path) -> None:
        result = with_copybooks(root).impact_of_change("CUSTREC")
        answer = result["answer"]
        assert answer["kind"] == "copybook"
        assert answer["resolved_to"] == ["copybooks/CUSTREC.cpy"]
        (copier,) = answer["copied_by"]
        assert copier["program"] == "COPYREPL"
        assert len(copier["copy_sites"]) == 2
        for site in copier["copy_sites"]:
            assert "COPY CUSTREC" in line_of(root, site)
        # The library's notes name files the way every location does.
        for caveat in result["caveats"]:
            assert str(root) not in caveat["detail"]

    def test_a_member_reached_through_another(self, root: Path) -> None:
        answer = with_copybooks(root).impact_of_change("WSFLAGS.cpy")["answer"]
        assert answer["copied_by"] == []
        (through,) = answer["copied_through_other_members"]
        assert through["chains"] == [["COPYREPL", "WSCOUNTS", "WSFLAGS"]]
        assert "WS-EOF-FLAG" in answer["fields"]

    def test_a_program_id_declared_twice_keeps_each_file(self, tmp_path: Path) -> None:
        (tmp_path / "copy").mkdir()
        (tmp_path / "copy" / "FIELDREC.cpy").write_text(FIELDREC)
        (tmp_path / "A.cbl").write_text(USESREC)
        (tmp_path / "B.cbl").write_text(USESREC.replace("COPY FIELDREC.", ""))
        tools = CobolTools(workspace(tmp_path, copybook_path=(str(tmp_path / "copy"),)))
        result = tools.impact_of_change("FIELDREC")
        (copier,) = result["answer"]["copied_by"]
        assert copier["file"] == "A.cbl"
        assert [s["file"] for s in copier["copy_sites"]] == ["A.cbl"]
        assert "duplicate-declaration" in kinds(result)

    def test_an_unknown_member(self, root: Path) -> None:
        answer = with_copybooks(root).impact_of_change("CUSTRECX.cpy")["answer"]
        assert answer["found"] is False
        assert "CUSTREC" in answer["suggestions"]


# -- impact_of_change / where_from: fields ---------------------------------------


class TestFieldLineage:
    def test_forward_across_a_call_and_a_job(self, lineage_root: Path) -> None:
        tools = CobolTools(workspace(lineage_root))
        result = tools.impact_of_change("WS-FEE", "WRITER.cbl", full_paths=True)
        answer = result["answer"]
        assert answer["kind"] == "field"
        assert answer["programs"] == ["READER", "SUBPGM", "WRITER"]
        assert "PROD.FEE.SUMMARY" in answer["datasets"]
        by_field = {(h["program"], h["field"]): h for h in answer["hits"]}
        linkage = by_field[("SUBPGM", "LK-FEE")]
        # The USING line itself, not the first line of the program.
        assert "PROCEDURE DIVISION USING" in line_of(lineage_root, linkage["location"])
        read = by_field[("READER", "FEE-REC.FEE-FEE")]
        assert read["file"] == "READER.cbl"
        assert "READ" in line_of(lineage_root, read["location"])
        assert any("DD FEEIN" in step for step in read["path"])
        assert any("WRITER.cbl:38" in step for step in read["path"])

    def test_shared_paths_rebuild_the_full_ones(self, lineage_root: Path) -> None:
        tools = CobolTools(workspace(lineage_root))
        full = tools.impact_of_change("WS-FEE", "WRITER.cbl", full_paths=True)
        shared = tools.impact_of_change("WS-FEE", "WRITER.cbl")
        hits = shared["answer"]["hits"]
        assert any("from_hit" in h for h in hits)
        rebuilt: list[list[str]] = []
        for hit in hits:
            prefix: list[str] = []
            if "from_hit" in hit:
                assert hit["from_hit"] < len(rebuilt)
                prefix = rebuilt[hit["from_hit"]][: hit["after_step"]]
            rebuilt.append(prefix + hit["path"])
        assert rebuilt == [h["path"] for h in full["answer"]["hits"]]
        assert len(json.dumps(shared)) < len(json.dumps(full))

    def test_hits_are_exact_first_and_trail_ends_listed(
        self, lineage_root: Path
    ) -> None:
        answer = CobolTools(workspace(lineage_root)).where_from(
            "FEE-FEE", "READER.cbl"
        )["answer"]
        ranks = {"exact": 0, "overlap": 1, "candidate": 2, "opaque": 3}
        order = [ranks[h["confidence"]] for h in answer["hits"]]
        assert order == sorted(order)
        assert sum(answer["by_confidence"].values()) == answer["hit_count"]
        assert any("PROD.TRAN.DAILY" in end for end in answer["trail_ends"])
        passed = {
            step.split(" (", 1)[0]
            for h in CobolTools(workspace(lineage_root)).where_from(
                "FEE-FEE", "READER.cbl", full_paths=True
            )["answer"]["hits"]
            for step in h["path"][:-1]
        }
        assert not passed & set(answer["trail_ends"])

    def test_backward(self, lineage_root: Path) -> None:
        answer = CobolTools(workspace(lineage_root)).where_from(
            "FEE-FEE", "READER.cbl"
        )["answer"]
        assert answer["direction"] == "backward"
        assert "WRITER" in answer["programs"]
        assert "PROD.TRAN.DAILY" in answer["datasets"]

    @pytest.mark.parametrize(
        ("disp", "joined"),
        [
            ("(NEW,CATLG)", True),
            ("(NEW,PASS)", False),
            ("NEW", False),
            ("(NEW,,DELETE)", False),
        ],
    )
    def test_a_scratch_dataset_joins_no_other_job_issue_442(
        self, lineage_root: Path, disp: str, joined: bool
    ) -> None:
        # z/OS deletes a scratch dataset when its job ends: another job's
        # reader of the same name reads some other dataset.
        jcl = (lineage_root / "FEEJOB.jcl").read_text()
        writing, reading = jcl.split("//STEP030")
        (lineage_root / "FEEJOB.jcl").write_text(
            writing.replace(
                "PROD.FEE.SUMMARY(+1),DISP=(NEW,CATLG)", f"WORK.FEE.SUMMARY,DISP={disp}"
            )
        )
        (lineage_root / "READJOB.jcl").write_text(
            "//READJOB  JOB (ACCT),'READ',CLASS=A\n//STEP030"
            + reading.replace("PROD.FEE.SUMMARY(+1)", "WORK.FEE.SUMMARY")
        )
        answer = CobolTools(workspace(lineage_root)).where_from(
            "FEE-FEE", "READER.cbl"
        )["answer"]
        assert ("WRITER" in answer["programs"]) is joined

    def test_a_scratch_dataset_still_joins_the_steps_of_its_job_issue_442(
        self, lineage_root: Path
    ) -> None:
        jcl = (lineage_root / "FEEJOB.jcl").read_text()
        (lineage_root / "FEEJOB.jcl").write_text(
            jcl.replace("&&FEES,DISP=(NEW,PASS)", "WORK.FEES,DISP=(NEW,PASS)").replace(
                "&&FEES,DISP=(OLD,PASS)", "WORK.FEES,DISP=(OLD,DELETE)"
            )
        )
        answer = CobolTools(workspace(lineage_root)).where_from(
            "FEE-FEE", "READER.cbl"
        )["answer"]
        assert "WRITER" in answer["programs"]
        assert "FEEJOB/WORK.FEES" in answer["datasets"]

    def test_a_scratch_dataset_is_reached_by_its_job_scoped_name_issue_442(
        self, lineage_root: Path
    ) -> None:
        # WORK.FEES lives only while FEEJOB runs, so its reader's input is
        # FEEJOB/WORK.FEES (as a &&TEMP's would be); the bare name is no
        # job's input.
        jcl = (lineage_root / "FEEJOB.jcl").read_text()
        (lineage_root / "FEEJOB.jcl").write_text(
            jcl.replace("&&FEES,DISP=(OLD,PASS)", "&&FEES,DISP=(OLD,DELETE)")
            .replace(
                "PROD.FEE.SUMMARY(+1),DISP=(NEW,CATLG)", "WORK.FEES,DISP=(NEW,PASS)"
            )
            .replace("PROD.FEE.SUMMARY(+1),DISP=SHR", "WORK.FEES,DISP=(OLD,DELETE)")
        )
        tools = CobolTools(workspace(lineage_root))
        bare = tools.value_reach("FEE-FEE", dataset="WORK.FEES")
        assert bare["answer"]["found"] is False
        assert [c["detail"] for c in bare["caveats"]] == ["no job step reads WORK.FEES"]
        scoped = tools.value_reach("FEE-FEE", dataset="FEEJOB/WORK.FEES")["answer"]
        assert (scoped["found"], scoped["program"]) == (True, "READER")
        assert [(r["job"], r["step"]) for r in scoped["runs"]] == [
            ("FEEJOB", "STEP030")
        ]

    def test_depth_zero_stays_in_the_program(self, lineage_root: Path) -> None:
        answer = CobolTools(workspace(lineage_root)).impact_of_change(
            "WS-FEE", "WRITER.cbl", depth=0
        )["answer"]
        assert answer["programs"] == ["WRITER"]
        with pytest.raises(ToolError, match="depth"):
            CobolTools(workspace(lineage_root)).where_from(
                "WS-FEE", "WRITER.cbl", depth=-1
            )

    def test_unbound_files_without_jcl(self, lineage_root: Path) -> None:
        (lineage_root / "FEEJOB.jcl").unlink()
        result = CobolTools(workspace(lineage_root)).impact_of_change(
            "WS-FEE", "WRITER.cbl"
        )
        assert result["answer"]["programs"] == ["SUBPGM", "WRITER"]
        details = " ".join(c["detail"] for c in result["caveats"])
        assert "no JCL under the root binds them" in details

    def test_every_program_declaring_the_name(self, lineage_root: Path) -> None:
        # No file: the name in every program, here WRITER's and READER's.
        answer = CobolTools(workspace(lineage_root)).impact_of_change("WS-FEE")[
            "answer"
        ]
        assert answer["kind"] == "field"
        assert {"READER", "WRITER"} <= set(answer["programs"])

    def test_unknown_field_suggests(self, lineage_root: Path) -> None:
        answer = CobolTools(workspace(lineage_root)).where_from(
            "WS-FEEE", "WRITER.cbl"
        )["answer"]
        assert answer["found"] is False
        assert "WS-FEE" in answer["suggestions"]

    def test_a_member_asked_as_a_field_gets_a_hint(self, root: Path) -> None:
        answer = with_copybooks(root).impact_of_change("CUSTREC", "COPYREPL.cbl")[
            "answer"
        ]
        assert answer["found"] is False
        assert "copybook member" in answer["hint"]

    def test_an_unknown_field_gets_no_member_hint(self, root: Path) -> None:
        answer = with_copybooks(root).impact_of_change("NOSUCH", "COPYREPL.cbl")[
            "answer"
        ]
        assert "hint" not in answer

    def test_a_duplicate_program_caveat_only_where_it_is_reached(
        self, lineage_root: Path
    ) -> None:
        (lineage_root / "DUP1.cbl").write_text(CLONE.format(name="DUPPROG"))
        (lineage_root / "DUP2.cbl").write_text(CLONE.format(name="DUPPROG"))
        tools = CobolTools(workspace(lineage_root))
        unrelated = tools.impact_of_change("WS-FEE", "WRITER.cbl")
        assert not [c for c in unrelated["caveats"] if "DUPPROG" in c["detail"]]
        related = tools.impact_of_change("WS-A", "DUP1.cbl")
        assert [c for c in related["caveats"] if "DUPPROG" in c["detail"]]

    def test_lines_inside_an_expanded_program(self, tmp_path: Path) -> None:
        (tmp_path / "copy").mkdir()
        (tmp_path / "copy" / "FIELDREC.cpy").write_text(FIELDREC)
        (tmp_path / "USESREC.cbl").write_text(USESREC)
        tools = CobolTools(workspace(tmp_path, copybook_path=(str(tmp_path / "copy"),)))
        answer = tools.impact_of_change("CPY-A", "USESREC.cbl")["answer"]
        (moved,) = [h for h in answer["hits"] if h["field"] == "WS-OUT"]
        # The expanded listing is five lines longer than the file: the
        # location is the MOVE in the file on disk, not in the listing.
        assert moved["location"] == {"file": "USESREC.cbl", "line": 9}

    def test_blank_names_are_refused(self, root: Path) -> None:
        tools = CobolTools(workspace(root))
        with pytest.raises(ToolError):
            tools.impact_of_change("  ")
        with pytest.raises(ToolError):
            tools.where_from(" ")
        with pytest.raises(ToolError):
            tools.callers_of(None, " ")


# -- codebase_overview -----------------------------------------------------------


class TestCodebaseOverview:
    def test_the_enterprise_samples(self, root: Path) -> None:
        result = with_copybooks(root).codebase_overview()
        answer = result["answer"]
        assert answer["index"]["program_files"] == 22
        assert answer["index"]["failed_files"] == 0
        rows = {r["program"]: r for r in answer["programs"]}
        assert rows["LOGGER"]["contained"] is True
        assert rows["LOGGER"]["called_by"] == 2
        assert rows["ACCOUNT"]["unit_kind"] == "CLASS"
        external = {e["program"]: e for e in answer["call_graph"]["not_in_workspace"]}
        assert external["CBLTDLI"]["called_by"] == ["IMSDLIB", "IMSMPP"]
        # A nested program is graphed under its container (#532).
        assert ["SUBPROG/FACTORL"] in answer["call_graph"]["cycles"]
        assert "BATCHSEQ" in answer["call_graph"]["entry_programs"]
        assert answer["copybooks"]["most_used"][0]["member"] == "SQLCA"
        assert sum(answer["health"]["grades"].values()) == len(answer["programs"])
        worst = answer["health"]["worst"]
        assert worst == sorted(worst, key=lambda u: -u["score"])

    def test_duplicated_paragraphs_across_programs(self, tmp_path: Path) -> None:
        for name in ("CLONEA", "CLONEB", "CLONEC"):
            (tmp_path / f"{name}.cbl").write_text(CLONE.format(name=name))
        answer = CobolTools(workspace(tmp_path)).codebase_overview(limit=2)["answer"]
        (group,) = answer["duplicated_code"]["groups"]
        assert group["clone_type"] == "TYPE_1"
        assert group["member_count"] == 3
        assert len(group["members"]) == 2
        for member in group["members"]:
            assert member["paragraph"] == "2000-TOTALS"
            assert "2000-TOTALS." in line_of(tmp_path, member["location"])

    def test_a_copybook_body_under_each_programs_own_header_is_not_a_clone(
        self, tmp_path: Path
    ) -> None:
        """#470 through the MCP index: each program writes the header and
        copies in only the body, so the statements live in one file."""
        (tmp_path / "copy").mkdir()
        (tmp_path / "copy" / "BODY.cpy").write_text(
            "           MOVE 1 TO WS-A\n"
            "           ADD WS-A TO WS-B\n"
            "           MULTIPLY 2 BY WS-B\n"
            "           DISPLAY WS-B.\n"
        )
        own_header = CLONE.replace(
            "           MOVE 1 TO WS-A\n"
            "           ADD WS-A TO WS-B\n"
            "           MULTIPLY 2 BY WS-B\n"
            "           DISPLAY WS-B.\n",
            "           COPY BODY.\n",
        )
        for name in ("BODYA", "BODYB"):
            (tmp_path / f"{name}.cbl").write_text(own_header.format(name=name))
        tools = CobolTools(workspace(tmp_path, copybook_path=(str(tmp_path / "copy"),)))
        answer = tools.codebase_overview()["answer"]
        assert answer["duplicated_code"]["groups"] == []

    def test_calls_count_resolved_targets(self, tmp_path: Path) -> None:
        (tmp_path / "DYNCALL.cbl").write_text(
            DYNAMIC.replace(
                "           ACCEPT WS-ANY\n           CALL WS-ANY\n",
                "           MOVE 'OTHER' TO WS-PGM\n           CALL WS-PGM\n",
            )
        )
        for name in ("SUBPROG", "OTHER"):
            (tmp_path / f"{name}.cbl").write_text(CLONE.format(name=name))
        answer = CobolTools(workspace(tmp_path)).codebase_overview()["answer"]
        rows = {r["program"]: r for r in answer["programs"]}
        assert rows["DYNCALL"]["calls"] == 2
        assert rows["SUBPROG"]["called_by"] == 1
        assert rows["OTHER"]["called_by"] == 1

    def test_limit_truncates_with_totals(self, root: Path) -> None:
        result = CobolTools(workspace(root)).codebase_overview(limit=3)
        assert len(result["answer"]["programs"]) == 3
        truncated = {t["field"]: t for t in result["truncated"]}
        assert truncated["programs"]["total"] == 34


class TestOtherSources:
    """A CALL into assembler (or PL/I, BMS, ...) under the root is a call
    into the workspace, not to a missing program. Here in macro-library
    members (``.mac``), which no parser reads; the PL/I and assembler
    programs a sibling parser reads are in test_mcp_languages.py."""

    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        (tmp_path / "MAINP.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MAINP.\n"
            "       PROCEDURE DIVISION.\n"
            '           CALL "COBDATFT"\n'
            '           CALL "MVSWAIT"\n'
            '           CALL "GONE"\n'
            "           GOBACK.\n"
        )
        (tmp_path / "asm").mkdir()
        (tmp_path / "asm" / "DATEUTIL.mac").write_text(
            "* not a label CSECT\nCOBDATFT CSECT\n         ENTRY DATEALT\n         END\n"
        )
        (tmp_path / "asm" / "MVSWAIT.mac").write_text("         BR 14\n")
        return tmp_path

    def test_names_come_from_stem_csect_and_entry(self, root: Path) -> None:
        names = workspace(root).other_sources()
        assert {"DATEUTIL", "COBDATFT", "DATEALT", "MVSWAIT"} <= set(names)
        assert "NOT" not in names
        assert names["COBDATFT"][0][1] == "assembler"

    def test_overview_does_not_call_them_missing(self, root: Path) -> None:
        answer = CobolTools(workspace(root)).codebase_overview()["answer"]
        graph = answer["call_graph"]
        assert [r["program"] for r in graph["not_in_workspace"]] == ["GONE"]
        present = {r["program"]: r for r in graph["in_workspace_not_analyzed"]}
        assert set(present) == {"COBDATFT", "MVSWAIT"}
        assert present["COBDATFT"]["sources"] == [
            {"file": "asm/DATEUTIL.mac", "language": "assembler"}
        ]
        assert answer["index"]["other_sources_not_analyzed"] == {"assembler macro": 2}

    def test_program_callers_point_at_the_source(self, root: Path) -> None:
        answer = CobolTools(workspace(root)).callers_of(None, "COBDATFT")["answer"]
        assert answer["sources_not_analyzed"][0]["file"] == "asm/DATEUTIL.mac"
        assert "assembler" in answer["note"]
        gone = CobolTools(workspace(root)).callers_of(None, "GONE")["answer"]
        assert "external to this workspace" in gone["note"]


def test_a_note_with_native_windows_paths_is_relativized(monkeypatch) -> None:
    # A library note built from Windows paths (C:\root\src\X.cpy) loses the
    # root and names the file with "/", like every location.
    from types import SimpleNamespace

    from lucille.workspace.agent.tools import common

    root = Path("/w/root")
    tools = SimpleNamespace(workspace=SimpleNamespace(root=root))
    monkeypatch.setattr(common.os, "sep", "\\")
    # str(root) is \w\root on Windows, /w/root here.
    note = f"{root}\\src\\copybooks\\CUSTREC.cpy: data item(s) :PFX:-ID"
    assert common.BaseTools._relative(tools, note) == (  # type: ignore[arg-type]
        "src/copybooks/CUSTREC.cpy: data item(s) :PFX:-ID"
    )
    monkeypatch.undo()
    assert common.BaseTools._relative(tools, "/w/root/src/A.cpy: x") == "src/A.cpy: x"  # type: ignore[arg-type]
