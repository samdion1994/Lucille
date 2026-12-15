"""Regression tests for the 17 confirmed audit bugs in ``lucille.mock``."""

from __future__ import annotations

import io
import json
import os
import stat
import struct
import sys
import textwrap
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from lucille.mock.analysis.mock_surface import BoundarySite
from lucille.mock.analysis.real_programs import collect_real_specs
from lucille.mock.debug.call_stack import build_generated_c_line_map, synthesize_stack
from lucille.mock.debug.gdb_session import ResultRecord
from lucille.mock.debug.variable_map import BufferLayout, read_variable
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.checks import run_static_checks
from lucille.mock.engine.csv_rows import resolve_csv_rows
from lucille.mock.jobstream.conditions import ConditionError, cond_bypasses, step_runs
from lucille.mock.jobstream.idcams import Idcams
from lucille.mock.jobstream.runner import (
    JobOptions,
    JobRun,
    StubSpec,
    _CatalogSnapshot,
    _StepCatalog,
)
from lucille.mock.jobstream.utilities import (
    SortTerminated,
    control_statements,
    sort_data,
)
from lucille.mock.model import MockCategory
from lucille.mock.mutation.operators import generate_mutants
from lucille.mock.project import copybook_aliases
from lucille.mock.project.config import ConfigError, load_config
from lucille.mock.runner import jobs
from lucille.mock.runner.jobs import JobPackError, extract_pack, run_pack
from lucille.mock.splicer.behaviour import sql_host_variables
from lucille.mock.splicer.injector import build_site_dispatch
from lucille.mock.splicer.insertion import mark_recursive
from lucille.mock.splicer.naming import TallyRegistry
from lucille.mock.splicer.real_files import (
    IndexedFile,
    IndexedKey,
    insert_case_staging,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.argv_engine import ArgvEngine

# ---------------------------------------------------------------------------
# Bug 1: Secret env-var leakage & arbitrary host file staging
# ---------------------------------------------------------------------------


def test_copybook_alias_does_not_expand_or_leak_secret_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "super-secret-runner-token-xyz"
    monkeypatch.setenv("RUNNER_TOKEN", secret)
    project = tmp_path / "proj"
    project.mkdir()
    (project / "lucille.toml").write_text(
        '[mock.copybook_aliases]\nLEAK = "${RUNNER_TOKEN}"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as caught:
        load_config(project)
    assert secret not in str(caught.value)
    assert "${RUNNER_TOKEN}" in str(caught.value)


def test_copybook_alias_rejects_paths_escaping_project_root(tmp_path: Path) -> None:
    outside = tmp_path / "host_secret.txt"
    outside.write_text("TOP SECRET\n", encoding="utf-8")
    project = tmp_path / "proj"
    project.mkdir()

    for bad_path in ("../host_secret.txt", str(outside)):
        (project / "lucille.toml").write_text(
            f"[mock.copybook_aliases]\nEVIL = {bad_path!r}\n",
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="escapes project directory"):
            load_config(project)

    link = project / "link.cpy"
    link.symlink_to(outside)
    (project / "lucille.toml").write_text(
        '[mock.copybook_aliases]\nEVIL = "link.cpy"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="escapes project directory"):
        load_config(project)


def test_runner_scrubs_sensitive_env_vars_and_passes_no_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNNER_TOKEN", "runner-secret-abc")
    monkeypatch.setenv("LUCILLE_RUNNER_TOKEN", "lucille-secret-def")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret-ghi")

    records_path = tmp_path / "invocations.jsonl"
    spy_script = tmp_path / "spy.py"
    spy_script.write_text(
        textwrap.dedent(
            f"""\
            import json, os, sys
            from pathlib import Path
            args = sys.argv[1:]
            with open({str(records_path)!r}, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({{"args": args, "env": sorted(os.environ)}}) + "\\n")
            def after(flag):
                return args[args.index(flag) + 1] if flag in args else None
            if args[0] == "generate":
                Path(after("-o")).write_text("TESTSUITE 's'\\n")
            elif args[0] == "run":
                if after("--record-baseline"):
                    Path(after("--record-baseline")).write_text(json.dumps({{"version": 1}}))
                if after("--json-report"):
                    Path(after("--json-report")).write_text(json.dumps({{"cases": []}}))
            elif args[0] == "job":
                Path(after("--json-report")).write_text(json.dumps({{"steps": []}}))
            """
        ),
        encoding="utf-8",
    )

    manifest = {
        "version": 1,
        "kind": "tests",
        "load_module": "MOD1",
        "copybook_path": "copybooks",
        "suites": [
            {
                "entry": "P1",
                "program": "src/P1.cbl",
                "cut": "tests/P1.cut",
                "generate": "lu mock generate src/P1.cbl",
            }
        ],
        "jobs": [
            {
                "name": "J1",
                "jcl": "jcl/J1.jcl",
                "data": "jobs/J1/data",
                "expected": "jobs/J1/expected",
            }
        ],
    }
    pack = tmp_path / "pack"
    (pack / "src").mkdir(parents=True)
    (pack / "copybooks").mkdir()
    (pack / "jcl").mkdir()
    (pack / "jobs" / "J1" / "expected").mkdir(parents=True)
    (pack / "oracle.json").write_text(json.dumps(manifest), encoding="utf-8")
    (pack / "src" / "P1.cbl").write_text("PROGRAM", encoding="utf-8")
    (pack / "jcl" / "J1.jcl").write_text("//J1 JOB", encoding="utf-8")
    (pack / "lucille.toml").write_text(
        '[mock.copybook_aliases]\nLEAK = "${RUNNER_TOKEN}"\n', encoding="utf-8"
    )

    run_pack(pack, command=[sys.executable, str(spy_script)])
    invocations = [
        json.loads(line)
        for line in records_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [inv["args"][0] for inv in invocations] == ["generate", "run", "job"]
    for inv in invocations:
        assert "--no-config" in inv["args"]
        env_keys = set(inv["env"])
        assert "RUNNER_TOKEN" not in env_keys
        assert "LUCILLE_RUNNER_TOKEN" not in env_keys
        assert "AWS_SECRET_ACCESS_KEY" not in env_keys


# ---------------------------------------------------------------------------
# Bug 2: Path traversal in FROM CSV "<path>"
# ---------------------------------------------------------------------------

_CSV_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CSVSEC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-QTY PIC 9(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CONTINUE.
"""


def test_from_csv_rejects_traversal_absolute_and_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "secret.csv"
    outside.write_text("WS-QTY\n1\n", encoding="utf-8")
    cut_dir = tmp_path / "suite"
    cut_dir.mkdir()
    link = cut_dir / "escape.csv"
    link.symlink_to(outside)

    ast = parse(_CSV_PROGRAM, recovery=FAIL_FAST).ast
    for path_expr in ("../secret.csv", str(outside), "escape.csv"):
        suite = parse_cut(
            'TESTSUITE "s"\nTESTCASE "c"\n'
            '    MOCK CALL "X" ROWS\n'
            f'        FROM CSV "{path_expr}"\n'
            "        TERMINAL ( WS-QTY = 0 )\n"
            "    END-MOCK\n    PERFORM MAIN-PARA\n"
        )
        problems = resolve_csv_rows(suite, cut_dir, ast)
        assert len(problems) == 1
        assert "CSV_ROWS_INVALID" in problems[0]
        assert "escapes test directory" in problems[0]


# ---------------------------------------------------------------------------
# Bug 3: Path traversal in USE REAL CALL "X" FROM "<path>"
# ---------------------------------------------------------------------------


def test_use_real_call_rejects_traversal_and_absolute_paths(tmp_path: Path) -> None:
    outside = tmp_path / "OUTSIDE.cbl"
    outside.write_text("       IDENTIFICATION DIVISION.\n", encoding="utf-8")
    suite_dir = tmp_path / "suite"
    suite_dir.mkdir()
    cut_path = suite_dir / "MAIN.cut"

    for bad in ("../OUTSIDE.cbl", str(outside)):
        suite = parse_cut(
            f'TESTSUITE "s"\nTESTCASE "c"\n'
            f'    USE REAL CALL "OUTSIDE" FROM "{bad}"\n'
            "    PERFORM MAIN-PARA\n"
        )
        specs, reasons = collect_real_specs(suite, cut_path)
        assert specs == []
        assert [r.code for r in reasons] == ["REAL_SOURCE_OUTSIDE_ROOT"]


def test_use_real_call_allows_sibling_src_but_blocks_escape_outside_project(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "OUTSIDE.cbl"
    outside.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OUTSIDE.\n"
        "       PROCEDURE DIVISION.\n"
        "       P.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    (project / "tests").mkdir(parents=True)
    main_cbl = project / "src" / "MAINP.cbl"
    main_cbl.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MAINP.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        '           CALL "SUBP"\n'
        "           GOBACK.\n",
        encoding="utf-8",
    )
    (project / "src" / "SUBP.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SUBP.\n"
        "       PROCEDURE DIVISION.\n"
        "       SUB-PARA.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    ok_cut = project / "tests" / "MAINP.cut"
    ok_cut.write_text(
        'TESTSUITE "s"\nTESTCASE "c"\n'
        '    USE REAL CALL "SUBP" FROM "../src/SUBP.cbl"\n'
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )
    checked_ok = run_static_checks(main_cbl, ok_cut, None)
    assert checked_ok.problems == []

    bad_cut = project / "tests" / "BAD.cut"
    bad_cut.write_text(
        'TESTSUITE "s"\nTESTCASE "c"\n'
        '    USE REAL CALL "OUTSIDE" FROM "../../OUTSIDE.cbl"\n'
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )
    checked_bad = run_static_checks(main_cbl, bad_cut, None)
    assert any("REAL_SOURCE_OUTSIDE_ROOT" in p for p in checked_bad.problems)


# ---------------------------------------------------------------------------
# Bug 4: Zip bomb bypass via spoofed ZIP file_size
# ---------------------------------------------------------------------------


def test_extract_pack_aborts_zip_bomb_with_spoofed_file_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "MAX_PACK_BYTES", 4096)
    payload = b"A" * 50_000
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("oracle.json", "{}")
        zf.writestr("bomb.txt", payload)
    raw = bytearray(buf.getvalue())
    assert len(raw) < 4096

    # 1. Spoofed central-directory/local file_size header is rejected cleanly.
    real_size = struct.pack("<I", len(payload))
    fake_size = struct.pack("<I", 10)
    pos = 0
    replaced = 0
    while True:
        idx = raw.find(real_size, pos)
        if idx == -1:
            break
        raw[idx : idx + 4] = fake_size
        pos = idx + 4
        replaced += 1
    assert replaced >= 2
    with pytest.raises(JobPackError):
        extract_pack(bytes(raw), tmp_path / "out1")

    # 2. Even if ZipFile.infolist() reports a small file_size while archive.open()
    #    streams > MAX_PACK_BYTES, extract_pack aborts immediately on byte count.
    orig_infolist = zipfile.ZipFile.infolist

    def lying_infolist(self: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
        infos = orig_infolist(self)
        for info in infos:
            info.file_size = 10
        return infos

    orig_open = zipfile.ZipFile.open

    def full_stream_open(
        self: zipfile.ZipFile, name: zipfile.ZipInfo | str, mode: str = "r"
    ) -> io.BytesIO:
        if isinstance(name, zipfile.ZipInfo) and name.filename == "bomb.txt":
            return io.BytesIO(payload)
        return orig_open(self, name, mode)  # type: ignore[return-value]

    monkeypatch.setattr(zipfile.ZipFile, "infolist", lying_infolist)
    monkeypatch.setattr(zipfile.ZipFile, "open", full_stream_open)
    with pytest.raises(JobPackError, match="size limit"):
        extract_pack(buf.getvalue(), tmp_path / "out2")


# ---------------------------------------------------------------------------
# Bug 5: Predictable shared /tmp cache dir (CWE-377)
# ---------------------------------------------------------------------------


def test_copybook_staging_root_is_per_user_and_rejects_symlink_or_foreign_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if hasattr(os, "getuid"):
        assert str(os.getuid()) in copybook_aliases._default_staging_root().name

    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "demo.copy").write_text("       01 A PIC X.\n", encoding="utf-8")

    fresh_root = tmp_path / "fresh-staging"
    monkeypatch.setattr(copybook_aliases, "STAGING_ROOT", fresh_root)
    staged = copybook_aliases.stage_copybook_aliases([str(lib)])
    assert staged is not None
    if hasattr(os, "getuid"):
        assert stat.S_IMODE(fresh_root.lstat().st_mode) == 0o700

    # Symlink staging root must be refused.
    real_dir = tmp_path / "real-target"
    real_dir.mkdir()
    symlink_root = tmp_path / "symlink-staging"
    symlink_root.symlink_to(real_dir)
    monkeypatch.setattr(copybook_aliases, "STAGING_ROOT", symlink_root)
    with pytest.raises(OSError, match="unsafe staging directory"):
        copybook_aliases.stage_copybook_aliases([str(lib)])

    # Foreign-owned staging root must be refused on POSIX.
    if hasattr(os, "getuid"):
        owned_root = tmp_path / "foreign-staging"
        owned_root.mkdir()
        owned_stat = owned_root.lstat()
        monkeypatch.setattr(copybook_aliases, "STAGING_ROOT", owned_root)
        real_fstat = os.fstat

        def fake_fstat(fd: int) -> os.stat_result:
            st = real_fstat(fd)
            if st.st_ino == owned_stat.st_ino and st.st_dev == owned_stat.st_dev:
                vals = list(st)
                vals[stat.ST_UID] = os.getuid() + 1
                return os.stat_result(vals)
            return st

        monkeypatch.setattr(copybook_aliases.os, "fstat", fake_fstat)
        with pytest.raises(OSError, match="not owned by current user"):
            copybook_aliases.stage_copybook_aliases([str(lib)])


# ---------------------------------------------------------------------------
# Bug 6: sql_host_variables() extracts colons inside SQL string literals
# ---------------------------------------------------------------------------


def test_sql_host_variables_ignores_colons_inside_quoted_literals() -> None:
    stmt = (
        "EXEC SQL SELECT COL1 INTO :WS-OUT FROM ORDERS "
        "WHERE CREATED_AT = '12:30:00' "
        "AND NOTE = 'IT''S :NOT-A-VAR' "
        'AND "COL:NAME" = :WS-KEY '
        "AND STATUS = :GRP.STAT END-EXEC"
    )
    assert sql_host_variables(stmt) == ["WS-KEY", "STAT OF GRP"]


# ---------------------------------------------------------------------------
# Bug 7: mark_recursive() corrupts AUTHOR. on COMMON / missing-period PROGRAM-ID
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lines", "expected_first", "expected_second"),
    [
        (
            ["       PROGRAM-ID. MYPROG IS COMMON.", "       AUTHOR. JANE."],
            "       PROGRAM-ID. MYPROG IS COMMON RECURSIVE.",
            "       AUTHOR. JANE.",
        ),
        (
            ["       PROGRAM-ID. MYPROG IS COMMON PROGRAM.", "       AUTHOR. JANE."],
            "       PROGRAM-ID. MYPROG IS COMMON RECURSIVE PROGRAM.",
            "       AUTHOR. JANE.",
        ),
        (
            ["       PROGRAM-ID. MYPROG", "       AUTHOR. JANE."],
            "       PROGRAM-ID. MYPROG IS RECURSIVE",
            "       AUTHOR. JANE.",
        ),
        (
            ["       PROGRAM-ID.", "       AUTHOR. JANE."],
            "       PROGRAM-ID.",
            "       AUTHOR. JANE.",
        ),
        (
            ["       PROGRAM-ID. MYPROG", "           IS INITIAL."],
            "       PROGRAM-ID. MYPROG",
            "           IS RECURSIVE.",
        ),
    ],
)
def test_mark_recursive_does_not_corrupt_following_author_paragraph(
    lines: list[str], expected_first: str, expected_second: str
) -> None:
    marked = mark_recursive(lines)
    assert marked == [expected_first, expected_second]


# ---------------------------------------------------------------------------
# Bug 8: _SiteDispatch._trace_lines() exceeds 512-byte limit & unescaped quotes
# ---------------------------------------------------------------------------


def test_trace_lines_splits_long_keys_and_escapes_embedded_quotes() -> None:
    from lucille.mock.model import MockDirective, MockTestCase, MockTestSuite

    long_key = 'SELECT "A" FROM T WHERE ' + ("X = 1 AND " * 60) + "Y = 2"
    directive = MockDirective(category=MockCategory.SQL, key=long_key, body_lines=[])
    suite = MockTestSuite(
        name="s",
        test_cases=[MockTestCase(name="c", mocks=[directive])],
    )
    site = BoundarySite(
        category=MockCategory.SQL,
        label="SQL",
        keys=(long_key,),
        match_text=long_key,
        paragraph_name="MAIN-PARA",
        line=10,
        nested=False,
        statement=SimpleNamespace(),
    )
    block = build_site_dispatch(site, suite, TallyRegistry(suite), trace=True)
    trace_lines = [
        line for line in block if "__LUCILLE__ MOCK:" in line or '    "' in line
    ]
    assert len(trace_lines) > 1
    assert all(len(line.encode("utf-8")) < 512 for line in block)
    assert any('""A""' in line for line in block)


# ---------------------------------------------------------------------------
# Bug 9: insert_case_staging() leaves stale INDEXED files when FROM omitted
# ---------------------------------------------------------------------------


def test_insert_case_staging_empties_indexed_file_when_from_is_omitted() -> None:
    suite = parse_cut(
        'TESTSUITE "IX"\n'
        'TESTCASE "seeded"\n'
        '    USE REAL FILE IX-FILE FROM "seed.dat"\n'
        "    PERFORM MAIN-PARA\n"
        'TESTCASE "empty"\n'
        "    USE REAL FILE IX-FILE\n"
        "    PERFORM MAIN-PARA\n"
    )
    instrumented = [
        "       UT-TESTCASE-001.",
        '           MOVE "001" TO UT-CURRENT-CASE',
        "           PERFORM MAIN-PARA",
        '           DISPLAY "__LUCILLE__ CASE 001 END".',
        "       UT-TESTCASE-002.",
        '           MOVE "002" TO UT-CURRENT-CASE',
        "           PERFORM MAIN-PARA",
        '           DISPLAY "__LUCILLE__ CASE 002 END".',
    ]
    indexed = {
        "IX-FILE": IndexedFile(
            file="IX-FILE", record_length=20, keys=(IndexedKey(0, 5),)
        )
    }
    out = insert_case_staging(
        instrumented,
        suite,
        {(1, "IX-FILE"): "ut-fixtures/001-IX-FILE"},
        indexed=indexed,
    )
    case2_start = out.index("       UT-TESTCASE-002.")
    case2_lines = out[case2_start:]
    assert "           OPEN OUTPUT UT-IX1" in case2_lines
    assert "           CLOSE UT-IX1" in case2_lines
    assert not any("OPEN INPUT UT-IX1-SQ" in line for line in case2_lines)


# ---------------------------------------------------------------------------
# Bug 10: IDCAMS inline / continued IF ... THEN cmd ELSE cmd
# ---------------------------------------------------------------------------


class _FakeIdcamsCatalog:
    def __init__(self, datasets: set[str]) -> None:
        self.datasets = set(datasets)
        self.vsam: dict[str, object] = {}
        self.input_lrecl: int | None = None

    def exists(self, dataset: str) -> bool:
        return dataset in self.datasets

    def names(self) -> list[str]:
        return sorted(self.datasets)

    def delete(self, dataset: str) -> None:
        self.datasets.discard(dataset)

    def read_records(self, dataset: str) -> list[bytes]:
        return []

    def store(self, dataset: str, records: list[bytes], cluster: object) -> None:
        self.datasets.add(dataset)

    def dd_records(self, ddname: str) -> tuple[str, list[bytes]]:
        return ddname, []

    def dd_exists(self, ddname: str) -> bool:
        return False

    def dd_write(self, ddname: str, records: list[bytes], replace: bool) -> str:
        return ddname

    def dd_dataset(self, ddname: str) -> str:
        return ddname


def test_idcams_inline_and_continued_if_then_else() -> None:
    # Single-line IF ... THEN ... ELSE ...: THEN branch taken
    cat1 = _FakeIdcamsCatalog({"MY.DS"})
    rc1 = Idcams(cat1).run(  # type: ignore[arg-type]
        [
            "DELETE MISSING.DS",
            "IF LASTCC = 8 THEN SET MAXCC = 0 ELSE SET MAXCC = 4",
        ]
    )
    assert rc1 == 0

    # Single-line IF ... THEN ... ELSE ...: ELSE branch taken
    cat2 = _FakeIdcamsCatalog({"MY.DS"})
    rc2 = Idcams(cat2).run(  # type: ignore[arg-type]
        [
            "DELETE MY.DS",
            "IF LASTCC = 8 THEN SET MAXCC = 0 ELSE SET MAXCC = 4",
        ]
    )
    assert rc2 == 4

    # Dash-continued IF ... THEN DELETE ... ELSE SET ...
    cat3 = _FakeIdcamsCatalog({"TARGET.DS"})
    rc3 = Idcams(cat3).run(  # type: ignore[arg-type]
        [
            "SET LASTCC = 8",
            "IF LASTCC = 8 THEN -",
            "  DELETE TARGET.DS -",
            "ELSE -",
            "  SET MAXCC = 12",
        ]
    )
    assert rc3 == 8
    assert "TARGET.DS" not in cat3.datasets

    # Dash-continued ELSE branch taken
    cat4 = _FakeIdcamsCatalog({"TARGET.DS"})
    rc4 = Idcams(cat4).run(  # type: ignore[arg-type]
        [
            "SET LASTCC = 0",
            "IF LASTCC = 8 THEN -",
            "  DELETE TARGET.DS -",
            "ELSE -",
            "  SET MAXCC = 4",
        ]
    )
    assert rc4 == 4
    assert "TARGET.DS" in cat4.datasets


# ---------------------------------------------------------------------------
# Bug 11: SORT with OUTREC omitting SORTOUT LRECL records OUTREC width
# ---------------------------------------------------------------------------


def _make_dd(
    name: str,
    dataset: str | None = None,
    disposition: str | None = None,
    *,
    record_length: int | None = None,
    instream_lines: list[str] | None = None,
    concatenations: list[SimpleNamespace] | None = None,
) -> SimpleNamespace:
    dd = SimpleNamespace(
        name=name,
        dataset=dataset,
        disposition=disposition,
        is_dummy=False,
        is_instream=instream_lines is not None,
        instream_lines=instream_lines,
        sysout=None,
        record_length=record_length,
        concatenations=concatenations or [],
    )
    dd.flatten = lambda: [dd, *dd.concatenations]
    return dd


def test_sort_outrec_without_sortout_lrecl_records_outrec_width(
    tmp_path: Path,
) -> None:
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
        )
    )
    in_dd = _make_dd("SORTIN", "IN.DATA", "SHR", record_length=20)
    out_dd = _make_dd("SORTOUT", "&&OUT", "(NEW,PASS)", record_length=None)
    sysin_dd = _make_dd(
        "SYSIN",
        instream_lines=[
            "  SORT FIELDS=(1,3,CH,A)",
            "  OUTREC FIELDS=(1,5,C'!')",
        ],
    )
    run._write_output(
        "S0",
        "OUT",
        [_make_dd("OUT", "IN.DATA", "(NEW,CATLG)", record_length=20)],
        b"BBB22".ljust(20) + b"AAA11".ljust(20),
        line_sequential=False,
        lrecl=20,
    )
    step = SimpleNamespace(dd_statements=[in_dd, out_dd, sysin_dd])
    result = run._run_utility(
        "S1",
        "SORT",
        step,
        {"SORTIN": [in_dd], "SORTOUT": [out_dd], "SYSIN": [sysin_dd]},
    )
    assert result.status == "ran"
    assert run.lrecls["&&OUT"] == 6
    assert run.records_of("&&OUT") == [b"AAA11!", b"BBB22!"]


# ---------------------------------------------------------------------------
# Bug 12: Deleted &&TMP resurrection on NEW & concatenated DD disposition cleanup
# ---------------------------------------------------------------------------


def test_deleted_temp_does_not_resurrect_on_new_and_concatenated_dd_is_deleted(
    tmp_path: Path,
) -> None:
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
        )
    )
    run._write_output(
        "S1",
        "OUT",
        [_make_dd("OUT", "&&TMP", "(NEW,PASS)")],
        b"STALE\n",
    )
    del_step = SimpleNamespace(dd_statements=[_make_dd("IN", "&&TMP", "(OLD,DELETE)")])
    run._apply_dispositions(del_step, True)
    assert not run.live("&&TMP")

    # Recreating &&TMP with DISP=(NEW,PASS) via a step that writes nothing
    # (e.g. IEFBR14) must not resurrect stale bytes.
    new_step = SimpleNamespace(
        program="IEFBR14",
        dd_statements=[_make_dd("ALLOC", "&&TMP", "(NEW,PASS)")],
    )
    run._reset_recreated_datasets(new_step)
    assert not run.live("&&TMP")

    # Concatenated DDs must have their dispositions applied too.
    run._write_output(
        "S1",
        "A",
        [_make_dd("A", "A.DS", "(NEW,CATLG)")],
        b"A\n",
    )
    run._write_output(
        "S1",
        "B",
        [_make_dd("B", "B.DS", "(NEW,CATLG)")],
        b"B\n",
    )
    concat = _make_dd(
        "IN",
        "A.DS",
        "SHR",
        concatenations=[_make_dd("", "B.DS", "(OLD,DELETE)")],
    )
    run._apply_dispositions(SimpleNamespace(dd_statements=[concat]), True)
    assert run.live("A.DS")
    assert not run.live("B.DS")


# ---------------------------------------------------------------------------
# Bug 13: _StepCatalog.read_records() / dd_dataset() on DEFINE PATH / AIX
# ---------------------------------------------------------------------------


def test_idcams_repro_reads_define_path_and_aix_without_keyerror(
    tmp_path: Path,
) -> None:
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
        )
    )
    seed_dd = _make_dd("SEED", "SEED.SEQ", "SHR")
    out_dd = _make_dd("OUTDD", "OUT.SEQ", "(NEW,CATLG)")
    path_dd = _make_dd("PATHDD", "BASE.PATH", "SHR")
    run._write_output(
        "S0",
        "SEED",
        [seed_dd],
        b"0001ALPHA ".ljust(10) + b"0002BETA  ".ljust(10),
        line_sequential=False,
        lrecl=10,
    )
    catalog = _StepCatalog(
        run,
        "S1",
        {"SEED": [seed_dd], "OUTDD": [out_dd], "PATHDD": [path_dd]},
    )
    rc = Idcams(catalog).run(  # type: ignore[arg-type]
        [
            "DEFINE CLUSTER (NAME(BASE.KSDS) INDEXED KEYS(4 0) RECORDSIZE(10 10))",
            "REPRO INFILE(SEED) OUTDATASET(BASE.KSDS)",
            "DEFINE ALTERNATEINDEX (NAME(BASE.AIX) RELATE(BASE.KSDS))",
            "DEFINE PATH (NAME(BASE.PATH) PATHENTRY(BASE.AIX))",
            "REPRO INDATASET(BASE.PATH) OUTFILE(OUTDD)",
        ]
    )
    assert rc == 0
    assert run.records_of("OUT.SEQ") == [b"0001ALPHA ", b"0002BETA  "]
    assert catalog.dd_dataset("PATHDD") == "BASE.KSDS"


# ---------------------------------------------------------------------------
# Bug 14: DFSORT utilities.py emulation fixes
# ---------------------------------------------------------------------------


def test_dfsort_ch_field_to_field_pads_shorter_field_with_blanks() -> None:
    data = b"ABC ABC  \nABCXABC  \nABC ABCD \n"
    stmts = control_statements(["  OPTION COPY", "  INCLUDE COND=(1,3,CH,EQ,5,5,CH)"])
    # Row 1: "ABC" padded to "ABC  " == "ABC  " -> kept
    # Row 2: bytes 1-3 are "ABC" (byte 4 'X' excluded), padded to "ABC  " == "ABC  " -> kept
    # Row 3: "ABC  " != "ABCD " -> dropped
    assert sort_data(data, stmts, 9) == b"ABC ABC  \nABCXABC  \n"


def test_dfsort_option_copy_overrides_sort_fields() -> None:
    data = b"CCC\nAAA\nBBB\n"
    for lines in (
        ["  SORT FIELDS=(1,3,CH,A)", "  OPTION COPY"],
        ["  OPTION COPY", "  SORT FIELDS=(1,3,CH,A)"],
    ):
        assert sort_data(data, control_statements(lines), 3) == data


def test_dfsort_accepts_fields_at_any_operand_position() -> None:
    data = b"CCC\nAAA\nBBB\n"
    stmts1 = control_statements(["  SORT EQUALS,FIELDS=(1,3,CH,A)"])
    assert sort_data(data, stmts1, 3) == b"AAA\nBBB\nCCC\n"

    stmts2 = control_statements(["  SORT SKIPREC=1,FIELDS=(1,3,CH,A)"])
    assert sort_data(data, stmts2, 3) == b"AAA\nBBB\n"


def test_dfsort_size_checked_against_input_count_before_include_filter() -> None:
    data = b"CCC\nAAA\nBBB\n"
    ok_stmts = control_statements(
        [
            "  SORT FIELDS=(1,3,CH,A),SIZE=3",
            "  INCLUDE COND=(1,3,CH,EQ,C'AAA')",
        ]
    )
    assert sort_data(data, ok_stmts, 3) == b"AAA\n"

    bad_stmts = control_statements(
        [
            "  SORT FIELDS=(1,3,CH,A),SIZE=1",
            "  INCLUDE COND=(1,3,CH,EQ,C'AAA')",
        ]
    )
    with pytest.raises(SortTerminated) as caught:
        sort_data(data, bad_stmts, 3)
    assert caught.value.return_code == 16


# ---------------------------------------------------------------------------
# Bug 15: JCL COND= mid-list EVEN/ONLY and whitespace inside nested parens
# ---------------------------------------------------------------------------


def test_cond_parser_accepts_mid_list_even_only_and_inner_whitespace() -> None:
    rcs = {"S1": 0, "S2": 0}
    assert cond_bypasses("((4,LT,S1),EVEN,(8,LT,S2))", rcs, abended=True) is False
    assert (
        cond_bypasses("((4,LT,S1),EVEN,(8,LT,S2))", {"S1": 0, "S2": 12}, abended=True)
        is True
    )
    assert cond_bypasses("((4,LT,S1),ONLY,(8,LT,S2))", rcs, abended=False) is True
    assert cond_bypasses("((4,LT,S1),ONLY,(8,LT,S2))", rcs, abended=True) is False
    assert cond_bypasses("( (4,LT,S1) , (8,LT,S2) )", rcs, abended=False) is False
    assert cond_bypasses("( (4,LT,S1) , EVEN )", rcs, abended=True) is False

    with pytest.raises(ConditionError):
        cond_bypasses("((4,LT,S1),EVEN,ONLY)", rcs, abended=False)


# ---------------------------------------------------------------------------
# Bug 16: 64-bit pointer cast uses (unsigned long long)
# ---------------------------------------------------------------------------


def test_debug_pointer_casts_use_unsigned_long_long_for_high_64bit_addresses() -> None:
    high_addr = 0xFFFF_1234_5678_9AB0

    class _Session:
        def __init__(self, responses: dict[str, object]) -> None:
            self.responses = responses
            self.sent: list[str] = []

        def send(self, command: str) -> list[ResultRecord]:
            self.sent.append(command)
            assert "(long)" not in command
            return [self.responses[command]]  # type: ignore[list-item]

        def resolve_address(self, address: int) -> dict[str, str]:
            assert address == high_addr
            return {"file": "f.cbl", "fullname": "/work/f.cbl", "line": "5"}

    # cob_field path
    s1 = _Session(
        {
            '-data-evaluate-expression "(int)(f_1).attr->type"': ResultRecord(
                "done", {"value": "17"}
            ),
            '-data-evaluate-expression "(int)(f_1).attr->digits"': ResultRecord(
                "done", {"value": "4"}
            ),
            '-data-evaluate-expression "(int)(f_1).attr->scale"': ResultRecord(
                "done", {"value": "0"}
            ),
            '-data-evaluate-expression "(int)(f_1).attr->flags"': ResultRecord(
                "done", {"value": "2081"}
            ),
            '-data-evaluate-expression "(f_1).size"': ResultRecord(
                "done", {"value": "2"}
            ),
            '-data-evaluate-expression "(unsigned long long)(f_1).data"': ResultRecord(
                "done", {"value": str(high_addr)}
            ),
            '-data-evaluate-expression "f_1"': ResultRecord("done", {"value": "{...}"}),
            f"-data-read-memory-bytes {high_addr} 2": ResultRecord(
                "done", {"memory": [{"begin": "0x0", "contents": "0005"}]}
            ),
        }
    )
    val1 = read_variable(s1, "WS-N", "f_1")  # type: ignore[arg-type]
    assert val1.decoded == "5"

    # BufferLayout path
    s2 = _Session(
        {
            '-data-evaluate-expression "(int)(b_1).attr->type"': ResultRecord(
                "error", {"msg": "no attr"}
            ),
            '-data-evaluate-expression "b_1"': ResultRecord("done", {"value": '""'}),
            '-data-evaluate-expression "sizeof(b_1)"': ResultRecord(
                "done", {"value": "2"}
            ),
            '-data-evaluate-expression "(unsigned long long)(b_1)"': ResultRecord(
                "done", {"value": str(high_addr)}
            ),
            f"-data-read-memory-bytes {high_addr} 2": ResultRecord(
                "done", {"memory": [{"begin": "0x0", "contents": "0007"}]}
            ),
        }
    )
    layout = BufferLayout(type_code=17, digits=4, scale=0, flags=2081)
    val2 = read_variable(s2, "WS-B", "b_1", layout=layout)  # type: ignore[arg-type]
    assert val2.decoded == "7"

    # call_stack path
    s3 = _Session(
        {
            '-data-evaluate-expression "frame_ptr-frame_stack"': ResultRecord(
                "done", {"value": "1"}
            ),
            '-data-evaluate-expression "(unsigned long long)frame_stack[1].return_address_ptr"': ResultRecord(
                "done", {"value": str(high_addr)}
            ),
        }
    )
    line_map = SimpleNamespace(to_original=lambda n: n)
    frames = synthesize_stack(
        s3,  # type: ignore[arg-type]
        line_map,  # type: ignore[arg-type]
        build_generated_c_line_map(""),
        SimpleNamespace(resolve=lambda _line: ("MAIN", None)),  # type: ignore[arg-type]
        current_file="/work/f.cbl",
        current_line=10,
    )
    assert len(frames) == 2


# ---------------------------------------------------------------------------
# Bug 17: Mutation ON SIZE ERROR deletion & _REL_INT decimal literal mutation
# ---------------------------------------------------------------------------


def test_mutation_skips_on_size_error_deletion_and_decimal_boundary_mutation() -> None:
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MUTFIX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD 1 TO WS-X ON SIZE ERROR MOVE 9 TO WS-ERR.
           ADD 1 TO WS-X ON SIZE ERROR
               MOVE 9 TO WS-ERR
           END-ADD
           COMPUTE WS-X = WS-A / WS-B NOT ON SIZE ERROR MOVE 0 TO WS-E.
           ADD 1 TO WS-X ON OVERFLOW MOVE 9 TO WS-ERR.
           IF WS-RATE > 0.05
               MOVE 1 TO WS-FLAG
           END-IF
           IF WS-AMT <= 12.50
               MOVE 2 TO WS-FLAG
           END-IF
           PERFORM WORK-PARA UNTIL WS-I > 4.
           STOP RUN.
""".splitlines()
    mutants = generate_mutants(source)
    deleted_lines = {m.line for m in mutants if m.operator == "stmt-delete"}
    assert 5 not in deleted_lines
    assert 6 not in deleted_lines
    assert 9 not in deleted_lines
    assert 10 not in deleted_lines

    boundary_mutants = [m for m in mutants if m.operator == "boundary-literal"]
    assert all(m.line not in (11, 14) for m in boundary_mutants)
    assert any(
        m.line == 17 and "UNTIL WS-I > 5." in m.mutated for m in boundary_mutants
    )


# ---------------------------------------------------------------------------
# PR #78 review follow-ups in lucille.mock
# ---------------------------------------------------------------------------


def test_line_framed_outrec_fits_to_out_length_and_preserves_absent_out_length() -> (
    None
):
    stmts = control_statements(
        [
            "  SORT FIELDS=COPY",
            "  OUTREC FIELDS=(1,5,C'12345')",
        ]
    )
    data = b"ABCDE\nXY   \n"
    # out_length truncates built records before stripping trailing blanks + '\n'.
    assert (
        sort_data(data, stmts, record_length=None, out_length=7)
        == b"ABCDE12\nXY   12\n"
    )
    # Truncating into trailing blanks strips them before appending '\n'.
    assert sort_data(data, stmts, record_length=None, out_length=4) == b"ABCD\nXY\n"
    # When out_length is absent, full built width is preserved.
    assert sort_data(data, stmts, record_length=None) == b"ABCDE12345\nXY   12345\n"


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (
            ["       PROGRAM-ID.", "           MYPROG", "           IS INITIAL."],
            ["       PROGRAM-ID.", "           MYPROG", "           IS RECURSIVE."],
        ),
        (
            ["       PROGRAM-ID.", "           MYPROG", "           IS RECURSIVE."],
            ["       PROGRAM-ID.", "           MYPROG", "           IS RECURSIVE."],
        ),
        (
            [
                "       PROGRAM-ID.",
                "           MYPROG",
                "           IS",
                "           INITIAL PROGRAM.",
            ],
            [
                "       PROGRAM-ID.",
                "           MYPROG",
                "           IS",
                "           RECURSIVE PROGRAM.",
            ],
        ),
        (
            ["       PROGRAM-ID. MYPROG", "           IS", "           INITIAL."],
            ["       PROGRAM-ID. MYPROG", "           IS", "           RECURSIVE."],
        ),
        (
            ["       PROGRAM-ID. MYPROG", "           IS", "           RECURSIVE."],
            ["       PROGRAM-ID. MYPROG", "           IS", "           RECURSIVE."],
        ),
    ],
)
def test_mark_recursive_rewrites_split_initial_and_keeps_recursive_unchanged(
    lines: list[str], expected: list[str]
) -> None:
    assert mark_recursive(lines) == expected


def test_mark_recursive_stops_scanning_at_next_header() -> None:
    same_line = ["       PROGRAM-ID. MYPROG", "       AUTHOR. INITIAL."]
    assert mark_recursive(same_line) == [
        "       PROGRAM-ID. MYPROG IS RECURSIVE",
        "       AUTHOR. INITIAL.",
    ]
    split_name = ["       PROGRAM-ID.", "           MYPROG", "       AUTHOR. INITIAL."]
    assert mark_recursive(split_name) == [
        "       PROGRAM-ID.",
        "           MYPROG IS RECURSIVE",
        "       AUTHOR. INITIAL.",
    ]


def test_step_runs_allows_even_and_only_as_cond_step_names_and_keeps_flag_forms() -> (
    None
):
    assert step_runs("(4,EQ,EVEN)", {"EVEN": 4}, abended=False) is False
    assert step_runs("(4,EQ,EVEN)", {"EVEN": 0}, abended=False) is True
    assert step_runs("(4,EQ,ONLY)", {"ONLY": 4}, abended=False) is False
    assert step_runs("(4,EQ,ONLY)", {"ONLY": 0}, abended=False) is True
    # Without a list-level EVEN/ONLY flag, an abend still bypasses the step.
    assert step_runs("(4,EQ,EVEN)", {"EVEN": 0}, abended=True) is False
    # Flag forms remain recognized alongside step names.
    assert step_runs("((4,EQ,EVEN),ONLY)", {"EVEN": 0}, abended=True) is True
    assert step_runs("(ONLY)", {}, abended=False) is False
    assert step_runs("(ONLY)", {}, abended=True) is True
    assert step_runs("(EVEN)", {}, abended=True) is True
    assert step_runs("((4,EQ,S1),ONLY)", {"S1": 0}, abended=False) is False
    assert step_runs("((4,EQ,S1),ONLY)", {"S1": 0}, abended=True) is True


def test_sql_host_variables_strips_line_comments_in_single_pass_with_literals() -> None:
    stmt = (
        "EXEC SQL SELECT COL1 INTO :WS-OUT FROM ORDERS\n"
        "  -- don't treat :WS-COMMENTED or \"unclosed as code\n"
        "  WHERE NOTE = '-- :WS-IN-SINGLE' AND \"COL--NAME\" = :WS-KEY\n"
        "    AND CODE = 'it''s -- still literal' AND REGION = :WS-REG -- :WS-TAIL"
    )
    assert sql_host_variables(stmt) == ["WS-KEY", "WS-REG"]


def test_copybook_staging_root_verifies_before_fchmod_and_never_uses_path_chmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "demo.copy").write_text("       01 A PIC X.\n", encoding="utf-8")

    events: list[tuple[str, object]] = []
    real_open = os.open
    real_fstat = os.fstat
    real_close = os.close
    real_fchmod = getattr(os, "fchmod", None)

    def forbidden_chmod(path: object, mode: int) -> None:
        raise AssertionError(f"pathname os.chmod must not be called: {path!r}")

    def tracked_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        fd = real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]
        if Path(str(path)) == copybook_aliases.STAGING_ROOT:
            events.append(("open", (fd, flags)))
        return fd

    def tracked_fstat(fd: int) -> os.stat_result:
        if any(e[0] == "open" and e[1][0] == fd for e in events):  # type: ignore[index]
            events.append(("fstat", fd))
        return real_fstat(fd)

    def tracked_fchmod(fd: int, mode: int) -> None:
        events.append(("fchmod", (fd, mode)))
        assert real_fchmod is not None
        real_fchmod(fd, mode)

    def tracked_close(fd: int) -> None:
        if any(e[0] == "open" and e[1][0] == fd for e in events):  # type: ignore[index]
            events.append(("close", fd))
        real_close(fd)

    monkeypatch.setattr(copybook_aliases.os, "chmod", forbidden_chmod)
    if real_fchmod is None:
        return
    monkeypatch.setattr(copybook_aliases.os, "open", tracked_open)
    monkeypatch.setattr(copybook_aliases.os, "fstat", tracked_fstat)
    monkeypatch.setattr(copybook_aliases.os, "fchmod", tracked_fchmod)
    monkeypatch.setattr(copybook_aliases.os, "close", tracked_close)

    # Fresh root: open(O_NOFOLLOW|O_DIRECTORY) -> fstat -> fchmod(fd, 0o700) -> close.
    fresh = tmp_path / "fresh"
    monkeypatch.setattr(copybook_aliases, "STAGING_ROOT", fresh)
    copybook_aliases.stage_copybook_aliases([str(lib)])
    assert [name for name, _ in events] == ["open", "fstat", "fchmod", "close"]
    opened_fd, opened_flags = events[0][1]  # type: ignore[misc]
    assert opened_flags & getattr(os, "O_NOFOLLOW", 0) == getattr(os, "O_NOFOLLOW", 0)
    assert opened_flags & getattr(os, "O_DIRECTORY", 0) == getattr(os, "O_DIRECTORY", 0)
    assert events[1][1] == opened_fd
    assert events[2][1] == (opened_fd, 0o700)
    assert events[3][1] == opened_fd

    # Pre-existing directory: verified via fstat, never fchmodded.
    events.clear()
    copybook_aliases.stage_copybook_aliases([str(lib)])
    assert [name for name, _ in events] == ["open", "fstat", "close"]

    # Symlink root: rejected at open without calling fchmod.
    events.clear()
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    monkeypatch.setattr(copybook_aliases, "STAGING_ROOT", link)
    with pytest.raises(OSError, match="unsafe staging directory"):
        copybook_aliases.stage_copybook_aliases([str(lib)])
    assert not any(name == "fchmod" for name, _ in events)


def test_gap_step_does_not_unlink_prior_temp_or_clear_deleted_markers(
    tmp_path: Path,
) -> None:
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
        )
    )
    run._write_output(
        "S1",
        "OUT",
        [_make_dd("OUT", "&&TMP", "(NEW,PASS)")],
        b"KEEP-ME\n",
    )
    run._write_output(
        "S1",
        "DS",
        [_make_dd("DS", "A.DS", "(NEW,CATLG)")],
        b"OLD\n",
    )
    run.delete_dataset("A.DS")
    assert run.live("&&TMP")
    assert "A.DS" in run.deleted

    # Missing-program gap step must not reset recreated datasets.
    missing_step = SimpleNamespace(
        program="NOEXIST",
        dd_statements=[
            _make_dd("OUT1", "&&TMP", "(NEW,PASS)"),
            _make_dd("OUT2", "A.DS", "(NEW,CATLG)"),
        ],
    )
    gap1 = run._run_step("S2", missing_step)
    assert gap1.status == "gap"
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"KEEP-ME\n"
    assert "A.DS" in run.deleted

    # UtilityGap step (IEBGENER with a control statement not emulated) must
    # not reset either.
    utility_gap_step = SimpleNamespace(
        program="IEBGENER",
        dd_statements=[
            _make_dd("SYSUT1", "&&TMP", "SHR"),
            _make_dd("SYSUT2", "&&TMP", "(NEW,PASS)"),
            _make_dd("SYSIN", instream_lines=["  LABELS DATA=YES"]),
        ],
    )
    gap2 = run._run_step("S3", utility_gap_step)
    assert gap2.status == "gap"
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"KEEP-ME\n"


def test_real_call_from_tests_subdir_allowed_and_mutate_reports_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.mock.engine.checks import REAL_CALL_UNSUPPORTED
    from lucille.mock.mutation.runner import run_mutation
    from lucille.mock.runtime import toolchain as tc_mod

    outside = tmp_path / "OUTSIDE.cbl"
    outside.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. OUTSIDE.\n"
        "       PROCEDURE DIVISION.\n"
        "       P.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    project = tmp_path / "proj"
    (project / "tests").mkdir(parents=True)
    paymain = project / "PAYMAIN.cbl"
    paymain.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PAYMAIN.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        '           CALL "PAYCALC"\n'
        "           GOBACK.\n",
        encoding="utf-8",
    )
    paycalc = project / "PAYCALC.cbl"
    paycalc.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PAYCALC.\n"
        "       PROCEDURE DIVISION.\n"
        "       CALC-PARA.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    module_cut = project / "tests" / "PAYMAIN.module.cut"
    module_cut.write_text(
        'TESTSUITE "PAYMAIN"\nTESTCASE "c"\n'
        '    USE REAL CALL "PAYCALC" FROM "../PAYCALC.cbl"\n'
        "    PERFORM MAIN-PARA\n",
        encoding="utf-8",
    )

    checked = run_static_checks(paymain, module_cut, None)
    assert checked.problems == []
    assert [p.program_id for p in checked.real_programs] == ["PAYCALC"]

    # Simulate mutate's sandbox under a separate WORK_ROOT (like ~/.lucille/toolchains/work).
    work_root = tmp_path / "separate-work-root"
    work_root.mkdir()
    fake_tc = SimpleNamespace(
        WORK_ROOT=work_root,
        ToolchainNotAvailableError=RuntimeError,
        ensure_toolchain=lambda: None,
    )
    monkeypatch.setattr(tc_mod, "active", lambda: fake_tc)

    problems, outcome, _ = run_mutation(paymain, module_cut, None)
    assert outcome is None
    assert problems == [REAL_CALL_UNSUPPORTED]

    # Traversal above project root and absolute paths remain blocked.
    for bad_from in ("../../OUTSIDE.cbl", str(paycalc)):
        bad_cut = project / "tests" / "BAD.cut"
        bad_cut.write_text(
            'TESTSUITE "PAYMAIN"\nTESTCASE "c"\n'
            f'    USE REAL CALL "PAYCALC" FROM "{bad_from}"\n'
            "    PERFORM MAIN-PARA\n",
            encoding="utf-8",
        )
        checked_bad = run_static_checks(paymain, bad_cut, None)
        assert any("REAL_SOURCE_OUTSIDE_ROOT" in p for p in checked_bad.problems)
        bad_problems, bad_outcome, _ = run_mutation(paymain, bad_cut, None)
        assert bad_outcome is None
        assert any("REAL_SOURCE_OUTSIDE_ROOT" in p for p in bad_problems)


def test_orchestrator_preserves_sql_newlines_for_line_comments_in_behaviour_mode() -> (
    None
):
    from lucille.mock.analysis.mock_surface import analyze
    from lucille.mock.analysis.source_map import collect_boundaries
    from lucille.mock.splicer.orchestrator import splice_program

    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SQLCMT.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-KEY  PIC X(4).\n"
        "       01  WS-OUT  PIC X(4).\n"
        "       01  WS-COMMENTED PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           EXEC SQL\n"
        "               SELECT COL1\n"
        "                 INTO :WS-OUT\n"
        "                 FROM ORDERS\n"
        "                 -- ignore :WS-COMMENTED on this comment line\n"
        "                WHERE ID = :WS-KEY\n"
        "           END-EXEC.\n"
        "           GOBACK.\n"
    )
    parsed = parse(source, recovery=FAIL_FAST)
    assert parsed.ast is not None
    lines = source.splitlines()
    surface = analyze(parsed.ast)
    boundaries = collect_boundaries(parsed.ast)
    suite = parse_cut(
        'TESTSUITE "s"\nTESTCASE "c"\n'
        '    MOCK SQL "SELECT COL1"\n'
        "    END-MOCK\n"
        "    PERFORM MAIN-PARA\n"
    )
    spliced = splice_program(
        lines,
        boundaries,
        surface,
        suite,
        TallyRegistry(suite),
        behaviour=True,
    )
    joined = "\n".join(spliced)
    assert 'CALL "UTHEXDMP" USING WS-KEY UT-BT-LEN' in joined
    assert 'CALL "UTHEXDMP" USING WS-COMMENTED UT-BT-LEN' not in joined


def test_noop_disp_new_allocates_empty_file_for_carry_and_preserves_old_shr_mod(
    tmp_path: Path,
) -> None:
    carry = tmp_path / "carry"
    carry.mkdir()
    for name, content in (
        ("DEL.RECREATE", b"ORIG-DEL\n"),
        ("DIRECT.NEW", b"ORIG-DIRECT\n"),
        ("DEL.NEW", b"ORIG-DELNEW\n"),
        ("KEEP.OLD", b"ORIG-OLD\n"),
        ("KEEP.SHR", b"ORIG-SHR\n"),
        ("KEEP.MOD", b"ORIG-MOD\n"),
    ):
        (carry / name).write_bytes(content)

    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=carry,
            carry=carry,
            work_dir=tmp_path / "work",
        )
    )
    run._load_inputs()

    # Step 1: delete DEL.RECREATE via IEFBR14.
    del_step = SimpleNamespace(
        program="IEFBR14",
        dd_statements=[_make_dd("D1", "DEL.RECREATE", "(OLD,DELETE)")],
    )
    assert run._run_step("S1", del_step).status == "ran"
    assert not run.live("DEL.RECREATE")

    # Step 2: recreate DEL.RECREATE and DIRECT.NEW via DISP=(NEW,CATLG),
    # delete DEL.NEW via DISP=(NEW,DELETE), and reference OLD/SHR/MOD datasets.
    alloc_step = SimpleNamespace(
        program="IEFBR14",
        dd_statements=[
            _make_dd("A1", "DEL.RECREATE", "(NEW,CATLG)"),
            _make_dd("A2", "DIRECT.NEW", "(NEW,CATLG)"),
            _make_dd("A3", "DEL.NEW", "(NEW,DELETE)"),
            _make_dd("K1", "KEEP.OLD", "(OLD,KEEP)"),
            _make_dd("K2", "KEEP.SHR", "SHR"),
            _make_dd("K3", "KEEP.MOD", "(MOD,KEEP)"),
        ],
    )
    assert run._run_step("S2", alloc_step).status == "ran"
    assert run.live("DEL.RECREATE")
    assert run.live("DIRECT.NEW")
    assert not run.live("DEL.NEW")

    run._carry(carry)
    assert (carry / "DEL.RECREATE").read_bytes() == b""
    assert (carry / "DIRECT.NEW").read_bytes() == b""
    assert not (carry / "DEL.NEW").exists()
    assert (carry / "KEEP.OLD").read_bytes() == b"ORIG-OLD\n"
    assert (carry / "KEEP.SHR").read_bytes() == b"ORIG-SHR\n"
    assert (carry / "KEEP.MOD").read_bytes() == b"ORIG-MOD\n"


def test_idcams_parse_gap_and_cobol_prep_gap_preserve_prior_temp_and_deleted(
    tmp_path: Path,
) -> None:
    prog = tmp_path / "MYPROG.cbl"
    prog.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MYPROG.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )

    def failing_command(argv: list[str]) -> int:
        return 1

    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
            engine=ArgvEngine(failing_command),
        )
    )
    run._write_output(
        "S0",
        "OUT",
        [_make_dd("OUT", "&&TMP", "(NEW,PASS)")],
        b"KEEP-ME\n",
    )
    run._write_output(
        "S0",
        "DS",
        [_make_dd("DS", "A.DS", "(NEW,CATLG)")],
        b"OLD\n",
    )
    run.delete_dataset("A.DS")

    # IDCAMS control-card parsing gaps must not unlink &&TMP or clear deleted.
    for bad_sysin in ([], ["  ALTER X NEWNAME(Y)"], ["  DELETE (UNBALANCED"]):
        idcams_step = SimpleNamespace(
            program="IDCAMS",
            dd_statements=[
                _make_dd("OUT1", "&&TMP", "(NEW,PASS)"),
                _make_dd("OUT2", "A.DS", "(NEW,CATLG)"),
                _make_dd("SYSIN", instream_lines=bad_sysin),
            ],
        )
        res = run._run_step("SIDC", idcams_step)
        assert res.status == "gap"
        assert run.live("&&TMP")
        assert run.datasets["&&TMP"].read_bytes() == b"KEEP-ME\n"
        assert "A.DS" in run.deleted

    # COBOL suite preparation gap (generate fails) must not unlink &&TMP or clear deleted.
    cobol_step = SimpleNamespace(
        program="MYPROG",
        dd_statements=[
            _make_dd("OUT1", "&&TMP", "(NEW,PASS)"),
            _make_dd("OUT2", "A.DS", "(NEW,CATLG)"),
        ],
    )
    res_cobol = run._run_step("SCOB", cobol_step)
    assert res_cobol.status == "gap"
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"KEEP-ME\n"
    assert "A.DS" in run.deleted


def test_cobol_crash_preserves_deleted_marker_and_disp_new_never_stages_stale_bytes(
    tmp_path: Path,
) -> None:
    prog = tmp_path / "APPENDP.cbl"
    prog.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. APPENDP.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT LOGF ASSIGN TO LOGDD\n"
        "               ORGANIZATION IS SEQUENTIAL.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  LOGF.\n"
        "       01  LOG-REC PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           OPEN EXTEND LOGF\n"
        '           MOVE "FRESH12345" TO LOG-REC\n'
        "           WRITE LOG-REC\n"
        "           CLOSE LOGF\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )

    carry = tmp_path / "carry"
    carry.mkdir()
    (carry / "A.DS").write_bytes(b"PRE-DELETE")

    mode = {"outcome": "crashed"}

    def fake_command(argv: list[str]) -> int:
        if argv[0] == "generate":
            cut = Path(argv[argv.index("-o") + 1])
            cut.write_text(
                'TESTSUITE "APPENDP"\n\nTESTCASE "c"\n    PERFORM MAIN-PARA\n',
                encoding="utf-8",
            )
            return 0
        report_path = Path(argv[argv.index("--json-report") + 1])
        if mode["outcome"] == "crashed":
            report_path.write_text(
                json.dumps(
                    {"cases": [{"status": "crashed", "crashDetail": "SIGSEGV"}]}
                ),
                encoding="utf-8",
            )
            return 1
        out_dir = report_path.parent / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "LOGF").write_bytes(b"FRESH12345")
        report_path.write_text(
            json.dumps({"cases": [{"status": "passed"}]}),
            encoding="utf-8",
        )
        return 0

    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=carry,
            carry=carry,
            work_dir=tmp_path / "work",
            engine=ArgvEngine(fake_command),
        )
    )
    run._load_inputs()
    run._write_output(
        "S0",
        "TMP",
        [_make_dd("TMP", "&&TMP", "(NEW,PASS)")],
        b"STALE12345",
        line_sequential=False,
        lrecl=10,
    )
    run.delete_dataset("A.DS")
    assert "A.DS" in run.deleted

    # 1. Staging a DISP=NEW DD for OPEN EXTEND must never feed stale pre-step bytes.
    files, problem = run._step_files(
        "SCHK",
        prog,
        {"LOGDD": [_make_dd("LOGDD", "&&TMP", "(NEW,PASS)")]},
        "APPENDP",
    )
    assert problem is None
    assert len(files) == 1
    assert files[0].source is None

    # 2. A COBOL step that crashes before _write_output must preserve self.deleted
    #    (even when abnormal disp is KEEP) and must not unlink prior &&TMP.
    crash_step = SimpleNamespace(
        program="APPENDP",
        dd_statements=[
            _make_dd("LOGDD", "A.DS", "(NEW,CATLG,KEEP)"),
            _make_dd("WORK", "&&TMP", "(NEW,PASS,PASS)"),
        ],
    )
    crashed = run._run_step("SCRASH", crash_step)
    assert crashed.status == "abended"
    assert "A.DS" in run.deleted
    assert not run.live("A.DS")
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"STALE12345"

    run._carry(carry)
    assert not (carry / "A.DS").exists()

    # 3. Once a COBOL step succeeds and writes output, _write_output clears
    #    self.deleted and unwritten DISP=NEW temps are cleaned up.
    mode["outcome"] = "passed"
    ok_step = SimpleNamespace(
        program="APPENDP",
        dd_statements=[
            _make_dd("LOGDD", "A.DS", "(NEW,CATLG)"),
            _make_dd("WORK", "&&TMP", "(NEW,PASS)"),
        ],
    )
    ok = run._run_step("SOK", ok_step)
    assert ok.status == "ran"
    assert "A.DS" not in run.deleted
    assert run.live("A.DS")
    assert run.datasets["A.DS"].read_bytes() == b"FRESH12345"
    assert not run.live("&&TMP")


def test_iefbr14_disp_new_persists_lrecl_and_clears_stale_sidecar_layout_in_carry(
    tmp_path: Path,
) -> None:
    from lucille.mock.jobstream.idcams import VsamCluster
    from lucille.mock.jobstream.runner import CARRY_LAYOUTS

    carry = tmp_path / "carry"
    carry.mkdir()

    # Job 1 writes datasets with line_sequential=True / LRECL=80 and a VSAM cluster.
    job1 = JobRun(
        JobOptions(
            jcl=tmp_path / "J1.jcl",
            sources=[tmp_path],
            data=carry,
            carry=carry,
            work_dir=tmp_path / "work1",
        )
    )
    for name, payload in (
        ("REPLACE.LRECL", b"OLD1\n"),
        ("REPLACE.NOLRECL", b"OLD2\n"),
        ("KEEP.DS", b"KEEP\n"),
    ):
        job1._write_output(
            "S1",
            "OUT",
            [_make_dd("OUT", name, "(NEW,CATLG)", record_length=80)],
            payload,
            line_sequential=True,
            lrecl=80,
        )
    cat1 = _StepCatalog(job1, "S1", {})
    cat1.store("VSAM.REPLACED", [b"0001DATA  "], VsamCluster("KSDS", 10, 0, 4))
    job1._carry(carry)

    meta_before = json.loads((carry / CARRY_LAYOUTS).read_text(encoding="utf-8"))
    assert meta_before["REPLACE.LRECL"] == {"line_sequential": True, "lrecl": 80}
    assert meta_before["REPLACE.NOLRECL"] == {"line_sequential": True, "lrecl": 80}
    assert "vsam" in meta_before["VSAM.REPLACED"]

    # Job 2 replaces datasets via IEFBR14 DISP=(NEW,CATLG) and carries to the same folder.
    job2 = JobRun(
        JobOptions(
            jcl=tmp_path / "J2.jcl",
            sources=[tmp_path],
            data=carry,
            carry=carry,
            work_dir=tmp_path / "work2",
        )
    )
    job2._load_inputs()
    alloc_step = SimpleNamespace(
        program="IEFBR14",
        dd_statements=[
            _make_dd("A1", "REPLACE.LRECL", "(NEW,CATLG)", record_length=120),
            _make_dd("A2", "REPLACE.NOLRECL", "(NEW,CATLG)", record_length=None),
            _make_dd("A3", "VSAM.REPLACED", "(NEW,CATLG)", record_length=64),
            _make_dd("A4", "BRAND.NEW", "(NEW,CATLG)", record_length=100),
            _make_dd("K1", "KEEP.DS", "SHR"),
        ],
    )
    assert job2._run_step("S1", alloc_step).status == "ran"
    assert job2.written == {}
    job2._carry(carry)

    meta_after = json.loads((carry / CARRY_LAYOUTS).read_text(encoding="utf-8"))
    assert meta_after["REPLACE.LRECL"] == {"lrecl": 120}
    assert "REPLACE.NOLRECL" not in meta_after
    assert meta_after["VSAM.REPLACED"] == {"lrecl": 64}
    assert meta_after["BRAND.NEW"] == {"lrecl": 100}
    assert meta_after["KEEP.DS"] == {"line_sequential": True, "lrecl": 80}

    # Job 3 loads from carry and sees updated LRECLs and no stale sidecar layouts.
    job3 = JobRun(
        JobOptions(
            jcl=tmp_path / "J3.jcl",
            sources=[tmp_path],
            data=carry,
            work_dir=tmp_path / "work3",
        )
    )
    job3._load_inputs()
    assert job3.datasets["REPLACE.LRECL"].read_bytes() == b""
    assert job3.lrecls["REPLACE.LRECL"] == 120
    assert "REPLACE.LRECL" not in job3.layouts
    assert job3.datasets["REPLACE.NOLRECL"].read_bytes() == b""
    assert "REPLACE.NOLRECL" not in job3.lrecls
    assert "REPLACE.NOLRECL" not in job3.layouts
    assert job3.datasets["VSAM.REPLACED"].read_bytes() == b""
    assert job3.lrecls["VSAM.REPLACED"] == 64
    assert "VSAM.REPLACED" not in job3.vsam
    assert "VSAM.REPLACED" not in job3.layouts
    assert job3.datasets["BRAND.NEW"].read_bytes() == b""
    assert job3.lrecls["BRAND.NEW"] == 100
    assert job3.datasets["KEEP.DS"].read_bytes() == b"KEEP\n"
    assert job3.lrecls["KEEP.DS"] == 80
    assert job3.layouts["KEEP.DS"] is True


def test_idcams_execution_gap_restores_prior_temp_metadata_and_deleted_markers(
    tmp_path: Path,
) -> None:
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
        )
    )
    run._write_output(
        "S0",
        "TMP",
        [_make_dd("TMP", "&&TMP", "(NEW,PASS)", record_length=40)],
        b"KEEP-TMP\n",
        line_sequential=True,
        lrecl=40,
    )
    run._write_output(
        "S0",
        "OTHER",
        [_make_dd("OTHER", "OTHER.DS", "(NEW,CATLG)", record_length=20)],
        b"KEEP-OTHER\n",
        line_sequential=True,
        lrecl=20,
    )
    run._write_output(
        "S0",
        "SEED",
        [_make_dd("SEED", "SEED.DS", "(NEW,CATLG)", record_length=10)],
        b"NEW-ROW1\nNEW-ROW2\n",
        line_sequential=True,
        lrecl=10,
    )
    run._write_output(
        "S0",
        "DS",
        [_make_dd("DS", "A.DS", "(NEW,CATLG)")],
        b"OLD\n",
    )
    run.delete_dataset("A.DS")

    # 1. Missing input dataset during REPRO execution raises UtilityGap and must
    #    restore prior &&TMP bytes/layout/lrecl and A.DS deletion marker.
    missing_in_step = SimpleNamespace(
        program="IDCAMS",
        dd_statements=[
            _make_dd("INDD", "NO.SUCH.DS", "SHR"),
            _make_dd("OUT1", "&&TMP", "(NEW,PASS)", record_length=10),
            _make_dd("OUT2", "A.DS", "(NEW,CATLG)"),
            _make_dd("SYSIN", instream_lines=["  REPRO INFILE(INDD) OUTFILE(OUT1)"]),
        ],
    )
    gap1 = run._run_step("SIDC1", missing_in_step)
    assert gap1.status == "gap"
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"KEEP-TMP\n"
    assert run.lrecls["&&TMP"] == 40
    assert run.layouts["&&TMP"] is True
    assert "A.DS" in run.deleted

    # 2. Unsupported runtime REPRO operand after an earlier DELETE rolls back both
    #    the DELETE and the DISP=NEW reset.
    partial_gap_step = SimpleNamespace(
        program="IDCAMS",
        dd_statements=[
            _make_dd("SEED", "SEED.DS", "SHR"),
            _make_dd("OUT1", "&&TMP", "(NEW,PASS)", record_length=10),
            _make_dd("OUT2", "A.DS", "(NEW,CATLG)"),
            _make_dd(
                "SYSIN",
                instream_lines=[
                    "  DELETE OTHER.DS",
                    "  REPRO INFILE(SEED) OUTFILE(OUT1) FROMKEY(A)",
                ],
            ),
        ],
    )
    gap2 = run._run_step("SIDC2", partial_gap_step)
    assert gap2.status == "gap"
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"KEEP-TMP\n"
    assert run.lrecls["&&TMP"] == 40
    assert run.layouts["&&TMP"] is True
    assert run.live("OTHER.DS")
    assert run.datasets["OTHER.DS"].read_bytes() == b"KEEP-OTHER\n"
    assert run.lrecls["OTHER.DS"] == 20
    assert run.layouts["OTHER.DS"] is True
    assert "A.DS" in run.deleted

    # 3. Normal IDCAMS REPRO into recreated &&TMP succeeds and updates metadata cleanly.
    repro_ok_step = SimpleNamespace(
        program="IDCAMS",
        dd_statements=[
            _make_dd("SEED", "SEED.DS", "SHR"),
            _make_dd("OUT1", "&&TMP", "(NEW,PASS)", record_length=10),
            _make_dd("SYSIN", instream_lines=["  REPRO INFILE(SEED) OUTFILE(OUT1)"]),
        ],
    )
    ok = run._run_step("SIDC3", repro_ok_step)
    assert ok.status == "ran"
    assert ok.rc == 0
    assert run.live("&&TMP")
    assert run.records_of("&&TMP") == [b"NEW-ROW1  ", b"NEW-ROW2  "]
    assert run.lrecls["&&TMP"] == 10
    assert run.layouts["&&TMP"] is False


def test_idcams_set_maxcc_16_flushes_following_unsupported_commands(
    tmp_path: Path,
) -> None:
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
        )
    )
    run._write_output(
        "S0",
        "TARGET",
        [_make_dd("TARGET", "TARGET.DS", "(NEW,CATLG)")],
        b"GONE\n",
    )
    run._write_output(
        "S0",
        "KEEP",
        [_make_dd("KEEP", "KEEP.DS", "(NEW,CATLG)")],
        b"KEEP\n",
    )

    step = SimpleNamespace(
        program="IDCAMS",
        dd_statements=[
            _make_dd(
                "SYSIN",
                instream_lines=[
                    "  DELETE TARGET.DS",
                    "  SET MAXCC = 16",
                    "  ALTER KEEP.DS NEWNAME(RENAMED.DS)",
                    "  DELETE (UNBALANCED",
                ],
            )
        ],
    )
    result = run._run_step("SIDC", step)
    assert result.status == "ran"
    assert result.rc == 16
    assert not run.live("TARGET.DS")
    assert run.live("KEEP.DS")
    assert run.datasets["KEEP.DS"].read_bytes() == b"KEEP\n"
    assert list(run.work.glob("step-backup-*")) == []


def test_stub_gap_restores_recreated_temp_metadata_and_deleted_markers(
    tmp_path: Path,
) -> None:
    missing_file = tmp_path / "missing.dat"
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
            stubs={
                "STEPSTUB": StubSpec(
                    rc=0,
                    outputs={
                        "OUT1": "empty",
                        "OUT2": f"file {missing_file}",
                    },
                    steps=frozenset({"JOB1.SSTEP"}),
                ),
                "FALLBACK": StubSpec(
                    rc=0,
                    outputs={
                        "OUT1": "empty",
                        "OUT2": "copy NO_SUCH_DD",
                    },
                ),
                "OKSTUB": StubSpec(
                    rc=4,
                    outputs={"OUT1": "copy SEED"},
                ),
            },
        )
    )
    run.job_name = "JOB1"
    run._write_output(
        "S0",
        "TMP",
        [_make_dd("TMP", "&&TMP", "(NEW,PASS)", record_length=40)],
        b"KEEP-TMP\n",
        line_sequential=True,
        lrecl=40,
    )
    run._write_output(
        "S0",
        "OTHER",
        [_make_dd("OTHER", "OTHER.DS", "(NEW,CATLG)", record_length=20)],
        b"KEEP-OTHER\n",
        line_sequential=True,
        lrecl=20,
    )
    run._write_output(
        "S0",
        "SEED",
        [_make_dd("SEED", "SEED.DS", "(NEW,CATLG)", record_length=12)],
        b"NEW-DATA\n",
        line_sequential=True,
        lrecl=12,
    )
    run._write_output(
        "S0",
        "DS",
        [_make_dd("DS", "A.DS", "(NEW,CATLG)")],
        b"OLD\n",
    )
    run.delete_dataset("A.DS")

    # 1. Step-level stub returning gap restores &&TMP, OTHER.DS, and deleted A.DS.
    step_stub = SimpleNamespace(
        program="STEPSTUB",
        dd_statements=[
            _make_dd("OUT1", "OTHER.DS", "(OLD,KEEP)"),
            _make_dd("OUT2", "&&TMP", "(NEW,PASS,DELETE)", record_length=10),
            _make_dd("OUT3", "A.DS", "(NEW,CATLG,DELETE)"),
        ],
    )
    gap1 = run._run_step("SSTEP", step_stub)
    assert gap1.status == "gap"
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"KEEP-TMP\n"
    assert run.lrecls["&&TMP"] == 40
    assert run.layouts["&&TMP"] is True
    assert run.live("OTHER.DS")
    assert run.datasets["OTHER.DS"].read_bytes() == b"KEEP-OTHER\n"
    assert run.lrecls["OTHER.DS"] == 20
    assert run.layouts["OTHER.DS"] is True
    assert "A.DS" in run.deleted
    assert not run.live("A.DS")
    assert list(run.work.glob("step-backup-*")) == []

    # 2. Program fallback stub returning gap restores prior state the same way.
    fallback_stub = SimpleNamespace(
        program="FALLBACK",
        dd_statements=[
            _make_dd("OUT1", "OTHER.DS", "(OLD,KEEP)"),
            _make_dd("OUT2", "&&TMP", "(NEW,PASS,DELETE)", record_length=10),
            _make_dd("OUT3", "A.DS", "(NEW,CATLG,DELETE)"),
        ],
    )
    gap2 = run._run_step("SFALL", fallback_stub)
    assert gap2.status == "gap"
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"KEEP-TMP\n"
    assert run.lrecls["&&TMP"] == 40
    assert run.layouts["&&TMP"] is True
    assert run.live("OTHER.DS")
    assert run.datasets["OTHER.DS"].read_bytes() == b"KEEP-OTHER\n"
    assert "A.DS" in run.deleted
    assert list(run.work.glob("step-backup-*")) == []

    # 3. Succeeding stub commits the recreated &&TMP replacement state.
    ok_stub = SimpleNamespace(
        program="OKSTUB",
        dd_statements=[
            _make_dd("SEED", "SEED.DS", "SHR"),
            _make_dd("OUT1", "&&TMP", "(NEW,PASS)"),
        ],
    )
    ok = run._run_step("SOK", ok_stub)
    assert ok.status == "ran"
    assert ok.rc == 4
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"NEW-DATA\n"
    assert run.lrecls["&&TMP"] == 12
    assert list(run.work.glob("step-backup-*")) == []


def test_idcams_oserror_rolls_back_and_restore_failure_preserves_backup_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = JobRun(
        JobOptions(
            jcl=tmp_path / "J.jcl",
            sources=[tmp_path],
            data=tmp_path,
            work_dir=tmp_path / "work",
        )
    )
    run._write_output(
        "S0",
        "TMP",
        [_make_dd("TMP", "&&TMP", "(NEW,PASS)", record_length=40)],
        b"KEEP-TMP\n",
        line_sequential=True,
        lrecl=40,
    )
    run._write_output(
        "S0",
        "OTHER",
        [_make_dd("OTHER", "OTHER.DS", "(NEW,CATLG)", record_length=20)],
        b"KEEP-OTHER\n",
        line_sequential=True,
        lrecl=20,
    )
    run._write_output(
        "S0",
        "SEED",
        [_make_dd("SEED", "SEED.DS", "(NEW,CATLG)", record_length=10)],
        b"NEW-ROW1\n",
        line_sequential=True,
        lrecl=10,
    )
    run._write_output(
        "S0",
        "DS",
        [_make_dd("DS", "A.DS", "(NEW,CATLG)")],
        b"OLD\n",
    )
    run.delete_dataset("A.DS")

    def boom_dd_write(
        self: _StepCatalog, ddname: str, records: list[bytes], replace: bool
    ) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(_StepCatalog, "dd_write", boom_dd_write)

    step = SimpleNamespace(
        program="IDCAMS",
        dd_statements=[
            _make_dd("SEED", "SEED.DS", "SHR"),
            _make_dd("OUT1", "&&TMP", "(NEW,PASS)", record_length=10),
            _make_dd("OUT2", "A.DS", "(NEW,CATLG)"),
            _make_dd(
                "SYSIN",
                instream_lines=[
                    "  DELETE OTHER.DS",
                    "  REPRO INFILE(SEED) OUTFILE(OUT1)",
                ],
            ),
        ],
    )

    # 1. OSError during IDCAMS execution rolls back DELETE and DISP=NEW reset.
    with pytest.raises(OSError, match="disk full"):
        run._run_step("SIDC1", step)
    assert run.live("&&TMP")
    assert run.datasets["&&TMP"].read_bytes() == b"KEEP-TMP\n"
    assert run.lrecls["&&TMP"] == 40
    assert run.layouts["&&TMP"] is True
    assert run.live("OTHER.DS")
    assert run.datasets["OTHER.DS"].read_bytes() == b"KEEP-OTHER\n"
    assert run.lrecls["OTHER.DS"] == 20
    assert run.layouts["OTHER.DS"] is True
    assert "A.DS" in run.deleted
    assert list(run.work.glob("step-backup-*")) == []

    # 2. If snapshot.restore() itself raises, cleanup() does not delete the backup dir.
    def boom_restore(self: _CatalogSnapshot) -> None:
        raise OSError("restore failed")

    monkeypatch.setattr(_CatalogSnapshot, "restore", boom_restore)
    with pytest.raises(OSError, match="restore failed"):
        run._run_step("SIDC2", step)
    backups = list(run.work.glob("step-backup-*"))
    assert len(backups) == 1
    assert any(backups[0].iterdir())
