"""PL/I and assembler programs in the cross-program tools, read through the
sibling parsers (lucille.pl1 and lucille.asm), over tests/cobol/samples/mixed/: a
PL/I driver CALLs a COBOL subprogram, both CALL an assembler routine (the
COBOL one through its ENTRY name), and JCL runs the driver and the routine.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.agent import CobolTools, ToolError, Workspace
from lucille.workspace.agent.facts import FactsStore
from lucille.workspace.agent.languages import languages_index, read_facts

MIXED = Path(__file__).resolve().parents[2] / "cobol" / "samples" / "mixed"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    target = tmp_path / "mixed"
    shutil.copytree(MIXED, target)
    return target


@pytest.fixture
def tools(root: Path) -> CobolTools:
    return CobolTools(Workspace(root))


class TestFacts:
    def test_pli_calls_keep_the_real_program_of_an_alias(self, root: Path) -> None:
        facts = read_facts(Workspace(root), root / "PAYDRV.pli")
        assert facts.language == "PL/I"
        assert facts.program_id == "PAYDRV"
        rows = {r["program"]: r for r in facts.calls}
        # LOGIT is a local alias of PAYLOG; the internal SUMMARY is no call.
        assert set(rows) == {"PAYCALC", "PAYLOG", "DATERTN"}
        assert rows["PAYLOG"]["local_name"] == "LOGIT"
        assert rows["PAYCALC"]["sites"] == [
            {"location": {"file": "PAYDRV.pli", "line": 7}}
        ]
        assert facts.includes[0]["member"] == "PAYREC"
        assert [s["name"] for s in facts.sections] == ["PAYDRV", "SUMMARY"]

    def test_assembler_names_calls_and_services(self, root: Path) -> None:
        facts = read_facts(Workspace(root), root / "DATERTN.asm")
        assert facts.program_id == "DATERTN"
        assert facts.entries == ["DATECONV"]
        assert [(r["program"], r["via"]) for r in facts.calls] == [("AUDITLOG", "LINK")]
        assert facts.includes == [
            {"member": "DATEREGS", "location": {"file": "DATERTN.asm", "line": 5}}
        ]
        assert facts.services[0]["kind"] == "MQ"
        assert facts.services[0]["target"] == "MQPUT"

    def test_assembler_eploc_and_cics_link(self, tmp_path: Path) -> None:
        (tmp_path / "LNK.asm").write_text(
            "LNK      CSECT\n"
            "         XCTL  EPLOC=PGMNAME\n"
            "         EXEC  CICS LINK PROGRAM('CICSPGM')\n"
            "         EXEC  CICS XCTL PROGRAM(WSPGM)\n"
            "PGMNAME  DC    CL8'DYNPGM'\n"
            "         END\n"
        )
        facts = read_facts(Workspace(tmp_path), tmp_path / "LNK.asm")
        rows = {r["via"]: r for r in facts.calls}
        assert rows["XCTL"]["dynamic"] is True
        assert rows["XCTL"]["candidates"] == ["DYNPGM"]
        assert rows["XCTL"]["candidates_complete"] is True
        assert rows["EXEC CICS LINK"]["program"] == "CICSPGM"
        assert rows["EXEC CICS LINK"]["dynamic"] is False
        assert rows["EXEC CICS XCTL"]["dynamic"] is True
        assert rows["EXEC CICS XCTL"]["candidates_complete"] is False

    def test_assembler_failing_statement_keeps_the_rest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # #74: a statement that raises (an unreadable macro member) costs that
        # statement, with a caveat, not every call in the file.
        from lucille.asm import api as asm_api

        class Flaky(asm_api.MacroLibrary):
            def load(self, name: str) -> str | None:
                if name.upper() == "FLAKY":
                    raise OSError("member FLAKY unreadable")
                return None

        real_parse = asm_api.parse_hlasm

        def parse_with_flaky_library(*args: object, **kwargs: object) -> object:
            return real_parse(*args, macro_library=Flaky(), **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(asm_api, "parse_hlasm", parse_with_flaky_library)
        (tmp_path / "PGM.asm").write_text(
            "PGM      CSECT\n"
            "         CALL  FIRST\n"
            "         FLAKY X\n"
            "         CALL  SECOND\n"
            "         END   PGM\n"
        )
        facts = read_facts(Workspace(tmp_path), tmp_path / "PGM.asm")
        assert facts.failed is None
        assert [r["program"] for r in facts.calls] == ["FIRST", "SECOND"]
        assert [c.kind for c in facts.caveats] == ["partial-parse"]

    def test_assembler_limits_say_macros_are_expanded(self) -> None:
        from lucille.workspace.agent import languages

        assert "macros are not expanded" not in languages.LIMITS["assembler"]

    def test_a_pli_lexer_problem_is_a_caveat(self, tmp_path: Path) -> None:
        (tmp_path / "OPEN.pli").write_text(
            "OPEN: PROC;\n  CALL A;\n  X = 'never closed;\n  CALL B;\nEND OPEN;\n"
        )
        facts = read_facts(Workspace(tmp_path), tmp_path / "OPEN.pli")
        assert any(
            "lexer problem" in caveat.detail and "Unterminated string" in caveat.detail
            for caveat in facts.caveats
        ), facts.caveats

    def test_a_pli_stray_character_is_no_caveat(self, tmp_path: Path) -> None:
        # The stray note says what was skipped; no statement is missing.
        (tmp_path / "PAD.pli").write_text(
            "PAD: PROC;\n  CALL A;\n?\n  CALL B;\nEND PAD;\n\0\0\0\n"
        )
        facts = read_facts(Workspace(tmp_path), tmp_path / "PAD.pli")
        assert [r["program"] for r in facts.calls] == ["A", "B"]
        assert facts.caveats == []

    def test_index_reuses_unchanged_files(self, root: Path) -> None:
        workspace = Workspace(root)
        first = languages_index(workspace)
        (root / "PAYCALC.cbl").touch()  # not a PL/I / assembler source
        (root / "NEW.pli").write_text(" NEW: PROC OPTIONS(MAIN); END NEW;\n")
        second = languages_index(workspace)
        assert second is not first
        old = {s.path: s for s in first.sources}
        kept = [s for s in second.sources if s.path in old]
        assert all(s is old[s.path] for s in kept)
        assert any(s.program_id == "NEW" for s in second.sources)


class TestCallGraph:
    def test_overview_covers_every_language(self, tools: CobolTools) -> None:
        answer = tools.codebase_overview()["answer"]
        assert answer["index"]["program_units_by_language"] == {
            "COBOL": 1,
            "PL/I": 1,
            "assembler": 1,
        }
        rows = {r["program"]: r for r in answer["programs"]}
        assert rows["PAYDRV"]["language"] == "PL/I"
        assert "language" not in rows["PAYCALC"]
        # PAYDRV -> PAYCALC, PAYDRV -> DATERTN, PAYCALC -> DATECONV (an
        # ENTRY of DATERTN), so DATERTN is called by both.
        assert rows["DATERTN"]["called_by"] == 2
        assert rows["PAYDRV"]["calls"] == 3
        graph = answer["call_graph"]
        assert graph["entry_programs"] == ["PAYDRV"]
        missing = {r["program"] for r in graph["not_in_workspace"]}
        assert missing == {"AUDITLOG", "PAYLOG"}
        assert graph["in_workspace_not_analyzed"] == []

    def test_cycles_cross_languages(self, root: Path) -> None:
        (root / "DATERTN.asm").write_text(
            "DATERTN  CSECT\n         CALL  PAYDRV\n         END\n"
        )
        answer = CobolTools(Workspace(root)).codebase_overview()["answer"]
        assert ["DATERTN", "PAYDRV"] in answer["call_graph"]["cycles"]

    def test_callers_of_an_assembler_routine(self, tools: CobolTools) -> None:
        answer = tools.callers_of(None, "DATERTN")["answer"]
        assert answer["declared_in"] == [
            {"file": "DATERTN.asm", "language": "assembler"}
        ]
        callers = {c["program"]: c for c in answer["callers"]}
        assert callers["PAYDRV"]["language"] == "PL/I"
        assert callers["PAYDRV"]["location"] == {"file": "PAYDRV.pli", "line": 9}
        assert callers["PAYCALC"]["entry"] == "DATECONV"
        assert "note" not in answer

    def test_callers_of_a_cobol_program_from_pli(self, tools: CobolTools) -> None:
        answer = tools.callers_of(None, "PAYCALC")["answer"]
        assert answer["calling_programs"] == ["PAYDRV"]

    def test_callers_of_with_a_pli_file(self, tools: CobolTools) -> None:
        answer = tools.callers_of("PAYDRV.pli", "PAYCALC")["answer"]
        assert answer["kind"] == "program"
        assert answer["calling_programs"] == ["PAYDRV"]

    def test_claims(self, tools: CobolTools) -> None:
        results = tools.check_claims(
            [
                {"kind": "calls", "subject": "PAYDRV", "object": "PAYCALC"},
                {"kind": "calls", "subject": "PAYCALC", "object": "DATERTN"},
                {"kind": "copies", "subject": "DATERTN", "object": "DATEREGS"},
                {"kind": "calls", "subject": "DATERTN", "object": "PAYDRV"},
            ]
        )["answer"]["results"]
        verdicts = [r["verdict"] for r in results]
        assert verdicts == ["confirmed", "confirmed", "confirmed", "contradicted"]
        assert results[2]["evidence"] == [{"file": "DATERTN.asm", "line": 5}]

    def test_an_included_member(self, root: Path) -> None:
        # The PL/I member, and a COBOL copybook of the same name that a PL/I
        # %INCLUDE never reads.
        (root / "include").mkdir()
        (root / "include" / "PAYREC.inc").write_text(" DCL 1 PAYREC;\n")
        (root / "PAYREC.cpy").write_text("       01 PAYREC PIC X.\n")
        answer = CobolTools(Workspace(root)).impact_of_change("PAYREC")["answer"]
        assert answer["found"] is True
        assert answer["included_by_other_languages"] == [
            {
                "program": "PAYDRV",
                "file": "PAYDRV.pli",
                "language": "PL/I",
                "member_files": ["include/PAYREC.inc"],
                "include_sites": [{"file": "PAYDRV.pli", "line": 3}],
            }
        ]
        # No COBOL program copies PAYREC.cpy: one file spells the layout.
        assert "member_files_to_change" not in answer
        assert answer["coverage"]["files_read"] == {
            "COBOL": 1,
            "PL/I": 1,
            "assembler": 1,
        }


class TestBrief:
    def test_pli_brief(self, tools: CobolTools) -> None:
        result = tools.program_brief("PAYDRV.pli")
        answer = result["answer"]
        assert answer["language"] == "PL/I"
        assert answer["program_id"] == "PAYDRV"
        assert [p["name"] for p in answer["procedures"]] == ["PAYDRV", "SUMMARY"]
        assert answer["called_by"] == []
        # Not CALLed, but run: the brief names the step, not a guess.
        assert answer["run_by"] == [
            {
                "job": "PAYJOB",
                "step": "STEP1",
                "file": "PAYJOB.jcl",
                "location": {"file": "PAYJOB.jcl", "line": 2},
            }
        ]
        assert "note" not in answer
        assert any("DECLARE FILE" in c["detail"] for c in result["caveats"])

    def test_assembler_brief(self, tools: CobolTools) -> None:
        answer = tools.program_brief("DATERTN.asm")["answer"]
        assert answer["also_called_as"] == ["DATECONV"]
        assert answer["sections"] == [{"name": "DATERTN", "kind": "CSECT"}]
        assert answer["services"] == {"MQ": {"MQPUT": 1}}
        assert answer["called_by"] == ["PAYCALC", "PAYDRV"]

    def test_cobol_only_tools_say_so(self, tools: CobolTools) -> None:
        with pytest.raises(ToolError, match="PL/I source, not COBOL"):
            tools.explain_symbol("PAYDRV.pli", "EMP_COUNT")
        with pytest.raises(ToolError, match="assembler source, not COBOL"):
            tools.lint("DATERTN.asm")

    def test_read_source_reads_them(self, tools: CobolTools) -> None:
        answer = tools.read_source("DATERTN.asm", 3, 0, 0)["answer"]
        assert answer["lines"] == [{"line": 3, "text": "         ENTRY DATECONV"}]


class TestJcl:
    def test_jobs_running_names_the_source(self, tools: CobolTools) -> None:
        result = tools.jobs_running("DATERTN")
        assert result["answer"]["source"] == {
            "program_id": "DATERTN",
            "file": "DATERTN.asm",
            "language": "assembler",
        }
        assert any("DISP alone" in c["effect"] for c in result["caveats"])

    def test_jcl_job_program_sources(self, tools: CobolTools) -> None:
        answer = tools.jcl_job("PAYJOB.jcl")["answer"]
        assert answer["program_sources"] == {
            "PAYDRV": "PAYDRV.pli",
            "DATERTN": "DATERTN.asm",
        }


class TestFailures:
    def test_a_source_that_cannot_be_parsed_is_named(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import lucille.asm.api

        def broken(*args: object, **kwargs: object) -> None:
            raise ValueError("bad source")

        monkeypatch.setattr(lucille.asm.api, "parse_hlasm", broken)
        tools = CobolTools(Workspace(root))
        result = tools.codebase_overview()
        assert "DATERTN" not in {r["program"] for r in result["answer"]["programs"]}
        assert any(
            "DATERTN.asm: ValueError: bad source" in c["detail"]
            for c in result["caveats"]
        )
        with pytest.raises(ToolError, match="cannot read DATERTN.asm as assembler"):
            tools.program_brief("DATERTN.asm")


class TestSiblingParsersLoadLazily:
    def test_suffix_copies_equal_the_packages(self) -> None:
        from lucille.asm import api as asm_api
        from lucille.pl1 import api as pl1_api
        from lucille.workspace.agent import languages

        assert languages.PLI_SOURCE_SUFFIXES == pl1_api.SOURCE_SUFFIXES
        assert languages.ASSEMBLER_SOURCE_SUFFIXES == asm_api.SOURCE_SUFFIXES
        assert languages.MEMBER_SUFFIXES == {
            languages.PLI: pl1_api.MEMBER_SUFFIXES,
            languages.ASSEMBLER: asm_api.MEMBER_SUFFIXES,
        }
        assert languages.LIMITS == {
            languages.PLI: pl1_api.LIMITS,
            languages.ASSEMBLER: asm_api.LIMITS,
        }

    def test_importing_languages_loads_no_sibling_parser(self) -> None:
        import subprocess
        import sys

        code = (
            "import sys, lucille.workspace.agent.languages\n"
            "print(sorted(m for m in sys.modules "
            "if m.startswith(('lucille.pl1', 'lucille.asm'))))"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        ).stdout
        assert out.strip() == "[]"


def cobol(program: str, body: str = "", data: str = "") -> str:
    """A small fixed-format COBOL program."""
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {program}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-PGM               PIC X(8).",
        "       01  WS-AMT               PIC 9(5).",
        *[f"       {line}" for line in data.splitlines() if line],
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        *[f"           {line}" for line in body.splitlines() if line],
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    """Two applications side by side, as in a root holding several repos."""
    root = tmp_path / "shop"
    # bank: BATCH CALLs DATERTN statically; MENU CALLs through WS-PGM,
    # whose value is read at run time (so not traced), and names DATERTN.
    write(root, "bank/cbl/BATCH.cbl", cobol("BATCH", "CALL 'DATERTN' USING WS-AMT"))
    write(
        root,
        "bank/cbl/MENU.cbl",
        cobol(
            "MENU",
            "ACCEPT WS-PGM\nCALL WS-PGM",
            "01  WS-NOTE              PIC X(8) VALUE 'DATERTN'.",
        ),
    )
    write(root, "bank/cbl/DATERTN.cbl", cobol("DATERTN"))
    # cards: an untraced dynamic CALL that never names DATERTN.
    write(root, "cards/cbl/ROUTER.cbl", cobol("ROUTER", "ACCEPT WS-PGM\nCALL WS-PGM"))
    write(
        root,
        "bank/jcl/NIGHTLY.jcl",
        "//NIGHTLY  JOB (ACCT),'BANK',CLASS=A\n"
        "//STEP1    EXEC PGM=BATCH\n"
        "//IN       DD DSN=BANK.INPUT,DISP=SHR\n",
    )
    # A JCL file with a gap (a procedure not under the root) that never
    # names BATCH.
    write(
        root,
        "cards/jcl/CARDS.jcl",
        "//CARDS    JOB (ACCT),'CARDS',CLASS=A\n//STEP1    EXEC MISSPROC\n",
    )
    return root


def make_tools(root: Path, **store: Any) -> CobolTools:
    workspace = Workspace(root)
    if store:
        workspace.facts_store = FactsStore(workspace, **store)
    return CobolTools(workspace)


class TestOtherLanguages:
    def test_mlc_assembler_is_read_and_its_twin_named(self, shop: Path) -> None:
        write(
            shop,
            "bank/assembler/DATERTN.mlc",
            "DATERTN  CSECT\n         CALL  AUDITLOG\n         END\n",
        )
        result = make_tools(shop).callers_of(None, "DATERTN")
        declared = result["answer"]["declared_in"]
        assert {"file": "bank/assembler/DATERTN.mlc", "language": "assembler"} in (
            declared
        )
        assert {"file": "bank/cbl/DATERTN.cbl"} in declared
        assert any(c["kind"] == "duplicate-declaration" for c in result["caveats"])

    def test_jobs_running_lists_every_source_of_the_name(self, shop: Path) -> None:
        write(shop, "bank/assembler/BATCH.mlc", "BATCH    CSECT\n         END\n")
        result = make_tools(shop).jobs_running("BATCH")
        assert result["answer"]["sources"] == [
            {"file": "bank/assembler/BATCH.mlc", "language": "assembler"},
            {"file": "bank/cbl/BATCH.cbl", "language": "COBOL"},
        ]
        assert any(c["kind"] == "duplicate-declaration" for c in result["caveats"])

    def test_follow_calls_reaches_assembler(self, shop: Path) -> None:
        write(
            shop,
            "bank/assembler/DATERTN.asm",
            "DATERTN  CSECT\n         CALL  AUDITLOG\n         END\n",
        )
        (shop / "bank/cbl/DATERTN.cbl").unlink()
        answer = make_tools(shop).jobs_running("BATCH", follow_calls=True)["answer"]
        assert answer["languages_run"] == ["COBOL", "assembler"]
        calls = {c["program"]: c for c in answer["calls"]}
        assert calls["DATERTN"] == {
            "program": "DATERTN",
            "called_by": "BATCH",
            "via": "CALL",
            "depth": 1,
            "at": "bank/cbl/BATCH.cbl:9",
            "language": "assembler",
            "file": "bank/assembler/DATERTN.asm",
        }
        assert calls["AUDITLOG"]["depth"] == 2
        assert calls["AUDITLOG"]["in_workspace"] is False

    def test_overview_filters_by_language_and_path(self, shop: Path) -> None:
        write(shop, "bank/assembler/DATEASM.asm", "DATEASM  CSECT\n         END\n")
        tools = make_tools(shop)
        answer = tools.codebase_overview(language="asm")["answer"]
        assert [p["program"] for p in answer["programs"]] == ["DATEASM"]
        assert answer["programs_filter"] == {"language": "assembler"}
        assert answer["programs_matched"] == 1
        by_path = tools.codebase_overview(path="cards")["answer"]
        assert [p["program"] for p in by_path["programs"]] == ["ROUTER"]
        globbed = tools.codebase_overview(path="bank/*/BATCH.*")["answer"]
        assert [p["program"] for p in globbed["programs"]] == ["BATCH"]
        with pytest.raises(ToolError, match="unknown language"):
            tools.codebase_overview(language="FORTRAN")
