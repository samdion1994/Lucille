"""Shared local AI CLI runner and ``[ai]`` configuration.

Runs the user's installed coding-agent CLI (Claude Code or GitHub Copilot)
non-interactively, read-only, and isolated from the repository's own hooks,
MCP servers, and credentials, returning validated JSON matching a schema.

Configuration precedence follows :func:`lucille.core.config.resolve`:

1. Explicit CLI flags (``--engine``, ``--model``, ``--claude``, ``--copilot``,
   ``--ai-timeout``)
2. Environment variables (``LUCILLE_AI_ENGINE``, ``LUCILLE_AI_MODEL``,
   ``LUCILLE_AI_CLAUDE`` / ``FLOORPLAN_CLAUDE``,
   ``LUCILLE_AI_COPILOT`` / ``FLOORPLAN_COPILOT``,
   ``LUCILLE_AI_TIMEOUT``, ``LUCILLE_AI_MAX_TURNS``)
3. ``[ai]`` in ``lucille.toml`` (or ``[tool.lucille.ai]`` in ``pyproject.toml``) —
   ``engine``, ``model``, ``timeout``, and ``max_turns`` only; executable paths
   are never loaded from repository config files
4. Built-in defaults (``engine = "auto"``, ``timeout = 300``, ``max_turns = 12``)

Zero runtime dependencies: pure standard library, usable by both
``lucille.workspace`` and ``lucille.mock``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.core.config import ConfigError, load_config
from lucille.core.lines import split_source_lines
from lucille.core.paths import find_executable

__all__ = [
    "CLAUDE_PROMPT_BUDGET",
    "COPILOT_PROMPT_BUDGET",
    "DEFAULT_MAX_TURNS",
    "DEFAULT_TIMEOUT",
    "ENGINES",
    "ENGINE_CHOICES",
    "LABELS",
    "MAX_MAX_TURNS",
    "MAX_TIMEOUT",
    "SECRET_PATHS",
    "TITLES",
    "AIConfig",
    "AIError",
    "StructuredRequest",
    "StructuredResult",
    "add_ai_flags",
    "cli_env",
    "fail_code",
    "find_cli",
    "load_ai_config",
    "parse_json_object",
    "pick_engine",
    "prompt_budget",
    "resolve_ai_config",
    "resolve_cli",
    "run_structured",
    "secret_paths",
]

ENGINES: tuple[str, ...] = ("claude", "copilot")
ENGINE_CHOICES: tuple[str, ...] = ("auto", *ENGINES)
LABELS: dict[str, str] = {
    "claude": "the Claude Code CLI",
    "copilot": "the GitHub Copilot CLI",
}
TITLES: dict[str, str] = {
    "claude": "The Claude Code CLI",
    "copilot": "The GitHub Copilot CLI",
}

DEFAULT_TIMEOUT = 300
DEFAULT_MAX_TURNS = 12
#: Upper bounds on ``[ai]`` timeout (seconds) and turn budget so untrusted
#: repository config cannot set unbounded limits.
MAX_TIMEOUT = 3600
MAX_MAX_TURNS = 100
#: Max prompt characters per batch for Copilot (argv limit on Windows/POSIX).
COPILOT_PROMPT_BUDGET = 20_000
#: Max prompt characters per batch for Claude Code (stdin).
CLAUDE_PROMPT_BUDGET = 100_000

#: Credential locations under the user's home kept off limits to AI CLIs
#: whenever file reading is enabled over untrusted repository text.
SECRET_PATHS: tuple[str, ...] = (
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
    ".claude/.credentials.json",
    ".copilot/**",
    ".config/github-copilot/**",
)

_NESTED_ENV = re.compile(
    r"^CLAUDE_?CODE_(SESSION|ENTRYPOINT|CHILD|MESSAGING|HOST|SDK)|^CLAUDECODE$",
    re.IGNORECASE,
)
_TRUST_ENV = re.compile(
    r"^COPILOT_ALLOW_ALL$"
    r"|^GITHUB_COPILOT_PROMPT_MODE_(REPO_HOOKS|WORKSPACE_MCP|EXTENSIONS)$",
    re.IGNORECASE,
)
_COPILOT_ERROR_CODES: dict[str, str] = {
    "authentication": "not_logged_in",
    "quota": "rate_limited",
    "rate_limit": "rate_limited",
}
_COPILOT_MINOR_ERRORS: tuple[str, ...] = ("persistence",)
_AI_CONFIG_KEYS: frozenset[str] = frozenset({"engine", "model", "timeout", "max_turns"})
_MODEL_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._:/@+\[\]-]{0,127}$")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class AIError(Exception):
    """An AI CLI invocation failed or could not start."""

    def __init__(self, message: str, code: str = "cli_error") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class AIConfig:
    """Resolved AI CLI settings (CLI > env > ``lucille.toml`` > defaults)."""

    engine: str = "auto"
    model: str | None = None
    claude: str | None = None
    copilot: str | None = None
    timeout: int = DEFAULT_TIMEOUT
    max_turns: int = DEFAULT_MAX_TURNS


@dataclass(frozen=True)
class StructuredRequest:
    """One non-interactive structured-JSON prompt for a local AI CLI."""

    prompt: str
    instructions: str
    schema: dict[str, Any]
    allow_read: bool = False
    disallowed_reads: Sequence[str] = ()


@dataclass(frozen=True)
class StructuredResult:
    """Validated JSON object returned by a local AI CLI."""

    data: dict[str, Any]
    engine: str
    model: str | None = None
    session: str | None = None


def secret_paths(*, claude_rule: bool = False) -> list[str]:
    """Return :data:`SECRET_PATHS` as absolute paths under the user's home.

    With *claude_rule*, paths are formatted for Claude Code permission rules
    (``//`` prefix on POSIX; ``//c/...`` for Windows drives).
    """
    home = Path.home().as_posix().rstrip("/")
    if claude_rule:
        drive = re.match(r"([A-Za-z]):(.*)", home)
        home = f"//{drive.group(1).lower()}{drive.group(2)}" if drive else "/" + home
    return [f"{home}/{path}" for path in SECRET_PATHS]


def cli_env() -> dict[str, str]:
    """Environment scrubbed of nested Claude Code and Copilot repo-trust vars."""
    return {
        k: v
        for k, v in os.environ.items()
        if not _NESTED_ENV.match(k) and not _TRUST_ENV.match(k)
    }


def _clean_opt(raw: str | None) -> str | None:
    return raw.strip() if raw and raw.strip() else None


def _env_str(name: str) -> str | None:
    return _clean_opt(os.environ.get(name))


def _env_cli_path(name: str) -> str | None:
    upper = name.upper()
    return _env_str(f"LUCILLE_AI_{upper}") or _env_str(f"FLOORPLAN_{upper}")


def _cli_command(candidate: str) -> list[str] | None:
    if not Path(candidate).is_file():
        return None
    if candidate.endswith(".py"):
        return [sys.executable, candidate]
    return [candidate]


def find_cli(
    name: str, given: str | None = None, repo: Path | None = None
) -> list[str] | None:
    """Command to run *name* (``claude`` or ``copilot``).

    When *given* is non-empty, only that explicit path is checked (returning
    ``None`` if missing rather than falling back to environment or ``PATH``).
    Otherwise checks ``$LUCILLE_AI_<NAME>``, ``$FLOORPLAN_<NAME>``, *name* on
    ``PATH`` (never from the current directory or *repo*), and
    ``~/.local/bin/<name>``. A ``.py`` path runs under this Python.
    """
    explicit = _clean_opt(given)
    if explicit is not None:
        return _cli_command(explicit)
    home = Path.home() / ".local" / "bin" / name
    found = find_executable(name, exclude=[repo] if repo else ())
    env = _env_cli_path(name)
    for candidate in (env, found, str(home)):
        if candidate:
            cmd = _cli_command(candidate)
            if cmd is not None:
                return cmd
    return None


def pick_engine(
    engine: str,
    claude: str | None = None,
    copilot: str | None = None,
    repo: Path | None = None,
) -> tuple[str, list[str] | None]:
    """Pick the CLI engine and command (``None`` when not installed)."""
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


def resolve_cli(config: AIConfig, repo: Path | None = None) -> tuple[str, list[str]]:
    """Resolve an installed CLI command from *config*, or raise :class:`AIError`."""
    engine, command = pick_engine(
        config.engine, config.claude, config.copilot, repo=repo
    )
    if command is not None:
        return engine, command
    label = LABELS.get(engine, engine)
    hint = (
        f"install Claude Code or GitHub Copilot CLI, or pass --{engine} PATH "
        f"(or set $LUCILLE_AI_{engine.upper()})"
    )
    raise AIError(f"{label} not found: {hint}", code="not_installed")


def prompt_budget(engine: str) -> int:
    """Maximum prompt character budget per batch for *engine*."""
    return COPILOT_PROMPT_BUDGET if engine == "copilot" else CLAUDE_PROMPT_BUDGET


def fail_code(message: str) -> str:
    """Classify an AI CLI error message into a stable failure code."""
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


_CODE_FENCE_RE = re.compile(r"```[ \t]*([A-Za-z0-9_-]*)[ \t]*(?:\r?\n)?([\s\S]*?)```")


def _load_json_dict(raw: str) -> dict[str, Any] | None:
    if not raw.strip():
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _scan_json_object(text: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    pos = text.find("{")
    while pos >= 0:
        try:
            value, _ = decoder.raw_decode(text, pos)
        except ValueError:
            pos = text.find("{", pos + 1)
            continue
        if isinstance(value, dict):
            return value
        pos = text.find("{", pos + 1)
    return None


def parse_json_object(text: str) -> dict[str, Any] | None:
    """Extract a JSON object from *text* (raw, fenced, or balanced braces)."""
    direct = _load_json_dict(text)
    if direct is not None:
        return direct
    fences = list(_CODE_FENCE_RE.finditer(text))
    ordered = [m for m in fences if m.group(1).lower() == "json"] + [
        m for m in fences if m.group(1).lower() != "json"
    ]
    for match in ordered:
        parsed = _load_json_dict(match.group(2))
        if parsed is not None:
            return parsed
    return _scan_json_object(text)


# -- Configuration ------------------------------------------------------------


def _check_str(table: Mapping[str, Any], key: str, where: str) -> str | None:
    if key not in table:
        return None
    val = table[key]
    if not isinstance(val, str) or not val.strip():
        raise ConfigError(f"{where}: {key} must be a non-empty string")
    return val.strip()


def _check_pos_int(
    table: Mapping[str, Any],
    key: str,
    where: str,
    default: int,
    *,
    max_value: int | None = None,
) -> int:
    if key not in table:
        return default
    val = table[key]
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise ConfigError(f"{where}: {key} must be a positive integer")
    if max_value is not None and val > max_value:
        raise ConfigError(f"{where}: {key} must be at most {max_value}")
    return int(val)


def _validate_model(model: str | None, where: str) -> str | None:
    if model is None:
        return None
    if not _MODEL_RE.fullmatch(model):
        raise ConfigError(
            f"{where}: invalid model name {model!r} "
            "(must start with a letter or digit and contain no whitespace, "
            "control characters, or backticks)"
        )
    return model


def load_ai_config(start_dir: Path | None = None) -> AIConfig:
    """Read ``[ai]`` from the nearest ``lucille.toml`` / ``pyproject.toml``."""
    cfg = load_config(start_dir)
    if cfg is None:
        return AIConfig()
    table = cfg.table("ai")
    if not table:
        return AIConfig()
    prefix = "tool.lucille." if cfg.path.name == "pyproject.toml" else ""
    where = f"{cfg.path}: [{prefix}ai]"
    unknown = sorted(set(table) - _AI_CONFIG_KEYS)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(unknown)}")
    engine = _check_str(table, "engine", where) or "auto"
    if engine not in ENGINE_CHOICES:
        choices = ", ".join(ENGINE_CHOICES)
        raise ConfigError(f"{where}: engine must be one of {choices}")
    model = _validate_model(_check_str(table, "model", where), where)
    return AIConfig(
        engine=engine,
        model=model,
        timeout=_check_pos_int(
            table, "timeout", where, DEFAULT_TIMEOUT, max_value=MAX_TIMEOUT
        ),
        max_turns=_check_pos_int(
            table, "max_turns", where, DEFAULT_MAX_TURNS, max_value=MAX_MAX_TURNS
        ),
    )


def _env_pos_int(name: str, *, max_value: int | None = None) -> int | None:
    raw = _env_str(name)
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"${name} must be a positive integer") from exc
    if value <= 0:
        raise ConfigError(f"${name} must be a positive integer")
    if max_value is not None and value > max_value:
        raise ConfigError(f"${name} must be at most {max_value}")
    return value


def _check_resolved_int(value: int, label: str, max_value: int) -> int:
    if isinstance(value, bool) or value <= 0:
        raise ConfigError(f"{label} must be a positive integer")
    if value > max_value:
        raise ConfigError(f"{label} must be at most {max_value}")
    return value


def resolve_ai_config(
    *,
    start_dir: Path | None = None,
    engine: str | None = None,
    model: str | None = None,
    claude: str | None = None,
    copilot: str | None = None,
    timeout: int | None = None,
    max_turns: int | None = None,
) -> AIConfig:
    """Resolve AI settings with precedence CLI > env > ``lucille.toml`` > default."""
    base = load_ai_config(start_dir)
    chosen_engine = _clean_opt(engine) or _env_str("LUCILLE_AI_ENGINE") or base.engine
    if chosen_engine not in ENGINE_CHOICES:
        choices = ", ".join(ENGINE_CHOICES)
        raise ConfigError(f"AI engine must be one of {choices} (got {chosen_engine!r})")
    chosen_model = _validate_model(
        _clean_opt(model) or _env_str("LUCILLE_AI_MODEL") or base.model, "AI model"
    )
    raw_timeout = (
        timeout
        if timeout is not None
        else (_env_pos_int("LUCILLE_AI_TIMEOUT", max_value=MAX_TIMEOUT) or base.timeout)
    )
    chosen_timeout = _check_resolved_int(raw_timeout, "AI timeout", MAX_TIMEOUT)
    raw_turns = (
        max_turns
        if max_turns is not None
        else (
            _env_pos_int("LUCILLE_AI_MAX_TURNS", max_value=MAX_MAX_TURNS)
            or base.max_turns
        )
    )
    chosen_turns = _check_resolved_int(raw_turns, "AI max_turns", MAX_MAX_TURNS)
    return AIConfig(
        engine=chosen_engine,
        model=chosen_model,
        claude=_clean_opt(claude) or _env_cli_path("claude"),
        copilot=_clean_opt(copilot) or _env_cli_path("copilot"),
        timeout=chosen_timeout,
        max_turns=chosen_turns,
    )


def add_ai_flags(parser: argparse.ArgumentParser) -> None:
    """Add shared ``--engine`` / ``--model`` / ``--claude`` / ``--copilot`` flags."""
    parser.add_argument(
        "--engine",
        choices=ENGINE_CHOICES,
        default=None,
        help="AI CLI engine: auto (default), claude (Claude Code), or copilot "
        "(GitHub Copilot); overrides [ai] engine and $LUCILLE_AI_ENGINE",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="model passed to the AI CLI; overrides [ai] model and $LUCILLE_AI_MODEL",
    )
    parser.add_argument(
        "--claude",
        metavar="PATH",
        default=None,
        help="path to the Claude Code CLI",
    )
    parser.add_argument(
        "--copilot",
        metavar="PATH",
        default=None,
        help="path to the GitHub Copilot CLI",
    )
    parser.add_argument(
        "--ai-timeout",
        type=int,
        default=None,
        metavar="SECONDS",
        help=f"seconds per AI CLI call (default: {DEFAULT_TIMEOUT})",
    )


# -- Structured execution -----------------------------------------------------


def _claude_args(
    command: list[str],
    request: StructuredRequest,
    model: str | None,
    max_turns: int,
) -> list[str]:
    args = [
        *command,
        "-p",
        "--setting-sources",
        "user",
        "--output-format",
        "stream-json",
        "--verbose",
        "--json-schema",
        json.dumps(request.schema),
        "--append-system-prompt",
        request.instructions,
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--max-turns",
        str(max_turns),
    ]
    if request.allow_read:
        denied = [
            *(f"Read({p})" for p in request.disallowed_reads),
            *(f"Read({p})" for p in secret_paths(claude_rule=True)),
        ]
        args += [
            "--tools",
            "Read,Grep,Glob",
            "--allowedTools",
            "Read",
            "Grep",
            "Glob",
            "--disallowedTools",
            *denied,
        ]
    else:
        args += ["--tools", ""]
    if model:
        args.append(f"--model={model}")
    return args


def _copilot_prompt(request: StructuredRequest) -> str:
    return "\n\n".join(
        [
            request.instructions,
            "Reply with one JSON object and nothing else (no prose around it), "
            f"matching this JSON schema: {json.dumps(request.schema)}",
            request.prompt,
        ]
    )


def _copilot_args(
    command: list[str],
    request: StructuredRequest,
    model: str | None,
) -> list[str]:
    args = [
        *command,
        f"--prompt={_copilot_prompt(request)}",
        "--output-format=json",
        "--stream=off",
        "--no-color",
        "--no-auto-update",
        "--no-ask-user",
        "--no-custom-instructions",
        "--disable-builtin-mcps",
        "--disallow-temp-dir",
        "--deny-tool=shell",
        "--deny-tool=write",
        "--deny-tool=url",
        "--deny-tool=memory",
    ]
    if request.allow_read:
        args += [f"--deny-tool=read({p})" for p in request.disallowed_reads]
        args += [f"--deny-tool=read({p})" for p in secret_paths()]
    else:
        args.append("--deny-tool=read")
    if model:
        args.append(f"--model={model}")
    return args


def _json_events(stdout: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in split_source_lines(stdout):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events


def _protocol_events(stdout: str) -> list[dict[str, Any]]:
    return [e for e in _json_events(stdout) if isinstance(e.get("type"), str)]


def _parse_claude_result_event(
    event: Mapping[str, Any], stderr: str
) -> tuple[dict[str, Any], str | None]:
    if event.get("is_error"):
        msg = str(
            event.get("result")
            or event.get("subtype")
            or stderr.strip()
            or "Claude Code reported an error"
        )
        raise AIError(msg, code=fail_code(msg))
    structured = event.get("structured_output")
    if isinstance(structured, dict):
        session = event.get("session_id")
        return dict(structured), str(session) if session else None
    parsed = parse_json_object(str(event.get("result") or ""))
    if parsed is not None:
        session = event.get("session_id")
        return parsed, str(session) if session else None
    raise AIError("Claude Code returned non-JSON output", code="invalid_output")


def _parse_claude_output(
    stdout: str, stderr: str, returncode: int
) -> tuple[dict[str, Any], str | None]:
    events = _protocol_events(stdout)
    for event in reversed(events):
        if event.get("type") == "result":
            return _parse_claude_result_event(event, stderr)
    if not events and returncode == 0:
        fallback = parse_json_object(stdout)
        if fallback is not None:
            return fallback, None
    if returncode == 0:
        raise AIError("Claude Code returned non-JSON output", code="invalid_output")
    msg = stderr.strip() or f"Claude Code exited with code {returncode}"
    raise AIError(msg, code=fail_code(msg))


def _extract_copilot_text(data: Mapping[str, Any]) -> str:
    content = data.get("content")
    if isinstance(content, list):
        content = "".join(
            c if isinstance(c, str) else str(c.get("text") or "")
            for c in content
            if isinstance(c, (str, dict))
        )
    return content if isinstance(content, str) and content.strip() else ""


def _collect_copilot_events(
    events: list[dict[str, Any]],
) -> tuple[str, list[tuple[str, str]], dict[str, Any] | None]:
    text = ""
    errors: list[tuple[str, str]] = []
    result_event: dict[str, Any] | None = None
    for event in events:
        kind = event.get("type")
        raw = event.get("data")
        data: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if kind == "assistant.message":
            chunk = _extract_copilot_text(data)
            if chunk:
                text = chunk
        elif (
            kind == "session.error"
            and data.get("errorType") not in _COPILOT_MINOR_ERRORS
        ):
            errors.append(
                (str(data.get("errorType") or ""), str(data.get("message") or ""))
            )
        elif kind == "result":
            result_event = event
    return text, errors, result_event


def _parse_copilot_output(
    stdout: str, stderr: str, returncode: int
) -> tuple[dict[str, Any], str | None]:
    events = _protocol_events(stdout)
    text, errors, result_event = _collect_copilot_events(events)
    raw_exit = result_event.get("exitCode") if result_event is not None else None
    exit_code = returncode if raw_exit is None else raw_exit
    if exit_code != 0 or (errors and not text):
        if errors:
            kind_err, msg_err = errors[-1]
            code = _COPILOT_ERROR_CODES.get(kind_err) or fail_code(msg_err)
            raise AIError(msg_err or kind_err, code=code)
        msg = stderr.strip() or f"GitHub Copilot exited with code {exit_code}"
        raise AIError(msg, code=fail_code(msg))
    parsed = parse_json_object(text if events else stdout)
    if parsed is None:
        raise AIError("GitHub Copilot returned non-JSON output", code="invalid_output")
    session = result_event.get("sessionId") if result_event else None
    return parsed, str(session) if session else None


def _sanitize_request(request: StructuredRequest) -> StructuredRequest:
    return StructuredRequest(
        prompt=_CTRL_CHARS_RE.sub("", request.prompt),
        instructions=_CTRL_CHARS_RE.sub("", request.instructions),
        schema=request.schema,
        allow_read=request.allow_read,
        disallowed_reads=request.disallowed_reads,
    )


def _sanitize_model(model: str | None) -> str | None:
    if model is None:
        return None
    cleaned = model.replace("\x00", "").strip()
    if not cleaned:
        return None
    if not _MODEL_RE.fullmatch(cleaned):
        raise AIError(f"invalid model name: {model!r}", code="cli_error")
    return cleaned


def run_structured(
    request: StructuredRequest,
    *,
    engine: str,
    command: list[str],
    cwd: Path,
    model: str | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_turns: int = DEFAULT_MAX_TURNS,
) -> StructuredResult:
    """Run *request* through *engine* (``claude`` or ``copilot``) and return JSON."""
    clean_req = _sanitize_request(request)
    clean_model = _sanitize_model(model)
    if engine == "copilot":
        argv = _copilot_args(command, clean_req, clean_model)
        stdin_text = ""
    elif engine == "claude":
        argv = _claude_args(command, clean_req, clean_model, max_turns)
        stdin_text = clean_req.prompt
    else:
        raise AIError(f"unsupported AI engine: {engine!r}", code="cli_error")
    try:
        proc = subprocess.run(
            argv,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            env=cli_env(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AIError(
            f"{TITLES.get(engine, engine)} timed out after {timeout}s",
            code="timeout",
        ) from exc
    except (OSError, ValueError) as exc:
        raise AIError(f"failed to start {engine}: {exc}", code="cli_error") from exc
    if engine == "copilot":
        data, session = _parse_copilot_output(proc.stdout, proc.stderr, proc.returncode)
    else:
        data, session = _parse_claude_output(proc.stdout, proc.stderr, proc.returncode)
    return StructuredResult(
        data=data, engine=engine, model=clean_model, session=session
    )
