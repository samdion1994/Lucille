"""The coding agents the served map's Ask bar runs: Claude Code or GitHub Copilot.

Each question (or requested flow) runs the agent's command-line tool once,
non-interactively, in the repository, on the person's own account, with the
same read-only limits: it may read and search files and run
``lu floorplan query`` on this map, nothing else (no edits, no web, no MCP
servers). An :class:`Agent` builds that command line, and its :class:`Reader`
turns the tool's JSON-lines output into the Ask bar's ``progress`` lines and
its ``answer`` or ``failure``.

- Claude Code: ``claude -p --output-format stream-json`` with ``--json-schema``
  (the answer comes back structured) and ``--append-system-prompt``; tools
  Read, Grep, Glob, and Bash limited to the query command.
- GitHub Copilot: ``copilot --prompt=... --output-format=json``. It has no
  schema or system-prompt option, so the instructions and the answer's JSON
  shape lead the prompt and the JSON is read from the final message. Shell
  rules match a command by its first word, so the query runs through a
  wrapper script (``<out>/.cache/floorplan-query``) that only queries this
  map, and only that script is allowed; writes, URLs and memory are denied
  (deny rules win over anything the person approved before), built-in MCP
  servers are off, file access stays in the repository (no temp folder), and
  a tool request no rule allows is refused, since nobody is there to approve
  it.

Neither engine applies the repository's own agent configuration, which would
run its hooks (shell commands) with no prompt and add its allow rules to
these: Claude Code loads only the user's settings (``--setting-sources
user``, so the repository's ``.claude/settings.json`` and
``settings.local.json`` are ignored), and Copilot in prompt mode loads
repository hooks only in a folder the person trusted before, so the
variables that would load them anyway are not passed on (:func:`cli_env`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.db import split_db_password
from lucille.core.paths import find_executable
from lucille.core.selfexec import module_command

ENGINES = ("claude", "copilot")
#: What the page calls each engine's CLI, for the messages printed at start.
LABELS = {"claude": "the Claude Code CLI", "copilot": "the GitHub Copilot CLI"}
#: The same, starting a sentence.
TITLES = {"claude": "The Claude Code CLI", "copilot": "The GitHub Copilot CLI"}
#: The query wrapper written for Copilot, under ``<out>/.cache``.
WRAPPER = "floorplan-query"

#: Where credentials live under the home folder. The Ask bar's agent reads the
#: repository, whose text (comments, members) is untrusted input that could ask
#: it to read anything else; these stay off limits whatever the question says.
SECRET_PATHS = (
    ".ssh/**",
    ".aws/**",
    ".azure/**",
    ".gnupg/**",
    ".kube/**",
    ".docker/**",
    ".config/gh/**",
    ".config/gcloud/**",
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    # the Ask bar's own engines
    ".claude/.credentials.json",
    ".copilot/**",
    ".config/github-copilot/**",
)


def secret_paths(*, claude_rule: bool = False) -> list[str]:
    """:data:`SECRET_PATHS` as absolute paths under this user's home. With
    *claude_rule*, in Claude Code's permission-rule form: ``//`` starts an
    absolute path and a Windows drive is ``/c/...``, so ``C:/Users/me``
    becomes ``//c/Users/me`` (a single ``/`` would be project-relative)."""
    home = Path.home().as_posix().rstrip("/")
    if claude_rule:
        drive = re.match(r"([A-Za-z]):(.*)", home)
        home = f"//{drive.group(1).lower()}{drive.group(2)}" if drive else "/" + home
    return [f"{home}/{path}" for path in SECRET_PATHS]


#: Turns one Claude Code answer may take, at most (a run that loops ends
#: with a failure instead of running on; good answers take 6 to 12).
MAX_TURNS = 30
_NESTED_ENV = re.compile(
    r"^CLAUDE_?CODE_(SESSION|ENTRYPOINT|CHILD|MESSAGING|HOST|SDK)|^CLAUDECODE$"
)
#: Copilot CLI variables that would trust the repository in prompt mode: its
#: hooks, MCP servers and extensions would load (``COPILOT_ALLOW_ALL`` also
#: approves every tool).
_TRUST_ENV = re.compile(
    r"^COPILOT_ALLOW_ALL$"
    r"|^GITHUB_COPILOT_PROMPT_MODE_(REPO_HOOKS|WORKSPACE_MCP|EXTENSIONS)$",
    re.IGNORECASE,
)
_SESSION_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,255}$")


def validate_session(session: Any) -> str:
    """Validate an agent session identifier before passing it to ``--resume``.

    Rejects non-strings, values starting with ``-`` (which would be parsed as
    CLI flags), and any whitespace or control characters.
    """
    if not isinstance(session, str) or not _SESSION_RE.fullmatch(session):
        raise ValueError(f"invalid session id: {session!r}")
    return session


def find_program(name: str, repo: Path | None = None) -> str | None:
    """*name* in one of the PATH's folders, as an absolute path, never from
    the current folder or inside *repo* (`find_executable`): on Windows
    ``shutil.which`` searches the current folder first, so a ``claude.cmd``
    planted at the root of the repository being mapped would win."""
    return find_executable(name, exclude=[repo] if repo else ())


def find_cli(
    name: str, given: str | None, repo: Path | None = None
) -> list[str] | None:
    """The command that runs *name* (``claude`` or ``copilot``): *given*,
    then ``$FLOORPLAN_<NAME>``, *name* on the PATH (:func:`find_program`:
    never from the current folder or *repo*) and ``~/.local/bin``. A ``.py``
    file runs with this Python."""
    home = Path.home() / ".local" / "bin" / name
    found = find_program(name, repo)
    env = os.environ.get(f"FLOORPLAN_{name.upper()}")
    for candidate in (given, env, found, str(home)):
        if candidate and Path(candidate).is_file():
            if candidate.endswith(".py"):
                return [sys.executable, candidate]
            return [candidate]
    return None


def find_claude(given: str | None) -> list[str] | None:
    """The command that runs the Claude Code CLI (see :func:`find_cli`)."""
    return find_cli("claude", given)


def pick_engine(
    engine: str,
    claude: str | None = None,
    copilot: str | None = None,
    repo: Path | None = None,
) -> tuple[str, list[str] | None]:
    """The engine to ask with and its command (None: not installed).
    ``auto`` takes Claude Code when it is installed, else GitHub Copilot when
    that is, else names Claude Code (the map then says it is missing); a
    Copilot path given without a Claude Code one picks Copilot. A CLI inside
    *repo*, the repository being mapped, is never picked from the PATH."""
    if engine == "auto" and copilot and not claude:
        engine = "copilot"
    if engine in ENGINES:
        given = claude if engine == "claude" else copilot
        return engine, find_cli(engine, given, repo)
    found = find_cli("claude", claude, repo)
    if found:
        return "claude", found
    other = find_cli("copilot", copilot, repo)
    return ("copilot", other) if other else ("claude", None)


def cli_env() -> dict[str, str]:
    """The environment without what would make the CLI think it is nested
    in the session that started this server, and without the Copilot
    variables that would trust the repository being mapped."""
    return {
        k: v
        for k, v in os.environ.items()
        if not _NESTED_ENV.match(k) and not _TRUST_ENV.match(k)
    }


def where(repo: Path, path: Path) -> str:
    """*path* relative to the repository when it is inside it, else absolute."""
    try:
        return path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def lucille_command(repo: Path | None = None) -> list[str]:
    """The command that runs lucille: ``lu`` on the PATH (:func:`find_program`:
    never from the current folder or *repo*), else this Python with
    ``-P -m lucille`` (-P: a planted module in the repository is never
    imported)."""
    found = find_program("lu", repo)
    if found:
        return [found]
    return module_command("lucille")


def path_reaches_repo(repo: Path) -> bool:
    """True when a shell started in *repo* could find a program there by its
    bare name: some PATH entry is empty, relative (``.``, ``tools``), not
    written as a plain absolute path (blanks or quotes around it; bash takes
    those literally) or resolves inside *repo*. bash, sh and zsh search empty
    and relative entries against the current folder, PowerShell relative
    ones, so a planted ``lu`` / ``lu.cmd`` would run (#477)."""
    try:
        root = repo.resolve()
    except (OSError, RuntimeError):
        return True
    for entry in os.environ.get("PATH", os.defpath).split(os.pathsep):
        if not entry or entry != entry.strip() or not os.path.isabs(entry):
            return True
        try:
            if Path(entry).resolve().is_relative_to(root):
                return True
        except (OSError, RuntimeError, ValueError):
            return True
    return False


def _shell_command(argv: list[str]) -> str:
    """*argv* for the agent's shell (Claude Code's Bash tool runs bash, Git
    Bash on Windows). On Windows the program's path takes forward slashes:
    ``C:/x/lu.exe`` needs no quoting, so bash and PowerShell both run it
    as written (PowerShell cannot run a quoted path without ``&``)."""
    if os.name == "nt" and argv:
        argv = [Path(argv[0]).as_posix(), *argv[1:]]
    return shlex.join(argv)


def query_command(repo: Path, out: Path, db: Path | str | None = None) -> str:
    """The shell command that queries this map, from the repository (with
    ``--db`` when the scan is not the map's own ``.cache/scan.db``). The
    agent is allowed to run exactly this command, so it starts with the bare
    ``lucille`` only when that cannot reach the repository: a ``lucille`` is on
    the PATH outside it and no PATH entry names the current folder or a
    folder inside it (:func:`path_reaches_repo`). Otherwise it names the
    absolute command, :func:`lucille_command`."""
    bare = find_program("lu", repo) is not None and not path_reaches_repo(repo)
    exe = "lu" if bare else _shell_command(lucille_command(repo))
    if db is None:
        scan = ""
    elif isinstance(db, Path):
        scan = f"--db {shlex.quote(where(repo, db))} "
    else:
        scan = f"--db {shlex.quote(db)} "
    return f"{exe} floorplan query {scan}{shlex.quote(where(repo, out))}"


_QUERY_WORDS = (
    re.compile(
        r"floorplan query (?:--db (?:'[^']*'|\"[^\"]*\"|\S+) )?"
        r"(?:'[^']*'|\"[^\"]*\"|\S+) (\w+)\s*(.*)$"
    ),
    re.compile(rf"{WRAPPER}(?:-[0-9a-f]{{16}})?(?:\.cmd)?['\"]? (\w+)\s*(.*)$"),
)


def _query_words(command: str) -> str | None:
    for pattern in _QUERY_WORDS:
        m = pattern.search(command)
        if m:
            words = {
                "overview": "Reading the map overview",
                "find": f'Searching the map for "{m.group(2).strip(chr(34) + chr(39))}"',
                "show": f"Looking at {m.group(2)}",
                "path": f"Tracing a path {m.group(2)}",
                "facts": f"Looking up {m.group(2)} in the scan",
            }
            return words.get(m.group(1), "Querying the map")
    return None


def describe_tool(name: str, data: dict[str, Any], repo: Path) -> str:
    """A tool call, in words, for the Ask bar's progress lines."""
    if name == "Bash":
        return _query_words(str(data.get("command", ""))) or "Running a command"
    if name == "Read":
        path = str(data.get("file_path", ""))
        return f"Reading {path.replace(str(repo.resolve()) + os.sep, '')}"
    if name == "Grep":
        return f'Searching code for "{data.get("pattern", "")}"'
    if name == "Glob":
        return f"Listing {data.get('pattern', '')}"
    return name


#: Copilot's tool names, as the Claude Code tool each one does the work of.
_COPILOT_TOOLS = {
    "bash": "Bash",
    "shell": "Bash",
    "powershell": "Bash",
    "view": "Read",
    "read": "Read",
    "grep": "Grep",
    "rg": "Grep",
    "search": "Grep",
    "glob": "Glob",
    "find": "Glob",
}


def describe_copilot(name: str, data: dict[str, Any], repo: Path) -> str:
    """A Copilot tool call, in words (see :func:`describe_tool`)."""
    as_claude = _COPILOT_TOOLS.get(name.lower())
    if as_claude == "Read":
        data = {"file_path": data.get("path") or data.get("file_path") or ""}
    return describe_tool(as_claude, data, repo) if as_claude else name


def parse_answer(event: dict[str, Any]) -> dict[str, Any]:
    """The answer in a ``result`` event: its structured output, else the
    JSON in its text, else the text as the answer."""
    if isinstance(event.get("structured_output"), dict):
        return dict(event["structured_output"])
    text = str(event.get("result") or "")
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    candidates = [
        text,
        fence.group(1) if fence else "",
        text[text.find("{") : text.rfind("}") + 1],
    ]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return {"title": "Answer", "answer": text, "items": []}


def fail_code(message: str) -> str:
    if re.search(
        r"not logged in|/login|log ?in again|sign in|authenticat|unauthori[sz]ed|\b401\b",
        message,
        re.I,
    ):
        return "not_logged_in"
    if re.search(
        r"usage limit|rate limit|too many requests|quota|\b429\b", message, re.I
    ):
        return "rate_limited"
    return "cli_error"


@dataclass
class Ask:
    """One question, as the agent is asked it."""

    question: str
    instructions: str
    schema: dict[str, Any]
    session: str | None = None


#: What a reader makes of one output line: ``("progress", text)``,
#: ``("answer", data)`` or ``("failure", data)``; a failure whose data has no
#: message takes the CLI's stderr once it has exited.
Event = tuple[str, Any]


class Reader:
    """Reads one run's JSON-lines output."""

    def feed(self, event: dict[str, Any]) -> list[Event]:
        raise NotImplementedError

    def finish(self) -> dict[str, Any]:
        """The failure when the output ends with no answer or failure (no
        message: the CLI's stderr is used)."""
        return {"code": "cli_error"}


@dataclass
class Agent:
    """A coding agent's CLI, run once per question."""

    command: list[str]
    repo: Path
    out: Path
    model: str | None = None
    #: The scan database, when it is not the map's own (``serve --db``).
    db: Path | str | None = None
    max_turns: int = MAX_TURNS
    id: str = "claude"
    name: str = "Claude Code"

    def prepare(self) -> None:
        """Anything the runs need on disk (Copilot's query wrapper)."""

    def version(self) -> str | None:
        try:
            done = subprocess.run(
                [*self.command, "--version"],
                capture_output=True,
                text=True,
                timeout=15,
                env=cli_env(),
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.strip() or None

    def query(self) -> str:
        """The shell command the agent queries the map with: a PostgreSQL
        URL without its password, which reaches the agent's process as
        ``PGPASSWORD`` (:meth:`env`) and never its instructions."""
        return query_command(self.repo, self.out, self._db_shown())

    def _db_shown(self) -> Path | str | None:
        if isinstance(self.db, str):
            return split_db_password(self.db)[0]
        return self.db

    def env(self) -> dict[str, str]:
        """The CLI's environment (:func:`cli_env`), with the scan database's
        password as ``PGPASSWORD`` when its URL holds one."""
        env = cli_env()
        if isinstance(self.db, str):
            password = split_db_password(self.db)[1]
            if password is not None:
                env["PGPASSWORD"] = password
        return env

    def args(self, ask: Ask) -> list[str]:
        raise NotImplementedError

    def stdin(self, ask: Ask) -> str:
        """What the CLI reads on its standard input."""
        return ""

    def reader(self) -> Reader:
        raise NotImplementedError


class ClaudeAgent(Agent):
    """Claude Code: ``claude -p`` with a JSON schema and a system prompt."""

    def args(self, ask: Ask) -> list[str]:
        out = where(self.repo, self.out)
        args = [
            *self.command,
            "-p",
            # the user's settings only: the repository's .claude/settings.json
            # would run its hooks with no prompt and add its allow rules
            "--setting-sources",
            "user",
            "--output-format",
            "stream-json",
            "--verbose",
            "--json-schema",
            json.dumps(ask.schema),
            "--append-system-prompt",
            ask.instructions,
            # the page inlines the layout engine and fonts: reading it would
            # fill a question's context
            "--disallowedTools",
            f"Read({out}/index.html)",
            f"Read({out}/.cache/**)",
            *(f"Read({path})" for path in secret_paths(claude_rule=True)),
            # no MCP servers: their tool descriptions would ride on every question
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--tools",
            "Read,Grep,Glob,Bash",
            "--allowedTools",
            f"Bash({self.query()}:*)",
            "Read",
            "Grep",
            "Glob",
            "--max-turns",
            str(self.max_turns),
        ]
        if ask.session:
            args.append(f"--resume={validate_session(ask.session)}")
        if self.model:
            args += ["--model", self.model]
        return args

    def stdin(self, ask: Ask) -> str:
        return ask.question

    def reader(self) -> Reader:
        return _ClaudeReader(self.repo)


@dataclass
class _ClaudeReader(Reader):
    repo: Path

    def feed(self, event: dict[str, Any]) -> list[Event]:
        if event.get("type") == "assistant":
            content = (event.get("message") or {}).get("content") or []
            return [
                (
                    "progress",
                    describe_tool(str(c.get("name")), c.get("input") or {}, self.repo),
                )
                for c in content
                if isinstance(c, dict) and c.get("type") == "tool_use"
            ]
        if event.get("type") != "result":
            return []
        if event.get("is_error"):
            message = str(
                event.get("result")
                or event.get("subtype")
                or "Claude Code reported an error"
            )
            return [("failure", {"code": fail_code(message), "message": message})]
        answer = {**parse_answer(event), "session": event.get("session_id")}
        return [("answer", answer)]


def write_batch(file: Path, line: str) -> None:
    """Write a one-line Windows batch file. cmd.exe reads a batch file in
    the console's code page, the OEM one unless someone changed it, so that
    is the encoding. A path it cannot spell (or no ``oem`` codec, off
    Windows) gets a UTF-8 file that switches the console to code page 65001
    around *line* and back (the child shares the user's console), keeping
    *line*'s exit code. Bytes, not ``write_text``: text mode on Windows would
    turn ``\\r\\n`` into ``\\r\\r\\n``."""
    try:
        data = line.encode("oem")
    except (LookupError, UnicodeEncodeError):
        data = b""
    if data:
        write_atomic(file, data)
        return
    command = line.rstrip("\r\n")
    lines = [
        '@for /f "tokens=2 delims=:" %%c in (\'chcp\') do @set "ZL_CP=%%c"',
        "@chcp 65001 >nul",
        command,
        "@set ZL_RC=%ERRORLEVEL%",
        "@chcp %ZL_CP% >nul",
        "@exit /b %ZL_RC%",
    ]
    write_atomic(file, ("\r\n".join(lines) + "\r\n").encode("utf-8"))


def write_atomic(file: Path, data: bytes, mode: int = 0o644) -> None:
    """Put *data* in *file* whole or not at all: a new file beside it
    (created exclusively, never through a link) renamed over it, so a run
    reading it meanwhile sees the old or the new one, and a symbolic link
    planted at *file* is replaced, never followed. A file that already holds
    *data* is left alone."""
    if not file.is_symlink():
        try:
            # only a file of the same size is read (never a large one whole)
            if file.stat().st_size == len(data) and file.read_bytes() == data:
                if os.name != "nt" and file.stat().st_mode & 0o777 != mode:
                    os.chmod(file, mode)  # same bytes, lost its mode
                return
        except OSError:
            pass  # missing or unreadable: written below
    fd, temp = tempfile.mkstemp(prefix=f".{file.name}.", dir=file.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(temp, mode)
        os.replace(temp, file)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


_UNSAFE_BATCH_CHARS = frozenset('"&|^<>\r\n')


def _quote_batch_arg(arg: str) -> str:
    """Quote and escape one argument for a Windows ``.cmd`` batch file.

    ``cmd.exe`` expands ``%VAR%`` even inside double quotes, so ``%`` is
    escaped as ``%%``. Dangerous metacharacters that can break out of quoting
    or inject commands are rejected with :class:`ValueError`.
    """
    for ch in arg:
        if ch in _UNSAFE_BATCH_CHARS:
            raise ValueError(
                f"Unsafe character {ch!r} in Windows batch argument: {arg!r}"
            )
    return f'"{arg.replace("%", "%%")}"'


@dataclass
class CopilotAgent(Agent):
    """GitHub Copilot: ``copilot --prompt`` with the instructions and the
    answer's shape in the prompt, and only the query wrapper allowed."""

    id: str = "copilot"
    name: str = "GitHub Copilot"

    def wrapper(self) -> Path:
        """The query wrapper: one per scan database, so two servers on one
        map with different ``--db`` files never rewrite each other's. Named
        from ``--db`` as given (made absolute, links and ``..`` left as they are), so a link
        pointed elsewhere later never renames the wrapper prepared for it."""
        name = WRAPPER
        if self.db:
            given = (
                os.path.join(os.getcwd(), self.db)
                if isinstance(self.db, Path)
                else self.db
            )
            digest = hashlib.sha256(given.encode()).hexdigest()
            name += "-" + digest[:16]
        return self.out / ".cache" / (name + (".cmd" if os.name == "nt" else ""))

    def prepare(self) -> None:
        file = self.wrapper()
        file.parent.mkdir(parents=True, exist_ok=True)
        out = str(self.out.resolve())
        lucille = lucille_command(self.repo)
        if self.db is None:
            db = None
        elif isinstance(self.db, Path):
            db = str(self.db.resolve())
        else:
            # no password in a file others may read: it comes as PGPASSWORD
            db = split_db_password(self.db)[0]
        if os.name == "nt":
            exe = " ".join(_quote_batch_arg(part) for part in lucille)
            scan = f"--db {_quote_batch_arg(db)} " if db else ""
            write_batch(
                file, f"@{exe} floorplan query {scan}{_quote_batch_arg(out)} %*\r\n"
            )
            return
        scan = f"--db {shlex.quote(db)} " if db else ""
        write_atomic(
            file,
            (
                "#!/bin/sh\n# lu floorplan serve: lets GitHub Copilot query this map\n"
                f"exec {shlex.join(lucille)} floorplan query {scan}"
                f'{shlex.quote(out)} "$@"\n'
            ).encode(),
            0o755,
        )

    def query(self) -> str:
        path = where(self.repo, self.wrapper())
        if os.name == "nt":
            path = path.replace("/", "\\")
            return f'"{path}"' if " " in path else path
        return shlex.quote(path)

    def prompt(self, ask: Ask) -> str:
        return "\n\n".join(
            [
                ask.instructions,
                "Reply with one JSON object and nothing else (no prose around it), "
                f"matching this JSON schema: {json.dumps(ask.schema)}",
                f"Question: {ask.question}",
            ]
        )

    def args(self, ask: Ask) -> list[str]:
        out = str(self.out.resolve())
        args = [
            *self.command,
            f"--prompt={self.prompt(ask)}",
            "--output-format=json",
            "--stream=off",
            "--no-color",
            "--no-auto-update",
            "--no-ask-user",
            # the repository's AGENTS.md and the like are not for the Ask bar
            "--no-custom-instructions",
            "--disable-builtin-mcps",
            "--disallow-temp-dir",
            f"--allow-tool=shell({self.query()}:*)",
            "--deny-tool=write",
            "--deny-tool=url",
            "--deny-tool=memory",
            f"--deny-tool=read({out}/index.html)",
            f"--deny-tool=read({out}/.cache/**)",
            *(f"--deny-tool=read({path})" for path in secret_paths()),
        ]
        if ask.session:
            args.append(f"--resume={validate_session(ask.session)}")
        if self.model:
            args.append(f"--model={self.model}")
        return args

    def reader(self) -> Reader:
        return _CopilotReader(self.repo)


#: ``session.error`` types, as the Ask bar's failure codes.
_ERROR_CODES = {
    "authentication": "not_logged_in",
    "quota": "rate_limited",
    "rate_limit": "rate_limited",
}
#: ``session.error`` types that do not end a run (saving the session's history).
_MINOR_ERRORS = ("persistence",)


@dataclass
class _CopilotReader(Reader):
    repo: Path
    text: str = ""
    errors: list[tuple[str, str]] = field(default_factory=list)

    def feed(self, event: dict[str, Any]) -> list[Event]:
        kind = event.get("type")
        raw = event.get("data")
        data: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if kind == "tool.execution_start":
            args = data.get("arguments")
            name = str(data.get("toolName") or "")
            return [
                (
                    "progress",
                    describe_copilot(
                        name, args if isinstance(args, dict) else {}, self.repo
                    ),
                )
            ]
        if kind == "assistant.message":
            content = data.get("content")
            if isinstance(content, list):
                content = "".join(
                    c if isinstance(c, str) else str(c.get("text") or "")
                    for c in content
                    if isinstance(c, (str, dict))
                )
            if isinstance(content, str) and content.strip():
                self.text = content
            return []
        if kind == "session.error" and data.get("errorType") not in _MINOR_ERRORS:
            self.errors.append(
                (str(data.get("errorType") or ""), str(data.get("message") or ""))
            )
            return []
        if kind != "result":
            return []
        return [self._end(event)]

    def finish(self) -> dict[str, Any]:
        if not self.errors:
            return {"code": "cli_error"}
        return self._failure()

    def _failure(self) -> dict[str, Any]:
        kind, message = self.errors[-1]
        failure = _ERROR_CODES.get(kind) or fail_code(message)
        return {"code": failure, "message": message or kind}

    def _end(self, event: dict[str, Any]) -> Event:
        code = event.get("exitCode")
        if code not in (0, None) or (self.errors and not self.text):
            return ("failure", self.finish())
        answer = parse_answer({"result": self.text})
        return ("answer", {**answer, "session": event.get("sessionId")})


def make_agent(
    engine: str,
    command: list[str],
    repo: Path,
    out: Path,
    model: str | None = None,
    db: Path | str | None = None,
) -> Agent:
    """The agent for *engine* (``claude`` or ``copilot``); *db*: the scan
    database when it is not the map's own ``.cache/scan.db``."""
    kind = CopilotAgent if engine == "copilot" else ClaudeAgent
    own = db is None or (
        isinstance(db, Path) and db.resolve() == (out / ".cache" / "scan.db").resolve()
    )
    return kind(command, repo, out, model, None if own else db)
