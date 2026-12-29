"""Health, screens and batch chains on the map, and the viewer's wording."""

from __future__ import annotations

from pathlib import Path

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import page
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.health import build_health, cobol_lint
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    load_scan,
)


def _scan(files: list[ScanFile], links: list[ScanLink]) -> ScanData:
    return ScanData("/repo", "2026-11-24T00:00:00Z", files, links)


def _issue(health: dict, issue_id: str) -> dict:
    return next(i for i in health["issues"] if i["id"] == issue_id)


def test_health_from_the_scan(db: Path, repo: Path) -> None:
    health = build_graph(load_scan(db), repo)["health"]
    missing = _issue(health, "scan:missing-program")
    assert missing["severity"] == "low"
    assert "NOWHERE" in missing["detail"]
    assert missing["items"] == ["f:cbl/ORDMAIN.cbl"]
    assert missing["locations"][0]["file"] == "cbl/ORDMAIN.cbl"
    assert missing["notes"]["f:cbl/ORDMAIN.cbl"] == "NOWHERE"


def test_health_parse_dynamic_and_order(tmp_path: Path) -> None:
    files = [
        ScanFile(1, "a.cbl", "cobol", "program", "A", "ok"),
        ScanFile(2, "b.cbl", "cobol", "program", "B", "partial", "line 9: bad"),
    ]
    links = [
        ScanLink(1, "A", "calls", "WS-PGM", "variable", None, "unresolved", 12),
        ScanLink(1, "A", "includes", "GONE", "copybook", None, "unresolved", 4),
    ]
    health = build_health(_scan(files, links), tmp_path)
    ids = [i["id"] for i in health["issues"]]
    assert ids == ["scan:missing-copybook", "scan:parse", "scan:dynamic-call"]
    parse = _issue(health, "scan:parse")
    assert parse["notes"] == {"f:b.cbl": "line 9: bad"}
    dynamic = _issue(health, "scan:dynamic-call")
    assert dynamic["locations"] == [{"file": "a.cbl", "line": 12}]
    assert dynamic["notes"]["f:a.cbl"] == "CALL WS-PGM"


def test_health_from_lint(tmp_path: Path) -> None:
    (tmp_path / "a.cbl").write_text("A")
    (tmp_path / "b.cbl").write_text("B")
    files = [
        ScanFile(1, "a.cbl", "cobol", "program", "A", "ok"),
        ScanFile(2, "b.cbl", "cobol", "program", "B", "ok"),
        ScanFile(3, "c.cbl", "cobol", "program", "C", "ok"),  # unreadable
        ScanFile(4, "x.cpy", "cobol", "copybook", "X", "ok"),
    ]
    links = [ScanLink(2, "B", "includes", "X", "copybook", 4, "resolved", 3)]

    def lint(path: str, text: str) -> list[tuple[str, str, str, int | None]]:
        return [
            ("go-to", "warning", f"GO TO in {text}", 5),
            ("go-to", "error", "worse", None),
            ("undefined-name", "error", "WS-Y", 7),
            ("style", "info", "ignored", 1),
        ]

    health = build_health(_scan(files, links), tmp_path, lint)
    go_to = _issue(health, "lint:go-to")
    assert go_to["severity"] == "high"
    assert go_to["title"] == "Lint: go-to (4 findings)"
    assert go_to["notes"]["f:a.cbl"] == "GO TO in A; worse"
    undefined = _issue(health, "lint:undefined-name")
    assert undefined["title"] == "Lint: undefined-name (1 finding)"
    assert undefined["items"] == ["f:a.cbl"]  # b.cbl copies X: skipped
    assert not any(i["id"] == "lint:style" for i in health["issues"])


def test_health_titles_use_clean_singular_and_plural(tmp_path: Path) -> None:
    files = [
        ScanFile(1, "a.cbl", "cobol", "program", "A", "partial", "bad syntax"),
        ScanFile(
            2,
            "b.cbl",
            "cobol",
            "program",
            "B",
            "partial",
            "COPY DFHAID was not expanded",
        ),
        ScanFile(3, "c.cbl", "cobol", "program", "C", "ok"),
        ScanFile(4, "d.cpy", "cobol", "copybook", "D", "ok"),
    ]
    links = [
        ScanLink(1, "A", "calls", "WS-PGM", "variable", None, "unresolved", 10),
        ScanLink(1, "A", "includes", "MISSING1", "copybook", None, "unresolved", 4),
        ScanLink(1, "A", "calls", "EXT1", "program", None, "unresolved", 12),
        ScanLink(1, "A", "calls", "EXT2", "program", None, "unresolved", 13),
        ScanLink(2, "B", "includes", "DFHAID", "copybook", None, "system", 2),
    ]
    scan = ScanData(
        "/repo",
        "2026-11-24T00:00:00Z",
        files,
        links,
        lint=[(1, "single-rule", "warning", "once", "", 5)],
        unused=[
            (3, "program", "C", 1, "unreached"),
            (4, "copybook", "D", 1, "not copied"),
        ],
    )
    issues = {i["id"]: i for i in build_health(scan, tmp_path)["issues"]}
    assert issues["scan:parse"]["title"] == "1 member could not be read completely"
    assert (
        issues["scan:supplied-copybooks"]["title"]
        == "1 program copies IBM-supplied or generated copybooks"
    )
    assert (
        issues["scan:missing-copybook"]["title"]
        == "1 copybook named in the code is not in the repository"
    )
    assert (
        issues["scan:missing-program"]["title"]
        == "2 programs named in the code are not in the repository"
    )
    assert (
        issues["scan:dynamic-call"]["title"]
        == "1 CALL through a variable the scan could not follow"
    )
    assert (
        issues["scan:unused"]["title"]
        == "1 program and 1 copybook nothing in the repository uses"
    )
    assert issues["lint:single-rule"]["title"] == "Lint: single-rule (1 finding)"
    assert all("(s)" not in i["title"] for i in issues.values())


def test_cobol_lint_reads_one_program() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. T.\n"
        "       PROCEDURE DIVISION.\n           GOBACK.\n"
    )
    findings = cobol_lint("t.cbl", source)
    assert all(len(f) == 4 for f in findings)
    assert isinstance(cobol_lint("t.cbl", "not cobol at all"), list)


def _shop(root: Path) -> Path:
    for d in ("cbl", "bms", "jcl", "csd"):
        (root / d).mkdir(parents=True, exist_ok=True)
    body = "       PROCEDURE DIVISION.\n"
    head = "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. {}.\n"
    (root / "cbl" / "ORDMAIN.cbl").write_text(
        head.format("ORDMAIN")
        + body
        + "           EXEC CICS SEND MAP('ORDMAP') MAPSET('ORDSET') END-EXEC\n"
        + "           CALL 'ORDCALC'\n           GOBACK.\n"
    )
    (root / "cbl" / "ORDCALC.cbl").write_text(
        head.format("ORDCALC") + body + "           GOBACK.\n"
    )
    (root / "cbl" / "ORDINQ.cbl").write_text(
        head.format("ORDINQ")
        + body
        + "           EXEC CICS SEND MAP('INQMAP') MAPSET('INQSET') END-EXEC\n"
        + "           GOBACK.\n"
    )
    for name in ("ORDSET", "INQSET"):
        (root / "bms" / f"{name}.bms").write_text(
            f"{name:<8} DFHMSD TYPE=MAP,LANG=COBOL,MODE=INOUT\n"
            f"{name[:3] + 'MAP':<8} DFHMDI SIZE=(24,80)\n"
            "         DFHMSD TYPE=FINAL\n"
            "         END\n"
        )
    (root / "csd" / "SHOP.csd").write_text(
        "DEFINE TRANSACTION(ORD1) GROUP(SHOP) PROGRAM(ORDMAIN)\n"
    )
    for job, reads, writes in (
        ("JOBA", None, "PROD.A"),
        ("JOBB", "PROD.A", "PROD.B"),
        ("JOBC", "PROD.B", None),
    ):
        cards = [f"//{job:<8} JOB (ACCT),'X',CLASS=A", "//STEP010  EXEC PGM=IEFBR14"]
        if reads:
            cards.append(f"//IN       DD  DSN={reads},DISP=SHR")
        if writes:
            cards.append(f"//OUT      DD  DSN={writes},DISP=(NEW,CATLG)")
        (root / "jcl" / f"{job}.jcl").write_text("\n".join(cards) + "\n")
    return root


def test_screens_and_batch_chains(tmp_path: Path) -> None:
    root = _shop(tmp_path / "shop")
    db = tmp_path / "scan.db"
    scan_repository(root, db, jobs=1)
    graph = build_graph(load_scan(db), root)
    screens = {s["id"]: s for s in graph["screens"]}
    assert set(screens) == {"screen:tran:ORD1", "screen:map:INQSET"}
    tran = screens["screen:tran:ORD1"]
    assert tran["url"] == "TRAN ORD1"
    assert tran["file"] == "cbl/ORDMAIN.cbl"
    behind = {b["id"]: b["kind"] for b in tran["behind"]}
    assert behind["f:cbl/ORDMAIN.cbl"] == "screen"
    assert behind["f:bms/ORDSET.bms"] == "part"
    assert behind["f:cbl/ORDCALC.cbl"] == "server"
    inq = screens["screen:map:INQSET"]
    assert inq["url"] == "MAPSET INQSET"
    assert inq["file"] == "cbl/ORDINQ.cbl"

    chain = next(f for f in graph["flows"] if f["id"].startswith("chain."))
    assert chain["title"] == "Jobs linked by datasets: JOBA, JOBB, JOBC"
    assert [s["ref"] for s in chain["steps"]] == [
        "f:jcl/JOBA.jcl",
        "f:jcl/JOBB.jcl",
        "f:jcl/JOBC.jcl",
    ]
    assert "PROD.B" in chain["steps"][2]["note"]


def test_viewer_wording_is_swapped() -> None:
    for name, pairs in page.UI_TEXT.items():
        source = (page.ASSETS / "ui" / name).read_text("utf-8")
        for old, _new in pairs:
            assert source.count(old) == 1, f"floorplan changed its wording in ui/{name}"
    graph_page = page._ui_scripts()
    assert "Supabase" not in graph_page
    assert "lu cobol lint" in graph_page
    assert "node floorplan/serve.mjs" not in graph_page
    assert "const CMD = 'lu floorplan build';" in graph_page
    assert 'aria-label="Close tour"' in graph_page

    template = page.viewer_template()
    assert "node floorplan/serve.mjs" not in template
    assert "restart <code>serve.mjs</code>" not in template
    assert "<code>lu floorplan serve</code>" in template
    assert "copy('lu floorplan serve'," in template
    for expected in (
        'id="z-out" title="Zoom out (−)" aria-label="Zoom out"',
        'id="z-fit" title="Fit to screen (F)" aria-label="Fit map to view"',
        'id="z-in" title="Zoom in (+)" aria-label="Zoom in"',
        'id="ask-input" aria-label="Ask a question about this codebase"',
        'id="ask-send" type="submit" title="Ask" aria-label="Send question"',
        'id="search" aria-label="Search programs, transactions, copybooks, and datasets"',
        "/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || '') || t.isContentEditable",
        "$('#modal [data-close]')?.click();",
        "if (/^#view=(?!map$)/.test(location.hash)) return;",
        'id="flowbar" class="glass" role="region" aria-label="Flow walkthrough" hidden',
        'id="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"',
        'id="toast" class="glass" role="status" aria-live="polite"',
        'id="palette" role="dialog" aria-modal="true" aria-label="Search map"',
        'id="flows-btn" aria-label="Flows" aria-haspopup="true" aria-expanded="false"',
        'id="filters-btn" title="Connection types" aria-label="Connection types" '
        'aria-haspopup="true" aria-expanded="false"',
        "const syncMenuAria = () => {",
        "let palReturn = null;",
        '<h2 id="modal-title">${h(title)}</h2>',
        'aria-label="Delete flow"',
        'data-new tabindex="0" role="button"',
        "const wirePanelRow = (a, fn) => {",
        "panel.querySelector('[data-goroot]')?.addEventListener('click', "
        "() => { if (state.flow) stopFlow(); go('root'); });",
        'aria-label="Copy path"',
        'aria-label="Close answer"',
        "padding: 1px 4px; border-radius: 5px;",
        "if (ev.defaultPrevented) return;",
        "document.getElementById('zl-cmd-palette')?.hidden === false",
        "if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); "
        "ev.stopPropagation(); fn(); }",
    ):
        assert expected in template

    # Both #flowmenu onKey and wirePanelRow must stop propagation on Enter/Space.
    assert (
        template.count(
            "if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); "
            "ev.stopPropagation(); fn(); }"
        )
        == 2
    )


def test_stitch_shell_round3_fixes() -> None:
    from tests.workspace.floorplan._ui_helpers import load_ui_text

    theme_css = load_ui_text("95-shell/styles/10-theme-map.css")
    ctx = load_ui_text("95-shell/00-context.js")
    chrome = load_ui_text("95-shell/20-chrome.js")
    home = load_ui_text("95-shell/30-view-home.js")
    programs = load_ui_text("95-shell/32-view-programs.js")
    router = load_ui_text("95-shell/90-router.js")

    # P0-1: mobile #flowbar flex override must not defeat [hidden]
    assert (
        "body.zl-has-sidebar #flowbar[hidden] {\n  display: none !important;\n}"
        in theme_css
    )
    assert "body.zl-has-sidebar #flowbar:not([hidden]) {" in theme_css
    assert (
        "@media (max-width: 640px) {\n  body.zl-has-sidebar #flowbar {" not in theme_css
    )

    # P0-2: playInMap refits out of hidden-stage scale; openInMap only skips fit
    # when revealing a leaf or changing containers
    assert "function playInMap(flowId) {" in ctx
    play_block = ctx.split("function playInMap(flowId) {", 1)[1].split(
        "function showScreenBehind", 1
    )[0]
    assert "skipFit" not in play_block
    assert "shell.setView?.('map', hasFlow ? { skipPush: true } : {});" in play_block

    open_block = ctx.split("function openInMap(id) {", 1)[1].split(
        "function playInMap", 1
    )[0]
    assert "SC.state && SC.state.container !== id" in open_block
    assert "skipFit: willReveal || changingContainer" in open_block

    # P1-1: command palette keydown cannot bubble to viewer.html window handler
    assert (
        "cmdPal.addEventListener('keydown', (e) => { e.stopPropagation(); });" in chrome
    )

    # P1-2: capture-phase guard lets Escape reach #modal's close handler on Stitch views
    modal_guard = (
        "if (document.getElementById('modal')?.classList.contains('open')) return;"
    )
    shell_guard = "if (!document.body.classList.contains('zl-shell-active')) return;"
    assert modal_guard in router
    assert router.index(modal_guard) < router.index(shell_guard)

    # Round 3: formatRule tuple unpacking + cancelHomeAsk SSE abort on view switch
    assert "const formatRule = (r) => {" in programs
    assert "const origin = r[3];" in programs
    assert "const para = r[4] ? String(r[4]) : '';" in programs
    assert "const member = r[5] ? String(r[5]) : '';" in programs
    assert "function cancelHomeAsk() {" in home
    assert "fetch('/api/cancel'" in home
    assert "if (prevView === 'home' && view !== 'home') S.cancelHomeAsk?.();" in router
