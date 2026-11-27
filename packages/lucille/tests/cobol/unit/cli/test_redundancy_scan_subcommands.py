"""Tests for the `redundancy` and `scan` CLI subcommands.

Covers:
- Both are registered in argparse AND in the legacy-syntax `_SUBCOMMANDS`
  set -- and, more usefully, that NO subcommand can ever be in one and not
  the other again (see TestSubcommandRegistrationInvariant)
- `redundancy` emits the full report the `health` score only summarizes,
  including the per-paragraph fingerprints nothing else exposes
- `scan` runs many files in one invocation, isolates a bad one, and groups
  clones across files under --clones
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from lucille.cobol.cli.parse import _SUBCOMMANDS, _build_parser, main
from tests.cobol._builders import program

SAMPLES = Path(__file__).parents[2] / "samples"
_SIMPLE = str(SAMPLES / "simple_calculation.cbl")

_BODY = """\
           MOVE 1 TO WS-A
           MOVE 2 TO WS-B
           DISPLAY "DONE"
           STOP RUN.
"""


def _program(name: str, paragraph: str, body: str = _BODY) -> str:
    return program(
        program_id=name,
        working_storage=_SCAN_WS,
        procedure=f"       {paragraph}.\n{body}\n",
    )


_SCAN_WS = """\
       01 WS-A PIC 9 VALUE 0.
       01 WS-B PIC 9 VALUE 0.
       01 WS-C PIC 9 VALUE 0.
"""


def _write(tmp_path: Path, filename: str, source: str) -> str:
    path = tmp_path / filename
    path.write_text(source)
    return str(path)


class TestSubcommandRegistrationInvariant:
    """`_SUBCOMMANDS` is a hand-maintained copy of the registered subparser
    names, and `main()` silently misreads any name missing from it: the
    backward-compatibility shim decides the name is a *filename* and prepends
    "parse", so `lucille cobol analyze redundancy foo.cbl` fails with
    "File not found: redundancy".

    Every subcommand so far has been guarded by its own one-line membership
    assertion in its own test file, which only ever catches the omission for
    a subcommand someone remembered to write that assertion for. This derives
    the truth from the parser instead, so the next subcommand is covered
    whether or not its author knows this hazard exists.
    """

    @staticmethod
    def _registered() -> set[str]:
        """The subparser names argparse actually knows.

        A subparsers action is the only one whose `choices` is a dict (name
        -> parser); every other `choices` is a plain sequence. Reading it is
        what makes this test derive the truth rather than restate it.
        """
        for action in _build_parser()._actions:
            choices = getattr(action, "choices", None)
            if isinstance(choices, dict):
                return set(choices)
        raise AssertionError("no subparsers action found on the top-level parser")

    def test_every_registered_subcommand_is_in_the_legacy_set(self) -> None:
        missing = self._registered() - set(_SUBCOMMANDS)
        assert not missing, (
            f"registered but absent from _SUBCOMMANDS: {sorted(missing)}. "
            "main() will treat these names as filenames and prepend 'parse'."
        )

    def test_the_legacy_set_names_no_subcommand_that_does_not_exist(self) -> None:
        extra = set(_SUBCOMMANDS) - self._registered()
        assert not extra, f"in _SUBCOMMANDS but not registered: {sorted(extra)}"


@pytest.mark.parametrize("subcmd", ["redundancy", "scan"])
class TestSubcommandsRegistered:
    def test_subcommand_in_parser(self, subcmd: str) -> None:
        parser = _build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args([subcmd, "--help"])

    def test_subcommand_in_legacy_set(self, subcmd: str) -> None:
        assert subcmd in _SUBCOMMANDS


class TestRedundancySubcommand:
    def test_shape(self, capsys) -> None:
        with patch("sys.argv", ["lucille cobol", "redundancy", _SIMPLE, "--compact"]):
            main()
        data = json.loads(capsys.readouterr().out)
        assert data["source_file"] == _SIMPLE
        for key in (
            "dead_code",
            "unused_variables",
            "clone_groups",
            "paragraph_fingerprints",
            "summary",
        ):
            assert key in data

    def test_fingerprints_are_the_thing_health_does_not_expose(
        self, tmp_path: Path, capsys
    ) -> None:
        """The reason this subcommand exists: `health` folds redundancy into
        a score and a summary, and drops the digests entirely."""
        path = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))

        with patch("sys.argv", ["lucille cobol", "health", path, "--compact"]):
            main()
        health = json.loads(capsys.readouterr().out)
        assert "paragraph_fingerprints" not in json.dumps(health)

        with patch("sys.argv", ["lucille cobol", "redundancy", path, "--compact"]):
            main()
        redundancy = json.loads(capsys.readouterr().out)
        assert len(redundancy["paragraph_fingerprints"]) == 1

    def test_min_clone_statements_is_honoured(self, tmp_path: Path, capsys) -> None:
        source = _program("PROGA", "BIG-PARA") + ""
        path = _write(tmp_path, "A.cbl", source)

        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "redundancy",
                path,
                "--compact",
                "--min-clone-statements",
                "99",
            ],
        ):
            main()
        assert json.loads(capsys.readouterr().out)["paragraph_fingerprints"] == []

    def test_copybook_items_are_marked_as_in_unused_variables(
        self, tmp_path: Path, capsys
    ) -> None:
        """CMD-C5: `redundancy` passed no copybook names to the unused
        variable pass, so an unused copybook field said `from_copybook:
        false` here and `true` under `unused-variables`."""
        _copybook_program(tmp_path)
        flags = {}
        for cmd in ("unused-variables", "redundancy"):
            with patch(
                "sys.argv",
                [
                    "lucille cobol",
                    cmd,
                    str(tmp_path / "P.cbl"),
                    "--copybook-path",
                    str(tmp_path / "cpy"),
                    "--compact",
                ],
            ):
                main()
            flags[cmd] = _from_copybook_flags(json.loads(capsys.readouterr().out))
        assert flags["redundancy"] == {"CB-UNUSED": True, "WS-UNUSED": False}
        assert flags["redundancy"] == flags["unused-variables"]


def _copybook_program(tmp_path: Path) -> None:
    (tmp_path / "cpy").mkdir()
    (tmp_path / "cpy" / "CB.cpy").write_text("       01 CB-UNUSED PIC X(4).\n")
    (tmp_path / "P.cbl").write_text("""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CB.
       01 WS-UNUSED PIC 9.
       01 WS-USED PIC 9.
       PROCEDURE DIVISION.
           MOVE 1 TO WS-USED
           STOP RUN.
""")


def _from_copybook_flags(report: object) -> dict[str, bool]:
    """Every ``{"name": ..., "from_copybook": ...}`` entry in *report*."""
    out: dict[str, bool] = {}
    if isinstance(report, dict):
        if "from_copybook" in report:
            out[report["name"]] = report["from_copybook"]
        for value in report.values():
            out.update(_from_copybook_flags(value))
    elif isinstance(report, list):
        for value in report:
            out.update(_from_copybook_flags(value))
    return out


class TestScanSubcommand:
    def test_scans_several_files_in_one_invocation(
        self, tmp_path: Path, capsys
    ) -> None:
        paths = [
            _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA")),
            _write(tmp_path, "B.cbl", _program("PROGB", "OTHER-NAME")),
        ]
        with patch(
            "sys.argv", ["lucille cobol", "scan", *paths, "--compact", "--workers", "1"]
        ):
            main()
        data = json.loads(capsys.readouterr().out)
        assert data["scan_version"] >= 1
        assert data["summary"]["file_count"] == 2
        assert data["summary"]["scanned_file_count"] == 2
        assert data["summary"]["program_unit_count"] == 2

    def test_a_missing_file_is_a_failure_entry_not_an_abort(
        self, tmp_path: Path, capsys
    ) -> None:
        good = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        missing = str(tmp_path / "gone.cbl")
        with patch(
            "sys.argv",
            ["lucille cobol", "scan", good, missing, "--compact", "--workers", "1"],
        ):
            # The report is still written; the run exits 2 like batch (#325).
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 2
        data = json.loads(capsys.readouterr().out)
        assert data["summary"]["scanned_file_count"] == 1
        assert data["summary"]["failed_file_count"] == 1
        assert len(data["failures"]) == 1
        assert "could not read" in data["failures"][0]["error"]

    def test_clones_groups_across_files(self, tmp_path: Path, capsys) -> None:
        paths = [
            _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA")),
            _write(tmp_path, "B.cbl", _program("PROGB", "OTHER-NAME")),
        ]
        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                *paths,
                "--clones",
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        data = json.loads(capsys.readouterr().out)
        groups = data["cross_file_clone_groups"]
        assert data["summary"]["cross_file_clone_group_count"] == len(groups) == 1
        assert groups[0]["clone_type"] == "TYPE_1"
        assert groups[0]["file_count"] == 2
        assert len(groups[0]["members"]) == 2

    def test_without_clones_no_group_key_is_emitted(
        self, tmp_path: Path, capsys
    ) -> None:
        path = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        with patch(
            "sys.argv", ["lucille cobol", "scan", path, "--compact", "--workers", "1"]
        ):
            main()
        data = json.loads(capsys.readouterr().out)
        assert "cross_file_clone_groups" not in data

    def test_analyzer_selection(self, tmp_path: Path, capsys) -> None:
        path = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                path,
                "--analyzer",
                "complexity",
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        data = json.loads(capsys.readouterr().out)
        assert data["analyzers"] == ["complexity"]
        assert set(data["files"][0]["units"][0]["reports"]) == {"complexity"}

    def test_redundancy_marks_copybook_items(self, tmp_path: Path, capsys) -> None:
        """CMD-C5, scan's side: its redundancy report agrees with its own
        unused-variables report about which fields came from a COPY."""
        _copybook_program(tmp_path)
        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                str(tmp_path / "P.cbl"),
                "--copybook-path",
                str(tmp_path / "cpy"),
                "--analyzer",
                "redundancy",
                "--analyzer",
                "unused-variables",
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        reports = json.loads(capsys.readouterr().out)["files"][0]["units"][0]["reports"]
        redundancy = _from_copybook_flags(reports["redundancy"])
        assert redundancy == {"CB-UNUSED": True, "WS-UNUSED": False}
        assert redundancy == _from_copybook_flags(reports["unused-variables"])

    def test_unknown_analyzer_exits_nonzero_with_the_known_names(
        self, tmp_path: Path, capsys
    ) -> None:
        path = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        with patch(
            "sys.argv",
            ["lucille cobol", "scan", path, "--analyzer", "nope", "--compact"],
        ):
            with pytest.raises(SystemExit) as exit_info:
                main()
        assert exit_info.value.code != 0
        assert "unknown analyzer" in capsys.readouterr().err

    def test_glob_collects_files(self, tmp_path: Path, capsys) -> None:
        _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        _write(tmp_path, "B.cbl", _program("PROGB", "OTHER-NAME"))
        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                "--glob",
                str(tmp_path / "*.cbl"),
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        assert json.loads(capsys.readouterr().out)["summary"]["file_count"] == 2

    def test_the_same_file_named_twice_is_scanned_once(
        self, tmp_path: Path, capsys
    ) -> None:
        path = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        with patch(
            "sys.argv",
            ["lucille cobol", "scan", path, path, "--compact", "--workers", "1"],
        ):
            main()
        assert json.loads(capsys.readouterr().out)["summary"]["file_count"] == 1

    def test_no_input_fails_with_guidance(self, capsys) -> None:
        with patch("sys.argv", ["lucille cobol", "scan", "--compact"]):
            with pytest.raises(SystemExit) as exit_info:
                main()
        assert exit_info.value.code != 0
        assert "--glob" in capsys.readouterr().err


class TestScanFilesFrom:
    """A workspace scan cannot put its file list on the command line: a
    Windows command line caps at 8191 characters, which a few dozen absolute
    paths already exceed, and the COBOL Analyzer extension spawns through
    `shell: true` on Windows. `--files-from` is what makes the whole feature
    possible there, not a convenience."""

    def test_reads_paths_from_a_list_file(self, tmp_path: Path, capsys) -> None:
        paths = [
            _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA")),
            _write(tmp_path, "B.cbl", _program("PROGB", "OTHER-NAME")),
        ]
        listing = tmp_path / "files.txt"
        listing.write_text("\n".join(paths) + "\n")

        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                "--files-from",
                str(listing),
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        data = json.loads(capsys.readouterr().out)
        assert data["summary"]["file_count"] == 2
        assert data["summary"]["scanned_file_count"] == 2

    def test_blank_lines_and_comments_are_skipped(self, tmp_path: Path, capsys) -> None:
        path = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        listing = tmp_path / "files.txt"
        listing.write_text(f"# generated list\n\n{path}\n\n")

        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                "--files-from",
                str(listing),
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        assert json.loads(capsys.readouterr().out)["summary"]["file_count"] == 1

    def test_windows_line_endings_do_not_corrupt_the_path(
        self, tmp_path: Path, capsys
    ) -> None:
        """A trailing \\r left on the path would make the file unreadable and
        report a failure naming a path that looks correct."""
        path = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        listing = tmp_path / "files.txt"
        listing.write_bytes(f"{path}\r\n".encode())

        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                "--files-from",
                str(listing),
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        data = json.loads(capsys.readouterr().out)
        assert data["summary"]["scanned_file_count"] == 1
        assert data["failures"] == []

    def test_combines_with_explicit_file_arguments(
        self, tmp_path: Path, capsys
    ) -> None:
        listed = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        explicit = _write(tmp_path, "B.cbl", _program("PROGB", "OTHER-NAME"))
        listing = tmp_path / "files.txt"
        listing.write_text(listed + "\n")

        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                explicit,
                "--files-from",
                str(listing),
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        assert json.loads(capsys.readouterr().out)["summary"]["file_count"] == 2

    def test_a_path_listed_twice_is_scanned_once(self, tmp_path: Path, capsys) -> None:
        path = _write(tmp_path, "A.cbl", _program("PROGA", "ONLY-PARA"))
        listing = tmp_path / "files.txt"
        listing.write_text(f"{path}\n{path}\n")

        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                "--files-from",
                str(listing),
                "--compact",
                "--workers",
                "1",
            ],
        ):
            main()
        assert json.loads(capsys.readouterr().out)["summary"]["file_count"] == 1

    def test_an_unreadable_list_file_fails_loudly(self, tmp_path: Path, capsys) -> None:
        """Not silently an empty scan: a typo'd list path would otherwise
        report 'no input files' and look like an empty workspace."""
        with patch(
            "sys.argv",
            [
                "lucille cobol",
                "scan",
                "--files-from",
                str(tmp_path / "nope.txt"),
                "--compact",
            ],
        ):
            with pytest.raises(SystemExit) as exit_info:
                main()
        assert exit_info.value.code != 0
        assert "--files-from" in capsys.readouterr().err


class TestScanSourceFormat:
    """`scan --source-format fixed|free` used to be dropped on the floor.

    `_cmd_scan` forwarded only the `free_form` lexer hint, never
    `preprocess_fixed`, so `--source-format fixed` (and a lucille.toml
    `source_format: fixed`) still auto-detected -- and a member whose
    columns 1-6 carry a tag with an internal space, exactly the case the
    flag exists for, scanned as free-form into an UNKNOWN program with no
    paragraphs, while `dead-code --source-format fixed` on the same file
    reported both.
    """

    @staticmethod
    def _tagged(tmp_path: Path) -> str:
        body = _program("TAGGED", "MAIN-PARA", "           PERFORM SUB-PARA.\n")
        body += "       SUB-PARA.\n           DISPLAY WS-A.\n"
        lines = [
            "AB 12 " + line[6:] if line.strip() else line for line in body.splitlines()
        ]
        return _write(tmp_path, "TAGGED.cbl", "\n".join(lines) + "\n")

    def _scan(self, path: str, capsys, *extra: str) -> dict:
        argv = ["lucille cobol", "scan", path, "--analyzer", "dead-code"]
        argv += ["--compact", "--workers", "1", *extra]
        with patch("sys.argv", argv):
            main()
        return json.loads(capsys.readouterr().out)

    def test_source_format_fixed_forces_normalization(
        self, tmp_path: Path, capsys
    ) -> None:
        data = self._scan(self._tagged(tmp_path), capsys, "--source-format", "fixed")
        unit = data["files"][0]["units"][0]
        assert unit["program_name"] == "TAGGED"
        assert unit["reports"]["dead-code"]["summary"]["total_procedures"] == 2
        assert "parse_error_count" not in data["files"][0]

    def test_config_source_format_reaches_scan(
        self, tmp_path: Path, capsys, monkeypatch
    ) -> None:
        path = self._tagged(tmp_path)
        (tmp_path / "lucille.toml").write_text(
            '[cobol.project]\nsource_format = "fixed"\n'
        )
        monkeypatch.chdir(tmp_path)
        data = self._scan(path, capsys)
        assert data["files"][0]["units"][0]["program_name"] == "TAGGED"

    def test_source_format_free_reaches_the_parser(self, tmp_path: Path) -> None:
        from lucille.cobol.portfolio import ScanOptions, _parse

        with patch("lucille.cobol.parser.parse_cobol") as parse_cobol:
            _parse("x", "A.cbl", ScanOptions(free_form=True, preprocess_fixed=False))
        kwargs = parse_cobol.call_args.kwargs
        assert kwargs["free_form"] is True
        assert kwargs["preprocess_fixed"] is False

    def test_auto_leaves_detection_to_the_parser(self) -> None:
        from lucille.cobol.portfolio import ScanOptions, _parse

        with patch("lucille.cobol.parser.parse_cobol") as parse_cobol:
            _parse("x", "A.cbl", ScanOptions())
        assert "preprocess_fixed" not in parse_cobol.call_args.kwargs
