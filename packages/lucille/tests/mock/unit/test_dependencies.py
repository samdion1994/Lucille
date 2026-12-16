"""design/mock/2026-11-26-floorplan-mock-picker-design.md: `lu mock
dependencies` (grouping boundary sites into the things a user mocks or keeps
real) and `lu mock generate --real-file`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.mock.analysis.dependencies import _file_real_reason, ddname_of_assign
from lucille.mock.cli import _common
from lucille.mock.cli.main import main
from lucille.mock.cli.parser import build_parser
from lucille.mock.dsl.generator import dli_interfaces
from lucille.mock.engine import generate_suite as generate_suite_module
from lucille.mock.project.discovery import sibling_source
from lucille.mock.runner.jobs import JobPackError, _generate_args

_EXAMPLES = Path(__file__).resolve().parents[3] / "examples/mock"
_INVUPDT = _EXAMPLES / "invupdt" / "INVUPDT.cbl"
_ORACLEMIX = _EXAMPLES / "oraclemix" / "src"

#: Every kind the list folds into, and the shapes that stay mocked: an
#: relative file, a SORT work file, a dynamic CALL, EXEC CICS, an ACCEPT.
_MIXED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MIXED.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO UT-S-INFILE
               ORGANIZATION IS SEQUENTIAL.
           SELECT OUT-FILE ASSIGN TO OUTFILE
               ORGANIZATION IS SEQUENTIAL.
           SELECT KEY-FILE ASSIGN TO KEYFILE
               ORGANIZATION IS RELATIVE
               ACCESS MODE IS RANDOM
               RELATIVE KEY IS WS-RRN.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC            PIC X(20).
       FD  OUT-FILE.
       01  OUT-REC           PIC X(20).
       FD  KEY-FILE.
       01  KEY-REC.
           05  KEY-ID        PIC X(5).
           05  KEY-DATA      PIC X(15).
       WORKING-STORAGE SECTION.
       01  WS-RRN            PIC 9(4) VALUE 1.
       01  WS-PGM            PIC X(8) VALUE 'SUBPGM'.
       01  WS-ANSWER         PIC X.
       01  WS-EOF            PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           OPEN I-O KEY-FILE
           READ IN-FILE AT END MOVE 'Y' TO WS-EOF END-READ
           MOVE IN-REC TO KEY-ID
           READ KEY-FILE INVALID KEY CONTINUE END-READ
           WRITE OUT-REC FROM IN-REC
           CALL 'HELPER' USING WS-ANSWER
           CALL 'HELPER'
           CALL WS-PGM
           EXEC CICS RETURN END-EXEC
           ACCEPT WS-ANSWER
           CLOSE IN-FILE OUT-FILE KEY-FILE
           GOBACK.
"""


def _listed(capsys, *argv: str) -> tuple[int, dict]:
    code = main(["dependencies", *argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def _by_id(document: dict) -> dict[str, dict]:
    return {d["id"]: d for d in document["dependencies"]}


@pytest.fixture
def mixed(tmp_path: Path) -> Path:
    (tmp_path / "MIXED.cbl").write_text(_MIXED)
    (tmp_path / "HELPER.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. HELPER.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    return tmp_path / "MIXED.cbl"


def test_one_entry_per_thing_decided(mixed: Path, capsys) -> None:
    code, doc = _listed(capsys, str(mixed))
    assert code == 0
    deps = _by_id(doc)
    assert doc["programId"] == "MIXED"
    # Two CALLs of one program are one choice.
    assert deps["call:HELPER"]["sites"] == 2
    assert deps["call:HELPER"]["real"] == {"source": "HELPER.cbl"}
    # The file, whatever is done to it, is one entry; a WRITE keyed by its
    # record still lands on the file.
    assert deps["file:OUT-FILE"]["operations"] == ["OPEN OUTPUT", "WRITE", "CLOSE"]
    assert deps["file:IN-FILE"]["dd"] == "INFILE"
    assert deps["file:IN-FILE"]["records"] == ["IN-REC"]
    assert set(deps) >= {"dyncall:WS-PGM", "accept:WS-ANSWER"}
    assert any(i.startswith("cics:") for i in deps)
    # GOBACK is judged per case, never listed as a choice or as unsupported.
    assert doc["unsupported"] == []


def test_what_cannot_be_real_says_why(mixed: Path, capsys) -> None:
    _code, doc = _listed(capsys, str(mixed))
    deps = _by_id(doc)
    assert "RELATIVE" in deps["file:KEY-FILE"]["real"]["reason"]
    assert "dynamic CALL" in deps["dyncall:WS-PGM"]["real"]["reason"]
    assert "ACCEPT" in deps["accept:WS-ANSWER"]["real"]["reason"]
    cics = next(d for d in doc["dependencies"] if d["kind"] == "cics")
    assert "CICS" in cics["real"]["reason"]
    assert cics["directive"].startswith("MOCK CICS")


def test_files_closed_together_with_one_that_cannot_be_real_stay_mocked(
    mixed: Path, capsys
) -> None:
    # CLOSE IN-FILE OUT-FILE KEY-FILE runs once for all three, and KEY-FILE
    # (relative) cannot be real, so neither can the other two.
    _code, doc = _listed(capsys, str(mixed))
    deps = _by_id(doc)
    assert "KEY-FILE" in deps["file:IN-FILE"]["real"]["reason"]
    assert set(deps["file:IN-FILE"]["partners"]) == {"OUT-FILE", "KEY-FILE"}
    assert "--real-file" not in doc["command"]
    assert doc["command"][:3] == ["mock", "generate", mixed.as_posix()]
    assert doc["command"][3:] == ["--real", f"{mixed.parent.as_posix()}/HELPER.cbl"]


def test_example_program_with_mq_sql_accept_and_partnered_files(capsys) -> None:
    code, doc = _listed(capsys, str(_INVUPDT))
    assert code == 0
    deps = _by_id(doc)
    assert list(deps) == [
        "call:MQPUT",
        "file:INV-FILE",
        "file:RPT-FILE",
        "sql:57",
        "accept:WS-CONFIRM",
    ]
    assert deps["call:MQPUT"]["mq"] is True
    assert "MQ" in deps["call:MQPUT"]["real"]["reason"]
    assert deps["sql:57"]["name"] == "UPDATE INVENTORY"
    assert deps["sql:57"]["tables"] == ["INVENTORY"]
    assert deps["file:INV-FILE"]["real"] == {}
    assert deps["file:INV-FILE"]["partners"] == ["RPT-FILE"]
    assert deps["file:INV-FILE"]["organization"] == "LINE SEQUENTIAL"


def test_dli_interface_and_sibling_sources(capsys) -> None:
    code, doc = _listed(
        capsys, str(_ORACLEMIX / "PRTINQ.cbl"), "--copybook-path", str(_ORACLEMIX)
    )
    assert code == 0
    deps = _by_id(doc)
    assert "IMS DL/I interface" in deps["call:CBLTDLI"]["real"]["reason"]
    assert deps["call:PRTSTK"]["real"] == {"source": "PRTSTK.cbl"}
    assert deps["call:CBLTDLI"]["lines"] == [43, 67]


def test_unresolved_copybook_is_a_problem_and_exit_1(capsys, tmp_path) -> None:
    program = tmp_path / "CUSTEXT.cbl"
    program.write_text((_ORACLEMIX / "CUSTEXT.cbl").read_text())
    code, doc = _listed(capsys, str(program))
    assert code == 1
    assert doc["problems"][0]["code"] == "UNRESOLVED_COPYBOOK"
    assert doc["dependencies"]  # still listed


def test_text_output_ends_with_the_generate_command(capsys) -> None:
    assert main(["dependencies", str(_INVUPDT)]) == 0
    out = capsys.readouterr().out
    assert "file:INV-FILE" in out
    assert "(together with RPT-FILE)" in out
    assert "mocked: EXEC SQL is always mocked" in out
    assert out.rstrip().splitlines()[-1].strip() == (
        f"lu mock generate {_INVUPDT.as_posix()} "
        "--real-file INV-FILE --real-file RPT-FILE"
    )


def test_generate_command_carries_the_copybook_folders(capsys, tmp_path) -> None:
    # CUSTEXT COPYs from src/: without the folder, generate refuses it.
    program = _ORACLEMIX / "CUSTEXT.cbl"
    flags = ["--copybook-path", str(_ORACLEMIX), "--extra-copybook-path", "more"]
    code, doc = _listed(capsys, str(program), *flags)
    assert code == 0
    assert doc["command"][:7] == ["mock", "generate", program.as_posix(), *flags]
    assert ["--real", f"{_ORACLEMIX.as_posix()}/CUSTFMT.cbl"] == doc["command"][7:9]
    assert main(["dependencies", str(program), *flags]) == 0
    out = capsys.readouterr().out
    # The --real a line suggests is a path from here, as in the command.
    assert f"real with --real {_ORACLEMIX.as_posix()}/CUSTFMT.cbl" in out
    last = out.splitlines()[-1]
    assert f"--copybook-path {_ORACLEMIX} --extra-copybook-path more" in last


def test_copybook_folders_from_the_config_are_not_repeated(
    capsys, tmp_path, monkeypatch
) -> None:
    # generate reads the project config itself.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cpy").mkdir()
    (tmp_path / "lucille.toml").write_text('[mock]\ncopybook_path = ["cpy"]\n')
    program = tmp_path / "INVUPDT.cbl"
    program.write_text(_INVUPDT.read_text())
    code, doc = _listed(capsys, "INVUPDT.cbl")
    assert code == 0
    assert doc["command"][:4] == ["mock", "generate", "INVUPDT.cbl", "--real-file"]


def test_a_dynamic_call_that_reaches_only_mq(tmp_path, capsys) -> None:
    program = tmp_path / "DYNMQ.cbl"
    program.write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. DYNMQ.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01  WS-MQ   PIC X(8) VALUE 'MQPUT'.\n"
        "       01  WS-H    PIC S9(9) COMP.\n"
        "       PROCEDURE DIVISION.\n           CALL WS-MQ USING WS-H\n"
        "           GOBACK.\n"
    )
    _code, doc = _listed(capsys, str(program))
    entry = _by_id(doc)["dyncall:WS-MQ"]
    assert entry["mq"] is True
    assert "MQ entry point" in entry["real"]["reason"]


_REPORTS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RPTW.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT RPT-FILE ASSIGN TO RPTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  RPT-FILE
           REPORTS ARE RPT-A RPT-B.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X.
       REPORT SECTION.
       RD  RPT-A.
       01  DET-A TYPE DETAIL.
           05  LINE PLUS 1.
               10  COLUMN 1 PIC X SOURCE WS-X.
       RD  RPT-B.
       01  DET-B TYPE DETAIL.
           05  LINE PLUS 1.
               10  COLUMN 1 PIC X SOURCE WS-X.
       PROCEDURE DIVISION.
           OPEN OUTPUT RPT-FILE
           INITIATE RPT-A RPT-B
           GENERATE DET-A
           TERMINATE RPT-A RPT-B
           CLOSE RPT-FILE
           GOBACK.
"""


def test_report_writer_lists_every_report(tmp_path, capsys) -> None:
    program = tmp_path / "RPTW.cbl"
    program.write_text(_REPORTS)
    _code, doc = _listed(capsys, str(program))
    deps = _by_id(doc)
    assert [i for i in deps if not i.startswith("file:")] == [
        "initiate:RPT-A",
        "initiate:RPT-B",
        "generate:DET-A",
        "terminate:RPT-A",
        "terminate:RPT-B",
    ]
    assert deps["terminate:RPT-B"]["operations"] == ["TERMINATE"]
    assert "Report Writer TERMINATE" in deps["terminate:RPT-B"]["real"]["reason"]


def test_statement_ids_use_the_program_line(tmp_path, capsys) -> None:
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cpy" / "WSREC.cpy").write_text(
        "       01  WS-A PIC X.\n       01  WS-B PIC X.\n       01  WS-C PIC X.\n"
    )
    program = tmp_path / "SQLID.cbl"
    program.write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. SQLID.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       COPY WSREC.\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC SQL DELETE FROM RUNLOG END-EXEC\n"
        "           EXEC SQL DELETE FROM AUDIT END-EXEC\n"
        "           GOBACK.\n"
    )
    _code, doc = _listed(capsys, str(program), "--copybook-path", str(tmp_path / "cpy"))
    sql = [d for d in doc["dependencies"] if d["kind"] == "sql"]
    assert [(d["id"], d["lines"]) for d in sql] == [("sql:7", [7]), ("sql:8", [8])]


def test_a_file_with_no_layout_stays_mocked() -> None:
    assert "no record layout" in str(_file_real_reason("GHOST", "SEQUENTIAL", None))


def test_one_lookup_for_a_sibling_source_and_the_dli_interface(tmp_path) -> None:
    (tmp_path / "sub.cbl").write_text("")
    program = tmp_path / "MAIN.cbl"
    found = sibling_source("SUB", program)
    assert found is not None and found.name.lower() == "sub.cbl"
    assert sibling_source("NONE", program) is None
    assert dli_interfaces(["cbltwrap1"]) == {"CBLTDLI", "CEETDLI", "CBLTWRAP1"}


def test_a_job_pack_generate_takes_real_file(tmp_path) -> None:
    (tmp_path / "src").mkdir()
    command = "lu mock generate src/P.cbl --real-file A --real-file B"
    assert _generate_args(tmp_path, command) == [
        "generate",
        "src/P.cbl",
        "--real-file",
        "A",
        "--real-file",
        "B",
    ]
    with pytest.raises(JobPackError, match="not allowed"):
        _generate_args(tmp_path, "lu mock generate src/P.cbl --real-file")


def test_missing_program(capsys, tmp_path) -> None:
    code, doc = _listed(capsys, str(tmp_path / "NOPE.cbl"))
    assert code == 1
    assert "no such file" in doc["error"]
    assert main(["dependencies", str(tmp_path / "NOPE.cbl")]) == 1
    assert "no such file" in capsys.readouterr().out


def test_parse_failure_is_reported(capsys, tmp_path) -> None:
    program = tmp_path / "BAD.cbl"
    program.write_text("this is not cobol\n")
    code, doc = _listed(capsys, str(program))
    assert code == 1
    assert doc["error"]


@pytest.mark.parametrize(
    ("assign", "dd"),
    [
        ("UT-S-INFILE", "INFILE"),
        ('"CUSTIN"', "CUSTIN"),
        ("DA-S-MASTER-IN", "MASTER-IN"),
        ("data/in.txt", None),
        (None, None),
        ("", None),
    ],
)
def test_ddname_of_assign(assign: str | None, dd: str | None) -> None:
    assert ddname_of_assign(assign) == dd


# ---- generate --real-file ----

#: Every example program but the edited copies of oraclemix.
_EXAMPLE_PROGRAMS = sorted(
    p for p in _EXAMPLES.rglob("*.cbl") if "edits" not in p.relative_to(_EXAMPLES).parts
)


def _closed(name: str, partners: dict[str, list[str]]) -> list[str]:
    """*name* and the partners of its partners: what one --real-file set
    must name."""
    out, todo = [name], [name]
    while todo:
        for partner in partners.get(todo.pop(), []):
            if partner not in out:
                out.append(partner)
                todo.append(partner)
    return out


@pytest.mark.parametrize(
    "program", _EXAMPLE_PROGRAMS, ids=lambda p: p.relative_to(_EXAMPLES).as_posix()
)
def test_what_the_list_calls_real_able_is_what_generate_accepts(
    program: Path, capsys
) -> None:
    flags = ["--copybook-path", str(program.parent)]
    _code, doc = _listed(capsys, str(program), *flags)
    files = [d for d in doc.get("dependencies", []) if d["kind"] == "file"]
    if not files:
        return
    args = build_parser().parse_args(["generate", str(program), *flags])
    _common._apply_config_to_args(args, program)
    parsed = generate_suite_module._parsed_program(args, program)
    capsys.readouterr()
    if parsed is None:  # generate refuses the program whatever is real
        return
    result, _lines, surface, _map = parsed
    partners = {d["name"]: d["partners"] for d in files}
    for entry in files:
        args.real_file = _closed(entry["name"], partners)
        accepted, plans = generate_suite_module._checked_real_files(
            args, result.ast, surface
        )
        refusal = capsys.readouterr().out
        assert accepted == ("reason" not in entry["real"]), (entry, refusal)
        if accepted:
            assert plans is not None
            assert {p.file for p in plans} == set(args.real_file)
        else:
            assert entry["real"]["reason"] in refusal


def _generate(tmp_path: Path, *flags: str) -> int:
    return main(
        [
            "generate",
            str(_INVUPDT),
            "-o",
            str(tmp_path / "INVUPDT.cut"),
            "--seed",
            "1",
            *flags,
        ]
    )


def test_real_file_keeps_only_the_named_files_real(tmp_path, capsys) -> None:
    assert (
        _generate(tmp_path, "--real-file", "INV-FILE", "--real-file", "rpt-file") == 0
    )
    cut = (tmp_path / "INVUPDT.cut").read_text()
    assert "USE REAL FILE INV-FILE" in cut
    assert "MOCK SQL" in cut
    assert "--real-file: real files: INV-FILE, RPT-FILE" in capsys.readouterr().out


def test_real_file_needs_its_partner(tmp_path, capsys) -> None:
    assert _generate(tmp_path, "--real-file", "INV-FILE") == 2
    out = capsys.readouterr().out
    assert "shares a statement with RPT-FILE" in out
    assert not (tmp_path / "INVUPDT.cut").exists()


def test_real_file_unknown_file(tmp_path, capsys) -> None:
    assert _generate(tmp_path, "--real-file", "NOPE") == 2
    assert "has no file NOPE (its files: INV-FILE, RPT-FILE)" in capsys.readouterr().out


def test_real_file_refuses_files_that_cannot_be_real(
    mixed: Path, tmp_path, capsys
) -> None:
    _code, doc = _listed(capsys, str(mixed))
    reason = _by_id(doc)["file:KEY-FILE"]["real"]["reason"]
    assert "RELATIVE" in reason
    out = tmp_path / "out.cut"
    code = main(["generate", str(mixed), "-o", str(out), "--real-file", "KEY-FILE"])
    assert code == 2
    # The reason `dependencies` gives, word for word.
    assert f"--real-file: {reason}" in capsys.readouterr().out


def test_a_partner_that_cannot_be_real_is_not_suggested(
    mixed: Path, tmp_path, capsys
) -> None:
    # CLOSE IN-FILE OUT-FILE KEY-FILE: naming KEY-FILE too could never work.
    out = tmp_path / "out.cut"
    argv = ["generate", str(mixed), "-o", str(out)]
    code = main([*argv, "--real-file", "IN-FILE", "--real-file", "OUT-FILE"])
    assert code == 2
    said = capsys.readouterr().out
    assert "IN-FILE shares a statement with KEY-FILE, which cannot be real" in said
    assert "--real-file KEY-FILE" not in said


def test_real_file_is_checked_before_the_fixture_bundle(
    tmp_path, capsys, monkeypatch
) -> None:
    def no_bundle(*_args: object) -> None:
        raise AssertionError("the fixture bundle was generated")

    monkeypatch.setattr(generate_suite_module, "_generated_bundle", no_bundle)
    assert _generate(tmp_path, "--real-file", "NOPE") == 2
    assert "has no file NOPE" in capsys.readouterr().out


def test_real_file_with_real_files_is_a_usage_error(tmp_path, capsys) -> None:
    assert _generate(tmp_path, "--real-file", "INV-FILE", "--real-files") == 1
    assert "not valid together with --real-files" in capsys.readouterr().err


def test_real_file_with_per_paragraph(tmp_path, capsys) -> None:
    code = _generate(
        tmp_path,
        "--real-file",
        "INV-FILE",
        "--real-file",
        "RPT-FILE",
        "--per-paragraph",
    )
    assert code == 2
    assert "--real-file needs scenario cases" in capsys.readouterr().out
