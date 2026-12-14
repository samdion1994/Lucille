"""MCP tools: the envelope, the workspace guard, workspace files and the cache."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from lucille.cobol.api import (
    ProjectConfig,
    load_project_config,
)
from lucille.workspace.agent import (
    CAVEAT_KINDS,
    CobolTools,
    ToolError,
    Workspace,
)
from lucille.workspace.agent.envelope import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Caveat,
    Response,
    clamp_limit,
)
from tests._platform import symlink
from tests.workspace.agent.mcp_tools._helpers import (
    kinds,
    tools_for,
)

# -- envelope ----------------------------------------------------------------


class TestEnvelope:
    def test_unknown_caveat_kind_is_refused(self) -> None:
        with pytest.raises(ValueError):
            Caveat("made-up", "x")

    def test_every_kind_is_constructible(self) -> None:
        for kind in CAVEAT_KINDS:
            assert Caveat(kind, "d").to_dict() == {"kind": kind, "detail": "d"}

    def test_clamp_limit(self) -> None:
        assert clamp_limit(None) == DEFAULT_LIMIT
        assert clamp_limit(0) == 1
        assert clamp_limit(10**6) == MAX_LIMIT

    def test_cap_records_the_true_total(self) -> None:
        response = Response()
        assert response.cap([1, 2, 3], 2, "xs") == [1, 2]
        assert response.cap([1], 2, "ys") == [1]
        assert response.build({})["truncated"] == [
            {"field": "xs", "shown": 2, "total": 3}
        ]

    def test_duplicate_caveats_collapse(self) -> None:
        response = Response()
        response.caveat("partial-parse", "same")
        response.caveat("partial-parse", "same")
        assert len(response.build({})["caveats"]) == 1


# -- workspace -----------------------------------------------------------------


class TestWorkspaceGuard:
    def test_parent_escape_is_refused(self, root: Path) -> None:
        with pytest.raises(ToolError, match="outside the workspace"):
            Workspace(root, ProjectConfig()).resolve("../outside.cbl")

    def test_absolute_path_outside_is_refused(self, root: Path) -> None:
        with pytest.raises(ToolError, match="outside the workspace"):
            Workspace(root, ProjectConfig()).resolve("/etc/hostname")

    def test_symlink_out_of_the_root_is_refused(
        self, root: Path, tmp_path: Path
    ) -> None:
        secret = tmp_path / "secret.txt"
        secret.write_text("x\n")
        symlink(root / "link.cbl", secret)
        with pytest.raises(ToolError, match="outside the workspace"):
            Workspace(root, ProjectConfig()).resolve("link.cbl")

    def test_copybook_directory_outside_the_root_is_allowed(
        self, tmp_path: Path
    ) -> None:
        books = tmp_path / "books"
        books.mkdir()
        (books / "A.cpy").write_text("       01  A PIC X.\n")
        project = tmp_path / "project"
        project.mkdir()
        ws = Workspace(project, ProjectConfig(copybook_path=(str(books),)))
        assert ws.resolve(str(books / "A.cpy")) == (books / "A.cpy").resolve()
        assert ws.display(books / "A.cpy") == (books / "A.cpy").resolve().as_posix()


def _yml(root: Path, *dirs: object) -> None:
    # json.dumps: a TOML basic string, with a Windows path's backslashes
    # escaped.
    entries = ", ".join(json.dumps(str(d)) for d in dirs)
    (root / "lucille.toml").write_text(
        f"[cobol]\nversion = 1\n[cobol.project]\ncopybook_path = [{entries}]\n"
    )


def _refused(ws: Workspace) -> list[Path]:
    return [Path(entry).resolve() for entry, _ in ws.refused_copybook_dirs]


class TestConfigCannotWidenTheGuard:
    """#544: a ``lucille.toml`` in the analysed tree, or above it, must not turn
    ``read_source`` into a read-anything tool."""

    @pytest.fixture
    def secret(self, tmp_path: Path) -> Path:
        path = tmp_path / "secret.txt"
        path.write_text("secret=hunter2\n")
        return path

    @pytest.fixture
    def books(self, tmp_path: Path) -> Path:
        """A copybook library outside the root, with things that are not
        copybooks in it."""
        books = tmp_path / "books"
        books.mkdir()
        (books / "FOO.cpy").write_text("       01  FOO PIC X.\n")
        (books / "BARMEM").write_text("       01  BAR PIC X.\n")
        (books / "secret.txt").write_text("secret=in-books\n")
        (books / ".env").write_text("TOKEN=abc\n")
        (books / ".git").mkdir()
        (books / ".git" / "X.cpy").write_text("       01  X PIC X.\n")
        return books

    def test_copybook_path_slash_reads_nothing_outside(
        self, root: Path, secret: Path
    ) -> None:
        _yml(root, "/")
        ws = Workspace(root)
        tools = CobolTools(ws)
        targets = [str(secret), "../secret.txt"]
        if Path("/etc/passwd").is_file():
            targets.append("/etc/passwd")
        for target in targets:
            with pytest.raises(ToolError, match="outside the workspace"):
                tools.read_source(target, 1, 0, 0)
        assert ws.refused_copybook_dirs == (
            (str(Path("/").resolve()), "the filesystem root"),
        )
        assert ws.config.copybook_path == ()
        # The root itself still answers.
        assert tools.read_source("BATCHSEQ.cbl", 1, 0, 0)["answer"]["lines"]

    def test_a_cobol_yml_in_a_parent_is_ignored(
        self, root: Path, books: Path, secret: Path
    ) -> None:
        _yml(root.parent, books)
        ws = Workspace(root)
        assert ws.config.source is None
        assert ws.config.copybook_path == ()
        with pytest.raises(ToolError, match="outside the workspace"):
            ws.resolve(str(books / "FOO.cpy"))
        with pytest.raises(ToolError, match="outside the workspace"):
            ws.resolve("../secret.txt")

    def test_outside_directory_serves_members_only(
        self, root: Path, books: Path
    ) -> None:
        _yml(root, books)
        ws = Workspace(root)
        assert ws.refused_copybook_dirs == ()
        assert ws.resolve(str(books / "FOO.cpy")) == books / "FOO.cpy"
        # An extensionless member resolves for COPY, so it reads too.
        assert ws.resolve(str(books / "BARMEM")) == books / "BARMEM"
        for name in ("secret.txt", ".env", ".git/X.cpy"):
            with pytest.raises(ToolError, match="not a copybook member"):
                ws.resolve(str(books / name))
        # A directory is not a member.
        with pytest.raises(ToolError):
            ws.resolve(str(books))

    def test_outside_directory_still_expands_copybooks(
        self, root: Path, tmp_path: Path
    ) -> None:
        books = tmp_path / "copylib"
        shutil.move(str(root / "copybooks"), books)
        _yml(root, books)
        ws = Workspace(root)
        result = CobolTools(ws).explain_symbol("COPYREPL.cbl", "CUST-ID")
        assert result["answer"]["symbols"][0]["declared"] is True
        assert ws.resolve(str(books / "CUSTREC.cpy"))

    def test_dot_dot_and_symlinks_out_of_a_copybook_dir_are_refused(
        self, root: Path, books: Path, secret: Path
    ) -> None:
        _yml(root, books)
        symlink(books / "LINK.cpy", secret)
        (books / "SUB").mkdir()
        symlink(books / "SUB" / "UP.cpy", books / "secret.txt")
        ws = Workspace(root)
        with pytest.raises(ToolError, match="outside the workspace"):
            ws.resolve(str(books / ".." / "secret.txt"))
        with pytest.raises(ToolError, match="outside the workspace"):
            ws.resolve(str(books / "LINK.cpy"))
        with pytest.raises(ToolError, match="not a copybook member"):
            ws.resolve(str(books / "SUB" / "UP.cpy"))

    def test_a_symlinked_copybook_dir_is_judged_by_its_target(
        self, root: Path, tmp_path: Path
    ) -> None:
        symlink(tmp_path / "lib", Path("/").resolve())
        _yml(root, tmp_path / "lib")
        ws = Workspace(root)
        assert _refused(ws) == [Path("/").resolve()]

    def test_home_and_its_ancestors_are_refused(
        self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "users" / "u"
        (home / "copylib").mkdir(parents=True)
        (home / "notes.cpy").write_text("x\n")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))  # Windows' home
        _yml(root, home, tmp_path / "users", home / "copylib")
        ws = Workspace(root)
        assert _refused(ws) == [home.resolve(), (tmp_path / "users").resolve()]
        reasons = {reason for _, reason in ws.refused_copybook_dirs}
        assert reasons == {"it is the home directory or contains it"}
        # A library *under* home is fine (members only).
        assert ws.config.copybook_path == (str(home / "copylib"),)
        with pytest.raises(ToolError, match="outside the workspace"):
            ws.resolve(str(home / "notes.cpy"))

    def test_hidden_directory_is_refused(
        self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "home"
        (home / ".ssh").mkdir(parents=True)
        (home / ".ssh" / "id_rsa").write_text("PRIVATE\n")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))  # Windows' home
        _yml(root, home / ".ssh")
        ws = Workspace(root)
        assert ws.refused_copybook_dirs == (
            (str(home / ".ssh"), "it is a hidden directory"),
        )
        with pytest.raises(ToolError, match="outside the workspace"):
            ws.resolve(str(home / ".ssh" / "id_rsa"))

    def test_an_ancestor_of_the_root_is_refused(self, root: Path) -> None:
        _yml(root, "..")
        ws = Workspace(root)
        assert _refused(ws) == [root.parent.resolve()]
        assert ws.refused_copybook_dirs[0][1] == "it contains the workspace root"
        with pytest.raises(ToolError, match="outside the workspace"):
            ws.resolve("../secret.txt")

    @pytest.mark.skipif(not Path("/etc").is_dir(), reason="no /etc")
    def test_system_directory_is_refused(self, root: Path) -> None:
        _yml(root, "/etc")
        ws = Workspace(root)
        assert ws.refused_copybook_dirs[0][1].startswith("it is a system directory")
        with pytest.raises(ToolError, match="outside the workspace"):
            ws.resolve("/etc/hostname")

    def test_an_explicit_config_gets_the_same_rules(
        self, root: Path, tmp_path: Path, books: Path
    ) -> None:
        operator = tmp_path / "lucille.toml"
        operator.write_text(
            "[cobol]\nversion = 1\n[cobol.project]\n"
            f'copybook_path = ["/", {json.dumps(str(books))}]\n'
        )
        ws = Workspace(root, load_project_config(path=operator))
        assert _refused(ws) == [Path("/").resolve()]
        assert ws.resolve(str(books / "FOO.cpy"))
        with pytest.raises(ToolError, match="not a copybook member"):
            ws.resolve(str(books / "secret.txt"))

    def test_a_refused_directory_is_named_in_the_copy_caveat(self, root: Path) -> None:
        _yml(root, "/")
        result = CobolTools(Workspace(root)).explain_symbol("COPYREPL.cbl", "CUST-ID")
        details = [
            c["detail"] for c in result["caveats"] if c["kind"] == "unresolved-copybook"
        ]
        assert any("refused" in d and "filesystem root" in d for d in details)
        # A program with no COPY at all is not told about it.
        plain = CobolTools(Workspace(root)).lint("BATCHSEQ.cbl")
        assert not any("refused" in c["detail"] for c in plain["caveats"])

    def test_a_bundled_stand_in_still_names_the_refused_directory(
        self, root: Path, books: Path
    ) -> None:
        # The real CMQMDV may sit in the refused directory; the bundled
        # stand-in that resolved the COPY is not it, so say so.
        (root / "MQPROG.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MQPROG.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-MD.\n"
            "           COPY CMQMDV.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
        )
        _yml(root, "/", books)
        result = CobolTools(Workspace(root)).lint("MQPROG.cbl")
        details = [
            c["detail"] for c in result["caveats"] if c["kind"] == "unresolved-copybook"
        ]
        assert any(
            "refused" in d and "bundled stand-ins" in d and "CMQMDV" in d.upper()
            for d in details
        ), result["caveats"]

    def test_a_bundled_stand_in_without_a_refused_directory_is_quiet(
        self, root: Path, books: Path
    ) -> None:
        (root / "MQPROG.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MQPROG.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-MD.\n"
            "           COPY CMQMDV.\n"
            "       PROCEDURE DIVISION.\n"
            "           GOBACK.\n"
        )
        _yml(root, books)
        result = CobolTools(Workspace(root)).lint("MQPROG.cbl")
        assert not any(c["kind"] == "unresolved-copybook" for c in result["caveats"])
        assert not any("refused" in c["detail"] for c in result["caveats"])


class TestWorkspaceFiles:
    def test_missing_and_empty(self, root: Path) -> None:
        ws = Workspace(root, ProjectConfig())
        with pytest.raises(ToolError, match="not found"):
            ws.resolve("NOPE.cbl")
        with pytest.raises(ToolError, match="no file"):
            ws.resolve("  ")

    def test_root_must_be_a_directory(self, root: Path) -> None:
        with pytest.raises(ToolError, match="not a directory"):
            Workspace(root / "BATCHSEQ.cbl", ProjectConfig())

    def test_config_is_found_from_the_root(self, root: Path) -> None:
        (root / "lucille.toml").write_text(
            """\
[cobol]
version = 1

[cobol.project]
copybook_path = ["copybooks"]
"""
        )
        ws = Workspace(root)
        assert ws.config.copybook_path == (str((root / "copybooks").resolve()),)

    def test_edited_config_is_reread(self, root: Path) -> None:
        ws = Workspace(root)
        assert ws.config.copybook_path == ()
        first = ws.program("COPYREPL.cbl")
        (root / "lucille.toml").write_text(
            """\
[cobol]
version = 1

[cobol.project]
copybook_path = ["copybooks"]
"""
        )
        tools = CobolTools(ws)
        result = tools.explain_symbol("COPYREPL.cbl", "CUST-ID")
        assert ws.program("COPYREPL.cbl") is not first
        assert result["answer"]["symbols"][0]["declared"] is True
        # ... and a copybook in the new directory is now inside the guard.
        assert ws.resolve(str(root / "copybooks" / "CUSTREC.cpy"))

    def test_broken_config_is_an_error_until_fixed(self, root: Path) -> None:
        config = root / "lucille.toml"
        config.write_text("[cobol]\nversion = 1\n")
        ws = Workspace(root)
        config.write_text("[cobol]\nversion = 1\n[cobol.project]\nnonsense = [\n")
        with pytest.raises(ToolError, match="lucille.toml"):
            ws.program("BATCHSEQ.cbl")
        config.write_text(
            '[cobol]\nversion = 1\n[cobol.project]\ncopybook_path = ["copybooks"]\n'
        )
        assert ws.program("BATCHSEQ.cbl")
        assert ws.config.copybook_path

    def test_a_config_given_explicitly_stays_fixed(self, root: Path) -> None:
        ws = Workspace(root, ProjectConfig())
        (root / "lucille.toml").write_text(
            """\
[cobol]
version = 1

[cobol.project]
copybook_path = ["copybooks"]
"""
        )
        assert ws.config.copybook_path == ()

    def test_non_utf8_is_decoded_as_the_parse_decodes_it(self, root: Path) -> None:
        # Detected as cp1252, as a copybook would be (#522), not refused.
        (root / "BIN.cbl").write_bytes(b"\xff\xfe\x00")
        (line,) = tools_for(root).read_source("BIN.cbl")["answer"]["lines"]
        assert line["text"] == "\u00ff\u00fe\x00"


class TestCache:
    def test_parse_once(self, root: Path) -> None:
        ws = Workspace(root, ProjectConfig())
        assert ws.program("BATCHSEQ.cbl") is ws.program("BATCHSEQ.cbl")

    def test_edit_invalidates(self, root: Path) -> None:
        ws = Workspace(root, ProjectConfig())
        first = ws.program("BATCHSEQ.cbl")
        path = root / "BATCHSEQ.cbl"
        path.write_text(path.read_text() + "\n")
        assert ws.program("BATCHSEQ.cbl") is not first

    def test_copybook_edit_invalidates(self, root: Path) -> None:
        ws = Workspace(root, ProjectConfig(copybook_path=(str(root / "copybooks"),)))
        first = ws.program("COPYREPL.cbl")
        book = root / "copybooks" / "DCLCUST.cpy"
        stat = book.stat()
        # only the mtime moved (git checkout, touch): the content stamp holds
        os.utime(book, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
        assert ws.program("COPYREPL.cbl") is first
        book.write_text(book.read_text() + "      * edited\n")
        assert ws.program("COPYREPL.cbl") is not first

    def test_a_copybook_added_later_is_picked_up(
        self, root: Path, tmp_path: Path
    ) -> None:
        # The member was missing, so the parse read no file of it: only its
        # directory's mtime can say it has arrived.
        books = tmp_path / "books"
        (books / "COPYLIB").mkdir(parents=True)
        tools = tools_for(root, copybook_path=(str(books),))
        before = tools.explain_symbol("COPYREPL.cbl", "CUST-ID")
        assert before["answer"]["symbols"][0]["declared"] is False
        for member in (root / "copybooks").iterdir():
            shutil.copy(member, books / member.name)
        after = tools.explain_symbol("COPYREPL.cbl", "CUST-ID")
        assert after["answer"]["symbols"][0]["declared"] is True
        assert "unresolved-copybook" not in kinds(after)

    def test_least_recently_used_is_evicted(self, root: Path) -> None:
        ws = Workspace(root, ProjectConfig(), cache_size=1)
        first = ws.program("BATCHSEQ.cbl")
        ws.program("SUBPROG.cbl")
        assert ws.program("BATCHSEQ.cbl") is not first
