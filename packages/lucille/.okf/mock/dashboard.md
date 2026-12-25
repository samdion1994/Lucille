---
type: Module
title: Web Dashboard
description: lu mock dashboard — a loopback-only static page that polls a read-only Docker toolchain health probe, lists and shows lu mock report HTML pages, and verifies/installs the cobol-testing skills; plus the runtime.status probe behind it.
tags: [cli, web, docker, runtime]
timestamp: 2026-10-04T00:00:00Z
---

# Overview

`lu mock dashboard` serves a small static web page on loopback that
answers one question live: **is Docker running, and is the GnuCOBOL
toolchain ready?** It is the eyes-version of what `lu mock setup`
already prints as text, minus the side effects.

**`lu mock setup --check` (2026-09-15, `cli/doctor.py`)** is the terminal-native
equivalent: same `runtime.status.probe()`, no browser or HTTP server, plus
two checks of its own (lu cobol importability, which project config
file this invocation would load). `--json` for scripting; exits 0 when
ready, 1 otherwise -- where doctor's `ready` is "no check is `DOWN`" (a
`WARN` such as a stopped container or a malformed config file still
exits 0, since `setup`/the next `run` sorts it out; this is looser than
`probe()`'s own `ready`, which is `all(state == ok)`). Never builds or
starts anything, same as this page.
See the 2026-09-15 doctor-command design note (removed).

```
lu mock dashboard [--port N] [--no-browser]
   │
   └─ web/server.py   ThreadingHTTPServer bound to 127.0.0.1
         ├─ GET /            -> web/static/index.html  (+ /app.js, /style.css)
         └─ GET /api/status  -> runtime/status.py probe() -> JSON
                                   docker info
                                   docker image inspect <IMAGE>
                                   docker inspect <CONTAINER>
                                   docker exec <CONTAINER> cobc --version
```

The page polls `/api/status` every 5s and renders a verdict banner, one
row per check, and the image/container/compiler details. It holds no state
of its own — every render is a function of the last payload — so a future
panel is a new render function plus a new key in the payload.

# Test results and plugin panels (2026-10-04)

```
GET  /api/reports           -> web/reports.py reports_payload(root)
GET  /reports/<path>        -> one *.report.html under root, .lucille/ included (CSP sandbox;
                               find_reports reads a .lucille/ itself, not its folders)
GET  /api/plugin            -> web/plugin.py verify()
POST /api/plugin/install    -> web/plugin.py install(force)
```

**Test results.** `reports_root` (set on the server object by `serve()`;
`--reports-dir`, default cwd; a bare `ThreadingHTTPServer` in tests falls
back to cwd) is walked for `*.report.html`, skipping hidden dirs,
`node_modules`/`__pycache__`/`venv`/`build`/`dist`/`htmlcov`, at most
`MAX_DEPTH` 6 levels and `MAX_REPORTS` 200 hits (`truncated` says so).
`/reports/<path>` serves only files ending `.report.html` and contained
in the root after `resolve()` -- the dashboard must not become a reader
for any file under the directory it was started in. The report is shown
in an `<iframe sandbox="allow-scripts">` and served with
`Content-Security-Policy: sandbox allow-scripts`, so its own filter script
runs but with an opaque origin that cannot call the API. The page walks
the tree every third status poll (15s), not every poll.

**Plugin.** The cobol-testing plugin is installed the `skills install`
way (copy to the assistant's skills directory), not via `/plugin`, which
is not available in every Claude Code setup. Two targets
(`project.skills.TARGETS`): Claude Code (`~/.claude/skills`) and GitHub
Copilot (`~/.copilot/skills`); the files are the same Agent Skills.
`/api/plugin` returns `{"plugin", "targets": [{id, label, location,
installed, skills}]}`, one block per target. `verify_target()` grades each
skill `ok` (every packaged file byte-identical, nothing extra), `outdated`
(lists up to 10 changed/missing/extra paths), `missing`, or `broken` (a
file or dangling symlink in its place). `install(target, force)` (POST
body `{"target", "force"}`; an unknown target is 400) writes only
`missing` skills unless `force`, then replaces every non-`ok` one; an `ok`
skill is never touched, and a lock serializes concurrent installs. The
page asks for confirmation before sending `force`.

**The one write, and its CSRF guard.** Host-header checking stops DNS
rebinding but not a cross-site form/`fetch` to `127.0.0.1:<port>` (the
browser sends the real loopback Host). `post_allowed` therefore requires
`Origin: http://127.0.0.1|localhost:<this port>` and `Content-Type:
application/json` -- a cross-origin JSON POST needs a CORS preflight this
server never grants. The body is read before any refusal (keep-alive) and
capped at 4 KB.

# Two constraints that shaped it

**The probe is read-only, and that is load-bearing.**
`runtime/status.py` deliberately does *not* call
`docker_toolchain.ensure_toolchain()`, even though the checks mirror its
lifecycle table 1:1 (see [runtime](runtime.md)). `ensure_toolchain` builds
images, `docker rm -f`s stale containers, and creates containers; a page
polling it every five seconds would kick off image rebuilds from a browser
refresh. The probe only reports what `ensure_toolchain` *would* find,
using `docker info` / `docker image inspect` / `docker inspect`, all pure
reads. `tests/unit/test_web_dashboard.py::test_probe_never_mutates_the_toolchain`
pins this.

**The bind address is 127.0.0.1 and is not configurable.** The endpoint
has no authentication and reports local Docker state; `0.0.0.0` would hand
that to the network for nothing. No CORS headers are sent, so the browser's
same-origin policy also keeps other pages from reading it -- and every request whose `Host` header is not `127.0.0.1`/`localhost` (on the server's own port, or none) gets `421`, which closes the DNS-rebinding route around that policy (`host_header_allowed`, round 7). `--port` is
configurable (`0` picks a free one, which is what the tests use); the host
is not.

# Check states

`probe()` returns a `ToolchainStatus` whose `checks` are `Check`
records — `daemon`, `image`, `container`, `cobc` (native backend: `home`,
`cc`, `cobc`), then an always-`ok` `selection` record naming the backend
and why (`toolchain.decision()`) — each with a state:

| State | Meaning |
|-------|---------|
| `ok` | the step would succeed |
| `warn` | the container exists but is stopped, or was created from a stale image tag — `lu mock setup` fixes it |
| `down` | the step would fail outright (daemon unreachable, image never built, container absent, cobc broken inside the image) |
| `unknown` | an earlier step failed, so this one was never reached |

`ready` is `all(state == ok)`. Checks **short-circuit**: if the daemon is
down, the remaining three report `unknown`, not `down` — reporting
"container missing" when Docker itself isn't running is noise, not
information.

The `warn` states map exactly onto the two conditions `ensure_toolchain`
step 3 repairs (stopped container -> `docker start`; container created
from a different image tag -> `rm -f` + recreate), which is why the page
tells the user to run `lu mock setup` rather than offering a button.

# JSON contract

`/api/status` returns `ToolchainStatus.to_dict()`, written out explicitly
rather than via `asdict(self)` because the page depends on the shape:

```json
{
  "ready": false,
  "checked_at": "2026-08-03T14:43:18+00:00",
  "image": "lucille-gnucobol:f5a524ee",
  "container": "lucille-cobc-1a2b3c4d",
  "cobc_version": null,
  "checks": [{"id": "daemon", "label": "Docker daemon",
              "state": "down", "detail": "failed to connect ..."}]
}
```

New fields are additive; existing ones don't move.

# Asset packaging

`web/static/` lives **inside the package** and is resolved via
`Path(__file__).resolve().parent / "static"`, packaged into the wheel by
hatchling (`[tool.hatch.build.targets.wheel]` includes `src/lucille`). This
keeps static assets self-contained under `src/lucille/mock/`, so editable
installs, wheels (`uv tool install`), and the Nuitka one-file binary
(`scripts/build_executable.py`) all locate `static/` beside `server.py`.
`test_static_assets_are_bundled_under_the_package` guards it in tests.

| Mode | Mechanism | Verified by |
|------|-----------|-------------|
| editable / source | files sit next to `server.py` | `test_static_assets_are_bundled_under_the_package` |
| wheel (`pip`/`uv tool install`) | hatchling packages `src/lucille` | wheel build |
| standalone binary | Nuitka `--include-data-dir` in `scripts/build_executable.py` | `.github/workflows/binaries.yml` |

# Gotchas

**`PROBE_TIMEOUT` is 15s, not the toolchain's 600s.** A dashboard poll
that hangs for ten minutes is worse than one that reports "unreachable" —
but it also means a genuinely slow-but-alive daemon can be reported `down`.
The detail text carries the underlying error either way.

**`protocol_version = "HTTP/1.1"` obliges every response to set
`Content-Length`.** All of them do, via the single `_send` helper. A future
handler branch that writes to `self.wfile` directly would make the browser
hang on that poll rather than error.

**Static paths are checked for containment after `resolve()`, not by
string inspection.** `..` traversal and (on Windows) an absolute drive path
smuggled in as `/C:/...` both survive the `STATIC_DIR / relative` join;
`is_relative_to(STATIC_DIR)` is what actually rejects them.

**A stalled client cannot hold a thread (2026-12-15).** `DashboardHandler.timeout`
is 30 seconds: every socket read (the request line, a half-sent POST body)
gives up then, `BaseHTTPRequestHandler` logs the timeout and closes the
connection. Before, a client that opened a connection and sent nothing kept
its `ThreadingHTTPServer` thread forever.

**A NUL byte and a vanished file are a 400 and a 404, not a 500.** A `%00` in
the URL decodes to a NUL, which `Path.resolve()` rejects with `ValueError`:
`do_GET` answers 400 first, and `resolve_static` / `reports.resolve_report`
return None for one (and for any `OSError`/`ValueError` while resolving).
A report or asset deleted between being found and being read
(`_read_file`) is a 404.

**`/api/reports` is cached for two seconds per root.** The page asks for the
list on load and on each refresh; `_cached_reports` keys the walk by the
resolved reports root, so a burst of requests shares one `find_reports`
walk and a server whose root changes never serves the other root's list.

**Polling pauses on a hidden tab.** Each poll shells out to `docker` three
or four times; a background tab left open overnight would otherwise keep
doing that. Re-showing the tab triggers an immediate refresh.

# See Also

- [runtime](runtime.md) — the `ensure_toolchain` lifecycle these checks
  mirror, and the image/container constants the probe reports.
- [cli](cli.md) — subcommand wiring.
- [testing](testing.md) — the unit/integration split this feature's tests
  sit in (all docker-mocked, so they run without a daemon).
