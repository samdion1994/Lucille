"""Regression tests for the MCP, ``run_command``, ``lu ask``, ``lu init`` and
hook findings of the 2026-12-09 bug hunt (bug-hunt-1209/mcp-ask-agent)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from lucille.cobol.api import discover_layout
from lucille.workspace.agent import CobolTools, ProjectConfig, ToolError, Workspace
from lucille.workspace.cli import ask as agent

from .test_agent_cli import COPYBOOK, JCL, PROGRAM


def _checkout(root: Path) -> agent.Checkout:
    return agent.Checkout.scan(discover_layout(str(root)))


def _tools(root: Path) -> CobolTools:
    return CobolTools(Workspace(root, ProjectConfig()))


# -- 1: `lu mock app` sees a checkout that keeps its code under app/ ---------


# -- 2: the MCP ask tool runs `lu ask` read-only -----------------------------


def test_the_ask_tool_starts_its_child_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake(self: object, argv: list[str], flags: list[str], **kw: object):
        seen.update(kw)
        return 0, "answer", ""

    monkeypatch.setattr(CobolTools, "_run_child", fake)
    _tools(tmp_path).ask("what is STAGE1")
    assert seen["read_only"] is True


# -- 3: `--` does not get past the refusals ----------------------------------


def test_a_double_dash_before_the_command_words_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="before the command's own words"):
        _tools(tmp_path).run_write_command(["cache", "--", "clear", "--all"])


# -- 4: run_command reads nothing outside the root ---------------------------


def test_a_files_from_list_naming_a_file_outside_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "SECRET.cbl").write_text(PROGRAM)
    (root / "list.txt").write_text("../SECRET.cbl\n")
    with pytest.raises(ToolError, match="outside the workspace root"):
        _tools(root).run_command(["cobol", "lint", "--files-from", "list.txt"])


def test_a_glob_through_a_link_out_of_the_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root).mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SECRET.cbl").write_text(PROGRAM)
    try:
        os.symlink(outside, root / "link")
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(ToolError, match="leads outside the workspace root"):
        _tools(root).run_command(["cobol", "lint", "--glob", "link/*.cbl"])


def test_a_recursive_glob_through_a_link_out_of_the_root_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (second review): ``**/*.cbl`` is checked as the
    command expands it (glob.glob follows the link; Path.glob did not)."""
    monkeypatch.setattr(CobolTools, "_run_child", lambda *a, **k: (0, "ok", ""))
    root = tmp_path / "root"
    root.mkdir()
    (root / "A.cbl").write_text(PROGRAM)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SECRET.cbl").write_text(PROGRAM)
    try:
        os.symlink(outside, root / "link")
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(ToolError, match="leads outside the workspace root"):
        _tools(root).run_command(["cobol", "lint", "--glob", "**/*.cbl"])
    os.unlink(root / "link")
    _tools(root).run_command(["cobol", "lint", "--glob", "**/*.cbl"])


# -- 5: lu ask from a subfolder finds the checkout ---------------------------


def test_ask_from_a_subfolder_uses_the_checkout_root(tmp_path: Path) -> None:
    (tmp_path / "lucille.toml").write_text("[cobol]\nversion = 1\n")
    sub = tmp_path / "app" / "cbl"
    sub.mkdir(parents=True)
    assert Path(agent._checkout_of(str(sub))) == tmp_path.resolve()
    other = tmp_path / "proj"
    (other / "deep").mkdir(parents=True)
    assert Path(agent._checkout_of(str(other / "deep"), str(other))) == (
        other.resolve()
    )


# -- 6: the hook ignores everyday words and has a total cap ------------------


def test_the_hook_takes_a_member_only_when_spelled_as_the_source() -> None:
    argv = ["unused", "TEST", "--format", "text"]
    assert not agent._spelled_as_source(argv, "please write a test for this")
    assert agent._spelled_as_source(argv, "is TEST used anywhere?")
    assert agent._spelled_as_source(argv, "look at cbl/test.cbl")


def _hook_total(kept: list[str]) -> int:
    return len(agent.HOOK_PREAMBLE) + len("\n\n".join(kept))


def test_the_hook_output_has_a_total_cap() -> None:
    parts = [f"$ lu x{i}\n" + "y" * 5000 for i in range(5)]
    kept = agent._within_hook_cap(parts)
    assert _hook_total(kept) <= agent.HOOK_MAX_CHARS
    assert kept[-1].startswith("(3 more command(s) left out")
    assert agent._INCOMPLETE_RE.search(kept[-1])


def test_one_oversized_part_is_cut_to_the_cap() -> None:
    lines = "\n".join(f"line {n} " + "z" * 60 for n in range(1000))
    kept = agent._within_hook_cap([f"$ lu big\n{lines}"])
    assert len(kept) == 1 and _hook_total(kept) <= agent.HOOK_MAX_CHARS
    assert kept[0].startswith("$ lu big")
    assert agent._INCOMPLETE_RE.search(kept[0])
    # and with more commands after it, the closing note fits too
    kept = agent._within_hook_cap([f"$ lu big\n{lines}", "$ lu next\nok"])
    assert _hook_total(kept) <= agent.HOOK_MAX_CHARS
    assert kept[-1].startswith("(1 more command(s) left out")


def test_parts_near_the_cap_leave_room_for_the_note() -> None:
    room = agent.HOOK_MAX_CHARS - len(agent.HOOK_PREAMBLE)
    first = "$ lu a\n" + "y" * (room - 900)
    parts = [first, "$ lu b\n" + "y" * 700, "$ lu c\n" + "y" * 700]
    kept = agent._within_hook_cap(parts)
    assert _hook_total(kept) <= agent.HOOK_MAX_CHARS
    assert kept[0] == first and "left out" in kept[-1]


def test_a_path_named_member_is_checked_by_its_name() -> None:
    argv = ["unused", "src/TEST.cbl"]
    assert not agent._spelled_as_source(argv, "please write a test for this")
    assert agent._spelled_as_source(argv, "is src/TEST.cbl used anywhere?")
    assert agent._spelled_as_source(["unused", "src/"], "anything unused?")


def test_run_command_ask_stays_in_the_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def fake(self: object, argv: list[str], flags: list[str], **kw: object):
        seen.append(argv)
        return 0, "answer", ""

    monkeypatch.setattr(CobolTools, "_run_child", fake)
    _tools(tmp_path).run_command(["ask", "--", "what is STAGE1"])
    assert seen[-1][:3] == ["ask", "--root", "."]


def test_a_files_from_prefix_is_checked_too(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "SECRET.cbl").write_text(PROGRAM)
    (root / "list.txt").write_text("../SECRET.cbl\n")
    with pytest.raises(ToolError, match="outside the workspace root"):
        _tools(root).run_command(["cobol", "lint", "--files-f", "list.txt"])


def test_a_glob_matching_more_than_the_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_GLOB_CHECKS", 3)
    for n in range(5):
        (tmp_path / f"P{n}.cbl").write_text(PROGRAM)
    with pytest.raises(ToolError, match="more than 3 paths"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "*.cbl"])


# -- 7: run_command takes the read-only commands init recommends -------------


def test_run_command_takes_the_analyze_group_report_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(CobolTools, "_run_child", lambda *a, **k: (0, "ok", ""))
    tools = _tools(tmp_path)
    (tmp_path / "A.cbl").write_text(PROGRAM)
    tools.run_command(["cobol", "analyze", "A.cbl"])
    tools.run_command(["--version"])


# -- 8: every PROC folder is named -------------------------------------------


@pytest.fixture
def two_proc_folders(tmp_path: Path) -> Path:
    for folder, name, text in (
        ("app/cbl", "STAGE1.cbl", PROGRAM),
        ("app/cpy", "INREC.cpy", COPYBOOK),
        ("app/jcl", "NIGHT.jcl", JCL),
        ("app/proc", "PA.prc", "//PA       PROC\n//S1       EXEC PGM=IEFBR14\n"),
        ("samples/proc", "PB.prc", "//PB       PROC\n//S1       EXEC PGM=IEFBR14\n"),
        (
            "samples/jcl",
            "J2.jcl",
            "//J2       JOB (A),'B'\n//S1       EXEC PB\n",
        ),
    ):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
        (tmp_path / folder / name).write_text(text)
    return tmp_path


def test_lineage_and_init_name_every_proc_folder(two_proc_folders: Path) -> None:
    checkout = _checkout(two_proc_folders)
    assert checkout.proc_bases() == ["app/proc", "samples/proc"]
    (argv,) = agent.lineage_argv(checkout)
    assert argv[-4:] == ["--proc-path", "app/proc", "--proc-path", "samples/proc"]
    assert "--proc-path app/proc --proc-path samples/proc" in agent._jcl_lines(checkout)


def test_reach_gets_the_proc_folders(two_proc_folders: Path) -> None:
    checkout = _checkout(two_proc_folders)
    (argv,) = agent.plan(
        "If IN-A in P.MASTER changes which fields of P.REPORT change?",
        checkout,
        None,
    )
    assert argv[0] == "reach"
    assert "--proc-path" in argv and "samples/proc" in argv


# -- 9: DISP on the next line; GDG generations -------------------------------


def test_disp_on_a_continuation_line_is_read(tmp_path: Path) -> None:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "J.jcl").write_text(
        "//J        JOB (A),'B'\n"
        "//PREDEL   EXEC PGM=IEFBR14\n"
        "//DD01     DD DSN=P.PSCOMP,\n"
        "//            DISP=(MOD,DELETE,DELETE)\n"
        "//S2       EXEC PGM=X\n"
        "//OUT      DD DSN=P.PSCOMP,\n"
        "//            DISP=(NEW,CATLG,DELETE),\n"
        "//            SPACE=(CYL,(1,1))\n"
        "//IN       DD DSN=P.BKUP(0),\n"
        "//            DISP=SHR\n"
        "//IN2      DD DISP=SHR,\n"
        "//            DSN=P.OTHER\n"
    )
    checkout = _checkout(tmp_path)
    assert "P.PSCOMP" in checkout.datasets
    assert "P.PSCOMP" not in checkout.read_datasets
    assert {"P.BKUP", "P.OTHER"} <= checkout.read_datasets


def test_an_old_input_deleted_after_its_step_is_still_read(tmp_path: Path) -> None:
    """CodeRabbit on PR 140 (second review): DISP=(OLD,DELETE,KEEP) reads
    the dataset; only (MOD,DELETE) is the clean-up idiom."""
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "J.jcl").write_text(
        "//J        JOB (A),'B'\n"
        "//S1       EXEC PGM=ORDPOST\n"
        "//IN       DD DSN=P.ORDERS,DISP=(OLD,DELETE,KEEP)\n"
    )
    assert "P.ORDERS" in _checkout(tmp_path).read_datasets


# -- 10: smaller ones --------------------------------------------------------


def test_init_reads_a_settings_file_with_a_bom(tmp_path: Path) -> None:
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "settings.json").write_bytes(
        b"\xef\xbb\xbf" + json.dumps({"permissions": {}}).encode()
    )
    ((path, text),) = agent._hook_writes(str(tmp_path))
    assert json.loads(text)["permissions"] == {}
    assert "hooks" in json.loads(text)


def test_cutting_a_long_hook_output_is_linear() -> None:
    """CodeRabbit on PR 140 (second review): with ``--max-lines 0`` every
    output line reaches the cut, which joined every prefix again."""
    import time

    from lucille.workspace.cli.ask import _cut_to

    text = "\n".join(f"line {n} of the output" for n in range(50_000))
    started = time.monotonic()
    cut = _cut_to(text, 12_000)
    assert time.monotonic() - started < 3
    assert len(cut) <= 12_000
    kept = cut.splitlines()
    assert kept[0] == "line 0 of the output"
    assert kept[-1] == f"... ({50_000 - len(kept) + 1} more lines; run it yourself)"


def test_a_recursive_glob_through_aliased_links_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (third review): links aliasing folders made
    ``**`` walk exponentially with no match to count; the walk is bounded
    before the pattern is expanded."""
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_GLOB_WALK", 50)
    level = tmp_path / "0"
    level.mkdir()
    try:
        for _depth in range(8):
            nxt = level / "n"
            nxt.mkdir()
            os.symlink(nxt, level / "a")
            os.symlink(nxt, level / "b")
            level = nxt
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(ToolError, match="more than 50 folders"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "0/**/*.cbl"])


def test_an_absolute_glob_through_a_link_out_of_the_root_is_refused(
    tmp_path: Path,
) -> None:
    """CodeRabbit on PR 140 (third review): an absolute pattern inside the
    root was not checked match by match."""
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SECRET.cbl").write_text(PROGRAM)
    try:
        os.symlink(outside, root / "link")
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(ToolError, match="leads outside the workspace root"):
        _tools(root).run_command(["cobol", "lint", "--glob", f"{root}/**/*.cbl"])


def test_a_huge_files_from_list_is_refused_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (third review): the list was read whole in the
    server before any limit applied."""
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_LIST_FILE_MAX", 10)
    (tmp_path / "list.txt").write_text("A.cbl\n" * 10)
    with pytest.raises(ToolError, match="larger than 10 bytes"):
        _tools(tmp_path).run_command(["cobol", "lint", "--files-from", "list.txt"])


def test_the_glob_walk_skips_hidden_folders_glob_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (fourth review): ``**`` does not go into hidden
    folders, so a large ``.git`` must not count against the walk; a hidden
    folder the pattern names itself is still walked."""
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_GLOB_WALK", 20)
    for n in range(40):
        (tmp_path / ".git" / "objects" / f"{n:02x}").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "A.cbl").write_text(PROGRAM)
    _tools(tmp_path).run_command(["cobol", "lint", "--glob", "**/*.cbl"])
    with pytest.raises(ToolError, match="more than 20 folders"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", ".git/**/*.cbl"])


def test_the_glob_checks_have_a_time_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (fourth review): glob discovery in the server
    had no time limit."""
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_GLOB_SECONDS", -1.0)
    (tmp_path / "A.cbl").write_text(PROGRAM)
    with pytest.raises(ToolError, match="seconds to check"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "**/*.cbl"])


def test_a_glob_matching_nothing_is_still_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (fifth reply): the time budget was checked only
    when a match came back, so a pattern matching nothing was unbounded;
    the folders it lists are walked first, against the budget."""
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_GLOB_SECONDS", -1.0)
    (tmp_path / "src").mkdir()
    with pytest.raises(ToolError, match="seconds to check"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "*/*.none"])
    monkeypatch.setattr(commands, "_GLOB_SECONDS", 10.0)
    monkeypatch.setattr(commands, "_GLOB_WALK", 6)
    for n in range(5):
        (tmp_path / "src" / f"d{n}").mkdir()
    for n in range(3):
        (tmp_path / "src" / "d0" / f"e{n}").mkdir()
    # one wildcard folder level lists the root and src's 5: within the cap
    _tools(tmp_path).run_command(["cobol", "lint", "--glob", "src/*/*.none"])
    with pytest.raises(ToolError, match="more than 6 folders"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "src/*/*/*.none"])


def test_the_patterns_of_one_command_share_one_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (fifth reply): each pattern had a deadline of
    its own; one command's patterns now share one."""
    from lucille.workspace.agent.tools import commands

    seen: set[float] = set()
    real = commands._check_deadline

    def record(pattern: str, deadline: float) -> None:
        seen.add(deadline)
        real(pattern, deadline)

    monkeypatch.setattr(commands, "_check_deadline", record)
    (tmp_path / "A.cbl").write_text(PROGRAM)
    (tmp_path / "B.cob").write_text(PROGRAM)
    _tools(tmp_path).run_command(["cobol", "lint", "*.cbl", "*.cob"])
    assert len(seen) == 1


def test_a_named_hidden_folder_after_a_wildcard_is_walked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (sixth reply): ``*/.hidden/**`` makes glob go
    into ``.hidden``, so the bounded walk must count that tree too, even
    when it holds no match."""
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_GLOB_WALK", 10)
    for n in range(20):
        (tmp_path / "src" / ".hidden" / f"d{n}").mkdir(parents=True)
    with pytest.raises(ToolError, match="more than 10 folders"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "*/.hidden/**/*.none"])


def test_repeated_recursive_parts_cannot_multiply_the_scan(tmp_path: Path) -> None:
    """CodeRabbit on PR 140 (seventh and eighth replies): ``**/**/**/x``
    made glob scan the same folders over and over, past what the walk
    counted, in the check and in the command it runs. Any pattern with two
    ``**`` parts is refused, so the command never gets one."""
    folder = tmp_path
    for n in range(12):
        folder = folder / f"d{n}"
        folder.mkdir()
    for pattern in ("**/**/**/**/**/**/missing.none", "**/d3/**/x.none"):
        with pytest.raises(ToolError, match="more than one `\\*\\*`"):
            _tools(tmp_path).run_command(["cobol", "lint", "--glob", pattern])
    _tools(tmp_path).run_command(["cobol", "lint", "--glob", "**/missing.none"])


def test_the_glob_walk_follows_the_pattern_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (eighth review): ``*/wanted/*.cbl`` must not
    count the unrelated folders under ``vendor/``, which glob never lists."""
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_GLOB_WALK", 10)
    for n in range(30):
        (tmp_path / "vendor" / f"v{n}").mkdir(parents=True)
    (tmp_path / "app" / "wanted").mkdir(parents=True)
    (tmp_path / "app" / "wanted" / "A.cbl").write_text(PROGRAM)
    _tools(tmp_path).run_command(["cobol", "lint", "--glob", "*/wanted/*.cbl"])
    with pytest.raises(ToolError, match="more than 10 folders"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "*/*/*.cbl"])


def test_parts_after_the_recursive_part_are_walked_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (ninth reply): for ``**/.hidden/*/*.none`` glob
    goes on into ``.hidden`` from every folder ``**`` reaches; the walk now
    follows the parts after ``**`` too, so a no-match hidden tree counts."""
    from lucille.workspace.agent.tools import commands

    monkeypatch.setattr(commands, "_GLOB_WALK", 10)
    for n in range(20):
        (tmp_path / "src" / ".hidden" / f"d{n}").mkdir(parents=True)
    with pytest.raises(ToolError, match="more than 10 folders"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "**/.hidden/*/*.none"])
    _tools(tmp_path).run_command(["cobol", "lint", "--glob", "**/*.none"])


def test_a_slow_listing_with_no_match_hits_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (tenth reply): glob checked the deadline only
    when it yielded a match, so one large folder with no match was
    unbounded. The check now reads the entries itself, the deadline checked
    at each one (the clock here moves one second per reading)."""
    import itertools
    import time

    from lucille.workspace.agent.tools import commands

    for n in range(100):
        (tmp_path / f"F{n}.txt").write_text("")
    clock = itertools.count()
    monkeypatch.setattr(commands, "_GLOB_SECONDS", 50.0)
    monkeypatch.setattr(time, "monotonic", lambda: float(next(clock)))
    with pytest.raises(ToolError, match="seconds to check"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "*.none"])


def test_a_folder_wildcard_listing_hits_the_deadline_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (eleventh reply): ``*/missing.none`` listed a
    large folder of files for its folder part with no deadline check."""
    import itertools
    import time

    from lucille.workspace.agent.tools import commands

    for n in range(100):
        (tmp_path / f"F{n}.txt").write_text("")
    clock = itertools.count()
    monkeypatch.setattr(commands, "_GLOB_SECONDS", 50.0)
    monkeypatch.setattr(time, "monotonic", lambda: float(next(clock)))
    with pytest.raises(ToolError, match="seconds to check"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "*/missing.none"])


def test_a_link_out_glob_matches_by_its_own_rules_is_refused(tmp_path: Path) -> None:
    """CodeRabbit on PR 140 (eleventh reply): lowercasing alone missed
    ``İ.cbl`` for ``?.cbl`` (it lowercases to two characters); the check
    matches as glob does too, so the link out is refused."""
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.cbl"
    outside.write_text(PROGRAM)
    try:
        os.symlink(outside, root / "İ.cbl")
    except (OSError, UnicodeError):
        pytest.skip("no such link here")
    with pytest.raises(ToolError, match="leads outside the workspace root"):
        _tools(root).run_command(["cobol", "lint", "--glob", "?.cbl"])


def test_a_recursive_walk_listing_hits_the_deadline_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on PR 140 (twelfth reply): the ``**`` walk read a whole
    folder before its first deadline check; ``**/*.none`` over one large
    folder of files is now bounded while it is read."""
    import itertools
    import time

    from lucille.workspace.agent.tools import commands

    for n in range(100):
        (tmp_path / f"F{n}.txt").write_text("")
    clock = itertools.count()
    monkeypatch.setattr(commands, "_GLOB_SECONDS", 50.0)
    monkeypatch.setattr(time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(commands, "_matches", lambda *a: iter(()))  # walk only
    with pytest.raises(ToolError, match="seconds to check"):
        _tools(tmp_path).run_command(["cobol", "lint", "--glob", "**/*.none"])
