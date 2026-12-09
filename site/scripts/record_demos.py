#!/usr/bin/env python3
"""Record the 4 showcase videos and poster frames for site/media/.

Uses Playwright + local Chrome and ffmpeg to produce compact, browser-universal
1200x750 (16:10) H.264 MP4 clips with +faststart and matching JPG poster frames:

  1. site/media/demo-floorplan.mp4   Live AWS CardDemo `lu floorplan` UI tour
  2. site/media/demo-batch-test.mp4  Off-mainframe `lu mock app run` + line trace
  3. site/media/demo-ai-agent.mp4    `lu init` + `lu ask` blast radius on CardDemo
  4. site/media/demo-testdata.mp4    `lu testdata` IBM-037 EBCDIC + decode

Prerequisites:
  - `.venv/bin/lu` installed (`uv sync --all-packages --locked --no-dev`)
  - `/tmp/carddemo-floorplan` built (built automatically if missing)
  - `playwright` Python package + Chrome (`/usr/bin/google-chrome`)
  - `ffmpeg` on PATH
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[2]
MEDIA_DIR = REPO_ROOT / "site" / "media"
FLOORPLAN_DIR = Path("/tmp/carddemo-floorplan")
CARDDEMO_DIR = Path("/tmp/carddemo")
CHROME_BIN = os.environ.get("CHROME_BIN", "/usr/bin/google-chrome")
WIDTH, HEIGHT = 1200, 750


def ensure_floorplan_built() -> None:
    if (FLOORPLAN_DIR / "index.html").exists():
        return
    if not CARDDEMO_DIR.exists():
        subprocess.run(
            [
                "git",
                "clone",
                "--depth=1",
                "https://github.com/aws-samples/aws-mainframe-modernization-carddemo.git",
                str(CARDDEMO_DIR),
            ],
            check=True,
        )
    lu = REPO_ROOT / ".venv" / "bin" / "lu"
    subprocess.run(
        [
            str(lu),
            "floorplan",
            "build",
            "--lint",
            "--no-progress",
            "--out",
            str(FLOORPLAN_DIR),
            str(CARDDEMO_DIR),
        ],
        check=True,
    )


def transcode(
    webm_path: Path,
    out_mp4: Path,
    out_poster: Path,
    *,
    trim_start: float = 0.0,
    poster_at: float = 1.0,
    max_duration: float | None = None,
) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{trim_start:.2f}",
        "-i",
        str(webm_path),
    ]
    if max_duration is not None:
        cmd += ["-t", f"{max_duration:.2f}"]
    cmd += [
        "-vf",
        f"scale={WIDTH}:{HEIGHT}:flags=lanczos,fps=30",
        "-c:v",
        "libx264",
        "-preset",
        "slow",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-an",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-ss",
            f"{poster_at:.2f}",
            "-i",
            str(out_mp4),
            "-frames:v",
            "1",
            "-q:v",
            "3",
            str(out_poster),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


def start_static_server(directory: Path) -> tuple[socketserver.TCPServer, int]:
    handler = functools.partial(_QuietHandler, directory=str(directory))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


def record_floorplan(tmp_dir: Path) -> None:
    """Clip 1: Live tour of the built AWS CardDemo floorplan UI."""
    ensure_floorplan_built()
    httpd, port = start_static_server(FLOORPLAN_DIR)
    vid_dir = tmp_dir / "fp_vid"
    vid_dir.mkdir(exist_ok=True)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=CHROME_BIN, headless=True)
            ctx = browser.new_context(
                viewport={"width": WIDTH, "height": HEIGHT},
                record_video_dir=str(vid_dir),
                record_video_size={"width": WIDTH, "height": HEIGHT},
            )
            page = ctx.new_page()
            t0 = time.monotonic()
            page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
            time.sleep(0.7)

            # Open Full Map & dismiss onboarding before the kept footage begins
            page.locator("button:visible", has_text="Explore full map").first.click()
            time.sleep(0.7)
            skip = page.locator("button:visible", has_text="Skip")
            if skip.count():
                skip.first.click()
                time.sleep(0.5)

            # Inject a subtle visible cursor dot so clicks feel intentional
            page.evaluate(
                """() => {
                  const dot = document.createElement('div');
                  dot.id = '__rec_cursor';
                  Object.assign(dot.style, {
                    position: 'fixed', width: '16px', height: '16px',
                    borderRadius: '50%', pointerEvents: 'none', zIndex: '999999',
                    border: '2px solid rgba(247,244,236,0.9)',
                    background: 'rgba(148,145,121,0.45)',
                    transform: 'translate(-50%,-50%)', left: '-40px', top: '-40px',
                    transition: 'transform 0.12s ease, opacity 0.15s ease'
                  });
                  document.body.appendChild(dot);
                  window.addEventListener('mousemove', e => {
                    dot.style.left = e.clientX + 'px';
                    dot.style.top = e.clientY + 'px';
                  });
                  window.addEventListener('mousedown', () => {
                    dot.style.transform = 'translate(-50%,-50%) scale(0.72)';
                  });
                  window.addEventListener('mouseup', () => {
                    dot.style.transform = 'translate(-50%,-50%) scale(1)';
                  });
                }"""
            )

            trim_start = time.monotonic() - t0 + 0.15

            def glide_and_click(locator, steps: int = 16, pause_before: float = 0.25) -> None:
                box = locator.bounding_box()
                if box:
                    cx = box["x"] + box["width"] * 0.5
                    cy = box["y"] + box["height"] * 0.5
                    page.mouse.move(cx, cy, steps=steps)
                    time.sleep(pause_before)
                    page.mouse.click(cx, cy)
                else:
                    locator.click()

            # Beat 1: Full architecture map overview (2.4s)
            time.sleep(2.4)

            # Beat 2: Click Accounts -> zooms into Accounts + shows 61 validations & rules (3.6s)
            acct = page.locator("a:visible, button:visible, div:visible", has_text="Accounts").last
            glide_and_click(acct)
            time.sleep(3.6)

            # Beat 3: Switch to CRUD matrix (3.4s)
            crud_btn = page.locator("button:visible", has_text="CRUD matrix").first
            glide_and_click(crud_btn)
            time.sleep(3.4)

            # Beat 4: Switch to Impact & inspect CVACT01Y (4.0s)
            impact_btn = page.locator("button:visible", has_text="Impact").first
            glide_and_click(impact_btn)
            time.sleep(0.55)
            inp = page.locator("input:visible").first
            glide_and_click(inp, steps=12, pause_before=0.15)
            inp.type("CVACT01Y", delay=55)
            time.sleep(0.55)
            page.keyboard.press("ArrowDown")
            page.keyboard.press("Enter")
            time.sleep(3.2)

            video_path = Path(page.video.path())
            ctx.close()
            browser.close()

        transcode(
            video_path,
            MEDIA_DIR / "demo-floorplan.mp4",
            MEDIA_DIR / "demo-floorplan.jpg",
            trim_start=trim_start,
            poster_at=5.5,
        )
    finally:
        httpd.shutdown()


STAGE_HTML_SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; width: 1200px; height: 750px; overflow: hidden;
    background: #151411; color: #f1ece0;
    font-family: "IBM Plex Mono", "DejaVu Sans Mono", "Liberation Mono", ui-monospace, monospace;
    -webkit-font-smoothing: antialiased;
  }
  .shell {
    width: 1200px; height: 750px;
    display: flex; flex-direction: column;
    background: #151411;
  }
  .caption-bar {
    height: 46px; flex-shrink: 0;
    display: flex; align-items: center; justify-content: space-between;
    padding: 0 28px;
    background: #1c1b17;
    border-bottom: 1px solid #2b2923;
    font-family: "Source Sans 3", -apple-system, "Segoe UI", sans-serif;
    font-size: 15px; color: #c7c1b2;
  }
  .caption-step {
    font-family: "IBM Plex Mono", "DejaVu Sans Mono", monospace;
    font-size: 13px; color: #a9a68b; letter-spacing: 0.02em;
  }
  .caption-text { font-weight: 500; color: #f1ece0; }
  .term-body {
    flex: 1; padding: 26px 32px; overflow: hidden;
    font-size: 16.5px; line-height: 1.56; white-space: pre-wrap;
  }
  .line { min-height: 1.56em; }
  .prompt { color: #a9a68b; font-weight: 600; }
  .cmd { color: #faf7ef; font-weight: 600; }
  .dim { color: #8c877a; }
  .ok { color: #9fc48d; }
  .accent { color: #d8cfa8; font-weight: 600; }
  .warn { color: #e2b46d; }
  .err { color: #e68674; font-weight: 600; }
  .cursor {
    display: inline-block; width: 9px; height: 18px; vertical-align: -3px;
    background: #d8cfa8; margin-left: 2px;
  }

  /* Split trace layout for Clip 2 scene 2 */
  .trace-wrap {
    flex: 1; display: grid; grid-template-columns: 1.42fr 1fr;
    overflow: hidden;
  }
  .trace-code {
    padding: 18px 20px; border-right: 1px solid #2b2923;
    font-size: 14.5px; line-height: 1.52; overflow: hidden;
  }
  .trace-side {
    padding: 20px 24px; background: #191814;
    display: flex; flex-direction: column; gap: 16px;
    font-size: 14.5px; line-height: 1.52;
  }
  .t-row {
    display: flex; padding: 1px 8px; border-radius: 3px; white-space: pre;
    border-left: 3px solid transparent;
  }
  .t-row.hit { background: rgba(159, 196, 141, 0.08); }
  .t-row.cur { background: rgba(159, 196, 141, 0.22); border-left-color: #9fc48d; }
  .t-row.mock { background: rgba(226, 180, 109, 0.2); border-left-color: #e2b46d; }
  .t-ln { width: 32px; text-align: right; padding-right: 12px; color: #747065; flex-shrink: 0; }
  .t-cnt { width: 38px; text-align: right; padding-right: 10px; color: #9fc48d; flex-shrink: 0; }
  .side-box {
    border: 1px solid #2b2923; border-radius: 5px; background: #141310;
    padding: 12px 14px;
  }
  .side-k {
    font-family: "Source Sans 3", -apple-system, sans-serif;
    font-size: 12.5px; text-transform: uppercase; letter-spacing: 0.06em;
    color: #9e998b; margin-bottom: 6px;
  }
  .callout {
    padding: 12px 14px; border-radius: 5px;
    background: rgba(226, 180, 109, 0.12);
    border-left: 3px solid #e2b46d;
    font-family: "Source Sans 3", -apple-system, sans-serif;
    font-size: 15.5px; color: #f4efe2; line-height: 1.45;
  }
  .callout.ok-box {
    background: rgba(159, 196, 141, 0.12);
    border-left-color: #9fc48d;
  }
  .row-hi { color: #9fc48d; font-weight: 600; }
  .row-hold { color: #e2b46d; font-weight: 600; }
  .row-dim { color: #7b776c; }
</style>
</head>
<body>
<div class="shell">
  <div class="caption-bar">
    <span class="caption-text" id="cap-text"></span>
    <span class="caption-step" id="cap-step"></span>
  </div>
  <div class="term-body" id="stage"></div>
</div>
<script>
window.setCaption = (text, step) => {
  document.getElementById('cap-text').textContent = text;
  document.getElementById('cap-step').textContent = step;
};
window.clearStage = () => {
  const s = document.getElementById('stage');
  s.className = 'term-body';
  s.innerHTML = '';
};
window.addLine = (html) => {
  const s = document.getElementById('stage');
  const d = document.createElement('div');
  d.className = 'line';
  d.innerHTML = html;
  s.appendChild(d);
  s.scrollTop = s.scrollHeight;
  return d;
};
window.typeCommand = async (prompt, text, charMs) => {
  const d = window.addLine('<span class="prompt">' + prompt + '</span><span class="cmd"></span><span class="cursor"></span>');
  const cmdSpan = d.querySelector('.cmd');
  const cur = d.querySelector('.cursor');
  for (let i = 0; i < text.length; i++) {
    cmdSpan.textContent += text[i];
    await new Promise(r => setTimeout(r, charMs));
  }
  await new Promise(r => setTimeout(r, 140));
  cur.remove();
};
</script>
</body>
</html>
"""


def record_scripted_clip(
    tmp_dir: Path,
    name: str,
    runner,
    *,
    poster_at: float,
) -> None:
    html_file = tmp_dir / f"{name}.html"
    html_file.write_text(STAGE_HTML_SHELL, encoding="utf-8")
    vid_dir = tmp_dir / f"{name}_vid"
    vid_dir.mkdir(exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME_BIN, headless=True)
        ctx = browser.new_context(
            viewport={"width": WIDTH, "height": HEIGHT},
            record_video_dir=str(vid_dir),
            record_video_size={"width": WIDTH, "height": HEIGHT},
        )
        page = ctx.new_page()
        t0 = time.monotonic()
        page.goto(f"file://{html_file}", wait_until="load")
        time.sleep(0.25)
        trim_start = time.monotonic() - t0
        runner(page)
        video_path = Path(page.video.path())
        ctx.close()
        browser.close()

    transcode(
        video_path,
        MEDIA_DIR / f"{name}.mp4",
        MEDIA_DIR / f"{name}.jpg",
        trim_start=trim_start,
        poster_at=poster_at,
    )


def run_batch_test_clip(page) -> None:
    """Clip 2: Run 2-job batch off-mainframe + cut to live line-by-line COBOL trace."""
    # Scene 1: Terminal run of lu mock app run (0 -> ~6.2s)
    page.evaluate(
        '() => window.setCaption("Run a 2-job JCL batch locally with mocked DB2 & CALLs", "1 / 2 · lu mock app run")'
    )
    page.evaluate('() => window.typeCommand("~/appflow $ ", "lu mock app run app.toml --record --trace trace", 26)')
    time.sleep(1.55)

    lines = [
        ('<span class="dim">compiling CUSTEXT.cbl (DB2 SELECT + CALL RISKCHK spliced)</span>', 0.35),
        ('<span class="dim">compiling CUSTRPT.cbl</span>', 0.25),
        ("", 0.12),
        ('job <span class="accent">NITEXT</span>  <span class="dim">(jcl/NITEXT.jcl)</span>   <span class="ok">recorded</span>   2/2 steps ran, 1 stubbed', 0.35),
        ('job <span class="accent">DAYRPT</span>  <span class="dim">(jcl/DAYRPT.jcl)</span>   <span class="ok">recorded</span>   4/4 steps ran', 0.35),
        ('<span class="ok">APP appflow: recorded (2 jobs: 2 recorded)</span>', 0.30),
        ("", 0.15),
        ('<span class="dim">PROD.CUST.REPORT (output after SORT + CUSTRPT):</span>', 0.25),
        ('  00006 ANNA          101', 0.16),
        ('  00005 MIKE          500', 0.16),
        ('  00002 ZOE           250', 0.16),
        ('  <span class="accent">TOTAL               851</span>   <span class="dim">(BOB held by RISKCHK mock; ALICE &amp; CAROL &le; 100)</span>', 0.35),
        ("", 0.15),
        ('lines that ran, on the source: <span class="ok">trace/index.html</span>', 1.45),
    ]
    for html, delay in lines:
        page.evaluate("(h) => window.addLine(h)", html)
        time.sleep(delay)

    # Scene 2: Cut to line-by-line COBOL trace view (~8.5s)
    page.evaluate(
        '() => window.setCaption("Inspect the exact COBOL path and mocked boundaries (trace/index.html)", "2 / 2 · CUSTEXT.cbl trace")'
    )
    cobol_lines = [
        (33, "MAIN-PARA."),
        (34, "    EXEC SQL SELECT LIMIT_AMT INTO :WS-LIMIT"),
        (35, "      FROM CUST_LIMITS WHERE REGION = 'ALL' END-EXEC"),
        (40, "    IF SQLCODE NOT = 0  MOVE 16 TO RETURN-CODE  GOBACK END-IF"),
        (44, "    OPEN INPUT CUST-IN OUTPUT CUST-OUT"),
        (50, "    PERFORM READ-PARA"),
        (51, '    PERFORM UNTIL WS-EOF = "Y"'),
        (52, "        IF CI-BALANCE > WS-LIMIT"),
        (53, '            CALL "RISKCHK" USING CI-ID, WS-HOLD'),
        (55, '            IF WS-HOLD NOT = "Y"'),
        (56, "                MOVE CUST-IN-REC TO CUST-OUT-REC"),
        (57, "                WRITE CUST-OUT-REC"),
        (58, "                ADD 1 TO WS-KEPT"),
        (59, "            END-IF"),
        (60, "        END-IF"),
        (61, "        PERFORM READ-PARA"),
        (62, "    END-PERFORM"),
        (63, "    CLOSE CUST-IN CUST-OUT  GOBACK."),
    ]

    states = [
        {
            "cur": 34,
            "is_mock": True,
            "hits": {33: 1, 34: 1},
            "callout_cls": "callout",
            "callout": "DB2 mock intercepted EXEC SQL SELECT -> returned WS-LIMIT = 100, SQLCODE = 0 (no DB2 needed).",
            "limit": "00100 (from DB2 mock)",
            "in_cur": -1,
            "held": None,
            "written": [],
        },
        {
            "cur": 57,
            "is_mock": False,
            "hits": {33: 1, 34: 1, 40: 1, 44: 1, 50: 1, 51: 2, 52: 2, 53: 1, 55: 1, 56: 1, 57: 1},
            "callout_cls": "callout ok-box",
            "callout": "00002 ZOE (bal 250 > 100) cleared by RISKCHK -> written to PROD.CUST.HIGH.",
            "limit": "00100 (from DB2 mock)",
            "in_cur": 1,
            "held": None,
            "written": ["00002 ZOE    00250"],
        },
        {
            "cur": 53,
            "is_mock": True,
            "hits": {33: 1, 34: 1, 40: 1, 44: 1, 50: 1, 51: 3, 52: 3, 53: 2, 55: 1, 56: 1, 57: 1, 58: 1, 61: 2},
            "callout_cls": "callout",
            "callout": 'CALL "RISKCHK" mock fired for 00003 BOB -> returned WS-HOLD = "Y". Record skipped.',
            "limit": "00100 (from DB2 mock)",
            "in_cur": 2,
            "held": 2,
            "written": ["00002 ZOE    00250"],
        },
        {
            "cur": 63,
            "is_mock": False,
            "hits": {33: 1, 34: 1, 40: 1, 44: 1, 50: 1, 51: 7, 52: 6, 53: 4, 55: 4, 56: 3, 57: 3, 58: 3, 61: 6, 63: 1},
            "callout_cls": "callout ok-box",
            "callout": "Job 1 done (RC=0): 3 customers kept -> Job 2 DAYRPT sorts by name & totals 851.",
            "limit": "00100 (from DB2 mock)",
            "in_cur": 6,
            "held": 2,
            "written": ["00002 ZOE    00250", "00005 MIKE   00500", "00006 ANNA   00101"],
        },
    ]

    in_rows = [
        "00001 ALICE  00050",
        "00002 ZOE    00250",
        "00003 BOB    00120",
        "00004 CAROL  00099",
        "00005 MIKE   00500",
        "00006 ANNA   00101",
    ]

    for st in states:
        payload = json.dumps({"cobol": cobol_lines, "st": st, "in_rows": in_rows})
        page.evaluate(
            """(raw) => {
              const { cobol, st, in_rows } = JSON.parse(raw);
              const stage = document.getElementById('stage');
              stage.className = 'trace-wrap';
              const esc = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
              const codeHtml = cobol.map(([ln, txt]) => {
                const cnt = st.hits[ln] || 0;
                const cls = ln === st.cur ? (st.is_mock ? 't-row mock' : 't-row cur') : (cnt ? 't-row hit' : 't-row');
                return '<div class="' + cls + '"><span class="t-ln">' + ln + '</span><span class="t-cnt">' + (cnt ? cnt + 'x' : '') + '</span><span>' + esc(txt) + '</span></div>';
              }).join('');

              const inHtml = in_rows.map((r, i) => {
                if (i === st.held) return '<div class="row-hold">&times; ' + r + '  (HELD)</div>';
                if (i === st.in_cur) return '<div class="row-hi">&rsaquo; ' + r + '</div>';
                if (i < st.in_cur) return '<div class="row-dim">&check; ' + r + '</div>';
                return '<div>  ' + r + '</div>';
              }).join('');

              const outHtml = st.written.length
                ? st.written.map(r => '<div class="row-hi">+ ' + r + '</div>').join('')
                : '<div class="row-dim">(none written yet)</div>';

              stage.innerHTML =
                '<div class="trace-code">' + codeHtml + '</div>' +
                '<div class="trace-side">' +
                  '<div class="' + st.callout_cls + '">' + esc(st.callout) + '</div>' +
                  '<div class="side-box"><div class="side-k">WS-LIMIT (DB2 Mock)</div><div class="accent">' + esc(st.limit) + '</div></div>' +
                  '<div class="side-box"><div class="side-k">Input · PROD.CUST.MASTER</div>' + inHtml + '</div>' +
                  '<div class="side-box"><div class="side-k">Kept · PROD.CUST.HIGH (' + st.written.length + ')</div>' + outHtml + '</div>' +
                '</div>';
            }""",
            payload,
        )
        time.sleep(2.15)


def run_ai_agent_clip(page) -> None:
    """Clip 3: Real `lu init` + `lu ask` widening ACCT-ID on AWS CardDemo."""
    # Scene 1: lu init (0 -> 4.3s)
    page.evaluate(
        '() => window.setCaption("Wire deterministic parsers & hooks into your AI coding agent", "1 / 2 · lu init")'
    )
    page.evaluate('() => window.typeCommand("~/carddemo $ ", "lu init", 45)')
    time.sleep(0.8)

    for html, delay in [
        ('<span class="ok">wrote</span> AGENTS.md', 0.22),
        ('<span class="ok">wrote</span> CLAUDE.md', 0.22),
        ('<span class="ok">wrote</span> lucille.toml', 0.22),
        ('<span class="ok">wrote</span> .claude/settings.json', 0.25),
        ('<span class="dim">read 44 program(s) in 33 s, so questions are answered from what is kept</span>', 0.55),
        ("", 0.25),
    ]:
        page.evaluate("(h) => window.addLine(h)", html)
        time.sleep(delay)

    # Scene 2: lu ask blast radius (exact real output from CardDemo!)
    page.evaluate(
        '() => window.setCaption("Exact blast radius before a single line is edited", "2 / 2 · lu ask")'
    )
    page.evaluate(
        '''() => window.typeCommand("~/carddemo $ ", 'lu ask "What breaks if I widen ACCT-ID to 12 digits?"', 24)'''
    )
    time.sleep(1.75)

    ask_lines = [
        ('<span class="dim">$ lu cobol analyze change-scope ACCT-ID --root . --to \'9(12)\' --format text</span>', 0.30),
        ('<span class="accent">ACCT-ID -&gt; PIC 9(12)</span>', 0.22),
        ('  ACCOUNT-RECORD.ACCT-ID  PIC 9(11) (11 bytes) -&gt; PIC 9(12) (12 bytes) in 14 programs', 0.28),
        ('<span class="accent">Summary:</span>', 0.22),
        ('  programs to change (9):    <span class="ok">CBACT01C, CBACT04C, CBEXPORT, CBIMPORT, CBSTM03A,</span>', 0.22),
        ('                             <span class="ok">CBTRN01C, CBTRN02C, COACCT01, COACTUPC</span>', 0.22),
        ('  programs to recompile (14): <span class="dim">... + COACTVWC, COBIL00C, COPAUA0C, COPAUS0C, COTRN02C</span>', 0.25),
        ('  record ACCOUNT-RECORD:     <span class="warn">300 -&gt; 301 bytes in 14 program(s)</span>', 0.25),
        ('  file CBEXPORT DD ACCTFILE: <span class="warn">record length changes (AWS.M2.CARDDEMO.ACCTDATA.VSAM.KSDS)</span>', 0.25),
        ('  jobs to rerun (6):         <span class="ok">CBEXPORT, CBIMPORT, CREASTMT, INTCALC, POSTTRAN, READACCT</span>', 0.30),
        ("", 0.15),
        ('<span class="err">ERROR   truncation</span>   CBACT01C:OUT-ACCT-REC.OUT-ACCT-ID <span class="accent">(line 216)</span>', 0.28),
        ('        <span class="dim">value reaches a field holding 11 digits; loses high-order digits</span>', 0.25),
        ('<span class="err">ERROR   truncation</span>   COACTUPC:CARDDEMO-COMMAREA.CDEMO-ACCT-ID <span class="accent">(line 3805)</span>', 0.28),
        ('        <span class="dim">value reaches a field holding 11 digits; loses high-order digits</span>', 0.25),
        ('<span class="warn">WARNING layout</span>       CBACT04C:FD-ACCTFILE-REC <span class="accent">(line 356)</span>', 0.25),
        ('        <span class="dim">REWRITE FROM ACCOUNT-RECORD shifts 12 downstream fields by +1 byte</span>', 2.8),
    ]
    for html, delay in ask_lines:
        page.evaluate("(h) => window.addLine(h)", html)
        time.sleep(delay)


def run_testdata_clip(page) -> None:
    """Clip 4: Real `lu testdata` + `lu cobol generate decode` on AWS CardDemo."""
    page.evaluate(
        '() => window.setCaption("Generate fixed-length IBM-037 EBCDIC files with matching keys", "1 / 2 · lu testdata")'
    )
    page.evaluate('() => window.typeCommand("~/carddemo $ ", "lu testdata", 45)')
    time.sleep(0.85)

    td_lines = [
        ('<span class="ok">wrote 13 files to .lucille/testdata</span>', 0.28),
        ('  AWS.M2.CARDDEMO.ACCTDATA.PS   <span class="dim">100 records · 300 bytes · key 1..11  (ACCOUNT-RECORD)</span>', 0.20),
        ('  AWS.M2.CARDDEMO.CARDDATA.PS   <span class="dim">100 records · 150 bytes · key 1..16  (CARD-RECORD)</span>', 0.20),
        ('  AWS.M2.CARDDEMO.CARDXREF.PS   <span class="dim">100 records ·  50 bytes · key 1..16  (CARD-XREF-RECORD)</span>', 0.20),
        ('  AWS.M2.CARDDEMO.CUSTDATA.PS   <span class="dim">100 records · 500 bytes · key 1..9   (CUSTOMER-RECORD)</span>', 0.20),
        ('  AWS.M2.CARDDEMO.DALYTRAN.PS   <span class="dim">100 records · 350 bytes              (DALYTRAN-RECORD)</span>', 0.24),
        ("", 0.14),
        ('<span class="accent">fields that take their values from another file: 17</span>', 0.26),
        ('  CBTRN02C moves <span class="ok">XREF-ACCT-ID</span>      -&gt; FD-ACCT-ID       <span class="dim">(key of ACCOUNT-FILE)</span>', 0.24),
        ('  CBTRN02C moves <span class="ok">DALYTRAN-CARD-NUM</span> -&gt; FD-XREF-CARD-NUM <span class="dim">(key of XREF-FILE)</span>', 0.24),
        ('  COACTUPC moves <span class="ok">XREF-CUST-ID</span>      -&gt; WS-CARD-RID-CUST <span class="dim">(RIDFLD of CUSTDAT)</span>', 0.28),
        ("", 0.14),
        ('code page: <span class="accent">IBM-037</span>   <span class="dim">upload &amp; FTP guide: .lucille/testdata/README.md</span>', 1.85),
    ]
    for html, delay in td_lines:
        page.evaluate("(h) => window.addLine(h)", html)
        time.sleep(delay)

    # Scene 2: Decode the real EBCDIC bytes back using copybook
    page.evaluate(
        '() => window.setCaption("Verify generated EBCDIC bytes back against the copybook", "2 / 2 · decode EBCDIC")'
    )
    page.evaluate('() => window.addLine("")')
    page.evaluate(
        '''() => window.typeCommand("~/carddemo $ ", "lu cobol generate decode .lucille/testdata/AWS.M2.CARDDEMO.CARDXREF.PS --copybook app/cpy/CVACT03Y.cpy --charset ebcdic --max-records 5", 18)'''
    )
    time.sleep(2.75)

    decode_lines = [
        ('<span class="accent">XREF-CARD-NUM,XREF-CUST-ID,XREF-ACCT-ID,FILLER</span>', 0.22),
        ('0000000000000001,<span class="ok">193998</span>,<span class="ok">103116</span>,', 0.18),
        ('0000000000000002,<span class="ok">639501</span>,<span class="ok">751131</span>,', 0.18),
        ('0000000000000003,<span class="ok">996315</span>,<span class="ok">974664</span>,', 0.18),
        ('0000000000000004,<span class="ok">248077</span>,<span class="ok">40606</span>,', 0.18),
        ('0000000000000005,<span class="ok">349796</span>,<span class="ok">256601</span>,', 2.85),
    ]
    for html, delay in decode_lines:
        page.evaluate("(h) => window.addLine(h)", html)
        time.sleep(delay)


def main() -> None:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="lucille-demos-"))
    try:
        print("[1/4] Recording demo-floorplan.mp4 ...")
        record_floorplan(tmp_dir)
        print("[2/4] Recording demo-batch-test.mp4 ...")
        record_scripted_clip(tmp_dir, "demo-batch-test", run_batch_test_clip, poster_at=9.5)
        print("[3/4] Recording demo-ai-agent.mp4 ...")
        record_scripted_clip(tmp_dir, "demo-ai-agent", run_ai_agent_clip, poster_at=9.5)
        print("[4/4] Recording demo-testdata.mp4 ...")
        record_scripted_clip(tmp_dir, "demo-testdata", run_testdata_clip, poster_at=13.5)
        print("Done! Generated media:")
        for p in sorted(MEDIA_DIR.iterdir()):
            print(f"  {p.name:28s}  {p.stat().st_size / 1024:6.1f} KB")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
