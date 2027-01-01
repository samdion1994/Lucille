"""``lu floorplan serve``: the map on 127.0.0.1, with its Ask bar.

A Python port of the parts of floorplan's ``serve.mjs`` a mainframe map
uses. The served page is the built map without ``meta.exported``, so the
viewer shows what a file copy hides:

- the Ask bar: each question (or requested flow) runs the Claude Code CLI
  (``claude -p``) or the GitHub Copilot CLI (``copilot --prompt``) in the
  repository on the person's own account, with read-only tools (read and
  search files, and run ``lu floorplan query`` on this map; see
  :mod:`lucille.workspace.floorplan.agents`), and streams its progress and
  answer back;
- flows asked for from the map, saved to ``custom-flows.json``, and Health
  issues marked "not a problem", saved to ``health-dismissed.json`` (the
  next build folds both in);
- Export: a read-only copy to share, with only the parts asked for;
- a COBOL program's dependencies, and a `.cut` suite generated with the
  ones picked kept real (`lu mock`, see
  :mod:`lucille.workspace.floorplan.mocks`);
- reload: open tabs reload when ``graph.json`` changes (a new build).

The server listens on 127.0.0.1 only, answers only requests addressed to
that host and port (no DNS rebinding), and every ``/api/`` call carries the
token the page was given. Blueprints (planned systems) and Codex are not
supported; floorplan's product waitlist is not served.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import json
import logging
import os
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal, TypeGuard
from urllib.parse import parse_qs, urlsplit

from lucille.core.db import DB_ERRORS
from lucille.workspace.floorplan import datasets, mocks, saved, source, source_extra
from lucille.workspace.floorplan.agents import (
    ENGINES,
    TITLES,
    Agent,
    Ask,
    Reader,
    fail_code,
    find_cli,
    make_agent,
    validate_session,
)
from lucille.workspace.floorplan.answers import AnswerCache, normalize, review
from lucille.workspace.floorplan.config import resolve_floorplan_config
from lucille.workspace.floorplan.page import render_page
from lucille.workspace.floorplan.query import (
    ANSWER_SCHEMA,
    FLOW_SCHEMA,
    GraphQuery,
    QueryError,
    ask_instructions,
    flow_instructions,
    graph_from_bytes,
)
from lucille.workspace.floorplan.refresh import (
    CLOSE_WAIT,
    DEFAULT_DEBOUNCE,
    MAX_HISTORY,
    RefreshManager,
)
from lucille.workspace.floorplan.scan_data import map_scan_db
from lucille.workspace.floorplan.scan_facts import (
    Names,
    ScanFacts,
    map_ids,
    prompt_block,
)

DEFAULT_PORT = 4378
#: The scan the map was built from, unless serve is given another (--db).
SCAN_DB = Path(".cache") / "scan.db"
#: Ports tried after a busy one.
PORT_TRIES = 20
STATE = Path(".cache") / "server.json"
EXPORT_PARTS = ("flows", "notes", "recent", "health", "datasets")
EXPORT_DEFAULT = ("flows", "notes")
logger = logging.getLogger(__name__)

#: Request bodies read, at most, per endpoint.
_LIMITS = {
    "/api/ask": 20_000,
    "/api/cancel": 1_000,
    "/api/engine": 1_000,
    "/api/flows": 50_000,
    "/api/export": 500_000,
    "/api/mockdata": 5_000,
    "/api/mock/dependencies": 5_000,
    "/api/mock/generate": 20_000,
    "/api/mock/suites": 5_000,
    "/api/mock/run": 10_000,
    "/api/refresh": 1_000,
    "/api/refresh/auto": 1_000,
    # a dismissal carries its issue's whole file_counts map (up to 20,000
    # files, `_clean_file_counts`): about 135 KB for 2,000 files
    "/api/dismissed": 4_000_000,
}
#: How long, and how much, the server reads of what a client still sends
#: before it closes the connection.
_LINGER = 2.0
_LINGER_BYTES = 1 << 20


def _whole(value: object) -> TypeGuard[int]:
    """A JSON whole number (``true`` is not one)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


#: Meta keys a rebuild changes even when nothing in the map did.
_BUILD_TIMES = ("generatedAt", "exported", "scanAt")


def content_sha(graph: dict[str, Any]) -> str:
    """A digest of *graph* without its build and scan times: equal for two
    builds of the same checkout."""
    meta = {k: v for k, v in (graph.get("meta") or {}).items() if k not in _BUILD_TIMES}
    text = json.dumps({**graph, "meta": meta}, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _program(command: list[str]) -> str | None:
    """The file *command* runs, as :func:`find_cli` takes it back (a program,
    or a ``.py`` file run with this Python); None for any other shape."""
    if len(command) == 1:
        return command[0]
    if len(command) == 2 and command[0] == sys.executable:
        return command[1]
    return None


def _drop_source_text(g: dict[str, Any]) -> None:
    """An export without the "datasets" part keeps every dataset, its
    readers, writers and record layouts (the Resources view is built from
    them), and leaves out only the source lines shown with them: the
    copybook or FD text of a layout and the DDL / DBD / PSB text of a
    table or segment."""
    for dataset in g.get("datasets") or []:
        for layout in dataset.get("layouts") or []:
            source = layout.get("source")
            if isinstance(source, dict):
                source.pop("text", None)
                source.pop("more", None)
    for resource in g.get("devres") or []:
        schema = resource.get("schema")
        if isinstance(schema, dict):
            schema.pop("text", None)


def _resolve_code_viewer(repo: Path, code_viewer: bool | None) -> bool:
    if code_viewer is not None:
        return bool(code_viewer)
    return resolve_floorplan_config(repo).code_viewer


class MapServer:
    """The state one served map shares across requests."""

    def __init__(
        self,
        repo: Path,
        out: Path,
        cli: list[str] | None,
        model: str | None = None,
        engine: str = "claude",
        db: Path | str | None = None,
        cache: bool = True,
        given: dict[str, str | None] | None = None,
        auto_refresh: bool = False,
        refresh_debounce: float = DEFAULT_DEBOUNCE,
        watcher_backend: str | None = None,
        code_viewer: bool | None = None,
    ) -> None:
        self.repo, self.out = repo, out
        self.code_viewer = _resolve_code_viewer(self.repo, code_viewer)
        self.engine, self.model = engine, model
        #: The command each engine was given on the command line
        #: (``--claude`` / ``--copilot``): a switch keeps using it.
        self.given: dict[str, str | None] = dict(given or {})
        if cli and not self.given.get(engine) and _program(cli):
            # the startup command counts as given: a switch back finds it
            self.given[engine] = _program(cli)
        #: The scan database answers are checked against.
        self.db: Path | str = db or map_scan_db(out)
        #: Whether ``--db`` named it (else it follows the map's database).
        self._db_explicit = db is not None
        #: ``--db`` as given, what each agent is made with; None (no
        #: ``--db``) lets an agent's ``floorplan query`` follow the map's
        #: database (``map_scan_db``), even after a rebuild moves it.
        self._db_given: Path | str | None = db
        #: Saved answers (None: every question is asked).
        self.cache = AnswerCache(out) if cache else None
        #: The scan's names, read once per database (its mtime).
        self._names: tuple[int, Names | None] = (0, None)
        self.agent: Agent | None = (
            make_agent(engine, cli, repo, out, model, db) if cli else None
        )
        if self.agent:
            self.agent.prepare()
        self.token = secrets.token_hex(16)
        self.version = self.agent.version() if self.agent else None
        #: Each engine's agent and version once made: a switch back reuses
        #: them, so Copilot's wrapper is not rewritten under a running Ask.
        self._agents: dict[str, tuple[Agent | None, str | None]] = {}
        if self.agent:
            self._agents[engine] = (self.agent, self.version)
        #: Held around rendering and publishing the page, so a page rendered
        #: before an engine switch is never published after it.
        self.render_lock = threading.Lock()
        self.port = 0
        self.tabs: list[Callable[[str], bool]] = []
        #: Each running question's CLI, and whether its tab went away.
        self.running: dict[int, tuple[subprocess.Popen[str], Callable[[], bool]]] = {}
        self.lock = threading.Lock()
        self.page = ""
        self.graph: dict[str, Any] = {}
        #: graph.json's sha256: a saved answer is for one build of the map.
        self.graph_sha = ""
        #: :func:`content_sha` of the graph the server has loaded
        self.content_sha = ""
        #: :func:`content_sha` the open tabs were last told to show: an
        #: engine switch can load a new graph between a refresh's publish and
        #: its callback, which then must still tell the tabs
        self.notified_sha = ""
        #: Member paths and ``TRAN <id>`` -> map ids, for the scan facts.
        self.ids: dict[str, str] = {}
        self.mtime = 0.0
        self.refresher = RefreshManager(
            repo,
            out,
            explicit_db=db,
            on_rebuilt=self._on_refreshed,
            on_status_change=self._on_refresh_status,
            debounce=refresh_debounce,
            watcher_backend=watcher_backend,
            code_viewer=self.code_viewer,
        )
        self.load()
        self.notified_sha = self.content_sha
        if auto_refresh:
            self.refresher.set_auto_refresh(True)

    def _cli(self, name: str) -> list[str] | None:
        """The command for engine *name*: the one given at startup, else
        the one found here."""
        return find_cli(name, self.given.get(name), self.repo)

    def _active(self) -> tuple[str, Agent | None]:
        """The engine and agent in use now: one Ask keeps them throughout,
        whatever a switch does meanwhile."""
        with self.lock:
            return self.engine, self.agent

    def settings(
        self, active: tuple[str, Agent | None, str | None] | None = None
    ) -> dict[str, Any]:
        """``window.FLOORPLAN_SERVER`` for the page (*active*: the engine,
        agent and version about to be switched to, else the current ones)."""
        engine, agent, version = active or (self.engine, self.agent, self.version)
        return {
            "token": self.token,
            "cli": bool(agent),
            "engine": engine if agent else None,
            "want": engine,
            "engines": {
                # found now: a cached agent whose CLI went away is not offered
                name: bool(self._cli(name))
                for name in ENGINES
            },
            "version": version,
            "model": self.model,
            "change": False,
            "editor": None,
            "codeViewer": self.code_viewer,
            "source": self.code_viewer,
            "sourceGrep": self.code_viewer,
            "sourceGit": self.code_viewer,
            "sourceContract": self.code_viewer,
            "sourceSymbols": self.code_viewer,
            "sourceDataflow": self.code_viewer,
            "mockRunner": True,
        }

    def _agent_for(self, engine: str) -> tuple[Agent | None, str | None]:
        """Engine *engine*'s agent and version, made (and prepared) once;
        (None, None) while its CLI cannot be found, even when made before."""
        cli = self._cli(engine)
        if cli is None:
            return None, None
        if engine in self._agents:
            return self._agents[engine]
        agent = make_agent(engine, cli, self.repo, self.out, self.model, self._db_given)
        agent.prepare()
        made = (agent, agent.version())
        self._agents[engine] = made
        return made

    def set_engine(self, engine: str) -> dict[str, Any]:
        """Switch the active Ask engine (``claude`` or ``copilot``). The
        page is rendered for the new engine first; the engine and the page
        are published together, or neither when the map cannot be read."""
        if engine not in ENGINES:
            return {
                "ok": False,
                "code": "bad_engine",
                "error": f"Unknown engine: {engine}",
            }
        # the publish gate before render_lock, the order the poll takes them
        # in (gate, then load()): never a graph a failing refresh rolls back
        with self.refresher.map_steady(wait=True), self.render_lock:
            try:
                agent, version = self._agent_for(engine)
            except OSError as exc:
                logger.warning("could not prepare %s", engine, exc_info=True)
                return {"ok": False, "code": "cli_error", "error": str(exc)}
            if agent is None:
                # a stale menu or another client: never trade a working
                # engine for one that cannot answer
                title = TITLES.get(engine) or engine
                return {
                    "ok": False,
                    "code": "cli_missing",
                    "error": f"{title} was not found, so the provider was not changed.",
                }
            try:
                self._publish((engine, agent, version))
            except (QueryError, OSError) as exc:
                logger.warning("map unreadable: %s stays", self.engine, exc_info=True)
                return {"ok": False, "code": "map_unreadable", "error": str(exc)}
        return {
            "ok": True,
            "cli": bool(agent),
            "engine": engine if agent else None,
            "want": engine,
            "version": version,
        }

    def load(self) -> None:
        """Read graph.json and render the served page."""
        with self.render_lock:
            self._publish(None)

    def _publish(self, switch: tuple[str, Agent | None, str | None] | None) -> None:
        """Render the page from graph.json, then publish it (and *switch*,
        the engine, agent and version to change to) at once. Called with
        :attr:`render_lock` held."""
        file = self.out / "graph.json"
        try:
            mtime = file.stat().st_mtime
            data = file.read_bytes()
        except OSError as exc:
            raise QueryError(f"cannot read {file}: {exc}") from exc
        # one read: the sha names exactly the graph this page shows
        graph = graph_from_bytes(data, file)
        meta = dict(graph.get("meta") or {})
        meta.pop("exported", None)
        meta["agent"] = switch[0] if switch else self.engine
        graph_sha = hashlib.sha256(data).hexdigest()
        same_content = content_sha(graph)
        ids = map_ids(graph)
        # the page knows which graph it shows: a tab whose event stream
        # reconnects reloads when the map's content moved on meanwhile (a
        # rebuild with only new times is the same map: no reload)
        page = render_page(
            {**graph, "meta": meta},
            {**self.settings(switch), "graphSha": same_content},
            code_viewer=self.code_viewer,
        )
        with self.lock:
            if switch:
                self.engine, self.agent, self.version = switch
            self.graph = graph
            self.graph_sha = graph_sha
            self.content_sha = same_content
            self.ids = ids
            self.page = page
            self.mtime = mtime
        self.refresher.set_file_count(len(graph.get("files") or []))

    def _on_refreshed(self) -> None:
        self.load()
        # a refresh that found nothing new (a README touched) rewrites the
        # map with only new times: reloading every tab would lose its place
        # (the CRUD search, the store picked in Lineage)
        self._notify_if_moved()

    def _notify_if_moved(self) -> bool:
        """Tell the tabs to reload when the loaded content is not what they
        were last told to show."""
        with self.lock:
            if self.content_sha == self.notified_sha:
                return False
            self.notified_sha = self.content_sha
        self.broadcast("reload", {})
        return True

    def _on_refresh_status(self, status: dict[str, Any]) -> None:
        self.broadcast("refresh", status)

    def refresh_status(self) -> dict[str, Any]:
        return self.refresher.status()

    def refresh_history(self) -> dict[str, Any]:
        return {"history": self.refresher.history(), "limit": MAX_HISTORY}

    def trigger_refresh(self) -> dict[str, Any]:
        return self.refresher.trigger("manual")

    def set_auto_refresh(self, enabled: bool) -> dict[str, Any]:
        return self.refresher.set_auto_refresh(enabled)

    def close(self) -> None:
        self.refresher.close()
        self.cancel(everything=True)

    def reload_if_changed(self) -> bool:
        with self.refresher.map_steady() as steady:
            # a refresh publishing the map loads it itself once committed
            if not steady or not self._load_if_changed():
                return False
        return self._notify_if_moved()

    def _load_if_changed(self) -> bool:
        try:
            mtime = (self.out / "graph.json").stat().st_mtime
        except OSError:
            return False
        with self.lock:
            if mtime == self.mtime:
                return False
        try:
            self.load()
        except QueryError:
            return False
        return True

    def broadcast(self, event: str, data: dict[str, Any]) -> None:
        """Queue *event* for every open tab. Each tab's own thread writes it
        (:meth:`Handler.events`), so a slow tab holds up neither the caller
        (a refresh worker) nor the other tabs, and its write time is
        bounded."""
        message = f"event: {event}\ndata: {json.dumps(data)}\n\n"
        with self.lock:
            tabs = list(self.tabs)
        gone = [send for send in tabs if not send(message)]
        if gone:
            with self.lock:
                self.tabs = [send for send in self.tabs if send not in gone]

    # ---- saved files ----

    def _saved(self, name: str, key: str) -> list[Any]:
        raw = saved.read_json(self.out / name)
        value = raw.get(key) if isinstance(raw, dict) else None
        return value if isinstance(value, list) else []

    def flows(self, method: str, body: dict[str, Any]) -> dict[str, Any] | None:
        with self.lock:
            existing = [
                f
                for f in self._saved(saved.CUSTOM_FLOWS, "flows")
                if isinstance(f, dict)
            ]
            if method == "GET":
                return {"flows": existing}
            if method == "POST":
                flow = _validate_flow(body)
                if flow is None:
                    return None
                flows = [f for f in existing if f.get("id") != flow["id"]]
                flows.append({**flow, "createdAt": _now()})
            else:
                target_id = body.get("id")
                if not isinstance(target_id, str) or not target_id:
                    return None
                flows = [f for f in existing if f.get("id") != target_id]
            saved.write_json(self.out / saved.CUSTOM_FLOWS, {"flows": flows})
            return {"flows": flows}

    def dismissed(self, method: str, body: dict[str, Any]) -> dict[str, Any] | None:
        with self.lock:
            listed = self._saved(saved.DISMISSED, "dismissed")
            if method == "GET":
                return {"dismissed": listed}
            if not isinstance(body.get("id"), str):
                return None
            listed = [
                d for d in listed if isinstance(d, dict) and d.get("id") != body["id"]
            ]
            if method == "POST":
                listed.append(_clean_dismissal(body))
            saved.write_json(self.out / saved.DISMISSED, {"dismissed": listed})
            return {"dismissed": listed}

    def mockdata(self, body: dict[str, Any]) -> dict[str, Any]:
        """Records generated for one record of a dataset's layout: only the
        layouts on the map (program, FD and record) can be asked for."""
        program, fd = str(body.get("program") or ""), str(body.get("fd") or "")
        with self.lock:
            graph = self.graph
        layout = next(
            (
                lay
                for d in saved.as_list(graph.get("datasets"))
                if isinstance(d, dict)
                for lay in saved.as_list(d.get("layouts"))
                if isinstance(lay, dict)
                and lay.get("program") == program
                and lay.get("fd") == fd
            ),
            None,
        )
        if layout is None:
            return {"error": f"{program} FD {fd} is not a layout on this map"}
        seed = body.get("seed")
        rows = body.get("rows")
        try:
            request = datasets.MockRequest(
                program,
                fd,
                str(body.get("record") or ""),
                rows=rows if _whole(rows) else 10,
                seed=seed if _whole(seed) else None,
                view=str(body["view"]) if body.get("view") else None,
                format=str(body.get("format") or "csv"),
                charset=str(body.get("charset") or "ebcdic"),
            )
            dirs = [
                str(self.repo / d)
                for d in saved.as_list(layout.get("dirs"))
                if isinstance(d, str)
                and not Path(d).is_absolute()
                and ".." not in Path(d).parts
            ]
            return datasets.generate(self.repo, request, dirs)
        except datasets.MockDataError as exc:
            return {"error": str(exc)}

    def mock(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """``dependencies``, ``generate``, ``suites``, or ``run`` for COBOL
        programs on the map (``{"error": ...}`` when it cannot be done)."""
        actions = {
            "dependencies": mocks.dependencies,
            "generate": mocks.generate,
            "suites": mocks.suites,
            "run": mocks.run,
        }
        run_action = actions[action]
        with self.lock:
            graph = self.graph
        try:
            return run_action(self.repo, graph, body)
        except mocks.MockError as exc:
            return {"error": str(exc)}

    def source(
        self,
        path: str,
        *,
        symbol: str | None = None,
        kind: str | None = None,
        start: int | None = None,
        end: int | None = None,
        line: int | None = None,
        outline: bool = True,
        if_none_match: str | None = None,
    ) -> dict[str, Any]:
        """Read one repository source file for ``GET /api/source``."""
        with self.lock:
            graph = self.graph
        return source.read_source_view(
            self.repo,
            graph,
            path,
            symbol=symbol,
            kind=kind,
            start=start,
            end=end,
            line=line,
            outline=outline,
            if_none_match=if_none_match,
            exclude_dirs=(self.out,),
        )

    def source_raw(
        self,
        path: str,
        *,
        symbol: str | None = None,
        kind: str | None = None,
    ) -> tuple[str, bytes, str]:
        """Read full decoded UTF-8 bytes for ``GET /api/source?format=raw``."""
        with self.lock:
            graph = self.graph
        return source.read_source_raw(
            self.repo,
            graph,
            path,
            symbol=symbol,
            kind=kind,
            exclude_dirs=(self.out,),
        )

    def source_search(
        self,
        path: str,
        query: str,
        *,
        case_sensitive: bool = False,
        regex: bool = False,
    ) -> dict[str, Any]:
        """Search all lines of a source file for ``GET /api/source/search``."""
        return source.search_source(
            self.repo,
            path,
            query,
            case_sensitive=case_sensitive,
            regex=regex,
            exclude_dirs=(self.out,),
        )

    def source_grep(
        self,
        query: str,
        *,
        case_sensitive: bool = False,
        use_regex: bool = False,
        lang: str = "",
        domain: str = "",
        limit: int = 200,
        file_limit: int = 500,
    ) -> dict[str, Any]:
        """Search across mapped workspace source files for ``GET /api/source/grep``."""
        with self.lock:
            graph = self.graph
        return source_extra.grep_workspace_sources(
            self.repo,
            graph,
            query,
            case_sensitive=case_sensitive,
            use_regex=use_regex,
            lang=lang,
            domain=domain,
            limit=limit,
            file_limit=file_limit,
            exclude_dirs=(self.out,),
        )

    def source_git(self, path: str, *, base: str = "HEAD") -> dict[str, Any]:
        """Read git diff gutter info for one file for ``GET /api/source/git``."""
        return source_extra.read_source_git_diff(
            self.repo,
            path,
            base=base,
            exclude_dirs=(self.out,),
        )

    def source_contract(
        self,
        left: str,
        right: str,
        *,
        kind: str = "auto",
        target: str = "",
    ) -> dict[str, Any]:
        """Resolve paired anchor lines across two files for ``GET /api/source/contract``."""
        with self.lock:
            graph = self.graph
        return source_extra.resolve_source_contract(
            self.repo,
            graph,
            left,
            right,
            kind=kind,
            target=target,
            exclude_dirs=(self.out,),
        )

    def source_symbols(self, path: str) -> dict[str, Any]:
        """Extract COBOL data-item symbols and copybooks for ``GET /api/source/symbols``."""
        with self.lock:
            graph = self.graph
        return source_extra.read_source_symbols(
            self.repo,
            graph,
            path,
            exclude_dirs=(self.out,),
        )

    def source_dataflow(self, path: str, field: str) -> dict[str, Any]:
        """Trace COBOL field-level data flow for ``GET /api/source/dataflow``."""
        with self.lock:
            graph = self.graph
        return source_extra.trace_cobol_field_flow(
            self.repo,
            graph,
            path,
            field,
            exclude_dirs=(self.out,),
        )

    def field_impact(
        self,
        field: str,
        *,
        new_pic: str | None = None,
        copybook: str | None = None,
    ) -> dict[str, Any]:
        """Analyze cross-program COBOL field impact for ``GET /api/field-impact``."""
        from lucille.workspace.field_impact import analyze_field_impact

        return analyze_field_impact(
            self.repo, field, new_pic=new_pic, copybook=copybook
        )

    def slice_plan(
        self,
        *,
        group_by: str = "domain",
        target: str | None = None,
        include_openapi: bool = False,
    ) -> dict[str, Any]:
        """Plan Strangler-Fig slices for ``GET /api/slice``."""
        from lucille.workspace.slice import plan_slices

        with self.lock:
            graph = self.graph
        return plan_slices(
            self.repo,
            group_by=group_by,
            target=target,
            graph=graph,
            include_openapi=include_openapi,
        )

    def spec_report(self, target: str, *, fmt: str = "json") -> dict[str, Any]:
        """Generate a living functional specification for ``GET /api/spec``."""
        from lucille.workspace.spec import format_markdown, generate_spec

        with self.lock:
            graph = self.graph
        report = generate_spec(self.repo, target, graph=graph)
        if fmt == "markdown":
            return {
                "target": target,
                "markdown": format_markdown(report),
                "spec": report,
            }
        return report

    def export(self, body: dict[str, Any]) -> tuple[str, str]:
        """A read-only copy of the map: (file name, page)."""
        asked = body.get("include")
        include = (
            [str(x) for x in asked] if isinstance(asked, list) else list(EXPORT_DEFAULT)
        )
        on = [p for p in EXPORT_PARTS if p in include]
        with self.lock:
            graph = self.graph
        g = json.loads(json.dumps(graph))
        meta: dict[str, Any] = {
            **g.get("meta", {}),
            "root": None,
            "exported": {"at": _now(), "include": on},
        }
        meta["repos"] = [
            {k: v for k, v in r.items() if k != "remote"}
            for r in meta.get("repos") or []
        ]
        g["meta"] = meta
        if "flows" in on:
            extra = saved.as_list(body.get("flows"))
            taken = {f["id"] for f in g["flows"]}
            g["flows"] += [f for f in _clean_flows(extra) if f["id"] not in taken]
        else:
            g["flows"], g["tour"] = [], []
        if "notes" not in on:
            for f in g["files"]:
                f.pop("note", None)
        if "recent" not in on:
            g.pop("recent", None)
        if "health" not in on:
            g.pop("health", None)
        elif isinstance(g.get("health"), dict) and "issues" in g["health"]:
            # the dismissals saved since the last build, as the page shows
            g["health"].pop("dismissed", None)
            with self.lock:
                saved.add_dismissed(self.out, g["health"], [])
        if "datasets" not in on:
            _drop_source_text(g)
        name = re.sub(r"[^a-z0-9]+", "-", str(g["project"]["name"]).lower()).strip("-")
        return f"{name or 'floorplan'}-map.html", render_page(
            g, code_viewer=self.code_viewer
        )

    # ---- asking ----

    def _ask(
        self,
        body: dict[str, Any],
        scan: ScanFacts | None = None,
        agent: Agent | None = None,
    ) -> Ask:
        agent = agent or self._active()[1]
        assert agent is not None
        flow = body.get("mode") == "flow"
        question = str(body.get("question") or "")[:4000]
        with self.lock:
            graph, ids = self.graph, self.ids
        facts = ""
        if scan:
            try:
                facts = prompt_block(scan, question, ids)[1]
            except DB_ERRORS:
                facts = ""
        if flow:
            instructions = flow_instructions(graph, agent.query(), facts)
        else:
            instructions = ask_instructions(
                graph, agent.query(), facts, str(body.get("audience") or "")
            )
        raw_session = body.get("session") if not flow else None
        session = (
            validate_session(raw_session)
            if raw_session is not None and raw_session != ""
            else None
        )
        return Ask(
            question=question,
            instructions=instructions,
            schema=FLOW_SCHEMA if flow else ANSWER_SCHEMA,
            session=session,
        )

    def ask_args(self, body: dict[str, Any]) -> list[str]:
        """The command line one question runs."""
        agent = self._active()[1]
        assert agent is not None
        scan = self.open_scan()
        try:
            return agent.args(self._ask(body, scan, agent))
        finally:
            if scan:
                scan.close()

    def cache_key(
        self, ask: Ask, mode: str, active: tuple[str, Agent | None] | None = None
    ) -> str | None:
        """The saved-answer key of *ask* for *active* (the engine and agent
        asking; the current ones by default), or None when it is not saved
        (a follow-up, or saving is off)."""
        engine, agent = active or self._active()
        if self.cache is None or ask.session or agent is None:
            return None
        with self.lock:
            graph_sha = self.graph_sha
        return self.cache.key(
            {
                "question": normalize(ask.question),
                "mode": mode,
                "instructions": ask.instructions,
                "schema": ask.schema,
                "engine": engine,
                "model": self.model,
                "turns": agent.max_turns,
                "map": graph_sha,
            }
        )

    def ask(
        self,
        body: dict[str, Any],
        send: Callable[[str, dict[str, Any]], bool],
        gone: Callable[[], bool] = lambda: False,
    ) -> None:
        """Run one question and stream ``start``, ``progress`` and then
        ``answer`` or ``failure`` through *send* (False: the tab went).
        *gone* says whether the asking tab closed the request (Stop, or the
        tab closed): its CLI is stopped then, and only its. The answer's ids
        are fixed and its facts checked against the scan first; a question
        asked before on the same map gets its saved answer. The engine in
        use when the question arrives answers it, whatever a switch does
        meanwhile."""
        engine, agent = self._active()
        if not agent:
            message = f"{TITLES.get(engine) or 'The CLI'} was not found."
            send(
                "failure",
                {"code": "cli_missing", "message": message},
            )
            return
        if body.get("mode") == "change":
            send(
                "failure",
                {
                    "code": "cli_error",
                    "message": "Only a blueprint can be changed from the map.",
                },
            )
            return
        scan = self.open_scan()
        try:
            self._answer(body, scan, send, gone, (engine, agent))
        finally:
            if scan:
                scan.close()

    def _answer(
        self,
        body: dict[str, Any],
        scan: ScanFacts | None,
        send: Callable[[str, dict[str, Any]], bool],
        gone: Callable[[], bool],
        active: tuple[str, Agent],
    ) -> None:
        agent = active[1]
        ask = self._ask(body, scan, agent)
        key = self.cache_key(ask, str(body.get("mode") or "ask"), active)
        fresh = bool(body.get("fresh"))
        hit = self.cache.get(key) if self.cache and key and not fresh else None
        if hit is not None:
            send("start", {"id": "saved"})
            send("progress", {"text": "Using the saved answer to this question"})
            send("answer", {**hit, "saved": True})
            return
        with self.lock:
            graph = self.graph

        def checked(event: str, data: dict[str, Any]) -> bool:
            if event != "answer":
                return send(event, data)
            try:
                data = review(data, GraphQuery(graph), scan)
            except DB_ERRORS:
                data = review(data, GraphQuery(graph), None)
            sent = send(event, data)
            if key:
                self._save(key, ask.question, data)
            return sent

        self._run(agent, ask, checked, gone)

    def _save(self, key: str, question: str, answer: dict[str, Any]) -> None:
        """Keep *answer* for the next time *question* is asked: only a
        structured one (cards or steps; not a CLI's plain text), without
        its session (a saved answer starts no conversation)."""
        if self.cache is None or not (answer.get("items") or answer.get("steps")):
            return
        kept = {k: v for k, v in answer.items() if k != "session"}
        try:
            self.cache.put(key, question, kept, _now())
        except OSError:
            pass  # a read-only or full map folder: the answer was still shown

    def open_scan(self) -> ScanFacts | None:
        """The scan answers lean on, or None; its names are read once per
        scan (again only when the database changes). Without ``--db`` the
        map's database is looked up each time (``map_scan_db``, as the
        agents' queries do), so a rebuild that moved it, or a cache that
        appeared beside the checkout's, is followed."""
        if not self._db_explicit:
            self.db = map_scan_db(self.out)
        if isinstance(self.db, Path):
            try:
                stamp = self.db.stat().st_mtime_ns
            except OSError:
                return None
            names = self._names[1] if self._names[0] == stamp else None
        else:
            stamp = 0
            names = None
        scan = ScanFacts.open(self.db, names)
        if scan is not None and names is None:
            try:
                self._names = (stamp, scan.names())
            except DB_ERRORS:
                scan.close()
                return None
        return scan

    def _run(
        self,
        agent: Agent,
        ask: Ask,
        send: Callable[[str, dict[str, Any]], bool],
        gone: Callable[[], bool],
    ) -> None:
        try:
            child = subprocess.Popen(
                agent.args(ask),
                cwd=self.repo,
                env=agent.env(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            send("failure", {"code": "cli_error", "message": str(exc)})
            return
        with self.lock:
            self.running[child.pid] = (child, gone)
        watcher = threading.Thread(
            target=_stop_when_gone, args=(child, gone), daemon=True
        )
        watcher.start()
        try:
            self._follow(agent, child, agent.stdin(ask), send)
        finally:
            with self.lock:
                self.running.pop(child.pid, None)
            if child.poll() is None:
                child.kill()
            child.wait()

    def _follow(
        self,
        agent: Agent,
        child: subprocess.Popen[str],
        stdin: str,
        send: Callable[[str, dict[str, Any]], bool],
    ) -> None:
        assert child.stdin is not None and child.stdout is not None
        # read stderr as it comes: a full pipe would stall the CLI
        errors: list[str] = []
        drain = threading.Thread(
            target=_drain, args=(child.stderr, errors), daemon=True
        )
        drain.start()
        send("start", {"id": str(child.pid)})
        try:
            child.stdin.write(stdin)
            child.stdin.close()
        except OSError:
            pass
        ended = _read(child.stdout, agent.reader(), send)
        if ended is None:
            return
        if ended.get("message"):
            send("failure", ended)
            return
        child.wait()
        drain.join(5)
        error = "".join(errors).strip()[-2000:]
        message = error or f"{agent.id} exited with code {child.returncode}"
        code = ended["code"] if ended["code"] != "cli_error" else fail_code(message)
        send("failure", {"code": code, "message": message})

    def cancel(self, everything: bool = False) -> None:
        """Stop the questions whose tab went away (the page's Stop aborts its
        request, then calls this), or *everything* (the server stops)."""
        with self.lock:
            running = list(self.running.values())
        for child, gone in running:
            if everything or gone():
                child.kill()


def _read(
    stdout: Any, reader: Reader, send: Callable[[str, dict[str, Any]], bool]
) -> dict[str, Any] | None:
    """Follow one run's output: None once its answer or failure is sent (or
    the tab went), else the failure still waiting for the CLI's stderr."""
    said = ""
    for line in stdout:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        for kind, data in reader.feed(event):
            if kind == "progress":
                if data != said and not send("progress", {"text": data}):
                    return None
                said = data
            elif kind == "answer" or data.get("message"):
                send(kind, data)
                return None
            else:
                return dict(data)
    return reader.finish()


def _stop_when_gone(child: subprocess.Popen[str], gone: Callable[[], bool]) -> None:
    while child.poll() is None:
        if gone():
            child.kill()
            return
        try:
            child.wait(0.25)
        except subprocess.TimeoutExpired:
            continue


def _drain(stream: Any, into: list[str]) -> None:
    if stream is None:
        return
    for chunk in iter(lambda: stream.read(4096), ""):
        into.append(chunk)
        if sum(map(len, into)) > 8000:
            del into[: len(into) // 2]


def _clean_dismissal(d: dict[str, Any]) -> dict[str, Any]:
    locations = saved.as_list(d.get("locations"))
    out: dict[str, Any] = {
        "id": str(d["id"])[:2000],
        "locations": [str(x)[:1000] for x in locations[:500]],
    }
    if d.get("severity"):
        out["severity"] = str(d["severity"])[:20]
    if d.get("reason"):
        out["reason"] = str(d["reason"])[:1000]
    counts = _clean_file_counts(d.get("file_counts"))
    if counts is not None:
        # every finding counted, past the capped location list
        out["file_counts"] = counts
    out["at"] = _now()
    return out


def _clean_file_counts(value: Any) -> dict[str, int] | None:
    """A dismissal's ``file_counts`` (file -> findings), kept whole when
    every entry is a file name and a count; None otherwise."""
    if not isinstance(value, dict) or len(value) > 20_000:
        return None
    counts: dict[str, int] = {}
    for name, count in value.items():
        if not isinstance(name, str) or type(count) is not int or count < 0:
            return None
        counts[name[:1000]] = count
    return counts


def _validate_flow(body: dict[str, Any]) -> dict[str, Any] | None:
    """Return ``body['flow']`` when it has a non-empty string ``id`` and a
    ``steps`` list of dicts; otherwise ``None``."""
    flow = saved.as_dict(body.get("flow"))
    flow_id = flow.get("id")
    steps = flow.get("steps")
    if (
        not isinstance(flow_id, str)
        or not flow_id
        or not isinstance(steps, list)
        or not all(isinstance(step, dict) for step in steps)
    ):
        return None
    return flow


def _clean_flows(flows: list[Any]) -> list[dict[str, Any]]:
    out = []
    for f in flows[:50]:
        if not isinstance(f, dict) or not isinstance(f.get("id"), str):
            continue
        steps = [
            {"ref": s["ref"][:300], "note": str(s.get("note") or "")[:2000]}
            for s in saved.as_list(f.get("steps"))[:60]
            if isinstance(s, dict) and isinstance(s.get("ref"), str)
        ]
        if len(steps) >= 2:
            out.append(
                {
                    "id": f["id"][:100],
                    "title": str(f.get("title") or "Flow")[:200],
                    "description": str(f.get("description") or "")[:1000],
                    "custom": True,
                    "steps": steps,
                }
            )
    return out


def _revision(message: str) -> int | None:
    """The ``revision`` of a ``refresh`` status message, if it has one."""
    _, _, data = message.partition("\ndata: ")
    try:
        value = json.loads(data)
    except ValueError:
        return None
    revision = value.get("revision") if isinstance(value, dict) else None
    return revision if isinstance(revision, int) else None


class _Outbox:
    """One event-stream tab's pending messages. :meth:`put` never blocks on
    the network (the tab's own thread writes), and a new ``refresh`` status
    replaces one not yet sent, so a slow tab gets the latest, not a backlog."""

    _REFRESH = "event: refresh\n"

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._messages: list[str] = []
        self._open = True
        self._newest = -1

    def put(self, message: str) -> bool:
        with self._cond:
            if not self._open:
                return False
            if message.startswith(self._REFRESH):
                # status emitters race: keep the newest revision, not the
                # last to arrive (an older one is dropped, never sent)
                revision = _revision(message)
                if revision is not None:
                    if revision < self._newest:
                        return True
                    self._newest = revision
                self._messages = [
                    m for m in self._messages if not m.startswith(self._REFRESH)
                ]
            self._messages.append(message)
            self._cond.notify()
            return True

    def take(self, timeout: float) -> str:
        with self._cond:
            if not self._messages:
                self._cond.wait(timeout)
            batch = "".join(self._messages)
            self._messages.clear()
            return batch

    def close(self) -> None:
        with self._cond:
            self._open = False
            self._messages.clear()


class Handler(BaseHTTPRequestHandler):
    """One request to the map server (``server.map`` is the shared state)."""

    server: _Server
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    # ---- plumbing ----

    def _send(
        self,
        status: int,
        body: bytes = b"",
        kind: str = "application/json",
        **headers: str,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value: Any, status: int = 200, **headers: str) -> None:
        self._send(status, json.dumps(value).encode(), **headers)

    def _not_modified(self, etag: str) -> None:
        self.send_response(304)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _body(self, limit: int) -> dict[str, Any] | None:
        """The request's JSON object ({} for anything else); None, with the
        answer sent, when its length is bad (400) or over *limit* (413)."""
        raw = self.headers.get("Content-Length") or "0"
        if not (raw.isascii() and raw.isdigit()):
            self._refuse(400)
            return None
        length = int(raw)
        if length > limit:
            self._refuse(413)
            return None
        try:
            value = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def _refuse(self, status: int, body: bytes = b"", kind: str = "") -> None:
        """Answer *status* without reading the request's body, and close the
        connection: that body would otherwise be read as the next request."""
        self.close_connection = True
        self._send(status, body, kind or "application/json", Connection="close")

    def _gone(self) -> bool:
        """Whether the client closed this connection."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _allowed(self) -> bool:
        m = self.server.map
        host = str(self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{m.port}", f"localhost:{m.port}")

    def _authorized(self, url: Any) -> bool:
        m = self.server.map
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.headers.get('Host')}":
            return False
        given = self.headers.get("X-Floorplan-Token")
        if given is None and url.path == "/api/events":
            given = (parse_qs(url.query).get("token") or [None])[0]
        return given is not None and secrets.compare_digest(given, m.token)

    def _stream(self) -> Callable[[str, dict[str, Any]], bool]:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def send(event: str, data: dict[str, Any]) -> bool:
            return self._write(f"event: {event}\ndata: {json.dumps(data)}\n\n")

        return send

    def _write(self, text: str) -> bool:
        try:
            self.wfile.write(text.encode())
            self.wfile.flush()
        except OSError:
            return False
        return True

    # ---- routes ----

    def do_GET(self) -> None:  # noqa: N802
        self._route("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._route("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._route("DELETE")

    def _route(self, method: str) -> None:
        if not self._allowed():
            self._refuse(403, b"unknown host", "text/plain")
            return
        url = urlsplit(self.path)
        if not url.path.startswith("/api/"):
            if method == "GET" and url.path in ("/", "/index.html"):
                with self.server.map.lock:
                    page = self.server.map.page
                self._send(200, page.encode(), "text/html; charset=utf-8")
            else:
                self._refuse(404, b"not found", "text/plain")
            return
        if not self._authorized(url):
            self._refuse(403)
            return
        route = _ROUTES.get((method, url.path))
        if route is None:
            self._refuse(404)
            return
        route(self)

    def events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        # a tab that stops reading is dropped, not waited on forever
        self.connection.settimeout(_TAB_WRITE_TIMEOUT)
        if not self._write("retry: 1000\n\n"):
            return
        outbox = _Outbox()
        m = self.server.map
        with m.lock:
            m.tabs.append(outbox.put)
            sha = m.content_sha
        # a tab that reconnects missed what changed meanwhile: the map it
        # shows may be older (it reloads when the sha differs) and so may
        # its refresh status
        outbox.put(f"event: graph\ndata: {json.dumps({'sha': sha})}\n\n")
        outbox.put(f"event: refresh\ndata: {json.dumps(m.refresh_status())}\n\n")
        try:
            self._pump(outbox)
        finally:
            outbox.close()
            with m.lock:
                if outbox.put in m.tabs:
                    m.tabs.remove(outbox.put)

    def _pump(self, outbox: _Outbox) -> None:
        """Write what is broadcast to this tab, on this tab's own thread, so
        a tab that stops reading holds up nobody else."""
        quiet_since = time.monotonic()
        while not self.server.stopping.is_set():
            batch = outbox.take(1.0)
            if batch:
                if not self._write(batch):
                    return
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since >= 15:
                if not self._write(": keep-alive\n\n"):
                    return
                quiet_since = time.monotonic()

    def status(self) -> None:
        m = self.server.map
        with m.lock:
            tabs = len(m.tabs)
        self._json({"tabs": tabs, "pid": os.getpid(), "root": str(m.repo.resolve())})

    def health(self) -> None:
        m = self.server.map
        self._json(
            {
                "cli": bool(m.agent),
                "engine": m.engine if m.agent else None,
                "want": m.engine,
                "version": m.version,
                "path": m.agent.command[-1] if m.agent else None,
            }
        )

    def flows(self) -> None:
        body = self._body(_LIMITS["/api/flows"]) if self.command != "GET" else {}
        if body is None:
            return
        result = self.server.map.flows(self.command, body)
        if result is None:
            self._send(400)
        else:
            self._json(result)

    def dismissed(self) -> None:
        body = self._body(_LIMITS["/api/dismissed"]) if self.command != "GET" else {}
        if body is None:
            return
        result = self.server.map.dismissed(self.command, body)
        if result is None:
            self._send(400)
        else:
            self._json(result)

    def cancel(self) -> None:
        if self._body(_LIMITS["/api/cancel"]) is None:
            return
        self.server.map.cancel()
        self._send(204)

    def export(self) -> None:
        body = self._body(_LIMITS["/api/export"])
        if body is None:
            return
        name, page = self.server.map.export(body)
        self._send(
            200,
            page.encode(),
            "text/html; charset=utf-8",
            Content_Disposition=f'attachment; filename="{name}"',
        )

    def mockdata(self) -> None:
        body = self._body(_LIMITS["/api/mockdata"])
        if body is not None:
            self._json(self.server.map.mockdata(body))

    def mock_dependencies(self) -> None:
        body = self._body(_LIMITS["/api/mock/dependencies"])
        if body is not None:
            self._json(self.server.map.mock("dependencies", body))

    def mock_generate(self) -> None:
        body = self._body(_LIMITS["/api/mock/generate"])
        if body is not None:
            self._json(self.server.map.mock("generate", body))

    def mock_suites(self) -> None:
        body = self._body(_LIMITS["/api/mock/suites"])
        if body is not None:
            self._json(self.server.map.mock("suites", body))

    def mock_run(self) -> None:
        body = self._body(_LIMITS["/api/mock/run"])
        if body is not None:
            self._json(self.server.map.mock("run", body))

    def ask(self) -> None:
        body = self._body(_LIMITS["/api/ask"])
        if body is None:
            return
        raw_session = body.get("session") if body.get("mode") != "flow" else None
        if raw_session is not None and raw_session != "":
            try:
                validate_session(raw_session)
            except ValueError:
                self._json({"error": "invalid session"}, status=400)
                return
        self.server.map.ask(body, self._stream(), self._gone)

    def engine(self) -> None:
        body = self._body(_LIMITS["/api/engine"])
        if body is None:
            return
        result = self.server.map.set_engine(str(body.get("engine") or ""))
        status = 200 if result.get("ok") else 400
        if result.get("code") in ("map_unreadable", "cli_error"):
            status = 503
        elif result.get("code") == "cli_missing":
            status = 409
        self._json(result, status=status)

    def refresh_status(self) -> None:
        self._json(self.server.map.refresh_status())

    def refresh_history(self) -> None:
        self._json(self.server.map.refresh_history())

    def refresh_trigger(self) -> None:
        body = self._body(_LIMITS["/api/refresh"])
        if body is None:
            return
        result = self.server.map.trigger_refresh()
        status = 202 if result.get("ok") else 503
        self._json(result, status=status)

    def refresh_auto(self) -> None:
        body = self._body(_LIMITS["/api/refresh/auto"])
        if body is None:
            return
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            self._json({"ok": False, "error": "enabled must be a boolean"}, status=400)
            return
        result = self.server.map.set_auto_refresh(enabled)
        status = 200 if result.get("ok") else 503
        self._json(result, status=status)

    def lineage(self) -> None:
        from lucille.workspace.floorplan.lineage import lineage_of

        params = parse_qs(urlsplit(self.path).query)
        # the published graph, the one the served page's store indexes
        # refer to (graph.json may be mid-rebuild or already reordered)
        with self.server.map.lock:
            graph = self.server.map.graph
        store = (params.get("store") or [""])[0].strip()
        if not store:
            self._json(graph.get("lineage") or {"stores": [], "edges": []})
            return
        direction = (params.get("direction") or ["both"])[0].strip().lower()
        raw_depth = (params.get("depth") or ["10"])[0].strip()
        depth = int(raw_depth) if (raw_depth.isascii() and raw_depth.isdigit()) else 10
        result = lineage_of(graph, store, direction=direction, max_depth=min(depth, 20))
        self._json(result, status=404 if "error" in result else 200)

    def _require_code_viewer(self) -> bool:
        if self.server.map.code_viewer:
            return True
        self._json(
            {
                "error": (
                    "Code viewer is disabled "
                    "(set [floorplan] code_viewer = true in lucille.toml)"
                ),
                "code": "disabled",
            },
            status=404,
        )
        return False

    def source(self) -> None:
        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_path = (params.get("path") or [""])[0]
        raw_symbol = (params.get("symbol") or [""])[0] or None
        raw_kind = (params.get("kind") or [""])[0] or None
        try:
            fmt = _parse_source_format(params)
            if fmt == "raw":
                filename, body, etag = self.server.map.source_raw(
                    raw_path, symbol=raw_symbol, kind=raw_kind
                )
                self._send(
                    200,
                    body,
                    "text/plain; charset=utf-8",
                    Content_Disposition=source.content_disposition_header(filename),
                    X_Content_Type_Options="nosniff",
                    ETag=etag,
                )
                return
            start = _parse_source_line(params, "start")
            end = _parse_source_line(params, "end")
            line = _parse_source_line(params, "line")
            want_outline = _parse_source_flag(params, "outline", default=True)
            if_none_match = self.headers.get("If-None-Match")
            payload = self.server.map.source(
                raw_path,
                symbol=raw_symbol,
                kind=raw_kind,
                start=start,
                end=end,
                line=line,
                outline=want_outline,
                if_none_match=if_none_match,
            )
        except source.SourceNotModified as exc:
            self._not_modified(exc.etag)
            return
        except source.SourceError as exc:
            self._json(exc.payload(), status=exc.status)
            return
        self._json(payload, status=200, ETag=str(payload["etag"]))

    def source_search(self) -> None:
        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_path = (params.get("path") or [""])[0]
        raw_q = (params.get("q") or [""])[0]
        try:
            case_sensitive = _parse_source_flag(params, "case", default=False)
            use_regex = _parse_source_flag(params, "regex", default=False)
            payload = self.server.map.source_search(
                raw_path, raw_q, case_sensitive=case_sensitive, regex=use_regex
            )
        except source.SourceError as exc:
            self._json(exc.payload(), status=exc.status)
            return
        self._json(payload, status=200)

    def source_grep(self) -> None:
        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_q = (params.get("q") or [""])[0]
        lang = (params.get("lang") or [""])[0]
        domain = (params.get("domain") or [""])[0]
        try:
            case_sensitive = _parse_source_flag(params, "case", default=False)
            use_regex = _parse_source_flag(params, "regex", default=False)
            limit = _parse_source_line(params, "limit") or 200
            file_limit = _parse_source_line(params, "fileLimit") or 500
            payload = self.server.map.source_grep(
                raw_q,
                case_sensitive=case_sensitive,
                use_regex=use_regex,
                lang=lang,
                domain=domain,
                limit=limit,
                file_limit=file_limit,
            )
        except source.SourceError as exc:
            self._json(exc.payload(), status=exc.status)
            return
        self._json(payload, status=200)

    def source_git(self) -> None:
        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_path = (params.get("path") or [""])[0]
        base = (params.get("base") or [""])[0].strip() or "HEAD"
        try:
            payload = self.server.map.source_git(raw_path, base=base)
        except source.SourceError as exc:
            self._json(exc.payload(), status=exc.status)
            return
        self._json(payload, status=200)

    def source_contract(self) -> None:
        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_left = (params.get("left") or [""])[0]
        raw_right = (params.get("right") or [""])[0]
        raw_kind = (params.get("kind") or [""])[0].strip() or "auto"
        raw_target = (params.get("target") or [""])[0].strip()
        try:
            payload = self.server.map.source_contract(
                raw_left, raw_right, kind=raw_kind, target=raw_target
            )
        except source.SourceError as exc:
            self._json(exc.payload(), status=exc.status)
            return
        self._json(payload, status=200)

    def source_symbols(self) -> None:
        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_path = (params.get("path") or [""])[0]
        try:
            payload = self.server.map.source_symbols(raw_path)
        except source.SourceError as exc:
            self._json(exc.payload(), status=exc.status)
            return
        self._json(payload, status=200)

    def source_dataflow(self) -> None:
        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_path = (params.get("path") or [""])[0]
        raw_field = (params.get("field") or [""])[0]
        try:
            payload = self.server.map.source_dataflow(raw_path, raw_field)
        except source.SourceError as exc:
            self._json(exc.payload(), status=exc.status)
            return
        self._json(payload, status=200)

    def field_impact(self) -> None:
        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        raw_field = (params.get("field") or [""])[0].strip()
        if not raw_field:
            self._json(
                {"error": "field query parameter is required", "code": "bad_request"},
                status=400,
            )
            return
        new_pic = (params.get("new_pic") or [""])[0].strip() or None
        copybook = (params.get("copybook") or [""])[0].strip() or None
        try:
            payload = self.server.map.field_impact(
                raw_field, new_pic=new_pic, copybook=copybook
            )
        except ValueError as exc:
            self._json({"error": str(exc), "code": "bad_request"}, status=400)
            return
        self._json(payload, status=200)

    def slice_plan(self) -> None:
        from lucille.workspace.slice import SliceError

        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        group_by = (params.get("by") or ["domain"])[0].strip().lower() or "domain"
        target = (params.get("target") or [""])[0].strip() or None
        try:
            include_openapi = _parse_source_flag(params, "openapi", default=False)
            payload = self.server.map.slice_plan(
                group_by=group_by, target=target, include_openapi=include_openapi
            )
        except source.SourceError as exc:
            self._json(exc.payload(), status=exc.status)
            return
        except SliceError as exc:
            status = 404 if "unknown target" in str(exc).lower() else 400
            self._json({"error": str(exc), "code": "bad_request"}, status=status)
            return
        self._json(payload, status=200)

    def spec_report(self) -> None:
        from lucille.workspace.spec import SpecError

        if not self._require_code_viewer():
            return
        params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        target = (params.get("target") or [""])[0].strip()
        if not target:
            self._json(
                {"error": "target query parameter is required", "code": "bad_request"},
                status=400,
            )
            return
        fmt = (params.get("format") or ["json"])[0].strip().lower() or "json"
        if fmt not in ("json", "markdown"):
            self._json(
                {"error": "format must be json or markdown", "code": "bad_request"},
                status=400,
            )
            return
        try:
            payload = self.server.map.spec_report(target, fmt=fmt)
        except SpecError as exc:
            msg = str(exc)
            status = 404 if "not found" in msg.lower() else 400
            self._json({"error": msg, "code": "bad_request"}, status=status)
            return
        self._json(payload, status=200)


def _parse_source_line(params: dict[str, list[str]], name: str) -> int | None:
    raw = (params.get(name) or [""])[0].strip()
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()):
        raise source.SourceError(
            f"{name} must be a positive integer", code="bad_request", status=400
        )
    value = int(raw)
    if value < 1:
        raise source.SourceError(f"{name} must be >= 1", code="bad_request", status=400)
    return value


def _parse_source_flag(
    params: dict[str, list[str]], name: str, *, default: bool
) -> bool:
    raw = (params.get(name) or [""])[0].strip()
    if not raw:
        return default
    if raw in ("0", "1"):
        return raw == "1"
    raise source.SourceError(f"{name} must be 0 or 1", code="bad_request", status=400)


def _parse_source_format(params: dict[str, list[str]]) -> str:
    raw = (params.get("format") or [""])[0].strip().lower()
    if raw in ("", "json"):
        return "json"
    if raw == "raw":
        return "raw"
    raise source.SourceError(
        "format must be json or raw", code="bad_request", status=400
    )


#: Seconds a write to one tab's event stream may take before it is dropped.
_TAB_WRITE_TIMEOUT = 10.0

_ROUTES: dict[tuple[str, str], Callable[[Handler], None]] = {
    ("GET", "/api/events"): Handler.events,
    ("GET", "/api/status"): Handler.status,
    ("GET", "/api/health"): Handler.health,
    ("GET", "/api/lineage"): Handler.lineage,
    ("GET", "/api/source"): Handler.source,
    ("GET", "/api/source/search"): Handler.source_search,
    ("GET", "/api/source/grep"): Handler.source_grep,
    ("GET", "/api/source/git"): Handler.source_git,
    ("GET", "/api/source/contract"): Handler.source_contract,
    ("GET", "/api/source/symbols"): Handler.source_symbols,
    ("GET", "/api/source/dataflow"): Handler.source_dataflow,
    ("GET", "/api/field-impact"): Handler.field_impact,
    ("GET", "/api/slice"): Handler.slice_plan,
    ("GET", "/api/spec"): Handler.spec_report,
    ("GET", "/api/flows"): Handler.flows,
    ("POST", "/api/flows"): Handler.flows,
    ("DELETE", "/api/flows"): Handler.flows,
    ("GET", "/api/health/dismissed"): Handler.dismissed,
    ("POST", "/api/health/dismissed"): Handler.dismissed,
    ("DELETE", "/api/health/dismissed"): Handler.dismissed,
    ("POST", "/api/cancel"): Handler.cancel,
    ("POST", "/api/export"): Handler.export,
    ("POST", "/api/ask"): Handler.ask,
    ("POST", "/api/engine"): Handler.engine,
    ("POST", "/api/mockdata"): Handler.mockdata,
    ("POST", "/api/mock/dependencies"): Handler.mock_dependencies,
    ("POST", "/api/mock/generate"): Handler.mock_generate,
    ("POST", "/api/mock/suites"): Handler.mock_suites,
    ("POST", "/api/mock/run"): Handler.mock_run,
    ("GET", "/api/refresh/status"): Handler.refresh_status,
    ("GET", "/api/refresh/history"): Handler.refresh_history,
    ("POST", "/api/refresh"): Handler.refresh_trigger,
    ("POST", "/api/refresh/auto"): Handler.refresh_auto,
}


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, state: MapServer) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.map = state
        self.stopping = threading.Event()
        state.port = self.server_address[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A browser that drops a page load (a reload, a closed tab) breaks
        the pipe mid-answer: nothing went wrong here, so no traceback."""
        if isinstance(sys.exc_info()[1], ConnectionError):
            logger.debug("client %s went away", client_address, exc_info=True)
            return
        super().handle_error(request, client_address)

    def shutdown_request(self, request: socket.socket | tuple[bytes, Any]) -> None:
        # Closing a socket with input still unread resets the connection, and
        # on Windows the reset discards the answer the client has not read yet
        # (a refused request's body is never read). Read what is left first.
        if isinstance(request, socket.socket):
            _linger(request)
        super().shutdown_request(request)


def _linger(conn: socket.socket) -> None:
    """Stop writing to *conn* and read what the client still sends, for at
    most :data:`_LINGER` seconds and :data:`_LINGER_BYTES` bytes."""
    deadline = time.monotonic() + _LINGER
    left = _LINGER_BYTES
    try:
        conn.shutdown(socket.SHUT_WR)
        while left > 0 and (wait := deadline - time.monotonic()) > 0:
            conn.settimeout(wait)
            chunk = conn.recv(min(left, 65536))
            if not chunk:
                return
            left -= len(chunk)
    except OSError:
        return


def start(state: MapServer, port: int) -> _Server:
    """Bind *port* or one of the next :data:`PORT_TRIES` (0: any free one)."""
    last: OSError | None = None
    for p in [port] if port == 0 else range(port, port + PORT_TRIES):
        try:
            return _Server(p, state)
        except OSError as exc:
            last = exc
    raise OSError(f"no free port from {port}: {last}")


def _watch(server: _Server) -> None:
    while not server.stopping.wait(1):
        server.map.reload_if_changed()


#: Seconds to wait for the server to stop after sending SIGTERM.
#: covers a server that waits for a map being published as it stops
_STOP_TIMEOUT = 5.0 + CLOSE_WAIT
#: Poll interval while waiting for a signalled server to exit.
_STOP_POLL = 0.05


class ServeError(OSError):
    """Raised when a floorplan server cannot be started or stopped safely."""


@dataclass(frozen=True)
class _StatusProbe:
    """Result of querying a recorded server's ``/api/status`` endpoint."""

    outcome: Literal["running", "not_running", "error"]
    info: dict[str, Any] | None = None
    error: str = ""


def _valid_port(value: object) -> TypeGuard[int]:
    return _whole(value) and 0 < value <= 65535


def _is_connection_refused(exc: BaseException) -> bool:
    if isinstance(exc, ConnectionRefusedError):
        return True
    if isinstance(exc, OSError) and exc.errno == errno.ECONNREFUSED:
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
        return _is_connection_refused(exc.reason)
    return False


def _probe_status(state: dict[str, Any], timeout: float = 3.0) -> _StatusProbe:
    """Query ``/api/status`` for *state*, distinguishing a live match, a
    definitely-gone/unrelated server, and an ambiguous failure (e.g. timeout)."""
    port = state.get("port")
    if not _valid_port(port):
        return _StatusProbe("not_running")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/status",
        headers={"X-Floorplan-Token": str(state.get("token"))},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            info = json.loads(res.read())
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (400, 401, 403, 404, 405):
            return _StatusProbe("not_running")
        return _StatusProbe("error", error=f"status returned HTTP {exc.code}")
    except (OSError, http.client.HTTPException) as exc:
        if _is_connection_refused(exc):
            return _StatusProbe("not_running")
        return _StatusProbe("error", error=str(exc))
    except ValueError:
        return _StatusProbe("not_running")
    if isinstance(info, dict) and info.get("pid") == state.get("pid"):
        return _StatusProbe("running", info=info)
    return _StatusProbe("not_running")


def _serving(state: dict[str, Any]) -> bool:
    """Whether the server *state* records still answers, as itself."""
    return _probe_status(state).outcome == "running"


def _load_record(record_path: Path) -> tuple[bool, dict[str, Any] | None]:
    """Read *record_path*: ``(False, None)`` if absent, ``(True, None)`` if
    corrupt/non-object JSON, or ``(True, dict)`` when valid. Read errors other
    than ``FileNotFoundError`` propagate so the record is never dropped."""
    try:
        raw = record_path.read_text("utf-8-sig")
    except FileNotFoundError:
        return False, None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return True, None
    return True, parsed if isinstance(parsed, dict) else None


def _check_root(expected: Path, actual: object, label: str) -> None:
    """Refuse to act on a server belonging to a different checkout."""
    expected_root = expected.resolve()
    if not isinstance(actual, str) or not actual:
        raise ServeError(
            f"refusing to stop server at {label}: "
            f"status did not report its checkout root (expected {expected_root})"
        )
    actual_root = Path(actual).resolve()
    if actual_root != expected_root:
        raise ServeError(
            f"refusing to stop server at {label}: "
            f"it serves {actual_root}, not {expected_root}"
        )


def _unlink_record(path: Path, state: dict[str, Any]) -> None:
    """Remove *path* only if it still holds the same server record."""
    exists, current = _load_record(path)
    if not exists:
        return
    if current is None or (
        current.get("pid") == state.get("pid")
        and current.get("token") == state.get("token")
    ):
        path.unlink(missing_ok=True)


def _wait_stopped(state: dict[str, Any], timeout: float | None = None) -> bool:
    """Wait up to *timeout* seconds for *state*'s server to stop answering."""
    limit = _STOP_TIMEOUT if timeout is None else timeout
    deadline = time.monotonic() + limit
    while True:
        remaining = deadline - time.monotonic()
        probe = _probe_status(state, timeout=max(0.1, min(0.5, remaining)))
        if probe.outcome == "not_running":
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(_STOP_POLL, max(0.0, deadline - time.monotonic())))


def _signal_stop(pid: int, state: dict[str, Any], label: str, record_path: Path) -> str:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        _unlink_record(record_path, state)
        return "the map server was not running"
    except OSError as exc:
        raise ServeError(
            f"could not stop map server (pid {pid}) at {label}: {exc}; "
            f"keeping {record_path} so you can retry"
        ) from exc
    if not _wait_stopped(state):
        raise ServeError(
            f"map server (pid {pid}) at {label} did not stop; "
            f"keeping {record_path} so you can retry"
        )
    _unlink_record(record_path, state)
    return f"stopped the map server ({state.get('url')})"


def running(out: Path) -> str | None:
    """The URL of the map server ``<out>/.cache/server.json`` records, when
    it still answers as that server: a second server on the same map would
    take over the record, and ``--stop`` would no longer reach the first.
    Raises :class:`ServeError` when the probe can tell neither way."""
    exists, state = _load_record(out / STATE)
    if not exists or state is None or not _valid_port(state.get("port")):
        return None
    probe = _probe_status(state, timeout=1.0)
    if probe.outcome == "error":
        # A live server busy past the timeout: starting another would take
        # over its record, so refuse until it answers or is stopped.
        raise ServeError(
            f"could not tell whether the map server recorded in {out / STATE} "
            f"still runs: {probe.error}; try again, or stop it with --stop"
        )
    if probe.outcome != "running":
        return None
    return str(state.get("url") or f"http://127.0.0.1:{state.get('port')}")


def stop(out: Path, repo: Path | None = None) -> str:
    """Stop the server recorded in ``<out>/.cache/server.json``, once it
    answers as that server (a stale record's pid may be another process).

    When *repo* is given, refuses to signal or remove a server record belonging
    to a different checkout. Keeps the record intact and raises
    :class:`ServeError` if status cannot be verified (e.g. timeout), signaling
    fails, or the server does not stop so the operator can retry.
    """
    record_path = out / STATE
    exists, state = _load_record(record_path)
    if not exists:
        return "the map server was not running"
    if state is None:
        record_path.unlink(missing_ok=True)
        return "the map server was not running"
    label = str(state.get("url") or out)
    recorded_root = state.get("root")
    if repo is not None and isinstance(recorded_root, str) and recorded_root:
        _check_root(repo, recorded_root, label)
    pid, port = state.get("pid"), state.get("port")
    if not _whole(pid) or pid <= 0 or not _valid_port(port):
        _unlink_record(record_path, state)
        return "the map server was not running"
    probe = _probe_status(state)
    if probe.outcome == "not_running":
        _unlink_record(record_path, state)
        return "the map server was not running"
    if probe.outcome == "error":
        raise ServeError(
            f"could not reach map server at {label}: {probe.error}; "
            f"keeping {record_path} so you can retry"
        )
    if repo is not None:
        _check_root(repo, (probe.info or {}).get("root"), label)
    return _signal_stop(pid, state, label, record_path)


def _interrupt(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt


def serve(
    state: MapServer, port: int, open_browser: bool, ready: Callable[[str], None]
) -> None:
    """Serve until interrupted, rebuilding the page when graph.json changes."""
    server = start(state, port)
    url = f"http://127.0.0.1:{state.port}"
    saved.write_json(
        state.out / STATE,
        {
            "pid": os.getpid(),
            "port": state.port,
            "url": url,
            "token": state.token,
            "root": str(state.repo.resolve()),
            "startedAt": _now(),
        },
    )
    if threading.current_thread() is threading.main_thread():
        # --stop sends SIGTERM: stop the way Ctrl-C does, CLIs included
        signal.signal(signal.SIGTERM, _interrupt)
    threading.Thread(target=_watch, args=(server,), daemon=True).start()
    ready(url)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stopping.set()
        state.close()
        server.server_close()
        current = saved.read_json(state.out / STATE)
        if isinstance(current, dict) and current.get("pid") == os.getpid():
            (state.out / STATE).unlink(missing_ok=True)
